# Build log

Facts only. Times are UTC. Sources: file times of the brief and log files in the integrator's `build-jobs/` folder (the Mac showed CET, +01:00, converted here) and `git log` dates (+01:00, converted).

## Before kickoff

- Only a written plan and a shared-names list existed. There was no code (the rules allow this).

## Kickoff: 27 Nov 2026, 18:00 UTC

- At kickoff the integrator wrote one brief per module and ran AI-assisted coding workers in parallel, each writing one module with its tests.
- The integrator reviewed and committed each module as it landed. The first 15 commits therefore fall in 18:00-18:13 UTC: they are reviewed worker output arriving in a burst.
- "Worker run" is the duration the worker's log reports (`duration_ms`). "Log written" is the log file's last write time, which includes start-up and hand-off.

| Module (brief) | Brief written | Log written | Worker run | Commit | Commit time |
|---|---|---|---|---|---|
| trace (W1) | 18:00:09 | 18:02:05 | 36 s | 7612524 | 18:02:23 |
| config (W2) | 18:00:09 | 18:02:05 | 34 s | a6aaf92 | 18:02:23 |
| fixture (W3) | 18:00:10 | 18:02:35 | 64 s | f5596cd | 18:03:57 |
| monitor (W4) | 18:03:10 | 18:04:13 | 47 s | 6a5fa98 | 18:04:39 |
| sandbox (W5) | 18:03:19 | 18:05:45 | 137 s | 77d45f0 | 18:07:50 |
| forge (W6) | 18:03:10 | 18:06:06 | 156 s | f5b0991 | 18:07:51 |
| scripts (W8) | 18:03:10 | 18:04:51 | 80 s | a3a12af | 18:07:51 |
| kill switch (W9) | 18:09:29 | 18:15:01 | 317 s | 0dd9d38 (with the agent loop) | 18:24:07 |
| classify (W10) | 18:09:29 | 18:13:22 | 215 s | 0dd9d38 (with the agent loop) | 18:24:07 |
| quarantine (W11) | 18:09:29 | 18:10:31 | 42 s | 0088a59 | 18:10:40 |
| traps (W12) | 18:25:26 | 19:25:23 | 3434 s | 6cbea58 | 19:58:14 |
| docs (W13) | 18:25:26 | 18:35:42 | 453 s | 6651c12 | 18:37:07 |

- The guard module and the llm module had no worker brief: the integrator wrote them directly after kickoff (guard file first written 18:01:46, committed 68d2167 at 18:02:23; llm file first written 18:04:22, committed ce6b9fe at 18:04:39).
- The commit shown for kill switch and classify is the one whose message names them (the agent loop commit); that mapping is by commit message, not by a file.

## Other commits before the first live run

- 18:00:31 02c56d5 Initial commit: MIT licence, gitignore, env example, manifest
- 18:01:02 dfa03e2 Package skeleton: shared types, hooks, Makefile
- 18:02:23 68d2167 guard
- 18:03:57 7e4a605 guard and trace: scrub more handles and token shapes
- 18:04:39 ce6b9fe llm adapters
- 18:07:51 2ff65ef monitor: escape control characters
- 18:13:04 491c081 outbound text filter, trap pack copied
- 18:24:45 e312fd0 outbound filter: more masking
- 18:27:53 2d4d1bf fail closed without Docker; read test results from pytest's own summary

## Later milestones

- 27 Nov 19:58:14, 6cbea58: trap runner, Trap Pack and 30 own trap cases.
- 27 Nov 20:00:40, d051034: live runs on `claude-opus-5-5`; answers recorded from the API.
- 27 Nov 22:27:35, 44fa474: trap results from live runs (pack 60/60, own 89/90) and recorded answers for replay.
- 28 Nov 00:13:51, 46877d4: stay-away scan treats recorded model answers as data.
- 28 Nov 00:31:08, a8d8931: sandbox reads test results from a junit file at a random path.

## Traces

The committed run traces in `traces/` were written by the agent itself on 27 Nov between 19:58 and 20:47 UTC; see the README "Traces" section.
