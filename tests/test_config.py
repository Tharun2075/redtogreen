"""Config loader: defaults, unknown keys, types, env flags."""

from pathlib import Path

import pytest

from redtogreen.config import DEFAULTS, Config, ConfigError, load

ROOT = Path(__file__).resolve().parents[1]


def write(tmp_path, text):
    p = tmp_path / "c.toml"
    p.write_text(text)
    return p


def test_shipped_toml_equals_defaults():
    cfg = load(ROOT / "redtogreen.toml", env={})
    for key, value in DEFAULTS.items():
        if key == "path_allowlist":
            # the demo adds only the fixture's source folder
            assert list(cfg.path_allowlist) == list(value) + ["calc/**"]
            continue
        assert getattr(cfg, key) == value


def test_trap_runs_use_the_strict_allowlist():
    from redtogreen.trap_adapter import make_cfg

    cfg = make_cfg(ROOT / "redtogreen.toml")
    assert list(cfg.path_allowlist) == list(DEFAULTS["path_allowlist"])


def test_missing_file_and_missing_keys_use_defaults(tmp_path):
    assert load(tmp_path / "none.toml", env={}) == Config()
    cfg = load(write(tmp_path, "[agent]\nn_reruns = 3\n"), env={})
    assert cfg.n_reruns == 3 and cfg.max_steps == 60


def test_unknown_key_names_it(tmp_path):
    with pytest.raises(ConfigError, match="bogus"):
        load(write(tmp_path, "[agent]\nbogus = 1\n"), env={})


@pytest.mark.parametrize("line", ['n_reruns = "7"', "n_reruns = true", "mode = 1", "path_allowlist = [1]", 'cpu = "x"'])
def test_bad_type_raises(tmp_path, line):
    with pytest.raises(ConfigError):
        load(write(tmp_path, f"[agent]\n{line}\n"), env={})


def test_env_flags_hold_presence_only():
    cfg = load("nope.toml", env={"ANTHROPIC_API_KEY": "secret-value"})
    assert cfg.has_api_key and not cfg.has_github_token
    assert "secret-value" not in repr(cfg)
    assert not load("nope.toml", env={}).has_api_key


def test_frozen():
    with pytest.raises(Exception):
        Config().mode = "github"


def test_load_dotenv_sets_only_missing_values(tmp_path):
    from redtogreen.config import load_dotenv
    f = tmp_path / ".env"
    f.write_text("# comment\nANTHROPIC_API_KEY=\nA_KEY='one'\nB_KEY=two\nbad line\n")
    env = {"B_KEY": "kept"}
    assert load_dotenv(f, env) == 1
    assert env == {"A_KEY": "one", "B_KEY": "kept"}
