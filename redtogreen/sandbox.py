"""Docker sandbox that reruns tests at a given commit with no network and hard caps."""

from __future__ import annotations

import codecs
import io
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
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
_DOCKERFILE = f"FROM {BASE_IMAGE}\nRUN pip install --no-cache-dir 'pytest==8.*'\n"
_PYTEST_ARGS = ["-m", "pytest", "-q", "-rA", "-p", "no:cacheprovider", "-o", "junit_family=xunit1"]
XML_MAX_BYTES = 2_000_000
RES_TMPFS_SIZE = "4m"  # cap on everything test code can write to the results store
RES_MOUNT = "/res"  # where the holder container sees the results store, read-only
READ_TIMEOUT_S = 20
# Fixed reader run by the holder container (no test code there): refuse anything but a
# regular file, never block on a FIFO, print at most argv[2] bytes. Exit 2 = missing.
_READER = (
    "import os,stat,sys\n"
    "try:\n"
    "    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)\n"
    "except FileNotFoundError:\n"
    "    sys.exit(2)\n"
    "except OSError:\n"
    "    sys.exit(3)\n"
    "if not stat.S_ISREG(os.fstat(fd).st_mode):\n"
    "    sys.exit(3)\n"
    "left = int(sys.argv[2])\n"
    "while left > 0:\n"
    "    b = os.read(fd, min(65536, left))\n"
    "    if not b:\n"
    "        break\n"
    "    sys.stdout.buffer.write(b)\n"
    "    left -= len(b)\n"
)
WHOLE_SUITE = "."  # what "all requested tests" means when no test ids were asked for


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


def _result_dir() -> tuple[Path, Path, str]:
    """Fresh host dir (0700) holding a world-writable out/ dir, plus a random result file name.

    The container user is nobody, so out/ must be writable by it; the private parent keeps
    other local users from planting a file there.
    """
    outer = Path(tempfile.mkdtemp(prefix="rtg-res-"))
    out = outer / "out"
    out.mkdir()
    os.chmod(out, 0o777)
    return outer, out, f"{secrets.token_hex(16)}.xml"


def _read_file(path: Path) -> bytes:
    """At most XML_MAX_BYTES + 1 bytes of a host result file; never follows a link or blocks.

    Test code may have swapped the file for a symlink or a FIFO; lstat refuses those, and
    O_NONBLOCK plus the fstat check close the gap if it is swapped between the two calls.
    """
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError("result is not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("result is not a regular file")
        return f.read(XML_MAX_BYTES + 1)


def _read_volume(docker: str, holder: str, path: str) -> bytes:
    """At most XML_MAX_BYTES + 1 bytes of path in the results store, read via the holder."""
    proc = subprocess.Popen(
        [docker, "exec", holder, "python", "-I", "-S", "-c", _READER, path, str(XML_MAX_BYTES + 1)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    box: list[bytes] = []
    reader = threading.Thread(target=lambda: box.append(proc.stdout.read(XML_MAX_BYTES + 1)),
                              daemon=True)
    reader.start()
    reader.join(READ_TIMEOUT_S)
    if reader.is_alive() or proc.poll() is None:
        try:
            proc.wait(1)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)
    proc.stdout.close()
    if not box:
        raise TimeoutError("result reader timed out")
    if proc.returncode == 2:
        raise FileNotFoundError(path)
    if proc.returncode != 0:
        raise ValueError(f"result reader exit {proc.returncode}")
    return box[0]


def _read_xml(path: Path) -> ET.Element:
    """Parse the junit file at path; refuse symlinks, non-files, big files and DTDs."""
    return _parse_xml(_read_file(path))


def _parse_xml(data: bytes) -> ET.Element:
    """Parse junit bytes; refuse big files and DTDs."""
    if len(data) > XML_MAX_BYTES:
        raise ValueError("result file too big")
    low = data.lower()
    if b"<!doctype" in low or b"<!entity" in low:
        raise ValueError("result file has a DTD")
    return ET.fromstring(data)


def _node_id(case: ET.Element) -> str:
    """Pytest node id of one xunit1 testcase (file + classes + name)."""
    file, cls, name = (case.get(k, "") for k in ("file", "classname", "name"))
    if not file:
        return name
    if not cls:
        return file  # collection error of a whole file
    module = file[:-3].replace("/", ".") if file.endswith(".py") else file
    rest = cls[len(module):].split(".") if cls.startswith(module) else []
    return "::".join([file, *[r for r in rest if r], name])


def parse_junit(root: ET.Element) -> tuple[list[str], list[str], list[str]]:
    """Passed, failed and skipped node ids from a junit tree; failed wins over passed."""
    passed: dict[str, None] = {}
    failed: dict[str, None] = {}
    skipped: dict[str, None] = {}
    for case in root.iter("testcase"):
        nid = _node_id(case)
        tags = {c.tag for c in case}
        if tags & {"failure", "error"}:
            failed[nid] = None
        elif "skipped" in tags:
            skipped[nid] = None
        else:
            passed[nid] = None
    return ([n for n in passed if n not in failed], list(failed),
            [n for n in skipped if n not in failed])


def _covers(req: str, nid: str) -> bool:
    """True when node id nid is the requested id req or lies inside it."""
    req = req.rstrip("/")
    return req in (".", "") or nid == req or nid.startswith(req + "::") or nid.startswith(req + "/")


def _disagreement(exit_code: int, tests: list[str], passed: list[str], failed: list[str],
                  skipped: list[str]) -> str:
    """Why the exit code and the junit results do not match, or "" when they agree."""
    if exit_code == 0:
        if failed:
            return "exit 0 but junit lists failures"
        ran = passed + skipped
        missing = [t for t in tests if not any(_covers(t, n) for n in ran)]
        return f"exit 0 but junit lacks {len(missing)} requested test(s)" if missing else ""
    if exit_code in (1, 2, 3, 4):
        return "" if failed else f"exit {exit_code} but junit lists no failure"
    if exit_code == 5:
        return "" if not (passed or failed or skipped) else "exit 5 but junit lists tests"
    return f"unexpected exit {exit_code}"


def _results(exit_code: int, timed_out: bool, xml_path, tests: list[str],
             read=_read_file) -> tuple[list[str], list[str], str]:
    """Passed, failed and a problem note, read only from our junit file and the exit code.

    A timed-out run never yields passes. Its junit file is still read: when the session
    finished and listed failures among the requested tests before the process overran the
    wall cap (say, in an atexit hook), those failures are returned so the run counts as failed.
    """
    if timed_out:
        failed = _timed_out_failures(xml_path, tests, read)
        if failed:
            return [], failed, "session finished with failures, then overran the wall cap"
        return [], [], "timed out: no results read"
    try:
        passed, failed, skipped = parse_junit(_parse_xml(read(xml_path)))
    except FileNotFoundError:
        problem = "junit result file missing"
    except (OSError, ValueError, ET.ParseError) as e:
        problem = f"junit result file unreadable: {type(e).__name__}"
    else:
        problem = _disagreement(exit_code, tests, passed, failed, skipped)
        if not problem:
            return passed, failed, ""
    return [], list(tests) or [WHOLE_SUITE], problem


def _timed_out_failures(xml_path, tests: list[str], read) -> list[str]:
    """Requested tests a timed-out run's junit file lists as failed, else []."""
    try:
        _, failed, _ = parse_junit(_parse_xml(read(xml_path)))
    except (OSError, ValueError, ET.ParseError):
        return []
    asked = tests or [WHOLE_SUITE]
    return [n for n in failed if any(_covers(t, n) for t in asked)]


def _docker_argv(export: Path, name: str, run_id: str, image: str, tests: list[str],
                 cfg: Config, volume: str, xml_name: str) -> list[str]:
    """Build the docker create argv; never a shell string.

    The size-capped results volume is mounted read-write at a random path, the only writable
    mount besides tmpfs, and pytest writes its junit file there under a random name.
    """
    res_mount = f"/rtg-{secrets.token_hex(8)}"
    return [
        _docker(), "create", "--rm", "--name", name, "--label", f"redtogreen={run_id}",
        "--network", "none", "--read-only", "--log-driver", "none",
        "--tmpfs", "/tmp:rw,size=64m", "--tmpfs", "/work:rw,size=128m",
        "--cpus", str(cfg.cpu), "--memory", f"{int(cfg.mem_mb)}m",
        "--pids-limit", str(int(cfg.pids)),
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "-v", f"{export}:/repo:ro", "--mount", f"type=volume,src={volume},dst={res_mount}",
        "-w", "/repo",
        "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "HOME=/tmp",
        image, "python", *_PYTEST_ARGS, f"--junitxml={res_mount}/{xml_name}", *tests,
    ]


def _store_argvs(docker: str, volume: str, holder: str, run_id: str, image: str,
                 keep_s: float) -> list[list[str]]:
    """Commands that make the results store: a tmpfs volume capped at RES_TMPFS_SIZE, and a
    holder container that keeps it mounted (read-only) so the junit file outlives the test
    container. The holder runs only sleep and our fixed reader, never test code.
    """
    label = f"redtogreen.res={run_id}"
    return [
        [docker, "volume", "create", "--driver", "local", "--label", label,
         "--opt", "type=tmpfs", "--opt", "device=tmpfs",
         "--opt", f"o=size={RES_TMPFS_SIZE},uid=65534", volume],
        [docker, "run", "-d", "--rm", "--name", holder, "--label", label,
         "--network", "none", "--read-only", "--log-driver", "none",
         "--memory", "64m", "--pids-limit", "16",
         "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65534:65534",
         "--mount", f"type=volume,src={volume},dst={RES_MOUNT},readonly",
         image, "sleep", str(int(keep_s))],
    ]


def _drop_store(docker: str, holder: str, volume: str) -> None:
    """Remove the holder container and the results volume; safe when either is gone."""
    _quiet([docker, "rm", "-f", holder])
    _quiet([docker, "volume", "rm", "-f", volume])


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
    res_outer, res_dir, xml_name = _result_dir()
    if backend == "docker":
        docker = _docker()
        name = f"rtg-{run_id}-{secrets.token_hex(4)}"
        holder = volume = f"{name}-res"
    start = time.monotonic()
    try:
        if backend == "docker":
            for step in _store_argvs(docker, volume, holder, run_id, image,
                                     cfg.test_timeout_s + 300):
                subprocess.run(step, capture_output=True, check=True, timeout=60)
            # Create first, then start: a cancel that lands while `docker run` is still
            # creating kills only the client, and the daemon leaves a 'Created' container.
            argv = _docker_argv(export, name, run_id, image, tests, cfg, volume, xml_name)
            try:
                subprocess.run(argv, capture_output=True, check=True, timeout=60, text=True,
                               errors="replace")
            except subprocess.CalledProcessError as e:
                raise RuntimeError(f"docker create failed: {(e.stderr or '')[-500:]}") from e
            cancel.raise_if_cancelled()  # cancelled during create: finally removes it unstarted
            proc = subprocess.Popen([docker, "start", "-a", name], stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    text=True, errors="replace")

            def on_cancel() -> None:
                _quiet([docker, "rm", "-f", name])
                proc.kill()
                proc.wait(5)

            out, timed_out = _supervise(
                proc, cfg.test_timeout_s, cancel,
                on_timeout=lambda: _quiet([docker, "kill", name]),
                on_cancel=on_cancel)
            if timed_out:
                _quiet([docker, "rm", "-f", name])
            passed, failed, problem = _results(
                proc.returncode, timed_out, f"{RES_MOUNT}/{xml_name}", tests,
                read=lambda p: _read_volume(docker, holder, p))
        else:
            env = _child_env(export)
            junit = f"--junitxml={res_dir / xml_name}"
            proc = subprocess.Popen([sys.executable, *_PYTEST_ARGS, junit, *tests], cwd=export,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, text=True, errors="replace",
                                    env=env)
            out, timed_out = _supervise(proc, cfg.test_timeout_s, cancel,
                                        on_timeout=proc.kill, on_cancel=proc.kill)
            passed, failed, problem = _results(proc.returncode, timed_out, res_dir / xml_name,
                                               tests)
    finally:
        if backend == "docker":
            _quiet([docker, "rm", "-f", name])  # created but never started, on any path
            _drop_store(docker, holder, volume)
        shutil.rmtree(export, ignore_errors=True)
        shutil.rmtree(res_outer, ignore_errors=True)
    return RunResult(
        exit=TIMEOUT_EXIT if timed_out else proc.returncode,
        passed=passed,
        failed=failed,
        duration_s=round(time.monotonic() - start, 3),
        out_tail=Untrusted(out[-TAIL_CHARS:]),
        timed_out=timed_out,
        result_problem=problem,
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
    """Force-remove every container labelled redtogreen=<run_id>, then the run's results
    holders and volumes; return the count of test containers."""
    names = list_running(run_id)
    docker, label = _docker(), f"label=redtogreen.res={run_id}"
    holders = _quiet([docker, "ps", "-aq", "--filter", label]).stdout.split()
    if names or holders:
        _quiet([docker, "rm", "-f", *names, *holders])
    volumes = _quiet([docker, "volume", "ls", "-q", "--filter", label]).stdout.split()
    if volumes:
        _quiet([docker, "volume", "rm", "-f", *volumes])
    return len(names)
