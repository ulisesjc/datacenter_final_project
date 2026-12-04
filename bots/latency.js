// Success criterion 1: provisioning latency (target: joinable within ~2 minutes).
//
//   node latency.js [--runs 10]
//
// Each run creates a new server (COLD: fresh world), measures request -> READY and
// request -> a bot actually spawned, stops it (world archived), starts it again
// (WARM: world restored from storage) and measures the same. Then deletes it.
import { api, arg, createServer, csv, joinWithRetry, log, now, purge, quit, round, run, stats, waitFor } from "./lib.js";

const runs = Number(arg("runs", 10));
const out = csv("latency", ["run", "kind", "server_id", "ready_s", "join_s"]);
const results = { cold: { ready: [], join: [] }, warm: { ready: [], join: [] } };

async function measure(id, t0, kind, i) {
  const s = await waitFor(id, ["READY"], 900);
  const ready = now() - t0;
  const bot = await joinWithRetry(s.address, `lat${i}${kind[0]}`);
  const join = now() - t0;
  await quit(bot);
  results[kind].ready.push(ready);
  results[kind].join.push(join);
  out.row({ run: i, kind, server_id: id, ready_s: round(ready), join_s: round(join) });
}

await run(async () => {
  for (let i = 1; i <= runs; i++) {
    log(`run ${i}/${runs}: cold start`);
    let t0 = now();
    const { id } = await createServer(`exp-latency-${i}`);
    await measure(id, t0, "cold", i);

    await api("POST", `/servers/${id}/stop`);
    await waitFor(id, ["ARCHIVED"]);

    log(`run ${i}/${runs}: warm start (restore from storage)`);
    t0 = now();
    await api("POST", `/servers/${id}/start`);
    await measure(id, t0, "warm", i);
    await purge(id);
  }

  for (const kind of ["cold", "warm"]) {
    for (const metric of ["ready", "join"]) {
      const st = stats(results[kind][metric]);
      log(`${kind} ${metric}: n=${st.n} min=${round(st.min)}s median=${round(st.median)}s p90=${round(st.p90)}s max=${round(st.max)}s`);
    }
  }
  const worst = Math.max(...results.cold.join, ...results.warm.join);
  log(worst <= 120 ? `PASS: every server joinable within ${round(worst)}s (target 120s)`
                   : `FAIL: slowest join took ${round(worst)}s (target 120s)`);
  log(`results: ${out.file}`);
});
