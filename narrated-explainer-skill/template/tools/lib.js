const fs = require('fs'), path = require('path'), root = path.join(__dirname, '..'), cfg = JSON.parse(fs.readFileSync(path.join(root, 'config.json'), 'utf8'));
fs.mkdirSync(path.join(root, 'shots'), { recursive: true });
const CHROME = process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', wait = ms => new Promise(r => setTimeout(r, ms));
async function openPage(W, H, rec = true) {
  const br = await require('puppeteer-core').launch({ executablePath: CHROME, headless: true, protocolTimeout: 600000, args: ['--mute-audio'] }), g = await br.newPage(); let err = null;
  g.on('pageerror', e => { err = err || e; }); g.on('console', m => { if (m.type() === 'error') console.error('[網頁]', m.text().slice(0, 500)); });
  await g.setViewport({ width: W, height: H, deviceScaleFactor: 1 }); await g.goto(`file://${root}/out.html${rec ? '?rec=1' : ''}`);
  for (let i = 0; i < 150; i++) { if (err) { await br.close(); throw err; } if (await g.evaluate(() => !!window.__ready)) return { br, g, failed: () => err }; await wait(200); }
  await br.close(); throw Error('網頁 30 秒內沒有準備好');
}
module.exports = { fs, path, root, cfg, wait, openPage };
