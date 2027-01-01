# 成品聽寫：從最後的 audio.m4a 一幕一幕切出來，聽寫後跟劇本比對。抓「錄對了但組錯」的問題
import sys, re, json, subprocess, numpy as np, mlx_whisper
from difflib import SequenceMatcher as M
from pypinyin import lazy_pinyin
from common import SC
T = json.load(open('voice.json'))['scenes']; bad = 0
a = np.frombuffer(subprocess.check_output(['ffmpeg', '-v', 'error', '-i', 'audio.m4a', '-ar', '16000', '-ac', '1', '-f', 'f32le', '-']), np.float32)
dig = lambda s: re.sub(r'\d+', lambda m: ''.join('零一二三四五六七八九'[int(c)] for c in m.group()) if len(m.group()) > 2 else {1: lambda n: '零一二三四五六七八九'[n], 2: lambda n: ('' if n < 20 else '零一二三四五六七八九'[n // 10]) + '十' + ('' if n % 10 == 0 else '零一二三四五六七八九'[n % 10])}[len(str(int(m.group())))](int(m.group())), s)
py = lambda s: lazy_pinyin(re.sub(r'\W', '', dig(s)))
for s, t in zip(SC, T):
    h = mlx_whisper.transcribe(a[int((t['t'] - .1) * 16000):int((t['end'] + .3) * 16000)], path_or_hf_repo='mlx-community/whisper-large-v3-turbo', language='zh')['text']; r = M(None, py(''.join(s['lines'])), py(h)).ratio(); ok = r >= .9; bad += not ok
    print('✅' if ok else '❓', s['id'], f'{r:.2f}', '' if r >= .97 else '聽到：' + h, flush=True)
print('✅ 成品聲音都對得上' if not bad else f'❓ {bad} 幕要用耳朵聽'); sys.exit(1 if bad else 0)
