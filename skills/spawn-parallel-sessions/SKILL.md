---
name: spawn-parallel-sessions
description: Use when the user has a batch of independent tasks to fan out into separate cold Claude Code sessions, each running as a background session (`claude --bg`) managed via `claude agents`. Triggers on shapes like "do these N tasks in parallel", "run X across each of these inputs", "one session per Y", and on explicit phrases "in parallel sessions", "fan this out", "split across sessions", "spawn N claude sessions".
---

# Spawn Parallel Sessions

## Overview

Fan a batch of **independent tasks** into N cold Claude Code sessions. Each is a **top-level background session** (`claude --bg`): it auto-runs its prompt immediately, inherits the user's settings/MCP/skills, and is **not** a sandboxed sub-agent. Sessions run independently — separate context, no message-passing, no shared state. The user monitors and attaches via `claude agents`; this skill is for **pure fan-out without coordination**.

**Use this when** you don't care about the spawned sessions' output landing back in this conversation — the user will own them after launch.

**Use something else when:**
- You need the result back here to act on it → sub-agent (a sub-agent makes sense even for a single independent task if you'll consume its output)
- The sessions need to coordinate or share state → agent teams
- The user wants the work done inline in this conversation → just do it sequentially
- Single task with no fan-out shape → just do it

## Trigger Behavior

Two paths:

1. **Explicit phrases** ("do these in parallel", "fan this out", "spawn N sessions", "one session per X") → spawn directly.
2. **Implicit fan-out shape** (a request that's clearly N independent units of the same kind of work) → **confirm first** with one line: *"This is N independent tasks — fan them out into parallel sessions?"* Wait for yes.

When in doubt, ask. A wrong autonomous spawn (background sessions burning the user's quota) costs more than one round-trip.

## Self-Contained Prompts (Critical)

Each spawned session starts **cold**. It has none of: this conversation, your memory, other spawned sessions, or any files/tools/skills referenced earlier in this turn.

**Every prompt must contain everything the new session needs to do its task with no prior context.** That means:

- Inline every constraint the user mentioned in this conversation that applies to this task ("ignore styling nits", "Sarah owns this — flag, don't demand", "watch for the regression we discussed earlier")
- Replace every reference to "the X we discussed" / "the file we just saw" / "as agreed" with the actual content
- If the spawned session is meant to invoke a skill, give it everything that skill needs as input — same standard

**Forbidden in prompts:** "as we discussed", "as agreed", "from the conversation", "the X you mentioned", "earlier", "above", bare item identifiers without enough context to disambiguate. If you reach for a pronoun or phrase pointing outside the prompt, expand it inline.

## Invocation

Two-step: write each prompt to its own file, then pipe a JSON batch to `~/bin/claude-parallel spawn`. The script validates the batch, launches the `claude --bg` sessions, and keeps a registry for cleanup — don't hand-roll `claude --bg` loops yourself.

```bash
# 1. write prompts to files (mktemp avoids collisions across batches)
PROMPT_A=$(mktemp /tmp/claude-spawn-alpha-XXXX.md)
cat > "$PROMPT_A" <<'EOF'
<full self-contained prompt for session alpha>
EOF

PROMPT_B=$(mktemp /tmp/claude-spawn-beta-XXXX.md)
cat > "$PROMPT_B" <<'EOF'
<full self-contained prompt for session beta>
EOF

# 2. pipe the batch
cat <<EOF | ~/bin/claude-parallel spawn
{
  "sessions": [
    {"name": "alpha", "cwd": "$HOME/projects/foo", "prompt_file": "$PROMPT_A"},
    {"name": "beta",  "cwd": "$HOME/projects/bar", "prompt_file": "$PROMPT_B"}
  ],
  "stagger_seconds": 60
}
EOF
```

Each session entry needs:
- **`name`**: short human-readable session name; shows up in `claude agents`
- **`cwd`**: absolute working directory the session starts in
- **`prompt_file`**: absolute path to the prompt file you wrote in step 1
- optional per-session **`model`** and **`permission_mode`** overrides

Batch-level options (all optional):
- **`stagger_seconds`** (default 0): sleep after the *first* launch so it warms the shared prompt-cache prefix; the rest then read it at ~0.1× cost. **Set 45–60 for batches of 3+.** The spawn command blocks for that long — set your Bash timeout accordingly.
- **`model`**: default model for all sessions (per-session `model` overrides).
- **`permission_mode`**: `inherit` (default) | `bypassPermissions` | any `claude --permission-mode` choice (`acceptEdits`, `plan`, `auto`, `manual`, `dontAsk`).
- **`cap`** (default 12, hard max 25): batch-size guard. **Never raise it on your own** — a cap error means ask the user whether they really want a batch that big.

Pass all the user's tasks in a single invocation. If the script rejects the batch, relay the error to the user. `--dry-run` prints the launch commands (prompt text elided) without starting anything — use it when unsure about a spec.

## Permission Modes (Critical)

A `--bg` session inherits the user's default permission mode, and **an unattended session stalls forever on its first permission prompt** — nobody is attached to answer it. So:

- **Default (`inherit`) is right when the user will attach and drive the sessions.** Prompts wait until they attach via `claude agents`.
- **For unattended/overnight batches, ask the user** whether to launch with `"permission_mode": "bypassPermissions"`. Never choose bypass silently — it disables all permission checks for those sessions.

## After Spawning

The script prints `batch=<id>` plus one `<name>  session=<uuid8>  ok` line per session. Tell the user briefly what was launched and how to watch it (`claude agents` — Enter attaches, Space peeks), then **proceed with any remaining work in this conversation, or wait for the user's next message**. Spawned sessions don't report back and aren't your responsibility after launch. Don't poll or narrate their progress; if the user asks for status, run `~/bin/claude-parallel list` (read-only).

## Cleanup

When the user wants the batch gone — "clean up", "stop the spawned sessions", "kill the batch":

```bash
~/bin/claude-parallel cleanup <batch-id> # the id spawn printed — preferred form
~/bin/claude-parallel cleanup            # works only when exactly one batch is registered
~/bin/claude-parallel cleanup --all      # every registered batch (all conversations!)
```

Use the batch id from your own spawn output. The bare form deliberately refuses to guess when several batches are registered (another conversation may have spawned one); `--all` stops batches from *every* conversation, so use it only when the user means everything. Cleanup stops only sessions from its own registry — other background sessions the user is running are never touched. `claude stop` keeps each session's conversation, so anything worth keeping can still be resumed with `claude attach <id>`.

## Common Mistakes

| Mistake | Fix |
|---------|-----|
| Prompt references "the file we just saw" | Inline the actual path or content |
| Prompt says "as we discussed" / "as agreed" | Replace with the actual decision |
| Bare item identifier without context | Add whatever the spawned session needs to find/identify it |
| Forgetting a per-task constraint the user mentioned | Re-read the user's message; bake every named constraint into its session's prompt |
| Hand-rolling `claude --bg` loops or shell iteration | Use the JSON contract; the script does validation, registry, stagger |
| Choosing `bypassPermissions` without asking | Ask the user; default `inherit` is the safe choice |
| Raising `cap` to make a cap error go away | Ask the user first; the cap exists to stop runaway fan-outs |
| Firing 5+ sessions with no stagger | Set `stagger_seconds` 45–60 so the first session warms the prompt cache |
| Autonomous spawn on implicit trigger | Confirm with one-line question first |
| Polling/narrating spawned sessions | Stop after launch — they're independent |
| Embedding prompt text in the JSON or argv | Always use `prompt_file` |

## Red Flags — Stop

- About to spawn without explicit request or confirmation
- Prompt contains "we", "us", "earlier", "above", "the X" pointing outside the prompt body
- Bare ID without enough context to disambiguate
- Reaching for raw `claude --bg`, `wezterm cli`, or `tmux` — the script owns launch mechanics
- Putting prompt text in the JSON instead of in a file
- About to set `bypassPermissions` because it's convenient, not because the user okayed it

All mean: stop, fix the prompt or the JSON, or ask first.
