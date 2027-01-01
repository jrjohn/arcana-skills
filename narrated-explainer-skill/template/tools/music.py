# 自己合成的背景音樂（沒有版權問題）：輕柔鋪底＋一顆一顆的撥音。用法：music.py 秒數
import sys,numpy as np,soundfile as sf
SR=44100; T=float(sys.argv[1]); n=int(T*SR); out=np.zeros((n+SR*6,2)); B=60/84
f=lambda m:440*2**((m-69)/12); CH=[[50,57,62,66,69],[47,54,62,66,69],[43,50,59,62,66],[45,52,61,64,69]]
def add(t,x,p=.0,g=1):
    i=int(t*SR); x=x[:max(0,len(out)-i)]; out[i:i+len(x),0]+=x*g*np.cos((p+1)*np.pi/4); out[i:i+len(x),1]+=x*g*np.sin((p+1)*np.pi/4)
rg=np.random.default_rng(5); bar=8*B; k=0; t=0
while t<T:
    c=CH[k%4]; L=int((bar+2.5)*SR); tt=np.arange(L)/SR; env=np.clip(tt/2.2,0,1)*np.clip((bar+2.5-tt)/2.5,0,1)
    for j,m in enumerate(c):
        for d in(-.06,.06): x=sum(np.sin(2*np.pi*f(m+d)*h*tt+j)/h**2.4 for h in(1,2,3)); add(t,x*env,d*9,.030)
    if k>=1:
        for s in range(16):
            if rg.random()<.62:
                m=c[[2,4,3,4,2,3,4,3][s%8]]+12*(1+(s%5==0)); l=int(1.6*SR); q=np.arange(l)/SR; x=(np.sin(2*np.pi*f(m)*q)+.35*np.sin(4*np.pi*f(m)*q)*np.exp(-q*9))*np.exp(-q*4.2)*np.clip(q/.004,0,1); p=(s%4-1.5)*.4
                for e in range(4): add(t+s*B/2+e*B*.75,x,p*(-1)**e,.045*.42**e)
        for s in(0,4): l=int(1.5*SR); q=np.arange(l)/SR; add(t+s*B,np.sin(2*np.pi*f(c[0]-12)*q)*np.exp(-q*2.2)*np.clip(q/.01,0,1),0,.10)
    t+=bar; k+=1
out=out[:n]; out/=np.abs(out).max()/.7; sf.write('music.wav',out,SR)
