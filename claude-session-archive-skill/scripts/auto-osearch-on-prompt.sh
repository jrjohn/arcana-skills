#!/usr/bin/env bash
# UserPromptSubmit hook — archive lookup auto-trigger.
#
# Detects "look up something historical / identity / status" intent in the
# user's prompt, runs osearch behind the scenes, and injects top hits as
# additionalContext. Also sets the archive-preflight sentinel so subsequent
# raw sqlite3 / memory grep / log digging is unblocked.
#
# osearch is the default front door (orient→recall→pin RRF fusion; unions the
# vsearch + csearch legs). On a sqlite-only backend, or before the distill/orient
# layer is populated, osearch ≈ vsearch (RRF guarantees osearch >= vsearch), so it
# is always a safe default. (Filename kept as-is to avoid churning install refs.)
#
# Why: most "who is .45?" / "what was the password for X?" / "did we fix Y?"
# style questions are already answered verbatim in the archive DB. Running
# osearch on prompt submit avoids the round-trip of Claude having to remember
# the rule, query the archive, then answer. The injected context lands in
# Claude's first turn so the model can answer immediately.
#
# Failure modes (silent, never blocks):
#   - search slow/down (e.g. remote PG over WAN) → hard-capped + skipped, unchanged
#   - trigger doesn't match                       → exit 0, prompt unchanged
#   - results empty                               → don't inject, but sentinel still set
#                                                   (we did query, just got nothing)
#
# This hook is a *companion* to archive-preflight.sh:
#   - preflight is REACTIVE (blocks bad tool calls)
#   - this is PROACTIVE (does the right query before Claude even sees the prompt)
#
# NOTE: this is an archive-only hook. If a separate skill (e.g. luminous)
# also wants UserPromptSubmit injection, it should ship its own hook —
# don't bundle multiple unrelated triggers in one script.

set -uo pipefail

input=$(cat)
prompt=$(printf '%s' "$input" | jq -r '.prompt // empty')
sid=$(printf '%s' "$input" | jq -r '.session_id // empty')

[ -z "$prompt" ] && exit 0
[ ${#prompt} -lt 4 ] && exit 0

# "Background task finished" notices arrive through the same event as typed prompts,
# and their wrapper text trips the trigger words. Searching for one only finds older
# notices (2026-12-30: 13 of 21 automatic lookups, none useful).
# A report from another agent is not a question either.
case "$prompt" in
  "<task-notification>"*|"[SYSTEM NOTIFICATION"*|"Another Claude session sent a message"*|"<system-reminder"*"Another Claude session sent a message"*) exit 0 ;;
esac
# The same notices with a line or two in front of them: look near the start only, so a
# person quoting one further down still gets a lookup.
case "${prompt:0:400}" in
  *"<task-notification>"*|*"<agent-message"*) exit 0 ;;
esac

# Archive trigger — 4 categories merged:
#   identity (.45 / 工號 / MAC / hostname / 是誰 / 誰的)
#   history  (上次 / 之前 / 歷史 / 曾經 / 以前 / 當初 / 先前 / 昨天 / 早上 / 前幾天)
#   status   (修了嗎 / 修好了 / 完成了 / 處理了 / 解了 / 搞定了 / fixed / resolved /
#             完成嗎 / 處理完 / 做完 / 還是 / 還沒 / 目前 / 現在 / 狀態)
#   question (查 / 對到 / 為何 / 為什麼 / 怎麼 / 哪個 / 哪些 / 是不是 / 有沒有 /
#             請問 / 可以嗎 / 能不能)
#   trouble  (又壞 / 壞了 / 打不開 / 連不上 / 斷線 / 當機 / 變慢 / 中毒 / 過期 …) — "印表機又壞了"
#             asks nothing, yet the last fix is what is needed. Left out on purpose: 失敗, 錯誤,
#             error, 卡住, 無法 — in two weeks of real prompts those were mostly about the task at hand.
#   No bracket expressions with CJK here: they break when the hook runs in the C locale.
ARCHIVE_TRIGGER='\.[0-9]{1,3}|工號|MAC|hostname|是誰|誰的|上次|之前|歷史|曾經|以前|當初|先前|昨天|早上|前幾天|修了嗎|修好了|完成了|處理了|解了|搞定了|fixed|resolved|完成嗎|處理完|做完|還是|還沒|目前|現在|狀態|查|對到|為何|為什麼|怎麼|哪個|哪些|是不是|有沒有|請問|可以嗎|能不能'
TROUBLE_TRIGGER='又壞|又不|又斷|又掛|又當|又慢|又變|又卡|又滿|又出|又中|壞了|壞掉|故障|當機|當掉|掛了|掛掉|斷線|斷網|連不上|連不到|上不了|打不開|開不了|開不起來|打不出去|不能用|不能印|不能連|不能開|不能登|不能上網|登不進|登不上|登入不了|進不去|印不出|收不到|跑不動|變慢|很慢|好慢|沒反應|沒聲音|沒畫面|沒網路|出錯|報錯|中毒|病毒|藍屏|過期'

if ! printf '%s' "$prompt" | grep -qE "$ARCHIVE_TRIGGER|$TROUBLE_TRIGGER"; then
    FULL=0
else
    FULL=1
fi

# Resolve crs binary: prefer ~/bin/crs (symlink installed by install.sh),
# fallback to canonical build path.
if [ -x "$HOME/bin/crs" ]; then
    CRS="$HOME/bin/crs"
elif [ -x "$HOME/claude-archive/crs/target/release/crs" ]; then
    CRS="$HOME/claude-archive/crs/target/release/crs"
else
    # crs not installed — silently skip
    exit 0
fi

# No trigger word: compare the sentence with the episode cards (~0.5s) and hand over a card
# only when one is really close. Words miss "iPhone 已關掉 wifi，測試一下" though the same
# thing was solved before; meaning alone misses "印表機又壞了" (0.415, as far as "貓不見了").
# Not a full lookup, so it unlocks nothing. CRS_CARD_NEAR=0 turns it off.
if [ "$FULL" = 0 ]; then
    [ "${CRS_CARD_NEAR:-1}" = 0 ] && exit 0
    { [ ${#prompt} -lt 6 ] || [ ${#prompt} -gt 400 ]; } && exit 0
    CARD_COOLDOWN="/tmp/claude-cardnear-cooldown"
    if [ -f "$CARD_COOLDOWN" ]; then
        mtime=$(stat -f %m "$CARD_COOLDOWN" 2>/dev/null || stat -c %Y "$CARD_COOLDOWN" 2>/dev/null || echo 0)
        [ "$(( $(date +%s) - mtime ))" -lt 180 ] && exit 0
        rm -f "$CARD_COOLDOWN"
    fi
    if command -v timeout >/dev/null 2>&1; then cap="timeout 3"
    elif command -v gtimeout >/dev/null 2>&1; then cap="gtimeout 3"
    elif command -v perl >/dev/null 2>&1; then cap="perl -e alarm(3);exec(@ARGV)"
    else exit 0; fi
    cards=$($cap "$CRS" card-near --seen "/tmp/claude-cards-seen-${sid:-none}" -- "$prompt" 2>/dev/null); rc=$?
    [ "$rc" -ge 124 ] && { : > "$CARD_COOLDOWN"; exit 0; }
    [ "$rc" -ne 0 ] || [ -z "$cards" ] && exit 0
    jq -n --arg c "Something close to this was handled before (episode cards, found by meaning; ignore if unrelated):

$cards" '{hookSpecificOutput:{hookEventName:"UserPromptSubmit",additionalContext:$c}}'
    exit 0
fi

# NOTE (v1.28, 2026-07-20): the sentinel / osearch_marker are set AFTER osearch
# actually runs (see below, past the cooldown check and timeout guard). Setting
# them here — before the cooldown early-exit and before the search even executes —
# unlocked the preflight discipline on the two paths where the archive was NOT
# actually consulted (cooldown skip; timeout kill), i.e. it bypassed the gate
# exactly when it should have held.

# Cross-project search via osearch (global by default). osearch warm ~1-2s, but a
# slow/unreachable remote PG (e.g. over WAN) can hang 20-30s and blow past the
# hook's settings.json timeout, erroring every prompt. Two guards:
#   (a) hard cap on runtime — prefer `timeout`/`gtimeout` (Linux/coreutils), else
#       `perl` alarm (survives exec; macOS has perl), else a bare call. A run
#       killed by the cap exits >=124, which we detect.
#   (b) circuit breaker — after a timeout, skip the search for COOLDOWN_SECS so a
#       degraded backend doesn't make every prompt wait. Auto-recovers when healthy.
COOLDOWN="/tmp/claude-osearch-cooldown"
# v1.29 (2026-07-30) 量測:osearch 冷 6.4s / 熱 3.1s(三腿 union + Ollama embed + WAN RTT)。
# 4 秒讓冷呼叫必定逾時 → circuit breaker 打開、開場證明沒被寫出,而模型仍需要查 archive,
# 於是改用當時唯一放行的 vsearch/csearch。這條規則不是被忽略,是被逾時擠掉的。
SEARCH_TIMEOUT=12
COOLDOWN_SECS=180

if [ -f "$COOLDOWN" ]; then
    mtime=$(stat -f %m "$COOLDOWN" 2>/dev/null || stat -c %Y "$COOLDOWN" 2>/dev/null || echo 0)
    [ "$(( $(date +%s) - mtime ))" -lt "$COOLDOWN_SECS" ] && exit 0
    rm -f "$COOLDOWN"
fi

# --for-prompt (crs >= 2026-12-17) drops tool output and earlier injected lookups
# (an injected lookup is archived and then outranks what it quoted). Older crs
# rejects the flag, so only pass it when supported.
FOR_PROMPT=""
"$CRS" osearch --help 2>/dev/null | grep -q -- '--for-prompt' && FOR_PROMPT="--for-prompt"

if command -v timeout >/dev/null 2>&1; then
    result=$(timeout "$SEARCH_TIMEOUT" "$CRS" osearch $FOR_PROMPT "$prompt" 2>/dev/null); rc=$?
elif command -v gtimeout >/dev/null 2>&1; then
    result=$(gtimeout "$SEARCH_TIMEOUT" "$CRS" osearch $FOR_PROMPT "$prompt" 2>/dev/null); rc=$?
elif command -v perl >/dev/null 2>&1; then
    result=$(perl -e 'alarm shift; exec @ARGV' "$SEARCH_TIMEOUT" "$CRS" osearch $FOR_PROMPT "$prompt" 2>/dev/null); rc=$?
else
    result=$("$CRS" osearch $FOR_PROMPT "$prompt" 2>/dev/null); rc=$?
fi

# Timed out (cap killed it) → arm breaker, skip this turn.
[ "$rc" -ge 124 ] && { : > "$COOLDOWN"; exit 0; }
rm -f "$COOLDOWN"

# osearch actually ran (empty result still counts as "consulted, found nothing"),
# so unlock the preflight. Set osearch_marker too: archive-preflight.sh (v1.28+)
# only treats osearch as opening a session — vsearch/csearch alone cannot unlock.
if [ -n "$sid" ]; then
    : > "/tmp/claude-archive-osearch-${sid}"
    : > "/tmp/claude-archive-preflight-${sid}"
fi

result=$(printf '%s' "$result" | head -8)

# Empty results → don't inject (avoid noise) but sentinel is set.
[ -z "$result" ] && exit 0

ctx="Auto-archive lookup (osearch top hits, all projects):

$result

(Auto-injected from claude-session-archive-skill. If relevant, use this context directly. If unrelated to the user's intent, ignore. Archive preflight sentinel is now set, so raw sqlite3 / memory grep / SSH log queries are unblocked for this session.)"

# Encode to JSON safely (jq is already a dependency for the archive skill)
ctx_json=$(printf '%s' "$ctx" | jq -Rs .)

cat <<EOF
{
  "hookSpecificOutput": {
    "hookEventName": "UserPromptSubmit",
    "additionalContext": $ctx_json
  }
}
EOF
