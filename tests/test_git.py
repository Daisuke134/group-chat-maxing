"""The queue on real Git: a bare repository in a temporary directory, and clones that push at the same time."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
NAMES = ("ada", "bob", "cy", "dee", "eve", "fay")


def sh(cwd, *args, code=0):
    r = subprocess.run(args, cwd=cwd, env=ENV, capture_output=True, text=True)
    if code is not None and r.returncode != code:
        raise AssertionError(f"{args} ended with {r.returncode}, not {code}\n{r.stdout}{r.stderr}")
    return r.stdout + r.stderr


class RealGit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name)
        sh(self.top, "git", "init", "-q", "--bare", "--initial-branch=main", "hub.git")
        first = self.clone("ada")
        sh(first, sys.executable, str(HERE / "shelf.py"), "init", "--purpose", "Race")

    def clone(self, name):
        sh(self.top, "git", "clone", "-q", "hub.git", name)
        for k, v in (("user.name", name), ("user.email", name + "@example.org"), ("commit.gpgsign", "false")):
            sh(self.top / name, "git", "config", k, v)
        return self.top / name

    def shelf(self, name, *args, code=0):
        return sh(self.top / name, sys.executable, "team/shelf.py", *args, "--agent", name, code=code)

    def together(self, names, *args):
        """The same command in every clone at the same time."""
        runs = [subprocess.Popen([sys.executable, "team/shelf.py", *args, "--agent", n], cwd=self.top / n, env=ENV,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for n in names]
        return [(r.communicate(timeout=120)[0], r.returncode) for r in runs]

    def hub(self):
        return sh(self.top, "git", "-C", "hub.git", "log", "--format=%H", "main")

    def test_two_clones_race_for_one_task_and_one_gets_it(self):
        self.clone("bob")
        self.shelf("ada", "add", "only-one", "--what", "w", "--until", "u")
        got = self.together(("ada", "bob"), "next", "only-one")
        self.assertEqual(sorted(code for _, code in got), [0, 3], got)
        winner = ("ada", "bob")[[code for _, code in got].index(0)]
        for name in ("ada", "bob"):  # both clones read the same answer
            self.assertIn(f"[held {winner}", self.shelf(name, "next", "only-one", code=3) + self.shelf(name, "list"))

    def test_six_clones_take_six_different_tasks(self):
        for name in NAMES[1:]:
            self.clone(name)
        for i in range(len(NAMES)):
            self.shelf("ada", "add", f"job-{i}", "--what", "w", "--until", "u")
        got = self.together(NAMES, "next")
        self.assertEqual([code for _, code in got], [0] * len(NAMES), got)
        self.assertIn(f"held={len(NAMES)}", self.shelf("ada", "list"))

    def test_a_failed_push_records_nothing_here_either(self):
        self.shelf("ada", "add", "a-1", "--what", "w", "--until", "u")
        hook = self.top / "hub.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho main is protected >&2\nexit 1\n")
        hook.chmod(0o755)
        before = self.hub()
        self.assertIn("main is protected", self.shelf("ada", "next", "a-1", code=1))
        hook.unlink()
        self.assertEqual(self.hub(), before)
        self.assertIn("free=1", self.shelf("ada", "list"))
        self.shelf("ada", "next", "a-1")

    def test_a_failed_commit_leaves_a_clean_clone(self):
        hook = self.top / "ada/.git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho no commits today >&2\nexit 1\n")
        hook.chmod(0o755)
        self.assertIn("no commits today", self.shelf("ada", "add", "a-1", "--what", "w", "--until", "u", code=1))
        hook.unlink()
        self.assertEqual(sh(self.top / "ada", "git", "status", "--porcelain"), "")
        self.shelf("ada", "add", "a-1", "--what", "w", "--until", "u")

    def test_somebody_elses_unfinished_work_is_never_pushed(self):
        (self.top / "ada/draft.txt").write_text("not ready\n")
        sh(self.top / "ada", "git", "add", "draft.txt")
        self.assertIn("Git said", self.shelf("ada", "add", "a-1", "--what", "w", "--until", "u", code=1))
        sh(self.top / "ada", "git", "commit", "-qm", "draft")
        self.assertIn("draft.txt", self.shelf("ada", "add", "a-1", "--what", "w", "--until", "u", code=1))
        self.assertNotIn("draft", sh(self.top, "git", "-C", "hub.git", "log", "--format=%s", "main"))

    def test_two_clones_that_write_the_same_file_both_land(self):
        import claim
        a, b = self.top / "ada", self.clone("bob")
        for d in (a, b):
            (d / "team/screen.txt").write_text(f"by {d.name}\n")
            claim.append(d, "team/OWNER.md", "- " + d.name)
            claim.sync(d, d.name, True, ("team/screen.txt", "team/OWNER.md"))
        self.assertEqual((b / "team/screen.txt").read_text(), "by bob\n")
        self.assertEqual((b / "team/OWNER.md").read_text().split()[-4:], ["-", "ada", "-", "bob"])
        self.assertEqual(sh(b, "git", "rev-parse", "--abbrev-ref", "HEAD").strip(), "main")

    def test_a_staged_private_file_stays_here(self):
        ada = self.top / "ada"
        sh(ada, "git", "config", "rebase.autoStash", "true")
        (ada / "draft.txt").write_text("mine")
        sh(ada, "git", "add", "draft.txt")
        self.shelf("ada", "add", "job", "--what", "w", "--until", "u")
        self.assertNotIn("draft.txt", sh(self.top / "hub.git", "git", "ls-tree", "-r", "--name-only", "main"))
        self.assertEqual((ada / "draft.txt").read_text(), "mine")

    def test_setting_up_again_after_a_refused_push(self):
        for full in (False, True):
            hub = f"new-{full}.git"
            sh(self.top, "git", "init", "-q", "--bare", "--initial-branch=main", hub)
            board = self.top / f"board-{full}"
            sh(self.top, "git", "clone", "-q", hub, board.name)
            for k, v in (("user.name", "a"), ("user.email", "a@example.org"), ("commit.gpgsign", "false")):
                sh(board, "git", "config", k, v)
            if full:
                (board / "code.txt").write_text("x")
                sh(board, "git", "checkout", "-q", "-B", "main")
                sh(board, "git", "add", "."), sh(board, "git", "commit", "-qm", "code"), sh(board, "git", "push", "-q", "origin", "main")
            hook = self.top / hub / "hooks/pre-receive"
            hook.parent.mkdir(exist_ok=True)
            hook.write_text("#!/bin/sh\nexit 1\n"), hook.chmod(0o755)
            setup = (sys.executable, str(HERE / "shelf.py"), "init", "--purpose", "Again")
            sh(board, *setup, code=1)
            hook.unlink()
            sh(board, *setup)
            self.assertIn("team/SHELF.md", sh(self.top / hub, "git", "ls-tree", "-r", "--name-only", "main"))
            sh(board, sys.executable, "team/shelf.py", "add", "job", "--agent", "a", "--what", "w", "--until", "u")

    def test_a_team_folder_that_is_not_ours_is_left_alone(self):
        other = self.top / "other"
        (other / "team").mkdir(parents=True)
        (other / "team/OWNER.md").write_text("ours")
        said = sh(other, sys.executable, str(HERE / "shelf.py"), "init", "--purpose", "p", "--no-git", code=2)
        self.assertIn("team/OWNER.md", said)
        self.assertEqual([p.name for p in (other / "team").iterdir()], ["OWNER.md"])

    def test_the_same_checker_sees_repaired_work_and_a_note_cannot_break_the_queue(self):
        self.clone("bob")
        self.shelf("ada", "add", "job", "--what", "w", "--until", "u")
        self.shelf("ada", "next", "job")
        self.shelf("ada", "done", "job", "--note", "row expires 0000-00-00 00:00:00 UTC, fixed")
        self.assertIn("job", self.shelf("bob", "next"))
        self.shelf("bob", "fail", "job", "--note", "breaks on phones")
        self.shelf("ada", "next", "job")
        self.shelf("ada", "done", "job", "--note", "repaired")
        self.assertIn("job", self.shelf("bob", "next"))
        self.shelf("bob", "pass", "job", "--note", "works")

    def test_setting_up_twice_changes_nothing(self):
        self.clone("bob")
        before = self.hub()
        self.assertIn("already here", sh(self.top / "bob", sys.executable, str(HERE / "shelf.py"), "init", "--purpose", "Other"))
        self.assertEqual(self.hub(), before)


if __name__ == "__main__":
    unittest.main()
