# Claude Code Backup

Finds your Claude Code projects, saves them in one `.zip`, and restores them on another
computer, even under a different user name or folder. Made for the day before you format
a laptop.

![Backing up](docs/backup.png)
![Restoring](docs/restore.png)

## Start it

Works on Windows, macOS and Linux, and moves projects between them. You need Python 3.10
or newer. In the program's folder:

| | |
|---|---|
| Windows | `py -m pip install -r requirements.txt`<br>`py claude_backup.py` |
| macOS | `python3 -m venv .venv`<br>`.venv/bin/pip install -r requirements.txt`<br>`.venv/bin/python claude_backup.py` |
| Arch, CachyOS | `sudo pacman -S pyside6`<br>`python claude_backup.py` |
| Other Linux | the same as macOS |

If you use Claude Code inside WSL, run this inside WSL too: its sessions are kept there,
not in Windows.

## Moving to a new computer

1. Press **Back up everything**, then copy the `.zip` to a USB drive.
2. On the new computer, install Claude Code and this program.
3. Open the **Restore** tab, open the `.zip` and press **Restore everything**.
4. Sign in to Claude Code, go to a project folder and run `claude --resume`.

Try step 4 before you format the old computer.

### If you use the Claude desktop app

The app keeps its own list of sessions for each account, so it needs one more step. On the
new computer, before step 3, install the app, sign in, start any session in **Code** and
quit the app (closing its window can leave it running). After restoring, open it again.

Already restored, and the app does not show the sessions? Get the app ready in the same way,
then press **Add the sessions already here** in the **Restore** tab. It restores nothing, so
your work since then is safe. If you open the backup first, the titles you gave and the
archived sessions are kept too, when the backup has them.

Do not restore the whole `.zip` a second time for this: files you deleted since then would
come back, also inside `.git`.

## What is saved

| | |
|---|---|
| Sessions | Transcripts, subagents, checkpoints, task lists and typed-prompt history |
| Desktop app | Titles, dates and which sessions are archived, for its list |
| Memory | What Claude noted about each project |
| Project files | The whole folder, with `.git` and `.env` (optional) |
| Settings | `settings.json`, `CLAUDE.md`, skills, agents, commands, rules, MCP servers and more (optional) |

By default it leaves out what tools can rebuild: `node_modules`, Python virtual
environments, Rust `target` and caches.

**Not saved:** your sign-in, plugins (install them again), and folder trust, so Claude Code
asks again whether you trust each folder.

**Keep the backup private.** It is not encrypted, and can hold passwords and keys from
`.env` files, MCP settings and conversations.

## How it works

- Claude Code ties sessions to the full path of the project. When a project goes to a
  different path, the session folder is renamed and the working folder recorded in each
  session is updated. The conversation itself is not changed.
- Every file is read back and checked before the backup gets its final name, so a
  cancelled or failed backup never looks finished.
- Restoring keeps files that are already there. If you choose to replace them, the old
  ones are moved to `Claude Code replaced files` in your home folder.
- Claude Code deletes sessions older than 30 days when it starts. **Keep old sessions**
  sets `cleanupPeriodDays` to 10 years, so restored sessions stay.
- The desktop app reads its list from `claude-code-sessions` in its own folder
  (`~/.config/Claude` on Linux), under the signed-in account. Restoring adds one small file
  there for each session. It changes one that is there only if its folder is gone. Sessions
  you deleted in the app, empty ones and ones run by scripts (`claude -p`) are left out.
  Permission modes and connectors are not carried over.
- If your home folder itself is a project, only its sessions are saved.

## Between different systems

- `C:\Users\mad\work` becomes `/home/ioannis/work` or `/Users/ioannis/work`, and the other
  way round. A project from a drive or folder that is not available goes to your home folder.
  You can choose another place for each project before restoring.
- Going to Windows, files with names Windows does not allow (`a:b`, `con`) are skipped and
  listed. Links become copies of the file if Windows does not let you create links.
- On Windows and macOS, two files whose names differ only in capitals cannot both exist.
  The second one is listed.
- Coming from Windows, scripts that start with `#!` are made executable.

## Limits

- Paths written inside settings, hooks, MCP servers or git worktrees are not changed.
- The desktop app's list is an internal format too and may change. If a session does not
  appear, type `/resume` in the app's prompt box or run `claude --resume` in its folder.
  Pins, groups and Cowork sessions are not restored.
- On Windows, Python from the Microsoft Store cannot add sessions to the desktop app's list.
  Use Python from python.org.
- A drive formatted as FAT32 cannot hold a backup over 4 GB. Use exFAT.
- Session files are an internal format of Claude Code and may change. Tested with 2.1.357.

## Tests

```bash
python -m unittest -v
WITH_CLAUDE_CODE=1 python -m unittest -v   # also with the real Claude Code, offline
```

GitHub runs both on Windows, macOS and Linux after every change.

This is an independent project, not made by Anthropic.
