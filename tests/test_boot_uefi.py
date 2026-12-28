"""Host tests for T-M1-07 boot/uefi minimal environment.

These tests catch:
  - memory-map merge/alignment/overflow/overlap/query defects and stale
    output pointers/structs on failure;
  - device path malformed length/terminator/UTF-16 parsing defects;
  - handle duplicate-protocol/capacity/output leakage defects;
  - block-device bounds/argument checks and swallowed backend errors;
  - FAT16/FAT32 geometry, directory/LFN/cluster-chain validation, bad image,
    truncation, capacity and block-error-propagation defects;
  - console/input/timer/runtime callback validation and error propagation;
  - libc dependencies in freestanding boot/uefi sources, non-reproducible
    aarch64-none-elf cross-compilation or undefined linked symbols;
  - source mutations that disable the critical checks must make the C host
    tests fail.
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
UEFI_DIR = ROOT / "boot" / "uefi"
UEFI_INCLUDE = UEFI_DIR / "include"
UEFI_SRC = UEFI_DIR / "src"
UEFI_TEST = UEFI_DIR / "tests" / "test_uefi.c"
UEFI_RUN_TESTS = UEFI_DIR / "run_tests.sh"
UEFI_BUILD = UEFI_DIR / "build.sh"

SOURCES = [
    "uefi_mem.c",
    "uefi_memory.c",
    "uefi_device_path.c",
    "uefi_handle.c",
    "uefi_block.c",
    "uefi_fat.c",
    "uefi_console.c",
    "uefi_input.c",
    "uefi_timer.c",
    "uefi_runtime.c",
]
INCLUDE_FLAGS = [
    f"-I{ROOT / 'boot' / 'common' / 'include'}",
    f"-I{UEFI_INCLUDE}",
]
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
        *INCLUDE_FLAGS,
    ]


def _compile_object(compiler: str, source: Path, output: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [compiler, *_base_flags(), "-c", str(source), "-o", str(output)],
        capture_output=True,
        text=True,
    )


def _compile_and_run(
    include_dirs: list[Path],
    sources: list[Path],
    output: Path,
) -> subprocess.CompletedProcess:
    compiler = _compiler()
    assert compiler is not None
    cmd = [
        compiler,
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O2",
        "-fno-builtin",
        *[f"-I{d}" for d in include_dirs],
        *[str(s) for s in sources],
        "-o",
        str(output),
    ]
    built = subprocess.run(cmd, capture_output=True, text=True)
    if built.returncode != 0:
        return built
    return subprocess.run([str(output)], capture_output=True, text=True)


def _undefined_symbols(nm_tool: str, path: Path) -> set[str]:
    result = subprocess.run(
        [nm_tool, "--undefined-only", str(path)],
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


class BootUefiCTest(unittest.TestCase):
    def test_c_uefi_host_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = _compile_and_run(
                [ROOT / "boot" / "common" / "include", UEFI_INCLUDE],
                [UEFI_SRC / name for name in SOURCES] + [UEFI_TEST],
                work / "uefi_host",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"uefi_host must pass:\n{result.stderr}",
            )
            self.assertIn("uefi_host: PASS", result.stdout)

    def test_standalone_script_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["CC"] = compiler
            result = subprocess.run(
                [str(UEFI_RUN_TESTS), tmp],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"boot/uefi/run_tests.sh must pass:\n{result.stderr}",
            )
            self.assertIn("uefi_host: PASS", result.stdout)
            self.assertTrue((Path(tmp) / "uefi_host").is_file())

    def test_freestanding_sources_have_no_libc_includes(self) -> None:
        files = sorted(UEFI_INCLUDE.glob("*.h")) + sorted(UEFI_SRC.glob("*.c"))
        self.assertTrue(files, msg="boot/uefi sources must exist")
        for path in files:
            text = path.read_text(encoding="utf-8")
            includes = ANGLE_INCLUDE_RE.findall(text)
            disallowed = [name for name in includes if name not in ALLOWED_ANGLE_INCLUDES]
            self.assertEqual(
                disallowed,
                [],
                msg=f"{path.relative_to(ROOT)} includes disallowed headers: {disallowed}",
            )

    def _build_mutation_base(self, compiler: str, work: Path) -> tuple[dict[str, Path], Path]:
        objects: dict[str, Path] = {}
        for name in SOURCES:
            obj = work / f"{Path(name).stem}.o"
            built = _compile_object(compiler, UEFI_SRC / name, obj)
            self.assertEqual(
                built.returncode,
                0,
                msg=f"base source compile failed for {name}:\n{built.stderr}",
            )
            objects[name] = obj
        test_obj = work / "test_uefi.o"
        built = _compile_object(compiler, UEFI_TEST, test_obj)
        self.assertEqual(
            built.returncode,
            0,
            msg=f"test source compile failed:\n{built.stderr}",
        )
        return objects, test_obj

    def _run_mutation(
        self,
        compiler: str,
        work: Path,
        objects: dict[str, Path],
        test_obj: Path,
        source_name: str,
        target: str,
        replacement: str,
        defect: str,
    ) -> None:
        source_path = UEFI_SRC / source_name
        source = source_path.read_text(encoding="utf-8")
        self.assertEqual(
            source.count(target),
            1,
            msg=f"mutation target not unique in {source_name}: {defect}",
        )
        mutated = work / f"mutated_{Path(source_name).stem}.c"
        mutated.write_text(source.replace(target, replacement, 1), encoding="utf-8")
        mutated_obj = work / f"mutated_{Path(source_name).stem}.o"
        built = _compile_object(compiler, mutated, mutated_obj)
        self.assertEqual(
            built.returncode,
            0,
            msg=f"mutated source must still compile ({defect}):\n{built.stderr}",
        )
        all_objects = [
            mutated_obj if name == source_name else objects[name] for name in SOURCES
        ]
        exe = work / f"uefi_mutated_{Path(source_name).stem}"
        linked = subprocess.run(
            [compiler, *[str(obj) for obj in all_objects], str(test_obj), "-o", str(exe)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            linked.returncode,
            0,
            msg=f"mutated link failed ({defect}):\n{linked.stderr}",
        )
        result = subprocess.run([str(exe)], capture_output=True, text=True)
        self.assertNotEqual(
            result.returncode,
            0,
            msg=f"uefi_host must fail when {defect}",
        )
        self.assertIn("FAIL:", result.stderr)

    def test_memory_map_mutations_fail(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        cases = [
            (
                "uefi_memory.c",
                "            if (current.base == previous_end &&\n"
                "                current.kind == previous->kind &&\n"
                "                current.attributes == previous->attributes) {\n",
                "            if (current.base == previous_end &&\n"
                "                current.kind == previous->kind &&\n"
                "                current.attributes == previous->attributes &&\n"
                "                previous->size == 0u) {\n",
                "adjacent compatible regions are not merged",
            ),
            (
                "uefi_memory.c",
                "        if ((source->base & ((uint64_t)UEFI_PAGE_SIZE - 1u)) != 0u ||\n"
                "            (source->size & ((uint64_t)UEFI_PAGE_SIZE - 1u)) != 0u) {\n",
                "        if ((source->base & ((uint64_t)UEFI_PAGE_SIZE - 1u)) != 0u &&\n"
                "            (source->size & ((uint64_t)UEFI_PAGE_SIZE - 1u)) != 0u &&\n"
                "            source->size == 1u) {\n",
                "unaligned page base/size is accepted",
            ),
            (
                "uefi_memory.c",
                "            if (current.base < previous_end) {\n"
                "                return UEFI_ERR_OVERLAP;\n"
                "            }\n",
                "            if (current.base < previous_end && current.size == 0u) {\n"
                "                return UEFI_ERR_OVERLAP;\n"
                "            }\n",
                "overlapping memory regions are accepted",
            ),
            (
                "uefi_memory.c",
                "        if (base >= region->base &&\n"
                "            (base - region->base) <= (region->size - size)) {\n",
                "        if (base >= region->base &&\n"
                "            ((base - region->base) <= (region->size - size) ||\n"
                "             size <= region->size)) {\n",
                "memory query accepts a range crossing the region end",
            ),
            (
                "uefi_memory.c",
                "    if (!memory_map_valid(map)) {\n"
                "        return UEFI_ERR_CORRUPT;\n"
                "    }\n"
                "    for (index = 0; index < map->region_count; index++) {\n",
                "    if (!memory_map_valid(map)) {\n"
                "        return UEFI_ERR_CORRUPT;\n"
                "    }\n"
                "    *out_region = NULL;\n"
                "    for (index = 0; index < map->region_count; index++) {\n",
                "memory query leaks/clears output pointer before failing",
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            objects, test_obj = self._build_mutation_base(compiler, work)
            for source_name, target, replacement, defect in cases:
                with self.subTest(defect=defect):
                    self._run_mutation(
                        compiler, work, objects, test_obj, source_name,
                        target, replacement, defect,
                    )

    def test_device_path_handle_block_mutations_fail(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        cases = [
            (
                "uefi_device_path.c",
                "            if (type != UEFI_DEVICE_PATH_TYPE_END ||\n"
                "                sub_type != UEFI_DEVICE_PATH_SUBTYPE_END ||\n"
                "                length != UEFI_DEVICE_PATH_NODE_HEADER_SIZE ||\n"
                "                offset + UEFI_DEVICE_PATH_NODE_HEADER_SIZE != size) {\n",
                "            if (type != UEFI_DEVICE_PATH_TYPE_END ||\n"
                "                sub_type != UEFI_DEVICE_PATH_SUBTYPE_END ||\n"
                "                length != UEFI_DEVICE_PATH_NODE_HEADER_SIZE ||\n"
                "                (offset + UEFI_DEVICE_PATH_NODE_HEADER_SIZE != size &&\n"
                "                 size == 0u)) {\n",
                "trailing bytes after the end node are accepted",
            ),
            (
                "uefi_handle.c",
                "        if (handle_guid_equal(&entry->protocols[index].guid, guid)) {\n"
                "            return UEFI_ERR_ALREADY_EXISTS;\n"
                "        }\n",
                "        if (handle_guid_equal(&entry->protocols[index].guid, guid) &&\n"
                "            interface == NULL) {\n"
                "            return UEFI_ERR_ALREADY_EXISTS;\n"
                "        }\n",
                "duplicate protocol GUID on a handle is accepted",
            ),
            (
                "uefi_block.c",
                "    if (lba >= device->block_count ||\n"
                "        (uint64_t)count > device->block_count - lba) {\n"
                "        return UEFI_ERR_OUT_OF_BOUNDS;\n"
                "    }\n",
                "    if (lba >= device->block_count && count == 0u) {\n"
                "        return UEFI_ERR_OUT_OF_BOUNDS;\n"
                "    }\n",
                "out-of-bounds block read reaches the backend",
            ),
            (
                "uefi_block.c",
                "    status = device->read_blocks(device->context, lba, count, buffer);\n"
                "    if (status != UEFI_OK) {\n"
                "        return status;\n"
                "    }\n"
                "    return UEFI_OK;\n",
                "    status = device->read_blocks(device->context, lba, count, buffer);\n"
                "    (void)status;\n"
                "    return UEFI_OK;\n",
                "block backend error is swallowed",
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            objects, test_obj = self._build_mutation_base(compiler, work)
            for source_name, target, replacement, defect in cases:
                with self.subTest(defect=defect):
                    self._run_mutation(
                        compiler, work, objects, test_obj, source_name,
                        target, replacement, defect,
                    )

    def test_fat_mutations_fail(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        cases = [
            (
                "    if (boot[510] != 0x55u || boot[511] != 0xaau) {\n"
                "        return UEFI_ERR_CORRUPT;\n"
                "    }\n",
                "    if (boot[510] != 0x55u && boot[511] != 0xaau &&\n"
                "        boot[510] == 0u) {\n"
                "        return UEFI_ERR_CORRUPT;\n"
                "    }\n",
                "bad FAT boot signature is accepted",
            ),
            (
                "    if (cluster_count64 < (uint64_t)FAT_TYPE16_MIN_CLUSTERS) {\n"
                "        return UEFI_ERR_UNSUPPORTED;\n"
                "    }\n",
                "    if (cluster_count64 < (uint64_t)FAT_TYPE16_MIN_CLUSTERS &&\n"
                "        cluster_count64 == 0u) {\n"
                "        return UEFI_ERR_UNSUPPORTED;\n"
                "    }\n",
                "FAT12 cluster range is accepted as FAT16",
            ),
            (
                "    if (info.size > capacity) {\n"
                "        return UEFI_ERR_BUFFER_TOO_SMALL;\n"
                "    }\n",
                "    if (info.size > capacity && capacity == 0u) {\n"
                "        return UEFI_ERR_BUFFER_TOO_SMALL;\n"
                "    }\n",
                "too-small file buffer capacity check is disabled",
            ),
            (
                "        if (eoc) {\n"
                "            if (steps < needed_clusters) {\n"
                "                return UEFI_ERR_CORRUPT;\n"
                "            }\n"
                "            return UEFI_OK;\n"
                "        }\n",
                "        if (eoc) {\n"
                "            if (steps < needed_clusters && needed_clusters == 0u) {\n"
                "                return UEFI_ERR_CORRUPT;\n"
                "            }\n"
                "            return UEFI_OK;\n"
                "        }\n",
                "truncated cluster chain validation is disabled",
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            objects, test_obj = self._build_mutation_base(compiler, work)
            for target, replacement, defect in cases:
                with self.subTest(defect=defect):
                    self._run_mutation(
                        compiler, work, objects, test_obj, "uefi_fat.c",
                        target, replacement, defect,
                    )


class BootUefiCrossCompileTest(unittest.TestCase):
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
                    [str(UEFI_BUILD), str(out_dir)],
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    msg=f"boot/uefi/build.sh failed:\n{result.stderr}",
                )
            output_names = [f"{Path(name).stem}.o" for name in SOURCES]
            output_names.append("raphael_uefi.o")
            for name in output_names:
                first_bytes = (first / name).read_bytes()
                second_bytes = (second / name).read_bytes()
                self.assertTrue(first_bytes, msg=f"{name} must not be empty")
                self.assertEqual(
                    first_bytes,
                    second_bytes,
                    msg=f"{name} must be deterministic across two builds",
                )
            for name in output_names:
                is_64, is_le, e_type, e_machine = _elf_header(first / name)
                self.assertTrue(is_64 and is_le, msg=f"{name} must be ELF64 LE")
                self.assertEqual(e_type, 1, msg=f"{name} must be a relocatable object")
                self.assertEqual(e_machine, 183, msg=f"{name} must be AArch64")
            self.assertEqual(
                _undefined_symbols(nm_tool, first / "raphael_uefi.o"),
                set(),
                msg="combined boot/uefi object must not have undefined symbols",
            )
            defined = _all_symbols(nm_tool, first / "raphael_uefi.o")
            for symbol in (
                "uefi_memory_map_build",
                "uefi_memory_map_find_region",
                "uefi_device_path_validate",
                "uefi_device_path_file_path",
                "uefi_handle_register",
                "uefi_handle_locate_protocol",
                "uefi_block_read",
                "uefi_fat_mount",
                "uefi_fat_lookup",
                "uefi_fat_read_file",
                "uefi_console_puts",
                "uefi_input_poll",
                "uefi_timer_now_ms",
                "uefi_runtime_init",
            ):
                self.assertIn(symbol, defined, msg=f"missing symbol {symbol}")


if __name__ == "__main__":
    unittest.main()
