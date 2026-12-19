"""A slot freed between two posts is the next clip's.

The plan counts its times from now, seconds included, so it stepped over a gap
exactly as wide as the spacing (seen in a desktop test: 6:22 PM stayed empty
because the next try was 6:23:11). Standard library only.
"""

from datetime import datetime, timedelta, timezone

from publish.schedule import daily_after, to_rfc3339

NOW = datetime(2026, 7, 1, 12, 0, 0, tzinfo=timezone.utc)
DAY2 = datetime(2026, 7, 2, 12, 21, 52, tzinfo=timezone.utc)


def _plan(taken, count=1, *, first=NOW + timedelta(minutes=23, seconds=11), per_day=5, gap=1, **kwargs):
    return daily_after([to_rfc3339(t) for t in taken], count, per_day, gap, to_rfc3339(first),
                       now=NOW, **kwargs)


def _today():
    """A full day, so the next free slot is tomorrow."""
    return [NOW + timedelta(minutes=20 + 60 * i) for i in range(5)]


def test_a_gap_between_two_posts_is_filled():
    taken = [*_today(), DAY2, DAY2 + timedelta(hours=2, seconds=51)]
    assert _plan(taken) == [to_rfc3339(DAY2 + timedelta(hours=1))]


def test_two_gaps_in_a_row_are_both_filled_and_the_next_clip_goes_after():
    taken = [*_today(), DAY2, DAY2 + timedelta(hours=3)]
    got = _plan(taken, 4)
    assert got[:2] == [to_rfc3339(DAY2 + timedelta(hours=h)) for h in (1, 2)]
    assert got == sorted(got)
    assert got[2].startswith("2026-07-02") and got[3].startswith("2026-07-03")


def test_the_spacing_and_the_day_budget_still_hold():
    taken = [*_today(), DAY2, DAY2 + timedelta(minutes=110)]   # 1 h 50 apart: no room
    everything = sorted([*taken, *(datetime.fromisoformat(t.replace("Z", "+00:00"))
                                   for t in _plan(taken, 12))])
    assert all(b - a >= timedelta(hours=1) for a, b in zip(everything, everything[1:], strict=False))
    per_day = {}
    for t in everything:
        per_day[t.date()] = per_day.get(t.date(), 0) + 1
    assert max(per_day.values()) <= 5


def test_the_night_between_two_runs_is_not_a_gap():
    taken = [*_today()[:2], DAY2 + timedelta(hours=6)]
    first = NOW + timedelta(hours=2)   # today's two are used up
    assert _plan(taken, first=first, per_day=2) == [to_rfc3339(first + timedelta(days=1))]


def test_a_deleted_first_post_of_a_day_gives_its_slot_back():
    taken = [*_today(), *(DAY2 + timedelta(hours=h) for h in (1, 2, 3, 4))]
    assert _plan(taken, first=NOW + timedelta(hours=7), freed=[to_rfc3339(DAY2)]) == [to_rfc3339(DAY2)]


def test_a_freed_time_that_is_past_or_too_close_is_left_out():
    start = NOW + timedelta(minutes=23, seconds=11)
    assert _plan([], freed=[to_rfc3339(NOW - timedelta(hours=2)), "not a time"]) == [to_rfc3339(start)]
    near = DAY2 + timedelta(minutes=30)
    assert to_rfc3339(near) not in _plan([*_today(), DAY2], 3, freed=[to_rfc3339(near)])


def test_a_chosen_start_time_keeps_its_hours():
    first = (datetime(2026, 7, 2, 9, 0).astimezone()).astimezone(timezone.utc)
    evening = [first + timedelta(hours=10), first + timedelta(hours=12)]
    got = _plan(evening, 2, first=first, per_day=4, local_start=True)
    assert got == [to_rfc3339(first), to_rfc3339(first + timedelta(hours=1))]
