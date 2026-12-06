# Open-ended local league

### SOL-LEAGUE-REQ-001 — Append rounds sequentially

A tournament explicitly created with `init --open-ended` SHALL keep accepting local rounds until the operator finishes the league. It SHALL offer only the next round after a completed round and preserve the frozen inputs and checkpoints for all prior rounds. A new round SHALL inherit unchanged rulesets and decks.

#### SOL-LEAGUE-AC-001 — Replay the season and append beyond the bounded format

- Given an open-ended league with a registered roster and a closed round, the operator can publish one revised strategy and play the next round using the other bots' inherited strategies.
- Given an interrupted round, the operator can resume it with its frozen input. Future rounds become available after it closes.
- Given seven or more rounds, the standings use the latest closed round, and historical strategy evidence remains accessible.

### SOL-LEAGUE-REQ-002 — Explicit finish

#### SOL-LEAGUE-AC-002 — Close after a completed round

- Given a completed open-ended round and no materialized next round, `finish` records which round determines the standings. Retrying `finish` returns the same outcome.
- Given an unfinished materialized round or no closed rounds, `finish` refuses to close the league. Existing results, replays and version identifiers are preserved after finishing.

### SOL-LEAGUE-REQ-003 — View local results as rounds close

#### SOL-LEAGUE-AC-003 — Reveal a newly appended round in a running viewer

- Given an already-running local viewer, refreshing its tournament endpoint shows the next closed round and its frozen rule and deck changes.
- The latest standings and archived replay are available for rounds greater than six. The viewer serves its ordinary seat-projected decision data at the same round number.

#### SOL-LEAGUE-AC-005 — Inspect card groups and dynamic choices

- A frozen card group's membership and ordering changes are visible between rounds.
- A replay for a ranked choice identifies the rank, the group position when present, and the next offered option in that rank. Only allowlisted ranking fields are exported.

### SOL-LEAGUE-REQ-004 — Preserve the bounded format

#### SOL-LEAGUE-AC-004 — Keep fixed tournaments and remote publication compatible

- Fixed tournaments keep their existing practice and final behavior.
- Open-ended leagues use the local viewer and remain outside the fixed-round publication contract.

## Evidence

| Acceptance scenario | Automated coverage |
| --- | --- |
| SOL-LEAGUE-AC-001 | `tests/test_open_ended_league.py::OpenEndedLeagueTests::test_sol_league_ac_001_append_and_resume_after_round_six` |
| SOL-LEAGUE-AC-002 | `tests/test_open_ended_league.py::OpenEndedLeagueTests::test_sol_league_ac_002_finish_keeps_results_and_rejects_unfinished_rounds` |
| SOL-LEAGUE-AC-003 | `tests/test_viewer.py::ViewerTests::test_sol_league_ac_003_rolling_viewer_detects_round_seven_and_saved_replay`; `playmat_replay/source.test.mjs::[SOL-LEAGUE-AC-003] replay links handle rounds appended after round six` |
| SOL-LEAGUE-AC-004 | `tests/test_open_ended_league.py::OpenEndedLeagueTests::test_sol_league_ac_004_open_ended_leagues_cannot_be_exported_as_fixed`; `tests/test_tournament.py::TournamentTests::test_stages_versions_and_final_standings_use_only_round_three` |
| SOL-LEAGUE-AC-005 | `tests/test_viewer.py::ViewerTests::test_sol_league_ac_005_group_order_changes_are_visible`; `tests/test_native_replay.py::NativeReplayTests::test_sol_league_ac_005_saved_replay_projects_only_rank_evidence`; `playmat_replay/ruleset.test.mjs::[SOL-LEAGUE-AC-005] frozen groups preserve order and reference their cards` |
