# 組聲音：python tools/voice.py [--est]　→ voice.json（時間表）、audio.m4a（旁白＋音樂）
# --est＝還沒錄音，用字數估時間，聲音是空白的（做無聲預覽用）。沒有 music.wav 會自己合成一段（沒有版權問題）
import os, re, sys, json, subprocess
import numpy as np
from common import SC, GAP, wav
SR, EST, MUSIC = 24000, '--est' in sys.argv, os.environ.get('MUSIC', 'music.wav')
def speak(l):
    import soundfile as sf
    f = wav(l)
    if not os.path.exists(f): sys.exit('還沒錄：' + l + '　→ 先跑 tools/clone.py')
    a, _ = sf.read(f, dtype='float32'); return a * (.11 / np.sqrt(np.mean(a[np.abs(a) > .01] ** 2)))  # 每句調成一樣大聲
t, sc, clips = GAP['lead'], [], []
for s in SC:
    o = dict(id=s['id'], t=round(t, 3), lines=[])
    for i, l in enumerate(s['lines']):
        if EST: d = len(re.sub(r'\W', '', l)) * .21 + .3
        else: a = speak(l); d = len(a) / SR; clips.append((t, a))
        o['lines'].append(dict(t=round(t, 3), end=round(t + d, 3))); t += d + GAP['line']
    t -= GAP['line']; o['end'] = round(t, 3); sc.append(o); t += GAP['scene']
end = round(t - GAP['scene'] + GAP['tail'], 3); json.dump(dict(scenes=sc, end=end), open('voice.json', 'w')); print('旁白到', round(end, 1), '秒')
if EST: subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', str(end + 16), 'audio.m4a'], check=True); sys.exit()
import soundfile as sf
if not os.path.exists(MUSIC): subprocess.run([sys.executable, 'tools/music.py', '180'], check=True)
T = end + 17; v = np.zeros(int(T * SR), np.float32)
for t, a in clips: i = int(t * SR); v[i:i + len(a)] += a
sf.write('voice/all.wav', v, SR)
# 說話時音樂自動變小聲；最後 6 秒漸弱
subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', 'voice/all.wav', '-stream_loop', '-1', '-i', MUSIC, '-filter_complex',
  f"[0:a]aresample=48000,highpass=f=65,equalizer=f=180:t=q:w=1:g=1.5,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=160:makeup=1.6,aecho=.9:.5:38|61:.06|.04,aformat=channel_layouts=stereo,asplit[v][k];[1:a]aresample=48000,aformat=channel_layouts=stereo,volume=.34,atrim=0:{T},afade=t=in:d=2.5,afade=t=out:st={T-6}:d=6[m];[m][k]sidechaincompress=threshold=.02:ratio=5:attack=120:release=900[d];[v][d]amix=2:normalize=0:duration=first,loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[o]",
  '-map', '[o]', '-t', str(T), '-c:a', 'aac', '-b:a', '128k', 'audio.m4a'], check=True); print('audio.m4a 好了', round(T, 1), '秒')
