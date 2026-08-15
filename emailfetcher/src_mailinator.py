"""COMPONENT 5 of 5 -- pull from a PUBLIC Mailinator inbox.

Anything sent to <name>@mailinator.com lands in an inbox that exists as soon as
mail arrives. Messages are discovered through the per-inbox RSS feed, so no
account and no API token are involved -- and no privacy either: anyone who
guesses the name reads the same mail.

The feed carries no message bodies, so each one is fetched from fetch_public,
the same unauthenticated endpoint the Mailinator website uses. When that fails
the RSS entry alone is imported -- subject, sender, date and a link -- rather
than skipping the message.
"""

import email.utils
import urllib.parse

from .cfgutil import cfg_bool, cfg_float, cfg_str
from .dest_gmail import append_message, resolve_target
from .httpapi import ApiError, _api_detail, _HttpApiClient, split_api_url
from .log import LOG

MAILINATOR_RSS = "https://www.mailinator.com/v4/public/rss.jsp"
MAILINATOR_FETCH_PATH = "/fetch_public"
MAILINATOR_DOMAIN = "mailinator.com"
MAILINATOR_RATE_DELAY = 0.5

PROTOCOL = "mailinator"
TITLE = "Mailinator (public)"
CONFIG_FIELDS = ["rss_url", "inbox", "rate_delay"]

FORM_ROWS = [
    ("Address (label)", "email", "entry"),
    ("Inbox", "inbox", "entry"),
    ("RSS feed URL", "rss_url", "entry"),
]
FORM_CHECKS = []          # a public inbox cannot be modified: nothing to delete
FORM_NOTES = [("Leave Inbox blank to take it from the address. "
               "Public inboxes are readable by anyone.", "warn")]
FORM_DEFAULTS = {"rss_url": MAILINATOR_RSS}
REQUIRED = ("email", "host", "inbox")
HOST_KEY = "rss_url"


class MailinatorError(ApiError):
    """A Mailinator request failed."""


def parse_account(s, acct, section):
    """Fill in the Mailinator fields. Return False to skip the account."""
    acct["rss_url"] = cfg_str(s, "rss_url", MAILINATOR_RSS)
    try:
        acct["host"], acct["port"], acct["scheme"], _prefix = \
            split_api_url(acct["rss_url"])
    except ValueError as exc:
        LOG.error("[%s] %s -- skipping account.", section, exc)
        return False
    # The RSS URL carries the whole path; requests are built from it directly
    # rather than from a prefix plus endpoint.
    acct["prefix"] = ""
    acct["rss_path"] = urllib.parse.urlsplit(
        acct["rss_url"] if "://" in acct["rss_url"]
        else "https://" + acct["rss_url"]).path or "/"
    # A public inbox has no credentials at all: the local part of the address is
    # the inbox, and that is the whole configuration.
    local, _, _dom = (acct["email"] or "").rpartition("@")
    acct["inbox"] = cfg_str(s, "inbox") or local or acct["email"]
    acct["username"] = acct["username"] or acct["email"]
    acct["rate_delay"] = cfg_float(s, "rate_delay", MAILINATOR_RATE_DELAY,
                                   section)
    acct["delete_after_fetch"] = False   # public inboxes cannot be edited
    if cfg_bool(s, "delete_after_fetch", False, section):
        LOG.warning("[%s] 'delete_after_fetch' is not possible on a public "
                    "Mailinator inbox (there is nothing to authenticate with); "
                    "ignoring.", section)
    if acct["delete_imap_messages"]:
        LOG.warning("[%s] 'delete_imap_messages' has no meaning for a "
                    "Mailinator source; ignoring.", section)
        acct["delete_imap_messages"] = False
    return True


def describe(acct):
    # The inbox is what distinguishes one section from another; the feed URL is
    # the same for everybody.
    addr = acct.get("email") or ""
    inbox = (acct.get("inbox") or "").strip() or addr.rpartition("@")[0]
    return "mailinator.com public/%s" % (inbox or "?")


def _split_content_type(raw, default="text/plain"):
    """'text/html; charset="UTF-8"' -> ('text', 'html', 'utf-8')."""
    value = (raw or default).strip()
    ctype, _, params = value.partition(";")
    maintype, _, subtype = ctype.strip().lower().partition("/")
    charset = "utf-8"
    for param in params.split(";"):
        name, _, val = param.partition("=")
        if name.strip().lower() == "charset":
            charset = val.strip().strip('"\'').lower() or "utf-8"
    return (maintype or "text"), (subtype or "plain"), charset


def build_from_parts(obj, to_address, note):
    """Assemble an RFC822 message from Mailinator's parsed representation.

    Mailinator exposes no original source on its public endpoints, only the
    headers and the decoded parts, so the message has to be reassembled. The
    server's own headers are kept, but the body is re-encoded, which means the
    result is not the delivered bytes and any DKIM signature no longer verifies
    against it. `note` is recorded in an X-EmailFetcher header so that is
    traceable later rather than mysterious.
    """
    from email.message import EmailMessage

    msg = EmailMessage()
    text_parts, other_parts = [], []
    for part in (obj.get("parts") or []):
        if not isinstance(part, dict):
            continue
        maintype, subtype, charset = _split_content_type(
            (part.get("headers") or {}).get("content-type"))
        body = part.get("body")
        if maintype == "text" and isinstance(body, str):
            text_parts.append((subtype, charset, body))
        else:
            other_parts.append("%s/%s" % (maintype, subtype))

    if not text_parts:
        msg.set_content("[EmailFetcher] This message had no text part to rebuild "
                        "from. Open it on Mailinator if the content matters.\n")
    else:
        subtype, charset, body = text_parts[0]
        msg.set_content(body, subtype=subtype, charset=charset)
        for subtype, charset, body in text_parts[1:]:
            msg.add_alternative(body, subtype=subtype, charset=charset)

    # Content-* headers describe the body just re-encoded above, so the
    # originals must not be copied over the top of it.
    skip = {"content-type", "content-transfer-encoding", "content-disposition",
            "content-length", "mime-version"}
    for key, value in (obj.get("headers") or {}).items():
        if key.lower() in skip or not isinstance(value, str):
            continue
        try:
            msg[key] = value
        except (ValueError, TypeError):     # a header the stdlib will not accept
            continue

    if not msg.get("From"):
        msg["From"] = obj.get("origfrom") or obj.get("fromfull") or "unknown"
    if not msg.get("To"):
        msg["To"] = to_address
    if not msg.get("Subject") and obj.get("subject"):
        msg["Subject"] = obj["subject"]
    if not msg.get("Date") and obj.get("time"):
        try:
            msg["Date"] = email.utils.formatdate(int(obj["time"]) / 1000.0,
                                                 localtime=False)
        except (TypeError, ValueError):
            pass

    if other_parts:
        note += "; non-text part(s) omitted: " + ", ".join(sorted(set(other_parts)))
    msg["X-EmailFetcher-Rebuilt"] = note
    return msg.as_bytes()


def build_stub(item, to_address, reason):
    """A message carrying only what the RSS feed itself provides.

    Used when the body could not be fetched. Everything the feed knows -- the
    subject, who it is from, when it arrived -- plus a link to read it on
    Mailinator, so the mail is never silently skipped.
    """
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["From"] = item.get("author") or "Mailinator <noreply@mailinator.com>"
    msg["To"] = to_address
    msg["Subject"] = item.get("subject") or "(no subject)"
    if item.get("date"):
        msg["Date"] = item["date"]
    body = []
    if item.get("description"):
        body.append(item["description"])
    if item.get("link"):
        body.append("Open on Mailinator:\n%s" % item["link"])
    body.append("[EmailFetcher] Only the RSS entry could be imported: %s" % reason)
    msg.set_content("\n\n".join(body) + "\n")
    msg["X-EmailFetcher-Rebuilt"] = "RSS entry only (%s)" % reason
    return msg.as_bytes()


class MailinatorPublicClient(_HttpApiClient):
    """Reads a PUBLIC Mailinator inbox. No account and no token involved.

    Discovery is the per-inbox RSS feed, which lists what is currently in the
    inbox but carries no message bodies. The body comes from fetch_public, the
    same unauthenticated endpoint the Mailinator website itself uses; when that
    fails the RSS entry alone is imported so nothing is silently dropped.
    """

    error = MailinatorError

    def __init__(self, acct):
        super().__init__(acct, MAILINATOR_RATE_DELAY)
        self.inbox = acct["inbox"]
        self.rss_path = acct["rss_path"]

    # ---- RSS -------------------------------------------------------------
    def items(self):
        """The inbox's RSS entries, newest first.

        Each is a dict of msgid / subject / author / date / link. Entries whose
        link carries no msgid are kept: they can still be imported as stubs.
        """
        import xml.etree.ElementTree as ET

        sep = "&" if "?" in self.rss_path else "?"
        path = "%s%sto=%s" % (self.rss_path, sep,
                              urllib.parse.quote(self.inbox, safe=""))
        status, _, data = self._request("GET", path, accept="application/rss+xml")
        if status != 200:
            raise MailinatorError("RSS feed for %s -> HTTP %d: %s"
                                  % (self.inbox, status, _api_detail(data)))

        # The feed is served with leading blank lines before the declaration,
        # which strict XML parsers reject.
        try:
            root = ET.fromstring(data.decode("utf-8", "replace").strip())
        except ET.ParseError as exc:
            raise MailinatorError("could not parse the RSS feed for %s: %s"
                                  % (self.inbox, exc))

        out = []
        for node in root.findall("./channel/item"):
            def text(tag):
                el = node.find(tag)
                return (el.text or "").strip() if el is not None else ""

            link = text("link") or text("guid")
            subject = text("title")
            # Mailinator prefixes the feed title with "Subj: ".
            if subject.lower().startswith("subj:"):
                subject = subject[5:].strip()
            out.append({
                "msgid": _msgid_from_link(link),
                "subject": subject,
                "author": text("author"),
                "date": text("pubDate"),
                "description": text("description"),
                "link": link,
            })
        return out

    # ---- message ---------------------------------------------------------
    def message(self, msgid):
        """The parsed message behind an RSS entry, via the public endpoint."""
        path = "%s?msgid=%s" % (MAILINATOR_FETCH_PATH,
                                urllib.parse.quote(msgid, safe=""))
        obj, _ = self._json("GET", path, (200,))
        # The payload is wrapped in {"data": {...}} here, unlike the API v2 shape.
        body = (obj or {}).get("data") if isinstance(obj, dict) else None
        if not isinstance(body, dict):
            body = obj if isinstance(obj, dict) else None
        if not isinstance(body, dict) or not (body.get("parts") or body.get("headers")):
            raise MailinatorError("fetch_public returned no message for %s" % msgid)
        return body


def _msgid_from_link(link):
    """Pull the msgid out of an RSS <link>, or None if it carries none."""
    if not link:
        return None
    query = urllib.parse.urlsplit(link).query
    values = urllib.parse.parse_qs(query).get("msgid")
    return values[0] if values else None


def process_mailinator_account(acct, imap, labels, delim, opts, state, dry_run, seed):
    """Import a public Mailinator inbox, discovered through its RSS feed.

    Dedup is by the msgid carried in each RSS link, pruned to what the feed
    still lists -- the same shape as the POP3 and mail.tm state. Mailinator
    expires public mail after a few hours, so that set stays small on its own.

    An entry is recorded as imported only once it is in Gmail, so a message
    whose body could not be fetched is retried on the next run rather than lost.
    """
    src = acct["email"]
    target = resolve_target(imap, src, labels, delim, opts, dry_run)

    seen = set(state.get(src, []) if isinstance(state.get(src), list) else [])

    client = MailinatorPublicClient(acct)
    fetched, stubs = 0, 0
    try:
        items = client.items()
        # An entry with no msgid cannot be deduplicated by id; fall back to its
        # link, which is unique per message.
        for item in items:
            item["key"] = item["msgid"] or item["link"]
        current_keys = {i["key"] for i in items if i["key"]}

        if seed:
            state[src] = sorted(current_keys)
            LOG.info("[%s] seeded %d Mailinator message id(s), no import.",
                     src, len(current_keys))
            return 0

        # The feed is newest first; import oldest first so Gmail's order matches.
        new = [i for i in items if i["key"] and i["key"] not in seen]
        new.reverse()
        LOG.info("[%s] Mailinator: %d in public inbox '%s', %d new -> label '%s'",
                 src, len(items), client.inbox, len(new), target)

        for item in new:
            raw, stub_reason = None, None
            if item["msgid"]:
                try:
                    parsed = client.message(item["msgid"])
                    raw = build_from_parts(
                        parsed, src,
                        "assembled by emailfetcher from Mailinator's public "
                        "fetch_public data; the body was re-encoded and is not "
                        "the delivered bytes")
                except (MailinatorError, ApiError) as exc:
                    stub_reason = str(exc)
            else:
                stub_reason = "the RSS entry carried no message id"

            if raw is None:
                # Falling back keeps the subject, sender, date and a link, which
                # is everything the feed itself knows.
                LOG.warning("[%s] could not fetch the body of %r (%s); importing "
                            "the RSS entry alone.", src,
                            item["subject"] or item["key"], stub_reason)
                raw = build_stub(item, src, stub_reason)
                stubs += 1

            if dry_run:
                LOG.debug("[%s] DRY-RUN would append %s (%d bytes) subject=%r",
                          src, item["key"], len(raw), item["subject"])
            else:
                ok, resp = append_message(imap, target, raw,
                                          acct["mark_as_read"])
                if not ok:
                    LOG.error("[%s] APPEND failed for %s: %s", src, item["key"], resp)
                    continue

            seen.add(item["key"])
            fetched += 1

        if stubs:
            LOG.info("[%s] %d of %d imported message(s) are RSS entries without "
                     "a body.", src, stubs, fetched)

        state[src] = sorted(seen & current_keys)
    finally:
        client.close()

    return fetched


process_account = process_mailinator_account
