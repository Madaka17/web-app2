// The 3D map inside a terminal: headless Chrome draws the page, and each frame is
// printed as truecolor half blocks. Needs Node 22+, Chrome, and the app running.
//   npm run map:terminal [-- <url>]
import { spawn } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { inflateSync } from 'node:zlib';

const URL_3D = process.argv[2] ?? 'http://127.0.0.1:5173/map?view=3d&lat=13.7373&lng=100.5601';
const CHROME = process.env.CHROME ?? 'google-chrome';
/** Page pixels per printed pixel. Lower draws thicker columns with less of the city. */
const PX = 5;
const HELP = 'arrows move · a/d turn · w/s tilt · +/- zoom · enter price here · 1-4 type · [ ] size · o orbit · q quit';

/** Decodes an 8-bit RGB or RGBA PNG, the only kinds Chrome's screenshots use. */
export function decodePng(buf) {
  let width, height, bpp;
  const idat = [];
  for (let at = 8; at < buf.length;) {
    const size = buf.readUInt32BE(at);
    const type = buf.toString('latin1', at + 4, at + 8);
    const data = buf.subarray(at + 8, at + 8 + size);
    if (type === 'IHDR') {
      width = data.readUInt32BE(0);
      height = data.readUInt32BE(4);
      bpp = { 2: 3, 6: 4 }[data[9]];
      if (data[8] !== 8 || !bpp) throw new Error('unsupported PNG');
    } else if (type === 'IDAT') idat.push(data);
    at += size + 12;
  }
  const raw = inflateSync(Buffer.concat(idat));
  const stride = width * bpp;
  const out = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)];
    for (let x = 0; x < stride; x++) {
      const i = y * stride + x;
      const a = x >= bpp ? out[i - bpp] : 0;
      const b = y > 0 ? out[i - stride] : 0;
      const c = x >= bpp && y > 0 ? out[i - stride - bpp] : 0;
      let add = 0;
      if (filter === 1) add = a;
      else if (filter === 2) add = b;
      else if (filter === 3) add = (a + b) >> 1;
      else if (filter === 4) {
        const pa = Math.abs(b - c), pb = Math.abs(a - c), pc = Math.abs(a + b - 2 * c);
        add = pa <= pb && pa <= pc ? a : pb <= pc ? b : c;
      }
      out[i] = raw[y * (stride + 1) + 1 + x] + add;
    }
  }
  return { width, height, bpp, data: out };
}

/** Two pixel rows per text row: the upper one as foreground, the lower as background. */
export function toAnsi({ width, height, bpp, data }) {
  const rgb = (x, y) => {
    const i = (y * width + x) * bpp;
    return `${data[i]};${data[i + 1]};${data[i + 2]}`;
  };
  const lines = [];
  for (let y = 0; y + 1 < height; y += 2) {
    let line = '', last = '';
    for (let x = 0; x < width; x++) {
      const code = `\x1b[38;2;${rgb(x, y)};48;2;${rgb(x, y + 1)}m`;
      line += (code === last ? '' : code) + '▀';
      last = code;
    }
    lines.push(`${line}\x1b[0m`);
  }
  return lines;
}

async function connect(chrome) {
  const browserUrl = await new Promise((resolve, reject) => {
    let log = '';
    chrome.stderr.on('data', (d) => {
      log += d;
      const m = log.match(/ws:\/\/\S+/);
      if (m) resolve(m[0]);
    });
    chrome.on('error', reject);
    chrome.on('exit', () => reject(new Error(`Chrome stopped: ${log.slice(-300)}`)));
  });
  const { host } = new URL(browserUrl);
  const page = (await (await fetch(`http://${host}/json`)).json()).find((t) => t.type === 'page');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
  const waiting = new Map();
  let id = 0;
  ws.onmessage = ({ data }) => {
    const msg = JSON.parse(data);
    const w = waiting.get(msg.id);
    if (!w) return;
    waiting.delete(msg.id);
    if (msg.error) w.reject(new Error(msg.error.message));
    else w.resolve(msg.result);
  };
  return (method, params = {}) => new Promise((resolve, reject) => {
    waiting.set(++id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function main() {
  if (!process.stdin.isTTY || !process.stdout.isTTY) throw new Error('run this in a terminal');
  await fetch(URL_3D).catch(() => { throw new Error(`nothing answers at ${URL_3D}; start the app with: npm run dev`); });
  const profile = mkdtempSync(path.join(tmpdir(), 'map3d-'));
  const chrome = spawn(CHROME, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
    '--no-first-run', '--enable-gpu', '--enable-unsafe-swiftshader', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  let quitting = false;
  const quit = (code = 0, message = '') => {
    if (quitting) return;
    quitting = true;
    process.stdout.write('\x1b[?25h\x1b[?1049l');
    if (message) console.error(message);
    chrome.once('exit', () => {
      // Chrome's helper processes may still be writing here for a moment.
      rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 })
        .catch((err) => console.error(`could not remove ${profile}: ${err.message}`))
        .finally(() => process.exit(code));
    });
    chrome.kill();
  };
  process.on('SIGTERM', () => quit());
  process.on('SIGHUP', () => quit());
  try {
    const send = await connect(chrome);
    const run = async (expression) => (await send('Runtime.evaluate', { expression, returnByValue: true })).result.value;
    let cols, rows;
    const resize = async () => {
      cols = process.stdout.columns;
      rows = process.stdout.rows - 2;
      await send('Emulation.setDeviceMetricsOverride', { width: cols * PX, height: rows * 2 * PX, deviceScaleFactor: 1, mobile: false });
    };
    const key = async (code, shift = false) => {
      const k = { windowsVirtualKeyCode: code, modifiers: shift ? 8 : 0 };
      await send('Input.dispatchKeyEvent', { type: 'rawKeyDown', ...k });
      await send('Input.dispatchKeyEvent', { type: 'keyUp', ...k });
    };
    const pickCentre = async () => {
      const at = { x: (cols * PX) / 2, y: rows * PX, button: 'left', clickCount: 1 };
      await send('Input.dispatchMouseEvent', { type: 'mousePressed', ...at });
      await send('Input.dispatchMouseEvent', { type: 'mouseReleased', ...at });
    };
    const setType = (n) => run(`document.querySelectorAll('aside [role=group] button')[${n}]?.click()`);
    const scaleArea = (f) => run(`(() => {
      const el = document.querySelector('aside input[inputmode=decimal]');
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, String(Math.max(10, Math.round(Number(el.value) * ${f}))));
      el.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);

    process.stdout.write('\x1b[?1049h\x1b[?25l\x1b[2J\x1b[Hloading the 3D map…');
    await resize();
    process.stdout.on('resize', () => { process.stdout.write('\x1b[2J'); resize().catch(() => {}); });
    await send('Page.enable');
    // Only the map is worth printing at this size; the page's controls stay alive but unseen.
    await send('Page.addScriptToEvaluateOnNewDocument', { source: `addEventListener('DOMContentLoaded', () => {
      const s = document.createElement('style');
      s.textContent = 'body *{visibility:hidden!important}.maplibregl-canvas,.map3d-dot{visibility:visible!important}.maplibregl-map{position:fixed!important;inset:0;z-index:99999}';
      document.head.append(s);
    })` });
    await send('Page.navigate', { url: URL_3D });
    for (let i = 0; !(await run("!!document.querySelector('.maplibregl-canvas')")); i++) {
      if (i > 100) throw new Error('the 3D map did not start (is WebGL 2 available?)');
      await new Promise((r) => setTimeout(r, 200));
    }

    let orbit = false;
    const actions = {
      '\x1b[A': () => key(38), '\x1b[B': () => key(40), '\x1b[C': () => key(39), '\x1b[D': () => key(37),
      a: () => key(37, true), d: () => key(39, true), w: () => key(38, true), s: () => key(40, true),
      '+': () => key(187), '=': () => key(187), '-': () => key(189), '\r': pickCentre,
      1: () => setType(0), 2: () => setType(1), 3: () => setType(2), 4: () => setType(3),
      '[': () => scaleArea(0.9), ']': () => scaleArea(1.1), o: () => { orbit = !orbit; },
    };
    process.stdin.setRawMode(true).setEncoding('utf8').on('data', (k) => {
      if (k === 'q' || k === '\x03') quit();
      else Promise.resolve(actions[k]?.()).catch(() => {});
    });

    let shown = '', turned = 0;
    while (!quitting) {
      const started = Date.now();
      if (orbit && started - turned > 350) { turned = started; await key(39, true); }
      const status = await run(`(() => {
        const canvas = document.querySelector('.maplibregl-canvas');
        if (canvas && document.activeElement !== canvas && !document.activeElement?.closest('aside')) canvas.focus();
        const price = document.querySelector('.map3d-label:not([hidden])')?.textContent;
        const type = document.querySelector('aside [role=group] button[aria-pressed=true]')?.textContent;
        const area = document.querySelector('aside input[inputmode=decimal]')?.value;
        return [type, area && area + ' sqm', price ?? 'press enter to price the centre'].filter(Boolean).join(' · ');
      })()`);
      const { data } = await send('Page.captureScreenshot', { format: 'png', optimizeForSpeed: true,
        clip: { x: 0, y: 0, width: cols * PX, height: rows * 2 * PX, scale: 1 / PX } });
      const frame = [...toAnsi(decodePng(Buffer.from(data, 'base64'))), `\x1b[1;97;41m ${status} \x1b[0m\x1b[K`, `\x1b[2m${HELP.slice(0, cols - 1)}\x1b[0m\x1b[K`].join('\r\n');
      if (frame !== shown && !quitting) process.stdout.write(`\x1b[?2026h\x1b[H${frame}\x1b[?2026l`);
      shown = frame;
      await new Promise((r) => setTimeout(r, Math.max(0, 66 - (Date.now() - started))));
    }
  } catch (err) {
    quit(1, err.message);
  }
}

if (import.meta.filename === process.argv[1]) main().catch((err) => { console.error(err.message); process.exit(1); });
