// 找畫面突然跳動：一格一格走完整支，量每張卡、每個圖示「看得見的時候」位置和透明度，前後兩格差太多就列出來
// 用法：node tools/jump.js [起 迄]；自我測試：node tools/jump.js --selftest（故意弄壞，一定要抓得到）
const { cfg, openPage } = require('./lib');
const walk = (a, b, fps, sab, last) => {
  const E = [...document.querySelectorAll('#cam, #cam [data-n], #pl > g, .p, .p .card, .p [data-k], #side, #veil, #endt > *')], o = [], S = E.map(() => []); let p = null;
  const vis = e => { let v = 1; for (let n = e; n && n !== document.body; n = n.parentElement) { const c = getComputedStyle(n); if (c.visibility === 'hidden' || c.display === 'none') return 0; v *= +c.opacity * (+(n.getAttribute('opacity') ?? 1)); if (v < .02) return 0; } return v; };
  for (let i = a; i < b; i++) { __frame(i / fps); if (sab && i === sab) E[0].setAttribute('transform', 'translate(300 200)');
    const q = E.map(e => { const v = vis(e); if (!v) return null; const r = e.getBoundingClientRect(); return [v, r.x / innerWidth * 100, r.y / innerWidth * 100]; });
    if (p) q.forEach((c, k) => { const d = p[k]; S[k].push([Math.abs((c?.[0] || 0) - (d?.[0] || 0)), c && d && Math.min(c[0], d[0]) > .15 ? Math.hypot(c[1] - d[1], c[2] - d[2]) : 0]); });
    p = q; }
  // 平順的快速移動不算：要比前後第 2、3 格大很多才是「突然」（不看緊鄰的格：閃一下再彈回來，緊鄰那格也會很大）
  const spike = (z, i, m, lim) => z[i][m] > lim && z[i][m] > 1.8 * Math.max(...[-3, -2, 2, 3].map(j => z[i + j]?.[m] ?? 0));
  S.forEach((z, k) => z.forEach((v, i) => { if ((i < 3 && a > 0) || (i >= z.length - 3 && !last)) return; /* 分段的接縫：前後格不夠比，隔壁那段會看到 */ if (spike(z, i, 0, .4) || spike(z, i, 1, 1)) o.push([(a + i + 1) / fps, E[k].id || E[k].dataset.n || E[k].dataset.k || E[k].className.toString(), +v[0].toFixed(2), +v[1].toFixed(1)]); }));
  return [b - a, E.length, o]; };
(async () => {
  const st = process.argv.includes('--selftest'), n = st ? 1 : 6, num = process.argv.slice(2).filter(x => !x.startsWith('--')).map(Number), f = cfg.fps;
  const { br, g } = await openPage(64, 36), dur = await g.evaluate(() => __DUR); await br.close();
  const A = Math.floor((num[0] || 0) * f), B = Math.ceil(Math.min(dur, num[1] || (st ? 12 : dur)) * f);
  const R = await Promise.all(Array.from({ length: n }, async (_, k) => { const { br, g } = await openPage(960, 540), r = await g.evaluate(walk, Math.max(0, Math.floor(A + (B - A) * k / n) - 4), Math.min(Math.floor(dur * f), Math.floor(A + (B - A) * (k + 1) / n) + 4), f, st ? 300 : 0, k === n - 1); await br.close(); return r; }));
  const bad = R.flatMap(r => r[2]), N = R.reduce((s, r) => s + r[0], 0); if (!R[0][1]) throw Error('一個元件都沒找到，等於沒檢查');
  if (st) { const hit = bad.some(x => Math.abs(x[0] - 300 / f) < .01); console.log(hit ? '✅ 自我測試：故意弄壞有抓到' : '❌ 自我測試：沒抓到'); process.exit(hit ? 0 : 1); }
  console.log(`看了 ${N} 格、每格 ${R[0][1]} 個元件；`, bad.length ? '⚠️ 可能跳動 ' + bad.length + ' 處：\n' + bad.slice(0, 40).map(x => `${x[0].toFixed(2)}秒 ${x[1]} 透明度差${x[2]} 移動${x[3]}%`).join('\n') : '✅ 沒有突然跳動'); process.exit(bad.length ? 1 : 0);
})().catch(e => { console.error('失敗：', e.message); process.exit(1); });
