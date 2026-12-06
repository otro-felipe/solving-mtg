"""A fixed-seat analysis MCP for one isolated author or judge session."""

import argparse
from dataclasses import dataclass
from functools import partial
import json
from pathlib import Path
import sys

from .analytics import _game_projection, _page, _read_game_page
from .league_engine import select_engine
from .league_signals import ACTION_SIGNAL_KINDS, scan_action_signals
from .league_evidence import RESULT_BYTES, _compact_game_page, read_game_batch
from .mcp import Server, TOOLS, Tool, serve
from .mulligan_lab import mulligan_lab
from .rule_analytics import _source_fields
from .tournament import Tournament
from .tournament_feedback import list_tournament_feedback
from .training import read_training


SESSION_TOOLS = (
    'card_winrate', 'compact_game_history', 'decision_matchup_stats', 'decision_stats', 'rule_stats',
    'find_rule_activations', 'read_game', 'read_frozen_ruleset', 'mulligan_lab', 'report_tournament_feedback',
    'read_game_batch', 'sample_decision_evidence', 'query_matches', 'action_signals', 'compare_lines', 'read_action_episode',
)
AUTHOR_TOOLS = (*SESSION_TOOLS, 'run_manabase_trial', 'list_tournament_feedback')
OPENING_AUTHOR_TOOLS = ('report_tournament_feedback', 'list_tournament_feedback')
TRAINING_EVIDENCE_TOOLS = {'query_matches', 'read_game', 'compact_game_history', 'read_game_batch'}
FIXED_FIELDS = {'bot_id', 'round_number', 'training_id', 'reporter', 'sideboard_plans'}
PAGE_SIZE = {
    'card_winrate': (10, 25), 'compact_game_history': (12, 25), 'decision_matchup_stats': (10, 25),
    'decision_stats': (10, 25), 'rule_stats': (12, 25), 'find_rule_activations': (10, 25), 'read_game': (3, 8),
    'read_frozen_ruleset': (10, 25),
    'query_matches': (10, 25), 'action_signals': (3, 6),
    'list_tournament_feedback': (5, 8),
}
REQUEST_BYTES = 16_384


@dataclass(frozen=True)
class SessionScope:
    run: Path
    bot: str
    round_number: int
    reporter: str
    opponent_bot_id: str | None = None
    feedback_only: bool = False

    @property
    def is_author(self):
        return self.reporter == f'author:{self.bot}' and self.opponent_bot_id is None

    @property
    def tools(self):
        if self.feedback_only:
            return OPENING_AUTHOR_TOOLS
        return AUTHOR_TOOLS if self.is_author else SESSION_TOOLS

    def cli_args(self):
        args = ['--run', str(self.run.resolve()), '--bot', self.bot, '--round', str(self.round_number),
                '--reporter', self.reporter]
        if self.opponent_bot_id is not None:
            args.extend(['--opponent', self.opponent_bot_id])
        if self.feedback_only:
            args.append('--feedback-only')
        return args


def _tool(name, *, author_session=False):
    if name == 'read_frozen_ruleset':
        base = Tool(name, 'Read exact rule definitions from your assigned snapshot. Look up a rule_id, or browse with a cursor.',
                    {'rule_id': {'type': 'string'}, 'group_name': {'type': 'string'}, 'cursor': {'type': 'string'}})
    elif name == 'read_action_episode':
        base = Tool(name, 'Read a bounded list of exact decision IDs from one action episode. '
                    'Use the witness episode_decision_ids rather than guessing adjacent IDs.',
                    {'game_id': {'type': 'string'},
                     'decision_ids': {'type': 'array', 'items': {'type': 'integer', 'minimum': 1},
                                      'minItems': 1, 'maxItems': 12}}, ('game_id', 'decision_ids'))
    elif name == 'action_signals':
        base = Tool(name, 'Find grouped incidents in all available traces for your assigned seat. '
                    'Open the witness and control episodes with read_game_batch. Counts represent signals, not verdicts.',
                    {'kind': {'type': 'string', 'enum': list(ACTION_SIGNAL_KINDS)},
                     'opponent_bot_id': {'type': 'string'}, 'cursor': {'type': 'string'},
                     'game_id': {'type': 'string'},
                     'outcome': {'type': 'string', 'enum': ['win', 'loss', 'draw', 'incomplete']}})
    else:
        base = TOOLS[name]
    properties = {key: schema for key, schema in base.properties.items() if key not in FIXED_FIELDS}
    description = base.description.replace(' or training batch', '')
    if name == 'list_tournament_feedback':
        description = 'Read your own earlier reports and their review status. Pass next_cursor with the same filters.'
    if author_session and name in TRAINING_EVIDENCE_TOOLS:
        properties['training_id'] = {**base.properties['training_id'],
                                     'description': 'Use a closed training batch for this bot and assigned round.'}
    if name in PAGE_SIZE:
        default, maximum = PAGE_SIZE[name]
        properties['limit'] = {'type': 'integer', 'minimum': 1, 'maximum': maximum, 'default': default}
    if name == 'rule_stats':
        properties['cursor'] = {'type': 'string', 'description': 'Use next_cursor with the same filters.'}
    if name == 'mulligan_lab':
        properties['opponent_bot_id'] = {'type': 'string', 'description': 'Include your frozen sideboard plan for this matchup.'}
    if name in {'read_game', 'compact_game_history'}:
        description += ' The response may contain fewer rows than limit to fit the byte budget. Follow next_cursor.'
    return Tool(name, description, properties, tuple(key for key in base.required if key not in FIXED_FIELDS))


class _FrozenDeckContext:
    def __init__(self, archive):
        self.archive = archive

    def settings(self):
        return self.archive['settings']

    def _round(self, number):
        if number != self.archive['round']:
            raise ValueError('Only the assigned closed round is available')
        return self.archive


class SessionServer(Server):
    def __init__(self, scope):
        tournament = Tournament(scope.run)
        engine = partial(select_engine, tournament)
        super().__init__(tournament, engine, archived_engine_factory=engine)
        self.scope = scope
        self.author_session = scope.is_author
        self.tools = scope.tools
        if scope.feedback_only:
            if (not self.author_session or scope.round_number != 1
                    or scope.bot not in tournament.settings()['decks']
                    or tournament._round(1)['status'] != 'draft'):
                raise ValueError('Opening feedback requires a registered author and a drafted first round')
            self.archive = None
            return
        self.archive = self.tournament.read_round(scope.round_number)
        if scope.bot not in self.archive['rulesets']:
            raise ValueError('The assigned bot did not play this round')
        if scope.opponent_bot_id is not None and not any(
            set(cross['bots']) == {scope.bot, scope.opponent_bot_id} for cross in self.archive['confrontations']
        ):
            raise ValueError('The assigned matchup did not play this round')
        self._recent_game = None

    def dispatch(self, message):
        reply = super().dispatch(message)
        if reply and 'result' in reply and message['method'] == 'tools/list':
            reply['result']['tools'] = [_tool(name, author_session=self.author_session).schema() for name in self.tools]
        return reply

    def trace_scope(self, arguments):
        filters = {key: value for key, value in arguments.items() if key != 'round_number'}
        if 'training_id' not in filters:
            return self.archive, filters
        if not self.author_session:
            raise ValueError('Training evidence is only available to the assigned author.')
        try:
            archive = read_training(self.tournament, filters.pop('training_id'))
        except (OSError, ValueError):
            raise ValueError('Training batch is unavailable for this session.') from None
        source_round = archive.get('source_round')
        if (type(source_round) is not int or source_round != self.scope.round_number
                or self.scope.bot not in archive.get('rulesets', {})
                or not any(self.scope.bot in cross['bots'] for cross in archive.get('confrontations', []))):
            raise ValueError('Training batch is unavailable for this session.')
        return archive, filters

    def call(self, name, arguments):
        if name not in self.tools:
            raise ValueError('This tool is outside the assigned session scope')
        if not isinstance(arguments, dict):
            raise ValueError('arguments must be an object')
        tool = _tool(name, author_session=self.author_session)
        if set(tool.required) - arguments.keys() or arguments.keys() - tool.properties.keys():
            raise ValueError('Use only the fields shown in this session tool schema. Bot and round are fixed.')
        args = {**arguments, 'bot_id': self.scope.bot, 'round_number': self.scope.round_number}
        if self.scope.opponent_bot_id is not None:
            self._apply_matchup(name, tool, args)
        if name in PAGE_SIZE:
            default, maximum = PAGE_SIZE[name]
            limit = args.setdefault('limit', default)
            if type(limit) is not int or not 1 <= limit <= maximum:
                raise ValueError(f'limit must be an integer from 1 to {maximum}')
        if name == 'read_frozen_ruleset':
            result = self._bounded_page(partial(self._frozen_rules_page, args), limit)
        elif name == 'read_action_episode':
            result = self._read_action_episode(args['game_id'], args['decision_ids'])
        elif name == 'action_signals':
            result = self._bounded_page(partial(scan_action_signals, self.archive,
                                               **{key: value for key, value in args.items()
                                                  if key not in {'round_number', 'limit'}}), limit)
        elif name == 'compare_lines':
            self._projected_game(args['game_id'])
            result = super().call(name, args)
        elif name == 'rule_stats':
            result = self._rule_page(args)
        elif name in {'read_game', 'compact_game_history'}:
            archive, scoped = self.trace_scope(args)
            game = self._projected_game(scoped.pop('game_id'), archive=archive)
            page_args = {key: value for key, value in scoped.items() if key not in {'bot_id', 'limit'}}
            read_page = (partial(_read_game_page, game, **page_args) if name == 'read_game'
                         else partial(_compact_game_page, game, _source_fields(archive), **page_args))
            result = self._bounded_page(read_page, limit)
        elif name == 'read_game_batch':
            archive, page_args = self.trace_scope(args)
            result = read_game_batch(archive, opponent_bot_id=self.scope.opponent_bot_id,
                                     project_game=partial(self._projected_game, archive=archive), **page_args)
            if training_id := archive.get('training_id'):
                for game in result['games']:
                    if continuation := game.get('continue_with'):
                        continuation['training_id'] = training_id
        elif name == 'mulligan_lab':
            if not args.get('opponent_bot_id'):
                args.pop('round_number')
            result = mulligan_lab(_FrozenDeckContext(self.archive), **args)
            result['round_number'] = self.scope.round_number
        elif name == 'report_tournament_feedback':
            result = self._report_feedback(args)
        elif name == 'list_tournament_feedback':
            through_round = args.pop('round_number')
            result = list_tournament_feedback(self.tournament.path, **args, reporter=self.scope.reporter,
                                              through_round=through_round)
        else:
            result = super().call(name, args)
        if len(json.dumps(result, ensure_ascii=False).encode()) > RESULT_BYTES:
            raise ValueError('Result exceeds this session’s response limit. Lower limit or add filters.')
        return result

    @staticmethod
    def _bounded_page(read_page, limit):
        while True:
            result = read_page(limit=limit)
            if len(json.dumps(result, ensure_ascii=False).encode()) <= RESULT_BYTES:
                return result
            if limit == 1:
                raise ValueError('One row exceeds this session’s response limit. For game history, use '
                                 'compact_game_history with a lower option_limit when available.')
            limit = max(1, limit // 2)

    def _read_action_episode(self, game_id, identifiers):
        if (not isinstance(identifiers, list) or not 1 <= len(identifiers) <= 12
                or any(type(identifier) is not int or identifier < 1 for identifier in identifiers)
                or len(set(identifiers)) != len(identifiers)):
            raise ValueError('Use from one to twelve distinct decision IDs from the assigned seat.')
        game = self._projected_game(game_id)
        selected = [record for record in game['decisions'] if record['id'] in identifiers]
        if len(selected) != len(identifiers):
            raise ValueError('One or more episode decisions were not recorded for this seat.')
        decisions = []
        for record in selected:
            view = record.get('observation', {})
            options = record.get('options', [])
            state = {key: view[key] for key in ('own_life', 'opponent_life', 'your_turn', 'source_card',
                                                   'remaining_mana_cost', 'own_mana_pool', 'choice_context')
                     if key in view}
            decisions.append({key: value for key, value in record.items() if key not in {'observation', 'options'}}
                             | {'observation': state, 'option_count': len(options),
                                'options': [{key: option[key] for key in ('id', 'type', 'card', 'player',
                                              'action_kind', 'index', 'value', 'spendable_mana') if key in option}
                                            for option in options[:8]]})
        return {**_source_fields(self.archive), 'game': game['game'], 'decisions': decisions}

    def _frozen_rules_page(self, args, *, limit):
        ruleset = self.archive['rulesets'][self.scope.bot]
        rules = ruleset.get('rules', [])
        rule_id, cursor = args.get('rule_id'), args.get('cursor')
        groups = ruleset.get('card_groups', {})
        if (name := args.get('group_name')) is not None:
            if not isinstance(name, str) or name not in groups or rule_id is not None or cursor is not None:
                raise ValueError('Use one known group_name without a rule or cursor')
            return {'round': self.scope.round_number, 'bot_id': self.scope.bot, 'card_groups': {name: groups[name]}}
        if rule_id is not None:
            if not isinstance(rule_id, str) or not rule_id.strip() or cursor is not None:
                raise ValueError('Use a nonempty rule_id without a cursor')
            rules = [rule for rule in rules if rule.get('id') == rule_id]
            if not rules:
                raise ValueError('rule_id was not defined in the assigned snapshot')
        snapshot = {key: ruleset[key] for key in ('id', 'version', 'archetype') if key in ruleset}
        scope = ['frozen_rules', self.scope.round_number, self.scope.bot, snapshot, rules]
        page, next_cursor = _page(rules, limit, cursor, scope)
        return {'round': self.scope.round_number, 'bot_id': self.scope.bot, 'snapshot': snapshot,
                'total_rules': len(ruleset.get('rules', [])), 'rules': page, 'next_cursor': next_cursor,
                **({'group_names': list(groups)} if groups else {})}

    def _projected_game(self, game_id, *, archive=None):
        if not isinstance(game_id, str) or not game_id:
            raise ValueError('game_id must be a nonempty string')
        archive = self.archive if archive is None else archive
        if (self._recent_game is None or self._recent_game['game']['id'] != game_id
                or self._recent_game.get('training_id') != archive.get('training_id')):
            self._recent_game = None
            projection = _game_projection(archive, bot_id=self.scope.bot, game_id=game_id,
                                          opponent_bot_id=self.scope.opponent_bot_id)
            self._recent_game = {**projection, **_source_fields(archive)}
        return self._recent_game

    def _apply_matchup(self, name, tool, args):
        opponent = self.scope.opponent_bot_id
        if name in {'mulligan_lab', 'action_signals'}:
            if args.get('opponent_bot_id', opponent) != opponent:
                raise ValueError('This session only has access to the assigned matchup')
            args['opponent_bot_id'] = opponent
        elif 'filters' in tool.properties:
            filters = args.get('filters')
            filters = {} if filters is None else filters
            if not isinstance(filters, dict):
                raise ValueError('filters must be an object')
            if filters.get('opponent_bot_id', opponent) != opponent:
                raise ValueError('This session only has access to the assigned matchup')
            args['filters'] = {**filters, 'opponent_bot_id': opponent}

    def _rule_page(self, args):
        cursor = args.pop('cursor', None)
        limit = args.pop('limit')
        result = super().call('rule_stats', args)
        categories = ('rules', 'sideboard_plans')
        rows = [(group, row) for group in categories for row in result[group]]
        page, next_cursor = _page(rows, limit, cursor, ['rule_stats', args, rows])
        result.update({group: [row for key, row in page if key == group] for group in categories})
        return {**result, 'total_rows': len(rows), 'next_cursor': next_cursor}

    def _report_feedback(self, args):
        evidence = args.get('evidence', {})
        if not isinstance(evidence, dict):
            raise ValueError('evidence must be an object')
        if game_id := evidence.get('game_id'):
            if self.scope.feedback_only:
                raise ValueError('Opening author feedback cannot reference unplayed games')
            _read_game_page(self._projected_game(game_id), decision_id=evidence.get('decision_id'), limit=1)
        return super().call('report_tournament_feedback', {**args, 'reporter': self.scope.reporter})


def _bounded_lines(incoming):
    while line := incoming.readline(REQUEST_BYTES + 1):
        if len(line) > REQUEST_BYTES:
            while line and not line.endswith(b'\n'):
                line = incoming.readline(REQUEST_BYTES + 1)
            yield ''  # Reuse the MCP parser error and keep the next request aligned.
            continue
        try:
            yield line.decode()
        except UnicodeDecodeError:
            yield ''


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--bot', required=True)
    parser.add_argument('--round', type=int, required=True)
    parser.add_argument('--reporter', required=True)
    parser.add_argument('--opponent')
    parser.add_argument('--feedback-only', action='store_true')
    args = parser.parse_args()
    try:
        server = SessionServer(SessionScope(
            args.run, args.bot, args.round, args.reporter, args.opponent, feedback_only=args.feedback_only,
        ))
    except (ValueError, OSError):
        parser.error('Expected a registered bot with a closed round, or an opening author with a draft first round')
    serve(server, _bounded_lines(sys.stdin.buffer), sys.stdout)


if __name__ == '__main__':
    main()
