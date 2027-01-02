"""Host tests for the T-M1-24 XNU startup adaptation and platform/clock/CPU
real-device backend glue.

These tests catch:
  - drift between boards/raphael/board.toml [power] SPMI facts, validator
    rules and backend header constants/pinned Linux citations;
  - drift between the XNU boot_args ABI mirror and boot/darwin T-M1-18 header
    (size/align/field offsets/constants);
  - missing/malformed exported XNU startup patch, missing license/series
    entry, or missing boot_args fallback/external bring-up hook/panic;
  - missing XNU glue wiring (ml_io_map/delay/SMC conduit) or SMC inline asm
    not emitting smc #0 with zeroed x4..x7;
  - module contract/manifest/module wiring gaps for the new modules;
  - C host tests that silently pass when ring overflow/sink errors,
    constructor binding, SPMI ownership/status/command encoding, RPMh
    completion/conflict/offset handling, PSCI trigger binding, boot_args
    validation, bring-up order or failure propagation are broken.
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
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
PINS_LINUX = ROOT / "pins" / "linux-reference.toml"
PINS_XNU = ROOT / "pins" / "xnu.toml"

LOG_DIR = ROOT / "drivers" / "common" / "kernel-log"
PLATFORM_DIR = ROOT / "drivers" / "soc" / "sm8150" / "platform"
CLOCK_DIR = ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh"
CPU_DIR = ROOT / "drivers" / "soc" / "sm8150" / "cpu"
POWER_POLICY_DIR = ROOT / "drivers" / "protocol" / "power-policy"
BRINGUP_DIR = ROOT / "drivers" / "board" / "raphael" / "bringup"
XNU_GLUE = BRINGUP_DIR / "src" / "raphael_xnu_glue.c"
BOOT_DARWIN_ARGS = ROOT / "boot" / "darwin" / "include" / "xnu_boot_args.h"
BRINGUP_HEADER = BRINGUP_DIR / "include" / "raphael_bringup.h"
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
SERIES = PATCH_DIR / "series"
CORE_PATCH = (
    PATCH_DIR
    / "core"
    / "0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch"
)

LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_boot_glue", str(ROOT / "tools" / "check")
)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = check
LOADER.exec_module(check)

DEFINE_RE = re.compile(
    r"^#define\s+([A-Z0-9_]+)\s+(0x[0-9A-Fa-f]+|\d+)u?\s*$", re.MULTILINE
)
STATIC_ASSERT_OFFSET_RE = re.compile(
    r"offsetof\(raphael_xnu_boot_args_t,\s*(\w+)\)\s*==\s*(\d+)u"
)


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _defines(path: Path) -> dict[str, int]:
    return {
        name: int(value, 0)
        for name, value in DEFINE_RE.findall(path.read_text(encoding="utf-8"))
    }


def validate_early_marker_patch(patch: str) -> list[str]:
    """Check T-M1-32 earliest arm_init marker stays at the intended point."""
    errors: list[str] = []
    marker = "diff --git a/osfmk/arm/arm_init.c b/osfmk/arm/arm_init.c\n"
    start = patch.find(marker)
    if start < 0:
        return ["missing osfmk/arm/arm_init.c diff in core/0001 patch"]
    next_diff = patch.find("\ndiff --git ", start + 1)
    section = patch[start : next_diff if next_diff >= 0 else len(patch)]
    extern = "extern void raphael_early_stage_mark_xnu_entry(void);"
    call = "+\traphael_early_stage_mark_xnu_entry();"
    if extern not in section:
        errors.append("missing raphael_early_stage_mark_xnu_entry extern declaration")
    if call not in section:
        errors.append("missing raphael_early_stage_mark_xnu_entry call")
    if section.count(call) != 1:
        errors.append("marker call must be added exactly once")
    setup = " \tarm_setup_pre_sign();"
    slide = " \tarm_slide_rebase_and_sign_image();"
    for token in (setup, slide):
        if token not in section:
            errors.append(f"missing arm_init anchor {token!r}")
    if not errors:
        i_setup = section.index(setup)
        i_call = section.index(call)
        i_slide = section.index(slide)
        if not (i_setup < i_call < i_slide):
            errors.append(
                "early marker must run after arm_setup_pre_sign() and before "
                "arm_slide_rebase_and_sign_image()/PE_init_platform()/arm_vm_init()"
            )
    added_lines = [
        line[1:]
        for line in section.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    for forbidden in ("PE_parse_boot_argn", "getenv", "sysctl", "boot-arg"):
        if any(forbidden in line for line in added_lines):
            errors.append(f"early marker patch must not add {forbidden}")
    return errors


class BoardPinsAndAbiTest(unittest.TestCase):
    def test_power_spmi_board_facts_and_sources(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        power = board["power"]
        expected = {
            "spmi_arb_base": 0x0C440000,
            "spmi_arb_core_size": 0x1100,
            "spmi_arb_chnls_base": 0x0C600000,
            "spmi_arb_chnls_size": 0x2000000,
            "spmi_arb_obsrvr_base": 0x0E600000,
            "spmi_arb_obsrvr_size": 0x100000,
            "spmi_arb_cnfg_base": 0x0C40A000,
            "spmi_arb_cnfg_size": 0x26000,
        }
        for field, value in expected.items():
            self.assertIn(field, power, msg=f"missing [power].{field}")
            self.assertEqual(int(str(power[field]), 16), value, field)
            self.assertIn(field, power["sources"], f"missing source for {field}")
            self.assertIn(
                "arch/arm64/boot/dts/qcom/sm8150.dtsi:",
                power["sources"][field],
            )
        self.assertEqual(power["spmi_arb_ee"], 0)
        self.assertIn("spmi_arb_ee", power["sources"])
        self.assertEqual(check.validate_board(ROOT), [])

    def test_power_validator_negative_cases(self) -> None:
        data = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        cases: list[tuple[str, list[str]]] = []

        def mutated(fn) -> dict:
            item = copy.deepcopy(data)
            fn(item["power"])
            return item

        cases.append(
            (
                "missing spmi source",
                [
                    mutated(
                        lambda p: p["sources"].pop("spmi_arb_base")
                    )
                ],
            )
        )
        cases.append(
            (
                "bad ee",
                [mutated(lambda p: p.__setitem__("spmi_arb_ee", 6))],
            )
        )
        cases.append(
            (
                "non-hex base",
                [mutated(lambda p: p.__setitem__("spmi_arb_base", "0xGG"))],
            )
        )
        cases.append(
            (
                "overflow",
                [
                    mutated(
                        lambda p: (
                            p.__setitem__("spmi_arb_base", "0xfffff000"),
                            p.__setitem__("spmi_arb_core_size", "0x2000"),
                        )
                    )
                ],
            )
        )
        expected_msgs = (
            "missing source for spmi_arb_base",
            "spmi_arb_ee must be in 0..5",
            "spmi_arb_base must be a hex string",
            "spmi_arb_base+spmi_arb_core_size exceeds 32-bit range",
        )
        for (label, items), expected in zip(cases, expected_msgs):
            with self.subTest(label=label):
                errors = check.validate_board_data(items[0], ROOT)
                self.assertTrue(
                    any(expected in err for err in errors),
                    msg=f"{label}: {errors}",
                )

    def test_backend_constants_and_citations(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))["power"]
        platform_h = _defines(
            PLATFORM_DIR / "include" / "sm8150_platform_backend.h"
        )
        self.assertEqual(platform_h["SM8150_SPMI_ARB_CORE_BASE"], int(board["spmi_arb_base"], 16))
        self.assertEqual(platform_h["SM8150_SPMI_ARB_CORE_SIZE"], int(board["spmi_arb_core_size"], 16))
        self.assertEqual(platform_h["SM8150_SPMI_ARB_CHNLS_BASE"], int(board["spmi_arb_chnls_base"], 16))
        self.assertEqual(platform_h["SM8150_SPMI_ARB_CHNLS_SIZE"], int(board["spmi_arb_chnls_size"], 16))
        self.assertEqual(platform_h["SM8150_SPMI_ARB_OBSRVR_BASE"], int(board["spmi_arb_obsrvr_base"], 16))
        self.assertEqual(platform_h["SM8150_SPMI_ARB_OBSRVR_SIZE"], int(board["spmi_arb_obsrvr_size"], 16))
        self.assertEqual(platform_h["SM8150_SPMI_ARB_CNFG_BASE"], int(board["spmi_arb_cnfg_base"], 16))
        self.assertEqual(platform_h["SM8150_SPMI_ARB_CNFG_SIZE"], int(board["spmi_arb_cnfg_size"], 16))
        self.assertEqual(platform_h["SM8150_SPMI_ARB_EE"], board["spmi_arb_ee"])
        self.assertEqual(platform_h["SM8150_SPMI_ARB_TIMEOUT_US"], 1000)
        self.assertEqual(platform_h["SM8150_SPMI_ARB_MAX_TRANS_BYTES"], 8)
        platform_text = (
            PLATFORM_DIR / "include" / "sm8150_platform_backend.h"
        ).read_text(encoding="utf-8")
        for snippet in (
            "#define SM8150_SPMI_ARB_STATUS_DONE (1u << 0)",
            "#define SM8150_SPMI_ARB_STATUS_FAILURE (1u << 1)",
            "#define SM8150_SPMI_ARB_STATUS_DENIED (1u << 2)",
            "#define SM8150_SPMI_ARB_STATUS_DROPPED (1u << 3)",
        ):
            self.assertIn(snippet, platform_text)
        self.assertEqual(platform_h["SM8150_SPMI_ARB_V5_APID_MAP_OFFSET"], 0x900)
        self.assertEqual(platform_h["SM8150_SPMI_ARB_V5_APID_OWNER_OFFSET"], 0x700)
        self.assertEqual(platform_h["SM8150_SPMI_ARB_V5_RW_APID_STRIDE"], 0x10000)
        self.assertEqual(platform_h["SM8150_SPMI_ARB_V5_OBS_APID_STRIDE"], 0x80)

        clock_h = _defines(
            CLOCK_DIR / "include" / "sm8150_clock_rpmh_backend.h"
        )
        self.assertEqual(clock_h["SM8150_RPMH_RSC_DRV_WINDOW_SIZE"], 0x10000)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_TCS_STRIDE"], 672)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_STRIDE_VER2_7"], 20)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_STRIDE_VER3_0"], 24)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CONTROL_VER2_7"], 0x14)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CONTROL_VER3_0"], 0x24)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_ENABLE_VER2_7"], 0x1C)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_ENABLE_VER3_0"], 0x2C)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_MSGID_VER2_7"], 0x30)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_MSGID_VER3_0"], 0x34)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_ADDR_VER2_7"], 0x34)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_ADDR_VER3_0"], 0x38)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_DATA_VER2_7"], 0x38)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_CMD_DATA_VER3_0"], 0x3C)
        clock_text = (
            CLOCK_DIR / "include" / "sm8150_clock_rpmh_backend.h"
        ).read_text(encoding="utf-8")
        for snippet in (
            "#define SM8150_RPMH_RSC_TCS_AMC_ENABLE (1u << 16)",
            "#define SM8150_RPMH_RSC_TCS_AMC_TRIGGER (1u << 24)",
            "#define SM8150_RPMH_RSC_CMD_MSGID_LEN 8u",
            "#define SM8150_RPMH_RSC_CMD_MSGID_RESP_REQ (1u << 8)",
            "#define SM8150_RPMH_RSC_CMD_MSGID_WRITE (1u << 16)",
        ):
            self.assertIn(snippet, clock_text)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_MAX_CMDS_PER_TCS"], 16)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_MAX_TCS_SLOTS"], 48)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_SYNC_READBACK_US"], 1000000)
        self.assertEqual(clock_h["SM8150_RPMH_RSC_TIMEOUT_MS"], 10000)

        pins = tomllib.loads(PINS_LINUX.read_text(encoding="utf-8"))
        for rel in (
            "drivers/spmi/spmi-pmic-arb.c",
            "drivers/soc/qcom/rpmh-rsc.c",
            "drivers/soc/qcom/rpmh-internal.h",
        ):
            self.assertIn(rel, pins["mainline"]["paths"])

        combined = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                PLATFORM_DIR / "include" / "sm8150_platform_backend.h",
                PLATFORM_DIR / "src" / "sm8150_platform_backend.c",
                CLOCK_DIR / "include" / "sm8150_clock_rpmh_backend.h",
                CLOCK_DIR / "src" / "sm8150_clock_rpmh_backend.c",
                CPU_DIR / "include" / "sm8150_cpu_backend.h",
                CPU_DIR / "src" / "sm8150_cpu_backend.c",
                BRINGUP_DIR / "README.md",
            )
        )
        for citation in (
            "spmi-pmic-arb.c:23-31",
            "spmi-pmic-arb.c:1305-1334",
            "spmi-pmic-arb.c:1432-1435",
            "rpmh-rsc.c:157-193",
            "rpmh-rsc.c:230-248",
            "rpmh-rsc.c:383-406",
            "rpmh-rsc.c:963-1025",
            "rpmh.c:25",
            "rpmh-internal.h:14-18",
            "psci.c:123-131",
            "arm-smccc.h:459,470,529-559",
        ):
            self.assertIn(
                citation, combined, msg=f"missing pinned citation {citation}"
            )

    def test_boot_args_mirror_matches_darwin_and_pinned_abi(self) -> None:
        darwin = BOOT_DARWIN_ARGS.read_text(encoding="utf-8")
        bringup = BRINGUP_HEADER.read_text(encoding="utf-8")
        for text in (darwin, bringup):
            for token in (
                "RAPHAEL_XNU_BOOT_ARGS_SIZE 1152u",
                "RAPHAEL_XNU_BOOT_ARGS_ALIGN 8u",
                "RAPHAEL_XNU_BOOT_LINE_LENGTH 1024u",
            ):
                self.assertIn(token, text)
        for offset in (
            ("Revision", 0),
            ("Version", 2),
            ("virtBase", 8),
            ("physBase", 16),
            ("memSize", 24),
            ("topOfKernelData", 32),
            ("Video", 40),
            ("machineType", 88),
            ("deviceTreeP", 96),
            ("deviceTreeLength", 104),
            ("CommandLine", 108),
            ("bootFlags", 1136),
            ("memSizeActual", 1144),
        ):
            field, value = offset
            self.assertIn(
                f"offsetof(raphael_xnu_boot_args_t, {field}) == {value}u",
                bringup,
                msg=f"bringup mirror offset drifted for {field}",
            )
            self.assertIn(
                f"offsetof(raphael_xnu_boot_args_t, {field}) == {value}u",
                darwin,
                msg=f"darwin T-M1-18 mirror offset drifted for {field}",
            )
        self.assertNotEqual(
            STATIC_ASSERT_OFFSET_RE.findall(bringup),
            [],
            "bringup boot_args static asserts must exist",
        )
        for cite in (
            "pexpert/pexpert/arm64/boot.h:25,31-38,52-55,57-71",
            "osfmk/arm/arm_init.c:545-563",
            "osfmk/arm64/start.s:460-472,481-486,795-797",
        ):
            self.assertIn(cite, bringup)


class XnuPatchAndModuleWiringTest(unittest.TestCase):
    def test_exported_xnu_startup_patch_and_series(self) -> None:
        series = [
            line.strip()
            for line in SERIES.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            series,
            [
                "link/0001-add-external-module-object-link-hook.patch",
                "core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch",
                "core/0002-add-built-in-apple-oss-hfs-filesystem.patch",
                "core/0003-bind-read-only-ufs-root-to-hfs-mount.patch",
                "core/0004-start-usb-glue-before-root-mount.patch",
                "core/0005-enable-read-write-hfs-root-with-flush-durability.patch",
                "core/0006-expose-boot-metadata-from-chosen-for-health-marker.patch",
                "core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch",
                "core/0008-defer-kprintf.patch",
                "core/0009-gate-pre-oslog-vprintf-on-guard-experiment-branch.patch",
                "core/0010-expand-arm-vm-init-early-l3-window-by-one-twig.patch",
                "core/0011-add-software-crypto-functions-runtime-and-registration.patch",
                "core/0012-make-read-random-and-write-random-safe-before-prng-install.patch",
                "core/0013-builtin-trust-runtime-interfaces.patch",
                "core/0014-add-bsd-init-stage-trace-probes-for-guard.patch",
                "core/0015-builtin-platform-expert-personality.patch",
                "core/0016-add-pe-lockdown-and-expert-start-probes-for-guard.patch",
                "core/0017-route-sm8150-vtimer-ppi19-through-gicv3-group1-irq.patch",
                "core/0018-draw-guard-timer-irq-count-bars-for-exp46.patch",
                "core/0019-register-raphael-boot-cpu-and-set-max-cpus.patch",
                "core/0020-add-exp47-boot-cpu-and-timer-dual-count-guard-probes.patch",
                "core/0021-add-built-in-libpthread-kernel-provider-for-raphael.patch",
            ],
        )
        self.assertTrue(CORE_PATCH.is_file())
        license_path = CORE_PATCH.with_name(CORE_PATCH.name + ".license")
        self.assertIn(
            "SPDX-License-Identifier: APSL-2.0",
            license_path.read_text(encoding="utf-8"),
        )
        patch = CORE_PATCH.read_text(encoding="utf-8")
        self.assertIn("Subject: [PATCH] core: adapt DarwinLoader boot_args", patch)
        self.assertEqual(validate_early_marker_patch(patch), [])
        self.assertIn("extern void raphael_early_stage_mark_xnu_entry(void);", patch)
        self.assertIn("raphael_early_stage_mark_xnu_entry();", patch)
        self.assertIn("extern int raphael_kernel_bringup(boot_args *args);", patch)
        self.assertIn("gDramBase = (unsigned long)args->physBase;", patch)
        self.assertIn(
            "gDramSize = (unsigned long)(args->memSizeActual ? args->memSizeActual : args->memSize);",
            patch,
        )
        self.assertIn("int bringup_status = raphael_kernel_bringup(args);", patch)
        self.assertIn("panic(\"%s: raphael kernel bringup failed (%d)\"", patch)
        changed_files = re.findall(r"^diff --git a/(\S+) b/(\S+)$", patch, re.M)
        self.assertEqual(
            changed_files,
            [
                ("config/MASTER.arm64.raphael", "config/MASTER.arm64.raphael"),
                ("config/Makefile", "config/Makefile"),
                ("config/RAPHAEL.unavailable.exports", "config/RAPHAEL.unavailable.exports"),
                ("libkern/libkern/Block_private.h", "libkern/libkern/Block_private.h"),
                ("makedefs/MakeInc.def", "makedefs/MakeInc.def"),
                ("osfmk/arm/arm_init.c", "osfmk/arm/arm_init.c"),
                ("osfmk/arm/pmap/pmap.c", "osfmk/arm/pmap/pmap.c"),
                ("osfmk/arm/pmap/pmap_data.h", "osfmk/arm/pmap/pmap_data.h"),
                ("osfmk/arm64/generic_arm64_support.c", "osfmk/arm64/generic_arm64_support.c"),
                ("osfmk/arm64/ppl/sart.h", "osfmk/arm64/ppl/sart.h"),
                ("osfmk/arm64/ppl/uat.h", "osfmk/arm64/ppl/uat.h"),
                ("osfmk/arm64/proc_reg.h", "osfmk/arm64/proc_reg.h"),
                ("osfmk/arm64/start.s", "osfmk/arm64/start.s"),
                ("osfmk/arm64/tunables/tunables.s", "osfmk/arm64/tunables/tunables.s"),
                ("osfmk/conf/files.arm64", "osfmk/conf/files.arm64"),
                ("pexpert/pexpert/arm64/Makefile", "pexpert/pexpert/arm64/Makefile"),
                ("pexpert/pexpert/arm64/RAPHAEL.h", "pexpert/pexpert/arm64/RAPHAEL.h"),
                ("pexpert/pexpert/arm64/apple_arm64_cpu.h", "pexpert/pexpert/arm64/apple_arm64_cpu.h"),
                ("pexpert/pexpert/arm64/board_config.h", "pexpert/pexpert/arm64/board_config.h"),
            ],
        )
        patch_body = patch[patch.find("diff --git ") :]
        self.assertIn("diff --git a/osfmk/arm64/start.s", patch_body)
        self.assertNotIn("raphael_start", patch_body)
        self.assertNotIn("_raphael_start", patch_body)
        self.assertNotIn("KERNEL_ENTRY_SYMBOL", patch_body)
        for marker in (
            "MACHINE_FLAGS_ARM64_RAPHAEL",
            "generic_arm64_support.c",
            "ml_enable_monitor",
            "sart_bootstrap",
            "uat_bootstrap",
            "b\tEXT(start_first_cpu)",
            "config/MASTER.arm64.raphael",
            "Block_private.h",
            "__has_feature(ptrauth_calls) && __has_feature(ptrauth_signed_block_descriptors)",
            "apple_arm64_regs.h",
            "pmap_phys_write_disable",
            "ptep_get_iommu",
            "PMAP_CS_PPL_MONITOR || PMAP_CS_INCLUDE_CODE_SIGNING",
            "RAPHAEL.unavailable.exports",
            "EXPORTS_FILES_RESOLVED",
            "Private.Tightbeam.exports",
        ):
            self.assertIn(marker, patch_body)
        for forbidden in ("stage-", "fuzz", "--3way"):
            self.assertNotIn(forbidden, patch.lower())

        pins = tomllib.loads(PINS_XNU.read_text(encoding="utf-8"))
        self.assertEqual(pins["config"]["machine_config"], "RAPHAEL")
        bringup_pin = pins.get("bringup")
        self.assertIsInstance(bringup_pin, dict)
        for key in (
            "dram_props_source",
            "hook_call_source",
            "boot_args_abi_source",
            "io_map_decl_source",
            "io_map_prototype_source",
            "delay_prototype_source",
            "early_marker_arm_init_source",
            "early_marker_bootstrap_source",
            "early_marker_cache_source",
            "early_marker_boot_el_source",
            "early_entry_stub_source",
            "early_entry_kdk_source",
            "early_entry_boot_state_source",
            "baremetal_machine_config_source",
            "baremetal_support_source",
        ):
            self.assertIn(key, bringup_pin)
        # T-M1-32 mutations: dropping/moving the early marker or adding a
        # diagnostic switch must be caught by the patch validator.
        mutations = (
            ("marker call removed",
             "+\traphael_early_stage_mark_xnu_entry();\n", ""),
            ("marker call moved after arm_vm_init",
             " \tarm_setup_pre_sign();\n \n+\t/*\n"
             "+\t * raphael-ios18: earliest safe stage marker. start.s has enabled the\n"
             "+\t * MMU/caches (osfmk/arm64/start.s:585-619,740-749) with the TTBR0 V=P\n"
             "+\t * identity mapping covering [kernel header, physBase+memSize)\n"
             "+\t * (start.s:560-583,613-619); the sourced splash framebuffer\n"
             "+\t * (0x9c000000) lies inside that mapping. Runs before PE_init_platform()\n"
             "+\t * and arm_vm_init() so the XNU_BOOT_ARGS color proves arm_init entry.\n"
             "+\t * Best-effort: a framebuffer write failure is ignored.\n"
             "+\t */\n"
             "+\traphael_early_stage_mark_xnu_entry();\n"
             "+\n"
             " \tarm_slide_rebase_and_sign_image();",
             " \tarm_setup_pre_sign();\n \n"
             " \tarm_slide_rebase_and_sign_image();"),
        )
        for label, old, new in mutations:
            with self.subTest(label=label):
                self.assertIn(old, patch, msg=label)
                mutated = patch.replace(old, new, 1)
                if label == "marker call moved after arm_vm_init":
                    anchor = " \tarm_vm_init(xmaxmem, args);\n"
                    self.assertIn(anchor, mutated)
                    mutated = mutated.replace(
                        anchor,
                        anchor + "+\traphael_early_stage_mark_xnu_entry();\n",
                        1,
                    )
                self.assertNotEqual(validate_early_marker_patch(mutated), [], msg=label)
        mutated = patch.replace(
            "extern void raphael_early_stage_mark_xnu_entry(void);",
            "extern void raphael_early_stage_mark_xnu_entry(void);\n+\tint x = PE_parse_boot_argn(\"x\", 0, 0);",
            1,
        )
        self.assertNotEqual(validate_early_marker_patch(mutated), [])

    def test_xnu_glue_wiring_and_freestanding_compile(self) -> None:
        glue = XNU_GLUE.read_text(encoding="utf-8")
        self.assertIn("extern uint64_t ml_io_map(uint64_t phys_addr, uint64_t size);", glue)
        self.assertIn("extern void delay(int usec);", glue)
        self.assertIn("ops.map_mmio = xnu_map_mmio;", glue)
        self.assertIn("ops.delay_us = xnu_delay_us;", glue)
        self.assertIn("ops.psci_call = sm8150_cpu_smc_call;", glue)
        self.assertIn("return (int)raphael_bringup_init(&ops, args);", glue)
        self.assertIn("osfmk/arm64/machine_routines.c:1788-1794", glue)
        self.assertIn("osfmk/kern/clock.c:1632-1636", glue)
        self.assertIn("raphael_kernel_bringup", glue)

        compiler = _compiler()
        if compiler is None:
            self.skipTest("no C compiler available")
        if shutil.which("ld.lld") is None and compiler == "clang":
            pass
        sources = {
            LOG_DIR / "src" / "raphael_kernel_log.c": [LOG_DIR / "include"],
            PLATFORM_DIR / "src" / "sm8150_platform_backend.c": [
                PLATFORM_DIR / "include"
            ],
            CLOCK_DIR / "src" / "sm8150_clock_rpmh_backend.c": [
                CLOCK_DIR / "include"
            ],
            CPU_DIR / "src" / "sm8150_cpu_backend.c": [
                CPU_DIR / "include",
                PLATFORM_DIR / "include",
            ],
            BRINGUP_DIR / "src" / "raphael_bringup.c": [
                BRINGUP_DIR / "include",
                LOG_DIR / "include",
                (ROOT / "drivers" / "common" / "early-stage" / "include"),
                CLOCK_DIR / "include",
                PLATFORM_DIR / "include",
                CPU_DIR / "include",
            ],
            XNU_GLUE: [
                BRINGUP_DIR / "include",
                CPU_DIR / "include",
                PLATFORM_DIR / "include",
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            for index, (source, includes) in enumerate(sources.items()):
                out = Path(tmp) / f"obj{index}.o"
                cmd = [
                    compiler,
                    "--target=aarch64-none-elf",
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    "-ffreestanding",
                    "-fno-builtin",
                    "-fno-stack-protector",
                    "-fno-asynchronous-unwind-tables",
                    "-c",
                    *[f"-I{path}" for path in includes],
                    str(source),
                    "-o",
                    str(out),
                ]
                cp = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(
                    cp.returncode,
                    0,
                    msg=f"freestanding compile failed for {source}:\n{cp.stderr}",
                )
                self.assertGreater(out.stat().st_size, 0)

    def test_smc_call_inline_asm_abi_and_mutations(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no C compiler available")
        source = CPU_DIR / "src" / "sm8150_cpu_backend.c"

        def asm_for(text: str) -> str | None:
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / "cpu.c"
                src.write_text(text, encoding="utf-8")
                out = Path(tmp) / "cpu.s"
                cmd = [
                    compiler,
                    "--target=aarch64-none-elf",
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    "-ffreestanding",
                    "-fno-builtin",
                    "-S",
                    f"-I{CPU_DIR / 'include'}",
                    f"-I{PLATFORM_DIR / 'include'}",
                    str(src),
                    "-o",
                    str(out),
                ]
                cp = subprocess.run(cmd, capture_output=True, text=True)
                if cp.returncode != 0:
                    return None
                return out.read_text(encoding="utf-8")

        def smc_ok(asm: str | None) -> bool:
            if asm is None:
                return False
            match = re.search(
                r"sm8150_cpu_smc_call:\s*(.*?)(?:\.Lfunc_end|\.size\s+sm8150_cpu_smc_call)",
                asm,
                re.DOTALL,
            )
            if match is None:
                return False
            body = match.group(1)
            if not re.search(r"\bsmc\s+#0\b", body):
                return False
            for reg in ("x4", "x5", "x6", "x7"):
                if not re.search(rf"mov\s+{reg},\s+xzr", body):
                    return False
            return True

        original = source.read_text(encoding="utf-8")
        self.assertTrue(
            smc_ok(asm_for(original)),
            "arm64 SMC call must issue smc #0 with x4..x7 zeroed",
        )
        mutated = original.replace('"smc #0\\n"', '"nop\\n"', 1)
        self.assertNotEqual(mutated, original)
        self.assertFalse(smc_ok(asm_for(mutated)))
        mutated = original.replace(
            'register uint64_t x4 __asm__("x4") = 0u;',
            'register uint64_t x4 __asm__("x4") = 1u;',
            1,
        )
        self.assertNotEqual(mutated, original)
        self.assertFalse(smc_ok(asm_for(mutated)))

    def test_module_and_manifest_wiring(self) -> None:
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("common/kernel-log", modules[profile])
            self.assertIn("board/raphael/bringup", modules[profile])

        platform = json.loads((PLATFORM_DIR / "module.json").read_text(encoding="utf-8"))
        clock = json.loads((CLOCK_DIR / "module.json").read_text(encoding="utf-8"))
        cpu = json.loads((CPU_DIR / "module.json").read_text(encoding="utf-8"))
        log = json.loads((LOG_DIR / "module.json").read_text(encoding="utf-8"))
        bringup = json.loads((BRINGUP_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertIn("src/sm8150_platform_backend.c", platform["sources"])
        self.assertIn("src/sm8150_clock_rpmh_backend.c", clock["sources"])
        self.assertIn("src/sm8150_cpu_backend.c", cpu["sources"])
        self.assertEqual(log["name"], "kernel_log")
        self.assertEqual(bringup["name"], "raphael_bringup")
        self.assertIn("src/raphael_xnu_glue.c", bringup["sources"])
        self.assertIn(
            "board/raphael/bringup",
            tomllib.loads(
                (ROOT / "kernel" / "subsystems" / "core-kernel" / "manifest.toml")
                .read_text(encoding="utf-8")
            )["modules"],
        )
        for name in ("core-kernel", "platform", "cpu"):
            manifest = tomllib.loads(
                (ROOT / "kernel" / "subsystems" / name / "manifest.toml").read_text(
                    encoding="utf-8"
                )
            )
            self.assertIn("tests/test_kernel_boot_glue.py", manifest["host_tests"])
        core = tomllib.loads(
            (ROOT / "kernel" / "subsystems" / "core-kernel" / "manifest.toml")
            .read_text(encoding="utf-8")
        )
        self.assertIn("common/kernel-log", core["modules"])
        self.assertIn("board/raphael/bringup", core["modules"])


class HostFailabilityTest(unittest.TestCase):
    COPY_DIRS = (
        "drivers/common/kernel-log",
        "drivers/common/early-stage",
        "drivers/protocol/power-policy",
        "drivers/soc/sm8150/platform",
        "drivers/soc/sm8150/clock-rpmh",
        "drivers/soc/sm8150/cpu",
        "drivers/board/raphael/bringup",
    )

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.work = Path(self._tmp.name) / "repo"
        for rel in self.COPY_DIRS:
            shutil.copytree(ROOT / rel, self.work / rel)

    def _includes(self, *paths: Path) -> list[str]:
        return [f"-I{path}" for path in paths]

    def _targets(self) -> dict[str, tuple[list[Path], list[Path]]]:
        work = self.work
        log = work / "drivers/common/kernel-log"
        early = work / "drivers/common/early-stage"
        platform = work / "drivers/soc/sm8150/platform"
        clock = work / "drivers/soc/sm8150/clock-rpmh"
        cpu = work / "drivers/soc/sm8150/cpu"
        policy = work / "drivers/protocol/power-policy"
        bringup = work / "drivers/board/raphael/bringup"
        return {
            "kernel_log": (
                [log / "tests/test_kernel_log.c", log / "src/raphael_kernel_log.c"],
                [log / "include"],
            ),
            "platform_backend": (
                [
                    platform / "tests/test_platform_backend.c",
                    platform / "src/sm8150_platform_backend.c",
                    platform / "src/sm8150_platform.c",
                    policy / "src/power_policy.c",
                ],
                [platform / "include", policy / "include"],
            ),
            "clock_backend": (
                [
                    clock / "tests/test_clock_rpmh_backend.c",
                    clock / "src/sm8150_clock_rpmh_backend.c",
                    clock / "src/sm8150_clock_rpmh.c",
                ],
                [clock / "include"],
            ),
            "cpu_backend": (
                [
                    cpu / "tests/test_cpu_backend.c",
                    cpu / "src/sm8150_cpu_backend.c",
                    cpu / "src/sm8150_cpu.c",
                    clock / "src/sm8150_clock_rpmh.c",
                    platform / "src/sm8150_platform.c",
                    policy / "src/power_policy.c",
                ],
                [
                    cpu / "include",
                    platform / "include",
                    clock / "include",
                    policy / "include",
                ],
            ),
            "bringup": (
                [
                    bringup / "tests/test_bringup.c",
                    bringup / "src/raphael_bringup.c",
                    log / "src/raphael_kernel_log.c",
                    early / "src/raphael_early_stage.c",
                    clock / "src/sm8150_clock_rpmh_backend.c",
                    clock / "src/sm8150_clock_rpmh.c",
                    platform / "src/sm8150_platform_backend.c",
                    platform / "src/sm8150_platform.c",
                    cpu / "src/sm8150_cpu_backend.c",
                    cpu / "src/sm8150_cpu.c",
                    policy / "src/power_policy.c",
                ],
                [
                    bringup / "include",
                    log / "include",
                    early / "include",
                    clock / "include",
                    platform / "include",
                    cpu / "include",
                    policy / "include",
                ],
            ),
        }

    def _run_target(self, name: str, output: Path) -> subprocess.CompletedProcess:
        compiler = _compiler()
        assert compiler is not None
        sources, includes = self._targets()[name]
        cmd = [
            compiler,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            *self._includes(*includes),
            *[str(s) for s in sources],
            "-o",
            str(output),
        ]
        built = subprocess.run(cmd, capture_output=True, text=True)
        if built.returncode != 0:
            return built
        return subprocess.run([str(output)], capture_output=True, text=True)

    def test_baseline_host_tests_pass(self) -> None:
        if _compiler() is None:
            self.skipTest("no C compiler available")
        for name in self._targets():
            with self.subTest(target=name):
                result = self._run_target(name, self.work / f"{name}_host")
                self.assertEqual(
                    result.returncode, 0, msg=f"{name} baseline failed:\n{result.stderr}"
                )
                self.assertIn("all checks passed", result.stdout)

    def _assert_mutation_fails(
        self, target: str, rel: str, old: str, new: str, defect: str
    ) -> None:
        if _compiler() is None:
            self.skipTest("no C compiler available")
        path = self.work / rel
        original = path.read_text(encoding="utf-8")
        self.assertIn(old, original, msg=f"mutation anchor missing in {rel}")
        path.write_text(original.replace(old, new, 1), encoding="utf-8")
        try:
            result = self._run_target(target, self.work / f"{target}_mut")
        finally:
            path.write_text(original, encoding="utf-8")
        self.assertNotEqual(
            result.returncode,
            0,
            msg=f"{target} host test must fail when {defect}\nstdout={result.stdout}",
        )
        self.assertIn("FAIL:", result.stderr)

    def test_kernel_log_mutations_fail(self) -> None:
        rel = "drivers/common/kernel-log/src/raphael_kernel_log.c"
        self._assert_mutation_fails(
            "kernel_log",
            rel,
            "kernel_log.dropped++;",
            "/* dropped counter removed */",
            "ring overflow drops are not counted",
        )
        self._assert_mutation_fails(
            "kernel_log",
            rel,
            "return RAPHAEL_KERNEL_LOG_ERR_SINK;",
            "return RAPHAEL_KERNEL_LOG_OK;",
            "sink failure is swallowed",
        )
        self._assert_mutation_fails(
            "kernel_log",
            rel,
            "index + 1u < RAPHAEL_KERNEL_LOG_TEXT_MAX",
            "index + 1u < RAPHAEL_KERNEL_LOG_TEXT_MAX - 1u",
            "text truncation bound shrinks",
        )

    def test_platform_backend_mutations_fail(self) -> None:
        rel = "drivers/soc/sm8150/platform/src/sm8150_platform_backend.c"
        self._assert_mutation_fails(
            "platform_backend",
            rel,
            "if (write && !chosen_owner_ours) {",
            "if (0 && write && !chosen_owner_ours) {",
            "SPMI write-owner enforcement is removed",
        )
        self._assert_mutation_fails(
            "platform_backend",
            rel,
            "(((uint32_t)addr & 0xffu) << 4)",
            "(((uint32_t)addr & 0xffu) << 5)",
            "SPMI command address field shifts wrong",
        )
        self._assert_mutation_fails(
            "platform_backend",
            rel,
            "if ((status_value &\n                 (SM8150_SPMI_ARB_STATUS_FAILURE |\n                  SM8150_SPMI_ARB_STATUS_DROPPED)) != 0u) {",
            "if (false) {",
            "SPMI failure/dropped status bits are ignored",
        )
        self._assert_mutation_fails(
            "platform_backend",
            rel,
            "if (state->delay_us(state->delay_ctx, 1u) != 0) {\n            return SM8150_SPMI_ARB_ERR_DELAY;\n        }",
            "if (state->delay_us(state->delay_ctx, 1u) != 0) {\n            return SM8150_SPMI_ARB_OK;\n        }",
            "SPMI delay failure is swallowed",
        )

    def test_clock_backend_mutations_fail(self) -> None:
        rel = "drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh_backend.c"
        self._assert_mutation_fails(
            "clock_backend",
            rel,
            "rsc->reg_control = SM8150_RPMH_RSC_CONTROL_VER3_0;",
            "rsc->reg_control = SM8150_RPMH_RSC_CONTROL_VER2_7;",
            "RSC v3.0 CONTROL offset is wrong",
        )
        self._assert_mutation_fails(
            "clock_backend",
            rel,
            "rsc->reg_cmd_enable = SM8150_RPMH_RSC_CMD_ENABLE_VER3_0;",
            "rsc->reg_cmd_enable = SM8150_RPMH_RSC_CMD_ENABLE_VER2_7;",
            "RSC v3.0 CMD_ENABLE offset is wrong",
        )
        self._assert_mutation_fails(
            "clock_backend",
            rel,
            "if (cmds[index].addr == inflight_addr) {\n                    return SM8150_RPMH_BACKEND_ERR_BUSY;\n                }",
            "if (0 && cmds[index].addr == inflight_addr) {\n                    return SM8150_RPMH_BACKEND_ERR_BUSY;\n                }",
            "inflight RPMh address conflict check is removed",
        )
        self._assert_mutation_fails(
            "clock_backend",
            rel,
            "rsc->tcs_base_offset + SM8150_RPMH_RSC_IRQ_CLEAR_OFFSET,\n                bit);",
            "rsc->tcs_base_offset + SM8150_RPMH_RSC_IRQ_STATUS_OFFSET,\n                bit);",
            "RPMh completion does not ack IRQ_CLEAR",
        )
        self._assert_mutation_fails(
            "clock_backend",
            rel,
            "enable |= SM8150_RPMH_RSC_TCS_AMC_TRIGGER;",
            "enable |= 0u;",
            "RPMh TCS trigger bit is not set",
        )

    def test_cpu_and_bringup_mutations_fail(self) -> None:
        cpu_rel = "drivers/soc/sm8150/cpu/src/sm8150_cpu_backend.c"
        self._assert_mutation_fails(
            "cpu_backend",
            cpu_rel,
            "backend->trigger = sm8150_cpu_platform_trigger;",
            "backend->trigger = NULL;",
            "platform trigger binding is removed",
        )
        self._assert_mutation_fails(
            "cpu_backend",
            cpu_rel,
            "out->conduit = SM8150_CPU_CONDUIT_SMC;",
            "out->conduit = SM8150_CPU_CONDUIT_HVC;",
            "CPU backend conduit is not SMC",
        )
        bringup_rel = "drivers/board/raphael/bringup/src/raphael_bringup.c"
        self._assert_mutation_fails(
            "bringup",
            bringup_rel,
            'status = raphael_boot_args_validate(args);\n    if (status != RAPHAEL_BRINGUP_OK) {\n        return bringup_fail(status, "bringup: boot_args invalid");\n    }',
            "status = RAPHAEL_BRINGUP_OK;",
            "boot_args validation is skipped",
        )
        self._assert_mutation_fails(
            "bringup",
            bringup_rel,
            'if (sm8150_clock_rpmh_init(&bringup_state.clock_backend) !=\n        SM8150_CLOCK_RPMH_OK) {\n        return bringup_fail(RAPHAEL_BRINGUP_ERR_CLOCK,\n                            "bringup: clock-rpmh init failed");\n    }',
            "(void)sm8150_clock_rpmh_init(&bringup_state.clock_backend);",
            "clock-rpmh init failure is swallowed",
        )
        self._assert_mutation_fails(
            "bringup",
            bringup_rel,
            "sm8150_cpu_platform_trigger_bind(&bringup_state.platform.backend);",
            "/* trigger binding removed */",
            "platform trigger binding is removed from bring-up",
        )
        self._assert_mutation_fails(
            "bringup",
            bringup_rel,
            'if (sm8150_cpu_prepare_clocks() != SM8150_CPU_OK) {\n        return bringup_fail(RAPHAEL_BRINGUP_ERR_CPUSS_CLOCK,\n                            "bringup: cpu clock prepare failed");\n    }',
            "/* cpuss clock prepare removed */",
            "CPUSS clock preparation is skipped/swallowed",
        )


if __name__ == "__main__":
    unittest.main()
