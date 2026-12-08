-- One row per Discord forum thread the relay manages.
-- key is "server:<roblox job id>" or "lobby:<4-char code>".
-- thread_id is NULL while one request is busy creating the thread.
-- thread_id is '' (empty) for a lobby whose Discord thread was deleted: the lobby is closed for good
-- and the row stays so its code is never handed out again.
CREATE TABLE IF NOT EXISTS threads (
  key        TEXT PRIMARY KEY,
  thread_id  TEXT,
  claimed_at INTEGER NOT NULL
);

-- Cached Roblox username + headshot so we don't call Roblox on every message.
CREATE TABLE IF NOT EXISTS profiles (
  user_id    TEXT PRIMARY KEY,
  username   TEXT NOT NULL,
  avatar_url TEXT,
  fetched_at INTEGER NOT NULL
);

-- Fixed-window rate counters. user_id is the key: "<roblox user id>" (per user, 20s),
-- "ip:<address>" (per IP, 20s; IPv6 as "ip:<first 4 hextets>::/64"), and for new Discord threads
-- (10 min) "nt:<roblox user id>", "nt:ip:<address>" and "global:new-threads".
CREATE TABLE IF NOT EXISTS rate (
  user_id      TEXT PRIMARY KEY,
  window_start INTEGER NOT NULL,
  count        INTEGER NOT NULL
);

-- Recent messages, so the app can show what others typed. Only the last 24 hours are kept.
-- channel is "server:<roblox job id, lowercase>" or "lobby:<4-char code>".
-- name is the webhook display name, e.g. "Aria (Player123)".
CREATE TABLE IF NOT EXISTS messages (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  channel    TEXT NOT NULL,
  user_id    TEXT,
  name       TEXT,
  avatar_url TEXT,
  scene      TEXT,
  text       TEXT,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_channel_id ON messages (channel, id);
-- So pruning old rows doesn't read the whole table.
CREATE INDEX IF NOT EXISTS messages_created_at ON messages (created_at);

-- Moderation (added later; safe to re-run, everything is IF NOT EXISTS).
-- Blocked Roblox users get 403 {"error":"blocked"} from POST /message and POST /lobbies.
CREATE TABLE IF NOT EXISTS blocked_users (
  user_id    TEXT PRIMARY KEY,
  reason     TEXT,
  created_at INTEGER NOT NULL
);

-- Word filter: lowercase words or short phrases, masked with # in text, RP names and scenes.
-- Managed with POST /admin/filter; the optional FILTER_WORDS var adds more (comma separated).
CREATE TABLE IF NOT EXISTS filter_words (
  word       TEXT PRIMARY KEY,
  created_at INTEGER NOT NULL
);

-- Small key/value settings. "filter_version" changes whenever /admin/filter changes the word list,
-- so each Worker instance only re-reads filter_words when it changed.
CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- So the scheduled cleanup doesn't read the whole profiles table.
CREATE INDEX IF NOT EXISTS profiles_fetched_at ON profiles (fetched_at);
-- No index on rate (window_start): every rate update would write it again (twice the D1 writes),
-- and the hourly cleanup can scan the small rate table. Removed if an earlier version created it.
DROP INDEX IF EXISTS rate_window_start;

-- Discord account linking (see src/link.js).
-- Short-lived codes shown in the app; a player types /link <code> in Discord.
CREATE TABLE IF NOT EXISTS link_codes (
  code       TEXT PRIMARY KEY,
  user_id    TEXT NOT NULL,
  expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS link_codes_user ON link_codes (user_id);

-- One Roblox account <-> one Discord account.
CREATE TABLE IF NOT EXISTS discord_links (
  user_id      TEXT PRIMARY KEY,
  discord_id   TEXT NOT NULL UNIQUE,
  discord_name TEXT,
  linked_at    INTEGER NOT NULL
);

-- Communities (see src/community.js): Discord servers that ran /setup.
CREATE TABLE IF NOT EXISTS guilds (
  guild_id      TEXT PRIMARY KEY,
  channel_id    TEXT NOT NULL,
  webhook_id    TEXT NOT NULL,
  webhook_token TEXT NOT NULL,
  name          TEXT,
  setup_by      TEXT,
  created_at    INTEGER NOT NULL
);

-- Which Discord servers each linked player is in (from Discord login, or from using a command there).
CREATE TABLE IF NOT EXISTS user_guilds (
  discord_id TEXT NOT NULL,
  guild_id   TEXT NOT NULL,
  PRIMARY KEY (discord_id, guild_id)
);

-- Discord login refresh token, so the server list can be re-read every few hours.
CREATE TABLE IF NOT EXISTS discord_tokens (
  discord_id    TEXT PRIMARY KEY,
  refresh_token TEXT NOT NULL,
  guilds_at     INTEGER NOT NULL
);

-- Each community's private thread per Roblox server ("server:<jobId>") and lobby ("lobby:<CODE>").
-- thread_id NULL = being created right now.
CREATE TABLE IF NOT EXISTS guild_threads (
  guild_id   TEXT NOT NULL,
  key        TEXT NOT NULL,
  thread_id  TEXT,
  claimed_at INTEGER NOT NULL,
  PRIMARY KEY (guild_id, key)
);

-- Who the bot has added to which private thread.
CREATE TABLE IF NOT EXISTS thread_members (
  thread_id  TEXT NOT NULL,
  discord_id TEXT NOT NULL,
  guild_id   TEXT NOT NULL,
  key        TEXT NOT NULL,
  added_at   INTEGER NOT NULL,
  PRIMARY KEY (thread_id, discord_id)
);
CREATE INDEX IF NOT EXISTS thread_members_user ON thread_members (guild_id, discord_id);

-- Each community's own extra filter words (/filter add|remove|list), on top of the relay-wide list.
CREATE TABLE IF NOT EXISTS guild_filter_words (
  guild_id   TEXT NOT NULL,
  word       TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (guild_id, word)
);

-- Each player's name colour (a key from NAME_COLORS in prefs.js, '' = default) and optional custom picture.
CREATE TABLE IF NOT EXISTS user_prefs (
  user_id     TEXT PRIMARY KEY,
  color       TEXT NOT NULL DEFAULT '',
  avatar      BLOB,
  avatar_hash TEXT,
  avatar_ext  TEXT,
  updated_at  INTEGER NOT NULL
);

-- /checkin: the one community a Discord user's Roblox servers get new threads in, until until_at.
CREATE TABLE IF NOT EXISTS checkins (
  discord_id TEXT PRIMARY KEY,
  guild_id   TEXT NOT NULL,
  until_at   INTEGER NOT NULL
);

-- Which Roblox server ("server:<jobId>") each app user is in, from presence and messages.
-- A server with no row here has its community threads deleted by the cleanup.
CREATE TABLE IF NOT EXISTS server_presence (
  job_key  TEXT NOT NULL,
  user_id  TEXT NOT NULL,
  seen_at  INTEGER NOT NULL,
  PRIMARY KEY (job_key, user_id)
);
CREATE INDEX IF NOT EXISTS server_presence_user ON server_presence (user_id);
