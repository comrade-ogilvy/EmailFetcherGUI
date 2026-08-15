"""Command-line entry point."""

import argparse
import logging
import ssl
import sys
from imaplib import IMAP4

from .log import LOG
from .runner import run


def main():
    ap = argparse.ArgumentParser(
        description="POP3 / IMAP / mail.tm / Mailinator -> Gmail IMAP fetcher.")
    ap.add_argument("-c", "--config", default="emailfetcher.cfg",
                    help="Path to INI config (default: emailfetcher.cfg)")
    ap.add_argument("-s", "--state", default="emailfetcher_state.json",
                    help="Path to JSON state file (default: emailfetcher_state.json)")
    ap.add_argument("-n", "--dry-run", action="store_true",
                    help="Fetch and log, but do not append or delete anything.")
    ap.add_argument("--seed", action="store_true",
                    help="Record the current high-water mark for each account "
                         "WITHOUT importing (i.e. 'only mail from now on').")
    ap.add_argument("-t", "--timeout", type=int, default=60,
                    help="Socket timeout in seconds (default: 60)")
    ap.add_argument("-a", "--account", metavar="EMAIL", default=None,
                    help="Process only this source address (overrides its "
                         "enabled flag).")
    ap.add_argument("--include-disabled", action="store_true",
                    help="Also process accounts marked 'enabled = false'.")
    ap.add_argument("-v", "--verbose", action="store_true", help="Debug logging.")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        run(args.config, args.state, args.dry_run, args.seed, args.timeout,
            only_email=args.account, include_disabled=args.include_disabled)
    except (IMAP4.error, ssl.SSLError, OSError) as exc:
        LOG.error("IMAP connection/login failed: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
