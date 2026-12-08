# Roblox Chat Relay

Puts what players type in Roblox chat into Discord, with each player's **RP name**, Roblox username
and avatar. Every Roblox server gets its own private Discord thread, and players can open **lobbies**
(4-character codes) to talk across servers. Works in any Roblox game; the game doesn't need to support it.

```
your Roblox chat ─► Chat Relay app ─► relay (Cloudflare) ─► private threads in each Discord community
```

## Download

**[Get the latest version](https://github.com/jeeb7/roblox-chat-relay/releases/latest)** (free):

| | File |
|---|---|
| Windows 10/11 | `RobloxChatRelay-windows.zip` |
| Mac with Apple chip (M1 or later) | `RobloxChatRelay-mac-apple-silicon.zip` |
| Mac with Intel chip | `RobloxChatRelay-mac-intel.zip` |

### First open on Windows
1. Right-click the zip, choose **Extract All**, open the folder and run **Roblox Chat Relay.exe**.
2. If Windows says *"Windows protected your PC"*: click **More info**, then **Run anyway**.
   (The app isn't paid-signed, and it reads the keyboard, so Windows is cautious.)

### First open on Mac
1. Double-click the zip, drag **Roblox Chat Relay** into **Applications**, and open it.
2. If macOS says it *"can't be opened"*: open **System Settings → Privacy & Security**, scroll down
   and click **Open Anyway**.
3. When asked, allow **Input Monitoring** (System Settings → Privacy & Security → Input Monitoring),
   then quit and reopen the app. After each update you may need to switch it off and on again there.

## For players

1. Open the app and type your **RP name**.
2. Click **Link Discord** and log in with Discord in your browser (once).
3. Play Roblox. Press `/` to chat, type, press Enter. In every Discord server you're in that uses
   Chat Relay, you're added to a private thread for your Roblox server, and your message appears there.
4. **New lobby** gives you a code to share; friends type it in **Join**. Your messages then also go to
   the lobby's thread. **Leave** removes you from it.
5. **Pause** stops everything instantly.

What the app reads: only your own keystrokes, only while Roblox is the front window, only from `/` to Enter.
It reads your Roblox user and server ID from Roblox's own log files. It never touches the game itself.

## For Discord server owners

1. **[Add Chat Relay to your server](https://roblox-chat-relay.roblox-chat-relay.workers.dev/invite)**.
2. In your server type **/setup** (needs *Manage Server*). The bot makes a `#roblox-chat` channel, or use
   `/setup channel:` to pick one.
3. Tell your members to download the app and click **Link Discord**. That's it.

Other commands: **/status**, **/remove** (stop posting here), **/link** and **/unlink** (players).
Each Roblox server and lobby gets a **private thread**: members only see the threads for the
servers and lobbies they're in. Moderators with *Manage Threads* see all of them.

## Limits

- Each player only sends **their own** messages, so everyone who wants to appear needs the app.
- Messages typed after *clicking* the chat bar (instead of pressing `/`), pasted text, or games that change
  the chat key are skipped. If anything is unclear (focus changed, a click, a shortcut), the message is
  dropped rather than guessed.
- What's posted is what was typed, not Roblox's filtered version. The relay has a word filter and can
  block players.
- `/e`, `/w` and other commands are never sent.
- The relay trusts the Roblox account the app reports. Fine for RP groups; not proof of identity.

## Running your own relay

Everything above uses the shared relay. To run your own (free Cloudflare plan):

```bash
cd relay
npm install
npx wrangler login
npx wrangler d1 create roblox-chat-relay      # put the database_id into wrangler.toml
npm run db:init
npx wrangler secret put APP_KEY               # a long random string, e.g. `openssl rand -hex 24`
npm run deploy
```

Discord bot (Discord Developer Portal → New Application):
- `DISCORD_APP_ID` in `wrangler.toml` `[vars]` = the Application ID.
- `npx wrangler secret put DISCORD_PUBLIC_KEY` (General Information),
  `DISCORD_BOT_TOKEN` (Bot → Reset Token), `DISCORD_CLIENT_SECRET` (OAuth2 → Reset Secret).
- Interactions Endpoint URL: `https://<your relay>/interactions`.
- OAuth2 → Redirects: `https://<your relay>/oauth/callback`.
- `node scripts/register-commands.mjs` registers the slash commands (asks for the bot token).
- Optional: `WEBHOOK_URL` secret = a Discord *forum* webhook that also gets everything (the original mode).
- Optional: `ADMIN_KEY` secret for `/admin/block`, `/admin/filter` (see `src/index.js`).

Building the apps: fork this repo, add `RELAY_URL` and `APP_KEY` as repository secrets
(Settings → Secrets and variables → Actions), then push a tag like `v1.0.0`. GitHub builds the
Mac and Windows downloads and attaches them to a release (`.github/workflows/release.yml`).
To build yourself: put `{"relay_url": "...", "app_key": "..."}` in `client/chatrelay/defaults.json`, then
run `client/build_mac.sh` on a Mac or `client/setup_windows.bat` on Windows.

## Developing

```bash
cd client && uv run --python 3.12 python -m unittest discover -s tests -t .   # app tests
cd client && uv run --python 3.12 --with pyobjc-framework-Quartz --with pyobjc-framework-Cocoa python run.py   # run from source (Mac)
cd relay && python3 test/test_relay.py        # relay tests (local, fake Discord)
cd relay && node test/test_link.mjs && node test/test_community.mjs
```

Not affiliated with Roblox Corporation or Discord.
