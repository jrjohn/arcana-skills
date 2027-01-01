# 破音字檢查：把那個字換成兩種唸法的同音字，看聲音比較像哪一個。clone.py 會用到，不用單獨跑
import re
import mlx.core as mx
from mlx_whisper.load_models import load_model
from mlx_whisper.audio import log_mel_spectrogram,pad_or_trim
from mlx_whisper.tokenizer import get_tokenizer
# (上下文正規式, 第幾個字要換, 正確同音字, 錯誤同音字)
R=[(r'(?<=[一幾每後第0-9])行','航杭吭','形型刑'),(r'(?<=執)行','形型刑','航杭吭'),(r'重(?=[建開灌新])','蟲崇','眾仲'),(r'重(?=[點要])','眾仲','蟲崇'),(r'長(?=[又期])|(?<=又)長|長(?=的)','常嘗','掌漲'),(r'還(?=[有剩找在是不])','孩','環'),(r'(?<=錯)覺','決絕','叫較'),(r'數(?=字)|(?<=分)數','樹術','鼠屬'),(r'空(?=的)','崆','控'),(r'(?<=向)量','亮諒','涼良'),(r'都(?=[去要會記放有是不找抄能拿])','兜','督嘟'),(r'(?<=[記問])得|(?<=找)得','德','底'),(r'更','庚耕','梗'),(r'(?<=[存])檔|檔(?=[案名])','黨擋','盪蕩'),(r'中(?=午)','鐘終','眾仲'),(r'中(?=毒)','眾仲','鐘終'),(r'降','匠醬','祥詳'),(r'(?<=冤)枉','往網','旺忘'),(r'應(?=[該])','英鷹','映硬'),(r'倒(?=推)','到道','島搗'),(r'處','處觸','楚儲')]
m=load_model('mlx-community/whisper-large-v3-turbo',mx.float16); tk=get_tokenizer(True,num_languages=m.num_languages,language='zh',task='transcribe'); pre=list(tk.sot_sequence_including_notimestamps)
def enc(a): return m.embed_audio(log_mel_spectrogram(pad_or_trim(a),n_mels=m.dims.n_mels)[None].astype(mx.float16))
S0=enc(mx.zeros(16000))
def lp(e,t):
    x=tk.encode(t); z=m.decoder(mx.array([pre+x]),e)[0][0].astype(mx.float32); z=z-mx.logsumexp(z,-1,keepdims=True); return sum(z[len(pre)-1+i,k].item() for i,k in enumerate(x))
def score(e,p,i,ok,no):
    g=lambda ch:lp(e,p[:i]+ch+p[i+1:])-lp(S0,p[:i]+ch+p[i+1:])
    return max(map(g,ok))-max(map(g,no))   # 多個同音字取最像的，單一個字會誤判
