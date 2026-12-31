"""Host tests for the vendored ArmSmmu4KPaged MIT core (T-M3-PRE-05).

These tests catch:
  - ORIGIN.toml or license drift: missing/unknown vendored files, wrong
    commit/url/spdx/upstream-origin fields, non-empty local_modifications,
    sha256 mismatch against the vendored bytes, or a missing/edited MIT
    license text;
  - host-ABI/XNU link hazards: compiling every vendored C file with the
    kernel-style flags (-fno-builtin -fno-stack-protector -Wall -Wextra
    -Werror) must leave zero undefined symbols under nm -u;
  - C contract regressions in drivers/soc/sm8150/gpu-core/tests/
    test_arm_smmu4k_paged.c;
  - source mutations that drop execute PXN/UXN bits, shift the write-back
    AttrIndx bit, remove run physical alignment validation, skip reserve
    rollback release, remove unmap expected-attribute validation, or break
    the TLBIVAL page-plan threshold boundary; each mutation must compile
    with rc 0 and make the C test exit non-zero with the matching FAIL check.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "gpu-core"
INCLUDE_DIR = MODULE_DIR / "include"
VENDOR_CORE = MODULE_DIR / "src" / "arm_smmu4k" / "ArmSmmu4KPaged.c"
TEST_SRC = MODULE_DIR / "tests" / "test_arm_smmu4k_paged.c"
ORIGIN = MODULE_DIR / "ORIGIN.toml"
LICENSE_FILE = MODULE_DIR / "ARM_SMMU4K_LICENSE.txt"
PINS = ROOT / "pins" / "gpu-userland.toml"
FLAGS = [
    "-std=c11",
    "-O2",
    "-fno-builtin",
    "-fno-stack-protector",
    "-Wall",
    "-Wextra",
    "-Werror",
]

TURNIPMETAL_URL = "https://github.com/yzddmr6/TurnipMetal"
TURNIPMETAL_COMMIT = "c84ebbe5011923757825a0e3c980fcba08983913"
UPSTREAM_ORIGIN_REPO = "https://github.com/UniXNU/ArmSmmu4K"
UPSTREAM_ORIGIN_COMMIT = "3ba92451bd44bb742d11758fbfcd3a446ecad685"
EXPECTED_LICENSE_SHA256 = (
    "7a730b868c1ff986cdfc210a7b140ab4e0a31bf7db1d15db901427973efaa70f"
)
EXPECTED_VENDOR_PATHS = (
    "include/ArmSmmu4K.h",
    "include/ArmSmmu4KPaged.h",
    "src/arm_smmu4k/ArmSmmu4KPaged.c",
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

MUTATIONS = (
    (
        "leaf_execute_pxn_uxn_bit_removed",
        "    if(!(a->permissions&ArmSmmu4KExecute))attrs|=UINT64_C(3)<<53;\n",
        "    if(!(a->permissions&ArmSmmu4KExecute))attrs|=UINT64_C(1)<<53;\n",
        "leaf_execute_clears_pxn_uxn",
    ),
    (
        "leaf_writeback_attr_index_bit_shifted",
        "    if(a->writeback)attrs|=1u<<2;\n",
        "    if(a->writeback)attrs|=1u<<3;\n",
        "leaf_writeback_sets_attr_index_1",
    ),
    (
        "run_physical_alignment_check_removed",
        "        if(x->runs->run(x->runs->cookie,x->offset,&p,&b) || !b || ((p|b)&(PAGE-1)))return 1;\n",
        "        if(x->runs->run(x->runs->cookie,x->offset,&p,&b) || !b)return 1;\n",
        "map_rejects_unaligned_run_physical",
    ),
    (
        "reserve_rollback_release_skipped",
        "            s->pages.release(s->pages.cookie,at,page);--s->counters.reserved;at=next;\n",
        "            --s->counters.reserved;at=next;\n",
        "reserve_failure_rolls_back_allocated_pages",
    ),
    (
        "unmap_expected_attrs_check_removed",
        "            if((entry&3)!=3 || (expect && (entry&~PA_MASK)!=bits))return ArmSmmu4KStateMismatch;\n",
        "            if((entry&3)!=3)return ArmSmmu4KStateMismatch;\n"
        "            (void)expect;(void)bits;\n",
        "unmap_rejects_attribute_mismatch",
    ),
    (
        "tlb_page_limit_boundary_off_by_one",
        "    else if(x->leaves<=ArmSmmu4KPagedTlbPageLimit) {\n",
        "    else if(x->leaves<ArmSmmu4KPagedTlbPageLimit) {\n",
        "tlb_plan_pages_at_exact_limit_512",
    ),
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def vendor_paths(module_dir: Path) -> list[str]:
    """Discover every vendored ArmSmmu4K source/header under a module dir."""
    found: list[str] = []
    include_dir = module_dir / "include"
    if include_dir.is_dir():
        for path in sorted(include_dir.glob("ArmSmmu4K*.h")):
            if path.is_file():
                found.append(path.relative_to(module_dir).as_posix())
    arm_dir = module_dir / "src" / "arm_smmu4k"
    if arm_dir.is_dir():
        for path in sorted(arm_dir.rglob("*")):
            if path.is_file() and path.suffix in (".c", ".h"):
                found.append(path.relative_to(module_dir).as_posix())
    return sorted(set(found))


def verify_origin(module_dir: Path, expected_commit: str) -> list[str]:
    """Return every ORIGIN/license/vendor integrity error for a module dir."""
    errors: list[str] = []
    origin_path = module_dir / "ORIGIN.toml"
    if not origin_path.is_file():
        return [f"missing {origin_path.name}"]
    try:
        data = tomllib.loads(origin_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report any parse failure
        return [f"invalid ORIGIN.toml: {exc}"]

    if data.get("schema_version") != 1:
        errors.append("ORIGIN.toml: schema_version must be integer 1")
    if data.get("license_file") != "ARM_SMMU4K_LICENSE.txt":
        errors.append("ORIGIN.toml: license_file must be ARM_SMMU4K_LICENSE.txt")

    files = data.get("files")
    if not isinstance(files, list) or not files:
        errors.append("ORIGIN.toml: [[files]] must be a non-empty array of tables")
        entries: dict[str, dict] = {}
    else:
        entries = {}
        for index, entry in enumerate(files):
            where = f"ORIGIN.toml: files[{index}]"
            if not isinstance(entry, dict):
                errors.append(f"{where}: must be a table")
                continue
            rel = entry.get("path")
            if not isinstance(rel, str) or not rel.strip():
                errors.append(f"{where}: path must be a non-empty string")
                continue
            if rel in entries:
                errors.append(f"{where}: duplicate path {rel!r}")
                continue
            entries[rel] = entry
            origin_file = entry.get("origin_file")
            if not isinstance(origin_file, str) or not origin_file.strip():
                errors.append(f"{where} ({rel}): origin_file must be a non-empty string")
            elif origin_file != f"kernel/ArmSmmu4K/{Path(rel).name}":
                errors.append(
                    f"{where} ({rel}): unexpected origin_file {origin_file!r}"
                )
            if entry.get("url") != TURNIPMETAL_URL:
                errors.append(
                    f"{where} ({rel}): url must be {TURNIPMETAL_URL!r}"
                )
            if entry.get("commit") != expected_commit:
                errors.append(
                    f"{where} ({rel}): commit {entry.get('commit')!r} does not match "
                    f"pins/gpu-userland.toml [turnipmetal].commit {expected_commit!r}"
                )
            if entry.get("spdx") != "MIT":
                errors.append(f"{where} ({rel}): spdx must be 'MIT'")
            if entry.get("local_modifications") != []:
                errors.append(
                    f"{where} ({rel}): local_modifications must be an empty list"
                )
            sha = entry.get("sha256")
            if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
                errors.append(f"{where} ({rel}): sha256 must be 64 lowercase hex")
                sha = None
            path = module_dir / rel
            if not path.is_file():
                errors.append(f"{where} ({rel}): missing vendored file {rel}")
                continue
            actual = sha256_file(path)
            if sha is not None and sha != actual:
                errors.append(
                    f"sha256 mismatch for {rel}: ORIGIN={sha} disk={actual}"
                )
            raw = path.read_bytes()
            if not raw.startswith(b"/* SPDX-License-Identifier: MIT */"):
                errors.append(f"{rel}: first line must keep upstream MIT SPDX header")
            if rel == "include/ArmSmmu4K.h":
                if entry.get("upstream_origin_repo") != UPSTREAM_ORIGIN_REPO:
                    errors.append(
                        f"{where} ({rel}): upstream_origin_repo must be "
                        f"{UPSTREAM_ORIGIN_REPO!r}"
                    )
                if entry.get("upstream_origin_commit") != UPSTREAM_ORIGIN_COMMIT:
                    errors.append(
                        f"{where} ({rel}): upstream_origin_commit must be "
                        f"{UPSTREAM_ORIGIN_COMMIT!r}"
                    )
            elif rel in ("include/ArmSmmu4KPaged.h", "src/arm_smmu4k/ArmSmmu4KPaged.c"):
                if entry.get("origin_note") != "authored in TurnipMetal per NOTICE:35-38":
                    errors.append(
                        f"{where} ({rel}): origin_note must record NOTICE:35-38 "
                        "TurnipMetal authorship"
                    )

    discovered = set(vendor_paths(module_dir))
    listed = set(entries)
    if discovered != listed:
        missing = sorted(discovered - listed)
        extra = sorted(listed - discovered)
        if missing:
            errors.append(f"ORIGIN.toml: missing vendored file entries: {missing}")
        if extra:
            errors.append(f"ORIGIN.toml: entries without vendored files: {extra}")
    if listed and listed != set(EXPECTED_VENDOR_PATHS):
        errors.append(
            f"unexpected vendored path set {sorted(listed)}; expected "
            f"{list(EXPECTED_VENDOR_PATHS)}"
        )

    license_path = module_dir / "ARM_SMMU4K_LICENSE.txt"
    if not license_path.is_file():
        errors.append("missing ARM_SMMU4K_LICENSE.txt")
    else:
        license_text = license_path.read_text(encoding="utf-8")
        license_sha = sha256_file(license_path)
        if license_sha != EXPECTED_LICENSE_SHA256:
            errors.append(
                f"license sha256 mismatch: disk={license_sha} expected="
                f"{EXPECTED_LICENSE_SHA256}"
            )
        for needle in (
            "MIT License",
            "Copyright (c) 2026 ArmSmmu4K contributors",
            "Permission is hereby granted, free of charge",
        ):
            if needle not in license_text:
                errors.append(f"ARM_SMMU4K_LICENSE.txt missing {needle!r}")
    return errors


class GpuSmmu4kImportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        for name in ("cc", "gcc", "clang"):
            found = shutil.which(name)
            if found:
                cls.cc = found
                break
        else:
            raise AssertionError("no host C compiler found (tried cc, gcc, clang)")
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        cls.pins_commit = pins["turnipmetal"]["commit"]
        cls.pins_archive_sha256 = pins["turnipmetal"]["archive_sha256"]

    def _compile_object(self, source: Path, obj: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                self.cc,
                *FLAGS,
                f"-I{INCLUDE_DIR}",
                "-c",
                str(source),
                "-o",
                str(obj),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def _compile_binary(self, source: Path, binary: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                self.cc,
                *FLAGS,
                f"-I{INCLUDE_DIR}",
                str(TEST_SRC),
                str(source),
                "-o",
                str(binary),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def _run(self, binary: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(binary)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_origin_toml_and_license_integrity(self) -> None:
        self.assertEqual(self.pins_commit, TURNIPMETAL_COMMIT)
        self.assertEqual(
            self.pins_archive_sha256,
            "dfe0b02f0c47c5a4ac8c8b3a3b7aeda0a3896e586a4b2760b9de40fdf73cc607",
        )
        self.assertEqual(verify_origin(MODULE_DIR, self.pins_commit), [])
        origin = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        self.assertEqual(origin["schema_version"], 1)
        self.assertEqual(origin["license_file"], "ARM_SMMU4K_LICENSE.txt")
        self.assertEqual(
            sorted(entry["path"] for entry in origin["files"]),
            sorted(EXPECTED_VENDOR_PATHS),
        )
        self.assertTrue(VENDOR_CORE.is_file())
        self.assertIn(
            "Permission is hereby granted, free of charge",
            LICENSE_FILE.read_text(encoding="utf-8"),
        )

    def test_origin_and_hash_negative_cases_fail(self) -> None:
        for rel in EXPECTED_VENDOR_PATHS:
            with self.subTest(tampered="vendor-bytes", path=rel):
                with tempfile.TemporaryDirectory(prefix="gpu-smmu4k-origin-") as tmp:
                    copy = Path(tmp) / "gpu-core"
                    shutil.copytree(MODULE_DIR, copy)
                    target = copy / rel
                    target.write_bytes(target.read_bytes() + b"\n")
                    errors = verify_origin(copy, self.pins_commit)
                    self.assertTrue(errors, f"tampering {rel} was not detected")
                    self.assertTrue(
                        any("sha256 mismatch" in e and rel in e for e in errors),
                        errors,
                    )
        cases = (
            (
                "commit-mismatch",
                TURNIPMETAL_COMMIT,
                "0" * 40,
                "commit",
            ),
            (
                "spdx-mismatch",
                'spdx = "MIT"',
                'spdx = "BSD-2-Clause-Patent"',
                "spdx",
            ),
            (
                "local-modification",
                "local_modifications = []",
                'local_modifications = ["changed"]',
                "local_modifications",
            ),
        )
        for name, old, new, needle in cases:
            with self.subTest(tampered=name):
                with tempfile.TemporaryDirectory(prefix="gpu-smmu4k-origin-") as tmp:
                    copy = Path(tmp) / "gpu-core"
                    shutil.copytree(MODULE_DIR, copy)
                    origin_path = copy / "ORIGIN.toml"
                    text = origin_path.read_text(encoding="utf-8")
                    self.assertGreaterEqual(text.count(old), 1)
                    origin_path.write_text(text.replace(old, new), encoding="utf-8")
                    errors = verify_origin(copy, self.pins_commit)
                    self.assertTrue(errors, f"{name} was not detected")
                    self.assertTrue(any(needle in e for e in errors), errors)

    def test_vendored_objects_have_no_undefined_symbols(self) -> None:
        nm = shutil.which("llvm-nm") or shutil.which("nm")
        self.assertIsNotNone(nm, "no nm tool available")
        c_sources = [rel for rel in vendor_paths(MODULE_DIR) if rel.endswith(".c")]
        self.assertEqual(c_sources, ["src/arm_smmu4k/ArmSmmu4KPaged.c"])
        with tempfile.TemporaryDirectory(prefix="gpu-smmu4k-nm-") as tmp:
            for rel in c_sources:
                with self.subTest(source=rel):
                    obj = Path(tmp) / (Path(rel).stem + ".o")
                    compile_cp = self._compile_object(MODULE_DIR / rel, obj)
                    self.assertEqual(
                        compile_cp.returncode,
                        0,
                        f"compile failed:\n{compile_cp.stderr}",
                    )
                    symbols = subprocess.run(
                        [str(nm), "-u", str(obj)],
                        cwd=str(ROOT),
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    self.assertEqual(symbols.returncode, 0, symbols.stderr)
                    self.assertEqual(
                        symbols.stdout.strip(),
                        "",
                        f"vendored object has undefined symbols:\n{symbols.stdout}",
                    )

    def test_c_contract_passes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gpu-smmu4k-baseline-") as tmp:
            binary = Path(tmp) / "test_arm_smmu4k_paged"
            compile_cp = self._compile_binary(VENDOR_CORE, binary)
            self.assertEqual(
                compile_cp.returncode,
                0,
                f"baseline compile failed:\n{compile_cp.stderr}",
            )
            run_cp = self._run(binary)
            self.assertEqual(
                run_cp.returncode,
                0,
                f"baseline test failed:\nstdout={run_cp.stdout}\nstderr={run_cp.stderr}",
            )
            self.assertIn("arm_smmu4k_paged: ok (", run_cp.stdout)

    def test_source_mutations_fail_named_checks(self) -> None:
        original = VENDOR_CORE.read_text(encoding="utf-8")
        self.assertGreaterEqual(len(MUTATIONS), 5)
        for name, old, new, expected_check in MUTATIONS:
            with self.subTest(mutation=name):
                self.assertEqual(
                    original.count(old), 1, f"{name}: mutation anchor is not unique"
                )
                with tempfile.TemporaryDirectory(prefix="gpu-smmu4k-mutation-") as tmp:
                    work = Path(tmp)
                    mutated = work / "ArmSmmu4KPaged.c"
                    mutated.write_text(original.replace(old, new, 1), encoding="utf-8")
                    binary = work / "test_arm_smmu4k_paged_mutated"
                    compile_cp = self._compile_binary(mutated, binary)
                    self.assertEqual(
                        compile_cp.returncode,
                        0,
                        f"{name}: mutated source failed to compile:\n{compile_cp.stderr}",
                    )
                    run_cp = self._run(binary)
                    output = run_cp.stdout + run_cp.stderr
                    self.assertNotEqual(
                        run_cp.returncode, 0, f"{name}: mutation survived:\n{output}"
                    )
                    self.assertIn(
                        f"FAIL {expected_check}",
                        output,
                        f"{name}: wrong check failed:\n{output}",
                    )


if __name__ == "__main__":
    unittest.main()
