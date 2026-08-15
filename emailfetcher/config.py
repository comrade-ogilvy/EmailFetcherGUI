"""Read the INI file into the shapes the rest of the package works with.

Only the parts common to every account live here -- the destination, the label
options, and the fields every source shares. Anything protocol-specific is
handled by that source component's parse_account(), so this module never has to
know what a POP3 port or an RSS URL is.
"""

import configparser
import os
import sys

from .cfgutil import cfg_bool, cfg_int, cfg_str
from .log import LOG
from .registry import SOURCES, protocol_of
from .tls import normalize_fingerprint


def load_gmail(cp):
    """The destination account. Missing or incomplete is fatal: without it
    there is nowhere to put anything."""
    if "gmail" not in cp:
        LOG.error("Config is missing the required [gmail] section.")
        sys.exit(2)

    g = cp["gmail"]
    gmail = {
        "email": cfg_str(g, "email"),
        "login": cfg_str(g, "login") or cfg_str(g, "email"),
        "app_password": cfg_str(g, "app_password"),
        "imap_url": cfg_str(g, "imap_url", "imap.gmail.com"),
        "imap_port": cfg_int(g, "imap_port", 993, "gmail"),
    }
    for key in ("email", "login", "app_password"):
        if not gmail[key]:
            LOG.error("[gmail] is missing '%s'.", key)
            sys.exit(2)
    return gmail


def load_options(cp):
    """Label placement. label_parent="" => flat labels named after the source
    email (original behaviour); otherwise labels are nested as
    "<label_parent>/<source email>". Missing labels are created unless
    create_missing_labels is false, in which case mail falls back to INBOX."""
    if "options" not in cp:
        return {"label_parent": "EMAILFetcher", "create_missing_labels": True}
    o = cp["options"]
    # NB: an explicitly blank label_parent means "flat labels", which is a real
    # choice, so don't collapse "" to the default here.
    parent = o.get("label_parent")
    return {
        "label_parent": ("EMAILFetcher" if parent is None else parent.strip()),
        "create_missing_labels": cfg_bool(o, "create_missing_labels", True,
                                          "options"),
    }


def load_account(cp, section, proto):
    """One source account, or None if it is unusable and should be skipped."""
    s = cp[section]
    acct = {
        "section": section,
        "protocol": proto,
        "username": cfg_str(s, "username"),
        "email": cfg_str(s, "email"),
        "app_password": cfg_str(s, "app_password"),
        "mark_as_read": cfg_bool(s, "mark_as_read", False, section),
        # Absent/blank/malformed -> True: an account is active unless it is
        # explicitly switched off, so a typo can never silently stop mail.
        "enabled": cfg_bool(s, "enabled", True, section),
        # Absent, blank or malformed -> False. Set on EVERY account so
        # downstream code can read it unconditionally.
        "delete_imap_messages": cfg_bool(s, "delete_imap_messages", False,
                                         section),
        # TLS. Defaults are the safe ones: full verification against the system
        # trust store, validating the host we actually dial.
        "tls_verify": cfg_bool(s, "tls_verify", True, section),
        "tls_ca_file": cfg_str(s, "tls_ca_file"),
        "tls_server_name": cfg_str(s, "tls_server_name"),
        "tls_fingerprint": None,   # validated below
    }
    try:
        acct["tls_fingerprint"] = normalize_fingerprint(
            cfg_str(s, "tls_fingerprint"))
    except ValueError as exc:
        LOG.error("[%s] %s -- skipping account.", section, exc)
        return None

    module = SOURCES[proto]
    if not module.parse_account(s, acct, section):
        return None

    missing = [k for k in module.REQUIRED if not acct.get(k)]
    if missing:
        named = [module.HOST_KEY if k == "host" else k for k in missing]
        LOG.error("[%s] is missing: %s -- skipping.", section, ", ".join(named))
        return None
    return acct


def load_config(path):
    """(gmail, accounts, options) from an INI file. Exits on a fatal problem."""
    if not os.path.exists(path):
        LOG.error("Config file not found: %s", path)
        sys.exit(2)

    # interpolation=None: a literal '%' is legal in a password.
    # inline_comment_prefixes=(';',): configparser disables inline comments by
    # default, so "delete_imap_messages = true ; note" would otherwise parse the
    # whole string as the value -- silently wrong. ';' only, not '#': '#' is far
    # more likely to appear inside a password. (An inline comment marker must be
    # preceded by whitespace, so "pa;ssword" is still safe; "pass ; word" is not.)
    cp = configparser.ConfigParser(interpolation=None,
                                   inline_comment_prefixes=(";",))
    cp.read(path, encoding="utf-8")

    gmail = load_gmail(cp)
    opts = load_options(cp)

    accounts = []
    for section in cp.sections():
        proto = protocol_of(section)
        if proto is None:
            continue
        acct = load_account(cp, section, proto)
        if acct is not None:
            accounts.append(acct)

    if not accounts:
        LOG.error("No valid %s account sections found.",
                  ", ".join("[%s:...]" % p for p in SOURCES))
        sys.exit(2)

    return gmail, accounts, opts
