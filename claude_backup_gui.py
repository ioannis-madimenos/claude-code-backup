#!/usr/bin/env python3
"""Claude Code Backup window. Needs PySide6 (pip install -r requirements.txt) and
claude_backup.py in the same folder. Run either file to start it."""
from __future__ import annotations

import os
import shlex
import sys
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QSettings, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFontMetrics, QGuiApplication, QIcon,
                           QPainter, QPalette, QPen, QPixmap, QPolygonF)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox,
                               QDialog, QFileDialog, QFrame, QHBoxLayout, QHeaderView,
                               QLabel, QMessageBox, QPlainTextEdit, QProgressBar,
                               QProxyStyle, QPushButton, QRadioButton, QScrollArea,
                               QStackedWidget, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

import claude_backup as cb

LIGHT = dict(bg="#E9EDF2", card="#FFFFFF", line="#D3DAE3", ink="#18212B", soft="#566372",
             accent="#1D5FA8", hover="#174E8B", on="#FFFFFF", pick="#E3EDF8",
             good="#1B7248", bad="#A93226", track="#D6DDE6")
DARK = dict(bg="#12171D", card="#1B222A", line="#323D49", ink="#E8EDF2", soft="#9BA8B6",
            accent="#6FAEEF", hover="#8CBEF3", on="#0D1722", pick="#263748",
            good="#6CCB99", bad="#F08A7C", track="#303B47")

STYLE = """
QWidget {{ color: {ink}; }}
QMainWindow, #root, QDialog {{ background: {bg}; }}
#card {{ background: {card}; border: 1px solid {line}; border-radius: 10px; }}
QScrollArea, #plain {{ background: transparent; border: none; }}
#title {{ font-size: 13pt; font-weight: 600; }}
#head {{ font-weight: 600; }}
#soft {{ color: {soft}; }}
#good {{ color: {good}; font-weight: 600; }}
#bad {{ color: {bad}; font-weight: 600; }}
QPushButton {{ background: {card}; border: 1px solid {line}; border-radius: 7px; padding: 7px 14px; }}
QPushButton:hover {{ border-color: {soft}; }}
QPushButton:focus {{ border-color: {accent}; }}
QPushButton:disabled {{ color: {soft}; background: {bg}; }}
QPushButton#main {{ background: {accent}; color: {on}; border: 1px solid {accent};
                    font-weight: 600; padding: 11px; }}
QPushButton#main:hover {{ background: {hover}; }}
QPushButton#main:focus {{ border: 2px solid {ink}; padding: 10px; }}
QPushButton#main:disabled {{ background: {track}; border-color: {track}; color: {soft}; }}
#tabs {{ background: {track}; border-radius: 9px; }}
#tabs QPushButton {{ background: transparent; border: 1px solid transparent; padding: 6px 26px; }}
#tabs QPushButton:checked {{ background: {card}; font-weight: 600; }}
#tabs QPushButton:focus {{ border-color: {accent}; }}
QTreeWidget {{ background: {card}; border: none; outline: none; }}
QHeaderView::section {{ background: {card}; color: {soft}; border: none;
                        border-bottom: 1px solid {line}; padding: 6px 8px; }}
QProgressBar {{ background: {track}; border: none; border-radius: 4px; max-height: 8px; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 4px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {track}; border-radius: 3px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {soft}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QPlainTextEdit {{ background: {card}; border: 1px solid {line}; border-radius: 7px; }}
"""

SLUG = Qt.UserRole
SUB = Qt.UserRole + 1


def ago(when: float) -> str:
    if not when:
        return "–"
    days = (datetime.now().date() - datetime.fromtimestamp(when).date()).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    return f"{days} days ago" if days < 30 else f"{datetime.fromtimestamp(when):%d %b %Y}"


def count(n: int, one: str, many: str = "") -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def label(text="", name="", wrap=False) -> QLabel:
    w = QLabel(text)
    w.setObjectName(name)
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(wrap)
    return w


def short(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def make_icon() -> QIcon:
    """A box with an arrow going round it."""
    pm = QPixmap(128, 128)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#1D5FA8"))
    p.drawRoundedRect(4, 4, 120, 120, 26, 26)
    p.setPen(QPen(QColor("white"), 9, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(28, 72, 72, 28, 6, 6)
    p.drawLine(64, 24, 64, 58)
    p.drawLine(49, 44, 64, 59)
    p.drawLine(79, 44, 64, 59)
    p.end()
    return QIcon(pm)


# --------------------------------------------------------------------------
# Work outside the window's thread
# --------------------------------------------------------------------------
class Job(QThread):
    progress = Signal(float, str)
    done = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, work, parent: QObject):
        super().__init__(parent)
        self.work, self.stop, self._last = work, False, 0.0

    def report(self, done, total, what):
        now = time.monotonic()
        if now - self._last > 0.06:
            self._last = now
            self.progress.emit(done / total if total else -1.0, what)

    def run(self):
        try:
            result = self.work(self)
        except cb.Cancelled:
            self.cancelled.emit()
        except cb.BackupError as e:
            self.failed.emit(str(e))
        except Exception as e:                       # show it instead of vanishing
            self.failed.emit(f"Something unexpected went wrong: {type(e).__name__}: {e}")
        else:
            self.done.emit(result)


class Look(QProxyStyle):
    """Fusion, with check marks that stay clear in both light and dark."""
    colors = LIGHT

    def drawPrimitive(self, element, option, painter, widget=None):
        box = element in (QStyle.PE_IndicatorCheckBox, QStyle.PE_IndicatorItemViewItemCheck)
        if not box and element != QStyle.PE_IndicatorRadioButton:
            return super().drawPrimitive(element, option, painter, widget)
        c, on = self.colors, bool(option.state & QStyle.State_On)
        usable = bool(option.state & QStyle.State_Enabled)
        side = min(option.rect.width(), option.rect.height()) - 1.5
        area = QRectF(0, 0, side, side)
        area.moveCenter(QRectF(option.rect).center())
        strong = QColor(c["accent"] if usable else c["soft"])
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(strong if on else QColor(c["soft"]), 1.3))
        painter.setBrush(strong if on and box else QColor(c["card"]))
        if not box:
            painter.drawEllipse(area)
            if on:
                painter.setPen(Qt.NoPen)
                painter.setBrush(strong)
                painter.drawEllipse(area.center(), side * .27, side * .27)
        else:
            painter.drawRoundedRect(area, 3, 3)
            if on:
                painter.setPen(QPen(QColor(c["on"]), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                painter.setBrush(Qt.NoBrush)
                painter.drawPolyline(QPolygonF([
                    QPointF(area.left() + side * x, area.top() + side * y)
                    for x, y in ((.24, .52), (.43, .71), (.77, .31))]))
        painter.restore()


# --------------------------------------------------------------------------
# The list of projects
# --------------------------------------------------------------------------
class TwoLines(QStyledItemDelegate):
    """First column: a name with a softer line below it."""

    def sizeHint(self, option, index):
        lines = 2 if index.data(SUB) else 1
        return QSize(120, option.fontMetrics.height() * lines + (18 if lines == 2 else 10))

    def paint(self, painter, option, index):
        sub = index.data(SUB)
        if not sub:
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text, opt.text = opt.text, ""
        style = opt.widget.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        opt.text = text
        area = style.subElementRect(QStyle.SE_ItemViewItemText, opt, opt.widget)
        area = QRect(area.left() + 4, option.rect.top(), option.rect.right() - area.left() - 10,
                     option.rect.height())
        h = option.fontMetrics.height()
        top = area.top() + (area.height() - 2 * h) // 2
        painter.save()
        bold = QFontMetrics(opt.font)
        painter.setPen(opt.palette.color(QPalette.Text))
        painter.drawText(QRect(area.left(), top, area.width(), h), Qt.AlignVCenter,
                         bold.elidedText(text, Qt.ElideRight, area.width()))
        painter.setPen(opt.palette.color(QPalette.PlaceholderText))
        painter.drawText(QRect(area.left(), top + h, area.width(), h), Qt.AlignVCenter,
                         bold.elidedText(sub, Qt.ElideRight, area.width()))
        painter.restore()


class ProjectList(QTreeWidget):
    changed = Signal()

    def __init__(self, last_column: str):
        super().__init__()
        self.setHeaderLabels(["Project", "Sessions", "Last used", last_column])
        self.setItemDelegateForColumn(0, TwoLines(self))
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setAccessibleName("Projects")
        h = self.header()
        h.setStretchLastSection(False)
        h.setSectionsMovable(False)
        h.setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2, 3):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.headerItem().setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
        self.itemChanged.connect(lambda item, col: col == 0 and self.changed.emit())

    def fill(self, projects, describe):
        self.blockSignals(True)
        self.clear()
        for p in projects:
            row = QTreeWidgetItem([p.name, str(len(p.sessions)), ago(p.modified), ""])
            row.setData(0, SLUG, p.slug)
            row.setData(0, SUB, describe(p))
            row.setToolTip(0, "\n".join(filter(None, (p.path, p.note))))
            row.setCheckState(0, Qt.Checked)
            row.setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
            for s in p.sessions:
                child = QTreeWidgetItem([s.title, "", ago(s.modified), cb.human(s.size)])
                child.setToolTip(0, s.title)
                child.setTextAlignment(3, Qt.AlignRight | Qt.AlignVCenter)
                child.setFlags(Qt.ItemIsEnabled)
                row.addChild(child)
            self.addTopLevelItem(row)
        self.blockSignals(False)
        self.changed.emit()

    def rows(self):
        return [self.topLevelItem(i) for i in range(self.topLevelItemCount())]

    def picked(self) -> set[str]:
        return {r.data(0, SLUG) for r in self.rows() if r.checkState(0) == Qt.Checked}

    def pick_all(self, on: bool):
        self.blockSignals(True)
        for r in self.rows():
            r.setCheckState(0, Qt.Checked if on else Qt.Unchecked)
        self.blockSignals(False)
        self.changed.emit()


class Card(QFrame):
    def __init__(self, margins=(16, 14, 16, 14)):
        super().__init__()
        self.setObjectName("card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(*margins)
        self.box.setSpacing(8)


class Page(QWidget):
    """A list on the left, choices on the right."""

    def __init__(self, last_column: str, main_text: str):
        super().__init__()
        across = QHBoxLayout(self)
        across.setContentsMargins(0, 0, 0, 0)
        across.setSpacing(14)
        left = Card((8, 12, 8, 8))
        top = QHBoxLayout()
        top.setContentsMargins(8, 0, 8, 0)
        self.summary = label("", "head")
        self.all = QPushButton("Select none")
        self.all.clicked.connect(lambda: self.list.pick_all(not self.list.picked()))
        self.extra = QPushButton()
        top.addWidget(self.summary, 1)
        top.addWidget(self.all)
        top.addWidget(self.extra)
        self.list = ProjectList(last_column)
        self.list.changed.connect(self.refresh)
        self.empty = QWidget()
        self.empty.setObjectName("plain")
        e = QVBoxLayout(self.empty)
        e.setAlignment(Qt.AlignCenter)
        self.empty_text = label("", "soft", True)
        self.empty_text.setAlignment(Qt.AlignCenter)
        self.empty_text.setMinimumWidth(380)
        self.empty_button = QPushButton()
        e.addWidget(self.empty_text)
        e.addSpacing(8)
        e.addWidget(self.empty_button, 0, Qt.AlignCenter)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.list)
        left.box.addLayout(top)
        left.box.addWidget(self.stack, 1)

        right = Card((4, 6, 4, 16))
        right.setFixedWidth(330)
        inside = QWidget()
        inside.setObjectName("plain")
        self.options = QVBoxLayout(inside)
        self.options.setContentsMargins(12, 8, 12, 8)
        self.options.setSpacing(7)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(inside)
        self.hint = label("", "soft", True)
        self.main = QPushButton(main_text)
        self.main.setObjectName("main")
        foot = QVBoxLayout()
        foot.setContentsMargins(12, 0, 12, 0)
        foot.setSpacing(8)
        foot.addWidget(self.hint)
        foot.addWidget(self.main)
        right.box.addWidget(scroll, 1)
        right.box.addLayout(foot)
        across.addWidget(left, 1)
        across.addWidget(right)

    def heading(self, text):
        if self.options.count():
            self.options.addSpacing(12)
        self.options.addWidget(label(text, "head"))

    def note(self, text) -> QLabel:
        w = label(text, "soft", True)
        self.options.addWidget(w)
        return w

    def check(self, text, on=True, note="") -> QCheckBox:
        w = QCheckBox(text)
        w.setChecked(on)
        self.options.addWidget(w)
        if note:
            n = self.note(note)
            n.setContentsMargins(26, 0, 0, 4)
        return w

    def refresh(self):
        has = bool(self.list.topLevelItemCount())
        self.stack.setCurrentIndex(1 if has else 0)
        self.all.setVisible(has)
        self.extra.setVisible(has)
        self.all.setText("Select none" if self.list.picked() else "Select all")


# --------------------------------------------------------------------------
# Back up
# --------------------------------------------------------------------------
class BackUpPage(Page):
    def __init__(self, window):
        super().__init__("Folder size", "Back up")
        self.window_, self.projects, self.scanner, self.measured = window, [], None, False
        self.extra.setText("Look again")
        self.extra.clicked.connect(self.scan)
        self.empty_button.setText("Choose Claude Code's folder")
        self.empty_button.clicked.connect(self.choose_claude)

        self.heading("What to save")
        sessions = self.check("Sessions and Claude's memory")
        sessions.setEnabled(False)
        self.code = self.check("Project files", note="The whole folder, with .git and .env")
        self.lean = self.check("Leave out what can be rebuilt",
                               note="node_modules, Python environments and caches")
        self.settings = self.check("Your Claude Code settings",
                                   note="Skills, agents, CLAUDE.md and MCP servers")
        self.code.toggled.connect(self.lean.setEnabled)
        self.code.toggled.connect(self.refresh)
        self.lean.toggled.connect(self.measure)
        self.heading("Save in")
        self.where = self.note("")
        change = QPushButton("Change folder")
        change.clicked.connect(self.change)
        self.options.addWidget(change, 0, Qt.AlignLeft)
        self.options.addSpacing(12)
        self.note("Your sign-in is never saved. The backup is not encrypted and can hold "
                  "passwords from your files and chats, so keep it private.")
        self.options.addStretch(1)
        self.folder = Path(window.prefs.value("folder") or
                           Path.home() / "Claude Code backups")
        self.main.clicked.connect(self.start)
        self.show_folder()

    def show_folder(self):
        self.where.setText(short(str(self.folder)))

    def change(self):
        start = self.folder if self.folder.is_dir() else Path.home()
        got = QFileDialog.getExistingDirectory(self, "Save backups in", str(start))
        if got:
            self.folder = Path(got)
            self.window_.prefs.setValue("folder", got)
            self.show_folder()

    def choose_claude(self):
        got = QFileDialog.getExistingDirectory(
            self, "Claude Code's folder, usually named .claude", str(Path.home()),
            QFileDialog.ShowDirsOnly)
        if got:
            self.window_.places = cb.Places.at(Path(got))
            self.scan()

    def scan(self):
        self.projects, self.measured = [], False
        self.list.fill([], None)
        self.summary.setText("Looking for projects…")
        self.empty_text.setText("Looking for projects…")
        self.empty_button.hide()
        self.window_.background(self, lambda job: cb.find_projects(self.window_.places),
                                self.found)

    def found(self, projects):
        self.projects = projects
        self.empty_button.show()
        self.empty_text.setText(
            f"No Claude Code projects were found in {short(str(self.window_.places.claude))}.\n"
            "If you moved it with CLAUDE_CONFIG_DIR, choose the folder.")
        self.list.fill(projects, lambda p: p.note or short(p.path or ""))
        self.measure()

    def measure(self):
        self.measured = False
        projects, lean = self.projects, self.lean.isChecked()

        def work(job):
            for p in projects:
                cb.measure(p, lean, lambda: job.stop)

        def done(_):
            self.measured = True
            by = {p.slug: p for p in self.projects}
            self.list.blockSignals(True)
            for r in self.list.rows():
                p = by[r.data(0, SLUG)]
                r.setText(3, cb.human(p.bytes) if p.has_files else "–")
            self.list.blockSignals(False)
            self.refresh()

        self.refresh()
        if projects:
            self.window_.background(self, work, done)

    def refresh(self):
        super().refresh()
        slugs = self.list.picked()
        picked = [p for p in self.projects if p.slug in slugs]
        if self.projects:
            self.summary.setText(f"{count(len(self.projects), 'project')}, "
                                 f"{count(sum(len(p.sessions) for p in self.projects), 'session')}")
        elif self.empty_button.isVisibleTo(self):
            self.summary.setText("No projects")
        size = sum(s.size for p in picked for s in p.sessions)
        if self.code.isChecked():
            size += sum(p.bytes for p in picked)
        ready = self.measured or not self.code.isChecked()
        self.hint.setText("" if not picked else
                          f"{count(len(picked), 'project')}, about {cb.human(size)} before "
                          "compression" if ready else "Measuring the folders…")
        self.main.setText("Back up everything" if picked and len(picked) == len(self.projects)
                          else f"Back up {count(len(picked), 'project')}" if picked else "Back up")
        self.main.setEnabled(bool(picked) and not self.window_.busy)

    def start(self):
        slugs = self.list.picked()
        picked = [p for p in self.projects if p.slug in slugs]
        dest = self.folder / cb.default_name()
        kw = dict(code=self.code.isChecked(), skip_recreatable=self.lean.isChecked(),
                  settings=self.settings.isChecked())
        self.window_.run("Backing up", lambda job: cb.back_up(
            self.window_.places, picked, dest, progress=job.report,
            cancelled=lambda: job.stop, **kw), self.finished)

    def finished(self, r: cb.Result):
        text = (f"{cb.human(r.archive_bytes)}, {count(r.files, 'file')}. "
                "Every file was read back and checked.")
        if r.same_disk:
            text += "\nIt is on this computer's own disk. Copy it to a USB drive before you format."
        self.window_.result(f"{r.path.name} is ready", text, r.warnings, "not saved",
                            [("Show in folder", lambda: QDesktopServices.openUrl(
                                QUrl.fromLocalFile(str(r.path.parent))))])


# --------------------------------------------------------------------------
# Restore
# --------------------------------------------------------------------------
class RestorePage(Page):
    def __init__(self, window):
        super().__init__("Folder size", "Restore")
        self.window_, self.backup, self.targets = window, None, {}
        self.extra.setText("Open another")
        self.extra.clicked.connect(self.choose)
        self.empty_text.setText("Open a backup to see what is in it, or drop its .zip here.\n"
                                "Nothing is restored until you press Restore.")
        self.empty_button.setText("Open backup")
        self.empty_button.clicked.connect(self.choose)

        self.heading("What to restore")
        sessions = self.check("Sessions and Claude's memory")
        sessions.setEnabled(False)
        self.code = self.check("Project files")
        self.settings = self.check("Your Claude Code settings")
        self.keep = self.check("Keep old sessions", note="")
        self.keep_note = self.note("")
        self.keep_note.setContentsMargins(26, 0, 0, 4)
        self.desktop = self.check("List them in the Claude desktop app")
        self.add = QPushButton("Add the sessions already here")
        self.add.setToolTip("Restores nothing. Only adds the sessions on this computer to the "
                            "desktop app's list.")
        self.add.clicked.connect(self.add_here)
        self.options.addWidget(self.add, 0, Qt.AlignLeft)
        self.heading("Where the selected project goes")
        self.where = self.note("")
        self.move_ = QPushButton("Change folder")
        self.move_.clicked.connect(self.change)
        self.options.addWidget(self.move_, 0, Qt.AlignLeft)
        self.heading("If a file is already here")
        self.stay = QRadioButton("Keep the one here")
        self.swap = QRadioButton("Use the one from the backup")
        self.stay.setChecked(True)
        self.options.addWidget(self.stay)
        self.options.addWidget(self.swap)
        self.swap_note = self.note("The one here is moved to its own folder, not deleted.")
        self.swap_note.setContentsMargins(26, 0, 0, 0)
        self.options.addStretch(1)
        self.list.currentItemChanged.connect(lambda *_: self.show_target())
        self.main.clicked.connect(self.start)
        self.show_target()
        self.refresh()

    def choose(self):
        start = self.window_.back.folder
        got, _ = QFileDialog.getOpenFileName(self, "Open backup",
                                             str(start if start.is_dir() else Path.home()),
                                             "Backups (*.zip)")
        if got:
            self.open(got)

    def open(self, file):
        try:
            b = cb.open_backup(Path(file))
        except cb.BackupError as e:
            QMessageBox.warning(self, cb.APP, str(e))
            return
        self.backup = b
        self.targets = cb.suggest_targets(b, self.window_.places)
        self.settings.setEnabled(b.has_settings)
        self.settings.setChecked(b.has_settings)
        any_code = any(p.has_files for p in b.projects)
        self.code.setEnabled(any_code)
        self.code.setChecked(any_code)
        self.list.fill(b.projects, self.describe)
        for r, p in zip(self.list.rows(), b.projects):
            r.setText(3, cb.human(p.bytes) if p.has_files else "–")
        self.summary.setToolTip(str(b.file))
        if self.list.rows():
            self.list.setCurrentItem(self.list.rows()[0])
        self.show_target()

    def describe(self, p):
        return short(self.targets[p.slug]) or "Its folder is unknown, sessions only"

    def current(self):
        r = self.list.currentItem()
        r = r.parent() or r if r else None
        if not r or not self.backup:
            return None, None
        return r, next(p for p in self.backup.projects if p.slug == r.data(0, SLUG))

    def show_target(self):
        _, p = self.current()
        self.where.setText(f"{p.name}: {self.describe(p)}" if p else "Select a project to see it.")
        self.move_.setEnabled(bool(p and p.path))

    def change(self):
        row, p = self.current()
        got = QFileDialog.getExistingDirectory(
            self, f"Folder that will hold {p.name}", str(Path.home()))
        if not got:
            return
        got = Path(got)
        # Picking the folder that will hold it, or one already named after it, both work.
        self.targets[p.slug] = str(got if got.name == p.name else got / p.name)
        row.setData(0, SUB, self.describe(p))
        self.show_target()
        self.refresh()

    def picked(self):
        slugs = self.list.picked()
        return [p for p in self.backup.projects if p.slug in slugs] if self.backup else []

    def refresh(self):
        super().refresh()
        picked, b = self.picked(), self.backup
        self.summary.setText(f"From {b.host}, {datetime.fromtimestamp(b.created):%d %b %Y, %H:%M}"
                             if b else "No backup open")
        old = cb.old_sessions(picked, self.window_.places)
        self.keep_note.setText(
            (f"{count(old, 'session')} here {'is' if old == 1 else 'are'} old enough for "
             "Claude Code to delete. " if old else "Claude Code deletes old sessions by itself. ")
            + "This sets its limit to 10 years.")
        owners = {}          # one project can appear twice, as c:\\work and C:\\work
        clash = any(not cb.same_path(owners.setdefault(
            os.path.normcase(os.path.realpath(self.targets[p.slug])), p.path), p.path)
            for p in picked if self.targets[p.slug])
        self.hint.setText("Two projects would go to the same folder. Change one of them."
                          if clash else "")
        self.main.setText("Restore everything" if picked and len(picked) == len(b.projects)
                          else f"Restore {count(len(picked), 'project')}" if picked else "Restore")
        self.main.setEnabled(bool(picked) and not clash and not self.window_.busy)

    def start(self):
        places, b = self.window_.places, self.backup
        if cb.claude_running(places) and QMessageBox.question(
                self, cb.APP, "Claude Code is open. Close it first, or it may overwrite "
                "the restored settings.\n\nRestore anyway?") != QMessageBox.Yes:
            return
        if self.desktop.isChecked() and not self.app_closed("Restore"):
            return
        targets = {p.slug: self.targets[p.slug] for p in self.picked()}
        kw = dict(code=self.code.isChecked(), settings=self.settings.isChecked(),
                  replace=self.swap.isChecked(), keep_old_sessions=self.keep.isChecked(),
                  desktop=self.desktop.isChecked())
        self.window_.run("Restoring", lambda job: cb.restore(
            places, b, targets, progress=job.report, cancelled=lambda: job.stop, **kw),
            self.finished)

    def app_closed(self, action):
        return not cb.desktop_running(self.window_.places) or QMessageBox.question(
            self, cb.APP, "The Claude desktop app is open. Quit it first: closing its window can "
            "leave it running in the background. It only finds the sessions when it starts."
            f"\n\n{action} anyway?") == QMessageBox.Yes

    def add_here(self):
        places, b = self.window_.places, self.backup
        if self.app_closed("Add them"):
            self.window_.run("Adding sessions", lambda job: cb.list_here(places, b), self.added)

    def added(self, r: cb.Result):
        self.window_.result(
            f"{count(r.listed, 'session')} added to the Claude desktop app",
            r.desktop_note or ("Open the app to see them." if r.listed else
                               "It already lists the sessions on this computer."),
            r.warnings, "not added", [], bad=not r.listed and bool(r.desktop_note))

    def finished(self, r: cb.Result):
        parts = [f"{count(r.files, 'file')} restored"]
        if r.same:
            parts.append(f"{r.same:,} already the same")
        if r.kept:
            parts.append(f"{r.kept:,} kept as they were here")
        if r.replaced:
            parts.append(f"{r.replaced:,} replaced")
        actions = []
        if r.replaced_dir:
            actions.append(("Show replaced files", lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(r.replaced_dir)))))
        text = ", ".join(parts) + "."
        if r.listed:
            text += (f"\n{count(r.listed, 'session')} added to the Claude desktop app. "
                     "Quit it and open it again to see them.")
        if r.desktop_note:
            text += "\n" + r.desktop_note
        first = next(((n, f) for n, f in r.restored if f and os.path.isdir(f)), None)
        if first:
            quote = (lambda s: f'"{s}"') if os.name == "nt" else shlex.quote
            command = f"cd {quote(first[1])}\nclaude --resume"
            text += f"\nTo continue in {first[0]}, open its folder in a terminal and run: claude --resume"
            actions.append(("Copy commands",
                            lambda: QGuiApplication.clipboard().setText(command)))
        self.window_.result(f"{count(len(r.restored), 'project')} restored", text,
                            r.warnings, "not restored", actions)
        self.window_.back.scan()


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("root")
        self.setWindowTitle(cb.APP)
        self.setAcceptDrops(True)
        self.resize(1040, 700)
        self.setMinimumSize(900, 560)
        self.prefs = QSettings("claude-code-backup", "claude-code-backup")
        self.places = cb.Places.find()
        self.busy, self.job, self.small, self.closing = False, None, {}, False

        box = QVBoxLayout(self)
        box.setContentsMargins(18, 14, 18, 18)
        box.setSpacing(14)
        top = QHBoxLayout()
        mark = QLabel()
        mark.setPixmap(make_icon().pixmap(30, 30))
        name = QHBoxLayout()
        name.setSpacing(10)
        name.addWidget(mark)
        name.addWidget(label(cb.APP, "title"))
        name.addStretch(1)
        tabs = QFrame()
        tabs.setObjectName("tabs")
        t = QHBoxLayout(tabs)
        t.setContentsMargins(4, 4, 4, 4)
        t.setSpacing(2)
        self.tabs = QButtonGroup(self)
        for i, text in enumerate(("Back up", "Restore")):
            b = QPushButton(text)
            b.setCheckable(True)
            self.tabs.addButton(b, i)
            t.addWidget(b)
        self.tabs.button(0).setChecked(True)
        self.theme = QPushButton()
        self.theme.clicked.connect(self.next_theme)
        side = QHBoxLayout()
        side.addStretch(1)
        side.addWidget(self.theme)
        top.addLayout(name, 1)
        top.addWidget(tabs)
        top.addLayout(side, 1)
        box.addLayout(top)

        self.pages = QStackedWidget()
        self.back = BackUpPage(self)
        self.restore = RestorePage(self)
        self.pages.addWidget(self.back)
        self.pages.addWidget(self.restore)
        self.tabs.idClicked.connect(self.pages.setCurrentIndex)
        box.addWidget(self.pages, 1)

        self.status = Card()
        row = QHBoxLayout()
        words = QVBoxLayout()
        words.setSpacing(3)
        self.status_title = label("", "head")
        self.status_text = label("", "soft", True)
        words.addWidget(self.status_title)
        words.addWidget(self.status_text)
        row.addLayout(words, 1)
        self.actions = QHBoxLayout()
        row.addLayout(self.actions)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.status.box.addLayout(row)
        self.status.box.addWidget(self.bar)
        self.status.hide()
        box.addWidget(self.status)

        QGuiApplication.styleHints().colorSchemeChanged.connect(lambda *_: self.apply_theme())
        self.apply_theme()
        QTimer.singleShot(0, self.back.scan)

    # -- look --
    def next_theme(self):
        order = ["system", "light", "dark"]
        now = self.prefs.value("theme", "system")
        self.prefs.setValue("theme", order[(order.index(now) + 1) % 3 if now in order else 0])
        self.apply_theme()

    def apply_theme(self):
        want = self.prefs.value("theme", "system")
        dark = want == "dark" or (want != "light" and
                                  QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark)
        c = DARK if dark else LIGHT
        self.theme.setText(f"Theme: {want}")
        self.theme.setToolTip("Change the appearance: system, light or dark")
        pal = QPalette()
        for role, key in ((QPalette.Window, "bg"), (QPalette.Base, "card"), (QPalette.Button, "card"),
                          (QPalette.Text, "ink"), (QPalette.WindowText, "ink"),
                          (QPalette.ButtonText, "ink"), (QPalette.Highlight, "pick"),
                          (QPalette.HighlightedText, "ink"), (QPalette.PlaceholderText, "soft"),
                          (QPalette.ToolTipBase, "card"), (QPalette.ToolTipText, "ink"),
                          (QPalette.AlternateBase, "bg"), (QPalette.Link, "accent")):
            pal.setColor(role, QColor(c[key]))
        if hasattr(QPalette, "Accent"):
            pal.setColor(QPalette.Accent, QColor(c["accent"]))
        for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
            pal.setColor(QPalette.Disabled, role, QColor(c["soft"]))
        Look.colors = c
        app = QApplication.instance()
        app.setPalette(pal)
        app.setStyleSheet(STYLE.format(**c))

    # -- work --
    def background(self, owner, work, done):
        """Quiet work, where only the newest request counts."""
        old = self.small.get(owner)
        if old:
            old.stop = True
        job = Job(work, self)
        self.small[owner] = job
        job.done.connect(lambda r: self.small.get(owner) is job and done(r))
        job.failed.connect(lambda e: self.small.get(owner) is job
                           and self.result("Could not look for projects", e, [], "", [], bad=True))
        job.start()

    def run(self, title, work, done):
        if self.busy:
            return
        self.set_busy(True)
        self.say(title, "", "head", [("Cancel", self.cancel)])
        self.bar.setRange(0, 0)
        self.bar.show()
        self.job = Job(work, self)
        self.job.progress.connect(self.on_progress)
        self.job.done.connect(lambda r: (self.set_busy(False), done(r)))
        self.job.failed.connect(lambda e: (self.set_busy(False), self.result(
            f"{title} stopped", e, [], "", [], bad=True)))
        self.job.cancelled.connect(lambda: (self.set_busy(False), self.result(
            "Cancelled", "No backup was made." if title == "Backing up" else
            "Files restored before you cancelled stay. Restoring again continues from there.",
            [], "", [])))
        self.job.start()

    def set_busy(self, on):
        self.busy = on
        for b in self.tabs.buttons():
            b.setEnabled(not on)
        self.pages.setEnabled(not on)
        self.back.refresh()
        self.restore.refresh()
        if self.closing and not on:
            self.close()

    def cancel(self):
        if self.job:
            self.job.stop = True
            self.status_text.setText("Stopping…")

    def on_progress(self, part, what):
        if self.job and self.job.stop:
            return
        if part < 0:
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(part * 1000))
        width = max(200, self.status_text.width() - 10)
        self.status_text.setText(self.status_text.fontMetrics().elidedText(
            what.split("/", 2)[-1] if "/" in what else what, Qt.ElideMiddle, width))

    def say(self, title, text, kind, actions):
        self.status_title.setObjectName(kind)
        self.status_title.setStyleSheet("")
        self.status_title.style().unpolish(self.status_title)
        self.status_title.style().polish(self.status_title)
        self.status_title.setText(title)
        self.status_text.setText(text)
        while self.actions.count():
            self.actions.takeAt(0).widget().deleteLater()
        for name, act in actions:
            b = QPushButton(name)
            b.clicked.connect(lambda _=False, act=act: act())
            self.actions.addWidget(b)
        self.status.show()

    def result(self, title, text, warnings, missed, actions, bad=False):
        if warnings:
            actions = [(f"{len(warnings):,} {missed}",
                        lambda: self.details(warnings))] + actions
        self.bar.hide()
        self.say(title, text, "bad" if bad else "good",
                 actions + [("Close", self.status.hide)])

    def details(self, lines):
        d = QDialog(self)
        d.setWindowTitle("Details")
        d.resize(680, 380)
        v = QVBoxLayout(d)
        t = QPlainTextEdit("\n".join(lines))
        t.setReadOnly(True)
        t.setLineWrapMode(QPlainTextEdit.NoWrap)
        b = QPushButton("Close")
        b.clicked.connect(d.accept)
        v.addWidget(t)
        v.addWidget(b, 0, Qt.AlignRight)
        d.exec()

    # -- window events --
    def dragEnterEvent(self, e):
        urls = e.mimeData().urls()
        if not self.busy and len(urls) == 1 and urls[0].toLocalFile().lower().endswith(".zip"):
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.tabs.button(1).click()
        self.restore.open(e.mimeData().urls()[0].toLocalFile())

    def closeEvent(self, e):
        if self.busy:
            if not self.closing and QMessageBox.question(
                    self, cb.APP, "Work is still in progress. Stop it and close?"
                    ) == QMessageBox.Yes and self.busy:
                self.closing = True
                self.cancel()
            if self.busy:
                e.ignore()
                return
        for job in self.findChildren(Job):
            job.stop = True
            job.wait()
        e.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(cb.APP)
    app.setDesktopFileName("claude-code-backup")
    if cb.WINDOWS:                    # so the taskbar shows this icon and not Python's
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("claude-code-backup")
    app.setStyle(Look("Fusion"))
    app.setWindowIcon(make_icon())
    w = Window()
    w.show()
    if len(sys.argv) > 1 and sys.argv[1].lower().endswith(".zip"):
        w.tabs.button(1).click()
        w.restore.open(sys.argv[1])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
