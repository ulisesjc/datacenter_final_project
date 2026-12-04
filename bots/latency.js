// Success criterion 1: provisioning latency (target: joinable within ~2 minutes).
//
//   node latency.js [--runs 10]
//
// Each run creates a new server (COLD: fresh world), measures it, stops it (world
// archived), starts it again (WARM: world restored from storage) and measures again.
//
// Columns:
//   ready_s     request -> READY, from the API's own event log (server clock)
//   bot_join_s  bot connect -> spawned in the world (client clock)
//   joinable_s  ready_s + bot_join_s: how long a player waits from clicking Start
// Each interval is measured on one clock, so network hiccups between this machine
// and the API while polling don't inflate the numbers.
import { api, arg, createServer, csv, joinWithRetry, log, now, purge, quit, round, run,
         serverSideReadySeconds, stats, waitFor } from "./lib.js";

const runs = Number(arg("runs", 10));
const out = csv("latency", ["run", "kind", "server_id", "ready_s", "bot_join_s", "joinable_s"]);
const results = { cold: { ready: [], join: [] }, warm: { ready: [], join: [] } };

async function measure(id, kind, i) {
  const s = await waitFor(id, ["READY"], 900);
  const ready = await serverSideReadySeconds(id);
  const t = now();
  const bot = await joinWithRetry(s.address, `lat${i}${kind[0]}`);
  const botJoin = now() - t;
  await quit(bot);
  results[kind].ready.push(ready);
  results[kind].join.push(ready + botJoin);
  out.row({ run: i, kind, server_id: id, ready_s: round(ready), bot_join_s: round(botJoin),
            joinable_s: round(ready + botJoin) });
}

await run(async () => {
  for (let i = 1; i <= runs; i++) {
    log(`run ${i}/${runs}: cold start`);
    const { id } = await createServer(`exp-latency-${i}`);
    await measure(id, "cold", i);

    await api("POST", `/servers/${id}/stop`);
    await waitFor(id, ["ARCHIVED"]);

    log(`run ${i}/${runs}: warm start (restore from storage)`);
    await api("POST", `/servers/${id}/start`);
    await measure(id, "warm", i);
    await purge(id);
  }

  for (const kind of ["cold", "warm"]) {
    for (const [metric, label] of [["ready", "ready"], ["join", "joinable"]]) {
      const st = stats(results[kind][metric]);
      log(`${kind} ${label}: n=${st.n} min=${round(st.min)}s median=${round(st.median)}s p90=${round(st.p90)}s max=${round(st.max)}s`);
    }
  }
  const worst = Math.max(...results.cold.join, ...results.warm.join);
  log(worst <= 120 ? `PASS: every server joinable within ${round(worst)}s (target 120s)`
                   : `FAIL: slowest join took ${round(worst)}s (target 120s)`);
  log(`results: ${out.file}`);
});
