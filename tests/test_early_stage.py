"""Host tests for T-M1-31/T-M1-33 early stage display and board framebuffer facts.

These tests catch:
  - board.toml [display].early_fb_* drift, missing/malformed pinned sources,
    stride/format/frame-size/reserved-size inconsistencies, old RGBA format
    regression (BGRX must be single-sourced with retry-6 evidence + splash pin);
  - facts header constants drifting from board.toml and fault layout constants
    drifting from the decoder;
  - duplicate/wrong logical RGB colors or BGRX words, old RGBA encoding,
    unbounded framebuffer writes, invalid view/stage writes touching memory,
    failure stripe clobbering the last stage color, missing/wrong fault page
    magic/CRC/polarity/background (C host test mutations);
  - missing or reordered boot-chain / XNU bring-up stage updates/fault-stage
    tracking, missing failure stripe/fault page calls or missing framebuffer
    mapping, missing vector slot index/EL1-EL2 bank/context capture;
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
CORE_PATCH = (
    ROOT
    / "kernel"
    / "patches"
    / "xnu-11215.81.4"
    / "core"
    / "0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch"
)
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

# Logical RGB colors (0xRRGGBB); BGRX8888 framebuffer word = 0xff000000 | RGB.
EXPECTED_STAGE_RGB = {
    "RAPHAEL_EARLY_STAGE_BOOT_ENTRY": 0xFFFFFF,
    "RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK": 0xFFFF00,
    "RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK": 0x00FFFF,
    "RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY": 0x00FF00,
    "RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED": 0x80FF80,
    "RAPHAEL_EARLY_STAGE_XNU_START_ENTRY": 0xFF0080,
    "RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS": 0x0000FF,
    "RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH": 0xFF00FF,
    "RAPHAEL_EARLY_STAGE_XNU_PLATFORM": 0xFF8000,
    "RAPHAEL_EARLY_STAGE_XNU_CPU": 0x8000FF,
    "RAPHAEL_EARLY_STAGE_XNU_READY": 0x008080,
    "RAPHAEL_EARLY_STAGE_FAILURE": 0xFF0000,
}

EXPECTED_FAILURE_RGB = {
    "RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF": 0x00FF00,
    "RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE": 0xA06080,
    "RAPHAEL_EARLY_FAILURE_STAGE1_RUNTIME": 0x608000,
    "RAPHAEL_EARLY_FAILURE_STAGE1_MENU": 0x400080,
    "RAPHAEL_EARLY_FAILURE_STAGE1_DARWIN": 0x80A0FF,
    "RAPHAEL_EARLY_FAILURE_STAGE1_MAPPING": 0xFFC080,
}

# BGRX8888 words for the key retry-6 evidence colors.
EXPECTED_STAGE_WORDS = {
    "RAPHAEL_EARLY_STAGE_BOOT_ENTRY": 0xFFFFFFFF,
    "RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK": 0xFFFFFF00,
    "RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK": 0xFF00FFFF,
    "RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY": 0xFF00FF00,
    "RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED": 0xFF80FF80,
    "RAPHAEL_EARLY_STAGE_XNU_START_ENTRY": 0xFFFF0080,
    "RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS": 0xFF0000FF,
    "RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH": 0xFFFF00FF,
    "RAPHAEL_EARLY_STAGE_XNU_PLATFORM": 0xFFFF8000,
    "RAPHAEL_EARLY_STAGE_XNU_CPU": 0xFF8000FF,
    "RAPHAEL_EARLY_STAGE_XNU_READY": 0xFF008080,
    "RAPHAEL_EARLY_STAGE_FAILURE": 0xFFFF0000,
}

EXPECTED_FAULT_CONSTANTS = {
    "RAPHAEL_EARLY_FAULT_MAGIC": 0x544C4652,
    "RAPHAEL_EARLY_FAULT_VERSION": 1,
    "RAPHAEL_EARLY_FAULT_RECORD_BYTES": 30,
    "RAPHAEL_EARLY_FAULT_GRID_COLS": 12,
    "RAPHAEL_EARLY_FAULT_GRID_ROWS": 20,
    "RAPHAEL_EARLY_FAULT_SCREEN_WIDTH": 1080,
    "RAPHAEL_EARLY_FAULT_SCREEN_HEIGHT": 2340,
    "RAPHAEL_EARLY_FAULT_GRID_X": 60,
    "RAPHAEL_EARLY_FAULT_GRID_Y": 170,
    "RAPHAEL_EARLY_FAULT_CELL_WIDTH": 80,
    "RAPHAEL_EARLY_FAULT_CELL_HEIGHT": 100,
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
    """Return defects in the T-M1-31/T-M1-32/T-M1-33 boot-chain sequence."""
    errors: list[str] = []
    required = (
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED);",
        "raphael_early_stage_fail(&view);",
        "raphael_early_stage_fail_reason(&view, reason);",
        "raphael_early_stage_fault(&view, &record);",
        "raphael_early_fb_open_board(",
        "raphael_device_stage1_enter_observed_steps(",
        "device_stage1_prepared",
        "device_stage_fail_reason(",
        "RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF",
        "device_stage1_failure_reason(failed_step)",
        "raphael_device_exception_report(",
        "volatile uint64_t raphael_device_runtime_base;",
        "volatile uint32_t device_current_stage",
        "record.vector_slot = (uint32_t)vector_slot;",
        "record.stage = (uint32_t)device_current_stage;",
        "record.el = (uint32_t)el;",
        "record.esr = (uint32_t)esr;",
        "record.spsr = (uint32_t)spsr;",
        "record.elr_offset = (uint32_t)elr_offset;",
        "record.far = far;",
        "uint64_t base = raphael_device_runtime_base;",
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
    callback = text[callback_index:stage1_index]
    report = text[report_index:stage1_index]

    def pos(body: str, token: str) -> int:
        return body.find(token)

    def before(body: str, first: str, second: str) -> bool:
        a = pos(body, first)
        b = pos(body, second)
        return a >= 0 and b >= 0 and a < b

    checks = [
        ("entry after dtb ignore", before(main, "(void)dtb_phys;", "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_BOOT_ENTRY;")),
        ("fault stage set before entry paint", before(main, "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_BOOT_ENTRY;", "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);")),
        ("entry paint before header validation", before(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);", "raphael_device_validate_header(header, runtime_base);")),
        ("header validation stage set before call", before(main, "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_HEADER_VALIDATE;", "raphael_device_validate_header(header, runtime_base);")),
        ("entry before runtime overflow check", before(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);", "runtime_base >\n        0xffffffffffffffffull - RAPHAEL_DEVICE_IMAGE_HEADER_OFFSET")),
        ("header ok stage after validation", before(main, "raphael_device_validate_header(header, runtime_base);", "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_HEADER_OK;") and before(main, "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_HEADER_OK;", "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);")),
        ("header color before payload validation", before(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);", "raphael_stage0_prepare(payload, header->payload_size,")),
        ("payload prepare stage set before prepare", before(main, "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_PAYLOAD_PREPARE;", "raphael_stage0_prepare(payload, header->payload_size,")),
        ("payload color after payload validation", before(main, "raphael_stage0_prepare(payload, header->payload_size,", "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);")),
        ("payload ok stage after next_entry check", before(main, "device_stage0_context.next_entry !=", "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_PAYLOAD_OK;") and before(main, "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_PAYLOAD_OK;", "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);")),
        ("payload color before stage0 jump", before(main, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);", "raphael_stage0_arch_jump(")),
        ("stage1 green at entry before storage lookup", before(stage1, "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);", "raphael_device_handoff_storage(device_header, &storage);")),
        ("stage1 handoff stage set before lookup", before(stage1, "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_HANDOFF;", "raphael_device_handoff_storage(device_header, &storage);")),
        ("stage1 handoff failure uses reason code", before(stage1, "if (status != RAPHAEL_BOOT_OK) {", "device_stage_fail_reason(RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF);")),
        ("stage1 prepare stage set before enter", before(stage1, "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_PREPARE;", "raphael_device_stage1_enter_observed_steps(")),
        ("stage1 observed steps registered", before(stage1, "raphael_device_stage1_enter_observed_steps(", "device_stage1_prepared, NULL, &failed_step);")),
        ("stage1 prepare failure maps failed step", pos(stage1, "if (status != RAPHAEL_BOOT_OK) {\n        device_stage_fail_reason(device_stage1_failure_reason(failed_step));") > 0),
        ("stage1 prepared stage before prepared color", before(callback, "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_PREPARED;", "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED);")),
        ("stage1 prepared callback writes prepared color", "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED);" in callback),
        ("stage1 prepared callback does not write ready green", "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);" not in callback),
        ("exception reporter draws fault page", "raphael_early_stage_fault(&view, &record);" in report and "raphael_early_stage_exception(" not in text),
        ("exception reporter computes ELR offset before encode", before(report, "raphael_device_runtime_base", "raphael_early_stage_fault(&view, &record);")),
        ("failure band helper calls early-stage fail", "raphael_early_stage_fail(&view);" in text),
        ("failure helper called in main failures", main.count("device_stage_fail();") == 5),
        ("failure reason helper called in stage1 failures", stage1.count("device_stage_fail_reason(") == 2),
        ("no direct main stage write bypass", main.count("device_stage_write(RAPHAEL_EARLY_STAGE_") == 3 and text.count("device_stage_write(RAPHAEL_EARLY_STAGE_") == 5),
    ]
    for label, ok in checks:
        if not ok:
            errors.append(f"boot chain stage order/binding defect: {label}")
    forbidden = ("RAPHAEL_EARLY_STAGE_COUNT", "PE_parse_boot_argn", "getenv", "sysctl", "boot-arg", "raphael_early_stage_exception")
    for token in forbidden:
        if token in text:
            errors.append(f"boot chain must not add a switch/boot-arg ({token})")
    return errors


def validate_entry_exception_source(text: str) -> list[str]:
    """Return defects in entry.S exception vector installation/handler."""
    errors: list[str] = []
    required = (
        "mrs x0, CurrentEL",
        "lsr x0, x0, #2",
        "msr vbar_el1, x1",
        "msr vbar_el2, x1",
        "msr spsel, #1",
        "msr daifset, #0xf",
        ".globl raphael_device_exception_vectors",
        ".type raphael_device_exception_vectors, %object",
        ".balign 2048",
        "raphael_device_exception_report",
        "wfe",
        "b .Ldevice_exc_halt",
        "raphael_device_runtime_base",
        "str x20, [x1]",
        ".macro raphael_vector_slot index",
        "mov x0, #\\index",
        "b .Ldevice_exc_common",
        "mrs x10, CurrentEL",
        "lsr x10, x10, #2",
        "cmp x10, #2",
        "b.eq .Ldevice_exc_el2",
        "mrs x1, esr_el1",
        "mrs x2, elr_el1",
        "mrs x3, far_el1",
        "mrs x4, spsr_el1",
        "mrs x1, esr_el2",
        "mrs x2, elr_el2",
        "mrs x3, far_el2",
        "mrs x4, spsr_el2",
        "mov x0, x9",
        "mov x5, x10",
        "mov sp, x5",
    )
    for token in required:
        if token not in text:
            errors.append(f"entry.S missing {token!r}")
    if errors:
        return errors
    table_start = text.index("raphael_device_exception_vectors:")
    table_end = text.index(".size raphael_device_exception_vectors")
    table = text[table_start:table_end]
    slots = [int(value) for value in re.findall(r"raphael_vector_slot\s+(\d+)", table)]
    if slots != list(range(16)):
        errors.append(f"vector table must route slots 0..15 with encoded index: {slots}")
    if ".Ldevice_exc_sync" in text or ".Ldevice_exc_serror" in text:
        errors.append("old shared-kind vector handlers must be replaced by slot-indexed entries")
    # Ordering: stack/BSS -> runtime base publish -> vector install -> C main;
    # VBAR_EL2 is conditional on CurrentEL == 2.
    bss_done = text.find(".Ldevice_bss_done:")
    runtime_base = text.find("str x20, [x1]")
    currentel = text.find("mrs x0, CurrentEL")
    vbar_el1 = text.find("msr vbar_el1, x1")
    vbar_el2 = text.find("msr vbar_el2, x1")
    isb = text.find("isb", vbar_el2)
    call_main = text.find("bl raphael_device_main")
    if not (bss_done >= 0 and bss_done < runtime_base < currentel < vbar_el1 < vbar_el2 < isb < call_main):
        errors.append("runtime base publish and vector install must run after stack/BSS and before raphael_device_main")
    if "cmp x0, #2" not in text or "b.ne .Ldevice_vectors_installed" not in text:
        errors.append("VBAR_EL2 write must be conditional on CurrentEL == EL2")
    handler_start = text.find(".Ldevice_exc_common:")
    handler = text[handler_start:] if handler_start >= 0 else ""
    if "ret" in handler:
        errors.append("exception handler must not return")
    if "bl raphael_device_exception_report" not in handler:
        errors.append("exception handler must call raphael_device_exception_report")
    if "wfe" not in handler or "b .Ldevice_exc_halt" not in handler:
        errors.append("exception handler must halt in a wfe loop")
    if handler.count("wfe") != 1:
        errors.append("exception handler must have one persistent wfe halt loop")
    if "__device_stack_top" not in handler or "mov sp, x5" not in handler:
        errors.append("exception handler must reset SP to the static stack top")
    if "msr daifset, #0xf" not in handler or "msr spsel, #1" not in handler:
        errors.append("exception handler must mask DAIF and select SP_ELx")
    order_tokens = [
        "msr daifset, #0xf",
        "mov x9, x0",
        "mrs x10, CurrentEL",
        "lsr x10, x10, #2",
        "cmp x10, #2",
        "b.eq .Ldevice_exc_el2",
        "mrs x1, esr_el1",
        "mrs x2, elr_el1",
        "mrs x3, far_el1",
        "mrs x4, spsr_el1",
        "b .Ldevice_exc_regs",
        ".Ldevice_exc_el2:",
        "mrs x1, esr_el2",
        "mrs x2, elr_el2",
        "mrs x3, far_el2",
        "mrs x4, spsr_el2",
        ".Ldevice_exc_regs:",
        "msr spsel, #1",
        "__device_stack_top",
        "mov sp, x5",
        "mov x0, x9",
        "mov x5, x10",
        "bl raphael_device_exception_report",
        ".Ldevice_exc_halt:",
        "wfe",
        "b .Ldevice_exc_halt",
    ]
    positions = [handler.find(token) for token in order_tokens]
    if any(position < 0 for position in positions) or positions != sorted(positions):
        errors.append("exception handler EL1/EL2 selection, register capture, call or halt order defect")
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
        self.assertEqual(display["early_fb_pixel_format"], "bgrx8888")
        self.assertIn("early_fb_pixel_format", display["sources"])
        self.assertEqual(
            display["sources"]["early_fb_pixel_format"],
            "evidence:2026-12-30-m1-ram-smoke",
        )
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
            "drivers/video/fbdev/msm/splash.h",
        ):
            self.assertIn(rel, paths)
        self.assertIn(
            "SPLASH_IMAGE_FORMAT MDP_BGR_888", PINS_LINUX.read_text(encoding="utf-8")
        )
        boot_pins = tomllib.loads((ROOT / "pins" / "boot.toml").read_text(encoding="utf-8"))
        self.assertIn("arm-a-profile-exception-model", boot_pins["references"])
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
        xnu_pins = tomllib.loads(PINS_XNU.read_text(encoding="utf-8"))
        xnu = xnu_pins["bringup"]
        self.assertEqual(xnu_pins["config"]["machine_config"], "RAPHAEL")
        self.assertIn("osfmk/arm/io_map.c:88-135", xnu["stage_display_io_map_source"])
        self.assertIn("osfmk/arm64/machine_routines.c:1788-1794",
                      xnu["stage_display_io_map_source"])
        self.assertIn("osfmk/arm/arm_init.c", xnu["stage_display_hook_phase_source"])
        for key in (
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
            self.assertIsInstance(xnu.get(key), str, key)
            self.assertTrue(xnu[key].strip(), key)
        self.assertIn("osfmk/arm/arm_init.c:353-365", xnu["early_marker_arm_init_source"])
        self.assertIn("osfmk/arm64/start.s:560-583,585-619", xnu["early_marker_bootstrap_source"])
        self.assertIn("proc_reg.h:667-671,1614-1621", xnu["early_marker_cache_source"])
        self.assertIn("booting.rst:75-86,135-140,160-176", xnu["early_marker_boot_el_source"])
        self.assertIn("osfmk/arm64/start.s", xnu["early_entry_stub_source"])
        self.assertNotIn("raphael_start.s", xnu["early_entry_stub_source"])
        self.assertIn("config/MASTER.arm64.raphael", xnu["early_entry_stub_source"])
        self.assertIn("osfmk/conf/files.arm64:62", xnu["early_entry_stub_source"])
        self.assertIn("makedefs/MakeInc.def:733", xnu["early_entry_stub_source"])
        self.assertIn("config/MASTER.arm64.raphael", xnu["baremetal_machine_config_source"])
        self.assertIn("RAPHAEL.h", xnu["baremetal_machine_config_source"])
        self.assertIn("generic_arm64_support.c", xnu["baremetal_support_source"])
        self.assertIn("osfmk/arm/pmap/pmap.c", xnu["baremetal_support_source"])
        self.assertIn("osfmk/arm/pmap/pmap_data.h", xnu["baremetal_support_source"])
        self.assertIn("config/Makefile", xnu["baremetal_support_source"])
        self.assertIn("config/RAPHAEL.unavailable.exports", xnu["baremetal_support_source"])
        self.assertIn("patches/README.md:68-72", xnu["early_entry_kdk_source"])
        self.assertIn("start.o", xnu["early_entry_kdk_source"])
        self.assertIn("RAPHAEL not matched", xnu["early_entry_kdk_source"])
        self.assertIn("booting.rst:75-86,160-176", xnu["early_entry_boot_state_source"])

    def test_facts_header_matches_board_toml(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))["display"]
        facts = _defines(FACTS_HEADER)
        self.assertEqual(facts["RAPHAEL_EARLY_FB_BASE"], int(board["early_fb_base"], 16))
        self.assertEqual(facts["RAPHAEL_EARLY_FB_RESERVED_SIZE"], int(board["early_fb_size"], 16))
        self.assertEqual(facts["RAPHAEL_EARLY_FB_WIDTH"], board["early_fb_width"])
        self.assertEqual(facts["RAPHAEL_EARLY_FB_HEIGHT"], board["early_fb_height"])
        self.assertEqual(facts["RAPHAEL_EARLY_FB_BPP"], board["early_fb_bpp"])
        self.assertEqual(facts["RAPHAEL_EARLY_FB_STRIDE_BYTES"], board["early_fb_stride"])
        self.assertEqual(facts["RAPHAEL_EARLY_FB_FORMAT_BGRX8888"], 2)
        facts_text = FACTS_HEADER.read_text(encoding="utf-8")
        self.assertIn("#define RAPHAEL_EARLY_FB_FORMAT RAPHAEL_EARLY_FB_FORMAT_BGRX8888", facts_text)
        self.assertNotIn("RAPHAEL_EARLY_FB_FORMAT_RGBA8888", facts_text)
        header_fault_defines = _defines(PUBLIC_HEADER)
        for key, value in EXPECTED_FAULT_CONSTANTS.items():
            self.assertEqual(header_fault_defines.get(key), value, key)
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
                "RAPHAEL_EARLY_STAGE_XNU_START_ENTRY",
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
            EXPECTED_STAGE_RGB,
        )
        self.assertEqual(len(set(EXPECTED_STAGE_RGB.values())),
                         len(EXPECTED_STAGE_RGB))
        for name, rgb in EXPECTED_STAGE_RGB.items():
            self.assertEqual(0xFF000000 | rgb, EXPECTED_STAGE_WORDS[name], name)
        # Old RGBA red word 0xff0000ff must display blue under BGRX scanout;
        # the corrected failure word is 0xffff0000 (still logically red).
        self.assertNotEqual(
            EXPECTED_STAGE_WORDS["RAPHAEL_EARLY_STAGE_FAILURE"], 0xFF0000FF
        )
        self.assertEqual(
            EXPECTED_STAGE_WORDS["RAPHAEL_EARLY_STAGE_FAILURE"], 0xFFFF0000
        )
        self.assertEqual(
            EXPECTED_STAGE_WORDS["RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS"], 0xFF0000FF
        )
        self.assertIn(
            "return 0xff000000u | (red << 16) | (green << 8) | blue;",
            source,
        )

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
            EXPECTED_FAILURE_RGB,
        )
        self.assertEqual(
            len(set(EXPECTED_FAILURE_RGB.values())),
            len(EXPECTED_FAILURE_RGB),
        )
        stage_rgb = set(EXPECTED_STAGE_RGB.values())
        for name, rgb in EXPECTED_FAILURE_RGB.items():
            if name == "RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF":
                self.assertEqual(rgb, EXPECTED_STAGE_RGB["RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY"])
            else:
                self.assertNotIn(rgb, stage_rgb, name)
        self.assertNotIn(EXPECTED_STAGE_RGB["RAPHAEL_EARLY_STAGE_FAILURE"],
                         EXPECTED_FAILURE_RGB.values())
        header = PUBLIC_HEADER.read_text(encoding="utf-8")
        self.assertIn("enum raphael_early_failure_reason {", header)
        self.assertIn("raphael_early_stage_fail_reason(", header)
        self.assertIn("raphael_early_stage_fault(", header)
        self.assertIn("raphael_early_fault_encode(", header)
        self.assertIn("raphael_early_fault_crc16(", header)
        self.assertIn("raphael_early_stage_mark_xnu_entry(", header)
        self.assertNotIn("raphael_early_stage_exception(", header)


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
            ("exception reporter drops fault page",
             "    (void)raphael_early_stage_fault(&view, &record);\n", ""),
            ("exception reporter reuses old exception pattern",
             "    (void)raphael_early_stage_fault(&view, &record);\n",
             "    (void)raphael_early_stage_exception(&view);\n"),
            ("exception reporter drops stage field",
             "    record.stage = (uint32_t)device_current_stage;\n", ""),
            ("exception reporter drops fault vector field",
             "    record.vector_slot = (uint32_t)vector_slot;\n", ""),
            ("exception reporter drops EL field",
             "    record.el = (uint32_t)el;\n", ""),
            ("exception reporter drops ESR field",
             "    record.esr = (uint32_t)esr;\n", ""),
            ("exception reporter drops SPSR field",
             "    record.spsr = (uint32_t)spsr;\n", ""),
            ("exception reporter drops ELR offset field",
             "    record.elr_offset = (uint32_t)elr_offset;\n", ""),
            ("exception reporter drops FAR field",
             "    record.far = far;\n", ""),
            ("exception reporter drops runtime base",
             "    uint64_t base = raphael_device_runtime_base;\n", ""),
            ("payload prepare stage dropped",
             "    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_PAYLOAD_PREPARE;\n", ""),
            ("header validate stage dropped",
             "    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_HEADER_VALIDATE;\n", ""),
            ("stage1 handoff stage dropped",
             "    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_HANDOFF;\n", ""),
            ("stage1 prepare stage dropped",
             "    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_PREPARE;\n", ""),
            ("stage1 prepared stage dropped",
             "    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_PREPARED;\n", ""),
            ("a failure return loses stripe",
             "        device_stage_fail();\n        return (int64_t)status;\n    }\n    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_HEADER_OK;\n    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);",
             "        return (int64_t)status;\n    }\n    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_HEADER_OK;\n    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);"),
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
            "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);\n"
            "    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_HANDOFF;\n"
            "    status = raphael_device_handoff_storage(device_header, &storage);",
            "    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_HANDOFF;\n"
            "    status = raphael_device_handoff_storage(device_header, &storage);\n"
            "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);",
            1,
        )
        self.assertNotEqual(validate_boot_chain_source(mutated), [])
        # Wrong ordering: stage1 handoff assignment after lookup must fail.
        mutated = boot.replace(
            "    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_HANDOFF;\n"
            "    status = raphael_device_handoff_storage(device_header, &storage);",
            "    status = raphael_device_handoff_storage(device_header, &storage);\n"
            "    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_HANDOFF;",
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
            ("runtime base publish removed",
             "    adrp x1, raphael_device_runtime_base\n"
             "    add x1, x1, :lo12:raphael_device_runtime_base\n"
             "    str x20, [x1]\n", ""),
            ("vector slot entry removed",
             "    raphael_vector_slot 7\n", ""),
            ("vector slot duplicate index",
             "    raphael_vector_slot 9\n", "    raphael_vector_slot 8\n"),
            ("handler EL2 branch removed",
             "    cmp x10, #2\n    b.eq .Ldevice_exc_el2\n", ""),
            ("EL2 ESR reads EL1 bank",
             "    mrs x1, esr_el2\n", "    mrs x1, esr_el1\n"),
            ("EL2 ELR reads EL1 bank",
             "    mrs x2, elr_el2\n", "    mrs x2, elr_el1\n"),
            ("EL2 FAR reads EL1 bank",
             "    mrs x3, far_el2\n", "    mrs x3, far_el1\n"),
            ("EL2 SPSR reads EL1 bank",
             "    mrs x4, spsr_el2\n", "    mrs x4, spsr_el1\n"),
            ("EL1 ESR reads EL2 bank",
             "    mrs x1, esr_el1\n", "    mrs x1, esr_el2\n"),
            ("EL1 SPSR dropped",
             "    mrs x4, spsr_el1\n", ""),
            ("handler passes wrong slot/el args",
             "    mov x0, x9\n    mov x5, x10\n", "    mov x0, x10\n    mov x5, x9\n"),
            ("exception handler returns (transient screen)",
             "    bl raphael_device_exception_report\n.Ldevice_exc_halt:\n    wfe\n    b .Ldevice_exc_halt\n",
             "    bl raphael_device_exception_report\n    ret\n"),
            ("exception handler does not halt",
             "    bl raphael_device_exception_report\n.Ldevice_exc_halt:\n    wfe\n    b .Ldevice_exc_halt\n",
             "    bl raphael_device_exception_report\n    b .Ldevice_halt\n"),
            ("exception handler skips display report",
             "    bl raphael_device_exception_report\n", ""),
            ("handler masks DAIF removed",
             "    msr daifset, #0xf\n    mov x9, x0\n",
             "    mov x9, x0\n"),
            ("handler reuses interrupted SP",
             "    msr spsel, #1\n    adrp x5, __device_stack_top\n"
             "    add x5, x5, :lo12:__device_stack_top\n    mov sp, x5\n",
             "    adrp x5, __device_stack_top\n    add x5, x5, :lo12:__device_stack_top\n"),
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
                "[RAPHAEL_EARLY_STAGE_XNU_PLATFORM] = 0xff8000u",
                "[RAPHAEL_EARLY_STAGE_XNU_PLATFORM] = 0x00ff00u",
            ),
            (
                "wrong stage color",
                "[RAPHAEL_EARLY_STAGE_BOOT_ENTRY] = 0xffffffu",
                "[RAPHAEL_EARLY_STAGE_BOOT_ENTRY] = 0xfffffeu",
            ),
            (
                "old RGBA byte order restored (BGRX regression)",
                "return 0xff000000u | (red << 16) | (green << 8) | blue;",
                "return 0xff000000u | (blue << 16) | (green << 8) | red;",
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
                "[RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED] = 0x80ff80u",
                "[RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED] = 0x00ff00u",
            ),
            (
                "failure reason color wrong",
                "[RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE] = 0xa06080u",
                "[RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE] = 0xa0a0a0u",
            ),
            (
                "failure reason omits base-color fill",
                "    raphael_fb_fill_rgb(view, raphael_failure_rgb[(unsigned int)reason]);\n    raphael_fb_fill_band_rgb(\n        view, raphael_stage_rgb[RAPHAEL_EARLY_STAGE_FAILURE]);",
                "    raphael_fb_fill_band_rgb(\n        view, raphael_stage_rgb[RAPHAEL_EARLY_STAGE_FAILURE]);",
            ),
            (
                "failure reason omits red band",
                "    raphael_fb_fill_rgb(view, raphael_failure_rgb[(unsigned int)reason]);\n    raphael_fb_fill_band_rgb(\n        view, raphael_stage_rgb[RAPHAEL_EARLY_STAGE_FAILURE]);",
                "    raphael_fb_fill_rgb(view, raphael_failure_rgb[(unsigned int)reason]);",
            ),
            (
                "fault magic wrong",
                "    raphael_store_le32(out, 0u, RAPHAEL_EARLY_FAULT_MAGIC);",
                "    raphael_store_le32(out, 0u, RAPHAEL_EARLY_FAULT_MAGIC ^ 1u);",
            ),
            (
                "fault CRC wrong",
                "    raphael_store_le16(out, 28u, (uint32_t)crc);",
                "    raphael_store_le16(out, 28u, (uint32_t)crc ^ 1u);",
            ),
            (
                "fault page cell polarity inverted",
                "            if (bit != 0u) {",
                "            if (bit == 0u) {",
            ),
            (
                "fault page cells painted white",
                "                raphael_fb_fill_rect(view, 0x000000u,",
                "                raphael_fb_fill_rect(view, 0xffffffu,",
            ),
            (
                "fault page ignores record bits",
                "                ((uint32_t)bytes[index / 8u] >> (index % 8u)) & 1u;",
                "                ((uint32_t)bytes[index / 8u] >> (index % 8u)) & 0u;",
            ),
            (
                "fault page omits white background fill",
                "    raphael_fb_fill_rgb(view, raphael_stage_rgb[RAPHAEL_EARLY_STAGE_BOOT_ENTRY]);",
                "    (void)0;",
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


def _patch_section(patch: str, path: str) -> str | None:
    header = f"diff --git a/{path} b/{path}\n"
    start = patch.find(header)
    if start < 0:
        return None
    next_diff = patch.find("\ndiff --git ", start + 1)
    end = next_diff if next_diff >= 0 else len(patch)
    return patch[start:end]


def _added_text(section: str) -> str:
    return "\n".join(
        line[1:]
        for line in section.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )


def _strip_c_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def _diff_new_text(section: str) -> str:
    """Reconstruct the post-patch text visible in one unified-diff section."""
    lines: list[str] = []
    for raw in section.splitlines():
        if raw.startswith((
            "diff --git ", "index ", "--- ", "+++ ", "new file mode ",
            "deleted file mode ", "similarity index ", "rename ", "@@ ",
        )):
            continue
        if raw.startswith("+"):
            lines.append(raw[1:])
        elif raw.startswith("-"):
            continue
        elif raw.startswith(" "):
            lines.append(raw[1:])
        elif raw.startswith("\\"):
            continue
    return "\n".join(lines)


def _added_text(section: str) -> str:
    return "\n".join(
        line[1:]
        for line in section.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )


def _removed_text(section: str) -> str:
    return "\n".join(
        line[1:]
        for line in section.splitlines()
        if line.startswith("-") and not line.startswith("---")
    )


def _entry_marker_instructions(source: str) -> list[str]:
    instrs: list[str] = []
    in_comment = False
    for raw in source.splitlines():
        line = raw.strip()
        if not line:
            continue
        if in_comment:
            if "*/" in line:
                in_comment = False
            continue
        if line.startswith("/*"):
            if "*/" not in line:
                in_comment = True
            continue
        if line.startswith(("//", "*")):
            continue
        if line.endswith(":") or line.startswith("LEXT("):
            instrs.append(line)
            continue
        parts = line.split(None, 1)
        mnemonic = parts[0]
        operands = " ".join(parts[1].split()) if len(parts) > 1 else ""
        instrs.append(f"{mnemonic} {operands}".strip())
    return instrs


EXPECTED_CORE0001_FILES = [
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
]

FORBIDDEN_RAPHAEL_DEFINES = (
    "VMAPPLE",
    "APPLEVIRTUALPLATFORM",
    "CPU_HAS_APPLE_PAC",
    "HAS_APPLE_PAC",
    "HAS_PARAVIRTUALIZED_PAC",
    "APPLE_ARM64_ARCH_FAMILY",
    "XNU_MONITOR",
    "PMAP_CS",
    "PMAP_CS_ENABLE",
    "HAS_CLUSTER",
    "HAS_IPI",
    "HAS_GIC_V3",
    "HAS_ARM_FEAT_SME",
    "HAS_ARM_FEAT_SSBS2",
    "HAS_APPLE_GENERIC_TIMER",
    "HAS_ACNTVCT",
    "KERNEL_INTEGRITY_KTRR",
    "KERNEL_INTEGRITY_CTRR",
    "PL011_UART",
    "PLATFORM_PANIC_LOG_DISABLED",
    "__ARM_COHERENT_IO__",
    "__ARM_IC_NOALIAS_ICACHE__",
    "__ARM64_PMAP_SUBPAGE_L1__",
    "__ARM_42BIT_PA_SPACE__",
    "__ARM_RANGE_TLBI__",
    "ARM_PARAMETERIZED_PMAP",
    "__ARM_MIXED_PAGE_SIZE__",
)


def validate_xnu_entry_patch(patch: str) -> list[str]:
    """Validate T-M1-35 bare-metal RAPHAEL config and open-source start.s marker."""
    errors: list[str] = []
    changed = re.findall(r"^diff --git a/(\S+) b/(\S+)$", patch, re.M)
    if changed != EXPECTED_CORE0001_FILES:
        errors.append(
            f"core/0001 changed files must be {EXPECTED_CORE0001_FILES}, got {changed}"
        )
    body = patch[patch.find("diff --git ") :] if "diff --git " in patch else ""
    for forbidden in ("raphael_start", "_raphael_start", "KERNEL_ENTRY_SYMBOL"):
        if forbidden in body:
            errors.append(f"core/0001 must not reference removed T-M1-34 entry override {forbidden!r}")

    # config/MASTER.arm64.raphael
    config_sec = _patch_section(patch, "config/MASTER.arm64.raphael")
    if config_sec is None:
        errors.append("missing config/MASTER.arm64.raphael diff in core/0001")
    else:
        if "new file mode 100644" not in config_sec:
            errors.append("config/MASTER.arm64.raphael must be a new file")
        source = _added_text(config_sec)
        kb_lines = [line for line in source.splitlines() if line.startswith("#  KERNEL_BASE =")]
        if len(kb_lines) != 1:
            errors.append(f"MASTER.arm64.raphael must define KERNEL_BASE once, got {kb_lines!r}")
        else:
            for token in ("arm64", "config_pmap_ppl", "nos_arm_asm", "nos_arm_pmap"):
                if token not in kb_lines[0]:
                    errors.append(f"MASTER.arm64.raphael KERNEL_BASE missing {token!r}")
            if "VMAPPLE" in kb_lines[0] or "APPLEVIRTUALPLATFORM" in kb_lines[0]:
                errors.append("MASTER.arm64.raphael KERNEL_BASE must not select VMAPPLE/APPLEVIRTUALPLATFORM")
        fs_lines = [line for line in source.splitlines() if line.startswith("#  FILESYS_BASE =")]
        if len(fs_lines) != 1 or "raphael_hfs" not in fs_lines[0]:
            errors.append("MASTER.arm64.raphael FILESYS_BASE must include raphael_hfs exactly once")
        cc_lines = [line for line in source.splitlines() if "CPU_COUNTERS_BASE =" in line]
        if len(cc_lines) != 1 or not re.search(r"CPU_COUNTERS_BASE\s*=\s*\[\s*\]", cc_lines[0]):
            errors.append("MASTER.arm64.raphael CPU_COUNTERS_BASE must be empty [ ] (no Apple CPMU)")
        if "config_cpu_counters" in source:
            errors.append("MASTER.arm64.raphael must not enable config_cpu_counters (Apple PMCR)")
        for token in ("VMAPPLE", "APPLEVIRTUALPLATFORM"):
            if token in source:
                errors.append(f"MASTER.arm64.raphael must not contain {token!r}")

    # config/Makefile: RAPHAEL-only export filtering (no KDK exports).
    config_mk = _patch_section(patch, "config/Makefile")
    if config_mk is None:
        errors.append("missing config/Makefile diff in core/0001")
    else:
        added = _added_text(config_mk)
        if (
            "+ifneq ($(CURRENT_MACHINE_CONFIG),RAPHAEL)\n"
            " EXPORTS_FILES += Private.Tightbeam.exports\n"
            "+endif"
        ) not in config_mk:
            errors.append(
                "config/Makefile must skip Private.Tightbeam.exports for RAPHAEL only"
            )
        for snippet in (
            "ifeq ($(CURRENT_MACHINE_CONFIG),RAPHAEL)",
            "RAPHAEL_FILTERED_EXPORTS := Private.exports Private.arm64.exports",
            "RAPHAEL_UNAVAILABLE_EXPORTS := $(SOURCE)/RAPHAEL.unavailable.exports",
            "$(GREP) -F -x -v -f $(RAPHAEL_UNAVAILABLE_EXPORTS) $< > $@",
            "define EXPORT_FILE_PATH",
            "EXPORTS_FILES_RESOLVED := $(foreach file,$(EXPORTS_FILES),$(call EXPORT_FILE_PATH,$(file)))",
            "$(OBJPATH)/all-kpi.exp: $(EXPORTS_FILES_RESOLVED)",
            "$(OBJPATH)/all-alias.exp: $(EXPORTS_FILES_RESOLVED)",
            "$(foreach file,$$(filter $(1)%,$$(EXPORTS_FILES)),$$(call EXPORT_FILE_PATH,$$(file)))",
        ):
            if snippet not in added:
                errors.append(f"config/Makefile RAPHAEL export filter missing {snippet!r}")
        if added.count("-export $(call EXPORT_FILE_PATH,$(symbolset).exports)") != 2:
            errors.append("config/Makefile check_all_exports must use filtered export paths")
    unavail = _patch_section(patch, "config/RAPHAEL.unavailable.exports")
    if unavail is None:
        errors.append("missing config/RAPHAEL.unavailable.exports diff in core/0001")
    else:
        if "new file mode 100644" not in unavail:
            errors.append("config/RAPHAEL.unavailable.exports must be a new file")
        lines = [
            line for line in _added_text(unavail).splitlines()
            if line and not line.startswith("#")
        ]
        expected_unavail = {
            "_pmap_iommu_init",
            "_pmap_iommu_iovmalloc",
            "_pmap_iommu_map",
            "_pmap_iommu_unmap",
            "_pmap_iommu_iovmfree",
            "_pmap_iommu_ioctl",
            "_pmap_iommu_alloc_contiguous_pages",
            "_nvme_ppl_get_desc",
            "_sart_get_desc",
            "_t8020dart_get_desc",
            "_t8020dart_vo_tte",
            "_t6000dart_get_desc",
            "_t6000dart_vo_tte",
            "_t8110dart_get_desc",
            "_t8110dart_max_translation_levels",
            "_t8110dart_vo_tte",
            "_t8110dart_vo_tt_index",
            "_uat_get_desc",
            "__ZN26IOUnifiedAddressTranslator10gMetaClassE",
            "__ZN26IOUnifiedAddressTranslator10superClassE",
            "__ZN26IOUnifiedAddressTranslator17getPageTableEntryEy",
            "__ZN26IOUnifiedAddressTranslator18setClientContextIDEjb",
            "__ZN26IOUnifiedAddressTranslator21removeClientContextIDEv",
            "__ZN26IOUnifiedAddressTranslator19isPageFaultExpectedEyj",
            "__ZN26IOUnifiedAddressTranslator22registerTaskForServiceEP4taskP9IOService",
            "__ZN26IOUnifiedAddressTranslator23createMappingInApertureEjP18IOMemoryDescriptorjym",
            "__ZN26IOUnifiedAddressTranslator23getTotalPageTableMemoryEv",
            "__ZN26IOUnifiedAddressTranslator3mapEP11IOMemoryMapj",
            "__ZN26IOUnifiedAddressTranslator5doMapEP18IOMemoryDescriptoryyj",
            "__ZN26IOUnifiedAddressTranslator5unmapEP11IOMemoryMap",
            "__ZN26IOUnifiedAddressTranslator7doUnmapEP18IOMemoryDescriptoryy",
            "__ZN26IOUnifiedAddressTranslator8taskDiedEv",
            "__ZN26IOUnifiedAddressTranslator12commitUnmapsEv",
            "__ZN26IOUnifiedAddressTranslator14prepareFWUnmapEyy",
            "__ZTV26IOUnifiedAddressTranslator",
            "_pmap_has_iofilter_protected_write",
            "_pmap_cs_configuration",
        }
        if len(lines) != 37 or set(lines) != expected_unavail:
            errors.append(
                "config/RAPHAEL.unavailable.exports must list exactly the 37 "
                "Apple-KDK-only Private symbols"
            )
        if any(line.startswith("_tb_") for line in lines):
            errors.append(
                "config/RAPHAEL.unavailable.exports must not list Tightbeam symbols "
                "(Private.Tightbeam.exports is omitted wholesale)"
            )

    # pexpert/pexpert/arm64/RAPHAEL.h
    rh = _patch_section(patch, "pexpert/pexpert/arm64/RAPHAEL.h")
    if rh is None:
        errors.append("missing pexpert/pexpert/arm64/RAPHAEL.h diff in core/0001")
    else:
        if "new file mode 100644" not in rh:
            errors.append("RAPHAEL.h must be a new file")
        code = _strip_c_comments(_added_text(rh))
        required = {
            "RAPHAEL": r"^\s*#\s*define\s+RAPHAEL\s+1\s*$",
            "NO_MONITOR": r"^\s*#\s*define\s+NO_MONITOR\s+1\s*$",
            "NO_ECORE": r"^\s*#\s*define\s+NO_ECORE\s+1\s*$",
            "__ARM_PAN_AVAILABLE__": r"^\s*#\s*define\s+__ARM_PAN_AVAILABLE__\s+1\s*$",
            "__ARM_16K_PG__": r"^\s*#\s*define\s+__ARM_16K_PG__\s+1\s*$",
            "ARM_ARCH_TIMER": r"^\s*#\s*define\s+ARM_ARCH_TIMER\s*$",
            "__ARM_ARCH__": r"^\s*#\s*define\s+__ARM_ARCH__\s+8\s*$",
            "__ARM_VMSA__": r"^\s*#\s*define\s+__ARM_VMSA__\s+8\s*$",
            "__ARM_VFP__": r"^\s*#\s*define\s+__ARM_VFP__\s+4\s*$",
            "__ARM_COHERENT_CACHE__": r"^\s*#\s*define\s+__ARM_COHERENT_CACHE__\s+1\s*$",
            "__ARM_DEBUG__": r"^\s*#\s*define\s+__ARM_DEBUG__\s+7\s*$",
        }
        for name, pattern in required.items():
            if not re.search(pattern, code, re.M):
                errors.append(f"RAPHAEL.h missing required definition {name}")
        for name in FORBIDDEN_RAPHAEL_DEFINES:
            if re.search(rf"^\s*#\s*define\s+{re.escape(name)}\b", code, re.M):
                errors.append(f"RAPHAEL.h must not define {name}")
        if not re.search(r"^\s*#\s*undef\s+__ARM64_PMAP_SUBPAGE_L1__\s*$", code, re.M):
            errors.append("RAPHAEL.h must undef __ARM64_PMAP_SUBPAGE_L1__ for 16K L1-root pmap")

    # pexpert/pexpert/arm64/board_config.h
    bc = _patch_section(patch, "pexpert/pexpert/arm64/board_config.h")
    if bc is None:
        errors.append("missing pexpert/pexpert/arm64/board_config.h diff in core/0001")
    else:
        added = _added_text(bc)
        for token in (
            "#ifdef ARM64_BOARD_CONFIG_RAPHAEL",
            "#include <pexpert/arm64/RAPHAEL.h>",
        ):
            if token not in added:
                errors.append(f"board_config.h RAPHAEL block missing {token!r}")
        for name, value in (
            ("MAX_L2_CLINE", "6"),
            ("MAX_CPUS", "8"),
            ("MAX_CPU_CLUSTERS", "2"),
            ("CORE_NCTRS", "2"),
        ):
            if not re.search(rf"^\s*#define\s+{name}\s+{value}\b", added, re.M):
                errors.append(f"board_config.h RAPHAEL block missing {name} {value}")
        for name in ("VMAPPLE", "APPLEVIRTUALPLATFORM", "CPU_HAS_APPLE_PAC"):
            if re.search(rf"^\s*#\s*define\s+{name}\b", _strip_c_comments(added), re.M):
                errors.append(f"board_config.h RAPHAEL block must not define {name}")

    # pexpert/pexpert/arm64/Makefile
    mk = _patch_section(patch, "pexpert/pexpert/arm64/Makefile")
    if mk is None or not re.search(r"^\+\s*RAPHAEL\.h\s*\\?$", mk, re.M):
        errors.append("pexpert/pexpert/arm64/Makefile must list RAPHAEL.h")

    # osfmk/arm64/proc_reg.h
    pr = _patch_section(patch, "osfmk/arm64/proc_reg.h")
    if pr is None:
        errors.append("missing osfmk/arm64/proc_reg.h diff in core/0001")
    else:
        added = _added_text(pr)
        if "#elif defined (RAPHAEL)" not in added:
            errors.append("proc_reg.h missing RAPHAEL cache-line branch")
        if not (
            re.search(r"#define\s+MMU_I_CLINE\s+6\b", added)
            and re.search(r"#define\s+MMU_CLINE\s+6\b", added)
        ):
            errors.append("proc_reg.h RAPHAEL branch must define MMU_I_CLINE/MMU_CLINE 6")

    # makedefs/MakeInc.def
    makeinc = _patch_section(patch, "makedefs/MakeInc.def")
    if makeinc is None:
        errors.append("missing makedefs/MakeInc.def diff in core/0001")
    else:
        added = _added_text(makeinc)
        if not re.search(
            r"^SUPPORTED_ARM64_MACHINE_CONFIGS\s*=.*\bRAPHAEL\b", added, re.M
        ):
            errors.append("MakeInc.def must add RAPHAEL to SUPPORTED_ARM64_MACHINE_CONFIGS")
        flag = re.search(r"^MACHINE_FLAGS_ARM64_RAPHAEL\s*=\s*(.+)$", added, re.M)
        if flag is None:
            errors.append("MakeInc.def missing MACHINE_FLAGS_ARM64_RAPHAEL")
        else:
            for token in (
                "-DARM64_BOARD_CONFIG_RAPHAEL",
                "-mcpu=cortex-a76",
                "-D__ARM_ARCH_8_2__=1",
                "-fno-ptrauth-calls",
                "-fno-ptrauth-returns",
                "-fno-ptrauth-intrinsics",
            ):
                if token not in flag.group(1):
                    errors.append(f"MACHINE_FLAGS_ARM64_RAPHAEL missing {token!r}")
            for bad in (
                "-march=armv8.5a",
                "sme",
                "CPU_HAS_APPLE_PAC",
                "VMAPPLE",
                "-fptrauth-",
            ):
                if bad in flag.group(1):
                    errors.append(f"MACHINE_FLAGS_ARM64_RAPHAEL must not use {bad!r}")
        if re.search(r"^.*-Wl,-e,__start.*$", makeinc, re.M):
            # The baseline __start entry must not be changed or re-added by this patch.
            if any(
                line.startswith(("+", "-")) and "-Wl,-e," in line
                for line in makeinc.splitlines()
            ):
                errors.append("MakeInc.def must keep baseline -Wl,-e,__start untouched")
        if any(
            line.startswith("+") and ("KERNEL_ENTRY_SYMBOL" in line or "_raphael_start" in line)
            for line in makeinc.splitlines()
        ):
            errors.append("MakeInc.def must not reintroduce KERNEL_ENTRY_SYMBOL/_raphael_start")

    # osfmk/conf/files.arm64
    files = _patch_section(patch, "osfmk/conf/files.arm64")
    if files is None:
        errors.append("missing osfmk/conf/files.arm64 diff in core/0001")
    else:
        added = _added_text(files)
        removed = _removed_text(files)
        if not re.search(
            r"^osfmk/arm64/generic_arm64_support\.c\s+optional nos_arm_asm\s*$",
            added,
            re.M,
        ):
            errors.append("files.arm64 must add generic_arm64_support.c optional nos_arm_asm")
        if "raphael_start.s" in files:
            errors.append("files.arm64 must not reference raphael_start.s")
        if any("amcc_rorgn_" in line and not line.startswith("#") for line in added.splitlines()):
            errors.append("files.arm64 must not re-add missing Apple amcc_rorgn_* sources")
        for missing in (
            "amcc_rorgn_ppl.c",
            "amcc_rorgn_ppl_amcc.c",
            "amcc_rorgn_ppl_ctrr3.c",
            "amcc_rorgn_common.c",
        ):
            if missing not in removed:
                errors.append(f"files.arm64 must remove missing Apple source {missing}")
        changed_files_lines = [
            line[1:]
            for line in files.splitlines()
            if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
        ]
        if any("start.s" in line for line in changed_files_lines):
            errors.append("files.arm64 must leave open-source start.s optional nos_arm_asm config_pmap_ppl unchanged")

    # osfmk/arm64/start.s entry marker
    start_sec = _patch_section(patch, "osfmk/arm64/start.s")
    if start_sec is None:
        errors.append("missing osfmk/arm64/start.s diff in core/0001")
    else:
        if "new file mode" in start_sec:
            errors.append("osfmk/arm64/start.s must be patched, not replaced")
        if "LEXT(_start)" not in start_sec or "b\tEXT(start_first_cpu)" not in start_sec:
            errors.append("start.s entry marker must be anchored at LEXT(_start) before b EXT(start_first_cpu)")
        new_text = _diff_new_text(start_sec)
        lines = new_text.splitlines()
        start_idx = next((i for i, line in enumerate(lines) if line.strip() == "LEXT(_start)"), None)
        branch_idx = next(
            (
                i
                for i in range(start_idx + 1 if start_idx is not None else 0, len(lines))
                if lines[i].strip().startswith("b") and "EXT(start_first_cpu)" in lines[i]
            ),
            None,
        )
        if start_idx is None or branch_idx is None:
            errors.append("start.s patched entry block missing _start/start_first_cpu branch")
        else:
            block = "\n".join(lines[start_idx : branch_idx + 1])
            instrs = _entry_marker_instructions(block)
            board = tomllib.loads(BOARD.read_text(encoding="utf-8"))["display"]
            fb_base = int(board["early_fb_base"], 16)
            frame_bytes = board["early_fb_stride"] * board["early_fb_height"]
            fb_end = fb_base + frame_bytes
            word = EXPECTED_STAGE_WORDS["RAPHAEL_EARLY_STAGE_XNU_START_ENTRY"]
            assert fb_base == 0x9C000000 and fb_end == 0x9C9A3F80
            expected_instrs = [
                "LEXT(_start)",
                "movz x9, #0x9c00, lsl #16",
                "movz x10, #0x9c9a, lsl #16",
                "movk x10, #0x3f80",
                "movz w11, #0xffff, lsl #16",
                "movk w11, #0x0080",
                "1:",
                "str w11, [x9], #4",
                "cmp x9, x10",
                "b.lo 1b",
                "b EXT(start_first_cpu)",
            ]
            if instrs != expected_instrs:
                errors.append(f"start.s entry marker instruction sequence mismatch: {instrs}")
            if word != 0xFFFF0080:
                errors.append("XNU_START_ENTRY BGRX word drifted from 0xffff0080")
            if fb_end != 0x9C9A3F80:
                errors.append("entry fill end address drifted from 0x9c9a3f80")
            # Marker instructions must be added lines (not pre-existing start.s).
            added_instrs = _entry_marker_instructions("\n".join(lines[start_idx:branch_idx]))
            if not set(added_instrs).issubset(set(expected_instrs[:-1])):
                errors.append("start.s entry marker has unexpected instructions")
            allowed_mnemonics = {"LEXT(_start)", "1:", "movz", "movk", "str", "cmp", "b.lo", "b"}
            allowed_regs = {"x9", "x10", "w11"}
            for instr in instrs:
                mnemonic = instr.split()[0]
                if mnemonic not in allowed_mnemonics:
                    errors.append(f"forbidden entry marker instruction: {instr}")
                    continue
                if mnemonic in {"movz", "movk"} and not re.match(
                    rf"^{mnemonic} (x9|x10|w11),? ", instr
                ):
                    errors.append(f"entry marker immediate targets wrong register: {instr}")
                regs = set(re.findall(r"\b(?:x|w)\d+\b", instr))
                if not regs.issubset(allowed_regs):
                    errors.append(f"entry marker clobbers forbidden register: {instr}")
                if any(tok in instr for tok in ("sp", "lr", "xzr")):
                    errors.append(f"entry marker touches stack/lr/xzr: {instr}")
                if any(
                    bad in instr
                    for bad in (
                        "ldr", "ldp", "ldur", "stp", "stur", "stxr", "ldxr",
                        "dc ", "ic ", "mrs", "msr", "isb", "dsb", "dmb",
                        "bl ", "blr", "ret", "br ", "wfe", "wfi", "hvc", "smc",
                        "pac", "aut",
                    )
                ):
                    errors.append(f"entry marker uses forbidden instruction: {instr}")
            code_only = _strip_c_comments(block)
            for forbidden in (
                "PE_parse_boot_argn", "getenv", "sysctl", "boot-arg", "uart",
                "delay(", "retry", "while", "for (",
            ):
                if forbidden in code_only:
                    errors.append(f"entry marker contains forbidden token {forbidden!r}")

    # Compile-gap fixes for shared headers used by bare-metal RAPHAEL.
    block = _patch_section(patch, "libkern/libkern/Block_private.h")
    if block is None:
        errors.append("missing libkern/libkern/Block_private.h diff in core/0001")
    else:
        added = _added_text(block)
        if added.count(
            "#if __has_feature(ptrauth_calls) && __has_feature(ptrauth_signed_block_descriptors)"
        ) != 2:
            errors.append(
                "Block_private.h must gate both signed-block-descriptor paths on "
                "__has_feature(ptrauth_calls) && __has_feature(ptrauth_signed_block_descriptors)"
            )
    cpu = _patch_section(patch, "pexpert/pexpert/arm64/apple_arm64_cpu.h")
    if cpu is None:
        errors.append("missing pexpert/pexpert/arm64/apple_arm64_cpu.h diff in core/0001")
    elif "+#include <pexpert/arm64/apple_arm64_regs.h>\n" not in cpu:
        errors.append("apple_arm64_cpu.h must include apple_arm64_regs.h for MPIDR_CORETYPE macros")
    pmap = _patch_section(patch, "osfmk/arm/pmap/pmap.c")
    if pmap is None:
        errors.append("missing osfmk/arm/pmap/pmap.c diff in core/0001")
    else:
        added = _added_text(pmap)
        if not re.search(
            r"^\s*static\s+void\s+pmap_phys_write_disable\s*\(\s*vm_address_t\s+va\s*\)\s*;\s*$",
            added,
            re.M,
        ):
            errors.append("pmap.c must forward-declare pmap_phys_write_disable before its use")
        if not re.search(
            r"^#if\s+PMAP_CS_PPL_MONITOR\s*\|\|\s*PMAP_CS_INCLUDE_CODE_SIGNING\s*$",
            added,
            re.M,
        ):
            errors.append(
                "pmap.c must gate PPL code-signing lockdown helpers on "
                "PMAP_CS_PPL_MONITOR || PMAP_CS_INCLUDE_CODE_SIGNING"
            )
        if not re.search(
            r"^#endif\s+/\*\s*PMAP_CS_PPL_MONITOR\s*\|\|\s*PMAP_CS_INCLUDE_CODE_SIGNING\s*\*/\s*$",
            added,
            re.M,
        ):
            errors.append("pmap.c missing closing PPL code-signing lockdown helper guard")
    pmap_data = _patch_section(patch, "osfmk/arm/pmap/pmap_data.h")
    if pmap_data is None:
        errors.append("missing osfmk/arm/pmap/pmap_data.h diff in core/0001")
    else:
        added = _added_text(pmap_data)
        if not re.search(r"^\s*static\s+inline\s+void\s*\*\s*$", added, re.M) or "ptep_get_iommu(const pt_entry_t *ptep)" not in added:
            errors.append("pmap_data.h must define ptep_get_iommu(const pt_entry_t *)")
        if "& ~PVH_FLAG_IOMMU" not in added:
            errors.append("pmap_data.h ptep_get_iommu must strip PVH_FLAG_IOMMU")

    # Compile-gap support files.
    gen = _patch_section(patch, "osfmk/arm64/generic_arm64_support.c")
    if gen is None:
        errors.append("missing osfmk/arm64/generic_arm64_support.c diff in core/0001")
    else:
        if "new file mode 100644" not in gen:
            errors.append("generic_arm64_support.c must be a new file")
        code = _strip_c_comments(_added_text(gen))
        if not re.search(r"\bvoid\s+ml_enable_monitor\s*\(\s*void\s*\)\s*\{\s*\}", code):
            errors.append("generic_arm64_support.c missing no-op ml_enable_monitor()")
        if not re.search(
            r"\bvoid\s+CleanPoC_DcacheRegion_Force_nopreempt_nohid\s*\([^)]*\)\s*\{[^}]*CleanPoC_DcacheRegion_Force\s*\(\s*va\s*,\s*length\s*\)\s*;",
            code,
            re.S,
        ):
            errors.append("generic_arm64_support.c missing CleanPoC_DcacheRegion_Force wrapper")
        for bad in ("hvc", "mrs", "msr"):
            if bad in code:
                errors.append(f"generic_arm64_support.c contains forbidden token {bad!r}")

    for path, macro in (
        ("osfmk/arm64/ppl/sart.h", "sart_bootstrap"),
        ("osfmk/arm64/ppl/uat.h", "uat_bootstrap"),
    ):
        sec = _patch_section(patch, path)
        if sec is None:
            errors.append(f"missing {path} diff in core/0001")
            continue
        if "new file mode 100644" not in sec:
            errors.append(f"{path} must be a new file")
        code = _strip_c_comments(_added_text(sec))
        if "#if defined(RAPHAEL)" not in code or "#else" not in code:
            errors.append(f"{path} must provide RAPHAEL no-op and extern declaration otherwise")
        if not re.search(
            rf"static\s+inline\s+void\s+{macro}\s*\(\s*void\s*\)\s*\{{\s*\}}", code
        ):
            errors.append(f"{path} missing RAPHAEL static inline no-op {macro}()")
        if not re.search(rf"extern\s+void\s+{macro}\s*\(\s*void\s*\)\s*;", code):
            errors.append(f"{path} missing extern {macro}() declaration for Apple/KDK configs")

    tun = _patch_section(patch, "osfmk/arm64/tunables/tunables.s")
    if tun is None:
        errors.append("missing osfmk/arm64/tunables/tunables.s diff in core/0001")
    else:
        if "new file mode 100644" not in tun:
            errors.append("tunables.s must be a new file")
        code = _strip_c_comments(_added_text(tun))
        if not re.search(r"^\.macro\s+APPLY_TUNABLES\b", code, re.M) or ".endmacro" not in code:
            errors.append("tunables.s must define empty APPLY_TUNABLES macro")
        body = []
        in_macro = False
        for line in code.splitlines():
            strip = line.strip()
            if strip.startswith(".macro "):
                in_macro = True
                continue
            if strip == ".endmacro":
                in_macro = False
                continue
            if in_macro and strip:
                body.append(strip)
        if body:
            errors.append(f"tunables.s APPLY_TUNABLES must be empty, got {body!r}")
        if "hvc" in code or "mrs" in code or "msr" in code:
            errors.append("tunables.s must not contain HVC/system-register instructions")
    return errors


def validate_kernel_workflow(text: str) -> list[str]:
    errors: list[str] = []
    if not re.search(r'^\s*MACHINE_CONFIG:\s*"RAPHAEL"\s*$', text, re.M):
        errors.append("kernel workflow must set MACHINE_CONFIG: RAPHAEL")
    if 'kernel.release.raphael' not in text:
        errors.append("kernel workflow must collect kernel.release.raphael")
    if 'kernel.release.vmapple' in text or re.search(r'MACHINE_CONFIG:\s*"VMAPPLE"', text):
        errors.append("kernel workflow must not build/collect VMAPPLE")
    if '--machine-config "$MACHINE_CONFIG"' not in text:
        errors.append("kernel workflow manifest build must pass machine config")
    return errors


def validate_link_kdk_filter(text: str) -> list[str]:
    errors: list[str] = []
    if "RAPHAEL" in text:
        errors.append("darwin-xnu-build link_kdk filter must not force-load KDK for RAPHAEL")
    if "VMAPPLE" not in text:
        errors.append("link_kdk filter fixture expected VMAPPLE in Apple-only filter")
    return errors


class XnuEntryMarkerTest(unittest.TestCase):
    def test_baremetal_entry_marker_and_build_wiring(self) -> None:
        patch = CORE_PATCH.read_text(encoding="utf-8")
        self.assertEqual(validate_xnu_entry_patch(patch), [])
        self.assertIn("diff --git a/osfmk/arm64/start.s", patch)
        pins = tomllib.loads(PINS_XNU.read_text(encoding="utf-8"))
        self.assertEqual(pins["config"]["machine_config"], "RAPHAEL")
        for key in (
            "early_entry_stub_source",
            "early_entry_kdk_source",
            "early_entry_boot_state_source",
            "baremetal_machine_config_source",
            "baremetal_support_source",
        ):
            self.assertIn(key, pins["bringup"])

    def test_kernel_workflow_selects_raphael(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "kernel.yml").read_text(encoding="utf-8")
        self.assertEqual(validate_kernel_workflow(workflow), [])
        for label, old, new in (
            ("machine config reverted to VMAPPLE", 'MACHINE_CONFIG: "RAPHAEL"', 'MACHINE_CONFIG: "VMAPPLE"'),
            ("kernel collection reverted to vmapple", "kernel.release.raphael", "kernel.release.vmapple"),
        ):
            with self.subTest(label=label):
                self.assertIn(old, workflow)
                mutated = workflow.replace(old, new, 1)
                self.assertNotEqual(validate_kernel_workflow(mutated), [])

    def test_link_kdk_filter_excludes_raphael(self) -> None:
        path = ROOT / "research" / "xnu" / "darwin-xnu-build" / "patches" / "15.0" / "link_kdk.patch"
        if not path.is_file():
            self.skipTest("gitignored research/xnu/darwin-xnu-build checkout not present")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(validate_link_kdk_filter(text), [])
        mutated = text.replace("VMAPPLE,", "VMAPPLE RAPHAEL,", 1)
        self.assertNotEqual(mutated, text)
        self.assertNotEqual(validate_link_kdk_filter(mutated), [])

    def test_baremetal_patch_mutations_fail(self) -> None:
        patch = CORE_PATCH.read_text(encoding="utf-8")
        config_sec = _patch_section(patch, "config/MASTER.arm64.raphael")
        rheader_sec = _patch_section(patch, "pexpert/pexpert/arm64/RAPHAEL.h")
        start_sec = _patch_section(patch, "osfmk/arm64/start.s")
        files_sec = _patch_section(patch, "osfmk/conf/files.arm64")
        makeinc_sec = _patch_section(patch, "makedefs/MakeInc.def")
        gen_sec = _patch_section(patch, "osfmk/arm64/generic_arm64_support.c")
        block_sec = _patch_section(patch, "libkern/libkern/Block_private.h")
        cpu_sec = _patch_section(patch, "pexpert/pexpert/arm64/apple_arm64_cpu.h")
        pmap_sec = _patch_section(patch, "osfmk/arm/pmap/pmap.c")
        pmap_data_sec = _patch_section(patch, "osfmk/arm/pmap/pmap_data.h")
        config_mk_sec = _patch_section(patch, "config/Makefile")
        unavail_sec = _patch_section(patch, "config/RAPHAEL.unavailable.exports")
        assert config_sec and rheader_sec and start_sec and files_sec and makeinc_sec and gen_sec
        assert block_sec and cpu_sec and pmap_sec and pmap_data_sec
        assert config_mk_sec and unavail_sec
        mutations = (
            ("missing MASTER.arm64.raphael", config_sec, ""),
            (
                "config drops nos_arm_asm",
                "+#  KERNEL_BASE =    [ arm64 config_pmap_ppl medium msgb_large config_requires_u32_munging config_delay_idle_sleep config_proc_udata_storage config_uexc config_darkboot ARM_EXTRAS_BASE nos_arm_asm nos_arm_pmap ]\n",
                "+#  KERNEL_BASE =    [ arm64 config_pmap_ppl medium msgb_large config_requires_u32_munging config_delay_idle_sleep config_proc_udata_storage config_uexc config_darkboot ARM_EXTRAS_BASE nos_arm_pmap ]\n",
            ),
            (
                "config drops nos_arm_pmap",
                "+#  KERNEL_BASE =    [ arm64 config_pmap_ppl medium msgb_large config_requires_u32_munging config_delay_idle_sleep config_proc_udata_storage config_uexc config_darkboot ARM_EXTRAS_BASE nos_arm_asm nos_arm_pmap ]\n",
                "+#  KERNEL_BASE =    [ arm64 config_pmap_ppl medium msgb_large config_requires_u32_munging config_delay_idle_sleep config_proc_udata_storage config_uexc config_darkboot ARM_EXTRAS_BASE nos_arm_asm ]\n",
            ),
            (
                "config drops config_pmap_ppl",
                "config_pmap_ppl medium",
                "medium",
            ),
            (
                "config drops raphael_hfs",
                " config_union_mounts config_file_leases raphael_hfs ]",
                " config_union_mounts config_file_leases ]",
            ),
            (
                "config enables Apple CPU counters",
                "+#  CPU_COUNTERS_BASE = [ ]\n",
                "+#  CPU_COUNTERS_BASE = [ config_cpu_counters config_pervasive_cpi config_pervasive_energy ]\n",
            ),
            (
                "RAPHAEL.h still defines VMAPPLE",
                "+#define RAPHAEL                          1\n",
                "+#define RAPHAEL                          1\n+#define VMAPPLE 1\n",
            ),
            (
                "RAPHAEL.h still defines APPLEVIRTUALPLATFORM",
                "+#define RAPHAEL                          1\n",
                "+#define RAPHAEL                          1\n+#define APPLEVIRTUALPLATFORM 1\n",
            ),
            (
                "RAPHAEL.h still defines CPU_HAS_APPLE_PAC",
                "+#define RAPHAEL                          1\n",
                "+#define RAPHAEL                          1\n+#define CPU_HAS_APPLE_PAC 1\n",
            ),
            (
                "RAPHAEL.h still defines HAS_PARAVIRTUALIZED_PAC",
                "+#define RAPHAEL                          1\n",
                "+#define RAPHAEL                          1\n+#define HAS_PARAVIRTUALIZED_PAC 1\n",
            ),
            (
                "RAPHAEL.h still defines HAS_APPLE_PAC",
                "+#define RAPHAEL                          1\n",
                "+#define RAPHAEL                          1\n+#define HAS_APPLE_PAC 1\n",
            ),
            (
                "RAPHAEL.h drops PAN",
                "+#define __ARM_PAN_AVAILABLE__            1\n",
                "",
            ),
            (
                "RAPHAEL.h drops 16K page config",
                "+#define __ARM_16K_PG__                   1\n",
                "",
            ),
            (
                "RAPHAEL.h enables 4K subpage L1",
                "+#define __ARM_16K_PG__                   1\n",
                "+#define __ARM_16K_PG__                   1\n+#define __ARM64_PMAP_SUBPAGE_L1__ 1\n",
            ),
            (
                "RAPHAEL.h drops 16K subpage undef",
                "+#undef  __ARM64_PMAP_SUBPAGE_L1__\n",
                "",
            ),
            (
                "RAPHAEL.h drops NO_MONITOR",
                "+#define NO_MONITOR                       1\n",
                "",
            ),
            (
                "MakeInc.def drops RAPHAEL supported config",
                "+SUPPORTED_ARM64_MACHINE_CONFIGS = T6000 T6020 T6030 T6031 T8101 T8103 T8112 T8122 T8132 VMAPPLE RAPHAEL\n",
                "+SUPPORTED_ARM64_MACHINE_CONFIGS = T6000 T6020 T6030 T6031 T8101 T8103 T8112 T8122 T8132 VMAPPLE\n",
            ),
            (
                "MakeInc.def drops RAPHAEL flags",
                "+MACHINE_FLAGS_ARM64_RAPHAEL = -DARM64_BOARD_CONFIG_RAPHAEL              -mcpu=cortex-a76 -D__ARM_ARCH_8_2__=1 -fno-ptrauth-calls -fno-ptrauth-returns -fno-ptrauth-intrinsics\n",
                "",
            ),
            (
                "MakeInc.def uses Apple march",
                "-mcpu=cortex-a76 -D__ARM_ARCH_8_2__=1",
                "-march=armv8.5a+sme2",
            ),
            (
                "MakeInc.def drops no-ptrauth-calls",
                "-fno-ptrauth-calls",
                "",
            ),
            (
                "MakeInc.def drops no-ptrauth-returns",
                "-fno-ptrauth-returns",
                "",
            ),
            (
                "MakeInc.def drops no-ptrauth-intrinsics",
                "-fno-ptrauth-intrinsics",
                "",
            ),
            (
                "MakeInc.def re-enables ptrauth calls",
                "-fno-ptrauth-calls",
                "-fptrauth-calls",
            ),
            (
                "MakeInc.def reintroduces KERNEL_ENTRY_SYMBOL",
                "+# required by the external modules (zero PAC instructions in generated code).\n",
                "+# required by the external modules (zero PAC instructions in generated code).\n+KERNEL_ENTRY_SYMBOL = _raphael_start\n",
            ),
            (
                "files.arm64 drops generic support",
                "+osfmk/arm64/generic_arm64_support.c\toptional nos_arm_asm\n",
                "",
            ),
            (
                "files.arm64 re-adds missing amcc source",
                "+osfmk/arm64/generic_arm64_support.c\toptional nos_arm_asm\n",
                "+osfmk/arm64/generic_arm64_support.c\toptional nos_arm_asm\n+osfmk/arm64/amcc_rorgn_common.c optional nos_arm_asm\n",
            ),
            (
                "files.arm64 re-adds raphael_start.s",
                "+osfmk/arm64/generic_arm64_support.c\toptional nos_arm_asm\n",
                "+osfmk/arm64/raphael_start.s\tstandard\n+osfmk/arm64/generic_arm64_support.c\toptional nos_arm_asm\n",
            ),
            (
                "generic support drops ml_enable_monitor",
                "+void\n+ml_enable_monitor(void)\n+{\n+}\n",
                "",
            ),
            (
                "Block_private.h drops ptrauth_calls guard on signed block descriptors",
                "+#if __has_feature(ptrauth_calls) && __has_feature(ptrauth_signed_block_descriptors)\n",
                "+#if __has_feature(ptrauth_signed_block_descriptors)\n",
            ),
            (
                "apple_arm64_cpu.h drops apple_arm64_regs.h include",
                "+#include <pexpert/arm64/apple_arm64_regs.h>\n",
                "",
            ),
            (
                "pmap.c drops pmap_phys_write_disable forward declaration",
                "+static void pmap_phys_write_disable(vm_address_t va);\n",
                "",
            ),
            (
                "pmap.c drops PPL code-signing lockdown helper guard",
                "+#if PMAP_CS_PPL_MONITOR || PMAP_CS_INCLUDE_CODE_SIGNING\n",
                "",
            ),
            (
                "pmap.c disables PPL code-signing lockdown helper guard",
                "+#if PMAP_CS_PPL_MONITOR || PMAP_CS_INCLUDE_CODE_SIGNING\n",
                "+#if 0\n",
            ),
            (
                "pmap.c drops PPL code-signing lockdown helper guard endif",
                "+#endif /* PMAP_CS_PPL_MONITOR || PMAP_CS_INCLUDE_CODE_SIGNING */\n",
                "",
            ),
            (
                "pmap_data.h drops ptep_get_iommu helper",
                "+ptep_get_iommu(const pt_entry_t *ptep)\n",
                "",
            ),
            (
                "pmap_data.h ptep_get_iommu drops PVH_FLAG_IOMMU mask",
                "+\treturn (void *)((vm_offset_t)ptep & ~PVH_FLAG_IOMMU);\n",
                "+\treturn (void *)ptep;\n",
            ),
            (
                "config/Makefile drops RAPHAEL tightbeam exclusion",
                "+ifneq ($(CURRENT_MACHINE_CONFIG),RAPHAEL)\n",
                "",
            ),
            (
                "config/Makefile drops RAPHAEL export filter conditional",
                "+ifeq ($(CURRENT_MACHINE_CONFIG),RAPHAEL)\n",
                "+ifeq ($(CURRENT_MACHINE_CONFIG),VMAPPLE)\n",
            ),
            (
                "config/Makefile drops RAPHAEL filtered export mapping",
                "+RAPHAEL_FILTERED_EXPORTS := Private.exports Private.arm64.exports\n",
                "",
            ),
            (
                "config/Makefile drops filtered all-kpi dependency",
                "+$(OBJPATH)/all-kpi.exp: $(EXPORTS_FILES_RESOLVED)\n",
                "+$(OBJPATH)/all-kpi.exp: $(EXPORTS_FILES)\n",
            ),
            (
                "RAPHAEL.unavailable.exports drops pmap IOMMU symbol",
                "+_pmap_iommu_init\n",
                "",
            ),
            (
                "RAPHAEL.unavailable.exports includes Tightbeam symbol",
                "+# wholesale for RAPHAEL.\n",
                "+# wholesale for RAPHAEL.\n+_tb_message_decode_bool\n",
            ),
            (
                "wrong marker color immediate",
                "+\tmovk\tw11, #0x0080\n",
                "+\tmovk\tw11, #0x00ff\n",
            ),
            (
                "wrong marker fill base",
                "+\tmovz\tx9, #0x9c00, lsl #16\n",
                "+\tmovz\tx9, #0x9c01, lsl #16\n",
            ),
            (
                "wrong marker fill end",
                "+\tmovk\tx10, #0x3f80\n",
                "+\tmovk\tx10, #0x3f00\n",
            ),
            (
                "marker branch target changed",
                " \tb\tEXT(start_first_cpu)\n",
                "+\tb\t_raphael_start\n",
            ),
            (
                "marker loop order reversed",
                "+\tstr\tw11, [x9], #4\n+\tcmp\tx9, x10\n+\tb.lo\t1b\n",
                "+\tb.lo\t1b\n+\tstr\tw11, [x9], #4\n+\tcmp\tx9, x10\n",
            ),
            (
                "marker clobbers x0 boot_args",
                "+\tmovz\tx9, #0x9c00, lsl #16\n",
                "+\tmov\tx0, xzr\n+\tmovz\tx9, #0x9c00, lsl #16\n",
            ),
            (
                "marker uses stack",
                "+\tstr\tw11, [x9], #4\n",
                "+\tstp\tx29, x30, [sp, #-16]!\n+\tstr\tw11, [x9], #4\n",
            ),
            (
                "marker uses memory load",
                "+\tstr\tw11, [x9], #4\n",
                "+\tldr\tw11, [x9], #4\n",
            ),
            (
                "marker adds cache maintenance",
                " \tb\tEXT(start_first_cpu)\n",
                "+\tdc\tcivac, x9\n+\tdsb\tsy\n \tb\tEXT(start_first_cpu)\n",
            ),
            (
                "marker adds HVC",
                "+\tmovz\tx9, #0x9c00, lsl #16\n",
                "+\thvc\t#0\n+\tmovz\tx9, #0x9c00, lsl #16\n",
            ),
            (
                "marker adds PAC instruction",
                "+\tmovz\tx9, #0x9c00, lsl #16\n",
                "+\tpaciasp\n+\tmovz\tx9, #0x9c00, lsl #16\n",
            ),
            (
                "marker adds boot-arg call",
                "+\tmovz\tx9, #0x9c00, lsl #16\n",
                "+\tbl\tPE_parse_boot_argn\n+\tmovz\tx9, #0x9c00, lsl #16\n",
            ),
            (
                "marker moved after start_first_cpu branch",
                " LEXT(_start)\n+\t/*\n",
                " LEXT(_start)\n+\tb\tEXT(start_first_cpu)\n+\t/*\n",
            ),
        )
        body_offset = patch.find("diff --git ")
        patch_header, patch_body = patch[:body_offset], patch[body_offset:]
        for label, old, new in mutations:
            with self.subTest(label=label):
                self.assertIn(old, patch_body, msg=label)
                mutated = patch_header + patch_body.replace(old, new, 1)
                self.assertNotEqual(validate_xnu_entry_patch(mutated), [], msg=label)

    def test_entry_marker_assembles_to_expected_instructions(self) -> None:
        compiler = shutil.which("clang") or shutil.which("clang-18")
        if compiler is None:
            self.skipTest("clang for aarch64-none-elf not available")
        patch = CORE_PATCH.read_text(encoding="utf-8")
        section = _patch_section(patch, "osfmk/arm64/start.s")
        assert section is not None
        block_lines = _added_text(section).splitlines()
        instr_lines = [
            line for line in block_lines
            if line.strip()
            and not line.strip().startswith(("/*", "*", "//"))
            and not line.strip().endswith("*/")
        ]
        # Drop the comment tail and keep only assembly instructions/labels.
        asm_lines: list[str] = []
        for line in instr_lines:
            strip = line.strip()
            if strip.startswith(("raphael-ios18", "Open-source", "machine config", "are still", "4-byte", "framebuffer", "early_fb", "without", "(logical", "Only scratch", "x12-x30", "boot-arg", "*/")):
                continue
            asm_lines.append(line)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            src = work / "entry_marker.s"
            src.write_text(
                ".text\n.align 3\n.globl _start\n_start:\n"
                + "\n".join(asm_lines)
                + "\n\tb _start_first_cpu\n"
                + ".globl _start_first_cpu\n_start_first_cpu:\n\tret\n",
                encoding="utf-8",
            )
            obj = work / "entry_marker.o"
            cp = subprocess.run(
                [compiler, "--target=aarch64-none-elf", "-c", str(src), "-o", str(obj)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            self.assertGreater(obj.stat().st_size, 0)
            expected = work / "expected.s"
            expected.write_text(
                ".text\n.align 3\n.globl _start\n_start:\n"
                "movz x9, #0x9c00, lsl #16\n"
                "movz x10, #0x9c9a, lsl #16\n"
                "movk x10, #0x3f80\n"
                "movz w11, #0xffff, lsl #16\n"
                "movk w11, #0x0080\n"
                "1: str w11, [x9], #4\n"
                "cmp x9, x10\n"
                "b.lo 1b\n"
                "b _start_first_cpu\n"
                ".globl _start_first_cpu\n_start_first_cpu:\n\tret\n",
                encoding="utf-8",
            )
            expected_obj = work / "expected.o"
            cp = subprocess.run(
                [compiler, "--target=aarch64-none-elf", "-c", str(expected), "-o", str(expected_obj)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            objcopy = shutil.which("llvm-objcopy") or shutil.which("llvm-objcopy-18")
            if objcopy is not None:
                a = work / "a.bin"
                b = work / "b.bin"
                for src_obj, out in ((obj, a), (expected_obj, b)):
                    subprocess.run(
                        [objcopy, "-O", "binary", "--only-section=.text", str(src_obj), str(out)],
                        check=True,
                        capture_output=True,
                    )
                self.assertEqual(a.read_bytes(), b.read_bytes())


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
             "early_fb_pixel_format must be 'bgrx8888'"),
            ("old rgba format rejected",
             lambda d: d["display"].__setitem__("early_fb_pixel_format", "rgba8888"),
             "early_fb_pixel_format must be 'bgrx8888'"),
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
