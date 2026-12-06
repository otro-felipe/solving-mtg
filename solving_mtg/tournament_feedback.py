"""Persist bounded feedback about a local tournament without opening its replay data."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
from html import escape
import json
import os
import re
import sqlite3
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlencode

from .analytics import _json_bytes
from .tournament import MAX_ROUNDS, Tournament


CATEGORIES = ("engine", "dsl", "ruleset", "mcp", "replay")
STATUSES = ("open", "confirmed", "resolved", "dismissed")
EVIDENCE = ("game_id", "decision_id", "frame", "tool_name", "call_id", "rule_id")
REPORT_FIELDS = ("reporter", "category", "title", "expected", "observed", "round_number", "training_id", "bot_id")
DATABASE = "feedback.sqlite3"
FEEDBACK_DIRECTORY = "feedback"
FEEDBACK_DOCUMENT = "FEEDBACK.md"
IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}\Z")
ROUND_GAME = re.compile(rf"r([1-{MAX_ROUNDS}])-c[1-9]\d*-m[1-9]\d*-g[1-9]\d*\Z")
SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
    sequence INTEGER PRIMARY KEY, feedback_id TEXT NOT NULL UNIQUE,
    reporter TEXT NOT NULL, category TEXT NOT NULL, title TEXT NOT NULL,
    expected TEXT NOT NULL, observed TEXT NOT NULL,
    round_number INTEGER, training_id TEXT, bot_id TEXT,
    game_id TEXT, decision_id INTEGER, frame INTEGER, tool_name TEXT, call_id TEXT, rule_id TEXT,
    created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
    reviewer TEXT, resolution TEXT, follow_up TEXT, reviewed_at TEXT
)
"""


def _text(name, value, maximum):
    if isinstance(value, str):
        value = value.strip()
        if 1 <= len(value) <= maximum and value.isprintable():
            return value
    raise ValueError(f"{name} must be a single line of 1 to {maximum} characters")


def _id(name, value):
    if value is not None and (not isinstance(value, str) or not IDENTIFIER.fullmatch(value)):
        raise ValueError(f"{name} must be a reference ID")
    return value


def _choice(name, value, choices):
    if value not in choices:
        raise ValueError(f"{name} must be one of {', '.join(choices)}")
    return value


def _scope(round_number, training_id, bot_id):
    if round_number is not None and (type(round_number) is not int or not 1 <= round_number <= MAX_ROUNDS):
        raise ValueError(f"round_number must be between 1 and {MAX_ROUNDS}")
    if round_number is not None and training_id is not None:
        raise ValueError("Choose round_number or training_id")
    return {"round_number": round_number, "training_id": _id("training_id", training_id),
            "bot_id": _id("bot_id", bot_id)}


def _evidence(values):
    if not isinstance(values, dict) or values.keys() - set(EVIDENCE):
        raise ValueError("evidence accepts game_id, decision_id, frame, tool_name, call_id and rule_id")
    result = {field: values.get(field) for field in EVIDENCE}
    for field in ("game_id", "tool_name", "call_id", "rule_id"):
        _id(field, result[field])
    for field in ("decision_id", "frame"):
        value = result[field]
        if value is not None:
            if type(value) is not int or not 0 <= value <= 2_147_483_647:
                raise ValueError(f"{field} must be a nonnegative frame or decision index")
            if result["game_id"] is None:
                raise ValueError("evidence game_id is required with a decision_id or frame")
    if result["call_id"] is not None and result["tool_name"] is None:
        raise ValueError("tool_name is required with a call_id")
    if result["tool_name"] is not None and result["call_id"] is None and result["game_id"] is None:
        raise ValueError("tool_name requires a game_id or call_id")
    return result


@contextmanager
def _db(run, *, write=False):
    if not run.is_dir():
        raise ValueError("Feedback requires an existing --run directory")
    path = run / DATABASE
    if write:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"),
                                     uri=True, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute(SCHEMA)
            yield db
    except sqlite3.Error as error:
        raise OSError("Cannot access the local tournament feedback store") from error


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def report_tournament_feedback(run, *, reporter, category, title, expected, observed, evidence=None,
                               round_number=None, training_id=None, bot_id=None):
    references = _evidence({} if evidence is None else evidence)
    scope = _scope(round_number, training_id, bot_id)
    game = ROUND_GAME.fullmatch(references["game_id"] or "")
    if game and training_id is None:
        observed_round = int(game[1])
        if round_number is not None and round_number != observed_round:
            raise ValueError("round_number disagrees with the evidence game_id")
        scope["round_number"] = observed_round
    values = {"reporter": _text("reporter", reporter, 80), "category": _choice("category", category, CATEGORIES),
              "title": _text("title", title, 120), "expected": _text("expected", expected, 450),
              "observed": _text("observed", observed, 450), **scope, **references}
    feedback_id = "feedback-" + sha256(_json_bytes(values)).hexdigest()[:32]
    with _db(run, write=True) as db:
        inserted = db.execute("""
            INSERT INTO feedback (feedback_id, reporter, category, title, expected, observed,
                round_number, training_id, bot_id, game_id, decision_id, frame, tool_name, call_id, rule_id, created_at)
            VALUES (:feedback_id, :reporter, :category, :title, :expected, :observed,
                :round_number, :training_id, :bot_id, :game_id, :decision_id, :frame, :tool_name, :call_id,
                :rule_id, :created_at)
            ON CONFLICT (feedback_id) DO NOTHING
        """, {**values, "feedback_id": feedback_id, "created_at": _now()})
        status = db.execute("SELECT status FROM feedback WHERE feedback_id = ?", (feedback_id,)).fetchone()["status"]
    if bot_id is not None:
        _refresh_pilot_document(run, bot_id)
    return {"feedback_id": feedback_id, "status": status, "duplicate": inserted.rowcount == 0}


def _format(row):
    evidence = {key: row[key] for key in EVIDENCE if row[key] is not None}
    if row["round_number"] is not None and ROUND_GAME.fullmatch(row["game_id"] or ""):
        params = {"round": row["round_number"]}
        if row["frame"] is not None:
            params["frame"] = row["frame"]
        evidence["replay_path"] = f"/replay/{row['game_id']}?{urlencode(params)}"
    data = {field: row[field] for field in ("feedback_id", "created_at", "status", *REPORT_FIELDS)
            if row[field] is not None}
    if evidence:
        data["evidence"] = evidence
    if row["reviewer"] is not None:
        data["review"] = {field: row[field] for field in ("reviewer", "resolution", "follow_up", "reviewed_at")}
    return data


def _after(cursor, fingerprint):
    if cursor is None:
        return 0
    try:
        if not isinstance(cursor, str) or len(cursor) > 160:
            raise ValueError
        value = json.loads(urlsafe_b64decode(cursor))
        if value["filters"] != fingerprint or type(value["after"]) is not int or not 0 < value["after"] < 2**63:
            raise ValueError
    except (ValueError, TypeError, KeyError, UnicodeError, Base64Error) as error:
        raise ValueError("invalid cursor for this feedback query") from error
    return value["after"]


def list_tournament_feedback(run, *, category=None, status=None, round_number=None, training_id=None, bot_id=None,
                             reporter=None, feedback_id=None, limit=10, cursor=None, through_round=None):
    if type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError("limit must be an integer from 1 to 30")
    scope = _scope(round_number, training_id, bot_id)
    criteria = {**scope, "category": category, "status": status, "feedback_id": _id("feedback_id", feedback_id)}
    if reporter is not None:
        criteria["reporter"] = _text("reporter", reporter, 80)
    if category is not None:
        _choice("category", category, CATEGORIES)
    if status is not None:
        _choice("status", status, STATUSES)
    fingerprint_scope = [str(run.resolve()), criteria]
    if through_round is not None:
        _scope(through_round, None, None)
        fingerprint_scope.append(through_round)
    fingerprint = sha256(_json_bytes(fingerprint_scope)).hexdigest()
    after = _after(cursor, fingerprint)
    if not run.is_dir():
        raise ValueError("Feedback requires an existing --run directory")
    if not (run / DATABASE).is_file():
        return {"rows": [], "next_cursor": None}
    filters = {key: value for key, value in criteria.items() if value is not None}
    conditions = ["sequence > :after", *(f"{key} = :{key}" for key in filters)]
    if through_round is not None:
        conditions.append("round_number <= :through_round")
        filters["through_round"] = through_round
    with _db(run) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'feedback'").fetchone() is None:
            return {"rows": [], "next_cursor": None}
        rows = db.execute(f"SELECT * FROM feedback WHERE {' AND '.join(conditions)} ORDER BY sequence LIMIT :limit",
                          {**filters, "after": after, "limit": limit + 1}).fetchall()
    next_cursor = None
    if len(rows) > limit:
        next_cursor = urlsafe_b64encode(_json_bytes({"filters": fingerprint, "after": rows[limit - 1]["sequence"]})).decode()
    return {"rows": [_format(row) for row in rows[:limit]], "next_cursor": next_cursor}


def review_tournament_feedback(run, *, feedback_id, reviewer, status, resolution, follow_up, expected_status=None):
    if expected_status is not None:
        _choice("expected_status", expected_status, STATUSES)
    fields = {"status": _choice("status", status, STATUSES), "reviewer": _text("reviewer", reviewer, 80),
              "resolution": _text("resolution", resolution, 450), "follow_up": _text("follow_up", follow_up, 200)}
    _id("feedback_id", feedback_id)
    if not (run / DATABASE).is_file():
        raise ValueError("Unknown feedback_id")
    with _db(run, write=True) as db:
        current = db.execute("SELECT * FROM feedback WHERE feedback_id = ?", (feedback_id,)).fetchone()
        if current is None:
            raise ValueError("Unknown feedback_id")
        if any(current[key] != value for key, value in fields.items()):
            if expected_status is not None and current["status"] != expected_status:
                raise ValueError("Feedback status changed since the review was prepared")
            db.execute("""
                UPDATE feedback SET status = :status, reviewer = :reviewer, resolution = :resolution,
                    follow_up = :follow_up, reviewed_at = :reviewed_at WHERE feedback_id = :feedback_id
            """, {**fields, "reviewed_at": _now(), "feedback_id": feedback_id})
            current = db.execute("SELECT * FROM feedback WHERE feedback_id = ?", (feedback_id,)).fetchone()
        report = _format(current)
    if bot_id := report.get("bot_id"):
        _refresh_pilot_document(run, bot_id)
    return report


@contextmanager
def _document_lock(run):
    directory = run / FEEDBACK_DIRECTORY
    directory.mkdir(mode=0o700, exist_ok=True)
    descriptor = os.open(directory / ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "wb") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield directory


def _document_rows(run, *, bot_id=None):
    if not (run / DATABASE).is_file():
        return []
    condition = "WHERE bot_id = ?" if bot_id is not None else ""
    arguments = (bot_id,) if bot_id is not None else ()
    with _db(run) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'feedback'").fetchone() is None:
            return []
        rows = db.execute(
            f"SELECT * FROM feedback {condition} ORDER BY status NOT IN ('open', 'confirmed'), sequence", arguments,
        )
        return [_format(row) for row in rows]


def _markdown(text):
    return re.sub(r"([\\`*_\[\]~])", r"\\\1", escape(text, quote=False))


def _report_markdown(row):
    scope = f"Ronda {row['round_number']}" if 'round_number' in row else row.get("training_id", "Sin ronda")
    lines = ["", f"### {_markdown(row['title'])}", "",
             f"- Estado `{row['status']}` · Categoría `{row['category']}` · {_markdown(scope)}",
             f"- Reporte `{row['feedback_id']}` · {_markdown(row['reporter'])} · {row['created_at']}",
             f"- Esperado. {_markdown(row['expected'])}",
             f"- Observado. {_markdown(row['observed'])}"]
    evidence = row.get("evidence", {})
    references = [f"`{field}={evidence[field]}`" for field in EVIDENCE if field in evidence]
    if references:
        lines.append("- Evidencia. " + ", ".join(references))
    if review := row.get("review"):
        lines.extend([f"- Revisión de {_markdown(review['reviewer'])}. {_markdown(review['resolution'])}",
                      f"- Seguimiento. {_markdown(review['follow_up'])}"])
    return lines


def _write_document(path, lines):
    path.parent.mkdir(mode=0o700, exist_ok=True)
    draft = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            draft = handle.name
            handle.write("\n".join(lines) + "\n")
        os.replace(draft, path)
    finally:
        if draft is not None and os.path.exists(draft):
            os.unlink(draft)


def _bot_directory(bot_id):
    if bot_id in (".", ".."):
        return "%2E" * len(bot_id)
    return quote(bot_id, safe="")


def _write_pilot_document(directory, bot_id, rows):
    self_reporter = f"author:{bot_id}"
    author = [row for row in rows if row["reporter"] == self_reporter]
    reviewers = [row for row in rows if row["reporter"] != self_reporter]
    pending = sum(row["status"] in ("open", "confirmed") for row in rows)
    path = directory / _bot_directory(bot_id) / FEEDBACK_DOCUMENT
    lines = [f"# Feedback de {_markdown(bot_id)}", "",
             "Registro generado desde `feedback.sqlite3`. Registra correcciones mediante el MCP.", "",
             f"Pendientes de cierre (`open` o `confirmed`) **{pending} de {len(rows)}**.", "",
             "## Reportes del autor"]
    for row in author:
        lines.extend(_report_markdown(row))
    if not author:
        lines.extend(["", "Sin reportes del autor registrados."])
    lines.extend(["", "## Reportes de revisión"])
    for row in reviewers:
        lines.extend(_report_markdown(row))
    if not reviewers:
        lines.extend(["", "Sin reportes de revisión registrados."])
    _write_document(path, lines)
    return {"bot_id": bot_id, "path": path.relative_to(directory.parent).as_posix(),
            "author_reports": len(author), "review_reports": len(reviewers), "pending_reports": pending}


def _refresh_pilot_document(run, bot_id):
    with _document_lock(run) as directory:
        _write_pilot_document(directory, bot_id, _document_rows(run, bot_id=bot_id))


def export_tournament_feedback(run):
    """Regenerate a private operator index and one document for every registered pilot."""
    tournament = Tournament(run)
    bots = sorted(tournament.settings()["decks"])
    numbers = tournament.round_numbers()
    closed = [number for number in numbers if tournament._round(number)["status"] == "closed"]
    final_closed = numbers[-1] in closed
    with _document_lock(tournament.path) as directory:
        rows = _document_rows(tournament.path)
        pilots = [_write_pilot_document(directory, bot, [row for row in rows if row.get("bot_id") == bot])
                  for bot in bots]
        rounds = ", ".join(map(str, closed)) or "ninguna"
        lines = ["# Feedback del torneo", "", f"Rondas cerradas al exportar. {rounds}.", "",
                 "Revisión posterior a la final." if final_closed else "Revisión de un torneo en curso.", "",
                 "Lee el documento de cada piloto y prioriza los reportes `open` y `confirmed`."]
        lines.append("")
        for pilot in pilots:
            bot = pilot["bot_id"]
            lines.append(f"- [{_markdown(bot)}](./{quote(_bot_directory(bot))}/{FEEDBACK_DOCUMENT}) · "
                         f"{pilot['author_reports']} del autor · {pilot['review_reports']} de revisión · "
                         f"{pilot['pending_reports']} pendientes")
        other_rows = [row for row in rows if row.get("bot_id") not in bots]
        if other_rows:
            lines.extend(["", "## Reportes generales"])
            for row in other_rows:
                lines.extend(_report_markdown(row))
        index = directory / FEEDBACK_DOCUMENT
        _write_document(index, lines)
    return {"path": index.relative_to(tournament.path).as_posix(), "closed_rounds": closed,
            "final_closed": final_closed, "pilots": pilots}
