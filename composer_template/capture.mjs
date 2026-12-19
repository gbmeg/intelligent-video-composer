// Drives headless Chrome over the DevTools protocol and captures the scene page frame by frame.
// No npm packages: uses Node 22's built-in fetch and WebSocket.
//   stills:  node capture.mjs --chrome <exe> --html <scene.html> --query "style=..&passage=..&layer=fg" --stills 1.5,9.2 --outdir <dir> --prefix fg
//   video:   node capture.mjs --chrome <exe> --html <scene.html> --query "..." --frames 420 --fps 30 --format png|jpeg --ffmpeg-args <args.json>
// The page must expose window.ready (a promise) and window.setT(seconds); every frame is a pure function of that time.
import { spawn } from 'node:child_process';
import { mkdtempSync, writeFileSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const argv = process.argv.slice(2);
const opt = {};
for (let i = 0; i < argv.length; i += 2) opt[argv[i].replace(/^--/, '')] = argv[i + 1];
if (!opt.chrome || !opt.html) { console.error('need --chrome and --html'); process.exit(64); }
const format = opt.format === 'jpeg' ? 'jpeg' : 'png';

const profile = mkdtempSync(join(tmpdir(), 'composer-chrome-'));
const chrome = spawn(opt.chrome, [
  '--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--hide-scrollbars',
  '--allow-file-access-from-files', '--force-device-scale-factor=1', '--window-size=1080,1920',
  '--no-first-run', '--no-default-browser-check', '--disable-extensions',
  ...(process.env.CHROME_EXTRA_FLAGS || '').split(' ').filter(Boolean),   // e.g. --no-sandbox inside a container
  'about:blank',
], { stdio: ['ignore', 'ignore', 'pipe'] });

let ffmpeg = null;
function cleanup() {
  try { chrome.kill(); } catch {}
  setTimeout(() => { try { rmSync(profile, { recursive: true, force: true }); } catch {} }, 300);
}

const port = await new Promise((resolve, reject) => {
  let buf = '';
  const timer = setTimeout(() => reject(new Error('Chrome did not report a DevTools port')), 30000);
  chrome.stderr.on('data', (d) => {
    buf += d.toString();
    const m = buf.match(/DevTools listening on ws:\/\/127\.0\.0\.1:(\d+)\//);
    if (m) { clearTimeout(timer); resolve(Number(m[1])); }
  });
  chrome.on('exit', (c) => reject(new Error('Chrome exited early: ' + c)));
});

const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
const page = targets.find((t) => t.type === 'page');
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
let nextId = 1;
const pending = new Map();
const waiters = new Map();
const pageErrors = [];
ws.addEventListener('message', (ev) => {
  const msg = JSON.parse(ev.data);
  if (msg.id && pending.has(msg.id)) {
    const { resolve, reject } = pending.get(msg.id);
    pending.delete(msg.id);
    if (msg.error) reject(new Error(msg.error.message)); else resolve(msg.result);
  } else if (msg.method === 'Runtime.exceptionThrown') {
    pageErrors.push(msg.params.exceptionDetails?.exception?.description || msg.params.exceptionDetails?.text);
  } else if (msg.method && waiters.has(msg.method)) {
    waiters.get(msg.method)(msg.params); waiters.delete(msg.method);
  }
});
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = nextId++;
  pending.set(id, { resolve, reject });
  ws.send(JSON.stringify({ id, method, params }));
});
const once = (method) => new Promise((res) => waiters.set(method, res));
async function evaluate(expression, awaitPromise = false) {
  const r = await send('Runtime.evaluate', { expression, awaitPromise, returnByValue: true });
  if (r.exceptionDetails) {
    throw new Error('page error: ' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
  }
  return r.result.value;
}

try {
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1080, height: 1920, deviceScaleFactor: 1, mobile: false });
  await send('Emulation.setDefaultBackgroundColorOverride', { color: { r: 0, g: 0, b: 0, a: 0 } });
  const loaded = once('Page.loadEventFired');
  await send('Page.navigate', { url: pathToFileURL(opt.html).href + (opt.query ? '?' + opt.query : '') });
  await loaded;
  if (pageErrors.length) throw new Error('page script error: ' + pageErrors.join(' | '));
  const ready = await evaluate('window.ready.then((v) => v)', true);
  if (ready !== 'ok') throw new Error('page not ready: ' + ready);
  if (await evaluate('typeof window.setT') !== 'function') throw new Error('page has no setT()');

  const shot = async (t) => {
    await evaluate(`window.setT(${t})`);
    const p = { format, captureBeyondViewport: false, optimizeForSpeed: true };
    if (format === 'jpeg') p.quality = Number(opt.quality || 95);
    const r = await send('Page.captureScreenshot', p);
    return Buffer.from(r.data, 'base64');
  };

  if (opt.stills) {
    for (const s of opt.stills.split(',')) {
      const t = Number(s);
      writeFileSync(join(opt.outdir, `${opt.prefix || 'ov'}_${t.toFixed(2).padStart(6, '0')}.${format === 'jpeg' ? 'jpg' : 'png'}`), await shot(t));
    }
    console.log('stills written');
  } else {
    const n = Number(opt.frames), fps = Number(opt.fps);
    const args = JSON.parse(readFileSync(opt['ffmpeg-args'], 'utf8'));
    ffmpeg = spawn(args[0], args.slice(1), { stdio: ['pipe', 'inherit', 'inherit'] });
    const done = new Promise((res) => ffmpeg.on('close', res));
    const t0 = Date.now();
    for (let i = 0; i < n; i++) {
      const buf = await shot(i / fps);
      if (!ffmpeg.stdin.write(buf)) await new Promise((res) => ffmpeg.stdin.once('drain', res));
      if (i % 150 === 0) console.log(`frame ${i}/${n}  ${((Date.now() - t0) / 1000).toFixed(0)} s`);
    }
    ffmpeg.stdin.end();
    const code = await done;
    console.log(`encoder finished with code ${code} after ${((Date.now() - t0) / 1000).toFixed(0)} s`);
    if (code !== 0) process.exitCode = 1;
  }
  if (pageErrors.length) throw new Error('page script error: ' + pageErrors.join(' | '));
} catch (e) {
  console.error(String(e && e.stack || e));
  process.exitCode = 1;
  try { ffmpeg && ffmpeg.stdin.destroy(); } catch {}
} finally {
  try { ws.close(); } catch {}
  cleanup();
}
