# Jeeb Tool Relay

Puts what players type in Roblox chat into Discord, with each player's **RP name**, Roblox username
and avatar. Every Roblox server gets its own private Discord thread, and players can open **lobbies**
(4-character codes) to talk across servers. Works in any Roblox game; the game doesn't need to support it.

*Unofficial: not made by, endorsed by or affiliated with Roblox. For players 13 and older.
What the relay keeps and how to remove it: **[privacy](https://roblox-chat-relay.roblox-chat-relay.workers.dev/privacy)**.*

```
your Roblox chat ─► Jeeb Tool Relay app ─► relay (Cloudflare) ─► private threads in each Discord community
```

## Download

**[Get the latest version](https://github.com/jeeb7/jeeb-tool-relay/releases/latest)** (free):

| | File |
|---|---|
| Windows 10/11 | `JeebToolRelay-windows.zip` |
| Mac with Apple chip (M1 or later) | `JeebToolRelay-mac-apple-silicon.zip` |
| Mac with Intel chip | `JeebToolRelay-mac-intel.zip` |

### First open on Windows
1. Right-click the zip, choose **Extract All**, open the folder and run **Jeeb Tool Relay.exe**.
2. If Windows says *"Windows protected your PC"*: click **More info**, then **Run anyway**.
   (The app isn't paid-signed, and it reads the keyboard, so Windows is cautious.)

### First open on Mac
1. Double-click the zip, drag **Jeeb Tool Relay** into **Applications**, and open it.
2. If macOS says it *"can't be opened"*: open **System Settings → Privacy & Security**, scroll down
   and click **Open Anyway**.
3. When asked, allow **Input Monitoring** (System Settings → Privacy & Security → Input Monitoring),
   then quit and reopen the app. After each update you may need to switch it off and on again there.

## For players

1. Open the app and type your **RP name**. You must be 13 or older (Discord's own age limit).
2. Click **Link Discord** and log in with Discord in your browser (once).
3. In the Discord server you play with, type **/checkin**. For 24 hours, each Roblox server you join
   gets its own private thread there. (**/checkout** ends it early.)
4. Play Roblox. Press `/` to chat, type, press Enter. Your message appears in your Roblox server's
   thread. In your other Discord servers it only appears if a thread for that Roblox server is already
   there (someone checked in there started it), so you never fill a server with threads nobody needs.
5. **New lobby** gives you a code to share; friends type it in **Join**. Your messages then also go to
   the lobby's thread. **Leave** removes you from it.
6. **Pause** stops everything instantly.
7. **Name colour:** pick one of Discord's 8 text colours, or **Default** (the colour Roblox itself gives
   your username). Your name shows in that colour in the app, the overlay and Discord (Discord posts the
   message as one coloured line; its phone app shows it without colour). Default keeps normal Discord messages.
8. **Picture:** **Set picture…** uploads your own picture (PNG, JPEG, GIF or WebP; the app crops it
   square and shrinks it to 128×128 first). **Use Roblox picture** goes back to your Roblox headshot.
   Discord shows the change on your next message.
9. **Chat tabs:** above the chat list, pick **All**, **Server** or one of your lobbies to see just that
   chat. A number shows how many new messages a tab you aren't looking at got.

What the app reads: only your own keystrokes, only while Roblox is the front window, only from `/` to Enter.
It reads your Roblox user and server ID from Roblox's own log files. It never touches the game itself.

## For Discord server owners

1. **[Add Jeeb Tool Relay to your server](https://roblox-chat-relay.roblox-chat-relay.workers.dev/invite)**.
2. In your server type **/setup** (needs *Manage Server*). The bot makes a `#roblox-chat` channel, or use
   `/setup channel:` to pick one.
3. Tell your members to download the app and click **Link Discord**. That's it.

Other commands: **/status**, **/remove** (stop posting here), **/filter**, and for players **/checkin**,
**/checkout**, **/link** and **/unlink**.
Each Roblox server and lobby gets a **private thread**: members only see the threads for the
servers and lobbies they're in. Moderators with *Manage Threads* see all of them.
A Roblox server's thread is deleted by itself once nobody with the app has been in that server for
about half an hour. Lobby threads stay.

## Overlay (optional, off by default)

**What it is:** a separate see-through window from the Jeeb Tool Relay app that floats above Roblox, like a
sticky note on your screen. It shows a chat panel where Roblox's own chat sits, and Roblox-style bubbles
(picture, name, message) at the bottom-right for new messages from your server and lobbies. It never
touches, reads or changes Roblox: it only asks your computer where the Roblox window is and whether
it's in front. It never takes your mouse clicks or typing. It's off until you click **Show overlay**.

**Using it:**
1. **Hide Roblox's own chat.** Click the chat (speech-bubble) icon in Roblox's top bar. Our panel then
   takes that spot. Pressing `/` still opens Roblox's chat box so you can type; our panel hides itself
   while you type so you can see the box, and comes back after Enter or Esc. Clicking Roblox's chat bar
   under the panel also hides it; clicking anywhere else in the game brings it back. (Only messages
   started with `/` are relayed, see Limits.)
2. **Moving the panel.** If it doesn't line up with Roblox's chat in a game, click **Adjust panel**.
   The panel gets a yellow outline over Roblox; use the arrow, Wider/Narrower and Taller/Shorter
   buttons, then **Done**. Do this with Roblox in a window, not fullscreen; the position is stored
   relative to the window size, so it carries over to fullscreen.
3. **Tabs:** the panel has the same All / Server / Lobby tabs as the app, at its top. Click one to switch
   (the click still goes through to Roblox, but it isn't on Roblox's chat bar so it doesn't open the chat
   box). Names are in each player's chat colour. The panel's dark background fades out after about
   10 seconds without new messages; the text stays.
4. **Bubbles** fade after about 15 seconds, like Roblox's own (at most 3 at a time by default). Each carries a blue "Jeeb Tool Relay" tag so it's clear
   they come from this app, not from Roblox. Links in messages show as `[link]`, and a name that
   pretends to be Roblox, a moderator or "System" is replaced by the sender's real Roblox username. Untick **Bubbles** or **Chat panel** to turn either off.
5. **When it's visible:** only while Roblox is the window in front. It disappears when you switch apps
   or minimise Roblox.
6. **Fullscreen:** on Windows, Roblox's normal fullscreen (F11 / the in-game setting) should work; if
   the overlay doesn't show, use windowed or maximised. On a Mac, fullscreen isn't tested yet; if the
   overlay doesn't appear, use a maximised window. (Adjust panel works while Roblox is fullscreen on a
   Mac: the outline is drawn where Roblox's window was last seen.)
7. **Roblox messages under the panel:** the panel can cover Roblox's own messages, including moderation
   or system notices. Untick **Chat panel** whenever you need to read Roblox's chat.
8. **No hotkey yet:** toggle it from the app window.
9. **Streaming:** the overlay is a real window on your screen, so it shows up if you stream or
   screen-share your whole display, including other players' lobby messages, names and pictures.
   Click **Hide overlay** (or untick Chat panel and Bubbles) before you stream.

**Staying safe:**
- Don't post or advertise the app, its Discord, or lobby codes inside Roblox games or Roblox chat.
  Roblox's rules ban sending people off-platform. Keep to Roblox's chat rules in the relay too.
- The honest line: it's a separate see-through window on top of Roblox, similar to Discord's newer
  overlay. It doesn't inject into, read from or change Roblox, which is what Roblox's anti-cheat
  targets. Roblox hasn't said anything about overlay windows either way, so we can't guarantee
  anything. It is not "Roblox-approved" or "ban-proof".
- If a Roblox update ever shows a warning about third-party software while the overlay is on, turn
  the overlay off and report it.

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

Overlay code: `client/chatrelay/overlay_core.py` (all decisions, unit-tested), `overlay_mac.py` (NSPanel),
`overlay_win.py` (Tk + user32), `avatars.py` (headshots, Roblox hosts and the relay's own host only, PNG only,
memory only), `profile.py` (name colour, picture crop/resize with Pillow).
Manual checks before a release (can't be automated):
- Mac: with Roblox windowed and in front, the panel and bubbles appear and follow moves/resizes;
  switching apps or minimising hides them; the keys debug log still says "roblox key" with the overlay
  up; `/` hides the panel and Enter brings it back; clicking Roblox's chat bar under the panel hides
  it and clicking the game brings it back; fullscreen Space and a second display (untested).
- Windows: windowed and F11 fullscreen at 100% and 150% scaling; clicks pass through; nothing in
  Alt+Tab or the taskbar; Roblox stays the foreground window (key capture still counts keys); the
  Roblox window class is `WINDOWSCLIENT`. With overlay_enabled saved, start the app and Alt+Tab to
  Roblox within a second: the overlay must wait ("starts when this window is in front") and Roblox
  must keep focus. At 150% scaling, a click on Roblox's chat bar under the panel hides the panel.

Not affiliated with Roblox Corporation or Discord.
