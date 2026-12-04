// Success criterion 4: resource limits.
//
//   node capacity.js [--max 10]
//
// Creates servers one at a time until the cluster runs out of memory and a new one
// is reported PENDING (instead of overloading the node). Then stops one running
// server and measures how long the PENDING one takes to become READY.
// While it runs, watch actual usage with:  kubectl -n mc-platform top pods
//
// The servers sit empty, so IDLE_TIMEOUT_S must be longer than the whole run
// (the default 600 s is fine). Otherwise the reaper frees memory mid-test.
import { api, arg, createServer, csv, log, now, round, run, serverSideReadySeconds, sleep, getServer,
         transitionTime, waitFor } from "./lib.js";

const max = Number(arg("max", 10));
// seconds: request -> READY from the API's event log for READY rows; client-measured otherwise
const out = csv("capacity", ["step", "server_id", "status", "seconds", "note"]);

/** The test is only valid if no earlier server was stopped behind our back. */
async function assertStillRunning(servers) {
  for (const r of servers) {
    const s = await getServer(r.id);
    if (s.status !== "READY") {
      throw new Error(`server ${r.id} is ${s.status} (${s.message}); the idle reaper stopped it mid-test. ` +
                      "Set IDLE_TIMEOUT_S above the test's duration (e.g. 600) and rerun.");
    }
  }
}

await run(async () => {
  const ready = [];
  let pending = null;

  for (let i = 1; i <= max && !pending; i++) {
    await assertStillRunning(ready);
    const t0 = now();
    let s;
    try {
      s = await createServer(`exp-capacity-${i}`);
    } catch (e) {
      if (e.status === 503) { out.row({ step: i, status: "REJECTED", note: "no free game port" }); break; }
      throw e;
    }
    s = await waitFor(s.id, ["READY", "PENDING"], 900);
    const secs = s.status === "READY" ? await serverSideReadySeconds(s.id) : now() - t0;
    out.row({ step: i, server_id: s.id, status: s.status, seconds: round(secs), note: s.message ?? "" });
    if (s.status === "PENDING") pending = s; else ready.push(s);
  }

  if (!pending) {
    log(`reached ${ready.length} running servers without running out of memory (try a larger --max)`);
    return;
  }
  log(`${ready.length} servers fit; server ${ready.length + 1} is PENDING: ${pending.message}`);

  // Make sure it stays PENDING (doesn't crash-loop or get squeezed in).
  await sleep(15_000);
  await assertStillRunning(ready);
  const still = await getServer(pending.id);
  out.row({ step: "hold", server_id: pending.id, status: still.status, seconds: 15, note: "status 15s later" });

  const stopped = await api("POST", `/servers/${ready[0].id}/stop`);
  await waitFor(pending.id, ["READY"], 900);
  // server clock: the stop request -> the pending server's READY transition
  const readyTs = await transitionTime(pending.id, "READY");
  out.row({ step: "recover", server_id: pending.id, status: "READY", seconds: round(readyTs - stopped.updated_at),
            note: `after stopping ${ready[0].id}` });

  const pass = still.status === "PENDING";
  log(pass ? `PASS: capacity ${ready.length}; overflow reported PENDING and started after a server stopped`
           : "FAIL: overflow server did not stay PENDING");
  log(`results: ${out.file}`);
  if (!pass) process.exitCode = 1;
});
