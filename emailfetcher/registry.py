"""The source components, keyed by the INI section prefix that selects them.

Adding a protocol means writing one src_*.py module and adding it to SOURCES.
Nothing else in the package needs to know it exists: config parsing, the
dispatch in runner.py, the INI writer and the account editor all read what they
need from the module itself.

A source module provides:
    PROTOCOL, TITLE          identity, and the name shown in the GUI
    CONFIG_FIELDS            keys the INI writer persists for this protocol
    FORM_ROWS/CHECKS/NOTES   what the account editor shows
    FORM_DEFAULTS            per-field defaults for a new account
    REQUIRED, HOST_KEY       validation, and which key names the host
    parse_account(...)       read its own INI keys; False to skip the account
    describe(acct)           the 'host' column in the account tables
    process_account(...)     fetch and hand messages to the destination
"""

from . import src_imap, src_mailinator, src_mailtm, src_pop3, src_yopmail

SOURCES = {
    src_imap.PROTOCOL: src_imap,
    src_pop3.PROTOCOL: src_pop3,
    src_mailtm.PROTOCOL: src_mailtm,
    src_mailinator.PROTOCOL: src_mailinator,
    src_yopmail.PROTOCOL: src_yopmail,
}

# Order the GUI lists them in (its "Add ..." buttons, left to right).
PROTOCOLS = (src_imap.PROTOCOL, src_pop3.PROTOCOL, src_mailtm.PROTOCOL,
             src_mailinator.PROTOCOL, src_yopmail.PROTOCOL)

SECTION_PREFIXES = tuple("%s:" % p for p in SOURCES)


def protocol_of(section):
    """The protocol a [section] header selects, or None if it selects none."""
    for proto in SOURCES:
        if section.startswith(proto + ":"):
            return proto
    return None


def module_for(acct):
    """The source component handling this account."""
    return SOURCES[acct["protocol"]]
