#!/bin/bash
# 範本自我檢查（不需要聲音模型）：bash selftest.sh　要有 node、ffmpeg、Chrome、python3＋numpy
set -euo pipefail; cd "$(dirname "$0")"; D=$(mktemp -d); trap 'rm -rf "${D:?}"' EXIT; PY=${PY:-python3}
for f in template/tools/*.sh; do bash -n "$f"; done; for f in template/tools/*.js; do node --check "$f"; done
for f in template/tools/*.py; do "$PY" -c "import ast,sys;ast.parse(open(sys.argv[1],encoding='utf-8').read())" "$f"; done
mkdir "$D/原始碼"; cp -R template/. "$D/原始碼/"; cd "$D/原始碼"; npm i --silent --no-fund --no-audit
node tools/scan.js --selftest
"$PY" tools/voice.py --est; bash tools/build.sh                                    # 沒錄音也要能做無聲預覽
node tools/jump.js --selftest; node tools/jump.js; node tools/play.js | tail -1; node tools/rail.js | tail -1; node tools/dots.js | tail -1
if "$PY" tools/voice.py 2>/dev/null; then echo "❌ 沒錄音卻說組好了"; exit 1; fi
if COURSE_SITE=/nonexistent bash tools/publish.sh lesson-02 第二課 >/dev/null; then echo "❌ 沒同意卻能上線"; exit 1; fi
echo "✅ 範本可以用"
