# claude-parallel-sessions

Fan a batch of independent tasks into N cold Claude Code sessions, each running as a **top-level background session** (`claude --bg`). The skill (`skills/spawn-parallel-sessions/SKILL.md`) tells the controlling Claude session how to write self-contained prompts and pipe a JSON batch to `bin/claude-parallel spawn`. The script validates the batch, launches the sessions, staggers the first launch to warm the shared prompt cache, and keeps a per-batch registry so `cleanup` stops exactly the sessions it started — nothing else.

Use this when you have N independent units of the same kind of work (e.g. 10 code reviews) and don't need the spawned sessions' output back in the controlling conversation. Spawned sessions run independently; the user owns them after launch and manages them with `claude agents` (Enter attaches, Space peeks).

**Requires:** Claude Code ≥ 2.1.198 (`--bg`), Python 3.8+. No terminal-emulator dependency.

```
bin/claude-parallel spawn      # JSON batch spec on stdin; --dry-run prints commands only
bin/claude-parallel list       # registered batches + live status
bin/claude-parallel cleanup    # stop a batch (most recent / <batch-id> / --all)
```

See `setup.md` to install, and the SKILL.md for the batch-spec contract.

## History

Until 2026-07-06 this repo spawned sessions into WezTerm panes via `wezterm cli` (and a planned terminal-multiplexer migration would have re-targeted it at tmux/Zellij panes). That substrate was dropped once `claude --bg` + `claude agents` landed: sessions no longer need terminal real estate at all, which removed the pane-layout code, the 15-session layout cap, and the WezTerm/jq dependencies. The decision record lives in the sibling `terminal-multiplexer` repo (`DECISION.md`).

## Design notes

- **Registry over `claude agents` alone:** cleanup must stop *the batch it launched*, not every background session (the user may be running unrelated `--bg` work). The spawner picks each session's ID up front via `--session-id`, records it under `$XDG_STATE_HOME/claude-parallel/`, and cleanup cross-checks the live `claude agents --json` list before stopping anything.
- **No shell in the launch path:** prompts are read by the spawner and passed as a single argv element to `claude`; the session's working directory is set by process `cwd` (there is no launch-time `--cwd` flag).
- **Permission modes are explicit:** `--bg` sessions inherit the user's permission mode and stall unattended on the first prompt; the spec's `permission_mode` makes the unattended-run choice (`bypassPermissions`) a deliberate, user-approved one.
- Tests never launch anything: `python3 -m unittest discover -s tests` runs against injected fakes; `spawn --dry-run` prints the exact commands for manual verification.
