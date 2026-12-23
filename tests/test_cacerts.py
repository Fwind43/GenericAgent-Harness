import _ssl
import re
import ssl
from pathlib import Path

import pytest

from ga_harness import cacerts

certifi = pytest.importorskip("certifi")


def pem(count):
    text = Path(certifi.where()).read_text(encoding="utf-8")
    blocks = re.findall(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", text, re.S)
    return "\n".join(blocks[:count]) + "\n"


def load(path):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(path)
    return sorted(context.get_ca_certs(binary_form=True))


@pytest.fixture
def calls(monkeypatch):
    """Install the patch over a recorder, so a test sees what OpenSSL was asked to load."""
    seen = []

    def record(self, cafile=None, capath=None, cadata=None):
        seen.append((cafile, cadata))
        return _ssl._SSLContext.load_verify_locations(self, cafile, capath, cadata)

    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", record, raising=False)
    monkeypatch.setattr(cacerts, "_bundles", {})
    cacerts.install()
    return seen


def test_bundle_is_passed_as_data_with_the_same_certificates(calls, tmp_path):
    bundle = tmp_path / "ca.pem"
    bundle.write_text("# Issuer: someone\n" + pem(3))
    plain = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    _ssl._SSLContext.load_verify_locations(plain, str(bundle))

    assert load(str(bundle)) == sorted(plain.get_ca_certs(binary_form=True))
    assert len(calls) == 1 and calls[0][0] is None and isinstance(calls[0][1], bytes)


def test_rewritten_bundle_is_read_again(calls, tmp_path):
    bundle = tmp_path / "ca.pem"
    bundle.write_text(pem(1))
    assert len(load(bundle)) == 1
    bundle.write_text(pem(2))
    assert len(load(bundle)) == 2


def test_openssl_reads_bundles_with_other_blocks_itself(calls, tmp_path):
    bundle = tmp_path / "ca.pem"
    bundle.write_text(pem(1) + "-----BEGIN NOTE-----\nAAAA\n-----END NOTE-----\n")
    assert len(load(str(bundle))) == 1
    assert calls == [(str(bundle), None)]


def test_missing_bundle_fails_like_before(calls, tmp_path):
    with pytest.raises(FileNotFoundError):
        load(str(tmp_path / "gone.pem"))


def test_installing_twice_patches_once(calls):
    installed = ssl.SSLContext.load_verify_locations
    cacerts.install()
    assert ssl.SSLContext.load_verify_locations is installed
