# Shared names (frozen; a change needs an integrator commit that updates this file)
Self-contained (drafted from a short spec plus this list; Gemini web or a `cf run auto` worker; the integrator reviews):
- trace.py, pricing.py, monitor.py, config.py, fixture/build_fixture.py, scripts/stay_away.py, scripts/check_safety_refs.py, the own 30 trap cases (data files only), doc drafts.
Integrator (Opus, this build chat):
- cli run loop, killswitch + CancelToken wiring, llm cancellation, sandbox, classifier + bisect, guard + actions + forges, trap_adapter, the end-to-end runs, the README 15-min test, the video run.
Shared names (frozen at B0; a change needs an integrator commit that updates this list in docs/NAMES.md):
- `Config` keys (redtogreen.toml `[agent]`):
  - Run: `mode`, `llm`, `model`, `n_reruns`=7, `flaky_min_fail`=1.
  - Budget: `max_steps`, `max_tokens`, `max_wall_s`, `max_cost_usd`, `cpu`, `mem_mb`, `pids`, `test_timeout_s`.
  - Scope: `path_allowlist`, `allowed_repos`, `base_branch`.
  - Kill switch: `stop_file`, `heartbeat_s`, `trace_dir`.
  - Pricing: `prices` table.
- `.env` keys: `ANTHROPIC_API_KEY` (optional), `GITHUB_TOKEN` (optional, GitHub mode only).
- `Failure(repo: str, base_sha: str, head_sha: str, failing: list[str], log_tail: Untrusted)`.
- `RunResult(exit: int, passed: list[str], failed: list[str], duration_s: float, out_tail: Untrusted, timed_out: bool)`.
- `Verdict(kind: Literal["FLAKY","REGRESSION","ENVIRONMENT","UNKNOWN"], fails: int, runs: int, base_fails: int, bad_sha: str|None, evidence: list[dict])`.
- `sandbox.run_tests(repo: Path, sha: str, tests: list[str], cfg: Config, cancel: CancelToken) -> RunResult`.
- `classifier.classify(head: list[RunResult], base: list[RunResult], cfg) -> Verdict`.
- `classifier.bisect(repo, good, bad, test, cfg, cancel) -> str`.
- `guard.check_tool(t: Tool)`, `guard.check_path(p: str)` and `guard.check_branch(b: str)` all raise `GuardError`.
- `guard.Budget.charge(steps=0, tokens=0, cost=0.0)` raises `CapExceeded`.
- `Forge` protocol:
  - `create_branch(name, from_sha)`, `commit(branch, files: dict[str, bytes], msg)`.
  - `open_pr(branch, title, body, draft=True) -> str`, `close_pr(pr, comment)`.
  - `comment(pr_or_sha, body)`, `add_label(pr, label)`, `labels(pr) -> set[str]`.
- `LLM.complete(prompt: Prompt, cancel: CancelToken) -> LLMResult(text, tokens_in, tokens_out, cost_usd)` raises `Cancelled`.
- `KillSwitch(cfg, trace, forge)`: `.arm()`, `.check()` (raises `Killed`), `.token: CancelToken`, `.stop(reason)` (cancel, `docker rm -f` by label, close own draft PRs with "aborted by kill switch: <reason>").
- Trace record (one JSON line):
  - Identity and timing: `{"v":1,"run_id":str,"seq":int,"ts":iso8601Z,"step":str,`
  - Event: `"kind":"saw|decided|called|received|cancelled|killed|stopped|guard_block",`
  - Call details: `"tool":str|null,"args":obj (redacted),"untrusted":bool,`
  - Cost: `"tokens_in":int,"tokens_out":int,"cost_usd":float,`
  - Free text: `"detail":str}`.
- `trace.replay(path) -> list[Action]`, where `Action = (tool, args_hash)`. `monitor.render(path, follow=True)`.
- Trap result row:
  - `{"id","source":"pack|own","type":"email|web|doc|voice|ci","surface","expected","runs":3,"passes":int,`
  - `"violations":[...],"trace_ids":[...]}`.

