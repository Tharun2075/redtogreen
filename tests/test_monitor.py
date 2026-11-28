"""Tests for the live monitor (T13 latency, T22 cost, markup safety)."""

import io
import json
import threading
import time
from pathlib import Path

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


def _styles(recs: list[dict]) -> dict[str, str]:
    """Map each rendered text segment to its style name, for colour checks."""
    from rich.console import Console
    from redtogreen.monitor import build
    console = Console(width=140, color_system="truecolor", force_terminal=True)
    out: dict[str, str] = {}
    for seg in console.render(build(recs, now=0)):
        if seg.text.strip():
            out[seg.text.strip()] = str(seg.style or "")
    return out


def _style_of(styles: dict[str, str], needle: str) -> str:
    hits = [st for txt, st in styles.items() if needle in txt]
    assert hits, f"{needle!r} not rendered"
    return hits[0]


_COLOUR_RECS = [
    {"run_id": "r1", "step": "budget", "kind": "decided", "detail": "caps armed",
     "args": {"limits": {"steps": 10, "tokens": 100, "wall": 1000, "cost": 1.0}},
     "tokens_in": 95},
    {"step": "classify", "kind": "decided", "detail": "REGRESSION: head failed 12/12, base failed 0 of 12"},
    {"step": "classify", "kind": "decided", "detail": "FLAKY: head passed 3/3 on rerun"},
    {"step": "explain", "kind": "decided", "untrusted": True, "detail": "model says ENVIRONMENT"},
    {"step": "revert", "kind": "decided", "detail": "plan: undo abc (1 file(s), 2 lines)"},
    {"step": "act", "kind": "decided", "detail": "actions: revert, open_pr, add_label"},
    {"seq": 1, "tool": "open_pr", "kind": "called", "args": {}},
    {"seq": 2, "tool": "merge", "kind": "guard_block", "detail": "not allowed"},
    {"seq": 3, "tool": "add_label", "kind": "called", "args": {}},
    {"seq": 4, "tool": "comment", "kind": "called", "args": {}},
    {"seq": 5, "tool": "comment", "kind": "called", "args": {}},
    {"seq": 6, "tool": "comment", "kind": "called", "args": {}},
    {"seq": 7, "tool": "comment", "kind": "called", "args": {}},
]


def test_colours_land_on_the_right_rows():
    done = _COLOUR_RECS + [{"step": "end", "kind": "stopped", "detail": "RESULT done run=r1 pr=PR-1"}]
    st = _styles(done)
    assert "green" in _style_of(st, "allowed")
    assert "red" in _style_of(st, "BLOCKED not allowed")
    assert "red" in _style_of(st, "REGRESSION")
    assert "red" in _style_of(st, "failed 12/12")
    assert "yellow" in _style_of(st, "FLAKY")
    assert "green" in _style_of(st, "passed 3/3")
    assert "green" in _style_of(st, "plan: undo abc")
    assert "green" in _style_of(st, "open_pr, add_label")
    untrusted = _style_of(st, "[untrusted] model says ENVIRONMENT")
    assert "dim" in untrusted and "italic" in untrusted and "red" not in untrusted
    assert "green" in _style_of(st, "wall")     # 0 of 1000 s: under 60%
    assert "yellow" in _style_of(st, "steps")   # 6 of 10 calls: 60%, under 90%
    assert "red" in _style_of(st, "tokens")     # 95 of 100 tokens: above 90%
    assert "green" in _style_of(st, "RESULT done")
    assert "green" in _style_of(st, "STOPPED")

    killed = _COLOUR_RECS + [{"step": "kill", "kind": "killed", "detail": "reason=operator"},
                             {"step": "end", "kind": "stopped", "detail": "RESULT killed run=r1"}]
    st = _styles(killed)
    assert "red" in _style_of(st, "RESULT killed")
    assert "bold red" in _style_of(st, "KILLED reason=operator")


def test_monitor_renders_without_colour(monkeypatch):
    from rich.console import Console
    from redtogreen.monitor import build
    monkeypatch.setenv("NO_COLOR", "1")
    import re
    buf = io.StringIO()
    console = Console(file=buf, width=140, force_terminal=True, color_system="truecolor")
    console.print(build(_COLOUR_RECS + [{"kind": "stopped", "detail": "RESULT done run=r1"}], now=0))
    out = buf.getvalue()
    assert "RESULT done" in out and "REGRESSION" in out
    assert not re.search(r"\x1b\[[0-9;]*?(?<![0-9])3[0-8][;m]", out)  # no foreground colour codes


KILL_FIXTURE = Path(__file__).parent / "fixtures" / "kill-cancelled-llm.jsonl"


def _kill_recs() -> list[dict]:
    return [json.loads(line) for line in KILL_FIXTURE.read_text().splitlines() if line.strip()]


def test_kill_shows_cancelled_call_and_red_result():
    """A real kill trace: the in-flight model call reads cancelled in red, never allowed."""
    recs = _kill_recs()
    text = monitor.render(KILL_FIXTURE, once=True, console=_console())
    assert "cancelled 2.1s" in text
    assert "allowed" not in text
    assert "model call cancelled after 2.1s, not finished (0 tokens recorded) reason=stopfile" in text
    assert text.rstrip().splitlines()[-1].startswith("RESULT killed run=20261128T063059Z-9ba4d5")
    st = _styles(recs)
    assert "bold red" in _style_of(st, "cancelled 2.1s")
    assert "bold red" in _style_of(st, "model call cancelled")
    assert "bold red" in _style_of(st, "RESULT killed")


def test_kill_before_cancel_record_shows_not_finished():
    """Live, between the killed record and the cancelled record: no green allowed on the open call."""
    recs = [r for r in _kill_recs() if r["seq"] <= 5]
    st = _styles(recs)
    assert "bold red" in _style_of(st, "not finished")
    assert "bold red" in _style_of(st, "RESULT killed run=20261128T063059Z-9ba4d5 reason=stopfile")
    assert not any("allowed" in t for t in st)


def test_follow_keeps_reading_after_killed_until_result(tmp_path):
    """The live monitor must not stop at the killed record: the cancelled call and RESULT come after it."""
    lines = KILL_FIXTURE.read_text().splitlines()
    path = tmp_path / "20261128T063059Z-9ba4d5.jsonl"
    path.write_text("\n".join(lines[:5]) + "\n")  # up to and including the killed record
    con = Console(file=io.StringIO(), width=140, force_terminal=False)
    out: dict = {}
    th = threading.Thread(target=lambda: out.setdefault("text", monitor.render(path, follow=True, console=con)))
    th.start()
    time.sleep(0.8)
    with open(path, "a") as fh:
        fh.write("\n".join(lines[5:]) + "\n")
    th.join(timeout=4)
    assert not th.is_alive()
    assert "cancelled 2.1s" in out["text"]
    assert "RESULT killed" in out["text"]


def test_latest_trace_skips_watch_traces(tmp_path):
    from redtogreen.cli import _latest_trace
    run = tmp_path / "20261128T063059Z-9ba4d5.jsonl"
    run.write_text("{}\n")
    time.sleep(0.02)
    (tmp_path / "watch-20261128T063100Z-abcdef.jsonl").write_text("{}\n")
    (tmp_path / "notes.jsonl").write_text("{}\n")
    assert _latest_trace(tmp_path) == run
    assert _latest_trace(tmp_path / "empty") is None
