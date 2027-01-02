---
name: claude-session-archive-skill
description: Cross-platform (macOS / Linux / Windows / **containerized / cloud-agent**) cross-session full-text + semantic history of every Claude Code conversation. Ingests all ~/.claude/projects/*/*.jsonl into an archive DB every 15 minutes (launchd on macOS, Task Scheduler on Windows, cron / systemd on Linux, cron.d on containerized cloud agents — see references/cloud-deployment.md), so any new session can recall verbatim what you did before — across all projects, all sessions, all tool_use inputs and tool_result outputs. **Two interchangeable backends, same source, Cargo feature flag**: (1) DEFAULT `cargo build --release` → sqlite + sqlite-vec at `~/claude-archive/sessions.db` (single-device, sub-10ms local). (2) `cargo build --release --features pg-backend` (or `install.sh --with-pg` / `install-container.sh`) → PostgreSQL 17 + pgvector on a shared VPS, accessed via local `pgsearchd` daemon over a unix-socket r2d2 connection pool (cross-device, ~280-400ms warm via daemon, ~1s direct without). Cloud / container deploys skip pgsearchd and connect direct to a same-host PG container over Docker network — sub-10ms LAN. Same DB shared across Mac dev + cron agents = "global brain" cross-machine recall. See references/pg-backend.md and references/cloud-deployment.md. Two query modes: `csearch` (FTS5 lexical / PG GIN, exact phrase / boolean / prefix; default full-content per hit since v1.17) and `vsearch` (semantic via Ollama + bge-m3 — multilingual SOTA, concept queries, synonym / cross-language matching, strong Chinese). Activates when user wants to (a) install the archive on a new machine (macOS/Linux/Windows/**Docker container / cloud agent / VPS**), (b) query past sessions ("上週/昨天/之前做了什麼", "csearch ...", "vsearch ...", "查歷史對話 / past conversations / semantic search"), (c) install or troubleshoot Ollama / sqlite-vec / pgvector / pgsearchd daemon stack, (d) migrate from sqlite to PG backend (rebuild with --features pg-backend), (e) tune SQLite performance, (f) troubleshoot FTS5 syntax / ingest issues, or (g) **wire a cloud / cron / containerized Claude CLI to a shared archive_main PG (cross-machine recall)**.
version: 1.36.0
allowed-tools:
  - Read
  - Write
  - Edit
  - Bash
  - Glob
  - Grep
---

# Claude Session Archive

Permanent, local, full-text searchable history of every Claude Code session you've ever run on this Mac. Pairs with Memory: Memory holds curated signal (identity, traps, invariants); this archive holds the verbatim log (what you actually did, when, with what command and what result).

## When to use this skill

| Trigger | Action |
|---|---|
| User asks you to recall something from a past session ("上週那個 X 怎麼設的？", "we discussed Y last Thursday") | Run `osearch '<natural-language paraphrase>' [project]` first (default front door, pg-backend — fuses semantic + lexical + distilled via RRF); `vsearch` (pure semantic) / `csearch` (precise literal: IP / hostname / file path / FTS5 syntax) are manual shortcuts to skip the funnel. On sqlite-only backend osearch is not a subcommand at all — `vsearch` + `csearch` are the whole toolset, and the preflight rule does not apply there (v1.29) |
| User about to SSH / dig logs to identify someone or look up history (".98 是誰?", "上次怎麼處理 X 的") | **Discipline layer** (preflight hook) blocks the SSH/log-grep until `osearch` runs (since v1.28 — vsearch/csearch alone no longer unlock). The answer is often already in archive. See `references/discipline-layer.md` |
| User invokes `/claude-session-archive-skill` or types `csearch ...` and it errors | Diagnose: archive not installed yet → walk through install. Already installed → check FTS5 syntax. |
| User on a fresh Mac wants the archive set up | Walk through Steps 1-6 in `references/installation-guide.md` |
| User reports queries are slow or DB grew large | See `references/tuning.md` |
| User asks a one-shot historical question ("when did port X get shut down?", "what password did we use for device Y?") | Use `csearch '<phrase>' [project]` — phrase/boolean FTS5 search returns ts + project + role + full content per hit (v1.17+; add `--snippet` for 180-char short form, `--with-id` for level-2 drill-down). Raw `sqlite3 LIKE / MATCH` against sessions.db is **forbidden** by hook; csearch is the supported interface. See `references/fts5-syntax.md` |

## How it works (architecture)

```
~/.claude/projects/*/*.jsonl    ← Claude Code writes session JSONL (automatic)
            │
            ▼  crs build (idempotent incremental ingest, Rust binary)
~/claude-archive/sessions.db    ← SQLite + FTS5 + sqlite-vec (all bundled in crs)
            │  (launchd every 15 min)
            ├── ~/bin/crs                      single binary: build / osearch / csearch / vsearch / vsearch-since / gen-recent / embed-missing / distill-init / distill-missing
            ├── sqlite3 <db> "SELECT ..."      raw SQL
            ├── ~/.sqliterc                    cache=512MB / mmap=512MB tuning
            └── ~/.claude/CLAUDE.md            instructions so any new Claude
                                               session knows to query first
```

DB schema:
```sql
msg(session_id, project, seq, ts, role, tool_name, content)  -- main table
msg_fts                                                      -- FTS5 over content
ingest_state(file_path, mtime, lines)                        -- incremental tracking
```

## Backends — sqlite (default) vs PostgreSQL+pgvector

The skill ships with **two interchangeable backends, same source, Cargo feature flag at build time**. Same `csearch / vsearch / build` CLI; different storage layer underneath.

| | **sqlite + sqlite-vec** (default) | **PostgreSQL + pgvector** (`pg-backend` feature) |
|---|---|---|
| Where | Local `~/claude-archive/sessions.db` | Remote PG 17 + pgvector (e.g. cloud VPS) |
| Latency (warm) | csearch <10ms / vsearch ~150ms (local Ollama) | csearch ~280ms / vsearch ~530ms via `pgsearchd` (hybrid: vec + fts, ~150ms over pure vec) |
| Latency (no daemon) | n/a — always local | csearch ~970ms / vsearch ~1250ms (TLS handshake every call) |
| Build cmd | `cargo build --release` | `cargo build --release --features pg-backend` |
| Multi-device | ❌ single machine | ✅ query from any client over TLS |
| Server cost | $0 | VPS / cloud box |
| Setup time | 5 min (`scripts/install.sh`) | +1-2 hr server-side once (TLS + firewall + schema) |
| Trust boundary | Local-only | Extends to that server |
| Daemon | none | `pgsearchd` (unix socket, r2d2 pool size 4) — saves ~700ms TLS per query |
| Best for | Single-laptop user, paranoid privacy, low latency | Multi-device, OK extending trust to server |

**Build-time exclusive**: each `crs` binary is one or the other. Switching is a 10-30s rebuild — same source, different `--features` flag. The default sqlite build doesn't even compile the postgres deps (lighter binary, faster build).

In `pg-backend` mode, `cmd_csearch` / `cmd_vsearch` / `cmd_vsearch_since` / `cmd_build` / `cmd_embed_missing` all route to PG. Extra subcommands appear: `pgsearch` / `pgsearchd` (direct PG queries + daemon), and `osearch` / `distill-init` / `distill-missing` (the orient→recall→pin fused front door + its `msg_distilled` side-table + Mac-GPU distillation sweep — see the osearch CLI section). **Local sqlite is unused for search** in this mode — `~/claude-archive/sessions.db` may not even exist.

**Since v1.20, `cmd_build` + `cmd_embed_missing` (unix) route their PG ops *through the pgsearchd daemon pool* (typed RPCs over the unix socket), not bare `pg_connect()`** — this fixes the embed-missing SSLRead hang (idle bare connection evicted by NAT). It is **no-fallback**: build requires the daemon to be up. **Consequence for cloud/container deploys** — earlier docs said cloud deploys may "skip pgsearchd and connect direct"; that is still true for *search* (daemon is a latency optimization there), but a host running `crs build` against PG now **must** run pgsearchd, and the daemon socket owner must match the build user (e.g. daemon and cron both as `claude-agent`). Search-only consumers can still go direct.

PG mode requires env vars (`CRS_PG_PASSWORD` is mandatory, others have defaults). Connection details are read at runtime — **no credentials are hardcoded in the source**.

For PG mode: full setup steps, env var schema, server-side compose, TLS cert management, performance numbers, security trade-offs, and rollback are in [`references/pg-backend.md`](references/pg-backend.md).

The rest of this SKILL.md describes the sqlite default. Most CLI surfaces (`csearch / vsearch / vsearch-since / build / embed-missing`) are identical — only the storage layer changes.

## Quick install — pick your OS

Detailed instructions in `references/installation-guide.md`.

Prerequisite: **Rust toolchain** (`curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh`). The installer compiles a single `crs` binary (~5 MB, bundles SQLite + FTS5 + sqlite-vec). No Python venv anywhere.

### macOS / Linux (bash)

```bash
cd scripts
./install.sh                  # default: sqlite backend. cargo build + launchd (mac) / cron (linux) + sqliterc + first ingest
./install.sh --with-pg        # OPTIONAL: build with pg-backend feature + install pgsearchd daemon plist (macOS)
# (Optional) semantic search (sqlite mode only — PG mode already does embeds via the same Ollama):
./install-semantic.sh         # native Ollama + bge-m3 model + backfill via crs embed-missing
# or
./install-semantic-docker.sh  # Ollama in Docker Desktop / docker-engine
```

For `--with-pg`: also requires `CRS_PG_PASSWORD` (and optionally `CRS_PG_HOST/PORT/USER/DB`) in env or in the launchd plist's `EnvironmentVariables`. See `references/pg-backend.md` for full server-side setup.

### Windows (PowerShell)

```powershell
# Allow local script execution once:
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned

# Then from inside scripts/:
.\install.ps1                  # build crs.exe + Scheduled Task + sqliterc + first ingest
.\install-semantic.ps1         # OPTIONAL: native Ollama (OllamaSetup.exe) + bge-m3
# or
.\install-semantic-docker.ps1  # OPTIONAL: Ollama in Docker Desktop
```

Then in any new Claude session add the snippet at the bottom of this file to `~/.claude/CLAUDE.md` (or `%USERPROFILE%\.claude\CLAUDE.md`) so Claude knows to query the DB.

### Containerized / cloud-agent (Docker) — v1.18+

For a Claude CLI running unattended in a container (e.g. self-hosted VPS cron agent), Ollama in a sibling container, shared PG with other clients:

```bash
# Inside the container:
cd /root/.claude/skills/claude-session-archive-skill/scripts
./install-container.sh                       # build + symlink + hooks + cron.d + doctor
# Then customize the CLAUDE.md template:
cp ../templates/CLAUDE.md.cloud-agent.template /root/.claude/CLAUDE.md
# (edit the {{PLACEHOLDERS}})
```

This path skips the `pgsearchd` daemon (direct PG over Docker network is already sub-10ms LAN) and uses `cron.d` instead of launchd / systemd. Full walkthrough + gotchas: `references/cloud-deployment.md`. CLAUDE.md template covers agent identity / hard constraints / sub-agent rules / project-filter discipline.

Requires `OLLAMA_HOST` and `CRS_PG_URL` in container env (typically set in `docker-compose.yml` `environment:` block). v1.17.1+ `crs` honors `OLLAMA_HOST` — earlier builds had the URL hardcoded to localhost and won't work in a multi-container setup.

## Daily usage patterns

### CLI — `osearch` (default front door, pg-backend, v1.21+)

**orient → recall → pin upgrade chain, fused by weighted RRF.** Unions three legs over the same archive and returns raw msg, drilled back from any leg:
- **orient** — KNN over `msg_distilled.summary_embedding` (proposition-distilled side table), drilled to raw
- **recall** — semantic KNN over raw `msg.embedding` (= what `vsearch` does)
- **pin** — FTS5 / GIN lexical over raw `msg` + `msg_jieba` (= what `csearch` does)

```bash
osearch '今天有人用 VPN 嗎?' network      # NL question → recall-weighted, semantic answer leads
osearch '自動 VPN 黑名單機制' network       # concept → fused legs surface the right past report
osearch '品質法規部' network --with-id      # entity term → pin+recall agreement ranks top
```

**Fusion = adaptive weighted RRF** (`score = Σ w/(60+rank)`): NL queries (contain `?`/`？` or ≥12 chars) weight the semantic **recall** leg 2× so lexical stopword-fragment noise can't bury the answer; short exact-token/IP/hostname queries use equal weights so pin+recall cross-leg agreement wins. **osearch is a BLENDED front door, not a csearch superset** — it intentionally mixes semantic rows in. For pure exact-lexical lookups use `csearch` directly.

**Answers come with questions (v1.38.0).** When one of the top 5 hits is something a person asked, `osearch` also shows the last thing the assistant said before that person spoke again (`↳ 後來的回答`). Search matches a question to an earlier question better than to its answer. `[THINKING]` rows stay stored and searchable but are never shown as the answer. `CRS_NO_ANSWER=1` turns it off.

**`--for-prompt` (2026-12-18) — output for prompt-injection hooks.** Keeps only `user`/`assistant` dialogue, drops tool results (`[TOOL_RESULT]`), earlier injected lookups (text containing `Auto-archive lookup`) and rows identical to the query, puts conclusions before tool calls (`[TOOL_USE …]`), and over-fetches 3× so `--limit` is still filled. Why: every injected lookup is archived with its session and then becomes the best match for the next similar prompt — the archive finds its own echoes — while tool output matches many words without carrying an answer. Measured on a ~50K-row archive, `上次一銀對帳的差異是什麼`: plain top 5 had no answer, `--for-prompt` top 3 were all answers. Both auto-lookup hooks pass it only when `crs osearch --help` lists it, so an older binary keeps working. Not for manual searching — there a tool call or result is often exactly what you want.

```bash
osearch --for-prompt '上次一銀對帳的差異是什麼'   # what the UserPromptSubmit hook runs
```

Known limit: only an *identical* earlier prompt is dropped; near-duplicates of short prompts ("目前狀況?" vs "目前狀況如何?") still rank high.

**Only `osearch` opens the preflight sentinel (since v1.28).** CLAUDE.md preflight default is **osearch first**; `vsearch`/`csearch` are manual shortcuts for "skip the funnel, go straight to one leg" and — on their own — do **not** unlock the gate until osearch has run once this session (they only *refresh* an already-opened session).

#### Distillation (Mac GPU only — `distill-missing` / `distill-init`)

The orient leg needs a populated `msg_distilled` side table:
- `crs distill-init` — create `msg_distilled` (FK→msg, `distill_text`, `summary_embedding vector(1024)`, HNSW+GIN, **owner-based RLS** `pg_has_role(current_user,owner)` FORCE) — idempotent.
- `crs distill-missing [--project-prefix X] [--limit N]` — find msg rows lacking a distilled row → **generative proposition extraction** via Ollama `/api/generate` (`qwen2.5:7b`, env `CRS_DISTILL_MODEL`, Traditional-Chinese proposition prompt) → embed → INSERT. Per-row `%`/eta progress on stderr. ~40s/row on Mac GPU; **single-process** (parallel runs contend on the one GPU and halve throughput).

Generation runs only where there's a GPU (Mac); bluesea/cloud containers only **query** (bge-m3 query-embed is cheap, CPU-fine). orient marginal value grows with backfill coverage — sparse coverage → osearch ≈ vsearch (orient empty, recall+pin cover); RRF guarantees osearch ≥ vsearch regardless.

eval gate: `scripts/crs/eval/osearch_gate.py` — blend-aware regression check (osearch ≥ 0.5× csearch lexical recall on entity terms).

### CLI — `csearch` (FTS5 lexical, always available)

```bash
# 簡單關鍵字
csearch ZyXEL

# Phrase（含 - / : / . 必須用 phrase）
csearch '"auto-power-down"' network

# Boolean
csearch 'Sophos AND SEDService' network
csearch 'Sophos OR Bitdefender'

# Prefix
csearch 'somnic*'

# 限定 project（slug 部分匹配）
csearch FortiGate network
```

### CLI — `vsearch` (semantic, optional Step 7)

```bash
# Concept search without remembering specific keywords
vsearch '上次廣播 deny log 太多怎麼解的'

# Cross-language: 防火牆 finds firewall
vsearch '防火牆規則調整' network

# Vague description
vsearch 'wireless AP keeps disconnecting' network
```

When to pick which:
- **csearch** — you remember a specific phrase / IP / hostname / file path / FTS5 syntax. **Returns newest-first** (`ORDER BY ts DESC` is baked in), so the most recent definition / status of the device or topic comes back at the top.
- **vsearch** — you forgot the exact wording, or need synonym / cross-language matching (Chinese ↔ English, etc.). **pg-backend: hybrid ranking** (RRF, vec 0.7 + fts 0.3) — vec recall keeps concept/cross-language strength, the fts arm surfaces rows containing a literal token (工號/IP) even when semantic phrasing would bury them. (sqlite backend is still pure cosine.) **Not a silver bullet**: meta-phrasing still dilutes both arms, and the fts arm is `ts DESC` (not relevance rank) so a topic heavily discussed *today* can bury the older canonical definition. **Always scan all returned rows, not just the first** — the row holding the answer is often rank 2-4, not 1.
- **csearch + date filter SQL** — time-bounded questions ("what did we do today / yesterday / last Thursday?")

> ⚠️ **Anti-pattern: vsearch literal IP/name with meta-phrasing.**
> `vsearch '192.168.11.41 是哪台設備'` returns generic device-list hits — the embedding weights the meta words ("是哪台設備") about as much as the IP, diluting matches against the specific historical discussion of that IP. **Use csearch for literal IPs / hostnames / IDs**: `csearch '"192.168.11.41"' network` (note the phrase quotes — IPs contain `.` which is an FTS5 operator). Since csearch is `ORDER BY ts DESC`, the most recent definition of `.41` lands at top — exactly what you want for "what is this device?" lookups. Verified failure mode 2026-05-18: this misuse cost 5+ probe steps and produced the wrong identification.

vsearch sweet spot vs blind spot (verified 2026-05-04, refined 2026-05-18):
- ✅ **Strong on concrete technical concepts.** "rowid 殘留 導致 INSERT 衝突" → finds the actual `cmd_embed_missing` INSERT-collision discussion. "防火牆規則調整" → finds the firewall policy edit. The embedding clusters around the technical terms even when wording differs.
- ❌ **Weak on time-relative queries.** "今天修了什麼 bug" / "what did we do this morning" → low hit-rate. The embedding weight goes mostly to the generic words ("今天", "bug", "we"), not to *what* you actually did. The DB has no notion of "today" — date is a column, not a concept. Use `csearch '<keyword>' [project]` plus a `WHERE date(ts) = ...` SQL clause instead — the FTS layer is real-time (every 15 min ingest tick) and `date()` filtering is exact.
- ❌ **Weak on "latest state of X" queries when X is a known literal.** vsearch ordering is `ORDER BY embedding <=> v` — no temporal axis. Older entries with slightly tighter cosine can outrank newer entries with the actual current answer. For "what is .41 now?" / "current password for X?" / "latest config of Y?" the right tool is csearch (literal X + ts DESC built in).
- ⚠️ **Embedding lag.** vsearch needs `bge-m3` to embed each new row, which happens during the next `crs build` tick. So messages from the *current ongoing* session may not be vsearchable for up to 15 minutes (FTS via `csearch` is updated synchronously during ingest — no lag there).

### Complex queries / large result sets → `csearch --limit`

Raw `sqlite3 ... LIKE / MATCH / msg_fts / GLOB` against `sessions.db` is **forbidden by the preflight hook** (since v1.11.0), regardless of sentinel state. Use `csearch` (FTS5) for all content search:

```bash
csearch --limit 50 'shaper AND quota' network    # boolean + larger result set
csearch --limit 100 '"per-ip-70m"' network        # exact phrase
```

### Output verbosity → `--snippet` / `--with-id` (v1.17+)

`csearch` defaults to **full content** per hit (v1.17+). Rationale: vsearch is the first-pass filter (semantic ranking + short snippets to judge relevance); by the time you reach csearch you've already decided what to look for, so re-truncating to a snippet just forces a follow-up round-trip. Use these flags when you actually want less:

```bash
# Default — full content per hit (newlines/tabs flattened to spaces for single-line output)
csearch --limit 3 '"Domain Name Server"' network

# 180-char snippet per hit — credential / short-token lookups, when scanning many hits
csearch --snippet --limit 20 '"<a-known-password>"' network

# Add row id + session_id prefix — for SELECT-by-primary-key later
csearch --with-id '"<a-known-password>"' network

# `--full` is still accepted but is a no-op since v1.17 (default is already full)
csearch --full --limit 1 '"FortiGate API token"' network
```

Output shape with `--with-id`:
```
2026-05-15T07:54  [...network]  id=9 sid=c0530c3c  image_ocr  <body>
```
`id` is `msg.id` for normal rows or `image_ocr.id` for OCR rows; the role tag disambiguates which table. `sid` is the first 8 chars of `session_id`, enough to grep the original JSONL filename (`~/.claude/projects/<slug>/<sid>*.jsonl`) if it's still within `cleanupPeriodDays` (default 30).

Once you have the id, fetch verbatim from PG (preserves original newlines unlike csearch which flattens them):
```bash
psql -h arcana.boo -U archive -d archive_main \
  -c "SELECT content FROM msg WHERE id = 138495"
# Or for an image_ocr row:
psql -h arcana.boo -U archive -d archive_main \
  -c "SELECT content FROM image_ocr WHERE id = 9"
```

When to use which:
- **default csearch** — almost everything. Full content, scan inline.
- **`--snippet`** — credential queries (short tokens, many hits to scan), or compact tables
- **`--with-id`** — pivoting to other tooling: psql SELECT, joining `image_ocr.parent_seq` back to `msg`, building a citation
- **`--snippet --with-id`** — compact listing with drill-down id

The flags work in both sqlite and PG backends. In sqlite mode `id` is `msg.rowid`; in PG mode it's the `BIGSERIAL id` column.

The hook still allows **metadata-only** sqlite3 (COUNT / PRAGMA / .schema / sqlite_master / msg_vec maintenance) when the sentinel is valid — e.g. checking embed backfill progress:

```bash
sqlite3 ~/claude-archive/sessions.db "SELECT (SELECT COUNT(*) FROM msg) AS msg, (SELECT COUNT(*) FROM msg_vec) AS vec"
```

Need more chars per hit, time-range filtering, or other features csearch doesn't yet support? Extend the csearch CLI in `scripts/crs/src/main.rs`, don't bypass the hook.

## Image OCR — make screenshots searchable (v1.15+, PG-backend)

Previously, a pasted screenshot's verbatim text was *not* searchable: image content blocks were stored as 4 KB-truncated opaque JSON in `msg.content`. After v1.15 the ingest emits `[IMG:<sha256>]` sentinels, and `crs build` runs an OCR pass that writes results into two new tables:

```sql
image_ocr_cache(sha256 PK, ocr_text, engine, ...)      -- cross-machine dedup, SHA256-keyed
image_ocr(session_id, parent_seq, image_index,         -- per-message rows, searchable
          sha256, content TEXT, content_tsv tsvector, embedding vector(1024), ...)
```

**Pipeline per platform** (built into the OS, free):

| OS | Engine | Helper |
|---|---|---|
| macOS | `VNRecognizeTextRequest` (Apple Vision) | `~/claude-archive/bin/ocr-mac` (Swift, ~40 LOC) |
| Windows | `Windows.Media.Ocr` (Win10+) | `~/claude-archive/bin/ocr-win.ps1` (PowerShell + WinRT) |
| Linux | `tesseract chi_tra+eng` | `~/claude-archive/bin/ocr-linux.sh` |

**Cross-machine dedup**: SHA256 is global. The first machine to OCR a given image populates `image_ocr_cache`; every other machine (or a rebuild of the same machine) reuses the cached text and skips the OCR call. Image bytes also saved content-addressed at `~/claude-archive/images/<sha[..2]>/<sha>.<ext>` for re-OCR / audit.

**Search integration**: both `vsearch` and `csearch` UNION ALL `image_ocr` rows by default (`role=image_ocr` in output). `vsearch` applies a ~0.91× rank de-emphasis (cosine distance × 1.10) so UI-screenshot noise like "Submit / Cancel" doesn't crowd out real conversation, while data-heavy screenshots (logs, tables) can still appear in top-N when their raw distance is competitive. (Originally 1.25; tuned to 1.10 after observing log-only screenshots got buried beyond rank 300.) Opt out per-query with `--no-img`:

```bash
csearch '"PRXWN"' network           # includes image_ocr hits (default)
vsearch '部門名單' network --no-img  # exclude image_ocr — only real messages
crs ocr-missing                     # standalone OCR pass (also runs at tail of crs build)
```

**Schema**: applied automatically by `install.sh --with-pg` / `install.ps1` via `sql/image_ocr.sql` (idempotent `CREATE TABLE IF NOT EXISTS`).

**Verification**:
```bash
# After installing v1.15 and waiting for one 15-min ingest cycle:
csearch '[IMG:' network                  # parents with images
SELECT count(*) FROM image_ocr_cache;    # > 0 once any image was OCR'd
SELECT count(*) FROM image_ocr;          # > 0 per-message OCR rows
csearch '"<unique-string-only-visible-in-screenshot>"'  # role=image_ocr hit
```

## Auto-context for Memory (`gen-recent-context.sh` + SessionStart hook)

Bridges session.db with Memory: every time `claude` starts, a hook runs `gen-recent-context.sh` which writes a fresh per-project `auto_recent.md` (loaded into Memory) containing:

- **vsearch ranking of last-48h msgs against the project's pending list** — KNN over `msg_vec` (cosine, max-distance 0.65), top 6 hits. Pending excerpt itself is **NOT** duplicated; Claude reads `project_pending.md` directly via the MEMORY.md index when it needs that. This avoids doubling tokens and keeps the auto file small (~20 lines).

**Skip guard** — the script exits early (no Ollama call, no disk write) when nothing has changed:
- `pending_mtime <= auto_recent_mtime` AND `latest_msg_ts <= auto_recent_mtime` → SKIP
- override with `FORCE_REGEN=1 ~/claude-archive/gen-recent-context.sh`
- log at `~/claude-archive/gen-recent-context.log` records `[OK] / [SKIP] / [ERROR]` per run

Every time `crs build` runs (every 15 min via launchd / Task Scheduler), it ALSO calls `crs gen-recent` for every known project — so even long-running sessions see fresh context, but the skip guard prevents wasted CPU on idle projects.

**Three layers working together:**

```
JSONL (raw, auto)           ← Claude Code writes
   ↓ crs build (15 min)
session.db (queryable)      ← csearch / vsearch
   ↓ crs gen-recent
auto_recent.md (curated)    ← Memory auto-loads at session start
   +
project_pending.md          ← Manually curated, also auto-loaded
   +
other memory files
   ↓
Claude session              ← Has all of the above in context
```

**Setup**: `install.sh` (base) registers the SessionStart hook into `~/.claude/settings.json` automatically. The hook command is `crs gen-recent`.

## Discipline layer (hooks)

`install.sh` registers two Claude Code hooks that enforce "vsearch/csearch first" mechanically — so the rule survives long contexts and time pressure, instead of relying on Claude remembering it.

| Hook | Event | What it does |
|---|---|---|
| `archive-preflight.sh` (`.ps1` on Windows) | PreToolUse (Bash + Read) | **Reactive**. **Hard-denies** raw sqlite3 SEARCH against sessions.db (LIKE / MATCH / msg_fts / GLOB) regardless of sentinel — csearch is the only supported interface for content. Sentinel-gated: sqlite3 metadata queries, memory-file grep/Read, SSH/local log dig, `git log --grep`. **Only `osearch` opens a session** (sets `osearch_marker` + sentinel, since v1.28); `vsearch`/`csearch` refresh the sentinel only after osearch has opened it. Sentinel (`/tmp/claude-archive-preflight-<sid>`) is **TTL 30 min**, forcing a re-search after the post-compact gap |
| `auto-osearch-on-prompt.sh` | UserPromptSubmit | **Proactive**. On prompts containing identity / history / status / question keywords, auto-runs `crs osearch --for-prompt <prompt>` (plain `osearch` on a crs without that flag), injects top hits as `additionalContext`, and — after osearch actually runs — sets the `osearch_marker` + sentinel (a cooldown skip / timeout kill sets neither, so the gate stays closed) |

**Three-tier query hierarchy** (from `references/discipline-layer.md`):

1. 🥇 **vsearch** (default) — semantic, cross-language, tolerates fuzzy descriptions. Use for "上次怎麼處理 X" / concept queries / forgot-the-keyword cases.
2. 🥈 **csearch** (drill-down) — FTS5 lexical, exact match. Use after vsearch finds the area, or when the query is itself a known IP / hostname / 工號 / filename / FTS5 boolean.
3. ❌ **memory-file grep — NEVER as archive replacement.** Memory files are stale curated index, not source of truth. Preflight hook blocks `grep / cat / Read` on `~/.claude/projects/*/memory/*.md` until sentinel unlocks. Sole exception: "I just discussed this in *this* session" quick lookups.

**Real-world incidents that drove the design:**
- 2026-04 — Claude SSHed 3× into a device to ID `.98` before being reminded. Wasted round-trips.
- 2026-05-05 — Memory grep returned 2/5 of "品質法規部" (memory was stale curated subset); vsearch found 4/24 in one shot.

These prompted the explicit blocking rules. Don't disable lightly — read `references/discipline-layer.md` first to understand the failure modes.

## Critical guidance

**1. Never delete old rows.** The whole point is permanent memory. If disk gets tight, move `~/claude-archive/` to external storage (rebuild `crs` against the new path), don't `DELETE FROM msg WHERE ts < ...`. Losing history defeats the purpose. (Noise is not history: metadata events that no search path returns and empty `[THINKING]` placeholders can be removed and blocked at insert — see `msg_drop_noise_bi` in `references/pg-backend.md`. On the PG backend, reclaiming disk after such a delete needs `VACUUM FULL`, which rewrites the tables and needs free space roughly the size of what remains.)

**2. FTS5 hyphen / colon trap.** FTS5 treats `-`, `:`, `.` as boolean / column operators. Anything containing them must be quoted as a phrase:
```bash
csearch '"local-in-deny-broadcast"' network    # ✓ works
csearch 'local-in-deny-broadcast' network      # ✗ error: "no such column: in"
```

**3. DB is sensitive.** It captures every tool output verbatim — including passwords, tokens, API keys, IPs, MACs. Keep `chmod 600`, never sync to iCloud / rsync / Dropbox. On Mac handover, wipe and re-ingest.

**4. Memory and DB have different roles.** Memory = curated signal (identity, traps, invariants — small). DB = verbatim log (any-time-any-detail recall — large). Don't write log facts to Memory; don't curate the DB.

**5. Ingest is incremental + idempotent.** `crs build` uses (file path, mtime) tracking — re-running is safe and only re-reads changed JSONLs. New session content lands in DB at next 15-min launchd tick (or run `crs build` manually for instant indexing).

**6. Memory file is a stale index, not source of truth (since v1.9.0 — enforced by hook).** `~/.claude/projects/*/memory/*.md` is hand-curated — only what someone bothered to write down. For roster / device / credential / history queries, the canonical source is the archive (full transcripts). The `archive-preflight.sh` hook denies `grep`/`Read` on memory files until `osearch` runs once in the session (since v1.28 — `vsearch`/`csearch` alone no longer unlock), preventing the antipattern of grepping memory and silently missing data that's actually in the archive. `MEMORY.md` itself is exempted (it's auto-loaded by the system anyway). Once the sentinel is set, memory access is unblocked for the rest of the session — useful for "I just discussed this in this session" lookups.

**7. csearch is the only content-search interface (since v1.11.0 — enforced by hook).** Raw `sqlite3 ... sessions.db` with `LIKE`, `MATCH`, `msg_fts`, or `GLOB` is hard-blocked by the preflight hook regardless of sentinel state. Use `csearch '<fts5-query>' [project] [--limit N]` instead — it's faster (FTS5 vs LIKE), supports phrase/boolean syntax, and **returns full content per hit by default** (v1.17+). Use `--snippet` for the 180-char short form (credential/scanning) and `--with-id` for level-2 drill-down (rowid + session_id, since v1.16.0). Metadata queries (COUNT / PRAGMA / .schema / msg_vec) still allowed for backfill checks. If csearch's defaults still don't cover your case (time-range filter, JSON output, etc.), extend `scripts/crs/src/main.rs` — don't bypass the hook.

**8. Sentinel has a 30-minute TTL (since v1.11.0).** The preflight sentinel expires 30 min after creation; opened by `osearch` and thereafter refreshed by any `osearch`/`vsearch`/`csearch` (since v1.28 only `osearch` can *open* a session — see rule 9). Motivation: post-compact, the model loses procedural memory of having searched but `session_id` (and thus the sentinel file) persists. Without TTL, an idle gap or compact would leave the sentinel valid forever, allowing the model to skip the archive in violation of the rule's intent. `auto-osearch-on-prompt.sh` refreshes the sentinel on every prompt that matches archive-intent keywords, so active conversations rarely hit the TTL.

**9. Only `osearch` opens a session (since v1.28.0 — enforced by hook).** The preflight hook sets a per-session `osearch_marker` (`/tmp/claude-archive-osearch-<sid>`) **only** on an `osearch` invocation; `vsearch`/`csearch` refresh the sentinel **only after** that marker exists. Before v1.28 all three unlocked equally, so CLAUDE.md's "first archive query MUST be osearch" was advisory-only and got silently bypassed (2026-07-20: opened with csearch/vsearch on a disk-full alert → only noise → SAN-vendor misID → near-miss on a false reading; osearch surfaced the answer immediately). osearch is the strict superset (RRF-fuses the vsearch + csearch legs + distilled orient), so making it the sole opener costs nothing and closes the drift.

## Snippet for `~/.claude/CLAUDE.md`

Paste this near the top so every Claude session knows about the archive **and** the discipline layer:

```markdown
# 🚨 最高優先規則 — Archive DB Preflight

> **每個新 session 的第一個 archive query 必須是 `vsearch` 或 `csearch`，不是 raw `sqlite3`。**
>
> Hook (`~/.claude/hooks/archive-preflight.sh`) 在 sentinel valid 前會擋下：對 `~/claude-archive/sessions.db` 的 raw `sqlite3`（含 metadata）、對 `~/.claude/projects/*/memory/*.md` 的 grep/Read、`ssh ... grep ... /var/log/...` 遠端 log 翻找、本機 log grep、`git log --grep`。**只有跑過 `osearch` 才會開場解鎖 sentinel（v1.28 起）**；`vsearch` / `csearch` 單獨不解鎖，只在 osearch 開過場後才能 refresh。
>
> **無條件 deny**（v1.11+）：raw `sqlite3 ... sessions.db` 帶 `LIKE / MATCH / msg_fts / GLOB` — 無論 sentinel 狀態。改用 `csearch '<fts5-query>' [project]`（FTS5，預設 full content/hit，支援 phrase / boolean / `--limit N` / `--snippet` / `--with-id`）。
>
> **Sentinel TTL 30 分鐘**（v1.11+）：過期自動 cleanup + deny，主要關掉 compact 後 model 失憶但 sentinel 殘留的 gap。
>
> 預設選 `vsearch`；明確 IP / hostname / 檔名 / FTS5 syntax 才直接 `csearch`。

# Cross-session history (use SQLite archive — don't ask the user repeatedly)

All Claude Code session JSONLs are ingested into ~/claude-archive/sessions.db
(SQLite FTS5 + sqlite-vec, every 15 min via the `crs` Rust binary on launchd).
It contains verbatim user / assistant / tool_use input / tool_result output
across all projects, all sessions.

## Schema
msg(session_id, project, seq, ts, role, tool_name, content)
msg_fts = virtual FTS5 over msg.content (tokenize=unicode61)

## When to query
- User asks to recall something from a previous session → query DB first, don't say "I don't remember"
- Picking up interrupted work ("continue from before") → look up that project's most recent session tail
- Investigating historical config drift ("when did port X go down?") → past tool_use Bash + result is ground truth
- Building project mental model → past tool calls beat memory (more complete) and git log (more immediate)
- **Before SSH-ing into a device to grep logs / identify someone** → osearch first, the answer is often already there

## Three-tier query hierarchy

| 你想找的東西 | 選 |
|---|---|
| 「上次怎麼處理 X 的」但忘記 keyword | **vsearch**（預設） |
| 中英對照（「防火牆」找 firewall） | **vsearch**（預設） |
| 概念查詢「跟 Y 有關的決策」 | **vsearch**（預設） |
| 確切的 phrase / IP / hostname / 設備名 | csearch（直接走，跳過 vsearch） |
| 找一個檔案 / 某天的 log | csearch + date filter SQL |

1. **🥇 vsearch (default)** — 語意命中率高、跨語言、容忍模糊描述。
2. **🥈 csearch (drill-down or known identifier)** — vsearch 找到大範圍後，鎖細節用。
3. **❌ memory file grep — NEVER 當 archive 替代** — memory 是 stale curated index，不是 roster / device / credential / 歷史的 source of truth。Hook 會擋。唯一例外：「我這個 session 剛討論過 X」的 quick lookup。

## How to query
- **CLI**: `vsearch '<concept>' [project]` or `csearch '<fts-query>' [project] [--limit N]`
- **Raw sqlite3 SEARCH is forbidden** by hook (LIKE / MATCH / msg_fts / GLOB). csearch is the only content-search path.
- **Metadata-only sqlite3** still allowed when sentinel valid: `SELECT COUNT(*)`, `PRAGMA`, `.schema`, `msg_vec` maintenance.

FTS5 syntax: phrase `'"..."'`, boolean `A AND B / OR / NOT`, prefix `foo*`. Words with `- / : / .` MUST be phrase-quoted.

On the PG backend (since v1.36.0): uppercase `AND / OR / NOT` and parentheses work; before that `OR` was read as one more required word and returned nothing. Quotes group words (all must match) but do not enforce order, and `foo*` is not supported.

## Caveats
- DB is a historical snapshot — always verify current state (file content, live config) before acting on it
- DB contains sensitive output (passwords / tokens / IPs) — local only, no sharing
- Memory and DB split: Memory for curated signal, DB for log-style recall

## Auto-context bridging (crs gen-recent + auto-osearch-on-prompt)
- **SessionStart hook** runs `crs gen-recent` → writes `<project>/memory/auto_recent.md`
  containing the project's pending items ranked against last-48h archive content
  (vsearch KNN top hits). Auto-loads via Memory.
- **UserPromptSubmit hook** (`auto-osearch-on-prompt.sh`) — on prompts with
  identity/history/status/question keywords, auto-runs `crs osearch <prompt>`
  cross-project and injects top hits as `additionalContext` (and pre-sets the
  preflight sentinel). Common "who is .NN?" / "did we fix Y?" questions thus
  arrive pre-answered without an extra round-trip.

`crs build` also runs `gen-recent` every 15 min during ingest, refreshing all known projects.
```

## Files in this skill

```
claude-session-archive-skill/
├── SKILL.md                          # this file
├── README.md                         # human-friendly intro
├── references/
│   ├── installation-guide.md         # detailed step-by-step setup
│   ├── fts5-syntax.md                # FTS5 query language reference
│   ├── tuning.md                     # SQLite performance + maintenance
│   ├── faq.md                        # common questions / troubleshooting
│   ├── semantic-search.md            # OPTIONAL: Ollama + sqlite-vec for vsearch
│   └── discipline-layer.md           # hooks: archive-preflight + auto-osearch-on-prompt
└── scripts/
    ├── crs/                          # Rust source (~720 LOC: build / embed / vsearch / csearch / gen-recent / vsearch-since)
    ├── install.sh                    # macOS/Linux base installer (cargo build + launchd/cron + sqliterc + first ingest + 3 hooks: SessionStart / PreToolUse / UserPromptSubmit)
    ├── install.ps1                   # Windows base installer (cargo build + Scheduled Task + sqliterc + SessionStart hook + PreToolUse preflight hook)
    ├── csearch.ps1                   # Windows PowerShell csearch wrapper (sqlite3.exe)
    ├── vsearch.ps1                   # Windows PowerShell vsearch wrapper (calls crs.exe vsearch)
    ├── archive-preflight.sh          # PreToolUse hook (Bash + Read) — hard-denies sqlite3 SEARCH (LIKE/MATCH/msg_fts/GLOB), sentinel-gates sqlite3 metadata + memory grep + SSH/local log dig + git log --grep; sentinel TTL 30 min
    ├── archive-preflight.ps1         # Windows port of the preflight hook (rules 1-4 only; SSH/log dig + search-forbidden + TTL pending — v1.11 macOS-only)
    ├── auto-osearch-on-prompt.sh     # UserPromptSubmit hook — auto-osearch on identity/history/status prompts, injects top hits + sets osearch_marker + sentinel (after osearch actually runs)
    ├── gen-recent-context.sh         # legacy hook target — calls crs vsearch-since (kept for stable hook command path)
    ├── gen-recent-context.ps1        # Windows port of the same
    ├── sqliterc.template             # → ~/.sqliterc
    ├── launchd.plist.template        # → ~/Library/LaunchAgents/com.<USER>.claude-archive.plist (runs crs build)
    ├── pgsearchd.plist.template      # macOS PG-backend OPTIONAL: → ~/Library/LaunchAgents/com.<USER>.pgsearchd.plist (KeepAlive r2d2 pool daemon)
    ├── ollama.plist.template         # macOS OPTIONAL: launchd auto-start template
    ├── install-semantic.sh           # macOS/Linux OPTIONAL: native Ollama + bge-m3 + crs embed-missing backfill
    ├── install-semantic-docker.sh    # macOS/Linux OPTIONAL: Docker Ollama variant
    ├── install-semantic.ps1          # Windows OPTIONAL: native Ollama (OllamaSetup.exe) + bge-m3
    └── install-semantic-docker.ps1   # Windows OPTIONAL: Docker Desktop variant
```

## Author / version

- 2026-09-24 v1.32.0 **Background workers that stay up, enrichment that only touches searchable rows, and an install.sh that can be re-run.** Found while checking why the Mac mini's distillation backlog was growing: measured from `msg_distilled` insert times, the worker kept pace when running (200-260 rows/h, ahead of the 1,651/day ingest) but was idle ~60% of the time. **(1) Neither background worker survived a stalled connection.** `distill-missing` and the Mac's `crs build` both sit on a synchronous PG client, which on macOS has no `TCP_USER_TIMEOUT` and an unbounded read; one build waited 4h40m at 0% CPU, its replacement stopped on a half-open socket whose backend bluesea had already dropped. `distill-backfill.sh` and the (now repo-tracked) `crs-build-launcher` wrap each run in a perl-alarm watchdog (macOS has no `timeout`; the alarm survives exec so SIGALRM lands on crs) — verified against the real binary, rc=142, nothing left behind, lock released. The distill loop also timestamps every batch line, stops filtering `err=` lines out of its log (a batch whose every insert failed used to log "done. distilled 40 rows"), and replaces `grep -q "0 pending"` — which matched "182100 pending" and declared the backlog done about one batch in ten — with an exact comparison. **(2) Enrichment now filters on the roles search can return.** Every csearch/vsearch/osearch leg reads `role IN ('user','assistant')`, but embed-missing (three paths) and distill-missing read every role: 16,473 rows already distilled that no query can surface (~64 GPU-hours) and 19,233 more — mostly `system` — in the queue. One `searchable_roles_sql!()` macro now feeds all seven selection queries; verified by embedding 10 rows (assistant −7, user −3, system and attachment untouched) and by the distill pending count dropping to exactly the user+assistant total. Empty distillations are recorded as tombstones (NULL embedding) so a short-lived worker process no longer re-selects them; failures still retry. **(3) install.sh could silently revert a working install.** On 2026-07-23 a re-run without `--with-pg` rewrote the plist from a template holding placeholder credentials and a direct `crs build`; ingest carried on through pgsearchd, so importance scoring and OCR failed on every tick unnoticed for two months. The plist now carries no credentials (they live only in `~/.config/crs/env.sh`) and runs the launcher; `scripts/install-launchd-schedule.sh` never overwrites env.sh, moves real inline credentials into it before replacing a plist (whatever `--with-pg` says), leaves a current install alone without reloading it, refuses to overwrite an unparseable plist, backs up what it replaces, and retries bootstrap through the post-bootout EIO race. 33 checks in `scripts/test-install-launchd-schedule.sh`, mutation-checked; the suite caught three bugs in this change before it shipped (PlistBuddy prints read errors to stdout and the helper took one as a password; `| grep -q` under pipefail misread a loaded job as unloaded; a diagnostic pipeline killed the script before it could explain its refusal). **(4) Attachment rows.** 81,959 harness-boilerplate attachments were deleted once (full copy in `msg_attachment_purged_20260924`); the insert trigger drops only a verified list of boilerplate types and keeps anything unknown, per the 2026-09-14 rule — see references/pg-backend.md for why an allowlist was tried and reverted the same day.
- 2026-09-18 v1.31.0 **Skills distributed through PG + row importance in osearch.** Two problems with one root: knowledge that exists is not the same as knowledge that gets used. (a) `inap-release-manager` held a complete `instructions.md` + `references/` — including a CR rule learned by getting it wrong — but had no `SKILL.md`, and Claude Code only discovers skills through `SKILL.md`. It had therefore never been loaded once: directory present, content complete, nothing ever errored, and the same release work restarted from scratch each time. The retrieval was never the problem (`osearch 'iNAP Lab+ 變更報告'` returns the report as hit #1); the skill was simply invisible. (b) `osearch` had no notion that one row matters more than another — the only weight was recall×2 for natural-language queries, so a throwaway `ls` and a finished change report competed on similarity alone. Adds: **`skill-init` / `skill-publish` / `skill-sync` / `skill-get` / `skill-list`** — skills are authored in git and published into PG, split across two tables because their update rates differ ~280x (`skill_registry.payload` = JSON {path→text} of the small knowledge, 38 KB measured; `skill_asset` = one row per large/binary template, 15.8 MB for the same skill, fetched only when a document is actually produced and skipped by sha when unchanged — verified: a re-publish uploads 0 of 9 assets). `bytea`, never Large Object: `lo` carries its own ACL in `pg_largeobject_metadata` where RLS cannot see it, and the employee deployment is built entirely on RLS. `skill-sync` materialises into `~/.claude/skill-library/` — deliberately **not** `~/.claude/skills/`, so a synced skill does not silently rejoin the always-loaded description list (measured 14,528 chars for 35 skills) that this mechanism exists to relieve; it verifies sha256 and refuses `..`/absolute paths, and never executes anything. **osearch gains a 4th leg** over `skill_registry.description_embedding`, printing a `📌 現成 SOP` pointer above the rows, gated at distance 0.62 so unrelated queries stay silent (verified both directions). Routing was measured *before* building it: 11/12 realistic queries reach the right skill top-1 from description alone — the single miss was a skill whose entire description is the word "metadata", a content bug rather than a retrieval one. **`importance-backfill`** scores rows 0-4 by deterministic string rules (document written / completion reported / standing decision), filled on a later pass rather than at ingest because there are three separate `INSERT INTO msg` sites and one rule must not live in three places; `importance` is nullable so "not scored" stays distinguishable from "scored, ordinary". `osearch_ranked` multiplies the fused score by `1 + 0.15·min(importance,4)` — a **re-rank only**, applied to rows the three legs already returned, so it can lift a deliverable above surrounding chatter but can never inject a row nothing matched. First implementation updated row-at-a-time and measured 424s for 2000 rows against bluesea (0.21s each — the WAN round trip, not the work); rewritten as one multi-row `UPDATE … FROM (VALUES …)` per chunk → 6000 rows in 35.7s, the same lesson the batched ingest `INSERT` had already recorded a few hundred lines above. Also ships `scripts/skill-health-check.sh`, which scans `~/.claude/skills` for the (a) failure mode; its first version flagged 8 skills including several that were demonstrably working, because "no frontmatter" is not "broken" — Claude Code falls back to the first H1 — so severity is now three-tier (BAD = content but no `SKILL.md`, blocks; SAD = loads but with a weak title-derived trigger; INFO = empty dir / slash-command pack / cache) and the red path is verified by removing a `SKILL.md` and confirming exit 1.
- 2026-07-20 v1.28.0 **Preflight: only `osearch` opens a session.** Previously the preflight hook refreshed the sentinel for **any** of `osearch|vsearch|csearch`, so CLAUDE.md's "the first archive query MUST be osearch" had zero enforcement — the model could (and did, 2026-07-20 on a disk-full false alarm) open with `csearch`/`vsearch`, get only noise, misidentify a SAN vendor, and nearly act on a false reading; re-running the same query as `osearch` immediately surfaced the decisive context. Fix: `archive-preflight.sh`/`.ps1` now set a separate per-session `osearch_marker` (`/tmp/claude-archive-osearch-<sid>`) **only** on an `osearch` invocation; `vsearch`/`csearch` refresh the sentinel **only after** that marker exists (they extend an already-opened session, they cannot open one). All deny messages reworded "run OSEARCH first (default front door)". `auto-osearch-on-prompt.sh`/`.ps1`: the sentinel + marker are now set **after** osearch actually runs — moved out from before the cooldown/timeout early-exits, which had been unlocking the gate on the two paths where the archive was never actually consulted. Docs: `references/discipline-layer.md` rewritten for osearch-only unlock + the 2026-07-20 incident; SKILL.md behavior statements updated. No binary/schema change — hook + docs only. Also folds in accumulated hook drift between the repo and deployed copies (repo `archive-preflight.sh` predated even the osearch mention).

- 2026-05-21 v1.18.0 **Cloud / containerized agent deployment first-class support.** Adds three new files and one section without splitting into a separate skill (rejected — 75% of source / SQL / hook / CLI is shared between local and cloud; only install steps and CLAUDE.md content diverge): `references/cloud-deployment.md` covers when-to-use, architecture differences (Ollama via Docker DNS, cron.d vs launchd, no pgsearchd daemon needed on LAN), step-by-step manual install + the 8 gotchas that bit during the bluesea daily-ci-agent wiring (Text-file-busy on running-binary cp, `pkill -f` self-kill via own cmdline matching, defunct PID-1 zombie reap, vsearch leading-dash project filter eaten by clap, `crs doctor` hardcoded "localhost:11434" misleading display string, ssh-docker-exec quoting depth, container TZ vs cron schedule, multi-network DNS resolution). `scripts/install-container.sh` is idempotent (jq-merge into settings.json preserves any user-added hooks), skips pgsearchd intentionally, renders `/etc/cron.d/crs-build` from `templates/crs-build.cron` with env substitution, runs `crs doctor` for sanity, leaves CLAUDE.md alone (template is the seed). `templates/CLAUDE.md.cloud-agent.template` is a generalized version of what landed on bluesea daily-ci-agent (v3 after two rounds of iteration): agent identity / endpoints / preflight enforcement / FTS5 cheatsheet / vsearch-vs-csearch decision table / "DB is historical snapshot, NOT live state" warning / strict project filter / hard constraints / sub-agent (Task tool) discipline / report-with-evidence-links style / 4-phase SOP / over-engineering anti-patterns / high-risk escalation list. Built on the v1.17.1 OLLAMA_HOST env support — without that, containerized deploys could not work at all. SKILL.md description gains "containerized / cloud-agent" trigger keywords + a new "Containerized / cloud-agent (Docker)" install section. README.md gets a parallel section pointing at the same files. No binary, hook, or schema changes — purely additive deployment ergonomics. The decision NOT to spin off a `claude-session-cloud-archive-skill` was made via the project's own technical-decision SOP (first principle: query CLI / source / SQL / hook concept are 100% shared; what differs is install scripts + CLAUDE.md content; the over-engineering trap of "make a separate skill to keep things clean" was avoided by adding 3 files instead of 1 skill).

- 2026-05-21 v1.17.1 **Ollama URL env override (`OLLAMA_HOST` + `CRS_OLLAMA_URL`).** Bug: `const OLLAMA_URL = "http://localhost:11434/api/embed"` was hardcoded, breaking every deployment where Ollama isn't on localhost. Mac dev machines hide this — they all run Ollama locally — but the moment you put crs in a Docker container with Ollama in a sibling container, every `vsearch` / `crs build` embed call fails. Fix: replace the `const` with `fn ollama_url() -> String` honoring `CRS_OLLAMA_URL` (full URL incl. `/api/embed`) first, then `OLLAMA_HOST` (host root, append `/api/embed` — matches Ollama's own convention so any container with `OLLAMA_HOST` already set just works), then the localhost default. Found while wiring the bluesea daily-ci-agent (Oracle Cloud aarch64 Rocky 9 container) to the shared archive_main PG: `OLLAMA_HOST=http://ollama:11434` was already in the container env but crs ignored it. After patch, container-internal `vsearch` resolves embeds via Docker DNS to the `ollama` sibling container correctly. Note `crs doctor` still prints "Ollama reachable at localhost:11434" — that's a hardcoded display label, not a measurement of the configured endpoint; v1.18+ docs call this out as a known cosmetic.

- 2026-05-21 v1.17.0 **csearch default flipped to full content; `--snippet` opt-in for 180-char form.** Design rationale: vsearch is already the first-pass filter (semantic ranking + short snippets to judge relevance). By the time you reach csearch you've decided what to fetch — re-truncating to 180 chars forces a `--full` round-trip and re-query that the workflow doesn't want. So v1.17 flips the default: csearch prints the entire `content` per hit (newlines/tabs still flattened to spaces for single-line output). New `--snippet` flag returns the 180-char short form for credential / many-hit scanning. `--full` is still accepted (no-op) so existing scripts and v1.16-era docs keep working. Implementation touches 5 spots in `crs/src/main.rs`: `Csearch` struct gains `snippet: bool` and demotes `full` to a deprecated no-op, both `cmd_csearch` impls (sqlite + pg) flip the truncation predicate (`if !full → cut` becomes `if snippet → cut`), and the dispatch arm renames the binding. No SQL or daemon-protocol changes (truncation has lived client-side since v1.16), so **no daemon restart required** — `launchctl kickstart` only needed to bring the daemon onto the new binary cosmetically. CLAUDE.md updated in three spots (csearch section, credential lookup section, "why not bypass hook" wording). SKILL.md / README.md / Critical guidance #7 rewritten to describe full-by-default. Historical v1.16.0 entry preserved verbatim — its `--full` flag is what made this flip cheap (truncation was already in Rust, not SQL).

- 2026-05-18 v1.16.1 **Docs — csearch-first for literal IPs (anti-pattern: vsearch + meta-phrasing).** Pure documentation patch; no binary or hook changes. Adds an explicit anti-pattern callout in SKILL.md ("Daily usage patterns") and README.md ("Preflight order") covering a real failure mode observed 2026-05-18: when asked to identify `.41` in the network, the model ran `vsearch '192.168.11.41 是哪台設備'` (meta-phrased), got generic device-list hits at top-5 (cosine d=0.34-0.35), missed the specific EqualLogic discussion buried at d=0.404, and burned 5+ probe steps (SSH banner / port scan / HTTP fingerprint) to arrive at the wrong identification (iDRAC instead of EqualLogic — both share Dell's NetBSD/Rapid Logic stack). Two underlying causes: (a) wrong tool choice (literal IP is exactly when csearch should fire first, per the existing hierarchy table, but the prose framing of "vsearch first" was being applied too broadly), (b) lack of explicit docs about ORDER BY: `csearch` is `ORDER BY ts DESC` (newest definition of a literal comes back at top — exactly what "what is X?" wants), `vsearch` is `ORDER BY embedding <=> v` with no temporal axis (older generic hits can outrank newer specific ones for the same literal). The fix is to surface the ORDER BY contrast explicitly, name the anti-pattern with the failing query text, and add a third bullet to "vsearch blind spot" specifically for "latest state of X" queries on known literals. Pinning the rule both in SKILL.md (skill-side discipline) and README.md (reader's first impression) closes the prose-only gap without changing any binary behavior.

- 2026-05-15 v1.16.0 **csearch level-2 drill-down — `--full` + `--with-id`.** Adds two flags to `crs csearch` for cases where the default ~180-char snippet doesn't hold what you need: `--full` skips snippet truncation (newlines/tabs still flattened to spaces for single-line output), `--with-id` prefixes each hit with `id=<rowid> sid=<session_id[..8]>` so the caller can pivot to `SELECT content FROM msg WHERE id = N` (or `image_ocr WHERE id = N`) without grep round-trips. Motivation: long tool_result rows / OCR'd screenshots / error-log captures often have the matched keyword buried mid-row past the snippet cap — previously the only fix was extending the CLI (per Critical guidance #7) or going via JSONL, which only works for files within `cleanupPeriodDays` (default 30). Implementation touches both backends: sqlite SELECT now pulls `m.rowid, m.session_id` and does truncation in Rust (was `substr(...,1,180)` in SQL); PG `PgRow` struct gains `id: Option<i64>` field, `pg_fts` / `pg_vec` CTEs propagate id from `msg` and `image_ocr` tables (NULL-safe for image_ocr rows where id refers to the OCR table, not msg), `rows_to_json` / `rows_from_json` round-trip the new field through the pgsearchd daemon JSON protocol — so daemon restart is required after upgrade (`launchctl kickstart -k gui/$(id -u)/com.jrjohn.pgsearchd`). `cmd_csearch` PG branch keeps `fmt_pg_row` unchanged for the default path, falls into an inline format block only when `--full` or `--with-id` is set. `fmt_pg_row` itself untouched — vsearch / pgsearch CLI surfaces unaffected. No CLAUDE.md / preflight hook changes; csearch remains the only sanctioned content-search interface. Closes the longest-standing Windows gap. `archive-preflight.ps1` lifted from v1.9.0 era (4 rules, no TTL) to full v1.13 behavior: hard-deny `sqlite3 SEARCH` (LIKE / MATCH / msg_fts / GLOB) regardless of sentinel, 30-min sentinel TTL via `LastWriteTime` vs `[DateTime]::Now`, SSH log-investigation rule (`ssh ... grep|tail|cat ... /var/log/*`), local log grep rule, `git log --grep / -S` rule. New `auto-osearch-on-prompt.ps1` UserPromptSubmit hook — pattern-matches identity/history/status/question keywords (`.NN`, `工號`, `是誰`, `上次`, `修了嗎`, `為什麼`, etc.), runs `crs.exe vsearch` cross-project, injects top 8 hits as `additionalContext`, pre-sets the preflight sentinel. Archive-only (no luminous bundling — separate concerns ship separate hooks). `install.ps1` step 7c registers the new UserPromptSubmit hook idempotently with the same hash-based "preserve user customization" guard as bash installer. PG-backend daemon (`pgsearchd`) remains unix-socket-only — Windows PG users pay ~700ms TLS handshake per query (pure OS limitation). **Untested on Windows by the author** (no Windows daily-driver); verify by re-running `install.ps1` + exercising each rule manually. Cross-platform parity score 7→8.

- 2026-05-14 v1.13.3 **pg_vec HNSW plan fix (vsearch 9–13s → 1.1s).** v1.13.2's `role IN ('user','assistant')` inline `WHERE` matched ~71% of rows; planner dropped HNSW use, went Seq Scan + sort over 98k rows = 6.275s server-side. Fix: `MATERIALIZED` HNSW-first CTE — HNSW returns ~40 candidates, role-filter on small set, then `DISTINCT ON (content) ORDER BY content, dist` for dedup. Also raises `hnsw.ef_search = max(over_fetch, 100)` so the index walk actually surfaces enough candidates. Server-side 210ms; e2e ~1.1s (was 9–13s).

- 2026-05-14 v1.13.2 **pg_fts / pg_vec role filter + content dedup.** Auto-vsearch hook wasted token slots on (a) `tool_use`/`tool_result` rows (role not in user/assistant), (b) duplicate content. Fix at SQL: pg_vec adds `WHERE role IN ('user','assistant')` + `ROW_NUMBER() OVER (PARTITION BY content)` dedup with over-fetch; pg_fts adds same role filter + `DISTINCT ON (content)` inside the MATERIALIZED hits CTE. (v1.13.2 inadvertently killed HNSW use — corrected in v1.13.3.)

- 2026-05-14 v1.13.1 **pg_fts MATERIALIZED CTE — force GIN scan.** csearch pg_fts hit 432ms server-side because planner picked B-tree `msg_ts_idx` backward scan + per-row tsvector filter instead of the GIN index. `MATERIALIZED` CTE forces GIN evaluation first, then sort the small hit set by ts. Server-side 432ms → 6ms (72×).

- 2026-05-14 v1.13.0 **PG backend behind Cargo feature flag + credential scrub + pgsearchd plist template.** The 2026-05-14 PG migration (v1.12.0) shipped with `csearch / vsearch / vsearch-since / build / embed-missing` hard-coded to PG and `PG_HOST/USER/PASS/DB` as `const &str` literals in `src/main.rs`. That made the sqlite path unreachable and (worse) put the bluesea password into anyone's clone of the repo. v1.13 fixes both:
  - **Feature flag**: same `src/main.rs` builds either backend. `cargo build --release` → sqlite-only (Pgsearch / Pgsearchd subcommands hidden, postgres deps not compiled). `cargo build --release --features pg-backend` → PG-routed (csearch/vsearch dispatch through `pg_search_dispatch`, Pgsearch / Pgsearchd subcommands appear, daemon helper compiled). Pgsearchd is additionally `#[cfg(unix)]` (Windows has no unix sockets — falls back to direct connect on every query).
  - **Credentials → env vars**: `CRS_PG_URL` (full libpq string) OR `CRS_PG_HOST/PORT/USER/PASSWORD/DB` (component-wise; PASSWORD required, others default to `localhost/5432/archive/archive_main`). `pg_config_url()` reads at runtime. `crs --features pg-backend` refuses to start without `CRS_PG_PASSWORD` (clear error pointing at pg-backend.md).
  - **Cargo.toml**: `postgres / postgres-native-tls / native-tls / r2d2 / r2d2_postgres` are `optional = true`; `[features] pg-backend = ["dep:postgres", ...]`. Default build doesn't even download these from crates.io.
  - **`install.sh --with-pg`** flag: passes `--features pg-backend` to cargo, additionally writes `~/Library/LaunchAgents/com.<USER>.pgsearchd.plist` from the new `scripts/pgsearchd.plist.template` (`KeepAlive` + `EnvironmentVariables` for CRS_PG_*). Skips first-ingest if `CRS_PG_PASSWORD` not set in env. Idempotent. Linux: prints systemd-user-unit guidance.
  - **`crs doctor`** gains a `[pg-backend]` section when feature is enabled — checks env vars, runs `SELECT 1`, reports `msg` row count, looks for the `pgsearchd.sock`. Cleaner failure mode than mid-query crash.
  - **`gen-recent-context`** skip-guard: in pg-backend mode, queries PG for `MAX(ts)` instead of local sqlite (which is empty in PG mode). Falls back to pending-mtime-only guard if PG unreachable — avoids hanging the SessionStart hook on network blip.
  - **References**: `references/pg-backend.md` rewritten — section 1 ("Build crs for PG mode") now documents env vars + feature flag instead of "edit constants". Performance table refreshed with 2026-05-14 measurements (csearch warm 280ms / vsearch warm 380ms via daemon; +700ms TLS handshake direct). Daemon-vs-direct breakdown shown via `--json` output of `pgsearch`.
  - **Migration for existing PG users (jrjohn etc.)**: re-run `install.sh --with-pg`. Edit the new `~/Library/LaunchAgents/com.<USER>.pgsearchd.plist` to set CRS_PG_PASSWORD, then `launchctl unload && load`. Existing socket / pool / launchd label / data unchanged. After this, `unset` the old hardcoded source — repo now lives at v1.13 with no creds.

- 2026-05-11 v1.11.0 **Preflight hardening — forbid sqlite3 SEARCH + 30-min sentinel TTL.** Two independent fixes prompted by 2026-05-11 audit of post-compact behavior:
  - **`archive-preflight.sh` rule 2 hard-denies sqlite3 SEARCH against sessions.db** (`LIKE`, `MATCH`, `msg_fts`, `GLOB`) regardless of sentinel state. Motivation: post-compact incident where the model went straight to `sqlite3 ... LIKE '%X%'` for credential lookup instead of csearch. CLAUDE.md prose said "vsearch first" but the credential section's example literally used raw `sqlite3 LIKE` — that pattern survived compact as muscle memory. The fix moves the rule from prose to hook + rewrites all credential examples to use csearch. Metadata queries (COUNT / PRAGMA / .schema / msg_vec maintenance) remain allowed when sentinel valid — they're for backfill checks, not content search. The deny message points users at `csearch --limit N` and phrase/boolean syntax.
  - **Sentinel TTL 30 min** — the sentinel file (`/tmp/claude-archive-preflight-<sid>`) now expires 30 minutes after creation. `sentinel_valid()` helper checks mtime via `stat -f %m` (macOS) / `stat -c %Y` (Linux), removes stale sentinel automatically. Motivation: post-compact, the model loses procedural memory of having run vsearch but `session_id` (and thus the sentinel file) persists — without TTL, the hook would allow sqlite3 forever based on a vsearch from hours ago. `auto-osearch-on-prompt.sh` refreshes the sentinel on every prompt that matches archive-intent keywords, so active conversations rarely hit the TTL; only post-compact / long-idle gaps trigger the re-vsearch requirement.
  - CLAUDE.md credential section rewritten: 2-tier hierarchy (vsearch → csearch), removed all `sqlite3 LIKE` examples, added "禁用 raw sqlite3 搜尋" block listing the hard-denied patterns.
  - Windows `archive-preflight.ps1` not updated this release — Windows installs continue at v1.10.0 preflight behavior.

- 2026-05-06 v1.10.0 **Discipline layer expansion — log-dig blocking + UserPromptSubmit auto-vsearch + dedicated reference doc.** Builds on v1.9.0's preflight hook with three additions:
  - **`archive-preflight.sh` rules 5+6** — hook now denies `ssh ... grep|tail|cat ... /var/log/...` and local `grep|tail|cat ...log` until the sentinel exists. Motivation: 2026-04 incident where Claude SSHed 3× into a device to identify `.98` before being reminded archive had the answer (3 wasted round-trips). Same justification as v1.9.0's memory-grep blocking — investigative log digs duplicate prior session work; vsearch first costs ~500ms and often returns the answer verbatim.
  - **`auto-osearch-on-prompt.sh` (NEW UserPromptSubmit hook)** — proactive companion to the reactive preflight. Pattern-matches identity/history/status/question keywords (`.NN`, `工號`, `MAC`, `是誰`, `上次`, `修了嗎`, `為什麼`, etc.) in the user's prompt, runs `crs vsearch <prompt>` cross-project, injects top hits as `additionalContext`, and pre-sets the preflight sentinel. Common "who is .NN?" / "did we fix Y?" questions skip the preflight dance entirely — answer arrives pre-loaded in Claude's first turn. Designed to be archive-only (no bundled triggers from other skills); separate concerns ship separate hooks.
  - **`references/discipline-layer.md` (NEW reference doc)** — consolidates hook design rationale, sentinel mechanics, three-tier query hierarchy (vsearch default → csearch drill-down → memory grep forbidden), real-world incidents that drove each rule, performance notes, and composition rules for skills that want their own UserPromptSubmit hooks.
  - `install.sh` extended: step 6 hook copy now handles `auto-osearch-on-prompt.sh` with detection-and-skip for customized versions; step 8c registers the UserPromptSubmit hook in `~/.claude/settings.json` idempotently. Existing installs: re-run `install.sh` — preflight gets new rules 5+6, UserPromptSubmit hook installed and registered.
  - **Windows port pending** — `archive-preflight.ps1` keeps rules 1-4 (from v1.9.0); rules 5+6 PowerShell port and `auto-osearch-on-prompt.ps1` are TODO. Windows installs currently get partial discipline (preflight v1.9.0 behavior).
  - SKILL.md gets dedicated "Discipline layer (hooks)" section above Critical guidance; CLAUDE.md snippet rewritten with the 最高優先規則 prefix and three-tier hierarchy table.
- 2026-05-05 v1.9.0 **Preflight enforcement hook — memory grep + sqlite3 gating.** Adds a `PreToolUse` hook (`archive-preflight.sh` / `archive-preflight.ps1`) that mechanically enforces the vsearch-first preflight that has been documented since v1.6.2 but was prose-only and frequently skipped. The hook registers on **both `Bash` and `Read` matchers** in `~/.claude/settings.json` and applies three rules per session: (1) `vsearch` / `csearch` invocation creates a sentinel `/tmp/claude-archive-preflight-<session_id>` and is always allowed, (2) raw `sqlite3 ~/claude-archive/sessions.db ...` is denied until the sentinel exists, (3) **NEW: `grep`/`cat`/`head`/`tail`/`sed`/`awk` on `~/.claude/projects/*/memory/*.md` and `Read` on the same files are also denied until the sentinel exists** — `MEMORY.md` itself is exempted (auto-loaded by system). Motivation: 2026-05-05 audit found Claude grepping memory for a 6-person department roster, hitting only 2/6 because memory was a stale hand-curated subset; a `csearch` would have hit the full audit transcript with all 6. Codifying the rule in a hook prevents the antipattern at runtime, not just in docs. `install.sh` / `install.ps1` install + register the hook idempotently. Re-running the installer is safe.
- 2026-05-04 v1.8.0 **Operational visibility — `crs doctor` + `crs prune-vec` + installer prereq surfacing.** First batch from the 2026-05-04 audit (items 1, 2, 3, 6 of the install-hardening roadmap). `crs doctor` is a single-command health check spanning tooling / storage / DB consistency / schedule / hooks / Ollama, returning exit-code 0/1/2 (clean / warn / fail) for cron-friendly use. `crs prune-vec` drops orphaned `msg_vec` rowids left over after re-ingest cycles (complements v1.7.2's `INSERT OR REPLACE` — collisions are tolerated *and* cleanable). `install.sh` now surfaces optional `jq` / `sqlite3` status with exact install commands per OS before mid-run discovery; `install.ps1` downgrades `sqlite3.exe` from fatal abort to warning since `crs.exe` already bundles SQLite; `install-semantic.ps1` skips its row-count probe gracefully when `sqlite3.exe` is absent. README gains an "Operations — verify it's healthy" section that documents these workflows. Roadmap items 4, 5, 7-10 remain for later patch releases.
- 2026-05-04 v1.7.3 **Docs — vsearch sweet spot vs blind spot.** Added concrete usage guidance distilled from 2026-05-04 verification: vsearch is strong on technical-concept queries (terms cluster well in embedding space, e.g. "rowid 殘留 導致 INSERT 衝突" hits the actual collision discussion) but weak on time-relative ones ("today / 今天 / 昨天 / last Thursday") — the embedding weight goes to the generic time word, not the underlying topic. Time-bounded questions should use `csearch` + `WHERE date(ts) = ...` SQL filter instead, since FTS index is updated synchronously while embeddings backfill in batches up to 15 min behind. Updated `Daily usage patterns` to surface this trade-off and noted the embedding-lag caveat for current-session messages.
- 2026-05-04 v1.7.2 **Bug fix — `embed-missing` INSERT now uses `INSERT OR REPLACE`** (with explicit `DELETE` + `INSERT` fallback). After v1.7.1 fixed the pending-count bug, the actual INSERT step still hit `UNIQUE constraint failed on msg_vec primary key` for every rowid that was stale in `msg_vec` (i.e. `msg.rowid` was reused after a re-ingest, but `msg_vec` never dropped the old vector). The `LEFT JOIN msg_vec WHERE v.rowid IS NULL` predicate misses these because of how the `vec0` virtual table interacts with SQLite's NULL fill-in for outer joins — the planner returns "not in vec_vec" but the underlying storage still holds the rowid. Symptom: every fresh `embed-missing` run noisily failed on hundreds of newest rows (the vsearch tail you most want — today's conversations) while quietly succeeding on older gaps. Fix: use `INSERT OR REPLACE` so a colliding rowid is overwritten with the new embedding; fall back to explicit `DELETE` + `INSERT` if the storage rejects `OR REPLACE`. Existing installs: rebuild and re-run `embed-missing` — stale rows get refreshed in place, no manual prune needed.
- 2026-05-04 v1.7.1 **Bug fix — `embed-missing` skipped all new rows when `msg_vec` accumulated stale rowids**. `cmd_embed_missing` decided "nothing to embed" via `pending = COUNT(msg) - COUNT(msg_vec)`; once historical re-ingests / dedupes left orphan rowids in `msg_vec` (rows whose `msg.rowid` no longer exists), `done > total` made `pending ≤ 0` and the embed step short-circuited indefinitely. In practice this silently broke vsearch backfill for ≥6 days on at least one machine — `crs build` ran every 15 min, FTS index stayed current, but no new row ever reached `msg_vec`, so vsearch returned 4/28-and-older results forever. Fix: compute `pending` directly from `LEFT JOIN msg_vec WHERE v.rowid IS NULL` (the same predicate the actual embed query uses). Existing installs: rebuild with `cd scripts && ./install.sh` (or `cargo build --release` in `~/claude-archive/crs/`), then run `crs embed-missing` once to drain the accumulated backlog.
- 2026-04-29 v1.7.0 **Rust-only**: dropped Python entirely. `crs` is now the **base** install, no longer optional acceleration. `install.sh` / `install.ps1` build cargo and wire up launchd / Scheduled Task / SessionStart hook in one shot. Removed `build.py` / `embed.py` / `embed_parallel.py` / `vsearch.py` / `vsearch-since.py` / `csearch.py` and the bash `csearch` / `vsearch` wrappers. `install-semantic.*` no longer creates a Python venv — it just installs Ollama + bge-m3 and calls `crs embed-missing` for backfill. **Prerequisite changed**: now requires `cargo` (rustup) instead of `python3`. Migration on existing installs: rebuild via the new `install.sh`, which auto-rewires launchd plist + SessionStart hook.
- 2026-04-24 v1.0 initial setup (John Chang)
- 2026-04-27 v1.0.0 packaged as skill, with SQLite tuning (cache 512MB, mmap, temp_store=MEMORY)
- 2026-04-27 v1.1.0 optional semantic search: Ollama + sqlite-vec + nomic-embed-text + `vsearch`
- 2026-04-27 v1.2.0 native Windows support: csearch.ps1 / vsearch.ps1 / install.ps1 / install-semantic.ps1 / install-semantic-docker.ps1 + Scheduled Task instead of launchd
- 2026-04-28 v1.3.2 model upgrade: nomic-embed-text (768d) → **bge-m3 (1024d)**. Multilingual SOTA on MIRACL, native 8192-token context, strong Chinese. Adds `embed_parallel.py` for 4-5× faster initial backfill via ThreadPoolExecutor + OLLAMA_NUM_PARALLEL=4.
- 2026-04-29 v1.4.0 **Memory bridge**: `gen-recent-context.sh` + SessionStart hook + build.py refresh. Per-project `auto_recent.md` is auto-generated at every session start (containing pending + last 48h user prompts + assistant responses) and refreshed every 15 min by build.py — so Claude always has fresh per-project context in its Memory at session start. install-semantic.sh auto-registers the SessionStart hook via jq.
- 2026-04-29 v1.6.1 **vec0 statically linked**: switched from runtime `load_extension(vec0.dylib)` (which required the Python venv to be present) to the `sqlite-vec` crate, which bundles the C source statically. `crs` is now truly venv-free — `mv ~/claude-archive/.venv elsewhere` and vsearch still works. Binary 4.9 → 5.0 MB. FTS5 was already statically linked since v1.6.0 (rusqlite `bundled` feature compiles SQLite with `SQLITE_ENABLE_FTS5`).
- 2026-04-29 v1.6.0 **Optional Rust acceleration**: `crs` — single 4.9 MB binary that replaces every Python helper (build / embed_parallel / vsearch / vsearch-since / csearch / gen-recent-context). Bench (Apple M4): startup 80ms→<5ms (>16×), csearch 20ms→<5ms (>4×), gen-recent SKIP 10ms→<5ms (~3-5×), build steady-state 20-100ms→<5ms (5-20×). The Ollama-bound paths (gen-recent regen, embed-missing) see modest 1.0-1.3× since the bottleneck is `bge-m3` inference, not the client. Real value isn't raw speed — it's no-venv deploy, single-file binary, dropping a Python dependency from the launchd plist. Opt-in via `install-rust-accel.sh` / `install-rust-accel.ps1` (needs rustup, ~2-5 min cargo build). Skill ships full Rust source in `scripts/crs/` (~720 LOC). Python scripts stay as fallback.
- 2026-04-29 v1.5.0 **Energy-aware auto_recent**:
  - **vsearch-on-pending replaces three-section dump.** Previous design dumped pending excerpt + 8 user prompts + 5 assistant replies (49 lines, often noisy). New design uses pending-list as a semantic query against last-48h `msg_vec` rows (KNN, cosine ≤ 0.65) and surfaces the top 6 hits actually related to open work. Pending itself is **not** duplicated (Claude reads `project_pending.md` from the MEMORY.md index when needed) — halves the auto-loaded token budget.
  - **Skip guard.** `gen-recent-context.sh` exits early when `pending_mtime ≤ auto_recent_mtime` AND `latest_msg_ts ≤ auto_recent_mtime`. Idle projects no longer trigger Ollama embed + KNN every 15 min. `FORCE_REGEN=1` overrides. Logs `[OK] / [SKIP] / [ERROR]` to `~/claude-archive/gen-recent-context.log`.
  - **embed.py / embed_parallel.py: newest-first ordering** (`ORDER BY rowid DESC`). During long initial backfills, fresh conversations become queryable immediately instead of waiting for the entire historical corpus to embed.
  - **vsearch-since.py** new helper: time-bounded (`--hours`) + cosine-cutoff (`--max-distance`) + length filter (`--min-len`/`--max-len`) — used by `gen-recent-context.sh`. Standalone-callable for any "what did I do recently about X?" query.
  - install-semantic.sh / install-semantic-docker.sh now copy `vsearch-since.py` and the docker variant also copies `gen-recent-context.sh`.
  - **Windows parity**: `gen-recent-context.ps1` ports the bash version (skip guard, vsearch-on-pending, log file). `install.ps1` now auto-registers the SessionStart hook in `%USERPROFILE%\.claude\settings.json` (replacing the previous WSL-only TODO). `install-semantic.ps1` / `install-semantic-docker.ps1` install `vsearch-since.py` + `gen-recent-context.ps1`. `build.py` picks `.ps1` via `powershell.exe` on Windows, `.sh` elsewhere.
