"""LLM adapters: replay lookup order, record then replay, cancel, unknown kind, no shell in the CLI adapter."""

from __future__ import annotations

import json

import pytest

from redtogreen import llm as llm_mod
from redtogreen.llm import CliLLM, RecordingLLM, ReplayLLM, make_llm, prompt_key
from redtogreen.pricing import Pricing
from redtogreen.types import Cancelled, CancelToken, LLMResult, Prompt

P = Prompt("diagnose", "system text", "user text")


def write(path, by_key=None, by_template=None):
    path.write_text(json.dumps({"by_key": by_key or {}, "by_template": by_template or {}}))
    return path


def test_replay_prefers_exact_key(tmp_path):
    path = write(tmp_path / "r.json", by_key={prompt_key(P): {"text": "exact", "tokens_in": 3}},
                 by_template={"diagnose": {"text": "generic"}})
    res = ReplayLLM(path).complete(P, CancelToken())
    assert res.text == "exact" and res.tokens_in == 3 and res.cost_usd == 0.0


def test_replay_falls_back_to_template(tmp_path):
    path = write(tmp_path / "r.json", by_template={"diagnose": {"text": "generic"}})
    assert ReplayLLM(path).complete(Prompt("diagnose", "other", "x"), CancelToken()).text == "generic"


def test_replay_missing_answer(tmp_path):
    path = write(tmp_path / "r.json")
    with pytest.raises(LookupError):
        ReplayLLM(path).complete(P, CancelToken())


def test_replay_cancelled_token(tmp_path):
    path = write(tmp_path / "r.json", by_template={"diagnose": {"text": "x"}})
    tok = CancelToken()
    tok.cancel("stopfile")
    with pytest.raises(Cancelled):
        ReplayLLM(path).complete(P, tok)
    with pytest.raises(Cancelled):
        ReplayLLM(path, delay_s=5).complete(P, tok)


class FakeLLM:
    """Stands in for a live adapter."""

    model = "fake"

    def complete(self, prompt: Prompt, cancel: CancelToken) -> LLMResult:
        return LLMResult(text=f"answer to {prompt.template}", tokens_in=7, tokens_out=5, cost_usd=0.01)


def test_record_then_replay(tmp_path):
    path = tmp_path / "rec" / "replay.json"
    live = RecordingLLM(FakeLLM(), path).complete(P, CancelToken())
    data = json.loads(path.read_text())
    assert data["by_key"][prompt_key(P)]["model"] == "fake"
    again = ReplayLLM(path).complete(P, CancelToken())
    assert (again.text, again.tokens_in, again.tokens_out) == (live.text, 7, 5)


def test_make_llm_kinds(tmp_path):
    assert isinstance(make_llm("replay", "m", Pricing({}), tmp_path / "r.json"), ReplayLLM)
    with pytest.raises(ValueError):
        make_llm("bogus", "m", Pricing({}), tmp_path / "r.json")


def test_cli_argv_disables_tools():
    argv = CliLLM("m", Pricing({}), binary="model-cli").argv(P)
    i = argv.index("--tools")
    assert argv[i + 1] == ""
    assert "user text" not in argv  # the untrusted user text goes on stdin only


def test_cli_never_uses_shell(monkeypatch):
    seen: dict = {}

    def fake_popen(args, **kw):
        seen["args"], seen["kw"] = args, kw
        raise OSError("not started")

    monkeypatch.setattr(llm_mod.subprocess, "Popen", fake_popen)
    with pytest.raises(OSError):
        CliLLM("m", Pricing({}), binary="model-cli").complete(P, CancelToken())
    assert isinstance(seen["args"], list) and seen["args"][0] == "model-cli"
    assert seen["kw"].get("shell") is not True
    assert seen["kw"].get("start_new_session") is True


def test_cli_child_env_drops_keys_and_forge_tokens():
    env = llm_mod.child_env({"PATH": "/bin", "ANTHROPIC_API_KEY": "a", "GITHUB_TOKEN": "g", "GH_TOKEN": "h"})
    assert env == {"PATH": "/bin"}
