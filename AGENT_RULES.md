# Disk hygiene rules for coding agents

Copy everything below the line into the file your agent reads at the start of each session:
`CLAUDE.md` (Claude Code), `AGENTS.md` (Codex and others), `GEMINI.md` (Gemini CLI). Replace the two
`<...>` parts with your own folders.

---

## Disk hygiene (mandatory)

These rules apply to every agent and every subagent, in every session.

1. **Clean up before you finish.** Delete everything you created that is not a deliverable: test copies,
   temporary work folders, extracted archives, crash dumps, and models or datasets you downloaded only to
   try. Do this before your final report, not "later".
2. **Delete only what you created.** If you are not sure that a file is yours, leave it and report it.
3. **Do not copy whole projects.** Never copy a project folder for each test, round or attempt. Use one
   working copy or one git worktree, and remove it when the round ends. For mutation testing, change the
   file in place and restore it, or reuse one copy for every mutant.
4. **Remove git worktrees and throwaway clones yourself,** with `git worktree remove` for worktrees. First
   check that nothing in them is uncommitted or unpushed. The daily cleanup job never deletes git
   repositories, so a forgotten one stays forever.
5. **Build folders:** when you finish with a copy you made, delete its build output too (`cargo clean` for
   Rust). Do not keep several build folders of the same project.
6. **Scratch goes in one place.** Use your session's scratch folder or the Temp folder, never Downloads,
   Documents or the home folder. Empty it when you are done.
7. **Heavy things go to `<BIG DRIVE FOLDER>\<project>`:** datasets, models, benchmark outputs, and anything
   over 1 GB. Ask the user before you put more than 5 GB on the system drive.
8. **Report what you leave.** Your final report names what you left on disk, where it is, and how big it is.
9. **A daily cleanup job runs on this computer** (settings: `<INSTALL FOLDER>\config.toml`). By default it
   deletes Cargo build folders that were unchanged for 3 days, Temp entries that were unchanged for 7 days,
   agent session folders in Temp that were unchanged for 14 days, and old WSL crash dumps. Never keep
   anything you need in `target`, Temp or a cache folder. Do not change its settings unless the user asks.
