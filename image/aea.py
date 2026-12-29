#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Apple Encrypted Archive (AEA1 profile 1) inspection and decryption.

iOS 18 IPSWs ship the root filesystem and SystemOS cryptex as ``*.dmg.aea``
(AEA1 profile 1: symmetric AES-CTR/HMAC, no signature).  The AEA header carries
an unencrypted auth-data blob with the WKMS metadata.  Apple publishes the
unwrapping private key named by ``com.apple.wkms.fcs-key-url``; the symmetric
archive key is HPKE sealed in ``com.apple.wkms.fcs-response`` (RFC 9180
DHKEM(P-256, HKDF-SHA256) / HKDF-SHA256 / AES-256-GCM).

Format references:
  - AEA header/auth-data and profile 1 layout: The Apple Wiki,
    "Apple Encrypted Archive" (magic ``AEA1``, 12-byte header, auth data).
  - HPKE ciphersuite selections: RFC 9180 sections 7.1 (DHKEM P-256), 7.2
    (HKDF-SHA256) and 7.3 (AES-256-GCM).
  - Cluster/segment key derivation labels (``AEA_AMK``, ``AEA_RHEK``,
    ``AEA_CK``, ``AEA_CHEK``, ``AEA_SK``, ``AEA_PAK``) and segment framing:
    public cross-platform AEA format documentation / blacktop/ipsw format
    notes (implementation written independently here).

This module never fetches keys over the network and never prints key material
or PEM contents.  Private inputs are read from explicit paths only.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac as hmac_mod
import json
import os
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

AEA_MAGIC = b"AEA1"
AEA_HEADER_SIZE = 12
PROFILE_SYMMETRIC = 1
MAX_AUTH_DATA_BYTES = 16 * 1024 * 1024
MAX_SEGMENT_SIZE = 64 * 1024 * 1024
MAX_SEGMENTS_PER_CLUSTER = 4096

CHECKSUM_NONE = 0
CHECKSUM_SHA256 = 2
SHA256_SIZE = 32

COMPRESSION_NONE = "-"
COMPRESSION_LZFSE = "e"

# RFC 9180 ciphersuite identifiers.
KEM_DHKEM_P256_HKDF_SHA256 = 0x0010
KDF_HKDF_SHA256 = 0x0001
AEAD_AES_256_GCM = 0x0002

ROOT_HEADER_ENCRYPTED_DATA_SIZE = 48
ROOT_HEADER_SIZE = 48 + 32 + 32  # encrypted data + HMAC + next cluster HMAC
HEADER_KEY_SIZE = 32 + 32 + 16  # MAC key + AES-CTR key + IV


class AeaError(ValueError):
    """A user-facing AEA parsing, key or integrity failure."""


@dataclass(frozen=True)
class AeaHeader:
    profile: int
    scrypt_strength: int
    auth_data_length: int
    auth_data: bytes
    fields: dict[str, bytes]


@dataclass(frozen=True)
class AeaDecryptStats:
    plaintext_size: int
    encrypted_size: int
    segment_size: int
    segments_per_cluster: int
    compression: str
    checksum: str
    clusters: int
    compressed_segments: int
    stored_segments: int
    padding_bytes: int


def _read_exact(stream: BinaryIO, size: int, what: str) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise AeaError(f"truncated AEA: expected {size} bytes of {what}, got {len(data)}")
    return data


def _parse_auth_fields(blob: bytes) -> dict[str, bytes]:
    fields: dict[str, bytes] = {}
    offset = 0
    while offset < len(blob):
        if len(blob) - offset < 4:
            raise AeaError("truncated AEA auth-data entry length")
        (entry_len,) = struct.unpack_from("<I", blob, offset)
        if entry_len < 4 or offset + entry_len > len(blob):
            raise AeaError("invalid AEA auth-data entry length")
        entry = blob[offset + 4: offset + entry_len]
        key, sep, value = entry.partition(b"\0")
        if not sep or not key:
            raise AeaError("malformed AEA auth-data entry")
        try:
            field_name = key.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise AeaError("invalid AEA auth-data key encoding") from exc
        fields[field_name] = value
        offset += entry_len
    return fields


def parse_header(stream: BinaryIO) -> AeaHeader:
    raw = _read_exact(stream, AEA_HEADER_SIZE, "header")
    if raw[:4] != AEA_MAGIC:
        raise AeaError("invalid AEA magic (expected AEA1)")
    profile_and_scrypt = struct.unpack_from("<I", raw, 4)[0]
    profile = profile_and_scrypt & 0xFFFFFF
    scrypt_strength = (profile_and_scrypt >> 24) & 0xFF
    auth_len = struct.unpack_from("<I", raw, 8)[0]
    if auth_len == 0 or auth_len > MAX_AUTH_DATA_BYTES:
        raise AeaError("invalid AEA auth-data length")
    auth_data = _read_exact(stream, auth_len, "auth data")
    fields = _parse_auth_fields(auth_data)
    return AeaHeader(
        profile=profile,
        scrypt_strength=scrypt_strength,
        auth_data_length=auth_len,
        auth_data=auth_data,
        fields=fields,
    )


def inspect_stream(stream: BinaryIO) -> dict:
    header = parse_header(stream)
    return {
        "magic": "AEA1",
        "profile": header.profile,
        "scrypt_strength": header.scrypt_strength,
        "auth_data_length": header.auth_data_length,
        "fields": sorted(header.fields),
        "has_fcs_response": "com.apple.wkms.fcs-response" in header.fields,
        "has_fcs_key_url": "com.apple.wkms.fcs-key-url" in header.fields,
    }


def _hkdf_sha256(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    if not salt:
        salt = b"\0" * 32
    prk = hmac_mod.new(salt, ikm, hashlib.sha256).digest()
    output = b""
    block = b""
    counter = 1
    while len(output) < length:
        block = hmac_mod.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        output += block
        counter += 1
    return output[:length]


def _hpke_labeled_extract(salt: bytes, label: bytes, ikm: bytes, suite_id: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes, hmac

    h = hmac.HMAC(salt if salt else b"\0" * 32, hashes.SHA256())
    h.update(b"HPKE-v1" + suite_id + label + ikm)
    return h.finalize()


def _hpke_labeled_expand(prk: bytes, label: bytes, info: bytes, length: int, suite_id: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes, hmac

    labeled = struct.pack(">H", length) + b"HPKE-v1" + suite_id + label + info
    output = b""
    block = b""
    counter = 1
    while len(output) < length:
        block = hmac_mod.new(prk, block + labeled + bytes([counter]), hashlib.sha256).digest()
        output += block
        counter += 1
    return output[:length]


def unwrap_symmetric_key(fields: dict[str, bytes], pem_bytes: bytes) -> bytes:
    """Unwrap the 32-byte AEA symmetric key from WKMS auth metadata via HPKE."""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise AeaError("AEA key unwrap requires the pinned cryptography package") from exc
    if not isinstance(pem_bytes, (bytes, bytearray)) or not pem_bytes:
        raise AeaError("AEA unwrapping key is empty")
    response_raw = fields.get("com.apple.wkms.fcs-response")
    if response_raw is None:
        raise AeaError("AEA auth data is missing com.apple.wkms.fcs-response")
    if "com.apple.wkms.fcs-key-url" not in fields:
        raise AeaError("AEA auth data is missing com.apple.wkms.fcs-key-url")
    try:
        response = json.loads(response_raw.decode("utf-8"))
        enc = base64.b64decode(response["enc-request"], validate=True)
        wrapped = base64.b64decode(response["wrapped-key"], validate=True)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise AeaError("invalid AEA WKMS fcs-response metadata") from exc
    if len(enc) != 65 or len(wrapped) != 48:
        raise AeaError("invalid AEA WKMS encapsulated/wrapped key length")
    try:
        private_key = serialization.load_pem_private_key(bytes(pem_bytes), password=None)
    except (ValueError, TypeError) as exc:
        raise AeaError("invalid AEA unwrapping private key") from exc
    if not isinstance(private_key, ec.EllipticCurvePrivateKey) or not isinstance(
        private_key.curve, ec.SECP256R1
    ):
        raise AeaError("AEA unwrapping key must be an EC P-256 private key")
    try:
        public_key = private_key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), enc)
        dh = private_key.exchange(ec.ECDH(), peer)
    except ValueError as exc:
        raise AeaError("invalid AEA WKMS encapsulated key") from exc

    kem_suite = b"KEM" + struct.pack(">H", KEM_DHKEM_P256_HKDF_SHA256)
    eae_prk = _hpke_labeled_extract(b"", b"eae_prk", dh, kem_suite)
    shared_secret = _hpke_labeled_expand(
        eae_prk, b"shared_secret", enc + public_key, 32, kem_suite
    )
    hpke_suite = b"HPKE" + struct.pack(
        ">HHH", KEM_DHKEM_P256_HKDF_SHA256, KDF_HKDF_SHA256, AEAD_AES_256_GCM
    )
    psk_id_hash = _hpke_labeled_extract(b"", b"psk_id_hash", b"", hpke_suite)
    info_hash = _hpke_labeled_extract(b"", b"info_hash", b"", hpke_suite)
    context = bytes([0]) + psk_id_hash + info_hash
    secret = _hpke_labeled_extract(shared_secret, b"secret", b"", hpke_suite)
    key = _hpke_labeled_expand(secret, b"key", context, 32, hpke_suite)
    nonce = _hpke_labeled_expand(secret, b"base_nonce", context, 12, hpke_suite)
    try:
        symmetric_key = AESGCM(key).decrypt(nonce, wrapped, None)
    except Exception as exc:  # InvalidTag without leaking key material
        raise AeaError("AEA key unwrap failed (wrong key or corrupted metadata)") from exc
    if len(symmetric_key) != 32:
        raise AeaError("AEA unwrapped key has invalid length")
    return symmetric_key


def _aes_ctr(key: bytes, iv: bytes, data: bytes) -> bytes:
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise AeaError("AEA decryption requires the pinned cryptography package") from exc
    decryptor = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
    return decryptor.update(data) + decryptor.finalize()


def _keyed_hmac(key: bytes, data: bytes, salt: bytes = b"") -> bytes:
    mac = hmac_mod.new(key, digestmod=hashlib.sha256)
    if salt:
        mac.update(salt)
    mac.update(data)
    mac.update(struct.pack("<Q", len(salt)))
    return mac.digest()


def _split_header_key(material: bytes) -> tuple[bytes, bytes, bytes]:
    if len(material) != HEADER_KEY_SIZE:
        raise AeaError("invalid AEA derived key material length")
    return material[:32], material[32:64], material[64:80]


def _lzfse_decompress(data: bytes, expected_size: int) -> bytes:
    try:
        import lzfse  # type: ignore
    except ImportError as exc:
        raise AeaError(
            "LZFSE-compressed AEA segment requires the pinned lzfse Python module"
        ) from exc
    try:
        out = lzfse.decompress(data)
    except Exception as exc:
        raise AeaError(f"LZFSE decompression failed: {exc}") from exc
    if len(out) != expected_size:
        raise AeaError(
            f"LZFSE segment size mismatch: got {len(out)}, expected {expected_size}"
        )
    return out


def decrypt_stream(
    stream: BinaryIO,
    output_path: Path,
    pem_bytes: bytes,
    *,
    progress=None,
) -> AeaDecryptStats:
    """Decrypt an AEA1 profile-1 stream to ``output_path`` atomically."""
    header = parse_header(stream)
    if header.profile != PROFILE_SYMMETRIC:
        raise AeaError(
            f"unsupported AEA profile {header.profile} (expected {PROFILE_SYMMETRIC})"
        )
    symmetric_key = unwrap_symmetric_key(header.fields, pem_bytes)
    main_salt = _read_exact(stream, 32, "main salt")
    main_key = _hkdf_sha256(
        symmetric_key,
        main_salt,
        b"AEA_AMK" + struct.pack("<I", header.profile),
        32,
    )
    root_blob = _read_exact(stream, ROOT_HEADER_SIZE, "root header")
    root_hmac = root_blob[:32]
    root_data = root_blob[32:32 + ROOT_HEADER_ENCRYPTED_DATA_SIZE]
    cluster_mac = root_blob[80:112]
    root_hk = _split_header_key(
        _hkdf_sha256(main_key, b"", b"AEA_RHEK", HEADER_KEY_SIZE)
    )
    expected_hmac = _keyed_hmac(root_hk[0], root_data, cluster_mac + header.auth_data)
    if not hmac_mod.compare_digest(expected_hmac, root_hmac):
        raise AeaError("AEA root header HMAC verification failed")
    root_plain = _aes_ctr(root_hk[1], root_hk[2], root_data + header.auth_data)
    file_size, encrypted_size, segment_size, segments_per_cluster = struct.unpack_from(
        "<QQII", root_plain, 0
    )
    compression_byte = root_plain[24]
    checksum_type = root_plain[25]
    try:
        compression = chr(compression_byte)
    except ValueError as exc:
        raise AeaError("invalid AEA compression type") from exc
    if file_size == 0 or file_size > (1 << 40):
        raise AeaError("invalid AEA root header file size")
    if segment_size == 0 or segment_size > MAX_SEGMENT_SIZE:
        raise AeaError("invalid AEA segment size")
    if segments_per_cluster == 0 or segments_per_cluster > MAX_SEGMENTS_PER_CLUSTER:
        raise AeaError("invalid AEA segments-per-cluster value")
    if compression not in (COMPRESSION_NONE, COMPRESSION_LZFSE):
        raise AeaError(
            f"unsupported AEA compression type {compression!r} "
            f"(supported: {COMPRESSION_NONE!r}, {COMPRESSION_LZFSE!r})"
        )
    if checksum_type not in (CHECKSUM_NONE, CHECKSUM_SHA256):
        raise AeaError(
            f"unsupported AEA checksum type {checksum_type} "
            f"(supported: {CHECKSUM_NONE}, {CHECKSUM_SHA256})"
        )
    checksum_size = SHA256_SIZE if checksum_type == CHECKSUM_SHA256 else 0
    segment_header_size = 8 + checksum_size

    output_path = Path(output_path)
    tmp_path = output_path.with_name(output_path.name + ".partial")
    if tmp_path.exists():
        tmp_path.unlink()
    total = 0
    clusters = 0
    compressed_segments = 0
    stored_segments = 0
    try:
        with tmp_path.open("wb") as out:
            while total < file_size:
                cluster_key = _hkdf_sha256(
                    main_key, b"", b"AEA_CK" + struct.pack("<I", clusters), 32
                )
                chk_mac, chk_key, chk_iv = _split_header_key(
                    _hkdf_sha256(cluster_key, b"", b"AEA_CHEK", HEADER_KEY_SIZE)
                )
                encrypted_headers = _read_exact(
                    stream,
                    segment_header_size * segments_per_cluster,
                    "cluster segment headers",
                )
                next_cluster_mac = _read_exact(stream, 32, "next cluster HMAC")
                segment_macs = _read_exact(
                    stream, 32 * segments_per_cluster, "segment HMACs"
                )
                salt = next_cluster_mac + segment_macs
                expected = _keyed_hmac(chk_mac, encrypted_headers, salt)
                if not hmac_mod.compare_digest(expected, cluster_mac):
                    raise AeaError(
                        f"AEA cluster {clusters} header HMAC verification failed"
                    )
                decrypted_headers = _aes_ctr(chk_key, chk_iv, encrypted_headers)
                for seg_index in range(segments_per_cluster):
                    header_off = seg_index * segment_header_size
                    decompressed_size, compressed_size = struct.unpack_from(
                        "<II", decrypted_headers, header_off
                    )
                    if decompressed_size == 0:
                        continue
                    checksum = decrypted_headers[
                        header_off + 8: header_off + 8 + checksum_size
                    ]
                    max_compressed_size = segment_size + max(1024, segment_size // 4)
                    if compressed_size == 0 or compressed_size > max_compressed_size:
                        raise AeaError(
                            f"invalid AEA segment compressed size at cluster {clusters}"
                        )
                    segment_data = _read_exact(
                        stream, compressed_size, "encrypted segment data"
                    )
                    seg_mac, seg_key, seg_iv = _split_header_key(
                        _hkdf_sha256(
                            cluster_key,
                            b"",
                            b"AEA_SK" + struct.pack("<I", seg_index),
                            HEADER_KEY_SIZE,
                        )
                    )
                    expected_seg_mac = _keyed_hmac(seg_mac, segment_data)
                    stored_mac = segment_macs[seg_index * 32: (seg_index + 1) * 32]
                    if not hmac_mod.compare_digest(expected_seg_mac, stored_mac):
                        raise AeaError(
                            f"AEA cluster {clusters} segment {seg_index} HMAC verification failed"
                        )
                    plain = _aes_ctr(seg_key, seg_iv, segment_data)
                    if decompressed_size == compressed_size:
                        stored_segments += 1
                    elif compression == COMPRESSION_NONE:
                        raise AeaError("AEA segment size mismatch with no compression")
                    else:
                        compressed_segments += 1
                        plain = _lzfse_decompress(plain, decompressed_size)
                    if checksum_type == CHECKSUM_SHA256:
                        if hashlib.sha256(plain).digest() != checksum:
                            raise AeaError(
                                f"AEA checksum mismatch at cluster {clusters} segment {seg_index}"
                            )
                    if total + len(plain) > file_size:
                        raise AeaError("AEA decrypted payload exceeds declared file size")
                    out.write(plain)
                    total += len(plain)
                cluster_mac = next_cluster_mac
                clusters += 1
                if progress is not None:
                    progress(total, file_size)
            out.flush()
            os.fsync(out.fileno())
        if total != file_size:
            raise AeaError(
                f"AEA decrypted size mismatch: got {total}, expected {file_size}"
            )
        padding = stream.read()
        padding_bytes = len(padding) if padding else 0
        if padding:
            pad_mac, _pad_key, _pad_iv = _split_header_key(
                _hkdf_sha256(main_key, b"", b"AEA_PAK", HEADER_KEY_SIZE)
            )
            expected_pad = hmac_mod.new(pad_mac, padding, hashlib.sha256).digest()
            if not hmac_mod.compare_digest(expected_pad, cluster_mac):
                raise AeaError("AEA padding HMAC verification failed")
        os.replace(tmp_path, output_path)
    except Exception:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise
    return AeaDecryptStats(
        plaintext_size=file_size,
        encrypted_size=encrypted_size,
        segment_size=segment_size,
        segments_per_cluster=segments_per_cluster,
        compression=compression,
        checksum="sha256" if checksum_type == CHECKSUM_SHA256 else "none",
        clusters=clusters,
        compressed_segments=compressed_segments,
        stored_segments=stored_segments,
        padding_bytes=padding_bytes,
    )


def decrypt_file(input_path: Path, output_path: Path, pem_bytes: bytes) -> AeaDecryptStats:
    with Path(input_path).open("rb") as handle:
        return decrypt_stream(handle, Path(output_path), pem_bytes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect or decrypt Apple AEA1 profile-1 archives (no network access)."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    inspect_p = sub.add_parser("inspect")
    inspect_p.add_argument("--input", required=True)
    inspect_p.add_argument("--json", action="store_true")
    decrypt_p = sub.add_parser("decrypt")
    decrypt_p.add_argument("--input", required=True)
    decrypt_p.add_argument("--output", required=True)
    decrypt_p.add_argument("--key-pem", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "inspect":
            with Path(args.input).open("rb") as handle:
                info = inspect_stream(handle)
            if args.json:
                print(json.dumps(info, sort_keys=True))
            else:
                print(
                    f"AEA1 profile={info['profile']} scrypt={info['scrypt_strength']} "
                    f"auth_data={info['auth_data_length']} fields={','.join(info['fields'])}"
                )
            return 0
        pem = Path(args.key_pem).read_bytes()
        stats = decrypt_file(Path(args.input), Path(args.output), pem)
        print(
            f"decrypted {stats.plaintext_size} bytes in {stats.clusters} clusters "
            f"(compression={stats.compression} checksum={stats.checksum} "
            f"compressed_segments={stats.compressed_segments} "
            f"stored_segments={stats.stored_segments} padding={stats.padding_bytes})"
        )
        return 0
    except AeaError as exc:
        print(f"aea: FAIL: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"aea: FAIL: {exc.strerror or type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
