"""T25: .agentware.toml has exactly track and pitch."""

import tomllib
from pathlib import Path

DATA = tomllib.loads((Path(__file__).resolve().parents[1] / ".agentware.toml").read_text())


def test_keys_are_exactly_track_and_pitch():
    assert set(DATA) == {"track", "pitch"}


def test_track_is_developer_workflow():
    assert "Developer Workflow" in DATA["track"]


def test_pitch_is_one_short_line():
    pitch = DATA["pitch"]
    assert isinstance(pitch, str) and pitch.strip()
    assert "\n" not in pitch
    assert len(pitch) <= 160
