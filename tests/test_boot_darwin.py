"""Host tests for T-M1-08 boot/darwin minimal DarwinLoader/DarwinBoot handoff.

These tests catch:
  - C handoff defects in bootargs order/quoting/escaping, duplicate/illegal
    token acceptance, empty encoding, token-count mismatch, profile selection
    (boot/menu result), memory-map validation/overlap, ADT base/size/region
    containment, kernel entry validation, and output mutation/jump on failure;
  - libc dependencies in freestanding boot/darwin sources and unresolved
    symbols in the cross-compiled object;
  - source mutations that disable escaping, duplicate rejection, overlap
    rejection, capacity checks, ADT containment, entry kind checks, handoff
    version, menu selection/fixed-profile resolution use, or failure no-jump
    behavior must make the C host tests fail;
  - host boot/darwin/config.py generation drift from profiles/manifests,
    unknown/diagnostic boot-args accepted in profiles, malformed inputs
    accepted, or non-deterministic output;
  - non-reproducible aarch64-none-elf cross-compilation.
"""
from __future__ import annotations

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
DARWIN_DIR = ROOT / "boot" / "darwin"
DARWIN_INCLUDE = DARWIN_DIR / "include"
DARWIN_SRC = DARWIN_DIR / "src"
DARWIN_TEST = DARWIN_DIR / "tests" / "test_darwin.c"
DARWIN_RUN_TESTS = DARWIN_DIR / "run_tests.sh"
DARWIN_BUILD = DARWIN_DIR / "build.sh"
DARWIN_CONFIG = DARWIN_DIR / "config.py"
MENU_INCLUDE = ROOT / "boot" / "menu" / "include"
MENU_SOURCE = ROOT / "boot" / "menu" / "src" / "boot_menu.c"
MENU_CONFIG = ROOT / "boot" / "menu" / "config.py"
CONTRACT = ROOT / "boot" / "common" / "include" / "raphael_boot_contract.h"

LOADER = importlib.machinery.SourceFileLoader("raphael_boot_darwin_config", str(DARWIN_CONFIG))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
darwin_config = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(darwin_config)

ALLOWED_ANGLE_INCLUDES = {"stddef.h", "stdint.h"}
ANGLE_INCLUDE_RE = re.compile(r"#include\s*<([^>]+)>")


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _base_flags() -> list[str]:
    return [
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O2",
        "-fno-builtin",
    ]


def _include_flags() -> list[str]:
    return [
        f"-I{ROOT / 'boot' / 'common' / 'include'}",
        f"-I{MENU_INCLUDE}",
        f"-I{DARWIN_INCLUDE}",
    ]


def _compile_and_run(
    include_dirs: list[Path],
    sources: list[Path],
    output: Path,
) -> subprocess.CompletedProcess:
    compiler = _compiler()
    assert compiler is not None
    cmd = [
        compiler,
        *_base_flags(),
        *[f"-I{d}" for d in include_dirs],
        *[str(s) for s in sources],
        "-o",
        str(output),
    ]
    built = subprocess.run(cmd, capture_output=True, text=True)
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
        raise subprocess.CalledProcessError(
            result.returncode, result.args, result.stdout, result.stderr
        )
    names: set[str] = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if parts:
            names.add(parts[-1])
    return names


def _all_symbols(nm_tool: str, path: Path) -> set[str]:
    result = subprocess.run([nm_tool, str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    names: set[str] = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            names.add(parts[2])
    return names


def _elf_header(path: Path) -> tuple[bool, bool, int, int]:
    data = path.read_bytes()
    assert data[:4] == b"\x7fELF", f"{path.name} is not ELF"
    assert len(data) >= 64
    elf_class = data[4]
    elf_data = data[5]
    (e_type, e_machine) = struct.unpack_from("<HH", data, 16)
    return (elf_class == 2, elf_data == 1, e_type, e_machine)


def _elf_section_bytes(path: Path, section_name: str) -> bytes:
    data = path.read_bytes()
    assert data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    assert e_shentsize >= 64 and e_shnum > 0 and e_shstrndx < e_shnum

    def section_header(index: int) -> tuple[int, ...]:
        return struct.unpack_from(
            "<IIQQQQIIQQ", data, e_shoff + index * e_shentsize
        )

    string_header = section_header(e_shstrndx)
    string_table = data[
        string_header[4] : string_header[4] + string_header[5]
    ]
    for index in range(e_shnum):
        header = section_header(index)
        name_offset = header[0]
        name_end = string_table.find(b"\0", name_offset)
        name = string_table[name_offset:name_end].decode("ascii")
        if name == section_name:
            return data[header[4] : header[4] + header[5]]
    raise AssertionError(f"section {section_name} not found in {path.name}")


XNU_JUMP_ABI_WORDS = (0xAA0003E2, 0xAA0103E0, 0xD61F0040)  # x2=x0; x0=x1; br x2


def _c_string(text: str) -> str:
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
    )
    return f'"{escaped}"'


def _write_json_toml_string(value: str) -> str:
    return json.dumps(value)


def _write_fixture(
    root: Path,
    profiles: dict[str, list[str]],
    manifests: dict[str, list[tuple[str, str, str]]],
) -> tuple[Path, Path]:
    profiles_dir = root / "boards" / "profiles"
    manifests_dir = root / "kernel" / "subsystems"
    shutil.rmtree(profiles_dir, ignore_errors=True)
    shutil.rmtree(manifests_dir, ignore_errors=True)
    profiles_dir.mkdir(parents=True, exist_ok=True)
    for name, bootargs in profiles.items():
        (profiles_dir / f"{name}.toml").write_text(
            "schema_version = 1\n"
            f'name = "{name}"\n'
            f'purpose = "fixture {name} profile"\n'
            f"bootargs = {json.dumps(bootargs)}\n",
            encoding="utf-8",
        )
    for subsystem, entries in manifests.items():
        sub_dir = manifests_dir / subsystem
        sub_dir.mkdir(parents=True, exist_ok=True)
        lines = [
            "schema_version = 1",
            f'name = "{subsystem}"',
            'status = "porting"',
            f'description = "fixture {subsystem}"',
            "depends = []",
            "modules = []",
            "host_tests = []",
            "device_smoke = []",
            'next_action = "fixture"',
            "limits = []",
            "evidence = []",
        ]
        if not entries:
            lines.append("boot_args = []")
        else:
            lines.append("")
            for index, (name, kind, default) in enumerate(entries):
                if index:
                    lines.append("")
                lines.extend(
                    [
                        "[[boot_args]]",
                        f"name = {_write_json_toml_string(name)}",
                        f"kind = {_write_json_toml_string(kind)}",
                        f"default = {_write_json_toml_string(default)}",
                        f'owner = "{subsystem}"',
                        'source = "fixture"',
                    ]
                )
        (sub_dir / "manifest.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return profiles_dir, manifests_dir


class BootDarwinCTest(unittest.TestCase):
    def test_c_darwin_host_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = _compile_and_run(
                [
                    ROOT / "boot" / "common" / "include",
                    MENU_INCLUDE,
                    DARWIN_INCLUDE,
                ],
                [
                    MENU_SOURCE,
                    DARWIN_SRC / "darwin.c",
                    DARWIN_SRC / "darwin_xnu.c",
                    DARWIN_TEST,
                ],
                work / "darwin_host",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"darwin_host must pass:\n{result.stderr}",
            )
            self.assertIn("darwin_host: PASS", result.stdout)

    def test_standalone_script_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["CC"] = compiler
            result = subprocess.run(
                [str(DARWIN_RUN_TESTS), tmp],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"boot/darwin/run_tests.sh must pass:\n{result.stderr}",
            )
            self.assertIn("darwin_host: PASS", result.stdout)
            self.assertTrue((Path(tmp) / "darwin_host").is_file())

    def test_freestanding_compile_has_no_libc_or_undefined_symbols(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        nm_tool = shutil.which("llvm-nm") or shutil.which("nm")
        if nm_tool is None:
            self.skipTest("no nm tool available")
        files = [
            DARWIN_INCLUDE / "darwin.h",
            DARWIN_INCLUDE / "darwin_arch.h",
            DARWIN_INCLUDE / "xnu_boot_args.h",
            DARWIN_SRC / "darwin.c",
            DARWIN_SRC / "darwin_xnu.c",
            DARWIN_SRC / "darwin_arch_glue.c",
        ]
        for path in files:
            text = path.read_text(encoding="utf-8")
            includes = ANGLE_INCLUDE_RE.findall(text)
            disallowed = [name for name in includes if name not in ALLOWED_ANGLE_INCLUDES]
            self.assertEqual(
                disallowed,
                [],
                msg=f"{path.relative_to(ROOT)} includes disallowed headers: {disallowed}",
            )

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            flags = [
                "-ffreestanding",
                "-fno-builtin",
                "-fno-stack-protector",
                "-fno-asynchronous-unwind-tables",
                "-fno-pic",
                "-fno-pie",
                "-c",
            ]
            for source, output in (
                (DARWIN_SRC / "darwin.c", work / "darwin.o"),
                (DARWIN_SRC / "darwin_xnu.c", work / "darwin_xnu.o"),
                (DARWIN_SRC / "darwin_arch_glue.c", work / "darwin_arch_glue.o"),
            ):
                cmd = [
                    compiler,
                    *_base_flags(),
                    *flags,
                    *_include_flags(),
                    str(source),
                    "-o",
                    str(output),
                ]
                built = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(
                    built.returncode,
                    0,
                    msg=f"freestanding compile failed for {source.name}:\n{built.stderr}",
                )
            self.assertEqual(
                _undefined_symbols(nm_tool, work / "darwin.o"),
                set(),
                msg="darwin.c must not reference libc/OS symbols",
            )
            xnu_undefined = _undefined_symbols(nm_tool, work / "darwin_xnu.o")
            self.assertEqual(
                xnu_undefined,
                {"raphael_darwin_prepare", "raphael_darwin_prepare_fixed"},
                msg=f"darwin_xnu.c unexpected undefined symbols: {xnu_undefined}",
            )
            self.assertNotIn("memset", xnu_undefined)
            self.assertNotIn("memcpy", xnu_undefined)
            glue_undefined = _undefined_symbols(nm_tool, work / "darwin_arch_glue.o")
            self.assertEqual(
                glue_undefined,
                {"raphael_darwin_xnu_enter", "raphael_darwin_arch_jump_xnu"},
                msg=f"darwin_arch_glue.c unexpected undefined symbols: {glue_undefined}",
            )
            self.assertNotIn("memset", glue_undefined)
            self.assertNotIn("memcpy", glue_undefined)

    def _run_mutation(self, target: str, replacement: str, defect: str) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        source = (DARWIN_SRC / "darwin.c").read_text(encoding="utf-8")
        self.assertEqual(
            source.count(target),
            1,
            msg=f"mutation target not unique: {defect}",
        )
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mutated = work / "darwin.c"
            mutated.write_text(source.replace(target, replacement, 1), encoding="utf-8")
            exe = work / "darwin_mutated"
            built = subprocess.run(
                [
                    compiler,
                    *_base_flags(),
                    f"-I{ROOT / 'boot' / 'common' / 'include'}",
                    f"-I{MENU_INCLUDE}",
                    f"-I{DARWIN_INCLUDE}",
                    str(MENU_SOURCE),
                    str(mutated),
                    str(DARWIN_SRC / "darwin_xnu.c"),
                    str(DARWIN_TEST),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                built.returncode,
                0,
                msg=f"mutated darwin must still compile ({defect}):\n{built.stderr}",
            )
            result = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertNotEqual(
                result.returncode,
                0,
                msg=f"darwin_host must fail when {defect}",
            )
            self.assertIn("FAIL:", result.stderr)

    def test_format_and_capacity_mutations_fail(self) -> None:
        cases = [
            (
                "    if (!darwin_token_needs_quotes(token)) {\n"
                "        for (index = 0; index < token->value_len; index++) {\n"
                "            out[position++] = token->value[index];\n"
                "        }\n"
                "        return position;\n"
                "    }\n",
                "    if (1) {\n"
                "        for (index = 0; index < token->value_len; index++) {\n"
                "            out[position++] = token->value[index];\n"
                "        }\n"
                "        return position;\n"
                "    }\n",
                "quoting/escaping of values is disabled",
            ),
            (
                "        if (token_index > 0u) {\n"
                "            buffer[written++] = ' ';\n"
                "        }\n",
                "        if (token_index > 0u) {\n"
                "            buffer[written++] = ',';\n"
                "        }\n",
                "token separator is not a single ASCII space",
            ),
            (
                "    if (needed > capacity) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (needed > capacity && capacity == 0u) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "bootargs capacity check is disabled",
            ),
        ]
        for target, replacement, defect in cases:
            with self.subTest(defect=defect):
                self._run_mutation(target, replacement, defect)

    def test_validation_and_selection_mutations_fail(self) -> None:
        cases = [
            (
                "                if (darwin_token_names_equal(&other_token, &token)) {\n"
                "                    return RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY;\n"
                "                }\n",
                "                if (darwin_token_names_equal(&other_token, &token) &&\n"
                "                    other_token.name_len == 0u) {\n"
                "                    return RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY;\n"
                "                }\n",
                "duplicate boot-arg rejection is disabled",
            ),
            (
                "            if (region->base < other_end && other->base < end) {\n"
                "                return RAPHAEL_BOOT_ERR_OVERLAP;\n"
                "            }\n",
                "            if (region->base < other_end && other->base < end &&\n"
                "                region->size == 0u) {\n"
                "                return RAPHAEL_BOOT_ERR_OVERLAP;\n"
                "            }\n",
                "memory-region overlap rejection is disabled",
            ),
            (
                "        if (region->kind == (uint32_t)RAPHAEL_BOOT_MEMORY_ADT &&\n"
                "            darwin_region_contains(region->base, region->size, base,\n"
                "                                   adt->size)) {\n"
                "            found = 1;\n"
                "        }\n",
                "        if (region->kind == (uint32_t)RAPHAEL_BOOT_MEMORY_ADT &&\n"
                "            (darwin_region_contains(region->base, region->size, base,\n"
                "                                    adt->size) || 1)) {\n"
                "            found = 1;\n"
                "        }\n",
                "ADT containment in an ADT region is disabled",
            ),
            (
                "        if (region->kind == (uint32_t)RAPHAEL_BOOT_MEMORY_KERNEL &&\n"
                "            region->size >= DARWIN_ENTRY_MIN_BYTES && entry >= region->base &&\n"
                "            (entry - region->base) <=\n"
                "                (region->size - DARWIN_ENTRY_MIN_BYTES)) {\n",
                "        if (region->size >= DARWIN_ENTRY_MIN_BYTES && entry >= region->base &&\n"
                "            (entry - region->base) <=\n"
                "                (region->size - DARWIN_ENTRY_MIN_BYTES)) {\n",
                "kernel entry KERNEL-region check is disabled",
            ),
            (
                "    selected_name = menu_config->entries[selection->primary_index].name;\n",
                "    selected_name = menu_config->entries[0].name;\n",
                "menu selection primary profile is ignored",
            ),
            (
                "    if (request->kind == RAPHAEL_BOOT_REQUEST_NONE) {\n"
                "        return RAPHAEL_BOOT_ERR_EMPTY_CONFIG;\n"
                "    }\n",
                "    if (request->kind == RAPHAEL_BOOT_REQUEST_NONE) {\n"
                "        return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;\n"
                "    }\n",
                "fixed-profile NONE request error code is not EMPTY_CONFIG",
            ),
            (
                "        if (darwin_name_equal(config->profiles[index].name,\n"
                "                              request->profile)) {\n"
                "            *out_index = index;\n",
                "        if (index == 0u &&\n"
                "            darwin_name_equal(config->profiles[index].name,\n"
                "                              request->profile)) {\n"
                "            *out_index = index;\n",
                "fixed-profile request only matches first boot_config profile",
            ),
            (
                "    local.handoff.version = RAPHAEL_BOOT_CONTRACT_VERSION;\n",
                "    local.handoff.version = 0u;\n",
                "handoff contract version is not populated",
            ),
            (
                "    status = raphael_darwin_prepare(request, &local);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        return status;\n"
                "    }\n"
                "    darwin_prepared_copy(prepared_storage, &local);\n",
                "    status = raphael_darwin_prepare(request, &local);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        jump(0u, NULL, \"\", 0u);\n"
                "        return status;\n"
                "    }\n"
                "    darwin_prepared_copy(prepared_storage, &local);\n",
                "failure path still invokes the jump callback",
            ),
        ]
        for target, replacement, defect in cases:
            with self.subTest(defect=defect):
                self._run_mutation(target, replacement, defect)

    def _run_xnu_mutation(self, target: str, replacement: str, defect: str) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        source = (DARWIN_SRC / "darwin_xnu.c").read_text(encoding="utf-8")
        self.assertEqual(
            source.count(target),
            1,
            msg=f"mutation target not unique: {defect}",
        )
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mutated = work / "darwin_xnu.c"
            mutated.write_text(source.replace(target, replacement, 1), encoding="utf-8")
            exe = work / "darwin_xnu_mutated"
            built = subprocess.run(
                [
                    compiler,
                    *_base_flags(),
                    f"-I{ROOT / 'boot' / 'common' / 'include'}",
                    f"-I{MENU_INCLUDE}",
                    f"-I{DARWIN_INCLUDE}",
                    str(MENU_SOURCE),
                    str(DARWIN_SRC / "darwin.c"),
                    str(mutated),
                    str(DARWIN_TEST),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                built.returncode,
                0,
                msg=f"mutated darwin_xnu must still compile ({defect}):\n{built.stderr}",
            )
            result = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertNotEqual(
                result.returncode,
                0,
                msg=f"darwin_host must fail when {defect}",
            )
            self.assertIn("FAIL:", result.stderr)

    def test_xnu_mapping_mutations_fail(self) -> None:
        cases = [
            (
                "    if (adt_end > params->top_of_kernel_data || adt_end > phys_end) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (adt_end > phys_end) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "ADT range crossing top_of_kernel_data is accepted",
            ),
            (
                "    if (kernel_entry < params->phys_base ||\n"
                "        kernel_entry >= params->top_of_kernel_data) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (0 && (kernel_entry < params->phys_base ||\n"
                "        kernel_entry >= params->top_of_kernel_data)) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "kernel_entry outside the kernel-managed window is accepted",
            ),
            (
                "    if (params->mem_size_actual != 0u &&\n"
                "        params->mem_size_actual < params->mem_size) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (params->mem_size_actual != 0u &&\n"
                "        params->mem_size_actual < params->mem_size && 0u) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "memSizeActual smaller than memSize is accepted",
            ),
            (
                "    adt_kva = params->virt_base + offset;\n",
                "    adt_kva = params->virt_base + offset + 8u;\n",
                "deviceTreeP is not the exact ADT physical-to-KVA mapping",
            ),
            (
                "    out_prepared->boot_args.Revision = RAPHAEL_XNU_BOOT_ARGS_USE_REVISION;\n",
                "    out_prepared->boot_args.Revision = 1u;\n",
                "boot_args Revision is not set to bootFlags-capable revision 2",
            ),
            (
                "    darwin_xnu_zero(out_prepared, (uint64_t)sizeof *out_prepared);\n",
                "    darwin_xnu_zero(out_prepared, 0u);\n",
                "prepared output is not deterministically zeroed before field fill",
            ),
            (
                "    if (staging->bootargs.size > RAPHAEL_XNU_BOOT_ARGS_MAX_COMMAND_LINE ||\n",
                "    if (0u ||\n",
                "CommandLine length limit of 1023 characters is not enforced",
            ),
            (
                "    status = raphael_darwin_xnu_prepare(request, boot_params, &local);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        return status;\n"
                "    }\n"
                "    darwin_xnu_copy(prepared_storage, &local, (uint64_t)sizeof local);\n",
                "    status = raphael_darwin_xnu_prepare(request, boot_params, &local);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        jump(0u, NULL);\n"
                "        return status;\n"
                "    }\n"
                "    darwin_xnu_copy(prepared_storage, &local, (uint64_t)sizeof local);\n",
                "failure path still invokes the XNU jump callback",
            ),
            (
                "    if (request->menu_config == NULL || request->selection == NULL ||\n"
                "        request->boot_config == NULL || request->memory_map == NULL ||\n"
                "        request->bootargs_buffer == NULL) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;\n"
                "    }\n",
                "    darwin_xnu_zero(out_prepared, (uint64_t)sizeof *out_prepared);\n"
                "    if (request->menu_config == NULL || request->selection == NULL ||\n"
                "        request->boot_config == NULL || request->memory_map == NULL ||\n"
                "        request->bootargs_buffer == NULL) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;\n"
                "    }\n",
                "failed xnu_prepare clears caller output storage",
            ),
            (
                "    status = raphael_darwin_prepare_fixed(&local_request, &staging);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        return status;\n"
                "    }\n",
                "    status = raphael_darwin_prepare_fixed(request, &staging);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        return status;\n"
                "    }\n",
                "fixed-profile XNU prepare bypasses canonical staging buffer",
            ),
            (
                "    out_prepared->boot_args.Video.v_height = RAPHAEL_XNU_VIDEO_HEIGHT;\n",
                "    out_prepared->boot_args.Video.v_height = 0u;\n",
                "Video v_height is forced to zero (display_size=0 hang)",
            ),
            (
                "    out_prepared->boot_args.Video.v_baseAddr = RAPHAEL_XNU_VIDEO_BASE_ADDR;\n",
                "    out_prepared->boot_args.Video.v_baseAddr = RAPHAEL_XNU_VIDEO_BASE_ADDR & ~1UL;\n",
                "Video v_baseAddr loses the physical-address bit0 flag",
            ),
            (
                "params->top_of_kernel_data & (RAPHAEL_XNU_PAGE_SIZE - 1u)",
                "params->top_of_kernel_data & (0x1000u - 1u)",
                "topOfKernelData 16 KiB alignment check degraded to 4 KiB",
            ),
            (
                "    if ((params->top_of_kernel_data & (RAPHAEL_XNU_PAGE_SIZE - 1u)) != 0u) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    /* topOfKernelData alignment check removed */\n",
                "topOfKernelData 16 KiB alignment check disabled",
            ),
        ]
        for target, replacement, defect in cases:
            with self.subTest(defect=defect):
                self._run_xnu_mutation(target, replacement, defect)


class BootDarwinXnuSourceTest(unittest.TestCase):
    def test_xnu_boot_args_sources_are_pinned_and_cited(self) -> None:
        pins = tomllib.loads((ROOT / "pins" / "xnu.toml").read_text(encoding="utf-8"))
        commit = pins["xnu"]["commit"]
        self.assertRegex(commit, r"^[0-9a-f]{40}$")
        boot_args = pins.get("boot_args")
        self.assertIsInstance(boot_args, dict)
        for key in (
            "entry_register",
            "entry_source",
            "layout_source",
            "field_offsets_source",
            "entry_impl_source",
            "field_semantics_source",
            "sptm_note",
        ):
            self.assertIsInstance(boot_args.get(key), str)
            self.assertTrue(
                boot_args[key].strip(),
                msg=f"pins/xnu.toml [boot_args].{key} must be non-empty",
            )
        self.assertEqual(boot_args["entry_register"], "x0")
        header = (DARWIN_INCLUDE / "xnu_boot_args.h").read_text(encoding="utf-8")
        readme = (DARWIN_DIR / "README.md").read_text(encoding="utf-8")
        for text, label in (
            (header, "boot/darwin/include/xnu_boot_args.h"),
            (readme, "boot/darwin/README.md"),
        ):
            self.assertIn(
                commit,
                text,
                msg=f"{label} must cite pinned XNU commit {commit}",
            )
        for path in (
            "pexpert/pexpert/arm64/boot.h",
            "osfmk/arm64/start.s",
            "osfmk/arm64/genassym.c",
            "osfmk/arm64/arm_vm_init.c",
            "osfmk/arm/arm_init.c",
            "pexpert/arm/pe_init.c",
            "pexpert/arm/pe_bootargs.c",
            "bsd/kern/bsd_init.c",
        ):
            self.assertIn(
                path,
                header,
                msg=f"xnu_boot_args.h missing pinned source path {path}",
            )
        self.assertIn("57-71", header)
        self.assertIn("BOOT_LINE_LENGTH", header)
        self.assertNotIn("@APPLE_OSREFERENCE_LICENSE_HEADER_START@", header)
        self.assertNotIn("Copyright (c) 2007", header)

    def test_video_macros_match_board_and_early_stage_facts(self) -> None:
        board = tomllib.loads(
            (ROOT / "boards" / "raphael" / "board.toml").read_text(encoding="utf-8")
        )["display"]
        header_text = (DARWIN_INCLUDE / "xnu_boot_args.h").read_text(encoding="utf-8")
        facts_text = (
            ROOT
            / "drivers"
            / "common"
            / "early-stage"
            / "include"
            / "raphael_early_stage_facts.h"
        ).read_text(encoding="utf-8")

        def macro_value(text: str, name: str) -> int:
            match = re.search(
                rf"^#define\s+{re.escape(name)}\s+(0x[0-9A-Fa-f]+|[0-9]+)[uUlL]*\s*$",
                text,
                re.MULTILINE,
            )
            self.assertIsNotNone(match, msg=f"missing integer macro {name}")
            assert match is not None
            return int(match.group(1), 0)

        fb_base = int(board["early_fb_base"], 16)
        early_fb_base = macro_value(facts_text, "RAPHAEL_EARLY_FB_BASE")
        early_fb_stride = macro_value(facts_text, "RAPHAEL_EARLY_FB_STRIDE_BYTES")
        early_fb_width = macro_value(facts_text, "RAPHAEL_EARLY_FB_WIDTH")
        early_fb_height = macro_value(facts_text, "RAPHAEL_EARLY_FB_HEIGHT")
        early_fb_bpp = macro_value(facts_text, "RAPHAEL_EARLY_FB_BPP")

        self.assertEqual(fb_base, early_fb_base)
        self.assertEqual(board["early_fb_stride"], early_fb_stride)
        self.assertEqual(board["early_fb_width"], early_fb_width)
        self.assertEqual(board["early_fb_height"], early_fb_height)
        self.assertEqual(board["early_fb_bpp"], early_fb_bpp)
        self.assertEqual(board["resolution"], [early_fb_width, early_fb_height])

        base_addr = macro_value(header_text, "RAPHAEL_XNU_VIDEO_BASE_ADDR")
        self.assertEqual(base_addr, fb_base | 1)
        self.assertEqual(base_addr, early_fb_base | 1)
        self.assertEqual(base_addr & 0x3, 1)
        self.assertEqual(macro_value(header_text, "RAPHAEL_XNU_VIDEO_DISPLAY"), 1)
        self.assertEqual(
            macro_value(header_text, "RAPHAEL_XNU_VIDEO_ROW_BYTES"),
            early_fb_stride,
        )
        self.assertEqual(macro_value(header_text, "RAPHAEL_XNU_VIDEO_WIDTH"), early_fb_width)
        self.assertEqual(macro_value(header_text, "RAPHAEL_XNU_VIDEO_HEIGHT"), early_fb_height)
        self.assertEqual(macro_value(header_text, "RAPHAEL_XNU_VIDEO_DEPTH"), early_fb_bpp)

        source = (DARWIN_SRC / "darwin_xnu.c").read_text(encoding="utf-8")
        commit_match = re.search(
            r"\ndarwin_xnu_commit\([^)]*\)\n\{(?P<body>.*?)\n\}\n",
            source,
            re.DOTALL,
        )
        self.assertIsNotNone(commit_match, msg="darwin_xnu_commit body not found")
        assert commit_match is not None
        body = commit_match.group("body")
        expected_assignments = (
            "    out_prepared->boot_args.Video.v_baseAddr = RAPHAEL_XNU_VIDEO_BASE_ADDR;\n",
            "    out_prepared->boot_args.Video.v_display = RAPHAEL_XNU_VIDEO_DISPLAY;\n",
            "    out_prepared->boot_args.Video.v_rowBytes = RAPHAEL_XNU_VIDEO_ROW_BYTES;\n",
            "    out_prepared->boot_args.Video.v_width = RAPHAEL_XNU_VIDEO_WIDTH;\n",
            "    out_prepared->boot_args.Video.v_height = RAPHAEL_XNU_VIDEO_HEIGHT;\n",
            "    out_prepared->boot_args.Video.v_depth = RAPHAEL_XNU_VIDEO_DEPTH;\n",
        )
        anchor = "    out_prepared->boot_args.memSizeActual = params->mem_size_actual;\n"
        self.assertIn(anchor, body)
        for assignment in expected_assignments:
            self.assertEqual(source.count(assignment), 1, msg=assignment)
            self.assertEqual(body.count(assignment), 1, msg=assignment)
            self.assertGreater(body.index(assignment), body.index(anchor))


class BootDarwinJumpAbiTest(unittest.TestCase):
    def _tools(self) -> tuple[str, str, str] | None:
        clang = shutil.which("clang") or shutil.which("clang-18")
        ld_lld = (
            shutil.which("ld.lld")
            or shutil.which("ld.lld-18")
            or shutil.which("lld")
        )
        nm_tool = shutil.which("llvm-nm") or shutil.which("nm")
        if not (clang and ld_lld and nm_tool):
            return None
        return clang, ld_lld, nm_tool

    def _assemble_words(self, clang: str, assembly: str, work: Path) -> tuple[int, ...]:
        source = work / "jump.S"
        obj = work / "jump.o"
        source.write_text(assembly, encoding="utf-8")
        result = subprocess.run(
            [
                clang,
                "--target=aarch64-none-elf",
                "-fno-asynchronous-unwind-tables",
                "-c",
                str(source),
                "-o",
                str(obj),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        section = _elf_section_bytes(obj, ".text.jump")
        self.assertEqual(len(section) % 4, 0)
        return struct.unpack(f"<{len(section) // 4}I", section)

    def test_jump_asm_uses_xnu_x0_boot_args_abi(self) -> None:
        tools = self._tools()
        if tools is None:
            self.skipTest("clang for aarch64-none-elf not available")
        clang, _ld, _nm = tools
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            assembly = (
                DARWIN_DIR / "arch" / "aarch64" / "jump.S"
            ).read_text(encoding="utf-8")
            words = self._assemble_words(clang, assembly, work)
            self.assertEqual(
                words,
                XNU_JUMP_ABI_WORDS,
                msg="jump.S must branch to entry with x0 = boot_args (XNU arm64 ABI)",
            )
            old_staging = (
                '    .section .text.jump, "ax", %progbits\n'
                "    .balign 4\n"
                "    .globl raphael_darwin_arch_jump_xnu\n"
                "    .type raphael_darwin_arch_jump_xnu, %function\n"
                "raphael_darwin_arch_jump_xnu:\n"
                "    mov x4, x0\n"
                "    mov x0, x1\n"
                "    mov x1, x2\n"
                "    mov x2, x3\n"
                "    br x4\n"
                "    .size raphael_darwin_arch_jump_xnu, . - raphael_darwin_arch_jump_xnu\n"
            )
            old_words = self._assemble_words(clang, old_staging, work)
            self.assertNotEqual(
                old_words,
                XNU_JUMP_ABI_WORDS,
                msg="old staging ABI must not satisfy the XNU entry ABI check",
            )


class BootDarwinGeneratorTest(unittest.TestCase):
    def _load_module(self) -> object:
        return darwin_config

    def test_generator_limits_match_contract(self) -> None:
        text = CONTRACT.read_text(encoding="utf-8")
        defs = {
            name: int(value)
            for name, value in re.findall(
                r"^#define\s+RAPHAEL_BOOT_(PROFILE_NAME_MAX|MAX_PROFILES)\s+([0-9]+)u\s*$",
                text,
                re.MULTILINE,
            )
        }
        self.assertEqual(defs.get("PROFILE_NAME_MAX"), darwin_config.PROFILE_NAME_MAX)
        self.assertEqual(defs.get("MAX_PROFILES"), darwin_config.MAX_PROFILES)

    def test_repository_config_generation_is_deterministic_and_compiles(self) -> None:
        first = subprocess.run(
            [sys.executable, str(DARWIN_CONFIG), "generate", "--root", str(ROOT)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(first.returncode, 0, msg=first.stderr)
        second = subprocess.run(
            [sys.executable, str(DARWIN_CONFIG), "generate", "--root", str(ROOT)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(second.returncode, 0, msg=second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        header = first.stdout
        self.assertIn(".profile_count = 3u,", header)
        self.assertIn('{ .name = "daily", .bootargs_count = 0u },', header)
        self.assertIn('{ .name = "debug", .bootargs_count = 0u },', header)
        self.assertIn('{ .name = "recovery", .bootargs_count = 1u },', header)
        self.assertIn('"raphael_recovery=1\\000"', header)
        self.assertIn(".data = raphael_darwin_generated_bootargs,", header)
        self.assertNotIn(".data = NULL,", header)
        self.assertNotIn(str(ROOT), header)

        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            menu_header = work / "menu_config.h"
            darwin_header = work / "darwin_config.h"
            generated_menu = subprocess.run(
                [
                    sys.executable,
                    str(MENU_CONFIG),
                    "generate",
                    "--root",
                    str(ROOT),
                    "--output",
                    str(menu_header),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(generated_menu.returncode, 0, msg=generated_menu.stderr)
            generated_darwin = subprocess.run(
                [
                    sys.executable,
                    str(DARWIN_CONFIG),
                    "generate",
                    "--root",
                    str(ROOT),
                    "--output",
                    str(darwin_header),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(generated_darwin.returncode, 0, msg=generated_darwin.stderr)
            probe = work / "probe.c"
            probe.write_text(
                '#include <string.h>\n'
                '#include "boot_menu.h"\n'
                '#include "darwin.h"\n'
                '#include "menu_config.h"\n'
                '#include "darwin_config.h"\n'
                "int main(void) {\n"
                "    static const raphael_boot_menu_config_t menu =\n"
                "        RAPHAEL_BOOT_MENU_GENERATED_CONFIG_INITIALIZER;\n"
                "    static const raphael_boot_config_t cfg =\n"
                "        RAPHAEL_BOOT_DARWIN_GENERATED_CONFIG_INITIALIZER;\n"
                "    raphael_boot_menu_selection_t sel;\n"
                "    raphael_boot_bootargs_t out;\n"
                "    uint32_t count = 99u;\n"
                "    char buffer[32];\n"
                "    if (boot_menu_select(&menu, NULL, &sel) != RAPHAEL_BOOT_OK) return 1;\n"
                "    if (raphael_darwin_assemble_bootargs(&menu, &sel, &cfg,\n"
                "            buffer, sizeof buffer, &out, &count) != RAPHAEL_BOOT_OK) return 2;\n"
                "    if (out.size != 0u || count != 0u || buffer[0] != '\\0') return 3;\n"
                "    return 0;\n"
                "}\n",
                encoding="utf-8",
            )
            result = _compile_and_run(
                [
                    ROOT / "boot" / "common" / "include",
                    MENU_INCLUDE,
                    DARWIN_INCLUDE,
                    work,
                ],
                [MENU_SOURCE, DARWIN_SRC / "darwin.c", probe],
                work / "probe",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"generated repository config probe failed:\n{result.stderr}",
            )

    def test_fixture_generation_drives_bootargs_and_handoff(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        profiles = {
            "daily": ["quote", "cpus", "flag", "label", "zed"],
            "debug": ["cpus", "debug_only", "temp_trace"],
            "recovery": [],
        }
        manifests = {
            "platform": [
                ("cpus", "daily", "8"),
                ("flag", "daily", ""),
                ("label", "daily", "hello world"),
                ("quote", "daily", 'a"b\\c'),
                ("zed", "daily", "x/y:z"),
            ],
            "wifi": [
                ("debug_only", "debug-only", "1"),
                ("temp_trace", "diagnostic-temp", "1"),
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            profiles_dir, manifests_dir = _write_fixture(work, profiles, manifests)
            header1 = darwin_config.generate(profiles_dir, manifests_dir)
            header2 = darwin_config.generate(profiles_dir, manifests_dir)
            self.assertEqual(header1, header2)
            self.assertIn('{ .name = "daily", .bootargs_count = 5u },', header1)
            self.assertIn('{ .name = "debug", .bootargs_count = 3u },', header1)
            self.assertIn('{ .name = "recovery", .bootargs_count = 0u },', header1)
            self.assertIn(".size = ", header1)
            self.assertNotIn(str(work), header1)

            darwin_header = work / "darwin_config.h"
            darwin_header.write_text(header1, encoding="utf-8")
            menu_header = work / "menu_config.h"
            generated_menu = subprocess.run(
                [
                    sys.executable,
                    str(MENU_CONFIG),
                    "generate",
                    "--profiles",
                    str(profiles_dir),
                    "--policy",
                    str(ROOT / "boot" / "menu" / "menu.toml"),
                    "--output",
                    str(menu_header),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(generated_menu.returncode, 0, msg=generated_menu.stderr)

            daily_expected = (
                'quote="a\\"b\\\\c" cpus=8 flag label="hello world" zed=x/y:z'
            )
            debug_expected = "cpus=8 debug_only=1 temp_trace=1"
            probe = work / "probe.c"
            probe.write_text(
                '#include <string.h>\n'
                '#include "boot_menu.h"\n'
                '#include "darwin.h"\n'
                '#include "menu_config.h"\n'
                '#include "darwin_config.h"\n'
                "static void set_text(char *dst, size_t cap, const char *src) {\n"
                "    size_t i = 0;\n"
                "    while (i + 1u < cap && src[i] != '\\0') { dst[i] = src[i]; i++; }\n"
                "    dst[i] = '\\0';\n"
                "}\n"
                "int main(void) {\n"
                "    static const raphael_boot_menu_config_t menu =\n"
                "        RAPHAEL_BOOT_MENU_GENERATED_CONFIG_INITIALIZER;\n"
                "    static const raphael_boot_config_t cfg =\n"
                "        RAPHAEL_BOOT_DARWIN_GENERATED_CONFIG_INITIALIZER;\n"
                "    raphael_boot_menu_selection_t sel;\n"
                "    raphael_boot_request_t req;\n"
                "    raphael_boot_bootargs_t out;\n"
                "    uint32_t count = 0u;\n"
                "    char buffer[128];\n"
                f"    const char *daily_expected = {_c_string(daily_expected)};\n"
                f"    const char *debug_expected = {_c_string(debug_expected)};\n"
                "    if (boot_menu_select(&menu, NULL, &sel) != RAPHAEL_BOOT_OK) return 1;\n"
                "    if (raphael_darwin_assemble_bootargs(&menu, &sel, &cfg,\n"
                "            buffer, sizeof buffer, &out, &count) != RAPHAEL_BOOT_OK) return 2;\n"
                "    if (count != 5u || out.size != strlen(daily_expected) ||\n"
                "        strcmp(buffer, daily_expected) != 0) return 3;\n"
                "    memset(&req, 0, sizeof req);\n"
                "    req.version = RAPHAEL_BOOT_CONTRACT_VERSION;\n"
                "    req.kind = RAPHAEL_BOOT_REQUEST_PROFILE;\n"
                "    set_text(req.profile, sizeof req.profile, \"debug\");\n"
                "    if (boot_menu_select(&menu, &req, &sel) != RAPHAEL_BOOT_OK) return 4;\n"
                "    if (raphael_darwin_assemble_bootargs(&menu, &sel, &cfg,\n"
                "            buffer, sizeof buffer, &out, &count) != RAPHAEL_BOOT_OK) return 5;\n"
                "    if (count != 3u || strcmp(buffer, debug_expected) != 0) return 6;\n"
                "    set_text(req.profile, sizeof req.profile, \"recovery\");\n"
                "    if (boot_menu_select(&menu, &req, &sel) != RAPHAEL_BOOT_OK) return 7;\n"
                "    if (raphael_darwin_assemble_bootargs(&menu, &sel, &cfg,\n"
                "            buffer, sizeof buffer, &out, &count) != RAPHAEL_BOOT_OK) return 8;\n"
                "    if (count != 0u || out.size != 0u || buffer[0] != '\\0') return 9;\n"
                "    {\n"
                "        _Alignas(8) static unsigned char adt[32] = {1, 2, 3, 4};\n"
                "        raphael_boot_memory_region_t regions[2];\n"
                "        raphael_boot_memory_map_t map;\n"
                "        raphael_darwin_request_t request;\n"
                "        _Alignas(8) raphael_darwin_prepared_t prepared;\n"
                "        if (boot_menu_select(&menu, NULL, &sel) != RAPHAEL_BOOT_OK) return 10;\n"
                "        memset(regions, 0, sizeof regions);\n"
                "        memset(&map, 0, sizeof map);\n"
                "        regions[0].base = 0x90000000u;\n"
                "        regions[0].size = 0x10000u;\n"
                "        regions[0].kind = RAPHAEL_BOOT_MEMORY_KERNEL;\n"
                "        regions[1].base = (uint64_t)(uintptr_t)adt;\n"
                "        regions[1].size = sizeof adt;\n"
                "        regions[1].kind = RAPHAEL_BOOT_MEMORY_ADT;\n"
                "        map.version = RAPHAEL_BOOT_CONTRACT_VERSION;\n"
                "        map.region_count = 2u;\n"
                "        map.regions = regions;\n"
                "        memset(&request, 0, sizeof request);\n"
                "        request.menu_config = &menu;\n"
                "        request.selection = &sel;\n"
                "        request.boot_config = &cfg;\n"
                "        request.memory_map = &map;\n"
                "        request.adt.base = adt;\n"
                "        request.adt.size = sizeof adt;\n"
                "        request.kernel_entry = 0x90000000u;\n"
                "        request.bootargs_buffer = buffer;\n"
                "        request.bootargs_capacity = sizeof buffer;\n"
                "        if (raphael_darwin_prepare(&request, &prepared) != RAPHAEL_BOOT_OK)\n"
                "            return 11;\n"
                "        if (strcmp(prepared.handoff.selected_profile, \"daily\") != 0 ||\n"
                "            prepared.handoff.config != &cfg ||\n"
                "            strcmp(buffer, daily_expected) != 0 ||\n"
                "            prepared.handoff.adt.base != adt ||\n"
                "            prepared.handoff.adt.size != sizeof adt) return 12;\n"
                "    }\n"
                "    return 0;\n"
                "}\n",
                encoding="utf-8",
            )
            result = _compile_and_run(
                [
                    ROOT / "boot" / "common" / "include",
                    MENU_INCLUDE,
                    DARWIN_INCLUDE,
                    work,
                ],
                [MENU_SOURCE, DARWIN_SRC / "darwin.c", probe],
                work / "probe",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"fixture generated config probe failed (rc={result.returncode}):\n{result.stderr}",
            )

    def test_generator_rejects_invalid_inputs(self) -> None:
        base_profiles = {"daily": [], "debug": [], "recovery": []}
        base_manifests = {
            "platform": [("wifi", "daily", "1"), ("wifi_loud", "debug-only", "1")]
        }
        cases: list[tuple[str, dict[str, list[str]], dict[str, list[tuple[str, str, str]]] | None, str]] = [
            ("unknown boot-arg", {"daily": ["wifi_missing"], "debug": [], "recovery": []}, base_manifests, "not registered"),
            ("daily debug-only", {"daily": ["wifi_loud"], "debug": [], "recovery": []}, base_manifests, "daily profile cannot reference"),
            ("daily diagnostic-temp", {"daily": ["latency"], "debug": [], "recovery": []}, {"platform": [("latency", "diagnostic-temp", "1")]}, "daily profile cannot reference"),
            ("duplicate profile arg", {"daily": ["wifi", "wifi"], "debug": [], "recovery": []}, base_manifests, "duplicate boot-arg"),
            ("duplicate manifest arg", {"daily": [], "debug": [], "recovery": []}, {"platform": [("wifi", "daily", "1")], "wifi": [("wifi", "daily", "2")]}, "duplicate boot-arg"),
            ("bad bootarg name", {"daily": [], "debug": [], "recovery": []}, {"platform": [("bad=name", "daily", "1")]}, "name must match"),
            ("bad default char", {"daily": [], "debug": [], "recovery": []}, {"platform": [("wifi", "daily", "a\tb")]}, "printable ASCII"),
            ("bad manifest kind", {"daily": [], "debug": [], "recovery": []}, {"platform": [("wifi", "temporary", "1")]}, "kind must be one of"),
        ]
        for label, profiles, manifests, expected in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                profiles_dir, manifests_dir = _write_fixture(work, profiles, manifests or {})
                with self.assertRaises(darwin_config.ConfigError) as ctx:
                    darwin_config.generate(profiles_dir, manifests_dir)
                self.assertIn(expected, "\n".join(ctx.exception.errors))

    def test_generator_rejects_bad_bytes_layout_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            profiles_dir, manifests_dir = _write_fixture(
                work,
                {"daily": ["wifi"], "debug": [], "recovery": []},
                {"platform": [("wifi", "daily", "1")]},
            )
            self.assertIn(
                "wifi=1",
                darwin_config.generate(profiles_dir, manifests_dir),
            )

            darwin_config.generate(profiles_dir, manifests_dir)
            # Missing manifests directory.
            shutil.rmtree(manifests_dir)
            with self.assertRaises(darwin_config.ConfigError) as ctx:
                darwin_config.generate(profiles_dir, manifests_dir)
            self.assertIn("manifests directory not found", "\n".join(ctx.exception.errors))

            # Missing profiles directory (manifests present).
            profiles_dir, manifests_dir = _write_fixture(
                work,
                {},
                {"platform": [("wifi", "daily", "1")]},
            )
            shutil.rmtree(profiles_dir)
            with self.assertRaises(darwin_config.ConfigError) as ctx:
                darwin_config.generate(profiles_dir, manifests_dir)
            self.assertIn("profiles directory not found", "\n".join(ctx.exception.errors))

            # Malformed profile TOML and schema errors.
            profiles_dir.mkdir(parents=True, exist_ok=True)
            (profiles_dir / "daily.toml").write_text(
                "schema_version = 1\n"
                'name = "daily"\n'
                'purpose = "fixture"\n'
                'bootargs = "wifi"\n',
                encoding="utf-8",
            )
            with self.assertRaises(darwin_config.ConfigError) as ctx:
                darwin_config.generate(profiles_dir, manifests_dir)
            self.assertIn("bootargs must be a list", "\n".join(ctx.exception.errors))

            (profiles_dir / "daily.toml").write_text(
                "schema_version = 1\n"
                'name = "debug"\n'
                'purpose = "fixture"\n'
                "bootargs = []\n",
                encoding="utf-8",
            )
            with self.assertRaises(darwin_config.ConfigError) as ctx:
                darwin_config.generate(profiles_dir, manifests_dir)
            self.assertIn("must match filename", "\n".join(ctx.exception.errors))

            (profiles_dir / "daily.toml").write_text(
                "schema_version = 1\n"
                'name = "daily"\n'
                'purpose = "fixture"\n'
                "bootargs = []\n"
                "append_bootargs = []\n",
                encoding="utf-8",
            )
            with self.assertRaises(darwin_config.ConfigError) as ctx:
                darwin_config.generate(profiles_dir, manifests_dir)
            self.assertIn("unknown field", "\n".join(ctx.exception.errors))

            # Profile overflow.
            profiles = {
                name: []
                for name in ("daily", "debug", "recovery", "extra", "overflow")
            }
            profiles_dir, manifests_dir = _write_fixture(work, profiles, {"platform": [("wifi", "daily", "1")]})
            with self.assertRaises(darwin_config.ConfigError) as ctx:
                darwin_config.generate(profiles_dir, manifests_dir)
            self.assertIn("exceeds contract bound", "\n".join(ctx.exception.errors))

            # CLI failure nonzero.
            profiles_dir, manifests_dir = _write_fixture(
                work,
                {"daily": ["missing"], "debug": [], "recovery": []},
                {"platform": [("wifi", "daily", "1")]},
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(DARWIN_CONFIG),
                    "generate",
                    "--profiles",
                    str(profiles_dir),
                    "--manifests",
                    str(manifests_dir),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL:", result.stderr)


class BootDarwinCrossCompileTest(unittest.TestCase):
    def _tools(self) -> tuple[str, str, str] | None:
        clang = shutil.which("clang") or shutil.which("clang-18")
        ld_lld = (
            shutil.which("ld.lld")
            or shutil.which("ld.lld-18")
            or shutil.which("lld")
        )
        nm_tool = shutil.which("llvm-nm") or shutil.which("nm")
        if not (clang and ld_lld and nm_tool):
            return None
        return clang, ld_lld, nm_tool

    def test_cross_compile_aarch64_none_elf_is_reproducible(self) -> None:
        tools = self._tools()
        if tools is None:
            self.skipTest("clang/ld.lld/nm for aarch64-none-elf not available")
        clang, ld_lld, nm_tool = tools
        env = dict(os.environ)
        env["CC"] = clang
        env["LD"] = ld_lld
        env["NM"] = nm_tool
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first"
            second = Path(tmp) / "second"
            for out_dir in (first, second):
                result = subprocess.run(
                    [str(DARWIN_BUILD), str(out_dir)],
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    msg=f"boot/darwin/build.sh failed:\n{result.stderr}",
                )
            output_names = (
                "darwin.o",
                "darwin_xnu.o",
                "darwin_arch_glue.o",
                "jump.o",
                "raphael_darwin.o",
            )
            for name in output_names:
                first_bytes = (first / name).read_bytes()
                second_bytes = (second / name).read_bytes()
                self.assertTrue(first_bytes, msg=f"{name} must not be empty")
                self.assertEqual(
                    first_bytes,
                    second_bytes,
                    msg=f"{name} must be deterministic across two builds",
                )
                is_64, is_le, e_type, e_machine = _elf_header(first / name)
                self.assertTrue(is_64 and is_le, msg=f"{name} must be ELF64 LE")
                self.assertEqual(e_type, 1, msg=f"{name} must be a relocatable object")
                self.assertEqual(e_machine, 183, msg=f"{name} must be AArch64")
            self.assertEqual(
                _undefined_symbols(nm_tool, first / "raphael_darwin.o"),
                set(),
                msg="combined boot/darwin object must not have undefined symbols",
            )
            jump_section = _elf_section_bytes(first / "jump.o", ".text.jump")
            self.assertEqual(
                struct.unpack(f"<{len(jump_section) // 4}I", jump_section),
                XNU_JUMP_ABI_WORDS,
                msg="jump.o must encode x0 = boot_args before branching to entry",
            )
            defined = _all_symbols(nm_tool, first / "raphael_darwin.o")
            for symbol in (
                "raphael_darwin_assemble_bootargs",
                "raphael_darwin_prepare",
                "raphael_darwin_prepare_fixed",
                "raphael_darwin_enter",
                "raphael_darwin_xnu_prepare",
                "raphael_darwin_xnu_prepare_fixed",
                "raphael_darwin_xnu_enter",
                "raphael_darwin_boot",
                "raphael_darwin_arch_jump_xnu",
            ):
                self.assertIn(symbol, defined, msg=f"missing symbol {symbol}")


if __name__ == "__main__":
    unittest.main()
