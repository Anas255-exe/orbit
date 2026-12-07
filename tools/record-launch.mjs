// Records docs/orbit-launch.mp4 + docs/orbit-launch.gif: the ~30s launch film. Fork of tools/record-demo.mjs (same clock + CDP approach). No npm deps (Node 22+).
//   node tools/record-launch.mjs
// Starts its own `server.py --demo` on port 4401 (never 4321, never real data) and a throwaway headless Chrome.
// Each tab's clock (rAF, timers, Date, CSS animations) advances exactly 1/30 s per frame, screenshot at DPR 2, so capture speed never shows.
// Everything film-only (camera punch-in, cursor dot, title cards, end card, brighter space, the Slack ask + its new chat, the reply flipping to "working") is injected here, never in app files.
// Shots are recorded out of film order (Home first, while a demo chat is asking a question) into per-shot folders, then stitched in film order.
import {spawn, execFileSync} from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import {fileURLToPath} from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const WIN = process.platform === "win32";
const PORT = 4401, BASE = `http://127.0.0.1:${PORT}`, CDP = 9334, FPS = 30, W = 1920, H = 1080;
const CHROME = process.env.CHROME || (WIN ? "C:/Program Files/Google/Chrome/Application/chrome.exe" : "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome");
const FFMPEG = process.env.FFMPEG || (WIN ? "ffmpeg" : "/opt/homebrew/bin/ffmpeg");
const FRAMES = path.join(ROOT, "tools/.frames"), PROFILE = path.join(ROOT, "tools/.chrome-profile");
const sleep = ms => new Promise(r => setTimeout(r, ms));
const ease = k => k < .5 ? 4 * k ** 3 : 1 - (-2 * k + 2) ** 3 / 2;  // in-out cubic
const eout = k => 1 - (1 - k) ** 3;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v)), lerp = (a, b, k) => a + (b - a) * k;

// ---------- processes ----------
if (await fetch(BASE + "/api/state").then(() => true, () => false)) throw new Error(`port ${PORT} already in use`);
fs.rmSync(FRAMES, {recursive: true, force: true}); fs.mkdirSync(FRAMES, {recursive: true});
fs.rmSync(PROFILE, {recursive: true, force: true});
const server = spawn(WIN ? "py" : "python3", [...(WIN ? ["-3"] : []), "server.py", "--demo"], {cwd: ROOT, env: {...process.env, ORBIT_PORT: String(PORT), ORBIT_DEMO: "1", PYTHONIOENCODING: "utf-8"}, stdio: "ignore"});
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

// the page clock, owned by the recorder (same as record-demo.mjs)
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

// film overlay on <html> (outside the camera, which transforms <body>): cursor dot + full-frame card
const OVERLAY = `(() => { if (window.__rec) return; const mk = () => {
  const st = document.createElement("style"); st.textContent = \`
  html{background:#0b0c0b!important;overflow:hidden!important}
  body{transform-origin:0 0!important;will-change:transform}
  #__rc{position:fixed;left:0;top:0;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;z-index:2147483647;pointer-events:none;opacity:0;
    background:radial-gradient(circle,rgba(255,255,255,.95) 0 4px,rgba(255,255,255,.35) 5.5px,rgba(255,255,255,0) 11px)}
  #__rc.dn{background:radial-gradient(circle,rgba(127,238,100,1) 0 4px,rgba(127,238,100,.45) 6px,rgba(127,238,100,0) 11px)}
  #__card{position:fixed;inset:0;z-index:2147483646;background:#0b0c0b;display:none;align-items:center;justify-content:center;pointer-events:none;
    color:#e8ebe6;font-family:Geist,system-ui,sans-serif;text-align:center}
  #__card .in{display:flex;flex-direction:column;align-items:center;gap:26px}
  #__card .lb{font:400 20px/1 "DM Mono",ui-monospace,monospace;letter-spacing:.14em;text-transform:uppercase;color:#7d827a}
  #__card .hd{font-weight:500;font-size:84px;line-height:1.05;letter-spacing:-2.6px;white-space:nowrap}
  #__card .hd span{display:inline-block;margin:0 .13em}
  #__card em{font-style:normal;color:#7fee64}
  #__card .logo{font-weight:500;font-size:150px;letter-spacing:-6px;line-height:1;display:flex;align-items:center;gap:34px}
  #__card .logo i{width:34px;height:34px;border-radius:50%;background:#7fee64;box-shadow:0 0 60px rgba(127,238,100,.5)}
  #__card .tl{font-size:48px;letter-spacing:-1px;color:#e8ebe6}
  #__card .mono{font:400 26px/1 "DM Mono",ui-monospace,monospace;letter-spacing:.06em;color:#9da29a}
  #__card .tiny{position:absolute;bottom:44px;left:0;right:0;font:400 16px/1 "DM Mono",ui-monospace,monospace;letter-spacing:.04em;color:#5d615b}\`;
  document.head.append(st);
  for (const id of ["__card", "__rc"]) document.documentElement.append(Object.assign(document.createElement("div"), {id}));
  window.__rec = s => { const c = document.getElementById("__rc"), cd = document.getElementById("__card");
    document.body.style.transform = s.cam; c.style.transform = \`translate(\${s.x}px,\${s.y}px)\`; c.style.opacity = s.cur; c.classList.toggle("dn", !!s.down);
    if (s.card !== cd.dataset.k) { cd.dataset.k = s.card; cd.innerHTML = s.card ? '<div class="in">' + s.card + '</div>' : ""; cd.style.display = s.card ? "flex" : "none"; }
    if (s.card) cd.querySelectorAll("[data-d]").forEach(e => { const k = Math.min(1, Math.max(0, (s.ck - +e.dataset.d) / .28)), q = 1 - (1 - k) ** 3;
      e.style.opacity = q; e.style.transform = e.classList.contains("tiny") ? "none" : \`translateY(\${(1 - q) * 30}px) scale(\${1 + .025 * s.ck / 1.2})\`; }); }; };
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
  const loaded = once("Page.loadEventFired", sessionId);
  await s("Page.navigate", {url}); await loaded;
  for (let i = 0; i < 75; i++) { await s("Runtime.evaluate", {expression: "window.__tick && __tick(33.3)", awaitPromise: true}); await sleep(33); }
  return tab;
}
const evalIn = async (tab, expr) => { const r = await tab.s("Runtime.evaluate", {expression: expr, returnByValue: true, awaitPromise: true});
  if (r.exceptionDetails) throw new Error(expr.slice(0, 80) + ": " + (r.exceptionDetails.exception?.description || r.exceptionDetails.text)); return r.result.value; };

// ---------- camera: punch-in on <body>. A shot = a focal point (CSS px) + scale, tweened over time ----------
let cam = {x: W / 2, y: H / 2, s: 1}, camPath = null;  // {f0, n, a, b, e}
const camCss = c => { const s = c.s, x = clamp(c.x, W / 2 / s, W - W / 2 / s), y = clamp(c.y, H / 2 / s, H - H / 2 / s);
  return `translate(${(W / 2 - s * x).toFixed(2)}px,${(H / 2 - s * y).toFixed(2)}px) scale(${s.toFixed(4)})`; };
const pan = (a, b, sec, e = k => k) => { cam = {...a}; camPath = {f0: frameNo, n: Math.max(1, Math.round(sec * FPS)), a, b, e}; };

// ---------- the frame loop: frames go to tools/.frames/<shot>/ ----------
let tab, shot = "", frameNo = 0, shotFrames = {}, cur = {x: W * .8, y: H * .8, down: false, o: 0}, card = "", ck = 0;
async function frame(vms = 1000 / FPS) {
  if (camPath) { const k = clamp((frameNo - camPath.f0) / camPath.n, 0, 1), e = camPath.e(k), {a, b} = camPath;
    cam = {x: lerp(a.x, b.x, e), y: lerp(a.y, b.y, e), s: lerp(a.s, b.s, e)}; }
  await tab.s("Runtime.evaluate", {awaitPromise: true,
    expression: `window.__rec && __rec(${JSON.stringify({cam: camCss(cam), x: cur.x, y: cur.y, cur: cur.o, down: cur.down, card, ck})}); __tick(${vms})`});
  const {data} = await tab.s("Page.captureScreenshot", {format: "jpeg", quality: 92, optimizeForSpeed: true});
  const n = shotFrames[shot] = (shotFrames[shot] || 0) + 1;
  fs.writeFileSync(path.join(FRAMES, shot, `f${String(n).padStart(5, "0")}.jpg`), Buffer.from(data, "base64"));
  frameNo++; if (frameNo % 60 === 0) process.stdout.write(` ${(frameNo / FPS).toFixed(0)}s`);
}
const begin = name => { shot = name; fs.mkdirSync(path.join(FRAMES, name), {recursive: true}); process.stdout.write(`\n[${name}]`); };
const hold = async (sec, vms) => { for (let i = 0, n = Math.round(sec * FPS); i < n; i++) await frame(vms); };
const mouse = (type, extra = {}) => tab.s("Input.dispatchMouseEvent", {type, x: cur.x, y: cur.y, button: "none", ...extra});
async function moveTo(target, sec) {  // target: {x,y} or an async function (the camera drifts, so re-measure each frame)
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
async function type(text, framesPerChar = 1) { for (const ch of text) { await tab.s("Input.insertText", {text: ch}); for (let i = 0; i < framesPerChar; i++) await frame(); } }
const rect = sel => evalIn(tab, `(() => { const e = [...document.querySelectorAll(${JSON.stringify(sel)})].find(e => e.getClientRects().length); if (!e) return null;
  const b = e.getBoundingClientRect(); return {x: b.left + b.width / 2, y: b.top + b.height / 2, l: b.left, t: b.top, w: b.width, h: b.height}; })()`);
const at = sel => async () => { const r = await rect(sel); if (!r) throw new Error("not on screen: " + sel); return r; };
// layout box in CSS px of the untransformed page (for aiming the camera)
const layout = sel => evalIn(tab, `(() => { const b = document.body.style.transform; document.body.style.transform = "none";
  const e = [...document.querySelectorAll(${JSON.stringify(sel)})].find(e => e.getClientRects().length), r = e && e.getBoundingClientRect();
  document.body.style.transform = b; return r && {x: r.left + r.width / 2, y: r.top + r.height / 2, l: r.left, t: r.top, w: r.width, h: r.height}; })()`);
async function use(t) { tab = t; await send("Target.activateTarget", {targetId: t.targetId}); }

// title cards: words rise in, staggered; hard cut in and out. html: words wrapped in <span data-d="delay">
const words = (text, green, d0 = 0) => text.split(" ").map((w, i) => `<span data-d="${(d0 + i * .06).toFixed(2)}">${w === green ? `<em>${w}</em>` : w}</span>`).join("");
async function titleCard(label, text, green, sec = 1.1) {
  card = `<div class="lb" data-d="0">${label}</div><div class="hd">${words(text, green, .05)}</div>`;
  for (let i = 0, n = Math.round(sec * FPS); i < n; i++) { ck = i / FPS; await frame(); }
  card = "";
}

// ---------- 0. wait until a demo chat is asking a question (the reply box needs a question, not an approval) ----------
const t0 = Date.now();
const asking = async () => (await (await fetch(BASE + "/api/state")).json()).sessions.find(s => s.group === "waiting" && s.ask === "question");
let q = await asking();
if (!q) { process.stdout.write("waiting for a demo chat to ask a question (demo statuses drift every 75s)…"); for (let i = 0; i < 400 && !(q = await asking()); i++) await sleep(500); }
if (!q) throw new Error("no demo chat asked a question in 200s");
const [REPLY, DOING] = /round tax/i.test(q.lastSaid) ? ["Yes, round tax on the total too", "Editing cart.ts"]
  : /draft them/i.test(q.lastSaid) ? ["Yes, draft them from the docstrings", "Editing openapi.yaml"] : ["Yes, go ahead", "Working"];

// ---------- 3. Home: punched in on the waiting chat; reply; it flips to working ----------
const home = await openTab(`${BASE}/?nointro`);
await use(home);
// freeze the page's own polling so a demo status drift can't swap the cards mid-shot; the reply's server round trip still happens
await evalIn(home, `refresh = async () => render(); 1`);

// ---------- 2. Ask → task → agent: a Slack ask lands in Now, "Start a chat" hands it to an agent ----------
// film-only: demo mode has no Slack, so the ask is injected; demo only pretend-opens a chat, so the new chat is injected too
const ASK = {id: "film-ask", title: "Find out why the API keys fail on staging", lane: "now", area: "work", project: "name:atlas-api",
  created: Date.now(), source: "slack", kind: "ask", who: "Priya", channel: "backend"};
await evalIn(home, `S.tasks.unshift(${JSON.stringify(ASK)}); render(); 1`);
await evalIn(home, `__tick(200)`);
const ask0 = await layout(`[data-tid="film-ask"]`);
if (!ask0) throw new Error("ask: task row not on screen");
begin("ask");
const AS = 1.9, ax = ask0.x, ay = ask0.t + 120;
pan({x: ax, y: ay, s: AS}, {x: ax + 10, y: ay + 30, s: AS * 1.04}, 5.2);
cur = {x: W * .85, y: H * .85, down: false, o: 1};
await hold(.6);
await moveTo(at(`[data-tid="film-ask"] .row .t`), .55); await click();
await hold(.6);  // the row opens: "Asked by Priya in #backend" + Start a chat
await moveTo(at(`[data-newchat="film-ask"]`), .5); await click();
await hold(.15);
await evalIn(home, `(() => { document.getElementById("toast-root").replaceChildren();
  const base = S.sessions.find(s => s.project === "name:atlas-api") || S.sessions[0], now = Date.now();
  S.sessions.unshift({...base, id: "film-new", title: ${JSON.stringify(ASK.title)}, group: "working", status: "working", ask: null, live: true,
    doing: "Reading .env.staging", step: {n: 1, of: 4, text: "Reading .env.staging"}, last: now, lastAt: now, created: now, lastSaid: "", lastFull: "", sentNote: null, dirty: 0});
  const t = S.tasks.find(t => t.id === "film-ask"); t.sessionId = "film-new"; render(); return 1; })()`);
// swing right so the new chat (now in Running, "Reading .env.staging") sits next to the task it came from
const nc = await layout(`[data-card="film-new"]`);
if (nc) pan(cam, {x: (ask0.l + nc.l + nc.w) / 2, y: (ask0.t + nc.t) / 2 + 60, s: 1.55}, .8, ease);
await moveTo({x: W - 40, y: cur.y + 60}, .5); cur.o = 0;
await hold(1.9);
const sid = await evalIn(home, `(S.sessions.find(s => s.group === "waiting" && s.ask === "question") || {}).id`);
if (!sid) throw new Error("home: no waiting question chat");
// the card's number = the "Running N" count Home itself shows in the next shot
const live = await evalIn(home, `+([...document.querySelectorAll("#view .sec")].find(e => e.textContent.startsWith("Running"))?.querySelector(".c")?.textContent.match(/\\d+/)?.[0] || 0)`);
const card0 = await layout(`[data-card="${sid}"]`);
console.log("home:", {sid, live, reply: REPLY});
begin("home");
// the Running column at 1.85×: card titles ~30px tall in the 1080p frame
const HS = 2.0, hx = card0.x, hy = card0.t + 130;
pan({x: hx, y: hy, s: HS}, {x: hx + 16, y: hy + 36, s: HS * 1.04}, 5.7);
cur = {x: W * .82, y: H * .9, down: false, o: 1};
await hold(.35);
await moveTo(at(`[data-card="${sid}"] .t`), .55); await click();
await hold(.45);  // accordion opens
await moveTo(at(`[data-reply="${sid}"]`), .4); await click();
await type(REPLY, 1);
await hold(.2); await key("Enter", "Enter", 13);
await hold(.35);
// demo mode only pretend-sends; show what a real send looks like a moment later: the chat goes back to work
await evalIn(home, `(() => { const s = S.sessions.find(x => x.id === ${JSON.stringify(sid)});
  Object.assign(s, {group: "working", ask: null, status: "working", doing: ${JSON.stringify(DOING)}, step: {n: 3, of: 5, text: ${JSON.stringify(DOING)}},
    sentNote: {text: ${JSON.stringify(REPLY)}, at: Date.now()}}); setOpen(null); render(); document.getElementById("toast-root").replaceChildren(); })()`);
await moveTo({x: W - 40, y: cur.y + 40}, .5); cur.o = 0;
await hold(1.8);

// ---------- 1 + 7. Space: ignition + pull back; later a planet, its moons, a comet, the panel ----------
const space = await openTab(`${BASE}/?space`);
await use(space);
// film-only: brighter, contrastier sky; bigger name tags and panel text so they read at 1080p; the panel slides in
await evalIn(space, `(() => { const st = document.createElement("style"); st.textContent = \`
  #c{filter:brightness(1.2) contrast(1.08)}
  .tag{font-size:19px!important;line-height:26px!important;padding:4px 10px!important} .tag i{font-size:16px!important;line-height:26px!important}
  #panel{font-size:20px;line-height:32px;width:560px!important;padding:44px 36px} #panel h2{font-size:34px;line-height:42px} #panel h3{font-size:17px;line-height:24px}
  #panel:not([hidden]){animation:__slide .55s cubic-bezier(.2,.8,.2,1) both} @keyframes __slide{from{transform:translateX(100%)}}
  #back,#hint,#legend,#demotag{display:none!important}\`; document.head.append(st);
  NB = 1; COLS[BODY] = "#7fee64"; tod = () => { NB = 1; COLS[BODY] = "#7fee64"; };
  const p0 = put; put = (x, y, ch, c, a) => p0(x, y, ch, c, Math.min(1, a * 1.8 + .04));  // exposure: every glyph ~1.8× more opaque, colours untouched
  return 1; })()`);
const ps = await evalIn(space, `order.map(p => ({key: p.key, name: p.p.name, moons: p.moons.length}))`);
if (ps.length < 3) throw new Error("space view: no planets");
const target = ps.find(p => p.key === "name:pixel-shop") || [...ps].sort((a, b) => b.moons - a.moons)[0];
console.log("space:", target.name);

begin("ignite");
// black → a white-hot point → beams → the ring, all inside a clip circle that opens from the core; the camera pulls back from 2.6× to the whole system
await evalIn(space, `theta = -.5; beat = .82; 1`);  // the next beat (ring wave + flare) fires ~0.6s in, as the beams open
const clip = r => evalIn(space, `document.getElementById("c").style.clipPath = "circle(${r.toFixed(1)}px at 50% 50%)"; document.getElementById("tags").style.opacity = ${clamp((r - 700) / 500, 0, 1).toFixed(2)}; 1`);
pan({x: W / 2, y: H / 2, s: 2.6}, {x: W / 2, y: H / 2, s: 1.12}, 3.3, k => k < .3 ? 0 : ease((k - .3) / .7));
// 0–0.2s black · the point · beams reach out by ~1.2s · ring wave · full sky by ~2.2s
for (let i = 0, n = 102; i < n; i++) { const t = i / FPS; await clip(t < .2 ? 0 : 8 + 1500 * clamp((t - .2) / 2, 0, 1) ** 2.2); await frame(); }
await clip(3000);

// comet: a finished task flies across, once, while we watch (film-only speed-up)
await evalIn(space, `(() => { const c = [...comets.values()].find(c => c.project === ${JSON.stringify(target.key)}) || [...comets.values()][0]; if (!c) return 0;
  Object.assign(c, {x0: -.05, y0: .18, x1: 1.05, y1: .62, cx: .5, cy: .12, flight: 7, period: 1e6, t0: T - .4, tl: 34}); return 1; })()`);
begin("space");
pan({x: W / 2, y: H / 2, s: 1.12}, {x: W * .48, y: H * .47, s: 1.2}, 2.2);
await hold(2.2);
await evalIn(space, `setFocus({kind: "planet", key: ${JSON.stringify(target.key)}}); 1`);
// the focused planet eases to x ≈ (W − panel) × .45; end on planet + panel at ~1.45×
pan(cam, {x: W - 680, y: H / 2, s: 1.36}, 1.2, ease);
await hold(1.2);
pan(cam, {x: W - 660, y: H / 2 - 10, s: 1.41}, 3.4, k => k);
await hold(3.4);

// ---------- 2 / 4 / 6 / 8: cards + end card, on a blank page with the fonts ----------
const cards = await openTab("data:text/html;charset=utf-8," + encodeURIComponent(`<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500&family=DM+Mono:wght@400&display=block" rel="stylesheet">
<style>html,body{margin:0;height:100%;background:#0b0c0b;font-family:Geist}</style></head><body><span style="font-family:'DM Mono'">.</span></body></html>`));
await sleep(1500);
await use(cards); cur.o = 0; camPath = null; cam = {x: W / 2, y: H / 2, s: 1};
begin("card1"); await titleCard("Slack · Teams · Telegram", "Every ask, a task.", "task.", 1.2);
begin("card2"); await titleCard("&nbsp;", "Every task, an agent.", "agent.", 1.2);
begin("card3"); await titleCard("&nbsp;", "Which one needs you?", "you?", 1.1);
begin("card4"); await titleCard("Space", "See all of it.", "all", 1.0);
begin("end");
card = `<div class="logo" data-d="0"><i></i>orbit</div><div class="tl" data-d=".12">Every ask, a task. Every task, an agent.</div>
  <div class="mono" data-d=".24">free · open source · macOS &amp; Windows</div><div class="tiny" data-d=".4">Not affiliated with Anthropic</div>`;
for (let i = 0, n = Math.round(3.2 * FPS); i < n; i++) { ck = Math.min(1.2, i / FPS); await frame(); }

// ---------- stitch in film order ----------
const ORDER = ["ignite", "card1", "card2", "ask", "card3", "home", "card4", "space", "end"];
const SEQ = path.join(FRAMES, "film"); fs.mkdirSync(SEQ);
let k = 0; const starts = {};
for (const s of ORDER) { starts[s] = (k / FPS).toFixed(1); for (let i = 1; i <= shotFrames[s]; i++) fs.copyFileSync(path.join(FRAMES, s, `f${String(i).padStart(5, "0")}.jpg`), path.join(SEQ, `f${String(++k).padStart(5, "0")}.jpg`)); }
console.log(`\n${k} frames (${(k / FPS).toFixed(1)}s film) in ${((Date.now() - t0) / 1000).toFixed(0)}s; shots start at`, starts);
cleanup();

// ---------- encode ----------
const out = path.join(ROOT, "docs/orbit-launch.mp4"), gif = path.join(ROOT, "docs/orbit-launch.gif");
const ff = args => execFileSync(FFMPEG, ["-hide_banner", "-loglevel", "error", "-y", ...args], {stdio: "inherit"});
ff(["-framerate", String(FPS), "-i", path.join(SEQ, "f%05d.jpg"), "-vf", `scale=${W}:${H}:flags=lanczos:out_range=tv,format=yuv420p`, "-color_range", "tv",
  "-c:v", "libx264", "-preset", "slow", "-crf", process.env.CRF || "25", "-tune", "animation", "-movflags", "+faststart", "-r", String(FPS), out]);
// gif: the hook (ignition → cards → ask becomes a chat), first ~10s
const GT = process.env.GIF_T || "9.5";
ff(["-t", GT, "-i", out, "-filter_complex",
  "fps=10,scale=960:540:flags=lanczos,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle", gif]);
const mb = f => (fs.statSync(f).size / 1048576).toFixed(2) + "MB";
console.log(`mp4 ${mb(out)}  gif ${mb(gif)}`);
if (!process.env.KEEP_FRAMES) fs.rmSync(FRAMES, {recursive: true, force: true});
fs.rmSync(PROFILE, {recursive: true, force: true});
process.exit(0);
