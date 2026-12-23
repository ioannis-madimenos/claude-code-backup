# Claude Code Backup

Finds your Claude Code projects, saves them in one `.zip`, and restores them on another
computer, even under a different user name or folder. Made for the day before you format
a laptop.

![Backing up](docs/backup.png)
![Restoring](docs/restore.png)

## Start it

You need Python 3.10 or newer.

```bash
pip install -r requirements.txt
python claude_backup.py
```

On Arch and CachyOS, install PySide6 with `sudo pacman -S pyside6` instead of pip.

## Moving to a new computer

1. Press **Back up everything**, then copy the `.zip` to a USB drive.
2. On the new computer, install Claude Code and this program.
3. Open the **Restore** tab, open the `.zip` and press **Restore everything**.
4. Sign in to Claude Code, go to a project folder and run `claude --resume`.

Try step 4 before you format the old computer.

## What is saved

| | |
|---|---|
| Sessions | Transcripts, subagents, checkpoints, task lists and typed-prompt history |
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
- If your home folder itself is a project, only its sessions are saved.

## Limits

- Paths written inside settings, hooks, MCP servers or git worktrees are not changed.
- Sessions made in the Claude desktop app are saved too if they are in
  `~/.claude/projects`, but they may not appear in the app's own list. Open them with
  `claude --resume`.
- A drive formatted as FAT32 cannot hold a backup over 4 GB. Use exFAT.
- Session files are an internal format of Claude Code and may change. Tested with 2.1.357.
- Tested on Linux only so far.

## Tests

```bash
python -m unittest -v
```

This is an independent project, not made by Anthropic.
