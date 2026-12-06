#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
fork=${1:-"$HOME/Desktop/mtg-trainer/playmat"}
mode=${2:-}
case "$mode" in
    '') destination=/out/solving-engine ;;
    --replay) destination=/out/replay-native/solving-engine ;;
    --combat-priority) destination=/out/combat-priority/solving-engine ;;
    --ruleset-audit) destination=/out/ruleset-audit/solving-engine ;;
    --annex-audit) destination=/out/annex-audit/solving-engine ;;
    --output-dir)
        case "${3:-}" in
            ''|*[!a-z0-9_-]*) printf 'Indica un nombre de directorio dentro de .build\n' >&2; exit 1 ;;
        esac
        destination=/out/$3/solving-engine
        ;;
    *) printf 'Modo desconocido: %s\n' "$mode" >&2; exit 1 ;;
esac
revision=4f05857d4e2fcb73baab2acab888f1e1885e6b80
image=rust:1.94-slim-bookworm
actual=$(git -C "$fork" rev-parse HEAD)
if [ "$actual" != "$revision" ] || [ -n "$(git -C "$fork" status --porcelain --untracked-files=no -- rust)" ]; then
    printf 'Se requiere el código Rust limpio de Playmat en %s\n' "$revision" >&2
    exit 1
fi
fork=$(CDPATH= cd -- "$fork" && pwd)
mkdir -p "$root/.build/cargo-registry"
docker run --rm \
    --mount "type=bind,src=$root/engine,dst=/sources,readonly" \
    --mount "type=bind,src=$fork/rust,dst=/tmp/playmat/rust,readonly" \
    --mount "type=bind,src=$root/.build,dst=/out" \
    --mount "type=bind,src=$root/.build/cargo-registry,dst=/usr/local/cargo/registry" \
    "$image" sh -euc '
        cp -R /sources /tmp/engine
        export CARGO_TARGET_DIR=/out/target
        cargo test --locked --release --manifest-path /tmp/engine/Cargo.toml
        cargo build --locked --release --manifest-path /tmp/engine/Cargo.toml
        mkdir -p "$(dirname "$1")"
        cp /out/target/release/solving-engine "$1"
    ' build-engine "$destination"
