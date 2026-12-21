#!/usr/bin/env python3
"""A local-only group worklog. Actor labels are not authenticated identities."""
import argparse
import json
import os
import re
import sqlite3
import sys
import unicodedata
from pathlib import Path

MAX_EVENT_BYTES = 16384
MAX_TEXT = 1000
KINDS = ("request", "claim", "note", "done", "blocked", "verified")
REQUIRED = {"id", "thread", "actor", "kind", "text"}
LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}\Z", re.ASCII)
ROOT = Path(__file__).resolve().parent


class Rejected(ValueError):
    """Input or transition is outside the local worklog format."""


def unique_object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise Rejected("duplicate JSON key")
        data[key] = value
    return data


def event_from(raw):
    if len(raw) > MAX_EVENT_BYTES:
        raise Rejected("event exceeds the input size limit")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise Rejected("expected one UTF-8 JSON event") from exc
    if not isinstance(data, dict) or data.keys() != REQUIRED:
        raise Rejected("event requires exactly id, thread, actor, kind, text")
    if any(not isinstance(value, str) for value in data.values()):
        raise Rejected("all event fields must be strings")
    if any(not LABEL.fullmatch(data[k]) for k in ("id", "thread", "actor")):
        raise Rejected("id, thread and actor must be simple labels (1 to 64 characters)")
    if data["kind"] not in KINDS:
        raise Rejected("unknown event kind")
    text = data["text"]
    if not 1 <= len(text) <= MAX_TEXT or not text.strip():
        raise Rejected("text must contain 1 to 1000 characters")
    if any(unicodedata.category(ch)[0] == "C" for ch in text):
        raise Rejected("text must be one line without control or format characters")
    return data


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def db_at(path):
    db = sqlite3.connect(path, isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS events (
        sequence INTEGER PRIMARY KEY,
        event_id TEXT UNIQUE NOT NULL,
        thread TEXT NOT NULL,
        actor TEXT NOT NULL,
        kind TEXT NOT NULL,
        payload TEXT NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS events_by_thread ON events(thread, sequence)")
    return db


def transition(rows, actor, kind):
    if not rows:
        if kind != "request":
            raise Rejected("a thread must start with a request")
        return
    if kind == "request":
        raise Rejected("this thread already has a request")
    if kind == "note":
        return
    latest = next(row for row in reversed(rows) if row["kind"] != "note")
    owner = next((row["actor"] for row in reversed(rows) if row["kind"] == "claim"), None)
    if kind == "claim" and latest["kind"] == "request":
        return
    if kind in ("done", "blocked") and latest["kind"] in ("claim", "blocked") and actor == owner:
        if not (kind == "blocked" and latest["kind"] == "blocked"):
            return
    if kind == "verified" and latest["kind"] == "done" and actor != owner:
        return
    raise Rejected("event does not match the thread state or claimed owner")


def post(db, data):
    body = encode(data)
    db.execute("BEGIN IMMEDIATE")
    try:
        prev = db.execute("SELECT payload FROM events WHERE event_id = ?", (data["id"],)).fetchone()
        if prev:
            if prev["payload"] != body:
                raise Rejected("event id was already used with different content")
            db.rollback()
            return False
        state = db.execute(
            "SELECT actor, kind FROM events WHERE thread = ? ORDER BY sequence", (data["thread"],)
        ).fetchall()
        transition(state, data["actor"], data["kind"])
        db.execute(
            "INSERT INTO events(event_id, thread, actor, kind, payload) VALUES(?, ?, ?, ?, ?)",
            (data["id"], data["thread"], data["actor"], data["kind"], body),
        )
        db.commit()
        return True
    except BaseException:
        db.rollback()
        raise


def show(db, thread=None, as_json=False):
    query = "SELECT sequence, payload FROM events"
    rows = db.execute(query + " ORDER BY sequence") if thread is None else db.execute(
        query + " WHERE thread = ? ORDER BY sequence", (thread,)
    )
    for row in rows:
        data = event_from(row["payload"].encode("utf-8"))
        if as_json:
            print(encode({"sequence": row["sequence"], **data}))
        else:
            print(f"{row['sequence']:>3}  {data['thread']}  [{data['kind']}]  {data['actor']}: {data['text']}")


def parser():
    cli = argparse.ArgumentParser(description="Local group chat for agents, agent teams, and agent swarms")
    subs = cli.add_subparsers(dest="command", required=True)
    demo = subs.add_parser("demo", help="play the fictional fixture in a disposable database")
    demo.add_argument("--json", action="store_true", help="print one JSON object per line")
    put = subs.add_parser("post", help="append one local event")
    put.add_argument("db", type=Path)
    put.add_argument("event", type=Path)
    read = subs.add_parser("show", help="read an existing local event log")
    read.add_argument("db", type=Path)
    read.add_argument("--thread")
    read.add_argument("--json", action="store_true", help="print one JSON object per line")
    return cli


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "demo":
            with (ROOT / "examples" / "storybook.jsonl").open("rb") as source:
                db = db_at(":memory:")
                try:
                    while raw := source.readline(MAX_EVENT_BYTES + 1):
                        post(db, event_from(raw))
                    show(db, as_json=args.json)
                finally:
                    db.close()
        elif args.command == "post":
            with args.event.open("rb") as source:
                data = event_from(source.read(MAX_EVENT_BYTES + 1))
            old_mask = os.umask(0o077)
            try:
                db = db_at(args.db)
                try:
                    print("recorded" if post(db, data) else "already recorded")
                finally:
                    db.close()
            finally:
                os.umask(old_mask)
        else:
            if args.thread is not None and not LABEL.fullmatch(args.thread):
                raise Rejected("thread filter must be a simple label")
            if not args.db.is_file():
                raise Rejected("local event log not found")
            db = sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            try:
                show(db, thread=args.thread, as_json=args.json)
            finally:
                db.close()
    except Rejected as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error):
        print("error: unable to read or write the local log", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
