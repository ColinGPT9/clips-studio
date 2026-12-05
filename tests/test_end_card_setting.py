"""The end card's one-line safety (fix-1205): video/outro.py enabled() counts
only a real true. A hand-typed quoted "false" or "no" is a non-empty string,
which bool() read as on; quoted values, 0, a blank and a missing key are all
off. The Settings page reads it the same way (GET /settings)."""

import pytest
import yaml

pytest.importorskip("numpy", reason="video/outro.py draws the end card with numpy, which CI does not install")

from video import outro


@pytest.mark.parametrize("value", ["false", "False", "no", "off", "0", "", "true", "yes", 0, 1, 1.0, None, [], {}])
def test_only_a_real_true_turns_the_end_card_on(value):
    # Even a quoted "true" is off: the Settings switch writes a bare one.
    assert outro.enabled({"clips": {"outro": value}}) is False


def test_a_real_true_is_on_and_a_missing_key_is_off():
    assert outro.enabled({"clips": {"outro": True}}) is True
    assert outro.enabled({"clips": {"outro": False}}) is False
    assert outro.enabled({"clips": {}}) is False
    assert outro.enabled({}) is False
    assert outro.enabled({"clips": None}) is False
    assert outro.enabled({"clips": "outro"}) is False


@pytest.mark.parametrize("line, on", [
    ("outro: true", True), ("outro: True", True),
    # YAML's own words for true, as settings.yaml is read (PyYAML, YAML 1.1).
    ("outro: yes", True), ("outro: on", True),
    ("outro: false", False), ("outro: no", False), ("outro: off", False),
    ('outro: "false"', False), ("outro: 'no'", False), ('outro: "true"', False),
    ("outro: 0", False), ("outro: 1", False), ("outro:", False), ("outro: ~", False),
])
def test_settings_yaml_as_typed_by_hand(line, on):
    config = yaml.safe_load(f"clips:\n  {line}\n")
    assert outro.enabled(config) is on, line


def test_the_settings_page_reads_it_as_the_pipeline_does():
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "server" / "api.py").read_text(encoding="utf-8")
    body = source[source.index("def get_settings():"):source.index('@app.patch("/settings")')]
    assert '"outro": outro_enabled(config)' in body
    assert "from video.outro import enabled as outro_enabled" in body
