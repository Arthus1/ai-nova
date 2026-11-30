import ipaddress
import stat
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec

from nova import tls
from nova.config import Config


def load(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def test_a_ca_and_a_server_certificate_for_the_names(tmp_path):
    cfg = Config(data_dir=tmp_path / "data")
    files = tls.ensure(cfg, ["nova-host", "nova-host.local", "192.0.2.42"])
    ca, server = load(files.ca), load(files.cert)
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is True
    assert server.issuer == ca.subject
    ca.public_key().verify(server.signature, server.tbs_certificate_bytes, ec.ECDSA(server.signature_hash_algorithm))
    san = server.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert set(san.get_values_for_type(x509.DNSName)) == {"nova-host", "nova-host.local"}
    assert san.get_values_for_type(x509.IPAddress) == [ipaddress.ip_address("192.0.2.42")]
    life = server.not_valid_after_utc - server.not_valid_before_utc
    assert timedelta(days=396) < life <= timedelta(days=398)
    for key in (files.key, files.ca_key):
        assert stat.S_IMODE(key.stat().st_mode) == 0o600


def test_the_server_certificate_is_renewed_when_names_change_but_the_ca_stays(tmp_path):
    cfg = Config(data_dir=tmp_path / "data")
    first = tls.ensure(cfg, ["192.0.2.42"])
    ca_before, cert_before = first.ca.read_bytes(), first.cert.read_bytes()
    again = tls.ensure(cfg, ["192.0.2.42"])
    assert again.cert.read_bytes() == cert_before  # nothing to do
    moved = tls.ensure(cfg, ["192.0.2.42", "192.0.2.77"])
    assert moved.ca.read_bytes() == ca_before and moved.cert.read_bytes() != cert_before


def test_a_certificate_close_to_expiry_is_renewed(tmp_path):
    cfg = Config(data_dir=tmp_path / "data")
    files = tls.ensure(cfg, ["192.0.2.42"])
    before = files.cert.read_bytes()
    later = datetime.now(timezone.utc) + timedelta(days=380)
    tls.ensure(cfg, ["192.0.2.42"], now=later)
    assert files.cert.read_bytes() != before


def test_default_names_include_the_host_and_its_lan_addresses():
    names = tls.default_names(extra=["nova.home"], addresses=lambda: ["192.0.2.42", "100.64.0.8"],
                              hostname="nova-host")
    assert names == ["nova-host", "nova-host.local", "192.0.2.42", "100.64.0.8", "nova.home"]
