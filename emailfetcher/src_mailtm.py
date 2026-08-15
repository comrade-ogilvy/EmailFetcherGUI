"""COMPONENT 4 of 5 -- pull from a mail.tm disposable mailbox.

mail.tm offers no POP3/IMAP, only an HTTPS JSON API, so messages are pulled over
HTTP and appended to Gmail like any other source. Dedup is by message id, kept
as a list and pruned to what is still in the mailbox -- the same shape as the
POP3 state.

Two things differ from a real mailbox, and both can lose mail: there is no
password recovery, and the service purges idle mailboxes and retires domains.
See the README before relying on one.
"""

import json
import urllib.parse

from .cfgutil import cfg_bool, cfg_float, cfg_str
from .dest_gmail import append_message, resolve_target
from .httpapi import ApiError, _api_detail, _HttpApiClient, split_api_url
from .log import LOG

MAILTM_API = "https://api.mail.tm"
MAILTM_RATE_DELAY = 0.2
MAILTM_PAGE_CAP = 100        # safety net: stop paging /messages after N pages

PROTOCOL = "mailtm"
TITLE = "mail.tm"
CONFIG_FIELDS = ["api_url", "auto_create", "mark_source_seen",
                 "delete_after_fetch", "rate_delay"]

# Rows the account editor shows, in order: (label, config key, widget).
# widget is one of "entry" | "secret" | "port".
FORM_ROWS = [
    ("Address", "email", "entry"),
    ("Password", "app_password", "secret"),
    ("API URL", "api_url", "entry"),
]
FORM_CHECKS = [
    ("delete_after_fetch", "Delete from mail.tm after import", False),
    ("mark_source_seen",
     "Mark read in the mail.tm mailbox after import (ignored when deleting)",
     False),
    ("auto_create",
     "Create the mailbox if it no longer exists (comes back empty)", False),
]
FORM_NOTES = [("mail.tm has no password recovery - keep what is saved here.",
               "info")]
# Buttons the account editor offers for this protocol: (label, action name).
# The GUI knows how to run the action; what it is called is decided here.
FORM_ACTIONS = [("Create new mailbox...", "new_mailbox")]
FORM_DEFAULTS = {"api_url": MAILTM_API}
REQUIRED = ("username", "email", "app_password", "host")
HOST_KEY = "api_url"


class MailTMError(ApiError):
    """A mail.tm API call failed."""


def parse_account(s, acct, section):
    """Fill in the mail.tm fields. Return False to skip the account."""
    acct["api_url"] = cfg_str(s, "api_url", MAILTM_API)
    # host/port are derived, not configured: they exist so the generic
    # "missing field" check and the TLS helpers work for every protocol.
    try:
        acct["host"], acct["port"], acct["scheme"], acct["prefix"] = \
            split_api_url(acct["api_url"])
    except ValueError as exc:
        LOG.error("[%s] %s -- skipping account.", section, exc)
        return False
    # mail.tm authenticates with the address itself; `username` is kept as an
    # override for the rare case where the label should differ.
    acct["username"] = acct["username"] or acct["email"]
    acct["auto_create"] = cfg_bool(s, "auto_create", False, section)
    acct["mark_source_seen"] = cfg_bool(s, "mark_source_seen", False, section)
    acct["delete_after_fetch"] = cfg_bool(s, "delete_after_fetch", False, section)
    acct["rate_delay"] = cfg_float(s, "rate_delay", MAILTM_RATE_DELAY, section)
    if acct["delete_imap_messages"]:
        LOG.warning("[%s] 'delete_imap_messages' has no meaning for a mail.tm "
                    "source; ignoring. Use 'delete_after_fetch' instead.",
                    section)
        acct["delete_imap_messages"] = False
    return True


def describe(acct):
    """What the account tables show in the 'host' column."""
    api = (acct.get("api_url") or "").strip()
    return "api.mail.tm" if not api or api == MAILTM_API else api


class MailTMClient(_HttpApiClient):
    """Minimal mail.tm API client: log in, list, download, mark read, delete."""

    error = MailTMError

    def __init__(self, acct):
        super().__init__(acct, MAILTM_RATE_DELAY)
        self.address = acct.get("username") or acct["email"]
        self.password = acct["app_password"]
        self.token = None
        self.account_id = None

    def _auth_headers(self, auth):
        if not auth:
            return {}
        if not self.token:
            raise MailTMError("internal: a token is needed but none was obtained")
        return {"Authorization": "Bearer " + self.token}

    # ---- API -------------------------------------------------------------
    def login(self, auto_create=False):
        status, _, data = self._request(
            "POST", "/token", {"address": self.address, "password": self.password},
            auth=False)

        if status == 401 and auto_create:
            LOG.info("[%s] no such mailbox at %s; creating it (auto_create=true).",
                     self.acct["email"], self.host)
            cstatus, _, cdata = self._request(
                "POST", "/accounts",
                {"address": self.address, "password": self.password}, auth=False)
            if cstatus not in (200, 201):
                raise MailTMError("could not create mailbox %s (HTTP %d): %s"
                                  % (self.address, cstatus, _api_detail(cdata)))
            status, _, data = self._request(
                "POST", "/token",
                {"address": self.address, "password": self.password}, auth=False)

        if status == 401:
            raise MailTMError(
                "login rejected for %s. Check the address and password. mail.tm "
                "deletes idle mailboxes and retires domains, so a mailbox that "
                "worked before may simply be gone -- set auto_create = true to "
                "recreate it (it will come back empty)." % self.address)
        if status not in (200, 201):
            raise MailTMError("login failed (HTTP %d): %s"
                              % (status, _api_detail(data)))

        try:
            obj = json.loads(data.decode("utf-8", "replace"))
            self.token = obj["token"]
        except (ValueError, KeyError, TypeError):
            raise MailTMError("login response carried no token: %s"
                              % _api_detail(data))
        self.account_id = obj.get("id")
        return self.token

    def me(self):
        obj, _ = self._json("GET", "/me", (200,))
        return obj or {}

    def messages(self):
        """Every message in the mailbox, newest first, de-duplicated by id."""
        out, ids, page = [], set(), 1
        while page <= MAILTM_PAGE_CAP:
            obj, _ = self._json("GET", "/messages?page=%d" % page, (200,))
            items = self._members(obj)
            if not items:
                break
            fresh = 0
            for m in items:
                mid = m.get("id")
                # A server that ignores ?page would otherwise loop forever.
                if mid and mid not in ids:
                    ids.add(mid)
                    out.append(m)
                    fresh += 1
            if not fresh:
                break
            page += 1
        else:
            LOG.warning("[%s] stopped paging /messages at %d pages; some older "
                        "mail may not have been seen this run.",
                        self.acct["email"], MAILTM_PAGE_CAP)
        return out

    def _download_path(self, msg):
        """Path for the raw-message download, or None if the URL is not ours."""
        url = (msg.get("downloadUrl") or "").strip()
        if not url:
            return None
        if "://" in url:
            parts = urllib.parse.urlsplit(url)
            if parts.hostname and parts.hostname != self.host:
                LOG.debug("[%s] ignoring off-host downloadUrl %r.",
                          self.acct["email"], url)
                return None
            return parts.path + (("?" + parts.query) if parts.query else "")
        if not url.startswith("/"):
            url = "/" + url
        # The prefix is prepended by _request(); strip it if the server included it.
        if self.prefix and url.startswith(self.prefix + "/"):
            url = url[len(self.prefix):]
        return url

    def raw(self, msg):
        """RFC822 bytes for one message.

        Prefers the download endpoint, which returns the original bytes as-is.
        Falls back to /sources/{id}, whose JSON body carries the source as text
        -- correct, but it has been through a decode/encode round trip.
        """
        mid = msg["id"]
        path = self._download_path(msg)
        if path:
            status, _, data = self._request("GET", path, accept="*/*")
            if status == 200 and data:
                return data
            LOG.debug("[%s] download of %s returned HTTP %d (%d bytes); "
                      "falling back to /sources.", self.acct["email"], mid,
                      status, len(data or b""))

        obj, _ = self._json("GET", "/sources/" + urllib.parse.quote(mid), (200,))
        src = (obj or {}).get("data")
        if not isinstance(src, str):
            raise MailTMError("/sources/%s carried no 'data' field" % mid)
        return src.encode("utf-8", "replace")

    def mark_seen(self, mid):
        # API Platform wants merge-patch; older deployments only accept JSON.
        status, _, data = self._request(
            "PATCH", "/messages/" + urllib.parse.quote(mid), {"seen": True},
            content_type="application/merge-patch+json")
        if status == 415:
            status, _, data = self._request(
                "PATCH", "/messages/" + urllib.parse.quote(mid), {"seen": True})
        if status not in (200, 204):
            raise MailTMError("could not mark %s seen (HTTP %d): %s"
                              % (mid, status, _api_detail(data)))

    def delete(self, mid):
        status, _, data = self._request(
            "DELETE", "/messages/" + urllib.parse.quote(mid))
        # 404 == already gone, which is the state we wanted anyway.
        if status not in (200, 204, 404):
            raise MailTMError("could not delete %s (HTTP %d): %s"
                              % (mid, status, _api_detail(data)))


def _anonymous_client(api_url, tls=None):
    """A client for the endpoints that need no token (/domains, /accounts)."""
    acct = {"email": "(new mailbox)", "username": "", "app_password": "",
            "api_url": api_url or MAILTM_API, "rate_delay": MAILTM_RATE_DELAY}
    acct["host"], acct["port"], acct["scheme"], acct["prefix"] = \
        split_api_url(acct["api_url"])
    acct.update(tls or {})
    return MailTMClient(acct)


def mailtm_domains(api_url=MAILTM_API, tls=None):
    """Active domains a new mailbox may be created on, most recent first.

    mail.tm retires domains regularly, so this must be asked at creation time
    rather than hard-coded anywhere.
    """
    client = _anonymous_client(api_url, tls)
    try:
        obj, _ = client._json("GET", "/domains", (200,), auth=False)
        return [d["domain"] for d in client._members(obj)
                if d.get("domain") and d.get("isActive", True)]
    finally:
        client.close()


def mailtm_create_mailbox(api_url=MAILTM_API, local_part=None, domain=None,
                          password=None, tls=None):
    """Create a disposable mailbox and return (address, password).

    Both parts are generated when not supplied. There is no recovery mechanism
    on mail.tm -- if the password is lost the mailbox is unreachable -- so the
    caller is responsible for storing what comes back.
    """
    import secrets
    import string

    if not domain:
        domains = mailtm_domains(api_url, tls)
        if not domains:
            raise MailTMError("%s offers no active domain to create a mailbox on."
                              % (api_url or MAILTM_API))
        domain = domains[0]

    alphabet = string.ascii_lowercase + string.digits
    if not local_part:
        # Leading letter: some validators reject an all-digit local part.
        local_part = secrets.choice(string.ascii_lowercase) + \
            "".join(secrets.choice(alphabet) for _ in range(11))
    address = "%s@%s" % (local_part.strip().lstrip("@"), domain)
    password = password or secrets.token_urlsafe(12)

    client = _anonymous_client(api_url, tls)
    try:
        status, _, data = client._request(
            "POST", "/accounts", {"address": address, "password": password},
            auth=False)
        if status not in (200, 201):
            raise MailTMError("could not create %s (HTTP %d): %s"
                              % (address, status, _api_detail(data)))
    finally:
        client.close()

    LOG.info("Created mail.tm mailbox %s", address)
    return address, password


def process_mailtm_account(acct, imap, labels, delim, opts, state, dry_run, seed):
    """Import a mail.tm mailbox.

    Dedup mirrors the POP3 path: remember the ids we have imported, prune that
    set to what is still in the mailbox so state stays bounded. mail.tm ids are
    opaque, so there is no cursor to advance -- an id is either known or new.
    """
    src = acct["email"]
    target = resolve_target(imap, src, labels, delim, opts, dry_run)

    seen = set(state.get(src, []) if isinstance(state.get(src), list) else [])

    client = MailTMClient(acct)
    fetched = 0
    try:
        client.login(auto_create=acct.get("auto_create", False))

        catalog = client.messages()
        current_ids = {m["id"] for m in catalog if m.get("id")}

        if seed:
            state[src] = sorted(current_ids)
            LOG.info("[%s] seeded %d mail.tm message id(s), no import.",
                     src, len(current_ids))
            return 0

        # The API lists newest first; import oldest first so the order in Gmail
        # matches the order they arrived.
        new = [m for m in catalog if m.get("id") and m["id"] not in seen]
        new.reverse()
        LOG.info("[%s] mail.tm: %d in mailbox, %d new -> label '%s'",
                 src, len(catalog), len(new), target)

        for m in new:
            mid = m["id"]
            try:
                raw = client.raw(m)
            except MailTMError as exc:
                LOG.error("[%s] could not download %s (%s); leaving it for the "
                          "next run.", src, mid, exc)
                continue

            if dry_run:
                LOG.debug("[%s] DRY-RUN would append id=%s (%d bytes) from %s",
                          src, mid, len(raw), (m.get("from") or {}).get("address", "?"))
            else:
                ok, resp = append_message(imap, target, raw,
                                          acct["mark_as_read"])
                if not ok:
                    LOG.error("[%s] APPEND failed for id=%s: %s", src, mid, resp)
                    continue

            seen.add(mid)
            fetched += 1

            # Source-side changes happen only after the message is safely in
            # Gmail, and never during a dry run.
            if dry_run:
                continue
            try:
                if acct.get("delete_after_fetch"):
                    client.delete(mid)
                    current_ids.discard(mid)
                elif acct.get("mark_source_seen"):
                    client.mark_seen(mid)
            except MailTMError as exc:
                # The import succeeded; failing to tidy up is not worth losing it.
                LOG.warning("[%s] imported %s but could not update it at the "
                            "source: %s", src, mid, exc)

        state[src] = sorted(seen & current_ids)
    finally:
        client.close()

    return fetched


process_account = process_mailtm_account
