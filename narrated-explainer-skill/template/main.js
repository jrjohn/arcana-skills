import { META, BADGE, SCENES, END } from './script.js';
import { PANELS, sm } from './panels.js';
import { makeDiagram } from './diagram.js';
import VO from './voice.json';
import audioURL from './audio.m4a';
// 鐵則：畫面只由 t 決定，不用亂數、不累加。這樣點到哪裡都對，檢查工具也才有用。
const REC = new URLSearchParams(location.search).has('rec'), $ = s => document.querySelector(s), HOLD = 17; // HOLD：旁白結束後片尾停幾秒
if (SCENES.map(s => s.id).join() !== VO.scenes.map(s => s.id).join() || SCENES.some((s, i) => s.lines.length !== VO.scenes[i].lines.length)) throw Error('劇本和聲音時間表對不起來，先跑 tools/make.sh');
const ghost = Object.keys(PANELS).filter(i => !SCENES.some(s => s.id === i)); if (ghost.length) throw Error('panels.js 寫了不存在的幕：' + ghost);
const TI = {}; SCENES.forEach((s, i) => { TI[s.id] = { ...VO.scenes[i], L: VO.scenes[i].lines.map(l => l.t) }; });
const act = (t, ...ids) => Math.max(0, ...ids.map(id => sm(TI[id].t - .6, TI[id].t + .3, t) * (1 - sm(TI[id].end + .5, TI[id].end + 1.3, t))));
$('#name').innerHTML = `${META.title}<small>${META.sub}</small>`; $('#endt').innerHTML = `<h1>${END.title}</h1><p class="s">${END.lead}</p>${END.lines.map(l => `<p>${l}</p>`).join('')}`;
const diagram = makeDiagram($('#dg'), TI, act, VO.end);
const CK = [...new Set(SCENES.filter(s => s.clock).map(s => s.clock))]; $('#rail').innerHTML = CK.map(x => `<button type="button" title="跳到這裡並暫停">${x}</button>`).join(''); const ri = [...$('#rail').children];
for (const [id, p] of Object.entries(PANELS)) { p.el = document.createElement('div'); p.el.className = 'p' + (p.wide ? ' wide' : '') + ' ' + (p.cls || ''); p.el.innerHTML = p.html; p.el.dataset.p = id; $('#ps').append(p.el); }
const ET = [...$('#endt').children], first = SCENES[0].id;
function frame(t) {
  diagram(t); let side = 0, wide = 0;
  for (const [id, p] of Object.entries(PANELS)) { const s = TI[id], o = sm(s.t - .1, s.t + .5, t) * (1 - sm(s.end + .2, s.end + .7, t)); p.el.style.opacity = o; p.el.style.visibility = o < .01 ? 'hidden' : 'visible'; if (o >= .01) p.draw(t, s.L, s.end, p.el); if (p.wide) wide = Math.max(wide, o); else side = Math.max(side, o); }
  $('#side').style.opacity = side; $('#veil').style.opacity = wide * .9;
  const i = SCENES.findIndex((_, i) => t >= VO.scenes[i].t - .2 && t < VO.scenes[i].end + .6); let o = 0;
  if (i >= 0) { const q = SCENES[i], Z = VO.scenes[i], L = Z.lines, k = Math.max(0, L.findLastIndex(l => t >= l.t - .12)), b = q.st && BADGE[q.st], h = (q.clock ? q.clock + '　' : '') + q.title + (b ? `<span class="st ${b[1]}">${b[0]}</span>` : ''); if ($('#ttl')._h !== h) $('#ttl').innerHTML = $('#ttl')._h = h; $('#cap').textContent = q.lines[k]; $('#cap').style.opacity = sm(L[k].t - .12, L[k].t + .15, t); o = sm(Z.t - .2, Z.t + .2, t) * (1 - sm(Z.end + .2, Z.end + .6, t)); ri.forEach((e, n) => { const c = CK.indexOf(q.clock); e.className = n === c ? 'on' : n < c ? 'done' : ''; }); }
  $('#txt').style.opacity = o; const F = TI[first]; $('#name').style.opacity = sm(-.5, .3, t) * (1 - sm(F.L.at(-1) - .8, F.L.at(-1) - .2, t)); $('#rail').style.opacity = sm(F.end, F.end + .8, t) * (1 - sm(VO.end, VO.end + .8, t));
  const a = VO.end + 1.6; $('#fit').style.visibility = t > a ? 'hidden' : ''; $('#endt').style.visibility = t > a - .1 ? 'visible' : 'hidden'; ET.forEach((e, n) => { const k = sm(a + n * .9, a + .8 + n * .9, t); e.style.opacity = k; e.style.transform = `translateY(${(1 - k) * .4}em)`; });
}
let now = 0, DUR = 1; window.__frame = t => { frame(t); return true; };
(async () => {
  await document.fonts.ready; window.__DUR = DUR = Math.ceil(VO.end + HOLD); frame(0); window.__ready = true; if (REC) return;
  const au = $('#au'), go = $('#go'), bar = $('#bar'), pp = $('#pp'), tm = $('#tm'); au.src = URL.createObjectURL(new Blob([Uint8Array.from(atob(audioURL.slice(audioURL.indexOf(',') + 1)), c => c.charCodeAt(0))], { type: 'audio/mp4' }));
  await new Promise((ok, no) => { if (au.readyState > 0) return ok(); au.onloadedmetadata = ok; au.onerror = () => no(Error('聲音讀不到')); }); go.hidden = false; $('#ui').hidden = false; bar.max = DUR; let play = false, base = 0, at0 = 0, drag = false, hold = 0; const f2 = x => `${Math.floor(x / 60)}:${String(Math.floor(x % 60)).padStart(2, '0')}`;
  // 時間跟著聲音走；聲音播完（片尾）才用時鐘接下去
  const clock = () => !play ? now : (!au.paused && !au.ended) ? au.currentTime : Math.min(DUR, base + (performance.now() - at0) / 1000);
  const start = () => { if (now >= DUR - .05) now = 0; play = true; go.hidden = true; pp.textContent = '⏸'; base = now; at0 = performance.now(); if (now < au.duration - .05 || !au.duration) { au.currentTime = now; au.play().catch(sndErr); } }, stop = () => { now = clock(); play = false; au.pause(); pp.textContent = '▶'; };
  const sndErr = e => { if (e.name !== 'AbortError') $('#err').textContent = '聲音沒有播出來：' + e.message; };
  const seek = x => { hold = 0; now = Math.min(DUR, Math.max(0, x)); base = now; at0 = performance.now(); if (au.duration && now < au.duration - .05) { au.currentTime = now; if (play) au.play().catch(sndErr); } else au.pause(); if (!play) paint(); };
  const paint = () => { frame(Math.max(now, hold)); if (!drag) bar.value = now; tm.textContent = `${f2(now)} / ${f2(DUR)}`; };
  // 點時間點：跳到那一幕的開頭並停住；hold 讓停住時標題和字幕看得到，聲音仍從第一個字開始
  const jump = (a, h, e) => { stop(); go.hidden = true; seek(a); hold = h; paint(); e.blur(); }, toScene = (id, e) => jump(Math.max(0, TI[id].L[0] - .1), TI[id].L[0] + .3, e);
  ri.forEach((e, i) => { e.onclick = () => toScene(SCENES.find(s => s.clock === CK[i]).id, e); });
  // 進度條上面的小黑點：一幕一顆（最後一顆是片尾），點了到那一幕開頭並停住
  const dots = [...SCENES.map(s => ({ t: TI[s.id].L[0], n: (s.clock ? s.clock + '　' : '') + s.title, f: e => toScene(s.id, e) })), { t: VO.end + 6, n: '片尾', f: e => jump(VO.end + 6, 0, e) }];
  for (const d of dots) { const e = document.createElement('button'), p = d.t / DUR; e.type = 'button'; e.ariaLabel = e.dataset.n = d.n; e.style.left = `calc(8px + (100% - 16px) * ${p})`; e.className = p < .12 ? 'l' : p > .88 ? 'r' : ''; e.onclick = () => d.f(e); $('#dots').append(e); }
  go.onclick = start; pp.onclick = () => play ? stop() : start(); bar.step = .1; bar.oninput = () => { drag = true; if (play) stop(); go.hidden = true; seek(+bar.value); }; bar.onchange = () => { drag = false; bar.blur(); }; $('#fs').onclick = () => document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen?.();
  addEventListener('keydown', e => { if (e.target.tagName === 'BUTTON' && e.key === ' ') return; if (e.key === ' ') { e.preventDefault(); play ? stop() : start(); } if (e.key === 'ArrowRight') { e.preventDefault(); seek(now + 5); } if (e.key === 'ArrowLeft') { e.preventDefault(); seek(now - 5); } });
  let hide; const wake = () => { document.body.classList.remove('idle'); clearTimeout(hide); hide = setTimeout(() => play && document.body.classList.add('idle'), 2500); }; ['pointermove', 'pointerdown', 'keydown'].forEach(k => addEventListener(k, wake)); au.addEventListener('ended', () => { base = au.duration; at0 = performance.now(); });
  paint(); requestAnimationFrame(function loop() { if (play) { now = clock(); paint(); if (now >= DUR) stop(); } requestAnimationFrame(loop); });
})().catch(e => { console.error(e); $('#err').textContent = '畫面打不開：' + e.message; throw e; });
