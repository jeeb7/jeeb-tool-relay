// The bot's slash commands. The relay registers them with Discord by itself (see ensureCommands in
// index.js) whenever COMMANDS_VERSION changes, so nobody has to run a script after an update.
// scripts/register-commands.mjs does the same by hand.

export const COMMANDS_VERSION = "4";

const MANAGE_SERVER = String(1 << 5);
const GUILD_ONLY = [0]; // interaction context: inside a server

export const COMMANDS = [
  {
    name: "setup",
    description: "Set up Jeeb Tool Relay in this server",
    default_member_permissions: MANAGE_SERVER,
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
    description: "Stop Jeeb Tool Relay posting in this server",
    default_member_permissions: MANAGE_SERVER,
    contexts: GUILD_ONLY,
  },
  {
    name: "filter",
    description: "Words to hide (as ###) in Roblox chat posted to this server",
    default_member_permissions: MANAGE_SERVER,
    contexts: GUILD_ONLY,
    options: [
      {
        type: 1,
        name: "add",
        description: "Hide these words or phrases",
        options: [{ type: 3, name: "words", description: "Separate with commas, e.g. word1, word2, two words", required: true, max_length: 1000 }],
      },
      {
        type: 1,
        name: "remove",
        description: "Stop hiding these words",
        options: [{ type: 3, name: "words", description: "Separate with commas", required: true, max_length: 1000 }],
      },
      { type: 1, name: "list", description: "Show this server's words (only you see it)" },
    ],
  },
  { name: "status", description: "Is Jeeb Tool Relay set up here?", contexts: GUILD_ONLY },
  {
    name: "checkin",
    description: "For 24 hours, your Roblox servers get their own chat thread in this server",
    contexts: GUILD_ONLY,
  },
  { name: "checkout", description: "End your check-in early", contexts: GUILD_ONLY },
  {
    name: "link",
    description: "Connect your Discord account to your Roblox account in the Jeeb Tool Relay app",
    contexts: GUILD_ONLY,
    options: [{ type: 3, name: "code", description: "The 6-character code shown in the app", required: true, min_length: 6, max_length: 6 }],
  },
  { name: "unlink", description: "Disconnect your Discord account from your Roblox account", contexts: GUILD_ONLY },
];
