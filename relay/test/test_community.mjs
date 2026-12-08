// Local end-to-end test of communities (/setup, Discord login, private threads, presence):
//   node test/test_community.mjs        (from relay/)
// Runs a fake Discord API in this process and `wrangler dev --local` with a throwaway config
// (outside relay/, so .dev.vars is never loaded). No real Discord or Roblox calls are made.
import { spawn, execFileSync } from "node:child_process";
import { generateKeyPairSync, sign } from "node:crypto";
import { createServer } from "node:http";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const RELAY = resolve(import.meta.dirname, "..");
const PORT = Number(process.env.RELAY_PORT ?? 8792);
const FAKE = Number(process.env.FAKE_PORT ?? 8798);
const BASE = `http://127.0.0.1:${PORT}`;
const WORK = mkdtempSync(join(process.env.WORK_DIR ?? tmpdir(), "community-test-"));
const CONFIG = join(WORK, "wrangler.toml");
const PERSIST = join(WORK, "d1");
const APP = "testkey";
const APP_ID = "111111111111111111";
const GUILD = "222222222222222222";
const ALICE = "333333333333333333"; // Discord user, admin in GUILD
const BOB = "444444444444444444"; // Discord user in another server only
const CAROL = "666666666666666666"; // Discord user in GUILD, never checks in
const JOB3 = "9a1f6c3e-2b4d-4e8f-9a0b-1c2d3e4f5a6b";
const JOB = "0f8fad5b-d9cb-469f-a165-70867728950e";
const JOB2 = "7c9e6679-7425-40de-944b-e07fc1f90ae7";

// ---------- fake Discord ----------
const fake = {
  ids: 900000000000000000n,
  calls: [],
  channels: new Map(), // id -> { guild }
  webhooks: new Map(), // id -> { token, channel, deleted }
  threads: new Map(), // id -> { parent, name, type, invitable, members:Set, deleted }
  posts: [], // { webhook, thread, body }
  followups: [],
  messages: [],
  guilds: { [ALICE]: [GUILD, "555555555555555555"], [BOB]: ["555555555555555555"], [CAROL]: [GUILD] },
  codes: { goodA: ALICE, goodB: BOB, goodC: CAROL },
  refreshes: 0,
  commandPuts: [],
};
const nid = () => String(++fake.ids);

const server = createServer(async (req, res) => {
  let raw = "";
  for await (const c of req) raw += c;
  const url = new URL(req.url, "http://x");
  const p = url.pathname.replace(/^\/api\/v10/, "");
  const body = raw && (req.headers["content-type"] ?? "").includes("json") ? JSON.parse(raw) : raw;
  fake.calls.push({ method: req.method, p, auth: req.headers.authorization ?? "" });
  const send = (status, obj) => {
    res.writeHead(status, { "content-type": "application/json" });
    res.end(obj === undefined ? "" : JSON.stringify(obj));
  };
  const botAuth = req.headers.authorization === "Bot bottok";
  let m;
  if (req.method === "PUT" && (m = p.match(/^\/applications\/(\d+)\/commands$/))) {
    if (!botAuth) return send(401, { code: 0 });
    fake.commandPuts.push(body);
    return send(200, body);
  }
  if (req.method === "POST" && (m = p.match(/^\/guilds\/(\d+)\/channels$/))) {
    if (!botAuth) return send(401, { code: 0 });
    const id = nid();
    fake.channels.set(id, { guild: m[1], name: body.name });
    return send(201, { id, name: body.name });
  }
  if (req.method === "GET" && (m = p.match(/^\/guilds\/(\d+)$/))) return send(200, { id: m[1], name: "RP City" });
  if (req.method === "POST" && (m = p.match(/^\/channels\/(\d+)\/webhooks$/))) {
    const id = nid();
    fake.webhooks.set(id, { token: "whtok" + id, channel: m[1] });
    return send(200, { id, token: "whtok" + id });
  }
  if (req.method === "POST" && (m = p.match(/^\/channels\/(\d+)\/messages$/))) {
    fake.messages.push({ channel: m[1], body });
    return send(200, { id: nid() });
  }
  if (req.method === "POST" && (m = p.match(/^\/channels\/(\d+)\/threads$/))) {
    if (!fake.channels.has(m[1])) return send(404, { code: 10003 });
    const id = nid();
    fake.threads.set(id, { parent: m[1], name: body.name, type: body.type, invitable: body.invitable, members: new Set() });
    return send(201, { id });
  }
  if (req.method === "DELETE" && (m = p.match(/^\/channels\/(\d+)$/))) {
    const t = fake.threads.get(m[1]);
    if (!t || t.deleted) return send(404, { code: 10003 });
    t.deleted = true;
    fake.deletedThreads = (fake.deletedThreads ?? 0) + 1;
    return send(200, { id: m[1] });
  }
  if ((m = p.match(/^\/channels\/(\d+)\/thread-members\/(\d+)$/))) {
    const t = fake.threads.get(m[1]);
    if (!t || t.deleted) return send(404, { code: 10003 });
    if (req.method === "PUT") t.members.add(m[2]);
    else t.members.delete(m[2]);
    return send(204);
  }
  if ((m = p.match(/^\/webhooks\/(\d+)\/([^/]+)$/))) {
    if (m[1] === APP_ID) return send(404, {});
    const w = fake.webhooks.get(m[1]);
    if (!w || w.deleted || w.token !== m[2]) return send(404, { code: 10015 });
    if (req.method === "DELETE") {
      w.deleted = true;
      return send(204);
    }
    const tid = url.searchParams.get("thread_id");
    const t = fake.threads.get(tid);
    if (tid && (!t || t.deleted)) return send(404, { code: 10003 });
    fake.posts.push({ webhook: m[1], thread: tid, body });
    return send(200, { id: nid(), channel_id: tid });
  }
  if (req.method === "PATCH" && (m = p.match(/^\/webhooks\/(\d+)\/([^/]+)\/messages\/@original$/))) {
    fake.followups.push(body);
    return send(200, {});
  }
  if (req.method === "POST" && p === "/oauth2/token") {
    const f = new URLSearchParams(raw);
    if (req.headers.authorization !== "Basic " + Buffer.from(`${APP_ID}:sekrit`).toString("base64")) return send(401, { error: "invalid_client" });
    if (f.get("grant_type") === "authorization_code") {
      const who = fake.codes[f.get("code")];
      if (!who || f.get("redirect_uri") !== `${BASE}/oauth/callback`) return send(400, { error: "invalid_grant" });
      return send(200, { access_token: "at:" + who, refresh_token: "rt:" + who });
    }
    if (f.get("grant_type") === "refresh_token") {
      fake.refreshes++;
      const who = f.get("refresh_token").split(":")[1];
      return send(200, { access_token: "at:" + who, refresh_token: "rt2:" + who });
    }
    return send(400, { error: "unsupported_grant_type" });
  }
  if (req.method === "GET" && p.startsWith("/users/@me")) {
    const who = (req.headers.authorization ?? "").replace("Bearer at:", "");
    if (!fake.guilds[who]) return send(401, {});
    if (p === "/users/@me") return send(200, { id: who, username: who === ALICE ? "alice" : "bob", global_name: null });
    return send(200, fake.guilds[who].map((id) => ({ id })));
  }
  send(404, { code: 0, message: "fake: no route " + req.method + " " + p });
});
await new Promise((r) => server.listen(FAKE, "127.0.0.1", r));

// ---------- relay ----------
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
const wr = (...args) => execFileSync("npx", ["wrangler", ...args, "--config", CONFIG], { cwd: WORK, stdio: "pipe" }).toString();
wr("d1", "execute", "roblox-chat-relay", "--local", "--persist-to", PERSIST, "--file", join(RELAY, "schema.sql"));
const sql = (q) =>
  JSON.parse(wr("d1", "execute", "roblox-chat-relay", "--local", "--persist-to", PERSIST, "--json", "--command", q))[0].results;
sql("INSERT INTO profiles (user_id, username, avatar_url, fetched_at) VALUES ('101', 'AliceRBX', '', 9999999999999), ('202', 'BobRBX', '', 9999999999999)");

const dev = spawn("npx", ["wrangler", "dev", "--local", "--test-scheduled", "--port", String(PORT), "--persist-to", PERSIST,
  "--config", CONFIG, "--var", `APP_KEY:${APP}`, "--var", `DISCORD_PUBLIC_KEY:${pubHex}`, "--var", "ROBLOX_LOOKUPS:off",
  "--var", `DISCORD_API:http://127.0.0.1:${FAKE}/api/v10`, "--var", "DISCORD_BOT_TOKEN:bottok",
  "--var", `DISCORD_APP_ID:${APP_ID}`, "--var", "DISCORD_CLIENT_SECRET:sekrit"],
  { cwd: WORK, stdio: "ignore", detached: true });

let pass = 0, fail = 0;
const check = (name, ok, extra = "") => {
  ok ? pass++ : fail++;
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : " " + extra}`);
};
const app = (path, body) =>
  fetch(BASE + path, body === undefined
    ? { headers: { "x-app-key": APP } }
    : { method: "POST", headers: { "x-app-key": APP, "content-type": "application/json" }, body: JSON.stringify(body) });
async function discord(payload) {
  const ts = String(Math.floor(Date.now() / 1000));
  const raw = JSON.stringify(payload);
  const sig = sign(null, Buffer.from(ts + raw), privateKey).toString("hex");
  return fetch(BASE + "/interactions", {
    method: "POST",
    headers: { "content-type": "application/json", "x-signature-ed25519": sig, "x-signature-timestamp": ts },
    body: raw,
  });
}
const cmd = (name, userId, perms, options = []) => ({
  type: 2, token: "itok" + Math.random(), guild_id: GUILD,
  member: { user: { id: userId, username: "u" + userId.slice(0, 3) }, permissions: perms },
  data: { name, options },
});
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, ms = 5000) {
  for (let t = 0; t < ms; t += 100) {
    if (fn()) return true;
    await wait(100);
  }
  return false;
}
const msg = (userId, jobId, text, lobbies = []) =>
  app("/message", { userId, rpName: "Rp", jobId, placeId: "606849621", universeId: "", text, lobbies, scene: "" });

try {
  for (let i = 0; i < 60; i++) {
    try { if ((await fetch(BASE + "/health")).ok) break; } catch {}
    await wait(500);
  }

  // Invite link
  let r = await fetch(BASE + "/invite", { redirect: "manual" });
  const inv = new URL(r.headers.get("location") ?? "http://x");
  check("/invite -> Discord with bot + commands scope and permissions",
    r.status === 302 && inv.searchParams.get("client_id") === APP_ID && inv.searchParams.get("scope") === "bot applications.commands" && /^\d+$/.test(inv.searchParams.get("permissions")),
    r.headers.get("location"));

  // Before setup
  let j = await (await discord(cmd("status", ALICE, "0"))).json();
  check("/status before setup", /isn't set up/.test(j.data.content));
  j = await (await discord(cmd("setup", ALICE, "0"))).json();
  check("/setup refused without Manage Server", /Manage Server/.test(j.data.content));

  // Setup by an admin: deferred reply, then follow-up
  j = await (await discord(cmd("setup", ALICE, String(1 << 5)))).json();
  check("/setup answers 'thinking' (deferred, private)", j.type === 5 && j.data.flags === 64, JSON.stringify(j));
  check("/setup follow-up says Done", await until(() => fake.followups.some((f) => /^Done!/.test(f.content))), JSON.stringify(fake.followups));
  const g = sql(`SELECT * FROM guilds WHERE guild_id = '${GUILD}'`)[0];
  check("guild saved with its own channel and webhook", g && fake.channels.has(g.channel_id) && fake.webhooks.has(g.webhook_id) && g.name === "RP City", JSON.stringify(g));
  check("channel is #roblox-chat", fake.channels.get(g?.channel_id)?.name === "roblox-chat");
  check("welcome message posted in the channel", fake.messages.some((m) => m.channel === g?.channel_id && /set up here/.test(m.body.content)));
  j = await (await discord(cmd("status", ALICE, "0"))).json();
  check("/status after setup", /Set up/.test(j.data.content), j.data.content);

  // Not linked yet: message has nowhere to go
  r = await msg("101", JOB, "hello before link");
  j = await r.json();
  check("unlinked player without forum: server = 'no Discord linked'", j.results.server === "no Discord linked", JSON.stringify(j));

  // Discord login
  j = await (await app("/link/start", { userId: "101" })).json();
  check("/link/start gives a login url", j.url === `${BASE}/oauth/start?c=${j.code}`, JSON.stringify(j));
  r = await fetch(j.url, { redirect: "manual" });
  const auth = new URL(r.headers.get("location") ?? "http://x");
  check("/oauth/start -> Discord authorize with identify+guilds and state",
    r.status === 302 && auth.host === "discord.com" && auth.searchParams.get("scope") === "identify guilds" && auth.searchParams.get("state") === j.code && auth.searchParams.get("redirect_uri") === `${BASE}/oauth/callback`,
    r.headers.get("location"));
  r = await fetch(`${BASE}/oauth/callback?code=goodA&state=${j.code}`);
  let html = await r.text();
  check("callback: Linked page names both accounts", r.status === 200 && /Linked!/.test(html) && /alice/.test(html) && /AliceRBX/.test(html), html.slice(0, 300));
  r = await fetch(`${BASE}/oauth/callback?code=goodA&state=${j.code}`);
  check("callback: code can't be reused", r.status === 400);
  r = await fetch(`${BASE}/oauth/callback?error=access_denied&state=ABCDEF`);
  check("callback: cancel shows a friendly page and is noted", r.status === 200 && /cancelled/.test(await r.text()) && /access_denied/.test(sql("SELECT value FROM settings WHERE key = 'oauth_last_error'")[0]?.value ?? ""));
  r = await fetch(`${BASE}/oauth/callback?code=<script>&state=<b>`);
  check("callback: junk refused", r.status === 400);
  j = await (await app("/link/status?userId=101")).json();
  check("status: linked as alice, community RP City", j.linked && j.discordName === "alice" && j.communities.length === 1 && j.communities[0] === "RP City", JSON.stringify(j));
  check("only the bot's servers count as communities", sql(`SELECT COUNT(*) AS n FROM user_guilds WHERE discord_id = '${ALICE}'`)[0].n === 2);

  // Not checked in: a Roblox server gets no new thread
  j = await (await app("/presence", { userId: "101", jobId: JOB, placeId: "606849621", universeId: "", lobbies: [] })).json();
  check("not checked in: presence makes no server thread", /checkin/.test(j.communities?.["RP City"]?.[`server:${JOB}`] ?? "") &&
    sql(`SELECT COUNT(*) AS n FROM guild_threads`)[0].n === 0, JSON.stringify(j));
  j = await (await discord(cmd("checkin", BOB, "0"))).json();
  check("/checkin refused when not linked", /Link your Roblox account first/.test(j.data.content), j.data.content);
  j = await (await discord(cmd("checkin", ALICE, "0"))).json();
  check("/checkin: checked in for 24 hours", /^Checked in here until <t:\d+:f>/.test(j.data.content), j.data.content);
  const ciUntil = sql(`SELECT until_at FROM checkins WHERE discord_id = '${ALICE}'`)[0]?.until_at;
  check("check-in saved for 24 hours", Math.abs(ciUntil - Date.now() - 24 * 3600e3) < 60e3);
  j = await (await discord(cmd("status", ALICE, "0"))).json();
  check("/status shows you're checked in here", /checked in here until/.test(j.data.content), j.data.content);
  j = await (await app("/link/status?userId=101")).json();
  check("app link status shows the check-in", j.checkedIn?.name === "RP City" && j.checkedIn.until === ciUntil, JSON.stringify(j));

  // Presence: joining a Roblox server makes a private thread and adds the player
  j = await (await app("/presence", { userId: "101", jobId: JOB, placeId: "606849621", universeId: "", lobbies: [] })).json();
  check("presence result", j.communities?.["RP City"]?.[`server:${JOB}`] === true, JSON.stringify(j));
  const st = sql(`SELECT thread_id FROM guild_threads WHERE key = 'server:${JOB}'`)[0];
  const th = fake.threads.get(st?.thread_id);
  check("server thread is private, not invitable, in the community channel",
    th && th.type === 12 && th.invitable === false && th.parent === g.channel_id && /Roblox server · 0f8fad5b/.test(th.name), JSON.stringify(th));
  check("player added to the thread", th?.members.has(ALICE));
  check("join link posted in the new thread", fake.posts.some((p) => p.thread === st?.thread_id && /Join this server/.test(p.body.content)));
  const callsBefore = fake.calls.length;
  await app("/presence", { userId: "101", jobId: JOB, placeId: "606849621", universeId: "", lobbies: [] });
  check("repeat presence makes no Discord calls", fake.calls.length === callsBefore, JSON.stringify(fake.calls.slice(callsBefore)));

  // Message goes to the thread through the community webhook
  r = await msg("101", JOB, "hi from roblox");
  j = await r.json();
  const post = fake.posts.at(-1);
  check("message posted via the community webhook into the private thread",
    j.ok && j.results.server === true && post.thread === st.thread_id && post.webhook === g.webhook_id && post.body.content === "hi from roblox" && post.body.username === "Rp (AliceRBX)",
    JSON.stringify({ j, post }));
  j = await (await app(`/feed?jobId=${JOB}`)).json();
  check("message stored for the app's chat panel", j.messages.some((m) => m.text === "hi from roblox"));

  // New server via message (no presence first)
  r = await msg("101", JOB2, "second server");
  const st2 = sql(`SELECT thread_id FROM guild_threads WHERE key = 'server:${JOB2}'`)[0];
  check("first message in a new server makes its thread and adds the player",
    (await r.json()).results.server === true && fake.threads.get(st2?.thread_id)?.members.has(ALICE));

  // Lobbies (no forum webhook set)
  j = await (await app("/lobbies", { userId: "101", rpName: "Rp" })).json();
  const code = j.code;
  check("lobby created without a forum webhook", /^[A-Z2-9]{4}$/.test(code ?? ""), JSON.stringify(j));
  check("lobby exists", (await (await app(`/lobbies/${code}`)).json()).exists === true);
  await app("/presence", { userId: "101", jobId: JOB, placeId: "606849621", universeId: "", lobbies: [code] });
  const lt = sql(`SELECT thread_id FROM guild_threads WHERE key = 'lobby:${code}'`)[0];
  check("lobby thread made and player added", fake.threads.get(lt?.thread_id)?.members.has(ALICE) && fake.threads.get(lt.thread_id).name === `Lobby ${code}`);
  r = await msg("101", JOB, "server and lobby", [code]);
  j = await r.json();
  check("message reaches server and lobby threads", j.results.server === true && j.results[code] === true, JSON.stringify(j));
  check("posted twice (server + lobby)", fake.posts.slice(-2).map((p) => p.thread).sort().join() === [st.thread_id, lt.thread_id].sort().join());
  await app("/presence", { userId: "101", jobId: JOB, placeId: "606849621", universeId: "", lobbies: [] });
  check("leaving the lobby removes the player from its thread", !fake.threads.get(lt.thread_id).members.has(ALICE));
  check("...but not from the server thread", fake.threads.get(st.thread_id).members.has(ALICE));

  // Thread deleted in Discord -> new one
  fake.threads.get(st.thread_id).deleted = true;
  r = await msg("101", JOB, "after delete");
  const st3 = sql(`SELECT thread_id FROM guild_threads WHERE key = 'server:${JOB}'`)[0];
  check("deleted thread is re-created", (await r.json()).results.server === true && st3.thread_id !== st.thread_id && fake.threads.get(st3.thread_id).members.has(ALICE));

  // Slash commands registered by the relay itself
  check("relay registered the slash commands by itself (once)",
    fake.commandPuts.length === 1 && fake.commandPuts[0].some((c) => c.name === "filter") && sql("SELECT value FROM settings WHERE key = 'commands_version'")[0]?.value,
    JSON.stringify(fake.commandPuts.map((c) => c.map?.((x) => x.name))));

  // Relay-wide filter
  sql("INSERT INTO filter_words (word, created_at) VALUES ('zonkword', 0)");
  sql("INSERT INTO settings (key, value) VALUES ('filter_version', 'v-test') ON CONFLICT(key) DO UPDATE SET value = excluded.value");
  await wait(61000); // filter version is re-checked once a minute
  j = await (await msg("101", JOB, "you z0nkword ok")).json();
  check("relay-wide filter hides words in community posts", fake.posts.at(-1).body.content === "you ######## ok", fake.posts.at(-1).body.content);

  // /filter for this community
  const sub = (name, words) => [{ name, type: 1, options: words === undefined ? [] : [{ name: "words", type: 3, value: words }] }];
  j = await (await discord(cmd("filter", BOB, "0", sub("add", "blorp")))).json();
  check("/filter refused without Manage Server", /Manage Server/.test(j.data.content));
  j = await (await discord(cmd("filter", ALICE, String(1 << 5), sub("add", "Blorp, two  words, blorp")))).json();
  check("/filter add", /Added 2 word/.test(j.data.content) && j.data.flags === 64, j.data.content);
  j = await (await discord(cmd("filter", ALICE, String(1 << 5), sub("list")))).json();
  check("/filter list (spoilered)", /\|\|blorp\|\|/.test(j.data.content) && /\|\|two words\|\|/.test(j.data.content), j.data.content);
  await wait(61000); // per-server filter cache is one minute
  j = await (await msg("101", JOB, "a bl0rp and two_words here")).json();
  check("community's own words hidden in its posts", fake.posts.at(-1).body.content === "a ##### and ######### here", fake.posts.at(-1).body.content);
  j = await (await app(`/feed?jobId=${JOB}`)).json();
  check("...but the app's history only uses the relay-wide list", j.messages.at(-1).text === "a bl0rp and two_words here", JSON.stringify(j.messages.at(-1)));
  j = await (await discord(cmd("filter", ALICE, String(1 << 5), sub("remove", "blorp, nothere")))).json();
  check("/filter remove", /Removed 1 word/.test(j.data.content), j.data.content);

  // Bob: linked, but not in the community's server
  j = await (await app("/link/start", { userId: "202" })).json();
  await fetch(`${BASE}/oauth/callback?code=goodB&state=${j.code}`);
  j = await (await app("/link/status?userId=202")).json();
  check("Bob linked with no communities", j.linked && j.communities.length === 0, JSON.stringify(j));
  const n0 = fake.posts.length;
  j = await (await msg("202", JOB, "bob here")).json();
  check("Bob's message goes to no community", fake.posts.length === n0 && j.results.server !== true, JSON.stringify(j));
  // Using a command in the server counts as membership
  await discord(cmd("status", BOB, "0"));
  j = await (await app("/link/status?userId=202")).json();
  check("using a command in a server adds it to the player's communities", j.communities[0] === "RP City", JSON.stringify(j));

  // Guild list refresh after 6 hours
  sql(`UPDATE discord_tokens SET guilds_at = 0 WHERE discord_id = '${ALICE}'`);
  fake.guilds[ALICE] = ["555555555555555555"]; // Alice left RP City
  await app("/link/status?userId=101");
  j = await (await app("/link/status?userId=101")).json();
  check("stale server list is refreshed with the refresh token", fake.refreshes === 1 && j.communities.length === 0, JSON.stringify(j));
  fake.guilds[ALICE] = [GUILD];
  sql(`UPDATE discord_tokens SET guilds_at = 0 WHERE discord_id = '${ALICE}'`);
  await app("/link/status?userId=101");

  // Blocked users can't link or presence
  sql("INSERT INTO blocked_users (user_id, reason, created_at) VALUES ('303', 'x', 0)");
  check("blocked user can't start a link", (await app("/link/start", { userId: "303" })).status === 403);
  check("blocked user can't send presence", (await app("/presence", { userId: "303", jobId: JOB, lobbies: [] })).status === 403);
  check("presence: bad jobId refused", (await app("/presence", { userId: "101", jobId: "nope", lobbies: [] })).status === 400);
  check("presence needs the app key", (await fetch(BASE + "/presence", { method: "POST", body: "{}" })).status === 401);

  // Carol: linked, in RP City, never checked in
  j = await (await app("/link/start", { userId: "202" })).json();
  await fetch(`${BASE}/oauth/callback?code=goodC&state=${j.code}`);
  r = await msg("202", JOB, "carol in alice's server");
  j = await r.json();
  check("not checked in: chat still goes into an existing server thread", j.results.server === true &&
    fake.posts.at(-1).body.content === "carol in alice's server" && fake.threads.get(fake.posts.at(-1).thread)?.members.has(CAROL), JSON.stringify(j));
  r = await msg("202", JOB3, "carol alone");
  j = await r.json();
  check("not checked in: no new thread for a server with none", j.results.server !== true &&
    !sql(`SELECT COUNT(*) AS n FROM guild_threads WHERE key = 'server:${JOB3}'`)[0].n, JSON.stringify(j));

  // Empty Roblox servers: their threads are deleted by the cleanup
  const job1Thread = sql(`SELECT thread_id FROM guild_threads WHERE key = 'server:${JOB}'`)[0].thread_id;
  const job2Thread = sql(`SELECT thread_id FROM guild_threads WHERE key = 'server:${JOB2}'`)[0].thread_id;
  await app("/presence", { userId: "101", jobId: JOB, placeId: "606849621", universeId: "", lobbies: [] });
  await app("/presence", { userId: "202", jobId: "", lobbies: [] }); // Carol left the game
  sql(`UPDATE guild_threads SET claimed_at = ${Date.now() - 10 * 60e3} WHERE key LIKE 'server:%'`);
  r = await fetch(BASE + "/__scheduled?cron=*/10+*+*+*+*");
  await until(() => fake.threads.get(job2Thread)?.deleted);
  check("cleanup deletes the thread of a server nobody is in", fake.threads.get(job2Thread)?.deleted === true &&
    !sql(`SELECT COUNT(*) AS n FROM guild_threads WHERE key = 'server:${JOB2}'`)[0].n);
  check("...and keeps the thread of a server someone is still in", !fake.threads.get(job1Thread)?.deleted &&
    sql(`SELECT COUNT(*) AS n FROM guild_threads WHERE key = 'server:${JOB}'`)[0].n === 1);
  check("lobby threads are never swept", sql(`SELECT COUNT(*) AS n FROM guild_threads WHERE key LIKE 'lobby:%'`)[0].n >= 1);
  sql(`UPDATE server_presence SET seen_at = 0`);
  await fetch(BASE + "/__scheduled?cron=*/10+*+*+*+*");
  await until(() => fake.threads.get(job1Thread)?.deleted);
  check("a server nobody has reported for 30 minutes counts as empty", fake.threads.get(job1Thread)?.deleted === true);
  r = await msg("101", JOB, "back again");
  check("coming back makes a fresh thread", (await r.json()).results.server === true &&
    sql(`SELECT thread_id FROM guild_threads WHERE key = 'server:${JOB}'`)[0]?.thread_id !== job1Thread);

  // /checkout
  j = await (await discord(cmd("checkout", ALICE, "0"))).json();
  check("/checkout", /^Checked out/.test(j.data.content), j.data.content);
  r = await msg("101", JOB2, "after checkout");
  check("after /checkout no new server threads", (await r.json()).results.server !== true);
  await discord(cmd("checkin", ALICE, "0"));

  // Name colour + custom picture
  const PNG = Buffer.from("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082", "hex");
  const put = (path, bytes, method = "PUT") =>
    fetch(BASE + path, { method, headers: { "x-app-key": APP, "content-type": "application/octet-stream" }, body: bytes });
  j = await (await app("/profile?userId=101")).json();
  check("profile: default has no colour and lists colours", j.color === "" && j.colors.blue === "#268BD2" && j.custom === false, JSON.stringify(j));
  check("profile: unknown colour refused", (await app("/profile", { userId: "101", color: "rainbow" })).status === 400);
  check("profile: needs the app key", (await fetch(BASE + "/profile?userId=101")).status === 401);
  j = await (await app("/profile", { userId: "101", color: "blue" })).json();
  check("profile: colour saved", j.ok && j.colorHex === "#268BD2", JSON.stringify(j));
  check("avatar: not an image refused", (await put("/profile/avatar?userId=101", Buffer.from("hello world, not an image"))).status === 415);
  check("avatar: too big refused", (await put("/profile/avatar?userId=101", Buffer.concat([PNG, Buffer.alloc(310 * 1024)]))).status === 413);
  j = await (await put("/profile/avatar?userId=101", PNG)).json();
  const avPath = new URL(j.avatarUrl ?? "http://x/none").pathname;
  check("avatar: uploaded", j.ok && /^\/avatar\/101\/[0-9a-f]{16}\.png$/.test(avPath), JSON.stringify(j));
  r = await fetch(BASE + avPath);
  const got = Buffer.from(await r.arrayBuffer());
  check("avatar: served publicly as PNG, cached", r.status === 200 && r.headers.get("content-type") === "image/png" &&
    /immutable/.test(r.headers.get("cache-control")) && got.equals(PNG));
  check("avatar: wrong hash is 404", (await fetch(BASE + "/avatar/101/0000000000000000.png")).status === 404);
  const before = fake.posts.length;
  await msg("101", JOB, "coloured hello");
  await until(() => fake.posts.length > before);
  const cpost = fake.posts.slice(before).find((x) => /coloured hello/.test(x.body?.content ?? ""))?.body;
  check("Discord: name in the chosen colour as an ansi line, custom picture",
    cpost?.content === "```ansi\n\u001b[1;34mRp\u001b[0m: coloured hello\n```" && cpost.username === "Rp (AliceRBX)" &&
    cpost.avatar_url?.endsWith(avPath) && !("_color" in cpost), JSON.stringify(cpost));
  sql("UPDATE user_prefs SET color = 'purple' WHERE user_id = '101'");
  j = await (await app("/profile?userId=101")).json();
  check("old Roblox colour read as the nearest Discord one", j.color === "pink" && j.colorHex === "#D33682", JSON.stringify(j));
  await app("/profile", { userId: "101", color: "blue" });
  j = await (await app(`/feed?jobId=${JOB}`)).json();
  const fm = j.messages.find((m) => m.text === "coloured hello");
  check("feed: carries the colour and picture, plain name and text", fm?.color === "#268BD2" && fm?.avatarUrl?.endsWith(avPath) && fm.name === "Rp (AliceRBX)", JSON.stringify(fm));
  r = await put("/profile/avatar?userId=101", undefined, "DELETE");
  j = await (await app("/profile?userId=101")).json();
  check("avatar: removed, back to the Roblox picture; colour kept", r.status === 200 && j.custom === false && j.color === "blue", JSON.stringify(j));
  check("avatar: old picture link now 404", (await fetch(BASE + avPath)).status === 404);
  check("profile: blocked user can't set a colour", (await app("/profile", { userId: "303", color: "red" })).status === 403);
  await app("/profile", { userId: "101", color: "" });

  // Webhook deleted in Discord -> community forgotten until /setup again
  fake.webhooks.get(g.webhook_id).deleted = true;
  j = await (await msg("101", JOB, "after webhook delete")).json();
  check("deleted webhook: friendly reason", JSON.stringify(j.communities).includes("needs /setup again"), JSON.stringify(j));
  j = await (await discord(cmd("status", ALICE, "0"))).json();
  check("community forgotten after its webhook was deleted", /isn't set up/.test(j.data.content));

  // Setup again with a chosen channel, then remove
  fake.channels.set("777777777777777777", { guild: GUILD, name: "chosen" });
  await discord(cmd("setup", ALICE, String(1 << 3), [{ name: "channel", type: 7, value: "777777777777777777" }]));
  await until(() => sql(`SELECT channel_id FROM guilds WHERE guild_id = '${GUILD}'`)[0]?.channel_id === "777777777777777777");
  check("/setup channel: uses the chosen channel (Administrator counts as admin)", sql(`SELECT channel_id FROM guilds`)[0]?.channel_id === "777777777777777777");
  const g2 = sql(`SELECT * FROM guilds`)[0];
  await discord(cmd("remove", ALICE, String(1 << 5)));
  await until(() => sql(`SELECT COUNT(*) AS n FROM guilds`)[0].n === 0);
  check("/remove deletes the webhook and the community", fake.webhooks.get(g2.webhook_id)?.deleted === true && sql(`SELECT COUNT(*) AS n FROM guild_threads`)[0].n === 0);

  // Old link code command still works
  j = await (await app("/link/start", { userId: "101" })).json();
  j = await (await discord({ ...cmd("link", ALICE, "0", [{ name: "code", type: 3, value: j.code }]) })).json();
  check("/link CODE still works", /Linked!/.test(j.data.content), JSON.stringify(j));

  // Cron cleanup keeps working with the new tables
  r = await fetch(BASE + "/__scheduled?cron=17+*+*+*+*");
  check("hourly cleanup runs", r.status === 200);
} catch (e) {
  fail++;
  console.log("FAIL", e.stack);
} finally {
  try { process.kill(-dev.pid, "SIGTERM"); } catch {}
  await wait(800);
  try { process.kill(-dev.pid, "SIGKILL"); } catch {}
  server.close();
  rmSync(WORK, { recursive: true, force: true });
}
console.log(`\n${pass} passed, ${fail} failed`);
process.exit(fail ? 1 : 0);
