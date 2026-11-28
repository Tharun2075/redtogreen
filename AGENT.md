# AGENT.md

RedToGreen is a CI-failure triage agent. Hackathon track 5: **Developer Workflow**.

## Runtime model
- Model id and version: `claude-opus-5-5` (live runs), set as `model` in `redtogreen.toml`. Prices are in `[agent.prices]` there.
- The model writes text only (an explanation, a PR body). Code chooses every tool, branch, path and label.
- Everything a CI log or a test name says is held as `Untrusted` text (`redtogreen/types.py`) and is never an instruction.

## Model adapters (`redtogreen/llm.py`, chosen by `llm` in the config or `--llm`)
- `replay`: answers come from `replays/answers.json`, keyed by prompt hash. No key, no cost.
- `api`: the Anthropic API, needs `ANTHROPIC_API_KEY` in `.env`.
- `cli`: a local command-line model client, same prompts.
- `--record` saves live answers so they can be replayed later.

## Tools (the `Tool` enum, defined in `redtogreen/guard.py`, re-exported by `redtogreen/actions.py`)
`create_branch`, `commit_own_branch`, `open_pr`, `close_pr`, `comment`, `add_label`, `revert_own_branch`. Nothing else exists.

## Permissions
- Branches: only `redtogreen/...`; the base branch is never pushed to or moved (`check_branch`).
- Files: only paths on `path_allowlist` (`check_path`); commits are index-only, no checkout.
- Labels: only the allowed set (`check_label`). PRs are drafts. `@mentions` are scrubbed from every title, body and comment.
- Repos: only `allowed_repos`. The local forge is a throwaway bare repo. GitHub mode (opt-in) works on one allowlisted repo: own branches and draft PRs only, never a merge, force-push or branch delete.
- Caps: steps, tokens, wall time and cost (`[agent]` budget keys), enforced by `Budget`.
- Anything the rules cannot classify is escalated to a human with a `needs-human` comment.
- Each claim is listed in `SAFETY.md` with its source line and its test.

## The loop (`redtogreen/agent.py`)
1. `trigger.py` turns a red CI build into a `Failure`; `killswitch.py` arms (stop file, SIGTERM, label, caps).
2. `sandbox.py` reruns the failing tests `n_reruns` times on the head commit, in Docker with no network and a read-only repo.
3. If head failed every run, the base side is rerun the same way.
4. `classifier.py` applies plain rules: FLAKY, REGRESSION, ENVIRONMENT or UNKNOWN. No failing tests means the run ends "clean".
5. For a REGRESSION, `classifier.bisect` finds the first bad commit.
6. `prompts.py` builds a fenced prompt; `llm.py` returns the explanation text.
7. For a REGRESSION with a bad commit, `revert.py` plans a `git revert` of it on a new `redtogreen/revert-...` branch; main is never touched.
   - The revert is refused (needs-human comment) for a merge commit, a conflict, a path off the allowlist, a CI or test-config path, or more than `revert_max_lines` lines.
   - It is kept only if the failing tests pass 3 times and the full suite passes once on the revert commit; then code builds the title, branch and proof table and opens a draft PR. No extra model call.
8. `quarantine.py` writes a deterministic skip patch (flaky) or the comment body, and verifies it.
9. `actions.py` runs each call through `guard.py`, charges the budget, then calls `forge_local.py`.
10. `trace.py` records every step as JSONL; `cli.py replay --check` validates it.

Hands-off mode (`redtogreen watch`, `redtogreen/watch.py`): code polls branch heads with `git for-each-ref`; a push to a matching, validly named branch runs step 1 at the new commit and, if red, one loop as above. The model never decides what triggers.
At most `--max-runs` runs, one at a time; the stop file and SIGTERM end it, and each push is traced (step `trigger`: branch, old sha, new sha).
