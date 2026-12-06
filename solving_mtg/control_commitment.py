"""An opt-in control experiment. The author supplies the answer and its legal target range."""


def _count(filter_, **count):
    return {'battlefield_count': {'filter': filter_, **count}}


def commitment_candidate(prior, *, removal, mana_value_max, version):
    """Keep interaction for observable commitments, with urgent and last-window overrides."""
    cheap = {'type': 'Creature', 'controller': 'opponent', 'ward': False, 'mana_value_at_most': mana_value_max}
    accelerators = {**cheap, 'card_group': 'commitment-accelerators'}
    manland = {**cheap, 'card_group': 'commitment-manlands'}
    attacking = {**cheap, 'attacking': True, 'defender': {'type': 'player', 'player': 'self'}}
    serious = {**cheap, 'power_at_least': 2}
    waiting_for_land = {
        'all': [
            _count({'card_group': 'commitment-manlands', 'controller': 'opponent', 'type': 'Land'}, at_least=1),
            _count({'controller': 'opponent', 'type': 'Land'}, at_least=2),
            _count(cheap, at_most=1),
            _count(serious, at_most=0),
        ],
    }
    accelerated = _count({'type': 'Land', 'controller': 'opponent'}, at_most=2)
    stable = {'not': {'own_life_at_most': 5}}
    option = {'card': removal, 'zone': 'hand', 'action_kind': 'cast_spell'}
    selection = {'type': 'choose', **option}
    empty_main = {'all': [{'step': 'PRECOMBAT_MAIN'}, {'stack_empty': True}]}
    opposing_end = {'all': [{'your_turn': False}, {'step': 'END_TURN'}, {'stack_empty': True}]}

    def rule(identifier, priority, title, explanation, when, *, decision='priority', then=selection):
        return {'id': f'commitment-{identifier}', 'priority': priority, 'decision': decision,
                'title': title, 'explanation': explanation, 'when': when, 'then': then}

    additions = [
        rule('deny-acceleration', 965, 'Cortar el maná antes de que se use',
             'Resuelve el removal en la ventana disponible antes de otro turno de maná del acelerador.',
             {'all': [{'has_option': option}, _count(accelerators, at_least=1, at_most=1),
                      {'turn_at_most': 5}, accelerated, {'any': [empty_main, opposing_end]}]}),
        rule('react-to-commitment', 964, 'Remover después del compromiso',
             'Quita el atacante declarado o la tierra ya animada cuando la opción de removal está disponible.',
             {'all': [{'your_turn': False}, {'has_option': option},
                      {'any': [_count(manland, at_least=1),
                               {'all': [{'own_life_at_most': 5}, _count(attacking, at_least=1)]}]}]}),
        rule('immediate-pressure', 963, 'Cortar presión urgente',
             'A pocas vidas, corta una amenaza visible que puede ejercer presión antes de reservar el removal.',
             {'all': [empty_main, {'own_life_at_most': 5}, {'has_option': option}, _count(serious, at_least=1)]}),
        rule('last-window', 962, 'Usar la última ventana',
             'Si el ataque esperado no ocurre, usa la ventana final contra la presión que queda en mesa.',
             {'all': [opposing_end, {'has_option': option}, waiting_for_land,
                      _count({**cheap, 'power_at_least': 1}, at_least=1)]}),
        rule('hold', 961, 'Guardar removal mientras la amenaza no se compromete',
             'Con una amenaza baja y una tierra rival lista para animarse, conserva el maná de respuesta al ceder tu segunda principal.',
             {'all': [{'step': 'POSTCOMBAT_MAIN'}, {'stack_empty': True}, {'your_turn': True},
                      {'has_option': option}, stable, waiting_for_land]},
             then={'type': 'pass'}),
        rule('target', 965, 'Seleccionar el objetivo del plan de respuesta',
             'Ordena los objetivos ofrecidos usando la presión pública que abrió esta ventana.',
             {'all': [{'source_card': removal}, {'any': [
                 {'all': [accelerated, {'turn_at_most': 5}, _count(accelerators, at_least=1, at_most=1),
                          {'any': [empty_main, opposing_end]}]},
                 {'all': [{'your_turn': False}, _count(manland, at_least=1)]},
                 {'own_life_at_most': 5},
             ]}]}, decision='target',
             then={'type': 'choose', 'battlefield': cheap, 'pick': 'first',
                   'rank': [
                       {'when': {'any': [empty_main, opposing_end]}, 'option': {'battlefield': accelerators}},
                       {'when': {'your_turn': False}, 'option': {'battlefield': attacking}},
                       {'when': {'your_turn': False}, 'option': {'battlefield': manland}},
                       {'when': {'own_life_at_most': 5}, 'option': {'battlefield': serious}},
                   ]}),
    ]
    return {
        **prior, 'version': version,
        'rules': [*additions, *(r for r in prior['rules'] if not r['id'].startswith('commitment-'))],
        'card_groups': {
            **prior.get('card_groups', {}),
            'commitment-accelerators': ['Llanowar Elves', 'Elvish Mystic', 'Gilded Goose'],
            'commitment-manlands': ['Mutavault', 'Den of the Bugbear', 'Hive of the Eye Tyrant',
                                    'Restless Cottage', 'Hall of Storm Giants', 'Cave of the Frost Dragon',
                                    'Lair of the Hydra', 'Faceless Haven'],
        },
    }
