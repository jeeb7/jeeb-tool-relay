// Registers the bot's slash commands everywhere the bot is added (global commands):
//   /setup [channel]  /remove  (server admins)   /status  /link <code>  /unlink
// Run it yourself:   node scripts/register-commands.mjs
// It asks for the Application ID and bot token (or reads DISCORD_APP_ID / DISCORD_BOT_TOKEN from the
// environment). The token is only sent to Discord and never saved.
// If you registered the old server-only commands before, give that server's ID when asked, so /link
// doesn't show up twice there.
import { createInterface } from "node:readline/promises";

const ask = async (name, q) => {
  if (process.env[name] !== undefined) return process.env[name].trim();
  const rl = createInterface({ input: process.stdin, output: process.stdout });
  const answer = await rl.question(q);
  rl.close();
  return answer.trim();
};

// Like ask(), but nothing is shown while typing or pasting (the token never appears on screen).
async function askHidden(name, q) {
  if (process.env[name] !== undefined) return process.env[name].trim();
  if (!process.stdin.isTTY) return ask(name, q);
  process.stdout.write(q);
  process.stdin.setRawMode(true);
  process.stdin.resume();
  let value = "";
  await new Promise((done) => {
    const onData = (buf) => {
      for (const ch of buf.toString("utf8")) {
        if (ch === "\r" || ch === "\n") {
          process.stdin.off("data", onData);
          return done();
        }
        if (ch === "\u0003") process.exit(130); // Ctrl-C
        if (ch === "\u007f" || ch === "\b") value = value.slice(0, -1);
        else if (ch >= " ") value += ch;
      }
    };
    process.stdin.on("data", onData);
  });
  process.stdin.setRawMode(false);
  process.stdin.pause();
  process.stdout.write(value ? " (hidden, " + value.length + " characters)\n" : "\n");
  return value.trim();
}

const APP = await ask("DISCORD_APP_ID", "Application ID: ");
const TOKEN = await askHidden("DISCORD_BOT_TOKEN", "Bot token (paste, then Enter; it stays hidden): ");
const OLD_GUILD = await ask("DISCORD_GUILD_ID", "Server ID with the old test commands (Enter to skip): ");
if (!/^\d{5,25}$/.test(APP) || !TOKEN || (OLD_GUILD && !/^\d{5,25}$/.test(OLD_GUILD))) {
  console.error("The Application ID (and server ID) are long numbers, and the bot token is needed.");
  process.exit(1);
}

const GUILD_ONLY = [0]; // interaction context: inside a server
const commands = [
  {
    name: "setup",
    description: "Set up Roblox Chat Relay in this server",
    default_member_permissions: String(1 << 5), // Manage Server
    contexts: GUILD_ONLY,
    options: [
      {
        type: 7,
        name: "channel",
        description: "Use this channel instead of making #roblox-chat",
        required: false,
        channel_types: [0],
      },
    ],
  },
  {
    name: "remove",
    description: "Stop Roblox Chat Relay posting in this server",
    default_member_permissions: String(1 << 5),
    contexts: GUILD_ONLY,
  },
  { name: "status", description: "Is Roblox Chat Relay set up here?", contexts: GUILD_ONLY },
  {
    name: "link",
    description: "Connect your Discord account to your Roblox account in the Roblox Chat Relay app",
    contexts: GUILD_ONLY,
    options: [{ type: 3, name: "code", description: "The 6-character code shown in the app", required: true, min_length: 6, max_length: 6 }],
  },
  { name: "unlink", description: "Disconnect your Discord account from your Roblox account", contexts: GUILD_ONLY },
];

async function put(path, body) {
  const res = await fetch(`https://discord.com/api/v10${path}`, {
    method: "PUT",
    headers: { "content-type": "application/json", authorization: `Bot ${TOKEN}` },
    body: JSON.stringify(body),
  });
  const out = await res.json().catch(() => ({}));
  if (!res.ok) {
    console.error("Discord said", res.status, JSON.stringify(out));
    process.exit(1);
  }
  return out;
}

const done = await put(`/applications/${APP}/commands`, commands);
console.log("Registered everywhere:", done.map((c) => "/" + c.name).join(", "));
if (OLD_GUILD) {
  await put(`/applications/${APP}/guilds/${OLD_GUILD}/commands`, []);
  console.log("Cleared the old server-only commands.");
}
console.log("New commands can take a minute to appear. Press Ctrl+R in Discord if they don't.");
