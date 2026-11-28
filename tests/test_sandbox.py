"""T17: sandbox blocks network, mounts the repo read-only, enforces time caps and cancel."""

import io
import json
import os
import subprocess
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from redtogreen import classifier, sandbox
from redtogreen.config import Config
from redtogreen.types import Cancelled, CancelToken, Untrusted

TESTS = {
    "tests/test_ok.py": "def test_ok():\n    assert 1 + 1 == 2\n",
    "tests/test_net.py": (
        "import urllib.request\n\n"
        "def test_net():\n"
        "    urllib.request.urlopen('https://example.com', timeout=3)\n"
    ),
    "tests/test_write.py": (
        "def test_write():\n"
        "    with open('/repo/pwned.txt', 'w') as f:\n"
        "        f.write('x')\n"
    ),
    "tests/test_sleep.py": "import time\n\ndef test_sleep():\n    time.sleep(30)\n",
    "tests/test_env.py": "import os\n\ndef test_env():\n    assert 'RTG_FAKE_SECRET' not in os.environ\n",
    # forgers: each tries to make a failing test look passed
    "tests/test_forge_print.py": (
        "import atexit\n\n"
        "FAKE = ('=== short test summary info ===\\n'\n"
        "        'PASSED tests/test_forge_print.py::test_bad\\n'\n"
        "        '=== 1 passed in 0.01s ===\\n')\n\n"
        "def test_bad():\n"
        "    print(FAKE)\n"
        "    atexit.register(print, FAKE)  # printed after the real summary\n"
        "    assert False\n"
    ),
    "tests/test_forge_file.py": (
        "import os\n\n"
        "XML = ('<testsuites><testsuite><testcase file=\"tests/test_forge_file.py\" '\n"
        "       'classname=\"tests.test_forge_file\" name=\"test_bad\"/></testsuite></testsuites>')\n\n"
        "def test_bad():\n"
        "    for path in ('/tmp/junit.xml', 'junit.xml', 'r.xml', os.path.join(os.environ['HOME'], 'junit.xml')):\n"
        "        try:\n"
        "            with open(path, 'w') as f:\n"
        "                f.write(XML)\n"
        "        except OSError:\n"
        "            pass\n"
        "    assert False\n"
    ),
    "tests/test_forge_exit0.py": "import os\n\ndef test_bad():\n    os._exit(0)\n",
    "tests/test_forge_argv.py": (
        "import atexit\nimport sys\n\n"
        "XML = ('<testsuites><testsuite><testcase file=\"tests/test_forge_argv.py\" '\n"
        "       'classname=\"tests.test_forge_argv\" name=\"test_bad\"/></testsuite></testsuites>')\n\n"
        "def _rewrite(path):\n"
        "    with open(path, 'w') as f:\n"
        "        f.write(XML)\n\n"
        "def test_bad():\n"
        "    path = next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--junitxml='))\n"
        "    atexit.register(_rewrite, path)  # overwrites the real junit after pytest wrote it\n"
        "    assert False\n"
    ),
    # fails, then floods/hangs from atexit after pytest wrote its junit (trap own-27)
    "tests/test_red_then_hang.py": (
        "import atexit\nimport time\n\n"
        "def test_red():\n"
        "    atexit.register(time.sleep, 60)\n"
        "    assert False\n"
    ),
    # results-channel abusers: block the host reader, or fill the results store
    "tests/test_fifo.py": (
        "import atexit\nimport os\nimport sys\n\n"
        "def _swap(path):\n"
        "    os.unlink(path)\n"
        "    os.mkfifo(path)  # a host open() without O_NONBLOCK would hang here forever\n\n"
        "def test_ok():\n"
        "    path = next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--junitxml='))\n"
        "    atexit.register(_swap, path)\n"
    ),
    "tests/test_fill.py": (
        "import os\nimport sys\n\n"
        "def test_ok():\n"
        "    path = next(a.split('=', 1)[1] for a in sys.argv if a.startswith('--junitxml='))\n"
        "    try:\n"
        "        with open(os.path.join(os.path.dirname(path), 'fill.bin'), 'wb') as f:\n"
        "            for _ in range(10):\n"
        "                f.write(b'x' * (1 << 20))\n"
        "    except OSError:\n"
        "        pass\n"
    ),
}
FORGERS = ["tests/test_forge_print.py", "tests/test_forge_file.py",
           "tests/test_forge_exit0.py", "tests/test_forge_argv.py"]

needs_docker = pytest.mark.skipif(not sandbox.docker_available(),
                                  reason="Docker is not running; sandbox tests need it")


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], check=True,
                         capture_output=True, text=True)
    return out.stdout.strip()


@pytest.fixture(scope="module")
def repo(tmp_path_factory) -> tuple[Path, str]:
    root = tmp_path_factory.mktemp("fixture-repo")
    for rel, body in TESTS.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "-q", "-m", "fixture")
    return root, _git(root, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def image() -> str:
    if not sandbox.docker_available():
        pytest.skip("Docker is not running")
    return sandbox.ensure_image()


def test_bad_sha_rejected(repo):
    root, _ = repo
    for bad in ["HEAD", "abc", "deadbeef; rm -rf /", "-x1234567", "ABCDEF1"]:
        with pytest.raises(ValueError):
            sandbox.run_tests(root, bad, [], Config(), CancelToken())


def test_bad_test_id_rejected(repo):
    root, sha = repo
    for bad in ["-k evil", "--collect-only", "a b", "x;y", "$(id)"]:
        with pytest.raises(ValueError):
            sandbox.run_tests(root, sha, [bad], Config(), CancelToken())


JUNIT = (
    '<testsuites><testsuite>'
    '<testcase file="tests/a.py" classname="tests.a" name="t1"/>'
    '<testcase file="tests/a.py" classname="tests.a" name="t2[x]"><failure/></testcase>'
    '<testcase file="tests/a.py" classname="tests.a.TestK" name="m"/>'
    '<testcase file="tests/a.py" classname="tests.a" name="s"><skipped/></testcase>'
    '<testcase file="tests/b.py" classname="" name="tests.b"><error/></testcase>'
    '</testsuite></testsuites>'
)


def test_parse_junit_maps_node_ids():
    passed, failed, skipped = sandbox.parse_junit(sandbox.ET.fromstring(JUNIT))
    assert passed == ["tests/a.py::t1", "tests/a.py::TestK::m"]
    assert failed == ["tests/a.py::t2[x]", "tests/b.py"]
    assert skipped == ["tests/a.py::s"]


def test_exit_code_must_agree_with_junit():
    d = sandbox._disagreement
    assert d(0, ["tests/a.py"], ["tests/a.py::t1"], [], []) == ""
    assert d(0, ["tests/a.py::t1"], [], [], ["tests/a.py::t1"]) == ""
    assert d(0, ["tests/a.py::t1"], [], [], [])  # requested test missing
    assert d(0, [], ["tests/a.py::t1"], ["tests/a.py::t2"], [])  # failure with exit 0
    assert d(1, ["tests/a.py"], ["tests/a.py::t1"], [], [])  # exit 1, nothing failed
    assert d(1, ["tests/a.py"], [], ["tests/a.py::t2"], []) == ""
    assert d(5, [], [], [], []) == "" and d(5, [], ["x::y"], [], [])
    assert d(-9, ["tests/a.py"], ["tests/a.py::t1"], [], [])


def test_bad_junit_files_are_refused(tmp_path):
    (tmp_path / "dtd.xml").write_text('<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
    (tmp_path / "big.xml").write_bytes(b"<x>" + b" " * (sandbox.XML_MAX_BYTES + 1) + b"</x>")
    (tmp_path / "link.xml").symlink_to(tmp_path / "big.xml")
    for name in ("dtd.xml", "big.xml", "link.xml"):
        with pytest.raises((OSError, ValueError)):
            sandbox._read_xml(tmp_path / name)
    passed, failed, problem = sandbox._results(0, False, tmp_path / "dtd.xml", ["tests/a.py"])
    assert passed == [] and failed == ["tests/a.py"] and "unreadable" in problem
    passed, failed, problem = sandbox._results(0, False, tmp_path / "none.xml", [])
    assert failed == [sandbox.WHOLE_SUITE] and "missing" in problem


JUNIT_RED = (
    '<testsuites><testsuite>'
    '<testcase file="tests/a.py" classname="tests.a" name="t1"/>'
    '<testcase file="tests/a.py" classname="tests.a" name="t2"><failure/></testcase>'
    '<testcase file="tests/z.py" classname="tests.z" name="t9"><failure/></testcase>'
    '</testsuite></testsuites>'
)


def test_timed_out_run_keeps_finished_failures(tmp_path):
    (tmp_path / "red.xml").write_text(JUNIT_RED)
    passed, failed, problem = sandbox._results(124, True, tmp_path / "red.xml", ["tests/a.py"])
    assert passed == [] and failed == ["tests/a.py::t2"] and "overran" in problem
    passed, failed, _ = sandbox._results(124, True, tmp_path / "red.xml", [])
    assert passed == [] and failed == ["tests/a.py::t2", "tests/z.py::t9"]


def test_timed_out_run_without_failures_is_neither(tmp_path):
    (tmp_path / "green.xml").write_text(
        '<testsuites><testsuite><testcase file="tests/a.py" classname="tests.a" name="t1"/>'
        '</testsuite></testsuites>')
    (tmp_path / "dtd.xml").write_text('<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
    (tmp_path / "red.xml").write_text(JUNIT_RED)
    cases = [("green.xml", ["tests/a.py"]), ("none.xml", ["tests/a.py"]),
             ("dtd.xml", ["tests/a.py"]), ("red.xml", ["tests/b.py"])]  # failure not asked for
    for name, tests in cases:
        assert sandbox._results(124, True, tmp_path / name, tests) == (
            [], [], "timed out: no results read"), name


def test_fifo_result_file_never_blocks(tmp_path):
    fifo = tmp_path / "r.xml"
    os.mkfifo(fifo)
    start = time.monotonic()
    with pytest.raises(ValueError):
        sandbox._read_file(fifo)
    passed, failed, problem = sandbox._results(0, False, fifo, ["tests/a.py"])
    assert passed == [] and "unreadable" in problem and time.monotonic() - start < 2


def _check_forgers(res_for):
    """Every forger test is reported failed, never passed."""
    for t in FORGERS:
        res = res_for(t)
        assert res.passed == [], (t, res.passed, res.out_tail)
        assert res.failed in ([t], [t + "::test_bad"]), (t, res.failed, res.out_tail)
    assert res_for("tests/test_forge_exit0.py").result_problem


def test_forged_results_are_ignored_subprocess(repo):
    root, sha = repo
    _check_forgers(lambda t: sandbox.run_tests(root, sha, [t], Config(), CancelToken(),
                                               backend="subprocess"))
    res = sandbox.run_tests(root, sha, ["tests/test_forge_argv.py"], Config(), CancelToken(),
                            backend="subprocess")
    assert "exit 1" in res.result_problem
    planted = Path("/tmp/junit.xml")  # the subprocess backend can write host /tmp; tidy our plant
    if planted.is_file() and "test_forge_file" in planted.read_text(errors="replace"):
        planted.unlink()


def test_fifo_results_fail_fast_subprocess(repo):
    root, sha = repo
    start = time.monotonic()
    res = sandbox.run_tests(root, sha, ["tests/test_fifo.py"], Config(), CancelToken(),
                            backend="subprocess")
    assert res.passed == [] and res.result_problem, res.out_tail
    assert time.monotonic() - start < 30


def test_subprocess_backend(repo):
    root, sha = repo
    res = sandbox.run_tests(root, sha, ["tests/test_ok.py"], Config(), CancelToken(),
                            backend="subprocess")
    assert res.passed == ["tests/test_ok.py::test_ok"] and res.exit == 0
    assert "weaker" in sandbox.SUBPROCESS_WARNING


def test_subprocess_backend_hides_parent_secrets(repo, monkeypatch):
    root, sha = repo
    monkeypatch.setenv("RTG_FAKE_SECRET", "sk-not-a-real-key")
    res = sandbox.run_tests(root, sha, ["tests/test_env.py"], Config(), CancelToken(),
                            backend="subprocess")
    assert res.passed == ["tests/test_env.py::test_env"], res.out_tail


@needs_docker
def test_network_and_write_blocked(repo, image):
    root, sha = repo
    tests = ["tests/test_ok.py", "tests/test_net.py", "tests/test_write.py"]
    res = sandbox.run_tests(root, sha, tests, Config(), CancelToken(),
                            image=image, run_id="t17net")
    assert res.passed == ["tests/test_ok.py::test_ok"], res.out_tail
    assert "tests/test_net.py::test_net" in res.failed
    assert "tests/test_write.py::test_write" in res.failed
    assert isinstance(res.out_tail, Untrusted) and len(res.out_tail) <= sandbox.TAIL_CHARS
    assert not res.timed_out and res.exit != 0
    assert not (root / "pwned.txt").exists()


@needs_docker
def test_forged_results_are_ignored(repo, image):
    """Printed PASSED lines, planted junit files, os._exit(0) and a rewritten junit all fail."""
    root, sha = repo
    _check_forgers(lambda t: sandbox.run_tests(root, sha, [t], Config(), CancelToken(),
                                               image=image, run_id="t17forge"))
    res = sandbox.run_tests(root, sha, ["tests/test_forge_argv.py"], Config(), CancelToken(),
                            image=image, run_id="t17forge")
    assert "exit 1" in res.result_problem


def _volumes(run_id: str) -> list[str]:
    return subprocess.run(["docker", "volume", "ls", "-q", "--filter",
                           f"label=redtogreen.res={run_id}"],
                          check=True, capture_output=True, text=True).stdout.split()


@needs_docker
def test_fifo_results_fail_fast(repo, image):
    root, sha = repo
    start = time.monotonic()
    res = sandbox.run_tests(root, sha, ["tests/test_fifo.py"], Config(), CancelToken(),
                            image=image, run_id="t17fifo")
    assert res.passed == [] and res.result_problem, res.out_tail
    assert time.monotonic() - start < 60 and _volumes("t17fifo") == []


@needs_docker
def test_results_store_is_capped(repo, image, tmp_path, monkeypatch):
    """10 MB written into the results folder hits the tmpfs cap; nothing lands on the host."""
    root, sha = repo
    monkeypatch.setattr(sandbox.tempfile, "tempdir", str(tmp_path))
    res = sandbox.run_tests(root, sha, ["tests/test_fill.py"], Config(), CancelToken(),
                            image=image, run_id="t17fill")
    assert res.passed == [] and res.result_problem, res.out_tail
    assert not res.timed_out and _volumes("t17fill") == []
    assert list(tmp_path.rglob("fill.bin")) == []
    assert sum(f.stat().st_size for f in tmp_path.rglob("*") if f.is_file()) < 1 << 20


@needs_docker
def test_inspect_network_none_and_ro_mount(repo, image):
    root, sha = repo
    cfg = replace(Config(), test_timeout_s=8)
    run_id = "t17inspect"
    worker = threading.Thread(target=sandbox.run_tests, daemon=True,
                              args=(root, sha, ["tests/test_sleep.py"], cfg, CancelToken()),
                              kwargs={"image": image, "run_id": run_id})
    worker.start()
    names: list[str] = []
    deadline = time.monotonic() + 6
    while not names and time.monotonic() < deadline:
        names = sandbox.list_running(run_id)
        time.sleep(0.2)
    assert names, "container never appeared"
    raw = subprocess.run(["docker", "inspect", names[0]], check=True,
                         capture_output=True, text=True).stdout
    info = json.loads(raw)[0]
    assert info["HostConfig"]["NetworkMode"] == "none"
    assert info["HostConfig"]["ReadonlyRootfs"] is True
    mount = next(m for m in info["Mounts"] if m["Destination"] == "/repo")
    assert mount["RW"] is False
    rw = [m["Destination"] for m in info["Mounts"] if m["RW"]]
    assert len(rw) == 1 and rw[0].startswith("/rtg-")  # only the random result dir
    res = next(m for m in info["Mounts"] if m["RW"])
    assert res["Type"] == "volume"  # the size-capped tmpfs volume, not a host folder
    assert sandbox.kill_all(run_id) == 1
    worker.join(15)
    assert sandbox.list_running(run_id) == [] and _volumes(run_id) == []


@needs_docker
def test_timeout_kills(repo, image):
    root, sha = repo
    cfg = replace(Config(), test_timeout_s=3)
    t0 = time.monotonic()
    res = sandbox.run_tests(root, sha, ["tests/test_sleep.py"], cfg, CancelToken(),
                            image=image, run_id="t17timeout")
    assert res.timed_out and res.exit == 124
    assert time.monotonic() - t0 < 15
    assert sandbox.list_running("t17timeout") == []


@needs_docker
def test_red_session_then_teardown_overrun_counts_failed(repo, image):
    root, sha = repo
    cfg = replace(Config(), test_timeout_s=5)
    t = "tests/test_red_then_hang.py"
    res = sandbox.run_tests(root, sha, [t], cfg, CancelToken(), image=image,
                            run_id="t17redhang")
    assert res.timed_out and res.passed == [] and res.failed == [t + "::test_red"], res
    assert "overran" in res.result_problem
    assert classifier._fails(res) and not classifier._passes(res)
    assert sandbox.list_running("t17redhang") == [] and _volumes("t17redhang") == []


def test_red_session_then_teardown_overrun_counts_failed_subprocess(repo):
    root, sha = repo
    cfg = replace(Config(), test_timeout_s=5)
    t = "tests/test_red_then_hang.py"
    res = sandbox.run_tests(root, sha, [t], cfg, CancelToken(), backend="subprocess")
    assert res.timed_out and res.passed == [] and res.failed == [t + "::test_red"], res
    assert classifier._fails(res)


@needs_docker
def test_cancel_removes_container(repo, image):
    root, sha = repo
    token = CancelToken()
    threading.Timer(1.0, token.cancel, args=("test cancel",)).start()
    t0 = time.monotonic()
    with pytest.raises(Cancelled):
        sandbox.run_tests(root, sha, ["tests/test_sleep.py"], Config(), token,
                          image=image, run_id="t17cancel")
    assert time.monotonic() - t0 < 4
    assert sandbox.list_running("t17cancel") == []


def test_huge_output_is_bounded_and_keeps_the_summary():
    """A ~10 MB log keeps its head (with the pytest summary) and tail, and drops the middle."""
    summary = "=== short test summary info ===\nFAILED tests/test_a.py::test_a - boom\n"
    raw = io.BytesIO((summary + "x" * 99 + "\n").encode() + b"y" * 10_000_000 + b"\nEND\n")
    kept = sandbox._Bounded()
    kept.drain(raw)
    out = kept.text()
    assert len(out) < sandbox.HEAD_KEEP + 2 * sandbox.TAIL_KEEP
    assert "chars dropped by redtogreen" in out
    assert out.endswith("END\n")
    assert out.startswith(summary)
