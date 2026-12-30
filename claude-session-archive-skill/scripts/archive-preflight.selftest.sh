#!/usr/bin/env bash
# archive-preflight.sh 的對照組:小的指令和很大的指令,判斷要一樣。
#   bash archive-preflight.selftest.sh          再把舊寫法放回去考一次,要紅
set -uo pipefail
H=$(cd "$(dirname "$0")" && pwd)/archive-preflight.sh; T=$(mktemp -d); ID="selftest-$$-$RANDOM"; FAIL=0
trap 'rm -rf "${T:?}"; rm -f "/tmp/claude-archive-preflight-$ID" "/tmp/claude-archive-osearch-$ID"' EXIT
BIG=$(seq 1 40000 | sed 's/^/# /')
DB='~/claude-archive/sessions.db'
ask() { # 腳本 指令 → deny / allow / 出錯
    jq -n --arg s "$ID" --rawfile c <(printf '%s' "$2") '{session_id:$s, tool_name:"Bash", tool_input:{command:$c}}' > "$T/in"
    bash "$1" < "$T/in" > "$T/out" 2> "$T/err" || { echo "出錯"; return; }
    [ -s "$T/err" ] && { echo "出錯"; return; }
    [ -s "$T/out" ] || { echo allow; return; }
    jq -r '.hookSpecificOutput.permissionDecision' "$T/out" 2>/dev/null || echo "出錯"
}
round() { # 腳本 → 印出錯的大小
    local bad="" want cmd got size
    while IFS='|' read -r want cmd; do
        for size in small big; do
            rm -f "/tmp/claude-archive-preflight-$ID" "/tmp/claude-archive-osearch-$ID"
            [ $size = small ] && got=$(ask "$1" "$cmd") || got=$(ask "$1" "$cmd"$'\n'"$BIG")
            [ "$got" = "$want" ] && [ "$2" = say ] && echo "  ✓ $size $want: ${cmd:0:60}"
            [ "$got" = "$want" ] || { bad="$bad $size"; [ "$2" = say ] && echo "  ✗ $size 應該 $want,得到 $got: ${cmd:0:60}"; }
        done
    done <<LIST
deny|sqlite3 $DB "SELECT * FROM msg WHERE content LIKE 'x'"
deny|sqlite3 $DB "SELECT COUNT(*) FROM msg"
deny|cat ~/.claude/projects/p/memory/a.md
deny|ssh host tail /var/log/messages
deny|tail /var/log/system.log
deny|git log --grep x
allow|osearch 'x'
allow|CRS_DB=/x/y.db sqlite3 $DB "SELECT 1"
allow|ls -la
LIST
    [ "$2" = say ] || echo "$bad" | tr " " "\n" | sort -u | xargs
    [ -z "$bad" ]
}
command -v jq >/dev/null || { echo "notRun:沒有 jq"; exit 2; }
round "$H" say || FAIL=1
# 換回舊寫法,考題要看得出來。
sed -E 's/grep (-qi?E) (.*) <<<"\$command"/printf "%s" "$command" | grep \1 \2/' "$H" > "$T/old.sh"
cmp -s "$H" "$T/old.sh" && { echo "  ✗ 沒有換回舊寫法"; FAIL=1; }
GOT=$(round "$T/old.sh" quiet)
[ "$GOT" = big ] && echo "  ✓ 換回舊寫法:小的都對,只有大的錯" || { echo "  ✗ 換回舊寫法,錯的是「$GOT」,應該只有 big"; FAIL=1; }
exit $FAIL
