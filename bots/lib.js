// Shared helpers for the experiment scripts: REST API client, bots, CSV output, cleanup.
//
// Environment:
//   API_URL      platform URL, e.g. http://34.1.2.3:30080   (default http://localhost:30080)
//   MC_PASSWORD  the platform's shared password (printed by `make secret` / `make deploy-cloud`)
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import mineflayer from "mineflayer";

export const API = (process.env.API_URL || "http://localhost:30080").replace(/\/$/, "");
const HERE = path.dirname(fileURLToPath(import.meta.url));

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
export const now = () => Date.now() / 1000;
export const log = (...a) => console.error(`[${new Date().toISOString().slice(11, 19)}]`, ...a);

/** --name value  from the command line, else the default. */
export function arg(name, def) {
  const i = process.argv.indexOf(`--${name}`);
  return i >= 0 && i + 1 < process.argv.length ? process.argv[i + 1] : def;
}

// ---------- REST API ----------
let token = null;
// Node's fetch otherwise waits up to 300 s on a connection that silently died
// (seen against the GCP VM: some requests hung for minutes), which distorts timings.
const REQUEST_TIMEOUT_MS = 15_000;

async function login() {
  const password = process.env.MC_PASSWORD;
  if (!password) throw new Error("set MC_PASSWORD to the platform's shared password");
  const res = await fetch(`${API}/login`, {
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ name: "experiments", password }),
  });
  if (!res.ok) throw new Error(`login failed: ${res.status}`);
  token = (await res.json()).token;
}

export async function api(method, p, body) {
  if (!token) await login();
  // GET/DELETE are safe to repeat, so retry them if the connection drops or hangs.
  // (The API closes idle keep-alive connections after 5 s; a reused one can be cut.)
  const attempts = method === "GET" || method === "DELETE" ? 5 : 1;
  let res;
  for (let i = 1; ; i++) {
    try {
      res = await fetch(API + p, {
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        method,
        headers: { "content-type": "application/json", authorization: `Bearer ${token}` },
        body: body ? JSON.stringify(body) : undefined,
      });
      break;
    } catch (e) {
      if (i >= attempts) throw new Error(`${method} ${p}: ${e.cause?.message ?? e.message} (is API_URL reachable?)`);
      await sleep(1000 * i);
    }
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(`${method} ${p} -> ${res.status} ${data.detail ?? ""}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

export const getServer = (id) => api("GET", `/servers/${id}`);
export const events = (id) => api("GET", `/servers/${id}/events`);

/** Poll until the server reaches one of `statuses`. Throws on FAILED (unless asked for) or timeout. */
export async function waitFor(id, statuses, timeoutS = 600) {
  const deadline = now() + timeoutS;
  for (;;) {
    const s = await getServer(id);
    if (statuses.includes(s.status)) return s;
    if (s.status === "FAILED") throw new Error(`server ${id} FAILED: ${s.message}`);
    if (now() > deadline) throw new Error(`timed out waiting for ${statuses.join("/")} (still ${s.status})`);
    await sleep(1000);
  }
}

/** Server-side timestamp of the first transition into `status` after `afterTs`. */
export async function transitionTime(id, status, afterTs = 0) {
  const e = (await events(id)).find((ev) => ev.to_status === status && ev.ts > afterTs);
  return e ? e.ts : null;
}

/** Server-side provisioning time: the latest transition into STARTING -> the READY
 *  that follows it, from the API's own event log (unaffected by client/network delays). */
export async function serverSideReadySeconds(id) {
  const ev = await events(id);
  const start = ev.filter((e) => e.to_status === "STARTING").pop();
  const ready = start && ev.find((e) => e.to_status === "READY" && e.ts >= start.ts);
  return start && ready ? ready.ts - start.ts : null;
}

/** Size in bytes from the most recent "backup ok: N bytes" event. */
export async function lastBackupBytes(id) {
  const notes = (await events(id)).filter((e) => (e.message || "").startsWith("backup ok"));
  const m = notes.length ? notes[notes.length - 1].message.match(/(\d+) bytes/) : null;
  return m ? Number(m[1]) : null;
}

// ---------- servers created by this run: always cleaned up ----------
const created = new Set();

export async function createServer(name) {
  const s = await api("POST", "/servers", { name });
  created.add(s.id);
  return s;
}

/** Stop (without backup) and delete the server and its saved world. */
export async function purge(id) {
  try {
    await api("DELETE", `/servers/${id}?purge=true`);
  } catch (e) {
    if (e.status === 404) { created.delete(id); return; }
    if (e.status !== 409) throw e;          // 409: mid-transition; wait and retry below
  }
  const deadline = now() + 180;
  while (now() < deadline) {
    try {
      const s = await getServer(id);
      if (["ARCHIVED", "FAILED"].includes(s.status)) await api("DELETE", `/servers/${id}?purge=true`).catch(() => {});
    } catch (e) {
      if (e.status === 404) { created.delete(id); return; }
    }
    await sleep(2000);
  }
  log(`warning: could not purge ${id}; delete it in the UI`);
}

export async function cleanup() {
  for (const id of [...created]) await purge(id).catch((e) => log(`cleanup ${id}: ${e.message}`));
}

process.on("SIGINT", async () => {
  log("interrupted: cleaning up servers created by this run…");
  await cleanup();
  process.exit(130);
});

/** Run an experiment's main(), always cleaning up, exit code 1 on error. */
export async function run(main) {
  try {
    await main();
  } catch (e) {
    log("ERROR:", e.message);
    process.exitCode = 1;
  } finally {
    await cleanup();
  }
}

// ---------- bots ----------
/** Join with one bot; resolves once it has spawned in the world. */
export function joinBot(address, username, timeoutS = 60) {
  const [host, port] = address.split(":");
  return new Promise((resolve, reject) => {
    let spawned = false;
    const bot = mineflayer.createBot({ host, port: Number(port), username, auth: "offline" });
    const timer = setTimeout(() => { bot.end(); reject(new Error(`${username} did not spawn in ${timeoutS}s`)); }, timeoutS * 1000);
    bot.once("spawn", () => { spawned = true; clearTimeout(timer); resolve(bot); });
    bot.on("error", (e) => { if (!spawned) { clearTimeout(timer); reject(e); } else log(`${username}: ${e.message}`); });
    bot.on("kicked", (r) => { if (!spawned) { clearTimeout(timer); reject(new Error(`kicked: ${JSON.stringify(r)}`)); } });
  });
}

/** joinBot, retrying for up to `totalS` (the port can accept a moment after READY). */
export async function joinWithRetry(address, username, totalS = 60) {
  const deadline = now() + totalS;
  for (;;) {
    try {
      return await joinBot(address, username, 30);
    } catch (e) {
      if (now() > deadline) throw e;
      await sleep(2000);
    }
  }
}

export function quit(bot) {
  return new Promise((resolve) => {
    bot.once("end", resolve);
    setTimeout(resolve, 5000);
    bot.quit();
  });
}

// ---------- output ----------
/** CSV file in bots/results/<name>-<timestamp>.csv */
export function csv(name, header) {
  const dir = path.join(HERE, "results");
  fs.mkdirSync(dir, { recursive: true });
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  const file = path.join(dir, `${name}-${stamp}.csv`);
  const cell = (v) => {
    const s = String(v ?? "");
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  fs.writeFileSync(file, header.join(",") + "\n");
  return {
    file,
    row(o) {
      fs.appendFileSync(file, header.map((h) => cell(o[h])).join(",") + "\n");
      console.log(header.map((h) => `${h}=${o[h] ?? ""}`).join("  "));
    },
  };
}

export function stats(xs) {
  const s = [...xs].sort((a, b) => a - b);
  const q = (p) => s[Math.min(s.length - 1, Math.floor(p * s.length))];
  return { n: s.length, min: s[0], median: q(0.5), p90: q(0.9), max: s[s.length - 1] };
}

export const round = (x, d = 1) => (x == null ? null : Math.round(x * 10 ** d) / 10 ** d);
