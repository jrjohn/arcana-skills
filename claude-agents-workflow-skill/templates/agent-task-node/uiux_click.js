// 在無頭瀏覽器裡打開 prototype,照文件一個一個畫面開、一顆一顆按鈕真的點,每個畫面截一張圖。
// stdin:{html, device, screens};stdout 最後一行:{problems, shots:{畫面ID: base64 png}}。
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
    if (url.split('#')[0] === PAGE) return route.fulfill({ contentType: 'text/html; charset=utf-8', body: html });
    if (!/^(data|blob|about):/.test(url)) bad('載入外部網址:' + url.slice(0, 120));
    return route.abort();
  });
  const visible = (page, attr) => page.evaluate((a) => [...document.querySelectorAll(`[${a}]`)]
    .filter((e) => e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && e.getClientRects().length)
    .map((e) => e.getAttribute(a)), attr);
  const open = async (id) => {
    const page = await context.newPage();
    page.on('pageerror', (e) => bad(`${id}:程式出錯:${String(e.message).slice(0, 160)}`));
    page.on('dialog', (d) => d.dismiss().catch(() => {}));
    await page.goto(PAGE + '#' + id);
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
    const listed = s.buttons.map((b) => b.id);
    const extra = await page.evaluate((ids) => [...document.querySelectorAll('button,a,[role=button],[role=link],[role=tab],[role=menuitem],[role=switch],[onclick],input[type=button],input[type=submit]')]
      .filter((e) => e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && !ids.includes(e.getAttribute('data-id'))
        && !(e.parentElement && e.parentElement.closest('[data-id]')))
      .map((e) => (e.innerText || e.value || e.getAttribute('aria-label') || e.outerHTML).trim().slice(0, 40)), listed);
    extra.forEach((t) => bad(`${s.id}:prototype 有按鈕「${t}」,文件沒有寫它去哪裡`));
    await page.close();
    for (const b of s.buttons) {
      const p = await open(s.id);
      const at = `${s.id} 的按鈕 ${b.id}「${b.text}」`;
      try {
        const el = p.locator(`[data-screen="${s.id}"] [data-id="${b.id}"]`);
        const n = await el.count();
        if (n !== 1) { bad(`${at}:prototype 裡有 ${n} 個,要剛好 1 個`); continue; }
        const text = ((await el.innerText().catch(() => '')) || (await el.getAttribute('aria-label')) || (await el.getAttribute('value')) || '').trim();
        if (!text.includes(b.text) && !((await el.getAttribute('aria-label')) || '').includes(b.text)) bad(`${at}:prototype 寫的是「${text.slice(0, 40)}」`);
        const before = await look(p);
        await el.click({ timeout: 2000 });
        await p.waitForTimeout(400);
        if (b.to.startsWith('system:')) {
          const sys = await visible(p, 'data-system');
          if (sys.length !== 1 || sys[0] !== b.to.slice(7)) bad(`${at}:點了沒有出現系統畫面 ${b.to.slice(7)}`);
        } else if (b.to) {
          const got = await visible(p, 'data-screen');
          if (got.length !== 1 || got[0] !== b.to) bad(`${at}:文件說去 ${b.to},點了卻在 ${got.join('、') || '沒有畫面'}`);
        } else if ((await look(p)) === before) bad(`${at}:點了沒有反應`);
      } catch (e) {
        bad(`${at}:點不到(${String(e.message).split('\n')[0].slice(0, 120)})`);
      } finally { await p.close(); }
    }
  };
  const todo = [...screens];
  await Promise.all([1, 2, 3, 4].map(async () => { while (todo.length) await check(todo.shift()); }));
  await browser.close();
  console.log('\n' + JSON.stringify({ problems, shots }));
})().catch((e) => { console.error(e); process.exit(1); });
