"""Local MCP tools for a Solving MTG tournament."""

import json
from dataclasses import dataclass

from .engine import EnginePool
from .league_evidence import CARD_EXPOSURES
from .tournament import game_request_from_archive
from . import tournament_feedback

PROTOCOL = "2025-11-25"


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    properties: dict
    required: tuple = ()

    def schema(self):
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": {
                "type": "object", "properties": self.properties,
                "required": list(self.required), "additionalProperties": False,
            },
        }


ROUND = {"type": "integer", "minimum": 1}
BOT = {"type": "string"}
OBJECT = {"type": "object"}
STRING = {"type": "string"}
INTEGER = {"type": "integer"}
ARRAY = {"type": "array"}
ROUND_BOT = {"round_number": ROUND, "bot_id": BOT}
TRACE_SCOPE = {**ROUND_BOT, "training_id": {"type": "string",
                                          "description": "Select a training batch instead of a round_number."}}
CARD_COUNTS = {"type": "object", "additionalProperties": {"type": "integer", "minimum": 1}}
FEEDBACK_CATEGORIES = {"enum": list(tournament_feedback.CATEGORIES)}
FEEDBACK_STATUSES = {"enum": list(tournament_feedback.STATUSES)}
FEEDBACK_EVIDENCE = {
    "type": "object", "additionalProperties": False,
    "properties": {"game_id": STRING, "decision_id": {"type": "integer", "minimum": 0},
                   "frame": {"type": "integer", "minimum": 0},
                   "tool_name": {**STRING, "description": "Include together with call_id for a tool receipt."},
                   "call_id": {**STRING, "description": "Include together with tool_name for a tool receipt."},
                   "rule_id": STRING},
}
FEEDBACK_TOOLS = {name: getattr(tournament_feedback, name) for name in (
    "report_tournament_feedback", "list_tournament_feedback", "review_tournament_feedback", "export_tournament_feedback",
)}
MULLIGAN_REQUIREMENT = {
    "type": "object", "additionalProperties": False, "required": ["cards"],
    "properties": {
        "cards": {"type": "array", "items": STRING, "minItems": 1,
                  "description": "Exact card names. Any physical copy of a card in this group counts."},
        "min_copies": {"type": "integer", "minimum": 0, "default": 1,
                       "description": "The inclusive lower bound. Zero requires max_copies."},
        "max_copies": {"type": "integer", "minimum": 0,
                       "description": "Optional inclusive upper bound for this group."},
    },
}
MULLIGAN_SIDEBOARD_PLAN = {
    "type": "object", "additionalProperties": False, "required": ["id", "in", "out"],
    "properties": {"id": STRING, "in": CARD_COUNTS, "out": CARD_COUNTS},
}
OWN_TURN = {**INTEGER, "minimum": 1, "maximum": 150, "description": "The assigned seat's own turn number."}
MANABASE_COUNTS = ("opening_lands", "lands_seen", "lands_drawn", "lands_played", "lands_entered_untapped")
MANABASE_FILTERS = {
    **OBJECT, "additionalProperties": False,
    "properties": {
        **{f"{metric}_{comparison}": {**INTEGER, "minimum": 0}
           for metric in MANABASE_COUNTS for comparison in ("at_least", "at_most")},
        **{field: {**ARRAY, "items": STRING, "minItems": 1}
           for field in ("seen_cards", "drawn_cards", "played_cards", "entered_untapped_cards")},
        "can_pay": {"type": "boolean", "description": "Filter games by whether the requested mana cost was covered."},
    },
}
MANABASE_QUERY = {
    "turn": OWN_TURN,
    "mana_cost": {**STRING, "description": "One fixed mana cost of up to 24 mana, e.g. {2}{B}, {B}{B}, or {1}{C}."},
    "mana_purpose": {"enum": ["unrestricted", "creature_spell", "land_ability"],
                     "description": "With a cost, permit mana restricted to this purpose. Defaults to unrestricted."},
    "mana_filters": MANABASE_FILTERS,
    "filters": {**OBJECT, "description": "Existing game filters, e.g. opponent_bot_id, sideboarded, or game_number."},
    "group_by": {**ARRAY, "items": STRING, "description": "Cohort dimensions, e.g. lands_drawn or opponent_bot_id."},
}
TOOLS = {
    tool.name: tool for tool in (
        Tool("tournament_status", "Read the public state and scoring of the local tournament.", {}),
        Tool("register_bot", "Create and register a local bot before round one starts.",
             {"bot_id": BOT, "name": STRING, "archetype": STRING, "deck": OBJECT},
             ("bot_id", "name", "archetype", "deck")),
        Tool("upload_tournament", "Publish a finished local tournament and its recorded replays in Playmat. "
             "Use dry_run to check the local export without signing in or publishing. "
             "Use results_only to omit replays and publish_strategy to share frozen decks, rulesets and card cohorts. "
             "Set PLAYMAT_UPLOAD_TOKEN outside the tool call to authorize publication.",
             {"server": STRING, "dry_run": {"type": "boolean"}, "results_only": {"type": "boolean"},
              "publish_strategy": {"type": "boolean"}}),
        Tool("report_tournament_feedback", "Record a friction as soon as you find it. Describe the expected and "
             "observed behavior and include the game/frame/decision, rule, or MCP tool/call IDs when available. "
             "This queue stays local. Use concise descriptions without hidden cards, credentials or raw logs.",
             {**TRACE_SCOPE, "category": FEEDBACK_CATEGORIES, "evidence": FEEDBACK_EVIDENCE,
              "reporter": {**STRING, "maxLength": 80}, "title": {**STRING, "maxLength": 120},
              "expected": {**STRING, "maxLength": 450}, "observed": {**STRING, "maxLength": 450}},
             ("reporter", "category", "title", "expected", "observed")),
        Tool("list_tournament_feedback", "Page local tournament findings while reviewing a round or a finished tournament. "
             "Pass next_cursor as cursor with the same filters. Inspect evidence before confirming a problem.",
             {**TRACE_SCOPE, "category": FEEDBACK_CATEGORIES, "status": FEEDBACK_STATUSES,
              "reporter": {**STRING, "maxLength": 80}, "feedback_id": STRING,
              "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10},
              "cursor": STRING}),
        Tool("review_tournament_feedback", "Record a review with the reproduction, fix or rejection reason and a test or "
             "follow-up reference. Use expected_status to protect a concurrent review.",
             {"feedback_id": STRING, "reviewer": {**STRING, "maxLength": 80}, "status": FEEDBACK_STATUSES,
              "expected_status": FEEDBACK_STATUSES, "resolution": {**STRING, "maxLength": 450},
              "follow_up": {**STRING, "maxLength": 200}},
             ("feedback_id", "reviewer", "status", "resolution", "follow_up")),
        Tool("export_tournament_feedback", "Regenerate the private FEEDBACK.md index and each pilot's document. "
             "Run after the final independent reviews, then read every pilot's file and triage unresolved reports.", {}),
        Tool("validate_ruleset", "Check a draft against the Rust ruleset parser.",
             {"ruleset": OBJECT}, ("ruleset",)),
        Tool("submit_ruleset", "Stage an immutable ruleset and optionally a revised main and sideboard for the round.",
             {**ROUND_BOT, "ruleset": OBJECT, "deck": OBJECT}, ("round_number", "bot_id", "ruleset")),
        Tool("run_round", "Run or resume a staged round using the tournament's frozen replay setting.",
             {"round_number": ROUND, "workers": {"type": "integer", "minimum": 1, "maximum": 8}}, ("round_number",)),
        Tool("query_round", "Compute game or match cohorts in a closed round.",
             {**TRACE_SCOPE, "unit": {"enum": ["game", "match"]}, "filters": OBJECT,
              "group_by": ARRAY, "metrics": ARRAY}, ("bot_id",)),
        Tool("query_matches", "Measure mana-base consistency at an own-turn main phase in a closed round or training batch. "
             "Count lands seen, drawn, played or entering untapped, or evaluate a fixed mana cost at a recorded opportunity. "
             "Coverage separates missing or indeterminate evidence. Rates are descriptive.",
             {**TRACE_SCOPE, **MANABASE_QUERY, "view": {"enum": ["summary", "games"], "default": "summary"},
              "limit": {**INTEGER, "minimum": 1, "maximum": 50, "default": 20}, "cursor": STRING},
             ("bot_id", "turn")),
        Tool("find_games", "Find sampled or paginated games by seat in a closed round or training batch.",
             {**TRACE_SCOPE, "filters": OBJECT, "sample": STRING, "seed": INTEGER,
              "limit": INTEGER, "cursor": STRING}, ("bot_id",)),
        Tool("read_game", "Read one seat's opening hands and decision trace in a round or training batch.",
             {**TRACE_SCOPE, "game_id": STRING, "decision_id": INTEGER, "cursor": STRING, "limit": INTEGER},
             ("bot_id", "game_id")),
        Tool("run_training", "Simulate an isolated batch of BO3 matches between two registered bots with full traces. "
             "Reuse the ordered bots, seed and match count for paired comparisons with revised rulesets or decks.",
             {"bots": {"type": "array", "items": BOT, "minItems": 2, "maxItems": 2},
              "rulesets": {"type": "object", "additionalProperties": OBJECT},
              "decks": {"type": "object", "additionalProperties": OBJECT,
                        "description": "Optional complete main and sideboard override keyed by bot ID."},
              "round_number": {**ROUND, "description": "Use this frozen or upcoming round's deck revisions as the baseline."},
              "matches": {"type": "integer", "minimum": 1, "maximum": 100}, "seed": INTEGER,
              "workers": {"type": "integer", "minimum": 1, "maximum": 8}},
             ("bots", "rulesets", "matches", "seed")),
        Tool("compare_training", "Compare two paired training batches with identical seeds and an unchanged rival. "
             "Vary one rule or card slot to isolate its effect.",
             {"baseline_id": STRING, "candidate_id": STRING, "bot_id": BOT}, ("baseline_id", "candidate_id", "bot_id")),
        Tool("run_manabase_trial", "Compare a candidate deck against your frozen deck with identical rulesets and "
             "paired seeds, using each chosen rival's frozen deck and ruleset. Returns BO3 outcomes and mana "
             "coverage per arm. Omit opponents to test the whole roster. Never stages or starts an official round.",
             {**ROUND_BOT, "candidate_deck": OBJECT, "seed": INTEGER,
              "workers": {**INTEGER, "minimum": 1, "maximum": 8},
              "matches_per_opponent": {**INTEGER, "minimum": 1, "maximum": 100, "default": 4},
              "opponents": {**ARRAY, "minItems": 1, "items": {**OBJECT, "required": ["bot_id", "matches"],
                  "additionalProperties": False, "properties": {"bot_id": BOT,
                      "matches": {**INTEGER, "minimum": 1, "maximum": 100}}}},
              "query": {**OBJECT, "required": ["turn"], "additionalProperties": False,
                        "properties": {**MANABASE_QUERY, "limit": {**INTEGER, "minimum": 1, "maximum": 50}}}},
             ("bot_id", "round_number", "candidate_deck", "seed", "query")),
        Tool("rule_stats", "Count chosen rules, option exclusions and sideboard plans in a round or training batch. "
             "Cohort win rates are descriptive associations.",
             {**TRACE_SCOPE, "filters": OBJECT}, ("bot_id",)),
        Tool("find_rule_activations", "Find game and decision IDs where a rule chose a response, excluded an option, "
             "or a sideboard plan applied. Use read_game with the same scope to inspect the decision.",
             {**TRACE_SCOPE, "rule_id": STRING, "kind": {"enum": ["chosen", "excluded", "sideboard"]},
              "filters": OBJECT, "limit": INTEGER, "cursor": STRING}, ("bot_id",)),
        Tool("decision_stats", "Rank discretionary decision families, or compare the observed game outcomes of choices "
             "that were all offered at the same prompt. Rankings and outcome associations are descriptive.",
             {**TRACE_SCOPE, "filters": OBJECT, "decision": STRING, "step": STRING, "source_card": STRING,
              "opponent_card": {**STRING, "description": "Require this exact public card on the opponent's battlefield."},
              "your_turn": {"type": "boolean"},
              "choice_reason": {"enum": ["ward", "spell_cost", "effect"]},
              "cost_kind": {**STRING, "description": "Require this offered resource cost, such as discard or sacrifice."},
              "revolt": {"type": "boolean", "description": "Require the recorded revolt flag for the acting seat."},
              "choices": {"type": "array", "minItems": 2, "maxItems": 4, "items": {
                  "type": "object", "required": ["label", "option"], "additionalProperties": False,
                  "properties": {"label": STRING, "option": OBJECT}}},
              "limit": {"type":"integer", "minimum":1, "maximum":50}}, ("bot_id",)),
        Tool("decision_matchup_stats", "Compare observed game win rates per matchup for each applied rule or "
             "fallback decision. Counts use unique games. Rates and differences are descriptive.",
             {**TRACE_SCOPE, "filters": OBJECT, "decision": STRING, "step": STRING, "rule_id": STRING,
              "choice_reason": {"enum": ["ward", "spell_cost", "effect"]}, "cost_kind": STRING,
              "source_card": STRING, "chosen_card": STRING, "min_games": {"type": "integer", "minimum": 1},
              "sort": {"enum": ["win_rate", "delta", "activations"]},
              "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
              "example_limit": {"type": "integer", "minimum": 0, "maximum": 3, "default": 1},
              "cursor": {**STRING, "description": "Pass next_cursor from the same report to read the next page."}},
             ("bot_id",)),
        Tool("sample_decision_evidence", "Sample distinct completed games or BO3 by outcome where this bot made "
             "the selected decision. Pass decision_row_id from decision_matchup_stats, or an exact applied rule_id. "
             "Each game has an anchor when the selected decision appears.",
             {**TRACE_SCOPE, "unit": {"enum": ["game", "match"]}, "outcome": {"enum": ["win", "loss", "draw"]},
              "seed": INTEGER, "count": {**INTEGER, "minimum": 1, "maximum": 3, "default": 2},
              "decision_row_id": STRING, "rule_id": STRING,
              "choice_reason": {"enum": ["ward", "spell_cost", "effect"]}, "cost_kind": STRING,
              "filters": {**OBJECT, "description": "Filter eligible anchor games. An outcome here refers to the "
                          "anchor game's result, even if the sample unit is a BO3 match."}},
             ("bot_id", "unit", "outcome", "seed")),
        Tool("card_winrate", "Compare observed game outcomes with and without a card by matchup, separating "
             "missing evidence. The exposure basis determines what was observed. Rates are descriptive.",
             {**TRACE_SCOPE, "filters": OBJECT, "card": STRING,
              "exposure": {"enum": list(CARD_EXPOSURES), "default": "kept_post_bottom"},
              "by_matchup": {"type": "boolean", "default": True},
              "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
              "example_limit": {"type": "integer", "minimum": 0, "maximum": 3, "default": 0}, "cursor": STRING},
             ("bot_id",)),
        Tool("compact_game_history", "Read one seat's decision history in self-contained pages, with a visible "
             "initial state and state_changes/state_removed per decision. Narrow by turn or prompt and use focused mode "
             "to omit automatic passes. Expand exact decision IDs with read_game. Reuse filters with next_cursor.",
             {**TRACE_SCOPE, "game_id": STRING, "cursor": STRING,
              "turn_min": {**INTEGER, "minimum": 0, "description": "Earliest recorded turn, inclusive."},
              "turn_max": {**INTEGER, "minimum": 0, "description": "Latest recorded turn, inclusive."},
              "decision": {**STRING, "description": "Exact prompt name, for example priority, mana, or target."},
              "mode": {"enum": ["full", "focused"], "default": "full",
                       "description": "Focused keeps choices with alternatives, explicit rules, and material actions."},
              "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 25},
              "option_limit": {"type": "integer", "minimum": 0, "maximum": 12, "default": 5}},
             ("bot_id", "game_id")),
        Tool("read_game_batch", "Read exact positions or the first focused history page for several games from "
             "this bot's seat. Use each game's cursor to continue its history.",
             {**TRACE_SCOPE, "games": {**ARRAY, "minItems": 1, "maxItems": 9, "items": {
                  **OBJECT, "required": ["game_id"], "additionalProperties": False,
                  "properties": {"game_id": STRING, "decision_id": {**INTEGER, "minimum": 0},
                                 "turn_min": {**INTEGER, "minimum": 0}, "turn_max": {**INTEGER, "minimum": 0}}}},
              "limit": {**INTEGER, "minimum": 1, "maximum": 9, "default": 3},
              "decision_limit": {**INTEGER, "minimum": 1, "maximum": 8, "default": 4},
              "option_limit": {**INTEGER, "minimum": 0, "maximum": 12, "default": 4}, "cursor": STRING},
             ("bot_id", "games")),
        Tool("sample_judge_matches", "Pick two completed BO3 wins and two losses per requested bot, without "
             "replacement, using an explicit repeatable seed. Reports shortfalls when fewer were eligible.",
             {**TRACE_SCOPE, "seed": INTEGER, "filters": OBJECT}, ("bot_id", "seed")),
        Tool("mulligan_lab", "Calculate exact opening-hand, London mulligan and natural-draw probabilities before and "
             "after sideboard. All requirement groups must hold, and a card can satisfy multiple overlapping groups. "
             "Draws from spells or abilities are excluded. The calculation opens no games and uses no random samples.",
             {**ROUND_BOT,
              "opponent_bot_id": {**BOT, "description": "Use with round_number for published sideboard plans in this matchup."},
              "requirements": {"type": "array", "items": MULLIGAN_REQUIREMENT, "minItems": 1, "maxItems": 3},
              "turns": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 12},
                        "maxItems": 12, "description": "The pilot's own turns after the normal draw. Use [] for hands only."},
              "max_mulligans": {"type": "integer", "minimum": 0, "maximum": 6, "default": 2},
              "sideboard_plans": {"type": "array", "items": MULLIGAN_SIDEBOARD_PLAN, "maxItems": 8,
                                  "description": "Draft in/out plans tested independently against the registered main and sideboard."}},
             ("bot_id", "requirements")),
        Tool("compare_lines", "Replay a saved game with different legal answers and the original random seed. "
             "Select exactly one closed round_number or training_id. Optionally include the next projected decisions for this seat.",
             {**TRACE_SCOPE, "game_id": STRING, "decision_id": INTEGER,
              "followup": {"type": "integer", "minimum": 0, "maximum": 3},
              "followup_step": {"type": "string", "maxLength": 40},
              "alternatives": {"type": "array", "items": OBJECT, "minItems": 1, "maxItems": 4}},
             ("bot_id", "game_id", "decision_id", "alternatives")),
        Tool("run_trial", "Compare a candidate and a saved ruleset against the same opponent.",
             {**ROUND_BOT, "candidate": OBJECT, "matches_per_arm": INTEGER, "seed": INTEGER},
             ("round_number", "bot_id", "candidate", "matches_per_arm", "seed")),
    )
}


class Server:
    def __init__(self, tournament, engine_factory, *, archived_engine_factory=None):
        self.tournament = tournament
        self.engine_factory = engine_factory
        self.archived_engine_factory = archived_engine_factory
        self.initialized = False

    def dispatch(self, message):
        rpc = {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None}
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return _error(rpc, -32600, "Invalid Request")
        method = message["method"]
        if "id" not in message:
            return None
        if method == "initialize":
            self.initialized = True
            return {**rpc, "result": {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                                      "serverInfo": {"name": "solving-mtg", "version": "0.1.0"}}}
        if method == "ping":
            return {**rpc, "result": {}}
        if not self.initialized:
            return _error(rpc, -32002, "Server not initialized")
        if method == "tools/list":
            return {**rpc, "result": {"tools": [tool.schema() for tool in TOOLS.values()]}}
        if method != "tools/call":
            return _error(rpc, -32601, "Method not found")
        params = message.get("params", {})
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _error(rpc, -32602, "Invalid params")
        try:
            value = self.call(params["name"], params.get("arguments", {}))
        except (ValueError, TypeError, KeyError, OSError) as error:
            return {**rpc, "result": {"isError": True, "content": [{"type": "text", "text": str(error)}]}}
        return {**rpc, "result": {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                                  "structuredContent": value}}

    def call(self, name, arguments):
        tool = TOOLS.get(name)
        if tool is None:
            raise ValueError("Herramienta desconocida")
        if not isinstance(arguments, dict):
            raise ValueError("arguments debe ser un objeto")
        missing = set(tool.required) - arguments.keys()
        unknown = arguments.keys() - tool.properties.keys()
        if missing or unknown:
            raise ValueError(f"Campos faltantes {sorted(missing)} o desconocidos {sorted(unknown)}")
        if name == "tournament_status":
            data = self.tournament.snapshot()
            return {**{key: value for key, value in data.items() if key not in ("decks", "rounds")},
                    "rounds": [_public_round(item) for item in data.get("rounds", [])]}
        if name == "validate_ruleset":
            with self.engine_factory() as engine:
                return engine({"validate_ruleset": arguments["ruleset"]})
        if name == "register_bot":
            self.validate_deck(arguments["deck"])
            return self.tournament.register_bot(**arguments)
        if name == "upload_tournament":
            from .upload import upload_tournament
            return upload_tournament(self.tournament, **arguments)
        if name in FEEDBACK_TOOLS:
            return FEEDBACK_TOOLS[name](self.tournament.path, **arguments)
        if name == "submit_ruleset":
            if "deck" in arguments:
                self.validate_deck(arguments["deck"])
            result = self.tournament.publish_ruleset(**arguments)
            return _public_round(result) if "confrontations" in result else result
        if name == "run_round":
            with EnginePool(self.engine_factory) as engine:
                result = self.tournament.run_round(arguments["round_number"], engine, engine_version=engine.version(),
                                                   workers=arguments.get("workers", 1))
            return _public_round(result)
        if name == "compare_lines":
            return self.compare_lines(**arguments)
        if name == "run_trial":
            from .trials import run_trial
            return run_trial(self.tournament, self.engine_factory,
                             archived_engine_factory=self.archived_engine_factory, **arguments)
        if name == "mulligan_lab":
            from .mulligan_lab import mulligan_lab
            return mulligan_lab(self.tournament, **arguments)
        if name == "run_training":
            from .training import run_training
            archived = (lambda revision: EnginePool(lambda: self.archived_engine_factory(revision=revision))) \
                if self.archived_engine_factory is not None else None
            return run_training(self.tournament, lambda: EnginePool(self.engine_factory),
                                archived_engine_factory=archived, **arguments)
        if name == "compare_training":
            from .training import compare_training
            return compare_training(self.tournament, **arguments)
        if name == "run_manabase_trial":
            from .mana_trial import run_manabase_trial
            archived = (lambda revision: EnginePool(lambda: self.archived_engine_factory(revision=revision))) \
                if self.archived_engine_factory is not None else None
            return run_manabase_trial(self.tournament, lambda: EnginePool(self.engine_factory),
                                      archived_engine_factory=archived, **arguments)
        archive, filters = self.trace_scope(arguments)
        if name == "query_matches":
            from .mana_analytics import query_matches
            return query_matches(archive, **filters)
        if name == "decision_stats":
            from .decision_analytics import decision_stats
            return decision_stats(archive, **filters)
        if name in {"decision_matchup_stats", "sample_decision_evidence"}:
            from . import decision_analytics
            return getattr(decision_analytics, name)(archive, **filters)
        if name in {"card_winrate", "compact_game_history", "sample_judge_matches", "read_game_batch"}:
            from . import league_evidence
            return getattr(league_evidence, name)(archive, **filters)
        if name in {"rule_stats", "find_rule_activations"}:
            from . import rule_analytics
            return getattr(rule_analytics, name)(archive, **filters)
        from . import analytics
        return getattr(analytics, name)(archive, **filters)

    def validate_deck(self, deck):
        engine = self.engine_factory()
        pinned = self.tournament.engine_version()
        if pinned != "unversioned" and engine.version() != pinned:
            raise ValueError("La validación del bot requiere el mismo binario que fijó el torneo local")
        with engine:
            outcome = engine({"validate_deck": deck})
        if outcome.get("valid") is not True:
            raise ValueError(outcome.get("error") or "El motor rechazó la lista del bot")

    def trace_scope(self, arguments):
        filters = dict(arguments)
        training_id = filters.pop("training_id", None)
        round_number = filters.pop("round_number", None)
        if (training_id is None) == (round_number is None):
            raise ValueError("select exactly one of round_number and training_id")
        if training_id is not None:
            from .training import read_training
            return read_training(self.tournament, training_id), filters
        return self.tournament.read_round(round_number), filters

    def compare_lines(self, *, bot_id, game_id, decision_id, alternatives, round_number=None, training_id=None,
                      followup=0, followup_step=None):
        if type(followup) is not int or not 0 <= followup <= 3:
            raise ValueError("followup must be between 0 and 3 decisions")
        if followup_step is not None and (not followup or not isinstance(followup_step, str)
                                          or not 1 <= len(followup_step) <= 40):
            raise ValueError("Use followup_step with a positive followup count")
        if not isinstance(alternatives, list) or not 1 <= len(alternatives) <= 4 or not all(isinstance(a, dict) for a in alternatives):
            raise ValueError("Envía entre una y cuatro alternativas de tipo objeto")
        archive, _ = self.trace_scope({key: value for key, value in
                                       (("round_number", round_number), ("training_id", training_id)) if value is not None})
        request = game_request_from_archive(archive, game_id, bot_id, decision_id)
        engine_version = archive["settings"]["engine_version"]
        del archive
        engine_for_archive = (self.engine_factory() if self.archived_engine_factory is None
                              else self.archived_engine_factory(revision=engine_version))
        with engine_for_archive as engine:
            if engine_version != engine.version():
                scope = "el entrenamiento" if training_id is not None else "la ronda"
                raise ValueError(f"La reconstrucción requiere el mismo binario que jugó {scope}")
            if followup:
                request = {**request, "trace": True}
            original = engine(request)
            seat = next((item.get("seat") for item in original.get("decisions", ())
                         if item.get("id") == decision_id), None) if followup else None
            compare = [_outcome(original)]
            if followup:
                compare[0]["followup"] = _branch_followup(original, seat, decision_id, followup, followup_step)
            for choice in alternatives:
                result = engine({**request, "override": {"decision_id": decision_id, "then": choice}})
                applied = result.get("override_applied", False)
                evidence = {"choice": choice, "applied": applied, **_outcome(result)}
                if followup:
                    evidence["followup"] = _branch_followup(result, seat, decision_id, followup, followup_step) if applied else []
                compare.append(evidence)
        return {"mode": "retrospective_original_seed", "game_id": game_id, "decision_id": decision_id,
                "original": compare[0], "alternatives": compare[1:]}


def _branch_followup(result, seat, anchor, count, step):
    from .analytics import _decision

    if type(seat) is not int:
        return []
    records = [row for row in result.get("decisions", ()) if row.get("seat") == seat
               and type(row.get("id")) is int and row["id"] > anchor
               and (step is None or row.get("step") == step)][:count]
    for index, raw in enumerate(records):
        projected = _decision(raw)
        projected.pop("options", None)
        if view := projected.get("observation"):
            for field in ("battlefield", "stack"):
                if isinstance(view.get(field), list) and len(view[field]) > 8:
                    view[field + "_omitted"] = len(view[field]) - 8
                    view[field] = view[field][:8]
            for field in ("graveyard", "seen_opponent", "revealed_opponent"):
                view.pop(field, None)
        records[index] = projected
    return records


def _outcome(result):
    return {key: result.get(key) for key in ("status", "winner", "turns")}


def _public_round(round_data):
    summary = {key: round_data[key] for key in ("round", "stage", "status") if key in round_data}
    summary["ruleset_versions"] = {bot: ruleset["version"] for bot, ruleset in round_data["rulesets"].items()}
    summary["confrontations"] = [
        {"bots": item["bots"], "score": item["score"]} for item in round_data["confrontations"]
    ]
    return summary


def _error(rpc, code, message):
    return {**rpc, "error": {"code": code, "message": message}}


def serve(server, incoming, outgoing):
    for line in incoming:
        try:
            message = json.loads(line)
        except ValueError:
            response = _error({"jsonrpc": "2.0", "id": None}, -32700, "Parse error")
        else:
            response = server.dispatch(message)
        if response is not None:
            outgoing.write(json.dumps(response, ensure_ascii=False, allow_nan=False) + "\n")
            outgoing.flush()
