"""python -m unittest -v"""
import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import claude_backup as cb

WINDOWS = os.name == "nt"

def line(**kw):
    return json.dumps(kw, ensure_ascii=False, separators=(",", ":")) + "\n"


def write(path, text):
    """Exactly these characters, also on Windows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


class Computers(unittest.TestCase):
    """An old and a new computer, each with its own home folder."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.old, self.new = self.pc("old/home/mad"), self.pc("new/home/ioannis")
        self.out = self.tmp / "usb" / "backup.zip"

    def pc(self, name):
        home = self.tmp / name
        home.mkdir(parents=True)
        return cb.Places(home, home / ".claude", home / ".claude.json")

    def project(self, pc, name, sid="s1", text="Fix the form", files=None, age=0):
        path = pc.home / name
        path.mkdir(parents=True, exist_ok=True)
        for n, data in (files or {"index.php": "<?php"}).items():
            write(path / n, data)
        f = pc.projects / cb.slugify(str(path)) / f"{sid}.jsonl"
        write(f, line(type="user", cwd=str(path), sessionId=sid,
                      message={"role": "user", "content": text})
                 + line(type="user", cwd=str(path / "sub"), sessionId=sid,
                        message={"role": "user", "content": f'see "cwd":"{path}"'}))
        when = time.time() - age * 86400
        os.utime(f, (when, when))
        return path

    def back_up(self, **kw):
        return cb.back_up(self.old, cb.find_projects(self.old), self.out, **kw)

    def restore(self, targets=None, **kw):
        b = cb.open_backup(self.out)
        if targets is None:
            targets = {p.slug: cb.suggest_target(b, p, self.new) for p in b.projects}
        return cb.restore(self.new, b, targets, **kw)

    def stops(self, step=1, **kw):
        """Restores on an empty computer again and again, cancelled a little later each time."""
        calls = []
        self.restore(cancelled=lambda: calls.append(1), **kw)
        for stop in range(0, len(calls), step):
            shutil.rmtree(self.new.home)
            self.new.home.mkdir()
            n = iter(range(10**6))
            with self.assertRaises(cb.Cancelled):
                self.restore(cancelled=lambda: next(n) >= stop, **kw)
            yield stop

    def session(self, pc, path, sid="s1"):
        return pc.projects / cb.slugify(str(path)) / f"{sid}.jsonl"


class Backup(Computers):
    # -- names --
    def test_slug_matches_claude_code(self):
        # Folder names made by Claude Code 2.1.357 itself.
        self.assertEqual(cb.slugify("/tmp/oldpc/home/mad/Έργα/my app"),
                         "-tmp-oldpc-home-mad------my-app")
        long = "/tmp/oldpc/home/mad/" + "long-dir-name-" * 10 + "/" + "second-long-" * 8
        self.assertTrue(cb.slugify(long).endswith("-second-long-sec-h83e3y"))

    # -- finding --
    def test_find(self):
        a = self.project(self.old, "work/site.gr", text="Διόρθωσε τη φόρμα")
        gone = self.project(self.old, "gone", "s2", age=3)
        (gone / "index.php").unlink()
        gone.rmdir()
        self.project(self.old, ".", "s3", age=5)
        found = cb.find_projects(self.old)
        self.assertEqual([p.path for p in found], [str(a), str(gone), str(self.old.home)])
        self.assertEqual(found[0].sessions[0].title, "Διόρθωσε τη φόρμα")
        self.assertEqual([p.has_files for p in found], [True, False, False])

    def test_titles_prefer_the_name_you_gave(self):
        path = self.project(self.old, "a")
        with open(self.session(self.old, path), "a", newline="") as f:
            f.write(line(type="ai-title", aiTitle="Generated") + line(type="custom-title", customTitle="Mine")
                    + line(type="ai-title", aiTitle="Later"))
        self.assertEqual(cb.find_projects(self.old)[0].sessions[0].title, "Mine")

    # -- round trip --
    def test_moves_to_another_user(self):
        path = self.project(self.old, "Έργα/my app", files={
            "index.php": "<?php", ".env": "KEY=1", "run.sh": "x", "node_modules/a.js": "1",
            "package.json": "{}", ".git/HEAD": "ref"})
        (path / "run.sh").chmod(0o755)
        (path / "empty").mkdir()
        try:
            (path / "link").symlink_to("index.php")
        except OSError:                              # Windows without the right to do it
            pass
        mem = self.session(self.old, path).parent / "memory"
        mem.mkdir()
        (mem / "MEMORY.md").write_text("note")
        self.old.config.write_text(json.dumps({
            "oauthAccount": {"secret": 1}, "mcpServers": {"x": {"command": "x"}},
            "projects": {path.as_posix(): {"allowedTools": ["Bash"], "hasTrustDialogAccepted": True}}}))
        (self.old.claude / ".credentials.json").write_text("TOPSECRET")
        (self.old.claude / "settings.json").write_text('{"model":"opus"}')
        write(self.old.claude / "history.jsonl",
              line(display="hi", timestamp=5, project=str(path), sessionId="s1")
              + line(display="other", timestamp=6, project="/else", sessionId="zz"))
        write(self.new.claude / "history.jsonl", line(display="n", timestamp=9, project="/n"))

        self.assertEqual(self.back_up().warnings, [])
        with zipfile.ZipFile(self.out) as z:
            everything = "\n".join(z.namelist()) + z.read("manifest.json").decode()
        for absent in ("credentials", "node_modules", "oauthAccount", "hasTrust"):
            self.assertNotIn(absent, everything)
        if not WINDOWS:
            self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)

        res = self.restore()
        self.assertEqual(res.warnings, [])
        there = self.new.home / "Έργα/my app"
        self.assertEqual((there / ".env").read_text(), "KEY=1")
        self.assertTrue(WINDOWS or os.access(there / "run.sh", os.X_OK))
        self.assertTrue((there / "empty").is_dir())
        if (path / "link").is_symlink():
            self.assertEqual(os.readlink(there / "link"), "index.php")
        self.assertLess(abs((there / ".env").stat().st_mtime - (path / ".env").stat().st_mtime), 2)
        rows = [json.loads(x) for x in self.session(self.new, there).read_text("utf-8").splitlines()]
        self.assertEqual([r["cwd"] for r in rows], [str(there), str(there / "sub")])
        self.assertIn(str(path), rows[1]["message"]["content"])      # the talk is untouched
        self.assertTrue((self.session(self.new, there).parent / "memory/MEMORY.md").exists())
        config = json.loads(self.new.config.read_text())
        self.assertEqual(config["projects"], {there.as_posix(): {"allowedTools": ["Bash"]}})
        self.assertIn("x", config["mcpServers"])
        self.assertEqual(json.loads((self.new.claude / "settings.json").read_text()),
                         {"model": "opus", "cleanupPeriodDays": cb.KEEP_DAYS})
        history = [json.loads(x) for x in (self.new.claude / "history.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual([h["display"] for h in history], ["hi", "n"])
        self.assertEqual(history[0]["project"], str(there))
        # Again: nothing to do, nothing doubled.
        again = self.restore()
        self.assertEqual((again.files, again.replaced), (0, 0))
        self.assertEqual(len((self.new.claude / "history.jsonl").read_text().splitlines()), 2)

    def test_same_place_keeps_transcripts_byte_for_byte(self):
        path = self.project(self.old, "a")
        before = self.session(self.old, path).read_bytes()
        self.back_up()
        self.session(self.old, path).unlink()
        cb.restore(self.old, cb.open_backup(self.out), {cb.slugify(str(path)): str(path)})
        self.assertEqual(self.session(self.old, path).read_bytes(), before)

    def test_existing_files(self):
        self.project(self.old, "a", files={"f": "backup"})
        self.back_up()
        (self.new.home / "a").mkdir()
        mine = self.new.home / "a/f"
        mine.write_text("mine")
        os.utime(mine, (1e9, 1e9))
        self.assertEqual(self.restore().kept, 1)
        self.assertEqual(mine.read_text(), "mine")
        res = self.restore(replace=True)
        self.assertEqual(mine.read_text(), "backup")
        self.assertEqual([f.read_text() for f in res.replaced_dir.rglob("f") if f.is_file()], ["mine"])

    def test_project_inside_another_is_stored_once(self):
        self.project(self.old, "work", "s1", files={"top": "1"})
        self.project(self.old, "work/site", "s2", files={"page": "2"})
        self.back_up()
        with zipfile.ZipFile(self.out) as z:
            self.assertEqual(sum(n.endswith("/page") for n in z.namelist()), 1)
        b = cb.open_backup(self.out)
        inner = next(p for p in b.projects if p.name == "site")
        self.restore({inner.slug: str(self.new.home / "alone")})
        self.assertEqual((self.new.home / "alone/page").read_text(), "2")
        self.assertFalse((self.new.home / "alone/top").exists())

    def test_backup_inside_a_project_leaves_itself_out(self):
        self.out = self.project(self.old, "a") / "b.zip"
        self.back_up()
        self.back_up()
        with zipfile.ZipFile(self.out) as z:
            self.assertFalse([n for n in z.namelist() if "b.zip" in n])

    def test_windows_backup(self):
        b = cb.Backup(self.out, 0, "", "Windows", r"C:\Users\mad", [], False, {})
        p = cb.Project("x", r"C:\Users\mad\work\site")
        self.assertEqual(p.name, "site")
        self.assertEqual(cb.suggest_target(b, p, self.new), str(self.new.home / "work/site"))
        p.path = r"Q:\work"                           # a drive that is not here
        self.assertEqual(cb.suggest_target(b, p, self.new), str(self.new.home / "work"))
        fix = cb._path_rewriter(r"C:\Users\mad\a", "/home/i/a")
        self.assertEqual(fix(rb'{"cwd":"C:\\Users\\mad\\a\\sub\\x"}'), b'{"cwd":"/home/i/a/sub/x"}')
        self.assertEqual(fix(rb'{"cwd":"C:\\Users\\mad\\ab"}'), rb'{"cwd":"C:\\Users\\mad\\ab"}')

    def test_one_project_with_two_spellings_becomes_one(self):
        old = cb.Backup(self.out, 0, "", "Windows", r"C:\Users\mad",
                        [cb.Project("C--Users-mad-a", r"C:\Users\mad\a"),
                         cb.Project("c--users-mad-a", r"c:\users\mad\a"),
                         cb.Project("Q--x-a", r"Q:\x\a"), cb.Project("q--y-a", r"Q:\y\a")], False, {})
        t = cb.suggest_targets(old, self.new)
        self.assertTrue(cb.same_path(t["C--Users-mad-a"], t["c--users-mad-a"])
                        or not WINDOWS and t["c--users-mad-a"].lower() == t["C--Users-mad-a"].lower())
        self.assertEqual(len({os.path.normcase(x) for x in t.values()}), 3)

    def test_posix_paths_become_windows_paths(self):
        fix = cb._path_rewriter("/home/mad/a", r"C:\Users\i\a")
        self.assertEqual(fix(b'{"cwd":"/home/mad/a/sub/x"}'),
                         rb'{"cwd":"C:\\Users\\i\\a\\sub\\x"}')
        self.assertEqual(fix(b'{"cwd":"/home/mad/ab"}'), b'{"cwd":"/home/mad/ab"}')

    def test_links_follow_the_project(self):
        b = cb.Backup(self.out, 0, "", "Linux", "/home/mad", [], False, {})
        new = str(self.new.home / "a")
        self.assertEqual(cb._link_target("/home/mad/a/x/y", b, "/home/mad/a", new),
                         os.path.join(new, "x", "y"))
        self.assertEqual(cb._link_target("/usr/bin/php", b, "/home/mad/a", new), "/usr/bin/php")

    def test_names_windows_refuses(self):
        for bad in ("a:b", "what?", "CON", "nul.txt", "end.", "end ", "a\\b", "x|y"):
            self.assertTrue(cb.bad_on_windows(bad), bad)
        for good in (".env", "console", "Έργα", "com", "a.b.c", ".git"):
            self.assertFalse(cb.bad_on_windows(good), good)

    def test_very_long_paths(self):
        path = self.project(self.old, "a")
        deep = Path(cb.long_path(path)).joinpath(*["folder-with-a-long-name"] * 14)
        deep.mkdir(parents=True)
        (deep / "f").write_text("deep")
        self.assertEqual(self.back_up().warnings, [])
        self.assertEqual(self.restore().warnings, [])
        there = Path(cb.long_path(self.new.home / "a")).joinpath(*["folder-with-a-long-name"] * 14)
        self.assertEqual((there / "f").read_text(), "deep")
        for pc in (self.old, self.new):                # the usual clean-up cannot reach these
            shutil.rmtree(cb.long_path(pc.home / "a"))

    @unittest.skipIf(sys.platform in ("win32", "darwin"), "needs names that differ in capitals")
    def test_names_that_differ_only_in_capitals_both_survive_on_linux(self):
        self.project(self.old, "a", files={"Readme": "1", "readme": "2"})
        self.back_up()
        self.restore()
        self.assertEqual((self.new.home / "a/readme").read_text(), "2")

    def test_names_that_clash_here_are_reported(self):
        self.project(self.old, "a", files={"Readme": "1"})
        self.back_up()
        with zipfile.ZipFile(self.out, "a") as z:
            prefix = json.loads(z.read("manifest.json"))["projects"][0]["code"]
            z.writestr(prefix + "/readme", "2")
        res = self.restore()
        clash = os.path.exists(self.new.home / "a/README")
        self.assertEqual(len(res.warnings), 1 if clash else 0)
        self.assertEqual((self.new.home / "a/Readme").read_text(), "1")

    def test_notices_an_open_session(self):
        write(self.new.claude / "sessions" / "1.json", json.dumps({"pid": os.getpid()}))
        self.assertTrue(cb.claude_running(self.new))
        child = subprocess.Popen([sys.executable, "-c", ""])
        child.wait()
        write(self.new.claude / "sessions" / "1.json", json.dumps({"pid": child.pid}))
        self.assertFalse(cb.claude_running(self.new))

    # -- when things go wrong --
    def test_cancel_and_failure_leave_the_previous_backup(self):
        self.project(self.old, "a")
        calls = []
        self.back_up(cancelled=lambda: calls.append(1))
        before = self.out.read_bytes()
        for stop in range(len(calls)):              # at every point where it can stop
            n = iter(range(10**6))
            with self.assertRaises(cb.Cancelled):
                self.back_up(cancelled=lambda: next(n) >= stop)
            self.assertEqual(self.out.read_bytes(), before)
            self.assertEqual(os.listdir(self.out.parent), ["backup.zip"])

    def test_foreign_and_damaged_files(self):
        self.out.parent.mkdir()
        self.out.write_text("hello")
        self.assertRaises(cb.BackupError, cb.open_backup, self.out)
        with zipfile.ZipFile(self.out, "w") as z:
            z.writestr("a", "b")
        self.assertRaises(cb.BackupError, cb.open_backup, self.out)

    def test_damaged_file_is_reported_and_the_rest_restored(self):
        self.project(self.old, "a", files={"x.zip": "SENTINEL-DATA", "ok": "ok"})
        self.back_up()
        self.out.write_bytes(self.out.read_bytes().replace(b"SENTINEL-DATA", b"SENTINEL-DATB"))
        res = self.restore()
        self.assertEqual(len(res.warnings), 1)
        self.assertFalse((self.new.home / "a/x.zip").exists())
        self.assertEqual((self.new.home / "a/ok").read_text(), "ok")

    def test_names_cannot_leave_the_folder(self):
        for bad in ("../x", "a/../../x", "/etc/x", "a//b"):
            self.assertRaises(cb.BackupError, cb._safe_join, self.tmp, bad)

    def test_unreadable_settings_are_not_overwritten(self):
        self.project(self.old, "a")
        self.back_up()
        self.new.claude.mkdir()
        (self.new.claude / "settings.json").write_text("{broken")
        res = self.restore()
        self.assertEqual((self.new.claude / "settings.json").read_text(), "{broken")
        self.assertEqual(len(res.warnings), 1)

    def test_counts_sessions_about_to_expire(self):
        self.project(self.old, "a", age=40)
        self.assertEqual(cb.old_sessions(cb.find_projects(self.old), self.new), 1)


def tree(folder):
    """Every file under folder with what is in it."""
    return {f.relative_to(folder).as_posix(): f.read_bytes()
            for f in sorted(folder.rglob("*")) if f.is_file()}


class GitFolders(Computers):
    """A repository is restored whole or not at all. These need no git."""
    GIT = {".git/HEAD": "ref: refs/heads/main\n", ".git/config": "[core]\n",
           ".git/logs/HEAD": "log 1\n", ".git/objects/aa/1": "one", ".git/index": "index",
           ".git/refs/heads/main": "1111\n", ".git/refs/tags/v1": "1111\n"}

    def backed_up(self, files=None):
        path = self.project(self.old, "a", files={"f": "backup", **(files or self.GIT)})
        self.assertEqual(self.back_up().warnings, [])
        return path, self.new.home / "a"

    def commit(self, there, git=".git"):
        """What a commit and `git gc` leave: a new object, packed refs, no loose ones."""
        write(there / git / "objects/pack/p", "one two")
        write(there / git / "packed-refs", "2222 refs/heads/main\n")
        write(there / git / "logs/HEAD", "log 1\nlog 2\n")
        for gone in ("refs/heads/main", "refs/tags/v1", "objects/aa/1"):
            (there / git / gone).unlink()

    def test_own_repository_is_kept_whole(self):
        _, there = self.backed_up()
        self.assertEqual(self.restore().warnings, [])
        self.assertEqual(self.restore().warnings, [])       # nothing changed, nothing to tell
        self.commit(there)
        (there / "f").unlink()
        before = tree(there / ".git")
        res = self.restore()
        self.assertEqual(tree(there / ".git"), before)
        self.assertEqual((there / "f").read_text(), "backup")   # other files still come back
        self.assertEqual(len(res.warnings), 1)
        self.assertIn(str(there / ".git"), res.warnings[0])

    def test_a_different_repository_is_kept_whole(self):
        _, there = self.backed_up()
        write(there / ".git/HEAD", "ref: refs/heads/other\n")
        self.assertEqual(len(self.restore().warnings), 1)
        self.assertEqual(list(tree(there / ".git")), ["HEAD"])

    def test_stopped_restore_can_be_completed(self):
        path, there = self.backed_up()
        for replace in (False, True):
            for _ in self.stops(replace=replace):
                # Until it is complete it has no HEAD, so git does not touch it.
                if (there / ".git/HEAD").exists():
                    self.assertEqual(tree(there / ".git"), tree(path / ".git"))
                res = self.restore(replace=replace)
                self.assertEqual((res.warnings, res.replaced), ([], 0))
                self.assertEqual(tree(there), tree(path))

    def test_full_disk_can_be_completed(self):
        path, there = self.backed_up()
        real, n = tempfile.mkstemp, iter(range(10**6))

        def full(*a, **kw):
            if next(n) >= 6:
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(*a, **kw)

        with mock.patch("tempfile.mkstemp", full), self.assertRaises(cb.BackupError):
            self.restore()
        self.assertTrue(tree(there / ".git"))
        self.assertNotEqual(tree(there), tree(path))
        self.assertEqual(self.restore().warnings, [])
        self.assertEqual(tree(there), tree(path))

    def test_partial_from_an_earlier_version_can_be_completed(self):
        path, there = self.backed_up()
        self.restore()
        for gone in ("index", "logs/HEAD", "objects/aa/1", "refs/heads/main", "refs/tags/v1"):
            (there / ".git" / gone).unlink()                # it wrote HEAD first
        write(there / ".git/objects/.ccb-x", "cut off by a power cut")
        self.assertEqual(self.restore().warnings, [])
        (there / ".git/objects/.ccb-x").unlink()
        self.assertEqual(tree(there), tree(path))

    def test_partial_that_was_worked_in_is_kept(self):
        _, there = self.backed_up()
        self.restore()
        (there / ".git/refs/heads/main").unlink()
        write(there / ".git/refs/heads/new", "3333\n")
        self.assertEqual(len(self.restore().warnings), 1)
        self.assertFalse((there / ".git/refs/heads/main").exists())

    def test_replace_swaps_the_whole_repository(self):
        path, there = self.backed_up()
        self.restore()
        self.assertEqual(self.restore(replace=True).replaced, 0)
        self.commit(there)
        mine = tree(there / ".git")
        res = self.restore(replace=True)
        self.assertEqual((res.warnings, res.replaced), ([], 1))
        self.assertEqual(tree(there / ".git"), tree(path / ".git"))      # no packed-refs left
        aside = res.replaced_dir.joinpath(*there.parts[1:], ".git")
        self.assertEqual(tree(aside), mine)

    def test_replace_that_cannot_move_the_old_one_does_not_mix(self):
        _, there = self.backed_up()
        self.restore()
        self.commit(there)
        before = tree(there / ".git")
        with mock.patch("shutil.move", side_effect=PermissionError(errno.EACCES, "in use")):
            res = self.restore(replace=True)
        self.assertEqual(tree(there / ".git"), before)
        self.assertEqual((len(res.warnings), res.replaced), (1, 0))

    def test_nested_repositories_are_judged_one_by_one(self):
        nested = {"lib/" + k: v for k, v in self.GIT.items()}
        other = {"other/" + k: v for k, v in self.GIT.items()}
        path, there = self.backed_up({**self.GIT, **nested, **other})
        self.restore()
        self.commit(there / "lib")
        shutil.rmtree(there / "other")
        lib = tree(there / "lib/.git")
        res = self.restore()
        self.assertEqual([w.split(": ")[0] for w in res.warnings], [str(there / "lib/.git")])
        self.assertEqual(tree(there / "lib/.git"), lib)
        for whole in (".git", "other/.git"):
            self.assertEqual(tree(there / whole), tree(path / whole))

    def test_bare_repository_beside_its_worktrees(self):
        bare = {k.replace(".git/", ".bare/"): v for k, v in self.GIT.items()}
        _, there = self.backed_up({".git": "gitdir: ./.bare\n", **bare})
        self.restore()
        self.commit(there, ".bare")
        before = tree(there / ".bare")
        self.assertEqual(len(self.restore().warnings), 1)
        self.assertEqual(tree(there / ".bare"), before)

    def test_git_file(self):
        path, there = self.backed_up({".git": "gitdir: /home/mad/main/.git/worktrees/a\n"})
        self.assertEqual(self.restore().warnings, [])
        self.assertEqual(self.restore().warnings, [])
        self.assertEqual(tree(there), tree(path))
        for mine in ({".git": "gitdir: /elsewhere\n"}, self.GIT):
            shutil.rmtree(there)
            for name, text in mine.items():
                write(there / name, text)
            before = tree(there)
            self.assertEqual(len(self.restore().warnings), 1)
            self.assertEqual(tree(there), {**before, "f": b"backup"})
            res = self.restore(replace=True)
            self.assertEqual((res.warnings, res.replaced), ([], 1))
            self.assertEqual(tree(there), tree(path))

    def test_folder_here_but_a_file_there(self):
        path, there = self.backed_up()
        write(there / ".git", "gitdir: /elsewhere\n")
        self.assertEqual(len(self.restore().warnings), 1)
        self.assertEqual((there / ".git").read_text(), "gitdir: /elsewhere\n")
        self.assertEqual(self.restore(replace=True).warnings, [])
        self.assertEqual(tree(there), tree(path))

    def test_two_projects_sent_to_one_folder_do_not_mix(self):
        a = self.project(self.old, "a", "s1", files=self.GIT)
        b = self.project(self.old, "b", "s2", files={".git/HEAD": "b", ".git/packed-refs": "b"},
                         age=1)
        self.back_up()
        there = self.new.home / "same"
        res = self.restore({cb.slugify(str(p)): str(there) for p in (a, b)})
        self.assertEqual(len(res.warnings), 1)
        self.assertEqual(tree(there / ".git"), tree(a / ".git"))


@unittest.skipUnless(shutil.which("git"), "needs git")
class RealGit(Computers):
    def git(self, folder, *args, ok=True):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                   GIT_DEFAULT_REF_FORMAT="files", GIT_CEILING_DIRECTORIES=str(self.tmp))
        r = subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com",
                            "-c", "gc.auto=0", "-c", "maintenance.auto=false",
                            "-c", "protocol.file.allow=always", *args], cwd=folder, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def commit(self, folder, message):
        write(folder / "work.txt", message)
        self.git(folder, "add", "work.txt")
        self.git(folder, "commit", "-qm", message)

    def repository(self, name="a"):
        path = self.project(self.old, name)
        self.git(path, "init", "-q")
        self.git(path, "symbolic-ref", "HEAD", "refs/heads/main")
        self.commit(path, "old work")
        return path

    def log(self, folder):
        return self.git(folder, "log", "--format=%s").splitlines()

    def test_new_commits_survive_gc_and_another_restore(self):
        self.repository()
        self.back_up()
        self.restore()
        there = self.new.home / "a"
        self.commit(there, "new work")
        self.git(there, "gc", "-q")
        self.assertFalse((there / ".git/refs/heads/main").exists())     # as the bug needs
        res = self.restore()
        self.assertEqual(self.log(there), ["new work", "old work"])
        self.assertEqual(self.git(there, "status", "--porcelain", "-uno"), "")
        self.git(there, "fsck", "--strict")
        self.assertEqual([w.split(": ")[0] for w in res.warnings], [str(there / ".git")])
        # Using the one from the backup gives exactly that, and keeps the new work.
        res = self.restore(replace=True)
        self.assertEqual(self.log(there), ["old work"])
        self.git(there, "fsck", "--strict")
        self.assertEqual(self.log(res.replaced_dir.joinpath(*there.parts[1:])),
                         ["new work", "old work"])

    def test_git_cannot_change_a_stopped_restore(self):
        path = self.repository()
        self.back_up()
        there = self.new.home / "a"
        for _ in self.stops(step=7):
            if there.exists():
                self.git(there, "status", ok=False)             # as an editor does by itself
            self.assertEqual(self.restore().warnings, [])
            self.assertEqual(tree(there), tree(path))
        self.git(there, "fsck", "--strict")

    def test_worktree_of_a_kept_repository(self):
        path = self.repository()
        self.git(path, "worktree", "add", "-q", ".claude/worktrees/w")
        self.back_up()
        back = lambda: cb.restore(self.old, cb.open_backup(self.out), {cb.slugify(str(path)): str(path)})
        self.commit(path, "new work")
        shutil.rmtree(path / ".claude")
        self.assertEqual(len(back().warnings), 1)               # its .git file still leads somewhere
        self.assertEqual(self.log(path / ".claude/worktrees/w"), ["old work"])
        self.git(path, "worktree", "remove", "--force", ".claude/worktrees/w")
        self.git(path, "gc", "-q")
        self.assertEqual(len(back().warnings), 2)               # and now it would not
        self.assertFalse((path / ".claude/worktrees/w/.git").exists())
        self.assertEqual(self.log(path), ["new work", "old work"])

    def test_submodule_of_a_kept_repository(self):
        lib = self.tmp / "lib"
        lib.mkdir()
        self.git(lib, "init", "-q")
        self.commit(lib, "lib")
        path = self.repository()
        self.git(path, "submodule", "--quiet", "add", str(lib), "sub")
        self.git(path, "commit", "-qm", "add sub")
        self.back_up()
        there = self.new.home / "a"
        self.assertEqual(self.restore().warnings, [])
        self.assertEqual(self.log(there / "sub"), ["lib"])
        # The submodule's own repository is inside the project's, and shares its fate.
        self.commit(there / "sub", "new in sub")
        self.git(there / "sub", "gc", "-q")
        self.assertEqual(len(self.restore().warnings), 1)
        self.assertEqual(self.log(there / "sub"), ["new in sub", "lib"])
        # A project here without that submodule must not get a .git file that leads nowhere.
        there.rename(self.new.home / "first")       # Windows does not delete read-only files
        there.mkdir()
        self.git(there, "init", "-q")
        self.commit(there, "another start")
        res = self.restore()
        self.assertEqual({w.split(": ")[0] for w in res.warnings},
                         {str(there / ".git"), str(there / "sub/.git")})
        self.assertTrue((there / "sub/work.txt").exists())
        self.assertFalse((there / "sub/.git").exists())
        self.git(there, "status")
        self.assertEqual(self.log(there), ["another start"])


@unittest.skipUnless(os.environ.get("WITH_CLAUDE_CODE") and shutil.which("claude"),
                     "set WITH_CLAUDE_CODE=1 to try it with the real Claude Code")
class RealClaudeCode(Computers):
    """Sessions made by Claude Code itself must open on the 'other computer'. It never
    reaches the internet: the address it is given does not answer."""

    def claude(self, pc, folder, *args):
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("CLAUDE", "ANTHROPIC"))}
        env.update(HOME=str(pc.home), USERPROFILE=str(pc.home), CLAUDE_CODE_MAX_RETRIES="0",
                   ANTHROPIC_API_KEY="sk-none", ANTHROPIC_BASE_URL="http://127.0.0.1:9")
        r = subprocess.run([shutil.which("claude"), "-p", *args], cwd=folder, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        return (r.stdout + r.stderr).decode("utf-8", "replace")

    def test_resume_after_moving(self):
        folders = [self.old.home / "work" / "site.gr", self.old.home / "Έργα" / "my app",
                   self.old.home / ("a-rather-long-folder-name-" * 4) / ("and-another-" * 5)]
        for f in folders:
            f.mkdir(parents=True)
            self.claude(self.old, f, "Fix the form")
        found = cb.find_projects(self.old)
        self.assertEqual({p.path for p in found}, set(map(str, folders)))
        self.assertTrue(all(p.has_files for p in found))
        self.assertEqual({cb.slugify(p.path) for p in found}, {p.slug for p in found})
        self.assertEqual(self.back_up().warnings, [])
        self.assertEqual(self.restore().warnings, [])
        shutil.rmtree(self.old.home)
        for p in found:
            there = self.new.home / Path(p.path).relative_to(self.old.home)
            file = self.session(self.new, there, p.sessions[0].id)
            before = file.stat().st_size
            said = self.claude(self.new, there, "--resume", p.sessions[0].id, "go on")
            self.assertNotIn("No conversation found", said)
            self.assertGreater(file.stat().st_size, before, said)
        self.assertEqual(len(cb.find_projects(self.new)), len(found))


if __name__ == "__main__":
    unittest.main()
