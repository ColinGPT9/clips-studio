"""The containment guards CodeQL recognises (py/path-injection): a name that
arrives as data only ever names something inside the app's own folder."""

import os

import pytest

from core.paths import inside
from kitty_editor import registry


def test_inside_keeps_a_plain_name(tmp_path):
    assert inside(tmp_path, "a.json") == tmp_path / "a.json"
    assert inside(tmp_path / "x", "sub" + os.sep + "b.mov") == tmp_path / "x" / "sub" / "b.mov"


@pytest.mark.parametrize("name", ["..", "../a.json","", ".", os.path.abspath(os.sep), None])
def test_inside_refuses_what_leaves_the_folder(tmp_path, name):
    assert inside(tmp_path / "x", name) is None


def test_inside_refuses_a_sibling_with_the_same_prefix(tmp_path):
    assert inside(tmp_path / "x", "../xy/a.json") is None


def test_project_folder_and_checked_id(tmp_path):
    pid = registry.new_id()
    assert registry.folder(tmp_path, pid) == registry.root(tmp_path) / pid
    assert registry.checked_id(tmp_path, pid) == pid
    for bad in ("..", "../" + pid, pid.upper(), pid + "/x", ""):
        with pytest.raises(registry.NotFound):
            registry.checked_id(tmp_path, bad)
