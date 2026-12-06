# Action review between rounds

## Requirements

### SOL-REQ-AR-01 — Scan completed round traces for harmful actions

The round review SHALL inspect every recorded game for the selected seat and
matchup, independently of the sampled outcomes. It SHALL report counts of
covered games, missing traces, games affected and incidents separately. It
SHALL group equivalent incidents with a bounded representative and an observed
control where one exists. Reports SHALL expose only the selected seat's
observations and offered options.

#### SOL-AC-AR-01 — Terminal payment versus rollback

Given a mana payment that takes the acting seat to zero, a terminal opponent
win with no later priority is reported as a lethal payment. A declined payment
followed by restored life is reported separately as a rollback. A low-life
payment that leaves the acting seat alive can provide a control.

#### SOL-AC-AR-02 — Alternative full payment

Given a canceled payment and engine offers that demonstrate one source
assignment for the entire fixed cost, the report identifies the failed payment
as a candidate and includes the sources offered at the first mana choice.
Damage is marked avoidable only when a complete life-free assignment can be
supported by the available same-prompt source evidence.

#### SOL-AC-AR-03 — Self-paid land animation

Given an action that turns a land into a creature and taps the same permanent
to pay for that activation, a later observation of the tapped creature before
combat yields a candidate. Paying with a different object, cancellation, or
being observed untapped as a creature later in the turn excludes that incident.
An observed noncombat payoff is a control, and unknown payoff is a candidate
for the judge. The signal locates the activation as well as the payment.

### SOL-REQ-AR-02 — Require grounded intermediate findings

The judge SHALL receive a stable random win/loss sample and bounded incidents
from the round scan. Its handoff SHALL contain only clear, harmful actions or
actions without benefit that spend a resource, with evidence for the selected
action, offered alternative, and consequence. Reviewers SHALL record tool,
search and experiment gaps separately after producing the strategy handoff.
The operator can collect these gaps from the latest completed review per
matchup and round with `python3 -m solving_mtg.league_review --run <run> --collect-tools`.

#### SOL-AC-AR-04 — Receipt for a specific episode

Given a judge finding, an access receipt for the game alone does not verify
it. All reported lifecycle decision IDs must appear in successful scoped
reads for that game. Reported supplemental games count separately. A judge
accounts for each assigned signal before completing the review.

#### SOL-AC-AR-05 — Bound the sample and preserve assignments

- A judge can request the number of completed BO3 per outcome. The iterative league requests one win and one loss per opposing pair. The existing default remains two per outcome and produces the same assignments for the same inputs.
- The judge can batch its assigned game receipts and follow the effect of a suspicious action by decision ID. Branching is reserved for cases where testing an offered alternative could confirm a clear harm or wasted resource.

## Traceability

| Scenario | Automated evidence |
| --- | --- |
| SOL-AC-AR-01 | `tests/test_league_signals.py::SignalTest.test_SOL_AC_AR_01_distinguishes_terminal_mana_and_canceled_rollback`, `tests/test_league_evidence_io.py::LeagueEvidenceIoTest.test_SOL_AC_AR_01_judge_scans_unsampled_games_once_within_scope` |
| SOL-AC-AR-02 | `tests/test_league_signals.py::SignalTest.test_SOL_AC_AR_02_finds_failed_payment_with_feasible_full_assignment` |
| SOL-AC-AR-03 | `tests/test_league_signals.py::SignalTest.test_SOL_AC_AR_03_follows_permanent_and_preserves_controls` |
| SOL-AC-AR-04 | `tests/test_league_review.py::LeagueReviewTest.test_SOL_AC_AR_04_a_finding_requires_receipts_for_both_action_and_effect`, `tests/test_league_review.py::LeagueReviewTest.test_SOL_AC_AR_04_tracks_assigned_signals_and_collects_current_tool_feedback` |
| SOL-AC-AR-05 | `tests/test_league_review.py::LeagueReviewTest.test_sol_ac_ar_05_custom_sample_preserves_default_and_guides_batched_receipts`, `tests/test_league_iteration.py::LeagueIterationTest.test_sol_ac_ar_05_iterative_judges_request_one_match_per_outcome` |
