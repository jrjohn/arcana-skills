# 共用：讀劇本、算錄音檔名。錄音檔名跟「唸的文字」綁在一起，文字或 say 改了才會重錄
import json, re, subprocess, hashlib, os
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))); os.makedirs('voice', exist_ok=True)
J = json.loads(subprocess.check_output(['node', '--input-type=module', '-e', "import fs from 'fs';import('data:text/javascript,'+encodeURIComponent(fs.readFileSync('script.js','utf8'))).then(m=>console.log(JSON.stringify({s:m.SCENES,g:m.GAP})))"]))
SC, GAP, V = J['s'], J['g'], json.load(open('narrator.json'))
SAY = [('「', ''), ('」比', '，比'), ('」', '')] + [tuple(x) for x in V.get('say', [])]  # 只改唸法，字幕不變
def say(t):
    for a, b in SAY: t = t.replace(a, b)
    return t
def wav(l): return 'voice/' + hashlib.sha1((V['speaker'] + V['style'] + say(l)).encode()).hexdigest()[:12] + '.wav'
