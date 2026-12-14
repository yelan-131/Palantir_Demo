"""Offline mTLS handshakes with ephemeral credentials and no listening sockets."""
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import shutil
import ssl
import stat
import tempfile
import unittest


spec = spec_from_file_location("pki", Path(__file__).parents[2] / "scripts/cluster_pki.py")
pki = module_from_spec(spec)
spec.loader.exec_module(pki)
NODES = {"a": "10.1.0.11", "b": "10.1.0.12", "c": "10.1.0.13", "dr": "10.2.0.14"}
WRITERS = ["10.3.0.21", "10.3.0.22", "10.3.0.23"]


def handshake(server_dir, client_dir, domain, address, *, client_id=None, server_id=None):
    server_id = server_id or ("etcd-server" if domain == "etcd" else domain)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(server_dir / f"{server_id}.crt", server_dir / f"{server_id}.key")
    if domain != "postgres":
        server.verify_mode = ssl.CERT_REQUIRED
        server.load_verify_locations(server_dir / f"{domain}-ca.crt")
    client = ssl.create_default_context(cafile=client_dir / f"{domain}-ca.crt")
    if client_id == "rest.pem":
        client.load_cert_chain(client_dir / client_id)
    elif client_id:
        client.load_cert_chain(client_dir / f"{client_id}.crt", client_dir / f"{client_id}.key")
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    left = client.wrap_bio(incoming, outgoing, server_hostname=address)
    right = server.wrap_bio(outgoing, incoming, server_side=True)
    for _ in range(12):
        try:
            left.do_handshake()
            right.do_handshake()
            return
        except ssl.SSLWantReadError:
            try:
                right.do_handshake()
            except ssl.SSLWantReadError:
                pass
    raise AssertionError("TLS handshake did not converge")


@unittest.skipUnless(shutil.which("openssl"), "Cluster issuance host needs the OpenSSL CLI")
class ClusterPkiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = tempfile.TemporaryDirectory()
        cls.addClassCleanup(source.cleanup)
        cls.root = Path(source.name)
        pki.issue(cls.root, NODES, WRITERS)
        cls.a, cls.b, cls.dr = (cls.root / name / "pki" for name in ("a", "b", "dr"))

    def test_domain_separation_and_no_authority_keys_in_node_tree(self):
        private_keys = set()
        for directory in [self.root / "authority", *(self.root / n / "pki" for n in NODES)]:
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            for path in directory.iterdir():
                if path.suffix == ".crt":
                    self.assertFalse(b"PRIVATE KEY" in path.read_bytes())
                    continue
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                if path.suffix == ".key":
                    self.assertEqual(directory.name == "authority", path.name.endswith("-ca.key"))
                    fingerprint = hashlib.sha256(path.read_bytes()).digest()
                    self.assertNotIn(fingerprint, private_keys)
                    private_keys.add(fingerprint)
        self.assertEqual(len(private_keys), 4 + 3 * 5 + 3)
        self.assertFalse(any(self.dr.glob("peer*")))
        self.assertFalse(any(self.dr.glob("etcd-server*")))

    def test_peer_and_rest_mutual_authentication(self):
        handshake(self.a, self.b, "peer", NODES["a"], client_id="peer")
        handshake(self.b, self.a, "peer", "b", client_id="peer")
        handshake(self.dr, self.b, "rest", "dr", client_id="rest.pem")
        handshake(self.b, self.dr, "rest", NODES["b"], client_id="rest")
        with self.assertRaises(ssl.SSLError):
            handshake(self.a, self.b, "rest", "a")
        with self.assertRaises(ssl.SSLError):
            handshake(self.a, self.b, "peer", NODES["a"], client_id="etcd-client")
        with self.assertRaises(ssl.SSLError):
            handshake(self.a, self.b, "rest", NODES["b"], client_id="rest")

    def test_etcd_gateway_can_dial_itself_but_remote_client_cannot_serve(self):
        handshake(self.a, self.dr, "etcd", NODES["a"], client_id="etcd-client")
        handshake(self.a, self.a, "etcd", NODES["a"], client_id="etcd-server")
        with self.assertRaises(ssl.SSLError):
            handshake(self.dr, self.b, "etcd", NODES["dr"], client_id="etcd-client", server_id="etcd-client")

    def test_writer_passthrough_and_unknown_san(self):
        for name, host in NODES.items():
            for target in [host, *WRITERS]:
                handshake(self.root / name / "pki", self.a, "postgres", target)
        with self.assertRaises(ssl.SSLError):
            handshake(self.b, self.a, "postgres", "10.1.0.101")

    def test_reissue_keeps_trust_but_replaces_private_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            new = Path(temp)
            pki.issue(new, NODES, WRITERS, authority=self.root / "authority")
            self.assertFalse((new / "authority").exists())
            updated = new / "a" / "pki"
            for key in updated.glob("*.key"):
                self.assertFalse(key.read_bytes() == (self.a / key.name).read_bytes())
            handshake(updated, self.b, "peer", NODES["a"], client_id="peer")
            handshake(self.dr, updated, "rest", "dr", client_id="rest.pem")
            handshake(updated, self.b, "postgres", WRITERS[0])

    def test_no_overwrites_and_reject_input_injection(self):
        with self.assertRaises(ValueError):
            pki.issue(self.root, NODES, WRITERS)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for unsafe in ("../escape", "authority", "foo\nDNS:extra", "a/b", "x" * 64):
                with self.assertRaises(ValueError):
                    pki.issue(root, {**NODES, unsafe: "10.1.1.1"}, WRITERS)
            with self.assertRaises(ValueError):
                pki.issue(root, NODES, [*WRITERS[:2], "10.3.0.23,DNS:extra"])
            with self.assertRaises(ValueError):
                pki.issue(root, NODES, [*WRITERS, WRITERS[0]])
            self.assertFalse(any(root.iterdir()))
            root.chmod(0o755)
            with self.assertRaises(ValueError):
                pki.issue(root, NODES, WRITERS)

    def test_unsafe_authority_input_cannot_publish_node_files(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as ca_tmp:
            root, ca = Path(tmp), Path(ca_tmp)
            (ca / "peer-ca.key").symlink_to(self.root / "authority" / "peer-ca.key")
            with self.assertRaises(ValueError):
                pki.issue(root, NODES, WRITERS, authority=ca)
            self.assertFalse(any(root.iterdir()))
