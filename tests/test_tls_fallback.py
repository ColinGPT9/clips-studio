"""#280: one malformed certificate in the Windows store broke every urllib
HTTPS call ("[ASN1] nested asn1 error"). The fallback must leave a healthy PC
alone and step in only when Python cannot build its default context."""

import ssl

import pytest

from core import tls


@pytest.fixture
def restore_hook(monkeypatch):
    monkeypatch.setattr(ssl, "_create_default_https_context", ssl._create_default_https_context)


def test_a_healthy_store_changes_nothing(restore_hook):
    before = ssl._create_default_https_context
    assert tls.install_tolerant_https_default() is False
    assert ssl._create_default_https_context is before


def test_a_broken_store_gets_a_verifying_context(monkeypatch, restore_hook):
    def broken(*a, **k):
        raise ssl.SSLError("[ASN1] nested asn1 error (_ssl.c:4004)")

    monkeypatch.setattr(ssl, "create_default_context", broken)
    assert tls.install_tolerant_https_default() is True

    ctx = ssl._create_default_https_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert ctx.cert_store_stats()["x509_ca"] > 0


def test_a_bad_windows_certificate_is_skipped(monkeypatch):
    import certifi

    bundle = open(certifi.where(), encoding="ascii").read()
    start = bundle.index("-----BEGIN CERTIFICATE-----")
    end = bundle.index("-----END CERTIFICATE-----", start) + len("-----END CERTIFICATE-----")
    good = ssl.PEM_cert_to_DER_cert(bundle[start:end])
    bad = good[: len(good) // 2]  # truncated: what raises the ASN1 error
    with pytest.raises(ssl.SSLError):
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=good + bad + good)
    monkeypatch.setattr(ssl, "enum_certificates",
                        lambda store: [(bad, "x509_asn", True), (good, "x509_asn", True)],
                        raising=False)

    ctx = tls.tolerant_context()  # must not raise
    assert ctx.cert_store_stats()["x509_ca"] > 0
