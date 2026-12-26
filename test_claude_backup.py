"""python -m unittest -v"""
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
        return cb.Places(home, home / ".claude", home / ".claude.json", (home / "app",))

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


class DesktopApp(Computers):
    """The list of sessions that the Claude desktop app keeps for itself."""
    ONE, TWO, THREE = ("%s-0000-4000-8000-000000000000" % (c * 8) for c in "abc")

    def app(self, pc, account=ONE, organization=TWO):
        """Signed in to the desktop app, which was used once."""
        folder = pc.desktop[0] / "claude-code-sessions" / account / organization
        folder.mkdir(parents=True)
        write(pc.desktop[0] / "config.json", json.dumps({"lastKnownAccountUuid": account}))
        return folder

    def record(self, folder, name="local_x", **kw):
        write(folder / f"{name}.json", json.dumps({"sessionId": name, **kw}))

    def listed(self, folder):
        rows = [json.loads(f.read_text("utf-8")) for f in sorted(folder.glob("local_*.json"))]
        for f, row in zip(sorted(folder.glob("local_*.json")), rows):
            self.assertEqual(f.stem, row["sessionId"])
        return {r["cliSessionId"]: r for r in rows}

    def test_keeps_what_the_app_knew(self):
        path = self.project(self.old, "Έργα/site")
        self.record(self.app(self.old), cliSessionId="s1", cwd=str(path), originCwd=str(path),
                    title="Η φόρμα", titleSource="user", isArchived=True, createdAt=1000,
                    lastActivityAt=2000, lastFocusedAt=3000, model="opus",
                    permissionMode="bypassPermissions", remoteMcpServersConfig=[{"key": "SECRET"}],
                    transcriptUnavailable=True)
        self.back_up()
        with zipfile.ZipFile(self.out) as z:
            self.assertNotIn(b"SECRET", z.read("manifest.json"))
        here = self.app(self.new, self.THREE, self.ONE)           # another account
        res = self.restore()
        self.assertEqual((res.listed, res.desktop_note, res.warnings), (1, "", []))
        there = str(self.new.home / "Έργα/site")
        self.assertEqual(self.listed(here), {"s1": {
            "sessionId": "local_x", "cliSessionId": "s1", "cwd": there, "originCwd": there,
            "title": "Η φόρμα", "titleSource": "user", "isArchived": True, "createdAt": 1000,
            "lastActivityAt": 2000, "lastFocusedAt": 3000, "model": "opus",
            "permissionMode": "default", "remoteMcpServersConfig": [],
            "alwaysAllowedReasons": [], "sessionPermissionUpdates": []}})
        self.assertEqual(self.restore().listed, 0)                # nothing doubled

    def test_backup_made_before_the_app_was_known(self):
        self.project(self.old, "a", age=3)
        when = self.session(self.old, self.old.home / "a").stat().st_mtime
        self.back_up()
        with zipfile.ZipFile(self.out) as z:
            parts = {i: z.read(i) for i in z.infolist()}
        with zipfile.ZipFile(self.out, "w") as z:
            for i, data in parts.items():
                if i.filename == "manifest.json":
                    data = json.loads(data)
                    del data["desktop"]
                    data = json.dumps(data)
                z.writestr(i, data)
        self.restore(desktop=False)                               # what was done until now
        here = self.app(self.new)
        self.assertEqual(self.restore().listed, 1)
        row = self.listed(here)["s1"]
        self.assertEqual((row["title"], row["cwd"], row["isArchived"]),
                         ("Fix the form", str(self.new.home / "a"), False))
        for k in ("createdAt", "lastActivityAt", "lastFocusedAt"):
            self.assertIs(type(row[k]), int)
            self.assertLess(abs(row[k] / 1000 - when), 2)

    def test_start_comes_from_the_transcript(self):
        path = self.project(self.old, "a")
        with open(self.session(self.old, path), "a", newline="") as f:
            f.write(line(type="user", entrypoint="cli", timestamp="2026-01-02T03:04:05.678Z"))
        self.back_up()
        here = self.app(self.new)
        self.restore()
        self.assertEqual(self.listed(here)["s1"]["createdAt"], 1767323045678)

    def test_leaves_out_what_nobody_would_look_for(self):
        for sid in ("deleted", "earlier", "program", "empty", "good", "asked",
                    "released"):
            path = self.project(self.old, "a", sid)
        self.session(self.old, path, "empty").write_text(line(type="user", cwd=str(path)))
        for sid in ("program", "asked"):
            with open(self.session(self.old, path, sid), "a", newline="") as f:
                f.write(line(type="user", entrypoint="sdk-cli", timestamp="2026-01-02T03:04:05Z"))
        app = self.app(self.old)
        write(app / "deleted_deleted", "1")
        write(self.session(self.old, path).parent / "released.desktop-released.json",
              '{"reason":"delete"}')
        self.record(app, cliSessionId="good", priorCliSessionIds=["earlier"], lastActivityAt=None)
        self.record(app, "local_y", cliSessionId="asked")
        self.back_up()
        here = self.app(self.new)
        self.assertEqual(self.restore().listed, 2)
        self.assertEqual(set(self.listed(here)), {"good", "asked"})
        self.assertGreater(self.listed(here)["good"]["lastActivityAt"], 1e12)
        self.assertTrue(self.session(self.new, self.new.home / "a", "deleted").exists())

    def test_what_the_app_has_here_stays(self):
        self.project(self.old, "a")
        self.project(self.old, "b", "s2")
        old = self.app(self.old)
        self.record(old, cliSessionId="s1", title="old")
        self.record(old, "local_y", cliSessionId="s2", title="two")
        self.back_up()
        here = self.app(self.new)
        self.record(here, "local_z", cliSessionId="s1", title="mine")
        self.record(here, "local_y", cliSessionId="other", title="other")
        write(here / "local_bad.json", "{broken")
        self.record(here, "local_odd", cliSessionId=["x"], priorCliSessionIds=3)
        self.assertEqual(self.restore(replace=True).listed, 1)
        (here / "local_bad.json").unlink()
        (here / "local_odd.json").unlink()
        rows = self.listed(here)
        self.assertEqual({k: r["title"] for k, r in rows.items()},
                         {"s1": "mine", "other": "other", "s2": "two"})
        self.assertEqual(rows["s2"]["sessionId"], "local_s2")

    def test_worktree_keeps_its_main_folder(self):
        main = self.project(self.old, "a")
        tree = self.project(self.old, "a/.claude/worktrees/w", "s2")
        self.record(self.app(self.old), cliSessionId="s2", cwd=str(tree), originCwd=str(main))
        self.back_up()
        here = self.app(self.new)
        self.restore()
        row = self.listed(here)["s2"]
        self.assertEqual(row["originCwd"], str(self.new.home / "a"))
        self.assertEqual(row["cwd"], str(self.new.home / "a/.claude/worktrees/w"))

    def test_finds_the_account(self):
        app = self.new.desktop[0]
        self.assertIsNone(cb.desktop_list(self.new))
        write(app / "config.json", json.dumps({"lastKnownAccountUuid": self.ONE}))
        other = app / "claude-code-sessions" / self.TWO / self.TWO
        other.mkdir(parents=True)
        self.assertIsNone(cb.desktop_list(self.new))              # not a list that is shown
        mine = app / "claude-code-sessions" / self.ONE
        self.record(mine / self.TWO, cliSessionId="a")
        self.record(mine / self.THREE, cliSessionId="b")
        for name, when in ((self.TWO, 2e9), (self.THREE, 1e9)):
            for f in (mine / name / "local_x.json", mine / name):
                os.utime(f, (when, when))
        self.assertEqual(cb.desktop_list(self.new), mine / self.TWO)
        # The open organization, even before it has a folder.
        open_one = self.TWO.replace("b", "d")
        write(app / "config.json", json.dumps({"lastKnownAccountUuid": self.ONE,
                                               "lastActiveOrgUuid": open_one}))
        self.assertEqual(cb.desktop_list(self.new), mine / open_one)
        (app / "config.json").unlink()
        self.assertIsNotNone(cb.desktop_list(self.new))

    def test_says_what_to_do_without_the_app(self):
        self.project(self.old, "a")
        self.back_up()
        self.assertEqual(self.restore().desktop_note, "")         # never used the app
        self.record(self.app(self.old), cliSessionId="s1")
        self.back_up()
        self.assertIn("sign in", self.restore().desktop_note)
        self.new.desktop[0].mkdir()
        res = self.restore()
        self.assertIn("sign in", res.desktop_note)
        self.assertEqual(os.listdir(self.new.desktop[0]), [])

    def test_only_for_the_folder_in_use(self):
        usual = Path.home() / ".claude"
        with mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_CONFIG_DIR", None)
            self.assertTrue(cb.Places.at(usual).desktop)
            self.assertEqual(cb.Places.at(self.tmp).desktop, ())
            os.environ["CLAUDE_CONFIG_DIR"] = str(self.tmp)
            self.assertTrue(cb.Places.find().desktop)
            self.assertEqual(cb.Places.at(usual).desktop, ())
        self.new.desktop = ()
        with mock.patch("claude_backup.desktop_folders", lambda home: (self.tmp,)):
            self.assertIn("does not use", cb.list_here(self.new).desktop_note)

    def test_adds_what_is_here_and_restores_nothing(self):
        path = self.project(self.old, "a")
        self.record(self.app(self.old), cliSessionId="s1", title="Mine", originCwd=str(path))
        self.back_up()
        chosen = self.new.home / "Work" / "a"
        self.restore({cb.slugify(str(path)): str(chosen)})
        (chosen / "index.php").unlink()                           # work done since then
        self.project(self.new, "later", "s2", text="New here")
        here = self.app(self.new)
        res = cb.list_here(self.new, cb.open_backup(self.out))
        self.assertEqual((res.listed, res.files, res.warnings), (2, 0, []))
        rows = self.listed(here)
        self.assertEqual({k: (r["title"], r["cwd"], r["originCwd"]) for k, r in rows.items()}, {
            "s1": ("Mine", str(chosen), str(chosen)),
            "s2": ("New here", str(self.new.home / "later"), str(self.new.home / "later"))})
        self.assertEqual(os.listdir(chosen), [])
        self.assertFalse((self.new.home / "a").exists())
        self.assertEqual(cb.list_here(self.new).listed, 0)

    def test_corrects_a_record_whose_folder_is_gone(self):
        self.project(self.old, "a")
        self.project(self.old, "b", "s2")
        self.back_up()
        here = self.app(self.new)
        self.record(here, cliSessionId="s1", cwd=str(self.tmp / "gone"), color="red",
                    transcriptUnavailable=True)
        self.record(here, "local_y", cliSessionId="s2", cwd=str(self.tmp))
        self.assertEqual(self.restore().listed, 1)
        there = str(self.new.home / "a")
        rows = self.listed(here)
        self.assertEqual(rows["s1"], {"sessionId": "local_x", "cliSessionId": "s1", "cwd": there,
                                      "originCwd": there, "color": "red"})
        self.assertEqual(rows["s2"]["cwd"], str(self.tmp))

    def test_sessions_that_begin_with_something_else(self):
        path = self.project(self.old, "a")
        command = "<command-message>init</command-message>\n<command-name>/init</command-name>"
        said = line(type="assistant", message={"role": "assistant", "content": []})
        for sid, content, then in (
                ("command", command, said), ("cleared", command.replace("init", "clear"), ""),
                ("editor", [{"type": "text", "text": "<ide_opened_file>x</ide_opened_file>"},
                            {"type": "text", "text": "Fix the login"}], said),
                ("both", command, said + line(type="user", cwd=str(path), message={
                    "role": "user", "content": "Now the menu"}))):
            write(self.session(self.old, path, sid), line(type="user", cwd=str(path), message={
                "role": "user", "content": content}) + then)
        self.back_up()
        here = self.app(self.new)
        self.restore()
        self.assertEqual({k: r["title"] for k, r in self.listed(here).items()}, {
            "s1": "Fix the form", "command": "/init", "editor": "Fix the login",
            "both": "Now the menu"})

    @unittest.skipIf(WINDOWS, "Windows has another sign")
    def test_notices_the_open_app(self):
        lock = self.new.desktop[0] / "SingletonLock"
        lock.parent.mkdir()
        self.assertFalse(cb.desktop_running(self.new))
        lock.symlink_to(f"my-pc-{os.getpid()}")
        self.assertTrue(cb.desktop_running(self.new))
        child = subprocess.Popen([sys.executable, "-c", ""])
        child.wait()
        lock.unlink()
        lock.symlink_to(f"my-pc-{child.pid}")
        self.assertFalse(cb.desktop_running(self.new))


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
