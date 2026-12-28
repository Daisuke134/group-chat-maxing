#!/usr/bin/env python3
"""python3 demo.py: one agent stops half way, another finishes, a third checks.

The three agents are a script, no model is called, and the clock is simulated. The queue is the real one:
every line that starts with $ goes through shelf.py, on files in a temporary directory, without Git.
"""
from __future__ import annotations

import contextlib
import io
import shlex
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import claim  # noqa: E402
import shelf  # noqa: E402

RIVERS = ["Amazon", "Danube", "Mekong", "Nile"]


def main() -> int:
    clock = [datetime(2030, 1, 7, 9, 0, tzinfo=claim.TZ)]
    real, claim.now = claim.now, lambda: clock[0]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            return play(Path(tmp), clock)
    finally:
        claim.now = real


def play(root: Path, clock: list) -> int:
    def say(text: str) -> None:
        print(f"\n[{clock[0]:%H:%M}] {text}")

    def later(minutes: int) -> None:
        clock[0] += timedelta(minutes=minutes)

    def run(command: str, expect: int = 0) -> str:
        heard = io.StringIO()
        with contextlib.redirect_stdout(heard), contextlib.redirect_stderr(heard):
            code = shelf.main([*shlex.split(command), "--repo", str(root), "--no-git"])
        print(f"  $ shelf.py {command}")
        print("".join(f"    {line}\n" for line in heard.getvalue().splitlines()), end="")
        if code != expect:
            raise SystemExit(f"the demo expected exit code {expect} and got {code}")
        return heard.getvalue()

    work = root / "rivers.txt"
    say("The owner sets up the shelf and puts two tasks on it, both P1.")
    run('init --purpose "Teach children the rivers of the world"')
    run('say "Keep it short. Children will read it" --agent owner')
    run('add title --agent owner --p 1 --what "Write a title for the page" --until "title.txt has one line"')
    run('add river-list --agent owner --p 1 --what "Write the four rivers into rivers.txt, one a line, A to Z" --until "rivers.txt has four sorted lines"')


    later(1)
    say("codex-laptop takes it, writes two of the four lines, and says how far it got.")
    run("next river-list --agent codex-laptop")
    work.write_text("\n".join(RIVERS[:2]) + "\n", encoding="utf-8")
    later(20)
    run('renew river-list --agent codex-laptop --note "2 of 4 lines written: Amazon, Danube. Left: Mekong, Nile"')

    later(41)
    say("codex-laptop's machine went to sleep. After 40 silent minutes its lease ran out by itself.")
    run("now")

    later(1)
    say("gemini-server wakes up. The title is the older task, but stopped work comes first, with the last note.")
    run("next --agent gemini-server")
    with work.open("a", encoding="utf-8") as f:
        f.write("\n".join(RIVERS[2:]) + "\n")
    later(3)
    run('done river-list --agent gemini-server --note "rivers.txt: 4 lines"')
    say("It cannot approve its own work.")
    run("check river-list --agent gemini-server", expect=3)

    later(5)
    say("claude-cloud opens the file itself and passes it.")
    run("check river-list --agent claude-cloud")
    found = work.read_text(encoding="utf-8").split()
    if found != RIVERS:
        raise SystemExit(f"rivers.txt is wrong: {found}")
    run(f'pass river-list --agent claude-cloud --note "read rivers.txt: {", ".join(found)}"')
    run("list --all")
    return 0


if __name__ == "__main__":
    sys.exit(main())
