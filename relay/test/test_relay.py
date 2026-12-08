#!/usr/bin/env python3
"""Local end-to-end tests for the relay. Never touches Cloudflare or Discord.

    cd relay && python3 test/test_relay.py            # or: npm run test:local

What it does:
  * starts a fake Discord webhook server (in this process) on 127.0.0.1:$FAKE_PORT (default 8797)
  * writes a throwaway wrangler config in $WORK_DIR (main = this repo's src/index.js). Because the config
    lives outside relay/, wrangler does NOT load relay/.dev.vars, so the real webhook is never used.
  * applies schema.sql (twice, to prove it is re-runnable) to a local D1 in $PERSIST_DIR
  * runs `wrangler dev --local --test-scheduled` on $RELAY_PORT (default 8789) with
    WEBHOOK_URL=fake, APP_KEY=testkey, ADMIN_KEY=<24 chars>, FILTER_WORDS=zonk,blarg, NEW_THREAD_MAX=20,
    ROBLOX_LOOKUPS=off (no Roblox API calls; test users are also seeded into profiles)
  * runs test/filter_unit.mjs (filter speed and matching, in node)
  * runs every check, restarting the relay a few times (missing tables, ADMIN_KEY unset / too short /
    equal to APP_KEY)
  * kills both servers on exit.

Env: PERSIST_DIR, WORK_DIR (default: fresh temp dirs), RELAY_PORT, FAKE_PORT.
Exit code 0 = all passed.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

RELAY_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELAY_PORT = int(os.environ.get("RELAY_PORT", "8789"))
FAKE_PORT = int(os.environ.get("FAKE_PORT", "8797"))
PERSIST = os.environ.get("PERSIST_DIR") or tempfile.mkdtemp(prefix="relay-d1-")
WORK = os.environ.get("WORK_DIR") or tempfile.mkdtemp(prefix="relay-work-")
os.makedirs(WORK, exist_ok=True)
CONFIG = os.path.join(WORK, "wrangler.toml")
R = f"http://127.0.0.1:{RELAY_PORT}"
WEBHOOK = f"http://127.0.0.1:{FAKE_PORT}/api/webhooks/1/x"
JOB = "c96ae9b1-1111-2222-3333-444455556666"
JOB2 = "d0d0d0d0-1111-2222-3333-444455556666"
fails = []
passes = 0

# ---------------------------------------------------------------- fake Discord

lock = threading.Lock()
fake = {"log": [], "queue": [], "next_id": 1000, "delay": 0}


class FakeDiscord(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, body, headers=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, str(v))
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        payload = json.loads(self.rfile.read(n) or b"{}")
        u = urlparse(self.path)
        if not u.path.startswith("/api/webhooks/1/x"):
            return self._send(404, {"code": 10015, "message": "Unknown Webhook"})
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        thread = q.get("thread_id") or ("new" if payload.get("thread_name") else None)
        with lock:
            forced = None
            for i, f in enumerate(fake["queue"]):
                if f.get("thread") in (None, thread):
                    forced = fake["queue"].pop(i)
                    break
            delay = fake["delay"]
            entry = {"t": time.time(), "query": q, "payload": payload, "thread": thread}
            fake["log"].append(entry)
        if delay:
            time.sleep(delay)
        if forced:
            entry["status"] = forced["status"]
            return self._send(forced["status"], forced.get("body", {}), forced.get("headers"))
        with lock:
            fake["next_id"] += 1
            mid = str(fake["next_id"])
            channel = "T" + mid if payload.get("thread_name") else q.get("thread_id", "FORUM")
        entry["status"] = 200
        self._send(200, {"id": mid, "channel_id": channel},
                   {"x-ratelimit-remaining": "4", "x-ratelimit-reset-after": "1"})


def ctl(reset=False, queue=(), delay=None):
    with lock:
        if reset:
            fake["log"].clear()
            fake["queue"].clear()
            fake["delay"] = 0
        fake["queue"].extend(queue)
        if delay is not None:
            fake["delay"] = delay


def log():
    with lock:
        return list(fake["log"])


# ---------------------------------------------------------------- servers

wrangler = None


def write_config():
    with open(os.path.join(RELAY_DIR, "wrangler.toml")) as f:
        src = f.read()
    main = os.path.join(RELAY_DIR, "src", "index.js")
    src = src.replace('main = "src/index.js"', f'main = "{main}"')
    assert main in src
    with open(CONFIG, "w") as f:
        f.write(src)


def wr(*args):
    return subprocess.run(["npx", "wrangler", *args, "--config", CONFIG], cwd=WORK,
                          capture_output=True, text=True)


def sql(q):
    out = wr("d1", "execute", "roblox-chat-relay", "--local", "--persist-to", PERSIST, "--json", "--command", q)
    try:
        return json.loads(out.stdout)[0]["results"]
    except Exception:
        raise RuntimeError(f"sql failed: {q}\n{out.stdout}\n{out.stderr}")


ADMIN = "test-admin-key-0123456789ab"


def start_relay(admin=ADMIN):
    global wrangler
    args = ["npx", "wrangler", "dev", "--local", "--port", str(RELAY_PORT), "--persist-to", PERSIST,
            "--config", CONFIG, "--test-scheduled",
            "--var", f"WEBHOOK_URL:{WEBHOOK}", "--var", "APP_KEY:testkey",
            "--var", "FILTER_WORDS:zonk,blarg", "--var", "ROBLOX_LOOKUPS:off", "--var", "NEW_THREAD_MAX:20"]
    if admin:
        args += ["--var", f"ADMIN_KEY:{admin}"]
    logf = open(os.path.join(WORK, "wrangler.log"), "a")
    wrangler = subprocess.Popen(args, cwd=WORK, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(120):
        try:
            if call("GET", R + "/health", key=None)[0] == 200:
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise RuntimeError("wrangler dev did not start; see " + os.path.join(WORK, "wrangler.log"))


def stop_relay():
    global wrangler
    if wrangler and wrangler.poll() is None:
        try:
            os.killpg(wrangler.pid, signal.SIGTERM)
            wrangler.wait(10)
        except Exception:
            try:
                os.killpg(wrangler.pid, signal.SIGKILL)
            except Exception:
                pass
    wrangler = None


# ---------------------------------------------------------------- helpers

def call(method, url, body=None, key="testkey", admin=None, ip=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("content-type", "application/json")
    if key:
        req.add_header("x-app-key", key)
    if admin:
        req.add_header("x-admin-key", admin)
    if ip:
        req.add_header("cf-connecting-ip", ip)
    t = time.time()
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            b = r.read()
            try:
                b = json.loads(b)
            except ValueError:
                b = b.decode(errors="replace")  # e.g. wrangler's /__scheduled reply
            return r.status, b, time.time() - t
    except urllib.error.HTTPError as e:
        b = e.read()
        try:
            b = json.loads(b or b"null")
        except ValueError:
            pass
        return e.code, b, time.time() - t


def adm(method, path, body=None, admin=ADMIN):
    s, b, _ = call(method, R + path, body, key=None, admin=admin)
    return s, b


def check(name, cond, info=""):
    global passes
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {info}"), flush=True)
    if cond:
        passes += 1
    else:
        fails.append(name)


def msg(user="111", text="hello", lobbies=(), scene=None, job=JOB, rp="Aria", place="", ip=None):
    b = {"userId": user, "rpName": rp, "jobId": job, "placeId": place, "universeId": "", "text": text,
         "lobbies": list(lobbies)}
    if scene is not None:
        b["scene"] = scene
    return call("POST", R + "/message", b, ip=ip)


def lobby(user="111", rp="Aria", ip=None):
    return call("POST", R + "/lobbies", {"userId": user, "rpName": rp}, ip=ip)


def reset_rate():
    sql("DELETE FROM rate")


def feed(job="", lobbies="", after=""):
    return call("GET", f"{R}/feed?jobId={job}&lobbies={lobbies}&after={after}")


def job_n(n):
    return f"{n:08x}-aaaa-bbbb-cccc-000000000000"


def seed_profiles():
    now = int(time.time() * 1000)
    rows = [("111", "Alice", "'https://img/a.png'"), ("222", "Bob", "'https://img/b.png'"),
            ("333", "Carl", "NULL"), ("444", "Dana", "NULL")]
    rows += [(str(5000 + i), f"Ip{i}", "NULL") for i in range(30)]
    vals = ",".join(f"('{u}','{n}',{a},{now})" for u, n, a in rows)
    sql("INSERT OR REPLACE INTO profiles (user_id, username, avatar_url, fetched_at) VALUES " + vals)


# ---------------------------------------------------------------- tests

def t_basics():
    print("\n== health / keys")
    s, b, _ = call("GET", R + "/health", key=None)
    check("/health ok without key", s == 200 and b == {"ok": True}, (s, b))
    s, b, _ = call("POST", R + "/message", {}, key="wrong")
    check("wrong app key -> 401", s == 401 and b == {"error": "bad app key"}, (s, b))
    s, b, _ = call("GET", R + "/nope")
    check("unknown route -> 404", s == 404, (s, b))


def t_regression():
    print("\n== regression: posting, scenes, truncation")
    s, b, _ = msg(text="first *waves*")
    check("first post creates thread", s == 200 and b == {"ok": True, "results": {"server": True}}, (s, b))
    L = log()
    check("thread creation has thread_name", L[-1]["payload"].get("thread_name", "").startswith("Roblox server · c96ae9b1"), L[-1])
    check("flags 4 + no mentions on message payload",
          L[-1]["payload"].get("flags") == 4 and L[-1]["payload"].get("allowed_mentions") == {"parse": []}, L[-1]["payload"])
    check("markdown kept", L[-1]["payload"]["content"] == "first *waves*", L[-1]["payload"])
    check("no join link without placeId", len(L) == 1, L)
    msg(text="second")
    check("second post goes to same thread", log()[-1]["query"].get("thread_id", "").startswith("T"), log()[-1])
    rows = sql("SELECT * FROM messages ORDER BY id")
    check("two messages stored", len(rows) == 2 and rows[0]["channel"] == f"server:{JOB}" and rows[0]["name"] == "Aria (Alice)"
          and rows[0]["avatar_url"] == "https://img/a.png" and rows[0]["scene"] is None, rows)

    msg(text="hi there", scene="  Tavern\u0007 ")
    check("scene prefix", log()[-1]["payload"]["content"] == "*[Tavern]* hi there", log()[-1]["payload"])
    msg(text="no scene", scene="")
    check("empty scene = no prefix", log()[-1]["payload"]["content"] == "no scene", log()[-1]["payload"])
    msg(text="emoji scene", scene="\U0001F37A" * 30)
    row = sql("SELECT scene FROM messages ORDER BY id DESC LIMIT 1")[0]
    check("scene cut to 24 code points", row["scene"] == "\U0001F37A" * 24, row)
    msg(text="md scene", scene="a*b]c")
    check("scene markdown escaped in Discord", log()[-1]["payload"]["content"] == "*[a\\*b\\]c]* md scene", log()[-1]["payload"]["content"])
    check("scene stored raw", sql("SELECT scene FROM messages ORDER BY id DESC LIMIT 1")[0]["scene"] == "a*b]c")
    msg(text="# user heading")
    check("user-typed leading # left alone (no filter hit)", log()[-1]["payload"]["content"] == "# user heading", log()[-1]["payload"])

    reset_rate()
    msg(text="\U0001F600" * 250, rp="\U0001F451" * 40)
    p = log()[-1]["payload"]
    check("text cut to 200 code points", p["content"] == "\U0001F600" * 200, len(p["content"]))
    check("rp name cut to 32 code points", p["username"] == "\U0001F451" * 32 + " (Alice)", p["username"])
    sql("UPDATE profiles SET username = '" + "\U0001F40D" * 70 + "' WHERE user_id='333'")
    msg(text="x", rp="R" * 20, user="333")
    p = log()[-1]["payload"]
    check("webhook name cut to 80 code points", len(p["username"]) == 80, p["username"])
    sql("UPDATE profiles SET username = 'Carl' WHERE user_id='333'")
    s, b, _ = msg(text="   ")
    check("empty text -> 400", s == 400 and b == {"error": "empty text"}, (s, b))
    s, b, _ = msg(job="nope")
    check("bad jobId -> 400", s == 400, (s, b))
    s, b, _ = msg(user="abc")
    check("bad userId -> 400", s == 400, (s, b))
    s, b, _ = msg(place="12x")
    check("bad placeId -> 400", s == 400, (s, b))
    s, b, _ = call("POST", R + "/message", raw=b"not json")
    check("bad json -> 400", s == 400 and b == {"error": "bad json"}, (s, b))


def t_lobbies():
    print("\n== regression: lobbies, closed lobbies, rate limits, Discord errors")
    reset_rate()
    s, b, _ = lobby()
    code = b.get("code")
    check("create lobby", s == 200 and code and set(b) == {"code"}, (s, b))
    p = log()[-1]["payload"]
    check("lobby announce as Jeeb Tool Relay, flags 4", p.get("flags") == 4 and p.get("username") == "Jeeb Tool Relay"
          and p.get("thread_name") == f"Lobby {code}", p)
    s, b, _ = lobby(user="222", rp="B")
    code2 = b.get("code")
    s, b, _ = call("GET", f"{R}/lobbies/{code}")
    check("lobby exists", b == {"exists": True}, b)
    s, b, _ = call("GET", f"{R}/lobbies/{code.lower()}")
    check("lobby lookup case-insensitive", b == {"exists": True}, b)
    s, b, _ = call("GET", f"{R}/lobbies/ZZZZ")
    check("unknown lobby exists:false", b == {"exists": False}, b)
    s, b, _ = msg(text="to lobby", lobbies=[code, "ZZZZ"], scene="Tavern")
    check("lobby post ok + unknown lobby reason", b["results"] == {"server": True, code: True, "ZZZZ": "no such lobby"}, b)
    check("lobby post has scene prefix", log()[-1]["payload"]["content"] == "*[Tavern]* to lobby", log()[-1]["payload"])
    rows = sql("SELECT channel FROM messages WHERE text='to lobby' ORDER BY id")
    check("one history row per channel", [r["channel"] for r in rows] == [f"server:{JOB}", f"lobby:{code}"], rows)

    reset_rate()
    for i in range(13):
        msg(text=f"spam{i}")
    s, b, _ = msg(text="near limit", lobbies=[code, code2])
    check("user limit: lobby over limit -> slow down, rest posted",
          s == 200 and b["results"] == {"server": True, code: True, code2: "slow down"}, (s, b))
    s, b, _ = msg(text="over")
    check("user limit: server over -> 429 whole message", s == 429 and b == {"error": "slow down"}, (s, b))
    s, b, _ = lobby()
    check("user limit applies to /lobbies too", s == 429 and b == {"error": "slow down"}, (s, b))
    reset_rate()

    ctl(queue=[{"status": 404, "body": {"code": 10015, "message": "Unknown Webhook"}}])
    s, b, _ = msg(text="bad hook")
    check("10015 -> reason, mapping kept", b["results"]["server"] == "discord 404 (10015)"
          and sql(f"SELECT thread_id FROM threads WHERE key='server:{JOB}'")[0]["thread_id"], b)
    check("failed post not stored", not sql("SELECT id FROM messages WHERE text='bad hook'"))

    old = sql(f"SELECT thread_id FROM threads WHERE key='server:{JOB}'")[0]["thread_id"]
    ctl(queue=[{"status": 404, "body": {"code": 10003, "message": "Unknown Channel"}, "thread": old}])
    s, b, _ = msg(text="after server thread deleted")
    new = sql(f"SELECT thread_id FROM threads WHERE key='server:{JOB}'")[0]["thread_id"]
    check("server 10003 -> new thread", b["results"]["server"] is True and new != old and new.startswith("T"), (b, old, new))

    lt = sql(f"SELECT thread_id FROM threads WHERE key='lobby:{code}'")[0]["thread_id"]
    ctl(queue=[{"status": 404, "body": {"code": 10003}, "thread": lt}])
    s, b, _ = msg(text="lobby gone", lobbies=[code])
    check("lobby 10003 -> lobby closed", b["results"][code] == "lobby closed", b)
    row = sql(f"SELECT thread_id FROM threads WHERE key='lobby:{code}'")
    check("lobby row kept as tombstone ''", row and row[0]["thread_id"] == "", row)
    s, b, _ = call("GET", f"{R}/lobbies/{code}")
    check("closed lobby exists:false", b == {"exists": False}, b)
    n = len(log())
    s, b, _ = msg(text="to closed", lobbies=[code])
    L = log()[n:]
    check("message to closed lobby -> lobby closed, only the server post reaches Discord",
          b["results"][code] == "lobby closed" and len(L) == 1 and L[0]["query"].get("thread_id") == new, (b, L))
    sql(f"INSERT OR IGNORE INTO threads (key, thread_id, claimed_at) VALUES ('lobby:{code}', NULL, 0)")
    check("tombstone blocks code reuse", sql(f"SELECT thread_id FROM threads WHERE key='lobby:{code}'")[0]["thread_id"] == "")

    reset_rate()
    st = new
    ctl(queue=[{"status": 429, "body": {"retry_after": 5, "global": False},
                "headers": {"retry-after": "5", "x-ratelimit-scope": "shared"}, "thread": st}])
    s, b, el = msg(text="shared-limited")
    check("shared 429 (5s) -> 'discord 429' fast", b["results"]["server"] == "discord 429" and el < 2, (b, el))
    s, b, el = msg(text="other server ok", job=JOB2)
    check("other thread not blocked by shared limit", b["results"]["server"] is True and el < 2, (b, el))
    time.sleep(5)
    ctl(queue=[{"status": 429, "body": {"retry_after": 4, "global": True},
                "headers": {"retry-after": "4", "x-ratelimit-scope": "user"}, "thread": st}])
    msg(text="user-limited")
    s, b, el = msg(text="other server blocked too", job=JOB2)
    check("user-scope 429 blocks whole webhook", b["results"]["server"] == "discord 429" and el < 2, (b, el))
    time.sleep(4.2)
    reset_rate()
    return code, code2


def t_feed(code, code2):
    print("\n== regression: /feed")
    sql("DELETE FROM messages; DELETE FROM sqlite_sequence WHERE name='messages'")
    for i in range(35):
        msg(text=f"s{i}", scene="Tavern" if i == 34 else None)
        if i % 10 == 9:
            reset_rate()
    reset_rate()
    msg(text="lobby only", job=JOB2, lobbies=[code2], user="222", rp="Bee")
    msg(text="other server", job=JOB2)
    s, b, _ = feed(job=JOB)
    ids = [m["id"] for m in b["messages"]]
    check("no after -> latest 30, oldest first", len(ids) == 30 and ids == sorted(ids)
          and b["messages"][-1]["text"] == "s34" and b["messages"][0]["text"] == "s5", ids)
    check("cursor = highest id", b["cursor"] == ids[-1], b["cursor"])
    m = b["messages"][-1]
    check("message shape unchanged", set(m) == {"id", "channel", "lobby", "scene", "userId", "name", "avatarUrl", "color", "text", "at"}
          and m["channel"] == "server" and m["lobby"] is None and m["scene"] == "Tavern" and m["userId"] == "111"
          and m["name"] == "Aria (Alice)" and m["avatarUrl"] == "https://img/a.png" and isinstance(m["at"], int), m)
    s, b, _ = feed(job=JOB.upper(), after=ids[-1])
    check("after = cursor -> empty, cursor echoed", b == {"messages": [], "cursor": ids[-1]}, b)
    s, b, _ = feed(job=JOB, after=ids[-3])
    check("after -> only newer", [m["text"] for m in b["messages"]] == ["s33", "s34"], b)
    s, b, _ = feed(job="", lobbies=f"{code2.lower()},ZZZZ,{code}")
    check("lobbies only (closed/unknown give nothing)",
          [(m["text"], m["channel"], m["lobby"]) for m in b["messages"]] == [("lobby only", "lobby", code2)], b)
    s, b, _ = feed(job=JOB2, lobbies=code2)
    check("server + lobby combined", [(m["text"], m["channel"]) for m in b["messages"]]
          == [("lobby only", "server"), ("lobby only", "lobby"), ("other server", "server")], b)
    s, b, _ = feed()
    check("nothing requested -> empty, cursor null", b == {"messages": [], "cursor": None}, b)
    s, b, _ = feed(job="nope")
    check("feed bad jobId -> 400", s == 400, (s, b))
    s, b, _ = feed(job=JOB, after="abc")
    check("feed bad after -> 400", s == 400, (s, b))
    s, b, _ = call("GET", f"{R}/feed?jobId={JOB}", key="wrong")
    check("feed needs key", s == 401)
    vals = ",".join(f"('server:{JOB}','111','n',NULL,NULL,'bulk{i}',{int(time.time()*1000)})" for i in range(150))
    sql(f"INSERT INTO messages (channel,user_id,name,avatar_url,scene,text,created_at) VALUES {vals}")
    s, b, _ = feed(job=JOB, after=0)
    check("max 100 per call", len(b["messages"]) == 100, len(b["messages"]))
    s, b2, _ = feed(job=JOB, after=b["cursor"])
    check("paging continues from cursor", len(b2["messages"]) == 85 and b2["messages"][0]["id"] > b["cursor"], len(b2["messages"]))


def t_join_link():
    print("\n== 1. join-this-server link")
    reset_rate()
    job = "ABCDEF12-3456-7890-ABCD-EF1234567890"
    n = len(log())
    s, b, _ = msg(text="hello new server", job=job, place="606849621")
    L = log()[n:]
    check("new thread with placeId: player post then relay post", s == 200 and b["results"]["server"] is True and len(L) == 2, (b, L))
    if len(L) == 2:
        tid = sql(f"SELECT thread_id FROM threads WHERE key='server:{job.lower()}'")[0]["thread_id"]
        first, link = L[0], L[1]
        url = f"https://www.roblox.com/games/start?placeId=606849621&gameInstanceId={job.lower()}"
        check("first post is the player's message (thread starter)",
              first["payload"]["content"] == "hello new server" and first["payload"].get("thread_name"), first)
        check("relay post goes into the new thread", link["query"].get("thread_id") == tid, (link, tid))
        check("join link content + URL format", link["payload"]["content"] == f"[Join this server]({url})", link["payload"])
        check("join link as 'Jeeb Tool Relay', embeds suppressed, no mentions",
              link["payload"].get("username") == "Jeeb Tool Relay" and link["payload"].get("flags") == 4
              and link["payload"].get("allowed_mentions") == {"parse": []} and "avatar_url" not in link["payload"], link["payload"])
        check("join link under 2000 chars", len(link["payload"]["content"]) < 2000)
    check("join link not stored in history", not sql("SELECT id FROM messages WHERE text LIKE '%Join this server%'"))
    n = len(log())
    msg(text="second in same server", job=job, place="606849621")
    check("no join link on later posts", len(log()) - n == 1, log()[n:])
    # A failing join-link post must not fail the message.
    job3 = job_n(3)
    n = len(log())
    # The creation call succeeds; the follow-up into the new thread (next id) gets a 500.
    with lock:
        fake["queue"].append({"status": 500, "body": {"message": "boom"}, "thread": "T%d" % (fake["next_id"] + 1)})
    s, b, _ = msg(text="link fails", job=job3, place="1")
    L = log()[n:]
    check("join link post failing does not fail the message",
          b["results"]["server"] is True and len(L) == 2 and L[1].get("status") == 500, (b, L))
    check("message stored even though link failed", bool(sql("SELECT id FROM messages WHERE text='link fails'")))
    with lock:
        fake["queue"].clear()

    n = len(log())
    s, b, _ = msg(text="place zero", job=job_n(4), place="0")
    check("placeId '0' -> no join link", b["results"]["server"] is True and len(log()) - n == 1, log()[n:])

    # Several first posts to a new server at once: the join link must come right after the thread starter.
    reset_rate()
    job5 = job_n(5)
    n = len(log())
    ctl(delay=0.7)
    out = []
    ths = [threading.Thread(target=lambda i=i: out.append(msg(user=str(5000 + i), text=f"race{i}", job=job5, place="77")))
           for i in range(5)]
    for t in ths:
        t.start()
        time.sleep(0.05)
    for t in ths:
        t.join()
    ctl(delay=0)
    L = log()[n:]
    kinds = ["start" if e["payload"].get("thread_name") else "link" if "Join this server" in e["payload"]["content"] else "msg"
             for e in L]
    check("concurrent first posts: all 5 sent, one thread", sorted(x[1]["results"]["server"] is True for x in out) == [True] * 5
          and kinds.count("start") == 1 and len(sql(f"SELECT key FROM threads WHERE key='server:{job5}'")) == 1, (out, kinds))
    check("join link is the 2nd post, before anyone else's", kinds[:2] == ["start", "link"] and kinds.count("link") == 1, kinds)
    reset_rate()


def t_filter():
    print("\n== 2a. word filter")
    reset_rate()
    s, b = adm("POST", "/admin/filter", {"add": ["Bad", "foo bar", "  ", 5, "x" * 41], "remove": []})
    check("admin add words (normalised, junk ignored)", s == 200 and b["words"] == ["bad", "foo bar"]
          and b["varWords"] == ["zonk", "blarg"], (s, b))
    s, b = adm("GET", "/admin/filter")
    check("GET /admin/filter", s == 200 and b == {"words": ["bad", "foo bar"], "varWords": ["zonk", "blarg"]}, b)

    msg(text="this is bad, BAAAD b@d badge abad Foo  Bar zonk!", rp="Bad Girl", scene="bad place")
    p = log()[-1]["payload"]
    check("text masked (whole word, case, repeats, leet, phrase, FILTER_WORDS var)",
          p["content"] == "*[### place]* this is ###, ##### ### badge abad ######## ####!", p["content"])
    check("rpName masked in webhook name", p["username"] == "### Girl (Alice)", p["username"])
    r = sql("SELECT name, scene, text FROM messages ORDER BY id DESC LIMIT 1")[0]
    check("history stores masked text/name/scene", r == {"name": "### Girl (Alice)", "scene": "### place",
          "text": "this is ###, ##### ### badge abad ######## ####!"}, r)
    s, b, _ = feed(job=JOB)
    check("/feed returns masked text", b["messages"][-1]["text"] == "this is ###, ##### ### badge abad ######## ####!", b["messages"][-1])

    msg(text="bad idea")
    p = log()[-1]["payload"]
    check("masked word at start can't become a Discord heading", p["content"] == "\\### idea", p["content"])
    check("history keeps plain '### idea'", sql("SELECT text FROM messages ORDER BY id DESC LIMIT 1")[0]["text"] == "### idea")
    msg(text="bad")
    check("whole-message mask still posts", log()[-1]["payload"]["content"] == "\\###", log()[-1]["payload"])

    s, b, _ = lobby(rp="blarg")
    p = log()[-1]["payload"]
    check("lobby announce rpName masked", s == 200 and "##### (Alice)" in p["content"] and "blarg" not in p["content"], p["content"])

    s, b = adm("POST", "/admin/filter", {"remove": ["BAD"]})
    check("admin remove word", s == 200 and b["words"] == ["foo bar"], b)
    msg(text="bad again")
    check("removed word no longer masked (cache cleared)", log()[-1]["payload"]["content"] == "bad again", log()[-1]["payload"])
    s, b = adm("POST", "/admin/filter", {"add": ["x"] * 0})
    check("empty filter change ok", s == 200, (s, b))
    s, b, _ = call("POST", R + "/admin/filter", raw=b"nope", key=None, admin=ADMIN)
    check("admin bad json -> 400", s == 400, (s, b))
    adm("POST", "/admin/filter", {"remove": ["foo bar"]})

    print("\n== filter fixes: numbers, invisible characters, markdown, speed")
    reset_rate()
    s, b = adm("POST", "/admin/filter", {"add": ["ass", "tit", "boob", "ez", "x", "bad", "illil", "killing", "lilli"]})
    check("filter words added", s == 200 and len(b["words"]) == 9, b)
    msg(text="I have 455 coins and 4555 gems, 717, 8008, 32")
    check("numbers not masked", log()[-1]["payload"]["content"] == "I have 455 coins and 4555 gems, 717, 8008, 32", log()[-1]["payload"])
    msg(text="as I said, 4ss")
    check("'as' kept, '4ss' masked", log()[-1]["payload"]["content"] == "as I said, ###", log()[-1]["payload"])
    msg(text="b\u200bad b\u00adad b||a||d \uff42\uff41\uff44 ok")
    check("zero-width, soft hyphen, spoiler, fullwidth masked",
          log()[-1]["payload"]["content"] == "\\#### #### ####### ### ok", log()[-1]["payload"])
    msg(text="**b**ad ok")
    check("bold split word masked", log()[-1]["payload"]["content"] == "**##### ok", log()[-1]["payload"])
    msg(text="-x hi")
    check("masking can't create '-#' subtext", log()[-1]["payload"]["content"] == "-\\# hi", log()[-1]["payload"])
    check("history keeps plain '-# hi'", sql("SELECT text FROM messages ORDER BY id DESC LIMIT 1")[0]["text"] == "-# hi")
    worst = 0
    for t in ("1" * 199 + "x", "k" + "1" * 199 + "x", "l1" * 100):
        s, b, el = msg(text=t, rp="1" * 31 + "x", scene="1" * 23 + "x")
        worst = max(worst, el)
        reset_rate()
    check(f"hostile 200-char text with 'illil'/'killing'/'lilli' filtered is fast ({worst:.2f}s, was 8.5s)",
          s == 200 and worst < 1.0, worst)
    adm("POST", "/admin/filter", {"remove": ["ass", "tit", "boob", "ez", "x", "bad", "illil", "killing", "lilli"]})

    print("\n== admin filter word count")
    now = int(time.time() * 1000)
    sql("INSERT INTO filter_words (word, created_at) VALUES " + ",".join(f"('w{i:03d}',{now})" for i in range(495)))
    s, b = adm("POST", "/admin/filter", {"add": [f"w{i:03d}" for i in range(10)]})
    check("re-adding 10 existing words at 495 is fine", s == 200 and len(b["words"]) == 495, (s, len(b.get("words", []))))
    s, b = adm("POST", "/admin/filter", {"add": [f"n{i}" for i in range(10)], "remove": [f"w{i:03d}" for i in range(10)]})
    check("swap 10 for 10 at 495 is fine", s == 200 and len(b["words"]) == 495 and "n0" in b["words"] and "w000" not in b["words"],
          (s, len(b.get("words", []))))
    s, b = adm("POST", "/admin/filter", {"add": ["n0", "n0", "N0 "] + [f"m{i}" for i in range(5)]})
    check("duplicates counted once: 495 + 5 new = 500 ok", s == 200 and len(b["words"]) == 500, (s, len(b.get("words", []))))
    s, b = adm("POST", "/admin/filter", {"add": ["one-too-many"]})
    check("501st word -> too many words", s == 400 and b == {"error": "too many words"}, (s, b))
    s, b = adm("POST", "/admin/filter", {"remove": [f"r{i}" for i in range(501)]})
    check("remove list over 500 -> too many words", s == 400 and b == {"error": "too many words"}, (s, b))
    sql("DELETE FROM filter_words")
    s, b = adm("POST", "/admin/filter", {"remove": ["n0"]})
    v = sql("SELECT value FROM settings WHERE key='filter_version'")
    check("filter changes bump settings.filter_version", s == 200 and b["words"] == [] and v and v[0]["value"], (b, v))


def t_blocked():
    print("\n== 2b/2c. blocked users + admin auth")
    reset_rate()
    s, b = adm("POST", "/admin/block", {"userId": "222", "reason": "spam\u0007 bot"})
    check("admin block", s == 200 and b == {"ok": True, "purged": 0}, (s, b))
    s, b = adm("POST", "/admin/block", {"userId": 444})
    check("admin block (numeric id, no reason)", s == 200, (s, b))
    s, b = adm("POST", "/admin/unblock", {"userId": "444"})
    msg(user="444", text="spam one")
    msg(user="444", text="spam two")
    s, b = adm("POST", "/admin/block", {"userId": "444", "purge": True})
    check("block with purge:true deletes their history", s == 200 and b == {"ok": True, "purged": 2}
          and not sql("SELECT id FROM messages WHERE user_id='444'"), (s, b))
    s, b, _ = feed(job=JOB)
    check("/feed no longer shows the blocked user's messages", all(m["userId"] != "444" for m in b["messages"]), b)
    s, b = adm("GET", "/admin/blocked")
    got = {x["userId"]: x["reason"] for x in b.get("blocked", [])}
    check("GET /admin/blocked lists both", s == 200 and got == {"222": "spam bot", "444": None}
          and all(isinstance(x["at"], int) for x in b["blocked"]), b)
    n = len(log())
    s, b, _ = msg(user="222", text="let me in")
    check("blocked user /message -> 403 blocked", s == 403 and b == {"error": "blocked"}, (s, b))
    s, b, _ = lobby(user="222")
    check("blocked user /lobbies -> 403 blocked", s == 403 and b == {"error": "blocked"}, (s, b))
    check("blocked user: nothing sent to Discord", len(log()) == n, log()[n:])
    check("blocked user: nothing stored", not sql("SELECT id FROM messages WHERE text='let me in'"))
    s, b, _ = msg(user="111", text="others fine")
    check("other users unaffected", s == 200 and b["ok"] is True, (s, b))
    s, b = adm("POST", "/admin/unblock", {"userId": "222"})
    check("admin unblock", s == 200 and b == {"ok": True, "removed": True}, (s, b))
    s, b = adm("POST", "/admin/unblock", {"userId": "222"})
    check("unblock again -> removed false", b == {"ok": True, "removed": False}, b)
    s, b, _ = msg(user="222", text="back again")
    check("unblocked user can post", s == 200 and b["ok"] is True, (s, b))
    adm("POST", "/admin/unblock", {"userId": "444"})
    s, b = adm("POST", "/admin/block", {"userId": "x1"})
    check("admin block bad userId -> 400", s == 400, (s, b))
    s, b = adm("GET", "/admin/blocked", admin="wrong")
    check("wrong admin key -> 401", s == 401, (s, b))
    s, b = adm("GET", "/admin/blocked", admin=None)
    check("missing admin key -> 401", s == 401, (s, b))
    s, b, _ = call("GET", R + "/admin/blocked")  # app key only
    check("app key does not open admin", s == 401, (s, b))
    s, b = adm("GET", "/admin/nope")
    check("unknown admin route -> 404", s == 404, (s, b))
    s, b = adm("POST", "/admin/blocked", {})
    check("wrong method on admin route -> 404", s == 404, (s, b))


def t_ip_limit():
    print("\n== 3a. per-IP rate limit")
    reset_rate()
    ok = 0
    # 20 different users x 3 posts = 60 posts from one IP; each user stays far under its own 15.
    for i in range(60):
        s, b, _ = msg(user=str(5000 + i % 20), text=f"ip{i}", ip="203.0.113.7")
        ok += s == 200
    check("60 posts from one IP (20 users) allowed", ok == 60, ok)
    s, b, _ = msg(user="5025", text="ip61", ip="203.0.113.7")
    check("61st post from same IP -> 429 slow down (fresh user)", s == 429 and b == {"error": "slow down"}, (s, b))
    s, b, _ = lobby(user="5026", ip="203.0.113.7")
    check("IP limit applies to /lobbies too", s == 429 and b == {"error": "slow down"}, (s, b))
    keys = [r["user_id"] for r in sql("SELECT user_id FROM rate WHERE user_id LIKE 'ip:%'")]
    check("IP counter stored under 'ip:<addr>'", keys == ["ip:203.0.113.7"], keys)
    s, b, _ = msg(user="5027", text="other ip", ip="198.51.100.9")
    check("a different IP is not affected", s == 200 and b["ok"] is True, (s, b))
    reset_rate()
    ok = 0
    for i in range(60):
        s, b, _ = msg(user=str(5000 + i % 20), text=f"v6-{i}", ip=f"2001:db8:aa:bb:{i:x}:{i * 7:x}::{i + 1:x}")
        ok += s == 200
    check("60 posts from 60 addresses in one IPv6 /64 allowed", ok == 60, ok)
    s, b, _ = msg(user="5025", text="v6 61", ip="2001:db8:aa:bb:ffff::1")
    check("61st post from another address in the same /64 -> 429", s == 429 and b == {"error": "slow down"}, (s, b))
    keys = [r["user_id"] for r in sql("SELECT user_id FROM rate WHERE user_id LIKE 'ip:%'")]
    check("one rate row for the whole /64", keys == ["ip:2001:db8:aa:bb::/64"], keys)
    s, b, _ = msg(user="5026", text="v6 other", ip="2001:db8:aa:bc::1")
    check("a different /64 is not affected", s == 200, (s, b))
    # lobby fan-out is charged to the IP too
    reset_rate()
    s, b, _ = lobby(user="5001", ip="203.0.113.8")
    code = b["code"]
    for i in range(58):
        msg(user=str(5002 + i % 20), text=f"f{i}", ip="203.0.113.8")
    s, b, _ = msg(user="5028", text="fan-out", lobbies=[code], ip="203.0.113.8")  # IP at 60 after server post
    check("lobby post over IP limit -> 'slow down' for that lobby only",
          s == 200 and b["results"] == {"server": True, code: "slow down"}, (s, b))
    reset_rate()


def t_thread_cap():
    print("\n== 3b. global cap on new threads")
    reset_rate()
    ok = 0
    for i in range(15):
        s, b, _ = msg(user=str(5000 + i), text=f"new{i}", job=job_n(100 + i), ip=f"10.0.0.{i}")
        ok += b.get("results", {}).get("server") is True
    for i in range(5):
        s, b, _ = lobby(user=str(5015 + i), ip=f"10.0.1.{i}")
        ok += s == 200
    check("20 new threads (15 servers + 5 lobbies) allowed", ok == 20, ok)
    n = len(log())
    job = job_n(200)
    s, b, _ = msg(user="5021", text="one too many", job=job, ip="10.0.2.1", place="1")
    check("21st new server thread -> 'too many new threads'",
          s == 200 and b == {"ok": False, "results": {"server": "too many new threads"}}, (s, b))
    check("no Discord call when capped", len(log()) == n, log()[n:])
    check("claim row released when capped", not sql(f"SELECT key FROM threads WHERE key='server:{job}'"))
    check("capped message not stored", not sql("SELECT id FROM messages WHERE text='one too many'"))
    s, b, _ = lobby(user="5022", ip="10.0.2.2")
    check("new lobby when capped -> 429 too many new threads", s == 429 and b == {"error": "too many new threads"}, (s, b))
    s, b, _ = msg(user="5023", text="existing thread fine", job=job_n(100), ip="10.0.2.3")
    check("posting to existing threads still works", b["results"]["server"] is True, b)
    sql("DELETE FROM rate WHERE user_id='global:new-threads'")
    s, b, _ = msg(user="5021", text="after window", job=job, ip="10.0.2.1")
    check("after the window resets, new threads work again", b["results"]["server"] is True, b)

    print("\n== 3c. per-user / per-IP share of new threads")
    reset_rate()
    res = [msg(user="111", text=f"hop{i}", job=job_n(300 + i), ip="10.9.0.1")[1]["results"]["server"] for i in range(5)]
    check("one user: 4 new servers ok, 5th -> too many new threads", res == [True] * 4 + ["too many new threads"], res)
    s, b, _ = lobby(user="111", ip="10.9.0.1")
    check("... and their new lobby -> 429 too many new threads", s == 429 and b == {"error": "too many new threads"}, (s, b))
    g = sql("SELECT count FROM rate WHERE user_id='global:new-threads'")
    check("refused attempts don't use up the global cap", g and g[0]["count"] == 4, g)
    s, b, _ = msg(user="111", text="old server fine", job=job_n(300), ip="10.9.0.1")
    check("that user can still post to existing threads", b["results"]["server"] is True, b)
    s, b, _ = msg(user="222", text="others fine", job=job_n(320), ip="10.9.0.2")
    check("other users still get new threads", b["results"]["server"] is True, b)
    reset_rate()
    res = [msg(user=str(5000 + i), text=f"ipnt{i}", job=job_n(400 + i), ip="10.9.1.1")[1]["results"]["server"] for i in range(9)]
    check("one IP, 9 user ids: 8 new threads ok, 9th refused", res == [True] * 8 + ["too many new threads"], res)
    keys = sorted(r["user_id"] for r in sql("SELECT user_id FROM rate WHERE user_id LIKE 'nt:%'"))
    check("share counters stored as nt:<user> / nt:ip:<addr>", "nt:5000" in keys and "nt:ip:10.9.1.1" in keys, keys)
    reset_rate()


def t_missing_tables():
    print("\n== live-deploy safety: new tables missing")
    reset_rate()
    sql("DROP TABLE blocked_users; DROP TABLE filter_words; DROP TABLE settings")
    stop_relay()  # fresh instance, so the filter cache is empty and the missing tables are actually read
    start_relay()
    s, b, _ = msg(text="tables missing zonk")
    check("posting works before schema is applied (var words still masked)",
          s == 200 and b["ok"] is True and log()[-1]["payload"]["content"] == "tables missing ####", (s, b, log()[-1]["payload"]))
    s, b, _ = lobby()
    check("lobby creation works before schema is applied", s == 200 and "code" in b, (s, b))
    out = wr("d1", "execute", "roblox-chat-relay", "--local", "--persist-to", PERSIST, "--file",
             os.path.join(RELAY_DIR, "schema.sql"))
    check("schema.sql re-applied cleanly", out.returncode == 0, out.stderr[-500:])
    s, b = adm("GET", "/admin/filter")
    check("admin works after re-apply", s == 200 and b["words"] == [], b)


def t_filter_version():
    print("\n== filter cache: words are only re-read when the version changes")
    reset_rate()
    adm("POST", "/admin/filter", {"add": ["glorp"]})
    msg(text="glorp warmup")  # this instance now has the current version cached
    sql(f"INSERT INTO filter_words (word, created_at) VALUES ('sneaky', {int(time.time() * 1000)})")  # no version bump
    time.sleep(61)
    msg(text="sneaky glorp")
    check("after 60s with the same version, words are not re-read", log()[-1]["payload"]["content"] == "sneaky #####",
          log()[-1]["payload"])
    sql("UPDATE settings SET value = 'bumped' WHERE key = 'filter_version'")
    time.sleep(61)
    msg(text="sneaky glorp")
    check("a new version is picked up within 60s", log()[-1]["payload"]["content"] == "\\###### #####", log()[-1]["payload"])
    adm("POST", "/admin/filter", {"remove": ["glorp", "sneaky"]})


def t_rows_written():
    print("\n== rate table index")
    # Local D1 doesn't report rows_written, so this only checks the index (which doubled writes) is gone.
    idx = sql("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='rate' AND sql IS NOT NULL")
    check("no extra index on rate (rate_window_start dropped)", not idx, idx)


def t_admin_key_guard():
    print("\n== ADMIN_KEY equal to APP_KEY, or too short")
    for k, label in (("testkey", "equal to APP_KEY"), ("short-key-15chr", "15 characters")):
        stop_relay()
        start_relay(admin=k)
        before = open(os.path.join(WORK, "wrangler.log")).read().count("ADMIN_KEY ignored")
        s, b = adm("GET", "/admin/blocked", admin=k)
        check(f"ADMIN_KEY {label} -> admin 404", s == 404 and b == {"error": "not found"}, (s, b))
        for _ in range(20):  # wrangler writes the worker's console.error a moment later
            after = open(os.path.join(WORK, "wrangler.log")).read().count("ADMIN_KEY ignored")
            if after > before:
                break
            time.sleep(0.25)
        check(f"ADMIN_KEY {label} -> error logged", after > before, (before, after))
    stop_relay()
    start_relay(admin="x" * 16)
    s, b = adm("GET", "/admin/blocked", admin="x" * 16)
    check("ADMIN_KEY of 16 characters works", s == 200, (s, b))


def t_scheduled():
    print("\n== 4. scheduled cleanup")
    now = int(time.time() * 1000)
    h = 3600 * 1000
    sql("DELETE FROM messages")
    sql(f"INSERT INTO messages (channel,user_id,name,avatar_url,scene,text,created_at) VALUES "
        f"('server:{JOB}','1','n',NULL,NULL,'old',{now - 25 * h}),('server:{JOB}','1','n',NULL,NULL,'fresh',{now - 23 * h})")
    sql(f"DELETE FROM rate; INSERT INTO rate VALUES ('old-user',{now - 2 * h},3),('ip:1.2.3.4',{now - 61 * 60_000},1),"
        f"('fresh-user',{now - 59 * 60_000},1),('global:new-threads',{now - 5 * 60_000},4)")
    sql(f"INSERT OR REPLACE INTO profiles VALUES ('999','Old',NULL,{now - 31 * 24 * h}),('998','Recent',NULL,{now - 29 * 24 * h})")
    s, b, _ = call("GET", R + "/__scheduled?cron=17+*+*+*+*", key=None)
    check("/__scheduled runs", s == 200, (s, b))
    time.sleep(1.5)  # handler runs in waitUntil
    texts = [r["text"] for r in sql("SELECT text FROM messages ORDER BY id")]
    check("messages older than 24h pruned, newer kept", texts == ["fresh"], texts)
    rate = sorted(r["user_id"] for r in sql("SELECT user_id FROM rate"))
    check("rate rows older than 1h pruned", rate == ["fresh-user", "global:new-threads"], rate)
    prof = sorted(r["user_id"] for r in sql("SELECT user_id FROM profiles WHERE user_id IN ('998','999','111')"))
    check("profiles not fetched in 30 days pruned", prof == ["111", "998"], prof)
    wl = open(os.path.join(WORK, "wrangler.log")).read()
    check("cleanup logged its counts", '"messages":1' in wl and '"rate":2' in wl and '"profiles":1' in wl, wl[-400:])

    # opportunistic pruning still there as fallback
    reset_rate()
    sql(f"INSERT INTO messages (channel,user_id,name,avatar_url,scene,text,created_at) VALUES ('server:{JOB}','1','old',NULL,NULL,'old',{now - 25 * h})")
    # storeMessage prunes with probability 1/50 per insert: 400 tries leave a <0.1% chance of a false FAIL.
    for i in range(400):
        msg(text=f"p{i}")
        if i % 12 == 11:
            reset_rate()
        if i % 25 == 24 and not sql("SELECT id FROM messages WHERE text='old'"):
            break
    check(f"opportunistic prune still works (within {i + 1} inserts)", not sql("SELECT id FROM messages WHERE text='old'"))
    reset_rate()


def t_no_admin():
    print("\n== 2c. ADMIN_KEY unset")
    for m, p in (("GET", "/admin/blocked"), ("GET", "/admin/filter"), ("POST", "/admin/block")):
        s, b, _ = call(m, R + p, {} if m == "POST" else None, key="testkey", admin=ADMIN)
        check(f"{m} {p} -> 404 without ADMIN_KEY", s == 404, (s, b))
    s, b, _ = msg(text="still posting")
    check("normal posting unaffected", s == 200 and b["ok"] is True, (s, b))


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeDiscord)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"fake Discord on {FAKE_PORT}; D1 in {PERSIST}; work dir {WORK}")
    unit = subprocess.run(["node", os.path.join(RELAY_DIR, "test", "filter_unit.mjs")], capture_output=True, text=True)
    print(unit.stdout)
    check("filter_unit.mjs passes", unit.returncode == 0, unit.stdout[-500:] + unit.stderr[-500:])
    try:
        write_config()
        for i in range(2):
            out = wr("d1", "execute", "roblox-chat-relay", "--local", "--persist-to", PERSIST, "--file",
                     os.path.join(RELAY_DIR, "schema.sql"))
            check(f"schema.sql applies (run {i + 1})", out.returncode == 0, out.stderr[-500:])
        sql("DELETE FROM threads; DELETE FROM messages; DELETE FROM rate; DELETE FROM blocked_users; DELETE FROM filter_words;"
            " DELETE FROM settings")
        seed_profiles()
        start_relay()
        ctl(reset=True)
        t_basics()
        t_regression()
        code, code2 = t_lobbies()
        t_feed(code, code2)
        t_join_link()
        t_filter()
        t_blocked()
        t_ip_limit()
        t_thread_cap()
        t_filter_version()
        t_rows_written()
        t_scheduled()
        t_missing_tables()
        t_admin_key_guard()
        stop_relay()
        start_relay(admin=None)
        t_no_admin()
    finally:
        stop_relay()
        srv.shutdown()
    print(f"\n{passes} passed, {len(fails)} failed")
    if fails:
        print("FAILED:", fails)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
