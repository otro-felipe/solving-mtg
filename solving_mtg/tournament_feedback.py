"""Persist bounded feedback about a local tournament without opening its replay data."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
import sqlite3
from urllib.parse import urlencode

from .analytics import _json_bytes
from .tournament import MAX_ROUNDS


CATEGORIES = ("engine", "dsl", "ruleset", "mcp", "replay")
STATUSES = ("open", "confirmed", "resolved", "dismissed")
EVIDENCE = ("game_id", "decision_id", "frame", "tool_name", "call_id", "rule_id")
REPORT_FIELDS = ("reporter", "category", "title", "expected", "observed", "round_number", "training_id", "bot_id")
DATABASE = "feedback.sqlite3"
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
                             feedback_id=None, limit=10, cursor=None):
    if type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError("limit must be an integer from 1 to 30")
    scope = _scope(round_number, training_id, bot_id)
    criteria = {**scope, "category": category, "status": status, "feedback_id": _id("feedback_id", feedback_id)}
    if category is not None:
        _choice("category", category, CATEGORIES)
    if status is not None:
        _choice("status", status, STATUSES)
    fingerprint = sha256(_json_bytes([str(run.resolve()), criteria])).hexdigest()
    after = _after(cursor, fingerprint)
    if not run.is_dir():
        raise ValueError("Feedback requires an existing --run directory")
    if not (run / DATABASE).is_file():
        return {"rows": [], "next_cursor": None}
    filters = {key: value for key, value in criteria.items() if value is not None}
    conditions = ["sequence > :after", *(f"{key} = :{key}" for key in filters)]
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
        if all(current[key] == value for key, value in fields.items()):
            return _format(current)
        if expected_status is not None and current["status"] != expected_status:
            raise ValueError("Feedback status changed since the review was prepared")
        db.execute("""
            UPDATE feedback SET status = :status, reviewer = :reviewer, resolution = :resolution,
                follow_up = :follow_up, reviewed_at = :reviewed_at WHERE feedback_id = :feedback_id
        """, {**fields, "reviewed_at": _now(), "feedback_id": feedback_id})
        return _format(db.execute("SELECT * FROM feedback WHERE feedback_id = ?", (feedback_id,)).fetchone())
