// Communities: any Discord server can add the bot and type /setup. After that, players who linked
// their Discord account (and are members of that server) have their chat posted there too:
//
//   * /setup makes (or uses) a text channel and a webhook in it. Nothing for the owner to copy.
//   * Each Roblox server and each lobby gets a PRIVATE thread in that channel, per community.
//   * The bot adds a linked player to the thread of the Roblox server they are in, and of each lobby
//     they are in (POST /presence from the app, and again on their first message there).
//     Leaving a lobby removes them from its thread; leaving a Roblox server does not (they keep the history).
//   * Messages are posted with the community's own webhook, so each player's avatar and name show.
//
// Which communities a player is in comes from Discord login (OAuth2 "guilds" scope, see link.js),
// refreshed every few hours, plus any server where they used one of the bot's commands.
//
// Tables (schema.sql): guilds, user_guilds, guild_threads, thread_members, discord_tokens.
// Secrets/vars: DISCORD_BOT_TOKEN (secret), DISCORD_APP_ID (var). DISCORD_API overrides the API base (tests).

export const MAX_COMMUNITIES = 3; // per player per message: keeps one message well under Workers' subrequest limit
const PRIVATE_THREAD = 12;
const ARCHIVE_MINUTES = 10080; // a week
const CLAIM_STALE_MS = 20_000;
const SUPPRESS_EMBEDS = 4;
const API_TIMEOUT_MS = 5000;
const MAX_WAIT_MS = 2000;
export const SERVER_THREAD_KEEP_MS = 7 * 24 * 60 * 60 * 1000;
export const CHECKIN_MS = 24 * 60 * 60 * 1000; // /checkin lasts this long
export const SERVER_IDLE_MS = 30 * 60_000; // a Roblox server with no app user seen for this long counts as empty
const SERVER_THREAD_MIN_AGE_MS = 5 * 60_000; // never delete a thread younger than this
const SWEEP_MAX = 40; // threads deleted per cleanup run (Workers' subrequest limit is 50)

// Permissions the bot asks for when it is added (see /invite).
export const BOT_PERMISSIONS =
  (1n << 4n) | // Manage Channels: /setup can make #roblox-chat
  (1n << 10n) | // View Channels
  (1n << 11n) | // Send Messages
  (1n << 16n) | // Read Message History
  (1n << 29n) | // Manage Webhooks: /setup makes its own webhook
  (1n << 34n) | // Manage Threads: add/remove people in private threads
  (1n << 36n) | // Create Private Threads
  (1n << 38n); // Send Messages in Threads

export function apiBase(env) {
  return (env.DISCORD_API || "https://discord.com/api/v10").replace(/\/$/, "");
}

// ---------- Discord REST ----------

const resetAt = new Map(); // per webhook / per route, in this isolate

async function call(url, init, limitKey, deadline) {
  for (let i = 0; i < 2; i++) {
    const wait = (resetAt.get(limitKey) ?? 0) - Date.now();
    if (wait > MAX_WAIT_MS || (deadline && Date.now() + Math.max(wait, 0) >= deadline))
      return { ok: false, status: 429, body: null };
    if (wait > 0) await sleep(wait);
    let r;
    try {
      r = await fetch(url, { ...init, signal: AbortSignal.timeout(API_TIMEOUT_MS) });
    } catch (err) {
      console.error("discord api", String(err));
      return { ok: false, status: 504, body: null };
    }
    let body = null;
    try {
      body = r.status === 204 ? null : await r.json();
    } catch {}
    const remaining = r.headers.get("x-ratelimit-remaining");
    const after = parseFloat(r.headers.get("x-ratelimit-reset-after") ?? "");
    if (remaining === "0" && after > 0) resetAt.set(limitKey, Date.now() + after * 1000);
    if (r.status === 429) {
      const retry = parseFloat(r.headers.get("retry-after") ?? "") || body?.retry_after || 1;
      resetAt.set(limitKey, Date.now() + retry * 1000);
      continue;
    }
    if (resetAt.size > 1000) for (const [k, t] of resetAt) if (t < Date.now()) resetAt.delete(k);
    if (!r.ok) console.error("discord", init.method, url.replace(/\/webhooks\/(\d+)\/[^/?]+/, "/webhooks/$1/***"), r.status, JSON.stringify(body));
    return { ok: r.ok, status: r.status, body };
  }
  return { ok: false, status: 429, body: null };
}

export function bot(env, method, path, body, deadline) {
  return call(
    apiBase(env) + path,
    {
      method,
      headers: {
        authorization: `Bot ${env.DISCORD_BOT_TOKEN}`,
        "content-type": "application/json",
        "user-agent": "DiscordBot (https://github.com/jeeb7/jeeb-tool-relay, 1.0)",
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    },
    routeKey(method, path),
    deadline,
  );
}

function webhookPost(env, guild, payload, threadId, deadline) {
  const q = new URLSearchParams({ wait: "true" });
  if (threadId) q.set("thread_id", threadId);
  return call(
    `${apiBase(env)}/webhooks/${guild.webhook_id}/${guild.webhook_token}?${q}`,
    { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) },
    `wh:${guild.webhook_id}`,
    deadline,
  );
}

// ---------- which communities ----------

export async function communitiesFor(env, userId) {
  if (!env.DISCORD_BOT_TOKEN) return [];
  try {
    // The community the player is checked in to (/checkin) comes first, so the cap never drops it.
    const { results } = await env.DB.prepare(
      `SELECT l.discord_id, g.guild_id, g.channel_id, g.webhook_id, g.webhook_token, g.name,
              CASE WHEN c.guild_id = g.guild_id THEN 1 ELSE 0 END AS checked_in
         FROM discord_links l
         JOIN user_guilds ug ON ug.discord_id = l.discord_id
         JOIN guilds g ON g.guild_id = ug.guild_id
         LEFT JOIN checkins c ON c.discord_id = l.discord_id AND c.until_at > ?
        WHERE l.user_id = ?
        ORDER BY checked_in DESC, g.created_at
        LIMIT ?`,
    )
      .bind(Date.now(), userId, MAX_COMMUNITIES)
      .all();
    return results ?? [];
  } catch (err) {
    if (String(err).includes("no such table")) return [];
    throw err;
  }
}

// ---------- threads ----------

// Finds or makes this community's private thread for `key` ("server:<jobId>" or "lobby:<CODE>").
// Returns { threadId, created } or { error }.
async function ensureThread(env, g, key, makeName, deadline, afterCreate) {
  for (let attempt = 0; attempt < 3; attempt++) {
    let row = await env.DB.prepare("SELECT thread_id FROM guild_threads WHERE guild_id = ? AND key = ?")
      .bind(g.guild_id, key)
      .first();
    if (row?.thread_id) return { threadId: row.thread_id, created: false };

    const now = Date.now();
    const claim = await env.DB.prepare(
      `INSERT INTO guild_threads (guild_id, key, thread_id, claimed_at) VALUES (?, ?, NULL, ?)
       ON CONFLICT(guild_id, key) DO UPDATE SET claimed_at = excluded.claimed_at
       WHERE guild_threads.thread_id IS NULL AND guild_threads.claimed_at < ?`,
    )
      .bind(g.guild_id, key, now, now - CLAIM_STALE_MS)
      .run();

    if (claim.meta.changes === 1) {
      const res = await bot(env, "POST", `/channels/${g.channel_id}/threads`, {
        name: cut(await makeName(), 100),
        type: PRIVATE_THREAD,
        invitable: false,
        auto_archive_duration: ARCHIVE_MINUTES,
      }, deadline);
      if (!res.ok || !res.body?.id) {
        await env.DB.prepare("DELETE FROM guild_threads WHERE guild_id = ? AND key = ? AND thread_id IS NULL")
          .bind(g.guild_id, key)
          .run();
        if (res.body?.code === 10003 || res.body?.code === 50001) await forgetBrokenGuild(env, g, "channel gone or no access");
        return { error: reason(res) };
      }
      if (afterCreate) await webhookPost(env, g, afterCreate, res.body.id, deadline);
      await env.DB.prepare("UPDATE guild_threads SET thread_id = ?, claimed_at = ? WHERE guild_id = ? AND key = ?")
        .bind(res.body.id, Date.now(), g.guild_id, key)
        .run();
      return { threadId: res.body.id, created: true };
    }
    // Someone else is making it: wait briefly for the id.
    for (let i = 0; i < 8 && row !== null; i++) {
      if (deadline && Date.now() + 400 > deadline) return { error: "busy" };
      await sleep(400);
      row = await env.DB.prepare("SELECT thread_id FROM guild_threads WHERE guild_id = ? AND key = ?")
        .bind(g.guild_id, key)
        .first();
      if (row?.thread_id) return { threadId: row.thread_id, created: false };
    }
  }
  return { error: "gave up" };
}

async function ensureMember(env, g, key, threadId, deadline) {
  const have = await env.DB.prepare("SELECT 1 AS x FROM thread_members WHERE thread_id = ? AND discord_id = ?")
    .bind(threadId, g.discord_id)
    .first();
  if (have) return true;
  const res = await bot(env, "PUT", `/channels/${threadId}/thread-members/${g.discord_id}`, undefined, deadline);
  if (!res.ok) {
    if (res.body?.code === 10003) await dropThread(env, g.guild_id, key, threadId);
    return false;
  }
  await env.DB.prepare(
    "INSERT OR IGNORE INTO thread_members (thread_id, discord_id, guild_id, key, added_at) VALUES (?, ?, ?, ?, ?)",
  )
    .bind(threadId, g.discord_id, g.guild_id, key, Date.now())
    .run();
  return true;
}

async function dropThread(env, guildId, key, threadId) {
  await env.DB.batch([
    env.DB.prepare("DELETE FROM guild_threads WHERE guild_id = ? AND key = ? AND thread_id = ?").bind(guildId, key, threadId),
    env.DB.prepare("DELETE FROM thread_members WHERE thread_id = ?").bind(threadId),
  ]);
}

// The webhook or channel was deleted, or the bot was removed: forget the community until /setup is run again.
async function forgetBrokenGuild(env, g, why) {
  console.error("community removed:", g.guild_id, why);
  await removeGuild(env, g.guild_id);
}

export async function removeGuild(env, guildId) {
  await env.DB.batch([
    env.DB.prepare("DELETE FROM guilds WHERE guild_id = ?").bind(guildId),
    env.DB.prepare("DELETE FROM guild_threads WHERE guild_id = ?").bind(guildId),
    env.DB.prepare("DELETE FROM thread_members WHERE guild_id = ?").bind(guildId),
  ]);
}

// ---------- check-in and empty servers ----------

// A Roblox server only gets a new thread in the community the player is checked in to (/checkin).
// Elsewhere their chat goes only into a thread that already exists (someone checked in there made it).
// Lobbies are joined on purpose, so they keep getting threads everywhere.
export const NOT_CHECKED_IN = "no thread here (/checkin to start one)";
function mayCreate(g, key) {
  return !key.startsWith("server:") || g.checked_in === 1;
}

export async function checkIn(env, discordId, guildId) {
  const until = Date.now() + CHECKIN_MS;
  await env.DB.prepare(
    `INSERT INTO checkins (discord_id, guild_id, until_at) VALUES (?, ?, ?)
     ON CONFLICT(discord_id) DO UPDATE SET guild_id = excluded.guild_id, until_at = excluded.until_at`,
  )
    .bind(discordId, guildId, until)
    .run();
  return until;
}

export async function checkOut(env, discordId) {
  const r = await env.DB.prepare("DELETE FROM checkins WHERE discord_id = ? AND until_at > ?").bind(discordId, Date.now()).run();
  return r.meta.changes > 0;
}

// -> { guildId, name, until } or null
export async function checkedIn(env, discordId) {
  try {
    const row = await env.DB.prepare(
      `SELECT c.guild_id, c.until_at, g.name FROM checkins c LEFT JOIN guilds g ON g.guild_id = c.guild_id
        WHERE c.discord_id = ? AND c.until_at > ?`,
    )
      .bind(discordId, Date.now())
      .first();
    return row ? { guildId: row.guild_id, name: row.name || "a Discord server", until: row.until_at } : null;
  } catch (err) {
    if (String(err).includes("no such table")) return null;
    throw err;
  }
}

// Where each app user is right now: the app reports it (presence, and every message). serverKey null = not in a game.
export async function notePresence(env, userId, serverKey) {
  try {
    const stmts = [env.DB.prepare("DELETE FROM server_presence WHERE user_id = ? AND job_key != ?").bind(userId, serverKey ?? "")];
    if (serverKey)
      stmts.push(
        env.DB.prepare(
          `INSERT INTO server_presence (job_key, user_id, seen_at) VALUES (?, ?, ?)
           ON CONFLICT(job_key, user_id) DO UPDATE SET seen_at = excluded.seen_at`,
        ).bind(serverKey, userId, Date.now()),
      );
    await env.DB.batch(stmts);
  } catch (err) {
    if (!String(err).includes("no such table")) throw err;
  }
}

// Cleanup: delete the Discord thread of every Roblox server nobody with the app is in any more.
export async function sweepEmptyServerThreads(env, now = Date.now()) {
  const out = { deleted: 0, failed: 0 };
  try {
    await env.DB.prepare("DELETE FROM server_presence WHERE seen_at < ?").bind(now - SERVER_IDLE_MS).run();
    if (!env.DISCORD_BOT_TOKEN) return out;
    const { results } = await env.DB.prepare(
      `SELECT gt.guild_id, gt.key, gt.thread_id FROM guild_threads gt
        WHERE gt.key LIKE 'server:%' AND gt.thread_id IS NOT NULL AND gt.claimed_at < ?
          AND NOT EXISTS (SELECT 1 FROM server_presence sp WHERE sp.job_key = gt.key)
        ORDER BY gt.claimed_at
        LIMIT ?`,
    )
      .bind(now - SERVER_THREAD_MIN_AGE_MS, SWEEP_MAX)
      .all();
    for (const r of results ?? []) {
      const res = await bot(env, "DELETE", `/channels/${r.thread_id}`);
      // Gone already (10003), or no permission to delete it: either way stop tracking it.
      if (res.ok || res.status === 404 || res.status === 403) {
        await dropThread(env, r.guild_id, r.key, r.thread_id);
        res.ok || res.status === 404 ? out.deleted++ : out.failed++;
      } else out.failed++;
    }
  } catch (err) {
    if (!String(err).includes("no such table")) throw err;
  }
  return out;
}

// ---------- posting a message ----------

// targets: [{ key, makeName, afterCreate }]. Returns { "<guild name>": { "<key>": true|"<reason>" } }.
// mask(guildId, payload): the payload with that community's own filter words hidden.
export async function postToCommunities(env, userId, targets, payload, deadline, allowNew, mask) {
  const out = {};
  for (const g of await communitiesFor(env, userId)) {
    const res = (out[g.name || g.guild_id] = {});
    const p = mask ? await mask(g.guild_id, payload) : payload;
    for (const t of targets) {
      res[t.key] = await postOne(env, g, t, p, deadline, allowNew);
    }
  }
  return out;
}

async function postOne(env, g, t, payload, deadline, allowNew) {
  for (let attempt = 0; attempt < 2; attempt++) {
    const existing = await env.DB.prepare("SELECT thread_id FROM guild_threads WHERE guild_id = ? AND key = ?")
      .bind(g.guild_id, t.key)
      .first();
    if (!existing?.thread_id) {
      if (!mayCreate(g, t.key)) return NOT_CHECKED_IN;
      if (!(await allowNew(g.guild_id, t.key))) return "too many new threads";
    }
    const th = await ensureThread(env, g, t.key, t.makeName, deadline, t.afterCreate);
    if (th.error) return th.error;
    await ensureMember(env, g, t.key, th.threadId, deadline);
    const res = await webhookPost(env, g, payload, th.threadId, deadline);
    if (res.ok) return true;
    if (res.body?.code === 10003) {
      await dropThread(env, g.guild_id, t.key, th.threadId); // thread deleted in Discord: make a new one
      continue;
    }
    if (res.body?.code === 10015) {
      await forgetBrokenGuild(env, g, "webhook deleted");
      return "community needs /setup again";
    }
    return reason(res);
  }
  return "gave up";
}

// ---------- presence (app tells us where the player is) ----------

// Adds the player to their Roblox server's thread and their lobbies' threads in every community;
// removes them from lobby threads they have left.
export async function syncPresence(env, userId, targets, deadline, allowNew) {
  const out = {};
  for (const g of await communitiesFor(env, userId)) {
    const res = (out[g.name || g.guild_id] = {});
    const keep = new Set(targets.map((t) => t.key));
    for (const t of targets) {
      const existing = await env.DB.prepare("SELECT thread_id FROM guild_threads WHERE guild_id = ? AND key = ?")
        .bind(g.guild_id, t.key)
        .first();
      if (!existing?.thread_id && !mayCreate(g, t.key)) {
        res[t.key] = NOT_CHECKED_IN;
        continue;
      }
      if (!existing?.thread_id && !(await allowNew(g.guild_id, t.key))) {
        res[t.key] = "too many new threads";
        continue;
      }
      const th = await ensureThread(env, g, t.key, t.makeName, deadline, t.afterCreate);
      res[t.key] = th.error ?? (await ensureMember(env, g, t.key, th.threadId, deadline));
    }
    const { results } = await env.DB.prepare(
      "SELECT thread_id, key FROM thread_members WHERE guild_id = ? AND discord_id = ? AND key LIKE 'lobby:%'",
    )
      .bind(g.guild_id, g.discord_id)
      .all();
    for (const row of results ?? []) {
      if (keep.has(row.key)) continue;
      await bot(env, "DELETE", `/channels/${row.thread_id}/thread-members/${g.discord_id}`, undefined, deadline);
      await env.DB.prepare("DELETE FROM thread_members WHERE thread_id = ? AND discord_id = ?")
        .bind(row.thread_id, g.discord_id)
        .run();
      res[row.key] = "left";
    }
  }
  return out;
}

// ---------- /setup, /remove, /status ----------

// Runs after the interaction was deferred; returns the text for the (private) reply.
export async function setupGuild(env, guildId, guildName, channelOption, byUser) {
  let channelId = channelOption;
  if (!channelId) {
    const made = await bot(env, "POST", `/guilds/${guildId}/channels`, {
      name: "roblox-chat",
      type: 0,
      topic: "Roblox chat from the Jeeb Tool Relay app. Each Roblox server and lobby gets a private thread; players are added to the ones they are in.",
    });
    if (!made.ok) return `I couldn't create a channel (${reason(made)}). Give me the **Manage Channels** permission, or run \`/setup channel:\` with a channel I can use.`;
    channelId = made.body.id;
  }
  const hook = await bot(env, "POST", `/channels/${channelId}/webhooks`, { name: "Jeeb Tool Relay" });
  if (!hook.ok || !hook.body?.token)
    return `I couldn't make a webhook in <#${channelId}> (${reason(hook)}). I need **Manage Webhooks**, **Create Private Threads**, **Manage Threads**, **Send Messages** and **Send Messages in Threads** there.`;

  const old = await env.DB.prepare("SELECT webhook_id, webhook_token FROM guilds WHERE guild_id = ?").bind(guildId).first();
  if (old) {
    await bot(env, "DELETE", `/webhooks/${old.webhook_id}/${old.webhook_token}`).catch(() => {});
    await removeGuild(env, guildId);
  }
  await env.DB.prepare(
    `INSERT INTO guilds (guild_id, channel_id, webhook_id, webhook_token, name, setup_by, created_at)
     VALUES (?, ?, ?, ?, ?, ?, ?)`,
  )
    .bind(guildId, channelId, hook.body.id, hook.body.token, cut(guildName || "", 100), byUser, Date.now())
    .run();
  await bot(env, "POST", `/channels/${channelId}/messages`, {
    content:
      "**Jeeb Tool Relay is set up here.**\n" +
      "1. Download the Jeeb Tool Relay app and enter your RP name.\n" +
      "2. Click **Link Discord** in the app and log in with Discord.\n" +
      "3. Type **/checkin** here (lasts 24 hours).\n" +
      "4. Join a Roblox game: your server gets a private thread here, and so does any lobby you join. Empty servers' threads are tidied away by themselves.",
    allowed_mentions: { parse: [] },
    flags: SUPPRESS_EMBEDS,
  });
  return `Done! Chat goes to <#${channelId}>. Players link once with **Link Discord** in the app; anyone in this server who links is added automatically.`;
}

export async function guildStatus(env, guildId, discordId) {
  const g = await env.DB.prepare("SELECT channel_id FROM guilds WHERE guild_id = ?").bind(guildId).first();
  if (!g) return "This server isn't set up yet. An admin can run **/setup**.";
  const n = await env.DB.prepare(
    "SELECT COUNT(*) AS n FROM user_guilds ug JOIN discord_links l ON l.discord_id = ug.discord_id WHERE ug.guild_id = ?",
  )
    .bind(guildId)
    .first();
  const c = discordId ? await checkedIn(env, discordId) : null;
  const you = !c
    ? "You're not checked in anywhere: **/checkin** here to get threads for your Roblox servers."
    : c.guildId === guildId
      ? `You're checked in here until <t:${Math.floor(c.until / 1000)}:t>.`
      : `You're checked in to **${c.name}** until <t:${Math.floor(c.until / 1000)}:t>.`;
  return `Set up: chat goes to <#${g.channel_id}>. Linked players in this server: **${n?.n ?? 0}**.\n${you}`;
}

export async function uninstallGuild(env, guildId) {
  const g = await env.DB.prepare("SELECT webhook_id, webhook_token FROM guilds WHERE guild_id = ?").bind(guildId).first();
  if (!g) return "This server isn't set up.";
  await bot(env, "DELETE", `/webhooks/${g.webhook_id}/${g.webhook_token}`);
  await removeGuild(env, guildId);
  return "Removed. Nothing more will be posted here. The channel and old threads are left for you to delete if you want.";
}

export async function rememberGuildMember(env, discordId, guildId) {
  if (!discordId || !guildId) return;
  await env.DB.prepare("INSERT OR IGNORE INTO user_guilds (discord_id, guild_id) VALUES (?, ?)")
    .bind(discordId, guildId)
    .run();
}

// ---------- helpers ----------

// Discord rate-limits per route and "major" id (the first id in the path), so only that id is kept.
function routeKey(method, path) {
  let first = true;
  return `${method} ${path.split("?")[0].replace(/\d{15,}/g, (id) => (first ? ((first = false), id) : ":id"))}`;
}

function reason(res) {
  return `discord ${res.status}${res.body?.code ? ` (${res.body.code})` : ""}`;
}

function cut(s, n) {
  return Array.from(String(s)).slice(0, n).join("");
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}
