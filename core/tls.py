"""HTTPS for urllib when Windows' certificate store holds a broken entry.

With no context of its own, urllib builds Python's default one, and on
Windows that loads every certificate in the CA and ROOT stores in a single
call. One malformed certificate there (some security suites and old
corporate tools leave them behind) makes that call raise
"[ASN1] nested asn1 error", and then every urllib HTTPS request in the engine
fails: the Marketplace, plugin downloads, the voices list, publishing (#280).

This changes nothing on a PC where the default context builds. Only when it
cannot does it hand urllib a context made from certifi's bundle plus the
Windows certificates loaded one at a time, skipping the ones that fail, the
same way yt-dlp copes with such a store.
"""

from __future__ import annotations

import logging
import ssl

log = logging.getLogger(__name__)


def tolerant_context() -> ssl.SSLContext:
    """A verifying client context that skips certificates it cannot load."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # verifies and checks hostnames
    try:
        import certifi

        ctx.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass  # the Windows store may still be enough
    enum = getattr(ssl, "enum_certificates", None)  # Windows only
    if enum is not None:
        for store in ("CA", "ROOT"):
            try:
                entries = enum(store)
            except (OSError, PermissionError):
                continue
            for cert, encoding, trust in entries:
                if encoding != "x509_asn":
                    continue
                if trust is not True and ssl.Purpose.SERVER_AUTH.oid not in trust:
                    continue
                try:
                    ctx.load_verify_locations(cadata=cert)
                except ssl.SSLError:
                    continue  # the broken entry: leave it out
    return ctx


def install_tolerant_https_default() -> bool:
    """Swap urllib's default HTTPS context only if Python cannot build its own.

    Returns True when the fallback was installed.
    """
    try:
        ssl.create_default_context()
        return False
    except ssl.SSLError as e:
        log.warning("The system certificate store could not be loaded (%s); "
                    "using a tolerant HTTPS context instead.", e)
    # PEP 476's documented hook: urllib calls this when given no context.
    ssl._create_default_https_context = lambda *a, **k: tolerant_context()
    return True
