use super::*;
use serde_json::json;

#[test]
fn streamed_replay_delivers_one_frame_per_line_before_the_final_result() {
    let db = playmat_engine::cards();
    let mut request = game_request(Vec::new());
    request["turn_cap"] = json!(1);
    request["native_replay"] = json!(true);
    let mut expected = simulate(request.clone());
    let expected_frames = std::mem::take(&mut expected["native_replay"]["frames"]);
    expected["native_replay"]["frames"] = json!([]);
    request["native_replay_stream"] = json!(true);

    let mut output = Vec::new();
    let response = handle(&db, &request.to_string(), &mut output).unwrap();
    let lines: Vec<serde_json::Value> = std::str::from_utf8(&output).unwrap()
        .lines().map(|line| serde_json::from_str(line).unwrap()).collect();
    assert_eq!(json!(lines.into_iter().map(|frame| frame["native_frame"].clone()).collect::<Vec<_>>()), expected_frames);
    assert_eq!(serde_json::to_value(response).unwrap(), expected);

    let mut normal_output = Vec::new();
    let normal = handle(&db, &game_request(Vec::new()).to_string(), &mut normal_output).unwrap();
    assert!(normal_output.is_empty());
    write_json_line(&mut normal_output, &normal).unwrap();
    assert_eq!(std::str::from_utf8(&normal_output).unwrap().lines().count(), 1);
    assert!(serde_json::from_slice::<serde_json::Value>(&normal_output).unwrap().get("native_replay").is_none());
}

#[test]
fn native_capture_reconstructs_playmat_views_without_changing_the_game() {
    let keeps = rule("keep-opening", "mulligan", 1, json!({}), json!({"type": "keep"}));
    let mut request = game_request(vec![keeps.clone()]);
    request["rulesets"][1]["rules"] = json!([keeps]);
    let baseline = simulate(request.clone());
    request["native_replay"] = json!(true);
    request["native_replay_names"] = json!(["Burn", "UW"]);

    let mut reconstructed = simulate(request.clone());
    assert_eq!(reconstructed, simulate(request));
    let replay = reconstructed.as_object_mut().unwrap().remove("native_replay").unwrap();
    assert_eq!(reconstructed, baseline);
    let frames = replay["frames"].as_array().unwrap();
    assert_eq!(replay["version"], 1);
    assert_eq!(frames.first().unwrap()["kind"], "opening");
    assert_eq!(frames.last().unwrap()["kind"], "final");
    assert!(frames.iter().enumerate().all(|(cursor, frame)| frame["cursor"] == cursor));
    assert!(frames.iter().any(|frame| frame["decision_id"] == 1));
    let open = &frames[0]["views"];
    assert_eq!(open[0]["players"][0]["name"], "Burn");
    assert_ne!(open[0]["myPlayerId"], open[1]["myPlayerId"]);
    let hand = |seat: usize| open[seat]["myHand"].as_object().unwrap();
    assert_eq!(hand(0).len(), 7);
    assert_eq!(hand(1).len(), 7);
    assert!(hand(0).values().all(|card| card["name"] == "Mountain"));
    assert!(hand(1).values().all(|card| card["name"] == "Island"));
    assert_eq!(open[0]["opponentHands"], json!({}));
    assert_eq!(open[1]["opponentHands"], json!({}));
    assert!(frames.iter().any(|frame| frame["views"][0]["players"][0]["battlefield"]
        .as_object().is_some_and(|board| board.keys().any(|id| hand(0).contains_key(id)))));
}

#[test]
fn repeated_inert_replacement_acknowledgements_do_not_stop_the_game() {
    let mut repeats = Repeats::default();
    let acknowledgement = Query::Choice {
        message: "Choose a replacement effect to apply first".into(),
        choices: Vec::new(),
    };
    let genuine_choice = Query::Choice {
        message: "Choose a creature type".into(),
        choices: Vec::new(),
    };
    let answer = Answer::Text(String::new());
    for _ in 0..3 {
        assert_eq!(guard_response(&mut repeats, 0, &acknowledgement, &answer, &[answer.clone()]), answer);
    }
    assert_eq!(guard_response(&mut repeats, 0, &genuine_choice, &answer, &[answer.clone()]), answer);
    assert_eq!(guard_response(&mut repeats, 0, &genuine_choice, &answer, &[answer.clone()]), Answer::Stop);
}

fn rule(
    id: &str,
    decision: &str,
    priority: i32,
    when: serde_json::Value,
    then: serde_json::Value,
) -> serde_json::Value {
    json!({"id": id, "title": id, "explanation": "Fixture", "decision": decision, "priority": priority, "when": when, "then": then})
}

fn game_request(a_rules: Vec<serde_json::Value>) -> serde_json::Value {
    json!({
        "seed": 21, "first": 0, "turn_cap": 3,
        "decks": [
            {"main": {"Mountain": 60}, "sideboard": {}},
            {"main": {"Island": 60}, "sideboard": {}}
        ],
        "rulesets": [
            {"id":"red", "version":"1", "archetype":"burn", "rules":a_rules},
            {"id":"blue", "version":"1", "archetype":"azorius-control", "rules":[]}
        ],
        "archetypes":["burn", "azorius-control"], "prior_seen":[[], []], "open_archetypes":false
    })
}

fn simulate(data: serde_json::Value) -> serde_json::Value {
    serde_json::to_value(
        play(
            &playmat_engine::cards(),
            serde_json::from_value(data).unwrap(),
            None,
        )
        .unwrap(),
    )
    .unwrap()
}

#[test]
fn extinction_event_chooses_even_and_preserves_the_odd_creatures() {
    let main = json!({"your_turn":true,"step":"PRECOMBAT_MAIN","stack_empty":true});
    let side_creature = |side: &str, parity: &str, bounds: serde_json::Value| {
        let mut count = bounds;
        count["filter"] = json!({"controller":side,"type":"Creature","mana_value_parity":parity});
        json!({"battlefield_count":count})
    };
    let enough_to_choose = json!({"all":[
        side_creature("self", "odd", json!({"at_least":1})),
        side_creature("opponent", "odd", json!({"at_least":1})),
        side_creature("opponent", "even", json!({"at_least":1}))
    ]});
    let keep = rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"}));
    let cast = |name: &str| json!({"type":"choose","card":name,"zone":"hand","pick":"first"});
    let mut request = game_request(vec![
        keep.clone(),
        rule("swamp", "priority", 300, main.clone(), cast("Swamp")),
        rule("develop", "priority", 250, json!({"all":[main.clone(),side_creature("self","odd",json!({"at_most":0}))]}), cast("Graveyard Trespasser")),
        rule("sweep", "priority", 200, json!({"all":[main.clone(),enough_to_choose.clone()]}), cast("Extinction Event")),
        rule("even", "yes_no", 100, json!({"source_card":"Extinction Event","all":[
            enough_to_choose,side_creature("self","even",json!({"at_most":0}))
        ]}), json!({"type":"choose","value":false})),
        rule("pass", "priority", 1, json!({}), json!({"type":"pass"})),
    ]);
    request["turn_cap"] = json!(17);
    request["decks"][0]["main"] = json!({"Swamp":31,"Graveyard Trespasser":15,"Extinction Event":14});
    request["decks"][1]["main"] = json!({"Mountain":31,"Monastery Swiftspear":15,"Emberheart Challenger":14});
    request["rulesets"][1]["rules"] = json!([
        keep,
        rule("mountain", "priority", 300, main.clone(), cast("Mountain")),
        rule("swiftspear", "priority", 250, main.clone(), cast("Monastery Swiftspear")),
        rule("challenger", "priority", 240, main, cast("Emberheart Challenger")),
        rule("stay", "attackers", 100, json!({}), json!({"type":"done"})),
        rule("pass", "priority", 1, json!({}), json!({"type":"pass"})),
    ]);

    let result = simulate(request);
    let rows = result["decisions"].as_array().unwrap();
    let index = rows.iter().position(|row| row["rule_id"] == "even").expect("the test reaches the parity choice");
    assert_eq!(rows[index]["chosen"]["value"], false);
    let afterward = &rows[index + 1]["observation"]["battlefield"].as_array().unwrap();
    assert!(afterward.iter().any(|card| card["card"] == "Monastery Swiftspear"));
    assert!(afterward.iter().any(|card| matches!(card["card"].as_str(), Some("Graveyard Trespasser" | "Graveyard Glutton"))));
    assert!(!afterward.iter().any(|card| card["card"] == "Emberheart Challenger"));
}

#[test]
fn generic_mana_preference_applies_only_after_the_colored_requirement() {
    let own_main = json!({"your_turn":true,"step":"PRECOMBAT_MAIN","stack_empty":true});
    let mut request = game_request(vec![
        rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"})),
        rule("swamp", "priority", 210, own_main.clone(), json!({"type":"choose","card":"Swamp","zone":"hand","pick":"first"})),
        rule("mutavault", "priority", 200, own_main.clone(), json!({"type":"choose","card":"Mutavault","zone":"hand","pick":"first"})),
        rule("waste", "priority", 190, own_main, json!({"type":"choose","card":"Waste Not","zone":"hand","pick":"first"})),
        rule("generic", "mana", 100, json!({"source_card":"Waste Not","mana_cost_generic_only":true}),
             json!({"type":"choose","card":"Mutavault","zone":"battlefield","pick":"first"})),
    ]);
    request["turn_cap"] = json!(9);
    request["decks"][0]["main"] = json!({"Swamp":10,"Mutavault":35,"Waste Not":15});
    let result = simulate(request);
    let decisions = result["decisions"].as_array().unwrap();
    let generic = decisions.iter().position(|row| row["rule_id"] == "generic").expect("generic payment was offered");
    assert_eq!(decisions[generic]["observation"]["remaining_mana_cost"], "{1}");
    assert_eq!(decisions[generic]["chosen"]["card"], "Mutavault");
    let colored = &decisions[generic - 1];
    assert_eq!(colored["observation"]["remaining_mana_cost"], "{1}{B}");
    assert_eq!(colored["chosen"]["card"], "Swamp");
    assert_ne!(colored["rule_id"], "generic");
}

#[test]
fn a_ruleset_can_distinguish_an_empty_opponent_hand_from_one_with_cards() {
    let main = json!({"your_turn":true,"step":"PRECOMBAT_MAIN","stack_empty":true});
    let mut request = game_request(vec![
        rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"})),
        rule("empty-hand", "priority", 100, json!({"all":[main.clone(),{"opponent_hand_count_at_most":0}]}),
             json!({"type":"pass"})),
    ]);
    request["turn_cap"] = json!(21);
    request["decks"][1]["main"] = json!({"Mountain":26,"Monastery Swiftspear":34});
    request["rulesets"][1]["rules"] = json!([
        rule("rival-keep", "mulligan", 100, json!({}), json!({"type":"keep"})),
        rule("rival-swiftspear", "priority", 150, main.clone(), json!({"type":"choose","card":"Monastery Swiftspear","zone":"hand","pick":"first"})),
        rule("rival-mountain", "priority", 100, main, json!({"type":"choose","card":"Mountain","zone":"hand","pick":"first"})),
        rule("rival-no-attack", "attackers", 100, json!({}), json!({"type":"done"})),
    ]);
    let result = simulate(request);
    let decisions = result["decisions"].as_array().unwrap();
    let first = decisions.iter().find(|row| row["seat"] == 0 && row["step"] == "PRECOMBAT_MAIN").unwrap();
    assert!(first["observation"]["opponent_hand_count"].as_u64().unwrap() > 0);
    assert_ne!(first["rule_id"], "empty-hand");
    assert!(decisions.iter().any(|row| row["rule_id"] == "empty-hand"
        && row["observation"]["opponent_hand_count"] == 0));
}

#[test]
fn general_removal_matches_a_visible_hasty_threat_and_its_legal_target() {
    let threat = json!({"controller":"opponent","type":"Creature","power_at_least":2,
                        "toughness_at_most":2,"keywords_all":["haste"]});
    let mut request = game_request(vec![
        rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"})),
        rule("remove", "priority", 200, json!({"stack_empty":true,"battlefield_count":{"filter":threat,"at_least":1}}),
             json!({"type":"choose","card":"Fatal Push","zone":"hand","pick":"first"})),
        rule("target-threat", "target", 200, json!({"source_card":"Fatal Push"}),
             json!({"type":"choose","battlefield":threat,"pick":"first"})),
    ]);
    request["turn_cap"] = json!(9);
    request["first"] = json!(1);
    request["decks"][0]["main"] = json!({"Swamp":34,"Fatal Push":26});
    request["rulesets"][0]["rules"].as_array_mut().unwrap().extend([
        rule("land", "priority", 300, json!({"your_turn":true,"step":"PRECOMBAT_MAIN"}), json!({"type":"choose","card":"Swamp","zone":"hand","pick":"first"})),
        rule("wait", "priority", 10, json!({}), json!({"type":"pass"})),
    ]);
    request["decks"][1]["main"] = json!({"Mountain":30,"Soul-Scar Mage":15,"Emberheart Challenger":15});
    for (name, should_match) in [("Emberheart Challenger", true), ("Soul-Scar Mage", false)] {
        request["rulesets"][1]["rules"] = json!([
            rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"})),
            rule("land", "priority", 300, json!({"your_turn":true,"step":"PRECOMBAT_MAIN"}), json!({"type":"choose","card":"Mountain","zone":"hand","pick":"first"})),
            rule("mage", "priority", 200, json!({"your_turn":true,"step":"PRECOMBAT_MAIN","stack_empty":true}), json!({"type":"choose","card":"Soul-Scar Mage","zone":"hand","pick":"first"})),
            rule("threat", "priority", 210, json!({"your_turn":true,"step":"PRECOMBAT_MAIN","stack_empty":true}), json!({"type":"choose","card":name,"zone":"hand","pick":"first"})),
            rule("wait", "priority", 10, json!({}), json!({"type":"pass"})),
        ]);
        let result = simulate(request.clone());
        let decisions = result["decisions"].as_array().unwrap();
        assert!(decisions.iter().any(|row| row["chosen"]["card"] == name));
        assert_eq!(decisions.iter().any(|row| row["rule_id"] == "remove"), should_match);
        if should_match {
            let target = decisions.iter().find(|row| row["rule_id"] == "target-threat").expect("multiple legal targets were offered");
            assert_eq!(target["observation"]["opponent_archetype"], serde_json::Value::Null);
            assert_eq!(target["chosen"]["card"], name);
            assert!(decisions.iter().any(|row| row["seat"] == 0 && row["observation"]["graveyard"].as_array().unwrap().iter()
                .any(|card| card["card"] == name && card["controller"] == "opponent")));
        }
    }
}

#[test]
fn keeps_best_matching_rule_when_an_earlier_answer_is_unavailable() {
    let request = game_request(vec![
        rule(
            "impossible",
            "priority",
            400,
            json!({}),
            json!({"type":"choose", "card":"Lightning Strike"}),
        ),
        rule(
            "pass",
            "priority",
            200,
            json!({"your_turn": false}),
            json!({"type":"pass"}),
        ),
        rule(
            "land",
            "priority",
            100,
            json!({"step":"PRECOMBAT_MAIN"}),
            json!({"type":"choose", "card":"Mountain", "pick":"first"}),
        ),
        rule(
            "tied",
            "priority",
            100,
            json!({"step":"PRECOMBAT_MAIN"}),
            json!({"type":"pass"}),
        ),
    ]);
    let outcome = simulate(request);
    let records = outcome["decisions"].as_array().unwrap();
    let decision = records.iter().find(|row| row["rule_id"] == "land").unwrap();
    assert_eq!(decision["chosen"]["card"], "Mountain");
    assert_eq!(decision["fallback"], false);
    assert_eq!(outcome["status"], "turn_limit");
    assert!(outcome["seen"][1]
        .as_array()
        .unwrap()
        .contains(&json!("Mountain")));
    assert!(!records.iter().any(|row| row["rule_id"] == "impossible"));
}

#[test]
fn sol_ac_005_applies_family_rules_with_exact_matchup_exceptions_and_blind_defaults() {
    let land = |card: &str| json!({"type":"prefer","card":card,"zone":"hand","pick":"first"});
    let mut request = game_request(vec![
        rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"})),
        rule("red-exception", "priority", 300, json!({"your_turn":true,"step":"PRECOMBAT_MAIN",
             "opponent_is_archetype":"mono-red-aggro"}), land("Island")),
        rule("aggro-base", "priority", 200, json!({"your_turn":true,"step":"PRECOMBAT_MAIN","any":[
             {"opponent_is_archetype":"mono-red-aggro"}, {"opponent_is_archetype":"selesnya-aggro"}
        ]}), land("Plains")),
        rule("blind-default", "priority", 100, json!({"your_turn":true,"step":"PRECOMBAT_MAIN"}), land("Plains")),
    ]);
    request["rulesets"][1]["rules"] = json!([rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"}))]);

    for (known, opponent, has_island, expected_rule, expected_card) in [
        (true, "mono-red-aggro", true, "red-exception", "Island"),
        (true, "mono-red-aggro", false, "aggro-base", "Plains"),
        (true, "selesnya-aggro", true, "aggro-base", "Plains"),
        (true, "mono-black-control", true, "blind-default", "Plains"),
        (false, "mono-red-aggro", true, "blind-default", "Plains"),
    ] {
        request["open_archetypes"] = json!(known);
        request["archetypes"][1] = json!(opponent);
        request["rulesets"][1]["archetype"] = json!(opponent);
        request["decks"][0]["main"] = if has_island { json!({"Plains":30,"Island":30}) } else { json!({"Plains":60}) };
        let result = simulate(request.clone());
        let decision = result["decisions"].as_array().unwrap().iter().find(|row|
            row["seat"] == 0 && row["decision"] == "priority" && row["step"] == "PRECOMBAT_MAIN"
        ).unwrap();
        assert_eq!(decision["observation"]["opponent_archetype"], if known { json!(opponent) } else { serde_json::Value::Null });
        assert_eq!(decision["rule_id"], expected_rule, "opponent {opponent}, declared {known}, Island {has_island}");
        assert_eq!(decision["chosen"]["card"], expected_card);
    }

    request["rulesets"][0]["profiles"] = json!([
        {"archetype":"mono-red-aggro","when":{"opponent_has_played":{"card":"Island"}}}
    ]);
    let result = simulate(request);
    let decisions = result["decisions"].as_array().unwrap();
    assert!(decisions.iter().any(|row| row["rule_id"] == "blind-default"
        && row["observation"]["opponent_archetype"].is_null()));
    assert!(decisions.iter().any(|row| row["rule_id"] == "red-exception"
        && row["observation"]["archetype_basis"] == "inferred"));
}

#[test]
fn records_seven_drawn_and_six_kept_after_one_mulligan() {
    let result = simulate(game_request(vec![
        rule(
            "mulligan",
            "mulligan",
            100,
            json!({"mulligans_at_most":0}),
            json!({"type":"mulligan"}),
        ),
        rule(
            "keep",
            "mulligan",
            100,
            json!({"mulligans_at_least":1}),
            json!({"type":"keep"}),
        ),
    ]));
    let hands = &result["hands"][0];
    assert_eq!(hands["initial_7"].as_array().unwrap().len(), 7);
    assert_eq!(hands["mulligan_draws"].as_array().unwrap().len(), 1);
    assert_eq!(hands["mulligan_draws"][0].as_array().unwrap().len(), 7);
    assert_eq!(hands["kept_pre_bottom"], hands["mulligan_draws"][0]);
    assert_eq!(hands["kept_post_bottom"].as_array().unwrap().len(), 6);
}

#[test]
fn pregame_view_does_not_disclose_rival_deck_or_archetype() {
    let mut original = game_request(vec![
        rule(
            "open",
            "mulligan",
            300,
            json!({"opponent_is_archetype":"azorius-control"}),
            json!({"type":"mulligan"}),
        ),
        rule(
            "default",
            "mulligan",
            100,
            json!({}),
            json!({"type":"keep"}),
        ),
    ]);
    let mut alternate = original.clone();
    alternate["decks"][1]["main"] = json!({"Forest":60});
    alternate["archetypes"][1] = json!("green");
    let left = simulate(original.clone());
    let right = simulate(alternate);
    assert_eq!(left["decisions"][0], right["decisions"][0]);
    assert_eq!(left["decisions"][0]["rule_id"], "default");
    original["open_archetypes"] = json!(true);
    assert_eq!(simulate(original)["decisions"][0]["rule_id"], "open");
}

#[test]
fn rejects_unknown_predicates_and_unverified_sideboards() {
    let input = game_request(vec![rule(
        "typo",
        "mulligan",
        100,
        json!({"hand_hass":"Mountain"}),
        json!({"type":"keep"}),
    )]);
    assert!(serde_json::from_value::<GameRequest>(input).is_err());
    let mut input = game_request(vec![]);
    input["decks"][0]["sideboard"] = json!({"No Card With This Name":1});
    let response = play(
        &playmat_engine::cards(),
        serde_json::from_value(input).unwrap(),
        None,
    );
    assert!(matches!(response, Err(ref error) if error.contains("Rust verified")));
}

#[test]
fn blind_profiles_need_positive_public_evidence() {
    let mut input = game_request(vec![rule(
        "use-profile",
        "mulligan",
        100,
        json!({"opponent_is_archetype":"azorius-control"}),
        json!({"type":"keep"}),
    )]);
    input["rulesets"][0]["profiles"] = json!([
        {"id":"empty", "when":{}},
        {"id":"my-hand", "when":{"hand_has":"Mountain"}},
        {"id":"absence", "when":{"not":{"opponent_has_played":{"card":"Lightning Strike"}}}},
        {"id":"azorius-control", "when":{"opponent_has_played":{"card":"Island"}}}
    ]);
    let first = simulate(input.clone());
    assert_eq!(
        first["decisions"][0]["observation"]["opponent_archetype"],
        serde_json::Value::Null
    );
    assert_eq!(first["profiles"][0]["archetype"], "azorius-control");
    input["prior_seen"][0] = json!(["Island"]);
    let next = simulate(input);
    assert_eq!(next["decisions"][0]["rule_id"], "use-profile");
}

#[test]
fn replays_the_same_prefix_and_changes_only_the_requested_prompt() {
    let mut request = game_request(Vec::new());
    let baseline = simulate(request.clone());
    let options = baseline["decisions"].as_array().unwrap();
    let index = options
        .iter()
        .position(|row| {
            row["seat"] == 0 && row["decision"] == "priority" && row["chosen"]["card"] == "Mountain"
        })
        .unwrap();
    let anchor = options[index]["id"].clone();
    request["override"] = json!({"decision_id":anchor,"then":{"type":"pass"}});
    let branch = simulate(request.clone());
    assert_eq!(branch["override_applied"], true);
    let branch_rows = branch["decisions"].as_array().unwrap();
    assert_eq!(&options[..index], &branch_rows[..index]);
    assert_eq!(
        branch_rows[index]["observation"],
        options[index]["observation"]
    );
    assert_eq!(branch_rows[index]["chosen"]["type"], "pass");
    request["override"]["then"] = json!({"type":"choose","card":"Island"});
    let illegal = simulate(request);
    assert_eq!(illegal["status"], "error");
    assert_eq!(illegal["override_applied"], false);
}

#[test]
fn revolt_uses_only_permanents_controlled_by_the_acting_seat_this_turn() {
    let land = "Evolving Wilds";
    let rules = vec![
        rule("keep", "mulligan", 100, json!({"revolt":false}), json!({"type":"keep"})),
        rule(
            "play-fetch",
            "priority",
            200,
            json!({"your_turn":true,"step":"PRECOMBAT_MAIN","revolt":false}),
            json!({"type":"choose","card":land,"zone":"hand","pick":"first"}),
        ),
        rule(
            "sacrifice-fetch",
            "priority",
            190,
            json!({"your_turn":true,"step":"PRECOMBAT_MAIN","revolt":false}),
            json!({"type":"choose","card":land,"zone":"battlefield","pick":"first"}),
        ),
        rule("revolt-active", "priority", 100, json!({"revolt":true}), json!({"type":"pass"})),
        rule("revolt-inactive", "priority", 100, json!({"revolt":false}), json!({"type":"pass"})),
    ];
    let mut request = game_request(rules.clone());
    request["decks"][0]["main"] = json!({"Evolving Wilds":30,"Swamp":30});
    request["decks"][1]["main"] = request["decks"][0]["main"].clone();
    request["rulesets"][1]["rules"] = json!(rules);

    let result = simulate(request);
    assert_eq!(result["status"], "turn_limit");
    let decisions = result["decisions"].as_array().unwrap();
    for (turn, controller) in [(1, 0), (2, 1)] {
        let sacrificed = decisions.iter().position(|d| {
            d["turn"] == turn && d["seat"] == controller && d["rule_id"] == "sacrifice-fetch"
        }).expect("the active bot can legally sacrifice its own fetch land");
        assert_eq!(decisions[sacrificed]["observation"]["revolt"], false);

        for (seat, revolt, rule_id) in [
            (controller, true, "revolt-active"),
            (1 - controller, false, "revolt-inactive"),
        ] {
            assert!(decisions[sacrificed + 1..].iter().any(|d| {
                d["turn"] == turn && d["seat"] == seat && d["rule_id"] == rule_id
                    && d["observation"]["revolt"] == revolt
            }), "only the departing permanent's controller has revolt");
        }

        assert!(decisions.iter().any(|d| {
            d["turn"] == turn + 1 && d["seat"] == controller && d["rule_id"] == "revolt-inactive"
                && d["observation"]["revolt"] == false
        }), "the controller's revolt resets at the start of the next turn");
    }
}

#[test]
fn fatal_push_destroys_a_three_mana_creature_only_with_revolt() {
    let fetch = "Evolving Wilds";
    let push = "Fatal Push";
    let creature = "Screaming Nemesis";
    let other_creature = "Monastery Swiftspear";
    let keep = rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"}));
    let pass = rule("pass", "priority", 0, json!({}), json!({"type":"pass"}));
    let main = json!({"your_turn":true,"step":"PRECOMBAT_MAIN"});
    let battlefield_has = |card: &str, controller: &str| {
        json!({"battlefield_count":{"filter":{"card":card,"controller":controller},"at_least":1}})
    };
    let ready = json!({"all":[main,{"stack_empty":true},
        battlefield_has(creature, "opponent"),
        battlefield_has(other_creature, "opponent"),
        {"any":[battlefield_has(fetch, "self"), {"revolt":true}]}
    ]});
    let mut request = game_request(vec![
        keep.clone(),
        rule(
            "play-fetch", "priority", 300,
            json!({"all":[main,{"battlefield_count":{"filter":{"card":fetch,"controller":"self"},"at_most":0}}]}),
            json!({"type":"choose","card":fetch,"zone":"hand","pick":"first"}),
        ),
        rule(
            "play-swamp", "priority", 200, main.clone(),
            json!({"type":"choose","card":"Swamp","zone":"hand","pick":"first"}),
        ),
        rule(
            "cast-push", "priority", 100, ready.clone(),
            json!({"type":"choose","card":push,"zone":"hand","pick":"first"}),
        ),
        rule(
            "target-nemesis", "target", 100, json!({"source_card":push}),
            json!({"type":"choose","card":creature,"controller":"opponent","pick":"first"}),
        ),
        pass.clone(),
    ]);
    request["decks"][0]["main"] = json!({"Swamp":30,"Evolving Wilds":10,"Fatal Push":20});
    request["decks"][1]["main"] = json!({"Mountain":30,"Screaming Nemesis":15,"Monastery Swiftspear":15});
    request["rulesets"][1]["rules"] = json!([
        keep,
        rule(
            "play-mountain", "priority", 200, main.clone(),
            json!({"type":"choose","card":"Mountain","zone":"hand","pick":"first"}),
        ),
        rule(
            "cast-nemesis", "priority", 100,
            json!({"all":[main,{"battlefield_count":{"filter":{"card":creature,"controller":"self"},"at_most":0}}]}),
            json!({"type":"choose","card":creature,"zone":"hand","pick":"first"}),
        ),
        rule(
            "cast-swiftspear", "priority", 90,
            json!({"all":[main,{"battlefield_count":{"filter":{"card":other_creature,"controller":"self"},"at_most":0}}]}),
            json!({"type":"choose","card":other_creature,"zone":"hand","pick":"first"}),
        ),
        pass,
    ]);
    request["first"] = json!(1);
    request["turn_cap"] = json!(12);

    let mut with_revolt = request.clone();
    with_revolt["rulesets"][0]["rules"].as_array_mut().unwrap().push(rule(
        "sacrifice-fetch", "priority", 150, ready,
        json!({"type":"choose","card":fetch,"zone":"battlefield","pick":"first"}),
    ));

    for (revolt, request) in [(false, request), (true, with_revolt)] {
        let result = simulate(request);
        assert_eq!(result["status"], "turn_limit");
        let decisions = result["decisions"].as_array().unwrap();
        let target_index = decisions.iter().position(|d| d["rule_id"] == "target-nemesis")
            .expect("Fatal Push can legally target the same creature before or after revolt");
        let target = &decisions[target_index];
        assert_eq!(target["seat"], 0);
        assert_eq!(target["chosen"]["card"], creature);
        assert_eq!(target["observation"]["revolt"], revolt);
        assert!(target["observation"]["battlefield"].as_array().unwrap().iter().any(|card| {
            card["card"] == creature && card["controller"] == "opponent" && card["mana_value"] == 3
        }));

        let resolved = decisions[target_index + 1..].iter().find(|d| {
            d["seat"] == 0 && d["turn"] == target["turn"] && d["step"] == target["step"]
                && d["decision"] == "priority" && d["observation"]["stack"].as_array().is_some_and(Vec::is_empty)
        }).expect("the active bot sees the result of Fatal Push in the same main phase");
        let contains_creature = |zone: &str| resolved["observation"][zone].as_array().unwrap()
            .iter().any(|card| card["card"] == creature && card["controller"] == "opponent");
        assert_eq!(contains_creature("battlefield"), !revolt);
        assert_eq!(contains_creature("graveyard"), revolt);
    }
}

#[test]
fn real_burn_target_displays_its_own_spell_and_selects_the_opponent() {
    let mut request = game_request(vec![
        rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"})),
        rule(
            "burn",
            "priority",
            100,
            json!({"stack_empty":true}),
            json!({"type":"choose","card":"Play with Fire"}),
        ),
        rule(
            "face",
            "target",
            100,
            json!({"source_card":"Play with Fire"}),
            json!({"type":"choose","player":"opponent"}),
        ),
    ]);
    request["decks"][0]["main"] = json!({"Mountain":30, "Play with Fire":30});
    let result = simulate(request);
    let decisions = result["decisions"].as_array().unwrap();
    let targeted = decisions
        .iter()
        .find(|row| row["rule_id"] == "face")
        .unwrap();
    assert_eq!(targeted["chosen"]["player"], "opponent");
    assert_eq!(targeted["observation"]["source_card"], "Play with Fire");
    assert!(decisions
        .iter()
        .any(|row| row["seat"] == 1 && row["observation"]["own_life"] == 18));
}

#[test]
fn ruleset_bots_crew_after_greasefang_resolves_before_declaring_attackers() {
    let fang = "Greasefang, Okiba Boss";
    let parhelion = "Parhelion II";
    let land = "Caves of Koilos";
    let keep = rule("keep", "mulligan", 100, json!({}), json!({"type":"keep"}));
    let mut request = game_request(vec![keep.clone()]);
    request["seed"] = json!(1);
    request["first"] = json!(1);
    request["turn_cap"] = json!(7);
    request["decks"][0]["main"] = json!({"Island":60});
    // Oversample fixture components so the real engine can draw and execute the combo quickly.
    request["decks"][1]["main"] = json!({"Caves of Koilos":30,"Greasefang, Okiba Boss":10,"Parhelion II":10,"Thoughtseize":10});
    let main = json!({"your_turn":true,"step":"PRECOMBAT_MAIN"});
    request["rulesets"][1]["rules"] = json!([
        keep,
        rule("land", "priority", 200, main.clone(), json!({"type":"choose","card":land,"zone":"hand","pick":"first"})),
        rule("seize", "priority", 190,
             json!({"all":[main.clone(),{"hand_has":parhelion}]}),
             json!({"type":"choose","card":"Thoughtseize","pick":"first"})),
        rule("myself", "target", 100, json!({"source_card":"Thoughtseize"}), json!({"type":"choose","player":"self"})),
        rule("discard", "cards", 100, json!({"source_card":"Thoughtseize"}),
             json!({"type":"choose","card":parhelion,"controller":"self","pick":"first"})),
        rule("fang", "priority", 195,
             json!({"all":[main,{"graveyard_count":{"filter":{"controller":"self","card":parhelion},"at_least":1}}]}),
             json!({"type":"choose","card":fang,"pick":"first"})),
        rule("return", "target", 100, json!({"source_card":fang}), json!({"type":"choose","card":parhelion,"pick":"first"})),
        rule("crew", "priority", 100,
             json!({"your_turn":true,"step":"BEGIN_COMBAT","stack_empty":true,
                    "not":{"battlefield_count":{"filter":{"controller":"self","card":parhelion,"type":"Creature"},"at_least":1}}}),
             json!({"type":"choose","card":parhelion,"zone":"battlefield","controller":"self","pick":"first"})),
        rule("attack", "attackers", 100, json!({}),
             json!({"type":"choose","card":parhelion,"zone":"battlefield","controller":"self","pick":"first"})),
    ]);

    let result = simulate(request);
    let decisions = result["decisions"].as_array().unwrap();
    let return_index = decisions.iter().position(|d| d["rule_id"] == "return")
        .expect("Greasefang offers Parhelion in the graveyard as a reanimation target");
    let crew_offset = decisions[return_index + 1..].iter().position(|d| d["rule_id"] == "crew")
        .expect("the active bot can crew after the trigger resolves while still in beginning of combat");
    let crew_index = return_index + 1 + crew_offset;
    let crew = &decisions[crew_index];
    assert_eq!(crew["turn"], decisions[return_index]["turn"]);
    assert_eq!(crew["seat"], 1);
    assert_eq!(crew["chosen"]["card"], parhelion);
    assert_eq!(crew["step"], "BEGIN_COMBAT");
    let attack_offset = decisions[crew_index + 1..].iter().position(|d| d["rule_id"] == "attack")
        .expect("the crewed Parhelion is a legal attacker that turn");
    let attack_index = crew_index + 1 + attack_offset;
    let attack = &decisions[attack_index];
    assert_eq!(attack["turn"], crew["turn"]);
    assert_eq!(attack["step"], "DECLARE_ATTACKERS");
    assert_eq!(attack["chosen"]["card"], parhelion);
    assert!(decisions[crew_index + 1..attack_index].iter().any(|d| {
        d["seat"] == 0 && d["step"] == "BEGIN_COMBAT" && d["decision"] == "priority"
            && d["observation"]["stack"].as_array().is_some_and(Vec::is_empty)
    }), "the other bot has a legal pre-attacker priority window too");
    let life_before_attack = attack["observation"]["opponent_life"].as_i64().unwrap();
    assert!(decisions[attack_index + 1..].iter().any(|d| {
        d["seat"] == 0 && d["turn"] == attack["turn"]
            && d["observation"]["own_life"].as_i64() == Some(life_before_attack - 13)
    }), "the attack deals five vehicle damage plus eight Angel damage");
}
