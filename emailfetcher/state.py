"""Deduplication state, one JSON file for every account.

Per source email address:
    POP3 account:    ["<uidl>", ...]        (bounded by messages on the server)
    IMAP account:    {"uidvalidity": int, "last_uid": int}   (two ints, constant)
    mail.tm account: ["<message id>", ...]  (bounded by mailbox contents)
    Mailinator acct: ["<message id>", ...]  (bounded by the RSS feed)
"""

import json
import os

from .log import LOG


def load_state(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}
    except (json.JSONDecodeError, OSError) as exc:
        LOG.warning("Could not read state file %s (%s); starting fresh.", path, exc)
        return {}


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)  # atomic
