"""COMPONENT 2 of 5 -- pull from a POP3 mailbox.

Dedup is by UIDL, the authoritative per-message identity that is stable across
sessions. State is the list of UIDLs still on the server, so it tracks the
current mailbox size rather than growing with total history.
"""

import poplib

from .cfgutil import cfg_bool, cfg_int, cfg_str
from .dest_gmail import append_message, resolve_target
from .log import LOG
from .tls import build_ssl_context, check_pin, open_pop3_ssl

PROTOCOL = "pop3"
TITLE = "POP3"
CONFIG_FIELDS = ["pop3_url", "pop3_port", "delete_after_fetch"]

# Rows the account editor shows for this protocol, in order:
#   (label, config key, widget)   widget: "entry" | "secret"
FORM_ROWS = [
    ("Username", "username", "entry"),
    ("Email (label)", "email", "entry"),
    ("App password", "app_password", "secret"),
    ("POP3 host", "pop3_url", "entry"),
    ("Port", "pop3_port", "port"),
]
FORM_CHECKS = [("delete_after_fetch", "Delete from POP3 server after import", False)]
FORM_NOTES = []
FORM_DEFAULTS = {"pop3_port": "995"}
REQUIRED = ("username", "email", "app_password", "host")
HOST_KEY = "pop3_url"


def parse_account(s, acct, section):
    """Fill in the POP3-specific fields. Return False to skip the account."""
    acct["host"] = cfg_str(s, "pop3_url")
    acct["port"] = cfg_int(s, "pop3_port", 995, section)
    acct["delete_after_fetch"] = cfg_bool(s, "delete_after_fetch", False, section)
    if acct["delete_imap_messages"]:
        LOG.warning("[%s] 'delete_imap_messages' has no meaning for a POP3 "
                    "source (POP3 has no read/unread state); ignoring. Use "
                    "'delete_after_fetch' instead.", section)
        acct["delete_imap_messages"] = False
    return True


def describe(acct):
    """What the account tables show in the 'host' column."""
    return acct.get("pop3_url") or ""


def process_pop3_account(acct, imap, labels, delim, opts, state, dry_run, seed):
    src = acct["email"]
    target = resolve_target(imap, src, labels, delim, opts, dry_run)

    seen = set(state.get(src, []) if isinstance(state.get(src), list) else [])

    ctx = build_ssl_context(acct)
    pop = open_pop3_ssl(acct["host"], acct["port"], ctx,
                        acct.get("tls_server_name"))
    check_pin(pop, acct)

    fetched = 0
    try:
        pop.user(acct["username"])
        pop.pass_(acct["app_password"])

        # UIDL: authoritative per-message identity, stable across sessions.
        _, uidl_lines, _ = pop.uidl()
        catalog = []  # (msgnum, uid)
        for line in uidl_lines:
            parts = line.split(maxsplit=1)
            if len(parts) == 2:
                catalog.append((int(parts[0]), parts[1].decode("ascii", "replace")))
        current_uids = {uid for _, uid in catalog}

        if seed:
            state[src] = sorted(current_uids)
            LOG.info("[%s] seeded %d POP3 UIDL(s), no import.", src, len(current_uids))
            return 0

        new = [(n, u) for n, u in catalog if u not in seen]
        LOG.info("[%s] POP3: %d on server, %d new -> label '%s'",
                 src, len(catalog), len(new), target)

        for msgnum, uid in new:
            _, lines, _ = pop.retr(msgnum)
            raw = b"\r\n".join(lines)
            if dry_run:
                LOG.debug("[%s] DRY-RUN would append uid=%s (%d bytes)",
                          src, uid, len(raw))
            else:
                ok, resp = append_message(imap, target, raw,
                                          acct["mark_as_read"])
                if not ok:
                    LOG.error("[%s] APPEND failed for uid=%s: %s", src, uid, resp)
                    continue
            seen.add(uid)
            fetched += 1
            if acct["delete_after_fetch"] and not dry_run:
                pop.dele(msgnum)

        # Prune state to messages still present on the server (keeps it bounded
        # and correct: anything still there that we've seen stays remembered).
        state[src] = sorted(seen & current_uids)
    finally:
        try:
            pop.quit()  # commits any DELE
        except Exception:  # noqa: BLE001
            pass

    return fetched


process_account = process_pop3_account
