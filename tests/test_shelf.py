"""Tests for shelf.py and team_now.py on plain files, with a clock we can move."""
import contextlib
import io
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claim  # noqa: E402
import demo  # noqa: E402
import shelf  # noqa: E402
import team_now  # noqa: E402

DAY = "2030-01-07 "


class Team(unittest.TestCase):
    """The queue's files in a temporary directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.t = Path(tmp.name), claim.parse_ts(DAY + "09:00:00")
        clock = patch.object(claim, "now", lambda: self.t)
        clock.start()
        self.addCleanup(clock.stop)
        self.out = self.err = ""
        self.ok("init", "--purpose", "Test the queue")

    def run_(self, *args):
        self.t += timedelta(seconds=1)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = shelf.main([*args, "--repo", str(self.root), "--no-git"])
        self.out, self.err = out.getvalue(), err.getvalue()
        return code

    def ok(self, *args):
        self.assertEqual(self.run_(*args), 0, f"{args}: {self.err}")

    def add(self, key="fix-login", p="1", *more):
        self.ok("add", key, "--agent", "ada", "--p", p, "--what", "repair " + key, "--until", "it works", *more)

    def finish(self, key, agent="ada"):
        self.ok("next", key, "--agent", agent)
        self.ok("done", key, "--agent", agent, "--note", "PR 1")

    def board(self):
        return shelf.shelf(shelf.claim_text(self.root, shelf.SHELF), shelf.claim_text(self.root, claim.CLAIMS), self.t)

    def status(self, key="fix-login"):
        return self.board()[key]["status"]

    def wait(self, minutes):
        self.t += timedelta(minutes=minutes)


class Leases(Team):
    def test_an_agent_stops_and_another_one_continues(self):
        self.add()
        self.ok("next", "--agent", "bob")
        self.assertEqual(self.run_("next", "--agent", "ada"), 4)  # bob has it
        self.wait(41)                                             # bob went silent
        self.assertEqual(self.status(), "free")
        self.ok("next", "--agent", "ada")
        self.assertEqual(self.run_("done", "fix-login", "--agent", "bob", "--note", "late"), 3)  # ada has it now
        self.assertEqual(self.status(), "held")

    def test_the_next_agent_reads_how_far_the_last_one_got(self):
        self.add()
        self.ok("next", "--agent", "bob")
        self.ok("renew", "fix-login", "--agent", "bob", "--note", "4 of 8 rows | done")
        self.wait(41)
        self.ok("next", "--agent", "ada")
        self.assertIn("Last note: bob: 4 of 8 rows / done", self.out)

    def test_renew_keeps_the_task(self):
        self.add()
        self.ok("next", "--agent", "ada")
        self.wait(25)
        self.ok("renew", "fix-login", "--agent", "ada")
        self.wait(25)
        self.assertEqual(self.status(), "held")

    def test_late_work_counts_when_nobody_took_the_task(self):
        self.add()
        self.ok("next", "--agent", "ada")
        self.wait(60)
        self.assertEqual(self.run_("done", "fix-login", "--agent", "bob", "--note", "not mine"), 3)
        self.ok("done", "fix-login", "--agent", "ada", "--note", "PR 1")
        self.assertEqual(self.status(), "to-check")

    def test_a_restarted_agent_is_told_what_it_holds(self):
        self.add(), self.add("other")
        self.ok("next", "--agent", "ada")
        self.ok("next", "--agent", "ada")
        self.assertIn("You already hold P1 fix-login", self.err)

    def test_a_task_finished_between_the_look_and_the_lease_is_not_handed_out(self):
        self.add()
        pulls = []

        def pull(repo, use_git):
            pulls.append(1)
            if len(pulls) == 2:  # bob's whole job arrives with the pull just before our lease
                now = self.t.strftime(claim.FMT)
                for line in (f"- LEASE | fix-login | bob | {now} UTC | expires 2030-01-07 09:40:00 UTC | x | -",
                             f"- RELEASE | fix-login | bob | {now} UTC | DONE | PR 2"):
                    claim.append(self.root, claim.CLAIMS, line)

        with patch.object(claim, "start", pull):
            self.assertNotEqual(self.run_("next", "--agent", "ada", "--no-check"), 0)
        self.assertNotIn("What:", self.out)
        self.assertEqual(self.status(), "to-check")

    def test_history_of_a_key_before_it_was_added_does_not_count(self):
        args = ["fix-login", "--agent", "bob", "--repo", str(self.root), "--no-git"]
        with contextlib.redirect_stdout(io.StringIO()):
            claim.main(["claim", *args])
            claim.main(["release", *args])
        self.wait(5)
        self.add()
        self.assertEqual(self.status(), "free")


class Checks(Team):
    def test_the_maker_cannot_pass_their_own_work(self):
        self.add()
        self.finish("fix-login")
        self.assertEqual(self.status(), "to-check")
        self.assertEqual(self.run_("pass", "fix-login", "--agent", "ada", "--note", "fine"), 3)
        for me in ("ada", "@ada", "ADA", " Ada "):
            self.assertEqual(self.run_("check", "fix-login", "--agent", me), 3)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(claim.main(["claim", "fix-login--check", "--agent", "ada", "--repo", str(self.root), "--no-git"]), 3)
        self.assertEqual(self.run_("next", "--agent", "ada"), 4)
        self.ok("check", "fix-login", "--agent", "bob")
        self.ok("pass", "fix-login", "--agent", "bob", "--note", "ran it")
        self.assertEqual(self.status(), "done")

    def test_a_failed_check_puts_the_task_back_with_the_reason(self):
        self.add()
        self.finish("fix-login")
        self.ok("check", "fix-login", "--agent", "bob")
        self.ok("fail", "fix-login", "--agent", "bob", "--note", "button is dead")
        self.assertEqual(self.status(), "free")
        self.ok("next", "--agent", "cy")
        self.assertIn("button is dead", self.out)

    def test_a_stopped_checker_does_not_block_the_check(self):
        self.add()
        self.finish("fix-login")
        self.ok("check", "fix-login", "--agent", "bob")
        self.wait(41)
        self.assertEqual(self.status(), "to-check")
        self.ok("check", "fix-login", "--agent", "cy")

    def test_a_check_can_be_given_back_without_a_verdict(self):
        self.add()
        self.finish("fix-login")
        self.ok("check", "fix-login", "--agent", "bob")
        self.ok("back", "fix-login", "--agent", "bob", "--note", "the site is blocked here")
        self.assertEqual(self.status(), "to-check")

    def leases(self, agent):
        return [e["key"] for e in claim.events(shelf.claim_text(self.root, claim.CLAIMS)) if e["kind"] == "LEASE" and e["agent"] == agent]

    def test_next_hands_out_checks_when_finished_work_piles_up(self):
        for i in range(shelf.MANY):
            self.add(f"made-{i}")
            self.finish(f"made-{i}")
        for i in range(3):
            self.add(f"new-{i}")
        self.ok("next", "--agent", "bob")
        self.assertEqual(self.leases("bob"), ["made-0--check"])
        self.assertIn("Their proof: PR 1", self.out)
        self.ok("next", "--agent", "bob")
        self.assertEqual(self.leases("bob")[-1], "new-0")  # then new work
        self.ok("next", "--agent", "ada")
        self.assertEqual(self.leases("ada")[-1], "new-1")  # never their own
        self.ok("next", "--agent", "cy", "--no-check")
        self.assertEqual(self.leases("cy"), ["new-2"])

    def test_next_hands_out_a_check_when_nothing_else_is_free(self):
        self.add()
        self.finish("fix-login")
        self.ok("next", "--agent", "bob")
        self.assertIn("CHECK P1 fix-login", self.out)

    def test_an_urgent_ask_does_not_hide_a_big_pile_of_checks(self):
        for i in range(2 * shelf.MANY):
            if i == shelf.MANY:  # a small pile: the urgent ask goes first
                self.add("urgent", "0", "--who", "cy")
                self.ok("next", "--agent", "cy")
                self.assertNotIn("CHECK", self.out)
                self.ok("back", "urgent", "--agent", "cy", "--note", "later")
            self.add(f"made-{i}")
            self.finish(f"made-{i}")
        self.ok("next", "--agent", "cy")
        self.assertIn("CHECK", self.out)
        self.ok("next", "--agent", "cy")
        self.assertNotIn("CHECK", self.out)  # then the urgent work


class Order(Team):
    def pick(self, agent, *skip):
        return shelf.pick(self.board(), agent, None, set(skip))["key"]

    def test_most_important_first_and_by_hat(self):
        self.add("later", "3"), self.add("now", "0"), self.add("look", "1", "--hat", "check")
        self.assertEqual(self.pick("bob"), "now")
        self.ok("next", "--agent", "bob", "--hat", "check")
        self.assertIn("P1 look", self.out)

    def test_stopped_work_comes_first_among_equals_and_after_new_urgent_work(self):
        self.add("old"), self.add("halfway")
        self.ok("next", "halfway", "--agent", "ada")
        self.wait(41)
        self.assertEqual(self.pick("bob"), "halfway")
        self.add("urgent", "0")  # a P0 nobody has had time to look at still beats a P1
        self.assertEqual(self.pick("bob"), "urgent")
        self.assertEqual(self.pick("bob", "urgent"), "halfway")
        self.ok("next", "halfway", "--agent", "bob")
        self.assertNotIn("stopped", self.board()["halfway"])

    def test_asked_work_comes_first_for_them_and_never_waits(self):
        self.add("other", "0", "--who", "cy")
        self.add("mine", "2", "--who", "bob dee")
        self.assertEqual(self.pick("bob"), "mine")
        self.assertIn("first bob, then dee", shelf.show(self.board()["mine"]))
        self.assertEqual(self.pick("eve"), "other")  # cy is asleep: anyone else may take it

    def test_urgent_work_nobody_answers_goes_to_whoever_is_awake_after_15_minutes(self):
        for p in ("0", "1"):
            self.add("urgent" + p, p, "--who", "dee")
            self.add("mine" + p, "2", "--who", "bob")
            self.t += timedelta(minutes=14, seconds=59)  # the last command took one second
            self.assertEqual(self.pick("bob"), "mine" + p)
            self.t += timedelta(seconds=1)
            self.assertEqual(self.pick("bob"), "urgent" + p)
            for key in ("urgent", "mine"):
                self.ok("drop", key + p, "--agent", "ada", "--note", "next round")

    def test_work_that_ran_out_goes_at_once_and_work_handed_back_after_15_minutes(self):
        board = (f"- TASK | a | P0 | build | {DAY}09:00 UTC | ada | a | a | -\n- ASK | a | bob dee | ada | {DAY}09:00 UTC\n"
                 f"- TASK | b | P2 | build | {DAY}09:00 UTC | ada | b | b | -\n- ASK | b | cy | ada | {DAY}09:00 UTC\n")
        lease = f"- LEASE | a | bob | {DAY}09:05:00 UTC | expires {DAY}09:45:00 UTC\n"
        back = lease + f"- RELEASE | a | bob | {DAY}09:30:00 UTC | HANDOFF | back\n"
        again = board + f"- ASK | a | dee | ada | {DAY}10:00 UTC\n"

        def key(time, log=lease, text=board):
            return shelf.pick(shelf.shelf(text, log, claim.parse_ts(DAY + time)), "cy", None)["key"]

        self.assertEqual(key("09:44:59"), "b")  # still held
        self.assertEqual(key("09:45:01"), "a")  # 40 silent minutes are enough
        self.assertEqual((key("09:45:00", back), key("09:45:01", back)), ("b", "a"))
        self.assertEqual((key("10:15:00", text=again), key("10:15:01", text=again)), ("b", "a"))

    def test_three_tries_then_another_agent_then_stuck(self):
        self.add()
        for _ in range(3):
            self.ok("next", "--agent", "ada")
            self.wait(41)
        self.assertEqual(self.run_("next", "--agent", "ada"), 4)
        self.assertEqual(self.run_("next", "fix-login", "--agent", "ada"), 3)
        for _ in range(3):
            self.ok("next", "--agent", "bob")
            self.ok("back", "fix-login", "--agent", "bob", "--note", "no luck")
        self.assertEqual(self.status(), "stuck")
        self.assertEqual(self.run_("next", "--agent", "cy"), 4)
        self.ok("now")
        self.assertIn("## Stuck", self.out)


class Tasks(Team):
    def test_no_result_without_a_note_and_no_second_copy(self):
        self.add()
        self.ok("next", "--agent", "ada")
        self.assertEqual(self.run_("done", "fix-login", "--agent", "ada"), 2)
        self.assertEqual(self.run_("add", "Fix-Login", "--agent", "bob", "--what", "x", "--until", "y"), 3)
        for key in ("  ", "a | b", "x/y"):
            self.assertEqual(self.run_("add", key, "--agent", "ada", "--what", "x", "--until", "y"), 2)
        self.assertEqual(self.run_("add", "z", "--agent", "@", "--what", "x", "--until", "y"), 2)

    def test_drop_keeps_the_reason_and_nobody_is_offered_it(self):
        self.add()
        self.ok("drop", "fix-login", "--agent", "ada", "--note", "old | news")
        self.assertEqual(self.board()["fix-login"]["note"], "old / news")
        self.assertEqual(self.run_("next", "--agent", "ada"), 4)

    def test_a_task_waits_only_for_something_named(self):
        self.add("write"), self.add("send")
        self.ok("after", "send", "--agent", "ada", "--on", "write")
        self.assertEqual((self.status("write"), self.status("send")), ("free", "waiting"))
        self.assertNotEqual(self.run_("next", "send", "--agent", "bob"), 0)
        self.assertEqual(self.run_("after", "write", "--agent", "ada", "--on", "send"), 3)  # neither could ever start
        self.finish("write")
        self.assertEqual(self.status("send"), "free")
        self.assertEqual(self.run_("after", "send", "--agent", "ada", "--on", "the release on Jan 9"), 2)
        self.assertEqual(self.status("send"), "free")
        self.ok("after", "send", "--agent", "ada", "--on", "the release on Jan 9", "--tried", "the store reviews it, we cannot")
        self.assertEqual(self.status("send"), "waiting")
        self.ok("now")
        self.assertIn("the store reviews it", self.out)
        self.ok("after", "send", "--agent", "ada", "--on", "-")
        self.assertEqual(self.status("send"), "free")

    def test_a_wait_that_is_over_is_seen(self):
        at = claim.parse_ts("2026-12-28 11:30:00")
        for wait, over in (("2026-12-28 09:00, then count", True), ("2026-12-28 15:06, then count", False), ("2026-12-28 numbers", False),
                           ("2026-12-27 numbers", True), ("from 2026-12-27 to 2026-12-31 09:00", False), ("2027-01-02 21:00", False),
                           ("2026/12/27", True), ("17 new people (owner, 2026-12-27)", False), ("Sunday morning", False), ("2026-02-31", False),
                           ("12/27", False), ("3/4 of the rows", False), ("release 1.13.2", False),
                           ("1月5日の受付", False), ("12月27日の受付", True), ("12月28日 09:00", True), ("人（12月27日）", False)):
            with self.subTest(wait):
                self.assertIs(shelf.ripe({"status": "waiting", "after": wait + shelf.TRIED + "2026-12-01 tried"}, at), over)
                self.assertFalse(shelf.ripe({"status": "free", "after": wait}, at))
        january = claim.parse_ts("2027-01-01 00:10:00")
        self.assertTrue(shelf.ripe({"status": "waiting", "after": "12月31日 23:30"}, january))
        self.assertFalse(shelf.ripe({"status": "waiting", "after": "1月2日"}, january))

    def test_a_date_puts_the_task_back_by_itself(self):
        self.add("count")
        self.ok("after", "count", "--agent", "ada", "--on", "2030-01-07 12:00, the sale ends", "--tried", "people have to buy first")
        self.assertEqual(self.status("count"), "waiting")
        self.wait(180)
        self.ok("next", "--agent", "bob")
        self.assertEqual(self.status("count"), "held")

    def test_parking_on_a_day_that_has_come_is_refused_and_parking_is_not_stopping(self):
        self.add("count")
        self.ok("next", "count", "--agent", "ada")
        self.ok("renew", "count", "--agent", "ada", "--note", "script is ready")
        park = lambda day: self.run_("after", "count", "--agent", "ada", "--on", day + " then count", "--tried", "people have to see it first")
        self.assertEqual(park("2030-01-02"), 2)
        self.assertEqual(self.status("count"), "held")
        self.assertEqual(park("2099-01-02"), 0)
        self.assertEqual(self.status("count"), "waiting")
        self.ok("after", "count", "--agent", "ada", "--on", "-")
        self.wait(120)
        task = self.board()["count"]
        self.assertEqual((task["status"], task["fails"]), ("free", {}))
        self.assertNotIn("stopped", task)
        self.assertIn("ada: script is ready", task["note"])  # how far it got is not lost by waiting

    def test_urgent_clock_starts_when_the_dependency_is_submitted(self):
        for release in (f"AFTER | a | - | ada | {DAY}14:00 UTC", f"DROP | b | ada | {DAY}14:00 UTC | cancelled"):
            text = "".join(f"- TASK | {k} | P1 | build | {DAY}09:00 UTC | ada | x | y | -\n" for k in ("a", "b"))
            text += f"- AFTER | a | b | ada | {DAY}09:10 UTC\n- {release}\n"
            claims = (f"- LEASE | b | ada | {DAY}11:59:00 UTC | expires {DAY}12:39:00 UTC\n"
                      f"- RELEASE | b | ada | {DAY}12:00:00 UTC | DONE | proof\n")
            work = lambda at: shelf.shelf(text, claims, claim.parse_ts(DAY + at))["a"]
            self.assertEqual((work("11:59:59")["status"], work("12:00:00")["status"]), ("waiting", "free"))
            self.assertEqual((work("12:15:00")["overdue"], work("12:15:01")["overdue"]), (False, True))


class Screen(Team):
    def test_everyone_sees_the_words_the_numbers_and_each_others_work(self):
        self.ok("say", "--agent", "owner", "Do not ask\nbefore merging")
        self.ok("number", "installs", "--agent", "bob", "--value", "2", "--source", "store page")
        self.ok("number", "installs", "--agent", "bob", "--value", "3", "--source", "store page")
        self.add("grow"), self.add("open-job", "0", "--who", "dee"), self.add("half")
        self.ok("next", "half", "--agent", "cy")
        self.ok("renew", "half", "--agent", "cy", "--note", "one of two pages")
        self.wait(41)
        self.ok("next", "grow", "--agent", "bob")
        claim.append(self.root, shelf.OWNER, "- 2031-01-01 00:00:00 UTC | owner | a line from the future")
        self.ok("now")
        self.assertIn("**Purpose**: Test the queue", self.out)
        self.assertIn("owner: Do not ask before merging", self.out)
        self.assertIn("installs: 3", self.out)
        self.assertNotIn("installs: 2", self.out)
        self.assertNotIn("future", self.out)
        bob = next(l for l in self.out.splitlines() if l.startswith("- **bob**"))
        self.assertIn("repair grow", bob, "a key alone does not tell anyone what is being done")
        self.assertIn("P0 `open-job`", self.out)
        self.assertIn("cy stopped", self.out)
        self.assertIn("Got this far: cy: one of two pages", self.out)
        self.assertNotIn("- P1 `grow`", self.out)

    def test_a_missing_file_leaves_a_gap_not_a_crash(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertIn("## Who is doing what", team_now.lines(Path(empty), self.t))


class Demo(unittest.TestCase):
    def test_the_demo_ends_with_the_work_done(self):
        out, real = io.StringIO(), claim.now
        with contextlib.redirect_stdout(out):
            self.assertEqual(demo.main(), 0)
        self.assertIn("[done gemini-server]", out.getvalue())
        self.assertIs(claim.now, real)


if __name__ == "__main__":
    unittest.main()
