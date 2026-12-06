from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from solving_mtg.__main__ import parser
from solving_mtg.tournament import Tournament
from solving_mtg.upload import upload_tournament


DECKS = {"red": {"main": {"Mountain": 60}, "sideboard": {}},
         "blue": {"main": {"Island": 60}, "sideboard": {}}}


def ruleset(bot, version=1):
    return {"id": bot, "version": version, "archetype": bot, "rules": [], "sideboard": []}


def game(winner=0):
    return {"turns": 7, "status": "complete", "winner": winner, "seen": [[], []], "hands": [], "decisions": []}


class OpenEndedLeagueTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)

    def create(self):
        tournament = Tournament.create(self.path, decks=DECKS, matches_per_round=1, seed=9, open_ended=True)
        for bot in DECKS:
            tournament.publish_ruleset(1, bot, ruleset(bot))
        return tournament

    def test_sol_league_ac_001_append_and_resume_after_round_six(self):
        tournament = self.create()
        self.assertEqual(tournament.next_round_number(), 1)
        self.assertEqual(list(tournament.round_numbers()), [1])
        self.assertEqual(tournament.snapshot()["standings"], [])
        with self.assertRaisesRegex(ValueError, "outside this tournament"):
            tournament.publish_ruleset(3, "red", ruleset("red", 3))
        for number in range(1, 7):
            self.assertEqual(tournament.run_round(number, lambda _: game())["stage"], "practice")
        self.assertEqual(tournament.next_round_number(), 7)
        self.assertEqual(tournament.snapshot()["standings_round"], 6)
        tournament.publish_ruleset(7, "red", ruleset("red", 7))

        observed = []

        def interrupted(request):
            observed.append(request)
            if len(observed) > 1:
                raise RuntimeError("interrupted")
            return game(1)

        self.assertEqual(tournament.run_round(7, interrupted)["status"], "running")
        tournament = Tournament(self.path)
        self.assertEqual(tournament.next_round_number(), 7)
        self.assertEqual(tournament.snapshot()["standings_round"], 6)
        self.assertEqual(list(tournament.round_numbers()), list(range(1, 8)))
        with self.assertRaisesRegex(ValueError, "round must be closed"):
            tournament.finish()
        with self.assertRaisesRegex(ValueError, "outside this tournament"):
            tournament.run_round(8, lambda _: game())
        continued = []

        def resume(request):
            continued.append(request)
            return game(1)

        tournament.run_round(7, resume)
        self.assertEqual(continued, [observed[1]])
        self.assertEqual(tournament.next_round_number(), 8)
        self.assertEqual(tournament.read_round(7)["rulesets"], {"red": ruleset("red", 7), "blue": ruleset("blue")})
        self.assertEqual(tournament.read_round(6)["rulesets"]["red"], ruleset("red"))
        self.assertEqual(tournament.snapshot()["standings_round"], 7)
        self.assertEqual(tournament.snapshot()["standings"][0]["bot_id"], "blue")

    def test_sol_league_ac_002_finish_keeps_results_and_rejects_unfinished_rounds(self):
        tournament = self.create()
        with self.assertRaisesRegex(ValueError, "round .* closed"):
            tournament.finish()
        tournament.run_round(1, lambda _: game())
        archive = (self.path / "round-1.json").read_bytes()
        finished = tournament.finish()
        self.assertEqual(finished, tournament.finish())
        self.assertEqual(finished["finished_after_round"], 1)
        self.assertEqual(finished["standings_round"], 1)
        self.assertIsNone(tournament.next_round_number())
        self.assertEqual(list(tournament.round_numbers()), [1])
        self.assertEqual((self.path / "round-1.json").read_bytes(), archive)
        with self.assertRaisesRegex(ValueError, "outside this tournament"):
            tournament.run_round(2, lambda _: game())

    def test_sol_league_ac_004_open_ended_leagues_cannot_be_exported_as_fixed(self):
        tournament = self.create()
        tournament.run_round(1, lambda _: game())
        tournament.finish()
        with self.assertRaisesRegex(ValueError, "local"):
            upload_tournament(tournament, dry_run=True, results_only=True)
        args = parser().parse_args(["init", "--matches", "1", "--open-ended", "--empty"])
        self.assertTrue(args.open_ended)
        self.assertEqual(parser().parse_args(["finish"]).command, "finish")
