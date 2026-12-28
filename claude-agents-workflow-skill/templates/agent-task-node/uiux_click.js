// 在無頭瀏覽器裡打開 prototype,照文件一個一個畫面開、一顆一顆按鈕真的點,每個畫面截一張圖。
// stdin:{html, device, screens};stdout 最後一行:{problems, shots:{畫面ID 或 畫面ID--按鈕ID--情況: base64 png}}。
// 由 uiux_gate.py 在斷網、不掛任何資料夾的容器裡執行。
const { chromium } = require('playwright');
const VIEW = { phone: [390, 844], tablet: [1024, 768], desktop: [1280, 800] };

(async () => {
  const { html, device, screens } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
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

  const check = async (s) => {
    const page = await open(s.id);
    const now = await visible(page, 'data-screen');
    if (now.length !== 1 || now[0] !== s.id) {
      bad(`${s.id}:文件有這個畫面,prototype 打不開(#${s.id} 看到的是 ${now.join('、') || '沒有畫面'})`);
      return page.close();
    }
    shots[s.id] = (await page.screenshot({ fullPage: true })).toString('base64');
    await strangers(page, s, '');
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
      if (now) await strangers(p, now, `按了「${b.text}」之後,`);
    } catch (e) {
      bad(`${at}:點不到(${String(e.message).split('\n')[0].slice(0, 120)})`);
    } finally { await p.close(); }
  };
  const todo = [...screens];
  await Promise.all([1, 2, 3, 4].map(async () => { while (todo.length) await check(todo.shift()); }));
  await browser.close();
  console.log('\n' + JSON.stringify({ problems, shots }));
})().catch((e) => { console.error(e); process.exit(1); });
