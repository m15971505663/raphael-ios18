"""Host tests for T-M1-31 early stage display and board framebuffer facts.

These tests catch:
  - board.toml [display].early_fb_* drift, missing/malformed pinned sources,
    stride/format/frame-size/reserved-size inconsistencies;
  - facts header constants drifting from board.toml;
  - duplicate/wrong stage colors, unbounded framebuffer writes, invalid
    view/stage writes touching memory, failure stripe clobbering the last
    stage color (C host test mutations);
  - missing or reordered boot-chain / XNU bring-up stage updates, missing
    failure stripe calls or missing framebuffer mapping;
  - module contract/manifest/profile wiring gaps and accidental boot-arg or
    diagnostic switch additions for the stage display.
"""
from __future__ import annotations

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
PINS_LINUX = ROOT / "pins" / "linux-reference.toml"
PINS_XNU = ROOT / "pins" / "xnu.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
EARLY_DIR = ROOT / "drivers" / "common" / "early-stage"
FACTS_HEADER = EARLY_DIR / "include" / "raphael_early_stage_facts.h"
PUBLIC_HEADER = EARLY_DIR / "include" / "raphael_early_stage.h"
EARLY_SOURCE = EARLY_DIR / "src" / "raphael_early_stage.c"
EARLY_C_TEST = EARLY_DIR / "tests" / "test_early_stage.c"
BRINGUP_DIR = ROOT / "drivers" / "board" / "raphael" / "bringup"
BRINGUP_SOURCE = BRINGUP_DIR / "src" / "raphael_bringup.c"
DEVICE_DIR = ROOT / "boot" / "device"
DEVICE_MAIN = DEVICE_DIR / "src" / "device_main.c"
DEVICE_BUILD = DEVICE_DIR / "build.py"

# Import tools/check for board validation.
import importlib.machinery  # noqa: E402
import importlib.util  # noqa: E402

_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_early_stage", str(ROOT / "tools" / "check")
)
_SPEC = importlib.util.spec_from_loader(_LOADER.name, _LOADER)
assert _SPEC is not None
check = importlib.util.module_from_spec(_SPEC)
sys.modules[_LOADER.name] = check
_LOADER.exec_module(check)

DEFINE_RE = re.compile(
    r"^#define\s+([A-Z0-9_]+)\s+(0x[0-9A-Fa-f]+|\d+)u?\s*$", re.MULTILINE
)

EXPECTED_STAGE_COLORS = {
    "RAPHAEL_EARLY_STAGE_BOOT_ENTRY": 0xFFFFFFFF,
    "RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK": 0xFF00FFFF,
    "RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK": 0xFFFFFF00,
    "RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY": 0xFF00FF00,
    "RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED": 0xFF80FF80,
    "RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS": 0xFFFF0000,
    "RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH": 0xFFFF00FF,
    "RAPHAEL_EARLY_STAGE_XNU_PLATFORM": 0xFF0080FF,
    "RAPHAEL_EARLY_STAGE_XNU_CPU": 0xFFFF0080,
    "RAPHAEL_EARLY_STAGE_XNU_READY": 0xFF808000,
    "RAPHAEL_EARLY_STAGE_FAILURE": 0xFF0000FF,
}

EXPECTED_FAILURE_COLORS = {
    "RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF": 0xFF00FF00,
    "RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE": 0xFF8060A0,
    "RAPHAEL_EARLY_FAILURE_STAGE1_RUNTIME": 0xFF008060,
    "RAPHAEL_EARLY_FAILURE_STAGE1_MENU": 0xFF800040,
    "RAPHAEL_EARLY_FAILURE_STAGE1_DARWIN": 0xFFFFA080,
    "RAPHAEL_EARLY_FAILURE_STAGE1_MAPPING": 0xFF80C0FF,
}

ENTRY_SOURCE = ROOT / "boot" / "device" / "arch" / "aarch64" / "entry.S"
DEVICE_PLAN_SOURCE = ROOT / "boot" / "device" / "src" / "device_plan.c"


def _defines(path: Path) -> dict[str, int]:
    return {
        name: int(value, 0)
        for name, value in DEFINE_RE.findall(path.read_text(encoding="utf-8"))
    }


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def validate_boot_chain_source(text: str) -> list[str]:
    """Return defects in the T-M1-31/T-M1-32 boot-chain stage sequence."""
    errors: list[str] = []
    required = (
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED);",
        "raphael_early_stage_fail(&view);",
        "raphael_early_stage_fail_reason(&view, reason);",
        "raphael_early_stage_exception(&view);",
        "raphael_early_fb_open_board(",
        "raphael_device_stage1_enter_observed_steps(",
        "device_stage1_prepared",
        "device_stage_fail_reason(",
        "RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF",
        "device_stage1_failure_reason(failed_step)",
        "raphael_device_exception_report",
    )
    for token in required:
        if token not in text:
            errors.append(f"boot chain missing {token!r}")
    if errors:
        return errors

    main_index = text.find("int64_t raphael_device_main(")
    stage1_index = text.find("void raphael_device_stage1(")
    callback_index = text.find("static void device_stage1_prepared(")
    report_index = text.find("void raphael_device_exception_report(")
    if min(main_index, stage1_index, callback_index, report_index) < 0:
        return ["boot chain entry functions not found"]
    main = text[main_index:]
    stage1 = text[stage1_index:main_index]
    callback = text[callback_index:report_index if report_index > callback_index else stage1_index]
    report = text[report_index:stage1_index if stage1_index > report_index else len(text)]

    def pos(body: str, token: str) -> int:
        return body.find(token)

    checks = [
        ("entry after dtb ignore", pos(main, "(void)dtb_phys;") < pos(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);")),
        ("entry before header validation", pos(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);") < pos(main, "raphael_device_validate_header(header, runtime_base);")),
        ("entry before runtime overflow check", pos(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);") < pos(main, "runtime_base >\n        0xffffffffffffffffull - RAPHAEL_DEVICE_IMAGE_HEADER_OFFSET")),
        ("header color after header validation", pos(main, "raphael_device_validate_header(header, runtime_base);") < pos(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);")),
        ("header color before payload validation", pos(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);") < pos(main, "raphael_stage0_prepare(payload, header->payload_size,")),
        ("payload color after payload validation", pos(main, "raphael_stage0_prepare(payload, header->payload_size,") < pos(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);")),
        ("payload color after next_entry check", pos(main, "device_stage0_context.next_entry !=") < pos(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);")),
        ("payload color before stage0 jump", pos(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);") < pos(main, "raphael_stage0_arch_jump(")),
        ("stage1 green at entry before storage lookup", pos(stage1, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);") < pos(stage1, "raphael_device_handoff_storage(device_header, &storage);")),
        ("stage1 handoff failure uses reason code", pos(stage1, "if (status != RAPHAEL_BOOT_OK) {") < pos(stage1, "device_stage_fail_reason(RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF);")),
        ("stage1 observed steps registered", pos(stage1, "raphael_device_stage1_enter_observed_steps(") < pos(stage1, "device_stage1_prepared, NULL, &failed_step);")),
        ("stage1 prepare failure maps failed step", pos(stage1, "if (status != RAPHAEL_BOOT_OK) {\n        device_stage_fail_reason(device_stage1_failure_reason(failed_step));") > 0),
        ("stage1 prepared callback writes prepared color", "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED);" in callback),
        ("stage1 prepared callback does not write ready green", "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);" not in callback),
        ("exception reporter draws exception pattern", "raphael_early_stage_exception(&view);" in report),
        ("failure band helper calls early-stage fail", "raphael_early_stage_fail(&view);" in text),
        ("failure helper called in main failures", main.count("device_stage_fail();") == 5),
        ("failure reason helper called in stage1 failures", stage1.count("device_stage_fail_reason(") == 2),
        ("no direct main stage write bypass", main.count("device_stage_write(RAPHAEL_EARLY_STAGE_") == 3 and text.count("device_stage_write(RAPHAEL_EARLY_STAGE_") == 5),
    ]
    for label, ok in checks:
        if not ok:
            errors.append(f"boot chain stage order/binding defect: {label}")
    forbidden = ("RAPHAEL_EARLY_STAGE_COUNT", "PE_parse_boot_argn", "getenv", "sysctl", "boot-arg")
    for token in forbidden:
        if token in text:
            errors.append(f"boot chain must not add a switch/boot-arg ({token})")
    return errors


def validate_entry_exception_source(text: str) -> list[str]:
    """Return defects in entry.S exception vector installation/handler."""
    errors: list[str] = []
    required = (
        "mrs x0, CurrentEL",
        "msr vbar_el1, x1",
        "msr vbar_el2, x1",
        "msr spsel, #1",
        "msr daifset, #0xf",
        ".globl raphael_device_exception_vectors",
        ".balign 2048",
        "raphael_device_exception_report",
        "wfe",
        "b .Ldevice_exc_halt",
    )
    for token in required:
        if token not in text:
            errors.append(f"entry.S missing {token!r}")
    if errors:
        return errors
    # 16 branches in the table and four distinct exception-kind handlers.
    table_start = text.index("raphael_device_exception_vectors:")
    table_end = text.index(".size raphael_device_exception_vectors")
    table = text[table_start:table_end]
    branches = re.findall(r"\bb \.Ldevice_exc_(sync|irq|fiq|serror)\b", table)
    expected = ["sync", "irq", "fiq", "serror"] * 4
    if branches != expected:
        errors.append(f"vector table entries must be 4x(sync,irq,fiq,serror): {branches}")
    for kind in ("sync", "irq", "fiq", "serror"):
        if f".Ldevice_exc_{kind}:" not in text:
            errors.append(f"missing {kind} handler label")
    # Ordering: stack/BSS setup -> vector install -> C main; VBAR_EL2 is
    # conditional on CurrentEL == 2; handlers never return.
    bss_done = text.find(".Ldevice_bss_done:")
    currentel = text.find("mrs x0, CurrentEL")
    vbar_el1 = text.find("msr vbar_el1, x1")
    vbar_el2 = text.find("msr vbar_el2, x1")
    isb = text.find("isb", vbar_el2)
    call_main = text.find("bl raphael_device_main")
    if not (bss_done >= 0 and bss_done < currentel < vbar_el1 < vbar_el2 < isb < call_main):
        errors.append("vector install must run after stack/BSS setup and before raphael_device_main")
    if "cmp x0, #2" not in text or "b.ne .Ldevice_vectors_installed" not in text:
        errors.append("VBAR_EL2 write must be conditional on CurrentEL == EL2")
    handler_start = text.find(".Ldevice_exc_sync:")
    handler = text[handler_start:] if handler_start >= 0 else ""
    if "ret" in handler:
        errors.append("exception handler must not return")
    if "bl raphael_device_exception_report" not in handler:
        errors.append("exception handler must call raphael_device_exception_report")
    if "wfe" not in handler or "b .Ldevice_exc_halt" not in handler:
        errors.append("exception handler must halt in a wfe loop")
    if handler.count("wfe") != 1:
        errors.append("exception handler must have one persistent wfe halt loop")
    if "mov sp, x1" not in handler or "__device_stack_top" not in handler:
        errors.append("exception handler must reset SP to the static stack top")
    if "msr daifset, #0xf" not in handler or "msr spsel, #1" not in handler:
        errors.append("exception handler must mask DAIF and select SP_ELx")
    return errors

def validate_bringup_source(text: str) -> list[str]:
    """Return defects in the T-M1-31 XNU bring-up stage sequence."""
    errors: list[str] = []
    required = (
        "bringup_stage_open(ops);",
        "bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS);",
        "bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH);",
        "bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_PLATFORM);",
        "bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_CPU);",
        "bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_READY);",
        "raphael_early_stage_fail(&bringup_stage_fb);",
        "ops->map_mmio(ops->ctx, (uint64_t)RAPHAEL_EARLY_FB_BASE,",
    )
    for token in required:
        if token not in text:
            errors.append(f"bringup missing {token!r}")
    if errors:
        return errors

    fail_start = text.find("static enum raphael_bringup_status bringup_fail(")
    fail_end = text.find("\n}", fail_start)
    if fail_start < 0 or fail_end < 0:
        return ["bringup_fail helper not found"]
    fail_body = text[fail_start:fail_end]
    if "bringup_stage_fail();" not in fail_body:
        errors.append("bringup failure helper must draw failure stripe")
    elif fail_body.find("bringup_stage_fail();") > fail_body.find(
        "raphael_kernel_log_emit"
    ):
        errors.append("bringup failure stripe must precede error log")

    def pos(token: str) -> int:
        return text.find(token)

    validate = pos("status = raphael_boot_args_validate(args);")
    open_fb = pos("bringup_stage_open(ops);")
    boot_show = pos("bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS);")
    gcc_map = pos("SM8150_CLOCK_GCC_BASE")
    clock_ok = pos('"bringup: clock-rpmh init ok"')
    clock_show = pos("bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH);")
    platform_ok = pos('"bringup: platform init ok"')
    platform_show = pos("bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_PLATFORM);")
    cpu_ok = pos('"bringup: cpu init ok"')
    cpu_show = pos("bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_CPU);")
    ready_log = pos('"bringup: ready"')
    ready_show = pos("bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_READY);")
    ordered = (
        ("boot_args accepted after validation", validate < open_fb < boot_show),
        ("boot_args color before clock map", boot_show < gcc_map),
        ("clock color after clock init ok", clock_ok < clock_show < platform_ok),
        ("platform color after platform init ok", platform_ok < platform_show < cpu_ok),
        ("cpu color after cpu init ok", cpu_ok < cpu_show < ready_log),
        ("ready color after ready log", ready_log < ready_show),
    )
    for label, ok in ordered:
        if not ok:
            errors.append(f"bringup stage order defect: {label}")
    stage_shows = re.findall(r"bringup_stage_show\((RAPHAEL_EARLY_STAGE_[A-Z0-9_]+)\);", text)
    expected = [
        "RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS",
        "RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH",
        "RAPHAEL_EARLY_STAGE_XNU_PLATFORM",
        "RAPHAEL_EARLY_STAGE_XNU_CPU",
        "RAPHAEL_EARLY_STAGE_XNU_READY",
    ]
    if stage_shows != expected:
        errors.append(f"bringup stage show sequence drifted: {stage_shows}")
    if (
        "PE_parse_boot_argn" in text
        or "sysctl" in text.lower()
        or "getenv" in text
    ):
        errors.append("bringup must not add a boot-arg/switch for stage display")
    return errors


class BoardFactsAndSourcesTest(unittest.TestCase):
    def test_board_early_fb_facts_and_sources(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        display = board["display"]
        expected = {
            "early_fb_base": 0x9C000000,
            "early_fb_size": 0x02400000,
            "early_fb_width": 1080,
            "early_fb_height": 2340,
            "early_fb_bpp": 32,
            "early_fb_stride": 4320,
        }
        for field, value in expected.items():
            raw = display[field]
            parsed = int(str(raw), 16) if isinstance(raw, str) else raw
            self.assertEqual(parsed, value, field)
            self.assertIn(field, display["sources"], f"missing source for {field}")
        self.assertEqual(display["early_fb_pixel_format"], "rgba8888")
        self.assertIn("early_fb_pixel_format", display["sources"])
        self.assertIn(
            "arch/arm64/boot/dts/qcom/sm8150.dtsi:687-690",
            display["sources"]["early_fb_base"],
        )
        self.assertIn(
            "arch/arm64/boot/dts/qcom/xiaomi/overlay/common/display/"
            "dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi:72-73",
            display["sources"]["early_fb_width"],
        )
        self.assertIn(
            "drivers/video/fbdev/msm/mdss_fb.c:1299",
            display["sources"]["early_fb_pixel_format"],
        )
        self.assertIn(
            "drivers/video/fbdev/msm/mdss_fb.c:2661-2678",
            display["sources"]["early_fb_bpp"],
        )
        self.assertIn(
            "drivers/video/fbdev/msm/mdss_fb.c:2710-2718",
            display["sources"]["early_fb_stride"],
        )
        stride = display["early_fb_stride"]
        self.assertEqual(stride, display["early_fb_width"] * display["early_fb_bpp"] // 8)
        frame = stride * display["early_fb_height"]
        self.assertEqual(frame, 0x9A3F80)
        self.assertLessEqual(frame, int(str(display["early_fb_size"]), 16))
        self.assertEqual(check.validate_board(ROOT), [])

    def test_pins_list_early_fb_sources(self) -> None:
        pins = tomllib.loads(PINS_LINUX.read_text(encoding="utf-8"))
        paths = pins["raphael-dts"]["paths"]
        for rel in (
            "arch/arm64/boot/dts/qcom/sm8150.dtsi",
            "drivers/video/fbdev/msm/mdss_fb.c",
            "drivers/video/fbdev/msm/mdss_mdp_splash_logo.c",
        ):
            self.assertIn(rel, paths)
        # T-M1-32 XNU arm_init entry marker requires the splash framebuffer
        # to lie inside the start.s TTBR0 V=P bootstrap window
        # [physBase, physBase+xnu_mem_size) used by the real device layout.
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        dram_base = int(board["boot"]["dram_base"], 16)
        xnu_size = int(board["memory"]["xnu_owned_size"], 16)
        fb_base = int(board["display"]["early_fb_base"], 16)
        fb_frame = board["display"]["early_fb_stride"] * board["display"]["early_fb_height"]
        self.assertGreaterEqual(fb_base, dram_base)
        self.assertLessEqual(fb_base + fb_frame, dram_base + xnu_size)
        self.assertLess(0x80080000, fb_base)
        xnu = tomllib.loads(PINS_XNU.read_text(encoding="utf-8"))["bringup"]
        self.assertIn("osfmk/arm/io_map.c:88-135", xnu["stage_display_io_map_source"])
        self.assertIn("osfmk/arm64/machine_routines.c:1788-1794",
                      xnu["stage_display_io_map_source"])
        self.assertIn("osfmk/arm/arm_init.c", xnu["stage_display_hook_phase_source"])
        for key in (
            "early_marker_arm_init_source",
            "early_marker_bootstrap_source",
            "early_marker_cache_source",
            "early_marker_boot_el_source",
        ):
            self.assertIsInstance(xnu.get(key), str, key)
            self.assertTrue(xnu[key].strip(), key)
        self.assertIn("osfmk/arm/arm_init.c:353-365", xnu["early_marker_arm_init_source"])
        self.assertIn("osfmk/arm64/start.s:560-583,585-619", xnu["early_marker_bootstrap_source"])
        self.assertIn("proc_reg.h:667-671,1614-1621", xnu["early_marker_cache_source"])
        self.assertIn("booting.rst:75-86,135-140,160-176", xnu["early_marker_boot_el_source"])

    def test_facts_header_matches_board_toml(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))["display"]
        facts = _defines(FACTS_HEADER)
        self.assertEqual(facts["RAPHAEL_EARLY_FB_BASE"], int(board["early_fb_base"], 16))
        self.assertEqual(facts["RAPHAEL_EARLY_FB_RESERVED_SIZE"], int(board["early_fb_size"], 16))
        self.assertEqual(facts["RAPHAEL_EARLY_FB_WIDTH"], board["early_fb_width"])
        self.assertEqual(facts["RAPHAEL_EARLY_FB_HEIGHT"], board["early_fb_height"])
        self.assertEqual(facts["RAPHAEL_EARLY_FB_BPP"], board["early_fb_bpp"])
        self.assertEqual(facts["RAPHAEL_EARLY_FB_STRIDE_BYTES"], board["early_fb_stride"])
        self.assertEqual(facts["RAPHAEL_EARLY_FB_FORMAT_RGBA8888"], 1)
        self.assertIn("#define RAPHAEL_EARLY_FB_FORMAT RAPHAEL_EARLY_FB_FORMAT_RGBA8888", FACTS_HEADER.read_text(encoding="utf-8"))
        self.assertEqual(
            facts["RAPHAEL_EARLY_FB_FRAME_BYTES"],
            board["early_fb_stride"] * board["early_fb_height"],
        )
        self.assertLessEqual(
            facts["RAPHAEL_EARLY_FB_FRAME_BYTES"], facts["RAPHAEL_EARLY_FB_RESERVED_SIZE"]
        )
        self.assertGreater(facts["RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS"], 0)
        self.assertLess(
            facts["RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS"],
            facts["RAPHAEL_EARLY_FB_HEIGHT"],
        )
        header = PUBLIC_HEADER.read_text(encoding="utf-8")
        self.assertIn("enum raphael_early_stage {", header)
        # Stage enum order is the single source for both callers.
        enum_block = header.split("enum raphael_early_stage {", 1)[1].split("};", 1)[0]
        enum_tokens = re.findall(r"(RAPHAEL_EARLY_STAGE_[A-Z0-9_]+)\s*=", enum_block)
        self.assertEqual(
            enum_tokens,
            [
                "RAPHAEL_EARLY_STAGE_BOOT_ENTRY",
                "RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK",
                "RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK",
                "RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY",
                "RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED",
                "RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS",
                "RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH",
                "RAPHAEL_EARLY_STAGE_XNU_PLATFORM",
                "RAPHAEL_EARLY_STAGE_XNU_CPU",
                "RAPHAEL_EARLY_STAGE_XNU_READY",
                "RAPHAEL_EARLY_STAGE_FAILURE",
                "RAPHAEL_EARLY_STAGE_COUNT",
            ],
        )

    def test_stage_colors_are_unique_and_match_documented_map(self) -> None:
        source = EARLY_SOURCE.read_text(encoding="utf-8")
        matches = dict(
            re.findall(
                r"\[(RAPHAEL_EARLY_STAGE_[A-Z0-9_]+)\]\s*=\s*(0x[0-9a-fA-F]+)u",
                source,
            )
        )
        self.assertEqual(
            {k: int(v, 16) for k, v in matches.items()},
            EXPECTED_STAGE_COLORS,
        )
        self.assertEqual(len(set(EXPECTED_STAGE_COLORS.values())),
                         len(EXPECTED_STAGE_COLORS))

    def test_failure_reason_colors_and_names(self) -> None:
        source = EARLY_SOURCE.read_text(encoding="utf-8")
        matches = dict(
            re.findall(
                r"\[(RAPHAEL_EARLY_FAILURE_[A-Z0-9_]+)\]\s*=\s*(0x[0-9a-fA-F]+)u",
                source,
            )
        )
        self.assertEqual(
            {k: int(v, 16) for k, v in matches.items()},
            EXPECTED_FAILURE_COLORS,
        )
        self.assertEqual(
            len(set(EXPECTED_FAILURE_COLORS.values())),
            len(EXPECTED_FAILURE_COLORS),
        )
        stage_colors = set(EXPECTED_STAGE_COLORS.values())
        for name, color in EXPECTED_FAILURE_COLORS.items():
            if name == "RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF":
                self.assertEqual(color, EXPECTED_STAGE_COLORS["RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY"])
            else:
                self.assertNotIn(color, stage_colors, name)
        self.assertNotIn(EXPECTED_STAGE_COLORS["RAPHAEL_EARLY_STAGE_FAILURE"],
                         EXPECTED_FAILURE_COLORS.values())
        header = PUBLIC_HEADER.read_text(encoding="utf-8")
        self.assertIn("enum raphael_early_failure_reason {", header)
        self.assertIn("raphael_early_stage_fail_reason(", header)
        self.assertIn("raphael_early_stage_exception(", header)
        self.assertIn("raphael_early_stage_mark_xnu_entry(", header)


class ModuleWiringTest(unittest.TestCase):
    def test_module_contract_and_manifest_wiring(self) -> None:
        contract = json.loads((EARLY_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertEqual(contract["name"], "early_stage")
        self.assertEqual(contract["subsystem"], "core-kernel")
        self.assertIn("src/raphael_early_stage.c", contract["sources"])
        self.assertIn("include/raphael_early_stage.h", contract["exports"])
        self.assertIn("include/raphael_early_stage_facts.h", contract["exports"])
        self.assertEqual(contract["link_check"]["symbol"], "raphael_early_stage_write")
        self.assertEqual(
            contract["link_check"]["marker"],
            "raphael-ios18-early-stage-module",
        )
        profiles = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("common/early-stage", profiles[profile])
            self.assertIn("board/raphael/bringup", profiles[profile])
        bringup = json.loads((BRINGUP_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertIn("common/early-stage", bringup["depends"])
        manifest = tomllib.loads(
            (ROOT / "kernel" / "subsystems" / "core-kernel" / "manifest.toml")
            .read_text(encoding="utf-8")
        )
        self.assertIn("common/early-stage", manifest["modules"])
        self.assertIn(
            "drivers/common/early-stage/tests/test_early_stage.c",
            manifest["host_tests"],
        )
        self.assertIn("tests/test_early_stage.py", manifest["host_tests"])
        # No new boot-arg registered for stage display.
        for entry in manifest["boot_args"]:
            self.assertNotIn("stage", str(entry).lower())
            self.assertNotIn("early", str(entry).lower())

    def test_boot_device_build_links_early_stage(self) -> None:
        text = DEVICE_BUILD.read_text(encoding="utf-8")
        self.assertIn(
            '"drivers" / "common" / "early-stage" / "src" / "raphael_early_stage.c"',
            text,
        )
        self.assertIn(
            '"drivers" / "common" / "early-stage" / "include"',
            text,
        )


class StageSequenceTest(unittest.TestCase):
    def test_boot_chain_sequence(self) -> None:
        source = DEVICE_MAIN.read_text(encoding="utf-8")
        self.assertEqual(validate_boot_chain_source(source), [])

    def test_bringup_sequence(self) -> None:
        source = BRINGUP_SOURCE.read_text(encoding="utf-8")
        self.assertEqual(validate_bringup_source(source), [])

    def test_entry_exception_source(self) -> None:
        source = ENTRY_SOURCE.read_text(encoding="utf-8")
        self.assertEqual(validate_entry_exception_source(source), [])

    def test_source_mutations_fail(self) -> None:
        boot = DEVICE_MAIN.read_text(encoding="utf-8")
        boot_mutations = (
            ("missing entry stage",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);\n", ""),
            ("header stage dropped",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);\n", ""),
            ("payload stage dropped",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);\n", ""),
            ("stage1 entry green dropped (old transient behavior)",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);\n", ""),
            ("stage1 prepared color dropped",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED);\n", ""),
            ("stage1 prepared reuses green",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED);",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);"),
            ("stage1 callback unregistered",
             "device_stage1_prepared, NULL, &failed_step);",
             "NULL, NULL, &failed_step);"),
            ("stage1 failed-step output dropped",
             "device_stage1_prepared, NULL, &failed_step);",
             "device_stage1_prepared, NULL, NULL);"),
            ("stage1 handoff failure reason dropped",
             "        device_stage_fail_reason(RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF);\n", ""),
            ("stage1 prepare failure loses step mapping",
             "        device_stage_fail_reason(device_stage1_failure_reason(failed_step));\n", ""),
            ("failure stripe helper dropped",
             "    (void)raphael_early_stage_fail(&view);\n", ""),
            ("failure reason helper dropped",
             "    (void)raphael_early_stage_fail_reason(&view, reason);\n", ""),
            ("exception reporter drops pattern",
             "    (void)raphael_early_stage_exception(&view);\n", ""),
            ("a failure return loses stripe",
             "        device_stage_fail();\n        return (int64_t)status;\n    }\n    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);",
             "        return (int64_t)status;\n    }\n    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);"),
            ("new diagnostic boot-arg switch",
             "    (void)dtb_phys;\n",
             "    (void)dtb_phys;\n    extern int PE_parse_boot_argn(const char *, void *, int);\n"),
        )
        for label, old, new in boot_mutations:
            with self.subTest(label=label):
                self.assertIn(old, boot)
                self.assertNotEqual(validate_boot_chain_source(boot.replace(old, new, 1)), [])
        # Wrong ordering: pre-fill header color before validation passes must fail.
        mutated = boot.replace(
            "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);",
            "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);\n    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);",
            1,
        )
        self.assertNotEqual(validate_boot_chain_source(mutated), [])
        # Wrong ordering: stage1 green after storage lookup must fail.
        mutated = boot.replace(
            "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);\n    status = raphael_device_handoff_storage(device_header, &storage);",
            "    status = raphael_device_handoff_storage(device_header, &storage);\n    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);",
            1,
        )
        self.assertNotEqual(validate_boot_chain_source(mutated), [])

        bringup = BRINGUP_SOURCE.read_text(encoding="utf-8")
        bringup_mutations = (
            ("boot_args stage dropped",
             "    bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS);\n", ""),
            ("clock stage dropped",
             "    bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH);\n", ""),
            ("platform stage wrong",
             "bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_PLATFORM);",
             "bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH);"),
            ("cpu stage dropped",
             "    bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_CPU);\n", ""),
            ("ready stage dropped",
             "    bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_READY);\n", ""),
            ("failure stripe call dropped",
             "    bringup_stage_fail();\n", ""),
            ("framebuffer map dropped",
             "    bringup_stage_open(ops);\n", ""),
        )
        for label, old, new in bringup_mutations:
            with self.subTest(label=label):
                self.assertIn(old, bringup)
                self.assertNotEqual(validate_bringup_source(bringup.replace(old, new, 1)), [])

    def test_entry_exception_source_mutations_fail(self) -> None:
        entry = ENTRY_SOURCE.read_text(encoding="utf-8")
        mutations = (
            ("VBAR_EL1 install removed",
             "    msr vbar_el1, x1\n", ""),
            ("VBAR_EL2 compatibility removed",
             "    msr vbar_el2, x1\n", ""),
            ("EL2 path unconditional",
             "    cmp x0, #2\n    b.ne .Ldevice_vectors_installed\n",
             ""),
            ("CurrentEL probe removed",
             "    mrs x0, CurrentEL\n    lsr x0, x0, #2\n", ""),
            ("IRQ vector misrouted to sync",
             "    b .Ldevice_exc_irq\n", "    b .Ldevice_exc_sync\n"),
            ("vector table entry removed",
             "    .balign 128\n    b .Ldevice_exc_serror\n    .balign 128\n    b .Ldevice_exc_sync\n    .balign 128\n    b .Ldevice_exc_irq\n    .balign 128\n    b .Ldevice_exc_fiq\n    .balign 128\n    b .Ldevice_exc_serror\n    .balign 128\n    b .Ldevice_exc_sync\n    .balign 128\n    b .Ldevice_exc_irq\n    .balign 128\n    b .Ldevice_exc_fiq\n    .balign 128\n    b .Ldevice_exc_serror\n    .balign 2048",
             "    .balign 2048"),
            ("exception handler returns (transient screen)",
             "    bl raphael_device_exception_report\n.Ldevice_exc_halt:\n    wfe\n    b .Ldevice_exc_halt\n",
             "    bl raphael_device_exception_report\n    ret\n"),
            ("exception handler does not halt",
             "    bl raphael_device_exception_report\n.Ldevice_exc_halt:\n    wfe\n    b .Ldevice_exc_halt\n",
             "    bl raphael_device_exception_report\n    b .Ldevice_halt\n"),
            ("exception handler skips display report",
             "    bl raphael_device_exception_report\n", ""),
            ("handler masks DAIF removed",
             "    msr daifset, #0xf\n    msr spsel, #1\n    adrp x1, __device_stack_top",
             "    msr spsel, #1\n    adrp x1, __device_stack_top"),
            ("handler reuses interrupted SP",
             "    msr spsel, #1\n    adrp x1, __device_stack_top\n    add x1, x1, :lo12:__device_stack_top\n    mov sp, x1\n",
             ""),
            ("C main called before vectors installed",
             "    isb\n    mov x0, x19\n    mov x1, x20\n    bl raphael_device_main",
             "    mov x0, x19\n    mov x1, x20\n    bl raphael_device_main\n    isb"),
        )
        for label, old, new in mutations:
            with self.subTest(label=label):
                self.assertIn(old, entry)
                self.assertNotEqual(
                    validate_entry_exception_source(entry.replace(old, new, 1)),
                    [],
                    msg=label,
                )


class EarlyStageCHostMutationTest(unittest.TestCase):
    def _run(self, mutate=None) -> subprocess.CompletedProcess:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            include = work / "include"
            include.mkdir()
            src = work / "raphael_early_stage.c"
            source_text = EARLY_SOURCE.read_text(encoding="utf-8")
            if mutate is not None:
                source_text = mutate(source_text)
            src.write_text(source_text, encoding="utf-8")
            shutil.copy2(EARLY_DIR / "include" / "raphael_early_stage.h", include)
            shutil.copy2(
                EARLY_DIR / "include" / "raphael_early_stage_facts.h", include
            )
            exe = work / "early_stage_host"
            built = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    "-fno-builtin",
                    f"-I{include}",
                    str(EARLY_C_TEST),
                    str(src),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
            )
            if built.returncode != 0:
                return built
            return subprocess.run([str(exe)], capture_output=True, text=True)

    def test_baseline_passes(self) -> None:
        result = self._run()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn("all checks passed", result.stdout)

    def test_source_mutations_fail(self) -> None:
        cases = (
            (
                "duplicate stage color",
                "[RAPHAEL_EARLY_STAGE_XNU_PLATFORM] = 0xff0080ffu",
                "[RAPHAEL_EARLY_STAGE_XNU_PLATFORM] = 0xff00ff00u",
            ),
            (
                "wrong stage color",
                "[RAPHAEL_EARLY_STAGE_BOOT_ENTRY] = 0xffffffffu",
                "[RAPHAEL_EARLY_STAGE_BOOT_ENTRY] = 0xfffffff0u",
            ),
            (
                "capacity bounds check removed",
                "if (frame_bytes > view->capacity_bytes) {\n        return RAPHAEL_EARLY_FB_ERR_BOUNDS;\n    }",
                "if (0 && frame_bytes > view->capacity_bytes) {\n        return RAPHAEL_EARLY_FB_ERR_BOUNDS;\n    }",
            ),
            (
                "failure stripe fills whole frame",
                "if (band_rows > (uint64_t)RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS) {",
                "if (0) {",
            ),
            (
                "FAILURE stage writable as full frame",
                "if ((unsigned int)stage >= (unsigned int)RAPHAEL_EARLY_STAGE_COUNT ||\n        stage == RAPHAEL_EARLY_STAGE_FAILURE) {",
                "if ((unsigned int)stage >= (unsigned int)RAPHAEL_EARLY_STAGE_COUNT) {",
            ),
            (
                "open_board short mapping accepted",
                "if (mapped_size < (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES) {\n        return RAPHAEL_EARLY_FB_ERR_BOUNDS;\n    }",
                "if (mapped_size == 0xffffffffffffffffull) {\n        return RAPHAEL_EARLY_FB_ERR_BOUNDS;\n    }",
            ),
            (
                "prepared stage uses green instead of light green",
                "[RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED] = 0xff80ff80u",
                "[RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED] = 0xff00ff00u",
            ),
            (
                "failure reason color wrong",
                "[RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE] = 0xff8060a0u",
                "[RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE] = 0xffa0a0a0u",
            ),
            (
                "failure reason omits base-color fill",
                "    raphael_fb_fill(view, raphael_failure_colors[(unsigned int)reason]);\n    raphael_fb_fill_band(view,\n                         raphael_stage_colors[RAPHAEL_EARLY_STAGE_FAILURE]);",
                "    raphael_fb_fill_band(view,\n                         raphael_stage_colors[RAPHAEL_EARLY_STAGE_FAILURE]);",
            ),
            (
                "failure reason omits red band",
                "    raphael_fb_fill(view, raphael_failure_colors[(unsigned int)reason]);\n    raphael_fb_fill_band(view,\n                         raphael_stage_colors[RAPHAEL_EARLY_STAGE_FAILURE]);",
                "    raphael_fb_fill(view, raphael_failure_colors[(unsigned int)reason]);",
            ),
            (
                "exception pattern all red (looks like normal failure)",
                "    white_color = raphael_stage_colors[RAPHAEL_EARLY_STAGE_BOOT_ENTRY];",
                "    white_color = raphael_stage_colors[RAPHAEL_EARLY_STAGE_FAILURE];",
            ),
            (
                "exception band height wrong",
                "        uint32_t color =\n            (((row / rows_per_band) & 1u) == 0u)",
                "        uint32_t color =\n            (((row / (rows_per_band + 1u)) & 1u) == 0u)",
            ),
            (
                "XNU entry marker uses wrong stage color",
                "    status = raphael_early_stage_write(view,\n                                       RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS);",
                "    status = raphael_early_stage_write(view,\n                                       RAPHAEL_EARLY_STAGE_BOOT_ENTRY);",
            ),
        )
        for label, old, new in cases:
            with self.subTest(label=label):
                self.assertIn(old, EARLY_SOURCE.read_text(encoding="utf-8"))

                def mutate(text: str, old: str = old, new: str = new) -> str:
                    return text.replace(old, new, 1)

                result = self._run(mutate)
                self.assertNotEqual(
                    result.returncode,
                    0,
                    msg=f"early_stage_host must fail when {label}\nstdout={result.stdout}",
                )
                self.assertIn("FAIL:", result.stderr)


    def test_arm64_xnu_entry_cache_clean_path(self) -> None:
        source = EARLY_SOURCE.read_text(encoding="utf-8")
        required = (
            "raphael_early_stage_write(view,\n                                       RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS);",
            "mrs %0, ctr_el0",
            "dc civac, %0",
            "dsb sy",
            "raphael_fb_clean_dcache(view);",
            "raphael_early_fb_open_board(\n            &view,\n            (volatile uint32_t *)(uintptr_t)RAPHAEL_EARLY_FB_BASE,",
        )
        for token in required:
            self.assertIn(token, source)
        # The cache clean must run after the blue write in the XNU marker.
        marker = source[source.index("raphael_early_stage_write_xnu_entry("):source.index("void raphael_early_stage_mark_xnu_entry(")]
        self.assertLess(
            marker.index("RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS"),
            marker.index("raphael_fb_clean_dcache(view);"),
        )
        for label, old, new in (
            ("cache clean call dropped",
             "    raphael_fb_clean_dcache(view);\n", ""),
            ("cache clean before write",
             "    status = raphael_early_stage_write(view,\n                                       RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS);\n    if (status != RAPHAEL_EARLY_FB_OK) {\n        return status;\n    }\n    raphael_fb_clean_dcache(view);",
             "    raphael_fb_clean_dcache(view);\n    status = raphael_early_stage_write(view,\n                                       RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS);\n    if (status != RAPHAEL_EARLY_FB_OK) {\n        return status;\n    }"),
            ("dc civac dropped",
             '__asm__ volatile("dc civac, %0" : : "r"(address) : "memory");', ""),
            ("dsb sy dropped",
             '__asm__ volatile("dsb sy" ::: "memory");', ""),
        ):
            with self.subTest(label=label):
                self.assertIn(old, source)
                mutated = source.replace(old, new, 1)
                still_ok = all(token in mutated for token in required)
                if label == "cache clean before write":
                    still_ok = marker_order_ok(mutated)
                self.assertFalse(still_ok, msg=label)
        compiler = shutil.which("clang") or shutil.which("clang-18")
        if compiler is None:
            self.skipTest("clang for aarch64-none-elf not available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            asm = work / "early_stage.s"
            cp = subprocess.run(
                [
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
                    "-mgeneral-regs-only",
                    f"-I{EARLY_DIR / 'include'}",
                    "-S",
                    str(EARLY_SOURCE),
                    "-o",
                    str(asm),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            text = asm.read_text(encoding="utf-8")
            lower = text.lower()
            for token in ("ctr_el0", "dc\tcivac", "dsb\tsy", "raphael_early_stage_mark_xnu_entry"):
                self.assertIn(token.lower(), lower)


def marker_order_ok(source: str) -> bool:
    marker = source[source.index("raphael_early_stage_write_xnu_entry("):source.index("void raphael_early_stage_mark_xnu_entry(")]
    return (
        "RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS" in marker
        and "raphael_fb_clean_dcache(view);" in marker
        and marker.index("RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS")
        < marker.index("raphael_fb_clean_dcache(view);")
    )


class BoardValidationNegativeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.data = tomllib.loads(BOARD.read_text(encoding="utf-8"))

    def test_early_fb_validation_negative_cases(self) -> None:
        import copy

        cases = (
            ("missing early_fb_source",
             lambda d: d["display"]["sources"].pop("early_fb_base"),
             "[display.sources] missing source for early_fb_base"),
            ("missing early_fb_field",
             lambda d: d["display"].pop("early_fb_stride"),
             "[display].early_fb_stride must be a non-negative integer"),
            ("misaligned base",
             lambda d: d["display"].__setitem__("early_fb_base", "0x9c000001"),
             "early_fb_base must be 4 KiB aligned"),
            ("bad format",
             lambda d: d["display"].__setitem__("early_fb_pixel_format", "rgb565"),
             "early_fb_pixel_format must be 'rgba8888'"),
            ("bad bpp",
             lambda d: d["display"].__setitem__("early_fb_bpp", 24),
             "early_fb_bpp must be 32"),
            ("stride mismatch",
             lambda d: d["display"].__setitem__("early_fb_stride", 4096),
             "early_fb_stride must equal early_fb_width * early_fb_bpp / 8"),
            ("width mismatch",
             lambda d: d["display"].__setitem__("early_fb_width", 720),
             "early_fb_width must equal resolution[0]"),
            ("frame larger than reserved",
             lambda d: d["display"].__setitem__("early_fb_size", "0x1000"),
             "early_fb_stride * early_fb_height exceeds early_fb_size"),
            ("zero size",
             lambda d: d["display"].__setitem__("early_fb_size", "0x0"),
             "early_fb_size must be > 0"),
            ("source path unpinned",
             lambda d: d["display"]["sources"].__setitem__(
                 "early_fb_base",
                 "linux:raphael-dts:arch/arm64/boot/dts/qcom/not-pinned.dtsi:1",
             ),
             "Linux path not listed in pins/linux-reference.toml"),
        )
        for label, mutate, expected in cases:
            with self.subTest(label=label):
                data = copy.deepcopy(self.data)
                mutate(data)
                errors = check.validate_board_data(data, ROOT)
                self.assertTrue(
                    any(expected in err for err in errors),
                    msg=f"{label}: {errors}",
                )


if __name__ == "__main__":
    unittest.main()
