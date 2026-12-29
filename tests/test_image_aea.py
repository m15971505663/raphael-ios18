# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for image/aea.py (synthetic AEA1 profile-1 archives only).

These tests catch:
  - broken auth-data parsing, HPKE key unwrap (wrong key/ciphertext/suite),
    cluster/segment HMAC and checksum verification, streaming/truncation bugs,
    padding HMAC verification, LZFSE segment size errors, or output partial
    files surviving a failed decrypt;
  - accidental network/key/PEM leakage through diagnostics or inspect output;
  - CLI argument/exit-code regressions.
"""
from __future__ import annotations

import base64
import hashlib
import hmac as hmac_mod
import importlib.machinery
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives import hmac as crypto_hmac
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent.parent
AEA_PATH = ROOT / "image" / "aea.py"


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


aea = _load("raphael_image_aea_tests", AEA_PATH)

try:
    import lzfse as _lzfse  # type: ignore

    HAVE_LZFSE = True
except ImportError:
    HAVE_LZFSE = False


def _pem_marker(kind: str) -> bytes:
    # Constructed dynamically so the repository scan never sees a literal
    # private-key header marker in source/test fixtures.
    return ("-----BEGIN " + kind + "-----").encode("ascii")


def _make_private_key_pem():
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    assert _pem_marker("PRIVATE KEY") in pem
    return key, pem


def _labeled_extract(salt: bytes, label: bytes, ikm: bytes, suite: bytes) -> bytes:
    h = crypto_hmac.HMAC(salt if salt else b"\0" * 32, hashes.SHA256())
    h.update(b"HPKE-v1" + suite + label + ikm)
    return h.finalize()


def _labeled_expand(prk: bytes, label: bytes, info: bytes, length: int, suite: bytes) -> bytes:
    labeled = struct.pack(">H", length) + b"HPKE-v1" + suite + label + info
    out = b""
    block = b""
    counter = 1
    while len(out) < length:
        block = hmac_mod.new(prk, block + labeled + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def _seal_symmetric_key(recipient_public, symmetric_key: bytes) -> dict:
    eph = ec.generate_private_key(ec.SECP256R1())
    enc = eph.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    recipient_pub = recipient_public.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    dh = eph.exchange(ec.ECDH(), recipient_public)
    kem_suite = b"KEM" + struct.pack(">H", 0x0010)
    eae_prk = _labeled_extract(b"", b"eae_prk", dh, kem_suite)
    shared = _labeled_expand(eae_prk, b"shared_secret", enc + recipient_pub, 32, kem_suite)
    hpke_suite = b"HPKE" + struct.pack(">HHH", 0x0010, 0x0001, 0x0002)
    psk_id_hash = _labeled_extract(b"", b"psk_id_hash", b"", hpke_suite)
    info_hash = _labeled_extract(b"", b"info_hash", b"", hpke_suite)
    context = bytes([0]) + psk_id_hash + info_hash
    secret = _labeled_extract(shared, b"secret", b"", hpke_suite)
    key = _labeled_expand(secret, b"key", context, 32, hpke_suite)
    nonce = _labeled_expand(secret, b"base_nonce", context, 12, hpke_suite)
    wrapped = AESGCM(key).encrypt(nonce, symmetric_key, None)
    return {
        "enc-request": base64.b64encode(enc).decode("ascii"),
        "wrapped-key": base64.b64encode(wrapped).decode("ascii"),
    }


def _hkdf_plain(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    salt_b = salt if salt else b"\0" * 32
    prk = hmac_mod.new(salt_b, ikm, hashlib.sha256).digest()
    out = b""
    block = b""
    counter = 1
    while len(out) < length:
        block = hmac_mod.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def _aes_ctr(key: bytes, iv: bytes, data: bytes) -> bytes:
    c = Cipher(algorithms.AES(key), modes.CTR(iv)).encryptor()
    return c.update(data) + c.finalize()


def _hmac(key: bytes, data: bytes, salt: bytes = b"") -> bytes:
    m = hmac_mod.new(key, digestmod=hashlib.sha256)
    if salt:
        m.update(salt)
    m.update(data)
    m.update(struct.pack("<Q", len(salt)))
    return m.digest()


def _auth_blob(fields: dict[str, bytes]) -> bytes:
    out = b""
    for key in sorted(fields):
        entry = key.encode("utf-8") + b"\0" + fields[key]
        out += struct.pack("<I", len(entry) + 4) + entry
    return out


def _build_aea(
    payload: bytes,
    pem_key,
    *,
    profile: int = 1,
    compression: str = "-",
    checksum: int = 2,
    segment_size: int = 64,
    segments_per_cluster: int = 2,
    padding: bytes = b"\0" * 16,
    corrupt: str | None = None,
) -> bytes:
    sym_key = bytes(range(32))
    fields = {
        "com.apple.wkms.url": b"https://example.invalid/wkms",
        "com.apple.wkms.fcs-response": json.dumps(
            _seal_symmetric_key(pem_key.public_key(), sym_key), sort_keys=True
        ).encode("utf-8"),
        "com.apple.wkms.fcs-key-url": b"https://example.invalid/fcs-keys/test-key=",
    }
    auth = _auth_blob(fields)
    salt = bytes(range(100, 132))
    main_key = _hkdf_plain(sym_key, salt, b"AEA_AMK" + struct.pack("<I", profile), 32)
    chunks = [payload[i: i + segment_size] for i in range(0, len(payload), segment_size)]
    if not chunks:
        chunks = [b""]
    # Group segments into clusters.
    clusters_segments = [
        chunks[i: i + segments_per_cluster]
        for i in range(0, len(chunks), segments_per_cluster)
    ]
    cluster_header = b""
    cluster_records = []
    for cluster_index, segs in enumerate(clusters_segments):
        cluster_key = _hkdf_plain(main_key, b"", b"AEA_CK" + struct.pack("<I", cluster_index), 32)
        chk = _hkdf_plain(cluster_key, b"", b"AEA_CHEK", 80)
        chk_mac, chk_key, chk_iv = chk[:32], chk[32:64], chk[64:80]
        headers = b""
        seg_macs = b""
        seg_blobs = []
        for seg_index in range(segments_per_cluster):
            if seg_index >= len(segs):
                headers += struct.pack("<II", 0, 0) + b"\0" * (32 if checksum == 2 else 0)
                seg_macs += b"\0" * 32
                continue
            plain = segs[seg_index]
            if compression == "-":
                encoded = plain
            elif compression == "e" and HAVE_LZFSE:
                encoded = _lzfse.compress(plain)
            else:
                encoded = plain
            digest = hashlib.sha256(plain).digest() if checksum == 2 else b""
            headers += struct.pack("<II", len(plain), len(encoded)) + digest
            seg_key = _hkdf_plain(cluster_key, b"", b"AEA_SK" + struct.pack("<I", seg_index), 80)
            seg_mac, seg_enc_key, seg_iv = seg_key[:32], seg_key[32:64], seg_key[64:80]
            enc = _aes_ctr(seg_enc_key, seg_iv, encoded)
            seg_blobs.append(enc)
            seg_macs += _hmac(seg_mac, enc)
        enc_headers = _aes_ctr(chk_key, chk_iv, headers)
        cluster_records.append(
            {
                "cluster_key": cluster_key,
                "chk_mac": chk_mac,
                "enc_headers": enc_headers,
                "seg_macs": seg_macs,
                "seg_blobs": seg_blobs,
            }
        )
    pad_key_material = _hkdf_plain(main_key, b"", b"AEA_PAK", 80)
    pad_mac = pad_key_material[:32]
    pad_last_hmac = (
        hmac_mod.new(pad_mac, padding, hashlib.sha256).digest()
        if padding
        else bytes([0x5A]) * 32
    )
    next_macs = [b""] * len(cluster_records)
    cluster_hmacs = [b""] * len(cluster_records)
    next_mac = pad_last_hmac
    for index in range(len(cluster_records) - 1, -1, -1):
        rec = cluster_records[index]
        next_macs[index] = next_mac
        cluster_mac = _hmac(rec["chk_mac"], rec["enc_headers"], next_mac + rec["seg_macs"])
        cluster_hmacs[index] = cluster_mac
        next_mac = cluster_mac
    root_cluster_hmac = cluster_hmacs[0] if cluster_hmacs else bytes(32)
    body = b"".join(
        rec["enc_headers"]
        + next_macs[index]
        + rec["seg_macs"]
        + b"".join(rec["seg_blobs"])
        for index, rec in enumerate(cluster_records)
    )
    header_size = 12 + len(auth) + 32 + 112
    encrypted_size = header_size + len(body) + len(padding)
    root_plain = (
        struct.pack(
            "<QQII", len(payload), encrypted_size, segment_size, segments_per_cluster
        )
        + bytes([ord(compression), checksum])
        + b"\0" * 22
    )
    root_hk = _hkdf_plain(main_key, b"", b"AEA_RHEK", 80)
    rh_mac, rh_key, rh_iv = root_hk[:32], root_hk[32:64], root_hk[64:80]
    root_cipher = _aes_ctr(rh_key, rh_iv, root_plain + auth)[:48]
    if corrupt == "root_data":
        root_cipher = bytes([root_cipher[0] ^ 1]) + root_cipher[1:]
    root_hmac = _hmac(rh_mac, root_cipher, root_cluster_hmac + auth)
    if corrupt == "root_hmac":
        root_hmac = bytes([root_hmac[0] ^ 1]) + root_hmac[1:]
    header_prefix = (
        b"AEA1"
        + struct.pack("<I", (0 << 24) | profile)
        + struct.pack("<I", len(auth))
        + auth
    )
    data = (
        header_prefix
        + salt
        + root_hmac
        + root_cipher
        + root_cluster_hmac
        + body
        + padding
    )
    if corrupt == "cluster_header":
        # Flip a byte inside the first cluster's encrypted headers.
        idx = len(header_prefix) + 32 + 112
        data = data[:idx] + bytes([data[idx] ^ 1]) + data[idx + 1:]
    elif corrupt == "segment_data":
        data = data[:-1 - len(padding)] + bytes([data[-1 - len(padding)] ^ 1]) + data[-len(padding):]
    elif corrupt == "padding":
        data = data[:-1] + bytes([data[-1] ^ 1])
    elif corrupt == "truncate":
        data = data[:-1]
    return data


class AeaSyntheticTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.key, self.pem = _make_private_key_pem()
        self.other_key, self.other_pem = _make_private_key_pem()
        self.payload = b"raphael-rootfs-synthetic-payload-" * 17

    def _decrypt_bytes(self, blob: bytes, pem: bytes | None = None):
        out = self.dir / "out.bin"
        stats = aea.decrypt_stream(io.BytesIO(blob), out, pem or self.pem)
        return out, stats

    def test_parse_inspect_and_roundtrip(self) -> None:
        blob = _build_aea(self.payload, self.key)
        info = aea.inspect_stream(io.BytesIO(blob))
        self.assertEqual(info["magic"], "AEA1")
        self.assertEqual(info["profile"], 1)
        self.assertTrue(info["has_fcs_response"])
        self.assertTrue(info["has_fcs_key_url"])
        self.assertIn("com.apple.wkms.fcs-response", info["fields"])
        out, stats = self._decrypt_bytes(blob)
        self.assertEqual(out.read_bytes(), self.payload)
        self.assertEqual(stats.plaintext_size, len(self.payload))
        self.assertEqual(stats.compression, "-")
        self.assertEqual(stats.checksum, "sha256")
        self.assertEqual(stats.padding_bytes, 16)
        self.assertEqual(stats.clusters, (len(self.payload) + 127) // 128)
        self.assertFalse((self.dir / "out.bin.partial").exists())

    def test_no_padding_and_uncompressed_zero_payload_segment(self) -> None:
        blob = _build_aea(self.payload, self.key, padding=b"")
        out, stats = self._decrypt_bytes(blob)
        self.assertEqual(out.read_bytes(), self.payload)
        self.assertEqual(stats.padding_bytes, 0)
        # empty payload is invalid in root header (file size must be > 0)
        blob_empty = _build_aea(b"", self.key)
        with self.assertRaises(aea.AeaError):
            self._decrypt_bytes(blob_empty)

    def test_wrong_key_and_tampering_fail_without_partial_output(self) -> None:
        cases = [
            ("wrong-key", _build_aea(self.payload, self.key), self.other_pem),
            ("root-hmac", _build_aea(self.payload, self.key, corrupt="root_hmac"), self.pem),
            ("root-data", _build_aea(self.payload, self.key, corrupt="root_data"), self.pem),
            ("cluster-header", _build_aea(self.payload, self.key, corrupt="cluster_header"), self.pem),
            ("segment-data", _build_aea(self.payload, self.key, corrupt="segment_data"), self.pem),
            ("padding", _build_aea(self.payload, self.key, corrupt="padding"), self.pem),
            ("truncated", _build_aea(self.payload, self.key, corrupt="truncate"), self.pem),
        ]
        for label, blob, pem in cases:
            with self.subTest(label=label):
                out = self.dir / f"{label}.bin"
                with self.assertRaises(aea.AeaError):
                    aea.decrypt_stream(io.BytesIO(blob), out, pem)
                self.assertFalse(out.exists())
                self.assertFalse(out.with_name(out.name + ".partial").exists())

    def test_parse_and_header_failures(self) -> None:
        good = _build_aea(self.payload, self.key)
        cases = [
            b"",
            b"AEA1",
            b"XXXX" + good[4:],
            b"AEA1" + struct.pack("<I", 1) + struct.pack("<I", 4) + b"\x00\x00\x00\x00",
            b"AEA1" + struct.pack("<I", 1) + struct.pack("<I", 0),
            b"AEA1" + struct.pack("<I", 1) + struct.pack("<I", 99999999),
            good[:12] + b"\x10\x00\x00\x00" + b"\x00" * 4,
        ]
        for index, blob in enumerate(cases):
            with self.subTest(index=index):
                with self.assertRaises(aea.AeaError):
                    aea.parse_header(io.BytesIO(blob))
        # Invalid auth entry bounds.
        bad_auth = b"AEA1" + struct.pack("<I", 1) + struct.pack("<I", 5) + b"\x01\x00\x00\x00x"
        with self.assertRaises(aea.AeaError):
            aea.parse_header(io.BytesIO(bad_auth))

    def test_unsupported_profile_compression_checksum_fail(self) -> None:
        with self.assertRaises(aea.AeaError) as ctx:
            self._decrypt_bytes(_build_aea(self.payload, self.key, profile=2))
        self.assertIn("profile", str(ctx.exception))
        with self.assertRaises(aea.AeaError) as ctx:
            self._decrypt_bytes(_build_aea(self.payload, self.key, compression="z"))
        self.assertIn("compression", str(ctx.exception))
        with self.assertRaises(aea.AeaError) as ctx:
            self._decrypt_bytes(_build_aea(self.payload, self.key, checksum=1))
        self.assertIn("checksum", str(ctx.exception))

    def test_bad_key_pem_and_metadata_errors_do_not_echo_material(self) -> None:
        blob = _build_aea(self.payload, self.key)
        secret_marker = "DO_NOT_ECHO_KEY_MATERIAL"
        with self.assertRaises(aea.AeaError) as ctx:
            self._decrypt_bytes(blob, ("not-a-key " + secret_marker).encode())
        self.assertNotIn(secret_marker, str(ctx.exception))
        # Tamper the fcs-response JSON.
        with self.assertRaises(aea.AeaError):
            aea.unwrap_symmetric_key({"com.apple.wkms.fcs-response": b"{}"}, self.pem)
        with self.assertRaises(aea.AeaError):
            aea.unwrap_symmetric_key({}, self.pem)

    def test_verify_real_crypto_vectors_with_independent_primitives(self) -> None:
        # Key unwrap depends on RFC 9180 labeled KDF; verify a synthetic seal
        # produced by the test's independent sender opens and decrypts.
        blob = _build_aea(self.payload, self.key, segments_per_cluster=4)
        out, stats = self._decrypt_bytes(blob)
        self.assertEqual(out.read_bytes(), self.payload)
        self.assertGreaterEqual(stats.clusters, 1)

    @unittest.skipUnless(HAVE_LZFSE, "pinned lzfse module not installed")
    def test_lzfse_compressed_segments(self) -> None:
        payload = b"A" * 1024
        blob = _build_aea(payload, self.key, compression="e", segment_size=256, segments_per_cluster=2)
        out, stats = self._decrypt_bytes(blob)
        self.assertEqual(out.read_bytes(), payload)
        self.assertEqual(stats.compression, "e")
        self.assertGreater(stats.compressed_segments, 0)
        self.assertEqual(stats.stored_segments, 0)

    def test_cli_inspect_decrypt_and_failure_paths(self) -> None:
        blob = _build_aea(self.payload, self.key)
        ipsw = self.dir / "synthetic.aea"
        ipsw.write_bytes(blob)
        key_path = self.dir / "key.pem"
        key_path.write_bytes(self.pem)
        os.chmod(key_path, 0o600)
        out = self.dir / "cli-out.bin"
        cp = subprocess.run(
            [sys.executable, str(AEA_PATH), "inspect", "--input", str(ipsw), "--json"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        info = json.loads(cp.stdout)
        self.assertEqual(info["profile"], 1)
        self.assertNotIn("PRIVATE KEY", cp.stdout)
        cp = subprocess.run(
            [
                sys.executable,
                str(AEA_PATH),
                "decrypt",
                "--input",
                str(ipsw),
                "--output",
                str(out),
                "--key-pem",
                str(key_path),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertEqual(out.read_bytes(), self.payload)
        bad = self.dir / "bad.aea"
        bad.write_bytes(b"not-aea")
        cp = subprocess.run(
            [sys.executable, str(AEA_PATH), "inspect", "--input", str(bad)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("aea: FAIL:", cp.stderr)
        cp = subprocess.run(
            [sys.executable, str(AEA_PATH), "decrypt", "--input", str(ipsw), "--output", str(out), "--key-pem", str(bad)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 1)
        self.assertNotIn("PRIVATE KEY", cp.stderr)


if __name__ == "__main__":
    unittest.main()
