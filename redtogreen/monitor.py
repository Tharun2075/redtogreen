"""Live terminal monitor: tails a trace JSONL and renders run state with rich."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

POLL_S = 0.25
END_KINDS = ("killed", "stopped")


class Tail:
    """Incremental JSONL reader: tolerates a missing file and a partial last line."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.offset = 0
        self._buf = b""

    def read(self) -> list[dict]:
        """Return new complete records since the last call."""
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.offset)
                chunk = fh.read()
        except FileNotFoundError:
            return []
        self.offset += len(chunk)
        self._buf += chunk
        *lines, self._buf = self._buf.split(b"\n")
        out: list[dict] = []
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
        return out


def _parse_ts(ts: object) -> float | None:
    try:
        dt = datetime.strptime(str(ts), "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc).timestamp()


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _clip(text: object, n: int) -> str:
    """One line, control characters shown as \\xNN so trace bytes cannot drive the terminal."""
    s = " ".join(str(text).split())
    s = _CONTROL.sub(lambda m: f"\\x{ord(m.group()):02x}", s)
    return s if len(s) <= n else s[: n - 1] + "…"


def _args_summary(args: object) -> str:
    if not isinstance(args, dict):
        return _clip(args, 60)
    return _clip(", ".join(f"{k}={v}" for k, v in args.items()), 60)


# Colours carry meaning only: red = failing/blocked/killed/regression, green = passing/
# allowed/PR opened/done, yellow = flaky/escalated/warning, dim = untrusted model text.
RED, GREEN, YELLOW = "bold red", "green", "yellow"
_COUNT_STYLES = ((r"failed \d+/\d+", RED), (r"passed \d+/\d+|\d+/\d+ green", GREEN))
_VERDICT_STYLES = {"REGRESSION": RED, "ENVIRONMENT": RED, "FLAKY": YELLOW}
_STATUS_STYLES = {"done": GREEN, "killed": RED, "escalated": YELLOW}


def _text(s: str, untrusted: bool) -> Text:
    """Build plain Text (never markup); untrusted text is dim italic and tagged."""
    if untrusted:
        return Text("[untrusted] " + s, style="dim italic")
    return Text(s)


def _decision(s: str, untrusted: bool) -> Text:
    """One Decisions line, styled by what it says; untrusted text is never coloured."""
    t = _text(s, untrusted)
    if untrusted:
        return t
    verdict = s.split(":", 1)[0]
    if verdict in _VERDICT_STYLES:
        t.stylize(_VERDICT_STYLES[verdict], 0, len(verdict))
    elif s.startswith(("plan:", "proof on ")) or "open_pr" in s:
        t.stylize(GREEN)
    elif s.startswith(("refused:", "needs-human")):
        t.stylize(YELLOW)
    for pattern, style in _COUNT_STYLES:
        t.highlight_regex(pattern, style)
    return t


def result_line(recs: list[dict]) -> Text | None:
    """The final RESULT line, coloured by its status, or None while the run is going."""
    for r in reversed(recs):
        detail = str(r.get("detail", ""))
        if r.get("kind") == "stopped" and detail.startswith("RESULT "):
            status = detail.split()[1] if len(detail.split()) > 1 else ""
            return Text(_clip(detail, 200), style=_STATUS_STYLES.get(status, ""))
    return None


def _num(v: object) -> float:
    return float(v) if isinstance(v, (int, float)) else 0.0


def cost_line(recs: list[dict]) -> str:
    """Return the cost line for a list of records."""
    total = sum(_num(r.get("cost_usd")) for r in recs)
    tokened = [r for r in recs if _num(r.get("tokens_in")) + _num(r.get("tokens_out")) > 0]
    replay = any(
        (isinstance(r.get("args"), dict) and r["args"].get("llm") == "replay")
        or "llm=replay" in str(r.get("detail", ""))
        for r in recs
    )
    if replay and all(_num(r.get("cost_usd")) == 0 for r in tokened):
        return "cost so far: $0.00 (replay)"
    return f"cost so far: ${total:.2f}"


def kill_state(recs: list[dict]) -> str:
    """Return ARMED, STOPPING, KILLED <reason> or STOPPED."""
    state = "ARMED"
    for r in recs:
        kind = r.get("kind")
        if kind == "killed":
            state = "KILLED " + _clip(r.get("detail", ""), 60)
        elif kind == "stopped":
            state = "STOPPED" if not state.startswith("KILLED") else state
        elif kind == "cancelled" and state == "ARMED":
            state = "STOPPING"
    return state.strip()


def _bar(used: float, limit: float | None, label: str) -> Text:
    """A budget bar: green under 60% of the cap, yellow under 90%, red above."""
    if not limit:
        return Text(f"{label:<7} {used:g}")
    frac = min(used / limit, 1.0)
    filled = int(frac * 20)
    style = GREEN if frac < 0.6 else YELLOW if frac < 0.9 else RED
    return Text(f"{label:<7} [{'#' * filled}{'.' * (20 - filled)}] {used:g}/{limit:g}", style=style)


def build(recs: list[dict], now: float | None = None) -> RenderableType:
    """Build the full layout for the records seen so far."""
    now = time.time() if now is None else now
    first = _parse_ts(recs[0].get("ts")) if recs else None
    last = _parse_ts(recs[-1].get("ts")) if recs else None
    ended = any(r.get("kind") in END_KINDS for r in recs)
    elapsed = 0.0
    if first is not None:
        elapsed = max(0.0, ((last if ended and last else now)) - first)
    run_id = _clip(recs[0].get("run_id", "?"), 40) if recs else "waiting for trace"
    step = _clip(recs[-1].get("step", "-"), 30) if recs else "-"
    state = kill_state(recs)
    result = result_line(recs)
    header = Text(f"run {run_id} | step {step} | elapsed {elapsed:.0f}s | ")
    if state.startswith("KILLED"):
        header.append(state, style=RED)
    elif result is not None and result.style:
        header.append(state, style=result.style)
    else:
        header.append(state)

    calls = Table(title="Last 10 tool calls", expand=True)
    for col in ("seq", "tool", "args", "guard"):
        calls.add_column(col)
    rows = [r for r in recs if r.get("kind") in ("called", "guard_block")][-10:]
    for r in rows:
        blocked = r.get("kind") == "guard_block"
        res = Text("BLOCKED " + _clip(r.get("detail", ""), 40), style=RED) if blocked \
            else Text("allowed", style=GREEN)
        calls.add_row(
            _clip(r.get("seq", ""), 8),
            Text(_clip(r.get("tool") or "", 30)),
            _text(_args_summary(r.get("args")), bool(r.get("untrusted"))),
            res,
        )

    dec = [r for r in recs if r.get("kind") == "decided"][-5:]
    decisions = Group(*[_decision(_clip(r.get("detail", ""), 100), bool(r.get("untrusted"))) for r in dec]) \
        if dec else Text("(none yet)", style="dim")

    limits: dict = {}
    for r in recs:
        if r.get("step") == "budget" and isinstance(r.get("args"), dict):
            lim = r["args"].get("limits")
            if isinstance(lim, dict):
                limits = lim
    steps = sum(1 for r in recs if r.get("kind") == "called")
    tokens = sum(_num(r.get("tokens_in")) + _num(r.get("tokens_out")) for r in recs)
    cost = sum(_num(r.get("cost_usd")) for r in recs)
    budget = Text("\n").join([
        _bar(steps, limits.get("steps"), "steps"),
        _bar(tokens, limits.get("tokens"), "tokens"),
        _bar(round(elapsed), limits.get("wall") or limits.get("wall_s"), "wall"),
        _bar(round(cost, 4), limits.get("cost") or limits.get("cost_usd"), "cost"),
    ])

    return Group(
        Panel(header, title="RedToGreen"),
        calls,
        Panel(decisions, title="Decisions"),
        Panel(budget, title="Budget"),
        Text(cost_line(recs)),
        *([result] if result is not None else []),
    )


def _to_text(console: Console, renderable: RenderableType) -> str:
    with console.capture() as cap:
        console.print(renderable)
    return cap.get()


def render(
    path: str | Path,
    follow: bool = True,
    once: bool = False,
    console: Console | None = None,
) -> str:
    """Render the trace at path; once gives one snapshot, follow tails until killed/stopped."""
    console = console or Console()
    tail = Tail(path)
    recs = tail.read()
    if once:
        text = _to_text(console, build(recs))
        console.file.write(text)
        return text
    with Live(build(recs), console=console, refresh_per_second=4, transient=False) as live:
        while True:
            if any(r.get("kind") in END_KINDS for r in recs) and follow:
                break
            if not follow and not recs:
                break
            time.sleep(POLL_S)
            new = tail.read()
            if new:
                recs.extend(new)
            live.update(build(recs))
            if not follow:
                break
        live.update(build(recs))
    return _to_text(console, build(recs))
