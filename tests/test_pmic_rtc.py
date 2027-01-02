"""Host tests for drivers/protocol/pmic-rtc (T-M2-24 PMIC RTC time core).

The tests catch:
  - board.toml [power] drift: rtc_compatible, enable bits 7, 4-byte counter,
    rtc_reg/rtc_alarm_reg plus offsets must equal the default PM8150 cfg
    addresses 0x6046/0x6040/0x6048/0x6146;
  - read_raw callback sequence drift: 4B bulk -> 1B LSB, third 4B bulk only
    when lsb < buf[0] (equality must stay two reads), little-endian decode,
    immediate non-zero callback error passthrough with no retry;
  - set_time callback sequence/address/byte drift: 7 calls when alarm was
    enabled, 6 when disabled, zero-LSB first then 3-byte write at write+1
    then real LSB, unconditional RTC enable even if previously disabled,
    masked-bit preservation and immediate per-step abort;
  - u32 modulo-2^32 offset addition and compute_offset round trips;
  - Gregorian calendar conversion against an independent datetime/calendar
    oracle over boundaries, invalid dates and >=10000 randomized dates,
    including 2100 non-leap / 2000 leap and the uint32 max instant;
  - freestanding core object has zero undefined external symbols (nm -u) and
    no libc/system headers, UBSan and (CI) ASan clean;
  - 9 real C source mutants that must still compile and must fail the C
    self-test with a FAIL diagnostic.

An independent Python register-file model (written from the protocol
contract, not from the C source) reproduces every read/write/rmw log token
and final register byte, and is compared against the C --harness.
"""
from __future__ import annotations

import calendar
import random
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "pmic-rtc"
HEADER = MODULE_DIR / "include" / "pmic_rtc.h"
SOURCE = MODULE_DIR / "src" / "pmic_rtc.c"
CTEST = MODULE_DIR / "tests" / "test_pmic_rtc.c"
README = MODULE_DIR / "README.md"
BOARD = ROOT / "boards" / "raphael" / "board.toml"

PINNED_MAINLINE_COMMIT = "adc218676eef25575469234709c2d87185ca223a"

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
    "-Wall",
    "-Wextra",
    "-Werror",
]
ASAN_FLAGS = [
    "-std=c11",
    "-O1",
    "-g",
    "-fsanitize=address,undefined",
    "-fno-sanitize-recover=all",
    "-Wall",
    "-Wextra",
    "-Werror",
]

OK = 0
ERR_ARG = -1
ERR_DATE = -2
SENTINEL = 0xA5A5A5A5

CTRL_ADDR = 0x6046
WRITE_ADDR = 0x6040
READ_ADDR = 0x6048
ALARM_CTRL_ADDR = 0x6146

EPOCH = datetime(1970, 1, 1)


def _compiler() -> str:
    cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise unittest.SkipTest("no host C compiler available")
    return cc


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


# ------------------------------------------------------------------ #
# Independent Python register-file model                             #
# ------------------------------------------------------------------ #


def model_read(
    bulk1: bytes,
    lsb: int,
    bulk2: bytes,
    err_call: int,
    err_code: int,
    offset: int | None = None,
) -> tuple[int, int, list[str]]:
    """Model the documented read_raw (or read_time when offset is given)."""
    tokens: list[str] = []
    token4 = f"R:0x{READ_ADDR:x}:4:"
    token1 = f"R:0x{READ_ADDR:x}:1:"

    if err_call == 1:
        tokens.append(f"{token4}err={err_code}")
        return err_code, SENTINEL, tokens
    tokens.append(f"{token4}{bulk1.hex()}")

    if err_call == 2:
        tokens.append(f"{token1}err={err_code}")
        return err_code, SENTINEL, tokens
    tokens.append(f"{token1}{lsb:02x}")

    bulk = bulk1
    if lsb < bulk1[0]:
        if err_call == 3:
            tokens.append(f"{token4}err={err_code}")
            return err_code, SENTINEL, tokens
        tokens.append(f"{token4}{bulk2.hex()}")
        bulk = bulk2

    value = int.from_bytes(bulk, "little")
    if offset is not None:
        value = (value + offset) & 0xFFFFFFFF
    return OK, value, tokens


def model_set(
    alarm_init: int,
    ctrl_init: int,
    write_init: bytes,
    secs: int,
    err_step: int,
    err_code: int,
) -> tuple[int, int, int, bytes, list[str]]:
    """Model the documented 7-call (or 6-call) set_time transaction."""
    rtc = bytearray(256)
    alarm = bytearray(256)
    rtc[0x40:0x44] = write_init
    rtc[0x46] = ctrl_init
    alarm[0x46] = alarm_init
    le = bytes((secs >> (8 * i)) & 0xFF for i in range(4))
    tokens: list[str] = []

    def finish(rc: int) -> tuple[int, int, int, bytes, list[str]]:
        return rc, alarm[0x46], rtc[0x46], bytes(rtc[0x40:0x44]), tokens

    # Step 1: rmw alarm_ctrl, mask 0x80, bits 0, capture old byte.
    if err_step == 1:
        tokens.append(
            f"M:0x{ALARM_CTRL_ADDR:x}:mask=80:bits=00:err={err_code}"
        )
        return finish(err_code)
    old_alarm = alarm[0x46]
    tokens.append(
        f"M:0x{ALARM_CTRL_ADDR:x}:mask=80:bits=00:old={old_alarm:02x}"
    )
    alarm[0x46] = old_alarm & 0x7F

    # Step 2: rmw ctrl, mask 0x80, bits 0.
    if err_step == 2:
        tokens.append(f"M:0x{CTRL_ADDR:x}:mask=80:bits=00:err={err_code}")
        return finish(err_code)
    old_ctrl = rtc[0x46]
    tokens.append(f"M:0x{CTRL_ADDR:x}:mask=80:bits=00:old={old_ctrl:02x}")
    rtc[0x46] = old_ctrl & 0x7F

    # Step 3: write 0x00 to LSB address.
    if err_step == 3:
        tokens.append(f"W:0x{WRITE_ADDR:x}:1:err={err_code}")
        return finish(err_code)
    rtc[0x40] = 0
    tokens.append(f"W:0x{WRITE_ADDR:x}:1:00")

    # Step 4: write bytes 1..3 in one transaction at write+1.
    if err_step == 4:
        tokens.append(f"W:0x{WRITE_ADDR + 1:x}:3:err={err_code}")
        return finish(err_code)
    rtc[0x41:0x44] = le[1:4]
    tokens.append(f"W:0x{WRITE_ADDR + 1:x}:3:{le[1:4].hex()}")

    # Step 5: write real byte 0 to LSB address.
    if err_step == 5:
        tokens.append(f"W:0x{WRITE_ADDR:x}:1:err={err_code}")
        return finish(err_code)
    rtc[0x40] = le[0]
    tokens.append(f"W:0x{WRITE_ADDR:x}:1:{le[0]:02x}")

    # Step 6a: rmw ctrl, mask 0x80, bits 0x80 (unconditional enable).
    if err_step == 6:
        tokens.append(f"M:0x{CTRL_ADDR:x}:mask=80:bits=80:err={err_code}")
        return finish(err_code)
    old_ctrl = rtc[0x46]
    tokens.append(f"M:0x{CTRL_ADDR:x}:mask=80:bits=80:old={old_ctrl:02x}")
    rtc[0x46] = (old_ctrl & 0x7F) | 0x80

    # Step 6b: restore alarm enable only if it was previously set.
    if old_alarm & 0x80:
        if err_step == 7:
            tokens.append(
                f"M:0x{ALARM_CTRL_ADDR:x}:mask=80:bits=80:err={err_code}"
            )
            return finish(err_code)
        old_alarm = alarm[0x46]
        tokens.append(
            f"M:0x{ALARM_CTRL_ADDR:x}:mask=80:bits=80:old={old_alarm:02x}"
        )
        alarm[0x46] = (old_alarm & 0x7F) | 0x80

    return finish(OK)


def format_read_output(
    kind: str, rc: int, value: int, tokens: list[str]
) -> str:
    head = f"{kind} {rc} {value}"
    return head + (" " + " ".join(tokens) if tokens else "")


def format_set_output(
    rc: int, alarm: int, ctrl: int, write_bytes: bytes, tokens: list[str]
) -> str:
    head = (
        f"SET {rc} {alarm} {ctrl} "
        + " ".join(str(b) for b in write_bytes)
    )
    return head + (" " + " ".join(tokens) if tokens else "")


# ------------------------------------------------------------------ #
# Independent Python calendar oracle                                 #
# ------------------------------------------------------------------ #


def oracle_u2t(secs: int) -> tuple[int, int, int, int, int, int, int]:
    dt = EPOCH + timedelta(seconds=secs)
    return (
        dt.year,
        dt.month,
        dt.day,
        dt.hour,
        dt.minute,
        dt.second,
        (dt.weekday() + 1) % 7,  # Python Monday=0 -> contract Sunday=0
    )


def oracle_t2u(
    year: int, mon: int, mday: int, hour: int, minute: int, second: int
) -> int | None:
    if year < 1970:
        return None
    try:
        dt = datetime(year, mon, mday, hour, minute, second)
    except ValueError:
        return None
    delta = dt - EPOCH
    secs = delta.days * 86400 + delta.seconds
    if secs < 0 or secs > 0xFFFFFFFF:
        return None
    return secs


class PmicRtcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="pmic-rtc-test-")
        cls.addClassCleanup(cls._tmp.cleanup)
        tmp = Path(cls._tmp.name)
        cls.cc = _compiler()
        cls.include = MODULE_DIR / "include"
        cls.obj = tmp / "pmic_rtc.o"
        proc = _run(
            [cls.cc, *OBJ_FLAGS, "-I", str(cls.include), "-c", str(SOURCE),
             "-o", str(cls.obj)]
        )
        assert proc.returncode == 0, f"freestanding obj build failed:\n{proc.stderr}"
        cls.bin_plain = tmp / "test_plain"
        cls.bin_ubsan = tmp / "test_ubsan"
        cls.bin_asan = tmp / "test_asan"
        proc = _run(
            [cls.cc, *TEST_FLAGS, "-I", str(cls.include), str(CTEST),
             str(cls.obj), "-o", str(cls.bin_plain)]
        )
        assert proc.returncode == 0, f"plain test build failed:\n{proc.stderr}"
        for out, flags in (
            (cls.bin_ubsan, UBSAN_FLAGS),
            (cls.bin_asan, ASAN_FLAGS),
        ):
            proc = _run(
                [cls.cc, *flags, "-I", str(cls.include), str(SOURCE),
                 str(CTEST), "-o", str(out)]
            )
            assert proc.returncode == 0, f"sani build failed ({out}):\n{proc.stderr}"
        cls.asan_runtime_ok = cls._probe_asan(tmp)

    @classmethod
    def _probe_asan(cls, tmp: Path) -> bool:
        probe = tmp / "asan_probe.c"
        probe.write_text("int main(void) { return 0; }\n", encoding="utf-8")
        binp = tmp / "asan_probe"
        proc = _run([cls.cc, "-fsanitize=address", str(probe), "-o", str(binp)])
        if proc.returncode != 0:
            return False
        return _run([str(binp)]).returncode == 0

    def _harness(self, lines: list[str]) -> list[str]:
        payload = "\n".join(lines) + "\n"
        proc = _run(
            [str(self.bin_plain), "--harness"], input=payload, timeout=180
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"harness exited {proc.returncode}:\n{proc.stderr}",
        )
        out = proc.stdout.splitlines()
        self.assertEqual(
            len(out),
            len(lines),
            f"harness returned {len(out)} lines for {len(lines)} commands",
        )
        return out

    # ---------------------------------------------------------------- #
    # Build / contract proofs                                           #
    # ---------------------------------------------------------------- #

    def test_00_readme_and_header_contract(self) -> None:
        readme = README.read_text(encoding="utf-8")
        for snippet in (
            "T-M2-24",
            PINNED_MAINLINE_COMMIT,
            "rtc-pm8xxx.c:121-150",
            "rtc-pm8xxx.c:179-235",
            "rtc-pm8xxx.c:260-275",
            "rtc-pm8xxx.c:429-437",
            "pm8150.dtsi:121-125",
            "drivers/rtc/lib.c:16,46-48,168-172",
            "boards/raphael/board.toml:395-421",
            "0x6046",
            "0x6040",
            "0x6048",
            "0x6146",
            "0x6000",
            "0x6100",
            "1970-01-01",
            "2106-02-07 06:28:15",
            "0xFFFFFFFF",
            "tm_year",
            "1900",
            "0-based",
            "2100",
            "2000",
            "2^32",
            "PMIC_RTC_ENABLE_MASK",
            "PMIC_RTC_ALARM_EN_MASK",
            "pmic_rtc_read_raw",
            "pmic_rtc_set_time_secs",
            "pmic_rtc_tm_to_unix",
            "pmic_rtc_unix_to_tm",
            "pmic_rtc_compute_offset",
            "pmic_rtc_cfg_pm8150_default",
            "PMIC-RTC-TEST-OK",
        ):
            self.assertIn(snippet, readme, msg=f"README must cite/describe {snippet}")

        header = HEADER.read_text(encoding="utf-8")
        for snippet in (
            "PMIC_RTC_ENABLE_MASK 0x80u",
            "PMIC_RTC_ALARM_EN_MASK 0x80u",
            "PMIC_RTC_TIME_BYTES 4u",
            "0x6046u",
            "0x6040u",
            "0x6048u",
            "0x6146u",
            "PMIC_RTC_ERR_DATE",
            "pmic_rtc_cfg_t",
            "pmic_rtc_regio_t",
            "pmic_rtc_tm_t",
            "PMIC_RTC_ERR_ARG",
            "pmic_rtc_cfg_pm8150_default",
            "pmic_rtc_read_raw",
            "pmic_rtc_read_time_secs",
            "pmic_rtc_read_time_tm",
            "pmic_rtc_set_time_secs",
            "pmic_rtc_compute_offset",
            "pmic_rtc_tm_to_unix",
            "pmic_rtc_unix_to_tm",
            "uint16_t year",
            "uint8_t wday",
        ):
            self.assertIn(snippet, header, msg=f"header must define {snippet}")

    def test_01_strict_build_ok(self) -> None:
        self.assertTrue(self.obj.exists())
        self.assertTrue(self.bin_plain.exists())
        self.assertTrue(self.bin_ubsan.exists())
        self.assertTrue(self.bin_asan.exists())

    def test_02_nm_zero_undefined_symbols(self) -> None:
        nm = shutil.which("nm")
        if nm is None:
            self.skipTest("nm not available for freestanding proof")
        proc = _run([nm, str(self.obj)])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        undefined = [
            ln for ln in proc.stdout.splitlines() if re.search(r"\sU\s", ln)
        ]
        self.assertEqual(
            undefined,
            [],
            f"external undefined symbols in freestanding obj: {undefined}",
        )

    def test_03_freestanding_source_contract(self) -> None:
        source = SOURCE.read_text(encoding="utf-8")
        header = HEADER.read_text(encoding="utf-8")
        self.assertEqual(
            re.findall(r"^\s*#\s*include\s*<([^>]+)>", source, re.MULTILINE),
            [],
            "pmic_rtc.c must not include any system header",
        )
        self.assertEqual(
            sorted(re.findall(r"^\s*#\s*include\s*<([^>]+)>", header, re.MULTILINE)),
            ["stdbool.h", "stddef.h", "stdint.h"],
        )
        for forbidden in (
            "malloc",
            "calloc",
            "realloc",
            "free(",
            "memcpy",
            "memset",
            "memmove",
            "stdio",
            "stdlib",
            "string.h",
            "time.h",
        ):
            self.assertNotIn(
                forbidden,
                source,
                msg=f"freestanding core must not use {forbidden}",
            )

    def test_04_c_test_plain(self) -> None:
        proc = _run([str(self.bin_plain)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("PMIC-RTC-TEST-OK", proc.stdout)

    def test_05_c_test_ubsan(self) -> None:
        proc = _run([str(self.bin_ubsan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("PMIC-RTC-TEST-OK", proc.stdout)
        self.assertNotIn("runtime error", proc.stderr)

    def test_06_c_test_asan(self) -> None:
        if not self.asan_runtime_ok:
            self.skipTest(
                "host cannot map ASan shadow (hard RLIMIT_DATA); covered on the CI ubuntu runner"
            )
        proc = _run([str(self.bin_asan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("PMIC-RTC-TEST-OK", proc.stdout)
        self.assertNotIn("ERROR: AddressSanitizer", proc.stderr)
        self.assertNotIn("runtime error", proc.stderr)

    # ---------------------------------------------------------------- #
    # board.toml cross-check and register transaction harness          #
    # ---------------------------------------------------------------- #

    def test_10_default_config_matches_board_toml(self) -> None:
        power = tomllib.loads(BOARD.read_text(encoding="utf-8"))["power"]
        self.assertEqual(power["rtc_compatible"], "qcom,pm8941-rtc")
        self.assertEqual(power["rtc_enable_bit"], 7)
        self.assertEqual(power["rtc_alarm_enable_bit"], 7)
        self.assertEqual(power["rtc_time_reg_bytes"], 4)
        self.assertEqual(int(power["rtc_block_size"], 16), 0x100)

        rtc_base = int(power["rtc_reg"], 16)
        alarm_base = int(power["rtc_alarm_reg"], 16)
        self.assertEqual(rtc_base, 0x6000)
        self.assertEqual(alarm_base, 0x6100)
        ctrl = rtc_base + int(power["rtc_ctrl_offset"], 16)
        write = rtc_base + int(power["rtc_write_offset"], 16)
        read = rtc_base + int(power["rtc_read_offset"], 16)
        alarm_ctrl = alarm_base + int(power["rtc_alarm_ctrl_offset"], 16)
        self.assertEqual(ctrl, 0x6046)
        self.assertEqual(write, 0x6040)
        self.assertEqual(read, 0x6048)
        self.assertEqual(alarm_ctrl, 0x6146)

        self.assertEqual(
            self._harness(["DEF"]),
            [f"DEF {ctrl} {write} {read} {alarm_ctrl}"],
        )

    def test_11_read_raw_and_rts_sequence(self) -> None:
        # Explicit un-wrapped read: exact 2 callback tokens.
        b1 = bytes([0x01, 0x02, 0x03, 0x04])
        b2 = bytes([0xAA, 0xBB, 0xCC, 0xDD])
        self.assertEqual(
            self._harness([f"READ {b1.hex()} 10 {b2.hex()} 0 0"]),
            [
                f"READ {OK} {int.from_bytes(b1, 'little')} "
                f"R:0x6048:4:01020304 R:0x6048:1:10"
            ],
        )

        # Equality lsb == buf[0] must NOT trigger the third read.
        b1 = bytes([0x80, 0x11, 0x22, 0x33])
        b2 = bytes(4)
        self.assertEqual(
            self._harness([f"READ {b1.hex()} 80 {b2.hex()} 0 0"]),
            [
                f"READ {OK} {int.from_bytes(b1, 'little')} "
                f"R:0x6048:4:80112233 R:0x6048:1:80"
            ],
        )

        # Carry wrap: lsb < buf[0] triggers third read and uses second bulk.
        b1 = bytes([0xFF, 0xFF, 0xFF, 0xFF])
        b2 = bytes([0x00, 0x00, 0x00, 0x01])
        self.assertEqual(
            self._harness([f"READ {b1.hex()} 00 {b2.hex()} 0 0"]),
            [
                f"READ {OK} {int.from_bytes(b2, 'little')} "
                f"R:0x6048:4:ffffffff R:0x6048:1:00 R:0x6048:4:00000001"
            ],
        )

        # Error injection at each read call: exact rc, no extra callbacks.
        cases = [
            ("READ ffffffff 00 00000001 1 -5", 1),
            ("READ ffffffff 00 00000001 2 -77", 2),
            ("READ ffffffff 00 00000001 3 -23", 3),
        ]
        for line, _ in cases:
            parts = line.split()
            rc, raw, tokens = model_read(
                bytes.fromhex(parts[1]),
                int(parts[2], 16),
                bytes.fromhex(parts[3]),
                int(parts[4]),
                int(parts[5]),
            )
            got = self._harness([line])
            want = [format_read_output("READ", rc, raw, tokens)]
            self.assertEqual(got, want, msg=line)
            self.assertEqual(got[0].split()[1], parts[5], msg=line)
            self.assertEqual(len(tokens), int(parts[4]), msg=line)
            self.assertEqual(int(got[0].split()[2]), SENTINEL, msg=line)

        # RTS offset modulo 2^32, including a raw value near wraparound.
        rts_cases = [
            "RTS feffffff ff 00000000 5 0 0",
            "RTS 64000000 64 00000000 4294967280 0 0",
            "RTS ffffffff 00 00000001 2 0 0",
            "RTS ffffffff 00 00000001 0 2 -31",
        ]
        for line in rts_cases:
            parts = line.split()
            rc, secs, tokens = model_read(
                bytes.fromhex(parts[1]),
                int(parts[2], 16),
                bytes.fromhex(parts[3]),
                int(parts[5]),
                int(parts[6]),
                offset=int(parts[4]),
            )
            got = self._harness([line])
            self.assertEqual(
                got,
                [format_read_output("RTS", rc, secs, tokens)],
                msg=line,
            )

        # Randomized dual-side read/rts comparison.
        rng = random.Random(0x2201)
        lines: list[str] = []
        expected: list[str] = []
        for i in range(300):
            b1 = bytes(rng.randrange(256) for _ in range(4))
            # Bias lsb to exercise <, == and > branches.
            lsb = rng.choice([b1[0], max(0, b1[0] - 1), min(255, b1[0] + 1),
                              rng.randrange(256)])
            if i % 3 == 0:
                b1 = bytes([0xFF, 0, 0, 0])
                lsb = 0
            b2 = bytes(rng.randrange(256) for _ in range(4))
            err_call = rng.choice([0, 0, 0, 1, 2, 3])
            err_code = rng.choice([-1, -5, -19, -77])
            if i % 2 == 0:
                kind = "READ"
                line = f"READ {b1.hex()} {lsb:02x} {b2.hex()} {err_call} {err_code}"
                rc, val, tokens = model_read(b1, lsb, b2, err_call, err_code)
            else:
                kind = "RTS"
                offset = rng.randrange(0, 1 << 32)
                line = (
                    f"RTS {b1.hex()} {lsb:02x} {b2.hex()} "
                    f"{offset} {err_call} {err_code}"
                )
                rc, val, tokens = model_read(
                    b1, lsb, b2, err_call, err_code, offset=offset
                )
            lines.append(line)
            expected.append(format_read_output(kind, rc, val, tokens))
        self.assertEqual(self._harness(lines), expected)

    def test_12_set_time_sequence_and_abort(self) -> None:
        # Explicit alarm-enabled case: exactly 7 tokens in strict order.
        line = "SET 128 128 170 187 204 221 305419896 0 0"
        expected_tokens = [
            "M:0x6146:mask=80:bits=00:old=80",
            "M:0x6046:mask=80:bits=00:old=80",
            "W:0x6040:1:00",
            "W:0x6041:3:563412",
            "W:0x6040:1:78",
            "M:0x6046:mask=80:bits=80:old=00",
            "M:0x6146:mask=80:bits=80:old=00",
        ]
        self.assertEqual(
            self._harness([line]),
            [
                "SET 0 128 128 120 86 52 18 " + " ".join(expected_tokens)
            ],
        )

        # Explicit alarm-disabled and RTC-disabled case: 6 tokens, no restore.
        line = "SET 5 3 170 187 204 221 0 0 0"
        expected_tokens = [
            "M:0x6146:mask=80:bits=00:old=05",
            "M:0x6046:mask=80:bits=00:old=03",
            "W:0x6040:1:00",
            "W:0x6041:3:000000",
            "W:0x6040:1:00",
            "M:0x6046:mask=80:bits=80:old=03",
        ]
        self.assertEqual(
            self._harness([line]),
            [
                "SET 0 5 131 0 0 0 0 " + " ".join(expected_tokens)
            ],
        )

        # Per-step error injection on the 7-call path.
        lines: list[str] = []
        expected: list[str] = []
        for step in range(1, 8):
            err_code = -10 - step
            line = f"SET 128 128 170 187 204 221 305419896 {step} {err_code}"
            lines.append(line)
            rc, alarm, ctrl, wbytes, tokens = model_set(
                128, 128, bytes([170, 187, 204, 221]),
                305419896, step, err_code,
            )
            self.assertEqual(rc, err_code)
            self.assertEqual(len(tokens), step)
            expected.append(
                format_set_output(rc, alarm, ctrl, wbytes, tokens)
            )
        self.assertEqual(self._harness(lines), expected)

        # Per-step error injection on the 6-call path (no phantom step 7).
        lines = []
        expected = []
        for step in range(1, 7):
            err_code = -40 - step
            line = f"SET 0 0 170 187 204 221 287454020 {step} {err_code}"
            lines.append(line)
            rc, alarm, ctrl, wbytes, tokens = model_set(
                0, 0, bytes([170, 187, 204, 221]),
                287454020, step, err_code,
            )
            self.assertEqual(rc, err_code)
            self.assertEqual(len(tokens), step)
            expected.append(
                format_set_output(rc, alarm, ctrl, wbytes, tokens)
            )
        self.assertEqual(self._harness(lines), expected)

        # Randomized dual-side set_time comparison.
        rng = random.Random(0x2202)
        lines = []
        expected = []
        for _ in range(600):
            alarm_init = rng.randrange(256)
            ctrl_init = rng.randrange(256)
            winit = bytes(rng.randrange(256) for _ in range(4))
            secs = rng.randrange(0, 1 << 32)
            err_step = rng.choice([0, 0, 0, 1, 2, 3, 4, 5, 6, 7])
            err_code = rng.choice([-1, -5, -17, -88])
            line = (
                f"SET {alarm_init} {ctrl_init} "
                + " ".join(str(b) for b in winit)
                + f" {secs} {err_step} {err_code}"
            )
            lines.append(line)
            rc, alarm, ctrl, wbytes, tokens = model_set(
                alarm_init, ctrl_init, winit, secs, err_step, err_code
            )
            expected.append(
                format_set_output(rc, alarm, ctrl, wbytes, tokens)
            )
        self.assertEqual(self._harness(lines), expected)

    def test_13_calendar_boundaries_and_negative_cases(self) -> None:
        max_dt = EPOCH + timedelta(seconds=0xFFFFFFFF)
        self.assertEqual(max_dt, datetime(2106, 2, 7, 6, 28, 15))
        max_fields = (
            max_dt.year,
            max_dt.month,
            max_dt.day,
            max_dt.hour,
            max_dt.minute,
            max_dt.second,
            (max_dt.weekday() + 1) % 7,
        )
        self.assertEqual(max_fields, (2106, 2, 7, 6, 28, 15, 0))

        boundary_dates = [
            (1970, 1, 1, 0, 0, 0),
            (1970, 1, 1, 23, 59, 59),
            (1999, 12, 31, 23, 59, 59),
            (2000, 1, 1, 0, 0, 0),
            (2000, 2, 29, 0, 0, 0),
            (2024, 2, 29, 12, 34, 56),
            (2100, 2, 28, 0, 0, 0),
            (2100, 2, 28, 23, 59, 59),
            (2100, 3, 1, 0, 0, 0),
            (2100, 12, 31, 23, 59, 59),
            (max_dt.year, max_dt.month, max_dt.day,
             max_dt.hour, max_dt.minute, max_dt.second),
        ]
        lines: list[str] = []
        expected: list[str] = []
        for fields in boundary_dates:
            secs = oracle_t2u(*fields)
            self.assertIsNotNone(secs)
            assert secs is not None
            lines.append("T2U " + " ".join(str(v) for v in fields))
            expected.append(f"T2U {OK} {secs}")
            lines.append(f"U2T {secs}")
            ufields = oracle_u2t(secs)
            expected.append(
                f"U2T {OK} " + " ".join(str(v) for v in ufields)
            )
        # 2100 is not leap; 2000 is leap; 2100-02-28 -> 2100-03-01 is 86400 s.
        sec_feb28 = oracle_t2u(2100, 2, 28, 0, 0, 0)
        sec_mar01 = oracle_t2u(2100, 3, 1, 0, 0, 0)
        assert sec_feb28 is not None and sec_mar01 is not None
        self.assertEqual(sec_mar01 - sec_feb28, 86400)
        self.assertIsNotNone(oracle_t2u(2000, 2, 29, 0, 0, 0))

        bad_dates = [
            (1969, 12, 31, 23, 59, 59),
            (1969, 12, 31, 0, 0, 0),
            (2106, 2, 8, 0, 0, 0),
            (2107, 1, 1, 0, 0, 0),
            (65535, 12, 31, 23, 59, 59),
            (2100, 2, 29, 0, 0, 0),
            (1970, 2, 29, 0, 0, 0),
            (1970, 12, 31, 23, 59, 60),
            (2023, 2, 29, 0, 0, 0),
            (2025, 2, 29, 0, 0, 0),
            (2024, 1, 0, 0, 0, 0),
            (2024, 1, 32, 0, 0, 0),
            (2024, 0, 1, 0, 0, 0),
            (2024, 13, 1, 0, 0, 0),
            (2024, 4, 31, 0, 0, 0),
            (2024, 6, 31, 0, 0, 0),
            (2024, 9, 31, 0, 0, 0),
            (2024, 11, 31, 0, 0, 0),
            (2024, 2, 30, 0, 0, 0),
            (2024, 1, 1, 24, 0, 0),
            (2024, 1, 1, 0, 60, 0),
            (2024, 1, 1, 0, 0, 60),
        ]
        for fields in bad_dates:
            self.assertIsNone(oracle_t2u(*fields), msg=str(fields))
            lines.append("T2U " + " ".join(str(v) for v in fields))
            expected.append(f"T2U {ERR_DATE} {SENTINEL}")
        # Maximum uint32 seconds output.
        lines.append(f"U2T {0xFFFFFFFF}")
        expected.append("U2T 0 2106 2 7 6 28 15 0")
        self.assertEqual(self._harness(lines), expected)

    def test_14_compute_offset_modulo_2_32(self) -> None:
        fixed = [
            (0xFFFFFFF0, 0x00000010),
            (100, 50),
            (0, 0),
            (0xFFFFFFFF, 0),
            (0, 0xFFFFFFFF),
        ]
        lines = [f"OFF {raw} {target}" for raw, target in fixed]
        expected = [f"OFF {(target - raw) & 0xFFFFFFFF}"
                    for raw, target in fixed]
        rng = random.Random(0x2203)
        for _ in range(500):
            raw = rng.randrange(0, 1 << 32)
            target = rng.randrange(0, 1 << 32)
            lines.append(f"OFF {raw} {target}")
            offset = (target - raw) & 0xFFFFFFFF
            self.assertEqual((raw + offset) & 0xFFFFFFFF, target)
            expected.append(f"OFF {offset}")
        self.assertEqual(self._harness(lines), expected)

    # ---------------------------------------------------------------- #
    # >=10000 randomized calendar oracle comparisons                   #
    # ---------------------------------------------------------------- #

    def test_20_random_calendar_oracle_10000(self) -> None:
        rng = random.Random(0x2224)
        lines: list[str] = []
        expected: list[str] = []

        special_secs = [
            0, 1, 59, 60, 3599, 3600, 86399, 86400, 86401,
            946684800, 951782400, 1709164800,
            4107456000, 4107542400, 4133980799,
            0x7FFFFFFF, 0x80000000, 0xFFFFFFFE, 0xFFFFFFFF,
        ]
        secs_list = special_secs + [
            rng.randrange(0, 1 << 32) for _ in range(5000)
        ]
        for s in secs_list:
            fields = oracle_u2t(s)
            lines.append(f"U2T {s}")
            expected.append(f"U2T {OK} " + " ".join(str(v) for v in fields))
            lines.append("T2U " + " ".join(str(v) for v in fields[:6]))
            expected.append(f"T2U {OK} {s}")

        # Independent random valid Gregorian dates across the u32 range.
        date_count = 0
        while date_count < 1500:
            year = rng.randint(1970, 2107)
            mon = rng.randint(1, 12)
            mday = rng.randint(1, calendar.monthrange(year, mon)[1])
            hour = rng.randint(0, 23)
            minute = rng.randint(0, 59)
            second = rng.randint(0, 59)
            secs = oracle_t2u(year, mon, mday, hour, minute, second)
            if secs is None:
                continue
            date_count += 1
            lines.append(f"T2U {year} {mon} {mday} {hour} {minute} {second}")
            expected.append(f"T2U {OK} {secs}")
            dt = EPOCH + timedelta(seconds=secs)
            wday = (dt.weekday() + 1) % 7
            lines.append(f"U2T {secs}")
            expected.append(
                f"U2T {OK} {dt.year} {dt.month} {dt.day} "
                f"{dt.hour} {dt.minute} {dt.second} {wday}"
            )

        self.assertGreaterEqual(len(lines), 10000)
        self.assertEqual(len(lines), len(expected))
        outs = self._harness(lines)
        for idx, (got, want) in enumerate(zip(outs, expected)):
            if got != want:
                self.fail(
                    f"calendar command {idx}: input={lines[idx]!r} "
                    f"got={got!r} want={want!r}"
                )

    # ---------------------------------------------------------------- #
    # Real C source mutants (compile OK, self-test must FAIL)           #
    # ---------------------------------------------------------------- #

    MUTANTS = (
        (
            "le-decode-byte-order-reversed",
            "        uint32_t value = (uint32_t)buf[0];\n"
            "        for (i = 1u; i < PMIC_RTC_TIME_BYTES; i++) {\n"
            "            value |= (uint32_t)buf[i] << (8u * i);\n"
            "        }",
            "        uint32_t value = (uint32_t)buf[3];\n"
            "        for (i = 1u; i < PMIC_RTC_TIME_BYTES; i++) {\n"
            "            value |= (uint32_t)buf[3u - i] << (8u * i);\n"
            "        }",
        ),
        (
            "read-wrap-condition-inclusive",
            "    if (lsb < buf[0]) {",
            "    if (lsb <= buf[0]) {",
        ),
        (
            "set-zero-lsb-writes-one",
            "    const uint8_t zero = 0x00u;",
            "    const uint8_t zero = 0x01u;",
        ),
        (
            "set-upper-write-offset-wrong",
            "    rc = regio->write(regio->user, cfg->write_addr + 1u, &sec_le[1], 3u);",
            "    rc = regio->write(regio->user, cfg->write_addr, &sec_le[1], 3u);",
        ),
        (
            "leap-rule-missing-century",
            "    return (year % 4u == 0u) && ((year % 100u != 0u) || (year % 400u == 0u));",
            "    return year % 4u == 0u;",
        ),
        (
            "leap-rule-missing-400",
            "    return (year % 4u == 0u) && ((year % 100u != 0u) || (year % 400u == 0u));",
            "    return (year % 4u == 0u) && (year % 100u != 0u);",
        ),
        (
            "wday-origin-off-by-one",
            "    out_tm->wday = (uint8_t)((days + 4u) % 7u);",
            "    out_tm->wday = (uint8_t)((days + 3u) % 7u);",
        ),
        (
            "alarm-restore-unconditional",
            "    if (alarm_was_enabled) {",
            "    if (alarm_was_enabled || true) {",
        ),
        (
            "set-step2-error-swallowed",
            "    rc = regio->rmw(regio->user, cfg->ctrl_addr, (uint8_t)PMIC_RTC_ENABLE_MASK,\n"
            "                    0x00u, (uint8_t *)0);\n"
            "    if (rc != 0) {\n"
            "        return rc;\n"
            "    }",
            "    rc = regio->rmw(regio->user, cfg->ctrl_addr, (uint8_t)PMIC_RTC_ENABLE_MASK,\n"
            "                    0x00u, (uint8_t *)0);\n"
            "    if (rc != 0) {\n"
            "        return PMIC_RTC_OK;\n"
            "    }",
        ),
    )

    def test_30_mutations_fail_the_self_test(self) -> None:
        source = SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(
            len(self.MUTANTS), 6, "the card requires at least 6 real mutants"
        )
        include = str(MODULE_DIR / "include")
        with tempfile.TemporaryDirectory(prefix="pmic-rtc-mut-") as mut_tmp:
            work = Path(mut_tmp)
            for name, old, new in self.MUTANTS:
                with self.subTest(mutant=name):
                    count = source.count(old)
                    self.assertEqual(
                        count,
                        1,
                        f"mutation anchor {name!r} must appear exactly once",
                    )
                    mutated = source.replace(old, new, 1)
                    mutant_src = work / f"pmic_rtc_{name}.c"
                    mutant_src.write_text(mutated, encoding="utf-8")
                    obj = work / f"{name}.o"
                    built = _run(
                        [self.cc, *OBJ_FLAGS, "-I", include, "-c",
                         str(mutant_src), "-o", str(obj)]
                    )
                    self.assertEqual(
                        built.returncode,
                        0,
                        f"mutant {name} must compile:\n{built.stderr}",
                    )
                    binp = work / name
                    linked = _run(
                        [self.cc, *TEST_FLAGS, "-I", include, str(CTEST),
                         str(obj), "-o", str(binp)]
                    )
                    self.assertEqual(
                        linked.returncode,
                        0,
                        f"mutant {name} test build:\n{linked.stderr}",
                    )
                    ran = _run([str(binp)])
                    self.assertNotEqual(
                        ran.returncode,
                        0,
                        f"mutant {name} must fail the self-test",
                    )
                    self.assertIn(
                        "FAIL",
                        ran.stdout + ran.stderr,
                        f"mutant {name} must print FAIL",
                    )


if __name__ == "__main__":
    unittest.main()
