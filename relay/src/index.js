// Jeeb Tool Relay: receives chat messages from the desktop app and posts them
// into a Discord forum channel through one webhook.
//
//   POST /message        { userId, rpName, jobId, placeId, universeId, text, lobbies: ["ABCD"], scene }
//                         -> { ok, results: { server: true|"<reason>", "<CODE>": true|"<reason>" } }
//   POST /lobbies        { userId, rpName }            -> { code }
//   GET  /lobbies/:code                                -> { exists }
//   GET  /feed?jobId=<uuid or empty>&lobbies=AB12,CD34&after=<id or empty>
//                         -> { messages: [ { id, channel, lobby, scene, userId, name, avatarUrl, color, text, at } ], cursor }
//   GET  /health
//   GET  /privacy                          -> the privacy page (public)
//   GET/POST /profile, PUT/DELETE /profile/avatar, GET /avatar/<id>/<hash>.<ext>  (name colour + picture: see prefs.js)
//
// Discord account linking (see link.js):
//   POST /link/start   { userId }        -> { code, expiresIn }
//   GET  /link/status?userId=<id>         -> { linked, discordName }
//   POST /interactions                    (Discord slash commands; signed by Discord, no app key)
//   GET  /oauth/start, /oauth/callback     (Discord login in the browser, no app key)
//   GET  /invite                           ("Add to Discord" link for server owners, no app key)
//
// Communities (see community.js): every Discord server that ran /setup gets the chat of its linked
// members, in private threads per Roblox server and lobby.
//   POST /presence  { userId, jobId, placeId, universeId, lobbies }  -> { communities }
//       the app calls this when the player joins a server or changes lobbies: adds them to those threads.
//
// The forum webhook (WEBHOOK_URL) is optional now: if set, everything is also posted there as before.
//
// Every request except /health, /interactions and /admin/* needs the header  X-App-Key: <APP_KEY>.
// Blocked users get 403 { error: "blocked" } from POST /message and POST /lobbies.
//
// Admin (only if the ADMIN_KEY secret is set, at least 16 characters and not the same as APP_KEY,
// otherwise 404; header X-Admin-Key: <ADMIN_KEY>):
//   POST /admin/block    { userId, reason, purge }  -> { ok, purged }  (purge: true also deletes their history)
//   POST /admin/unblock  { userId }          -> { ok, removed }
//   POST /admin/clear-avatar { userId }     -> { ok, removed }  (remove a custom picture)
//   GET  /admin/blocked                      -> { blocked: [ { userId, reason, at } ] }
//   POST /admin/filter   { add: [..], remove: [..] } -> { words, varWords }
//   GET  /admin/filter                       -> { words, varWords }
//
// A Cron Trigger (wrangler.toml) runs scheduled() to prune old history, rate rows and profiles.

import { interactions, invite, linkStart, linkStatus, oauthCallback, oauthStart, refreshGuilds } from "./link.js";
import { BOT_PERMISSIONS, SERVER_THREAD_KEEP_MS, bot, notePresence, postToCommunities, sweepEmptyServerThreads, syncPresence } from "./community.js";
import { COMMANDS, COMMANDS_VERSION } from "./commands.js";
import { privacyPage } from "./privacy.js";
import { ansiLine, clearAvatar, colorsFor, customAvatarUrl, getPrefs, handleProfile, serveAvatar } from "./prefs.js";

const CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"; // no 0/O or 1/I
const CODE_RE = /^[A-HJ-NP-Z2-9]{4}$/;
const UUID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ID_RE = /^\d{1,20}$/;
const PLACE_RE = /^[1-9]\d{0,19}$/; // a real place id (not "0"), for the join link
// Control characters, plus invisible direction overrides and line separators that can scramble Discord text.
const CONTROL_RE =
  /[\u0000-\u001f\u007f-\u009f\u200e\u200f\u2028-\u202e\u2066-\u2069]/g;

const MAX_TEXT = 200; // Roblox's own chat limit
const MAX_RP_NAME = 32;
const MAX_SCENE = 24;
const MAX_LOBBIES = 3;
const RATE_WINDOW_MS = 20_000;
const RATE_MAX = 15; // Discord posts per user per window (a message to 2 lobbies costs 3)
// Per-IP limit on top of the per-user one, so one machine can't post as many users at once.
const RATE_IP_MAX = 60;
// New Discord threads (servers + lobbies) per 10 minutes: each user and each IP get a small share,
// checked first, so one person can't use up the global cap (a last-resort fuse against many sources).
const NEW_THREAD_KEY = "global:new-threads";
const NEW_THREAD_WINDOW_MS = 10 * 60_000;
const NEW_THREAD_MAX = 40; // global default; the NEW_THREAD_MAX var overrides it
const NEW_THREAD_USER_MAX = 4;
const NEW_THREAD_IP_MAX = 8;
const TOO_MANY_THREADS = "too many new threads";
const COMMUNITY_THREAD_USER_MAX = 6; // new private threads per player per 10 min (counted once across communities)
const COMMUNITY_THREAD_IP_MAX = 12;
const COMMUNITY_THREAD_GUILD_MAX = 60; // per community per 10 min
const NO_FORUM = "none"; // threads.thread_id for a lobby made while no forum webhook is set
const RATE_ROW_TTL_MS = 60 * 60_000; // scheduled cleanup drops rate rows older than this
const PROFILE_KEEP_MS = 30 * 24 * 60 * 60_000; // ... and profiles not fetched for this long
// Each instance checks the filter version (1 row) at most this often and only re-reads the words when it changed.
const FILTER_CHECK_MS = 60_000;
const FILTER_VERSION_KEY = "filter_version";
const MIN_ADMIN_KEY = 16;
const MAX_FILTER_WORD = 40;
const MAX_FILTER_WORDS = 500;
const MAX_BLOCK_REASON = 200;
const MAX_DISCORD_WAIT_MS = 2000; // never sit waiting on one Discord rate limit longer than this
const REQUEST_BUDGET_MS = 10_000; // whole request must finish well inside the app's 15s timeout
const PROFILE_TTL_MS = 24 * 60 * 60 * 1000;
const CLAIM_STALE_MS = 20_000;
const ROBLOX_TIMEOUT_MS = 2000; // keeps profile + game-name lookups well inside the 10s request deadline
const SUPPRESS_EMBEDS = 4; // Discord message flag: links don't unfurl
const MESSAGE_TTL_MS = 24 * 60 * 60 * 1000;
const PRUNE_EVERY = 50; // prune old messages roughly once per this many inserts
const FEED_LATEST = 30;
const FEED_MAX = 100;

// A lobby whose Discord thread was deleted keeps its row with thread_id = '' so the code is never reused.
// (thread_id IS NULL means "being created right now"; never confuse the two.)
const CLOSED = "";

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    if (!commandsChecked && ctx?.waitUntil) ctx.waitUntil(ensureCommands(env));
    if (url.pathname === "/health") return json({ ok: true });
    if (req.method === "GET" && url.pathname === "/privacy") return privacyPage();
    if (req.method === "GET" && url.pathname.startsWith("/avatar/")) return await serveAvatar(url, env);
    if (req.method === "GET" && url.pathname === "/invite") return invite(env, BOT_PERMISSIONS);
    if (req.method === "GET" && (url.pathname === "/oauth/start" || url.pathname === "/oauth/callback")) {
      try {
        return url.pathname === "/oauth/start" ? await oauthStart(url, env) : await oauthCallback(url, env);
      } catch (err) {
        console.error(err);
        return new Response("Something went wrong. Try again.", { status: 500 });
      }
    }
    if (url.pathname.startsWith("/admin/")) {
      try {
        return await handleAdmin(req, url, env);
      } catch (err) {
        console.error(err);
        return json({ error: "server error" }, 500);
      }
    }
    if (url.pathname === "/interactions" && req.method === "POST") {
      try {
        return await interactions(req, env, ctx);
      } catch (err) {
        console.error(err);
        return json({ error: "server error" }, 500);
      }
    }
    if (!env.APP_KEY || req.headers.get("x-app-key") !== env.APP_KEY) {
      return json({ error: "bad app key" }, 401);
    }
    const deadline = Date.now() + REQUEST_BUDGET_MS;
    try {
      if (req.method === "POST" && url.pathname === "/message")
        return await handleMessage(req, env, deadline);
      if (req.method === "POST" && url.pathname === "/lobbies")
        return await createLobby(req, env, deadline);
      if (req.method === "GET" && url.pathname === "/feed")
        return await handleFeed(url, env);
      if (req.method === "POST" && url.pathname === "/presence")
        return await handlePresence(req, env, deadline);
      if (req.method === "POST" && url.pathname === "/link/start")
        return await linkStart(req, env, (id) => isBlocked(env, id));
      if (url.pathname === "/profile" || url.pathname === "/profile/avatar") {
        const r = await handleProfile(req, url, env, {
          json,
          isBlocked,
          rateStmt,
          profile: (id) => getProfile(env, id),
        });
        if (r) return r;
      }
      if (req.method === "GET" && url.pathname === "/link/status")
        return await linkStatus(url, env);
      const m = url.pathname.match(/^\/lobbies\/([A-Za-z0-9]{4})$/);
      if (req.method === "GET" && m)
        return await getLobby(m[1].toUpperCase(), env);
      return json({ error: "not found" }, 404);
    } catch (err) {
      console.error(err);
      return json({ error: "server error" }, 500);
    }
  },

  // Cron Trigger (see wrangler.toml). Opportunistic pruning in storeMessage stays as a fallback.
  async scheduled(event, env, ctx) {
    ctx.waitUntil(cleanup(env));
    commandsChecked = false;
    ctx.waitUntil(ensureCommands(env));
  },
};

// ---------- handlers ----------

async function handleMessage(req, env, deadline) {
  const body = await readJson(req);
  if (!body) return json({ error: "bad json" }, 400);

  const userId = String(body.userId ?? "");
  const jobId = String(body.jobId ?? "");
  const placeId = String(body.placeId ?? "");
  const universeId = String(body.universeId ?? "");
  let text = cleanText(body.text);
  let rpName = cleanRpName(body.rpName);
  let scene = cleanScene(body.scene);
  const lobbies = Array.isArray(body.lobbies)
    ? [...new Set(body.lobbies.map((c) => String(c).toUpperCase()))]
        .filter((c) => CODE_RE.test(c))
        .slice(0, MAX_LOBBIES)
    : [];

  if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
  if (!UUID_RE.test(jobId)) return json({ error: "bad jobId" }, 400);
  if (placeId && !ID_RE.test(placeId))
    return json({ error: "bad placeId" }, 400);
  if (universeId && !ID_RE.test(universeId))
    return json({ error: "bad universeId" }, 400);
  if (!text) return json({ error: "empty text" }, 400);
  if (await isBlocked(env, userId)) return json({ error: "blocked" }, 403);

  // The server post is charged first; if even that is over the limit, the whole message is refused.
  const ip = clientIp(req);
  if (!(await allowPost(env, userId, ip)))
    return json({ error: "slow down" }, 429);

  // Filtered words are masked before anything is posted or stored.
  const filter = await getFilter(env);
  const typed = text;
  text = maskWords(text, filter);
  rpName = maskWords(rpName, filter);
  scene = maskWords(scene, filter);

  const results = {};
  const openLobbies = [];
  const forumLobbies = new Set(); // lobbies that also have a thread in the forum (WEBHOOK_URL)
  for (const code of lobbies) {
    const row = await env.DB.prepare(
      "SELECT thread_id FROM threads WHERE key = ?",
    )
      .bind(`lobby:${code}`)
      .first();
    if (row?.thread_id) {
      // Each lobby post is charged separately so lobbies can't multiply one message into many.
      if (await allowPost(env, userId, ip)) {
        openLobbies.push(code);
        if (row.thread_id !== NO_FORUM) forumLobbies.add(code);
      } else results[code] = "slow down";
    } else if (row && row.thread_id === CLOSED) results[code] = "lobby closed";
    else results[code] = "no such lobby";
  }

  const [profile, prefs] = await Promise.all([getProfile(env, userId), getPrefs(env, userId)]);
  const name = webhookName(rpName, profile.username);
  const avatarUrl = customAvatarUrl(new URL(req.url).origin, userId, prefs) ?? profile.avatarUrl;
  const payload = {
    content: scene ? `*[${escapeMd(scene)}]* ${text}` : noHeading(text, typed),
    username: name,
    // A chosen name colour: the message is posted as one line of Discord ansi (see prefs.js, withColor).
    ...(prefs.color ? { _color: prefs.color, _label: rpName || profile.username, _body: scene ? `[${scene}] ${text}` : text } : {}),
    avatar_url: avatarUrl || undefined,
    allowed_mentions: { parse: [] },
    flags: SUPPRESS_EMBEDS,
  };
  const stored = {
    userId,
    name,
    avatarUrl: avatarUrl || null,
    scene: scene || null,
    text,
  };

  const serverKey = `server:${jobId.toLowerCase()}`;
  await notePresence(env, userId, serverKey);
  const joinLink = PLACE_RE.test(placeId) ? joinLinkPayload(placeId, jobId) : null;
  const forum = Boolean(env.WEBHOOK_URL);
  if (forum) results.server = await postToThread(
    env,
    serverKey,
    () => serverThreadName(placeId, universeId, jobId, env),
    withColor(payload),
    true,
    deadline,
    joinLink,
    { userId, ip },
  );

  for (const code of forum ? openLobbies.filter((c) => forumLobbies.has(c)) : []) {
    // A lobby whose thread was deleted in Discord stays closed rather than being re-created.
    results[code] = await postToThread(
      env,
      `lobby:${code}`,
      () => `Lobby ${code}`,
      withColor(payload),
      false,
      deadline,
    );
  }

  // Every community (Discord server with /setup) this player is linked into.
  const targets = [
    // once(): the game name is looked up at most once, however many communities need a new thread.
    { key: serverKey, makeName: once(() => serverThreadName(placeId, universeId, jobId, env)), afterCreate: joinLink },
    ...openLobbies.map((code) => ({ key: `lobby:${code}`, makeName: () => `Lobby ${code}` })),
  ];
  const communities = await postToCommunities(env, userId, targets, payload, deadline, communityThreadGate(env, userId, ip), async (guildId, p) => {
    const gf = await getGuildFilter(env, guildId);
    if (!gf) return withColor(p);
    const content = maskWords(p.content, gf);
    return withColor({
      ...p,
      content: content === p.content ? content : noHeading(content, p.content),
      username: maskWords(p.username, gf),
      ...(p._color ? { _label: maskWords(p._label, gf), _body: maskWords(p._body, gf) } : {}),
    });
  });
  const sent = (key) =>
    (forum && results[key === serverKey ? "server" : key.slice(6)] === true) ||
    Object.values(communities).some((c) => c[key] === true);

  if (!forum) results.server = sent(serverKey) || (Object.keys(communities).length ? "not sent" : "no Discord linked");
  else if (results.server !== true && sent(serverKey)) results.server = true;
  if (sent(serverKey)) await storeMessage(env, serverKey, stored);
  for (const code of openLobbies) {
    if (sent(`lobby:${code}`)) {
      results[code] = true;
      await storeMessage(env, `lobby:${code}`, stored);
    } else if (!forum) results[code] = "not sent";
  }

  const reply = { ok: results.server === true, results };
  if (Object.keys(communities).length) reply.communities = communities;
  return json(reply);
}

async function handlePresence(req, env, deadline) {
  const body = await readJson(req);
  if (!body) return json({ error: "bad json" }, 400);
  const userId = String(body.userId ?? "");
  const jobId = String(body.jobId ?? "");
  const placeId = String(body.placeId ?? "");
  const universeId = String(body.universeId ?? "");
  if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
  if (jobId && !UUID_RE.test(jobId)) return json({ error: "bad jobId" }, 400);
  if (placeId && !ID_RE.test(placeId)) return json({ error: "bad placeId" }, 400);
  if (universeId && !ID_RE.test(universeId)) return json({ error: "bad universeId" }, 400);
  if (await isBlocked(env, userId)) return json({ error: "blocked" }, 403);
  const ip = clientIp(req);
  if (!(await allowPost(env, userId, ip))) return json({ error: "slow down" }, 429);
  // Every app user counts towards "someone is still in this Roblox server", linked to Discord or not.
  await notePresence(env, userId, jobId ? `server:${jobId.toLowerCase()}` : null);

  const link = await env.DB.prepare("SELECT discord_id FROM discord_links WHERE user_id = ?").bind(userId).first().catch(() => null);
  if (!link) return json({ communities: {} });
  await refreshGuilds(env, link.discord_id).catch((err) => console.error("guild refresh", String(err)));

  const codes = Array.isArray(body.lobbies)
    ? [...new Set(body.lobbies.map((c) => String(c).toUpperCase()))].filter((c) => CODE_RE.test(c)).slice(0, MAX_LOBBIES)
    : [];
  const targets = [];
  if (jobId)
    targets.push({
      key: `server:${jobId.toLowerCase()}`,
      makeName: once(() => serverThreadName(placeId, universeId, jobId, env)),
      afterCreate: PLACE_RE.test(placeId) ? joinLinkPayload(placeId, jobId) : null,
    });
  for (const code of codes) {
    const row = await env.DB.prepare("SELECT thread_id FROM threads WHERE key = ?").bind(`lobby:${code}`).first();
    if (row?.thread_id) targets.push({ key: `lobby:${code}`, makeName: () => `Lobby ${code}` });
  }
  const communities = await syncPresence(env, userId, targets, deadline, communityThreadGate(env, userId, ip));
  return json({ communities });
}

// New private threads in communities: each player/IP has a share per 10 minutes (charged once per
// Roblox server or lobby, however many communities it lands in), and each community has its own cap.
function communityThreadGate(env, userId, ip) {
  const memo = new Map();
  return async (guildId, key) => {
    if (!memo.has(key)) {
      const stmts = [rateStmt(env, `nc:${userId}`, 1, NEW_THREAD_WINDOW_MS)];
      if (ip) stmts.push(rateStmt(env, `nc:${ip}`, 1, NEW_THREAD_WINDOW_MS));
      const res = await env.DB.batch(stmts);
      const count = (i) => res[i]?.results?.[0]?.count ?? 1;
      memo.set(key, count(0) <= COMMUNITY_THREAD_USER_MAX && (!ip || count(1) <= COMMUNITY_THREAD_IP_MAX));
    }
    if (!memo.get(key)) return false;
    const row = await rateStmt(env, `ng:${guildId}`, 1, NEW_THREAD_WINDOW_MS).first();
    return (row?.count ?? 1) <= COMMUNITY_THREAD_GUILD_MAX;
  };
}

async function createLobby(req, env, deadline) {
  const body = await readJson(req);
  if (!body) return json({ error: "bad json" }, 400);
  const userId = String(body.userId ?? "");
  if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
  if (await isBlocked(env, userId)) return json({ error: "blocked" }, 403);
  const ip = clientIp(req);
  if (!(await allowPost(env, userId, ip)))
    return json({ error: "slow down" }, 429);
  if (!(await allowNewThread(env, userId, ip)))
    return json({ error: TOO_MANY_THREADS }, 429);
  const rpName = maskWords(cleanRpName(body.rpName), await getFilter(env));
  const profile = await getProfile(env, userId);

  for (let tries = 0; tries < 10; tries++) {
    const code = randomCode();
    // Closed lobbies keep their row, so INSERT OR IGNORE never hands out an old code again.
    const claim = await env.DB.prepare(
      "INSERT OR IGNORE INTO threads (key, thread_id, claimed_at) VALUES (?, NULL, ?)",
    )
      .bind(`lobby:${code}`, Date.now())
      .run();
    if (claim.meta.changes !== 1) continue; // code already taken
    if (!env.WEBHOOK_URL) {
      // No forum: the lobby only exists for communities, where its threads are made on first use.
      await env.DB.prepare("UPDATE threads SET thread_id = ? WHERE key = ?").bind(NO_FORUM, `lobby:${code}`).run();
      return json({ code });
    }

    const who = rpName ? `${rpName} (${profile.username})` : profile.username;
    const res = await discord(
      env,
      {
        content: `**Lobby ${code}** opened by ${escapeMd(who)}.\nJoin it in the app with code **${code}**.`,
        username: "Jeeb Tool Relay",
        thread_name: `Lobby ${code}`,
        allowed_mentions: { parse: [] },
        flags: SUPPRESS_EMBEDS,
      },
      null,
      deadline,
    );
    if (!res.ok || !res.body?.channel_id) {
      await env.DB.prepare(
        "DELETE FROM threads WHERE key = ? AND thread_id IS NULL",
      )
        .bind(`lobby:${code}`)
        .run();
      return json({ error: "discord refused", status: res.status }, 502);
    }
    await env.DB.prepare("UPDATE threads SET thread_id = ? WHERE key = ?")
      .bind(res.body.channel_id, `lobby:${code}`)
      .run();
    return json({ code });
  }
  return json({ error: "could not find a free code" }, 503);
}

async function getLobby(code, env) {
  if (!CODE_RE.test(code)) return json({ exists: false });
  const row = await env.DB.prepare(
    "SELECT thread_id FROM threads WHERE key = ?",
  )
    .bind(`lobby:${code}`)
    .first();
  // NULL (still being created) and '' (closed) both count as "doesn't exist".
  return json({ exists: Boolean(row?.thread_id) });
}

async function handleFeed(url, env) {
  const jobId = (url.searchParams.get("jobId") ?? "").trim();
  if (jobId && !UUID_RE.test(jobId)) return json({ error: "bad jobId" }, 400);

  const afterRaw = (url.searchParams.get("after") ?? "").trim();
  let after = null;
  if (afterRaw) {
    if (!/^\d{1,15}$/.test(afterRaw)) return json({ error: "bad after" }, 400);
    after = Number(afterRaw);
  }

  const codes = [
    ...new Set(
      (url.searchParams.get("lobbies") ?? "")
        .split(",")
        .map((c) => c.trim().toUpperCase())
        .filter((c) => CODE_RE.test(c)),
    ),
  ].slice(0, MAX_LOBBIES);

  const channels = [];
  if (jobId) channels.push(`server:${jobId.toLowerCase()}`);
  if (codes.length) {
    // Only open lobbies: unknown, closed or half-created ones simply return nothing.
    const { results: open } = await env.DB.prepare(
      `SELECT key FROM threads WHERE key IN (${codes.map(() => "?").join(",")}) AND thread_id IS NOT NULL AND thread_id != ''`,
    )
      .bind(...codes.map((c) => `lobby:${c}`))
      .all();
    for (const r of open) channels.push(r.key);
  }
  if (!channels.length) return json({ messages: [], cursor: after });

  const inList = channels.map(() => "?").join(",");
  let rows;
  try {
    if (after === null) {
      ({ results: rows } = await env.DB.prepare(
        `SELECT * FROM messages WHERE channel IN (${inList}) ORDER BY id DESC LIMIT ${FEED_LATEST}`,
      )
        .bind(...channels)
        .all());
      rows.reverse();
    } else {
      ({ results: rows } = await env.DB.prepare(
        `SELECT * FROM messages WHERE channel IN (${inList}) AND id > ? ORDER BY id ASC LIMIT ${FEED_MAX}`,
      )
        .bind(...channels, after)
        .all());
    }
  } catch (err) {
    // The messages table doesn't exist yet (schema.sql not applied): an empty feed, not an error every poll.
    if (String(err).includes("no such table"))
      return json({ messages: [], cursor: after });
    throw err;
  }

  const colors = await colorsFor(env, rows.map((r) => r.user_id));
  const messages = rows.map((r) => {
    const isLobby = r.channel.startsWith("lobby:");
    return {
      id: r.id,
      channel: isLobby ? "lobby" : "server",
      lobby: isLobby ? r.channel.slice(6) : null,
      scene: r.scene || null,
      userId: r.user_id,
      name: r.name,
      avatarUrl: r.avatar_url || null,
      color: colors[r.user_id] ?? null,
      text: r.text,
      at: r.created_at,
    };
  });
  const cursor = messages.length ? messages[messages.length - 1].id : after;
  return json({ messages, cursor });
}

// ---------- admin ----------

async function handleAdmin(req, url, env) {
  if (!env.ADMIN_KEY) return json({ error: "not found" }, 404);
  // A short admin key, or one equal to the app key (which is inside every copy of the app), is refused.
  if (env.ADMIN_KEY === env.APP_KEY || env.ADMIN_KEY.length < MIN_ADMIN_KEY) {
    console.error(
      `ADMIN_KEY ignored: it must be at least ${MIN_ADMIN_KEY} characters and differ from APP_KEY`,
    );
    return json({ error: "not found" }, 404);
  }
  if (!sameKey(req.headers.get("x-admin-key") ?? "", env.ADMIN_KEY))
    return json({ error: "bad admin key" }, 401);
  const route = `${req.method} ${url.pathname}`;

  if (route === "GET /admin/blocked") {
    const { results } = await env.DB.prepare(
      "SELECT user_id, reason, created_at FROM blocked_users ORDER BY created_at DESC",
    ).all();
    return json({
      blocked: results.map((r) => ({
        userId: r.user_id,
        reason: r.reason,
        at: r.created_at,
      })),
    });
  }
  if (route === "GET /admin/filter") return json(await filterListing(env));
  if (req.method !== "POST") return json({ error: "not found" }, 404);

  const body = await readJson(req);
  if (!body) return json({ error: "bad json" }, 400);

  if (url.pathname === "/admin/clear-avatar") {
    const userId = String(body.userId ?? "");
    if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
    return json({ ok: true, removed: await clearAvatar(env, userId) });
  }

  if (url.pathname === "/admin/block" || url.pathname === "/admin/unblock") {
    const userId = String(body.userId ?? "");
    if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
    if (url.pathname === "/admin/unblock") {
      const r = await env.DB.prepare(
        "DELETE FROM blocked_users WHERE user_id = ?",
      )
        .bind(userId)
        .run();
      return json({ ok: true, removed: r.meta.changes === 1 });
    }
    const reason =
      typeof body.reason === "string"
        ? cut(body.reason.replace(CONTROL_RE, "").trim(), MAX_BLOCK_REASON)
        : "";
    await env.DB.prepare(
      `INSERT INTO blocked_users (user_id, reason, created_at) VALUES (?, ?, ?)
       ON CONFLICT(user_id) DO UPDATE SET reason = excluded.reason`,
    )
      .bind(userId, reason || null, Date.now())
      .run();
    // Optional: also remove their last 24h from /feed. Their Discord posts must be deleted by hand.
    let purged = 0;
    if (body.purge === true) {
      const r = await env.DB.prepare("DELETE FROM messages WHERE user_id = ?")
        .bind(userId)
        .run();
      purged = r.meta.changes;
      await clearAvatar(env, userId);
    }
    return json({ ok: true, purged });
  }

  if (url.pathname === "/admin/filter") {
    const words = (v) =>
      Array.isArray(v)
        ? [...new Set(v.slice(0, 5 * MAX_FILTER_WORDS).map(normWord).filter(Boolean))]
        : [];
    const add = words(body.add);
    const remove = words(body.remove);
    if (add.length > MAX_FILTER_WORDS || remove.length > MAX_FILTER_WORDS)
      return json({ error: "too many words" }, 400);
    const { words: current } = await filterListing(env);
    const have = new Set(current);
    const removeNow = remove.filter((w) => have.has(w));
    for (const w of removeNow) have.delete(w);
    const addNow = add.filter((w) => !have.has(w));
    if (have.size + addNow.length > MAX_FILTER_WORDS)
      return json({ error: "too many words" }, 400);
    if (removeNow.length || addNow.length) {
      const now = Date.now();
      await env.DB.batch([
        ...removeNow.map((w) =>
          env.DB.prepare("DELETE FROM filter_words WHERE word = ?").bind(w),
        ),
        ...addNow.map((w) =>
          env.DB.prepare(
            "INSERT OR IGNORE INTO filter_words (word, created_at) VALUES (?, ?)",
          ).bind(w, now),
        ),
        // Other instances pick the change up at their next version check (within FILTER_CHECK_MS).
        env.DB.prepare(
          `INSERT INTO settings (key, value) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value`,
        ).bind(FILTER_VERSION_KEY, `${now}-${crypto.randomUUID()}`),
      ]);
    }
    filterCache = null; // this instance sees the change at once
    return json(await filterListing(env));
  }
  return json({ error: "not found" }, 404);
}

// Constant-time comparison of the admin key.
function sameKey(a, b) {
  const enc = new TextEncoder();
  const x = enc.encode(a);
  const y = enc.encode(b);
  if (x.length !== y.length) return false;
  return crypto.subtle.timingSafeEqual(x, y);
}

async function filterListing(env) {
  const { results } = await env.DB.prepare(
    "SELECT word FROM filter_words ORDER BY word",
  ).all();
  return { words: results.map((r) => r.word), varWords: varWords(env) };
}

// ---------- moderation ----------

async function isBlocked(env, userId) {
  try {
    const row = await env.DB.prepare(
      "SELECT 1 AS b FROM blocked_users WHERE user_id = ?",
    )
      .bind(userId)
      .first();
    return Boolean(row);
  } catch (err) {
    // Table not created yet (schema.sql not applied): nobody is blocked, posting keeps working.
    if (String(err).includes("no such table")) return false;
    throw err;
  }
}

// Word list = D1 table filter_words + the optional FILTER_WORDS var (comma separated).
// Cached per Worker instance, as one compiled regex.
let filterCache = null; // { checkedAt, version, filter }

function normWord(w) {
  if (typeof w !== "string") return "";
  const s = w.replace(CONTROL_RE, "").trim().toLowerCase().replace(/\s+/g, " ");
  const n = Array.from(s).length;
  return n >= 1 && n <= MAX_FILTER_WORD ? s : "";
}

function varWords(env) {
  return [
    ...new Set(String(env.FILTER_WORDS ?? "").split(",").map(normWord).filter(Boolean)),
  ];
}

// Every FILTER_CHECK_MS an instance reads one row (the filter version); the word list itself is only
// re-read when the version changed. Before schema.sql adds the settings table, it re-reads the words.
async function getFilter(env) {
  const now = Date.now();
  if (filterCache && now - filterCache.checkedAt < FILTER_CHECK_MS)
    return filterCache.filter;
  let version = null;
  try {
    const row = await env.DB.prepare("SELECT value FROM settings WHERE key = ?")
      .bind(FILTER_VERSION_KEY)
      .first();
    version = row?.value ?? "none";
  } catch (err) {
    if (!String(err).includes("no such table")) throw err;
  }
  if (filterCache && version !== null && version === filterCache.version) {
    filterCache.checkedAt = now;
    return filterCache.filter;
  }
  let words = varWords(env);
  try {
    const { results } = await env.DB.prepare(
      "SELECT word FROM filter_words",
    ).all();
    words = words.concat(results.map((r) => r.word));
  } catch (err) {
    if (!String(err).includes("no such table")) throw err;
  }
  filterCache = { checkedAt: now, version, filter: buildFilter(words) };
  return filterCache.filter;
}

// How matching works (no backtracking, so no regex blow-up on hostile input):
//  1. Both the text and each filter word are turned into a "canonical" copy, one code point at a time:
//     NFKD (fullwidth/styled letters -> plain, accents split off), lowercase, then invisible characters,
//     combining marks and Discord markdown characters (* _ ~ ` | \) are dropped, and spaces, '.' and '-'
//     become one space. Runs of the same letter (look-alikes count as that letter, so "s$5" is one run)
//     collapse to one character with a count. Every canonical character remembers which part of the
//     original text it came from.
//  2. The canonical text is searched with one regex whose alternatives have one character class per
//     position and no repetition, so it runs in linear time. A hit also needs each run in the text to be
//     at least as long as in the word ("baaad" matches "bad", but "as" doesn't match "ass").
//  3. Hits are masked in the original text with one # per code point, but only if the hit contains at
//     least one real letter (so "455" or "8008" are never masked).
//
// Look-alike characters a filter letter also matches ("b@d", "5h1t"). '|' is not one: it is markdown
// (spoilers) and is dropped instead.
const LEET = {
  a: "a@4",
  b: "b8",
  e: "e3",
  g: "g9",
  i: "i1!",
  l: "l1",
  o: "o0",
  s: "s$5",
  t: "t7+",
  z: "z2",
};
// Reverse map ('1' is left out: it can be i or l). A filter word written with look-alikes ("b@d")
// means the same as "bad".
const LEET_OF = { "@": "a", 4: "a", 8: "b", 3: "e", 9: "g", "!": "i", 0: "o", $: "s", 5: "s", 7: "t", "+": "t", 2: "z" };
// Dropped from the canonical copy: invisible characters (zero-width space/joiner, word joiner, BOM,
// soft hyphen, variation selectors...), combining marks, and Discord markdown characters.
const FILTER_JUNK_RE = /[\p{Default_Ignorable_Code_Point}\p{M}*_~`|\\]/u;
const FILTER_SPACE_RE = /[\s.\-]/u;

// -> { str, runs: [{ ch, n, start, end }], at: [utf16 index in str -> index in runs] }
function canonical(s) {
  const runs = [];
  let i = 0;
  for (const cp of s) {
    const start = i;
    i += cp.length;
    for (let ch of cp.normalize("NFKD").toLowerCase()) {
      if (FILTER_JUNK_RE.test(ch)) continue;
      if (FILTER_SPACE_RE.test(ch)) ch = " ";
      const key = LEET_OF[ch] ?? ch;
      const last = runs[runs.length - 1];
      if (last && last.key === key) {
        last.n++;
        last.end = i;
      } else runs.push({ ch, key, n: 1, start, end: i });
    }
  }
  let str = "";
  const at = [];
  runs.forEach((r, k) => {
    str += r.ch;
    for (let u = 0; u < r.ch.length; u++) at.push(k);
  });
  return { str, runs, at };
}

const reEsc = (c) => c.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");

// -> { pattern, need: [min run length per canonical char, 0 for spaces] } or null
function wordPattern(word) {
  const { runs } = canonical(word);
  if (!runs.some((r) => r.ch !== " ")) return null;
  let pattern = "";
  const need = [];
  for (const r of runs) {
    if (r.ch === " ") {
      pattern += " ?"; // "foo bar" also catches "foo_bar", "foo.bar" and "foobar"
      need.push(0);
      continue;
    }
    const set = LEET[r.key];
    pattern += set ? `[${[...set].map(reEsc).join("")}]` : reEsc(r.ch);
    need.push(r.n === 1 ? 1 : 2); // a doubled letter needs at least 2 in the text
  }
  return { pattern, need };
}

// Whole words only (no letter or digit right before or after), case-insensitive.
// -> { re, needs } where needs[g] is the run check for capture group g+1, or null if no words.
function buildFilter(words) {
  const seen = new Map();
  for (const w of words) {
    const p = w && wordPattern(w);
    if (p && !seen.has(p.pattern)) seen.set(p.pattern, p.need);
  }
  if (!seen.size) return null;
  const list = [...seen].sort((a, b) => b[0].length - a[0].length);
  return {
    re: new RegExp(
      `(?<![\\p{L}\\p{N}])(?:${list.map(([p]) => `(${p})`).join("|")})(?![\\p{L}\\p{N}])`,
      "gu",
    ),
    needs: list.map(([, need]) => need),
  };
}

// Text runs must be long enough for the word's runs (an optional space in the word may be absent).
function runsLongEnough(runs, first, last, need) {
  let w = 0;
  for (let k = first; k <= last; k++, w++) {
    if (need[w] === 0 && runs[k].ch !== " ") w++;
    if (runs[k].n < (need[w] ?? 1)) return false;
  }
  return true;
}

function maskWords(s, filter) {
  if (!filter || !s) return s;
  const { str, runs, at } = canonical(s);
  const re = filter.re;
  const ranges = [];
  re.lastIndex = 0;
  let m;
  while ((m = re.exec(str))) {
    const end = m.index + m[0].length;
    const g = m.findIndex((x, k) => k > 0 && x !== undefined);
    const first = at[m.index];
    const last = at[end - 1];
    const a = runs[first].start;
    const b = runs[last].end;
    // Only mask if a real letter was typed: look-alike digits alone ("455", "717") are just numbers.
    if (runsLongEnough(runs, first, last, filter.needs[g - 1]) && /\p{L}/u.test(s.slice(a, b))) {
      ranges.push([a, b]);
      re.lastIndex = end;
    } else {
      // Try again from the next character (whole code point, never half a surrogate pair).
      re.lastIndex = m.index + (str.codePointAt(m.index) > 0xffff ? 2 : 1);
    }
  }
  if (!ranges.length) return s;
  let out = "";
  let pos = 0;
  for (const [a, b] of ranges) {
    out += s.slice(pos, a) + "#".repeat(Array.from(s.slice(a, b)).length);
    pos = b;
  }
  return out + s.slice(pos);
}

// Masking can put '#' at the very start ("### rest" = heading, "-# rest" = subtext) in Discord.
// Only masking can cause it (text and newlines are single-line), so only then is the '#' escaped.
function noHeading(text, typed) {
  if (text === typed) return text;
  const m = text.match(/^-?#/);
  return m ? `${text.slice(0, m[0].length - 1)}\\${text.slice(m[0].length - 1)}` : text;
}

// Each community's own words (/filter), cached per instance for a minute.
const guildFilterCache = new Map(); // guildId -> { at, filter }

async function getGuildFilter(env, guildId) {
  const now = Date.now();
  const hit = guildFilterCache.get(guildId);
  if (hit && now - hit.at < FILTER_CHECK_MS) return hit.filter;
  let filter = null;
  try {
    const { results } = await env.DB.prepare("SELECT word FROM guild_filter_words WHERE guild_id = ?").bind(guildId).all();
    filter = buildFilter((results ?? []).map((r) => normWord(r.word)));
  } catch (err) {
    if (!String(err).includes("no such table")) throw err;
  }
  if (guildFilterCache.size > 1000) guildFilterCache.clear();
  guildFilterCache.set(guildId, { at: now, filter });
  return filter;
}

// ---------- slash commands ----------

// Registers the bot's slash commands with Discord when COMMANDS_VERSION changes (once per instance;
// the hourly cron checks again). Needs DISCORD_BOT_TOKEN and DISCORD_APP_ID.
let commandsChecked = false;

async function ensureCommands(env) {
  if (commandsChecked || !env.DISCORD_BOT_TOKEN || !env.DISCORD_APP_ID) return;
  commandsChecked = true;
  try {
    const row = await env.DB.prepare("SELECT value FROM settings WHERE key = 'commands_version'").first();
    if (row?.value === COMMANDS_VERSION) return;
    const res = await bot(env, "PUT", `/applications/${env.DISCORD_APP_ID}/commands`, COMMANDS);
    if (!res.ok) {
      commandsChecked = false; // try again later
      return;
    }
    await env.DB.prepare(
      "INSERT INTO settings (key, value) VALUES ('commands_version', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
    )
      .bind(COMMANDS_VERSION)
      .run();
    console.log("registered slash commands, version", COMMANDS_VERSION);
  } catch (err) {
    commandsChecked = false;
    console.error("ensureCommands", String(err));
  }
}

// ---------- cleanup ----------

async function cleanup(env) {
  const now = Date.now();
  const steps = [
    ["messages", "DELETE FROM messages WHERE created_at < ?", now - MESSAGE_TTL_MS],
    ["rate", "DELETE FROM rate WHERE window_start < ?", now - RATE_ROW_TTL_MS],
    ["profiles", "DELETE FROM profiles WHERE fetched_at < ?", now - PROFILE_KEEP_MS],
    ["link_codes", "DELETE FROM link_codes WHERE expires_at < ?", now],
    // Roblox servers rarely last a week; their private threads stay in Discord, only our mapping goes.
    ["thread_members", "DELETE FROM thread_members WHERE key LIKE 'server:%' AND added_at < ?", now - SERVER_THREAD_KEEP_MS],
    ["guild_threads", "DELETE FROM guild_threads WHERE key LIKE 'server:%' AND claimed_at < ?", now - SERVER_THREAD_KEEP_MS],
  ];
  const removed = {};
  for (const [name, q, cutoff] of steps) {
    try {
      const r = await env.DB.prepare(q).bind(cutoff).run();
      removed[name] = r.meta.changes;
    } catch (err) {
      console.error("cleanup", name, String(err));
    }
  }
  try {
    removed.emptyServerThreads = await sweepEmptyServerThreads(env, now);
  } catch (err) {
    console.error("cleanup", "emptyServerThreads", String(err));
  }
  console.log("cleanup", JSON.stringify(removed));
  return removed;
}

// ---------- message history ----------

// Never lets a history problem (e.g. the table not created yet) break posting.
async function storeMessage(env, channel, m) {
  try {
    const now = Date.now();
    await env.DB.prepare(
      "INSERT INTO messages (channel, user_id, name, avatar_url, scene, text, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
    )
      .bind(channel, m.userId, m.name, m.avatarUrl, m.scene, m.text, now)
      .run();
    if (Math.random() < 1 / PRUNE_EVERY) {
      await env.DB.prepare("DELETE FROM messages WHERE created_at < ?")
        .bind(now - MESSAGE_TTL_MS)
        .run();
    }
  } catch (err) {
    console.error("storeMessage", err);
  }
}

// ---------- threads ----------

// Posts payload into the thread for `key`, creating the forum thread first if needed.
// Several messages from the same new server can arrive at once, so one request
// "claims" the row and creates the thread while the others wait for it.
async function postToThread(
  env,
  key,
  makeName,
  payload,
  allowCreate,
  deadline,
  afterCreate = null, // optional relay post sent right after a NEW thread is created
  who = null, // { userId, ip } charged for a new thread
) {
  for (let attempt = 0; attempt < 4; attempt++) {
    let row = await env.DB.prepare(
      "SELECT thread_id FROM threads WHERE key = ?",
    )
      .bind(key)
      .first();

    if (row?.thread_id) {
      const res = await discord(env, payload, row.thread_id, deadline);
      if (res.ok) return true;
      // Only "Unknown Channel" means the thread is gone. Any other 404 (e.g. 10015 Unknown Webhook)
      // is a setup problem, and the thread mappings must be kept for when it is fixed.
      if (res.body?.code === 10003) {
        if (!allowCreate) {
          // Lobby: keep a tombstone so the code stays closed and is never handed out again.
          await env.DB.prepare(
            "UPDATE threads SET thread_id = ? WHERE key = ? AND thread_id = ?",
          )
            .bind(CLOSED, key, row.thread_id)
            .run();
          return "lobby closed";
        }
        await env.DB.prepare(
          "DELETE FROM threads WHERE key = ? AND thread_id = ?",
        )
          .bind(key, row.thread_id)
          .run();
        continue;
      }
      return discordReason(res);
    }

    if (row && row.thread_id === CLOSED) {
      if (!allowCreate) return "lobby closed";
      // Server rows are never tombstoned; clear a stray one so the thread can be re-created.
      await env.DB.prepare(
        "DELETE FROM threads WHERE key = ? AND thread_id = ?",
      )
        .bind(key, CLOSED)
        .run();
      continue;
    }

    if (!allowCreate) return "lobby closed";

    const now = Date.now();
    const claim = await env.DB.prepare(
      `INSERT INTO threads (key, thread_id, claimed_at) VALUES (?, NULL, ?)
       ON CONFLICT(key) DO UPDATE SET claimed_at = excluded.claimed_at
       WHERE threads.thread_id IS NULL AND threads.claimed_at < ?`,
    )
      .bind(key, now, now - CLAIM_STALE_MS)
      .run();

    if (claim.meta.changes === 1) {
      if (!(await allowNewThread(env, who?.userId, who?.ip))) {
        await env.DB.prepare(
          "DELETE FROM threads WHERE key = ? AND thread_id IS NULL",
        )
          .bind(key)
          .run();
        return TOO_MANY_THREADS;
      }
      const name = cut(await makeName(), 100);
      const res = await discord(
        env,
        { ...payload, thread_name: name },
        null,
        deadline,
      );
      if (!res.ok || !res.body?.channel_id) {
        await env.DB.prepare(
          "DELETE FROM threads WHERE key = ? AND thread_id IS NULL",
        )
          .bind(key)
          .run();
        return discordReason(res);
      }
      if (afterCreate) {
        // Sent before the thread id is saved, so messages from others waiting for the thread land after it.
        // Best effort: a failed join-link post never fails the player's message.
        const extra = await discord(
          env,
          afterCreate,
          res.body.channel_id,
          deadline,
        );
        if (!extra.ok) console.error("join link post failed", extra.status);
      }
      await env.DB.prepare("UPDATE threads SET thread_id = ? WHERE key = ?")
        .bind(res.body.channel_id, key)
        .run();
      return true;
    }

    // Someone else is creating it right now: wait for the thread id to appear, but never past the deadline.
    // (Stops early if the row vanished, i.e. the creator failed: the next attempt claims it.)
    for (let i = 0; i < 12 && row && row.thread_id === null; i++) {
      if (Date.now() + 400 > deadline) return discordReason({ status: 429 });
      await sleep(400);
      row = await env.DB.prepare("SELECT thread_id FROM threads WHERE key = ?")
        .bind(key)
        .first();
    }
  }
  return "gave up";
}

function discordReason(res) {
  return `discord ${res.status}${res.body?.code ? ` (${res.body.code})` : ""}`;
}

// Relay post that follows the first message of a new server thread: a link that opens this exact server.
// https://www.roblox.com/games/start?placeId=..&gameInstanceId=.. is Roblox's documented deep link
// (gameInstanceId = the server's JobId). Roblox marks that page as deprecated in favour of share links,
// so this is a best-effort extra that may stop working.
function joinLinkPayload(placeId, jobId) {
  const link = `https://www.roblox.com/games/start?placeId=${placeId}&gameInstanceId=${jobId.toLowerCase()}`;
  return {
    content: `[Join this server](${link})`,
    username: "Jeeb Tool Relay",
    allowed_mentions: { parse: [] },
    flags: SUPPRESS_EMBEDS,
  };
}

async function serverThreadName(placeId, universeId, jobId, env) {
  const game = env?.ROBLOX_LOOKUPS === "off" ? "" : await gameName(placeId, universeId);
  return `${game || "Roblox server"} · ${jobId.slice(0, 8)}`;
}

async function gameName(placeId, universeId) {
  try {
    let uid = universeId;
    if (!uid && placeId) {
      const r = await fetch(
        `https://apis.roblox.com/universes/v1/places/${placeId}/universe`,
        robloxInit(),
      );
      if (r.ok) uid = String((await r.json()).universeId ?? "");
    }
    if (!uid) return "";
    const r = await fetch(
      `https://games.roblox.com/v1/games?universeIds=${uid}`,
      robloxInit(),
    );
    if (!r.ok) return "";
    return (await r.json()).data?.[0]?.name ?? "";
  } catch {
    return "";
  }
}

function robloxInit() {
  return { signal: AbortSignal.timeout(ROBLOX_TIMEOUT_MS) };
}

// ---------- Roblox profile ----------

async function getProfile(env, userId) {
  const row = await env.DB.prepare(
    "SELECT username, avatar_url, fetched_at FROM profiles WHERE user_id = ?",
  )
    .bind(userId)
    .first();
  if (row && Date.now() - row.fetched_at < PROFILE_TTL_MS) {
    return { username: row.username, avatarUrl: row.avatar_url };
  }

  let username = row?.username || `User ${userId}`;
  let avatarUrl = row?.avatar_url || null;
  // Test-only switch (local runs): never call Roblox, use the cached row or "User <id>".
  if (env.ROBLOX_LOOKUPS === "off") return { username, avatarUrl };
  let complete = true;
  try {
    // Both lookups at once, so a slow Roblox costs one timeout, not two.
    const [u, t] = await Promise.all([
      fetch(`https://users.roblox.com/v1/users/${userId}`, robloxInit()).catch(
        () => null,
      ),
      fetch(
        `https://thumbnails.roblox.com/v1/users/avatar-headshot?userIds=${userId}&size=150x150&format=Png&isCircular=false`,
        robloxInit(),
      ).catch(() => null),
    ]);
    if (u?.ok) username = (await u.json()).name || username;
    else complete = false;
    const img = t?.ok ? (await t.json()).data?.[0] : null;
    if (img?.state === "Completed" && img.imageUrl) avatarUrl = img.imageUrl;
    else complete = false;
  } catch {
    complete = false;
  }

  // If Roblox was slow or the headshot wasn't ready, cache briefly so we retry soon.
  const fetchedAt = complete
    ? Date.now()
    : Date.now() - PROFILE_TTL_MS + 60_000;
  await env.DB.prepare(
    `INSERT INTO profiles (user_id, username, avatar_url, fetched_at) VALUES (?, ?, ?, ?)
     ON CONFLICT(user_id) DO UPDATE SET username = excluded.username, avatar_url = excluded.avatar_url, fetched_at = excluded.fetched_at`,
  )
    .bind(userId, username, avatarUrl, fetchedAt)
    .run();
  return { username, avatarUrl };
}

// ---------- Discord ----------

// When this Worker instance last saw the whole webhook's bucket run out, and when it refills.
// Best effort only: each Cloudflare instance has its own copy.
let webhookResetAt = 0;
// Per-thread ("shared" scope) limits, so one busy thread never holds up the others.
// Thread creation (no thread id yet) is tracked under NEW_THREAD.
const threadResetAt = new Map();
const NEW_THREAD = "new";

function resetFor(threadKey) {
  return Math.max(webhookResetAt, threadResetAt.get(threadKey) ?? 0);
}

function noteThreadLimit(threadKey, until) {
  if (threadResetAt.size > 500) {
    const now = Date.now();
    for (const [k, t] of threadResetAt) if (t <= now) threadResetAt.delete(k);
  }
  threadResetAt.set(
    threadKey,
    Math.max(threadResetAt.get(threadKey) ?? 0, until),
  );
}

async function discord(env, payload, threadId, deadline) {
  const url = new URL(env.WEBHOOK_URL);
  url.searchParams.set("wait", "true");
  if (threadId) url.searchParams.set("thread_id", threadId);
  const threadKey = threadId || NEW_THREAD;
  const limited = { ok: false, status: 429, body: null };

  for (let i = 0; i < 2; i++) {
    const now = Date.now();
    const wait = resetFor(threadKey) - now;
    if (wait > MAX_DISCORD_WAIT_MS || now + Math.max(wait, 0) >= deadline)
      return limited;
    if (wait > 0) await sleep(wait);

    let r;
    try {
      r = await fetch(url, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(payload),
        // Don't let a hanging Discord call run past the request budget (small floor so it can still answer).
        signal: AbortSignal.timeout(Math.max(1500, deadline - Date.now())),
      });
    } catch (err) {
      console.error("discord fetch failed", String(err));
      return { ok: false, status: 504, body: null };
    }
    let body = null;
    try {
      body = await r.json();
    } catch {}

    // The route bucket for executing a webhook is per webhook (webhook id is the major parameter).
    const remaining = r.headers.get("x-ratelimit-remaining");
    const resetAfter = parseFloat(
      r.headers.get("x-ratelimit-reset-after") ?? "",
    );
    if (remaining === "0" && resetAfter > 0)
      webhookResetAt = Math.max(webhookResetAt, Date.now() + resetAfter * 1000);

    if (r.status === 429) {
      // Retry-After header is in seconds; the body's retry_after is the fallback.
      const retry =
        parseFloat(r.headers.get("retry-after") ?? "") ||
        body?.retry_after ||
        1;
      const until = Date.now() + retry * 1000;
      const scope = (r.headers.get("x-ratelimit-scope") ?? "").toLowerCase();
      if (scope === "user" || scope === "global" || body?.global === true) {
        webhookResetAt = Math.max(webhookResetAt, until);
      } else {
        // "shared" (per-resource, i.e. this thread or the forum for new threads): only this thread waits.
        noteThreadLimit(threadKey, until);
      }
      continue; // the top of the loop waits, or gives up if the wait is too long / past the deadline
    }
    if (!r.ok) console.error("discord", r.status, JSON.stringify(body));
    return { ok: r.ok, status: r.status, body };
  }
  return limited;
}

// ---------- helpers ----------

// Fixed-window counter in the rate table. Keys: "<userId>" and "ip:<addr>" (posts, 20s),
// "nt:<userId>", "nt:ip:<addr>" and "global:new-threads" (new threads, 10 min).
function rateStmt(env, key, cost, windowMs) {
  const now = Date.now();
  return env.DB.prepare(
    `INSERT INTO rate (user_id, window_start, count) VALUES (?, ?, ?)
     ON CONFLICT(user_id) DO UPDATE SET
       count = CASE WHEN rate.window_start < ? THEN excluded.count ELSE rate.count + excluded.count END,
       window_start = CASE WHEN rate.window_start < ? THEN excluded.window_start ELSE rate.window_start END
     RETURNING count`,
  ).bind(key, now, cost, now - windowMs, now - windowMs);
}

// Charges one Discord post to the user and (if known) to their IP, in one D1 round trip.
// Both must be under their limits.
async function allowPost(env, userId, ip) {
  const stmts = [rateStmt(env, userId, 1, RATE_WINDOW_MS)];
  if (ip) stmts.push(rateStmt(env, ip, 1, RATE_WINDOW_MS));
  const res = await env.DB.batch(stmts);
  const count = (i) => res[i]?.results?.[0]?.count ?? 1;
  if (count(0) > RATE_MAX) return false;
  return !ip || count(1) <= RATE_IP_MAX;
}

// Charges one new thread to the user and IP first; only if both are within their share is the
// global counter charged, so someone over their own share can't eat into everyone else's.
async function allowNewThread(env, userId, ip) {
  const stmts = [];
  if (userId) stmts.push(rateStmt(env, `nt:${userId}`, 1, NEW_THREAD_WINDOW_MS));
  if (ip) stmts.push(rateStmt(env, `nt:${ip}`, 1, NEW_THREAD_WINDOW_MS));
  if (stmts.length) {
    const res = await env.DB.batch(stmts);
    const count = (i) => res[i]?.results?.[0]?.count ?? 1;
    if (userId && count(0) > NEW_THREAD_USER_MAX) return false;
    if (ip && count(userId ? 1 : 0) > NEW_THREAD_IP_MAX) return false;
  }
  const max = Number(env.NEW_THREAD_MAX) > 0 ? Number(env.NEW_THREAD_MAX) : NEW_THREAD_MAX;
  const row = await rateStmt(env, NEW_THREAD_KEY, 1, NEW_THREAD_WINDOW_MS).first();
  return (row?.count ?? 1) <= max;
}

// Rate-limit key for the caller's address. CF-Connecting-IP is set by Cloudflare and can't be spoofed.
// IPv4 is used as is ("ip:203.0.113.7"). An IPv6 client usually controls a whole /64 (and rotates
// addresses inside it), so IPv6 is keyed by its /64 ("ip:2001:db8:1:2::/64").
function clientIp(req) {
  const raw = (req.headers.get("cf-connecting-ip") ?? "").trim().slice(0, 64);
  if (!raw.includes(":")) return raw ? `ip:${raw}` : "";
  const v4 = raw.match(/^::ffff:(\d{1,3}(?:\.\d{1,3}){3})$/i); // IPv4-mapped: same as plain IPv4
  if (v4) return `ip:${v4[1]}`;
  const net = ipv6Prefix64(raw);
  return net ? `ip:${net}::/64` : `ip:${raw}`;
}

// "2001:db8:1:2:aaaa::1" -> "2001:db8:1:2" (first 4 hextets, no leading zeros), or "" if unparsable.
function ipv6Prefix64(addr) {
  let a = addr.toLowerCase().replace(/^\[|\]$/g, "").split("%")[0];
  if (a.includes(".")) {
    // Embedded IPv4 tail (e.g. ::ffff:1.2.3.4): only its position matters here, as 2 hextets.
    a = a.replace(/[\d.]+$/, "0:0");
  }
  const halves = a.split("::");
  if (halves.length > 2) return "";
  const head = halves[0] ? halves[0].split(":") : [];
  const tail = halves.length === 2 && halves[1] ? halves[1].split(":") : [];
  const fill = halves.length === 2 ? 8 - head.length - tail.length : 0;
  if (fill < 0) return "";
  const parts = [...head, ...Array(fill).fill("0"), ...tail];
  if (parts.length !== 8 || !parts.every((h) => /^[0-9a-f]{1,4}$/.test(h))) return "";
  return parts.slice(0, 4).map((h) => h.replace(/^0+(?=.)/, "")).join(":");
}

// Truncate by code points, so emoji and other astral characters are never cut in half.
function cut(s, n) {
  return Array.from(s).slice(0, n).join("");
}

// The payload as Discord gets it: a chosen colour turns the content into one coloured ansi line.
function withColor(p) {
  const { _color, _label, _body, ...rest } = p;
  return _color ? { ...rest, content: ansiLine(_color, _label, _body) } : rest;
}

function webhookName(rpName, username) {
  let name = rpName ? `${rpName} (${username})` : username;
  // Discord refuses webhook names containing these words.
  name = name.replace(/discord/gi, "d1scord").replace(/clyde/gi, "c1yde");
  return cut(name, 80).trim() || "Player";
}

function cleanText(t) {
  if (typeof t !== "string") return "";
  return cut(t.replace(CONTROL_RE, "").trim(), MAX_TEXT).trim();
}

function cleanRpName(n) {
  if (typeof n !== "string") return "";
  return cut(
    n.replace(CONTROL_RE, "").replace(/[()]/g, "").trim(),
    MAX_RP_NAME,
  ).trim();
}

function cleanScene(s) {
  if (typeof s !== "string") return "";
  return cut(s.replace(CONTROL_RE, "").trim(), MAX_SCENE).trim();
}

function escapeMd(s) {
  return s.replace(/([\\*_`~|>\[\]])/g, "\\$1");
}

function randomCode() {
  const bytes = crypto.getRandomValues(new Uint8Array(4));
  return [...bytes]
    .map((b) => CODE_ALPHABET[b % CODE_ALPHABET.length])
    .join("");
}

async function readJson(req) {
  try {
    const b = await req.json();
    return b && typeof b === "object" ? b : null;
  } catch {
    return null;
  }
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function once(fn) {
  let p;
  return () => (p ??= fn());
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}
