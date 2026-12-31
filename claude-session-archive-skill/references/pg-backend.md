# PostgreSQL + pgvector backend

The skill's default backend is local SQLite + sqlite-vec. The **PostgreSQL + pgvector** backend is for when you want **cross-device** access — query the same archive from any laptop, phone tunnel, or remote shell — at the cost of a TLS round-trip per query (~280-400ms warm via daemon vs sub-10ms local).

Same `crs` source supports both backends via a Cargo feature flag (`pg-backend`). Default `cargo build --release` produces a sqlite-only binary; `cargo build --release --features pg-backend` produces a PG-routed binary that adds the `pgsearch` / `pgsearchd` subcommands and re-routes `csearch` / `vsearch` / `vsearch-since` / `build` / `embed-missing` through PostgreSQL. The two builds are mutually exclusive at runtime (whichever you build determines the backend); switching is a 10-30s `cargo build`.

## When to use which

| Choose **sqlite** (default) if | Choose **PG+pgvector** if |
|---|---|
| Single device | Multi-device (laptop + iMac + remote shell) |
| Don't want a server | Already have a VPS / cloud box |
| Sub-10ms latency mandatory | OK with 280-400ms via daemon, ~1s direct |
| Privacy-paranoid (archive has credentials) | OK extending trust boundary to that server |

## Architecture

```
Mac (client)                          Internet                     Cloud VPS (server)
─────────────                         ────────                     ─────────────────
~/.claude/projects/*/*.jsonl
       │
       ▼  crs build (launchd 15min)
       │   incremental INSERT
       │
       ├──────────TLS────────────────────────────────────────►  pg-archive-test
       │                                                          (postgres:17+pgvector)
       │                                                            │
       ├──────────TLS────────────────────────────────────────►  msg table
       │   csearch / vsearch / vsearch-since                       (GIN + HNSW indexes)
       │
       └─►  pgsearchd (unix socket daemon)
              holds r2d2 pool size=4
              persistent TLS connections
              ~/Library/Caches/pgsearchd/pgsearchd.sock

network layers:
  ISP / corporate egress (e.g. FortiGate egress rule for tcp/5432)
  Cloud security list (e.g. OCI ingress whitelist 118.163.x.x/32 → tcp/5432)
  TLS cert: Let's Encrypt on your VPS hostname
```

## Server-side setup (one-time)

### 1. PG container with pgvector

```yaml
# /data/pg-archive/docker-compose.yml
services:
  pg:
    image: pgvector/pgvector:pg17
    container_name: pg-archive
    restart: unless-stopped
    env_file: .env
    environment:
      - POSTGRES_USER=archive
      - POSTGRES_DB=archive_main
    volumes:
      - ./data:/var/lib/postgresql/data:Z   # :Z for SELinux; drop on Ubuntu
    ports:
      - '0.0.0.0:5432:5432'                  # public bind, restrict via firewall
    command: >
      postgres
      -c ssl=on
      -c ssl_cert_file=/var/lib/postgresql/data/server.crt
      -c ssl_key_file=/var/lib/postgresql/data/server.key
```

```bash
# .env (chmod 600)
POSTGRES_PASSWORD=<32-char random>
```

### 2. TLS via Let's Encrypt

If you already have a cert for your hostname (e.g. from nginx), reuse it:

```bash
sudo cp -L /etc/letsencrypt/live/<your.domain>/fullchain.pem /data/pg-archive/data/server.crt
sudo cp -L /etc/letsencrypt/live/<your.domain>/privkey.pem  /data/pg-archive/data/server.key
sudo chown 999:999 /data/pg-archive/data/server.{crt,key}
sudo chmod 644 /data/pg-archive/data/server.crt
sudo chmod 600 /data/pg-archive/data/server.key
docker exec pg-archive psql -U archive -d postgres -c 'SELECT pg_reload_conf();'
```

**Renewal hook** (must do this — Let's Encrypt expires every 90 days):

```bash
# /etc/letsencrypt/renewal-hooks/deploy/sync-to-pg.sh
#!/bin/bash
DOMAIN=<your.domain>
TARGET=/data/pg-archive/data
cp -L /etc/letsencrypt/live/$DOMAIN/fullchain.pem $TARGET/server.crt
cp -L /etc/letsencrypt/live/$DOMAIN/privkey.pem $TARGET/server.key
chown 999:999 $TARGET/server.{crt,key}
chmod 600 $TARGET/server.key
docker exec pg-archive psql -U $POSTGRES_USER -d postgres -c 'SELECT pg_reload_conf();'
```

### 3. Create schema

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE msg (
    id          BIGSERIAL PRIMARY KEY,
    session_id  TEXT NOT NULL,
    project     TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    ts          TIMESTAMPTZ,
    role        TEXT,
    tool_name   TEXT,
    content     TEXT,
    content_tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', COALESCE(content,''))) STORED,
    embedding   vector(1024),     -- bge-m3
    importance  SMALLINT,         -- 0-4, since v1.31.0; NULL = not scored yet
    claude_email TEXT DEFAULT NULLIF(current_setting('crs.claude_email', true), ''),  -- v1.35.0
    claude_org   TEXT DEFAULT NULLIF(current_setting('crs.claude_org', true), ''),    -- v1.35.0
    UNIQUE (session_id, seq)
);
CREATE INDEX msg_ts_idx       ON msg (ts);
CREATE INDEX msg_project_idx  ON msg (project, ts);
CREATE INDEX msg_tool_idx     ON msg (tool_name);
CREATE INDEX msg_tsv_idx      ON msg USING GIN  (content_tsv);
CREATE INDEX msg_emb_idx      ON msg USING hnsw (embedding vector_cosine_ops);
CREATE INDEX msg_importance_null ON msg (id) WHERE importance IS NULL;

-- claude_email / claude_org (v1.35.0): which Claude account uploaded the row.
-- crs reads ~/.claude.json (oauthAccount.emailAddress / organizationUuid) and sends
-- them as connect-time settings (libpq options '-c crs.claude_email=…'); the column
-- DEFAULTs pick them up, so all three INSERT sites are tagged with no SQL change.
-- An instance without these columns ignores the settings. Existing instances:
--   ALTER TABLE msg ADD COLUMN IF NOT EXISTS claude_email text;
--   ALTER TABLE msg ADD COLUMN IF NOT EXISTS claude_org text;
--   ALTER TABLE msg ALTER COLUMN claude_email SET DEFAULT NULLIF(current_setting('crs.claude_email', true), '');
--   ALTER TABLE msg ALTER COLUMN claude_org   SET DEFAULT NULLIF(current_setting('crs.claude_org', true), '');
-- (ADD without default, then SET DEFAULT: old rows stay NULL, no table rewrite.)
-- Client-reported, so it is for lookup and catching mistakes, not proof of identity.
-- CRS_NO_ACCOUNT_TAG=1 turns it off. On the Mac the build goes through pgsearchd,
-- so the DAEMON's ~/.claude.json is what gets recorded: restart it after upgrading.

-- importance (v1.31.0). Filled by `crs importance-backfill`, NOT at ingest: there
-- are three separate INSERT INTO msg sites and the rule must live in exactly one
-- place (importance_of() in main.rs). Nullable on purpose — NULL is "not scored
-- yet", 0 is "scored, ordinary"; collapsing them would leave the backfill unable
-- to tell what it had already done. osearch multiplies a row's fused RRF score by
-- 1 + 0.15·min(importance,4): a RE-RANK over rows the legs already returned, so a
-- deliverable can rise above surrounding chatter but nothing unmatched is injected.
-- Scoring is deterministic string rules (no LLM): 3 = a document was written
-- (Write/Edit to .md/.docx/.pptx/.xlsx/.pdf outside /tmp, .claude/jobs, target,
-- node_modules, cache), 2 = an assistant message >400 chars reporting completion,
-- 1 = a user message carrying a standing decision (一律 / 以後 / 定案 / 不要再 …).
-- Backfill batches one multi-row UPDATE … FROM (VALUES …) per chunk; the
-- row-at-a-time first version measured 424s for 2000 rows over the WAN vs 35.7s
-- for 6000 batched.

-- Optional: Chinese csearch via pg_jieba (since v1.24.0). A SIDE TABLE, not a column
-- on msg — backfilling a column would rewrite every bloated msg tuple (4KB embedding)
-- + re-insert HNSW/GIN per row (~130x slower; see README "What's new"). Requires the
-- pg_jieba extension (build the PG image from jaiminpan/pg_jieba; overwrite the bundled
-- Simplified jieba_base.dict with fxsjy/jieba's dict.txt.big for Traditional). csearch's
-- union queries this with plainto_tsquery('jiebacfg', …) — jiebacfg on BOTH sides, never
-- jiebaqry (it over-segments and won't match the dict-mode index).
CREATE EXTENSION IF NOT EXISTS pg_jieba;
CREATE TABLE msg_jieba (
    id bigint PRIMARY KEY REFERENCES msg(id) ON DELETE CASCADE,
    cj tsvector
);
CREATE INDEX msg_jieba_cj_idx ON msg_jieba USING GIN (cj);
CREATE OR REPLACE FUNCTION msg_jieba_sync() RETURNS trigger AS $$
BEGIN
  INSERT INTO msg_jieba(id, cj)
    VALUES (NEW.id, to_tsvector('jiebacfg', coalesce(NEW.content,'')))
  ON CONFLICT (id) DO UPDATE SET cj = EXCLUDED.cj;
  RETURN NEW;
END $$ LANGUAGE plpgsql;
CREATE TRIGGER msg_jieba_sync_aiu AFTER INSERT OR UPDATE OF content ON msg
  FOR EACH ROW EXECUTE FUNCTION msg_jieba_sync();
-- one-time backfill (append-only, ~130K rows/min): 
--   INSERT INTO msg_jieba(id,cj) SELECT id, to_tsvector('jiebacfg',coalesce(content,'')) FROM msg
--   ON CONFLICT (id) DO NOTHING;

-- Optional but recommended: drop noise at insert (added 2026-09-14). A live archive was
-- 54% dead weight: Claude Code metadata events (mode, last-prompt, ai-title, …) that no
-- PG search path ever returns (every query filters role IN ('user','assistant')), plus
-- 67K identical "[THINKING]" placeholders from redacted thinking — each still paid a
-- 4KB embedding + a 4KB HNSW entry. Deleting them once is not enough: crs re-ingests a
-- whole JSONL when its mtime changes (ON CONFLICT DO NOTHING), so they come back. This
-- BEFORE trigger makes the INSERT a no-op for them (the AFTER jieba trigger then never
-- fires). Deliberately a denylist: attachment / system / tool / result carry real content
-- (@-mentioned files, API errors) and are kept even though search does not show them.
CREATE OR REPLACE FUNCTION msg_drop_noise() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.role IN ('last-prompt','permission-mode','agent-setting','mode','queue-operation',
                  'custom-title','ai-title','agent-name','file-history-snapshot','pr-link',
                  'relocated','worktree-state','progress','atis-latch','file-history-delta',
                  'bridge-session','cost-state','history-suppression','frame-link','started',
                  'fork-context-ref','continued-in')
     OR NEW.content ~ '^\[THINKING\]\s*$' THEN
    RETURN NULL;
  END IF;
  -- attachment (v1.32.0): drop ONLY the harness types verified as repetitive
  -- boilerplate; everything else is stored, keeping the rule above for unknown
  -- types. Human input and plan text are protected even if a noise type name
  -- appears inside them; error-bearing types (hook_*_error, diagnostics) are kept.
  IF NEW.role = 'attachment'
     AND NOT (NEW.content LIKE '%"humanTurn":true%'
              OR NEW.content ~ '"type":"(queued_command|text|structured_output|edited_text_file|plan_file_reference)"')
     AND NEW.content ~ ('"type":"(output_style|output_style_instructions|total_tokens_reminder|task_reminder'
                        '|silent_turn_reminder|batching_reminder_sent|deferred_tools_delta|deferred_tools_record'
                        '|agent_listing_delta|skill_listing|mcp_instructions_delta|command_permissions'
                        '|bash_output_audience_note|date_change|date|model|environment|session_context'
                        '|prompt_snapshot|plan_mode|plan_mode_exit|plan_mode_reentry|auto_mode|auto_mode_exit'
                        '|remote_session_change|hook_additional_context|hook_success|hook_cancelled'
                        '|hook_system_message|invoked_skills|credential_org|task_status|workflow_keyword_request'
                        '|thinking_drop|thinking_stripped|read_truncation_notice|compact_file_reference)"') THEN
    RETURN NULL;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER msg_drop_noise_bi BEFORE INSERT ON msg
  FOR EACH ROW EXECUTE FUNCTION msg_drop_noise();
-- New Claude Code event types are NOT dropped until added to the list (safer default:
-- an unknown type is stored, never silently lost). Check periodically:
--   SELECT role, count(*) FROM msg GROUP BY 1 ORDER BY 2 DESC;
--
-- attachment history (2026-09-24). The first version of the rule above left
-- attachment alone, and 87K of them accumulated (18% of msg) — overwhelmingly one
-- per turn of harness state: output_style, total_tokens_reminder, task_reminder,
-- tool/skill listings, system-prompt snapshots. They were never searchable, but
-- embed-missing and distill-missing did not filter on role, so they were embedded
-- and queued for distillation all the same. Briefly the trigger was flipped to an
-- attachment ALLOWLIST; that dropped unknown types by default and contradicted the
-- rule above, so it was reverted to this denylist the same day. What actually fixed
-- the compute cost is the other half: enrichment now filters on the searchable roles
-- (see searchable_roles_sql! in main.rs), so an attachment kept here costs disk and
-- nothing else. 81,959 boilerplate rows were deleted once, with a full copy kept in
-- msg_attachment_purged_20260924 — 44 of them were plan_file_reference (plan text,
-- also on disk under ~/.claude/plans/); restore with
--   INSERT INTO msg (id,session_id,project,seq,ts,role,tool_name,content,importance)
--   SELECT id,session_id,project,seq,ts,role,tool_name,content,importance
--   FROM msg_attachment_purged_20260924 WHERE content LIKE '%plan_file_reference%';

-- Skill distribution (v1.31.0). `crs skill-init` creates these; skills are authored
-- in git and published here, so a correction reaches every machine instead of
-- living in one ~/.claude/skills copy. Two tables because their update rates differ
-- ~280x: the knowledge is 38 KB and changes often, the templates are 15.8 MB and
-- almost never do — fixing one line of a rule must not re-upload 16 MB.
--
-- bytea, NEVER Large Object: `lo` carries its own ACL in pg_largeobject_metadata,
-- which RLS cannot see. The employee deployment (.204) is built entirely on RLS,
-- so an `lo` would be a hole in the wall the rest of that design depends on.
-- owner / visibility are written from day one but carry no policy on a single-user
-- instance; a multi-tenant deploy adds ENABLE/FORCE ROW LEVEL SECURITY plus
--   USING (visibility = 'all' OR pg_has_role(current_user, visibility, 'USAGE'))
-- without any schema change.
CREATE TABLE skill_registry (
    name        TEXT PRIMARY KEY,
    version     TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL,          -- what osearch's skill leg routes on
    payload     BYTEA NOT NULL,         -- JSON {relative path -> file text}; TOAST compresses
    sha256      TEXT NOT NULL,          -- skill-sync skips an unchanged skill on this
    visibility  TEXT NOT NULL DEFAULT 'all',
    owner       TEXT NOT NULL DEFAULT current_user,
    description_embedding vector(1024),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX skill_registry_hnsw ON skill_registry USING hnsw (description_embedding vector_cosine_ops);

CREATE TABLE skill_asset (            -- large / binary files, fetched on demand
    skill_name TEXT NOT NULL REFERENCES skill_registry(name) ON DELETE CASCADE,
    path       TEXT NOT NULL,
    blob       BYTEA NOT NULL,
    sha256     TEXT NOT NULL,          -- content-addressed: unchanged assets are not re-sent
    owner      TEXT NOT NULL DEFAULT current_user,
    PRIMARY KEY (skill_name, path)
);
-- Usage:
--   crs skill-publish ~/.claude/skills/<name>     # git → PG
--   crs skill-phrases <name> "<question>" …       # what people ask; osearch matches the closest
--   crs skill-sync [name]                         # PG → ~/.claude/skill-library (sha-gated)
--   crs skill-get <name> --asset templates/x.docx # one large file, on demand
-- skill-sync writes to ~/.claude/skill-library, deliberately NOT ~/.claude/skills:
-- a synced skill must not silently rejoin the always-loaded description list
-- (14,528 chars for 35 skills) that publishing to PG exists to relieve. osearch
-- prints a `📌 現成 SOP` pointer when a skill (or one of its phrases) is within distance 0.36 — a pointer
-- only; nothing is fetched or executed automatically, and sha256 is verified on
-- every fetch with `..`/absolute paths refused.

CREATE TABLE ingest_state (
    file_path TEXT PRIMARY KEY,
    mtime DOUBLE PRECISION NOT NULL,
    lines BIGINT NOT NULL
);
```

### 4. Network whitelist

Choose your stack:

| Layer | What to open |
|---|---|
| Cloud security list (AWS / OCI / GCP) | Ingress `<your home IP>/32 → tcp/5432` |
| OS firewall (firewalld / ufw / iptables) | Same — usually mirror cloud rule |
| Corporate egress (FortiGate / Cisco / Palo Alto) | Outbound tcp/5432 allowed from your office IP |

For dynamic home IPs: use a DDNS hostname instead, then either (a) refresh cloud rule via a cron, or (b) skip IP whitelist and rely on TLS + strong password + fail2ban.

## Client-side setup (each machine)

### 1. Build `crs` for PG mode

Connection details are read from env vars (no hardcoded credentials in the source — that would publish your password to whoever clones the repo). Either set `CRS_PG_URL` to a full libpq connection string, or set the components individually:

```bash
export CRS_PG_HOST=arcana.example.com
export CRS_PG_PORT=5432
export CRS_PG_USER=archive
export CRS_PG_DB=archive_main
export CRS_PG_PASSWORD='<the 32-char password>'
# OR (overrides all above):
export CRS_PG_URL='host=arcana.example.com port=5432 user=archive password=<...> dbname=archive_main sslmode=require'
```

`CRS_PG_PASSWORD` is **required** when feature is enabled — `crs` will refuse to start without it. The other components have safe defaults (`localhost` / `5432` / `archive` / `archive_main`).

Build:

```bash
cd ~/claude-archive/crs
cargo build --release --features pg-backend
# binary at target/release/crs — now has Pgsearch + Pgsearchd subcommands

# Or use the installer:
cd <skill>/scripts && ./install.sh --with-pg
```

Verify the build picked up the feature:

```bash
crs --help | grep pgsearch
# should list: pgsearch, pgsearchd
```

### 2. Daemon (avoids ~700ms TLS handshake per query)

The `pgsearchd` subcommand listens on `~/Library/Caches/pgsearchd/pgsearchd.sock` (chmod 600) and holds an r2d2 pool of pre-warmed TLS connections to PG. Every `csearch` / `vsearch` / `pgsearch` invocation auto-detects the socket and tunnels its query through it — saving the ~700ms TLS handshake on every run. Without the daemon each query reconnects fresh; the binary still works, just slower.

```bash
# Run foreground to test (Ctrl-C to stop)
crs pgsearchd

# launchd plist for KeepAlive on macOS — install.sh --with-pg writes this
# template into ~/Library/LaunchAgents/com.<USERNAME>.pgsearchd.plist:
#   <key>EnvironmentVariables</key><dict>
#     <key>CRS_PG_HOST</key><string>arcana.example.com</string>
#     <key>CRS_PG_PASSWORD</key><string>...</string>
#   </dict>
# Edit the placeholders, then:
launchctl load ~/Library/LaunchAgents/com.<USERNAME>.pgsearchd.plist
```

Daemon listens on `$XDG_CACHE_HOME/pgsearchd/pgsearchd.sock` (defaults to `~/Library/Caches/...` on macOS, `~/.cache/...` on Linux), chmod 600.

### 3. Build cron (same plist as sqlite — re-points to PG-built binary)

`com.<USERNAME>.claude-archive.plist` runs `crs build` every 15 min. When `crs` is built with `--features pg-backend`, that subcommand writes to PG instead of local sqlite — same plist, different binary behavior.

#### Build path: daemon pool vs `CRS_BUILD_DIRECT`

A pg-backend `crs build` reaches PG one of two ways — pick by whether a build daemon is available:

| Mode | When | How writes happen |
|------|------|-------------------|
| **Daemon pool** (default, v1.20.0) | Host runs `pgsearchd` (normal Mac dev setup) | Build sends typed RPCs (`ingest_rows`, `embed_select/update`, …) over the unix socket; **zero** direct PG connections — it borrows the daemon's resident, keepalive'd r2d2 pool. No-fallback by design: daemon unreachable ⇒ build errors (the plist `KeepAlive` keeps pgsearchd up). Socket owner must equal the build user. |
| **`CRS_BUILD_DIRECT=1`** (v1.21.0) | No build daemon — containers / cron agents / a Mac you don't want to run pgsearchd on | Build connects **straight to PG** via `AsyncPg` (tokio-postgres). Every op is `tokio::time::timeout(30s)` + reconnect-retry (userspace deadline — survives macOS's missing `TCP_USER_TIMEOUT` and WAN drops where the sync client would hang in `SSLRead`). Batched `INSERT` / `UPDATE … FROM (VALUES …)`, one round trip per 100 rows. cfg-gated to unix; the search path is untouched. |

> The containerized daily-ci-agent uses `CRS_BUILD_DIRECT=1` (it has no pgsearchd — see [cloud-deployment.md](cloud-deployment.md)). On a Mac dev box, prefer the daemon pool (pgsearchd is already running for `csearch`/`vsearch`); only set `CRS_BUILD_DIRECT=1` if you deliberately don't run the daemon.

### 4. Initial seed

Two paths:

**A. From scratch** (no prior sqlite archive): just let `crs build` run via cron. Will start from empty, ingest current jsonl files. Slow first time (~10 rows/sec via TLS) but only matters first run.

**B. Migrate from existing sqlite** (recommended if you have months of data):

```bash
# 1. scp sessions.db to server
rsync -avP ~/claude-archive/sessions.db <server>:/data/pg-archive/import/

# 2. Run migration script on server (faster than streaming over network)
#    Reads sqlite locally, INSERTs to local PG over docker-proxy.
#    Script: see references/pg-migration.py (handles NUL bytes + bad ts + 1024d vec decode)
ssh <server> 'python3 /data/pg-archive/migrate.py'

# 3. Seed ingest_state with current Mac file mtimes (so build doesn't re-scan)
~/claude-archive/pgsearch/.venv/bin/python <<'PYEOF'
import os, pathlib, psycopg2.extras, psycopg2
root = pathlib.Path.home() / ".claude/projects"
rows = [(str(j), j.stat().st_mtime, 0)
        for d in root.iterdir() if d.is_dir()
        for j in d.glob("*.jsonl")]
conn = psycopg2.connect(host="<your.domain>", port=5432, user="archive",
                        password="<pw>", dbname="archive_main", sslmode="require")
psycopg2.extras.execute_values(
    conn.cursor(),
    "INSERT INTO ingest_state (file_path, mtime, lines) VALUES %s "
    "ON CONFLICT (file_path) DO UPDATE SET mtime = EXCLUDED.mtime", rows)
conn.commit()
PYEOF
```

### 5. Verify

```bash
# Daemon up
launchctl list | grep pgsearchd
tail -5 ~/claude-archive/pgsearchd.log
# Expect: "pgsearchd: pool warmed (4 conns) in NNms"

# End-to-end FTS
csearch "any keyword you've used before" | head -3

# End-to-end vec (paraphrase that wouldn't FTS-match)
vsearch "上次卡很久那個 bug 怎麼解的" | head -3

# Cron writing to PG
tail -f ~/claude-archive/build.log
# Wait 15 min, expect: "+N rows" lines if jsonl changed
```

## Performance numbers (real-world, 2026-05-14, Mac → Singapore arcana.boo, ~50ms RTT)

| Operation | Sqlite (local) | PG via daemon | PG direct (--no-daemon) |
|---|---|---|---|
| csearch (FTS / pg_fts) cold | <50ms | ~700ms | ~1100ms |
| csearch warm | <10ms | ~280ms | ~970ms |
| vsearch (vec + Ollama embed) cold | ~600ms | ~500ms (after pre-warm) | ~1100ms |
| vsearch warm | ~150ms | **~380-500ms** | ~970ms |
| pgsearch --hybrid warm | n/a | ~600-800ms | ~1500ms |
| build incremental (100 new rows) | ~1s | ~10s | ~10s |
| embed-missing (8 workers) | ~50/s | ~5/s | ~5/s |

Daemon JSON breakdown via `crs pgsearch --vec --json '...'`:

```
source=daemon   connect=  1ms  query= 380ms      ← unix socket → pre-warmed pool
source=direct   connect=613ms  query= 390ms      ← every call: fresh TLS handshake
```

Daemon path saves the ~700ms handshake per query; the remaining ~380ms is Ollama bge-m3 embed (~150ms) + PG HNSW search + network round-trip. Cold path costs you the warm-up (Ollama loads model into memory, HNSW pages in).

## Failure modes / rollback

| Symptom | Likely cause | Fix |
|---|---|---|
| `connection refused` on daemon socket | daemon not running | `launchctl load com.jrjohn.pgsearchd.plist` |
| `connection refused` on direct PG | cloud security list / FG egress dropped | check ingress rule + corporate egress for tcp/5432 |
| `TLS handshake error: certificate verify failed` | Let's Encrypt cert expired | renew + run deploy hook (sec 2 above) |
| `relation "msg" does not exist` | schema not created on new db | re-run sec 3 SQL |
| build cron stuck / no new rows | ingest_state mtime gate | inspect: `SELECT * FROM ingest_state ORDER BY mtime DESC LIMIT 5` |
| every query slow even via daemon | pool connection died, daemon not reconnecting fast enough | restart daemon; pool max_lifetime default 30min should self-heal |
| `error retrieving column 0: error deserializing column 0` | NULL `ts` returned to non-Option type | already fixed in current code; if seeing this, you have stale binary |

**Full rollback to sqlite**: `git checkout` an earlier `crs` source where main.rs uses rusqlite paths, `cargo build --release`, daemon stays down (it's PG-specific). Mac sqlite at `~/claude-archive/sessions.db` is read-only after migration — you'd need to re-enable launchd build to populate. Easier path: migrate forward (which is what `crs build` already does for PG).

## Security trade-offs you accepted by going PG

Things that **moved out** of trust boundary "Mac only":

- All credentials/secrets ever pasted into chat (now query-able remotely)
- All conversation content
- All tool_use Bash commands + tool_result outputs

Things mitigating that:

- TLS 1.3 with Let's Encrypt cert (encrypts in transit)
- IP whitelist at cloud level (prevents random scanner)
- 32-char password (prevents brute force)
- Source IP also gated at corporate egress (FortiGate or equivalent)

Things that **don't** mitigate (consider before storing real credentials):

- Compromise of cloud account / server SSH = full archive
- Side-channel: any other container on same docker host could connect
- Phishing of your home/office static IP via BGP hijack (rare but possible)

If you also run an LLM agent (e.g. ZeroClaw, Claude Code with shell access) **on the same server**, it has direct access to the archive — keep this in mind for prompt injection vectors.

## Files & paths reference

```
Server side:
  /data/pg-archive/                       compose root
  /data/pg-archive/docker-compose.yml
  /data/pg-archive/.env                   POSTGRES_PASSWORD
  /data/pg-archive/data/                  postgres data dir (volume mount)
  /data/pg-archive/data/server.{crt,key}  Let's Encrypt cert (copied here)

Client side:
  ~/claude-archive/crs/                   Rust source
  ~/claude-archive/crs/target/release/crs single binary
  ~/Library/LaunchAgents/com.jrjohn.pgsearchd.plist
  ~/Library/LaunchAgents/com.jrjohn.claude-archive.plist
  ~/Library/Caches/pgsearchd/pgsearchd.sock
  ~/claude-archive/build.log              cron output
  ~/claude-archive/pgsearchd.log          daemon output
```


## Episode layer (`msg_episode`, v1.33.0)

`msg_distilled` = one message's facts (a search index). `msg_episode` = one event read across a conversation (something a person can act on). Both are owner-scoped with the same `rbac_hier` RLS policy.

| column | meaning |
|---|---|
| `session_id`, `seq_from`, `seq_to`, `ts_from`, `ts_to` | where in the transcript the event lives |
| `kind` | `incident` / `procedure` / `decision` / `pending` |
| `symptom`, `root_cause`, `fix`, `outcome`, `lesson` | the event |
| `evidence`, `verified` | a quote and whether it is really in the transcript (`exact` / `partial` / `missing`) |
| `summary_embedding`, `summary_tsv` | the osearch episode leg |

`dead_ends` (JSONB, ver 2) = what was really tried and failed: `tried`, `why`, `instead`, `when`, `seq`, `date`. The extractor now also reads commands and shortened results, about twice the input. Rows must point at a real `seq`; after 90 days the card says "may have changed" instead of "don't". A database made before ver 2 needs one `crs episode-missing --dry-run` to add the column, or the episode leg returns nothing.

Passwords: each one is given a name before the transcript is sent (`SecretNames`), and the stored card has the address of the shortest row that states it, plus the command that prints that row: `crs at <session_id> <seq>`. Put the core of any shared password in `~/.config/crs/secret-literals.txt` (0600); the whole word around it is masked.

Long rows: osearch and vsearch show 40 characters of the opening, then the two parts of the message that share most with the question (`best_excerpt`), and `crs at <row id>` when anything was left out. Until 2026-12-31 rows were cut at 200 characters from the start: on four questions osearch had the right message in the top ten every time and showed the answer in none; now in all four. Ranking is unchanged.

osearch shows the best card first when its distance is below 0.34 (`CRS_CARD_FIRST=0` turns it off). 37 incidents, k=10: MRR 0.608 → 0.753, success 0.811 → 0.838.

`episode_state(session_id, seq_done)` records how far each session has been read, so a session that continues later only sends its new part.

```bash
crs episode-missing --session <id>            # one session, now
crs episode-missing --dry-run                 # what tonight would send
crs episode-missing --max-sessions 30 --days 90 --project-prefix=-Users-$(id -un)
```

Env: `CRS_EPISODE_MODEL` (default `sonnet`), `CRS_EPISODE_MAX_OUTPUT` (output-token budget per run, default 200000), `CRS_EPISODE_TIMEOUT` (per call, default 900s), `CRS_CLAUDE_BIN`.
`claude -p` is run in an empty temp directory with `--no-session-persistence` and `--setting-sources project`: no user hooks, no tools, and no transcript — otherwise the extraction itself would be archived and become next night's input.
A failed call (`is_error`, timeout, non-JSON) leaves `seq_done` untouched; the session is retried the next night.

## Smaller vector indexes (`halfvec`, capped copies, v1.36.0)

An HNSW search jumps to about a thousand scattered pages. Once the index no longer fits in
memory those jumps hit the disk (measured: 40% of `msg_distilled_hnsw` page reads missed
shared buffers). Two changes shrink it to about a third: 16-bit numbers, and at most 10
copies of one text.

**Why cap copies.** 13% of embedded rows repeated an earlier text, one of them 7,282 times
("no output", "ok"). Identical vectors link only to each other, so parts of the graph become
unreachable at any `ef_search` (pgvector issue #1094). In a test with 80 heavily repeated
texts and 317 queries, the nearest text was missed 34 times with every copy indexed, 19 with
`m=24, ef_construction=200`, and 0 with at most 10 copies. No row is deleted; word search
still finds every copy.

```sql
SET statement_timeout = 0; SET deadlock_timeout = '1h';   -- lose no build to a short DDL
SET maintenance_work_mem = '2GB'; SET max_parallel_maintenance_workers = 1;
ALTER TABLE msg ADD COLUMN emb_dup boolean;               -- set lock_timeout, retry
-- mark copies 11 and up, 1,000 ids per transaction:
--   row_number() OVER (PARTITION BY md5(content) ORDER BY id) > 10, embedding IS NOT NULL
CREATE INDEX CONCURRENTLY msg_emb_text_idx ON msg (md5(content))
  WHERE embedding IS NOT NULL AND emb_dup IS NOT TRUE;    -- the trigger's lookup
CREATE FUNCTION msg_cap_copies() RETURNS trigger LANGUAGE plpgsql AS $f$
BEGIN
  IF NEW.embedding IS NOT NULL AND NEW.emb_dup IS NOT TRUE AND (SELECT count(*) FROM (
       SELECT 1 FROM msg WHERE md5(content) = md5(NEW.content) AND embedding IS NOT NULL
          AND emb_dup IS NOT TRUE AND id <> NEW.id LIMIT 10) c) >= 10 THEN
    NEW.emb_dup := true;
  END IF;
  RETURN NEW;
END $f$;
CREATE TRIGGER msg_cap_copies_biu BEFORE INSERT OR UPDATE OF embedding ON msg
  FOR EACH ROW EXECUTE FUNCTION msg_cap_copies();
CREATE INDEX CONCURRENTLY msg_emb_dedup_idx ON msg
  USING hnsw ((embedding::halfvec(1024)) halfvec_cosine_ops) WHERE emb_dup IS NOT TRUE;
```

`msg_distilled` gets the same with `distill_text` / `summary_embedding`, the trigger on
`INSERT OR UPDATE OF summary_embedding, distill_text`, and the index `msg_distilled_dedup_idx`.

- Run it one at a time, on an idle host. A failed build leaves an invalid index: drop it.
  Marking wakes autovacuum, and the next index build waits for it to finish.
- Upgrade every client to v1.36.0 first: older ones run table-locking DDL every 15 minutes.
- Restart `pgsearchd` afterwards: it checks for the index once per process.
- Measuring: `osearch-eval` asks the running `pgsearchd`. To compare two builds, start each
  daemon under its own `HOME`, and check `pg_stat_user_indexes.idx_scan` moved.
- Drop the full-size index only after every client is on v1.36.0; older ones have no other.

### Two small indexes for the 15-minute jobs

Without them, "which rows still need an embedding" and "which rows carry an image" each read
the whole table (74 to 109s on 1M rows), every 15 minutes, and slow every search meanwhile.

```sql
CREATE INDEX CONCURRENTLY msg_embed_pending ON msg(id)
  WHERE embedding IS NULL AND length(content) >= 5 AND role IN ('user', 'assistant');
CREATE INDEX CONCURRENTLY msg_has_image ON msg(id) WHERE content LIKE '%[IMG:%';
```
