# 只改一句的後半，前半保留使用者選過的聲音：python tools/splice.py 舊錄音.wav "前半，" "新的後半。"
# 前半＋後半必須就是 script.js 裡現在的那一句
import sys, os, numpy as np, mlx.core as mx, soundfile as sf, librosa, mlx_whisper, re
from difflib import SequenceMatcher as M
from pypinyin import lazy_pinyin
from mlx_audio.tts.utils import load_model
from common import SC, V, say, wav
old, A, B = sys.argv[1:4]; any(A + B == l for s in SC for l in s['lines']) or sys.exit('劇本裡沒有這一句：' + A + B)
py = lambda s: lazy_pinyin(re.sub(r'\W', '', s)); tr = lambda a: mlx_whisper.transcribe(librosa.resample(a, orig_sr=24000, target_sr=16000), path_or_hf_repo='mlx-community/whisper-large-v3-turbo', language='zh')['text']; rms = lambda a: np.sqrt(np.mean(a[np.abs(a) > .01] ** 2)); pit = lambda a: float(np.nanmedian(librosa.pyin(a, fmin=120, fmax=450, sr=24000, hop_length=1024)[0]))
o, _ = librosa.load(old, sr=24000); q = np.sqrt(np.convolve(o ** 2, np.ones(480) / 480, 'same'))[::240] < .012; runs, i = [], 0
while i < len(q):
    j = i
    while j < len(q) and q[j]: j += 1
    if j - i >= 12: runs.append((i, j))
    i = max(j, i + 1)
best = None
for a, b in runs:  # 每個停頓都試切，聽寫最像前半的就是對的切點
    if a < 30: continue
    h = o[:a * 240 + 1200].copy(); n = min(1200, len(h)); h[-n:] *= np.linspace(1, 0, n); r = M(None, py(A), py(tr(h))).ratio()
    if best is None or r > best[0]: best = (r, h)
if not best or best[0] < .9: sys.exit('找不到切點，整句重錄比較好')
head = best[1]; g = load_model(os.path.expanduser(os.environ.get('TTS_BASE', '~/.cache/qwen-tts-base'))); pick = None
for k in range(6):
    mx.random.seed(70 + k); a = np.concatenate([np.array(r.audio) for r in g.generate(text=say(B), ref_audio=V['ref'], ref_text=V['ref_text'], lang_code='Chinese', temperature=.6, max_tokens=int(12.5 * (.45 * len(B) + 2)))]).astype(np.float32)
    w = np.where(np.sqrt(np.convolve(a ** 2, np.ones(480) / 480, 'same')) > .006)[0]
    if not len(w): continue
    a = a[max(0, w[0] - 480):w[-1] + 2400]; n = min(1200, len(a)); a[-n:] *= np.linspace(1, 0, n); s = M(None, py(B), py(tr(a))).ratio() * 10 - abs(np.log2(pit(a) / pit(head))) * 12
    if pick is None or s > pick[0]: pick = (s, a)
out = np.concatenate([head, np.zeros(7200, np.float32), pick[1] * rms(head) / rms(pick[1])]); sf.write(wav(A + B), out, 24000); print('寫好', wav(A + B), '聽寫：', tr(out))
