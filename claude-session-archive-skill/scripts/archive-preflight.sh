#!/usr/bin/env bash
# PreToolUse hook (Bash + Read) — enforce OSEARCH preflight before:
#   (a) raw sqlite3 against ~/claude-archive/sessions.db, or
#   (b) grep / cat / head / tail / less / more / sed / awk on a memory file
#       in ~/.claude/projects/*/memory/*.md, or
#   (c) Read tool reading the same memory files, or
#   (d) ssh ... grep|tail|cat ... /var/log/* (investigative remote log
#       queries — prior session may already have extracted the answer), or
#   (e) local grep|cat|tail on /var/log/ or *.log files (same logic as remote), or
#   (f) git log --grep / -S (investigative git history search).
#
# Why memory enforcement: memory files are stale, hand-curated indexes
# (incomplete by design). For roster / device / credential / history
# queries, the canonical source is the archive DB. csearch/vsearch return
# the actual past conversation transcript verbatim; memory grep returns
# only what someone manually wrote down. Forcing vsearch/csearch first
# prevents the "I'll just grep memory and miss half the data" antipattern.
#
# Why log enforcement: investigative log digs (SSH or local) often duplicate
# work already done in a prior session. The archive captures every prior
# Bash tool_use + tool_result verbatim — it's faster to vsearch first and
# reuse than to re-SSH and re-grep. If the answer genuinely isn't in the
# archive, vsearch returns 0 results and the sentinel still unlocks.
#
# Why sqlite3 SEARCH forbidden (v1.11+): raw LIKE / MATCH / msg_fts / GLOB
# against sessions.db is hard-blocked regardless of sentinel — csearch is
# faster (FTS5 vs LIKE), supports phrase/boolean syntax, and returns ~258
# chars per hit which covers 99% of credential/history/context lookups.
# Forcing csearch keeps archive-access discipline post-compact when the
# model has lost procedural memory but the sentinel is still warm. Metadata
# queries (COUNT / PRAGMA / .schema / msg_vec maintenance) are still
# allowed when the sentinel is valid.
#
# Why sentinel TTL (v1.11+): post-compact, the model loses procedural
# memory of having searched but the session_id (and thus sentinel)
# persists. Without a TTL, the hook would allow sqlite3 forever based on
# a search that ran 4 hours ago. 30-min TTL forces a re-search after any
# meaningful idle gap. auto-osearch-on-prompt.sh refreshes the sentinel
# on every prompt that matches archive-intent keywords, so active
# conversations rarely hit the TTL.
#
# Why osearch-only unlock (v1.28, 2026-07-20): previously osearch|vsearch|csearch
# all refreshed the sentinel, so CLAUDE.md's "the first archive query MUST be
# osearch" had zero enforcement — the model could (and did) silently default to
# vsearch/csearch and skip the orient layer, then misread the result. Now only
# osearch OPENS a session (sets an osearch_marker); vsearch/csearch remain freely
# usable as drill-down shortcuts but only refresh the sentinel AFTER osearch has
# opened the session at least once.
#
# Behavior:
#   - osearch invocation               -> set osearch_marker + sentinel, allow.
#   - vsearch / csearch invocation     -> allow; refresh sentinel ONLY if osearch
#                                         already opened this session.
#   - sqlite3 SEARCH (LIKE/MATCH/...)  -> ALWAYS deny (sentinel irrelevant).
#   - sqlite3 metadata against DB      -> allow only if sentinel valid (fresh).
#   - grep/cat/.../Read on memory     -> allow only if sentinel valid.
#   - Read on MEMORY.md (the index)    -> always allow (auto-loaded by system).
#   - ssh + log investigation          -> allow only if sentinel valid.
#   - local log grep                   -> allow only if sentinel valid.
#   - git log --grep / -S              -> allow only if sentinel valid.
#   - Otherwise: allow silently.
#
# Sentinel: /tmp/claude-archive-preflight-<session_id>  (TTL 30 min)
#
# Installation: ~/.claude/hooks/archive-preflight.sh
# Registration: PreToolUse matchers Bash + Read (see install.sh)

set -uo pipefail

input=$(cat)

session_id=$(printf '%s' "$input" | jq -r '.session_id // empty')
tool_name=$(printf '%s' "$input" | jq -r '.tool_name // empty')
command=$(printf '%s' "$input" | jq -r '.tool_input.command // empty')
file_path=$(printf '%s' "$input" | jq -r '.tool_input.file_path // empty')

[ -z "$session_id" ] && exit 0

sentinel="/tmp/claude-archive-preflight-${session_id}"

# Per-session marker: set ONLY by osearch. Records "this session has used the
# default front door at least once". vsearch/csearch cannot open a session.
osearch_marker="/tmp/claude-archive-osearch-${session_id}"

# Sentinel TTL: 30 minutes. See header for rationale (compact gap).
SENTINEL_TTL_SEC=1800

# v1.29 (2026-07-30): the opening now expires too. Without a TTL one osearch covered a session
# of any length, and the two things that age underneath it are exactly the ones that matter —
# ingest adds rows every 15 minutes, and a compact drops the procedural memory of having
# looked. Separate constant from the sentinel on purpose: the sentinel answers "has this
# session touched the archive recently" and vsearch/csearch refresh it, so it can stay warm
# indefinitely while osearch never runs again. This one answers "has the front door been used
# lately", and nothing but osearch refreshes it.
OPEN_TTL_SEC=1800

# Memory-dir regex: ~/.claude/projects/<project-slug>/memory/<file>.md
mem_dir_re='\.claude/projects/[^/]+/memory/[^/]+\.md'

# Match with <<<, never `printf | grep -q`. Selftest: archive-preflight.selftest.sh
deny_with_reason() {
    # jq does the quoting: a reason with a double quote in it used to produce broken JSON.
    jq -n --arg r "$1" '{hookSpecificOutput: {hookEventName: "PreToolUse", permissionDecision: "deny", permissionDecisionReason: $r}}'
    exit 0
}

# Check sentinel exists AND is fresh (within TTL). Expired = likely compact gap.
fresh_within() {
    local f="$1" ttl="$2" mtime now age
    [ -e "$f" ] || return 1
    # macOS stat -f, Linux stat -c
    mtime=$(stat -f %m "$f" 2>/dev/null || stat -c %Y "$f" 2>/dev/null || echo 0)
    now=$(date +%s)
    age=$(( now - mtime ))
    if [ "$age" -gt "$ttl" ]; then
        rm -f "$f"
        return 1
    fi
    return 0
}

sentinel_valid() { fresh_within "$sentinel" "$SENTINEL_TTL_SEC"; }

# 0. Not the personal archive at all -> none of this applies (v1.29, 2026-07-30).
#
# This is a rule about ~/claude-archive: PG + pgvector + the distilled orient layer. It is NOT
# a rule about every database queried with the same two verb names. sdlc-code-flow gives each
# product its own sqlite conversation memory, queried by a crs built WITHOUT
# --features pg-backend — and that binary has no `osearch` subcommand at all
# ("error: unrecognized subcommand"), because the orient leg reads msg_distilled, which is
# pg-only. Distillation there is a deliberate later step, run when knowledge is extracted,
# not a per-write cost.
#
# Inside a product workspace vsearch and csearch are therefore not a shortcut around osearch —
# they are the complete toolset, and their sentinel semantics belong to a different archive.
#
# Two independent, direct signals that a different database is the target, either sufficient:
#   * CRS_DB= set explicitly — personal-archive calls never set it, they take the default
#   * the crs-sqlite binary — a different build, identifiable by name
if [ -n "$command" ] && grep -qE '(CRS_DB=|crs-sqlite)' <<<"$command"; then
    exit 0
fi

# 1. Archive search invocation -> unlock / refresh sentinel.
#    osearch is THE default front door (orient→recall→pin: unions the vsearch and
#    csearch legs PLUS the distilled orient layer, and is never worse than vsearch).
#    Per CLAUDE.md the FIRST archive query of a session MUST be osearch, so ONLY
#    osearch can OPEN a session (sets osearch_marker + sentinel). vsearch / csearch
#    remain freely usable as drill-down shortcuts, but they do NOT unlock the gate
#    until osearch has run at least once this session. This makes "osearch first"
#    self-enforcing instead of merely advisory — previously all three refreshed the
#    sentinel, which let the default be silently bypassed.
if [ -n "$command" ] && grep -qE '(^|[^A-Za-z0-9_])osearch([^A-Za-z0-9_]|$)' <<<"$command"; then
    : > "$osearch_marker"
    : > "$sentinel"
    exit 0
fi
if [ -n "$command" ] && grep -qE '(^|[^A-Za-z0-9_])(vsearch|csearch)([^A-Za-z0-9_]|$)' <<<"$command"; then
    # Counts as preflight only while an osearch opening is still fresh (v1.29).
    fresh_within "$osearch_marker" "$OPEN_TTL_SEC" && : > "$sentinel"
    exit 0
fi

# 2. raw sqlite3 against the archive DB
#    - SEARCH patterns (LIKE / MATCH / msg_fts / GLOB) -> HARD DENY regardless of sentinel
#    - METADATA queries (COUNT / PRAGMA / .schema / sqlite_master / msg_vec maintenance)
#      -> allowed only if sentinel valid (preflight discipline still required)
if [ -n "$command" ] && grep -qE 'sqlite3([[:space:]]|$).*(sessions\.db|claude-archive)' <<<"$command"; then
    # Search-style query -> hard deny (sentinel doesn't help here)
    if grep -qiE '(LIKE[[:space:]]|MATCH[[:space:]]|msg_fts|GLOB[[:space:]])' <<<"$command"; then
        deny_with_reason "Raw sqlite3 SEARCH against sessions.db is forbidden — use csearch (FTS5) or vsearch (semantic) instead. Reasons: (a) csearch already returns ts + project + role + 258 chars per hit, covers credential / history / context lookups, (b) sqlite3 LIKE is slower than FTS5 MATCH, (c) forcing csearch keeps archive-access discipline post-compact. csearch syntax: phrase '\"...\"', boolean AND/OR/NOT, --limit N (default 20). For deeper drill-down, extend csearch tooling, not raw SQL."
    fi
    # Metadata / schema queries -> allow only if sentinel valid
    if sentinel_valid; then
        exit 0
    fi
    deny_with_reason "Even metadata sqlite3 against sessions.db requires preflight — run OSEARCH first (default front door) to confirm intent and unlock the sentinel. Only osearch opens a session; vsearch/csearch alone will NOT unlock. (Sentinel may have expired after 30 min — post-compact gap; re-running a search refreshes it.)"
fi

# 3. Bash grep / cat / head / tail / less / more / sed / awk on memory file
if [ -n "$command" ] && grep -qE "(^|[^A-Za-z0-9_])(grep|cat|head|tail|less|more|sed|awk)([^A-Za-z0-9_]|$).*${mem_dir_re}" <<<"$command"; then
    if sentinel_valid; then
        exit 0
    fi
    deny_with_reason "Memory file is a stale INDEX, not source of truth. For roster / device / credential / history queries, run OSEARCH first — osearch is the default front door; csearch is only a manual shortcut for an exact IP / hostname / filename / FTS5 phrase. Memory grep is allowed only after OSEARCH unlocks the sentinel (vsearch/csearch alone will NOT unlock a session) — or for 'recent context I just discussed this session' lookups. See ~/.claude/CLAUDE.md → 'Memory file 不是 archive 替代' section."
fi

# 4. Read tool on memory file
if [ "$tool_name" = "Read" ] && [ -n "$file_path" ] && printf '%s' "$file_path" | grep -qE "$mem_dir_re"; then
    if sentinel_valid; then
        exit 0
    fi
    # Allow MEMORY.md (the index file itself) — it is loaded by system anyway
    if printf '%s' "$file_path" | grep -qE '/MEMORY\.md$'; then
        exit 0
    fi
    deny_with_reason "Memory file is a stale INDEX, not source of truth. For roster / device / credential / history queries, run OSEARCH first — osearch is the default front door; csearch is only a manual shortcut for an exact IP / hostname / filename / FTS5 phrase. Read on memory/*.md is allowed only after OSEARCH unlocks the sentinel (vsearch/csearch alone will NOT unlock a session) — or for 'recent context I just discussed this session' lookups. See ~/.claude/CLAUDE.md → 'Memory file 不是 archive 替代' section."
fi

# 5. SSH command containing investigative log-grep pattern
#    (e.g. "ssh ... grep ... /var/log/...", "ssh nas tail -f log")
#    The intent is "look up something in remote logs" — archive may already have it.
if [ -n "$command" ] && \
   grep -qE 'ssh[[:space:]]' <<<"$command" && \
   grep -qE '(grep|cat|tail|head|less|sed|awk|find)[[:space:]]' <<<"$command" && \
   grep -qE '/var/log/|\.log[[:space:]"'\''|]|\.log\.gz' <<<"$command"; then
    if sentinel_valid; then
        exit 0
    fi
    deny_with_reason "About to SSH and grep/cat/tail a log file. Investigative work like this often duplicates a prior session — run OSEARCH first (osearch is the default front door; it unions the vsearch + csearch legs plus the distilled orient layer). If it's genuinely a new investigation, osearch returns 0 results and still unlocks the sentinel, which then unlocks subsequent SSH log queries. NOTE: only osearch opens a session — vsearch/csearch alone will NOT unlock."
fi

# 6. Bash local grep/cat/tail on /var/log/* or *.log
if [ -n "$command" ] && \
   grep -qE '(^|[^A-Za-z0-9_])(grep|cat|tail|head|less|sed|awk)([^A-Za-z0-9_]|$)[^|]*(/var/log/|\.log[[:space:]"'\''|]|\.log\.gz)' <<<"$command"; then
    if sentinel_valid; then
        exit 0
    fi
    deny_with_reason "About to grep/cat a log file locally. Same logic as remote SSH log queries — run OSEARCH first (default front door) to see if a prior session already extracted this. If genuinely new, osearch returns 0 and the sentinel still unlocks. NOTE: only osearch opens a session — vsearch/csearch alone will NOT unlock."
fi

# 7. git log --grep / -S (investigative git history search)
if [ -n "$command" ] && \
   grep -qE 'git[[:space:]]+log[[:space:]]' <<<"$command" && \
   grep -qE '(--grep[=[:space:]]|--all-match|-S[[:space:]"'\''])' <<<"$command"; then
    if sentinel_valid; then
        exit 0
    fi
    deny_with_reason "git log --grep / -S is investigative — same logic as log file grep. Run OSEARCH first (default front door); if genuinely new investigation the sentinel still unlocks after. NOTE: only osearch opens a session — vsearch/csearch alone will NOT unlock."
fi

exit 0
