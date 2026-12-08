#!/usr/bin/env node
/**
 * Clipper — real-browser end-to-end walk through the complete user flow (v1 + v2).
 *
 * Drives the system Google Chrome with Playwright against a REAL backend (FastAPI, FFmpeg, Whisper, Ollama) and a
 * running frontend. Nothing is mocked. Playwright is deliberately NOT a project dependency: install it in a throwaway
 * directory and point PLAYWRIGHT_DIR at it (no browser download is needed, the system Chrome is used):
 *
 *   mkdir -p /tmp/pw && (cd /tmp/pw && npm init -y >/dev/null && npm i playwright)
 *
 * The backend is spawned by this script (so the "backend down" scenario can stop and restart it) on BACKEND_PORT with
 * its own data dir; the frontend must already be running as a PRODUCTION build with NEXT_PUBLIC_API_URL pointing at
 * that port. Never use the default ports/data dir of a real installation (8000 / 3000 / <repo>/data):
 *
 *   cd frontend && NEXT_PUBLIC_API_URL=http://127.0.0.1:8950 npx next build && npx next start -p 3950
 *   export CLIPPER_FFMPEG_BIN=/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg
 *   "$CLIPPER_FFMPEG_BIN" -f lavfi -i "color=c=0xFF00FF:s=360x120,format=rgb24,drawbox=x=40:y=35:w=280:h=50:color=white:t=fill,\
 *       format=rgba,pad=400:160:20:20:color=black@0" -frames:v 1 assets/clipper-watermark.png      # real alpha
 *   "$CLIPPER_FFMPEG_BIN" -f lavfi -i "color=c=0x0EA5E9:s=1080x1920,drawbox=x=140:y=760:w=800:h=400:color=white:t=fill" \
 *       -frames:v 1 assets/clipper-intro.png
 *   PLAYWRIGHT_DIR=/tmp/pw node e2e/ui-flow.mjs --frontend http://127.0.0.1:3950 --backend-port 8950 \
 *       --data-dir <repo>/data/redesign-ui --out /tmp/ui-e2e --source-video tears_3min.mov --second-video bbb_1min.mov \
 *       --full-video ../test-media/tears_of_steel_720p.mov --assets-dir assets
 *
 * Re-runnable: every run creates its own projects/templates (names carry the time); `--only` reuses the ids saved in
 * <out>/state.json by earlier runs. A fresh data dir takes ~15 min (Whisper + Ollama on an M-series Mac).
 *
 * Options:
 *   --frontend URL        default http://127.0.0.1:3100
 *   --backend-port N      default 8100 (CORS for the frontend origin is set by this script, see BACKEND_ENV)
 *   --data-dir DIR        default <repo>/data/ui-e2e
 *   --out DIR             screenshots (<out>/shots) + state.json + report.json + downloaded MP4s (default ./ui-e2e-out)
 *   --source-video FILE   dialogue video for the main project (e.g. a 3-minute slice of Tears of Steel)
 *   --second-video FILE   short video for the cancel / retry project (e.g. 1 minute of Big Buck Bunny)
 *   --full-video FILE     long video for the source-range phase (the 12-minute Tears of Steel; 2 ranges are picked)
 *   --assets-dir DIR      clipper-watermark.png (400×160, magenta, real alpha) + clipper-intro.png (blue 9:16 card)
 *   --only a,b,c          run only these phases (state from previous runs is reused through state.json)
 *   --external-backend    don't spawn the backend (the "backend down" phase is then skipped)
 *   --headed              show the browser
 *
 * Phases (in order):
 *   v1: dashboard, import, processing, cancel_retry, results, source, editor (adapted to the v2 timeline),
 *       library, queue, settings, errors, youtube, mobile (desktop 1440×900, mobile 390×844)
 *   v2: branding    no old product name in visible text nor in the built HTML/JS/CSS; logo picker (4 variants)
 *                   persists in AppSettings, swaps navigation mark + favicon, survives reload and a fresh browser
 *       ranges      range switch off by default; storyboard thumbnails; 2 ranges on a local upload; only those
 *                   parts imported (source_ranges); cards show ORIGINAL-video timestamps
 *       templates   create a brand template (watermark PNG + intro image uploaded through the UI), apply it to
 *                   clips from the selection bar, live preview places the watermark like FFmpeg
 *       editor_v2   split / delete (ripple) / reorder / fragment / transition / hook edit-AI-remove-undo / zoom
 *                   at playhead + AI / undo-redo through autosaves / reload persistence / render preview (duration,
 *                   watermark pixels) / live ≈ rendered screenshots / export 1080×1920 = intro + segments (ffprobe)
 *       publish     generate (local LLM), edit + save, copy to clipboard, per-project job (keeps edited texts)
 *       storyboard  YouTube storyboard + chapters strip (or graceful state), Add range, switch off clears
 *       batch       3 URLs (2 valid YouTube + 1 unavailable) → error row, 2 projects queued, cancelled from /queue
 *   screens: capture each route in light mode and the editor in dark mode at both widths; check themes and overflow.
 * Exit code is non-zero when any check fails or any unexpected console error / failed request was observed.
 */
import { execFileSync, spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.resolve(HERE, "..", "..");

const { values: args } = parseArgs({
  options: {
    frontend: { type: "string", default: "http://127.0.0.1:3100" },
    "backend-port": { type: "string", default: "8100" },
    "data-dir": { type: "string", default: path.join(REPO, "data", "ui-e2e") },
    out: { type: "string", default: path.resolve("ui-e2e-out") },
    "source-video": { type: "string" },
    "second-video": { type: "string" },
    "full-video": { type: "string" },
    "assets-dir": { type: "string" },
    only: { type: "string" },
    "external-backend": { type: "boolean", default: false },
    headed: { type: "boolean", default: false },
  },
});

const FRONTEND = args.frontend.replace(/\/+$/, "");
const BACKEND_PORT = Number(args["backend-port"]);
const API = `http://127.0.0.1:${BACKEND_PORT}`;
const OUT = path.resolve(args.out);
const SHOTS = path.join(OUT, "shots");
mkdirSync(SHOTS, { recursive: true });
const STATE_FILE = path.join(OUT, "state.json");
const state = existsSync(STATE_FILE) ? JSON.parse(readFileSync(STATE_FILE, "utf8")) : {};
const saveState = () => writeFileSync(STATE_FILE, JSON.stringify(state, null, 2));

const PHASES = [
  "dashboard",
  "branding",
  "import",
  "processing",
  "cancel_retry",
  "results",
  "source",
  "editor",
  "ranges",
  "templates",
  "editor_v2",
  "publish",
  "storyboard",
  "batch",
  "library",
  "queue",
  "settings",
  "errors",
  "youtube",
  "mobile",
  "screens",
];
const only = args.only ? new Set(args.only.split(",").map((s) => s.trim())) : null;

// ---------------------------------------------------------------------------------------------- playwright
const pwDir = process.env.PLAYWRIGHT_DIR;
if (!pwDir) {
  console.error("Set PLAYWRIGHT_DIR to a directory where `npm i playwright` was run (see header).");
  process.exit(2);
}
const pwEntry = createRequire(path.join(path.resolve(pwDir), "noop.js")).resolve("playwright");
const pw = await import(pathToFileURL(pwEntry).href);
const chromium = pw.chromium ?? pw.default.chromium;

// ---------------------------------------------------------------------------------------------- reporting
const checks = [];
const problems = [];
let currentPhase = "setup";

function log(...a) {
  console.log(`[${new Date().toISOString().slice(11, 19)}] [${currentPhase}]`, ...a);
}
function check(ok, label, detail = "") {
  checks.push({ phase: currentPhase, ok: !!ok, label, detail: String(detail) });
  log(ok ? "PASS" : "FAIL", label, detail ? `— ${detail}` : "");
  return !!ok;
}

/** Network failures that are expected in a phase (e.g. requests while the backend is deliberately down). */
let expectedFailure = () => false;

function isBenignAbort(url, errorText) {
  // The browser aborts media range requests when a <video> seeks/pauses/unmounts, and React Query aborts
  // superseded requests through AbortSignal; neither is an error.
  if (errorText !== "net::ERR_ABORTED") return false;
  return true;
}

function instrument(page, label) {
  page.on("console", (m) => {
    const t = m.type();
    const text = m.text();
    if (t === "error" || (t === "warning" && /hydrat|did not match|Warning:/i.test(text))) {
      if (expectedFailure(`${text} ${m.location()?.url ?? ""}`)) return;
      problems.push({ phase: currentPhase, page: label, kind: `console.${t}`, text: text.slice(0, 500) });
      log("CONSOLE", t, text.slice(0, 300));
    }
  });
  page.on("pageerror", (e) => {
    problems.push({ phase: currentPhase, page: label, kind: "pageerror", text: String(e.message).slice(0, 500) });
    log("PAGEERROR", e.message);
  });
  page.on("requestfailed", (r) => {
    const err = r.failure()?.errorText ?? "";
    if (isBenignAbort(r.url(), err) || expectedFailure(r.url())) return;
    problems.push({ phase: currentPhase, page: label, kind: "requestfailed", text: `${r.method()} ${r.url()} ${err}` });
    log("REQFAILED", r.method(), r.url(), err);
  });
  page.on("response", (r) => {
    if (r.status() < 400 || expectedFailure(r.url(), r.status())) return;
    problems.push({ phase: currentPhase, page: label, kind: "http", text: `${r.status()} ${r.request().method()} ${r.url()}` });
    log("HTTP", r.status(), r.request().method(), r.url());
  });
}

async function shot(page, name, opts = {}) {
  const file = path.join(SHOTS, `${name}.png`);
  await page.waitForTimeout(350); // let enter animations (popovers, dialogs, toasts) settle
  await page.screenshot({ path: file, ...opts });
  log("screenshot", file);
  return file;
}

/** No element may overflow the viewport horizontally (a common mobile layout bug). */
async function assertNoHorizontalOverflow(page, label) {
  const res = await page.evaluate(() => {
    const vw = document.documentElement.clientWidth;
    const offenders = [];
    for (const el of document.querySelectorAll("body *")) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      if (r.right > vw + 1 || r.left < -1) {
        // ignore elements inside a horizontally scrollable container or visually hidden
        let p = el.parentElement;
        let clipped = false;
        while (p && p !== document.body) {
          const s = getComputedStyle(p);
          if (/(auto|scroll|hidden|clip)/.test(s.overflowX)) {
            clipped = true;
            break;
          }
          p = p.parentElement;
        }
        const cs = getComputedStyle(el);
        if (!clipped && cs.position !== "fixed" && cs.visibility !== "hidden" && !el.closest("[aria-hidden=true]"))
          offenders.push(`${el.tagName.toLowerCase()}.${String(el.className).slice(0, 60)} → ${Math.round(r.left)}..${Math.round(r.right)}`);
      }
    }
    return { scroll: document.documentElement.scrollWidth, vw, offenders: offenders.slice(0, 5) };
  });
  check(res.scroll <= res.vw + 1 && res.offenders.length === 0, `no horizontal overflow: ${label}`, res.offenders.join(" | ") || `${res.scroll}/${res.vw}`);
}

/** Placeholder / unfinished copy must never reach the UI. */
async function assertNoPlaceholderText(page, label) {
  const text = await page.evaluate(() => document.body.innerText);
  const hit = /coming (next|soon)|lorem ipsum|\bTODO\b|not implemented|placeholder/i.exec(text);
  check(!hit, `no placeholder copy: ${label}`, hit ? hit[0] : "");
}

async function api(pathname, init) {
  const res = await fetch(`${API}${pathname}`, init);
  if (!res.ok) throw new Error(`${init?.method ?? "GET"} ${pathname} → ${res.status} ${await res.text()}`);
  return res.status === 204 ? null : res.json();
}

async function waitFor(fn, { timeout = 60_000, interval = 500, label = "condition" } = {}) {
  const t0 = Date.now();
  let last;
  while (Date.now() - t0 < timeout) {
    try {
      last = await fn();
      if (last) return last;
    } catch (e) {
      if (e?.fatal) throw e;
      last = e;
    }
    await new Promise((r) => setTimeout(r, interval));
  }
  throw new Error(`timeout waiting for ${label} (${timeout} ms): ${last instanceof Error ? last.message : JSON.stringify(last)}`);
}

// ---------------------------------------------------------------------------------------------- backend process
let backend = null;
const BACKEND_ENV = {
  ...process.env,
  CLIPPER_DATA_DIR: path.resolve(args["data-dir"]),
  CLIPPER_PORT: String(BACKEND_PORT),
  CLIPPER_CORS_ORIGINS: JSON.stringify([
    FRONTEND,
    FRONTEND.replace("127.0.0.1", "localhost"),
    FRONTEND.replace("localhost", "127.0.0.1"),
  ]),
};

async function backendUp() {
  try {
    const r = await fetch(`${API}/api/system/health`);
    return r.ok;
  } catch {
    return false;
  }
}

async function startBackend() {
  if (args["external-backend"]) return;
  if (await backendUp()) throw new Error(`port ${BACKEND_PORT} is already serving a backend; stop it or use --external-backend`);
  backend = spawn("uv", ["run", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(BACKEND_PORT)], {
    cwd: path.join(REPO, "backend"),
    env: BACKEND_ENV,
    stdio: ["ignore", "pipe", "pipe"],
  });
  const logFile = path.join(OUT, "backend.log");
  const chunks = [];
  const keep = (d) => {
    chunks.push(d);
    if (chunks.length > 4000) chunks.splice(0, 1000);
  };
  backend.stdout.on("data", keep);
  backend.stderr.on("data", keep);
  backend.on("exit", () => writeFileSync(logFile, Buffer.concat(chunks)));
  await waitFor(backendUp, { timeout: 60_000, label: "backend health" });
  log("backend up on", API, "pid", backend.pid);
}

async function stopBackend() {
  if (!backend) return;
  const proc = backend;
  backend = null;
  const exited = new Promise((r) => proc.once("exit", r));
  proc.kill("SIGTERM");
  await Promise.race([exited, new Promise((r) => setTimeout(r, 15_000))]);
  if (proc.exitCode === null) proc.kill("SIGKILL");
  await waitFor(async () => !(await backendUp()), { timeout: 15_000, label: "backend down" });
  log("backend stopped");
}

// ---------------------------------------------------------------------------------------------- browser
const DESKTOP = { width: 1440, height: 900 };
const MOBILE = { width: 390, height: 844 };

let browser;
let activePage = null;
async function newPage(viewport = DESKTOP, label = "desktop") {
  const ctx = await browser.newContext({
    viewport,
    deviceScaleFactor: viewport === MOBILE ? 2 : 1,
    isMobile: viewport === MOBILE,
    hasTouch: viewport === MOBILE,
    acceptDownloads: true,
  });
  const page = await ctx.newPage();
  page.setDefaultTimeout(20_000);
  instrument(page, label);
  activePage = page;
  return page;
}

const goto = (page, p) => page.goto(`${FRONTEND}${p}`, { waitUntil: "domcontentloaded" });

/** The "Generate clips" button. */
const generateBtn = (page) => page.getByRole("button", { name: /Generate clips|Creating project/ });

async function projectIdFromUrl(page) {
  await page.waitForURL(/\/projects\/[^/]+$/, { timeout: 30_000 });
  return new URL(page.url()).pathname.split("/").pop();
}

async function latestJob(projectId) {
  const project = await api(`/api/projects/${projectId}`);
  return project.last_job;
}

// =============================================================================================== phases
const phases = {};

phases.dashboard = async () => {
  const page = await newPage();
  await goto(page, "/");
  await page.getByRole("heading", { name: /Long videos into shorts/ }).waitFor();
  check(await page.getByRole("button", { name: /Advanced settings/ }).count() === 0, "options hidden before adding a source");
  check(await page.getByRole("tab", { name: "Multiple URLs" }).count() === 0, "batch controls hidden before adding a source");
  check(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme === "light"), "fresh browser starts in light mode");
  await page.getByText(/Connected/).first().waitFor({ timeout: 15_000 });
  check(true, "WebSocket connected indicator");
  const projects = await api("/api/projects?limit=8");
  if (projects.length) {
    await page.getByRole("heading", { name: "Recent projects" }).waitFor();
    check(await page.getByText(projects[0].title).first().isVisible(), "recent projects listed", projects[0].title);
  } else {
    check(true, "recent projects: none yet (fresh data dir)");
  }
  await assertNoPlaceholderText(page, "dashboard");
  await assertNoHorizontalOverflow(page, "dashboard desktop");
  await shot(page, "01-dashboard");
  if (!projects.length) {
    check(await page.locator(".frame-guide").count() === 2, "empty workspace uses neutral frames");
    await shot(page, "home-empty-desktop");
    await page.setViewportSize(MOBILE);
    await shot(page, "home-empty-mobile");
    await page.setViewportSize(DESKTOP);
  }
  if (args["second-video"]) {
    const rect = await page.locator(".source-bar").boundingBox();
    const cdp = await page.context().newCDPSession(page);
    for (const type of ["dragEnter", "dragOver", "drop"]) {
      await cdp.send("Input.dispatchDragEvent", {
        type, x: rect.x + rect.width / 2, y: rect.y + rect.height / 2,
        data: {items: [], files: [path.resolve(args["second-video"])], dragOperationsMask: 1},
      });
    }
    await page.getByRole("button", { name: "Remove file" }).waitFor();
    check(await page.getByRole("button", { name: /Advanced settings/ }).isVisible(), "dropping a file reveals project options");
    await page.getByRole("button", { name: "Remove file" }).click();
    check(await page.getByRole("button", { name: /Advanced settings/ }).count() === 0, "removing a file returns to the single bar");
    await cdp.detach();
  }
  await page.context().close();
};

phases.import = async () => {
  const video = args["source-video"];
  if (!video || !existsSync(video)) throw new Error("--source-video is required for the import phase");
  const page = await newPage();
  await goto(page, "/");
  await page.getByRole("heading", { name: /Long videos into shorts/ }).waitFor();
  check(await page.getByRole("button", { name: "Generate", exact: true }).isDisabled(), "Generate disabled without a source");

  // Throttle the upload so real XHR progress events are observable (the bytes still really stream to disk).
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Network.enable");
  await cdp.send("Network.emulateNetworkConditions", {
    offline: false,
    latency: 0,
    downloadThroughput: -1,
    uploadThroughput: 12 * 1024 * 1024,
  });
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Browse for a video file" }).click();
  await (await chooser).setFiles(video);
  const bar = page.getByRole("progressbar", { name: "Upload progress" });
  await bar.waitFor();
  const seen = new Set();
  let midShot = false;
  await waitFor(
    async () => {
      if (!(await bar.isVisible().catch(() => false))) return true;
      const v = Number(await bar.getAttribute("aria-valuenow").catch(() => null));
      if (Number.isFinite(v)) seen.add(Math.round(v));
      if (!midShot && v > 25 && v < 85) {
        midShot = true;
        check(await generateBtn(page).isDisabled(), "Generate disabled while uploading");
        await shot(page, "02-upload-progress");
      }
      return false;
    },
    { timeout: 120_000, interval: 150, label: "upload to finish" },
  );
  await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 });
  const values = [...seen].sort((a, b) => a - b);
  check(values.length >= 4 && values.at(-1) > values[0], "real upload progress observed", values.join(","));

  // v2: the optional range picker is offered but OFF by default (the normal flow stays unchanged).
  const rangeSwitch = page.getByRole("switch", { name: /Process only part of the video/ });
  await rangeSwitch.waitFor();
  check((await rangeSwitch.getAttribute("aria-checked")) === "false" && (await page.getByRole("group", { name: /Video timeline/ }).count()) === 0, "range selection offered, off by default");

  // Rights confirmation: required, Generate stays disabled until the declaration is complete.
  const confirm = page.getByRole("checkbox", { name: /I own this content or have permission/ });
  await confirm.waitFor();
  check(await generateBtn(page).isDisabled(), "Generate disabled until rights confirmed");
  await confirm.check();
  check(await generateBtn(page).isDisabled(), "Generate still disabled without an authorization basis");
  await page.getByRole("radio", { name: /Creative Commons/ }).click();
  await page.getByLabel(/^Note/).fill("Tears of Steel (CC BY 3.0) — Blender Foundation, mango.blender.org");
  await page.getByRole("textbox", { name: /Instructions/ }).fill("Encuentra los momentos más dramáticos y sorprendentes");

  const defaults = (await api("/api/settings")).default_generation;
  const settingsSummary = await page.getByRole("button", { name: /Advanced settings/ }).innerText();
  check(settingsSummary.includes(`${defaults.min_duration}–${defaults.max_duration} s`), "revealed form reflects the generation defaults");
  // Advanced settings: change the number of clips and the subtitle style.
  await page.getByRole("button", { name: /Advanced settings/ }).click();
  await page.getByRole("radiogroup", { name: "Number of clips" }).getByRole("radio", { name: "3" }).click();
  await page.getByRole("radiogroup", { name: "Subtitle style" }).getByRole("radio", { name: "Karaoke Violet" }).click();
  const summary = await page.getByRole("button", { name: /Advanced settings/ }).innerText();
  check(/3 clips/.test(summary), "advanced settings change reflected in the summary", summary.replace(/\s+/g, " "));
  await shot(page, "03-new-project-ready", { fullPage: true });
  check(await generateBtn(page).isEnabled(), "Generate enabled after rights confirmation");
  await generateBtn(page).click();
  const id = await projectIdFromUrl(page);
  state.mainProject = id;
  saveState();
  const project = await api(`/api/projects/${id}`);
  check(project.instructions === "Encuentra los momentos más dramáticos y sorprendentes", "instructions stored", project.instructions);
  check(project.settings.clip_count === 3 && project.settings.subtitle_style.preset === "karaoke_violet", "advanced settings stored", JSON.stringify({ c: project.settings.clip_count, s: project.settings.subtitle_style.preset }));
  check(project.rights_confirmation?.basis === "creative_commons", "rights confirmation stored", project.rights_confirmation?.basis);
  check((project.settings.ranges ?? []).length === 0 && (project.source_ranges ?? []).length <= 1, "no ranges: whole video processed", JSON.stringify(project.settings.ranges));
  await page.context().close();
};

phases.processing = async () => {
  const id = state.mainProject;
  const page = await newPage();
  await goto(page, `/projects/${id}`);
  const headline = page.locator("#progress-title");
  const overall = page.getByRole("progressbar", { name: "Overall progress" });
  const job = await latestJob(id);
  if (job && (job.status === "running" || job.status === "queued")) {
    await headline.waitFor();
    check(await page.getByRole("button", { name: "Cancel" }).isVisible(), "Cancel button present while processing");
    const progressSeen = new Set();
    const shots = { transcribing: false, analyzing: false };
    await waitFor(
      async () => {
        const h = await headline.innerText().catch(() => "");
        const v = await overall.getAttribute("aria-valuenow").catch(() => null);
        if (v !== null) progressSeen.add(Number(v));
        if (!shots.transcribing && /Transcribing/i.test(h)) {
          shots.transcribing = true;
          await page.waitForTimeout(1500);
          await shot(page, "04-processing-transcribing");
        }
        if (!shots.analyzing && /Analyzing/i.test(h)) {
          shots.analyzing = true;
          await page.waitForTimeout(1500);
          await shot(page, "05-processing-analyzing");
        }
        // Results replace the processing view when the project is ready.
        return page.getByRole("tab", { name: /Clips/ }).isVisible().catch(() => false);
      },
      { timeout: 15 * 60_000, interval: 400, label: "pipeline to finish" },
    );
    const pv = [...progressSeen].sort((a, b) => a - b);
    check(shots.transcribing && shots.analyzing, "live stages observed over WebSocket (transcribing, analyzing)");
    check(pv.length >= 5, "overall progress moved live", pv.join(","));
  } else {
    check(job?.status === "succeeded", "pipeline already finished", job?.status);
  }
  await page.getByRole("tab", { name: /Clips/ }).waitFor({ timeout: 60_000 });
  const clips = await api(`/api/projects/${id}/clips`);
  check(clips.length >= 1, "pipeline produced clips", clips.length);
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- shared UI helpers
async function uploadAndConfirm(page, file, basis = /Creative Commons/, note = "Big Buck Bunny (CC BY 3.0) — Blender Foundation") {
  await goto(page, "/");
  await page.getByRole("heading", { name: /Long videos into shorts/ }).waitFor();
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Browse for a video file" }).click();
  await (await chooser).setFiles(file);
  const confirm = page.getByRole("checkbox", { name: /I own this content or have permission/ });
  await confirm.waitFor({ timeout: 120_000 });
  await waitFor(async () => (await page.getByRole("button", { name: "Remove file" }).count()) > 0, { label: "upload done", timeout: 120_000 });
  await confirm.check();
  await page.getByRole("radio", { name: basis }).click();
  await page.getByLabel(/^Note/).fill(note);
}

async function waitJob(id, statuses = ["succeeded"], timeout = 10 * 60_000) {
  return waitFor(
    async () => {
      const j = await api(`/api/jobs/${id}`);
      if (["failed", "cancelled", "interrupted", "needs_attention", "succeeded"].includes(j.status) && !statuses.includes(j.status))
        throw Object.assign(new Error(`job ${id} ended ${j.status}: ${j.error?.message ?? ""}`), { fatal: true });
      return statuses.includes(j.status) ? j : false;
    },
    { timeout, interval: 1000, label: `job ${id} → ${statuses.join("/")}` },
  );
}

async function selectOption(page, triggerName, optionName) {
  await page.getByRole("combobox", { name: triggerName }).click();
  await page.getByRole("option", { name: optionName, exact: true }).click();
}

/** Mean absolute pixel difference of two PNG screenshots (computed in the browser, no extra deps). */
async function imageDiff(page, a, b) {
  const enc = (f) => `data:image/png;base64,${readFileSync(f).toString("base64")}`;
  return page.evaluate(
    async ([x, y]) => {
      const load = (src) =>
        new Promise((res, rej) => {
          const i = new Image();
          i.onload = () => res(i);
          i.onerror = rej;
          i.src = src;
        });
      const [ia, ib] = await Promise.all([load(x), load(y)]);
      const w = Math.min(ia.width, ib.width);
      const h = Math.min(ia.height, ib.height);
      const c = document.createElement("canvas");
      c.width = w;
      c.height = h;
      const ctx = c.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(ia, 0, 0, w, h);
      const da = ctx.getImageData(0, 0, w, h).data;
      ctx.clearRect(0, 0, w, h);
      ctx.drawImage(ib, 0, 0, w, h);
      const db = ctx.getImageData(0, 0, w, h).data;
      // compare the upper 60 % only: subtitles are rendered by the browser vs libass
      let sum = 0;
      let n = 0;
      for (let yy = 0; yy < Math.floor(h * 0.6); yy++)
        for (let xx = 0; xx < w; xx++) {
          const k = (yy * w + xx) * 4;
          sum += Math.abs(da[k] - db[k]) + Math.abs(da[k + 1] - db[k + 1]) + Math.abs(da[k + 2] - db[k + 2]);
          n += 3;
        }
      return sum / n;
    },
    [enc(a), enc(b)],
  );
}

async function videoState(locator) {
  return locator.evaluate((v) => ({ t: v.currentTime, paused: v.paused, ready: v.readyState, w: v.videoWidth, h: v.videoHeight }));
}

// ---------------------------------------------------------------------------------------------- cancel / retry
phases.cancel_retry = async () => {
  const video = args["second-video"];
  if (!video || !existsSync(video)) throw new Error("--second-video is required for the cancel_retry phase");
  const page = await newPage();
  await uploadAndConfirm(page, video);
  await generateBtn(page).click();
  const id = await projectIdFromUrl(page);
  state.secondProject = id;
  saveState();
  const headline = page.locator("#progress-title");
  // wait until it is really running (the pipeline lane may be busy with another project)
  await waitFor(async () => /Transcribing|Detecting scenes|Extracting audio/i.test(await headline.innerText()), {
    timeout: 10 * 60_000,
    label: "second project running",
  });
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await page.getByRole("alertdialog").waitFor();
  await shot(page, "05b-cancel-dialog");
  await page.getByRole("button", { name: "Cancel job" }).click();
  await waitFor(async () => /cancelled/i.test(await headline.innerText()), { label: "cancelled headline" });
  const job = await latestJob(id);
  check(job.status === "cancelled", "job cancelled from the UI", job.status);
  await page.waitForTimeout(400);
  await shot(page, "05c-processing-cancelled");
  const retry = page.getByRole("button", { name: "Retry" }).first();
  check(await retry.isVisible(), "Retry offered after cancel");
  await retry.click();
  await waitFor(async () => /Transcribing|Detecting|Analyzing|Extracting|Importing|Fetching|Queued|Selecting|Rendering/i.test(await headline.innerText()), {
    label: "running again after retry",
  });
  const after = await latestJob(id);
  check(after.status === "running" || after.status === "queued", "job running again after Retry", after.status);
  await page.getByRole("tab", { name: /Clips/ }).waitFor({ timeout: 10 * 60_000 });
  const clips = await api(`/api/projects/${id}/clips`);
  check(clips.length >= 1, "retried project produced clips", clips.length);
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- results
phases.results = async () => {
  const id = state.mainProject;
  const page = await newPage();
  await goto(page, `/projects/${id}`);
  await page.getByRole("tab", { name: /Clips/ }).waitFor();
  const cards = page.locator("article");
  await cards.first().waitFor();
  const apiClips = await api(`/api/projects/${id}/clips?sort=relevance`);
  check((await cards.count()) === apiClips.length, "gallery shows every clip", `${await cards.count()} cards / ${apiClips.length} clips`);
  // vertical cards
  const box = await cards.first().locator("video").first().boundingBox();
  check(box && box.height > box.width * 1.6, "cards are vertical (9:16)", box ? `${Math.round(box.width)}×${Math.round(box.height)}` : "no video");
  await page.waitForTimeout(800);
  await shot(page, "06-results");
  await assertNoPlaceholderText(page, "results");

  // playable preview
  const first = apiClips[0];
  await page.getByRole("button", { name: `Play ${first.title} with sound` }).click();
  const vid = cards.first().locator("video");
  await waitFor(async () => (await videoState(vid)).t > 0.5, { label: "card preview playing", timeout: 20_000 });
  const vs = await videoState(vid);
  check(!vs.paused && vs.w > 0 && vs.h > vs.w, "card preview plays (vertical H.264)", `${vs.w}×${vs.h} t=${vs.t.toFixed(2)}`);
  await page.getByRole("button", { name: `Pause ${first.title}` }).click();

  // rationale
  if (first.rationale) check(await cards.first().getByText(first.rationale.slice(0, 40), { exact: false }).isVisible(), "rationale shown on card");

  // scores popover
  await cards.first().getByRole("button", { name: /^Score \d+ of 100/ }).click();
  const pop = page.getByRole("dialog").filter({ hasText: "Overall score" });
  await pop.waitFor();
  const popText = await pop.innerText();
  check(/Interest/.test(popText) && /Retention/.test(popText) && /Hook/.test(popText) && /Visual/.test(popText), "score breakdown popover", popText.replace(/\s+/g, " ").slice(0, 120));
  await shot(page, "07-score-popover");
  await page.keyboard.press("Escape");

  // sorting by each criterion → same order as the API
  for (const [sort, label] of [["score", "Score"], ["duration", "Duration"], ["chronological", "Chronological"], ["relevance", "Relevance"]]) {
    await selectOption(page, "Sort clips", label);
    const expected = (await api(`/api/projects/${id}/clips?sort=${sort}`)).map((c) => c.title);
    const ok = await waitFor(
      async () => {
        const titles = await cards.locator("h3").allInnerTexts();
        return JSON.stringify(titles) === JSON.stringify(expected) ? titles : false;
      },
      { timeout: 10_000, label: `sort ${sort}` },
    ).catch(() => false);
    check(!!ok, `sort by ${label} matches the backend order`);
  }

  // multi-select + batch actions
  if (apiClips.length >= 2) {
    await page.getByRole("checkbox", { name: `Select ${apiClips[0].title}` }).check();
    await page.getByRole("checkbox", { name: `Select ${apiClips[1].title}` }).check();
    const bar = page.getByRole("toolbar", { name: "Selected clips actions" });
    await bar.waitFor();
    check(/2 clips/.test(await bar.innerText()), "batch bar shows the selection count");
    await page.waitForTimeout(300);
    await shot(page, "08-results-multiselect");
    await bar.getByRole("button", { name: "Approve" }).click();
    await waitFor(async () => {
      const cs = await api(`/api/projects/${id}/clips`);
      return [apiClips[0].id, apiClips[1].id].every((cid) => cs.find((c) => c.id === cid)?.status === "approved");
    }, { label: "batch approve persisted" });
    check(true, "batch approve persisted");
    await page.getByRole("checkbox", { name: "Select all clips" }).check();
    check(new RegExp(`${apiClips.length} clips`).test(await bar.innerText()), "select all selects every visible clip");
    await bar.getByRole("button", { name: "Clear selection" }).click();
    await bar.waitFor({ state: "detached" });
  }

  // re-analyze dialog → real re-analysis job (analysis + selection + previews)
  await page.getByRole("button", { name: "Re-analyze" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.waitFor();
  await dialog.getByRole("textbox", { name: /Instructions/ }).fill("Encuentra los momentos con más tensión entre los personajes");
  await page.waitForTimeout(300);
  await shot(page, "09-reanalyze-dialog");
  await dialog.getByRole("button", { name: "Re-analyze" }).click();
  await dialog.waitFor({ state: "detached" });
  const job = await waitFor(async () => {
    const j = await latestJob(id);
    return j?.kind === "reanalyze" ? j : false;
  }, { label: "reanalyze job" });
  await page.locator("#progress-title").waitFor({ timeout: 20_000 }).catch(() => {});
  await shot(page, "10-reanalyze-processing");
  await waitJob(job.id);
  await page.getByRole("tab", { name: /Clips/ }).waitFor({ timeout: 60_000 });
  const after = await api(`/api/projects/${id}`);
  check(after.instructions.startsWith("Encuentra los momentos con más tensión"), "re-analysis stored the new instructions");
  await cards.first().waitFor();
  check((await cards.count()) >= 1, "clips shown after re-analysis", await cards.count());

  // rights & attribution tab
  await page.getByRole("tab", { name: /Rights/ }).click();
  await page.getByText(/Creative Commons|Local file/).first().waitFor();
  const attribution = after.attribution?.text ?? "";
  if (attribution) check(await page.getByText(attribution.split("\n")[0], { exact: false }).first().isVisible(), "attribution text shown");
  await page.waitForTimeout(300);
  await shot(page, "11-rights-tab", { fullPage: false });
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- source tab
phases.source = async () => {
  const id = state.mainProject;
  const manualTitle = `Manual cut ${new Date().toISOString().slice(11, 19)}`;
  const page = await newPage();
  await goto(page, `/projects/${id}`);
  await page.getByRole("tab", { name: /Source/ }).click();
  const player = page.locator("video[controls]");
  await player.waitFor();
  // The player must use HTTP Range requests (206) to stream/seek the source.
  const ranged = page.waitForResponse((r) => r.url().includes(`/api/media/projects/${id}/source`) && r.status() === 206, { timeout: 20_000 });
  await player.evaluate((v) => {
    v.muted = true;
    return v.play();
  });
  await waitFor(async () => (await videoState(player)).t > 1, { label: "source plays" });
  check(true, "source player plays");
  check(!!(await ranged.catch(() => null)), "source served with HTTP Range (206)");
  await player.evaluate((v) => v.pause());
  // manual extraction by in/out points
  await page.getByRole("textbox", { name: "In point" }).fill("01:10.0");
  await page.getByRole("textbox", { name: "In point" }).press("Enter");
  await page.getByRole("textbox", { name: "Out point" }).fill("01:32.5");
  await page.getByRole("textbox", { name: "Out point" }).press("Enter");
  await page.getByRole("textbox", { name: "Clip title" }).fill(manualTitle);
  await page.waitForTimeout(300);
  await shot(page, "12-source-manual-extraction");
  const before = (await api(`/api/projects/${id}/clips`)).length;
  await page.getByRole("button", { name: "Create clip" }).click();
  const clip = await waitFor(async () => (await api(`/api/projects/${id}/clips`)).find((c) => c.title === manualTitle), { label: "manual clip created" });
  check(Math.abs(clip.start - 70) < 0.01 && Math.abs(clip.end - 92.5) < 0.01, "manual clip uses the in/out points", `${clip.start}–${clip.end}`);
  state.manualClip = clip.id;
  saveState();
  const ready = await waitFor(async () => {
    const c = await api(`/api/clips/${clip.id}`);
    return c.preview_url && !c.preview_stale ? c : false;
  }, { timeout: 180_000, label: "manual clip preview rendered" });
  check(!!ready.preview_url, "manual clip preview rendered");
  await page.getByRole("tab", { name: /Clips/ }).click();
  const card = page.locator("article").filter({ hasText: manualTitle });
  await card.waitFor();
  check((await api(`/api/projects/${id}/clips`)).length === before + 1, "clip count increased by one");
  await card.getByRole("button", { name: `Play ${manualTitle} with sound` }).click();
  await waitFor(async () => (await videoState(card.locator("video"))).t > 0.3, { label: "manual preview plays" });
  check(true, "manual clip preview plays in the gallery");
  await card.scrollIntoViewIfNeeded();
  await shot(page, "13-manual-clip-card");
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- editor
phases.editor = async () => {
  const id = state.mainProject;
  const clips = await api(`/api/projects/${id}/clips?sort=relevance`);
  const target = clips.find((c) => c.origin !== "manual" && c.status !== "exported") ?? clips[0];
  state.editorClip = target.id;
  saveState();
  const page = await newPage();
  await goto(page, `/projects/${id}`);
  await page.locator("article").filter({ hasText: target.title }).getByRole("link", { name: "Edit" }).click();
  await page.waitForURL(new RegExp(`/clips/${target.id}$`));
  const live = page.getByLabel("Live vertical preview");
  await waitFor(async () => (await videoState(live)).ready >= 2, { label: "live preview ready", timeout: 30_000 });
  const status = page.locator("header [role=status]");
  await page.waitForTimeout(800);
  await shot(page, "14-editor");
  await assertNoPlaceholderText(page, "editor");
  await assertNoHorizontalOverflow(page, "editor desktop");

  // play / pause
  await page.getByRole("button", { name: "Play", exact: true }).click();
  const t0 = (await videoState(live)).t;
  await waitFor(async () => (await videoState(live)).t > t0 + 0.8, { label: "editor playback advances" });
  check(true, "play advances the live preview");
  await page.getByRole("button", { name: "Pause", exact: true }).click();
  await page.waitForTimeout(300);
  const p1 = await videoState(live);
  await page.waitForTimeout(500);
  check((await videoState(live)).t === p1.t, "pause stops playback");

  const saved = async (label) => {
    await waitFor(async () => /saved/i.test(await status.innerText()) && !/Unsaved/i.test(await status.innerText()), { label: `autosave (${label})`, timeout: 20_000 });
  };

  // drag the trim handles of the (single) segment on the video track
  const startH = page.getByLabel("Trim the start of segment 1");
  const endH = page.getByLabel("Trim the end of segment 1");
  await page.locator("[data-segment-id]").first().hover();
  const drag = async (loc, dx, dy = 0) => {
    const b = await loc.boundingBox();
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
    await page.mouse.down();
    for (let i = 1; i <= 8; i++) await page.mouse.move(b.x + b.width / 2 + (dx * i) / 8, b.y + b.height / 2 + (dy * i) / 8);
    await page.mouse.up();
  };
  const c0 = await api(`/api/clips/${target.id}`);
  await drag(startH, 40);
  await page.locator("[data-segment-id]").first().hover();
  await drag(endH, -40);
  await page.waitForTimeout(300);
  check(/Unsaved|Saving/i.test(await status.innerText()), "autosave indicator reacts to edits", await status.innerText());
  await shot(page, "15-editor-trimmed");
  await saved("trim");
  const c1 = await api(`/api/clips/${target.id}`);
  check(c1.start > c0.start + 0.2 && c1.end < c0.end - 0.2, "dragging the handles trims the clip (saved)", `${c0.start.toFixed(2)}–${c0.end.toFixed(2)} → ${c1.start.toFixed(2)}–${c1.end.toFixed(2)}`);

  // framing methods
  await page.getByRole("tab", { name: "Framing" }).click();
  const methods = page.getByRole("radiogroup", { name: "Reframing method" });
  const previewSection = page.getByRole("region", { name: "Vertical preview" });
  for (const [m, label] of [["center", "Center crop"], ["fit", "Fit with blur"], ["split", "Split screen"], ["manual", "Manual"], ["smart", "Smart crop"]]) {
    await methods.getByRole("radio", { name: new RegExp(`^${label}`) }).click();
    await page.waitForTimeout(500);
    await shot(page, `16-framing-${m}`, { clip: await previewSection.boundingBox() });
    await saved(m);
    check((await api(`/api/clips/${target.id}`)).reframe.method === m, `framing ${label} persisted`);
  }
  // drag the crop window → manual keyframe
  await methods.getByRole("radio", { name: /^Center crop/ }).click();
  await saved("center again");
  const frame = page.locator('[title="Drag to reframe (switches to Manual)"]');
  await drag(frame, 70);
  await saved("crop drag");
  const c2 = await api(`/api/clips/${target.id}`);
  check(c2.reframe.method === "manual" && c2.reframe.keyframes.length >= 1, "dragging the crop adds a manual keyframe", `${c2.reframe.method} kf=${c2.reframe.keyframes.length} first=${JSON.stringify(c2.reframe.keyframes[0])}`);
  await shot(page, "17-editor-manual-keyframe");

  // subtitle cue text
  await page.getByRole("tab", { name: "Subtitles" }).click();
  const cue = page.getByRole("textbox", { name: "Caption 1 text" });
  await cue.waitFor();
  await cue.fill("EDITADO DESDE EL NAVEGADOR");
  await cue.press("Tab");
  await saved("cue");
  const c3 = await api(`/api/clips/${target.id}`);
  check(c3.subtitle_track?.cues?.[0]?.text === "EDITADO DESDE EL NAVEGADOR", "subtitle cue edit persisted", c3.subtitle_track?.cues?.[0]?.text);

  // style preset + colours
  await page.getByRole("tab", { name: "Style" }).click();
  await page.locator("button[aria-pressed]").filter({ hasText: "Boxed" }).click();
  await saved("preset");
  const text = page.getByRole("textbox", { name: "Text", exact: true });
  await text.fill("#FDE047");
  await text.press("Tab");
  await saved("colour");
  const c4 = await api(`/api/clips/${target.id}`);
  check(c4.subtitle_style.preset === "boxed" && c4.subtitle_style.text_color.toUpperCase() === "#FDE047", "style preset + colour persisted", `${c4.subtitle_style.preset} ${c4.subtitle_style.text_color}`);
  await shot(page, "18-editor-style");

  // the OUTPUT timeline is the master clock (v2): seek by clicking the video track; both previews follow it
  const seekOut = async (t) => {
    const seg = page.locator("[data-segment-id]").first();
    const b = await seg.boundingBox();
    await page.mouse.click(b.x + (b.width * t) / c4.duration, b.y + b.height * 0.7);
    await page.keyboard.press("Escape");
  };
  const cueStart = c4.subtitle_track?.cues?.[0]?.start ?? 1;
  await seekOut(Math.min(c4.duration - 0.5, Math.max(0.5, cueStart + 0.3)));
  const previewResp = page.waitForResponse((r) => r.url().endsWith(`/api/clips/${target.id}/preview`) && r.request().method() === "POST");
  await page.getByRole("button", { name: /Render preview/ }).first().click();
  const pj = await (await previewResp).json();
  await waitJob(pj.id);
  // the editor announces the finished render; switch the preview to the FFmpeg output
  await page.getByText("Preview rendered").first().waitFor({ timeout: 20_000 });
  check(true, "render completion announced in the editor");
  await page.getByRole("radiogroup", { name: "Preview mode" }).getByRole("radio", { name: "Rendered" }).click();
  const rendered = page.getByLabel("Rendered preview");
  await rendered.waitFor({ timeout: 20_000 });
  await waitFor(async () => (await videoState(rendered)).ready >= 2, { label: "rendered preview loaded" });
  // compare live vs rendered at the same paused time
  const tSeek = Math.min(c4.duration - 1, 2.2);
  const box2 = await previewSection.boundingBox();
  const frameBox = await page.locator("[data-live-preview]").boundingBox();
  const preview = page.getByRole("radiogroup", { name: "Preview mode" });
  await preview.getByRole("radio", { name: "Live" }).click();
  await seekOut(tSeek);
  await page.waitForTimeout(1200);
  const liveShot = await shot(page, "19-preview-live", { clip: frameBox ?? box2 });
  await preview.getByRole("radio", { name: "Rendered" }).click();
  await page.waitForTimeout(1500);
  const rvs = await videoState(rendered);
  const lvs = await videoState(live);
  const renderedShot = await shot(page, "20-preview-rendered", { clip: frameBox ?? box2 });
  const project = await api(`/api/projects/${id}`);
  const fps = project.media_info.fps;
  check(Math.abs(lvs.t - c4.start - rvs.t) <= 1 / fps, "live and rendered clocks agree within one source frame");
  let diff = await imageDiff(page, liveShot, renderedShot);
  // A cut between source frames can put the browser and FFmpeg on adjacent pictures at the same timestamp.
  // Compare only those immediate neighbours, keeping the same pixel tolerance and the independent clock check.
  if (diff >= 30) {
    for (const offset of [-1, 1]) {
      await rendered.evaluate(async (video, time) => {
        const ready = new Promise((resolve) => video.addEventListener("seeked", resolve, { once: true }));
        video.currentTime = time;
        await ready;
      }, rvs.t + offset / (c4.export_settings.fps ?? fps));
      const adjacent = await page.screenshot({ clip: frameBox ?? box2 });
      const file = path.join(OUT, `preview-adjacent-${offset}.png`);
      writeFileSync(file, adjacent);
      diff = Math.min(diff, await imageDiff(page, liveShot, file));
      if (diff < 30) break;
    }
  }
  check(diff < 30, "rendered preview matches the live preview framing", `mean abs diff ${diff.toFixed(1)} (live source t=${lvs.t.toFixed(2)}, rendered t=${rvs.t.toFixed(2)}, clip start ${c4.start.toFixed(2)})`);

  // review + export
  await page.getByRole("tab", { name: "Export" }).click();
  const exportBtn = page.getByRole("button", { name: /Export MP4/ });
  check(await exportBtn.isDisabled(), "export disabled until reviewed");
  await page.getByRole("checkbox", { name: /I reviewed this clip/ }).check();
  await saved("reviewed");
  check((await api(`/api/clips/${target.id}`)).reviewed === true, "reviewed flag persisted");
  const exportResp = page.waitForResponse((r) => r.url().endsWith(`/api/clips/${target.id}/export`) && r.request().method() === "POST");
  await exportBtn.click();
  const ej = await (await exportResp).json();
  const dl = page.getByRole("link", { name: "Download" });
  await page.waitForTimeout(800);
  await shot(page, "21-export-progress");
  await waitJob(ej.id, ["succeeded"], 5 * 60_000);
  await dl.waitFor({ timeout: 30_000 });
  await shot(page, "22-export-ready");
  const href = await dl.getAttribute("href");
  const res = await fetch(href);
  check(res.ok && /attachment/.test(res.headers.get("content-disposition") ?? ""), "download link serves the MP4 as an attachment", `${res.status} ${res.headers.get("content-disposition")}`);
  const file = path.join(OUT, "export.mp4");
  writeFileSync(file, Buffer.from(await res.arrayBuffer()));
  const probe = await new Promise((resolve, reject) => {
    const ffprobe = existsSync("/opt/homebrew/opt/ffmpeg-full/bin/ffprobe") ? "/opt/homebrew/opt/ffmpeg-full/bin/ffprobe" : "ffprobe";
    const p = spawn(ffprobe, ["-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height", "-of", "json", file]);
    let out = "";
    p.stdout.on("data", (d) => (out += d));
    p.on("exit", (code) => (code === 0 ? resolve(JSON.parse(out)) : reject(new Error(`ffprobe exit ${code}`))));
  });
  const v = probe.streams.find((s) => s.codec_type === "video");
  const a = probe.streams.find((s) => s.codec_type === "audio");
  check(v?.codec_name === "h264" && v.width === 1080 && v.height === 1920 && a?.codec_name === "aac", "exported MP4 is 1080×1920 H.264 + AAC", JSON.stringify(probe.streams));
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- library
phases.library = async () => {
  const page = await newPage();
  // make a second clip reviewed through the editor so a real batch export can run
  const id = state.mainProject;
  const clips = await api(`/api/projects/${id}/clips`);
  const other = clips.find((c) => c.id !== state.editorClip && !c.reviewed);
  if (other) {
    await goto(page, `/projects/${id}/clips/${other.id}`);
    await page.getByRole("tab", { name: "Export" }).click();
    await page.getByRole("checkbox", { name: /I reviewed this clip/ }).check();
    await waitFor(async () => (await api(`/api/clips/${other.id}`)).reviewed, { label: "second clip reviewed" });
  }
  await goto(page, "/library");
  const cards = page.locator("article");
  await cards.first().waitFor();
  await page.waitForTimeout(800);
  await shot(page, "23-library");
  await assertNoPlaceholderText(page, "library");
  const total = (await api("/api/library/clips?limit=500")).total;
  check((await page.getByText(new RegExp(`^${total} clips?$`)).count()) === 1, "library total matches the backend", total);
  // search
  await page.getByRole("searchbox", { name: "Search clips" }).or(page.getByRole("textbox", { name: "Search clips" })).fill("Manual cut");
  await waitFor(async () => (await cards.count()) >= 1 && (await cards.locator("h3").allInnerTexts()).every((t) => /Manual cut/.test(t)), { label: "search filters" });
  check(true, "search filters the library");
  await page.getByRole("button", { name: "Clear search" }).click();
  // status filter
  await selectOption(page, "Filter by status", "Approved");
  const approved = (await api("/api/library/clips?status=approved&limit=500")).items.map((c) => c.title);
  await waitFor(async () => JSON.stringify((await cards.locator("h3").allInnerTexts()).sort()) === JSON.stringify([...approved].sort()), { label: "status filter" }).catch(() => null);
  check(JSON.stringify((await cards.locator("h3").allInnerTexts()).sort()) === JSON.stringify([...approved].sort()), "status filter matches the backend", approved.length);
  await selectOption(page, "Filter by status", "All statuses");
  // sort
  await selectOption(page, "Sort clips", "Score");
  const byScore = (await api("/api/library/clips?sort=score&limit=500")).items.map((c) => c.title);
  await waitFor(async () => JSON.stringify(await cards.locator("h3").allInnerTexts()) === JSON.stringify(byScore.slice(0, await cards.count())), { label: "library sort" }).catch(() => null);
  check(JSON.stringify(await cards.locator("h3").allInnerTexts()) === JSON.stringify(byScore.slice(0, await cards.count())), "library sort by score matches the backend");
  // batch export of reviewed clips
  const reviewed = (await api("/api/library/clips?limit=500")).items.filter((c) => c.reviewed);
  for (const c of reviewed) await page.getByRole("checkbox", { name: `Select ${c.title}` }).first().check();
  const bar = page.getByRole("toolbar", { name: "Selected clips actions" });
  await bar.getByRole("button", { name: /Export/ }).click();
  await page.waitForTimeout(500);
  const jobs = await waitFor(async () => (await api("/api/jobs?kind=export&limit=5")).filter((j) => j.status !== "cancelled"), { label: "export jobs" });
  await shot(page, "24-library-batch-export");
  await waitJob(jobs[0].id, ["succeeded"], 5 * 60_000);
  check(true, `batch export job succeeded (${reviewed.length} reviewed clips)`);
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- queue
phases.queue = async () => {
  const page = await newPage();
  await goto(page, "/queue");
  await page.getByRole("tablist", { name: "Filter jobs" }).waitFor();
  await page.getByRole("row").nth(1).waitFor().catch(() => {});
  // start a real job and watch it appear live (WebSocket), then cancel it and retry it
  const clipId = state.manualClip ?? state.editorClip;
  const job = await api(`/api/clips/${clipId}/preview`, { method: "POST" });
  const row = page.getByText(job.title, { exact: true }).first();
  await row.waitFor({ timeout: 15_000 });
  check(true, "new job appears live in the queue");
  await page.waitForTimeout(300);
  await shot(page, "25-queue");
  const finalJob = await waitJob(job.id, ["succeeded", "running"], 60_000).catch(() => null);
  check(!!finalJob, "queued job progressed", finalJob?.status);
  // cancel / retry on a pipeline re-analysis of the second project (long enough to interact with)
  if (state.secondProject) {
    const re = await api(`/api/projects/${state.secondProject}/reanalyze`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ instructions: "Selecciona escenas visualmente espectaculares", replace_existing: false }),
    });
    await page.getByRole("tab", { name: "Active" }).click();
    const item = page.getByRole("row").filter({ hasText: re.title }).first();
    await item.waitFor();
    await item.getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("button", { name: "Cancel job" }).click();
    await waitJob(re.id, ["cancelled"]);
    check(true, "job cancelled from the queue");
    await page.getByRole("tab", { name: "Finished" }).click();
    const fin = page.getByRole("row").filter({ hasText: re.title }).first();
    await fin.waitFor();
    await shot(page, "26-queue-cancelled");
    await fin.getByRole("button", { name: "Retry" }).click();
    await waitFor(async () => ["running", "queued", "succeeded"].includes((await api(`/api/jobs/${re.id}`)).status), { label: "retry from queue" });
    check(true, "job retried from the queue");
    await waitJob(re.id, ["succeeded"]);
  }
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- settings
phases.settings = async () => {
  const page = await newPage();
  await goto(page, "/settings");
  const caps = await api("/api/system/capabilities");
  await page.getByText("FFmpeg").first().waitFor();
  await page.waitForTimeout(1500);
  const missing = await page.getByLabel("Missing", { exact: true }).count();
  const warn = await page.getByLabel("Warning", { exact: true }).count();
  const ok = await page.getByLabel("OK", { exact: true }).count();
  check(missing === 0 && warn === 0 && ok >= 5, "capabilities all green", `ok=${ok} warn=${warn} missing=${missing} warnings=${JSON.stringify(caps.warnings)}`);
  await shot(page, "27-settings");
  // change a default and persist
  const before = await api("/api/settings");
  const target = before.default_generation.resolution === "720p" ? "1080p" : "720p";
  await page.getByRole("radiogroup", { name: "Resolution" }).getByRole("radio", { name: target === "720p" ? "720p" : "1080p" }).click();
  await page.getByRole("button", { name: "Save" }).click();
  await waitFor(async () => (await api("/api/settings")).default_generation.resolution === target, { label: "settings saved" });
  check(true, "settings saved", target);
  await page.reload({ waitUntil: "domcontentloaded" });
  const radio = page.getByRole("radiogroup", { name: "Resolution" }).getByRole("radio", { name: target });
  await radio.waitFor();
  check((await radio.getAttribute("aria-checked")) === "true", "setting persisted after reload", target);
  // restore
  await page.getByRole("radiogroup", { name: "Resolution" }).getByRole("radio", { name: before.default_generation.resolution === "4k" ? "4K" : before.default_generation.resolution }).click();
  await page.getByRole("button", { name: "Save" }).click();
  await waitFor(async () => (await api("/api/settings")).default_generation.resolution === before.default_generation.resolution, { label: "settings restored" });
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- errors
phases.errors = async () => {
  const page = await newPage();
  await goto(page, "/");
  await page.getByRole("heading", { name: /Long videos into shorts/ }).waitFor();
  // invalid URL (client-side validation)
  const urlInput = page.getByRole("textbox", { name: "Video URL" });
  await urlInput.fill("not a url");
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  await page.getByText("Enter a valid http(s) video URL.").waitFor();
  check(true, "invalid URL message");
  // well-formed URL the backend rejects (invalid_url): the probe answers 4xx here, which the browser logs
  expectedFailure = (u, status) => String(u).includes("/api/sources/probe") && (status === undefined || (status >= 400 && status < 500));
  await urlInput.fill("https://www.youtube.com/watch?v=");
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  const invalid = page.getByRole("alert").filter({ hasText: "Invalid URL" });
  await invalid.waitFor({ timeout: 60_000 });
  check(true, "backend invalid_url error shown", (await invalid.innerText()).replace(/\s+/g, " "));
  await shot(page, "28-error-invalid-url");
  // unavailable YouTube video
  await urlInput.fill("https://www.youtube.com/watch?v=aaaaaaaaaaa");
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  const alert = page.getByRole("alert").filter({ hasText: /unavailable|private|removed/i });
  await alert.waitFor({ timeout: 90_000 });
  check(true, "unavailable video message", (await alert.innerText()).replace(/\s+/g, " "));
  await shot(page, "29-error-unavailable-video");
  expectedFailure = () => false;

  // backend down → UI says so → backend restarts → WebSocket reconnects and data refreshes
  if (!args["external-backend"]) {
    await goto(page, `/projects/${state.mainProject}`);
    await page.getByRole("tab", { name: /Clips/ }).waitFor();
    expectedFailure = (u) => /ERR_CONNECTION_REFUSED|Failed to load resource|WebSocket connection|127\.0\.0\.1:\d+\/api/.test(String(u));
    await stopBackend();
    await page.getByText("Backend offline").first().waitFor({ timeout: 20_000 });
    await page.getByRole("alert").filter({ hasText: "Backend not reachable" }).waitFor({ timeout: 20_000 });
    check(true, "backend-down banner shown (cached data stays visible)");
    await page.waitForTimeout(500);
    await shot(page, "30-backend-down");
    const page2 = await newPage();
    await goto(page2, "/library");
    await page2.getByText("Backend not reachable").first().waitFor({ timeout: 30_000 });
    check(true, "fresh page shows 'Backend not reachable' error state");
    await shot(page2, "31-backend-down-fresh-page");
    await startBackend();
    await page.getByText("Connected").first().waitFor({ timeout: 30_000 });
    await page.getByRole("alert").filter({ hasText: "Backend not reachable" }).waitFor({ state: "detached", timeout: 10_000 });
    check(true, "WebSocket reconnected after restart, banner gone");
    await page2.getByText("Backend not reachable").first().waitFor({ state: "detached", timeout: 30_000 });
    await page2.locator("article").first().waitFor({ timeout: 30_000 });
    check(true, "error page recovered after restart");
    await page.waitForTimeout(1000);
    expectedFailure = () => false;
    await shot(page, "32-backend-recovered");
    await page2.context().close();
  }
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- youtube
phases.youtube = async () => {
  const page = await newPage();
  await goto(page, "/");
  const urlInput = page.getByRole("textbox", { name: "Video URL" });
  await urlInput.fill("https://www.youtube.com/watch?v=R6MlUcmOul8");
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  const remove = page.getByRole("button", { name: "Remove source" });
  await remove.waitFor({ timeout: 90_000 });
  await page.waitForTimeout(800);
  await shot(page, "33-youtube-source-card");
  const probe = await api("/api/sources/probe", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ url: "https://www.youtube.com/watch?v=R6MlUcmOul8" }) });
  check(await page.getByText(probe.metadata.title).first().isVisible(), "source card shows the video title", probe.metadata.title);
  check(probe.rights.claimed_license === "creative_commons", "probe reports CC claimed in the description", probe.rights.claimed_license);
  const cc = page.getByRole("radio", { name: /Creative Commons/ });
  check(await cc.isEnabled(), "creative_commons basis allowed (license claimed in the description)");
  check(await generateBtn(page).isDisabled(), "Generate disabled before confirming rights");
  await page.getByRole("checkbox", { name: /I own this content or have permission/ }).check();
  await cc.click();
  await page.getByRole("button", { name: /Advanced settings/ }).click();
  await page.getByRole("radiogroup", { name: "Resolution" }).getByRole("radio", { name: "720p" }).click();
  await shot(page, "34-youtube-ready", { fullPage: true });
  await generateBtn(page).click();
  const id = await projectIdFromUrl(page);
  state.youtubeProject = id;
  saveState();
  // real download progress inside the import stage
  const importRow = page.getByRole("progressbar", { name: "Importing video progress" });
  const seen = new Set();
  await waitFor(async () => {
    const v = await importRow.getAttribute("aria-valuenow").catch(() => null);
    if (v !== null) seen.add(Number(v));
    return seen.size >= 3 && Math.max(...seen) > 5;
  }, { timeout: 5 * 60_000, interval: 300, label: "download progress" });
  check(true, "real download progress shown", [...seen].sort((a, b) => a - b).join(","));
  await shot(page, "35-youtube-downloading");
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await page.getByRole("button", { name: "Cancel job" }).click();
  await waitFor(async () => /cancelled/i.test(await page.locator("#progress-title").innerText()), { label: "download cancelled" });
  check((await latestJob(id)).status === "cancelled", "YouTube import cancelled");
  await shot(page, "36-youtube-cancelled");
  await page.context().close();
};

// ---------------------------------------------------------------------------------------------- mobile
phases.mobile = async () => {
  const page = await newPage(MOBILE, "mobile");
  const visit = async (p, name, wait) => {
    await goto(page, p);
    await wait();
    await page.waitForTimeout(900);
    await assertNoHorizontalOverflow(page, `${name} mobile`);
    await shot(page, `m-${name}`);
  };
  await visit("/", "dashboard", () => page.getByRole("heading", { name: /Long videos into shorts/ }).waitFor());
  await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("dialog").getByRole("link", { name: "Library", exact: true }).waitFor();
  await shot(page, "m-navigation");
  await page.keyboard.press("Escape");
  await visit(`/projects/${state.mainProject}`, "results", () => page.locator("article").first().waitFor());
  if (state.youtubeProject) await visit(`/projects/${state.youtubeProject}`, "processing-cancelled", () => page.locator("#progress-title").waitFor());
  await visit(`/projects/${state.mainProject}/clips/${state.editorClip}`, "editor", () => page.getByLabel("Live vertical preview").waitFor());
  await visit("/library", "library", () => page.locator("article").first().waitFor());
  await visit("/queue", "queue", () => page.getByRole("tablist", { name: "Filter jobs" }).waitFor());
  await visit("/settings", "settings", () => page.getByText("FFmpeg").first().waitFor());
  await visit("/projects", "projects", () => page.locator("a[href^='/projects/']").first().waitFor());
  // v2 screens
  await visit("/templates", "templates", () => page.getByRole("heading", { name: "Brand templates" }).first().waitFor());
  if (state.template) await visit(`/templates/${state.template}`, "template-editor", () => page.getByRole("heading", { name: "Watermark", exact: true }).waitFor());
  if (state.rangedProject) {
    await visit(`/projects/${state.rangedProject}`, "ranged-results", () => page.locator("article").first().waitFor());
    const first = (await api(`/api/projects/${state.rangedProject}/clips?sort=relevance`))[0];
    await page.getByRole("button", { name: `More actions for ${first.title}` }).click();
    await page.getByRole("menuitem", { name: /Publish texts/ }).click();
    await page.getByRole("dialog").filter({ hasText: "Publish texts" }).waitFor();
    await assertNoHorizontalOverflow(page, "publish dialog mobile");
    await shot(page, "m-publish-texts");
    await page.keyboard.press("Escape");
  }
  if (state.editorV2Clip) await visit(`/projects/${state.rangedProject}/clips/${state.editorV2Clip}`, "editor-v2", () => page.locator("[data-segment-id]").first().waitFor());
  await visit("/", "dashboard-batch", async () => {
    await page.getByRole("textbox", { name: "Video URL", exact: true }).fill("https://www.youtube.com/watch?v=R6MlUcmOul8");
    await page.getByRole("tab", { name: /Multiple URLs/ }).click();
    await page.getByRole("textbox", { name: /Video URLs/ }).waitFor();
  });
  await visit("/settings", "settings-appearance", async () => {
    await page.getByRole("radiogroup", { name: "Logo" }).scrollIntoViewIfNeeded();
  });
  await page.context().close();
};

// ============================================================================================== v2 helpers
const FFMPEG = existsSync("/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg") ? "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg" : "ffmpeg";
const FFPROBE = existsSync("/opt/homebrew/opt/ffmpeg-full/bin/ffprobe") ? "/opt/homebrew/opt/ffmpeg-full/bin/ffprobe" : "ffprobe";

function probeFile(file) {
  const out = execFileSync(FFPROBE, ["-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height:format=duration", "-of", "json", file]);
  return JSON.parse(out.toString());
}

/** Raw RGB24 pixels of one frame (optionally cropped: {x, y, w, h} in pixels of the decoded frame). */
function frameRGB(file, t, crop) {
  const vf = crop ? [`crop=${crop.w}:${crop.h}:${crop.x}:${crop.y}`] : [];
  return execFileSync(
    FFMPEG,
    ["-v", "error", "-ss", String(t), "-i", file, "-frames:v", "1", ...(vf.length ? ["-vf", vf.join(",")] : []), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
    { maxBuffer: 64 * 1024 * 1024 },
  );
}

function meanRGB(buf) {
  let r = 0;
  let g = 0;
  let b = 0;
  const n = buf.length / 3;
  for (let i = 0; i < buf.length; i += 3) {
    r += buf[i];
    g += buf[i + 1];
    b += buf[i + 2];
  }
  return [r / n, g / n, b / n].map((v) => Math.round(v));
}

/** Fraction of pixels that are clearly magenta (the test watermark colour, #FF00FF at ≥ 0.85 opacity). */
function magentaFraction(buf) {
  let hit = 0;
  for (let i = 0; i < buf.length; i += 3) if (buf[i] > 170 && buf[i + 2] > 170 && buf[i + 1] < 110) hit++;
  return hit / (buf.length / 3);
}

async function download(url, file) {
  const res = await fetch(url.startsWith("http") ? url : `${API}${url}`);
  if (!res.ok) throw new Error(`GET ${url} → ${res.status}`);
  writeFileSync(file, Buffer.from(await res.arrayBuffer()));
  return file;
}

const jsonInit = (method, body) => ({ method, headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
const segTotal = (segs) => segs.reduce((a, s) => a + (s.end - s.start), 0);
const parseClock = (s) => {
  const m = String(s).trim().match(/^(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)$/);
  return m ? (Number(m[1] ?? 0) * 60 + Number(m[2])) * 60 + Number(m[3]) : NaN;
};

/** Text of every document, script and stylesheet the page loaded (to grep the BUILT output for old names). */
async function loadedSources(page) {
  const urls = await page.evaluate(() => [
    location.href,
    ...[...document.querySelectorAll("script[src]")].map((s) => s.src),
    ...[...document.querySelectorAll('link[rel="stylesheet"]')].map((l) => l.href),
    ...performance.getEntriesByType("resource").map((e) => e.name).filter((u) => /\/_next\/static\/.*\.(js|css)$/.test(u)),
  ]);
  const unique = [...new Set(urls)].filter((u) => u.startsWith(FRONTEND));
  const out = [];
  for (const u of unique) out.push({ url: u, text: await (await fetch(u)).text() });
  return out;
}

/** Old product name anywhere in visible text or the built assets (the two legacy localStorage keys are migrated). */
const OLD_NAME = /clip[\s_-]?studio/gi;
const LEGACY_KEYS = new Set(["clipstudio-theme", "clipstudio-sidebar"]);

// ============================================================================================== branding
phases.branding = async () => {
  const page = await newPage();
  await goto(page, "/");
  await page.getByRole("heading", { name: /Long videos into shorts/ }).waitFor();
  check(/Clipper/.test(await page.title()), "document title says Clipper", await page.title());
  const hits = [];
  for (const p of ["/", "/settings", "/templates", "/library", "/queue", "/projects"]) {
    await goto(page, p);
    await page.waitForLoadState("networkidle").catch(() => {});
    const visible = await page.evaluate(() => `${document.title}\n${document.body.innerText}`);
    if (OLD_NAME.test(visible)) hits.push(`${p}: visible text`);
    OLD_NAME.lastIndex = 0;
    for (const { url, text } of await loadedSources(page)) {
      for (const m of text.matchAll(OLD_NAME)) {
        const around = text.slice(m.index, m.index + 20).toLowerCase();
        if (![...LEGACY_KEYS].some((k) => around.startsWith(k))) hits.push(`${url.replace(FRONTEND, "")}: …${text.slice(Math.max(0, m.index - 30), m.index + 30)}…`);
      }
    }
  }
  check(hits.length === 0, "no old product name in the UI or the built JS/CSS/HTML", hits.slice(0, 5).join(" | "));
  check(await page.getByText("Clipper", { exact: true }).first().isVisible(), "navigation wordmark reads Clipper");
  check(await page.getByRole("link", { name: "Templates", exact: true }).first().isVisible(), "Brand templates in the navigation");

  // ---- logo picker: every variant persists (AppSettings.logo_variant), swaps the navigation mark and the favicon
  await goto(page, "/settings");
  const picker = page.getByRole("radiogroup", { name: "Logo" });
  await picker.waitFor();
  const original = (await api("/api/settings")).logo_variant ?? "a";
  const favicon = () => page.evaluate(() => [...document.querySelectorAll('link[rel~="icon"]')].at(-1)?.getAttribute("href") ?? "");
  const shownMark = () =>
    page.evaluate(() => {
      const el = [...document.querySelectorAll("header .clipper-logo")].find((e) => getComputedStyle(e).display !== "none");
      return el?.getAttribute("data-variant") ?? null;
    });
  const favicons = new Map();
  for (const [v, name] of [["a", "Cut"], ["b", "Monogram"], ["c", "Reframe"], ["d", "Clip frame"]]) {
    await picker.getByRole("radio", { name: new RegExp(`^${name}|\\b${name}\\b`) }).click();
    await waitFor(async () => (await api("/api/settings")).logo_variant === v, { label: `logo ${v} saved`, timeout: 10_000 });
    // no attribute = the default variant "a"
    await waitFor(async () => ((await page.evaluate(() => document.documentElement.getAttribute("data-logo"))) ?? "a") === v, { label: `data-logo=${v}` });
    const fav = await favicon();
    favicons.set(v, fav);
    check(fav.startsWith("data:image/svg+xml"), `favicon swapped to variant ${v}`, fav.slice(0, 40));
    check((await shownMark()) === v, `navigation shows logo ${v} (${name})`, await shownMark());
    await shot(page, `logo-${v}-${name.toLowerCase().replace(/\s+/g, "-")}`, { clip: { x: 0, y: 0, width: 1440, height: 640 } });
  }
  check(new Set(favicons.values()).size === 4, "the 4 favicons are distinct");
  // the favicons themselves (as the browser tab draws them) at 16 / 32 / 64 px
  const favPage = await browser.newPage({ viewport: { width: 520, height: 300 } });
  await favPage.setContent(
    `<body style="margin:0;background:#202124;color:#ddd;font:13px system-ui;display:grid;grid-template-columns:repeat(4,1fr);gap:12px;padding:20px">${[...favicons]
      .map(([v, href]) => `<div style="display:flex;flex-direction:column;align-items:center;gap:10px"><b>${v}</b><img src="${href}" width="64" height="64"><img src="${href}" width="32" height="32"><img src="${href}" width="16" height="16"></div>`)
      .join("")}</body>`,
  );
  await favPage.screenshot({ path: path.join(SHOTS, "logo-favicons.png") });
  await favPage.close();
  // persisted across a reload (no flash: the inline script sets data-logo before hydration)
  await page.reload({ waitUntil: "domcontentloaded" });
  check((await page.evaluate(() => document.documentElement.getAttribute("data-logo"))) === "d", "logo choice survives a reload (first paint)");
  await picker.waitFor();
  check((await picker.getByRole("radio", { name: /Clip frame/ }).getAttribute("aria-checked")) === "true", "picker shows the saved logo after reload");
  await waitFor(async () => (await favicon()) === favicons.get("d"), { label: "favicon after reload" });
  check(true, "favicon restored after reload");
  // a fresh context (empty localStorage) gets the logo from the backend settings
  const fresh = await newPage();
  await goto(fresh, "/");
  await waitFor(async () => (await fresh.evaluate(() => document.documentElement.getAttribute("data-logo"))) === "d", { label: "logo in a fresh browser" });
  check(true, "a fresh browser picks up the saved logo from the backend");
  await fresh.context().close();
  // restore the original choice
  await api("/api/settings", jsonInit("PUT", { ...(await api("/api/settings")), logo_variant: original })).catch(async () => {
    await picker.getByRole("radio").nth(["a", "b", "c", "d"].indexOf(original)).click();
  });
  await page.context().close();
};

// ============================================================================================== ranges
phases.ranges = async () => {
  const video = args["full-video"];
  if (!video || !existsSync(video)) throw new Error("--full-video is required for the ranges phase");
  const page = await newPage();
  await goto(page, "/");
  await page.getByRole("heading", { name: /Long videos into shorts/ }).waitFor();
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Browse for a video file" }).click();
  await (await chooser).setFiles(video);
  await waitFor(async () => (await page.getByRole("button", { name: "Remove file" }).count()) > 0, { label: "full upload done", timeout: 5 * 60_000 });
  const toggle = page.getByRole("switch", { name: /Process only part of the video/ });
  await toggle.waitFor();
  check((await toggle.getAttribute("aria-checked")) === "false", "range selection is off by default");
  await toggle.click();
  const track = page.getByRole("group", { name: /Video timeline/ });
  await track.waitFor();
  // storyboard thumbnails (local upload: FFmpeg) or a graceful "no thumbnails" state
  const thumbs = track.locator("img");
  const sb = await waitFor(
    async () => {
      if ((await thumbs.count()) > 0) return "thumbs";
      if (await page.getByText(/Thumbnails unavailable/).isVisible().catch(() => false)) return "unavailable";
      if (await track.getByText("No thumbnails").isVisible().catch(() => false)) return "none";
      return false;
    },
    { timeout: 120_000, label: "storyboard" },
  );
  if (sb === "thumbs") {
    await waitFor(async () => (await thumbs.evaluateAll((els) => els.filter((i) => i.complete && i.naturalWidth > 0).length)) === (await thumbs.count()), { label: "thumbnails loaded" });
    check(true, "storyboard thumbnails shown", `${await thumbs.count()} frames`);
  } else check(true, "storyboard: graceful no-thumbnails state", sb);
  // hover scrub shows a frame + time
  const tb = await track.boundingBox();
  await page.mouse.move(tb.x + tb.width * 0.3, tb.y + tb.height / 2);
  await page.waitForTimeout(250);
  await shot(page, "r1-range-picker-hover");
  // drag on the timeline to create a range, then a second one
  const dragRange = async (f0, f1) => {
    await page.mouse.move(tb.x + tb.width * f0, tb.y + tb.height / 2);
    await page.mouse.down();
    for (let i = 1; i <= 10; i++) await page.mouse.move(tb.x + tb.width * (f0 + ((f1 - f0) * i) / 10), tb.y + tb.height / 2);
    await page.mouse.up();
  };
  await dragRange(0.08, 0.17);
  await dragRange(0.5, 0.6);
  const rows = page.getByRole("list", { name: "Selected ranges" }).getByRole("listitem");
  await waitFor(async () => (await rows.count()) === 2, { label: "two ranges from dragging" });
  check(true, "dragging on the timeline creates ranges");
  // exact values through the inputs (original video time)
  const setTime = async (label, value) => {
    const input = page.getByRole("textbox", { name: label });
    await input.fill(value);
    await input.press("Enter");
    await page.waitForTimeout(150);
  };
  await setTime("Range 1 start time", "01:10");
  await setTime("Range 1 end time", "02:10");
  await setTime("Range 2 start time", "06:30");
  await setTime("Range 2 end time", "07:30");
  const summary = await page.getByText(/selected of/).innerText();
  check(/02:00\s+selected of\s+12:1\d in 2 ranges/.test(summary) && /saves ~\d+% processing/.test(summary), "selection summary (total + saving)", summary);
  await shot(page, "r2-two-ranges", { fullPage: true });
  await page.getByRole("checkbox", { name: /I own this content or have permission/ }).check();
  await page.getByRole("radio", { name: /Creative Commons/ }).click();
  await page.getByLabel(/^Note/).fill("Tears of Steel (CC BY 3.0) — Blender Foundation, mango.blender.org");
  await page.getByRole("button", { name: /Advanced settings/ }).click();
  await page.getByRole("radiogroup", { name: "Number of clips" }).getByRole("radio", { name: "3" }).click();
  await generateBtn(page).click();
  const id = await projectIdFromUrl(page);
  state.rangedProject = id;
  saveState();
  const project = await api(`/api/projects/${id}`);
  check(JSON.stringify(project.settings.ranges) === JSON.stringify([{ start: 70, end: 130 }, { start: 390, end: 450 }]), "ranges stored (original time)", JSON.stringify(project.settings.ranges));
  // processing view notes that only the ranges are imported
  await page.getByText(/Only the 2 selected ranges/).first().waitFor({ timeout: 30_000 });
  check(true, "processing view explains that only the ranges are imported");
  await shot(page, "r3-ranged-processing");
  await page.getByRole("tab", { name: /Clips/ }).waitFor({ timeout: 15 * 60_000 });
  const done = await api(`/api/projects/${id}`);
  const maps = done.source_ranges ?? [];
  check(maps.length === 2 && Math.abs(maps[0].orig_start - 70) < 0.5 && Math.abs(maps[1].orig_start - 390) < 0.5, "source_ranges measured for the 2 pieces", JSON.stringify(maps.map((m) => [m.work_start, m.orig_start, m.duration ?? m.work_end])));
  const media = done.media_info ?? done.source?.media_info;
  if (media?.duration) check(media.duration < 125, "only the selected parts were imported (work media ≈ 2 min)", media.duration);
  // cards show ORIGINAL timestamps (inside 01:10–02:10 or 06:30–07:30), not work time
  const cards = page.locator("article");
  await cards.first().waitFor();
  const stamps = await page.locator('article [title^="Time in the original video"]').allInnerTexts();
  const clips = await api(`/api/projects/${id}/clips`);
  check(stamps.length === clips.length && stamps.length > 0, "every card shows an original-video timestamp", stamps.join(" | "));
  const inRanges = (t) => (t >= 69 && t <= 131) || (t >= 389 && t <= 451);
  const parsed = stamps.map((s) => s.split("–").map((x) => parseClock(x.replace(/\s/g, ""))));
  check(parsed.every(([a, b]) => inRanges(a) && inRanges(b)), "card timestamps lie inside the selected ranges", JSON.stringify(parsed));
  check(clips.some((c) => c.start < 69), "API clip times are in work time (proves the cards translate them)", clips.map((c) => c.start.toFixed(1)).join(","));
  await page.waitForTimeout(600);
  await shot(page, "r4-ranged-results");
  await page.context().close();
};

// ============================================================================================== templates
phases.templates = async () => {
  const dir = args["assets-dir"];
  const wm = dir && path.join(dir, "clipper-watermark.png");
  const intro = dir && path.join(dir, "clipper-intro.png");
  if (!wm || !existsSync(wm) || !existsSync(intro)) throw new Error("--assets-dir with clipper-watermark.png and clipper-intro.png is required");
  const page = await newPage();
  await goto(page, "/templates");
  await page.getByRole("heading", { name: "Brand templates" }).first().waitFor();
  await page.waitForTimeout(500);
  await shot(page, "t1-templates-list");
  await page.getByRole("link", { name: /New template/ }).first().click();
  await page.waitForURL(/\/templates\/new$/);
  const name = `Clipper brand ${new Date().toISOString().slice(11, 19)}`;
  await page.getByLabel("Name", { exact: true }).fill(name);
  const card = (title) => page.locator("section").filter({ has: page.getByRole("heading", { name: title, exact: true }) }).last();
  // watermark upload (real PUT /api/assets with progress)
  const wmCard = card("Watermark");
  await wmCard.locator('input[type="file"]').setInputFiles(wm);
  await wmCard.getByText(/Image · 400×160/).waitFor({ timeout: 30_000 });
  check(true, "watermark PNG uploaded and selected");
  await wmCard.getByRole("radio", { name: "Top right" }).waitFor();
  check((await wmCard.getByRole("radio", { name: "Top right" }).getAttribute("aria-checked")) === "true", "watermark defaults to top right");
  // intro image
  const introCard = card("Intro & outro");
  await introCard.locator('input[type="file"]').first().setInputFiles(intro);
  await introCard.getByText(/Image · 1080×1920/).first().waitFor({ timeout: 30_000 });
  check(true, "intro image uploaded and selected");
  const preview = page.getByRole("img", { name: /Preview of the .* style/ });
  check(await preview.locator("img").count() >= 1, "template preview draws the watermark");
  await page.waitForTimeout(400);
  await shot(page, "t2-template-editor", { fullPage: true });
  await page.getByRole("button", { name: "Create template" }).click();
  const tpl = await waitFor(async () => (await api("/api/templates")).find((t) => t.name === name), { label: "template created" });
  check(!!tpl.watermark?.asset_id && tpl.watermark.position === "top_right" && !!tpl.intro?.asset_id && tpl.intro.duration === 2, "template stored with watermark + intro", JSON.stringify({ wm: tpl.watermark, intro: tpl.intro }));
  state.template = tpl.id;
  saveState();
  await goto(page, "/templates");
  await page.getByText(name).first().waitFor();
  await page.waitForTimeout(400);
  await shot(page, "t3-templates-list-filled");

  // apply to two clips of the ranged project from the results selection bar
  const pid = state.rangedProject ?? state.mainProject;
  const clips = await api(`/api/projects/${pid}/clips?sort=relevance`);
  await goto(page, `/projects/${pid}`);
  await page.locator("article").first().waitFor();
  const targets = clips.slice(0, Math.min(2, clips.length));
  for (const c of targets) await page.getByRole("checkbox", { name: `Select ${c.title}` }).check();
  const bar = page.getByRole("toolbar", { name: "Selected clips actions" });
  await bar.getByRole("button", { name: /Apply template/ }).click();
  await page.getByRole("menuitem", { name: new RegExp(name) }).click();
  await waitFor(async () => {
    const cs = await api(`/api/projects/${pid}/clips`);
    return targets.every((t) => cs.find((c) => c.id === t.id)?.template_id === tpl.id);
  }, { label: "template applied" });
  check(true, `template applied to ${targets.length} clips from the selection bar`);
  state.templateClip = targets[0].id;
  saveState();
  await shot(page, "t4-template-applied");
  // the editor's live preview shows the watermark where FFmpeg will burn it
  await goto(page, `/projects/${pid}/clips/${targets[0].id}`);
  const wmLayer = page.locator("[data-live-preview] [data-watermark-layer]");
  await wmLayer.waitFor({ timeout: 30_000 });
  const lb = await page.locator("[data-live-preview]").boundingBox();
  const wb = await wmLayer.boundingBox();
  const rel = { x: (wb.x - lb.x) / lb.width, y: (wb.y - lb.y) / lb.height, w: wb.width / lb.width };
  check(Math.abs(rel.w - 0.18) < 0.01 && Math.abs(rel.x - (1 - 0.04 - 0.18)) < 0.01 && Math.abs(rel.y - (0.04 * lb.width) / lb.height) < 0.01, "live preview places the watermark like the renderer (top right, 18 % wide, 4 % margin)", JSON.stringify(rel));
  await page.context().close();
};

// ============================================================================================== editor v2
phases.editor_v2 = async () => {
  const pid = state.rangedProject ?? state.mainProject;
  const clipId = state.templateClip ?? (await api(`/api/projects/${pid}/clips?sort=relevance`))[0].id;
  state.editorV2Clip = clipId;
  saveState();
  const page = await newPage();
  const patches = [];
  page.on("request", (r) => {
    if (r.method() === "PATCH" && r.url().endsWith(`/api/clips/${clipId}`)) patches.push(JSON.parse(r.postData() ?? "{}"));
  });
  await goto(page, `/projects/${pid}/clips/${clipId}`);
  const segs = page.locator("[data-segment-id]");
  await segs.first().waitFor({ timeout: 60_000 });
  await page.waitForTimeout(1200);
  const segIds = () => segs.evaluateAll((els) => els.map((e) => e.getAttribute("data-segment-id")));
  const outTime = async () => parseClock(await page.getByTestId("time-display").locator("span").first().innerText());
  const total = async () => parseClock((await page.getByTestId("time-display").locator("span").nth(1).innerText()).replace("/", ""));
  const clickSegAt = async (i, frac) => {
    const b = await segs.nth(i).boundingBox();
    await page.mouse.click(b.x + b.width * frac, b.y + b.height * 0.7);
  };
  const status = page.locator("header [role=status]");
  const saved = async (label) =>
    waitFor(async () => /saved/i.test(await status.innerText()) && !/Unsaved|Saving/i.test(await status.innerText()), { label: `autosave (${label})`, timeout: 20_000 });
  const initial = await api(`/api/clips/${clipId}`);
  // reset to one segment (the AI may have produced several from silences): makes the run deterministic
  if (initial.segments.length !== 1 || initial.overlays.length || initial.zooms.length) {
    const s0 = initial.segments[0];
    await api(`/api/clips/${clipId}`, jsonInit("PATCH", { segments: [{ ...s0, end: Math.min(s0.start + 18, initial.segments.at(-1).end) }], overlays: [], zooms: [] }));
    await page.reload({ waitUntil: "domcontentloaded" });
    await segs.first().waitFor({ timeout: 60_000 });
    await page.waitForTimeout(1200);
  }
  const T0 = await total();
  check((await segs.count()) === 1, "editor loads the clip as one segment", `total ${T0}s`);
  await shot(page, "e2-editor-v2");

  // ---- split (S) twice, delete the middle (ripple), drag to reorder
  await clickSegAt(0, 0.33);
  await page.keyboard.press("s");
  await page.waitForTimeout(200);
  await clickSegAt(1, 0.5);
  await page.keyboard.press("s");
  await page.waitForTimeout(200);
  check((await segs.count()) === 3 && Math.abs((await total()) - T0) < 0.02, "split twice with S keeps the duration", `${await segs.count()} segments, ${await total()} s`);
  const three = await segIds();
  await clickSegAt(1, 0.5);
  await page.keyboard.press("Delete");
  await page.waitForTimeout(200);
  const two = await segIds();
  const T1 = await total();
  check(two.length === 2 && two[0] === three[0] && two[1] === three[2] && T1 < T0 - 1, "delete the middle segment (ripple)", `${T0} → ${T1} s`);
  {
    const b1 = await segs.nth(0).boundingBox();
    const b2 = await segs.nth(1).boundingBox();
    await page.mouse.move(b2.x + b2.width / 2, b2.y + b2.height / 2);
    await page.mouse.down();
    for (let k = 1; k <= 12; k++) await page.mouse.move(b2.x + b2.width / 2 - ((b2.x + b2.width / 2 - (b1.x + 4)) * k) / 12, b2.y + b2.height / 2);
    await page.mouse.up();
    await page.waitForTimeout(300);
  }
  const reordered = await segIds();
  check(reordered[0] === two[1] && reordered[1] === two[0], "drag a segment to reorder", reordered.join(","));
  await shot(page, "e3-cuts-reordered");

  // ---- add a fragment from a transcript sentence (F), at the end
  await page.keyboard.press("Escape");
  await page.keyboard.press("f");
  const dialog = page.getByRole("dialog");
  await dialog.waitFor();
  await dialog.getByRole("list", { name: "Transcript sentences" }).getByRole("button").nth(2).click();
  await dialog.getByText("At the end").click();
  await page.waitForTimeout(300);
  await shot(page, "e4-fragment-dialog");
  await dialog.getByRole("button", { name: "Add fragment" }).click();
  await dialog.waitFor({ state: "hidden" });
  await page.waitForTimeout(200);
  check((await segs.count()) === 3, "add a fragment from a transcript sentence", `total ${await total()} s`);

  // ---- transition on the first cut
  await page.locator('[data-transition-index="1"]').click();
  await page.getByRole("radiogroup", { name: "Transition type" }).getByRole("radio", { name: /Fade to black/ }).click();
  await page.waitForTimeout(250);
  await shot(page, "e5-transition-popover");
  await page.keyboard.press("Escape");
  check(/Fade to black/.test((await page.locator('[data-transition-index="1"]').getAttribute("aria-label")) ?? ""), "transition chosen from the cut chip");
  await saved("cuts");

  // ---- hook text: add, edit, AI suggest, remove, undo
  await page.getByRole("tab", { name: "Text" }).click();
  await page.getByRole("button", { name: /^Hook$/ }).first().click();
  const texts = page.getByRole("list", { name: "Texts" }).getByRole("listitem");
  await waitFor(async () => (await texts.count()) === 1, { label: "hook added" });
  const area = page.getByRole("tabpanel").locator("textarea").first();
  await area.fill("Nobody saw *this* coming");
  await area.press("Tab");
  await saved("hook text");
  let srv = await api(`/api/clips/${clipId}`);
  check(srv.overlays.length === 1 && srv.overlays[0].kind === "hook" && srv.overlays[0].text === "Nobody saw *this* coming" && srv.overlays[0].start === 0, "hook text edited and saved", JSON.stringify(srv.overlays.map((o) => [o.kind, o.text, o.start, o.end])));
  await page.waitForTimeout(300);
  await shot(page, "e6-hook-edited");
  await page.getByRole("button", { name: /Generate hook with AI/ }).click();
  const sugg = page.getByRole("list", { name: "Hook suggestions" });
  await sugg.waitFor({ timeout: 180_000 });
  const aiText = (await sugg.getByRole("listitem").first().locator("span").first().innerText()).trim();
  await sugg.getByRole("listitem").first().getByRole("button").click();
  await saved("ai hook");
  srv = await api(`/api/clips/${clipId}`);
  check(srv.overlays.length === 1 && srv.overlays[0].origin === "ai" && srv.overlays[0].text === aiText && aiText.split(/\s+/).length <= 8, "AI hook suggestion replaces the hook (≤ 8 words)", JSON.stringify(aiText));
  await shot(page, "e7-ai-hook");
  await page.getByRole("button", { name: /Remove AI hook/ }).click();
  await saved("hook removed");
  check((await api(`/api/clips/${clipId}`)).overlays.length === 0, "remove the AI hook");
  await page.locator("body").click({ position: { x: 5, y: 5 } }).catch(() => {});
  await page.keyboard.press("Meta+z");
  await saved("undo remove");
  check((await api(`/api/clips/${clipId}`)).overlays.length === 1, "undo (⌘Z) brings the hook back");

  // ---- zooms: at the playhead + AI suggestions
  await page.getByRole("tab", { name: "Zoom" }).click();
  await clickSegAt(0, 0.4);
  await page.getByRole("button", { name: /At playhead/ }).click();
  const zooms = page.getByRole("list", { name: "Zooms" });
  await waitFor(async () => (await zooms.getByRole("listitem").count()) === 1, { label: "zoom added" });
  check(true, "add a zoom at the playhead");
  await page.getByRole("button", { name: /Suggest zooms with AI/ }).click();
  const sug = page.getByRole("list", { name: "Suggested zooms" });
  const none = page.getByText("No zoom suggested");
  await Promise.race([sug.waitFor({ timeout: 180_000 }), none.waitFor({ timeout: 180_000 })]);
  if (await sug.isVisible()) {
    const n = await sug.getByRole("listitem").count();
    await page.waitForTimeout(200);
    await shot(page, "e8-ai-zooms");
    await page.getByRole("button", { name: /^Add \d+ selected$/ }).click();
    await page.waitForTimeout(300);
    check((await zooms.getByRole("listitem").count()) >= 1, "AI zoom suggestions reviewed and added", `${n} suggested → ${await zooms.getByRole("listitem").count()} zooms`);
  } else check(true, "AI zooms: none suggested (reported to the user)");
  await saved("zooms");

  // ---- undo / redo through autosaves
  const zc = await zooms.getByRole("listitem").count();
  const before = await segIds();
  await page.locator("body").click({ position: { x: 5, y: 5 } }).catch(() => {});
  await page.keyboard.press("Meta+z");
  await page.waitForTimeout(200);
  check((await zooms.getByRole("listitem").count().catch(() => 0)) < zc, "undo (⌘Z) reverts the last zoom");
  await page.keyboard.press("Meta+Shift+z");
  await page.waitForTimeout(200);
  check((await zooms.getByRole("listitem").count()) === zc, "redo (⇧⌘Z) restores it");
  await saved("redo");
  const undoBtn = page.getByRole("toolbar", { name: "Edit tools" }).getByRole("button", { name: "Undo" });
  const redoBtn = page.getByRole("toolbar", { name: "Edit tools" }).getByRole("button", { name: "Redo" });
  let steps = 0;
  while (steps < 40 && (await segIds()).length !== 1 && (await undoBtn.isEnabled())) {
    await undoBtn.click();
    steps++;
    await page.waitForTimeout(60);
  }
  check((await segIds()).length === 1 && Math.abs((await total()) - T0) < 0.02, "toolbar undo walks back to the original cut", `${steps} steps`);
  while (await redoBtn.isEnabled()) await redoBtn.click();
  await page.waitForTimeout(200);
  check(JSON.stringify(await segIds()) === JSON.stringify(before), "toolbar redo re-applies everything");
  await saved("after redo");

  // ---- persistence after reload
  const savedClip = await api(`/api/clips/${clipId}`);
  const T2 = await total();
  await page.reload({ waitUntil: "domcontentloaded" });
  await segs.first().waitFor({ timeout: 60_000 });
  await page.waitForTimeout(1000);
  check(JSON.stringify(await segIds()) === JSON.stringify(before) && Math.abs((await total()) - T2) < 0.02, "segments + duration persist after reload", `${T2} s`);
  check(savedClip.overlays.length === 1 && savedClip.zooms.length >= 1 && savedClip.segments[1]?.transition_in?.type === "fade_black", "server holds hook + zooms + transition", `${savedClip.overlays.length} overlays, ${savedClip.zooms.length} zooms`);
  check(patches.some((p) => p.segments) && patches.some((p) => p.overlays) && patches.some((p) => p.zooms), "autosave PATCHes carry segments / overlays / zooms", `${patches.length} PATCHes`);
  check(Math.abs(savedClip.duration - segTotal(savedClip.segments)) < 0.01, "ClipRead.duration = sum of segments", `${savedClip.duration} vs ${segTotal(savedClip.segments).toFixed(3)}`);

  // ---- render preview → parity with the live preview (watermark included)
  const previewResp = page.waitForResponse((r) => r.url().endsWith(`/api/clips/${clipId}/preview`) && r.request().method() === "POST");
  await page.getByRole("button", { name: /Render preview/ }).first().click();
  const pj = await (await previewResp).json();
  await waitJob(pj.id, ["succeeded"], 5 * 60_000);
  const rendered = await waitFor(async () => {
    const c = await api(`/api/clips/${clipId}`);
    return c.preview_url && !c.preview_stale ? c : false;
  }, { label: "fresh preview", timeout: 30_000 });
  check(true, "render preview job succeeded");
  const prevFile = await download(rendered.preview_url, path.join(OUT, "v2-preview.mp4"));
  const pp = probeFile(prevFile);
  const pv = pp.streams.find((s) => s.codec_type === "video");
  check(Math.abs(Number(pp.format.duration) - segTotal(rendered.segments)) < 0.15, "preview duration = sum of segments (no intro in previews)", `${Number(pp.format.duration).toFixed(3)} vs ${segTotal(rendered.segments).toFixed(3)}`);
  // watermark burned top-right: sample the magenta strip of the test PNG (x 25..55, y 25..135 of 400×160)
  const tplData = rendered.template_id ? await api(`/api/templates/${rendered.template_id}`) : null;
  if (tplData?.watermark) {
    const W = pv.width;
    const w = Math.round(tplData.watermark.scale * W);
    const m = Math.round(tplData.watermark.margin * W);
    const left = W - m - w;
    const top = m;
    const crop = { x: left + Math.round((w * 25) / 400), y: top + Math.round((w * 25) / 400), w: Math.max(2, Math.round((w * 30) / 400)), h: Math.max(2, Math.round((w * 100) / 400)) };
    const frac = magentaFraction(frameRGB(prevFile, 1.5, crop));
    check(frac > 0.9, "rendered preview shows the template watermark (top right)", `${(frac * 100).toFixed(0)} % magenta in ${JSON.stringify(crop)} of ${W}×${pv.height}`);
  }
  // UI parity: same paused output time in Live and Rendered modes, inside the 2nd segment, after the hook
  await page.getByRole("radiogroup", { name: "Preview mode" }).getByRole("radio", { name: "Rendered" }).waitFor();
  await page.getByRole("tab", { name: "Clip" }).click();
  const hookEnd = rendered.overlays[0]?.end ?? 0;
  const offs = rendered.segments.map((_, i) => segTotal(rendered.segments.slice(0, i)));
  const tTarget = Math.max(hookEnd + 0.5, offs[1] + Math.min(1.5, (rendered.segments[1].end - rendered.segments[1].start) / 2));
  const frameBox = await page.locator("[data-live-preview]").boundingBox();
  const seekTo = async (t) => {
    const b = await segs.nth(0).boundingBox();
    const last = await segs.nth((await segs.count()) - 1).boundingBox();
    const x = b.x + ((last.x + last.width - b.x) * t) / segTotal(rendered.segments);
    await page.mouse.click(x, b.y + b.height * 0.7);
    await page.keyboard.press("Escape");
  };
  const modes = page.getByRole("radiogroup", { name: "Preview mode" });
  await modes.getByRole("radio", { name: "Live" }).click();
  await seekTo(tTarget);
  await page.waitForTimeout(1500);
  const tLive = await outTime();
  const liveShot = await shot(page, "e9-preview-live", { clip: frameBox });
  await modes.getByRole("radio", { name: "Rendered" }).click();
  await page.getByLabel("Rendered preview").waitFor({ timeout: 20_000 });
  await waitFor(async () => (await videoState(page.getByLabel("Rendered preview"))).ready >= 2, { label: "rendered preview loaded" });
  await page.waitForTimeout(1500);
  const renderedShot = await shot(page, "e10-preview-rendered", { clip: (await page.getByLabel("Rendered preview").boundingBox()) ?? frameBox });
  const diff = await imageDiff(page, liveShot, renderedShot);
  check(diff < 30, "live preview ≈ rendered preview (same output time)", `mean abs diff ${diff.toFixed(1)} at t=${tLive}s`);
  await modes.getByRole("radio", { name: "Live" }).click();

  // ---- export (UI): 1080×1920, intro from the template + segments
  await page.getByRole("tab", { name: "Export" }).click();
  await page.getByRole("checkbox", { name: /I reviewed this clip/ }).check();
  await saved("reviewed");
  const exportResp = page.waitForResponse((r) => r.url().endsWith(`/api/clips/${clipId}/export`) && r.request().method() === "POST");
  await page.getByRole("button", { name: /Export MP4/ }).click();
  const ej = await (await exportResp).json();
  await waitJob(ej.id, ["succeeded"], 6 * 60_000);
  const dl = page.getByRole("link", { name: "Download" });
  await dl.waitFor({ timeout: 30_000 });
  await shot(page, "e11-export-ready");
  const expFile = await download(await dl.getAttribute("href"), path.join(OUT, "v2-export.mp4"));
  const ep = probeFile(expFile);
  const ev = ep.streams.find((s) => s.codec_type === "video");
  const ea = ep.streams.find((s) => s.codec_type === "audio");
  const introDur = tplData?.intro ? tplData.intro.duration : 0;
  const expected = segTotal(rendered.segments) + introDur;
  check(ev?.width === 1080 && ev?.height === 1920 && ev.codec_name === "h264" && ea?.codec_name === "aac", "export is 1080×1920 H.264 + AAC", `${ev?.width}×${ev?.height}`);
  check(Math.abs(Number(ep.format.duration) - expected) < 0.15, "export duration = intro + sum of segments", `${Number(ep.format.duration).toFixed(3)} vs ${expected.toFixed(3)} (intro ${introDur} s)`);
  if (introDur) {
    const [r, g, b] = meanRGB(frameRGB(expFile, 0.5, { x: 100, y: 100, w: 880, h: 400 }));
    check(r < 70 && g > 120 && b > 190, "export starts with the template intro (blue card)", `mean rgb ${r},${g},${b}`);
  }
  await page.context().close();
};

// ============================================================================================== publish texts
phases.publish = async () => {
  const pid = state.rangedProject ?? state.mainProject;
  const page = await newPage();
  await page.context().grantPermissions(["clipboard-read", "clipboard-write"], { origin: FRONTEND });
  await goto(page, `/projects/${pid}`);
  await page.locator("article").first().waitFor();
  const clips = await api(`/api/projects/${pid}/clips?sort=relevance`);
  const target = clips.find((c) => !c.publish?.generated) ?? clips[0];
  const card = page.locator("article").filter({ hasText: target.title }).first();
  await card.getByRole("button", { name: `More actions for ${target.title}` }).click();
  await page.getByRole("menuitem", { name: /Publish texts/ }).click();
  const dialog = page.getByRole("dialog").filter({ hasText: "Publish texts" });
  await dialog.waitFor();
  await dialog.getByRole("button", { name: /Generate with AI|Regenerate with AI/ }).click();
  await dialog.getByRole("status").filter({ hasText: /local language model/ }).waitFor({ timeout: 10_000 }).catch(() => {});
  const title = dialog.getByRole("textbox", { name: "Title" });
  await waitFor(async () => (await title.inputValue()).trim().length > 0 && !(await dialog.getByRole("button", { name: /Generating/ }).count()), { label: "publish texts generated", timeout: 240_000 });
  const gen = await api(`/api/clips/${target.id}`);
  check(gen.publish?.generated && gen.publish.youtube.title && gen.publish.tiktok.caption && gen.publish.instagram.caption, "AI generated texts for YouTube / TikTok / Instagram", JSON.stringify(gen.publish?.youtube?.title));
  await page.waitForTimeout(300);
  await shot(page, "p1-publish-generated");
  // edit + save
  const newTitle = `${gen.publish.youtube.title.slice(0, 60)} | Clipper`;
  await title.fill(newTitle);
  await dialog.getByRole("button", { name: "Save" }).click();
  await waitFor(async () => (await api(`/api/clips/${target.id}`)).publish?.youtube?.title === newTitle, { label: "publish texts saved" });
  const after = await api(`/api/clips/${target.id}`);
  check(after.publish.edited === true, "edited publish texts saved (marked edited)");
  // copy: the clipboard receives caption + hashtags
  await dialog.getByRole("button", { name: "Copy description" }).click();
  const clip = await page.evaluate(() => navigator.clipboard.readText());
  check(clip.includes(after.publish.youtube.caption.slice(0, 30)) && after.publish.youtube.hashtags.every((h) => clip.includes(h.replace(/^#?/, "#"))), "copy puts caption + hashtags on the clipboard", clip.slice(0, 80).replace(/\s+/g, " "));
  await dialog.getByRole("tab", { name: /TikTok/ }).click();
  await page.waitForTimeout(250);
  await shot(page, "p2-publish-tiktok");
  await dialog.getByRole("button", { name: "Close" }).last().click();
  await dialog.waitFor({ state: "hidden" });
  check(await card.getByRole("button", { name: /Texts/ }).isVisible(), "card shows the Texts badge");

  // per-project generation (job kind publish_texts)
  const jobResp = page.waitForResponse((r) => r.url().endsWith(`/api/projects/${pid}/publish-texts`) && r.request().method() === "POST");
  await page.getByRole("button", { name: /Publish texts for all/ }).click();
  const confirm = page.getByRole("alertdialog");
  if (await confirm.isVisible().catch(() => false)) await confirm.getByRole("button").last().click();
  const job = await (await jobResp).json();
  check(job.kind === "publish_texts", "per-project publish texts job queued", job.kind);
  await page.getByRole("button", { name: /Writing publish texts/ }).waitFor({ timeout: 10_000 }).catch(() => {});
  await shot(page, "p3-publish-all-running");
  await waitJob(job.id, ["succeeded"], 10 * 60_000);
  const all = await api(`/api/projects/${pid}/clips`);
  check(all.every((c) => c.publish?.generated), "every clip of the project has publish texts", `${all.filter((c) => c.publish?.generated).length}/${all.length}`);
  check((await api(`/api/clips/${target.id}`)).publish.youtube.title === newTitle, "per-project generation keeps the user's edited texts");
  await waitFor(async () => (await page.locator("article").getByRole("button", { name: /Texts/ }).count()) === all.length, { label: "Texts badges" });
  await page.waitForTimeout(300);
  await shot(page, "p4-publish-all-done");
  await page.context().close();
};

// ============================================================================================== batch URLs
phases.batch = async () => {
  const urls = ["https://www.youtube.com/watch?v=R6MlUcmOul8", "https://www.youtube.com/watch?v=aqz-KE-bpKQ", "https://www.youtube.com/watch?v=00000000000"];
  const page = await newPage();
  await goto(page, "/");
  expectedFailure = (u, status) => String(u).includes("/api/sources/probe") && (status === undefined || (status >= 400 && status < 500));
  const input = page.getByRole("textbox", { name: "Video URL", exact: true });
  await input.fill("https://example.com/previous");
  await input.press("ControlOrMeta+a");
  await input.evaluate((input, links) => {
    const clipboardData = new DataTransfer();
    clipboardData.setData("text/plain", links.join("\n"));
    input.dispatchEvent(new ClipboardEvent("paste", { bubbles: true, cancelable: true, clipboardData }));
  }, urls);
  const rows = page.locator("li").filter({ has: page.getByRole("button", { name: /^Remove / }) });
  await waitFor(async () => (await rows.count()) === 3, { label: "3 batch rows" });
  await waitFor(async () => !(await page.getByText(/Checking video…|Waiting…/).count()), { label: "batch probes", timeout: 180_000 });
  const ready = await rows.filter({ hasText: "Ready" }).count();
  const bad = rows.filter({ hasText: /unavailable|private|removed|Invalid|not found|Couldn/i });
  check(ready === 2, "two valid videos ready", `${ready} ready`);
  check((await bad.count()) === 1, "the invalid URL shows an error", (await bad.first().innerText().catch(() => "")).replace(/\s+/g, " "));
  expectedFailure = () => false;
  await page.getByRole("checkbox", { name: /I own this content or have permission|I own these videos|permission/ }).first().check();
  await page.getByRole("radio", { name: /Creative Commons/ }).click();
  await page.waitForTimeout(300);
  await shot(page, "b1-batch-ready", { fullPage: true });
  const gen = page.getByRole("button", { name: /Generate 2 projects/ });
  check(await gen.isEnabled(), "Generate 2 projects enabled (invalid URL left out)");
  const created = page.waitForResponse((r) => r.url().endsWith("/api/projects/batch") && r.request().method() === "POST");
  await gen.click();
  const result = await (await created).json();
  check(result.projects.length === 2, "batch created 2 projects", JSON.stringify(result.errors));
  await page.waitForURL(/\/queue$/);
  check(true, "redirected to the queue");
  state.batchProjects = result.projects.map((p) => p.id);
  saveState();
  // wait until the first one is really importing, then cancel both from the queue
  const jobOf = async (pid) => (await api(`/api/projects/${pid}`)).last_job;
  await waitFor(async () => (await jobOf(result.projects[0].id))?.status === "running", { label: "first batch project running", timeout: 10 * 60_000 });
  await page.waitForTimeout(1500);
  await shot(page, "b2-batch-queue");
  for (const p of result.projects) {
    const j = await waitFor(async () => (await jobOf(p.id)) ?? false, { label: `job of ${p.id}` });
    log("batch job", j.title, j.status);
    if (!["running", "queued"].includes(j.status)) continue;
    const row = page.getByRole("row").filter({ hasText: j.title }).first();
    await row.getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("button", { name: "Cancel job" }).click();
    await waitJob(j.id, ["cancelled"], 60_000);
  }
  const finals = await Promise.all(result.projects.map((p) => jobOf(p.id)));
  check(finals.every((j) => j?.status === "cancelled"), "both batch jobs cancelled from the queue", finals.map((j) => j?.status).join(","));
  await shot(page, "b3-batch-cancelled");
  await page.context().close();
};

// ============================================================================================== storyboard (YouTube)
phases.storyboard = async () => {
  const page = await newPage();
  await goto(page, "/");
  await page.getByRole("textbox", { name: "Video URL" }).fill("https://www.youtube.com/watch?v=R6MlUcmOul8");
  await page.getByRole("button", { name: "Generate", exact: true }).click();
  await page.getByRole("button", { name: "Remove source" }).waitFor({ timeout: 90_000 });
  const toggle = page.getByRole("switch", { name: /Process only part of the video/ });
  await toggle.click();
  const track = page.getByRole("group", { name: /Video timeline/ });
  const st = await waitFor(
    async () => {
      if ((await track.locator("img").count()) > 0) return "thumbs";
      if (await page.getByText(/Thumbnails unavailable/).isVisible().catch(() => false)) return "unavailable";
      if (await track.getByText("No thumbnails").isVisible().catch(() => false)) return "none";
      return false;
    },
    { timeout: 120_000, label: "youtube storyboard" },
  );
  check(true, "YouTube storyboard: thumbnails or a graceful state", st);
  const chapters = await page.getByRole("group", { name: "Chapters" }).first().getByRole("button").count().catch(() => 0);
  check(true, "chapters strip", chapters ? `${chapters} chapters` : "video has no chapters (strip hidden)");
  // Add range button picks a free range; generation is not started (saves a download)
  await page.getByRole("button", { name: "Add range" }).click();
  check((await page.getByRole("list", { name: "Selected ranges" }).getByRole("listitem").count()) === 1, "Add range adds a range");
  await page.waitForTimeout(300);
  await shot(page, "r5-youtube-storyboard", { fullPage: true });
  await toggle.click();
  check((await page.getByRole("group", { name: /Video timeline/ }).count()) === 0, "turning the switch off hides the picker and clears ranges");
  await page.context().close();
};

phases.screens = async () => {
  const routes = [
    ["/", "home", "h1"],
    ["/projects", "projects", "main article"],
    [`/projects/${state.youtubeProject}`, "processing", "#progress-title"],
    [`/projects/${state.mainProject}`, "results", "main article"],
    [`/projects/${state.mainProject}/clips/${state.editorClip}`, "editor", "[data-live-preview]"],
    ["/library", "library", "main article"],
    ["/queue", "queue", '[aria-label="Filter jobs"]'],
    ["/templates", "templates", "main h1"],
    ["/templates/new", "new-template", "main input"],
    [`/templates/${state.template}`, "edit-template", "main input"],
    ["/settings", "settings", '[role="radiogroup"]'],
  ];
  for (const viewport of [DESKTOP, MOBILE]) {
    const size = viewport === DESKTOP ? "desktop" : "mobile";
    const page = await newPage(viewport, size);
    for (const [url, name, selector] of routes) {
      await goto(page, url);
      await page.locator(selector).first().waitFor();
      await page.evaluate(() => document.fonts.ready);
      if (name === "home") {
        await waitFor(() => page.locator(".film-frame img").evaluateAll(images => images.length === 2 && images.every(img => img.naturalWidth > 0)), {label: "two real project thumbnails"});
      }
      if (name === "projects") {
        await page.getByRole("combobox", { name: "Filter by status" }).click();
        await page.getByRole("option", { name: "Ready", exact: true }).click();
        await waitFor(() => page.locator("main article img").evaluateAll(images => images.length > 0 && images.every(img => img.naturalWidth)), { label: "ready projects with thumbnails" });
      }
      check(await page.evaluate(() => getComputedStyle(document.body).colorScheme) === (name === "editor" ? "dark" : "light"), `${name} uses the expected theme in ${size}`);
      await assertNoHorizontalOverflow(page, `${name} ${size}`);
      await shot(page, `screen-${size}-${name}`);
      if (name === "results") {
        await page.getByRole("tab", { name: "Source" }).click();
        const video = page.locator("video[controls]");
        await waitFor(async () => (await videoState(video)).ready >= 1, { label: "source metadata loaded" });
        await video.evaluate(player => { player.currentTime = Math.min(20, player.duration / 2); });
        await waitFor(() => video.evaluate(player => !player.seeking && player.readyState >= 2), { label: "source frame loaded" });
        await assertNoHorizontalOverflow(page, `source ${size}`);
        await shot(page, `screen-${size}-source`);
        await page.getByRole("tab", { name: /Rights/ }).click();
        await page.getByRole("button", { name: "Copy attribution" }).waitFor();
        await assertNoHorizontalOverflow(page, `rights ${size}`);
        await shot(page, `screen-${size}-rights`);
      }
    }
    const theme = page.getByRole("radiogroup", { name: "Theme" });
    await theme.getByRole("radio", { name: "Dark" }).click();
    await goto(page, "/");
    check(await page.evaluate(() => getComputedStyle(document.body).colorScheme) === "dark", "global dark preference survives navigation");
    await page.context().close();
  }
};

// ---------------------------------------------------------------------------------------------- main
async function main() {
  browser = await chromium.launch({
    channel: "chrome",
    headless: !args.headed,
    // Without an audio output device (CI, sandboxes) unmuted <video> playback stalls at t=0 in Chrome;
    // this flag keeps the audio pipeline running without a device so "play with sound" can be verified.
    args: ["--disable-audio-output"],
  });
  await startBackend();
  try {
    for (const name of PHASES) {
      if (only && !only.has(name)) continue;
      if (!phases[name]) {
        log(`(phase ${name} not implemented in this run)`);
        continue;
      }
      currentPhase = name;
      const t0 = Date.now();
      activePage = null;
      try {
        await phases[name]();
      } catch (err) {
        check(false, `phase ${name} crashed`, err instanceof Error ? err.stack : String(err));
        if (activePage && !activePage.isClosed()) await shot(activePage, `FAIL-${name}`).catch(() => {});
      }
      log(`phase done in ${((Date.now() - t0) / 1000).toFixed(1)} s`);
    }
  } finally {
    currentPhase = "teardown";
    await browser.close().catch(() => {});
    await stopBackend().catch(() => {});
  }
  const failed = checks.filter((c) => !c.ok);
  const report = { frontend: FRONTEND, api: API, state, checks, problems, failed: failed.length };
  writeFileSync(path.join(OUT, "report.json"), JSON.stringify(report, null, 2));
  console.log(`\n${checks.length - failed.length}/${checks.length} checks passed; ${problems.length} console/network problems`);
  for (const f of failed) console.log("  FAIL", f.phase, f.label, f.detail.slice(0, 300));
  for (const p of problems) console.log("  PROBLEM", p.phase, p.kind, p.text.slice(0, 300));
  process.exitCode = failed.length || problems.length ? 1 : 0;
}

await main();
