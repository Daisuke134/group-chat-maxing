#!/usr/bin/env python3
"""shelf.py: one shelf of work, shared by any mix of agents through one Git repository.

Nobody is assigned. Whoever is awake takes the next task and renews every 30 minutes. If they stop,
the lease runs out after 40 and the task is back on the shelf by itself: no watcher is needed.

  python3 team/shelf.py now                                 the one screen: purpose, words, numbers, who does what
  python3 team/shelf.py next  --agent ada                   take the best free task (or: next KEY)
                                                            5 or more wait for a check: every second time it is a check
  python3 team/shelf.py renew KEY --agent ada --note "how far it got"      still working: do this every 30 minutes
  python3 team/shelf.py done  KEY --agent ada --note "proof link"
  python3 team/shelf.py back  KEY --agent ada --note "what is done, what is left"
  python3 team/shelf.py check KEY --agent bob               take the check (never your own work)
  python3 team/shelf.py pass  KEY --agent bob --note "what you ran and saw"
  python3 team/shelf.py fail  KEY --agent bob --note "what is wrong"
  python3 team/shelf.py add   KEY --agent ada --p 1 --what "..." --until "how we know it is done"
  python3 team/shelf.py ask   KEY --agent ada --who "bob cy"        who should take it first, then second
  python3 team/shelf.py after KEY --agent ada --on OTHER-KEY        it cannot start before that ("-" clears it)
  python3 team/shelf.py after KEY --agent ada --on "2030-01-09 09:00, the sale ends" --tried "why this cannot be done now"
                                                            a date written like that puts it back on the shelf by itself
  python3 team/shelf.py drop  KEY --agent ada --note "why nobody should do this"
  python3 team/shelf.py say    --agent owner "what the owner said"           everyone reads it on the screen
  python3 team/shelf.py number NAME --agent ada --value 17 --source "where you read it"
  python3 team/shelf.py list
  python3 shelf.py init --repo PATH --purpose "why this team exists"        once per repository

There is no "later". A task is being worked on, or it waits for something named with `after`, or it is
free and somebody should take it now. One agent may hold several tasks at once.

Tasks are lines in team/SHELF.md. Leases and results are claim.py events in team/CLAIMS.md. Both are only
ever added to. Run it in a clone that stays on main and that nobody else works in.
Three failed tries by one agent: that agent is not offered the task again. Two such agents: stuck.
Exit codes: 0 ok, 1 Git failure, 2 usage error, 3 not possible now, 4 nothing for you.
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.dont_write_bytecode = True  # no __pycache__ in the team's repository
sys.path.insert(0, str(Path(__file__).resolve().parent))
import claim  # noqa: E402

SHELF = "team/SHELF.md"
PURPOSE = "team/PURPOSE.md"
OWNER = "team/OWNER.md"  # what the owner said, dated
NUMBERS = "team/NUMBERS.md"
HATS = ("plan", "build", "check", "ship", "measure")
TTL = 40  # agents renew every 30 minutes; 10 minutes of grace
TRIES = 3
TAKEOVER = timedelta(minutes=15)  # no answer from the agents asked first: whoever is awake takes it over
TRIED = " / cannot be done now because: "  # every wait on time or on a person says why it cannot be done now
MANY = 5  # this many finished tasks waiting: `next` hands out checks too
CHECK = "--check"
FIELDS = ("key", "p", "hat", "ts", "by", "what", "until", "link")
KEY_RE = claim.NAME_RE
FILES = {
    SHELF: "# The shelf\n\nEvery task of this team. shelf.py adds lines here; do not edit or delete them by hand.\n\n",
    claim.CLAIMS: "# Claims\n\nWho took what, and how it ended. shelf.py adds lines here; do not edit or delete them by hand.\n\n",
    OWNER: "# What the owner said\n\nshelf.py say adds lines here.\n\n",
    NUMBERS: "# Numbers\n\nshelf.py number adds lines here. The newest line of each name counts.\n\n",
}
UNION = "team/*.md merge=union text eol=lf\nteam/PURPOSE.md !merge\n"


def timestamp(stamp: str):
    stamp = stamp.removesuffix(" " + claim.ZONE)
    try:
        return claim.parse_ts(stamp if stamp.count(":") == 2 else stamp + ":00")
    except ValueError:
        return None


def tasks(text: str, at=None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.removeprefix("- ").split(" | ")]
        if parts[0] == "TASK" and len(parts) == len(FIELDS) + 1:
            t = dict(zip(FIELDS, parts[1:]))
            t["key"] = claim.norm_key(t["key"])
            out.setdefault(t["key"], {**t, "status": "free", "who": "", "last": "", "fails": {}, "note": "", "ask": [], "after": ""})
        elif parts[0] == "DROP" and len(parts) >= 5 and claim.norm_key(parts[1]) in out:
            dropped = timestamp(parts[3])
            if at is None or dropped is None or dropped <= at:
                out[claim.norm_key(parts[1])].update(status="dropped", who=parts[2], note=parts[4], finished_at=dropped)
        elif parts[0] == "ASK" and len(parts) >= 3 and claim.norm_key(parts[1]) in out:
            t = out[claim.norm_key(parts[1])]
            t["ask"] = [claim.norm_agent(a) for a in parts[2].split()]
            t["asked_at"] = parts[4] if len(parts) >= 5 else t["ts"]
        elif parts[0] == "AFTER" and len(parts) >= 3 and claim.norm_key(parts[1]) in out:
            t = out[claim.norm_key(parts[1])]
            after = "" if parts[2] == "-" else parts[2]
            if at is not None:
                when = timestamp(parts[4]) if len(parts) >= 5 else None
                if when and when > at:
                    continue
                if after != t["after"]:
                    t.setdefault("after_changes", []).append((after, when))
            t["after"] = after
    return out


# Only dates that mean the same day everywhere: 2030-01-09, 2030/1/9 and 1月9日. 1/9 is September in half the world.
WHEN = re.compile(r"(?<![\d./-])(?:(?P<y>20\d\d)[-/](?P<m>\d{1,2})[-/](?P<d>\d{1,2})"
                  r"|(?P<m2>1[0-2]|[1-9])月(?P<d2>3[01]|[12]\d|[1-9])日)(?![\d/])(?:[ T](?P<h>[01]?\d|2[0-3]):(?P<mi>[0-5]\d))?")


def ripe(t: dict, at) -> bool:
    """A wait that is already over: the last date it names has passed."""
    if t["status"] != "waiting":
        return False
    first = re.sub(r"\([^)]*\)|（[^）]*）", "", t["after"].split(TRIED)[0])  # a date in brackets tells why, not when
    days = []
    for m in WHEN.finditer(first):
        try:
            day = datetime(int(m["y"] or at.year), int(m["m"] or m["m2"]), int(m["d"] or m["d2"]), tzinfo=at.tzinfo)
        except ValueError:
            return False
        if not m["y"] and abs(at - day) > timedelta(days=180):  # no year is written: January, read in December, is next year
            day = day.replace(year=day.year + (1 if day < at else -1))
        # A day without a clock time is over when the day is.
        days.append(day + (timedelta(hours=int(m["h"]), minutes=int(m["mi"])) if m["h"] else timedelta(days=1)))
    return bool(days) and max(days) <= at


def mark_waiting(out: dict[str, dict], at) -> None:
    """Resolve dependencies once every task has been replayed at the same cutoff."""
    for t in out.values():
        first = out.get(claim.norm_key(t["after"])) if t["after"] else None
        if t["status"] == "free" and t["after"] and not (first and first["status"] in ("to-check", "checking", "done", "dropped")):
            t["status"] = "waiting"
            if not first and ripe(t, at):
                t["status"] = "free"


def available_since(t, out):
    """Each wait ends at the next AFTER change or an earlier prerequisite completion."""
    start = timestamp(t["ts"])
    changes = t.pop("after_changes", [])
    for i, (after, began) in enumerate(changes):
        if not after:
            continue
        finished = out.get(claim.norm_key(after), {}).get("finished_at")
        if finished and began and finished <= began:
            continue  # The prerequisite was already met.
        end = changes[i + 1][1] if i + 1 < len(changes) else finished
        if finished and end:
            end = min(end, finished)
        if end is None or (began and end < began):
            start = None  # No reliable release time until another real wait ends.
        else:
            start = max(start, end) if start else end
    return start


def shelf(shelf_text: str, claims_text: str, at) -> dict[str, dict]:
    """Every task with its status now: free, waiting, held, to-check, checking, stuck, done or dropped."""
    out = tasks(shelf_text, at)
    held: dict[str, dict] = {}
    last_accepted = {}
    registered = {}
    dropped = {}
    for key, t in out.items():
        # Replay up to DROP to find an earlier submission that survived review.
        if t["status"] == "dropped" and t["finished_at"]:
            dropped[key] = t
            out[key] = dict(t, status="free", who="", fails={})
        stamp = t["ts"].removesuffix(" " + claim.ZONE)
        registered[key] = stamp + ":00" if len(stamp) == 16 else stamp

    def fail(key: str, agent: str) -> None:
        t = out[key]
        t["fails"][agent] = t["fails"].get(agent, 0) + 1

    def expire(key: str, now) -> None:
        h = held.get(key)
        if h and h["exp"] <= now:
            held.pop(key)
            last_accepted[key] = h["exp"]
            # A previous use of the key matters only if still held at registration.
            if not key.endswith(CHECK) and h["exp"].strftime(claim.FMT) > registered[key]:
                fail(key, h["agent"])
                out[key]["stopped"] = h["exp"]

    for e in claim.events(claims_text):
        key = e["key"]
        base = key.removesuffix(CHECK)
        if e["ts"] > at or base not in out or out[base]["status"] == "dropped":
            continue
        if base in dropped and e["ts"] > dropped[base]["finished_at"]:
            continue
        t, checking = out[base], key.endswith(CHECK)
        if e["kind"] in ("LEASE", "RENEW") and (not e["exp"] or e["exp"] <= e["ts"]):
            continue
        before = e["ts"].strftime(claim.FMT) < registered[base]
        if not checking and t["status"] != "free":
            continue  # A work lease cannot start during review and survive a return.
        if checking and (t["status"] != "to-check" or e["agent"] == t["who"] or e["ts"] < t["finished_at"]):
            continue  # Only another agent can check the current submission.
        # A delayed push cannot undo an accepted event or a lease expiry.
        if key in last_accepted and e["ts"] < last_accepted[key]:
            continue
        expire(key, e["ts"])
        h = held.get(key)
        if (h and h["agent"] != e["agent"]) or (not h and e["kind"] != "LEASE"):
            continue
        last_accepted[key] = e["ts"]
        if e["kind"] == "LEASE":
            held[key] = {"agent": e["agent"], "exp": e["exp"]}
            if not checking and not before:
                t["last"] = e["agent"]
                t.pop("stopped", None)
        elif e["kind"] == "RENEW":
            h["exp"] = e["exp"]
            if not checking and (said := e["rest"].partition(f" {claim.ZONE} | ")[2]):
                t["note"] = f"{e['agent']}: {said}"  # how far it got, for whoever takes over
        elif e["kind"] == "RELEASE":
            held.pop(key)
            if before:
                continue
            result, _, note = e["rest"].partition(" | ")
            if checking:
                if result == "DONE":
                    t.update(status="done", checker=e["agent"], note=note)
                elif result == "HANDOFF":
                    last_accepted[base] = e["ts"]  # Reject work from before this return, even if pushed later.
                    fail(base, t["who"])
                    t.pop("finished_at", None)
                    t.update(status="free", who="", note=note)
            else:
                t["note"] = note
                if result == "DONE":
                    t.update(status="to-check", who=e["agent"], finished_at=e["ts"])
                elif result == "HANDOFF":
                    fail(base, e["agent"])
    for key in list(held):
        expire(key, at)
    for key, original in dropped.items():
        original["finished_at"] = out[key].get("finished_at", original["finished_at"])
        out[key] = original
    for key, t in out.items():
        if key in held and t["status"] == "free":
            t.update(status="held", who=held[key]["agent"], exp=held[key]["exp"])
        elif key + CHECK in held and t["status"] == "to-check":
            t.update(status="checking", checker=held[key + CHECK]["agent"], exp=held[key + CHECK]["exp"])
        elif t["status"] == "free" and sum(n >= TRIES for n in t["fails"].values()) > 1:
            t["status"] = "stuck"
    mark_waiting(out, at)
    for key, t in out.items():
        if t["status"] in ("free", "stuck") and t["p"] in ("P0", "P1"):
            start = t["available_at"] = available_since(t, out)
            asked = timestamp(t.get("asked_at", t["ts"]))
            if t["status"] != "free" or not start or not asked:
                continue
            if t.get("stopped") and t["ask"] and asked > t["stopped"]:
                del t["stopped"]  # somebody new was asked after it stopped: they get their 15 minutes
            # Handing it back or letting it run out starts the 15 minutes again.
            start = max(start, last_accepted.get(key, start))
            t["overdue"] = at - max(start, asked) > TAKEOVER
    return out


def pick(all_: dict[str, dict], agent: str, hat: str | None, skip: set[str] = frozenset()) -> dict | None:
    free = [t for t in all_.values() if t["status"] == "free" and t["key"] not in skip and t["fails"].get(agent, 0) < TRIES
            and hat in (None, t["hat"])]
    # In 41 hours on our own team work stopped half way 29 times. It was picked up a median 94 minutes later, once
    # after 15 hours, and only 6 times by someone else: back on the shelf it looked like any other free task.
    turn = lambda t: (0 if agent in t["ask"] or t.get("overdue") or (t.get("stopped") and t["p"] in ("P0", "P1"))
                      or (t["p"] == "P0" and not t["ask"]) else 2 if t["ask"] else 1)
    return min(free, key=lambda t: (turn(t), t["p"], not t.get("stopped"), t["ts"]), default=None)


def pick_check(all_: dict[str, dict], claims_text: str, agent: str, idle: bool = False) -> dict | None:
    """Someone else's finished work, offered every second time while MANY wait, and always when nothing else is
    free. When `next` offered only new work, finished work piled up unchecked."""
    waiting = [t for t in all_.values() if t["status"] == "to-check" and t["who"] != agent]
    leases = [e["key"] for e in claim.events(claims_text) if e["kind"] == "LEASE" and e["agent"] == agent]
    if not idle:
        if len(waiting) < MANY or (leases and leases[-1].endswith(CHECK)):
            return None
        # Urgent work asked of you goes first, but not while twice MANY wait.
        if len(waiting) < 2 * MANY and any(t["status"] == "free" and t["p"] == "P0" and agent in t["ask"] for t in all_.values()):
            return None
    # In the order of the log, not by the clock: a check, a repair and the next check can share one second.
    seen = set()
    for e in claim.events(claims_text):
        base = e["key"].removesuffix(CHECK)
        if e["kind"] == "LEASE" and e["agent"] == agent and e["key"].endswith(CHECK):
            seen.add(base)
        elif e["kind"] == "RELEASE" and e["key"] == base and e["rest"].startswith("DONE"):
            seen.discard(base)  # handed in again
    return min((t for t in waiting if t["key"] not in seen), key=lambda t: (t["p"], t["ts"]), default=None)


clean = claim.one_line


def line_of(t: dict) -> str:
    return "- TASK | " + " | ".join(clean(str(t[f])) for f in FIELDS)


def claim_text(repo: Path, rel: str) -> str:
    p = repo / rel
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""


def show(t: dict) -> str:
    who = f" {t['checker'] if t['status'] == 'checking' else t['who']}" if t["who"] else ""
    until = f" until {t['exp'].strftime('%H:%M')}" if t.get("exp") else ""
    if t["ask"] and t["status"] == "free":
        who = " first " + ", then ".join(t["ask"])
    if t["status"] == "waiting":
        who = f": {t['after']}"
    return f"{t['p']} {t['key']}  [{t['status']}{who}{until}]  {t['hat']}  {t['what'][:110]}"


def init(repo: Path, use_git: bool, purpose: str) -> int:
    """Make the team's files, copy the program next to them and push. Works in a repository with no commit yet."""
    if use_git:
        claim.checked_git(repo, "var", "GIT_COMMITTER_IDENT")
        claim.checked_git(repo, "fetch", "-q", "origin")
        remote = claim.git(repo, "rev-parse", "-q", "--verify", "origin/main").returncode == 0
        if claim.git(repo, "rev-parse", "-q", "--verify", "HEAD").returncode == 0:
            claim.start(repo, use_git) if remote else claim.require_main(repo)
        elif remote:
            claim.checked_git(repo, "checkout", "-q", "-B", "main", "origin/main")
        else:
            claim.checked_git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    if (repo / SHELF).exists() and not (use_git and claim.git(repo, "cat-file", "-e", f"HEAD:{SHELF}").returncode):
        if use_git:  # the first try may have been refused after its commit
            claim.checked_git(repo, "push", "-q", "-u", "origin", "HEAD:main")
        print(f"{SHELF} is already here. Nothing to do")
        return 0
    if not purpose.strip():
        print("--purpose required: one sentence on why this team exists. Every agent reads it", file=sys.stderr)
        return 2
    here = Path(__file__).resolve().parent
    new = {**FILES, PURPOSE: clean(purpose) + "\n",
           **{f"team/{n}": (here / n).read_text(encoding="utf-8") for n in ("shelf.py", "claim.py", "team_now.py")}}
    home = repo / "team"
    if in_the_way := sorted(f"team/{p.name}" for p in (home.iterdir() if home.exists() else ())
                            if p.name != "__pycache__" and claim_text(repo, f"team/{p.name}") != new.get(f"team/{p.name}")):
        print(f"team/ already has other files: {', '.join(in_the_way[:5])}. The queue needs that folder for itself: "
              "use a separate small repository", file=sys.stderr)
        return 2
    home.mkdir(exist_ok=True)
    for rel, text in new.items():
        if not (repo / rel).exists():
            (repo / rel).write_bytes(text.encode("utf-8"))
    attributes = claim_text(repo, ".gitattributes")
    if UNION not in attributes:
        (repo / ".gitattributes").write_bytes((attributes + ("\n" if attributes and not attributes.endswith("\n") else "") + UNION).encode("utf-8"))
    if use_git:
        claim.checked_git(repo, "add", ".gitattributes", *new)
        claim.checked_git(repo, "commit", "-q", "-m", "shelf: set up the team's queue", "--", ".gitattributes", *new)
        claim.checked_git(repo, "push", "-q", "-u", "origin", "HEAD:main")
    print("READY. Next: python3 team/shelf.py add KEY --agent YOU --what \"...\" --until \"...\"\n"
          "Then paste AGENTS-SNIPPET.md into your AGENTS.md, so that every agent knows how to use it")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["now", "next", "renew", "done", "back", "check", "pass", "fail", "add", "ask", "after", "drop",
                                    "say", "number", "list", "init"])
    ap.add_argument("key", nargs="?", metavar="KEY", help="the task. For say: the words. For number: its name")
    ap.add_argument("--agent", help="your name. Every running agent needs its own")
    ap.add_argument("--hat", choices=HATS, help="add: what kind of work it is (build). next: only this kind")
    ap.add_argument("--p", type=int, choices=(0, 1, 2, 3), default=2, help="add: 0 today, 1 this week, 2 when free, 3 some day")
    ap.add_argument("--what", help="add: the work, so that an agent who knows nothing else can start")
    ap.add_argument("--until", help="add: how somebody else can see that it is done")
    ap.add_argument("--who", help="add, ask: who takes it first, then second")
    ap.add_argument("--on", help="after: the key it depends on, or words for something outside the shelf")
    ap.add_argument("--tried", help="after: why this cannot be replayed, simulated or done another way now")
    ap.add_argument("--link", default="-")
    ap.add_argument("--note", default="")
    ap.add_argument("--value", help="number: the number")
    ap.add_argument("--source", help="number: where you read it")
    ap.add_argument("--purpose", default="", help="init: why this team exists")
    ap.add_argument("--all", action="store_true", help="list: done and dropped tasks too")
    ap.add_argument("--ttl", type=int, default=TTL, help=argparse.SUPPRESS)
    ap.add_argument("--no-check", action="store_true", help="next: only new work, never a check")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--no-git", action="store_true", help="work on the files only: no pull, commit or push")
    a = ap.parse_intermixed_args(argv)  # before Python 3.13 parse_args refuses KEY after an option
    repo, use_git = Path(a.repo), not a.no_git

    def stop(msg: str, code: int = 3) -> int:
        print(msg, file=sys.stderr)
        return code

    if use_git:
        top = claim.git(repo, "rev-parse", "--show-toplevel")
        if top.returncode:
            return stop(f"{repo} is not a Git repository", 2)
        repo = Path(top.stdout.strip())
    if a.cmd == "init":
        return init(repo, use_git, a.purpose)
    if a.cmd not in ("list", "now"):
        if not a.agent or not claim.NAME_RE.fullmatch(claim.norm_agent(a.agent)):
            return stop("--agent required: letters, digits, '.', '_' and '-'", 2)
        a.agent = claim.norm_agent(a.agent)
    if a.cmd not in ("list", "now", "next") and not a.key:
        return stop("key required", 2)
    if a.key and a.cmd not in ("say", "number") and not KEY_RE.fullmatch(claim.norm_key(a.key)):
        return stop("a key is letters, digits, '.', '_' and '-'", 2)
    if a.cmd in ("done", "back", "pass", "fail", "drop") and not a.note.strip():
        return stop("--note required: the proof, what is left, or why", 2)
    claim.start(repo, use_git)
    at = claim.now()
    stamp = at.strftime(claim.FMT) + " " + claim.ZONE

    def read() -> dict[str, dict]:
        return shelf(claim_text(repo, SHELF), claim_text(repo, claim.CLAIMS), claim.now())

    def write(msg: str, *lines: str, rel: str = SHELF) -> None:
        for line in lines:
            claim.append(repo, rel, line)
        claim.sync(repo, msg, use_git, (rel,))

    if a.cmd == "now":
        import team_now
        print("\n".join(team_now.lines(repo, at)))
        return 0
    if a.cmd == "say":
        write(f"shelf: {a.agent} said", f"- {stamp} | {a.agent} | {clean(a.key)}", rel=OWNER)
        print("SAID. It is on everyone's screen")
        return 0
    if a.cmd == "number":
        if not a.value or not a.source:
            return stop("number needs --value and --source: where you read it", 2)
        write(f"shelf: {clean(a.key)}", f"- {stamp} | {a.agent} | {clean(a.key)} | {clean(a.value)} | {clean(a.source)}", rel=NUMBERS)
        print(f"NUMBER {clean(a.key)} = {clean(a.value)}")
        return 0
    all_ = read()

    if a.cmd == "list":
        order = ("held", "checking", "to-check", "stuck", "free", "waiting") + (("done", "dropped") if a.all else ())
        for t in sorted((t for t in all_.values() if t["status"] in order),
                        key=lambda t: (order.index(t["status"]), t["p"], t["ts"])):
            print(show(t))
        print(" ".join(f"{s}={sum(t['status'] == s for t in all_.values())}"
                       for s in ("free", "waiting", "held", "to-check", "checking", "stuck", "done", "dropped")))
        return 0

    def lease(cmd: str, key: str, *more: str) -> int:
        return claim.main([cmd, key, "--agent", a.agent, "--repo", str(repo),
                           *(["--no-git"] if a.no_git else []), "--from-shelf", *more])

    def take(t: dict, checking: bool) -> int:
        """Lease it, then ask the shelf too: the task may have been finished between our look and our lease."""
        key = t["key"] + CHECK * checking
        code = lease("claim", key, "--ttl", str(a.ttl), "--scope", "check" if checking else t["what"][:120], "--link", a.link)
        if code == 0:
            mine = read().get(t["key"], {})
            if (mine.get("status"), mine.get("checker" if checking else "who")) != ("checking" if checking else "held", a.agent):
                lease("release", key, "--status", "DROP", "--note", "the task had already moved on")
                return stop(f"{t['key']} moved on: it is {mine.get('status', 'gone')} {mine.get('who', '')}".rstrip())
        return code

    if a.cmd == "next":
        for t in all_.values():  # an agent that was started again does not remember what it holds
            mine = t["checker"] if t["status"] == "checking" else t["who"]
            if t["status"] in ("held", "checking") and mine == a.agent and claim.norm_key(a.key or "") != t["key"]:
                print(f"You already hold {show(t)}" + (f"\n  Last note: {t['note']}" if t["note"] else ""), file=sys.stderr)

        def offer_check(idle: bool) -> bool:
            if a.key or a.no_check or a.hat not in (None, "check"):
                return False
            t = pick_check(all_, claim_text(repo, claim.CLAIMS), a.agent, idle)
            if not t or take(t, checking=True):
                return False
            print(f"CHECK {t['p']} {t['key']}\n{t['who']} says this is finished. Run or open the real thing yourself, "
                  f"then: shelf.py pass|fail {t['key']} --agent {a.agent} --note \"what you ran and saw\"\n"
                  f"What: {t['what']}\nDone when: {t['until']}\nLink: {t['link']}\nTheir proof: {t['note']}")
            return True

        if offer_check(idle=False):
            return 0
        lost: set[str] = set()
        for _ in range(10):  # someone else may take the same task first
            if a.key:
                t = all_.get(claim.norm_key(a.key))
                if not t or t["status"] != "free":
                    return stop(f"{a.key} is {t['status'] + ' ' + t['who'] if t else 'not on the shelf'}")
                if t["fails"].get(a.agent, 0) >= TRIES:
                    return stop(f"you tried {a.key} {TRIES} times: leave it to someone else")
            else:
                t = pick(all_, a.agent, a.hat, lost)
            if not t:
                return 0 if offer_check(idle=True) else stop("nothing free on the shelf for you", 4)
            if take(t, checking=False) == 0:
                print(f"{t['p']} {t['key']}\nWhat: {t['what']}\nDone when: {t['until']}\nLink: {t['link']}"
                      + (f"\nLast note: {t['note']}" if t["note"] else ""))
                return 0
            lost.add(t["key"])
            all_ = read()
        return 3

    key = claim.norm_key(a.key)
    t = all_.get(key)
    if a.cmd == "add":
        if t:
            return stop(f"{key} is already on the shelf [{t['status']}]. New work needs a new key")
        if key.endswith(CHECK) or not (a.what and a.until):
            return stop("add needs --what and --until", 2)
        line = line_of(dict(key=key, p=f"P{a.p}", hat=a.hat or "build", ts=stamp, by=a.agent, what=a.what, until=a.until, link=a.link))
        write(f"shelf: add {key}", line, *([f"- ASK | {key} | {clean(a.who)} | {a.agent} | {stamp}"] if a.who else []))
        if line_of(read()[key]) != line:
            return stop(f"{key} was added by {read()[key]['by']} at the same moment. Theirs counts; yours needs a new key")
        print(f"ADDED {key}")
        return 0
    if not t:
        return stop(f"{key} is not on the shelf")
    if a.cmd == "ask":
        if not a.who:
            return stop("--who required", 2)
        write(f"shelf: ask {clean(a.who)} for {key}", f"- ASK | {key} | {clean(a.who)} | {a.agent} | {stamp}")
        print(f"ASKED {clean(a.who)}: {key}")
        return 0
    if a.cmd == "after":
        if not a.on or claim.norm_key(a.on) == key:
            return stop("--on required: another task, or what has to happen first", 2)
        first, link = clean(a.on), claim.norm_key(a.on)
        if first != "-" and link not in all_:
            # Only what cannot be moved is a reason to wait.
            if len(clean(a.tried or "")) < 10:
                return stop("Waiting needs --tried: can it be replayed on past data, simulated, or done another way now? "
                            "Say what you tried and what is left that only real time or a real person can do.", 2)
            if ripe({"status": "waiting", "after": first}, at):
                return stop("That day has already come: do the work now, or name what comes next.", 2)
            first += f"{TRIED}{clean(a.tried)}"
        while link in all_:
            link = claim.norm_key(all_[link]["after"])
            if link == key:
                return stop(f"{a.on} already waits for {key}: neither could ever start")
        if first != "-" and t["status"] == "held" and t["who"] == a.agent:  # parked, not abandoned
            said = f"{t['note']} / " if t["note"] else ""
            if code := lease("release", key, "--status", "DROP", "--note", f"{said}waits: {clean(a.on)}"):
                return code
        write(f"shelf: {key} after {clean(a.on)}", f"- AFTER | {key} | {first} | {a.agent} | {stamp}")
        print(f"{key} waits for: {clean(a.on)}")
        return 0
    if a.cmd == "drop":
        if t["status"] in ("done", "dropped") or (t["status"] == "held" and t["who"] != a.agent):
            return stop(f"{key} is {t['status']} {t['who']}")
        write(f"shelf: drop {key}", f"- DROP | {key} | {a.agent} | {stamp} | {clean(a.note)}")
        print(f"DROPPED {key}")
        return 0
    if a.cmd == "check":
        if t["status"] != "to-check" or t["who"] == a.agent:
            return stop(f"{key} is {t['status']} {t['who']}: you can check only finished work of someone else")
        code = take(t, checking=True)
        if code == 0:
            print(f"What: {t['what']}\nDone when: {t['until']}\nLink: {t['link']}\nTheir proof: {t['note']}")
        return code
    if a.cmd == "done" and t["status"] == "free" and t["last"] == a.agent:
        # The lease ran out but nobody else took it: finished work still counts.
        if code := take(t, checking=False):
            return code
        t = read()[key]
    checking = a.cmd in ("pass", "fail") or (a.cmd in ("renew", "back") and t["status"] == "checking")
    holder = t.get("checker") if checking else t["who"]
    if t["status"] != ("checking" if checking else "held") or holder != a.agent:
        return stop(f"not yours: {key} is {t['status']} {holder or ''}")
    if checking:
        key += CHECK
    if a.cmd == "renew":
        return lease("renew", key, "--ttl", str(TTL), "--note", a.note)
    # Giving a check back is not a verdict: the work keeps waiting for somebody who can judge it.
    return lease("release", key, "--status", "DROP" if checking and a.cmd == "back" else "DONE" if a.cmd in ("done", "pass") else "HANDOFF",
                 "--note", a.note)


if __name__ == "__main__":
    sys.exit(main())
