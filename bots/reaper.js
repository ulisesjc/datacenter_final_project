// Success criterion 3: idle reaping accuracy.
//
//   node reaper.js --timeout 120 --interval 30 [--hold 360]
//
// --timeout / --interval must match the API's IDLE_TIMEOUT_S / REAPER_INTERVAL_S:
//   kubectl -n mc-platform set env deploy/mc-api IDLE_TIMEOUT_S=120 REAPER_INTERVAL_S=30
//
// Two servers start together:
//   idle  nobody joins. Must stop within [timeout, timeout + interval] of becoming READY.
//   busy  a bot stays online for --hold seconds (longer than the timeout). Must NOT stop
//         while the bot is on; after it leaves it must stop within
//         (timeout - interval, timeout + interval) — the reaper only samples every interval.
// Times come from the API's own event log, so they are server-side.
import { arg, createServer, csv, getServer, joinWithRetry, log, now, quit, round, run, sleep,
         transitionTime, waitFor } from "./lib.js";

const timeout = Number(arg("timeout", 120));
const interval = Number(arg("interval", 30));
const hold = Number(arg("hold", timeout * 3));
const SLACK = 5; // seconds: polling + clock granularity
const out = csv("reaper", ["server", "server_id", "measured", "observed_s", "expected_min_s", "expected_max_s", "pass"]);

await run(async () => {
  const idle = await createServer("exp-reaper-idle");
  const busy = await createServer("exp-reaper-busy");
  const [, b] = await Promise.all([waitFor(idle.id, ["READY"], 900), waitFor(busy.id, ["READY"], 900)]);

  const bot = await joinWithRetry(b.address, "reaperbot");
  log(`bot online on busy server for ${hold}s; idle server should stop after ~${timeout}s`);
  const holdUntil = now() + hold;
  let busyStoppedEarly = false;
  while (now() < holdUntil) {
    const s = await getServer(busy.id);
    if (s.status !== "READY") { busyStoppedEarly = true; log(`busy server left READY: ${s.status} ${s.message}`); break; }
    await sleep(4000);
  }
  await quit(bot);
  const leftAt = now();
  out.row({ server: "busy", server_id: busy.id, measured: "stayed READY while player online",
            observed_s: busyStoppedEarly ? "stopped" : hold, pass: !busyStoppedEarly });

  // Idle server: READY -> STOPPING delay.
  await waitFor(idle.id, ["ARCHIVED"], timeout + interval + 600);
  const iReady = await transitionTime(idle.id, "READY");
  const iStop = await transitionTime(idle.id, "STOPPING");
  const idleDelay = iStop - iReady;
  const idlePass = idleDelay >= timeout - SLACK && idleDelay <= timeout + interval + SLACK;
  out.row({ server: "idle", server_id: idle.id, measured: "READY -> STOPPING", observed_s: round(idleDelay),
            expected_min_s: timeout, expected_max_s: timeout + interval, pass: idlePass });

  // Busy server after the bot left.
  let busyPass = false;
  if (!busyStoppedEarly) {
    await waitFor(busy.id, ["ARCHIVED"], timeout + interval + 600);
    const bStop = await transitionTime(busy.id, "STOPPING");
    const busyDelay = bStop - leftAt;
    busyPass = busyDelay > timeout - interval - SLACK && busyDelay <= timeout + interval + SLACK;
    out.row({ server: "busy", server_id: busy.id, measured: "player left -> STOPPING", observed_s: round(busyDelay),
              expected_min_s: timeout - interval, expected_max_s: timeout + interval, pass: busyPass });
  }

  const pass = idlePass && busyPass && !busyStoppedEarly;
  log(pass ? "PASS: idle server reaped on time; busy server never reaped while occupied"
           : "FAIL: see rows above");
  log(`results: ${out.file}`);
  if (!pass) process.exitCode = 1;
});
