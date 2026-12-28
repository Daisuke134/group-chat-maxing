"""Tests for claim.py: one owner per task, with a lease that expires. Offline, standard library only."""
import contextlib
import io
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess, run
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import claim as C  # noqa: E402

T0 = datetime(2030, 1, 7, 11, 0, 0, tzinfo=C.TZ)
MINUTE = timedelta(minutes=1)


def quiet(argv):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return C.main(argv)


def ev(kind, key, agent, t, rest):
    return f"- {kind} | {key} | {agent} | {t.strftime(C.FMT)} UTC | {rest}"


def lease(key, agent, t, mins=120, scope="s"):
    return ev("LEASE", key, agent, t, f"expires {(t + timedelta(minutes=mins)).strftime(C.FMT)} UTC | {scope} | -")


class Replay(unittest.TestCase):
    def test_first_lease_wins_second_ignored(self):
        txt = "\n".join([lease("pr-7", "ada", T0), lease("pr-7", "bob", T0 + MINUTE)])
        self.assertEqual(C.state(txt, T0 + 5 * MINUTE)["pr-7"]["agent"], "ada")

    def test_the_lease_pushed_first_wins_even_with_a_later_clock(self):
        first, late = lease("k", "ada", T0 + timedelta(seconds=2)), lease("k", "bob", T0)
        self.assertEqual(C.state(first + "\n" + late, T0 + timedelta(seconds=5))["k"]["agent"], "ada")

    def test_late_records_do_not_cancel_a_newer_lease_or_renewal(self):
        takeover = lease("k", "a", T0, 40) + "\n" + lease("k", "b", T0 + 40 * MINUTE, 40)
        renewal = (lease("k", "b", T0 + 35 * MINUTE, 10) + "\n"
                   + ev("RENEW", "k", "b", T0 + 40 * MINUTE, "expires 2030-01-07 12:20:00 UTC"))
        for current, when in ((takeover, 15), (renewal, 36)):
            for kind in ("LEASE", "RENEW", "RELEASE"):
                rest = "HANDOFF" if kind == "RELEASE" else "expires 2030-01-07 11:39:00 UTC"
                stale = ev(kind, "k", "b", T0 + when * MINUTE, rest)
                log = "\n".join([current, stale, lease("k", "d", T0 + 42 * MINUTE)])
                self.assertEqual(C.state(log, T0 + 44 * MINUTE)["k"]["agent"], "b")

    def test_confirmed_expiry_and_release_reject_older_claims(self):
        for owner, when in (("a", 41), ("b", 41), ("a", 39)):
            log = "\n".join([lease("k", "a", T0, 40), lease("k", "b", T0 + 39 * MINUTE, 40),
                             ev("RELEASE", "k", owner, T0 + when * MINUTE, "HANDOFF"),
                             lease("k", "c", T0 + 38 * MINUTE), lease("k", "d", T0 + 42 * MINUTE)])
            self.assertEqual(C.state(log, T0 + 44 * MINUTE)["k"]["agent"], "d")

    def test_invalid_deadlines_leave_the_holder_unchanged(self):
        for kind in ("LEASE", "RENEW"):
            for rest in ("missing", "expires 2030-01-07 11:10:00 UTC", "expires 2030-01-07 11:09:59 UTC"):
                log = lease("k", "a", T0) + "\n" + ev(kind, "k", "a", T0 + 10 * MINUTE, rest)
                self.assertEqual(C.state(log, T0 + 20 * MINUTE)["k"]["agent"], "a")

    def test_one_agent_written_three_ways_is_one_agent(self):
        txt = lease("k", "@Ada", T0) + "\n" + ev("RELEASE", "k", "ADA", T0 + MINUTE, "DONE | x")
        self.assertEqual(C.state(txt, T0 + 2 * MINUTE), {})

    def test_expired_lease_is_free_and_takeover_works(self):
        txt = "\n".join([lease("k", "ada", T0, 60), lease("k", "bob", T0 + 61 * MINUTE)])
        self.assertEqual(C.state(txt, T0 + 62 * MINUTE)["k"]["agent"], "bob")
        self.assertEqual(C.state(lease("k", "ada", T0, 60), T0 + 61 * MINUTE), {})

    def test_renew_and_release_only_by_the_holder(self):
        later = (T0 + 200 * MINUTE).strftime(C.FMT)
        txt = "\n".join([lease("k", "ada", T0, 60), ev("RENEW", "k", "bob", T0 + 10 * MINUTE, f"expires {later} UTC")])
        self.assertEqual(C.state(txt, T0 + 150 * MINUTE), {})
        txt += "\n" + ev("RENEW", "k", "ada", T0 + 20 * MINUTE, f"expires {later} UTC")
        self.assertEqual(C.state(txt, T0 + 150 * MINUTE)["k"]["agent"], "ada")
        txt += "\n" + ev("RELEASE", "k", "bob", T0 + 21 * MINUTE, "DONE | x")
        self.assertIn("k", C.state(txt, T0 + 22 * MINUTE))
        txt += "\n" + ev("RELEASE", "k", "ada", T0 + 23 * MINUTE, "DONE | proof")
        self.assertNotIn("k", C.state(txt, T0 + 24 * MINUTE))


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "team").mkdir()
        self.log = self.root / C.CLAIMS
        self.base = ["--repo", tmp.name, "--no-git"]

    def git(self, *args):
        run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Test", "-c", "user.email=test@example.org",
             "-c", "commit.gpgsign=false", *args], cwd=self.root, check=True, capture_output=True)

    def test_claim_check_release(self):
        self.log.write_text("# CLAIMS\n- some old line stays ignored\n", encoding="utf-8")
        self.assertEqual(quiet(["claim", "PR 7", "--agent", "ada", "--scope", "merge", *self.base]), 0)
        self.assertEqual(quiet(["check", "pr-7", *self.base]), 3)
        self.assertEqual(quiet(["claim", "pr-7", "--agent", "bob", *self.base]), 3)
        self.assertEqual(quiet(["renew", "pr-7", "--agent", "bob", *self.base]), 3)
        self.assertEqual(quiet(["renew", "pr-7", "--agent", "ada", *self.base]), 0)
        self.assertEqual(quiet(["release", "pr-7", "--agent", "ada", "--note", "merged", *self.base]), 0)
        self.assertEqual(quiet(["check", "pr-7", *self.base]), 0)
        self.assertEqual(quiet(["release", "pr-7", "--agent", "ada", *self.base]), 3, "nothing is held any more")

    def test_text_from_an_agent_cannot_write_a_second_event(self):
        evil = "x\n- LEASE | other | eve | 2030-01-07 11:00:00 UTC | expires 2099-01-07 11:00:00 UTC | s | -"
        self.assertEqual(quiet(["claim", "k", "--agent", "ada", "--scope", evil, "--link", evil, *self.base]), 0)
        self.assertEqual(quiet(["renew", "k", "--agent", "ada", "--note", evil, *self.base]), 0)
        self.assertEqual(quiet(["release", "k", "--agent", "ada", "--note", evil, *self.base]), 0)
        self.assertEqual({e["key"] for e in C.events(self.log.read_text(encoding="utf-8"))}, {"k"})
        self.assertEqual(quiet(["claim", "k", "--agent", "@", *self.base]), 2)

    def test_append_preserves_history_bytes(self):
        for prefix in (b"", b"bad\xff\n", b"old\r\n", b"bad\xe3\x81"):
            self.log.write_bytes(prefix)
            C.append(self.root, C.CLAIMS, "one")
            C.append(self.root, C.CLAIMS, "two")
            separator = b"\n" if prefix and not prefix.endswith(b"\n") else b""
            self.assertEqual(self.log.read_bytes(), prefix + separator + b"one\ntwo\n")

    def test_a_missing_or_changed_log_is_never_written(self):
        self.log.write_bytes(b"prior claims\n")
        self.git("init", "-q")
        self.git("add", "team")
        self.git("commit", "-qm", "logs")
        for replacement in (None, b"", b"prior", b"changed\n"):
            self.log.unlink() if replacement is None else self.log.write_bytes(replacement)
            with self.assertRaisesRegex(SystemExit, C.CLAIMS):
                quiet(["claim", "k", "--agent", "ada", *self.base])
            self.assertEqual(self.log.read_bytes() if self.log.exists() else None, replacement)
            self.log.write_bytes(b"prior claims\n")
        self.assertEqual(quiet(["claim", "k", "--agent", "ada", *self.base]), 0)

    def test_git_sync_stops_on_failure(self):
        for failure in ("add", "commit", "pull", "retry"):
            calls = []

            def fake_git(repo, op, *args):
                calls.append(op)
                failed = op == failure or (op == "push" and calls.count("push") == 1)
                return CompletedProcess(args, int(failed), "main\n", "")

            with patch.object(C, "git", fake_git):
                if failure == "retry":
                    C.sync(self.root, "test", True)
                    self.assertEqual((calls.count("push"), calls.count("pull")), (2, 1))
                    continue
                with self.assertRaises(SystemExit) as stopped:
                    C.sync(self.root, "test", True)
                self.assertTrue(stopped.exception.code)
                self.assertEqual(calls.count("push"), int(failure == "pull"))


if __name__ == "__main__":
    unittest.main()
