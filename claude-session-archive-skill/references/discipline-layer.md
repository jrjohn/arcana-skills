# Discipline Layer (Hooks)

The archive DB by itself only stores history. The **discipline layer** is what makes Claude actually use it consistently — by enforcing "**osearch first**" via PreToolUse / UserPromptSubmit hooks, instead of relying on Claude's memory of a CLAUDE.md instruction.

> **osearch is the default front door** (orient→recall→pin: RRF-fuses the vsearch and csearch legs plus a distilled orient layer, and is never worse than vsearch). Since **v1.28 only `osearch` opens a session** — `vsearch` / `csearch` remain freely usable as drill-down shortcuts, but on their own they do **not** unlock the gate until osearch has run at least once. See the v1.28 incident below for why.

This file documents the two hooks that ship with this skill, why they exist, and the sentinel mechanism they share.

## Why hooks (not just CLAUDE.md instructions)

Pure CLAUDE.md instructions are best-effort: Claude reads them, but under load (long context, distractions, time pressure) it forgets and SSHes straight into a device to grep logs that the archive already has. Hooks make the rule mechanical:

| Approach | Behavior under load |
|---|---|
| CLAUDE.md only | Claude *might* remember the rule. Drift over weeks. |
| Hook + sentinel | Tool call is **denied** until osearch runs. Cannot drift. |

Real incidents that prompted this layer:
- **2026-04-XX** — Claude SSHed 3 times into a device to ID `.98` before being reminded archive had the answer. Wasted 3 round-trips. → preflight hook now blocks SSH-log-grep without vsearch.
- **2026-05-05** — Asked "who's in 品質法規部". Claude grepped memory file, hit 2/5 people (memory was a stale curated index). vsearch on archive returned 4/24 in one shot. → preflight hook now blocks memory grep without vsearch, and the rule "memory ≠ archive replacement" is encoded in the deny reason.
- **2026-05-11** — Post-compact, Claude went straight to `sqlite3 ... sessions.db WHERE content LIKE '%X%'` for a credential lookup instead of csearch. The CLAUDE.md prose said "vsearch first" but the credential section's example *literally* used raw `sqlite3 LIKE` — that pattern survived compact as muscle memory. **Also**: the sentinel from pre-compact vsearch was still valid, so the hook allowed the sqlite3 call. → v1.11 hard-bans `sqlite3 SEARCH` (LIKE/MATCH/msg_fts/GLOB) on sessions.db regardless of sentinel, and adds 30-min sentinel TTL to force re-search after compact gaps.
- **2026-07-20** — Claude opened the session with `csearch` / `vsearch` (never osearch), so on a disk-full alert it got only noise, misidentified the SAN vendor, and nearly acted on a false reading. CLAUDE.md said "the first archive query MUST be osearch", but the hook unlocked the sentinel for **any** of `osearch|vsearch|csearch` — so the default had *zero* enforcement and was being silently bypassed. Re-running the same query as `osearch` immediately surfaced the decisive context. → **v1.28: only `osearch` opens a session.** The preflight sets a separate `osearch_marker` on osearch; `vsearch`/`csearch` refresh the sentinel only *after* that marker exists. "osearch first" becomes mechanical rather than advisory.

## Timeout invariant: inner < outer (v1.29)

Two budgets bound the automatic opening, and the relationship between them is load-bearing:

| Budget | Where | v1.29 |
|---|---|---|
| outer | the `timeout` on the `UserPromptSubmit` hook registration | **15s** |
| inner | `SEARCH_TIMEOUT` in `auto-osearch-on-prompt.sh` (perl `alarm`) | **12s** |

**The inner one must be strictly smaller.** If the outer fires first the script is killed before
it can set its own cooldown, so the circuit breaker never trips and *every* prompt pays the
full budget — worse than a short timeout, because a short timeout at least fails fast and then
skips for 180s.

Raising `SEARCH_TIMEOUT` alone reproduces this exactly: measured, osearch takes 6.4s cold and
3.1s warm, so a 12s inner budget under a 5s outer meant the hook was killed on every prompt,
its output discarded, and no opening marker written — while the model still needed the archive
and reached for the two commands that did clear the gate.

## Scope — what this rule is NOT about (v1.29)

The rule is about `~/claude-archive`: PG + pgvector + the distilled orient layer. It is **not**
a rule about every database queried with the same two verb names.

`sdlc-code-flow` gives each product its own sqlite conversation memory, queried by a `crs`
built **without** `--features pg-backend` — and that binary has **no `osearch` subcommand at
all**:

```
$ crs-sqlite osearch 'x'
error: unrecognized subcommand 'osearch'
  tip: some similar subcommands exist: 'vsearch-since', 'csearch', 'vsearch'
```

The orient leg reads `msg_distilled`, which is pg-only, and distillation there is a deliberate
later step run when knowledge is extracted — not a per-write cost. So inside a product
workspace `vsearch` and `csearch` are not a shortcut around `osearch`: **they are the complete
toolset**, and their sentinel semantics belong to a different archive entirely.

The preflight exits early on two independent, direct signals that a different database is the
target — either alone is sufficient:

| Signal | Why it is reliable |
|---|---|
| `CRS_DB=` set explicitly | personal-archive calls never set it, they take the default |
| the `crs-sqlite` binary | a different build, identifiable by name |

Getting this wrong produces the worst kind of gate: one that **cannot be satisfied**. It denies
the only two tools that exist in that environment and demands a third that does not.

- **2026-07-30** — The v1.28 fix above had been written, committed and shipped **in this skill** for ten days, and was never installed to `~/.claude/hooks/`. The deployed preflight still refreshed the sentinel for any of `osearch|vsearch|csearch`, so `osearch` — the one command the rule mandates — **did not open a session at all**, while the two it steers away from did. The incentive was inverted, and all seven deny messages the model actually reads told it to run `vsearch`. Compounding it, `auto-osearch-on-prompt.sh` **had** been updated (it wrote the marker), so the producing half was live and the consuming half was not. Separately, `SEARCH_TIMEOUT=4` against a measured 6.4s cold / 3.1s warm meant the automatic opening usually timed out and wrote nothing. → v1.29 installs the shipped hook, adds `OPEN_TTL_SEC`, raises the timeout to 12s, and scopes the rule away from per-product sqlite memories. **The lesson is not about the rule. A fix that exists only in the repository is not deployed, and nothing in the system said so.**

## The two hooks

### 1. `archive-preflight.sh` — PreToolUse (reactive)

Registered against `Bash` and `Read` matchers. Inspects the tool input and applies two tiers of rule:

**Tier A — hard deny (sentinel cannot unlock; since v1.11):**

| Trigger | Why blocked |
|---|---|
| `sqlite3 ... sessions.db` with `LIKE` / `MATCH` / `msg_fts` / `GLOB` | Content search must go through csearch (FTS5 — faster, supports phrase/boolean, returns ts+project+role+~258 chars). Bypassing csearch loses discipline + caching benefits. Extend csearch CLI if its defaults aren't enough — don't bypass the hook. |

**Tier B — sentinel-gated (an `osearch` invocation in the last 30 min unlocks; see below):**

| Trigger | Why blocked |
|---|---|
| `sqlite3 ... sessions.db` metadata (COUNT / PRAGMA / .schema / msg_vec maintenance) | Even maintenance touches need preflight discipline (avoid drift) |
| `grep / cat / tail / less / sed / awk` on `~/.claude/projects/*/memory/*.md` | Memory files are stale curated indexes, not source of truth |
| `Read` on a memory file (except `MEMORY.md` itself) | Same reason — memory is index, archive is authoritative |
| `ssh ... grep|tail|cat ... /var/log/...` or `*.log` | Investigative remote log queries often duplicate prior work — archive may already have the answer |
| Local `grep|tail|cat /var/log/...` or `*.log` | Same logic for local logs |
| `git log --grep=...` / `-S '...'` / `--all-match` | Investigative git history search — same logic |

**Unblocking Tier B (osearch-only, since v1.28)**: an `osearch ...` invocation creates the `osearch_marker` (`/tmp/claude-archive-osearch-<session_id>`) **and** the sentinel (`/tmp/claude-archive-preflight-<session_id>`). Only then do all Tier-B patterns unblock (until the sentinel expires — 30 min, see Sentinel mechanics below). A `vsearch` / `csearch` invocation *refreshes* the sentinel too, but **only if the osearch_marker already exists** — i.e. they extend a session osearch already opened, they cannot open one. This is what makes "osearch first" mechanical (see the 2026-07-20 incident above).

**Critically**: osearch returning **zero results** still opens the session (sets marker + sentinel). The rule is "you must check archive first via the front door", not "archive must contain the answer". A genuine new investigation just gets a one-line empty result, then proceeds normally.

### 2. `auto-osearch-on-prompt.sh` — UserPromptSubmit (proactive)

Doesn't block anything — it preempts. When the user's prompt contains "look something up" intent (identity / history / status / question keywords), this hook:

1. Runs `crs osearch --for-prompt <prompt>` cross-project (falls back to plain `osearch` when the installed crs does not list `--for-prompt`). `--for-prompt` drops tool results, earlier injected lookups and the identical prompt, so the injection carries conclusions rather than the archive's echoes of itself — see SKILL.md, CLI `osearch`
2. Injects top hits as `additionalContext` (Claude sees them in its first turn)
3. **After** osearch actually runs, sets the `osearch_marker` + preflight sentinel (an empty result still counts as "consulted"; a cooldown skip or timeout kill does **not** — those exit before the marker is set, so the gate correctly stays closed)

This means common questions like *"who is .45?"* or *"did we fix the broadcast deny?"* often skip the preflight dance entirely — the answer arrives pre-injected, Claude responds directly.

**Trigger keyword set** (covers Chinese + English):
- Identity: `.NN` IPs, `工號`, `MAC`, `hostname`, `是誰`, `誰的`
- History: `上次`, `之前`, `歷史`, `曾經`, `以前`, `當初`, `先前`, `昨天`, `早上`, `前幾天`
- Status: `修了嗎`, `修好了`, `完成了`, `處理了`, `解了`, `搞定了`, `fixed`, `resolved`, `做完`, `還是`, `還沒`, `目前`, `現在`, `狀態`
- Question: `查`, `對到`, `為何`, `為什麼`, `怎麼`, `哪個`, `哪些`, `是不是`, `有沒有`, `請問`, `可以嗎`, `能不能`

False positives are inevitable (the regex is permissive). The cost of a false positive is one wasted vsearch (~500ms, runs in background) — much cheaper than a missed lookup that triggers a 3-round-trip SSH dive.

## Sentinel mechanics

```
/tmp/claude-archive-osearch-<session_id>       # osearch_marker — set once osearch opens the session (since v1.28)
/tmp/claude-archive-preflight-<session_id>     # sentinel, TTL: 30 minutes (since v1.11)
```

- **Opened by (osearch_marker + sentinel)**: an `osearch` invocation (preflight hook), or an `auto-osearch-on-prompt` archive-trigger match whose osearch actually ran. **Since v1.29 the marker carries its own TTL (`OPEN_TTL_SEC`, 30 min)**, separate from the sentinel. Without it one osearch covered a session of any length — and the two things that age underneath an opening are exactly the ones that matter: ingest adds rows every 15 minutes, and a compact drops the procedural memory of having looked. The constants are separate on purpose: the sentinel answers *"has this session touched the archive recently"* and `vsearch`/`csearch` refresh it, so it can stay warm indefinitely while osearch never runs again; the marker answers *"has the front door been used lately"*, and **nothing but osearch refreshes it**.
- **Refreshed by (sentinel only)**: `vsearch` / `csearch` invocation, but **only if the osearch_marker already exists**. Each qualifying invocation touches the sentinel, resetting its mtime → resetting the TTL clock.
- **Checked by**: preflight hook on every Tier-B Bash / Read call via `sentinel_valid()`:
  ```sh
  sentinel_valid() {
      [ -e "$sentinel" ] || return 1
      mtime=$(stat -f %m "$sentinel" 2>/dev/null || stat -c %Y "$sentinel" 2>/dev/null)
      age=$(( $(date +%s) - mtime ))
      [ "$age" -gt 1800 ] && { rm -f "$sentinel"; return 1; }
      return 0
  }
  ```
- **Cleared by**:
  - Reaching TTL (30 min from last refresh) — `sentinel_valid()` auto-removes stale file
  - `/tmp` cleared on reboot
  - Each session has its own `session_id`, so cross-session contamination is impossible

### Why TTL exists (the compact gap)

Without TTL, the sentinel created by an osearch at minute 0 would be valid forever. If Claude Code compacts the conversation at minute 90, the model loses procedural memory of having searched — but the sentinel file persists (same `session_id`). The model's next archive query post-compact could go straight to raw sqlite3 (Tier B), with the hook silently allowing it because the sentinel is still there.

30-minute TTL fixes this: any meaningful idle gap or compact forces a re-search. Active conversations refresh the sentinel automatically (auto-osearch-on-prompt fires on every archive-intent prompt), so users never notice the TTL — it only kicks in when the model would otherwise drift. (The `osearch_marker` itself is not TTL'd — a compacted session is still considered "opened" — but the sentinel it set will have expired, so Tier B still re-locks until any search refreshes it.)

### Manual override

If Claude (or you) genuinely need to bypass the preflight without running osearch — for example, in a single-purpose script that has no relation to past sessions — touch **both** the marker and the sentinel (since v1.28 the marker is required to keep vsearch/csearch able to refresh):

```bash
SID=$(cat ~/.claude/projects/<project>/<latest>.jsonl | head -1 | jq -r '.sessionId')
: > /tmp/claude-archive-osearch-${SID}     # mark session as "opened"
: > /tmp/claude-archive-preflight-${SID}   # set the 30-min sentinel
```

This is escape-hatch only and resets the 30-min TTL. Normal flow is: run osearch, get results (even if empty), proceed. Note that Tier A (sqlite3 SEARCH) is NOT unlocked by the sentinel — there's no override for that, by design.

## Composition with other skills

This skill ships **archive-only** hooks. If you have other skills that also want UserPromptSubmit injection (e.g. an emotional persona that triggers on life-decision keywords), they should ship **their own** hook script — don't bundle unrelated triggers into `auto-osearch-on-prompt.sh`.

Multiple UserPromptSubmit hooks can coexist in `settings.json`:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [{ "type": "command", "command": "~/.claude/hooks/auto-osearch-on-prompt.sh", "timeout": 5 }] },
      { "hooks": [{ "type": "command", "command": "~/.claude/hooks/auto-other-skill.sh", "timeout": 5 }] }
    ]
  }
}
```

Both run; both can inject `additionalContext`; Claude sees the union. Keep each hook responsible for one concern.

## Performance notes

- **Preflight overhead**: ~5ms per Bash/Read call (jq + a few greps on small input, plus a `stat` for TTL check). Hook timeout is set to 5s, but real cost is sub-frame.
- **Auto-osearch overhead**: ~500ms – 1.1s when triggered (latency dominated by Ollama embedding inference on the vsearch leg). Hook timeout is also 5s. If Ollama is down or slow, the hook fails silently (osearch returns empty / times out), prompt goes through unmodified — never blocks the user. Note: on a timeout/cooldown skip the marker+sentinel are **not** set, so the preflight gate correctly stays closed.
- **No state persistence**: sentinel is `/tmp`-based; no DB writes, no I/O contention with `crs build`.

## Disabling

If the discipline layer is too aggressive for a particular workflow, remove the hook entries from `~/.claude/settings.json` (don't delete the scripts — they're cheap to keep around). The archive itself keeps working: `csearch` and `vsearch` remain usable manually, and `crs build` continues its 15-min ingest.
