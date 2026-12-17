# agent-disk-hygiene

AI coding agents fill your drive. This repository helps in two ways:

- **`AGENT_RULES.md`**: rules you paste into `CLAUDE.md`, `AGENTS.md` or `GEMINI.md`, so that agents clean up
  after themselves.
- **`hygiene.py`**: a small daily cleanup for Windows that deletes the throwaway things they still forget.

## The problem

A coding agent works fast and rarely tidies up. It copies the whole project for each test round, leaves a
multi-gigabyte build folder in every copy, fills package caches, and drops scratch folders and crash dumps in
Temp. With several agents at work every day, this can add up to hundreds of gigabytes a day. This tool comes
from a 2 TB drive that filled up that way.

Use both parts. The cleanup cannot know whether a project copy outside Temp is still needed, so it leaves such
copies alone. Only the rules prevent them.

## What it deletes

| What | When |
| --- | --- |
| Cargo (Rust) build folders: `target`, `*-target`, `*_target`, only with Cargo's own `CACHEDIR.TAG` file inside | nothing in it changed for 3 days |
| Files and folders in your Temp folder | nothing in it changed for 7 days |
| Agent session folders in Temp (`Temp\claude\<project>\<session>`) | nothing in it changed for 14 days |
| WSL crash dumps (`Temp\wsl-crashes\*.dmp`), and other old files if you list them | 1 day |
| uv cache entries that no environment uses (`uv cache prune`) | once a week |
| Its own logs | after 60 days |

You can change all of this except the last line in `config.toml`. Build folders are searched only in your Temp
folder and in the folders you list. The tool also puts a note on your Desktop when a drive has less than 50 GB
free.

**Deleted means deleted.** Nothing goes to the Recycle Bin. Two things to know before you switch it on:

- A finished program in `target\release` goes with its build folder. Copy programs you want to keep elsewhere.
- Source code that lies loose in Temp, outside a git repository, goes like everything else in Temp.

## What it never touches

- Git repositories, worktrees, and any folder that contains one, even in Temp
- Anything outside Temp, the folders you list, and the uv cache
- A folder named `target` that Cargo did not make
- OneDrive, Windows and Program Files
- Folders listed under `[protect]`, and any Temp or build folder with a file named `.hygiene-keep` in it
- Anything behind a link: links are never followed
- A folder in which a program has a file open, or that it cannot read completely

Old things that it keeps for one of these reasons appear in the log as `KEPT`, with the reason.

## Install

You need Windows 10 or 11 and [Python 3.11 or newer](https://www.python.org/downloads/).

1. Download this repository and open PowerShell in its folder.
2. Allow scripts in this window only:

   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass
   ```

3. Run the installer with the folders where your agents work:

   ```powershell
   .\install.ps1 -Roots 'C:\dev','D:\work'
   ```

   The installer shows a preview of what would be deleted. The daily run starts only after you type `YES`. It
   runs at 04:00, or when the PC is next on and plugged in. Use `-At 13:00` for another time.

4. Paste the rules from `AGENT_RULES.md` into your agents' instruction files.

Everything is installed in `.agent-disk-hygiene` in your user folder: the script, `config.toml` and the logs.

## Use

```powershell
cd ~\.agent-disk-hygiene
python hygiene.py            # preview, deletes nothing
python hygiene.py --delete   # delete now
```

After any change in `config.toml`, the next run is only a preview, even the scheduled one. If the settings
contain a mistake, the run stops and deletes nothing. Each run writes to `logs\<date>.log`:

```
04:00:00 START         deleting
04:00:09 DELETED       4.1 GB  D:\work\app\target  (Cargo build folder, unchanged for 3+ days)
04:00:12 KEPT          C:\Users\you\AppData\Local\Temp\clone  (contains a git repository)
04:00:15 DONE          deleted about 4.1 GB
```

The log lists at most 10,000 items under 1 MB per run. It counts the rest.

## Undo

```powershell
.\uninstall.ps1
```

This removes the daily task, the script, the settings and the logs. Add `-KeepSettings` to keep the settings
and the logs. To pause instead, disable the task `AgentDiskHygiene` in Task Scheduler.

It cannot bring back deleted files. Build folders come back with the next build, and caches refill by
themselves. Temp entries are gone.

## Tests

```powershell
python -m unittest discover tests
```

The tests work only in a new temporary folder. They need no extra packages.

## Licence

MIT. See `LICENSE`. The tool deletes files for good: read the preview before you switch it on.
