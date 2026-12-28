"""Host tests for T-M1-06 boot/stage0 minimal entry.

These tests catch:
  - C stage0 parser defects in request priority/forwarding, payload bounds,
    overlap/entry/ADT validation, handoff version/struct_size/fields, and
    failure behavior (must not jump or mutate caller storage);
  - non-freestanding/C-libc dependencies in stage0 logic/glue;
  - cross-compilation regressions for aarch64-none-elf freestanding objects
    and linked image (undefined symbols, non-AArch64 output, non-reproducible
    artifacts);
  - mutations that drop the one-shot request, disable bounds/version/overlap
    checks, or jump on failure must make the C host test fail;
  - stage0-to-menu request priority (one-shot PROFILE request outranks the
    menu default and unknown profiles fail explicitly, never fall back).
"""
from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STAGE0_HEADER = ROOT / "boot" / "stage0" / "include" / "stage0.h"
STAGE0_SOURCE = ROOT / "boot" / "stage0" / "src" / "stage0.c"
STAGE0_MAIN = ROOT / "boot" / "stage0" / "src" / "stage0_main.c"
STAGE0_TEST = ROOT / "boot" / "stage0" / "tests" / "test_stage0.c"
STAGE0_RUN_TESTS = ROOT / "boot" / "stage0" / "run_tests.sh"
STAGE0_BUILD = ROOT / "boot" / "stage0" / "build.sh"
MENU_HEADER_DIR = ROOT / "boot" / "menu" / "include"
MENU_SOURCE = ROOT / "boot" / "menu" / "src" / "boot_menu.c"

INCLUDE_DIRS = [
    ROOT / "boot" / "common" / "include",
    ROOT / "boot" / "stage0" / "include",
]

LIBC_INCLUDE_RE = re.compile(
    r'#include\s*<(?:string|stdlib|stdio|unistd|assert|ctype|errno|time|wchar)\.h>'
)
ALLOWED_STAGE0_MAIN_UNDEFINED = {
    "raphael_stage0_enter",
    "raphael_stage0_arch_jump",
}


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _compile(
    compiler: str,
    include_dirs: list[Path],
    sources: list[Path],
    output: Path,
    extra_flags: tuple[str, ...] = (),
) -> subprocess.CompletedProcess:
    cmd = [
        compiler,
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O2",
        *[f"-I{d}" for d in include_dirs],
        *[str(s) for s in sources],
        *extra_flags,
        "-o",
        str(output),
    ]
    return subprocess.run(cmd, capture_output=True, text=True)


def _compile_and_run(
    include_dirs: list[Path],
    sources: list[Path],
    output: Path,
) -> subprocess.CompletedProcess:
    compiler = _compiler()
    assert compiler is not None
    built = _compile(compiler, include_dirs, sources, output)
    if built.returncode != 0:
        return built
    return subprocess.run([str(output)], capture_output=True, text=True)


def _undefined_symbols(nm_tool: str, object_path: Path) -> set[str]:
    result = subprocess.run(
        [nm_tool, "--undefined-only", str(object_path)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, result.args, result.stdout, result.stderr)
    names: set[str] = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if parts:
            names.add(parts[-1])
    return names


def _all_symbols(nm_tool: str, path: Path) -> dict[str, int]:
    result = subprocess.run(
        [nm_tool, str(path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    symbols: dict[str, int] = {}
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            symbols[parts[2]] = int(parts[0], 16)
    return symbols


def _elf_header(path: Path) -> tuple[bool, bool, int, int, int, int]:
    data = path.read_bytes()
    assert data[:4] == b"\x7fELF", f"{path.name} is not ELF"
    elf_class = data[4]
    elf_data = data[5]
    (e_type, e_machine) = struct.unpack_from("<HH", data, 16)
    e_entry = struct.unpack_from("<Q", data, 24)[0]
    return (elf_class == 2, elf_data == 1, e_type, e_machine, e_entry, len(data))


class BootStage0CTest(unittest.TestCase):
    def test_c_stage0_host_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = _compile_and_run(
                INCLUDE_DIRS,
                [STAGE0_SOURCE, STAGE0_TEST],
                work / "stage0_host",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"stage0_host must pass:\n{result.stderr}",
            )
            self.assertIn("stage0_host: PASS", result.stdout)

    def test_freestanding_compile_has_no_libc_or_undefined_symbols(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        nm_tool = shutil.which("llvm-nm") or shutil.which("nm")
        if nm_tool is None:
            self.skipTest("no nm tool available")
        for source in (
            STAGE0_SOURCE,
            STAGE0_MAIN,
            STAGE0_HEADER,
            ROOT / "boot" / "stage0" / "include" / "stage0_arch.h",
            ROOT / "boot" / "stage0" / "include" / "stage0_arch_defs.h",
        ):
            text = source.read_text(encoding="utf-8")
            if source.suffix == ".c":
                self.assertIsNone(
                    LIBC_INCLUDE_RE.search(text),
                    msg=f"{source.relative_to(ROOT)} must not include libc headers",
                )

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            flags = (
                "-ffreestanding",
                "-fno-builtin",
                "-fno-stack-protector",
                "-fno-asynchronous-unwind-tables",
                "-c",
            )
            for source, output in (
                (STAGE0_SOURCE, work / "stage0.o"),
                (STAGE0_MAIN, work / "stage0_main.o"),
            ):
                built = _compile(
                    compiler,
                    INCLUDE_DIRS,
                    [source],
                    output,
                    extra_flags=flags,
                )
                self.assertEqual(
                    built.returncode,
                    0,
                    msg=f"freestanding compile failed for {source.name}:\n{built.stderr}",
                )
            stage0_undefined = _undefined_symbols(nm_tool, work / "stage0.o")
            self.assertEqual(
                stage0_undefined,
                set(),
                msg=f"stage0.c must not reference libc/OS symbols: {stage0_undefined}",
            )
            main_undefined = _undefined_symbols(nm_tool, work / "stage0_main.o")
            self.assertLessEqual(
                main_undefined,
                ALLOWED_STAGE0_MAIN_UNDEFINED,
                msg=f"stage0_main.c has unexpected undefined symbols: {main_undefined}",
            )
            self.assertNotIn("memset", main_undefined)
            self.assertNotIn("memcpy", main_undefined)

    def test_standalone_script_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["CC"] = compiler
            result = subprocess.run(
                [str(STAGE0_RUN_TESTS), tmp],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"boot/stage0/run_tests.sh must pass:\n{result.stderr}",
            )
            self.assertIn("stage0_host: PASS", result.stdout)
            self.assertTrue((Path(tmp) / "stage0_host").is_file())

    def _run_mutated_stage0(self, mutated_source: str, label: str) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        safe_label = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_")[:48]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mutated = work / "stage0.c"
            mutated.write_text(mutated_source, encoding="utf-8")
            output = work / f"stage0_{safe_label}"
            built = _compile(
                compiler,
                INCLUDE_DIRS,
                [mutated, STAGE0_TEST],
                output,
            )
            self.assertEqual(
                built.returncode,
                0,
                msg=f"mutated stage0 must still compile ({label}):\n{built.stderr}",
            )
            result = subprocess.run(
                [str(output)],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(
                result.returncode,
                0,
                msg=f"stage0_host must fail when {label}",
            )
            self.assertIn("FAIL:", result.stderr)

    def test_request_priority_mutation_fails(self) -> None:
        source = STAGE0_SOURCE.read_text(encoding="utf-8")
        target = "    context->request.kind = request_kind;\n"
        self.assertEqual(
            source.count(target),
            1,
            msg="stage0 request forwarding assignment not found uniquely",
        )
        mutated = source.replace(
            target,
            "    context->request.kind = RAPHAEL_BOOT_REQUEST_NONE;\n",
            1,
        )
        self._run_mutated_stage0(
            mutated,
            "the one-shot PROFILE request is downgraded to NONE",
        )

    def test_bounds_and_overlap_mutations_fail(self) -> None:
        source = STAGE0_SOURCE.read_text(encoding="utf-8")
        cases = [
            (
                "    if ((uint64_t)header_total_size != payload_size) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if ((uint64_t)header_total_size != payload_size &&\n"
                "        payload_size == 0u) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "payload_size/total_size bounds check is disabled",
            ),
            (
                "    if (expected_size != (uint64_t)header_total_size) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (expected_size != (uint64_t)header_total_size &&\n"
                "        payload_size == 0u) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "region array length check is disabled",
            ),
            (
                "            if (stage0_regions_overlap(region_base, region_size, other_base,\n"
                "                                       other_size)) {\n"
                "                return RAPHAEL_BOOT_ERR_OVERLAP;\n"
                "            }\n",
                "            if (stage0_regions_overlap(region_base, region_size, other_base,\n"
                "                                       other_size) && other_size == 0u) {\n"
                "                return RAPHAEL_BOOT_ERR_OVERLAP;\n"
                "            }\n",
                "memory region overlap check is disabled",
            ),
            (
                "    if (!next_entry_found || !adt_found) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if ((!next_entry_found || !adt_found) && payload_size == 0u) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "next_entry/ADT memory-map containment check is disabled",
            ),
        ]
        for target, replacement, defect in cases:
            self.assertEqual(
                source.count(target),
                1,
                msg=f"mutation target not unique: {defect}",
            )
            with self.subTest(defect=defect):
                self._run_mutated_stage0(
                    source.replace(target, replacement, 1),
                    defect,
                )

    def test_version_and_handoff_mutations_fail(self) -> None:
        source = STAGE0_SOURCE.read_text(encoding="utf-8")
        cases = [
            (
                "    if (header_format_version != RAPHAEL_STAGE0_FORMAT_VERSION) {\n"
                "        return RAPHAEL_BOOT_ERR_BAD_VERSION;\n"
                "    }\n",
                "    if (header_format_version != RAPHAEL_STAGE0_FORMAT_VERSION &&\n"
                "        header_format_version == 0xffffu) {\n"
                "        return RAPHAEL_BOOT_ERR_BAD_VERSION;\n"
                "    }\n",
                "bad payload format version is accepted",
            ),
            (
                "    if (request_version != RAPHAEL_BOOT_CONTRACT_VERSION) {\n"
                "        return RAPHAEL_BOOT_ERR_BAD_VERSION;\n"
                "    }\n",
                "    if (request_version != RAPHAEL_BOOT_CONTRACT_VERSION &&\n"
                "        request_version == 0xffffu) {\n"
                "        return RAPHAEL_BOOT_ERR_BAD_VERSION;\n"
                "    }\n",
                "bad one-shot request contract version is accepted",
            ),
            (
                "    context->handoff.version = RAPHAEL_BOOT_CONTRACT_VERSION;\n",
                "    context->handoff.version = 0u;\n",
                "handoff contract version is not populated",
            ),
            (
                "    context->handoff.struct_size = (uint32_t)sizeof(raphael_boot_handoff_t);\n",
                "    context->handoff.struct_size = 0u;\n",
                "handoff struct_size is not populated",
            ),
        ]
        for target, replacement, defect in cases:
            self.assertEqual(
                source.count(target),
                1,
                msg=f"mutation target not unique: {defect}",
            )
            with self.subTest(defect=defect):
                self._run_mutated_stage0(
                    source.replace(target, replacement, 1),
                    defect,
                )

    def test_failure_silent_jump_mutation_fails(self) -> None:
        source = STAGE0_SOURCE.read_text(encoding="utf-8")
        target = (
            "    result = stage0_parse(payload, payload_size, &local);\n"
            "    if (result != RAPHAEL_BOOT_OK) {\n"
            "        return result;\n"
            "    }\n"
            "    stage0_context_copy(context_storage, &local);\n"
        )
        replacement = (
            "    result = stage0_parse(payload, payload_size, &local);\n"
            "    if (result != RAPHAEL_BOOT_OK) {\n"
            "        jump(0u, NULL, NULL);\n"
            "        return result;\n"
            "    }\n"
            "    stage0_context_copy(context_storage, &local);\n"
        )
        self.assertEqual(
            source.count(target),
            1,
            msg="stage0_enter failure path not found uniquely",
        )
        self._run_mutated_stage0(
            source.replace(target, replacement, 1),
            "stage0 jumps to the next stage after a validation failure",
        )


class BootStage0CrossCompileTest(unittest.TestCase):
    def _tools(self) -> tuple[str, str, str, str] | None:
        clang = (
            shutil.which("clang")
            or shutil.which("clang-18")
        )
        ld_lld = (
            shutil.which("ld.lld")
            or shutil.which("ld.lld-18")
            or shutil.which("lld")
        )
        objcopy = shutil.which("llvm-objcopy") or shutil.which("objcopy")
        nm_tool = shutil.which("llvm-nm") or shutil.which("nm")
        if not (clang and ld_lld and objcopy and nm_tool):
            return None
        return clang, ld_lld, objcopy, nm_tool

    def test_cross_compile_aarch64_none_elf_is_reproducible(self) -> None:
        tools = self._tools()
        if tools is None:
            self.skipTest("clang/ld.lld/objcopy/nm for aarch64-none-elf not available")
        clang, ld_lld, objcopy, nm_tool = tools
        env = dict(os.environ)
        env["CC"] = clang
        env["LD"] = ld_lld
        env["OBJCOPY"] = objcopy
        env["NM"] = nm_tool
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first"
            second = Path(tmp) / "second"
            for out_dir in (first, second):
                result = subprocess.run(
                    [str(STAGE0_BUILD), str(out_dir)],
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    msg=f"boot/stage0/build.sh failed:\n{result.stderr}",
                )
            names = (
                "stage0.o",
                "stage0_main.o",
                "entry.o",
                "raphael_stage0.elf",
                "raphael_stage0.bin",
            )
            for name in names:
                first_bytes = (first / name).read_bytes()
                second_bytes = (second / name).read_bytes()
                self.assertTrue(first_bytes, msg=f"{name} must not be empty")
                self.assertEqual(
                    first_bytes,
                    second_bytes,
                    msg=f"{name} must be deterministic across two builds",
                )
            for obj_name in ("stage0.o", "stage0_main.o", "entry.o"):
                is_64, is_le, e_type, e_machine, _, _ = _elf_header(
                    first / obj_name
                )
                self.assertTrue(is_64 and is_le)
                self.assertEqual(e_type, 1, msg=f"{obj_name} must be ELF relocatable")
                self.assertEqual(e_machine, 183, msg=f"{obj_name} must be AArch64")
            is_64, is_le, e_type, e_machine, e_entry, elf_size = _elf_header(
                first / "raphael_stage0.elf"
            )
            self.assertTrue(is_64 and is_le)
            self.assertEqual(e_type, 2, msg="linked image must be ELF executable")
            self.assertEqual(e_machine, 183, msg="linked image must be AArch64")
            self.assertGreater(elf_size, 0)
            symbols = _all_symbols(nm_tool, first / "raphael_stage0.elf")
            for symbol in (
                "raphael_stage0_entry",
                "raphael_stage0_arch_jump",
                "raphael_stage0_main",
                "raphael_stage0_prepare",
                "raphael_stage0_enter",
            ):
                self.assertIn(symbol, symbols, msg=f"missing symbol {symbol}")
            self.assertEqual(
                e_entry,
                symbols["raphael_stage0_entry"],
                msg="ELF entry point must be raphael_stage0_entry",
            )
            self.assertEqual(
                _undefined_symbols(nm_tool, first / "raphael_stage0.elf"),
                set(),
                msg="linked stage0 image must not have undefined symbols",
            )


class BootStage0MenuPriorityTest(unittest.TestCase):
    def test_stage0_request_outranks_menu_default_and_fails_explicitly(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        probe_source = r"""
#include <stdint.h>
#include <string.h>

#include "boot_menu.h"
#include "stage0.h"

static void set_text(char *dst, size_t cap, const char *text)
{
    size_t i = 0;
    while (i + 1u < cap && text[i] != '\0') {
        dst[i] = text[i];
        i++;
    }
    if (cap > 0u) {
        dst[i] = '\0';
    }
}

static raphael_boot_menu_config_t make_menu(void)
{
    raphael_boot_menu_config_t config;
    memset(&config, 0, sizeof config);
    config.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    config.entry_count = 3u;
    set_text(config.entries[0].name, sizeof config.entries[0].name, "daily");
    set_text(config.entries[1].name, sizeof config.entries[1].name, "debug");
    set_text(config.entries[2].name, sizeof config.entries[2].name, "recovery");
    set_text(config.default_profile, sizeof config.default_profile, "daily");
    config.fallback_count = 1u;
    set_text(config.fallback_order[0], sizeof config.fallback_order[0], "recovery");
    return config;
}

static uint32_t build_payload(uint8_t *buffer, uint32_t kind, const char *profile)
{
    raphael_stage0_payload_header_t *header = (void *)buffer;
    raphael_boot_memory_region_t *regions;
    uint32_t size;
    uint32_t i;

    memset(buffer, 0, 256u);
    size = (uint32_t)(sizeof(*header) + 3u * sizeof(*regions));
    regions = (void *)(buffer + sizeof(*header));
    header->magic = RAPHAEL_STAGE0_PAYLOAD_MAGIC;
    header->format_version = RAPHAEL_STAGE0_FORMAT_VERSION;
    header->header_size = (uint16_t)sizeof(*header);
    header->total_size = size;
    header->next_entry = 0x90000000u;
    header->adt_base = 0x91000000u;
    header->adt_size = 0x1000u;
    header->request.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    header->request.kind = kind;
    for (i = 0; profile != NULL && profile[i] != '\0' && i + 1u < RAPHAEL_BOOT_PROFILE_NAME_MAX; i++) {
        header->request.profile[i] = profile[i];
    }
    header->region_count = 3u;
    regions[0].base = 0x80000000u;
    regions[0].size = 0x100000u;
    regions[0].kind = RAPHAEL_BOOT_MEMORY_BOOTLOADER;
    regions[1].base = 0x90000000u;
    regions[1].size = 0x100000u;
    regions[1].kind = RAPHAEL_BOOT_MEMORY_USABLE;
    regions[2].base = 0x91000000u;
    regions[2].size = 0x10000u;
    regions[2].kind = RAPHAEL_BOOT_MEMORY_ADT;
    return size;
}

int main(void)
{
    _Alignas(8) uint8_t buffer[256];
    raphael_boot_menu_config_t menu = make_menu();
    raphael_boot_menu_selection_t selection;
    raphael_stage0_context_t context;
    uint32_t size;

    size = build_payload(buffer, RAPHAEL_BOOT_REQUEST_PROFILE, "debug");
    if (raphael_stage0_prepare(buffer, size, &context) != RAPHAEL_BOOT_OK) {
        return 1;
    }
    if (boot_menu_select(&menu, &context.request, &selection) != RAPHAEL_BOOT_OK) {
        return 2;
    }
    if (selection.primary_index != 1u ||
        strcmp(menu.entries[selection.primary_index].name, "debug") != 0) {
        return 3;
    }

    size = build_payload(buffer, RAPHAEL_BOOT_REQUEST_NONE, NULL);
    if (raphael_stage0_prepare(buffer, size, &context) != RAPHAEL_BOOT_OK) {
        return 4;
    }
    if (boot_menu_select(&menu, &context.request, &selection) != RAPHAEL_BOOT_OK) {
        return 5;
    }
    if (selection.primary_index != 0u ||
        strcmp(menu.entries[selection.primary_index].name, "daily") != 0) {
        return 6;
    }

    size = build_payload(buffer, RAPHAEL_BOOT_REQUEST_PROFILE, "bogus");
    if (raphael_stage0_prepare(buffer, size, &context) != RAPHAEL_BOOT_OK) {
        return 7;
    }
    if (boot_menu_select(&menu, &context.request, &selection) !=
        RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE) {
        return 8;
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            probe = work / "probe.c"
            probe.write_text(probe_source, encoding="utf-8")
            result = _compile_and_run(
                [
                    ROOT / "boot" / "common" / "include",
                    ROOT / "boot" / "stage0" / "include",
                    MENU_HEADER_DIR,
                ],
                [STAGE0_SOURCE, MENU_SOURCE, probe],
                work / "probe",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"stage0->menu priority probe failed (rc={result.returncode}):\n{result.stderr}",
            )


if __name__ == "__main__":
    unittest.main()
