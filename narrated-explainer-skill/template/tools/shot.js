// 拍圖：node tools/shot.js 1 5 9.5 → shots/s0.png…、shots/sheet.png（全部拼一張）
const { fs, path, root, openPage } = require('./lib'), { execFileSync } = require('child_process');
(async () => {
  const ts = process.argv.slice(2).map(Number); if (!ts.length || ts.some(Number.isNaN)) throw Error('請給秒數，例：node tools/shot.js 1 5 9.5');
  const d = path.join(root, 'shots'); fs.mkdirSync(d, { recursive: true }); for (const f of fs.readdirSync(d)) if (/^(s\d+|sheet)\.png$/.test(f)) fs.unlinkSync(path.join(d, f));
  const { br, g, failed } = await openPage(1280, 720); for (const [i, t] of ts.entries()) { await g.evaluate(t => __frame(t), t); await g.screenshot({ path: path.join(d, `s${i}.png`) }); } await br.close(); if (failed()) throw failed();
  const c = Math.min(4, ts.length), r = Math.ceil(ts.length / c); execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-i', path.join(d, 's%d.png'), '-vf', `scale=640:-1,tile=${c}x${r}`, '-frames:v', '1', path.join(d, 'sheet.png')]); console.log(path.join(d, 'sheet.png')); process.exit(0);
})().catch(e => { console.error('失敗：', e.message); process.exit(1); });
