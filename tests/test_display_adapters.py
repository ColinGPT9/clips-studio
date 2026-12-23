"""AMD and Intel graphics cards, found from Windows' own adapter list (#227, #296, #364).

The developer owns no AMD or Intel card (RTX 3060 only), so every AMD/Intel
case here is a simulated adapter list, simulated Task Manager counters and a
stubbed pynvml/torch. The real DXGI and PDH calls were checked once on the
RTX 3060 (name, 12 GB, live use matching nvidia-smi); the NVIDIA cases below
pin that NVIDIA PCs and CPU-only PCs give the same answers as before.
"""

import sys
import types

import pytest

from core import display_adapters as da

GiB = 1024 ** 3
AMD, INTEL, NVIDIA, MS, META = 0x1002, 0x8086, 0x10DE, 0x1414, 0x1AB8

RX6600 = ("AMD Radeon RX 6600", AMD, 0x73FF, 8 * GiB)
RX7800 = ("AMD Radeon RX 7800 XT", AMD, 0x747E, 16 * GiB)
RX9070 = ("AMD Radeon RX 9070", AMD, 0x7550, 16 * GiB)
RX6700 = ("AMD Radeon RX 6700", AMD, 0x73DF, 10 * GiB)
RX_IGPU = ("AMD Radeon(TM) Graphics", AMD, 0x13C0, 512 * 1024 ** 2)
RX_IGPU_2G = ("AMD Radeon(TM) Graphics", AMD, 0x13C0, 2 * GiB)
B580 = ("Intel(R) Arc(TM) B580 Graphics", INTEL, 0xE20B, 12 * GiB)
A770 = ("Intel(R) Arc(TM) A770 Graphics", INTEL, 0x56A0, 16 * GiB)
IRIS = ("Intel(R) Iris(R) Xe Graphics", INTEL, 0x9A49, 128 * 1024 ** 2)
UHD = ("Intel(R) UHD Graphics 770", INTEL, 0x4680, 128 * 1024 ** 2)
RTX3060 = ("NVIDIA GeForce RTX 3060", NVIDIA, 0x2504, 12 * GiB)
RTX4060 = ("NVIDIA GeForce RTX 4060 Laptop GPU", NVIDIA, 0x28A0, 8 * GiB)
META_VM = ("Meta Virtual Monitor", META, 0x0001, 0)
PARSEC = ("Parsec Virtual Display Adapter", AMD, 0x0000, 0)  # borrows a vendor id
BASIC = ("Microsoft Basic Render Driver", MS, 0x008C, 0)


def _adapters(*rows):
    out = []
    for i, (name, vendor, device, memory) in enumerate(rows):
        flags = 2 if vendor == MS else 0
        out.append(da.make_adapter(name, vendor, device, memory, flags, luid=(0, 0x1000 + i)))
    return out


@pytest.fixture
def fake(monkeypatch):
    """fake(*rows): this PC's adapter list, no pynvml, no CUDA/XPU torch."""
    import core.gpu

    monkeypatch.setattr(da, "_ADAPTERS", None)
    monkeypatch.setattr(da._COUNTERS, "sample", lambda: None)
    broken = types.ModuleType("pynvml")

    def _fail(*a, **k):
        raise RuntimeError("NVML Shared Library Not Found")

    broken.nvmlInit = _fail
    monkeypatch.setitem(sys.modules, "pynvml", broken)
    monkeypatch.setattr(core.gpu, "gpu_status", lambda: ("cpu", core.gpu.NO_GPU))
    monkeypatch.setattr(core.gpu, "intel_gpu_name", lambda: None)

    def apply(*rows):
        monkeypatch.setattr(da, "_ADAPTERS", _adapters(*rows))
        return da.display_adapters()

    return apply


@pytest.fixture
def working_nvml(monkeypatch):
    """pynvml answering for an RTX 3060, the way it does on the developer's PC."""
    nv = types.ModuleType("pynvml")
    nv.nvmlInit = lambda: None
    nv.nvmlShutdown = lambda: None
    nv.nvmlDeviceGetHandleByIndex = lambda i: "h"
    nv.nvmlDeviceGetMemoryInfo = lambda h: types.SimpleNamespace(used=800_000_000, total=12_884_901_888)
    nv.nvmlDeviceGetUtilizationRates = lambda h: types.SimpleNamespace(gpu=37)
    nv.nvmlDeviceGetName = lambda h: "NVIDIA GeForce RTX 3060"
    monkeypatch.setitem(sys.modules, "pynvml", nv)
    return nv


def _api():
    pytest.importorskip("fastapi")  # CI's light install has no fastapi
    from server import api

    return api


# ---- which adapter is the card -------------------------------------------------------


@pytest.mark.parametrize("rows, expect", [
    ((RX6600, BASIC), "AMD Radeon RX 6600"),
    ((RX7800,), "AMD Radeon RX 7800 XT"),
    ((RX_IGPU, RX9070), "AMD Radeon RX 9070"),            # discrete beats the Ryzen's iGPU
    ((B580,), "Intel(R) Arc(TM) B580 Graphics"),
    ((A770,), "Intel(R) Arc(TM) A770 Graphics"),
    ((IRIS,), "Intel(R) Iris(R) Xe Graphics"),
    ((META_VM, RX_IGPU_2G), "AMD Radeon(TM) Graphics"),   # #364: the virtual monitor is skipped
    ((PARSEC, RX6600), "AMD Radeon RX 6600"),
    ((META_VM, RTX3060), "NVIDIA GeForce RTX 3060"),
    ((UHD, RTX4060), "NVIDIA GeForce RTX 4060 Laptop GPU"),
])
def test_best_adapter(fake, rows, expect):
    fake(*rows)
    assert da.best_adapter().name == expect


@pytest.mark.parametrize("rows", [(), (BASIC,), (META_VM,), (META_VM, BASIC)])
def test_no_real_adapter_is_no_card(fake, rows):
    fake(*rows)
    assert da.best_adapter() is None and da.amd_intel_card() is None and da.built_in_graphics() is None


def test_skip_reasons_and_built_in(fake):
    listed = {a.name: a for a in fake(META_VM, PARSEC, BASIC, RX_IGPU_2G, IRIS, B580)}
    assert listed["Meta Virtual Monitor"].skipped == "unknown vendor"
    assert listed["Parsec Virtual Display Adapter"].skipped == "virtual"
    assert listed["Microsoft Basic Render Driver"].skipped == "software"
    # A 2 GB carve-out is still the processor's graphics, by name.
    assert listed["AMD Radeon(TM) Graphics"].integrated
    assert listed["Intel(R) Iris(R) Xe Graphics"].integrated
    assert not listed["Intel(R) Arc(TM) B580 Graphics"].integrated


@pytest.mark.parametrize("name, built_in", [
    ("Intel(R) Arc(TM) Graphics", True),       # Core Ultra's built-in Arc
    ("Intel(R) Arc(TM) 140V Graphics", True),
    ("Intel(R) Arc(TM) 140T Graphics", True),
    ("Intel(R) Arc(TM) A380 Graphics", False),
    ("AMD Radeon 780M Graphics", True),
    ("AMD Radeon RX 7600", False),
])
def test_built_in_names(name, built_in):
    vendor = INTEL if "Intel" in name else AMD
    assert da.make_adapter(name, vendor, 1, 4 * GiB).integrated is built_in


def test_amd_intel_card_is_never_an_nvidia_card(fake):
    fake(META_VM, RTX3060)
    assert da.amd_intel_card() is None
    fake(RX_IGPU, RTX3060)
    assert da.amd_intel_card() is None


def test_registry_fallback_when_dxgi_fails(monkeypatch):
    monkeypatch.setattr(da, "_ADAPTERS", None)
    monkeypatch.setattr(da, "sys", types.SimpleNamespace(platform="win32"))

    def _no_dxgi():
        raise OSError("dxgi.dll missing")

    monkeypatch.setattr(da, "_dxgi_adapters", _no_dxgi)
    monkeypatch.setattr(da, "_registry_rows", lambda: [
        {"DriverDesc": "Meta Virtual Monitor", "MatchingDeviceId": r"ROOT\DISPLAY"},
        {"DriverDesc": "AMD Radeon RX 6600", "MatchingDeviceId": r"PCI\VEN_1002&DEV_73FF&SUBSYS_1",
         "HardwareInformation.qwMemorySize": 8 * GiB},
        # Old drivers: a 4-byte binary MemorySize only, read without overflow.
        {"DriverDesc": "AMD Radeon RX 570", "MatchingDeviceId": r"pci\ven_1002&dev_67df",
         "HardwareInformation.MemorySize": (4 * GiB - 1).to_bytes(4, "little")},
    ])
    listed = da.display_adapters()
    assert [a.skipped for a in listed] == ["unknown vendor", None, None]
    assert listed[2].dedicated_bytes == 4 * GiB - 1
    assert da.amd_intel_card().name == "AMD Radeon RX 6600"


def test_off_windows_there_is_no_list(monkeypatch):
    monkeypatch.setattr(da, "_ADAPTERS", None)
    monkeypatch.setattr(da, "sys", types.SimpleNamespace(platform="linux"))
    assert da.display_adapters() == []


@pytest.mark.skipif(sys.platform != "win32", reason="real DXGI is Windows only")
def test_real_dxgi_answers_on_this_pc(monkeypatch):
    """Whatever the card, the real call returns a list without crashing."""
    monkeypatch.setattr(da, "_ADAPTERS", None)
    listed = da.display_adapters()
    assert isinstance(listed, list)
    assert all(isinstance(a, da.Adapter) for a in listed)


# ---- live use from Task Manager's counters -------------------------------------------


def test_engine_percent_is_the_busiest_engine_of_that_card():
    card = (0, 0x1000)
    other = "luid_0x00000000_0x00002000"
    items = [
        ("pid_10_luid_0x00000000_0x00001000_phys_0_eng_0_engtype_3D", 30.0),
        ("pid_11_luid_0x00000000_0x00001000_phys_0_eng_0_engtype_3D", 25.0),
        ("pid_12_luid_0x00000000_0x00001000_phys_0_eng_3_engtype_VideoEncode", 40.0),
        (f"pid_13_{other}_phys_0_eng_0_engtype_3D", 99.0),
    ]
    assert da.engine_percent(items, card) == 55.0
    assert da.engine_percent([(items[0][0], 80.0), (items[1][0], 70.0)], card) == 100.0
    assert da.engine_percent([], card) == 0.0


def test_dedicated_used_sums_that_card_only():
    items = [("luid_0x00000000_0x00001000_phys_0", 3e9), ("luid_0x00000000_0x00002000_phys_0", 5e9)]
    assert da.dedicated_used(items, (0, 0x1000)) == 3_000_000_000


def test_card_stats_live(fake, monkeypatch):
    fake(RX9070)
    card = da.amd_intel_card()
    monkeypatch.setattr(da._COUNTERS, "sample", lambda: (
        [("pid_1_luid_0x00000000_0x00001000_phys_0_eng_0_engtype_3D", 61.6)],
        [("luid_0x00000000_0x00001000_phys_0", 4.2e9)]))
    assert da.card_stats(card) == {"name": "AMD Radeon RX 9070", "vram_used": 4_200_000_000,
                                   "vram_total": 16 * GiB, "gpu_percent": 62, "vendor": "amd",
                                   "live": True}


def test_card_stats_without_counters_keeps_the_stable_shape(fake):
    fake(B580)
    stats = da.card_stats(da.amd_intel_card())
    assert stats == {"name": "Intel(R) Arc(TM) B580 Graphics", "vram_used": 0, "vram_total": 12 * GiB,
                     "gpu_percent": 0, "vendor": "intel", "live": False}
    assert all(isinstance(stats[k], int) for k in ("vram_used", "vram_total", "gpu_percent"))


def test_counters_for_another_card_only_are_not_this_cards(fake, monkeypatch):
    fake(RX6600)
    monkeypatch.setattr(da._COUNTERS, "sample", lambda: (
        [("pid_1_luid_0x00000000_0x00009999_phys_0_eng_0_engtype_3D", 50.0)], []))
    assert da.live_use(da.amd_intel_card()) is None


def test_counters_are_sampled_at_most_once_a_second(monkeypatch):
    counters = da._Counters()
    calls = []

    class FakePdh:
        def PdhCollectQueryData(self, q):
            calls.append(q)
            return 0

    counters._query, counters._pdh, counters._handles = "q", FakePdh(), ("e", "m")
    monkeypatch.setattr(counters, "_array", lambda h: [])
    monkeypatch.setattr(da, "sys", types.SimpleNamespace(platform="win32"))
    counters.sample()
    counters.sample()
    assert len(calls) == 1


def test_missing_counters_are_not_retried_every_poll(monkeypatch):
    counters = da._Counters()
    opened = []

    def _open():
        opened.append(1)
        raise OSError("no counter")

    monkeypatch.setattr(counters, "_open", _open)
    monkeypatch.setattr(da, "sys", types.SimpleNamespace(platform="win32"))
    assert counters.sample() is None and counters.sample() is None
    assert len(opened) == 1


# ---- /system/stats and model sizing (server/api.py) ----------------------------------


def test_stats_amd_card(fake):
    fake(META_VM, RX6600, BASIC)
    gpu = _api()._gpu_stats()
    assert gpu["name"] == "AMD Radeon RX 6600" and gpu["vram_total"] == 8 * GiB and gpu["vendor"] == "amd"
    assert _api()._gpu_vram_gb() == pytest.approx(8.59, abs=0.01)


def test_stats_built_in_only(fake):
    fake(META_VM, RX_IGPU_2G)
    assert _api()._gpu_stats() is None
    assert _api()._gpu_vram_gb() is None
    assert _api()._built_in_graphics() == {"name": "AMD Radeon(TM) Graphics", "vendor": "amd",
                                           "vram_total": 2 * GiB, "integrated": True}


def test_stats_nvidia_with_pynvml_working_is_unchanged(fake, working_nvml):
    fake(META_VM, RTX3060)
    assert _api()._gpu_stats() == {"name": "NVIDIA GeForce RTX 3060", "vram_used": 800_000_000,
                                   "vram_total": 12_884_901_888, "gpu_percent": 37}
    assert _api()._gpu_sizing() == (pytest.approx(12.88, abs=0.01), None)


@pytest.mark.parametrize("rows", [(RTX3060,), (META_VM, RTX3060), (UHD, RTX4060), (), (BASIC,)])
def test_nvidia_with_pynvml_failing_and_cpu_only_are_unchanged(fake, rows):
    """Before this change these PCs got None everywhere; they still do."""
    fake(*rows)
    api = _api()
    assert api._gpu_stats() is None
    assert api._gpu_vram_gb() is None
    assert api._gpu_sizing() == (None, None)
    assert api._sizing_vram_gb() is None
    assert api._built_in_graphics() is None


@pytest.mark.parametrize("rows, model, first_pull", [
    ((RX6600,), "gemma:7b", "gemma3:4b"),
    ((RX7800,), "gemma3:12b", "gemma3:4b"),       # 17.2 GB would be gemma3:27b without the margin
    ((RX_IGPU, RX9070), "gemma3:12b", "gemma3:4b"),
    ((RX6700,), "gemma:7b", "gemma3:4b"),         # one tier down at the edge, as designed
    ((B580,), "gemma3:12b", "gemma3:4b"),
    ((A770,), "gemma3:12b", "gemma3:4b"),
    ((PARSEC, RX6600), "gemma:7b", "gemma3:4b"),
])
def test_models_advice_for_amd_intel(fake, rows, model, first_pull):
    from llm.manager import recommend_for

    fake(*rows)
    vram, card = _api()._gpu_sizing()
    rec = recommend_for(vram, vendor=card.vendor, card_name=card.name, built_in=card.integrated)
    assert rec["model"] == model and rec.get("first_pull") == first_pull
    assert card.name in rec["reason"]
    assert f"({vram:.0f} GB)" in rec["reason"]  # the real size, not the margin's


def test_models_advice_for_built_in_graphics(fake):
    from llm.manager import recommend_for

    fake(META_VM, IRIS)
    vram, card = _api()._gpu_sizing()
    assert vram is None and card.integrated
    rec = recommend_for(vram, vendor=card.vendor, card_name=card.name, built_in=True)
    assert rec["model"] == "gemma3:4b" and "built into the processor" in rec["reason"]
    assert "first_pull" not in rec


@pytest.mark.parametrize("vram", [None, 0, 3, 4.29, 6, 6.44, 8, 8.59, 10, 12, 12.7, 16, 17.18, 24])
def test_recommend_for_is_unchanged_without_an_amd_intel_vendor(vram):
    from llm.manager import _recommend_by_size, recommend_for

    assert recommend_for(vram) == recommend_for(vram, vendor=None) == recommend_for(vram, vendor="nvidia")
    assert recommend_for(vram) == _recommend_by_size(vram)
    assert "first_pull" not in recommend_for(vram)


def test_assistant_install_offer_uses_the_margin(fake):
    from server.agent import install_offer

    fake(("AMD Radeon RX 7600 6GB", AMD, 0x7480, 6 * GiB))
    assert install_offer(_api()._sizing_vram_gb())["model"] == "gemma4:e2b"
    fake(RX6600)
    assert install_offer(_api()._sizing_vram_gb())["model"] == "gemma4:e4b"


def test_assistant_install_offer_on_nvidia_is_unchanged(fake, working_nvml):
    from server.agent import install_offer

    fake(RTX3060)
    assert _api()._sizing_vram_gb() == _api()._gpu_vram_gb()
    assert install_offer(_api()._sizing_vram_gb())["model"] == "gemma4:e4b"


# ---- preflight (core/preflight.py) ----------------------------------------------------


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)


NO_GPU_FIX = ("Clips Kitty works without a GPU, but processing is much "
              "slower. An NVIDIA GPU gives the biggest speed-up.")


@pytest.mark.parametrize("rows", [(), (BASIC,), (META_VM,), (RTX3060,), (META_VM, RTX3060)])
def test_preflight_no_amd_intel_text_is_unchanged(fake, frozen, rows):
    from core.gpu import NO_GPU
    from core.preflight import check_gpu

    fake(*rows)
    c = check_gpu()
    assert (c.ok, c.blocking, c.detail, c.fix) == (False, False, f"{NO_GPU} — running on CPU", NO_GPU_FIX)


def test_preflight_amd_card(fake, frozen):
    from core.preflight import check_gpu

    fake(META_VM, RX9070)
    c = check_gpu()
    assert not c.ok and not c.blocking
    assert c.detail.startswith("AMD Radeon RX 9070 (17 GB) found")
    assert "AMD AMF" in c.fix and "Vulkan" in c.fix and "no AMD graphics card" in c.fix
    assert "NVIDIA" not in c.fix


@pytest.mark.parametrize("state", ["ready", "offered", None])
def test_preflight_amd_card_says_where_speech_to_text_runs(fake, frozen, monkeypatch, state):
    from core import preflight

    monkeypatch.setattr(preflight, "_gpu_speech_state", lambda config: state)
    fake(META_VM, RX9070)
    c = preflight.check_gpu({"paths": {}})
    assert "AMD AMF" in c.fix and "Vulkan" in c.fix and "no AMD graphics card" in c.fix
    if state == "ready":
        assert "speech-to-text runs on it through DirectML" in c.fix
        assert "Tracking, speaker detection and game sounds run on the processor" in c.fix
        assert "OpenRouter" not in c.fix and "the AI model and speech-to-text use it" in c.detail
    else:
        assert "Speech-to-text, tracking, speaker detection and game sounds run on the processor" in c.fix
        assert "OpenRouter or cloud transcription" in c.fix and "the AI model can use it" in c.detail
        assert ("once its model is downloaded" in c.fix) is (state == "offered")
    assert c.detail.endswith("; the rest runs on the processor")


def _parts(monkeypatch, speech, tracking, speakers, sounds):
    """Where each part of the work runs on this pretend card."""
    from core import preflight

    monkeypatch.setattr(preflight, "_gpu_speech_state", lambda config: speech)
    monkeypatch.setattr(preflight, "_gpu_tracking_state", lambda config: tracking)
    monkeypatch.setattr(preflight, "_gpu_model_state",
                        lambda module: {"video.asd": speakers, "analysis.panns": sounds}[module])
    return preflight


@pytest.mark.parametrize("speech", ["ready", "offered", None])
def test_preflight_amd_card_with_everything_installed(fake, frozen, monkeypatch, speech):
    """An installed copy: only speech-to-text waits for its download, and
    nothing says that work on the card runs on the processor."""
    preflight = _parts(monkeypatch, speech, "ready", "ready", "ready")
    fake(META_VM, RX9070)
    c = preflight.check_gpu({"paths": {}})
    assert not c.ok and not c.blocking
    assert "AMD AMF" in c.fix and "Vulkan" in c.fix and "no AMD graphics card" in c.fix
    if speech == "ready":
        assert "speech-to-text, tracking, speaker detection and game sounds run on it through DirectML" in c.fix
        assert "the AI model, speech-to-text, tracking, speaker detection and game sounds use it" in c.detail
        assert "processor" not in c.fix + c.detail and "OpenRouter" not in c.fix
    else:
        assert "and tracking, speaker detection and game sounds run on it through DirectML" in c.fix
        assert "Speech-to-text runs on the processor" in c.fix and "OpenRouter" in c.fix
        assert ("it moves to this card once its model is downloaded" in c.fix) is (speech == "offered")


def test_preflight_amd_card_names_the_one_part_that_failed_on_it(fake, frozen, monkeypatch):
    preflight = _parts(monkeypatch, "ready", "ready", "failed", "ready")
    fake(META_VM, RX9070)
    c = preflight.check_gpu({"paths": {}})
    assert "speech-to-text, tracking and game sounds run on it through DirectML" in c.fix
    assert "Speaker detection runs on the processor, which works but is slower." in c.fix
    assert "OpenRouter" not in c.fix and "run: " not in c.fix


def test_preflight_words_for_one_or_more_parts():
    from core.preflight import _and, _runs

    assert [_and(["a"]), _and(["a", "b"]), _and(["a", "b", "c"])] == ["a", "a and b", "a, b and c"]
    assert [_runs(["tracking"]), _runs(["game sounds"]), _runs(["tracking", "game sounds"])] == ["runs", "run", "run"]


def test_preflight_model_state_reads_each_module_and_survives_a_broken_one(monkeypatch):
    from core import preflight

    for name in ("video.asd", "analysis.panns"):
        fake_module = types.ModuleType(name)
        fake_module.card_state = lambda name=name: f"asked {name}"
        monkeypatch.setitem(sys.modules, name, fake_module)
        assert preflight._gpu_model_state(name) == f"asked {name}"
    monkeypatch.setitem(sys.modules, "video.asd", types.ModuleType("video.asd"))
    assert preflight._gpu_model_state("video.asd") is None


@pytest.mark.parametrize("is_frozen", [True, False])
def test_preflight_names_the_export_only_from_source(fake, monkeypatch, is_frozen):
    pytest.importorskip("numpy")  # the check asks for the game sounds' model; CI's light install has no numpy
    monkeypatch.setattr(sys, "frozen", is_frozen, raising=False)
    preflight = _parts(monkeypatch, None, "missing", "missing", "ready")
    fake(META_VM, RX9070)
    c = preflight.check_gpu({"paths": {}})
    assert "game sounds run on it through DirectML" in c.fix
    assert "Speech-to-text, tracking and speaker detection run on the processor" in c.fix
    assert ("To move tracking and speaker detection to this card, run: python scripts/export_vision_onnx.py "
            "and python scripts/export_talknet_onnx.py" in c.fix) is (not is_frozen)
    assert "export_panns_onnx.py" not in c.fix


def test_preflight_tracking_state_reads_the_tracker_setting(monkeypatch):
    from core import preflight, yolo

    seen = []
    monkeypatch.setattr(yolo, "tracking_state", lambda detector: seen.append(detector) or "ready")
    assert preflight._gpu_tracking_state({"tracking": {"detector": "yolov8n.pt"}}) == "ready"
    assert preflight._gpu_tracking_state(None) == "ready"
    assert seen == ["yolov8n.pt", "yolov8n-pose.pt"]


def test_preflight_without_settings_never_looks_for_the_speech_model(fake, frozen, monkeypatch):
    from core import preflight

    seen = []
    monkeypatch.setattr(preflight, "_gpu_speech_state", lambda config: seen.append(config))
    fake(META_VM, RX9070)
    preflight.check_gpu()
    assert seen == [None]


def test_preflight_intel_card(fake, frozen):
    from core.preflight import check_gpu

    fake(B580)
    c = check_gpu()
    assert c.detail.startswith("Intel(R) Arc(TM) B580 Graphics (13 GB) found")
    assert "Intel Quick Sync" in c.fix and "no Intel graphics card" in c.fix


def test_preflight_built_in(fake, frozen):
    from core.preflight import check_gpu

    fake(META_VM, RX_IGPU_2G)
    c = check_gpu()
    assert c.detail == "AMD Radeon(TM) Graphics (built into the processor) — running on CPU"
    assert "OpenRouter" in c.fix


def test_preflight_nvidia_card_working_never_reads_the_list(monkeypatch, frozen):
    import core.gpu
    from core.preflight import check_gpu

    monkeypatch.setattr(core.gpu, "gpu_status", lambda: ("cuda", "NVIDIA GeForce RTX 3060"))
    monkeypatch.setattr(core.gpu, "total_vram_gb", lambda d=None: 12.0)

    def _boom():
        raise AssertionError("adapter list read on a working NVIDIA PC")

    monkeypatch.setattr(da, "display_adapters", _boom)
    c = check_gpu()
    assert (c.ok, c.detail) == (True, "NVIDIA GeForce RTX 3060 (12 GB)")


# ---- feedback report (server/feedback.py) --------------------------------------------


def test_feedback_names_the_radeon_not_the_virtual_monitor(fake, monkeypatch):
    from server import feedback

    monkeypatch.setattr(feedback, "_run", lambda cmd, **k: "Meta Virtual Monitor\nAMD Radeon(TM) Graphics"
                        if cmd[0] == "powershell" else "")
    fake(META_VM, RX_IGPU_2G)
    assert feedback._gpu() == {"name": "AMD Radeon(TM) Graphics (built into the processor)",
                               "vram": "2.1 GB", "driver": "?"}
    fake(META_VM, RX9070)
    assert feedback._gpu()["name"] == "AMD Radeon RX 9070"
    adapters = feedback._adapters()
    assert [a["skipped"] for a in adapters] == ["unknown vendor", None]


def test_feedback_on_nvidia_without_nvidia_smi_is_unchanged(fake, monkeypatch):
    from server import feedback

    monkeypatch.setattr(feedback, "_run", lambda cmd, **k: "NVIDIA GeForce RTX 3060"
                        if cmd[0] == "powershell" else "")
    fake(RTX3060)
    assert feedback._gpu() == {"name": "NVIDIA GeForce RTX 3060", "vram": "?", "driver": "?"}


def test_feedback_report_still_sends_when_the_list_fails(monkeypatch):
    from server import feedback

    def _boom():
        raise OSError("no dxgi")

    monkeypatch.setattr(da, "display_adapters", _boom)
    assert feedback._adapters() == []


# ---- where Ollama ran the model (llm/ollama_gpu.py) ----------------------------------


LOG = """\
--- 2026-12-01T10:00:00Z Clips Kitty started Ollama ---
time=x level=INFO source=types.go:32 msg="inference compute" id=0 library=CUDA name=CUDA0 description="NVIDIA GeForce RTX 3060" type=discrete total="12.0 GiB" available="11.0 GiB"
--- 2026-12-02T10:00:00Z Clips Kitty started Ollama ---
time=y level=INFO source=types.go:32 msg="inference compute" id=0 library=Vulkan name=Vulkan0 description="AMD Radeon RX 9070" type=discrete total="15.9 GiB" available="15.1 GiB"
time=y level=INFO source=types.go:32 msg="inference compute" id=1 library=Vulkan name=Vulkan1 description="AMD Radeon(TM) Graphics" type=integrated total="2.0 GiB" available="1.8 GiB"
time=y level=INFO msg="something else"
"""


def test_ollama_devices_from_the_last_start_only(tmp_path):
    from llm import ollama_gpu

    log = tmp_path / "ollama.log"
    log.write_text(LOG, encoding="utf-8")
    assert ollama_gpu.devices(log) == [
        {"library": "Vulkan", "description": "AMD Radeon RX 9070", "type": "discrete", "total": "15.9 GiB"},
        {"library": "Vulkan", "description": "AMD Radeon(TM) Graphics", "type": "integrated", "total": "2.0 GiB"},
    ]
    assert ollama_gpu.devices(tmp_path / "missing.log") == []
    assert ollama_gpu.parse_devices('msg="inference compute" library=cpu') == [
        {"library": "cpu", "description": "?", "type": "?", "total": "?"}]


@pytest.mark.parametrize("models, share", [
    ([{"name": "gemma3:4b", "size": 4_000, "size_vram": 4_000}], "gpu"),
    ([{"name": "gemma3:12b", "size": 10_000, "size_vram": 6_000}], "partial"),
    ([{"name": "gemma3:4b", "size": 4_000, "size_vram": 0}], "cpu"),
])
def test_ollama_offload(monkeypatch, models, share):
    import requests

    from llm import ollama_gpu

    monkeypatch.setattr(requests, "get", lambda url, timeout: types.SimpleNamespace(json=lambda: {"models": models}))
    assert ollama_gpu.offload("http://localhost:11434")["share"] == share


def test_ollama_offload_nothing_loaded_or_not_answering(monkeypatch):
    import requests

    from llm import ollama_gpu

    monkeypatch.setattr(requests, "get", lambda url, timeout: types.SimpleNamespace(json=lambda: {"models": []}))
    assert ollama_gpu.offload("http://x") is None

    def _down(url, timeout):
        raise requests.ConnectionError("refused")

    monkeypatch.setattr(requests, "get", _down)
    assert ollama_gpu.offload("http://x") is None


# ---- video encoders on AMD / Intel (unchanged code, now pinned) -------------------------


@pytest.mark.parametrize("works, name, args", [
    ({"h264_nvenc"}, "nvenc", ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "23", "-b:v", "0"]),
    ({"h264_amf"}, "amf", ["-c:v", "h264_amf", "-quality", "quality", "-b:v", "8M", "-maxrate", "12M"]),
    ({"h264_qsv"}, "qsv", ["-c:v", "h264_qsv", "-global_quality", "23", "-preset", "medium"]),
    ({"h264_amf", "h264_qsv"}, "amf", ["-c:v", "h264_amf", "-quality", "quality", "-b:v", "8M", "-maxrate", "12M"]),
])
def test_auto_encoder_order(monkeypatch, works, name, args):
    from video import encoding

    monkeypatch.setattr(encoding, "_probe", lambda a: a[1] in works)
    assert encoding._select("auto") == (name, args)


def test_no_hardware_encoder_and_a_failing_forced_amf_use_the_cpu(monkeypatch):
    from video import encoding

    monkeypatch.setattr(encoding, "_probe", lambda a: False)
    assert encoding._select("auto") == ("cpu", encoding.CPU_ARGS)
    assert encoding._select("amf") == ("cpu", encoding.CPU_ARGS)
    assert encoding._select("qsv") == ("cpu", encoding.CPU_ARGS)


# ---- packaging: AMD/Intel's AI model path is Ollama's Vulkan runner ---------------------


def test_the_bundle_keeps_ollamas_vulkan_runner():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    fetch = (root / "scripts" / "fetch_ollama.py").read_text(encoding="utf-8")
    # The full Windows build, which carries lib/ollama/vulkan; not a trimmed one.
    assert 'ASSET = "ollama-windows-amd64.zip"' in fetch
    spec = (root / "clips-studio.spec").read_text(encoding="utf-8")
    assert 'vendor_ollama.rglob("*")' in spec
    assert "vulkan" not in spec.lower()  # nothing filters it out
    vendored = root / "vendor" / "ollama"
    if vendored.exists():
        assert (vendored / "lib" / "ollama" / "vulkan" / "ggml-vulkan.dll").exists()
