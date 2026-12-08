# Lumine2 prompt tools

Connects a local MCP server that exposes four tools for working with Lumine2 game prompts.

## Tools

| Tool | What it does |
|---|---|
| `lm_list_logs` | List recent `*.jsonl` run logs in a directory, newest first |
| `lm_digest` | Summarise one run: step counts, idle ratio, repeated-action streak, death loop, potion/click counts, and the model's own `thought` chain |
| `lm_trend` | Compare several runs side by side and show the change from oldest to newest, to check whether a prompt edit actually helped |
| `lm_lint` | Check a prompt: contract/game split, size, required section, contradictory rules for the same key |
| `lm_apply` | Apply `additions` / `edits` to the game section only — `dry_run: true` by default, automatic timestamped backup when writing |

## Why the thoughts matter

Lumine2 resets its context at every launch, so it re-learns the same mistakes each run.
Its `thought` field is a self-report of misunderstanding — for example "pressing M opens the
world map" when M actually opens a store. `lm_digest` surfaces those lines so the calling
agent can correct the prompt instead of guessing from behaviour alone.

## Safety

- Edits are restricted to the game section: everything after the `**当前进行的游戏**` marker.
- The shared training-contract header is never edited, and is re-compared before writing;
  any mismatch rejects the write.
- `lm_apply` defaults to `dry_run: true`.

## Requirements

- Python 3.10+ reachable as `py -3` (the Windows launcher). If it is not on the PATH, change
  `command` in `cordis.patch.yml` to your interpreter.
- The toolkit's `prompt-evolve/mcp_server.py`, which this bundle launches over stdio.
