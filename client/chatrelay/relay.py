"""Talks to the relay (the Cloudflare Worker)."""

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

from .net import ssl_context

TIMEOUT = 15


class RelayError(Exception):
    pass


class RelayClient:
    def __init__(self, base_url, app_key):
        self.base_url = base_url.rstrip("/")
        self.app_key = app_key

    def _call(self, method, path, body=None):
        if not self.base_url:
            raise RelayError("No relay address set")
        try:
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(
                self.base_url + path,
                data=data,
                method=method,
                headers={
                    "content-type": "application/json",
                    "x-app-key": self.app_key,
                    "user-agent": "RobloxChatRelay/1.0",
                },
            )
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=ssl_context()) as r:
                reply = json.loads(r.read() or b"{}")
            if not isinstance(reply, dict):
                raise RelayError("Unexpected reply from relay")
            return reply
        except RelayError:
            raise
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error", "")
            except (ValueError, OSError, AttributeError, http.client.HTTPException):
                msg = ""
            raise RelayError(f"{e.code} {msg}".strip()) from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
            raise RelayError(f"Can't reach relay ({e})") from None
        except ValueError as e:  # bad address, or a reply that isn't JSON
            raise RelayError(f"Bad relay address or reply ({e})") from None

    def send_message(self, *, user_id, rp_name, job_id, place_id, universe_id, text, lobbies, scene=""):
        return self._call(
            "POST",
            "/message",
            {
                "userId": user_id,
                "rpName": rp_name,
                "jobId": job_id,
                "placeId": place_id,
                "universeId": universe_id,
                "text": text,
                "lobbies": lobbies,
                "scene": scene or "",
            },
        )

    def create_lobby(self, *, user_id, rp_name):
        return self._call("POST", "/lobbies", {"userId": user_id, "rpName": rp_name})["code"]

    def lobby_exists(self, code):
        return bool(self._call("GET", "/lobbies/" + urllib.parse.quote(str(code), safe="")).get("exists"))


    def link_start(self, *, user_id):
        """Starts linking. Returns (code, seconds valid, login url or None).
        The url opens "Log in with Discord"; the code is for typing /link <code> in Discord instead."""
        reply = self._call("POST", "/link/start", {"userId": user_id})
        code = reply.get("code")
        if not isinstance(code, str):
            raise RelayError("Unexpected reply from relay")
        url = reply.get("url")
        return code, int(reply.get("expiresIn") or 600), url if isinstance(url, str) and url.startswith("https://") else None

    def link_status(self, *, user_id):
        """(linked, discord name or None, [community names])."""
        reply = self._call("GET", "/link/status?" + urllib.parse.urlencode({"userId": user_id}))
        communities = reply.get("communities")
        if not isinstance(communities, list):
            communities = []
        return bool(reply.get("linked")), reply.get("discordName"), [str(c) for c in communities][:20]

    def presence(self, *, user_id, job_id, place_id, universe_id, lobbies):
        """Tells the relay where the player is, so the bot adds them to those Discord threads."""
        return self._call(
            "POST",
            "/presence",
            {
                "userId": user_id,
                "jobId": job_id or "",
                "placeId": place_id or "",
                "universeId": universe_id or "",
                "lobbies": list(lobbies or []),
            },
        )

    def feed(self, *, job_id, lobbies, after=None):
        """Recent messages in this server's thread and the given lobbies, oldest first."""
        query = urllib.parse.urlencode(
            {
                "jobId": job_id or "",
                "lobbies": ",".join(lobbies or []),
                "after": "" if after is None else str(after),
            }
        )
        reply = self._call("GET", "/feed?" + query)
        messages = reply.get("messages")
        if not isinstance(messages, list):
            raise RelayError("Unexpected reply from relay")
        reply["messages"] = [m for m in messages if isinstance(m, dict)]
        return reply
