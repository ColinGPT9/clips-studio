"""Whisper on DirectML: DmlWhisper gives faster-whisper what CTranslate2 gives it (#227, #296).

transcription/dml_whisper.py copies the four methods faster-whisper 1.2.1
calls on ctranslate2.models.Whisper (encode, generate, detect_language,
align). These tests drive its decoding rules, scores, language detection and
word alignment with a stand-in for the ONNX graphs (a scripted decoder), so
they need no model and no graphics card. The real graphs are checked on the
developer's RTX 3060 against CUDA (research notes, phase 1), and by the
opt-in test at the end when the model folder is given.
"""

import inspect
import os
import re
from pathlib import Path
from typing import ClassVar

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("faster_whisper")

from transcription import dml_whisper as dw  # noqa: E402

V = 51866
EOT, SOT, EN, TRANSCRIBE, NO_SPEECH, NO_TS, TS0, BLANK = 50257, 50258, 50259, 50360, 50363, 50364, 50365, 220
SOT_SEQ = [SOT, EN, TRANSCRIBE]


class Tok:
    """The few tokenizer calls DmlWhisper makes, with large-v3's ids."""

    special: ClassVar[dict] = {"<|endoftext|>": EOT, "<|startoftranscript|>": SOT, "<|notimestamps|>": NO_TS,
                               "<|nospeech|>": NO_SPEECH}

    def token_to_id(self, token):
        if token in self.special:
            return self.special[token]
        from faster_whisper.tokenizer import _LANGUAGE_CODES

        return 50259 + list(_LANGUAGE_CODES).index(token[2:-2])

    def encode(self, text, add_special_tokens=False):
        assert text == " "
        return type("E", (), {"ids": [BLANK]})()

    def id_to_token(self, i):
        return f"t{i}"


class Script:
    """A stand-in for the three graphs. The decoder's logits after a
    sequence are `want(sequence)`: a dict token -> logit over a floor of 0."""

    def __init__(self, want=None, cross=None):
        self.want = want or (lambda seq: {EOT: 10.0})
        self.cross = cross            # (sequence) -> [layers, heads, S, 1500]
        self.firsts, self.steps, self.encodes = [], 0, 0

    def _logits(self, seq):
        row = np.zeros(V, dtype=np.float32)
        for token, value in self.want(list(seq)).items():
            row[token] = value
        return row

    def encode(self, features):
        self.encodes += 1
        return np.zeros((features.shape[0], 1500, 8), dtype=np.float16)

    def to_device(self, array):
        return ("on the card", array)

    def first(self, ids, hidden, cross_layers=()):
        self.firsts.append((ids.copy(), hidden))
        logits = np.stack([np.stack([self._logits(row[:k + 1]) for k in range(len(row))]) for row in ids])
        cache = {"past.0.decoder.key": ids.copy()}
        cross = {i: self.cross(ids[0])[i][None] for i in cross_layers} if self.cross else {}
        return logits, cache, cross

    def step(self, ids, cache):
        self.steps += 1
        seqs = np.concatenate([cache["past.0.decoder.key"], ids], axis=1)
        logits = np.stack([self._logits(row)[None] for row in seqs])
        return logits, {"past.0.decoder.key": seqs}


def engine(script, **kw):
    return dw.DmlWhisper(script, Tok(), **kw)


def generate(eng, prompt=SOT_SEQ, **kw):
    enc = eng.encode(np.zeros((128, 3000), dtype=np.float32))
    kw.setdefault("suppress_tokens", [])
    return eng.generate(enc, [prompt], return_scores=True, return_no_speech_prob=True, **kw)[0]


def after(prompt_len, plan):
    """want(): emit plan[i] as the i-th generated token (strongly), then EOT."""
    def want(seq):
        i = len(seq) - prompt_len
        return {plan[i] if i < len(plan) else EOT: 20.0}
    return want


# ---- generate: greedy ------------------------------------------------------------


def test_greedy_returns_the_text_tokens_without_prompt_or_end_and_keeps_the_cache():
    script = Script(after(3, [TS0, 100, 200, TS0 + 50]))
    result = generate(engine(script))
    assert result.sequences_ids == [[TS0, 100, 200, TS0 + 50]]
    assert result.sequences == [[f"t{t}" for t in [TS0, 100, 200, TS0 + 50]]]
    assert len(script.firsts) == 1 and script.steps == 4          # the prompt once, then one token a step
    assert script.firsts[0][1][0] == "on the card"                 # the encoder output went to the card once


def test_the_score_is_the_cumulative_log_probability_with_the_end_over_the_length():
    script = Script(after(3, [TS0, 100, TS0 + 10]))
    eng = engine(script)
    result = generate(eng)
    # Recompute by hand: each step's log softmax of the processed logits.
    cum, generated, seq = 0.0, [], list(SOT_SEQ)
    for token in [TS0, 100, TS0 + 10, EOT]:
        processed, logprobs = eng._rules(script._logits(seq), generated, True, np.array([], dtype=np.int64),
                                         True, 50)
        assert np.allclose(logprobs, dw.log_softmax(processed.astype(np.float64)), atol=1e-5, equal_nan=True)
        cum += logprobs[token]
        seq.append(token)
        if token != EOT:
            generated.append(token)
    assert result.scores[0] == pytest.approx(cum / 3)
    # faster-whisper's own recovery: avg_logprob = score * len / (len + 1)
    assert result.scores[0] * 3 / 4 == pytest.approx(cum / 4)


def test_no_speech_probability_is_read_right_after_start_of_transcript_even_behind_hotwords():
    def want(seq):
        if seq[-1] == SOT:
            return {NO_SPEECH: 3.0}
        return {EOT: 30.0} if len(seq) > 6 else {TS0: 30.0}

    prompt = [50362, 1000, 1001, *SOT_SEQ]          # <|startofprev|> hotwords, then the sot sequence
    result = generate(engine(Script(want)), prompt=prompt)
    expect = np.exp(3.0) / (np.exp(3.0) + V - 1)
    assert result.no_speech_prob == pytest.approx(expect, rel=1e-6)


def test_blank_and_end_are_suppressed_on_the_first_step_and_listed_tokens_always():
    script = Script(lambda seq: {BLANK: 30.0, EOT: 29.0, 300: 28.0, 400: 27.0} if len(seq) == 3
                    else ({EOT: 30.0} if len(seq) > 4 else {300: 30.0, 400: 29.0}))
    no_ts = [*SOT_SEQ, NO_TS]
    script.want = lambda seq, w=script.want: w(seq[:3] + seq[4:]) if len(seq) >= 4 else w(seq)
    result = generate(engine(script), prompt=no_ts, suppress_tokens=[300])
    assert result.sequences_ids[0][0] == 400            # not blank, not EOT, not the suppressed 300


def test_timestamp_rules_first_token_is_a_timestamp_within_the_initial_limit():
    script = Script(lambda seq: {100: 30.0, TS0 + 80: 25.0, TS0 + 3: 20.0} if len(seq) == 3 else {EOT: 30.0})
    result = generate(engine(script), max_initial_timestamp_index=50)
    assert result.sequences_ids[0][0] == TS0 + 3         # text and a timestamp past 1.0 s are not allowed first


def test_timestamp_rules_pairs_and_no_going_back():
    # After "<|0.00|> text <|1.00|>" the model wants an earlier timestamp,
    # then text: the rules forbid timestamps below the last one and make a
    # second timestamp close the pair.
    plan = {3: {TS0: 30.0}, 4: {500: 30.0}, 5: {TS0 + 50: 30.0},
            6: {TS0 + 10: 30.0, TS0 + 50: 29.0, 600: 1.0},     # a new segment may start at the same time
            7: {TS0 + 40: 30.0, 700: 29.0},                      # but never earlier, and needs text now
            8: {EOT: 30.0}}
    result = generate(engine(Script(lambda seq: plan.get(len(seq), {EOT: 30.0}))))
    ids = result.sequences_ids[0]
    assert ids[:4] == [TS0, 500, TS0 + 50, TS0 + 50]
    assert ids[4] == 700


def test_timestamps_win_when_their_total_probability_beats_any_text_token():
    # No single timestamp beats text token 800, but all of them together do.
    def want(seq):
        if len(seq) == 5:
            row = dict.fromkeys(range(TS0 + 1, TS0 + 1500), 5.0)
            row[800] = 9.0
            return row
        return {3: {TS0: 30.0}, 4: {500: 30.0}}.get(len(seq), {EOT: 30.0})

    ids = generate(engine(Script(want))).sequences_ids[0]
    assert ids[:2] == [TS0, 500] and ids[2] > TS0


def test_generation_stops_at_max_length():
    script = Script(lambda seq: {TS0 if len(seq) == 3 else 900: 30.0})
    result = generate(engine(script), max_length=10, suppress_blank=False)
    assert len(SOT_SEQ) + len(result.sequences_ids[0]) == 10


def test_beam_search_and_repetition_options_are_refused_not_ignored():
    with pytest.raises(ValueError, match="beam_size"):
        generate(engine(Script()), beam_size=5)
    with pytest.raises(ValueError, match="repetition"):
        generate(engine(Script()), repetition_penalty=1.2)


# ---- generate: sampling for the temperature fallback --------------------------------------


def test_sampling_returns_the_best_of_n_first_and_is_repeatable():
    def want(seq):
        if len(seq) == 3:
            return {TS0: 30.0}
        if len(seq) == 4:
            return {1000: 2.0, 1001: 2.0, 1002: 2.0}
        return {EOT: 30.0}

    a = generate(engine(Script(want)), num_hypotheses=5, sampling_topk=0, sampling_temperature=1.0)
    b = generate(engine(Script(want)), num_hypotheses=5, sampling_topk=0, sampling_temperature=1.0)
    assert a.sequences_ids == b.sequences_ids and a.scores == b.scores
    assert len(a.sequences_ids) == 5 and a.scores == sorted(a.scores, reverse=True)


def test_sampling_runs_the_hypotheses_as_one_batch_from_host_memory():
    script = Script(after(3, [TS0, 100]))
    generate(engine(script), num_hypotheses=3, sampling_topk=0, sampling_temperature=0.5)
    ids, hidden = script.firsts[0]
    assert ids.shape[0] == 3 and isinstance(hidden, np.ndarray) and hidden.shape[0] == 3


# ---- detect_language ----------------------------------------------------------------------


def test_detect_language_is_a_softmax_over_language_tokens_most_likely_first():
    fr, en = Tok().token_to_id("<|fr|>"), Tok().token_to_id("<|en|>")
    script = Script(lambda seq: {fr: 5.0, en: 4.0, 100: 50.0})      # a text token never counts
    langs = engine(script).detect_language(engine(script).encode(np.zeros((128, 3000), np.float32)))[0]
    assert langs[0][0] == "<|fr|>" and langs[1][0] == "<|en|>"
    assert sum(p for _t, p in langs) == pytest.approx(1.0)
    assert langs[0][1] == pytest.approx(np.exp(5) / (np.exp(5) + np.exp(4) + 98))


# ---- align: openai-whisper's timing ----------------------------------------------------------


def dtw_reference(x):
    """openai-whisper timing.dtw_cpu, line for line."""
    n, m = x.shape
    cost = np.ones((n + 1, m + 1)) * np.inf
    trace = -np.ones((n + 1, m + 1))
    cost[0, 0] = 0
    for j in range(1, m + 1):
        for i in range(1, n + 1):
            c0, c1, c2 = cost[i - 1, j - 1], cost[i - 1, j], cost[i, j - 1]
            if c0 < c1 and c0 < c2:
                c, t = c0, 0
            elif c1 < c0 and c1 < c2:
                c, t = c1, 1
            else:
                c, t = c2, 2
            cost[i, j] = x[i - 1, j - 1] + c
            trace[i, j] = t
    i, j = trace.shape[0] - 1, trace.shape[1] - 1
    trace[0, :] = 2
    trace[:, 0] = 1
    result = []
    while i > 0 or j > 0:
        result.append((i - 1, j - 1))
        if trace[i, j] == 0:
            i -= 1
            j -= 1
        elif trace[i, j] == 1:
            i -= 1
        else:
            j -= 1
    result = np.array(result)[::-1, :].T
    return result[0], result[1]


@pytest.mark.parametrize("shape", [(1, 1), (1, 7), (7, 1), (5, 40), (30, 12), (17, 17)])
@pytest.mark.parametrize("ties", [False, True])
def test_dtw_matches_openai_whisper_including_ties(shape, ties):
    rng = np.random.default_rng(sum(shape))
    x = rng.integers(0, 3, shape).astype(float) if ties else rng.normal(size=shape)
    got, want = dw.dtw(x), dtw_reference(x)
    assert np.array_equal(got[0], want[0]) and np.array_equal(got[1], want[1])


def test_median_filter_matches_a_plain_reflect_padded_median():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(2, 3, 20))
    padded = np.pad(x, [(0, 0), (0, 0), (3, 3)], mode="reflect")
    want = np.stack([np.median(padded[..., k:k + 7], axis=-1) for k in range(20)], axis=-1)
    assert np.allclose(dw.median_filter(x, 7), want)
    short = rng.normal(size=(1, 1, 3))
    assert np.array_equal(dw.median_filter(short, 7), short)     # too short to filter: as openai-whisper


def test_align_follows_the_attention_down_the_audio_and_reports_token_probabilities():
    text = [1000, 1001, 1002, 1003]
    heads = ((0, 0), (0, 1))

    def cross(seq):
        # Row k of the decoded part attends around frame 100 * k.
        s = len(seq)
        att = np.full((1, 2, s, 1500), 1e-4, dtype=np.float32)
        for k in range(s):
            centre = 100 * max(0, k - 3)
            att[0, :, k, centre:centre + 20] = 1.0
        return att

    def want(seq):
        nxt = {len(SOT_SEQ) + 1 + i: t for i, t in enumerate(text)}
        return {nxt.get(len(seq), EOT): 8.0}

    eng = engine(Script(want, cross), alignment_heads=heads)
    enc = eng.encode(np.zeros((128, 3000), np.float32))
    result = eng.align(enc, SOT_SEQ, [text], 1200, median_filter_width=7)[0]
    pairs = np.array(result.alignments)
    jumps = np.pad(np.diff(pairs[:, 0]), (1, 0), constant_values=1).astype(bool)
    starts = pairs[:, 1][jumps]
    assert list(starts) == sorted(starts) and len(starts) == len(text) + 1
    assert pairs[:, 1].max() < 600                              # only the audio's own frames (1200 // 2)
    p = np.exp(8.0) / (np.exp(8.0) + EOT - 1)                   # softmax over text tokens only
    assert result.text_token_probs == pytest.approx([p] * 4, rel=1e-5)
    ids = eng.runner.firsts[-1][0][0].tolist()
    assert ids == [*SOT_SEQ, NO_TS, *text, EOT]


# ---- failures become DirectMLError ------------------------------------------------------------


def test_an_engine_failure_is_a_directml_error_but_a_wrong_call_is_not():
    class Broken(Script):
        def step(self, ids, cache):
            raise OSError("887A0005 the GPU device instance has been suspended")

    guarded = dw._GuardedEngine(engine(Broken(after(3, [TS0, 100]))))
    enc = guarded.encode(np.zeros((128, 3000), np.float32))
    with pytest.raises(dw.DirectMLError, match="DirectML failed"):
        guarded.generate(enc, [SOT_SEQ], suppress_tokens=[])
    with pytest.raises(ValueError):
        guarded.generate(enc, [SOT_SEQ], beam_size=5)
    assert guarded.device == "directml"


class NaNAfter(Script):
    """A card that starts returning NaN logits after `n` decoder steps, as a
    bad driver can, without raising anything itself."""

    def __init__(self, want, n=0, at="step", value=np.nan):
        super().__init__(want)
        self.n, self.at, self.value = n, at, value

    def first(self, ids, hidden, cross_layers=()):
        logits, cache, cross = super().first(ids, hidden, cross_layers)
        if self.at == "first":
            logits = np.full_like(logits, self.value)
        return logits, cache, cross

    def step(self, ids, cache):
        logits, cache = super().step(ids, cache)
        if self.at == "step" and self.steps > self.n:
            logits = np.full_like(logits, self.value)
        return logits, cache


@pytest.mark.parametrize("value", [np.nan, np.inf])
def test_nan_logits_from_a_step_are_a_directml_error_so_the_job_reruns_on_the_processor(value):
    guarded = dw._GuardedEngine(engine(NaNAfter(after(3, [TS0, 100, 200, 300, TS0 + 50]), n=2, value=value)))
    enc = guarded.encode(np.zeros((128, 3000), np.float32))
    with pytest.raises(dw.DirectMLError, match="non-finite logits"):
        guarded.generate(enc, [SOT_SEQ], suppress_tokens=[])
    # Sampling (the temperature fallback) hits it too, instead of numpy's
    # "Probabilities contain NaN".
    with pytest.raises(dw.DirectMLError, match="non-finite logits"):
        guarded.generate(enc, [SOT_SEQ], suppress_tokens=[], sampling_topk=0, sampling_temperature=0.4,
                         num_hypotheses=2)


def test_nan_logits_from_the_first_pass_are_a_directml_error_in_every_method():
    guarded = dw._GuardedEngine(engine(NaNAfter(after(3, [TS0, 100]), at="first")))
    enc = guarded.encode(np.zeros((128, 3000), np.float32))
    with pytest.raises(dw.DirectMLError, match="non-finite logits"):
        guarded.generate(enc, [SOT_SEQ], suppress_tokens=[])
    with pytest.raises(dw.DirectMLError, match="non-finite logits"):
        guarded.detect_language(enc)
    with pytest.raises(dw.DirectMLError, match="non-finite logits"):
        guarded.align(enc, SOT_SEQ, [[100, 200]], 1200)


def test_finite_logits_still_decode_and_a_wrong_call_still_shows_as_itself():
    guarded = dw._GuardedEngine(engine(NaNAfter(after(3, [TS0, 100, TS0 + 50]), n=1000)))
    enc = guarded.encode(np.zeros((128, 3000), np.float32))
    assert guarded.generate(enc, [SOT_SEQ], suppress_tokens=[])[0].sequences_ids == [[TS0, 100, TS0 + 50]]
    with pytest.raises(TypeError):
        guarded.generate(enc)


# ---- where the files are --------------------------------------------------------------------


def test_the_model_folder_is_the_env_then_the_setting_then_the_data_folder(tmp_path, monkeypatch):
    monkeypatch.delenv(dw.ENV_DIR, raising=False)
    data = tmp_path / "data"
    config = {"paths": {"data_dir": str(data)}}
    assert dw.onnx_dir(config) == data / "models" / "whisper-onnx" / "large-v3-turbo"
    config["whisper"] = {"onnx_dir": str(tmp_path / "mine")}
    assert dw.onnx_dir(config) == tmp_path / "mine"
    monkeypatch.setenv(dw.ENV_DIR, str(tmp_path / "env"))
    assert dw.onnx_dir(config) == tmp_path / "env"


def test_missing_files_are_listed_and_the_message_names_the_folder(tmp_path):
    (tmp_path / "encoder.onnx").write_bytes(b"x")
    assert dw.missing_files(tmp_path) == ["decoder.onnx", "decoder_with_past.onnx", "tokenizer.json",
                                          "preprocessor_config.json"]
    assert str(tmp_path) in dw.missing_message(tmp_path) and "GB" in dw.missing_message(tmp_path)
    with pytest.raises(FileNotFoundError, match=r"decoder\.onnx"):
        dw.make_model(tmp_path, 0)


def test_metacommands_are_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv(dw.ENV_METACOMMANDS, raising=False)
    assert dw.metacommands_off({}) and dw.metacommands_off(None)
    assert not dw.metacommands_off({"whisper": {"directml_metacommands": True}})
    monkeypatch.setenv(dw.ENV_METACOMMANDS, "1")
    assert not dw.metacommands_off({})
    monkeypatch.setenv(dw.ENV_METACOMMANDS, "0")
    assert dw.metacommands_off({"whisper": {"directml_metacommands": True}})


def test_alignment_heads_come_from_the_folder_when_it_lists_them(tmp_path):
    assert dw._alignment_heads(tmp_path) == dw.TURBO_ALIGNMENT_HEADS
    (tmp_path / "generation_config.json").write_text('{"alignment_heads": [[1, 2], [3, 4]]}')
    assert dw._alignment_heads(tmp_path) == ((1, 2), (3, 4))


# ---- the faster-whisper contract ---------------------------------------------------------------


def test_faster_whisper_calls_only_what_dmlwhisper_has():
    """faster-whisper is pinned (requirements.txt); if a new version calls
    something else on its engine, or builds WhisperModel differently, this
    fails before a user's transcription does."""
    import faster_whisper
    from faster_whisper import transcribe as fw

    assert faster_whisper.__version__ == "1.2.1"
    source = inspect.getsource(fw)
    model_class = inspect.getsource(fw.WhisperModel)
    used = set(re.findall(r"self\.model\.(\w+)", model_class))
    used |= set(re.findall(r"self\.model\.model\.(\w+)", source))
    offered = {"encode", "generate", "detect_language", "align", "is_multilingual", "n_mels", "device",
               "device_index", "num_languages"}
    assert used <= offered, used - offered
    init = inspect.getsource(fw.WhisperModel.__init__)
    for attr in ("logger", "model", "hf_tokenizer", "feat_kwargs", "feature_extractor", "input_stride",
                 "num_samples_per_token", "frames_per_second", "tokens_per_second", "time_precision",
                 "max_length"):
        assert f"self.{attr} =" in init or f"self.{attr}:" in init, attr
    assigned = set(re.findall(r"self\.(\w+)\s*[:=]", init))
    assert assigned <= {"logger", "model", "hf_tokenizer", "feat_kwargs", "feature_extractor", "input_stride",
                        "num_samples_per_token", "frames_per_second", "tokens_per_second", "time_precision",
                        "max_length"}, assigned


def test_requirements_pin_faster_whisper_exactly():
    text = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^faster-whisper==1\.2\.1\b", text, re.MULTILINE)


# ---- the real model, opt-in ----------------------------------------------------------------------

REAL_DIR = os.environ.get("CLIPS_KITTY_TEST_WHISPER_ONNX")
REAL_CLIP = os.environ.get("CLIPS_KITTY_TEST_SPEECH_CLIP")


@pytest.mark.skipif(not (REAL_DIR and REAL_CLIP), reason="set CLIPS_KITTY_TEST_WHISPER_ONNX and "
                                                         "CLIPS_KITTY_TEST_SPEECH_CLIP to run the real model")
def test_a_real_clip_transcribes_on_directml_with_word_timings():
    from core import dml, gpu

    if not dml.available():
        pytest.skip("this ONNX Runtime has no DirectML")
    gpu._reset_backend()
    os.environ[gpu.BACKEND_ENV] = "directml"
    try:
        kind, card, index = gpu.gpu_backend()
    finally:
        os.environ.pop(gpu.BACKEND_ENV, None)
        gpu._reset_backend()
    if kind != "directml":
        pytest.skip(f"DirectML did not start: {card}")
    model = dw.make_model(Path(REAL_DIR), index)
    assert dw.on_directml(model)
    segments, info = model.transcribe(REAL_CLIP, beam_size=1, vad_filter=True, condition_on_previous_text=False,
                                      word_timestamps=True)
    segments = list(segments)
    words = [w for s in segments for w in s.words]
    assert info.language == "en" and len(words) >= 20
    starts = [w.start for w in words]
    assert starts == sorted(starts) and all(w.end >= w.start for w in words)
    assert words[-1].end <= info.duration + 0.5
