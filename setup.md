# claude-parallel-sessions — setup

**Requires:** Claude Code ≥ 2.1.198 (`--bg` / `claude agents`), Python 3.8+

## Per-machine values

None — paths are user-relative (`~/bin/`, `~/.claude/skills/`).

## Files

| Source | Destination |
|---|---|
| `bin/claude-parallel` | `~/bin/claude-parallel` (chmod +x) |
| `skills/spawn-parallel-sessions/` | `~/.claude/skills/spawn-parallel-sessions/` (symlink the folder) |

## Install

```bash
# Replace <REPO_PATH> with this machine's clone path, e.g. /mnt/d/labs/claude-parallel-sessions
mkdir -p ~/bin
ln -sf <REPO_PATH>/bin/claude-parallel ~/bin/claude-parallel
ln -sf <REPO_PATH>/skills/spawn-parallel-sessions ~/.claude/skills/spawn-parallel-sessions  # <-- edit per machine: repo clone path
```

Confirm `~/bin` is on `$PATH` (most distros include it for login shells; if not, add `export PATH="$HOME/bin:$PATH"` to `~/.bashrc`).

### Migrating from the WezTerm-pane version

The old scripts are gone; remove their links:

```bash
rm -f ~/bin/claude-parallel-spawn.sh ~/bin/claude-parallel-cleanup.sh
```

The skill symlink path is unchanged. `jq` and WezTerm are no longer required.

## Verify

Safe (launches nothing):

```bash
printf '# Smoke test prompt\n' > /tmp/cps-verify.md
printf '{"sessions":[{"name":"verify","cwd":"%s","prompt_file":"/tmp/cps-verify.md"}]}' "$HOME" \
  | ~/bin/claude-parallel spawn --dry-run
```

You should see the `claude --bg ...` command it would run (prompt text elided). For a live check, in a Claude Code session ask: *"do these three things in parallel sessions: (a) … (b) … (c) …"* — the agent should invoke the `spawn-parallel-sessions` skill, and the sessions appear in `claude agents`.

Run the unit tests with `python3 -m unittest discover -s tests` from the repo root.

## Uninstall

```bash
rm ~/bin/claude-parallel
rm ~/.claude/skills/spawn-parallel-sessions
```
