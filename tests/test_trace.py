import threading

import pytest

from redtogreen.trace import Trace, args_hash, load, redact, replay

KEYS = {"v", "run_id", "seq", "ts", "step", "kind", "tool", "args", "untrusted",
        "tokens_in", "tokens_out", "cost_usd", "detail"}


def test_schema_keys(tmp_path):
    t = Trace("r1", tmp_path)
    rec = t.emit("s1", "saw", detail="hi")
    assert set(rec) == KEYS
    assert rec["v"] == 1 and rec["ts"].endswith("Z")
    assert set(load(t.path)[0]) == KEYS


def test_bad_kind(tmp_path):
    with pytest.raises(ValueError):
        Trace("r1", tmp_path).emit("s", "nope")


@pytest.mark.parametrize("secret,kind", [
    ("sk-" + "ant-" + "x" * 20, "anthropic_key"),
    ("gh" + "p_" + "a" * 20, "github_token"),
    ("gh" + "o_" + "a" * 20, "github_token"),
    ("gh" + "s_" + "a" * 20, "github_token"),
    ("github_" + "pat_" + "a" * 20, "github_token"),
    ("Bearer " + "abc.def" * 3, "bearer"),
    ("AK" + "IA" + "A" * 16, "aws_key"),
])
def test_redact_secrets(secret, kind):
    out = redact({"a": ["x " + secret + " y"]})
    assert out == {"a": [f"x [REDACTED:{kind}] y"]}


def test_redact_home():
    assert redact("/Users/bob/src/x") == "~/src/x"
    assert redact("/home/al/y") == "~/y"


def test_emit_redacts(tmp_path):
    t = Trace("r", tmp_path)
    rec = t.emit("s", "called", "t", {"k": "sk-" + "ant-" + "z" * 20}, detail="/Users/bob/a")
    assert "ant-" not in str(rec["args"]) and rec["detail"] == "~/a"


def test_replay_order(tmp_path):
    t = Trace("r", tmp_path)
    t.emit("1", "called", "a", {"x": 1})
    t.emit("2", "received", "a")
    t.emit("3", "called", "b", {"y": 2})
    assert replay(t.path) == [("a", args_hash({"x": 1})), ("b", args_hash({"y": 2}))]
    assert args_hash({"a": 1, "b": 2}) == args_hash({"b": 2, "a": 1})
    assert len(args_hash({})) == 16


def test_thread_safety(tmp_path):
    t = Trace("r", tmp_path)

    def work():
        for _ in range(100):
            t.emit("s", "saw")

    ths = [threading.Thread(target=work) for _ in range(4)]
    [x.start() for x in ths]
    [x.join() for x in ths]
    assert sorted(r["seq"] for r in load(t.path)) == list(range(1, 401))


def test_redact_extra_patterns(monkeypatch):
    from redtogreen.trace import redact
    gh = "gh" + "u_" + "a" * 30
    url = "https://user:" + "p" * 12 + "@example.com/repo.git"
    tok = "token " + "z" * 20
    secret = "s" * 24
    monkeypatch.setenv("GITHUB_TOKEN", secret)
    out = redact(f"{gh} {url} {tok} x{secret}x")
    assert gh not in out and "p" * 12 not in out and "z" * 20 not in out and secret not in out
