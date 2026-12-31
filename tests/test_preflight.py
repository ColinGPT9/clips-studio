"""Can this install actually make a clip?

An installed copy can be half-ready in ways a checkout never is: no FFmpeg,
no Ollama, no model, no disk. Each of those used to surface as a stack trace
deep inside a pipeline stage, twenty minutes into a video.

Nothing in preflight may raise — a check that fails to run is reported as a
failed check, because a crashing health check is worse than no health check.
"""

import sys

import pytest

from core import preflight


def test_a_failing_check_never_raises(monkeypatch):
    """Ollama unreachable is the normal case on a fresh install, not an
    exception."""
    import requests

    def boom(*a, **k):
        raise requests.ConnectionError("nothing listening")

    monkeypatch.setattr(requests, "get", boom)
    checks = preflight.check_ollama("http://localhost:11434", "gemma:7b")

    assert checks[0].name == "ollama"
    assert checks[0].ok is False
    assert checks[0].fix, "a failed check must tell the user what to do"


def test_a_runtime_still_starting_up_is_not_reported_as_a_crash(monkeypatch):
    """#280: the bundled runtime accepts connections before it answers (it
    looks at the graphics card first). A read timeout then means "starting",
    not "did not start, please report it"."""
    import requests

    def slow(*a, **k):
        raise requests.exceptions.ReadTimeout("read timed out")

    monkeypatch.setattr(requests, "get", slow)
    monkeypatch.setattr(preflight, "has_bundled_ollama", lambda: True)
    check = preflight.check_ollama("http://localhost:11435", "gemma:7b")[0]

    assert check.ok is False
    assert check.detail == "starting up"
    assert "report" not in check.fix.lower()
    assert "again by itself" in check.fix.lower()
    assert "install" not in check.fix.lower()
    assert "ollama.com" not in check.fix.lower()


def test_the_fix_text_is_written_for_a_creator(monkeypatch):
    """A checkout borrows the developer's own Ollama, so the advice is the
    familiar one: go and install it."""
    import requests

    monkeypatch.setattr(requests, "get", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(preflight, "has_bundled_ollama", lambda: False)
    check = preflight.check_ollama("http://localhost:11434", "gemma:7b")[0]

    # Not a stack trace, not a module name — something to actually do.
    # Checks for "ollama" rather than the domain: the point of the test is
    # that the text names the thing to go and get, and matching a bare
    # hostname here reads to a scanner like a (broken) URL check.
    assert "ollama" in check.fix.lower()


def test_an_installed_copy_is_never_told_to_go_and_install_anything(monkeypatch):
    """The whole point of bundling the runtime. Sending a creator to
    ollama.com when the app already ships Ollama is worse than saying nothing:
    they install a second copy, it binds a different port, and the app still
    doesn't work."""
    import requests

    monkeypatch.setattr(requests, "get", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(preflight, "has_bundled_ollama", lambda: True)
    check = preflight.check_ollama("http://localhost:11435", "gemma:7b")[0]

    assert check.fix, "a failed check must still tell the user something"
    assert "ollama.com" not in check.fix.lower()
    assert "install" not in check.fix.lower()


def test_a_model_that_is_missing_never_suggests_the_command_line(monkeypatch):
    """`ollama pull` from a terminal talks to the default port and the default
    model folder — neither of which is the bundled runtime's. The download
    would appear to succeed and the app would still report the model missing."""
    import requests

    class Response:
        @staticmethod
        def raise_for_status() -> None:
            """A 200: there is nothing to raise."""

        @staticmethod
        def json() -> dict:
            return {"models": []}

    monkeypatch.setattr(requests, "get", lambda *a, **k: Response())
    monkeypatch.setattr(preflight, "has_bundled_ollama", lambda: True)
    model = preflight.check_ollama("http://localhost:11435", "gemma:7b")[1]

    assert model.name == "model"
    assert model.ok is False
    assert "ollama pull" not in model.fix.lower()


def _ollama_with(monkeypatch, installed: list[str]) -> None:
    """Stub Ollama as holding exactly `installed`."""
    import requests

    class Response:
        @staticmethod
        def raise_for_status() -> None:
            """A 200."""

        @staticmethod
        def json() -> dict:
            return {"models": [{"name": n, "size": 3_000_000_000} for n in installed]}

    monkeypatch.setattr(requests, "get", lambda *a, **k: Response())
    monkeypatch.setattr(preflight, "has_bundled_ollama", lambda: True)


def test_the_microsoft_certification_scenario(monkeypatch):
    """The submission failed 10.1.2.10 "Unusable Feature: Install AI Model".

    A reviewer on a laptop with no graphics card let setup download the model
    it recommended for that hardware — gemma3:4b — watched it reach 100%, and
    was still told "gemma:7b not installed". The runtime line said one model
    was installed directly above it, which is what made the app look broken.

    The check was asking whether one specific tag was present. It must ask
    whether anything can run, because setup downloads what suits the machine
    and settings.yaml ships the tag that suits an 8 GB card.
    """
    _ollama_with(monkeypatch, ["gemma3:4b"])
    model = preflight.check_ollama("http://localhost:11434", "gemma:7b")[1]

    assert model.ok is True, "this is the exact assertion that failed certification"
    assert model.detail == "gemma3:4b installed"
    assert "gemma:7b" not in model.detail, "must not name a model nobody chose"


@pytest.mark.parametrize(
    "installed, expected, why",
    [
        ([], False, "nothing installed is the only real failure"),
        (["gemma3:4b"], True, "the model the reviewer actually downloaded"),
        (["gemma:7b"], True, "the shipped default still works"),
        (["qwen3:8b"], True, "not a Gemma at all, and still fine"),
        (["mistral-nemo:12b"], True, "any installed Ollama model counts"),
        (["gemma3:4b", "gemma:7b"], True, "several installed"),
    ],
)
def test_the_check_is_model_agnostic(monkeypatch, installed, expected, why):
    """gemma:7b being absent must never fail the check on its own.

    It is the default in settings.yaml, so it is the tag most likely to be
    configured and missing at once — which is precisely the combination that
    failed the Store review.
    """
    _ollama_with(monkeypatch, installed)
    model = preflight.check_ollama("http://localhost:11434", "gemma:7b")[1]
    assert model.ok is expected, why


def test_the_check_reads_live_state_rather_than_remembering(monkeypatch):
    """Install then remove: the verdict has to follow the machine, not a cached
    success from earlier in the session."""
    _ollama_with(monkeypatch, ["gemma3:4b"])
    assert preflight.check_ollama("http://localhost:11434", "gemma:7b")[1].ok is True

    _ollama_with(monkeypatch, [])
    gone = preflight.check_ollama("http://localhost:11434", "gemma:7b")[1]
    assert gone.ok is False
    assert gone.detail == "no AI model installed"


def test_no_model_says_no_model_rather_than_naming_one(monkeypatch):
    """"gemma:7b not installed" reads as "this app needs a thing you do not
    have". "No AI model installed" is the true statement, and the action that
    follows it — open the Models page — works whatever the hardware."""
    _ollama_with(monkeypatch, [])
    model = preflight.check_ollama("http://localhost:11434", "gemma:7b")[1]

    assert model.ok is False
    assert "gemma" not in model.detail.lower()
    assert "Models page" in model.fix


def test_the_pipeline_loads_the_model_the_check_promised(monkeypatch):
    """A green check has to mean the model that will load is present.

    Reporting gemma3:4b as usable while the pipeline still builds a gemma:7b
    backend would move the failure out of setup and into the first video —
    still an unusable feature, just found later.
    """
    pytest.importorskip("numpy", reason="core.pipeline imports numpy, which CI does not install")
    from core.pipeline import _with_usable_model

    monkeypatch.setattr(
        "llm.manager.installed_models",
        lambda host: [{"name": "gemma3:4b", "size_gb": 3.3}],
    )
    resolved = _with_usable_model({"backend": "ollama/gemma:7b"})
    assert resolved["backend"] == "ollama/gemma3:4b"


def test_an_installed_model_is_left_alone(monkeypatch):
    """The fallback must not second-guess a choice that works — a 12 GB card
    running gemma3:12b keeps it, rather than being pulled to a smaller one."""
    pytest.importorskip("numpy", reason="core.pipeline imports numpy, which CI does not install")
    from core.pipeline import _with_usable_model

    monkeypatch.setattr(
        "llm.manager.installed_models",
        lambda host: [{"name": "gemma3:4b", "size_gb": 3.3},
                      {"name": "gemma3:12b", "size_gb": 8.1}],
    )
    cfg = {"backend": "ollama/gemma3:12b"}
    assert _with_usable_model(cfg)["backend"] == "ollama/gemma3:12b"


@pytest.mark.parametrize(
    "configured, installed, expected",
    [
        ("gemma3", ["gemma3:12b"], "gemma3:12b"),
        ("ollama/gemma3", ["gemma3:12b"], "gemma3:12b"),
        ("gemma3", ["gemma3:12b", "gemma3:latest"], "gemma3:latest"),  # what Ollama loads for "gemma3"
        ("gemma3:12b", ["gemma3:4b", "gemma3:12b"], "gemma3:12b"),
        ("ollama/gemma:7b", ["qwen3:8b", "gemma:7b"], "gemma:7b"),
    ],
)
def test_the_model_resolved_is_always_one_ollama_listed(monkeypatch, configured, installed, expected):
    """#149: a family in settings ("gemma3") came back as itself, the bare
    family. Ollama reads that as gemma3:latest, which wasn't pulled, and the
    job ended in a 404 after the download and the transcription."""
    from llm.manager import resolve_usable_model

    _ollama_with(monkeypatch, installed)
    assert resolve_usable_model("http://localhost:11434", configured) == expected


@pytest.mark.parametrize("installed", [["gemma3:27b", "gemma3:4b"], ["gemma3:4b", "gemma3:27b"]])
def test_a_family_takes_its_smallest_recommended_member_whatever_was_pulled_last(monkeypatch, installed):
    """Ollama lists the most recently pulled first. Taking its first member of
    the family gave a small card the 27b whenever that was pulled second."""
    from llm.manager import resolve_usable_model

    _ollama_with(monkeypatch, installed)
    assert resolve_usable_model("http://localhost:11434", "gemma3") == "gemma3:4b"


def test_a_family_the_recommendations_dont_list_still_loads_a_member(monkeypatch):
    from llm.manager import resolve_usable_model

    _ollama_with(monkeypatch, ["mistral-nemo:12b", "qwen3:14b", "qwen3:8b"])
    # Not in the recommendations: the first one Ollama lists, as the docstring says.
    assert resolve_usable_model("http://localhost:11434", "qwen3") == "qwen3:14b"


def test_the_check_names_the_model_a_job_will_load(monkeypatch):
    """With a family in settings the check said "gemma3 installed", while a
    job loaded gemma3:12b, and before #149 that same bare name was the 404."""
    _ollama_with(monkeypatch, ["gemma3:12b"])
    model = preflight.check_ollama("http://localhost:11434", "gemma3")[1]
    assert model.ok is True
    assert model.detail == "gemma3:12b installed"


@pytest.mark.parametrize(
    "installed, expected",
    [
        (["qwen3:8b", "gemma3:12b", "gemma3:4b"], "gemma3:4b"),  # first in RECOMMENDATIONS
        (["qwen3:8b", "mistral-nemo:12b"], "qwen3:8b"),          # none of them: Ollama's first
        ([], None),
    ],
)
def test_a_missing_choice_still_falls_back_as_before(monkeypatch, installed, expected):
    from llm.manager import resolve_usable_model

    _ollama_with(monkeypatch, installed)
    assert resolve_usable_model("http://localhost:11434", "gemma:7b") == expected


def test_a_family_in_settings_loads_the_model_ollama_has(monkeypatch):
    pytest.importorskip("numpy", reason="core.pipeline imports numpy, which CI does not install")
    from core.pipeline import _with_usable_model

    monkeypatch.setattr(
        "llm.manager.installed_models",
        lambda host: [{"name": "gemma3:12b", "size_gb": 8.1}],
    )
    assert _with_usable_model({"backend": "ollama/gemma3"})["backend"] == "ollama/gemma3:12b"


def test_a_family_installed_as_latest_is_left_as_it_is(monkeypatch, capsys):
    """Ollama loads a bare family name as ":latest": the same model, so the
    job's log doesn't say it isn't installed."""
    pytest.importorskip("numpy", reason="core.pipeline imports numpy, which CI does not install")
    from core.pipeline import _with_usable_model

    monkeypatch.setattr("llm.manager.installed_models", lambda host: [{"name": "gemma3:latest", "size_gb": 3.3}])
    cfg = {"backend": "ollama/gemma3"}
    assert _with_usable_model(cfg) is cfg
    assert "not installed" not in capsys.readouterr().out


def test_absent_whisper_weights_warn_without_blocking(monkeypatch):
    """The silent failure this check exists for. faster-whisper can still
    fetch the weights and produce a correct transcript, so refusing to run
    would be wrong — but it happens with no progress bar, minutes into a job,
    and is indistinguishable from a hang. Say so instead."""
    monkeypatch.setattr(preflight, "bundled_whisper_sizes", list)
    check = preflight.check_whisper("auto")

    assert check.ok is False
    assert check.blocking is False
    assert check.fix, "the user should be told the pause is coming"


def test_auto_needs_both_sizes(monkeypatch):
    """`auto` picks large-v3-turbo on a GPU and small on CPU, and which one
    this machine turns out to be isn't known until load time. Half the pair
    bundled means half of all installs still download one silently."""
    monkeypatch.setattr(preflight, "bundled_whisper_sizes", lambda: ["small"])
    check = preflight.check_whisper("auto")

    assert check.ok is False
    assert "large-v3-turbo" in check.fix


def test_a_forced_size_only_needs_that_size(monkeypatch):
    """Someone who pinned whisper.model shouldn't be warned about weights for
    a size the app will never load."""
    monkeypatch.setattr(preflight, "bundled_whisper_sizes", lambda: ["small"])
    check = preflight.check_whisper("small")

    assert check.ok is True
    assert check.fix == ""


def test_gpu_absence_is_not_blocking():
    """The app works on CPU, just slowly. Reporting that as a hard failure
    would tell people it is broken when it is not."""
    check = preflight.check_gpu()
    assert check.blocking is False


def test_an_intel_gpu_is_reported_as_usable(monkeypatch):
    """Issue #227: an Arc B580 was reported as "no GPU" and silently ran on
    CPU. A working XPU build must show the card and its VRAM."""
    monkeypatch.setattr("core.gpu.gpu_status",
                        lambda: ("xpu", "Intel(R) Arc(TM) B580 Graphics"))
    monkeypatch.setattr("core.gpu.total_vram_gb", lambda device=None: 12.0)

    check = preflight.check_gpu()
    assert check.ok is True
    assert check.blocking is False
    assert "Intel" in check.detail and "B580" in check.detail
    assert "12 GB" in check.detail


def test_intel_hardware_without_xpu_says_so_instead_of_no_gpu(monkeypatch):
    """Detecting the card is not the same as having a backend for it. The
    installed CUDA build has no XPU support, and saying "no GPU detected"
    sends the owner looking for a hardware fault that is not there."""
    from core.gpu import NO_GPU

    monkeypatch.setattr("core.gpu.gpu_status", lambda: ("cpu", NO_GPU))
    monkeypatch.setattr("core.gpu.intel_gpu_name",
                        lambda: "Intel(R) Arc(TM) B580 Graphics")

    check = preflight.check_gpu()
    assert check.ok is False
    assert check.blocking is False
    assert "Intel" in check.detail and "B580" in check.detail
    assert "CPU" in check.detail
    assert "XPU" in check.fix
    assert "CTranslate2" in check.fix, "transcription's limit must not be implied away"


def _cpu_with_adapter(monkeypatch, adapter, *, frozen=False, xpu_torch=False):
    from core.gpu import NO_GPU

    asked = []

    def name():
        asked.append(True)
        return adapter

    monkeypatch.setattr("core.gpu.gpu_status", lambda: ("cpu", NO_GPU))
    monkeypatch.setattr("core.gpu.intel_gpu_name", name)
    monkeypatch.setattr("core.gpu.xpu_torch_installed", lambda: xpu_torch)
    monkeypatch.setattr(preflight.sys, "frozen", frozen, raising=False)
    return asked


_PLAIN_NO_GPU = ("Clips Kitty works without a GPU, but processing is much "
                 "slower. An NVIDIA GPU gives the biggest speed-up.")


@pytest.mark.parametrize("adapter", ["Intel(R) UHD Graphics 630",
                                     "Intel(R) Arc(TM) B580 Graphics"])
def test_the_installed_app_keeps_the_plain_no_gpu_text(monkeypatch, adapter):
    """The installer ships CUDA PyTorch and the Store app CPU PyTorch; no
    installed build can use an Intel GPU. Pointing its owner at an XPU build
    would send them after one that does not exist, so the text stays the
    original, and Windows is not even asked."""
    asked = _cpu_with_adapter(monkeypatch, adapter, frozen=True)

    check = preflight.check_gpu()
    assert check.fix == _PLAIN_NO_GPU
    assert "Intel" not in check.detail
    assert not asked, "the installed app's preflight must not start PowerShell"


def test_an_ordinary_intel_igpu_from_source_keeps_the_plain_text(monkeypatch):
    """A UHD 630 (the minimum-spec i3-9100) is not an XPU device: Intel's
    PyTorch does not run on it, so naming it would promise a speed-up it
    cannot give."""
    _cpu_with_adapter(monkeypatch, "Intel(R) UHD Graphics 630")

    check = preflight.check_gpu()
    assert check.fix == _PLAIN_NO_GPU
    assert "UHD" not in check.detail


def test_xpu_pytorch_from_source_names_any_intel_adapter(monkeypatch):
    """Someone who installed Intel's PyTorch has chosen that path, so the
    card it found nothing on is worth naming whatever its family."""
    _cpu_with_adapter(monkeypatch, "Intel(R) Iris(R) Xe Graphics", xpu_torch=True)

    check = preflight.check_gpu()
    assert "Iris" in check.detail
    assert "from source" in check.fix


def test_no_text_points_at_a_clips_kitty_xpu_build(monkeypatch):
    """No such build exists. Every Intel branch must say "from source"."""
    _cpu_with_adapter(monkeypatch, "Intel(R) Arc(TM) B580 Graphics")
    arc = preflight.check_gpu()
    monkeypatch.setattr("core.gpu.gpu_status",
                        lambda: ("cpu", "Intel(R) Arc(TM) B580 Graphics found, "
                                        "but an XPU test inference failed (RuntimeError)"))
    broken = preflight.check_gpu()

    for check in (arc, broken):
        assert "Clips Kitty build" not in check.fix
        assert "from source" in check.fix or "reinstall Intel's PyTorch" in check.fix


@pytest.mark.parametrize("frozen", [False, True])
@pytest.mark.parametrize("device", ["cuda", "xpu"])
def test_a_session_pinned_to_the_cpu_says_restart_and_never_blames_the_build(monkeypatch, device, frozen):
    """mark_gpu_unusable() pins the process after the card failed mid-session.
    The card worked at start-up, so the advice is a restart, not "wait for a
    newer build" or "reinstall PyTorch"."""
    from core import gpu

    monkeypatch.setattr(gpu, "_DEVICE", device)
    monkeypatch.setattr(gpu, "_REASON", "test card")
    monkeypatch.setattr(gpu, "_PINNED_REASON", None)
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(gpu, "intel_gpu_name", lambda: "Intel(R) Arc(TM) B580 Graphics")
    gpu.mark_gpu_unusable(f"tracking model could not run on {device.upper()}")

    check = preflight.check_gpu()
    assert check.ok is False and check.blocking is False
    assert check.detail == f"tracking model could not run on {device.upper()} — running on CPU"
    assert "Restart Clips Kitty" in check.fix
    for blame in ("build", "PyTorch", "driver", "newer CUDA"):
        assert blame not in check.fix


def test_the_same_reason_without_a_pin_keeps_the_old_text(monkeypatch):
    from core import gpu

    monkeypatch.setattr(gpu, "_PINNED_REASON", None)
    monkeypatch.setattr("core.gpu.gpu_status",
                        lambda: ("cpu", "tracking model could not run on CUDA"))
    assert "Restart" not in preflight.check_gpu().fix


def test_disk_is_not_blocking(tmp_path):
    check = preflight.check_disk(tmp_path)
    assert check.blocking is False
    assert check.detail


def test_disk_check_survives_a_missing_directory(tmp_path):
    """data_dir does not exist yet on a first run."""
    check = preflight.check_disk(tmp_path / "not" / "created" / "yet")
    assert check.name == "disk"


def test_a_missing_built_in_voice_warns_without_blocking(monkeypatch, tmp_path):
    """Clipping needs no voice, so its absence never stops a creator, and a
    checkout is told the one command that fetches it."""
    from voice import kokoro_files
    from voice.engines import kokoro

    monkeypatch.setattr(kokoro, "installed", lambda: True)
    monkeypatch.setattr(kokoro_files, "find", lambda: None)
    check = preflight.check_voice()
    assert check.name == "voice" and not check.ok and not check.blocking
    assert check.detail == "Voice files missing." and check.fix == "Run: python scripts/fetch_kokoro.py"

    # An installed copy has no command line to send anyone to.
    monkeypatch.setattr(preflight.sys, "frozen", True, raising=False)
    fix = preflight.check_voice().fix
    assert "python" not in fix and "pip" not in fix and fix


def test_the_voice_check_looks_at_sizes_and_reads_no_file(monkeypatch, tmp_path):
    """The check runs when the app opens: it must not hash 354 MB. A file of
    the wrong size is reported; the SHA-256 check happens before loading."""
    from voice import kokoro_files
    from voice.engines import kokoro

    monkeypatch.setattr(kokoro, "installed", lambda: True)
    monkeypatch.setattr(kokoro_files, "find", lambda: tmp_path)
    monkeypatch.setattr(kokoro_files, "sha256", lambda path: pytest.fail("the check hashed a file"))
    small = tuple((name, label, url, sha, 3) for name, label, url, sha, _size in kokoro_files.FILES)
    monkeypatch.setattr(kokoro_files, "FILES", small)
    for name, *_rest in small:
        (tmp_path / name).write_bytes(b"abc")
    check = preflight.check_voice()
    assert check.ok and check.detail == "Built-in voice ready" and not check.fix

    (tmp_path / small[0][0]).write_bytes(b"abcd")
    check = preflight.check_voice()
    assert not check.ok and not check.blocking and small[0][0] in check.detail


def test_a_copy_without_the_voice_runtime_says_so(monkeypatch):
    from voice.engines import kokoro

    monkeypatch.setattr(kokoro, "installed", lambda: False)
    check = preflight.check_voice()
    assert not check.ok and not check.blocking and "not installed" in check.detail


def test_the_voice_check_never_takes_the_others_down(monkeypatch, tmp_path):
    monkeypatch.setattr(preflight, "check_voice", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    pf = preflight.run({"paths": {"data_dir": str(tmp_path)}, "model": "gemma:7b"})
    names = {c.name for c in pf.checks}
    assert "voice" not in names and {"ffmpeg", "gpu", "disk"} <= names


def test_ready_ignores_non_blocking_failures():
    """No GPU and a full-ish disk should not stop someone clipping."""
    pf = preflight.Preflight(
        checks=[
            preflight.Check(name="ffmpeg", ok=True),
            preflight.Check(name="gpu", ok=False, blocking=False),
            preflight.Check(name="disk", ok=False, blocking=False),
        ]
    )
    assert pf.ready is True


def test_ready_is_false_when_something_blocking_is_missing():
    pf = preflight.Preflight(
        checks=[
            preflight.Check(name="ffmpeg", ok=True),
            preflight.Check(name="ollama", ok=False, blocking=True),
        ]
    )
    assert pf.ready is False


def test_as_dict_shape_matches_what_the_wizard_reads():
    pf = preflight.Preflight(checks=[preflight.Check(name="ffmpeg", ok=True, detail="8.1")])
    payload = pf.as_dict()

    assert set(payload) == {"ready", "checks"}
    assert set(payload["checks"][0]) == {"name", "ok", "detail", "fix", "blocking"}


def test_full_run_reports_every_area(tmp_path):
    """The wizard shows these by name; losing one would silently stop
    checking something."""
    pf = preflight.run({"paths": {"data_dir": str(tmp_path)}, "model": "gemma:7b"})
    names = {c.name for c in pf.checks}
    assert {"ffmpeg", "ffprobe", "ollama", "gpu", "disk"} <= names


def test_model_is_only_reported_when_ollama_can_be_asked(tmp_path):
    """With Ollama down there is no honest answer about which models are
    installed, so no model row is invented — the actionable thing is
    "install Ollama", and a second row guessing about models would only
    compete with it.

    This differs by machine: a developer usually has Ollama running and a
    fresh install does not, so both cases are pinned here.
    """
    pf = preflight.run({"paths": {"data_dir": str(tmp_path)}, "model": "gemma:7b"})
    by_name = {c.name: c for c in pf.checks}

    if by_name["ollama"].ok:
        assert "model" in by_name, "Ollama is up, so the model must be reported on"
    else:
        assert "model" not in by_name, "cannot claim anything about models here"
        assert by_name["ollama"].blocking, "no AI at all is a blocking problem"


def test_recommendation_matches_the_models_table():
    """The setup wizard and the Models page must never disagree about which
    model to install — they did, for a 12 GB card."""
    from llm.manager import RECOMMENDATIONS, recommend_for

    table = {hardware: model for hardware, model, _ in RECOMMENDATIONS}
    offered = set(table.values())

    assert recommend_for(12)["model"] == table["10-12 GB VRAM"]
    assert recommend_for(24)["model"] == table["16-24 GB VRAM"]
    assert recommend_for(8)["model"] == table["8 GB VRAM"]
    assert recommend_for(6)["model"] == table["6 GB VRAM"]
    assert recommend_for(4)["model"] == table["Under 6 GB VRAM, or an older PC"]

    # No card at all is its own row: a 7B on the processor is slow enough to
    # read as broken, so CPU-only gets the 4B rather than the tested default.
    assert recommend_for(None)["model"] == table["CPU / iGPU, no graphics card"]

    # gemma:7b is the default in config/settings.yaml and the model everything
    # was tested against. It must be offered somewhere, or the Models page
    # recommends against the app's own shipped default.
    assert "gemma:7b" in offered

    # Whatever the wizard suggests must be a model this page actually lists,
    # which is the real point: the two must never disagree.
    for vram in (None, 0, 6, 8, 12, 24, 48):
        assert recommend_for(vram)["model"] in offered, (
            f"recommend_for({vram}) offers a model the table does not list"
        )


def test_every_recommendation_explains_itself():
    from llm.manager import recommend_for

    for vram in (None, 0, 6, 12, 24):
        rec = recommend_for(vram)
        assert rec["model"] and rec["reason"]


# ---- FFmpeg's minimum version on a run from source ----------------------------


@pytest.mark.parametrize("line, release", [
    ("8.1.2-essentials_build-www.gyan.dev Copyright (c) 2000-2026", ((8, 1), "8.1.2")),
    ("4.4.2-0ubuntu0.22.04.1 Copyright (c) 2000-2021", ((4, 4), "4.4.2")),
    ("n5.0.1-8-g1234 Copyright", ((5, 0), "5.0.1")),
    ("5.1 Copyright", ((5, 1), "5.1")),
    ("N-124941-g54749da98a-20260610 Copyright", None),
    ("2026-06-10-git-54749da98a-full_build", None),
    ("", None),
])
def test_ffmpeg_release_is_read_from_the_version_line(line, release):
    assert preflight.ffmpeg_release(line) == release


def _ffmpeg_on_path(monkeypatch, line, frozen=False, platform="win32", lacks_captions=False):
    monkeypatch.setattr(preflight.sys, "platform", platform)
    monkeypatch.setattr(preflight, "_lacks_captions", lambda path: lacks_captions)
    monkeypatch.setattr(preflight, "ffmpeg", lambda: "C:/tools/ffmpeg.exe")
    monkeypatch.setattr(preflight, "ffprobe", lambda: "C:/tools/ffprobe.exe")
    monkeypatch.setattr(preflight, "_binary_version", lambda path, label: line)
    if frozen:
        monkeypatch.setattr(preflight.sys, "frozen", True, raising=False)
    else:
        monkeypatch.delattr(preflight.sys, "frozen", raising=False)
    return {c.name: c for c in preflight.check_ffmpeg()}


def test_an_old_ffmpeg_stops_a_run_from_source(monkeypatch):
    checks = _ffmpeg_on_path(monkeypatch, "4.4.2-0ubuntu0.22.04.1 Copyright (c) 2000-2021")
    ffmpeg, ffprobe = checks["ffmpeg"], checks["ffprobe"]
    assert ffmpeg.ok is False and ffmpeg.blocking is True
    assert ffmpeg.fix.startswith("This FFmpeg (4.4.2) is too old: Clips Kitty needs FFmpeg 5.1 or newer.")
    assert "python scripts/fetch_ffmpeg.py" in ffmpeg.fix
    assert ffprobe.ok is False and ffprobe.fix.startswith("This FFprobe (4.4.2) is too old")
    assert "\u2014" not in ffmpeg.fix
    assert preflight.Preflight(checks=list(checks.values())).ready is False


@pytest.mark.parametrize("line", [
    "n5.0.3 Copyright", "5.0.1-full_build Copyright",
])
def test_ffmpeg_5_0_is_too_old_with_or_without_the_n(monkeypatch, line):
    assert _ffmpeg_on_path(monkeypatch, line)["ffmpeg"].ok is False


@pytest.mark.parametrize("line", [
    "8.1.2-essentials_build-www.gyan.dev Copyright",  # what the installer bundles
    "n5.1.6 Copyright",
    "5.1 Copyright",
    "9.1-full_build Copyright",                        # no "too new"
    "N-124941-g54749da98a-20260610 Copyright",         # a git build
])
def test_ffmpeg_5_1_and_newer_pass(monkeypatch, line):
    checks = _ffmpeg_on_path(monkeypatch, line)
    assert checks["ffmpeg"].ok and checks["ffprobe"].ok
    assert checks["ffmpeg"].detail == line and checks["ffmpeg"].fix == ""


def test_the_installed_app_is_never_stopped_for_a_version(monkeypatch):
    checks = _ffmpeg_on_path(monkeypatch, "4.4.2 Copyright", frozen=True)
    assert checks["ffmpeg"].ok and checks["ffprobe"].ok


def test_no_ffmpeg_from_source_says_how_to_get_it(monkeypatch):
    checks = _ffmpeg_on_path(monkeypatch, "")
    fix = checks["ffmpeg"].fix
    assert checks["ffmpeg"].ok is False and checks["ffmpeg"].detail == "not found"
    assert "python scripts/fetch_ffmpeg.py" in fix
    assert "5.1" in fix and "libx264" in fix and "libass" in fix


def test_no_ffmpeg_in_the_installed_app_keeps_its_message(monkeypatch):
    fix = _ffmpeg_on_path(monkeypatch, "", frozen=True)["ffmpeg"].fix
    assert fix.startswith("This should ship with Clips Kitty. Reinstall the app")
    assert "fetch_ffmpeg" not in fix


# ---- FFmpeg without libass: it runs, and every clip with captions fails --------


@pytest.mark.parametrize("listing, lacks", [
    (" .. scale             V->V       Scale the input video size.\n", True),
    (" .. scale             V->V       Scale the input video size.\n"
     " .. subtitles         V->V       Render text subtitles using the libass library.\n", False),
    # Another filter whose description says "subtitles" is not the filter.
    (" .. scale             V->V       Scale the input video size.\n"
     " .. overlay           VV->V      Overlay subtitles on video.\n", True),
    ("", False),                      # it said nothing: not proof of anything
    ("Unrecognized option\n", False),
])
def test_the_caption_filter_is_looked_for_by_name(monkeypatch, listing, lacks):
    monkeypatch.setattr(preflight.subprocess, "run",
                        lambda *a, **k: preflight.subprocess.CompletedProcess(a, 0, stdout=listing))
    assert preflight._lacks_captions("ffmpeg") is lacks


def test_a_filter_listing_that_cannot_run_never_raises(monkeypatch):
    monkeypatch.setattr(preflight.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert preflight._lacks_captions("ffmpeg") is False


def test_an_ffmpeg_without_libass_stops_a_run_from_source(monkeypatch):
    checks = _ffmpeg_on_path(monkeypatch, "9.1 Copyright", lacks_captions=True)
    ffmpeg = checks["ffmpeg"]
    assert ffmpeg.ok is False and ffmpeg.blocking is True
    assert "without libass" in ffmpeg.fix and "python scripts/fetch_ffmpeg.py" in ffmpeg.fix
    assert checks["ffprobe"].ok, "ffprobe draws nothing"


def test_the_installed_app_is_never_stopped_for_libass(monkeypatch):
    assert _ffmpeg_on_path(monkeypatch, "8.1.2 Copyright", frozen=True, lacks_captions=True)["ffmpeg"].ok


@pytest.mark.parametrize("line, lacks", [("", False), ("4.4.2 Copyright", False), ("9.1 Copyright", True)])
def test_a_mac_is_sent_to_homebrew_not_to_the_windows_download(monkeypatch, line, lacks):
    fix = _ffmpeg_on_path(monkeypatch, line, platform="darwin", lacks_captions=lacks)["ffmpeg"].fix
    assert "brew install ffmpeg-full" in fix
    assert "fetch_ffmpeg" not in fix


def test_ollama_check_survives_requests_not_importing(monkeypatch):
    import builtins

    real = builtins.__import__

    def no_requests(name, *a, **k):
        if name == "requests":
            raise ImportError("no requests")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_requests)
    check = preflight.check_ollama("http://localhost:11434", "gemma:7b")[0]
    assert check.ok is False and "ImportError" in check.detail
