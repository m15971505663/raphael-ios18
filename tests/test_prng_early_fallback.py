# SPDX-License-Identifier: BSD-2-Clause-Patent
"""T-M1-75: host tests for read_random/write_random pre-PRNG fallback."""

from __future__ import annotations

import pathlib
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
PATCH_REL = (
    "core/0012-make-read-random-and-write-random-safe-before-prng-install.patch"
)
PATCH_PATH = PATCH_DIR / PATCH_REL
LICENSE_PATH = PATCH_PATH.with_name(PATCH_PATH.name + ".license")
SERIES_PATH = PATCH_DIR / "series"
TARGET_PATH = "osfmk/prng/prng_random.c"
SUBJECT = "core: make read_random and write_random safe before PRNG install"
EXPECTED_SERIES = [
    "link/0001-add-external-module-object-link-hook.patch",
    "core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch",
    "core/0002-add-built-in-apple-oss-hfs-filesystem.patch",
    "core/0003-bind-read-only-ufs-root-to-hfs-mount.patch",
    "core/0004-start-usb-glue-before-root-mount.patch",
    "core/0005-enable-read-write-hfs-root-with-flush-durability.patch",
    "core/0006-expose-boot-metadata-from-chosen-for-health-marker.patch",
    "core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch",
    "core/0008-defer-kprintf.patch",
    "core/0009-gate-pre-oslog-vprintf-on-guard-experiment-branch.patch",
    "core/0010-expand-arm-vm-init-early-l3-window-by-one-twig.patch",
    "core/0011-add-software-crypto-functions-runtime-and-registration.patch",
    "core/0012-make-read-random-and-write-random-safe-before-prng-install.patch",
    "core/0013-builtin-trust-runtime-interfaces.patch",
    "core/0014-add-bsd-init-stage-trace-probes-for-guard.patch",
    "core/0015-builtin-platform-expert-personality.patch",
    "core/0016-add-pe-lockdown-and-expert-start-probes-for-guard.patch",
    "core/0017-route-sm8150-vtimer-ppi19-through-gicv3-group1-irq.patch",
    "core/0018-draw-guard-timer-irq-count-bars-for-exp46.patch",
    "core/0019-register-raphael-boot-cpu-and-set-max-cpus.patch",
    "core/0020-add-exp47-boot-cpu-and-timer-dual-count-guard-probes.patch",
    "core/0021-add-built-in-libpthread-kernel-provider-for-raphael.patch",
]
CLANG_FLAGS = ["clang", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror"]

# Unmodified tail of write_random() in the pinned XNU source. The default
# 3-line diff context in core/0011 stops after the SHA256_CTX declaration, so
# the harness appends this pinned tail to the hunk-derived function prefix.
WRITE_RANDOM_TAIL = """\
\t/* hash the input to minimize the time we need to hold the lock */
\tSHA256_Init(&ctx);
\tSHA256_Update(&ctx, buffer, numbytes);
\tSHA256_Final(seed, &ctx);

\tprng_funcs.reseed(prng_ctx, sizeof(seed), seed);
\tcc_clear(sizeof(seed), seed);

\treturn 0;
}"""

HARNESS_PREFIX = r"""#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned int u_int;

#define SHA256_DIGEST_LENGTH 32
typedef struct SHA256_CTX {
	int dummy;
} SHA256_CTX;

struct cckprng_funcs {
	void (*refresh)(void *ctx);
	void (*generate)(void *ctx, int cpu, size_t nbytes, uint8_t *buf);
	void (*reseed)(void *ctx, size_t nbytes, uint8_t *seed);
};

static int prng_ready = 0;
static void *prng_ctx = NULL;
static struct cckprng_funcs prng_funcs = { NULL, NULL, NULL };

static int mock_erandom_init = 0;
static int mock_erandom_calls = 0;
static int mock_erandom_before_init = 0;
static size_t mock_erandom_bytes = 0;
static int mock_registered_generate_calls = 0;
static int mock_refresh_calls = 0;
static int mock_reseed_calls = 0;

__attribute__((unused)) uint64_t
early_random(void)
{
	if (!mock_erandom_init) {
		mock_erandom_init = 1;
	}
	return 0x9e3779b97f4a7c15ULL;
}

static __attribute__((unused)) void
read_erandom_generate(void *buf, size_t nbytes)
{
	uint8_t *bytes = buf;

	mock_erandom_calls++;
	if (!mock_erandom_init) {
		mock_erandom_before_init = 1;
	}
	mock_erandom_bytes += nbytes;
	for (size_t i = 0; i < nbytes; i++) {
		bytes[i] = (uint8_t)(0xA5u ^ (uint8_t)(i * 131u + (size_t)mock_erandom_calls));
	}
}

static __attribute__((unused)) void
read_random_generate(uint8_t *buffer, size_t numbytes)
{
	mock_registered_generate_calls++;
	for (size_t i = 0; i < numbytes; i++) {
		buffer[i] = (uint8_t)0x3Cu;
	}
}

static void
SHA256_Init(SHA256_CTX *ctx)
{
	(void)ctx;
}

static void
SHA256_Update(SHA256_CTX *ctx, const void *data, size_t len)
{
	(void)ctx;
	(void)data;
	(void)len;
}

static void
SHA256_Final(void *md, SHA256_CTX *ctx)
{
	(void)ctx;
	memset(md, 0, SHA256_DIGEST_LENGTH);
}

static void
cc_clear(size_t nbytes, void *data)
{
	memset(data, 0, nbytes);
}

static void
mock_refresh(void *ctx)
{
	(void)ctx;
	mock_refresh_calls++;
}

static void
mock_generate(void *ctx, int cpu, size_t nbytes, uint8_t *buf)
{
	(void)ctx;
	(void)cpu;
	(void)nbytes;
	(void)buf;
}

static void
mock_reseed(void *ctx, size_t nbytes, uint8_t *seed)
{
	(void)ctx;
	(void)nbytes;
	(void)seed;
	mock_reseed_calls++;
}
"""

HARNESS_SUFFIX = r"""
static int
scenario_a(void)
{
	static const size_t sizes[] = { 0, 1, 4, 64, 4096, 70000 };
	uint8_t *buf;
	const size_t max_size = 70000;

	prng_ready = 0;
	prng_ctx = NULL;
	prng_funcs.refresh = NULL;
	prng_funcs.generate = NULL;
	prng_funcs.reseed = NULL;

	buf = malloc(max_size + 16);
	if (buf == NULL) {
		printf("FAIL malloc\n");
		return 1;
	}
	for (size_t idx = 0; idx < sizeof(sizes) / sizeof(sizes[0]); idx++) {
		size_t size = sizes[idx];
		int before_calls = mock_erandom_calls;

		memset(buf, 0xEE, max_size);
		read_random(buf, (u_int)size);
		if (mock_erandom_init != 1) {
			printf("FAIL read_random erandom_init size=%zu\n", size);
			free(buf);
			return 1;
		}
		if (mock_erandom_before_init != 0) {
			printf("FAIL read_random erandom_not_initialized size=%zu\n", size);
			free(buf);
			return 1;
		}
		if (mock_erandom_calls != before_calls + 1) {
			printf("FAIL read_random erandom_calls size=%zu got=%d\n",
			    size, mock_erandom_calls - before_calls);
			free(buf);
			return 1;
		}
		if (mock_registered_generate_calls != 0) {
			printf("FAIL read_random registered_generate_calls size=%zu\n", size);
			free(buf);
			return 1;
		}
		for (size_t i = 0; i < size; i++) {
			uint8_t expected = (uint8_t)(0xA5u ^ (uint8_t)(i * 131u + (size_t)mock_erandom_calls));
			if (buf[i] != expected) {
				printf("FAIL read_random pattern size=%zu offset=%zu\n", size, i);
				free(buf);
				return 1;
			}
		}
	}
	if (mock_erandom_bytes != 0 + 1 + 4 + 64 + 4096 + 70000) {
		printf("FAIL read_random erandom_bytes got=%zu\n", mock_erandom_bytes);
		free(buf);
		return 1;
	}
	memset(buf, 0, 16);
	int rc = write_random(buf, 16);
	if (rc != -1) {
		printf("FAIL write_random fail-closed rc=%d\n", rc);
		free(buf);
		return 1;
	}
	free(buf);
	printf("SCENARIO_A_OK\n");
	return 0;
}

static int
scenario_b(void)
{
	uint8_t buf[64];
	int erandom_before = mock_erandom_calls;

	prng_ready = 1;
	prng_ctx = (void *)0x1234;
	prng_funcs.refresh = mock_refresh;
	prng_funcs.generate = mock_generate;
	prng_funcs.reseed = mock_reseed;
	mock_refresh_calls = 0;
	mock_registered_generate_calls = 0;
	mock_reseed_calls = 0;

	memset(buf, 0, sizeof(buf));
	read_random(buf, 8);
	if (mock_refresh_calls != 1) {
		printf("FAIL registered refresh_calls got=%d\n", mock_refresh_calls);
		return 1;
	}
	if (mock_registered_generate_calls <= 0) {
		printf("FAIL registered generate_calls got=%d\n",
		    mock_registered_generate_calls);
		return 1;
	}
	if (mock_erandom_calls != erandom_before) {
		printf("FAIL registered used_erandom\n");
		return 1;
	}
	int rc = write_random(buf, 16);
	if (rc != 0) {
		printf("FAIL registered write_random rc=%d\n", rc);
		return 1;
	}
	if (mock_reseed_calls != 1) {
		printf("FAIL registered reseed_calls got=%d\n", mock_reseed_calls);
		return 1;
	}
	printf("SCENARIO_B_OK\n");
	return 0;
}

int
main(int argc, char **argv)
{
	if (argc != 2) {
		printf("FAIL args\n");
		return 2;
	}
	if (strcmp(argv[1], "scenario_a") == 0) {
		return scenario_a();
	}
	if (strcmp(argv[1], "scenario_b") == 0) {
		return scenario_b();
	}
	printf("FAIL unknown scenario\n");
	return 2;
}
"""


def _patch_text() -> str:
    return PATCH_PATH.read_text(encoding="utf-8")


def _diff_paths(text: str) -> set[str]:
    paths: set[str] = set()
    for line in text.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            assert len(parts) == 4, line
            assert parts[2].startswith("a/") and parts[3].startswith("b/"), line
            assert parts[2][2:] == parts[3][2:], line
            paths.add(parts[2][2:])
    return paths


def _hunk_new_lines(text: str) -> list[list[str]]:
    hunks: list[list[str]] = []
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("@@ "):
            if current is not None:
                hunks.append(current)
            current = []
        elif current is not None:
            if line.startswith("+") and not line.startswith("+++"):
                current.append(line[1:])
            elif line.startswith(" "):
                current.append(line[1:])
            elif line.startswith("-"):
                continue
            elif line.startswith("diff --git "):
                hunks.append(current)
                current = None
    if current is not None:
        hunks.append(current)
    return hunks


def _hunk_old_lines(text: str) -> list[list[str]]:
    hunks: list[list[str]] = []
    current: list[str] | None = None
    for line in text.splitlines():
        if line.startswith("@@ "):
            if current is not None:
                hunks.append(current)
            current = []
        elif current is not None:
            if line.startswith("+") and not line.startswith("+++"):
                continue
            elif line.startswith("-") and not line.startswith("---"):
                current.append(line[1:])
            elif line.startswith(" "):
                current.append(line[1:])
            elif line.startswith("diff --git "):
                hunks.append(current)
                current = None
    if current is not None:
        hunks.append(current)
    return hunks


def _extract_function(lines: list[str], name: str) -> str:
    start: int | None = None
    for idx, line in enumerate(lines):
        if line.startswith(name + "("):
            start = idx
            if idx > 0 and lines[idx - 1].strip() and not lines[idx - 1].rstrip().endswith(";"):
                start = idx - 1
            break
    if start is None:
        raise AssertionError(f"function {name} not found")
    depth = 0
    seen_open = False
    out: list[str] = []
    for line in lines[start:]:
        out.append(line)
        for ch in line:
            if ch == "{":
                depth += 1
                seen_open = True
            elif ch == "}":
                depth -= 1
        if seen_open and depth == 0:
            return "\n".join(out)
    raise AssertionError(f"unbalanced function {name}")


def _extract_new_functions(text: str) -> tuple[str, str]:
    new_hunks = _hunk_new_lines(text)
    if len(new_hunks) != 2:
        raise AssertionError(f"expected 2 hunks, got {len(new_hunks)}")
    read_fn = _extract_function(new_hunks[0], "read_random")
    write_lines = list(new_hunks[1])
    while write_lines and not write_lines[-1].strip():
        write_lines.pop()
    prefix = "\n".join(write_lines)
    if "SHA256_CTX ctx;" not in prefix:
        raise AssertionError("write_random hunk prefix unexpected")
    write_fn = prefix + "\n" + WRITE_RANDOM_TAIL
    if write_fn.count("{") != write_fn.count("}"):
        raise AssertionError("write_random reconstruction unbalanced")
    return read_fn, write_fn


def _extract_old_functions(text: str) -> tuple[str, str]:
    old_hunks = _hunk_old_lines(text)
    if len(old_hunks) != 2:
        raise AssertionError(f"expected 2 hunks, got {len(old_hunks)}")
    read_fn = _extract_function(old_hunks[0], "read_random")
    write_lines = list(old_hunks[1])
    while write_lines and not write_lines[-1].strip():
        write_lines.pop()
    write_fn = "\n".join(write_lines) + "\n" + WRITE_RANDOM_TAIL
    if write_fn.count("{") != write_fn.count("}"):
        raise AssertionError("old write_random reconstruction unbalanced")
    return read_fn, write_fn


def _build_and_run(
    directory: pathlib.Path,
    read_fn: str,
    write_fn: str,
    mode: str,
) -> tuple[int, str, str]:
    source = HARNESS_PREFIX + "\n" + read_fn + "\n\n" + write_fn + "\n" + HARNESS_SUFFIX
    src_path = directory / "harness.c"
    bin_path = directory / "harness"
    src_path.write_text(source, encoding="utf-8")
    cp = subprocess.run(
        [*CLANG_FLAGS, str(src_path), "-o", str(bin_path)],
        capture_output=True,
        text=True,
    )
    if cp.returncode != 0:
        raise AssertionError(f"harness compile failed: {cp.stderr}")
    run = subprocess.run([str(bin_path), mode], capture_output=True, text=True)
    return run.returncode, run.stdout, run.stderr


class PrngEarlyFallbackTest(unittest.TestCase):
    """Catches NULL prng_funcs.refresh/generate/reseed calls before PRNG install."""

    def test_patch_contract_and_series(self) -> None:
        text = _patch_text()
        self.assertEqual(_diff_paths(text), {TARGET_PATH})
        self.assertEqual(text.count("diff --git "), 1)
        subject_lines: list[str] = []
        for line in text.splitlines():
            if line.startswith("Subject: "):
                subject_lines = [line[len("Subject: "):]]
            elif subject_lines and line.startswith(" "):
                subject_lines.append(line.strip())
            elif subject_lines:
                break
        self.assertEqual(" ".join(subject_lines), f"[PATCH] {SUBJECT}")
        self.assertIn("if (!prng_ready) {", text)
        self.assertIn("read_erandom_generate(buffer, (size_t)numbytes);", text)
        license_text = LICENSE_PATH.read_text(encoding="utf-8")
        self.assertIn("SPDX-License-Identifier: APSL-2.0", license_text)
        series = [
            line.strip()
            for line in SERIES_PATH.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(series, EXPECTED_SERIES)
        self.assertEqual(series.count(PATCH_REL), 1)

    def test_extracted_new_functions_pass_scenarios(self) -> None:
        read_fn, write_fn = _extract_new_functions(_patch_text())
        self.assertIn("if (!prng_ready) {", read_fn)
        self.assertIn("if (!prng_ready) {", write_fn)
        self.assertIn("(void)early_random();", read_fn)
        self.assertIn("return -1;", write_fn)
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = pathlib.Path(tmp)
            rc_a, out_a, err_a = _build_and_run(tmpdir, read_fn, write_fn, "scenario_a")
            self.assertEqual(rc_a, 0, f"stdout={out_a} stderr={err_a}")
            self.assertIn("SCENARIO_A_OK", out_a)
            rc_b, out_b, err_b = _build_and_run(tmpdir, read_fn, write_fn, "scenario_b")
            self.assertEqual(rc_b, 0, f"stdout={out_b} stderr={err_b}")
            self.assertIn("SCENARIO_B_OK", out_b)

    def test_old_functions_fail_before_fix(self) -> None:
        old_read, old_write = _extract_old_functions(_patch_text())
        self.assertNotIn("if (!prng_ready)", old_read)
        self.assertNotIn("if (!prng_ready)", old_write)
        self.assertIn("prng_funcs.refresh(prng_ctx);", old_read)
        with tempfile.TemporaryDirectory() as tmp:
            rc_a, out_a, _ = _build_and_run(
                pathlib.Path(tmp), old_read, old_write, "scenario_a"
            )
            self.assertNotEqual(rc_a, 0, f"old code unexpectedly passed: {out_a}")

    def test_mutation_negative_cases(self) -> None:
        read_fn, write_fn = _extract_new_functions(_patch_text())
        old_call = "\t\tread_erandom_generate(buffer, (size_t)numbytes);\n"
        self.assertEqual(read_fn.count(old_call), 1)
        mutations = [
            (
                "zero-buffer",
                read_fn.replace(old_call, "\t\tmemset(buffer, 0, numbytes);\n"),
                write_fn,
                "FAIL",
            ),
            (
                "write-return-zero",
                read_fn,
                write_fn.replace("\t\treturn -1;\n", "\t\treturn 0;\n"),
                "FAIL write_random fail-closed",
            ),
            (
                "missing-fallback-return",
                read_fn.replace(
                    old_call + "\t\treturn;\n",
                    old_call + "\t\t(void)0;\n",
                ),
                write_fn,
                "FAIL",
            ),
        ]
        for name, mut_read, mut_write, marker in mutations:
            if name != "write-return-zero":
                self.assertNotEqual(mut_read, read_fn, name)
            else:
                self.assertNotEqual(mut_write, write_fn, name)
            with tempfile.TemporaryDirectory() as tmp:
                rc, out, err = _build_and_run(
                    pathlib.Path(tmp), mut_read, mut_write, "scenario_a"
                )
                self.assertNotEqual(rc, 0, f"{name}: rc=0 out={out} err={err}")
                if name != "missing-fallback-return":
                    self.assertIn(marker, out, f"{name}: out={out} err={err}")


if __name__ == "__main__":
    unittest.main()
