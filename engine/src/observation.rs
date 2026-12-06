use playmat_engine::card::{AbilityDef, CardDef, CardType};
use playmat_engine::decide::{Answer, Query};
use playmat_engine::state::{Game, ObjId, Seat, StackItem, Zone};
use serde::Serialize;
use std::collections::BTreeMap;

pub fn relative(seat: Seat, other: Seat) -> &'static str {
    if seat == other {
        "self"
    } else {
        "opponent"
    }
}

pub fn zone_name(zone: Zone) -> &'static str {
    match zone {
        Zone::Library => "library",
        Zone::Hand => "hand",
        Zone::Battlefield => "battlefield",
        Zone::Graveyard => "graveyard",
        Zone::Stack => "stack",
        Zone::Exile => "exile",
        Zone::Command => "command",
        Zone::Outside => "outside",
    }
}

pub fn visible_name(game: &Game, seat: Seat, id: ObjId) -> Option<&str> {
    let object = game.obj(id);
    let shown = game
        .revealed
        .iter()
        .any(|reveal| reveal.cards.iter().any(|(card, _)| *card == id))
        || game
            .revealed_hand_choice
            .as_ref()
            .is_some_and(|choice| choice.chooser == seat && choice.shown.contains(&id))
        || game
            .looked_at
            .iter()
            .any(|look| look.viewer == seat && look.cards.contains(&id));
    let own_hand = object.owner == seat && matches!(object.zone, Zone::Hand | Zone::Outside);
    let public = matches!(
        object.zone,
        Zone::Battlefield | Zone::Graveyard | Zone::Stack | Zone::Exile | Zone::Command
    );
    (shown || own_hand || public && !object.face_down && !object.exiled_face_down)
        .then(|| object.name())
}

#[derive(Clone, Debug, Serialize)]
pub struct PublicCard {
    pub card: Option<String>,
    pub controller: &'static str,
    pub zone: &'static str,
    pub kind: Option<&'static str>,
    pub types: Vec<String>,
    pub produces: Vec<String>,
    pub tapped: Option<bool>,
    pub mana_value: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub power: Option<i32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub toughness: Option<i32>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub keywords: Vec<&'static str>,
}

impl PublicCard {
    pub fn seen(name: &str, def: &CardDef) -> Self {
        Self::new(Some(name), Some(def), "opponent", "public", None, None)
    }

    fn new(
        name: Option<&str>,
        def: Option<&CardDef>,
        controller: &'static str,
        zone: &'static str,
        tapped: Option<bool>,
        kind: Option<&'static str>,
    ) -> Self {
        let colors = ["W", "U", "B", "R", "G"];
        let produces = def
            .map(|def| {
                colors
                    .iter()
                    .enumerate()
                    .filter(|(index, _)| {
                        def.abilities
                            .iter()
                            .filter_map(|ability| ability.mana())
                            .any(|mana| mana.colored[*index] > 0)
                    })
                    .map(|(_, color)| (*color).to_string())
                    .collect()
            })
            .unwrap_or_default();
        Self {
            card: name.map(str::to_string),
            controller,
            zone,
            kind,
            produces,
            tapped,
            types: def
                .map(|def| {
                    def.types
                        .iter()
                        .map(|ty| format!("{ty:?}").to_lowercase())
                        .collect()
                })
                .unwrap_or_default(),
            mana_value: def.map(CardDef::mana_value),
            power: None,
            toughness: None,
            keywords: Vec::new(),
        }
    }

    fn object(game: &Game, seat: Seat, id: ObjId) -> Self {
        let object = game.obj(id);
        let name = visible_name(game, seat, id);
        let def = (name.is_some()
            || object.face_down && matches!(object.zone, Zone::Battlefield | Zone::Stack))
        .then_some(object.def.as_ref());
        let mut public = Self::new(
            name,
            def,
            relative(seat, object.controller),
            zone_name(object.zone),
            (object.zone == Zone::Battlefield).then_some(object.tapped),
            None,
        );
        if object.zone == Zone::Battlefield && game.has_type(id, CardType::Creature) {
            if !public.types.iter().any(|kind| kind == "creature") {
                public.types.push("creature".into());
            }
            let (power, toughness) = game.power_toughness(id);
            public.power = Some(power);
            public.toughness = Some(toughness);
            public.keywords = [
                ("flying", AbilityDef::FlyingAbility),
                ("haste", AbilityDef::HasteAbility),
                ("menace", AbilityDef::MenaceAbility),
                ("trample", AbilityDef::TrampleAbility),
                ("double strike", AbilityDef::DoubleStrikeAbility),
            ]
            .into_iter()
            .filter_map(|(keyword, ability)| game.has_ability(id, &ability).then_some(keyword))
            .collect();
        }
        public
    }

    fn stack(game: &Game, seat: Seat, item: &StackItem) -> Self {
        let id = item.card;
        let visible = visible_name(game, seat, id).is_some();
        let def = game.item_def(item);
        let kind = if item.ability.is_some() || item.from_delayed.is_some() {
            "ability"
        } else {
            "spell"
        };
        Self::new(
            visible.then_some(def.name.as_str()),
            (visible || game.obj(id).face_down).then_some(def.as_ref()),
            relative(seat, item.controller),
            "stack",
            None,
            Some(kind),
        )
    }
}

#[derive(Serialize)]
pub struct Observation {
    pub step: &'static str,
    pub your_turn: bool,
    pub on_play: bool,
    pub revolt: bool,
    pub mulligans: usize,
    pub own_hand: Vec<String>,
    pub lands_in_hand: usize,
    pub own_life: i32,
    pub opponent_life: i32,
    pub own_mana_pool: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub remaining_mana_cost: Option<String>,
    pub opponent_hand_count: usize,
    pub stack: Vec<PublicCard>,
    pub battlefield: Vec<PublicCard>,
    pub graveyard: Vec<PublicCard>,
    pub source_card: Option<String>,
    pub seen_opponent: Vec<String>,
    pub revealed_opponent: Vec<String>,
    pub opponent_archetype: Option<String>,
    pub archetype_basis: &'static str,
    pub archetype_evidence: Vec<String>,
    #[serde(skip)]
    pub opponent_played: Vec<PublicCard>,
    #[serde(skip)]
    pub opponent_revealed: Vec<PublicCard>,
}

impl Observation {
    pub fn current(
        game: &Game,
        seat: Seat,
        first: Seat,
        mulligans: usize,
        pregame: bool,
        query: Option<&Query>,
        played: &BTreeMap<String, PublicCard>,
        revealed: &BTreeMap<String, PublicCard>,
    ) -> Self {
        let opponent = game.opponent(seat);
        let player = game.player(seat);
        let other = game.player(opponent);
        let source = match query {
            Some(Query::ChooseAbility { source, .. }) => {
                visible_name(game, seat, *source).map(str::to_string)
            }
            Some(Query::Priority { .. }) | None => None,
            _ => game
                .resolving_item
                .as_ref()
                .or_else(|| game.stack.last())
                .and_then(|item| PublicCard::stack(game, seat, item).card),
        };
        Self {
            step: if pregame {
                "PREGAME"
            } else {
                game.step.map(|step| step.name()).unwrap_or("PREGAME")
            },
            your_turn: !pregame && game.active == Some(seat),
            on_play: first == seat,
            revolt: player.permanent_left,
            mulligans,
            own_hand: hand_names(game, seat),
            lands_in_hand: player
                .hand
                .iter()
                .filter(|id| game.obj(**id).is(CardType::Land))
                .count(),
            own_life: player.life,
            opponent_life: other.life,
            own_mana_pool: player.mana_pool.total(),
            remaining_mana_cost: match query {
                Some(Query::PlayMana { cost, .. }) => Some(cost.clone()),
                _ => None,
            },
            opponent_hand_count: other.hand.len(),
            stack: game
                .stack
                .iter()
                .map(|item| PublicCard::stack(game, seat, item))
                .collect(),
            battlefield: game
                .battlefield
                .iter()
                .map(|object| PublicCard::object(game, seat, *object))
                .collect(),
            graveyard: [player, other]
                .iter()
                .flat_map(|player| player.graveyard.iter())
                .map(|object| PublicCard::object(game, seat, *object))
                .collect(),
            source_card: source,
            seen_opponent: played.keys().cloned().collect(),
            revealed_opponent: revealed.keys().cloned().collect(),
            opponent_archetype: None,
            archetype_basis: "unknown",
            archetype_evidence: Vec::new(),
            opponent_played: played.values().cloned().collect(),
            opponent_revealed: revealed.values().cloned().collect(),
        }
    }
}

pub fn hand_names(game: &Game, seat: Seat) -> Vec<String> {
    game.player(seat)
        .hand
        .iter()
        .map(|id| game.obj(*id).name().to_string())
        .collect()
}

#[derive(Clone, Debug, Serialize)]
pub struct OptionView {
    pub id: String,
    #[serde(rename = "type")]
    pub kind: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub card: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub player: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub zone: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub controller: Option<&'static str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub index: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub value: Option<serde_json::Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub battlefield: Option<PublicCard>,
    #[serde(skip)]
    pub answer: Answer,
}

impl OptionView {
    pub fn new(game: &Game, seat: Seat, decision: &str, ordinal: usize, answer: Answer) -> Self {
        let mut choice = Self {
            id: format!("option-{}", ordinal + 1),
            kind: "unknown",
            card: None,
            player: None,
            zone: None,
            controller: None,
            index: None,
            value: None,
            battlefield: None,
            answer,
        };
        match &choice.answer {
            Answer::Obj(id) | Answer::Ability(id, _) => {
                let object = game.obj(*id);
                choice.card = visible_name(game, seat, *id).map(str::to_string);
                choice.zone = Some(zone_name(object.zone));
                choice.controller = Some(relative(seat, object.controller));
                if decision == "target" && object.zone == Zone::Battlefield {
                    choice.battlefield = Some(PublicCard::object(game, seat, *id));
                }
                choice.kind = if let Answer::Ability(_, index) = choice.answer {
                    choice.index = Some(index);
                    "ability"
                } else {
                    "card"
                };
            }
            Answer::Player(player) => {
                choice.kind = "player";
                choice.player = Some(relative(seat, *player));
            }
            Answer::Bool(value) => {
                choice.value = Some(serde_json::json!(value));
                choice.kind = match (decision, value) {
                    ("priority", false) => "pass",
                    ("mulligan", true) => "mulligan",
                    ("mulligan", false) => "keep",
                    ("attackers" | "blockers", true) => "done",
                    (_, false) => "decline",
                    _ => "yes",
                };
            }
            Answer::Mode(index) | Answer::Trigger(index) => {
                choice.kind = if matches!(choice.answer, Answer::Mode(_)) {
                    "mode"
                } else {
                    "trigger"
                };
                choice.index = Some(*index);
            }
            Answer::Int(value) => {
                choice.kind = "number";
                choice.value = Some(serde_json::json!(value));
            }
            Answer::Text(value) | Answer::ManaType(value) => {
                choice.kind = if value == "special" && decision == "attackers" {
                    "attack_all"
                } else {
                    "text"
                };
                choice.value = Some(serde_json::json!(value));
            }
            Answer::ModeDone => choice.kind = "done",
            Answer::ModeCancel => choice.kind = "decline",
            Answer::Stop => choice.kind = "stop",
            Answer::Unknown => {}
        }
        choice
    }
}
