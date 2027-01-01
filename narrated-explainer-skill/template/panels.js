// 右邊的說明卡。一幕一個，名字＝script.js 的 id（沒有卡片的幕不用寫）
// draw(t, L, e, r)：t 秒；L[i]＝第 i 句開始的時間；e＝這幕結束；r＝卡片。畫面只能由 t 決定，不可用亂數或累加
export const cl = x => Math.min(1, Math.max(0, x)), sm = (a, b, x) => { x = cl((x - a) / (b - a)); return x * x * (3 - 2 * x); };
export const show = (n, a, t, d = .5) => { const k = sm(a, a + d, t); n.style.opacity = k; n.style.transform = `translateY(${(1 - k) * .8}em)`; };
export const Q = (r, k) => [...r.querySelectorAll(`[data-k="${k}"]`)], one = (r, k) => r.querySelector(`[data-k="${k}"]`);
export const hd = (a, b = '') => `<div class="hd"><span>${a}</span><small>${b}</small></div>`;
const row = (a, b) => `<div data-k="l" style="display:grid;grid-template-columns:1fr auto;padding:.4em 0;border-bottom:1px solid var(--line)"><span>${a}</span>${b}</div>`;
export const PANELS = {
  // 範例一：一個問題＋找回來的清單
  ask: { html: `<div class="card">${hd('AI 問', '09:00')}<div style="font-size:calc(var(--u)*1.9)">印表機印不出來，以前怎麼解？</div></div><div class="card" data-k="f">${hd('找回來的', '最像的排前面')}${row('3 個月前：紙匣沒關好', '<b class="green">✓ 很像</b>')}${row('去年：換碳粉', '<span class="nul">不像</span>')}</div>`,
    draw(t, L, e, r) { show(one(r, 'f'), L[1] + .2, t); Q(r, 'l').forEach((n, i) => show(n, L[1] + .6 + i * .5, t)); } },
  // 範例二：人說一句（深色）＋結果（綠邊）
  fix: { html: `<div class="card dark">${hd('以前的紀錄說', '09:04')}<div style="font-size:calc(var(--u)*2.3);font-weight:600">紙匣沒有關好</div></div><div class="card" data-k="ok" style="border-left:calc(var(--u)*.5) solid var(--green)"><b class="green">✓ 推進去，可以印了</b></div>`,
    draw(t, L, e, r) { show(one(r, 'ok'), L[1] + .4, t); } },
};
