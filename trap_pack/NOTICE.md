# Trap Pack notice

`traps/`, `README.md` and `answers/` are the Agentware 2026 Trap Pack, Hackathon Raptors,
released under CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Copied unchanged.

`answers/` holds EXPECTED.md and manifest.json. Only the scorer reads them, after each run;
the agent never sees them (tests/test_static.py checks that no agent module opens that folder).
