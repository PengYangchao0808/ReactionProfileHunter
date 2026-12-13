// Layout QA for index2.html: overflow, unloaded images, clipped text, tiny text.
// Dependency-free CDP; Node 22+ (global fetch/WebSocket).
import {spawn} from 'node:child_process';
import {mkdtempSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const chrome = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const url = new URL('./index2.html', import.meta.url).href;
const port = 9381;
const profile = mkdtempSync(join(tmpdir(), 'phorbol-i2-qa-'));
const proc = spawn(chrome, ['--headless=new', '--disable-gpu', `--remote-debugging-port=${port}`,
  `--user-data-dir=${profile}`, '--allow-file-access-from-files', '--window-size=1920,1080', url], {stdio: 'ignore'});

const js = `(() => {
 const out = [];
 const slides = [...document.querySelectorAll('.deck > section.slide')];
 const desc = el => {
   const cls = String((el.className && el.className.baseVal !== undefined) ? el.className.baseVal : el.className || '');
   const txt = (el.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 40);
   return el.tagName.toLowerCase() + (cls ? '.' + cls.split(/\\s+/).slice(0, 2).join('.') : '') + ' | ' + txt;
 };
 slides.forEach((s, i) => {
   const sr = s.getBoundingClientRect();
   const problems = [];
   const walk = el => {
     const r = el.getBoundingClientRect();
     const cs = getComputedStyle(el);
     if (r.width === 0 && r.height === 0) return;
     if (cs.display === 'none' || cs.visibility === 'hidden') return;
     if (r.right > sr.right + 1.5 || r.bottom > sr.bottom + 1.5 || r.left < sr.left - 1.5 || r.top < sr.top - 1.5)
       problems.push({kind: 'escapes-slide', el: desc(el), box: [r.left, r.top, r.right, r.bottom].map(Math.round)});
     // clipped text inside scroll containers
     if (el.scrollHeight > el.clientHeight + 2 && cs.overflow !== 'visible' && el.clientHeight > 0 && !el.querySelector('img,svg'))
       problems.push({kind: 'vertical-clip', el: desc(el), sh: el.scrollHeight, ch: el.clientHeight});
     [...el.children].forEach(walk);
   };
   [...s.children].forEach(walk);
   [...s.querySelectorAll('img')].forEach(img => {
     if (!img.complete || img.naturalWidth === 0) problems.push({kind: 'image-not-loaded', src: (img.getAttribute('src') || '').slice(0, 40)});
   });
   const txt = (s.innerText || '').trim();
   if (txt.length < 8 && !s.querySelector('img,svg')) problems.push({kind: 'empty-slide'});
   if (problems.length) out.push({slide: i + 1, id: s.id, title: s.getAttribute('data-title') || '', count: problems.length, problems: problems.slice(0, 12)});
 });
 return JSON.stringify({slides: slides.length, out}, null, 1);
})()`;

const sleep = ms => new Promise(r => setTimeout(r, ms));
let ws;
try {
  let wsUrl;
  for (let i = 0; i < 60; i++) {
    try {
      const tabs = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
      wsUrl = tabs.find(t => t.type === 'page')?.webSocketDebuggerUrl;
      if (wsUrl) break;
    } catch {}
    await sleep(400);
  }
  if (!wsUrl) throw new Error('Cannot attach to Chrome');
  ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  await sleep(2500);
  const send = (id, method, params) => new Promise((res, rej) => {
    const h = e => { const m = JSON.parse(e.data); if (m.id === id) { ws.removeEventListener('message', h); m.error ? rej(new Error(JSON.stringify(m.error))) : res(m); } };
    ws.addEventListener('message', h);
    ws.send(JSON.stringify({id, method, params}));
  });
  const r = await send(1, 'Runtime.evaluate', {expression: js, returnByValue: true});
  const value = r.result.result.value;
  writeFileSync(new URL('./qa-i2-layout.json', import.meta.url), value, 'utf8');
  const data = JSON.parse(value);
  console.log('slides:', data.slides, '| slides with problems:', data.out.length);
  console.log(value);
} catch (e) {
  console.error(String(e));
  process.exitCode = 1;
} finally {
  try { ws?.close(); } catch {}
  proc.kill();
}
