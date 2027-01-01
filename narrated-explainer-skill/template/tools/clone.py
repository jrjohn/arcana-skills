# 錄旁白：每一句都照 narrator.json 的樣本（ref）唸，聲音才不會變。唸完檢查：同一人、音高、咬字、破音字、關鍵字；沒過就重唸，挑最好的
# 用法：python tools/clone.py [最多幾次]　錄過的不重錄
import sys, os, re
import numpy as np, mlx.core as mx
from common import SC, V, say, wav
from poly import R, enc, score
N = int(sys.argv[1]) if len(sys.argv) > 1 else 8
import soundfile as sf, librosa, mlx_whisper
from mlx_audio.tts.utils import load_model as tts
from pypinyin import lazy_pinyin
from difflib import SequenceMatcher as M
g = tts(os.path.expanduser(os.environ.get('TTS_BASE', '~/.cache/qwen-tts-base')))
def cn(n):
    n = int(n)
    if n == 0: return '零'
    o, z = '', False
    for u, c in ((10000, '萬'), (1000, '千'), (100, '百'), (10, '十'), (1, '')):
        d, n = divmod(n, u)
        if d: o += ('零' if z else '') + (cn(d) if d > 9 else '零一二三四五六七八九'[d]) + c; z = False
        elif o and n: z = True
    return o[1:] if o.startswith('一十') else o
py = lambda x: lazy_pinyin(re.sub(r'\W', '', re.sub(r'\d+', lambda k: cn(k.group()), x)).replace('两', '二').replace('兩', '二'))
def emb(a): e = np.array(g.extract_speaker_embedding(mx.array(a))).ravel(); return e / np.linalg.norm(e)
def pitch(a): f = librosa.pyin(a, fmin=120, fmax=450, sr=24000, hop_length=1024)[0]; return float(np.nanmedian(f))
ra, _ = librosa.load(V['ref'], sr=24000); RE, RP = emb(ra), pitch(ra); SWAP = [('一行', '一航'), ('幾行', '幾航'), ('重灌', '蟲灌'), ('錯覺', '錯決'), ('檔案', '黨案'), ('病毒檔', '病毒黨'), ('紀錄檔', '紀錄黨'), ('安裝檔', '安裝黨'), ('冤枉', '冤往'), ('從頭', '從頭')]
# 「行（ㄏㄤˊ）」常唸錯，破音字檢查也抓不到→ 旁白直接禁用，改用「筆」
BAN = [l for s in SC for l in s['lines'] if re.search(r'[一幾每後]行', l)]
if BAN: sys.exit('旁白有唸不準的「行」，請換詞：' + '／'.join(BAN))
bad = []
for s in SC:
    for l in s['lines']:
        t, f = say(l), wav(l)
        if os.path.exists(f): continue
        p = re.sub(r'[「」]', '', l); best = None; v = t
        for x, y in SWAP: v = v.replace(x, y)
        for k in range(N):
            mx.random.seed(501 + k); a = np.concatenate([np.array(r.audio) for r in g.generate(text=v if k % 2 else t, ref_audio=V['ref'], ref_text=V['ref_text'], lang_code='Chinese', temperature=.6, max_tokens=int(12.5 * (.45 * len(py(p)) + 2)))]).astype(np.float32)
            e = np.sqrt(np.convolve(a ** 2, np.ones(480) / 480, 'same')); w = np.where(e > .006)[0]
            if not len(w): continue
            a = a[max(0, w[0] - 960):w[-1] + 2400]; a[-1200:] *= np.linspace(1, 0, min(1200, len(a)))
            b = librosa.resample(a, orig_sr=24000, target_sr=16000); h = mlx_whisper.transcribe(b, path_or_hf_repo='mlx-community/whisper-large-v3-turbo', language='zh')['text']
            r = M(None, py(p), py(h)).ratio(); sim = float(emb(a) @ RE); dp = abs(np.log2(pitch(a) / RP)) * 12; rate = len(a) / 24000 / len(py(p)); en = enc(mx.array(b)); q = [(round(score(en, p, m_.start(), ok, no), 1), p[m_.start()]) for rx, ok, no in R for m_ in re.finditer(rx, p)]; z = min([d for d, _ in q] + [9])
            must = all(''.join(py(w)) in ''.join(py(h)) for w in V.get('must', []) if w in p)  # 關鍵字一定要聽得出來
            pts = (0 if must else -50) + 25 * r + 60 * min(sim, .995) - 1.2 * max(0, dp - 1) + min(z, 1) - 40 * max(0, abs(rate - .23) - .05)
            if best is None or pts > best[0]: best = (pts, a, r, sim, dp, z, h, k + 1, q, must)
            if must and r >= .97 and sim >= .985 and dp <= 1.6 and z >= 0 and .17 < rate < .3: break
        _, a, r, sim, dp, z, h, k, q, must = best; sf.write(f, a, 24000); ok = must and r >= .95 and sim >= .98 and dp <= 2 and z >= -.7
        ok or bad.append(l); print('✅' if ok else '❓', f'第{k}次 咬字{r:.2f} 同一人{sim:.3f} 音高差{dp:.1f}半音 破音{z}', p, '' if r >= .97 else '→ ' + h, [x for x in q if x[0] < 0] or '', flush=True)
print('錄好了' if not bad else '❓ 這幾句要用耳朵聽，或換字：' + '／'.join(bad))
