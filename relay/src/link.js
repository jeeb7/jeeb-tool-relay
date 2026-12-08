// Linking a player's Discord account to their Roblox account, and the bot's slash commands.
//
//   App:     POST /link/start   { userId }   -> { code, expiresIn, url }   (needs X-App-Key)
//   Player:  opens `url` in the browser: "Log in with Discord" (OAuth2, scopes identify + guilds),
//            or types  /link <code>  in a Discord server that has the bot.
//   Browser: GET /oauth/start?c=<code> -> Discord -> GET /oauth/callback (no app key)
//   App:     GET  /link/status?userId=<id> -> { linked, discordName, communities: [names] }  (needs X-App-Key)
//   Discord: POST /interactions  (signed by Discord; checked with DISCORD_PUBLIC_KEY, no app key)
//
// Slash commands: /setup [channel] and /remove (server admins), /status, /link <code>, /unlink.
//
// Logging in with Discord also tells the relay which Discord servers the player is in, so their chat
// reaches every community that has run /setup (see community.js). The list is refreshed every 6 hours
// with the stored refresh token.
//
// Secrets/vars: DISCORD_PUBLIC_KEY, DISCORD_APP_ID, DISCORD_CLIENT_SECRET, DISCORD_BOT_TOKEN.
//
// Note: the relay trusts the Roblox user id the app sends, like everywhere else. Anyone with the
// shared app key could start a link for someone else's Roblox id. Proving Roblox ownership
// (e.g. a code in the Roblox profile) is a separate, later step.

import {
  apiBase,
  checkIn,
  checkOut,
  checkedIn,
  guildStatus,
  rememberGuildMember,
  setupGuild,
  uninstallGuild,
} from "./community.js";

const LINK_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"; // no 0/O or 1/I
const LINK_CODE_RE = /^[A-HJ-NP-Z2-9]{6}$/;
const LINK_TTL_MS = 10 * 60 * 1000;
const ID_RE = /^\d{1,20}$/;
const SNOWFLAKE_RE = /^\d{15,25}$/;
const GUILDS_REFRESH_MS = 6 * 60 * 60 * 1000;
const MANAGE_GUILD = 1n << 5n;
const ADMINISTRATOR = 1n << 3n;

const EPHEMERAL = 64; // only the person who ran the command sees the reply

// ---------- app endpoints ----------

export async function linkStart(req, env, isBlocked = async () => false) {
  const body = await req.json().catch(() => null);
  const userId = String(body?.userId ?? "");
  if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
  if (await isBlocked(userId)) return json({ error: "blocked" }, 403);

  const now = Date.now();
  // One live code per player: a new request replaces the old one.
  await env.DB.prepare("DELETE FROM link_codes WHERE user_id = ? OR expires_at < ?").bind(userId, now).run();
  for (let i = 0; i < 10; i++) {
    const code = randomCode(6);
    const res = await env.DB.prepare("INSERT OR IGNORE INTO link_codes (code, user_id, expires_at) VALUES (?, ?, ?)")
      .bind(code, userId, now + LINK_TTL_MS)
      .run();
    if (res.meta.changes === 1) {
      const url = oauthReady(env) ? `${new URL(req.url).origin}/oauth/start?c=${code}` : null;
      return json({ code, expiresIn: LINK_TTL_MS / 1000, url });
    }
  }
  return json({ error: "could not make a code" }, 503);
}

export async function linkStatus(url, env) {
  const userId = url.searchParams.get("userId") ?? "";
  if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
  const row = await env.DB.prepare("SELECT discord_id, discord_name FROM discord_links WHERE user_id = ?").bind(userId).first();
  if (!row) return json({ linked: false, discordName: null, communities: [] });
  await refreshGuilds(env, row.discord_id).catch((err) => console.error("guild refresh", String(err)));
  let communities = [];
  try {
    const { results } = await env.DB.prepare(
      `SELECT g.name FROM user_guilds ug JOIN guilds g ON g.guild_id = ug.guild_id
        WHERE ug.discord_id = ? ORDER BY g.created_at`,
    )
      .bind(row.discord_id)
      .all();
    communities = (results ?? []).map((r) => r.name || "a Discord server");
  } catch (err) {
    if (!String(err).includes("no such table")) throw err;
  }
  const c = await checkedIn(env, row.discord_id);
  return json({ linked: true, discordName: row.discord_name ?? null, communities, checkedIn: c ? { name: c.name, until: c.until } : null });
}

// ---------- Discord login (OAuth2) ----------

function oauthReady(env) {
  return Boolean(env.DISCORD_APP_ID && env.DISCORD_CLIENT_SECRET);
}

function redirectUri(url) {
  return `${url.origin}/oauth/callback`;
}

export async function oauthStart(url, env) {
  if (!oauthReady(env)) return page("Discord login isn't set up on this relay yet.", 404);
  const code = (url.searchParams.get("c") ?? "").toUpperCase();
  const row = LINK_CODE_RE.test(code)
    ? await env.DB.prepare("SELECT expires_at FROM link_codes WHERE code = ?").bind(code).first()
    : null;
  if (!row || row.expires_at < Date.now())
    return page("This link has expired. Click <b>Link Discord</b> in the app again.", 400);
  const q = new URLSearchParams({
    client_id: env.DISCORD_APP_ID,
    response_type: "code",
    redirect_uri: redirectUri(url),
    scope: "identify guilds",
    state: code,
    prompt: "none",
  });
  return Response.redirect(`https://discord.com/oauth2/authorize?${q}`, 302);
}

export async function oauthCallback(url, env) {
  if (!oauthReady(env)) return page("Discord login isn't set up on this relay yet.", 404);
  if (url.searchParams.get("error")) {
    await noteOauthError(env, `authorize: ${String(url.searchParams.get("error")).slice(0, 60)} ${String(url.searchParams.get("error_description") ?? "").slice(0, 120)}`);
    return page("You cancelled the Discord login, or Discord refused it. Nothing was changed. Try <b>Link Discord</b> again.", 200);
  }
  const code = (url.searchParams.get("state") ?? "").toUpperCase();
  const grant = url.searchParams.get("code") ?? "";
  if (!LINK_CODE_RE.test(code) || !grant) return page("That login link is broken. Try <b>Link Discord</b> in the app again.", 400);
  const row = await env.DB.prepare("SELECT user_id, expires_at FROM link_codes WHERE code = ?").bind(code).first();
  if (!row || row.expires_at < Date.now())
    return page("This link has expired. Click <b>Link Discord</b> in the app again.", 400);

  const tok = await tokenRequest(env, {
    grant_type: "authorization_code",
    code: grant,
    redirect_uri: redirectUri(url),
  });
  if (!tok?.access_token) return page("Discord didn't accept the login. Try <b>Link Discord</b> in the app again.", 502);
  const me = await userApi(env, tok.access_token, "/users/@me");
  if (!me?.id) {
    await noteOauthError(env, "users/@me failed");
    return page("Couldn't read your Discord account. Try again.", 502);
  }

  const name = me.global_name || me.username || me.id;
  await saveLink(env, code, row.user_id, me.id, name);
  await env.DB.prepare(
    `INSERT INTO discord_tokens (discord_id, refresh_token, guilds_at) VALUES (?, ?, 0)
     ON CONFLICT(discord_id) DO UPDATE SET refresh_token = excluded.refresh_token, guilds_at = 0`,
  )
    .bind(me.id, tok.refresh_token ?? "")
    .run();
  await storeGuilds(env, me.id, tok.access_token);

  const roblox = await env.DB.prepare("SELECT username FROM profiles WHERE user_id = ?").bind(row.user_id).first();
  return page(
    `Linked! Discord <b>${esc(name)}</b> is now connected to Roblox <b>${esc(roblox?.username ?? `user ${row.user_id}`)}</b>.<br>You can close this tab and go back to the app.`,
    200,
  );
}

async function storeGuilds(env, discordId, accessToken) {
  const guilds = await userApi(env, accessToken, "/users/@me/guilds");
  if (!Array.isArray(guilds)) return false;
  const stmts = [env.DB.prepare("DELETE FROM user_guilds WHERE discord_id = ?").bind(discordId)];
  for (const g of guilds.slice(0, 200)) {
    if (SNOWFLAKE_RE.test(String(g?.id)))
      stmts.push(env.DB.prepare("INSERT OR IGNORE INTO user_guilds (discord_id, guild_id) VALUES (?, ?)").bind(discordId, String(g.id)));
  }
  stmts.push(env.DB.prepare("UPDATE discord_tokens SET guilds_at = ? WHERE discord_id = ?").bind(Date.now(), discordId));
  await env.DB.batch(stmts);
  return true;
}

// Re-reads the player's Discord servers when the stored list is older than 6 hours.
export async function refreshGuilds(env, discordId) {
  if (!oauthReady(env)) return;
  const t = await env.DB.prepare("SELECT refresh_token, guilds_at FROM discord_tokens WHERE discord_id = ?").bind(discordId).first();
  if (!t?.refresh_token || t.guilds_at > Date.now() - GUILDS_REFRESH_MS) return;
  const tok = await tokenRequest(env, { grant_type: "refresh_token", refresh_token: t.refresh_token });
  if (!tok?.access_token) {
    // Revoked or expired: keep the link and the last known servers, stop trying.
    await env.DB.prepare("UPDATE discord_tokens SET refresh_token = '', guilds_at = ? WHERE discord_id = ?").bind(Date.now(), discordId).run();
    return;
  }
  await env.DB.prepare("UPDATE discord_tokens SET refresh_token = ? WHERE discord_id = ?")
    .bind(tok.refresh_token ?? t.refresh_token, discordId)
    .run();
  await storeGuilds(env, discordId, tok.access_token);
}

async function tokenRequest(env, fields) {
  try {
    const r = await fetch(`${apiBase(env)}/oauth2/token`, {
      method: "POST",
      headers: {
        "content-type": "application/x-www-form-urlencoded",
        authorization: "Basic " + btoa(`${env.DISCORD_APP_ID}:${env.DISCORD_CLIENT_SECRET}`),
      },
      body: new URLSearchParams(fields),
      signal: AbortSignal.timeout(5000),
    });
    const body = await r.json().catch(() => null);
    if (!r.ok) {
      console.error("oauth token", r.status, body?.error);
      await noteOauthError(env, `${fields.grant_type}: ${r.status} ${body?.error ?? ""} ${body?.error_description ?? ""}`);
    }
    return r.ok ? body : null;
  } catch (err) {
    console.error("oauth token", String(err));
    return null;
  }
}

// Last Discord login problem, kept in settings (key oauth_last_error) so it can be checked later.
// Discord's error codes only (e.g. invalid_client, invalid_grant), never tokens or secrets.
async function noteOauthError(env, what) {
  try {
    await env.DB.prepare(
      "INSERT INTO settings (key, value) VALUES ('oauth_last_error', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
    )
      .bind(`${new Date().toISOString()} ${what}`.slice(0, 300))
      .run();
  } catch {}
}

async function userApi(env, accessToken, path) {
  try {
    const r = await fetch(apiBase(env) + path, {
      headers: { authorization: `Bearer ${accessToken}` },
      signal: AbortSignal.timeout(5000),
    });
    return r.ok ? await r.json() : null;
  } catch {
    return null;
  }
}

// One Discord account <-> one Roblox account: replace any older link on either side.
async function saveLink(env, code, robloxId, discordId, name) {
  await env.DB.batch([
    env.DB.prepare("DELETE FROM link_codes WHERE code = ?").bind(code),
    env.DB.prepare("DELETE FROM discord_links WHERE discord_id = ? OR user_id = ?").bind(discordId, robloxId),
    env.DB.prepare("INSERT INTO discord_links (user_id, discord_id, discord_name, linked_at) VALUES (?, ?, ?, ?)").bind(
      robloxId,
      discordId,
      name,
      Date.now(),
    ),
  ]);
}

// ---------- Discord interactions ----------

export async function interactions(req, env, ctx) {
  if (!env.DISCORD_PUBLIC_KEY) return json({ error: "not configured" }, 404);
  const signature = req.headers.get("x-signature-ed25519") ?? "";
  const timestamp = req.headers.get("x-signature-timestamp") ?? "";
  const raw = await req.text();
  if (!(await verifyDiscord(env.DISCORD_PUBLIC_KEY, signature, timestamp, raw))) {
    return new Response("bad request signature", { status: 401 });
  }
  const body = JSON.parse(raw);

  if (body.type === 1) return json({ type: 1 }); // PING from Discord when the endpoint URL is saved

  if (body.type === 2) {
    const user = body.member?.user ?? body.user;
    if (!user?.id) return reply("Run this inside the server.");
    const name = user.global_name || user.username || user.id;
    const guildId = body.guild_id ?? null;
    const cmd = body.data?.name;
    const opt = (n) => body.data?.options?.find((o) => o.name === n)?.value;

    // Anyone who uses a command here is a member of this server.
    if (guildId && body.member) await rememberGuildMember(env, user.id, guildId).catch(() => {});

    if (cmd === "link") {
      const code = String(opt("code") ?? "").trim().toUpperCase();
      if (!LINK_CODE_RE.test(code)) return reply("That doesn't look like a link code. It's the 6 letters/numbers shown in the Jeeb Tool Relay app.");
      const row = await env.DB.prepare("SELECT user_id, expires_at FROM link_codes WHERE code = ?").bind(code).first();
      if (!row || row.expires_at < Date.now()) {
        return reply("That code has expired or doesn't exist. Click **Link Discord** in the app again for a new one.");
      }
      await saveLink(env, code, row.user_id, user.id, name);
      const roblox = await env.DB.prepare("SELECT username FROM profiles WHERE user_id = ?").bind(row.user_id).first();
      return reply(`Linked! Your Discord account is now connected to Roblox **${roblox?.username ?? `user ${row.user_id}`}**.`);
    }

    if (cmd === "unlink") {
      // Everything we hold about this Discord account goes (see /privacy).
      const [res] = await env.DB.batch(
        ["discord_links", "discord_tokens", "user_guilds", "checkins", "thread_members"].map((t) =>
          env.DB.prepare(`DELETE FROM ${t} WHERE discord_id = ?`).bind(user.id),
        ),
      );
      return reply(res.meta.changes ? "Unlinked. Your Discord account is no longer connected to a Roblox account, and what the relay kept about it (login token, server list, check-in) is deleted." : "Your Discord account isn't linked.");
    }

    if (cmd === "status") {
      if (!guildId) return reply("Run this inside a server.");
      return reply(await guildStatus(env, guildId, user.id));
    }

    if (cmd === "checkin") {
      if (!guildId) return reply("Run this inside a server.");
      const linked = await env.DB.prepare("SELECT 1 AS x FROM discord_links WHERE discord_id = ?").bind(user.id).first();
      if (!linked) return reply("Link your Roblox account first: click **Link Discord** in the Jeeb Tool Relay app.");
      const set = await env.DB.prepare("SELECT 1 AS x FROM guilds WHERE guild_id = ?").bind(guildId).first();
      if (!set) return reply("This server isn't set up yet. An admin can run **/setup**.");
      const before = await checkedIn(env, user.id);
      const until = await checkIn(env, user.id, guildId);
      const moved = before && before.guildId !== guildId ? ` (moved from **${before.name}**)` : "";
      return reply(
        `Checked in here until <t:${Math.floor(until / 1000)}:f>${moved}. Each Roblox server you join now gets its own thread in this server. ` +
          "Your other Discord servers only get your chat if a thread for that Roblox server is already there. **/checkout** to stop early.",
      );
    }

    if (cmd === "checkout") {
      return reply((await checkOut(env, user.id))
        ? "Checked out. Your Roblox servers won't start new threads until you **/checkin** again."
        : "You weren't checked in.");
    }

    if (cmd === "filter") {
      if (!guildId) return reply("Run this inside a server.");
      if (!isServerAdmin(body.member)) return reply("Only people with **Manage Server** can do this.");
      return reply(await guildFilterCommand(env, guildId, body.data?.options?.[0]));
    }

    if (cmd === "setup" || cmd === "remove") {
      if (!guildId) return reply("Run this inside a server.");
      if (!isServerAdmin(body.member)) return reply("Only people with **Manage Server** can do this.");
      if (!env.DISCORD_BOT_TOKEN || !env.DISCORD_APP_ID) return reply("The relay isn't fully set up yet (missing bot token).");
      // These make several Discord calls: answer "thinking..." now and fill in the reply when done.
      const work = (async () => {
        let text;
        try {
          if (cmd === "setup") {
            const guild = await guildName(env, guildId);
            const channel = opt("channel");
            text = await setupGuild(env, guildId, guild, channel && SNOWFLAKE_RE.test(String(channel)) ? String(channel) : null, user.id);
          } else {
            text = await uninstallGuild(env, guildId);
          }
        } catch (err) {
          console.error(cmd, String(err));
          text = "Something went wrong. Try again in a minute.";
        }
        await fetch(`${apiBase(env)}/webhooks/${env.DISCORD_APP_ID}/${body.token}/messages/@original`, {
          method: "PATCH",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ content: text, allowed_mentions: { parse: [] } }),
        }).catch((err) => console.error("followup", String(err)));
      })();
      if (ctx?.waitUntil) ctx.waitUntil(work);
      else await work;
      return json({ type: 5, data: { flags: EPHEMERAL } });
    }
    return reply("Unknown command.");
  }
  return json({ error: "unsupported interaction" }, 400);
}

const MAX_GUILD_WORDS = 300;
const MAX_WORD_LEN = 40;

function filterWords(text) {
  return [
    ...new Set(
      String(text ?? "")
        .split(",")
        .map((w) => w.replace(/[\u0000-\u001f\u007f]/g, "").trim().toLowerCase().replace(/\s+/g, " "))
        .filter((w) => w && Array.from(w).length <= MAX_WORD_LEN),
    ),
  ].slice(0, 50);
}

// /filter add|remove|list: this community's own words, on top of the relay-wide list.
async function guildFilterCommand(env, guildId, sub) {
  const words = filterWords(sub?.options?.find((o) => o.name === "words")?.value);
  if (sub?.name === "list") {
    const { results } = await env.DB.prepare("SELECT word FROM guild_filter_words WHERE guild_id = ? ORDER BY word")
      .bind(guildId)
      .all();
    if (!results?.length) return "This server has no extra words. Slurs are already hidden everywhere by Jeeb Tool Relay's own list.";
    // Spoilered, so the list itself isn't on show.
    return cutText(`**${results.length} extra word(s)** hidden in this server: ${results.map((r) => `||${r.word.replace(/\|/g, "")}||`).join(", ")}`, 1900);
  }
  if (!words.length) return "Give one or more words, separated by commas.";
  if (sub?.name === "add") {
    const have = await env.DB.prepare("SELECT COUNT(*) AS n FROM guild_filter_words WHERE guild_id = ?").bind(guildId).first();
    const room = Math.max(0, MAX_GUILD_WORDS - (have?.n ?? 0));
    const add = words.slice(0, room);
    if (!add.length) return `This server already has the most words allowed (${MAX_GUILD_WORDS}). Remove some first.`;
    const now = Date.now();
    await env.DB.batch(
      add.map((w) => env.DB.prepare("INSERT OR IGNORE INTO guild_filter_words (guild_id, word, created_at) VALUES (?, ?, ?)").bind(guildId, w, now)),
    );
    return `Added ${add.length} word(s). Within a minute they'll show as ### in Roblox chat posted here.` +
      (add.length < words.length ? ` (${words.length - add.length} not added: the limit is ${MAX_GUILD_WORDS}.)` : "");
  }
  if (sub?.name === "remove") {
    const res = await env.DB.batch(
      words.map((w) => env.DB.prepare("DELETE FROM guild_filter_words WHERE guild_id = ? AND word = ?").bind(guildId, w)),
    );
    const n = res.reduce((t, r) => t + (r.meta?.changes ?? 0), 0);
    return n ? `Removed ${n} word(s). Takes effect within a minute.` : "None of those words were in this server's list.";
  }
  return "Use /filter add, /filter remove or /filter list.";
}

function cutText(s, n) {
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

function isServerAdmin(member) {
  try {
    const p = BigInt(member?.permissions ?? "0");
    return (p & MANAGE_GUILD) !== 0n || (p & ADMINISTRATOR) !== 0n;
  } catch {
    return false;
  }
}

async function guildName(env, guildId) {
  try {
    const r = await fetch(`${apiBase(env)}/guilds/${guildId}`, {
      headers: { authorization: `Bot ${env.DISCORD_BOT_TOKEN}` },
      signal: AbortSignal.timeout(4000),
    });
    return r.ok ? ((await r.json()).name ?? "") : "";
  } catch {
    return "";
  }
}

// Discord signs every interaction with Ed25519 over (timestamp + raw body).
export async function verifyDiscord(publicKeyHex, signatureHex, timestamp, raw) {
  try {
    if (!/^[0-9a-f]{64}$/i.test(publicKeyHex) || !/^[0-9a-f]{128}$/i.test(signatureHex) || !timestamp) return false;
    const key = await crypto.subtle.importKey("raw", hexToBytes(publicKeyHex), { name: "Ed25519" }, false, ["verify"]);
    return await crypto.subtle.verify("Ed25519", key, hexToBytes(signatureHex), new TextEncoder().encode(timestamp + raw));
  } catch {
    return false;
  }
}

// "Add to Discord": sends a server owner to Discord's page for adding the bot.
export function invite(env, permissions) {
  if (!env.DISCORD_APP_ID) return page("The bot isn't set up on this relay yet.", 404);
  const q = new URLSearchParams({
    client_id: env.DISCORD_APP_ID,
    scope: "bot applications.commands",
    permissions: String(permissions),
  });
  return Response.redirect(`https://discord.com/oauth2/authorize?${q}`, 302);
}

function reply(content) {
  return json({ type: 4, data: { content, flags: EPHEMERAL, allowed_mentions: { parse: [] } } });
}

function page(message, status) {
  return new Response(
    `<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Jeeb Tool Relay</title>
<style>body{font:17px system-ui,sans-serif;max-width:520px;margin:15vh auto;padding:0 20px;line-height:1.5;color:#222}h1{font-size:22px}</style></head>
<body><h1>Jeeb Tool Relay</h1><p>${message}</p></body></html>`,
    { status, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } },
  );
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

function hexToBytes(hex) {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(i * 2, 2), 16);
  return out;
}

function randomCode(n) {
  const bytes = crypto.getRandomValues(new Uint8Array(n));
  return [...bytes].map((b) => LINK_ALPHABET[b % LINK_ALPHABET.length]).join("");
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json" } });
}
