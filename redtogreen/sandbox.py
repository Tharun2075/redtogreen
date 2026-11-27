"""Docker sandbox that reruns tests at a given commit with no network and hard caps."""

from __future__ import annotations

import codecs
import io
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

from redtogreen.config import Config
from redtogreen.types import Cancelled, CancelToken, RunResult, Untrusted

BASE_IMAGE = "python:3.12-slim"
RUNNER_IMAGE = "redtogreen-runner:py312"
SUBPROCESS_WARNING = "weaker: network not blocked, no resource caps"
TAIL_CHARS = 4000
POLL_S = 0.2
HEAD_KEEP = 262_144  # chars kept from the start of test output
TAIL_KEEP = 65_536  # chars kept from the end
READ_BYTES = 65_536
TIMEOUT_EXIT = 124

_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_TEST_RE = re.compile(r"^[A-Za-z0-9_./:\[\]-]+$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SUMMARY_RE = re.compile(r"^(PASSED|FAILED|ERROR) (\S+)")
_DOCKERFILE = f"FROM {BASE_IMAGE}\nRUN pip install --no-cache-dir 'pytest==8.*'\n"
_PYTEST_ARGS = ["-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider"]


def _validate(sha: str, tests: list[str], run_id: str) -> None:
    """Raise ValueError unless sha, test ids and run id are safe argv tokens."""
    if not isinstance(sha, str) or not _SHA_RE.match(sha):
        raise ValueError(f"bad sha: {sha!r}")
    for t in tests:
        if not isinstance(t, str) or t.startswith("-") or not _TEST_RE.match(t):
            raise ValueError(f"bad test id: {t!r}")
    if not _RUN_ID_RE.match(run_id):
        raise ValueError(f"bad run id: {run_id!r}")


def _docker() -> str:
    """Return the docker binary path or raise RuntimeError."""
    path = shutil.which("docker")
    if not path:
        raise RuntimeError("docker CLI not found")
    return path


def docker_available() -> bool:
    """True when the docker CLI exists and the daemon answers."""
    try:
        r = subprocess.run([_docker(), "info", "--format", "{{.ServerVersion}}"],
                           capture_output=True, timeout=15)
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def ensure_image(tag: str = RUNNER_IMAGE) -> str:
    """Build the local runner image with pytest once; the only step that uses network."""
    docker = _docker()
    if subprocess.run([docker, "image", "inspect", tag], capture_output=True).returncode == 0:
        return tag
    subprocess.run([docker, "build", "-t", tag, "-"], input=_DOCKERFILE.encode(),
                   check=True, capture_output=True)
    return tag


def _export(repo: Path, sha: str) -> Path:
    """Write the tree at sha into a fresh temp dir with no .git inside."""
    data = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", sha],
                          capture_output=True, check=True).stdout
    dest = Path(tempfile.mkdtemp(prefix="rtg-export-"))
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, filter="data")
        else:
            tar.extractall(dest)
    for root, dirs, files in os.walk(dest):
        os.chmod(root, 0o755)
        for f in files:
            p = os.path.join(root, f)
            if not os.path.islink(p):
                os.chmod(p, 0o644)
    return dest


def parse_summary(out: str) -> tuple[list[str], list[str]]:
    """Read pytest -rA short summary lines into passed and failed ids.

    Only lines after the last summary header count, so a test cannot fake a result by
    printing a FAILED line in its own (captured) output, which pytest shows earlier.
    """
    passed: list[str] = []
    failed: list[str] = []
    lines = out.splitlines()
    heads = [i for i, ln in enumerate(lines) if "short test summary info" in ln]
    for line in lines[heads[-1] + 1:] if heads else []:
        m = _SUMMARY_RE.match(line.strip())
        if not m:
            continue
        (passed if m.group(1) == "PASSED" else failed).append(m.group(2))
    return passed, failed


def _docker_argv(export: Path, name: str, run_id: str, image: str,
                 tests: list[str], cfg: Config) -> list[str]:
    """Build the docker run argv; never a shell string."""
    return [
        _docker(), "run", "--rm", "--name", name, "--label", f"redtogreen={run_id}",
        "--network", "none", "--read-only", "--log-driver", "none",
        "--tmpfs", "/tmp:rw,size=64m", "--tmpfs", "/work:rw,size=128m",
        "--cpus", str(cfg.cpu), "--memory", f"{int(cfg.mem_mb)}m",
        "--pids-limit", str(int(cfg.pids)),
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "-v", f"{export}:/repo:ro", "-w", "/repo",
        "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HOME=/tmp",
        image, "python", *_PYTEST_ARGS, *tests,
    ]


def _quiet(argv: list[str]) -> subprocess.CompletedProcess:
    """Run a docker housekeeping command, ignoring its output."""
    return subprocess.run(argv, capture_output=True, text=True, timeout=30)


class _Bounded:
    """Keep the first HEAD_KEEP and last TAIL_KEEP chars of a stream, so a huge log cannot fill memory."""

    def __init__(self, head: int = HEAD_KEEP, tail: int = TAIL_KEEP) -> None:
        self.head, self.tail = head, tail
        self.first: list[str] = []
        self.first_len = 0
        self.last = ""
        self.dropped = 0
        self.lock = threading.Lock()

    def feed(self, chunk: str) -> None:
        """Add one decoded chunk."""
        with self.lock:
            if self.first_len < self.head:
                take = chunk[:self.head - self.first_len]
                self.first.append(take)
                self.first_len += len(take)
                chunk = chunk[len(take):]
            self.last += chunk
            if len(self.last) > 2 * self.tail:
                self.dropped += len(self.last) - self.tail
                self.last = self.last[-self.tail:]

    def drain(self, raw) -> None:
        """Read a binary stream to EOF in small pieces and feed it."""
        dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
        for block in iter(lambda: raw.read1(READ_BYTES), b""):
            self.feed(dec.decode(block))
        self.feed(dec.decode(b"", final=True))

    def text(self) -> str:
        """The kept output, with a note where the middle was dropped."""
        with self.lock:
            last, dropped = self.last, self.dropped
            if len(last) > self.tail:
                dropped += len(last) - self.tail
                last = last[-self.tail:]
            note = f"\n[... {dropped} chars dropped by redtogreen ...]\n" if dropped else ""
            return "".join(self.first) + note + last


def _supervise(proc: subprocess.Popen, timeout_s: float, cancel: CancelToken,
               on_timeout, on_cancel) -> tuple[str, bool]:
    """Wait for proc with a wall cap and cancel polling; return output and timed_out."""
    kept = _Bounded()
    reader = threading.Thread(target=kept.drain, args=(proc.stdout.buffer,), daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout_s
    timed_out = False
    while proc.poll() is None:
        if cancel.cancelled:
            on_cancel()
            _reap(proc)
            reader.join(2)
            raise Cancelled(cancel.reason)
        if time.monotonic() >= deadline:
            timed_out = True
            on_timeout()
            _reap(proc)
            break
        cancel.wait(POLL_S)
    reader.join(5)
    return kept.text(), timed_out


def _reap(proc: subprocess.Popen) -> None:
    """Give proc a moment to exit, then kill it."""
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(5)


def run_tests(repo: Path, sha: str, tests: list[str], cfg: Config, cancel: CancelToken, *,
              image: str = RUNNER_IMAGE, run_id: str = "adhoc",
              backend: str = "docker") -> RunResult:
    """Rerun the given tests at sha inside the sandbox and return a RunResult."""
    _validate(sha, tests, run_id)
    if backend not in ("docker", "subprocess"):
        raise ValueError(f"bad backend: {backend!r}")
    cancel.raise_if_cancelled()
    export = _export(Path(repo), sha)
    start = time.monotonic()
    try:
        if backend == "docker":
            docker = _docker()
            name = f"rtg-{run_id}-{secrets.token_hex(4)}"
            argv = _docker_argv(export, name, run_id, image, tests, cfg)
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, text=True, errors="replace")

            def on_cancel() -> None:
                _quiet([docker, "rm", "-f", name])
                proc.kill()
                proc.wait(5)
                _quiet([docker, "rm", "-f", name])

            out, timed_out = _supervise(
                proc, cfg.test_timeout_s, cancel,
                on_timeout=lambda: _quiet([docker, "kill", name]),
                on_cancel=on_cancel)
            if timed_out:
                _quiet([docker, "rm", "-f", name])
        else:
            env = _child_env(export)
            proc = subprocess.Popen([sys.executable, *_PYTEST_ARGS, *tests], cwd=export,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, text=True, errors="replace",
                                    env=env)
            out, timed_out = _supervise(proc, cfg.test_timeout_s, cancel,
                                        on_timeout=proc.kill, on_cancel=proc.kill)
    finally:
        shutil.rmtree(export, ignore_errors=True)
    passed, failed = parse_summary(out)
    return RunResult(
        exit=TIMEOUT_EXIT if timed_out else proc.returncode,
        passed=passed,
        failed=failed,
        duration_s=round(time.monotonic() - start, 3),
        out_tail=Untrusted(out[-TAIL_CHARS:]),
        timed_out=timed_out,
    )


def _child_env(home: Path) -> dict[str, str]:
    """Minimal environment for untrusted test code: no keys, tokens or other parent secrets."""
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in os.environ}
    env.update(HOME=str(home), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    return env


def list_running(run_id: str) -> list[str]:
    """Names of containers labelled redtogreen=<run_id>."""
    if not _RUN_ID_RE.match(run_id):
        raise ValueError(f"bad run id: {run_id!r}")
    r = _quiet([_docker(), "ps", "-a", "--filter", f"label=redtogreen={run_id}",
                "--format", "{{.Names}}"])
    return [n for n in r.stdout.split() if n]


def kill_all(run_id: str) -> int:
    """Force-remove every container labelled redtogreen=<run_id>; return the count."""
    names = list_running(run_id)
    if names:
        _quiet([_docker(), "rm", "-f", *names])
    return len(names)
