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
    "RAPHAEL_EARLY_STAGE_XNU_START_MAP": 0x80FF00,
    "RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON": 0x0080FF,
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
    "RAPHAEL_EARLY_STAGE_XNU_START_MAP": 0xFF80FF00,
    "RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON": 0xFF0080FF,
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
CORE_PATCH = (
    ROOT
    / "kernel"
    / "patches"
    / "xnu-11215.81.4"
    / "core"
    / "0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch"
)

START_MARKER_MACROS = (
    "RAPHAEL_EARLY_STAGE_FILL_PHYS",
    "RAPHAEL_EARLY_STAGE_FILL_CACHED",
)
START_MARKER_EQU_KEYS = (
    "RAPHAEL_EARLY_FB_BASE",
    "RAPHAEL_EARLY_FB_END",
    "RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD",
    "RAPHAEL_EARLY_STAGE_XNU_START_MAP_WORD",
    "RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON_WORD",
)
START_MARKER_CALLS = (
    "RAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD",
    "RAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_MAP_WORD",
    "RAPHAEL_EARLY_STAGE_FILL_CACHED RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON_WORD",
)


def _start_s_diff_section(patch: str) -> str:
    marker = "diff --git a/osfmk/arm64/start.s b/osfmk/arm64/start.s\n"
    start = patch.find(marker)
    if start < 0:
        return ""
    next_diff = patch.find("\ndiff --git ", start + 1)
    return patch[start : next_diff if next_diff >= 0 else len(patch)]


def _start_s_added_lines(patch: str) -> list[str]:
    section = _start_s_diff_section(patch)
    return [
        line[1:]
        for line in section.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]


def _start_s_macro_lines(patch: str, macro: str) -> list[str]:
    added = _start_s_added_lines(patch)
    header = f".macro {macro} word"
    starts = [i for i, line in enumerate(added) if line.strip() == header]
    if len(starts) != 1:
        return []
    start = starts[0]
    for i in range(start, len(added)):
        if added[i].strip() == ".endm":
            return added[start : i + 1]
    return []


def extract_start_marker_asm(patch: str) -> str:
    """Extract .equ + fill macros from the start.s patch for assembly tests."""
    added = _start_s_added_lines(patch)
    lines: list[str] = []
    for line in added:
        stripped = line.strip()
        if stripped.startswith(".equ RAPHAEL_"):
            lines.append(line)
    for macro in START_MARKER_MACROS:
        block = _start_s_macro_lines(patch, macro)
        if block:
            lines.extend(block)
    return "\n".join(lines) + "\n"


def validate_start_marker_patch(patch: str) -> list[str]:
    """Validate T-M1-34 earliest XNU start.s stage markers and safety."""
    errors: list[str] = []
    section = _start_s_diff_section(patch)
    if not section:
        return ["missing osfmk/arm64/start.s diff in core/0001 patch"]
    added = _start_s_added_lines(patch)
    if not added:
        return ["start.s diff has no added lines"]

    # Reconstruct the hunk transaction body (context + added) for ordering.
    body_lines: list[str] = []
    for raw in section.splitlines():
        if raw.startswith(("diff --git", "index ", "--- ", "+++ ", "@@", "\\")):
            continue
        if raw.startswith(("+", " ")):
            body_lines.append(raw[1:])
        elif raw.startswith("-"):
            body_lines.append("\x00DELETED:" + raw[1:])
    body = "\n".join(body_lines)

    board = tomllib.loads(BOARD.read_text(encoding="utf-8"))["display"]
    fb_base = int(board["early_fb_base"], 16)
    fb_end = fb_base + board["early_fb_stride"] * board["early_fb_height"]
    expected_equ = {
        "RAPHAEL_EARLY_FB_BASE": fb_base,
        "RAPHAEL_EARLY_FB_END": fb_end,
        "RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD": EXPECTED_STAGE_WORDS[
            "RAPHAEL_EARLY_STAGE_XNU_START_ENTRY"
        ],
        "RAPHAEL_EARLY_STAGE_XNU_START_MAP_WORD": EXPECTED_STAGE_WORDS[
            "RAPHAEL_EARLY_STAGE_XNU_START_MAP"
        ],
        "RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON_WORD": EXPECTED_STAGE_WORDS[
            "RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON"
        ],
    }
    equ: dict[str, int] = {}
    equ_re = re.compile(r"^\.equ\s+(RAPHAEL_[A-Z0-9_]+),\s*(0x[0-9a-fA-F]+)\s*$")
    for line in added:
        match = equ_re.fullmatch(line.strip())
        if match:
            equ[match.group(1)] = int(match.group(2), 16)
    if set(equ) != set(START_MARKER_EQU_KEYS):
        errors.append(
            f"start.s marker .equ set drifted: {sorted(equ)} != {list(START_MARKER_EQU_KEYS)}"
        )
    for key, value in expected_equ.items():
        if equ.get(key) != value:
            errors.append(
                f"start.s .equ {key} must be 0x{value:08x}, got "
                f"{equ.get(key) if key in equ else None}"
            )

    normalized_required = {
        "RAPHAEL_EARLY_STAGE_FILL_PHYS": [
            "movz x9, #((RAPHAEL_EARLY_FB_BASE) >> 16), lsl #16",
            "movz x10, #((RAPHAEL_EARLY_FB_END) >> 16), lsl #16",
            "movk x10, #((RAPHAEL_EARLY_FB_END) & 0xffff)",
            r"movz w11, #(((\word) >> 16) & 0xffff), lsl #16",
            r"movk w11, #((\word) & 0xffff)",
            "1:",
            "str w11, [x9], #4",
            "cmp x9, x10",
            "b.lo 1b",
        ],
        "RAPHAEL_EARLY_STAGE_FILL_CACHED": [
            "movz x9, #((RAPHAEL_EARLY_FB_BASE) >> 16), lsl #16",
            "movz x10, #((RAPHAEL_EARLY_FB_END) >> 16), lsl #16",
            "movk x10, #((RAPHAEL_EARLY_FB_END) & 0xffff)",
            r"movz w11, #(((\word) >> 16) & 0xffff), lsl #16",
            r"movk w11, #((\word) & 0xffff)",
            "1:",
            "str w11, [x9], #4",
            "cmp x9, x10",
            "b.lo 1b",
            "mrs x12, ctr_el0",
            "ubfx x12, x12, #16, #4",
            "mov x9, #4",
            "lsl x12, x9, x12",
            "movz x9, #((RAPHAEL_EARLY_FB_BASE) >> 16), lsl #16",
            "sub x10, x12, #1",
            "bic x9, x9, x10",
            "movz x10, #((RAPHAEL_EARLY_FB_END) >> 16), lsl #16",
            "movk x10, #((RAPHAEL_EARLY_FB_END) & 0xffff)",
            "2:",
            "dc civac, x9",
            "add x9, x9, x12",
            "cmp x9, x10",
            "b.lo 2b",
            "dsb sy",
            "isb",
        ],
    }
    allowed_mnemonics = {
        ".macro", ".endm", ".equ",
        "movz", "movk", "str", "cmp", "b.lo", "mrs", "ubfx", "mov", "lsl",
        "sub", "bic", "add", "dc", "dsb", "isb",
    }
    allowed_regs = {"x9", "x10", "x11", "w11", "x12"}
    register_re = re.compile(r"\b(x(?:[0-9]|[12][0-9]|30)|w(?:[0-9]|[12][0-9]|30)|sp|lr)\b")
    for macro in START_MARKER_MACROS:
        block = _start_s_macro_lines(patch, macro)
        if not block:
            errors.append(f"missing start.s macro {macro} word..endm")
            continue
        norm = [" ".join(line.split()) for line in block]
        required = normalized_required[macro]
        cursor = 0
        for token in required:
            try:
                cursor = norm.index(token, cursor) + 1
            except ValueError:
                errors.append(f"{macro} missing/out-of-order instruction {token!r}")
                break
        for line in norm:
            if not line or line.startswith(("1:", "2:")):
                continue
            mnemonic = line.split()[0]
            if mnemonic not in allowed_mnemonics:
                errors.append(f"{macro} uses forbidden mnemonic {mnemonic!r}: {line}")
            if mnemonic == ".macro":
                continue
            for reg in register_re.findall(line):
                if reg not in allowed_regs:
                    errors.append(
                        f"{macro} clobbers non-scratch register {reg}: {line}"
                    )
            if line == "mrs x12, ctr_el0":
                continue
            if mnemonic == "mrs":
                errors.append(f"{macro} has unexpected mrs: {line}")
            if "[" in line and line != "str w11, [x9], #4":
                errors.append(f"{macro} has unexpected memory access: {line}")
            if mnemonic == "str" and line != "str w11, [x9], #4":
                errors.append(f"{macro} store must be aligned word loop: {line}")
        if macro == "RAPHAEL_EARLY_STAGE_FILL_PHYS":
            if any(line.startswith(("mrs ", "dc ", "dsb", "isb")) for line in norm):
                errors.append("MMU-off PHYS marker must not issue cache maintenance")
        if macro == "RAPHAEL_EARLY_STAGE_FILL_CACHED":
            for token in ("dc civac, x9", "dsb sy", "isb", "mrs x12, ctr_el0"):
                if token not in norm:
                    errors.append(f"CACHED marker missing {token!r}")

    # The start_first_cpu entry marker must run after DAIF masking, before
    # moving boot_args x0 to x20 and before replacing the boot-chain VBAR.
    entry_call, map_call, mmu_call = START_MARKER_CALLS
    stripped_added = [line.strip() for line in added]
    for call in START_MARKER_CALLS:
        count = stripped_added.count(call)
        if count != 1:
            errors.append(f"start.s marker call {call!r} must appear once, got {count}")
    extra_calls = [
        line
        for line in stripped_added
        if "RAPHAEL_EARLY_STAGE_FILL_" in line
        and line not in START_MARKER_CALLS
        and not line.startswith(".macro ")
    ]
    if extra_calls:
        errors.append(f"unexpected marker invocations: {extra_calls}")

    daif = body.find("msr\t\tDAIFSet, #(DAIFSC_ALL)")
    entry = body.find(entry_call)
    mov_x20 = body.find("mov\t\tx20, x0")
    if (
        min(daif, entry, mov_x20) < 0
        or "LEXT(start_first_cpu)" not in section
        or any("MSR_VBAR_EL1_X0" in line for line in added)
    ):
        errors.append(
            "entry marker anchors (LEXT(start_first_cpu)/DAIFSet/mov x20) missing"
        )
    elif not (daif < entry < mov_x20):
        errors.append(
            "XNU_START_ENTRY marker must be after DAIFSet and preserve x0 "
            "before mov x20,x0 (prior to the subsequent VBAR_EL1 rewrite)"
        )

    # The map marker must follow the bootstrap mapping dsb ish and precede b common_start.
    map_idx = body.find(map_call)
    dsb_before = body.rfind("dsb\t\tish", 0, map_idx) if map_idx >= 0 else -1
    common_after = body.find("b\t\tcommon_start", map_idx) if map_idx >= 0 else -1
    if map_idx < 0 or dsb_before < 0 or common_after < 0 or not (
        dsb_before < map_idx < common_after
    ):
        errors.append(
            "XNU_START_MAP marker must follow bootstrap dsb ish and precede b common_start"
        )

    # The MMU-on marker must follow SCTLR enable + isb, be guarded by x21==0,
    # use the cached/cleaning macro, and keep the SCTLR readback order.
    mmu_idx = body.find(mmu_call)
    sctlr = body.find("MSR_SCTLR_EL1_X0")
    isb = body.find("isb\t\tsy", sctlr if sctlr >= 0 else 0)
    guard = body.find("cbnz\tx21, Lraphael_skip_start_marker")
    skip_label = body.find("Lraphael_skip_start_marker:", guard if guard >= 0 else 0)
    vmapple = body.find("#if !VMAPPLE", skip_label if skip_label >= 0 else 0)
    if min(mmu_idx, sctlr, isb, guard, skip_label, vmapple) < 0:
        errors.append(
            "MMU-on marker anchors (MSR_SCTLR_EL1_X0/isb/cbnz x21/skip label) missing"
        )
    elif not (sctlr < isb < guard < mmu_idx < skip_label < vmapple):
        errors.append(
            "XNU_START_MMU_ON marker must follow SCTLR+isb, be guarded by "
            "cbnz x21 (warm secondary CPUs skip), and use the cached macro"
        )

    # Added code lines (outside comments/macros) must not add switches or sysreg writes.
    in_macro = False
    for line in added:
        stripped = line.strip()
        if stripped.startswith(".macro "):
            in_macro = True
            continue
        if stripped == ".endm":
            in_macro = False
            continue
        if in_macro or not stripped or stripped.startswith(("/*", "*", "//")):
            continue
        if stripped.startswith("."):
            continue
        for forbidden in (
            "PE_parse_boot_argn", "getenv", "sysctl", "boot-arg",
            "msr\t", "msr ", "mrs\t", "wfe", "wfi", "svc", "smc",
            "bl\t", "bl ", "blr", "eret",
        ):
            if forbidden in line:
                errors.append(f"start.s marker adds forbidden code {forbidden!r}: {line}")
        if re.search(r"\b(sp|lr|x0|w0)\b", line) or (
            "x21" in line
            and stripped != "cbnz\tx21, Lraphael_skip_start_marker"
        ):
            errors.append(f"start.s marker clobbers stack/boot_args: {line}")
    return errors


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
        for key in (
            "start_marker_entry_source",
            "start_marker_mapping_source",
            "start_marker_mmu_on_source",
            "start_marker_cache_source",
            "start_marker_boot_state_source",
        ):
            self.assertIsInstance(xnu.get(key), str, key)
            self.assertTrue(xnu[key].strip(), key)
        self.assertIn("osfmk/arm64/start.s:", xnu["start_marker_entry_source"])
        self.assertIn("460-478", xnu["start_marker_entry_source"])
        self.assertIn("560-583,585-619,621-625", xnu["start_marker_mapping_source"])
        self.assertIn("643-755", xnu["start_marker_mmu_on_source"])
        self.assertIn("proc_reg.h:609,638,644,667-671", xnu["start_marker_cache_source"])
        self.assertIn("caches_asm.s:423-437", xnu["start_marker_cache_source"])
        self.assertIn("booting.rst:75-86,160-176", xnu["start_marker_boot_state_source"])
        self.assertIn("boot/device/arch/aarch64/entry.S:38-77", xnu["start_marker_boot_state_source"])
        self.assertIn("boot/darwin/arch/aarch64/jump.S:23-27", xnu["start_marker_boot_state_source"])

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
                "RAPHAEL_EARLY_STAGE_XNU_START_MAP",
                "RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON",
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
        self.assertEqual(
            EXPECTED_STAGE_WORDS["RAPHAEL_EARLY_STAGE_XNU_START_ENTRY"],
            0xFFFF0080,
        )
        self.assertEqual(
            EXPECTED_STAGE_WORDS["RAPHAEL_EARLY_STAGE_XNU_START_MAP"],
            0xFF80FF00,
        )
        self.assertEqual(
            EXPECTED_STAGE_WORDS["RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON"],
            0xFF0080FF,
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


class XnuStartMarkerPatchTest(unittest.TestCase):
    def test_start_markers_patch_and_color_sync(self) -> None:
        patch = CORE_PATCH.read_text(encoding="utf-8")
        self.assertEqual(validate_start_marker_patch(patch), [])
        added = _start_s_added_lines(patch)
        equ = {}
        for line in added:
            match = re.fullmatch(
                r"\.equ\s+(RAPHAEL_[A-Z0-9_]+),\s*(0x[0-9a-fA-F]+)", line.strip()
            )
            if match:
                equ[match.group(1)] = int(match.group(2), 16)
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))["display"]
        fb_base = int(board["early_fb_base"], 16)
        frame = board["early_fb_stride"] * board["early_fb_height"]
        self.assertEqual(equ["RAPHAEL_EARLY_FB_BASE"], fb_base)
        self.assertEqual(equ["RAPHAEL_EARLY_FB_END"], fb_base + frame)
        for name, key in (
            ("XNU_START_ENTRY", "RAPHAEL_EARLY_STAGE_XNU_START_ENTRY"),
            ("XNU_START_MAP", "RAPHAEL_EARLY_STAGE_XNU_START_MAP"),
            ("XNU_START_MMU_ON", "RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON"),
        ):
            self.assertEqual(
                equ[f"RAPHAEL_EARLY_STAGE_{name}_WORD"],
                EXPECTED_STAGE_WORDS[key],
                name,
            )
        # The start.s words must be the single-source BGRX encoding of the
        # logical RGB colors, not raw RGBA or another byte order.
        for name, rgb_key in (
            ("XNU_START_ENTRY", "RAPHAEL_EARLY_STAGE_XNU_START_ENTRY"),
            ("XNU_START_MAP", "RAPHAEL_EARLY_STAGE_XNU_START_MAP"),
            ("XNU_START_MMU_ON", "RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON"),
        ):
            word = equ[f"RAPHAEL_EARLY_STAGE_{name}_WORD"]
            rgb = EXPECTED_STAGE_RGB[rgb_key]
            self.assertEqual(word, 0xFF000000 | rgb, name)
            # BGRX8888 little-endian memory bytes must be [B, G, R, X].
            self.assertEqual(
                word.to_bytes(4, "little"),
                bytes([rgb & 0xFF, (rgb >> 8) & 0xFF, (rgb >> 16) & 0xFF, 0xFF]),
                name,
            )
        # New colors must not collide with boot/failure/bringup colors.
        for key in (
            "RAPHAEL_EARLY_STAGE_XNU_START_ENTRY",
            "RAPHAEL_EARLY_STAGE_XNU_START_MAP",
            "RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON",
        ):
            self.assertEqual(
                list(EXPECTED_STAGE_RGB.values()).count(EXPECTED_STAGE_RGB[key]),
                1,
                key,
            )
            self.assertNotIn(EXPECTED_STAGE_RGB[key], EXPECTED_FAILURE_RGB.values())
        self.assertIn("RAPHAEL_EARLY_STAGE_XNU_START_ENTRY = 5", PUBLIC_HEADER.read_text(encoding="utf-8"))
        self.assertIn("RAPHAEL_EARLY_STAGE_XNU_START_MAP = 6", PUBLIC_HEADER.read_text(encoding="utf-8"))
        self.assertIn("RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON = 7", PUBLIC_HEADER.read_text(encoding="utf-8"))
        self.assertIn("RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS = 8", PUBLIC_HEADER.read_text(encoding="utf-8"))

    def test_start_markers_source_mutations_fail(self) -> None:
        patch = CORE_PATCH.read_text(encoding="utf-8")
        mutations = (
            (
                "entry marker call removed",
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD\n",
                "",
            ),
            (
                "map marker call removed",
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_MAP_WORD\n",
                "",
            ),
            (
                "MMU-on marker call removed",
                "+\tRAPHAEL_EARLY_STAGE_FILL_CACHED RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON_WORD\n",
                "",
            ),
            (
                "wrong start entry color word",
                "+.equ RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD, 0xffff0080\n",
                "+.equ RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD, 0xffff0081\n",
            ),
            (
                "start entry marker uses map color",
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD\n",
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_MAP_WORD\n",
            ),
            (
                "MMU-on marker reuses physical fill (no cache clean)",
                "+\tRAPHAEL_EARLY_STAGE_FILL_CACHED RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON_WORD\n",
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON_WORD\n",
            ),
            (
                "entry marker moved after x20/x0 move",
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD\n"
                "+\n"
                " \tmov\t\tx20, x0\n",
                "+\n"
                " \tmov\t\tx20, x0\n"
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD\n",
            ),
            (
                "marker macro clobbers x0 boot_args/readback",
                "\tmovz\tw11, #(((\\word) >> 16) & 0xffff), lsl #16\n",
                "\tmovz\tx0, #(((\\word) >> 16) & 0xffff), lsl #16\n",
            ),
            (
                "marker macro uses stack",
                "+\tstr\tw11, [x9], #4\n",
                "+\tstp\tx29, x30, [sp, #-16]!\n+\tstr\tw11, [x9], #4\n",
            ),
            (
                "marker macro uses unaligned/large store",
                "+\tstr\tw11, [x9], #4\n",
                "+\tstr\tx11, [x9], #4\n",
            ),
            (
                "MMU-on marker missing x21 warm-CPU guard",
                "+\tcbnz\tx21, Lraphael_skip_start_marker\n",
                "",
            ),
            (
                "cache clean dc civac dropped",
                "+\tdc\tcivac, x9\n",
                "+\tnop\n",
            ),
            (
                "cache clean dsb sy dropped",
                "+\tdsb\tsy\n",
                "+\tnop\n",
            ),
            (
                "cache line size register read dropped",
                "+\tmrs\tx12, ctr_el0\n",
                "+\tmrs\tx12, pmccntr_el0\n",
            ),
            (
                "entry marker before DAIF mask",
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD\n",
                "",
            ),
            (
                "new diagnostic boot-arg/switch added",
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_MAP_WORD\n",
                "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_MAP_WORD\n"
                "+\tbl\tPE_parse_boot_argn\n",
            ),
        )
        for label, old, new in mutations:
            with self.subTest(label=label):
                self.assertIn(old, patch, msg=label)
                mutated = patch.replace(old, new, 1)
                if label == "entry marker before DAIF mask":
                    # Move the call before the DAIF mask context line.
                    daif_anchor = " \tmsr\t\tDAIFSet, #(DAIFSC_ALL)\t\t\t\t// Disable all interrupts\n"
                    self.assertIn(daif_anchor, mutated)
                    call = "+\tRAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD\n"
                    mutated = mutated.replace(
                        daif_anchor, call + daif_anchor, 1
                    )
                self.assertNotEqual(
                    validate_start_marker_patch(mutated), [], msg=label
                )

    def test_start_marker_macro_assembles(self) -> None:
        patch = CORE_PATCH.read_text(encoding="utf-8")
        asm_include = extract_start_marker_asm(patch)
        self.assertIn("RAPHAEL_EARLY_STAGE_FILL_PHYS", asm_include)
        self.assertIn("RAPHAEL_EARLY_STAGE_FILL_CACHED", asm_include)
        compiler = shutil.which("clang")
        if compiler is None:
            self.skipTest("clang not available")
        fixture = (
            asm_include
            + ".text\n.global _start\n_start:\n"
            + "  mov x0, #0x1234\n"
            + "  mov x1, #0x5678\n"
            + "  RAPHAEL_EARLY_STAGE_FILL_PHYS RAPHAEL_EARLY_STAGE_XNU_START_ENTRY_WORD\n"
            + "  mov x2, x0\n"
            + "  cbnz x21, 9f\n"
            + "  RAPHAEL_EARLY_STAGE_FILL_CACHED RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON_WORD\n"
            + "  mov x3, x1\n"
            + "9:\n  ret\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            src = work / "markers.s"
            obj = work / "markers.o"
            src.write_text(fixture, encoding="utf-8")
            built = subprocess.run(
                [
                    compiler,
                    "--target=aarch64-none-elf",
                    "-c",
                    str(src),
                    "-o",
                    str(obj),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(built.returncode, 0, msg=built.stderr)
            objdump = shutil.which("llvm-objdump")
            if objdump is None:
                return
            disasm = subprocess.run(
                [objdump, "-d", str(obj)], capture_output=True, text=True
            )
            self.assertEqual(disasm.returncode, 0, msg=disasm.stderr)
            text = disasm.stdout
            for token in (
                "mov\tx9, #0x9c000000",
                "mov\tx10, #0x9c9a0000",
                "movk\tx10, #0x3f80",
                "str\tw11, [x9], #0x4",
                "dc\tcivac, x9",
                "mrs\tx12, CTR_EL0",
                "dsb\tsy",
                "isb",
            ):
                self.assertIn(token, text, msg=token)
            # The marker macro body must not touch boot_args/stack regs.
            for forbidden in ("stp", "ldp", "[sp", "bl\t"):
                self.assertNotIn(forbidden, text.split("9:")[0])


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
                "XNU start entry marker color wrong",
                "[RAPHAEL_EARLY_STAGE_XNU_START_ENTRY] = 0xff0080u",
                "[RAPHAEL_EARLY_STAGE_XNU_START_ENTRY] = 0xff0000u",
            ),
            (
                "XNU start map marker duplicates green",
                "[RAPHAEL_EARLY_STAGE_XNU_START_MAP] = 0x80ff00u",
                "[RAPHAEL_EARLY_STAGE_XNU_START_MAP] = 0x00ff00u",
            ),
            (
                "XNU start MMU-on color wrong",
                "[RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON] = 0x0080ffu",
                "[RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON] = 0x0000ffu",
            ),
            (
                "XNU start marker name drifted",
                '    "xnu-start-map",',
                '    "xnu-start-mmu-on",',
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


    def test_arm64_xnu_start_and_entry_marker_symbols(self) -> None:
        # Local arm64e kernel-object sanity (optional if macOS SDK wrapper
        # absent): the early-stage module still exports the start.s-synced
        # color table and arm_init entry marker; start.s itself is validated
        # from its exported patch by XnuStartMarkerPatchTest.
        script = ROOT / "kernel" / "ci_modules.py"
        self.assertTrue(script.is_file())
        contract = json.loads((EARLY_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertIn("T-M1-34", contract["description"])
        self.assertIn("RAPHAEL_EARLY_STAGE_XNU_START_ENTRY", PUBLIC_HEADER.read_text(encoding="utf-8"))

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
