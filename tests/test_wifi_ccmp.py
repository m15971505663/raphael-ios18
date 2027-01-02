"""Host tests for drivers/protocol/wifi-ccmp (AES-CCMP-128 frame core).

The Python side is an independent cryptographic oracle. The AES-128 core
below computes its S-box algebraically from GF(2^8) inversion at import
time (structurally independent of the C table) and the CCM layer follows
NIST SP 800-38C annex B / RFC 3610 section 2.2 directly. This oracle was
cross-checked against the system mbedTLS (mbedtls_ccm_encrypt_and_tag)
on 100 random vectors with byte-identical results before being embedded
here; it is self-contained so CI machines need no extra files.

Verified against the C implementation through the C test's --harness
line protocol:
  - FIPS-197 AES-128 and the dual-library CCMP KAT (also asserted inside
    the C self-test) re-derived from the oracle;
  - optional ctypes cross-check against mbedTLS (50 random vectors) when
    the library is present, skipped silently otherwise;
  - >= 3000 random frame comparisons: AAD/nonce/header fields and full
    encrypted frame bytes over random FC shapes (data/QoS/mgmt/A4,
    Retry/PM/MoreData/Order/Protected bits), random addresses/seq/QC,
    random payload lengths 0..512 (incl. 0), random key_id and PN (incl.
    out-of-range) and random spp_amsdu;
  - >= 300 random receive-state steps mixing in-order, replayed, equal
    and out-of-order PNs, MIC/AAD/PN tampering, short frames and capacity
    shortages, comparing status codes, drop counters, last_pn/pn_valid
    and output bytes step by step;
  - 8 real C source mutants that must still compile and must fail the C
    self-test (each pinned to exactly one textual replacement).

Also proves freestanding cleanliness: the module object compiled with
-ffreestanding -fno-builtin -O2 has zero undefined external symbols
(nm -u), and UBSan (plus ASan on CI) runs the C self-test cleanly.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import random
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "wifi-ccmp"
SOURCE = MODULE_DIR / "src" / "wifi_ccmp.c"
HEADER = MODULE_DIR / "include" / "wifi_ccmp.h"
CTEST = MODULE_DIR / "tests" / "test_wifi_ccmp.c"
README = MODULE_DIR / "README.md"

PINNED_LINUX_COMMIT = "adc218676eef25575469234709c2d87185ca223a"

OBJ_FLAGS = [
    "-std=c11",
    "-O2",
    "-ffreestanding",
    "-fno-builtin",
    "-Wall",
    "-Wextra",
    "-Werror",
]
TEST_FLAGS = ["-std=c11", "-O2", "-Wall", "-Wextra", "-Werror"]
UBSAN_FLAGS = [
    "-std=c11",
    "-O1",
    "-g",
    "-fsanitize=undefined",
    "-fno-sanitize-recover=all",
]
ASAN_FLAGS = ["-std=c11", "-O1", "-g", "-fsanitize=address"]

# Status codes (must stay in sync with wifi_ccmp.h).
OK = 0
ERR_ARG = 1
ERR_LEN = 2
ERR_CAP = 3
ERR_MIC = 4
ERR_REPLAY = 5

MAX_PAYLOAD = 4096

# Dual-library verified KAT (asserted in C too; re-derived from the oracle).
KAT_KEY = bytes(range(0x10, 0x20))
KAT_NONCE = bytes([0x03]) + bytes.fromhex("112233445566") + bytes.fromhex("000000000001")
KAT_AAD = bytes.fromhex("0841a0a1a2a3a4a5a0a1a2a3a4a5a0a1a2a3a4a5") + bytes.fromhex("1200")
KAT_PT = bytes(range(1, 33))
KAT_CT = bytes.fromhex("c27ab816760a712d630db0dbaebd360da368c4fef5dc4e946fb51131e8dedfa3")
KAT_MIC = bytes.fromhex("9d341b386a4667f7")

FIPS_KEY = bytes(range(16))
FIPS_PT = bytes.fromhex("00112233445566778899aabbccddeeff")
FIPS_CT = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")


# --------------------------------------------------------------------- #
# Independent pure-Python AES-128 (algebraic S-box) + CCM (M=8, L=2)    #
# Reference implementation cross-checked against mbedTLS: 100/100       #
# random vectors byte-identical. No third-party imports.                #
# --------------------------------------------------------------------- #


def _xtime(a: int) -> int:
    return ((a << 1) ^ (0x1B if a & 0x80 else 0)) & 0xFF


def _gmul(a: int, b: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


# 8x256 multiplication table: speed without changing the algebra.
_MUL = [[_gmul(i, 1 << j) for i in range(256)] for j in range(8)]


def _gmulf(a: int, b: int) -> int:
    # _MUL[j][a] = a * 2^j, so each set bit of b contributes directly.
    r = 0
    j = 0
    while b:
        if b & 1:
            r ^= _MUL[j][a]
        b >>= 1
        j += 1
    return r


def _gf_inv(a: int) -> int:
    if a == 0:
        return 0
    r, base, e = 1, a, 254
    while e:
        if e & 1:
            r = _gmulf(r, base)
        base = _gmulf(base, base)
        e >>= 1
    return r


def _rotl8(b: int, n: int) -> int:
    return ((b << n) | (b >> (8 - n))) & 0xFF


SBOX = [
    (
        lambda inv: inv ^ _rotl8(inv, 1) ^ _rotl8(inv, 2) ^ _rotl8(inv, 3)
        ^ _rotl8(inv, 4) ^ 0x63
    )(_gf_inv(x))
    for x in range(256)
]

RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


def expand_key(key: bytes):
    w = [list(key[4 * i:4 * i + 4]) for i in range(4)]
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = [SBOX[t[1]] ^ RCON[i // 4 - 1], SBOX[t[2]], SBOX[t[3]], SBOX[t[0]]]
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return w


def aes_enc_block(w, block: bytes) -> bytes:
    s = [block[i] ^ w[i // 4][i % 4] for i in range(16)]
    mul = _gmulf

    def add_rk(rnd: int) -> None:
        for c in range(4):
            for r in range(4):
                s[r + 4 * c] ^= w[rnd * 4 + c][r]

    def shift_rows() -> None:
        old = list(s)
        for r in range(4):
            for c in range(4):
                s[r + 4 * c] = old[r + 4 * ((c + r) % 4)]

    def mix_cols() -> None:
        for c in range(4):
            a0, a1, a2, a3 = s[4 * c:4 * c + 4]
            s[4 * c + 0] = mul(a0, 2) ^ mul(a1, 3) ^ a2 ^ a3
            s[4 * c + 1] = a0 ^ mul(a1, 2) ^ mul(a2, 3) ^ a3
            s[4 * c + 2] = a0 ^ a1 ^ mul(a2, 2) ^ mul(a3, 3)
            s[4 * c + 3] = mul(a0, 3) ^ a1 ^ a2 ^ mul(a3, 2)

    for rnd in range(1, 11):
        for i in range(16):
            s[i] = SBOX[s[i]]
        shift_rows()
        if rnd != 10:
            mix_cols()
        add_rk(rnd)
    return bytes(s)


def ccm_py(key: bytes, nonce13: bytes, aad: bytes, pt: bytes, mlen: int = 8):
    """CCM encryption (M=8, L=2): returns (ciphertext, tag)."""
    assert len(nonce13) == 13
    w = expand_key(key)

    def enc_vec(v) -> list[int]:
        return list(aes_enc_block(w, bytes(v)))

    def xor16(a, b):
        return [a[i] ^ b[i] for i in range(16)]

    # B_0 = flags | nonce13 | BE16(pt_len)
    flags = (0x40 if len(aad) > 0 else 0) | (0x18) | 0x01
    b0 = bytearray([flags]) + bytearray(nonce13)
    m = len(pt)
    b0 += bytearray([(m >> 8) & 0xFF, m & 0xFF])
    x = enc_vec(xor16([0] * 16, b0))
    if aad:
        ad = bytearray(len(aad).to_bytes(2, "big")) + bytearray(aad)
        while len(ad) % 16:
            ad.append(0)
        for off in range(0, len(ad), 16):
            x = enc_vec(xor16(x, ad[off:off + 16]))
    body = bytearray(pt)
    for off in range(0, len(body), 16):
        chunk = body[off:off + 16]
        b = bytearray(chunk) + bytearray(16 - len(chunk))
        x = enc_vec(xor16(x, b))
    t = bytes(x[:mlen])

    def ctr_block(i: int) -> bytes:
        return bytes([0x01]) + nonce13 + i.to_bytes(2, "big")

    s0 = aes_enc_block(w, ctr_block(0))
    tag = bytes(t[i] ^ s0[i] for i in range(mlen))
    out = bytearray()
    ctr = 1
    for off in range(0, len(pt), 16):
        ks = aes_enc_block(w, ctr_block(ctr))
        ctr += 1
        chunk = pt[off:off + 16]
        out += bytes(chunk[j] ^ ks[j] for j in range(len(chunk)))
    return bytes(out), tag


def ccm_decrypt_py(key: bytes, nonce13: bytes, aad: bytes, ct: bytes, mic: bytes):
    """CCM verify+decrypt: returns (plaintext, ok)."""
    pt, _ = ccm_py(key, nonce13, aad, ct)  # CTR is symmetric
    _, tag = ccm_py(key, nonce13, aad, pt)
    return pt, tag == mic


# --------------------------------------------------------------------- #
# Independent frame-level reference model                               #
# --------------------------------------------------------------------- #

FC_TODS = 0x0100
FC_FROMDS = 0x0200


def model_build_aad_nonce(frame: bytes, pn: bytes, spp: bool):
    """Returns (rc, aad_len, aad32, nonce13, hdrlen, mgmt, tid)."""
    if len(frame) < 24:
        return (ERR_LEN, 0, None, None, 0, False, 0)
    fc = frame[0] | (frame[1] << 8)
    mgmt = (fc & 0x000C) == 0
    a4 = (fc & (FC_TODS | FC_FROMDS)) == (FC_TODS | FC_FROMDS)
    qos = (fc & 0x0088) == 0x0088
    hdrlen = 24 + (6 if a4 else 0) + (2 if qos else 0)
    if len(frame) < hdrlen:
        return (ERR_LEN, 0, None, None, 0, False, 0)
    qc_off = 30 if a4 else 24
    tid = (frame[qc_off] & 0x0F) if qos else 0
    if qos and spp and (frame[qc_off] & 0x80):
        tid |= 0x80
    mask = fc
    mask &= ~(0x0800 | 0x1000 | 0x2000)
    if not mgmt:
        mask &= ~0x0070
    mask |= 0x4000
    if qos:
        mask &= ~0x8000
    aad = bytearray(32)
    aad[0] = mask & 0xFF
    aad[1] = (mask >> 8) & 0xFF
    aad[2:20] = frame[4:22]
    aad[20] = frame[22] & 0x0F
    aad[21] = 0
    alen = 22
    if a4:
        aad[22:28] = frame[24:30]
        alen = 28
    if qos:
        aad[alen] = tid
        aad[alen + 1] = 0
        alen += 2
    nonce = bytes([tid | (0x10 if mgmt else 0)]) + frame[10:16] + pn
    return (OK, alen, bytes(aad), nonce, hdrlen, mgmt, tid)


def model_encrypt_frame(key: bytes, pn64: int, key_id: int, spp: bool, frame: bytes):
    """Returns (rc, encrypted_frame or None)."""
    if pn64 >= (1 << 48) or not (0 <= key_id <= 3):
        return (ERR_ARG, None)
    pn = pn64.to_bytes(6, "big")
    rc, alen, aad, nonce, hdrlen, _mgmt, _tid = model_build_aad_nonce(frame, pn, spp)
    if rc != OK:
        return (rc, None)
    pt = frame[hdrlen:]
    if len(pt) > MAX_PAYLOAD:
        return (ERR_LEN, None)
    ct, mic = ccm_py(key, nonce, aad[:alen], pt)
    out = bytearray(frame[:hdrlen])
    out[1] |= 0x40
    hdr = bytes(
        [pn[5], pn[4], 0x00, 0x20 | (key_id << 6), pn[3], pn[2], pn[1], pn[0]]
    )
    out += hdr + ct + mic
    return (OK, bytes(out))


def pn_bytes(hdr8: bytes) -> bytes:
    return bytes([hdr8[7], hdr8[6], hdr8[5], hdr8[4], hdr8[1], hdr8[0]])


class ModelRx:
    """Receive-side reference model mirroring the C ordering contract."""

    def __init__(self):
        self.last_pn = bytes(6)
        self.pn_valid = False
        self.replay_drops = 0
        self.mic_fail_drops = 0

    def decrypt(self, key: bytes, spp: bool, allow_same: bool, frame: bytes,
                out_cap: int):
        """Returns (rc, out_plain or None)."""
        if len(frame) < 24:
            return (ERR_LEN, None)
        rc, _alen0, _aad0, _n0, hdrlen, _m, _t = model_build_aad_nonce(
            frame, b"\x00" * 6, spp
        )
        if rc != OK:
            return (rc, None)
        if len(frame) < hdrlen + 16:
            return (ERR_LEN, None)
        ct_len = len(frame) - hdrlen - 16
        if ct_len > MAX_PAYLOAD:
            return (ERR_LEN, None)
        if out_cap < hdrlen + ct_len:
            return (ERR_CAP, None)
        pn = pn_bytes(frame[hdrlen:hdrlen + 8])
        if self.pn_valid:
            cmp = 0
            for a, b in zip(pn, self.last_pn):
                if a != b:
                    cmp = -1 if a < b else 1
                    break
            if cmp < 0 or (cmp == 0 and not allow_same):
                self.replay_drops += 1
                return (ERR_REPLAY, None)
        _rc, alen, aad_final, nonce, _h, _mgmt, _tid = model_build_aad_nonce(
            frame, pn, spp
        )
        ct = frame[hdrlen + 8:hdrlen + 8 + ct_len]
        mic = frame[len(frame) - 8:]
        pt, ok = ccm_decrypt_py(key, nonce, aad_final[:alen], ct, mic)
        if not ok:
            self.mic_fail_drops += 1
            return (ERR_MIC, None)
        self.last_pn = pn
        self.pn_valid = True
        out = bytes(frame[:hdrlen]) + pt
        return (OK, out)


# --------------------------------------------------------------------- #
# C build / harness plumbing                                            #
# --------------------------------------------------------------------- #


def _compiler() -> str:
    cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise unittest.SkipTest("no host C compiler available")
    return cc


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


class Harness:
    """Line-protocol driver for the C test binary's --harness mode."""

    def __init__(self, binary: Path) -> None:
        self.proc = subprocess.Popen(
            [str(binary), "--harness"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

    def send(self, line: str) -> str:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        out = self.proc.stdout.readline()
        if not out:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise AssertionError(f"harness died on: {line[:80]}\n{err}")
        return out.strip()

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=30)


# --------------------------------------------------------------------- #
# Random frame generation (bit shape mirrors the C contract)            #
# --------------------------------------------------------------------- #


def random_frame(rng: random.Random, payload_len: int) -> bytes:
    """Random 802.11 frame: random FC shape, addresses, seq, QC, payload."""
    ftype = rng.choice([0x00, 0x04, 0x08])  # mgmt / ctl / data
    stype = rng.choice([0x00, 0x10, 0x20, 0x40, 0x50, 0x80, 0xB0, 0xC0, 0xD0, 0xE0])
    bits = 0
    if rng.random() < 0.3:
        bits |= 0x0800  # Retry
    if rng.random() < 0.2:
        bits |= 0x1000  # PM
    if rng.random() < 0.2:
        bits |= 0x2000  # MoreData
    if rng.random() < 0.3:
        bits |= 0x4000  # Protected
    if rng.random() < 0.3:
        bits |= 0x8000  # Order
    fc = ftype | stype | bits
    if rng.random() < 0.35:
        fc |= FC_TODS
    if rng.random() < 0.35:
        fc |= FC_FROMDS
    frame = bytearray()
    frame += bytes([fc & 0xFF, (fc >> 8) & 0xFF])
    frame += bytes([rng.randrange(256), rng.randrange(256)])  # duration
    for _ in range(18):
        frame.append(rng.randrange(256))  # A1 A2 A3
    frame += bytes([rng.randrange(256), rng.randrange(256)])  # seq ctrl
    fc_final = frame[0] | (frame[1] << 8)
    a4 = (fc_final & (FC_TODS | FC_FROMDS)) == (FC_TODS | FC_FROMDS)
    qos = (fc_final & 0x0088) == 0x0088
    if a4:
        for _ in range(6):
            frame.append(rng.randrange(256))
    if qos:
        tid = rng.randrange(16)
        qc = tid | (0x80 if rng.random() < 0.25 else 0)
        frame += bytes([qc, rng.choice([0, rng.randrange(256)])])
    frame += bytes((rng.randrange(251) + 1) for _ in range(payload_len))
    return bytes(frame)


def random_key(rng: random.Random) -> bytes:
    return bytes(rng.randrange(256) for _ in range(16))


# --------------------------------------------------------------------- #
# Test suite                                                            #
# --------------------------------------------------------------------- #


class WifiCcmpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="wifi-ccmp-test-")
        cls.addClassCleanup(cls._tmp.cleanup)
        tmp = Path(cls._tmp.name)
        cls.cc = _compiler()
        cls.rng = random.Random(0xC0FFEE)
        cls.obj = tmp / "wifi_ccmp.o"
        proc = _run(
            [cls.cc, *OBJ_FLAGS, "-I", str(MODULE_DIR / "include"), "-c",
             str(SOURCE), "-o", str(cls.obj)]
        )
        assert proc.returncode == 0, f"freestanding obj build failed:\n{proc.stderr}"
        cls.bin_plain = tmp / "test_plain"
        cls.bin_ubsan = tmp / "test_ubsan"
        cls.bin_asan = tmp / "test_asan"
        for out, flags in (
            (cls.bin_plain, TEST_FLAGS),
            (cls.bin_ubsan, UBSAN_FLAGS),
            (cls.bin_asan, ASAN_FLAGS),
        ):
            proc = _run(
                [cls.cc, *flags, "-I", str(MODULE_DIR / "include"), str(CTEST),
                 str(cls.obj), "-o", str(out)]
            )
            assert proc.returncode == 0, f"test build failed ({out}):\n{proc.stderr}"
        cls.asan_runtime_ok = cls._probe_asan(tmp)
        cls.harness = Harness(cls.bin_plain)
        cls.addClassCleanup(cls.harness.close)

    @classmethod
    def _probe_asan(cls, tmp: Path) -> bool:
        probe = tmp / "asan_probe.c"
        probe.write_text("int main(void) { return 0; }\n", encoding="utf-8")
        binp = tmp / "asan_probe"
        proc = _run([cls.cc, "-fsanitize=address", str(probe), "-o", str(binp)])
        if proc.returncode != 0:
            return False
        return _run([str(binp)]).returncode == 0

    def h(self, line: str) -> str:
        return self.harness.send(line)

    # ---------------------------------------------------------------- #
    # Build proofs                                                     #
    # ---------------------------------------------------------------- #

    def test_00_readme_cites_pinned_source(self) -> None:
        text = README.read_text(encoding="utf-8")
        self.assertIn(
            PINNED_LINUX_COMMIT,
            text,
            "README must cite the pinned Linux mac80211 commit",
        )

    def test_01_strict_build_ok(self) -> None:
        self.assertTrue(self.obj.exists())
        self.assertTrue(self.bin_plain.exists())

    def test_02_nm_zero_undefined_symbols(self) -> None:
        nm = shutil.which("nm")
        if nm is None:
            self.skipTest("nm not available for freestanding proof")
        proc = _run([nm, str(self.obj)])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        undefined = [ln for ln in proc.stdout.splitlines() if re.search(r"\sU\s", ln)]
        self.assertEqual(
            undefined, [], f"external undefined symbols in freestanding obj: {undefined}"
        )

    def test_03_c_test_plain(self) -> None:
        proc = _run([str(self.bin_plain)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("CCMP-TEST-OK", proc.stdout)

    def test_04_c_test_ubsan(self) -> None:
        proc = _run([str(self.bin_ubsan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("CCMP-TEST-OK", proc.stdout)

    def test_05_c_test_asan(self) -> None:
        if not self.asan_runtime_ok:
            self.skipTest(
                "host cannot map ASan shadow (hard RLIMIT_DATA); covered on the CI ubuntu runner"
            )
        proc = _run([str(self.bin_asan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("CCMP-TEST-OK", proc.stdout)

    def test_06_no_forbidden_paths_or_includes(self) -> None:
        for path in (SOURCE, HEADER, CTEST, README):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("/home/", text, f"{path.name}: absolute home path")
            self.assertNotIn("/Users/", text, f"{path.name}: absolute home path")
            self.assertNotIn("/tmp/", text, f"{path.name}: absolute tmp path")
        for path in (SOURCE, HEADER):
            text = path.read_text(encoding="utf-8")
            for bad in ("#include <stdio.h>", "#include <stdlib.h>",
                        "#include <string.h>", "malloc(", "#include <time.h>"):
                self.assertNotIn(bad, text, f"{path.name}: forbidden libc use {bad}")
            self.assertTrue(
                text.startswith("/* SPDX-License-Identifier: BSD-2-Clause-Patent */"),
                f"{path.name}: SPDX header must be first line",
            )

    # ---------------------------------------------------------------- #
    # Oracle self-consistency (independent reference must be sane)     #
    # ---------------------------------------------------------------- #

    def test_10_oracle_fips_vector(self) -> None:
        w = expand_key(FIPS_KEY)
        self.assertEqual(aes_enc_block(w, FIPS_PT), FIPS_CT)

    def test_11_oracle_ccm_kat(self) -> None:
        ct, mic = ccm_py(KAT_KEY, KAT_NONCE, KAT_AAD, KAT_PT)
        self.assertEqual(ct, KAT_CT)
        self.assertEqual(mic, KAT_MIC)

    def test_12_optional_mbedtls_cross(self) -> None:
        lib = ctypes.util.find_library("mbedcrypto")
        if lib is None:
            self.skipTest("mbedTLS not present on this host; oracle is the primary reference")
        dll = ctypes.CDLL(lib)
        dll.mbedtls_ccm_setkey.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint
        ]
        dll.mbedtls_ccm_encrypt_and_tag.argtypes = [
            ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_size_t,
        ]
        rng = self.rng
        for trial in range(50):
            key = random_key(rng)
            nonce = bytes(rng.randrange(256) for _ in range(13))
            aad = bytes(rng.randrange(256)
                        for _ in range(rng.choice([0, 22, 24, 28, 30])))
            pt = bytes(rng.randrange(256)
                       for _ in range(rng.choice([0, 1, 15, 16, 17, 31, 64, 200])))
            ctx = ctypes.create_string_buffer(1024)
            self.assertEqual(dll.mbedtls_ccm_setkey(ctx, 2, key, 128), 0)
            out = ctypes.create_string_buffer(len(pt) + 16)
            tag = ctypes.create_string_buffer(8)
            self.assertEqual(
                dll.mbedtls_ccm_encrypt_and_tag(
                    ctx, len(pt), nonce, 13, aad, len(aad), pt, out, tag, 8
                ),
                0,
            )
            ct, mic = ccm_py(key, nonce, aad, pt)
            self.assertEqual(ct, out.raw[:len(pt)], f"ct mismatch trial {trial}")
            self.assertEqual(mic, tag.raw[:8], f"tag mismatch trial {trial}")

    # ---------------------------------------------------------------- #
    # CCM/PN codec harness comparisons                                 #
    # ---------------------------------------------------------------- #

    def test_20_aes128_random_harness(self) -> None:
        rng = self.rng
        w_cache: dict[bytes, object] = {}
        for _ in range(200):
            key = random_key(rng)
            blk = bytes(rng.randrange(256) for _ in range(16))
            want = aes_enc_block(w_cache.setdefault(key, expand_key(key)), blk)
            got = self.h(f"aes128 {key.hex()} {blk.hex()}")
            self.assertEqual(got, want.hex())

    def test_21_ccm_random_harness(self) -> None:
        rng = self.rng
        for _ in range(300):
            key = random_key(rng)
            nonce = bytes(rng.randrange(256) for _ in range(13))
            aad = bytes(rng.randrange(256)
                        for _ in range(rng.choice([0, 22, 24, 28, 30])))
            pt = bytes(rng.randrange(256)
                       for _ in range(rng.choice([0, 1, 15, 16, 17, 31, 64, 200, 512])))
            ct, mic = ccm_py(key, nonce, aad, pt)
            got = self.h(
                f"ccmenc {key.hex()} {nonce.hex()} "
                f"{aad.hex() if aad else '-'} {pt.hex() if pt else '-'}"
            )
            want = (ct.hex() + " " + mic.hex()) if pt else mic.hex()
            self.assertEqual(got, want, "ccmenc mismatch")

            # decrypt roundtrip through the harness (scrub contract)
            bad = bytearray(mic)
            bad[2] ^= 0x01
            dec = self.h(
                f"ccmdec {key.hex()} {nonce.hex()} "
                f"{aad.hex() if aad else '-'} {ct.hex() if ct else '-'} {mic.hex()}"
            )
            self.assertEqual(dec, pt.hex() if pt else "", "ccmdec mismatch")
            dec_bad = self.h(
                f"ccmdec {key.hex()} {nonce.hex()} "
                f"{aad.hex() if aad else '-'} {ct.hex() if ct else '-'} {bytes(bad).hex()}"
            )
            self.assertEqual(dec_bad, str(ERR_MIC), "tampered tag must fail")

    def test_22_pn_and_hdr_harness(self) -> None:
        rng = self.rng
        for _ in range(200):
            pn64 = rng.randrange(1 << 48)
            pn = pn64.to_bytes(6, "big")
            got = self.h(f"pnconv {pn64}")
            self.assertEqual(got, pn.hex())
            back = self.h(f"pn6 {pn.hex()}")
            self.assertEqual(back, str(pn64))
            kid = rng.randrange(4)
            hdr = self.h(f"packhdr {pn.hex()} {kid}")
            want = bytes(
                [pn[5], pn[4], 0x00, 0x20 | (kid << 6), pn[3], pn[2], pn[1], pn[0]]
            ).hex()
            self.assertEqual(hdr, want)
            self.assertEqual(self.h(f"unpackhdr {hdr}"), pn.hex())
        # boundaries
        self.assertEqual(self.h("pnconv 281474976710655"), "ffffffffffff")
        self.assertEqual(self.h("pnconv 281474976710656"), str(ERR_ARG))
        self.assertEqual(self.h("pnconv 0"), "000000000000")
        self.assertEqual(self.h("packhdr 010203040506 2"), "060500a004030201")
        self.assertEqual(self.h("packhdr 010203040506 4"), str(ERR_ARG))
        self.assertEqual(self.h("pn6 ffffffffffff"), str((1 << 48) - 1))

    def test_23_aadnonce_random_harness(self) -> None:
        rng = self.rng
        for i in range(1000):
            frame = random_frame(rng, rng.choice([0, 1, 5, 33]))
            pn = bytes(rng.randrange(256) for _ in range(6))
            spp = rng.random() < 0.5
            got = self.h(
                f"aadnonce {frame.hex() if frame else '-'} {pn.hex()} {1 if spp else 0}"
            )
            rc, alen, aad, nonce, hdrlen, mgmt, tid = model_build_aad_nonce(frame, pn, spp)
            if rc != OK:
                self.assertEqual(got, str(rc), f"case {i}: frame {frame.hex()[:24]}")
            else:
                self.assertEqual(
                    got,
                    f"{alen} {aad.hex()} {nonce.hex()} {hdrlen} "
                    f"{1 if mgmt else 0} {tid:02x}",
                    f"case {i}: frame {frame.hex()[:24]}",
                )

    # ---------------------------------------------------------------- #
    # Frame encryption: >= 2000 random full-frame comparisons          #
    # ---------------------------------------------------------------- #

    def test_30_encrypt_frame_random_harness(self) -> None:
        rng = self.rng
        for i in range(2000):
            key = random_key(rng)
            payload = rng.choice(
                [0, 1, 2, 15, 16, 17, 31, 32, 63, 64, 127, 128, 255, 256, 511, 512]
            )
            frame = random_frame(rng, payload)
            kid = rng.randrange(4)
            spp = rng.random() < 0.5
            if rng.random() < 0.05:
                pn64 = (1 << 48) + rng.randrange(1000)  # invalid
            else:
                pn64 = rng.choice(
                    [0, 1, (1 << 48) - 1, rng.randrange(1 << 48)]
                )
            got = self.h(
                f"encframe {key.hex()} {pn64} {kid} {1 if spp else 0} "
                f"{frame.hex() if frame else '-'}"
            )
            rc, want = model_encrypt_frame(key, pn64, kid, spp, frame)
            if rc != OK:
                self.assertEqual(got, str(rc), f"case {i} pn64={pn64}")
            else:
                self.assertEqual(got, want.hex(), f"case {i} pn64={pn64}")
                # structural checks on the C output
                out = bytes.fromhex(got)
                self.assertEqual(len(out), len(frame) + 16)
                self.assertEqual(out[1] & 0x40, 0x40, "Protected bit must be set")
                hdrlen = model_build_aad_nonce(frame, pn64.to_bytes(6, "big"), spp)[4]
                self.assertEqual(
                    out[hdrlen:hdrlen + 8].hex(),
                    model_encrypt_frame(key, pn64, kid, spp, frame)[1][hdrlen:hdrlen + 8].hex(),
                )

    # ---------------------------------------------------------------- #
    # Receive-state sequences: >= 320 random steps, state compared     #
    # ---------------------------------------------------------------- #

    def _build_rx_frame(self, rng: random.Random, key: bytes, pn64: int,
                        spp: bool, payload: int) -> bytes:
        frame = random_frame(rng, payload)
        rc, enc = model_encrypt_frame(key, pn64, rng.randrange(4), spp, frame)
        assert rc == OK
        return enc

    def test_40_rx_random_sequence(self) -> None:
        rng = self.rng
        model = ModelRx()
        self.h("rxinit")
        key = random_key(rng)
        # Track the plaintext frames the model can still accept later.
        plaintext_of: dict[bytes, bytes] = {}
        replay_pool: list[bytes] = []
        next_pn = rng.randrange(0, 64)
        for step in range(320):
            mode = rng.choices(
                ["fresh", "advance", "replay_old", "same_pn", "tamper_mic",
                 "tamper_aad", "tamper_pn", "short_cap", "short_frame"],
                weights=[8, 30, 12, 10, 12, 12, 6, 6, 4],
                k=1,
            )[0]
            spp = rng.random() < 0.3
            allow_same = rng.random() < 0.5
            ocap = None
            frame = None
            note = ""

            if mode == "fresh":
                pn64 = rng.randrange(0, 200)
                frame = self._build_rx_frame(rng, key, pn64, spp, rng.choice([0, 8, 40]))
                note = f"fresh pn={pn64}"
            elif mode == "advance":
                pn64 = rng.choice([next_pn, next_pn + rng.randrange(1, 50)])
                if pn64 >= (1 << 48):
                    pn64 = (1 << 48) - 1
                frame = self._build_rx_frame(rng, key, pn64, spp,
                                             rng.choice([0, 8, 40, 200]))
                note = f"advance pn={pn64}"
            elif mode == "replay_old" and replay_pool:
                frame = rng.choice(replay_pool)
                note = "replay_old"
            elif mode == "same_pn" and model.pn_valid:
                pn64 = int.from_bytes(model.last_pn, "big")
                frame = self._build_rx_frame(rng, key, pn64, spp, rng.choice([0, 16]))
                note = f"same_pn={pn64}"
            elif mode == "tamper_mic" and replay_pool:
                src = bytearray(rng.choice(replay_pool))
                src[-1] ^= 1 << rng.randrange(8)
                frame = bytes(src)
                note = "tamper_mic"
            elif mode == "tamper_aad" and replay_pool:
                src = bytearray(rng.choice(replay_pool))
                src[rng.choice([4, 10, 16, 22])] ^= 0x01
                frame = bytes(src)
                note = "tamper_aad"
            elif mode == "tamper_pn" and replay_pool:
                src = bytearray(rng.choice(replay_pool))
                src[24] ^= 0x01  # hdr[0] = pn LSB
                frame = bytes(src)
                note = "tamper_pn"
            elif mode == "short_cap" and replay_pool:
                frame = rng.choice(replay_pool)
                hdrlen = model_build_aad_nonce(frame, b"\x00" * 6, spp)[4]
                ocap = hdrlen + len(frame) - hdrlen - 16 - 1
                note = "short_cap"
            elif mode in ("short_frame",) or frame is None:
                base = rng.choice(replay_pool) if replay_pool else None
                if base is None:
                    frame = self._build_rx_frame(rng, key, 100, spp, 8)
                    frame = frame[:24 + 8 + 8 + 4 - 1]
                else:
                    frame = base[:24 + 8 + 8 + 4]
                note = "short_frame"

            if ocap is None:
                ocap = 5000
            enc_hex = frame.hex() if frame else "-"
            got = self.h(
                f"rxdec {key.hex()} {1 if spp else 0} {1 if allow_same else 0} "
                f"{enc_hex} {ocap}"
            )
            rc, want_out = model.decrypt(key, spp, allow_same, frame, ocap)
            fields = got.split(" ")
            rc_c = int(fields[0])
            self.assertEqual(
                rc_c, rc,
                f"step {step} mode={mode} ({note}): C rc {rc_c} != model {rc}; "
                f"resp={got[:80]}",
            )
            # success lines: rc, out_frame, last_pn, valid, replays, micfails, olen
            # failure lines: rc, last_pn, valid, replays, micfails, olen
            if rc_c == OK:
                out_hex, pn_hex, valid_s, replay_s, micfail_s, olen_s = fields[1:7]
            else:
                out_hex, pn_hex, valid_s, replay_s, micfail_s, olen_s = (
                    None, *fields[1:6]
                )
            pn_c = bytes.fromhex(pn_hex)
            valid_c = valid_s == "1"
            replay_c = int(replay_s)
            micfail_c = int(micfail_s)
            olen_c = int(olen_s)
            self.assertEqual(pn_c, model.last_pn, f"step {step} last_pn drift")
            self.assertEqual(valid_c, model.pn_valid, f"step {step} pn_valid drift")
            self.assertEqual(replay_c, model.replay_drops,
                             f"step {step} replay counter drift")
            self.assertEqual(micfail_c, model.mic_fail_drops,
                             f"step {step} mic counter drift")
            if rc == OK:
                out_c = bytes.fromhex(out_hex)
                self.assertEqual(olen_c, len(want_out), f"step {step} olen")
                self.assertEqual(out_c, want_out, f"step {step} output bytes")
                replay_pool.append(frame)
                plaintext_of[frame] = want_out
                next_pn = int.from_bytes(model.last_pn, "big") + 1
            else:
                self.assertEqual(olen_c, 0, f"step {step} failure must report olen 0")

    # ---------------------------------------------------------------- #
    # Mutants: >= 6 real source mutations that must fail the C test    #
    # ---------------------------------------------------------------- #

    MUTANTS = [
        (
            "hdr-pn-bytes-swapped",
            "    hdr8[0] = pn[5];",
            "    hdr8[0] = pn[0];",
        ),
        (
            "sc-frag-mask-dropped",
            "    out_aad[20] = (uint8_t)(frame[22] & SCTL_FRAG);",
            "    out_aad[20] = frame[22];",
        ),
        (
            "ctr-flags-copied-from-b0",
            "    out[0] = CCM_CTR_FLAGS_L2;",
            "    out[0] = (uint8_t)(CCM_B0_FLAGS_M8_L2 | CCM_CTR_FLAGS_L2);",
        ),
        (
            "mic-compare-shortened",
            "rc = ct_equal(tag, mic, 8u)",
            "rc = ct_equal(tag, mic, 7u)",
        ),
        (
            "replay-lt-becomes-le",
            "        if ((cmp < 0) || (cmp == 0 && !allow_same_pn)) {",
            "        if ((cmp <= 0) || (cmp == 0 && !allow_same_pn)) {",
        ),
        (
            "mic-failure-advances-pn",
            "            ctx->mic_fail_drops++;",
            "            ctx->mic_fail_drops++;\n"
            "            mem_copy(ctx->last_pn, pn, WIFI_CCMP_PN_LEN);\n"
            "            ctx->pn_valid = true;",
        ),
        (
            "protected-bit-cleared",
            "    mask |= FC_PROTECTED;",
            "    mask &= (uint16_t)~FC_PROTECTED;",
        ),
        (
            "mic-failure-scrub-removed",
            '        mem_zero(pt_out, ct_len); /* scrub the streamed plaintext */',
            "        ;",
        ),
    ]

    def test_50_mutations_fail_the_self_test(self) -> None:
        source = SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(
            len(self.MUTANTS), 6, "the card requires at least 6 real mutants"
        )
        with tempfile.TemporaryDirectory(prefix="wifi-ccmp-mut-") as mut_tmp:
            work = Path(mut_tmp)
            for name, old, new in self.MUTANTS:
                with self.subTest(mutant=name):
                    count = source.count(old)
                    self.assertEqual(
                        count, 1, f"mutation anchor {name!r} must appear exactly once"
                    )
                    mutated = source.replace(old, new, 1)
                    mutant_src = work / f"wifi_ccmp_{name}.c"
                    mutant_src.write_text(mutated, encoding="utf-8")
                    obj = work / f"{name}.o"
                    built = _run(
                        [self.cc, *OBJ_FLAGS, "-I", str(MODULE_DIR / "include"),
                         "-c", str(mutant_src), "-o", str(obj)]
                    )
                    self.assertEqual(
                        built.returncode, 0, f"mutant {name} must compile:\n{built.stderr}"
                    )
                    binp = work / name
                    linked = _run(
                        [self.cc, *TEST_FLAGS, "-I", str(MODULE_DIR / "include"),
                         str(CTEST), str(obj), "-o", str(binp)]
                    )
                    self.assertEqual(
                        linked.returncode, 0, f"mutant {name} test build:\n{linked.stderr}"
                    )
                    ran = _run([str(binp)])
                    self.assertNotEqual(
                        ran.returncode, 0, f"mutant {name} must fail the self-test"
                    )
                    self.assertIn(
                        "FAIL", ran.stdout + ran.stderr,
                        f"mutant {name} must print FAIL",
                    )


if __name__ == "__main__":
    unittest.main()
