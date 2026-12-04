// Success criterion 2: persistence correctness.
//
//   node persist.js [--cycles 20] [--user tester]
//
// Requires the bot user to be a server operator so it can /setblock:
//   kubectl -n mc-platform set env deploy/mc-api MC_OPS=tester      (unset afterwards: MC_OPS-)
//
// Each cycle: the bot joins, checks EVERY block placed in earlier cycles is still
// there, places one new block, leaves; then the server is stopped (world archived)
// and started again (world restored). Blocks accumulate in a row so a lost or
// rolled-back archive shows up as missing blocks.
import vec3 from "vec3";
import { api, arg, createServer, csv, joinWithRetry, lastBackupBytes, log, quit, run, sleep, waitFor } from "./lib.js";

const cycles = Number(arg("cycles", 20));
const user = arg("user", "tester");
const BLOCKS = ["gold_block", "diamond_block", "emerald_block", "lapis_block",
                "redstone_block", "iron_block", "coal_block", "copper_block"];
const out = csv("persist", ["cycle", "server_id", "blocks_checked", "blocks_missing", "placed", "archive_bytes"]);

async function waitUntil(cond, timeoutMs) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    if (cond()) return true;
    await sleep(250);
  }
  return false;
}

/** Check every previously placed block; returns how many are missing. */
async function verify(bot, placed) {
  let missing = 0;
  for (const p of placed) {
    // give chunks a moment to arrive after spawn
    const ok = await waitUntil(() => bot.blockAt(p.pos)?.name === p.block, 10_000);
    if (!ok) {
      missing++;
      log(`  MISSING ${p.block} at ${p.pos} (found ${bot.blockAt(p.pos)?.name ?? "unloaded chunk"})`);
    }
  }
  return missing;
}

await run(async () => {
  const { id } = await createServer("exp-persist");
  let s = await waitFor(id, ["READY"], 900);
  const placed = [];
  let base = null;
  let totalMissing = 0;

  for (let c = 1; c <= cycles; c++) {
    const bot = await joinWithRetry(s.address, user);
    await bot.waitForChunksToLoad();
    // A row of blocks floating a few blocks above where the bot first spawned.
    base ??= bot.entity.position.floored().offset(2, 6, 2);

    const missing = await verify(bot, placed);
    totalMissing += missing;

    const block = BLOCKS[(c - 1) % BLOCKS.length];
    const pos = base.offset(c - 1, 0, 0);
    bot.chat(`/setblock ${pos.x} ${pos.y} ${pos.z} minecraft:${block}`);
    if (!(await waitUntil(() => bot.blockAt(pos)?.name === block, 10_000))) {
      await quit(bot);
      throw new Error(`/setblock had no effect. Is "${user}" an operator? ` +
                      `Set MC_OPS=${user} on the API (see top of this file) and create a new server.`);
    }
    placed.push({ pos: vec3(pos.x, pos.y, pos.z), block });
    await quit(bot);

    await api("POST", `/servers/${id}/stop`);
    await waitFor(id, ["ARCHIVED"]);
    const bytes = await lastBackupBytes(id);
    out.row({ cycle: c, server_id: id, blocks_checked: placed.length - 1, blocks_missing: missing,
              placed: block, archive_bytes: bytes });
    log(`cycle ${c}/${cycles}: ${placed.length - 1 - missing}/${placed.length - 1} earlier blocks intact, archive ${bytes} bytes`);

    await api("POST", `/servers/${id}/start`);
    s = await waitFor(id, ["READY"], 900);
  }

  // Final check after the last restore.
  const bot = await joinWithRetry(s.address, user);
  await bot.waitForChunksToLoad();
  const missing = await verify(bot, placed);
  totalMissing += missing;
  await quit(bot);
  out.row({ cycle: "final", server_id: id, blocks_checked: placed.length, blocks_missing: missing });

  log(totalMissing === 0
    ? `PASS: all ${placed.length} blocks survived ${cycles} stop/archive/restore cycles`
    : `FAIL: ${totalMissing} missing block observations`);
  log(`results: ${out.file}`);
  if (totalMissing) process.exitCode = 1;
});
