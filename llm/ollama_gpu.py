"""Where Ollama actually runs the AI model: graphics card, partly, or processor.

Read-only. Nobody working on Clips Kitty owns an AMD or Intel card, so whether
Ollama's Vulkan backend loads on a given Radeon or Arc driver can only be
learned from users' own reports. This puts the answer in the feedback report:

- `offload(host)`: Ollama's `/api/ps` for the loaded model, `size_vram`
  against `size` (all on the card, partly, or none).
- `devices(log_path)`: the `msg="inference compute"` lines Ollama writes at
  start-up for each device it will use (library CUDA / Vulkan / cpu, the
  card's name, integrated or discrete, memory), from the last start only.

Never changes a request: `num_gpu` is still never sent.
"""

from __future__ import annotations

import re
from pathlib import Path

_START = "Clips Kitty started Ollama"
_FIELD = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\S+)')


def offload(host: str, timeout: float = 2) -> dict | None:
    """{"model", "size", "size_vram", "share": "gpu"|"partial"|"cpu"} for the
    first loaded model, or None (nothing loaded, Ollama not answering)."""
    try:
        import requests

        models = requests.get(f"{host.rstrip('/')}/api/ps", timeout=timeout).json().get("models") or []
    except Exception:
        return None
    if not models:
        return None
    m = models[0]
    size = int(m.get("size") or 0)
    vram = int(m.get("size_vram") or 0)
    share = vram / size if size > 0 else 0.0
    return {"model": m.get("name") or m.get("model") or "?", "size": size, "size_vram": vram,
            "share": "gpu" if share >= 0.95 else "partial" if share > 0.05 else "cpu"}


def parse_devices(text: str) -> list[dict]:
    """The "inference compute" lines after the last start marker."""
    start = text.rfind(_START)
    if start >= 0:
        text = text[start:]
    out = []
    for line in text.splitlines():
        if 'msg="inference compute"' not in line:
            continue
        fields = {k: v.strip('"') for k, v in _FIELD.findall(line)}
        out.append({k: fields.get(k, "?") for k in ("library", "description", "type", "total")})
    return out


def devices(log_path: Path, tail_bytes: int = 256 * 1024) -> list[dict]:
    """parse_devices over the last `tail_bytes` of Ollama's log; [] if unreadable."""
    try:
        with open(log_path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - tail_bytes))
            return parse_devices(f.read().decode("utf-8", "replace"))
    except OSError:
        return []
