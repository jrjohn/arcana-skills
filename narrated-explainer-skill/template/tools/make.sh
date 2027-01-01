#!/bin/bash
# bash tools/make.sh preview → 無聲預覽＋每幕的圖（給使用者看，說「錄」才往下）
# bash tools/make.sh record　→ 錄音＋組成＋全部檢查 → ../互動版/index.html
# bash tools/make.sh check 　→ 不錄音，只重組＋全部檢查（只改畫面、或換過某句聲音後用）
set -uo pipefail; cd "$(dirname "$0")/.."; PY=~/.cache/narrated-explainer-venv/bin/python; S=$(date +%s); mkdir -p shots ../預覽 ../互動版; N=$(node -p "require('./config.json').name")
pr() { echo "── $1"; [ -x ~/bin/progress ] && ~/bin/progress "$N" "$1（$((($(date +%s) - S) / 60)) 分）"; return 0; }; die() { pr "❌ 失敗：$1"; exit 1; }
[ -x $PY ] && [ -d node_modules ] || die "還沒安裝，先跑 bash tools/setup.sh"
case "${1:-}" in
preview)
  $PY tools/voice.py --est && bash tools/build.sh || die 組版; node tools/mid.js .97 | xargs node tools/shot.js && node tools/jump.js || die 畫面
  cp out.html ../預覽/無聲預覽.html; cp shots/sheet.png ../預覽/全部畫面.png; pr "無聲預覽好了，等使用者看 50%";;
record|check)
  if [ "$1" = record ]; then pr "錄旁白 10%"; perl -e 'alarm 1500; exec @ARGV' $PY tools/clone.py 8 2>&1 | grep -vE 'Fetching|Loaded|Initialized|instantiate|^$'; [ ${PIPESTATUS[0]} = 0 ] || die 錄音; fi
  pr "組成 65%"; $PY tools/voice.py && bash tools/build.sh || die 組版
  pr "檢查 75%"; node tools/jump.js > shots/c-jump.txt 2>&1 & A=$!; node tools/play.js > shots/c-play.txt 2>&1 & B=$!; (node tools/mid.js .97 | xargs node tools/shot.js) > shots/c-shot.txt 2>&1 & C=$!; $PY tools/listen.py > shots/c-listen.txt 2>&1 & D=$!; bad=
  wait $A || bad="$bad jump"; wait $B || bad="$bad play"; wait $C || bad="$bad shot"; wait $D || bad="$bad listen"
  # 滑鼠的兩個檢查要單獨跑：跟別的一起跑會太慢而誤判
  node tools/rail.js > shots/c-rail.txt 2>&1 || bad="$bad rail"; node tools/dots.js > shots/c-dots.txt 2>&1 || bad="$bad dots"
  for f in jump play rail dots listen; do echo "[$f] $(tail -1 shots/c-$f.txt)"; done
  [ -z "$bad" ] || { for f in $bad; do echo "=== $f"; grep -vE '^✅|Fetching' shots/c-$f.txt | tail -12; done; die "檢查沒過：$bad"; }
  cp out.html ../互動版/index.html; cp shots/sheet.png ../預覽/全部畫面.png; pr "檢查都過了 90%";;
*) sed -n 2,4p "$0"; exit 2;;
esac
