// Simulated players: N bots join, stay for D seconds, then leave.
//
//   node join.js <host> <port> [count=1] [seconds=60]
//   node join.js localhost 30100 3 300
//
// Requires the server to run with ONLINE_MODE=FALSE (the platform default for testing).
// Prints one JSON line per event so test scripts can parse timings.
import mineflayer from "mineflayer";

const [host = "localhost", port = "30100", count = "1", seconds = "60"] = process.argv.slice(2);
const log = (o) => console.log(JSON.stringify({ t: Date.now() / 1000, ...o }));

function spawnBot(i) {
  return new Promise((resolve) => {
    const username = `bot${i}_${Math.random().toString(36).slice(2, 6)}`;
    const started = Date.now();
    const bot = mineflayer.createBot({ host, port: Number(port), username, auth: "offline" });
    bot.once("spawn", () => {
      log({ event: "spawn", bot: username, join_ms: Date.now() - started });
      setTimeout(() => bot.quit("done"), Number(seconds) * 1000);
    });
    bot.on("kicked", (reason) => log({ event: "kicked", bot: username, reason: String(reason) }));
    bot.on("error", (err) => log({ event: "error", bot: username, error: err.message }));
    bot.once("end", () => { log({ event: "left", bot: username }); resolve(); });
  });
}

await Promise.all(Array.from({ length: Number(count) }, (_, i) => spawnBot(i)));
