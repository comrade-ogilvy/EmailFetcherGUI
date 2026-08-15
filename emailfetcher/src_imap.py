r"""COMPONENT 3 of 5 -- pull from an IMAP mailbox.

The preferred source protocol. Sync is a UID cursor -- {uidvalidity, last_uid}
-- so state is two integers per account, constant size forever, with no gaps and
no duplicates. The source is read with EXAMINE + BODY.PEEK[], so importing never
disturbs the source mailbox's \Seen state.
"""

from imaplib import IMAP4

from .cfgutil import cfg_bool, cfg_int, cfg_str
from .dest_gmail import append_message, resolve_target
from .log import LOG
from .tls import build_ssl_context, check_pin, open_imap_ssl

PROTOCOL = "imap"
TITLE = "IMAP"
CONFIG_FIELDS = ["imap_url", "imap_port", "delete_imap_messages"]

FORM_ROWS = [
    ("Username", "username", "entry"),
    ("Email (label)", "email", "entry"),
    ("App password", "app_password", "secret"),
    ("IMAP host", "imap_url", "entry"),
    ("Port", "imap_port", "port"),
]
FORM_CHECKS = [("delete_imap_messages",
                "Delete READ mail from source after import", False)]
FORM_NOTES = []
FORM_DEFAULTS = {"imap_port": "993"}
REQUIRED = ("username", "email", "app_password", "host")
HOST_KEY = "imap_url"


def parse_account(s, acct, section):
    acct["host"] = cfg_str(s, "imap_url")
    acct["port"] = cfg_int(s, "imap_port", 993, section)
    acct["delete_after_fetch"] = False   # not applicable to IMAP sources
    return True


def describe(acct):
    return acct.get("imap_url") or ""


def _extract_body(fetch_data):
    """Pull the raw RFC822 bytes out of an imaplib UID FETCH BODY[] response."""
    for item in fetch_data:
        if isinstance(item, tuple) and len(item) >= 2 and item[1] is not None:
            return item[1]
    return None


def purge_seen(src_imap, src, cursor_uid, dry_run):
    """Delete \\Seen messages from the source INBOX.

    Safety invariant: only messages at or below `cursor_uid` are eligible, i.e.
    ones the sync cursor has already passed. This is what stops us deleting a
    message that the user happened to read at the source moments before it was
    mirrored -- such a message has a UID above the cursor and is left alone
    until a later run has imported it.
    """
    typ, sd = src_imap.uid("SEARCH", None, "SEEN")
    if typ != "OK" or not sd or not sd[0]:
        LOG.debug("[%s] purge: no \\Seen messages.", src)
        return 0

    seen_uids = sorted(int(x) for x in sd[0].split())
    eligible = [u for u in seen_uids if u <= cursor_uid]
    held = len(seen_uids) - len(eligible)
    if held:
        LOG.info("[%s] purge: holding %d read message(s) above cursor %d "
                 "(not yet imported).", src, held, cursor_uid)
    if not eligible:
        return 0

    if dry_run:
        LOG.info("[%s] DRY-RUN would delete %d read message(s) from source.",
                 src, len(eligible))
        return 0

    # Chunk the UID set so we never build an absurdly long IMAP command line.
    for i in range(0, len(eligible), 500):
        chunk = eligible[i:i + 500]
        typ, resp = src_imap.uid("STORE", ",".join(map(str, chunk)),
                                 "+FLAGS", r"(\Deleted)")
        if typ != "OK":
            LOG.error("[%s] purge: STORE \\Deleted failed: %s", src, resp)
            return 0

    typ, resp = src_imap.expunge()
    if typ != "OK":
        LOG.error("[%s] purge: EXPUNGE failed: %s", src, resp)
        return 0

    LOG.info("[%s] purge: deleted %d read message(s) from source INBOX.",
             src, len(eligible))
    return len(eligible)


def process_imap_account(acct, dest_imap, labels, delim, opts, state, dry_run, seed):
    src = acct["email"]
    target = resolve_target(dest_imap, src, labels, delim, opts, dry_run)

    src_imap = open_imap_ssl(acct["host"], acct["port"],
                             build_ssl_context(acct),
                             acct.get("tls_server_name"))
    check_pin(src_imap, acct)
    purge = acct.get("delete_imap_messages", False)
    fetched = 0
    try:
        src_imap.login(acct["username"], acct["app_password"])
        # Read-only unless we need to purge. Either way we fetch with BODY.PEEK[],
        # so importing never sets \Seen on the source by itself.
        src_imap.select("INBOX", readonly=not purge)

        typ, d = src_imap.response("UIDVALIDITY")
        uidvalidity = int(d[0]) if typ == "OK" and d and d[0] else 0

        st = state.get(src) if isinstance(state.get(src), dict) else {}
        stored_validity = st.get("uidvalidity")
        last_uid = int(st.get("last_uid", 0))

        if not uidvalidity:
            uidvalidity = stored_validity or 0  # unread value: keep prior, no churn
        elif stored_validity is not None and stored_validity != uidvalidity:
            LOG.warning("[%s] UIDVALIDITY changed (%s -> %s); resyncing from 0.",
                        src, stored_validity, uidvalidity)
            last_uid = 0

        # Candidates strictly above the cursor. Note IMAP's "lo:*" range always
        # includes the highest UID even when none are new, so filter explicitly.
        lo = last_uid + 1
        typ, sd = src_imap.uid("SEARCH", None, "UID %d:*" % lo)
        cand = sorted(int(x) for x in sd[0].split()) if typ == "OK" and sd and sd[0] else []
        high = max(cand) if cand else last_uid

        if seed:
            state[src] = {"uidvalidity": uidvalidity, "last_uid": high}
            LOG.info("[%s] seeded IMAP cursor at UID %d, no import.", src, high)
            if purge:
                LOG.info("[%s] purge skipped during --seed (would delete the "
                         "back-catalogue that seeding chose not to import).", src)
            return 0

        new_uids = [u for u in cand if u > last_uid]
        LOG.info("[%s] IMAP: high UID %d, cursor %d, %d new -> label '%s'",
                 src, high, last_uid, len(new_uids), target)

        # Persist cursor as we advance so a crash mid-run resumes cleanly.
        state[src] = {"uidvalidity": uidvalidity, "last_uid": last_uid}

        for u in new_uids:
            typ, fd = src_imap.uid("FETCH", str(u), "(BODY.PEEK[])")
            if typ != "OK":
                LOG.error("[%s] FETCH failed for UID %d: %s; stopping account.",
                          src, u, fd)
                break
            raw = _extract_body(fd)
            if raw is None:
                LOG.warning("[%s] UID %d returned no body; skipping.", src, u)
                state[src]["last_uid"] = u  # advance so we don't loop on it forever
                continue
            if dry_run:
                LOG.debug("[%s] DRY-RUN would append UID %d (%d bytes)", src, u, len(raw))
            else:
                ok, resp = append_message(dest_imap, target, raw,
                                          acct["mark_as_read"])
                if not ok:
                    LOG.error("[%s] APPEND failed for UID %d: %s; stopping account.",
                              src, u, resp)
                    break  # do not advance cursor past an unwritten message
            state[src]["last_uid"] = u
            fetched += 1

        # Purge AFTER importing, and only up to the cursor we actually reached.
        # If an APPEND failed above, the cursor did not advance past it, so the
        # unmirrored message is not eligible for deletion.
        if purge:
            purge_seen(src_imap, src, state[src]["last_uid"], dry_run)
    finally:
        try:
            src_imap.logout()
        except Exception:  # noqa: BLE001
            pass

    return fetched


process_account = process_imap_account
