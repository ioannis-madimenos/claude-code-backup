"""Runs the window without a screen, through one backup and one restore."""
import os
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
except ImportError:
    raise unittest.SkipTest("needs PySide6")

import claude_backup as cb
import claude_backup_gui as gui
from test_claude_backup import Computers


class Window(Computers):
    def setUp(self):
        super().setUp()
        self.app = QApplication.instance() or QApplication([])
        self.app.setStyle(gui.Look("Fusion"))
        prefs = str(self.tmp / "prefs.ini")
        for target, value in (("claude_backup_gui.QSettings",
                               lambda *_: QSettings(prefs, QSettings.IniFormat)),
                              ("claude_backup.Places.find", lambda: self.old)):
            patch = mock.patch(target, value)
            patch.start()
            self.addCleanup(patch.stop)

    def until(self, ready):
        end = time.time() + 30
        while not ready():
            self.assertLess(time.time(), end, "took too long")
            self.app.processEvents()
            time.sleep(.005)

    def test_backup_and_restore(self):
        self.project(self.old, "site", files={"index.php": "<?php"})
        self.project(self.old, "app", "s2")
        ids = ("%s-0000-4000-8000-000000000000" % (c * 8) for c in "ab")
        (self.new.desktop[0] / "claude-code-sessions").joinpath(*ids).mkdir(parents=True)
        w = gui.Window()
        w.show()
        w.back.folder = self.tmp / "usb"
        self.until(lambda: w.back.measured)
        self.assertEqual(w.back.main.text(), "Back up everything")
        w.back.main.click()
        self.until(lambda: not w.busy)
        self.assertIn("is ready", w.status_title.text())
        w.grab()
        w.places = self.new
        w.tabs.button(1).click()
        w.restore.open(str(next((self.tmp / "usb").glob("*.zip"))))
        self.assertTrue(w.restore.main.isEnabled())
        w.restore.main.click()
        self.until(lambda: not w.busy)
        self.assertEqual(w.status_title.text(), "2 projects restored")
        self.assertIn("2 sessions added to the Claude desktop app", w.status_text.text())
        self.assertEqual((self.new.home / "site/index.php").read_text(), "<?php")
        self.until(lambda: w.back.measured)
        self.assertEqual(len(cb.find_projects(self.new)), 2)
        self.project(self.new, "later", "s3")
        w.restore.add.click()
        self.until(lambda: not w.busy)
        self.assertEqual(w.status_title.text(), "1 session added to the Claude desktop app")
        w.close()


if __name__ == "__main__":
    unittest.main()
