"""Shared HTTP transport for the source protocols that speak HTTP.

mail.tm and public Mailinator offer no POP3/IMAP, so both are pulled over HTTP
and appended to Gmail like any other source. This is written against
http.client rather than urllib.request for the same reason the IMAP/POP3 paths
subclass their stdlib classes: tls_fingerprint pinning and tls_server_name need
the socket after the handshake, which urllib does not hand back. Everything
else -- build_ssl_context(), check_pin() -- is shared with the other protocols.

Note this means HTTP(S)_PROXY environment variables are NOT honoured, matching
the IMAP/POP3 paths, which do not honour them either.
"""

import email.utils
import http.client
import json
import ssl
import time
import urllib.parse

from .log import LOG
from .tls import (FingerprintMismatch, _HTTPSConnectionSNI, build_ssl_context,
                  check_pin)

API_RATE_DELAY = 0.2         # default seconds between calls to one endpoint
API_MAX_RETRIES = 5          # 429 retries per request
API_MAX_BACKOFF = 60         # cap for a Retry-After we honour, in seconds
API_USER_AGENT = "emailfetcher/1.0"


class ApiError(Exception):
    """An HTTP API call failed."""


def split_api_url(url):
    """'https://api.mail.tm/v1/' -> ('api.mail.tm', 443, 'https', '/v1').

    The prefix is the path every request is appended to; a bare host is assumed
    to be https. Raises ValueError on anything unusable.
    """
    raw = (url or "").strip()
    if not raw:
        raise ValueError("api_url is empty")
    if "://" not in raw:
        raw = "https://" + raw
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme not in ("https", "http"):
        raise ValueError("api_url scheme must be http or https, not %r"
                         % parts.scheme)
    if not parts.hostname:
        raise ValueError("api_url %r has no host" % url)
    try:
        port = parts.port or (80 if parts.scheme == "http" else 443)
    except ValueError:
        raise ValueError("api_url %r has an invalid port" % url)
    return parts.hostname, port, parts.scheme, parts.path.rstrip("/")


def _api_detail(body):
    """Best-effort human-readable reason out of a mail.tm error response."""
    try:
        obj = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, AttributeError):
        return (body or b"").decode("utf-8", "replace").strip()[:200] or "(no body)"
    if isinstance(obj, dict):
        for key in ("detail", "message", "hydra:description", "title"):
            if obj.get(key):
                return str(obj[key])
    return str(obj)[:200]


class _HttpApiClient:
    """Shared HTTPS transport for the source protocols that speak HTTP.

    Connection reuse, TLS (including pinning), request pacing, 429 retries
    honouring Retry-After, and JSON decoding. Subclasses supply authentication
    and the endpoints.
    """

    error = ApiError

    def __init__(self, acct, rate_delay=API_RATE_DELAY):
        self.acct = acct
        self.host = acct["host"]
        self.port = acct["port"]
        self.scheme = acct.get("scheme", "https")
        self.prefix = acct.get("prefix", "")
        self.rate_delay = acct.get("rate_delay", rate_delay)
        self._conn = None
        self._next_call = 0.0

    def _auth_headers(self, auth):
        """Headers that authenticate a request; {} when none are needed."""
        return {}

    # ---- transport -------------------------------------------------------
    def _connect(self):
        if self._conn is not None:
            return self._conn
        if self.scheme == "http":
            LOG.warning("[%s] api_url is plain http; credentials and mail are "
                        "sent unencrypted.", self.acct["email"])
            conn = http.client.HTTPConnection(self.host, self.port)
            conn.connect()
        else:
            ctx = build_ssl_context(self.acct)
            sni = self.acct.get("tls_server_name")
            if sni and sni != self.host:
                conn = _HTTPSConnectionSNI(self.host, self.port, context=ctx,
                                           server_name=sni)
            else:
                conn = http.client.HTTPSConnection(self.host, self.port, context=ctx)
            conn.connect()
            check_pin(conn, self.acct)   # no-op unless tls_fingerprint is set
        self._conn = conn
        return conn

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass
            self._conn = None

    def _throttle(self):
        if self.rate_delay <= 0:
            return
        wait = self._next_call - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._next_call = time.monotonic() + self.rate_delay

    @staticmethod
    def _retry_after(headers, attempt):
        """Seconds to wait after a 429: the server's Retry-After if it sent a
        usable one, else exponential backoff."""
        raw = headers.get("retry-after", "")
        if raw:
            try:
                return max(1.0, min(float(raw.strip()), API_MAX_BACKOFF))
            except ValueError:
                # HTTP-date form.
                when = email.utils.parsedate_to_datetime(raw.strip())
                if when is not None:
                    delta = when.timestamp() - time.time()
                    if delta > 0:
                        return min(delta, API_MAX_BACKOFF)
        return min(2.0 ** attempt, API_MAX_BACKOFF)

    def _request(self, method, path, body=None, auth=True,
                 accept="application/json", content_type="application/json"):
        """One API call. Returns (status, headers-lowercased, body bytes).

        Retries 429 (honouring Retry-After) and reconnects once if a pooled
        connection was dropped between calls. Certificate problems are never
        retried -- they propagate so the caller can report them properly.
        """
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": accept, "User-Agent": API_USER_AGENT,
                   "Connection": "keep-alive"}
        if payload is not None:
            headers["Content-Type"] = content_type
        headers.update(self._auth_headers(auth))

        reconnected = False
        for attempt in range(API_MAX_RETRIES + 1):
            self._throttle()
            try:
                conn = self._connect()
                conn.request(method, self.prefix + path, body=payload,
                             headers=headers)
                resp = conn.getresponse()
                status = resp.status
                hdrs = {k.lower(): v for k, v in resp.getheaders()}
                data = resp.read()          # always drain, keeps the socket usable
            except (FingerprintMismatch, ssl.SSLCertVerificationError):
                self.close()
                raise
            except (http.client.HTTPException, OSError) as exc:
                self.close()
                if reconnected:
                    raise self.error("%s %s failed: %s" % (method, path, exc))
                # A keep-alive socket idle since the last account can be closed
                # server-side; one silent reconnect covers that.
                reconnected = True
                LOG.debug("[%s] %s %s: %s -- reconnecting once.",
                          self.acct["email"], method, path, exc)
                continue

            if status == 429 and attempt < API_MAX_RETRIES:
                delay = self._retry_after(hdrs, attempt)
                LOG.warning("[%s] rate-limited by %s (429); retrying in %.1fs "
                            "(attempt %d/%d).", self.acct["email"], self.host,
                            delay, attempt + 1, API_MAX_RETRIES)
                time.sleep(delay)
                continue
            return status, hdrs, data

        raise self.error("%s %s still rate-limited after %d retries"
                         % (method, path, API_MAX_RETRIES))

    def _json(self, method, path, expect, **kw):
        status, hdrs, data = self._request(method, path, **kw)
        if status not in expect:
            raise self.error("%s %s -> HTTP %d: %s"
                             % (method, path, status, _api_detail(data)))
        if status == 204 or not data:
            return None, hdrs
        try:
            return json.loads(data.decode("utf-8", "replace")), hdrs
        except ValueError as exc:
            raise self.error("%s %s returned invalid JSON: %s" % (method, path, exc))

    @staticmethod
    def _members(obj):
        """Collection responses are a bare list with Accept: application/json,
        but a Hydra envelope if the server decides otherwise. Accept both."""
        if isinstance(obj, list):
            return obj
        if isinstance(obj, dict):
            for key in ("hydra:member", "member"):
                if isinstance(obj.get(key), list):
                    return obj[key]
        return []
