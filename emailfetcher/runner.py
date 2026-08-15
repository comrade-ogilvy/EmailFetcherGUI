"""Drive one fetch pass: connect the destination, then run each source.

The only place that knows about all five components at once. It owns the
policies that must hold across them -- which accounts are eligible, that state
is persisted after every account so a crash cannot lose progress, and that one
failing account never aborts the run.
"""

import http.client
import poplib
import socket
import ssl
from imaplib import IMAP4

from .config import load_config
from .dest_gmail import imap_connect, list_labels
from .httpapi import ApiError
from .log import LOG
from .registry import module_for
from .state import load_state, save_state


def run(config_path, state_path, dry_run=False, seed=False, timeout=60,
        stop_event=None, on_account=None, only_email=None,
        include_disabled=False):
    """Execute one fetch pass. Reusable by the CLI and the GUI.

    stop_event       - optional threading.Event; checked between accounts so the
                       GUI can request a graceful halt.
    on_account       - optional callback(email, imported:int, error:Exception|None)
                       invoked after each account, for progress display.
    only_email       - if set, process just this source address (GUI "Fetch this
                       account"). An explicit single-account request overrides
                       the enabled flag, so you can test a disabled account.
    include_disabled - process accounts marked `enabled = false` anyway.
    Raises on destination-connection failure; per-account failures are caught
    and logged (and reported via on_account) without aborting the run.
    Returns the total number of messages imported.
    """
    socket.setdefaulttimeout(timeout)

    gmail, accounts, opts = load_config(config_path)

    if only_email:
        accounts = [a for a in accounts if a["email"] == only_email]
        if not accounts:
            LOG.error("No account named %r in %s.", only_email, config_path)
            return 0
        # Asking for one account by name is an explicit instruction; honour it
        # even if that account is disabled.
        include_disabled = True

    if not include_disabled:
        active, skipped = [], []
        for a in accounts:
            (active if a["enabled"] else skipped).append(a)
        for a in skipped:
            LOG.info("[%s] disabled in config; skipping.", a["email"])
        accounts = active

    if not accounts:
        LOG.warning("No enabled accounts to process.")

    state = load_state(state_path)

    imap = imap_connect(gmail)     # destination failure propagates to the caller
    total = 0
    try:
        labels, delim = list_labels(imap)
        LOG.debug("IMAP delimiter '%s'; existing labels: %s", delim, sorted(labels))
        for acct in accounts:
            if stop_event is not None and stop_event.is_set():
                LOG.warning("Stop requested; halting before %s.", acct["email"])
                break
            imported, err = 0, None
            try:
                # Which component handles this account is the registry's
                # business, not the runner's: adding a protocol never touches
                # this loop.
                imported = module_for(acct).process_account(
                    acct, imap, labels, delim, opts, state, dry_run, seed)
                total += imported
            except ssl.SSLCertVerificationError as exc:
                err = exc
                LOG.error("[%s] TLS certificate verification failed for %s:%s -- %s",
                          acct["email"], acct["host"], acct["port"], exc)
                LOG.error("[%s] Inspect what the server actually presents:\n"
                          "    openssl s_client -connect %s:%s -servername %s "
                          "</dev/null 2>/dev/null | openssl x509 -noout -subject "
                          "-dates -ext subjectAltName -fingerprint -sha256\n"
                          "  Check BOTH the names and the notAfter date. Then, "
                          "in order of preference: fix/renew the server's cert; "
                          "point *_url at a name the cert covers; tls_ca_file= "
                          "for a private CA; tls_server_name= to validate a "
                          "different name than the one dialled; tls_fingerprint= "
                          "to pin an expired/mismatched cert (still MITM-safe); "
                          "tls_verify=false as a last resort (INSECURE).",
                          acct["email"], acct["host"], acct["port"], acct["host"])
            except (poplib.error_proto, IMAP4.error, ApiError,
                    http.client.HTTPException, ssl.SSLError, OSError) as exc:
                err = exc
                LOG.error("[%s] account failed: %s", acct["email"], exc)
            except Exception as exc:  # noqa: BLE001 - one bad account != abort run
                err = exc
                LOG.exception("[%s] unexpected error: %s", acct["email"], exc)
            finally:
                # Persist after each account so a crash never loses progress.
                # Seed writes the cursor too, so it must persist despite dry-run
                # semantics elsewhere.
                if not dry_run or seed:
                    save_state(state_path, state)
            if on_account is not None:
                on_account(acct["email"], imported, err)
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass

    LOG.info("Done. %d message(s) imported%s.", total,
             " (dry-run)" if dry_run else "")
    return total
