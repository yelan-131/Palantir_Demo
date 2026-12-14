"""Offline TLS material for the database cluster. Distribute only each node's pki/."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile


_DOMAINS = ("peer", "etcd", "rest", "postgres")
_LEAF_DAYS = 365
_CONFIG = """[req]
distinguished_name = subject
[subject]
[ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
[leaf]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
"""


def _openssl(*args, output=None):
    # Key material travels through files, never command arguments or diagnostics.
    try:
        process = subprocess.run(["openssl", *args], stdin=subprocess.DEVNULL, check=True,
                                 stdout=output or subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    except subprocess.SubprocessError:
        raise RuntimeError(f"OpenSSL {args[0]} failed during cluster certificate issuance") from None
    return process.stdout


def _private_dir(path: Path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
            or info.st_uid != os.geteuid()):
        raise ValueError("A private, owner-controlled 0700 directory is required")


def _secret(path: Path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def _new_key(path: Path):
    with _secret(path) as output:
        _openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", output=output)


def _serial():
    return "0x" + format(secrets.randbelow(2**159 - 1) + 1, "x")


def _authorities(directory: Path, config: Path, *, create: bool) -> dict[str, bytes]:
    if create:
        directory.mkdir(mode=0o700)
    _private_dir(directory)
    bundles = {}
    public_keys = set()
    for name in _DOMAINS:
        key, cert = directory / f"{name}-ca.key", directory / f"{name}-ca.crt"
        if create:
            _new_key(key)
            _openssl("req", "-new", "-x509", "-sha256", "-days", "3650", "-key", key,
                     "-config", config, "-extensions", "ca", "-set_serial", _serial(),
                     "-subj", f"/CN=cluster-{name}-ca", "-out", cert)
        for path in (key, cert):
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                    or info.st_mode & (0o077 if path == key else 0o022)):
                raise ValueError("Unsafe certificate authority files")
        # Re-encode only the public certificate. A concatenated PEM might also
        # contain a private key and must never be copied as-is to the nodes.
        bundles[name] = _openssl("x509", "-in", cert, "-outform", "PEM")
        public_keys.add(_openssl("x509", "-in", cert, "-pubkey", "-noout"))
        _openssl("x509", "-in", cert, "-checkend", str((_LEAF_DAYS + 1) * 86400), "-noout")
    if len(public_keys) != len(_DOMAINS):
        raise ValueError("Each trust domain needs its own authority")
    return bundles


def _issue_leaf(pki: Path, authority: Path, name: str, address: str, writers: list[str],
                domain: str, stem: str, usages: str, scratch: Path):
    config, request = scratch / "openssl.cnf", scratch / "request.csr"
    key, cert = pki / f"{stem}.key", pki / f"{stem}.crt"
    ips = [address, *writers] if domain == "postgres" else [address]
    names = ",".join([f"DNS:{name}", *(f"IP:{ip}" for ip in dict.fromkeys(ips))])
    config.write_text(_CONFIG + f"extendedKeyUsage = {usages}\nsubjectAltName = {names}\n")
    _new_key(key)
    _openssl("req", "-new", "-sha256", "-key", key, "-subj", f"/CN={name}",
             "-config", config, "-out", request)
    ca = pki / f"{domain}-ca.crt"
    _openssl("x509", "-req", "-sha256", "-days", str(_LEAF_DAYS), "-set_serial", _serial(),
             "-in", request, "-CA", ca, "-CAkey", authority / f"{domain}-ca.key",
             "-extfile", config, "-extensions", "leaf", "-out", cert)
    cert.chmod(0o644)
    for usage in usages.split(","):
        purpose = "sslclient" if usage == "clientAuth" else "sslserver"
        _openssl("verify", "-CAfile", ca, "-purpose", purpose, cert)
    if stem == "rest":
        with _secret(pki / "rest.pem") as output:
            output.write(cert.read_bytes())
            output.write(key.read_bytes())


def issue(root: Path, nodes: dict[str, str], writers: list[str], *, authority: Path | None = None) -> None:
    """Create fresh node keys. The first three inventory entries are etcd voters.

    For renewal, pass a new empty root and the original private authority/
    directory. The original authority stays offline and is never re-exported.
    """
    _private_dir(root)
    if any(root.iterdir()):
        raise ValueError("Refusing to replace existing cluster material")
    if (len(nodes) < 3 or len(set(nodes.values())) != len(nodes)
            or len(writers) != 3 or len(set(writers)) != 3):
        raise ValueError("Expected distinct node addresses and three write endpoints")
    for name in nodes:
        if name == "authority" or not re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", name):
            raise ValueError("Invalid node name")
    for address in (*nodes.values(), *writers):
        if str(ipaddress.IPv4Address(address)) != address:
            raise ValueError("Expected a canonical IPv4 address")
    with tempfile.TemporaryDirectory(dir=root) as temp:
        scratch = Path(temp)
        config = scratch / "openssl.cnf"
        config.write_text(_CONFIG)
        signing = authority or scratch / "authority"
        bundles = _authorities(signing, config, create=authority is None)
        for i, (name, address) in enumerate(nodes.items()):
            (scratch / name).mkdir(mode=0o700)
            pki = scratch / name / "pki"
            pki.mkdir(mode=0o700)
            profiles = [("etcd", "etcd-client", "clientAuth"),
                        ("rest", "rest", "serverAuth,clientAuth"),
                        ("postgres", "postgres", "serverAuth")]
            if i < 3:
                # The /v3 JSON gateway used by Patroni dials local gRPC as a
                # TLS client using the etcd listener's own certificate.
                profiles += [("peer", "peer", "serverAuth,clientAuth"),
                             ("etcd", "etcd-server", "serverAuth,clientAuth")]
            for domain, stem, usage in profiles:
                trust = pki / f"{domain}-ca.crt"
                if not trust.exists():
                    trust.write_bytes(bundles[domain])
                    trust.chmod(0o644)
                _issue_leaf(pki, signing, name, address, writers, domain, stem, usage, scratch)
        if authority is None:
            signing.rename(root / "authority")
        for name in nodes:
            (scratch / name).rename(root / name)
