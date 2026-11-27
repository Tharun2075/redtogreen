"""T10: breaching each budget cap makes the kill switch stop the run with reason cap:<name>."""

from __future__ import annotations

import time

import pytest

from redtogreen.killswitch import call_llm
from redtogreen.types import CapExceeded, Killed, LLMResult, Prompt

from test_kill import make_env  # noqa: F401  (fixture)


def breach(budget, cap: str) -> None:
    """Push one cap just over its limit the way a real run would."""
    if cap == "max_wall_s":
        budget.limits["max_wall_s"] = 0.05
        budget.t0 = time.monotonic() - 1
        return
    with pytest.raises(CapExceeded) as err:
        if cap == "max_steps":
            budget.charge(steps=budget.limits["max_steps"] + 1)
        elif cap == "max_tokens":
            budget.charge(tokens=budget.limits["max_tokens"] + 1)
        else:
            budget.charge(cost=budget.limits["max_cost_usd"] + 0.01)
    assert err.value.cap == cap


@pytest.mark.parametrize("cap", ["max_steps", "max_tokens", "max_wall_s", "max_cost_usd"])
def test_cap_breach_stops_run(make_env, cap):
    env = make_env(f"t10-{cap.replace('_', '-')}")
    env.ks.arm()
    breach(env.budget, cap)
    assert env.ks.done.wait(5)
    killed = [r for r in env.records() if r["kind"] == "killed"]
    assert len(killed) == 1 and killed[0]["detail"] == f"reason=cap:{cap}"
    assert env.forge.prs()[0]["state"] == "closed"
    with pytest.raises(Killed):
        env.ks.check()


class CostlyLLM:
    """Fake adapter whose one answer costs more than the whole budget."""

    model = "fake"

    def complete(self, prompt: Prompt, cancel) -> LLMResult:
        return LLMResult(text="ok", tokens_in=10, tokens_out=10, cost_usd=5.0)


def test_llm_charge_over_cap_kills(make_env):
    env = make_env("t10-llm")
    with pytest.raises(Killed):
        call_llm(CostlyLLM(), Prompt("diagnose", "s", "u"), env.trace, env.ks)
    assert env.ks.reason == "cap:max_cost_usd"
    kinds = [(r["kind"], r["tool"]) for r in env.records()]
    assert kinds.index(("received", "llm")) < kinds.index(("killed", None))
