"""Host tests for the T-M1-14 SM8150/raphael USB DWC3/CDC-ECM/UDP log module.

These tests catch:
  - drift between boards/raphael/board.toml [usb], public SM8150_USB_* constants
    and pinned sm8150.dtsi/raphael-dts DWC3/HS PHY/network channel facts;
  - missing/unpinned Linux source citations for the DWC3/CDC-ECM/log logic;
  - missing validator rules for USB windows, clocks, rates, overrides, IPv4
    addresses and UDP port;
  - missing module wiring in modules.toml/usb manifest/module.json or a
    dependency cycle with clock-rpmh;
  - a C host test that silently passes when descriptor lengths/bounds, MAC
    string formatting, ECM frame bounds/ZLP alignment/buffer checks, log UDP
    length/frame capacity/checksum/truncation checks or reset/PHY/MMIO/EP
    command error propagation is broken.
"""
from __future__ import annotations

import copy
import importlib.machinery
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "usb"
PUBLIC_HEADER = MODULE_DIR / "include" / "sm8150_usb.h"
SOURCE = MODULE_DIR / "src" / "sm8150_usb.c"
HOST_TEST = MODULE_DIR / "tests" / "test_usb.c"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "usb" / "manifest.toml"
PINS = ROOT / "pins" / "linux-reference.toml"
CLOCK_DIR = ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh"

LOADER = importlib.machinery.SourceFileLoader("raphael_check_usb", str(ROOT / "tools" / "check"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = check
LOADER.exec_module(check)

MACRO_RE = re.compile(r"^#define[ \t]+([A-Z0-9_]+)[ \t]+([^\r\n]+?)[ \t]*$", re.MULTILINE)
LINUX_REF_RE = re.compile(
    r"^linux:(mainline|raphael-dts):([A-Za-z0-9_./-]+\.(?:dts|dtsi|c|h)):"
    r"([1-9][0-9]*)(?:-([1-9][0-9]*))?$"
)
SPEC_REF_RE = re.compile(r"^spec:[A-Za-z0-9_./-]+(?:#[A-Za-z0-9_.-]+)?$")
MAC_LIKE_RE = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _macros(path: Path) -> dict[str, str]:
    return {name: value.strip() for name, value in MACRO_RE.findall(path.read_text(encoding="utf-8"))}


def _uint(text: str) -> int:
    value = text.strip()
    while value and value[-1] in "uUlL":
        value = value[:-1]
    return int(value, 0)


def _parse_int_value(value: object) -> int:
    if isinstance(value, str):
        return int(value, 0)
    assert type(value) is int
    return value


def _ipv4_to_int(text: str) -> int:
    parts = [int(part) for part in text.split(".")]
    return (parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3]


class UsbBoardAndHeaderSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board_data = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        self.usb = self.board_data["usb"]
        self.public = _macros(PUBLIC_HEADER)

    def test_repository_board_and_usb_schema_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])
        self.assertIn("usb", self.board_data)

    def test_public_constants_match_board_toml(self) -> None:
        expected_ints = {
            "SM8150_USB_DWC3_BASE": self.usb["dwc3_base"],
            "SM8150_USB_DWC3_SIZE": self.usb["dwc3_size"],
            "SM8150_USB_WRAPPER_BASE": self.usb["wrapper_base"],
            "SM8150_USB_WRAPPER_SIZE": self.usb["wrapper_size"],
            "SM8150_USB_HS_PHY_BASE": self.usb["hs_phy_base"],
            "SM8150_USB_HS_PHY_SIZE": self.usb["hs_phy_size"],
            "SM8150_USB_ASSIGNED_MOCK_UTMI_HZ": self.usb["assigned_mock_utmi_hz"],
            "SM8150_USB_ASSIGNED_MASTER_HZ": self.usb["assigned_master_hz"],
            "SM8150_USB_LOG_UDP_PORT": self.usb["log_udp_port"],
            "SM8150_USB_CLOCK_COUNT": len(self.usb["clocks"]),
            "SM8150_USB_DIS_U2_SUSPHY_QUIRK": int(self.usb["dis_u2_susphy_quirk"]),
            "SM8150_USB_DIS_ENBLSLPM_QUIRK": int(self.usb["dis_enblslpm_quirk"]),
            "SM8150_USB_HOST_IPV4": _ipv4_to_int(self.usb["host_address"]),
            "SM8150_USB_DEVICE_IPV4": _ipv4_to_int(self.usb["device_address"]),
            "SM8150_USB_HS_PHY_OVERRIDE_COUNT": len(self.usb["hs_phy_param_override"]),
        }
        for name, value in expected_ints.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(
                _uint(self.public[name]),
                _parse_int_value(value),
                msg=f"{name} drifted from board.toml [usb]",
            )
        for index, item in enumerate(self.usb["hs_phy_param_override"]):
            offset_text, value_text = str(item).split(":")
            self.assertEqual(
                _uint(self.public[f"SM8150_USB_HS_PHY_OVERRIDE_{index}_OFFSET"]),
                int(offset_text, 0),
            )
            self.assertEqual(
                _uint(self.public[f"SM8150_USB_HS_PHY_OVERRIDE_{index}_VALUE"]),
                int(value_text, 0),
            )
        expected_strings = {
            "SM8150_USB_CONTROLLER": self.usb["controller"],
            "SM8150_USB_DWC3_COMPATIBLE": self.usb["dwc3_compatible"],
            "SM8150_USB_MODE": self.usb["mode"],
            "SM8150_USB_MAX_SPEED": self.usb["max_speed"],
            "SM8150_USB_GADGET": self.usb["gadget"],
            "SM8150_USB_RESET_NAME": self.usb["reset_name"],
            "SM8150_USB_HS_PHY": self.usb["hs_phy"],
            "SM8150_USB_HS_PHY_COMPATIBLE": self.usb["hs_phy_compatible"],
            "SM8150_USB_HS_PHY_CLOCK": self.usb["hs_phy_clock"],
            "SM8150_USB_HS_PHY_RESET_NAME": self.usb["hs_phy_reset_name"],
            "SM8150_USB_HOST_ADDRESS": self.usb["host_address"],
            "SM8150_USB_DEVICE_ADDRESS": self.usb["device_address"],
        }
        for name, value in expected_strings.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(
                self.public[name],
                f'"{value}"',
                msg=f"{name} drifted from board.toml [usb]",
            )
        source_text = SOURCE.read_text(encoding="utf-8")
        sequence_match = re.search(
            r"usb_clock_sequence\[\] = \{(.*?)\};", source_text, re.DOTALL
        )
        self.assertIsNotNone(sequence_match, "missing USB clock sequence in source")
        assert sequence_match is not None
        tokens = re.findall(r"SM8150_CLOCK_[A-Z0-9_]+", sequence_match.group(1))
        expected_clocks = [
            "SM8150_CLOCK_GCC_CFG_NOC_USB3_PRIM_AXI",
            "SM8150_CLOCK_GCC_USB30_PRIM_MASTER",
            "SM8150_CLOCK_GCC_AGGRE_USB3_PRIM_AXI",
            "SM8150_CLOCK_GCC_USB30_PRIM_SLEEP",
            "SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI",
            "SM8150_CLOCK_GCC_USB3_SEC_CLKREF",
        ]
        self.assertEqual(tokens, expected_clocks)

    def test_recorded_usb_facts_match_pinned_dts(self) -> None:
        self.assertEqual(int(self.usb["dwc3_base"], 0), 0xA600000)
        self.assertEqual(int(self.usb["dwc3_size"], 0), 0xCD00)
        self.assertEqual(int(self.usb["wrapper_base"], 0), 0xA6F8800)
        self.assertEqual(int(self.usb["wrapper_size"], 0), 0x400)
        self.assertEqual(int(self.usb["hs_phy_base"], 0), 0x88E2000)
        self.assertEqual(int(self.usb["hs_phy_size"], 0), 0x400)
        self.assertEqual(self.usb["controller"], "qcom,sm8150-dwc3")
        self.assertEqual(self.usb["dwc3_compatible"], "snps,dwc3")
        self.assertEqual(self.usb["mode"], "device")
        self.assertEqual(self.usb["max_speed"], "high-speed")
        self.assertEqual(self.usb["phys"], ["usb2_phy0", "usb_nop_phy"])
        self.assertEqual(self.usb["gadget"], "cdc-ecm")
        self.assertEqual(self.usb["reset_name"], "GCC_USB30_PRIM_BCR")
        self.assertEqual(
            self.usb["clocks"],
            [
                "gcc_cfg_noc_usb3_prim_axi_clk",
                "gcc_usb30_prim_master_clk",
                "gcc_aggre_usb3_prim_axi_clk",
                "gcc_usb30_prim_sleep_clk",
                "gcc_usb30_prim_mock_utmi_clk",
                "gcc_usb3_sec_clkref_clk",
            ],
        )
        self.assertEqual(self.usb["assigned_mock_utmi_hz"], 19200000)
        self.assertEqual(self.usb["assigned_master_hz"], 200000000)
        self.assertIs(self.usb["dis_u2_susphy_quirk"], True)
        self.assertIs(self.usb["dis_enblslpm_quirk"], True)
        self.assertEqual(self.usb["hs_phy"], "usb2_phy0")
        self.assertEqual(self.usb["hs_phy_compatible"], "qcom,sm8150-usb-hs-phy")
        self.assertEqual(self.usb["hs_phy_clock"], "RPMH_CXO_CLK")
        self.assertEqual(self.usb["hs_phy_reset_name"], "GCC_QUSB2PHY_PRIM_BCR")
        self.assertEqual(self.usb["hs_phy_param_override"], ["0x83:0x70", "0x2c:0x74"])
        self.assertEqual(self.usb["host_address"], "192.168.7.1")
        self.assertEqual(self.usb["device_address"], "192.168.7.2")
        self.assertEqual(self.usb["log_udp_port"], 5140)

    def test_usb_sources_are_pinned_and_cited(self) -> None:
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        for path in (
            "drivers/usb/dwc3/core.h",
            "drivers/usb/dwc3/gadget.h",
            "drivers/usb/gadget/function/f_ecm.c",
            "drivers/usb/gadget/function/u_ether.c",
            "drivers/usb/gadget/function/u_ether.h",
            "include/uapi/linux/usb/cdc.h",
            "include/uapi/linux/usb/ch9.h",
            "include/uapi/linux/if_ether.h",
            "include/linux/usb/composite.h",
        ):
            self.assertIn(path, pins["mainline"]["paths"], msg=f"path not pinned: {path}")
        sources = dict(self.usb["sources"])
        usb_fields = {
            key
            for key, value in self.usb.items()
            if not isinstance(value, dict)
        }
        self.assertEqual(set(sources.keys()), usb_fields)
        for field, ref in sources.items():
            if field in ("mode", "gadget", "host_address", "device_address", "log_udp_port"):
                self.assertIsNotNone(
                    SPEC_REF_RE.fullmatch(str(ref)),
                    msg=f"{field} source must be project spec: {ref}",
                )
                continue
            match = LINUX_REF_RE.fullmatch(str(ref))
            self.assertIsNotNone(match, msg=f"bad Linux source for {field}: {ref}")
            assert match is not None
            pin, path, start, end = match.groups()
            self.assertIn(path, pins[pin]["paths"], msg=f"path not pinned: {path}")
            if end is not None:
                self.assertGreaterEqual(int(end), int(start))
        text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (PUBLIC_HEADER, SOURCE, MODULE_DIR / "README.md")
        )
        for citation in (
            "sm8150.dtsi:3449-3460",
            "sm8150.dtsi:3609-3611",
            "sm8150.dtsi:3618-3629",
            "sm8150.dtsi:3631-3633",
            "sm8150.dtsi:3648",
            "sm8150.dtsi:3654-3656",
            "sm8150.dtsi:3659-3660",
            "raphael-sm8150.dtsi:219-247",
            "drivers/usb/dwc3/core.h:54-171",
            "drivers/usb/dwc3/gadget.h:23-49",
            "f_ecm.c:40-350",
            "u_ether.c:53",
            "composite.h:55",
            "if_ether.h:32-38",
            "RFC 791",
            "RFC 768",
        ):
            self.assertIn(citation, text, msg=f"missing source citation {citation}")
        self.assertIn("192.168.7.1", text)
        self.assertIn("192.168.7.2", text)
        self.assertIn("5140", text)
        for path in (PUBLIC_HEADER, SOURCE, MODULE_DIR / "README.md"):
            self.assertIsNone(
                MAC_LIKE_RE.search(path.read_text(encoding="utf-8")),
                msg=f"literal MAC address must not appear in {path}",
            )

    def test_header_constants_match_pinned_values(self) -> None:
        expected = {
            "SM8150_USB_DWC3_GCTL": 0xC110,
            "SM8150_USB_DWC3_GSNPSID": 0xC120,
            "SM8150_USB_DWC3_GHWPARAMS0": 0xC140,
            "SM8150_USB_DWC3_DCFG": 0xC700,
            "SM8150_USB_DWC3_DCTL": 0xC704,
            "SM8150_USB_DWC3_DSTS": 0xC70C,
            "SM8150_USB_DWC3_DALEPENA": 0xC720,
            "SM8150_USB_DWC3_EVENT_BUFFER_SIZE": 4096,
            "SM8150_USB_DWC3_IP_DWC3": 0x5533,
            "SM8150_USB_DWC3_IP_DWC31": 0x3331,
            "SM8150_USB_DWC3_IP_DWC32": 0x3332,
            "SM8150_USB_DWC3_GCTL_PRTCAP_DEVICE": 2,
            "SM8150_USB_DWC3_DCFG_HIGHSPEED": 0,
            "SM8150_USB_DWC3_DCTL_RUN_STOP": 0x80000000,
            "SM8150_USB_DWC3_DCTL_CSFTRST": 0x40000000,
            "SM8150_USB_DWC3_DSTS_DEVCTRLHLT": 0x00400000,
            "SM8150_USB_DWC3_SOFT_RESET_POLL_COUNT": 1000,
            "SM8150_USB_DWC3_SOFT_RESET_DELAY_US": 1,
            "SM8150_USB_DWC3_EP_CMD_POLL_COUNT": 5000,
            "SM8150_USB_DWC3_RUN_STOP_POLL_COUNT": 2000,
            "SM8150_USB_DWC3_RUN_STOP_DELAY_US": 1000,
            "SM8150_USB_DWC3_EP0_MAX_PACKET_HS": 64,
            "SM8150_USB_ECM_DEVICE_DESC_SIZE": 18,
            "SM8150_USB_ECM_CONFIG_DESC_SIZE": 88,
            "SM8150_USB_ECM_MAC_STRING_DESC_SIZE": 26,
            "SM8150_USB_ECM_BCD_USB": 0x0200,
            "SM8150_USB_ECM_BCD_CDC": 0x0110,
            "SM8150_USB_ECM_ETH_MAX_SEGMENT": 1514,
            "SM8150_USB_ECM_NOTIFY_MAX_PACKET": 16,
            "SM8150_USB_ECM_NOTIFY_INTERVAL_MS": 32,
            "SM8150_USB_ECM_NOTIFY_HS_INTERVAL": 9,
            "SM8150_USB_ECM_HS_BULK_MAX_PACKET": 512,
            "SM8150_USB_ECM_HS_BITRATE_BPS": 425984000,
            "SM8150_USB_ECM_FRAME_MIN": 14,
            "SM8150_USB_ECM_FRAME_MAX": 1514,
            "SM8150_USB_ECM_DEFAULT_PACKET_FILTER": 0x0F,
            "SM8150_USB_ECM_NOTIFY_EP_ADDR": 0x81,
            "SM8150_USB_ECM_BULK_IN_EP_ADDR": 0x82,
            "SM8150_USB_ECM_BULK_OUT_EP_ADDR": 0x02,
            "SM8150_USB_ECM_NOTIFY_PHYS_EP": 3,
            "SM8150_USB_ECM_BULK_IN_PHYS_EP": 5,
            "SM8150_USB_ECM_BULK_OUT_PHYS_EP": 4,
            "SM8150_USB_LOG_FRAME_OVERHEAD": 42,
            "SM8150_USB_LOG_MAX_PAYLOAD": 1472,
            "SM8150_USB_LOG_MAX_FRAME_SIZE": 1514,
            "SM8150_USB_LOG_UDP_PORT": 5140,
        }
        for name, value in expected.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(_uint(self.public[name]), value, msg=f"{name} mismatch")

    def test_usb_validator_negative_cases(self) -> None:
        base = copy.deepcopy(self.board_data)

        data = copy.deepcopy(base)
        del data["usb"]["sources"]["hs_phy_reset_name"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(
            any("missing source for hs_phy_reset_name" in e for e in errors), errors
        )

        data = copy.deepcopy(base)
        data["usb"]["clocks"].append("not_a_usb_clock")
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("references unknown GCC clock" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["usb"]["hs_phy_param_override"] = ["83:70"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("hs_phy_param_override[0]" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["usb"]["log_udp_port"] = 0
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("log_udp_port must be in 1..65535" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["usb"]["host_address"] = "192.168.7"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("host_address must be a dotted IPv4" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["usb"]["device_address"] = data["usb"]["host_address"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("must differ from device_address" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["usb"]["wrapper_size"] = "0x0"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("wrapper_size must be > 0" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["usb"]["wrapper_base"] = "0xfffffff0"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(
            any("wrapper_base+wrapper_size exceeds 32-bit range" in e for e in errors),
            errors,
        )

        data = copy.deepcopy(base)
        data["usb"]["assigned_mock_utmi_hz"] = 0
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(
            any("assigned_mock_utmi_hz must be > 0" in e for e in errors), errors
        )

    def test_module_wiring(self) -> None:
        module = json.loads((MODULE_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertEqual(module["name"], "sm8150_usb")
        self.assertEqual(module["subsystem"], "usb")
        self.assertEqual(
            module["exports"],
            [
                "include/sm8150_usb.h",
                "include/sm8150_usb_phy.h",
                "include/sm8150_usb_xfer.h",
                "include/sm8150_usb_glue.h",
                "include/sm8150_usb_ifnet.h",
                "include/sm8150_usb_xnu.h",
                "include/sm8150_usb_ifnet_xnu.h",
            ],
        )
        self.assertEqual(
            module["depends"], ["common/kernel-log", "soc/sm8150/clock-rpmh"]
        )
        self.assertEqual(module["link_check"]["symbol"], "sm8150_usb_init")
        self.assertEqual(module["link_check"]["marker"], "raphael-ios18-sm8150-usb-module")
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertIn(module["link_check"]["symbol"], source_text)
        self.assertIn(module["link_check"]["marker"], source_text)
        self.assertIn('#include "sm8150_usb.h"', source_text)
        self.assertIn('#include "sm8150_clock_rpmh.h"', source_text)
        test_text = HOST_TEST.read_text(encoding="utf-8")
        self.assertIn('#include "sm8150_usb.h"', test_text)
        self.assertIn('#include "sm8150_clock_rpmh.h"', test_text)
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("soc/sm8150/usb", modules[profile])
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "porting")
        self.assertEqual(manifest["depends"], ["platform"])
        self.assertIn("soc/sm8150/usb", manifest["modules"])
        self.assertIn("drivers/soc/sm8150/usb/tests/test_usb.c", manifest["host_tests"])
        self.assertIn("tests/test_usb_driver.py", manifest["host_tests"])
        self.assertEqual(manifest["boot_args"], [])
        self.assertTrue(any("SSH" in limit for limit in manifest["limits"]))
        self.assertTrue(any("T-M1-16" in limit for limit in manifest["limits"]))
        self.assertEqual(check.validate_config_truth(ROOT), [])
        self.assertEqual(check.validate_board(ROOT), [])


class UsbHostTestFailabilityTest(unittest.TestCase):
    def _run_variant(self, mutator=None) -> subprocess.CompletedProcess:
        compiler = _compiler()
        assert compiler is not None
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            module = work / "usb"
            shutil.copytree(MODULE_DIR, module)
            if mutator is not None:
                mutator(module)
            output = work / "usb_host"
            built = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    f"-I{module / 'include'}",
                    f"-I{CLOCK_DIR / 'include'}",
                    str(module / "tests" / "test_usb.c"),
                    str(module / "src" / "sm8150_usb.c"),
                    str(CLOCK_DIR / "src" / "sm8150_clock_rpmh.c"),
                    "-o",
                    str(output),
                ],
                capture_output=True,
                text=True,
            )
            if built.returncode != 0:
                return built
            return subprocess.run([str(output)], capture_output=True, text=True)

    def test_baseline_passes(self) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        result = self._run_variant()
        self.assertEqual(
            result.returncode,
            0,
            msg=f"baseline sm8150_usb_host must pass:\n{result.stderr}",
        )
        self.assertIn("all checks passed", result.stdout)

    def _assert_mutation_fails(self, mutator, defect: str) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        result = self._run_variant(mutator)
        self.assertNotEqual(
            result.returncode,
            0,
            msg=f"sm8150_usb_host must fail when {defect}",
        )
        self.assertIn("FAIL:", result.stderr)

    def _replace_once(self, module: Path, original: str, replacement: str) -> None:
        path = module / "src" / "sm8150_usb.c"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(
            text.count(original),
            1,
            msg=f"mutation anchor not unique/found:\n{original}",
        )
        path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

    def test_host_test_fails_when_descriptor_length_or_boundary_broken(self) -> None:
        def mutate_total_len(module: Path) -> None:
            self._replace_once(
                module,
                "    put_le16(out + offset, SM8150_USB_ECM_CONFIG_DESC_SIZE);",
                "    put_le16(out + offset, SM8150_USB_ECM_CONFIG_DESC_SIZE - 1u);",
            )

        self._assert_mutation_fails(
            mutate_total_len, "config descriptor wTotalLength is shortened"
        )

        def mutate_config_capacity(module: Path) -> None:
            self._replace_once(
                module,
                "    if (capacity < SM8150_USB_ECM_CONFIG_DESC_SIZE) {\n"
                "        return SM8150_USB_ERR_BUFFER_TOO_SMALL;\n"
                "    }",
                "    if (capacity == (size_t)-1) {\n"
                "        return SM8150_USB_ERR_BUFFER_TOO_SMALL;\n"
                "    }",
            )

        self._assert_mutation_fails(
            mutate_config_capacity, "config descriptor capacity bound is bypassed"
        )

        def mutate_mac_string_length(module: Path) -> None:
            self._replace_once(
                module,
                "    out[0] = (uint8_t)SM8150_USB_ECM_MAC_STRING_DESC_SIZE;",
                "    out[0] = 24u;",
            )

        self._assert_mutation_fails(
            mutate_mac_string_length, "MAC string descriptor length is wrong"
        )

        def mutate_notify_interval(module: Path) -> None:
            self._replace_once(
                module,
                "    out[offset++] = SM8150_USB_ECM_NOTIFY_HS_INTERVAL;",
                "    out[offset++] = 8u;",
            )

        self._assert_mutation_fails(
            mutate_notify_interval, "HS notify endpoint bInterval is wrong"
        )

    def test_host_test_fails_when_ecm_frame_bounds_or_alignment_broken(self) -> None:
        def mutate_min_bound(module: Path) -> None:
            self._replace_once(
                module,
                "    if (max_packet_size == 0u || max_packet_size > 1024u) {\n"
                "        return SM8150_USB_ERR_INVALID_ARGUMENT;\n"
                "    }\n"
                "    if (frame_len < SM8150_USB_ECM_FRAME_MIN) {\n"
                "        return SM8150_USB_ERR_FRAME_TOO_SHORT;\n"
                "    }",
                "    if (max_packet_size == 0u || max_packet_size > 1024u) {\n"
                "        return SM8150_USB_ERR_INVALID_ARGUMENT;\n"
                "    }\n"
                "    if (frame_len < 1u) {\n"
                "        return SM8150_USB_ERR_FRAME_TOO_SHORT;\n"
                "    }",
            )

        self._assert_mutation_fails(
            mutate_min_bound, "ECM 13-byte frame is accepted"
        )

        def mutate_max_bound(module: Path) -> None:
            self._replace_once(
                module,
                "    if (frame_len > SM8150_USB_ECM_FRAME_MAX) {\n"
                "        return SM8150_USB_ERR_FRAME_TOO_LONG;\n"
                "    }\n"
                "    if (ecm_frame_filtered(state, frame)) {",
                "    if (frame_len > SM8150_USB_ECM_FRAME_MAX + 1u) {\n"
                "        return SM8150_USB_ERR_FRAME_TOO_LONG;\n"
                "    }\n"
                "    if (ecm_frame_filtered(state, frame)) {",
            )

        self._assert_mutation_fails(
            mutate_max_bound, "ECM 1515-byte frame is accepted on TX"
        )

        def mutate_alignment(module: Path) -> None:
            self._replace_once(
                module,
                "    if ((frame_len % (size_t)max_packet_size) == 0u) {",
                "    if ((frame_len % (size_t)max_packet_size) == 1u) {",
            )

        self._assert_mutation_fails(
            mutate_alignment, "max-packet multiple omits ZLP/padding framing"
        )

        def mutate_tx_capacity(module: Path) -> None:
            self._replace_once(
                module,
                "    if (capacity < transfer_len) {\n"
                "        return SM8150_USB_ERR_BUFFER_TOO_SMALL;\n"
                "    }",
                "    if (capacity == (size_t)-1) {\n"
                "        return SM8150_USB_ERR_BUFFER_TOO_SMALL;\n"
                "    }",
            )

        self._assert_mutation_fails(
            mutate_tx_capacity, "ECM TX buffer capacity check is bypassed"
        )

        def mutate_rx_capacity(module: Path) -> None:
            self._replace_once(
                module,
                "    if (capacity < frame_len) {\n"
                "        return SM8150_USB_ERR_BUFFER_TOO_SMALL;\n"
                "    }\n"
                "    copy_bytes(out, frame, frame_len);",
                "    if (capacity == (size_t)-1) {\n"
                "        return SM8150_USB_ERR_BUFFER_TOO_SMALL;\n"
                "    }\n"
                "    copy_bytes(out, frame, frame_len);",
            )

        self._assert_mutation_fails(
            mutate_rx_capacity, "ECM RX buffer capacity check is bypassed"
        )

    def test_host_test_fails_when_log_udp_limits_or_checksums_broken(self) -> None:
        def mutate_max_payload(module: Path) -> None:
            self._replace_once(
                module,
                "    if (log_len > SM8150_USB_LOG_MAX_PAYLOAD) {\n"
                "        return SM8150_USB_ERR_FRAME_TOO_LONG;\n"
                "    }",
                "    if (log_len > SM8150_USB_LOG_MAX_PAYLOAD + 1u) {\n"
                "        return SM8150_USB_ERR_FRAME_TOO_LONG;\n"
                "    }",
            )

        self._assert_mutation_fails(
            mutate_max_payload, "over-MTU log payload is accepted"
        )

        def mutate_log_capacity(module: Path) -> None:
            self._replace_once(
                module,
                "    frame_len = SM8150_USB_LOG_FRAME_OVERHEAD + log_len;\n"
                "    if (capacity < frame_len) {\n"
                "        return SM8150_USB_ERR_BUFFER_TOO_SMALL;\n"
                "    }",
                "    frame_len = SM8150_USB_LOG_FRAME_OVERHEAD + log_len;\n"
                "    if (capacity == (size_t)-1) {\n"
                "        return SM8150_USB_ERR_BUFFER_TOO_SMALL;\n"
                "    }",
            )

        self._assert_mutation_fails(
            mutate_log_capacity, "log frame buffer capacity check is bypassed"
        )

        def mutate_ipv4_checksum(module: Path) -> None:
            self._replace_once(
                module,
                "    sum = checksum_add(frame + 14u, SM8150_USB_LOG_IPV4_HEADER_SIZE, 0u);\n"
                "    if (checksum_finish(sum) != 0u) {\n"
                "        return SM8150_USB_ERR_CHECKSUM;\n"
                "    }",
                "    sum = checksum_add(frame + 14u, SM8150_USB_LOG_IPV4_HEADER_SIZE, 0u);\n"
                "    if (checksum_finish(sum) == 0xffffu) {\n"
                "        return SM8150_USB_ERR_CHECKSUM;\n"
                "    }",
            )

        self._assert_mutation_fails(
            mutate_ipv4_checksum, "log IPv4 checksum validation is inverted/bypassed"
        )

        def mutate_udp_checksum(module: Path) -> None:
            self._replace_once(
                module,
                "        sum = checksum_add(frame + 34u, (size_t)udp_len, sum);\n"
                "        if (checksum_finish(sum) != 0u) {\n"
                "            return SM8150_USB_ERR_CHECKSUM;\n"
                "        }",
                "        sum = checksum_add(frame + 34u, (size_t)udp_len, sum);\n"
                "        if (checksum_finish(sum) == 0xffffu) {\n"
                "            return SM8150_USB_ERR_CHECKSUM;\n"
                "        }",
            )

        self._assert_mutation_fails(
            mutate_udp_checksum, "log UDP checksum validation is inverted/bypassed"
        )

        def mutate_truncation(module: Path) -> None:
            self._replace_once(
                module,
                "    if (udp_len < SM8150_USB_LOG_UDP_HEADER_SIZE + 1u ||\n"
                "        (size_t)udp_len + SM8150_USB_LOG_IPV4_HEADER_SIZE !=\n"
                "            (size_t)ip_total_len) {\n"
                "        return SM8150_USB_ERR_TRUNCATED;\n"
                "    }",
                "    if (0 != 0) {\n"
                "        return SM8150_USB_ERR_TRUNCATED;\n"
                "    }",
            )

        self._assert_mutation_fails(
            mutate_truncation, "log parse UDP length consistency/truncation check is bypassed"
        )

    def test_host_test_fails_when_error_propagation_broken(self) -> None:
        def mutate_reset_error(module: Path) -> None:
            self._replace_once(
                module,
                "    if (backend->reset_controller(backend->ctx, SM8150_USB_RESET_NAME) != 0) {\n"
                "        return usb_init_fail(SM8150_USB_ERR_RESET);\n"
                "    }",
                "    if (backend->reset_controller(backend->ctx, SM8150_USB_RESET_NAME) != 0) {\n"
                "        return usb_init_fail(SM8150_USB_OK);\n"
                "    }",
            )

        self._assert_mutation_fails(
            mutate_reset_error, "reset failure is swallowed"
        )

        def mutate_phy_error(module: Path) -> None:
            self._replace_once(
                module,
                "    if (backend->phy_init(backend->ctx, &phy_config) != 0) {\n"
                "        return usb_init_fail(SM8150_USB_ERR_PHY);\n"
                "    }",
                "    if (backend->phy_init(backend->ctx, &phy_config) != 0) {\n"
                "        return usb_init_fail(SM8150_USB_OK);\n"
                "    }",
            )

        self._assert_mutation_fails(mutate_phy_error, "PHY failure is swallowed")

        def mutate_mmio_error(module: Path) -> None:
            self._replace_once(
                module,
                "    rc = usb_runtime.backend.mmio_read32(\n"
                "        usb_runtime.backend.ctx, SM8150_USB_DWC3_BASE + offset, value);\n"
                "    return rc == 0 ? SM8150_USB_OK : SM8150_USB_ERR_MMIO;",
                "    rc = usb_runtime.backend.mmio_read32(\n"
                "        usb_runtime.backend.ctx, SM8150_USB_DWC3_BASE + offset, value);\n"
                "    (void)rc;\n"
                "    return SM8150_USB_OK;",
            )

        self._assert_mutation_fails(mutate_mmio_error, "MMIO read error is swallowed")

        def mutate_ep_cmd_error(module: Path) -> None:
            self._replace_once(
                module,
                "            if (((value >> SM8150_USB_DWC3_DEPCMD_STATUS_SHIFT) &\n"
                "                 SM8150_USB_DWC3_DEPCMD_STATUS_MASK) != 0u) {\n"
                "                return SM8150_USB_ERR_ENDPOINT;\n"
                "            }",
                "            if (((value >> SM8150_USB_DWC3_DEPCMD_STATUS_SHIFT) &\n"
                "                 SM8150_USB_DWC3_DEPCMD_STATUS_MASK) != 0u) {\n"
                "                return SM8150_USB_OK;\n"
                "            }",
            )

        self._assert_mutation_fails(
            mutate_ep_cmd_error, "endpoint command error status is swallowed"
        )


if __name__ == "__main__":
    unittest.main()
