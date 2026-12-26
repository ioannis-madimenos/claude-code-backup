#!/usr/bin/env python3
"""Claude Code Backup: finds your Claude Code projects and backs them up to one
.zip file that can be restored on another computer, even under a different user
name or folder.

This file does the work and needs only Python. Run it to open the window, which is
in claude_backup_gui.py and needs PySide6 (pip install -r requirements.txt).
"""
from __future__ import annotations

import errno
import json
import os
import platform
import re
import shutil
import socket
import stat
import struct
import sys
import tempfile
import time
import unicodedata
import zipfile
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

APP = "Claude Code Backup"
FORMAT = "claude-code-backup"
VERSION = 1
CHUNK = 1 << 20

# Personal configuration under ~/.claude. Sign-in details (.credentials.json) are
# never read, and plugins are left out because their records hold absolute paths.
GLOBAL_ITEMS = ("CLAUDE.md", "settings.json", "keybindings.json", "skills", "commands",
                "agents", "rules", "output-styles", "workflows", "themes",
                "agent-memory", "plans")
# Per-project entries of ~/.claude.json worth moving. Folder trust is not among them,
# so Claude Code asks again on the new computer.
PROJECT_KEYS = ("mcpServers", "allowedTools", "enabledMcpjsonServers",
                "disabledMcpjsonServers", "mcpContextUris")
CACHE_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
              ".nox", ".next", ".nuxt", ".turbo", ".parcel-cache", ".gradle"}
STORED = {".zip", ".gz", ".xz", ".bz2", ".zst", ".7z", ".rar", ".jpg", ".jpeg", ".png",
          ".gif", ".webp", ".avif", ".mp4", ".mkv", ".mov", ".webm", ".mp3", ".ogg",
          ".m4a", ".flac", ".woff", ".woff2", ".whl", ".jar", ".apk", ".docx", ".xlsx"}
JUNK = {".DS_Store", "Thumbs.db"}
KEEP_DAYS = 3650
# What to keep of the desktop app's record of a session. Its permission mode and
# connectors stay behind: they can switch off questions, or hold keys.
DESKTOP_KEYS = ("sessionId", "originCwd", "title", "titleSource", "isArchived", "model",
                "effort", "createdAt", "lastActivityAt", "lastFocusedAt")
UUID = r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
UNTITLED = "Untitled session"
WINDOWS = os.name == "nt"


class BackupError(Exception):
    """A problem to show to the person as it is."""


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------
# Paths of any system
# --------------------------------------------------------------------------
def is_windows_path(path: str) -> bool:
    return bool(re.match(r"[A-Za-z]:|\\\\", path))


def pure(path: str) -> PurePosixPath | PureWindowsPath:
    return PureWindowsPath(path) if is_windows_path(path) else PurePosixPath(path)


def path_key(path: str) -> str:
    """The same for every spelling of a Windows path: c:/Work and C:\\work."""
    if is_windows_path(path):
        return path.replace("/", "\\").rstrip("\\").lower()
    return path.rstrip("/") or "/"


def same_path(a: str | None, b: str | None) -> bool:
    return bool(a and b) and path_key(a) == path_key(b)


def inside(path: str, folder: str) -> bool:
    """True if path is folder or somewhere below it."""
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    return os.path.join(path, "").startswith(os.path.join(folder, ""))


def long_path(path: str | Path) -> str:
    """Lets Windows go past its limit of 260 characters."""
    path = os.path.abspath(path)
    if not WINDOWS or path.startswith("\\\\?\\"):
        return path
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


def plain(path: str | Path) -> str:
    """The reverse of long_path, for showing and comparing."""
    path = str(path)
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


def bad_on_windows(name: str) -> bool:
    return bool(re.search(r'[\x00-\x1f<>:"/\\|?*]|[. ]$', name) or re.fullmatch(
        r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", name, re.I))


def usable_name(name: str) -> str:
    """A folder name that also works on Windows."""
    if not WINDOWS or not bad_on_windows(name):
        return name
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).rstrip(". ") or "_"
    return "_" + name if bad_on_windows(name) else name


# --------------------------------------------------------------------------
# Where Claude Code keeps things
# --------------------------------------------------------------------------
@dataclass
class Places:
    home: Path
    claude: Path      # ~/.claude
    config: Path      # ~/.claude.json
    desktop: tuple[Path, ...] = ()    # where the Claude desktop app may keep its data

    @classmethod
    def find(cls) -> "Places":
        custom = os.environ.get("CLAUDE_CONFIG_DIR")
        return cls.at(Path(custom).expanduser()) if custom else cls.at(Path.home() / ".claude")

    @classmethod
    def at(cls, base: Path) -> "Places":
        """For a Claude Code folder that may not be the usual one."""
        home, base = Path.home(), base.absolute()
        usual = same_path(str(base), str(home / ".claude"))
        # The desktop app looks for transcripts in the same folder as Claude Code.
        used = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude").expanduser()
        return cls(home, base, home / ".claude.json" if usual else base / ".claude.json",
                   desktop_folders(home) if same_path(str(base), str(used.absolute())) else ())

    @property
    def projects(self) -> Path:
        return self.claude / "projects"


def desktop_folders(home: Path) -> tuple[Path, ...]:
    if WINDOWS:
        roaming = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        # The last two are for the app from the Microsoft Store, before and after late 2026.
        return (roaming / "Claude", *local.glob("Packages/Claude_*/LocalCache/Roaming/Claude"),
                *local.glob("Claude-Data/claude_*"))
    if sys.platform == "darwin":
        return (home / "Library" / "Application Support" / "Claude",)
    return (Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "Claude",)


def slugify(path: str) -> str:
    """The folder name Claude Code uses for a project path. It works on UTF-16 units,
    and past 200 characters it cuts the name and adds a hash of the path."""
    units = memoryview(path.encode("utf-16-le", "surrogatepass")).cast("H").tolist()
    slug = "".join(chr(u) if u < 128 and chr(u).isalnum() else "-" for u in units)
    if len(slug) <= 200:
        return slug
    h = 0
    for u in units:
        h = ((h << 5) - h + u) & 0xFFFFFFFF
    n, digits = abs(h - (1 << 32) if h >> 31 else h), ""
    while n:
        n, r = divmod(n, 36)
        digits = "0123456789abcdefghijklmnopqrstuvwxyz"[r] + digits
    return f"{slug[:200]}-{digits or '0'}"


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    real = Path(os.path.realpath(path))        # keep a linked settings file linked
    fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=".ccb-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if real.exists():
            shutil.copymode(real, tmp)
        os.replace(tmp, real)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def claude_running(places: Places) -> bool:
    """True if a Claude Code session is open."""
    for f in (places.claude / "sessions").glob("*.json"):
        pid = read_json(f).get("pid") or (int(f.stem) if f.stem.isdigit() else 0)
        if isinstance(pid, int) and pid > 1 and _alive(pid):
            return True
    return False


def desktop_running(places: Places) -> bool:
    """True if the Claude desktop app is open, also without a window."""
    for base in places.desktop:
        if WINDOWS:
            if (base / "lockfile").exists():       # Windows deletes it with the process
                return True
            continue
        try:
            pid = os.readlink(base / "SingletonLock").rpartition("-")[2]
        except OSError:
            continue
        if pid.isdigit() and int(pid) > 1 and _alive(int(pid)):
            return True
    return False


def _alive(pid: int) -> bool:
    if WINDOWS:                       # os.kill would end the process here
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = k.OpenProcess(0x1000, False, pid)        # may only ask about it
        if not handle:
            return ctypes.get_last_error() == 5           # exists, but is not ours
        code = wintypes.DWORD()
        k.GetExitCodeProcess(handle, ctypes.byref(code))
        k.CloseHandle(handle)
        return code.value == 259                          # still running
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------
# Finding projects
# --------------------------------------------------------------------------
@dataclass
class Session:
    id: str
    title: str
    modified: float
    size: int


@dataclass
class Project:
    slug: str
    path: str | None                    # None when no session says where it was
    sessions: list[Session] = field(default_factory=list)
    has_files: bool = False             # the folder is there and safe to copy whole
    note: str = ""
    bytes: int = 0                      # of the project folder, once measured
    files: int = 0
    # Only in a backup:
    code_prefix: str = ""
    settings: dict = field(default_factory=dict)

    @property
    def name(self) -> str:
        if not self.path:
            return self.slug
        return pure(self.path).name or self.path

    @property
    def modified(self) -> float:
        return max((s.modified for s in self.sessions), default=0.0)


def _prompt(content) -> str:
    """What the person typed, without what Claude Code or an editor put around it. For
    a command such as /init, its name."""
    parts = [content] if isinstance(content, str) else [
        c.get("text") for c in content if isinstance(c, dict) and c.get("type") == "text"
    ] if isinstance(content, list) else []
    parts = [t.strip() for t in parts if isinstance(t, str) and t.strip()]
    typed = next((t for t in parts if not t.startswith(("<", "Caveat:"))), "")
    command = re.search(r"<command-name>\s*(/[^<\s]+)", "\n".join(parts))
    return typed or (command[1] if command else "")


def read_session(path: Path, slug: str) -> tuple[Session, str | None]:
    """A session's title and the folder it ran in."""
    named = generated = summary = prompt = command = ""
    cwd = first_cwd = None
    with open(path, "rb") as f:
        for line in f:
            head = line[:200]
            title = b"-title" in head or b'"summary"' in head
            if not (title or (cwd is None and b'"cwd"' in line)
                    or (not prompt and b'"role":"user"' in line)):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            kind = d.get("type")
            if kind == "custom-title":
                named = d.get("customTitle") or named
            elif kind == "ai-title":
                generated = d.get("aiTitle") or generated
            elif kind == "summary":
                summary = d.get("summary") or summary
            where = d.get("cwd")
            if cwd is None and isinstance(where, str) and where:
                first_cwd = first_cwd or where
                if slugify(where) == slug:
                    cwd = where
            if (not prompt and kind == "user" and not d.get("isMeta")
                    and isinstance(d.get("message"), dict)):
                text = _prompt(d["message"].get("content"))
                if re.fullmatch(r"/[^/\s]+", text):       # better the first real sentence
                    command = command or text
                else:
                    prompt = text
    st = path.stat()
    title = " ".join(str(named or generated or summary or prompt or command).split())[:160]
    return (Session(path.stem, title or UNTITLED, st.st_mtime, st.st_size),
            cwd or first_cwd)


def _whole_folder_problem(path: str, places: Places) -> str:
    """Why a project's folder should not be copied whole, or an empty string."""
    real = os.path.realpath(path)
    if is_windows_path(path) != WINDOWS or not os.path.isdir(real):
        return "Folder not found, sessions only"
    if os.path.dirname(real) == real:
        return "A whole drive, sessions only"
    home, base = os.path.realpath(places.home), os.path.realpath(places.claude)
    if os.path.normcase(real) == os.path.normcase(home):
        return "Your home folder, sessions only"
    if inside(home, real) or inside(base, real):
        return "Holds your whole home folder, sessions only"
    if inside(real, base):
        return "Claude Code's own folder, sessions only"
    return ""


def find_projects(places: Places) -> list[Project]:
    """Every project Claude Code knows here, the most recently used first."""
    listed = read_json(places.config).get("projects")
    # On Windows this file spells paths with forward slashes.
    known = {slugify(p): os.path.normpath(p) if WINDOWS else p
             for p in listed} if isinstance(listed, dict) else {}
    found: dict[str, Project] = {}
    if places.projects.is_dir():
        for folder in places.projects.iterdir():
            if not folder.is_dir():
                continue
            slug, sessions, cwds = folder.name, [], []
            for f in folder.glob("*.jsonl"):
                if f.name.startswith("agent-") or ".orphaned-" in f.name:
                    continue
                try:
                    session, cwd = read_session(f, slug)
                except OSError:
                    continue
                sessions.append(session)
                cwds.append(cwd)
            exact = [c for c in cwds if c and slugify(c) == slug]
            path = next(iter(exact), None) or known.get(slug) or next(filter(None, cwds), None)
            if not sessions and not path:
                if not (folder / "memory").is_dir():
                    continue
            sessions.sort(key=lambda s: -s.modified)
            found[slug] = Project(slug, path, sessions)
    for slug, path in known.items():
        if slug not in found and os.path.isdir(path) and not _whole_folder_problem(path, places):
            found[slug] = Project(slug, path)
    for p in found.values():
        p.note = (_whole_folder_problem(p.path, places) if p.path
                  else "Folder unknown, sessions only")
        p.has_files = not p.note
    return sorted(found.values(), key=lambda p: (-p.modified, p.name.lower()))


# --------------------------------------------------------------------------
# The desktop app's list of sessions
# --------------------------------------------------------------------------
# The app does not look through ~/.claude/projects. It lists the small files
# claude-code-sessions/<account>/<organization>/local_<id>.json in its own folder, each
# pointing to a transcript, and reads them when it starts.
def _desktop_lists(base: Path, kind="claude-code-sessions") -> list[Path]:
    try:
        return [f for f in (base / kind).glob("*/*") if f.is_dir()
                and re.fullmatch(UUID, f.name) and re.fullmatch(UUID, f.parent.name)]
    except OSError:
        return []


def _desktop_records(folder: Path) -> list[dict]:
    return [r for r in map(read_json, sorted(folder.glob("local_*.json"))) if r]


def _earlier_ids(record: dict) -> set[str]:
    """Other transcripts of the same conversation, which the app does not list."""
    prior = record.get("priorCliSessionIds")
    ids = [*(prior if isinstance(prior, list) else ()), record.get("unarchivedCliSessionId")]
    return {i for i in ids if isinstance(i, str) and i != record.get("cliSessionId")}


def _deleted_ids(folder: Path) -> set[str]:
    return {f.name[len("deleted_"):] for f in folder.glob("deleted_*")}


def _ms(value) -> int:
    """A time in milliseconds, or 0. One bad time can empty the app's whole list."""
    usable = isinstance(value, (int, float)) and not isinstance(value, bool)
    return int(value) if usable and 0 < value < 1e14 else 0


def desktop_details(places: Places, ids: set[str]) -> dict[str, dict]:
    """What the app knows about these sessions, whichever account they are under."""
    out: dict[str, dict] = {}
    hidden = set()
    for folder in (f for base in places.desktop for f in _desktop_lists(base)):
        hidden |= _deleted_ids(folder)
        for r in _desktop_records(folder):
            hidden |= _earlier_ids(r)
            i = r.get("cliSessionId")
            if isinstance(i, str) and i in ids and (
                    i not in out or _ms(r.get("lastActivityAt")) > _ms(out[i].get("lastActivityAt"))):
                out[i] = {k: r[k] for k in DESKTOP_KEYS if r.get(k) is not None}
    return {**{i: {"hidden": True} for i in hidden & ids}, **out}


def desktop_list(places: Places) -> Path | None:
    """The folder the app reads for the account signed in to it here. None if that
    cannot be told; a guess would never be shown."""
    options = []
    for base in places.desktop:
        config = read_json(base / "config.json")
        # Newer versions of the app say which organization is open, older ones do not.
        account, organization = config.get("lastKnownAccountUuid"), config.get("lastActiveOrgUuid")
        for f in _desktop_lists(base):
            try:
                used = max(x.stat().st_mtime for x in (f, *f.glob("local_*.json")))
            except OSError:
                continue
            if not account or f.parent.name == account:
                options.append((bool(account), False, used, f))
        if all(isinstance(n, str) and re.fullmatch(UUID, n) for n in (account, organization)):
            options.append((True, True, (base / "config.json").stat().st_mtime,
                            base / "claude-code-sessions" / account / organization))
    return max(options)[-1] if options else None


def _deleted_in_app(transcript: Path) -> bool:
    """The app leaves this beside the transcript of a session that was deleted in it."""
    return read_json(transcript.with_suffix(".desktop-released.json")).get("reason") == "delete"


def _start_of(transcript: Path) -> tuple[int, bool, bool]:
    """When a session began, whether a program ran it (claude -p) and not a person, and
    whether Claude ever answered."""
    began, entry, answered = 0, None, False
    with open(transcript, "rb") as f:
        for line in f:
            if not any(k in line for k in (b'"timestamp"', b'"entrypoint"', b'"assistant"')):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            entry = entry or d.get("entrypoint")
            answered = answered or d.get("type") == "assistant"
            if not began and isinstance(d.get("timestamp"), str):
                try:
                    began = _ms(datetime.fromisoformat(
                        d["timestamp"].replace("Z", "+00:00")).timestamp() * 1000)
                except (ValueError, OverflowError, OSError):
                    pass
            if began and entry and answered:
                break
    return began, isinstance(entry, str) and entry.startswith("sdk-"), answered


def list_here(places: Places, backup: Backup | None = None) -> Result:
    """Adds every session on this computer to the desktop app's list and restores
    nothing. A backup can still tell their titles and which were archived."""
    res, here, moves = Result(), find_projects(places), []
    if backup:
        now = {s.id: p.path for p in here for s in p.sessions if p.path}
        for p in backup.projects:
            new = next((now[s.id] for s in p.sessions if s.id in now), None)
            if p.path and new:
                moves.append((p.path, new))
    _list_in_desktop(places, [(p.path or "", p.slug, p.sessions) for p in here],
                     backup.desktop if backup else {}, moves, res)
    return res


def _list_in_desktop(places, projects, details, moves, res):
    """Adds sessions to the app's list. projects holds (folder, slug, sessions) as they
    are here now, details what the app knew, and moves (old folder, new folder)."""
    if not places.desktop:
        if any(base.is_dir() for base in desktop_folders(places.home)):
            res.desktop_note = (f"The Claude desktop app does not use {places.claude}, "
                                "so its list was not changed.")
        return
    folder = desktop_list(places)
    if not folder:
        if any(base.is_dir() for base in places.desktop) or any(
                not d.get("hidden") for d in details.values()):
            res.desktop_note = ("The Claude desktop app does not list the sessions yet. Install it if "
                                "you have not, sign in, start a session in Code and quit it. Then "
                                "press Add the sessions already here.")
        return
    known, records = set(), {}
    try:
        known = _deleted_ids(folder)
        for file in sorted(folder.glob("local_*.json")):
            r = read_json(file)
            known |= _earlier_ids(r)
            if isinstance(r.get("cliSessionId"), str):
                records[r["cliSessionId"]] = file, r
    except OSError as e:
        res.warnings.append(f"{folder}: {e.strerror}")
        return
    for cwd, slug, sessions in projects:
        # The app finds the transcript through the folder, so the two must agree.
        if not cwd or os.path.normcase(slugify(cwd)) != os.path.normcase(slug):
            continue
        for s in sessions:
            was = details.get(s.id, {})
            if s.id in known or was.get("hidden") or not re.fullmatch(r"[A-Za-z0-9_-]+", s.id):
                continue
            known.add(s.id)
            try:
                transcript = places.projects / slug / f"{s.id}.jsonl"
                if not transcript.is_file():
                    continue
                if s.id in records:
                    file, entry = records[s.id]
                    entry = _follow(entry, cwd)
                else:
                    file, entry = _new_record(folder, s, was, cwd, transcript, moves)
                if not entry:
                    continue
                write_atomic(file, json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
                             .encode("utf-8", "replace"))
                if WINDOWS and "\\Packages\\PythonSoftwareFoundation" in os.path.realpath(file):
                    file.unlink()             # Windows put it where only this Python sees it
                    res.desktop_note = ("Python from the Microsoft Store cannot add sessions to the "
                                        "Claude desktop app. Use Python from python.org.")
                    return
                res.listed += 1
            except OSError as e:
                res.warnings.append(f"{s.title}: not added to the desktop app, {e.strerror}")


def _follow(record: dict, cwd: str) -> dict | None:
    """The app's own record with its folder corrected, None if it needs no correction."""
    was = record.get("cwd")
    if not isinstance(was, str) or os.path.isdir(was) or not os.path.isdir(cwd) or any(
            record.get(k) for k in ("sshConfig", "wslConfig", "worktreePath")):
        return None
    record = {**record, "cwd": cwd, "originCwd": cwd}
    record.pop("transcriptUnavailable", None)
    return record


def _new_record(folder, s, was, cwd, transcript, moves) -> tuple[Path | None, dict | None]:
    began, by_program, answered = _start_of(transcript)
    empty = not answered and (s.title == UNTITLED or s.title.startswith("/"))
    if not was and (by_program or empty or _deleted_in_app(transcript)):
        return None, None
    # Its old name, because the app's record of git worktrees refers to it.
    name = was.get("sessionId")
    if not isinstance(name, str) or not re.fullmatch(r"local_[A-Za-z0-9-]+", name) \
            or (folder / f"{name}.json").exists():
        name = f"local_{s.id}"
    file = folder / f"{name}.json"
    if file.exists():
        return None, None
    active = _ms(was.get("lastActivityAt")) or _ms(transcript.stat().st_mtime * 1000) \
        or _ms(time.time() * 1000)
    words = {k: was[k] for k in ("title", "titleSource", "model", "effort")
             if isinstance(was.get(k), str) and was[k]}
    return file, {
        "sessionId": name, "cliSessionId": s.id, "cwd": cwd,
        "originCwd": _moved(was.get("originCwd"), moves) or cwd,
        "createdAt": min(_ms(was.get("createdAt")) or began or active, active),
        "lastActivityAt": active, "lastFocusedAt": _ms(was.get("lastFocusedAt")) or active,
        "title": s.title, "titleSource": "auto", **words,
        "isArchived": was.get("isArchived") is True, "permissionMode": "default",
        "remoteMcpServersConfig": [], "alwaysAllowedReasons": [], "sessionPermissionUpdates": []}


def _moved(path, moves) -> str:
    """Where a folder of the old computer is now, or an empty string."""
    if not isinstance(path, str):
        return ""
    for old, new in sorted(moves, key=lambda m: -len(m[0])):
        if is_windows_path(old) == is_windows_path(path):
            try:
                return str(Path(new).joinpath(*pure(path).relative_to(pure(old)).parts))
            except ValueError:
                continue
    return ""


# --------------------------------------------------------------------------
# Walking folders
# --------------------------------------------------------------------------
@dataclass
class Item:
    source: Path | None
    name: str                 # inside the archive
    size: int = 0
    mtime: float = 0.0
    mode: int = 0o644
    link: str | None = None
    folder: bool = False
    data: bytes | None = None


def is_recreatable(entry: os.DirEntry | Path, parent: str) -> bool:
    """Folders that a tool builds again, such as node_modules."""
    name, path = entry.name, str(getattr(entry, "path", entry))
    if name in CACHE_DIRS:
        return True
    if name == "node_modules":
        return os.path.exists(os.path.join(parent, "package.json"))
    if name == "target":
        return os.path.exists(os.path.join(parent, "Cargo.toml"))
    return os.path.exists(os.path.join(path, "pyvenv.cfg"))


def walk(root: Path, prefix: str, *, skip_recreatable=False, follow=False,
         warnings: list[str] | None = None, ignore=(), seen_dirs: set | None = None,
         cancelled=lambda: False):
    """Yields an Item for everything under root. Links stay links unless follow."""
    warnings = warnings if warnings is not None else []
    stack = [(long_path(root), prefix, (os.path.realpath(root),))]
    while stack:
        if cancelled():
            raise Cancelled
        folder, within, trail = stack.pop()
        if seen_dirs is not None:
            seen_dirs.add(os.path.normcase(plain(os.path.realpath(folder))))
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
            st = os.stat(folder)
        except OSError as e:
            warnings.append(f"{plain(folder)}: {e.strerror}")
            continue
        yield Item(None, within + "/", 0, st.st_mtime, stat.S_IMODE(st.st_mode), folder=True)
        for e in entries:
            # macOS may spell accents as separate characters, which other systems keep.
            own = unicodedata.normalize("NFC", e.name) if sys.platform == "darwin" else e.name
            name, shown = f"{within}/{own}", plain(e.path)
            if skip_recreatable and e.name in JUNK:
                continue
            try:
                name.encode("utf-8")
                if e.is_symlink() and not follow:
                    yield Item(None, name, 0, e.stat(follow_symlinks=False).st_mtime,
                               0o777, link=plain(os.readlink(e.path)))
                elif e.is_dir():
                    real = os.path.realpath(e.path)
                    if (skip_recreatable and is_recreatable(e, folder)) or real in trail \
                            or e.name == ".trash" and follow:
                        continue
                    stack.append((e.path, name, trail + (real,)))
                elif e.is_file():
                    if os.path.normcase(shown) in ignore:
                        continue
                    s = e.stat()
                    yield Item(Path(e.path), name, s.st_size, s.st_mtime, stat.S_IMODE(s.st_mode))
                elif not e.is_symlink():
                    warnings.append(f"{shown}: not a regular file, skipped")
                else:
                    warnings.append(f"{shown}: broken link, skipped")
            except UnicodeError:
                warnings.append(f"{shown!a}: unreadable name, skipped")
            except OSError as err:
                warnings.append(f"{shown}: {err.strerror}")


def measure(project: Project, skip_recreatable: bool, cancelled=lambda: False) -> None:
    size = files = 0
    if project.has_files:
        for i in walk(Path(project.path), "", skip_recreatable=skip_recreatable,
                      cancelled=cancelled):
            size, files = size + i.size, files + (not i.folder)
    project.bytes, project.files = size, files


# --------------------------------------------------------------------------
# Backing up
# --------------------------------------------------------------------------
@dataclass
class Result:
    path: Path | None = None
    files: int = 0
    bytes: int = 0
    archive_bytes: int = 0
    kept: int = 0
    replaced: int = 0
    same: int = 0
    replaced_dir: Path | None = None
    warnings: list[str] = field(default_factory=list)
    restored: list[tuple[str, str]] = field(default_factory=list)   # name, folder
    same_disk: bool = False
    listed: int = 0                     # sessions added to the desktop app's list
    desktop_note: str = ""              # what to do so that the app can list them


def _zipinfo(item: Item) -> zipfile.ZipInfo:
    local = time.localtime(max(item.mtime, 315619200))
    z = zipfile.ZipInfo(item.name, (min(local.tm_year, 2107),) + tuple(local[1:6]))
    # Zip times are local and rounded to 2 seconds; this standard field holds UTC.
    stamp = max(-2**31, min(int(item.mtime), 2**31 - 1))
    z.extra = struct.pack("<HHBl", 0x5455, 5, 1, stamp)
    z.create_system = 3
    kind = (stat.S_IFLNK if item.link is not None else
            stat.S_IFDIR if item.folder else stat.S_IFREG)
    z.external_attr = (kind | item.mode) << 16 | (0x10 if item.folder else 0)
    z.compress_type = (zipfile.ZIP_STORED if item.folder or
                       os.path.splitext(item.name)[1].lower() in STORED
                       else zipfile.ZIP_DEFLATED)
    return z


def _mtime(z: zipfile.ZipInfo) -> float:
    extra = z.extra
    while len(extra) >= 4:
        kind, n = struct.unpack_from("<HH", extra)
        if kind == 0x5455 and n >= 5 and extra[4] & 1:
            return float(struct.unpack_from("<l", extra, 5)[0])
        extra = extra[4 + n:]
    return time.mktime(tuple(z.date_time) + (0, 0, -1))


def history_lines(places: Places, wanted) -> list[bytes]:
    """Lines of the typed-prompt history whose record satisfies wanted."""
    out = []
    try:
        with open(places.claude / "history.jsonl", "rb") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and wanted(d):
                    out.append(line.rstrip(b"\r\n") + b"\n")
    except OSError:
        pass
    return out


def default_name() -> str:
    return f"claude-code-{datetime.now():%Y-%m-%d-%H%M%S}.zip"


def back_up(places: Places, projects: list[Project], dest: Path, *, code=True,
            skip_recreatable=True, settings=True, progress=lambda done, total, what: None,
            cancelled=lambda: False) -> Result:
    """Writes one .zip. It gets its final name only after every file was read back
    and checked, so an unfinished backup never looks like a finished one."""
    dest = Path(dest).absolute()
    part = dest.with_name(dest.name + ".part")
    res = Result(path=dest)
    config = read_json(places.config)
    entries = config.get("projects") if isinstance(config.get("projects"), dict) else {}
    entries = {path_key(k): v for k, v in entries.items()}
    ignore = {os.path.normcase(dest), os.path.normcase(part)}
    items: list[Item] = []
    records, seen = [], {}

    def add(root: Path, prefix: str, **kw):
        before = len(items)
        items.extend(walk(root, prefix, warnings=res.warnings, ignore=ignore,
                          cancelled=cancelled, **kw))
        return items[before:]

    progress(0, 0, "Looking through the files")
    # Shorter paths first, so a project inside another one is not stored twice.
    for p in sorted(projects, key=lambda p: len(p.path or "")):
        folder = places.projects / p.slug
        if folder.is_dir():
            add(folder, f"claude/projects/{p.slug}")
        for s in p.sessions:
            for kind in ("file-history", "tasks"):
                extra = places.claude / kind / s.id
                if extra.is_dir():
                    add(extra, f"claude/{kind}/{s.id}")
        ids = {s.id for s in p.sessions}
        lines = history_lines(places, lambda d: d.get("sessionId") in ids
                              or same_path(d.get("project"), p.path))
        if lines:
            data = b"".join(lines)
            items.append(Item(None, f"history/{p.slug}.jsonl", len(data), time.time(),
                              0o600, data=data))
        prefix, size, files = "", 0, 0
        if code and p.has_files:
            real = os.path.realpath(p.path)
            for root, (root_prefix, dirs) in seen.items():
                if os.path.normcase(real) in dirs:
                    prefix = root_prefix + "/" + Path(os.path.relpath(real, root)).as_posix()
                    prefix = prefix.removesuffix("/.")
                    mine = [i for i in items if i.name.startswith(prefix + "/")]
                    break
            else:
                prefix, dirs = f"code/{p.slug}", set()
                mine = add(Path(real), prefix, skip_recreatable=skip_recreatable,
                           seen_dirs=dirs)
                seen[real] = (prefix, dirs)
            size, files = sum(i.size for i in mine), sum(not i.folder for i in mine)
        entry = entries.get(path_key(p.path)) if p.path else None
        entry = entry if isinstance(entry, dict) else {}
        records.append(dict(
            slug=p.slug, path=p.path, code=prefix, bytes=size, files=files,
            settings={k: entry[k] for k in PROJECT_KEYS if entry.get(k)},
            sessions=[vars(s) for s in p.sessions]))
    servers = {}
    if settings:
        for name in GLOBAL_ITEMS:
            src = places.claude / name
            if src.is_dir():
                add(src, f"global/{name}", follow=True)
            elif src.is_file():
                s = src.stat()
                items.append(Item(src, f"global/{name}", s.st_size, s.st_mtime,
                                  stat.S_IMODE(s.st_mode)))
        servers = config.get("mcpServers") or {}

    manifest = dict(format=FORMAT, version=VERSION, created=time.time(),
                    host=socket.gethostname(), system=platform.system(),
                    home=str(places.home), projects=records, settings=settings,
                    mcpServers=servers,
                    desktop=desktop_details(places, {s.id for p in projects for s in p.sessions}))
    data = json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8", "replace")
    items.append(Item(None, "manifest.json", len(data), time.time(), 0o600, data=data))

    total = sum(i.size for i in items) * 2 or 1       # written, then read back
    done = 0
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(part, os.O_CREAT | os.O_TRUNC | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "w+b") as raw, \
                zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for i in items:
                if cancelled():
                    raise Cancelled
                info = _zipinfo(i)
                if i.folder:
                    z.writestr(info, b"")
                    continue
                if i.source is None:
                    z.writestr(info, i.data if i.link is None else
                               i.link.encode("utf-8", "surrogateescape"))
                    done += i.size
                    res.files += 1
                    continue
                try:
                    src = open(i.source, "rb")
                except OSError as e:
                    res.warnings.append(f"{plain(i.source)}: {e.strerror}")
                    done += i.size
                    continue
                with src, z.open(info, "w", force_zip64=i.size > 1 << 30) as out:
                    while True:
                        try:
                            block = src.read(CHUNK)
                        except OSError as e:
                            res.warnings.append(f"{plain(i.source)}: only partly saved, {e.strerror}")
                            break
                        if not block:
                            break
                        if cancelled():
                            raise Cancelled
                        out.write(block)
                        done += len(block)
                        res.bytes += len(block)
                        progress(min(done, total), total, i.name)
                res.files += 1
        done = total // 2
        with zipfile.ZipFile(part) as z:
            for info in z.infolist():
                with z.open(info) as f:              # raises if the checksum is wrong
                    while block := f.read(CHUNK):
                        if cancelled():
                            raise Cancelled
                        done += len(block)
                        progress(min(done, total), total, "Checking the backup")
        os.replace(part, dest)
    except BaseException as e:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(e, zipfile.BadZipFile):
            raise BackupError("The backup did not read back correctly, so it was not kept. "
                              "The drive may be failing. Try another one.") from e
        if isinstance(e, OSError):
            raise BackupError(_disk_problem(e, dest.parent)) from e
        raise
    res.archive_bytes = dest.stat().st_size
    res.same_disk = _drive(dest) == _drive(places.home)
    return res


def _drive(path: Path):
    return os.path.splitdrive(os.path.realpath(path))[0].lower() if WINDOWS else os.stat(path).st_dev


def _disk_problem(e: OSError, folder: Path) -> str:
    if e.errno == errno.ENOSPC:
        return f"There is not enough free space in {folder}."
    if e.errno == errno.EFBIG or getattr(e, "winerror", 0) == 223:
        return ("This drive cannot hold files over 4 GB (it is FAT32). "
                "Format it as exFAT, or save somewhere else.")
    if e.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return f"You cannot save in {folder}. Choose another folder."
    return f"Could not write to {folder}: {e.strerror or e}"


# --------------------------------------------------------------------------
# Restoring
# --------------------------------------------------------------------------
@dataclass
class Backup:
    file: Path
    created: float
    host: str
    system: str
    home: str
    projects: list[Project]
    has_settings: bool
    servers: dict
    desktop: dict = field(default_factory=dict)     # session id to what the app knew of it


def open_backup(file: Path) -> Backup:
    try:
        with zipfile.ZipFile(file) as z:
            m = json.loads(z.read("manifest.json"))
        if m.get("format") != FORMAT:
            raise KeyError
        if m["version"] > VERSION:
            raise BackupError("This backup was made by a newer version of this program.")
        projects = []
        for r in m["projects"]:
            slug = r["slug"]
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", slug) or slug.startswith(".."):
                raise KeyError
            projects.append(Project(
                slug, r["path"], [Session(**s) for s in r["sessions"]],
                has_files=bool(r["code"]), bytes=r["bytes"], files=r["files"],
                code_prefix=r["code"], settings=r["settings"]))
        projects.sort(key=lambda p: (-p.modified, p.name.lower()))
        return Backup(Path(file), m["created"], m["host"], m["system"], m["home"],
                      projects, bool(m["settings"]), m.get("mcpServers") or {},
                      {k: v for k, v in (m.get("desktop") or {}).items() if isinstance(v, dict)})
    except OSError as e:
        raise BackupError(f"Could not open {file}: {e.strerror or e}") from e
    except (KeyError, TypeError, ValueError, AttributeError, zipfile.BadZipFile) as e:
        raise BackupError(f"{Path(file).name} is not a backup made by this program, "
                          "or it is damaged.") from e


def suggest_target(backup: Backup, project: Project, places: Places) -> str:
    """Where a project goes here: the same place under this computer's home folder."""
    if not project.path:
        return ""
    path = pure(project.path)
    try:
        parts = path.relative_to(pure(backup.home)).parts
    except ValueError:
        same_system = is_windows_path(project.path) == WINDOWS
        if same_system and _can_create(project.path):
            return project.path
        parts = (path.name or "project",)
    return str(places.home.joinpath(*map(usable_name, parts)))


def suggest_targets(backup: Backup, places: Places) -> dict[str, str]:
    """A folder for every project. Two different projects never share one."""
    targets, owners = {}, {}
    for p in sorted(backup.projects, key=lambda p: len(p.path or "")):
        target = first = suggest_target(backup, p, places)
        n = 2
        while target and not same_path(owners.setdefault(os.path.normcase(target), p.path), p.path):
            target, n = f"{first} {n}", n + 1
        targets[p.slug] = target
    return targets


def _can_create(path: str) -> bool:
    spot = Path(path)
    while not spot.exists():
        if spot == spot.parent:
            return False                      # a drive this computer does not have
        spot = spot.parent
    return spot.is_dir() and os.access(spot, os.W_OK)


def _safe_join(root: Path, relative: str) -> Path:
    parts = relative.split("/")
    if any(p in ("", ".", "..") or "\0" in p for p in parts):
        raise BackupError("not a safe file name, skipped")
    if WINDOWS and any(map(bad_on_windows, parts)):
        raise BackupError("Windows does not allow this name, skipped")
    return root.joinpath(*parts)


def _json_inner(text: str) -> bytes:
    return json.dumps(text, ensure_ascii=False)[1:-1].encode("utf-8", "surrogatepass")


def _path_rewriter(old: str | None, new: str):
    """Changes the recorded working folder in a transcript line, and nothing else."""
    if not old or same_path(old, new):
        return None
    windows = is_windows_path(old)
    old_sep = "\\" if windows else "/"
    pattern = re.compile(rb'("cwd"\s*:\s*")' + re.escape(_json_inner(old.rstrip(old_sep)))
                         + rb'((?:' + re.escape(_json_inner(old_sep)) + rb'[^"]*)?")',
                         re.I if windows else 0)
    a, b = _json_inner(old_sep), _json_inner("\\" if is_windows_path(new) else "/")
    inner = _json_inner(new)
    return lambda line: pattern.sub(
        lambda m: m[1] + inner + (m[2] if a == b else m[2].replace(a, b)), line)


def _link_target(where: str, backup: Backup, old: str | None, new: str) -> str:
    """A link's text for this system. One that points inside the project follows it."""
    if old and new and (is_windows_path(where) or where.startswith("/")):
        try:
            return str(Path(new).joinpath(*pure(where).relative_to(pure(old)).parts))
        except ValueError:
            return where
    if backup.system == "Windows" and not WINDOWS and not is_windows_path(where):
        return where.replace("\\", "/")
    return where.replace("/", "\\") if WINDOWS else where


def _make_link(where: str, target: Path) -> None:
    """Windows needs a special right to create links, so there a linked file is copied."""
    end = os.path.join(target.parent, where)
    try:
        os.symlink(where, target, target_is_directory=os.path.isdir(end))
    except OSError:
        if not (WINDOWS and os.path.isfile(end)):
            raise
        shutil.copy2(end, target)


def old_sessions(projects: list[Project], places: Places) -> int:
    """How many of these sessions Claude Code would soon delete here for their age."""
    days = read_json(places.claude / "settings.json").get("cleanupPeriodDays", 30)
    days = days if isinstance(days, (int, float)) and days > 0 else 30
    limit = time.time() - days * 86400
    return sum(s.modified < limit for p in projects for s in p.sessions)


def restore(places: Places, backup: Backup, targets: dict[str, str], *, code=True,
            settings=True, replace=False, keep_old_sessions=True, desktop=True,
            progress=lambda done, total, what: None, cancelled=lambda: False) -> Result:
    """Restores the projects in targets (slug to folder on this computer). Files that
    are already here stay, or with replace are first moved to a folder of their own."""
    res = Result()
    stamp = f"{datetime.now():%Y-%m-%d-%H%M%S}"
    aside = places.home / "Claude Code replaced files" / stamp
    chosen = [p for p in backup.projects if p.slug in targets]
    new_slugs = {}
    for p in chosen:
        target = targets[p.slug]
        if p.path and not os.path.isabs(target):
            raise BackupError(f"Choose a full folder path for {p.name}.")
        # Claude Code names the folder after the real path, with links resolved.
        real = os.path.realpath(target) if target else ""
        new_slugs[p.slug] = p.slug if not target or same_path(p.path, real) else slugify(real)

    with zipfile.ZipFile(backup.file) as z:
        plan = []           # (zip entry, root folder, relative name, line rewriter, project)
        infos = sorted(z.infolist(), key=lambda i: i.filename)
        names = [i.filename for i in infos]

        def take(prefix, root, rewrite=None, owner=None):
            root = Path(long_path(root))
            at = bisect_left(names, prefix)
            while at < len(names) and names[at].startswith(prefix):
                if names[at] == prefix:
                    roots.append(root)
                else:
                    plan.append((infos[at], root, names[at][len(prefix):], rewrite, owner))
                at += 1

        roots: list[Path] = []
        for p in chosen:
            target = os.path.realpath(targets[p.slug]) if targets[p.slug] else ""
            rewrite = _path_rewriter(p.path, target) if target else None
            take(f"claude/projects/{p.slug}/", places.projects / new_slugs[p.slug], rewrite)
            for s in p.sessions:
                for kind in ("file-history", "tasks"):
                    if re.fullmatch(r"[A-Za-z0-9_-]+", s.id):
                        take(f"claude/{kind}/{s.id}/", places.claude / kind / s.id)
            if code and p.code_prefix and target:
                take(p.code_prefix + "/", Path(target), None, p)
        if settings and backup.has_settings:
            take("global/", places.claude)

        total = sum(i.file_size for i, *_ in plan) or 1
        spot = places.home
        for t in filter(None, targets.values()):
            spot = Path(t)
            while not spot.exists() and spot != spot.parent:
                spot = spot.parent
            break
        if shutil.disk_usage(spot).free < total:
            raise BackupError(f"Restoring needs {human(total)} and there is not that much "
                              f"free space in {spot}.")

        done, links, folders = 0, [], []
        for r in roots:
            try:
                r.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise BackupError(f"Could not create {plain(r)}: {e.strerror}") from e
        written = {}        # to notice names that differ only in capitals
        for info, root, relative, rewrite, owner in plan:
            if cancelled():
                raise Cancelled
            progress(done, total, info.filename)
            try:
                target = _safe_join(root, relative.rstrip("/"))
                mode = info.external_attr >> 16
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    folders.append((target, _mtime(info)))
                    continue
                if stat.S_ISLNK(mode):
                    where = z.read(info).decode("utf-8", "surrogateescape")
                    links.append((target, _link_target(
                        where, backup, owner and owner.path,
                        os.path.realpath(targets[owner.slug]) if owner else "")))
                    continue
                if not relative.endswith(".jsonl"):
                    rewrite = None
                mtime = _mtime(info)
                twin = written.setdefault(str(target).casefold(), target)
                if os.path.lexists(target):
                    if str(twin) != str(target) and os.path.lexists(twin) and os.path.samefile(twin, target):
                        raise BackupError(f"this computer does not tell it apart from "
                                          f"{twin.name}, skipped")
                    st = os.lstat(target)
                    if stat.S_ISREG(st.st_mode) and abs(st.st_mtime - mtime) < 2 and \
                            (rewrite or st.st_size == info.file_size):
                        res.same += 1
                        done += info.file_size
                        continue
                    if not replace:
                        res.kept += 1
                        done += info.file_size
                        continue
                target.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".ccb-")
                try:
                    script = False
                    with os.fdopen(fd, "wb") as out, z.open(info) as src:
                        for block in (map(rewrite, src) if rewrite
                                      else iter(lambda: src.read(CHUNK), b"")):
                            if cancelled():
                                raise Cancelled
                            script = script or (out.tell() == 0 and block[:2] == b"#!")
                            out.write(block)
                            done += len(block)
                            res.bytes += len(block)
                            progress(min(done, total), total, info.filename)
                    if not WINDOWS:
                        # Windows has no such permissions, so its backups get the usual ones.
                        own = stat.S_IMODE(mode) & 0o777 if backup.system != "Windows" else \
                            0o755 if script else 0o644 if owner else 0o600
                        os.chmod(tmp, own)
                    try:
                        os.utime(tmp, (mtime, mtime))
                    except (OSError, OverflowError):
                        pass
                    if os.path.lexists(target):
                        away = Path(long_path(aside)).joinpath(*Path(plain(target)).parts[1:])
                        away.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(target, away)
                        res.replaced += 1
                        res.replaced_dir = aside
                    os.replace(tmp, target)
                except BaseException:
                    Path(tmp).unlink(missing_ok=True)
                    raise
                res.files += 1
            except zipfile.BadZipFile:
                res.warnings.append(f"{info.filename}: damaged in the backup, skipped")
            except (OSError, BackupError) as e:
                if isinstance(e, OSError) and e.errno == errno.ENOSPC:
                    raise BackupError("The disk filled up. What was restored so far is "
                                      "complete; free some space and restore again.") from e
                res.warnings.append(f"{info.filename}: {getattr(e, 'strerror', None) or e}")
        # Links go last, so nothing is ever written through one.
        for target, where in links:
            try:
                if not os.path.lexists(target):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _make_link(where, target)
                    res.files += 1
            except OSError as e:
                res.warnings.append(f"{plain(target)}: link not created, {e.strerror}")

        for target, mtime in reversed(folders):
            try:
                os.utime(target, (mtime, mtime))
            except OSError:
                pass
        for p in chosen:
            _merge_history(places, z, p, targets[p.slug], res)
    _merge_config(places, backup, chosen, targets, settings, res)
    if keep_old_sessions:
        _keep_sessions(places, res)
    if desktop:
        real = {p.slug: os.path.realpath(targets[p.slug]) if targets[p.slug] else ""
                for p in chosen}
        ids = {s.id for p in chosen for s in p.sessions}
        _list_in_desktop(places, [(real[p.slug], new_slugs[p.slug], p.sessions) for p in chosen],
                         {k: v for k, v in backup.desktop.items() if k in ids},
                         [(p.path, real[p.slug]) for p in chosen if p.path and real[p.slug]], res)
    res.restored = [(p.name, os.path.realpath(targets[p.slug]) if targets[p.slug] else "")
                    for p in chosen]
    return res


def _merge_history(places, z, p, target, res):
    try:
        lines = z.read(f"history/{p.slug}.jsonl").splitlines()
    except KeyError:
        return
    except zipfile.BadZipFile:
        res.warnings.append(f"Typed-prompt history of {p.name}: damaged in the backup, skipped")
        return
    file = places.claude / "history.jsonl"
    try:
        have = file.read_bytes().splitlines() if file.exists() else []
        key = lambda d: (d.get("timestamp"), d.get("display"))

        def load(line):
            try:
                d = json.loads(line)
                return d if isinstance(d, dict) else {}
            except ValueError:
                return {}

        rows = [(load(line), line) for line in have]
        known = {key(d) for d, _ in rows}
        fresh = []
        for line in lines:
            d = load(line)
            if not d or key(d) in known:
                continue
            if target and same_path(d.get("project"), p.path):
                d["project"] = os.path.realpath(target)
                line = json.dumps(d, ensure_ascii=False,
                                  separators=(",", ":")).encode("utf-8", "surrogatepass")
            fresh.append((d, line))
        if fresh:
            when = lambda r: r[0].get("timestamp") if isinstance(
                r[0].get("timestamp"), (int, float)) else 0
            write_atomic(file, b"\n".join(line for _, line in sorted(rows + fresh, key=when)) + b"\n")
    except OSError as e:
        res.warnings.append(f"{file}: {e.strerror}")


def _load_for_edit(file: Path, res: Result) -> dict | None:
    """The file's contents, {} if it does not exist, None if it must be left alone."""
    if not file.exists():
        return {}
    try:
        data = json.loads(file.read_text("utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    res.warnings.append(f"{file}: could not be read, so it was not changed")
    return None


def _merge_config(places, backup, chosen, targets, settings, res):
    """Adds what is missing from ~/.claude.json. What is already there wins."""
    adding = {os.path.realpath(targets[p.slug]): p.settings for p in chosen
              if p.settings and targets[p.slug]}
    servers = backup.servers if settings else {}
    if not adding and not servers:
        return
    data = _load_for_edit(places.config, res)
    if data is None:
        return
    before = json.dumps(data)
    if servers:
        data["mcpServers"] = {**servers, **(data.get("mcpServers") or {})}
    for path, values in adding.items():
        there = data.setdefault("projects", {})
        name = next((k for k in there if same_path(k, path)),
                    path.replace("\\", "/") if WINDOWS else path)
        entry = there.setdefault(name, {})
        for k, v in values.items():
            if not entry.get(k):
                entry[k] = v
    if json.dumps(data) != before:
        try:
            write_atomic(places.config, json.dumps(data, ensure_ascii=False, indent=2)
                         .encode("utf-8", "surrogatepass"))
        except OSError as e:
            res.warnings.append(f"{places.config}: {e.strerror}")


def _keep_sessions(places, res):
    file = places.claude / "settings.json"
    data = _load_for_edit(file, res)
    if data is None:
        return
    now = data.get("cleanupPeriodDays", 30)
    if not isinstance(now, (int, float)) or now < KEEP_DAYS:
        data["cleanupPeriodDays"] = KEEP_DAYS
        try:
            write_atomic(file, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
        except OSError as e:
            res.warnings.append(f"{file}: {e.strerror}")


def human(n: float) -> str:
    if n < 1000:
        return f"{int(n)} bytes"
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1000
        if n < 999.95 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "KB" else f"{n:.1f} {unit}"
    return ""


if __name__ == "__main__":
    try:
        import claude_backup_gui
    except ModuleNotFoundError as e:
        if (e.name or "").split(".")[0] != "PySide6":
            raise
        sys.exit("The window needs PySide6. Install it with:\n"
                 f"    {sys.executable} -m pip install -r requirements.txt")
    sys.exit(claude_backup_gui.main())
