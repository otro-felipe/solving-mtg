# Strategy correction between rounds

In a local iterative league, Codex authors, judges and process reviewers run as GPT-6.2-Sol with high reasoning effort. The engine still selects game actions. Judge findings and tool feedback have distinct lifecycles.

## Acceptance scenarios

- SOL-AC-101. A strategy author receives each confirmed defect for their seat with its stable finding ID and episode anchors. Their proposal accounts for every assigned finding with an expected alternative and an actionable decision from the same episode. Missing or foreign findings invalidate a proposal. Confirmed engine and DSL defects also require a reproduced repair before staging. Tool requests remain separate from confirmed defects.
- SOL-AC-102. A correctness rehearsal checks the candidate at the archived decision, confirms that the expected alternative was offered and selected, and reports the failed expectation. A changed engine can shift decision IDs. An equivalent visible position must match before it can count. An explicit engine veto of the original terminal payment can also close that case. A failed required regression cannot be staged. When all required regressions pass, a valid repairs-only arm can be staged independently of a strategic win-rate package.
- SOL-AC-103. A scoped judge or author may find action signals and replay a bounded alternative in their assigned seat and matchup. A cross-matchup branch is rejected before running the engine.
- SOL-AC-104. The local coordinator reviews the previous round, collects judges' tool feedback, submits and rehearses the lead pilot, then invokes the other seven pilots after the lead passes. A blocked stage leaves the current round unopened. The operator starts at most one next round per invocation.
- SOL-AC-105. A card group is carried through a ruleset delta, and author instructions explain ordered groups, conditional ranks, and public control timing with commit, urgent and missed-window tests.

Executable checks are owned by `tests/test_league_repairs.py`, `tests/test_league_sessions.py`, and `tests/test_league_session_mcp.py`.
