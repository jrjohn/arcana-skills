# claude-session-archive-skill

Cross-session full-text + semantic history of every Claude Code conversation, stored locally. Pair this with Memory for a complete recall stack:

- **Memory** = curated signal (identity / traps / invariants — small)
- **This archive** = verbatim log (every command + result, every chat — large, query on demand)

Backed by SQLite FTS5 (lexical) and optionally Ollama + sqlite-vec (semantic, **bge-m3** 1024-dim, multilingual SOTA). Single-machine mode: csearch ~6ms / vsearch ~300ms (embed-bound). Updates every 15 minutes via launchd / Task Scheduler / cron.

Deployment is **Rust (`crs`) — single ~5 MB self-contained binary** that bundles SQLite + FTS5 + sqlite-vec. No Python venv anywhere. Prerequisite: a `cargo` toolchain (rustup) on the install machine — the binary is then portable.

**Optional remote PG backend** (since v1.13): `cargo build --release --features pg-backend` (or `install.sh --with-pg`) re-routes csearch / vsearch / vsearch-since / build / embed-missing through a remote PostgreSQL 17 + pgvector instance. Adds `pgsearch` / `pgsearchd` subcommands; daemon holds an r2d2 connection pool over a unix socket so each query skips the ~700ms TLS handshake. Use this when you want the same archive across multiple machines. Performance trade-off: csearch ~315ms / vsearch ~1.1s end-to-end (WAN RTT-bound, not algorithm-bound — pure server query is ~6ms / ~200ms after v1.13.3's HNSW plan fix). Default sqlite build remains single-machine and 3-10× faster locally. See `references/pg-backend.md` for full setup.

**`osearch` — the default front door (PG-backend, since v1.25):** fuses lexical + semantic + a proposition-distilled "orient" layer via weighted Reciprocal Rank Fusion, so a single command serves NL questions, concept queries, and exact-entity lookups. `vsearch`/`csearch` remain as manual single-leg shortcuts. The orient layer is filled by a Mac-GPU distillation backfill (`crs distill-missing` / `distill-init`, `qwen2.5:7b`); GPU-only, so cloud/cron agents only query. See the `osearch` section below.

## What it gives you

### `osearch` — default front door (orient→recall→pin RRF fusion, PG-backend, v1.25+)
```bash
osearch '今天有人用 VPN 嗎?' network      # NL question → semantic answer leads
osearch '自動 VPN 黑名單機制' network       # concept → fused legs surface the right past report
osearch '品質法規部' network --with-id      # entity term → pin+recall agreement ranks top
```
Unions three legs over the same archive, fused by **weighted Reciprocal Rank Fusion**, and returns raw msg:
- **orient** — semantic KNN over a proposition-distilled side table (`msg_distilled`)
- **recall** — semantic KNN over raw `msg.embedding` (= `vsearch`)
- **pin** — FTS5/GIN lexical over raw `msg` + `msg_jieba` (= `csearch`)

Adaptive weighting: NL queries (have `?`/`？` or ≥12 chars) weight the semantic leg 2× so lexical stopword noise can't bury the answer; short exact-token/IP/hostname queries use equal weights so pin+recall agreement wins. **A blended front door, not a `csearch` superset** — for pure exact-lexical lookups use `csearch`. The orient layer is populated by a Mac-GPU distillation backfill (`crs distill-missing`, `qwen2.5:7b`); until coverage builds, osearch ≈ vsearch (RRF guarantees osearch ≥ vsearch regardless). sqlite-only backend: osearch does not exist as a subcommand at all (the orient leg reads `msg_distilled`, pg-only) — `vsearch` + `csearch` are the complete toolset there, not a shortcut around anything. The preflight hook scopes itself away from those databases (v1.29).

### `csearch` — FTS5 lexical (always available)
```bash
csearch ZyXEL                                 # cross-project keyword (full content per hit, v1.17+)
csearch '"auto-power-down"' network           # phrase, project-filtered
csearch 'Sophos AND SEDService' network       # boolean
csearch 'somnic*'                             # prefix
csearch --snippet '"<a-known-password>"' network      # 180-char short form (credential / many-hit scan), v1.17+
csearch --with-id '"<a-known-password>"'              # prefix hits with id=<rowid> sid=<8-char>, v1.16+
```

### `vsearch` — semantic (optional Step 2)
```bash
vsearch '上次廣播 deny log 怎麼解的'           # concept query, no exact keyword
vsearch '防火牆規則調整' network              # also matches "firewall policy"
vsearch 'wireless AP keeps dropping' network  # vague description still works
```

Inside Claude:
> User: "上週那個 FortiGate shaper 怎麼設的？"
> Claude: *(silently runs `vsearch '上週 FortiGate shaper 設定' network`, reads the actual session, reports back)*

### Preflight order — vsearch first for concept queries, csearch first for literals

Two-pronged routing rule, **not "vsearch always"** (that's a common misread):

**Use `vsearch` when** the user's recall query is paraphrased / fuzzy / cross-language:
- vsearch tolerates fuzzy phrasing — most "上次怎麼處理 X 的" recalls don't quote the exact original keyword
- `bge-m3` matches Chinese ↔ English concepts (e.g. `防火牆規則調整` → `firewall policy edit`) without a thesaurus
- A vsearch miss still surfaces nearby semantic neighbours, useful when fishing

**Use `csearch` first when** the query contains a specific literal — IP / hostname / file path / FTS5 boolean syntax / known key name / employee ID / device name:
- csearch is `ORDER BY ts DESC` — the **most recent** mention of that literal comes back at the top, which is almost always what you want for "what is X?" / "current status of X?" queries
- vsearch (pg-backend) is **hybrid** (RRF vec 0.7 + fts 0.3, since v1.19) — the fts arm helps surface a literal token, but it has **no clean temporal axis** and meta-phrasing still dilutes it, so for a precise literal csearch is still the right first call. (sqlite backend vsearch is pure cosine.) Whichever you use, **scan all returned rows — the answer is often rank 2-4, not 1.**
- IPs / paths with `.`, `/`, `:`, `-` must be FTS5 phrase-quoted: `csearch '"192.168.11.41"' network` (not `csearch 192.168.11.41`)

> ⚠️ **Anti-pattern observed in the wild (2026-05-18): `vsearch '<IP> 是哪台設備'`.** The "是哪台設備" meta words dilute the embedding away from the IP, returning generic device-list hits instead of the historical discussion of that specific IP. Cost the model 5+ unnecessary device-probe steps and produced the wrong identification. Fix: use `csearch '"<IP>"' [project]` for literal IP lookups — it's ts DESC, IP-exact, and returns the most recent definition first.

Pin this two-pronged rule in `~/.claude/CLAUDE.md` (see snippet in `SKILL.md`).

### Preflight enforcement (since v1.9.0, hardened in v1.11.0) — `archive-preflight.sh` hook

The installer registers a **`PreToolUse` hook** on `Bash` and `Read` that enforces the preflight rule mechanically. The hook lives at `~/.claude/hooks/archive-preflight.sh` (or `archive-preflight.ps1` on Windows). Two tiers of rule:

**Tier A — hard deny (sentinel irrelevant; since v1.11):**

| Action | Outcome |
|---|---|
| `sqlite3 ... sessions.db` with `LIKE` / `MATCH` / `msg_fts` / `GLOB` | ❌ **always denied** — use `csearch` (FTS5) instead. csearch returns ts + project + role + **full content per hit by default** (v1.17+); add `--snippet` for the 180-char short form and `--with-id` for level-2 drill-down to PG (v1.16+). |

**Tier B — sentinel-gated (any `vsearch`/`csearch` in last 30 min unlocks):**

| First action of the session | Outcome |
|---|---|
| `vsearch ...` or `csearch ...` | ✅ allowed → creates/refreshes sentinel `/tmp/claude-archive-preflight-<session_id>` (TTL 30 min) |
| `sqlite3 ... sessions.db` metadata (COUNT / PRAGMA / .schema / msg_vec) | ❌ denied — preflight discipline required even for maintenance |
| `grep / cat / head / tail / sed / awk` on `~/.claude/projects/*/memory/*.md` | ❌ denied — memory file is a stale index, not source of truth |
| `Read` tool on `~/.claude/projects/*/memory/*.md` | ❌ denied (same reason). `MEMORY.md` itself is exempted (auto-loaded by system). |
| `ssh ... grep|tail|cat ... /var/log/...` or local log grep | ❌ denied — investigative log digs duplicate prior session work |
| `git log --grep / -S` | ❌ denied — same logic |
| Anything else | ✅ allowed silently |

Once `vsearch`/`csearch` runs and sets the sentinel, Tier-B patterns unblock for 30 minutes. Every subsequent `vsearch`/`csearch` refreshes the TTL. After idle / compact gap (no archive query for >30 min), sentinel auto-expires and re-vsearch is required.

**Why hard-ban sqlite3 SEARCH (Tier A)?** csearch (FTS5) is strictly better for content lookup: faster than `LIKE`, supports phrase/boolean syntax, returns enough chars per hit to answer 99% of credential/history questions. Forcing csearch keeps archive-access discipline post-compact, where prose rules survive but procedural muscle memory doesn't. If csearch's defaults aren't enough for your case, extend its CLI (`scripts/crs/src/main.rs`) — don't bypass the hook.

**Why block memory grep too?** Memory files are hand-curated indexes — incomplete by design (only what someone bothered to write down). For "who is in dept X?", "what's .136 used for?", "where's password Y?" the canonical source is the archive (full conversation transcripts). Forcing `vsearch`/`csearch` first prevents the antipattern of grepping memory and silently missing 2/3 of the data that's actually in the archive.

**Why TTL (since v1.11)?** Post-compact, the model loses procedural memory of having run vsearch, but `session_id` (and thus the sentinel) persists. Without TTL, hooks would silently allow sqlite3 forever based on a vsearch from hours ago. 30-min TTL forces re-vsearch after any meaningful gap; `auto-osearch-on-prompt.sh` refreshes the sentinel on archive-intent prompts so active conversations rarely hit it.

The hook is registered idempotently — re-running `install.sh` is safe.

### `auto_recent.md` — Memory bridge (since v1.4.0)

Every session start, a hook regenerates `<project>/memory/auto_recent.md` with the last-48h messages most semantically related to the project's open `pending` items (KNN over `msg_vec`, cosine ≤ 0.65, top 6 hits). Claude sees it automatically — no `csearch` needed for "what was I doing yesterday?"

A skip-guard avoids regenerating when nothing changed (`pending_mtime ≤ auto_recent_mtime` AND `latest_msg_ts ≤ auto_recent_mtime`), so idle projects don't burn Ollama on every cron tick.

## Quick install

One installer per platform. Builds the Rust `crs` binary, wires up the 15-min ingest schedule, registers the SessionStart hook, runs the first ingest. Semantic search (Ollama + bge-m3) is a separate optional step.

Prerequisite (all platforms): **Rust toolchain** — `curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh`.

### macOS / Linux

```bash
cd scripts
./install.sh                         # default: sqlite backend
./install.sh --with-pg               # OPTIONAL: enable pg-backend feature + install pgsearchd plist
# Optional semantic search (sqlite mode):
./install-semantic.sh                # native Ollama
./install-semantic-docker.sh         # Docker variant
```

`install.sh` does: cargo build crs (`--features pg-backend` if `--with-pg`) → mkdirs → copy sqliterc / gen-recent-context.sh → symlink `~/bin/crs` → write launchd plist (macOS) or crontab entry (Linux) pointing to `crs build` → on macOS with `--with-pg`, also write `~/Library/LaunchAgents/com.<USER>.pgsearchd.plist` (KeepAlive r2d2 daemon) → register SessionStart hook (`crs gen-recent`) → install + register PreToolUse `archive-preflight.sh` hook (Bash + Read) in `~/.claude/settings.json` → first ingest (skipped if `--with-pg` and `CRS_PG_PASSWORD` not yet set in env).

### Windows (PowerShell)

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned   # one-time

cd scripts
.\install.ps1
# Optional semantic search:
.\install-semantic.ps1          # OllamaSetup.exe
.\install-semantic-docker.ps1   # Docker Desktop variant
```

`install.ps1` does: cargo build crs.exe → mkdirs → copy sqliterc / csearch.ps1 / vsearch.ps1 / gen-recent-context.ps1 → register Scheduled Task `ClaudeArchiveIngest` (15 min, runs `crs.exe build`) → register SessionStart hook (`crs.exe gen-recent`) → install + register PreToolUse `archive-preflight.ps1` hook (Bash + Read) in `%USERPROFILE%\.claude\settings.json` → first ingest.

### Cloud / containerized agent (Docker) — v1.18+

For an unattended Claude CLI in a container (e.g. self-hosted VPS cron agent), with Ollama in a sibling container and shared PG used by other clients:

```bash
# Inside the container (rsync the skill in first if not bind-mounted):
cd /root/.claude/skills/claude-session-archive-skill/scripts
./install-container.sh                   # build + symlink + hooks + cron.d + doctor
# Then customize the agent CLAUDE.md template:
cp ../templates/CLAUDE.md.cloud-agent.template /root/.claude/CLAUDE.md
# (edit the {{PLACEHOLDERS}})
```

`install-container.sh` differs from `install.sh` in three ways:

- Uses `/etc/cron.d/crs-build` (templated from `templates/crs-build.cron`) instead of launchd / systemd timer
- **Skips** pgsearchd daemon — direct PG connection over Docker network is already sub-10ms LAN; daemon adds complexity without speedup
- Idempotently merges hooks into existing `settings.json` via `jq` (preserves user-added hooks)

Requires `OLLAMA_HOST` (e.g. `http://ollama:11434`) and `CRS_PG_URL` in container env — typically baked into `docker-compose.yml`'s `environment:` block. v1.17.1+ `crs` honors `OLLAMA_HOST`; earlier versions had the URL hardcoded to localhost.

Full walkthrough (architecture diff, 8 real-world gotchas, cross-machine archive design notes) → `references/cloud-deployment.md`. Generalized CLAUDE.md template (agent identity / hard constraints / sub-agent rules / project-filter discipline / 4-phase SOP / over-engineering anti-patterns) → `templates/CLAUDE.md.cloud-agent.template`.

### Then (all platforms)

Paste the snippet from `SKILL.md` into `~/.claude/CLAUDE.md` (or `%USERPROFILE%\.claude\CLAUDE.md` on Windows) so future Claude sessions know to query the DB.

For step-by-step details and verification: `references/installation-guide.md`.

## Optional: semantic search (`vsearch`)

Adds concept / cross-language / synonym matching on top of `csearch`. Downloads Ollama + `bge-m3` (~1.3 GB) and runs a parallel backfill (8 workers, 4-5× faster than serial; ~1 hr native / ~3-5 hr Docker for 100k rows on Apple Silicon). Newest rows embed first so fresh conversations are queryable immediately.

```bash
# macOS / Linux
./scripts/install-semantic.sh           # native Ollama
./scripts/install-semantic-docker.sh    # Docker variant
```

```powershell
# Windows
.\scripts\install-semantic.ps1          # native Ollama (downloads OllamaSetup.exe)
.\scripts\install-semantic-docker.ps1   # Docker Desktop variant
```

After install, `crs vsearch` (or `vsearch.ps1` on Windows) works against the populated `msg_vec` table. See `references/semantic-search.md` for trade-offs.

## Image OCR — searchable screenshots (since v1.15, PG-backend)

Pre-v1.15, image content blocks pasted into Claude Code were stored as 4 KB-truncated opaque JSON in `msg.content` — so verbatim text visible only in a screenshot was lost to `csearch` / `vsearch`. After v1.15 the ingest replaces image blocks with `[IMG:<sha256>]` sentinels, and an OCR pass writes recognized text into two new tables:

- `image_ocr_cache(sha256 PK, ocr_text, engine, ...)` — global, SHA256-keyed, **dedup across machines**
- `image_ocr(session_id, parent_seq, image_index, sha256, content tsv + vector)` — per-message OCR rows, joined into `csearch` / `vsearch` via `UNION ALL`

OCR engine is OS-native + free per platform:

| OS | Engine | Multi-language? |
|---|---|---|
| macOS | `VNRecognizeTextRequest` (Apple Vision) | zh-Hant + en, auto |
| Windows | `Windows.Media.Ocr` (built into Win10+) | system display languages |
| Linux | `tesseract chi_tra+eng` | `apt install tesseract-ocr-chi-tra` |

`install.sh` / `install.ps1` (with `--with-pg` on macOS/Linux) build the OCR helper, apply `sql/image_ocr.sql` schema migration via `psql`, and the existing 15-min `crs build` cron picks up OCR work automatically at its tail (calls `cmd_ocr_missing` after `cmd_embed_missing`). Cross-machine dedup means the same screenshot pasted on Mac + Windows is OCR'd once, then reused.

Both `vsearch` and `csearch` include `image_ocr` results by default, tagged `role=image_ocr` in output. `vsearch` applies a mild rank de-emphasis (cosine distance × 1.10) so UI-screenshot noise like `Submit / Cancel` doesn't crowd out narrative msg rows, while still letting data-heavy screenshots surface when their raw similarity is competitive. Opt out per-query with `--no-img`:

```bash
csearch '"PRXWN"' network          # finds Dell part numbers visible ONLY in screenshots
vsearch '部門名單' network --no-img # skip image_ocr — only real conversations
crs ocr-missing                    # one-shot OCR pass (also runs at tail of crs build)
```

Image bytes are also persisted content-addressed at `~/claude-archive/images/<sha[..2]>/<sha>.<ext>` (naturally deduplicated) for re-OCR / audit. See `SKILL.md` for the v1.15 section with verification commands.

## Operations — verify it's healthy

After install (or whenever vsearch / auto_recent feels stale), run:

```bash
crs doctor
```

What it checks (each line is `✓ OK`, `⚠ warn`, or `✗ fail`):

- **tooling** — `cargo` (required to rebuild), `sqlite3` + `jq` (optional)
- **storage** — archive dir exists, DB file exists + size, perms (`0600` on Unix)
- **database** — `msg` row count, `msg_vec` row count, **embed backlog** (rows in `msg` not yet in `msg_vec`), **stale rowids** (rows in `msg_vec` whose `msg.rowid` no longer exists), latest `msg.ts`
- **schedule** — launchd plist loaded (macOS) / cron entry present (Linux) / Scheduled Task registered (Windows)
- **hooks** — SessionStart hook for `crs gen-recent` in `~/.claude/settings.json`
- **ollama** — daemon reachable at `localhost:11434`, `bge-m3` model pulled

Exit code: `0` clean / `1` warnings / `2` failures — usable in cron / CI.

If `doctor` reports stale rowids:

```bash
crs prune-vec --dry-run    # preview count
crs prune-vec              # actually drop them
```

This drops `msg_vec` rows whose `msg.rowid` no longer exists (left over from re-ingest cycles where `msg.rowid` was reused). Cosmetic — vsearch already works thanks to v1.7.2's `INSERT OR REPLACE` — but keeps DB lean and `msg`/`msg_vec` counts close.

If `doctor` reports an embed backlog:

```bash
crs embed-missing          # parallel backfill, newest-first
```

Pair the two for a full reset:

```bash
crs prune-vec && crs embed-missing && crs doctor
```

## Architecture scorecard (v1.13.3, 2026-05-14)

Honest read on where the design wins and where it doesn't. Personal-grade tool — graded against the bar of "daily driver for a single power user", not production multi-tenant infra.

| Dimension | Score | Why |
|---|---|---|
| Search correctness (recall) | **9 / 10** | `bge-m3` 1024-dim multilingual, GIN + HNSW indexes both index-hit (after v1.13.3 plan fix). Role-filter + content-dedup at SQL layer (v1.13.2) drops ~30% noise rows. False positives rare. |
| Latency — sqlite mode | **9 / 10** | csearch ~6 ms, vsearch ~300 ms (embed dominates; Mac M4 + Metal bge-m3 ~110 ms). No network, no TLS. |
| Latency — PG mode | **6 / 10** | csearch ~315 ms / vsearch ~1.1 s end-to-end. Pure server query ~6 ms / ~200 ms — the rest is WAN RTT Mac↔VPS. Floor is geographic, not algorithmic. |
| Ops complexity — sqlite | **9 / 10** | One binary + cron + Ollama. `install.sh && forget`. No moving parts. |
| Ops complexity — PG | **5 / 10** | Container + TLS cert + Let's Encrypt renewal hook + password rotation + pgsearchd daemon + monitoring. Real maintenance surface. |
| Cross-platform parity | **8 / 10** | macOS / Linux / Windows installers all exist. v1.14 brings preflight + auto-vsearch hook to Windows parity (7 rules + 30-min sentinel TTL + PS UserPromptSubmit hook). Remaining gap: pgsearchd is unix-socket-only (Windows PG falls back to per-query connect, ~700ms TLS handshake each call — pure OS limitation, no fix in scope). |
| Cross-machine recall | **7 / 10** | PG mode solves it (every machine queries same archive); sqlite mode is strictly single-machine. No export / import / sync tool — you're either all-in on PG or you re-ingest per machine. |
| Discipline enforcement | **9 / 10** | 3-layer hook stack: preflight (`PreToolUse` Bash+Read), auto-vsearch (`UserPromptSubmit`), sentinel TTL 30 min. Survives `/compact` — prose memory loss doesn't bypass mechanical rules. |
| Failure visibility | **7 / 10** | `crs doctor` catches storage / embed lag / hook registration / Ollama health. Doesn't catch: duplicate hook registration (just hit 2026-05-14), pgsearchd daemon crashed-then-respawning-loop, embedding-cache miss patterns. |
| Security at rest | **4 / 10** | `chmod 600` only. Full credentials / tokens / private chat captured verbatim. Disk theft = full exposure. No encryption, no key rotation, no redaction layer. |
| Discoverability (docs) | **6 / 10** | README + SKILL.md combined ~800 lines. Runbook is complete but heavy to skim; new readers struggle to find "the 30-second pitch" amid the changelog. |
| **Overall (personal-grade)** | **~7.5 / 10** | Solid daily driver. Not production-grade — no encryption, no backup automation, no alerting. The single-user trust model is load-bearing. |

## Trade-offs (pros / cons, v1.13.3)

Honest evaluation as of 2026-05-14. Use this to decide whether the operational cost matches your recall needs.

### Pros

1. **Zero-maintenance background ingest.** launchd / Task Scheduler / cron every 15 min — no user friction once installed.
2. **Single Rust binary (~5 MB)** — bundles SQLite + FTS5 + sqlite-vec. No Python venv, no `pip install`. `cargo build` once on each new machine, then portable.
3. **Two interchangeable backends, one source.** Cargo feature flag (`--features pg-backend`) toggles sqlite (default, fast local) vs PostgreSQL+pgvector (cross-machine). No code fork, no second binary.
4. **Three-layer discipline enforcement** that survives `/compact`: preflight hook (denies raw sqlite3 SEARCH + memory grep), auto-vsearch hook (proactive injection), sentinel TTL (forces re-vsearch after idle gap). Codified in hooks, not just prose.
5. **Newest-first embed ordering.** Today's conversations become vsearchable in minutes, not hours, during long backfills.
6. **Cross-language matching.** `bge-m3` (1024-dim multilingual SOTA) — `防火牆規則調整` matches `firewall policy edit` without a thesaurus.
7. **Idempotent installer.** Re-running rebuilds + re-wires hooks safely; no "uninstall first" dance.
8. **PG mode has a persistent daemon** (`pgsearchd`, r2d2 over unix socket) — every query skips the ~700 ms TLS handshake. Saves Mac↔VPS handshake on every csearch / vsearch.
9. **`crs doctor` catches the common silent failures** (embed lag, stale rowids, missing schedule, Ollama down, dead pgsearchd socket). Exit code 0/1/2 for cron-friendly CI.
10. **SQL-level dedup + role filter** (v1.13.2 / v1.13.3) cuts ~30 % of noise rows from auto-vsearch hook output. HNSW plan now actually hit, not Seq Scan.

### Cons

1. **PG-mode latency floor is geographic.** vsearch e2e ~1.1 s is dominated by WAN RTT Mac↔VPS, not algorithm. Sub-second only achievable by deploying pgsearchd on the same LAN as PG, or running sqlite locally.
2. **No encryption at rest.** DB captures every tool output verbatim — passwords, API tokens, IPs, MACs, private conversation. Protection is `chmod 600` only. Loss / theft of the disk is a credential-disclosure event.
3. **Monotonic disk growth.** Stated invariant: never delete old rows. 100 k rows ≈ 731 MB. No retention policy, even opt-in.
4. **Embedding lag.** `vsearch` needs an ingest tick (≤ 15 min) to include the *current* session's messages. `csearch` (FTS) is updated synchronously.
5. **Ollama is a single point of failure** for vsearch / auto_recent / auto-vsearch hook. Daemon down → semantic stack stalls. No alert path. (FTS / csearch keep working.)
6. **No backup automation.** Sqlite mode: `cp sessions.db` is the entire "backup tool". PG mode: `pg_dump` cron is not part of the installer — you have to wire it manually.
7. **Auto-vsearch hook regex is too broad.** Trigger set includes generic interrogatives (`怎麼`, `為什麼`, `請問`, `可以嗎`, `能不能`) → ~80 % of prompts fire vsearch. Cheap (~1.1 s) but not free. Plan to tighten.
8. **Windows PG mode pays per-query TLS handshake.** `pgsearchd` daemon is unix-socket-only; Windows PG users skip the daemon and pay ~700 ms TLS handshake on every csearch / vsearch. Pure OS limitation (no Windows unix-domain-socket support in the `postgres` Rust crate path we use). All other v1.14 discipline-layer features (preflight rules, auto-vsearch hook, sentinel TTL) are at full parity.
9. **`pgsearchd` resets HNSW `ef_search` per query** (via `SET hnsw.ef_search = N`). Plain `SET` (not `SET LOCAL`) means the value persists on the pooled connection — currently fine since every vsearch resets to the same value, but a future query type that needs a different `ef_search` would conflict.
10. **First-time backfill is long and quiet.** 100 k rows × ~9-12 emb/sec ≈ 2-3 hr on Apple Silicon (Metal); 3-5× slower in Docker. No progress notification surfaces — user sees `backfill.log` only if they look.
11. **No cross-machine sync for sqlite mode.** No `crs export` / `import` / `sync`. Switching machines = re-ingest from scratch, or migrate to PG.
12. **Trigger regex catches the hook duplicate-registration risk.** Same hook can be registered twice in `settings.json` (one with `~/...` and one with `/Users/.../`); `crs doctor` doesn't currently flag this. Hit 2026-05-14 — manual fix.

## Remaining roadmap

Most of the 2026-05-04 v1.7.3 audit roadmap shipped in v1.8.0–v1.13.0. What's still open:

| # | Item | Impact | Effort |
|---|---|---|---|
| 1 | **Encrypt-at-rest option** — `sqlite-cipher` or PG TDE. Make this opt-in via `install.sh --encrypted`; key in macOS Keychain / Windows DPAPI / Linux secret-service. | High (security) | Large |
| 2 | **`uninstall.sh` / `uninstall.ps1`** — tear down launchd / Task / hook / symlink / pgsearchd plist. | Medium | Medium |
| 3 | **`pg_dump` cron in installer** (PG mode) — daily backup to local file or S3, with rotation. | Medium | Small |
| 4 | **`crs doctor`: duplicate hook detection** — scan `settings.json` for repeated hook commands. | Medium (UX) | Small |
| 5 | **Tighten `ARCHIVE_TRIGGER` regex** in `auto-osearch-on-prompt.sh` — strip generic interrogatives, keep only history-intent keywords. | Medium (cost) | Small |
| ~~6~~ | ~~Windows preflight + auto-vsearch parity~~ — **shipped in v1.14.0** | ✓ | — |
| 7 | **Optional: `pgsearchd` deployment on VPS** + thin RPC client on Mac. Cuts vsearch e2e ~1.1 s → ~400 ms (saves WAN RTT). | Medium | Medium |
| 8 | **Linux systemd-timer alternative** to cron (parity with launchd). | Low | Medium |
| 9 | **Docker semantic variant healthcheck wait** — poll `:11434` before kicking off backfill. | Low | Small |
| 10 | **Unfreeze `OLLAMA_VER`** in `install-semantic.sh` — fetch latest release tag at install time. | Low | Small |

## What's new

### v1.36.0 — osearch's word leg and dates actually work (PG backend)

Found by replaying one day of real searches (6 manual + 21 automatic):

- **The pin (word) leg returned 0 rows on all six questions.** It required every word of
  the question in one message. When strict matching finds fewer than 5 rows it now keeps
  the rare words (rarity from PG's own column statistics) and ranks rows by how many they
  contain. `CRS_PIN_STRICT=1` is the control arm.
- **"昨天 …" searched all time.** The date was parsed and printed but never sent to
  `pgsearchd`. It is now, in the asker's time zone; "12月" asked in January means last
  year; an empty range falls back to all dates and says so.
- **`csearch 'a OR b'` returned nothing.** AND / OR / NOT / parentheses are now operators.
- **Background-task notices no longer trigger a lookup** (13 of the 21, none useful).
- Chinese `csearch` is about 3x faster: parallel workers cost ~1.2s each to start on
  a database with pg_jieba, for lookups that take milliseconds.
- **Smaller vector index, used when present.** `msg_emb_dedup_idx` / `msg_distilled_dedup_idx`
  (`halfvec`, at most 10 copies of one text, about a third of the size) keep the graph in
  memory as the archive grows. Identical texts had cut parts of the old graph off.
  Build steps in references/pg-backend.md; instances without them keep the old plan.
- `importance-backfill` and `distill-init` look before running DDL. `IF NOT EXISTS` locks
  the table even when there is nothing to do, every 15 minutes.
- `hnsw.ef_search` is capped at pgvector's limit of 1000; asking for 1800 failed silently.

37 labelled incidents, k=10: success 0.838 → 0.838, MRR 0.593 → 0.622.
Dated questions: 6.1s → 2.9s on average.
Restart `pgsearchd` after upgrading: an old daemon ignores the date.

### v1.35.0 — every uploaded row records which Claude account sent it

`msg` gains `claude_email` and `claude_org`, read from the uploader's `~/.claude.json`
and passed as connect-time settings that the column defaults pick up — so the three
INSERT paths needed no change, and an instance without the columns is unaffected.
Lets an operator match the archive against Claude's own per-session telemetry
(OpenTelemetry `session.id` + `user.email`) to find sessions that were never uploaded.
Self-reported by the client: for lookup, not proof. Schema steps in references/pg-backend.md.

### v1.34.2 — Windows sync works on per-employee instances, and the Windows build compiles again

- **`crs build` on Windows no longer issues `CREATE TABLE` when `ingest_state` already exists.** Postgres checks the schema CREATE privilege before it evaluates `IF NOT EXISTS`, so on an instance where employee roles have INSERT/UPDATE on `ingest_state` but no CREATE on `public` (by design), every Windows sync failed with `permission denied for schema public` while the same account synced fine from a Mac — the unix path never issued that DDL. Reproduced and verified on the real instance under a role with the same grants.
- **The Windows target compiled on no recent commit**: `rows_to_json` was gated to unix but called from shared code. Now built and checked with `--target x86_64-pc-windows-gnu`.

### v1.34.1 — embedding can no longer stall on its own backlog

- **`embed-missing` works in pages of 200, writes each page before reading the next, and stops at a time budget** (`CRS_EMBED_CHUNK`, `CRS_EMBED_BUDGET_SECS`, default 1500s). It used to select every pending row with its content in one query, embed them all, then write. Once the backlog passed ~50K rows the select exceeded the 30s statement timeout and the step was skipped; when it did succeed, hours of work ran before the first write and the 45-min build watchdog killed it with nothing saved. Found 2026-11-17 with 57,977 rows (two-thirds of ten days' messages) invisible to meaning search and the count unchanged across two runs. Pages are keyset (`id` below the last page) so a row that fails to embed is not re-selected forever.

### v1.34.0 — new rows with the 7B model, the backlog with 3B

- **The distill loop can alternate two models** (`CRS_DISTILL_SMALL_MODEL=qwen2.5:3b`): one batch of rows from the last `CRS_DISTILL_SPLIT_DAYS` days (default 14) with the main model, then one batch of older rows with the small one. On the Mac mini M4 the 7B model only just kept pace with new rows (~5,300/day vs ~4,800 arriving), so a 42K backlog would never clear. Measured on 100 real messages: 3B is ~3x faster (8.9s vs 26.8s) but less faithful (similarity to the source 0.833 vs 0.886, identifiers copied 84% vs 88%), so it only gets rows search mostly reaches through episodes and raw text. `distill_model` records which model wrote each row. Qwen3 4B (2507) and Qwen3.5 4B were tested too and rejected: no faster than 7B on this machine (40.6s, 28.1s), and Qwen3 4B copied the prompt's rules into 14% of its output.

### v1.33.2 — distillations are stored in Traditional Chinese

- **Simplified characters in distill output are converted to Traditional before storing** (`zhconv`, character level only — `这→這`, never a regional word swap like `内存→記憶體`; ASCII such as IPs, paths and code is untouched). Qwen is trained mostly on Simplified text: of 2,000 recent distillations of all-Traditional messages, 43 (2.2%) came back with Simplified characters mixed in, which a Traditional query cannot match.

### v1.33.1 — a row the database refuses no longer loops forever

- **Distill strips NUL before writing, and a refused insert now counts toward the 3-strike rule.** Three rows whose conversations were *about* the `\u0000` escape made the model emit that escape; serde decoded it into a real NUL, and Postgres `text` rejects NUL. The insert failed, but a failed insert was neither stored nor counted, so each row was regenerated on every batch since 2026-09-25 — ~650 times each, about 7% of the GPU. `pg_text()` now cleans model output at the source (distill and episodes), and database-reported insert errors go through the same `record_row_failure()` as timeouts (a dropped connection still does not count). The log now prints the server's message instead of a bare `db error`.

### v1.33.0 — episode layer (events, not facts) + a measured distill filter

- **Episodes: one row per EVENT, read across the whole conversation.** A distilled row is one message's facts, so it cannot know how a story ended — scored 5/10 on 2026-10-27: good identifiers, no outcomes, and both real uses of the archive that month (an experience map, a network handover document) skipped it and went back to the raw transcript. `crs episode-missing` sends each quiet session's prose (user + assistant text; tool rows and harness notices left out) to `claude -p` and stores `symptom → root_cause → fix → outcome → lesson` in `msg_episode`, with `seq_from/seq_to` back into the transcript. Claude rather than the local 7B model because reading the whole conversation is the point. Every quote is checked against the transcript (`verified` = exact / partial / missing; punctuation-insensitive, because Claude turns `（，` into `(,` — a whitespace-only compare scored 6 of 17 genuine quotes "missing"); first real run: 25 of 29 exact. Secrets are masked before anything is written (`CRS_PG_PASSWORD`, `~/.config/crs/secret-literals.txt`, token shapes). Runs nightly at 02:30 from `scripts/episode-nightly.sh` (launchd `crs-episode`), 30 sessions a night, newest first, 90 days back, resumable per session via `episode_state`.
- **osearch has a fourth leg.** Episodes are found by meaning and by words and shown as a card first: `🧭 [事件] <標題> — 真因:… / 修法:… / 結局:…`. `CRS_NO_EPISODE=1` turns it off for comparison.
- **Distill skips harness notices and one-liners — and keeps tool rows, by measurement.** 71% of distill work is tool calls and tool output, so dropping them looked free. `osearch-eval` now has a control arm (`CRS_ORIENT_NO_TOOLS=1|results`) and an incident question set (37 symptoms whose answer is the session where it happened; built from the operator's own sessions, so it is kept outside the repo — e.g. `~/claude-archive/eval/incident-queryset.json`, format `{"nl","category","gt_sessions":[…]}`). Recall@15, keep / no tool output / no tool rows: incident 0.838 / 0.865 / 0.838, keyword set 0.251 / 0.220 / 0.202. Both cuts break the 2-point gate on the keyword set, so the shipped rule only drops harness notices and rows under 80 characters: queue 70,203 → 57,801 (-18%), no search change.
- **Merged PR #107** (poison rows: 120s timeout, 3 strikes then tombstone), which the Mac mini had already been running.

### v1.32.0 — workers that survive stalls, enrichment only for searchable rows, re-runnable install.sh

- **Watchdogs on both background workers.** The Mac mini distill loop and the Mac's 15-minute `crs build` each run on a synchronous PG client, which on macOS has no read timeout: a stalled or half-open connection means waiting for hours (measured: worker idle ~60% of the time; one build stuck 4h40m at 0% CPU). Each run is now wrapped in a perl-alarm watchdog (`CRS_DISTILL_WATCHDOG`, default 1800s; `CRS_BUILD_WATCHDOG`, default 2700s). The distill log now timestamps every batch, shows `err=` lines instead of dropping them, and no longer treats "182100 pending" as "0 pending".
- **`crs build` resumes a growing session file instead of re-sending all of it.** Any mtime change used to re-read the file from line 0; for the active 110 MB / 39K-line session that was ~49 min of `ON CONFLICT` no-ops per pass — longer than the 45-min build watchdog, so every run was killed mid-file and the next started over. `ingest_state.lines` (written since v1.0, never read) is now the raw line to resume from, checkpointed with each 100-row batch, so a killed run picks up where it stopped. A half-written last line is re-read next run, and a file that shrank is re-read from 0. Values written by older versions are row counts, never past the true resume point, so the first run after upgrading may re-send a few lines but never skips one.
- **Embed and distill only touch rows search can return.** Search has always read `role IN ('user','assistant')`; enrichment read every role, spending ~64 GPU-hours distilling 16,473 unsearchable rows with 19,233 more queued. One `searchable_roles_sql!()` macro now feeds all seven selection queries. Empty distillations become tombstones so short-lived worker processes stop re-selecting them.
- **`install.sh` can be re-run safely.** The launchd plist no longer carries credentials (they live only in `~/.config/crs/env.sh`) and runs `crs-build-launcher`, now tracked in the repo. The new `scripts/install-launchd-schedule.sh` never overwrites env.sh, migrates real inline credentials instead of dropping them, leaves a current install untouched, and refuses to overwrite a plist it cannot parse. Covered by `scripts/test-install-launchd-schedule.sh` (33 checks, scratch HOME, fake launchctl).

### v1.31.0 — skills distributed through PG (`skill-publish` / `skill-sync`) + row importance in `osearch`

- **The problem this started from**: `inap-release-manager` held a complete `instructions.md` + `references/` — including a CR rule learned by getting it wrong once — but had **no `SKILL.md`**, and Claude Code only discovers skills through `SKILL.md`. It had never been loaded: directory present, content complete, nothing ever errored, and the same release work restarted from scratch each time. Retrieval was never at fault (`osearch 'iNAP Lab+ 變更報告'` returns the report as hit #1) — **the knowledge was simply invisible**. Distilling it would not have helped either: `DISTILL_PROMPT` explicitly says 不挑重點不省略長尾, so distillation is a *flattener*, not a prioritiser.
- **`crs skill-publish` / `skill-sync` / `skill-get` / `skill-list` / `skill-init`** — skills are authored in git and published into PG, so one correction reaches every machine instead of living in a single `~/.claude/skills` copy. **Two tables, because update rates differ ~280×**: `skill_registry.payload` = JSON `{path → text}` of the small knowledge (**38 KB** measured); `skill_asset` = one row per large/binary template (**15.8 MB** for the same skill), fetched only when a document is actually produced and **content-addressed** so a re-publish uploads **0 of 9 assets** (verified). Fixing one line of a rule therefore costs 38 KB, not 16 MB.
- **`bytea`, never Large Object** — `lo` carries its own ACL in `pg_largeobject_metadata`, which **RLS cannot see**. A multi-tenant (per-employee) deployment is built entirely on RLS, so an `lo` would be a hole in the wall the rest of that design depends on. `owner`/`visibility` columns ship from day one and a multi-tenant instance adds the policy without a schema change.
- **`skill-sync` writes to `~/.claude/skill-library/`, deliberately NOT `~/.claude/skills/`** — a synced skill must not silently rejoin the always-loaded description list (**14,528 chars for 35 skills** measured) that publishing to PG exists to relieve. That list is the real cost of "too many skills": not tokens, but descriptions competing until the right one stops standing out. sha256 is verified on every fetch, `..`/absolute paths are refused, and nothing is ever executed automatically.
- **`osearch` gains a 4th leg** over `skill_registry.description_embedding`, printing `📌 現成 SOP: <name>` above the rows when within distance **0.36** of the skill's description or of any phrase set with `crs skill-phrases <name> "<question>" …` (0.62 on descriptions alone until 2026-12-31, when it named the one published skill on nearly every query) — a pointer, not an action. Runs **concurrently** with the three row legs (it needs its own local embed; serially that was pure added latency on every prompt, under the hook's 12 s timeout). **Routing was measured before building it**: 11/12 realistic queries reach the right skill top-1 from description alone — the single miss was a skill whose entire description is the word "metadata", a content bug rather than a retrieval one.
- **`crs importance-backfill` + importance-weighted RRF** — `osearch` previously had no notion that one row matters more than another (the only weight was recall×2 for NL queries), so a throwaway `ls` and a finished change report competed on similarity alone. Rows now score 0–4 by deterministic string rules (document written / completion reported / standing decision) and `osearch` multiplies the fused score by `1 + 0.15·min(importance,4)`. **A re-rank only** — applied to rows the legs already returned, so a deliverable can rise above surrounding chatter but nothing unmatched is injected; worst case is a worse order, never a page of high-importance noise. Measured on 463 K rows: **2.26 %** of rows score >0, all 8 probe queries change their top-10, and "CR 文件更新規則" moves **#5 → #2**. `CRS_NO_IMPORTANCE=1` is the control arm — a boost you cannot switch off is a boost you cannot prove.
- **Scoring runs inside `crs build`**, like embedding, because a row enriched only by a command someone has to remember is a row that stays unenriched. Hooked at the dispatch layer: there are four build paths and the call must exist in exactly one place. `importance` is **nullable on purpose** — NULL is "not scored yet", 0 is "scored, ordinary".
- **`crs skill-suggest` — where a SOP is missing.** Distillation runs on every row every fifteen minutes; writing a skill is a judgement made once a month. They must stay separate, because the part of a skill worth having ("we misread *shared* as *unchanged*, it is actually 6 fields") is causal knowledge only the session that hit the problem ever had — a distiller reading the same text days later cannot reconstruct it. What a machine *can* do is notice the gap, so this reports a **candidate list, never a generated skill**. Two signals: **(A) repeated deliverables**, grouped by filename with versions/dates stripped, and **(B) repeated asks**, clustering each session's opening question. **Three findings came out of building it, each from a test that failed:** clustering the deliverable *rows* collapsed 265 of 268 into one blob (their embeddings encode the shared `[TOOL_USE Write] input={"file_path":…}` scaffolding, not the work — the signal was in the filename all along); a "must span ≥2 days" rule looked sensible and silently excluded **the very case the command was built for** (1.3.12 and 1.3.13 were written in one catch-up session), so recurrence is now "same job, different subjects" — which also drops `MEMORY.md`'s 73 rewrites, one file maintained rather than a procedure; and `covered` defaults to **0.45**, stricter than osearch's 0.62, because here a false "covered" *hides* a candidate and at 0.62 one published skill silently absorbed eleven unrelated clusters by being the only thing to be nearest to. Verified both ways: with `--covered 0.0` the iNAP change reports are detected; at the default they are correctly filtered, because that SOP now exists.
- **Two gotchas worth keeping**: (a) the first backfill updated row-at-a-time and measured **424 s for 2 000 rows** against a remote PG (0.21 s each — the WAN round trip, not the work); rewritten as one multi-row `UPDATE … FROM (VALUES …)` per chunk → **6 000 rows in 35.7 s**, the same lesson the batched ingest `INSERT` had already recorded a few hundred lines above. (b) `scripts/skill-health-check.sh` (new, scans for the missing-`SKILL.md` failure) first flagged **8 skills including several demonstrably working ones** — "no frontmatter" is not "broken", Claude Code falls back to the first H1. Severity is now three-tier (**BAD** = content but no `SKILL.md`, blocks; **SAD** = loads but with a weak title-derived trigger; **INFO** = empty dir / slash-command pack / cache) and the red path is verified by removing a `SKILL.md` and confirming exit 1.

### v1.30.0 — `csearch` / osearch pin leg: newest-N before dedup (common tokens no longer time out)

- **Symptom** — a common token was slow in proportion to how many rows matched: `osearch 'error'` took **12.6s end to end**, past the 12s timeout of the auto-prompt hook. The pin (lexical) leg carried full `content` through `DISTINCT ON (content)` over **every** match (53K for `error`), detoasting and comparing megabytes of text and spilling the sort to disk.
- **Fix** — candidates now carry only `(id, ts)`; the newest `cap` ids (`max(limit*20, 400)`) are joined back for content, deduped on `md5(content)`, then ordered by `ts`. Selective tokens are unaffected; the vector legs were already sublinear (HNSW).
- **Verified identical** — old vs new top-30 id lists compared server-side on 11 probe terms incl. duplicate-heavy ones (`interrupted`: newest 300 matches hold only 61 distinct contents): all identical.
- **Measured (DB side)** — `error` 11.1s → 0.37s, `bluesea` 4.6s → 0.17s, `的` 3.8s → 0.09s, `TOOL_RESULT` 49s → 4.6s (still bounded by match count). End to end warm: `osearch 'error'` 12.6s → 2.0s.
- **Server tuning note** — a PG container with default `shared_buffers=128MB` / `work_mem=4MB` under an 11GB archive spills keyword sorts to disk; `shared_buffers≈1.5GB`, `work_mem=32MB` (needs a PG restart — then restart `pgsearchd` too, its pooled connections are dead).

### v1.27.0 — `osearch` self-query: auto date/project filtering (rules-based, no LLM) + `crs osearch-eval` harness

- **Self-query on `osearch`** — a natural-language query with temporal/project intent now auto-applies a metadata filter: `osearch '六月 openfortivpn'` → June only; `osearch '上週的 X'` → last calendar week (Mon–Sun); `osearch 'network 的 Y'` → `project=network`. Rules-based extraction (`extract_filters`, **no LLM**): Chinese/English month names, relative windows (今天/昨天/上週/這週/上個月/近N天…), and known project slugs; matched words are stripped from the semantic query. **Conservative** — no date/project intent → query returned untouched, so plain queries stay **byte-identical** (no note, no filter). Explicit `osearch 'x' network` / `--project` / `--since <hours>` override auto-extraction.
- **Per-leg, pgvector-aware** — the date filter is NULL-guarded on the lexical (pin) leg and injected **inside** the recall (`pg_vec`) HNSW MATERIALIZED CTE with `SET hnsw.iterative_scan = relaxed_order` (pgvector ≥ 0.8): without it a selective `WHERE` on HNSW post-filters to **0 rows**; with it recall is recovered at **~+3 ms warm**. No date filter → `iterative_scan = off` keeps unfiltered queries fast. The orient (distilled) leg stays project-only (`msg_distilled` has no `ts`).
- **`crs osearch-eval`** — new in-process (Rust, no Python) eval harness: precision@k / recall@k / MRR of `osearch` vs a lexical-oracle ground truth (`pg_fts(entity) ∩ project/date`), grouped by query category, `--variant osearch|osearch-selfquery` for A/B. Reconnects PG per query (a single WAN connection drops mid-run and silently empties results). `eval/queryset.json` holds a 15-query metadata-intent set.
- **Measured** — self-query lifts **date-scoped precision@15 0.133 → 0.347 (~2.6×)** with **zero change on nl-concept queries** (0.289 → 0.289 — proof the NULL-guards leave plain queries untouched); +3 ms only when a filter fires.

### v1.26.0 — distillation backfill: env-tunable workers + dedicated-machine offload; pgvector HNSW filter caveat

- **`distill-backfill.sh` now reads `CRS_DISTILL_WORKERS` (default 2).** The GPU-heavy orient backfill (`crs distill-missing`, `qwen2.5:7b`) can be **offloaded to a separate idle machine** (e.g. a spare Mac mini) that reads/writes the same shared PG — the primary dev box stays free. Tuning gotcha: **`workers=4` stalls qwen2.5:7b on an M4** (memory-bandwidth-bound — 4 parallel 7B generations thrash, ~0 throughput); **`workers=2` is the sweet spot** (~9–12 s/row warm).
- **Dedicated-machine setup traps** (from wiring a Mac mini as the distill worker): (a) the `crs` release binary is arch-portable (copy arm64→arm64) — only `ollama` + the models (`qwen2.5:7b` + `bge-m3`) need pulling locally; (b) `CRS_PG_PASSWORD` may come from your **shell profile** with only an empty fallback in `env.sh` — a headless/new machine has no profile, so write the real password into that machine's `~/.config/crs/env.sh`; (c) the crs **client** `OLLAMA_HOST` must include the scheme (`http://127.0.0.1:11434`) — crs appends `/api/embed` without adding `http://`, so a bare `host:port` yields a reqwest **"builder error"** (`ollama serve`'s own bind address stays scheme-less).
- **pgvector HNSW + metadata-filter caveat** (for filtered vector search): pgvector HNSW **post-filters** — a selective `WHERE` on the vector leg silently returns **0 rows** (the `ef_search` candidates get filtered out before `LIMIT`). Fix: `SET hnsw.iterative_scan = relaxed_order` (pgvector ≥ 0.8) recovers recall at **~+3 ms warm** (noise vs. the embed + WAN budget). Lexical (GIN) filters are cheap and correct; reserve `iterative_scan` for the vector legs.
- **VERSION realigned to 1.26.0** — was stale at 1.23.0 (the v1.24.0 / v1.25.0 changelog entries shipped without a VERSION-file bump); SKILL.md frontmatter version synced too.

### v1.25.0 — `osearch` default front door + auto-prompt hook on osearch (cross-platform timeout / circuit-breaker)

`osearch` (orient→recall→pin RRF fusion — unions the semantic `vsearch` + lexical `csearch` legs over the same archive, drilled back to raw msg) is now the **default front door**; `vsearch`/`csearch` stay as manual single-leg shortcuts. Adaptive weighting: NL queries (`?`/`？` or ≥12 chars) weight the semantic leg 2×; short exact-token / IP / hostname queries use equal weights. The orient layer is GPU-populated on a Mac (`crs distill-missing`); where empty, RRF guarantees osearch ≥ vsearch, so it's always a safe default (sqlite-only backend: osearch unavailable → use `vsearch`).

The operational layer caught up to it:
- **Auto-prompt hook renamed** `auto-vsearch-on-prompt.{sh,ps1}` → `auto-osearch-on-prompt.{sh,ps1}` and now runs `osearch` (every install script / `docker cp` / settings-registration reference updated; no dangling old-name refs).
- **Cross-platform hard timeout + circuit-breaker** added to the bash hook. A slow / unreachable remote PG (over WAN) used to hang 20–30 s and blow past the hook's `settings.json` timeout, **erroring every prompt**. Now the search is hard-capped (`timeout`/`gtimeout` on Linux, `perl` alarm on macOS — survives `exec` — bare fallback otherwise) and a 180 s circuit-breaker skips the search after a timeout so a degraded backend doesn't stall every prompt; it auto-recovers when healthy. The preflight sentinel is set on archive-intent prompts even when the search is skipped, so the discipline gate still unblocks.
- **`CLAUDE.md.cloud-agent.template`** now teaches osearch as the default front door (cloud/cron agents only *query* the orient layer; the Mac GPU populates it).

### v1.24.0 — `csearch` now matches Chinese (pg_jieba side table, PG backend)

The PG-backend `csearch` indexed content with `to_tsvector('simple', …)`, and the `simple` config does **no CJK word segmentation** — it keeps a whole Han run as one token, so Chinese substring/keyword `csearch` was unreliable (only `vsearch`/bge-m3 handled Chinese well). Now csearch also matches Chinese via **pg_jieba**.

**Architecture — a side table, NOT a column on `msg`.** `msg_jieba(id bigint PK REFERENCES msg(id) ON DELETE CASCADE, cj tsvector)` + a GIN index on `cj`; an `AFTER INSERT OR UPDATE OF content` trigger on `msg` upserts `to_tsvector('jiebacfg', content)`. csearch's two `FROM msg` CTEs become `WHERE (content_tsv @@ plainto_tsquery('simple',$1) OR id IN (SELECT id FROM msg_jieba WHERE cj @@ plainto_tsquery('jiebacfg',$1)))` — Latin/exact still on `content_tsv`, Chinese on the jieba side table, no regression. The `image_ocr` arm is unchanged (no side table). Requires the `pg_jieba` extension in the archive PG image (build from jaiminpan/pg_jieba); the default sqlite backend (`msg_fts`) is unaffected.

**Trap 1 — side table is ~130× faster to backfill than `ALTER TABLE … ADD COLUMN … + UPDATE`.** First attempt added `content_jieba` as a column on `msg` and backfilled with `UPDATE`: measured ~1000 rows/min, ~4h for 290K rows, and pausing services / parallel workers made it *worse* (parallel range-workers all stalled on `IO/DataFileRead` — disk seek-thrash). Root cause: each MVCC `UPDATE` rewrites the **whole** bloated tuple (every `msg` row carries a 1024-dim embedding ≈ 4 KB + content + content_tsv) **and** re-inserts into the HNSW(embedding) + GIN(content_tsv) indexes — per row. jieba itself is a non-issue (~0.3 ms/row, dict cached). The side table sidesteps all of it: `INSERT INTO msg_jieba SELECT id, to_tsvector('jiebacfg', content) FROM msg` is append-only — no `msg` rewrite, no embedding/HNSW touch, GIN built once at the end. Measured **50K rows in 22 s (~130K rows/min)**, full 290K in ~2-3 min. **General rule: to add a derived value to every row of a large table that has big columns (embeddings/blobs) or expensive indexes (HNSW), use a side table + append-only INSERT — never ADD COLUMN + UPDATE.** Client location is irrelevant (the UPDATE/INSERT runs server-side); disk write is the only variable.

**Trap 2 — query with `jiebacfg`, NOT `jiebaqry`.** pg_jieba's README suggests `jiebaqry` for queries, but it over-segments: `plainto_tsquery('jiebaqry','防火牆')` → `防火 & 火牆 & 防火牆` (all AND-ed), while the index (`jiebacfg`, dict mode) stores only the whole word `防火牆` — so the `jiebaqry` query **fails to match** (the `防火`/`火牆` sub-tokens aren't in the index). Index and query must both use `jiebacfg` (verified: `防火牆`=match, `規則調整`=match). Also: pg_jieba's bundled `jieba_base.dict` is **Simplified**; overwrite it with fxsjy/jieba's `extra_dict/dict.txt.big` (≈584K entries, Traditional + Simplified) at image-build time for correct Traditional segmentation (`防火牆規則調整` → `防火牆 / 規則 / 調整`).

### v1.23.0 — non-crs writers can feed the archive; cloud-agent PATH gotcha

Two findings from wiring the BPMN AI-agent fleet (aaf) into the shared `archive_main` PG.

**1. Any service can contribute to the archive without going through `crs build`.** The canonical ingest path is `crs build` scanning `~/.claude/projects/*/*.jsonl`, but the `msg` table is just `(session_id, project, seq, ts, role, tool_name, content)` with PK `(session_id, seq)`, a GENERATED `content_tsv`, and a nullable `embedding`. So **any** producer of a verbatim conversation can become csearch-able instantly by doing a plain `INSERT … ON CONFLICT (session_id, seq) DO NOTHING` with `embedding` left **NULL** (content_tsv is GENERATED on insert → FTS works immediately). **For vsearch, mind who embeds it (corrected 2026-06-15):** `crs embed-missing` is run per-host with `--project-prefix=` SCOPED to that host's own rows (the Mac launchd uses `--project-prefix=-Users-jrjohn`, deliberately — so the Mac and a shared-PG peer don't work-steal each other's un-embedded rows over WAN). A NEW producer's rows (a different `project` label) therefore get **no** embedding from the Mac pass and sit as a permanent embed-backlog until *something* embeds that project. Give it its own host-local embed pass: a cron running `crs embed-missing --project-prefix=<that-project>` on the box nearest its Ollama (set `CRS_BUILD_DIRECT=1` to direct-connect if no `pgsearchd` daemon runs there — the build/embed path otherwise hard-requires the daemon, with no direct fallback). Proven by ingesting headless Claude `--output-format stream-json` agent transcripts (a BPMN AI-task worker inserts assistant text + thinking + tool_use, user tool_results, and the result's structured_output verbatim, `project='aaf'`, `session_id='<instance>__<node>'`) — then a `*/15` bluesea-local cron (`crs embed-missing --project-prefix=aaf`, `CRS_BUILD_DIRECT=1`, bluesea's own Ollama) embeds them. The agent runs are now recalled by csearch/vsearch exactly like Mac sessions — the verbatim transcript, not a condensed summary, is the source of truth. Takeaways for new producers: INSERT verbatim into `msg` (don't build a parallel/"refined" store), leave embedding NULL, **and wire a host-local embed cron for your project label** — embedding is not free/global.

**2. Cloud/container agent gotcha (adds to the [references/cloud-deployment.md](references/cloud-deployment.md) list): the `vsearch`/`csearch` wrappers must be on the agent's `PATH`.** Symptom: agent's own archive-first lookup fails with `vsearch: command not found` even though `crs` is present and the `bin/{vsearch,csearch}` wrappers + `.crs_pg_url` are mounted under `~/.claude`. Root cause is purely `PATH` — `~/.claude/bin` (where the self-contained wrappers live: `export CRS_PG_URL="$(cat ~/.claude/.crs_pg_url)"; export OLLAMA_HOST=http://ollama:11434; exec crs vsearch "$@"`) is not on the container's `PATH`, so bare `vsearch`/`csearch` (what the agent's CLAUDE.md tells it to run) resolve to nothing while `/root/.claude/bin/csearch` works by full path. Fix is one line in the container's env-file: prepend `~/.claude/bin` to a **full** explicit `PATH=` (env-file PATH replaces the image's, so include every existing dir — jvm, sdk, cargo, /root/bin, /usr/local/bin, …). No image rebuild, no new creds — the wrappers and `.crs_pg_url` were already mounted; they just weren't reachable. Check with `docker exec <agent> command -v csearch` before assuming creds/Ollama are the problem.

### v1.21.0 — async direct-ingest path (`CRS_BUILD_DIRECT=1`) with userspace timeout + batch I/O

The macOS direct build (`CRS_BUILD_DIRECT=1`, build talks straight to the shared PG instead of through the pgsearchd daemon pool) used to **hang forever** over WAN: macOS has no `TCP_USER_TIMEOUT` and the sync postgres client has an infinite read timeout, so when the server kills a connection (`statement_timeout` / `idle_in_transaction`, added by bluesea crash recovery) or the WAN path drops a packet, the next op blocks in `SSLRead` with no way to recover. Row-at-a-time `INSERT` over the WAN was also impractically slow.

Now the direct path uses **`AsyncPg`** (tokio-postgres on a current-thread runtime): every op is wrapped in `tokio::time::timeout(30s)` + reconnect-retry — a userspace deadline that works on macOS where keepalive / `tcp_user_timeout` don't (drop the future, cancel the await, reconnect, retry; ingest is idempotent via `ON CONFLICT`). Plus **multi-row batch** `INSERT` (`ingest_batch`) and `UPDATE … FROM (VALUES …)` (`update_embeddings`) — one round trip per 100-row batch instead of one per row. `Cargo.toml` adds `tokio` (rt/net/time) + `tokio-postgres` (drops the `macros` feature to avoid the tokio-macros 2.7 pin). Validated on macOS: 21,770-row ingest with no hang, batched embed `UPDATE` clean. **cfg-gated to unix and only active under `CRS_BUILD_DIRECT=1`** — the daemon/search path and Linux/container daemon-path builds are unaffected. See the build-path options in [references/pg-backend.md](references/pg-backend.md#build-path-daemon-pool-vs-crs_build_direct).

### v1.20.0 — build PG ops route through pgsearchd daemon pool (fix embed-missing SSLRead hang)

`crs build`'s ingest + embed-missing previously used bare `pg_connect()` with **no TCP keepalive**. During embed-missing, a connection shared across rayon workers sat idle while workers ran ollama embeds; an intermediate NAT (home router / ISP CGN) evicted the idle connection and the next `UPDATE` blocked in `SSLRead` for ~2h (OS default TCP timeout) — hanging the build and freezing the embed backlog (observed 2026-05-26 on the Mac WAN→PG path; the per-build mkdir lockdir then made every subsequent 15-min run skip, so nothing drained).

Now all build PG ops route through the pgsearchd daemon's **resident, keepalive'd r2d2 pool** over the unix socket — build holds **zero** direct PG connections. New typed RPCs on `handle_client` (no raw SQL over socket): `embed_select`, `embed_update` (batched, flush every 50), `ingest_rows`, `ingest_state_select`, `build_stats`. `build_pool` also gained client keepalive (`keepalives_idle=30s`) as the actual root-cause fix. `daemon_rpc` is **no-fallback by design** — daemon unreachable ⇒ `Err` (build relies on the daemon being up; pgsearchd plist `KeepAlive` is unconditional so launchd restarts it). **Requirement**: hosts running `crs build` against a remote PG must run pgsearchd, and the daemon socket owner must match the build user. Verified on Mac: 692 embed jobs ran clean (exit 0, no SSLRead stall), lsof confirmed zero direct PG fds on the build process. OCR sub-pass (`cmd_ocr_missing`) deliberately left on direct connect (not in RPC set, OCR backlog 0, no long idle gap). sqlite backend + non-unix unchanged.

### v1.19.0 — vsearch → hybrid ranking (pg-backend)

`cmd_vsearch` (pg-backend) now routes through `pg_hybrid` (RRF, vec 0.7 + fts 0.3) instead of pure `pg_vec`. The `pg_hybrid` fn already existed (only `pgsearch --hybrid` reached it); the wrapper now wires it into the everyday `vsearch` command. Motivation: a query carrying a literal identifier (employee ID / IP / hostname) mixed with semantic phrasing could bury the exact-match row — verified 2026-05-26, `vsearch '品質法規部 軟體工程課 成員 18003 姓名'` ranked a generic roster table #1 and the row defining "18003 = Galen 楊傑能" at #3. The fts arm now boosts literal-token matches into the candidate set. **Honest limits** (documented, not silently fixed): hybrid is not a silver bullet — meta-phrasing still dilutes both arms, and the fts arm is `ts DESC` (not relevance rank) so a topic heavily discussed today can still bury an older canonical definition. Root cause remains query discipline: keep the query focused, drop meta words, **scan all returned rows (answer is often rank 2-4)**, and for a precise literal prefer `csearch` (ts DESC, IP-exact). Cost: ~150ms over pure vec (one extra FTS query). sqlite backend unchanged (pure cosine).

### v1.18.0 — Cloud / containerized agent deployment, first-class

The question came up: should the cloud deploy be a separate skill (`claude-session-cloud-archive-skill`)? Walking the project's own technical-decision SOP (first-principle decomposition):

- **Shared between local and cloud (100%)**: query CLI surface (vsearch / csearch / `--snippet` / `--with-id`), `crs` source, SQL schema, FTS5 syntax, preflight hook concept
- **Diverges (~25%)**: install steps (cron.d vs launchd / Scheduled Task), env-var pattern (`OLLAMA_HOST` vs localhost-default), and the CLAUDE.md content owners deploy
- **Diverge category**: all install / config — not runtime

Splitting into two skills would have meant two SKILL.md / two README.md / two changelog series / push every fix twice — pure maintenance burden. The smallest fix that achieves "make cloud deploys reuse the local know-how" is three new files in the existing skill:

- `references/cloud-deployment.md` — when-to-use, architecture-diff table, manual install walkthrough, 8 real-world gotchas (Text-file-busy on running-binary `cp`, `pkill -f` self-kill via own cmdline matching, defunct zombies from no PID-1 reaper, vsearch leading-dash project arg eaten by clap, `crs doctor` cosmetic "localhost:11434" display, ssh-docker-exec quoting depth, container TZ vs cron schedule, multi-network Docker DNS resolution), cross-machine archive design notes
- `scripts/install-container.sh` — idempotent jq-merge into `settings.json`; skips pgsearchd; renders `/etc/cron.d/crs-build` from `templates/crs-build.cron` with env substitution; leaves CLAUDE.md alone (template is the seed)
- `templates/CLAUDE.md.cloud-agent.template` — generalized version of what landed on bluesea daily-ci-agent: agent identity / endpoints / preflight enforcement / FTS5 cheatsheet / vsearch-vs-csearch decision table / "DB is historical snapshot, NOT live state" warning / strict project filter / hard constraints / sub-agent (Task tool) discipline / report-with-evidence-links style / 4-phase SOP / over-engineering anti-patterns / high-risk escalation list

Built on the v1.17.1 `OLLAMA_HOST` env support — without that, containerized deploys couldn't work. SKILL.md description gains "containerized / cloud-agent" trigger keywords; README + SKILL get a parallel "Cloud / containerized agent" install section. No binary, hook, or schema changes — purely additive deployment ergonomics.

### v1.17.1 — Ollama URL env override

Hardcoded `const OLLAMA_URL = "http://localhost:11434/api/embed"` broke every deployment where Ollama isn't on localhost. Mac dev machines hide this — they all run Ollama locally. The moment crs runs in a Docker container with Ollama in a sibling container, every `vsearch` / embed call fails with `error sending request for url (http://localhost:11434/api/embed)`.

Fix: replace the `const` with `fn ollama_url() -> String` honoring `CRS_OLLAMA_URL` (full URL incl. `/api/embed`) first, then `OLLAMA_HOST` (host root, append `/api/embed` — matches Ollama's own convention so any container with `OLLAMA_HOST` already set just works), then the localhost default. Caught while wiring the bluesea daily-ci-agent (Oracle Cloud aarch64 Rocky 9 container) to shared archive_main PG: `OLLAMA_HOST=http://ollama:11434` was already in the container env but crs ignored it. After patch, container-internal `vsearch` resolves embeds via Docker DNS to the `ollama` sibling correctly.

Note `crs doctor` still prints "Ollama reachable at localhost:11434" — that's a hardcoded display label, not a measurement of the configured endpoint. v1.18+ docs call this out as a known cosmetic.

### v1.17.0 — csearch default flipped to full content; `--snippet` opt-in

Design rationale: vsearch is already the first-pass filter (semantic ranking + short snippets to judge relevance). By the time you reach csearch you've decided what to fetch — re-truncating to 180 chars forces a `--full` round-trip the workflow doesn't want.

- **Default is now full content** per hit (newlines/tabs still flattened to spaces for single-line output).
- **`--snippet`** — opt-in 180-char short form, for credential lookups or many-hit scanning.
- **`--full`** — still accepted, now a no-op so v1.16-era scripts and docs keep working.
- **`--with-id`** — unchanged from v1.16.

Implementation: 5-spot patch to `crs/src/main.rs`. The `Csearch` arg struct gains `snippet: bool` and demotes `full` to a deprecated no-op; both `cmd_csearch` impls (sqlite + pg) flip the truncation predicate (`if !full → cut` becomes `if snippet → cut`); dispatch renames the binding. No SQL or daemon-protocol changes — truncation has lived client-side since v1.16, so the binary swap suffices and **no daemon restart is required for functional reasons** (`launchctl kickstart -k gui/$(id -u)/com.jrjohn.pgsearchd` only needed cosmetically to bring the daemon onto the new binary).

CLAUDE.md updated in three spots (csearch section, credential lookup section, "why not bypass hook" wording). SKILL.md and this README rewritten in `Daily usage patterns`, `Level-2 drill-down → Output verbosity`, and Critical guidance #7 to describe full-by-default. The historical v1.16.0 entry is preserved verbatim — its `--full` flag is what made this flip a 5-spot diff (truncation was already moved into Rust, not SQL).

### v1.16.1 — Docs: csearch-first for literal IPs (anti-pattern called out)

Pure docs patch; no binary or hook changes. Adds an anti-pattern callout in SKILL.md ("Daily usage patterns") and the README "Preflight order" section, covering a real failure mode observed 2026-05-18: the model ran `vsearch '192.168.11.41 是哪台設備'` to identify a device, got generic device-list hits at top, missed the specific EqualLogic discussion buried at d=0.404, and burned 5+ probe steps to land on the wrong identification (iDRAC instead of EqualLogic — both share Dell's NetBSD/Rapid Logic embedded stack, so fingerprinting alone couldn't tell them apart). Two underlying causes documented:

1. **Wrong tool choice.** Literal IPs / hostnames / IDs are exactly when csearch should fire first (per the hierarchy table that already existed). The "vsearch first" prose was being over-applied. Fix: SKILL.md "When to pick which" now explicitly highlights `csearch` returns newest-first via `ORDER BY ts DESC`, and `vsearch` has no temporal weighting.
2. **vsearch blind spot for "latest state of X" on known literals.** Added as a third bullet to the "sweet spot vs blind spot" list: ordering is cosine distance only, so older generic hits can outrank newer specific ones for the same literal — exactly the wrong behavior for "what is .41 now?" / "current password for X?" / "latest config of Y?" questions.

The fix is to surface the ORDER BY contrast explicitly, name the failing query text in a callout block, and route literal-IP/literal-name lookups to csearch by default. No binary changes; existing CLI surfaces unchanged.

### v1.16.0 — `csearch --full` + `--with-id` (level-2 drill-down)

Default `csearch` truncates each hit to ~180 chars — fine for scanning, painful when the matched keyword is buried in a long `tool_result` or OCR'd screenshot. Two new flags on `crs csearch`:

- **`--full`** — skip the snippet cap and print the entire `content` (newlines/tabs still flattened to spaces, so each hit is still single-line and pipeable). For OCR rows this is often >1 KB; for long tool_result rows it can be 10 KB+.
- **`--with-id`** — prefix each hit with `id=<rowid> sid=<session_id[..8]>`. `id` is `msg.id` for normal rows or `image_ocr.id` for OCR rows — the role tag disambiguates. `sid` lets you find the original JSONL filename (if still within `cleanupPeriodDays`).

Workflow:
```bash
csearch --with-id '"FortiGate API token"' network
# 2026-05-15T07:54  [...network]  id=138495 sid=452a597e  user  [TOOL_RESULT] ...

psql -h arcana.boo -U archive -d archive_main \
  -c "SELECT content FROM msg WHERE id = 138495"
# verbatim, no truncation, original newlines intact
```

Both flags are additive — `csearch --full --with-id` works. Default output unchanged. The pgsearchd daemon JSON protocol gained an `id` field, so **daemon restart is required after upgrade** (`launchctl kickstart -k gui/$(id -u)/com.jrjohn.pgsearchd`); existing clients without the field gracefully degrade to `id=-`. sqlite backend uses `msg.rowid`, no daemon involved.

Motivation: Critical guidance #7 has said for two releases "extend the CLI rather than bypass the hook" but the most common drill-down case (one big tool_result, can't see past 180 chars) had no dedicated flag — users were nudged toward jq-on-raw-JSONL, which only works for sessions newer than `cleanupPeriodDays` (default 30). These flags close the gap without weakening the hook.

### v1.14.0 — Windows discipline layer at parity (preflight v1.13 rules + UserPromptSubmit)

Closes the longest-standing Windows gap. `archive-preflight.ps1` jumped from v1.9.0 behavior (4 rules, no TTL) to full v1.13 behavior:

- **Hard-deny `sqlite3 SEARCH`** against `sessions.db` regardless of sentinel — `LIKE`, `MATCH`, `msg_fts`, `GLOB` patterns blocked at the hook layer. Metadata queries (`COUNT` / `PRAGMA` / `.schema` / `msg_vec` maintenance) still allowed when sentinel valid.
- **30-min sentinel TTL.** `Test-SentinelValid` checks `LastWriteTime` against `[DateTime]::Now`, auto-removes stale sentinels. Forces re-vsearch after compact / idle gap; `auto-osearch-on-prompt.ps1` refreshes sentinel on every archive-intent prompt so active sessions don't notice the TTL.
- **SSH log investigation rule** — `ssh ... grep/cat/tail ... /var/log/...` denied until sentinel valid.
- **Local log grep rule** — same logic for local `grep/cat/tail` on `/var/log/` or `*.log`.
- **`git log --grep / -S` rule** — investigative git history search denied until sentinel valid.
- **New `auto-osearch-on-prompt.ps1`** (UserPromptSubmit hook, PowerShell port of the bash version). Detects archive-intent keywords (identity / history / status / question), runs `crs.exe vsearch` cross-project, injects top 8 hits as `additionalContext`, pre-sets the sentinel. Archive-only — no luminous-skill bundling (separate concerns, separate hooks).
- **`install.ps1` step 7c** registers the new UserPromptSubmit hook idempotently, with the same "preserve user customization on hash mismatch" guard as the bash installer.

PG-backend daemon (`pgsearchd`) remains unix-socket-only — Windows PG mode falls back to per-query TCP+TLS (~700 ms handshake each call). Pure OS limitation, no fix in scope.

Untested on Windows by the author (no Windows daily-driver). Verify by re-running `install.ps1` after upgrade and exercising each rule manually. Cross-platform parity score lifted 7 → 8.

### v1.13.3 — pg_vec HNSW plan fix (vsearch 9–13 s → 1.1 s)

v1.13.2 added `role IN ('user','assistant')` as an inline `WHERE` filter on `msg`. The filter matches ~71 % of rows, so the planner judged Seq Scan + sort cheaper than HNSW + filter and dropped index use entirely. `EXPLAIN ANALYZE` confirmed Seq Scan over 98 k rows + top-N heapsort = 6.275 s server-side.

Fix: `MATERIALIZED` HNSW-first CTE (same pattern as pg_fts in v1.13.1) — HNSW returns ~40 candidates, role-filter applies on the small set, then `DISTINCT ON (content) ORDER BY content, dist` for dedup. Also raises `hnsw.ef_search = max(over_fetch, 100)` so the index walk actually surfaces enough candidates (default 40 too small for over_fetch=100+). Server-side now 210 ms; end-to-end from Mac through TLS via pgsearchd daemon ~1.1 s (was 9–13 s).

### v1.13.2 — pg_fts / pg_vec role filter + content dedup

UserPromptSubmit auto-vsearch hook was wasting token slots on (a) `tool_use` / `tool_result` rows where role is not user/assistant, (b) duplicate content (same prompt or system event stored multiple times — user row + `queue-operation` row + `ai-title` row, all embedded identically).

Fix at SQL layer (benefits manual `vsearch` / `csearch` CLI too):

- **pg_vec**: `WHERE role IN ('user','assistant')` inside the HNSW pipeline + `ROW_NUMBER() OVER (PARTITION BY content)` dedup with over-fetch.
- **pg_fts**: same role filter inside the existing `MATERIALIZED` hits CTE + `DISTINCT ON (content) ORDER BY content, ts DESC` dedup.

vsearch top-8 now returns 8 distinct user prompts (previously 3-4 distinct due to TOOL_RESULT noise crowding out real hits). Note: v1.13.2 inadvertently killed HNSW index use; corrected in v1.13.3.

### v1.13.1 — pg_fts MATERIALIZED CTE — force GIN scan

`csearch` (pg_fts mode) was hitting 432 ms server-side because the planner picked a B-tree `msg_ts_idx` backward scan + per-row tsvector filter, ignoring the GIN index on `content_tsv`. Wrapping the filter+match in a `MATERIALIZED` CTE forces the planner to evaluate the GIN scan first, then sort the small hit set by `ts DESC`. Server-side dropped 432 ms → 6 ms (72×). End-to-end ~315 ms over WAN.

### v1.13.0 — PG backend behind Cargo feature flag + credential scrub + pgsearchd plist template

The 2026-05-14 PG migration (v1.12.0) shipped with `csearch / vsearch / vsearch-since / build / embed-missing` hard-coded to PG and `PG_HOST/USER/PASS/DB` as `const &str` literals in `src/main.rs`. That made the sqlite path unreachable from a binary built off this repo, and (worse) put bluesea credentials into anyone's clone. v1.13 fixes both:

- **Same source builds either backend** via Cargo feature. `cargo build --release` → sqlite-only (default). `cargo build --release --features pg-backend` → PG-routed (csearch / vsearch / vsearch-since / build / embed-missing dispatch through `pg_search_dispatch`; `pgsearch` + `pgsearchd` subcommands appear). `Pgsearchd` is additionally `#[cfg(unix)]` (Windows falls back to direct connect on every query). The default build doesn't even download the postgres / r2d2 / native-tls deps — gated by `optional = true` + `[features] pg-backend = ["dep:..."]`.
- **Credentials → env vars**: read at runtime from `CRS_PG_URL` (full libpq string) OR `CRS_PG_HOST/PORT/USER/PASSWORD/DB` (component-wise; PASSWORD required, others default to `localhost / 5432 / archive / archive_main`). `crs --features pg-backend` refuses to start without `CRS_PG_PASSWORD`, with a clear error pointing to `references/pg-backend.md`. **No password ever lives in source.**
- **`install.sh --with-pg`** (or `WITH_PG=1`): passes `--features pg-backend` to cargo and additionally writes `~/Library/LaunchAgents/com.<USER>.pgsearchd.plist` from the new `scripts/pgsearchd.plist.template` (`KeepAlive` + `EnvironmentVariables` block for CRS_PG_*). Skips first-ingest if `CRS_PG_PASSWORD` not set. Linux: prints a systemd-user-unit guidance message.
- **`crs doctor`** gains a `[pg-backend]` block when feature enabled — checks env vars, runs `SELECT 1`, reports `msg` row count, looks for the `pgsearchd.sock`. Cleaner failure mode than mid-query crash.
- **`gen-recent-context`** skip-guard: in pg-backend mode queries PG for `MAX(ts)` (sqlite is empty in PG mode). Falls back to pending-mtime-only guard if PG unreachable — avoids blocking SessionStart on a network blip.
- **`references/pg-backend.md`** rewritten — section 1 ("Build crs for PG mode") now documents env vars + feature flag instead of "edit constants". Performance table refreshed with 2026-05-14 measurements (csearch warm 280ms / vsearch warm 380ms via daemon; +700ms TLS handshake without daemon). Daemon-vs-direct breakdown via `--json` output of `pgsearch`.

**Migrating an existing PG install**: re-run `install.sh --with-pg`, edit the new `~/Library/LaunchAgents/com.<USER>.pgsearchd.plist` to set `CRS_PG_PASSWORD`, then `launchctl unload && load`. Existing socket / pool / launchd label / data unchanged. Old hardcoded source can be discarded.

### v1.11.0 — Preflight hardening: forbid sqlite3 SEARCH + 30-min sentinel TTL

Two independent fixes prompted by a 2026-05-11 post-compact incident where Claude went straight to `sqlite3 ... LIKE '%X%'` for a credential lookup instead of csearch:

- **Hard-deny `sqlite3 SEARCH` on `sessions.db`.** Patterns `LIKE`, `MATCH`, `msg_fts`, `GLOB` are now blocked **regardless of sentinel state**. csearch is the only supported interface for content search. Motivation: CLAUDE.md prose said "vsearch first" but its credential-lookup section literally used raw `sqlite3 LIKE` as the example — that pattern survived compact as the model's procedural muscle memory. Moving the rule from prose into the hook + rewriting all credential examples to use csearch closes the gap. csearch returns ts + project + role + ~258 chars per hit at this revision (covers 99% of credential/history/context lookups); if your case needs more, extend the csearch CLI rather than bypass the hook. Metadata queries (`COUNT`, `PRAGMA`, `.schema`, `msg_vec` maintenance) remain allowed for backfill checks. _(Note: v1.17 flipped this default to full content; see the v1.17.0 changelog entry below.)_
- **30-minute sentinel TTL.** The sentinel file (`/tmp/claude-archive-preflight-<sid>`) now expires 30 minutes after creation. `sentinel_valid()` checks mtime, auto-removes stale files. Motivation: post-compact, the model loses procedural memory of having run vsearch but `session_id` (and thus sentinel) persists — without TTL, the hook would allow Tier-B operations forever based on a vsearch from hours ago. `auto-osearch-on-prompt.sh` refreshes the sentinel on every archive-intent prompt, so active conversations don't notice the TTL; it only kicks in after compact / idle gaps.
- **CLAUDE.md credential section rewritten** to follow `vsearch → csearch` 2-tier hierarchy, with all `sqlite3 LIKE` examples removed and a "禁用 raw sqlite3 搜尋" callout listing the hard-denied patterns.

Windows port (`archive-preflight.ps1`) not updated this release — Windows installs continue at v1.10.0 preflight behavior.

`install.sh` is unchanged structurally — re-running it idempotently replaces the preflight hook with the v1.11 version.

### v1.9.0 — Preflight enforcement hook (memory grep + sqlite3 gating)

Adds a `PreToolUse` hook (`archive-preflight.sh` / `archive-preflight.ps1`) that **mechanically enforces the vsearch-first preflight** documented since v1.6.2. Previously the rule was prose-only (in CLAUDE.md and SKILL.md), which Claude could and did skip. Now:

- **Hook is registered for both `Bash` and `Read` matchers** in `~/.claude/settings.json`.
- **First action of the session must be `vsearch` or `csearch`** — otherwise `sqlite3 ~/claude-archive/sessions.db ...` is denied with a hint.
- **NEW: memory file grep / Read is also gated.** `~/.claude/projects/*/memory/*.md` is treated as a stale, hand-curated index; for "who is in dept X?" / "what's .136?" / "where's password Y?" the canonical source is the archive (full transcripts), not memory. `MEMORY.md` itself is exempted (it's auto-loaded by the system anyway).
- Sentinel file (`/tmp/claude-archive-preflight-<session_id>` on Unix, `%TEMP%\` on Windows) unblocks the rest of the session after one `vsearch`/`csearch` run.

Motivation: an audit on 2026-05-05 found Claude grepping memory for a 6-person department roster, hitting only 2 of 6 because memory only mentioned the 2 employees that had previously triggered an incident. A `csearch` would have hit the full 4/24 audit transcript with all 6. Codifying the rule in a hook prevents the antipattern at runtime, not just in docs.

`install.sh` / `install.ps1` install the hook idempotently. Both auto-add the matcher entries via `jq` (Linux/Mac) or `ConvertFrom-Json` (Windows). Re-running the installer is safe.

See README "Preflight enforcement (since v1.9.0)" section for the full behavior table.

### v1.8.0 — `crs doctor` + `crs prune-vec` + installer prereq surfacing

First batch from the 2026-05-04 audit. Closes the operational visibility gap that produced the silent vsearch outage:

- **`crs doctor`** — single-command health check across tooling, storage, DB consistency, schedule, hooks, and Ollama. Exit code 0 / 1 / 2 = clean / warn / fail (cron-friendly).
- **`crs prune-vec`** — drops orphaned `msg_vec` rowids left over after re-ingest. Supports `--dry-run`. Pairs with v1.7.2's `INSERT OR REPLACE` (defence in depth: collisions are tolerated *and* cleanable).
- **Installer prereq surfacing.** `install.sh` now lists `jq` / `sqlite3` status with exact install commands per OS before mid-run discovery. `install.ps1` downgrades `sqlite3.exe` from a fatal abort to a warning (since `crs.exe` already bundles SQLite — `sqlite3.exe` is only needed for raw `sqlite3 sessions.db` queries). `install-semantic.ps1` now skips its row-count probe gracefully when `sqlite3.exe` is absent rather than erroring.
- **README ops section** documents `crs doctor` / `crs prune-vec` workflows so they're discoverable without reading the changelog.

Implements items 1, 2, 3, 6 from the install-hardening roadmap. Items 4, 5, 7-10 remain candidates for later patch releases.

### v1.7.0 — Rust-only

Dropped Python entirely. `crs` (Rust) is now the **base**, no longer optional acceleration. One installer per platform: `install.sh` (macOS/Linux) / `install.ps1` (Windows) builds cargo and wires up launchd / Scheduled Task / SessionStart hook in one step. Removed `build.py / embed.py / embed_parallel.py / vsearch.py / vsearch-since.py / csearch.py` and the bash `csearch / vsearch` wrappers. `install-semantic.*` no longer creates a Python venv — only installs Ollama + bge-m3 and triggers `crs embed-missing` for backfill. **Prerequisite changed**: now requires `cargo` (rustup) instead of `python3`. Migration on existing installs: re-run the new `install.sh` — it auto-rewires the launchd plist + SessionStart hook.

### v1.6.3 — `install-rust-accel.sh` auto-appends `~/bin` to PATH

Closes a gap with the main install. The macOS/Linux base install snippet in this README conditionally appends `export PATH="$HOME/bin:$PATH"` to `~/.zshrc` / `~/.bashrc` when `~/bin` is missing from `PATH`. The Rust accel installer was only **printing a note** ("note: add to ~/.zshrc: …") and leaving the user to act. If `~/bin` wasn't already on PATH at that point, the bare `crs` / `csearch` / `vsearch` commands silently failed in interactive shells (launchd kept working because it uses absolute paths). The Rust installer now matches the base install: detects shell (`zsh` → `~/.zshrc`, `bash` → `~/.bashrc`, else `~/.profile`), checks if `~/bin` is already referenced, and appends the export only when missing. Idempotent. Windows installers (`install.ps1` / `install-rust-accel.ps1`) were already correct via `[Environment]::SetEnvironmentVariable("Path", …, "User")`. No binary changes.

### v1.6.2 — `vsearch`-first preflight

Default Claude query order flipped: **`vsearch` first, `csearch` only as fallback for explicit literals.** Rationale: most past-session recall queries are paraphrased ("上次怎麼處理 X 的"), not verbatim — semantic match wins. `csearch` stays the right tool for IPs, hostnames, file paths, and FTS5 boolean syntax. README, `SKILL.md` trigger table, `references/semantic-search.md` decision flow, and the installation-guide verification line all updated to match. No behaviour change in the binaries — pure documentation / prompt-engineering update. Pair this with a `~/.claude/CLAUDE.md` snippet pinning the same rule.

### v1.6.1 — vec0 statically linked

`crs` now bundles `sqlite-vec` C source via the `sqlite-vec` Rust crate. **No more runtime `load_extension(vec0.dylib)`**, which previously needed the Python venv to be present even though Rust did the actual work. You can now `mv ~/claude-archive/.venv elsewhere` and `vsearch` still works. Binary 4.9 → 5.0 MB. (FTS5 was already statically linked since v1.6.0 via rusqlite's `bundled` feature with `SQLITE_ENABLE_FTS5`.)

### v1.6.0 — Rust acceleration (`crs`)

Single binary replaces every Python helper:

| Python | Rust subcommand |
|---|---|
| `build.py` | `crs build` |
| `embed_parallel.py` | `crs embed-missing` |
| `vsearch.py` | `crs vsearch` |
| `vsearch-since.py` | `crs vsearch-since` |
| `csearch.py` | `crs csearch` |
| `gen-recent-context.{sh,ps1}` | `crs gen-recent` |

Bench (Apple M4):

| Path | Python | Rust | Speedup |
|---|---|---|---|
| process startup | 80 ms | <5 ms | **>16×** |
| `csearch` (FTS5) | 20 ms | <5 ms | **>4×** |
| `gen-recent` SKIP path | 10 ms | <5 ms | ~3-5× |
| `build` steady-state no-op | 20-100 ms | <5 ms | 5-20× |
| `gen-recent` regen path | 340 ms | 260 ms | 1.3× (Ollama-bound) |
| `build` cold re-ingest 84 files | 6.13 s | 5.86 s | 1.05× (I/O-bound) |
| `embed-missing` backfill | n/a | n/a | ≈1× (Ollama-bound) |

The real value isn't raw speed — Ollama-bound paths are unmoved. It's **deployment**: drop the Python venv from the launchd plist, ship one ~5 MB binary, no `pip install`, no `requirements.txt`. Source ~720 LOC at `scripts/crs/`.

### v1.5.0 — Energy-aware `auto_recent.md`

- **vsearch-on-pending replaces three-section dump.** Old design wrote pending excerpt + 8 user prompts + 5 assistant replies (49 lines, often noisy). New design uses the project's pending list as a semantic query against last-48h `msg_vec` rows (KNN, cosine ≤ 0.65) and surfaces the top 6 hits actually related to open work. Pending itself is **not** duplicated — Claude reads `project_pending.md` from the MEMORY.md index when it needs the full text. ~Half the auto-loaded token budget vs. v1.4.0.
- **Skip guard.** `gen-recent-context.{sh,ps1}` exits early when neither the pending file nor the DB has changed since the last regen. Idle projects no longer trigger Ollama embed + KNN every 15 minutes. `FORCE_REGEN=1` overrides. Logs `[OK] / [SKIP] / [ERROR]` to `~/claude-archive/gen-recent-context.log`.
- **Newest-first embed ordering** (`ORDER BY rowid DESC`). During long initial backfills, today's conversations become queryable in minutes instead of waiting for the entire historical corpus.
- **`vsearch-since`** — time-bounded (`--hours`) + cosine-cutoff (`--max-distance`) + length filter (`--min-len` / `--max-len`). Standalone-callable; also used by `gen-recent-context`.
- **Windows parity.** `gen-recent-context.ps1` ports the bash version. `install.ps1` auto-registers the SessionStart hook (no more WSL-only TODO).

### v1.4.0 — Memory bridge

`gen-recent-context.{sh,ps1}` + SessionStart hook + `build.py` per-project refresh. Per-project `auto_recent.md` is auto-generated at every session start and refreshed every 15 min — so Claude always has fresh context loaded into Memory at session start, without explicit queries.

Full changelog in `SKILL.md`.

## What's in this skill

```
claude-session-archive-skill/
├── SKILL.md                          # Skill entry — read this first
├── README.md                         # this file
├── references/
│   ├── installation-guide.md         # step-by-step setup walkthrough
│   ├── fts5-syntax.md                # FTS5 query language reference
│   ├── tuning.md                     # SQLite performance + maintenance
│   ├── faq.md                        # common errors / questions
│   └── semantic-search.md            # OPTIONAL: Ollama + sqlite-vec for vsearch
└── scripts/
    │   # Rust source (the only runtime code)
    ├── crs/                          # ~720 LOC: build / embed-missing / vsearch / csearch / vsearch-since / gen-recent
    │
    │   # Installers — base (compiles crs + wires schedule + first ingest)
    ├── install.sh                    # macOS / Linux
    ├── install.ps1                   # Windows
    │
    │   # Installers — optional semantic stack (Ollama + bge-m3, no Python)
    ├── install-semantic.sh           # macOS / Linux: native Ollama
    ├── install-semantic-docker.sh    # macOS / Linux: Docker variant
    ├── install-semantic.ps1          # Windows: OllamaSetup.exe
    ├── install-semantic-docker.ps1   # Windows: Docker Desktop variant
    │
    │   # Hooks / wrappers / templates
    ├── gen-recent-context.sh         # SessionStart hook (bash) — calls crs vsearch-since
    ├── gen-recent-context.ps1        # SessionStart hook (PowerShell)
    ├── csearch.ps1                   # Windows PowerShell csearch wrapper (sqlite3.exe)
    ├── vsearch.ps1                   # Windows PowerShell vsearch wrapper (calls crs.exe)
    ├── sqliterc.template             # → ~/.sqliterc (SQLite tuning)
    ├── launchd.plist.template        # macOS: → ~/Library/LaunchAgents/com.USER.claude-archive.plist (runs crs build)
    ├── pgsearchd.plist.template      # macOS PG-backend optional: → ~/Library/LaunchAgents/com.USER.pgsearchd.plist (KeepAlive r2d2 daemon)
    └── ollama.plist.template         # macOS optional: Ollama auto-start
```

## Privacy

The DB captures **every tool output verbatim** — including passwords, tokens, API keys, IPs, MACs. Treat it like an SSH key:

- Local only (no rsync, iCloud, Dropbox)
- `chmod 600 ~/claude-archive/sessions.db`
- Wipe on Mac handover

## License / origin

Originally built 2026-04-24 for John Chang's internal IT workflow. Packaged as a generalized skill 2026-04-27. Free to use and modify.
