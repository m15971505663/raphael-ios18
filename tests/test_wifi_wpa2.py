"""Host tests for drivers/protocol/wifi-wpa2 (WPA2-PSK four-way handshake).

The Python side is an independent cryptographic oracle built only on the
standard library (hashlib/hmac) plus a pure-Python AES-128 whose S-box is
computed from GF(2^8) inversion at import time (structurally independent of
the C tables). It cross-checks the C implementation through the C test's
--harness line protocol:

  - official vectors re-derived at runtime: SHA-1 (RFC 3174), HMAC-SHA1
    (RFC 2202 cases 1-7), PBKDF2-HMAC-SHA1 (RFC 6070 c=4096), AES-128
    (FIPS-197), RFC 3394 wrap/unwrap round trips;
  - PRF-384/PTK known-answer and symmetry properties over 20 random tuples;
  - a full Python-as-AP 4-way handshake (plain and RFC 3394 encrypted msg3)
    verifying every msg2/msg4 byte and the MIC with hmac;
  - negative cases (MIC tamper, replay counters, ANonce mismatch, idempotent
    msg1 retransmit, unwrap integrity, malformed frames, passphrase rules);
  - 10000 random garbage frames through the parsers and the state machine;
  - 7 real C source mutants that must still compile and must make the C
    self-test fail (each pinned to exactly one textual replacement).

Also proves freestanding cleanliness: the module object compiled with
-ffreestanding -fno-builtin -O2 has zero undefined external symbols (nm -u).
"""
from __future__ import annotations

import hashlib
import hmac as hmac_mod
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "wifi-wpa2"
HEADER = MODULE_DIR / "include" / "wifi_wpa2.h"
SOURCE = MODULE_DIR / "src" / "wifi_wpa2.c"
CTEST = MODULE_DIR / "tests" / "test_wifi_wpa2.c"
README = MODULE_DIR / "README.md"

PINNED_WPA_SUPPLICANT_COMMIT = "d945ddd368085f255e68328f2d3b020ceea359af"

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

# Status codes (must stay in sync with enum wifi_wpa2_status).
OK = 0
ERR_ARGUMENT = 1
ERR_STATE = 2
ERR_FRAME = 3
ERR_VERSION = 4
ERR_TYPE = 5
ERR_KEY_INFO = 6
ERR_REPLAY = 7
ERR_MIC = 8
ERR_ANONCE = 9
ERR_KEY_DATA = 10
ERR_UNWRAP = 11
ERR_GTK = 12
ERR_RNG = 13
ERR_CAPACITY = 14
ERR_KEYS_TAKEN = 15
ERR_NOT_COMPLETE = 16

EV_SEND_MSG2 = 100
EV_SEND_MSG4 = 101

# Shared fixed handshake parameters (must match test_wifi_wpa2.c).
FIX_PMK = bytes(range(32))
FIX_STA_MAC = bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x01])
FIX_AP_MAC = bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x02])
FIX_ANONCE = bytes(range(0x10, 0x30))
FIX_SNONCE = bytes(range(0x40, 0x60))
FIX_GTK = bytes(range(0x60, 0x70))
FIX_REPLAY1 = bytes(range(8))
FIX_REPLAY2 = bytes([0, 1, 2, 3, 4, 5, 6, 8])

RSN_IE = bytes(
    [
        0x30, 0x12, 0x01, 0x00,
        0x00, 0x0F, 0xAC, 0x04,
        0x01, 0x00,
        0x00, 0x0F, 0xAC, 0x04,
        0x01, 0x00,
        0x00, 0x0F, 0xAC, 0x02,
    ]
)
GTK_KDE = bytes([0xDD, 0x14, 0x00, 0x0F, 0xAC, 0x01]) + FIX_GTK
KEYDATA_PLAIN = RSN_IE + GTK_KDE  # 42 bytes

KEY_INFO_MSG1 = 0x008A  # ACK|KEY_TYPE|ver
KEY_INFO_MSG2 = 0x010A  # ver|KEY_TYPE|MIC
KEY_INFO_MSG3 = 0x03CA  # ver|KEY_TYPE|ACK|INSTALL|MIC|SECURE
KEY_INFO_MSG3_NO_SECURE = 0x01CA
KEY_INFO_MSG3_ENCR = 0x13CA  # +ENCR_KEY_DATA


# --------------------------------------------------------------------- #
# Independent pure-Python AES-128 (S-box computed from GF(2^8) inverses) #
# --------------------------------------------------------------------- #


def _gmul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _build_sbox() -> list[int]:
    sbox = []
    for a in range(256):
        b = 0
        if a != 0:
            for x in range(1, 256):
                if _gmul(a, x) == 1:
                    b = x
                    break
        out = 0
        for i in range(8):
            bit = (
                ((b >> i) & 1)
                ^ ((b >> ((i + 4) % 8)) & 1)
                ^ ((b >> ((i + 5) % 8)) & 1)
                ^ ((b >> ((i + 6) % 8)) & 1)
                ^ ((b >> ((i + 7) % 8)) & 1)
                ^ ((0x63 >> i) & 1)
            )
            out |= bit << i
        sbox.append(out)
    return sbox


SBOX = _build_sbox()
INV_SBOX = [0] * 256
for _i, _v in enumerate(SBOX):
    INV_SBOX[_v] = _i
assert SBOX[0x00] == 0x63 and SBOX[0x01] == 0x7C and SBOX[0x53] == 0xED


def _key_expand(key: bytes) -> list[bytes]:
    rcon = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]
    w = [list(key[i * 4 : i * 4 + 4]) for i in range(4)]
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [SBOX[x] for x in t]
            t[0] ^= rcon[i // 4 - 1]
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return [bytes(sum((w[i * 4 + c] for c in range(4)), [])) for i in range(11)]


def _shift_rows(s: list[int], inv: bool = False) -> list[int]:
    out = list(s)
    for r in range(1, 4):
        for c in range(4):
            if inv:
                out[(r + 4 * ((c + r) % 4))] = s[r + 4 * c]
            else:
                out[r + 4 * c] = s[r + 4 * ((c + r) % 4)]
    return out


def aes128_encrypt_block(key: bytes, block: bytes) -> bytes:
    rk = _key_expand(key)
    s = [block[i] ^ rk[0][i] for i in range(16)]
    for rnd in range(1, 10):
        s = [SBOX[x] for x in s]
        s = _shift_rows(s)
        ns = [0] * 16
        for c in range(4):
            a0, a1, a2, a3 = s[4 * c : 4 * c + 4]
            ns[4 * c + 0] = _gmul(a0, 2) ^ _gmul(a1, 3) ^ a2 ^ a3
            ns[4 * c + 1] = a0 ^ _gmul(a1, 2) ^ _gmul(a2, 3) ^ a3
            ns[4 * c + 2] = a0 ^ a1 ^ _gmul(a2, 2) ^ _gmul(a3, 3)
            ns[4 * c + 3] = _gmul(a0, 3) ^ a1 ^ a2 ^ _gmul(a3, 2)
        s = [ns[i] ^ rk[rnd][i] for i in range(16)]
    s = [SBOX[x] for x in s]
    s = _shift_rows(s)
    return bytes(s[i] ^ rk[10][i] for i in range(16))


def aes128_decrypt_block(key: bytes, block: bytes) -> bytes:
    rk = _key_expand(key)
    s = [block[i] ^ rk[10][i] for i in range(16)]
    for rnd in range(9, 0, -1):
        s = _shift_rows(s, inv=True)
        s = [INV_SBOX[x] for x in s]
        s = [s[i] ^ rk[rnd][i] for i in range(16)]
        ns = [0] * 16
        for c in range(4):
            a0, a1, a2, a3 = s[4 * c : 4 * c + 4]
            ns[4 * c + 0] = _gmul(a0, 14) ^ _gmul(a1, 11) ^ _gmul(a2, 13) ^ _gmul(a3, 9)
            ns[4 * c + 1] = _gmul(a0, 9) ^ _gmul(a1, 14) ^ _gmul(a2, 11) ^ _gmul(a3, 13)
            ns[4 * c + 2] = _gmul(a0, 13) ^ _gmul(a1, 9) ^ _gmul(a2, 14) ^ _gmul(a3, 11)
            ns[4 * c + 3] = _gmul(a0, 11) ^ _gmul(a1, 13) ^ _gmul(a2, 9) ^ _gmul(a3, 14)
        s = ns
    s = _shift_rows(s, inv=True)
    s = [INV_SBOX[x] for x in s]
    return bytes(s[i] ^ rk[0][i] for i in range(16))


def rfc3394_wrap(kek: bytes, plaintext: bytes) -> bytes:
    assert len(plaintext) % 8 == 0 and len(plaintext) >= 16
    n = len(plaintext) // 8
    a = b"\xA6" * 8
    r = [plaintext[8 * (i - 1) : 8 * i] for i in range(1, n + 1)]
    for j in range(6):
        for i in range(1, n + 1):
            t = (n * j + i).to_bytes(8, "big")
            blk = aes128_encrypt_block(kek, a + r[i - 1])
            a = bytes(x ^ y for x, y in zip(blk[:8], t))
            r[i - 1] = blk[8:]
    return a + b"".join(r)


# ------------------------------- #
# Independent PRF-384 / PTK model #
# ------------------------------- #


def prf384(key: bytes, label: bytes, data: bytes, out_len: int) -> bytes:
    out = b""
    counter = 0
    while len(out) < out_len:
        out += hmac_mod.new(key, label + data + bytes([counter]), hashlib.sha1).digest()
        counter += 1
    return out[:out_len]


def model_ptk(pmk: bytes, mac1: bytes, mac2: bytes, n1: bytes, n2: bytes) -> bytes:
    a, b = sorted([mac1, mac2])
    x, y = sorted([n1, n2])
    return prf384(pmk, b"Pairwise key expansion\x00", a + b + x + y, 48)


def model_mic(kck: bytes, frame: bytes) -> bytes:
    buf = bytearray(frame)
    buf[81:97] = b"\x00" * 16
    return hmac_mod.new(kck, bytes(buf), hashlib.sha1).digest()[:16]


def build_ap_frame(
    key_info: int,
    replay: bytes,
    nonce: bytes | None,
    key_data: bytes,
    kck: bytes | None,
) -> bytes:
    kd_len = len(key_data)
    f = bytearray(99 + kd_len)
    f[0] = 2
    f[1] = 3
    struct.pack_into(">H", f, 2, 95 + kd_len)
    f[4] = 2
    struct.pack_into(">H", f, 5, key_info)
    f[9:17] = replay
    if nonce is not None:
        f[17:49] = nonce
    struct.pack_into(">H", f, 97, kd_len)
    f[99:] = key_data
    if kck is not None:
        f[81:97] = model_mic(kck, bytes(f))
    return bytes(f)


FIX_PTK = model_ptk(FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, FIX_ANONCE, FIX_SNONCE)
FIX_KCK = FIX_PTK[:16]
FIX_KEK = FIX_PTK[16:32]
FIX_TK = FIX_PTK[32:48]


# --------------------------------------------------------------------- #
# Compiler helpers and harness plumbing                                  #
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


class WifiWpa2Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="wifi-wpa2-test-")
        cls.addClassCleanup(cls._tmp.cleanup)
        tmp = Path(cls._tmp.name)
        cls.cc = _compiler()
        cls.obj = tmp / "wifi_wpa2.o"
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
    # Build proofs                                                      #
    # ---------------------------------------------------------------- #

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
        self.assertIn("WPA2-TEST-OK", proc.stdout)

    def test_04_c_test_ubsan(self) -> None:
        proc = _run([str(self.bin_ubsan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("WPA2-TEST-OK", proc.stdout)

    def test_05_c_test_asan(self) -> None:
        if not self.asan_runtime_ok:
            self.skipTest(
                "host cannot map ASan shadow (hard RLIMIT_DATA); covered on the CI ubuntu runner"
            )
        proc = _run([str(self.bin_asan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("WPA2-TEST-OK", proc.stdout)

    def test_00_readme_cites_pinned_source(self) -> None:
        text = README.read_text(encoding="utf-8")
        self.assertIn(
            PINNED_WPA_SUPPLICANT_COMMIT,
            text,
            "README must cite the pinned wpa_supplicant 2.11 commit",
        )
        header = HEADER.read_text(encoding="utf-8")
        self.assertIn("WIFI_WPA2_MAX_KEY_DATA 1024u", header)

    # ---------------------------------------------------------------- #
    # Official vectors re-derived by the Python standard library        #
    # ---------------------------------------------------------------- #

    def test_10_sha1_vectors(self) -> None:
        vectors = [
            (b"abc", "a9993e364706816aba3e25717850c26c9cd0d89d"),
            (
                b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
                "84983e441c3bd26ebaae4aa1f95129e5e54670f1",
            ),
        ]
        for data, expected in vectors:
            out = self.h(f"SHA1 {data.hex()}")
            self.assertEqual(out, f"SHA1 {hashlib.sha1(data).hexdigest()}")
            self.assertEqual(hashlib.sha1(data).hexdigest(), expected)
        # Boundary and random lengths against hashlib.
        rng = __import__("random").Random(20270102)
        for n in [0, 1, 54, 55, 56, 63, 64, 65, 127, 128, 200]:
            data = bytes(rng.randrange(256) for _ in range(n))
            out = self.h(f"SHA1 {data.hex()}")
            self.assertEqual(out, f"SHA1 {hashlib.sha1(data).hexdigest()}", f"len={n}")

    def test_11_hmac_vectors(self) -> None:
        cases = [
            (b"\x0b" * 20, b"Hi There"),
            (b"Jefe", b"what do ya want for nothing?"),
            (b"\xaa" * 20, b"\xdd" * 50),
            (bytes(range(1, 26)), b"\xcd" * 50),
            (b"\x0c" * 20, b"Test With Truncation"),
            (
                b"\xaa" * 80,
                b"Test Using Larger Than Block-Size Key - Hash Key First",
            ),
            (
                b"\xaa" * 80,
                b"Test Using Larger Than Block-Size Key and Larger Than One Block-Size Data",
            ),
        ]
        expected = [
            "b617318655057264e28bc0b6fb378c8ef146be00",
            "effcdf6ae5eb2fa2d27416d5f184df9c259a7c79",
            "125d7342b9ac11cd91a39af48aa17b4f63f175d3",
            "4c9007f4026250c6bc8414f9bf50c86c2d7235da",
            "4c1a03424b55e07fe7f27be1d58bb9324a9a5a04",
            "aa4ae5e15272d00e95705637ce8a3b55ed402112",
            "e8e99d0f45237d786d6bbaa7965c7808bbff1a91",
        ]
        for (key, data), exp in zip(cases, expected):
            out = self.h(f"HMAC {key.hex()} {data.hex()}")
            self.assertEqual(
                out,
                f"HMAC {hmac_mod.new(key, data, hashlib.sha1).hexdigest()}",
                f"RFC 2202 case key_len={len(key)}",
            )
            self.assertEqual(hmac_mod.new(key, data, hashlib.sha1).hexdigest(), exp)
        rng = __import__("random").Random(20270103)
        for _ in range(10):
            key = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 100)))
            data = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 150)))
            out = self.h(f"HMAC {key.hex()} {data.hex()}")
            self.assertEqual(
                out, f"HMAC {hmac_mod.new(key, data, hashlib.sha1).hexdigest()}"
            )

    def test_12_pbkdf2_vectors(self) -> None:
        # RFC 6070 §2 (c=4096 vectors demanded by the card) re-derived at
        # runtime with hashlib.pbkdf2_hmac.
        vectors = [
            (b"password", b"salt", 1, 20, "0c60c80f961f0e71f3a9b524af6012062fe037a6"),
            (b"password", b"salt", 2, 20, "ea6c014dc72d6f8ccd1ed92ace1d41f0d8de8957"),
            (
                b"password",
                b"salt",
                4096,
                20,
                "4b007901b765489abead49d926f721d065a429c1",
            ),
            (
                b"passwordPASSWORDpassword",
                b"saltSALTsaltSALTsaltSALTsaltSALTsalt",
                4096,
                25,
                "3d2eec4fe41c849b80c8d83662c0e44a8b291a964cf2f07038",
            ),
        ]
        for password, salt, iters, dklen, exp in vectors:
            out = self.h(f"PBKDF2 {password.hex()} {salt.hex()} {iters} {dklen}")
            want = hashlib.pbkdf2_hmac("sha1", password, salt, iters, dklen)
            self.assertEqual(out, f"PBKDF2 {want.hex()}", f"iters={iters} dklen={dklen}")
            self.assertEqual(want.hex(), exp)
        # Passphrase rule rejections (8..63 printable ASCII).
        for bad in [b"short", b"x" * 64, b"passw\x01rd"]:
            out = self.h(f"PBKDF2 {bad.hex()} {b'salt'.hex()} 1 20")
            self.assertEqual(out, f"PBKDF2 ERR {ERR_ARGUMENT}")
        rng = __import__("random").Random(20270104)
        for _ in range(3):
            password = bytes(
                rng.randrange(0x20, 0x7F) for _ in range(rng.randrange(8, 64))
            )
            salt = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 40)))
            iters = rng.choice([1, 2, 3, 7])
            dklen = rng.randrange(1, 33)
            out = self.h(f"PBKDF2 {password.hex()} {salt.hex()} {iters} {dklen}")
            want = hashlib.pbkdf2_hmac("sha1", password, salt, iters, dklen)
            self.assertEqual(out, f"PBKDF2 {want.hex()}")

    def test_13_prf_ptk_oracle(self) -> None:
        # Known answer from the shared fixed parameters.
        out = self.h(
            f"PTK {FIX_PMK.hex()} {FIX_STA_MAC.hex()} {FIX_AP_MAC.hex()} "
            f"{FIX_ANONCE.hex()} {FIX_SNONCE.hex()}"
        )
        self.assertEqual(out, f"PTK {FIX_PTK.hex()}")
        # 20 random tuples + symmetry properties.
        rng = __import__("random").Random(20270105)
        for i in range(20):
            pmk = bytes(rng.randrange(256) for _ in range(32))
            m1 = bytes(rng.randrange(256) for _ in range(6))
            m2 = bytes(rng.randrange(256) for _ in range(6))
            n1 = bytes(rng.randrange(256) for _ in range(32))
            n2 = bytes(rng.randrange(256) for _ in range(32))
            want = model_ptk(pmk, m1, m2, n1, n2)
            out = self.h(f"PTK {pmk.hex()} {m1.hex()} {m2.hex()} {n1.hex()} {n2.hex()}")
            self.assertEqual(out, f"PTK {want.hex()}", f"tuple {i}")
            # Swapping MAC order or nonce order must yield the same PTK.
            out2 = self.h(f"PTK {pmk.hex()} {m2.hex()} {m1.hex()} {n1.hex()} {n2.hex()}")
            self.assertEqual(out2, f"PTK {want.hex()}", f"MAC symmetry tuple {i}")
            out3 = self.h(f"PTK {pmk.hex()} {m1.hex()} {m2.hex()} {n2.hex()} {n1.hex()}")
            self.assertEqual(out3, f"PTK {want.hex()}", f"nonce symmetry tuple {i}")

    def test_14_mic_oracle(self) -> None:
        rng = __import__("random").Random(20270106)
        for i in range(10):
            kd_len = rng.choice([0, 20, 42, 60])
            kd = bytes(rng.randrange(256) for _ in range(kd_len))
            kck = bytes(rng.randrange(256) for _ in range(16))
            frame = build_ap_frame(KEY_INFO_MSG3, FIX_REPLAY1, FIX_ANONCE, kd, kck)
            out = self.h(f"MIC {kck.hex()} {frame.hex()}")
            want = model_mic(kck, frame)
            self.assertEqual(
                out.split()[1], want.hex(), f"MIC known-answer {i}"
            )
            self.assertTrue(out.endswith("v=1"), f"verify must accept {i}")
            # Tampering any MIC byte must break verification.
            bad = bytearray(frame)
            bad[81 + rng.randrange(16)] ^= 0x01
            out = self.h(f"MIC {kck.hex()} {bytes(bad).hex()}")
            self.assertTrue(out.endswith("v=0"), f"tampered MIC must fail {i}")

    def test_15_unwrap_oracle(self) -> None:
        rng = __import__("random").Random(20270107)
        for i in range(12):
            kek = bytes(rng.randrange(256) for _ in range(16))
            plain = bytes(rng.randrange(256) for _ in range(16 * rng.randrange(1, 5)))
            wrapped = rfc3394_wrap(kek, plain)
            out = self.h(f"UNWRAP {kek.hex()} {wrapped.hex()}")
            self.assertEqual(out, f"UNWRAP {plain.hex()}", f"round trip {i}")
            # Single-bit ciphertext tamper must fail the IV check and leave
            # the output sentinel untouched.
            bad = bytearray(wrapped)
            bad[rng.randrange(len(bad))] ^= 0x01
            out = self.h(f"UNWRAP {kek.hex()} {bytes(bad).hex()}")
            code = int(out.split()[2])
            self.assertEqual(code, ERR_UNWRAP, f"tampered unwrap {i}")
            self.assertEqual(out.split()[3], "a" * 16, f"sentinel untouched {i}")
        # RFC 3394 §4.1 official vector.
        kek = bytes(range(16))
        ct = bytes.fromhex("1FA68B0A8112B447AEF34BD8FB5A7B829D3E862371D2CFE5")
        out = self.h(f"UNWRAP {kek.hex()} {ct.hex()}")
        self.assertEqual(out, f"UNWRAP {bytes.fromhex('00112233445566778899AABBCCDDEEFF').hex()}")
        # Structural rejections.
        out = self.h(f"UNWRAP {kek.hex()} {'00' * 16}")
        self.assertEqual(out, f"UNWRAP ERR {ERR_ARGUMENT} " + "aa" * 8)
        # AES-128 FIPS-197 direction check through the Python model itself.
        self.assertEqual(
            aes128_decrypt_block(
                bytes(range(16)),
                bytes.fromhex("69C4E0D86A7B0430D8CDB78070B4C55A"),
            ),
            bytes.fromhex("00112233445566778899AABBCCDDEEFF"),
        )

    def test_16_rsn_ie_oracle(self) -> None:
        out = self.h(f"RSN {RSN_IE[2:].hex()}")
        self.assertEqual(out, f"RSN OK {OK}")
        variants = [
            ("group cipher TKIP", bytes([0x01, 0x00, 0x00, 0x0F, 0xAC, 0x02]) + RSN_IE[8:]),
            ("akm PSK-SHA256", RSN_IE[2:16] + bytes([0x00, 0x0F, 0xAC, 0x06])),
            ("pairwise count overflow", RSN_IE[2:6] + bytes([0x02, 0x00]) + RSN_IE[10:]),
            ("akm count overflow", RSN_IE[2:14] + bytes([0x02, 0x00]) + RSN_IE[16:]),
            ("version 2", bytes([0x02, 0x00]) + RSN_IE[4:]),
            ("no CCMP pairwise", RSN_IE[2:10] + bytes([0x00, 0x0F, 0xAC, 0x01]) + RSN_IE[14:]),
            ("short body", RSN_IE[2:18]),
        ]
        for name, body in variants:
            out = self.h(f"RSN {body.hex()}")
            self.assertTrue(
                out.startswith(f"RSN ERR "), f"{name} must be rejected: {out}"
            )
        # The complete 20-byte IE must equal the Python construction.
        self.assertEqual(len(RSN_IE), 20)
        self.assertEqual(RSN_IE[0], 0x30)
        self.assertEqual(RSN_IE[1], 0x12)

    def test_17_parse_oracle(self) -> None:
        good = build_ap_frame(KEY_INFO_MSG2, FIX_REPLAY1, FIX_SNONCE, RSN_IE, FIX_KCK)
        out = self.h(f"PARSE {good.hex()}")
        self.assertTrue(out.startswith("PARSE OK"), out)
        self.assertIn("ki=010a", out)
        self.assertIn("kdlen=20", out)
        bads = [
            (good[:98], ERR_FRAME, "98-byte frame"),
            (good[:3] + bytes([114 & 0xFF]) + good[4:], ERR_FRAME, "wrong length field"),
            (bytes([1]) + good[1:], ERR_VERSION, "EAPOL version 1"),
            (good[:1] + bytes([4]) + good[2:], ERR_TYPE, "type 4"),
            (good[:4] + bytes([1]) + good[5:], ERR_TYPE, "key type 1"),
            (good + b"\x00", ERR_FRAME, "trailing garbage"),
        ]
        for frame, code, name in bads:
            out = self.h(f"PARSE {frame.hex()}")
            self.assertEqual(out, f"PARSE ERR {code}", name)

    def test_18_kdgtk_oracle(self) -> None:
        out = self.h(f"KDGTK {KEYDATA_PLAIN.hex()}")
        self.assertEqual(out, f"KDGTK OK {FIX_GTK.hex()}")
        padded = KEYDATA_PLAIN + b"\x00" * 6
        out = self.h(f"KDGTK {padded.hex()}")
        self.assertEqual(out, f"KDGTK OK {FIX_GTK.hex()}")
        out = self.h(f"KDGTK {RSN_IE.hex()}")
        self.assertEqual(out, f"KDGTK ERR {ERR_GTK}")
        trunc = bytearray(KEYDATA_PLAIN[:30])
        trunc[21] = 0x40
        out = self.h(f"KDGTK {bytes(trunc).hex()}")
        self.assertEqual(out, f"KDGTK ERR {ERR_KEY_DATA}")
        odd = KEYDATA_PLAIN + b"\x01"
        out = self.h(f"KDGTK {odd.hex()}")
        self.assertEqual(out, f"KDGTK ERR {ERR_KEY_DATA}")

    # ---------------------------------------------------------------- #
    # Python-as-AP four-way handshake                                   #
    # ---------------------------------------------------------------- #

    def _sm_init(self) -> None:
        out = self.h(
            f"SM_INIT {FIX_PMK.hex()} {FIX_STA_MAC.hex()} {FIX_AP_MAC.hex()} "
            f"{FIX_SNONCE.hex()}"
        )
        self.assertEqual(out, "SM_INIT OK")

    def _run_msg1(self, replay: bytes = FIX_REPLAY1) -> bytes:
        msg1 = build_ap_frame(KEY_INFO_MSG1, replay, FIX_ANONCE, b"", None)
        out = self.h(f"SM_RX {msg1.hex()}")
        self.assertTrue(out.startswith(f"SM_RX EV={EV_SEND_MSG2} "), out)
        m = re.match(rf"SM_RX EV={EV_SEND_MSG2} LEN=(\d+) ([0-9a-f]+)", out)
        assert m is not None
        self.assertEqual(int(m.group(1)), 119)
        return bytes.fromhex(m.group(2))

    def _run_msg3(self, msg3: bytes, expect_event: int = EV_SEND_MSG4) -> bytes:
        out = self.h(f"SM_RX {msg3.hex()}")
        self.assertTrue(out.startswith(f"SM_RX EV={expect_event} "), out)
        m = re.match(rf"SM_RX EV={expect_event} LEN=(\d+) ([0-9a-f]+)", out)
        assert m is not None
        return bytes.fromhex(m.group(2))

    def test_20_four_way_plain(self) -> None:
        self._sm_init()
        msg2 = self._run_msg1()
        # Full msg2 byte verification against the Python model.
        self.assertEqual(len(msg2), 119)
        self.assertEqual(msg2[0], 2)
        self.assertEqual(msg2[1], 3)
        self.assertEqual(struct.unpack(">H", msg2[2:4])[0], 115)
        self.assertEqual(msg2[4], 2)
        self.assertEqual(struct.unpack(">H", msg2[5:7])[0], KEY_INFO_MSG2)
        self.assertEqual(struct.unpack(">H", msg2[7:9])[0], 0)
        self.assertEqual(msg2[9:17], FIX_REPLAY1)
        self.assertEqual(msg2[17:49], FIX_SNONCE)
        self.assertEqual(msg2[49:81], b"\x00" * 32)
        self.assertEqual(msg2[97:99], struct.pack(">H", 20))
        self.assertEqual(msg2[99:], RSN_IE)
        self.assertEqual(msg2[81:97], model_mic(FIX_KCK, msg2), "msg2 MIC oracle")

        msg3 = build_ap_frame(
            KEY_INFO_MSG3, FIX_REPLAY2, FIX_ANONCE, KEYDATA_PLAIN, FIX_KCK
        )
        msg4 = self._run_msg3(msg3)
        self.assertEqual(len(msg4), 99)
        self.assertEqual(struct.unpack(">H", msg4[2:4])[0], 95)
        self.assertEqual(struct.unpack(">H", msg4[5:7])[0], 0x030A)
        self.assertEqual(msg4[9:17], FIX_REPLAY2)
        self.assertEqual(msg4[17:81], b"\x00" * 64)
        self.assertEqual(struct.unpack(">H", msg4[97:99])[0], 0)
        self.assertEqual(msg4[81:97], model_mic(FIX_KCK, msg4), "msg4 MIC oracle")
        self.assertEqual(self.h("SM_STATE"), f"SM_STATE {2}")
        out = self.h("SM_KEYS")
        self.assertEqual(out, f"SM_KEYS {FIX_TK.hex()} {FIX_GTK.hex()}")
        self.assertEqual(self.h("SM_KEYS"), f"SM_KEYS ERR {ERR_KEYS_TAKEN}")

    def test_21_four_way_encrypted(self) -> None:
        wrapped = rfc3394_wrap(FIX_KEK, KEYDATA_PLAIN + b"\x00" * 6)
        self.assertEqual(len(wrapped), 56)
        self._sm_init()
        msg2 = self._run_msg1()
        self.assertEqual(msg2[81:97], model_mic(FIX_KCK, msg2))
        msg3 = build_ap_frame(
            KEY_INFO_MSG3_ENCR, FIX_REPLAY2, FIX_ANONCE, wrapped, FIX_KCK
        )
        msg4 = self._run_msg3(msg3)
        self.assertEqual(len(msg4), 99)
        self.assertEqual(struct.unpack(">H", msg4[5:7])[0], 0x030A)
        self.assertEqual(msg4[81:97], model_mic(FIX_KCK, msg4))
        out = self.h("SM_KEYS")
        self.assertEqual(out, f"SM_KEYS {FIX_TK.hex()} {FIX_GTK.hex()}")

    def test_22_msg3_without_secure(self) -> None:
        self._sm_init()
        self._run_msg1()
        msg3 = build_ap_frame(
            KEY_INFO_MSG3_NO_SECURE, FIX_REPLAY2, FIX_ANONCE, KEYDATA_PLAIN, FIX_KCK
        )
        msg4 = self._run_msg3(msg3)
        self.assertEqual(struct.unpack(">H", msg4[5:7])[0], 0x010A)

    def test_23_negative_mic_tamper(self) -> None:
        self._sm_init()
        self._run_msg1()
        msg3 = build_ap_frame(
            KEY_INFO_MSG3, FIX_REPLAY2, FIX_ANONCE, KEYDATA_PLAIN, FIX_KCK
        )
        bad = bytearray(msg3)
        bad[96] ^= 0x01  # last MIC byte
        out = self.h(f"SM_RX {bytes(bad).hex()}")
        self.assertEqual(out, f"SM_RX ERR {ERR_MIC}")
        self.assertEqual(self.h("SM_STATE"), f"SM_STATE {1}")
        self.assertEqual(self.h("SM_REPLAY"), f"SM_REPLAY {FIX_REPLAY1.hex()}")
        # The correct msg3 must still complete afterwards.
        msg4 = self._run_msg3(msg3)
        self.assertEqual(struct.unpack(">H", msg4[5:7])[0], 0x030A)

    def test_24_negative_replay(self) -> None:
        self._sm_init()
        self._run_msg1()
        equal = build_ap_frame(
            KEY_INFO_MSG3, FIX_REPLAY1, FIX_ANONCE, KEYDATA_PLAIN, FIX_KCK
        )
        self.assertEqual(self.h(f"SM_RX {equal.hex()}"), f"SM_RX ERR {ERR_REPLAY}")
        smaller = build_ap_frame(
            KEY_INFO_MSG3,
            bytes([0, 1, 2, 3, 4, 5, 6, 6]),
            FIX_ANONCE,
            KEYDATA_PLAIN,
            FIX_KCK,
        )
        self.assertEqual(self.h(f"SM_RX {smaller.hex()}"), f"SM_RX ERR {ERR_REPLAY}")
        self.assertEqual(self.h("SM_STATE"), f"SM_STATE {1}")

    def test_25_negative_anonce(self) -> None:
        self._sm_init()
        self._run_msg1()
        wrong_anonce = bytes(list(range(31)) + [32])
        msg3 = build_ap_frame(
            KEY_INFO_MSG3, FIX_REPLAY2, wrong_anonce, KEYDATA_PLAIN, FIX_KCK
        )
        self.assertEqual(self.h(f"SM_RX {msg3.hex()}"), f"SM_RX ERR {ERR_ANONCE}")
        self.assertEqual(self.h("SM_STATE"), f"SM_STATE {1}")

    def test_26_duplicate_msg1_idempotent(self) -> None:
        self._sm_init()
        msg2_first = self._run_msg1()
        # Re-send the identical msg1: cached msg2 must come back unchanged
        # and the SNonce must not rotate.
        msg2_again = self._run_msg1()
        self.assertEqual(msg2_first, msg2_again)
        self.assertEqual(self.h("SM_SNONCE"), f"SM_SNONCE {FIX_SNONCE.hex()}")

    def test_27_negative_unwrap_tamper(self) -> None:
        wrapped = bytearray(rfc3394_wrap(FIX_KEK, KEYDATA_PLAIN + b"\x00" * 6))
        wrapped[11] ^= 0x01
        # Re-MIC so the tamper is isolated to the unwrap integrity layer.
        msg3 = bytearray(
            build_ap_frame(KEY_INFO_MSG3_ENCR, FIX_REPLAY2, FIX_ANONCE, bytes(wrapped), FIX_KCK)
        )
        msg3[81:97] = model_mic(FIX_KCK, bytes(msg3))
        self._sm_init()
        self._run_msg1()
        out = self.h(f"SM_RX {bytes(msg3).hex()}")
        self.assertEqual(out, f"SM_RX ERR {ERR_UNWRAP}")
        self.assertEqual(self.h("SM_STATE"), f"SM_STATE {1}")
        self.assertEqual(self.h("SM_REPLAY"), f"SM_REPLAY {FIX_REPLAY1.hex()}")
        self.assertEqual(self.h("SM_KEYS"), f"SM_KEYS ERR {ERR_NOT_COMPLETE}")
        # A correct msg3 must still complete afterwards.
        good = build_ap_frame(
            KEY_INFO_MSG3_ENCR,
            bytes([0, 1, 2, 3, 4, 5, 6, 9]),
            FIX_ANONCE,
            rfc3394_wrap(FIX_KEK, KEYDATA_PLAIN + b"\x00" * 6),
            FIX_KCK,
        )
        msg4 = self._run_msg3(good)
        self.assertEqual(struct.unpack(">H", msg4[5:7])[0], 0x030A)

    def test_28_malformed_frames(self) -> None:
        self._sm_init()
        msg1 = build_ap_frame(KEY_INFO_MSG1, FIX_REPLAY1, FIX_ANONCE, b"", None)
        bads = [
            (msg1[:98], ERR_FRAME, "98-byte msg1"),
            (bytes([1]) + msg1[1:], ERR_VERSION, "version 1"),
            (msg1[:1] + bytes([4]) + msg1[2:], ERR_TYPE, "type 4"),
            (msg1[:4] + bytes([1]) + msg1[5:], ERR_TYPE, "key type 1"),
            (msg1 + b"\x00", ERR_FRAME, "trailing garbage"),
        ]
        for frame, code, name in bads:
            out = self.h(f"SM_RX {frame.hex()}")
            self.assertEqual(out, f"SM_RX ERR {code}", name)
        # msg1 with the MIC bit set is msg3-class: in IDLE it is rejected by
        # state (never starts a handshake).
        mic_msg1 = build_ap_frame(
            KEY_INFO_MSG1 | 0x0100, FIX_REPLAY1, FIX_ANONCE, b"", None
        )
        out = self.h(f"SM_RX {mic_msg1.hex()}")
        self.assertEqual(out, f"SM_RX ERR {ERR_STATE}")
        self.assertEqual(self.h("SM_STATE"), f"SM_STATE {0}")
        # msg3 while IDLE.
        msg3 = build_ap_frame(
            KEY_INFO_MSG3, FIX_REPLAY2, FIX_ANONCE, KEYDATA_PLAIN, FIX_KCK
        )
        self.assertEqual(self.h(f"SM_RX {msg3.hex()}"), f"SM_RX ERR {ERR_STATE}")
        # msg1 without ACK.
        noack = build_ap_frame(0x000A, FIX_REPLAY1, FIX_ANONCE, b"", None)
        self.assertEqual(self.h(f"SM_RX {noack.hex()}"), f"SM_RX ERR {ERR_KEY_INFO}")
        # Reserved key_index bits / REQUEST / SMK bits.
        for ki, name in ((0x009A, "key_index"), (0x088A, "REQUEST"), (0x288A, "SMK")):
            frame = build_ap_frame(ki, FIX_REPLAY1, FIX_ANONCE, b"", None)
            out = self.h(f"SM_RX {frame.hex()}")
            self.assertEqual(out, f"SM_RX ERR {ERR_KEY_INFO}", name)
        # Non-HMAC-SHA1 key_info type.
        md5ish = build_ap_frame(0x0089, FIX_REPLAY1, FIX_ANONCE, b"", None)
        self.assertEqual(self.h(f"SM_RX {md5ish.hex()}"), f"SM_RX ERR {ERR_KEY_INFO}")

    def test_29_fuzz_10000_frames(self) -> None:
        out = self.h("FZ 10000")
        self.assertEqual(out, "FZ OK 10000")

    # ---------------------------------------------------------------- #
    # Real C source mutants (compile OK, self-test must FAIL)           #
    # ---------------------------------------------------------------- #

    MUTANTS = [
        (
            "sha1-be-load-to-le",
            "    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |",
            "    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |",
        ),
        (
            "hmac-long-key-hash-removed",
            "    if (key_len > WIFI_WPA2_SHA1_BLOCK_LEN) {",
            "    if (key_len > 128u) {",
        ),
        (
            "mic-verify-truncated-to-8-bytes",
            """    if (!constant_time_equal(expected, frame + WIFI_WPA2_EAPOL_MIC_OFFSET,
                             WIFI_WPA2_MIC_LEN)) {""",
            """    if (!constant_time_equal(expected, frame + WIFI_WPA2_EAPOL_MIC_OFFSET,
                             8u)) {""",
        ),
        (
            "prf-label-nul-dropped",
            "sizeof(wifi_wpa2_ptk_label), data, sizeof(data),",
            "sizeof(wifi_wpa2_ptk_label) - 1u, data, sizeof(data),",
        ),
        (
            "ptk-order-direction-flipped",
            "            return a[i] < b[i] ? -1 : 1;",
            "            return a[i] > b[i] ? -1 : 1;",
        ),
        (
            "unwrap-round-order-reversed",
            "    for (j = 5; j >= 0; --j) {",
            "    for (j = 0; j <= 5; ++j) {",
        ),
        (
            "replay-equal-allowed",
            "        if (equal || !greater) {",
            "        if (!equal && !greater) {",
        ),
    ]

    def test_30_mutations_fail_the_self_test(self) -> None:
        source = SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(
            len(self.MUTANTS), 5, "the card requires at least 5 real mutants"
        )
        with tempfile.TemporaryDirectory(prefix="wifi-wpa2-mut-") as mut_tmp:
            work = Path(mut_tmp)
            for name, old, new in self.MUTANTS:
                with self.subTest(mutant=name):
                    count = source.count(old)
                    self.assertEqual(
                        count, 1, f"mutation anchor {name!r} must appear exactly once"
                    )
                    mutated = source.replace(old, new, 1)
                    mutant_src = work / f"wifi_wpa2_{name}.c"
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
                    self.assertIn("FAIL", ran.stderr, f"mutant {name} must print FAIL")


if __name__ == "__main__":
    unittest.main()
