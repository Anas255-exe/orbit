// Records docs/orbit-demo.mp4 + docs/orbit-demo.gif from Orbit's demo mode. No npm deps (Node 22+: built-in WebSocket/fetch).
//   node tools/record-demo.mjs
// Starts its own `server.py --demo` on port 4400 (never 4321, never real data) and a throwaway headless Chrome.
// Smoothness: each tab's clock (rAF, timers, Date, CSS animations) is advanced by this script exactly 1/30 s per frame, then screenshotted at DPR 2,
// so capture speed never shows in the video. The cursor dot, captions, fades and end card are injected by this script only.
import {spawn, execFileSync} from "node:child_process";
import fs from "node:fs";
import path from "node:path";

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const PORT = 4400, BASE = `http://127.0.0.1:${PORT}`, CDP = 9333, FPS = 30, W = 1920, H = 1080;
const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const FFMPEG = process.env.FFMPEG || "/opt/homebrew/bin/ffmpeg";
const FRAMES = path.join(ROOT, "tools/.frames"), PROFILE = path.join(ROOT, "tools/.chrome-profile");
const sleep = ms => new Promise(r => setTimeout(r, ms));
const ease = k => k < .5 ? 4 * k ** 3 : 1 - (-2 * k + 2) ** 3 / 2;  // in-out cubic: cursor paths

// ---------- processes ----------
const busy = await fetch(BASE + "/api/state").then(() => true, () => false);
if (busy) throw new Error(`port ${PORT} already in use: stop that server first (the recorder starts its own demo server)`);
fs.rmSync(FRAMES, {recursive: true, force: true}); fs.mkdirSync(FRAMES, {recursive: true});
fs.rmSync(PROFILE, {recursive: true, force: true});
const server = spawn("python3", ["server.py", "--demo"], {cwd: ROOT, env: {...process.env, ORBIT_PORT: String(PORT), ORBIT_DEMO: "1"}, stdio: "ignore"});
const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${CDP}`, `--user-data-dir=${PROFILE}`, "--no-first-run",
  "--no-default-browser-check", "--hide-scrollbars", "--mute-audio", `--window-size=${W},${H}`, "--force-color-profile=srgb", "about:blank"], {stdio: "ignore"});
const cleanup = () => { try { chrome.kill(); } catch {} try { server.kill(); } catch {} };
process.on("exit", cleanup); process.on("SIGINT", () => process.exit(130));

let wsUrl;
for (let i = 0; i < 100 && !wsUrl; i++) { try { wsUrl = (await (await fetch(`http://127.0.0.1:${CDP}/json/version`)).json()).webSocketDebuggerUrl; } catch { await sleep(100); } }
for (let i = 0; i < 100; i++) { if (await fetch(BASE + "/api/state").then(r => r.ok, () => false)) break; await sleep(100); }
if (!wsUrl) throw new Error("Chrome did not start");

// ---------- CDP over one socket, flattened sessions ----------
const ws = new WebSocket(wsUrl); await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
let seq = 0; const pending = new Map(), listeners = new Set();
ws.onmessage = m => { const d = JSON.parse(m.data);
  if (d.id && pending.has(d.id)) { const [res, rej] = pending.get(d.id); pending.delete(d.id); d.error ? rej(new Error(d.error.message)) : res(d.result); }
  else listeners.forEach(f => f(d)); };
const send = (method, params = {}, sessionId) => new Promise((res, rej) => { const id = ++seq; pending.set(id, [res, rej]); ws.send(JSON.stringify({id, method, params, sessionId})); });
const once = (method, sessionId, timeout = 20000) => new Promise((res, rej) => {
  const t = setTimeout(() => { listeners.delete(f); rej(new Error("timeout waiting for " + method)); }, timeout);
  const f = d => { if (d.method === method && d.sessionId === sessionId) { clearTimeout(t); listeners.delete(f); res(d.params); } }; listeners.add(f); });

// the page's clock, owned by the recorder: rAF, timers, Date, performance.now and every CSS / Web Animation advance only when
// __tick(ms) is called, once per video frame. Chrome's own virtual time deadlocks screenshots at 30fps steps, this does not.
const WARP = `(() => { if (window.__tick) return;
  const RD = Date, rnow = performance.now.bind(performance), base = RD.now(); let vnow = rnow();
  performance.now = () => vnow; const vdate = () => base + vnow;
  window.Date = class extends RD { constructor(...a) { a.length ? super(...a) : super(vdate()); } static now() { return vdate(); } };
  let raf = new Map(), rid = 0, timers = new Map(), tid = 0;
  window.requestAnimationFrame = f => { raf.set(++rid, f); return rid; }; window.cancelAnimationFrame = id => raf.delete(id);
  const add = (f, ms, args, rep) => { const id = ++tid; timers.set(id, {f, ms: Math.max(0, +ms || 0), at: vnow + Math.max(0, +ms || 0), args, rep}); return id; };
  window.setTimeout = (f, ms, ...a) => add(f, ms, a, false); window.setInterval = (f, ms, ...a) => add(f, ms, a, true);
  window.clearTimeout = window.clearInterval = id => timers.delete(id);
  const anims = new WeakMap();
  window.__tick = async ms => { const end = vnow + ms;
    for (;;) { let nx = null; for (const [id, t] of timers) if (t.at <= end && (!nx || t.at < nx[1].at)) nx = [id, t]; if (!nx) break;
      const [id, t] = nx; vnow = Math.max(vnow, t.at); if (t.rep) t.at = vnow + Math.max(4, t.ms); else timers.delete(id);
      try { typeof t.f === "function" ? t.f(...t.args) : eval(t.f); } catch (e) { console.error(e); } await 0; }
    vnow = end;
    const cbs = [...raf.values()]; raf.clear(); for (const f of cbs) { try { f(vnow); } catch (e) { console.error(e); } }
    for (const a of document.getAnimations()) { if (!anims.has(a)) { anims.set(a, vnow); a.pause(); } try { a.currentTime = vnow - anims.get(a); } catch {} }
    await new Promise(r => queueMicrotask(r)); }; })()`;

// the recorder's own overlay: cursor dot, caption, fade. Lives only in the recorded tabs, never in the app's files.
const OVERLAY = `(() => { if (window.__rec) return; const mk = () => {
  const st = document.createElement("style"); st.textContent = \`
  #__rc{position:fixed;left:0;top:0;width:18px;height:18px;margin:-9px 0 0 -9px;border-radius:50%;z-index:2147483647;pointer-events:none;
    background:radial-gradient(circle,rgba(255,255,255,.95) 0 3.5px,rgba(255,255,255,.35) 4.5px,rgba(255,255,255,0) 9px);transition:none;will-change:transform}
  #__rc.dn{background:radial-gradient(circle,rgba(127,238,100,1) 0 3.5px,rgba(127,238,100,.45) 5px,rgba(127,238,100,0) 9px)}
  #__rcap{position:fixed;left:32px;bottom:28px;z-index:2147483646;pointer-events:none;font:400 15px/20px "DM Mono",ui-monospace,Menlo,monospace;
    letter-spacing:.3px;color:rgba(234,236,232,.86);background:rgba(11,12,11,.72);border:1px solid rgba(255,255,255,.08);border-radius:6px;padding:7px 12px;opacity:0}
  #__rcap b{font-weight:400;color:#7fee64}
  #__rfade{position:fixed;inset:0;background:#0b0c0b;z-index:2147483645;pointer-events:none;opacity:0}\`;
  document.head.append(st);
  for (const id of ["__rfade", "__rcap", "__rc"]) document.body.append(Object.assign(document.createElement("div"), {id}));
  window.__rec = (s) => { const c = document.getElementById("__rc"), cap = document.getElementById("__rcap"), f = document.getElementById("__rfade");
    c.style.transform = \`translate(\${s.x}px,\${s.y}px)\`; c.style.opacity = s.cur; c.classList.toggle("dn", !!s.down);
    if (cap.innerHTML !== s.cap) cap.innerHTML = s.cap; cap.style.opacity = s.capO; f.style.opacity = s.fade; }; };
  document.body ? mk() : addEventListener("DOMContentLoaded", mk); })()`;

async function openTab(url) {
  const {targetId} = await send("Target.createTarget", {url: "about:blank"});
  const {sessionId} = await send("Target.attachToTarget", {targetId, flatten: true});
  const s = (m, p) => send(m, p, sessionId);
  await s("Page.enable"); await s("Runtime.enable");
  await s("Emulation.setDeviceMetricsOverride", {width: W, height: H, deviceScaleFactor: 2, mobile: false});
  await s("Emulation.setFocusEmulationEnabled", {enabled: true});
  await s("Page.addScriptToEvaluateOnNewDocument", {source: WARP}); await s("Page.addScriptToEvaluateOnNewDocument", {source: OVERLAY});
  const tab = {targetId, sessionId, s};
  if (url) await load(tab, url);
  return tab;
}
async function load(tab, url) {  // the page clock ticks in step with real time while it loads (fonts, first state fetch, figures)
  const loaded = once("Page.loadEventFired", tab.sessionId);
  await tab.s("Page.navigate", {url}); await loaded;
  for (let i = 0; i < 75; i++) { await tab.s("Runtime.evaluate", {expression: "window.__tick && __tick(33.3)", awaitPromise: true}); await sleep(33); }
}
const evalIn = async (tab, expr) => (await tab.s("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true})).result.value;

// ---------- the frame loop ----------
let tab, frameNo = 0, cur = {x: W * .78, y: H * .82, down: false, o: 0}, cap = "", capO = 0, fade = 0;
const sceneStarts = [];
async function frame(vms = 1000 / FPS) {
  await tab.s("Runtime.evaluate", {awaitPromise: true,
    expression: `window.__rec && __rec(${JSON.stringify({x: cur.x, y: cur.y, cur: cur.o, down: cur.down, cap, capO, fade})}); __tick(${vms})`});
  const {data} = await tab.s("Page.captureScreenshot", {format: "jpeg", quality: 92, optimizeForSpeed: true});
  fs.writeFileSync(path.join(FRAMES, `f${String(frameNo++).padStart(5, "0")}.jpg`), Buffer.from(data, "base64"));
  if (frameNo % 60 === 0) process.stdout.write(`  ${(frameNo / FPS).toFixed(0)}s`);
}
const hold = async (sec, vms) => { for (let i = 0, n = Math.round(sec * FPS); i < n; i++) await frame(vms); };
const mouse = (type, extra = {}) => tab.s("Input.dispatchMouseEvent", {type, x: cur.x, y: cur.y, button: "none", ...extra});
async function moveTo(target, sec) {  // target: {x,y} or a function of time (planets move); eased path, one mousemove per frame
  const x0 = cur.x, y0 = cur.y, n = Math.max(1, Math.round(sec * FPS));
  for (let i = 1; i <= n; i++) { const t = typeof target === "function" ? await target() : target, k = ease(i / n);
    cur.x = x0 + (t.x - x0) * k; cur.y = y0 + (t.y - y0) * k; await mouse("mouseMoved"); await frame(); }
}
async function click() {
  cur.down = true; await mouse("mousePressed", {button: "left", buttons: 1, clickCount: 1}); await frame(); await frame();
  await mouse("mouseReleased", {button: "left", buttons: 0, clickCount: 1}); cur.down = false; await frame();
}
async function key(k, code, vk) {
  await tab.s("Input.dispatchKeyEvent", {type: "rawKeyDown", key: k, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk});
  await tab.s("Input.dispatchKeyEvent", {type: "keyUp", key: k, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk});
}
async function type(text, framesPerChar = 2) { for (const ch of text) { await tab.s("Input.insertText", {text: ch}); for (let i = 0; i < framesPerChar; i++) await frame(); } }
async function box(sel) {  // centre of the first visible match, CSS px
  const r = await evalIn(tab, `(() => { const e = [...document.querySelectorAll(${JSON.stringify(sel)})].find(e => e.getClientRects().length); if (!e) return null;
    e.scrollIntoView({block: "nearest"}); const b = e.getBoundingClientRect(); return {x: b.left + b.width / 2, y: b.top + b.height / 2, l: b.left, w: b.width}; })()`);
  if (!r) throw new Error("not on screen: " + sel); return r;
}
const fadeTo = async (to, sec) => { const f0 = fade, n = Math.round(sec * FPS); for (let i = 1; i <= n; i++) { fade = f0 + (to - f0) * (i / n); await frame(); } };
async function scene(caption) { sceneStarts.push(frameNo); cap = caption; capO = 0; }
const capIn = async () => { for (let i = 1; i <= 9; i++) { capO = i / 9; await frame(); } };
async function use(t) { tab = t; await send("Target.activateTarget", {targetId: t.targetId}); await mouse("mouseMoved"); }

// ---------- storyboard ----------
const t0 = Date.now();
const space = await openTab(`${BASE}/?space`);
const planets = () => evalIn(space, `hits.filter(h => h[0] === "planet").map(h => ({name: h[1].p.name, tok: h[1].p.tokens7, x: h[2], y: h[3], r: h[4]}))`);
const ps = await planets(); if (ps.length < 3) throw new Error("space view: no planets");
const biggest = [...ps].sort((a, b) => b.tok - a.tok)[0].name;
const others = ps.filter(p => p.name !== biggest).sort((a, b) => b.tok - a.tok).slice(0, 2).map(p => p.name);
const planetAt = name => async () => { const p = (await planets()).find(p => p.name === name); return {x: p.x, y: p.y}; };
console.log("space:", {biggest, hover: others});

// 1. space: hook first: pulsar, beams, comets; two hovers, zoom on the biggest, panel, hold, Esc
await use(space);
await scene(`<b>●</b> every chat, one sky`);
fade = 1; await fadeTo(0, .4); await capIn(); await hold(.3);
cur.o = 1; await moveTo(planetAt(others[0]), 1.0); await hold(.75);
await moveTo(planetAt(others[1]), .8); await hold(.75);
await moveTo(planetAt(biggest), .8); await hold(.15); await click();
await hold(2.6);  // camera eases in (600ms), panel with the chats, then a 2s hold
await key("Escape", "Escape", 27); await hold(.9);
await fadeTo(1, .35);

// 2. home: the waiting chat that asked about tax rounding. Demo statuses cycle every 75s (server.py DEMO_PERIOD);
//    "Fix cart total rounding" asks its question when floor(now/75s) % 4 == 0, so start Home right as that window opens.
const PERIOD = 75000, cyc = 4 * PERIOD, into = Date.now() % cyc;  // the question window = the first PERIOD of each 4-step cycle
if (into > 8000) { const w = cyc - into + 1500; console.log(`\nwaiting ${Math.round(w / 1000)}s for the demo chat to ask its question…`); await sleep(w); }
// the server caches state for a few seconds: wait until it actually serves the question
const asking = async () => (await (await fetch(BASE + "/api/state")).json()).sessions.some(s => s.title.startsWith("Fix cart total rounding") && s.group === "waiting");
for (let i = 0; i < 60 && !(await asking()); i++) await sleep(500);
const home = await openTab(`${BASE}/?nointro`);
const sid = await evalIn(home, `(S?.sessions.find(s => s.title.startsWith("Fix cart total rounding") && s.group === "waiting") || {}).id`);
if (!sid) throw new Error("the cart-rounding chat is not waiting: " + await evalIn(home, `JSON.stringify([location.href, document.hidden, S && S.now, S && S.sessions.map(s => s.group + ":" + s.title.slice(0, 20))])`));
cur.o = 1; fade = 1; await use(home);
await scene(`<b>●</b> see who's waiting, reply in place`);
await fadeTo(0, .35); await capIn();
await moveTo(await box(`[data-card="${sid}"] .t`), .9); await hold(.1); await click();
await hold(.6);  // accordion opens
await moveTo(await box(`[data-reply="${sid}"]`), .6); await click();
await type("Yes, round the tax too");
await hold(.35); await key("Enter", "Enter", 13);
await hold(.3); await moveTo({x: cur.x + 140, y: cur.y + 60}, .6);
await hold(2.4);  // toast + "You → …" note under the card
await fadeTo(1, .3);

// 3. rail: hover the project list (planet phases + sparklines), open one lens, back to All
await scene(`<b>●</b> projects at a glance`);
await fadeTo(0, .3); await capIn();
const rail = await evalIn(home, `[...document.querySelectorAll("#plist [data-lens]")].filter(e => e.dataset.lens).slice(0, 6).map(e => { const b = e.getBoundingClientRect(); return {k: e.dataset.lens, x: b.left + b.width * .45, y: b.top + b.height / 2}; })`);
await moveTo(rail[0], .7);
for (const r of rail.slice(1, 5)) { await moveTo(r, .32); await hold(.12); }
const pick = rail.find(r => r.k === "name:pixel-shop") || rail[1];
await moveTo(pick, .5); await hold(.1); await click();
await hold(2.4);
await moveTo(await box(`#plist [data-lens=""]`), .7); await click();
await hold(.8);
await fadeTo(1, .3);

// 4. focus: picker → 2 tasks → start → timer + chats strip → fast-forward → Done → celebration → Done → celebration → summary
await scene(`<b>●</b> focus, then celebrate`);
await evalIn(home, `scrollTo(0, 0)`);
await fadeTo(0, .3); await capIn();
await moveTo(await box(`[data-fpick]`), .7); await click();
await hold(.6);
const rows = await evalIn(home, `[...document.querySelectorAll(".fpi")].slice(0, 2).map(e => { const b = e.getBoundingClientRect(); return {x: b.left + Math.min(b.width / 2, 220), y: b.top + b.height / 2}; })`);
for (const r of rows) { await moveTo(r, .5); await click(); await hold(.15); }
await moveTo(await box(`[data-start]`), .55); await click();
await hold(1.3);
const capWas = cap; cap = `${capWas}  <b>▸▸</b> ×30`;
await hold(1.2, 1000);  // fast-forward: each frame = 1s of virtual time (the timer runs 36s)
cap = capWas; await hold(.3);
for (let n = 0; n < 2; n++) {
  await moveTo(await box(`[data-fdone]`), .6); await click();
  await moveTo({x: cur.x + 260, y: cur.y + 150}, .5);  // out of the settle figure's way
  await hold(2.2);  // celebration plays to the end (2.4s), then the next task / the summary
}
await hold(.8);
await fadeTo(1, .35);

// 5. end card: rendered here, not in the app
const end = await openTab();
await end.s("Page.navigate", {url: "data:text/html;charset=utf-8," + encodeURIComponent(`<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500&display=block" rel="stylesheet">
<style>html,body{margin:0;height:100%;background:#0b0c0b;color:#eaece8;font-family:Geist,system-ui,sans-serif}
body{display:flex;align-items:center;justify-content:center}.c{text-align:center}
h1{font-weight:500;font-size:112px;letter-spacing:-4px;margin:0;display:flex;align-items:center;gap:28px;justify-content:center}
h1 i{width:26px;height:26px;border-radius:50%;background:#7fee64;box-shadow:0 0 40px rgba(127,238,100,.45)}
p{font-size:34px;letter-spacing:-.4px;color:rgba(234,236,232,.62);margin:22px 0 0}</style></head>
<body><div class="c"><h1><i></i>Orbit</h1><p>Mission control for your Claude Code sessions</p></div></body></html>`)});
await sleep(2000);
await use(end); cur.o = 0; cap = ""; capO = 0; fade = 1;
await scene("");
await fadeTo(0, .6); await hold(3.8);

const total = frameNo / FPS;
console.log(`\n${frameNo} frames (${total.toFixed(1)}s video) in ${((Date.now() - t0) / 1000).toFixed(0)}s; scenes at`, sceneStarts.map(f => (f / FPS).toFixed(1)).join(" / "));
cleanup();

// ---------- encode ----------
const out = path.join(ROOT, "docs/orbit-demo.mp4"), gif = path.join(ROOT, "docs/orbit-demo.gif");
const ff = args => execFileSync(FFMPEG, ["-hide_banner", "-loglevel", "error", "-y", ...args], {stdio: "inherit"});
ff(["-framerate", String(FPS), "-i", path.join(FRAMES, "f%05d.jpg"), "-vf", `scale=${W}:${H}:flags=lanczos:out_range=tv,format=yuv420p`, "-color_range", "tv",
  "-c:v", "libx264", "-preset", "slow", "-crf", process.env.CRF || "22", "-tune", "animation", "-movflags", "+faststart", "-r", String(FPS), out]);
ff(["-t", "12", "-i", out, "-filter_complex",
  "fps=15,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle", gif]);
const mb = f => (fs.statSync(f).size / 1048576).toFixed(2) + "MB";
console.log(`mp4 ${mb(out)}  gif ${mb(gif)}`);
if (!process.env.KEEP_FRAMES) fs.rmSync(FRAMES, {recursive: true, force: true});
fs.rmSync(PROFILE, {recursive: true, force: true});
process.exit(0);
