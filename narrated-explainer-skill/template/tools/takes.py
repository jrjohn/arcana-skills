# 某個字聽起來怪（機器量不出來）：多唸幾次，做試聽頁給使用者選
#   python tools/takes.py "句子裡的一段" [--as 步驟=步奏] [--n 8]　→ shots/試聽.html
#   python tools/takes.py "句子裡的一段" --use 6　→ 換成第 6 個（原本的會留一份在 voice/old/）
import sys, os, base64, argparse, shutil
from common import SC, V, say, wav
P = argparse.ArgumentParser(); P.add_argument('part'); P.add_argument('--as', dest='alt'); P.add_argument('--n', type=int, default=8); P.add_argument('--use', type=int); A = P.parse_args()
hit = [l for s in SC for l in s['lines'] if A.part in l]
if len(hit) != 1: sys.exit(f'要剛好找到一句，現在找到 {len(hit)} 句')
l, D = hit[0], 'shots/takes'; f = wav(l)
if A.use is not None:
    g = f'{D}/{A.use}.wav'; os.path.exists(g) or sys.exit('沒有這一個：' + g); open(D + '/line.txt').read() == l or sys.exit('試聽的是別句，先重跑')
    os.makedirs('voice/old', exist_ok=True); os.path.exists(f) and shutil.copy(f, 'voice/old/'); shutil.copy(g, f); print('換好了，接著跑 bash tools/make.sh check'); sys.exit()
import numpy as np, mlx.core as mx, soundfile as sf, librosa
from mlx_audio.tts.utils import load_model
g = load_model(os.path.expanduser(os.environ.get('TTS_BASE', '~/.cache/qwen-tts-base'))); shutil.rmtree(D, ignore_errors=True); os.makedirs(D); open(D + '/line.txt', 'w').write(l); rows = []
for k in range(A.n):
    t = say(l)
    if A.alt and k % 4: t = t.replace(*A.alt.split('='))
    mx.random.seed(900 + k); a = np.concatenate([np.array(r.audio) for r in g.generate(text=t, ref_audio=V['ref'], ref_text=V['ref_text'], lang_code='Chinese', temperature=.6, max_tokens=int(12.5 * (.45 * len(l) + 2)))]).astype(np.float32)
    w = np.where(np.sqrt(np.convolve(a ** 2, np.ones(480) / 480, 'same')) > .006)[0]
    if not len(w): continue
    a = a[max(0, w[0] - 960):w[-1] + 2400]; n = min(1200, len(a)); a[-n:] *= np.linspace(1, 0, n); sf.write(f'{D}/{k}.wav', a, 24000); rows.append((str(k), f'{D}/{k}.wav')); print(k, f'{len(a) / 24000:.1f} 秒', flush=True)
if os.path.exists(f): rows.insert(0, ('現在用的', f))
open('shots/試聽.html', 'w').write('<!doctype html><meta charset="utf-8"><title>試聽</title><style>body{font:20px/1.6 "PingFang TC",sans-serif;max-width:640px;margin:40px auto;padding:0 20px}audio{width:100%}</style><h2>' + l + '</h2>' + ''.join(f'<p><b>{n}</b><audio controls src="data:audio/wav;base64,{base64.b64encode(open(p, "rb").read()).decode()}"></audio></p>' for n, p in rows) + "<script>const a=[...document.querySelectorAll('audio')];a.forEach(x=>x.onplay=()=>a.forEach(y=>y!==x&&y.pause()))</script>"); print('shots/試聽.html')
