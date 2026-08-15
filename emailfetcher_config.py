"""
Config read/write for the EmailFetcher GUI.

Kept separate from the Tkinter code so it can be unit-tested without a display.
Reading reuses the engine's own tolerant parser so the GUI sees exactly what a
real run would; writing produces a clean INI (configparser does not preserve
comments, so a GUI-saved file loses any hand-written comments -- the GUI
becomes the source of truth).
"""

import configparser

# Reuse the engine's parser + validators so GUI and CLI never diverge.
import emailfetcher as engine

# Fields the editor exposes. The per-protocol lists come from the source
# components themselves (engine.SOURCES), so a new protocol is picked up here
# without touching this file.
GMAIL_FIELDS = ["email", "login", "app_password", "imap_url", "imap_port"]
OPTION_FIELDS = ["label_parent", "create_missing_labels"]
COMMON_FIELDS = ["username", "email", "app_password", "mark_as_read", "enabled"]
TLS_FIELDS = ["tls_verify", "tls_ca_file", "tls_server_name", "tls_fingerprint"]

PROTO_FIELDS = {p: m.CONFIG_FIELDS for p, m in engine.SOURCES.items()}

# Section prefixes the editor understands, in the order the Add buttons appear.
PROTOCOLS = engine.PROTOCOLS

# Kept for callers that imported these by name.
POP3_FIELDS = PROTO_FIELDS["pop3"]
IMAP_FIELDS = PROTO_FIELDS["imap"]
MAILTM_FIELDS = PROTO_FIELDS["mailtm"]
MAILINATOR_FIELDS = PROTO_FIELDS["mailinator"]


def empty_model():
    return {
        "gmail": {"email": "", "login": "", "app_password": "",
                  "imap_url": "imap.gmail.com", "imap_port": "993"},
        "options": {"label_parent": "EMAILFetcher", "create_missing_labels": "true"},
        "accounts": [],   # list of dicts, each with a "protocol" and "section"
    }


def load_model(path):
    """Read an INI file into a plain-dict model the GUI can bind to.

    Raw string values are preserved (not coerced) so the user sees what they
    typed. Validation is left to the engine at run time.
    """
    cp = configparser.ConfigParser(interpolation=None,
                                   inline_comment_prefixes=(";",))
    cp.read(path, encoding="utf-8")

    model = empty_model()

    if cp.has_section("gmail"):
        for k in GMAIL_FIELDS:
            if cp.has_option("gmail", k):
                model["gmail"][k] = cp.get("gmail", k).strip()

    if cp.has_section("options"):
        for k in OPTION_FIELDS:
            if cp.has_option("options", k):
                model["options"][k] = cp.get("options", k).strip()

    for section in cp.sections():
        proto = engine.protocol_of(section)
        if proto is None:
            continue
        acct = {"protocol": proto, "section": section}
        for k, v in cp.items(section):
            acct[k] = v.strip()
        model["accounts"].append(acct)

    return model


def _clean(v):
    return (v or "").strip()


def account_section_name(acct):
    """Section header for an account: prefer an explicit section, else derive
    from protocol + email so it is unique and human-readable."""
    if _clean(acct.get("section")):
        name = _clean(acct["section"])
        if name.startswith(engine.SECTION_PREFIXES):
            return name
        return "%s:%s" % (acct["protocol"], name)
    return "%s:%s" % (acct["protocol"], _clean(acct.get("email")) or "account")


def model_to_configparser(model):
    cp = configparser.ConfigParser(interpolation=None,
                                   inline_comment_prefixes=(";",))

    cp["options"] = {k: _clean(model["options"].get(k))
                     for k in OPTION_FIELDS if _clean(model["options"].get(k)) != ""}
    # label_parent may legitimately be blank (flat labels) -> keep the key.
    if "label_parent" not in cp["options"]:
        cp["options"]["label_parent"] = _clean(model["options"].get("label_parent"))

    cp["gmail"] = {k: _clean(model["gmail"].get(k))
                   for k in GMAIL_FIELDS if _clean(model["gmail"].get(k)) != ""}

    for acct in model["accounts"]:
        sect = account_section_name(acct)
        proto = acct["protocol"]
        fields = COMMON_FIELDS + PROTO_FIELDS.get(proto, POP3_FIELDS) + TLS_FIELDS
        body = {}
        # Only write a blank app_password for protocols that actually need
        # one: a public Mailinator inbox has no credential at all.
        always = ["username", "email"]
        if "app_password" in engine.SOURCES[proto].REQUIRED:
            always.append("app_password")
        for k in fields:
            val = _clean(acct.get(k))
            # Only write TLS keys when set, to keep sections tidy; always write
            # the core/common ones the user filled in.
            if k in TLS_FIELDS and val == "":
                continue
            if val == "" and k not in always:
                continue
            body[k] = val
        cp[sect] = body

    return cp


def save_model(path, model):
    cp = model_to_configparser(model)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("# Written by EmailFetcher GUI. Comments are not preserved.\n\n")
        cp.write(fh)
    import os
    os.replace(tmp, path)


def validate_model(path_or_model):
    """Run the engine's own loader against a model (via a temp file) and return
    a list of (email, problem) issues. Empty list == clean."""
    import tempfile
    import os
    import logging

    if isinstance(path_or_model, dict):
        fd, tmp = tempfile.mkstemp(suffix=".cfg")
        os.close(fd)
        save_model(tmp, path_or_model)
        path = tmp
        cleanup = True
    else:
        path = path_or_model
        cleanup = False

    issues = []

    class _Collect(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING:
                issues.append(("", record.getMessage()))

    h = _Collect()
    engine.LOG.addHandler(h)
    try:
        engine.load_config(path)
    except SystemExit:
        issues.append(("", "config rejected (see messages above)"))
    finally:
        engine.LOG.removeHandler(h)
        if cleanup:
            try:
                os.remove(path)
            except OSError:
                pass

    return issues
