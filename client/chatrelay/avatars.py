"""Roblox headshot pictures for the overlay's chat bubbles.

Only https URLs on Roblox's own hosts (and the relay's own host, which serves the custom pictures
players upload) are ever fetched (the URL comes from feed data, so it is not
trusted blindly), redirects are checked the same way, bodies are capped at 512 KiB and must be PNG.
Pictures are kept in memory only. Anything that fails just means the bubble shows initials.
"""

import collections
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .net import ssl_context

MAX_BYTES = 512 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
TIMEOUT = 8
USER_AGENT = "RobloxChatRelay/1.0"
_HOSTS = ("rbxcdn.com", "roblox.com")


def relay_host(relay_url):
    """The relay's host name, for extra_hosts (custom pictures are served from there)."""
    try:
        p = urllib.parse.urlsplit(relay_url or "")
    except ValueError:
        return None
    host = (p.hostname or "").lower().rstrip(".")
    return host if p.scheme.lower() == "https" and host else None


def safe_avatar_url(url, extra_hosts=()):
    """True only for https://<rbxcdn.com or roblox.com, or a subdomain, or exactly one of
    extra_hosts>/... with no login part or odd port."""
    if not isinstance(url, str) or not url or len(url) > 2000:
        return False
    try:
        p = urllib.parse.urlsplit(url)
        port = p.port
    except ValueError:
        return False
    if p.scheme.lower() != "https" or p.username is not None or p.password is not None or "@" in p.netloc:
        return False
    if port is not None and port != 443:
        return False
    host = (p.hostname or "").lower().rstrip(".")
    if host in {str(h).lower().rstrip(".") for h in extra_hosts or () if h}:
        return True
    return any(host == h or host.endswith("." + h) for h in _HOSTS)


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only if it also points at a safe avatar URL."""

    def __init__(self, extra_hosts=()):
        super().__init__()
        self.extra_hosts = tuple(extra_hosts or ())

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_avatar_url(newurl, self.extra_hosts):
            raise urllib.error.HTTPError(newurl, code, "redirect to an unexpected host", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_opener(extra_hosts=()):
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl_context()), _SafeRedirects(extra_hosts))


class AvatarCache:
    def __init__(self, deliver, opener=None, max_entries=200, retry_after=300, clock=time.monotonic, extra_hosts=()):
        self.deliver = deliver  # called on the worker thread with (url, png_bytes)
        self.extra_hosts = tuple(h for h in extra_hosts or () if h)
        self._opener = opener
        self.max_entries = max_entries
        self.retry_after = retry_after
        self.clock = clock
        self._lock = threading.Lock()
        self._cache = collections.OrderedDict()  # url -> png bytes, least recently used first
        self._bad = {}  # url -> clock time after which it may be tried again
        self._pending = set()
        self._queue = queue.Queue()
        self._thread = None

    def get(self, url):
        """The picture's bytes if we have them; otherwise None, and a download is queued."""
        if not safe_avatar_url(url, self.extra_hosts):
            return None
        with self._lock:
            data = self._cache.get(url)
            if data is not None:
                self._cache.move_to_end(url)
                return data
            retry_at = self._bad.get(url)
            if retry_at is not None:
                if self.clock() < retry_at:
                    return None
                del self._bad[url]
            if url in self._pending:
                return None
            self._pending.add(url)
            if self._thread is None:
                self._thread = threading.Thread(target=self._worker, name="avatar-fetch", daemon=True)
                self._thread.start()
        self._queue.put(url)
        return None

    def join(self):
        """Waits until every queued download has finished (tests)."""
        self._queue.join()

    def _worker(self):
        while True:
            url = self._queue.get()
            try:
                data = self._fetch(url)
            except Exception:
                data = None
            try:
                with self._lock:
                    self._pending.discard(url)
                    if data is None:
                        self._bad[url] = self.clock() + self.retry_after
                        if len(self._bad) > 1000:
                            self._bad.clear()
                    else:
                        self._cache[url] = data
                        self._cache.move_to_end(url)
                        while len(self._cache) > self.max_entries:
                            self._cache.popitem(last=False)
                if data is not None:
                    try:
                        self.deliver(url, data)
                    except Exception:
                        pass
            finally:
                self._queue.task_done()

    def _fetch(self, url):
        if self._opener is None:
            self._opener = default_opener(self.extra_hosts)
        req = urllib.request.Request(url, headers={"user-agent": USER_AGENT})
        with self._opener.open(req, timeout=TIMEOUT) as resp:
            final = getattr(resp, "geturl", lambda: url)()
            if final and not safe_avatar_url(final, self.extra_hosts):
                return None
            data = resp.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES or not data.startswith(PNG_SIGNATURE):
            return None
        return bytes(data)
