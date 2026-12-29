"""Host tests for the T-M1-22 M1 bring-up integration harness.

These tests catch:
  - missing or broken repeatable harness entry (run_tests.sh compile/run);
  - drift between the harness's expected GCC clock write sequence and
    boards/raphael/board.toml [clock]/[cpu]/[storage]/[usb] facts;
  - drift between harness board-derived expectation macros and board.toml
    PON/RTC/UFS/USB/clock/CPU/network facts, or literal board strings;
  - source mutations that remove RPMh vote rollback, swallow platform PON/RTC
    failure, swallow CPU clock failure, reorder UFS clocks, open the UFS write
    lock/read-only mount flag, swallow USB reset failure or widen the USB log
    frame payload limit; every mutation must make the integration harness fail.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HARNESS_DIR = ROOT / "drivers" / "soc" / "sm8150" / "tests"
HARNESS = HARNESS_DIR / "m1_bringup_host.c"
RUN_TESTS = HARNESS_DIR / "run_tests.sh"
BOARD = ROOT / "boards" / "raphael" / "board.toml"

COMPILE_FLAGS = ("-std=c11", "-Wall", "-Wextra", "-Werror", "-O2")

SOURCE_RELS = (
    "drivers/protocol/power-policy/src/power_policy.c",
    "drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh.c",
    "drivers/soc/sm8150/platform/src/sm8150_platform.c",
    "drivers/soc/sm8150/cpu/src/sm8150_cpu.c",
    "drivers/soc/sm8150/ufs/src/sm8150_ufs.c",
    "drivers/soc/sm8150/usb/src/sm8150_usb.c",
    "drivers/soc/sm8150/tests/m1_bringup_host.c",
)
INCLUDE_RELS = (
    "drivers/protocol/power-policy/include",
    "drivers/soc/sm8150/clock-rpmh/include",
    "drivers/soc/sm8150/platform/include",
    "drivers/soc/sm8150/cpu/include",
    "drivers/soc/sm8150/ufs/include",
    "drivers/soc/sm8150/usb/include",
)
COPY_RELS = (
    "drivers/protocol/power-policy",
    "drivers/soc/sm8150/clock-rpmh",
    "drivers/soc/sm8150/platform",
    "drivers/soc/sm8150/cpu",
    "drivers/soc/sm8150/ufs",
    "drivers/soc/sm8150/usb",
    "drivers/soc/sm8150/tests",
)

EXPECTED_TABLE_RE = re.compile(
    r"/\* BEGIN EXPECTED (?P<name>[A-Z0-9_]+) CLOCK WRITES \*/\s*"
    r"static const struct m1_write_expect "
    r"m1_expected_(?P<slug>[a-z0-9_]+)_clock_writes\[\] = \{(?P<body>.*?)\};",
    re.DOTALL,
)
EXPECTED_ENTRY_RE = re.compile(
    r"\{\s*0x([0-9A-Fa-f]+)u\s*,\s*0x([0-9A-Fa-f]+)u\s*\}"
)
EXPECT_MACRO_RE = re.compile(
    r"^#define\s+(M1_EXPECT_[A-Z0-9_]+)\s+(0x[0-9A-Fa-f]+|\d+)"
    r"(?:u|ull|ul)?\s*$",
    re.MULTILINE,
)

CPU_CLOCK_NAMES = (
    "gcc_cpuss_dvm_bus_clk",
    "gcc_cpuss_gnoc_clk",
    "gcc_cpuss_rbcpr_clk",
)
UFS_CLOCK_NAMES = (
    "gcc_ufs_phy_axi_clk",
    "gcc_aggre_ufs_phy_axi_clk",
    "gcc_ufs_phy_ahb_clk",
    "gcc_ufs_phy_unipro_core_clk",
    "gcc_ufs_phy_tx_symbol_0_clk",
    "gcc_ufs_phy_rx_symbol_0_clk",
    "gcc_ufs_phy_rx_symbol_1_clk",
    "gcc_ufs_phy_ice_core_clk",
)
USB_RATE_CLOCKS = (
    ("gcc_usb30_prim_mock_utmi_clk_src", "assigned_mock_utmi_hz"),
    ("gcc_usb30_prim_master_clk_src", "assigned_master_hz"),
)


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _sources(root: Path) -> list[Path]:
    return [root / rel for rel in SOURCE_RELS]


def _includes(root: Path) -> list[Path]:
    return [root / rel for rel in INCLUDE_RELS]


def _compile_command(compiler: str, root: Path, output: Path) -> list[str]:
    return [
        compiler,
        *COMPILE_FLAGS,
        *[f"-I{path}" for path in _includes(root)],
        *[str(path) for path in _sources(root)],
        "-o",
        str(output),
    ]


def _copy_worktree(tmp: Path) -> Path:
    work = tmp / "repo"
    for rel in COPY_RELS:
        shutil.copytree(ROOT / rel, work / rel)
    return work


def _ipv4_int(text: str) -> int:
    parts = [int(part) for part in text.split(".")]
    return (parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3]


def _harness_expected_tables() -> dict[str, list[tuple[int, int]]]:
    text = HARNESS.read_text(encoding="utf-8")
    tables: dict[str, list[tuple[int, int]]] = {}
    for match in EXPECTED_TABLE_RE.finditer(text):
        name = match.group("name")
        entries = [
            (int(offset, 16), int(value, 16))
            for offset, value in EXPECTED_ENTRY_RE.findall(match.group("body"))
        ]
        tables[name] = entries
    return tables


def _board_clock_tables(board: dict) -> dict[str, list[tuple[int, int]]]:
    clock = board["clock"]
    branches = {entry["name"]: entry for entry in clock["gcc_branch"]}

    def branch_entry(name: str) -> tuple[int, int]:
        entry = branches[name]
        return int(entry["enable_reg"], 16), int(entry["enable_mask"], 16)

    def rate_entry(rcg_name: str, rate_hz: int) -> tuple[int, int]:
        rcg = next(item for item in clock["gcc_rcg"] if item["name"] == rcg_name)
        table = next(
            item for item in clock["rate_table"] if item["name"] == rcg["rate_table"]
        )
        hid_mask = (1 << rcg["hid_width"]) - 1
        rates = sorted(table["rates"], key=lambda item: item["freq_hz"])
        chosen = next(
            (rate for rate in rates if rate_hz <= rate["freq_hz"]), rates[-1]
        )
        cfg = (chosen["pre_div"] & hid_mask) | (chosen["src_cfg"] << 8)
        return int(rcg["cmd_rcgr"], 16), cfg

    usb: list[tuple[int, int]] = []
    for rcg_name, hz_key in USB_RATE_CLOCKS:
        cmd_rcgr, cfg = rate_entry(rcg_name, board["usb"][hz_key])
        usb.append((cmd_rcgr + 4, cfg))
        usb.append((cmd_rcgr, 1))
    for name in board["usb"]["clocks"]:
        usb.append(branch_entry(name))
    return {
        "CPUSS": [branch_entry(name) for name in CPU_CLOCK_NAMES],
        "UFS": [branch_entry(name) for name in UFS_CLOCK_NAMES],
        "USB": usb,
    }


class M1BringupHarnessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.harness_text = HARNESS.read_text(encoding="utf-8")

    def test_repeatable_runner_script_passes(self) -> None:
        self.assertTrue(RUN_TESTS.is_file(), msg="missing m1 bring-up runner script")
        self.assertTrue(RUN_TESTS.stat().st_mode & 0o111, msg="runner must be executable")
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [str(RUN_TESTS), tmp],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"drivers/soc/sm8150/tests/run_tests.sh failed:\n{result.stderr}\n{result.stdout}",
            )
            self.assertIn("m1_bringup_host: all checks passed", result.stdout)
            self.assertTrue((Path(tmp) / "m1_bringup_host").is_file())

    def test_baseline_harness_compiles_and_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "m1_bringup_host"
            built = subprocess.run(
                _compile_command(compiler, ROOT, output),
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                built.returncode,
                0,
                msg=f"baseline harness build failed:\n{built.stderr}",
            )
            result = subprocess.run([str(output)], capture_output=True, text=True)
            self.assertEqual(
                result.returncode,
                0,
                msg=f"baseline harness must pass:\n{result.stderr}\n{result.stdout}",
            )
            self.assertIn("m1_bringup_host: all checks passed", result.stdout)

    def test_expected_clock_writes_match_board_toml(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        expected = _board_clock_tables(board)
        actual = _harness_expected_tables()
        self.assertEqual(
            set(actual),
            {"CPUSS", "UFS", "USB"},
            msg="harness expected clock write tables must be marked/extractible",
        )
        for name in ("CPUSS", "UFS", "USB"):
            self.assertEqual(
                actual[name],
                expected[name],
                msg=f"{name} expected clock writes drifted from board.toml",
            )

    def test_expected_facts_match_board_toml(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        power = board["power"]
        storage = board["storage"]
        usb = board["usb"]
        clock = board["clock"]
        cpu = board["cpu"]
        capacities = [core["capacity_dmips_mhz"] for core in cpu["core"]]
        macros = {
            name: int(value, 0)
            for name, value in EXPECT_MACRO_RE.findall(self.harness_text)
        }
        expected = {
            "M1_EXPECT_CLOCK_GCC_BASE": int(clock["gcc_base"], 16),
            "M1_EXPECT_RPMH_CMD_DB_BASE": int(clock["rpmh_cmd_db_base"], 16),
            "M1_EXPECT_RPMH_CMD_DB_SIZE": int(clock["rpmh_cmd_db_size"], 16),
            "M1_EXPECT_RPMH_CXO_HZ": clock["xo_board_hz"] // clock["rpmh_cxo_div"],
            "M1_EXPECT_PON_REV2_ADDR": int(power["pon_reg"], 16)
            + int(power["pon_rev2_offset"], 16),
            "M1_EXPECT_RTC_CTRL_ADDR": int(power["rtc_reg"], 16)
            + int(power["rtc_ctrl_offset"], 16),
            "M1_EXPECT_RTC_READ_ADDR": int(power["rtc_reg"], 16)
            + int(power["rtc_read_offset"], 16),
            "M1_EXPECT_PON_SPARE_ADDR": int(power["pon_reg"], 16)
            + int(power["pon_spare_offset"], 16),
            "M1_EXPECT_PON_RESET_CTL_ADDR": int(power["pon_reg"], 16)
            + int(power["pon_reset_ctl_offset"], 16),
            "M1_EXPECT_PON_RESET_CTL2_ADDR": int(power["pon_reg"], 16)
            + int(power["pon_reset_ctl2_offset"], 16),
            "M1_EXPECT_UFS_CONTROLLER_BASE": int(storage["controller_base"], 16),
            "M1_EXPECT_UFS_CONTROLLER_SIZE": int(storage["controller_size"], 16),
            "M1_EXPECT_UFS_PHY_BASE": int(storage["phy_base"], 16),
            "M1_EXPECT_UFS_PHY_SIZE": int(storage["phy_size"], 16),
            "M1_EXPECT_UFS_ROOT_LBA_START": storage["root_lba_start"],
            "M1_EXPECT_UFS_ROOT_LBA_END": storage["root_lba_end"],
            "M1_EXPECT_UFS_ROOT_SIZE_BYTES": int(storage["root_size_bytes"], 16),
            "M1_EXPECT_UFS_SECTOR_SIZE": storage["sector_size"],
            "M1_EXPECT_CPU_CORE_COUNT": cpu["core_count"],
            "M1_EXPECT_CPU_CAPACITY_LOW": min(capacities),
            "M1_EXPECT_CPU_CAPACITY_HIGH": max(capacities),
            "M1_EXPECT_CPU_FREQ_DOMAINS": cpu["freq_domain_count"],
            "M1_EXPECT_USB_DWC3_BASE": int(usb["dwc3_base"], 16),
            "M1_EXPECT_USB_DWC3_SIZE": int(usb["dwc3_size"], 16),
            "M1_EXPECT_USB_HS_PHY_BASE": int(usb["hs_phy_base"], 16),
            "M1_EXPECT_USB_HS_PHY_SIZE": int(usb["hs_phy_size"], 16),
            "M1_EXPECT_USB_HOST_IPV4": _ipv4_int(usb["host_address"]),
            "M1_EXPECT_USB_DEVICE_IPV4": _ipv4_int(usb["device_address"]),
            "M1_EXPECT_USB_LOG_PORT": usb["log_udp_port"],
            "M1_EXPECT_USB_LOG_MAX_PAYLOAD": 1500 - 20 - 8,
            "M1_EXPECT_USB_LOG_MAX_FRAME": 1500 + 14,
        }
        self.assertEqual(
            macros,
            expected,
            msg="harness expected board fact macros drifted from board.toml",
        )
        for value in (
            storage["reset_name"],
            storage["root_partition"],
            storage["root_fs"],
            usb["reset_name"],
            usb["hs_phy_compatible"],
            usb["hs_phy_reset_name"],
            usb["hs_phy_clock"],
            usb["host_address"],
            usb["device_address"],
            clock["rpmh_cxo_resource"],
        ):
            self.assertIn(
                value,
                self.harness_text,
                msg=f"harness must assert board string fact {value!r}",
            )

    def _assert_mutation_fails(
        self, rel: str, old: str, new: str, defect: str
    ) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = _copy_worktree(Path(tmp))
            target = work / rel
            text = target.read_text(encoding="utf-8")
            self.assertEqual(
                text.count(old),
                1,
                msg=f"mutation target must be unique in {rel}: {old!r}",
            )
            target.write_text(text.replace(old, new, 1), encoding="utf-8")
            output = Path(tmp) / "m1_bringup_host"
            built = subprocess.run(
                _compile_command(compiler, work, output),
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                built.returncode,
                0,
                msg=f"mutated harness must still compile ({defect}):\n{built.stderr}",
            )
            result = subprocess.run([str(output)], capture_output=True, text=True)
            self.assertNotEqual(
                result.returncode,
                0,
                msg=(
                    f"m1_bringup_host must fail when {defect}:\n"
                    f"{result.stdout}\n{result.stderr}"
                ),
            )
            self.assertIn(
                "FAIL:",
                result.stderr,
                msg=f"mutation failure must come from a harness check ({defect})",
            )

    def test_harness_fails_when_clock_rpmh_rollback_removed(self) -> None:
        old = """    status = rpmh_clock_send_aggregate(clock, index);
    if (status != SM8150_CLOCK_RPMH_OK) {
        clock->state = old_state;
        clock->aggr_state = old_aggr;
        peer->aggr_state = old_peer_aggr;
        return status;
    }"""
        new = """    status = rpmh_clock_send_aggregate(clock, index);
    if (status != SM8150_CLOCK_RPMH_OK) {
        (void)old_state;
        (void)old_aggr;
        (void)old_peer_aggr;
        return status;
    }"""
        self._assert_mutation_fails(
            "drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh.c",
            old,
            new,
            "RPMh CXO vote rollback on send failure is removed",
        )

    def test_harness_fails_when_platform_rtc_enable_failure_swallowed(self) -> None:
        old = """    status = platform_update_bits(
        PLATFORM_PM8150_USID,
        (uint16_t)(PLATFORM_RTC_BASE + PLATFORM_RTC_CTRL_OFFSET),
        (uint8_t)PLATFORM_RTC_ENABLE_MASK,
        (uint8_t)PLATFORM_RTC_ENABLE_MASK, NULL);
    if (status != PLATFORM_OK) {
        return status;
    }"""
        new = """    status = platform_update_bits(
        PLATFORM_PM8150_USID,
        (uint16_t)(PLATFORM_RTC_BASE + PLATFORM_RTC_CTRL_OFFSET),
        (uint8_t)PLATFORM_RTC_ENABLE_MASK,
        (uint8_t)PLATFORM_RTC_ENABLE_MASK, NULL);
    if (status != PLATFORM_OK) {
        status = PLATFORM_OK;
    }"""
        self._assert_mutation_fails(
            "drivers/soc/sm8150/platform/src/sm8150_platform.c",
            old,
            new,
            "platform init swallows RTC enable write failure",
        )

    def test_harness_fails_when_cpu_clock_failure_swallowed(self) -> None:
        old = """        if (sm8150_clock_enable(cpuss_clocks[index]) !=
            SM8150_CLOCK_RPMH_OK) {
            return SM8150_CPU_ERR_CLOCK;
        }"""
        new = """        if (sm8150_clock_enable(cpuss_clocks[index]) !=
            SM8150_CLOCK_RPMH_OK) {
            return SM8150_CPU_OK;
        }"""
        self._assert_mutation_fails(
            "drivers/soc/sm8150/cpu/src/sm8150_cpu.c",
            old,
            new,
            "CPU prepare_clocks swallows a clock enable failure",
        )

    def test_harness_fails_when_ufs_clock_order_swapped(self) -> None:
        old = """    SM8150_CLOCK_GCC_UFS_PHY_TX_SYMBOL_0,
    SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_0,"""
        new = """    SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_0,
    SM8150_CLOCK_GCC_UFS_PHY_TX_SYMBOL_0,"""
        self._assert_mutation_fails(
            "drivers/soc/sm8150/ufs/src/sm8150_ufs.c",
            old,
            new,
            "UFS symbol clock enable order is swapped",
        )

    def test_harness_fails_when_ufs_write_lock_opened(self) -> None:
        old = """    ufs_state.backend = *backend;
    ufs_state.initialized = true;
    return SM8150_UFS_OK;"""
        new = """    ufs_state.backend = *backend;
    ufs_state.initialized = true;
    ufs_state.write_unlocked = true;
    return SM8150_UFS_OK;"""
        self._assert_mutation_fails(
            "drivers/soc/sm8150/ufs/src/sm8150_ufs.c",
            old,
            new,
            "init leaves the default UFS write lock open",
        )

    def test_harness_fails_when_ufs_mount_read_only_flag_dropped(self) -> None:
        old = "    mount.read_only = true;"
        new = "    mount.read_only = false;"
        self._assert_mutation_fails(
            "drivers/soc/sm8150/ufs/src/sm8150_ufs.c",
            old,
            new,
            "UFS root mount request is no longer read-only",
        )

    def test_harness_fails_when_usb_reset_failure_swallowed(self) -> None:
        old = """    if (backend->reset_controller(backend->ctx, SM8150_USB_RESET_NAME) != 0) {
        return usb_init_fail(SM8150_USB_ERR_RESET);
    }"""
        new = """    if (backend->reset_controller(backend->ctx, SM8150_USB_RESET_NAME) != 0) {
        /* mutation: swallow reset failure */
    }"""
        self._assert_mutation_fails(
            "drivers/soc/sm8150/usb/src/sm8150_usb.c",
            old,
            new,
            "USB wrapper reset failure is swallowed",
        )

    def test_harness_fails_when_usb_log_payload_limit_opened(self) -> None:
        old = "    if (log_len > SM8150_USB_LOG_MAX_PAYLOAD) {"
        new = "    if (log_len > SM8150_USB_LOG_MAX_PAYLOAD + 1u) {"
        self._assert_mutation_fails(
            "drivers/soc/sm8150/usb/src/sm8150_usb.c",
            old,
            new,
            "USB log UDP frame accepts payloads above 1472 bytes",
        )


if __name__ == "__main__":
    unittest.main()
