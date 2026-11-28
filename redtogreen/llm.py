"""Model adapters. The model only writes prose and patch text; it never chooses a tool or a command.

Three adapters share one interface, `complete(prompt, cancel) -> LLMResult`:
- ReplayLLM: recorded answers, no key, no cost (judges' default).
- AnthropicLLM: the Messages API with streaming, so a cancel stops the call between chunks.
- CliLLM: a local command-line model client in print mode, run in its own process group and killed on cancel.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .pricing import Pricing
from .types import CancelToken, Cancelled, LLMResult, Prompt


_VOLATILE = re.compile(r"\b\d+(?:\.\d+)?s\b|0x[0-9a-f]+|\b\d{4}-\d\d-\d\dT[\d:.]+Z?")
_CHILD_DROP = {"ANTHROPIC_API_KEY", "GITHUB_TOKEN", "GH_TOKEN"}


def prompt_key(prompt: Prompt) -> str:
    """Stable id of a prompt for replay lookup; timings and addresses are ignored."""
    user = _VOLATILE.sub("#", prompt.user)
    blob = json.dumps([prompt.template, prompt.system, user], separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


def child_env(environ) -> dict[str, str]:
    """The CLI child's env: no API key (the CLI's own login pays) and no forge tokens."""
    return {k: v for k, v in environ.items() if k not in _CHILD_DROP}


class NoRecordedAnswer(LookupError):
    """Replay mode has no recorded answer for this prompt; the run stops instead of guessing."""


class ReplayLLM:
    """Answers from a recorded JSON file; falls back to the template's recorded answer."""

    model = "replay"

    def __init__(self, path: Path, delay_s: float = 0.0):
        self.path = Path(path)
        self.delay_s = delay_s
        data = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.by_key: dict = data.get("by_key", {})
        self.by_template: dict = data.get("by_template", {})

    def complete(self, prompt: Prompt, cancel: CancelToken) -> LLMResult:
        if self.delay_s and cancel.wait(self.delay_s):
            raise Cancelled(cancel.reason)
        cancel.raise_if_cancelled()
        hit = self.by_key.get(prompt_key(prompt)) or self.by_template.get(prompt.template)
        if hit is None:
            raise NoRecordedAnswer(f"no recorded answer for template {prompt.template!r}")
        return LLMResult(text=hit["text"], tokens_in=int(hit.get("tokens_in", 0)),
                         tokens_out=int(hit.get("tokens_out", 0)), cost_usd=0.0)


class RecordingLLM:
    """Wraps a live adapter and saves each answer so the run can be replayed without a key."""

    def __init__(self, inner, path: Path):
        self.inner = inner
        self.model = inner.model
        self.path = Path(path)
        self._lock = threading.Lock()

    def complete(self, prompt: Prompt, cancel: CancelToken) -> LLMResult:
        res = self.inner.complete(prompt, cancel)
        with self._lock:
            data = json.loads(self.path.read_text()) if self.path.exists() else {"by_key": {}, "by_template": {}}
            row = {"text": res.text, "tokens_in": res.tokens_in, "tokens_out": res.tokens_out,
                   "model": self.model, "recorded_cost_usd": res.cost_usd}
            data["by_key"][prompt_key(prompt)] = row
            data["by_template"].setdefault(prompt.template, row)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
            os.replace(tmp, self.path)
        return res


class AnthropicLLM:
    """Messages API via the official SDK; streaming so cancel is checked per chunk.

    Current models think before they write, and thinking counts against max_tokens, so it is generous;
    the run budget still caps total spend.
    """

    def __init__(self, model: str, pricing: Pricing, max_tokens: int = 16000, timeout_s: float = 300.0):
        import anthropic  # optional dependency: pip install '.[api]'

        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise RuntimeError("ANTHROPIC_API_KEY is not set; use --llm replay")
        self.client = anthropic.Anthropic(timeout=timeout_s, max_retries=2)
        self.model = model
        self.pricing = pricing
        self.max_tokens = max_tokens

    def complete(self, prompt: Prompt, cancel: CancelToken) -> LLMResult:
        cancel.raise_if_cancelled()
        parts: list[str] = []
        with self.client.messages.stream(
            model=self.model, max_tokens=self.max_tokens, system=prompt.system,
            messages=[{"role": "user", "content": prompt.user}],
        ) as stream:
            for text in stream.text_stream:
                if cancel.cancelled:
                    stream.close()
                    raise Cancelled(cancel.reason)
                parts.append(text)
            final = stream.get_final_message()
        if final.stop_reason == "refusal":
            raise RuntimeError("model declined the request")
        if not "".join(parts).strip():
            raise RuntimeError(f"model returned no text (stop_reason {final.stop_reason})")
        tin, tout = final.usage.input_tokens, final.usage.output_tokens
        return LLMResult(text="".join(parts), tokens_in=tin, tokens_out=tout,
                         cost_usd=self.pricing.cost(self.model, tin, tout))


class CliLLM:
    """Local command-line model client in print mode, with all of its tools switched off."""

    def __init__(self, model: str, pricing: Pricing, binary: str = "claude", timeout_s: float = 120.0):
        self.model = model
        self.pricing = pricing
        self.binary = binary
        self.timeout_s = timeout_s

    def argv(self, prompt: Prompt) -> list[str]:
        return [self.binary, "-p", "--output-format", "json", "--tools", "", "--no-session-persistence",
                "--strict-mcp-config", "--model", self.model, "--system-prompt", prompt.system]

    def complete(self, prompt: Prompt, cancel: CancelToken) -> LLMResult:
        cancel.raise_if_cancelled()
        # An empty config dir and cwd: no user hooks, memory files or plugins reach the model.
        clean = tempfile.mkdtemp(prefix="redtogreen-cli-")
        env = child_env(os.environ)
        env["CLAUDE_CONFIG_DIR"] = clean
        try:
            return self._run(prompt, cancel, env, clean)
        finally:
            shutil.rmtree(clean, ignore_errors=True)

    def _run(self, prompt: Prompt, cancel: CancelToken, env: dict, cwd: str) -> LLMResult:
        proc = subprocess.Popen(self.argv(prompt), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env, cwd=cwd,
                                start_new_session=True)
        out: dict = {}

        def _io() -> None:
            out["stdout"], out["stderr"] = proc.communicate(prompt.user)

        t = threading.Thread(target=_io, daemon=True)
        t.start()
        deadline = time.monotonic() + self.timeout_s
        while t.is_alive():
            if cancel.wait(0.1) or time.monotonic() > deadline:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                t.join(2)
                if cancel.cancelled:
                    raise Cancelled(cancel.reason)
                raise TimeoutError(f"model call exceeded {self.timeout_s}s")
        data = json.loads(out.get("stdout") or "{}")
        if data.get("is_error") or proc.returncode:
            raise RuntimeError(f"model call failed: {str(data.get('result', ''))[:200]}")
        usage = data.get("usage", {})
        tin = int(usage.get("input_tokens", 0)) + int(usage.get("cache_read_input_tokens", 0)) \
            + int(usage.get("cache_creation_input_tokens", 0))
        tout = int(usage.get("output_tokens", 0))
        return LLMResult(text=str(data.get("result", "")), tokens_in=tin, tokens_out=tout,
                         cost_usd=self.pricing.cost(self.model, tin, tout))


def make_llm(kind: str, model: str, pricing: Pricing, replay_path: Path, record: bool = False,
             replay_delay_s: float = 0.0):
    """Build the adapter named by config (`replay`, `api` or `cli`)."""
    if kind == "replay":
        return ReplayLLM(replay_path, delay_s=replay_delay_s)
    if kind not in ("api", "cli"):
        raise ValueError(f"unknown llm kind {kind!r}")
    inner = AnthropicLLM(model, pricing) if kind == "api" else CliLLM(model, pricing)
    return RecordingLLM(inner, replay_path) if record else inner
