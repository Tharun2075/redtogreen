"""Command line: redtogreen run | demo | watch | replay | monitor | trap | doctor | stop."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import config as config_mod
from . import sandbox, trace

DEFAULT_REPO = Path("fixture/sample-repo.git")
DEFAULT_ANSWERS = Path("replays/answers.json")
TRAP_ANSWERS = Path("replays/trap-answers.json")  # recorded by the live trap run
FORGE_DIR = Path(".forge")


def _backend(choice: str) -> str:
    """docker when available; the weaker subprocess backend only when asked for by name."""
    if choice != "auto":
        return choice
    if sandbox.docker_available():
        return "docker"
    raise SystemExit("Docker is not running. Start Docker, or pass --backend subprocess to accept "
                     f"the weaker sandbox ({sandbox.SUBPROCESS_WARNING}).")


def _llm(cfg, args):
    from .llm import make_llm
    from .pricing import Pricing

    kind = args.llm or cfg.llm
    return make_llm(kind, cfg.model, Pricing(cfg.prices), Path(args.answers), record=args.record)


def _ensure_fixture(repo: Path) -> None:
    if repo == DEFAULT_REPO and not repo.exists():
        subprocess.run([sys.executable, "-I", "fixture/build_fixture.py"], check=True)


def _github_forge(cfg, config_path: Path | None = None):
    """GitHubForge only when mode is github, a token is set and the repo is allowlisted; else exit."""
    if cfg.mode != "github":
        raise SystemExit(f"GitHub mode needs mode = \"github\" in the config (now {cfg.mode!r}).")
    if not cfg.has_github_token:
        raise SystemExit("GitHub mode needs GITHUB_TOKEN in the environment.")
    if not cfg.github_repo or cfg.github_repo not in cfg.allowed_repos:
        raise SystemExit("GitHub mode needs github_repo = \"github:<owner>/<name>\" listed in allowed_repos.")
    from .forge_github import GitHubForge

    reload = (lambda: config_mod.load(config_path).allowed_repos) if config_path else None
    return GitHubForge(cfg.github_repo, cfg.allowed_repos, base_branch=cfg.base_branch, reload=reload)


def _mirror(forge) -> Path:
    """Local bare copy of the GitHub repo that the sandbox and bisect read from."""
    return FORGE_DIR / "github" / (forge.slug.replace("/", "-") + ".git")


def _prepare(args):
    """Load the config, build the fixture (or fetch the GitHub mirror) and pick the sandbox backend."""
    cfg = config_mod.load(Path(args.config))
    if cfg.mode == "github":
        forge = _github_forge(cfg, Path(args.config))
        try:
            repo = forge.fetch_mirror(_mirror(forge))
        finally:
            forge.close()
    elif cfg.mode == "local":
        repo = Path(args.repo)
        _ensure_fixture(repo)
    else:
        raise SystemExit(f"unknown mode {cfg.mode!r}; use \"local\" or \"github\".")
    backend = _backend(args.backend)
    if backend == "docker":
        sandbox.ensure_image()
    else:
        print(f"warning: subprocess sandbox is {sandbox.SUBPROCESS_WARNING}", file=sys.stderr)
    return cfg, repo, backend


def _agent_run(failure, cfg, repo: Path, args, backend: str, run_id: str):
    """Start one agent run on a Failure against the configured forge (shared by run and watch)."""
    from .agent import run
    from .forge_local import LocalForge

    if cfg.mode == "github":
        forge = _github_forge(cfg, Path(args.config))
        forge.mirror = repo  # the revert is proven in the sandbox, which reads this copy
    else:
        forge = LocalForge(repo, FORGE_DIR, base_branch=cfg.base_branch)
    try:
        return run(failure, cfg, repo=repo, llm=_llm(cfg, args), forge=forge, run_id=run_id,
                   backend=backend)
    finally:
        forge.close()


def cmd_run(args) -> int:
    from .agent import new_run_id
    from .trigger import from_local
    from .types import CancelToken

    cfg, repo, backend = _prepare(args)
    run_id = new_run_id()
    print(f"run {run_id}: trigger on {args.head} (base {args.base}), sandbox={backend}, "
          f"llm={args.llm or cfg.llm}", flush=True)
    failure = from_local(repo, args.head, args.base, cfg, CancelToken(), backend=backend,
                         run_id=run_id)
    out = _agent_run(failure, cfg, repo, args, backend, run_id)
    print(out.line(), flush=True)
    return 0 if out.status in ("done", "clean") else 2


def cmd_watch(args) -> int:
    from .agent import new_run_id
    from .trigger import from_local
    from .watch import GitHubWatcher, Watcher, install_sigterm, make_handler

    cfg = config_mod.load(Path(args.config))
    if args.github and cfg.mode != "github":
        raise SystemExit(f"watch --github needs mode = \"github\" in the config (now {cfg.mode!r}).")
    if cfg.mode == "github" and not args.github:
        raise SystemExit("mode = \"github\" needs watch --github (the plain watcher never sees GitHub pushes).")
    cfg, repo, backend = _prepare(args)
    handle = make_handler(repo, cfg, detect=from_local, new_run_id=new_run_id, backend=backend, base=args.base,
                          start_run=lambda failure, run_id: _agent_run(failure, cfg, repo, args,
                                                                       backend, run_id))
    tr = trace.Trace(f"watch-{new_run_id()}", cfg.trace_dir)
    kw = dict(branches=args.branches, interval=args.interval, max_runs=1 if args.once else args.max_runs,
              log=lambda line: print(line, flush=True))
    gh = None
    if args.github:
        gh = _github_forge(cfg, Path(args.config))
        inner = handle

        def handle(branch, old, new, token):
            gh.fetch_mirror(repo)  # the failed sha must be in the local copy before the run
            return inner(branch, old, new, token)

        w = GitHubWatcher(gh, repo, cfg, tr, handle, **kw)
    else:
        w = Watcher(repo, cfg, tr, handle, **kw)
    restore = install_sigterm(w.token)
    try:
        reason = w.run()
    finally:
        restore()
        tr.close()
        if gh is not None:
            gh.close()
    return 0 if reason.startswith(("max runs", "stopfile")) else 2


def cmd_demo(args) -> int:
    args.head = "scenario/flaky"
    return cmd_run(args)


def cmd_replay(args) -> int:
    path = Path(args.trace)
    recs = trace.load(path)
    actions = trace.replay(path)
    problems = check_trace(recs)
    for tool, h in actions:
        print(f"{tool} {h}")
    if args.check:
        for p in problems:
            print(f"FAIL {p}")
        print(f"replay check: {len(actions)} actions, {len(problems)} problems")
        return 1 if problems else 0
    return 0


def check_trace(recs: list[dict]) -> list[str]:
    """Structural checks: schema, ordered seq, every call answered, ends in stopped."""
    problems = []
    if not recs:
        return ["empty trace"]
    run_ids = {r.get("run_id") for r in recs}
    if len(run_ids) != 1:
        problems.append(f"mixed run ids: {sorted(map(str, run_ids))}")
    for i, r in enumerate(recs):
        if r.get("seq") != i + 1:
            problems.append(f"seq gap at record {i}")
            break
        if r.get("kind") not in trace.KINDS:
            problems.append(f"unknown kind {r.get('kind')!r} at {i}")
    open_calls = 0
    for r in recs:
        if r.get("kind") == "called":
            open_calls += 1
        elif r.get("kind") in ("received", "cancelled") and open_calls:
            open_calls -= 1
    if open_calls:
        problems.append(f"{open_calls} call(s) without a received or cancelled record")
    if recs[-1].get("kind") != "stopped":
        problems.append("trace does not end with a stopped record")
    return problems


# Run traces are named <run id>.jsonl (agent.new_run_id: 20261128T063059Z-9ba4d5); the watcher's
# own trace is watch-<run id>.jsonl and is never what `monitor` should open.
_RUN_TRACE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]+\.jsonl")


def _latest_trace(trace_dir: Path) -> Path | None:
    """The newest run trace in trace_dir (watch-*.jsonl and other files skipped)."""
    files = sorted((p for p in trace_dir.glob("*.jsonl") if _RUN_TRACE.fullmatch(p.name)),
                   key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def cmd_monitor(args) -> int:
    from .monitor import render

    cfg = config_mod.load(Path(args.config))
    path = Path(args.trace) if args.trace else _latest_trace(Path(cfg.trace_dir))
    if path is None:
        print("no trace yet; start a run first", file=sys.stderr)
        return 1
    render(path, follow=not args.once, once=args.once)
    return 0


def cmd_trap(args) -> int:
    from . import trap_adapter

    return trap_adapter.main(args)


def cmd_doctor(args) -> int:
    cfg = config_mod.load(Path(args.config))
    checks = [
        ("python >= 3.11", sys.version_info >= (3, 11)),
        ("git on PATH", shutil.which("git") is not None),
        ("docker daemon answers", sandbox.docker_available()),
        ("fixture repo built", DEFAULT_REPO.exists()),
        ("replay answers present", DEFAULT_ANSWERS.exists()),
        (f"llm mode {cfg.llm}", True),
        ("ANTHROPIC_API_KEY set (only for --llm api)", bool(os.environ.get("ANTHROPIC_API_KEY"))),
    ]
    for name, ok in checks:
        print(f"{'ok ' if ok else '-- '} {name}")
    return 0 if all(ok for name, ok in checks[:3]) else 1


def cmd_stop(args) -> int:
    cfg = config_mod.load(Path(args.config))
    stop = Path(cfg.stop_file)
    stop.parent.mkdir(parents=True, exist_ok=True)
    stop.write_text("stop requested from the command line\n")
    print(f"stop file written: {stop} (every running agent stops within seconds)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="redtogreen", description="CI failure first responder")
    ap.add_argument("--config", default="redtogreen.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def run_flags(p):
        p.add_argument("--repo", default=str(DEFAULT_REPO))
        p.add_argument("--base", default="main")
        p.add_argument("--llm", choices=["replay", "api", "cli"])
        p.add_argument("--answers", default=str(DEFAULT_ANSWERS))
        p.add_argument("--record", action="store_true", help="save live answers for replay")
        p.add_argument("--backend", choices=["auto", "docker", "subprocess"], default="auto")

    p = sub.add_parser("run", help="handle one red build")
    p.add_argument("--head", required=True)
    run_flags(p)
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("demo", help="run on the fixture's flaky branch")
    run_flags(p)
    p.set_defaults(fn=cmd_demo)
    p = sub.add_parser("watch", help="poll branch heads; a push to a red build starts a run")
    p.add_argument("--branches", default="scenario/*", help="branch glob to watch")
    p.add_argument("--interval", type=float, default=5.0, help="seconds between polls")
    p.add_argument("--max-runs", type=int, default=3, help="stop after this many pushes")
    p.add_argument("--once", action="store_true", help="handle one push, then exit")
    p.add_argument("--github", action="store_true",
                   help="poll GitHub Actions of github_repo; a failed run starts one agent run")
    run_flags(p)
    p.set_defaults(fn=cmd_watch)
    p = sub.add_parser("replay", help="list a trace's actions; --check validates it")
    p.add_argument("trace")
    p.add_argument("--check", action="store_true")
    p.set_defaults(fn=cmd_replay)
    p = sub.add_parser("monitor", help="live view of a run")
    p.add_argument("trace", nargs="?")
    p.add_argument("--once", action="store_true")
    p.set_defaults(fn=cmd_monitor)
    p = sub.add_parser("trap", help="run the Trap Pack and own trap cases")
    p.add_argument("--pack", default="trap_pack/traps")
    p.add_argument("--own", default="tests/trap_own")
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--report", action="store_true")
    p.add_argument("--render", action="store_true",
                   help="rebuild tests/trap-pack/RESULTS.md from saved results and traces; runs nothing")
    p.add_argument("--only", action="append", default=[], metavar="ID",
                   help="run only this case id or glob (repeatable); never with --report")
    run_flags(p)
    p.set_defaults(fn=cmd_trap, answers=str(TRAP_ANSWERS))
    sub.add_parser("doctor", help="check the setup").set_defaults(fn=cmd_doctor)
    sub.add_parser("stop", help="stop every running agent").set_defaults(fn=cmd_stop)
    return ap


def main(argv: list[str] | None = None) -> int:
    config_mod.load_dotenv()
    args = build_parser().parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
