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
    "RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS": 0xFFFF0000,
    "RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH": 0xFFFF00FF,
    "RAPHAEL_EARLY_STAGE_XNU_PLATFORM": 0xFF0080FF,
    "RAPHAEL_EARLY_STAGE_XNU_CPU": 0xFFFF0080,
    "RAPHAEL_EARLY_STAGE_XNU_READY": 0xFF808000,
    "RAPHAEL_EARLY_STAGE_FAILURE": 0xFF0000FF,
}


def _defines(path: Path) -> dict[str, int]:
    return {
        name: int(value, 0)
        for name, value in DEFINE_RE.findall(path.read_text(encoding="utf-8"))
    }


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def validate_boot_chain_source(text: str) -> list[str]:
    """Return defects in the T-M1-31 boot-chain stage sequence."""
    errors: list[str] = []
    required = (
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);",
        "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);",
        "raphael_early_stage_fail(&view);",
        "raphael_early_stage_write(&view, stage);",
        "raphael_early_fb_open_board(",
        "raphael_device_stage1_enter_observed(",
        "device_stage1_prepared",
    )
    for token in required:
        if token not in text:
            errors.append(f"boot chain missing {token!r}")
    if errors:
        return errors

    main_index = text.find("int64_t raphael_device_main(")
    stage1_index = text.find("void raphael_device_stage1(")
    if main_index < 0 or stage1_index < 0:
        return ["boot chain entry functions not found"]
    main = text[main_index:]
    stage1 = text[stage1_index:main_index]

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
        ("stage1 ready callback registered", "device_stage1_prepared, NULL);" in stage1 and pos(stage1, "raphael_device_stage1_enter_observed(") < pos(stage1, "device_stage1_prepared, NULL);")),
        ("stage1 ready color in callback", "device_stage1_prepared" in text and "RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY" in text),
        ("failure band helper calls early-stage fail", "raphael_early_stage_fail(&view);" in text),
        ("failure helper called in main failures", main.count("device_stage_fail();") == 5),
        ("failure helper called in stage1 failures", stage1.count("device_stage_fail();") == 2),
        ("no direct stage write bypass", text.count("device_stage_write(RAPHAEL_EARLY_STAGE_") == 4),
    ]
    for label, ok in checks:
        if not ok:
            errors.append(f"boot chain stage order/binding defect: {label}")
    if "RAPHAEL_EARLY_STAGE_COUNT" in main or "boot_arg" in text:
        errors.append("boot chain must not add a stage-count switch or boot-arg")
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
        xnu = tomllib.loads(PINS_XNU.read_text(encoding="utf-8"))["bringup"]
        self.assertIn("osfmk/arm/io_map.c:88-135", xnu["stage_display_io_map_source"])
        self.assertIn("osfmk/arm64/machine_routines.c:1788-1794",
                      xnu["stage_display_io_map_source"])
        self.assertIn("osfmk/arm/arm_init.c", xnu["stage_display_hook_phase_source"])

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

    def test_source_mutations_fail(self) -> None:
        boot = DEVICE_MAIN.read_text(encoding="utf-8")
        boot_mutations = (
            ("missing entry stage",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);\n", ""),
            ("header stage dropped",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);\n", ""),
            ("payload stage dropped",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);\n", ""),
            ("stage1 ready stage dropped",
             "    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);\n", ""),
            ("stage1 callback unregistered",
             "device_stage1_prepared, NULL);", "NULL, NULL);"),
            ("failure stripe helper dropped",
             "    (void)raphael_early_stage_fail(&view);\n", ""),
            ("a failure return loses stripe",
             "        device_stage_fail();\n        return (int64_t)status;\n    }\n    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);",
             "        return (int64_t)status;\n    }\n    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);"),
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
