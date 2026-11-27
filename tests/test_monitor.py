"""Tests for the live monitor (T13 latency, T22 cost, markup safety)."""

import io
import threading
import time

from rich.console import Console

from redtogreen import monitor
from redtogreen.trace import Trace


def _console() -> Console:
    return Console(file=io.StringIO(), width=140, force_terminal=False)


def test_t13_latency(tmp_path):
    t = Trace("r13", tmp_path)
    con = Console(file=io.StringIO(), width=140, force_terminal=True)
    out: dict = {}

    def run() -> None:
        out["text"] = monitor.render(t.path, follow=True, console=con)

    th = threading.Thread(target=run)
    th.start()
    time.sleep(0.3)
    t0 = time.time()
    t.emit("s1", "called", tool="run_tests", args={"x": 1})
    seen = False
    while time.time() - t0 < 2:
        if "run_tests" in con.file.getvalue():
            seen = True
            break
        time.sleep(0.05)
    t.emit("end", "stopped")
    th.join(timeout=3)
    assert seen
    assert not th.is_alive()
    assert "STOPPED" in out["text"]


def test_t22_cost(tmp_path):
    t = Trace("r22", tmp_path)
    for c in (0.0123, 0.0201, 0.0050):
        t.emit("s", "called", tool="llm", tokens_in=10, tokens_out=5, cost_usd=c)
    assert "cost so far: $0.04" in monitor.render(t.path, once=True, console=_console())
    t2 = Trace("r22b", tmp_path)
    t2.emit("start", "saw", args={"llm": "replay"})
    t2.emit("s", "called", tool="llm", tokens_in=10, tokens_out=5, cost_usd=0.0)
    assert "cost so far: $0.00 (replay)" in monitor.render(t2.path, once=True, console=_console())


def test_markup_literal_and_untrusted(tmp_path):
    t = Trace("rm", tmp_path)
    t.emit("s", "decided", detail="[bold red]x[/]")
    t.emit("s", "called", tool="read", args={"p": "[bold red]y[/]"}, untrusted=True)
    text = monitor.render(t.path, once=True, console=_console())
    assert "[bold red]x[/]" in text
    assert "[untrusted]" in text
    assert "[bold red]y[/]" in text


def test_missing_and_partial(tmp_path):
    p = tmp_path / "none.jsonl"
    assert "waiting for trace" in monitor.render(p, once=True, console=_console())
    tail = monitor.Tail(p)
    p.write_text('{"kind": "saw"}\n{"kind": "ca')
    assert len(tail.read()) == 1
    with open(p, "a") as fh:
        fh.write('lled"}\n')
    assert tail.read() == [{"kind": "called"}]


def test_kill_state(tmp_path):
    t = Trace("rk", tmp_path)
    t.emit("s", "killed", detail="cap:steps")
    text = monitor.render(t.path, once=True, console=_console())
    assert "KILLED cap:steps" in text


def test_control_characters_are_escaped():
    from redtogreen.monitor import _clip
    out = _clip("ok\x1b]0;owned\x07\x9b2J", 80)
    assert "\x1b" not in out and "\x07" not in out and "\x9b" not in out
    assert "\\x1b" in out
