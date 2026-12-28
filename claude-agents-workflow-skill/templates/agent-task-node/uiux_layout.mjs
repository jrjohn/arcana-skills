// 排版檢查。可以單獨搬走：不依賴別的檔案，只要瀏覽器頁面裡有 <main id="phone">。
// 用法（Playwright）：
//   for (const m of await page.evaluate(layoutFn, NAMES)) …                    文字被切掉、跑出畫面、和底色太像看不見
//   const { out, n } = await page.evaluate(alignFn, [畫面ID, TAB, LEFT, NAMES]);  out＝[項目, 說明] 的清單
//        center 按鈕組置中、間距一樣（差 2px 內）   list 清單左邊對齊、分隔線不多不少   current 亮的分頁＝目前頁面   proto 截圖有原型自己的東西
//   for (const m of await page.evaluate(touchFn, NAMES)) …            手機和平板：44px、不左右捲、不疊、小視窗按得到
//   const { out, more } = await page.evaluate(floatFn, NAMES);               捲到底，浮動按鈕有沒有蓋住字（more＝這頁可以捲）
// 量之前：先把滑鼠移開（避免 hover），等動畫停。壞例子在 check.mjs --selftest
// 換專案時只要換三份設定，函式不用改：
//        NAMES 這個專案的 class 名稱　TAB 哪一頁亮哪個底部分頁　LEFT 本來就該靠左的按鈕群（要寫原因）
//   alignFn 另外回傳 n＝各項各量了幾個。量到 0 個＝沒有檢查，不能當成通過
//   layoutFn、floatFn、touchFn 找不到 NAMES.root 會直接出錯，不會默默通過
export const NAMES = {
  root: '#phone',                      // 整個畫面
  scroll: '.scroll',                   // 上下捲的內容區
  hscroll: '.hs',                      // 本來就可以左右滑的一排
  hscrollOk: '',                       // 手機上准許左右滑的一排（例如 '.hs'）。空的＝一個都不准
  overlay: '.ov', opened: '.open',     // 跳出視窗的遮罩；打開時多的 class
  dialog: '.dlg,.sheet', btns: '.btns', // 跳出視窗本體；裡面那排按鈕
  frame: 'button,.btn,.bub,.card,.kd,.dlg', // 字不可以跑出去的框
  tab: '.tab', tabs: '.tabs', on: '.cur,[aria-current]', // 底部分頁的一格、整排、亮著的那格
  nav: '.nv', drawer: '.sd', drawerOn: '.mo', // 側邊選單、窄螢幕收起來的外層、打開時 root 多的 class
  message: '.msg',                     // 一則對話
  listItem: '.row,.it,.iv,.td,.cr,.rm,.mi,.kc,.inf>div', // 清單的一列
  listLine: '.row,.it,.iv,.td,.cr,.inf>div', // 中間要有分隔線的列
  listBox: '.card,.wk,.sheet,.inf,.bx,.scroll', listSkip: '.g4,.g,.mg', // 清單的外框；格狀排列不算清單
  nested: '.kd', menuItem: '.mi',      // 縮排的下一層；選單的一項（和一般列分開比）
  skip: '.av,.ric,.tw,svg,.ph,[data-el=btn_avatar]', // 一列最前面的頭像、圖示，不拿來比文字左邊
  field: '.sl',                        // 長得像輸入框的按鈕
  end: '[data-end]',                   // 故意推到最右邊的那一顆，不算間距
  search: '.find',                     // 搜尋框：量整個框的高度
  tapSkip: '.sc0',                     // 不用查 44px 的東西（要寫原因：整塊背景）
  layers: '.dlg,.sheet,.th,.ct,.nv,.lg,.sf,.cd', // 不同層的按鈕不比有沒有疊
  proto: '#panel,#pbtn,.hl',           // 原型自己的東西，截圖不可以有
};
// 底部分頁：這幾個畫面要亮哪一個
export const TAB = { 'SCR-WORK-001-workbench': '工作台', 'SCR-MSG-001-chat-list': '聊天', 'SCR-WORK-010-directory': '通訊錄', 'SCR-CALL-001-call-history': '通話', 'SCR-PROFILE-001-me': '我的' };
// 本來就該靠左的按鈕群（不查置中，間距照查）。要加新的一定要寫原因
export const LEFT = { '.mg': '圖示格子，照順序從左排，最後一排可以不滿', '.hs': '可以左右滑的一排', '.ta1': '寫在文字下面的小按鈕', '.pic div': '頭像右邊的按鈕', '.rx': '訊息下面的表情回應', '#kl.g': '收藏的格狀卡片，照順序從左排', '.act': '後台卡片裡的按鈕，靠左', '.rgs': '各區卡片，放不下就換行，照順序從左排', 'tbody': '表格變成的卡片，照順序從左排', '.mc': '數字卡片，放不下就換行', '.cds [data-t=act]': '卡片下面的按鈕', '.pad': '手機數字鍵盤，0 固定在中間、刪除在右邊' };
// 在頁面裡量：文字有沒有被切掉、跑出畫面、跑出按鈕
export const layoutFn = N => { const root = document.querySelector(N.root) || document.body, R = root.getBoundingClientRect(), out = new Set(), w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let t; t = w.nextNode();) { const s = t.data.trim(); if (!s) continue; const p = t.parentElement; if (p.closest('[aria-hidden=true],svg,script,style')) continue; const cs = getComputedStyle(p); if (cs.visibility === 'hidden') continue;
    const r = document.createRange(); r.selectNodeContents(t);
    for (const b of r.getClientRects()) { if (b.width < 1) continue; let vs = false, hs = false, bad = '';
      for (let a = p; a && a !== root.parentElement; a = a.parentElement) { const c = getComputedStyle(a), k = a.getBoundingClientRect(); const ox = c.overflowX, oy = c.overflowY;
        if (c.textOverflow === 'ellipsis') { hs = true; }
        if (a.matches(N.hscroll)) hs = true;
        if (!hs && ox !== 'visible' && (b.right > k.right + 1.5 || b.left < k.left - 1.5)) bad = '左右被切掉';
        if (/auto|scroll/.test(oy)) vs = true;
        if (!vs && /hidden|clip/.test(oy) && (b.bottom > k.bottom + 2 || b.top < k.top - 2)) bad = '上下被切掉';
        if (!hs && a.matches(N.frame) && (b.right > k.right + 1.5 || b.left < k.left - 1.5)) bad = '跑出框框';
        if (bad) break; }
      if (!bad && !hs && (b.right > R.right + 1 || b.left < R.left - 1)) bad = '跑出畫面左右'; if (!bad && !vs && (b.bottom > R.bottom + 1 || b.top < R.top - 1)) bad = '跑出畫面上下';
      if (bad) out.add(bad + '：「' + s.slice(0, 24) + '」'); }
    // 字和底色太像，看不見（底色是圖片或漸層的不算）
    { const b = r.getBoundingClientRect(); if (b.width > 1 && !p.closest('[hidden]') && !p.closest(':disabled')) { const rgb = x => (x.match(/[\d.]+/g) || []).map(Number); let bg = null; for (let a = p; a; a = a.parentElement) { const c = getComputedStyle(a); if (c.backgroundImage !== 'none') { bg = 0; break; } const v = rgb(c.backgroundColor); if (v.length && (v[3] ?? 1) > .9) { bg = v; break; } if (v.length && v[3] > .05 || c.position === 'absolute') { bg = 0; break; } }
      if (bg) { const L = v => { const f = x => (x /= 255) <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4; return .2126 * f(v[0]) + .7152 * f(v[1]) + .0722 * f(v[2]); }, a = L(rgb(cs.color)), z = L(bg), k = (Math.max(a, z) + .05) / (Math.min(a, z) + .05); if (k < 2) out.add('字和底色太像，看不見：「' + s.slice(0, 24) + '」'); } } } }
  // 輸入框的字變兩行，框沒有跟著變高，字會被切一半
  for (const e of root.querySelectorAll('textarea')) if (e.offsetParent && e.value && e.scrollHeight > e.clientHeight + 4 && e.clientHeight < 88) out.add('輸入框的字被切掉：「' + e.value.slice(0, 16) + '」');
  for (const e of root.querySelectorAll(N.scroll)) if (e.scrollWidth > e.clientWidth + 1) out.add('內容太寬，會左右晃');
  return [...out]; };
// 在頁面裡量排版。回傳 [檢查項, 說明]
export const alignFn = ([scr, TAB, LEFT, N]) => { const root = document.querySelector(N.root), R = root.getBoundingClientRect(), out = [], n = { center: 0, list: 0, message: 0, current: 0, proto: 1 }, opened = N.overlay + N.opened, add = (c, m) => out.push([c, m]);
  // 不能捲的外框被偷偷捲走，整個畫面會歪掉
  for (const e of [root, ...root.querySelectorAll('*')]) if ((e.scrollTop > 1 || e.scrollLeft > 1) && !/auto|scroll/.test(getComputedStyle(e).overflow) && !e.matches('input,textarea')) add('center', `「${(e.innerText || e.className || '').toString().trim().slice(0, 14)}」整塊被偷偷推走 ${e.scrollTop || e.scrollLeft}px`);
  // 跳出視窗的灰色遮罩要蓋滿整個畫面，視窗不可以超出去
  for (const o of root.querySelectorAll(opened)) { const r = o.getBoundingClientRect(); if (Math.abs(r.top - R.top) > 1 || Math.abs(r.bottom - R.bottom) > 1 || Math.abs(r.left - R.left) > 1 || Math.abs(r.right - R.right) > 1) add('center', `跳出視窗 ${o.id} 的遮罩沒有蓋滿畫面`); }
  const vis = e => { const r = e.getBoundingClientRect(), c = getComputedStyle(e); return r.width > 1 && r.height > 1 && c.visibility !== 'hidden' && c.display !== 'none'; }, nm = e => (e.innerText || e.getAttribute('aria-label') || e.className || '').replace(/\s+/g, ' ').trim().slice(0, 14);
  const FIELD = 'input:not([type=checkbox]):not([type=radio]),select,textarea,' + N.field;
  const isB = e => e.matches('button,[role=button],' + N.tab), left = Object.keys(LEFT).join(',');
  for (const P of [root, ...root.querySelectorAll('*')]) { if (P.closest('svg')) continue; // 空白的佔位格看不見，不算；它常常就是沒置中的原因
    const blank = e => !e.children.length && !e.textContent.trim() && !isB(e) && !e.matches('img,input,canvas,video') && /, 0\)$|transparent/.test(getComputedStyle(e).backgroundColor) && getComputedStyle(e).backgroundImage === 'none';
    const all = [...P.children].filter(e => vis(e) && !blank(e) && !/absolute|fixed/.test(getComputedStyle(e).position)); let bs = all.filter(isB); if (bs.length < 2 || !vis(P)) continue;
    // 混進一兩格不是按鈕的（例如「按住說話」），只要長得一樣就當成同一組，不可以整組跳過
    { const c0 = bs[0].classList[0], ws = all.map(e => e.getBoundingClientRect().width); if (bs.length < all.length && bs.length >= all.length / 2 && c0 && all.every(e => e.classList.contains(c0)) && Math.max(...ws) - Math.min(...ws) <= 2) bs = all; }
   
    const box = e => e.getBoundingClientRect(), w0 = box(bs[0]).width, same = bs.every(b => Math.abs(box(b).width - w0) <= 2), pure = bs.length === all.length; if (!pure && !(same && bs.length >= 3)) continue;
    if ([...P.childNodes].some(t => t.nodeType === 3 && t.data.trim())) continue;
    const rows = []; for (const b of bs) { const r = box(b), y = (r.top + r.bottom) / 2, k = rows.find(x => Math.abs(x.y - y) <= 4); k ? k.l.push(b) : rows.push({ y, l: [b] }); }
    if (rows.every(r => r.l.length === 1)) continue; // 直的清單
    const c = getComputedStyle(P), p = box(P), L = p.left + parseFloat(c.paddingLeft) + parseFloat(c.borderLeftWidth), Rr = p.right - parseFloat(c.paddingRight) - parseFloat(c.borderRightWidth);
    for (const r of rows) { n.center++; const l = r.l.map(box).sort((a, b) => a.left - b.left), t = r.l.map(nm).join('、'), mid = (l[0].left + l.at(-1).right) / 2;
      if (pure && !P.matches(left)) { const d = mid - (L + Rr) / 2; if (Math.abs(d) > 2) add('center', `「${t}」偏${d < 0 ? '左' : '右'} ${Math.abs(d).toFixed(0)}px`); if (!root.querySelector(N.nav) && p.width > R.width * .7 && Math.abs(mid - (R.left + R.right) / 2) > 2) add('center', `「${t}」沒有在畫面正中間`); }
      const so = r.l.slice().sort((a, b) => box(a).left - box(b).left), g = l.slice(1).map((x, i) => all[all.indexOf(so[i]) + 1] === so[i + 1] && !so[i + 1].matches(N.end) ? x.left - l[i].right : null).filter(x => x !== null); if (g.length > 1 && Math.max(...g) - Math.min(...g) > 2) add('center', `「${t}」間距不一樣：${g.map(x => x.toFixed(0)).join('、')}`); } }
  // 同一排的按鈕要一樣高、上下對齊（這條不看置中，所以高低差很多也抓得到）
  for (const P of [root, ...root.querySelectorAll('*')]) { const bs = [...P.children].filter(e => isB(e) && vis(e) && !/absolute|fixed/.test(getComputedStyle(e).position)); for (let i = 1; i < bs.length; i++) { const a = bs[i - 1], b = bs[i]; if (a.classList[0] !== b.classList[0]) continue; const x = a.getBoundingClientRect(), y = b.getBoundingClientRect(), beside = y.left >= x.right - 1 || x.left >= y.right - 1, over = Math.min(x.bottom, y.bottom) - Math.max(x.top, y.top); if (beside && over > Math.min(x.height, y.height) * .3 && (Math.abs(x.top - y.top) > 2 || Math.abs(x.bottom - y.bottom) > 2)) add('center', `「${nm(a)}」和「${nm(b)}」在同一排，卻一高一低（差 ${Math.max(Math.abs(x.top - y.top), Math.abs(x.bottom - y.bottom)).toFixed(0)}px）`); } }
  // 左右兩欄的表單，第幾格就要和第幾格一樣高
  for (const P of root.querySelectorAll('*')) { const c = getComputedStyle(P); if (!/grid|flex/.test(c.display)) continue; const co = [...P.children].filter(vis).map(k => [k.getBoundingClientRect(), [...k.querySelectorAll(FIELD)].filter(vis)]).filter(x => x[1].length); for (let i = 1; i < co.length; i++) { const [a, l] = co[i - 1], [b, r] = co[i]; if (b.left < a.right - 1 || Math.abs(a.top - b.top) > 2) continue; for (let k = 0; k < Math.min(l.length, r.length); k++) { const x = l[k].getBoundingClientRect(), y = r[k].getBoundingClientRect(); if (Math.abs(x.top - y.top) > 2 || Math.abs(x.height - y.height) > 2 && !l[k].matches('textarea') && !r[k].matches('textarea')) { add('center', `左右兩欄第 ${k + 1} 格沒對齊，差 ${(y.top - x.top).toFixed(0)}px`); break; } } } }
  // 對話泡泡不可以黏在一起
  { const ms = [...root.querySelectorAll(N.message)].filter(vis); n.message = ms.length; for (let i = 1; i < ms.length; i++) { const g = ms[i].getBoundingClientRect().top - ms[i - 1].getBoundingClientRect().bottom; if (g < 3 && g > -40 && ms[i].closest(N.scroll) === ms[i - 1].closest(N.scroll)) add('list', `對話「${nm(ms[i - 1])}」和「${nm(ms[i])}」黏在一起`); } }
  // 清單
  const lists = new Map();
  for (const e of root.querySelectorAll(N.listItem)) { if (!vis(e) || e.closest(N.listSkip)) continue; const k = e.closest(N.listBox); if (!k) continue; (lists.get(k) || lists.set(k, []).get(k)).push(e); }
  const tx = e => { const b = [...e.children].find(x => vis(x) && !x.matches(N.skip)); if (b && b.innerText.trim()) return b.getBoundingClientRect().left; const w = document.createTreeWalker(e, 4); for (let t; t = w.nextNode();) { if (!t.data.trim() || t.parentElement.closest(N.skip) || !vis(t.parentElement)) continue; const r = document.createRange(); r.selectNodeContents(t); return r.getBoundingClientRect().left; } return null; };
  n.list = lists.size; for (const [k, l0] of lists) { const tops = l0.map(e => e.getBoundingClientRect()), l = l0.filter((e, i) => !tops.some((t, j) => j !== i && Math.abs(t.top - tops[i].top) < 4 && !l0[j].contains(e) && !e.contains(l0[j]))); const by = {}; for (const e of l) { const x = tx(e); if (x === null) continue; const d = (e.className.match(/lv\d/) || [e.closest(N.nested) ? 'kd' : ''])[0] + (e.matches(N.menuItem) ? 'mi' : ''); (by[d] ||= []).push([x, nm(e)]); }
    for (const v of Object.values(by)) { const m = v.map(x => x[0]).sort((a, b) => a - b)[v.length >> 1]; if (v.length === 2 && Math.abs(v[0][0] - v[1][0]) > 1.5) add('list', `「${v[0][1]}」和「${v[1][1]}」文字沒對齊`); else v.filter(x => Math.abs(x[0] - m) > 1.5).forEach(x => add('list', `「${x[1]}」文字沒跟同一張清單對齊，差 ${(x[0] - m).toFixed(0)}px`)); }
    const ys = []; for (const e of k.querySelectorAll('*')) { if (!vis(e) || e.closest('svg')) continue; const c = getComputedStyle(e), r = e.getBoundingClientRect(), ok = x => !/, 0\)$|transparent/.test(x); if (parseFloat(c.borderTopWidth) >= 1 && ok(c.borderTopColor)) ys.push(r.top); if (parseFloat(c.borderBottomWidth) >= 1 && ok(c.borderBottomColor)) ys.push(r.bottom); const b = getComputedStyle(e, '::before'); if (b.content !== 'none' && b.position === 'absolute' && parseFloat(b.height) <= 2 && ok(b.backgroundColor)) ys.push(r.top + parseFloat(b.top)); }
    const li = l.filter(e => e.matches(N.listLine)); if (li[0]?.previousElementSibling?.matches('h2,h3')) { const b = getComputedStyle(li[0], '::before'); if (b.content !== 'none' && b.display !== 'none' && parseFloat(b.height) <= 2 && !/, 0\)$|transparent/.test(b.backgroundColor)) add('list', `「${nm(li[0])}」是第一列，上面多了一條線`); } for (let i = 1; i < li.length; i++) { const a = li[i - 1].getBoundingClientRect().bottom, b = li[i].getBoundingClientRect().top; if (!ys.some(y => y >= a - 2 && y <= b + 2)) add('list', `「${nm(li[i - 1])}」和「${nm(li[i])}」中間少一條分隔線`); } }
  // 亮的那一個
  const tb = root.querySelector(N.tabs); if (TAB[scr] && !tb) add('current', '沒有底部分頁'); if (tb) { n.current++; const c = [...tb.querySelectorAll(N.on)].map(e => e.querySelector('span').innerText); if (c.length !== 1 || c[0] !== TAB[scr]) add('current', `底部亮「${c.join('、')}」，這頁是「${TAB[scr]}」`); }
  const nv = root.querySelector(N.nav); if (nv && vis(nv)) { n.current++; const h = root.querySelector('h1').dataset.nav || root.querySelector('h1').innerText, c = [...nv.querySelectorAll('[aria-current]')], lit = [...nv.querySelectorAll('button,[aria-current]')].filter(e => !/, 0\)$|transparent/.test(getComputedStyle(e).backgroundColor)); if (c.length !== 1 || (c[0].querySelector('span') || c[0]).innerText.trim() !== h) add('current', `側邊的目前頁面是「${c.map(nm).join('、') || '沒有'}」，標題是「${h}」`); if (lit.length !== 1 || lit[0] !== c[0]) add('current', `側邊亮著「${lit.map(nm).join('、')}」，標題是「${h}」`); const nb = nv.getBoundingClientRect(), r = c[0]?.getBoundingClientRect(); if (r && !/case=nav_/.test(location.search) && (r.top < nb.top - 1 || r.bottom > nb.bottom + 1)) add('current', '側邊的目前頁面被捲到看不見');
    const ks = [...nv.children].filter(vis); for (let i = 0; i < ks.length; i++) for (let j = i + 1; j < ks.length; j++) { const a = ks[i].getBoundingClientRect(), b = ks[j].getBoundingClientRect(); if (Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 2) add('current', `側邊「${nm(ks[i])}」和「${nm(ks[j])}」疊在一起`); } }
  for (const e of document.querySelectorAll(N.proto)) if (vis(e)) add('proto', `截圖有「${nm(e)}」`);
  return { out, n }; };
// 捲到底，量浮動按鈕有沒有蓋住字
export const floatFn = N => { const root = document.querySelector(N.root), out = [], sc = [...root.querySelectorAll(N.scroll)].filter(e => e.offsetParent); sc.forEach(s => s.scrollTop = 1e6);
  return new Promise(ok => setTimeout(() => { const fl = [...root.querySelectorAll('button,[role=button]')].filter(b => { if (!b.offsetParent || b.closest(N.scroll + ',' + N.overlay)) return false; for (let a = b; a !== root; a = a.parentElement) if (/absolute|fixed/.test(getComputedStyle(a).position)) return true; return false; });
    for (const s of sc) { const S = s.getBoundingClientRect(), w = document.createTreeWalker(s, 4); for (let t; t = w.nextNode();) { if (!t.data.trim() || !t.parentElement.offsetParent) continue; const g = document.createRange(); g.selectNodeContents(t); for (const r of g.getClientRects()) { if (r.bottom > S.bottom + 1 || r.top < S.top - 1) continue; for (const f of fl) { const b = f.getBoundingClientRect(); if (Math.min(b.right, r.right) - Math.max(b.left, r.left) > 1 && Math.min(b.bottom, r.bottom) - Math.max(b.top, r.top) > 1) out.push(`「${(f.innerText || f.getAttribute('aria-label')).trim()}」蓋住「${t.data.trim().slice(0, 14)}」`); } } } }
    ok({ out: [...new Set(out)], more: sc.some(s => s.scrollTop > 4) }); }, 120)); };
// 手機、平板：手指點得到、不用左右捲、按鈕沒有疊在一起、小視窗的按鈕都在畫面裡
export const touchFn = N => { const root = document.querySelector(N.root), R = root.getBoundingClientRect(), out = new Set(), vis = e => { const r = e.getBoundingClientRect(), c = getComputedStyle(e); return r.width > 1 && r.height > 1 && c.visibility !== 'hidden' && c.display !== 'none'; }, nm = e => (e.innerText || e.getAttribute('aria-label') || e.placeholder || e.value || e.className || '').toString().replace(/\s+/g, ' ').trim().slice(0, 14);
  const ov = root.querySelector(N.overlay + N.opened), top = ov || (root.matches(N.drawerOn) ? root.querySelector(N.drawer) : root), W = innerWidth, H = innerHeight;
  if (document.documentElement.scrollWidth > W + 1) out.add('整頁太寬，會左右捲');
  const bs = [...top.querySelectorAll('button,[role=button],a[href],input,select,textarea')].filter(e => vis(e) && !e.matches(N.tapSkip));
  for (const e of bs) { const r = (e.matches('input') && e.closest(N.search) || e).getBoundingClientRect(); if (r.height < 43.5) out.add(`「${nm(e)}」只有 ${r.height.toFixed(0)}px 高，手指不好點`); if (r.width < 43.5) out.add(`「${nm(e)}」只有 ${r.width.toFixed(0)}px 寬，手指不好點`); }
  for (const e of [top, ...top.querySelectorAll('*')]) { const c = getComputedStyle(e); if (/auto|scroll/.test(c.overflowX) && e.scrollWidth > e.clientWidth + 1 && vis(e) && !(N.hscrollOk && e.matches(N.hscrollOk))) out.add(`「${nm(e)}」要左右捲才看得完`); }
  for (const e of top.querySelectorAll('td')) { if (!vis(e) || getComputedStyle(e).display !== 'table-cell') continue; const r = e.getBoundingClientRect(), g = document.createRange(); g.selectNodeContents(e); const lines = new Set([...g.getClientRects()].filter(x => x.width > 1).map(x => Math.round(x.top / 12))).size; if (r.width < 90 && lines >= 3) out.add(`表格欄位「${nm(e)}」太窄（${r.width.toFixed(0)}px），字會一個一個往下排`); }
  const lay = e => e.closest(N.layers); for (let i = 0; i < bs.length; i++) for (let j = i + 1; j < bs.length; j++) { const a = bs[i], b = bs[j]; if (a.contains(b) || b.contains(a) || lay(a) !== lay(b)) continue; const x = a.getBoundingClientRect(), y = b.getBoundingClientRect(); if (Math.min(x.right, y.right) - Math.max(x.left, y.left) > 2 && Math.min(x.bottom, y.bottom) - Math.max(x.top, y.top) > 2 && !a.closest(N.btns) === !b.closest(N.btns)) out.add(`「${nm(a)}」和「${nm(b)}」疊在一起`); }
  if (ov) { const d = ov.querySelector(N.dialog).getBoundingClientRect(); if (d.top < -1 || d.bottom > H + 1) out.add('小視窗比畫面高，有一段看不到'); for (const b of [...ov.querySelectorAll(N.btns)].flatMap(b => [...b.querySelectorAll('button')])) { const r = b.getBoundingClientRect(); if (r.top < 0 || r.bottom > H + 1) out.add(`小視窗的「${nm(b)}」在畫面外面，按不到`); } if (W < 700 && (d.width < W - 1 || Math.abs(d.bottom - H) > 1)) out.add('手機上的小視窗沒有貼齊下面、沒有整寬'); }
  return [...out]; };
