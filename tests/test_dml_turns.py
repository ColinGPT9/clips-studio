"""One DirectML model at a time in a process (#227, #296).

ONNX Runtime's DirectML sessions on one card share a command queue nobody
guards: two at work at once end the engine with an access violation, which no
fallback can catch. core.dml gives them turns. The fake ONNX Runtime here fails
whenever two threads are in it at the same moment, for every stage that uses
the card.
"""

from __future__ import annotations

import gc
import re
import subprocess
import sys
import threading
import time
import types
from collections import deque
from pathlib import Path

import pytest

from core import dml

ROOT = Path(__file__).resolve().parent.parent


class Card:
    """Counts who is on the card; `overlaps` lists every moment two were, and
    `outside` every use, frees included, by somebody whose turn it wasn't."""

    def __init__(self):
        self.overlaps, self.on_it, self.uses, self.outside, self.fail = [], [], [], [], False
        self.mutex = threading.Lock()

    def use(self, what, seconds=0.002):
        me = threading.get_ident()
        with self.mutex:
            if dml._TURN._owner != me:
                self.outside.append(what)
            self.overlaps += [(what, other) for thread, other in self.on_it if thread != me]
            self.on_it.append((me, what))
            self.uses.append(what)
        time.sleep(seconds)
        with self.mutex:
            self.on_it.remove((me, what))
        if self.fail and not what.startswith("free "):
            raise RuntimeError("887A0005 the GPU device instance has been suspended")


@pytest.fixture
def card(monkeypatch):
    """A fake onnxruntime whose sessions, tensors and frees all use the Card."""
    card = Card()

    class Value:
        def __init__(self, array, on_card):
            self.array, self.on_card = array, on_card

        def numpy(self):
            return self.array

        def __del__(self):
            if self.on_card:
                card.use("free tensor", 0.0002)

    class Binding:
        def __init__(self, session):
            self.session, self.outputs = session, []

        def bind_cpu_input(self, *_a):
            pass

        bind_ortvalue_input = bind_cpu_input

        def bind_output(self, name, device, _id=0):
            self.outputs.append((name, device))

        def get_outputs(self):
            return self.values

    class InferenceSession:
        def __init__(self, model, sess_options=None, providers=None):
            self.name = Path(str(model)).name
            card.use(f"make {self.name}")

        def get_providers(self):
            return [dml.PROVIDER, dml.CPU]

        def get_outputs(self):
            names = ["logits", "present.0.decoder.key", "cross_attentions.0"]
            return [types.SimpleNamespace(name=n, shape=[1, 1, 8]) for n in names]

        def io_binding(self):
            return Binding(self)

        def run(self, _names, feeds):
            card.use(f"run {self.name}")
            if not feeds:
                return []
            import numpy as np

            if "faces" in feeds:
                return [np.zeros(feeds["faces"].shape[0] * feeds["faces"].shape[1], np.float32)]
            if "logmel" in feeds:
                return [np.zeros((len(feeds["logmel"]), 527), np.float32)]
            return [np.zeros((1, 4, 2), np.float16)]

        def run_with_iobinding(self, binding):
            import numpy as np

            binding.values = [Value(np.zeros((1, 1, 8), np.float32), device != "cpu")
                              for _name, device in binding.outputs]
            card.use(f"run {self.name}")    # a run that fails has made some already

        def __del__(self):
            card.use(f"free {self.name}")

    fake = types.SimpleNamespace(
        InferenceSession=InferenceSession, SessionOptions=types.SimpleNamespace,
        ExecutionMode=types.SimpleNamespace(ORT_SEQUENTIAL=0),
        get_available_providers=lambda: [dml.PROVIDER, dml.CPU],
        OrtValue=types.SimpleNamespace(
            ortvalue_from_numpy=lambda array, *_a: (card.use("tensor to the card"), Value(array, True))[1]))
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)
    monkeypatch.setattr(dml, "_NEWEST", None)
    yield card
    dml._NEWEST = None


def together(*jobs):
    errors = []

    def safe(job):
        try:
            job()
        except BaseException as e:
            errors.append(e)

    threads = [threading.Thread(target=safe, args=(job,), daemon=True) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not any(t.is_alive() for t in threads), "a stage never got its turn"
    assert not errors, errors


def other_model():
    """Another stage at work on the card the whole time: loads, runs, frees."""
    for _ in range(12):
        session = dml.session("other.onnx", 0)
        for _ in range(3):
            session.run(None, {})
        del session


def whisper():
    np = pytest.importorskip("numpy")
    pytest.importorskip("faster_whisper")
    from transcription.dml_whisper import Encoded, OrtRunner

    runner = OrtRunner(Path("whisper"), "dml", 0)
    for _ in range(4):
        encoded = Encoded([runner.encode(np.zeros((1, 128, 3000), np.float32))[0]])
        encoded.on_device = [runner.to_device(encoded.hidden[0][None])]
        _logits, cache, cross = runner.first(np.array([[1]]), encoded.on_device[0], cross_layers=[0])
        assert list(cross) == [0]
        for _ in range(6):
            _logits, cache = runner.step(np.array([[1]]), cache)
        assert list(cache) == ["past.0.decoder.key"]


def speaker_detection():
    np = pytest.importorskip("numpy")
    from video import asd

    on_card = asd._DirectML(asd.open_directml("talknet.onnx", 0), "card")
    on_card.call_frames = 25
    for _ in range(4):
        on_card.scores(np.zeros((3, 100, 13), np.float32), np.zeros((3, 25, 112, 112), np.float32))


def game_sounds():
    np = pytest.importorskip("numpy")
    torch = pytest.importorskip("torch")
    from analysis import panns

    front = types.SimpleNamespace(logmel=lambda x: torch.zeros(len(x), 1, 201, 64))
    on_card = panns._DirectML(panns.open_directml("panns.onnx", 0), front, "card")
    for _ in range(15):
        on_card.probs(np.zeros((2, 10), np.float32))


@pytest.mark.parametrize("stage", [whisper, speaker_detection, game_sounds])
def test_no_stage_is_on_the_card_while_another_is(card, stage):
    pytest.importorskip("numpy")
    if stage is whisper:
        pytest.importorskip("faster_whisper")
    if stage is game_sounds:
        pytest.importorskip("torch")
    together(stage, other_model, stage)
    gc.collect()
    assert card.overlaps == [] and card.outside == []
    assert any(use.startswith("run other") for use in card.uses) and len(set(card.uses)) > 4
    assert not dml._DROPPED and dml._TURN._owner is None


class _ATurnEndsRightHere(deque):
    """What was let go of, with another stage's turn ending at the worst
    moment: right after something was handed over, before drop() goes on."""

    def append(self, held):
        super().append(held)
        together(lambda: dml._TURN.__enter__().__exit__())


def _let_go_of_whispers_cache():
    np = pytest.importorskip("numpy")
    pytest.importorskip("faster_whisper")
    from transcription.dml_whisper import OrtRunner

    runner = OrtRunner(Path("whisper"), "dml", 0)
    hidden = np.zeros((1, 1500, 8), np.float16)
    _logits, cache, _cross = runner.first(np.array([[1]]), hidden)
    del cache


def _let_go_of_the_encoders_output():
    np = pytest.importorskip("numpy")
    pytest.importorskip("faster_whisper")
    from transcription.dml_whisper import Encoded, OrtRunner

    runner = OrtRunner(Path("whisper"), "dml", 0)
    encoded = Encoded([np.zeros((1500, 8), np.float16)])
    encoded.on_device = [runner.to_device(encoded.hidden[0][None])]
    del encoded


def _let_go_of_a_session():
    session = dml.session("other.onnx", 0)
    dml.session("newest.onnx", 0)       # the newest is never freed (dml._NEWEST)
    del session


@pytest.mark.parametrize("let_go", [_let_go_of_whispers_cache, _let_go_of_the_encoders_output, _let_go_of_a_session])
def test_what_is_let_go_of_is_freed_in_a_turn_even_when_one_ends_just_then(card, monkeypatch, let_go):
    """Freed by the wrong thread, a tensor ends the engine now and then: the
    other stage took it from the list while its old owner still held it."""
    monkeypatch.setattr(dml, "_DROPPED", _ATurnEndsRightHere())
    let_go()
    gc.collect()
    assert any(use.startswith("free ") for use in card.uses)
    assert card.outside == []
    assert not dml._DROPPED and dml._TURN._owner is None


def test_what_is_let_go_of_while_a_turn_ends_does_not_stay_on_the_card(card, monkeypatch):
    """The holder has freed what there was and is about to leave; what comes
    in between is freed by it too, not by whoever uses the card next."""
    session = dml.session("other.onnx", 0)
    dml.session("newest.onnx", 0)
    leave = dml._Turns._leave
    late = [session]
    del session

    def leaving(self):
        if late and self._depth == 1:
            together(late.pop)          # another thread lets go of it just now
        leave(self)

    monkeypatch.setattr(dml._Turns, "_leave", leaving)
    with dml.turn():
        pass
    assert "free other.onnx" in card.uses and card.outside == []
    assert not dml._DROPPED and dml._TURN._owner is None


def test_the_tracker_and_the_sports_models_take_turns_too(card, monkeypatch):
    """Every YOLO model runs through one backend class: its real forward()."""
    torch = pytest.importorskip("torch")
    pytest.importorskip("ultralytics")
    from core import yolo

    cls = yolo._install()

    def track():
        backend = cls.__new__(cls)
        backend._dml_weight, backend._dml_device, backend._dml_sessions = "yolo.onnx", 0, {}
        backend.output_names, backend.use_io_binding = ["out"], False
        backend.format, backend.dynamic, backend.fp16 = "onnx", True, False
        for i in range(10):
            backend.forward(torch.zeros(1, 3, 32, 32 * (1 + i % 2)))

    monkeypatch.setattr(sys.modules["onnxruntime"].InferenceSession, "get_inputs",
                        lambda self: [types.SimpleNamespace(name="images", type="tensor(float)")], raising=False)
    together(track, other_model, track)
    assert card.overlaps == [] and "run yolo.onnx" in card.uses


def test_a_failed_run_gives_the_turn_back(card):
    session = dml.session("m.onnx", 0)
    card.fail = True
    with pytest.raises(RuntimeError, match="887A0005"):
        session.run(None, {})
    card.fail = False
    together(lambda: session.run(None, {}))


def _whisper_step_fails(card):
    np = pytest.importorskip("numpy")
    pytest.importorskip("faster_whisper")
    from transcription.dml_whisper import DmlWhisper, Encoded, OrtRunner, _guard

    engine = DmlWhisper.__new__(DmlWhisper)
    engine.runner = OrtRunner(Path("whisper"), "dml", 0)

    def transcribe():
        encoded = Encoded([np.zeros((1500, 8), np.float16)])
        _logits, cache, _cross = engine._first(np.array([[1]]), engine._hidden(encoded, 0))
        card.fail = True
        engine._step(np.array([[1]]), cache)

    return _guard(transcribe)


def _model_does_not_load(card):
    card.fail = True
    return lambda: dml.session("other.onnx", 0)


def _model_loads_nowhere(card):
    """ONNX Runtime then tries the processor, and raises the second error from the first."""
    ort = sys.modules["onnxruntime"]
    first_try = ort.InferenceSession

    def session(*args, **kwargs):
        try:
            return first_try(*args, **kwargs)
        except RuntimeError as first:
            raise RuntimeError("887A0005, and not on the processor either") from first

    ort.InferenceSession = session
    card.fail = True
    return lambda: dml.session("other.onnx", 0)


@pytest.mark.parametrize("failing", [_whisper_step_fails, _model_does_not_load, _model_loads_nowhere])
def test_what_a_failed_step_held_is_freed_in_its_turn(card, failing):
    """The error keeps the step's own tensors until the stage has dealt with
    it, for Whisper after a whole transcription on the processor."""
    run = failing(card)
    with pytest.raises(RuntimeError, match="887A0005"):
        run()
    card.fail = False
    gc.collect()
    assert any(use.startswith("free ") for use in card.uses)
    assert card.outside == []
    assert not dml._DROPPED and dml._TURN._owner is None


def test_a_run_inside_a_run_does_not_wait_for_itself(card):
    def nested():
        session = dml.session("m.onnx", 0)
        with dml.turn(), dml.turn():
            session.run(None, {})

    together(nested, nested)
    assert card.overlaps == [] and dml._TURN._depth == 0


def test_a_busy_stage_lets_others_in_after_each_step():
    """Python's own locks do not: the busy thread takes them straight back."""
    stop, waits = threading.Event(), []

    def busy():
        while not stop.is_set():
            with dml.turn():
                time.sleep(0.005)

    def other():
        try:
            for _ in range(30):
                start = time.perf_counter()
                with dml.turn():
                    waits.append(time.perf_counter() - start)
                time.sleep(0.001)
        finally:
            stop.set()

    together(busy, other)
    assert sorted(waits)[len(waits) // 2] < 0.1, waits


def test_letting_go_never_waits_and_the_holder_frees_it():
    freed = []

    class Tensor:
        def __del__(self):
            freed.append(threading.current_thread().name)

    in_turn, leave = threading.Event(), threading.Event()

    def holder():
        with dml.turn():
            in_turn.set()
            leave.wait(30)

    thread = threading.Thread(target=holder, name="holder")
    thread.start()
    assert in_turn.wait(30)
    dml.drop([Tensor()])  # returns although the card is busy
    assert freed == []
    leave.set()
    thread.join(30)
    assert freed == ["holder"]
    dml.drop([Tensor()])  # idle: at once, here
    assert freed == ["holder", threading.current_thread().name]


def test_an_interrupted_wait_leaves_the_queue(monkeypatch):
    turns = dml._Turns()

    class Ticket:
        """A lock whose second acquire (the wait) is interrupted."""

        def __init__(self, before):
            self.calls, self.before = 0, before

        def acquire(self):
            self.calls += 1
            if self.calls == 2:
                self.before()
                raise KeyboardInterrupt

        def release(self):
            pass

    for hand_over in (False, True):
        turns._owner, turns._depth = -1, 1  # some other thread holds it
        real = threading.Lock
        monkeypatch.setattr(dml.threading, "Lock", lambda go=hand_over: Ticket(turns._leave if go else lambda: None))
        with pytest.raises(KeyboardInterrupt):
            turns.__enter__()
        monkeypatch.setattr(dml.threading, "Lock", real)
        assert not turns._queue
        assert turns._owner == (None if hand_over else -1)


def test_only_core_dml_makes_directml_sessions():
    """A new stage must go through core.dml.session, or it would run beside
    the others. Everywhere else a session names the processor."""
    tracked = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True)
    if tracked.returncode != 0:
        pytest.skip("not a git checkout")
    for name in tracked.stdout.split():
        if name == "core/dml.py" or name.startswith("tests/"):
            continue
        code = (ROOT / name).read_text(encoding="utf-8")
        for call in re.finditer(r"\bInferenceSession\(", code):
            assert '["CPUExecutionProvider"]' in code[call.start():call.start() + 300], f"{name}: {call.group()}"
