// SPLICE87 optional procedural web backend: the Node half. Called by scripts/web_render.py, not by people.
//
//   node render.mjs <probe|info|stills|frames|texts> '<json options>'
//
// It drives a browser that is already on this machine through playwright-core and never downloads one. Order:
// SPLICE_WEB_BROWSER (an executable path), the installed Google Chrome (channel "chrome"), then any Chromium already
// in a Playwright browser cache. The last stdout line is one JSON object; problems go to stderr with exit 1
// (exit 3: no usable browser or playwright-core).
//
// Isolation: pages are untrusted code. The browser runs with Chromium's sandbox. A local page is served from its own
// folder by a loopback server that refuses anything outside that folder (symlinks included), and every request that
// is not to that server (or data:/blob:) is aborted: no network, no file:// reads. A remote http(s) page is accepted
// only with allow_remote (web_render.py --allow-remote), and then only its own origin is reachable.
//
// Page contract (frame-independent pages): window.READY becomes true once the page can draw; window.render(t) draws
// time t (seconds) deterministically, whatever was drawn before; window.DUR is the length in seconds; window.EV is a
// list of timed events [{t, kind | type, id?, ...}]; window.TEXTS(t) lists the text on screen at t as
// [{id, text, x0, y0, x1, y1, pass?}] in CSS pixels of the viewport.
//
// Original SPLICE87 code (MIT). The contract follows the same public idea as the lemo-opuscar page contract; no
// code was copied from it.
import fs from 'fs';
import os from 'os';
import path from 'path';
import http from 'http';
import { spawn } from 'child_process';
import { createRequire } from 'module';

const require = createRequire(import.meta.url);
let chromium;
try {
  ({ chromium } = await import('playwright-core'));
} catch (e) {
  console.error('playwright-core is not installed: npm ci --prefix scripts/web (optional backend)');
  process.exit(3);
}

class Fail extends Error { constructor(msg, code = 1) { super(msg); this.code = code; } }
const fail = (msg, code = 1) => { throw new Fail(msg, code); };
const [cmd, raw] = process.argv.slice(2);
const opt = raw ? JSON.parse(raw) : {};
const TAG = process.env.SPLICE_WEB_TAG || '';
const out = obj => { process.stdout.write(JSON.stringify(obj) + '\n'); };

// everything that must not outlive this process
const state = { browser: null, ffmpeg: null, server: null, pageError: null, loaded: false };
async function cleanup() {
  if (state.ffmpeg && state.ffmpeg.exitCode === null) { try { state.ffmpeg.kill('SIGKILL'); } catch {} }
  if (state.browser) { const b = state.browser; state.browser = null; await Promise.race([b.close().catch(() => {}), new Promise(r => setTimeout(r, 5000))]); }
  if (state.server) { state.server.closeAllConnections?.(); state.server.close(); state.server = null; }
}
for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) process.on(sig, () => { cleanup().finally(() => process.exit(143)); });

function cachedChromium() {
  const roots = [process.env.PLAYWRIGHT_BROWSERS_PATH, path.join(os.homedir(), 'Library', 'Caches', 'ms-playwright'),
    path.join(os.homedir(), '.cache', 'ms-playwright')].filter(Boolean);
  const rel = [
    ['chrome-mac-arm64', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'],
    ['chrome-mac', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'],
    ['chrome-mac', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'],
    ['chrome-mac-arm64', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'],
    ['chrome-headless-shell-mac-arm64', 'chrome-headless-shell'],
    ['chrome-headless-shell-mac-x64', 'chrome-headless-shell'],
    ['chrome-linux', 'chrome'], ['chrome-linux64', 'chrome'],
    ['chrome-headless-shell-linux64', 'chrome-headless-shell'],
  ];
  const found = [];
  for (const r of roots) {
    let names = [];
    try { names = fs.readdirSync(r); } catch { continue; }
    for (const n of names.filter(n => /^chromium(_headless_shell)?-\d+$/.test(n)).sort().reverse()) {
      for (const parts of rel) {
        const p = path.join(r, n, ...parts);
        if (fs.existsSync(p)) found.push(p);
      }
    }
  }
  return found;
}

async function launch() {
  const args = ['--hide-scrollbars', '--force-color-profile=srgb', '--font-render-hinting=none', '--disable-lcd-text',
    '--disable-background-timer-throttling', '--mute-audio'];
  if (!process.env.SPLICE_WEB_GPU) args.push('--disable-gpu');   // software raster: identical pixels for identical t
  if (TAG) args.push(`--splice-web-tag=${TAG}`);                   // ignored by Chrome; lets tests find stray processes
  const tries = [];
  if (process.env.SPLICE_WEB_BROWSER) tries.push({ how: 'SPLICE_WEB_BROWSER', o: { executablePath: process.env.SPLICE_WEB_BROWSER } });
  else {
    tries.push({ how: 'chrome', o: { channel: 'chrome' } });
    for (const exe of cachedChromium()) tries.push({ how: 'playwright-cache', o: { executablePath: exe } });
  }
  const errors = [];
  for (const t of tries) {
    try {
      const browser = await chromium.launch({ ...t.o, args, headless: true, chromiumSandbox: true,
        handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false });
      return { browser, how: t.how, exe: t.o.executablePath || 'Google Chrome (channel chrome)' };
    } catch (e) { errors.push(`${t.how}: ${String(e.message).split('\n')[0]}`); }
  }
  fail('no usable browser (nothing is downloaded): install Google Chrome, or set SPLICE_WEB_BROWSER to a Chrome or ' +
    'Chromium executable.\n  ' + errors.join('\n  '), 3);
}

const TYPES = { '.html': 'text/html; charset=utf-8', '.htm': 'text/html; charset=utf-8', '.js': 'text/javascript',
  '.mjs': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.png': 'image/png', '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.woff': 'font/woff',
  '.woff2': 'font/woff2', '.ttf': 'font/ttf', '.otf': 'font/otf', '.txt': 'text/plain', '.wasm': 'application/wasm' };

// Loopback static server confined to root (realpath, so a symlink cannot lead out of it).
async function serveFolder(root) {
  const real = fs.realpathSync(root);
  const server = http.createServer((req, res) => {
    let rel;
    try { rel = decodeURIComponent(new URL(req.url, 'http://x').pathname); } catch { res.writeHead(400).end(); return; }
    let p = path.join(real, rel);
    try { p = fs.realpathSync(p); } catch { res.writeHead(404).end(); return; }
    if (p !== real && !p.startsWith(real + path.sep)) { res.writeHead(403).end('outside the page folder'); return; }
    try { if (fs.statSync(p).isDirectory()) p = path.join(p, 'index.html'); } catch {}
    fs.readFile(p, (err, buf) => {
      if (err) { res.writeHead(404).end(); return; }
      res.writeHead(200, { 'content-type': TYPES[path.extname(p).toLowerCase()] || 'application/octet-stream',
        'cache-control': 'no-store' }).end(buf);
    });
  });
  await new Promise((ok, ko) => { server.once('error', ko); server.listen(0, '127.0.0.1', ok); });
  state.server = server;
  return `http://127.0.0.1:${server.address().port}`;
}

// Math.random is seeded so a page that uses it still renders the same pixels for the same t.
const SEED_RANDOM = `(() => { let s = 0x5eed87; Math.random = () => { s |= 0; s = s + 0x6D2B79F5 | 0; let t = Math.imul(s ^ s >>> 15, 1 | s);
  t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; })();`;

async function openPage(browser, o) {
  let url, origin;
  if (o.root) {
    origin = await serveFolder(o.root);
    url = `${origin}/${o.rel.split('/').map(encodeURIComponent).join('/')}${o.query ? '?' + o.query : ''}`;
  } else if (o.url) {
    if (!o.allow_remote) fail('remote pages need --allow-remote');
    url = o.url; origin = new URL(o.url).origin;
  } else fail('a page (root + rel, or url) is required');
  const ctx = await browser.newContext({ viewport: { width: o.w || 1920, height: o.h || 1080 }, deviceScaleFactor: 1,
    serviceWorkers: 'block', acceptDownloads: false });
  const page = await ctx.newPage();
  await page.addInitScript(SEED_RANDOM);
  const blocked = new Set(), errs = [], warnings = [];
  await ctx.route('**/*', route => {
    const u = route.request().url();
    let ok = false;
    try { ok = /^(data|blob):/.test(u) || new URL(u).origin === origin; } catch {}
    if (ok) return route.continue();
    blocked.add(u);
    return route.abort('blockedbyclient');
  });
  page.on('pageerror', e => { if (state.loaded) state.pageError = state.pageError || e.message; else errs.push(e.message); });
  // a refused request (blocked, another origin, outside the folder) is reported, not fatal; a missing script or the
  // page itself is fatal; any other failure is a warning
  const FATAL = new Set(['script', 'document']);
  const sameOrigin = u => { try { return new URL(u).origin === origin; } catch { return false; } };
  page.on('requestfailed', r => {
    const u = r.url();
    if (/favicon/.test(u)) return;
    if (blocked.has(u) || !sameOrigin(u)) { blocked.add(u); return; }
    (FATAL.has(r.resourceType()) ? errs : warnings).push(`request failed ${u}`);
  });
  page.on('response', r => {
    const u = r.url();
    if (r.status() < 400 || /favicon/.test(u)) return;
    if (r.status() === 403) { blocked.add(u); return; }
    (FATAL.has(r.request().resourceType()) ? errs : warnings).push(`${r.status()} ${u}`);
  });
  try { await page.goto(url, { waitUntil: 'load', timeout: 60000 }); }
  catch (e) { fail(`the page did not load: ${String(e.message).split('\n')[0]}`); }
  try { await page.waitForFunction(() => window.READY === true, null, { timeout: 60000 }); }
  catch { fail('window.READY never became true within 60 s' + (errs.length ? ': ' + errs.join('; ') : '')); }
  if (errs.length) fail('page error: ' + errs.join('; '));
  state.loaded = true;
  return { page, blocked, warnings };
}

async function draw(page, t) {
  await page.evaluate(async tt => { const r = window.render(tt); if (r && typeof r.then === 'function') await r; }, t);
  if (state.pageError) fail('page error while rendering: ' + state.pageError);
}

async function info(page) {
  return page.evaluate(() => ({
    dur: Number(window.DUR), ev: Array.isArray(window.EV) ? window.EV : [], has_texts: typeof window.TEXTS === 'function',
    has_render: typeof window.render === 'function', title: document.title || '',
  }));
}

async function main() {
  const { browser, how, exe } = await launch();
  state.browser = browser;
  const pc = require('playwright-core/package.json').version;
  if (cmd === 'probe') { out({ ok: true, how, exe, version: browser.version(), playwright_core: pc, sandbox: true }); return; }
  const { page, blocked, warnings } = await openPage(browser, opt);
  const meta = await info(page);
  if (!meta.has_render) fail('the page has no window.render(t)');
  const base = () => ({ how, exe, version: browser.version(), playwright_core: pc, sandbox: true,
    blocked: [...blocked].map(u => u.slice(0, 200)), warnings: warnings.slice(0, 20) });
  if (cmd === 'info') {
    out({ ...base(), ...meta });
  } else if (cmd === 'stills') {
    fs.mkdirSync(opt.out_dir, { recursive: true });
    const files = [];
    for (const t of opt.times) {
      await draw(page, t);
      const f = path.join(opt.out_dir, `t_${Number(t).toFixed(3)}.png`);
      await page.screenshot({ path: f, type: 'png', omitBackground: !!opt.alpha });
      files.push(f);
    }
    out({ ...base(), dur: meta.dur, files });
  } else if (cmd === 'frames') {
    const fps = Number(opt.fps || 30);
    if (!(meta.dur > 0)) fail(`window.DUR must be a positive number of seconds (got ${meta.dur})`);
    const total = Math.max(1, Math.round(meta.dur * fps));
    const ff = state.ffmpeg = spawn('ffmpeg', opt.ffmpeg, { stdio: ['pipe', 'ignore', 'pipe'] });
    let ffErr = '', dead = null;
    ff.stderr.on('data', d => { ffErr = (ffErr + d).slice(-2000); });
    const closed = new Promise(r => ff.on('close', r));
    ff.on('error', e => { dead = e.message; });
    ff.stdin.on('error', () => { dead = dead || 'ffmpeg closed its input early'; });
    for (let f = 0; f < total && !dead; f++) {
      await draw(page, f / fps);
      const buf = await page.screenshot({ type: 'png', omitBackground: !!opt.alpha });
      if (!ff.stdin.write(buf)) await Promise.race([new Promise(r => ff.stdin.once('drain', r)), closed]);
    }
    ff.stdin.end();
    const code = await closed;
    if (dead || code !== 0) fail(`ffmpeg failed: ${dead || 'exit ' + code}\n${ffErr}`);
    out({ ...base(), dur: meta.dur, frames: total, fps, ev: meta.ev });
  } else if (cmd === 'texts') {
    if (!meta.has_texts) { out({ ...base(), dur: meta.dur, no_texts: true, samples: [] }); return; }
    const step = Number(opt.step || 0.04), samples = [];
    for (let i = 0; i * step <= meta.dur + 1e-9; i++) {
      const t = +(i * step).toFixed(6);
      await draw(page, t);
      const boxes = await page.evaluate(tt => (window.TEXTS(tt) || []).map(b => ({
        id: String(b.id), text: String(b.text), x0: +b.x0, y0: +b.y0, x1: +b.x1, y1: +b.y1, pass: !!b.pass })), t);
      samples.push({ t, boxes });
    }
    out({ ...base(), dur: meta.dur, step, w: opt.w, h: opt.h, samples });
  } else fail(`unknown command ${cmd}`, 2);
}

let code = 0;
try { await main(); }
catch (e) { code = e instanceof Fail ? e.code : 1; console.error(e instanceof Fail ? e.message : `render stopped: ${String(e && e.message || e).split('\n')[0]}`); }
finally { await cleanup(); }
process.exit(code);
