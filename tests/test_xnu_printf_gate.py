#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""T-M1-58: contract and C model/mutation gates for core/0009-defer-printf.patch.

What this catches:
- series or license drift, or patch touching files other than printf.c
- missing STARTUP_SUB_OSLOG gate, missing replay guard, or unbounded early copy
- model logic drifting away from the exported patch body
- early calls reaching os_log/console before OSLOG is ready, replay running
  more than once, or over-capacity writes corrupting trailing guard bytes
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PD = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
PATCH_REL = "core/0009-defer-printf.patch"
PATCH_PATH = PD / PATCH_REL
LICENSE_PATH = PD / (PATCH_REL + ".license")
TARGET_REL = "osfmk/kern/printf.c"

HARNESS_PREFIX = r'''#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#define PRINTF_EARLY_CAP (16384u)
#define PRINTF_EARLY_FMT_CAP (512u)
/* osfmk/kern/startup.h: STARTUP_SUB_NONE = 0, OSLOG is the 12th subsystem */
#define STARTUP_SUB_NONE 0u
#define STARTUP_SUB_KPRINTF 4u
#define STARTUP_SUB_OSLOG 12u

static unsigned int startup_phase;

static struct {
	char buf[PRINTF_EARLY_CAP];
	unsigned char guard[64];
} printf_early_storage;
#define printf_early_buf (printf_early_storage.buf)

static char printf_early_fmt_buf[PRINTF_EARLY_FMT_CAP];
static unsigned int printf_early_fmt_len;
static unsigned int printf_early_used;
static unsigned int printf_early_dropped;
static unsigned int printf_early_done;

static void
printf_early_fmt_putc(char c)
{
	if (printf_early_fmt_len < PRINTF_EARLY_FMT_CAP - 1u) {
		printf_early_fmt_buf[printf_early_fmt_len] = c;
		printf_early_fmt_len++;
	}
}

static void
_doprnt_log(const char *fmt, va_list *argp, void (*putc)(char), int radix)
{
	char line[1024];
	unsigned int i;
	(void)radix;
	if (vsnprintf(line, sizeof(line), fmt, *argp) < 0) {
		return;
	}
	for (i = 0; line[i] != '\0'; i++) {
		putc(line[i]);
	}
}

static char console_out[65536];
static unsigned int console_len;
static char oslog_out[65536];
static unsigned int oslog_len;
static unsigned int os_log_calls;

static void
console_write_unbuffered(char c)
{
	if (console_len < sizeof(console_out)) {
		console_out[console_len] = c;
		console_len++;
	}
}

#define CHECK(cond, code) do { \
	if (!(cond)) { \
		fprintf(stderr, "check failed line %d: %s\n", __LINE__, #cond); \
		return (code); \
	} \
} while (0)

static int
vprintf_internal_model(const char *fmt, va_list ap_in, void *caller)
{
	(void)caller;
'''

HARNESS_SUFFIX = r'''
	if (fmt != NULL) {
		int n;
		unsigned int produced;
		unsigned int avail;
		va_list ap;
		va_copy(ap, ap_in);
		n = vsnprintf(oslog_out + oslog_len,
		    sizeof(oslog_out) - oslog_len, fmt, ap);
		va_end(ap);
		avail = (unsigned int)sizeof(oslog_out) - oslog_len;
		produced = (n > 0) ? (unsigned int)n : 0u;
		oslog_len += (produced >= avail) ? (avail - 1u) : produced;
		os_log_calls++;
	}
	return 0;
}

static int
vprintf_model(const char *fmt, ...)
{
	va_list ap;
	int ret;
	va_start(ap, fmt);
	ret = vprintf_internal_model(fmt, ap, NULL);
	va_end(ap);
	return ret;
}

static int
run_scenarios(void)
{
	unsigned int used_before;
	char saved[1024];
	unsigned int i;
	const char expected_replay[] = "early 7\nbanner\n";
	const char expected_early[] = "early 7\0banner\0";
	char payload[420];

	/* Scenario 1: below STARTUP_SUB_OSLOG buffers without os_log/console. */
	startup_phase = STARTUP_SUB_KPRINTF;
	vprintf_model("early %d", 7);
	vprintf_model("banner");
	CHECK(os_log_calls == 0u, 10);
	CHECK(console_len == 0u, 11);
	CHECK(printf_early_used == sizeof(expected_early) - 1u, 12);
	CHECK(memcmp(printf_early_buf, expected_early, printf_early_used) == 0, 13);

	/* Scenario 2: exact STARTUP_SUB_OSLOG replays once then passes through. */
	startup_phase = STARTUP_SUB_OSLOG;
	used_before = printf_early_used;
	memcpy(saved, printf_early_buf, sizeof(saved));
	vprintf_model("post %d\n", 1);
	CHECK(os_log_calls == 1u, 20);
	CHECK(strcmp(oslog_out, "post 1\n") == 0, 21);
	CHECK(console_len == sizeof(expected_replay) - 1u, 22);
	CHECK(memcmp(console_out, expected_replay, console_len) == 0, 23);
	CHECK(printf_early_done == 1u, 24);

	vprintf_model("post second\n");
	CHECK(os_log_calls == 2u, 25);
	CHECK(console_len == sizeof(expected_replay) - 1u, 26);
	CHECK(printf_early_used == used_before, 27);
	CHECK(memcmp(printf_early_buf, saved, sizeof(saved)) == 0, 28);

	/* Scenario 3: over-capacity writes preserve sentinel and count drops. */
	memset(printf_early_buf, 0, PRINTF_EARLY_CAP);
	for (i = 0; i < (unsigned int)sizeof(printf_early_storage.guard); i++) {
		printf_early_storage.guard[i] = 0xA5u;
	}
	printf_early_used = 0u;
	printf_early_dropped = 0u;
	printf_early_done = 0u;
	startup_phase = STARTUP_SUB_NONE;
	os_log_calls = 0u;
	memset(payload, 'A', sizeof(payload) - 1u);
	payload[sizeof(payload) - 1u] = '\0';
	for (int round = 0; round < 60; round++) {
		vprintf_model("%s-%d", payload, round);
	}
	CHECK(os_log_calls == 0u, 30);
	CHECK(printf_early_dropped > 0u, 31);
	CHECK(printf_early_used <= PRINTF_EARLY_CAP, 32);
	for (i = 0; i < (unsigned int)sizeof(printf_early_storage.guard); i++) {
		CHECK(printf_early_storage.guard[i] == 0xA5u, 33);
	}

	printf("PRINTF_MODEL_OK\n");
	return 0;
}

int
main(void)
{
	return run_scenarios();
}
'''


def _patch_text() -> str:
    return PATCH_PATH.read_text(encoding="utf-8")


def _added_lines(patch_text: str) -> list[str]:
    return [
        line[1:]
        for line in patch_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]


def _logic_lines_from_patch() -> list[str]:
    patch_lines = _patch_text().splitlines()
    start_marker = (
        "+\tif (printf_early_done == 0 && startup_phase >= STARTUP_SUB_OSLOG) {"
    )
    starts = [i for i, line in enumerate(patch_lines) if line == start_marker]
    if len(starts) != 1:
        raise AssertionError(f"expected 1 replay start anchor, got {len(starts)}")
    logic: list[str] = []
    for line in patch_lines[starts[0] :]:
        if not line.startswith("+") or line.startswith("+++"):
            break
        logic.append(line[1:])
    while logic and logic[-1] == "":
        logic.pop()
    if not logic:
        raise AssertionError("patch adds no vprintf_internal body logic lines")
    return logic


def _build_model_c_source() -> str:
    return HARNESS_PREFIX + "\n".join(_logic_lines_from_patch()) + "\n" + HARNESS_SUFFIX


def _compile_c(src: Path, exe: Path) -> subprocess.CompletedProcess[str]:
    cc = os.environ.get("CC", "cc")
    return subprocess.run(
        [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)],
        capture_output=True,
        text=True,
        timeout=60,
    )


class XnuPrintfGateTests(unittest.TestCase):
    def test_patch_contract(self) -> None:
        series_lines = [
            line.strip()
            for line in (PD / "series").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(len(series_lines), 10)
        self.assertEqual(series_lines.count(PATCH_REL), 1)
        self.assertEqual(series_lines[-1], PATCH_REL)
        self.assertIn("SPDX-License-Identifier", LICENSE_PATH.read_text(encoding="utf-8"))

        text = _patch_text()
        diff_headers = [
            line for line in text.splitlines() if line.startswith("diff --git ")
        ]
        self.assertEqual(
            diff_headers, [f"diff --git a/{TARGET_REL} b/{TARGET_REL}"]
        )
        plus_targets = [
            line for line in text.splitlines() if line.startswith("+++ ")
        ]
        self.assertEqual(plus_targets, [f"+++ b/{TARGET_REL}"])

        added_text = "\n".join(_added_lines(text))
        for needle in (
            "#include <kern/startup.h>",
            "STARTUP_SUB_OSLOG",
            "startup_phase",
            "printf_early_buf",
            "printf_early_dropped",
            "printf_early_done = 1u;",
            "PRINTF_EARLY_CAP",
            "console_write_unbuffered",
            "_doprnt_log(",
            "printf_early_fmt_putc",
            "fmt != NULL",
        ):
            self.assertIn(needle, added_text)
        self.assertNotIn("os_log", added_text)
        self.assertNotIn("kprintf(", added_text)
        self.assertNotIn("libkern/libkern.h", added_text)

    def test_model_logic_matches_patch(self) -> None:
        logic = _logic_lines_from_patch()
        joined = "\n".join(logic)
        # Every logic line must be verbatim in the exported patch diff.
        for line in logic:
            self.assertIn("+" + line if line else "+", _patch_text().splitlines())
        for needle in (
            "if (printf_early_done == 0 && startup_phase >= STARTUP_SUB_OSLOG) {",
            "\t\tprintf_early_done = 1u;",
            "if (startup_phase < STARTUP_SUB_OSLOG && fmt != NULL) {",
            "\t\t_doprnt_log(fmt, &early_ap, printf_early_fmt_putc, 16);",
            "\t\tva_copy(early_ap, ap_in);",
            "\t\tva_end(early_ap);",
            "\t\tif (len + 1u <= remain) {",
            "\t\t\tprintf_early_dropped++;",
        ):
            self.assertIn(needle, joined)
        added = _added_lines(_patch_text())
        self.assertIn("#define PRINTF_EARLY_CAP (16384u)", added)
        self.assertIn("#define PRINTF_EARLY_FMT_CAP (512u)", added)
        # Staging putc helper in model must also match patch verbatim.
        for needle in (
            "static void",
            "printf_early_fmt_putc(char c)",
            "{",
            "\tif (printf_early_fmt_len < PRINTF_EARLY_FMT_CAP - 1u) {",
            "\t\tprintf_early_fmt_buf[printf_early_fmt_len] = c;",
            "\t\tprintf_early_fmt_len++;",
            "\t}",
            "}",
        ):
            self.assertIn(needle, added)

    def test_c_model_behavior(self) -> None:
        """Compile and run model; honors PRINTF_MODEL_SRC for child mutation runs."""
        env_override = os.environ.get("PRINTF_MODEL_SRC")
        if env_override:
            source = Path(env_override).read_text(encoding="utf-8")
        else:
            source = _build_model_c_source()
        with tempfile.TemporaryDirectory(prefix="printf-model-") as tmp:
            src = Path(tmp) / "model.c"
            exe = Path(tmp) / "model"
            src.write_text(source, encoding="utf-8")
            comp = _compile_c(src, exe)
            self.assertEqual(
                comp.returncode, 0, f"model compile failed: {comp.stderr}"
            )
            self.assertEqual(comp.stderr, "", f"compiler warnings: {comp.stderr}")
            run = subprocess.run(
                [str(exe)], capture_output=True, text=True, timeout=30
            )
            self.assertEqual(
                run.returncode,
                0,
                f"model run failed rc={run.returncode}: "
                f"{run.stdout}\n{run.stderr}",
            )
            self.assertIn("PRINTF_MODEL_OK", run.stdout)
        log_dir = os.environ.get("PRINTF_GATE_LOG_DIR")
        if log_dir:
            Path(log_dir).mkdir(parents=True, exist_ok=True)
            (Path(log_dir) / "model-c-behavior.log").write_text(
                "compile rc=0 warnings=0\nrun rc=0\n" + run.stdout,
                encoding="utf-8",
            )

    def test_c_model_mutations(self) -> None:
        base = _build_model_c_source()
        mutations = [
            (
                "early_guard_false",
                "\tif (startup_phase < STARTUP_SUB_OSLOG && fmt != NULL) {",
                "\tif (printf_early_done > 0u && startup_phase < STARTUP_SUB_OSLOG && fmt != NULL) {",
            ),
            (
                "replay_once_flag_removed",
                "\t\tprintf_early_done = 1u;\n",
                "",
            ),
            (
                "capacity_bound_bypassed",
                "\t\tif (len + 1u <= remain) {",
                "\t\tif (len + 1u <= remain || len > 0u) {",
            ),
            (
                "newline_append_inverted",
                "\t\t\tif (printf_early_buf[pos - 1] != '\\n') {",
                "\t\t\tif (printf_early_buf[pos - 1] == '\\n') {",
            ),
        ]
        child_target = (
            "tests.test_xnu_printf_gate."
            f"{self.__class__.__name__}.test_c_model_behavior"
        )
        log_dir = os.environ.get("PRINTF_GATE_LOG_DIR")
        for idx, (name, old, new) in enumerate(mutations, start=1):
            with self.subTest(mutation=name):
                self.assertEqual(base.count(old), 1, f"non-unique anchor {old!r}")
                mutated = base.replace(old, new, 1)
                with tempfile.TemporaryDirectory(prefix="printf-mut-") as tmp:
                    root = Path(tmp)
                    pkg_dir = root / "pkg"
                    pkg_dir.mkdir()
                    src = pkg_dir / "model.c"
                    src.write_text(mutated, encoding="utf-8")
                    pre_exe = root / "precheck-model"
                    comp = _compile_c(src, pre_exe)
                    self.assertEqual(
                        comp.returncode,
                        0,
                        f"mutant {name} failed to compile: {comp.stderr}",
                    )
                    self.assertEqual(
                        comp.stderr, "", f"mutant {name} warnings: {comp.stderr}"
                    )

                    child_env = {
                        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                        "PYTHONPATH": str(ROOT),
                        "PRINTF_MODEL_SRC": str(src),
                        "TMPDIR": "/tmp",
                        "LANG": "C.UTF-8",
                        "LC_ALL": "C.UTF-8",
                        "PYTHONDONTWRITEBYTECODE": "1",
                    }
                    child = subprocess.run(
                        [sys.executable, "-m", "unittest", child_target],
                        cwd=str(pkg_dir),
                        env=child_env,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    combined = child.stdout + child.stderr
                    self.assertNotEqual(
                        child.returncode,
                        0,
                        f"mutant {name} unexpectedly passed model gate:\n{combined}",
                    )
                    self.assertTrue(
                        any(
                            token in combined
                            for token in ("FAILED", "AssertionError", "Error")
                        ),
                        f"mutant {name} child lacked failure indicator:\n{combined}",
                    )
                    if log_dir:
                        log_path = Path(log_dir) / f"mutation-{idx}-{name}.log"
                        log_path.parent.mkdir(parents=True, exist_ok=True)
                        log_path.write_text(
                            f"mutation={name}\n"
                            f"compile rc={comp.returncode} warnings={len(comp.stderr)}\n"
                            f"child rc={child.returncode}\n"
                            f"--- child stdout ---\n{child.stdout}\n"
                            f"--- child stderr ---\n{child.stderr}\n",
                            encoding="utf-8",
                        )


if __name__ == "__main__":
    unittest.main()
