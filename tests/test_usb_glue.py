"""Host tests for the T-M1-26 SM8150/raphael USB DWC3/CDC-ECM glue.

These tests catch:
  - drift between boards/raphael/board.toml [usb_phy]/[usb_glue], the
    mirrored header constants/override table and pinned Linux/raphael-dts
    citations;
  - missing/weak validator rules for the new board sections;
  - missing module/manifest/export/test wiring or a missing XNU patch series
    entry/license;
  - runtime MAC injection tool regressions (private lock read, property
    bytes, silence of stdout/stderr/manifest, missing/invalid lock errors) or
    accidental MAC leakage into repository sources;
  - XNU glue binding/symbol/freestanding-compile regressions;
  - C host tests that silently pass when PHY ordering/masks/overrides, EP0
    control sequencing, TRB/command handling, ECM TX/RX/ZLP, GDSC/DMA/log
    sink or cleanup are broken.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "usb"
CLOCK_DIR = ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh"
LOG_DIR = ROOT / "drivers" / "common" / "kernel-log"
PHY_HEADER = MODULE_DIR / "include" / "sm8150_usb_phy.h"
XFER_HEADER = MODULE_DIR / "include" / "sm8150_usb_xfer.h"
GLUE_HEADER = MODULE_DIR / "include" / "sm8150_usb_glue.h"
XNU_HEADER = MODULE_DIR / "include" / "sm8150_usb_xnu.h"
XNU_SOURCE = MODULE_DIR / "src" / "sm8150_usb_xnu_glue.c"
README = MODULE_DIR / "README.md"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "usb" / "manifest.toml"
PINS_LINUX = ROOT / "pins" / "linux-reference.toml"
PINS_XNU = ROOT / "pins" / "xnu.toml"
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
SERIES = PATCH_DIR / "series"
USB_PATCH = PATCH_DIR / "core" / "0004-start-usb-glue-before-root-mount.patch"
ADT_CLI = ROOT / "boot" / "adt" / "adt.py"

LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_usb_glue", str(ROOT / "tools" / "check")
)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = check
LOADER.exec_module(check)

MACRO_RE = re.compile(
    r"^#define[ \t]+([A-Z0-9_]+)[ \t]+(0x[0-9A-Fa-f]+|\d+)(?:u|ul|ull)?[ \t]*$",
    re.MULTILINE,
)
MAC_LIKE_RE = re.compile(
    r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])"
)

EARLY_LOG_CALL = "int raphael_usb_err = raphael_kernel_usb_start();"


def _patch_body(text: str) -> str:
    index = text.find("diff --git ")
    return "" if index < 0 else text[index:]


def _patch_hunks(text: str) -> list[list[str]]:
    body = _patch_body(text)
    hunks: list[list[str]] = []
    current: list[str] | None = None
    for line in body.splitlines():
        if line.startswith("@@"):
            current = []
            hunks.append(current)
        elif current is None:
            continue
        elif line.startswith(("diff --git ", "index ", "--- ", "+++ ")):
            current = None
        else:
            current.append(line)
    return [hunk for hunk in hunks if hunk]


def _hunk_content(line: str) -> str:
    if line.startswith(("+", "-", " ")):
        return line[1:]
    return line


def _first_index(lines: list[str], predicate) -> int:
    for index, line in enumerate(lines):
        if predicate(line):
            return index
    return -1


def validate_early_log_patch(text: str) -> list[str]:
    """Validate the T-M1-30 early USB/kernel-log patch ordering and failure path.

    Returns a list of defects; every mutation test calls this on a corrupted
    patch and must get a non-empty result.
    """
    errors: list[str] = []
    body = _patch_body(text)
    if not body:
        return ["missing diff body"]
    changed = re.findall(r"^diff --git a/(\S+) b/(\S+)$", body, re.M)
    if changed != [("bsd/kern/bsd_init.c", "bsd/kern/bsd_init.c")]:
        errors.append(f"unexpected changed files: {changed}")
    if "mountroot_post_hook" in body:
        errors.append("USB glue must not be started via mountroot_post_hook")
    for forbidden in ("PE_parse_boot_argn", "boot-arg", "bootarg"):
        if forbidden.lower() in body.lower():
            errors.append(f"new boot-arg/switch token present: {forbidden}")

    hunks = _patch_hunks(text)
    added = [line[1:] for hunk in hunks for line in hunk if line.startswith("+")]
    if sum(
        1 for line in added if line.strip() == "extern int raphael_kernel_usb_start(void);"
    ) != 1:
        errors.append("expected exactly one raphael_kernel_usb_start extern")
    if sum(
        1
        for line in added
        if line.strip() == "extern void raphael_kernel_usb_stage(const char *stage);"
    ) != 1:
        errors.append("expected exactly one raphael_kernel_usb_stage extern")
    call_uses = [
        line for line in added if line.strip() == EARLY_LOG_CALL
    ]
    if len(call_uses) != 1:
        errors.append(f"expected exactly one early USB start call, got {len(call_uses)}")
    if any(
        "raphael_kernel_usb_start(" in line
        and "extern " not in line
        and "bsd_init_kprintf(" not in line
        and line.strip() != EARLY_LOG_CALL
        for line in added
    ):
        errors.append("unexpected extra raphael_kernel_usb_start use")

    call_hunks = [
        index
        for index, hunk in enumerate(hunks)
        if any(
            line.startswith("+") and line[1:].strip() == EARLY_LOG_CALL
            for line in hunk
        )
    ]
    root_hunks = [
        index
        for index, hunk in enumerate(hunks)
        if any(
            line.startswith("+")
            and 'raphael_kernel_usb_stage("stage: root mounted");' in line
            for line in hunk
        )
    ]
    if len(call_hunks) != 1:
        errors.append("call hunk missing or duplicated")
    if len(root_hunks) != 1:
        errors.append("root-mounted stage marker hunk missing or duplicated")
    if len(call_hunks) == 1:
        hunk_index = call_hunks[0]
        hunk = hunks[hunk_index]
        contents = [_hunk_content(line) for line in hunk]
        idx_net = _first_index(contents, lambda line: line.strip() == "net_init_run();")
        idx_call = _first_index(
            contents, lambda line: line.strip() == EARLY_LOG_CALL
        )
        idx_stage = _first_index(
            contents,
            lambda line: line.strip()
            == 'raphael_kernel_usb_stage("stage: bsd_init pre-root-mount");',
        )
        idx_todr = _first_index(contents, lambda line: line.strip() == "inittodr(0);")
        if not (
            idx_net >= 0
            and idx_call > idx_net
            and idx_stage > idx_call
            and idx_todr > idx_stage
        ):
            errors.append(
                "early USB start/stage must be after net_init_run and before inittodr"
            )
        if not any(line.strip() == "#endif /* NETWORKING */" for line in contents):
            errors.append("missing NETWORKING initialization context anchor")
        hunk_added = [line[1:] for line in hunk if line.startswith("+")]
        normalized = re.sub(
            r"\s+", " ", " ".join(line.strip() for line in hunk_added)
        )
        expected_error = (
            "if (raphael_usb_err != 0) { "
            'printf("raphael: USB glue start failed (%d)\\n", raphael_usb_err); }'
        )
        if expected_error not in normalized:
            errors.append(
                "start failure must be reported explicitly without stopping boot"
            )
        for forbidden in ("panic", "return", "goto", "PE_parse_boot_argn"):
            if re.search(rf"\b{forbidden}\b", normalized):
                errors.append(f"failure path must not contain {forbidden}")
        if len(root_hunks) == 1 and hunk_index >= root_hunks[0]:
            errors.append("root-mounted stage marker must follow the start hunk")
    if len(root_hunks) == 1:
        root_hunk = hunks[root_hunks[0]]
        contents = [_hunk_content(line) for line in root_hunk]
        idx_secure = _first_index(
            contents, lambda line: line.strip() == "IOSecureBSDRoot(rootdevice);"
        )
        idx_stage = _first_index(
            contents,
            lambda line: line.strip()
            == 'raphael_kernel_usb_stage("stage: root mounted");',
        )
        idx_flag = _first_index(
            contents,
            lambda line: line.strip()
            == "mountlist.tqh_first->mnt_flag |= MNT_ROOTFS;",
        )
        if not (idx_secure >= 0 and idx_stage > idx_secure and idx_flag > idx_stage):
            errors.append("root-mounted stage marker must sit between mount and MNT_ROOTFS")
    return errors


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _macros(path: Path) -> dict[str, int]:
    return {
        name: int(value, 0)
        for name, value in MACRO_RE.findall(path.read_text(encoding="utf-8"))
    }


def _board() -> dict:
    return tomllib.loads(BOARD.read_text(encoding="utf-8"))


class UsbGlueBoardSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board = _board()
        self.phy = self.board["usb_phy"]
        self.glue = self.board["usb_glue"]
        self.phy_macros = _macros(PHY_HEADER)
        self.glue_macros = _macros(GLUE_HEADER)

    def test_board_schema_and_new_sections_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])
        self.assertEqual(check.validate_config_truth(ROOT), [])
        self.assertIn("usb_phy", self.board)
        self.assertIn("usb_glue", self.board)
        for section in (self.phy, self.glue):
            self.assertIn("sources", section)
            for key in section:
                if key == "sources":
                    continue
                self.assertIn(key, section["sources"], f"missing source for {key}")

    def test_header_constants_match_board_toml(self) -> None:
        for key, value in self.phy.items():
            if key in ("sources", "param_override"):
                continue
            if key == "compatible":
                self.assertIn(
                    f'#define SM8150_USB_PHY_COMPATIBLE "{value}"',
                    PHY_HEADER.read_text(encoding="utf-8"),
                )
                continue
            macro = f"SM8150_USB_PHY_{key.upper()}"
            self.assertIn(macro, self.phy_macros, f"missing {macro}")
            expected = value if isinstance(value, int) else int(str(value), 16)
            self.assertEqual(
                self.phy_macros[macro], expected, f"{macro} drifted from [usb_phy].{key}"
            )
        overrides = self.phy["param_override"]
        self.assertEqual(
            self.phy_macros["SM8150_USB_PHY_PARAM_OVERRIDE_COUNT"], len(overrides)
        )
        for index, entry in enumerate(overrides):
            self.assertEqual(
                self.phy_macros[f"SM8150_USB_PHY_PARAM_OVERRIDE_{index}_VALUE"],
                int(entry["value"], 16),
            )
            self.assertEqual(
                self.phy_macros[f"SM8150_USB_PHY_PARAM_OVERRIDE_{index}_OFFSET"],
                int(entry["offset"], 16),
            )
        for key, value in self.glue.items():
            if key == "sources":
                continue
            macro = f"SM8150_USB_GLUE_{key.upper()}"
            self.assertIn(macro, self.glue_macros, f"missing {macro}")
            expected = value if isinstance(value, int) else int(str(value), 16)
            self.assertEqual(
                self.glue_macros[macro], expected, f"{macro} drifted from [usb_glue].{key}"
            )
        # Static asserts in glue/xfer sources must agree with the board values.
        glue_source = (MODULE_DIR / "src" / "sm8150_usb_glue.c").read_text(
            encoding="utf-8"
        )
        self.assertIn("SM8150_USB_GLUE_EVENT_BUFFER_SIZE", glue_source)
        self.assertIn("SM8150_USB_GLUE_EP0_SETUP_TRB_LEN", glue_source)

    def test_pins_and_readme_citations_complete(self) -> None:
        pins = tomllib.loads(PINS_LINUX.read_text(encoding="utf-8"))
        mainline_paths = set(pins["mainline"]["paths"])
        raphael_paths = set(pins["raphael-dts"]["paths"])
        for path in (
            "drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c",
            "drivers/usb/dwc3/ep0.c",
            "drivers/clk/qcom/gdsc.c",
            "drivers/clk/qcom/gdsc.h",
            "drivers/usb/gadget/legacy/ether.c",
        ):
            self.assertIn(path, mainline_paths, f"mainline path not pinned: {path}")
        self.assertIn("drivers/usb/phy/phy-msm-snps-hs.c", raphael_paths)
        readme = README.read_text(encoding="utf-8")
        combined = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                README,
                PHY_HEADER,
                XFER_HEADER,
                GLUE_HEADER,
                XNU_HEADER,
                MODULE_DIR / "src" / "sm8150_usb_phy.c",
                MODULE_DIR / "src" / "sm8150_usb_xfer.c",
                MODULE_DIR / "src" / "sm8150_usb_glue.c",
                XNU_SOURCE,
            )
        )
        for section in (self.phy, self.glue):
            for key, ref in section["sources"].items():
                match = check.LINUX_SOURCE_RE.fullmatch(str(ref))
                self.assertIsNotNone(match, f"{key}: bad source ref {ref}")
                assert match is not None
                pin, rel, start, end = match.groups()
                paths = mainline_paths if pin == "mainline" else raphael_paths
                self.assertIn(rel, paths, f"{key}: path not pinned: {rel}")
                citation = f"{rel}:{start}" + (f"-{end}" if end else "")
                self.assertIn(citation, combined, f"missing citation {citation}")
        for expected in (
            "sm8150.dtsi:3449-3460",
            "sm8150.dtsi:3654-3656",
            "sm8150.dtsi:3657",
            "raphael-sm8150.dtsi:226-230",
            "drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:409",
            "drivers/usb/phy/phy-msm-snps-hs.c:335-349,418-420",
            "drivers/usb/dwc3/core.h:54-79",
            "drivers/usb/dwc3/gadget.c:4569-4571",
            "drivers/clk/qcom/gdsc.c:49",
            "drivers/clk/qcom/reset.c:19",
            "gcc-sm8150.c",
        ):
            if expected == "gcc-sm8150.c":
                self.assertIn(expected, readme)
            else:
                self.assertTrue(
                    expected in combined or expected.replace("drivers/", "") in readme,
                    f"missing citation {expected}",
                )
        for path in (
            PHY_HEADER,
            XFER_HEADER,
            GLUE_HEADER,
            XNU_HEADER,
            MODULE_DIR / "src" / "sm8150_usb_phy.c",
            MODULE_DIR / "src" / "sm8150_usb_xfer.c",
            MODULE_DIR / "src" / "sm8150_usb_glue.c",
            XNU_SOURCE,
            README,
        ):
            self.assertIsNone(
                MAC_LIKE_RE.search(path.read_text(encoding="utf-8")),
                f"literal MAC address must not appear in {path.relative_to(ROOT)}",
            )

    def test_new_section_validator_negative_cases(self) -> None:
        base = _board()

        def assert_error(mutator, needle: str) -> None:
            data = copy.deepcopy(base)
            mutator(data)
            errors = check.validate_board_data(data, ROOT)
            self.assertTrue(
                any(needle in error for error in errors),
                f"expected {needle!r} in {errors}",
            )

        assert_error(
            lambda d: d["usb_phy"]["sources"].pop("utmi_ctrl0_offset"),
            "[usb_phy].sources missing source for utmi_ctrl0_offset",
        )
        assert_error(
            lambda d: d["usb_phy"].__setitem__("utmi_ctrl0_offset", "bad"),
            "must be a hex string",
        )
        assert_error(
            lambda d: d["usb_phy"].__setitem__("reset_delay_max_us", 50),
            "reset_delay_max_us must be >= reset_delay_min_us",
        )
        assert_error(
            lambda d: d["usb_phy"].__setitem__("reset_delay_min_us", 0),
            "reset_delay_min_us must be a positive integer",
        )
        assert_error(
            lambda d: d["usb_phy"].__setitem__("param_override", []),
            "param_override must be a non-empty list",
        )
        assert_error(
            lambda d: d["usb_phy"]["param_override"][0].__setitem__("extra", "0x1"),
            "has unknown key(s): extra",
        )
        assert_error(
            lambda d: d["usb_phy"]["param_override"][0].__setitem__("value", "0x1ff"),
            "exceeds 8-bit range",
        )
        assert_error(
            lambda d: d["usb_phy"]["sources"].__setitem__("typo", "spec:docs/ARCHITECTURE.md#usb"),
            "does not name a field in [usb_phy]",
        )
        assert_error(
            lambda d: d["usb_glue"]["sources"].pop("irq_gic_spi"),
            "[usb_glue].sources missing source for irq_gic_spi",
        )
        assert_error(
            lambda d: d["usb_glue"].__setitem__("event_buffer_size", 0),
            "must be a positive integer",
        )
        assert_error(
            lambda d: d["usb_glue"].__setitem__("irq_gic_spi", 2000),
            "irq_gic_spi must be in 0..1020",
        )
        assert_error(
            lambda d: d["usb_glue"].__setitem__("event_count_mask", "bad"),
            "must be a hex string",
        )
        assert_error(
            lambda d: d["usb_glue"]["sources"].__setitem__(
                "gdsc_cfg_offset",
                "linux:mainline:drivers/clk/qcom/not-pinned.c:1",
            ),
            "Linux path not listed in pins",
        )
        assert_error(
            lambda d: d["usb_glue"]["sources"].__setitem__("typo", "spec:docs/ARCHITECTURE.md#usb"),
            "does not name a field in [usb_glue]",
        )

    def test_module_manifest_patch_and_xnu_wiring(self) -> None:
        module = json.loads((MODULE_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertEqual(module["name"], "sm8150_usb")
        self.assertEqual(module["subsystem"], "usb")
        self.assertEqual(
            module["sources"],
            [
                "src/sm8150_usb.c",
                "src/sm8150_usb_phy.c",
                "src/sm8150_usb_xfer.c",
                "src/sm8150_usb_glue.c",
                "src/sm8150_usb_ifnet.c",
                "src/sm8150_usb_xnu_glue.c",
                "src/sm8150_usb_ifnet_xnu.c",
            ],
        )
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
        test_names = {entry["name"] for entry in module["tests"]}
        self.assertEqual(
            test_names,
            {
                "sm8150_usb_host",
                "sm8150_usb_phy_host",
                "sm8150_usb_xfer_host",
                "sm8150_usb_glue_host",
                "sm8150_usb_ifnet_host",
                "sm8150_usb_xnu_glue_host",
            },
        )
        xnu_target = next(
            entry
            for entry in module["tests"]
            if entry["name"] == "sm8150_usb_xnu_glue_host"
        )
        self.assertEqual(
            xnu_target["sources"],
            ["tests/test_usb_xnu_glue.c", "src/sm8150_usb_xnu_glue.c"],
        )
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "porting")
        self.assertIn("soc/sm8150/usb", manifest["modules"])
        for test_rel in (
            "drivers/soc/sm8150/usb/tests/test_usb.c",
            "drivers/soc/sm8150/usb/tests/test_usb_phy.c",
            "drivers/soc/sm8150/usb/tests/test_usb_xfer.c",
            "drivers/soc/sm8150/usb/tests/test_usb_glue.c",
            "drivers/soc/sm8150/usb/tests/test_usb_xnu_glue.c",
            "tests/test_usb_driver.py",
            "tests/test_usb_glue.py",
        ):
            self.assertIn(test_rel, manifest["host_tests"])
        self.assertTrue(any("T-M1-16" in limit for limit in manifest["limits"]))
        self.assertTrue(any("MAC" in limit for limit in manifest["limits"]))
        self.assertIn("T-M1-16", manifest["next_action"])
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("soc/sm8150/usb", modules[profile])

        series = [
            line.strip()
            for line in SERIES.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertIn(
            "core/0004-start-usb-glue-before-root-mount.patch", series
        )
        self.assertNotIn(
            "core/0004-start-usb-glue-after-root-mount.patch", series
        )
        self.assertFalse(
            (PATCH_DIR / "core" / "0004-start-usb-glue-after-root-mount.patch").exists()
        )
        self.assertIn(
            "core/0005-enable-read-write-hfs-root-with-flush-durability.patch",
            series,
        )
        self.assertTrue(USB_PATCH.is_file())
        self.assertIn(
            "SPDX-License-Identifier: APSL-2.0",
            USB_PATCH.with_name(USB_PATCH.name + ".license").read_text(
                encoding="utf-8"
            ),
        )
        patch_text = USB_PATCH.read_text(encoding="utf-8")
        for marker in (
            "bsd/kern/bsd_init.c",
            "raphael_kernel_usb_start",
            "raphael_kernel_usb_stage",
            "calling raphael_kernel_usb_start",
            "raphael: USB glue start failed",
            "stage: bsd_init pre-root-mount",
            "stage: root mounted",
        ):
            self.assertIn(marker, patch_text)
        self.assertNotIn("mountroot_post_hook", patch_text)
        self.assertEqual(validate_early_log_patch(patch_text), [])
        self.assertNotIn("stage-", patch_text.lower())

        pins = tomllib.loads(PINS_XNU.read_text(encoding="utf-8"))
        usb_pin = pins["usb"]
        self.assertEqual(
            usb_pin["bsd_init_hook_source"], "bsd/kern/bsd_init.c:873-878,880-913"
        )
        self.assertIn(
            "osfmk/kern/startup.c:623-643,691-717,806-824",
            usb_pin["early_log_safety_source"],
        )
        self.assertIn(
            "iokit/Kernel/IOStartIOKit.cpp:131-160",
            usb_pin["early_log_iokit_source"],
        )
        self.assertIn("osfmk/arm/io_map.c:101-131", usb_pin["early_log_io_map_source"])
        self.assertIn(
            "pexpert/arm/pe_init.c:251-380,408-444",
            usb_pin["early_log_device_tree_source"],
        )
        self.assertIn(
            "bsd/kern/bsd_init.c:714-715,751-780,802-803,829-833,873-878",
            usb_pin["early_log_ifnet_source"],
        )
        self.assertIn(
            "bsd/kern/bsd_init.c:873-878,911-913",
            usb_pin["early_log_stage_anchor_source"],
        )
        self.assertIn("osfmk/arm64/machine_routines.c:1788-1794", usb_pin["io_map_source"])
        self.assertIn("osfmk/kern/clock.c:1632-1636", usb_pin["delay_source"])
        self.assertIn("iokit/IOKit/IOLib.h:243-260", usb_pin["dma_source"])
        self.assertIn("osfmk/arm/caches_internal.h:43", usb_pin["cache_sync_source"])
        self.assertIn("pexpert/pexpert/device_tree.h", usb_pin["device_tree_source"])
        self.assertIn("osfmk/arm/arm_init.c:545-549", usb_pin["chosen_lookup_source"])
        self.assertIn("iokit/Kernel/IOLib.cpp:254-268", usb_pin["thread_source"])
        self.assertIn("osfmk/kern/sched_prim.h:765-766,778-782", usb_pin["wait_timeout_source"])

    def test_xnu_glue_bindings_and_freestanding_compile(self) -> None:
        text = XNU_SOURCE.read_text(encoding="utf-8")
        for symbol in (
            "ml_io_map",
            "delay",
            "IOMallocContiguous",
            "IOFreeContiguous",
            "flush_dcache64",
            "IOCreateThread",
            "assert_wait_timeout",
            "thread_block",
            "SecureDTLookupEntry",
            "SecureDTGetProperty",
            "RAPHAEL_USB_XNU_MAC_PROPERTY",
            "RAPHAEL_USB_XNU_PEER_MAC_PROPERTY",
            "xnu_read_mac_property",
            "raphael_kernel_usb_start",
            "raphael_kernel_usb_stage",
            "sm8150_usb_glue_start",
            "sm8150_usb_glue_poll",
            "raphael_kernel_usb_ifnet_start",
            "raphael_kernel_usb_ifnet_poll",
            "raphael_kernel_usb_ifnet_stop",
        ):
            self.assertIn(symbol, text, f"missing XNU glue symbol {symbol}")
        header_text = XNU_HEADER.read_text(encoding="utf-8")
        self.assertIn('RAPHAEL_USB_XNU_MAC_PROPERTY "raphael-usb-mac"', header_text)
        self.assertIn(
            'RAPHAEL_USB_XNU_PEER_MAC_PROPERTY "raphael-usb-peer-mac"', header_text
        )
        for forbidden in ("printf", "kprintf", "IOLog"):
            self.assertNotIn(forbidden, text)
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "xnu_glue.o"
            cp = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    "-ffreestanding",
                    "-fno-builtin",
                    f"-I{MODULE_DIR / 'include'}",
                    f"-I{CLOCK_DIR / 'include'}",
                    f"-I{LOG_DIR / 'include'}",
                    "-c",
                    str(XNU_SOURCE),
                    "-o",
                    str(out),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            self.assertTrue(out.is_file())


def _prop(key: str, value: bytes, flag: int = 0) -> bytes:
    key_raw = (key.encode("utf-8") + b"\0").ljust(32, b"\0")
    raw_len = len(value) | (flag << 31)
    return key_raw + struct.pack("<I", raw_len) + value + b"\0" * ((-len(value)) & 3)


def _node(props: list[tuple[str, bytes, int]], children: list[bytes]) -> bytes:
    out = struct.pack("<II", len(props), len(children))
    for key, value, flag in props:
        out += _prop(key, value, flag)
    return out + b"".join(children)


def _s(value: str) -> bytes:
    return value.encode("utf-8") + b"\0"


def synthetic_template() -> bytes:
    product = _node(
        [
            ("name", _s("product"), 0),
            ("product-name", _s("iPhone X"), 0),
        ],
        [],
    )
    chosen = _node(
        [
            ("name", _s("chosen"), 0),
            ("crypto-hash-method", _s("sha2-384"), 0),
        ],
        [],
    )
    return _node(
        [
            ("name", _s("device-tree"), 0),
            ("model", _s("iPhone10,3"), 0),
            ("target-type", _s("D22"), 0),
            ("target-sub-type", _s("D22AP"), 0),
            ("compatible", _s("D22AP") + _s("iPhone10,3") + _s("AppleARM"), 0),
        ],
        [product, chosen],
    )


def board_toml_text() -> str:
    return (
        "schema_version = 1\n\n[adt]\n"
        'model = "iPhone10,3"\n'
        'target_type = "D22"\n'
        'target_sub_type = "D22AP"\n'
        'compatible = ["D22AP", "iPhone10,3", "AppleARM"]\n'
        'product_name = "iPhone X"\n'
        'crypto_hash_method = "sha2-384"\n'
        'unique_chip_id = "required"\n'
    )


class RuntimeMacInjectionTest(unittest.TestCase):
    LOCAL_TEXT = "02:aa:bb:cc:dd:ee"
    PEER_TEXT = "02:11:22:33:44:55"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.template = self.root / "template.adt"
        self.template.write_bytes(synthetic_template())
        self.board = self.root / "board.toml"
        self.board.write_text(board_toml_text(), encoding="utf-8")
        self.lock = self.root / "device.lock.toml"
        self.lock.write_text(
            "schema_version = 1\n\n[private_note]\n"
            f'usb_mac = "{self.LOCAL_TEXT}"\n'
            f'usb_peer_mac = "{self.PEER_TEXT}"\n',
            encoding="utf-8",
        )
        self.out = self.root / "out" / "kernel.adt"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ADT_CLI), *args],
            capture_output=True,
            text=True,
        )

    def _generate(self, out: Path, *extra: str) -> subprocess.CompletedProcess:
        return self._run(
            "generate",
            "--template", str(self.template),
            "--board", str(self.board),
            "--output", str(out),
            *extra,
        )

    def _parse_adt(self, data: bytes):
        loader = importlib.machinery.SourceFileLoader(
            "raphael_test_adtlib", str(ROOT / "boot" / "adt" / "adtlib.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = module
        loader.exec_module(module)
        return module.parse_adt(data)

    def test_runtime_lock_injects_properties_without_leaking_values(self) -> None:
        cp = self._generate(
            self.out, "--usb-mac-from-lock", "--device-lock", str(self.lock)
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        manifest_path = self.out.with_name(self.out.name + ".manifest.json")
        manifest_text = manifest_path.read_text(encoding="utf-8")
        for blob in (cp.stdout, cp.stderr, manifest_text):
            self.assertNotIn(self.LOCAL_TEXT, blob)
            self.assertNotIn(self.PEER_TEXT, blob)
            self.assertNotIn("aabbccddee", blob.lower())
            self.assertNotIn("1122334455", blob)
        manifest = json.loads(manifest_text)
        self.assertIs(manifest["usb_mac_injected"], True)
        self.assertIs(manifest["usb_peer_mac_injected"], True)
        image = self._parse_adt(self.out.read_bytes())
        chosen = image.child("chosen")
        self.assertEqual(
            chosen.require("raphael-usb-mac", "/chosen").value,
            bytes.fromhex("02aabbccddee"),
        )
        self.assertEqual(
            chosen.require("raphael-usb-peer-mac", "/chosen").value,
            bytes.fromhex("021122334455"),
        )
        out2 = self.root / "out2" / "kernel.adt"
        cp2 = self._generate(
            out2, "--usb-mac-from-lock", "--device-lock", str(self.lock)
        )
        self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
        self.assertEqual(self.out.read_bytes(), out2.read_bytes())

    def test_wifi_mac_fallback_and_missing_flag(self) -> None:
        fallback = self.root / "wifi.lock.toml"
        fallback.write_text(
            "schema_version = 1\n\n[private_note]\n"
            f'wifi_mac = "{self.LOCAL_TEXT}"\n'
            f'usb_peer_mac = "{self.PEER_TEXT}"\n',
            encoding="utf-8",
        )
        cp = self._generate(
            self.out, "--usb-mac-from-lock", "--device-lock", str(fallback)
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        image = self._parse_adt(self.out.read_bytes())
        self.assertEqual(
            image.child("chosen").require("raphael-usb-mac", "/chosen").value,
            bytes.fromhex("02aabbccddee"),
        )
        out_plain = self.root / "plain" / "kernel.adt"
        cp = self._generate(out_plain)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        image = self._parse_adt(out_plain.read_bytes())
        chosen = image.child("chosen")
        self.assertIsNone(chosen.get("raphael-usb-mac"))
        self.assertIsNone(chosen.get("raphael-usb-peer-mac"))
        manifest = json.loads(
            out_plain.with_name(out_plain.name + ".manifest.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIs(manifest["usb_mac_injected"], False)
        self.assertIs(manifest["usb_peer_mac_injected"], False)

    def test_invalid_or_missing_lock_fails_without_leaking(self) -> None:
        cases = {
            "missing-peer": (
                "schema_version = 1\n\n[private_note]\n"
                f'usb_mac = "{self.LOCAL_TEXT}"\n',
                "usb_peer_mac",
            ),
            "multicast": (
                "schema_version = 1\n\n[private_note]\n"
                'usb_mac = "01:aa:bb:cc:dd:ee"\n'
                f'usb_peer_mac = "{self.PEER_TEXT}"\n',
                "unicast DHCP",
            ),
            "same-address": (
                "schema_version = 1\n\n[private_note]\n"
                f'usb_mac = "{self.LOCAL_TEXT}"\n'
                f'usb_peer_mac = "{self.LOCAL_TEXT}"\n',
                "must differ",
            ),
            "bad-format": (
                "schema_version = 1\n\n[private_note]\n"
                'usb_mac = "zz"\n'
                f'usb_peer_mac = "{self.PEER_TEXT}"\n',
                "6 hex bytes",
            ),
        }
        for name, (content, needle) in cases.items():
            with self.subTest(name=name):
                lock = self.root / f"{name}.toml"
                lock.write_text(content, encoding="utf-8")
                out = self.root / name / "kernel.adt"
                cp = self._generate(
                    out, "--usb-mac-from-lock", "--device-lock", str(lock)
                )
                self.assertEqual(cp.returncode, 1)
                self.assertIn("adt generate: FAIL:", cp.stderr)
                # Test text must not echo the MAC literal.
                self.assertNotIn(self.LOCAL_TEXT, cp.stderr)
                if name == "multicast":
                    self.assertNotIn("01:aa:bb:cc:dd:ee", cp.stderr)
                else:
                    self.assertIn(
                        "usb_peer_mac" if name == "missing-peer" else
                        ("must differ" if name == "same-address" else "6 hex bytes"),
                        cp.stderr,
                    )
                self.assertFalse(out.exists())
        cp = self._generate(
            self.root / "missing" / "kernel.adt",
            "--usb-mac-from-lock",
            "--device-lock",
            str(self.root / "nope.toml"),
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("device lock not found", cp.stderr)


class UsbGlueHostMutationTest(unittest.TestCase):
    def _compile_and_run(self, module: Path, target: str) -> subprocess.CompletedProcess:
        compiler = _compiler()
        assert compiler is not None
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / target
            base = [
                compiler,
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-O2",
                f"-I{module / 'include'}",
            ]
            if target == "phy":
                cmd = base + [
                    str(module / "tests" / "test_usb_phy.c"),
                    str(module / "src" / "sm8150_usb_phy.c"),
                    "-o",
                    str(output),
                ]
            elif target == "ifnet":
                cmd = base + [
                    str(module / "tests" / "test_usb_ifnet.c"),
                    str(module / "src" / "sm8150_usb_ifnet.c"),
                    "-o",
                    str(output),
                ]
            elif target == "xnu":
                cmd = base + [
                    f"-I{CLOCK_DIR / 'include'}",
                    f"-I{LOG_DIR / 'include'}",
                    str(module / "tests" / "test_usb_xnu_glue.c"),
                    str(module / "src" / "sm8150_usb_xnu_glue.c"),
                    str(LOG_DIR / "src" / "raphael_kernel_log.c"),
                    "-o",
                    str(output),
                ]
            elif target == "xfer":
                cmd = base + [
                    f"-I{CLOCK_DIR / 'include'}",
                    str(module / "tests" / "test_usb_xfer.c"),
                    str(module / "src" / "sm8150_usb_xfer.c"),
                    str(module / "src" / "sm8150_usb.c"),
                    str(CLOCK_DIR / "src" / "sm8150_clock_rpmh.c"),
                    "-o",
                    str(output),
                ]
            else:
                cmd = base + [
                    f"-I{CLOCK_DIR / 'include'}",
                    f"-I{LOG_DIR / 'include'}",
                    str(module / "tests" / "test_usb_glue.c"),
                    str(module / "src" / "sm8150_usb_glue.c"),
                    str(module / "src" / "sm8150_usb_xfer.c"),
                    str(module / "src" / "sm8150_usb_phy.c"),
                    str(module / "src" / "sm8150_usb.c"),
                    str(module / "src" / "sm8150_usb_ifnet.c"),
                    str(CLOCK_DIR / "src" / "sm8150_clock_rpmh.c"),
                    str(LOG_DIR / "src" / "raphael_kernel_log.c"),
                    "-o",
                    str(output),
                ]
            built = subprocess.run(cmd, capture_output=True, text=True)
            if built.returncode != 0:
                return built
            return subprocess.run([str(output)], capture_output=True, text=True)

    def _assert_baseline(self, target: str) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        result = self._compile_and_run(MODULE_DIR, target)
        self.assertEqual(
            result.returncode,
            0,
            msg=f"baseline {target} host test failed:\n{result.stderr}",
        )
        self.assertIn("all checks passed", result.stdout)

    def _assert_mutation_fails(
        self, target: str, rel: str, old: str, new: str, defect: str
    ) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / "usb"
            shutil.copytree(MODULE_DIR, module)
            path = module / rel
            text = path.read_text(encoding="utf-8")
            self.assertIn(old, text, msg=f"mutation anchor missing in {rel}: {defect}")
            self.assertEqual(
                text.count(old), 1, msg=f"mutation anchor not unique: {defect}"
            )
            path.write_text(text.replace(old, new, 1), encoding="utf-8")
            result = self._compile_and_run(module, target)
            self.assertNotEqual(result.returncode, 0, msg=f"must fail when {defect}")
            self.assertIn(
                "FAIL:", result.stderr, msg=f"must fail with host check when {defect}"
            )

    def test_baseline_host_tests_pass(self) -> None:
        self._assert_baseline("phy")
        self._assert_baseline("xfer")
        self._assert_baseline("glue")
        self._assert_baseline("ifnet")
        self._assert_baseline("xnu")

    def test_phy_mutations_fail(self) -> None:
        self._assert_mutation_fails(
            "phy",
            "src/sm8150_usb_phy.c",
            "    status = phy_delay(hw, SM8150_USB_PHY_RESET_DELAY_MAX_US);",
            "    status = phy_delay(hw, 0u);",
            "the PHY reset delay is skipped",
        )
        self._assert_mutation_fails(
            "phy",
            "src/sm8150_usb_phy.c",
            "        status = phy_write(hw, state, phy_overrides[index].offset,\n"
            "                           phy_overrides[index].value);",
            "        status = phy_write(hw, state, phy_overrides[index].offset,\n"
            "                           phy_overrides[index].offset);",
            "the raphael override value is corrupted",
        )
        self._assert_mutation_fails(
            "phy",
            "src/sm8150_usb_phy.c",
            "    reg = (reg & ~mask) | (value & mask);",
            "    reg = (reg & ~mask) | (value & mask & 0u);",
            "write-mask preserves unrelated register bits",
        )

    def test_xfer_mutations_fail(self) -> None:
        self._assert_mutation_fails(
            "xfer",
            "src/sm8150_usb_xfer.c",
            "                     SM8150_USB_XFER_EP0_SETUP_LEN,",
            "                     16u,",
            "EP0 setup TRB length drifts from 8 bytes",
        )
        self._assert_mutation_fails(
            "xfer",
            "src/sm8150_usb_xfer.c",
            "            dcfg &= ~SM8150_USB_XFER_DCFG_DEVADDR_MASK;\n"
            "            dcfg |= ((uint32_t)w_value << SM8150_USB_XFER_DCFG_DEVADDR_SHIFT) &\n"
            "                    SM8150_USB_XFER_DCFG_DEVADDR_MASK;",
            "            dcfg &= ~SM8150_USB_XFER_DCFG_DEVADDR_MASK;",
            "SET_ADDRESS no longer programs DCFG.DeviceAddress",
        )
        self._assert_mutation_fails(
            "xfer",
            "src/sm8150_usb_xfer.c",
            "                (2u << SM8150_USB_XFER_DEPCMD_PARAM_SHIFT),",
            "                (0u << SM8150_USB_XFER_DEPCMD_PARAM_SHIFT),",
            "SET_CONFIGURATION uses resource index 0 instead of 2",
        )
        self._assert_mutation_fails(
            "xfer",
            "src/sm8150_usb_xfer.c",
            "                if (w_value == SM8150_USB_ECM_DATA_ALT_ACTIVE) {\n"
            "                    status = arm_bulk_out(state);\n"
            "                    if (status != SM8150_USB_XFER_OK) {\n"
            "                        return status;\n"
            "                    }\n"
            "                }",
            "                if (w_value == SM8150_USB_ECM_DATA_ALT_ACTIVE) {\n"
            "                    status = SM8150_USB_XFER_OK;\n"
            "                    (void)status;\n"
            "                }",
            "data altsetting 1 no longer arms bulk OUT RX",
        )
        self._assert_mutation_fails(
            "xfer",
            "src/sm8150_usb_xfer.c",
            "    state->bulk_in_zlp_pending = needs_zlp;",
            "    state->bulk_in_zlp_pending = false;",
            "exact max-packet-multiple TX no longer sends ZLP",
        )
        self._assert_mutation_fails(
            "xfer",
            "src/sm8150_usb_xfer.c",
            "    (void)sm8150_usb_ecm_set_configuration(&state->ecm, 0u);",
            "    (void)0;",
            "disconnect/reset no longer clears ECM configuration",
        )

    def test_glue_mutations_fail(self) -> None:
        self._assert_mutation_fails(
            "glue",
            "src/sm8150_usb_glue.c",
            "    if (glue_gdsc_power_on(&glue_state) != 0) {",
            "    if (glue_gdsc_power_on(&glue_state) != 0 && 0) {",
            "USB30_PRIM_GDSC power-on failure is ignored",
        )
        self._assert_mutation_fails(
            "glue",
            "src/sm8150_usb_glue.c",
            "    if (dma_allocated && ops.dma_free != NULL && dma_va != NULL) {\n"
            "        ops.dma_free(ops.ctx, dma_va, SM8150_USB_XFER_DMA_SIZE);\n"
            "    }",
            "    (void)ops;\n"
            "    (void)dma_allocated;\n"
            "    (void)dma_va;",
            "cleanup no longer frees the DMA arena",
        )
        self._assert_mutation_fails(
            "glue",
            "src/sm8150_usb_glue.c",
            "    payload[text_len++] = '\\n';",
            "    payload[text_len++] = '\\r';",
            "kernel-log UDP payload line terminator is corrupted",
        )
        self._assert_mutation_fails(
            "glue",
            "src/sm8150_usb_glue.c",
            "    if (sm8150_usb_log_default_config(\n"
            "            glue_state.local_mac, glue_state.peer_mac,\n"
            "            &glue_state.log_config) != SM8150_USB_OK) {",
            "    if (sm8150_usb_log_default_config(\n"
            "            glue_state.peer_mac, glue_state.local_mac,\n"
            "            &glue_state.log_config) != SM8150_USB_OK) {",
            "log frames swap runtime local/peer MACs",
        )
        self._assert_mutation_fails(
            "glue",
            "src/sm8150_usb_glue.c",
            "    raphael_kernel_log_set_sink(NULL);",
            "    (void)0;",
            "stop no longer clears the kernel-log sink",
        )
        self._assert_mutation_fails(
            "glue",
            "src/sm8150_usb_glue.c",
            "    if (sm8150_usb_xfer_ecm_ready(&glue_state.xfer)) {\n"
            "        log_status = raphael_kernel_log_flush();",
            "    if (0) {\n"
            "        log_status = raphael_kernel_log_flush();",
            "poll no longer flushes the queued kernel-log ring",
        )
        self._assert_mutation_fails(
            "glue",
            "src/sm8150_usb_glue.c",
            "    raphael_kernel_log_set_sink(&sink);",
            "    (void)sink;",
            "glue start no longer binds the kernel-log sink",
        )

    def test_xnu_glue_mutations_fail(self) -> None:
        self._assert_mutation_fails(
            "xnu",
            "src/sm8150_usb_xnu_glue.c",
            "    if (xnu_usb_started != 0u) {\n"
            "        return RAPHAEL_USB_XNU_OK;\n"
            "    }",
            "    if (0) {\n"
            "        return RAPHAEL_USB_XNU_OK;\n"
            "    }",
            "repeated raphael_kernel_usb_start is no longer idempotent",
        )
        self._assert_mutation_fails(
            "xnu",
            "src/sm8150_usb_xnu_glue.c",
            "    if (raphael_kernel_usb_ifnet_start(local_mac) !=\n"
            "        RAPHAEL_USB_IFNET_XNU_OK) {\n"
            "        raphael_kernel_usb_ifnet_stop();\n"
            "        sm8150_usb_glue_stop();\n"
            "        return RAPHAEL_USB_XNU_ERR_IFNET;\n"
            "    }",
            "    if (raphael_kernel_usb_ifnet_start(local_mac) !=\n"
            "        RAPHAEL_USB_IFNET_XNU_OK) {\n"
            "        return RAPHAEL_USB_XNU_ERR_IFNET;\n"
            "    }",
            "ifnet start failure no longer cleans up ifnet/glue",
        )
        self._assert_mutation_fails(
            "xnu",
            "src/sm8150_usb_xnu_glue.c",
            "    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, stage);",
            "    (void)stage;",
            "stage marker no longer reaches the kernel-log ring",
        )
        self._assert_mutation_fails(
            "xnu",
            "src/sm8150_usb_xnu_glue.c",
            "    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,\n"
            "                                  \"usb: pump thread started\");",
            "    (void)0;",
            "early start no longer queues the pump-thread milestone",
        )
        self._assert_mutation_fails(
            "xnu",
            "src/sm8150_usb_xnu_glue.c",
            "        (void)sm8150_usb_glue_poll();\n"
            "        raphael_kernel_usb_ifnet_poll();",
            "        raphael_kernel_usb_ifnet_poll();\n"
            "        (void)sm8150_usb_glue_poll();",
            "pump thread polls ifnet before glue/log flush",
        )
        self._assert_mutation_fails(
            "xnu",
            "src/sm8150_usb_xnu_glue.c",
            "                                  XNU_USB_WAIT_MS, XNU_USB_NSEC_PER_MSEC);",
            "                                  XNU_USB_WAIT_MS, 1u);",
            "pump thread wait timeout loses millisecond scale",
        )


class EarlyLogPatchMutationTest(unittest.TestCase):
    def _mutate_patch(self, old: str, new: str, defect: str) -> None:
        text = USB_PATCH.read_text(encoding="utf-8")
        self.assertIn(old, text, msg=f"patch mutation anchor missing: {defect}")
        self.assertEqual(text.count(old), 1, msg=f"anchor not unique: {defect}")
        mutated = text.replace(old, new, 1)
        defects = validate_early_log_patch(mutated)
        self.assertNotEqual(
            defects, [], msg=f"early-log validator must fail when {defect}"
        )

    def test_actual_patch_passes_validator(self) -> None:
        text = USB_PATCH.read_text(encoding="utf-8")
        self.assertEqual(validate_early_log_patch(text), [])

    def test_failure_check_removed(self) -> None:
        self._mutate_patch(
            "+\t\tif (raphael_usb_err != 0) {\n"
            "+\t\t\tprintf(\"raphael: USB glue start failed (%d)\\n\",\n"
            "+\t\t\t    raphael_usb_err);\n"
            "+\t\t}",
            "+\t\tif (0) {\n"
            "+\t\t\tprintf(\"raphael: USB glue start failed (%d)\\n\",\n"
            "+\t\t\t    raphael_usb_err);\n"
            "+\t\t}",
            "USB start failure is silently accepted",
        )

    def test_failure_turns_into_panic(self) -> None:
        self._mutate_patch(
            "+\t\tif (raphael_usb_err != 0) {\n"
            "+\t\t\tprintf(\"raphael: USB glue start failed (%d)\\n\",\n"
            "+\t\t\t    raphael_usb_err);\n"
            "+\t\t}",
            "+\t\tif (raphael_usb_err != 0) {\n"
            "+\t\t\tpanic(\"raphael usb %d\", raphael_usb_err);\n"
            "+\t\t}",
            "USB failure panics instead of continuing root mount",
        )

    def test_duplicate_call_added(self) -> None:
        self._mutate_patch(
            "+\traphael_kernel_usb_stage(\"stage: bsd_init pre-root-mount\");",
            "+\traphael_kernel_usb_stage(\"stage: bsd_init pre-root-mount\");\n"
            "+\t(void)raphael_kernel_usb_start();",
            "a duplicate early USB start call is added",
        )

    def test_call_moved_after_root_mount(self) -> None:
        text = USB_PATCH.read_text(encoding="utf-8")
        body = text[text.index("diff --git "):]
        first_hunk = body.index("@@ -890,6 +893,26 @@")
        second_hunk = body.index("@@ -948,6 +971,8 @@")
        mutated_body = (
            body[:first_hunk]
            + body[second_hunk:]
            + body[first_hunk:second_hunk].replace(
                "@@ -890,6 +893,26 @@", "@@ -948,6 +971,26 @@"
            )
        )
        mutated = text[: text.index("diff --git ")] + mutated_body
        defects = validate_early_log_patch(mutated)
        self.assertNotEqual(
            defects, [], msg="call after root mount must fail ordering validation"
        )

    def test_new_boot_arg_switch_rejected(self) -> None:
        self._mutate_patch(
            "+\traphael_kernel_usb_stage(\"stage: bsd_init pre-root-mount\");",
            "+\t(void)PE_parse_boot_argn(\"raphael_early_usb\", NULL, 0);\n"
            "+\traphael_kernel_usb_stage(\"stage: bsd_init pre-root-mount\");",
            "an unregistered diagnostic boot-arg is added",
        )

    def test_missing_net_init_anchor_rejected(self) -> None:
        self._mutate_patch(
            " \tnet_init_run();\n",
            " \t/* net_init_run removed */\n",
            "call no longer anchored after net_init_run",
        )

    def test_root_mounted_stage_missing_rejected(self) -> None:
        self._mutate_patch(
            "+\traphael_kernel_usb_stage(\"stage: root mounted\");\n",
            "+\t/* root stage marker removed */\n",
            "root mounted stage marker is missing",
        )


if __name__ == "__main__":
    unittest.main()
