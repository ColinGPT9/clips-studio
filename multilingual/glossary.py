"""Terms that must survive translation unchanged.

A creator's channel name, the games they play, their collaborators and
their catchphrases are the things a translator most often mangles — and
they're exactly what the app already learned into creator_knowledge. This
turns that into a do-not-translate list the translation prompt carries, so
"CreatorName" stays "CreatorName" and a catchphrase renders the same way in
every video instead of drifting per clip.

Read-only against the existing tables: nothing here writes to or changes
creator data.
"""

import re

# Knowledge types whose text names a THING (proper nouns), versus types
# that describe behaviour and shouldn't be mined for terms.
_NAME_TYPES = ("game", "series", "collaborator", "catchphrase")
_STOPWORDS = {
    "the", "and", "with", "from", "that", "this", "they", "them", "their",
    "about", "into", "when", "what", "where", "which", "while", "would",
    "could", "should", "have", "has", "had", "for", "his", "her", "its",
}


def _unmistakable(tok: str, shouty: bool = False) -> bool:
    """CamelCase or digit-bearing — a name no matter the context — plus
    ALLCAPS, but only where capitals still mean something.

    `shouty` says the surrounding text is mostly capitals, as YouTube
    titles usually are ("I TEST DROVE A 1:1 Koenigsegg Agera S HH!"). There,
    ALLCAPS marks emphasis rather than a name, and trusting it put ordinary
    verbs like TEST and DROVE on the do-not-translate list — so those words
    stayed English in every translated caption."""
    if re.search(r"[a-z][A-Z]", tok) or re.search(r"\d", tok):
        return True
    return tok.isupper() and not shouty


def _is_shouty(text: str) -> bool:
    """Is this text mostly capitals? Measured over letters only."""
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 8:
        return False
    return sum(c.isupper() for c in letters) / len(letters) > 0.6


def _candidate_terms(text: str, strict: bool = False) -> list[str]:
    """Names worth protecting from translation.

    strict=True keeps ONLY unmistakable ones. Clip titles are Title Case,
    so every ordinary word there looks like a proper noun — "Possible
    Sibling & Candy Challenge" put Possible/Sibling/Candy/Challenge on the
    do-not-translate list and the model then (correctly) refused to
    translate the title at all.

    strict=False additionally keeps multi-word capitalised sequences —
    "Jane Doe" is a real name, "Black" on its own is not."""
    text = text or ""
    out: list[str] = []
    # In a TITLE, capitals are emphasis, not naming: "I TEST DROVE A ..." is
    # shouting, not four proper nouns. Titles therefore contribute only
    # structurally name-like tokens (CamelCase, digit-bearing). Real game and
    # collaborator names still arrive through creator_knowledge below, which
    # is learned from what was actually said.
    shouty = strict or _is_shouty(text)
    if not strict:
        for seq in re.findall(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\b", text):
            if not all(w.lower() in _STOPWORDS for w in seq.split()):
                out.append(seq)
    for tok in re.findall(r"[A-Za-z][A-Za-z0-9'_-]{2,}", text):
        if tok.lower() in _STOPWORDS:
            continue
        if _unmistakable(tok, shouty):
            out.append(tok)
    return out


def build(db, creator_id: int | None, video_title: str = "", limit: int = 25) -> list[str]:
    """Do-not-translate terms for this creator, most useful first.

    The creator's own rulings win over anything detected automatically: a
    word they marked `ignore` is dropped even if the detector liked it, and
    a word they marked `protect` is kept even if nothing would have found
    it (a sponsor, a Discord handle, an in-joke).

    Never raises and never blocks translation: with no creator or no
    knowledge it simply returns what it can find in the video title."""
    terms: list[str] = []
    seen: set[str] = set()
    ignored: set[str] = set()

    def add(t: str) -> None:
        key = t.lower()
        if key not in seen and key not in ignored and 2 < len(t) <= 40:
            seen.add(key)
            terms.append(t)

    # Read the rulings first so `ignored` is populated before anything is
    # added, and the creator's own words lead the list.
    try:
        for r in db.terms_for(creator_id):
            if r["rule"] == "ignore":
                ignored.add(str(r["term"]).lower())
        for r in db.terms_for(creator_id):
            if r["rule"] == "protect":
                add(str(r["term"]))
    except Exception:
        pass  # a missing table must never block translation

    try:
        if creator_id is not None:
            row = db.conn.execute(
                "SELECT display_name FROM creators WHERE creator_id = ?", (creator_id,)
            ).fetchone()
            if row and row["display_name"]:
                add(str(row["display_name"]))
            for k in db.conn.execute(
                "SELECT knowledge_type, information FROM creator_knowledge"
                " WHERE creator_id = ? ORDER BY knowledge_id DESC LIMIT 60",
                (creator_id,),
            ):
                if k["knowledge_type"] in _NAME_TYPES:
                    for t in _candidate_terms(k["information"]):
                        add(t)
            for a in db.conn.execute(
                "SELECT username FROM platform_accounts WHERE creator_id = ?", (creator_id,)
            ):
                if a["username"]:
                    add(str(a["username"]))
    except Exception:
        pass  # glossary is a bonus, never a blocker

    # Titles are Title Case: only unmistakable names from them. A file's
    # name is not a title (an added file is titled by it, "real_150s"):
    # nothing from it.
    if not looks_like_file_name(video_title):
        for t in _candidate_terms(video_title, strict=True):
            if "_" not in t:          # a name with underscores is a file's
                add(t)
    return terms[:limit]


def looks_like_file_name(title: str) -> bool:
    """Whether a video's title is a file's name rather than words: one
    run with no spaces that has an underscore, a dot or a digit in it
    ("real_150s", "IMG-2034", "stream.part1")."""
    title = (title or "").strip()
    return bool(title) and not re.search(r"\s", title) and bool(re.search(r"[_.\d]", title))
