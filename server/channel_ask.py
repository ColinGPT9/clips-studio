"""AI Chat: a channel the person named is never left out of a plan.

A small local model sometimes plans a post without the channel it was asked
for, and a plan without a channel goes to every connected one. So this checks
the plan call against the person's own words, by code. When several channels
are connected on a platform, the words name a connected one and the call says
nothing about the channel, the model is told so and has to say which ones it
means ("all" is an answer, so "everywhere except channel1" works). When it
leaves them out again, there is no plan, and AI Chat asks which channel.

Only the names that are really connected count, never a list of words. Words
that name no channel change nothing: the plan goes to every connected channel
and its card names them.
"""

import json
import re
import unicodedata

from publish import targets
from publish.errors import PublishError

PLANS = ("schedule_clips_plan", "publish_plan")

# Scripts written without spaces: a name right against them is still a name.
_NO_SPACES = "\u0e00-\u0e7f\u1100-\u11ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
_LETTER = rf"[^\W{_NO_SPACES}]"

UNREADABLE = ("That was refused: the channels connected to WoopSocial could not be read just now, so this plan "
              "can't say where it would go. Nothing was planned. Tell the person to ask again in a moment.")


def _plain(text) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text or ""))).strip().casefold()


def names_in(text: str, names) -> list[str]:
    """The names that stand in `text` as words of their own, with or without
    "@", in any letter case. A name inside a longer connected one ("gamer" in
    "gamer two") is not counted for it."""
    rest, found = _plain(text), []
    for name in sorted(dict.fromkeys(names), key=lambda n: -len(_plain(n))):
        plain = _plain(str(name or "").lstrip("@"))
        if not plain:
            continue
        left = rf"(?<!{_LETTER})" if re.match(_LETTER, plain[0]) else ""
        right = rf"(?!{_LETTER})" if re.match(_LETTER, plain[-1]) else ""
        rest, hits = re.subn(left + re.escape(plain) + right, "\n", rest)
        if hits:
            found.append(name)
    return found


def _at(names) -> str:
    return "@" + targets.named(names)


class ChannelAsk:
    """One message's check. `request` is server.mcp's client."""

    def __init__(self, message: str, history: list[dict] | None, request):
        self.message = message or ""
        self.history = [m for m in history or () if isinstance(m, dict)]
        self.request = request
        self.turn = 0
        self.note = ""                   # where a direct YouTube plan goes, for its card
        self.asked: dict | None = None   # what to ask the person, while no plan has answered it
        self._missed_at = 0              # the model's turn that first left the channel out
        self.give_up = False             # left out again after being told
        self._rows: list[dict] | None = None

    def next_turn(self) -> None:
        self.turn += 1

    # ---- what is connected -------------------------------------------------

    def _woop(self) -> list[dict] | None:
        """WoopSocial's accounts; [] when it isn't set up, None when they
        can't be read."""
        if self._rows is None:
            status = self.request("GET", "/woopsocial/status") or {}
            if not (status.get("enabled") and status.get("has_key")):
                self._rows = []
                return []
            try:
                got = self.request("GET", "/woopsocial/connections") or {}
            except Exception:
                return None
            self._rows = [{"platform": a.get("platform"), "name": str(a.get("username") or a.get("id") or "")}
                          for a in got.get("accounts") or []]
        return self._rows

    def _profiles(self) -> list[str]:
        """Upload-Post's profiles: named, they are no channel of this plan."""
        try:
            if not (self.request("GET", "/uploadpost/status") or {}).get("enabled"):
                return []
            return [str(p.get("username") or "")
                    for p in (self.request("GET", "/uploadpost/profiles") or {}).get("profiles") or []]
        except Exception:
            return []

    # ---- what the person said ----------------------------------------------

    def _words(self, names: list[str]) -> tuple[str, bool]:
        """The person's words this plan answers, and whether they are the
        answer to a question about channels. Their message, and the ones
        before it as long as each reply in between only asked something."""
        from server.agent import PLAN_TOOLS, asks_back

        words = [self.message]
        for m in reversed(self.history):
            text = str(m.get("content") or "")
            if m.get("role") == "user":
                words.append(text)
                continue
            planned = any(isinstance(s, dict) and s.get("tool") in PLAN_TOOLS and s.get("ok", True)
                          for s in m.get("steps") or ())
            if planned or not re.search(r"[?？؟]", text) or not asks_back(text.replace("？", "?").replace("؟", "?")):
                break
            if len(names_in(text, names)) > 1:
                return "\n".join(words), True
        return "\n".join(words), False

    # ---- the check ---------------------------------------------------------

    def check(self, name: str, args: dict) -> str | None:
        """The answer for the model when its plan leaves out a channel the
        person named, else None: the plan goes ahead."""
        if name not in PLANS:
            return None
        self.note = ""
        told = self._schedule(args) if name == "schedule_clips_plan" else self._direct(args)
        if told is None:
            self.asked, self._missed_at = None, 0
        return told

    def _miss(self, asked: dict, told: str) -> str:
        self.asked = asked
        if not self._missed_at:
            self._missed_at = self.turn
        elif self.turn > self._missed_at:
            # Two plans of one turn were both made before it was told.
            self.give_up = True
        return told

    def _schedule(self, args: dict) -> str | None:
        try:
            choice = targets.read_accounts(targets.choice_from_args(args), keep_all=True)
            platforms = targets.read_platforms(args.get("platforms")) or [p for p in choice if p] or ["youtube"]
        except PublishError:
            return None   # the tool refuses it, with what to send
        silent = [] if "" in choice else [p for p in platforms if p not in choice]
        if not silent:
            return None
        rows = self._woop()
        if rows is None:
            return UNREADABLE
        groups = {p: [r["name"] for r in rows if r["platform"] == p and r["name"]] for p in silent}
        groups = {p: names for p, names in groups.items() if len(names) > 1}
        if not groups:
            return None
        everyone = [r["name"] for r in rows]
        words, answering = self._words(everyone)
        named = names_in(words, everyone)
        # On a platform left open, or on none this plan posts to.
        going = {_plain(r["name"]) for r in rows if r["platform"] in platforms}
        open_names = {_plain(n) for names in groups.values() for n in names}
        missed = [n for n in named if _plain(n) in open_names or _plain(n) not in going]
        if not missed and not answering:
            missed = names_in(words, self._profiles())
        if not missed and not answering:
            return None
        why = (f"the person named {_at(missed)}" if missed
               else "the person was asked which channel and has answered")
        where = "; ".join(f"{targets.platform_label(p)}: {_at(names)}" for p, names in groups.items())
        one = json.dumps(dict.fromkeys(groups, "exact name"))
        every = json.dumps(dict.fromkeys(groups, "all"))
        return self._miss(
            {"channels": {targets.platform_label(p): names for p, names in groups.items()}, "default": ""},
            f"That was refused: {why}, but this plan says nothing about the channel, so it would go to every "
            f"connected one ({where}). They wrote: \"{self.message.strip()[:300]}\". Call schedule_clips_plan again "
            f"now with everything as before, and with accounts. For the channel they mean: accounts {one}, with "
            f"commas between several names. Only if they asked for every channel: accounts {every}.")

    def _direct(self, args: dict) -> str | None:
        """publish_plan always uploads to the default YouTube channel."""
        try:
            if targets.choice_from_args(args) is not None:
                return None   # the tool refuses a channel itself
        except PublishError:
            return None
        status = self.request("GET", "/youtube/status") or {}
        if not status.get("enabled"):
            return None
        mine = status.get("accounts") or []
        default = status.get("channel") or {}
        own = [str(default[k]) for k in ("title", "handle") if default.get(k)]
        if not own:
            return None
        woop = [r["name"] for r in self._woop() or () if r["platform"] == "youtube"]
        others = [str(a[k]) for a in mine for k in ("title", "handle") if a.get(k) and a.get("id") != default.get("id")]
        others = [n for n in others + woop if _plain(n.lstrip("@")) not in {_plain(o.lstrip("@")) for o in own}]
        if not others:
            return None
        words, _ = self._words(own + others)
        named = names_in(words, own + others)
        if named:
            self.note = f"This goes to {_at(own[0])}, your default YouTube channel."
        missed = [n for n in named if n in others]
        if not missed:
            return None
        through = ("Use schedule_clips_plan with that channel in accounts instead."
                   if set(missed) & set(woop) else
                   "Tell them they can choose another default channel in Settings, and make no plan.")
        listed = [str(a.get("title") or a.get("handle")) for a in mine if a.get("title") or a.get("handle")]
        return self._miss(
            {"channels": {"YouTube": list(dict.fromkeys(listed + woop))}, "default": "" if woop else own[0]},
            f"That was refused: the person named {_at(missed)}, but this plan always uploads to the default "
            f"YouTube channel, {_at(own[0])}. {through}")

    # ---- what AI Chat says ---------------------------------------------------

    def question(self) -> str:
        """The question in English; the window builds it in its own language
        from `asked` (lib/assistantChat.ts channelQuestion)."""
        if not self.asked:
            return ""
        where = "; ".join(f"{p}: {_at(names)}" for p, names in self.asked["channels"].items())
        if self.asked["default"]:
            return (f"Nothing is planned yet. Which channel should this go to? Connected now: {where}. Uploads to "
                    f"YouTube go to your default channel, {_at(self.asked['default'])}. "
                    "You can choose another one in Settings.")
        return (f"Nothing is planned yet. Which channel should this go to? Connected now: {where}. "
                "Name one or more, or say all of them.")

    def answer(self, reply: str) -> str | None:
        """The app's own question when the model's reply leaves a missing
        channel open; None when it asked for it itself."""
        if not self.asked:
            return None
        names = [n for group in self.asked["channels"].values() for n in group]
        if not self.give_up and re.search(r"[?？؟]", reply or "") and len(names_in(reply, names)) > 1:
            return None
        return self.question()
