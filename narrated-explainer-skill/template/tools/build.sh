#!/bin/bash
# 把全部包成一個 out.html（雙擊就能開，不用網路）
set -euo pipefail; cd "$(dirname "$0")/.."
npx esbuild main.js --bundle --minify --format=esm --loader:.m4a=dataurl --loader:.png=dataurl --loader:.jpg=dataurl --loader:.woff2=dataurl --outfile=.b.js --log-level=warning
node --input-type=module -e "
import f from 'fs'; const { META } = await import('data:text/javascript,' + encodeURIComponent(f.readFileSync('script.js', 'utf8')));
f.writeFileSync('out.html', f.readFileSync('page.html', 'utf8').replace('__TITLE__', () => META.title).replace('/*JS*/', () => f.readFileSync('.b.js', 'utf8').replace(/<\/script/g, '<\\\\/script')));"
rm -f .b.js; echo "out.html $(($(wc -c < out.html) / 1024)) KB"
