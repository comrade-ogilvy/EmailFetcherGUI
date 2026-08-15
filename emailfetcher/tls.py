"""TLS for every protocol: verification, private CAs, SNI overrides, pinning.

Defaults are the strict ones -- full verification against the system trust
store, validating the exact host being dialled. The escape hatches exist for
self-hosted servers and are documented in build_ssl_context().

The socket subclasses are here because the stdlib mail and HTTP clients each
hardcode the name they validate against; overriding the socket factory is the
only way to dial one name and verify another, or to inspect the presented
certificate for a fingerprint match.
"""

import hashlib
import http.client
import poplib
import ssl
from imaplib import IMAP4, IMAP4_SSL

from .log import LOG


class FingerprintMismatch(ssl.SSLError):
    """The server's certificate did not match the pinned fingerprint."""


def normalize_fingerprint(raw):
    """'sha256:AB:CD:...' / 'AB:CD:...' / 'abcd...' -> lowercase bare hex."""
    if not raw:
        return None
    val = raw.strip().lower()
    if val.startswith("sha256:"):
        val = val[7:]
    val = val.replace(":", "").replace(" ", "")

    # A literal '...' means the value was copied from documentation rather than
    # from the server. Say so plainly instead of complaining about hex digits.
    if "..." in raw or "…" in raw:
        raise ValueError(
            "tls_fingerprint is a placeholder (%r), not a real fingerprint. "
            "Get the actual value from the server with:\n"
            "    openssl s_client -connect <host>:<port> </dev/null 2>/dev/null "
            "| openssl x509 -noout -fingerprint -sha256\n"
            "  then paste everything after the '=' (all 32 colon-separated "
            "byte pairs)." % raw.strip())

    if len(val) != 64 or any(c not in "0123456789abcdef" for c in val):
        raise ValueError(
            "tls_fingerprint must be a SHA-256 hex digest -- 64 hex chars, "
            "colons optional -- but got %r (%d hex chars). Get the correct "
            "value with:\n"
            "    openssl s_client -connect <host>:<port> </dev/null 2>/dev/null "
            "| openssl x509 -noout -fingerprint -sha256"
            % (raw.strip(), len(val)))
    return val


def build_ssl_context(acct):
    """Per-account TLS context.

    Escape hatches for self-hosted / shared-hosting servers, most secure first:
      tls_ca_file      - trust a private/self-signed CA. Verification stays ON.
      tls_server_name  - verify the cert against THIS name instead of the host
                         we dial. Correct when you connect via an IP or alias
                         but the cert is issued for the canonical name.
      tls_fingerprint  - pin the server's exact certificate. Chain, expiry and
                         hostname are no longer checked, but an impostor cert is
                         still rejected, so this remains MITM-resistant. The only
                         sane option when the server's cert is expired or issued
                         for someone else's hostname and you cannot fix it.
      tls_verify=false - no checks at all. Trivially MITM-able. Last resort.
    """
    ctx = ssl.create_default_context()

    if acct.get("tls_ca_file"):
        try:
            ctx.load_verify_locations(cafile=acct["tls_ca_file"])
        except OSError as exc:
            LOG.error("[%s] could not load tls_ca_file %r: %s",
                      acct["email"], acct["tls_ca_file"], exc)
            raise

    # Pinning replaces chain validation: the handshake must be allowed to
    # complete so we can inspect the presented cert and compare it ourselves.
    if acct.get("tls_fingerprint"):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        LOG.info("[%s] TLS: pinned certificate (chain/expiry/hostname checks "
                 "replaced by fingerprint match).", acct["email"])
    elif not acct.get("tls_verify", True):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        LOG.warning("[%s] TLS verification DISABLED (tls_verify=false). The "
                    "connection is not protected against interception.",
                    acct["email"])

    return ctx


def check_pin(conn, acct):
    """Compare the presented cert against tls_fingerprint; close and raise on
    mismatch. `conn` is an imaplib/poplib object exposing `.sock`."""
    expected = acct.get("tls_fingerprint")
    if not expected:
        return
    der = conn.sock.getpeercert(binary_form=True)
    actual = hashlib.sha256(der).hexdigest()
    if actual != expected:
        try:
            conn.sock.close()
        except Exception:  # noqa: BLE001
            pass
        raise FingerprintMismatch(
            "certificate fingerprint mismatch for %s:%s -- expected sha256:%s, "
            "server presented sha256:%s. Either the server's certificate was "
            "replaced (update tls_fingerprint) or the connection is being "
            "intercepted." % (acct["host"], acct["port"], expected, actual))
    LOG.debug("[%s] TLS pin OK (sha256:%s).", acct["email"], actual)


class _IMAP4_SSL_SNI(IMAP4_SSL):
    """IMAP4_SSL that verifies the cert against an explicit name.

    imaplib hardcodes server_hostname=self.host, so overriding the socket
    factory is the only way to dial one name and validate another.
    """

    def __init__(self, host, port, ssl_context=None, server_hostname=None):
        self._server_hostname = server_hostname or host
        IMAP4_SSL.__init__(self, host, port, ssl_context=ssl_context)

    def _create_socket(self, timeout=None):
        try:
            sock = IMAP4._create_socket(self, timeout)
        except TypeError:
            sock = IMAP4._create_socket(self)   # Python <= 3.8: no timeout arg
        return self.ssl_context.wrap_socket(
            sock, server_hostname=self._server_hostname)


class _POP3_SSL_SNI(poplib.POP3_SSL):
    """POP3_SSL counterpart of the above."""

    def __init__(self, host, port, context=None, server_hostname=None):
        self._server_hostname = server_hostname or host
        poplib.POP3_SSL.__init__(self, host, port, context=context)

    def _create_socket(self, timeout=None):
        try:
            sock = poplib.POP3._create_socket(self, timeout)
        except TypeError:
            sock = poplib.POP3._create_socket(self)
        return self.context.wrap_socket(
            sock, server_hostname=self._server_hostname)


class _HTTPSConnectionSNI(http.client.HTTPSConnection):
    """HTTPSConnection that validates the cert against an explicit name.

    Mirrors HTTPSConnection.connect() minus the CONNECT-proxy branch, which we
    never use. Only instantiated when tls_server_name is set.
    """

    def __init__(self, host, port, context=None, server_name=None):
        super().__init__(host, port, context=context)
        self._server_name = server_name or host

    def connect(self):
        http.client.HTTPConnection.connect(self)
        self.sock = self._context.wrap_socket(self.sock,
                                              server_hostname=self._server_name)


def open_imap_ssl(host, port, ctx=None, server_hostname=None):
    """Open an IMAP4_SSL connection (not logged in) with cert verification."""
    ctx = ctx or ssl.create_default_context()
    if server_hostname and server_hostname != host:
        return _IMAP4_SSL_SNI(host, port, ssl_context=ctx,
                              server_hostname=server_hostname)
    try:
        return IMAP4_SSL(host, port, ssl_context=ctx)
    except TypeError:
        # Older Python: no ssl_context kwarg; falls back to a secure default.
        return IMAP4_SSL(host, port)


def open_pop3_ssl(host, port, ctx=None, server_hostname=None):
    ctx = ctx or ssl.create_default_context()
    if server_hostname and server_hostname != host:
        return _POP3_SSL_SNI(host, port, context=ctx,
                             server_hostname=server_hostname)
    return poplib.POP3_SSL(host, port, context=ctx)
