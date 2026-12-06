// Renders docs/workflow.html to docs/workflow.gif: headless Chrome steps the page frame by frame, ffmpeg encodes.
// Usage: node docs/workflow_gif.mjs [out.gif] [seconds]   (needs Chrome, ffmpeg, Node 22+)
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url)), FPS = 12.5;
const out = process.argv[2] || join(here, 'workflow.gif'), tmp = mkdtempSync(join(tmpdir(), 'aie-gif-'));
const chrome = spawn(process.env.CHROME || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${tmp}/profile`, '--hide-scrollbars', 'about:blank']);
try {
  const url = await new Promise(r => chrome.stderr.on('data', d => { const m = /ws:\/\/\S+/.exec(d); if (m) r(m[0]); }));
  const ws = new WebSocket(url); await new Promise(r => ws.onopen = r);
  let id = 0; const waiting = new Map();
  ws.onmessage = e => { const m = JSON.parse(e.data); if (m.error) throw new Error(JSON.stringify(m.error)); waiting.get(m.id)?.(m.result); waiting.delete(m.id); };
  const send = (method, params = {}, sessionId) => new Promise(r => { waiting.set(++id, r); ws.send(JSON.stringify({ id, method, params, sessionId })); });
  const { targetId } = await send('Target.createTarget', { url: pathToFileURL(join(here, 'workflow.html')).href + '?capture' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Emulation.setDeviceMetricsOverride', { width: 840, height: 600, deviceScaleFactor: 1, mobile: false }, sessionId);
  const js = async x => (await send('Runtime.evaluate', { expression: x, returnByValue: true }, sessionId)).result.value;
  let dur = 0; while (!(dur = await js('window.DURATION || 0'))) await new Promise(r => setTimeout(r, 100));
  const n = Math.ceil(Math.min(dur, +process.argv[3] || dur) * FPS);
  for (let f = 0; f < n; f++) {
    await js(`seek(${f / FPS})`);
    const { data } = await send('Page.captureScreenshot', { format: 'png' }, sessionId);
    writeFileSync(join(tmp, `f${String(f).padStart(4, '0')}.png`), Buffer.from(data, 'base64'));
  }
  execFileSync('ffmpeg', ['-v', 'error', '-y', '-framerate', String(FPS), '-i', join(tmp, 'f%04d.png'), '-vf',
    'split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=none:diff_mode=rectangle', '-loop', '0', out]);
  console.log(`${out}: ${n} frames, ${(n / FPS).toFixed(1)}s`);
} finally {
  const gone = new Promise(r => chrome.on('exit', r)); chrome.kill(); await gone;  // Chrome writes its profile until it exits
  rmSync(tmp, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
}
