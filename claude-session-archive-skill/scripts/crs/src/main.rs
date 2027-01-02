// crs — Rust port of claude-session-archive Python helpers.
//
// Subcommands:
//   build         JSONL → SQLite (or PG with --features pg-backend) incremental ingest
//   csearch       FTS5 lexical search
//   vsearch       semantic KNN search (over msg_vec)
//   vsearch-since time-bounded vsearch (used by gen-recent)
//   gen-recent    replace gen-recent-context.sh (skip-guard + vsearch + write file)
//   embed-missing parallel backfill of msg → msg_vec (replaces embed_parallel.py)
//   embed-text    debug helper — embed one string and print first 5 dims
//   doctor        health check (tooling / DB / schedule / hooks / Ollama / stale)
//   prune-vec     drop msg_vec rows whose rowid no longer exists in msg
//
// Optional with --features pg-backend (see references/pg-backend.md):
//   pgsearch      Query remote PG+pgvector (auto-uses pgsearchd daemon if running)
//   pgsearchd     Run pgsearch daemon (persistent r2d2 connection pool over unix socket)

use anyhow::{Context, Result, anyhow, bail};
use base64::Engine as _;
use chrono::{Local, Utc};
use clap::{Parser, Subcommand};
use rusqlite::{Connection, OpenFlags, params};
use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::env;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::SystemTime;

const OLLAMA_URL_DEFAULT: &str = "http://localhost:11434/api/embed";

fn ollama_url() -> String {
    // Env override priority: CRS_OLLAMA_URL (full URL incl. /api/embed)
    //   > OLLAMA_HOST (host root, append /api/embed)
    //   > default localhost. Lets containerized deploys point at e.g. http://ollama:11434
    if let Ok(u) = std::env::var("CRS_OLLAMA_URL") { return u; }
    if let Ok(h) = std::env::var("OLLAMA_HOST") {
        let trimmed = h.trim_end_matches('/');
        return format!("{}/api/embed", trimmed);
    }
    OLLAMA_URL_DEFAULT.to_string()
}
// Optional bearer token for an authenticated embed proxy (e.g. https://arcana.boo/embed/).
// Unset = no header, identical to previous behaviour.
fn ollama_post(client: &reqwest::blocking::Client, url: &str) -> reqwest::blocking::RequestBuilder {
    let rb = client.post(url);
    match std::env::var("CRS_OLLAMA_TOKEN") {
        Ok(t) if !t.is_empty() => rb.bearer_auth(t),
        _ => rb,
    }
}
const MODEL: &str = "bge-m3";
const VEC_DIM: usize = 1024;

// ─────────────────────────── CLI ───────────────────────────

#[derive(Parser)]
#[command(name = "crs", about = "Rust port of claude-session-archive helpers")]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// Incremental JSONL → SQLite ingest (replaces build.py)
    Build {
        /// Skip the post-ingest embed step
        #[arg(long)]
        no_embed: bool,
        /// Skip the post-ingest auto_recent refresh
        #[arg(long)]
        no_refresh: bool,
        /// Embed-missing parallelism
        #[arg(long, default_value = "8")]
        workers: usize,
        /// Comma-separated project-name prefixes to constrain the post-ingest
        /// embed-missing phase. Without this, embed-missing picks every
        /// row with embedding IS NULL globally (cross-host contention).
        /// Example for Mac:     '-Users-jrjohn'
        /// Example for bluesea: '-root,-workspace-arcana-book,-data'
        #[arg(long = "project-prefix")]
        project_prefix: Option<String>,
    },
    /// FTS5 lexical search
    Csearch {
        query: String,
        project: Option<String>,
        #[arg(long, default_value = "20")]
        limit: usize,
        /// Exclude image_ocr rows from results (default: include with rank de-emphasis)
        #[arg(long = "no-img")]
        no_img: bool,
        /// Truncate to 180-char snippet per hit. Use for credential / short-token lookups
        /// where full content is noise. Default since v1.17 is full content.
        #[arg(long)]
        snippet: bool,
        /// Deprecated since v1.17 — full is now the default, this flag is a no-op kept
        /// for backwards compat with old scripts / docs.
        #[arg(long)]
        full: bool,
        /// Prefix each hit with `id=<rowid> sid=<session_id[..8]>` for level-2 drill-down
        #[arg(long = "with-id")]
        with_id: bool,
    },
    /// Semantic KNN search
    Vsearch {
        query: String,
        project: Option<String>,
        #[arg(long, default_value = "10")]
        limit: usize,
        /// Exclude image_ocr rows from results (default: include with rank de-emphasis)
        #[arg(long = "no-img")]
        no_img: bool,
    },
    /// Time-bounded semantic search (used by gen-recent)
    VsearchSince {
        #[arg(long)]
        query: String,
        #[arg(long)]
        project: String,
        #[arg(long, default_value = "48")]
        hours: i64,
        #[arg(long, default_value = "10")]
        limit: usize,
        #[arg(long = "min-len", default_value = "30")]
        min_len: usize,
        #[arg(long = "max-len", default_value = "600")]
        max_len: usize,
        #[arg(long = "max-distance", default_value = "0.65")]
        max_distance: f64,
        #[arg(long = "max-snippet", default_value = "180")]
        max_snippet: usize,
        #[arg(long, default_value = "400")]
        knn: usize,
    },
    /// Replace gen-recent-context.sh — skip-guard + vsearch + write auto_recent.md
    GenRecent {
        #[arg(long)]
        force: bool,
    },
    /// Parallel embed of unembedded msg rows
    EmbedMissing {
        #[arg(long, default_value = "8")]
        workers: usize,
        #[arg(long, default_value = "0")]
        limit: usize,
        /// Comma-separated project-name prefixes to constrain which rows to
        /// embed. Without this, picks every msg with embedding IS NULL.
        #[arg(long = "project-prefix")]
        project_prefix: Option<String>,
    },
    /// Embed one string and print first 5 dims (debug helper)
    EmbedText { text: String },
    /// Create the msg_distilled side table + indexes + owner-based RLS (idempotent). (pg-backend)
    #[cfg(feature = "pg-backend")]
    DistillInit,
    /// Score msg rows that have no importance yet (deliverable / completion /
    /// decision signals) so osearch can lift them above surrounding chatter.
    /// Deterministic string rules, no LLM. (pg-backend)
    #[cfg(feature = "pg-backend")]
    ImportanceBackfill {
        /// 0 = all remaining
        #[arg(long, default_value = "0")]
        limit: usize,
        #[arg(long = "project-prefix")]
        project_prefix: Option<String>,
    },
    /// Create skill_registry + skill_asset (idempotent). (pg-backend)
    #[cfg(feature = "pg-backend")]
    SkillInit,
    /// Publish a skill directory: text knowledge → skill_registry (embedded for
    /// osearch's skill leg), large/binary files → skill_asset (skipped when the
    /// sha is unchanged). (pg-backend)
    #[cfg(feature = "pg-backend")]
    SkillPublish {
        /// Skill directory containing SKILL.md
        dir: String,
        /// 'all', or a role name once .204 enforces RLS on this table
        #[arg(long, default_value = "all")]
        visibility: String,
    },
    /// Print stored rows in full: `at <row id>` as search results give it, or
    /// `at <session id> <number>…` as cards give it. (pg-backend)
    #[cfg(feature = "pg-backend")]
    At {
        #[arg(value_name = "ROW_ID|SESSION")]
        session: String,
        seqs: Vec<i32>,
    },
    /// Set the short questions a published skill answers; osearch compares each one
    /// with what was asked. Replaces the skill's previous set. (pg-backend)
    #[cfg(feature = "pg-backend")]
    SkillPhrases {
        /// Published skill name
        name: String,
        /// One question per argument, worded the way people ask it
        #[arg(required = true)]
        phrases: Vec<String>,
    },
    /// Fetch published skills into ~/.claude/skill-library (sha-gated: unchanged
    /// skills are not re-downloaded). Never writes into ~/.claude/skills. (pg-backend)
    #[cfg(feature = "pg-backend")]
    SkillSync {
        /// Only this skill (default: all)
        name: Option<String>,
    },
    /// Fetch one large asset (template, .docx …) on demand. (pg-backend)
    #[cfg(feature = "pg-backend")]
    SkillGet {
        name: String,
        #[arg(long)]
        asset: String,
    },
    /// List published skills. (pg-backend)
    #[cfg(feature = "pg-backend")]
    SkillList,
    /// Find recurring work that no published skill covers — a CANDIDATE LIST for
    /// a human to judge, never a generated skill. Clusters one representative per
    /// document-producing session and reports groups that span several days with
    /// no SOP nearby. (pg-backend)
    #[cfg(feature = "pg-backend")]
    SkillSuggest {
        /// How many distinct subjects (filenames / similar asks) make it "recurring"
        #[arg(long, default_value = "2")]
        min_count: usize,
        /// How many distinct days it must span (1 burst of work is not a procedure)
        #[arg(long, default_value = "2")]
        min_days: usize,
        /// Cosine distance within which two tasks count as the same kind
        #[arg(long, default_value = "0.35")]
        radius: f64,
        /// A skill this close already covers the cluster. Stricter than osearch's
        /// 0.62 pointer cut-off on purpose: here a false "covered" HIDES a real
        /// candidate, and at 0.62 a single published skill was silently absorbing
        /// eleven unrelated clusters simply by being the only thing to be nearest to.
        #[arg(long, default_value = "0.45")]
        covered: f64,
        /// Look back this many days (0 = all history)
        #[arg(long, default_value = "180")]
        days: i64,
    },
    /// Print the episode cards closest in meaning to a sentence, or nothing when none is close.
    /// Cheap enough for every prompt: one embedding, one small index, no full search. (pg-backend)
    #[cfg(feature = "pg-backend")]
    CardNear {
        text: String,
        /// Only cards at most this far (cosine distance). Read by hand on 260 real prompts
        /// (2026-12-31): under 0.33 nearly every card fits, from 0.33 to 0.36 about half do not.
        #[arg(long, default_value_t = 0.33)]
        max: f64,
        #[arg(long, default_value_t = 2)]
        limit: usize,
        /// Cards already listed in this file are skipped; the ones printed are added to it
        #[arg(long)]
        seen: Option<std::path::PathBuf>,
        /// Give up after this many seconds with exit code 124 (0 = never)
        #[arg(long, default_value_t = 0)]
        timeout: u64,
    },
    /// Count recent episode cards and flag any that still seem to show a password.
    /// Prints counts and card ids only, never the text; exit code 3 if any is flagged. (pg-backend)
    #[cfg(feature = "pg-backend")]
    EpisodeCheck {
        /// Cards made within this many hours
        #[arg(long, default_value_t = 24)]
        hours: i64,
    },
    /// Extract EVENTS (symptom → cause → fix → outcome → lesson) from quiet sessions
    /// with Claude (`claude -p`), verify each quote against the transcript, mask
    /// secrets, embed, store in msg_episode. Resumable per session. (pg-backend)
    #[cfg(feature = "pg-backend")]
    EpisodeMissing {
        /// Sessions per run, newest first.
        #[arg(long, default_value = "30")]
        max_sessions: usize,
        /// Only sessions whose last message is within this many days.
        #[arg(long, default_value = "90")]
        days: i64,
        /// A session counts as finished after this many quiet hours.
        #[arg(long, default_value = "6")]
        idle_hours: i64,
        /// Process exactly this session (ignores days/idle).
        #[arg(long)]
        session: Option<String>,
        #[arg(long = "project-prefix")]
        project_prefix: Option<String>,
        /// Show what would be sent, call nothing, write nothing.
        #[arg(long)]
        dry_run: bool,
    },
    #[cfg(feature = "pg-backend")]
    DistillMissing {
        #[arg(long, default_value = "2")]
        workers: usize,
        #[arg(long, default_value = "0")]
        limit: usize,
        /// Comma-separated project-name prefixes — same semantics as embed-missing.
        #[arg(long = "project-prefix")]
        project_prefix: Option<String>,
    },
    /// orient→recall→pin upgrade-chain search: union of distilled-KNN (orient) +
    /// raw vsearch (recall) + raw csearch (pin), drilled back to raw msg. (pg-backend)
    #[cfg(feature = "pg-backend")]
    Osearch {
        query: String,
        /// Explicit project override (beats auto-extraction).
        project: Option<String>,
        #[arg(long, default_value = "10")]
        limit: usize,
        #[arg(long = "no-img")]
        no_img: bool,
        #[arg(long = "with-id")]
        with_id: bool,
        /// Manual since override in relative hours (beats auto date-extraction).
        #[arg(long)]
        since: Option<i64>,
        /// Output for prompt-injection hooks: drop tool output, non-dialogue rows
        /// and earlier injected lookups; put conclusions before tool calls.
        #[arg(long = "for-prompt")]
        for_prompt: bool,
    },
    /// Baseline RAG eval: precision@k / recall@k / MRR of osearch vs an automated
    /// pg_fts ∩ metadata ground-truth oracle over a query set. (pg-backend)
    #[cfg(feature = "pg-backend")]
    OsearchEval {
        #[arg(long, default_value = "eval/queryset.json")]
        queryset: String,
        #[arg(long, default_value = "15")]
        k: usize,
        /// "osearch" (baseline, no filters) or "osearch-selfquery" (auto-extract date/project).
        #[arg(long, default_value = "osearch")]
        variant: String,
    },
    /// OCR image content blocks referenced by [IMG:<sha>] sentinels in msg.content,
    /// inserting results into image_ocr_cache + image_ocr. Mirrors embed-missing.
    #[cfg(feature = "pg-backend")]
    OcrMissing {
        #[arg(long, default_value = "2")]
        workers: usize,
        #[arg(long, default_value = "0")]
        limit: usize,
        /// Comma-separated project-name prefixes — same semantics as
        /// embed-missing. Limits OCR to rows whose jsonl is on the
        /// local filesystem (Mac vs bluesea split).
        #[arg(long = "project-prefix")]
        project_prefix: Option<String>,
    },
    /// Health check — verify install state, schedule, hooks, model, DB consistency
    Doctor,
    /// Prune stale rowids from msg_vec (rowid present in msg_vec but not in msg)
    PruneVec {
        /// Show what would be deleted without modifying the DB
        #[arg(long)]
        dry_run: bool,
    },
    /// Query remote PG+pgvector. Auto-uses daemon if running. (pg-backend feature)
    #[cfg(feature = "pg-backend")]
    Pgsearch {
        query: String,
        /// Lexical FTS (default if no mode flag)
        #[arg(long)]
        fts: bool,
        /// Vector semantic (Ollama bge-m3 1024d)
        #[arg(long)]
        vec: bool,
        /// RRF hybrid (vec 0.7 + fts 0.3)
        #[arg(long)]
        hybrid: bool,
        #[arg(long, default_value = "10")]
        limit: usize,
        /// JSON output instead of formatted
        #[arg(long)]
        json: bool,
        /// Skip daemon, force direct TLS connection
        #[arg(long)]
        no_daemon: bool,
        /// Exclude image_ocr rows from results (default: include with rank de-emphasis)
        #[arg(long = "no-img")]
        no_img: bool,
    },
    /// Run pgsearch daemon (r2d2 connection pool over unix socket). (pg-backend + unix)
    #[cfg(all(feature = "pg-backend", unix))]
    Pgsearchd {
        /// Pool size (default 4)
        #[arg(long, default_value = "4")]
        pool_size: u32,
        /// Foreground mode (don't detach). Default behavior.
        #[arg(long, hide = true)]
        foreground: bool,
    },
}

// ─────────────────────────── helpers ───────────────────────────

fn home() -> PathBuf {
    dirs::home_dir().expect("$HOME unresolved")
}

fn db_path() -> PathBuf {
    if let Ok(p) = env::var("CRS_DB") {
        if !p.is_empty() {
            return PathBuf::from(p);
        }
    }
    home().join("claude-archive/sessions.db")
}

/// Register sqlite-vec as an auto-extension. Called once at process start.
/// After this, every new sqlite3 Connection auto-loads vec0 — no dylib at runtime.
fn register_vec_extension() {
    use rusqlite::ffi::{sqlite3, sqlite3_api_routines, sqlite3_auto_extension};
    use std::sync::Once;
    type EntryPoint = unsafe extern "C" fn(
        *mut sqlite3,
        *mut *mut std::os::raw::c_char,
        *const sqlite3_api_routines,
    ) -> std::os::raw::c_int;
    static REG: Once = Once::new();
    REG.call_once(|| unsafe {
        let f: EntryPoint = std::mem::transmute(sqlite_vec::sqlite3_vec_init as *const ());
        sqlite3_auto_extension(Some(f));
    });
}

fn open_db_with_vec() -> Result<Connection> {
    register_vec_extension();
    let conn = Connection::open_with_flags(
        db_path(),
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX | OpenFlags::SQLITE_OPEN_URI,
    )
    .with_context(|| format!("opening {}", db_path().display()))?;
    conn.pragma_update(None, "mmap_size", 536_870_912i64)?;
    conn.pragma_update(None, "cache_size", -524_288i64)?;
    conn.execute_batch(
        "CREATE VIRTUAL TABLE IF NOT EXISTS msg_vec USING vec0(embedding float[1024] distance_metric=cosine)",
    )?;
    Ok(conn)
}

#[cfg(not(feature = "pg-backend"))]
fn open_db_readonly() -> Result<Connection> {
    let conn = Connection::open_with_flags(
        db_path(),
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    conn.pragma_update(None, "mmap_size", 536_870_912i64)?;
    Ok(conn)
}

#[derive(Deserialize)]
struct EmbedResponse {
    embeddings: Vec<Vec<f32>>,
}

// The roles search can ever return: every csearch / vsearch / osearch leg filters
// msg on exactly this (image_ocr hits come from their own table). Embedding or
// distilling any other role is compute that no query will ever surface.
//
// Until 2026-09-24 neither embed-missing nor distill-missing filtered on role.
// Measured then: 16,473 rows already distilled that search can never return
// (~64 GPU-hours on the Mac mini at ~14 s/row), and 19,233 more — system
// 17,837, attachment 1,391, result 5 — waiting in its queue, 11% of it.
//
// A macro rather than a const because format! only accepts a string literal and
// concat! only accepts literals; this is the one place the list is written for
// enrichment, so it cannot drift between the three embed paths and distill.
#[allow(unused_macros)]
macro_rules! searchable_roles_sql { () => { "role IN ('user', 'assistant')" } }

// Which rows are worth DISTILLING (v1.33.0, 2026-10-27). Harness notices and
// one-line replies carry no proposition; the model squeezes out a "fact" anyway,
// so they never showed up as empties — they just cost GPU.
//
// Tool rows are KEPT, by measurement. 71% of distill work is tool calls (35.6%)
// and tool output (35.5%), so dropping them was the obvious saving. osearch-eval
// with the orient leg filtered (CRS_ORIENT_NO_TOOLS) against both question sets
// (the incident set is private — built from real sessions, kept out of the repo),
// k=15, recall:
//                         keep tools   no tool output   no tool rows
//   incident-queryset(37)    0.838         0.865            0.838
//   queryset (15)            0.251         0.220            0.202
// The gate was "neither set drops more than 2 points"; both cuts fail it on the
// keyword set (its answers include the command rows that name the thing). Queue:
// 70,203 now → 57,801 with this rule (-18%) vs 34,740 dropping tool output.
// Revisit once the episode layer has run long enough to be measured.
#[allow(unused_macros)]
macro_rules! distill_worthy_sql { () => { concat!(
    searchable_roles_sql!(),
    " AND content !~ '^(Another Claude session sent a message|<task-notification|\\[Request interrupted|This session is being continued)'",
    " AND length(content) >= 80") } }

fn http_client() -> Result<reqwest::blocking::Client> {
    Ok(reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(60))
        .build()?)
}

fn embed_text(client: &reqwest::blocking::Client, text: &str) -> Result<Vec<f32>> {
    let body = serde_json::json!({ "model": MODEL, "input": text });
    let resp: EmbedResponse = ollama_post(client, &ollama_url()).json(&body).send()?.error_for_status()?.json()?;
    let v = resp
        .embeddings
        .into_iter()
        .next()
        .ok_or_else(|| anyhow!("ollama returned no embedding"))?;
    if v.len() != VEC_DIM {
        bail!("expected {}-dim vector, got {}", VEC_DIM, v.len());
    }
    Ok(v)
}

#[cfg(not(feature = "pg-backend"))]
fn vec_to_blob(v: &[f32]) -> Vec<u8> {
    let mut out = Vec::with_capacity(v.len() * 4);
    for f in v {
        out.extend_from_slice(&f.to_le_bytes());
    }
    out
}

// ─────────────────── distillation (generative) ───────────────────
// Mirrors embed_text but calls Ollama /api/generate with a generative model
// (qwen2.5:7b default) to produce proposition-style structured distillation.
// Validated by the 2026-06 prototype: proposition extraction loses ~30% of
// entities vs ~53% for one-line summary; raw+union safety net covers the rest.
// Traditional-Chinese forced (qwen defaults to simplified, which breaks
// lexical match against a Traditional archive).

#[cfg(feature = "pg-backend")]
fn distill_model() -> String {
    std::env::var("CRS_DISTILL_MODEL").unwrap_or_else(|_| "qwen2.5:7b".to_string())
}

#[cfg(feature = "pg-backend")]
const DISTILL_VER: i32 = 1;

#[cfg(feature = "pg-backend")]
fn ollama_generate_url() -> String {
    // Reuse ollama_url() host root; swap /api/embed → /api/generate.
    ollama_url().replace("/api/embed", "/api/generate")
}

// Generative distillation is far slower than embedding (qwen produces 13+
// propositions; under GPU queueing a call can exceed the 60s default). Give it
// a generous ceiling so rows aren't wasted to timeout (they'd be retried next
// sweep anyway — distill-missing re-selects rows still lacking a msg_distilled
// row — but re-running generation is wasteful). 300s.
//
// 2026-10-12: 300s → 120s (CRS_DISTILL_TIMEOUT_SECS), and generation is now
// capped (CRS_DISTILL_NUM_PREDICT). The backfill on the Mac mini stalled for
// days on a handful of rows: qwen2.5 fell into a degenerate loop on rows like
// line-numbered Rust source (id 40975441, 441 chars) and emitted
// `74, 75, 76, …` without end. With no num_predict the call only ever ended at
// the client timeout, surfacing as "error sending request for url (…)", and a
// failed row was not recorded, so every following batch picked it again.
#[cfg(feature = "pg-backend")]
fn env_u64(name: &str, default: u64) -> u64 {
    std::env::var(name).ok().and_then(|v| v.trim().parse().ok()).filter(|v| *v > 0).unwrap_or(default)
}

#[cfg(feature = "pg-backend")]
fn distill_timeout() -> std::time::Duration {
    std::time::Duration::from_secs(env_u64("CRS_DISTILL_TIMEOUT_SECS", 120))
}

// Max tokens the model may generate per row. Sized from the 20k newest real
// outputs (p99.9 ≈ 2.6k chars, max ≈ 4.4k chars incl. identifiers), so normal
// rows are not cut; a runaway loop is. A cut answer is invalid JSON → parsed as
// empty → tombstoned like any other empty answer.
#[cfg(feature = "pg-backend")]
fn distill_num_predict() -> u64 {
    env_u64("CRS_DISTILL_NUM_PREDICT", 3072)
}

// Failed attempts (timeout, Ollama error) after which a row is tombstoned
// instead of being retried by every future batch.
#[cfg(feature = "pg-backend")]
fn distill_max_fails() -> i32 {
    env_u64("CRS_DISTILL_MAX_FAILS", 3).min(i32::MAX as u64) as i32
}

#[cfg(feature = "pg-backend")]
fn distill_http_client() -> Result<reqwest::blocking::Client> {
    Ok(reqwest::blocking::Client::builder()
        .timeout(distill_timeout())
        .build()?)
}

#[cfg(feature = "pg-backend")]
#[derive(Deserialize)]
struct GenResponse {
    response: String,
}

#[cfg(feature = "pg-backend")]
#[derive(Deserialize, Default)]
struct DistillObj {
    #[serde(default)]
    props: Vec<serde_json::Value>,
    #[serde(default)]
    identifiers: Vec<serde_json::Value>,
}

// Flatten a JSON value (string | object | other) into plain strings, so a
// model that returns identifiers as objects {"name":...} doesn't break us.
#[cfg(feature = "pg-backend")]
fn flat_strs(vals: &[serde_json::Value]) -> Vec<String> {
    let mut out = Vec::new();
    for v in vals {
        match v {
            serde_json::Value::String(s) => out.push(s.clone()),
            serde_json::Value::Object(m) => {
                for (_, vv) in m {
                    if let Some(s) = vv.as_str() { out.push(s.to_string()); }
                    else { out.push(vv.to_string()); }
                }
            }
            other => out.push(other.to_string()),
        }
    }
    out
}

#[cfg(feature = "pg-backend")]
const DISTILL_PROMPT: &str = "你是 RAG 精練器。對下面這「一筆」訊息抽出所有原子 proposition(每個自足事實一條)。\n鐵律：1.務必逐一保留所有人名/部門/設備/IP/hostname/工號等具體 token,不挑重點不省略長尾。\n2.務必繁體中文,entity 照原文用字(品質法規部 不可轉簡體)。3.identifiers 為字串陣列。\n只輸出一個 JSON 物件：{\"props\":[\"命題1\",\"命題2\"],\"identifiers\":[\"token字串\"]}\n\n訊息：\n";

// Returns (props, identifiers). On any failure returns empty vecs (caller skips
// the row; raw+vsearch+csearch still cover it — distilled is ADD not REPLACE).
#[cfg(feature = "pg-backend")]
fn distill_text_gen(client: &reqwest::blocking::Client, content: &str) -> Result<(Vec<String>, Vec<String>)> {
    let snippet: String = content.chars().take(1200).collect();
    let body = serde_json::json!({
        "model": distill_model(),
        "prompt": format!("{}{}", DISTILL_PROMPT, snippet),
        "stream": false,
        "format": "json",
        "options": { "temperature": 0.1, "num_ctx": 4096, "num_predict": distill_num_predict() }
    });
    let resp: GenResponse = client.post(&ollama_generate_url())
        .json(&body).send()?.error_for_status()?.json()?;
    let obj: DistillObj = serde_json::from_str(resp.response.trim()).unwrap_or_default();
    Ok((flat_strs(&obj.props), flat_strs(&obj.identifiers)))
}

// reqwest's Display stops at "error sending request for url (…)" and hides
// whether it was a timeout, a refused connection or a reset. Keep the cause.
#[cfg(feature = "pg-backend")]
fn distill_err_text(e: &anyhow::Error) -> String {
    let timeout = e.chain().any(|c| c.downcast_ref::<reqwest::Error>().is_some_and(reqwest::Error::is_timeout));
    let s = format!("{:#}", e);
    if timeout { format!("timeout after {}s: {}", distill_timeout().as_secs(), s) } else { s }
}

#[cfg(feature = "pg-backend")]
fn counts_against_row(err: &str, outage: bool) -> bool {
    // "insert:" is only ever recorded for a database-reported error (constraint,
    // encoding) — something about THIS row's output, never a dropped connection.
    (err.starts_with("timeout after") || err.starts_with("insert:")) && !outage
}

/// Text PG will accept. Postgres `text` rejects NUL. The model's JSON can carry the
/// escape `\u0000` — it copies it from conversations ABOUT that escape — and serde
/// decodes it into a real NUL. Found 2026-10-28: three such rows had failed their
/// insert on every batch since 09-25 (~650 regenerations each, ~7% of the GPU),
/// because a failed insert was neither stored nor counted toward the 3-strike rule.
fn pg_text(s: &str) -> String {
    s.replace('\u{0000}', "")
}

/// Simplified → Traditional, character level only (zh-Hant: 这→這, never
/// 内存→記憶體). Qwen is trained mostly on Simplified text: measured 2026-11-03,
/// 43 of 2,000 distillations of all-Traditional messages came back with
/// Simplified characters mixed in, and a Traditional query cannot match those.
/// ASCII (IPs, paths, code, identifiers) passes through untouched.
fn to_traditional(s: &str) -> String {
    zhconv::zhconv(s, zhconv::Variant::ZhHant)
}


/// Count one failure against a row; tombstone it once it reaches `max_fails`.
/// The single place this rule lives — generation timeouts and database-refused
/// inserts both come through here. Returns true if the row was tombstoned now.
#[cfg(feature = "pg-backend")]
fn record_row_failure(pg: &mut postgres::Client, id: i64, err: &str, outage: bool,
                      max_fails: i32, model: &str) -> bool {
    if !counts_against_row(err, outage) { return false; }
    let fails: i32 = match pg.query_one(
        "INSERT INTO msg_distill_fail (original_id, fails, last_err, last_at) VALUES ($1, 1, $2, now()) \
         ON CONFLICT (original_id) DO UPDATE SET fails = msg_distill_fail.fails + 1, \
           last_err = EXCLUDED.last_err, last_at = now() RETURNING fails",
        &[&id, &err]) {
        Ok(r) => r.get(0),
        Err(e) => { eprintln!("    fail-count id={} err={}", id, e); return false; }
    };
    if !should_tombstone(fails, max_fails) { return false; }
    let empty_ids: Vec<String> = Vec::new();
    let r = pg.execute(
        "INSERT INTO msg_distilled (original_id, props, identifiers, distill_text, summary_embedding, distill_model, distill_ver) \
         VALUES ($1, '', $2, '', NULL, $3, $4) ON CONFLICT (original_id) DO NOTHING",
        &[&id, &empty_ids, &model, &DISTILL_VER])
        .and_then(|_| pg.execute(
            "UPDATE msg_distill_fail SET tombstoned = true WHERE original_id = $1", &[&id]));
    match r {
        Ok(_) => {
            eprintln!("    POISON id={} failed {} times → tombstoned, won't be retried (last err: {})", id, fails, err);
            true
        }
        Err(e) => { eprintln!("    poison-tombstone id={} err={}", id, e); false }
    }
}

#[cfg(feature = "pg-backend")]
fn distill_age_clause() -> String {
    let days = env_u64("CRS_DISTILL_SPLIT_DAYS", 14);
    match std::env::var("CRS_DISTILL_AGE").as_deref() {
        Ok("new") => format!(" AND ts >= now() - interval '{days} days'"),
        Ok("old") => format!(" AND ts < now() - interval '{days} days'"),
        _ => String::new(),
    }
}

#[cfg(feature = "pg-backend")]
fn should_tombstone(fails: i32, max_fails: i32) -> bool {
    fails >= max_fails
}

#[cfg(all(test, feature = "pg-backend"))]
mod distill_tests {
    use super::*;

    #[test]
    fn simplified_becomes_traditional_and_ascii_is_untouched() {
        assert_eq!(to_traditional("这个设定会发送到 192.168.1.10:8080"), "這個設定會發送到 192.168.1.10:8080");
        assert_eq!(to_traditional("已經是繁體的句子"), "已經是繁體的句子");
        assert_eq!(to_traditional("crs distill-missing --limit 40 `fn main()`"), "crs distill-missing --limit 40 `fn main()`");
        // character level only: no regional word swaps
        assert_eq!(to_traditional("内存"), "內存");
    }

    #[test]
    fn nul_is_removed_before_pg() {
        let decoded: String = serde_json::from_str(r#""寫了 \u0000 進去""#).unwrap();
        assert!(decoded.contains('\u{0000}'), "serde really does decode the escape to NUL");
        assert_eq!(pg_text(&decoded), "寫了  進去");
        assert_eq!(pg_text("沒事的文字"), "沒事的文字");
    }

    #[test]
    fn refused_insert_counts_against_the_row_but_not_during_outage() {
        assert!(counts_against_row("insert: invalid byte sequence for encoding \"UTF8\": 0x00", false));
        assert!(!counts_against_row("insert: anything", true));
        assert!(counts_against_row("timeout after 120s: x", false));
        assert!(!counts_against_row("error sending request: connection refused", false));
    }

    #[test]
    fn tombstone_only_at_threshold() {
        assert!(!should_tombstone(1, 3));
        assert!(!should_tombstone(2, 3));
        assert!(should_tombstone(3, 3));
        assert!(should_tombstone(4, 3));
        assert!(should_tombstone(1, 1));
    }

    #[test]
    fn only_row_specific_timeouts_count() {
        assert!(counts_against_row("timeout after 120s: x", false));
        assert!(!counts_against_row("error sending request: connection refused", false));
        assert!(!counts_against_row("timeout after 120s: x", true)); // nothing succeeded yet → outage
    }

    #[test]
    fn env_knobs_default_and_override() {
        unsafe { std::env::remove_var("CRS_DISTILL_TEST_KNOB"); }
        assert_eq!(env_u64("CRS_DISTILL_TEST_KNOB", 120), 120);
        unsafe { std::env::set_var("CRS_DISTILL_TEST_KNOB", "7"); }
        assert_eq!(env_u64("CRS_DISTILL_TEST_KNOB", 120), 7);
        unsafe { std::env::set_var("CRS_DISTILL_TEST_KNOB", "0"); }   // 0 / junk → default
        assert_eq!(env_u64("CRS_DISTILL_TEST_KNOB", 120), 120);
        unsafe { std::env::set_var("CRS_DISTILL_TEST_KNOB", "abc"); }
        assert_eq!(env_u64("CRS_DISTILL_TEST_KNOB", 120), 120);
        unsafe { std::env::remove_var("CRS_DISTILL_TEST_KNOB"); }
    }

    // Timeout path: an "Ollama" that accepts the request and never answers (what
    // a runaway generation looks like from the client with stream=false) must
    // fail within the timeout, and the error must say it was a timeout.
    #[test]
    fn generate_times_out_on_silent_server() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let _hold = std::thread::spawn(move || {
            let conns: Vec<_> = listener.incoming().take(1).collect();
            std::thread::sleep(std::time::Duration::from_secs(10));
            drop(conns);
        });
        unsafe { std::env::set_var("CRS_OLLAMA_URL", format!("http://127.0.0.1:{}/api/embed", port)); }
        unsafe { std::env::set_var("CRS_DISTILL_TIMEOUT_SECS", "1"); }
        let client = distill_http_client().unwrap();
        let t = std::time::Instant::now();
        let r = distill_text_gen(&client, "some content that is long enough");
        unsafe { std::env::remove_var("CRS_DISTILL_TIMEOUT_SECS"); }
        let e = r.expect_err("silent server must error");
        assert!(t.elapsed() < std::time::Duration::from_secs(5), "took {:?}", t.elapsed());
        assert!(distill_err_text(&e).starts_with("timeout after"), "{}", distill_err_text(&e));
    }
}

// ─────────────────────────── csearch ───────────────────────────

#[cfg(not(feature = "pg-backend"))]
fn cmd_csearch(query: &str, project: Option<&str>, limit: usize, _no_img: bool, snippet: bool, with_id: bool) -> Result<()> {
    let conn = open_db_readonly()?;
    // Always pull the full content + rowid + session_id; truncation now happens in
    // Rust so `--full` can opt out of it. Newline/tab flattening still done in SQL.
    let sql = match project {
        Some(_) => {
            "SELECT m.rowid, m.session_id, substr(m.ts,1,16), m.project, m.role, COALESCE(m.tool_name,'-'), \
             replace(replace(m.content, X'0A',' '), X'09',' ') \
             FROM msg m WHERE m.rowid IN (SELECT rowid FROM msg_fts WHERE content MATCH ?1) \
             AND m.project LIKE ?2 ORDER BY m.ts DESC LIMIT ?3"
        }
        None => {
            "SELECT m.rowid, m.session_id, substr(m.ts,1,16), m.project, m.role, COALESCE(m.tool_name,'-'), \
             replace(replace(m.content, X'0A',' '), X'09',' ') \
             FROM msg m WHERE m.rowid IN (SELECT rowid FROM msg_fts WHERE content MATCH ?1) \
             ORDER BY m.ts DESC LIMIT ?2"
        }
    };
    let mut stmt = conn.prepare(sql)?;
    let proj_pat = project.map(|p| format!("%{}%", p));
    let map_row = |r: &rusqlite::Row<'_>| -> rusqlite::Result<(i64, String, String, String, String, String, String)> {
        Ok((
            r.get::<_, i64>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, String>(3)?,
            r.get::<_, String>(4)?,
            r.get::<_, String>(5)?,
            r.get::<_, String>(6)?,
        ))
    };
    let rows = if let Some(pat) = &proj_pat {
        stmt.query_map(params![query, pat, limit as i64], map_row)?
            .collect::<Result<Vec<_>, _>>()?
    } else {
        stmt.query_map(params![query, limit as i64], map_row)?
            .collect::<Result<Vec<_>, _>>()?
    };

    if rows.is_empty() {
        eprintln!("(no results)");
        return Ok(());
    }
    for (rowid, sid, ts, proj, role, tool, content) in rows {
        let proj_short = proj.trim_start_matches('-').chars().take(40).collect::<String>();
        let tag = if tool == "-" { role } else { format!("{}/{}", role, tool) };
        let body = content.trim();
        let body = if snippet {
            body.chars().take(180).collect::<String>()
        } else {
            body.to_string()
        };
        if with_id {
            let sid_short: String = sid.chars().take(8).collect();
            println!("{}  [{}]  id={} sid={}  {}  {}", ts, proj_short, rowid, sid_short, tag, body);
        } else {
            println!("{}  [{}]  {}  {}", ts, proj_short, tag, body);
        }
    }
    Ok(())
}

#[cfg(feature = "pg-backend")]
fn cmd_csearch(query: &str, project: Option<&str>, limit: usize, no_img: bool, snippet: bool, with_id: bool) -> Result<()> {
    let (rows, _conn_ms, _q_ms, _src) = pg_search_dispatch("fts", query, project, limit, false, !no_img)?;
    if rows.is_empty() { eprintln!("(no results)"); return Ok(()); }
    if snippet && !with_id {
        for r in &rows { println!("{}", fmt_pg_row(r, 180)); }
        return Ok(());
    }
    // Default (full content) or --with-id path: inline format so we can show id+sid and/or skip the snippet cap.
    for r in &rows {
        let ts_str = match r.ts {
            Some(t) => t.format("%Y-%m-%dT%H:%M").to_string(),
            None    => "----------------".to_string(),
        };
        let proj_short: String = r.project.trim_start_matches('-').chars().take(40).collect();
        let tag = match r.tool_name.as_deref() {
            Some(t) if !t.is_empty() && t != "-" => format!("{}/{}", r.role, t),
            _ => r.role.clone(),
        };
        let body_raw = r.content.replace('\n', " ").replace('\t', " ");
        let body = if snippet { body_raw.chars().take(180).collect() } else { body_raw };
        if with_id {
            let id_str = r.id.map(|n| n.to_string()).unwrap_or_else(|| "-".to_string());
            let sid_short: String = r.session_id.chars().take(8).collect();
            println!("{}  [{}]  id={} sid={}  {}  {}", ts_str, proj_short, id_str, sid_short, tag, body);
        } else {
            println!("{}  [{}]  {}  {}", ts_str, proj_short, tag, body);
        }
    }
    Ok(())
}

// ─────────────────────────── vsearch ───────────────────────────

#[cfg(not(feature = "pg-backend"))]
fn cmd_vsearch(query: &str, project: Option<&str>, limit: usize, _no_img: bool) -> Result<()> {
    let conn = open_db_with_vec()?;
    let client = http_client()?;
    let qemb = embed_text(&client, query)?;
    let blob = vec_to_blob(&qemb);

    let sql = "WITH knn AS (SELECT rowid, distance FROM msg_vec WHERE embedding MATCH ?1 AND k = ?2 ORDER BY distance) \
               SELECT substr(m.ts,1,16), m.project, m.role, COALESCE(m.tool_name,'-'), \
                      printf('%.3f', knn.distance), \
                      substr(replace(replace(m.content, X'0A',' '), X'09',' '),1,200) \
               FROM knn JOIN msg m ON m.rowid = knn.rowid \
               WHERE (?3 IS NULL OR m.project LIKE ?3) \
               ORDER BY knn.distance LIMIT ?4";
    let mut stmt = conn.prepare(sql)?;
    let pool = (limit as i64).max(40) * 4;
    let proj_pat: Option<String> = project.map(|p| format!("%{}%", p));
    let rows = stmt
        .query_map(
            params![blob, pool, proj_pat, limit as i64],
            |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, String>(3)?,
                    r.get::<_, String>(4)?,
                    r.get::<_, String>(5)?,
                ))
            },
        )?
        .collect::<Result<Vec<_>, _>>()?;

    for (ts, proj, role, tool, sim, content) in rows {
        let proj_short = proj.trim_start_matches('-').chars().take(40).collect::<String>();
        let tag = if tool == "-" { role } else { format!("{}/{}", role, tool) };
        println!("{}  [{}]  {}  (d={})  {}", ts, proj_short, tag, sim, content.trim());
    }
    Ok(())
}

#[cfg(feature = "pg-backend")]
fn cmd_vsearch(query: &str, project: Option<&str>, limit: usize, no_img: bool) -> Result<()> {
    // hybrid (RRF: vec 0.7 + fts 0.3) so a query containing a literal identifier
    // (工號/IP/hostname) still surfaces the exact-match row even when semantic
    // phrasing pulls a generic roster/list above it. ~150ms slower than pure vec.
    let (rows, _conn_ms, _q_ms, _src) = pg_search_dispatch("hybrid", query, project, limit, false, !no_img)?;
    for r in &rows { println!("{}", fmt_hit(r, query, 300)); }
    Ok(())
}

// ─────────────────────────── vsearch-since ───────────────────────────

#[cfg(not(feature = "pg-backend"))]
#[allow(clippy::too_many_arguments)]
fn cmd_vsearch_since(
    query: &str,
    project: &str,
    hours: i64,
    limit: usize,
    min_len: usize,
    max_len: usize,
    max_distance: f64,
    max_snippet: usize,
    knn: usize,
) -> Result<Vec<String>> {
    let conn = open_db_with_vec()?;
    let client = http_client()?;
    let qemb = embed_text(&client, query)?;
    let blob = vec_to_blob(&qemb);

    let since = (Utc::now() - chrono::Duration::hours(hours)).format("%Y-%m-%dT%H:%M:%S").to_string();
    let proj_pat = format!("%{}%", project);

    let sql = "WITH knn AS (SELECT rowid, distance FROM msg_vec WHERE embedding MATCH ?1 AND k = ?2 ORDER BY distance) \
               SELECT substr(m.ts,1,16), m.role, COALESCE(m.tool_name,'-'), \
                      printf('%.3f', knn.distance), \
                      replace(replace(m.content, X'0A',' '), X'09',' ') \
               FROM knn JOIN msg m ON m.rowid = knn.rowid \
               WHERE m.project LIKE ?3 \
                 AND m.ts >= ?4 \
                 AND knn.distance <= ?5 \
                 AND length(m.content) BETWEEN ?6 AND ?7 \
                 AND m.content NOT LIKE '[TOOL_RESULT]%' \
                 AND m.content NOT LIKE '[TOOL_USE%' \
                 AND m.content NOT LIKE '[THINKING%' \
                 AND m.content NOT LIKE '<%' \
               ORDER BY knn.distance LIMIT ?8";
    let mut stmt = conn.prepare(sql)?;
    let rows = stmt.query_map(
        params![blob, knn as i64, proj_pat, since, max_distance, min_len as i64, max_len as i64, limit as i64],
        |r| Ok((
            r.get::<_, String>(0)?,
            r.get::<_, String>(1)?,
            r.get::<_, String>(2)?,
            r.get::<_, String>(3)?,
            r.get::<_, String>(4)?,
        )),
    )?.collect::<Result<Vec<_>, _>>()?;

    if rows.is_empty() {
        return Ok(vec![format!("_(vsearch-since: no hits in last {}h)_", hours)]);
    }
    let mut out = Vec::with_capacity(rows.len());
    for (ts, role, tool, sim, content) in rows {
        let snippet = content.trim();
        let truncated = if snippet.chars().count() > max_snippet {
            let mut s: String = snippet.chars().take(max_snippet.saturating_sub(3)).collect();
            s.push_str("...");
            s
        } else {
            snippet.to_string()
        };
        let tag = if tool == "-" { role } else { format!("{}/{}", role, tool) };
        out.push(format!("- **{}** `{}` (sim={}) — {}", ts, tag, sim, truncated));
    }
    Ok(out)
}

#[cfg(feature = "pg-backend")]
#[allow(clippy::too_many_arguments)]
fn cmd_vsearch_since(
    query: &str,
    project: &str,
    hours: i64,
    limit: usize,
    min_len: usize,
    max_len: usize,
    max_distance: f64,
    max_snippet: usize,
    knn: usize,
) -> Result<Vec<String>> {
    let _ = knn;  // unused on PG (HNSW handles it internally)
    let mut pg = pg_connect()?;
    let http = http_client()?;
    let qemb = embed_pg_query(&http, query)?;
    let lit = vec_literal(&qemb);
    let (near, only) = nearest(&mut pg, "msg_emb_dedup_idx", "embedding", &lit);

    let since = Utc::now() - chrono::Duration::hours(hours);
    let proj_pat = format!("%{}%", project);

    let sql = format!(
        "SELECT ts, role, COALESCE(tool_name,'-') AS tool,
                content,
                {near} AS dist
         FROM msg
         WHERE project LIKE $1
           AND ts >= $2
           AND embedding IS NOT NULL{only}
           AND length(content) BETWEEN $3 AND $4
           AND content NOT LIKE '[TOOL_RESULT]%'
           AND content NOT LIKE '[TOOL_USE%'
           AND content NOT LIKE '[THINKING%'
           AND content NOT LIKE '<%'
           AND {near} <= $5
         ORDER BY {near}
         LIMIT $6"
    );
    let rows = pg.query(
        &sql,
        &[
            &proj_pat, &since,
            &(min_len as i64), &(max_len as i64),
            &max_distance,
            &(limit as i64),
        ],
    )?;

    if rows.is_empty() {
        return Ok(vec![format!("_(vsearch-since: no hits in last {}h)_", hours)]);
    }
    let mut out = Vec::with_capacity(rows.len());
    for r in rows.iter() {
        let ts: Option<chrono::DateTime<Utc>> = r.get(0);
        let ts_str = ts.map(|t| t.format("%Y-%m-%dT%H:%M").to_string()).unwrap_or_else(|| "----".to_string());
        let role: String = r.get(1);
        let tool: String = r.get(2);
        let content: String = r.get(3);
        let sim: f64 = r.get(4);
        let sim_s = format!("{:.3}", sim);
        let snippet = content.replace('\n', " ").replace('\t', " ");
        let snippet = snippet.trim();
        let truncated = if snippet.chars().count() > max_snippet {
            let mut s: String = snippet.chars().take(max_snippet.saturating_sub(3)).collect();
            s.push_str("...");
            s
        } else {
            snippet.to_string()
        };
        let tag = if tool == "-" { role } else { format!("{}/{}", role, tool) };
        out.push(format!("- **{}** `{}` (sim={}) — {}", ts_str, tag, sim_s, truncated));
    }
    Ok(out)
}

// ─────────────────────────── gen-recent ───────────────────────────

fn log_line(level: &str, msg: &str) {
    let log = home().join("claude-archive/gen-recent-context.log");
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(&log) {
        let _ = writeln!(f, "{} [{}] {}", Local::now().format("%Y-%m-%dT%H:%M:%S"), level, msg);
    }
}

fn resolve_slug() -> Result<String> {
    if let Ok(s) = env::var("CLAUDE_PROJECT_SLUG") {
        if !s.is_empty() { return Ok(s); }
    }
    // Try stdin JSON {"cwd": "..."}
    let mut buf = String::new();
    if !atty_stdin() {
        let _ = std::io::stdin().lock().read_to_string(&mut buf);
    }
    let project_dir = if !buf.is_empty() {
        if let Ok(v) = serde_json::from_str::<serde_json::Value>(&buf) {
            v.get("cwd").and_then(|c| c.as_str()).map(|s| s.to_string()).unwrap_or_default()
        } else { String::new() }
    } else { String::new() };
    let dir = if !project_dir.is_empty() {
        project_dir
    } else if let Ok(v) = env::var("CLAUDE_PROJECT_DIR") {
        v
    } else {
        env::current_dir()?.to_string_lossy().to_string()
    };
    let slug = dir.replace(['/', '\\'], "-").replace(':', "");
    Ok(slug)
}

#[cfg(unix)]
fn atty_stdin() -> bool {
    use std::os::fd::AsRawFd;
    unsafe { libc_isatty(std::io::stdin().as_raw_fd()) }
}
#[cfg(not(unix))]
fn atty_stdin() -> bool { true }

#[cfg(unix)]
unsafe fn libc_isatty(fd: i32) -> bool {
    unsafe extern "C" { fn isatty(fd: i32) -> i32; }
    unsafe { isatty(fd) != 0 }
}

fn mtime_secs(p: &Path) -> i64 {
    fs::metadata(p)
        .and_then(|m| m.modified())
        .map(|t| t.duration_since(SystemTime::UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0))
        .unwrap_or(0)
}

fn cmd_gen_recent(force: bool) -> Result<()> {
    let slug = resolve_slug()?;
    gen_recent_for_slug(&slug, force)
}

fn gen_recent_for_slug(slug: &str, force: bool) -> Result<()> {
    let archive = home().join("claude-archive");

    let mem_dir = home().join(format!(".claude/projects/{}/memory", slug));
    let pending = mem_dir.join("project_pending.md");
    let out_file = mem_dir.join("auto_recent.md");

    if !mem_dir.is_dir() {
        log_line("SKIP", &format!("unknown project slug={} (no memory dir)", slug));
        return Ok(());
    }

    // Skip guard — only consults local sqlite latest_msg_ts.
    // In pg-backend mode the local sqlite isn't populated; the guard then
    // falls back to pending_mtime only (acceptable: each pending update
    // re-triggers regen, which is the original intent anyway).
    let force_env = env::var("FORCE_REGEN").map(|v| v == "1").unwrap_or(false);
    if !force && !force_env && out_file.exists() {
        let last_gen_ts = mtime_secs(&out_file);
        let pending_ts = if pending.exists() { mtime_secs(&pending) } else { 0 };

        let latest_msg_ts: i64 = {
            #[cfg(not(feature = "pg-backend"))]
            {
                let db = archive.join("sessions.db");
                if !db.exists() {
                    log_line("SKIP", "no session.db");
                    return Ok(());
                }
                let conn = open_db_readonly()?;
                conn.query_row(
                    "SELECT IFNULL(strftime('%s', MAX(ts)), 0) FROM msg WHERE project = ?1",
                    params![slug],
                    |r| r.get::<_, String>(0).map(|s| s.parse::<i64>().unwrap_or(0))
                           .or_else(|_| r.get::<_, i64>(0)),
                ).unwrap_or(0)
            }
            #[cfg(feature = "pg-backend")]
            {
                // Try PG, but don't hard-fail: degrade to pending_mtime-only guard.
                pg_latest_msg_ts(slug).unwrap_or(0)
            }
        };

        if pending_ts <= last_gen_ts && latest_msg_ts <= last_gen_ts {
            log_line(
                "SKIP",
                &format!("no changes (slug={}, last_gen={}, pending={}, latest_msg={})", slug, last_gen_ts, pending_ts, latest_msg_ts),
            );
            return Ok(());
        }
    }

    // Build query from pending "## 待處理" section
    let mut snippets = Vec::new();
    let now = Local::now().format("%Y-%m-%d %H:%M").to_string();

    let mut header = vec![
        "---".to_string(),
        "name: 自動最近 context".to_string(),
        "description: 最近 48h 跟 pending 語意相關的對話 snippets（vsearch ranking）。pending 條目本身請讀 project_pending.md，不要兩邊都讀".to_string(),
        "type: project".to_string(),
        "auto-generated: true".to_string(),
        format!("last-update: {}", now),
        "---".to_string(),
        String::new(),
        "# 🔄 最近 48h 跟 pending 語意相關的訊息".to_string(),
        String::new(),
        "> vsearch on pending → KNN over msg_vec (cosine, max-distance 0.65)。".to_string(),
        format!("> project=`{}`。要改邏輯動 `crs gen-recent`（Rust）。", slug),
        String::new(),
    ];

    if !pending.exists() {
        snippets.push("_(無 pending 檔可當 query seed)_".to_string());
    } else {
        let pending_text = fs::read_to_string(&pending)?;
        let mut in_section = false;
        let mut q = String::new();
        for line in pending_text.lines() {
            if line.starts_with("## 待處理") { in_section = true; continue; }
            if in_section && line.starts_with("## ") { break; }
            if in_section { q.push_str(line); q.push(' '); }
        }
        let q = q.replace(['*', '#', '`'], "");
        let q: String = q.chars().take(1500).collect();
        let q = q.trim().to_string();
        if q.is_empty() {
            snippets.push("_(pending list 空，無 query seed)_".to_string());
        } else {
            match cmd_vsearch_since(&q, slug, 48, 6, 30, 600, 0.65, 140, 400) {
                Ok(lines) => snippets.extend(lines),
                Err(e) => {
                    log_line("ERROR", &format!("vsearch-since failed: {}", e));
                    snippets.push(format!("_(vsearch-since 失敗 — 看 {}/gen-recent-context.log)_", archive.display()));
                }
            }
        }
    }

    header.extend(snippets);
    header.push(String::new());
    header.push("---".to_string());
    header.push("*Regen on SessionStart + 15-min cron, with skip guard. Force: `crs gen-recent --force`*".to_string());

    let body = header.join("\n") + "\n";
    fs::create_dir_all(&mem_dir).ok();
    fs::write(&out_file, &body)?;
    let line_count = body.lines().count();
    log_line("OK", &format!("wrote {} ({} lines, project={})", out_file.display(), line_count, slug));
    println!("wrote {} ({} lines, project={})", out_file.display(), line_count, slug);
    Ok(())
}

// ─────────────────────────── build (JSONL ingest) ───────────────────────────

#[cfg(not(feature = "pg-backend"))]
fn ensure_schema(conn: &Connection) -> Result<()> {
    conn.execute_batch(r#"
        CREATE TABLE IF NOT EXISTS msg (
            session_id TEXT NOT NULL,
            project    TEXT NOT NULL,
            seq        INTEGER NOT NULL,
            ts         TEXT,
            role       TEXT,
            tool_name  TEXT,
            content    TEXT,
            PRIMARY KEY (session_id, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_msg_ts      ON msg(ts);
        CREATE INDEX IF NOT EXISTS idx_msg_project ON msg(project, ts);
        CREATE INDEX IF NOT EXISTS idx_msg_tool    ON msg(tool_name);

        CREATE VIRTUAL TABLE IF NOT EXISTS msg_fts USING fts5(
            content,
            content='msg', content_rowid='rowid',
            tokenize='unicode61 remove_diacritics 2'
        );

        CREATE TRIGGER IF NOT EXISTS msg_ai AFTER INSERT ON msg BEGIN
            INSERT INTO msg_fts(rowid, content) VALUES (new.rowid, new.content);
        END;
        CREATE TRIGGER IF NOT EXISTS msg_ad AFTER DELETE ON msg BEGIN
            INSERT INTO msg_fts(msg_fts, rowid, content) VALUES('delete', old.rowid, old.content);
        END;
        CREATE TRIGGER IF NOT EXISTS msg_au AFTER UPDATE ON msg BEGIN
            INSERT INTO msg_fts(msg_fts, rowid, content) VALUES('delete', old.rowid, old.content);
            INSERT INTO msg_fts(rowid, content) VALUES (new.rowid, new.content);
        END;

        CREATE TABLE IF NOT EXISTS ingest_state (
            file_path TEXT PRIMARY KEY,
            mtime     REAL,
            lines     INTEGER
        );
    "#)?;
    Ok(())
}

fn truncate_chars(s: &str, max: usize) -> String {
    s.chars().take(max).collect()
}

/// Compute the `[IMG:<sha256-hex>]` sentinel for a Claude image content block.
/// Returns None if the block isn't a parseable inline-base64 image.
/// URL-sourced images (`source.type == "url"`) get an `[IMG_URL:<url>]` sentinel
/// instead, since there's no bytes to OCR locally.
fn image_block_sentinel(obj: &serde_json::Map<String, Value>) -> Option<String> {
    let source = obj.get("source")?.as_object()?;
    let src_type = source.get("type").and_then(|v| v.as_str()).unwrap_or("");
    match src_type {
        "base64" => {
            let data = source.get("data").and_then(|v| v.as_str())?;
            let bytes = base64::engine::general_purpose::STANDARD.decode(data).ok()?;
            let mut hasher = Sha256::new();
            hasher.update(&bytes);
            let hex = hasher.finalize().iter().map(|b| format!("{:02x}", b)).collect::<String>();
            Some(format!("[IMG:{}]", hex))
        }
        "url" => {
            let url = source.get("url").and_then(|v| v.as_str())?;
            Some(format!("[IMG_URL:{}]", url))
        }
        _ => None,
    }
}

/// Flatten a Claude Code JSONL record into (role, tool_name, text).
/// Mirrors the Python `flatten_content` precisely, including the quirk where
/// "[TOOL_RESULT] " is inserted at the very front of the parts list.
fn flatten_content(rec: &Value) -> (String, Option<String>, String) {
    let role = rec
        .get("role")
        .and_then(|v| v.as_str())
        .or_else(|| rec.get("type").and_then(|v| v.as_str()))
        .unwrap_or("unknown")
        .to_string();

    let content = rec
        .get("content")
        .or_else(|| rec.get("message").and_then(|m| m.get("content")));

    match content {
        Some(Value::String(s)) => (role, None, s.clone()),
        Some(Value::Array(arr)) => {
            let mut parts: Vec<String> = Vec::with_capacity(arr.len());
            let mut tool_name: Option<String> = None;
            let mut had_tool_result = false;

            for block in arr {
                if let Some(obj) = block.as_object() {
                    let btype = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
                    match btype {
                        "text" => {
                            if let Some(t) = obj.get("text").and_then(|v| v.as_str()) {
                                parts.push(t.to_string());
                            }
                        }
                        "tool_use" => {
                            let name = obj.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
                            tool_name = Some(name.clone());
                            let input_str = serde_json::to_string(obj.get("input").unwrap_or(&Value::Null)).unwrap_or_default();
                            // Kept whole since 2026-12-31 (was cut at 4,000 chars, unlike everything else a
                            // session says); the ingest paths still cap a row at 200,000.
                            parts.push(format!("[TOOL_USE {}] input={}", name, input_str));
                        }
                        "tool_result" => {
                            had_tool_result = true;
                            match obj.get("content") {
                                Some(Value::Array(cc)) => {
                                    for ccc in cc {
                                        if let Some(co) = ccc.as_object() {
                                            if co.get("type").and_then(|v| v.as_str()) == Some("text") {
                                                if let Some(tt) = co.get("text").and_then(|v| v.as_str()) {
                                                    parts.push(tt.to_string());
                                                }
                                            } else {
                                                let s = serde_json::to_string(ccc).unwrap_or_default();
                                                parts.push(truncate_chars(&s, 4000));
                                            }
                                        } else {
                                            let s = serde_json::to_string(ccc).unwrap_or_default();
                                            parts.push(truncate_chars(&s, 4000));
                                        }
                                    }
                                }
                                Some(Value::String(s)) => parts.push(s.clone()),
                                Some(other) => parts.push(other.to_string()),
                                None => {}
                            }
                        }
                        "thinking" => {
                            let t = obj.get("thinking").and_then(|v| v.as_str()).unwrap_or("");
                            parts.push(format!("[THINKING] {}", t));
                        }
                        "image" => {
                            // Replace heavy base64 with a short sentinel keyed by SHA256
                            // of the decoded image bytes. Enables image_ocr lookup later
                            // without bloating msg.content. Out-of-band base64 stays in
                            // JSONL on disk; cmd_ocr_missing re-reads it on demand.
                            if let Some(sentinel) = image_block_sentinel(obj) {
                                parts.push(sentinel);
                            } else {
                                // Unparseable image block — fall back to JSON dump,
                                // truncated so a giant base64 string doesn't blow up content.
                                let s = serde_json::to_string(block).unwrap_or_default();
                                parts.push(truncate_chars(&s, 4000));
                            }
                        }
                        _ => {
                            let s = serde_json::to_string(block).unwrap_or_default();
                            parts.push(truncate_chars(&s, 4000));
                        }
                    }
                } else {
                    parts.push(block.to_string());
                }
            }
            if had_tool_result {
                parts.insert(0, "[TOOL_RESULT] ".to_string());
            }
            (role, tool_name, parts.join("\n"))
        }
        _ => {
            let s = serde_json::to_string(rec).unwrap_or_default();
            (role, None, truncate_chars(&s, 8000))
        }
    }
}

#[cfg(not(feature = "pg-backend"))]
fn ingest_file(conn: &Connection, path: &Path) -> Result<usize> {
    let session_id = path.file_stem().and_then(|s| s.to_str()).unwrap_or("unknown").to_string();
    let project = project_slug(path);
    let mtime: f64 = fs::metadata(path)?
        .modified()?
        .duration_since(SystemTime::UNIX_EPOCH)?
        .as_secs_f64();

    let prev_mtime: Option<f64> = conn
        .query_row(
            "SELECT mtime FROM ingest_state WHERE file_path = ?1",
            params![path.to_string_lossy().as_ref()],
            |r| r.get::<_, f64>(0),
        )
        .ok();
    if let Some(prev) = prev_mtime {
        if (prev - mtime).abs() < 1e-6 {
            return Ok(0);
        }
    }

    let f = fs::File::open(path)?;
    let reader = BufReader::new(f);

    let tx = conn.unchecked_transaction()?;
    let mut stmt = tx.prepare_cached(
        "INSERT OR REPLACE INTO msg(session_id,project,seq,ts,role,tool_name,content) VALUES(?1,?2,?3,?4,?5,?6,?7)",
    )?;

    let mut new_rows = 0usize;
    for (seq, line) in reader.lines().enumerate() {
        let raw = match line { Ok(l) => l, Err(_) => continue };
        if raw.is_empty() { continue; }
        let rec: Value = match serde_json::from_str(&raw) {
            Ok(v) => v,
            Err(_) => continue,
        };
        let ts = rec.get("timestamp").and_then(|v| v.as_str())
            .or_else(|| rec.get("ts").and_then(|v| v.as_str()))
            .unwrap_or("")
            .to_string();
        let (role, tool_name, content) = flatten_content(&rec);
        let trimmed = content.trim();
        if trimmed.is_empty() { continue; }
        let bounded = truncate_chars(trimmed, 200_000);
        stmt.execute(params![session_id, project, seq as i64, ts, role, tool_name, bounded])?;
        new_rows += 1;
    }
    drop(stmt);

    tx.execute(
        "INSERT OR REPLACE INTO ingest_state(file_path,mtime,lines) VALUES(?1,?2,?3)",
        params![path.to_string_lossy().as_ref(), mtime, new_rows as i64],
    )?;
    tx.commit()?;
    Ok(new_rows)
}

fn collect_jsonl_files() -> Result<Vec<PathBuf>> {
    let root = home().join(".claude/projects");
    let mut out = Vec::new();
    if !root.is_dir() {
        return Ok(out);
    }
    // Recurse so we also pick up subagent transcripts, which live in
    // <project>/<session-uuid>/subagents/agent-<id>.jsonl (deeper than the
    // top-level <project>/<uuid>.jsonl main-session files).
    for proj in fs::read_dir(&root)? {
        let proj = proj?;
        if !proj.file_type()?.is_dir() { continue; }
        collect_jsonl_recursive(&proj.path(), &mut out)?;
    }
    out.sort();
    Ok(out)
}

fn collect_jsonl_recursive(dir: &Path, out: &mut Vec<PathBuf>) -> Result<()> {
    for f in fs::read_dir(dir)? {
        let f = f?;
        let p = f.path();
        if p.is_dir() {
            collect_jsonl_recursive(&p, out)?;
        } else if p.extension().and_then(|e| e.to_str()) == Some("jsonl") {
            out.push(p);
        }
    }
    Ok(())
}

// The `project` column must be the project slug (the first dir under
// ~/.claude/projects), NOT the immediate parent — otherwise subagent files
// under <project>/<uuid>/subagents/ would be tagged project="subagents" and
// fall outside the project filter used by vsearch/csearch.
fn project_slug(path: &Path) -> String {
    let root = home().join(".claude/projects");
    if let Ok(rel) = path.strip_prefix(&root) {
        if let Some(first) = rel.components().next() {
            return first.as_os_str().to_string_lossy().to_string();
        }
    }
    path.parent().and_then(|p| p.file_name()).and_then(|s| s.to_str()).unwrap_or("unknown").to_string()
}

fn refresh_all_recent_contexts() {
    let proj_root = home().join(".claude/projects");
    if !proj_root.is_dir() { return; }
    let mut refreshed = 0;
    if let Ok(rd) = fs::read_dir(&proj_root) {
        for proj in rd.flatten() {
            let name = match proj.file_name().to_str() { Some(s) => s.to_string(), None => continue };
            if !name.starts_with('-') { continue; }
            if !proj.path().join("memory").is_dir() { continue; }
            // Best-effort — log_line catches errors. We swallow here.
            if gen_recent_for_slug(&name, false).is_ok() {
                refreshed += 1;
            }
        }
    }
    if refreshed > 0 {
        println!("refreshed auto_recent.md for {} project(s)", refreshed);
    }
}

/// Translate `--project-prefix '-a,-b'` into ("AND (project LIKE $N OR project LIKE $N+1 OR ...)", ["a%", "b%", ...])
/// Returns (clause, bind_strings) — placeholder uses 1-based PG syntax `${start_idx + i}`.
/// If prefix is None or empty, returns ("", vec![]).
fn project_prefix_filter_pg(prefix: Option<&str>, start_idx: usize) -> (String, Vec<String>) {
    match prefix {
        Some(s) if !s.trim().is_empty() => {
            let parts: Vec<String> = s.split(',')
                .map(|p| p.trim())
                .filter(|p| !p.is_empty())
                .map(|p| format!("{}%", p))
                .collect();
            if parts.is_empty() { return (String::new(), vec![]); }
            let ors: Vec<String> = (0..parts.len())
                .map(|i| format!("project LIKE ${}", start_idx + i))
                .collect();
            (format!(" AND ({})", ors.join(" OR ")), parts)
        }
        _ => (String::new(), vec![]),
    }
}

fn ollama_up() -> bool {
    let client = reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(2))
        .build();
    if let Ok(c) = client {
        if let Ok(r) = c.get("http://localhost:11434/api/tags").send() {
            return r.status().is_success();
        }
    }
    false
}

#[cfg(not(feature = "pg-backend"))]
fn cmd_build(no_embed: bool, no_refresh: bool, workers: usize, project_prefix: Option<String>) -> Result<()> {
    let archive = home().join("claude-archive");
    fs::create_dir_all(&archive)?;
    let conn = Connection::open(db_path())?;
    conn.pragma_update(None, "journal_mode", "WAL")?;
    conn.pragma_update(None, "synchronous", "NORMAL")?;
    conn.pragma_update(None, "cache_size", -524_288i64)?;
    conn.pragma_update(None, "mmap_size", 536_870_912i64)?;
    conn.pragma_update(None, "temp_store", "MEMORY")?;
    ensure_schema(&conn)?;

    let files = collect_jsonl_files()?;
    let mut total_new = 0usize;
    let mut touched = 0usize;
    for path in &files {
        match ingest_file(&conn, path) {
            Ok(0) => {}
            Ok(n) => {
                touched += 1;
                total_new += n;
                let proj_part = path.parent().and_then(|p| p.file_name()).and_then(|s| s.to_str()).unwrap_or("?");
                let file_part = path.file_name().and_then(|s| s.to_str()).unwrap_or("?");
                println!("  +{:6}  {}/{}", n, proj_part, file_part);
            }
            Err(e) => eprintln!("  !! {}: {}", path.display(), e),
        }
    }

    let total: i64 = conn.query_row("SELECT COUNT(*) FROM msg", [], |r| r.get(0))?;
    let sess: i64 = conn.query_row("SELECT COUNT(DISTINCT session_id) FROM msg", [], |r| r.get(0))?;
    let proj: i64 = conn.query_row("SELECT COUNT(DISTINCT project) FROM msg", [], |r| r.get(0))?;
    let db_mb = fs::metadata(db_path())?.len() as f64 / 1024.0 / 1024.0;

    println!("\ntouched {} files, +{} rows", touched, total_new);
    println!("DB total: {} rows across {} sessions / {} projects", total, sess, proj);
    println!("DB path:  {}", db_path().display());
    println!("DB size:  {:.1} MB", db_mb);

    drop(conn);

    if !no_embed {
        if ollama_up() {
            if let Err(e) = cmd_embed_missing(workers, 0, project_prefix.clone()) {
                eprintln!("(embed warning: {})", e);
            }
        } else {
            println!("(skip embedding: ollama not reachable)");
        }
    }

    if !no_refresh {
        refresh_all_recent_contexts();
    }
    Ok(())
}

// ── PG build via daemon pool (unix) ──
// Every PG op in the build path goes through the pgsearchd daemon's resident,
// keepalive'd r2d2 pool over the unix socket — NO bare pg_connect(). This is the
// fix for the embed-missing SSLRead hang (bare keepalive-less connection idle
// during ollama → NAT-evicted → next op blocks ~2h). Daemon down ⇒ Err (no
// fallback by design; a build that can't reach the pool stops instead of
// silently re-opening the broken connection type).
//
// Exception (deliberate, out of the 3-RPC spec): the OCR sub-pass below
// (cmd_ocr_missing / embed_image_ocr_missing) still uses direct connections.
// On this Mac OCR backlog is 0 and those paths short-circuit on empty work
// without a long idle gap, so they don't trigger the hang. Routing OCR's
// multi-table writes through the daemon is a separate, larger change.
#[cfg(all(feature = "pg-backend", unix))]
fn cmd_build(no_embed: bool, no_refresh: bool, workers: usize, project_prefix: Option<String>) -> Result<()> {
    let archive = home().join("claude-archive");
    fs::create_dir_all(&archive)?;

    // CRS_BUILD_DIRECT=1 → bare direct-connect build (no daemon RPC). Set on
    // macOS, where the daemon pool path hangs: a pooled connection sits idle
    // (pool warm / between RPCs), an intermediate NAT evicts it, and macOS has
    // no working TCP keepalive (verified: 0 probes via tcpdump) nor
    // tcp_user_timeout to detect it → the next op blocks in SSLRead ~forever.
    // The bare path avoids idle: ingest holds ONE connection doing continuous
    // INSERTs, and embed-missing (direct) holds NO connection during the ollama
    // phase. bluesea (LAN, no NAT) leaves this unset and uses the daemon pool.
    if build_direct() {
        return cmd_build_direct(no_embed, no_refresh, workers, project_prefix);
    }

    // Pull existing ingest_state mtimes up front (one RPC) so per-file mtime
    // gating happens client-side with no per-file PG round trip. Also creates
    // the ingest_state table daemon-side if missing.
    let state_resp = daemon_rpc(&serde_json::json!({"mode": "ingest_state_select"}))?;
    let mut state_mtimes: std::collections::HashMap<String, f64> = std::collections::HashMap::new();
    if let Some(arr) = state_resp.get("rows").and_then(|v| v.as_array()) {
        for r in arr {
            if let (Some(fp), Some(mt)) = (
                r.get("file_path").and_then(|v| v.as_str()),
                r.get("mtime").and_then(|v| v.as_f64()),
            ) {
                state_mtimes.insert(fp.to_string(), mt);
            }
        }
    }

    let files = collect_jsonl_files()?;
    let mut total_new = 0usize;
    let mut touched = 0usize;
    for path in &files {
        match ingest_file_pg_daemon(path, &state_mtimes) {
            Ok(0) => {}
            Ok(n) => {
                touched += 1;
                total_new += n;
                let proj_part = path.parent().and_then(|p| p.file_name()).and_then(|s| s.to_str()).unwrap_or("?");
                let file_part = path.file_name().and_then(|s| s.to_str()).unwrap_or("?");
                println!("  +{:6}  {}/{}", n, proj_part, file_part);
            }
            Err(e) => eprintln!("  !! {}: {}", path.display(), e),
        }
    }

    let stats = daemon_rpc(&serde_json::json!({"mode": "build_stats"}))?;
    let total    = stats.get("total").and_then(|v| v.as_i64()).unwrap_or(0);
    let sess     = stats.get("sessions").and_then(|v| v.as_i64()).unwrap_or(0);
    let proj     = stats.get("projects").and_then(|v| v.as_i64()).unwrap_or(0);
    let emb_done = stats.get("embedded").and_then(|v| v.as_i64()).unwrap_or(0);
    let db_size  = stats.get("db_size").and_then(|v| v.as_str()).unwrap_or("?");

    println!("\ntouched {} files, +{} rows", touched, total_new);
    println!("PG total: {} rows / {} sessions / {} projects / {} with embedding",
             total, sess, proj, emb_done);
    println!("PG db size: {}", db_size);

    if !no_embed {
        if ollama_up() {
            if let Err(e) = cmd_embed_missing(workers, 0, project_prefix.clone()) {
                eprintln!("(embed warning: {})", e);
            }
        } else {
            println!("(skip embedding: ollama not reachable)");
        }
    }

    // OCR pass — soft-fail (OCR helpers may be missing on a fresh install).
    // Run after embed-missing so newly-OCR'd image_ocr rows get embedded on
    // the next cycle.
    if let Err(e) = cmd_ocr_missing(workers.max(2), 0, project_prefix.clone()) {
        eprintln!("(ocr warning: {})", e);
    }
    // Embed any image_ocr rows we just created.
    if !no_embed && ollama_up() {
        if let Err(e) = embed_image_ocr_missing(workers) {
            eprintln!("(image_ocr embed warning: {})", e);
        }
    }

    if !no_refresh {
        refresh_all_recent_contexts();
    }
    Ok(())
}

// CRS_BUILD_DIRECT=1 selects the bare direct-connect build path (macOS).
#[cfg(all(feature = "pg-backend", unix))]
fn build_direct() -> bool {
    std::env::var("CRS_BUILD_DIRECT").map(|v| v == "1" || v == "true").unwrap_or(false)
}

// Bare direct-connect build (macOS / CRS_BUILD_DIRECT). Ingest holds ONE
// connection doing continuous INSERTs (no idle gap → never NAT-evicted
// mid-build); embed runs through cmd_embed_missing's direct branch which holds
// no connection during the ollama phase.
#[cfg(all(feature = "pg-backend", unix))]
fn cmd_build_direct(no_embed: bool, no_refresh: bool, workers: usize, project_prefix: Option<String>) -> Result<()> {
    let mut pg = AsyncPg::connect()?;
    let files = collect_jsonl_files()?;
    let mut total_new = 0usize;
    let mut touched = 0usize;
    for path in &files {
        match ingest_file_async(&mut pg, path) {
            Ok(0) => {}
            Ok(n) => {
                touched += 1;
                total_new += n;
                let proj_part = path.parent().and_then(|p| p.file_name()).and_then(|s| s.to_str()).unwrap_or("?");
                let file_part = path.file_name().and_then(|s| s.to_str()).unwrap_or("?");
                println!("  +{:6}  {}/{}", n, proj_part, file_part);
            }
            Err(e) => eprintln!("  !! {}: {}", path.display(), e),
        }
    }
    drop(pg); // release before the long embed phase — no idle connection lingering
    println!("\ntouched {} files, +{} rows (direct)", touched, total_new);

    if !no_embed {
        if ollama_up() {
            if let Err(e) = cmd_embed_missing(workers, 0, project_prefix.clone()) {
                eprintln!("(embed warning: {})", e);
            }
        } else {
            println!("(skip embedding: ollama not reachable)");
        }
    }
    if let Err(e) = cmd_ocr_missing(workers.max(2), 0, project_prefix.clone()) {
        eprintln!("(ocr warning: {})", e);
    }
    if !no_embed && ollama_up() {
        if let Err(e) = embed_image_ocr_missing(workers) {
            eprintln!("(image_ocr embed warning: {})", e);
        }
    }
    if !no_refresh {
        refresh_all_recent_contexts();
    }
    Ok(())
}

// Bare direct-connect embed-missing with the idle fix (macOS / CRS_BUILD_DIRECT).
// The original bare embed kept one Mutex<pg_connect> alive across all rayon
// workers — it sat idle during each worker's ollama call (seconds) and got
// NAT-evicted, hanging the next UPDATE in SSLRead. Here NO connection is held
// during embedding: (1) query jobs on a fresh conn then drop it, (2) embed all
// (rayon) holding nothing, (3) batch-UPDATE on a fresh short-lived connection.
#[cfg(all(feature = "pg-backend", unix))]
fn cmd_embed_missing_direct(workers: usize, limit: usize, project_prefix: Option<String>) -> Result<()> {
    let (prefix_clause, prefix_binds) = project_prefix_filter_pg(project_prefix.as_deref(), 1);
    let prefix_params: Vec<&(dyn tokio_postgres::types::ToSql + Sync)> =
        prefix_binds.iter().map(|s| s as &(dyn tokio_postgres::types::ToSql + Sync)).collect();

    let mut pg = AsyncPg::connect()?;
    let pending_sql = format!(
        concat!("SELECT COUNT(*) FROM msg WHERE embedding IS NULL AND length(content) >= 5 AND ",
                searchable_roles_sql!(), "{}"),
        prefix_clause
    );
    let pending: i64 = pg.query_one(&pending_sql, &prefix_params[..])?.get(0);
    if pending <= 0 {
        println!("nothing to embed (prefix={:?})", project_prefix);
        return Ok(());
    }
    drop(pg);
    // Chunked and resumable (v1.34.1, 2026-11-17). Before this, one SELECT pulled
    // EVERY pending row with its content, then embedded all of them, then wrote.
    // Once the backlog passed ~50K rows (busy days 11-11/12) the SELECT alone
    // exceeded the 30s statement timeout, so embedding was skipped entirely on most
    // runs; on runs where it did succeed, ~7h of work ran before the first write and
    // the 45-min build watchdog killed it with nothing saved. The backlog then only
    // grew: 57,977 rows without a vector in 10 days, invisible to meaning search.
    // Now: keyset pages of CHUNK rows (id below the last page, newest first — so a
    // row whose embed fails is not re-selected forever), each page written before
    // the next is read, and the whole run stops at a time budget so the build
    // finishes and the next one continues.
    let chunk = env_u64("CRS_EMBED_CHUNK", 200) as i64;
    let budget = std::time::Duration::from_secs(env_u64("CRS_EMBED_BUDGET_SECS", 1500));
    let t0 = std::time::Instant::now();
    let mut cursor: i64 = i64::MAX;
    let mut updated = 0usize;
    let mut seen = 0usize;
    println!("embed-missing (direct): {} pending, chunks of {}, budget {:?}", pending, chunk, budget);
    use rayon::prelude::*;
    let pool = rayon::ThreadPoolBuilder::new().num_threads(workers).build()?;
    loop {
        if limit > 0 && seen >= limit { break; }
        if t0.elapsed() >= budget { println!("  time budget reached; next run continues"); break; }
        let take = if limit > 0 { chunk.min((limit - seen) as i64) } else { chunk };
        let select_sql = format!(
            concat!("SELECT id, content FROM msg WHERE embedding IS NULL AND length(content) >= 5 AND ",
                    searchable_roles_sql!(), "{} AND id < {} ORDER BY id DESC LIMIT {}"),
            prefix_clause, cursor, take
        );
        let mut pg = AsyncPg::connect()?;
        let rows = pg.query(&select_sql, &prefix_params[..])?;
        drop(pg);
        let jobs: Vec<(i64, String)> = rows.iter().map(|r| (r.get(0), r.get(1))).collect();
        if jobs.is_empty() { break; }
        cursor = jobs.iter().map(|j| j.0).min().unwrap_or(cursor);
        seen += jobs.len();
        let results: Vec<(i64, Vec<f32>)> = pool.install(|| {
            jobs.par_iter().filter_map(|(id, content)| {
                let client = http_client().ok()?;
                let snippet: String = content.chars().take(8000).collect();
                match embed_text(&client, &snippet) {
                    Ok(v) => Some((*id, v)),
                    Err(e) => { eprintln!("embed id={} err={}", id, e); None }
                }
            }).collect()
        });
        const UPD_BATCH: usize = 100;
        let mut pg = AsyncPg::connect()?;
        for batch in results.chunks(UPD_BATCH) {
            match pg.update_embeddings(batch) {
                Ok(()) => updated += batch.len(),
                Err(e) => eprintln!("update batch err={}", e),
            }
        }
        println!("  updated {} so far ({} seen, {:.0}s)", updated, seen, t0.elapsed().as_secs_f64());
    }
    println!("done. updated {} rows.", updated);
    Ok(())
}

// Non-unix PG build: pgsearchd (and the daemon RPC path) is unix-only, so on
// non-unix with pg-backend we retain the original direct-connect build.
#[cfg(all(feature = "pg-backend", not(unix)))]
fn cmd_build(no_embed: bool, no_refresh: bool, workers: usize, project_prefix: Option<String>) -> Result<()> {
    let archive = home().join("claude-archive");
    fs::create_dir_all(&archive)?;

    let mut pg = pg_connect()?;
    // Create only when missing (2026-11-26). Postgres checks the CREATE privilege on
    // the schema BEFORE it looks at IF NOT EXISTS, so on a per-employee instance
    // (.204: roles get INSERT/UPDATE on ingest_state but no CREATE on public, by
    // design) every Windows sync failed with "permission denied for schema public"
    // although the table was already there. The unix path never issued this DDL,
    // which is why the same account synced fine from a Mac.
    let exists: bool = pg.query_one("SELECT to_regclass('ingest_state') IS NOT NULL", &[])?.get(0);
    if !exists {
        pg.batch_execute(
            "CREATE TABLE IF NOT EXISTS ingest_state (
                file_path TEXT PRIMARY KEY,
                mtime DOUBLE PRECISION NOT NULL,
                lines BIGINT NOT NULL
            );",
        )?;
    }

    let files = collect_jsonl_files()?;
    let mut total_new = 0usize;
    let mut touched = 0usize;
    for path in &files {
        match ingest_file_pg(&mut pg, path) {
            Ok(0) => {}
            Ok(n) => {
                touched += 1;
                total_new += n;
                let proj_part = path.parent().and_then(|p| p.file_name()).and_then(|s| s.to_str()).unwrap_or("?");
                let file_part = path.file_name().and_then(|s| s.to_str()).unwrap_or("?");
                println!("  +{:6}  {}/{}", n, proj_part, file_part);
            }
            Err(e) => eprintln!("  !! {}: {}", path.display(), e),
        }
    }

    let total: i64 = pg.query_one("SELECT COUNT(*) FROM msg", &[])?.get(0);
    let sess:  i64 = pg.query_one("SELECT COUNT(DISTINCT session_id) FROM msg", &[])?.get(0);
    let proj:  i64 = pg.query_one("SELECT COUNT(DISTINCT project) FROM msg", &[])?.get(0);
    let emb_done: i64 = pg.query_one("SELECT COUNT(*) FROM msg WHERE embedding IS NOT NULL", &[])?.get(0);
    let db_size: String = pg.query_one("SELECT pg_size_pretty(pg_database_size(current_database()))", &[])?.get(0);

    println!("\ntouched {} files, +{} rows", touched, total_new);
    println!("PG total: {} rows / {} sessions / {} projects / {} with embedding",
             total, sess, proj, emb_done);
    println!("PG db size: {}", db_size);

    drop(pg);

    if !no_embed {
        if ollama_up() {
            if let Err(e) = cmd_embed_missing(workers, 0, project_prefix.clone()) {
                eprintln!("(embed warning: {})", e);
            }
        } else {
            println!("(skip embedding: ollama not reachable)");
        }
    }
    if let Err(e) = cmd_ocr_missing(workers.max(2), 0, project_prefix.clone()) {
        eprintln!("(ocr warning: {})", e);
    }
    if !no_embed && ollama_up() {
        if let Err(e) = embed_image_ocr_missing(workers) {
            eprintln!("(image_ocr embed warning: {})", e);
        }
    }
    if !no_refresh {
        refresh_all_recent_contexts();
    }
    Ok(())
}

/// Parse one JSONL file client-side and ship its rows to the daemon's
/// ingest_rows RPC (one transaction per file, daemon-side, on the pool).
/// mtime gate uses the pre-fetched ingest_state map — no per-file PG read.
#[cfg(all(feature = "pg-backend", unix))]
fn ingest_file_pg_daemon(
    path: &Path,
    state_mtimes: &std::collections::HashMap<String, f64>,
) -> Result<usize> {
    let session_id = path.file_stem().and_then(|s| s.to_str()).unwrap_or("unknown").to_string();
    let project = project_slug(path);
    let mtime: f64 = fs::metadata(path)?
        .modified()?
        .duration_since(SystemTime::UNIX_EPOCH)?
        .as_secs_f64();
    let path_str = path.to_string_lossy().to_string();

    // mtime gate (skip if unchanged) — now from the pre-fetched map.
    if let Some(prev) = state_mtimes.get(&path_str) {
        if (prev - mtime).abs() < 1e-6 { return Ok(0); }
    }

    let f = fs::File::open(path)?;
    let reader = BufReader::new(f);

    let san = |s: &str| s.replace('\u{0000}', "");
    let session_id_s = san(&session_id);
    let project_s = san(&project);

    let mut rows: Vec<serde_json::Value> = Vec::new();
    for (seq, line) in reader.lines().enumerate() {
        let raw = match line { Ok(l) => l, Err(_) => continue };
        if raw.is_empty() { continue; }
        let rec: Value = match serde_json::from_str(&raw) { Ok(v) => v, Err(_) => continue };
        let ts_raw = rec.get("timestamp").and_then(|v| v.as_str())
            .or_else(|| rec.get("ts").and_then(|v| v.as_str()))
            .unwrap_or("");
        let (role, tool_name, content) = flatten_content(&rec);
        let trimmed = content.trim();
        if trimmed.is_empty() { continue; }
        let bounded = truncate_chars(trimmed, 200_000);
        // Normalize ts to RFC3339 for the wire (daemon re-parses). Drop unparseable.
        let ts_str: Option<String> = if !ts_raw.is_empty() {
            chrono::DateTime::parse_from_rfc3339(ts_raw).ok()
                .map(|t| t.with_timezone(&Utc).to_rfc3339())
        } else { None };
        rows.push(serde_json::json!({
            "session_id": session_id_s,
            "project": project_s,
            "seq": seq as i64,
            "ts": ts_str,
            "role": san(&role),
            "tool_name": tool_name.as_deref().map(san),
            "content": san(&bounded),
        }));
    }

    // Chunk rows by accumulated content bytes (~128KB) so each ingest_rows RPC
    // stays well under the socket buffer and each daemon-side transaction stays
    // small over the WAN. A single whole-file RPC (this session: 2213 rows ×
    // up to 200K chars = tens of MB on one JSON line) deadlocked daemon↔PG in
    // v1.20 (SSLRead / idle-in-transaction). The LAST chunk carries final:true,
    // which is what upserts ingest_state (mtime gate) — so even a zero-row file
    // still sends one final chunk to record its mtime.
    const INGEST_CHUNK_BYTES: usize = 128 * 1024;
    let mut inserted = 0usize;
    let mut chunk: Vec<serde_json::Value> = Vec::new();
    let mut chunk_bytes = 0usize;
    let send = |chunk: &[serde_json::Value], is_final: bool| -> Result<usize> {
        let req = serde_json::json!({
            "mode": "ingest_rows",
            "file_path": path_str,
            "mtime": mtime,
            "rows": chunk,
            "final": is_final,
        });
        let resp = daemon_rpc(&req)?;
        Ok(resp.get("inserted").and_then(|v| v.as_u64()).unwrap_or(0) as usize)
    };
    for row in rows.into_iter() {
        let rb = row.get("content").and_then(|v| v.as_str()).map(|s| s.len()).unwrap_or(0);
        if chunk_bytes + rb > INGEST_CHUNK_BYTES && !chunk.is_empty() {
            inserted += send(&chunk, false)?;
            chunk.clear();
            chunk_bytes = 0;
        }
        chunk_bytes += rb;
        chunk.push(row);
    }
    // Final chunk (always sent — even if empty — to upsert ingest_state).
    inserted += send(&chunk, true)?;
    Ok(inserted)
}

/// Backfill embeddings on image_ocr rows whose embedding is still NULL.
/// Reuses the same Ollama bge-m3 model as msg embeddings.
#[cfg(feature = "pg-backend")]
fn embed_image_ocr_missing(workers: usize) -> Result<()> {
    let mut pg = pg_connect()?;
    let pending: i64 = pg.query_one(
        "SELECT COUNT(*) FROM image_ocr WHERE embedding IS NULL AND length(content) >= 3",
        &[],
    )?.get(0);
    if pending <= 0 { return Ok(()); }
    let rows = pg.query(
        "SELECT id, content FROM image_ocr
         WHERE embedding IS NULL AND length(content) >= 3
         ORDER BY id DESC",
        &[],
    )?;
    let jobs: Vec<(i64, String)> = rows.iter().map(|r| (r.get(0), r.get(1))).collect();
    drop(pg);

    println!("image_ocr embed: {} jobs over {} workers", jobs.len(), workers);
    use rayon::prelude::*;
    let pool = rayon::ThreadPoolBuilder::new().num_threads(workers).build()?;
    let pg_mu = Mutex::new(pg_connect()?);
    pool.install(|| {
        jobs.par_iter().for_each(|(id, content)| {
            let client = match http_client() { Ok(c) => c, Err(_) => return };
            let snippet: String = content.chars().take(8000).collect();
            match embed_text(&client, &snippet) {
                Ok(v) => {
                    let lit = vec_literal(&v);
                    let sql = format!("UPDATE image_ocr SET embedding = '{lit}'::vector WHERE id = $1");
                    let mut p = pg_mu.lock().unwrap();
                    if let Err(e) = p.execute(&sql, &[id]) {
                        eprintln!("image_ocr update id={} err={}", id, e);
                    }
                }
                Err(e) => eprintln!("image_ocr embed id={} err={}", id, e),
            }
        });
    });
    Ok(())
}

// ─────────────────────── incremental ingest (v1.32.1) ───────────────────────
// Session JSONL files only ever grow at the end, so a file whose mtime changed
// only needs the lines after the ones already stored. Before v1.32.1 every mtime
// change re-sent the whole file from line 0: a 110 MB / 39K-line active session
// took ~49 min per pass (every row an ON CONFLICT no-op) — longer than the build
// launcher's 45-min watchdog, so each run was killed mid-file and the next one
// started over from line 0 again.
//
// ingest_state.lines = raw line index the next run may start from; every row
// before it is already in msg. Values written before v1.32.1 are row counts,
// which are never larger than that index, so resuming from one re-sends a few
// lines and never skips any.

/// mtime recorded with a mid-file checkpoint. It never equals a real mtime, so
/// the mtime gate never skips a file whose last run did not reach the end.
#[cfg(feature = "pg-backend")]
const INGEST_CHECKPOINT_MTIME: f64 = -1.0;

/// None = mtime unchanged, skip the file. Some(n) = start reading at raw line n.
#[cfg(feature = "pg-backend")]
fn ingest_start_line(prev: Option<(f64, i64)>, mtime: f64) -> Option<usize> {
    match prev {
        Some((m, _)) if (m - mtime).abs() < 1e-6 => None,
        Some((_, lines)) => Some(usize::try_from(lines).unwrap_or(0)),
        None => Some(0),
    }
}

#[cfg(feature = "pg-backend")]
struct ScannedRow {
    seq: i32,
    ts: Option<chrono::DateTime<Utc>>,
    role: String,
    tool: Option<String>,
    content: String,
}

/// Reads a session JSONL from raw line `start`, handing each insertable row to
/// `on_row(row, next_line)`; `next_line` is the line a checkpoint may record once
/// this row (and all before it) is stored.
///
/// Returns the resume mark for ingest_state: the line count, minus any trailing
/// lines that did not parse — the last line may still be half-written, and it
/// must be read again next run, not skipped. Returns None when the file has
/// fewer lines than `start` (rewritten, not appended): re-read it from 0.
#[cfg(feature = "pg-backend")]
fn scan_session_jsonl(
    path: &Path,
    start: usize,
    mut on_row: impl FnMut(ScannedRow, usize) -> Result<()>,
) -> Result<Option<usize>> {
    let san = |s: &str| s.replace('\u{0000}', "");
    let reader = BufReader::new(fs::File::open(path)?);
    let mut total = 0usize;
    let mut unparsed_tail: Option<usize> = None;
    for (seq, line) in reader.lines().enumerate() {
        total = seq + 1;
        if seq < start { continue; }
        let raw = match line { Ok(l) => l, Err(_) => continue };
        if raw.is_empty() { continue; }
        let rec: Value = match serde_json::from_str(&raw) {
            Ok(v) => { unparsed_tail = None; v }
            Err(_) => { unparsed_tail.get_or_insert(seq); continue }
        };
        let ts_raw = rec.get("timestamp").and_then(|v| v.as_str())
            .or_else(|| rec.get("ts").and_then(|v| v.as_str()))
            .unwrap_or("");
        let (role, tool_name, content) = flatten_content(&rec);
        let trimmed = content.trim();
        if trimmed.is_empty() { continue; }
        let bounded = truncate_chars(trimmed, 200_000);
        let ts = if ts_raw.is_empty() { None } else {
            chrono::DateTime::parse_from_rfc3339(ts_raw).ok().map(|t| t.with_timezone(&Utc))
        };
        on_row(ScannedRow {
            seq: i32::try_from(seq)?,
            ts,
            role: san(&role),
            tool: tool_name.as_deref().map(san),
            content: san(&bounded),
        }, seq + 1)?;
    }
    if total < start { return Ok(None); }
    Ok(Some(unparsed_tail.unwrap_or(total)))
}

#[cfg(all(test, feature = "pg-backend"))]
mod incremental_ingest_tests {
    use super::*;

    fn write(name: &str, body: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("crs-inc-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let p = dir.join(format!("{name}.jsonl"));
        fs::write(&p, body).unwrap();
        p
    }
    fn line(i: usize) -> String {
        format!(r#"{{"type":"user","timestamp":"2026-09-24T00:00:00Z","message":{{"role":"user","content":"hello {i}"}}}}"#)
    }
    fn scan(p: &Path, start: usize) -> (Vec<i32>, Option<usize>) {
        let mut seqs = Vec::new();
        let mark = scan_session_jsonl(p, start, |r, next| {
            assert_eq!(next, usize::try_from(r.seq).unwrap() + 1);
            seqs.push(r.seq);
            Ok(())
        }).unwrap();
        (seqs, mark)
    }

    #[test]
    fn start_line_gate() {
        assert_eq!(ingest_start_line(None, 5.0), Some(0));
        assert_eq!(ingest_start_line(Some((5.0, 40)), 5.0), None);
        assert_eq!(ingest_start_line(Some((4.0, 40)), 5.0), Some(40));
        // a checkpoint never matches a real mtime
        assert_eq!(ingest_start_line(Some((INGEST_CHECKPOINT_MTIME, 7)), 5.0), Some(7));
        assert_eq!(ingest_start_line(Some((4.0, -3)), 5.0), Some(0));
    }

    #[test]
    fn resumes_after_recorded_line() {
        let body: String = (0..5).map(|i| line(i) + "\n").collect();
        let p = write("resumes_after_recorded_line", &body);
        assert_eq!(scan(&p, 0), (vec![0, 1, 2, 3, 4], Some(5)));
        assert_eq!(scan(&p, 3), (vec![3, 4], Some(5)));
        assert_eq!(scan(&p, 5), (vec![], Some(5)));
    }

    #[test]
    fn half_written_last_line_is_read_again() {
        let mut body: String = (0..3).map(|i| line(i) + "\n").collect();
        body.push_str(&line(3)[..20]); // writer is mid-line
        let p = write("half_written_last_line_is_read_again", &body);
        let (seqs, mark) = scan(&p, 0);
        assert_eq!(seqs, vec![0, 1, 2]);
        assert_eq!(mark, Some(3), "must not skip the unfinished line");
    }

    #[test]
    fn bad_line_in_the_middle_does_not_pin_the_mark() {
        let body = format!("{}\nnot json\n{}\n", line(0), line(2));
        let p = write("bad_line_in_the_middle_does_not_pin_the_mark", &body);
        assert_eq!(scan(&p, 0), (vec![0, 2], Some(3)));
    }

    #[test]
    fn shrunk_file_asks_for_full_reread() {
        let p = write("shrunk_file_asks_for_full_reread", &(line(0) + "\n"));
        assert_eq!(scan(&p, 10), (vec![], None));
    }
}

// Direct-connect ingest — only used on non-unix (unix goes through the daemon
// via ingest_file_pg_daemon).
// Bare direct-connect ingest (continuous INSERT on a caller-held connection).
// Used by non-unix builds and by the macOS CRS_BUILD_DIRECT path.
#[cfg(feature = "pg-backend")]
// Used by the non-unix direct build; the unix build goes through ingest_file_async.
#[allow(dead_code)]
fn ingest_file_pg(pg: &mut postgres::Client, path: &Path) -> Result<usize> {
    let session_id = path.file_stem().and_then(|s| s.to_str()).unwrap_or("unknown").to_string();
    let project = project_slug(path);
    let mtime: f64 = fs::metadata(path)?
        .modified()?
        .duration_since(SystemTime::UNIX_EPOCH)?
        .as_secs_f64();
    let path_str = path.to_string_lossy().to_string();

    // mtime gate (skip if unchanged) + where to resume (see ingest_start_line).
    let prev = pg.query_opt("SELECT mtime, lines FROM ingest_state WHERE file_path = $1", &[&path_str])?
        .map(|r| (r.get::<_, f64>(0), r.get::<_, i64>(1)));
    let Some(start) = ingest_start_line(prev, mtime) else { return Ok(0) };

    // Batched commit: commit every COMMIT_BATCH rows on a fresh transaction
    // rather than accumulating the whole file in one transaction. A single big
    // transaction over the WAN accumulates uncommitted rows + WAL and stalls
    // near the tail (observed: rows 0-542 INSERT fine, row 543 hangs). Smaller
    // transactions keep each commit cheap. Ingest is idempotent (ON CONFLICT DO
    // NOTHING on session_id,seq) so a partial commit just resumes next run.
    const COMMIT_BATCH: usize = 100;
    let insert_sql =
        "INSERT INTO msg (session_id, project, seq, ts, role, tool_name, content)
         VALUES ($1, $2, $3, $4, $5, $6, $7)
         ON CONFLICT (session_id, seq) DO NOTHING";
    let san = |s: &str| s.replace('\u{0000}', "");
    let session_id_s = san(&session_id);
    let project_s = san(&project);
    let mut new_rows = 0usize;
    let mut batch: Vec<ScannedRow> = Vec::with_capacity(COMMIT_BATCH);
    // One transaction per batch: rows + ingest_state (a checkpoint mid-file, the
    // real mtime at the end) commit together, so the recorded line never runs
    // ahead of the rows actually stored.
    let flush = |pg: &mut postgres::Client, batch: &mut Vec<ScannedRow>, state_mtime: f64, lines: usize| -> Result<()> {
        let mut tx = pg.transaction()?;
        for r in batch.iter() {
            tx.execute(insert_sql, &[
                &session_id_s, &project_s, &r.seq, &r.ts, &r.role, &r.tool, &r.content,
            ])?;
        }
        tx.execute(
            "INSERT INTO ingest_state (file_path, mtime, lines) VALUES ($1, $2, $3)
             ON CONFLICT (file_path) DO UPDATE SET mtime = EXCLUDED.mtime, lines = EXCLUDED.lines",
            &[&path_str, &state_mtime, &(lines as i64)],
        )?;
        tx.commit()?;
        batch.clear();
        Ok(())
    };
    let mut on_row = |r: ScannedRow, next_line: usize| -> Result<()> {
        batch.push(r);
        new_rows += 1;
        if batch.len() >= COMMIT_BATCH {
            flush(pg, &mut batch, INGEST_CHECKPOINT_MTIME, next_line)?;
        }
        Ok(())
    };
    let mark = match scan_session_jsonl(path, start, &mut on_row)? {
        Some(m) => m,
        None => scan_session_jsonl(path, 0, &mut on_row)?.unwrap_or(0),
    };
    // Final batch: remaining rows + ingest_state with the real mtime.
    flush(pg, &mut batch, mtime, mark)?;
    Ok(new_rows)
}

// Async counterpart of ingest_file_pg for the macOS direct build. Same mtime gate
// + (session_id, seq) idempotency, but each COMMIT_BATCH is flushed through
// AsyncPg::ingest_batch (timeout + reconnect-retry) so a server-killed or stalled
// connection is detected and retried instead of hanging forever in SSLRead.
#[cfg(all(feature = "pg-backend", unix))]
fn ingest_file_async(pg: &mut AsyncPg, path: &Path) -> Result<usize> {
    let session_id = path.file_stem().and_then(|s| s.to_str()).unwrap_or("unknown").to_string();
    let project = project_slug(path);
    let mtime: f64 = fs::metadata(path)?
        .modified()?
        .duration_since(SystemTime::UNIX_EPOCH)?
        .as_secs_f64();
    let path_str = path.to_string_lossy().to_string();

    let prev = pg.query_opt("SELECT mtime, lines FROM ingest_state WHERE file_path = $1", &[&path_str])?
        .map(|r| (r.get::<_, f64>(0), r.get::<_, i64>(1)));
    let Some(start) = ingest_start_line(prev, mtime) else { return Ok(0) };

    let san = |s: &str| s.replace('\u{0000}', "");
    let session_id_s = san(&session_id);
    let project_s = san(&project);

    const COMMIT_BATCH: usize = 100;
    let mut batch: Vec<AsyncIngestRow> = Vec::with_capacity(COMMIT_BATCH);
    let mut new_rows = 0usize;
    let mut on_row = |r: ScannedRow, next_line: usize| -> Result<()> {
        batch.push(AsyncIngestRow { seq: r.seq, ts: r.ts, role: r.role, tool: r.tool, content: r.content });
        new_rows += 1;
        if batch.len() >= COMMIT_BATCH {
            // Checkpoint in the same statement round as the rows: a run killed
            // mid-file (watchdog, stalled socket) resumes here instead of line 0.
            pg.ingest_batch(&session_id_s, &project_s, &batch,
                Some((&path_str, INGEST_CHECKPOINT_MTIME, next_line as i64)))?;
            batch.clear();
        }
        Ok(())
    };
    let mark = match scan_session_jsonl(path, start, &mut on_row)? {
        Some(m) => m,
        None => scan_session_jsonl(path, 0, &mut on_row)?.unwrap_or(0),
    };
    // Final flush: remaining rows + ingest_state with the real mtime (always runs,
    // even with an empty tail, so the mtime gate is recorded).
    pg.ingest_batch(&session_id_s, &project_s, &batch, Some((&path_str, mtime, mark as i64)))?;
    Ok(new_rows)
}

// ─────────────────────────── embed-missing ───────────────────────────

#[cfg(not(feature = "pg-backend"))]
fn cmd_embed_missing(workers: usize, limit: usize, project_prefix: Option<String>) -> Result<()> {
    let conn = open_db_with_vec()?;

    // SQLite path doesn't support PG's `~`; translate prefix list to OR'd LIKE clauses.
    let prefix_parts: Vec<String> = project_prefix.as_deref().unwrap_or("").split(',')
        .map(|p| p.trim()).filter(|p| !p.is_empty()).map(|p| format!("{}%", p)).collect();
    let prefix_clause = if prefix_parts.is_empty() { String::new() } else {
        let ors: Vec<String> = (0..prefix_parts.len()).map(|_| "m.project LIKE ?".to_string()).collect();
        format!(" AND ({})", ors.join(" OR "))
    };

    let total: i64 = conn.query_row("SELECT COUNT(*) FROM msg", [], |r| r.get(0))?;
    let done: i64 = conn.query_row("SELECT COUNT(*) FROM msg_vec", [], |r| r.get(0))?;
    let pending: i64 = conn.query_row(
        "SELECT COUNT(*) FROM msg m LEFT JOIN msg_vec v ON v.rowid = m.rowid \
         WHERE v.rowid IS NULL AND length(m.content) >= 5",
        [], |r| r.get(0),
    )?;
    if pending <= 0 {
        println!("nothing to embed: total={} done={} pending={}", total, done, pending);
        return Ok(());
    }

    // Newest-first selection (matching v1.5.0 Python)
    let limit_clause = if limit > 0 { format!("LIMIT {}", limit) } else { String::new() };
    let select_sql = format!(
        "SELECT m.rowid, m.content FROM msg m \
         LEFT JOIN msg_vec v ON v.rowid = m.rowid \
         WHERE v.rowid IS NULL AND length(m.content) >= 5{} \
         ORDER BY m.rowid DESC {}",
        prefix_clause, limit_clause
    );
    let mut stmt = conn.prepare(&select_sql)?;
    let prefix_refs: Vec<&dyn rusqlite::ToSql> = prefix_parts.iter().map(|s| s as &dyn rusqlite::ToSql).collect();
    let jobs: Vec<(i64, String)> = stmt
        .query_map(prefix_refs.as_slice(), |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))?
        .collect::<Result<_, _>>()?;
    drop(stmt);

    println!("embed-missing: {} jobs over {} workers (newest-first)", jobs.len(), workers);

    use rayon::prelude::*;
    let pool = rayon::ThreadPoolBuilder::new().num_threads(workers).build()?;

    let conn_mu = Mutex::new(conn);
    let counter = Mutex::new(0u64);

    pool.install(|| {
        jobs.par_iter().for_each(|(rowid, content)| {
            let client = http_client().expect("http client");
            // Truncate very long content to keep embedding fast (bge-m3 ctx 8192 tokens, but real-world chars cap)
            let snippet: String = content.chars().take(8000).collect();
            match embed_text(&client, &snippet) {
                Ok(v) => {
                    let blob = vec_to_blob(&v);
                    let c = conn_mu.lock().unwrap();
                    let c_ref = &c;
                    let res = c_ref.execute(
                        "INSERT OR REPLACE INTO msg_vec(rowid, embedding) VALUES (?1, ?2)",
                        params![rowid, blob],
                    ).or_else(|_| {
                        c_ref.execute("DELETE FROM msg_vec WHERE rowid = ?1", params![rowid])?;
                        c_ref.execute(
                            "INSERT INTO msg_vec(rowid, embedding) VALUES (?1, ?2)",
                            params![rowid, blob],
                        )
                    });
                    if let Err(e) = res {
                        eprintln!("insert rowid={} err={}", rowid, e);
                    }
                }
                Err(e) => eprintln!("embed rowid={} err={}", rowid, e),
            }
            let mut n = counter.lock().unwrap();
            *n += 1;
            if *n % 200 == 0 {
                println!("  progress {}/{}", *n, jobs.len());
            }
        });
    });

    println!("done.");
    Ok(())
}

// Number of (id, vec) embed results to accumulate before flushing one
// embed_update RPC to the daemon. Batching avoids a socket round-trip per row
// (460 backlog × 1 RPC each = 460 round-trips) while keeping each transaction
// small enough to commit quickly.
#[cfg(all(feature = "pg-backend", unix))]
const EMBED_FLUSH_BATCH: usize = 50;

/// PG embed-missing — now routed entirely through the pgsearchd daemon pool.
///
/// Old design used bare pg_connect() (a keepalive-less Mutex<Client> shared
/// across rayon workers). While a worker was off in ollama for seconds, that
/// connection sat idle and got NAT-evicted; the next UPDATE blocked in SSLRead
/// for ~2h = the build hang. Now: embed_select to fetch jobs, workers embed in
/// parallel, results batch-flush via embed_update over the daemon's resident
/// keepalive'd pool. No bare connection anywhere ⇒ no hang. Daemon down ⇒ Err.
#[cfg(all(feature = "pg-backend", unix))]
fn cmd_embed_missing(workers: usize, limit: usize, project_prefix: Option<String>) -> Result<()> {
    // macOS bare path: no connection held during embed (idle fix). See
    // cmd_embed_missing_direct. bluesea (LAN) falls through to the daemon path.
    if build_direct() {
        return cmd_embed_missing_direct(workers, limit, project_prefix);
    }

    // Typed prefix list (bare prefixes; daemon parameterizes them server-side).
    let prefixes: Vec<&str> = project_prefix.as_deref().unwrap_or("")
        .split(',').map(|p| p.trim()).filter(|p| !p.is_empty()).collect();

    let select_req = serde_json::json!({
        "mode": "embed_select",
        "prefixes": prefixes,
        "limit": limit,
    });
    let resp = daemon_rpc(&select_req)?;
    let jobs: Vec<(i64, String)> = resp.get("rows").and_then(|v| v.as_array())
        .map(|a| a.iter().filter_map(|r| {
            let id = r.get("id").and_then(|x| x.as_i64())?;
            let content = r.get("content").and_then(|x| x.as_str())?.to_string();
            Some((id, content))
        }).collect())
        .unwrap_or_default();

    if jobs.is_empty() {
        println!("nothing to embed (prefix={:?})", project_prefix);
        return Ok(());
    }

    println!("embed-missing: {} jobs over {} workers (newest-first, prefix={:?}, via daemon)",
             jobs.len(), workers, project_prefix);

    use rayon::prelude::*;
    let pool = rayon::ThreadPoolBuilder::new().num_threads(workers).build()?;
    let batch: Mutex<Vec<(i64, Vec<f32>)>> = Mutex::new(Vec::with_capacity(EMBED_FLUSH_BATCH));
    let counter = Mutex::new(0u64);
    let total_updated = Mutex::new(0i64);

    // Flush helper: drain accumulated (id, vec) pairs to one embed_update RPC.
    let flush = |buf: Vec<(i64, Vec<f32>)>| -> Result<i64> {
        if buf.is_empty() { return Ok(0); }
        let updates: Vec<serde_json::Value> = buf.iter()
            .map(|(id, v)| serde_json::json!({"id": id, "vec": v}))
            .collect();
        let req = serde_json::json!({"mode": "embed_update", "updates": updates});
        let resp = daemon_rpc(&req)?;
        Ok(resp.get("updated").and_then(|v| v.as_i64()).unwrap_or(0))
    };

    pool.install(|| {
        jobs.par_iter().for_each(|(id, content)| {
            let client = http_client().expect("http client");
            let snippet: String = content.chars().take(8000).collect();
            match embed_text(&client, &snippet) {
                Ok(v) => {
                    let to_flush: Option<Vec<(i64, Vec<f32>)>> = {
                        let mut b = batch.lock().unwrap();
                        b.push((*id, v));
                        if b.len() >= EMBED_FLUSH_BATCH {
                            Some(std::mem::take(&mut *b))
                        } else { None }
                    };
                    if let Some(buf) = to_flush {
                        match flush(buf) {
                            Ok(n) => { *total_updated.lock().unwrap() += n; }
                            Err(e) => eprintln!("embed_update flush err={}", e),
                        }
                    }
                }
                Err(e) => eprintln!("embed id={} err={}", id, e),
            }
            let mut n = counter.lock().unwrap();
            *n += 1;
            if *n % 200 == 0 {
                println!("  progress {}/{}", *n, jobs.len());
            }
        });
    });

    // Final flush of the tail (< EMBED_FLUSH_BATCH leftovers).
    let tail = std::mem::take(&mut *batch.lock().unwrap());
    match flush(tail) {
        Ok(n) => { *total_updated.lock().unwrap() += n; }
        Err(e) => eprintln!("embed_update final flush err={}", e),
    }

    println!("done. updated {} rows.", *total_updated.lock().unwrap());
    Ok(())
}

// Non-unix fallback: pgsearchd (and thus the daemon RPC path) is unix-only.
// On non-unix with pg-backend, retain the direct-connect embed-missing.
#[cfg(all(feature = "pg-backend", not(unix)))]
fn cmd_embed_missing(workers: usize, limit: usize, project_prefix: Option<String>) -> Result<()> {
    let mut pg = pg_connect()?;
    let (prefix_clause, prefix_binds) = project_prefix_filter_pg(project_prefix.as_deref(), 1);
    let pending_sql = format!(
        concat!("SELECT COUNT(*) FROM msg WHERE embedding IS NULL AND length(content) >= 5 AND ",
                searchable_roles_sql!(), "{}"),
        prefix_clause
    );
    let prefix_params: Vec<&(dyn postgres::types::ToSql + Sync)> =
        prefix_binds.iter().map(|s| s as &(dyn postgres::types::ToSql + Sync)).collect();
    let pending: i64 = pg.query_one(&pending_sql, &prefix_params[..])?.get(0);
    if pending <= 0 {
        println!("nothing to embed (prefix={:?})", project_prefix);
        return Ok(());
    }
    let limit_clause = if limit > 0 { format!("LIMIT {}", limit) } else { String::new() };
    let select_sql = format!(
        concat!("SELECT id, content FROM msg
         WHERE embedding IS NULL AND length(content) >= 5 AND ", searchable_roles_sql!(), "{}
         ORDER BY id DESC {}"),
        prefix_clause, limit_clause
    );
    let rows = pg.query(&select_sql, &prefix_params[..])?;
    let jobs: Vec<(i64, String)> = rows.iter().map(|r| (r.get(0), r.get(1))).collect();
    drop(pg);

    println!("embed-missing: {} jobs over {} workers (newest-first, prefix={:?})",
             jobs.len(), workers, project_prefix);
    use rayon::prelude::*;
    let pool = rayon::ThreadPoolBuilder::new().num_threads(workers).build()?;
    let pg_mu = Mutex::new(pg_connect()?);
    let counter = Mutex::new(0u64);
    pool.install(|| {
        jobs.par_iter().for_each(|(id, content)| {
            let client = http_client().expect("http client");
            let snippet: String = content.chars().take(8000).collect();
            match embed_text(&client, &snippet) {
                Ok(v) => {
                    let lit = vec_literal(&v);
                    let sql = format!("UPDATE msg SET embedding = '{lit}'::vector WHERE id = $1");
                    let mut p = pg_mu.lock().unwrap();
                    if let Err(e) = p.execute(&sql, &[id]) {
                        eprintln!("update id={} err={}", id, e);
                    }
                }
                Err(e) => eprintln!("embed id={} err={}", id, e),
            }
            let mut n = counter.lock().unwrap();
            *n += 1;
            if *n % 200 == 0 { println!("  progress {}/{}", *n, jobs.len()); }
        });
    });
    println!("done.");
    Ok(())
}

// ─────────────────────────── embed-text (debug) ───────────────────────────

fn cmd_embed_text(text: &str) -> Result<()> {
    let client = http_client()?;
    let v = embed_text(&client, text)?;
    println!("dim={} first5={:?}", v.len(), &v[..5.min(v.len())]);
    Ok(())
}

// ─────────────────────────── ocr-missing (PG-backend) ───────────────────────────

/// Dispatch to the platform OCR helper CLI and return recognized text.
///
/// Looks for binaries under `~/claude-archive/bin/`:
///   macOS   → ocr-mac        (Swift / Vision)
///   Windows → ocr-win.ps1    (pwsh + Windows.Media.Ocr)
///   Linux   → ocr-linux.sh   (tesseract chi_tra+eng)
#[cfg(feature = "pg-backend")]
fn run_ocr_cli(image_path: &Path) -> Result<String> {
    let bin_dir = home().join("claude-archive/bin");

    #[cfg(target_os = "macos")]
    let (cmd, args): (PathBuf, Vec<std::ffi::OsString>) = (
        bin_dir.join("ocr-mac"),
        vec![image_path.as_os_str().to_os_string()],
    );

    #[cfg(target_os = "windows")]
    let (cmd, args): (PathBuf, Vec<std::ffi::OsString>) = (
        PathBuf::from("pwsh"),
        vec![
            std::ffi::OsString::from("-NoLogo"),
            std::ffi::OsString::from("-NoProfile"),
            std::ffi::OsString::from("-File"),
            bin_dir.join("ocr-win.ps1").as_os_str().to_os_string(),
            std::ffi::OsString::from("-Path"),
            image_path.as_os_str().to_os_string(),
        ],
    );

    #[cfg(all(unix, not(target_os = "macos")))]
    let (cmd, args): (PathBuf, Vec<std::ffi::OsString>) = (
        bin_dir.join("ocr-linux.sh"),
        vec![image_path.as_os_str().to_os_string()],
    );

    let out = std::process::Command::new(&cmd).args(&args).output()
        .with_context(|| format!("running OCR CLI {}", cmd.display()))?;
    if !out.status.success() {
        let stderr = String::from_utf8_lossy(&out.stderr);
        bail!("OCR CLI exit {}: {}", out.status, stderr.trim());
    }
    Ok(String::from_utf8_lossy(&out.stdout).to_string())
}

/// Extension from media_type, defaulting to ".bin" for unknown types.
#[cfg(feature = "pg-backend")]
fn ext_for_media_type(mt: &str) -> &'static str {
    match mt {
        "image/png"  => "png",
        "image/jpeg" => "jpg",
        "image/gif"  => "gif",
        "image/webp" => "webp",
        "image/bmp"  => "bmp",
        "image/tiff" => "tiff",
        _ => "bin",
    }
}

/// Extract base64 image blocks from a single JSONL line, returning a Vec of
/// (sha256_hex, media_type, raw_bytes) preserving the order they appear.
#[cfg(feature = "pg-backend")]
fn extract_image_blocks(line: &str) -> Vec<(String, String, Vec<u8>)> {
    let rec: Value = match serde_json::from_str(line) { Ok(v) => v, Err(_) => return Vec::new() };
    let content = match rec.get("content").or_else(|| rec.get("message").and_then(|m| m.get("content"))) {
        Some(c) => c,
        None => return Vec::new(),
    };
    let arr = match content.as_array() { Some(a) => a, None => return Vec::new() };

    let mut out = Vec::new();
    for block in arr {
        let obj = match block.as_object() { Some(o) => o, None => continue };
        if obj.get("type").and_then(|v| v.as_str()) != Some("image") { continue; }
        let source = match obj.get("source").and_then(|v| v.as_object()) { Some(s) => s, None => continue };
        if source.get("type").and_then(|v| v.as_str()) != Some("base64") { continue; }
        let data = match source.get("data").and_then(|v| v.as_str()) { Some(d) => d, None => continue };
        let media_type = source.get("media_type").and_then(|v| v.as_str()).unwrap_or("image/png").to_string();
        let bytes = match base64::engine::general_purpose::STANDARD.decode(data) { Ok(b) => b, Err(_) => continue };
        let mut h = Sha256::new();
        h.update(&bytes);
        let hex = h.finalize().iter().map(|b| format!("{:02x}", b)).collect::<String>();
        out.push((hex, media_type, bytes));
    }
    out
}

/// Save image bytes to the content-addressed store at
/// ~/claude-archive/images/<sha[..2]>/<sha>.<ext>, returning the path.
/// Idempotent: skips write if file already present with matching length.
#[cfg(feature = "pg-backend")]
fn save_image_bytes(sha: &str, media_type: &str, bytes: &[u8]) -> Result<PathBuf> {
    let bucket = &sha[..2];
    let dir = home().join("claude-archive/images").join(bucket);
    fs::create_dir_all(&dir)?;
    let path = dir.join(format!("{}.{}", sha, ext_for_media_type(media_type)));
    if let Ok(meta) = fs::metadata(&path) {
        if meta.len() as usize == bytes.len() { return Ok(path); }
    }
    fs::write(&path, bytes)?;
    Ok(path)
}

/// Find the JSONL path for a (project, session_id) pair.
/// Project slug is the directory name under ~/.claude/projects/.
#[cfg(feature = "pg-backend")]
fn jsonl_path_for(project: &str, session_id: &str) -> PathBuf {
    home().join(".claude/projects").join(project).join(format!("{}.jsonl", session_id))
}

#[cfg(feature = "pg-backend")]
fn ocr_engine_name() -> &'static str {
    if cfg!(target_os = "macos") { "apple-vision" }
    else if cfg!(target_os = "windows") { "windows-media-ocr" }
    else { "tesseract" }
}

#[cfg(feature = "pg-backend")]
fn cmd_ocr_missing(workers: usize, limit: usize, project_prefix: Option<String>) -> Result<()> {
    use std::collections::HashMap;

    let mut pg = pg_connect()?;

    // Quick stats
    let cache_total: i64 = pg.query_one("SELECT COUNT(*) FROM image_ocr_cache", &[])?.get(0);
    let ocr_total:   i64 = pg.query_one("SELECT COUNT(*) FROM image_ocr", &[])?.get(0);
    println!("image_ocr_cache: {} rows / image_ocr: {} rows (before)", cache_total, ocr_total);

    // Same prefix filter as embed-missing — bluesea must not try to OCR
    // images from -Users-jrjohn-* msgs whose jsonl lives on Mac (and vice
    // versa). Without this, the foreign host prints "JSONL not found"
    // warnings every cron cycle.
    let (prefix_clause, prefix_binds) = project_prefix_filter_pg(project_prefix.as_deref(), 1);

    // Find msg rows that mention [IMG:...] and are not yet fully OCR'd.
    // We over-select (some rows might already be partially done); per-image
    // dedup happens at the (session_id, parent_seq, image_index) UNIQUE constraint.
    let limit_clause = if limit > 0 { format!("LIMIT {}", limit) } else { String::new() };
    let select_sql = format!(
        "SELECT id, session_id, project, seq, ts, content
         FROM msg
         WHERE content LIKE '%[IMG:%'{}
         ORDER BY id DESC {}",
        prefix_clause, limit_clause
    );
    let prefix_params: Vec<&(dyn postgres::types::ToSql + Sync)> =
        prefix_binds.iter().map(|s| s as &(dyn postgres::types::ToSql + Sync)).collect();
    let candidates = pg.query(&select_sql, &prefix_params[..])?;
    if candidates.is_empty() {
        println!("ocr-missing: no [IMG:...] sentinels in msg.content — nothing to do");
        return Ok(());
    }

    // Pre-fetch which (session_id, parent_seq, image_index) already exist in image_ocr
    let existing_rows = pg.query(
        "SELECT session_id, parent_seq, image_index FROM image_ocr",
        &[],
    )?;
    let mut done_set: HashSet<(String, i32, i32)> = HashSet::new();
    for r in existing_rows {
        done_set.insert((r.get(0), r.get(1), r.get(2)));
    }

    // Pre-fetch cache for fast skip on miss-detection
    let cache_rows = pg.query("SELECT sha256, ocr_text FROM image_ocr_cache", &[])?;
    let mut cache: HashMap<String, String> = HashMap::new();
    for r in cache_rows {
        cache.insert(r.get(0), r.get(1));
    }
    drop(pg);

    // Plan: per-candidate work units
    struct WorkItem {
        session_id: String,
        project: String,
        parent_seq: i32,
        ts: Option<chrono::DateTime<Utc>>,
        image_index: i32,
        sha: String,
        cached_text: Option<String>,
    }

    let mut work: Vec<WorkItem> = Vec::new();

    // For sentinel detection on msg.content side, we scan substring matches
    // and pair each with image_index based on its order in that message.
    for row in &candidates {
        let session_id: String = row.get(1);
        let project:    String = row.get(2);
        let parent_seq: i32    = row.get(3);
        let ts: Option<chrono::DateTime<Utc>> = row.get(4);
        let content:    String = row.get(5);

        // Find all [IMG:<64-hex>] substrings in order.
        let mut shas_in_msg: Vec<String> = Vec::new();
        let bytes = content.as_bytes();
        let mut i = 0;
        while i + 5 < bytes.len() {
            if &bytes[i..i+5] == b"[IMG:" {
                // Expect 64 hex chars then ']'
                if i + 5 + 64 < bytes.len() && bytes[i + 5 + 64] == b']' {
                    let hex = &content[i+5..i+5+64];
                    if hex.chars().all(|c| c.is_ascii_hexdigit()) {
                        shas_in_msg.push(hex.to_ascii_lowercase());
                        i += 5 + 64 + 1;
                        continue;
                    }
                }
            }
            i += 1;
        }
        if shas_in_msg.is_empty() { continue; }

        for (image_index, sha) in shas_in_msg.into_iter().enumerate() {
            let key = (session_id.clone(), parent_seq, image_index as i32);
            if done_set.contains(&key) { continue; }
            let cached_text = cache.get(&sha).cloned();
            work.push(WorkItem {
                session_id: session_id.clone(),
                project: project.clone(),
                parent_seq,
                ts,
                image_index: image_index as i32,
                sha,
                cached_text,
            });
        }
    }

    if work.is_empty() {
        println!("ocr-missing: nothing pending (all [IMG:...] already in image_ocr)");
        return Ok(());
    }
    let cached_hits = work.iter().filter(|w| w.cached_text.is_some()).count();
    println!("ocr-missing: {} pending (cache hits: {}, fresh OCR: {})",
        work.len(), cached_hits, work.len() - cached_hits);

    // For "fresh OCR" items we need raw bytes — load JSONL once per session.
    // Cache hits are processed in one shot at the end (no file IO needed).
    // We do this serially per session for simplicity, parallel inside via rayon
    // is overkill for screenshot OCR (low volume, Apple Vision is already fast).

    use std::collections::BTreeMap;
    // Group fresh-OCR work by (project, session_id) so we read each JSONL once.
    let mut fresh_by_session: BTreeMap<(String, String), Vec<usize>> = BTreeMap::new();
    let mut cached_indices: Vec<usize> = Vec::new();
    for (idx, w) in work.iter().enumerate() {
        if w.cached_text.is_some() {
            cached_indices.push(idx);
        } else {
            fresh_by_session
                .entry((w.project.clone(), w.session_id.clone()))
                .or_default()
                .push(idx);
        }
    }

    // Concurrent OCR using rayon, but only across distinct JSONL files
    // (so within a file we keep a single pass). For our use case each session
    // typically has 0-3 images, so this isn't a big win — but matches the
    // existing embed-missing rayon pattern for consistency.
    use rayon::prelude::*;
    let pool = rayon::ThreadPoolBuilder::new().num_threads(workers).build()?;
    let pg_mu = Mutex::new(pg_connect()?);
    let host = whoami_short();

    // Phase 1: process cached hits (no IO besides INSERTs)
    {
        let mut p = pg_mu.lock().unwrap();
        let mut tx = p.transaction()?;
        let stmt = tx.prepare(
            "INSERT INTO image_ocr (session_id, project, parent_seq, image_index, sha256, ts, content)
             VALUES ($1, $2, $3, $4, $5, $6, $7)
             ON CONFLICT (session_id, parent_seq, image_index) DO NOTHING",
        )?;
        for idx in &cached_indices {
            let w = &work[*idx];
            let text = w.cached_text.as_ref().unwrap();
            tx.execute(&stmt, &[
                &w.session_id, &w.project, &w.parent_seq, &w.image_index,
                &w.sha, &w.ts, &text,
            ])?;
        }
        drop(stmt);
        tx.commit()?;
        if !cached_indices.is_empty() {
            println!("  inserted {} image_ocr rows from cache", cached_indices.len());
        }
    }

    // Phase 2: fresh OCR per session JSONL, parallel across sessions
    let session_work: Vec<((String, String), Vec<usize>)> = fresh_by_session.into_iter().collect();
    pool.install(|| {
        session_work.par_iter().for_each(|((project, session_id), indices)| {
            let jsonl_path = jsonl_path_for(project, session_id);
            if !jsonl_path.exists() {
                eprintln!("  !! JSONL not found: {} (skipping {} items)", jsonl_path.display(), indices.len());
                return;
            }

            // Group target work by parent_seq so we walk the file once
            let mut by_seq: BTreeMap<i32, Vec<usize>> = BTreeMap::new();
            for idx in indices {
                by_seq.entry(work[*idx].parent_seq).or_default().push(*idx);
            }

            let f = match fs::File::open(&jsonl_path) {
                Ok(f) => f,
                Err(e) => { eprintln!("  !! cannot open {}: {}", jsonl_path.display(), e); return; }
            };
            let reader = BufReader::new(f);

            for (seq, line_res) in reader.lines().enumerate() {
                let line = match line_res { Ok(l) => l, Err(_) => continue };
                let seq_i = seq as i32;
                let targets = match by_seq.get(&seq_i) { Some(t) => t, None => continue };

                let blocks = extract_image_blocks(&line);
                if blocks.is_empty() {
                    eprintln!("  !! no image blocks at {}:{} (sentinels expected {})", jsonl_path.display(), seq, targets.len());
                    continue;
                }

                for idx in targets {
                    let w = &work[*idx];
                    let want = w.image_index as usize;
                    let (sha, media_type, bytes) = match blocks.get(want) {
                        Some(t) => t,
                        None => { eprintln!("  !! image_index {} not found in seq {} of {}", want, seq, jsonl_path.display()); continue; }
                    };
                    if sha != &w.sha {
                        eprintln!("  !! sha mismatch at {} seq {} idx {}: expected {} got {}", jsonl_path.display(), seq, want, w.sha, sha);
                        continue;
                    }

                    let saved = match save_image_bytes(sha, media_type, bytes) {
                        Ok(p) => p,
                        Err(e) => { eprintln!("  !! save_image_bytes({}): {}", sha, e); continue; }
                    };

                    let ocr_text = match run_ocr_cli(&saved) {
                        Ok(t) => t,
                        Err(e) => { eprintln!("  !! OCR {}: {}", sha, e); continue; }
                    };
                    let ocr_text = ocr_text.trim().to_string();
                    let width: Option<i32> = None;   // could probe with image crate later
                    let height: Option<i32> = None;
                    let byte_size: i32 = bytes.len() as i32;

                    let mut p = pg_mu.lock().unwrap();
                    let mut tx = match p.transaction() { Ok(t) => t, Err(e) => { eprintln!("  !! begin tx: {}", e); continue; } };
                    let r1 = tx.execute(
                        "INSERT INTO image_ocr_cache (sha256, media_type, width, height, byte_size, ocr_text, engine, ocr_host)
                         VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                         ON CONFLICT (sha256) DO NOTHING",
                        &[&w.sha, media_type, &width, &height, &byte_size, &ocr_text, &ocr_engine_name(), &host],
                    );
                    if let Err(e) = r1 { eprintln!("  !! insert cache {}: {}", w.sha, e); let _ = tx.rollback(); continue; }
                    let r2 = tx.execute(
                        "INSERT INTO image_ocr (session_id, project, parent_seq, image_index, sha256, ts, content)
                         VALUES ($1, $2, $3, $4, $5, $6, $7)
                         ON CONFLICT (session_id, parent_seq, image_index) DO NOTHING",
                        &[&w.session_id, &w.project, &w.parent_seq, &w.image_index, &w.sha, &w.ts, &ocr_text],
                    );
                    if let Err(e) = r2 { eprintln!("  !! insert image_ocr {}: {}", w.sha, e); let _ = tx.rollback(); continue; }
                    if let Err(e) = tx.commit() { eprintln!("  !! commit {}: {}", w.sha, e); continue; }
                    println!("  + {} ({} bytes, {} chars OCR)", &w.sha[..12], byte_size, ocr_text.len());
                }
            }
        });
    });

    println!("ocr-missing: done.");
    Ok(())
}

// ─────────────────────────── doctor ───────────────────────────

fn whoami_short() -> String {
    env::var("USER")
        .or_else(|_| env::var("USERNAME"))
        .unwrap_or_else(|_| "unknown".to_string())
}

fn cmd_doctor() -> Result<()> {
    let archive = home().join("claude-archive");
    let db_p = db_path();
    let mut warns: u32 = 0;
    let mut fails: u32 = 0;

    let mark = |status: char, msg: &str| println!("  {} {}", status, msg);

    println!("==> claude-session-archive doctor");
    println!("    archive: {}", archive.display());
    println!("    db:      {}", db_p.display());
    if cfg!(feature = "pg-backend") {
        println!("    backend: pg-backend feature ENABLED (search routes to PG)");
    } else {
        println!("    backend: sqlite (default)");
    }
    println!();

    // [tooling] cargo (rebuild needs it), sqlite3 + jq optional
    println!("[tooling]");
    let probe = |cmd: &str, optional: bool, warns: &mut u32, fails: &mut u32| {
        let ok = std::process::Command::new(cmd)
            .arg("--version")
            .output()
            .map(|o| o.status.success())
            .unwrap_or(false);
        if ok {
            mark('✓', &format!("{}: present", cmd));
        } else if optional {
            mark('⚠', &format!("{}: missing (optional)", cmd));
            *warns += 1;
        } else {
            mark('✗', &format!("{}: missing (required for rebuild)", cmd));
            *fails += 1;
        }
    };
    probe("cargo", false, &mut warns, &mut fails);
    probe("sqlite3", true, &mut warns, &mut fails);
    if !cfg!(target_os = "windows") {
        probe("jq", true, &mut warns, &mut fails);
    }

    // [storage] dir + DB + perms
    println!("\n[storage]");
    if archive.is_dir() {
        mark('✓', &format!("archive dir exists ({})", archive.display()));
    } else {
        mark('✗', &format!("archive dir missing: {}", archive.display()));
        fails += 1;
    }
    if db_p.is_file() {
        let meta = fs::metadata(&db_p)?;
        let mb = meta.len() as f64 / 1024.0 / 1024.0;
        mark('✓', &format!("db: {:.1} MB", mb));
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = meta.permissions().mode() & 0o777;
            if mode == 0o600 {
                mark('✓', &format!("db perms: 0{:o} (owner-only)", mode));
            } else {
                mark('⚠', &format!("db perms: 0{:o} (recommended 0600 — chmod 600 the file)", mode));
                warns += 1;
            }
        }
    } else {
        mark('✗', &format!("db missing: {}", db_p.display()));
        fails += 1;
    }

    // [database] msg / msg_vec / backlog / stale / latest ts
    if db_p.is_file() {
        println!("\n[database]");
        let conn = open_db_with_vec()?;
        let msg_total: i64 = conn.query_row("SELECT COUNT(*) FROM msg", [], |r| r.get(0))?;
        let vec_total: i64 = conn.query_row("SELECT COUNT(*) FROM msg_vec", [], |r| r.get(0))?;
        mark('•', &format!("msg rows:     {}", msg_total));
        mark('•', &format!("msg_vec rows: {}", vec_total));

        let backlog: i64 = conn.query_row(
            "SELECT COUNT(*) FROM msg m LEFT JOIN msg_vec v ON v.rowid = m.rowid \
             WHERE v.rowid IS NULL AND length(m.content) >= 5",
            [],
            |r| r.get(0),
        )?;
        if backlog > 0 {
            mark('⚠', &format!("embed backlog: {} (run: crs embed-missing)", backlog));
            warns += 1;
        } else {
            mark('✓', "embed backlog: 0");
        }

        // Stale rowids — vec0 LEFT JOIN ... IS NULL is unreliable, scan with HashSet
        let msg_ids: HashSet<i64> = conn
            .prepare("SELECT rowid FROM msg")?
            .query_map([], |r| r.get::<_, i64>(0))?
            .collect::<rusqlite::Result<HashSet<i64>>>()?;
        let stale = conn
            .prepare("SELECT rowid FROM msg_vec")?
            .query_map([], |r| r.get::<_, i64>(0))?
            .filter_map(|r| r.ok())
            .filter(|r| !msg_ids.contains(r))
            .count();
        if stale > 0 {
            mark('⚠', &format!("msg_vec stale rowids: {} (run: crs prune-vec)", stale));
            warns += 1;
        } else {
            mark('✓', "msg_vec stale rowids: 0");
        }

        if let Ok(latest_ts) = conn.query_row::<String, _, _>("SELECT MAX(ts) FROM msg", [], |r| r.get(0)) {
            mark('•', &format!("latest msg ts: {}", latest_ts));
        }
    }

    // [schedule] launchd / cron / Scheduled Task
    println!("\n[schedule]");
    let user = whoami_short();
    if cfg!(target_os = "macos") {
        let label = format!("com.{}.claude-archive", user);
        match std::process::Command::new("launchctl").arg("list").output() {
            Ok(o) if o.status.success() => {
                let s = String::from_utf8_lossy(&o.stdout);
                if s.contains(&label) {
                    mark('✓', &format!("launchd: {} loaded", label));
                } else {
                    mark('✗', &format!("launchd: {} not loaded", label));
                    fails += 1;
                }
            }
            _ => {
                mark('⚠', "launchctl not available");
                warns += 1;
            }
        }
    } else if cfg!(target_os = "linux") {
        match std::process::Command::new("crontab").arg("-l").output() {
            Ok(o) if o.status.success() => {
                let s = String::from_utf8_lossy(&o.stdout);
                if s.contains("crs build") || s.contains("claude-archive") {
                    mark('✓', "cron: crs build entry present");
                } else {
                    mark('✗', "cron: no entry for crs build (run install.sh)");
                    fails += 1;
                }
            }
            _ => {
                mark('⚠', "crontab -l failed (no user crontab?)");
                warns += 1;
            }
        }
    } else if cfg!(target_os = "windows") {
        let out = std::process::Command::new("powershell")
            .args([
                "-NoProfile",
                "-Command",
                "Get-ScheduledTask -TaskName ClaudeArchiveIngest -ErrorAction SilentlyContinue | Select-Object -ExpandProperty TaskName",
            ])
            .output();
        match out {
            Ok(o) => {
                let s = String::from_utf8_lossy(&o.stdout);
                if s.contains("ClaudeArchiveIngest") {
                    mark('✓', "scheduled task: ClaudeArchiveIngest registered");
                } else {
                    mark('✗', "scheduled task: ClaudeArchiveIngest missing (run install.ps1)");
                    fails += 1;
                }
            }
            _ => {
                mark('⚠', "could not query Scheduled Tasks");
                warns += 1;
            }
        }
    }

    // [hooks] SessionStart
    println!("\n[hooks]");
    let settings = home().join(".claude/settings.json");
    if settings.is_file() {
        let s = fs::read_to_string(&settings).unwrap_or_default();
        if s.contains("gen-recent") {
            mark('✓', "SessionStart hook: crs gen-recent present");
        } else {
            mark('⚠', &format!("SessionStart hook missing in {}", settings.display()));
            warns += 1;
        }
    } else {
        mark('⚠', &format!("settings.json not found: {}", settings.display()));
        warns += 1;
    }

    // [ollama] daemon + model
    println!("\n[ollama]");
    let client = http_client()?;
    match client.get("http://localhost:11434/api/tags").send() {
        Ok(resp) if resp.status().is_success() => {
            mark('✓', "daemon: reachable at localhost:11434");
            let body = resp.text().unwrap_or_default();
            if body.contains(MODEL) {
                mark('✓', &format!("model {}: pulled", MODEL));
            } else {
                mark('⚠', &format!("model {} not pulled (run: ollama pull {})", MODEL, MODEL));
                warns += 1;
            }
        }
        _ => {
            mark('⚠', "daemon: not reachable (vsearch / auto_recent will be skipped)");
            warns += 1;
        }
    }

    // [pg-backend] PG connectivity + pgsearchd daemon (only when feature enabled)
    #[cfg(feature = "pg-backend")]
    {
        println!("\n[pg-backend]");
        match pg_config_url() {
            Err(e) => {
                mark('✗', &format!("pg config: {}", e));
                fails += 1;
            }
            Ok(_) => {
                mark('✓', "pg config: env vars present");
                match pg_connect() {
                    Ok(mut c) => {
                        let v: Result<i64, _> = c.query_one("SELECT 1::bigint", &[]).and_then(|r| Ok(r.get(0)));
                        if v.is_ok() {
                            mark('✓', "pg connect: SELECT 1 succeeded");
                            if let Ok(r) = c.query_one("SELECT COUNT(*) FROM msg", &[]) {
                                let n: i64 = r.get(0);
                                mark('•', &format!("pg msg rows: {}", n));
                            }
                        } else {
                            mark('⚠', "pg connect: SELECT 1 failed");
                            warns += 1;
                        }
                    }
                    Err(e) => {
                        mark('✗', &format!("pg connect failed: {}", e));
                        fails += 1;
                    }
                }
                #[cfg(unix)]
                {
                    if let Ok(sock) = pgsearchd_socket_path() {
                        if sock.exists() {
                            mark('✓', &format!("pgsearchd socket: {}", sock.display()));
                        } else {
                            mark('⚠', &format!("pgsearchd socket missing ({}). Run: crs pgsearchd", sock.display()));
                            warns += 1;
                        }
                    }
                }
            }
        }
    }

    println!();
    println!("==> Summary: {} fail / {} warn", fails, warns);
    if fails > 0 {
        std::process::exit(2);
    } else if warns > 0 {
        std::process::exit(1);
    }
    Ok(())
}

// ─────────────────────────── prune-vec ───────────────────────────

fn cmd_prune_vec(dry_run: bool) -> Result<()> {
    let conn = open_db_with_vec()?;

    println!("==> scanning msg_vec for stale rowids...");
    let msg_ids: HashSet<i64> = conn
        .prepare("SELECT rowid FROM msg")?
        .query_map([], |r| r.get::<_, i64>(0))?
        .collect::<rusqlite::Result<HashSet<i64>>>()?;
    let stale: Vec<i64> = conn
        .prepare("SELECT rowid FROM msg_vec")?
        .query_map([], |r| r.get::<_, i64>(0))?
        .filter_map(|r| r.ok())
        .filter(|r| !msg_ids.contains(r))
        .collect();

    println!("    msg rows:     {}", msg_ids.len());
    println!("    stale rowids: {}", stale.len());
    if stale.is_empty() {
        println!("    nothing to prune.");
        return Ok(());
    }
    if dry_run {
        println!("    (dry-run) — no rows deleted. Re-run without --dry-run to apply.");
        return Ok(());
    }

    let mut del_stmt = conn.prepare("DELETE FROM msg_vec WHERE rowid = ?1")?;
    let mut deleted = 0usize;
    let mut errors = 0usize;
    for (i, rowid) in stale.iter().enumerate() {
        match del_stmt.execute(params![rowid]) {
            Ok(_) => deleted += 1,
            Err(e) => {
                errors += 1;
                eprintln!("delete rowid={} err={}", rowid, e);
            }
        }
        if (i + 1) % 500 == 0 {
            println!("  progress {}/{}", i + 1, stale.len());
        }
    }
    println!("    deleted: {}  errors: {}", deleted, errors);
    Ok(())
}

// ─────────────────────────── PG backend (feature-gated) ───────────────────────────
//
// Talks to a remote PostgreSQL + pgvector instance. Connection details from env vars:
//   CRS_PG_URL                           full libpq connection string (overrides components)
//   CRS_PG_HOST / PORT / USER / PASSWORD / DB    individual components
// CRS_PG_PASSWORD is REQUIRED — there is no default. CRS_PG_DB defaults to `archive_main`,
// HOST/PORT/USER default to localhost/5432/archive.
//
// Schema expected on the PG side:
//   CREATE TABLE msg (
//     id BIGSERIAL PRIMARY KEY,
//     session_id TEXT, project TEXT, seq INTEGER,
//     ts TIMESTAMPTZ, role TEXT, tool_name TEXT, content TEXT,
//     content_tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED,
//     embedding vector(1024)
//   );
//   CREATE INDEX msg_tsv_gin ON msg USING gin(content_tsv);
//   CREATE INDEX msg_embedding_hnsw ON msg USING hnsw(embedding vector_cosine_ops);
//   CREATE UNIQUE INDEX msg_session_seq ON msg(session_id, seq);
//
// See references/pg-backend.md for full setup.

#[cfg(feature = "pg-backend")]
const PG_EMBED_MODEL: &str = "bge-m3";
#[cfg(feature = "pg-backend")]
const PG_VEC_DIM: usize = 1024;

#[cfg(feature = "pg-backend")]
fn pg_config_url() -> Result<String> {
    if let Ok(url) = env::var("CRS_PG_URL") {
        if !url.is_empty() {
            return Ok(with_account_options(url));
        }
    }
    let host = env::var("CRS_PG_HOST").unwrap_or_else(|_| "localhost".to_string());
    let port = env::var("CRS_PG_PORT").unwrap_or_else(|_| "5432".to_string());
    let user = env::var("CRS_PG_USER").unwrap_or_else(|_| "archive".to_string());
    let pass = env::var("CRS_PG_PASSWORD").map_err(|_| {
        anyhow!("CRS_PG_PASSWORD env var required (or set CRS_PG_URL). See references/pg-backend.md")
    })?;
    let db = env::var("CRS_PG_DB").unwrap_or_else(|_| "archive_main".to_string());
    Ok(with_account_options(format!(
        "host={host} port={port} user={user} password={pass} dbname={db} sslmode=require"
    )))
}

/// The Claude account this machine is logged in as (`~/.claude.json` →
/// `oauthAccount.emailAddress` / `organizationUuid`). Sent as session settings
/// `crs.claude_email` / `crs.claude_org` at connect time; `msg` columns
/// `claude_email` / `claude_org` default to them, so every INSERT path (direct,
/// async batch, daemon RPC) is tagged without touching the INSERTs. A DB without
/// those columns simply ignores the settings. Self-reported by the client, so it
/// is for lookup and catching mistakes, not proof of identity.
#[cfg(feature = "pg-backend")]
fn claude_account() -> (Option<String>, Option<String>) {
    let path = env::var("CLAUDE_CONFIG_DIR").ok().filter(|d| !d.is_empty())
        .map(|d| PathBuf::from(d).join(".claude.json"))
        .or_else(|| dirs::home_dir().map(|h| h.join(".claude.json")));
    let Some(text) = path.and_then(|p| fs::read_to_string(p).ok()) else { return (None, None) };
    parse_claude_account(&text)
}

#[cfg(feature = "pg-backend")]
fn parse_claude_account(text: &str) -> (Option<String>, Option<String>) {
    let Ok(v) = serde_json::from_str::<serde_json::Value>(text) else { return (None, None) };
    let acct = &v["oauthAccount"];
    let get = |k: &str| acct.get(k).and_then(|x| x.as_str()).map(str::to_string).filter(|s| safe_option_value(s));
    (get("emailAddress"), get("organizationUuid"))
}

/// Only characters that need no escaping inside libpq `options='-c k=v'`.
#[cfg(feature = "pg-backend")]
fn safe_option_value(s: &str) -> bool {
    !s.is_empty() && s.len() <= 200
        && s.chars().all(|c| c.is_ascii_alphanumeric() || "@._+-".contains(c))
}

#[cfg(feature = "pg-backend")]
fn with_account_options(url: String) -> String {
    if env::var("CRS_NO_ACCOUNT_TAG").is_ok_and(|v| !v.is_empty()) { return url; }
    let (email, org) = claude_account();
    account_options_url(url, email.as_deref(), org.as_deref())
}

#[cfg(feature = "pg-backend")]
fn account_options_url(url: String, email: Option<&str>, org: Option<&str>) -> String {
    // A caller-supplied options= wins; a second one would silently replace it.
    if url.contains("options=") { return url; }
    let mut opts = Vec::new();
    if let Some(e) = email.filter(|s| safe_option_value(s)) { opts.push(format!("-c crs.claude_email={e}")); }
    if let Some(o) = org.filter(|s| safe_option_value(s)) { opts.push(format!("-c crs.claude_org={o}")); }
    if opts.is_empty() { return url; }
    format!("{url} options='{}'", opts.join(" "))
}

#[cfg(feature = "pg-backend")]
fn embed_pg_query(client: &reqwest::blocking::Client, text: &str) -> Result<Vec<f32>> {
    let body = serde_json::json!({ "model": PG_EMBED_MODEL, "input": text });
    let resp: EmbedResponse = ollama_post(client, &ollama_url()).json(&body).send()?.error_for_status()?.json()?;
    let v = resp.embeddings.into_iter().next().ok_or_else(|| anyhow!("ollama returned no embedding"))?;
    if v.len() != PG_VEC_DIM {
        bail!("expected {}-dim, got {}", PG_VEC_DIM, v.len());
    }
    Ok(v)
}

/// One question and its vector, computed at most once however many legs ask for it: the
/// first caller asks Ollama, the others wait for that answer. Until 2026-12-31 one osearch
/// embedded the same sentence four times.
#[cfg(feature = "pg-backend")]
struct QueryVec<'a> { text: &'a str, cell: std::sync::OnceLock<Option<Vec<f32>>> }

#[cfg(feature = "pg-backend")]
impl<'a> QueryVec<'a> {
    fn new(text: &'a str) -> Self { Self { text, cell: std::sync::OnceLock::new() } }
    /// None when Ollama could not answer; the word-search leg still works then.
    fn vec(&self) -> Option<&[f32]> { self.vec_with(|t| embed_pg_query(&http_client()?, t)) }
    fn vec_with(&self, embed: impl FnOnce(&str) -> Result<Vec<f32>>) -> Option<&[f32]> {
        self.cell.get_or_init(|| embed(self.text).map_err(|e| eprintln!("  (embedding failed: {e})")).ok()).as_deref()
    }
}

/// A query vector sent over the socket; None unless it is exactly the expected size.
#[cfg(feature = "pg-backend")]
fn vec_from_json(v: Option<&serde_json::Value>) -> Option<Vec<f32>> {
    let v: Vec<f32> = v?.as_array()?.iter().map(|x| x.as_f64().map(|f| f as f32)).collect::<Option<_>>()?;
    (v.len() == PG_VEC_DIM && v.iter().all(|f| f.is_finite())).then_some(v)
}

#[cfg(feature = "pg-backend")]
fn pg_connect() -> Result<postgres::Client> {
    // TLS via native-tls. Server cert must validate against system trust roots
    // (e.g. Let's Encrypt cert on your VPS hostname).
    let native = native_tls::TlsConnector::new()?;
    let tls = postgres_native_tls::MakeTlsConnector::new(native);
    let url = pg_config_url()?;
    Ok(postgres::Client::connect(&url, tls)?)
}

// ───────── async PG with a userspace timeout (macOS direct-build path) ─────────
// macOS has no TCP_USER_TIMEOUT and its postgres TCP keepalive emits no probes
// (verified: tcpdump shows 0 probes), so a connection the server kills
// (statement_timeout / idle_in_transaction_session_timeout) or that the WAN path
// silently drops leaves the *sync* client blocked forever inside SSLRead — the
// documented rust-postgres infinite-read-timeout hang. tokio::time::timeout gives
// a real userspace deadline: dropping the future cancels the await, so we detect
// the dead connection, reconnect, and retry (ingest is idempotent via ON CONFLICT).
// Scoped to the build_direct path only; search / daemon keep the sync client.
#[cfg(all(feature = "pg-backend", unix))]
struct AsyncPg {
    rt: tokio::runtime::Runtime,
    client: tokio_postgres::Client,
    url: String,
}

#[cfg(all(feature = "pg-backend", unix))]
impl AsyncPg {
    const OP_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(30);
    const CONNECT_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(20);

    fn connect() -> Result<Self> {
        let url = pg_config_url()?;
        let rt = tokio::runtime::Builder::new_current_thread().enable_all().build()?;
        let client = Self::dial(&rt, &url)?;
        Ok(Self { rt, client, url })
    }

    // Open one connection and spawn its driver onto the current-thread runtime.
    // The driver task only advances while we are inside block_on, which is exactly
    // when queries run — fine for this sequential single-connection ingest.
    fn dial(rt: &tokio::runtime::Runtime, url: &str) -> Result<tokio_postgres::Client> {
        let native = native_tls::TlsConnector::new()?;
        let tls = postgres_native_tls::MakeTlsConnector::new(native);
        let url = url.to_string();
        rt.block_on(async move {
            let connect = tokio_postgres::connect(&url, tls);
            let (client, conn) = match tokio::time::timeout(Self::CONNECT_TIMEOUT, connect).await {
                Ok(r) => r?,
                Err(_) => anyhow::bail!("pg connect timed out after {:?}", Self::CONNECT_TIMEOUT),
            };
            tokio::spawn(async move { let _ = conn.await; });
            Ok::<_, anyhow::Error>(client)
        })
    }

    fn reconnect(&mut self) -> Result<()> {
        self.client = Self::dial(&self.rt, &self.url)?;
        Ok(())
    }

    // Run `f` (which drives a block_on to completion → owned Result, no future
    // escapes). On timeout/error: reconnect and run once more. `f` borrows &self
    // (shared rt + client); reconnect is &mut, sequenced after f returns, so the
    // borrows never overlap.
    fn attempt<T>(&mut self, f: impl Fn(&Self) -> Result<T>) -> Result<T> {
        match f(self) {
            Ok(v) => Ok(v),
            Err(e) => {
                eprintln!("  (pg retry after: {e})");
                self.reconnect()?;
                f(self)
            }
        }
    }

    fn query_opt(&mut self, sql: &str, params: &[&(dyn tokio_postgres::types::ToSql + Sync)])
        -> Result<Option<tokio_postgres::Row>> {
        self.attempt(|s| s.rt.block_on(async {
            match tokio::time::timeout(Self::OP_TIMEOUT, s.client.query_opt(sql, params)).await {
                Ok(Ok(v)) => Ok(v),
                Ok(Err(e)) => Err(anyhow::anyhow!("pg query_opt: {e}")),
                Err(_) => Err(anyhow::anyhow!("pg query_opt timed out after {:?}", Self::OP_TIMEOUT)),
            }
        }))
    }
    fn query(&mut self, sql: &str, params: &[&(dyn tokio_postgres::types::ToSql + Sync)])
        -> Result<Vec<tokio_postgres::Row>> {
        self.attempt(|s| s.rt.block_on(async {
            match tokio::time::timeout(Self::OP_TIMEOUT, s.client.query(sql, params)).await {
                Ok(Ok(v)) => Ok(v),
                Ok(Err(e)) => Err(anyhow::anyhow!("pg query: {e}")),
                Err(_) => Err(anyhow::anyhow!("pg query timed out after {:?}", Self::OP_TIMEOUT)),
            }
        }))
    }
    fn query_one(&mut self, sql: &str, params: &[&(dyn tokio_postgres::types::ToSql + Sync)])
        -> Result<tokio_postgres::Row> {
        self.attempt(|s| s.rt.block_on(async {
            match tokio::time::timeout(Self::OP_TIMEOUT, s.client.query_one(sql, params)).await {
                Ok(Ok(v)) => Ok(v),
                Ok(Err(e)) => Err(anyhow::anyhow!("pg query_one: {e}")),
                Err(_) => Err(anyhow::anyhow!("pg query_one timed out after {:?}", Self::OP_TIMEOUT)),
            }
        }))
    }

    // Insert a batch of msg rows + (optionally) the ingest_state upsert, all inside
    // ONE server transaction wrapped in a single timeout. On timeout/error the whole
    // batch is reconnected + retried — safe because INSERT is ON CONFLICT DO NOTHING
    // and the state upsert is idempotent. Keeping each tx small (≤ COMMIT_BATCH rows)
    // also keeps every statement well under the server's 120s statement_timeout and
    // never leaves a transaction idle past the 60s idle_in_transaction timeout.
    fn ingest_batch(
        &mut self,
        session_id: &str,
        project: &str,
        rows: &[AsyncIngestRow],
        final_state: Option<(&str, f64, i64)>,
    ) -> Result<()> {
        if rows.is_empty() && final_state.is_none() { return Ok(()); }
        self.attempt(|s| s.rt.block_on(async {
            // ONE multi-row INSERT per batch = one WAN round trip instead of one per
            // row (the row-at-a-time version made a build over the WAN impractically
            // slow). A single INSERT statement is atomic even under autocommit, so no
            // explicit transaction is needed, and retry stays safe via ON CONFLICT.
            let fut = async {
                if !rows.is_empty() {
                    use std::fmt::Write as _;
                    let mut sql = String::from(
                        "INSERT INTO msg (session_id, project, seq, ts, role, tool_name, content) VALUES ");
                    let mut params: Vec<&(dyn tokio_postgres::types::ToSql + Sync)> =
                        Vec::with_capacity(rows.len() * 7);
                    let mut n = 1;
                    for (i, r) in rows.iter().enumerate() {
                        if i > 0 { sql.push(','); }
                        let _ = write!(sql, "(${},${},${},${},${},${},${})",
                            n, n + 1, n + 2, n + 3, n + 4, n + 5, n + 6);
                        n += 7;
                        params.push(&session_id);
                        params.push(&project);
                        params.push(&r.seq);
                        params.push(&r.ts);
                        params.push(&r.role);
                        params.push(&r.tool);
                        params.push(&r.content);
                    }
                    sql.push_str(" ON CONFLICT (session_id, seq) DO NOTHING");
                    s.client.execute(sql.as_str(), &params).await?;
                }
                if let Some((path, mtime, lines)) = final_state {
                    s.client.execute(
                        "INSERT INTO ingest_state (file_path, mtime, lines) VALUES ($1,$2,$3)
                         ON CONFLICT (file_path) DO UPDATE SET mtime=EXCLUDED.mtime, lines=EXCLUDED.lines",
                        &[&path, &mtime, &lines],
                    ).await?;
                }
                Ok::<(), tokio_postgres::Error>(())
            };
            match tokio::time::timeout(Self::OP_TIMEOUT, fut).await {
                Ok(Ok(())) => Ok(()),
                Ok(Err(e)) => Err(anyhow::anyhow!("pg ingest_batch: {e}")),
                Err(_) => Err(anyhow::anyhow!("pg ingest_batch timed out after {:?}", Self::OP_TIMEOUT)),
            }
        }))
    }

    // Batch-UPDATE embeddings as ONE multi-row UPDATE ... FROM (VALUES ...) = one
    // WAN round trip per batch (timeout + reconnect-retry). Vectors are rendered as
    // text literals and cast to ::vector server-side.
    fn update_embeddings(&mut self, batch: &[(i64, Vec<f32>)]) -> Result<()> {
        if batch.is_empty() { return Ok(()); }
        let lits: Vec<String> = batch.iter().map(|(_, v)| vec_literal(v)).collect();
        self.attempt(|s| s.rt.block_on(async {
            let fut = async {
                use std::fmt::Write as _;
                let mut sql = String::from("UPDATE msg SET embedding = v.emb::vector FROM (VALUES ");
                let mut params: Vec<&(dyn tokio_postgres::types::ToSql + Sync)> =
                    Vec::with_capacity(batch.len() * 2);
                let mut n = 1;
                for (i, ((id, _), lit)) in batch.iter().zip(lits.iter()).enumerate() {
                    if i > 0 { sql.push(','); }
                    let _ = write!(sql, "(${}::bigint,${}::text)", n, n + 1);
                    n += 2;
                    params.push(id);
                    params.push(lit);
                }
                sql.push_str(") AS v(id, emb) WHERE msg.id = v.id");
                s.client.execute(sql.as_str(), &params).await?;
                Ok::<(), tokio_postgres::Error>(())
            };
            match tokio::time::timeout(Self::OP_TIMEOUT, fut).await {
                Ok(Ok(())) => Ok(()),
                Ok(Err(e)) => Err(anyhow::anyhow!("pg update_embeddings: {e}")),
                Err(_) => Err(anyhow::anyhow!("pg update_embeddings timed out after {:?}", Self::OP_TIMEOUT)),
            }
        }))
    }
}

#[cfg(all(feature = "pg-backend", unix))]
struct AsyncIngestRow {
    seq: i32,
    ts: Option<chrono::DateTime<Utc>>,
    role: String,
    tool: Option<String>,
    content: String,
}

#[cfg(feature = "pg-backend")]
fn pg_latest_msg_ts(slug: &str) -> Result<i64> {
    let mut pg = pg_connect()?;
    let row = pg.query_opt(
        "SELECT EXTRACT(EPOCH FROM MAX(ts))::bigint FROM msg WHERE project = $1",
        &[&slug],
    )?;
    Ok(row.and_then(|r| r.get::<_, Option<i64>>(0)).unwrap_or(0))
}

#[cfg(feature = "pg-backend")]
fn vec_literal(v: &[f32]) -> String {
    let mut s = String::with_capacity(v.len() * 12 + 2);
    s.push('[');
    for (i, f) in v.iter().enumerate() {
        if i > 0 { s.push(','); }
        s.push_str(&f.to_string());
    }
    s.push(']');
    s
}

#[cfg(feature = "pg-backend")]
#[derive(Debug, Clone)]
struct PgRow {
    id: Option<i64>,
    ts: Option<chrono::DateTime<Utc>>,
    project: String,
    session_id: String,
    role: String,
    tool_name: Option<String>,
    content: String,
    score: Option<f64>,
}

/// Boolean csearch on PG: `A AND B`, `A OR B`, `NOT C`, parentheses, "quoted group".
/// PG's `plainto_tsquery` has no operators — it read OR as one more word the row had
/// to contain, so `x OR ACME` returned nothing while `ACME` alone filled the page
/// (found 2026-12-31). Returns None when the query uses no uppercase operator, or does
/// not parse, or would only exclude: those keep the plain every-word-must-match path.
#[cfg(feature = "pg-backend")]
#[derive(Debug, PartialEq)]
enum FtsTok { Open, Close, And, Or, Not, Leaf(String) }

#[cfg(feature = "pg-backend")]
struct FtsBool { leaves: Vec<String>, template: String, has_not: bool }

#[cfg(feature = "pg-backend")]
fn fts_tokens(query: &str) -> Vec<FtsTok> {
    fn flush(word: &mut String, out: &mut Vec<FtsTok>) {
        if word.is_empty() { return; }
        out.push(match word.as_str() {
            "AND" => FtsTok::And, "OR" => FtsTok::Or, "NOT" => FtsTok::Not,
            _ => FtsTok::Leaf(word.clone()),
        });
        word.clear();
    }
    let (mut out, mut word) = (Vec::new(), String::new());
    let mut chars = query.chars();
    while let Some(c) = chars.next() {
        match c {
            '"' => {
                flush(&mut word, &mut out);
                let quoted: String = chars.by_ref().take_while(|&q| q != '"').collect();
                if !quoted.trim().is_empty() { out.push(FtsTok::Leaf(quoted)); }
            }
            '(' => { flush(&mut word, &mut out); out.push(FtsTok::Open); }
            ')' => { flush(&mut word, &mut out); out.push(FtsTok::Close); }
            c if c.is_whitespace() => flush(&mut word, &mut out),
            c => word.push(c),
        }
    }
    flush(&mut word, &mut out);
    out
}

#[cfg(feature = "pg-backend")]
fn parse_fts_bool(query: &str) -> Option<FtsBool> {
    // Each parser returns (template, matches_something): the flag is false for a
    // purely negative expression, which would make the index walk every row.
    fn or(t: &[FtsTok], i: &mut usize, leaves: &mut Vec<String>) -> Option<(String, bool)> {
        let (mut sql, mut positive) = and(t, i, leaves)?;
        while t.get(*i) == Some(&FtsTok::Or) {
            *i += 1;
            let (rhs, p) = and(t, i, leaves)?;
            sql = format!("({sql} || {rhs})");
            positive = positive && p;
        }
        Some((sql, positive))
    }
    fn and(t: &[FtsTok], i: &mut usize, leaves: &mut Vec<String>) -> Option<(String, bool)> {
        let (mut sql, mut positive) = unary(t, i, leaves)?;
        loop {
            match t.get(*i) {
                Some(FtsTok::And) => *i += 1,
                Some(FtsTok::Not | FtsTok::Open | FtsTok::Leaf(_)) => {}
                _ => return Some((sql, positive)),
            }
            let (rhs, p) = unary(t, i, leaves)?;
            sql = format!("({sql} && {rhs})");
            positive = positive || p;
        }
    }
    fn unary(t: &[FtsTok], i: &mut usize, leaves: &mut Vec<String>) -> Option<(String, bool)> {
        let tok = t.get(*i)?;
        *i += 1;
        match tok {
            FtsTok::Not => { let (sql, _) = unary(t, i, leaves)?; Some((format!("(!! {sql})"), false)) }
            FtsTok::Open => {
                let inner = or(t, i, leaves)?;
                if t.get(*i) != Some(&FtsTok::Close) { return None; }
                *i += 1;
                Some(inner)
            }
            FtsTok::Leaf(w) => {
                leaves.push(w.clone());
                Some((format!("plainto_tsquery('@CFG@', ($1::text[])[{}])", leaves.len()), true))
            }
            _ => None,
        }
    }
    let toks = fts_tokens(query);
    if !toks.iter().any(|t| matches!(t, FtsTok::And | FtsTok::Or | FtsTok::Not)) { return None; }
    let (mut i, mut leaves) = (0, Vec::new());
    let (template, positive) = or(&toks, &mut i, &mut leaves)?;
    if i != toks.len() || !positive { return None; }
    let has_not = toks.contains(&FtsTok::Not);
    Some(FtsBool { leaves, template, has_not })
}

/// One lexeme as tsquery text. Quoted, so `:`, `&`, `!` inside it are not operators.
#[cfg(feature = "pg-backend")]
fn tsquery_literal(lexeme: &str) -> String {
    format!("'{}'", lexeme.replace('\\', "\\\\").replace('\'', "''"))
}

#[cfg(feature = "pg-backend")]
fn has_cjk(s: &str) -> bool {
    s.chars().any(|c| matches!(c as u32, 0x3400..=0x9FFF | 0xF900..=0xFAFF))
}

/// osearch's pin leg. A whole question almost never has every word in one message, so
/// the strict leg returned 0 rows on all six real questions replayed against it and
/// osearch ran on meaning alone. When strict finds too little, keep only the RARE words
/// of the question (rarity from PG's own column statistics — no extra table, no LLM)
/// and rank rows by how many of them they contain, rarer words counting more.
#[cfg(feature = "pg-backend")]
fn pg_pin(client: &mut postgres::Client, query: &str, project: Option<&str>, limit: usize, include_img: bool,
          since: Option<chrono::DateTime<Utc>>, until: Option<chrono::DateTime<Utc>>) -> Result<Vec<PgRow>> {
    const ENOUGH: usize = 5;
    let mut rows = pg_fts(client, query, project, limit, include_img, since, until)?;
    if rows.len() >= ENOUGH { return Ok(rows); }
    let seen: std::collections::HashSet<Option<i64>> = rows.iter().map(|r| r.id).collect();
    let relaxed = pg_fts_rare_words(client, query, project, limit, since, until)?;
    rows.extend(relaxed.into_iter().filter(|r| !seen.contains(&r.id)));
    rows.truncate(limit);
    Ok(rows)
}

#[cfg(feature = "pg-backend")]
fn pg_fts_rare_words(client: &mut postgres::Client, query: &str, project: Option<&str>, limit: usize,
                     since: Option<chrono::DateTime<Utc>>, until: Option<chrono::DateTime<Utc>>) -> Result<Vec<PgRow>> {
    const MAX_WORDS: usize = 6;
    const COMMON: f32 = 0.01; // in more than 1% of messages: says nothing about this question
    // High on purpose. "Newest N per word" pushes an old answer out as newer mentions of
    // the word pile up; every match is read to sort by date anyway, so a low cap saves
    // nothing. This only bounds the worst case.
    const PER_WORD: i64 = 5000;
    // CJK words come from the jieba side, everything else from the simple side — the
    // same split the two indexes already have.
    let words = client.query(
        "WITH w AS (
             SELECT 'simple' AS cfg, lexeme FROM unnest(to_tsvector('simple', $1))
             UNION ALL
             SELECT 'jiebacfg', lexeme FROM unnest(to_tsvector('jiebacfg', $1))
         ), f AS (
             SELECT CASE tablename WHEN 'msg' THEN 'simple' ELSE 'jiebacfg' END AS cfg,
                    unnest(most_common_elems::text::text[]) AS lexeme, unnest(most_common_elem_freqs) AS freq
             FROM pg_stats
             WHERE schemaname = 'public'
               AND ((tablename = 'msg' AND attname = 'content_tsv') OR (tablename = 'msg_jieba' AND attname = 'cj'))
         )
         SELECT w.cfg, w.lexeme, COALESCE(f.freq, 0)::real FROM w LEFT JOIN f USING (cfg, lexeme)", &[&query])?;
    let mut picked: Vec<(String, String, f32)> = words.iter()
        .map(|r| (r.get::<_, String>(0), r.get::<_, String>(1), r.get::<_, f32>(2)))
        .filter(|(cfg, w, freq)| (cfg == "jiebacfg") == has_cjk(w) && w.chars().count() >= 2 && *freq < COMMON)
        .collect();
    // Rarest first; between equally rare words the longer one is the more specific.
    picked.sort_by(|a, b| a.2.total_cmp(&b.2).then(b.1.len().cmp(&a.1.len())));
    picked.truncate(MAX_WORDS);
    if picked.is_empty() { return Ok(Vec::new()); }
    let lexemes: Vec<String> = picked.iter().map(|p| tsquery_literal(&p.1)).collect();
    let legs: Vec<String> = picked.iter().enumerate().map(|(i, (cfg, _, freq))| {
        let weight = (1.0 / f64::from(freq.max(0.0005))).ln();
        // The words are already segmented, so they go in as tsquery literals: calling
        // `plainto_tsquery('jiebacfg', …)` again would only repeat the segmentation.
        // `id + 0` keeps the planner on the word index, not a backward primary-key walk.
        let from = if cfg == "simple" {
            format!("msg WHERE content_tsv @@ (($1::text[])[{}])::tsquery", i + 1)
        } else {
            format!("(SELECT id AS jid FROM msg_jieba WHERE cj @@ (($1::text[])[{}])::tsquery
                      ORDER BY id + 0 DESC
                      -- a date or project filter comes later: cutting here would hide old rows
                      LIMIT CASE WHEN $2::text IS NULL AND $4::timestamptz IS NULL AND $5::timestamptz IS NULL THEN {PER_WORD} END) j JOIN msg ON msg.id = j.jid WHERE true", i + 1)
        };
        format!("(SELECT id, ts, {weight:.3}::float8 AS w FROM {from}
                   AND role IN ('user', 'assistant')
                   AND ($2::text IS NULL OR project LIKE $2)
                   AND ($4::timestamptz IS NULL OR ts + interval '0' >= $4) AND ($5::timestamptz IS NULL OR ts + interval '0' <= $5)
                 ORDER BY ts DESC LIMIT {PER_WORD})")
    }).collect();
    // One shared word is a coincidence once the question has three rare ones.
    let min_words: i64 = if picked.len() >= 3 { 2 } else { 1 };
    let sql = format!(
        "WITH hit AS ({}),
         best AS (SELECT id, max(ts) AS ts, sum(w) AS score FROM hit GROUP BY id
                  HAVING count(*) >= {min_words} ORDER BY sum(w) DESC, max(ts) DESC LIMIT $3)
         SELECT m.id, m.ts, m.project, m.session_id, m.role, m.tool_name, m.content
         FROM best b JOIN msg m USING (id) ORDER BY b.score DESC, b.ts DESC", legs.join(" UNION ALL "));
    let proj_like: Option<String> = project.map(|p| format!("%{p}%"));
    let rows = client.query(&sql, &[&lexemes, &proj_like, &(limit as i64), &since, &until])?;
    let mut contents = std::collections::HashSet::new();
    Ok(rows.iter().map(|r| PgRow {
        id: r.get(0), ts: r.get(1), project: r.get(2), session_id: r.get(3),
        role: r.get(4), tool_name: r.get(5), content: r.get(6), score: None,
    }).filter(|r| contents.insert(r.content.clone())).collect())
}

#[cfg(feature = "pg-backend")]
fn pg_fts(client: &mut postgres::Client, query: &str, project: Option<&str>, limit: usize, include_img: bool,
          since: Option<chrono::DateTime<Utc>>, until: Option<chrono::DateTime<Utc>>) -> Result<Vec<PgRow>> {
    // MATERIALIZED CTE forces planner to use GIN index on content_tsv (otherwise
    // PG walks msg_ts_idx backward + filter, scanning thousands of rows; observed
    // 432ms server, 16K filter rows). With CTE, GIN runs first → small result →
    // sort/dedup (~6ms server-side).
    //
    // Plus two filters baked in:
    //   role IN ('user','assistant')        — skip meta events
    //   DISTINCT ON md5(content) (newest kept) — dedup same-content rows, over the
    //   newest `cap` matches only (see the cand CTE for why)
    //
    // v1.15+: optionally UNION ALL with image_ocr (role='image_ocr'), default ON.
    // FTS path doesn't have a numeric rank, so de-emphasis is implicit (ts DESC
    // sort + DISTINCT ON content puts older noise behind newer real msgs).
    let proj_like: Option<String> = project.map(|p| format!("%{}%", p));
    // How many newest matches to look at before dedup. Duplicate-heavy tokens shrink
    // fast (newest 300 "interrupted" rows = 61 distinct contents), so keep >=4x margin
    // over that worst case: 20 candidates per requested row, never fewer than 400.
    let cap = ((limit * 20).max(400)) as i64;
    // `ts + interval '0'` hides the date from the ts index on purpose. For one day the
    // planner walked every message of that day and unpacked its text to look for the word
    // (>25s for "昨天 …"); the word index first, then the date, takes milliseconds.
    let sql = if include_img {
        "WITH msg_cand AS MATERIALIZED (
             -- Candidates carry ONLY (id, ts). The old query carried full content through
             -- DISTINCT ON (content) over EVERY match, so a common token ('error', 53K hits)
             -- detoasted and compared megabytes of text and spilled the sort to disk —
             -- 11.1s server-side, past the 12s hook timeout end to end. Now: newest `cap`
             -- ids first, content fetched for those only, dedup on md5(content).
             -- Identical top-30 to the old query on 11 probe terms (2026-09-14); 'error' 11.1s -> 0.37s.
             SELECT id, ts FROM msg
             WHERE content_tsv @@ plainto_tsquery('simple', $1)
               AND role IN ('user', 'assistant')
               AND ($2::text IS NULL OR project LIKE $2)
               AND ($4::timestamptz IS NULL OR ts + interval '0' >= $4) AND ($5::timestamptz IS NULL OR ts + interval '0' <= $5)
             UNION
             -- Split from the tsv leg so each side hits its own GIN index
             -- (msg_tsv_idx / msg_jieba_cj_idx); an OR here falls back to a Seq Scan.
             SELECT id, ts FROM msg
             WHERE id IN (SELECT id FROM msg_jieba WHERE cj @@ plainto_tsquery('jiebacfg', $1))
               AND role IN ('user', 'assistant')
               AND ($2::text IS NULL OR project LIKE $2)
               AND ($4::timestamptz IS NULL OR ts + interval '0' >= $4) AND ($5::timestamptz IS NULL OR ts + interval '0' <= $5)
         ),
         msg_recent AS (
             SELECT m.id, m.ts, m.project, m.session_id, m.role, m.tool_name, m.content
             FROM (SELECT id FROM msg_cand ORDER BY ts DESC LIMIT $6) r JOIN msg m USING (id)
         ),
         img_hits AS MATERIALIZED (
             SELECT id, ts, project, session_id,
                    'image_ocr'::text AS role, NULL::text AS tool_name, content
             FROM image_ocr
             WHERE content_tsv @@ plainto_tsquery('simple', $1)
               AND ($2::text IS NULL OR project LIKE $2)
               AND ($4::timestamptz IS NULL OR ts + interval '0' >= $4) AND ($5::timestamptz IS NULL OR ts + interval '0' <= $5)
         ),
         hits AS (
             SELECT * FROM msg_recent
             UNION ALL
             SELECT * FROM img_hits
         ),
         deduped AS (
             SELECT DISTINCT ON (md5(content))
                    id, ts, project, session_id, role, tool_name, content
             FROM hits ORDER BY md5(content), ts DESC
         )
         SELECT id, ts, project, session_id, role, tool_name, content
         FROM deduped ORDER BY ts DESC LIMIT $3"
    } else {
        "WITH cand AS MATERIALIZED (
             -- Candidates carry ONLY (id, ts). The old query carried full content through
             -- DISTINCT ON (content) over EVERY match, so a common token ('error', 53K hits)
             -- detoasted and compared megabytes of text and spilled the sort to disk —
             -- 11.1s server-side, past the 12s hook timeout end to end. Now: newest `cap`
             -- ids first, content fetched for those only, dedup on md5(content).
             -- Identical top-30 to the old query on 11 probe terms (2026-09-14); 'error' 11.1s -> 0.37s.
             SELECT id, ts FROM msg
             WHERE content_tsv @@ plainto_tsquery('simple', $1)
               AND role IN ('user', 'assistant')
               AND ($2::text IS NULL OR project LIKE $2)
               AND ($4::timestamptz IS NULL OR ts + interval '0' >= $4) AND ($5::timestamptz IS NULL OR ts + interval '0' <= $5)
             UNION
             -- Split from the tsv leg so each side hits its own GIN index
             -- (msg_tsv_idx / msg_jieba_cj_idx); an OR here falls back to a Seq Scan.
             SELECT id, ts FROM msg
             WHERE id IN (SELECT id FROM msg_jieba WHERE cj @@ plainto_tsquery('jiebacfg', $1))
               AND role IN ('user', 'assistant')
               AND ($2::text IS NULL OR project LIKE $2)
               AND ($4::timestamptz IS NULL OR ts + interval '0' >= $4) AND ($5::timestamptz IS NULL OR ts + interval '0' <= $5)
         ),
         hits AS (
             SELECT m.id, m.ts, m.project, m.session_id, m.role, m.tool_name, m.content
             FROM (SELECT id FROM cand ORDER BY ts DESC LIMIT $6) r JOIN msg m USING (id)
         ),
         deduped AS (
             SELECT DISTINCT ON (md5(content))
                    id, ts, project, session_id, role, tool_name, content
             FROM hits ORDER BY md5(content), ts DESC
         )
         SELECT id, ts, project, session_id, role, tool_name, content
         FROM deduped ORDER BY ts DESC LIMIT $3"
    };
    // Starting a parallel worker costs ~1.2s on this database (each one loads the jieba
    // dictionary) while the index lookup itself takes milliseconds: EXPLAIN ANALYZE,
    // 2026-12-31, 3 Chinese words = 3.7s of worker start-up. Plain SET like pg_vec's.
    client.execute("SET max_parallel_workers_per_gather = 0", &[]).ok();
    let rows = match parse_fts_bool(query) {
        None => client.query(sql, &[&query, &proj_like, &(limit as i64), &since, &until, &cap])?,
        Some(b) => {
            let expr = |cfg: &str| format!("({})", b.template.replace("@CFG@", cfg));
            // The simple index cannot see a Chinese word inside a sentence, so it would
            // let through rows that `NOT 中文` must exclude: leave those to jieba.
            let simple = if b.has_not && b.leaves.iter().any(|l| has_cjk(l)) {
                format!("({} && NULL::tsquery)", expr("simple"))
            } else { expr("simple") };
            let sql = sql.replace("plainto_tsquery('simple', $1)", &simple)
                         .replace("plainto_tsquery('jiebacfg', $1)", &expr("jiebacfg"));
            client.query(&sql, &[&b.leaves, &proj_like, &(limit as i64), &since, &until, &cap])?
        }
    };
    Ok(rows.iter().map(|r| PgRow {
        id: r.get(0),
        ts: r.get(1),
        project: r.get(2),
        session_id: r.get(3),
        role: r.get(4),
        tool_name: r.get(5),
        content: r.get(6),
        score: None,
    }).collect())
}

/// pgvector rejects `hnsw.ef_search` above 1000. The SET's error was ignored, so asking
/// for 1800 (every automatic lookup did) silently left whatever value was there before.
#[cfg(feature = "pg-backend")]
const HNSW_EF_MAX: i64 = 1000;

/// How many nearest rows a search looks at. Undated: 100. On the 37 labelled questions 40,
/// 100 and 600 all found the answer 31 times, MRR 0.635 / 0.635 / 0.608, and every extra
/// row is a random disk read (median search 8.9s at 600 to 1000, 2026-12-31). Dated: more,
/// because rows outside the range are dropped afterwards.
/// `CRS_HNSW_CANDIDATES` overrides both, for measuring.
#[cfg(feature = "pg-backend")]
fn hnsw_candidates(dated: bool) -> i64 {
    std::env::var("CRS_HNSW_CANDIDATES").ok().and_then(|v| v.parse::<i64>().ok())
        .unwrap_or(if dated { 400 } else { 100 }).clamp(40, HNSW_EF_MAX)
}

/// SQL for "distance from `column` to the query". Uses the 16-bit (`halfvec`) index when
/// this database has it: a third of the size, so it stays in memory. The expression must
/// match the index definition exactly, and an instance without the index must keep the
/// `vector` form or it would scan the whole table. Checked once per process: restart
/// `pgsearchd` after creating or dropping one.
#[cfg(feature = "pg-backend")]
fn nearest(client: &mut postgres::Client, index: &'static str, column: &str, lit: &str) -> (String, &'static str) {
    static KNOWN: std::sync::Mutex<Vec<(&'static str, bool)>> = std::sync::Mutex::new(Vec::new());
    let known = KNOWN.lock().ok().and_then(|k| k.iter().find(|(n, _)| *n == index).map(|(_, v)| *v));
    let half = known.unwrap_or_else(|| {
        match client.query_one(
            "SELECT EXISTS (SELECT 1 FROM pg_index WHERE indexrelid = to_regclass($1::text) AND indisvalid)", &[&index]) {
            Ok(r) => { let v: bool = r.get(0); if let Ok(mut k) = KNOWN.lock() { k.push((index, v)); } v }
            Err(_) => false,
        }
    });
    // Control arm for measuring the 16-bit index against the full one.
    let half = half && std::env::var("CRS_FULL_INDEX").is_err();
    (nearest_sql(half, column, lit), if half { copies_clause(index) } else { "" })
}

/// The de-duplicated indexes leave out copies of a text beyond the 10th (identical vectors
/// cut parts of an HNSW graph off). Without the same condition in the query the planner
/// cannot use them.
#[cfg(feature = "pg-backend")]
fn copies_clause(index: &str) -> &'static str {
    match index {
        "msg_emb_dedup_idx" => " AND emb_dup IS NOT TRUE",
        "msg_distilled_dedup_idx" => " AND d.emb_dup IS NOT TRUE",
        _ => "",
    }
}

/// Rows already marked as an extra copy need no summary of their own. Empty on a database
/// that has no `emb_dup` column.
#[cfg(feature = "pg-backend")]
fn skip_extra_copies(client: &mut postgres::Client) -> &'static str {
    let has = client.query_one(
        "SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('msg') AND attname = 'emb_dup' AND NOT attisdropped)", &[])
        .map(|r| r.get::<_, bool>(0)).unwrap_or(false);
    if has { " AND msg.emb_dup IS NOT TRUE" } else { "" }
}

#[cfg(feature = "pg-backend")]
fn nearest_sql(half: bool, column: &str, lit: &str) -> String {
    if half { format!("({column}::halfvec(1024)) <=> '{lit}'::halfvec(1024)") }
    else { format!("{column} <=> '{lit}'::vector") }
}

#[cfg(feature = "pg-backend")]
fn pg_vec(client: &mut postgres::Client, emb: &[f32], project: Option<&str>, limit: usize, include_img: bool,
          since: Option<chrono::DateTime<Utc>>, until: Option<chrono::DateTime<Utc>>) -> Result<Vec<PgRow>> {
    // HNSW-first plan (MATERIALIZED) — without this, the planner picks Seq Scan
    // when filters are added alongside ORDER BY embedding <=> v, blowing
    // execution from ~20ms (HNSW) to ~6s (seq scan + sort over 100k+ rows).
    //
    // Pipeline:
    //   knn      — HNSW top-N over msg (over_fetch * limit), index hit only
    //   filt     — drop meta-role events (queue-operation, last-prompt, etc.)
    //              that have no real content and dilute the top-K
    //   dedup    — DISTINCT ON (content) keeping the closest occurrence (same
    //              prompt is often stored multiple times: user row + queue-op
    //              row + ai-title row, all bge-m3 embedded identically)
    //
    // Over-fetch needs to be big enough that after role+content filtering we
    // still have `limit` rows. With ~71% user/assistant fraction in the
    // archive (38122 user + 60123 assistant / 138814 with embedding), 100
    // over-fetch typically yields >50 usable rows. ef_search defaults to 40
    // on pgvector HNSW; we bump it inside the session to actually return up
    // to over_fetch candidates.
    let lit = vec_literal(emb);
    let proj_like: Option<String> = project.map(|p| format!("%{}%", p));
    let dated = since.is_some() || until.is_some();
    let over_fetch = hnsw_candidates(dated);
    let (near, only) = nearest(client, "msg_emb_dedup_idx", "embedding", &lit);
    // ef_search: pgvector HNSW. Raise so HNSW returns up to over_fetch rows
    // (default 40 caps how many candidates the index walk surfaces). Plain
    // SET (not SET LOCAL) — we are not in a txn; SET persists on this pooled
    // connection but every vsearch resets to the same value, so no leak.
    let ef = over_fetch.clamp(100, HNSW_EF_MAX);
    client.execute(&format!("SET hnsw.ef_search = {ef}"), &[]).ok();
    // Dates: take the nearest `over_fetch` rows, then keep the ones in range. The former
    // iterative scan (up to 20,000 rows, each a random read) ran past the 12s hook limit
    // on a busy host as soon as dates really reached this query (2026-12-31). A narrow
    // range can return fewer rows here; the pin leg applies the date inside its index
    // search and fills in.
    // v1.15+: image_ocr UNION'd in with dist × 1.10 (~score × 0.91 de-emphasis)
    // so UI-screenshot noise doesn't crowd out real conversation rows while
    // still letting data-heavy screenshots (logs, tables) appear in top-N
    // when their raw distance is competitive. Tuned down from 1.25 after
    // observing DNS-log screenshot rank #344 with 1.25 — too aggressive.
    let sql = if include_img {
        format!(
            "WITH msg_knn AS MATERIALIZED (
                 SELECT id, ts, project, session_id, role, tool_name, content,
                        {near} AS dist
                 FROM msg
                 WHERE embedding IS NOT NULL{only}
                   AND ($1::text IS NULL OR project LIKE $1)
                 ORDER BY {near}
                 LIMIT $2
             ),
             img_knn AS MATERIALIZED (
                 SELECT id, ts, project, session_id,
                        'image_ocr'::text AS role, NULL::text AS tool_name, content,
                        (embedding <=> '{lit}'::vector) * 1.10 AS dist
                 FROM image_ocr
                 WHERE embedding IS NOT NULL
                   AND ($1::text IS NULL OR project LIKE $1)
                 ORDER BY embedding <=> '{lit}'::vector
                 LIMIT $2
             ),
             knn AS (
                 SELECT * FROM msg_knn UNION ALL SELECT * FROM img_knn
             ),
             filt AS (SELECT * FROM knn WHERE role IN ('user', 'assistant', 'image_ocr')
                        AND ($4::timestamptz IS NULL OR ts >= $4) AND ($5::timestamptz IS NULL OR ts <= $5)),
             dedup AS (
                 SELECT DISTINCT ON (content) id, ts, project, session_id, role, tool_name, content, dist
                 FROM filt
                 ORDER BY content, dist
             )
             SELECT id, ts, project, session_id, role, tool_name, content, dist
             FROM dedup
             ORDER BY dist
             LIMIT $3"
        )
    } else {
        format!(
            "WITH knn AS MATERIALIZED (
                 SELECT id, ts, project, session_id, role, tool_name, content,
                        {near} AS dist
                 FROM msg
                 WHERE embedding IS NOT NULL{only}
                   AND ($1::text IS NULL OR project LIKE $1)
                 ORDER BY {near}
                 LIMIT $2
             ),
             filt AS (SELECT * FROM knn WHERE role IN ('user', 'assistant')
                        AND ($4::timestamptz IS NULL OR ts >= $4) AND ($5::timestamptz IS NULL OR ts <= $5)),
             dedup AS (
                 SELECT DISTINCT ON (content) id, ts, project, session_id, role, tool_name, content, dist
                 FROM filt
                 ORDER BY content, dist
             )
             SELECT id, ts, project, session_id, role, tool_name, content, dist
             FROM dedup
             ORDER BY dist
             LIMIT $3"
        )
    };
    let rows = client.query(&sql, &[&proj_like, &over_fetch, &(limit as i64), &since, &until])?;
    Ok(rows.iter().map(|r| PgRow {
        id: r.get(0),
        ts: r.get(1),
        project: r.get(2),
        session_id: r.get(3),
        role: r.get(4),
        tool_name: r.get(5),
        content: r.get(6),
        score: Some(r.get::<_, f64>(7)),
    }).collect())
}

#[cfg(feature = "pg-backend")]
fn pg_hybrid(client: &mut postgres::Client, http: &reqwest::blocking::Client, query: &str, project: Option<&str>, limit: usize, include_img: bool) -> Result<Vec<PgRow>> {
    // RRF (Reciprocal Rank Fusion) k=60, weight vec=0.7, fts=0.3
    // image_ocr rows already de-emphasized inside pg_vec (dist × 1.10); FTS path
    // relies on ts-DESC + DISTINCT ON dedup for natural de-emphasis.
    let fts = pg_fts(client, query, project, limit * 3, include_img, None, None)?;
    let vec = pg_vec(client, &embed_pg_query(http, query)?, project, limit * 3, include_img, None, None)?;
    use std::collections::HashMap;
    type Key = (Option<chrono::DateTime<Utc>>, String, String);
    let key = |r: &PgRow| -> Key { (r.ts, r.role.clone(), r.content.clone()) };
    let mut scores: HashMap<Key, f64> = HashMap::new();
    let mut keep: HashMap<Key, PgRow> = HashMap::new();
    let k = 60.0_f64;
    for (rank, r) in fts.into_iter().enumerate() {
        let kk = key(&r);
        *scores.entry(kk.clone()).or_insert(0.0) += 0.3 / (k + rank as f64 + 1.0);
        keep.insert(kk, r);
    }
    for (rank, r) in vec.into_iter().enumerate() {
        let kk = key(&r);
        *scores.entry(kk.clone()).or_insert(0.0) += 0.7 / (k + rank as f64 + 1.0);
        keep.insert(kk, r);
    }
    let mut merged: Vec<PgRow> = keep.into_values().collect();
    merged.sort_by(|a, b| {
        let sa = scores.get(&key(a)).copied().unwrap_or(0.0);
        let sb = scores.get(&key(b)).copied().unwrap_or(0.0);
        sb.partial_cmp(&sa).unwrap_or(std::cmp::Ordering::Equal)
    });
    merged.truncate(limit);
    Ok(merged)
}

/// What a question is made of, for finding it again inside a long message: words and
/// numbers as they are, Chinese as pairs of characters. A word counts for more than a pair.
#[cfg(feature = "pg-backend")]
fn question_terms(query: &str) -> Vec<(String, f64)> {
    const FILLER: &str = "的了是嗎呢吧啊哪什麼怎多少幾誰為有在和跟與請";
    let low = query.to_lowercase();
    let re = regex::Regex::new(r"[a-z0-9][a-z0-9._:/-]*[a-z0-9]|[\u{3400}-\u{9FFF}]+").expect("static regex");
    let mut out: Vec<(String, f64)> = Vec::new();
    let mut add = |t: String, w: f64| if !out.iter().any(|(x, _)| *x == t) { out.push((t, w)); };
    for m in re.find_iter(&low) {
        let t = m.as_str();
        if t.is_ascii() { add(t.to_string(), 2.5); continue; }
        let cs: Vec<char> = t.chars().collect();
        for p in cs.windows(2).filter(|p| !p.iter().any(|c| FILLER.contains(*c))) { add(p.iter().collect(), 1.0); }
    }
    out
}

/// The parts of `content` that share most with the question, after a few words of its
/// opening. Rows used to be cut at 200 characters from the start: on 2026-12-31 osearch
/// ranked the right message in the top two for four questions out of four and showed the
/// answer for one, because it stood further down.
/// Returns the text and whether anything was left out.
#[cfg(feature = "pg-backend")]
fn best_excerpt(content: &str, query: &str, width: usize) -> (String, bool) {
    const HEAD: usize = 40;
    let flat: Vec<char> = content.split_whitespace().collect::<Vec<_>>().join(" ").chars().collect();
    if flat.len() <= width + HEAD { return (flat.into_iter().collect(), false); }
    // One char in, one char out, so positions in `low` are positions in `flat`.
    let low: Vec<char> = flat.iter().map(|c| c.to_ascii_lowercase()).collect();
    // Where each term stands. A term all over this message says little about which part.
    let found: Vec<(Vec<usize>, usize, f64)> = question_terms(query).into_iter().filter_map(|(t, w)| {
        let t: Vec<char> = t.chars().collect();
        let at: Vec<usize> = low.windows(t.len()).enumerate().filter(|(_, x)| *x == t.as_slice()).map(|(i, _)| i).collect();
        (!at.is_empty()).then(|| { let w = w / (1.0 + (at.len() as f64).ln()); (at, t.len(), w) })
    }).collect();
    // Two shorter parts rather than one: a message often names the thing in one place and
    // gives its value in another. The second part is chosen for what the first lacks.
    let part = width / 2;
    let holds = |from: usize, (at, len, _): &(Vec<usize>, usize, f64)| {
        at.get(at.partition_point(|x| *x < from)).is_some_and(|x| x + len <= from + part)
    };
    let pick = |seen: Option<usize>| -> (usize, f64) {
        let score = |from: usize| -> f64 {
            found.iter().filter(|f| holds(from, f) && !seen.is_some_and(|s| holds(s, f))).map(|f| f.2).sum()
        };
        let mut best = (0usize, score(0));
        // Start a little before a term: what it is about usually comes first, its value after.
        for x in found.iter().flat_map(|(at, _, _)| at) {
            let from = x.saturating_sub(part / 5).min(flat.len() - part);
            let sc = score(from);
            if sc > best.1 + 1e-9 || (sc > best.1 - 1e-9 && from < best.0) { best = (from, sc); }
        }
        best
    };
    let first = pick(None).0;
    let (second, gain) = pick(Some(first));
    // Nothing left to add: let the first part run on instead.
    let mut parts = if gain > 0.0 { vec![(first, first + part), (second, second + part)] } else { vec![(first, first + width)] };
    parts.push((0, HEAD));
    parts.sort_unstable();
    let mut text = String::new();
    let mut at = 0;
    for (from, to) in parts {
        let (from, to) = (from.max(at), to.min(flat.len()));
        if from >= to { continue; }
        if from > at { text.push_str(" … "); }
        text.extend(&flat[from..to]);
        at = to;
    }
    if at < flat.len() { text.push('…'); }
    (text, true)
}

/// A search result row: the part that answers the question, and how to read the rest.
#[cfg(feature = "pg-backend")]
fn fmt_hit(r: &PgRow, query: &str, width: usize) -> String {
    let (text, cut) = best_excerpt(&r.content, query, width);
    let mut shown = r.clone();
    shown.content = match r.id { Some(id) if cut && id > 0 => format!("{text} 〔全文 crs at {id}〕"), _ => text };
    fmt_pg_row(&shown, usize::MAX)
}

#[cfg(feature = "pg-backend")]
fn fmt_pg_row(r: &PgRow, snippet: usize) -> String {
    let body: String = r.content.chars().take(snippet).collect::<String>().replace('\n', " ").replace('\t', " ");
    let ts_str = match r.ts {
        Some(t) => t.format("%Y-%m-%dT%H:%M").to_string(),
        None    => "----------------".to_string(),
    };
    let proj_short: String = r.project.trim_start_matches('-').chars().take(40).collect();
    let tag = match r.tool_name.as_deref() {
        Some(t) if !t.is_empty() && t != "-" => format!("{}/{}", r.role, t),
        _ => r.role.clone(),
    };
    match r.score {
        Some(s) => format!("{}  [{}]  {}  (d={:.3})  {}", ts_str, proj_short, tag, s, body),
        None    => format!("{}  [{}]  {}  {}",            ts_str, proj_short, tag, body),
    }
}

// ── pgsearchd daemon socket protocol (unix-only) ──
//
// Request (one line JSON, terminated by \n):
//   {"mode": "fts|vec|hybrid", "query": "...", "limit": 10}
// Response (one line JSON, terminated by \n):
//   {"rows": [{"ts": "...", "role": "...", "content": "...", "score": null|f}], "query_ms": N}

#[cfg(all(feature = "pg-backend", unix))]
fn pgsearchd_socket_path() -> Result<std::path::PathBuf> {
    let cache = dirs::cache_dir().ok_or_else(|| anyhow!("$HOME / cache dir unresolved"))?;
    let dir = cache.join("pgsearchd");
    std::fs::create_dir_all(&dir).ok();
    Ok(dir.join("pgsearchd.sock"))
}

#[cfg(all(feature = "pg-backend", unix))]
type PgPool = r2d2::Pool<r2d2_postgres::PostgresConnectionManager<postgres_native_tls::MakeTlsConnector>>;

#[cfg(all(feature = "pg-backend", unix))]
fn build_pool(size: u32) -> Result<PgPool> {
    let native = native_tls::TlsConnector::new()?;
    let tls = postgres_native_tls::MakeTlsConnector::new(native);
    let url = pg_config_url()?;
    let mut cfg: postgres::Config = url.parse().context("bad PG config")?;
    // Client-side TCP keepalive. Without this, a pooled connection that sits idle
    // (e.g. an embed-missing worker spends seconds in ollama between PG UPDATEs)
    // can be silently evicted by an intermediate NAT (home router / FG / ISP CGN),
    // and the *next* socket op blocks in SSLRead until the OS TCP timeout (~2h on
    // macOS) = the build hang this refactor exists to kill. keepalives_idle=30s
    // forces probes that detect/refresh the connection long before NAT eviction.
    cfg.keepalives(true);
    cfg.keepalives_idle(std::time::Duration::from_secs(30));
    let mgr = r2d2_postgres::PostgresConnectionManager::new(cfg, tls);
    Ok(r2d2::Pool::builder()
        .max_size(size)
        .min_idle(Some(size))                                              // pre-fill
        .idle_timeout(Some(std::time::Duration::from_secs(300)))           // 5min
        .max_lifetime(Some(std::time::Duration::from_secs(1800)))          // 30min recycle
        .build(mgr)?)
}

#[cfg(feature = "pg-backend")]
fn rows_to_json(rows: &[PgRow]) -> Vec<serde_json::Value> {
    rows.iter().map(|r| serde_json::json!({
        "id": r.id,
        "ts": r.ts.map(|t| t.to_rfc3339()),
        "project": r.project,
        "session_id": r.session_id,
        "role": r.role,
        "tool_name": r.tool_name,
        "content": r.content,
        "score": r.score,
    })).collect()
}

#[cfg(all(feature = "pg-backend", unix))]
fn rows_from_json(v: &serde_json::Value) -> Vec<PgRow> {
    v.as_array().map(|arr| arr.iter().filter_map(|r| {
        Some(PgRow {
            id: r.get("id").and_then(|x| x.as_i64()),
            ts: r.get("ts").and_then(|x| x.as_str()).and_then(|s| {
                chrono::DateTime::parse_from_rfc3339(s).ok().map(|t| t.with_timezone(&Utc))
            }),
            project: r.get("project").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            session_id: r.get("session_id").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            role: r.get("role").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            tool_name: r.get("tool_name").and_then(|x| x.as_str()).map(|s| s.to_string()),
            content: r.get("content").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            score: r.get("score").and_then(|x| x.as_f64()),
        })
    }).collect()).unwrap_or_default()
}

#[cfg(all(feature = "pg-backend", unix))]
fn handle_client(
    stream: std::os::unix::net::UnixStream,
    pool: PgPool,
    http: std::sync::Arc<reqwest::blocking::Client>,
) -> Result<()> {
    use std::io::{BufRead, BufReader, Write};
    let mut reader = BufReader::new(stream.try_clone()?);
    let mut writer = stream;
    // Build-path write RPCs can carry large payloads (whole-file row batches,
    // embed-update batches with 1024-dim vectors). A single read_line on a
    // small-stack thread is fine, but be explicit that we read one \n-terminated
    // JSON request regardless of size.
    let mut line = String::new();
    reader.read_line(&mut line)?;
    let req: serde_json::Value = serde_json::from_str(&line)?;
    let mode = req.get("mode").and_then(|v| v.as_str()).unwrap_or("fts");

    // ── Build-path typed write RPCs (added for the build→daemon pool refactor) ──
    // These keep ALL build PG operations on the daemon's resident, keepalive'd
    // pool instead of bare pg_connect() — the fix for the embed-missing SSLRead
    // hang. Typed (not raw SQL over socket) to avoid injection.
    match mode {
        "embed_select" => {
            let resp = rpc_embed_select(&pool, &req)?;
            writeln!(writer, "{}", resp)?;
            writer.flush()?;
            return Ok(());
        }
        "embed_update" => {
            let resp = rpc_embed_update(&pool, &req)?;
            writeln!(writer, "{}", resp)?;
            writer.flush()?;
            return Ok(());
        }
        "ingest_rows" => {
            let resp = rpc_ingest_rows(&pool, &req)?;
            writeln!(writer, "{}", resp)?;
            writer.flush()?;
            return Ok(());
        }
        "ingest_state_select" => {
            let resp = rpc_ingest_state_select(&pool, &req)?;
            writeln!(writer, "{}", resp)?;
            writer.flush()?;
            return Ok(());
        }
        "build_stats" => {
            let resp = rpc_build_stats(&pool, &req)?;
            writeln!(writer, "{}", resp)?;
            writer.flush()?;
            return Ok(());
        }
        _ => {}
    }

    // ── Search RPCs (original behavior) ──
    let query = req.get("query").and_then(|v| v.as_str()).unwrap_or("");
    let project = req.get("project").and_then(|v| v.as_str());
    let limit = req.get("limit").and_then(|v| v.as_u64()).unwrap_or(10) as usize;
    // include_img defaults to TRUE (v1.15+) when absent — older clients keep working.
    let include_img = req.get("include_img").and_then(|v| v.as_bool()).unwrap_or(true);

    let day = |k: &str| req.get(k).and_then(|v| v.as_str())
        .and_then(|v| chrono::DateTime::parse_from_rfc3339(v).ok()).map(|d| d.with_timezone(&Utc));
    let (since, until) = (day("since"), day("until"));

    // The asker may already have the query's vector; anything unusable is ignored.
    let emb = || match vec_from_json(req.get("emb")) {
        Some(v) => Ok(v),
        None => embed_pg_query(&http, query),
    };

    let t0 = std::time::Instant::now();
    let mut conn = pool.get()?;
    let rows = match mode {
        "vec" => pg_vec(&mut *conn, &emb()?, project, limit, include_img, since, until)?,
        "pin" => pg_pin(&mut *conn, query, project, limit, include_img, since, until)?,
        "hybrid" => pg_hybrid(&mut *conn, &http, query, project, limit, include_img)?,
        // osearch's orient leg. Added 2026-07-30 so all three legs share the pool:
        // without it the orient leg had no daemon path and opened a direct TLS
        // connection every time (connect 613ms direct against 2ms via the socket).
        "orient" => pg_distill_orient(&mut *conn, &emb()?, project, limit, since.is_some() || until.is_some())?,
        // `crs card-near`: episode cards by meaning only (an empty query silences the word half).
        "cards" => pg_episode_leg(&mut *conn, &emb()?, "", project, limit)?,
        _ => pg_fts(&mut *conn, query, project, limit, include_img, since, until)?,
    };
    let query_ms = t0.elapsed().as_millis();

    let resp = serde_json::json!({"rows": rows_to_json(&rows), "query_ms": query_ms});
    writeln!(writer, "{}", resp)?;
    writer.flush()?;
    Ok(())
}

// ── Daemon-side build-path RPC handlers ──────────────────────────────────────
//
// All run on the resident r2d2 pool (keepalive'd, TLS pre-warmed). They never
// open a bare connection. Each takes the parsed request Value and returns the
// JSON response Value.

/// embed_select — return up to `limit` unembedded msg rows (newest-first),
/// honoring the same prefix/length filter cmd_embed_missing used to apply
/// client-side. Typed: prefix arrives as an array of bare project prefixes
/// (no SQL), turned into parameterized `project LIKE $n` clauses server-side.
#[cfg(all(feature = "pg-backend", unix))]
fn rpc_embed_select(pool: &PgPool, req: &serde_json::Value) -> Result<serde_json::Value> {
    let limit = req.get("limit").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
    let prefixes: Vec<String> = req.get("prefixes")
        .and_then(|v| v.as_array())
        .map(|a| a.iter().filter_map(|x| x.as_str().map(|s| format!("{}%", s))).collect())
        .unwrap_or_default();

    let prefix_clause = if prefixes.is_empty() {
        String::new()
    } else {
        let ors: Vec<String> = (0..prefixes.len()).map(|i| format!("project LIKE ${}", i + 1)).collect();
        format!(" AND ({})", ors.join(" OR "))
    };
    let binds: Vec<&(dyn postgres::types::ToSql + Sync)> =
        prefixes.iter().map(|s| s as &(dyn postgres::types::ToSql + Sync)).collect();

    let mut conn = pool.get()?;
    let limit_clause = if limit > 0 { format!("LIMIT {}", limit) } else { String::new() };
    let sql = format!(
        concat!("SELECT id, content FROM msg
         WHERE embedding IS NULL AND length(content) >= 5 AND ", searchable_roles_sql!(), "{}
         ORDER BY id DESC {}"),
        prefix_clause, limit_clause
    );
    let rows = conn.query(&sql, &binds[..])?;
    let out: Vec<serde_json::Value> = rows.iter().map(|r| {
        let id: i64 = r.get(0);
        let content: String = r.get(1);
        serde_json::json!({"id": id, "content": content})
    }).collect();
    Ok(serde_json::json!({"rows": out}))
}

/// embed_update — batch UPDATE msg.embedding for (id, vec) pairs. Each vec is a
/// JSON array of f32; serialized to a pgvector literal server-side. One pooled
/// connection, one transaction for the whole batch.
#[cfg(all(feature = "pg-backend", unix))]
fn rpc_embed_update(pool: &PgPool, req: &serde_json::Value) -> Result<serde_json::Value> {
    let updates = req.get("updates").and_then(|v| v.as_array())
        .ok_or_else(|| anyhow!("embed_update: missing 'updates' array"))?;
    let mut conn = pool.get()?;
    let mut tx = conn.transaction()?;
    let mut updated = 0i64;
    for u in updates {
        let id = match u.get("id").and_then(|v| v.as_i64()) { Some(i) => i, None => continue };
        let vec: Vec<f32> = match u.get("vec").and_then(|v| v.as_array()) {
            Some(a) => a.iter().filter_map(|x| x.as_f64().map(|f| f as f32)).collect(),
            None => continue,
        };
        if vec.len() != PG_VEC_DIM { eprintln!("embed_update skip id={} bad dim={}", id, vec.len()); continue; }
        let lit = vec_literal(&vec);
        let sql = format!("UPDATE msg SET embedding = '{lit}'::vector WHERE id = $1");
        match tx.execute(&sql, &[&id]) {
            Ok(n) => updated += n as i64,
            Err(e) => eprintln!("embed_update id={} err={}", id, e),
        }
    }
    tx.commit()?;
    Ok(serde_json::json!({"updated": updated}))
}

/// ingest_state_select — return all (file_path, mtime) pairs so the build can do
/// its mtime gate client-side without a per-file PG round trip.
#[cfg(all(feature = "pg-backend", unix))]
fn rpc_ingest_state_select(pool: &PgPool, _req: &serde_json::Value) -> Result<serde_json::Value> {
    let mut conn = pool.get()?;
    // Ensure ingest_state exists (moved here from the old client-side cmd_build).
    conn.batch_execute(
        "CREATE TABLE IF NOT EXISTS ingest_state (
            file_path TEXT PRIMARY KEY,
            mtime DOUBLE PRECISION NOT NULL,
            lines BIGINT NOT NULL
        );",
    )?;
    let rows = conn.query("SELECT file_path, mtime FROM ingest_state", &[])?;
    let out: Vec<serde_json::Value> = rows.iter().map(|r| {
        let fp: String = r.get(0);
        let mtime: f64 = r.get(1);
        serde_json::json!({"file_path": fp, "mtime": mtime})
    }).collect();
    Ok(serde_json::json!({"rows": out}))
}

/// ingest_rows — insert a whole file's parsed rows + upsert its ingest_state in
/// one transaction. Typed: rows arrive as structured fields, never raw SQL.
#[cfg(all(feature = "pg-backend", unix))]
fn rpc_ingest_rows(pool: &PgPool, req: &serde_json::Value) -> Result<serde_json::Value> {
    let file_path = req.get("file_path").and_then(|v| v.as_str())
        .ok_or_else(|| anyhow!("ingest_rows: missing 'file_path'"))?;
    let file_mtime = req.get("mtime").and_then(|v| v.as_f64())
        .ok_or_else(|| anyhow!("ingest_rows: missing 'mtime'"))?;
    let rows = req.get("rows").and_then(|v| v.as_array())
        .ok_or_else(|| anyhow!("ingest_rows: missing 'rows' array"))?;
    // Chunked ingest: build sends a file's rows across multiple ingest_rows RPCs
    // (each bounded ~128KB) to avoid a single multi-MB JSON line over the socket
    // and a single huge cross-WAN transaction (the v1.20 SSLRead/idle-in-txn
    // deadlock). `final` (default true for backward compat) marks the last chunk,
    // which also upserts ingest_state so the mtime gate fires next cycle.
    let is_final = req.get("final").and_then(|v| v.as_bool()).unwrap_or(true);

    let mut conn = pool.get()?;
    let mut tx = conn.transaction()?;
    let mut inserted = 0usize;
    {
        let stmt = tx.prepare(
            "INSERT INTO msg (session_id, project, seq, ts, role, tool_name, content)
             VALUES ($1, $2, $3, $4, $5, $6, $7)
             ON CONFLICT (session_id, seq) DO NOTHING",
        )?;
        for r in rows {
            let session_id = r.get("session_id").and_then(|v| v.as_str()).unwrap_or("");
            let project    = r.get("project").and_then(|v| v.as_str()).unwrap_or("");
            let seq        = r.get("seq").and_then(|v| v.as_i64()).unwrap_or(0) as i32;
            let role       = r.get("role").and_then(|v| v.as_str()).unwrap_or("");
            let tool_name  = r.get("tool_name").and_then(|v| v.as_str());
            let content    = r.get("content").and_then(|v| v.as_str()).unwrap_or("");
            let ts_opt: Option<chrono::DateTime<Utc>> = r.get("ts").and_then(|v| v.as_str())
                .and_then(|s| chrono::DateTime::parse_from_rfc3339(s).ok().map(|t| t.with_timezone(&Utc)));
            tx.execute(&stmt, &[
                &session_id, &project, &seq, &ts_opt, &role, &tool_name, &content,
            ])?;
            inserted += 1;
        }
    }
    // Only the final chunk records ingest_state (mtime gate). `lines` is this
    // chunk's count — informational only; the gate keys on mtime, not lines.
    if is_final {
        tx.execute(
            "INSERT INTO ingest_state (file_path, mtime, lines) VALUES ($1, $2, $3)
             ON CONFLICT (file_path) DO UPDATE SET mtime = EXCLUDED.mtime, lines = EXCLUDED.lines",
            &[&file_path, &file_mtime, &(inserted as i64)],
        )?;
    }
    tx.commit()?;
    Ok(serde_json::json!({"inserted": inserted}))
}

/// build_stats — the summary counts cmd_build prints after ingest.
#[cfg(all(feature = "pg-backend", unix))]
fn rpc_build_stats(pool: &PgPool, _req: &serde_json::Value) -> Result<serde_json::Value> {
    let mut conn = pool.get()?;
    let total: i64 = conn.query_one("SELECT COUNT(*) FROM msg", &[])?.get(0);
    let sess:  i64 = conn.query_one("SELECT COUNT(DISTINCT session_id) FROM msg", &[])?.get(0);
    let proj:  i64 = conn.query_one("SELECT COUNT(DISTINCT project) FROM msg", &[])?.get(0);
    let emb_done: i64 = conn.query_one("SELECT COUNT(*) FROM msg WHERE embedding IS NOT NULL", &[])?.get(0);
    let db_size: String = conn.query_one("SELECT pg_size_pretty(pg_database_size(current_database()))", &[])?.get(0);
    Ok(serde_json::json!({
        "total": total, "sessions": sess, "projects": proj,
        "embedded": emb_done, "db_size": db_size,
    }))
}

#[cfg(all(feature = "pg-backend", unix))]
fn cmd_pgsearchd(pool_size: u32) -> Result<()> {
    let sock = pgsearchd_socket_path()?;
    let _ = std::fs::remove_file(&sock);
    let listener = std::os::unix::net::UnixListener::bind(&sock)?;
    // chmod 600 — user-only access
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(&sock, std::fs::Permissions::from_mode(0o600))?;
    eprintln!("pgsearchd: listening on {}", sock.display());

    let pool = build_pool(pool_size)?;
    let http = std::sync::Arc::new(http_client()?);

    // Pre-warm pool (force TLS handshakes now, not on first query)
    let warm_t0 = std::time::Instant::now();
    let mut handles = vec![];
    for _ in 0..pool_size {
        let pool = pool.clone();
        handles.push(std::thread::spawn(move || pool.get().map(|c| drop(c))));
    }
    for h in handles { let _ = h.join(); }
    eprintln!("pgsearchd: pool warmed ({} conns) in {}ms", pool_size, warm_t0.elapsed().as_millis());

    for stream in listener.incoming() {
        let stream = stream.context("accept")?;
        let pool = pool.clone();
        let http = http.clone();
        std::thread::spawn(move || {
            if let Err(e) = handle_client(stream, pool, http) {
                eprintln!("pgsearchd: client error: {}", e);
            }
        });
    }
    Ok(())
}

/// (since, until), both optional. Until 2026-12-31 the daemon request had no such field,
/// so "昨天 …" was parsed, announced, and then searched over all time.
#[cfg(feature = "pg-backend")]
type DateRange = (Option<chrono::DateTime<Utc>>, Option<chrono::DateTime<Utc>>);

#[cfg(all(feature = "pg-backend", unix))]
fn try_daemon(mode: &str, query: &str, emb: Option<&[f32]>, project: Option<&str>, limit: usize, include_img: bool, range: DateRange) -> Option<(Vec<PgRow>, u128)> {
    use std::io::{BufRead, BufReader, Write};
    let sock_path = pgsearchd_socket_path().ok()?;
    if !sock_path.exists() { return None; }
    let stream = std::os::unix::net::UnixStream::connect(&sock_path).ok()?;
    stream.set_read_timeout(Some(std::time::Duration::from_secs(60))).ok();
    let mut reader = BufReader::new(stream.try_clone().ok()?);
    let mut writer = stream;
    let req = serde_json::json!({
        "mode": mode, "query": query, "project": project, "limit": limit,
        "include_img": include_img, "emb": emb,
        "since": range.0.map(|d| d.to_rfc3339()), "until": range.1.map(|d| d.to_rfc3339()),
    });
    writeln!(writer, "{}", req).ok()?;
    writer.flush().ok()?;
    let mut line = String::new();
    reader.read_line(&mut line).ok()?;
    let resp: serde_json::Value = serde_json::from_str(&line).ok()?;
    let rows = rows_from_json(resp.get("rows")?);
    let query_ms = resp.get("query_ms").and_then(|v| v.as_u64())? as u128;
    Some((rows, query_ms))
}

#[cfg(all(feature = "pg-backend", not(unix)))]
fn try_daemon(_mode: &str, _query: &str, _emb: Option<&[f32]>, _project: Option<&str>, _limit: usize, _include_img: bool, _range: DateRange) -> Option<(Vec<PgRow>, u128)> {
    None  // pgsearchd is unix-only; non-unix always falls through to direct connect
}

/// Build-path daemon RPC client: send one typed JSON request, return the parsed
/// JSON response. Unlike try_daemon (search, soft-fails to Option), this is the
/// only path for build writes — daemon unreachable ⇒ Err (NO fallback to bare
/// pg_connect, by design: a build that can't reach the pool should stop, not
/// silently open a keepalive-less connection that re-introduces the hang).
///
/// read_timeout is generous because embed_update batches and large ingest_rows
/// payloads can take longer server-side than a small search query.
#[cfg(all(feature = "pg-backend", unix))]
fn daemon_rpc(req: &serde_json::Value) -> Result<serde_json::Value> {
    use std::io::{BufRead, BufReader, Write};
    let sock_path = pgsearchd_socket_path()?;
    if !sock_path.exists() {
        bail!("pgsearchd socket not found at {} — daemon not running (build requires it; no direct-connect fallback)", sock_path.display());
    }
    let stream = std::os::unix::net::UnixStream::connect(&sock_path)
        .with_context(|| format!("connecting to pgsearchd socket {}", sock_path.display()))?;
    stream.set_read_timeout(Some(std::time::Duration::from_secs(300))).ok();
    let mut reader = BufReader::new(stream.try_clone()?);
    let mut writer = stream;
    writeln!(writer, "{}", req)?;
    writer.flush()?;
    let mut line = String::new();
    let n = reader.read_line(&mut line)?;
    if n == 0 {
        bail!("pgsearchd closed connection without a response (mode={:?})", req.get("mode"));
    }
    let resp: serde_json::Value = serde_json::from_str(&line)
        .with_context(|| "parsing pgsearchd response")?;
    Ok(resp)
}

#[cfg(all(feature = "pg-backend", not(unix)))]
fn daemon_rpc(_req: &serde_json::Value) -> Result<serde_json::Value> {
    bail!("daemon RPC requires unix socket (pgsearchd is unix-only)")
}

/// Shared search dispatcher used by pgsearch / csearch / vsearch.
/// Tries daemon first, falls back to direct PG connection.
#[cfg(feature = "pg-backend")]
fn pg_search_dispatch(mode: &str, query: &str, project: Option<&str>, limit: usize, no_daemon: bool, include_img: bool)
    -> Result<(Vec<PgRow>, u128, u128, &'static str)>
{
    let total_t0 = std::time::Instant::now();
    if !no_daemon {
        if let Some((rows, q)) = try_daemon(mode, query, None, project, limit, include_img, (None, None)) {
            let total = total_t0.elapsed().as_millis();
            return Ok((rows, total.saturating_sub(q), q, "daemon"));
        }
    }
    let t0 = std::time::Instant::now();
    let mut pg = pg_connect()?;
    let connect_ms = t0.elapsed().as_millis();
    let http = http_client()?;
    let t1 = std::time::Instant::now();
    let rows = match mode {
        "vec" => pg_vec(&mut pg, &embed_pg_query(&http, query)?, project, limit, include_img, None, None)?,
        "hybrid" => pg_hybrid(&mut pg, &http, query, project, limit, include_img)?,
        _ => pg_fts(&mut pg, query, project, limit, include_img, None, None)?,
    };
    let query_ms = t1.elapsed().as_millis();
    Ok((rows, connect_ms, query_ms, "direct"))
}

#[cfg(feature = "pg-backend")]
fn cmd_pgsearch(query: &str, mode_fts: bool, mode_vec: bool, mode_hybrid: bool, limit: usize, as_json: bool, no_daemon: bool, no_img: bool) -> Result<()> {
    let mode = if mode_vec { "vec" } else if mode_hybrid { "hybrid" } else { let _ = mode_fts; "fts" };
    let (rows, connect_ms, query_ms, source) = pg_search_dispatch(mode, query, None, limit, no_daemon, !no_img)?;

    if as_json {
        println!("{}", serde_json::to_string_pretty(&serde_json::json!({
            "mode": mode,
            "source": source,
            "count": rows.len(),
            "connect_ms": connect_ms,
            "query_ms": query_ms,
            "results": rows_to_json(&rows),
        }))?);
    } else {
        for r in &rows {
            println!("{}", fmt_pg_row(r, 180));
        }
        eprintln!("\n# {}: {} rows  source={}  connect={}ms  query={}ms",
            mode, rows.len(), source, connect_ms, query_ms);
    }
    Ok(())
}

// ─────────────────── distill / osearch (pg-backend) ───────────────────

#[cfg(feature = "pg-backend")]
const MSG_DISTILLED_DDL: &str = "
CREATE TABLE IF NOT EXISTS msg_distilled (
  id BIGSERIAL PRIMARY KEY,
  original_id BIGINT NOT NULL REFERENCES msg(id) ON DELETE CASCADE,
  owner TEXT NOT NULL DEFAULT current_user,
  props TEXT,
  identifiers TEXT[],
  distill_text TEXT,
  summary_tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', coalesce(distill_text,''))) STORED,
  summary_embedding vector(1024),
  distill_model TEXT,
  distill_ver INT,
  ts TIMESTAMPTZ DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS msg_distilled_orig ON msg_distilled(original_id);
CREATE INDEX IF NOT EXISTS msg_distilled_tsv ON msg_distilled USING gin(summary_tsv);
CREATE INDEX IF NOT EXISTS msg_distilled_hnsw ON msg_distilled USING hnsw(summary_embedding vector_cosine_ops);
ALTER TABLE msg_distilled ENABLE ROW LEVEL SECURITY;
ALTER TABLE msg_distilled FORCE ROW LEVEL SECURITY;
";

// Idempotent: table + indexes + owner-based RLS policy. owner defaults to the
// connecting role (current_user). With a single shared archive role today the
// policy is transparent (owner = current_user always true); it is "born
// compliant" so a future per-employee role rollout (see pgvector-rbac-rls
// design) enforces hierarchy without a schema change. ⚠️ Mac + bluesea MUST
// connect as the SAME archive role, else RLS hides Mac-written rows from bluesea.
#[cfg(feature = "pg-backend")]
fn cmd_distill_init() -> Result<()> {
    let mut pg = pg_connect()?;
    // Same rule: the DDL locks msg_distilled even when nothing is missing, and it killed
    // an online index build on 2026-12-31. Any one of the indexes missing = run it all.
    let ready: bool = pg.query_one(
        "SELECT to_regclass('msg_distilled_orig') IS NOT NULL AND to_regclass('msg_distilled_tsv') IS NOT NULL
            AND (to_regclass('msg_distilled_hnsw') IS NOT NULL OR to_regclass('msg_distilled_dedup_idx') IS NOT NULL)
            AND COALESCE((SELECT relrowsecurity AND relforcerowsecurity FROM pg_class
                          WHERE oid = to_regclass('msg_distilled')), false)", &[])?.get(0);
    if !ready { pg.batch_execute(MSG_DISTILLED_DDL)?; }
    let exists: bool = pg.query_one(
        "SELECT EXISTS(SELECT 1 FROM pg_policies WHERE tablename='msg_distilled' AND policyname='rbac_hier')",
        &[])?.get(0);
    if !exists {
        pg.batch_execute(
            "CREATE POLICY rbac_hier ON msg_distilled \
             USING (pg_has_role(current_user, owner, 'USAGE')) \
             WITH CHECK (owner = current_user)")?;
    }
    // Per-row failure counter, kept across the short-lived distill processes so a
    // row that always fails is tombstoned after CRS_DISTILL_MAX_FAILS attempts.
    // Inspect: SELECT * FROM msg_distill_fail ORDER BY last_at DESC;
    pg.batch_execute(
        "CREATE TABLE IF NOT EXISTS msg_distill_fail (\
           original_id BIGINT PRIMARY KEY, \
           fails INT NOT NULL DEFAULT 0, \
           last_err TEXT, \
           tombstoned BOOLEAN NOT NULL DEFAULT false, \
           last_at TIMESTAMPTZ NOT NULL DEFAULT now())")?;
    println!("msg_distilled ready (table + indexes + RLS policy rbac_hier).");
    Ok(())
}

// Mirror of cmd_embed_missing_direct, but generative: find msg rows lacking a
// msg_distilled entry → proposition-extract (qwen) → embed distill_text → INSERT.
#[cfg(feature = "pg-backend")]
fn cmd_distill_missing(workers: usize, limit: usize, project_prefix: Option<String>) -> Result<()> {
    cmd_distill_init()?;
    use rayon::prelude::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::collections::HashSet;

    let (prefix_clause, prefix_binds) = project_prefix_filter_pg(project_prefix.as_deref(), 1);
    // Age split (v1.33.3): CRS_DISTILL_AGE=new → only rows from the last
    // CRS_DISTILL_SPLIT_DAYS days; old → only rows before that. distill-backfill.sh
    // alternates a 7B batch on new rows with a 3B batch on the backlog: measured
    // 2026-11-03 on the M4, 3B is ~3x faster but less faithful (similarity to the
    // source 0.833 vs 0.886), so the small model only gets rows search reaches
    // mostly through episodes and raw text. distill_model records which ran.
    let prefix_clause = format!("{}{}{}", prefix_clause, distill_age_clause(), skip_extra_copies(&mut pg_connect()?));
    let model = distill_model();

    // Scale context: how many rows still lack a distilled entry. This reads the whole table
    // (74 s at 1.1M rows), so the backfill loop asks for it only once in a while.
    let count_first = std::env::var("CRS_DISTILL_NO_COUNT").is_err();
    if count_first {
        let mut pg = pg_connect()?;
        let cnt_sql = format!(
            concat!("SELECT COUNT(*) FROM msg WHERE NOT EXISTS \
             (SELECT 1 FROM msg_distilled d WHERE d.original_id = msg.id) AND ",
             distill_worthy_sql!(), "{}"),
            prefix_clause);
        let binds: Vec<&(dyn postgres::types::ToSql + Sync)> =
            prefix_binds.iter().map(|s| s as &(dyn postgres::types::ToSql + Sync)).collect();
        let pending: i64 = pg.query_one(&cnt_sql, &binds[..])?.get(0);
        println!("distill-missing: {} pending (model={}, prefix={:?}, chunked)", pending, model, project_prefix);
        if pending == 0 { return Ok(()); }
    }

    // Chunked persistence: select CHUNK pending rows, generate + INSERT that chunk,
    // repeat. A kill mid-run loses only the in-flight chunk (≤CHUNK rows); every
    // completed chunk is already in msg_distilled so a re-run resumes. `attempted`
    // stops rows whose distillation yields nothing (not inserted) from being
    // re-selected forever.
    const CHUNK: usize = 10;
    let mut attempted: HashSet<i64> = HashSet::new();
    let mut total_done = 0usize;
    let (mut run_stored, mut run_empty, mut run_poison) = (0usize, 0usize, 0usize);
    let t0 = std::time::Instant::now();

    loop {
        if limit > 0 && total_done >= limit { break; }
        let remaining = if limit > 0 { (limit - total_done).min(CHUNK) } else { CHUNK };
        let sel_lim = remaining + attempted.len().min(60); // over-select past attempted-empties
        let select_sql = format!(
            concat!("SELECT id, content FROM msg \
             WHERE NOT EXISTS (SELECT 1 FROM msg_distilled d WHERE d.original_id = msg.id) \
               AND ", distill_worthy_sql!(),
               "{} ORDER BY id DESC LIMIT {}"),
            prefix_clause, sel_lim);
        let binds: Vec<&(dyn postgres::types::ToSql + Sync)> =
            prefix_binds.iter().map(|s| s as &(dyn postgres::types::ToSql + Sync)).collect();
        let mut pg = pg_connect()?;
        let rows = pg.query(&select_sql, &binds[..])?;
        drop(pg);
        let jobs: Vec<(i64, String)> = rows.iter()
            .map(|r| (r.get::<_, i64>(0), r.get::<_, String>(1)))
            .filter(|(id, _)| !attempted.contains(id))
            .take(remaining)
            .collect();
        if jobs.is_empty() {
            // Same line the count prints, so the loop still sees an empty queue and idles.
            if !count_first && attempted.is_empty() { println!("distill-missing: 0 pending (nothing selected)"); }
            break; // no fresh pending rows left
        }
        for (id, _) in &jobs { attempted.insert(*id); }

        // Two kinds of "nothing came back" must be kept apart:
        //   • the model RAN and found no proposition  → record it (a tombstone),
        //     so the row is never selected again;
        //   • the call FAILED (timeout, Ollama down, embed error) → record nothing,
        //     so the row is retried on a later pass.
        //
        // Until 2026-09-24 both were `return None`. `attempted` above hides empties
        // for the rest of THIS process, but the Mac mini runs distill as a loop of
        // short-lived processes (`--limit 40` per run), so every new process started
        // with an empty `attempted` and re-selected the same newest rows. Those were
        // overwhelmingly harness attachments — `{"attachment":{"type":"output_style"…}}`,
        // token-budget reminders — that contain no proposition at all. The log showed
        // it plainly: "chunk persisted: +1 → total 40", i.e. 40 generations to store
        // one row. Measured throughput was 1,198 rows/day against 1,651 ingested, so
        // the backlog was growing while the GPU re-chewed the same noise every run.
        enum Outcome { Distilled(i64, String, String, Vec<String>, Vec<f32>), Empty(i64), Failed(i64, String) }
        let done = AtomicUsize::new(0);
        let cn = jobs.len();
        let pool = rayon::ThreadPoolBuilder::new().num_threads(workers).build()?;
        let results: Vec<Outcome> = pool.install(|| {
            jobs.par_iter().filter_map(|(id, content)| {
                let http = distill_http_client().ok()?;
                let r = distill_text_gen(&http, content);
                let n = done.fetch_add(1, Ordering::Relaxed) + 1;
                eprintln!("  [chunk {}/{}  total_done={}  {:.0}s] gen id={}",
                    n, cn, total_done, t0.elapsed().as_secs_f64(), id);
                let (props, ids) = match r {
                    Ok((p, i)) => (p.iter().map(|x| to_traditional(&pg_text(x))).collect::<Vec<_>>(),
                                   i.iter().map(|x| to_traditional(&pg_text(x))).collect::<Vec<_>>()),
                    // Transient: leave it unrecorded so a later pass retries it.
                    // Counted in msg_distill_fail below; tombstoned after N.
                    Err(e) => {
                        let msg = distill_err_text(&e);
                        eprintln!("    distill id={} err={}", id, msg);
                        return Some(Outcome::Failed(*id, msg));
                    }
                };
                if props.is_empty() && ids.is_empty() { return Some(Outcome::Empty(*id)); }
                let props_text = props.join("\n");
                let mut dt = props.join(" ");
                if !ids.is_empty() { dt.push(' '); dt.push_str(&ids.join(" ")); }
                let dt = dt.trim().to_string();
                if dt.is_empty() { return Some(Outcome::Empty(*id)); }
                // Embedding failure is transient too — retry, don't tombstone.
                let emb = embed_text(&http, &dt).ok()?;
                Some(Outcome::Distilled(*id, props_text, dt, ids, emb))
            }).collect()
        });

        // INSERT this chunk now — the persistence checkpoint.
        //
        // A tombstone is a msg_distilled row with a NULL summary_embedding. The
        // selection above (`NOT EXISTS … msg_distilled`) then skips it, and the orient
        // leg already filters `summary_embedding IS NOT NULL`, so it can never surface
        // in search. distill_ver is kept on it deliberately: if the prompt or model is
        // ever improved enough to be worth a second look, those rows can be re-opened
        // with `DELETE FROM msg_distilled WHERE summary_embedding IS NULL AND
        // distill_ver < <new>` — one statement, no schema change.
        let mut pg = pg_connect()?;
        let (mut stored, mut empties) = (0usize, 0usize);
        let mut answered = 0usize;
        let max_fails = distill_max_fails();
        // Only a timeout is evidence against the ROW. A refused connection, or a
        // run in which nothing has succeeded yet, points at Ollama/GPU, not the
        // content — counting those would tombstone healthy rows during an outage.
        let all_failed = results.iter().all(|o| matches!(o, Outcome::Failed(..)));
        let mut insert_failed: Vec<(i64, String)> = Vec::new();
        let outage = all_failed && results.len() > 1 && run_stored + run_empty == 0;
        for out in &results {
            match out {
                Outcome::Distilled(id, props_text, dt, ids, emb) => {
                    let lit = vec_literal(emb);
                    let sql = format!(
                        "INSERT INTO msg_distilled (original_id, props, identifiers, distill_text, summary_embedding, distill_model, distill_ver) \
                         VALUES ($1, $2, $3, $4, '{}'::vector, $5, $6) ON CONFLICT (original_id) DO NOTHING", lit);
                    match pg.execute(&sql, &[id, props_text, ids, dt, &model, &DISTILL_VER]) {
                        Ok(_) => stored += 1,
                        Err(e) => {
                            // "db error" alone hid the cause for a month; print the server's message.
                            let detail = e.as_db_error().map(|d| d.message().to_string());
                            eprintln!("    insert id={} err={}", id, detail.as_deref().unwrap_or(&e.to_string()));
                            if let Some(d) = detail { insert_failed.push((*id, format!("insert: {d}"))); }
                        }
                    }
                }
                Outcome::Empty(id) => {
                    let empty_ids: Vec<String> = Vec::new();
                    match pg.execute(
                        "INSERT INTO msg_distilled (original_id, props, identifiers, distill_text, summary_embedding, distill_model, distill_ver) \
                         VALUES ($1, '', $2, '', NULL, $3, $4) ON CONFLICT (original_id) DO NOTHING",
                        &[id, &empty_ids, &model, &DISTILL_VER]) {
                        Ok(_) => empties += 1,
                        Err(e) => eprintln!("tombstone id={} err={}", id, e),
                    }
                }
                Outcome::Failed(id, err) => {
                    if record_row_failure(&mut pg, *id, err, outage, max_fails, &model) { run_poison += 1; }
                }
            }
            if !matches!(out, Outcome::Failed(..)) { answered += 1; }
        }
        // A row whose output the database refuses fails the same way every time;
        // without this it was regenerated on every batch, forever.
        for (id, err) in &insert_failed {
            if record_row_failure(&mut pg, *id, err, outage, max_fails, &model) { run_poison += 1; }
        }
        eprintln!("  chunk: {} distilled, {} empty (tombstoned, won't be re-selected)", stored, empties);
        run_stored += stored;
        run_empty += empties;
        // total_done counts every row the model actually answered for, empties
        // included: it is the --limit budget, and a run that did not count empties
        // could spin on them.
        // Failed rows don't spend --limit budget (as before), but a chunk whose
        // rows all failed must still end the run rather than loop: `attempted`
        // already excludes them from the next select.
        total_done += answered;
        let el = t0.elapsed().as_secs_f64();
        println!("  chunk persisted: +{} → total {} ({:.0}s, {:.0}s/row)",
            results.len(), total_done, el, if total_done > 0 { el / total_done as f64 } else { 0.0 });
    }
    // Report the two separately. "distilled N" used to mean "answered N", which is
    // how 39 empties per 40 stayed invisible for months.
    println!("done. {} distilled + {} empty (tombstoned) = {} processed this run.",
        run_stored, run_empty, total_done);
    if run_poison > 0 {
        println!("poison: {} row(s) tombstoned after {} failed attempts (see msg_distill_fail).",
            run_poison, distill_max_fails());
    }
    Ok(())
}

// orient leg: KNN over msg_distilled.summary_embedding, joined back to raw msg.
// Best-effort — returns Err if the table doesn't exist yet (osearch then runs
// recall+pin only). Mirrors pg_vec's HNSW-first MATERIALIZED plan.
#[cfg(feature = "pg-backend")]
fn orient_no_tools() -> bool {
    std::env::var("CRS_ORIENT_NO_TOOLS").map(|v| v == "1" || v == "results").unwrap_or(false)
}

/// "1" = drop tool calls and tool output from the orient leg; "results" = drop
/// only tool output (keep the short command rows).
#[cfg(feature = "pg-backend")]
fn orient_tool_clause() -> &'static str {
    match std::env::var("CRS_ORIENT_NO_TOOLS").as_deref() {
        Ok("1") => " AND m.content NOT LIKE '[TOOL_%'",
        Ok("results") => " AND m.content NOT LIKE '[TOOL_RESULT]%'",
        _ => "",
    }
}

#[cfg(feature = "pg-backend")]
fn pg_distill_orient(client: &mut postgres::Client, emb: &[f32], project: Option<&str>, limit: usize, dated: bool) -> Result<Vec<PgRow>> {
    let lit = vec_literal(emb);
    let proj_like: Option<String> = project.map(|p| format!("%{}%", p));
    let over_fetch = hnsw_candidates(dated);
    let (near, only) = nearest(client, "msg_distilled_dedup_idx", "d.summary_embedding", &lit);
    let ef = over_fetch.clamp(100, HNSW_EF_MAX);
    client.execute(&format!("SET hnsw.ef_search = {ef}"), &[]).ok();
    // Control arm for the 2026-10-27 measurement: 71% of distilled rows are tool
    // calls / tool output. Before the distiller stops producing them, this shows
    // what search loses without them. Same over-fetch, so the leg still fills.
    let tool_clause = orient_tool_clause();
    let sql = format!(
        "WITH knn AS MATERIALIZED (
             SELECT d.original_id, {near} AS dist
             FROM msg_distilled d
             WHERE d.summary_embedding IS NOT NULL{only}
             ORDER BY {near}
             LIMIT $2
         )
         SELECT m.id, m.ts, m.project, m.session_id, m.role, m.tool_name, m.content, knn.dist
         FROM knn JOIN msg m ON m.id = knn.original_id
         WHERE ($1::text IS NULL OR m.project LIKE $1){tool_clause}
         ORDER BY knn.dist LIMIT $3");
    let rows = client.query(&sql, &[&proj_like, &over_fetch, &(limit as i64)])?;
    Ok(rows.iter().map(|r| PgRow {
        id: r.get(0), ts: r.get(1), project: r.get(2), session_id: r.get(3),
        role: r.get(4), tool_name: r.get(5), content: r.get(6), score: r.get(7),
    }).collect())
}

// osearch: orient + recall + pin legs fused by Reciprocal Rank Fusion (RRF).
// RRF (score = Σ_legs 1/(k + rank), k=60) is the standard hybrid-search fusion:
// it ranks by cross-leg agreement + per-leg rank, WITHOUT needing comparable
// scores across lexical/semantic, and WITHOUT a strict leg priority. Strict
// "pin first" was wrong for natural-language questions — the lexical leg matches
// stopword fragments and buried the perfect semantic hit. RRF lets a row that is
// #1 in the semantic (recall) leg surface even if the lexical leg is noisy.
#[cfg(feature = "pg-backend")]
struct OsearchResult {
    /// (row, leg-tag e.g. "pin+recall"), highest fused-score first, truncated to limit.
    ranked: Vec<(PgRow, String)>,
    pin_n: usize,
    recall_n: usize,
    orient_n: usize,
    fused_n: usize,
}

/// How close the best episode card must be to be shown first. Measured 2026-12-31 on 300
/// real user messages: below 0.34 nearly every card was about the same matter; 0.34–0.37
/// was about half. `CRS_CARD_FIRST=0` is the control arm.
#[cfg(feature = "pg-backend")]
fn card_first_max_dist() -> f64 {
    std::env::var("CRS_CARD_FIRST").ok().and_then(|v| v.parse().ok()).unwrap_or(0.34)
}

// Fetch the three legs + adaptive-weighted RRF fusion; returns the ranked rows
// (truncated to `limit`) + per-leg counts. Shared by `cmd_osearch` (prints) and
// `cmd_osearch_eval` (scores) so both walk the identical ranking path.
#[cfg(feature = "pg-backend")]
fn osearch_ranked(pg: &mut postgres::Client, q: &QueryVec, project: Option<&str>, limit: usize, include_img: bool,
                  since: Option<chrono::DateTime<Utc>>, until: Option<chrono::DateTime<Utc>>) -> OsearchResult {
    let query = q.text;
    // Over-fetch per leg so RRF has cross-leg material to fuse, then trim to limit.
    let pool = (limit * 3).max(20);
    // The three legs run CONCURRENTLY and preferably through pgsearchd (2026-07-30).
    //
    // They used to run one after another on the single `pg` connection passed in, so a
    // search paid the WAN round trip three times plus a TLS handshake that `pgsearch`
    // avoids entirely. Measured 4.5s warm and up to 20s cold, against SEARCH_TIMEOUT=12
    // in auto-osearch-on-prompt.sh — so the automatic lookup timed out on cold prompts,
    // tripped its circuit breaker and skipped the next 180 seconds.
    //
    // Nothing underneath was slow, which took four measurements to establish: pgsearchd
    // up (connect 2ms), EXPLAIN ANALYZE on the vector query 234ms with the HNSW index
    // used, embeddings at 99.8% coverage, Ollama at 84-131ms. The cost was paying one
    // round trip three times in a row.
    //
    // Each leg issues its own daemon request, so each gets its own pooled connection
    // (r2d2 max_size 4 >= 3 legs). A leg whose daemon call fails opens its own direct
    // connection instead of failing the search — the daemon is an optimisation, never a
    // dependency. The `pg` argument is left for that fallback path and for callers that
    // have no daemon at all.
    //
    // Measured after restarting the daemon on the new binary: warm 4482ms -> 1615ms
    // (~2.7x). Cold did not improve (4340 -> 5885 on one sample) — three handshakes now
    // contend for the same uplink. Warm is what the hook actually hits.
    let (pin, recall, orient, episode) = std::thread::scope(|sc| {
        let h_pin = sc.spawn(|| {
            // CRS_PIN_STRICT=1 is the control arm: every word must match, as before.
            let strict = std::env::var("CRS_PIN_STRICT").is_ok_and(|v| v == "1");
            let mode = if strict { "fts" } else { "pin" };
            if let Some((rows, _)) = try_daemon(mode, query, None, project, pool, include_img, (since, until)) { return rows; }
            let Ok(mut c) = pg_connect() else { return Vec::new() };
            if strict { pg_fts(&mut c, query, project, pool, include_img, since, until) }
            else { pg_pin(&mut c, query, project, pool, include_img, since, until) }.unwrap_or_default()
        });
        let h_recall = sc.spawn(|| {
            if let Some((rows, _)) = try_daemon("vec", query, q.vec(), project, pool, include_img, (since, until)) { return rows; }
            let (Some(v), Ok(mut c)) = (q.vec(), pg_connect()) else { return Vec::new() };
            pg_vec(&mut c, v, project, pool, include_img, since, until).unwrap_or_default()
        });
        // orient: v1 project-only, NO ts — msg_distilled has no ts column; a post-KNN
        // join-filter on msg.ts would collapse (iterative_scan can't help). ADD-only;
        // union's pin+recall carry date-scoped queries.
        let h_orient = sc.spawn(|| {
            // The daemon is a separate process and does not see CRS_ORIENT_NO_TOOLS,
            // so the control arm must take the direct path or it measures nothing.
            if !orient_no_tools() {
                if let Some((rows, _)) = try_daemon("orient", query, q.vec(), project, pool, include_img, (since, until)) { return rows; }
            }
            let (Some(v), Ok(mut c)) = (q.vec(), pg_connect()) else { return Vec::new() };
            match pg_distill_orient(&mut c, v, project, pool, since.is_some() || until.is_some()) {
                Ok(v) => v,
                Err(e) => { eprintln!("  (orient skipped: {e})"); Vec::new() }
            }
        });
        // episode: one row per EVENT (msg_episode), direct connection — the daemon
        // has no episode route. CRS_NO_EPISODE=1 is the control arm.
        let h_episode = sc.spawn(|| {
            if std::env::var("CRS_NO_EPISODE").map(|v| v == "1").unwrap_or(false) { return Vec::new(); }
            let (Some(v), Ok(mut c)) = (q.vec(), pg_connect()) else { return Vec::new() };
            pg_episode_leg(&mut c, v, query, project, pool).unwrap_or_default()
        });
        (h_pin.join().unwrap_or_default(),
         h_recall.join().unwrap_or_default(),
         h_orient.join().unwrap_or_default(),
         h_episode.join().unwrap_or_default())
    });

    // orient and episode search without a date, so drop what falls outside it here.
    let in_range = |r: &PgRow| since.is_none_or(|s| r.ts.is_some_and(|t| t >= s))
        && until.is_none_or(|u| r.ts.is_some_and(|t| t <= u));
    let orient: Vec<PgRow> = orient.into_iter().filter(|r| in_range(r)).collect();
    let episode: Vec<PgRow> = episode.into_iter().filter(|r| in_range(r)).collect();

    // Adaptive weighted RRF — cheap query routing without a classifier:
    //   • Natural-language query (has ? / ？, or long) → recall (semantic) 2× weight.
    //   • Short exact-token / entity / IP / hostname query → equal weights (1:1:1).
    let qchars = query.chars().count();
    let is_nl = query.contains('?') || query.contains('？') || qchars >= 12;
    let recall_w = if is_nl { 2.0_f64 } else { 1.0 };
    const RRF_K: f64 = 60.0;
    use std::collections::HashMap;
    let mut score: HashMap<i64, f64> = HashMap::new();
    let mut legs_of: HashMap<i64, Vec<&str>> = HashMap::new();
    let mut row_of: HashMap<i64, &PgRow> = HashMap::new();
    for (tag, leg, w) in [("pin", &pin, 1.0_f64), ("recall", &recall, recall_w), ("orient", &orient, 1.0), ("episode", &episode, 1.0)] {
        for (rank, r) in leg.iter().enumerate() {
            let key = match r.id { Some(k) if k >= 0 => k, _ => continue };
            *score.entry(key).or_insert(0.0) += w / (RRF_K + rank as f64);
            legs_of.entry(key).or_default().push(tag);
            // An episode card says more than the raw message it points at: show it.
            if tag == "episode" { row_of.insert(key, r); } else { row_of.entry(key).or_insert(r); }
        }
    }
    // Importance boost. This is a RE-RANK, not a retrieval change: it multiplies
    // the fused score of rows the three legs ALREADY returned, so it can lift a
    // deliverable above the chatter it is sitting among but can never inject a
    // row nothing matched. Worst case is a worse order — not a page of
    // high-importance noise. One extra round trip for the whole candidate set,
    // in preference to adding the column to three separate leg queries.
    // Capped at 4 → at most +60%, chosen so it reorders near-ties without
    // letting a weak match beat a clearly better one. Rows never scored
    // (importance IS NULL) coalesce to 0 and are untouched.
    // CRS_NO_IMPORTANCE=1 is the control arm. A boost you cannot switch off is a
    // boost you cannot prove: if scoring on and scoring off return the same order,
    // the feature is doing nothing and any "it looks better" reading is wishful.
    const IMPORTANCE_ALPHA: f64 = 0.15;
    let importance_on = std::env::var("CRS_NO_IMPORTANCE").map(|v| v != "1").unwrap_or(true);
    if importance_on && !score.is_empty() {
        let ids: Vec<i64> = score.keys().copied().collect();
        if let Ok(rows) = pg.query(
            "SELECT id, COALESCE(importance,0)::int FROM msg WHERE id = ANY($1)", &[&ids])
        {
            for r in &rows {
                let id: i64 = r.get(0);
                let imp: i32 = r.get(1);
                if imp > 0 {
                    if let Some(s) = score.get_mut(&id) {
                        *s *= 1.0 + IMPORTANCE_ALPHA * (imp.min(4) as f64);
                    }
                }
            }
        }
    }

    let mut ranked_ids: Vec<i64> = score.keys().copied().collect();
    // Equal scores are common; newest first, or the order changes from run to run.
    ranked_ids.sort_by(|a, b| score[b].partial_cmp(&score[a]).unwrap_or(std::cmp::Ordering::Equal).then(b.cmp(a)));
    // The episode leg votes alone for its card, so fusion buried it: the card that answers
    // "the mail account password is wrong" was first in its leg and absent from the ten.
    if let Some(id) = episode.first().filter(|r| r.score.is_some_and(|d| d < card_first_max_dist())).and_then(|r| r.id) {
        if let Some(at) = ranked_ids.iter().position(|x| *x == id) { ranked_ids[..=at].rotate_right(1); }
    }
    let fused_n = score.len();
    let ranked: Vec<(PgRow, String)> = ranked_ids.iter().take(limit)
        .map(|key| (row_of[key].clone(), legs_of[key].join("+")))
        .collect();
    OsearchResult { ranked, pin_n: pin.len(), recall_n: recall.len(), orient_n: orient.len(), fused_n }
}

// ─────────────────────────── self-query (rules-based, no LLM) ───────────────────────────
// Known project slugs matched as whole tokens. Short/common ones (ai, go) are
// deliberately excluded — too many false positives; use the explicit positional
// project arg for those.
#[cfg(feature = "pg-backend")]
const PROJECT_SLUGS: &[&str] = &["network","aaf","esp32","stm32","harmonyos","android","ios","react","vue","python","springboot","nodejs","windows","embedded"];

// True if `tok` appears in `s` bounded by non-alphanumerics (case-insensitive).
#[cfg(feature = "pg-backend")]
fn contains_token(s: &str, tok: &str) -> bool {
    let (low, t) = (s.to_lowercase(), tok.to_lowercase());
    let b = low.as_bytes();
    let mut start = 0;
    while let Some(p) = low[start..].find(&t) {
        let i = start + p; let after = i + t.len();
        let before_ok = i == 0 || !b[i - 1].is_ascii_alphanumeric();
        let after_ok = after >= b.len() || !b[after].is_ascii_alphanumeric();
        if before_ok && after_ok { return true; }
        start = after;
    }
    false
}

// Remove whole-token occurrences of `tok` (case-insensitive) from `s`.
#[cfg(feature = "pg-backend")]
fn strip_token(s: &str, tok: &str) -> String {
    let (low, t) = (s.to_lowercase(), tok.to_lowercase());
    let b = low.as_bytes();
    let (mut out, mut start) = (String::new(), 0usize);
    while let Some(p) = low[start..].find(&t) {
        let i = start + p; let after = i + t.len();
        let before_ok = i == 0 || !b[i - 1].is_ascii_alphanumeric();
        let after_ok = after >= b.len() || !b[after].is_ascii_alphanumeric();
        if before_ok && after_ok { out.push_str(&s[start..i]); out.push(' '); }
        else { out.push_str(&s[start..after]); }
        start = after;
    }
    out.push_str(&s[start..]); out
}

// Parse an explicit day-count: "<digits>天" (近N天/最近N天/過去N天) or "N days".
#[cfg(feature = "pg-backend")]
fn parse_n_days(s: &str) -> Option<i64> {
    let chars: Vec<char> = s.chars().collect();
    for i in 0..chars.len() {
        if chars[i] == '天' {
            let mut j = i; let mut num = String::new();
            while j > 0 && chars[j - 1].is_ascii_digit() { j -= 1; num.insert(0, chars[j]); }
            if let Ok(n) = num.parse::<i64>() { if n > 0 && n <= 3650 { return Some(n); } }
        }
    }
    let low = s.to_lowercase();
    if let Some(p) = low.find("day") {
        let pre: String = low[..p].chars().rev().take_while(|c| c.is_whitespace() || c.is_ascii_digit()).collect();
        let num: String = pre.chars().filter(|c| c.is_ascii_digit()).collect();
        if let Ok(n) = num.parse::<i64>() { if n > 0 && n <= 3650 { return Some(n); } }
    }
    None
}

// Rules-based metadata extraction. Returns (cleaned_query, since, until, project).
// Conservative: unmatched → original query + all None, so osearch stays byte-
// identical to pre-self-query for plain queries.
#[cfg(feature = "pg-backend")]
fn extract_filters(query: &str) -> (String, Option<chrono::DateTime<Utc>>, Option<chrono::DateTime<Utc>>, Option<String>) {
    extract_filters_at(query, chrono::Local::now())
}

/// "Yesterday" is the asker's yesterday, so days start at LOCAL midnight (UTC midnight
/// is 08:00 in Taipei — it cut every morning out of "今天").
#[cfg(feature = "pg-backend")]
fn extract_filters_at<Tz: chrono::TimeZone>(query: &str, now: chrono::DateTime<Tz>) -> (String, Option<chrono::DateTime<Utc>>, Option<chrono::DateTime<Utc>>, Option<String>) {
    use chrono::{Datelike, Duration};
    let tz = now.timezone();
    let mid = |y: i32, m: u32, d: u32| tz.with_ymd_and_hms(y, m, d, 0, 0, 0).earliest().map(|t| t.with_timezone(&Utc));
    let day_start = |d: chrono::DateTime<Tz>| mid(d.year(), d.month(), d.day()).unwrap_or_else(|| d.with_timezone(&Utc));
    let month_range = |y: i32, m: u32| {
        // A month that has not started yet means last year's: "12月" asked in January.
        let y = if y == now.year() && m > now.month() { y - 1 } else { y };
        let s = mid(y, m, 1);
        let (ny, nm) = if m == 12 { (y + 1, 1) } else { (y, m + 1) };
        (s, mid(ny, nm, 1).map(|x| x - Duration::seconds(1)))
    };
    let mut cleaned = query.to_string();
    let mut since: Option<chrono::DateTime<Utc>> = None;
    let mut until: Option<chrono::DateTime<Utc>> = None;

    // absolute month — Chinese numeral (longest-first), digit N月, English. Year = current.
    let cn: [(&str, u32); 12] = [("十二月",12),("十一月",11),("十月",10),("九月",9),("八月",8),("七月",7),("六月",6),("五月",5),("四月",4),("三月",3),("二月",2),("一月",1)];
    for (name, m) in cn { if cleaned.contains(name) { let (s,e)=month_range(now.year(),m); since=s; until=e; cleaned=cleaned.replace(name," "); break; } }
    if since.is_none() {
        for m in (1..=12u32).rev() { let pat = format!("{}月", m);
            if cleaned.contains(&pat) { let (s,e)=month_range(now.year(),m); since=s; until=e; cleaned=cleaned.replace(&pat," "); break; } }
    }
    if since.is_none() {
        let en: [(&str, u32); 12] = [("january",1),("february",2),("march",3),("april",4),("may",5),("june",6),("july",7),("august",8),("september",9),("october",10),("november",11),("december",12)];
        let low = cleaned.to_lowercase();
        for (name, m) in en {
            // "may" and "march" are ordinary words; only "in May" / "last March" is a date.
            let ordinary = matches!(name, "may" | "march")
                && !["in", "last", "since", "during"].iter().any(|p| contains_token(&low, &format!("{p} {name}")));
            if !ordinary && contains_token(&low, name) { let (s,e)=month_range(now.year(),m); since=s; until=e; cleaned=strip_token(&cleaned,name); break; } }
    }

    // relative windows (only if no absolute month matched)
    if since.is_none() {
        let rules: &[(&[&str], i64, i64)] = &[
            (&["今天","今日","today"], 0, -1),
            (&["昨天","昨日","yesterday"], 1, 1),
            (&["前天"], 2, 2),
            (&["上週","上星期","上禮拜","last week"], -102, -102),
            (&["這週","本週","這星期","this week"], -103, -103),
            (&["上個月","上月","last month"], -100, -100),
            (&["這個月","本月","this month"], -101, -101),
            (&["最近幾天","近幾天","這幾天","最近","近期","recently","recent"], 7, -1),
        ];
        for (phrases, sd, ud) in rules {
            let hit = phrases.iter().any(|p| cleaned.contains(p) || cleaned.to_lowercase().contains(&p.to_lowercase()));
            if !hit { continue; }
            if *sd == -100 { let (y,m) = if now.month()==1 {(now.year()-1,12)} else {(now.year(),now.month()-1)}; let (s,e)=month_range(y,m); since=s; until=e; }
            else if *sd == -101 { since = mid(now.year(), now.month(), 1); until = None; }
            else if *sd == -102 { // 上週 = previous calendar week (Mon 00:00 .. Sun 23:59:59)
                let dow = now.weekday().num_days_from_monday() as i64;
                let this_mon = day_start(now.clone() - Duration::days(dow));
                since = Some(this_mon - Duration::days(7));
                until = Some(this_mon - Duration::seconds(1));
            }
            else if *sd == -103 { // 這週 = this calendar week (Mon 00:00 .. now)
                let dow = now.weekday().num_days_from_monday() as i64;
                since = Some(day_start(now.clone() - Duration::days(dow)));
                until = None;
            }
            else {
                since = Some(day_start(now.clone() - Duration::days(*sd)));
                until = if *ud < 0 { None } else { Some(day_start(now.clone() - Duration::days(*ud)) + Duration::days(1) - Duration::seconds(1)) };
            }
            for p in *phrases { if p.chars().all(|c| c.is_ascii()) { cleaned = strip_token(&cleaned, p); } else { cleaned = cleaned.replace(p, " "); } }
            break;
        }
    }
    // explicit "近N天 / N days"
    if since.is_none() { if let Some(n) = parse_n_days(&cleaned) { since = Some(day_start(now.clone() - Duration::days(n))); } }

    // project slug (whole-token)
    let mut project: Option<String> = None;
    for slug in PROJECT_SLUGS {
        if contains_token(&cleaned, slug) { project = Some((*slug).to_string()); cleaned = strip_token(&cleaned, slug); break; }
    }

    // Drop orphan particles left when a stripped date/project word had a trailing
    // 的/了 etc. (e.g. "上週的 distill" → "的 distill" → "distill").
    const PARTICLES: [&str; 9] = ["的","了","之","嗎","呢","啊","吧","得","地"];
    let cleaned = cleaned.split_whitespace().filter(|t| !PARTICLES.contains(t)).collect::<Vec<_>>().join(" ");
    (cleaned, since, until, project)
}

#[cfg(feature = "pg-backend")]
fn cmd_osearch(query: &str, project: Option<&str>, limit: usize, no_img: bool, with_id: bool, since_hours: Option<i64>, for_prompt: bool) -> Result<()> {
    let include_img = !no_img;
    // Self-query: auto-extract date/project from the NL query; explicit args win.
    let (cleaned, ex_since, ex_until, ex_project) = extract_filters(query);
    let auto_fired = ex_since.is_some() || ex_until.is_some() || ex_project.is_some();
    let eff_project: Option<String> = project.map(|s| s.to_string()).or(ex_project.clone());
    let eff_since = since_hours.map(|h| Utc::now() - chrono::Duration::hours(h)).or(ex_since);
    let eff_until = if since_hours.is_some() { None } else { ex_until };
    let text: &str = if auto_fired && !cleaned.trim().is_empty() { cleaned.as_str() } else { query };

    // Note only when AUTO-extraction fired — an explicit `osearch 'x' network` stays
    // byte-identical to today (no note, no cleaned-query change, no filter unless typed).
    if auto_fired {
        eprintln!("# self-query: q='{}' since={:?} until={:?} project={:?}", text,
            eff_since.map(|d| d.with_timezone(&chrono::Local).format("%Y-%m-%d").to_string()),
            eff_until.map(|d| d.with_timezone(&chrono::Local).format("%Y-%m-%d").to_string()), eff_project);
    }

    let mut pg = pg_connect()?;

    // Skill leg, run CONCURRENTLY with the three row legs on its own connection.
    // Serially it was pure added latency on every single prompt — the auto-osearch
    // hook runs this on each user message under a 12s timeout. All legs share one
    // embedding of the question (`qv`).
    let qv = QueryVec::new(text);
    let (r, skill_hits) = std::thread::scope(|sc| {
        let sk = sc.spawn(|| {
            let (Some(v), Ok(mut c)) = (qv.vec(), pg_connect()) else { return Vec::new() };
            skill_leg(&mut c, v, 2)
        });
        // --for-prompt drops rows after ranking, so over-fetch to still fill `limit`.
        let fetch = if for_prompt { limit * 3 } else { limit };
        let mut r = osearch_ranked(&mut pg, &qv, eff_project.as_deref(), fetch, include_img, eff_since, eff_until);
        // A date we guessed must not hide the answer. An explicit --since is obeyed.
        if r.ranked.is_empty() && since_hours.is_none() && (eff_since.is_some() || eff_until.is_some()) {
            eprintln!("# nothing in that date range — searching all dates instead");
            r = osearch_ranked(&mut pg, &QueryVec::new(query), eff_project.as_deref(), fetch, include_img, None, None);
        }
        (r, sk.join().unwrap_or_default())
    });
    let mut r = r;
    if for_prompt {
        r.ranked = prompt_context_rows(std::mem::take(&mut r.ranked), query, limit);
    }

    // Printed BEFORE the rows, because it answers a different question: the rows
    // say "here is what you did", a skill says "here is how this is done, don't
    // re-derive it". A pointer only — never fetched or executed automatically.
    // The cut-off keeps it silent on unrelated queries; without it every search
    // would name its nearest skill, which is how a hint becomes noise people
    // learn to scroll past.
    for (name, desc, dist) in skill_hits.iter().filter(|(_, _, d)| skill_is_close(*d)) {
        let short: String = desc.chars().take(110).collect();
        println!("📌 現成 SOP: {name}  (d={dist:.3})  → crs skill-sync {name}");
        println!("   {short}");
    }

    // A failed lookup costs the extra lines, never the search.
    let answers = if answers_on() {
        answers_after(&mut pg, &asked_rows(&r.ranked)).unwrap_or_else(|e| { eprintln!("  (answers skipped: {e})"); Default::default() })
    } else { Default::default() };
    let on_top: Vec<i64> = r.ranked.iter().take(ANSWER_TOP).filter_map(|(row, _)| row.id).collect();

    for (row, tag) in &r.ranked {
        let prefix = if with_id {
            format!("id={} sid={} ", row.id.unwrap_or(-1), row.session_id.chars().take(8).collect::<String>())
        } else { String::new() };
        // A card is already a summary, read from the top; one with dead ends is worth its length.
        let line = if row.content.starts_with("🧭 [事件]") {
            fmt_pg_row(row, if row.content.contains("❌ 別試") || row.content.contains("⏳ 以前沒用") { 700 } else { 200 })
        } else {
            fmt_hit(row, text, if for_prompt { 200 } else { 300 })
        };
        print!("{prefix}[{tag}] {line}{}", if for_prompt { "" } else { "\n" });
        // The same line for hooks, which keep only the first few lines of this output.
        if let Some((id, said)) = row.id.and_then(|id| answers.get(&id)).filter(|(id, _)| !on_top.contains(id)) {
            let (said, cut) = best_excerpt(said, text, 200);
            let more = if cut { format!(" 〔全文 crs at {id}〕") } else { String::new() };
            print!("    ↳ 後來的回答：{said}{more}{}", if for_prompt { "" } else { "\n" });
        }
        if for_prompt { println!(); }
    }
    eprintln!("\n# osearch(RRF): pin={} recall={} orient={} → {} fused, top {} shown",
        r.pin_n, r.recall_n, r.orient_n, r.fused_n, r.ranked.len());
    Ok(())
}

/// How many of the top rows get the answer that followed them.
#[cfg(feature = "pg-backend")]
const ANSWER_TOP: usize = 5;

/// How a row stored with role "user" starts when no person wrote it.
#[cfg(feature = "pg-backend")]
const NOT_ASKED: [&str; 6] = ["🧭 [事件]", "[TOOL_RESULT]", "This session is being continued from",
    "<system-reminder>", "<task-notification>", "[SYSTEM NOTIFICATION"];

/// `CRS_NO_ANSWER=1` is the control arm.
#[cfg(feature = "pg-backend")]
fn answers_on() -> bool {
    std::env::var("CRS_NO_ANSWER").map(|v| v != "1").unwrap_or(true)
}

/// The top rows where a person was asking. A question resembles the next question more
/// than its own answer does, so search finds the question: on 2027-01-02 an exam of 42
/// had the right conversation in the top five 40 times and the answer itself 29 times.
/// Episode cards already carry their outcome. Tool results, notices from the harness and
/// the summary that opens a continued session are stored with role "user" but nobody asked.
#[cfg(feature = "pg-backend")]
fn asked_rows(ranked: &[(PgRow, String)]) -> Vec<i64> {
    ranked.iter().take(ANSWER_TOP).map(|(r, _)| r)
        .filter(|r| r.role == "user" && !NOT_ASKED.iter().any(|p| r.content.trim_start().starts_with(p)))
        .filter_map(|r| r.id).filter(|id| *id > 0).collect()
}

/// For each question, the last thing the assistant said before the person spoke again.
/// The last, because the first is usually "let me look" and the conclusion comes at the end.
/// Returns question id → (answer id, answer).
#[cfg(feature = "pg-backend")]
fn answers_after(pg: &mut postgres::Client, asked: &[i64]) -> Result<std::collections::HashMap<i64, (i64, String)>> {
    if asked.is_empty() { return Ok(Default::default()); }
    let rows = pg.query(
        "SELECT h.id, a.id, a.content FROM msg h
         LEFT JOIN LATERAL (SELECT n.seq FROM msg n WHERE n.session_id = h.session_id AND n.seq > h.seq
                              AND n.role = 'user' AND left(n.content, 13) <> '[TOOL_RESULT]'
                            ORDER BY n.seq LIMIT 1) nx ON true
         JOIN LATERAL (SELECT m.id, m.content FROM msg m WHERE m.session_id = h.session_id AND m.seq > h.seq
                         AND (nx.seq IS NULL OR m.seq < nx.seq)
                         AND m.role = 'assistant' AND left(m.content, 9) <> '[TOOL_USE'
                         AND left(m.content, 10) <> '[THINKING]'
                       ORDER BY m.seq DESC LIMIT 1) a ON true
         WHERE h.id = ANY($1)", &[&asked])?;
    Ok(rows.iter().map(|r| (r.get(0), (r.get(1), r.get(2)))).collect())
}

/// Rows worth injecting into a prompt. Reported 2026-12-17 from a Windows user:
/// the auto lookup's top hits were all tool output and transcripts of earlier
/// lookups, while the answer sat in an assistant reply further down. Two causes:
///   1. Feedback loop — every injected lookup is archived with the session, and
///      it shares most words with the next similar question, so it outranks the
///      conversation it was quoting. It is never a source, only an echo.
///   2. Tool results and non-dialogue rows (attachments, system) match many words
///      but carry no conclusion.
///
/// Tool calls are kept but placed after dialogue: the command used is sometimes
/// the answer ("how did I query X"), yet a stated conclusion is the better lead.
/// The prompt itself is dropped too: once archived, an earlier asking of the same
/// question is its own best match and tells the reader nothing new.
#[cfg(feature = "pg-backend")]
fn prompt_context_rows<T>(ranked: Vec<(PgRow, T)>, query: &str, limit: usize) -> Vec<(PgRow, T)> {
    let q = query.trim();
    let keep = |r: &PgRow| {
        matches!(r.role.as_str(), "user" | "assistant")
            && !(r.role == "user" && r.content.trim() == q)
            && !r.content.contains("Auto-archive lookup")
            && !r.content.trim_start().starts_with("[TOOL_RESULT]")
    };
    let is_tool = |r: &PgRow| r.content.trim_start().starts_with("[TOOL_USE");
    let (tools, dialogue): (Vec<_>, Vec<_>) =
        ranked.into_iter().filter(|(r, _)| keep(r)).partition(|(r, _)| is_tool(r));
    dialogue.into_iter().chain(tools).take(limit).collect()
}

// ─────────────────────────── row importance (pg-backend) ───────────────────────────
//
// osearch had no notion that one row matters more than another: the only weight
// was recall×2 for natural-language queries, so a throwaway `ls` output and a
// finished change report competed on similarity alone. Deliverables therefore sat
// at the same altitude as the chatter around them.
//
// The score is filled by `importance-backfill`, NOT at ingest. There are three
// separate INSERT INTO msg sites (sync PG, async batch PG, sqlite); computing the
// score at each one would put the same rule in three places, which is how the
// rule silently drifts. Embedding already works this way — write the row, enrich
// it on a later pass — so this follows the mechanism that is already proven here.
//
// `importance` is nullable on purpose: NULL means "not scored yet" and 0 means
// "scored, ordinary". Collapsing those into one value would make the backfill
// unable to tell what it has already done.

/// Deterministic, cheap (no LLM). Returns 0-4. The ONLY implementation of this
/// rule — backfill calls it, nothing else re-derives it.
#[cfg(feature = "pg-backend")]
fn importance_of(role: &str, tool_name: Option<&str>, content: &str) -> i16 {
    // +3 — a document was produced. Written artefacts are the thing people go
    // looking for later ("where's that report"), and they are rare enough that
    // boosting them does not flood anything.
    if matches!(tool_name, Some("Write") | Some("Edit")) {
        if let Some(rest) = content.split("\"file_path\":\"").nth(1) {
            let path = rest.split('"').next().unwrap_or("");
            let lower = path.to_lowercase();
            let is_doc = [".md", ".docx", ".pptx", ".xlsx", ".pdf"]
                .iter().any(|e| lower.ends_with(e));
            // Scratch space is not a deliverable, however document-shaped it looks.
            let is_scratch = ["/tmp/", "/.claude/jobs/", "node_modules/", "/target/", "/cache/", "/.cache/"]
                .iter().any(|p| lower.contains(p));
            if is_doc && !is_scratch { return 3; }
        }
    }
    // +2 — a finished piece of work reporting its own completion.
    if role == "assistant" && content.len() > 400 {
        for m in ["result:", "✅", "## 完成", "部署完成", "全部完成"] {
            if content.contains(m) { return 2; }
        }
    }
    // +1 — a standing decision. Short, easy to lose, and expensive to re-litigate.
    if role == "user" {
        for m in ["一律", "以後", "定案", "不要再", "改用", "永遠不要"] {
            if content.contains(m) { return 1; }
        }
    }
    0
}

#[cfg(feature = "pg-backend")]
fn cmd_importance_backfill(limit: usize, project_prefix: Option<String>, report: bool) -> Result<()> {
    let mut pg = pg_connect()?;
    // Look before altering: `IF NOT EXISTS` still takes the table lock first. This runs
    // every 15 minutes, so each run made every search queue behind any slow statement
    // on msg, and would have deadlocked with an online index build (2026-12-31).
    let ready: bool = pg.query_one(
        "SELECT to_regclass('msg_importance_null') IS NOT NULL AND EXISTS (SELECT 1 FROM pg_attribute
           WHERE attrelid = 'msg'::regclass AND attname = 'importance' AND NOT attisdropped)", &[])?.get(0);
    if !ready {
        pg.batch_execute("ALTER TABLE msg ADD COLUMN IF NOT EXISTS importance SMALLINT")?;
        pg.batch_execute(
            "CREATE INDEX IF NOT EXISTS msg_importance_null ON msg(id) WHERE importance IS NULL")?;
    }

    let prefix_clause = match &project_prefix {
        Some(_) => " AND project LIKE $1",
        None => "",
    };
    const CHUNK: usize = 2000;
    let mut done = 0usize;
    let t0 = std::time::Instant::now();
    loop {
        if limit > 0 && done >= limit { break; }
        let take = if limit > 0 { (limit - done).min(CHUNK) } else { CHUNK };
        let sql = format!(
            "SELECT id, role, tool_name, content FROM msg \
             WHERE importance IS NULL{} ORDER BY id DESC LIMIT {}", prefix_clause, take);
        let rows = match &project_prefix {
            Some(p) => { let like = format!("{}%", p); pg.query(&sql, &[&like])? }
            None => pg.query(&sql, &[])?,
        };
        if rows.is_empty() { break; }
        // ONE multi-row UPDATE per chunk, not one per row. The row-at-a-time
        // version measured 424s for 2000 rows against bluesea — 0.21s each,
        // which is the WAN round trip, not the work. Same lesson the ingest path
        // already learned (see the batched INSERT above). Both values are numbers
        // this function computed, so inlining them cannot inject anything and it
        // sidesteps PG's 65535-parameter ceiling.
        use std::fmt::Write as _;
        let mut values = String::new();
        for r in &rows {
            let id: i64 = r.get(0);
            let role: Option<String> = r.get(1);
            let tool: Option<String> = r.get(2);
            let content: Option<String> = r.get(3);
            let score = importance_of(
                role.as_deref().unwrap_or(""), tool.as_deref(), content.as_deref().unwrap_or(""));
            if !values.is_empty() { values.push(','); }
            let _ = write!(values, "({},{})", id, score);
        }
        pg.execute(&format!(
            "UPDATE msg SET importance = v.s FROM (VALUES {}) AS v(id, s) \
             WHERE msg.id = v.id::bigint", values), &[])?;
        done += rows.len();
        eprintln!("  scored {done} rows ({:.1}s)", t0.elapsed().as_secs_f64());
        if rows.len() < take { break; }
    }
    println!("importance-backfill: scored {done} rows in {:.1}s", t0.elapsed().as_secs_f64());
    // The breakdown reads the whole table, so only when someone runs this by hand,
    // not after every 15-minute build.
    if !report { return Ok(()); }
    let dist = pg.query(
        "SELECT COALESCE(importance,0)::int AS s, count(*) FROM msg WHERE importance IS NOT NULL \
         GROUP BY 1 ORDER BY 1 DESC", &[])?;
    for r in &dist {
        let s: i32 = r.get(0);
        let n: i64 = r.get(1);
        println!("  importance={s}  {n} rows");
    }
    Ok(())
}

// ─────────────────────────── skill registry (pg-backend) ───────────────────────────
//
// Why this exists (2026-09-18). A skill's knowledge is only worth anything if it
// gets LOADED, and Claude Code loads what sits in ~/.claude/skills behind a
// SKILL.md. Two consequences followed:
//
//   1. inap-release-manager had instructions.md + references/ (including a CR
//      update rule learned the hard way) but no SKILL.md, so it was never once
//      loaded — the directory was there, the content was complete, nothing ever
//      errored. Work restarted from scratch because the knowledge was invisible.
//   2. Everything under ~/.claude/skills is machine-local: no single source of
//      truth, no way to push a correction, and every skill costs a permanent
//      slot in the always-loaded description list (measured 14,528 chars for 35
//      skills) where the right one stops standing out among the wrong ones.
//
// So: skills are AUTHORED in git and PUBLISHED into PG for distribution. osearch
// grows a 4th leg over description_embedding, so a relevant SOP surfaces on the
// normal auto-osearch pass instead of occupying a permanent context slot.
// Measured before building this: 11/12 realistic queries route to the right
// skill top-1 from description alone (the one miss was a skill whose entire
// description is the word "metadata" — a content bug, not a retrieval one).
//
// Storage shape — two tables, because their update rates differ by ~280x:
//   skill_registry.payload = JSON {relative path -> file text} of the small text
//     knowledge (SKILL.md, instructions, references/). 56 KB for
//     inap-release-manager. Plain bytea; PG's TOAST compresses it, so no tar or
//     gzip crate is pulled in and the same code path works on Windows.
//   skill_asset = one row per large or binary file (templates/*.docx …), fetched
//     only when a document actually has to be produced. 15.8 MB for that same
//     skill — 99% of it. Splitting them means fixing one line of a rule uploads
//     56 KB, not 16 MB.
//
// bytea, never Large Object: `lo` carries its own ACL in pg_largeobject_metadata
// and RLS cannot see it. The employee deployment (.204) is built entirely on RLS,
// so a Large Object would be a hole in the wall the rest of that design needs.
// owner / visibility are written from day one but carry no policy here (bluesea
// is single-user); .204 adds the policy later without a schema change.

#[cfg(feature = "pg-backend")]
const SKILL_REGISTRY_DDL: &str = "
CREATE TABLE IF NOT EXISTS skill_registry (
  name        TEXT PRIMARY KEY,
  version     TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL,
  payload     BYTEA NOT NULL,
  sha256      TEXT NOT NULL,
  visibility  TEXT NOT NULL DEFAULT 'all',
  owner       TEXT NOT NULL DEFAULT current_user,
  description_embedding vector(1024),
  updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS skill_registry_hnsw
  ON skill_registry USING hnsw(description_embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS skill_asset (
  skill_name TEXT NOT NULL REFERENCES skill_registry(name) ON DELETE CASCADE,
  path       TEXT NOT NULL,
  blob       BYTEA NOT NULL,
  sha256     TEXT NOT NULL,
  owner      TEXT NOT NULL DEFAULT current_user,
  PRIMARY KEY (skill_name, path)
);

CREATE TABLE IF NOT EXISTS skill_phrase (
  skill_name TEXT NOT NULL REFERENCES skill_registry(name) ON DELETE CASCADE,
  phrase     TEXT NOT NULL,
  embedding  vector(1024) NOT NULL,
  owner      TEXT NOT NULL DEFAULT current_user,
  PRIMARY KEY (skill_name, phrase)
);
";

#[cfg(feature = "pg-backend")]
fn cmd_skill_init() -> Result<()> {
    let mut pg = pg_connect()?;
    pg.batch_execute(SKILL_REGISTRY_DDL)?;
    println!("skill_registry + skill_asset ready.");
    Ok(())
}

/// Where `skill-sync` materialises fetched skills. Deliberately NOT
/// ~/.claude/skills: a synced skill must not silently rejoin the always-loaded
/// description list, which is the cost this whole mechanism exists to avoid.
#[cfg(feature = "pg-backend")]
fn skill_library_dir() -> std::path::PathBuf {
    dirs::home_dir().unwrap_or_default().join(".claude/skill-library")
}

/// (name, description) from a SKILL.md. Falls back to the first H1 for
/// description because Claude Code itself does — several working skills here
/// have no frontmatter at all and load via their title.
#[cfg(feature = "pg-backend")]
fn skill_frontmatter(text: &str) -> (String, String) {
    let (mut name, mut desc) = (String::new(), String::new());
    let mut lines = text.lines();
    if lines.next().map(|l| l.trim()) == Some("---") {
        for l in lines.by_ref() {
            if l.trim() == "---" { break; }
            if let Some(v) = l.strip_prefix("name:") { name = v.trim().to_string(); }
            else if let Some(v) = l.strip_prefix("description:") { desc = v.trim().to_string(); }
        }
    }
    if desc.is_empty() {
        if let Some(h) = text.lines().find(|l| l.starts_with('#')) {
            desc = h.trim_start_matches('#').trim().to_string();
        }
    }
    (name, desc)
}

#[cfg(feature = "pg-backend")]
const SKILL_TEXT_EXT: &[&str] = &["md", "txt", "json", "yaml", "yml", "sql", "sh", "py", "toml", "csv"];
#[cfg(feature = "pg-backend")]
const SKILL_TEXT_MAX: u64 = 256 * 1024;

/// Split a skill directory into (knowledge, assets).
/// Knowledge = small text files outside templates/. Everything else is an asset.
#[cfg(feature = "pg-backend")]
fn collect_skill_files(dir: &std::path::Path)
    -> Result<(std::collections::BTreeMap<String, String>, Vec<(String, Vec<u8>)>)>
{
    use std::collections::BTreeMap;
    let mut knowledge: BTreeMap<String, String> = BTreeMap::new();
    let mut assets: Vec<(String, Vec<u8>)> = Vec::new();
    let mut stack = vec![dir.to_path_buf()];
    while let Some(cur) = stack.pop() {
        for ent in std::fs::read_dir(&cur)? {
            let ent = ent?;
            let p = ent.path();
            let rel = p.strip_prefix(dir).unwrap_or(&p).to_string_lossy().replace('\\', "/");
            if rel.starts_with('.') { continue; }                  // .git, .DS_Store…
            let md = match std::fs::metadata(&p) { Ok(m) => m, Err(_) => continue };
            if md.is_dir() { stack.push(p); continue; }
            if !md.is_file() { continue; }

            let ext = p.extension().and_then(|e| e.to_str()).unwrap_or("").to_lowercase();
            let is_template = rel.starts_with("templates/") || rel.starts_with("workspace-template/");
            let is_text = SKILL_TEXT_EXT.contains(&ext.as_str()) && md.len() <= SKILL_TEXT_MAX;
            if is_text && !is_template {
                match std::fs::read_to_string(&p) {
                    Ok(s) => { knowledge.insert(rel, s); }
                    Err(_) => assets.push((rel, std::fs::read(&p)?)),
                }
            } else {
                assets.push((rel, std::fs::read(&p)?));
            }
        }
    }
    Ok((knowledge, assets))
}

#[cfg(feature = "pg-backend")]
fn sha256_hex(bytes: &[u8]) -> String {
    let mut h = Sha256::new();
    h.update(bytes);
    format!("{:x}", h.finalize())
}

#[cfg(feature = "pg-backend")]
fn cmd_skill_publish(dir: &str, visibility: &str) -> Result<()> {
    let dir = std::path::Path::new(dir);
    let skill_md = dir.join("SKILL.md");
    if !skill_md.exists() {
        return Err(anyhow!("{} has no SKILL.md — publish the entry point, not a bare folder", dir.display()));
    }
    let name = dir.file_name().and_then(|s| s.to_str())
        .ok_or_else(|| anyhow!("cannot read directory name"))?.to_string();
    let md_text = std::fs::read_to_string(&skill_md)?;
    let (_fm_name, description) = skill_frontmatter(&md_text);
    if description.is_empty() {
        return Err(anyhow!("SKILL.md has neither a frontmatter description nor an H1 — nothing to route on"));
    }

    let (knowledge, assets) = collect_skill_files(dir)?;
    let payload = serde_json::to_vec(&knowledge)?;
    let sha = sha256_hex(&payload);

    let http = http_client()?;
    let emb = embed_text(&http, &format!("{}. {}", name, description))?;
    let lit = vec_literal(&emb);

    let mut pg = pg_connect()?;
    pg.batch_execute(SKILL_REGISTRY_DDL)?;
    let sql = format!(
        "INSERT INTO skill_registry (name, description, payload, sha256, visibility, description_embedding, updated_at) \
         VALUES ($1, $2, $3, $4, $5, '{lit}'::vector, now()) \
         ON CONFLICT (name) DO UPDATE SET description = EXCLUDED.description, \
           payload = EXCLUDED.payload, sha256 = EXCLUDED.sha256, visibility = EXCLUDED.visibility, \
           description_embedding = EXCLUDED.description_embedding, updated_at = now()");
    pg.execute(&sql, &[&name, &description, &payload, &sha, &visibility])?;

    // Assets are content-addressed: re-uploading an unchanged 16 MB template is
    // the exact cost the two-table split exists to avoid, so skip by sha.
    let mut sent = 0usize;
    let mut skipped = 0usize;
    for (path, blob) in &assets {
        let asha = sha256_hex(blob);
        let cur: Option<String> = pg.query_opt(
            "SELECT sha256 FROM skill_asset WHERE skill_name = $1 AND path = $2", &[&name, path])?
            .map(|r| r.get(0));
        if cur.as_deref() == Some(asha.as_str()) { skipped += 1; continue; }
        pg.execute(
            "INSERT INTO skill_asset (skill_name, path, blob, sha256) VALUES ($1,$2,$3,$4) \
             ON CONFLICT (skill_name, path) DO UPDATE SET blob = EXCLUDED.blob, sha256 = EXCLUDED.sha256",
            &[&name, path, blob, &asha])?;
        sent += 1;
    }

    println!("published {name}");
    println!("  knowledge : {} files, {} KB (sha {})", knowledge.len(), payload.len() / 1024, &sha[..12]);
    println!("  assets    : {} uploaded, {} unchanged (of {})", sent, skipped, assets.len());
    Ok(())
}

#[cfg(feature = "pg-backend")]
fn cmd_skill_phrases(name: &str, phrases: &[String]) -> Result<()> {
    let http = http_client()?;
    let embs: Vec<Vec<f32>> = phrases.iter().map(|p| embed_text(&http, p)).collect::<Result<_>>()?;
    let mut pg = pg_connect()?;
    pg.batch_execute(SKILL_REGISTRY_DDL)?;
    if pg.query_opt("SELECT 1 FROM skill_registry WHERE name = $1", &[&name])?.is_none() {
        return Err(anyhow!("{name} is not published yet (run: crs skill-publish <dir>)"));
    }
    let mut tx = pg.transaction()?;
    tx.execute("DELETE FROM skill_phrase WHERE skill_name = $1", &[&name])?;
    for (phrase, emb) in phrases.iter().zip(&embs) {
        let sql = format!(
            "INSERT INTO skill_phrase (skill_name, phrase, embedding) VALUES ($1, $2, '{}'::vector) \
             ON CONFLICT DO NOTHING", vec_literal(emb));
        tx.execute(&sql, &[&name, phrase])?;
    }
    tx.commit()?;
    println!("{name}: {} phrases", phrases.len());
    Ok(())
}

#[cfg(feature = "pg-backend")]
fn cmd_skill_sync(only: Option<String>) -> Result<()> {
    let lib = skill_library_dir();
    std::fs::create_dir_all(&lib)?;
    let mut pg = pg_connect()?;
    let rows = match &only {
        Some(n) => pg.query("SELECT name, sha256, payload FROM skill_registry WHERE name = $1", &[n])?,
        None    => pg.query("SELECT name, sha256, payload FROM skill_registry ORDER BY name", &[])?,
    };
    if rows.is_empty() {
        println!("nothing published yet (run: crs skill-publish <dir>)");
        return Ok(());
    }
    let (mut fetched, mut unchanged) = (0usize, 0usize);
    for r in &rows {
        let name: String = r.get(0);
        let sha: String = r.get(1);
        let dest = lib.join(&name);
        let stamp = dest.join(".crs-sha256");
        if std::fs::read_to_string(&stamp).map(|s| s.trim() == sha).unwrap_or(false) {
            unchanged += 1;
            println!("  unchanged {name}");
            continue;
        }
        let payload: Vec<u8> = r.get(2);
        let files: std::collections::BTreeMap<String, String> = serde_json::from_slice(&payload)?;
        for (rel, content) in &files {
            // A published path is data, so refuse anything that could escape the
            // skill directory rather than trusting it.
            if rel.contains("..") || rel.starts_with('/') {
                eprintln!("  skip unsafe path {rel}");
                continue;
            }
            let out = dest.join(rel);
            if let Some(parent) = out.parent() { std::fs::create_dir_all(parent)?; }
            std::fs::write(&out, content)?;
        }
        std::fs::write(&stamp, &sha)?;
        fetched += 1;
        println!("  fetched   {name} ({} files)", files.len());
    }
    println!("skill-sync: {fetched} fetched, {unchanged} unchanged → {}", lib.display());
    Ok(())
}

#[cfg(feature = "pg-backend")]
fn cmd_skill_get(name: &str, asset: &str) -> Result<()> {
    let mut pg = pg_connect()?;
    let row = pg.query_opt(
        "SELECT blob, sha256 FROM skill_asset WHERE skill_name = $1 AND path = $2", &[&name, &asset])?
        .ok_or_else(|| anyhow!("no asset {asset} for skill {name}"))?;
    let blob: Vec<u8> = row.get(0);
    let sha: String = row.get(1);
    if sha256_hex(&blob) != sha {
        return Err(anyhow!("sha256 mismatch for {name}/{asset} — refusing to write"));
    }
    let out = skill_library_dir().join(name).join(asset);
    if let Some(p) = out.parent() { std::fs::create_dir_all(p)?; }
    std::fs::write(&out, &blob)?;
    println!("{} ({} KB, sha {})", out.display(), blob.len() / 1024, &sha[..12]);
    Ok(())
}

#[cfg(feature = "pg-backend")]
fn cmd_skill_list() -> Result<()> {
    let mut pg = pg_connect()?;
    pg.batch_execute(SKILL_REGISTRY_DDL)?;
    let rows = pg.query(
        "SELECT r.name, r.visibility, length(r.payload), r.updated_at::date::text, \
                (SELECT count(*) FROM skill_asset a WHERE a.skill_name = r.name) \
         FROM skill_registry r ORDER BY r.name", &[])?;
    if rows.is_empty() { println!("(empty)"); return Ok(()); }
    for r in &rows {
        let name: String = r.get(0);
        let vis: String = r.get(1);
        let len: i32 = r.get(2);
        let day: String = r.get(3);
        let assets: i64 = r.get(4);
        println!("{name:<32} {:>5} KB  {assets:>3} assets  {vis:<8} {day}", len / 1024);
    }
    Ok(())
}

// ─────────────────── skill-suggest: where a SOP is missing ───────────────────
//
// Writing a skill is a judgement call made once a month; distillation is a GPU
// pass over every row every fifteen minutes. They must not be wired together —
// the part of a skill worth having ("we misread 'shared' as 'unchanged', it is
// actually 6 fields") is causal knowledge that only the session which hit the
// problem ever had. A distiller reading the same text days later cannot
// reconstruct it, and a skill auto-generated from flattened facts is a skill
// nobody trusts.
//
// What a machine CAN do is notice the gap: the same kind of work done repeatedly
// with no SOP covering it. That is exactly the shape of the inap-release-manager
// failure — the reports existed, the work recurred, nothing pointed at how.
//
// Output is a CANDIDATE LIST, never a generated skill. The human decides.
//
// Two deliberate discriminators, because a list that cries wolf gets ignored:
//   • Cluster on ONE representative per session. Ten writes inside a single
//     afternoon are one task, not ten, and counting rows would rank the longest
//     session first rather than the most repeated task.
//   • Require the cluster to span multiple DAYS. Work that only ever happened
//     once, however many files it produced, is not a recurring procedure.
#[cfg(feature = "pg-backend")]
fn parse_vec_text(s: &str) -> Vec<f32> {
    s.trim_matches(|c| c == '[' || c == ']')
        .split(',')
        .filter_map(|x| x.trim().parse::<f32>().ok())
        .collect()
}

#[cfg(feature = "pg-backend")]
fn cosine_dist(a: &[f32], b: &[f32]) -> f64 {
    let (mut dot, mut na, mut nb) = (0f64, 0f64, 0f64);
    for (x, y) in a.iter().zip(b.iter()) {
        dot += (*x as f64) * (*y as f64);
        na += (*x as f64) * (*x as f64);
        nb += (*y as f64) * (*y as f64);
    }
    if na == 0.0 || nb == 0.0 { return 1.0; }
    1.0 - dot / (na.sqrt() * nb.sqrt())
}

#[cfg(feature = "pg-backend")]
fn cmd_skill_suggest(min_count: usize, min_days: usize, radius: f64, covered: f64, days: i64)
    -> Result<()>
{
    let mut pg = pg_connect()?;
    pg.batch_execute(SKILL_REGISTRY_DDL)?;

    // importance = 3 is "a document was written" — the marker of a task that
    // produced something, which is what a procedure is worth writing for.
    let sql = "SELECT session_id, project, ts, content FROM msg \
               WHERE importance = 3 \
                 AND ($1 = 0 OR ts > now() - make_interval(days => $1::int)) \
               ORDER BY ts";
    let rows = pg.query(sql, &[&(days as i32)])?;
    if rows.is_empty() {
        println!("no scored deliverables yet — run `crs importance-backfill` first.");
        return Ok(());
    }

    // Group by NORMALISED FILENAME, not by embedding.
    //
    // The first version clustered the rows' vectors and collapsed 265 of 268 into
    // a single blob. Every deliverable row opens with the same
    // `[TOOL_USE Write] input={"file_path":…}` scaffolding, so its embedding
    // encodes mostly the tool call and barely the work — everything looked alike.
    // The signal was in the filename the whole time: `…-1.3.13-變更報告.md` and
    // `…-1.3.12-變更報告.md` are obviously the same recurring job once the version
    // is stripped. Deterministic, no embedding pass over history, and a human can
    // see exactly why two things grouped — which matters for a list whose entire
    // purpose is to be judged by a human.
    use std::collections::BTreeMap;
    struct Group { bases: Vec<String>, days: Vec<String>, projects: Vec<String>, samples: Vec<String> }
    let mut groups: BTreeMap<String, Group> = BTreeMap::new();

    for r in &rows {
        let content: Option<String> = r.get(3);
        let content = content.unwrap_or_default();
        let Some(rest) = content.split("\"file_path\":\"").nth(1) else { continue };
        let path = rest.split('"').next().unwrap_or("");
        let base = path.rsplit('/').next().unwrap_or(path);
        if base.is_empty() { continue; }

        // Strip what varies between runs of the SAME job — versions, dates,
        // sequence numbers, extension. What survives is the job's name.
        let stem = base.rsplit_once('.').map(|(a, _)| a).unwrap_or(base).to_lowercase();
        let key: String = stem.chars().filter(|c| !c.is_ascii_digit()).collect::<String>()
            .replace("..", ".").replace("--", "-").replace("__", "_")
            .trim_matches(|c: char| c == '-' || c == '_' || c == '.' || c == ' ' || c == '(' || c == ')')
            .to_string();
        if key.chars().count() < 4 { continue; }   // too generic to mean anything

        let ts: Option<chrono::DateTime<Utc>> = r.get(2);
        let day = ts.map(|t| t.format("%Y-%m-%d").to_string()).unwrap_or_default();
        let proj: String = r.get(1);
        let g = groups.entry(key).or_insert_with(|| Group {
            bases: Vec::new(), days: Vec::new(), projects: Vec::new(), samples: Vec::new() });
        // Case-insensitive: ARCHITECTURE.md and architecture.md are one filename,
        // not two subjects. Counting them as two was this detector's only
        // "candidate" on the first honest run.
        let base_s = base.to_lowercase();
        let is_new_base = !g.bases.contains(&base_s);
        if is_new_base { g.bases.push(base_s); }
        if !g.days.contains(&day) { g.days.push(day.clone()); }
        if !g.projects.contains(&proj) { g.projects.push(proj); }
        if is_new_base && g.samples.len() < 3 {
            g.samples.push(format!("[{}] {}", day, base));
        }
    }

    // Say what the grouping produced before any filter runs. A detector that
    // prints "nothing found" without distinguishing "found nothing" from
    // "filtered everything away" is indistinguishable from a broken one — the
    // first version of this command printed exactly that and hid a real bug.
    eprintln!("# {} deliverable rows → {} distinct job names (需 ≥{} 個不同檔名)",
        rows.len(), groups.len(), min_count);

    // Recurrence = the SAME job done on DIFFERENT subjects, which shows up as
    // several distinct filenames collapsing to one key. Not "written many times":
    // MEMORY.md was rewritten 73 times and is one file being maintained, not a
    // procedure worth documenting. Not "spanning many days" either — that was the
    // first discriminator here and it silently excluded the case this command was
    // built for: the 1.3.12 and 1.3.13 change reports were both produced in one
    // catch-up session on 09-08, one calendar day, two releases.
    let mut cands: Vec<(usize, &String, &Group)> = groups.iter()
        .filter(|(_, g)| g.bases.len() >= min_count)
        .map(|(k, g)| (g.bases.len(), k, g))
        .collect();
    cands.sort_by(|a, b| b.0.cmp(&a.0));

    let mut shown = 0usize;
    let mut drop_cov = 0usize;
    let http = http_client()?;
    for (n, key, g) in &cands {
        // Does a published skill already document this? Asked through the same
        // leg osearch uses, so "covered" means the same thing in both places.
        let probe = format!("{} {}", key, g.samples.first().cloned().unwrap_or_default());
        let (cov_name, cov_d) = match embed_text(&http, &probe) {
            Ok(e) => skill_leg(&mut pg, &e, 1).into_iter().next()
                .map(|(nm, _, d)| (nm, d)).unwrap_or_else(|| ("(尚無已發布的 skill)".into(), 9.9)),
            Err(_) => ("(embed failed)".into(), 9.9),
        };
        if cov_d <= covered { drop_cov += 1; continue; }

        shown += 1;
        let mut ds = g.days.clone(); ds.sort();
        println!("\n### 候選 {shown}:「{}」", key);
        println!("    {} 個不同對象 / 跨 {} 天 / {} 個專案    {} ~ {}",
            n, g.days.len(), g.projects.len(), ds[0], ds[ds.len() - 1]);
        println!("    最近的 SOP: {} (d={:.3}) ← 太遠,等於沒有", cov_name, cov_d);
        for s in &g.samples { println!("    · {}", s); }
    }

    println!("\n── A. 重複產出的文件 ──");
    if shown == 0 {
        println!("   沒有候選:{} 組符合,其中 {} 組已有 SOP 覆蓋。", cands.len(), drop_cov);
    } else {
        println!("   {shown} 個候選(另有 {} 組已被現有 SOP 覆蓋)。", drop_cov);
    }

    // ── Second signal: recurring ASKS ──────────────────────────────────────────
    //
    // Filenames only catch work that produces a differently-named document. Most
    // recurring work does not: "why is this host unreachable", "the CI build went
    // red again". Those recur as the QUESTION, so cluster the opening ask of each
    // session instead.
    //
    // Clustering works on this population precisely where it failed on the other:
    // an opening prompt is clean human text, while a deliverable row is dominated
    // by `[TOOL_USE Write] input={"file_path":…}` scaffolding that made 265 of 268
    // rows look identical.
    // The NOT LIKE list strips messages that are stored as role='user' but were
    // never a person asking: subagent persona prompts ("You are …"), harness
    // chatter (Stop hook feedback, cwd /…), and liveness pings. Left in, they were
    // the four loudest "candidates" — recurring, yes, but nothing a human could
    // write a procedure for. A templated prompt the user themselves reuses (e.g.
    // "# 任務:expand-vol3-ch02…") is deliberately NOT filtered: that IS recurring
    // work, and it is exactly what this command should surface.
    let ask_sql = "SELECT DISTINCT ON (session_id) session_id, project, ts, content, embedding::text \
                   FROM msg \
                   WHERE role = 'user' AND embedding IS NOT NULL \
                     AND content NOT LIKE '[%' \
                     AND content NOT LIKE 'This session is being continued%' \
                     AND content NOT LIKE '<%' \
                     AND content NOT LIKE 'You are %' \
                     AND content NOT LIKE 'Stop hook feedback%' \
                     AND content NOT LIKE 'cwd /%' \
                     AND content NOT LIKE 'Reply with only%' \
                     AND content NOT LIKE 'reply exactly%' \
                     AND content NOT LIKE 'Respond immediately%' \
                     AND length(content) BETWEEN 12 AND 1200 \
                     AND ($1 = 0 OR ts > now() - make_interval(days => $1::int)) \
                   ORDER BY session_id, ts";
    let ask_rows = pg.query(ask_sql, &[&(days as i32)])?;
    struct Ask { project: String, day: String, text: String, emb: Vec<f32> }
    let asks: Vec<Ask> = ask_rows.iter().map(|r| {
        let ts: Option<chrono::DateTime<Utc>> = r.get(2);
        let c: Option<String> = r.get(3);
        let e: Option<String> = r.get(4);
        Ask {
            project: r.get::<_, String>(1),
            day: ts.map(|t| t.format("%Y-%m-%d").to_string()).unwrap_or_default(),
            text: c.unwrap_or_default(),
            emb: parse_vec_text(&e.unwrap_or_default()),
        }
    }).filter(|a| !a.emb.is_empty()).collect();

    eprintln!("# {} session openings; clustering at radius {}", asks.len(), radius);

    let n = asks.len();
    let mut used = vec![false; n];
    let mut ask_shown = 0usize;
    let mut ask_cov = 0usize;
    loop {
        // Densest unassigned point absorbs its neighbourhood. No guess at how many
        // kinds of work exist, which k-means would demand.
        let mut best = (0usize, 0usize);
        for i in 0..n {
            if used[i] { continue; }
            let c = (0..n).filter(|&j| !used[j] && cosine_dist(&asks[i].emb, &asks[j].emb) < radius).count();
            if c > best.0 { best = (c, i); }
        }
        if best.0 < min_count { break; }
        let members: Vec<usize> = (0..n)
            .filter(|&j| !used[j] && cosine_dist(&asks[best.1].emb, &asks[j].emb) < radius)
            .collect();
        for &m in &members { used[m] = true; }

        let mut ds: Vec<&str> = members.iter().map(|&i| asks[i].day.as_str()).collect();
        ds.sort_unstable(); ds.dedup();
        if ds.len() < min_days { continue; }   // one afternoon's work is not a procedure

        let probe: String = asks[best.1].text.chars().take(200).collect();
        let (cov_name, cov_d) = match embed_text(&http, &probe) {
            Ok(e) => skill_leg(&mut pg, &e, 1).into_iter().next()
                .map(|(nm, _, d)| (nm, d)).unwrap_or_else(|| ("(尚無已發布的 skill)".into(), 9.9)),
            Err(_) => ("(embed failed)".into(), 9.9),
        };
        if cov_d <= covered { ask_cov += 1; continue; }

        ask_shown += 1;
        let mut ps: Vec<&str> = members.iter().map(|&i| asks[i].project.as_str()).collect();
        ps.sort_unstable(); ps.dedup();
        println!("\n### 候選 B{ask_shown}: 問過 {} 次 / 跨 {} 天 / {} 個專案   {} ~ {}",
            members.len(), ds.len(), ps.len(), ds[0], ds[ds.len() - 1]);
        println!("    最近的 SOP: {} (d={:.3}) ← 太遠,等於沒有", cov_name, cov_d);
        for &m in members.iter().take(3) {
            let one: String = asks[m].text.replace(['\n', '\r'], " ").chars().take(100).collect();
            println!("    · [{}] {}", asks[m].day, one);
        }
    }

    println!("\n── B. 重複問到的工作 ──");
    if ask_shown == 0 {
        println!("   沒有候選(另有 {} 組已被現有 SOP 覆蓋)。", ask_cov);
    } else {
        println!("   {ask_shown} 個候選(另有 {} 組已被現有 SOP 覆蓋)。", ask_cov);
    }

    println!("\n這是名單,不是 skill —— 要不要寫、寫成什麼樣,你決定。");
    println!("寫好後:crs skill-publish ~/.claude/skills/<名字>");
    Ok(())
}

/// How close a skill must be to the question before osearch names it. Was 0.62,
/// which named the only published skill on nearly every query. Measured 2026-12-31
/// with bge-m3, three skills and their phrases: at 0.36, 9 of 16 new questions find
/// their skill, and 5 of 480 real user messages get a hint. A miss is cheap — the
/// skill is still in the agent's own list — a wrong hint is read on every prompt.
#[cfg(feature = "pg-backend")]
const SKILL_HINT_MAX_DIST: f64 = 0.36;

#[cfg(feature = "pg-backend")]
fn skill_is_close(dist: f64) -> bool {
    dist < SKILL_HINT_MAX_DIST
}

/// osearch's skill leg: nearest published SOPs for the query. Returned as
/// (name, description, distance) — printed as a pointer, never auto-executed.
/// A skill is as close as its closest phrase: one vector for a long description
/// averages all its topics and ends up near none of them.
#[cfg(feature = "pg-backend")]
fn skill_leg(client: &mut postgres::Client, emb: &[f32], limit: usize)
    -> Vec<(String, String, f64)>
{
    let lit = vec_literal(emb);
    let by_phrase = format!(
        "SELECT r.name, r.description, \
                LEAST(r.description_embedding <=> '{lit}'::vector, \
                      (SELECT min(p.embedding <=> '{lit}'::vector) FROM skill_phrase p \
                       WHERE p.skill_name = r.name)) AS dist \
         FROM skill_registry r WHERE r.description_embedding IS NOT NULL \
         ORDER BY dist LIMIT $1");
    // A database that has no skill_phrase yet still answers from the descriptions.
    let by_description = format!(
        "SELECT name, description, description_embedding <=> '{lit}'::vector AS dist \
         FROM skill_registry WHERE description_embedding IS NOT NULL \
         ORDER BY dist LIMIT $1");
    client.query(&by_phrase, &[&(limit as i64)])
        .or_else(|_| client.query(&by_description, &[&(limit as i64)]))
        .map(|rows| rows.iter().map(|r| (r.get(0), r.get(1), r.get(2))).collect())
        .unwrap_or_default()   // table not created yet — absence is not an error
}

// ─────────────────────────── osearch-eval (Phase 0 baseline) ───────────────────────────
// Measures current osearch precision@k / recall@k / MRR against an automated
// ground-truth oracle: GT = pg_fts(entity) ∩ (project? ∩ date-range?). Baseline
// only — osearch is run on the bare NL query with NO metadata hint, so the score
// reveals how much a metadata-scoped query loses without self-query.
#[cfg(feature = "pg-backend")]
#[derive(serde::Deserialize)]
struct EvalQuery {
    nl: String,
    #[serde(default)]
    entity: String,
    /// Incident mode: the answer is "the conversation where this happened", not a
    /// keyword. A hit is any top-k row whose session_id starts with one of these
    /// (prefixes allowed — extraction kept 8-char ids). When set, `entity` is unused.
    #[serde(default)]
    gt_sessions: Vec<String>,
    category: String,
    #[serde(default)]
    project: Option<String>,
    #[serde(default)]
    since: Option<String>,
    #[serde(default)]
    until: Option<String>,
}

#[cfg(feature = "pg-backend")]
fn parse_day(s: &str) -> Option<chrono::DateTime<Utc>> {
    chrono::NaiveDate::parse_from_str(s, "%Y-%m-%d").ok()
        .and_then(|d| d.and_hms_opt(0, 0, 0))
        .map(|ndt| chrono::DateTime::<Utc>::from_naive_utc_and_offset(ndt, Utc))
}

#[cfg(feature = "pg-backend")]
fn cmd_osearch_eval(queryset_path: &str, k: usize, variant: &str) -> Result<()> {
    use std::collections::HashSet;
    let raw = std::fs::read_to_string(queryset_path)
        .map_err(|e| anyhow!("read {}: {}", queryset_path, e))?;
    let queries: Vec<EvalQuery> = serde_json::from_str(&raw)
        .map_err(|e| anyhow!("parse {}: {}", queryset_path, e))?;

    // (category, precision, recall, mrr) accumulators
    use std::collections::BTreeMap;
    let mut by_cat: BTreeMap<String, (f64, f64, f64, usize)> = BTreeMap::new();
    let mut ov = (0.0_f64, 0.0_f64, 0.0_f64, 0usize);
    let mut skipped: Vec<String> = Vec::new();

    println!("{:<12} {:>5} {:>5} {:>5} {:>5}  query", "category", "P@k", "R@k", "MRR", "|GT|");
    println!("{}", "-".repeat(78));
    for q in &queries {
        // Reconnect per query — a single long-lived connection over WAN drops mid-eval,
        // silently emptying every subsequent GT/search (pg_fts Err → unwrap_or_default).
        // A fresh connection per query is robust (eval is not perf-critical).
        let mut pg = match pg_connect() { Ok(c) => c, Err(e) => { eprintln!("  [reconnect err: {}]", e); continue; } };
        // GT: lexical oracle for the entity, filtered by project (via pg_fts) + date.
        if !q.gt_sessions.is_empty() {
            let res = osearch_ranked(&mut pg, &QueryVec::new(&q.nl), None, k, false, None, None);
            let is_hit = |r: &PgRow| q.gt_sessions.iter().any(|g| r.session_id.starts_with(g.as_str()));
            let first = res.ranked.iter().position(|(r, _)| is_hit(r));
            // One right conversation in the top k is the whole answer: recall = success@k.
            let recall = if first.is_some() { 1.0 } else { 0.0 };
            let hits = res.ranked.iter().filter(|(r, _)| is_hit(r)).count();
            let precision = hits as f64 / k as f64;
            let mrr = first.map_or(0.0, |p| 1.0 / (p as f64 + 1.0));
            println!("{:<12} {:>5.3} {:>5.3} {:>5.3} {:>5}  {}",
                q.category, precision, recall, mrr, q.gt_sessions.len(), q.nl);
            let e = by_cat.entry(q.category.clone()).or_insert((0.0, 0.0, 0.0, 0));
            e.0 += precision; e.1 += recall; e.2 += mrr; e.3 += 1;
            ov.0 += precision; ov.1 += recall; ov.2 += mrr; ov.3 += 1;
            continue;
        }
        let since = q.since.as_deref().and_then(parse_day);
        let until = q.until.as_deref().and_then(parse_day);
        let gt_rows = match pg_fts(&mut pg, &q.entity, q.project.as_deref(), 300, false, None, None) {
            Ok(v) => v,
            Err(e) => { eprintln!("  [pg_fts err '{}': {}]", q.entity, e); Vec::new() }
        };
        let gt: HashSet<i64> = gt_rows.iter().filter(|r| {
            let ok_since = since.map_or(true, |s| r.ts.map_or(false, |t| t >= s));
            let ok_until = until.map_or(true, |u| r.ts.map_or(false, |t| t <= u));
            ok_since && ok_until
        }).filter_map(|r| r.id).collect();
        if gt.is_empty() { skipped.push(format!("{} (entity={})", q.nl, q.entity)); continue; }

        // variant "osearch" = baseline (bare NL, no hint). "osearch-selfquery" =
        // auto-extract date/project from the NL query and apply them (the A/B).
        let res = if variant == "osearch-selfquery" {
            let (cq, s, u, p) = extract_filters(&q.nl);
            let qtext = if cq.trim().is_empty() { q.nl.clone() } else { cq };
            osearch_ranked(&mut pg, &QueryVec::new(&qtext), p.as_deref(), k, false, s, u)
        } else {
            osearch_ranked(&mut pg, &QueryVec::new(&q.nl), None, k, false, None, None)
        };
        let topk: Vec<i64> = res.ranked.iter().filter_map(|(r, _)| r.id).collect();
        let hits = topk.iter().filter(|id| gt.contains(id)).count();
        let precision = hits as f64 / k as f64;
        let recall = hits as f64 / std::cmp::min(gt.len(), k) as f64;
        let mrr = topk.iter().position(|id| gt.contains(id))
            .map_or(0.0, |p| 1.0 / (p as f64 + 1.0));

        println!("{:<12} {:>5.3} {:>5.3} {:>5.3} {:>5}  {}",
            q.category, precision, recall, mrr, gt.len(), q.nl);
        let e = by_cat.entry(q.category.clone()).or_insert((0.0, 0.0, 0.0, 0));
        e.0 += precision; e.1 += recall; e.2 += mrr; e.3 += 1;
        ov.0 += precision; ov.1 += recall; ov.2 += mrr; ov.3 += 1;
    }
    println!("{}", "-".repeat(78));
    println!("=== averages (variant={}, k={}, orient_no_tools={}) ===", variant, k, std::env::var("CRS_ORIENT_NO_TOOLS").unwrap_or_else(|_| "0".into()));
    for (cat, (p, r, m, n)) in &by_cat {
        println!("  {:<14} n={:<2} P@k={:.3}  R@k={:.3}  MRR={:.3}", cat, n, p/ *n as f64, r/ *n as f64, m/ *n as f64);
    }
    if ov.3 > 0 {
        println!("  {:<14} n={:<2} P@k={:.3}  R@k={:.3}  MRR={:.3}", "OVERALL", ov.3, ov.0/ov.3 as f64, ov.1/ov.3 as f64, ov.2/ov.3 as f64);
    }
    if !skipped.is_empty() {
        println!("\nskipped {} (empty GT — entity not lexically found within date/project):", skipped.len());
        for s in &skipped { println!("  - {}", s); }
    }
    Ok(())
}

// ─────────────────────────── episode layer (v1.33.0) ───────────────────────────
// A distilled row is one message's facts; an episode is one EVENT: symptom → root
// cause → fix → outcome → lesson, read across the whole conversation. Built because
// both real uses of the archive on 2026-10-13 (experience map) and 2026-10-27
// (network handover) skipped msg_distilled and went back to the raw transcript:
// a per-message summary cannot know how the story ended.
//
// Generated by Claude (`claude -p`), not the local qwen: a 7B model with a 16K
// window has to read a session in slices, which is exactly the context loss this
// layer exists to fix. Runs on the Mac, nightly, sessions that went quiet.

#[cfg(feature = "pg-backend")]
const MSG_EPISODE_DDL: &str = "
CREATE TABLE IF NOT EXISTS msg_episode (
  id BIGSERIAL PRIMARY KEY,
  owner TEXT NOT NULL DEFAULT current_user,
  session_id TEXT NOT NULL,
  project TEXT,
  seq_from INT,
  seq_to INT,
  ts_from TIMESTAMPTZ,
  ts_to TIMESTAMPTZ,
  kind TEXT,
  topic TEXT,
  title TEXT NOT NULL,
  symptom TEXT,
  root_cause TEXT,
  fix TEXT,
  outcome TEXT,
  lesson TEXT,
  identifiers TEXT[],
  evidence TEXT,
  verified TEXT,
  model TEXT,
  ver INT,
  summary_embedding vector(1024),
  summary_tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple',
      coalesce(title,'') || ' ' || coalesce(symptom,'') || ' ' || coalesce(root_cause,'') || ' ' ||
      coalesce(fix,'') || ' ' || coalesce(lesson,''))) STORED,
  created TIMESTAMPTZ DEFAULT now()
);
ALTER TABLE msg_episode ADD COLUMN IF NOT EXISTS dead_ends JSONB NOT NULL DEFAULT '[]';
CREATE INDEX IF NOT EXISTS msg_episode_session ON msg_episode(session_id);
CREATE INDEX IF NOT EXISTS msg_episode_tsv ON msg_episode USING gin(summary_tsv);
CREATE INDEX IF NOT EXISTS msg_episode_hnsw ON msg_episode USING hnsw(summary_embedding vector_cosine_ops);
ALTER TABLE msg_episode ENABLE ROW LEVEL SECURITY;
ALTER TABLE msg_episode FORCE ROW LEVEL SECURITY;
CREATE TABLE IF NOT EXISTS episode_state (
  session_id TEXT PRIMARY KEY,
  owner TEXT NOT NULL DEFAULT current_user,
  seq_done INT NOT NULL,
  episodes INT NOT NULL DEFAULT 0,
  updated TIMESTAMPTZ DEFAULT now()
);
ALTER TABLE episode_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE episode_state FORCE ROW LEVEL SECURITY;
";

#[cfg(feature = "pg-backend")]
const EPISODE_VER: i32 = 2;

#[cfg(feature = "pg-backend")]
const EPISODE_PROMPT: &str = r#"你會讀到一段 Claude Code 對話的逐字稿(使用者的話、AI 的說明,以及 AI 下的〔指令〕與它的簡短〔結果〕)。每則前面有 [日期 時間 角色 #序號]。

任務:抽出這段對話裡的「事件」。一個事件 = 一段「出了事 → 查出真正原因 → 修好(或決定不修)」,或一個定下來的做法/決定,而且換個人接手也學得到東西。

要:踩到的坑、被推翻的誤判、看起來成功其實沒做到、設計取捨與理由、還沒解決的事。
不要:純進度回報、閒聊、純操作步驟、沒有原因的現象。寧缺勿濫,0 條也正常。同一件事講好幾次只算一條,以最後的結論為準。

另外抽「試過沒用的做法」(dead_ends):真的執行過、而且後面的結果或使用者的話證明行不通的做法。
- 只考慮過、評估過、沒有真的執行的,不要寫。
- 指令沒有報錯不等於有效:要有後續驗證或使用者認可,才算有效的 fix。
- 打錯字、引號寫錯這種馬上改好的小失誤不要寫。
- 因為當時的條件才失敗(沒權限、版本舊、主機關機)要在 when 註明。
- 帳密失效也算。逐字稿裡的密碼已換成〔密碼A〕〔密碼B〕這種代號。每一組不能再用的都各寫一條:「不對」是一條,「對但已過期」或「已被換掉」是另一條。instead 寫現在有效的那一組的代號,例如「〔密碼F〕」;代號照抄,不要自己改寫。不要多做解釋。
- seq 填看得出失敗的那一則的序號。沒有就給空陣列,不要硬湊。

安全:絕對不可寫出任何密碼、token、金鑰、PSK 的值,一律寫「密碼由 MIS 保管」。

不要使用任何工具,直接輸出。只輸出 JSON Lines(一行一個 JSON 物件,不要 markdown、不要其他文字):
{"kind":"incident|procedure|decision|pending","topic":"<系統或領域,2~8 字>","title":"<15 字內>","seq_from":<開始的序號>,"seq_to":<結束的序號>,"symptom":"<看到什麼>","root_cause":"<真正原因;沒有就空字串>","fix":"<怎麼修;沒修寫 未修 + 原因>","outcome":"<最後結果:修好了沒、怎麼驗證的>","lesson":"<一句換個專案也適用的教訓>","dead_ends":[{"tried":"<試了什麼>","why":"<為什麼不行>","instead":"<改用什麼;不知道就空字串>","when":"<當時的條件;沒有就空字串>","seq":<序號>}],"identifiers":["IP、主機、PR 編號、錯誤訊息等,最多 8 個"],"evidence":"<原文照抄 30~150 字,可用 ... 省略中間;密碼改成 ***>"}
全部用繁體中文,指令與專有名詞照原樣。"#;

/// Something that was really tried and did not work. `date` (YYYY-MM-DD) is ours, from the row
/// `seq` points at: a failure is only evidence about the day it happened.
#[cfg(feature = "pg-backend")]
#[derive(Debug, Clone, serde::Serialize, Deserialize, Default)]
struct DeadEnd {
    #[serde(default)] tried: String,
    #[serde(default)] why: String,
    #[serde(default)] instead: String,
    #[serde(default)] when: String,
    #[serde(default)] seq: Option<i64>,
    #[serde(default)] date: String,
}

/// Older than this, a dead end is shown as worth trying again.
#[cfg(feature = "pg-backend")]
const DEAD_END_FRESH_DAYS: i64 = 90;

/// Keep what the transcript can back: the failure must point at a row that was in it,
/// and must have happened — the model was seen once listing an option it only weighed.
#[cfg(feature = "pg-backend")]
fn supported_dead_ends(found: Vec<DeadEnd>, dates: &std::collections::HashMap<i64, chrono::NaiveDate>) -> Vec<DeadEnd> {
    const NOT_TRIED: [&str; 6] = ["未執行", "沒有執行", "沒執行", "僅評估", "只評估", "僅考慮"];
    found.into_iter()
        .filter(|d| !d.tried.trim().is_empty() && !d.why.trim().is_empty())
        .filter(|d| !d.tried.starts_with("考慮") && !NOT_TRIED.iter().any(|w| d.why.contains(w) || d.tried.contains(w)))
        .filter_map(|mut d| { d.date = dates.get(&d.seq?)?.to_string(); Some(d) })
        .collect()
}

/// The dead ends of one episode as shown on its card, newest first.
#[cfg(feature = "pg-backend")]
fn dead_end_card(all: &[DeadEnd], today: chrono::NaiveDate) -> String {
    let mut list: Vec<&DeadEnd> = all.iter().collect();
    list.sort_by(|a, b| b.date.cmp(&a.date));
    let clip = |t: &str, n: usize| -> String { t.chars().take(n).collect() };
    list.iter().take(3).map(|d| {
        let old = d.date.parse::<chrono::NaiveDate>().is_ok_and(|x| (today - x).num_days() > DEAD_END_FRESH_DAYS);
        let head = if old { "⏳ 以前沒用,可能已改變" } else { "❌ 別試" };
        let cond = if d.when.trim().is_empty() { String::new() } else { format!(",{}", clip(&d.when, 30)) };
        let instead = if d.instead.trim().is_empty() { String::new() } else { format!(" ✅ 改用:{}", clip(&d.instead, 60)) };
        format!("{head}({}{cond}):{} — {}{instead}", d.date, clip(&d.tried, 60), clip(&d.why, 50))
    }).collect::<Vec<_>>().join(" ")
}

/// The command that prints the password(s) a card tells the reader to use instead.
#[cfg(feature = "pg-backend")]
fn password_command(card: &str, session_id: &str) -> String {
    let re = regex::Regex::new(r"✅ 改用:[^❌⏳]*?〔密碼在 #(\d+)〕").expect("static regex");
    let mut seqs: Vec<&str> = re.captures_iter(card).filter_map(|c| c.get(1)).map(|m| m.as_str()).collect();
    seqs.dedup();
    if seqs.is_empty() { String::new() } else { format!(" 🔑 crs at {session_id} {}", seqs.join(" ")) }
}

/// One extracted episode, as the model returned it.
#[cfg(feature = "pg-backend")]
#[derive(Debug, Deserialize, Default)]
struct EpisodeOut {
    #[serde(default)] kind: String,
    #[serde(default)] topic: String,
    #[serde(default)] title: String,
    #[serde(default)] seq_from: Option<i64>,
    #[serde(default)] seq_to: Option<i64>,
    #[serde(default)] symptom: String,
    #[serde(default)] root_cause: String,
    #[serde(default)] fix: String,
    #[serde(default)] outcome: String,
    #[serde(default)] lesson: String,
    #[serde(default)] dead_ends: Vec<DeadEnd>,
    #[serde(default)] identifiers: Vec<String>,
    #[serde(default)] evidence: String,
}

/// Letters, digits and CJK only. Measured on the first real run (2026-10-27):
/// Claude copies quotes faithfully but turns full-width punctuation into
/// half-width (`（`→`(`, `，`→`,`), and keeps or drops markdown `**` at will —
/// 6 of 17 genuine quotes were scored "missing" by a whitespace-only compare.
/// Words are what prove a quote; punctuation proves nothing.
fn evidence_norm(s: &str) -> String {
    s.chars().filter(|c| c.is_alphanumeric()).flat_map(char::to_lowercase).collect()
}

/// Is the quoted evidence really in the transcript? The model may elide with `...`,
/// `…` or `⋯` and masks secrets with `***`, so the quote is split on those and every
/// piece of 10+ chars must appear. "partial" = some pieces found; "missing" = none.
fn verify_evidence(evidence: &str, source_norm: &str) -> &'static str {
    let pieces: Vec<String> = evidence
        .split("***").flat_map(|p| p.split("...")).flat_map(|p| p.split('…')).flat_map(|p| p.split('⋯'))
        .map(evidence_norm)
        .filter(|p| p.chars().count() >= 10)
        .collect();
    if pieces.is_empty() { return "missing"; }
    let found = pieces.iter().filter(|p| source_norm.contains(p.as_str())).count();
    if found == pieces.len() { "exact" } else if found > 0 { "partial" } else { "missing" }
}

/// Every whole word that contains a known secret. A stored literal is often the core of
/// a longer password (prefix, `!` at the end); masking only the core shows the rest.
fn words_with_secret(text: &str, known: &[String]) -> Vec<String> {
    let part = |c: char| c.is_ascii_graphic() && !"'\"`,:;()<>[]{}|/\\=".contains(c);
    let mut out: Vec<String> = Vec::new();
    for k in known.iter().filter(|k| k.len() >= 6) {
        for (at, _) in text.match_indices(k.as_str()) {
            let start = text[..at].char_indices().rev().take_while(|(_, c)| part(*c)).last().map_or(at, |(i, _)| i);
            let end = at + k.len();
            let stop = text[end..].char_indices().find(|(_, c)| !part(*c)).map_or(text.len(), |(i, _)| end + i);
            let word = text[start..stop].trim_matches('*').trim_end_matches('.');
            let word = if word.contains(k.as_str()) { word } else { k.as_str() };
            if !out.iter().any(|w| w == word) { out.push(word.to_string()); }
        }
    }
    out.sort_by_key(|w| std::cmp::Reverse(w.len()));
    out
}

/// Gives each password in a transcript its own name, so the model can tell the dead one
/// from the live one without seeing either.
#[cfg(feature = "pg-backend")]
struct SecretNames<'a> { known: &'a [String], names: Vec<SecretName> }

/// `seq`/`len` = the shortest row that states the secret: the quickest one to read back.
#[cfg(feature = "pg-backend")]
struct SecretName { secret: String, label: String, seq: i32, len: usize }

#[cfg(feature = "pg-backend")]
impl<'a> SecretNames<'a> {
    fn new(known: &'a [String]) -> Self { Self { known, names: Vec::new() } }

    fn add(&mut self, secret: &str) {
        if secret.len() < 4 || self.names.iter().any(|x| x.secret == secret) { return; }
        let n = self.names.len();
        let id = match u8::try_from(n) { Ok(i) if i < 26 => char::from(b'A' + i).to_string(), _ => n.to_string() };
        self.names.push(SecretName { secret: secret.to_string(), label: format!("〔密碼{id}〕"), seq: 0, len: usize::MAX });
    }

    fn learn(&mut self, seq: i32, text: &str) {
        for w in words_with_secret(text, self.known) { self.add(&w); }
        let pats = [
            r#"sshpass\s+-p\s*['"]?([^\s'"$〔]{4,})"#,
            r#"(?i)(?:password|passwd|pwd|密碼|psk|secret|token|pass)["'*]*\s*[:=：]\s*["'`*]*([^\s,，、。;)）\]」"'`$〔<*{(|]{6,})"#,
            r"[\w.+-]+@[\w-]+\.[\w.-]+\s*(?:/|換成?|改成?|密碼)\s*([!-~]{8,})",
        ];
        for p in pats {
            let re = regex::Regex::new(p).expect("static regex");
            for c in re.captures_iter(text) {
                // `secret: String` is code. Naming that word would rewrite it everywhere.
                if c[1].chars().any(|x| x.is_ascii_digit() || "!@#$%^&".contains(x)) { self.add(&c[1]); }
            }
        }
        for x in &mut self.names {
            if text.len() < x.len && text.contains(x.secret.as_str()) { x.seq = seq; x.len = text.len(); }
        }
    }

    /// A label means nothing outside this transcript, so what is stored is the address of
    /// the row that has the password. Done here, not by the model, which can misquote it.
    fn to_address(&self, text: &str) -> String {
        self.names.iter().fold(text.to_string(), |t, x| t.replace(x.label.as_str(), &format!("〔密碼在 #{}〕", x.seq)))
    }

    /// Call after `learn` has seen the whole text, or an early mention stays readable.
    fn apply(&self, text: &str) -> String {
        let mut names: Vec<&SecretName> = self.names.iter().filter(|x| x.secret.len() >= 6).collect();
        names.sort_by_key(|x| std::cmp::Reverse(x.secret.len()));
        names.iter().fold(text.to_string(), |t, x| t.replace(x.secret.as_str(), &x.label))
    }
}

/// One stored row as the extractor reads it. Commands and results are cut to what shows
/// whether they worked; whole outputs would be most of the transcript.
#[cfg(feature = "pg-backend")]
fn episode_line(content: &str) -> Option<String> {
    let clip = |t: &str, n: usize| -> String { t.chars().take(n).collect() };
    if let Some(rest) = content.strip_prefix("[TOOL_USE ") {
        let (tool, input) = rest.split_once("] input=")?;
        if !(["Bash", "Edit", "Write", "WebFetch"].contains(&tool) || tool.starts_with("mcp")) { return None; }
        let v: Value = serde_json::from_str(input).unwrap_or(Value::Null);
        let get = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or("");
        let what = [get("command"), get("file_path"), input].into_iter().find(|t| !t.is_empty()).unwrap_or("");
        return Some(format!("〔指令 {tool}〕{}|{}", get("description"), clip(what, 320)));
    }
    if let Some(rest) = content.strip_prefix("[TOOL_RESULT]") {
        let body = rest.trim();
        let n = body.chars().count();
        if n == 0 { return None; }
        let short = if n <= 520 { body.to_string() } else {
            format!("{} … {}", clip(body, 200), body.chars().skip(n - 300).collect::<String>())
        };
        return Some(format!("〔結果〕{short}"));
    }
    Some(clip(content, 2500))
}

/// Mask secrets before anything is written. `known` = literal secrets this machine
/// knows (CRS_PG_PASSWORD plus lines of ~/.config/crs/secret-literals.txt). Patterns
/// catch common token shapes. Returns (masked text, whether anything was masked).
fn redact_secrets(text: &str, known: &[String]) -> (String, bool) {
    let mut out = text.to_string();
    let mut hit = false;
    for w in words_with_secret(text, known) { out = out.replace(&w, "***"); hit = true; }
    let pats = [
        r"ghp_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}", r"sk-[A-Za-z0-9_-]{20,}",
        r"xox[abpr]-[A-Za-z0-9-]{10,}", r"AKIA[0-9A-Z]{16}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"\b[A-Fa-f0-9]{32,}\b",
        r"(?i)((?:password|passwd|pwd|密碼|psk|secret|token)\s*[:=：]\s*)[^\s,，。)）\]」〔]{4,}",
    ];
    for p in pats {
        let re = regex::Regex::new(p).expect("static regex");
        let masked = re.replace_all(&out, |c: &regex::Captures| {
            match c.get(1) { Some(prefix) => format!("{}***", prefix.as_str()), None => "***".to_string() }
        });
        if masked != out { hit = true; out = masked.into_owned(); }
    }
    (out, hit)
}

/// Does a stored card still look like it shows a password? A second opinion on
/// `redact_secrets` with a different rule (a password word followed closely by a string
/// that mixes letters with digits), so it can catch what the masking missed.
#[cfg(feature = "pg-backend")]
fn looks_like_leak(text: &str, known: &[String]) -> bool {
    if !words_with_secret(text, known).is_empty() { return true; }
    static DOC: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    static RE: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
    let re = RE.get_or_init(|| regex::Regex::new(
        r"(?i)(?:密碼|口令|password|passwd|\bpwd\b)[^\n\x21-\x7e]{0,12}[ :=：`'\x22]{0,4}([\x21-\x7e]{8,40})").expect("static regex"));
    re.captures_iter(text).any(|c| {
        let w = c[1].trim_matches(|ch: char| "`'\"()[]{}<>,.;:".contains(ch));
        w.len() >= 8
            && w.chars().any(|ch| ch.is_ascii_digit())
            && w.chars().any(|ch| ch.is_ascii_alphabetic())
            // Paths, addresses, code and the masks themselves are not passwords.
            && !w.contains("***") && !w.contains(['/', '\\', '(', '=', '<', '$', '{'])
            && !w.contains("..") && !w.contains("::")
            // Document numbers (AUTH-003) and file names (R0123A45678.json) neither.
            && !DOC.get_or_init(|| regex::Regex::new(r"^(?:[A-Z]{2,6}-\d{2,6}|.*\.[a-z]{2,5})$").expect("static regex")).is_match(w)
    })
}

/// Which cards to show: close enough, not shown before, nearest first. The key is the title
/// line, because two events of one conversation can start at the same message.
#[cfg(feature = "pg-backend")]
fn fresh_close_cards(rows: Vec<PgRow>, max: f64, limit: usize, seen: &std::collections::HashSet<String>) -> Vec<(String, PgRow)> {
    rows.into_iter()
        // An older daemon answers an unknown mode with ordinary messages.
        .filter(|r| r.content.starts_with("🧭 [事件]") && r.score.is_some_and(|d| d <= max))
        .map(|r| (format!("{}|{}", r.session_id, r.content.split(" — ").next().unwrap_or("")), r))
        .filter(|(k, _)| !seen.contains(k))
        .take(limit)
        .collect()
}

#[cfg(feature = "pg-backend")]
fn cmd_card_near(text: &str, max: f64, limit: usize, seen_file: Option<&Path>) -> Result<()> {
    let seen: std::collections::HashSet<String> = seen_file.and_then(|p| fs::read_to_string(p).ok())
        .map(|s| s.lines().map(String::from).collect()).unwrap_or_default();
    let emb = embed_pg_query(&http_client()?, text)?;
    let pool = limit * 4;
    let rows = match try_daemon("cards", text, Some(&emb), None, pool, false, (None, None)) {
        Some((rows, _)) => rows,
        None => pg_episode_leg(&mut pg_connect()?, &emb, "", None, pool)?,
    };
    let show = fresh_close_cards(rows, max, limit, &seen);
    for (_, r) in &show { println!("[episode] {}", fmt_pg_row(r, 700)); }
    if let (Some(p), false) = (seen_file, show.is_empty()) {
        use std::io::Write as _;
        let mut f = fs::OpenOptions::new().create(true).append(true).open(p)?;
        for (k, _) in &show { writeln!(f, "{k}")?; }
    }
    Ok(())
}

/// `crs episode-check`: counts only, never the text. Exit code 3 when a card looks like it
/// still shows a password, so a scheduler can stop itself.
#[cfg(feature = "pg-backend")]
fn cmd_episode_check(hours: i64) -> Result<()> {
    let known = episode_known_secrets();
    let mut pg = pg_connect()?;
    let rows = pg.query(
        "SELECT id, coalesce(verified,''), summary_embedding IS NOT NULL,
                concat_ws(E'\\n', title, symptom, root_cause, fix, outcome, lesson, evidence, topic,
                          array_to_string(identifiers, E'\\n'), dead_ends::text)
         FROM msg_episode WHERE created > now() - make_interval(hours => $1::int) ORDER BY id", &[&(hours as i32)])?;
    let exact = rows.iter().filter(|r| r.get::<_, String>(1) == "exact").count();
    let embedded = rows.iter().filter(|r| r.get::<_, bool>(2)).count();
    let leaks: Vec<i64> = rows.iter().filter(|r| looks_like_leak(&r.get::<_, String>(3), &known)).map(|r| r.get(0)).collect();
    println!("cards={} exact={exact} embedded={embedded} suspicious={}", rows.len(), leaks.len());
    if !leaks.is_empty() {
        println!("suspicious card ids: {}", leaks.iter().map(i64::to_string).collect::<Vec<_>>().join(","));
        std::process::exit(3);
    }
    Ok(())
}

/// Pull JSON objects out of the model's reply, tolerating fences or stray prose.
#[cfg(feature = "pg-backend")]
fn parse_episode_lines(reply: &str) -> Vec<EpisodeOut> {
    reply.lines()
        .map(str::trim)
        .filter(|l| l.starts_with('{') && l.ends_with('}'))
        .filter_map(|l| serde_json::from_str::<EpisodeOut>(l).ok())
        .filter(|e| !e.title.trim().is_empty())
        .collect()
}

#[cfg(feature = "pg-backend")]
fn episode_known_secrets() -> Vec<String> {
    let mut v: Vec<String> = Vec::new();
    if let Ok(p) = std::env::var("CRS_PG_PASSWORD") { v.push(p); }
    if let Some(home) = dirs_home() {
        if let Ok(s) = fs::read_to_string(home.join(".config/crs/secret-literals.txt")) {
            v.extend(s.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#')).map(String::from));
        }
    }
    v
}

#[cfg(feature = "pg-backend")]
fn dirs_home() -> Option<std::path::PathBuf> { std::env::var_os("HOME").map(std::path::PathBuf::from) }

/// Run `claude -p` on one transcript chunk. No tools, no hooks of the user's, no
/// session file written (or the archive would ingest the extraction as a new
/// conversation and the next night would extract episodes from it).
#[cfg(feature = "pg-backend")]
fn run_claude_episode(transcript: &str, model: &str, timeout_s: u64) -> Result<(String, u64)> {
    use std::io::Write as _;
    use std::process::{Command, Stdio};
    let dir = std::env::temp_dir().join(format!("crs-episode-{}", std::process::id()));
    fs::create_dir_all(&dir)?;
    let claude = std::env::var("CRS_CLAUDE_BIN").unwrap_or_else(|_| "claude".into());
    let mut child = Command::new(claude)
        .current_dir(&dir)
        .args(["-p", "--output-format", "json", "--model", model, "--no-session-persistence",
               "--setting-sources", "project",
               "--disallowedTools", "Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebFetch", "WebSearch", "Task", "Agent"])
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped())
        .spawn().context("spawn claude")?;
    let mut stdin = child.stdin.take().ok_or_else(|| anyhow!("no stdin"))?;
    let input = format!("{EPISODE_PROMPT}\n\n===== 逐字稿 =====\n{transcript}");
    let writer = std::thread::spawn(move || { let _ = stdin.write_all(input.as_bytes()); });
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(timeout_s);
    loop {
        if child.try_wait()?.is_some() { break; }
        if std::time::Instant::now() > deadline {
            let _ = child.kill();
            let _ = child.wait();
            bail!("claude timed out after {timeout_s}s");
        }
        std::thread::sleep(std::time::Duration::from_millis(500));
    }
    let _ = writer.join();
    let out = child.wait_with_output()?;
    let _ = fs::remove_dir_all(&dir);
    let stdout = String::from_utf8_lossy(&out.stdout).to_string();
    let v: Value = serde_json::from_str(stdout.trim())
        .map_err(|e| anyhow!("claude output not JSON ({e}); stderr: {}", String::from_utf8_lossy(&out.stderr).chars().take(300).collect::<String>()))?;
    // Auth failures have been seen to exit 0 (see aaf-agent-flow memory): trust is_error, not the exit code.
    if v.get("is_error").and_then(Value::as_bool).unwrap_or(false) {
        bail!("claude reported error: {}", v.get("result").and_then(Value::as_str).unwrap_or("").chars().take(300).collect::<String>());
    }
    let text = v.get("result").and_then(Value::as_str).unwrap_or("").to_string();
    let out_tok = v.pointer("/usage/output_tokens").and_then(Value::as_u64).unwrap_or(0);
    Ok((text, out_tok))
}

#[cfg(feature = "pg-backend")]
fn cmd_episode_init() -> Result<()> {
    let mut pg = pg_connect()?;
    pg.batch_execute(MSG_EPISODE_DDL)?;
    for t in ["msg_episode", "episode_state"] {
        let exists: bool = pg.query_one(
            "SELECT EXISTS(SELECT 1 FROM pg_policies WHERE tablename=$1 AND policyname='rbac_hier')",
            &[&t])?.get(0);
        if !exists {
            pg.batch_execute(&format!(
                "CREATE POLICY rbac_hier ON {t} USING (pg_has_role(current_user, owner, 'USAGE')) WITH CHECK (owner = current_user)"))?;
        }
    }
    Ok(())
}

/// Print stored rows by address: the way back from a card to what was really said.
#[cfg(feature = "pg-backend")]
fn cmd_at(session: &str, seqs: &[i32]) -> Result<()> {
    let mut pg = pg_connect()?;
    let rows = if seqs.is_empty() {
        let id: i64 = session.parse().context("give a row id, or a session id and row numbers")?;
        pg.query("SELECT seq, ts, role, content FROM msg WHERE id = $1", &[&id])?
    } else {
        pg.query("SELECT seq, ts, role, content FROM msg WHERE session_id = $1 AND seq = ANY($2) ORDER BY seq",
                 &[&session, &seqs])?
    };
    if rows.is_empty() { bail!("no such row: {session} {seqs:?}"); }
    for r in &rows {
        let ts: Option<chrono::DateTime<Utc>> = r.get(1);
        println!("#{} {} {}\n{}\n", r.get::<_, i32>(0), ts.map(|t| t.to_rfc3339()).unwrap_or_default(),
                 r.get::<_, String>(2), r.get::<_, String>(3));
    }
    Ok(())
}

/// Find quiet sessions with new content, extract episodes with Claude, verify,
/// redact, embed, store. Resumable per session via episode_state.seq_done.
#[cfg(feature = "pg-backend")]
#[allow(clippy::too_many_arguments)]
fn cmd_episode_missing(max_sessions: usize, days: i64, idle_hours: i64, only_session: Option<String>,
                       project_prefix: Option<String>, dry_run: bool) -> Result<()> {
    cmd_episode_init()?;
    let model = std::env::var("CRS_EPISODE_MODEL").unwrap_or_else(|_| "sonnet".into());
    let max_out: u64 = std::env::var("CRS_EPISODE_MAX_OUTPUT").ok().and_then(|s| s.parse().ok()).unwrap_or(200_000);
    let timeout_s: u64 = std::env::var("CRS_EPISODE_TIMEOUT").ok().and_then(|s| s.parse().ok()).unwrap_or(900);
    const CHUNK_CHARS: usize = 250_000;
    let known = episode_known_secrets();
    let http = http_client()?;
    let mut pg = pg_connect()?;

    let prefixes: Vec<String> = project_prefix.as_deref().unwrap_or("")
        .split(',').map(str::trim).filter(|s| !s.is_empty()).map(|s| format!("{s}%")).collect();
    let sessions: Vec<(String, String, i32)> = if let Some(s) = &only_session {
        pg.query("SELECT session_id, max(project), coalesce((SELECT seq_done FROM episode_state e WHERE e.session_id=$1), -1)
                  FROM msg WHERE session_id = $1 GROUP BY session_id", &[s])?
            .iter().map(|r| (r.get(0), r.get(1), r.get(2))).collect()
    } else {
        pg.query(
            "SELECT m.session_id, max(m.project), coalesce(max(e.seq_done), -1)
             FROM msg m LEFT JOIN episode_state e ON e.session_id = m.session_id
             WHERE m.role IN ('user','assistant')
               AND (cardinality($3::text[]) = 0 OR m.project LIKE ANY($3))
             GROUP BY m.session_id
             HAVING max(m.ts) > now() - make_interval(days => $1::int)
                AND max(m.ts) < now() - make_interval(hours => $2::int)
                AND max(m.seq) > coalesce(max(e.seq_done), -1)
             ORDER BY max(m.ts) DESC LIMIT $4",
            &[&(days as i32), &(idle_hours as i32), &prefixes, &(max_sessions as i64)])?
            .iter().map(|r| (r.get(0), r.get(1), r.get(2))).collect()
    };
    println!("episode-missing: {} session(s) to process (model={model}, max_output={max_out})", sessions.len());

    let (mut total_out, mut total_eps, mut total_redacted, mut total_dead) = (0u64, 0usize, 0usize, 0usize);
    let mut verified_count: std::collections::BTreeMap<&str, usize> = Default::default();
    'sessions: for (sid, project, seq_done) in sessions {
        let rows = pg.query(
            "SELECT seq, ts, role, content FROM msg
             WHERE session_id = $1 AND seq > $2 AND role IN ('user','assistant')
               AND content !~ '^(Another Claude session sent a message|<task-notification|\\[Request interrupted|This session is being continued|<local-command|<command-name)'
             ORDER BY seq", &[&sid, &seq_done])?;
        let max_seq: i32 = pg.query_one("SELECT coalesce(max(seq), $2) FROM msg WHERE session_id=$1", &[&sid, &seq_done])?.get(0);
        if rows.is_empty() {
            if !dry_run {
                pg.execute("INSERT INTO episode_state(session_id, seq_done) VALUES ($1,$2)
                            ON CONFLICT (session_id) DO UPDATE SET seq_done=EXCLUDED.seq_done, updated=now()", &[&sid, &max_seq])?;
            }
            continue;
        }
        // Build transcript chunks; each chunk carries the last seq it covers so
        // progress is saved per chunk (a kill loses at most one chunk).
        let mut chunks: Vec<(String, i32)> = Vec::new();
        let mut cur = String::new();
        let mut cur_last = seq_done;
        let mut names = SecretNames::new(&known);
        let mut dates: std::collections::HashMap<i64, chrono::NaiveDate> = Default::default();
        for r in &rows {
            let seq: i32 = r.get(0);
            let ts: Option<chrono::DateTime<Utc>> = r.get(1);
            let role: String = r.get(2);
            let content: String = r.get(3);
            let local = ts.map(|t| t.with_timezone(&chrono::FixedOffset::east_opt(8 * 3600).unwrap()));
            let when = local.map(|t| t.format("%m-%d %H:%M").to_string()).unwrap_or_default();
            // Learn from the full text: a cut can end in the middle of a password.
            names.learn(seq, &content);
            let Some(body) = episode_line(&names.apply(&content)) else { continue };
            if let Some(t) = local { dates.insert(i64::from(seq), t.date_naive()); }
            let line = format!("[{when} {role} #{seq}] {body}\n\n");
            if cur.len() + line.len() > CHUNK_CHARS && !cur.is_empty() {
                chunks.push((std::mem::take(&mut cur), cur_last));
            }
            cur.push_str(&line);
            cur_last = seq;
        }
        if !cur.is_empty() { chunks.push((cur, cur_last)); }
        // Again over the finished text: a password first recognised late was in clear before.
        for (text, _) in &mut chunks { *text = names.apply(text); }

        for (i, (chunk, last_seq)) in chunks.iter().enumerate() {
            if total_out >= max_out {
                println!("  output budget reached ({total_out} ≥ {max_out}); stopping, resumes next run");
                break 'sessions;
            }
            if dry_run {
                println!("  [dry-run] {} chunk {}/{}: {} chars, seq ≤ {}", &sid[..sid.len().min(8)], i + 1, chunks.len(), chunk.len(), last_seq);
                continue;
            }
            let (reply, out_tok) = match run_claude_episode(chunk, &model, timeout_s) {
                Ok(v) => v,
                Err(e) => { eprintln!("  !! {} chunk {}: {e}", &sid[..sid.len().min(8)], i + 1); continue 'sessions; }
            };
            total_out += out_tok;
            let source_norm = evidence_norm(chunk);
            let eps = parse_episode_lines(&reply);
            let mut stored = 0usize;
            for ep in eps {
                let v = verify_evidence(&ep.evidence, &source_norm);
                let mut fields = [ep.title, ep.symptom, ep.root_cause, ep.fix, ep.outcome, ep.lesson, ep.evidence, ep.topic];
                let mut red = false;
                for f in fields.iter_mut() { let (m, h) = redact_secrets(&names.to_address(&pg_text(f)), &known); *f = m; red |= h; }
                let ids: Vec<String> = ep.identifiers.iter().map(|x| redact_secrets(&names.to_address(&pg_text(x)), &known).0).take(8).collect();
                let mut dead = supported_dead_ends(ep.dead_ends, &dates);
                for d in &mut dead {
                    for f in [&mut d.tried, &mut d.why, &mut d.instead, &mut d.when] {
                        let (m, h) = redact_secrets(&names.to_address(&pg_text(f)), &known); *f = m; red |= h;
                    }
                }
                if red { total_redacted += 1; }
                total_dead += dead.len();
                let tried = dead.iter().map(|d| d.tried.as_str()).collect::<Vec<_>>().join("\n");
                let dead_json = serde_json::to_string(&dead)?;
                let [title, symptom, root_cause, fix, outcome, lesson, evidence, topic] = fields;
                let emb_text = format!("{title}\n{symptom}\n{root_cause}\n{fix}\n{lesson}\n{tried}");
                let emb = embed_text(&http, &emb_text.chars().take(4000).collect::<String>()).ok().map(|e| vec_literal(&e));
                let (sf, st) = (ep.seq_from.map(|x| x as i32), ep.seq_to.map(|x| x as i32));
                let ts_range = pg.query_opt(
                    "SELECT min(ts), max(ts) FROM msg WHERE session_id=$1 AND seq BETWEEN coalesce($2, -1) AND coalesce($3, 2147483647)",
                    &[&sid, &sf, &st])?;
                let (tf, tt): (Option<chrono::DateTime<Utc>>, Option<chrono::DateTime<Utc>>) =
                    ts_range.map(|r| (r.get(0), r.get(1))).unwrap_or((None, None));
                let emb_sql = emb.map(|l| format!("'{l}'::vector")).unwrap_or_else(|| "NULL".into());
                pg.execute(&format!(
                    "INSERT INTO msg_episode(session_id, project, seq_from, seq_to, ts_from, ts_to, kind, topic, title,
                        symptom, root_cause, fix, outcome, lesson, identifiers, evidence, verified, model, ver, dead_ends, summary_embedding)
                     VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20::text::jsonb,{emb_sql})"),
                    &[&sid, &project, &sf, &st, &tf, &tt, &ep.kind, &topic, &title, &symptom, &root_cause, &fix,
                      &outcome, &lesson, &ids, &evidence, &v, &model, &EPISODE_VER, &dead_json])?;
                *verified_count.entry(v).or_default() += 1;
                stored += 1;
            }
            total_eps += stored;
            let done = if i + 1 == chunks.len() { max_seq } else { *last_seq };
            pg.execute("INSERT INTO episode_state(session_id, seq_done, episodes) VALUES ($1,$2,$3)
                        ON CONFLICT (session_id) DO UPDATE SET seq_done=EXCLUDED.seq_done,
                          episodes=episode_state.episodes+EXCLUDED.episodes, updated=now()",
                       &[&sid, &done, &(stored as i32)])?;
            println!("  {} chunk {}/{}: {} episode(s), {} output tokens",
                     &sid[..sid.len().min(8)], i + 1, chunks.len(), stored, out_tok);
        }
    }
    println!("done. {total_eps} episode(s) stored, {total_dead} dead end(s), verified={verified_count:?}, redacted={total_redacted}, output_tokens={total_out}");
    Ok(())
}

/// osearch leg 4: episodes, by meaning (KNN) and by words (FTS), each mapped to the
/// message where the episode starts so RRF can fuse it with the other legs by msg id.
/// The row's content is replaced by an episode card — that is what the reader sees.
#[cfg(feature = "pg-backend")]
fn pg_episode_leg(client: &mut postgres::Client, emb: &[f32], query: &str,
                  project: Option<&str>, limit: usize) -> Result<Vec<PgRow>> {
    let lit = vec_literal(emb);
    let proj_like: Option<String> = project.map(|p| format!("%{}%", p));
    let sql = format!(
        "WITH k AS (
            SELECT id, summary_embedding <=> '{lit}'::vector AS dist FROM msg_episode
            WHERE summary_embedding IS NOT NULL ORDER BY summary_embedding <=> '{lit}'::vector LIMIT $2),
         f AS (
            SELECT id, 1.0 - ts_rank(summary_tsv, plainto_tsquery('simple', $3)) AS dist FROM msg_episode
            WHERE summary_tsv @@ plainto_tsquery('simple', $3) LIMIT $2),
         u AS (SELECT id, min(dist) AS dist FROM (SELECT * FROM k UNION ALL SELECT * FROM f) x GROUP BY id)
         SELECT m.id, m.ts, m.project, m.session_id, m.role, m.tool_name,
                '🧭 [事件] ' || e.title || ' — 真因:' || coalesce(nullif(e.root_cause,''),'?') ||
                ' / 修法:' || coalesce(nullif(e.fix,''),'?') AS card, u.dist,
                ' / 結局:' || coalesce(nullif(e.outcome,''),'?') || ' / 教訓:' || coalesce(e.lesson,''),
                e.dead_ends::text
         FROM u JOIN msg_episode e ON e.id = u.id
         JOIN LATERAL (SELECT * FROM msg mm WHERE mm.session_id = e.session_id
                         AND mm.seq >= coalesce(e.seq_from, 0) ORDER BY mm.seq LIMIT 1) m ON true
         WHERE ($1::text IS NULL OR e.project LIKE $1)
         ORDER BY u.dist LIMIT $2");
    let rows = client.query(&sql, &[&proj_like, &(limit as i64), &query])?;
    let today = Utc::now().date_naive();
    Ok(rows.iter().map(|r| {
        let (card, rest): (String, String) = (r.get(6), r.get(8));
        let dead: Vec<DeadEnd> = serde_json::from_str(r.get(9)).unwrap_or_default();
        // Before the ending: the reader sees only the first part of a row.
        let dead = if dead.is_empty() { String::new() } else { format!(" / {}", dead_end_card(&dead, today)) };
        let session_id: String = r.get(3);
        let key = password_command(&dead, &session_id);
        PgRow {
            id: r.get(0), ts: r.get(1), project: r.get(2), session_id,
            role: r.get(4), tool_name: r.get(5), content: format!("{card}{dead}{key}{rest}"), score: r.get(7),
        }
    }).collect())
}

#[cfg(test)]
mod episode_tests {
    use super::*;

    #[test]
    fn evidence_exact_partial_missing() {
        let src = evidence_norm("前一天才修好 LibreNMS 容器,圖表又歸零了。真正原因是 RRD 欄位名稱被改成 top。");
        assert_eq!(verify_evidence("前一天才修好 LibreNMS 容器,圖表又歸零了", &src), "exact");
        assert_eq!(verify_evidence("前一天才修好 LibreNMS 容器 ... 真正原因是 RRD 欄位名稱", &src), "exact");
        assert_eq!(verify_evidence("前一天才修好 LibreNMS 容器 ... 這句話原文沒有出現過喔", &src), "partial");
        assert_eq!(verify_evidence("這整句都是模型自己編出來的內容", &src), "missing");
        assert_eq!(verify_evidence("短", &src), "missing", "too short to prove anything");
    }

    #[test]
    fn evidence_ignores_markdown_and_spaces() {
        let src = evidence_norm("| 項目 | **狀態** |\n| WiFi | `已調成 5G` |");
        assert_eq!(verify_evidence("WiFi 已調成 5G 項目 狀態", &src), "missing", "order matters");
        assert_eq!(verify_evidence("項目狀態WiFi已調成5G", &src), "exact");
    }

    #[test]
    fn evidence_survives_full_to_half_width_punctuation() {
        let src = evidence_norm("反查 `10.0.0.x` 的 PTR 是**不存在的記錄**（內網 IP 沒有 PTR），所以 HiNet DNS 不會回應");
        assert_eq!(verify_evidence("反查 10.0.0.x 的 PTR 是不存在的記錄(內網 IP 沒有 PTR),所以 HiNet DNS 不會回應", &src), "exact");
    }

    #[test]
    fn close_cards_are_shown_once_and_only_cards() {
        let row = |sid: &str, c: &str, d: f64| PgRow { id: Some(1), ts: None, project: "p".into(), session_id: sid.into(),
            role: "user".into(), tool_name: None, content: c.into(), score: Some(d) };
        let rows = || vec![row("s1", "plain message", 0.1), row("s1", "🧭 [事件] A — 真因:x", 0.2),
                           row("s1", "🧭 [事件] B — 真因:y", 0.3), row("s2", "🧭 [事件] C — 真因:z", 0.5)];
        let first = fresh_close_cards(rows(), 0.33, 2, &Default::default());
        assert_eq!(first.iter().map(|(k, _)| k.as_str()).collect::<Vec<_>>(), ["s1|🧭 [事件] A", "s1|🧭 [事件] B"]);
        let seen = [first[0].0.clone()].into_iter().collect();
        assert_eq!(fresh_close_cards(rows(), 0.33, 2, &seen).len(), 1);
    }

    #[test]
    fn leak_check_flags_passwords_and_not_paths_or_masks() {
        for bad in ["密碼是 zz-Hidden99", "password: other-one1", "新密碼 `Abcd12345`", "密碼改成Qwer98765"] {
            assert!(looks_like_leak(bad, &[]), "{bad}");
        }
        for ok in ["密碼: ***", "密碼放在 ~/.config/crs/env.sh2", "密碼在 crs at 12ab34cd 99", "密碼過期要重設",
                   "password policy", "共 12345678 筆",
                   "無密碼 AUTH-003", "密碼 R0123A45678.json"] {
            assert!(!looks_like_leak(ok, &[]), "{ok}");
        }
        assert!(looks_like_leak("登入用 plainword 就好", &["plainword".to_string()]));
    }

    #[test]
    fn secrets_are_masked() {
        let known = vec!["Hunter2Secret".to_string()];
        let (t, h) = redact_secrets("ssh 用 Hunter2Secret 登入", &known);
        assert!(h && !t.contains("Hunter2Secret"), "{t}");
        let (t, h) = redact_secrets("token: ghp_abcdefghijklmnopqrstuvwxyz0123", &[]);
        assert!(h && !t.contains("ghp_abcdef"), "{t}");
        let (t, h) = redact_secrets("密碼:abc12345 之後要改", &[]);
        assert!(h && t.contains("密碼:***") && !t.contains("abc12345"), "{t}");
        let (t, h) = redact_secrets("key 0123456789abcdef0123456789abcdef end", &[]);
        assert!(h && !t.contains("0123456789abcdef0123"), "{t}");
    }

    #[test]
    fn the_whole_password_is_masked_not_its_core() {
        let known = vec!["Core12345".to_string()];
        let (t, _) = redact_secrets("改成 XyCore12345!,再用 **PreCore12345** 登入;Core12345。", &known);
        assert_eq!(t, "改成 ***,再用 ******* 登入;***。");
        assert!(!t.contains("Xy") && !t.contains("Pre") && !t.contains('!'), "{t}");
    }

    #[cfg(feature = "pg-backend")]
    #[test]
    fn each_password_gets_its_own_name_even_before_it_is_recognised() {
        let known = vec!["Core12345".to_string()];
        let text = "先試 zz-Hidden99 登入\na@b.com / OldCore12345x\na@b.com 換 zz-Hidden99\npassword: other-one1";
        let mut n = SecretNames::new(&known);
        n.learn(1, text);
        n.learn(2, "struct Login { secret: String, token: std::string::String }");
        let t = n.apply(text);
        assert!(!t.contains("Core12345") && !t.contains("Hidden99") && !t.contains("Old") && !t.contains("other-one1"), "{t}");
        let names: std::collections::HashSet<_> = n.names.iter().map(|x| x.label.clone()).collect();
        assert_eq!(names.len(), 3, "{t}");
    }

    #[cfg(feature = "pg-backend")]
    #[test]
    fn excerpt_shows_the_part_that_answers() {
        let filler = "先看一下目前的狀況,再決定下一步怎麼做。".repeat(60);
        let doc = format!("今天的進度\n{filler}\n這台電腦的網卡號碼 MAC 是 aa:bb:cc:dd:ee:ff,已經鎖住。\n{filler}");
        let (t, cut) = best_excerpt(&doc, "那台電腦的網卡號碼 MAC 是多少", 200);
        assert!(cut && t.contains("aa:bb:cc:dd:ee:ff") && t.starts_with("今天的進度"), "{t}");
        assert!(t.chars().count() < 260, "{}", t.chars().count());
        // Named at the top, value further down: both are shown.
        let two = format!("訊息通知用的 Chrome 埠號 9334\n{filler}\n坑:Host 標頭要帶 port 否則連不上\n{filler}");
        let t = best_excerpt(&two, "訊息通知用的 Chrome port", 200).0;
        assert!(t.contains("9334") && t.contains("要帶 port"), "{t}");
        // Nothing in common: the opening, as before. Short text: all of it, unmarked.
        assert!(best_excerpt(&doc, "zzqq", 200).0.starts_with("今天的進度 先看"));
        assert_eq!(best_excerpt("短短\n一句", "一句", 200), ("短短 一句".to_string(), false));
        // Characters whose lower case is longer must not shift positions.
        let odd = format!("{}{}密碼在這裡{}", "İ".repeat(300), "x ".repeat(100), "y ".repeat(300));
        assert!(best_excerpt(&odd, "密碼", 200).0.contains("密碼在這裡"));
        assert!(!best_excerpt("", "密碼", 200).1);
    }

    #[cfg(feature = "pg-backend")]
    #[test]
    fn a_card_carries_the_command_that_finds_the_password() {
        let known = vec!["Core12345".to_string()];
        let mut n = SecretNames::new(&known);
        n.learn(10, &format!("{} OldCore12345 不對", "很長的輸出 ".repeat(50)));
        n.learn(20, "a@b.com 換 NewCore12345!");
        n.learn(30, &format!("{} NewCore12345! 登入成功", "很長的輸出 ".repeat(50)));
        let label = n.names.iter().find(|x| x.secret == "NewCore12345!").unwrap().label.clone();
        let instead = n.to_address(&label);
        assert_eq!(instead, "〔密碼在 #20〕", "the short row that states it, not the long output");
        let d = DeadEnd { tried: "用〔密碼在 #10〕登入".into(), why: "已過期".into(), instead, date: "2026-12-30".into(), ..Default::default() };
        let card = dead_end_card(&[d], chrono::NaiveDate::from_ymd_opt(2026, 12, 31).unwrap());
        assert_eq!(password_command(&card, "abc-1"), " 🔑 crs at abc-1 20", "{card}");
        assert_eq!(password_command("❌ 別試(2026-12-30):找 msi — 沒有 ✅ 改用:msixbundle", "abc-1"), "");
    }

    #[cfg(feature = "pg-backend")]
    #[test]
    fn only_things_that_were_really_tried_are_kept() {
        let day = chrono::NaiveDate::from_ymd_opt(2026, 12, 30).unwrap();
        let dates = std::collections::HashMap::from([(7, day)]);
        let d = |tried: &str, why: &str, seq| DeadEnd { tried: tried.into(), why: why.into(), seq, ..Default::default() };
        let kept = supported_dead_ends(vec![
            d("用 301 轉址", "POST 變成 GET", Some(7)),
            d("考慮用安全模式清毒", "可能連不上", Some(7)),
            d("用安全模式清毒", "僅評估未執行", Some(7)),
            d("編造的", "沒有這一則", Some(99)),
            d("沒有序號", "不知道哪裡", None),
        ], &dates);
        assert_eq!(kept.len(), 1);
        assert_eq!(kept[0].date, "2026-12-30");
    }

    #[cfg(feature = "pg-backend")]
    #[test]
    fn an_old_failure_is_shown_as_worth_another_try() {
        let de = |date: &str| DeadEnd { tried: "找 msi".into(), why: "沒有".into(), instead: "msixbundle".into(), date: date.into(), ..Default::default() };
        let today = chrono::NaiveDate::from_ymd_opt(2026, 12, 31).unwrap();
        assert!(dead_end_card(&[de("2026-12-30")], today).starts_with("❌ 別試(2026-12-30):找 msi — 沒有 ✅ 改用:msixbundle"));
        assert!(dead_end_card(&[de("2026-06-01")], today).starts_with("⏳ 以前沒用,可能已改變(2026-06-01)"));
        assert!(dead_end_card(&[de("2026-06-01"), de("2026-12-30")], today).starts_with("❌"), "newest first");
    }

    #[cfg(feature = "pg-backend")]
    #[test]
    fn commands_and_results_reach_the_extractor_short() {
        let cmd = format!(r#"[TOOL_USE Bash] input={{"command":"{}","description":"查"}}"#, "x".repeat(5000));
        let t = episode_line(&cmd).unwrap();
        assert!(t.starts_with("〔指令 Bash〕查|xxx") && t.chars().count() < 400);
        let t = episode_line(&format!("[TOOL_RESULT] \n{}Exit code 1", "y".repeat(5000))).unwrap();
        assert!(t.ends_with("Exit code 1") && t.chars().count() < 600);
        assert!(episode_line("[TOOL_USE Read] input={}").is_none());
    }

    #[test]
    fn harmless_text_is_untouched() {
        let s = "密碼由 MIS 保管;內網 DNS 回應 4 ms;PR #749 已合";
        let (t, h) = redact_secrets(s, &["abc".to_string()]);
        assert!(!h, "masked something harmless: {t}");
        assert_eq!(t, s);
    }

    #[test]
    #[cfg(feature = "pg-backend")]
    fn parses_jsonl_with_noise() {
        let reply = "好的,以下是結果:\n```json\n{\"kind\":\"incident\",\"title\":\"精練塞車\",\"seq_from\":3}\n{bad json}\n{\"title\":\"\"}\n```";
        let v = parse_episode_lines(reply);
        assert_eq!(v.len(), 1);
        assert_eq!(v[0].title, "精練塞車");
        assert_eq!(v[0].seq_from, Some(3));
    }
}

// ─────────────────────────── main ───────────────────────────

fn main() -> Result<()> {
    let cli = Cli::parse();
    match cli.cmd {
        // Score what this build just ingested, for the same reason embedding runs
        // inside build: a row enriched only by a command someone has to remember
        // is a row that stays unenriched. New rows carry importance NULL, so
        // without this the feature decays into "whatever was true the last time
        // the backfill was run by hand". Hooked at the dispatch layer rather than
        // inside cmd_build because there are four build paths and the call must
        // exist in exactly one place. Cheap (string rules, one batched UPDATE) and
        // non-fatal: ingest has already succeeded and the next build retries.
        Cmd::Build { no_embed, no_refresh, workers, project_prefix } => {
            let r = cmd_build(no_embed, no_refresh, workers, project_prefix.clone());
            #[cfg(feature = "pg-backend")]
            if r.is_ok() {
                if let Err(e) = cmd_importance_backfill(0, project_prefix, false) {
                    eprintln!("(importance warning: {})", e);
                }
            }
            r
        }
        Cmd::Csearch { query, project, limit, no_img, snippet, full: _full_deprecated, with_id } => cmd_csearch(&query, project.as_deref(), limit, no_img, snippet, with_id),
        Cmd::Vsearch { query, project, limit, no_img } => cmd_vsearch(&query, project.as_deref(), limit, no_img),
        Cmd::VsearchSince { query, project, hours, limit, min_len, max_len, max_distance, max_snippet, knn } => {
            let lines = cmd_vsearch_since(&query, &project, hours, limit, min_len, max_len, max_distance, max_snippet, knn)?;
            for l in lines { println!("{}", l); }
            Ok(())
        }
        Cmd::GenRecent { force } => cmd_gen_recent(force),
        Cmd::EmbedMissing { workers, limit, project_prefix } => cmd_embed_missing(workers, limit, project_prefix),
        Cmd::EmbedText { text } => cmd_embed_text(&text),
        #[cfg(feature = "pg-backend")]
        Cmd::DistillInit => cmd_distill_init(),
        Cmd::ImportanceBackfill { limit, project_prefix } => cmd_importance_backfill(limit, project_prefix, true),
        Cmd::SkillInit => cmd_skill_init(),
        Cmd::SkillPublish { dir, visibility } => cmd_skill_publish(&dir, &visibility),
        Cmd::At { session, seqs } => cmd_at(&session, &seqs),
        #[cfg(feature = "pg-backend")]
        Cmd::SkillPhrases { name, phrases } => cmd_skill_phrases(&name, &phrases),
        Cmd::SkillSync { name } => cmd_skill_sync(name),
        Cmd::SkillGet { name, asset } => cmd_skill_get(&name, &asset),
        Cmd::SkillList => cmd_skill_list(),
        Cmd::SkillSuggest { min_count, min_days, radius, covered, days } =>
            cmd_skill_suggest(min_count, min_days, radius, covered, days),
        #[cfg(feature = "pg-backend")]
        Cmd::CardNear { text, max, limit, seen, timeout } => {
            // In here because Windows has no `timeout` command a hook could wrap this in.
            if timeout > 0 {
                std::thread::spawn(move || {
                    std::thread::sleep(std::time::Duration::from_secs(timeout));
                    std::process::exit(124);
                });
            }
            cmd_card_near(&text, max, limit, seen.as_deref())
        }
        #[cfg(feature = "pg-backend")]
        Cmd::EpisodeCheck { hours } => cmd_episode_check(hours),
        #[cfg(feature = "pg-backend")]
        Cmd::EpisodeMissing { max_sessions, days, idle_hours, session, project_prefix, dry_run } =>
            cmd_episode_missing(max_sessions, days, idle_hours, session, project_prefix, dry_run),
        #[cfg(feature = "pg-backend")]
        Cmd::DistillMissing { workers, limit, project_prefix } => cmd_distill_missing(workers, limit, project_prefix),
        #[cfg(feature = "pg-backend")]
        Cmd::Osearch { query, project, limit, no_img, with_id, since, for_prompt } => cmd_osearch(&query, project.as_deref(), limit, no_img, with_id, since, for_prompt),
        #[cfg(feature = "pg-backend")]
        Cmd::OsearchEval { queryset, k, variant } => cmd_osearch_eval(&queryset, k, &variant),
        Cmd::Doctor => cmd_doctor(),
        Cmd::PruneVec { dry_run } => cmd_prune_vec(dry_run),
        #[cfg(feature = "pg-backend")]
        Cmd::OcrMissing { workers, limit, project_prefix } => {
            cmd_ocr_missing(workers, limit, project_prefix)?;
            // Also backfill embeddings on any new image_ocr rows
            if ollama_up() { let _ = embed_image_ocr_missing(workers); }
            Ok(())
        }
        #[cfg(feature = "pg-backend")]
        Cmd::Pgsearch { query, fts, vec, hybrid, limit, json, no_daemon, no_img } => cmd_pgsearch(&query, fts, vec, hybrid, limit, json, no_daemon, no_img),
        #[cfg(all(feature = "pg-backend", unix))]
        Cmd::Pgsearchd { pool_size, foreground: _ } => cmd_pgsearchd(pool_size),
    }
}

#[cfg(all(test, feature = "pg-backend"))]
mod account_tag_tests {
    use super::*;

    #[test]
    fn reads_email_and_org_from_claude_json() {
        let j = r#"{"oauthAccount":{"emailAddress":"amy@example.com","organizationUuid":"0f1e2d3c-aaaa-bbbb-cccc-1234567890ab"}}"#;
        assert_eq!(parse_claude_account(j),
            (Some("amy@example.com".into()), Some("0f1e2d3c-aaaa-bbbb-cccc-1234567890ab".into())));
    }

    #[test]
    fn missing_or_broken_file_gives_nothing() {
        assert_eq!(parse_claude_account("{}"), (None, None));
        assert_eq!(parse_claude_account("not json"), (None, None));
    }

    #[test]
    fn value_that_could_break_out_of_options_is_dropped() {
        let j = r#"{"oauthAccount":{"emailAddress":"x' sslmode=disable","organizationUuid":"a b"}}"#;
        assert_eq!(parse_claude_account(j), (None, None));
        let url = account_options_url("host=h".into(), Some("x' -c role=archive"), None);
        assert_eq!(url, "host=h");
    }

    #[test]
    fn appends_options_once_and_respects_existing() {
        let u = account_options_url("host=h".into(), Some("amy@example.com"), Some("org-1"));
        assert_eq!(u, "host=h options='-c crs.claude_email=amy@example.com -c crs.claude_org=org-1'");
        let keep = account_options_url("host=h options='-c x=1'".into(), Some("amy@example.com"), None);
        assert_eq!(keep, "host=h options='-c x=1'");
        assert_eq!(account_options_url("host=h".into(), None, None), "host=h");
    }
}

#[cfg(all(test, feature = "pg-backend"))]
mod answer_tests {
    use super::*;

    fn row(id: i64, role: &str, content: &str) -> (PgRow, String) {
        (PgRow { id: Some(id), ts: None, project: "p".into(), session_id: "s".into(), role: role.into(),
                 tool_name: None, content: content.into(), score: None }, String::new())
    }

    #[test]
    fn only_a_person_asking_needs_the_answer() {
        let got = asked_rows(&[row(1, "user", "印表機又壞了"), row(2, "assistant", "換墊片就好"),
            row(3, "user", "[TOOL_RESULT] ok"), row(4, "user", "🧭 [事件] 印表機"), row(-5, "user", "圖片")]);
        assert_eq!(got, vec![1]);
        let got = asked_rows(&[row(6, "user", "This session is being continued from a previous conversation"),
            row(7, "user", "<task-notification>done")]);
        assert!(got.is_empty(), "{got:?}");
    }

    #[test]
    fn rows_below_the_top_are_left_alone() {
        let rows: Vec<_> = (1..=9).map(|i| row(i, "user", "問題")).collect();
        assert_eq!(asked_rows(&rows), vec![1, 2, 3, 4, 5]);
    }
}

#[cfg(all(test, feature = "pg-backend"))]
mod prompt_context_tests {
    use super::*;
    fn row(role: &str, content: &str) -> (PgRow, u8) {
        (PgRow { id: None, ts: None, project: String::new(), session_id: String::new(),
                 role: role.into(), tool_name: None, content: content.into(), score: None }, 0)
    }
    fn contents(v: &[(PgRow, u8)]) -> Vec<&str> { v.iter().map(|(r, _)| r.content.as_str()).collect() }

    #[test]
    fn drops_echoes_tool_results_and_non_dialogue() {
        let out = prompt_context_rows(vec![
            row("user", "Auto-archive lookup (osearch top hits): 一銀對帳"),
            row("user", "[TOOL_RESULT] 一銀對帳 1752 ms"),
            row("attachment", "一銀對帳 CLAUDE.md"),
            row("user", "上次一銀對帳的差異"),
            row("assistant", "一銀對帳差異 17,661"),
        ], " 上次一銀對帳的差異 ", 10);
        assert_eq!(contents(&out), vec!["一銀對帳差異 17,661"]);
    }

    #[test]
    fn dialogue_before_tool_calls_and_limit_applies_after() {
        let out = prompt_context_rows(vec![
            row("assistant", "[TOOL_USE PowerShell] csearch 一銀"),
            row("assistant", "結論 A"),
            row("user", "問題 B"),
        ], "q", 2);
        assert_eq!(contents(&out), vec!["結論 A", "問題 B"]);
    }

    #[test]
    fn tool_calls_still_fill_remaining_slots() {
        let out = prompt_context_rows(vec![
            row("assistant", "[TOOL_USE Bash] fg api"),
            row("assistant", "結論"),
        ], "q", 5);
        assert_eq!(contents(&out), vec!["結論", "[TOOL_USE Bash] fg api"]);
    }
}

#[cfg(all(test, feature = "pg-backend"))]
mod search_query_tests {
    use super::*;

    fn at(s: &str) -> chrono::DateTime<chrono::FixedOffset> { chrono::DateTime::parse_from_rfc3339(s).unwrap() }
    fn range(q: &str, now: &str) -> (Option<String>, Option<String>) {
        let (_, s, u, _) = extract_filters_at(q, at(now));
        let f = |d: Option<chrono::DateTime<Utc>>| d.map(|d| d.format("%Y-%m-%dT%H:%M:%S").to_string());
        (f(s), f(u))
    }

    #[test]
    fn plain_words_keep_the_plain_path() {
        for q in ["ACME 印表機", "\"10.0.0.34\"", "order or receipt", "and so on"] {
            assert!(parse_fts_bool(q).is_none(), "{q}");
        }
    }

    #[test]
    fn operators_become_tsquery_operators() {
        let b = parse_fts_bool("my_share AND (guest OR \"net use\")").unwrap();
        assert_eq!(b.leaves, ["my_share", "guest", "net use"]);
        assert_eq!(b.template.replace("plainto_tsquery('@CFG@', ($1::text[])", "L("), "(L([1]) && (L([2]) || L([3])))");
        let b = parse_fts_bool("a b OR c").unwrap();
        assert_eq!(b.template.matches("&&").count(), 1);
        assert!(parse_fts_bool("ACME NOT Mac").unwrap().has_not);
    }

    #[test]
    fn broken_or_exclude_only_queries_fall_back() {
        for q in ["NOT x", "a OR", "OR a", "(a OR b", "a OR b)", "a OR NOT b", "()  AND a"] {
            assert!(parse_fts_bool(q).is_none(), "{q}");
        }
    }

    #[test]
    fn user_text_never_reaches_the_sql() {
        let b = parse_fts_bool("x'); DROP TABLE msg;-- OR y").unwrap_or(FtsBool { leaves: vec![], template: String::new(), has_not: false });
        assert!(!b.template.contains("DROP"));
    }

    #[test]
    fn a_long_command_is_stored_whole() {
        let long = "x".repeat(50_000);
        let rec = serde_json::json!({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Write", "input": {"content": format!("{long}END")}}]}});
        let (_, tool, text) = flatten_content(&rec);
        assert_eq!(tool.as_deref(), Some("Write"));
        assert!(text.len() > 50_000 && text.contains("xEND"));
    }

    #[cfg(feature = "pg-backend")]
    #[test]
    fn only_a_close_skill_is_suggested() {
        assert!(skill_is_close(0.292)); // "make the 1.3.15 release documents"
        assert!(!skill_is_close(0.558)); // "can Redis sit in front of PG?"
        assert!(!skill_is_close(0.615)); // "a PC caught malware"
    }

    #[test]
    fn a_question_is_embedded_once_for_all_legs() {
        use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
        let (q, calls) = (QueryVec::new("x"), AtomicUsize::new(0));
        std::thread::scope(|s| for _ in 0..4 { s.spawn(|| {
            let v = q.vec_with(|_| { calls.fetch_add(1, SeqCst); std::thread::sleep(std::time::Duration::from_millis(50)); Ok(vec![1.0]) });
            assert_eq!(v, Some(&[1.0f32][..]));
        }); });
        assert_eq!(calls.load(SeqCst), 1);
        assert_eq!(QueryVec::new("x").vec_with(|_| bail!("down")), None);
    }

    #[test]
    fn a_vector_survives_the_socket_and_a_wrong_one_is_ignored() {
        let v: Vec<f32> = (0..PG_VEC_DIM).map(|i| (i as f32).sin() / 30.0).collect();
        let line = serde_json::json!({"emb": Some(&v[..])}).to_string();
        let back: serde_json::Value = serde_json::from_str(&line).unwrap();
        assert_eq!(vec_from_json(back.get("emb")), Some(v));
        assert_eq!(vec_from_json(Some(&serde_json::json!([1.0, 2.0]))), None);
        assert_eq!(vec_from_json(Some(&serde_json::Value::Null)), None);
        assert_eq!(vec_from_json(None), None);
    }

    #[test]
    fn only_deduplicated_indexes_add_the_copies_condition() {
        assert_eq!(copies_clause("msg_emb_dedup_idx"), " AND emb_dup IS NOT TRUE");
        assert_eq!(copies_clause("msg_distilled_dedup_idx"), " AND d.emb_dup IS NOT TRUE");
        assert_eq!(copies_clause("msg_emb_idx"), "");
    }

    #[test]
    fn small_index_is_used_only_where_it_exists() {
        assert_eq!(nearest_sql(true, "embedding", "[1]"), "(embedding::halfvec(1024)) <=> '[1]'::halfvec(1024)");
        assert_eq!(nearest_sql(false, "d.x", "[1]"), "d.x <=> '[1]'::vector");
    }

    #[test]
    fn a_lexeme_cannot_break_out_of_its_quotes() {
        assert_eq!(tsquery_literal("10.0.0.22"), "'10.0.0.22'");
        assert_eq!(tsquery_literal(r"a' | b\"), r"'a'' | b\\'");
    }

    #[test]
    fn yesterday_is_the_local_yesterday() {
        assert_eq!(range("昨天 印表機", "2026-12-31T10:00:00+08:00"),
            (Some("2026-12-29T16:00:00".into()), Some("2026-12-30T15:59:59".into())));
        // 07:00 in Taipei is still the previous day in UTC.
        assert_eq!(range("今天 印表機", "2026-12-31T07:00:00+08:00"), (Some("2026-12-30T16:00:00".into()), None));
    }

    #[test]
    fn a_month_ahead_of_now_is_last_years() {
        assert_eq!(range("12月 路由器", "2027-01-01T09:00:00+08:00").0, Some("2026-11-30T16:00:00".into()));
        assert_eq!(range("上個月 路由器", "2027-01-01T09:00:00+08:00").0, Some("2026-11-30T16:00:00".into()));
        assert_eq!(range("5月 印表機", "2026-12-31T09:00:00+08:00").0, Some("2026-04-30T16:00:00".into()));
    }

    #[test]
    fn may_the_verb_is_not_a_month() {
        assert_eq!(range("why may this fail", "2026-12-31T09:00:00+08:00"), (None, None));
        assert!(range("what failed in may", "2026-12-31T09:00:00+08:00").0.is_some());
    }
}
