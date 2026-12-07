"""A Layout change in the editor is not a processed video (KG, desktop test
run 2): the Queue page never lists one, in any section. The Editor page
follows the job itself and says there how it went, failure included.

- core.queue.snapshot leaves editor_layout jobs out of Processing, Up next,
  Completed and Failed, and out of the "videos remaining" count;
- every other job type is listed exactly as before;
- GET /jobs, which the editor reads to follow its change, still has them,
  and Clear completed / Clear failed still remove them;
- the Editor page shows a Layout change's failure in its strip, and the
  notice no longer promises "a few seconds".
"""

import json
from pathlib import Path

from core import queue
from core.state import StateDB

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"


def _jobs(tmp_path):
    db = StateDB(tmp_path / "state.db")
    ids = {}
    for status in ("done", "failed", "cancelled", "running", "queued"):
        ids[("process", status)] = db.add_job("process", json.dumps({"url": "https://example.com/v"}),
                                              video_id=f"v-{status}", title="A video")
        ids[("editor_layout", status)] = db.add_job(
            "editor_layout", json.dumps({"project_id": "p1", "gaming": {"layout": "reaction"}}),
            title="A clip")
        for kind in ("process", "editor_layout"):
            db.set_job(ids[(kind, status)], status=status, error="It broke." if status == "failed" else "")
    return db, ids


def _listed(snap) -> dict:
    return {section: {row["id"] for row in snap[section]}
            for section in ("processing", "queued", "completed", "failed")}


def test_the_queue_page_never_lists_a_layout_change(tmp_path):
    db, ids = _jobs(tmp_path)
    try:
        listed = _listed(queue.snapshot(db))
    finally:
        db.close()
    every = set().union(*listed.values())
    for status in ("done", "failed", "cancelled", "running", "queued"):
        assert ids[("editor_layout", status)] not in every, status
    assert listed == {
        "processing": {ids[("process", "running")]},
        "queued": {ids[("process", "queued")]},
        "completed": {ids[("process", "done")]},
        "failed": {ids[("process", "failed")], ids[("process", "cancelled")]},
    }


def test_other_job_types_are_listed_as_before(tmp_path):
    db = StateDB(tmp_path / "state.db")
    try:
        made = {kind: db.add_job(kind, json.dumps({"n": 1})) for kind in ("render", "translate", "editor_languages")}
        for job_id in made.values():
            db.set_job(job_id, status="done")
        completed = {row["id"]: row["type"] for row in queue.snapshot(db)["completed"]}
    finally:
        db.close()
    assert completed == {job_id: kind for kind, job_id in made.items()}


def test_the_jobs_stay_readable_and_clearable(tmp_path):
    db, ids = _jobs(tmp_path)
    try:
        # The editor follows its change through GET /jobs (db.list_jobs).
        types = {row["id"]: row["type"] for row in db.list_jobs(limit=100)}
        assert all(types[ids[("editor_layout", s)]] == "editor_layout"
                   for s in ("done", "failed", "running"))
        queue.clear(db, "completed")
        queue.clear(db, "failed")
        left = {row["id"] for row in db.list_jobs(limit=100)}
    finally:
        db.close()
    for status in ("done", "failed", "cancelled"):
        assert ids[("editor_layout", status)] not in left, status
    assert ids[("editor_layout", "running")] in left


def test_the_editor_page_says_a_layout_change_failed():
    page = (UI / "pages" / "Editor.tsx").read_text(encoding="utf-8")
    block = page[page.index("const failed = await changeLayout("):]
    block = block[:block.index("} finally {")]
    assert "if (failed) showEditorNotice({ text: failed, failure: true })" in block
    assert block.index("else {") < block.index("clearEditorNotice()") < block.index("giveKeysAfterChange()")


def test_the_layout_notice_does_not_promise_a_few_seconds():
    lib = (UI / "lib" / "editor.ts").read_text(encoding="utf-8")
    body = lib[lib.index("export async function changeLayout"):]
    body = body[:body.index("\n}\n")]
    assert "t('The editor reopens with the new layout in a moment.')" in body
    assert "few seconds" not in body


def test_the_queue_page_has_no_layout_special_case_left():
    page = (UI / "pages" / "Queue.tsx").read_text(encoding="utf-8")
    assert "job.status === 'running' ? live : undefined" in page
    assert "job.type !== 'editor_layout'" not in page
