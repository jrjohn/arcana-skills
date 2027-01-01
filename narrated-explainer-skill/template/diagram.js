// 平面架構圖（SVG，1000×562.5）：改上半部的資料就好。on／glow 寫的是 script.js 的幕 id
import { sm, cl } from './panels.js';
const C = { blue: '#2459f0', green: '#0b9a63', orange: '#e0670f', navy: '#232a5c', line: '#8492a4', ink: '#131a24', sub: '#56616f' };
// 虛線框：x, y, 寬, 高, 名字
const ZONES = [[90, 130, 260, 280, '同事'], [650, 130, 260, 280, 'AI']];
// 圖示：中心 x, y、圖、名字、小字、哪幾幕發亮
const NODES = [
  { id: 'pc', x: 220, y: 240, icon: 'laptop', name: '電腦', sub: '印不出來', glow: ['intro', 'fix'] },
  { id: 'db', x: 780, y: 240, icon: 'db', name: '以前的紀錄', sub: '', glow: ['ask'] },
];
// 箭頭：轉折點（只走直角）、顏色、幾個小包、哪幾幕會動
const EDGES = [
  { p: [[270, 220], [724, 220]], c: C.blue, n: 6, on: ['ask', 'all'] },
  { p: [[724, 262], [270, 262]], c: C.orange, n: 6, on: ['fix', 'all'] },
];
// 鏡頭：圖上的點 x,y → 放在畫面的 X,Y，放大 s。卡片在右邊，所以有卡片的幕，主角放左邊（X 約 195）
const VIEW = { all: [500, 270, 500, 262, 1], pc: [220, 270, 195, 258, 1.15], db: [780, 270, 195, 258, 1.15] };
const SHOT = { intro: 'all', ask: 'db', fix: 'pc', all: 'all' }; // 每一幕用哪個鏡頭，每幕都要寫
const ICON = {
  laptop: `<rect x="-34" y="-28" width="68" height="44" rx="4" fill="${C.navy}"/><rect x="-28" y="-22" width="56" height="32" fill="#fff"/><path d="M-20 -13l7 6-7 6M-9 1h13" stroke="${C.navy}" stroke-width="3" fill="none"/><path d="M-44 20h88l-6 9h-76z" fill="${C.navy}"/>`,
  file: `<path d="M-21 -27h28l14 14v40h-42z" fill="#2f8fa8"/><path d="M7 -27v14h14z" fill="#bfe0e8"/><path d="M-12 -4h24M-12 6h24M-12 16h16" stroke="#fff" stroke-width="3"/>`,
  server: `<rect x="-31" y="-31" width="62" height="62" rx="5" fill="#ee8a1d"/>${[-17, 0, 17].map(y => `<rect x="-22" y="${y - 6.5}" width="44" height="13" rx="2.5" fill="#fff"/><circle cx="15" cy="${y}" r="2.7" fill="#ee8a1d"/>`).join('')}`,
  db: `<path d="M-48 -44v88a48 14 0 0 0 96 0v-88z" fill="${C.navy}"/>${['#7a35e8', C.green, C.blue].map((c, i) => { const y = -24 + i * 24; return `<path d="M-48 ${y}a48 14 0 0 0 96 0v14a48 14 0 0 1 -96 0z" fill="${c}"/>`; }).join('')}<ellipse cy="-44" rx="48" ry="14" fill="#525b9c"/>`,
};
// ── 以下通常不用改 ──
const tx = (x, y, s, z = 14, w = 400, c = C.ink) => `<text x="${x}" y="${y}" font-size="${z}" font-weight="${w}" fill="${c}" text-anchor="middle">${s}</text>`;
const round = p => p.map(([x, y], i) => { if (!i) return `M${x} ${y}`; if (i === p.length - 1) return `L${x} ${y}`; const d = (a, b) => { const l = Math.hypot(b[0] - a[0], b[1] - a[1]); return [a[0] + (b[0] - a[0]) * 10 / l, a[1] + (b[1] - a[1]) * 10 / l]; }; return `L${d(p[i], p[i - 1])}Q${x} ${y} ${d(p[i], p[i + 1])}`; }).join('');
const lenOf = p => p.slice(1).reduce((s, q, i) => s + Math.hypot(q[0] - p[i][0], q[1] - p[i][1]), 0);
const along = (p, d) => { for (let i = 1; i < p.length; i++) { const l = Math.hypot(p[i][0] - p[i - 1][0], p[i][1] - p[i - 1][1]); if (d <= l || i === p.length - 1) { const k = Math.min(1, d / l); return [p[i - 1][0] + (p[i][0] - p[i - 1][0]) * k, p[i - 1][1] + (p[i][1] - p[i - 1][1]) * k]; } d -= l; } };
const turn = p => Math.atan2(p.at(-1)[1] - p.at(-2)[1], p.at(-1)[0] - p.at(-2)[0]) * 180 / Math.PI;
const SVG = `<svg viewBox="0 0 1000 562.5" style="position:absolute;inset:0;width:100%;height:100%;overflow:visible" font-family='"PingFang TC","Microsoft JhengHei",sans-serif'><g id="cam">
${ZONES.map(([x, y, w, h, s]) => `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="16" fill="#fff" fill-opacity=".55" stroke="${C.ink}" stroke-width="2" stroke-dasharray="3 5"/>${tx(x + w / 2, y + h - 14, s, 15, 600)}`).join('')}
${EDGES.map(({ p }) => `<path class="e" d="${round(p)}" fill="none" stroke="${C.line}" stroke-width="2.2"/><path class="h" d="M-10 -5.5L1 0L-10 5.5z" fill="${C.line}" transform="translate(${p.at(-1)}) rotate(${turn(p)})"/>`).join('')}
<g id="pk">${EDGES.map(({ c, n }) => `<rect x="-6" y="-4" width="12" height="8" rx="2" fill="${c}"/>`.repeat(n)).join('')}</g>
${NODES.map(n => `<g transform="translate(${n.x} ${n.y})" data-n="${n.id}">${ICON[n.icon]}</g>${tx(n.x, n.y + 82, n.name, 16, 600)}${n.sub ? tx(n.x, n.y + 100, n.sub, 13, 400, C.sub) : ''}`).join('')}</g></svg>`;
export function makeDiagram(el, TI, act, endT) {
  const ids = Object.keys(TI), lost = ids.filter(i => !VIEW[SHOT[i]]), ghost = [...NODES.flatMap(n => n.glow), ...EDGES.flatMap(e => e.on), ...Object.keys(SHOT)].filter(i => !TI[i]);
  if (lost.length) throw Error('這些幕沒有設定鏡頭 SHOT：' + lost); if (ghost.length) throw Error('diagram.js 寫了不存在的幕：' + [...new Set(ghost)]);
  el.innerHTML = SVG; const q = s => [...el.querySelectorAll(s)], e = q('.e'), h = q('.h'), pk = q('#pk rect'), cam = el.querySelector('#cam'), N = Object.fromEntries(q('[data-n]').map(x => [x.dataset.n, x]));
  const K = ids.flatMap(id => { const [x, y, X, Y, s] = VIEW[SHOT[id]]; return [[TI[id].t - .5, x, y, X, Y, s], [TI[id].end + .4, x, y, X, Y, s * 1.03]]; }).sort((a, b) => a[0] - b[0]);
  return t => {
    el.style.opacity = (.1 + .9 * sm(TI[ids[0]].L.at(-1) - .7, TI[ids[0]].L.at(-1) - .1, t)) * (1 - sm(endT + .3, endT + 1.3, t)); el.style.visibility = t > endT + 1.3 ? 'hidden' : '';
    let n = K.findIndex(k => k[0] > t); if (n < 0) n = K.length; const a = K[Math.max(0, n - 1)], b = K[Math.min(K.length - 1, n)], x = a === b ? 0 : cl((t - a[0]) / (b[0] - a[0])), k = n % 2 ? x : x * x * (3 - 2 * x), v = a.map((w, i) => w + (b[i] - w) * k);
    cam.setAttribute('transform', `translate(${v[3]} ${v[4]}) scale(${v[5]}) translate(${-v[1]} ${-v[2]})`);
    let m = 0; EDGES.forEach(({ p, c, n: cnt, on }, i) => { const o = act(t, ...on), L = lenOf(p); e[i].setAttribute('stroke', o > .5 ? c : C.line); h[i].setAttribute('fill', o > .5 ? c : C.line); for (let j = 0; j < cnt; j++) { const r = pk[m++], u = ((j / cnt + t * 62 / L) % 1 + 1) % 1, [X, Y] = along(p, u * L); r.setAttribute('transform', `translate(${X} ${Y})`); r.setAttribute('opacity', o * sm(0, .08, u) * (1 - sm(.9, 1, u))); } });
    for (const d of NODES) { const o = act(t, ...d.glow); N[d.id].style.filter = o > .01 ? `drop-shadow(0 0 ${o * 7}px rgba(36,89,240,${o * .75}))` : ''; }
  };
}
