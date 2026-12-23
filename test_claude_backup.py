"""python -m unittest -v"""
import json
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import claude_backup as cb


def line(**kw):
    return json.dumps(kw, ensure_ascii=False, separators=(",", ":")) + "\n"


class Case(unittest.TestCase):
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
            (path / n).parent.mkdir(parents=True, exist_ok=True)
            (path / n).write_text(data, "utf-8")
        f = pc.projects / cb.slugify(str(path)) / f"{sid}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(line(type="user", cwd=str(path), sessionId=sid,
                          message={"role": "user", "content": text})
                     + line(type="user", cwd=str(path / "sub"), sessionId=sid,
                            message={"role": "user", "content": f'see "cwd":"{path}"'}), "utf-8")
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
        with open(self.session(self.old, path), "a") as f:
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
        (path / "link").symlink_to("index.php")
        mem = self.session(self.old, path).parent / "memory"
        mem.mkdir()
        (mem / "MEMORY.md").write_text("note")
        self.old.config.write_text(json.dumps({
            "oauthAccount": {"secret": 1}, "mcpServers": {"x": {"command": "x"}},
            "projects": {str(path): {"allowedTools": ["Bash"], "hasTrustDialogAccepted": True}}}))
        (self.old.claude / ".credentials.json").write_text("TOPSECRET")
        (self.old.claude / "settings.json").write_text('{"model":"opus"}')
        (self.old.claude / "history.jsonl").write_text(
            line(display="hi", timestamp=5, project=str(path), sessionId="s1")
            + line(display="other", timestamp=6, project="/else", sessionId="zz"))
        (self.new.home / ".claude").mkdir()
        (self.new.claude / "history.jsonl").write_text(line(display="n", timestamp=9, project="/n"))

        self.assertEqual(self.back_up().warnings, [])
        with zipfile.ZipFile(self.out) as z:
            everything = "\n".join(z.namelist()) + z.read("manifest.json").decode()
        for absent in ("credentials", "node_modules", "oauthAccount", "hasTrust"):
            self.assertNotIn(absent, everything)
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o600)

        res = self.restore()
        self.assertEqual(res.warnings, [])
        there = self.new.home / "Έργα/my app"
        self.assertEqual((there / ".env").read_text(), "KEY=1")
        self.assertTrue(os.access(there / "run.sh", os.X_OK))
        self.assertTrue((there / "empty").is_dir())
        self.assertEqual(os.readlink(there / "link"), "index.php")
        self.assertLess(abs((there / ".env").stat().st_mtime - (path / ".env").stat().st_mtime), 2)
        rows = [json.loads(x) for x in self.session(self.new, there).read_text("utf-8").splitlines()]
        self.assertEqual([r["cwd"] for r in rows], [str(there), str(there / "sub")])
        self.assertIn(str(path), rows[1]["message"]["content"])      # the talk is untouched
        self.assertTrue((self.session(self.new, there).parent / "memory/MEMORY.md").exists())
        config = json.loads(self.new.config.read_text())
        self.assertEqual(config["projects"], {str(there): {"allowedTools": ["Bash"]}})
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
        p.path = r"D:\work"
        self.assertEqual(cb.suggest_target(b, p, self.new), str(self.new.home / "work"))
        fix = cb._path_rewriter(r"C:\Users\mad\a", "/home/i/a")
        self.assertEqual(fix(rb'{"cwd":"C:\\Users\\mad\\a\\sub\\x"}'), b'{"cwd":"/home/i/a/sub/x"}')
        self.assertEqual(fix(rb'{"cwd":"C:\\Users\\mad\\ab"}'), rb'{"cwd":"C:\\Users\\mad\\ab"}')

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


if __name__ == "__main__":
    unittest.main()
