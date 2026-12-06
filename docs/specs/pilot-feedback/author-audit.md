# Author audit and reusable ruleset guidance

## SOL-AC-001 — Recover evidence from an interrupted author attempt

Given an author attempt with native MCP receipts and no final proposal, the process review for its retry includes the earlier attempt's tool status, distinct games read by opponent, stage and result, and saved feedback IDs. It marks completed turns independently of completed calls. To evaluate why a proposal missed a matchup, it compares reading coverage with the own seat's round results and includes a bounded projection of the proposed rule changes.

## SOL-AC-002 — Make tactical checks part of every author assignment

The same baseline decision checks are present in the first assignment and every revision. Each author identifies a public threat, the first point to act, an offered alternative, and a nearby case where waiting still works. For control archetypes the assignment also covers mana windows, pre- and post-sideboard defense, targeted interaction versus sweepers, and a route to win after stabilizing.

## SOL-AC-003 — Record and revisit feedback in an isolated author session

An opening author can report and retrieve their own feedback through MCP. The opening session cannot access unplayed game evidence. In later rounds the author can page their own findings up through the assigned closed round and see coordinator reviews. Reporter and seat identities come from the session assignment.

## SOL-AC-004 — Review one feedback document per registered pilot

Saving or reviewing feedback refreshes the appropriate private Markdown document from SQLite. An operator can regenerate the closing index and all pilot documents, including pilots with no self-report. The index identifies whether the final is closed. Each document preserves the source, evidence, status and follow-up for review.

## SOL-AC-005 — Use a shared matchup plan with local exceptions

An author can combine several known rival archetypes with `when.any` and use a higher priority rule restricted to one archetype. If its action is absent, evaluation can reach the shared plan. Unknown rivals can still be addressed by observable board conditions. Sideboard exchanges remain individually defined for each registered rival.

## Verification

| Scenario | Test |
| --- | --- |
| SOL-AC-001 | `tests/test_league_coaching.py::LeagueCoachingTest.test_sol_ac_001_retry_keeps_unfinished_attempt_evidence` |
| SOL-AC-002 | `tests/test_league_sessions.py::LeagueSessionTest.test_sol_ac_002_author_prompt_applies_shared_and_control_checks` |
| SOL-AC-003 | `tests/test_league_session_mcp.py::LeagueSessionMcpTest.test_sol_ac_003_opening_author_can_report_without_exposing_unplayed_rounds`, `tests/test_league_session_mcp.py::LeagueSessionMcpTest.test_sol_ac_003_author_remembers_only_own_feedback_across_rounds_and_retries` |
| SOL-AC-004 | `tests/test_tournament_feedback.py::TournamentFeedbackTest.test_sol_ac_004_feedback_markdown_follows_author_reports_and_reviews`, `tests/test_tournament_feedback.py::TournamentFeedbackTest.test_sol_ac_004_closing_export_includes_bots_without_self_report_and_existing_reviews` |
| SOL-AC-005 | `engine/src/tests.rs::sol_ac_005_applies_family_rules_with_exact_matchup_exceptions_and_blind_defaults`, `engine/src/tests.rs::general_removal_matches_a_visible_hasty_threat_and_its_legal_target`, `tests/test_league_sessions.py::LeagueSessionTest.test_sol_ac_002_author_prompt_applies_shared_and_control_checks` |
