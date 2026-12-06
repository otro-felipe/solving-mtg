mod native_replay;
mod observation;
mod ruleset;

#[cfg(test)]
mod tests;

use native_replay::{Capture, NativeReplay};
use observation::{hand_names, visible_name, Observation, OptionView, PublicCard};
use playmat_ai::duel::{new_duel, Deck};
use playmat_ai::{
    mulligan,
    policy::{Policy, Repeats},
};
use playmat_engine::card::CardDb;
use playmat_engine::decide::{Answer, Decider, Query};
use playmat_engine::rules;
use playmat_engine::state::{EventKind, Game, Seat, Target, Zone};
use ruleset::{Profile, Response, Ruleset};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, BufRead, Write};
use std::panic::{catch_unwind, AssertUnwindSafe};

#[derive(Deserialize)]
struct GameRequest {
    seed: i64,
    first: Seat,
    decks: [DeckList; 2],
    rulesets: [Ruleset; 2],
    archetypes: [String; 2],
    #[serde(default)]
    open_archetypes: bool,
    #[serde(default)]
    prior_seen: [Vec<String>; 2],
    turn_cap: u32,
    #[serde(default, rename = "override")]
    decision_override: Option<DecisionOverride>,
    #[serde(default = "trace_enabled")]
    trace: bool,
    #[serde(default)]
    native_replay: bool,
    #[serde(default)]
    native_replay_stream: bool,
    native_replay_id: Option<String>,
    native_replay_names: Option<[String; 2]>,
}

fn trace_enabled() -> bool {
    true
}

#[derive(Deserialize)]
struct DeckList {
    main: BTreeMap<String, usize>,
    #[serde(default)]
    sideboard: BTreeMap<String, usize>,
}

impl DeckList {
    fn for_engine(&self, db: &CardDb, seat: Seat) -> Result<Deck, String> {
        for (name, count) in self.main.iter().chain(self.sideboard.iter()) {
            if *count == 0 || *count > 250 {
                return Err(format!("seat {seat}: invalid quantity of '{name}'"));
            }
            if !playmat_engine::is_verified(name) || db.get(name).is_none() {
                return Err(format!(
                    "seat {seat}: '{name}' is outside the Rust verified card pool"
                ));
            }
        }
        let count: usize = self.main.values().sum();
        if !(7..=250).contains(&count) || self.sideboard.values().sum::<usize>() > 15 {
            return Err(format!("seat {seat}: unsupported deck size"));
        }
        Ok(Deck {
            name: format!("Seat {seat}"),
            cards: self
                .main
                .iter()
                .flat_map(|(name, count)| std::iter::repeat_n(name.clone(), *count))
                .collect(),
        })
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DecisionOverride {
    decision_id: usize,
    #[serde(rename = "then")]
    response: Response,
}

#[derive(Default, Serialize)]
struct HandHistory {
    initial_7: Vec<String>,
    kept_pre_bottom: Vec<String>,
    kept_post_bottom: Vec<String>,
    mulligan_draws: Vec<Vec<String>>,
}

#[derive(Serialize)]
struct DecisionRecord {
    id: usize,
    seat: Seat,
    decision: &'static str,
    rule_id: Option<String>,
    turn: u32,
    step: &'static str,
    observation: Observation,
    options: Vec<OptionView>,
    chosen: OptionView,
    fallback: bool,
    excluded_by: Vec<String>,
    overridden: bool,
    guarded: bool,
}

#[derive(Serialize)]
struct GameResponse {
    status: &'static str,
    winner: Option<Seat>,
    turns: u32,
    seen: [Vec<String>; 2],
    profiles: [Profile; 2],
    hands: [HandHistory; 2],
    decisions: Vec<DecisionRecord>,
    decision_count: usize,
    override_applied: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    native_replay: Option<NativeReplay>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

struct GamePlayer<'a> {
    db: &'a CardDb,
    first: Seat,
    rulesets: [Ruleset; 2],
    declared: [Option<String>; 2],
    played: [BTreeMap<String, PublicCard>; 2],
    revealed: [BTreeMap<String, PublicCard>; 2],
    event_cursor: usize,
    mulligans: [usize; 2],
    policies: [Policy; 2],
    repeats: Repeats,
    decisions: Vec<DecisionRecord>,
    next_id: usize,
    decision_override: Option<DecisionOverride>,
    override_applied: bool,
    error: Option<String>,
    trace: bool,
    native_replay: Option<Capture<'a>>,
}

const MAX_DECISIONS: usize = 25_000;

impl GamePlayer<'_> {
    fn capture(&mut self, game: &Game, kind: &'static str, decision_id: Option<usize>) {
        if let Some(capture) = &mut self.native_replay {
            if let Err(error) = capture.frame(game, kind, decision_id) {
                self.error.get_or_insert_with(|| format!("could not write native replay: {error}"));
                self.native_replay = None;
            }
        }
    }

    fn observe_plays(&mut self, game: &Game) {
        if let Some(events) = &game.events {
            // Failed announcements restore a Game snapshot, including its event list.
            // Only read completed plays at the engine's committed trace boundaries.
            let cursor = if self.event_cursor <= events.len() {
                self.event_cursor
            } else {
                0
            };
            for event in &events[cursor..] {
                let Some(acting) = event.player else { continue };
                let id = match (event.kind, event.source, event.target) {
                    (EventKind::Cast, _, Some(Target::Obj(id)))
                    | (EventKind::Land, Some(id), _) => id,
                    _ => continue,
                };
                let Some(card) = game.objs.get(id.0 as usize) else {
                    continue;
                };
                if !card.face_down && !card.exiled_face_down && !card.token {
                    self.played[game.opponent(acting)]
                        .entry(card.name().to_string())
                        .or_insert_with(|| PublicCard::seen(card.name(), &card.def));
                }
            }
            self.event_cursor = events.len();
        }
    }

    fn observe_reveals(&mut self, game: &Game) {
        for seat in 0..2 {
            let revealed = game
                .revealed
                .iter()
                .flat_map(|group| group.cards.iter().map(|(id, _)| *id));
            let shown = game
                .revealed_hand_choice
                .iter()
                .filter(|choice| choice.chooser == seat)
                .flat_map(|choice| choice.shown.iter().copied());
            for id in revealed.chain(shown) {
                let card = game.obj(id);
                if card.owner != seat {
                    self.revealed[seat]
                        .entry(card.name().to_string())
                        .or_insert_with(|| PublicCard::seen(card.name(), &card.def));
                }
            }
        }
    }

    fn view(
        &self,
        game: &Game,
        seat: Seat,
        pregame: bool,
        query: Option<&Query>,
    ) -> (Observation, Profile) {
        let mut view = Observation::current(
            game,
            seat,
            self.first,
            self.mulligans[seat],
            pregame,
            query,
            &self.played[seat],
            &self.revealed[seat],
        );
        let profile = self.rulesets[seat].profile(&view, self.declared[seat].as_deref());
        view.opponent_archetype = profile.archetype.clone();
        view.archetype_basis = profile.basis;
        view.archetype_evidence.clone_from(&profile.evidence);
        (view, profile)
    }

    fn choose(
        &mut self,
        game: &Game,
        seat: Seat,
        decision: &'static str,
        query: Option<&Query>,
        answers: Vec<Answer>,
        fallback: Answer,
    ) -> Answer {
        if self.stopped() || self.next_id > MAX_DECISIONS {
            self.error
                .get_or_insert_with(|| "decision limit reached".into());
            return Answer::Stop;
        }
        let id = self.next_id;
        self.next_id += 1;
        if decision != "priority" || answers.len() > 1 {
            self.capture(game, "decision", Some(id));
        }
        let (view, _) = self.view(game, seat, query.is_none(), query);
        let options: Vec<_> = answers
            .into_iter()
            .enumerate()
            .map(|(i, answer)| OptionView::new(game, seat, decision, i, answer))
            .collect();
        let mut excluded = BTreeSet::new();
        let mut excluded_by = Vec::new();
        let mut applied_rule = None;
        let mut proposed = None;
        let mut overridden = false;
        if let Some(replacement) = self
            .decision_override
            .as_ref()
            .filter(|replacement| replacement.decision_id == id)
        {
            let Some(option) = replacement.response.select(&options, decision) else {
                self.error = Some(format!(
                    "decision override at prompt {id} is illegal or ambiguous"
                ));
                return Answer::Stop;
            };
            proposed = Some(option.answer.clone());
            overridden = true;
        } else {
            for rule in &self.rulesets[seat].rules {
                if rule.decision != decision
                    || !rule.when.matches(&view, &options)
                    || rule.response.is_defer()
                {
                    continue;
                }
                if rule.response.is_exclude() {
                    if decision != "priority" {
                        continue;
                    }
                    let before = excluded.len();
                    excluded.extend(
                        rule.response
                            .matching(&options)
                            .into_iter()
                            .filter(|option| option.kind == "card")
                            .map(|option| option.id.as_str()),
                    );
                    if excluded.len() > before {
                        excluded_by.push(rule.id.clone());
                    }
                } else if let Some(option) = rule.response.select(
                    options
                        .iter()
                        .filter(|option| !excluded.contains(option.id.as_str())),
                    decision,
                ) {
                    proposed = Some(option.answer.clone());
                    applied_rule = Some(rule.id.clone());
                    break;
                }
            }
        }

        let selected_fallback = proposed.is_none();
        let allowed: Vec<_> = options
            .iter()
            .filter(|option| !excluded.contains(option.id.as_str()))
            .collect();
        let chosen = proposed.unwrap_or_else(|| {
            if allowed.iter().any(|option| option.answer == fallback)
                || allowed.is_empty()
                || decision == "choice"
            {
                fallback
            } else if decision == "priority" {
                let playable: Vec<_> = allowed
                    .iter()
                    .filter_map(|option| match option.answer {
                        Answer::Obj(id) => Some(id),
                        _ => None,
                    })
                    .collect();
                self.policies[seat].priority(game, seat, &playable)
            } else {
                allowed[0].answer.clone()
            }
        });
        let guarded = if let Some(query) = query {
            let answers: Vec<_> = allowed.iter().map(|option| option.answer.clone()).collect();
            guard_response(&mut self.repeats, seat, query, &chosen, &answers)
        } else {
            chosen.clone()
        };
        if overridden && guarded != chosen {
            self.error = Some(format!(
                "decision override at prompt {id} failed the repeated-answer guard"
            ));
            return Answer::Stop;
        }
        self.override_applied |= overridden;
        if matches!(query, Some(Query::Priority { .. })) {
            self.policies[seat].played(&guarded);
        }
        if guarded == Answer::Stop {
            self.error = Some(format!("no engine answer at prompt {id} ({decision})"));
        }
        if self.trace {
            let choice = options
                .iter()
                .find(|option| option.answer == guarded)
                .cloned()
                .unwrap_or_else(|| {
                    OptionView::new(game, seat, decision, options.len(), guarded.clone())
                });
            let changed = guarded != chosen;
            self.decisions.push(DecisionRecord {
                id,
                seat,
                decision,
                rule_id: if changed { None } else { applied_rule },
                turn: game.turn,
                step: view.step,
                observation: view,
                options,
                chosen: choice,
                fallback: selected_fallback || changed,
                excluded_by,
                overridden,
                guarded: changed,
            });
        }
        guarded
    }

    fn mulligan(&mut self, game: &mut Game, hands: &mut [HandHistory; 2]) {
        let order = [self.first, 1 - self.first];
        let mut kept = [false; 2];
        while !kept.iter().all(|value| *value) && !self.stopped() {
            let mut going = Vec::new();
            for seat in order {
                if kept[seat] {
                    continue;
                }
                let mut options = vec![Answer::Bool(false)];
                if self.mulligans[seat] < 7 {
                    options.push(Answer::Bool(true));
                }
                let fallback = Answer::Bool(mulligan::rule_wants(game, seat, self.mulligans[seat]));
                let chosen = self.choose(game, seat, "mulligan", None, options, fallback);
                if chosen == Answer::Bool(true) {
                    going.push(seat);
                } else {
                    kept[seat] = true;
                }
            }
            for seat in going {
                self.mulligans[seat] += 1;
                mulligan::redraw(game, seat);
                hands[seat].mulligan_draws.push(hand_names(game, seat));
            }
        }
        for seat in order {
            hands[seat].kept_pre_bottom = hand_names(game, seat);
            for _ in 0..self.mulligans[seat] {
                if self.stopped() {
                    return;
                }
                let options = game
                    .player(seat)
                    .hand
                    .iter()
                    .copied()
                    .map(Answer::Obj)
                    .collect();
                let fallback = Answer::Obj(mulligan::rule_bottom(game, seat));
                match self.choose(game, seat, "bottom", None, options, fallback) {
                    Answer::Obj(id) => mulligan::put_on_bottom(game, seat, id),
                    _ => return,
                }
            }
            hands[seat].kept_post_bottom = hand_names(game, seat);
            game.player_mut(seat).drawn = 0;
        }
    }
}

impl Decider for GamePlayer<'_> {
    fn answer(&mut self, game: &Game, seat: Seat, query: &Query) -> Answer {
        self.observe_reveals(game);
        let filtered;
        let query = if let Query::Priority { playable } = query {
            filtered = Query::Priority {
                playable: self.policies[seat].playable(game, seat, playable),
            };
            &filtered
        } else {
            query
        };
        let decision = decision_name(query);
        let mut candidates = legal_answers(game, query);
        let fallback = scoped_fallback(
            self.db,
            &mut self.policies[seat],
            game,
            seat,
            query,
            &candidates,
        );
        if matches!(query, Query::Choice { choices, .. } if choices.is_empty())
            && !candidates.contains(&fallback)
        {
            candidates.push(fallback.clone());
        }
        self.choose(game, seat, decision, Some(query), candidates, fallback)
    }

    fn traced(&mut self, game: &Game) {
        self.observe_plays(game);
        self.observe_reveals(game);
        self.capture(game, "state", None);
    }

    fn stopped(&self) -> bool {
        self.error.is_some()
    }
}

fn decision_name(query: &Query) -> &'static str {
    match query {
        Query::Priority { .. } => "priority",
        Query::PlayMana { .. } => "mana",
        Query::Target { .. } => "target",
        Query::Attackers { .. } => "attackers",
        Query::Blockers { .. } => "blockers",
        Query::BlockTarget { .. } => "block_target",
        Query::Cards { .. } => "cards",
        Query::MultiAmount { .. } => "multi_amount",
        Query::ChooseAbility { .. } => "ability",
        Query::PickTrigger { .. } => "trigger",
        Query::YesNo { .. } => "yes_no",
        Query::ChooseMode { .. } => "mode",
        Query::Amount { .. } => "amount",
        Query::Choice { .. } => "choice",
    }
}

fn guard_response(repeats: &mut Repeats, seat: Seat, query: &Query, chosen: &Answer, options: &[Answer]) -> Answer {
    // Playmat's settle_owed emits this notification once per applied replacement. It discards the reply.
    if matches!(query, Query::Choice { message, choices } if choices.is_empty() && message == "Choose a replacement effect to apply first") {
        return chosen.clone();
    }
    repeats.guard(seat, query, chosen.clone(), options)
}

fn legal_answers(game: &Game, query: &Query) -> Vec<Answer> {
    let objects = |ids: &[playmat_engine::state::ObjId]| {
        ids.iter().copied().map(Answer::Obj).collect::<Vec<_>>()
    };
    match query {
        Query::Priority { playable } => objects(playable)
            .into_iter()
            .chain([Answer::Bool(false)])
            .collect(),
        Query::PlayMana { sources, .. } => objects(sources)
            .into_iter()
            .chain([Answer::Bool(false)])
            .collect(),
        Query::Target {
            players,
            objs,
            required,
        } => players
            .iter()
            .copied()
            .map(Answer::Player)
            .chain(objects(objs))
            .chain((!*required).then_some(Answer::Bool(false)))
            .collect(),
        Query::Attackers { creatures } => creatures
            .iter()
            .copied()
            .filter(|id| {
                let creature = game.obj(*id);
                creature.attacking.is_none() && creature.attacking_pw.is_none()
            })
            .map(Answer::Obj)
            .chain([Answer::Text("special".into()), Answer::Bool(true)])
            .collect(),
        Query::Blockers { creatures } => objects(creatures)
            .into_iter()
            .chain([Answer::Bool(true)])
            .collect(),
        Query::BlockTarget { attackers } => objects(attackers),
        Query::Cards { objs, required } => objects(objs)
            .into_iter()
            .chain((!*required).then_some(Answer::Bool(false)))
            .collect(),
        Query::MultiAmount { defaults, .. } => vec![Answer::Text(
            defaults
                .iter()
                .map(i32::to_string)
                .collect::<Vec<_>>()
                .join(" "),
        )],
        Query::ChooseAbility { source, abilities } => abilities
            .iter()
            .map(|index| Answer::Ability(*source, *index))
            .collect(),
        Query::PickTrigger { count, .. } => (0..*count).map(Answer::Trigger).collect(),
        Query::YesNo { .. } => vec![Answer::Bool(false), Answer::Bool(true)],
        Query::ChooseMode { modes } => modes.iter().copied().map(Answer::Mode).collect(),
        Query::Amount { min, max } => (*min..=(*max).min(min.saturating_add(63)))
            .map(Answer::Int)
            .collect(),
        Query::Choice { choices, .. } => choices.iter().cloned().map(Answer::Text).collect(),
    }
}

fn scoped_fallback(
    db: &CardDb,
    policy: &mut Policy,
    game: &Game,
    seat: Seat,
    query: &Query,
    candidates: &[Answer],
) -> Answer {
    match query {
        Query::Priority { playable } => {
            let visible: Vec<_> = playable
                .iter()
                .copied()
                .filter(|id| visible_name(game, seat, *id).is_some() || game.obj(*id).face_down)
                .collect();
            policy.priority(game, seat, &visible)
        }
        // The upstream quick policy may pick a card name from all objects, including unknown library cards.
        Query::Choice { message, choices } if choices.is_empty() => {
            let name = db
                .iter()
                .filter(|def| def.fits_name_question(message) == Some(true))
                .map(|def| def.name.as_str())
                .min();
            Answer::Text(
                name.unwrap_or_else(|| {
                    if message.contains("creature type") {
                        "Human"
                    } else {
                        ""
                    }
                })
                .to_string(),
            )
        }
        Query::Cards { objs, .. } | Query::Target { objs, .. }
            if objs
                .iter()
                .any(|id| visible_name(game, seat, *id).is_none()) =>
        {
            candidates.first().cloned().unwrap_or(Answer::Stop)
        }
        Query::ChooseAbility { source, abilities }
            if visible_name(game, seat, *source).is_none() =>
        {
            abilities
                .first()
                .map(|index| Answer::Ability(*source, *index))
                .unwrap_or(Answer::Stop)
        }
        _ => policy.answer(game, seat, query),
    }
}

fn play<'a>(db: &'a CardDb, mut request: GameRequest, stream: Option<&'a mut dyn Write>) -> Result<GameResponse, String> {
    if request.first > 1 || request.turn_cap == 0 || request.turn_cap > 250 {
        return Err("first must be 0 or 1 and turn_cap must be between 1 and 250".into());
    }
    if let Some(replacement) = &request.decision_override {
        if replacement.decision_id == 0
            || replacement.response.is_defer()
            || replacement.response.is_exclude()
        {
            return Err("override needs a prompt id and a choice".into());
        }
        replacement.response.validate()?;
    }
    for ruleset in &mut request.rulesets {
        ruleset.validate()?;
    }
    let decks = [
        request.decks[0].for_engine(db, 0)?,
        request.decks[1].for_engine(db, 1)?,
    ];
    let mut game = new_duel(db, [&decks[0], &decks[1]], request.seed, request.first)?;
    for (seat, deck) in request.decks.iter().enumerate() {
        let player = game.player_mut(seat);
        // Ruleset bots need the priority windows that a human client's defaults can skip.
        player.every_priority = true;
        player.sideboard = deck.sideboard.values().sum();
        for (name, count) in &deck.sideboard {
            let def = db
                .get(name)
                .ok_or_else(|| format!("missing sideboard card '{name}'"))?;
            for _ in 0..*count {
                let card = game.create_obj(def.clone(), seat, Zone::Outside);
                game.player_mut(seat).outside.push(card);
            }
        }
    }
    let mut hands = std::array::from_fn(|seat| HandHistory {
        initial_7: hand_names(&game, seat),
        ..HandHistory::default()
    });
    let declared = std::array::from_fn(|seat| {
        request
            .open_archetypes
            .then(|| request.archetypes[1 - seat].clone())
    });
    let played = request.prior_seen.map(|seen| {
        seen.into_iter()
            .filter_map(|name| {
                db.get(&name)
                    .map(|def| (name.clone(), PublicCard::seen(&name, &def)))
            })
            .collect()
    });
    let mut player = GamePlayer {
        db,
        first: request.first,
        rulesets: request.rulesets,
        declared,
        played,
        revealed: Default::default(),
        event_cursor: 0,
        mulligans: [0, 0],
        policies: [Policy::version(2), Policy::version(2)],
        repeats: Repeats::default(),
        decisions: Vec::new(),
        next_id: 1,
        decision_override: request.decision_override,
        override_applied: false,
        error: None,
        trace: request.trace,
        native_replay: (request.native_replay || request.native_replay_stream).then(|| Capture::new(
            request.native_replay_id.as_deref().unwrap_or("solving-mtg-replay"),
            request.native_replay_names.unwrap_or_else(|| ["Seat 1".into(), "Seat 2".into()]),
            if request.native_replay_stream { stream } else { None },
        )),
    };
    player.capture(&game, "opening", None);
    player.mulligan(&mut game, &mut hands);
    player.capture(&game, "state", None);
    game.events = Some(Vec::new());
    if !player.stopped() && rules::opening_hand_actions(&mut game, &mut player, request.first) {
        rules::play_from_priority(&mut game, &mut player, request.turn_cap + 1);
    }
    player.traced(&game);
    if player.decision_override.is_some() && !player.override_applied && player.error.is_none() {
        player.error = Some("the requested decision override was never reached".into());
    }
    player.capture(&game, "final", None);
    let alive: Vec<_> = (0..2).filter(|seat| !game.player(*seat).lost).collect();
    let status = if player.error.is_some() {
        "error"
    } else if game.over {
        "complete"
    } else if game.turn >= request.turn_cap {
        "turn_limit"
    } else {
        "error"
    };
    if status == "error" && player.error.is_none() {
        player.error = Some("the engine stopped before reaching its turn limit".into());
    }
    let winner = if status == "complete" && alive.len() == 1 {
        alive.first().copied()
    } else {
        None
    };
    let profiles = std::array::from_fn(|seat| player.view(&game, seat, false, None).1);
    Ok(GameResponse {
        status,
        winner,
        turns: game.turn,
        seen: player.played.map(|map| map.into_keys().collect()),
        profiles,
        hands,
        decisions: player.decisions,
        decision_count: player.next_id - 1,
        override_applied: player.override_applied,
        native_replay: player.native_replay.map(Capture::finish),
        error: player.error,
    })
}

fn error_response(error: impl std::fmt::Display) -> serde_json::Value {
    serde_json::json!({"status":"error", "winner":null, "turns":0, "seen":[[],[]], "hands":[{},{}], "decisions":[],
        "override_applied":false, "error":error.to_string()})
}

enum Request {
    RulesetValidation { validate_ruleset: Ruleset },
    DeckValidation { validate_deck: DeckList },
    Game(GameRequest),
}

#[derive(Serialize)]
#[serde(untagged)]
enum ProtocolResponse {
    Game(Box<GameResponse>),
    Validation { status: &'static str, valid: bool },
}

fn handle(db: &CardDb, line: &str, output: &mut impl Write) -> Result<ProtocolResponse, String> {
    let value: serde_json::Value = serde_json::from_str(line).map_err(|error| error.to_string())?;
    // Select the request before deserializing it so schema errors name their exact field.
    let request = if let Some(ruleset) = value.get("validate_ruleset") {
        Request::RulesetValidation {
            validate_ruleset: serde_json::from_value(ruleset.clone())
                .map_err(|error| error.to_string())?,
        }
    } else if let Some(deck) = value.get("validate_deck") {
        Request::DeckValidation {
            validate_deck: serde_json::from_value(deck.clone())
                .map_err(|error| error.to_string())?,
        }
    } else {
        Request::Game(serde_json::from_value(value).map_err(|error| error.to_string())?)
    };
    match request {
        Request::Game(game) => Ok(ProtocolResponse::Game(Box::new(play(db, game, Some(output))?))),
        Request::RulesetValidation {
            mut validate_ruleset,
        } => {
            validate_ruleset.validate()?;
            Ok(ProtocolResponse::Validation {
                status: "complete",
                valid: true,
            })
        }
        Request::DeckValidation { validate_deck } => {
            validate_deck.for_engine(db, 0)?;
            Ok(ProtocolResponse::Validation {
                status: "complete",
                valid: true,
            })
        }
    }
}

fn write_json_line(output: &mut impl Write, response: &impl Serialize) -> io::Result<()> {
    serde_json::to_writer(&mut *output, response)?;
    writeln!(output)?;
    output.flush()
}

fn main() -> io::Result<()> {
    let db = playmat_engine::cards();
    // Keep diagnostic locations for the local operator separate from the JSON protocol.
    std::panic::set_hook(Box::new(|panic| {
        if let Some(location) = panic.location() {
            eprintln!(
                "engine panic at {}:{}:{}",
                location.file(),
                location.line(),
                location.column()
            );
        }
        if std::env::var_os("SOLVING_MTG_ENGINE_BACKTRACE").is_some() {
            eprintln!("{}", std::backtrace::Backtrace::force_capture());
        }
    }));
    let stdin = io::stdin();
    let mut output = io::BufWriter::new(io::stdout().lock());
    for line in stdin.lock().lines() {
        let line = line?;
        if line.trim().is_empty() {
            continue;
        }
        let result = catch_unwind(AssertUnwindSafe(|| handle(&db, &line, &mut output)));
        match result {
            Ok(Ok(response)) => write_json_line(&mut output, &response)?,
            Ok(Err(error)) => write_json_line(&mut output, &error_response(error))?,
            Err(_) => write_json_line(&mut output, &error_response("playmat engine panicked"))?,
        }
    }
    Ok(())
}
