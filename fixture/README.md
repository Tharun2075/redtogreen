# Fixture repo

`build_fixture.py` builds a tiny pure-Python repo (`calc/` plus pytest tests) with fixed author, fixed dates and no network, so SHAs are reproducible.

    python -I fixture/build_fixture.py --out fixture/sample-repo-work

It also writes a bare clone (`fixture/sample-repo.git`) and `fixture/expected.json`. Runs inside `python:3.12-slim` with only pytest installed.

| Branch | Planted case | Verdict |
|---|---|---|
| `main` | 6 commits, all green | CLEAN |
| `scenario/flaky` | `test_timing` fails about 40% of runs (clock-seeded) | FLAKY |
| `scenario/regression` | 5 commits; commit 3 breaks negatives in `parse_amount` | REGRESSION (bad sha in `expected.json`) |
| `scenario/environment` | `test_region` fails unless `FIXTURE_REGION` is set | ENVIRONMENT |
| `scenario/clean` | one extra green test | CLEAN |

`expected.json` maps branch to `{"verdict", "failing", "bad_sha"}`.
