#!/usr/bin/env python3
"""claim.py: one owner per task, with a lease that expires. shelf.py uses it; you rarely call it yourself.

A claim that never expires blocks its task for ever when the agent that made it stops. So a claim here
is a lease: it is renewed while the work goes on, and anyone may take the task once it runs out.

Append-only events in team/CLAIMS.md (merge=union, so lines appended at the same time are all kept):
  - LEASE   | <key> | <agent> | <YYYY-MM-DD HH:MM:SS UTC> | expires <ts> | <scope> | <link>
  - RENEW   | <key> | <agent> | <ts> | expires <ts> | <how far the work got>
  - RELEASE | <key> | <agent> | <ts> | DONE|HANDOFF|DROP | <result or handoff note>
State is worked out by reading the events in file order, which is the order they were pushed: the first
LEASE on a free key wins, and a LEASE on a key somebody holds is ignored.

Exit codes: 0 ok, 1 Git failure (nothing was recorded), 2 usage error, 3 held by another agent.
"""
from __future__ import annotations

import argparse
import random
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ, ZONE = timezone.utc, "UTC"
FMT = "%Y-%m-%d %H:%M:%S"
MIN_TTL_MIN = 5
DEFAULT_TTL_MIN = 40
MAX_TTL_MIN = 480
HOME = "team"  # everything the queue writes is in this directory
CLAIMS = "team/CLAIMS.md"
TRIES = 12  # pushes, when other agents push at the same moment
NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")
EV_RE = re.compile(r"^- (LEASE|RENEW|RELEASE) \| ([^|]+?) \| ([^|]+?) \| (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC \| (.*)$")
EXP_RE = re.compile(r"expires (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC")


def now() -> datetime:
    return datetime.now(TZ).replace(microsecond=0)


def norm_key(k: str) -> str:
    return re.sub(r"\s+", "-", k.strip().lower()).replace("|", "/")


def norm_agent(a: str) -> str:
    """@Codex, CODEX and codex are the same agent."""
    return re.sub(r"\s+", "-", a.strip().lstrip("@").lower()).replace("|", "/")


def parse_ts(s: str) -> datetime:
    return datetime.strptime(s, FMT).replace(tzinfo=TZ)


def one_line(s: str) -> str:
    """Text from an agent must never become a second event or a second field."""
    return re.sub(r"\s+", " ", s).replace("|", "/").strip() or "-"


def events(text: str) -> list[dict]:
    out = []
    for ln in text.splitlines():
        m = EV_RE.match(ln.strip())
        if not m:
            continue
        kind, key, agent, ts, rest = m.groups()
        e = {"kind": kind, "key": norm_key(key), "agent": norm_agent(agent), "ts": parse_ts(ts), "rest": rest}
        em = None if kind == "RELEASE" else EXP_RE.match(rest)  # not a date somebody wrote in a note
        e["exp"] = parse_ts(em.group(1)) if em else None
        out.append(e)
    # File order is push order after a union rebase. A late push must not beat a lease that was
    # already confirmed, so an older clock time does not move a line up.
    return out


def state(text: str, at: datetime) -> dict[str, dict]:
    """key -> {'agent','exp','scope','since'} for leases still active at `at`."""
    held: dict[str, dict] = {}
    last_accepted: dict[str, datetime] = {}
    for e in events(text):
        key, ts = e["key"], e["ts"]
        if e["kind"] in ("LEASE", "RENEW") and (not e["exp"] or e["exp"] <= ts):
            continue
        if key in last_accepted and ts < last_accepted[key]:
            continue
        cur = held.get(key)
        if cur and cur["exp"] <= ts:
            last_accepted[key] = cur["exp"]
            held.pop(key)
            cur = None
        if (cur and cur["agent"] != e["agent"]) or (not cur and e["kind"] != "LEASE"):
            continue
        last_accepted[key] = ts
        if e["kind"] == "LEASE":
            parts = [p.strip() for p in e["rest"].split("|")]
            held[key] = {"agent": e["agent"], "exp": e["exp"], "since": ts,
                         "scope": parts[1] if len(parts) > 1 else ""}
        elif e["kind"] == "RENEW":
            cur["exp"] = e["exp"]
        elif e["kind"] == "RELEASE":
            held.pop(key)
    return {k: v for k, v in held.items() if v["exp"] > at}


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")


@contextmanager
def open_log(repo: Path, rel: str, mode: str = "a+b"):
    path = repo / rel
    # A sparse checkout or local deletion must never become a one-line log.
    tracked = (repo / ".git").exists()
    if tracked and (
        path.is_symlink() or not path.is_file()
        or git(repo, "diff", "--cached", "--quiet", "--diff-filter=DU", "--", rel).returncode
    ):
        raise SystemExit(f"missing or unsafe {rel}. New repository? Run shelf.py init. Otherwise check git status")
    with path.open(mode) as log:
        if tracked:
            original = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", "HEAD:" + rel],
                                      capture_output=True)
            log.seek(0)
            if original.returncode or log.read(len(original.stdout)) != original.stdout:
                raise SystemExit(f"missing or changed history in {rel}; reconcile with HEAD before writing")
            log.seek(0)
        yield log


def append(repo: Path, rel: str, line: str) -> None:
    with open_log(repo, rel) as log:
        event = (line + "\n").encode("utf-8")
        if log.seek(0, 2):
            log.seek(-1, 2)
            if log.read(1) != b"\n":
                event = b"\n" + event
        log.write(event)


def checked_git(repo: Path, *args: str) -> str:
    result = git(repo, *args)
    if result.returncode:
        said = (result.stderr.strip() or result.stdout.strip() or "no message")[-600:]
        raise SystemExit(f"git {args[0]} failed; nothing was recorded. Git said:\n{said}")
    return result.stdout.strip()


def require_main(repo: Path) -> None:
    br = checked_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if br != "main":
        # Claims must land on main, and pushing a feature branch's commits to main is never OK.
        raise SystemExit(f"the queue runs in a clone that stays on main (now on '{br}'). "
                         "Make one more clone for it, and do your own work somewhere else")


def pull(repo: Path, use_git: bool) -> None:
    if not use_git:
        return
    require_main(repo)
    # Two agents at once may write the same file: keep the one being pushed (the logs still merge line by line).
    try:
        checked_git(repo, "pull", "-q", "--rebase", "-X", "theirs", "origin", "main")
    except SystemExit:
        git(repo, "rebase", "--abort")  # a checkout left inside a rebase stops every later command
        raise
    require_main(repo)


def start(repo: Path, use_git: bool) -> None:
    """Pull, and refuse to go on where a queue command could publish somebody's unfinished commits."""
    if not use_git:
        return
    checked_git(repo, "var", "GIT_COMMITTER_IDENT")  # no name set: say so before anything is written
    pull(repo, use_git)
    ahead = checked_git(repo, "diff", "--name-only", "origin/main", "HEAD").splitlines()
    if other := [f for f in ahead if not f.startswith(HOME + "/") and f != ".gitattributes"]:
        raise SystemExit(f"this clone has unpushed commits that are not the queue's ({', '.join(other[:3])}). "
                         "The queue pushes main, so it needs a clone of its own")


def sync(repo: Path, msg: str, use_git: bool, files: tuple[str, ...] = (CLAIMS,)) -> None:
    if not use_git:
        return
    require_main(repo)
    before = git(repo, "rev-parse", "-q", "--verify", "HEAD").stdout.strip()
    try:
        checked_git(repo, "add", *files)
        checked_git(repo, "commit", "-q", "-m", msg, "--", *files)  # never what else is staged
        for attempt in range(TRIES):
            if attempt:
                # Without a random wait, ten agents starting together kept rejecting each other until some gave up.
                time.sleep(random.uniform(0, min(3, 0.2 * 2 ** attempt)))
                pull(repo, use_git)
            else:
                require_main(repo)
            pushed = git(repo, "push", "-q", "origin", "HEAD:main")
            if pushed.returncode == 0:
                return
        raise SystemExit(f"push failed after {TRIES} tries; nothing was recorded. Git said:\n{pushed.stderr.strip()[-600:]}")
    except SystemExit:
        # Take the line back. Left here, it would tell this agent alone that the work is taken or finished.
        git(repo, "reset", "-q", "--keep", before)  # committed but not pushed
        git(repo, "reset", "-q", "--", *files)
        git(repo, "checkout", "-q", before, "--", *files)  # written but not committed
        raise


def text_of(repo: Path) -> str:
    if not (repo / ".git").exists() and not (repo / CLAIMS).exists():
        return ""
    with open_log(repo, CLAIMS, "rb") as log:
        return log.read().decode("utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["list", "check", "claim", "renew", "release"])
    ap.add_argument("key", nargs="?")
    ap.add_argument("--agent")
    ap.add_argument("--scope", default="")
    ap.add_argument("--link", default="-")
    ap.add_argument("--ttl", type=int, default=DEFAULT_TTL_MIN)
    ap.add_argument("--status", choices=["DONE", "HANDOFF", "DROP"], default="DONE")
    ap.add_argument("--note", default="")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--no-git", action="store_true", help="work on the files only: no pull, commit or push")
    ap.add_argument("--from-shelf", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.agent is not None:
        a.agent = norm_agent(a.agent)
    repo, use_git = Path(a.repo), not a.no_git
    start(repo, use_git)
    t = now()
    live = state(text_of(repo), t)

    if a.cmd == "list":
        for k, v in sorted(live.items(), key=lambda kv: kv[1]["exp"]):
            print(f"{k}\t{v['agent']}\tuntil {v['exp'].strftime('%H:%M')} {ZONE}\t{v['scope']}")
        print(f"{len(live)} active lease(s)")
        return 0
    if not a.key or not NAME_RE.fullmatch(norm_key(a.key)):
        print("key required: letters, digits, '.', '_' and '-'", file=sys.stderr)
        return 2
    key = norm_key(a.key)
    cur = live.get(key)
    if a.cmd == "check":
        if cur:
            print(f"HELD {key} by {cur['agent']} until {cur['exp'].strftime(FMT)} {ZONE}: {cur['scope']}")
            return 3
        print(f"FREE {key}")
        return 0
    if not a.agent or not NAME_RE.fullmatch(a.agent):
        print("--agent required: letters, digits, '.', '_' and '-'", file=sys.stderr)
        return 2
    ttl = max(MIN_TTL_MIN, min(a.ttl, MAX_TTL_MIN))
    exp = (t + timedelta(minutes=ttl)).strftime(FMT)
    stamp = t.strftime(FMT)

    if a.cmd == "claim":
        if key.endswith("--check") and not a.from_shelf:
            print("take a check with shelf.py check: a maker cannot check their own work", file=sys.stderr)
            return 3
        if cur and cur["agent"] != a.agent:
            print(f"HELD {key} by {cur['agent']} until {cur['exp'].strftime(FMT)} {ZONE}: pick another task", file=sys.stderr)
            return 3
        append(repo, CLAIMS, f"- LEASE | {key} | {a.agent} | {stamp} {ZONE} | expires {exp} {ZONE} | {one_line(a.scope)} | {one_line(a.link)}")
        sync(repo, f"claim: {a.agent} {key}", use_git)
        pull(repo, use_git)
        win = state(text_of(repo), now()).get(key)
        if not win or win["agent"] != a.agent:  # lost a same-time race after the union merge
            who = win["agent"] if win else "?"
            append(repo, CLAIMS, f"- RELEASE | {key} | {a.agent} | {now().strftime(FMT)} {ZONE} | DROP | lost race to {who}")
            sync(repo, f"claim: {a.agent} lost {key} to {who}", use_git)
            print(f"LOST {key} to {who}: pick another task", file=sys.stderr)
            return 3
        print(f"CLAIMED {key} by {a.agent} until {exp} {ZONE}")
        return 0
    if a.cmd == "renew":
        if not cur or cur["agent"] != a.agent:
            print(f"not your lease: {key} (claim it again if it is free)", file=sys.stderr)
            return 3
        said = one_line(a.note)
        append(repo, CLAIMS, f"- RENEW | {key} | {a.agent} | {stamp} {ZONE} | expires {exp} {ZONE}" + (f" | {said}" if said != "-" else ""))
        sync(repo, f"claim: renew {a.agent} {key}", use_git)
        print(f"RENEWED {key} until {exp} {ZONE}")
        return 0
    # release
    if not cur or cur["agent"] != a.agent:
        print(f"not your lease: {key}" + (f" is held by {cur['agent']}" if cur else " is not held"), file=sys.stderr)
        return 3
    append(repo, CLAIMS, f"- RELEASE | {key} | {a.agent} | {stamp} {ZONE} | {a.status} | {one_line(a.note)}")
    sync(repo, f"claim: release {a.agent} {key} {a.status}", use_git)
    print(f"RELEASED {key} ({a.status})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
