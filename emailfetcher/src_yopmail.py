"""COMPONENT 6 -- pull from a yopmail.com disposable mailbox (metadata only).

yopmail publishes a per-mailbox RSS feed, and that feed is the only programmatic
interface the service offers. It carries the subject, the sender's name and
address, and the arrival time -- but NO MESSAGE BODY, and no feed parameter adds
one.

The body lives behind the webmail UI, which is deliberately protected: reaching
it needs a `yp` token that changes on every request plus a `yj` token that is
regenerated inside a session-bound copy of webmail.js, and those endpoints
answer 400 when replayed from a script. That is an anti-automation measure
rather than an oversight, so this component does not try to defeat it.

What lands in Gmail is therefore a STUB for every message: real From, Subject
and Date headers, so it sorts and threads correctly, and a body containing the
link to read the message on yopmail. Every one is marked X-Yopmail-Body: absent
so a stub can never be mistaken for a complete message.

If you need actual message text, read it through the link -- or use a source
that publishes bodies, such as mail.tm or public Mailinator.
"""

import email.utils
import re
import urllib.parse
import xml.etree.ElementTree as ET
from email.message import EmailMessage

from .cfgutil import cfg_bool, cfg_float, cfg_str
from .dest_gmail import append_message, resolve_target
from .httpapi import ApiError, _api_detail, _HttpApiClient, split_api_url
from .log import LOG

YOPMAIL_RSS = "https://yopmail.com/rss"
YOPMAIL_DOMAIN = "yopmail.com"
YOPMAIL_RATE_DELAY = 1.0

PROTOCOL = "yopmail"
TITLE = "yopmail (links only)"
CONFIG_FIELDS = ["rss_url", "login", "feed_token", "rate_delay"]

FORM_ROWS = [
    ("Address (label)", "email", "entry"),
    ("Login", "login", "entry"),
    ("Feed token (h=)", "feed_token", "secret"),
    ("RSS feed URL", "rss_url", "entry"),
]
FORM_CHECKS = []          # a yopmail inbox cannot be modified from here
FORM_NOTES = [
    ("The feed carries no message bodies, so Gmail gets a link to each message "
     "rather than its text. The token is per-mailbox: copy the h= value from "
     "that mailbox's own RSS URL.", "warn"),
]
FORM_DEFAULTS = {"rss_url": YOPMAIL_RSS}
REQUIRED = ("email", "host", "login", "feed_token")
HOST_KEY = "rss_url"

# "Comrade Ogilvy (comrogilvy@gmail.com)" -> name, address
_SENDER_RE = re.compile(r"^\s*(?P<name>.*?)\s*\(\s*(?P<addr>[^()\s]+@[^()\s]+)\s*\)\s*$")


class YopmailError(ApiError):
    """A yopmail request failed."""


def parse_account(s, acct, section):
    """Fill in the yopmail fields. Return False to skip the account."""
    acct["rss_url"] = cfg_str(s, "rss_url", YOPMAIL_RSS)
    try:
        acct["host"], acct["port"], acct["scheme"], _prefix = \
            split_api_url(acct["rss_url"])
    except ValueError as exc:
        LOG.error("[%s] %s -- skipping account.", section, exc)
        return False
    # The feed URL carries the whole path; requests are built from it directly.
    acct["prefix"] = ""
    acct["rss_path"] = urllib.parse.urlsplit(
        acct["rss_url"] if "://" in acct["rss_url"]
        else "https://" + acct["rss_url"]).path or "/"

    local, _, _dom = (acct["email"] or "").rpartition("@")
    acct["login"] = cfg_str(s, "login") or local or acct["email"]
    # The token is what authorises the feed; `app_password` is accepted as an
    # alias so an account written by hand either way still works.
    acct["feed_token"] = cfg_str(s, "feed_token") or acct["app_password"]
    acct["username"] = acct["username"] or acct["email"]
    acct["rate_delay"] = cfg_float(s, "rate_delay", YOPMAIL_RATE_DELAY, section)
    acct["delete_after_fetch"] = False   # nothing here can modify the mailbox
    if cfg_bool(s, "delete_after_fetch", False, section):
        LOG.warning("[%s] 'delete_after_fetch' is not possible for a yopmail "
                    "source (the feed is read-only); ignoring.", section)
    if acct["delete_imap_messages"]:
        LOG.warning("[%s] 'delete_imap_messages' has no meaning for a yopmail "
                    "source; ignoring.", section)
        acct["delete_imap_messages"] = False
    return True


def describe(acct):
    """What the account tables show in the 'host' column."""
    return "yopmail.com/%s" % (acct.get("login")
                               or (acct.get("email") or "").rpartition("@")[0]
                               or "?")


def _id_from_link(link):
    """The opaque message id yopmail puts in the item link, if present."""
    if not link:
        return ""
    values = urllib.parse.parse_qs(urllib.parse.urlsplit(link).query).get("id")
    return values[0] if values else ""


class YopmailClient(_HttpApiClient):
    """Reads one yopmail mailbox's RSS feed. Metadata only -- see the module
    docstring for why there is no way to fetch a body."""

    error = YopmailError

    def __init__(self, acct):
        super().__init__(acct, YOPMAIL_RATE_DELAY)
        self.login = acct["login"]
        self.token = acct["feed_token"]
        self.rss_path = acct["rss_path"]

    def items(self):
        """The mailbox's RSS entries, newest first."""
        query = urllib.parse.urlencode({"login": self.login, "h": self.token})
        sep = "&" if "?" in self.rss_path else "?"
        status, _, data = self._request(
            "GET", "%s%s%s" % (self.rss_path, sep, query), auth=False,
            accept="application/rss+xml, application/xml, text/xml")
        if status == 400:
            raise YopmailError(
                "the feed rejected login %r with that token (HTTP 400). The "
                "h= token is per-mailbox: copy it from that mailbox's own RSS "
                "URL." % self.login)
        if status != 200:
            raise YopmailError("RSS feed for %s -> HTTP %d: %s"
                               % (self.login, status, _api_detail(data)))

        try:
            root = ET.fromstring(data.decode("utf-8", "replace").strip())
        except ET.ParseError as exc:
            raise YopmailError("could not parse the RSS feed for %s: %s"
                               % (self.login, exc))

        out = []
        for node in root.findall("./channel/item"):
            def text_of(tag):
                el = node.find(tag)
                return (el.text or "").strip() if el is not None else ""

            link = text_of("link")
            desc = text_of("description")
            match = _SENDER_RE.match(desc)
            out.append({
                "subject": text_of("title"),
                "from_name": match.group("name") if match else (desc or ""),
                "from_addr": match.group("addr") if match else "",
                "date": text_of("pubDate"),
                "link": link,
                "msgid": _id_from_link(link),
            })
        return out


def build_stub(item, mailbox):
    """One RSS entry -> RFC822 bytes.

    The headers are the real ones from the feed, so the message sorts and
    threads properly in Gmail. The body is the link to read it on yopmail,
    which is all the feed makes available.
    """
    msg = EmailMessage()
    if item["from_addr"]:
        msg["From"] = email.utils.formataddr((item["from_name"],
                                              item["from_addr"]))
    else:
        msg["From"] = item["from_name"] or "unknown@yopmail.invalid"
    msg["To"] = mailbox
    msg["Subject"] = item["subject"] or "(no subject)"
    if item["date"]:
        msg["Date"] = item["date"]
    if item["msgid"]:
        # Derived from yopmail's own id, so re-importing cannot create a
        # message Gmail sees as new.
        msg["Message-ID"] = "<%s@yopmail.rss>" % re.sub(r"[^\w.-]", "",
                                                        item["msgid"])

    link = item["link"] or "(the feed carried no link)"
    msg.set_content(
        "Read this message on yopmail:\n\n"
        "    %s\n\n"
        "----\n"
        "Only the subject, sender and date could be imported: the yopmail RSS "
        "feed carries no message body, and the service offers no other way to "
        "read one programmatically.\n" % link)

    msg["X-Yopmail-Body"] = "absent (the RSS feed carries metadata only)"
    if item["msgid"]:
        msg["X-Yopmail-Id"] = item["msgid"]
    if item["link"]:
        msg["X-Yopmail-Link"] = item["link"]
    return msg.as_bytes()


def process_yopmail_account(acct, imap, labels, delim, opts, state, dry_run, seed):
    """Import a yopmail mailbox as link-only stubs.

    Dedup is by the message id in each RSS link, pruned to what the feed still
    lists -- the same shape as the POP3 and mail.tm state. yopmail expires mail
    after a few days, so that set stays small on its own.
    """
    src = acct["email"]
    target = resolve_target(imap, src, labels, delim, opts, dry_run)

    seen = set(state.get(src, []) if isinstance(state.get(src), list) else [])

    client = YopmailClient(acct)
    fetched = 0
    try:
        items = client.items()
        # An entry with no id cannot be deduplicated by one; fall back to its
        # link, which is unique per message.
        for item in items:
            item["key"] = item["msgid"] or item["link"]
        current_keys = {i["key"] for i in items if i["key"]}

        if seed:
            state[src] = sorted(current_keys)
            LOG.info("[%s] seeded %d yopmail message id(s), no import.",
                     src, len(current_keys))
            return 0

        # The feed is newest first; import oldest first so Gmail's order matches.
        new = [i for i in items if i["key"] and i["key"] not in seen]
        new.reverse()
        LOG.info("[%s] yopmail: %d in mailbox '%s', %d new -> label '%s' "
                 "(links only, no bodies)", src, len(items), client.login,
                 len(new), target)

        for item in new:
            raw = build_stub(item, src)
            if dry_run:
                LOG.debug("[%s] DRY-RUN would append %s (%d bytes) subject=%r",
                          src, item["key"], len(raw), item["subject"])
            else:
                ok, resp = append_message(imap, target, raw,
                                          acct["mark_as_read"])
                if not ok:
                    LOG.error("[%s] APPEND failed for %s: %s", src,
                              item["key"], resp)
                    continue
            seen.add(item["key"])
            fetched += 1

        state[src] = sorted(seen & current_keys)
    finally:
        client.close()

    return fetched


process_account = process_yopmail_account
