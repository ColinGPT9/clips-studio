"""Every graphics card Windows knows about, whatever its make (issues #227, #296, #364).

PyTorch and pynvml only see NVIDIA (and Intel through the XPU build), so an
AMD Radeon or Intel Arc owner was told "CPU-only mode" and "No graphics card
detected" by a PC with a perfectly good card in it. This module asks Windows
itself, the way Task Manager does:

- DXGI (`CreateDXGIFactory1` -> `EnumAdapters1` -> `GetDesc1`) for each
  adapter's name, vendor, dedicated memory and LUID. In-process through
  ctypes, about a millisecond, no PowerShell and no new package. The
  registry's display class key is the fallback if DXGI cannot be loaded.
- PDH, the performance counters Task Manager's GPU page reads, for live use:
  `\\GPU Engine(*)\\Utilization Percentage` and
  `\\GPU Adapter Memory(*)\\Dedicated Usage`, matched to the DXGI adapter by
  LUID. One query is kept open and sampled at most once a second, so the
  dashboard's 5-second poll costs one collection.

Virtual display adapters (Meta Virtual Monitor in #364, Parsec, Virtual
Desktop, remote display drivers) and Microsoft's software renderer are listed
but never chosen. Built-in graphics (Radeon Graphics in a Ryzen, Intel UHD /
Iris Xe) are named but count as "no card" for model sizing.

Nothing here changes what runs on NVIDIA: every caller reads pynvml / torch
first, as before, and only asks `amd_intel_card()` when those found nothing.
The developer owns no AMD or Intel card, so the AMD and Intel paths are tested
with simulated adapter lists and counter values only.
"""

from __future__ import annotations

import re
import sys
import threading
import time
from dataclasses import dataclass

NVIDIA, AMD, INTEL = 0x10DE, 0x1002, 0x8086
_VENDORS = {NVIDIA: "nvidia", AMD: "amd", INTEL: "intel"}
_MICROSOFT = 0x1414  # Basic Render Driver / Basic Display Adapter
_DXGI_ADAPTER_FLAG_SOFTWARE = 2
_GiB = 1024 ** 3

# Names that are a display without a graphics card behind it, even when the
# driver borrows a real vendor id. The vendor-id rule below catches the ones
# this list does not know.
_VIRTUAL = re.compile(
    r"virtual|remote display|parsec|basic display|basic render|indirect display|"
    r"spacedesk|\bidd\b|citrix|rdp|vmware|hyper-v",
    re.IGNORECASE,
)
# Graphics built into the processor. APUs can carve 2-4 GB out of system
# memory and report it as "dedicated", so the name matters as much as size.
_BUILT_IN = re.compile(
    r"^AMD Radeon\(TM\) Graphics$|^AMD Radeon Graphics$|Radeon\(TM\) Vega|Vega \d+ Graphics|"
    r"Radeon\(TM\) \d{3}M\b|Radeon \d{3}M\b|"
    r"\bUHD\b|\bIris\b|\bHD Graphics\b|^Intel\(R\) Graphics$|"
    r"^Intel\(R\) Arc\(TM\) Graphics$|^Intel\(R\) Arc\(TM\) \d{3}[VT] Graphics$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Adapter:
    name: str
    vendor: str              # "nvidia" | "amd" | "intel" | "other"
    vendor_id: int
    device_id: int
    dedicated_bytes: int
    integrated: bool
    skipped: str | None      # "software" | "virtual" | "unknown vendor"; None = a real card
    luid: tuple[int, int] | None = None   # (HighPart as unsigned, LowPart)
    # Its place in DXGI's EnumAdapters1 order, which is the order DirectML's
    # device_id counts in (core/dml.py). None when the list came from the
    # registry fallback: that order means nothing to DirectML.
    dxgi_index: int | None = None

    @property
    def vram_gb(self) -> float:
        """Dedicated memory in GB (1e9), the unit the NVIDIA figures use."""
        return self.dedicated_bytes / 1e9


def make_adapter(name: str, vendor_id: int, device_id: int, dedicated: int,
                 flags: int = 0, luid: tuple[int, int] | None = None,
                 pci: bool = True, dxgi_index: int | None = None) -> Adapter:
    """One adapter with its skip and built-in verdicts worked out."""
    name = (name or "").strip()
    vendor = _VENDORS.get(vendor_id, "other")
    if flags & _DXGI_ADAPTER_FLAG_SOFTWARE or vendor_id == _MICROSOFT:
        skipped: str | None = "software"
    elif vendor == "other":
        skipped = "unknown vendor"
    elif _VIRTUAL.search(name) or not pci:
        skipped = "virtual"
    else:
        skipped = None
    integrated = bool(_BUILT_IN.search(name)) or (skipped is None and dedicated < 2 * _GiB)
    return Adapter(name=name, vendor=vendor, vendor_id=vendor_id, device_id=device_id,
                   dedicated_bytes=max(0, int(dedicated)), integrated=integrated,
                   skipped=skipped, luid=luid, dxgi_index=dxgi_index)


# ---- DXGI -------------------------------------------------------------------

def _dxgi_adapters() -> list[Adapter]:
    """Every adapter DXGI enumerates, in its order. Raises if DXGI is unusable."""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class DESC1(ctypes.Structure):
        _fields_ = [("Description", ctypes.c_wchar * 128),
                    ("VendorId", wintypes.UINT), ("DeviceId", wintypes.UINT),
                    ("SubSysId", wintypes.UINT), ("Revision", wintypes.UINT),
                    ("DedicatedVideoMemory", ctypes.c_size_t),
                    ("DedicatedSystemMemory", ctypes.c_size_t),
                    ("SharedSystemMemory", ctypes.c_size_t),
                    ("AdapterLuid", LUID), ("Flags", wintypes.UINT)]

    # IID_IDXGIFactory1 {770aae78-f26f-4dba-a829-253c83d1b387}
    iid = GUID(0x770AAE78, 0xF26F, 0x4DBA,
               (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))
    dxgi = ctypes.WinDLL("dxgi")
    factory = ctypes.c_void_p()
    hr = dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory))
    if hr != 0 or not factory:
        raise OSError(f"CreateDXGIFactory1 failed: {hr & 0xFFFFFFFF:#x}")

    def method(obj, index, *argtypes):
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtable[index])

    release = 2          # IUnknown::Release
    enum_adapters1 = 12  # IDXGIFactory1::EnumAdapters1
    get_desc1 = 10       # IDXGIAdapter1::GetDesc1
    not_found = 0x887A0002
    out: list[Adapter] = []
    try:
        for i in range(32):
            adapter = ctypes.c_void_p()
            hr = method(factory, enum_adapters1, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(
                factory, i, ctypes.byref(adapter))
            if (hr & 0xFFFFFFFF) == not_found or not adapter:
                break
            try:
                desc = DESC1()
                if method(adapter, get_desc1, ctypes.POINTER(DESC1))(adapter, ctypes.byref(desc)) != 0:
                    continue
                luid = (desc.AdapterLuid.HighPart & 0xFFFFFFFF, desc.AdapterLuid.LowPart)
                out.append(make_adapter(desc.Description, desc.VendorId, desc.DeviceId,
                                        desc.DedicatedVideoMemory, desc.Flags, luid, dxgi_index=i))
            finally:
                method(adapter, release)(adapter)
    finally:
        method(factory, release)(factory)
    return out


# ---- registry fallback --------------------------------------------------------

_DISPLAY_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
_PCI_ID = re.compile(r"PCI\\VEN_([0-9A-F]{4})&DEV_([0-9A-F]{4})", re.IGNORECASE)


def _registry_memory(value) -> int:
    """HardwareInformation.qwMemorySize / MemorySize: an int, or 4-8 raw bytes."""
    if isinstance(value, int):
        return value
    if isinstance(value, (bytes, bytearray)) and value:
        return int.from_bytes(bytes(value[:8]), "little")
    return 0


def _registry_rows() -> list[dict]:
    """The display class subkeys' values, for _registry_adapters (split out so
    tests can feed rows without a registry)."""
    import winreg

    rows = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS) as root:
        for i in range(64):
            try:
                sub = winreg.EnumKey(root, i)
            except OSError:
                break
            if not sub.isdigit():
                continue
            try:
                with winreg.OpenKey(root, sub) as key:
                    row = {}
                    for name in ("DriverDesc", "MatchingDeviceId", "DriverVersion",
                                 "HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                        try:
                            row[name] = winreg.QueryValueEx(key, name)[0]
                        except OSError:
                            pass
                    rows.append(row)
            except OSError:
                continue
    return rows


def _registry_adapters() -> list[Adapter]:
    out = []
    for row in _registry_rows():
        name = row.get("DriverDesc") or ""
        if not name:
            continue
        ident = str(row.get("MatchingDeviceId") or "")
        match = _PCI_ID.search(ident)
        vendor_id = int(match.group(1), 16) if match else 0
        device_id = int(match.group(2), 16) if match else 0
        memory = _registry_memory(row.get("HardwareInformation.qwMemorySize")) or \
            _registry_memory(row.get("HardwareInformation.MemorySize"))
        out.append(make_adapter(name, vendor_id, device_id, memory, pci=bool(match)))
    return out


# ---- the list, cached --------------------------------------------------------

_LOCK = threading.Lock()
_ADAPTERS: list[Adapter] | None = None


def display_adapters() -> list[Adapter]:
    """Every adapter, real or not, in DXGI order. [] off Windows or if both
    sources fail. Read once per process: cards do not change while we run."""
    global _ADAPTERS
    with _LOCK:
        if _ADAPTERS is not None:
            return list(_ADAPTERS)
        found: list[Adapter] = []
        if sys.platform == "win32":
            try:
                found = _dxgi_adapters()
            except Exception:
                try:
                    found = _registry_adapters()
                except Exception:
                    found = []
        _ADAPTERS = found
        return list(found)


def _reset() -> None:
    """Forget the cached list and counters (tests)."""
    global _ADAPTERS
    with _LOCK:
        _ADAPTERS = None
    _COUNTERS.reset()


def best_adapter() -> Adapter | None:
    """The real card to report: discrete before built-in, then most memory.
    Virtual and software adapters are never chosen."""
    real = [a for a in display_adapters() if a.skipped is None]
    if not real:
        return None
    # sorted() is stable, so equal cards keep DXGI order.
    return sorted(real, key=lambda a: (a.integrated, -a.dedicated_bytes))[0]


def amd_intel_card() -> Adapter | None:
    """The AMD or Intel graphics card to report, or None.

    None whenever the best real adapter is NVIDIA (whatever pynvml said),
    built into the processor, or missing, so no NVIDIA or CPU-only PC ever
    takes an AMD/Intel path. An NVIDIA PC whose driver is broken keeps the
    answer it had before this module existed.
    """
    best = best_adapter()
    if best is None or best.vendor not in ("amd", "intel") or best.integrated:
        return None
    return best


def built_in_graphics() -> Adapter | None:
    """AMD or Intel graphics built into the processor, when that is the best
    adapter (no discrete card at all), else None."""
    best = best_adapter()
    if best is None or best.vendor not in ("amd", "intel") or not best.integrated:
        return None
    return best


# ---- live use through PDH (Task Manager's counters) ----------------------------

_LUID_RE = re.compile(r"luid_0x([0-9a-f]{8})_0x([0-9a-f]{8})", re.IGNORECASE)
_ENGINE_RE = re.compile(r"phys_(\d+)_eng_(\d+)", re.IGNORECASE)


def _luid_of(instance: str) -> tuple[int, int] | None:
    match = _LUID_RE.search(instance)
    return (int(match.group(1), 16), int(match.group(2), 16)) if match else None


def engine_percent(items: list[tuple[str, float]], luid: tuple[int, int]) -> float:
    """GPU use for one adapter, from `\\GPU Engine(*)\\Utilization Percentage`.

    Each instance is one process on one engine. Per-process values are summed
    per engine, and the busiest engine is the card's figure, which is how
    Task Manager reads "GPU %": summing every engine together can pass 100.
    """
    per_engine: dict[str, float] = {}
    for name, value in items:
        if _luid_of(name) != luid:
            continue
        engine = _ENGINE_RE.search(name)
        key = f"{engine.group(1)}_{engine.group(2)}" if engine else name
        per_engine[key] = per_engine.get(key, 0.0) + max(0.0, value)
    return min(100.0, max(per_engine.values(), default=0.0))


def dedicated_used(items: list[tuple[str, float]], luid: tuple[int, int]) -> int:
    """Bytes of the card's own memory in use, from `\\GPU Adapter Memory(*)\\Dedicated Usage`."""
    return int(sum(max(0.0, v) for n, v in items if _luid_of(n) == luid))


class _Counters:
    """One PDH query kept open, sampled at most once a second."""

    MIN_GAP = 1.0
    ENGINE = r"\GPU Engine(*)\Utilization Percentage"
    MEMORY = r"\GPU Adapter Memory(*)\Dedicated Usage"

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self._query = None
        self._handles: tuple | None = None
        self._failed = False
        self._last: tuple[float, list, list] | None = None

    def _open(self):
        import ctypes
        from ctypes import wintypes

        pdh = ctypes.WinDLL("pdh")
        query = wintypes.HANDLE()
        if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)) != 0:
            raise OSError("PdhOpenQueryW failed")
        handles = []
        for path in (self.ENGINE, self.MEMORY):
            counter = wintypes.HANDLE()
            if pdh.PdhAddEnglishCounterW(query, ctypes.c_wchar_p(path), None, ctypes.byref(counter)) != 0:
                pdh.PdhCloseQuery(query)
                raise OSError(f"no counter {path}")
            handles.append(counter)
        # A rate counter needs two samples; the first one primes it.
        pdh.PdhCollectQueryData(query)
        time.sleep(0.1)
        self._pdh, self._query, self._handles = pdh, query, tuple(handles)

    def _array(self, counter) -> list[tuple[str, float]]:
        import ctypes
        from ctypes import wintypes

        class VALUE(ctypes.Structure):
            class _U(ctypes.Union):
                _fields_ = (("longValue", wintypes.LONG), ("doubleValue", ctypes.c_double),
                            ("largeValue", ctypes.c_longlong))
            _fields_ = [("CStatus", wintypes.DWORD), ("u", _U)]

        class ITEM(ctypes.Structure):
            _fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", VALUE)]

        pdh_fmt_double, pdh_fmt_nocap100, more_data = 0x200, 0x8000, 0x800007D2
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        status = self._pdh.PdhGetFormattedCounterArrayW(
            counter, pdh_fmt_double | pdh_fmt_nocap100, ctypes.byref(size), ctypes.byref(count), None)
        if (status & 0xFFFFFFFF) != more_data:
            return []
        buffer = (ctypes.c_byte * size.value)()
        status = self._pdh.PdhGetFormattedCounterArrayW(
            counter, pdh_fmt_double | pdh_fmt_nocap100, ctypes.byref(size), ctypes.byref(count), buffer)
        if status != 0:
            return []
        items = ctypes.cast(buffer, ctypes.POINTER(ITEM))
        out = []
        for i in range(count.value):
            item = items[i]
            if item.FmtValue.CStatus in (0, 1) and item.szName:  # valid / new data
                out.append((item.szName, float(item.FmtValue.u.doubleValue)))
        return out

    def sample(self) -> tuple[list, list] | None:
        """(engine items, memory items), or None if the counters are missing."""
        with self._lock:
            if self._failed or sys.platform != "win32":
                return None
            now = time.monotonic()
            if self._last and now - self._last[0] < self.MIN_GAP:
                return self._last[1], self._last[2]
            try:
                if self._query is None:
                    self._open()
            except Exception:
                self._failed = True  # no counters on this PC: name + memory only from now on
                return None
            try:
                if self._pdh.PdhCollectQueryData(self._query) != 0:
                    return None  # this sample only; the next poll tries again
                engine = self._array(self._handles[0])
                memory = self._array(self._handles[1])
            except Exception:
                return None
            self._last = (now, engine, memory)
            return engine, memory


_COUNTERS = _Counters()


def live_use(adapter: Adapter) -> dict | None:
    """{"gpu_percent": int, "vram_used": bytes} for `adapter`, or None when
    Windows has no GPU counters (older Windows 10, counters disabled) or the
    adapter has no LUID to match them by."""
    if adapter.luid is None:
        return None
    sample = _COUNTERS.sample()
    if sample is None:
        return None
    engine, memory = sample
    if not any(_luid_of(n) == adapter.luid for n, _ in engine + memory):
        return None
    return {"gpu_percent": int(round(engine_percent(engine, adapter.luid))),
            "vram_used": dedicated_used(memory, adapter.luid)}


def card_stats(adapter: Adapter) -> dict:
    """The /system/stats `gpu` entry for an AMD or Intel card.

    Same four keys and types as the NVIDIA entry, so nothing reading the
    STABLE endpoint breaks; `vendor` and `live` are added. With no counters,
    `live` is False and the two use figures are 0 (not measured), which the
    dashboard shows as name and memory only.
    """
    live = live_use(adapter)
    return {
        "name": adapter.name,
        "vram_used": live["vram_used"] if live else 0,
        "vram_total": adapter.dedicated_bytes,
        "gpu_percent": live["gpu_percent"] if live else 0,
        "vendor": adapter.vendor,
        "live": live is not None,
    }
