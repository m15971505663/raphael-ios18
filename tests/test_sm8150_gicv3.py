"""Host tests for the SM8150 GICv3 Group1 NS vtimer module on guard.

Guard-branch port of the T-M1-79 test (T-M1-80): the XNU patch lives in
core/0017 (vtimer PPI19 routing, exported from the guard series) and the
core/0018 exp46 draw probe rides on top of it. Defect classes these tests
catch (AGENTS rule 6):
- drift between the sm8150_gicv3.h board-default macros and
  boards/raphael/board.toml [gic] (single source of truth violations);
- missing/wrong module.json sources-exports-tests wiring or link_check
  drift (guard keeps kernel/subsystems/platform/manifest.toml unchanged);
- XNU patch series wiring regressions (series length/order, missing
  core/0017 or core/0018 patch or license, patches touching unexpected
  files, physical GIC addresses or private paths leaking into the XNU
  patch, the sleh_irq RAPHAEL INTID literal drifting from board.toml,
  dropped original USE_APPLEARMSMP / cdp->interrupt_handler branches, a
  core/0018 probe that is not a single sleh.c hunk or loses the cyan
  anchor constant, and byte drift in the pre-existing core/0001..0016
  patches);
- freestanding regressions in src/sm8150_gicv3.c (libc memset/memcpy or
  compiler-runtime division symbols appearing under -ffreestanding
  -fno-builtin, caught via nm -u);
- C-level behavioural regressions of the portable GICv3 state machine
  (host test_gicv3.c baseline) plus 4 real compiled-and-run C mutations
  that prove the suite fails on: wrong ISENABLER0 enable bit, removed
  ICENABLER0 clear-before-enable ordering, vacuous GICD_PIDR2
  architecture check, and a suppressed GICD_CTLR RWP poll timeout.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "platform"
MODULE_JSON = MODULE_DIR / "module.json"
MANIFEST = ROOT / "kernel" / "subsystems" / "platform" / "manifest.toml"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
PUBLIC_HEADER = MODULE_DIR / "include" / "sm8150_gicv3.h"
PORTABLE_SOURCE = MODULE_DIR / "src" / "sm8150_gicv3.c"
XNU_SOURCE = MODULE_DIR / "src" / "sm8150_gicv3_xnu.c"
HOST_TEST = MODULE_DIR / "tests" / "test_gicv3.c"
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
SERIES = PATCH_DIR / "series"
CORE0017_REL = "core/0017-route-sm8150-vtimer-ppi19-through-gicv3-group1-irq.patch"
CORE0018_REL = "core/0018-draw-guard-timer-irq-count-bars-for-exp46.patch"

LOADER = importlib.machinery.SourceFileLoader("raphael_check_gicv3", str(ROOT / "tools" / "check"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(check)

MACRO_RE = re.compile(r"#define\s+(SM8150_GICV3_[A-Z0-9_]+)\s+([^\s/]+)")

EXPECTED_BOARD_GIC = {
    "gicd_base": "0x17a00000",
    "gicd_size": "0x10000",
    "gicr_base": "0x17a60000",
    "gicr_size": "0x100000",
    "virtual_timer_intid": 19,
}
EXPECTED_BOARD_GIC_SOURCES = {
    "gicd_base": "linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:4366",
    "gicd_size": "linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:4366",
    "gicr_base": "linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:4367",
    "gicr_size": "linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:4367",
    "virtual_timer_intid": "linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:4604",
}
HEADER_BOARD_MACROS = {
    "gicd_base": "SM8150_GICV3_GICD_PA_DEFAULT",
    "gicd_size": "SM8150_GICV3_GICD_SIZE_DEFAULT",
    "gicr_base": "SM8150_GICV3_GICR_PA_DEFAULT",
    "gicr_size": "SM8150_GICV3_GICR_SIZE_DEFAULT",
    "virtual_timer_intid": "SM8150_GICV3_VTIMER_INTID_DEFAULT",
}

# Pre-existing guard patches that T-M1-80 must never touch byte-wise.
EXISTING_CORE_PATCH_RE = re.compile(
    r"^(000[1-9]|001[0-6])-[a-z0-9][a-z0-9-]*\.patch$"
)

# 4 real C mutations of src/sm8150_gicv3.c: each compiles cleanly (no
# syntax-error shortcuts) and must be caught by the unmodified host test.
MUTATIONS = [
    {
        "name": "isenabler_uses_ppi_index_bit",
        "old": "isenabler = 1u << cfg->vtimer_intid;",
        "new": "isenabler = 1u << (cfg->vtimer_intid - 16u);",
        "defect": "ISENABLER0 enables the PPI index bit (1u<<3) instead of "
        "the architectural INTID bit (1u<<19), so the vtimer PPI would "
        "never be enabled on real hardware",
    },
    {
        "name": "icenabler_clear_removed",
        "old": "    rc = sm8150_gicv3_write32(ops, ctx, gicr_pe_base_va,\n"
        "                              SM8150_GICV3_GICR_ICENABLER0_OFFSET,\n"
        "                              0xFFFFFFFFu);",
        "new": "    rc = 0;",
        "defect": "the ICENABLER0 clear-before-enable step disappears, "
        "leaving stale enabled/pending banked interrupts when the vtimer "
        "PPI is enabled last",
    },
    {
        "name": "pidr2_arch_check_vacuous",
        "old": "    if ((pidr2 & SM8150_GICV3_GICD_PIDR2_ARCH_MASK) !=\n"
        "        SM8150_GICV3_GICD_PIDR2_ARCH_GICV3) {",
        "new": "    if ((pidr2 & SM8150_GICV3_GICD_PIDR2_ARCH_MASK) != 0u) {",
        "defect": "the GICD_PIDR2 architecture check passes for any "
        "non-zero arch value, so a GICv2/GICv4 distributor would be "
        "blindly written with the Group1NS enable mask",
    },
    {
        "name": "rwp_poll_timeout_suppressed",
        "old": "            return SM8150_GICV3_ERR_RWP_TIMEOUT;",
        "new": "            return 0;",
        "defect": "the GICD_CTLR RWP poll reports success on timeout, so "
        "a stuck distributor would let boot continue before its writes "
        "are observable",
    },
]


def _compiler() -> str | None:
    return shutil.which("cc") or shutil.which("gcc")


def _macros(path: Path) -> dict[str, str]:
    return {
        name: value.strip()
        for name, value in MACRO_RE.findall(path.read_text(encoding="utf-8"))
    }


def _uint(text: str) -> int:
    value = text.strip()
    while value and value[-1] in "uUlL":
        value = value[:-1]
    return int(value, 0)


def _board_int(value: object) -> int:
    if isinstance(value, str):
        return int(value, 16)
    assert isinstance(value, int)
    return value


def _series_entries() -> list[str]:
    return [
        line.strip()
        for line in SERIES.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _patch_text(rel: str) -> str:
    return (PATCH_DIR / rel).read_text(encoding="utf-8")


def _patch_diff_paths(rel: str) -> set[str]:
    paths = set()
    for match in re.finditer(
        r"^diff --git a/(\S+) b/(\S+)$", _patch_text(rel), re.MULTILINE
    ):
        assert match.group(1) == match.group(2)
        paths.add(match.group(1))
    return paths


class BoardGicFactsTest(unittest.TestCase):
    """board.toml [gic] values, sources and validate_board_data health."""

    def setUp(self) -> None:
        self.data = tomllib.loads(BOARD.read_text(encoding="utf-8"))

    def test_gic_section_values_and_sources(self) -> None:
        self.assertIn("gic", self.data)
        for key, expected in EXPECTED_BOARD_GIC.items():
            self.assertEqual(self.data["gic"][key], expected)
        self.assertIn("sources", self.data["gic"])
        for key, expected in EXPECTED_BOARD_GIC_SOURCES.items():
            self.assertEqual(self.data["gic"]["sources"][key], expected)

    def test_validate_board_data_returns_no_errors(self) -> None:
        self.assertEqual(check.validate_board_data(self.data, ROOT), [])


class HeaderBoardSyncTest(unittest.TestCase):
    """sm8150_gicv3.h board-default macros must match board.toml [gic]."""

    def test_header_defaults_match_board(self) -> None:
        macros = _macros(PUBLIC_HEADER)
        for key, macro in HEADER_BOARD_MACROS.items():
            self.assertIn(macro, macros)
            self.assertEqual(
                _uint(macros[macro]),
                _board_int(EXPECTED_BOARD_GIC[key]),
                msg=f"{macro} drifted from board [gic].{key}",
            )

    def test_header_architecture_constants(self) -> None:
        macros = _macros(PUBLIC_HEADER)
        expected = {
            "SM8150_GICV3_GICD_CTLR_OFFSET": 0x0,
            "SM8150_GICV3_GICD_PIDR2_OFFSET": 0xFFE8,
            "SM8150_GICV3_GICD_CTLR_SET_GROUP1NS_MASK": 0x13,
            "SM8150_GICV3_GICD_CTLR_RWP_MASK": 0x80000000,
            "SM8150_GICV3_GICD_PIDR2_ARCH_MASK": 0xF0,
            "SM8150_GICV3_GICD_PIDR2_ARCH_GICV3": 0x30,
            "SM8150_GICV3_GICR_PE_STRIDE": 0x20000,
            "SM8150_GICV3_SGI_FRAME_OFFSET": 0x10000,
            "SM8150_GICV3_GICR_TYPER_OFFSET": 0x8,
            "SM8150_GICV3_GICR_TYPER_LAST_MASK": 0x10,
            "SM8150_GICV3_GICR_WAKER_OFFSET": 0x14,
            "SM8150_GICV3_GICR_WAKER_PROCESSORSLEEP": 0x2,
            "SM8150_GICV3_GICR_WAKER_CHILDRENASLEEP": 0x4,
            "SM8150_GICV3_GICR_IGROUPR0_OFFSET": 0x10080,
            "SM8150_GICV3_GICR_ISENABLER0_OFFSET": 0x10100,
            "SM8150_GICV3_GICR_ICENABLER0_OFFSET": 0x10180,
            "SM8150_GICV3_GICR_ICPENDR0_OFFSET": 0x10280,
            "SM8150_GICV3_GICR_IPRIORITYR0_OFFSET": 0x10400,
            "SM8150_GICV3_GICR_ICFGR1_OFFSET": 0x10C04,
            "SM8150_GICV3_WAKE_TIMEOUT_NS": 1000000000,
            "SM8150_GICV3_PRIO_BYTE": 0xA0,
            "SM8150_GICV3_PRIO_WORD": 0xA0A0A0A0,
            "SM8150_GICV3_SPURIOUS_INTID_MIN": 1020,
        }
        for name, value in expected.items():
            self.assertIn(name, macros)
            self.assertEqual(_uint(macros[name]), value, msg=name)


class ModuleWiringTest(unittest.TestCase):
    """module.json sources/exports/tests wiring (manifest stays untouched)."""

    def test_module_json_lists(self) -> None:
        import json

        data = json.loads(MODULE_JSON.read_text(encoding="utf-8"))
        self.assertEqual(
            data["sources"],
            [
                "src/sm8150_platform.c",
                "src/sm8150_platform_backend.c",
                "src/sm8150_gicv3.c",
                "src/sm8150_gicv3_xnu.c",
            ],
        )
        self.assertEqual(
            data["exports"],
            [
                "include/sm8150_platform.h",
                "include/sm8150_platform_backend.h",
                "include/sm8150_ram_guard.h",
                "include/sm8150_gicv3.h",
            ],
        )
        self.assertIn(
            {
                "name": "sm8150_gicv3_host",
                "sources": ["tests/test_gicv3.c", "src/sm8150_gicv3.c"],
            },
            data["tests"],
        )
        # link_check untouched (the kernel entry must not move).
        self.assertEqual(
            data["link_check"],
            {
                "symbol": "platform_reboot",
                "marker": "raphael-ios18-sm8150-platform-module",
            },
        )

    def test_guard_manifest_stays_untouched_and_files_exist(self) -> None:
        # Guard (T-M1-80) deliberately keeps manifest.toml unchanged: the C
        # host test is wired via module.json "tests" and this python module
        # is discovered from tests/ by the runner, so only file presence is
        # asserted here (no manifest host_tests entries).
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertNotIn(
            "drivers/soc/sm8150/platform/tests/test_gicv3.c",
            manifest.get("host_tests", []),
        )
        self.assertNotIn(
            "tests/test_sm8150_gicv3.py",
            manifest.get("host_tests", []),
        )
        self.assertTrue(HOST_TEST.is_file())
        self.assertTrue(Path(__file__).is_file())


class XnuCore0017PatchTest(unittest.TestCase):
    """core/0017 export, series wiring and clean-room content rules."""

    def test_series_has_22_entries_with_core0021_last(self) -> None:
        entries = _series_entries()
        self.assertEqual(len(entries), 22)
        self.assertEqual(entries[-5], CORE0017_REL)
        self.assertEqual(entries[-4], CORE0018_REL)
        self.assertEqual(
            entries[-3],
            "core/0019-register-raphael-boot-cpu-and-set-max-cpus.patch",
        )
        self.assertEqual(
            entries[-2],
            "core/0020-add-exp47-boot-cpu-and-timer-dual-count-guard-probes.patch",
        )
        self.assertEqual(entries[-1], "core/0021-add-built-in-libpthread-kernel-provider-for-raphael.patch")
        self.assertEqual(len(list(PATCH_DIR.glob("core/0017-*.patch"))), 1)
        self.assertEqual(len(list(PATCH_DIR.glob("core/0018-*.patch"))), 1)
        self.assertEqual(len(list(PATCH_DIR.glob("core/0019-*.patch"))), 1)
        self.assertEqual(len(list(PATCH_DIR.glob("core/0020-*.patch"))), 1)

    def test_patch_licenses(self) -> None:
        for rel in (CORE0017_REL, CORE0018_REL):
            license_text = (PATCH_DIR / (rel + ".license")).read_text(
                encoding="utf-8"
            )
            self.assertIn("SPDX-License-Identifier: APSL-2.0", license_text)

    def test_patch_diff_paths_are_exactly_two(self) -> None:
        self.assertEqual(
            _patch_diff_paths(CORE0017_REL),
            {"pexpert/arm/pe_fiq.c", "osfmk/arm64/sleh.c"},
        )

    def test_patch_has_no_physical_addresses_or_private_paths(self) -> None:
        text = _patch_text(CORE0017_REL)
        for forbidden in ("17a00000", "17a60000", "/home/", "/Users/"):
            self.assertNotIn(forbidden, text, msg=forbidden)

    def test_sleh_raphael_intid_matches_board(self) -> None:
        text = _patch_text(CORE0017_REL)
        intid = EXPECTED_BOARD_GIC["virtual_timer_intid"]
        self.assertIn(f"r_intid == {intid}u", text)
        # Original branches stay: Apple ARMSMP path and the generic
        # cdp->interrupt_handler fallback for non-RAPHAEL targets.
        self.assertIn("PE_handle_ext_interrupt();", text)
        self.assertIn("cdp->interrupt_handler(cdp->interrupt_target,", text)
        # The RAPHAEL IRQ branch never early-returns: it falls through to
        # the unchanged common entropy_collect()/epilogue tail (context
        # lines outside this patch).
        sleh_section = text.split("diff --git a/osfmk/arm64/sleh.c", 1)[1]
        sleh_section = sleh_section.split("\ndiff --git ", 1)[0]
        raphael_block = sleh_section.split("#elif defined(RAPHAEL)", 1)[1]
        raphael_block = raphael_block.split("\n #else", 1)[0]
        self.assertNotIn("return", raphael_block)

    def test_pe_fiq_raphael_branch_calls_module_entry(self) -> None:
        text = _patch_text(CORE0017_REL)
        self.assertIn("sm8150_gicv3_fiq_init", text)
        self.assertIn("#elif defined(RAPHAEL)", text)
        self.assertIn('panic("raphael: SM8150 GICv3 init failed', text)

    def test_existing_core_patches_byte_unchanged(self) -> None:
        listing = subprocess.run(
            [
                "git",
                "-C",
                str(ROOT),
                "ls-tree",
                "-r",
                "HEAD",
                "--",
                "kernel/patches/xnu-11215.81.4/core",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        blobs: dict[str, str] = {}
        for line in listing.splitlines():
            meta, _, path = line.partition("\t")
            _, otype, oid = meta.split()
            if otype == "blob":
                blobs[PurePosixPath(path).name] = oid
        checked = 0
        for name, oid in sorted(blobs.items()):
            if not EXISTING_CORE_PATCH_RE.fullmatch(name):
                continue
            blob = subprocess.run(
                ["git", "-C", str(ROOT), "cat-file", "blob", oid],
                capture_output=True,
                check=True,
            ).stdout
            self.assertEqual(
                (PATCH_DIR / "core" / name).read_bytes(),
                blob,
                msg=f"core/0001..0016 patch drifted: {name}",
            )
            checked += 1
        self.assertEqual(checked, 16)


class XnuCore0018PatchTest(unittest.TestCase):
    """core/0018 exp46 draw probe: single sleh.c hunk on top of core/0017."""

    def test_patch_diff_paths_are_exactly_sleh(self) -> None:
        self.assertEqual(
            _patch_diff_paths(CORE0018_REL),
            {"osfmk/arm64/sleh.c"},
        )

    def test_probe_symbols_and_cyan_anchor_present(self) -> None:
        text = _patch_text(CORE0018_REL)
        self.assertIn("raphael_guard_draw_timer_count", text)
        self.assertIn("sm8150_gicv3_timer_irq_count", text)
        self.assertIn("0xff00ffff", text)
        self.assertIn("phystokv(0x9c000000u)", text)
        self.assertIn("dc civac", text)

    def test_draw_call_right_after_eoi_in_intid19_branch(self) -> None:
        text = _patch_text(CORE0018_REL)
        self.assertIn(
            " \t\tsm8150_gicv3_irq_eoi(r_intid);\n"
            "+\t\traphael_guard_draw_timer_count(",
            text,
        )


class FreestandingObjectTest(unittest.TestCase):
    """sm8150_gicv3.o built with -ffreestanding -fno-builtin links nothing."""

    def test_no_undefined_symbols(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        if shutil.which("nm") is None:
            self.skipTest("nm not available")
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "sm8150_gicv3.o"
            built = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-fno-builtin",
                    "-ffreestanding",
                    "-O2",
                    "-I",
                    str(MODULE_DIR / "include"),
                    "-c",
                    str(PORTABLE_SOURCE),
                    "-o",
                    str(obj),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                built.returncode,
                0,
                msg=f"freestanding compile failed:\n{built.stderr}",
            )
            undefined = subprocess.run(
                ["nm", "-u", str(obj)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            self.assertEqual(
                undefined.strip(),
                "",
                msg=f"unexpected undefined symbols: {undefined!r}",
            )


class HostCTestTest(unittest.TestCase):
    """The portable state machine passes its host test_gicv3.c suite."""

    def test_baseline_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            exe = work / "sm8150_gicv3_host"
            built = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    f"-I{MODULE_DIR / 'include'}",
                    str(HOST_TEST),
                    str(PORTABLE_SOURCE),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                built.returncode,
                0,
                msg=f"host test compile failed:\n{built.stderr}",
            )
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(
                run.returncode,
                0,
                msg=f"host test failed:\n{run.stdout}\n{run.stderr}",
            )
            self.assertIn("all checks passed", run.stdout)


class Gicv3MutationTest(unittest.TestCase):
    """Real compiled-and-run C mutations; each must fail the host suite."""

    def _run_mutation(self, old: str, new: str) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        text = PORTABLE_SOURCE.read_text(encoding="utf-8")
        self.assertEqual(
            text.count(old),
            1,
            msg=f"mutation target not unique in {PORTABLE_SOURCE.name}",
        )
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mutated = work / PORTABLE_SOURCE.name
            mutated.write_text(text.replace(old, new, 1), encoding="utf-8")
            exe = work / "mutant"
            built = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    f"-I{MODULE_DIR / 'include'}",
                    str(HOST_TEST),
                    str(mutated),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(
                built.returncode,
                0,
                msg=f"mutant must compile cleanly:\n{built.stderr}",
            )
            try:
                run = subprocess.run(
                    [str(exe)], capture_output=True, text=True, timeout=10
                )
                self.assertNotEqual(
                    run.returncode,
                    0,
                    msg="mutant must fail the host test suite",
                )
            except subprocess.TimeoutExpired:
                # A mutant that loops forever after losing its poll budget
                # is equally caught: the suite refuses to pass it.
                pass

    def test_mutation_isenabler_uses_ppi_index_bit(self) -> None:
        self._run_mutation(
            MUTATIONS[0]["old"], MUTATIONS[0]["new"]
        )

    def test_mutation_icenabler_clear_removed(self) -> None:
        self._run_mutation(MUTATIONS[1]["old"], MUTATIONS[1]["new"])

    def test_mutation_pidr2_arch_check_vacuous(self) -> None:
        self._run_mutation(MUTATIONS[2]["old"], MUTATIONS[2]["new"])

    def test_mutation_rwp_poll_timeout_suppressed(self) -> None:
        self._run_mutation(MUTATIONS[3]["old"], MUTATIONS[3]["new"])


class XnuGlueSourceTest(unittest.TestCase):
    """The XNU glue stays compilable and carries the exported entry points."""

    def test_exports_three_entries_and_guards_arm64(self) -> None:
        text = XNU_SOURCE.read_text(encoding="utf-8")
        for symbol in (
            "int sm8150_gicv3_fiq_init(void)",
            "uint32_t sm8150_gicv3_irq_ack(void)",
            "void sm8150_gicv3_irq_eoi(uint32_t intid)",
            "uint32_t sm8150_gicv3_timer_irq_count(void)",
            'extern uint64_t ml_io_map(uint64_t phys_addr, uint64_t size);',
            "#if defined(__aarch64__) || defined(__arm64__)",
        ):
            self.assertIn(symbol, text)


if __name__ == "__main__":
    unittest.main()
