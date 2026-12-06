# Timing control interaction

The ruleset can wait for a public commitment or act when delaying would concede an advantage.

## Scenarios

- SOL-COM-01. A land has not become a creature. Saving targeted removal leaves it available until a creature target exists. An animated land on the battlefield is a distinct response window.
- SOL-COM-02. An early sole mana accelerator must be removed before its next use when it would unlock the opposing curve. After development, mana redundancy can change that priority.
- SOL-COM-03. A low-pressure board with a plausible land activation permits holding mana in the last main phase. Low life, a committed attacker, or a last safe window can instead justify acting immediately.
- SOL-COM-04. Selectors work for any offered interaction with the configured legality and target range. Rank a target only among offered options. Preserve the frozen strategy where the new conditions do not hold.

The parameterized candidate lives in `solving_mtg/control_commitment.py`. The engine scenarios `sol_ac_103_casts_after_manland_commitment_or_before_accelerator_mana` and `sol_ac_104_recognizes_a_public_spell_target_beneath_a_trigger` provide the fixed-position acceptance checks.

Compare one scheduling change per arm against the same frozen deck, sideboard, rules and play/draw. Read changed results and activation anchors. Reserve new seeds before accepting a refined candidate.
