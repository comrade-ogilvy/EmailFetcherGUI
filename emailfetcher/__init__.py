"""emailfetcher - fetch mail from external mailboxes into a Gmail label.

Five components, one per file:

    dest_gmail.py       1. push a message into a Gmail label   (the destination)
    src_pop3.py         2. pull from a POP3 mailbox
    src_imap.py         3. pull from an IMAP mailbox
    src_mailtm.py       4. pull from a mail.tm disposable mailbox
    src_mailinator.py   5. pull from a public Mailinator inbox

with the plumbing they share:

    cfgutil.py   tolerant INI value readers
    config.py    common config parsing; each source parses its own keys
    state.py     the dedup state file
    tls.py       certificate verification, SNI overrides, fingerprint pinning
    httpapi.py   HTTP transport for the two API-based sources
    registry.py  the table of source components
    runner.py    one fetch pass over every account
    cli.py       argparse entry point

This module re-exports the public API so that `import emailfetcher as engine`
keeps working for the GUI, for the config editor and for anything else written
against the single-file version.
"""

from .cfgutil import cfg_bool, cfg_float, cfg_int, cfg_str
from .config import load_account, load_config, load_gmail, load_options
from .dest_gmail import (append_message, imap_connect, internaldate_for,
                         list_labels, resolve_target)
from .httpapi import (API_MAX_BACKOFF, API_MAX_RETRIES, API_RATE_DELAY,
                      API_USER_AGENT, ApiError, split_api_url)
from .log import LOG
from .registry import PROTOCOLS, SECTION_PREFIXES, SOURCES, module_for, protocol_of
from .runner import run
from .src_imap import process_imap_account, purge_seen
from .src_mailinator import (MAILINATOR_DOMAIN, MAILINATOR_RATE_DELAY,
                             MAILINATOR_RSS, MailinatorError,
                             MailinatorPublicClient, build_from_parts,
                             build_stub, process_mailinator_account)
from .src_mailtm import (MAILTM_API, MAILTM_PAGE_CAP, MAILTM_RATE_DELAY,
                         MailTMClient, MailTMError, mailtm_create_mailbox,
                         mailtm_domains, process_mailtm_account)
from .src_pop3 import process_pop3_account
from .state import load_state, save_state
from .tls import (FingerprintMismatch, build_ssl_context, check_pin,
                  normalize_fingerprint, open_imap_ssl, open_pop3_ssl)

__all__ = [
    "LOG", "run", "load_config", "load_state", "save_state",
    "imap_connect", "list_labels", "resolve_target", "internaldate_for",
    "append_message", "process_pop3_account", "process_imap_account",
    "process_mailtm_account", "process_mailinator_account", "purge_seen",
    "MailTMClient", "MailTMError", "MAILTM_API", "mailtm_domains",
    "mailtm_create_mailbox", "MailinatorPublicClient", "MailinatorError",
    "MAILINATOR_RSS", "build_from_parts", "build_stub", "split_api_url",
    "ApiError", "FingerprintMismatch", "normalize_fingerprint",
    "build_ssl_context", "check_pin", "open_imap_ssl", "open_pop3_ssl",
    "cfg_bool", "cfg_int", "cfg_float", "cfg_str",
    "SOURCES", "PROTOCOLS", "protocol_of", "module_for",
]
