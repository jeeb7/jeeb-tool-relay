// Player preferences: a name colour and an optional custom profile picture.
//
//   GET    /profile?userId=<id>              -> { color, avatarUrl, custom }          (X-App-Key)
//   POST   /profile        { userId, color }  -> { ok, color }                        (X-App-Key)
//   PUT    /profile/avatar?userId=<id>        body = PNG/JPEG/GIF/WebP bytes, max 300 KB (X-App-Key)
//   DELETE /profile/avatar?userId=<id>        back to the Roblox headshot            (X-App-Key)
//   GET    /avatar/<userId>/<hash>.<ext>      the picture itself (public: Discord fetches it)
//
// Colours are the 8 text colours Discord can show (its "ansi" code blocks). Webhook names can't be
// coloured, so a player who picks one has their messages posted as a one-line ansi block with their
// name in that colour; the app and the overlay draw the name in the same shade. No colour = a normal
// message. (Discord's phone app shows ansi blocks without colour.)
//
// Pictures are stored in D1 (small: the app sends 128x128) and served from here, so no extra service
// is needed. Like everything else, the relay trusts the Roblox user id the app sends.

// Hex = how Discord draws each ansi colour; ansi = the foreground code.
export const NAME_COLORS = {
  red: { hex: "#DC322F", ansi: 31 },
  yellow: { hex: "#B58900", ansi: 33 },
  green: { hex: "#859900", ansi: 32 },
  cyan: { hex: "#2AA198", ansi: 36 },
  blue: { hex: "#268BD2", ansi: 34 },
  pink: { hex: "#D33682", ansi: 35 },
  white: { hex: "#FFFFFF", ansi: 37 },
  gray: { hex: "#4F545C", ansi: 30 },
};
// Colours from before v0.3.1 (Roblox's palette), read as the nearest Discord one.
const OLD_COLORS = { purple: "pink", orange: "yellow", tan: "white" };
function colorKey(c) {
  const k = OLD_COLORS[c] ?? c;
  return NAME_COLORS[k] ? k : "";
}

// One line of Discord ansi: the name bold in the player's colour, then the message.
// Code blocks show text literally (no markdown, no mentions); a ``` in the text is broken up so it can't end the block.
export function ansiLine(colorKeyName, label, body) {
  const code = NAME_COLORS[colorKeyName]?.ansi;
  const safe = (s) => String(s).replace(/\u001b/g, "").replace(/```/g, "`\u200b``");
  return "```ansi\n\u001b[1;" + code + "m" + safe(label) + "\u001b[0m: " + safe(body) + "\n```";
}

const MAX_AVATAR_BYTES = 300 * 1024;
const AVATAR_UPLOADS_PER_HOUR = 6;
const ID_RE = /^\d{1,20}$/;
const TYPES = { png: "image/png", jpg: "image/jpeg", gif: "image/gif", webp: "image/webp" };

function sniff(b) {
  if (b.length > 8 && b[0] === 0x89 && b[1] === 0x50 && b[2] === 0x4e && b[3] === 0x47) return "png";
  if (b.length > 3 && b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff) return "jpg";
  if (b.length > 6 && b[0] === 0x47 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x38) return "gif";
  if (b.length > 12 && String.fromCharCode(...b.slice(0, 4)) === "RIFF" && String.fromCharCode(...b.slice(8, 12)) === "WEBP")
    return "webp";
  return null;
}

// -> { color: "blue"|"" , hex, avatarHash, avatarExt } ; never throws on a missing table
export async function getPrefs(env, userId) {
  try {
    const row = await env.DB.prepare("SELECT color, avatar_hash, avatar_ext FROM user_prefs WHERE user_id = ?").bind(userId).first();
    const c = colorKey(row?.color);
    return {
      color: c,
      hex: c ? NAME_COLORS[c].hex : null,
      avatarHash: row?.avatar_hash || null,
      avatarExt: row?.avatar_ext || null,
    };
  } catch (err) {
    if (String(err).includes("no such table")) return { color: "", hex: null, avatarHash: null, avatarExt: null };
    throw err;
  }
}

export function customAvatarUrl(origin, userId, prefs) {
  return prefs.avatarHash ? `${origin}/avatar/${userId}/${prefs.avatarHash}.${prefs.avatarExt}` : null;
}

// userId -> hex colour, for the feed. Missing table or no colour: left out.
export async function colorsFor(env, userIds) {
  const ids = [...new Set(userIds)].filter((u) => ID_RE.test(String(u))).slice(0, 100);
  if (!ids.length) return {};
  try {
    const { results } = await env.DB.prepare(
      `SELECT user_id, color FROM user_prefs WHERE user_id IN (${ids.map(() => "?").join(",")})`,
    )
      .bind(...ids)
      .all();
    const out = {};
    for (const r of results ?? []) if (colorKey(r.color)) out[r.user_id] = NAME_COLORS[colorKey(r.color)].hex;
    return out;
  } catch (err) {
    if (String(err).includes("no such table")) return {};
    throw err;
  }
}

// deps: { json, isBlocked, rateStmt, profile(userId) -> { username, avatarUrl } }
export async function handleProfile(req, url, env, deps) {
  const { json } = deps;
  const origin = url.origin;

  if (req.method === "GET" && url.pathname === "/profile") {
    const userId = url.searchParams.get("userId") ?? "";
    if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
    const p = await getPrefs(env, userId);
    const custom = customAvatarUrl(origin, userId, p);
    return json({
      color: p.color,
      colorHex: p.hex,
      colors: Object.fromEntries(Object.entries(NAME_COLORS).map(([k, v]) => [k, v.hex])),
      avatarUrl: custom ?? (await deps.profile(userId)).avatarUrl ?? null,
      custom: Boolean(custom),
    });
  }

  if (req.method === "POST" && url.pathname === "/profile") {
    const body = await req.json().catch(() => null);
    const userId = String(body?.userId ?? "");
    const color = String(body?.color ?? "");
    if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
    if (color && !NAME_COLORS[color]) return json({ error: "bad color", colors: Object.keys(NAME_COLORS) }, 400);
    if (await deps.isBlocked(env, userId)) return json({ error: "blocked" }, 403);
    await env.DB.prepare(
      `INSERT INTO user_prefs (user_id, color, updated_at) VALUES (?, ?, ?)
       ON CONFLICT(user_id) DO UPDATE SET color = excluded.color, updated_at = excluded.updated_at`,
    )
      .bind(userId, color, Date.now())
      .run();
    return json({ ok: true, color, colorHex: color ? NAME_COLORS[color].hex : null });
  }

  if (url.pathname === "/profile/avatar" && (req.method === "PUT" || req.method === "DELETE")) {
    const userId = url.searchParams.get("userId") ?? "";
    if (!ID_RE.test(userId)) return json({ error: "bad userId" }, 400);
    if (req.method === "DELETE") {
      await env.DB.prepare("UPDATE user_prefs SET avatar = NULL, avatar_hash = NULL, avatar_ext = NULL, updated_at = ? WHERE user_id = ?")
        .bind(Date.now(), userId)
        .run();
      return json({ ok: true });
    }
    if (await deps.isBlocked(env, userId)) return json({ error: "blocked" }, 403);
    const len = Number(req.headers.get("content-length") ?? "0");
    if (len > MAX_AVATAR_BYTES) return json({ error: "too big", max: MAX_AVATAR_BYTES }, 413);
    const bytes = new Uint8Array(await req.arrayBuffer());
    if (!bytes.length || bytes.length > MAX_AVATAR_BYTES) return json({ error: "too big", max: MAX_AVATAR_BYTES }, 413);
    const ext = sniff(bytes);
    if (!ext) return json({ error: "not a PNG, JPEG, GIF or WebP image" }, 415);
    const n = await deps.rateStmt(env, `av:${userId}`, 1, 60 * 60_000).first();
    if ((n?.count ?? 1) > AVATAR_UPLOADS_PER_HOUR) return json({ error: "slow down" }, 429);
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const hash = [...digest.slice(0, 8)].map((b) => b.toString(16).padStart(2, "0")).join("");
    await env.DB.prepare(
      `INSERT INTO user_prefs (user_id, color, avatar, avatar_hash, avatar_ext, updated_at) VALUES (?, '', ?, ?, ?, ?)
       ON CONFLICT(user_id) DO UPDATE SET avatar = excluded.avatar, avatar_hash = excluded.avatar_hash,
         avatar_ext = excluded.avatar_ext, updated_at = excluded.updated_at`,
    )
      .bind(userId, bytes.buffer, hash, ext, Date.now())
      .run();
    return json({ ok: true, avatarUrl: `${origin}/avatar/${userId}/${hash}.${ext}` });
  }
  return null;
}

// GET /avatar/<userId>/<hash>.<ext>: public, cached for a long time (the hash changes with the picture).
export async function serveAvatar(url, env) {
  const m = url.pathname.match(/^\/avatar\/(\d{1,20})\/([0-9a-f]{16})\.(png|jpg|gif|webp)$/);
  if (!m) return new Response("not found", { status: 404 });
  let row = null;
  try {
    row = await env.DB.prepare("SELECT avatar, avatar_hash, avatar_ext FROM user_prefs WHERE user_id = ?").bind(m[1]).first();
  } catch {}
  if (!row?.avatar || row.avatar_hash !== m[2] || row.avatar_ext !== m[3]) return new Response("not found", { status: 404 });
  const bytes = row.avatar instanceof ArrayBuffer ? new Uint8Array(row.avatar) : Uint8Array.from(row.avatar);
  return new Response(bytes, {
    headers: {
      "content-type": TYPES[m[3]],
      "cache-control": "public, max-age=31536000, immutable",
      "x-content-type-options": "nosniff",
      "content-security-policy": "default-src 'none'",
    },
  });
}

// Moderation: remove a player's custom picture (admin, and when blocking with purge).
export async function clearAvatar(env, userId) {
  try {
    const r = await env.DB.prepare("UPDATE user_prefs SET avatar = NULL, avatar_hash = NULL, avatar_ext = NULL WHERE user_id = ?")
      .bind(userId)
      .run();
    return r.meta.changes > 0;
  } catch {
    return false;
  }
}
