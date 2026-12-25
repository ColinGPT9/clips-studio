"""Whisper large-v3-turbo on any DirectX 12 card, through DirectML (#227, #296).

faster-whisper runs Whisper on CTranslate2, which has a CUDA build and a CPU
build and nothing else, so an AMD Radeon or Intel Arc owner transcribed with
the small model on the processor. Here the same large-v3-turbo network runs
as ONNX graphs on ONNX Runtime's DirectML provider, the vendor-neutral path
core/dml.py describes, and everything around the network stays faster-whisper:

    OnnxWhisperModel(WhisperModel)   faster-whisper's own transcribe(): mel
                                     features, Silero VAD, 30 s windows,
                                     temperature fallback, hotwords, segment
                                     splitting and word grouping, unchanged
        .model = DmlWhisper          the four methods faster-whisper calls on
                                     CTranslate2 (encode, generate,
                                     detect_language, align), the same answers
                                     in the same shapes

So only the maths moves, which is what lets an NVIDIA PC prove the AMD/Intel
path against its own CUDA transcription word by word.

The graphs (scripts in the research folder, phase1-export.md): encoder,
decoder (a whole sequence: the prompt, and align's teacher-forced pass) and
decoder_with_past (one token on top of the cache). fp16, with every cross
attention as an output for the word timings. The cache stays on the card: each
step's present.* tensors are bound straight back in as the next step's past.*
(ONNX Runtime IO binding), and only the last position's logits come back.

What CTranslate2 does and this copies (faster-whisper 1.2.1 calls it so):
- generate: greedy for temperature 0, sampling from the whole distribution
  for the fallback temperatures (best of N, the best score first); the
  suppress-blank, suppress-tokens and timestamp rules of openai-whisper's
  decoding.py; score = cumulative log probability (end token included) over
  length ** length_penalty; no_speech_prob = P(<|nospeech|>) right after
  <|startoftranscript|>.
- detect_language: one decoder step from <|startoftranscript|>, a softmax
  over the language tokens, most likely first.
- align: the decoder over sot + <|notimestamps|> + text + <|endoftext|>, the
  alignment heads' cross attention over the audio's frames, normalised,
  median-filtered and DTW'd: openai-whisper's timing.find_alignment.

The decoding rules, median filter and DTW are ported from openai-whisper
(MIT, (c) 2022 OpenAI; licence text: licences/MIT-openai-whisper.txt).

Nothing here is imported unless transcription runs on DirectML.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# Raised when the card fails while Whisper runs on DirectML; transcribe()
# catches exactly this and finishes on the CPU.
from core.dml import DirectMLError

# large-v3-turbo's alignment heads (layer, head), as its generation_config.json
# and CTranslate2's converted config.json both list them. A model folder's own
# generation_config.json wins when it has the key.
TURBO_ALIGNMENT_HEADS = ((2, 4), (2, 11), (3, 3), (3, 6), (3, 11), (3, 14))
GRAPHS = ("encoder.onnx", "decoder.onnx", "decoder_with_past.onnx")
FILES = (*GRAPHS, "tokenizer.json", "preprocessor_config.json")
# The download is about 1.9 GB (three graphs; the tokenizer files are small).
DOWNLOAD_GB = 1.9
ENV_DIR = "CLIPS_KITTY_WHISPER_ONNX_DIR"
ENV_METACOMMANDS = "CLIPS_KITTY_DML_METACOMMANDS"
MODEL_NAME = "large-v3-turbo"
MAX_LENGTH = 448
N_MELS = 128




# ---- where the model is ---------------------------------------------------------


def onnx_dir(config: dict | None = None) -> Path:
    """The folder with the ONNX graphs: CLIPS_KITTY_WHISPER_ONNX_DIR, else the
    setting whisper.onnx_dir, else <data>/models/whisper-onnx/large-v3-turbo
    (an installed app: %LOCALAPPDATA%/Clips Studio/data/models/...)."""
    for raw in (os.environ.get(ENV_DIR), ((config or {}).get("whisper") or {}).get("onnx_dir")):
        if raw and str(raw).strip():
            return Path(str(raw).strip()).expanduser()
    from core.paths import resolve_data_dir

    return resolve_data_dir(config or {}) / "models" / "whisper-onnx" / MODEL_NAME


def missing_files(folder: Path) -> list[str]:
    """Which of the files DmlWhisper needs are not in `folder`."""
    return [name for name in FILES if not (Path(folder) / name).is_file()]


def missing_message(folder: Path, offered: bool = True) -> str:
    """Why Whisper is not on the card. `offered`: whether the app offers the
    download on this PC (Settings, under Setup); it does not on an NVIDIA
    card whose CUDA can't run, nor when the files are kept in a folder of
    the person's own."""
    where = " (download them in Settings, under Setup)" if offered else ""
    return (f"Whisper on the graphics card (DirectML) needs its model files (about {DOWNLOAD_GB} GB) in "
            f"{folder}, and they aren't there yet{where}")


def metacommands_off(config: dict | None = None) -> bool:
    """Whether DirectML's vendor kernels ("metacommands") stay off: yes,
    unless CLIPS_KITTY_DML_METACOMMANDS=1 or whisper.directml_metacommands:
    true turns them on.

    Measured on an RTX 3060 against CTranslate2: with NVIDIA's metacommands
    the fp16 maths is looser (encoder error about twice CUDA's) and words
    drift on hard audio; without them the transcript matches CTranslate2's
    float32 one on 99% of words, for about 10-15% more time."""
    env = str(os.environ.get(ENV_METACOMMANDS) or "").strip().lower()
    if env:
        return env not in ("1", "true", "yes", "on")
    setting = ((config or {}).get("whisper") or {}).get("directml_metacommands")
    return not (setting is True or str(setting).strip().lower() in ("true", "on", "yes", "1"))


def _alignment_heads(folder: Path) -> tuple[tuple[int, int], ...]:
    try:
        heads = json.loads((Path(folder) / "generation_config.json").read_text(encoding="utf-8"))["alignment_heads"]
        return tuple((int(layer), int(head)) for layer, head in heads)
    except Exception:
        return TURBO_ALIGNMENT_HEADS


# ---- the graphs on ONNX Runtime ---------------------------------------------------


class _CardCache(dict):
    """The decoder's cache on a DirectML card. Its tensors may only be freed
    in a turn on the card (core.dml.drop)."""

    def __del__(self):
        try:
            from core import dml

            held = list(self.values())
            self.clear()  # `held` alone has them now, as drop() needs it
            dml.drop(held)
        except Exception:
            pass  # Python is closing down


def _in_turn(method):
    """One OrtRunner step in one turn on the card, its temporary tensors freed
    before the turn ends. Other stages get in between steps."""

    @functools.wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._turn():
            return method(self, *args, **kwargs)

    return wrapped


class OrtRunner:
    """The three graphs on one ONNX Runtime device, with the cache kept there.

    `device` is "dml" (DirectML adapter `device_id`, the CPU provider behind
    it for any operator DirectML lacks) or "cpu" (the CPU provider alone:
    tests, and the check that separates the export from DirectML)."""

    def __init__(self, folder: Path, device: str = "dml", device_id: int = 0,
                 no_metacommands: bool = False):
        import onnxruntime as ort

        self.ort = ort
        self.device, self.device_id = device, int(device_id)
        folder = Path(folder)
        if device == "dml":
            from core import dml

            self._turn, self._cache = dml.turn, _CardCache
            options = {"disable_metacommands": "True"} if no_metacommands else None
            make = lambda name: dml.session(folder / name, self.device_id, options=options)  # noqa: E731
        else:
            self._turn, self._cache = contextlib.nullcontext, dict
            make = lambda name: ort.InferenceSession(str(folder / name),  # noqa: E731
                                                     providers=["CPUExecutionProvider"])
        self.encoder = make("encoder.onnx")
        self.decoder = make("decoder.onnx")
        self.decoder_with_past = make("decoder_with_past.onnx")
        self.dec_outputs = [o.name for o in self.decoder.get_outputs()]
        self.past_outputs = [o.name for o in self.decoder_with_past.get_outputs()]
        self.layers = sum(1 for name in self.dec_outputs if name.endswith(".decoder.key"))
        self.vocab = self.decoder.get_outputs()[0].shape[-1]

    @property
    def providers(self) -> list[str]:
        return self.encoder.get_providers()

    def _bind_out(self, binding, name: str, to_cpu: bool) -> None:
        if to_cpu or self.device == "cpu":
            binding.bind_output(name, "cpu")
        else:
            binding.bind_output(name, self.device, self.device_id)

    @_in_turn
    def to_device(self, array: np.ndarray):
        return self.ort.OrtValue.ortvalue_from_numpy(np.ascontiguousarray(array), self.device,
                                                      self.device_id if self.device != "cpu" else 0)

    @_in_turn
    def encode(self, features: np.ndarray) -> np.ndarray:
        """features float [B, 128, 3000] -> encoder output fp16 [B, 1500, d] (numpy)."""
        return self.encoder.run(None, {"input_features": features.astype(np.float16)})[0]

    @_in_turn
    def first(self, ids: np.ndarray, hidden, cross_layers=()):
        """The decoder over whole sequences `ids` [B, S] against `hidden` (an
        OrtValue on the device, or numpy [B, 1500, d]).

        Returns (logits [B, S, V] float32, cache, {layer: cross attention
        [B, heads, S, 1500]}): the cache (present.* on the device) feeds step()."""
        binding = self.decoder.io_binding()
        binding.bind_cpu_input("input_ids", np.ascontiguousarray(ids, dtype=np.int64))
        if isinstance(hidden, np.ndarray):
            binding.bind_cpu_input("encoder_hidden_states", np.ascontiguousarray(hidden))
        else:
            binding.bind_ortvalue_input("encoder_hidden_states", hidden)
        wanted = {f"cross_attentions.{i}" for i in cross_layers}
        for name in self.dec_outputs:
            self._bind_out(binding, name, name == "logits" or name in wanted)
        self.decoder.run_with_iobinding(binding)
        values = dict(zip(self.dec_outputs, binding.get_outputs()))
        cache = self._cache({name.replace("present.", "past.", 1): value
                             for name, value in values.items() if name.startswith("present.")})
        cross = {i: values[f"cross_attentions.{i}"].numpy() for i in cross_layers}
        return values["logits"].numpy(), cache, cross

    @_in_turn
    def step(self, ids: np.ndarray, cache: dict):
        """New tokens `ids` [B, S] on top of `cache`: (logits [B, S, V], cache)."""
        binding = self.decoder_with_past.io_binding()
        binding.bind_cpu_input("input_ids", np.ascontiguousarray(ids, dtype=np.int64))
        for name, value in cache.items():
            binding.bind_ortvalue_input(name, value)
        for name in self.past_outputs:
            self._bind_out(binding, name, name == "logits")
        self.decoder_with_past.run_with_iobinding(binding)
        values = dict(zip(self.past_outputs, binding.get_outputs()))
        new = self._cache(cache)
        for name, value in values.items():
            if name.startswith("present."):
                new[name.replace("present.", "past.", 1)] = value
        return values["logits"].numpy(), new


# ---- the encoder output handed between faster-whisper's calls ---------------------


@dataclass
class Encoded:
    """What encode() returns: per batch item, the encoder output in host
    memory and (made once, on first use) the same tensor on the device."""

    hidden: list[np.ndarray]
    on_device: list = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.hidden)

    @property
    def shape(self) -> list[int]:
        return [len(self.hidden), *self.hidden[0].shape]

    def __del__(self):
        if self.__dict__.get("on_device"):
            try:
                from core import dml

                dml.drop(self.on_device)
            except Exception:
                pass  # Python is closing down


@dataclass
class GenerationResult:
    """ctranslate2.models.WhisperGenerationResult's fields faster-whisper reads."""

    sequences: list[list[str]]
    sequences_ids: list[list[int]]
    scores: list[float]
    no_speech_prob: float = 0.0


@dataclass
class AlignmentResult:
    """ctranslate2.models.WhisperAlignmentResult."""

    alignments: list[tuple[int, int]]
    text_token_probs: list[float]


# ---- maths shared with openai-whisper's decoding.py and timing.py -----------------


def log_softmax(x: np.ndarray) -> np.ndarray:
    """Over the last axis, in x's own float precision (float32 for logits,
    as CTranslate2 computes them)."""
    m = np.max(x, axis=-1, keepdims=True)
    m = np.where(np.isfinite(m), m, 0)
    z = x - m
    return z - np.log(np.sum(np.exp(z), axis=-1, keepdims=True))


def softmax(x: np.ndarray) -> np.ndarray:
    return np.exp(log_softmax(x))


def median_filter(x: np.ndarray, width: int) -> np.ndarray:
    """Median over the last axis, reflect-padded (openai-whisper's
    timing.median_filter)."""
    pad = width // 2
    if x.shape[-1] <= pad:
        return x
    padded = np.pad(x, [(0, 0)] * (x.ndim - 1) + [(pad, pad)], mode="reflect")
    windows = np.lib.stride_tricks.sliding_window_view(padded, width, axis=-1)
    return np.median(windows, axis=-1)


def dtw(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """openai-whisper's timing.dtw_cpu, the same choices and the same ties,
    computed one anti-diagonal at a time: a cell needs only its left, upper
    and upper-left neighbours, which are all on the two diagonals before."""
    n, m = x.shape
    cost = np.full((n + 1, m + 1), np.inf)
    trace = np.full((n + 1, m + 1), -1, dtype=np.int8)
    cost[0, 0] = 0.0
    for d in range(2, n + m + 1):
        i = np.arange(max(1, d - m), min(n, d - 1) + 1)
        j = d - i
        c0, c1, c2 = cost[i - 1, j - 1], cost[i - 1, j], cost[i, j - 1]
        t = np.where((c0 < c1) & (c0 < c2), 0, np.where((c1 < c0) & (c1 < c2), 1, 2))
        c = np.where(t == 0, c0, np.where(t == 1, c1, c2))
        cost[i, j] = x[i - 1, j - 1] + c
        trace[i, j] = t
    trace[0, :] = 2
    trace[:, 0] = 1
    i, j = n, m
    path = []
    while i > 0 or j > 0:
        path.append((i - 1, j - 1))
        t = trace[i, j]
        if t == 0:
            i, j = i - 1, j - 1
        elif t == 1:
            i -= 1
        elif t == 2:
            j -= 1
        else:
            raise ValueError("unexpected trace value")
    path.reverse()
    result = np.array(path, dtype=np.int64)
    return result[:, 0], result[:, 1]


# ---- the engine: CTranslate2's Whisper methods ----------------------------------------


class DmlWhisper:
    """The four methods faster-whisper calls on ctranslate2.models.Whisper,
    on the ONNX graphs. `runner` is an OrtRunner (tests pass a stand-in with
    the same encode / first / step / to_device)."""

    is_multilingual = True
    n_mels = N_MELS
    num_languages = 100

    def __init__(self, runner, tokenizer, alignment_heads=TURBO_ALIGNMENT_HEADS, seed: int = 0,
                 device: str = "directml", device_index: int = 0):
        self.runner = runner
        self.alignment_heads = tuple(tuple(h) for h in alignment_heads)
        self.seed = seed
        self.device = device
        self.device_index = [device_index]
        tid = tokenizer.token_to_id
        self.eot = tid("<|endoftext|>")
        self.sot = tid("<|startoftranscript|>")
        self.no_timestamps = tid("<|notimestamps|>")
        self.no_speech = tid("<|nospeech|>")
        self.timestamp_begin = self.no_timestamps + 1
        self.blank = tokenizer.encode(" ", add_special_tokens=False).ids[0]
        from faster_whisper.tokenizer import _LANGUAGE_CODES

        self.language_ids = [tid(f"<|{code}|>") for code in _LANGUAGE_CODES]
        self.language_tokens = [f"<|{code}|>" for code in _LANGUAGE_CODES]
        self._id_to_token = tokenizer.id_to_token

    # -- the runner's logits, checked ------------------------------------------

    @staticmethod
    def _finite(logits: np.ndarray, where: str) -> np.ndarray:
        """A bad driver or an overheated card can hand back NaN or infinite
        logits without any error. Decoding them would end in a confusing
        failure much later ("Probabilities contain NaN"), so they count as the
        card failing: DirectMLError, and the job reruns on the processor."""
        if not np.isfinite(logits).all():
            raise DirectMLError(f"DirectML returned non-finite logits from the decoder ({where})")
        return logits

    def _first(self, ids, hidden, cross_layers=()):
        logits, cache, cross = self.runner.first(ids, hidden, cross_layers=cross_layers)
        return self._finite(logits, "first"), cache, cross

    def _step(self, ids, cache):
        logits, cache = self.runner.step(ids, cache)
        return self._finite(logits, "step"), cache

    # -- encode ---------------------------------------------------------------

    def encode(self, features, to_cpu: bool = False) -> Encoded:
        features = np.asarray(features, dtype=np.float32)
        if features.ndim == 2:
            features = features[None]
        # One item at a time: each window's output is used on its own.
        return Encoded([self.runner.encode(features[b:b + 1])[0] for b in range(features.shape[0])])

    def _hidden(self, encoded: Encoded, b: int, batch: int = 1):
        """Batch item b's encoder output for a decoder pass of `batch` rows:
        the tensor already on the device for one row, host memory for more."""
        if batch > 1:
            return np.repeat(encoded.hidden[b][None], batch, axis=0)
        if not encoded.on_device:
            encoded.on_device = [None] * len(encoded.hidden)
        if encoded.on_device[b] is None:
            encoded.on_device[b] = self.runner.to_device(encoded.hidden[b][None])
        return encoded.on_device[b]

    # -- detect_language --------------------------------------------------------

    def detect_language(self, features: Encoded) -> list[list[tuple[str, float]]]:
        results = []
        for b in range(len(features)):
            logits, _cache, _cross = self._first(np.array([[self.sot]]), self._hidden(features, b))
            probs = softmax(logits[0, -1, self.language_ids].astype(np.float64))
            order = np.argsort(-probs, kind="stable")
            results.append([(self.language_tokens[i], float(probs[i])) for i in order])
        return results

    # -- generate ---------------------------------------------------------------

    def _rules(self, logits: np.ndarray, generated: list[int], timestamps: bool, suppress: np.ndarray,
               suppress_blank: bool, max_initial: int | None) -> tuple[np.ndarray, np.ndarray]:
        """(logits, log probabilities) after openai-whisper's SuppressBlank,
        SuppressTokens and ApplyTimestampRules, in that order. `logits` is
        changed in place. `generated` excludes the prompt."""
        if suppress_blank and not generated:
            logits[[self.blank, self.eot]] = -np.inf
        if suppress.size:
            logits[suppress] = -np.inf
        if not timestamps:
            return logits, log_softmax(logits)
        tb = self.timestamp_begin
        logits[self.no_timestamps] = -np.inf
        last_was_ts = len(generated) >= 1 and generated[-1] >= tb
        penultimate_was_ts = len(generated) < 2 or generated[-2] >= tb
        if last_was_ts:
            if penultimate_was_ts:
                logits[tb:] = -np.inf
            else:
                logits[:self.eot] = -np.inf
        stamps = [t for t in generated if t >= tb]
        if stamps:
            last = stamps[-1] if (last_was_ts and not penultimate_was_ts) else stamps[-1] + 1
            logits[tb:last] = -np.inf
        if not generated:
            logits[:tb] = -np.inf
            if max_initial is not None:
                logits[tb + max_initial + 1:] = -np.inf
        logprobs = log_softmax(logits)
        with np.errstate(divide="ignore"):
            ts_logprob = np.log(np.sum(np.exp(logprobs[tb:])))
        if ts_logprob > np.max(logprobs[:tb]):
            # Only timestamps are left: the same distribution renormalised
            # over them, without a second softmax over the whole vocabulary.
            logits[:tb] = -np.inf
            logprobs = logprobs - ts_logprob
            logprobs[:tb] = -np.inf
        return logits, logprobs

    def generate(self, features: Encoded, prompts, *, beam_size: int = 1, patience: float = 1,
                 num_hypotheses: int = 1, length_penalty: float = 1, repetition_penalty: float = 1,
                 no_repeat_ngram_size: int = 0, max_length: int = MAX_LENGTH, return_scores: bool = False,
                 return_no_speech_prob: bool = False, suppress_blank: bool = True, suppress_tokens=(-1,),
                 max_initial_timestamp_index: int = 50, sampling_topk: int = 1,
                 sampling_temperature: float = 1.0, **_ignored) -> list[GenerationResult]:
        if beam_size != 1:
            raise ValueError("DmlWhisper decodes greedily (beam_size=1), as Clips Kitty asks faster-whisper to")
        if repetition_penalty != 1 or no_repeat_ngram_size:
            raise ValueError("DmlWhisper has no repetition_penalty / no_repeat_ngram_size")
        suppress = np.array(sorted({int(t) for t in (suppress_tokens or ()) if int(t) >= 0}), dtype=np.int64)
        sampling = sampling_topk != 1 and sampling_temperature > 0
        rows = max(1, int(num_hypotheses)) if sampling else 1
        rng = np.random.default_rng(self.seed)
        out = []
        for b, prompt in enumerate(prompts):
            out.append(self._generate_one(features, b, [int(t) for t in prompt], rows, sampling,
                                          float(sampling_temperature), int(sampling_topk), suppress,
                                          suppress_blank, max_initial_timestamp_index, max_length,
                                          length_penalty, rng))
        return out

    def _generate_one(self, features, b, prompt, rows, sampling, temperature, topk, suppress,
                      suppress_blank, max_initial, max_length, length_penalty, rng) -> GenerationResult:
        timestamps = self.no_timestamps not in prompt
        ids = np.array([prompt] * rows, dtype=np.int64)
        logits, cache, _cross = self._first(ids, self._hidden(features, b, rows))
        no_speech_prob = 0.0
        if self.sot in prompt:
            at_sot = logits[0, prompt.index(self.sot)]
            no_speech_prob = float(softmax(at_sot)[self.no_speech])
        last = logits[:, -1]
        generated: list[list[int]] = [[] for _ in range(rows)]
        cum = np.zeros(rows)
        done = [False] * rows
        while True:
            chosen = []
            for r in range(rows):
                if done[r]:
                    chosen.append(self.eot)
                    continue
                processed, logprobs = self._rules(last[r].copy(), generated[r], timestamps, suppress,
                                                  suppress_blank, max_initial)
                if sampling:
                    scaled = processed / temperature
                    if topk > 1:
                        cut = np.partition(scaled, -topk)[-topk]
                        scaled = np.where(scaled >= cut, scaled, -np.inf)
                    token = int(rng.choice(scaled.size, p=softmax(scaled.astype(np.float64))))
                else:
                    token = int(np.argmax(processed))
                cum[r] += logprobs[token]
                chosen.append(token)
                if token == self.eot:
                    done[r] = True
                else:
                    generated[r].append(token)
                    if len(prompt) + len(generated[r]) >= max_length:
                        done[r] = True
            if all(done):
                break
            logits, cache = self._step(np.array(chosen, dtype=np.int64)[:, None], cache)
            last = logits[:, -1]
        scores = []
        for r in range(rows):
            length = len(generated[r])
            scores.append(float(cum[r] / (length ** length_penalty)) if length and length_penalty else float(cum[r]))
        # Best score first, as CTranslate2 orders its hypotheses.
        order = sorted(range(rows), key=lambda r: -scores[r])
        sequences_ids = [generated[r] for r in order]
        return GenerationResult(
            sequences=[[self._id_to_token(t) for t in seq] for seq in sequences_ids],
            sequences_ids=sequences_ids,
            scores=[scores[r] for r in order],
            no_speech_prob=no_speech_prob,
        )

    # -- align ------------------------------------------------------------------

    def align(self, features: Encoded, start_sequence, text_tokens, num_frames,
              median_filter_width: int = 7) -> list[AlignmentResult]:
        start = [int(t) for t in start_sequence]
        frames = list(num_frames) if isinstance(num_frames, (list, tuple)) else [num_frames] * len(text_tokens)
        layers = sorted({layer for layer, _head in self.alignment_heads})
        results = []
        for b, tokens in enumerate(text_tokens):
            tokens = [int(t) for t in tokens]
            ids = np.array([[*start, self.no_timestamps, *tokens, self.eot]], dtype=np.int64)
            item = b if len(features) > 1 else 0
            logits, _cache, cross = self._first(ids, self._hidden(features, item), cross_layers=layers)
            # Softmax over the text tokens, read only where the text is.
            sampled = logits[0, len(start):len(start) + len(tokens), :self.eot]
            top = sampled.max(axis=-1)
            norm = top + np.log(np.sum(np.exp(sampled - top[:, None]), axis=-1))
            picked = sampled[np.arange(len(tokens)), tokens]
            text_token_probs = np.exp(picked - norm).astype(float).tolist()
            weights = np.stack([cross[layer][0, head] for layer, head in self.alignment_heads]).astype(np.float64)
            weights = weights[:, :, : int(frames[b]) // 2]
            # Each row again a distribution over the audio's own frames, as
            # openai-whisper's softmax over the cut query-key scores makes it.
            weights = weights / np.sum(weights, axis=-1, keepdims=True)
            mean = weights.mean(axis=-2, keepdims=True)
            std = weights.std(axis=-2, keepdims=True)
            std = np.where(std > 0, std, 1.0)     # a frame every token ignores alike: no NaN
            weights = (weights - mean) / std
            weights = median_filter(weights, median_filter_width)
            matrix = weights.mean(axis=0)[len(start):-1]
            text_idx, time_idx = dtw(-matrix)
            results.append(AlignmentResult(
                alignments=list(zip(text_idx.tolist(), time_idx.tolist())),
                text_token_probs=text_token_probs,
            ))
        return results


# ---- faster-whisper's WhisperModel on the engine ------------------------------------


def _guard(method):
    """Any failure of the engine becomes DirectMLError, so transcribe() knows
    the card failed and can finish on the CPU."""

    def wrapped(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except DirectMLError:
            raise
        except (ValueError, TypeError):
            raise
        except Exception as e:
            raise DirectMLError(f"DirectML failed ({type(e).__name__}: {str(e)[:160]})") from e

    return wrapped


class _GuardedEngine:
    """DmlWhisper with every call guarded (see _guard)."""

    def __init__(self, engine: DmlWhisper):
        self._engine = engine
        self.encode = _guard(engine.encode)
        self.generate = _guard(engine.generate)
        self.detect_language = _guard(engine.detect_language)
        self.align = _guard(engine.align)

    def __getattr__(self, name):
        return getattr(self._engine, name)


def make_model(folder: Path, device_id: int, *, device: str = "dml", no_metacommands: bool = False,
               runner=None):
    """A faster_whisper.WhisperModel whose engine is DmlWhisper on `folder`'s
    graphs. Raises when the files or DirectML are not usable."""
    import tokenizers
    from faster_whisper import WhisperModel
    from faster_whisper.feature_extractor import FeatureExtractor
    from faster_whisper.utils import get_logger

    folder = Path(folder)
    missing = missing_files(folder)
    if missing and runner is None:
        raise FileNotFoundError(f"{missing_message(folder)} (missing: {', '.join(missing)})")

    class OnnxWhisperModel(WhisperModel):
        """WhisperModel.__init__ without CTranslate2 (faster-whisper 1.2.1's
        attributes, set the same way), and encode() handing numpy straight to
        the engine instead of a ctranslate2.StorageView."""

        def __init__(self):
            self.logger = get_logger()
            self.hf_tokenizer = tokenizers.Tokenizer.from_file(str(folder / "tokenizer.json"))
            the_runner = runner or OrtRunner(folder, device=device, device_id=device_id,
                                             no_metacommands=no_metacommands)
            self.model = _GuardedEngine(DmlWhisper(
                the_runner, self.hf_tokenizer, _alignment_heads(folder),
                device="directml" if device == "dml" else "cpu", device_index=device_id))
            self.feat_kwargs = self._get_feature_kwargs(str(folder))
            self.feature_extractor = FeatureExtractor(**self.feat_kwargs)
            self.input_stride = 2
            self.num_samples_per_token = self.feature_extractor.hop_length * self.input_stride
            self.frames_per_second = self.feature_extractor.sampling_rate // self.feature_extractor.hop_length
            self.tokens_per_second = self.feature_extractor.sampling_rate // self.num_samples_per_token
            self.time_precision = 0.02
            self.max_length = MAX_LENGTH

        def encode(self, features: np.ndarray):
            if features.ndim == 2:
                features = np.expand_dims(features, 0)
            return self.model.encode(features)

    return OnnxWhisperModel()


def on_directml(model) -> bool:
    """Whether a loaded Whisper model is this engine on DirectML."""
    return getattr(getattr(model, "model", None), "device", None) == "directml"
