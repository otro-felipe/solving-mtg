use playmat_engine::state::Game;
use playmat_engine::view::game_view;
use serde::Serialize;
use serde_json::{json, Value};
use std::io::{self, Write};

// Reuse Playmat's wire identity mapping from the same pinned checkout and build mount as the engine.
#[allow(dead_code)]
#[path = "../../playmat/rust/crates/playmat-host/src/ids.rs"]
mod ids;

#[derive(Serialize)]
struct Frame {
    cursor: usize,
    t: usize,
    kind: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    decision_id: Option<usize>,
    views: [Value; 2],
}

#[derive(Serialize)]
pub struct NativeReplay {
    version: u8,
    frames: Vec<Frame>,
}

#[derive(Serialize)]
struct StreamFrame<'a> {
    native_frame: &'a Frame,
}

enum Timeline<'a> {
    Inline(Vec<Frame>),
    Streaming { output: &'a mut dyn Write, previous: Option<Frame> },
}

pub struct Capture<'a> {
    names: [String; 2],
    ids: ids::Ids,
    timeline: Timeline<'a>,
}

impl<'a> Capture<'a> {
    pub fn new(id: &str, names: [String; 2], output: Option<&'a mut dyn Write>) -> Self {
        let players = (1..=2).map(|seat| format!("00000000-0000-4000-8000-{seat:012x}")).collect();
        Self {
            names,
            ids: ids::Ids::new(id, players),
            timeline: match output {
                Some(output) => Timeline::Streaming { output, previous: None },
                None => Timeline::Inline(Vec::new()),
            },
        }
    }

    pub fn frame(&mut self, game: &Game, kind: &'static str, decision_id: Option<usize>) -> io::Result<()> {
        let names = self.names.each_ref().map(String::as_str);
        self.ids.clear();
        let views = std::array::from_fn(|seat| {
            let mut view = self.ids.map(game, game_view(game, seat, &names));
            view["engine"] = json!("rust");
            // Match the Rust host so the renderer can follow the same card from hand to stack.
            if let Some(Value::Object(stack)) = view.get_mut("stack") {
                for (id, card) in stack {
                    if card.get("cardId").and_then(Value::as_str) == Some("?") {
                        card["cardId"] = json!(id);
                    }
                }
            }
            view
        });
        let previous = match &self.timeline {
            Timeline::Inline(frames) => frames.last(),
            Timeline::Streaming { previous, .. } => previous.as_ref(),
        };
        if kind == "state" && previous.is_some_and(|frame| frame.views == views) {
            return Ok(());
        }
        let cursor = previous.map_or(0, |frame| frame.cursor + 1);
        let frame = Frame { cursor, t: cursor * 250, kind, decision_id, views };
        match &mut self.timeline {
            Timeline::Inline(frames) => frames.push(frame),
            Timeline::Streaming { output, previous } => {
                crate::write_json_line(output, &StreamFrame { native_frame: &frame })?;
                *previous = Some(frame);
            }
        }
        Ok(())
    }

    pub fn finish(self) -> NativeReplay {
        let frames = match self.timeline {
            Timeline::Inline(frames) => frames,
            Timeline::Streaming { .. } => Vec::new(),
        };
        NativeReplay { version: 1, frames }
    }
}
