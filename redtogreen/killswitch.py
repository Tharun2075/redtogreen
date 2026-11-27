"""Kill switch: STOP file, agent:stop label, budget cap and SIGTERM all stop the run within 5 s."""

from __future__ import annotations

import signal
import threading
import time
from pathlib import Path
from typing import Any

from . import sandbox
from .types import CancelToken, CapExceeded, Cancelled, Killed, LLMResult, Prompt

POLL_S = 0.2
STOP_LABEL = "agent:stop"
TEARDOWN_S = 4.5


class KillSwitch:
    """Watches the four stop paths and tears the run down once, from any thread."""

    def __init__(self, cfg: Any, trace: Any, run_id: str) -> None:
        self.cfg = cfg
        self.trace = trace
        self.run_id = run_id
        self.token = CancelToken()
        self.dispatcher: Any = None
        self.budget: Any = None
        self.reason = ""
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._stopped = False
        self._halt = threading.Event()
        self._pending = ""
        self._thread: threading.Thread | None = None
        self._old_handler: Any = None
        self._last_beat = 0.0

    @property
    def heartbeat_path(self) -> Path:
        """Heartbeat file <trace_dir>/<run_id>.heartbeat."""
        return Path(self.cfg.trace_dir) / f"{self.run_id}.heartbeat"

    def attach(self, dispatcher: Any, budget: Any) -> None:
        """Give the switch the dispatcher (open PRs, forge) and the budget to watch."""
        self.dispatcher = dispatcher
        self.budget = budget

    def arm(self) -> None:
        """Install the SIGTERM handler (main thread only) and start the watcher thread."""
        if threading.current_thread() is threading.main_thread():
            self._old_handler = signal.signal(signal.SIGTERM, self._on_sigterm)
        if self._thread is None:
            self._thread = threading.Thread(target=self._watch, name="killswitch", daemon=True)
            self._thread.start()

    def disarm(self) -> None:
        """Stop the watcher and restore the previous SIGTERM handler."""
        self._halt.set()
        if self._thread is not None:
            self._thread.join(2)
        if self._old_handler is not None and threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, self._old_handler)
            self._old_handler = None

    def check(self) -> None:
        """Raise Killed if the run has been stopped."""
        if self.token.cancelled or self._stopped:
            raise Killed(self.reason or self.token.reason)

    def _on_sigterm(self, signum: int, frame: Any) -> None:
        """Signal handler: cancel at once, leave teardown to the watcher thread."""
        self._pending = "sigterm"
        self.token.cancel("sigterm")

    def _watch(self) -> None:
        """Poll every 0.2 s until stopped or disarmed."""
        while not self._halt.is_set() and not self._stopped:
            reason = self._poll()
            if reason:
                self.stop(reason)
                break
            self._beat()
            self._halt.wait(POLL_S)

    def _poll(self) -> str:
        """Return a stop reason, or "" when every path is quiet."""
        if self._pending:
            return self._pending
        if Path(self.cfg.stop_file).exists():
            return "stopfile"
        if self.dispatcher is not None:
            for pr in list(self.dispatcher.open_prs):
                try:
                    if STOP_LABEL in self.dispatcher.forge.labels(pr):
                        return "label"
                except Exception:  # a forge read error must not kill the watcher
                    continue
        if self.budget is not None:
            try:
                self.budget.check()
            except CapExceeded as err:
                return f"cap:{err.cap}"
        return ""

    def _beat(self) -> None:
        """Write the unix time to the heartbeat file every cfg.heartbeat_s."""
        now = time.time()
        if now - self._last_beat < self.cfg.heartbeat_s:
            return
        self._last_beat = now
        try:
            self.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
            self.heartbeat_path.write_text(f"{now:.3f}\n")
        except OSError:
            pass

    def stop(self, reason: str) -> None:
        """Cancel, trace, remove containers, close own PRs. Idempotent; never raises."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            self.reason = reason
        deadline = time.monotonic() + TEARDOWN_S
        errors: list[str] = []
        self.token.cancel(reason)
        try:
            self.trace.emit(step="kill", kind="killed", detail=f"reason={reason}")
        except Exception as err:
            errors.append(f"trace: {err}")
        removed: dict[str, Any] = {}

        def _containers() -> None:
            try:
                removed["n"] = sandbox.kill_all(self.run_id)
            except RuntimeError:
                removed["n"] = 0  # no docker CLI: nothing to remove
            except Exception as err:
                removed["err"] = str(err)

        worker = threading.Thread(target=_containers, daemon=True)
        worker.start()
        closed: list[str] = []
        if self.dispatcher is not None:
            try:
                closed = self.dispatcher.close_own_prs(reason)
            except Exception as err:
                errors.append(f"close_own_prs: {err}")
        worker.join(max(0.0, deadline - time.monotonic()))
        if worker.is_alive():
            errors.append("containers: removal still running")
        elif "err" in removed:
            errors.append(f"containers: {removed['err']}")
        detail = f"reason={reason} containers={removed.get('n', '?')} closed={','.join(closed) or '-'}"
        if errors:
            detail += " errors=" + "; ".join(errors)
        try:
            self.trace.emit(step="kill", kind="stopped", detail=detail[:500])
        except Exception:
            pass
        self._halt.set()
        self.done.set()


def call_llm(llm: Any, prompt: Prompt, trace: Any, ks: KillSwitch) -> LLMResult:
    """Call the model under the kill switch; trace called, then received or cancelled."""
    ks.check()
    args = {"template": prompt.template, "model": getattr(llm, "model", "")}
    trace.emit(step="llm", kind="called", tool="llm", args=args)
    try:
        res = llm.complete(prompt, ks.token)
    except Cancelled as err:
        trace.emit(step="llm", kind="cancelled", tool="llm", detail=f"reason={err}")
        raise
    except Exception as err:
        trace.emit(step="llm", kind="cancelled", tool="llm",
                   detail=f"failed: {type(err).__name__}")
        raise
    trace.emit(step="llm", kind="received", tool="llm", untrusted=True,
               tokens_in=res.tokens_in, tokens_out=res.tokens_out, cost_usd=res.cost_usd,
               detail=f"chars={len(res.text)}")
    if ks.budget is not None:
        try:
            ks.budget.charge(tokens=res.tokens_in + res.tokens_out, cost=res.cost_usd)
        except CapExceeded as err:
            ks.stop(f"cap:{err.cap}")
            raise Killed(ks.reason) from err
    return res
