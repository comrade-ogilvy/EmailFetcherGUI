"""COMPONENT 1 of 5 -- the destination: push a message into a Gmail label.

Everything that touches the destination account lives here: connecting, finding
or creating the label a source account's mail belongs in, and working out the
INTERNALDATE to file it under. The source components never talk to Gmail
directly; they hand raw RFC822 bytes to append_message().
"""

import email.utils
import re
import time
from imaplib import IMAP4, Time2Internaldate

from .log import LOG
from .tls import open_imap_ssl

# Matches an IMAP LIST response line: (flags) "delim" name   |   (flags) NIL name
_LIST_RE = re.compile(r'\((?P<flags>[^)]*)\)\s+("(?P<delim>[^"]*)"|NIL)\s+(?P<name>.+)')


def imap_connect(gmail):
    imap = open_imap_ssl(gmail["imap_url"], gmail["imap_port"])
    imap.login(gmail["login"], gmail["app_password"])
    LOG.info("Connected to IMAP %s as %s", gmail["imap_url"], gmail["login"])
    return imap


def list_labels(imap):
    """Return (set of existing mailbox/label names, hierarchy delimiter)."""
    typ, data = imap.list()
    names, delim = set(), "/"
    if typ != "OK" or not data:
        return names, delim
    for raw in data:
        if raw is None:
            continue
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        m = _LIST_RE.match(line.strip())
        if not m:
            continue
        if m.group("delim"):
            delim = m.group("delim")
        name = m.group("name").strip()
        if len(name) >= 2 and name[0] == '"' and name[-1] == '"':
            name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        names.add(name)
    return names, delim


def resolve_target(imap, src, labels, delim, opts, dry_run):
    """Work out which mailbox a source account's mail should be filed into,
    creating the nested label if needed. Falls back to INBOX."""
    parent = opts["label_parent"].strip()
    label = parent + delim + src if parent else src

    if label in labels:
        return label

    if opts["create_missing_labels"]:
        if dry_run:
            LOG.info("[%s] DRY-RUN would create label '%s'", src, label)
            return label
        typ, resp = imap.create(label)          # creates parent + child on Gmail
        if typ == "OK":
            try:
                imap.subscribe(label)
            except IMAP4.error:
                pass
            labels.add(label)
            LOG.info("[%s] created label '%s'", src, label)
            return label
        LOG.warning("[%s] could not create '%s' (%s); filing into INBOX.",
                    src, label, resp)
        return "INBOX"

    LOG.info("[%s] label '%s' not found; filing into INBOX.", src, label)
    return "INBOX"


def internaldate_for(raw_bytes):
    """Derive an IMAP INTERNALDATE from the message's Date: header, else now()."""
    try:
        msg = email.message_from_bytes(raw_bytes[:8192])  # header is enough
        dt = email.utils.parsedate_to_datetime(msg.get("Date"))
        if dt is not None:
            return Time2Internaldate(dt.timestamp())
    except Exception:  # noqa: BLE001 - any parse failure -> fall back to now
        pass
    return Time2Internaldate(time.time())


def append_message(imap, target, raw, mark_as_read=False):
    """Append one RFC822 message to a Gmail label.

    The single point where a source component hands mail to the destination.
    Returns True when Gmail accepted it; the caller must not record the message
    as imported unless it did.
    """
    flags = r"(\Seen)" if mark_as_read else None
    typ, resp = imap.append(target, flags, internaldate_for(raw), raw)
    if typ != "OK":
        return False, resp
    return True, resp
