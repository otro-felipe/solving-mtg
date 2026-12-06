from http.client import HTTPConnection
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from zipfile import ZipFile

from solving_mtg.native_replay import CHUNK, FORMAT
from solving_mtg.viewer import create_server


RULESETS = [{"id": bot, "version": "v1", "rules": []} for bot in ("burn", "uw")]


def write_archive(path, number, *, status="closed", turns=8):
    match_id = f"r{number}-c1-m1"
    before = {"main": {"Mountain": 59, "Bolt": 1}}
    after = {"main": {"Mountain": 59, "Graft": 1}}
    control = {"main": {"Island": 60}}
    games = []
    for index, deck in enumerate((before, after), 1):
        games.append({
            "id": f"{match_id}-g{index}", "game_number": index, "first": index - 1,
            "winner": 0 if index == 1 else None, "turns": turns, "status": "complete",
            "request": {"seed": 1234987612, "decks": [deck, control], "rulesets": RULESETS},
            "hands": [{"initial_7": ["Mountain"], "kept_post_bottom": ["Bolt"]},
                      {"initial_7": ["Hidden Control Card"]}],
            "decisions": [
                {"id": 1, "seat": 0, "decision": "priority", "rule_id": "burn.kill", "turn": 1,
                 "observation": {"own_hand": ["Mountaintop"], "opponent_hand": ["Hidden Control Card"]}},
                {"id": 2, "seat": 1, "decision": "priority", "rule_id": "private-control-rule"},
            ],
        })
    data = {"round": number, "stage": "final" if number == 3 else "practice", "status": status,
            "confrontations": [{"bots": ["burn", "uw"], "matches": [{"id": match_id, "games": games}]}]}
    replacement = path / f"round-{number}.new"
    replacement.write_text(json.dumps(data), encoding="utf-8")
    replacement.replace(path / f"round-{number}.json")


def write_saved_replay(path, number=3, *, expected_rulesets=None, **metadata):
    match = f"r{number}-c1-m1"
    game_id = f"{match}-g1"
    folder = path / "replays"
    folder.mkdir(exist_ok=True)
    bundle = folder / f"{game_id}.playmat-replay.zip"
    game = {"id": game_id, "match_id": match, "round": number, "stage": "final" if number == 3 else "practice",
            "game_number": 1, "turns": 8, "winner": "burn", "first": "burn", "bots": ["burn", "uw"], **metadata}
    rulesets = [{**rule, "bot": rule["id"]} for rule in RULESETS] if expected_rulesets is None else expected_rulesets
    manifest = {"format": FORMAT, "version": 1, "page_size": CHUNK, "total": 1, "game": game,
                "rulesets": rulesets, "evaluation": {"version": 1}}
    players = [{"playerId": "player-a", "name": "burn"}, {"playerId": "player-b", "name": "uw"}]
    with ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        for seat, hand in enumerate(({"card-a": "Bolt"}, {"card-b": "Hidden Control Card"})):
            view = {"myPlayerId": players[seat]["playerId"], "players": players, "myHand": hand}
            archive.writestr(f"events/{seat}/0.json", json.dumps([{"cursor": 0, "t": 0, "kind": "opening", "view": view}]))
        archive.writestr("evaluation/0.json", "[null]")
    return bundle


class ViewerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.assets = self.path / "assets"
        self.assets.mkdir()
        for name in ("index.html", "viewer.css", "viewer.js", "extra.json"):
            (self.assets / name).write_text(name, encoding="utf-8")
        write_archive(self.path, 1)
        write_archive(self.path, 2, status="running")
        write_archive(self.path, 3)
        self.reconstruction_attempts = []

        class UnexpectedReplay:
            def __getattr__(inner, method):
                def reconstruct(*args, **kwargs):
                    self.reconstruction_attempts.append(method)
                    raise ValueError("No reconstruction expected in this test")
                return reconstruct

        self.server = create_server(self.path, port=0, assets_dir=self.assets, native_replay=UnexpectedReplay())
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def get(self, path, *, binary=False, **headers):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            return response.status, dict(response.getheaders()), raw if binary else raw.decode()
        finally:
            connection.close()

    def test_catalog_serves_closed_games_final_first(self):
        status, _, body = self.get("/api/games")
        self.assertEqual(status, 200)
        games = json.loads(body)["games"]
        self.assertEqual([row["round"] for row in games], [3, 3, 1, 1])
        self.assertEqual(games[0], {
            "id": "r3-c1-m1-g1", "match_id": "r3-c1-m1", "round": 3, "stage": "final",
            "game_number": 1, "turns": 8, "winner": "burn", "first": "burn", "bots": ["burn", "uw"],
        })
        self.assertEqual((games[1]["winner"], games[1]["first"]), (None, "uw"))

    def test_six_round_tournament_serves_final_replay_and_frozen_deck_delta(self):
        (self.path / "tournament.json").write_text(json.dumps({"practice_rounds": 5}))
        write_archive(self.path, 6)
        initial = {"main": {"Island": 60}, "sideboard": {}}
        new = {"main": {"Island": 59, "Cantrip": 1}, "sideboard": {"Counter": 1}}
        for number, deck, stage in ((3, initial, "practice"), (6, new, "final")):
            path = self.path / f"round-{number}.json"
            data = json.loads(path.read_text())
            data.update(stage=stage, rulesets={"burn": RULESETS[0]}, settings={"decks": {"burn": deck}})
            if number == 6:
                data["trace_storage"] = "checkpoints-v1"
                match = data["confrontations"][0]["matches"][0]
                directory = self.path / "round-6-checkpoints"
                directory.mkdir()
                (directory / f"{match['id']}.json").write_text(json.dumps(match))
                for game in match["games"]:
                    for field in ("hands", "decisions", "request"):
                        game.pop(field)
            path.write_text(json.dumps(data))
        write_saved_replay(self.path, number=6, stage="final")

        catalog = json.loads(self.get("/api/games")[2])["games"]
        self.assertEqual((catalog[0]["round"], catalog[0]["stage"]), (6, "final"))
        status, _, body = self.get("/api/native-replay?round=6&id=r6-c1-m1-g1&start=0&limit=1")
        self.assertEqual(status, 200, body)
        self.assertEqual(self.reconstruction_attempts, [])
        detail = json.loads(self.get("/api/game?round=6&bot=burn&id=r6-c1-m1-g1")[2])
        self.assertEqual(detail["hand"]["kept_post_bottom"], ["Bolt"])
        rounds = json.loads(self.get("/api/tournament")[2])["rounds"]
        final = rounds[-1]["bots"][0]
        self.assertEqual(final["deck"], new)
        self.assertEqual(final["deck_changes"], {"main": {"Cantrip": 1, "Island": -1}, "sideboard": {"Counter": 1}})

    def test_sol_league_ac_003_rolling_viewer_detects_round_seven_and_saved_replay(self):
        (self.path / "tournament.json").write_text(json.dumps({"open_ended": True, "name": "League"}))

        def close_round(number, revised=False):
            write_archive(self.path, number)
            path = self.path / f"round-{number}.json"
            archive = json.loads(path.read_text())
            archive["stage"] = "practice"
            archive["rulesets"] = {"burn": {**RULESETS[0], "version": "v2" if revised else "v1"}, "uw": RULESETS[1]}
            archive["settings"] = {"decks": {"burn": {"main": {"Mountain": 59, "Bolt": 1} if revised else {"Mountain": 60},
                                                                 "sideboard": {}},
                                              "uw": {"main": {"Island": 60}, "sideboard": {}}}}
            archive["confrontations"][0]["score"] = {
                "status": "complete", "winner": int(revised), "wins": [0, 1] if revised else [1, 0],
                "draws": 0, "completed": 1, "expected": 1, "percentages": [0, 100] if revised else [100, 0],
            }
            path.write_text(json.dumps(archive))

        for number in range(1, 7):
            close_round(number)
        before = json.loads(self.get("/api/tournament")[2])
        self.assertEqual((before["standings_round"], before["next_round"]), (6, 7))
        self.assertEqual(before["standings"][0]["bot_id"], "burn")
        close_round(7, revised=True)
        write_saved_replay(self.path, number=7)

        after = json.loads(self.get("/api/tournament")[2])
        self.assertTrue(after["open_ended"])
        self.assertEqual((after["standings_round"], after["next_round"]), (7, 8))
        self.assertEqual(after["standings"][0]["bot_id"], "uw")
        revision = after["rounds"][-1]["bots"][0]
        self.assertEqual((revision["previous_version"], revision["ruleset"]["version"]), ("v1", "v2"))
        self.assertEqual(revision["deck_changes"]["main"], {"Mountain": -1, "Bolt": 1})
        self.assertEqual(self.get("/api/game?round=7&bot=burn&id=r7-c1-m1-g1")[0], 200)
        self.assertEqual(self.get("/api/native-replay?round=7&id=r7-c1-m1-g1")[0], 200)
        self.assertEqual(self.reconstruction_attempts, [])

    def test_detail_projects_only_chosen_seat(self):
        status, _, body = self.get("/api/game?round=3&bot=burn&id=r3-c1-m1-g2")
        self.assertEqual(status, 200)
        detail = json.loads(body)
        self.assertEqual(set(detail), {"game", "hand", "sideboard_changes", "decisions"})
        self.assertEqual(detail["hand"], {"initial_7": ["Mountain"], "kept_post_bottom": ["Bolt"]})
        self.assertEqual(detail["sideboard_changes"], {"in": {"Graft": 1}, "out": {"Bolt": 1}})
        self.assertEqual(detail["decisions"], [{"id": 1, "decision": "priority", "rule_id": "burn.kill",
                                                "turn": 1, "observation": {"own_hand": ["Mountaintop"]}}])
        for private in ("1234987612", "Hidden Control Card", "private-control-rule", "opponent_hand", "request"):
            self.assertNotIn(private, body)

    def test_archive_replacement_refreshes_catalog_and_details(self):
        self.assertEqual(self.get("/api/games")[0], 200)
        self.assertEqual(self.get("/api/game?round=3&bot=burn&id=r3-c1-m1-g1")[0], 200)
        write_archive(self.path, 3, turns=12)
        new_detail = json.loads(self.get("/api/game?round=3&bot=burn&id=r3-c1-m1-g1")[2])
        self.assertEqual(new_detail["game"]["turns"], 12)
        self.assertEqual(json.loads(self.get("/api/games")[2])["games"][0]["turns"], 12)

    def test_tournament_compares_frozen_rulesets_and_reports_bo3_results(self):
        tuned = {"id": "hold", "title": "Hold removal", "priority": 10}
        extra = {"id": "finish", "title": "Finish the game"}
        initial = {
            "id": "burn", "version": "v1", "rules": [tuned, {"id": "old"}, {"id": "keep"}],
            "sideboard": [{"id": "control", "in": {"Skullcrack": 2}, "out": {"Bolt": 2}}],
            "profiles": [{"archetype": "control", "when": {"opponent_has_played": ["Island"]}}],
        }
        updated = {**initial, "version": "v2", "rules": [{"id": "keep"}, {**tuned, "priority": 20}, extra],
                   "sideboard": [], "profiles": [*initial["profiles"], {"id": "combo"}]}
        for number, ruleset in ((1, initial), (2, updated), (3, updated)):
            path = self.path / f"round-{number}.json"
            record = json.loads(path.read_text())
            record.update(status="closed", rulesets={"burn": ruleset}, settings={"base_policy": "playmat-rust-quick"})
            record["confrontations"][0]["score"] = {
                "wins": [3, 1], "draws": 1, "completed": 5, "expected": 5,
                "percentages": [70.0, 30.0], "winner": 0, "status": "complete",
            }
            path.write_text(json.dumps(record))

        status, _, body = self.get("/api/tournament")
        self.assertEqual(status, 200)
        summary = json.loads(body)
        self.assertEqual(summary["base_policy"], "playmat-rust-quick")
        rounds = summary["rounds"]
        self.assertEqual([row["round"] for row in rounds], [1, 2, 3])
        first, second, final = [row["bots"][0] for row in rounds]
        self.assertIsNone(first["previous_version"])
        self.assertEqual(second["previous_version"], "v1")
        self.assertEqual(second["ruleset"], updated)
        self.assertEqual(second["delta"]["rules"], {
            "added": [extra], "removed": [{"id": "old"}],
            "changed": [{"before": tuned, "after": {**tuned, "priority": 20}}], "reordered": True,
        })
        self.assertEqual(second["delta"]["sideboard"]["removed"], initial["sideboard"])
        self.assertEqual(second["delta"]["profiles"]["added"], [{"id": "combo"}])
        self.assertEqual(final["previous_version"], "v2")
        for diff in final["delta"].values():
            self.assertEqual(diff, {"added": [], "removed": [], "changed": [], "reordered": False})
        self.assertEqual(rounds[2]["confrontations"], [{
            "bots": ["burn", "uw"], "wins": [3, 1], "draws": 1, "completed": 5,
            "expected": 5, "percentages": [70.0, 30.0], "winner": "burn",
        }])
        self.assertNotIn("1234987612", body)
        self.assertNotIn("Hidden Control Card", body)

    def test_tournament_skips_open_rounds_and_reuses_refreshed_catalog(self):
        _, _, body = self.get("/api/tournament")
        self.assertEqual([row["round"] for row in json.loads(body)["rounds"]], [1, 3])
        write_archive(self.path, 2, status="closed", turns=4)
        self.assertEqual([row["round"] for row in json.loads(self.get("/api/tournament")[2])["rounds"]], [1, 2, 3])
        self.assertEqual(len(json.loads(self.get("/api/games")[2])["games"]), 6)

    def test_sol_league_ac_005_group_order_changes_are_visible(self):
        initial = {"dual-lands": ["Brushland", "Temple Garden"], "retired": ["Plains"]}
        revised = {"dual-lands": ["Temple Garden", "Brushland"], "basics": ["Forest"]}
        for number, groups in ((1, initial), (3, revised)):
            path = self.path / f"round-{number}.json"
            record = json.loads(path.read_text())
            record.update(rulesets={"burn": {**RULESETS[0], "card_groups": groups}})
            path.write_text(json.dumps(record))
        status, _, body = self.get("/api/tournament")
        self.assertEqual(status, 200)
        changes = json.loads(body)["rounds"][-1]["bots"][0]["delta"]["card_groups"]
        self.assertEqual(changes, {
            "added": [{"id": "basics", "cards": ["Forest"]}],
            "removed": [{"id": "retired", "cards": ["Plains"]}],
            "changed": [{"before": {"id": "dual-lands", "cards": initial["dual-lands"]},
                         "after": {"id": "dual-lands", "cards": revised["dual-lands"]}}],
            "reordered": False,
        })

    def test_native_replay_passes_closed_game_and_pagination_to_reconstructor(self):
        class ExampleReplay:
            def page(self, revision, bots, match, game, bot, start, limit):
                return {"info": {"gameId": game["id"], "viewerName": bot}, "start": start, "total": 3, "events": []}

            def evaluator_page(self, revision, bots, match, game, start, limit, *, base_policy=None):
                return {"info": {"gameId": game["id"], "mode": "evaluator", "bots": bots},
                        "start": start, "total": 3, "events": []}

            def export(self, revision, bots, match, game, *, base_policy=None):
                return b"legacy replay"

        local = create_server(self.path, port=0, assets_dir=self.assets, native_replay=ExampleReplay())
        thread = Thread(target=local.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            with closing(HTTPConnection("127.0.0.1", local.server_port, timeout=3)) as conn:
                conn.request("GET", "/api/native-replay?round=3&bot=uw&id=r3-c1-m1-g1&start=1&limit=1")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.load(response)["start"], 1)
                conn.request("GET", "/api/native-replay?round=3&id=r3-c1-m1-g1&start=2&limit=1")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                page = json.load(response)
                self.assertEqual((page["info"]["mode"], page["info"]["bots"], page["start"]),
                                 ("evaluator", ["burn", "uw"], 2))
                conn.request("GET", "/api/native-replay?round=3&bot=wrong&id=r3-c1-m1-g1")
                response = conn.getresponse()
                self.assertEqual(response.status, 404)
                response.read()
                conn.request("GET", "/api/native-replay?round=3&bot=uw&id=r3-c1-m1-g1&limit=0")
                response = conn.getresponse()
                self.assertEqual(response.status, 400)
                response.read()
                conn.request("GET", "/api/native-replay/export?round=3&id=r3-c1-m1-g1")
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.read(), b"legacy replay")
        finally:
            local.shutdown()
            thread.join(2)
            local.server_close()

    def test_saved_replay_is_served_per_seat_as_evaluator_and_as_download(self):
        stored = write_saved_replay(self.path)
        path = "/api/native-replay?round=3&id=r3-c1-m1-g1"
        status, _, body = self.get(f"{path}&bot=burn")
        self.assertEqual(status, 200)
        seat = json.loads(body)
        self.assertEqual(seat["info"]["viewerName"], "burn")
        self.assertEqual(seat["events"][0]["view"]["myHand"], {"card-a": "Bolt"})
        self.assertNotIn("Hidden Control Card", body)

        status, _, body = self.get(path)
        self.assertEqual(status, 200)
        evaluation = json.loads(body)
        self.assertEqual(evaluation["info"]["perspective"], "evaluator")
        self.assertEqual(evaluation["events"][0]["view"]["watchedHands"]["uw"], {"card-b": "Hidden Control Card"})

        status, headers, data = self.get("/api/native-replay/export?round=3&id=r3-c1-m1-g1", binary=True)
        self.assertEqual(status, 200)
        self.assertEqual(data, stored.read_bytes())
        self.assertIn("r3-c1-m1-g1.playmat-replay.zip", headers["Content-Disposition"])
        self.assertEqual(self.reconstruction_attempts, [])

    def test_saved_replay_rejects_corrupt_archive_or_mismatched_metadata_or_rules(self):
        page = "/api/native-replay?round=3&id=r3-c1-m1-g1"
        download = "/api/native-replay/export?round=3&id=r3-c1-m1-g1"
        for change in ({"turns": 80}, {"bots": ["uw", "burn"]}, {"winner": "uw"},
                       {"expected_rulesets": [{"id": "burn", "bot": "burn", "version": "other"}, RULESETS[1]]}):
            with self.subTest(change=change):
                write_saved_replay(self.path, **change)
                for endpoint in (page, download):
                    status, headers, _ = self.get(endpoint, binary=True)
                    self.assertEqual(status, 400)
                    self.assertNotIn("Content-Disposition", headers)
        stored = write_saved_replay(self.path)
        stored.write_bytes(b"corrupt replay")
        self.assertEqual(self.get(page)[0], 400)
        self.assertEqual(self.get(download)[0], 400)
        self.assertEqual(self.reconstruction_attempts, [])

    def test_saved_replay_enforces_round_seat_and_safe_archive_ids(self):
        stored = write_saved_replay(self.path)
        write_saved_replay(self.path, 2)
        self.assertEqual(self.get("/api/native-replay?round=2&id=r2-c1-m1-g1")[0], 404)
        self.assertEqual(self.get("/api/native-replay?round=3&id=r3-c1-m1-g1&bot=outsider")[0], 404)
        self.assertEqual(self.get("/api/native-replay/export?round=1&id=r3-c1-m1-g1")[0], 404)

        round_path = self.path / "round-3.json"
        archive = json.loads(round_path.read_text())
        archive["confrontations"][0]["matches"][0]["games"][0]["id"] = "../external"
        round_path.write_text(json.dumps(archive))
        stored.rename(self.path / "external.playmat-replay.zip")
        self.assertEqual(self.get("/api/native-replay/export?round=3&id=..%2Fexternal")[0], 400)
        self.assertEqual(self.reconstruction_attempts, [])

    def test_saved_replay_does_not_follow_symlink(self):
        stored = write_saved_replay(self.path)
        copy = self.path / "outside.playmat-replay.zip"
        stored.rename(copy)
        stored.symlink_to(copy)
        self.assertEqual(self.get("/api/native-replay?round=3&id=r3-c1-m1-g1")[0], 400)
        self.assertEqual(self.reconstruction_attempts, [])

    def test_only_local_host_and_explicit_routes_are_served(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        status, headers, body = self.get("/")
        self.assertEqual((status, body), (200, "index.html"))
        self.assertEqual(self.get("/?round=3&id=r3-c1-m1-g1&bot=uw&decision=71")[0], 200)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.get("/viewer.js")[0], 200)
        for path in ("/round-3.json", "/assets/", "/extra.json", "/%2e%2e/round-3.json"):
            self.assertEqual(self.get(path)[0], 404)
        self.assertEqual(self.get("/api/games", Host="external.example")[0], 403)
        self.assertEqual(self.get("/api/game?round=2&bot=burn&id=r2-c1-m1-g1")[0], 404)
        self.assertEqual(self.get("/api/game?round=3&bot=outsider&id=r3-c1-m1-g1")[0], 404)
        self.assertEqual(self.get("/api/game?round=3&bot=burn&bot=uw&id=r3-c1-m1-g1")[0], 400)


if __name__ == "__main__":
    unittest.main()
