// GET /privacy: what the relay keeps, for how long, and how to remove it.
// Keep this in step with schema.sql and the *_TTL_MS / *_KEEP_MS constants whenever they change.

const UPDATED = "8 December 2026";

const BODY = `
<h1>Jeeb Tool Relay: privacy</h1>
<p class="muted">Last updated ${UPDATED}. Jeeb Tool Relay is a free, unofficial tool. It is not made by, endorsed by or
affiliated with Roblox or Discord. It is for people aged 13 and over, the same age limit as Discord.</p>

<h2>The short version</h2>
<ul>
  <li>The app sends only what <b>you</b> type into Roblox chat (from <kbd>/</kbd> to <kbd>Enter</kbd>), only while Roblox is
    the window in front. It never reads anything else you type, and never reads or changes the Roblox game.</li>
  <li>Your messages go to private Discord threads in the servers you use the tool with, and are kept on the relay for
    <b>24 hours</b> so other players' apps can show them.</li>
  <li>No ads, no analytics, no tracking, and nothing is sold or shared beyond what's listed here.</li>
</ul>

<h2>What the relay keeps</h2>
<table>
  <tr><th>What</th><th>Why</th><th>How long</th></tr>
  <tr><td>Your chat messages: the text, your RP name, Roblox user ID, username, picture link, and which Roblox server
    or lobby it was sent in</td><td>So other players in the same server or lobby see them in the app and overlay</td>
    <td>Deleted after 24 hours</td></tr>
  <tr><td>Your Roblox username and picture link (looked up from Roblox's public profile)</td>
    <td>To show your name and picture</td><td>Refreshed daily; deleted after 30 days unused</td></tr>
  <tr><td>Which Roblox server you're in right now</td><td>To add you to that server's thread and remove threads nobody is in</td>
    <td>Until you leave, or 30 minutes after you're last seen</td></tr>
  <tr><td>Your name colour and custom picture, if you set them</td><td>To show them in the app, overlay and Discord</td>
    <td>Until you change them back in the app</td></tr>
  <tr><td>Lobby codes (not linked to who made them)</td><td>So friends can join</td><td>Kept so the same code is never reused</td></tr>
  <tr><td>Your IP address, in short-lived counters</td><td>To stop spam and abuse</td><td>Deleted after 1 hour</td></tr>
</table>

<h2>If you link Discord</h2>
<table>
  <tr><th>What</th><th>Why</th><th>How long</th></tr>
  <tr><td>Your Discord user ID and display name, linked to your Roblox user ID</td><td>To post your chat to your Discord servers and add
    you to the right threads</td><td>Until you unlink</td></tr>
  <tr><td>A Discord login token that only lets us see your user ID, name and which servers you're in (the
    <code>identify</code> and <code>guilds</code> permissions; never your messages, email or password)</td>
    <td>To keep your list of servers up to date (checked at most every 6 hours)</td><td>Until you unlink</td></tr>
  <tr><td>Which of your servers use the bot, and your <code>/checkin</code></td><td>To decide where your chat goes</td>
    <td>Until you unlink; a check-in ends after 24 hours</td></tr>
</table>
<p>Messages posted <b>in Discord</b> are kept by Discord, not by us. A Roblox server's thread is deleted
automatically once nobody with the app is in that server. Lobby threads stay until the Discord server's moderators delete them.</p>

<h2>Who else handles your data</h2>
<ul>
  <li><b>Cloudflare</b> runs the relay and its database (and sees the usual request details, such as your IP address).</li>
  <li><b>Discord</b> receives the messages and stores them in its threads.</li>
  <li><b>Roblox</b>: the relay asks Roblox's public website for your username and picture. Nothing is sent to Roblox.</li>
</ul>

<h2>Removing your data</h2>
<ul>
  <li><b>Stop sending:</b> press <b>Pause</b> in the app, or close it.</li>
  <li><b>Unlink Discord:</b> type <code>/unlink</code> in any server with the bot. This deletes your Discord link, login token,
    server list and check-in straight away.</li>
  <li><b>Colour and picture:</b> pick <b>Default</b> and <b>Use Roblox picture</b> in the app.</li>
  <li><b>Messages</b> delete themselves after 24 hours.</li>
  <li><b>Anything else</b>, or questions: open an issue at
    <a href="https://github.com/jeeb7/jeeb-tool-relay/issues">github.com/jeeb7/jeeb-tool-relay/issues</a>. Don't post
    private details there; we'll ask for what we need to confirm it's you.</li>
</ul>

<h2>Moderation</h2>
<p>Slurs are hidden automatically, and each Discord server can add its own words with <code>/filter</code>.
This filter is not Roblox's chat filter. Players who abuse the tool can be blocked from the relay, which also removes their recent
messages and custom picture.</p>
`;

export function privacyPage() {
  return new Response(
    `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Privacy · Jeeb Tool Relay</title>
<style>
body{font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif;max-width:760px;margin:6vh auto;padding:0 20px;color:#1f2328;background:#fff}
h1{font-size:26px;margin-bottom:6px}h2{font-size:19px;margin-top:30px}
.muted{color:#59636e}table{border-collapse:collapse;width:100%;font-size:15px}
th,td{border:1px solid #d1d9e0;padding:8px 10px;text-align:left;vertical-align:top}th{background:#f6f8fa}
code,kbd{font:14px ui-monospace,Menlo,Consolas,monospace;background:#f6f8fa;padding:1px 5px;border-radius:4px}
a{color:#0969da}
@media (prefers-color-scheme:dark){body{background:#0d1117;color:#e6edf3}.muted{color:#9198a1}
th,td{border-color:#3d444d}th,code,kbd{background:#151b23}a{color:#4493f8}}
</style></head><body>${BODY}</body></html>`,
    {
      headers: {
        "content-type": "text/html; charset=utf-8",
        "cache-control": "public, max-age=3600",
        "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'",
        "x-content-type-options": "nosniff",
      },
    },
  );
}
