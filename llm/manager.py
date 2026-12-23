"""Model management helpers for the CLI.

Lets users see what's installed in Ollama, what their hardware can run,
and switch the active model with one command — without editing YAML by hand.
"""

import re
from pathlib import Path

import requests

from llm.providers.base import LLMError

# Rough VRAM guide for Ollama default (4-bit) quantizations.
#
# ONE axis: what the machine can hold. Every row answers "how much VRAM do you
# have", and recommend_for() hands out exactly these. An earlier version
# appended rows like "Newer Gemma" and "Multilingual" here, which put
# non-hardware values under a "Your hardware" heading and left the note column
# carrying licences, warnings and hardware advice at once. Anything that is not
# a hardware tier belongs in OTHER_MODELS below.
#
# Stays on the Gemma 3 line because that is what has been run against real
# streams here. Newer is not automatically better, and a stranger's first
# launch is the wrong place to discover otherwise.
# One row per tier, no model listed twice. gemma3:4b previously appeared under
# both "CPU only / iGPU" and "6-8 GB VRAM", which reads as a mistake even
# though it is the same correct answer to both.
#
# The Gemma 4 edge builds belong here, not off to one side. e2b and e4b are
# built to run on ordinary local machines, which is precisely this audience —
# treating them as exotic would be wrong.
#
# The last value is what a fresh download of the model is, in whole GB (1e9
# bytes): the layers of its public manifest added up,
# https://registry.ollama.ai/v2/library/<model>/manifests/<tag>, read on
# 2026-12-21. Setup says it before it downloads. Change a model, change its size.
RECOMMENDATIONS = [
    ("CPU / iGPU, no graphics card", "gemma3:4b",
     "runs on the processor. Slower, but it works — and it is one of the three tested", 3),   # 3.35
    ("Under 6 GB VRAM, or an older PC", "gemma4:e2b",
     "smallest edge build; made to run on modest hardware", 5),   # 4.59
    ("6 GB VRAM", "gemma4:e4b",
     "the larger edge build, a step up from e2b at the same job", 7),   # 6.58
    ("8 GB VRAM", "gemma:7b",
     "the model everything here was tested on, and the default in settings.yaml", 5),   # 5.01
    ("10-12 GB VRAM", "gemma3:12b",
     "big quality jump for scoring, and tested here", 8),   # 8.16
    ("16-24 GB VRAM", "gemma3:27b", "best local Gemma", 17),   # 17.41
]

# NOTE ON TESTING, true of both tables: only gemma:7b, gemma3:4b and gemma3:12b
# have been run against real streams. Everything else is listed because it is a
# sensible size for the hardware and is free to use commercially, not because
# clip quality has been measured with it. They will work — the app talks to all
# of them identically through Ollama — but nobody has checked whether they pick
# better or worse moments.
#
# The other axis: chosen for a reason other than how much VRAM you have.
#
# Licence is called out because this audience monetises its clips. Everything
# here is free to run locally, but the terms differ — Qwen and Mistral are
# Apache-2.0, Phi-4 is MIT, Llama and Gemma carry their own terms that permit
# commercial use with conditions. DeepSeek-R1 is MIT and gpt-oss is Apache-2.0.
# Nemotron's NVIDIA Open Model License allows commercial use with no registration
# and no credit; its attribution notice applies only to redistributing the model
# itself, which nothing here does.
#
# Deliberately absent: Cohere's Aya Expanse and Command-R7B, excellent
# multilingually and licensed CC-BY-NC, so they cannot be used for anything
# anyone earns from. Also GLM-4 9B, whose licence requires registering with
# Zhipu and showing a "Built with glm-4" credit before any commercial use.
OTHER_MODELS = [
    ("Translation / multilingual", "qwen3:8b / qwen3:14b",
     "strongest multilingual here; set as llm.translation_model. Apache-2.0"),
    ("Permissive licence", "mistral-nemo:12b / phi4:14b",
     "Apache-2.0 and MIT, no additional terms"),
    ("Older, still solid", "llama3.1:8b / qwen2.5:14b",
     "swap freely, same one-line change"),
    # Reasoning models. OllamaBackend adjusts what they are sent: DeepSeek-R1
    # answers without thinking, while gpt-oss and Nemotron keep reasoning
    # because they return empty clip lists without it.
    ("DeepSeek reasoning", "deepseek-r1:8b / deepseek-r1:14b",
     "MIT. 8 GB or 16 GB of VRAM"),
    ("OpenAI open model", "gpt-oss:20b",
     "Apache-2.0. Wants 16 GB of VRAM. It thinks before every answer, so it is "
     "the slowest here, especially on a 12 GB card"),
    ("NVIDIA Nemotron", "nemotron-3-nano:4b",
     "NVIDIA Open Model License. Small enough for 6 GB of VRAM, and thinks "
     "before answering"),
]


# AMD and Intel cards run the model through Ollama's Vulkan backend, which on
# Windows cannot read exactly how much of the card is free, while the desktop
# keeps part of it. A 16 GB card would otherwise be handed gemma3:27b (about
# 17 GB) and spill into system memory. So their tier is chosen from 85% of the
# card, one tier down at the edges; the real size is still what is printed.
VULKAN_MARGIN = 0.85

# What a first-time setup downloads on an AMD or Intel card: the small model,
# whatever the card could hold. Nobody here can check that Vulkan loads on
# their driver, and if it does not, a bigger model on the processor is far
# slower than this one. The card-sized model stays the Models page's advice.
UNTESTED_FIRST_PULL = "gemma3:4b"


def sizing_gb(vram_gb: float | None, vendor: str | None = None) -> float | None:
    """The memory figure tier choices are made from: the card's own, or 85%
    of it on AMD/Intel (VULKAN_MARGIN). NVIDIA and XPU are passed through."""
    if vram_gb and vendor in ("amd", "intel"):
        return vram_gb * VULKAN_MARGIN
    return vram_gb


def recommend_for(vram_gb: float | None, *, vendor: str | None = None,
                  card_name: str | None = None, built_in: bool = False) -> dict:
    """The model to suggest, with the card's make taken into account.

    Called with only `vram_gb` (NVIDIA, Intel XPU, no card), the answer is
    exactly the table's, as it always was. `vendor` "amd"/"intel" with a
    figure means a card running the model through Vulkan: the tier comes from
    sizing_gb(), the reason names the card, and `first_pull` says what setup
    downloads first. `built_in` with no figure is graphics inside the
    processor.
    """
    if built_in and not vram_gb and card_name:
        return {
            "model": "gemma3:4b",
            "reason": f"Your {card_name} is built into the processor, so this is the "
                      "small model. It runs on the processor. OpenRouter is faster on this PC.",
        }
    if not (vram_gb and vendor in ("amd", "intel")):
        return _recommend_by_size(vram_gb)
    rec = _recommend_by_size(sizing_gb(vram_gb, vendor))
    make = "AMD" if vendor == "amd" else "Intel"
    name = card_name or f"{make} graphics card"
    rec = {
        "model": rec["model"],
        "reason": f"Sized for your {name} ({vram_gb:.0f} GB), leaving room for the "
                  f"desktop. The AI model runs on {make} cards through Vulkan, which "
                  "has not been tested by the developer.",
    }
    if rec["model"] != UNTESTED_FIRST_PULL:
        rec["first_pull"] = UNTESTED_FIRST_PULL
        rec["reason"] += (f" Setup starts with the small {UNTESTED_FIRST_PULL}; once clips "
                          f"come out quickly, switch to {rec['model']} on the Models page.")
    return rec


def _recommend_by_size(vram_gb: float | None) -> dict:
    """The model to suggest for this machine, from the table above.

    Lives here so there is ONE answer. The setup wizard used to decide this
    for itself in TypeScript and disagreed with the table on the same page —
    a 12 GB card was told gemma3:12b by the Models page and gemma:7b by the
    wizard, in the same app.

    A model that doesn't fit in VRAM spills into system RAM and crawls, which
    reads as broken rather than slow, so the sizes here are deliberately
    conservative.
    """
    if not vram_gb or vram_gb <= 0:
        return {
            "model": "gemma3:4b",
            "reason": "No graphics card detected, so this is the small model — "
                      "it runs on the processor. Clipping works, it just takes longer.",
        }
    if vram_gb >= 16:
        return {
            "model": "gemma3:27b",
            "reason": f"{vram_gb:.0f} GB of VRAM fits the largest model, "
                      "which picks and titles clips best.",
        }
    if vram_gb >= 10:
        return {
            "model": "gemma3:12b",
            "reason": f"Sized for {vram_gb:.0f} GB of VRAM — a big quality jump "
                      "over the smaller models for choosing clips.",
        }
    if vram_gb >= 7:
        return {
            "model": "gemma:7b",
            "reason": f"{vram_gb:.0f} GB of VRAM fits the model this app was built "
                      "and tested against, which is the safest thing to start on.",
        }
    if vram_gb >= 6:
        return {
            "model": "gemma4:e4b",
            "reason": f"Sized for {vram_gb:.0f} GB of VRAM — the larger of the two "
                      "edge builds, made for cards this size.",
        }
    return {
        "model": "gemma4:e2b",
        "reason": f"Only {vram_gb:.0f} GB of VRAM, so this is the smallest edge "
                  "build. A larger model would spill out of the card and crawl.",
    }


def download_gb(tag: str) -> int | None:
    """What downloading a recommended model is, in whole GB; None for a model
    the table doesn't list."""
    return next((gb for _hardware, model, _note, gb in RECOMMENDATIONS if model == tag), None)


def installed_models(host: str, timeout: float = 15) -> list[dict]:
    """Models currently pulled in Ollama: [{"name", "size_gb"}]."""
    response = requests.get(f"{host.rstrip('/')}/api/tags", timeout=timeout)
    response.raise_for_status()
    return [
        {"name": m["name"], "size_gb": m.get("size", 0) / 1e9}
        for m in response.json().get("models", [])
    ]


def model_is_installed(tag: str, installed: list[str]) -> bool:
    """Whether `tag` names one of the models Ollama actually has.

    Ollama reports "gemma:7b"; a config may say "gemma:7b", "ollama/gemma:7b",
    or just the family. All three have to match the same model.
    """
    return installed_as(tag, installed) is not None


def installed_as(tag: str, installed: list[str]) -> str | None:
    """The name Ollama lists `tag` under, matched as model_is_installed
    matches it, or None.

    A family is not a model Ollama can load: it reads a bare "gemma3" as
    gemma3:latest, and answers 404 when only gemma3:12b was pulled. So the
    name handed back is always one Ollama listed: the exact one, then the
    family's ":latest", then a member of the family.
    """
    wanted = tag.split("/")[-1]
    if wanted in installed:
        return wanted
    if f"{wanted}:latest" in installed:
        return f"{wanted}:latest"
    family = [m for m in installed if m.startswith(f"{wanted}:") or m.split(":")[0] == wanted]
    # Ollama lists the most recently pulled first, so its order says only
    # which came last: with gemma3:27b and gemma3:4b both pulled, a small card
    # got the 27b whenever it was pulled second. RECOMMENDATIONS runs smallest
    # first, so the member taken is the one that runs on the most machines. A
    # family it doesn't list keeps Ollama's order.
    for _hardware, recommended, _note, _gb in RECOMMENDATIONS:
        if recommended in family:
            return recommended
    return family[0] if family else None


def missing_model(model: str) -> LLMError:
    """The error for a local model Ollama doesn't have, in words a creator
    can act on. The queue row offers the Models page on "isn't downloaded.
    Download it on the Models page" (QueueItem.tsx), so the two are changed
    together."""
    named = f"The AI model {model}" if model else "The AI model"
    return LLMError(
        "model_unavailable",
        f"{named} isn't downloaded. Download it on the Models page, or choose a model you have.",
    )


def resolve_usable_model(host: str, configured: str) -> str | None:
    """The model this app will really load, or None if there is not one.

    Selected, installed and recommended are three different things, and
    conflating them is what failed Store certification: setup downloaded the
    model it *recommended* while the health check demanded the model that was
    *configured*, and nothing reconciled the two. So this is the single answer
    to "what will actually run", and the check, the pipeline and the UI all ask
    it rather than each deciding for themselves.

    Any installed model counts. RECOMMENDATIONS is advice about what runs well
    on which hardware; treating it as a list of permitted models is exactly the
    bug, so it is used only to break ties.
    """
    try:
        installed = [m["name"] for m in installed_models(host)]
    except Exception:
        return None  # Ollama unreachable; the runtime check reports that
    return usable_model_in(configured, installed)


def usable_model_in(configured: str, installed: list[str]) -> str | None:
    """resolve_usable_model's answer from a list Ollama has already given:
    None only when the list is empty."""
    if not installed:
        return None
    if configured:
        name = installed_as(configured, installed)
        if name:
            return name  # what Ollama listed, never the bare family (#149)

    # Nothing selected that can be used, so pick for them rather than stopping.
    # Preferring the recommendation order means the choice matches what the
    # Models page would have suggested, instead of whatever Ollama lists first.
    for _hardware, tag, _note, _gb in RECOMMENDATIONS:
        name = installed_as(tag, installed)
        if name:
            return name
    return installed[0]


def switch_model(settings_path: Path, model_tag: str) -> str:
    """Rewrite the `model:` line in the quick-setup block at the top of
    settings.yaml (preserves all user comments). Returns the new spec."""
    text = settings_path.read_text(encoding="utf-8")
    new_text, n = re.subn(
        r"(?m)^(model:\s*)\S+", rf"\g<1>{model_tag}", text, count=1
    )
    if n == 0:
        raise RuntimeError(f"No 'model:' line found in {settings_path}")
    settings_path.write_text(new_text, encoding="utf-8")
    return model_tag if "/" in model_tag else f"ollama/{model_tag}"
