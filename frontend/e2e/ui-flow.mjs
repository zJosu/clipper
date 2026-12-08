#!/usr/bin/env node
/**
 * ClipStudio AI — real-browser end-to-end walk through the complete user flow.
 *
 * Drives the system Google Chrome with Playwright against a REAL backend (FastAPI, FFmpeg, Whisper, Ollama) and a
 * running frontend. Nothing is mocked. Playwright is deliberately NOT a project dependency: install it in a throwaway
 * directory and point PLAYWRIGHT_DIR at it (no browser download is needed, the system Chrome is used):
 *
 *   mkdir -p /tmp/pw && (cd /tmp/pw && npm init -y >/dev/null && npm i playwright)
 *
 * The backend is spawned by this script (so the "backend down" scenario can stop and restart it) on BACKEND_PORT with
 * its own data dir; the frontend must already be running and built with NEXT_PUBLIC_API_URL pointing at it:
 *
 *   cd frontend && NEXT_PUBLIC_API_URL=http://127.0.0.1:8100 npx next build && npx next start -p 3100
 *   PLAYWRIGHT_DIR=/tmp/pw node e2e/ui-flow.mjs --out /tmp/ui-e2e --source-video /path/to/tears_3min.mov \
 *       --second-video /path/to/bbb_1min.mov
 *
 * Options (all optional):
 *   --frontend URL        default http://127.0.0.1:3100
 *   --backend-port N      default 8100 (CORS must allow the frontend origin; see BACKEND_ENV below)
 *   --data-dir DIR        default <repo>/data/ui-e2e
 *   --out DIR             screenshots + state.json + report.json (default ./ui-e2e-out)
 *   --source-video FILE   dialogue video for the main project (e.g. a 3-minute slice of Tears of Steel)
 *   --second-video FILE   short video for the cancel / retry project (e.g. 1 minute of Big Buck Bunny)
 *   --only a,b,c          run only these phases (state from previous runs is reused through state.json)
 *   --external-backend    don't spawn the backend (the "backend down" phase is then skipped)
 *
 * Phases: dashboard, import, processing, cancel_retry, results, source, editor, library, queue, settings,
 *         errors, youtube, mobile.
 * Exit code is non-zero when any check fails or any unexpected console error / failed request was observed.
 */
import { spawn } from "node:child_process";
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
  "import",
  "processing",
  "cancel_retry",
  "results",
  "source",
  "editor",
  "library",
  "queue",
  "settings",
  "errors",
  "youtube",
  "mobile",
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
  await page.getByRole("heading", { name: "New project" }).waitFor();
  // Defaults come from GET /api/settings: the Advanced settings summary must reflect them.
  const settings = await api("/api/settings");
  const summary = page.getByRole("button", { name: /Advanced settings/ });
  await summary.waitFor();
  const g = settings.default_generation;
  await waitFor(async () => (await summary.innerText()).includes(`${g.min_duration}–${g.max_duration} s`), {
    label: "settings summary",
  });
  check(true, "settings defaults loaded into the new project form", (await summary.innerText()).replace(/\s+/g, " "));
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
  await page.context().close();
};

phases.import = async () => {
  const video = args["source-video"];
  if (!video || !existsSync(video)) throw new Error("--source-video is required for the import phase");
  const page = await newPage();
  await goto(page, "/");
  await page.getByRole("heading", { name: "New project" }).waitFor();
  check(await generateBtn(page).isDisabled(), "Generate disabled without a source");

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
  await page.getByRole("button", { name: /Drop a video file here or browse/ }).click();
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

  // Rights confirmation: required, Generate stays disabled until the declaration is complete.
  const confirm = page.getByRole("checkbox", { name: /I own this content or have permission/ });
  await confirm.waitFor();
  check(await generateBtn(page).isDisabled(), "Generate disabled until rights confirmed");
  await confirm.check();
  check(await generateBtn(page).isDisabled(), "Generate still disabled without an authorization basis");
  await page.getByRole("radio", { name: /Creative Commons/ }).click();
  await page.getByLabel(/^Note/).fill("Tears of Steel (CC BY 3.0) — Blender Foundation, mango.blender.org");
  await page.getByRole("textbox", { name: /Instructions/ }).fill("Encuentra los momentos más dramáticos y sorprendentes");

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
  await page.getByRole("heading", { name: "New project" }).waitFor();
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: /Drop a video file here or browse/ }).click();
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

  // drag start / end handles on the waveform timeline
  const startH = page.getByLabel("Drag to move the clip start");
  const endH = page.getByLabel("Drag to move the clip end");
  const drag = async (loc, dx, dy = 0) => {
    const b = await loc.boundingBox();
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
    await page.mouse.down();
    for (let i = 1; i <= 8; i++) await page.mouse.move(b.x + b.width / 2 + (dx * i) / 8, b.y + b.height / 2 + (dy * i) / 8);
    await page.mouse.up();
  };
  const c0 = await api(`/api/clips/${target.id}`);
  await drag(startH, 40);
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

  // seek to the first caption so both previews show subtitles, then render
  const cueStart = c4.subtitle_track?.cues?.[0]?.start ?? c4.start + 1;
  // the source player is the master clock: the live and rendered previews follow it
  const master = page.locator('video[aria-label="Source video"]');
  await master.evaluate((v, t) => (v.currentTime = t), Math.min(c4.end - 0.5, Math.max(c4.start + 0.5, cueStart + 0.3)));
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
  const tSeek = Math.min(c4.end - 1, c4.start + 2.2);
  const box2 = await previewSection.boundingBox();
  const frameBox = await page.locator('section[aria-label="Vertical preview"] .rounded-lg.shadow-2xl').boundingBox();
  const preview = page.getByRole("radiogroup", { name: "Preview mode" });
  await preview.getByRole("radio", { name: "Live" }).click();
  await master.evaluate((v, t) => (v.currentTime = t), tSeek);
  await page.waitForTimeout(1200);
  const liveShot = await shot(page, "19-preview-live", { clip: frameBox ?? box2 });
  await preview.getByRole("radio", { name: "Rendered" }).click();
  await page.waitForTimeout(1500);
  const rvs = await videoState(rendered);
  const lvs = await videoState(live);
  const renderedShot = await shot(page, "20-preview-rendered", { clip: frameBox ?? box2 });
  const diff = await imageDiff(page, liveShot, renderedShot);
  check(diff < 30, "rendered preview matches the live preview framing", `mean abs diff ${diff.toFixed(1)} (source t=${lvs.t.toFixed(2)}, rendered t=${rvs.t.toFixed(2)}, clip start ${c4.start.toFixed(2)})`);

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
  await page.getByRole("heading", { name: "New project" }).waitFor();
  // invalid URL (client-side validation)
  const urlInput = page.getByRole("textbox", { name: "Video URL" });
  await urlInput.fill("not a url");
  await page.getByRole("button", { name: "Fetch video" }).click();
  await page.getByText("Enter a valid http(s) video URL.").waitFor();
  check(true, "invalid URL message");
  // well-formed URL the backend rejects (invalid_url): the probe answers 4xx here, which the browser logs
  expectedFailure = (u, status) => String(u).includes("/api/sources/probe") && (status === undefined || (status >= 400 && status < 500));
  await urlInput.fill("https://www.youtube.com/watch?v=");
  await page.getByRole("button", { name: "Fetch video" }).click();
  const invalid = page.getByRole("alert").filter({ hasText: "Invalid URL" });
  await invalid.waitFor({ timeout: 60_000 });
  check(true, "backend invalid_url error shown", (await invalid.innerText()).replace(/\s+/g, " "));
  await shot(page, "28-error-invalid-url");
  // unavailable YouTube video
  await urlInput.fill("https://www.youtube.com/watch?v=aaaaaaaaaaa");
  await page.getByRole("button", { name: "Fetch video" }).click();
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
  await page.getByRole("button", { name: "Fetch video" }).click();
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
  await visit("/", "dashboard", () => page.getByRole("heading", { name: "New project" }).waitFor());
  await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("dialog").getByRole("link", { name: /Clip library/ }).waitFor();
  await shot(page, "m-navigation");
  await page.keyboard.press("Escape");
  await visit(`/projects/${state.mainProject}`, "results", () => page.locator("article").first().waitFor());
  if (state.youtubeProject) await visit(`/projects/${state.youtubeProject}`, "processing-cancelled", () => page.locator("#progress-title").waitFor());
  await visit(`/projects/${state.mainProject}/clips/${state.editorClip}`, "editor", () => page.getByLabel("Live vertical preview").waitFor());
  await visit("/library", "library", () => page.locator("article").first().waitFor());
  await visit("/queue", "queue", () => page.getByRole("tablist", { name: "Filter jobs" }).waitFor());
  await visit("/settings", "settings", () => page.getByText("FFmpeg").first().waitFor());
  await visit("/projects", "projects", () => page.locator("a[href^='/projects/']").first().waitFor());
  await page.context().close();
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
