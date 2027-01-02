"""Host tests for drivers/protocol/ufs-scsi (T-M2-23 UFS SCSI CDB core).

The tests catch:
  - board.toml [storage] drift (sector_size 4096, root_lba_start 507904,
    root_lba_end 123365370) and sector_size-independent transfer arithmetic;
  - every CDB constructor's full 16-byte layout (including zero padding) and
    the 32-byte command UPIU layout (transaction code, direction flag,
    BE32 expected transfer length at 12..15, CDB at 16..31, zero padding);
  - response UPIU parsing at the fixed offsets (task_tag 3, command set 4,
    response 6, status 7, residual BE32 12..15, sense_len BE16 32..33,
    sense bytes 34..51), OCS masking (ocs_raw & 0x0f), tag mismatch,
    sense_len > 18 rejection, outcome priority (OCS > UPIU > SCSI status),
    short_transfer / is_clean_success flags and unchanged-output guarantees;
  - fixed sense parsing: 0x70/0x71 only, descriptor 0x72/0x73 rejection,
    add_len=4 / add_len=10 paths, exact total=8+add_len truncation checks,
    BE32 information and 32-bit field semantics;
  - LUN/RW/sector/xfer/capacity boundaries and no-overflow capacity check;
  - freestanding object has zero undefined symbols (nm -u), no libc headers,
    UBSan and (CI) ASan clean;
  - 11 real C source mutants that must still compile and must fail the C
    self-test with a FAIL diagnostic.

An independent Python model (written from the protocol contract, not from
the C source) packs all CDBs/UPIUs and parses responses/sense, and is compared
against the C --harness over more than 5000 randomized valid/invalid cases.
"""
from __future__ import annotations

import random
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "ufs-scsi"
HEADER = MODULE_DIR / "include" / "ufs_scsi.h"
SOURCE = MODULE_DIR / "src" / "ufs_scsi.c"
CTEST = MODULE_DIR / "tests" / "test_ufs_scsi.c"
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

# Status codes (keep in sync with enum ufs_scsi_status).
OK = 0
ERR_ARG = -1
ERR_LUN = -2
ERR_PARAM = -3
ERR_RANGE = -4
ERR_DIR = -5
ERR_LEN = -6
ERR_TRANSACTION = -7
ERR_COMMAND_SET = -8
ERR_SENSE_LEN = -9
ERR_TAG = -10

SENSE_OK = 0
SENSE_ERR_ARG = -1
SENSE_ERR_UNSUPPORTED_FORMAT = -2
SENSE_ERR_TRUNCATED = -3

DIR_NONE = 0
DIR_READ = 1
DIR_WRITE = 2

OUTCOME_SUCCESS = 0
OUTCOME_OCS_ERROR = 1
OUTCOME_UPIU_ERROR = 2
OUTCOME_SCSI_CHECK_CONDITION = 3
OUTCOME_SCSI_STATUS_OTHER = 4
OUTCOME_SENTINEL = 77

LUN_MAX = 0x7F
UPIU_CMD_SIZE = 32
UPIU_RSP_MIN = 52
SENSE_SIZE = 18
MAX_XFER = 0xFFFFFFFF

CDB_SENTINEL = bytes([0xAA]) * 16
SIZE_SENTINEL = 0xEE
DIR_SENTINEL = 99
XFER_SENTINEL = 0xDEADBEEF
UPIU_SENTINEL = bytes([0xAA]) * 40
SENSE_SENTINEL_FIELDS = (97, 98, 0x13371337, 0, 99, 100)
RESP_SENTINEL_FIELDS = (
    90, 91, 92, 93, 0xDEADBEEF, 0x1234, OUTCOME_SENTINEL, 1, 0, 1,
    97, 98, 0x13371337, 0, 99, 100,
)


# --------------------------------------------------------------------- #
# Independent Python byte / protocol oracle                             #
# --------------------------------------------------------------------- #


def fmt_cdb(tag: str, rc: int, size: int = SIZE_SENTINEL,
            cdb: bytes = CDB_SENTINEL) -> str:
    return f"{tag} {rc} {size} {cdb.hex()}"


def fmt_rw(rc: int, size: int = SIZE_SENTINEL, dirv: int = DIR_SENTINEL,
           xfer: int = XFER_SENTINEL, cdb: bytes = CDB_SENTINEL) -> str:
    return f"RW {rc} {size} {dirv} {xfer} {cdb.hex()}"


def fmt_r(rc: int, fields: tuple[int, ...]) -> str:
    return f"R {rc} " + " ".join(str(x) for x in fields)


def fmt_s(rc: int, fields: tuple[int, ...]) -> str:
    return f"S {rc} " + " ".join(str(x) for x in fields)


def oracle_tur() -> str:
    cdb = bytearray(16)
    cdb[0] = 0x00
    return fmt_cdb("TUR", OK, 6, bytes(cdb))


def oracle_request_sense(alloc_len: int) -> str:
    if not 1 <= alloc_len <= 255:
        return fmt_cdb("RS", ERR_PARAM)
    cdb = bytearray(16)
    cdb[0] = 0x03
    cdb[3] = 0
    cdb[4] = alloc_len
    return fmt_cdb("RS", OK, 6, bytes(cdb))


def oracle_inquiry(evpd: int, page_code: int, alloc_len: int) -> str:
    evpd_b = evpd != 0
    if not 1 <= alloc_len <= 255:
        return fmt_cdb("INQ", ERR_PARAM)
    if not evpd_b and page_code != 0:
        return fmt_cdb("INQ", ERR_PARAM)
    cdb = bytearray(16)
    cdb[0] = 0x12
    cdb[1] = 1 if evpd_b else 0
    cdb[2] = page_code & 0xFF
    cdb[3] = 0
    cdb[4] = alloc_len
    return fmt_cdb("INQ", OK, 6, bytes(cdb))


def oracle_read_capacity10(lba: int, pmi: int) -> str:
    if (pmi & 0xFFFFFFFF) > 1:
        return fmt_cdb("RC10", ERR_PARAM)
    cdb = bytearray(16)
    cdb[0] = 0x25
    cdb[2:6] = (lba & 0xFFFFFFFF).to_bytes(4, "big")
    cdb[8] = pmi & 0xFF
    return fmt_cdb("RC10", OK, 10, bytes(cdb))


def oracle_read_capacity16(lba: int, alloc_len: int) -> str:
    if not 32 <= alloc_len <= 4096:
        return fmt_cdb("RC16", ERR_PARAM)
    cdb = bytearray(16)
    cdb[0] = 0x9E
    cdb[1] = 0x10
    cdb[2:10] = (lba & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big")
    cdb[10:14] = alloc_len.to_bytes(4, "big")
    return fmt_cdb("RC16", OK, 16, bytes(cdb))


def oracle_sync() -> str:
    cdb = bytearray(16)
    cdb[0] = 0x35
    return fmt_cdb("SYNC", OK, 10, bytes(cdb))


def oracle_rw(is_write: int, use_16: int, lba: int, blocks: int,
              sector_size: int, capacity_lbas: int) -> str:
    write_b = is_write != 0
    use16_b = use_16 != 0
    lba &= 0xFFFFFFFFFFFFFFFF
    blocks &= 0xFFFFFFFF
    sector_size &= 0xFFFFFFFF
    capacity_lbas &= 0xFFFFFFFFFFFFFFFF
    if sector_size == 0 or (sector_size & (sector_size - 1)) != 0:
        return fmt_rw(ERR_PARAM)
    if blocks == 0:
        return fmt_rw(ERR_PARAM)
    if not use16_b:
        if blocks > 0xFFFF or lba > 0xFFFFFFFF:
            return fmt_rw(ERR_RANGE)
        if lba + blocks - 1 > 0xFFFFFFFF:
            return fmt_rw(ERR_RANGE)
    if capacity_lbas > 0:
        if lba >= capacity_lbas:
            return fmt_rw(ERR_RANGE)
        if blocks > capacity_lbas - lba:
            return fmt_rw(ERR_RANGE)
    xfer = blocks * sector_size
    if xfer > MAX_XFER:
        return fmt_rw(ERR_RANGE)
    cdb = bytearray(16)
    if use16_b:
        cdb[0] = 0x8A if write_b else 0x88
        cdb[2:10] = lba.to_bytes(8, "big")
        cdb[10:14] = blocks.to_bytes(4, "big")
        size = 16
    else:
        cdb[0] = 0x2A if write_b else 0x28
        cdb[2:6] = lba.to_bytes(4, "big")
        cdb[7:9] = blocks.to_bytes(2, "big")
        size = 10
    dirv = DIR_WRITE if write_b else DIR_READ
    return fmt_rw(OK, size, dirv, xfer, bytes(cdb))


def oracle_upiu(out_cap: int, lun: int, tag: int, dirv: int, xfer: int,
                cdb: bytes) -> str:
    rc = None
    flag = 0
    if out_cap < UPIU_CMD_SIZE:
        rc = ERR_LEN
    elif lun > LUN_MAX:
        rc = ERR_LUN
    elif dirv == 0:
        if xfer != 0:
            rc = ERR_DIR
        flag = 0x00
    elif dirv == 1:
        if xfer == 0:
            rc = ERR_DIR
        flag = 0x40
    elif dirv == 2:
        if xfer == 0:
            rc = ERR_DIR
        flag = 0x20
    else:
        rc = ERR_PARAM
    if rc is not None:
        return f"U {rc} {UPIU_SENTINEL.hex()}"
    out = bytearray([0xAA]) * 40
    for i in range(32):
        out[i] = 0
    out[0] = 0x01
    out[1] = flag
    out[2] = lun & 0xFF
    out[3] = tag & 0xFF
    out[4] = 0x00
    out[12:16] = (xfer & 0xFFFFFFFF).to_bytes(4, "big")
    out[16:32] = cdb
    return f"U {OK} {bytes(out).hex()}"


def oracle_parse_sense(data: bytes) -> tuple[int, tuple[int, ...]]:
    if len(data) < 8:
        return SENSE_ERR_TRUNCATED, SENSE_SENTINEL_FIELDS
    rc = data[0] & 0x7F
    if rc not in (0x70, 0x71):
        return SENSE_ERR_UNSUPPORTED_FORMAT, SENSE_SENTINEL_FIELDS
    add_len = data[7]
    total = 8 + add_len
    if total > len(data):
        return SENSE_ERR_TRUNCATED, SENSE_SENTINEL_FIELDS
    sense_key = data[2] & 0x0F
    information = int.from_bytes(data[3:7], "big")
    if add_len >= 5:
        asc = data[12]
        ascq = data[13] if len(data) >= 14 else 0
        has_asc = 1
    else:
        has_asc, asc, ascq = 0, 0, 0
    return SENSE_OK, (rc, sense_key, information, has_asc, asc, ascq)


def oracle_sense(data: bytes) -> str:
    rc, fields = oracle_parse_sense(data)
    return fmt_s(rc, fields)


def oracle_response(rsp: bytes, ocs_raw: int, check_tag: int,
                    expected_tag: int) -> str:
    if len(rsp) < UPIU_RSP_MIN:
        return fmt_r(ERR_LEN, RESP_SENTINEL_FIELDS)
    if (rsp[0] & 0x3F) != 0x21:
        return fmt_r(ERR_TRANSACTION, RESP_SENTINEL_FIELDS)
    if (rsp[4] & 0x0F) != 0:
        return fmt_r(ERR_COMMAND_SET, RESP_SENTINEL_FIELDS)
    sense_len = int.from_bytes(rsp[32:34], "big")
    if sense_len > SENSE_SIZE:
        return fmt_r(ERR_SENSE_LEN, RESP_SENTINEL_FIELDS)
    if (check_tag != 0) and rsp[3] != (expected_tag & 0xFF):
        return fmt_r(ERR_TAG, RESP_SENTINEL_FIELDS)
    task_tag = rsp[3]
    ocs = ocs_raw & 0x0F
    response = rsp[6]
    status = rsp[7]
    residual = int.from_bytes(rsp[12:16], "big")
    if ocs != 0:
        outcome = OUTCOME_OCS_ERROR
    elif response != 0:
        outcome = OUTCOME_UPIU_ERROR
    elif status == 0x00:
        outcome = OUTCOME_SUCCESS
    elif status == 0x02:
        outcome = OUTCOME_SCSI_CHECK_CONDITION
    else:
        outcome = OUTCOME_SCSI_STATUS_OTHER
    sense_fields = (0, 0, 0, 0, 0, 0)
    sense_valid = 0
    if outcome == OUTCOME_SCSI_CHECK_CONDITION:
        src, sfields = oracle_parse_sense(rsp[34:34 + sense_len])
        if src == SENSE_OK:
            sense_valid = 1
            sense_fields = sfields
    short = 1 if residual > 0 else 0
    clean = 1 if (outcome == OUTCOME_SUCCESS and short == 0) else 0
    fields = (
        task_tag, ocs, response, status, residual, sense_len, outcome,
        short, clean, sense_valid, *sense_fields,
    )
    return fmt_r(OK, fields)


def build_rsp(tag: int = 0, response: int = 0, status: int = 0,
              residual: int = 0, sense_len: int = 0,
              rsp0: int = 0x21, rsp4: int = 0,
              sense: bytes = b"", total_len: int = 52) -> bytes:
    rsp = bytearray(total_len)
    rsp[0] = rsp0
    rsp[3] = tag & 0xFF
    rsp[4] = rsp4 & 0xFF
    rsp[6] = response & 0xFF
    rsp[7] = status & 0xFF
    rsp[12:16] = (residual & 0xFFFFFFFF).to_bytes(4, "big")
    rsp[32:34] = (sense_len & 0xFFFF).to_bytes(2, "big")
    rsp[34:34 + len(sense)] = sense[: max(0, total_len - 34)]
    return bytes(rsp)


def build_fixed_sense(rc_byte: int = 0x70, key_byte: int = 0x06,
                      info: int = 0x12345678, add_len: int = 10,
                      asc: int = 0x29, ascq: int = 0x00,
                      length: int = 18) -> bytes:
    data = bytearray(length)
    if length >= 1:
        data[0] = rc_byte & 0xFF
    if length >= 8:
        data[2] = key_byte & 0xFF
        data[3:7] = (info & 0xFFFFFFFF).to_bytes(4, "big")
        data[7] = add_len & 0xFF
    if length >= 14 and add_len >= 5:
        data[12] = asc & 0xFF
        data[13] = ascq & 0xFF
    elif length >= 14:
        data[12] = 0xEE
        data[13] = 0xED
    return bytes(data)


# --------------------------------------------------------------------- #
# Compiler helpers and test class                                       #
# --------------------------------------------------------------------- #


def _compiler() -> str:
    cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise unittest.SkipTest("no host C compiler available")
    return cc


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


class UfsScsiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="ufs-scsi-test-")
        cls.addClassCleanup(cls._tmp.cleanup)
        tmp = Path(cls._tmp.name)
        cls.cc = _compiler()
        cls.include = MODULE_DIR / "include"
        cls.obj = tmp / "ufs_scsi.o"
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
            [str(self.bin_plain), "--harness"], input=payload, timeout=120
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

    def test_00_readme_and_source_contract(self) -> None:
        readme = README.read_text(encoding="utf-8")
        for snippet in (
            PINNED_MAINLINE_COMMIT,
            "include/scsi/scsi_proto.h:20,22,33,48,49,50,61,112,114,125,128,202-212",
            "drivers/scsi/scsi_scan.c:675-680,701-703",
            "include/uapi/scsi/scsi_bsg_ufs.h:17,62-94,151-154,163-170",
            "include/ufs/ufs.h:23,31,35-42,85,94,475,513-518,526-529",
            "include/ufs/ufshci.h:446-464",
            "hackios-raphael/kernel/bsd/dev/hakios.ufshc.c:117-120,134,255-258,268,274,286-289,291-307,333-349,351-361,378",
            "boards/raphael/board.toml:61,75-82",
            "UFS_SCSI_LUN_MAX",
            "UFS_SCSI_UPIU_COMMAND_SIZE",
            "UFS_SCSI_UPIU_RESPONSE_MIN_SIZE",
            "UFS_SCSI_SENSE_SIZE",
            "UFS_SCSI_ERR_LUN",
            "UFS_SCSI_ERR_SENSE_LEN",
            "UFS_SCSI_OUTCOME_SUCCESS",
            "UFS_SCSI_OUTCOME_OCS_ERROR",
            "UFS_SCSI_OUTCOME_UPIU_ERROR",
            "UFS_SCSI_OUTCOME_SCSI_CHECK_CONDITION",
            "UFS_SCSI_OUTCOME_SCSI_STATUS_OTHER",
            "UFS_SCSI_SENSE_ERR_UNSUPPORTED_FORMAT",
            "UFS_SCSI_SENSE_ERR_TRUNCATED",
            "ufs_scsi_build_tur",
            "ufs_scsi_build_request_sense",
            "ufs_scsi_build_inquiry",
            "ufs_scsi_build_read_capacity10",
            "ufs_scsi_build_read_capacity16",
            "ufs_scsi_build_synchronize_cache10",
            "ufs_scsi_build_rw",
            "ufs_scsi_build_command_upiu",
            "ufs_scsi_evaluate_response",
            "ufs_scsi_parse_sense_fixed",
            "T-M2-23",
            "T-M2-16",
            "M1 Gate",
        ):
            self.assertIn(snippet, readme, f"README must cite/describe {snippet}")
        self.assertNotIn("/home/", readme)
        self.assertNotIn("/Users/", readme)

        header = HEADER.read_text(encoding="utf-8")
        for snippet in (
            "UFS_SCSI_LUN_MAX 0x7Fu",
            "UFS_SCSI_CDB_SIZE 16u",
            "UFS_SCSI_UPIU_COMMAND_SIZE 32u",
            "UFS_SCSI_UPIU_RESPONSE_MIN_SIZE 52u",
            "UFS_SCSI_SENSE_SIZE 18u",
            "UFS_SCSI_OCS_SUCCESS 0x0u",
            "UFS_SCSI_OCS_MASK 0x0Fu",
            "UFS_SCSI_UPIU_FLAG_READ 0x40u",
            "UFS_SCSI_UPIU_FLAG_WRITE 0x20u",
            "UFS_SCSI_UPIU_TRANSACTION_RESPONSE 0x21u",
            "ufs_scsi_build_tur",
            "ufs_scsi_evaluate_response",
            "ufs_scsi_parse_sense_fixed",
        ):
            self.assertIn(snippet, header, f"header must define {snippet}")

        source = SOURCE.read_text(encoding="utf-8")
        for path in (HEADER, SOURCE, CTEST):
            first = path.read_text(encoding="utf-8").splitlines()[0]
            self.assertEqual(
                first, "/* SPDX-License-Identifier: BSD-2-Clause-Patent */"
            )
        self.assertEqual(
            re.findall(r"^\s*#\s*include\s*<([^>]+)>", source, re.MULTILINE),
            [],
            "ufs_scsi.c must not include any system header",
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
                forbidden, source, f"freestanding core must not use {forbidden}"
            )
        for path in (HEADER, SOURCE, CTEST, README):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("/home/", text)
            self.assertNotIn("/Users/", text)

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
            undefined, [], f"external undefined symbols in freestanding obj: {undefined}"
        )

    def test_03_c_test_plain(self) -> None:
        proc = _run([str(self.bin_plain)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("UFS-SCSI-TEST-OK", proc.stdout)

    def test_04_c_test_ubsan(self) -> None:
        proc = _run([str(self.bin_ubsan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("UFS-SCSI-TEST-OK", proc.stdout)
        self.assertNotIn("runtime error", proc.stderr)

    def test_05_c_test_asan(self) -> None:
        if not self.asan_runtime_ok:
            self.skipTest(
                "host cannot map ASan shadow (hard RLIMIT_DATA); covered on the CI ubuntu runner"
            )
        proc = _run([str(self.bin_asan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("UFS-SCSI-TEST-OK", proc.stdout)
        self.assertNotIn("ERROR: AddressSanitizer", proc.stderr)
        self.assertNotIn("runtime error", proc.stderr)

    # ---------------------------------------------------------------- #
    # board.toml cross-check and explicit byte vectors                  #
    # ---------------------------------------------------------------- #

    def test_10_board_storage_cross_check(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        storage = board["storage"]
        self.assertEqual(storage["root_partition"], "userdata")
        self.assertEqual(storage["root_lba_start"], 507904)
        self.assertEqual(storage["root_lba_end"], 123365370)
        self.assertEqual(storage["sector_size"], 4096)
        self.assertIn("userdata", storage["write_whitelist"])
        sector = storage["sector_size"]
        lba = storage["root_lba_start"]
        want_xfer = 2 * sector
        self.assertEqual(want_xfer, 8192)
        out = self._harness([f"RW 0 0 {lba} 2 {sector} 0"])[0]
        fields = out.split()
        self.assertEqual(fields[0], "RW")
        self.assertEqual(int(fields[1]), OK)
        self.assertEqual(int(fields[2]), 10)
        self.assertEqual(int(fields[3]), DIR_READ)
        self.assertEqual(int(fields[4]), want_xfer)
        cdb = bytes.fromhex(fields[5])
        self.assertEqual(
            cdb,
            bytes([0x28, 0, 0, 0x07, 0xC0, 0x00, 0, 0, 0x02, 0]) + bytes(6),
        )
        # The same CDB bytes directly from the independent oracle.
        self.assertEqual(out, oracle_rw(0, 0, lba, 2, sector, 0))

    def test_11_explicit_cdb_and_upiu_vectors(self) -> None:
        inquiry_cdb = bytes([0x12, 0, 0, 0, 0x24, 0]) + bytes(10)
        self.assertEqual(
            self._harness(["INQ 0 0 36"])[0],
            f"INQ 0 6 {inquiry_cdb.hex()}",
        )
        self.assertEqual(
            self._harness(["TUR"])[0],
            f"TUR 0 6 {(bytes(16)).hex()}",
        )
        self.assertEqual(
            self._harness(["RS 18"])[0],
            f"RS 0 6 {(bytes([3,0,0,0,18,0]) + bytes(10)).hex()}",
        )
        expected_sync = bytes([0x35]) + bytes(15)
        self.assertEqual(
            self._harness(["SYNC"])[0],
            f"SYNC 0 10 {expected_sync.hex()}",
        )

        # Card example: READ(10) lba=0x12345678 blocks=0x0102 sector=4096.
        rw_line = f"RW 0 0 {0x12345678} {0x0102} {4096} 0"
        rw_out = self._harness([rw_line])[0]
        self.assertEqual(rw_out, oracle_rw(0, 0, 0x12345678, 0x0102, 4096, 0))
        cdb = bytes.fromhex(rw_out.split()[5])
        self.assertEqual(cdb[0], 0x28)
        self.assertEqual(cdb[2:6], (0x12345678).to_bytes(4, "big"))
        self.assertEqual(cdb[7:9], (0x0102).to_bytes(2, "big"))
        self.assertEqual(cdb[1], 0)
        self.assertEqual(cdb[6], 0)
        self.assertEqual(cdb[9], 0)
        self.assertEqual(cdb[10:], bytes(6))

        upiu_out = self._harness([f"U 32 0 0 1 {4096 * 258} {cdb.hex()}"])[0]
        fields = upiu_out.split()
        self.assertEqual(int(fields[1]), OK)
        raw = bytes.fromhex(fields[2])
        self.assertEqual(len(raw), 40)
        self.assertEqual(raw[0], 0x01)
        self.assertEqual(raw[1], 0x40)
        self.assertEqual(raw[2], 0)
        self.assertEqual(raw[3], 0)
        self.assertEqual(raw[4], 0)
        self.assertEqual(raw[5:12], bytes(7))
        self.assertEqual(raw[12:16], (4096 * 258).to_bytes(4, "big"))
        self.assertEqual(raw[16], 0x28)
        self.assertEqual(raw[18:22], (0x12345678).to_bytes(4, "big"))
        self.assertEqual(raw[23:25], (0x0102).to_bytes(2, "big"))
        expected_raw = bytearray(40)
        for i in range(32):
            expected_raw[i] = 0
        expected_raw[0] = 0x01
        expected_raw[1] = 0x40
        expected_raw[12:16] = (4096 * 258).to_bytes(4, "big")
        expected_raw[16:32] = cdb
        expected_raw[32:40] = bytes([0xAA]) * 8
        self.assertEqual(raw, bytes(expected_raw))
        self.assertEqual(upiu_out, oracle_upiu(32, 0, 0, DIR_READ, 4096 * 258, cdb))

        # READ(16)/WRITE(16) with a large 64-bit LBA, full 16-byte CDB.
        lba16 = 0x123456789ABCDEF0
        for write, opcode in ((0, 0x88), (1, 0x8A)):
            line = f"RW {write} 1 {lba16} 1 512 0"
            out = self._harness([line])[0]
            self.assertEqual(out, oracle_rw(write, 1, lba16, 1, 512, 0))
            cdb16 = bytes.fromhex(out.split()[5])
            self.assertEqual(cdb16[0], opcode)
            self.assertEqual(cdb16[2:10], lba16.to_bytes(8, "big"))
            self.assertEqual(cdb16[10:14], (1).to_bytes(4, "big"))
            self.assertEqual(cdb16[1], 0)
            self.assertEqual(cdb16[14:16], bytes(2))
            self.assertEqual(out.split()[3], str(DIR_WRITE if write else DIR_READ))
            self.assertEqual(out.split()[4], "512")
            pattern = bytes(range(0x10, 0x20))
            uout = self._harness(
                [f"U 40 127 254 {DIR_WRITE if write else DIR_READ} {0xDEADBEEF}"
                 f" {pattern.hex()}"]
            )[0]
            self.assertEqual(
                uout,
                oracle_upiu(40, 127, 254, DIR_WRITE if write else DIR_READ,
                            0xDEADBEEF, pattern),
            )
            uraw = bytes.fromhex(uout.split()[2])
            self.assertEqual(uraw[0], 0x01)
            self.assertEqual(uraw[1], 0x20 if write else 0x40)
            self.assertEqual(uraw[2], 0x7F)
            self.assertEqual(uraw[3], 0xFE)
            self.assertEqual(uraw[4], 0x00)
            self.assertEqual(uraw[12:16], (0xDEADBEEF).to_bytes(4, "big"))
            self.assertEqual(uraw[16:32], pattern)
            self.assertEqual(uraw[32:40], bytes([0xAA]) * 8)

        # READ CAPACITY(10) UPIU: flags READ 0x40, transfer length 8.
        rc10_cdb = bytes.fromhex(
            self._harness(["RC10 0 0"])[0].split()[3]
        )
        uout = self._harness([f"U 32 0 3 1 8 {rc10_cdb.hex()}"])[0]
        self.assertEqual(uout, oracle_upiu(32, 0, 3, DIR_READ, 8, rc10_cdb))
        uraw = bytes.fromhex(uout.split()[2])
        self.assertEqual(uraw[1], 0x40)
        self.assertEqual(uraw[12:16], (8).to_bytes(4, "big"))
        self.assertEqual(uraw[16], 0x25)

        # READ CAPACITY(16) CDB full bytes.
        rc16_line = self._harness([f"RC16 {0x123456789ABCDEF0} 32"])[0]
        self.assertEqual(
            rc16_line, oracle_read_capacity16(0x123456789ABCDEF0, 32)
        )
        rc16_cdb = bytes.fromhex(rc16_line.split()[3])
        self.assertEqual(rc16_cdb[0:2], bytes([0x9E, 0x10]))
        self.assertEqual(rc16_cdb[2:10], (0x123456789ABCDEF0).to_bytes(8, "big"))
        self.assertEqual(rc16_cdb[10:14], (32).to_bytes(4, "big"))
        self.assertEqual(rc16_cdb[14:16], bytes(2))

    def test_12_response_upiu_oracle(self) -> None:
        # Five outcome branches, full field check through the Python oracle.
        good = build_rsp(tag=7, response=0, status=0, residual=0, sense_len=0)
        self.assertEqual(len(good), 52)
        line = f"R {good.hex()} 0 0 0"
        self.assertEqual(self._harness([line])[0], oracle_response(good, 0, 0, 0))
        fields = self._harness([line])[0].split()
        self.assertEqual(int(fields[1]), OK)
        self.assertEqual(int(fields[2]), 7)       # task_tag from rsp[3]
        self.assertEqual(int(fields[3]), 0)       # ocs
        self.assertEqual(int(fields[4]), 0)       # response from rsp[6]
        self.assertEqual(int(fields[5]), 0)       # status from rsp[7]
        self.assertEqual(int(fields[6]), 0)       # residual BE32
        self.assertEqual(int(fields[7]), 0)       # sense_len BE16
        self.assertEqual(int(fields[8]), OUTCOME_SUCCESS)
        self.assertEqual(int(fields[9]), 0)       # short_transfer
        self.assertEqual(int(fields[10]), 1)      # is_clean_success

        # ocs_raw high nibble masked: 0x10 -> ocs 0 -> SUCCESS.
        out = self._harness([f"R {good.hex()} 16 0 0"])[0]
        self.assertEqual(out, oracle_response(good, 0x10, 0, 0))
        self.assertEqual(out.split()[3], "0")
        self.assertEqual(out.split()[8], str(OUTCOME_SUCCESS))
        # 0xF0 -> ocs still 0.
        self.assertEqual(
            self._harness([f"R {good.hex()} 240 0 0"])[0],
            oracle_response(good, 0xF0, 0, 0),
        )

        # Residual sets short_transfer but keeps SUCCESS outcome.
        short = build_rsp(tag=1, response=0, status=0, residual=0x1234,
                          sense_len=0)
        out = self._harness([f"R {short.hex()} 0 0 0"])[0]
        self.assertEqual(out, oracle_response(short, 0, 0, 0))
        self.assertEqual(out.split()[6], str(0x1234))
        self.assertEqual(out.split()[8], str(OUTCOME_SUCCESS))
        self.assertEqual(out.split()[9], "1")
        self.assertEqual(out.split()[10], "0")

        # OCS error has priority over UPIU/CHECK CONDITION and keeps fields.
        sense18 = build_fixed_sense(
            rc_byte=0x70, key_byte=0x06, info=0x12345678, add_len=10,
            asc=0x29, ascq=0x00, length=18,
        )
        cc = build_rsp(tag=3, response=0, status=0x02, residual=0x42,
                       sense_len=18, sense=sense18)
        out = self._harness([f"R {cc.hex()} 3 0 0"])[0]
        self.assertEqual(out, oracle_response(cc, 3, 0, 0))
        fields = out.split()
        self.assertEqual(fields[3], "3")
        self.assertEqual(fields[4], "0")
        self.assertEqual(fields[5], "2")
        self.assertEqual(fields[6], str(0x42))
        self.assertEqual(fields[7], "18")
        self.assertEqual(fields[8], str(OUTCOME_OCS_ERROR))
        self.assertEqual(fields[11], "0")  # sense_valid false

        # UPIU error priority over CHECK CONDITION.
        upiu_err = build_rsp(tag=3, response=1, status=0x02, residual=0,
                             sense_len=18, sense=sense18)
        out = self._harness([f"R {upiu_err.hex()} 0 0 0"])[0]
        self.assertEqual(out, oracle_response(upiu_err, 0, 0, 0))
        self.assertEqual(out.split()[4], "1")
        self.assertEqual(out.split()[8], str(OUTCOME_UPIU_ERROR))
        self.assertEqual(out.split()[11], "0")

        # CHECK CONDITION with fixed sense parsed.
        out = self._harness([f"R {cc.hex()} 0 1 3"])[0]
        self.assertEqual(out, oracle_response(cc, 0, 1, 3))
        fields = out.split()
        self.assertEqual(int(fields[8]), OUTCOME_SCSI_CHECK_CONDITION)
        self.assertEqual(int(fields[11]), 1)          # sense_valid
        self.assertEqual(int(fields[12]), 0x70)       # response_code
        self.assertEqual(int(fields[13]), 6)          # UNIT ATTENTION
        self.assertEqual(int(fields[14]), 0x12345678)
        self.assertEqual(int(fields[15]), 1)          # has_asc
        self.assertEqual(int(fields[16]), 0x29)       # asc
        self.assertEqual(int(fields[17]), 0x00)       # ascq

        # CHECK CONDITION with add_len=4 (no ASC/ASCQ) and high header bits.
        sense4 = build_fixed_sense(
            rc_byte=0x70, key_byte=0x05, info=0x01020304, add_len=4,
            length=12,
        )
        cc4 = build_rsp(tag=7, response=0, status=0x02, residual=0,
                        sense_len=12, rsp0=0x61, rsp4=0x10, sense=sense4)
        out = self._harness([f"R {cc4.hex()} 0 0 0"])[0]
        self.assertEqual(out, oracle_response(cc4, 0, 0, 0))
        fields = out.split()
        self.assertEqual(fields[8], str(OUTCOME_SCSI_CHECK_CONDITION))
        self.assertEqual(fields[11], "1")
        self.assertEqual(fields[13], "5")
        self.assertEqual(fields[14], str(0x01020304))
        self.assertEqual(fields[15], "0")
        self.assertEqual(fields[16], "0")
        self.assertEqual(fields[17], "0")

        # Descriptor sense 0x72: outcome stays CHECK CONDITION, sense invalid.
        desc = build_rsp(tag=1, response=0, status=0x02, sense_len=8,
                         sense=bytes([0x72, 0x06, 0, 0, 0, 0, 0, 0]))
        out = self._harness([f"R {desc.hex()} 0 0 0"])[0]
        self.assertEqual(out, oracle_response(desc, 0, 0, 0))
        self.assertEqual(out.split()[8], str(OUTCOME_SCSI_CHECK_CONDITION))
        self.assertEqual(out.split()[5], "2")
        self.assertEqual(out.split()[7], "8")
        self.assertEqual(out.split()[11], "0")

        # OTHER status BUSY keeps raw status byte.
        busy = build_rsp(tag=2, response=0, status=0x08, sense_len=0)
        out = self._harness([f"R {busy.hex()} 0 0 0"])[0]
        self.assertEqual(out, oracle_response(busy, 0, 0, 0))
        self.assertEqual(out.split()[5], "8")
        self.assertEqual(out.split()[8], str(OUTCOME_SCSI_STATUS_OTHER))

        # Tag mismatch is a hard error with untouched sentinel outputs.
        wrong_tag = build_rsp(tag=4, response=0, status=0)
        out = self._harness([f"R {wrong_tag.hex()} 0 1 5"])[0]
        self.assertEqual(out, fmt_r(ERR_TAG, RESP_SENTINEL_FIELDS))
        self.assertEqual(
            self._harness([f"R {wrong_tag.hex()} 0 1 5"])[0],
            oracle_response(wrong_tag, 0, 1, 5),
        )
        # Disabled tag check ignores the tag mismatch.
        out = self._harness([f"R {wrong_tag.hex()} 0 0 5"])[0]
        self.assertEqual(out, oracle_response(wrong_tag, 0, 0, 5))
        self.assertEqual(out.split()[2], "4")

        # sense_len=19 is a hard length error.
        bad_len = build_rsp(tag=0, response=0, status=0, sense_len=19)
        out = self._harness([f"R {bad_len.hex()} 0 0 0"])[0]
        self.assertEqual(out, fmt_r(ERR_SENSE_LEN, RESP_SENTINEL_FIELDS))
        self.assertEqual(out, oracle_response(bad_len, 0, 0, 0))

        # Format hard errors: short buffer, transaction, command set.
        self.assertEqual(
            self._harness([f"R {good[:51].hex()} 0 0 0"])[0],
            fmt_r(ERR_LEN, RESP_SENTINEL_FIELDS),
        )
        bad_trans = build_rsp(tag=0, response=0, status=0, rsp0=0x20)
        self.assertEqual(
            self._harness([f"R {bad_trans.hex()} 0 0 0"])[0],
            fmt_r(ERR_TRANSACTION, RESP_SENTINEL_FIELDS),
        )
        self.assertEqual(
            self._harness([f"R {bad_trans.hex()} 0 0 0"])[0],
            oracle_response(bad_trans, 0, 0, 0),
        )
        bad_set = build_rsp(tag=0, response=0, status=0, rsp4=0x01)
        self.assertEqual(
            self._harness([f"R {bad_set.hex()} 0 0 0"])[0],
            fmt_r(ERR_COMMAND_SET, RESP_SENTINEL_FIELDS),
        )

        # Extra trailing bytes beyond the 52-byte response are allowed.
        long_rsp = build_rsp(tag=11, response=0, status=0, total_len=60)
        out = self._harness([f"R {long_rsp.hex()} 0 0 0"])[0]
        self.assertEqual(out, oracle_response(long_rsp, 0, 0, 0))
        self.assertEqual(out.split()[2], "11")

    def test_13_sense_oracle_cases(self) -> None:
        # Unit attention (sense key 6) power-on/reset asc 0x29, 18 bytes.
        data = build_fixed_sense(
            rc_byte=0x70, key_byte=0x06, info=0xDEADBEEF, add_len=10,
            asc=0x29, ascq=0x00, length=18,
        )
        out = self._harness([f"S {data.hex()}"])[0]
        self.assertEqual(out, oracle_sense(data))
        fields = out.split()
        self.assertEqual(int(fields[1]), SENSE_OK)
        self.assertEqual(int(fields[2]), 0x70)
        self.assertEqual(int(fields[3]), 0x06)
        self.assertEqual(int(fields[4]), 0xDEADBEEF)
        self.assertEqual(int(fields[5]), 1)
        self.assertEqual(int(fields[6]), 0x29)
        self.assertEqual(int(fields[7]), 0x00)

        # add_len=4 total=12: no ASC/ASCQ even with 18 bytes present.
        data4 = build_fixed_sense(
            rc_byte=0x70, key_byte=0x05, info=0x01020304, add_len=4,
            length=18,
        )
        out = self._harness([f"S {data4.hex()}"])[0]
        self.assertEqual(out, oracle_sense(data4))
        fields = out.split()
        self.assertEqual(fields[1], str(SENSE_OK))
        self.assertEqual(fields[3], "5")
        self.assertEqual(fields[5], "0")
        self.assertEqual(fields[6], "0")
        self.assertEqual(fields[7], "0")

        # 0x71 deferred error accepted; valid bit masked (0xF0 -> 0x70).
        data71 = build_fixed_sense(
            rc_byte=0x71, key_byte=0x82, info=0xFFFFFFFF, add_len=10,
            asc=0xAB, ascq=0xCD, length=18,
        )
        out = self._harness([f"S {data71.hex()}"])[0]
        self.assertEqual(out, oracle_sense(data71))
        self.assertEqual(out.split()[2], "113")  # 0x71
        self.assertEqual(out.split()[3], "2")
        data_f0 = build_fixed_sense(rc_byte=0xF0, key_byte=0x86,
                                    info=1, add_len=10, asc=1, ascq=2,
                                    length=18)
        out = self._harness([f"S {data_f0.hex()}"])[0]
        self.assertEqual(out, oracle_sense(data_f0))
        self.assertEqual(out.split()[2], "112")  # 0x70
        self.assertEqual(out.split()[3], "6")

        # Exact 18-byte total accepted; 17-byte truncated.
        exact = build_fixed_sense(add_len=10, length=18)
        self.assertEqual(
            self._harness([f"S {exact.hex()}"])[0], oracle_sense(exact)
        )
        self.assertEqual(
            self._harness([f"S {exact[:17].hex()}"])[0],
            fmt_s(SENSE_ERR_TRUNCATED, SENSE_SENTINEL_FIELDS),
        )
        # add_len=4 total 12 exact / 11 truncated.
        exact4 = build_fixed_sense(add_len=4, length=12)
        self.assertEqual(
            self._harness([f"S {exact4.hex()}"])[0], oracle_sense(exact4)
        )
        trunc4 = build_fixed_sense(add_len=4, length=11)
        self.assertEqual(
            self._harness([f"S {trunc4.hex()}"])[0],
            fmt_s(SENSE_ERR_TRUNCATED, SENSE_SENTINEL_FIELDS),
        )
        # data_len < 8 truncated, including empty data.
        self.assertEqual(
            self._harness(["S "])[0],
            fmt_s(SENSE_ERR_TRUNCATED, SENSE_SENTINEL_FIELDS),
        )
        short7 = build_fixed_sense(length=7)
        self.assertEqual(
            self._harness([f"S {short7.hex()}"])[0],
            fmt_s(SENSE_ERR_TRUNCATED, SENSE_SENTINEL_FIELDS),
        )
        # add_len=255 but only 18 bytes delivered.
        bad = bytearray(build_fixed_sense(add_len=10, length=18))
        bad[7] = 255
        self.assertEqual(
            self._harness([f"S {bytes(bad).hex()}"])[0],
            fmt_s(SENSE_ERR_TRUNCATED, SENSE_SENTINEL_FIELDS),
        )
        # Descriptor formats rejected explicitly.
        for byte0 in (0x72, 0x73):
            d = bytearray(18)
            d[0] = byte0
            d[7] = 10
            self.assertEqual(
                self._harness([f"S {bytes(d).hex()}"])[0],
                fmt_s(SENSE_ERR_UNSUPPORTED_FORMAT, SENSE_SENTINEL_FIELDS),
            )

    def test_14_boundaries_and_canary(self) -> None:
        cdb = bytes(range(16))
        # LUN 0x7f accepted, 0x80 rejected with untouched canary.
        out = self._harness([f"U 32 127 1 1 8 {cdb.hex()}"])[0]
        self.assertEqual(out, oracle_upiu(32, 127, 1, DIR_READ, 8, cdb))
        self.assertEqual(out.split()[1], str(OK))
        out = self._harness([f"U 32 128 1 1 8 {cdb.hex()}"])[0]
        self.assertEqual(out, f"U {ERR_LUN} {UPIU_SENTINEL.hex()}")
        # Short capacity, bad direction, direction/length mismatch.
        self.assertEqual(
            self._harness([f"U 31 0 0 1 8 {cdb.hex()}"])[0],
            f"U {ERR_LEN} {UPIU_SENTINEL.hex()}",
        )
        self.assertEqual(
            self._harness([f"U 32 0 0 3 8 {cdb.hex()}"])[0],
            f"U {ERR_PARAM} {UPIU_SENTINEL.hex()}",
        )
        self.assertEqual(
            self._harness([f"U 32 0 0 0 1 {cdb.hex()}"])[0],
            f"U {ERR_DIR} {UPIU_SENTINEL.hex()}",
        )
        self.assertEqual(
            self._harness([f"U 32 0 0 1 0 {cdb.hex()}"])[0],
            f"U {ERR_DIR} {UPIU_SENTINEL.hex()}",
        )
        self.assertEqual(
            self._harness([f"U 32 0 0 2 0 {cdb.hex()}"])[0],
            f"U {ERR_DIR} {UPIU_SENTINEL.hex()}",
        )
        # Canary beyond 32 bytes stays untouched on success.
        out = self._harness([f"U 32 0 0 0 0 {cdb.hex()}"])[0]
        self.assertEqual(bytes.fromhex(out.split()[2])[32:],
                         bytes([0xAA]) * 8)
        self.assertEqual(out.split()[1], str(OK))

        # RW boundary matrix through the oracle (errors keep sentinel).
        cases = [
            "RW 0 0 0 0 4096 0",                 # blocks=0
            "RW 0 0 0 1 0 0",                    # sector_size=0
            "RW 0 0 0 1 3000 0",                 # not power of two
            f"RW 0 0 0 65536 512 0",             # 10-byte block limit
            f"RW 0 0 4294967295 2 512 0",        # 10-byte last LBA wrap
            f"RW 0 0 4294967296 1 512 0",        # 10-byte LBA > 32 bits
            f"RW 0 1 0 1048576 4096 0",          # xfer overflow BE32
            f"RW 0 1 0 2 2147483648 0",          # xfer overflow BE32
            "RW 0 1 99 2 4096 100",              # capacity overflow by 1
            "RW 0 1 100 1 4096 100",             # lba == capacity
        ]
        lines = cases + [
            f"RW 0 0 0 65535 512 0",             # accepted
            f"RW 0 0 4294967295 1 512 0",        # accepted
            f"RW 0 1 98 2 4096 100",             # accepted exact end
        ]
        outs = self._harness(lines)
        expected_cases = [
            oracle_rw(0, 0, 0, 0, 4096, 0),
            oracle_rw(0, 0, 0, 1, 0, 0),
            oracle_rw(0, 0, 0, 1, 3000, 0),
            oracle_rw(0, 0, 0, 65536, 512, 0),
            oracle_rw(0, 0, 4294967295, 2, 512, 0),
            oracle_rw(0, 0, 4294967296, 1, 512, 0),
            oracle_rw(0, 1, 0, 1048576, 4096, 0),
            oracle_rw(0, 1, 0, 2, 2147483648, 0),
            oracle_rw(0, 1, 99, 2, 4096, 100),
            oracle_rw(0, 1, 100, 1, 4096, 100),
            oracle_rw(0, 0, 0, 65535, 512, 0),
            oracle_rw(0, 0, 4294967295, 1, 512, 0),
            oracle_rw(0, 1, 98, 2, 4096, 100),
        ]
        self.assertEqual(outs, expected_cases)
        for idx in range(len(cases)):
            fields = outs[idx].split()
            self.assertNotEqual(int(fields[1]), OK, f"case {cases[idx]}")
            self.assertEqual(fields[2], str(SIZE_SENTINEL))
            self.assertEqual(fields[3], str(DIR_SENTINEL))
            self.assertEqual(fields[4], str(XFER_SENTINEL))
            self.assertEqual(fields[5], CDB_SENTINEL.hex())
        self.assertEqual(int(outs[len(cases) + 2].split()[4]), 2 * 4096)

    # ---------------------------------------------------------------- #
    # Random independent model comparison                               #
    # ---------------------------------------------------------------- #

    def test_20_random_model_5000_cases(self) -> None:
        rng = random.Random(0x22320270103)
        total = 6500
        lines: list[str] = []
        expected: list[str] = []

        for _ in range(total):
            kind = rng.randrange(100)
            if kind < 5:
                lines.append("TUR")
                expected.append(oracle_tur())
            elif kind < 13:
                alloc = rng.choice(
                    [0, 1, 18, 36, 255, 256, rng.randrange(0, 300),
                     rng.randrange(0, 1 << 32)]
                )
                lines.append(f"RS {alloc}")
                expected.append(oracle_request_sense(alloc))
            elif kind < 23:
                evpd = rng.choice([0, 1, 0, 1, 1])
                page = rng.choice(
                    [0, 0, 0x80, 0x83, 0xFF, rng.randrange(0, 256)]
                )
                alloc = rng.choice(
                    [0, 1, 36, 255, 256, rng.randrange(0, 300)]
                )
                lines.append(f"INQ {evpd} {page} {alloc}")
                expected.append(oracle_inquiry(evpd, page, alloc))
            elif kind < 31:
                lba = rng.choice(
                    [0, 0xFFFFFFFF, rng.randrange(0, 1 << 32)]
                )
                pmi = rng.choice([0, 1, 2, 255, rng.randrange(0, 10)])
                lines.append(f"RC10 {lba} {pmi}")
                expected.append(oracle_read_capacity10(lba, pmi))
            elif kind < 39:
                lba = rng.choice(
                    [0, 1, 0xFFFFFFFFFFFFFFFF,
                     rng.randrange(0, 1 << 64)]
                )
                alloc = rng.choice(
                    [0, 1, 31, 32, 33, 4096, 4097,
                     rng.randrange(0, 5000)]
                )
                lines.append(f"RC16 {lba} {alloc}")
                expected.append(oracle_read_capacity16(lba, alloc))
            elif kind < 44:
                lines.append("SYNC")
                expected.append(oracle_sync())
            elif kind < 70:
                is_write = rng.choice([0, 1])
                use_16 = rng.choice([0, 1])
                lba = rng.choice([
                    0, 1, 2, 98, 99, 100, 0xFFFFFFFF, 0x100000000,
                    0xFFFFFFFFFFFFFFFF,
                    rng.randrange(0, 1 << 64),
                    rng.randrange(0, 1 << 33),
                ])
                blocks = rng.choice([
                    0, 1, 2, 0xFFFF, 0x10000, 0xFFFFFFFF,
                    rng.randrange(0, 1 << 32),
                    rng.randrange(0, 1 << 20),
                ])
                sector = rng.choice([
                    0, 1, 512, 4096, 3000, 0x80000000,
                    rng.randrange(0, 1 << 32),
                    1 << rng.randrange(0, 32),
                ])
                cap = rng.choice([
                    0, 1, 100, 101, 1000, 0xFFFFFFFF,
                    rng.randrange(0, 1 << 64),
                    rng.randrange(0, 1 << 20),
                ])
                lines.append(
                    f"RW {is_write} {use_16} {lba} {blocks} {sector} {cap}"
                )
                expected.append(
                    oracle_rw(is_write, use_16, lba, blocks, sector, cap)
                )
            elif kind < 84:
                out_cap = rng.choice([0, 31, 32, 40, 64])
                lun = rng.choice(
                    [0, 1, 0x7E, 0x7F, 0x80, 0xFF, rng.randrange(0, 256)]
                )
                tag = rng.randrange(0, 256)
                dirv = rng.choice([0, 1, 2, 3, 255])
                xfer = rng.choice([
                    0, 1, 8, 32, 4096, 0xFFFFFFFF,
                    rng.randrange(0, 1 << 32),
                ])
                cdb_b = bytes(rng.randrange(256) for _ in range(16))
                lines.append(
                    f"U {out_cap} {lun} {tag} {dirv} {xfer} {cdb_b.hex()}"
                )
                expected.append(
                    oracle_upiu(out_cap, lun, tag, dirv, xfer, cdb_b)
                )
            elif kind < 94:
                rlen = rng.choice([0, 1, 51, 52, 53, 60, 64])
                rsp_b = bytearray(rng.randrange(256) for _ in range(rlen))
                if rlen >= 52:
                    rsp_b[0] = rng.choice([0x21, 0x61, 0x01, 0x20, 0xFF])
                    rsp_b[4] = rng.choice([0x00, 0x10, 0x01, 0xF0])
                    # Sometimes inject a complete/partial fixed sense.
                    rsp_b[32:34] = rng.choice(
                        [0, 8, 12, 18, 19, 0x1234, rng.randrange(0, 30)]
                    ).to_bytes(2, "big")
                    if rng.randrange(4) == 0:
                        sdata = build_fixed_sense(
                            rc_byte=rng.choice([0x70, 0x71, 0x72, 0xF0]),
                            key_byte=rng.choice([0, 5, 6, 0x86]),
                            info=rng.randrange(0, 1 << 32),
                            add_len=rng.choice([0, 4, 5, 10, 18, 255]),
                            asc=rng.randrange(256),
                            ascq=rng.randrange(256),
                            length=18,
                        )
                        rsp_b[34:52] = sdata
                        rsp_b[32:34] = rng.choice(
                            [0, 8, 12, 18, 19, 20]
                        ).to_bytes(2, "big")
                ocs_raw = rng.choice(
                    [0, 1, 7, 0x0F, 0x10, 0xF0, 0xFF,
                     rng.randrange(256)]
                )
                check = rng.choice([0, 1])
                expected_tag = rng.randrange(256)
                if check and rlen >= 52 and rng.randrange(3) == 0:
                    expected_tag = rsp_b[3]
                rsp_hex = bytes(rsp_b).hex() or "-"
                lines.append(
                    f"R {rsp_hex} {ocs_raw} {check} {expected_tag}"
                )
                expected.append(
                    oracle_response(bytes(rsp_b), ocs_raw, check, expected_tag)
                )
            else:
                slen = rng.choice([0, 1, 7, 8, 11, 12, 13, 15, 17, 18, 20, 30])
                sdata = bytearray(rng.randrange(256) for _ in range(slen))
                if slen >= 1:
                    sdata[0] = rng.choice(
                        [0x70, 0x71, 0x72, 0x73, 0xF0, 0xF1]
                    )
                if slen >= 8:
                    sdata[2] = rng.randrange(256)
                    sdata[3:7] = rng.randrange(0, 1 << 32).to_bytes(4, "big")
                    sdata[7] = rng.choice(
                        [0, 1, 4, 5, 10, 18, 255, rng.randrange(256)]
                    )
                if slen >= 14:
                    sdata[12] = rng.randrange(256)
                    sdata[13] = rng.randrange(256)
                sense_hex = bytes(sdata).hex() or "-"
                lines.append(f"S {sense_hex}")
                expected.append(oracle_sense(bytes(sdata)))

        self.assertGreaterEqual(total, 5000)
        outs = self._harness(lines)
        for idx, (got, want) in enumerate(zip(outs, expected)):
            if got != want:
                self.fail(
                    f"random case {idx}: input={lines[idx]!r} "
                    f"got={got!r} want={want!r}"
                )
        self.assertEqual(len(outs), len(expected))

    # ---------------------------------------------------------------- #
    # Real C source mutants (compile OK, self-test must FAIL)           #
    # ---------------------------------------------------------------- #

    MUTANTS = (
        (
            "lun-limit-raised-to-0x80",
            "    if (lun > UFS_SCSI_LUN_MAX) {\n"
            "        return UFS_SCSI_ERR_LUN;",
            "    if (lun > 0x80u) {\n"
            "        return UFS_SCSI_ERR_LUN;",
        ),
        (
            "read-direction-flag-swapped",
            "        flags = UFS_SCSI_UPIU_FLAG_READ;",
            "        flags = UFS_SCSI_UPIU_FLAG_WRITE;",
        ),
        (
            "expected-transfer-len-little-endian",
            "    scsi_put_be32(out + UFS_SCSI_UPIU_OFF_EXP_DATA_TRANSFER_LEN,\n"
            "                  xfer_len_bytes);",
            "    out[12] = (uint8_t)(xfer_len_bytes & 0xFFu);\n"
            "    out[13] = (uint8_t)((xfer_len_bytes >> 8) & 0xFFu);\n"
            "    out[14] = (uint8_t)((xfer_len_bytes >> 16) & 0xFFu);\n"
            "    out[15] = (uint8_t)((xfer_len_bytes >> 24) & 0xFFu);",
        ),
        (
            "read10-lba-offset-shifted",
            "        scsi_put_be32(out_cdb + 2, (uint32_t)lba);",
            "        scsi_put_be32(out_cdb + 3, (uint32_t)lba);",
        ),
        (
            "check-condition-treated-as-success",
            "    } else if (status == UFS_SCSI_STATUS_GOOD) {",
            "    } else if (status != UFS_SCSI_STATUS_BUSY) {",
        ),
        (
            "sense-truncation-limit-relaxed",
            "    if (total > data_len) {\n"
            "        return UFS_SCSI_SENSE_ERR_TRUNCATED;\n"
            "    }",
            "    if (total > data_len + 8u) {\n"
            "        return UFS_SCSI_SENSE_ERR_TRUNCATED;\n"
            "    }",
        ),
        (
            "sense-descriptor-format-accepted",
            "    if (rc != 0x70u && rc != 0x71u) {\n"
            "        return UFS_SCSI_SENSE_ERR_UNSUPPORTED_FORMAT;\n"
            "    }",
            "    if (rc != 0x70u && rc != 0x71u && rc != 0x72u && rc != 0x73u) {\n"
            "        return UFS_SCSI_SENSE_ERR_UNSUPPORTED_FORMAT;\n"
            "    }",
        ),
        (
            "response-sense-len-little-endian",
            "    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);",
            "    return (uint16_t)(((uint16_t)p[1] << 8) | (uint16_t)p[0]);",
        ),
        (
            "response-tag-check-disabled",
            "    if (check_task_tag && rsp[UFS_SCSI_UPIU_OFF_TASK_TAG] != expected_task_tag) {\n"
            "        return UFS_SCSI_ERR_TAG;\n"
            "    }",
            "    if (check_task_tag && rsp[UFS_SCSI_UPIU_OFF_TASK_TAG] != expected_task_tag &&\n"
            "        expected_task_tag == 0xFFu) {\n"
            "        return UFS_SCSI_ERR_TAG;\n"
            "    }",
        ),
        (
            "ocs-high-nibble-not-masked",
            "    ocs = (uint8_t)(ocs_raw & UFS_SCSI_OCS_MASK);",
            "    ocs = (uint8_t)ocs_raw;",
        ),
        (
            "capacity-boundary-off-by-one",
            "        if ((uint64_t)blocks > capacity_lbas - lba) {\n"
            "            return UFS_SCSI_ERR_RANGE;\n"
            "        }",
            "        if ((uint64_t)blocks >= capacity_lbas - lba) {\n"
            "            return UFS_SCSI_ERR_RANGE;\n"
            "        }",
        ),
    )

    def test_30_mutations_fail_the_self_test(self) -> None:
        source = SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(
            len(self.MUTANTS), 6, "the card requires at least 6 real mutants"
        )
        include = str(MODULE_DIR / "include")
        with tempfile.TemporaryDirectory(prefix="ufs-scsi-mut-") as mut_tmp:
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
                    mutant_src = work / f"ufs_scsi_{name}.c"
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
