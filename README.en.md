# Lumine Coach

**English** | [简体中文](README.md)

Lumine2 is a serious attempt on the road to AGI. It calls no API and wraps no workflow — a 9B model looks
straight at the screen and acts, learning controls from scratch in a real game. That
"perceive → decide → act" end-to-end route is exactly the step general agents cannot skip.

But precisely because it runs end-to-end in a real environment, it hit the three hardest problems on that road early.

---

## 1. Three things it lacks

**① Long-term memory is essentially zero**

Every launch sends `POST /reset`; the server drops the whole KV cache. The model's context is the last
**24 seconds of frames plus 15 reasoning rounds** — so the problem is not "a bad memory", it is that
**there is no memory across runs at all**: what it learned last run is gone at the start of the next.

**② Learning stops at the end of a run**

It can try, fail and adjust within a run, but that experience has no outlet: it does not enter the weights,
and it is not written to disk. The lesson disappears with the run.

**③ It has no network access**

It does not know what changed in this game version, what a boss's mechanics are, or whether an item is worth
picking up. A human player looks it up; Lumine2 can only guess from pixels. A great deal of game knowledge
lives **outside the model's weights**, and it has no channel to reach it.

Of the three, the first is the root: **when memory breaks, learning cannot accumulate.**

---

## 2. Why: the architecture decides it

| Limit | Cause | Cost |
|---|---|---|
| context wiped every run | 24 GB must hold a 128K context, so it is reclaimed per run | experience returns to zero |
| a very short memory window | SASH two-timescale: 24 s of frames + 15 rounds | cannot hold "why I failed two minutes ago" |
| experience never reaches the weights | weights are read-only at inference | no persistence outlet at all |
| no tools, no network | an end-to-end model with no external tools | cannot read a wiki or patch notes |

The conclusion is hard:

> **To make it better across runs there is no second path besides editing the prompt** — unless you retrain the model.

---

## 3. The method: turn the log into a prompt

One easily missed fact matters: **`/reset` clears the KV cache; it does not clear the JSONL on disk.**

Every step in the log carries a `thought` field — what the model wrote in plain language before acting.
It is honest about what it misread:

| `thought` in the log | Error type |
|---|---|
| "pressing M opens the world map" | **factual** — M is a paid store, the map is Tab |
| "click empty space to close the dialog" | **procedural** — the ✕ or Esc closes it |
| "turn the view toward the objective" | **conceptual** — an isometric game has no view to turn |
| "I ran into that enemy again" | **strategic** — it cannot win, and went back anyway |

So Lumine2 is wired to DSH:

```
run once ──▶ JSONL log ──▶ DSH reads it ──▶ reconcile ──▶ diagnose & rewrite ──▶ next run
                            digest          verify        apply
```

**① read** — pull the thought chain, action distribution and stuck signals out of 500 MB of raw log.
Every step carries a frame; feeding that to a model is neither affordable nor useful, so it is denoised first.

**② reconcile** — compare the log against the live game state, so "the environment was not ready"
(not in the foreground, dropped frames, VRAM hogged) is not mistaken for "the model is dumb".
This step decides whether to edit the prompt or fix the environment.

**③ rewrite** — DSH edits the game section from the diagnosis; the contract header stays frozen. Effective next run.

---

## 4. What it solves

**① Long-term memory: move memory outside the model**

The 24-second context cannot be changed — VRAM and architecture decide that. But "remembering" does not have
to happen inside the model: **the prompt is an external long-term memory.** Every rule is a pit someone
already fell into; once written, it is not lost again.

This is the reason the project exists: if the context is too small to remember anything, remember somewhere else.

**② Learning: from "per-run trial and error" to "accumulation across runs"**

Each run distils into a rule. After ten runs the prompt holds ten runs of lessons instead of ten fresh starts.

**③ Network access: the same channel covers it**

DSH can search. What it finds — patch notes, boss mechanics, item value — can go into the prompt through the
same `apply`. Lumine2 still cannot search by itself, but it can **read the results of a search**.

---

## 5. Why it matters

**① It can improve without retraining**
Iteration cost drops from "days of training" to "minutes of prompt editing". A 9B model plus continuous
prompt iteration compounds.

**② Experience is auditable**
Every rule traces back to a specific sentence in a specific run's log. Not a hunch, not tuning by feel.

**③ It is verifiable**
`trend` gives a quantitative before/after. Whether an edit helped is a number, not an impression.

**④ It is not tied to one game**
The loop needs "structured log + writable prompt", which any agent has. The game is just the first battlefield.

---

## 6. Boundaries

- **No weight changes**, prompt edits only. The coach advises; it does not play. That is also why 24 GB of VRAM is enough.
- **Only the game section is editable.** The contract header (output format, `<|action_start|>`-style tokens,
  legal key names) is the training-time contract; touching it can break the model. The tooling protects it
  structurally, not by discipline.
- **What the game does not expose is never faked as verified.** Kill and death counts only exist in the log;
  the reconciliation report says "cannot verify" explicitly.
- **Unofficial.** Not affiliated with LumineResearch. Automating an online game may violate its terms of service.

---

## Quick start

```powershell
git clone https://github.com/clovenhoof-lieutenant/lumine-coach.git
cd lumine-coach

# 1) one-click deploy (about 30-60 minutes)
cd deploy
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 `
  -Root "D:\Lumine2" -ModelDir "D:\models\Lumine2"

# 2) install into DSH for 13 tools (optional)
cd ..\dsh-bundle
powershell -ExecutionPolicy Bypass -File .\setup.ps1
# then DSH -> Plugins -> Add plugin -> pick this directory
```

Every step also runs standalone; nothing under `prompt-evolve/` needs DSH:

```powershell
python prompt-evolve\game_state.py "YourGame.exe"
python prompt-evolve\evolve.py digest --log <run.jsonl>
python prompt-evolve\evolve.py trend --dir <log dir> --count 5
```

---

## Feature 1: Windows one-click deploy

Native Windows only — **no WSL2, no Visual Studio, no CUDA Toolkit**.

```powershell
cd deploy
powershell -ExecutionPolicy Bypass -File .\install-windows.ps1
```

### What it does

1. Preflight: 64-bit Windows, NVIDIA driver, free disk (about 30 GB)
2. Installs `uv` if missing
3. **Downloads the 18 GB model from ModelScope**, then verifies all four shards (catches LFS pointers that never arrived)
4. Server venv → torch 2.12.0+cu130 → sash and the rest → **GPU smoke test**
5. Client venv → client install
6. Prints the launch commands

### Flags

```powershell
.\install-windows.ps1 -Root "D:\Lumine2" -ModelDir "D:\models\Lumine2"
.\install-windows.ps1 -SkipModel            # model already downloaded
.\install-windows.ps1 -SkipServer -SkipClient
.\install-windows.ps1 -DryRun               # show the plan, change nothing
.\install-windows.ps1 -KeepGitHistory       # keep the model dir's .git (default: delete, saves ~18 GB)
.\install-windows.ps1 -PyPiMirror "https://mirrors.aliyun.com/pypi/simple"
```

### Why this script exists (problems measured, not assumed)

| Problem | Symptom | What the script does |
|---|---|---|
| Official PyPI | large packages download at **22 KB/s** and stall | everything goes through the Tsinghua TUNA mirror (**4.77 MB/s** measured) |
| huggingface.co | connection times out (000), blocked | clone from **ModelScope** instead |
| hf-mirror.com | persistent **429** rate limiting | same |
| `pip install -e .` | build isolation cannot resolve setuptools on the TUNA mirror (`from versions: none`) | use **uv**, not pip |
| Interrupted ModelScope clone | leaves a corrupt `.git` | validate the model, delete `.git` by default |
| Slow first launch | SM120 kernel compilation, 45–70 s | reuse `.install-cache` through cache redirection |

> Idempotent: finished steps are skipped, so an interrupted install can be re-run at any time.

---

## Feature 2: Game state check

Before a run, ask one question: "can I start right now?" The most expensive failures are not a dumb model but an **environment that is not ready**:

| Symptom | Actual cause |
|---|---|
| the client quits after a few dozen steps | the game is not in the foreground (focus loss >10 s aborts input) |
| the model keeps missing buttons | display scaling is not 100%, so coordinates are scaled |
| blurry picture, tiny text | resolution is not 1080p |
| slower inference, dropped frames | VRAM / GPU taken by something else |

```powershell
python game_state.py "YourGame.exe"
```

Example output:

```
## Game state
- Process `YourGame.exe`: running (PID 20596, 1648 MB)
- Window title: ...
- Client area: 1904x993
- Foreground: yes
- Monitor: 1920x1080 (primary), DPI scale 100%
- VRAM: 15420 / 24455 MiB (9035 MiB free)
- GPU utilization: 41%
- Client run.py: not running

## Verdict
- [OK]   the game process is running
- [OK]   the game window is in the foreground
- [OK]   the game's monitor is 1920x1080
- [OK]   that monitor is at 100% scale
- [WARN] 15 GB of VRAM free — only 9035 MiB left; stop the server or close whatever else holds VRAM
```

### After a run: does the log match reality?

`lm_verify` **reconciles** one run's log against the live game state, to separate three very different failures:

| Reconciliation result | Meaning | What to do |
|---|---|---|
| high `executed` rate, still ineffective | the model **understood but plays badly** | edit the prompt |
| high `interrupted` / `discarded` ratio | **the input never reached the game** | fix the environment first, not the prompt |
| the log starts before the game process did | this is **last run's** log | run once more and re-analyse |
| high logged latency, but the GPU is idle now | the game and inference were **sharing one card** | cap the game's FPS; the model is not slow |

Measured output (a 1183-step run):

```
### 1. Timeline
- Log covers: 2026-12-08 22:58:38 → 23:03:45 (5.1 min, 0.26 s/step)

### 2. Action execution
- executed 1181 / interrupted 1 / cancelled 1
- 1181/1183 executed (99%), 2 anomalies
- [consistent] actions mostly went through, so the behaviour stats are trustworthy

### 3. Latency vs. current GPU
- logged latency: avg 249 ms / min 160 / max 977
- over the 200 ms budget: 1119/1182 (94%)
- current VRAM: 3316 / 24455 MiB, GPU utilization 15%
- [inferred] many timeouts in the log, yet the GPU is idle now → the game and inference were
  contending for one card; the model itself was not slow

### 4. Frame and action timing
- observation_age_ms: avg 19 ms / max 71 ms  [consistent] frames are fresh
- action_overrun_ms: avg 2 ms / max 5 ms, over 50 ms counted as an overrun: none

### 5. What cannot be verified
- the log mentions 5 deaths, a 147-step no-key streak, a 91-step repeated-action streak
- the game does not expose kills, deaths or XP, so these can only come from the log
```

**The "cannot verify" section is deliberate.** The game exposes no death counter; pretending it matched would turn diagnosis into fabrication.

### One trap worth knowing: DPI virtualisation

PowerShell / Python processes are **not DPI-aware** by default, and `GetSystemMetrics` returns virtualised values: on a 4K@225% display we measured **1707x960**, which makes the "is it 1080p" check wrong.

This module declares `PER_MONITOR_AWARE_V2` at import time to get real pixels, and reports the scale of **the monitor the game window is on** — not the system primary. With multiple or virtual displays (remote desktop, streaming) the two often differ.

---

## Feature 3: Prompt evolution

### Why it is needed

Lumine2's memory is **per run** (about 24 seconds of frames + 15 reasoning rounds), and **every launch sends `POST /reset` to clear the KV cache**. So:

- the model learns "M is a paid store" this run and **loses it next run**;
- the same mistake (wrong key, stuck dialog, standing still) **repeats every run**.

But it has one very strong signal: **the `thought` field states outright what it misunderstood.**

This tool turns that signal into an automatable loop:

```
LM client ──JSONL──▶ digest ──▶ diagnosis ──▶ patch.json ──▶ lint ──▶ apply
```

### Usage

```powershell
# 1) analyse one run (stats + thought chain + stuck detection)
python evolve.py digest --log ..\client\execution_data\run1.jsonl

#    compare several runs to see whether an edit helped
python evolve.py trend --dir ..\client\execution_data --count 5

# for a supervisor: exit code 2 when stuck
python evolve.py digest --log xxx.jsonl --stuck-exit --out digest.md

# 2) have a model propose a minimal change (OpenAI-compatible endpoint)
$env:LLM_API_URL="https://api.deepseek.com/v1/chat/completions"
$env:LLM_API_KEY="sk-..."
$env:LLM_MODEL="deepseek-chat"
python evolve.py propose --log xxx.jsonl --prompt my_game_cn.txt --out patch.json

# 3) dry-run first
python evolve.py apply --prompt my_game_cn.txt --patch patch.json --dry-run

# 4) write it (timestamped .bak created automatically)
python evolve.py apply --prompt my_game_cn.txt --patch patch.json

# check a prompt
python evolve.py lint --prompt my_game_cn.txt
```

### Safety design (important)

A Lumine2 prompt is **a contract header (training format) + a game section (human-written)**, split at the marker `**当前进行的游戏**`.

| Region | Editable | How the tool guarantees it |
|---|---|---|
| Contract header (output format, legal key names, key constraints) | ❌ never | `apply` edits only after the marker, then re-compares the header and rejects the write on any mismatch |
| Game section | ✅ free | new rules are inserted before the end of `**行动原则**`; `edits` require a unique source fragment |

`lint` checks:

- **errors** (blocking): missing marker, missing required section, size over 1.5x the limit
- **warnings** (advisory): large size, the same key appearing in both a "press it" and a "never press it" line (needs a human look; non-blocking unless `--strict`)

### Stuck detection (three signals, any one raises the flag)

| Signal | Threshold | Catches |
|---|---|---|
| consecutive steps with no key | ≥ 45 | standing still, idling |
| **consecutive repeated action** | ≥ 20 | walking into a wall, clicking the same button (coarse signature: direction bucket + key set) |
| **death loop** | ≥ 3 deaths within 300 steps | losing to the same enemy and walking back anyway |

Measured hits:

```
run3: 48 consecutive steps with an identical action   ← clicking one dialog over and over
run6: 91 consecutive repeated steps + 3+ deaths in 300 steps   ← feeding the same boss
```

### Checking whether an edit worked

```powershell
python evolve.py trend --dir ..\client\execution_data --count 5
```

It prints a multi-run metric table plus oldest-to-newest deltas. One real improvement, measured:

```
no-key rate:  92% → 51% (-41%)     ← the prompt edit worked
potions:       0 → 5               ← the "left red orb = health" rule took effect
longest repeat: 8 → 91 steps       ← but it exposed a new problem (an action loop)
verdict: improved
```

### A supervisor loop

```powershell
# run once -> judge -> edit the prompt if stuck -> restart
& .\client\.venv\Scripts\python.exe run.py --game my_game_cn --max-steps 300 --execution-data-path $log
py -3 evolve.py digest --log $log --stuck-exit      # exit code 2 = stuck
if ($LASTEXITCODE -eq 2) {
    # have a model read the digest, propose a change, apply it, restart the client
}
```

---

## Using it from DSH (optional)

Everything is a plain CLI that any shell can call. For a tighter fit, `prompt-evolve` also runs as an **MCP server**, giving DSH 13 native tools (deployment + runtime + logs + prompts).

### Install

```powershell
cd dsh-bundle
powershell -ExecutionPolicy Bypass -File .\setup.ps1   # writes the absolute mcp_server.py path into the patch
```

Then install the directory in DSH, either way:

- have DSH run `plugin_manager` with `install_bundle` and `target` set to the absolute `dsh-bundle` path
- or open **Plugins → Add plugin** and pick the directory

A new session then shows `mcp__luminecoach__*` tools:

**Deploy and run**

| Tool | What it does |
|---|---|
| `lm_deploy_plan` | Read-only preflight (seconds): OS / driver / disk / uv plus the six-step plan |
| `lm_deploy` | Runs the installer in the background, returns a PID and a log path (non-blocking) |
| `lm_server_start` | Starts the server in the background; model loading takes 1–2 minutes |
| `lm_server_stop` | Kills the whole process tree bound to the port, **freeing VRAM** |
| `lm_server_health` | Queries `/health`: status / GPU / context length |
| `lm_game_state` | Game state: process, foreground, resolution, scaling, VRAM |
| `lm_verify` | **Log x reality reconciliation**: timeline, execution rate, latency attribution, unverifiable items |
| `lm_log_tail` | Last N lines of any log (deploy or server) |

**Logs and prompts**

| Tool | What it does |
|---|---|
| `lm_list_logs` | Lists recent `*.jsonl` runs in a directory |
| `lm_digest` | One run: stats, idle ratio, repeated actions, death loop, **the thought chain** |
| `lm_trend` | Several runs: metric table plus oldest-to-newest deltas, **to check whether an edit worked** |
| `lm_lint` | Prompt check (size, required section, same-key contradictions) |
| `lm_apply` | Safe write (default `dry_run: true`, backup on write) |

### Why DSH is better than the CLI

The `propose` subcommand needs its own LLM API key. Connected to DSH, **the diagnosis is done by DSH's own model** — it can read the thought chain `lm_digest` returns and it understands game semantics, so no second model is needed.

The safety boundary is unchanged: `lm_apply` still edits only the game section.

### A typical exchange

> List the recent logs, analyse the newest run, tell me where it gets stuck and which rule to change. Show me the dry run first.

DSH chains it itself: `lm_list_logs` → `lm_digest` → judgement → `lm_apply(dry_run)` → you confirm → `lm_apply(dry_run=false)` → restart the client.

---

## Adding a game prompt

The upstream convention: copy any existing file in `client/prompts/games/` and edit these two sections:

```
**当前进行的游戏**
<game name>

**当前游戏的基础按键介绍**
<key map: which key does what>
```

Points to keep in mind:

- **Do not change a single character above the marker** — that is the training-time output-format contract, and touching it can break the model outright
- keep the prompt language identical to the game's UI language; a filename ending in `_en` pairs with the English mode template, anything else is treated as Chinese
- write a "manual page" (keys + basic mechanics), not a long strategy essay — in practice, the more rules you pile on, the fewer the model follows
- run `evolve.py lint` first, then play one run and read `evolve.py digest`

`config.example.json` has the matching config entry (`process_name` is the real exe name from Task Manager).

---

## Tested environment

| Item | Value |
|---|---|
| GPU | RTX 5090 D v2 (24 GB, SM120) |
| OS | Windows 11, native Windows deployment |
| Game settings | 1920x1080, 100% display scaling |
| Inference latency | 206–316 ms per step (1.0–1.4 s on reasoning steps) |
| VRAM in use | about 14 GB |

## Known limitations

- When unsure the model tends to **stand still** (50–90% idle actions measured); prompt edits only partly mitigate it
- **Within-run** memory cannot be changed (24 s of frames / 15 rounds); this tool only works **across runs**
- A prompt has a size ceiling; too many rules dilute each other and need periodic distillation
- The client injects system-level input: losing focus for 10 seconds aborts it

## Disclaimer

An unofficial project, not affiliated with LumineResearch. Automating an online game may violate its terms of service; **use at your own risk**.

## License

Based on [LumineResearch/Lumine2](https://github.com/LumineResearch/Lumine2), Apache License 2.0 (see `LICENSE`).

This repository is an independent toolkit; it neither contains nor modifies upstream source code. See `NOTICE` for the change record.
