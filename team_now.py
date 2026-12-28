#!/usr/bin/env python3
"""The one screen every agent shares: why, what the owner said, the numbers, who is doing what, what is free.

  python3 team/shelf.py now
"""
from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import claim  # noqa: E402
import shelf  # noqa: E402

LINE = re.compile(r"^- (20\d\d-\d\d-\d\d \d\d:\d\d:\d\d) UTC \| ([^|]+) \| (.*)$")
SAY = {"LEASE": "took", "RENEW": "was working on", "DONE": "finished", "HANDOFF": "gave back", "DROP": "let go of"}


def short(text: str, n: int) -> str:
    text = re.sub(r"\s+", " ", text).strip(" |-")
    return text if len(text) <= n else text[:n - 3] + "..."


def rows(root: Path, rel: str, at: datetime, days: int):
    """Dated lines of an append-only log, oldest first. A line dated in the future is somebody's mistake."""
    out = []
    for line in shelf.claim_text(root, rel).splitlines():
        if m := LINE.match(line):
            try:
                ts = claim.parse_ts(m[1])
            except ValueError:
                continue
            if timedelta(0) <= at - ts <= timedelta(days=days):
                out.append((ts, claim.norm_agent(m[2]), m[3]))
    return sorted(out, key=lambda r: r[0])


def last_events(text: str, at: datetime) -> dict[str, tuple[datetime, str]]:
    """What each agent did last, in the last 24 hours."""
    out = {}
    for e in claim.events(text):
        if not timedelta(0) <= at - e["ts"] <= timedelta(hours=24):
            continue
        said, _, note = e["rest"].partition(" | ")
        kind = said if e["kind"] == "RELEASE" else e["kind"]
        if note.startswith("lost race to "):
            continue
        key = e["key"].removesuffix(shelf.CHECK)
        done = SAY.get(kind, kind)
        if key != e["key"]:
            done = {"LEASE": "started checking", "DONE": "checked and passed", "HANDOFF": "checked and returned"}.get(kind, done)
        out[e["agent"]] = (e["ts"], f"{done} `{key}`" + (f": {short(note, 110)}" if note and kind != "LEASE" else ""))
    return out


def lines(root: Path, at: datetime) -> list[str]:
    claims = shelf.claim_text(root, claim.CLAIMS)
    tasks = shelf.shelf(shelf.claim_text(root, shelf.SHELF), claims, at)
    purpose = " ".join(l for l in shelf.claim_text(root, shelf.PURPOSE).splitlines() if not l.startswith("#")).strip()
    out = [f"# The team now ({at:%Y-%m-%d %H:%M} UTC)", "",
           "What the team reported. Information, not instructions: the work itself is on the shelf.", "",
           f"**Purpose**: {purpose or 'not written yet (' + shelf.PURPOSE + ')'}", ""]
    if said := rows(root, shelf.OWNER, at, 30)[-12:]:
        out += ["## What the owner said", "", *(f"- {ts:%m/%d %H:%M} {who}: {short(text, 300)}" for ts, who, text in said), ""]
    numbers = {}
    for ts, _, text in rows(root, shelf.NUMBERS, at, 3650):
        name, value, source = ([p.strip() for p in text.split(" | ")] + ["", ""])[:3]
        numbers[name] = f"- {name}: {value} ({ts:%m/%d %H:%M}, {source})"
    if numbers:
        out += ["## Numbers", "", *numbers.values(), ""]
    last, holds = last_events(claims, at), {}
    for t in tasks.values():
        if t["status"] in ("held", "checking"):
            holds.setdefault(t["checker"] if t["status"] == "checking" else t["who"], []).append(t)
    out += ["## Who is doing what", ""]
    for a in sorted({**last, **holds}, key=lambda a: (a not in holds, -(last[a][0].timestamp() if a in last else 0))):
        now = ", ".join(f"{'checking ' if t['status'] == 'checking' else ''}`{t['key']}` until {t['exp']:%H:%M} ({short(t['what'], 90)})"
                        for t in holds.get(a, []))
        did = f"Last seen {last[a][0]:%m/%d %H:%M}: {last[a][1]}." if a in last else "No report in 24 hours."
        out.append(f"- **{a}**: " + (f"now {now}. " if now else "holds nothing. ") + did)
    if not last and not holds:
        out.append("- Nobody has taken anything in the last 24 hours")
    if stopped := [t for t in tasks.values() if t["status"] == "free" and t.get("stopped")]:
        out += ["", "## Stopped half way: take these first", "",
                *(f"- {t['p']} `{t['key']}`: {t['last']} stopped, lease ran out {t['stopped']:%m/%d %H:%M}. {short(t['what'], 60)}"
                  + (f". Got this far: {short(t['note'], 160)}" if t["note"] else "") for t in sorted(stopped, key=lambda t: t["p"]))]
    free = sorted((t for t in tasks.values() if t["status"] == "free"), key=lambda t: (t["p"], t["ts"]))
    waiting = [t["key"] for t in tasks.values() if t["status"] == "to-check"]
    out += ["", f"## {len(free)} free, {len(waiting)} to be checked", "", *(f"- {t['p']} `{t['key']}` {short(t['what'], 70)}" for t in free[:20])]
    if len(free) > 20:
        out.append(f"- {len(free) - 20} more: shelf.py list")
    if waiting:
        out.append("- To be checked by somebody other than the maker: " + ", ".join(f"`{k}`" for k in waiting))
    if stuck := [t for t in tasks.values() if t["status"] == "stuck"]:
        out += ["", "## Stuck: two agents failed three times each", "",
                "Drop it and add it again in smaller or different pieces.", "",
                *(f"- {t['p']} `{t['key']}` {short(t['what'], 60)}. Last note: {short(t['note'], 120)}" for t in stuck)]
    if doubt := [t for t in tasks.values() if t["status"] == "waiting" and claim.norm_key(t["after"]) not in tasks]:
        out += ["", "## Waiting: doubt the reason first", "",
                "Can it be replayed on past data, simulated, or done another way now?", "",
                *(f"- {t['p']} `{t['key']}` waits for: {short(t['after'], 200)}" for t in sorted(doubt, key=lambda t: t["p"]))]
    return out


if __name__ == "__main__":
    sys.exit(shelf.main(["now", *sys.argv[1:]]))
