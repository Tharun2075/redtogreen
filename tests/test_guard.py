import pytest

from redtogreen.guard import Budget, Tool, check_branch, check_label, check_path, check_tool, scrub_mentions
from redtogreen.types import CapExceeded, GuardError

ALLOW = ["tests/**", "src/**", "pytest.ini", "conftest.py"]


def test_tool_enum_only():
    assert check_tool(Tool.OPEN_PR) is Tool.OPEN_PR
    for bad in ("open_pr", "shell", None, "merge"):
        with pytest.raises(GuardError):
            check_tool(bad)


@pytest.mark.parametrize("p", ["../x", "/etc/passwd", "~/x", ".git/config", "tests/../../x",
                               ".github/workflows/ci.yml", "setup.py", "", "tests//x", "C:/x"])
def test_path_refused(p):
    with pytest.raises(GuardError):
        check_path(p, ALLOW)


def test_path_allowed():
    assert check_path("tests/test_calc.py", ALLOW) == "tests/test_calc.py"


@pytest.mark.parametrize("b", ["main", "master", "dev", "redtogreen/", "redtogreen/../main", "feature/x", "redtogreen/A"])
def test_branch_refused(b):
    with pytest.raises(GuardError):
        check_branch(b, "dev")


def test_branch_ok():
    assert check_branch("redtogreen/quarantine-test-timing", "main")


def test_label_set():
    check_label("needs-human")
    with pytest.raises(GuardError):
        check_label("agent:stop")


@pytest.mark.parametrize("text", ["@alice", "hi @alice", "`x`@alice", "a@org/team", "**@bob**", "x@y"])
def test_mentions_scrubbed(text):
    out = scrub_mentions(text)
    assert "@" not in out.replace("@\u200b", "")


def test_budget_caps():
    b = Budget(max_steps=2, max_tokens=100, max_wall_s=60, max_cost_usd=0.5)
    b.charge(steps=2)
    with pytest.raises(CapExceeded) as e:
        b.charge(steps=1)
    assert e.value.cap == "max_steps"
    b2 = Budget(10, 100, 60, 0.5)
    with pytest.raises(CapExceeded) as e2:
        b2.charge(cost=0.6)
    assert e2.value.cap == "max_cost_usd"
