"""Multimodal fusion: combines transcript, audio, visual, and reaction
signals into one 0-100 clip score.

    final = w_text*text + w_visual*visual + w_reaction*reaction
          + w_audio*audio + w_engagement*engagement      (weights in config)

Candidates come from two pools:
  1. transcript pool — Gemma's picks (analysis/highlights.py), now informed
     by an EVENTS timeline built from the signals
  2. signal pool — windows where combined audio+visual excitement exceeds
     the configured percentile; their transcript text is scored by Gemma in
     one extra call so they compete on equal footing

After dedup, the top finalists go through a RERANK pass: Gemma orders them
against each other (relative judgment — far more reliable for small local
models than absolute 0-100 scoring, which clusters).
"""

import json
import re
import time
from pathlib import Path

import numpy as np

from analysis import highlights
from analysis import intent as clip_intent
from analysis.audio_features import extract_audio_features
from analysis.visual_features import extract_visual_features, reaction_for_window
from core import cancel, progress
from core.models import ClipCandidate, Rejection, Segment
from llm.base import LLMBackend, generate_json, raise_if_out

try:
    # Sports (sports/): used only when a job has a sport. Without the package
    # everything else here runs as it always has.
    from sports.core import clips as sport_clips
    from sports.core import detect as sport_detect
    from sports.core import select as sport_select
except ImportError:
    sport_clips = sport_detect = sport_select = None

# The shape rerank.txt asks for; held to it on a cloud model (llm.base.generate_json).
ORDER_SCHEMA = {
    "type": "object",
    "properties": {"order": {"type": "array", "items": {"type": "integer"}}},
    "required": ["order"],
    "additionalProperties": False,
}

RERANK_PROMPT_PATH = Path(__file__).resolve().parent.parent / "config" / "prompts" / "rerank.txt"


def find_clips(
    video_path: Path,
    segments: list[Segment],
    llm: LLMBackend,
    config: dict,
    signals: tuple[dict, dict] | None = None,
    creator_context=None,  # creator.retrieval.CreatorContext | None
    weight_bias: dict | None = None,  # per-channel multipliers from creator.learning
    audience: "np.ndarray | None" = None,  # analysis.hype curve (chat/heatmap), 0..1
    measure_reaction: bool = True,  # False for a stream scored as gaming (core.modes.measures_reaction)
    gaming=None,  # analysis.gaming.GamingProfile: score as a gaming stream
    chat=None,  # analysis.chat_moments.ChatSignal: what chat's reactions mark
    sounds=None,  # analysis.game_audio.GameSounds: what the game's own sound marks
    intent=None,  # analysis.intent.ClipIntent: the person's direction; only ever adds
    sport=None,  # sports.core.profile.SportProfile: a match, scored for its moments (sports/)
) -> tuple[list[ClipCandidate], list[Rejection]]:
    clips_cfg = config["clips"]
    analysis_cfg = config["analysis"]
    scoring_cfg = config.get("scoring", {})
    weights = scoring_cfg.get(
        "weights",
        {"text": 0.30, "visual": 0.20, "reaction": 0.20, "audio": 0.20, "engagement": 0.10},
    )
    if sport is not None and gaming is None:
        # A match answers what the gaming path asks (sports/core/profile.py),
        # so its proven evidence (the voice jump, the crowd and whistle,
        # on-screen text, event windows, the capped bonus) runs with the
        # sport's data in it.
        gaming = sport
    # Clip selection (scoring.selection, analysis/highlights.py): 2 changes how
    # a standard run's candidates are found, scored and fitted. A gaming stream
    # and a match keep their own path, whatever it says.
    selection = highlights.selection_version(config) if gaming is None and sport is None else 1
    if gaming is not None:
        # The standard weights (analysis/gaming.py): talk is judged as on any
        # stream, and the game adds on top (the game bonus below).
        weights = dict(gaming.weights)
    if weight_bias:
        # Learned from the user's own keep/edit/export behavior for THIS
        # creator — bounded (max 20% shift per channel) and renormalized.
        from creator.learning import apply_bias

        weights = apply_bias(weights, weight_bias)
        print("  Using learned scoring preferences for this creator")

    # "About this creator" (creator/retrieval.py): what the person wrote about
    # them, as one labelled line of background in the prompts that find, score
    # and order clips. It adds no points. Nothing written: every prompt is
    # exactly as before.
    creator_note = getattr(creator_context, "note", "") or ""

    # ---- 1. extract + normalize signals --------------------------------
    progress.emit(stage="signals")
    if signals is not None:
        # Precomputed by the pipeline in the background while Whisper was
        # transcribing — this stage costs nothing on that path.
        audio_raw, visual_raw = signals
        print("  Using audio/visual signals precomputed during transcription")
    else:
        print("  Extracting audio signals...")
        audio_raw = extract_audio_features(video_path)
        print("  Extracting visual signals...")
        visual_raw = extract_visual_features(video_path)

    audio_excitement = _combine([_pct(audio_raw[k]) for k in ("spike", "burst", "noisiness") if k in audio_raw])
    visual_activity = _combine([_pct(visual_raw[k]) for k in ("motion", "scene_cut", "flash") if k in visual_raw])
    combined = _combine([a for a in (audio_excitement, visual_activity) if a.size])

    events = _build_events(audio_excitement, visual_activity, visual_raw)
    if events:
        print(f"  {len(events)} notable audio/visual events detected")

    # ---- the gaming profile's evidence that something happened in the game --
    # Only for a gaming stream; standard scoring never builds any of it.
    game_curve = np.zeros(0, dtype=np.float32)
    voice = np.zeros(0, dtype=np.float32)
    chat_curve = np.zeros(0, dtype=np.float32)
    game_sound = np.zeros(0, dtype=np.float32)
    people_sound = np.zeros(0, dtype=np.float32)
    screen = None
    guidance = ""
    events_title = None
    if gaming is not None:
        voice, voice_events = _voice_jump(audio_raw, segments)
        sources = [(voice, 0.6)]
        game_events = list(voice_events)
        if chat is not None:
            chat_curve = chat.curve
            sources.append((chat_curve, 0.9))
            game_events += list(chat.events)
        if sounds is not None:
            # The game's sound (gunfire, a goal, a crash) is the game saying
            # so; a scream or laughter is mostly the people playing it.
            game_sound, people_sound = sounds.game, sounds.people
            sources += [(game_sound, 0.7), (people_sound, 0.5)]
            game_events += list(sounds.events)
        game_curve = _soft_or(sources)
        if scoring_cfg.get("read_screen", True) and game_curve.size and getattr(gaming, "reads_screen", True):
            # What the game writes on screen in those moments: an event's
            # banner, or a menu chat reacted to.
            screen = _read_screen(video_path, game_curve, segments, clips_cfg, gaming)
            if screen is not None:
                game_events += list(screen.events)
                game_events += [(s0, f"ON SCREEN: a menu, queue or settings screen ({words})")
                                for s0, _e0, words in screen.menus]
        events = sorted(events + game_events, key=lambda ev: ev[0])
        guidance = gaming.guidance("clips")
        # Per chunk when the stream changes game part way through.
        if len({str(g.get("name") or "") for g in gaming.games}) > 1:
            guidance = lambda start, end: gaming.guidance("clips", start, end)  # noqa: E731
        events_title = "GAME / CHAT / AUDIO EVENTS (from signal analysis):"
        print(f"  {'Sports' if sport is not None else 'Gaming'}: scoring as a "
              f"{gaming.spec.get('label', 'game')}{'' if sport is not None else ' stream'}"
              + (f" ({gaming.game})" if gaming.game else "")
              + f": {len(chat.events) if chat is not None else 0} chat moment(s), "
              f"{len(sounds.events) if sounds is not None else 0} game sound(s), "
              f"{len(voice_events)} voice jump(s)")

    # ---- 2. candidate pools ---------------------------------------------
    candidates, _ = highlights.find_highlights(
        segments, llm,
        min_score=0,  # fusion owns thresholding now
        max_clips=999,
        min_duration=clips_cfg["min_duration"],
        max_duration=clips_cfg["max_duration"],
        max_overlap=1.1,  # fusion owns dedup too — keep all for scoring
        max_text_similarity=1.1,
        max_segment_reuse=1.1,
        chunk_seconds=analysis_cfg["chunk_seconds"],
        chunk_overlap_seconds=analysis_cfg["chunk_overlap_seconds"],
        long_video_threshold_seconds=analysis_cfg["long_video_threshold_seconds"],
        events=events,
        **({"guidance": _with_note(guidance, creator_note), "events_title": events_title}
           if gaming is not None else {}),
        **({"guidance": creator_note} if creator_note and gaming is None else {}),
        **({"selection": 2} if selection == 2 else {}),
    )

    # Candidate windows from signal peaks — detected PER MODALITY, not just
    # their mean. Averaging audio+visual hides content that is strong in only
    # ONE of them: a SILENT workout is visual-only, and the mean dilutes it
    # below the peak cutoff so it never becomes a candidate at all. Scanning
    # visual-alone and audio-alone peaks is what surfaces silent action (and
    # talk-free hype) for the scorer to judge. Dedup accumulates across all
    # three passes so the same moment isn't proposed twice.
    pk_pct = scoring_cfg.get("signal_peak_percentile", 90)
    peak_windows: list[tuple[float, float]] = []
    seen = list(candidates)
    if selection == 2:
        # Only a pick that can make the cut covers its moment: one the model
        # scored near zero no longer hides a hot moment it overlaps. The picks
        # are already scored here; min_score is the run's own bar.
        seen = [c for c in candidates if c.score >= clips_cfg["min_score"]]
    # Audience hype (chat density / most-replayed) is a first-class peak
    # source: a moment chat exploded over is a candidate even if the
    # transcript and A/V signals missed it.
    peak_signals = [visual_activity, audio_excitement, combined]
    if audience is not None and audience.size:
        peak_signals.append(audience)
    if gaming is not None and game_curve.size:
        # Each in-game moment is a candidate of its own, from a few seconds
        # before it (the setup) to the reaction, even with nothing said: a
        # quiet streamer's best play has no transcript line to be found by.
        # First, so the moment's own window (with its setup) is the one kept.
        for win in _event_windows(game_curve, segments, clips_cfg["min_duration"],
                                  clips_cfg["max_duration"], existing=seen):
            peak_windows.append(win)
            seen.append(ClipCandidate(start=win[0], end=win[1], score=0))
    for sig in peak_signals:
        for win in _signal_peak_windows(
            sig, segments,
            percentile=pk_pct,
            min_duration=clips_cfg["min_duration"],
            max_duration=clips_cfg["max_duration"],
            existing=seen,
            **({"video_end": max(segments[-1].end if segments else 0.0, float(sig.size))}
               if gaming is not None else {}),
            **({"strongest_first": True} if selection == 2 else {}),
        ):
            peak_windows.append(win)
            seen.append(ClipCandidate(start=win[0], end=win[1], score=0))
    if peak_windows:
        print(f"  {len(peak_windows)} signal-peak window(s) found beyond transcript picks "
              f"(per-modality: visual/audio/combined)")
        signal_cands = highlights.score_windows(
            segments, llm, peak_windows, events=events,
            **({"guidance": _with_note(gaming.guidance("windows"), creator_note), "events_title": events_title,
                "labels": {i: "game here: " + gaming.game_at(s0, e0)[0]
                           for i, (s0, e0) in enumerate(peak_windows) if gaming.game_at(s0, e0)[0]},
                "batch": 8}
               if gaming is not None else {}),
            **({"guidance": creator_note} if creator_note and gaming is None else {}),
            **highlights.window_options(selection),
        )
        # Signal peaks are seeded tight around the hot moment — grow them to a
        # full ~25s clip on sentence boundaries so action moments aren't tiny.
        if gaming is None:
            signal_cands = [
                highlights._fit_to_segments(
                    c, segments, clips_cfg["min_duration"], clips_cfg["max_duration"], target_duration=25.0,
                    **highlights.start_rules(selection, c, lead_in=highlights.LEAD_IN_SECONDS),
                )
                for c in signal_cands
            ]
        else:
            # One game moment makes a 15-35 s clip that starts before the play.
            # Snapping to sentences would move it to wherever the streamer
            # next spoke (often after the play), so it is only extended to
            # finish a line it would cut off.
            end_of_video = max(segments[-1].end if segments else 0.0, float(audio_excitement.size))
            signal_cands = [
                _frame_game_window(c, segments, clips_cfg["min_duration"], clips_cfg["max_duration"],
                                   end_of_video)
                for c in signal_cands
            ]
        candidates += signal_cands

    # ---- 2b. what the person asked for (analysis/intent.py) ---------------
    # Windows where an asked-for topic is said, or inside an asked-for range,
    # that no candidate covers yet: however many points a moment is offered,
    # it can only be picked if it is a candidate. Scored like signal peaks.
    if intent is not None:
        clip_intent.locate(intent, segments)
        end_of_video = max(segments[-1].end if segments else 0.0, float(audio_excitement.size))
        wanted = clip_intent.windows(intent, candidates, end_of_video)
        if wanted:
            print(f"  Clip direction: {len(wanted)} window(s) where what was asked for comes up")
            asked = highlights.score_windows(segments, llm, wanted, events=events,
                                             **({"guidance": creator_note} if creator_note else {}),
                                             **highlights.window_options(selection))
            for c in asked:
                c.source = "direction"
            candidates += [
                highlights._fit_to_segments(c, segments, clips_cfg["min_duration"],
                                            clips_cfg["max_duration"], target_duration=30.0,
                                            **highlights.start_rules(selection, c))
                for c in asked
            ]
            intent.added = len(asked)

    # ---- 2c. a match's moments (sports/) ----------------------------------
    # Goals, saves, cards: found where the crowd, the commentary, the whistle,
    # the screen and the scoreboard agree, each given its own window (the
    # build-up, the moment, the reaction) as a candidate scored like any other.
    sport_moments: list = []
    if sport is not None:
        highlights_choice = sport.option.get("highlights", "best")
        sport_moments = sport_detect.moments(
            sport, segments, curves=getattr(sport, "curves", None) or {}, voice=voice,
            screen=[(sec, desc) for sec, desc in events
                    if desc.startswith("ON SCREEN") and "menu" not in desc],
            board=getattr(sport, "board", None),
            video_end=max(segments[-1].end if segments else 0.0, float(audio_excitement.size)),
            min_len=clips_cfg["min_duration"], max_len=clips_cfg["max_duration"],
            extra_after=sport_select.post_extra(sport.spec, highlights_choice),
            extra_types=sport_select.event_types(sport.spec, highlights_choice) or (),
        )
        wanted = sport_clips.windows_to_add(sport_moments, candidates,
                                            getattr(sport, "one_play_per_clip", False))
        typed = sum(1 for e in sport_moments if e.confidence >= sport_clips.TYPED and e.type != "big_moment")
        print(f"  {sport.label}: {len(sport_moments)} moment(s), {typed} typed, "
              f"{sum(e.is_replay for e in sport_moments)} replay(s); scoring {len(wanted)} window(s)")
        if wanted:
            found = highlights.score_windows(
                segments, llm, [(e.start, e.end) for e in wanted], events=events,
                guidance=_with_note(sport.guidance("windows"), creator_note), events_title=events_title,
                batch=8)
            for c in found:
                c.source = "sport"
            candidates += found

    if not candidates:
        return [], []

    # ---- 3. fused scoring ------------------------------------------------
    for c in candidates:
        text = c.score / 100.0
        engagement = (c.engagement if c.engagement is not None else c.score) / 100.0
        audio = _window_mean(audio_excitement, c.start, c.end)
        visual = _window_mean(visual_activity, c.start, c.end)
        c.subscores = {
            "text": round(text * 100),
            "audio": round(audio * 100),
            "visual": round(visual * 100),
            "reaction": 50,  # placeholder until the per-window pass below
            "engagement": round(engagement * 100),
            "source": c.source,
        }
        if gaming is not None:
            # How strongly something happened in the game in this window: its
            # strongest moment counts most, so one big play isn't averaged away.
            c.subscores["game"] = (round(_window_peak(game_curve, c.start, c.end) * 100)
                                   if game_curve.size else 50)

    # Reaction (YOLO per window) is the expensive signal — compute it only
    # for candidates that need it; the rest keep a neutral 0.5.
    speech = {id(c): _speech_ratio(c, segments) for c in candidates}
    top_k = max(scoring_cfg.get("reaction_top_k", 8), min(24, len(candidates) // 3))
    provisional = sorted(
        candidates, key=lambda c: _fuse(c, weights, 0.5, speech[id(c)], game=gaming is not None),
        reverse=True
    )
    react_set = list(provisional[:top_k])
    # ALSO measure every visually-active candidate (motion present). Reaction
    # — is a prominent person mid-action? — is the DECIDING signal for a
    # workout/action clip and the gate for the action bonus, but with a
    # neutral 0.5 those clips rank low and get pre-filtered out before it is
    # ever measured. That catch-22 is why workouts never surfaced: they were
    # rejected on a reaction score that was never taken.
    in_set = {id(c) for c in react_set}
    for c in provisional[top_k:]:
        if c.subscores.get("visual", 0) >= 40 and id(c) not in in_set:
            react_set.append(c)
            in_set.add(id(c))
    n_reactions = len(react_set)
    if measure_reaction:
        print(f"  Scoring reactions for {n_reactions} candidate(s) "
              f"(incl. silent-action clips)...")
    else:
        # A stream scored as gaming, in the split or a Vertical Live: "a
        # person on screen, being emphasised" reads a game's characters as
        # people and a top-down game as nobody at all, which is how top-down
        # games once got no clips. The streamer's reaction is in their voice, which the audio
        # and text channels already score, so every candidate keeps the
        # neutral 50 rather than being judged on the game's characters.
        react_set, n_reactions = [], 0
        print("  Gaming: reactions left neutral (the game's characters are not the streamer)")
    for ri, c in enumerate(react_set, 1):
        # Each pass decodes video around the candidate and runs the detector,
        # so this loop is minutes of work with no natural stopping point.
        cancel.check_active()
        progress.emit(stage="reactions", current=ri, total=n_reactions)
        r = reaction_for_window(
            video_path, c.start, c.end,
            audio_excitement=_window_mean(audio_excitement, c.start, c.end),
            detector=config["tracking"]["detector"],
        )
        c.subscores["reaction"] = round(r * 100)
        # Distinguishes a MEASURED zero -- nothing person-shaped on screen --
        # from the neutral 50 placeholder above, which only means this
        # candidate never got the expensive pass. Without the marker the two
        # are indistinguishable downstream, and "we found no people" would be
        # claimed about windows nobody ever looked at.
        c.subscores["reaction_measured"] = 1

    ctx_cap = int(scoring_cfg.get("creator_context_max", 6))
    action_bonus = int(scoring_cfg.get("action_bonus", 10))
    audience_bonus = int(scoring_cfg.get("audience_bonus", 8))
    # A gaming stream's game adds value like creator context does: never
    # taking anything away, capped. Up to game_moment_max for how strongly the
    # game channel marks the clip, and game_bonus more when independent
    # witnesses agree something happened.
    game_bonus = int(scoring_cfg.get("game_bonus", 5))
    game_moment_max = int(scoring_cfg.get("game_moment_max", 7))
    # A light touch: most videos have no on-screen text worth reading, and
    # captions or an overlay can carry a menu word. It only applies as far as
    # the clip is quiet: talking in a lobby is judged on the talk.
    menu_penalty = int(scoring_cfg.get("menu_penalty", 6))
    n_context = 0
    n_action = 0
    n_hype = 0
    n_game = 0
    n_menu = 0
    n_intent = 0
    n_sport = 0
    sport_attached = sport_clips.attach(sport_moments, candidates) if sport is not None else {}
    for c in candidates:
        fused = round(100 * _fuse(c, weights, c.subscores["reaction"] / 100.0, speech[id(c)],
                                  game=gaming is not None))
        if gaming is not None:
            # What marked this moment, for the clip's score breakdown, and a
            # bonus when independent witnesses agree it happened: chat (the
            # audience), the game's own sound, and the streamer (a shout, a
            # scream, laughing). Loudness alone only backs chat up: gunfire
            # is loud, so it would always agree with the game's sound.
            hits = set()
            if chat_curve.size and _window_max(chat_curve, c.start, c.end) >= 0.5:
                hits.add("chat")
            if game_sound.size and _window_max(game_sound, c.start, c.end) >= 0.5:
                hits.add("game")
            if ((voice.size and _window_max(voice, c.start, c.end) >= 0.5)
                    or (people_sound.size and _window_max(people_sound, c.start, c.end) >= 0.5)):
                hits.add("streamer")
            if _window_max(audio_excitement, c.start, c.end) >= 0.92:
                hits.add("loud")
            # A menu, a queue or a settings screen isn't a moment, whatever
            # chat made of it.
            menu_here = [words for s0, e0, words in (screen.menus if screen is not None else [])
                         if min(c.end, e0) - max(c.start, s0) >= 0.5 * (c.end - c.start)]
            why, kinds = [], set()
            if menu_here:
                why.append(f"ON SCREEN: a menu, queue or settings screen ({menu_here[0]})")
                kinds.add("ON SCREEN")
            for sec, desc in events:
                kind = desc.split(":")[0]
                if (c.start - 1 <= sec <= c.end
                        and kind in ("CHAT", "STREAMER", "GAME SOUND", "SOUND", "ON SCREEN")
                        and kind not in kinds):
                    why.append(desc)
                    kinds.add(kind)
            if why:
                c.subscores["game_why"] = "; ".join(why[:3])
            on_menu = bool(menu_here)
            marked = round(menu_penalty * (1.0 - speech[id(c)])) if on_menu else 0
            if marked > 0:
                fused = max(0, fused - marked)
                c.subscores["menu"] = -marked
                n_menu += 1
            # On-screen text isn't a witness: most videos never show a banner,
            # and a caption can look like one. It still informs the AI and the
            # clip's breakdown.
            agree = (len(hits & {"chat", "game", "streamer"}) >= 2
                     or {"chat", "loud"} <= hits)
            strength = max(0.0, min(1.0, (c.subscores.get("game", 0) / 100.0 - 0.35) / 0.5))
            added = round(game_moment_max * strength) + (game_bonus if agree else 0)
            if added > 0 and not on_menu:
                fused = min(100, fused + added)
                c.subscores["game_bonus"] = added
                n_game += 1
        # Trending/drama moments (a creator/celebrity named, beef, controversy)
        # ride existing attention — give them a meaningful boost.
        if c.trending:
            fused = min(100, fused + 10)
            c.subscores["trending"] = True
        # Active-content archetype (workouts, sports, dance): a person
        # prominently MOVING performs well on social whether or not they're
        # talking — the value is the action, which the scorer under-credits
        # (casual workout narration grades as mediocre chatter), so it lands
        # right at the threshold. Surface more of it with a capped additive
        # nudge. Gated on on-screen person + motion — NOT on silence, since
        # creators often narrate while they work out — so a static talking
        # head is not promoted. Tunable via scoring.action_bonus.
        # Not for a gaming stream: a facecam over a moving game is "a person
        # on screen and motion" all stream long (it fired on every clip of
        # an Apex VOD); the game bonus above is its gaming counterpart.
        if (
            action_bonus > 0
            and gaming is None
            and c.subscores.get("reaction", 50) >= 55
            and c.subscores.get("visual", 0) >= 40
        ):
            fused = min(100, fused + action_bonus)
            c.subscores["action"] = action_bonus
            n_action += 1
        # Audience hype (chat replay density / YouTube most-replayed): a
        # small additive bonus only for windows near the TOP of the curve.
        # Deliberately capped below the content channels — the transcript/
        # visual context stays dominant, and gifted-sub message storms are
        # already neutralized upstream by unique-chatter counting.
        if audience is not None and audience_bonus > 0:
            h = _window_mean(audience, c.start, c.end)
            if h >= 0.85:
                b = round(audience_bonus * (h - 0.85) / 0.15)
                if b:
                    fused = min(100, fused + b)
                    c.subscores["hype"] = b
                    n_hype += 1
        # Creator-context callback (open storyline, catchphrase, collaborator):
        # a small ADDITIVE-ONLY nudge, hard-capped, from deterministic matching
        # against learned knowledge. Zero when nothing is known — cannot
        # degrade scoring for creators without (or with bad) knowledge.
        if creator_context is not None:
            from creator.retrieval import context_bonus

            clip_text = " ".join(
                s.text for s in segments if s.end > c.start and s.start < c.end
            )
            b, reasons = context_bonus(clip_text, creator_context, cap=ctx_cap)
            if b:
                fused = min(100, fused + b)
                c.subscores["context"] = b
                c.subscores["context_why"] = "; ".join(reasons)
                n_context += 1
        # The person's direction (analysis/intent.py): additive only and
        # capped, for the topic, range or style they asked for.
        if intent is not None:
            b, reasons = clip_intent.bonus(intent, c, _clip_text(c, segments))
            if b:
                fused = min(100, fused + b)
                c.subscores["intent"] = b
                c.subscores["intent_why"] = "; ".join(reasons)
                n_intent += 1
        # The match moment this clip shows (sports/): capped by its worth, a
        # goal most, a replay nothing.
        moment = sport_attached.get(id(c))
        if moment is not None:
            b = sport_clips.bonus(moment, sport)
            sport_clips.mark(c, moment, sport.event_label(moment.type), b)
            if b:
                fused = min(100, fused + b)
                n_sport += 1
        c.score = fused
    if n_context:
        print(f"  Creator context boosted {n_context} candidate(s) (max +{ctx_cap})")
    if n_action:
        print(f"  Active-content boosted {n_action} candidate(s) (+{action_bonus})")
    if n_hype:
        print(f"  Audience hype boosted {n_hype} candidate(s) (max +{audience_bonus})")
    if n_game:
        print(f"  Game moments added to {n_game} candidate(s) (up to +{game_moment_max + game_bonus})")
    if n_menu:
        print(f"  Menus and queues marked down: {n_menu} candidate(s) (up to -{menu_penalty})")
    if intent is not None:
        intent.boosted = n_intent
        print(f"  Clip direction boosted {n_intent} candidate(s) (max +{clip_intent.CAP})")
        # A must-have that was said is kept; one that wasn't is reported.
        clip_intent.require(intent, candidates, lambda c: _clip_text(c, segments),
                            clips_cfg["min_score"], analysis_cfg["max_overlap"])
        for label in intent.not_found:
            print(f"  Clip direction: couldn't find {label} in this video")
    sport_dropped: list = []
    if sport is not None:
        print(f"  {sport.label} moments added to {n_sport} candidate(s) (up to +{sport_clips.BONUS_MAX})")
        # One clip per moment, the Highlights choice and the period.
        candidates, sport_dropped, sport_notes = sport_clips.choose(
            sport, candidates, sport_attached, min_score=clips_cfg["min_score"],
            max_len=clips_cfg["max_duration"])
        sport.report_data = sport_clips.report(sport, sport_moments, candidates, sport_attached, sport_notes)
        if sport_dropped:
            print(f"  {sport.label}: {len(sport_dropped)} candidate(s) set aside "
                  f"(the same moment again, or not in the chosen highlights)")

    # ---- 4. dedup + threshold (reusing the proven logic) ------------------
    # max_clips_per_video == 0 means automatic: keep EVERY unique clip that
    # passes the quality bar — the bar (min_score) decides, not a count.
    # A 2-hour stream SHOULD yield far more clips than a 20-minute video.
    max_clips = clips_cfg.get("max_clips_per_video", 0)
    selection_cap = max_clips if max_clips > 0 else len(candidates)
    # A must-have the person asked for is chosen first, so a clip cap can't
    # squeeze it out. Without a direction the order is the score, as always.
    first = ((lambda c: (clip_intent.is_required(c), c.score))
             if intent is not None or sport is not None else None)
    # A sport that clips one play at a time (basketball): two clips of two
    # confirmed plays are never one for the commentary they share. On an NBA
    # game the winning basket, 20 s after the tying three, shared its
    # commentator's sentence and was left out as a repeat of it.
    two_plays = None
    if sport is not None and getattr(sport, "one_play_per_clip", False):
        def two_plays(c, k) -> bool:
            a, b = sport_attached.get(id(c)), sport_attached.get(id(k))
            return (a is not None and b is not None and a.confirmed and b.confirmed
                    and not a.is_replay and not b.is_replay and a.group != b.group)
    finalists, rejections = highlights._select_unique(
        candidates, segments,
        min_score=clips_cfg["min_score"],
        max_clips=selection_cap,
        max_overlap=analysis_cfg["max_overlap"],
        max_text_similarity=analysis_cfg["max_text_similarity"],
        max_segment_reuse=analysis_cfg["max_segment_reuse"],
        **({"priority": first} if first is not None else {}),
        **({"distinct": two_plays} if two_plays is not None else {}),
    )
    rejections += [Rejection(c, reason) for c, reason in sport_dropped]

    # ---- 4b. a gaming stream's best candidates, looked at -----------------
    # The first time anything sees the picture: a local model that takes
    # images is shown a few frames of each (analysis/game_vision.py). Not a
    # match: its question is about menus and lobbies.
    if gaming is not None and sport is None and finalists and scoring_cfg.get("look_at_game", True):
        _look_at_game(finalists, video_path, llm, gaming, segments, events)
        # Seen as a menu, or as nothing happening, can take a clip under the bar.
        under = [c for c in finalists if c.score < clips_cfg["min_score"]]
        if under:
            finalists = [c for c in finalists if c.score >= clips_cfg["min_score"]]
            rejections += [Rejection(c, "below_min_score") for c in under]
    # A match whose sport looks at its own clips (basketball: what a reaction
    # shot shows, the bench or courtside), with the same local model.
    look = getattr(sport, "look", None) if sport is not None else None
    if look is not None and finalists and scoring_cfg.get("look_at_game", True):
        try:
            look(finalists, video_path, llm)
        except cancel.CancelledError:
            raise
        except Exception as e:
            print(f"  ({sport.label}: looking at the frames failed: {e})")

    # ---- 5. rerank: relative judgment beats absolute scoring --------------
    # Batched: head-to-head comparison is only reliable for small groups, so
    # long videos with many finalists are reranked in rerank_pool-sized
    # batches of similar-scoring clips instead of being capped.
    batch_size = max(2, scoring_cfg.get("rerank_pool", 8))
    if len(finalists) > 1:
        finalists.sort(key=lambda c: c.score, reverse=True)
        reranked: list[ClipCandidate] = []
        # One LLM call per batch, and on a CPU-only machine each one is slow.
        # Reported per batch because this loop used to run silently: the bar
        # reached the end of "analyze" and then sat there, which is
        # indistinguishable from a hang.
        n_batches = (len(finalists) + batch_size - 1) // batch_size
        print(f"  Ranking {len(finalists)} finalist(s) in {n_batches} batch(es)...")
        for bi, i in enumerate(range(0, len(finalists), batch_size), 1):
            cancel.check_active()  # one more LLM call per batch
            progress.emit(stage="ranking", current=bi, total=n_batches)
            batch = finalists[i : i + batch_size]
            reranked += (_rerank(batch, segments, llm, gaming, **({"note": creator_note} if creator_note else {}))
                         if len(batch) > 1 else batch)
        finalists = sorted(reranked, key=lambda c: c.score, reverse=True)
    if first is not None:
        finalists.sort(key=first, reverse=True)  # a must-have survives the cap below too

    kept = finalists[:max_clips] if max_clips > 0 else finalists
    rejections += [Rejection(c, "over_limit") for c in finalists[len(kept):]]
    return kept, rejections


def _clip_text(c: ClipCandidate, segments: list[Segment]) -> str:
    return " ".join(s.text for s in segments if s.end > c.start and s.start < c.end)


def _fuse(c: ClipCandidate, weights: dict, reaction: float, speech_ratio: float = 1.0,
          game: bool = False) -> float:
    """Weighted multimodal score 0..1 from a candidate's subscores.

    Content-adaptive: for low-speech clips (workouts, action, b-roll) the
    text/engagement weight — which the LLM scores near zero when nobody is
    talking — is shifted onto the channels that actually carry NON-VERBAL
    content: VISUAL and REACTION (what and who is on screen). It is NOT put
    on audio, because for a silent clip low audio-excitement is just silence
    (an artifact of percentile-ranking against a talkier part of the video),
    so weighting audio up would penalize the very content we want to surface.
    A big lift or a fast rep then scores on what it shows, not on empty
    dialogue. Total weight is conserved, so talky clips are unaffected.

    game (a gaming stream): a quiet stretch's freed weight goes to what
    happened in the game (its game channel) and the sound instead, so a
    quiet streamer's big play is carried by the play itself. A clip with
    talking scores exactly as it would on any stream.
    """
    s = c.subscores or {}
    talky = max(0.0, min(1.0, speech_ratio))

    w_text = weights["text"] * talky
    w_eng = weights["engagement"] * talky
    freed = (weights["text"] - w_text) + (weights["engagement"] - w_eng)
    if game:
        return (
            w_text * s.get("text", 50) / 100.0
            + weights["visual"] * s.get("visual", 50) / 100.0
            + weights["reaction"] * reaction
            + weights["audio"] * s.get("audio", 50) / 100.0
            + w_eng * s.get("engagement", 50) / 100.0
            + freed * (0.7 * s.get("game", 50) + 0.3 * s.get("audio", 50)) / 100.0
        )
    carriers = weights["visual"] + weights["reaction"]
    boost = 1.0 + (freed / carriers if carriers > 0 else 0.0)

    return (
        w_text * s.get("text", 50) / 100.0
        + weights["visual"] * boost * s.get("visual", 50) / 100.0
        + weights["reaction"] * boost * reaction
        + weights["audio"] * s.get("audio", 50) / 100.0
        + w_eng * s.get("engagement", 50) / 100.0
    )


def _speech_ratio(c: ClipCandidate, segments: list[Segment]) -> float:
    """0 = silent, 1 = steady talking (~2 words/sec). Drives adaptive weights."""
    words = sum(
        len(sg.text.split())
        for sg in segments
        if sg.end > c.start and sg.start < c.end
    )
    dur = max(c.end - c.start, 1.0)
    return min(1.0, (words / dur) / 2.0)


# ---- signals ---------------------------------------------------------------


def _pct(x: np.ndarray) -> np.ndarray:
    """Percentile-rank normalization to 0..1 within this video."""
    if x.size == 0:
        return x
    order = x.argsort().argsort().astype(np.float32)
    return order / max(x.size - 1, 1)


def _combine(channels: list[np.ndarray]) -> np.ndarray:
    channels = [c for c in channels if c.size]
    if not channels:
        return np.zeros(0, dtype=np.float32)
    n = min(c.size for c in channels)
    return np.mean([c[:n] for c in channels], axis=0)


def _window_mean(signal: np.ndarray, start: float, end: float) -> float:
    if signal.size == 0:
        return 0.5  # no signal data -> neutral, not penalizing
    lo, hi = int(start), min(int(end) + 1, signal.size)
    if lo >= signal.size or hi <= lo:
        return 0.5
    return float(signal[lo:hi].mean())


def _window_max(signal: np.ndarray, start: float, end: float) -> float:
    if signal.size == 0:
        return 0.0
    lo, hi = int(start), min(int(end) + 1, signal.size)
    if lo >= signal.size or hi <= lo:
        return 0.0
    return float(signal[lo:hi].max())


def _window_peak(signal: np.ndarray, start: float, end: float) -> float:
    """A window's strongest second counts most: 0.6 x peak + 0.4 x mean, so a
    short burst isn't averaged away over a 25 s clip."""
    if signal.size == 0:
        return 0.5
    return 0.6 * _window_max(signal, start, end) + 0.4 * _window_mean(signal, start, end)


def _soft_or(sources: list[tuple[np.ndarray, float]]) -> np.ndarray:
    """Evidence from several independent sources, each 0..1 per second with
    a trust weight: 1 - product(1 - w*s). Agreement raises it; a missing
    source (an empty array) is simply absent, never a penalty."""
    sources = [(s, w) for s, w in sources if s.size]
    if not sources:
        return np.zeros(0, dtype=np.float32)
    n = max(s.size for s, _ in sources)
    miss = np.ones(n, dtype=np.float32)
    for sig, w in sources:
        x = np.zeros(n, dtype=np.float32)
        x[: sig.size] = np.clip(sig, 0.0, 1.0)
        miss *= 1.0 - w * x
    return (1.0 - miss).astype(np.float32)


def _voice_jump(audio_raw: dict, segments: list[Segment], max_events: int = 60) -> tuple[np.ndarray, list]:
    """Seconds where the streamer suddenly gets loud while talking: a shout, a
    laugh, a scream. The cheap stand-in for seeing their face react. Returns
    (0..1 per second, events).

    Measured against their own talking over the minute either side, not the
    stream's overall level: a quiet game stream's level is its silences, so
    against that, just talking read as 3-5x "louder than usual", and on a
    20-minute Apex stretch every clip had a "shout" (60, the cap)."""
    loud = np.asarray(audio_raw.get("loudness", np.zeros(0)), dtype=np.float32)
    n = loud.size
    if n == 0:
        return np.zeros(0, dtype=np.float32), []
    talking = np.zeros(n, dtype=bool)
    for sg in segments:
        words = sg.words or [{"start": sg.start, "end": sg.end}]
        for w in words:
            lo, hi = int(w.get("start", sg.start)), int(w.get("end", sg.end)) + 1
            talking[max(0, lo):min(n, hi)] = True
    if not talking.any():
        return np.zeros(n, dtype=np.float32), []
    usual = float(np.median(loud[talking]))
    level = np.full(n, usual, dtype=np.float32)
    for t in np.flatnonzero(talking):
        near = loud[max(0, t - 60):t + 61][talking[max(0, t - 60):t + 61]]
        if near.size >= 10:
            level[t] = float(np.median(near))
    ratio = loud / np.maximum(level, 1e-6)
    # Twice their usual voice starts to count; 3.5x is a full shout.
    jump = (np.clip((ratio - 2.0) / 1.5, 0.0, 1.0) * talking).astype(np.float32)
    events = []
    sec = 0
    while sec < n:
        if jump[sec] < 0.6:
            sec += 1
            continue
        end = sec
        while end + 1 < n and jump[end + 1] >= 0.6:
            end += 1
        peak = float(ratio[sec:end + 1].max())
        events.append((float(sec), f"STREAMER: sudden shout or laugh ({peak:.1f}x their usual voice)", peak))
        sec = end + 1
    events.sort(key=lambda ev: -ev[2])
    events = sorted(((t, d) for t, d, _p in events[:max_events]), key=lambda ev: ev[0])
    return jump.astype(np.float32), events


def _event_windows(
    game: np.ndarray,
    segments: list[Segment],
    min_duration: float,
    max_duration: float,
    existing: list[ClipCandidate],
    threshold: float = 0.5,
    before: float = 4.0,
    after: float = 18.0,
) -> list[tuple[float, float]]:
    """A window around each in-game moment the game curve marks: from a few
    seconds before it (the setup) to about 18 s after (the play and the
    reaction), within the clip limits; one per moment, none that an existing
    candidate already covers."""
    if game.size == 0:
        return []
    # The signals cover the whole video; a quiet stream's transcript can end
    # long before it does.
    video_end = max(segments[-1].end if segments else 0.0, float(game.size))
    hot = np.flatnonzero(game >= threshold)
    groups: list[list[int]] = []
    for sec in hot:
        if groups and sec - groups[-1][1] <= 3:
            groups[-1][1] = int(sec)
        else:
            groups.append([int(sec), int(sec)])
    # The strongest moments first, so the budget goes to them.
    groups.sort(key=lambda g: -float(game[g[0]:g[1] + 1].max()))
    out: list[tuple[float, float]] = []
    taken = list(existing)
    for lo, hi in groups:
        start = max(0.0, lo - before)
        end = min(video_end, max(hi + 6.0, lo + after))
        if end - start < min_duration:
            end = min(video_end, start + min_duration)
        end = min(end, start + max_duration)
        if end - start < min_duration - 1:
            continue
        c = ClipCandidate(start=start, end=end, score=0)
        if any(c.overlap_ratio(e) > 0.3 for e in taken):
            continue
        out.append((start, end))
        taken.append(c)
        if len(out) >= max(12, game.size // 240):
            break
    return sorted(out)


def _look_at_game(finalists: list[ClipCandidate], video_path, llm, gaming, segments: list[Segment],
                  events: list) -> None:
    """Show the local model frames of the best finalists and move each by
    what it sees (at most 10 points; taking points off only as far as the
    clip is quiet). Skipped, and said so, when the model
    can't take images: a text-only one, or any cloud model, since the video
    picture never leaves the PC."""
    from analysis import game_vision

    name = getattr(llm, "name", "the AI")
    try:
        sees = bool(llm.sees_images())
    except Exception:
        sees = False
    if not sees:
        print(f"  Looking at the frames: skipped, {name} isn't a local model that takes images "
              "(Gemma 3 and Gemma 4 are)")
        return
    if not game_vision.can_see(llm):
        print(f"  Looking at the frames: skipped, {name} says it takes images but couldn't tell "
              f"the colour of a test image{game_vision.what_helps(name)}")
        return
    count = min(len(finalists), game_vision.MAX_CANDIDATES)
    print(f"  Looking at the frames of the best {count} clip(s) with {name}...")
    t0 = time.monotonic()
    looked = game_vision.look_at(finalists, video_path, llm, gaming, segments, events,
                                 talk=lambda c: _speech_ratio(c, segments))
    seen = [c.subscores["seen"] for c in finalists if "seen" in c.subscores]
    print(f"  Looked at {looked} clip(s) in {time.monotonic() - t0:.0f}s: "
          f"{sum(d > 0 for d in seen)} raised, {sum(d < 0 for d in seen)} lowered")


def _read_screen(video_path, game_curve: np.ndarray, segments: list[Segment], clips_cfg: dict, gaming):
    """What the game writes on screen in the game-moment windows, strongest
    first (analysis/game_text.py); None when the OCR isn't installed."""
    from analysis import game_text

    if not game_text.available():
        return None
    from analysis.gaming import knowledge

    windows = _event_windows(game_curve, segments, clips_cfg["min_duration"], clips_cfg["max_duration"],
                             existing=[])
    windows.sort(key=lambda w: -float(game_curve[int(w[0]):int(w[1]) + 1].max()))
    t0 = time.monotonic()
    # A sport brings its own on-screen words (sports/core/profile.py).
    lexicon = getattr(gaming, "screen_lexicon", None) or knowledge().get("screen_text") or {}
    try:
        screen = game_text.read_screen(Path(video_path), windows, lambda s, e: gaming.game_at(s, e)[1],
                                       lexicon)
    except Exception as e:
        print(f"  (on-screen text unavailable: {e})")
        return None
    print(f"  On-screen text: read {screen.frames} frame(s) in {time.monotonic() - t0:.0f}s, "
          f"{len(screen.events)} event(s), {len(screen.menus)} menu screen(s)")
    return screen


def _frame_game_window(c: ClipCandidate, segments: list[Segment], min_duration: float,
                       max_duration: float, video_end: float) -> ClipCandidate:
    """A game moment's window as a 15-35 s clip (within the user's limits):
    grown after the play if short, never moved off its start, and extended
    only to finish a spoken line it would cut off."""
    lo = max(min_duration, 15.0)
    hi = max(lo, min(max_duration, 35.0))
    start = max(0.0, c.start)
    end = min(max(c.end, start + lo), start + hi, video_end)
    for sg in segments:
        if sg.start < end < sg.end and sg.end - start <= hi:
            end = min(sg.end, video_end)
    c.start, c.end = start, end
    return c


def _build_events(
    audio_excitement: np.ndarray,
    visual_activity: np.ndarray,
    visual_raw: dict,
    threshold: float = 0.92,
    max_events: int = 120,
) -> list[tuple[float, str]]:
    """Compact (second, description) list of standout moments for prompts."""
    events = []
    scene_cut = visual_raw.get("scene_cut", np.zeros(0))
    n = max(audio_excitement.size, visual_activity.size)
    for sec in range(n):
        parts = []
        a = audio_excitement[sec] if sec < audio_excitement.size else 0
        v = visual_activity[sec] if sec < visual_activity.size else 0
        if a > threshold:
            parts.append("AUDIO spike (shouting/laughter/cheering likely)")
        if v > threshold:
            parts.append("high visual activity")
        if sec < scene_cut.size and scene_cut[sec] >= 2:
            parts.append("rapid scene cuts")
        if parts:
            events.append((float(sec), " + ".join(parts)))
    if len(events) > max_events:  # keep the most spread-out subset
        step = len(events) / max_events
        events = [events[int(i * step)] for i in range(max_events)]
    return events


def _signal_peak_windows(
    combined: np.ndarray,
    segments: list[Segment],
    percentile: float,
    min_duration: float,
    max_duration: float,
    existing: list[ClipCandidate],
    video_end: float | None = None,
    *,
    strongest_first: bool = False,
) -> list[tuple[float, float]]:
    """Windows around signal peaks that no transcript candidate already covers.
    `video_end`: where the video ends when the transcript stops before it (the
    gaming profile passes the signals' length); by default the transcript's end.
    `strongest_first` (selection 2): the budget goes to the strongest peaks
    rather than the earliest (_strongest_peak_windows)."""
    if combined.size == 0:
        return []
    cutoff = np.percentile(combined, percentile)
    hot = combined >= cutoff

    # Merge consecutive/near-adjacent hot seconds into windows.
    windows: list[list[float]] = []
    for sec in np.flatnonzero(hot).astype(float):
        if windows and sec - windows[-1][1] <= 5:
            windows[-1][1] = sec
        else:
            windows.append([sec, sec])

    if video_end is None:
        video_end = segments[-1].end if segments else float(combined.size)
    if strongest_first:
        return _strongest_peak_windows(combined, windows, min_duration, max_duration, existing, video_end)
    result = []
    for lo, hi in windows:
        # Pad to minimum duration around the peak, clamp into the video.
        pad = max(0.0, (min_duration - (hi - lo)) / 2)
        start, end = max(0.0, lo - pad), min(video_end, hi + pad + 1)
        if end - start < min_duration:
            continue
        end = min(end, start + max_duration)
        c = ClipCandidate(start=start, end=end, score=0)
        if any(c.overlap_ratio(e) > 0.3 for e in existing):
            continue  # the transcript pool already found this moment
        result.append((start, end))
    # Scale the window budget with video length: ~1 per 5 minutes, min 12.
    # Long streams (esp. low-speech workouts) need more action candidates.
    return result[: max(12, combined.size // 300)]


def _strongest_peak_windows(
    signal: np.ndarray,
    windows: list[list[float]],
    min_duration: float,
    max_duration: float,
    existing: list[ClipCandidate],
    video_end: float,
) -> list[tuple[float, float]]:
    """Selection 2's window budget for _signal_peak_windows: the same windows,
    padded and checked the same way, but taken strongest peak first, so the
    budget isn't spent before a long video's later peaks are reached (signal
    candidates by quarter of the video ran 131/62/18/1). Handed back in time
    order."""
    budget = max(12, signal.size // 300)
    strength = [float(signal[int(lo):int(hi) + 1].max()) for lo, hi in windows]
    result = []
    for i in sorted(range(len(windows)), key=lambda i: -strength[i]):  # stable: ties in time order
        lo, hi = windows[i]
        pad = max(0.0, (min_duration - (hi - lo)) / 2)
        start, end = max(0.0, lo - pad), min(video_end, hi + pad + 1)
        if end - start < min_duration:
            continue
        end = min(end, start + max_duration)
        c = ClipCandidate(start=start, end=end, score=0)
        if any(c.overlap_ratio(e) > 0.3 for e in existing):
            continue  # the transcript pool already found this moment
        result.append((start, end))
        if len(result) >= budget:
            break
    return sorted(result)


# ---- rerank ------------------------------------------------------------------


def _with_note(guidance, note: str):
    """A prompt's guidance with the person's note about the creator
    (CreatorContext.note) as a last paragraph. No note: the guidance itself,
    untouched, so the prompt is exactly what it was."""
    if not note:
        return guidance
    if callable(guidance):
        return lambda start, end: _with_note(guidance(start, end), note)
    return f"{guidance.strip()}\n\n{note}" if guidance and guidance.strip() else note


def _rerank(finalists: list[ClipCandidate], segments: list[Segment], llm: LLMBackend,
            gaming=None, note: str = "") -> list[ClipCandidate]:
    """One LLM call ordering the finalists best-first; blends rank into score.
    `note`: the person's note about the creator, as background ("" for none)."""
    template = RERANK_PROMPT_PATH.read_text(encoding="utf-8")
    lines = []
    for i, c in enumerate(finalists):
        text = highlights._clip_text(c, segments)[:300]
        s = c.subscores or {}
        if gaming is None:
            signals = (f'audio={s.get("audio", "?")} visual={s.get("visual", "?")} '
                       f'reaction={s.get("reaction", "?")}')
        else:
            # In a game stream the game moment is what the clips are compared on.
            signals = (f'game={s.get("game", "?")} audio={s.get("audio", "?")} '
                       f'visual={s.get("visual", "?")}')
            if s.get("game_why"):
                signals += f' [{s["game_why"]}]'
        lines.append(f'{i}: [{c.start:.0f}s-{c.end:.0f}s] {signals} | "{text}"')
    prompt = template.replace("{candidates}", "\n".join(lines)).replace("{count}", str(len(finalists)))
    guidance = ""
    if gaming is not None:
        guidance = (gaming.guidance("rerank") + "\n- game (0-100) is how strongly chat, the "
                    "streamer's voice and the game itself mark an in-game moment in that clip.")
    prompt = prompt.replace("{mode_guidance}", highlights._guidance_block(_with_note(guidance, note)))

    try:
        raw = generate_json(llm, prompt, ORDER_SCHEMA)
        order = _parse_order(raw, len(finalists))
    except Exception as e:
        raise_if_out(llm, e)
        order = None
    if order is None:
        print("  Rerank: unparseable LLM output, keeping fused order")
        return sorted(finalists, key=lambda c: c.score, reverse=True)

    # Rerank only REORDERS and gives a small upward nudge to favorites — it
    # must never lower a clip's score (that would retroactively push clips
    # below the quality bar they already passed). Scores only go up, by 0-6.
    n = len(finalists)
    for rank, idx in enumerate(order):
        bonus = round((n - 1 - rank) / max(n - 1, 1) * 6)  # top +6 ... worst +0
        finalists[idx].score = min(100, finalists[idx].score + bonus)
        finalists[idx].subscores["rerank_position"] = rank + 1
    return sorted(finalists, key=lambda c: c.score, reverse=True)


def _parse_order(raw: str, n: int) -> list[int] | None:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
        order = [int(i) for i in data["order"]]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None
    if sorted(order) != list(range(n)):
        # Tolerate partial/duplicated lists: keep valid first occurrences, append missing.
        seen, cleaned = set(), []
        for i in order:
            if 0 <= i < n and i not in seen:
                cleaned.append(i)
                seen.add(i)
        cleaned += [i for i in range(n) if i not in seen]
        order = cleaned
    return order
