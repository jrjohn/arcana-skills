# UserPromptSubmit hook (Windows) — archive lookup auto-trigger.
#
# Detects "look up something historical / identity / status" intent in the
# user's prompt, runs crs.exe osearch behind the scenes, and injects top
# hits as additionalContext. Also sets the archive-preflight sentinel so
# subsequent raw sqlite3 / memory grep / log digging is unblocked.
#
# Failure modes (silent, never blocks):
#   - osearch timeout / Ollama down  → silent skip, prompt unchanged
#   - trigger doesn't match           → exit 0, prompt unchanged
#   - results empty                   → don't inject, but sentinel still set
#
# This hook is a companion to archive-preflight.ps1:
#   - preflight is REACTIVE (blocks bad tool calls)
#   - this is PROACTIVE (does the right query before Claude even sees the prompt)
#
# NOTE: archive-only hook. If a separate skill (e.g. luminous) also wants
# UserPromptSubmit injection, it should ship its own .ps1 — don't bundle
# multiple unrelated triggers in one script.
#
# Installation: $env:USERPROFILE\.claude\hooks\auto-osearch-on-prompt.ps1
# Registration: UserPromptSubmit (see install.ps1)

$ErrorActionPreference = 'SilentlyContinue'
# Claude Code sends UTF-8 on stdin and crs.exe prints UTF-8. Windows PowerShell 5.1
# decodes both with the ANSI code page (cp950 on zh-TW), turning Chinese into
# mojibake so no Chinese trigger word ever matches. Read and decode as UTF-8.
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$input_raw = (New-Object IO.StreamReader([Console]::OpenStandardInput(), [Text.UTF8Encoding]::new($false))).ReadToEnd()

try {
    $payload = $input_raw | ConvertFrom-Json
} catch {
    exit 0
}

$prompt = [string]$payload.prompt
$sid    = [string]$payload.session_id

if (-not $prompt) { exit 0 }
if ($prompt.Length -lt 4) { exit 0 }

# "Background task finished" notices arrive through the same event as typed prompts;
# searching for one only finds older notices (2026-12-30: 13 of 21 lookups, none useful).
if ($prompt.StartsWith('<task-notification>') -or $prompt.StartsWith('[SYSTEM NOTIFICATION') -or
    $prompt.StartsWith('Another Claude session sent a message')) { exit 0 }
# The same notices with a line or two in front of them: look near the start only.
if ($prompt.Substring(0, [Math]::Min(400, $prompt.Length)) -match '<task-notification>|<agent-message') { exit 0 }

# Archive trigger — 4 categories merged:
#   identity (.45 / 工號 / MAC / hostname / 是誰 / 誰的)
#   history  (上次 / 之前 / 歷史 / 曾經 / 以前 / 當初 / 先前 / 昨天 / 早上 / 前幾天)
#   status   (修了嗎 / 修好了 / 完成了 / 處理了 / 解了 / 搞定了 / fixed / resolved /
#             完成嗎 / 處理完 / 做完 / 還是 / 還沒 / 目前 / 現在 / 狀態)
#   question (查 / 對到 / 為何 / 為什麼 / 怎麼 / 哪個 / 哪些 / 是不是 / 有沒有 /
#             請問 / 可以嗎 / 能不能)
$ArchiveTrigger = '\.[0-9]{1,3}|工號|MAC|hostname|是誰|誰的|上次|之前|歷史|曾經|以前|當初|先前|昨天|早上|前幾天|修了嗎|修好了|完成了|處理了|解了|搞定了|fixed|resolved|完成嗎|處理完|做完|還是|還沒|目前|現在|狀態|查|對到|為何|為什麼|怎麼|哪個|哪些|是不是|有沒有|請問|可以嗎|能不能'

# A report of trouble asks nothing, yet the last fix is what is needed. Same list and
# reasons as auto-osearch-on-prompt.sh.
$TroubleTrigger = '又壞|又不|又斷|又掛|又當|又慢|又變|又卡|又滿|又出|又中|壞了|壞掉|故障|當機|當掉|掛了|掛掉|斷線|斷網|連不上|連不到|上不了|打不開|開不了|開不起來|打不出去|不能用|不能印|不能連|不能開|不能登|不能上網|登不進|登不上|登入不了|進不去|印不出|收不到|跑不動|變慢|很慢|好慢|沒反應|沒聲音|沒畫面|沒網路|出錯|報錯|中毒|病毒|藍屏|過期'
$full = $prompt -match "$ArchiveTrigger|$TroubleTrigger"

# Resolve crs binary: prefer %USERPROFILE%\bin\crs.exe (installer drop),
# fallback to canonical build path.
$candidates = @(
    (Join-Path $env:USERPROFILE 'bin\crs.exe'),
    (Join-Path $env:USERPROFILE 'claude-archive\crs\target\release\crs.exe')
)
$crs = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $crs) { exit 0 }

# No trigger word: compare the sentence with the episode cards and hand over a card only
# when one is really close. Not a full lookup, so it unlocks nothing. CRS_CARD_NEAR=0 = off.
if (-not $full) {
    if ($env:CRS_CARD_NEAR -eq '0' -or $prompt.Length -lt 6 -or $prompt.Length -gt 400) { exit 0 }
    $cool = Join-Path $env:TEMP 'claude-cardnear-cooldown'
    if ((Test-Path -LiteralPath $cool) -and ((Get-Date) - (Get-Item -LiteralPath $cool).LastWriteTime).TotalSeconds -lt 180) { exit 0 }
    $seen = Join-Path $env:TEMP "claude-cards-seen-$(if ($sid) { $sid } else { 'none' })"
    $cards = & $crs card-near --timeout 3 --seen $seen -- $prompt 2>$null | Out-String
    if ($LASTEXITCODE -eq 124) { New-Item -ItemType File -Force -Path $cool | Out-Null; exit 0 }
    # An older crs.exe has no card-near and fails here: say nothing.
    if ($LASTEXITCODE -ne 0 -or -not $cards.Trim()) { exit 0 }
    @{ hookSpecificOutput = @{ hookEventName = 'UserPromptSubmit'; additionalContext =
        "Something close to this was handled before (episode cards, found by meaning; ignore if unrelated):`n`n$($cards.TrimEnd())" } } |
        ConvertTo-Json -Depth 5 -Compress
    exit 0
}

# Cross-project semantic search (osearch is global by default).
# Bound by Claude Code's hook-level timeout (set in settings.json, typically 5s).
# osearch typically returns in ~500ms — 1.1s; if Ollama is down it fails fast.
$searched = $false
try {
    # --for-prompt (crs >= this change) drops tool output and earlier injected
    # lookups; an older crs.exe rejects the flag, so fall back to the plain call.
    $osArgs = @('osearch', $prompt)
    if ((& $crs osearch --help 2>$null | Out-String) -match 'for-prompt') { $osArgs += '--for-prompt' }
    $result = & $crs @osArgs 2>$null | Select-Object -First 8 | Out-String
    $searched = $true
} catch {
    $result = ''
}

# Unlock the preflight only if osearch ACTUALLY ran (an empty result still counts
# as "consulted, found nothing"; a thrown exception — crs/Ollama down — does not).
# Set osearch_marker too: archive-preflight.ps1 (v1.28+, 2026-07-20) only treats
# osearch as opening a session — vsearch/csearch alone cannot unlock.
if ($sid -and $searched) {
    New-Item -ItemType File -Force -Path (Join-Path $env:TEMP "claude-archive-osearch-$sid")   | Out-Null
    New-Item -ItemType File -Force -Path (Join-Path $env:TEMP "claude-archive-preflight-$sid") | Out-Null
}

if (-not $result -or $result.Trim().Length -eq 0) { exit 0 }

$ctx = @"
Auto-archive lookup (osearch top hits, all projects):

$($result.TrimEnd())

(Auto-injected from claude-session-archive-skill. If relevant, use this context directly. If unrelated to the user's intent, ignore. Archive preflight sentinel is now set, so raw sqlite3 / memory grep / SSH log queries are unblocked for this session.)
"@

$out = @{
    hookSpecificOutput = @{
        hookEventName     = 'UserPromptSubmit'
        additionalContext = $ctx
    }
}
$out | ConvertTo-Json -Depth 5 -Compress
