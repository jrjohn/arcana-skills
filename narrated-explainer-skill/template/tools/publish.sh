#!/bin/bash
# 放上教程網站：bash tools/publish.sh lesson-02 "第二課" --approved
# --approved＝使用者看過這一支並同意上線。目錄頁 index.html 要先自己加上這一課
set -euo pipefail; cd "$(dirname "$0")/.."; E=~/.config/narrated-explainer/site.env; [ -n "${COURSE_SITE:-}" ] || { [ -f $E ] && . $E; }; SITE=${COURSE_SITE:-}; L=${1:-}; NO=${2:-}
[[ "$L" =~ ^lesson-[0-9]{2}$ ]] && [ -n "$NO" ] || { sed -n 2,3p "$0"; exit 2; }
[ "${3:-}" = --approved ] || { echo "❌ 還沒有使用者同意，不上線"; exit 1; }
SRC=../互動版/index.html; [ -s $SRC ] && cmp -s out.html $SRC || { echo "❌ 互動版不是最新的，先跑 bash tools/make.sh check"; exit 1; }
[ -n "$SITE" ] || { echo "❌ 還沒設定網站位置，看 patterns/05-publish.md"; exit 1; }
[ -f "$SITE/部署/上傳.sh" ] || { echo "❌ 找不到 $SITE/部署/上傳.sh"; exit 1; }
grep -q "href=\"$L/\"" "$SITE/網站/index.html" || { echo "❌ 目錄頁還沒有 $L"; exit 1; }
TMP=$(mktemp -d); trap 'rm -rf "${TMP:?}"' EXIT
node - $SRC "$TMP/index.html" "$NO" <<'JS'
const fs = require('fs'), [, , a, b, no] = process.argv; let s = fs.readFileSync(a, 'utf8'); const one = (x, y) => { if (s.split(x).length !== 2) throw Error('找不到剛好一處：' + x); s = s.replace(x, () => y); };
one('<title>', `<meta name="robots" content="noindex"><title>${no}　`); one('<div id="ui" hidden>', '<div id="ui" hidden><a href="../" style="color:inherit;min-height:36px;display:flex;align-items:center;white-space:nowrap">← 目錄</a>'); fs.writeFileSync(b, s);
JS
node tools/scan.js "$TMP/index.html" "$SITE/網站/index.html"
mkdir -p "$SITE/網站/$L"; cp "$TMP/index.html" "$SITE/網站/$L/index.html"; [ -n "${DRY:-}" ] && { echo "（試跑，沒有上傳）"; exit 0; }
bash "$SITE/部署/上傳.sh"
