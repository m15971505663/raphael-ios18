"""Host tests for drivers/protocol/pmic-keys (T-M2-22 PMIC key debounce core).

The tests catch:
  - board.toml [keys] drift (sources, codes, active_low, 15 ms volume-up
    debounce) and VOLUP 14999/15000 us boundary errors;
  - PON pm8941_pwrkey_irq drift: priming rule, debounce window ignore without
    refreshing the deadline, release-only refresh, synthetic press before a
    release when last_status == 0, debounce window disabled at 0 us,
    per-key time regression rejection, uint64 saturation at UINT64_MAX;
  - VOLUP stable-sample debounce drift: candidate confirm/cancel, exact
    >= boundary, active_low polarity, time regression rejection;
  - queue FIFO ordering, 16-slot capacity, explicit ERR_FULL, sticky overflow
    flag preserved across pops until init, partial synthetic pair enqueue;
  - pmic_keys_hw_debounce_us formula drift over all 256 val values for both
    GEN2 (mask 0xf) and GEN1 (mask 0x7), exact integer division;
  - reboot reason bitfield encode/decode drift: shift 0/8 rejection, width
    boundaries, magic out-of-range rejected without truncation, preserved
    non-field bits, round trips;
  - freestanding core object has zero undefined external symbols (nm -u) and
    no libc/system headers, UBSan and (CI) ASan clean;
  - 9 real C source mutants that must still compile and must fail the C
    self-test with a FAIL diagnostic.

An independent Python reference model (written from the protocol contract,
not from the C source) is compared step by step against the C --harness over
more than 5000 randomized (key, raw, now_us) steps across four configs.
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
MODULE_DIR = ROOT / "drivers" / "protocol" / "pmic-keys"
HEADER = MODULE_DIR / "include" / "pmic_keys.h"
SOURCE = MODULE_DIR / "src" / "pmic_keys.c"
CTEST = MODULE_DIR / "tests" / "test_pmic_keys.c"
README = MODULE_DIR / "README.md"
BOARD = ROOT / "boards" / "raphael" / "board.toml"

PINNED_MAINLINE_COMMIT = "adc218676eef25575469234709c2d87185ca223a"
PINNED_RAPHAEL_DTS_COMMIT = "59220a048d04516e7fe1dfc094507930166a1e60"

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

# Status codes (keep in sync with enum pmic_keys_status).
OK = 0
ERR_ARG = -1
ERR_KEY = -2
ERR_TIME = -3
ERR_EMPTY = -4
ERR_FULL = -5

KEY_POWER = 0
KEY_VOLDOWN = 1
KEY_VOLUP = 2
QUEUE_CAP = 16
UINT64_MAX = (1 << 64) - 1


def _compiler() -> str:
    cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise unittest.SkipTest("no host C compiler available")
    return cc


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def _format_events(events: list[tuple[int, int, int]]) -> str:
    return " ".join(f"{k}:{p}:{n}" for k, p, n in events)


def _format_step(rc: int, overflow: bool, events: list[tuple[int, int, int]]) -> str:
    line = f"STEP {rc} {1 if overflow else 0} {len(events)}"
    if events:
        line += " " + _format_events(events)
    return line


class _PmicKeysModel:
    """Independent Python model of the documented key state machines."""

    def __init__(
        self,
        power_sw_us: int,
        voldown_sw_us: int,
        volup_debounce_us: int,
        volup_active_low: int,
        enabled_mask: int,
    ) -> None:
        self.cfg = {
            KEY_POWER: {
                "enabled": bool(enabled_mask & 1),
                "sw": power_sw_us,
            },
            KEY_VOLDOWN: {
                "enabled": bool(enabled_mask & 2),
                "sw": voldown_sw_us,
            },
            KEY_VOLUP: {
                "enabled": bool(enabled_mask & 4),
                "deb": volup_debounce_us,
                "active_low": bool(volup_active_low),
            },
        }
        self.states = [
            {
                "primed": False,
                "last_status": False,
                "stable": False,
                "candidate": False,
                "candidate_since": 0,
                "sw_end": 0,
                "has_time": False,
                "last_now": 0,
            }
            for _ in range(3)
        ]
        self.queue: list[tuple[int, int, int]] = []
        self.overflow = False

    def _push(self, key: int, pressed: bool, now_us: int) -> int:
        if len(self.queue) >= QUEUE_CAP:
            self.overflow = True
            return ERR_FULL
        self.queue.append((key, 1 if pressed else 0, now_us))
        return OK

    def drain(self) -> list[tuple[int, int, int]]:
        events = self.queue
        self.queue = []
        return events

    def input(self, key: int, raw: int, now_us: int) -> int:
        if key < 0 or key >= 3:
            return ERR_KEY
        cfg = self.cfg[key]
        if not cfg["enabled"]:
            return OK
        st = self.states[key]
        if st["has_time"] and now_us < st["last_now"]:
            return ERR_TIME
        st["last_now"] = now_us
        st["has_time"] = True

        if key == KEY_VOLUP:
            pressed = (raw == 0) if cfg["active_low"] else (raw != 0)
            if not st["primed"]:
                if not pressed:
                    st["primed"] = True
                    st["stable"] = False
                    st["candidate"] = False
                    st["candidate_since"] = now_us
                else:
                    st["stable"] = True
                return OK
            if pressed == st["stable"]:
                st["candidate"] = st["stable"]
                st["candidate_since"] = now_us
                return OK
            if pressed != st["candidate"]:
                st["candidate"] = pressed
                st["candidate_since"] = now_us
                return OK
            if now_us - st["candidate_since"] >= cfg["deb"]:
                st["stable"] = st["candidate"]
                st["candidate_since"] = now_us
                return self._push(key, st["stable"], now_us)
            return OK

        status_bit = 1 if key == KEY_POWER else 2
        pressed = (raw & status_bit) != 0
        if not st["primed"]:
            if not pressed:
                st["primed"] = True
                st["last_status"] = False
            return OK
        sw = cfg["sw"]
        if sw != 0 and now_us < st["sw_end"]:
            return OK
        if sw != 0 and not pressed:
            st["sw_end"] = min(UINT64_MAX, now_us + sw)
        rc = OK
        if not st["last_status"] and not pressed:
            rc = self._push(key, True, now_us)
        st["last_status"] = pressed
        rc2 = self._push(key, pressed, now_us)
        if rc == OK:
            rc = rc2
        return rc


class PmicKeysTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="pmic-keys-test-")
        cls.addClassCleanup(cls._tmp.cleanup)
        tmp = Path(cls._tmp.name)
        cls.cc = _compiler()
        cls.include = MODULE_DIR / "include"
        cls.obj = tmp / "pmic_keys.o"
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

    def test_00_readme_and_header_contract(self) -> None:
        readme = README.read_text(encoding="utf-8")
        for snippet in (
            PINNED_MAINLINE_COMMIT,
            PINNED_RAPHAEL_DTS_COMMIT,
            "boards/raphael/board.toml:661-678",
            "pm8941-pwrkey.c:33-36",
            "pm8941-pwrkey.c:148-187",
            "pm8941-pwrkey.c:189-220",
            "pm8941-pwrkey.c:245-260",
            "pm8150.dtsi:50,55-58,65-68",
            "qcom-pon.c:15,17-18,20,37-41,72-75,88-94",
            "xiaomi-sm8150-common.dtsi:67-80",
            "hakios.buttons.c:14-28",
            "PMIC_KEYS_EVENT_QUEUE_CAP",
            "PMIC_KEYS_KEY_POWER",
            "PMIC_KEYS_KEY_VOLDOWN",
            "PMIC_KEYS_KEY_VOLUP",
            "PMIC_KEYS_PON_KPDPWR_N_SET",
            "PMIC_KEYS_PON_RESIN_N_SET",
            "PMIC_KEYS_ERR_TIME",
            "PMIC_KEYS_ERR_FULL",
            "pmic_keys_hw_debounce_us",
            "pmic_keys_reboot_mode_encode",
            "pmic_keys_reboot_mode_decode",
            "GENMASK(7, reason_shift)",
            "15625",
            "2000000",
            "61",
            "15000",
            "0xf",
            "0x7",
            "T-M2-16",
            "M1 Gate",
        ):
            self.assertIn(snippet, readme, msg=f"README must cite/describe {snippet}")
        self.assertNotIn("/home/", readme)
        self.assertNotIn("/Users/", readme)

        header = HEADER.read_text(encoding="utf-8")
        for snippet in (
            "PMIC_KEYS_EVENT_QUEUE_CAP 16u",
            "PMIC_KEYS_PON_KPDPWR_N_SET 0x1u",
            "PMIC_KEYS_PON_RESIN_N_SET 0x2u",
            "PMIC_KEYS_PON_DEFAULT_DEBOUNCE_US 15625u",
            "PMIC_KEYS_DEBOUNCE_MAX_US 2000000u",
            "pmic_keys_init",
            "pmic_keys_input",
            "pmic_keys_pop_event",
            "pmic_keys_hw_debounce_us",
            "pmic_keys_reboot_mode_encode",
            "pmic_keys_reboot_mode_decode",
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
            "pmic_keys.c must not include any system header",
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
        self.assertIn("PMIC-KEYS-TEST-OK", proc.stdout)

    def test_05_c_test_ubsan(self) -> None:
        proc = _run([str(self.bin_ubsan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("PMIC-KEYS-TEST-OK", proc.stdout)
        self.assertNotIn("runtime error", proc.stderr)

    def test_06_c_test_asan(self) -> None:
        if not self.asan_runtime_ok:
            self.skipTest(
                "host cannot map ASan shadow (hard RLIMIT_DATA); covered on the CI ubuntu runner"
            )
        proc = _run([str(self.bin_asan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("PMIC-KEYS-TEST-OK", proc.stdout)
        self.assertNotIn("ERROR: AddressSanitizer", proc.stderr)
        self.assertNotIn("runtime error", proc.stderr)

    # ---------------------------------------------------------------- #
    # board.toml cross-check and explicit state machine branches        #
    # ---------------------------------------------------------------- #

    def test_10_board_keys_cross_check_and_volup_boundary(self) -> None:
        keys = tomllib.loads(BOARD.read_text(encoding="utf-8"))["keys"]
        self.assertEqual(keys["power_source"], "pm8150_pon_kpdpwr")
        self.assertEqual(keys["power_code"], "KEY_POWER")
        self.assertEqual(keys["volume_up_source"], "pm8150_gpio6")
        self.assertIs(keys["volume_up_active_low"], True)
        self.assertEqual(keys["volume_up_debounce_ms"], 15)
        self.assertEqual(keys["volume_up_code"], "KEY_VOLUMEUP")
        self.assertEqual(keys["volume_down_source"], "pm8150_pon_resin")
        self.assertEqual(keys["volume_down_code"], "KEY_VOLUMEDOWN")
        sources = keys["sources"]
        self.assertEqual(
            sources["volume_up_debounce_ms"],
            "linux:raphael-dts:arch/arm64/boot/dts/qcom/xiaomi/"
            "overlay/common/xiaomi-sm8150-common.dtsi:74-80",
        )
        self.assertEqual(
            sources["power_source"],
            "linux:raphael-dts:arch/arm64/boot/dts/qcom/pm8150.dtsi:41-56",
        )
        self.assertEqual(
            sources["volume_down_source"],
            "linux:raphael-dts:arch/arm64/boot/dts/qcom/pm8150.dtsi:58-62",
        )

        deb_us = keys["volume_up_debounce_ms"] * 1000
        self.assertEqual(deb_us, 15000)
        active_low = keys["volume_up_active_low"]
        pressed_raw = 0 if active_low else 1
        released_raw = 1 - pressed_raw
        lines = [
            f"INIT 0 0 {deb_us} {1 if active_low else 0} 4",
            f"STEP 2 {released_raw} 0",
            f"STEP 2 {pressed_raw} 0",
            f"STEP 2 {pressed_raw} {deb_us - 1}",
            f"STEP 2 {pressed_raw} {deb_us}",
            f"STEP 2 {released_raw} {deb_us}",
            f"STEP 2 {released_raw} {2 * deb_us - 1}",
            f"STEP 2 {released_raw} {2 * deb_us}",
        ]
        expected = [
            "INIT 0",
            "STEP 0 0 0",
            "STEP 0 0 0",
            "STEP 0 0 0",
            f"STEP 0 0 1 2:1:{deb_us}",
            "STEP 0 0 0",
            "STEP 0 0 0",
            f"STEP 0 0 1 2:0:{2 * deb_us}",
        ]
        self.assertEqual(self._harness(lines), expected)

    def test_11_pon_state_machine_branches(self) -> None:
        lines = [
            "INIT 1000 0 15000 1 3",
            "STEP 0 1 100",   # unprimed pressed -> ignored
            "STEP 0 0 200",   # unprimed release -> primes, no event
            "STEP 0 1 300",   # press event
            "STEP 0 0 400",   # release event, window end = 1400
            "STEP 0 1 900",   # jitter inside window ignored, no refresh
            "STEP 0 1 1400",  # exactly at end -> press event
            "STEP 0 0 1450",  # release soon after; press must not refresh
            "STEP 0 1 1449",  # time regression -> ERR_TIME
            "STEP 1 0 100",   # voldown sw=0: unprimed release primes
            "STEP 1 0 200",   # synthetic press then release at 200
            "STEP 3 0 200",   # invalid key slot
            "STEP 2 0 5",     # disabled volup: ignored, does not touch time
        ]
        expected = [
            "INIT 0",
            "STEP 0 0 0",
            "STEP 0 0 0",
            "STEP 0 0 1 0:1:300",
            "STEP 0 0 1 0:0:400",
            "STEP 0 0 0",
            "STEP 0 0 1 0:1:1400",
            "STEP 0 0 1 0:0:1450",
            f"STEP {ERR_TIME} 0 0",
            "STEP 0 0 0",
            "STEP 0 0 2 1:1:200 1:0:200",
            f"STEP {ERR_KEY} 0 0",
            "STEP 0 0 0",
        ]
        self.assertEqual(self._harness(lines), expected)

    # ---------------------------------------------------------------- #
    # Hardware debounce formula and reboot reason bitfield              #
    # ---------------------------------------------------------------- #

    def test_12_hw_debounce_formula_all_values(self) -> None:
        lines: list[str] = []
        expected: list[str] = []
        for val in range(256):
            for gen2, mask in ((1, 0xF), (0, 0x7)):
                exponent = mask - (val & mask)
                want = 2000000 // (1 << exponent)
                lines.append(f"HWDB {val} {gen2}")
                expected.append(f"HWDB {want}")
        outs = self._harness(lines)
        self.assertEqual(outs, expected)
        self.assertEqual(outs[0], "HWDB 61")  # GEN2 val 0 exact integer division

    def test_13_reboot_reason_encode_decode(self) -> None:
        lines: list[str] = []
        expected: list[str] = []
        for shift in range(1, 8):
            width = 8 - shift
            mask = ((1 << width) - 1) << shift
            for magic in range(1 << width):
                for cur in (0x00, 0xFF, 0x5A, 0xA5):
                    out = ((cur & ~mask) & 0xFF) | ((magic << shift) & 0xFF)
                    lines.append(f"ENC {shift} {magic} {cur}")
                    expected.append(f"ENC {OK} {out} {mask}")
            # First out-of-range magic for this width must be rejected
            # without truncation and with outputs untouched.
            bad_magic = 1 << width
            lines.append(f"ENC {shift} {bad_magic} 255")
            expected.append(f"ENC {ERR_ARG} 170 85")
            for byte in (0x00, 0xFF, 0xAA, 0x55):
                magic = (byte & mask) >> shift
                lines.append(f"DEC {shift} {byte}")
                expected.append(f"DEC {OK} {magic}")
            for magic in (0, (1 << width) - 1):
                cur = 0xFF
                out = ((cur & ~mask) & 0xFF) | ((magic << shift) & 0xFF)
                lines.append(f"DEC {shift} {out}")
                expected.append(f"DEC {OK} {magic}")
        for shift in (0, 8, 255):
            lines.append(f"ENC {shift} 0 255")
            expected.append(f"ENC {ERR_ARG} 170 85")
            lines.append(f"DEC {shift} 254")
            expected.append(f"DEC {ERR_ARG} 170")
        self.assertEqual(self._harness(lines), expected)

        explicit = self._harness(
            [
                "ENC 1 0 255",    # GEN2 reason_shift=1, magic 0 clears bits 7..1
                "ENC 1 127 0",    # max 7-bit magic fills field
                "ENC 1 128 255",  # 0x80 rejected, no truncation
                "ENC 7 0 255",    # width 1: 0/1 only
                "ENC 7 1 0",
                "ENC 7 2 0",
                "ENC 0 0 0",      # NO_REASON_SHIFT rejected
            ]
        )
        self.assertEqual(
            explicit,
            [
                f"ENC {OK} 1 254",
                f"ENC {OK} 254 254",
                f"ENC {ERR_ARG} 170 85",
                f"ENC {OK} 127 128",
                f"ENC {OK} 128 128",
                f"ENC {ERR_ARG} 170 85",
                f"ENC {ERR_ARG} 170 85",
            ],
        )

    # ---------------------------------------------------------------- #
    # Random independent model comparison and queue overflow            #
    # ---------------------------------------------------------------- #

    def test_20_random_model_5000_steps(self) -> None:
        configs = [
            (15625, 15625, 15000, 1, 7, 1400),
            (0, 2000000, 1, 0, 7, 1300),
            (500, 888, 15000, 1, 5, 1300),
            (100000, 0, 2000000, 0, 6, 1200),
        ]
        total_steps = sum(cfg[-1] for cfg in configs)
        self.assertGreaterEqual(total_steps, 5000)
        for ci, (p_sw, d_sw, u_deb, u_low, mask, steps) in enumerate(configs):
            rng = random.Random(0x2220 + ci)
            lines = [f"INIT {p_sw} {d_sw} {u_deb} {u_low} {mask}"]
            expected = ["INIT 0"]
            model = _PmicKeysModel(p_sw, d_sw, u_deb, u_low, mask)
            now = 0
            last_valid_key: int | None = None
            for step in range(steps):
                if step % 53 == 17 and last_valid_key is not None:
                    st = model.states[last_valid_key]
                    if st["has_time"] and st["last_now"] > 0:
                        delta = rng.randint(
                            1, min(st["last_now"], 5000)
                        )
                        now = st["last_now"] - delta
                        key = last_valid_key
                    else:
                        now += rng.randint(0, 30000)
                        key = rng.randrange(4)
                else:
                    now += rng.choice(
                        [0, 1, 17, 500, 1000, 14999, 15000, 30000,
                         rng.randint(0, 60000)]
                    )
                    key = rng.randrange(4)
                if key == KEY_VOLUP:
                    raw = rng.choice([0, 1, 1, 0, 2])
                else:
                    raw = rng.choice([0, 1, 2, 3, 5, 0x10])
                rc = model.input(key, raw, now)
                if 0 <= key < 3 and model.cfg[key]["enabled"]:
                    last_valid_key = key
                events = model.drain()
                lines.append(f"STEP {key} {raw} {now}")
                expected.append(_format_step(rc, model.overflow, events))
            outs = self._harness(lines)
            for idx, (got, want) in enumerate(zip(outs, expected)):
                if got != want:
                    self.fail(
                        f"config {ci} command {idx}: got {got!r}, want {want!r}"
                    )
            self.assertEqual(len(outs), len(expected))

    def test_21_queue_fifo_and_overflow_harness(self) -> None:
        model = _PmicKeysModel(0, 0, 15000, 1, 1)
        lines = ["INIT 0 0 15000 1 1"]
        expected = ["INIT 0"]
        model.input(KEY_POWER, 0, 0)  # primes, no event
        lines.append("IN 0 0 0")
        expected.append(f"IN {OK} 0")
        for tick in range(1, 9):
            rc = model.input(KEY_POWER, 0, tick)
            lines.append(f"IN 0 0 {tick}")
            expected.append(f"IN {rc} {1 if model.overflow else 0}")
        # Queue now holds 16 events; a 17th pair fails with sticky overflow.
        rc = model.input(KEY_POWER, 0, 100)
        lines.append("IN 0 0 100")
        expected.append(f"IN {rc} {1 if model.overflow else 0}")
        events = model.drain()
        self.assertEqual(len(events), QUEUE_CAP)
        lines.append("DRAIN")
        expected.append(f"DRAIN {OK} {len(events)} {_format_events(events)}")
        # Space is available again, but overflow stays sticky until init.
        rc = model.input(KEY_POWER, 0, 101)
        lines.append("IN 0 0 101")
        expected.append(f"IN {rc} {1 if model.overflow else 0}")
        events = model.drain()
        lines.append("DRAIN")
        expected.append(f"DRAIN {OK} {len(events)} {_format_events(events)}")
        lines.append("POP")
        expected.append(f"POP {ERR_EMPTY} 255 255 57005")
        self.assertEqual(self._harness(lines), expected)

    # ---------------------------------------------------------------- #
    # Real C source mutants (compile OK, self-test must FAIL)           #
    # ---------------------------------------------------------------- #

    MUTANTS = (
        (
            "pon-window-strict-passes-boundary",
            "    if (key_cfg->sw_debounce_us != 0u &&\n"
            "        now_us < key_state->sw_debounce_end_time_us) {",
            "    if (key_cfg->sw_debounce_us != 0u &&\n"
            "        now_us <= key_state->sw_debounce_end_time_us) {",
        ),
        (
            "pon-window-ignore-branch-removed",
            "    if (key_cfg->sw_debounce_us != 0u &&\n"
            "        now_us < key_state->sw_debounce_end_time_us) {",
            "    if (key_cfg->sw_debounce_us == 0xFFFFFFFFu &&\n"
            "        now_us < key_state->sw_debounce_end_time_us) {",
        ),
        (
            "pon-release-window-refresh-removed",
            "        key_state->sw_debounce_end_time_us =\n"
            "            pk_add_saturating(now_us, (uint64_t)key_cfg->sw_debounce_us);",
            "        key_state->sw_debounce_end_time_us =\n"
            "            pk_add_saturating(now_us, 0u);",
        ),
        (
            "pon-window-refresh-unconditional",
            "    if (key_cfg->sw_debounce_us != 0u && !pressed) {",
            "    if (key_cfg->sw_debounce_us != 0u) {",
        ),
        (
            "pon-synthetic-press-removed",
            "    if (!key_state->last_status && !pressed) {",
            "    if (!key_state->last_status && !pressed && !key_state->primed) {",
        ),
        (
            "gen2-hw-debounce-mask-wrong",
            "    const uint32_t mask = is_gen2 ? 0xFu : 0x7u;",
            "    const uint32_t mask = is_gen2 ? 0x7u : 0x7u;",
        ),
        (
            "volup-cancel-candidate-branch-removed",
            "    if (pressed == key_state->stable_pressed) {",
            "    if (pressed == key_state->stable_pressed && !key_state->primed) {",
        ),
        (
            "volup-debounce-boundary-exclusive",
            "    if ((now_us - key_state->candidate_since_us) >=\n"
            "        (uint64_t)key_cfg->debounce_us) {",
            "    if ((now_us - key_state->candidate_since_us) >\n"
            "        (uint64_t)key_cfg->debounce_us) {",
        ),
        (
            "reboot-magic-range-check-off-by-one",
            "    if ((uint32_t)magic >= (1u << width)) {",
            "    if ((uint32_t)magic > (1u << width)) {",
        ),
    )

    def test_30_mutations_fail_the_self_test(self) -> None:
        source = SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(
            len(self.MUTANTS), 5, "the card requires at least 5 real mutants"
        )
        include = str(MODULE_DIR / "include")
        with tempfile.TemporaryDirectory(prefix="pmic-keys-mut-") as mut_tmp:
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
                    mutant_src = work / f"pmic_keys_{name}.c"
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
