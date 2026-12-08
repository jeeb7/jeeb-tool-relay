// Local end-to-end test of Discord linking: `node test/test_link.mjs` (from relay/).
// Starts `wrangler dev --local` with a throwaway config (outside relay/, so .dev.vars is never loaded),
// signs fake Discord interactions with a fresh Ed25519 key, and stops everything at the end.
// No Discord or Roblox calls are made.
import { spawn, execFileSync } from "node:child_process";
import { generateKeyPairSync, sign } from "node:crypto";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const RELAY = resolve(import.meta.dirname, "..");
const PORT = Number(process.env.RELAY_PORT ?? 8791);
const BASE = `http://127.0.0.1:${PORT}`;
const WORK = mkdtempSync(join(process.env.WORK_DIR ?? tmpdir(), "link-test-"));
const CONFIG = join(WORK, "wrangler.toml");
const PERSIST = join(WORK, "d1");
const APP = "testkey";

writeFileSync(CONFIG, `name = "roblox-chat-relay"
main = "${join(RELAY, "src/index.js")}"
compatibility_date = "2026-11-01"
[[d1_databases]]
binding = "DB"
database_name = "roblox-chat-relay"
database_id = "00000000-0000-0000-0000-000000000000"
`);

const { publicKey, privateKey } = generateKeyPairSync("ed25519");
const pubHex = publicKey.export({ format: "der", type: "spki" }).subarray(-32).toString("hex");
const other = generateKeyPairSync("ed25519").privateKey;

const wr = (...args) =>
  execFileSync("npx", ["wrangler", ...args, "--config", CONFIG], { cwd: WORK, stdio: "pipe" }).toString();
wr("d1", "execute", "roblox-chat-relay", "--local", "--persist-to", PERSIST, "--file", join(RELAY, "schema.sql"));
const sql = (q) =>
  JSON.parse(wr("d1", "execute", "roblox-chat-relay", "--local", "--persist-to", PERSIST, "--json", "--command", q))[0].results;
sql("INSERT INTO profiles (user_id, username, avatar_url, fetched_at) VALUES ('111', 'TestPlayer', '', 0)");
sql("INSERT INTO blocked_users (user_id, reason, created_at) VALUES ('999', 'test', 0)");

let pass = 0, fail = 0;
const check = (name, ok, extra = "") => {
  ok ? pass++ : fail++;
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : " " + extra}`);
};

const dev = spawn("npx", ["wrangler", "dev", "--local", "--test-scheduled", "--port", String(PORT), "--persist-to", PERSIST,
  "--config", CONFIG, "--var", `APP_KEY:${APP}`, "--var", "WEBHOOK_URL:http://127.0.0.1:9/none",
  "--var", `DISCORD_PUBLIC_KEY:${pubHex}`, "--var", "ROBLOX_LOOKUPS:off"],
  { cwd: WORK, stdio: "ignore", detached: true });

async function waitUp() {
  for (let i = 0; i < 60; i++) {
    try { if ((await fetch(BASE + "/health")).ok) return; } catch {}
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error("wrangler dev did not start");
}

const app = (path, body) =>
  fetch(BASE + path, body === undefined
    ? { headers: { "x-app-key": APP } }
    : { method: "POST", headers: { "x-app-key": APP, "content-type": "application/json" }, body: JSON.stringify(body) });

async function discord(payload, { key = privateKey, tamper = false, ts = String(Math.floor(Date.now() / 1000)) } = {}) {
  const raw = JSON.stringify(payload);
  const sig = sign(null, Buffer.from(ts + raw), key).toString("hex");
  return fetch(BASE + "/interactions", {
    method: "POST",
    headers: { "content-type": "application/json", "x-signature-ed25519": sig, "x-signature-timestamp": ts },
    body: tamper ? raw.replace("link", "lunk") : raw,
  });
}
const member = (id, name) => ({ member: { user: { id, username: name, global_name: null } } });
const cmd = (name, user, code) => ({
  type: 2, ...user, data: { name, options: code === undefined ? [] : [{ name: "code", type: 3, value: code }] },
});

try {
  await waitUp();

  // Signature checks
  let r = await discord({ type: 1 });
  check("PING with good signature -> type 1", r.status === 200 && (await r.json()).type === 1);
  r = await discord({ type: 1 }, { key: other });
  check("wrong key -> 401", r.status === 401);
  r = await discord(cmd("link", member("5", "a"), "ABCDEF"), { tamper: true });
  check("tampered body -> 401", r.status === 401);
  r = await fetch(BASE + "/interactions", { method: "POST", body: "{}" });
  check("no signature -> 401", r.status === 401);
  r = await fetch(BASE + "/interactions", { method: "POST", headers: { "x-app-key": APP }, body: "{}" });
  check("app key alone does not open /interactions", r.status === 401);

  // App side needs the app key
  r = await fetch(BASE + "/link/start", { method: "POST", body: JSON.stringify({ userId: "111" }) });
  check("/link/start without app key -> 401", r.status === 401);
  r = await app("/link/start", { userId: "abc" });
  check("/link/start bad userId -> 400", r.status === 400);
  r = await app("/link/start", { userId: "999" });
  check("/link/start blocked user -> 403", r.status === 403);

  r = await app("/link/status?userId=111");
  let s = await r.json();
  check("status before linking: not linked", r.status === 200 && s.linked === false && s.discordName === null);

  // First code, then a second one replaces it
  const c1 = (await (await app("/link/start", { userId: "111" })).json()).code;
  const st = await (await app("/link/start", { userId: "111" })).json();
  check("code shape and expiry", /^[A-HJ-NP-Z2-9]{6}$/.test(st.code) && st.expiresIn === 600, JSON.stringify(st));
  r = await discord(cmd("link", member("700", "alice"), c1));
  let j = await r.json();
  check("old code no longer works", j.type === 4 && /expired/.test(j.data.content) && j.data.flags === 64, JSON.stringify(j));

  r = await discord(cmd("link", member("700", "alice"), "nope"));
  j = await r.json();
  check("malformed code -> friendly reply", /doesn't look like/.test(j.data.content));

  // Link (lower-case and spaces accepted)
  r = await discord(cmd("link", member("700", "alice"), ` ${st.code.toLowerCase()} `));
  j = await r.json();
  check("link succeeds, names the Roblox user, ephemeral, no mentions",
    j.type === 4 && /TestPlayer/.test(j.data.content) && j.data.flags === 64 && j.data.allowed_mentions?.parse?.length === 0,
    JSON.stringify(j));
  s = await (await app("/link/status?userId=111")).json();
  check("status after linking", s.linked === true && s.discordName === "alice", JSON.stringify(s));
  r = await discord(cmd("link", member("701", "mallory"), st.code));
  j = await r.json();
  check("code is single-use", /expired/.test(j.data.content));

  // Same Discord account links a second Roblox account: the old link is replaced
  const c3 = (await (await app("/link/start", { userId: "222" })).json()).code;
  await discord(cmd("link", member("700", "alice"), c3));
  const rows = sql("SELECT user_id, discord_id FROM discord_links ORDER BY user_id");
  check("one Discord account <-> one Roblox account", rows.length === 1 && rows[0].user_id === "222", JSON.stringify(rows));
  s = await (await app("/link/status?userId=111")).json();
  check("old Roblox account now unlinked", s.linked === false);

  // Expired code
  const c4 = (await (await app("/link/start", { userId: "333" })).json()).code;
  sql(`UPDATE link_codes SET expires_at = 1 WHERE code = '${c4}'`);
  j = await (await discord(cmd("link", member("702", "bob"), c4))).json();
  check("expired code refused", /expired/.test(j.data.content));

  // Unlink deletes everything kept about the Discord account
  sql("INSERT OR REPLACE INTO discord_tokens (discord_id, refresh_token, guilds_at) VALUES ('700', 'rt', 0)");
  sql("INSERT OR REPLACE INTO checkins (discord_id, guild_id, until_at) VALUES ('700', '1', 9999999999999)");
  j = await (await discord(cmd("unlink", member("700", "alice")))).json();
  check("unlink", /^Unlinked/.test(j.data.content));
  check("unlink deletes the login token, server list and check-in",
    ["discord_tokens", "user_guilds", "checkins"].every((t) => sql(`SELECT COUNT(*) AS n FROM ${t} WHERE discord_id = '700'`)[0].n === 0));
  r = await fetch(BASE + "/privacy");
  const priv = await r.text();
  check("privacy page is public HTML and covers the 24-hour limit and /unlink", r.status === 200 &&
    /text\/html/.test(r.headers.get("content-type")) && /24 hours/.test(priv) && /\/unlink/.test(priv) && /13/.test(priv));
  j = await (await discord(cmd("unlink", member("700", "alice")))).json();
  check("unlink twice", /isn't linked/.test(j.data.content));
  s = await (await app("/link/status?userId=222")).json();
  check("status after unlink", s.linked === false);

  // DM (no member) and unknown command
  j = await (await discord({ type: 2, user: { id: "703", username: "dm" }, data: { name: "unlink" } })).json();
  check("works from a DM user object too", j.type === 4);
  j = await (await discord(cmd("whatever", member("700", "alice")))).json();
  check("unknown command", /Unknown/.test(j.data.content));

  // Cron cleanup removes expired codes
  sql("INSERT INTO link_codes (code, user_id, expires_at) VALUES ('ZZZZZZ', '444', 1)");
  await fetch(BASE + "/__scheduled?cron=17+*+*+*+*").catch(() => {});
  await new Promise((r) => setTimeout(r, 1500));
  check("hourly cleanup removes expired codes", sql("SELECT code FROM link_codes WHERE code = 'ZZZZZZ'").length === 0);

  // Existing routes untouched
  r = await app("/feed?jobId=");
  check("/feed still works", r.status === 200);
} catch (e) {
  fail++;
  console.log("FAIL", e.stack);
} finally {
  try { process.kill(-dev.pid, "SIGTERM"); } catch {}
  await new Promise((r) => setTimeout(r, 800));
  try { process.kill(-dev.pid, "SIGKILL"); } catch {}
  rmSync(WORK, { recursive: true, force: true });
}
console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
