"""NOVA's own small certificate authority, and the LAN listener's certificate signed by it.

Install `<data_dir>/tls/ca.pem` once on a phone or laptop and NOVA's HTTPS address is trusted there.
The CA key stays in `<data_dir>/tls/` (mode 0600) and is only used to sign NOVA's own certificate.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .config import Config

CA_DAYS = 3650
CERT_DAYS = 397  # the longest life browsers accept for a server certificate
RENEW_DAYS = 30


@dataclass(frozen=True)
class TlsFiles:
    ca: Path
    ca_key: Path
    cert: Path
    key: Path


def files(cfg: Config) -> TlsFiles:
    d = cfg.data_dir / "tls"
    return TlsFiles(d / "ca.pem", d / "ca-key.pem", d / "server.pem", d / "server-key.pem")


def _write_private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(path, 0o600)


def _key_pem(key) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def _make_ca(f: TlsFiles, now: datetime) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"NOVA private CA ({socket.gethostname()})"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "NOVA")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=CA_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                         content_commitment=False, key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    _write_private(f.ca_key, _key_pem(key))
    f.ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def _san(names: list[str]) -> x509.SubjectAlternativeName:
    entries: list[x509.GeneralName] = []
    for name in names:
        try:
            entries.append(x509.IPAddress(ipaddress.ip_address(name)))
        except ValueError:
            entries.append(x509.DNSName(name))
    return x509.SubjectAlternativeName(entries)


def _make_cert(f: TlsFiles, names: list[str], now: datetime) -> None:
    ca_key = serialization.load_pem_private_key(f.ca_key.read_bytes(), password=None)
    ca = x509.load_pem_x509_certificate(f.ca.read_bytes())
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
            .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=CERT_DAYS))
            .add_extension(_san(names), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write_private(f.key, _key_pem(key))
    f.cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (f.cert.parent / "names.json").write_text(json.dumps(names))


def ensure(cfg: Config, names: list[str], now: datetime | None = None) -> TlsFiles:
    """The CA (made once) and a server certificate for `names` (made again when needed)."""
    now = now or datetime.now(timezone.utc)
    f = files(cfg)
    if not (f.ca.exists() and f.ca_key.exists()):
        _make_ca(f, now)
        f.cert.unlink(missing_ok=True)
    renew = not (f.cert.exists() and f.key.exists())
    if not renew:
        try:
            current = x509.load_pem_x509_certificate(f.cert.read_bytes())
            same_names = json.loads((f.cert.parent / "names.json").read_text()) == names
            fresh = current.not_valid_after_utc - now > timedelta(days=RENEW_DAYS)
            renew = not (same_names and fresh)
        except (OSError, ValueError):
            renew = True
    if renew:
        _make_cert(f, names, now)
    return f


def lan_addresses() -> list[str]:
    """This machine's IPv4 addresses other than loopback (from `ip -j -4 addr`)."""
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr", "show"], capture_output=True, text=True, timeout=5).stdout
        found = [a["local"] for iface in json.loads(out) for a in iface.get("addr_info", [])
                 if a.get("local") and not a["local"].startswith("127.")]
    except (OSError, ValueError, subprocess.SubprocessError):
        found = []
    return found


def default_names(extra: list[str] | None = None, addresses: Callable[[], list[str]] = lan_addresses,
                  hostname: str | None = None) -> list[str]:
    host = hostname or socket.gethostname()
    names = [host, f"{host}.local", *addresses(), *(extra or [])]
    return list(dict.fromkeys(n for n in names if n))
