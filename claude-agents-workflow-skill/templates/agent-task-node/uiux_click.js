// 在無頭瀏覽器裡打開 prototype,照文件一個一個畫面開、一顆一顆按鈕真的點,每個畫面截一張圖。
// stdin:{html, device, screens};stdout 最後一行:{problems, shots:{畫面ID 或 畫面ID--按鈕ID--情況: base64 png}, layout:{項目: 量了幾個}}。
// 由 uiux_gate.py 在斷網、不掛任何資料夾的容器裡執行。
const { chromium } = require('playwright');
const VIEW = { phone: [390, 844], tablet: [1024, 768], desktop: [1280, 800] };

(async () => {
  const { html, device, screens, layout } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
  const rule = await import('data:text/javascript;base64,' + Buffer.from(layout.js).toString('base64'));
  const problems = [], shots = {};
  const bad = (m) => { if (!problems.includes(m)) problems.push(m); };
  const [width, height] = VIEW[device] || VIEW.phone;
  const browser = await chromium.launch({ args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const context = await browser.newContext({ viewport: { width, height } });
  const PAGE = 'http://prototype.invalid/';
  await context.route('**/*', (route) => {
    const url = route.request().url();
    if (url.split(/[?#]/)[0] === PAGE) return route.fulfill({ contentType: 'text/html; charset=utf-8', body: html });
    if (!/^(data|blob|about):/.test(url)) bad('載入外部網址:' + url.slice(0, 120));
    return route.abort();
  });
  // 用程式掛上去的點擊,從外表看不出來,所以在掛的當下就記住。
  await context.addInitScript(() => {
    const CLICK = ['click', 'pointerdown', 'pointerup', 'mousedown', 'mouseup', 'touchstart', 'touchend'];
    const wired = new WeakSet(), add = EventTarget.prototype.addEventListener, shadow = Element.prototype.attachShadow;
    let hidden = 0;
    EventTarget.prototype.addEventListener = function (type, ...rest) {
      if (this instanceof Element && CLICK.includes(type)) wired.add(this);
      return add.call(this, type, ...rest);
    };
    Element.prototype.attachShadow = function (...a) { hidden++; return shadow.apply(this, a); };
    Object.defineProperty(window, '__uiux', { value: {
      wired: (e) => wired.has(e) || CLICK.some((t) => typeof e['on' + t] === 'function'), hidden: () => hidden } });
  });
  // 現在按得動、文件卻沒列的東西。
  const NATIVE = 'button,a,summary,area,[role=button],[role=link],[role=tab],[role=menuitem],[role=switch],input[type=button],input[type=submit],input[type=image],input[type=reset]';
  const strangers = async (page, s, when) => {
    const got = await page.evaluate(([ids, native]) => {
      const seen = (e) => e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && e.getClientRects().length;
      const hand = (e) => getComputedStyle(e).cursor === 'pointer';
      const label = (e) => (e.innerText || e.value || e.getAttribute('aria-label') || e.outerHTML).trim().replace(/\s+/g, ' ').slice(0, 40);
      const blind = window.__uiux.hidden() || [...document.querySelectorAll('iframe,object,embed,frame')].some(seen);
      return { blind: !!blind, names: [...document.body.querySelectorAll('*')].filter((e) => {
        if (!seen(e) || ids.includes(e.getAttribute('data-id')) || e.closest('[data-system]')) return false;
        if (e.matches('[data-screen]')) return false;              // 整個畫面代收點擊:底下的東西各自檢查
        const own = window.__uiux.wired(e), inside = e.parentElement && e.parentElement.closest('[data-id]');
        if (e.matches(native)) return !(e.tagName === 'SUMMARY' && e.parentElement.matches(ids.map((i) => `[data-id="${i}"]`).join(',') || 'x-none'));
        if (own) return true;
        return !inside && hand(e) && !(e.parentElement && hand(e.parentElement)) && !(e.tagName === 'LABEL' && e.control) && !e.matches('input,select,textarea');
      }).map(label) };
    }, [s.buttons.map((b) => b.id), NATIVE]);
    if (got.blind) bad(`${s.id}:${when}有 iframe 或 shadow DOM,裡面看不到,不能當作檢查過`);
    got.names.forEach((t) => bad(`${s.id}:${when}prototype 有按鈕「${t}」,文件沒有寫它去哪裡`));
  };
  const visible = (page, attr) => page.evaluate((a) => [...document.querySelectorAll(`[${a}]`)]
    .filter((e) => e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && e.getClientRects().length)
    .map((e) => e.getAttribute(a)), attr);
  const open = async (id, what = '') => {
    const page = await context.newPage();
    page.on('pageerror', (e) => bad(`${id}:程式出錯:${String(e.message).slice(0, 160)}`));
    page.on('dialog', (d) => d.dismiss().catch(() => {}));
    await page.goto(PAGE + (what && '?case=' + what) + '#' + id);
    await page.waitForTimeout(120);
    return page;
  };
  // 看得到的內容與狀態;點了之後要不一樣,才算有反應。
  const look = (page) => page.evaluate(() => JSON.stringify([
    document.body.innerText,
    [...document.querySelectorAll('input,select,textarea')].map((e) => [e.type, e.value, e.checked]),
    [...document.querySelectorAll('[aria-expanded],[aria-pressed],[aria-checked],[aria-selected],[open]')]
      .map((e) => ['expanded', 'pressed', 'checked', 'selected'].map((k) => e.getAttribute('aria-' + k)).concat(e.hasAttribute('open'))),
  ]));

  // 排版:規則在 uiux_layout.mjs(原檔照抄,可以直接換新版),這裡只負責「量誰、什麼時候量」。
  const count = { center: 0, list: 0, message: 0, current: 0, dialog: 0, touch: 0, float: 0 }, crooked = new Set();
  const measure = async (page, s, when) => {
    const say = (m) => { const k = s.id + m; if (!crooked.has(k)) { crooked.add(k); bad(`${s.id}:${when}排版:${m}`); } };
    const N = { ...layout.names, root: `[data-screen="${s.id}"]`, opened: '[data-uiux-open]' };
    try {
      await page.mouse.move(0, 0);
      await page.addStyleTag({ content: '*,*::before,*::after{animation:none!important;transition:none!important}' });
      const pre = await page.evaluate((N) => {
        const seen = (e) => e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && e.getClientRects().length;
        const root = document.querySelector(N.root), r = root.getBoundingClientRect(), out = [];
        if (Math.abs(r.left) > 1 || Math.abs(r.top) > 1 || Math.abs(r.right - innerWidth) > 1 || Math.abs(r.bottom - innerHeight) > 1) out.push(`畫面沒有剛好填滿(${r.width.toFixed(0)}×${r.height.toFixed(0)},應該是 ${innerWidth}×${innerHeight})`);
        // 「可以左右滑」「格狀」會少量幾條,所以要真的是才算,不能貼個名字就躲過。
        // 能左右滑的只准「一排小東西」(標籤、小圖示)。寬表格、一大塊內容包一層再貼名字,正是要擋的。
        // 上限從 Arcana IM 原型量來(2026-12-28,手機與平板 40 處):會滑的列,裡面最高 44px、最寬 169px;看照片那頁 320px 高,全是圖沒有字。
        const HIGH = 56, WIDE = 240;
        for (const e of root.querySelectorAll([N.hscroll, N.hscrollOk].filter(Boolean).join(','))) {
          if (!seen(e)) continue;
          const no = (m) => out.push(`標了可以左右滑,${m}`), kids = [...e.children].filter(seen);
          if (!/auto|scroll/.test(getComputedStyle(e).overflowX)) { no('其實不能滑'); continue; }
          if (e.querySelector('table,td,th,tr,[role=table],[role=grid],[role=treegrid],[role=row],[role=cell],[role=gridcell]') || e.closest('table')) no('裡面卻是表格');
          if (e.matches(`main,[role=main],[data-screen],${N.scroll}`) || e.querySelector(`main,[role=main],${N.scroll}`)) no('卻是整個內容區');
          // 動作按鈕(取消/確定)一定要查置中,不能靠這個名字躲掉。
          const fits = e.scrollWidth <= e.clientWidth + 1, btn = (k) => k.matches('button,[role=button]');
          if (e.closest(N.btns) || e.querySelector(N.btns) || (fits && e.closest(N.dialog) && kids.length > 1 && kids.every(btn))) { no('卻是動作按鈕,要置中'); continue; }
          if (fits) continue;          // 沒有東西被藏起來,下面不用量
          if (kids.length < 2 || [...e.childNodes].some((t) => t.nodeType === 3 && t.data.trim())) { no('裡面卻不是一個一個的小東西'); continue; }
          // 連裡面跑出去的也算進來量,包一層再撐大也躲不過。
          const size = kids.map((k) => { const rs = [k, ...k.querySelectorAll('*')].filter(seen).map((x) => x.getBoundingClientRect());
            return { top: k.getBoundingClientRect().top, h: Math.max(...rs.map((r) => r.bottom)) - Math.min(...rs.map((r) => r.top)), w: Math.max(...rs.map((r) => r.right)) - Math.min(...rs.map((r) => r.left)) }; });
          if (Math.max(...size.map((x) => x.top)) - Math.min(...size.map((x) => x.top)) > HIGH / 2) no('裡面卻不只一排');
          const photo = kids.every((k) => !k.innerText?.trim() && (k.matches('img,svg,canvas,video') || k.querySelector('img,svg,canvas,video')));
          const big = size.find((x) => x.h > HIGH || x.w > WIDE);
          if (big && !photo) no(`裡面卻是大塊的東西(${big.w.toFixed(0)}×${big.h.toFixed(0)},上限 ${WIDE}×${HIGH})`);
        }
        for (const e of root.querySelectorAll(N.listSkip)) if (seen(e) && !/grid/.test(getComputedStyle(e).display)) out.push('標了格狀排列,其實不是');
        let dialog = 0;
        for (const e of root.querySelectorAll(N.overlay)) { e.toggleAttribute('data-uiux-open', !!seen(e)); if (seen(e)) dialog++; }
        // 看得到的小視窗一定要放在遮罩裡,不然後面幾條都量不到它。
        for (const e of root.querySelectorAll(N.dialog)) if (seen(e) && !e.closest(N.overlay)) out.push('小視窗沒有放在遮罩裡,量不到');
        return { out, dialog, tabs: [...root.querySelectorAll(N.tabs)].some(seen) };
      }, N);
      pre.out.forEach(say); count.dialog += pre.dialog;
      if (pre.tabs && !layout.tab[s.id]) say('有底部分頁,文件的 `tab` 沒有寫亮哪一個');
      (await page.evaluate(rule.layoutFn, N)).forEach(say);
      const { out, n } = await page.evaluate(rule.alignFn, [s.id, layout.tab, layout.left, N]);
      out.forEach(([, m]) => say(m));
      for (const k of ['center', 'list', 'message', 'current']) count[k] += n[k];
      if (device !== 'desktop') {
        count.touch++;
        (await page.evaluate(rule.touchFn, N)).filter((m) => layout.dialogAtBottom || !m.startsWith('手機上的小視窗沒有貼齊下面')).forEach(say);
      }
      if (!pre.dialog) { const f = await page.evaluate(rule.floatFn, N); f.out.forEach(say); if (f.more) count.float++; }
      return N;
    } catch (e) { say(`量不了,不能當作檢查過(${String(e.message).split('\n')[0].slice(0, 160)})`); return N; }
  };

  const check = async (s) => {
    const page = await open(s.id);
    const now = await visible(page, 'data-screen');
    if (now.length !== 1 || now[0] !== s.id) {
      bad(`${s.id}:文件有這個畫面,prototype 打不開(#${s.id} 看到的是 ${now.join('、') || '沒有畫面'})`);
      return page.close();
    }
    await strangers(page, s, '');
    const N = await measure(page, s, '');
    // 截圖要看得到捲下去的內容,所以量完才把畫面攤開。
    await page.evaluate((N) => { for (const e of [document.querySelector(N.root), ...document.querySelectorAll(N.scroll)]) { e.scrollTop = 0; for (const [k, v] of [['height', 'auto'], ['max-height', 'none'], ['min-height', e.matches(N.root) ? '100vh' : '0'], ['overflow-y', 'visible'], ['flex-shrink', '0']]) e.style.setProperty(k, v, 'important'); } }, N);
    shots[s.id] = (await page.screenshot({ fullPage: true })).toString('base64');
    await page.close();
    for (const b of s.buttons) {
      await press(s, b, { to: b.to });
      for (const o of b.outcomes) await press(s, b, o);
    }
  };
  // 按一顆按鈕的一種結果。
  const press = async (s, b, want) => {
    const p = await open(s.id, want.case);
    const at = `${s.id} 的按鈕 ${b.id}「${b.text}」` + (want.case ? `,情況 ${want.case}` : '');
    const has = async () => (await p.evaluate(() => document.body.innerText)).replace(/\s+/g, '').includes(want.shows.replace(/\s+/g, ''));
    try {
      const el = p.locator(`[data-screen="${s.id}"] [data-id="${b.id}"]`);
      const n = await el.count();
      if (n !== 1) return bad(`${at}:prototype 裡有 ${n} 個,要剛好 1 個`);
      const text = ((await el.innerText().catch(() => '')) || (await el.getAttribute('aria-label')) || (await el.getAttribute('value')) || '').trim();
      if (!text.includes(b.text) && !((await el.getAttribute('aria-label')) || '').includes(b.text)) bad(`${at}:prototype 寫的是「${text.slice(0, 40)}」`);
      const before = await look(p);
      if (want.case && await has()) bad(`${at}:還沒按就看得到「${want.shows}」`);
      await el.click({ timeout: 8000 });      // 電腦忙的時候 2 秒不夠,會冤枉設計
      await p.waitForTimeout(400);
      const there = await visible(p, 'data-screen');
      if (want.to.startsWith('system:')) {
        const sys = await visible(p, 'data-system');
        if (sys.length !== 1 || sys[0] !== want.to.slice(7)) bad(`${at}:點了沒有出現系統畫面 ${want.to.slice(7)}`);
      } else if (want.to || want.case) {
        if (there.length !== 1 || there[0] !== (want.to || s.id)) bad(`${at}:文件說${want.to ? '去 ' + want.to : '留在這裡'},點了卻在 ${there.join('、') || '沒有畫面'}`);
      } else if ((await look(p)) === before) bad(`${at}:點了沒有反應`);
      if (want.case) {
        if (!(await has())) bad(`${at}:點了看不到「${want.shows}」`);
        shots[`${s.id}--${b.id}--${want.case}`] = (await p.screenshot({ fullPage: true })).toString('base64');
      }
      // 按了之後才冒出來的東西也要列。
      const now = there.length === 1 && screens.find((x) => x.id === there[0]);
      if (now) { await strangers(p, now, `按了「${b.text}」之後,`); await measure(p, now, `按了「${b.text}」之後,`); }
    } catch (e) {
      bad(`${at}:點不到(${String(e.message).split('\n')[0].slice(0, 120)})`);
    } finally { await p.close(); }
  };
  const todo = [...screens];
  await Promise.all([1, 2, 3, 4].map(async () => { while (todo.length) await check(todo.shift()); }));
  await browser.close();
  console.log('\n' + JSON.stringify({ problems, shots, layout: count }));
})().catch((e) => { console.error(e); process.exit(1); });
