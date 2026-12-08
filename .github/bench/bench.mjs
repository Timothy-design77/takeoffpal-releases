#!/usr/bin/env node
// T-709 bench: the same steps on an installed BEFORE build (the app in a browser) and an AFTER build (its own Qt
// WebEngine window), driven over the DevTools protocol with Estimator's journeys helpers. Synthetic fixtures only.
//
//   node bench.mjs run --estimator <checkout> --python <build python> --app <build app folder> --frontend <build frontend>
//       --engine browser|qt [--browser <chrome/msedge>] --out <dir> [--runs 5] [--work <dir>] [--drop-caches "<cmd>"]
//       [--max-load 2 | --max-cpu 40] [--max-wait 600]   or, interleaved B,A,B,A: --builds <json: [{label,python,app,frontend,engine,browser,out}]>
//   node bench.mjs sizes --download <installer> --installed <install folder> --out <dir>
//   node bench.mjs summary <dir>                      -> <dir>/summary.json (medians)
//   node bench.mjs table <before dir> <after dir> [<platform>]   -> markdown on stdout
//
// Each run: a COLD launch (new app data, new browser profile, OS file cache dropped when --drop-caches is given; the
// first screen a new user sees, the Beta Agreement, interactive), the agreement accepted and the synthetic 6-sheet
// project made; then a WARM launch of that app data on that project (the plan drawn and Add ready), sheet opens,
// 50 counts, 20 runs, zoom and pan frames, and the app's process tree memory throughout.
import {spawn, execFile, execSync} from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import {pathToFileURL} from 'node:url';

const argv = process.argv.slice(2), mode = argv[0];
const opt = (name, fallback) => { const i = argv.indexOf('--' + name); return i >= 0 ? argv[i + 1] : fallback; };
const sleep = ms => new Promise(r => setTimeout(r, ms));
const median = a => { const s = a.filter(v => typeof v === 'number').sort((x, y) => x - y); return s.length ? (s.length % 2 ? s[(s.length - 1) / 2] : (s[s.length / 2 - 1] + s[s.length / 2]) / 2) : null; };
const stats = ms => ({n: ms.length, ms, median: median(ms), min: Math.min(...ms), max: Math.max(...ms)});
const log = (...a) => console.log(new Date().toISOString().slice(11, 19), ...a);
const WIN = process.platform === 'win32';

// ---------------------------------------------------------------- machine load and process memory
async function load() {
  const ticks = () => os.cpus().reduce((t, c) => { for (const [k, v] of Object.entries(c.times)) t[k === 'idle' ? 'idle' : 'busy'] += v; return t; }, {idle: 0, busy: 0});
  const a = ticks(); await sleep(1000); const b = ticks();
  const busy = b.busy - a.busy, idle = b.idle - a.idle;
  return {cpu_percent: Math.round(100 * busy / (busy + idle)), free_ram_mb: Math.round(os.freemem() / 2 ** 20),
    ...(WIN ? {} : {loadavg: os.loadavg().map(v => Math.round(v * 100) / 100)})};
}

/** The lead's rule on a shared machine: before each launch wait until the machine is quiet (1-min load average under
 * --max-load, default 2; Windows: CPU under --max-cpu %, default 40), at most 10 minutes; the wait and the load are
 * recorded with the run. */
async function settled(cfg) {
  const t = Date.now();
  for (;;) {
    const now = await load();
    const busy = WIN ? now.cpu_percent >= cfg.maxCpu : now.loadavg[0] >= cfg.maxLoad;
    const waited_s = Math.round((Date.now() - t) / 1000);
    if (!busy || waited_s >= cfg.maxWait) return {...now, waited_s, ...(busy ? {gave_up_waiting: true} : {})};
    await sleep(10_000);
  }
}

function processes() {  // [{pid, ppid, mb, name}]
  return new Promise(resolve => {
    const done = (err, out, parse) => resolve(err ? [] : out.trim().split(/\r?\n/).map(parse).filter(Boolean));
    if (WIN) {
      execFile('powershell', ['-NoProfile', '-Command', 'Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId) $($_.ParentProcessId) $($_.WorkingSetSize) $($_.Name)" }'],
        {windowsHide: true, maxBuffer: 1 << 24}, (err, out) => done(err, out, line => { const [pid, ppid, ws, ...name] = line.trim().split(' '); return {pid: +pid, ppid: +ppid, mb: +ws / 2 ** 20, name: name.join(' ')}; }));
    } else {
      execFile('ps', [process.platform === 'darwin' ? '-axo' : '-eo', 'pid=,ppid=,rss=,comm='], {maxBuffer: 1 << 24},
        (err, out) => done(err, out, line => { const m = line.trim().match(/^(\d+)\s+(\d+)\s+(\d+)\s+(.*)$/); return m && {pid: +m[1], ppid: +m[2], mb: +m[3] / 1024, name: path.basename(m[4])}; }));
    }
  });
}

/** Samples the memory of every process under `roots()` (pids) every second until stop(). */
function memoryWatch(roots) {
  const samples = []; let stopped = false;
  const loop = (async () => {
    while (!stopped) {
      const rows = await processes(), mine = new Set(roots().filter(Boolean));
      for (let grew = true; grew;) { grew = false; for (const r of rows) if (!mine.has(r.pid) && mine.has(r.ppid)) { mine.add(r.pid); grew = true; } }
      const tree = rows.filter(r => mine.has(r.pid));
      if (tree.length) samples.push({t: Date.now(), mb: tree.reduce((s, r) => s + r.mb, 0), tree});
      await sleep(1000);
    }
  })();
  return {samples, mark: () => samples.length, async stop() { stopped = true; await loop; }};
}

function memorySummary(samples, steadyFrom) {
  if (!samples.length) return null;
  const peak = samples.reduce((a, b) => (b.mb > a.mb ? b : a));
  const steady = samples.slice(steadyFrom);
  const byName = {};
  for (const r of peak.tree) { const n = r.name.replace(/\.exe$/i, '') ; byName[n] = Math.round((byName[n] ?? 0) + r.mb); }
  return {peak_mb: Math.round(peak.mb), steady_mb: steady.length ? Math.round(median(steady.map(s => s.mb))) : null,
    samples: samples.length, steady_samples: steady.length, processes: peak.tree.length, by_process: byName};
}

// ---------------------------------------------------------------- launching
const freePort = () => new Promise(resolve => { const s = net.createServer(); s.listen(0, '127.0.0.1', () => { const {port} = s.address(); s.close(() => resolve(port)); }); });

function killTree(child) {
  if (!child || child.exitCode !== null) return;
  try { if (WIN) execFile('taskkill', ['/T', '/F', '/PID', String(child.pid)], {windowsHide: true}); else process.kill(-child.pid, 'SIGKILL'); } catch { /* gone */ }
}

async function pageTarget(port, origin) {
  try {
    const list = await (await fetch(`http://127.0.0.1:${port}/json/list`, {signal: AbortSignal.timeout(2000)})).json();
    return list.find(t => t.type === 'page' && t.url.startsWith(origin) && t.webSocketDebuggerUrl) ?? null;
  } catch { return null; }
}

/** A page-level CDP connection, wrapped in the journeys' Page (flat session: none). */
async function attach(J, wsUrl) {
  const ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = () => reject(new Error('CDP connect failed')); });
  let id = 0; const pending = new Map(), listeners = new Map();
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.reject(new Error(`${p.method}: ${m.error.message}`)) : p.resolve(m.result); return; }
    for (const l of listeners.get(m.method) ?? []) l(m.params);
  };
  const cdp = {send: (method, params = {}) => new Promise((resolve, reject) => { const i = ++id; pending.set(i, {resolve, reject, method}); ws.send(JSON.stringify({id: i, method, params})); }),
    on: (method, l) => listeners.set(method, [...(listeners.get(method) ?? []), l])};
  const page = new J.Page({cdp, trace: []}, undefined);
  cdp.on('Runtime.exceptionThrown', p => page.errors.push((p.exceptionDetails.exception?.description ?? p.exceptionDetails.text ?? '').slice(0, 500)));
  await page.send('Runtime.enable');
  page.close = () => ws.close();
  return page;
}

/** One launch of the build: the backend (serve_bench.py), then the engine (BEFORE: the browser the app would open;
 * AFTER: the app's own window), then the page ready. Times are from the spawn. */
async function launch(J, cfg, {appData, project, ready, watch = false}) {
  const work = path.join(cfg.work, 'launch-' + Date.now());
  fs.mkdirSync(work, {recursive: true});
  const sessionFile = path.join(work, 'session.json'), port = await freePort();
  const args = [path.join(import.meta.dirname, 'serve_bench.py'), cfg.estimator, cfg.app,
    '--local-app-data', appData, '--log-dir', path.join(work, 'log'), '--readers', 'none', '--',
    ...(cfg.engine === 'browser' ? ['--no-browser'] : []), '--port', '0', '--frontend', cfg.frontend,
    '--session-file', sessionFile, '--actor', 'bench', ...(project ? ['--project', project] : ['--new-window'])];
  const env = {...process.env, PYTHONDONTWRITEBYTECODE: '1', PYTHONUTF8: '1', BROWSER: WIN ? 'none' : 'false',
    ...(cfg.engine === 'qt' ? {QTWEBENGINE_REMOTE_DEBUGGING: `127.0.0.1:${port}`} : {})};
  const t0 = Date.now();
  const out = fs.openSync(path.join(work, 'backend.log'), 'w');
  const backend = spawn(cfg.python, args, {stdio: ['ignore', out, out], env, windowsHide: true, detached: !WIN});
  const run = {backend, browser: null, work};
  if (watch) run.mem = memoryWatch(() => [backend.pid, run.browser?.pid]);  // the whole process tree, from the spawn
  const until = async (what, fn, ms = 300_000) => {
    const end = Date.now() + ms;
    for (;;) { const v = await fn(); if (v) return v; if (backend.exitCode !== null) throw new Error(`backend exited ${backend.exitCode} waiting for ${what}; see ${work}`);
      if (Date.now() > end) throw new Error(`timed out waiting for ${what}`); await sleep(20); }
  };
  try {
    await until('the session file', () => fs.existsSync(sessionFile) && fs.statSync(sessionFile).size > 0);
    const tServer = Date.now();
    const session = JSON.parse(fs.readFileSync(sessionFile, 'utf8'));
    run.api = J.client(session); run.origin = session.origin;
    if (cfg.engine === 'browser') {  // as the BEFORE app opens it (Windows: its new profile, app window, full screen)
      const profile = path.join(work, 'browser-profile');
      run.browser = spawn(cfg.browser, ['--user-data-dir=' + profile, '--no-first-run', '--no-default-browser-check',
        `--remote-debugging-port=${port}`, '--app=' + session.origin + '/#session=' + session.token, '--start-fullscreen'],
      {stdio: 'ignore', windowsHide: false, detached: !WIN});
    }
    const startup = until('the startup', async () => { try { const s = await run.api.call('/api/v1/startup'); return s.status !== 'opening' && s; } catch { return null; } });
    const target = until('the engine page (a DevTools page target: none means the engine has no remote debugging, e.g. WKWebView or WebView2 without it)', () => pageTarget(port, session.origin), 180_000);
    target.catch(() => {});  // awaited below; never an unhandled rejection while the backend starts
    const status = await startup; const tBackend = Date.now();
    if (status.status === 'failed') throw new Error('the project did not open: ' + JSON.stringify(status));
    const tgt = await target; const tEngine = Date.now();
    run.page = await attach(J, tgt.webSocketDebuggerUrl);
    await ready(run);
    const tPage = Date.now();
    run.startup = {total_ms: tPage - t0, backend_ms: tBackend - t0, engine_ms: tEngine - tServer, page_ms: tPage - Math.max(tEngine, tBackend),
      server_listening_ms: tServer - t0, engine_detail: {port, engine: cfg.engine}};
  } catch (error) {
    await run.mem?.stop(); killTree(backend); killTree(run.browser); throw error;
  }
  return run;
}

async function close(run) {
  try { run.page?.close(); } catch { /* closing anyway */ }
  try { await run.api.post('/api/v1/session/close', {}, {timeout: 5000}); } catch { /* closing anyway */ }
  for (let i = 0; i < 100 && run.backend.exitCode === null; i++) await sleep(100);
  killTree(run.backend); killTree(run.browser);
  await sleep(1500);
}

// ---------------------------------------------------------------- the measured steps
const consentReady = page => page.waitFor(() => !!document.querySelector('main.consent input[type=checkbox]'), {timeout: 300_000, what: 'the Beta Agreement', every: 10});

async function agree(page) {
  await page.waitFor(() => { const box = document.querySelector('main.consent input[type=checkbox]'); if (box && !box.checked) box.click(); return box?.checked; }, {timeout: 60_000, what: 'the agreement ticked'});
  await page.clickText(/^Agree and start/);
  await page.waitFor(() => !document.querySelector('main.consent'), {timeout: 60_000, what: 'the agreement closed'});
}

/** J41's gesture: wheel events every 8 ms for `ms` from the page itself (ctrl: zoom; none: pan), frames and long tasks. */
function gesture(page, {direction, zoom, ms = 900}) {
  return page.eval(async ([direction, zoom, ms]) => {
    const stage = document.querySelector('.viewport-stage'), box = stage.getBoundingClientRect();
    const rec = {frames: [], long: [], canvas: 0};
    let last = performance.now(), stop = false;
    const tick = now => { rec.frames.push([now, now - last]); last = now; if (!stop) requestAnimationFrame(tick); };
    requestAnimationFrame(tick);
    let observer = null;
    try { observer = new PerformanceObserver(list => { for (const e of list.getEntries()) rec.long.push([e.startTime, e.duration]); }); observer.observe({type: 'longtask'}); } catch {}
    const watch = new MutationObserver(() => { rec.canvas = performance.now(); });
    watch.observe(stage.querySelector('.sheet'), {childList: true, subtree: true, attributes: true, attributeFilter: ['width', 'height', 'src', 'style']});
    const begin = performance.now();
    await new Promise(resolve => { const timer = setInterval(() => {
      if (performance.now() - begin > ms) { clearInterval(timer); resolve(); return; }
      stage.dispatchEvent(new WheelEvent('wheel', {deltaY: direction * 4, deltaMode: 0, ctrlKey: zoom, clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, bubbles: true, cancelable: true}));
    }, 8); });
    const end = performance.now();
    rec.canvas = 0;
    await new Promise(resolve => setTimeout(resolve, 2500));
    stop = true; watch.disconnect(); observer?.disconnect();
    const during = rec.frames.filter(([at]) => at >= begin && at <= end + 50).map(([, v]) => v).sort((a, b) => a - b);
    const pick = q => during.length ? Math.round(during[Math.min(during.length - 1, Math.floor(q * during.length))] * 10) / 10 : null;
    const long = rec.long.filter(([at]) => at >= begin - 10 && at <= end + 2500);
    return {frames: during.length, p50: pick(.5), p95: pick(.95), max: pick(1), over33: during.filter(v => v > 33.4).length,
      longTasks: long.length, longMs: Math.round(long.reduce((s, [, v]) => s + v, 0)),
      sharpAfter: rec.canvas ? Math.round(rec.canvas - end) : null, gestureMs: Math.round(end - begin)};
  }, [direction, zoom, ms]);
}

async function frames(page) {
  const fit = async () => { await page.clickOn('button[aria-label="Fit sheet"]'); await sleep(1500); };
  await fit(); await gesture(page, {direction: -1, zoom: true, ms: 300}); await gesture(page, {direction: 1, zoom: true, ms: 300});  // warm-up
  await fit();
  const zoomIn = await gesture(page, {direction: -1, zoom: true}), zoomOut = await gesture(page, {direction: 1, zoom: true});
  await fit();
  const panDown = await gesture(page, {direction: 1, zoom: false}), panUp = await gesture(page, {direction: -1, zoom: false});
  return {zoomIn, zoomOut, panDown, panUp};
}

const drawn = () => document.querySelectorAll('.viewport-stage [data-entity], .viewport-stage [data-route]').length;
const saving = () => !!document.querySelector('.parts-armed [aria-label="Saving"]');

/** Click (or run `act`) and time until one more mark or run is drawn and nothing is saving. */
async function timed(page, act) {
  const before = await page.eval(drawn);
  const t = Date.now();
  await act();
  await page.waitFor(`(${drawn})() > ${before} && !(${saving})()`, {timeout: 30_000, what: 'the item drawn and saved', every: 5});
  return Date.now() - t;
}

async function takeoff(J, page, cfg) {
  const sheet = J.plan(page), search = J.parts(page), shell = J.app(page, null);
  await page.clickOn('button[aria-label="Fit sheet"]'); await sleep(1000);
  await search.pick(cfg.count.query, cfg.count);
  const counts = [];
  for (let i = 0; i < 50; i++) {
    const at = [400 + 180 * (i % 10), 300 + 200 * Math.floor(i / 10)];
    await sheet.hover(at);
    counts.push(await timed(page, () => sheet.clickAt(at)));
  }
  await page.key('Escape');
  await shell.tool('select');
  await search.pick(cfg.run.query, cfg.run);
  await search.perFoot();
  const runs = [];
  for (let i = 0; i < 20; i++) {
    const y = 1250 + 15 * i, a = [300 + 40 * (i % 5), y], b = [300 + 40 * (i % 5) + 20 * J.PT_PER_FT, y];
    for (const p of [a, b]) { await sheet.hover(p); await sheet.clickAt(p); }
    runs.push(await timed(page, () => page.key('Enter')));
  }
  await page.key('Escape');
  return {counts: {part: cfg.count.name, ...stats(counts)}, runs: {part: cfg.run.name, points: 2, ...stats(runs)}};
}

async function sheetOpens(J, page) {
  const shell = J.app(page, null), ms = [];
  for (let i = 0; i < 5; i++) { const t = Date.now(); await shell.sheet(1); await J.app(page, null).ready({timeout: 60_000}); ms.push(Date.now() - t); }
  for (let i = 0; i < 5; i++) await shell.sheet(-1);
  await J.app(page, null).ready({timeout: 60_000});
  return stats(ms);
}

// ---------------------------------------------------------------- one run
async function oneRun(J, cfg, n) {
  const appData = path.join(cfg.work, `appdata-${n}`), data = path.join(cfg.work, `project-${n}`);
  fs.rmSync(appData, {recursive: true, force: true}); fs.rmSync(data, {recursive: true, force: true});
  // COLD
  if (cfg.dropCaches) execSync(cfg.dropCaches, {stdio: 'inherit'});
  const coldLoad = await settled(cfg);
  let run = await launch(J, cfg, {appData, project: null, ready: r => consentReady(r.page)});
  const cold = {label: `${n}-cold`, cold: true, engine: cfg.engine, build: cfg.label, started: new Date(Date.now() - run.startup.total_ms).toISOString(),
    load: coldLoad, startup: run.startup};
  await agree(run.page);
  const t = Date.now();
  const job = await J.createProject(run.api, data, {name: 'Bench synthetic set', pdf: J.longSetPdf(6), filename: 'bench-set.pdf', calibrate: [0, 1, 2, 3, 4, 5]});
  cold.openPlan = {import_ms: Date.now() - t, sheets: 6};
  await close(run);
  cold.load_end = await load();
  fs.writeFileSync(path.join(cfg.out, `run-${n}-cold.json`), JSON.stringify(cold, null, 1));
  log(`${cfg.label} run ${n} cold`, JSON.stringify(cold.startup));
  // WARM
  const warmLoad = await settled(cfg);
  run = await launch(J, cfg, {appData, project: job.projectPath, watch: true, ready: r => J.app(r.page, null).ready({timeout: 300_000})});
  const mem = run.mem;
  const warm = {label: `${n}-warm`, cold: false, engine: cfg.engine, build: cfg.label, started: new Date(Date.now() - run.startup.total_ms).toISOString(), load: warmLoad, startup: run.startup};
  try {
    warm.viewport = await run.page.eval(() => ({width: innerWidth, height: innerHeight, dpr: devicePixelRatio, ua: navigator.userAgent}));
    warm.openPlan = await sheetOpens(J, run.page);
    warm.takeoff = await takeoff(J, run.page, cfg);
    warm.frames = await frames(run.page);
    await sleep(3000);
    const from = mem.mark(); await sleep(10_000);
    await mem.stop();
    warm.memory = memorySummary(mem.samples, from);
    warm.errors = {page_errors: run.page.errors.slice(0, 20)};
  } catch (error) {
    warm.failed = String(error?.stack ?? error);
    await mem?.stop();
  }
  await close(run);
  warm.load_end = await load();
  fs.writeFileSync(path.join(cfg.out, `run-${n}-warm.json`), JSON.stringify(warm, null, 1));
  log(`${cfg.label} run ${n} warm`, JSON.stringify(warm.startup), warm.failed ? 'FAILED ' + warm.failed.split('\n')[0] : '');
}

// ---------------------------------------------------------------- summary and table
function read(dir) {
  return fs.readdirSync(dir).filter(f => /^run-\d+-(cold|warm)\.json$/.test(f)).map(f => JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8')));
}

const MEASURES = [
  ['cold startup, total ms', r => r.cold && r.startup?.total_ms],
  ['cold startup, backend ready ms', r => r.cold && r.startup?.backend_ms],
  ['cold startup, engine up ms', r => r.cold && r.startup?.engine_ms],
  ['cold startup, page ready ms', r => r.cold && r.startup?.page_ms],
  ['warm startup, total ms', r => !r.cold && !r.failed && r.startup?.total_ms],
  ['warm startup, backend ready ms', r => !r.cold && !r.failed && r.startup?.backend_ms],
  ['warm startup, engine up ms', r => !r.cold && !r.failed && r.startup?.engine_ms],
  ['warm startup, page ready ms', r => !r.cold && !r.failed && r.startup?.page_ms],
  ['plan import (6-sheet PDF) ms', r => r.cold && r.openPlan?.import_ms],
  ['sheet open ms (median of 5)', r => r.openPlan?.median],
  ['count placed ms (median of 50)', r => r.takeoff?.counts.median],
  ['run drawn ms (median of 20)', r => r.takeoff?.runs.median],
  ...['zoomIn', 'zoomOut', 'panDown', 'panUp'].flatMap(g => [
    [`${g} frame p50 ms`, r => r.frames?.[g].p50], [`${g} frame p95 ms`, r => r.frames?.[g].p95],
    [`${g} frame max ms`, r => r.frames?.[g].max], [`${g} frames over 33 ms`, r => r.frames?.[g].over33],
    [`${g} long tasks`, r => r.frames?.[g].longTasks]]),
  ['memory peak MB (process tree)', r => r.memory?.peak_mb],
  ['memory steady MB (process tree)', r => r.memory?.steady_mb],
];

function summary(dir) {
  const runs = read(dir);
  const sizes = fs.existsSync(path.join(dir, 'sizes.json')) ? JSON.parse(fs.readFileSync(path.join(dir, 'sizes.json'), 'utf8')) : {};
  const value = {dir: path.basename(dir), runs: runs.filter(r => r.cold).length, warm_ok: runs.filter(r => !r.cold && !r.failed).length,
    medians: Object.fromEntries(MEASURES.map(([name, get]) => [name, median(runs.map(get))])),
    download_mb: sizes.download_mb ?? null, installed_mb: sizes.installed_mb ?? null};
  fs.writeFileSync(path.join(dir, 'summary.json'), JSON.stringify(value, null, 1));
  return value;
}

function table(before, after, platform = '') {
  const b = summary(before), a = after && fs.existsSync(after) ? summary(after) : null;
  const rows = [...MEASURES.map(([name]) => [name, b.medians[name], a?.medians[name]]),
    ['download MB', b.download_mb, a?.download_mb], ['installed MB', b.installed_mb, a?.installed_mb]];
  const fmt = v => (v === null || v === undefined ? '-' : String(Math.round(v * 10) / 10));
  const change = (x, y) => (typeof x === 'number' && typeof y === 'number' && x ? `${y >= x ? '+' : ''}${Math.round(100 * (y - x) / x)}%` : '-');
  return [`### ${platform} (medians; before ${b.runs} runs, after ${a?.runs ?? 0} runs)`, '', '| Measure | Before | After | Change |', '|---|---|---|---|',
    ...rows.map(([n, x, y]) => `| ${n} | ${fmt(x)} | ${fmt(y)} | ${change(x, y)} |`), ''].join('\n');
}

function dirSize(dir) {
  let total = 0;
  for (const e of fs.readdirSync(dir, {withFileTypes: true})) {
    const p = path.join(dir, e.name);
    if (e.isSymbolicLink()) continue;
    total += e.isDirectory() ? dirSize(p) : fs.statSync(p).size;
  }
  return total;
}

// ---------------------------------------------------------------- main

if (mode === 'run') {
  const estimator = path.resolve(opt('estimator'));
  const imp = rel => import(pathToFileURL(path.join(estimator, 'journeys', rel)).href);
  const [{Page}, {client}, blank, {app}, {plan, parts}] = await Promise.all([imp('lib/browser.mjs'), imp('lib/api.mjs'),
    imp('fixtures/blank.mjs'), imp('pages/app.mjs'), imp('pages/plan.mjs')]);
  const J = {Page, client, createProject: blank.createProject, longSetPdf: blank.longSetPdf, PT_PER_FT: blank.PT_PER_FT, app, plan, parts};
  // One build from the flags, or several from --builds <json file> ([{label, python, app, frontend, engine, browser, out}]),
  // run interleaved (run 1 of each, then run 2 of each...) so the machine's load hits every build alike.
  const common = {estimator, work: path.resolve(opt('work', path.join(os.tmpdir(), 'takeoffpal-bench'))),
    runs: Number(opt('runs', 5)), dropCaches: opt('drop-caches'), maxLoad: Number(opt('max-load', 2)), maxCpu: Number(opt('max-cpu', 40)), maxWait: Number(opt('max-wait', 600)),
    count: JSON.parse(opt('count', '{"query":"duplex","tag":"plate-duplex-1g","name":"1-gang duplex receptacle plate, white"}')),
    run: JSON.parse(opt('run-part', '{"query":"12-2 MC","tag":"mc-12-2-run","name":"12/2 MC run, per 100 ft"}'))};
  const builds = opt('builds') ? JSON.parse(fs.readFileSync(opt('builds'), 'utf8'))
    : [{label: opt('label', ''), python: opt('python'), app: opt('app'), frontend: opt('frontend'), engine: opt('engine'), browser: opt('browser'), out: opt('out')}];
  const cfgs = builds.map(b => ({...common, ...b, app: path.resolve(b.app), frontend: path.resolve(b.frontend), out: path.resolve(b.out),
    work: path.join(common.work, b.label || 'build')}));
  for (const cfg of cfgs) {
    fs.mkdirSync(cfg.out, {recursive: true}); fs.mkdirSync(cfg.work, {recursive: true});
    fs.writeFileSync(path.join(cfg.out, 'machine.json'), JSON.stringify({platform: process.platform, release: os.release(), cpu: os.cpus()[0]?.model,
      cores: os.cpus().length, ram_mb: Math.round(os.totalmem() / 2 ** 20), node: process.version, engine: cfg.engine, browser: cfg.browser ?? null,
      label: cfg.label, interleaved_with: cfgs.map(c => c.label), started: new Date().toISOString(),
      gate: WIN ? `CPU under ${cfg.maxCpu}% before each launch (max ${cfg.maxWait} s wait)` : `1-min load average under ${cfg.maxLoad} before each launch (max ${cfg.maxWait} s wait)`,
      cold: cfg.dropCaches ? `new app data + new browser profile + OS file cache dropped (${cfg.dropCaches})` : 'new app data + new browser profile (OS file cache not dropped)'}, null, 1));
  }
  const first = Number(opt('first', 1));
  for (let n = first; n < first + common.runs; n++) {
    for (const cfg of cfgs) {
      try { await oneRun(J, cfg, n); } catch (error) { log(`${cfg.label} run ${n} FAILED`, error.stack); fs.writeFileSync(path.join(cfg.out, `run-${n}-failed.txt`), String(error.stack)); }
    }
  }
  for (const cfg of cfgs) console.log(cfg.label, JSON.stringify(summary(cfg.out).medians));
  process.exit(0);
} else if (mode === 'sizes') {
  const value = {download: opt('download'), download_mb: Math.round(fs.statSync(opt('download')).size / 2 ** 20 * 10) / 10,
    installed: opt('installed'), installed_mb: Math.round(dirSize(opt('installed')) / 2 ** 20 * 10) / 10};
  fs.mkdirSync(opt('out'), {recursive: true});
  fs.writeFileSync(path.join(opt('out'), 'sizes.json'), JSON.stringify(value, null, 1));
  console.log(value);
} else if (mode === 'summary') {
  console.log(JSON.stringify(summary(path.resolve(argv[1])), null, 1));
} else if (mode === 'table') {
  console.log(table(path.resolve(argv[1]), argv[2] && path.resolve(argv[2]), argv[3] ?? ''));
} else {
  console.error('usage: node bench.mjs run|sizes|summary|table ... (see the header)'); process.exit(2);
}
