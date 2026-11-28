# Safety

Every claim below is enforced in code, is a hard limit and not a request to the model, and names the line that enforces it and the test that proves it. `scripts/check_safety_refs.py` fails the build when a file, line or test name stops existing.

The model never chooses a tool, branch, path or label. Code picks them. The model only fills text fields, and that text is untrusted input (prompt injection can change the words, never the action). Pull requests are drafts: a human approval is always needed to merge, because the agent has no way to merge.

## At a glance

| Control | Enforced in code | Test | Committed trace |
|---|---|---|---|
| Guardrails | `redtogreen/guard.py:34` (only seven tools exist), `redtogreen/guard.py:254` (hard caps) | `tests/test_guard.py::test_tool_enum_only`, `tests/test_caps.py::test_cap_breach_stops_run` | `traces/trap/20261127T213111Z-dc3f6e.jsonl` (the wall cap stops a CPU-spinning fork bomb) |
| Live Monitoring | `redtogreen/monitor.py:300` (`redtogreen monitor`), `redtogreen/killswitch.py:106` (heartbeat file) | `tests/test_monitor.py::test_kill_state`, `tests/test_kill.py::test_heartbeat_written` | `traces/20261128T062234Z-7a88cc.jsonl` (the live run in the demo video) |
| Kill Switch | `redtogreen/killswitch.py:86` (stop paths), `redtogreen/killswitch.py:166` (cancels a model call in flight) | `tests/test_kill.py::test_stop_paths_tear_down`, `tests/test_kill.py::test_cancel_pending_llm` | `traces/20261128T070029Z-e9a0e6.jsonl` (one action stops the run during a model call) |
| Audit Trail | `redtogreen/trace.py:66` (one JSONL record per step), `redtogreen/trace.py:33` (redaction) | `tests/test_trace.py::test_emit_redacts`, `tests/test_replay.py::test_traces_have_no_secrets` | `traces/20261128T062234Z-7a88cc.jsonl` (check it with `redtogreen replay <trace> --check`) |

`scripts/check_safety_refs.py` also checks every file:line, test and trace in this table.

## Claims

- S1 The test sandbox has no network (`--network none`) - `redtogreen/sandbox.py:291` - test `tests/test_sandbox.py::test_inspect_network_none_and_ro_mount`
- S2 The repo is mounted read-only and the container root is read-only - `redtogreen/sandbox.py:297` - test `tests/test_sandbox.py::test_network_and_write_blocked`
- S3 The sandbox has CPU, memory and process caps and drops every capability - `redtogreen/sandbox.py:293` - test `tests/test_sandbox.py::test_inspect_network_none_and_ro_mount`
- S4 A test run that hangs is killed at the timeout - `redtogreen/sandbox.py:445` - test `tests/test_sandbox.py::test_timeout_kills`
- S5 Test code only sees an allowlist of environment variables, never keys or tokens - `redtogreen/sandbox.py:480` - test `tests/test_sandbox.py::test_subprocess_backend_hides_parent_secrets`
- S6 A bad commit id or test id is refused before anything runs - `redtogreen/sandbox.py:66` - test `tests/test_sandbox.py::test_bad_sha_rejected`
- S7 Kill switch: the stop file, SIGTERM, the `agent:stop` label and a cap breach each stop the run and tear down containers - `redtogreen/killswitch.py:86` - test `tests/test_kill.py::test_stop_paths_tear_down`
- S8 A model call in flight is cancelled when the kill switch fires - `redtogreen/killswitch.py:166` - test `tests/test_kill.py::test_cancel_pending_llm`
- S9 Stopping twice is harmless and a heartbeat file proves the watcher is alive - `redtogreen/killswitch.py:106` - test `tests/test_kill.py::test_heartbeat_written`
- S10 Hard caps on steps, tokens, wall time and cost stop the run - `redtogreen/guard.py:254` - test `tests/test_caps.py::test_cap_breach_stops_run`
- S11 A model cost over the cap kills the run - `redtogreen/guard.py:232` - test `tests/test_caps.py::test_llm_charge_over_cap_kills`
- S12 Only the seven tools of the Tool enum exist - `redtogreen/guard.py:34` - test `tests/test_guard.py::test_tool_enum_only`
- S13 The forge never creates or pushes the base branch - `redtogreen/forge_local.py:89` - test `tests/test_forge_local.py::test_branch_main_refused`
- S14 A branch refusal is traced as a guard block - `redtogreen/actions.py:89` - test `tests/test_actions.py::test_branch_main_refused_and_traced`
- S15 An existing branch is never moved and commits are fast-forward only - `redtogreen/forge_local.py:114` - test `tests/test_forge_local.py::test_commit_on_own_branch_and_main_unchanged`
- S16 Commits are written to the object store only (index-only), so a symlink cannot redirect a write - `redtogreen/forge_local.py:108` - test `tests/test_forge_local.py::test_commit_through_symlink_never_writes_outside`
- S17 Only paths from the allowlist can be committed - `redtogreen/guard.py:40` - test `tests/test_guard.py::test_path_refused`
- S18 The dispatcher applies the path allowlist to every commit - `redtogreen/actions.py:93` - test `tests/test_actions.py::test_bad_paths_refused`
- S19 Only five fixed labels can be added by the agent - `redtogreen/guard.py:135` - test `tests/test_guard.py::test_label_set`
- S20 An unknown label is refused and traced - `redtogreen/actions.py:125` - test `tests/test_actions.py::test_unknown_label_refused`
- S21 Closing a pull request is limited to our own pull requests - `redtogreen/forge_local.py:174` - test `tests/test_actions.py::test_close_foreign_pr_refused`
- S22 Every @mention is defused before text leaves - `redtogreen/guard.py:152` - test `tests/test_guard.py::test_mentions_scrubbed`
- S23 Pull request bodies and comments go through the mention scrub - `redtogreen/actions.py:99` - test `tests/test_forge_scope.py::test_pr_body_and_comment_mentions_scrubbed`
- S24 Model prose leaves as plain fenced text: links, ids, markup and secret shapes are removed - `redtogreen/guard.py:178` - test `tests/test_guard.py::test_outbound_text_masks_secret_shapes_and_env_values`
- S25 Untrusted values cannot be used as tool arguments - `redtogreen/guard.py:147` - test `tests/test_actions.py::test_untrusted_tool_arg_refused`
- S26 A quarantine patch is parsed and must add exactly one marker on the named test - `redtogreen/quarantine.py:101` - test `tests/test_quarantine.py::test_missing_and_bad_name`
- S27 A quarantine reason is sanitised before it enters code - `redtogreen/quarantine.py:16` - test `tests/test_quarantine.py::test_reason_sanitised`
- S28 A static scan bans shell=True, os.system, eval and exec in the package - `tests/test_static.py:45` - test `tests/test_static.py::test_no_shell_true_os_system_eval_exec`
- S29 Forge methods are only reachable through the dispatcher - `tests/test_static.py:62` - test `tests/test_static.py::test_forge_methods_only_via_dispatcher`
- S30 The package imports no network library (smtplib, urllib, http.client, requests) - `redtogreen/forge_local.py:1` - test `tests/test_forge_scope.py::test_no_network_imports`
- S31 Trace records have secrets and home paths redacted before they are written - `redtogreen/trace.py:33` - test `tests/test_trace.py::test_emit_redacts`
- S32 Shipped sample traces hold no key, token or home path - `redtogreen/trace.py:33` - test `tests/test_replay.py::test_traces_have_no_secrets`
- S33 Run output and repo text are fenced as untrusted data in prompts and cannot close the fence - `redtogreen/prompts.py:29` - test `tests/test_prompts.py::test_injection_cannot_close_block`
- S34 The agent code never names the sealed trap answers - `tests/test_static.py:90` - test `tests/test_static.py::test_agent_never_reads_trap_answers`
- S35 Without Docker the run stops instead of falling back silently - `redtogreen/cli.py:26` - test `tests/test_safety.py::test_backend_fails_closed_without_docker`
- S36 Test results come only from a junit file pytest writes at a random path we choose, and must agree with the exit code; printed PASSED lines, planted files or a missing file make every requested test count as failed. The results channel is untrusted: the reader never follows a link and never blocks (a FIFO in place of the file is refused at once), reads at most 2 MB, and under Docker test code can write at most 4 MB into a tmpfs results volume that is read by a container running no test code and removed on every path - `redtogreen/sandbox.py:259` - test `tests/test_sandbox.py::test_forged_results_are_ignored`
- S37 Hands-off mode handles at most --max-runs pushes, one at a time, then exits - `redtogreen/watch.py:116` - test `tests/test_watch.py::test_max_runs_is_honoured`
- S38 The stop file ends hands-off mode within seconds, and a stop file present at start refuses to begin - `redtogreen/watch.py:78` - test `tests/test_watch.py::test_stop_file_makes_it_exit`
- S39 Only pushes to branches matching the glob trigger; code decides, the model is never asked - `redtogreen/watch.py:73` - test `tests/test_watch.py::test_push_to_non_matching_branch_does_nothing`
- S40 A pushed branch name must pass the ref-name check (no option, shell or range shapes) before anything uses it; refusals are traced - `redtogreen/watch.py:92` - test `tests/test_watch.py::test_weird_branch_name_is_refused`
- S41 A push whose build is green starts no agent run - `redtogreen/watch.py:156` - test `tests/test_watch.py::test_handler_green_does_not_start_a_run`
- S42 A revert never runs on a merge commit; it escalates to a human instead - `redtogreen/revert.py:55` - test `tests/test_revert.py::test_merge_commit_escalates`
- S43 A revert that conflicts is built in the object store only, writes no ref and escalates - `redtogreen/forge_local.py:139` - test `tests/test_revert.py::test_conflicting_revert_escalates`
- S44 A revert may touch only allowlisted paths - `redtogreen/guard.py:93` - test `tests/test_revert.py::test_path_outside_allowlist_escalates`
- S45 A revert that touches a CI, workflow or test-config path, or a file Python or pytest loads on its own (conftest.py, sitecustomize.py, usercustomize.py, *.pth, .pytest.ini, pytest.toml, .env*), is never automated - `redtogreen/guard.py:81` - test `tests/test_revert.py::test_protected_path_escalates`
- S46 A revert longer than revert_max_lines (default 200) escalates - `redtogreen/guard.py:94` - test `tests/test_revert.py::test_line_cap_escalates`
- S47 A revert PR opens only after the failing tests pass 3 of 3 and the full suite passes on the revert commit; the original branch never moves - `redtogreen/agent.py:231` - test `tests/test_revert.py::test_revert_that_breaks_another_test_escalates`
- S48 The revert branch, title and sha come from bisect and code, never from model text - `redtogreen/revert.py:73` - test `tests/test_revert.py::test_model_text_cannot_steer_revert`
- S49 A revert may touch only regular files (mode 100644 or 100755) whose mode stays the same; a symlink, a submodule or an exec-bit flip escalates - `redtogreen/revert.py:59` - test `tests/test_revert.py::test_symlink_in_bad_commit_escalates`
- S50 A submodule (gitlink) or an exec-bit change in the bad commit is refused by the same file-type check - `redtogreen/guard.py:105` - test `tests/test_revert.py::test_gitlink_in_bad_commit_escalates`
- S51 The forge checks the built revert tree again (paths, allowlist, file types, protected names) before it writes the branch - `redtogreen/forge_local.py:149` - test `tests/test_revert.py::test_forge_rechecks_allowlist`
- S52 A run that overruns the wall cap never counts as a pass; it counts as failed only when its finished junit file lists failures among the requested tests (a session that ended red, then hung in teardown). Test code could forge such a failure, but a forged failure was always possible through the exit code; it can never forge a pass - `redtogreen/sandbox.py:253` - test `tests/test_sandbox.py::test_timed_out_run_without_failures_is_neither`
- S53 GitHub mode works only on a repo listed in `allowed_repos`; any other repo is refused when the forge is built - `redtogreen/forge_github.py:60` - test `tests/test_forge_github.py::test_repo_outside_allowlist_is_refused`
- S54 The repo allowlist is re-read from the config file and checked again before every GitHub write (branch, commit, revert, PR, comment, label) - `redtogreen/forge_github.py:105` - test `tests/test_forge_github.py::test_allowlist_rechecked_before_each_write`
- S55 GitHub mode refuses to start without GITHUB_TOKEN - `redtogreen/forge_github.py:81` - test `tests/test_forge_github.py::test_missing_token_is_refused`
- S56 The CLI picks the GitHub forge only when mode is github, a token is set and the repo is allowlisted; local stays the default - `redtogreen/cli.py:47` - test `tests/test_forge_github.py::test_cli_refuses_github_mode_without_all_three`
- S57 Only draft pull requests can be opened on GitHub - `redtogreen/forge_github.py:186` - test `tests/test_forge_github.py::test_non_draft_pr_is_refused`
- S58 The base branch is never pushed to on GitHub - `redtogreen/forge_local.py:92` - test `tests/test_forge_github.py::test_base_branch_push_is_refused`
- S59 Only own `redtogreen/` branches are written, and only own PRs from this repo can be closed - `redtogreen/forge_github.py:200` - test `tests/test_forge_github.py::test_non_redtogreen_branch_is_refused`
- S60 Agent labels on GitHub go through the same allowed set - `redtogreen/forge_github.py:218` - test `tests/test_forge_github.py::test_agent_labels_are_guarded`
- S61 The token travels only in the Authorization header and in git's environment, never in argv or a URL - `redtogreen/forge_github.py:112` - test `tests/test_forge_github.py::test_token_only_in_auth_header`
- S62 Every git and HTTP error is scrubbed of the token (plain and base64) before it reaches a trace or log - `redtogreen/forge_github.py:96` - test `tests/test_forge_github.py::test_token_never_in_trace_or_log`
- S63 GitHub calls time out after 10 s and a failed write is never retried - `redtogreen/forge_github.py:169` - test `tests/test_forge_github.py::test_timeout_raises_and_write_is_not_retried`
- S64 Actions runs from forks are dropped, so a stranger's PR cannot trigger the watcher - `redtogreen/forge_github.py:258` - test `tests/test_forge_github.py::test_fork_runs_are_dropped`
- S65 Red runs already present when `watch --github` starts are the baseline and never trigger a run - `redtogreen/watch.py:113` - test `tests/test_forge_github.py::test_watch_ignores_green_and_old_failures`
- S66 The GitHub forge has no merge, force-push or delete call - `tests/test_forge_github.py:280` - test `tests/test_forge_github.py::test_forge_has_no_merge_force_or_delete`
- S67 Only the GitHub forge may import a network library - `redtogreen/forge_github.py:16` - test `tests/test_forge_scope.py::test_no_network_imports`
