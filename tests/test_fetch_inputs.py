"""Host tests for tools/fetch-inputs.

These tests catch missing/mismatched cache entries, malformed pin files,
corrupted archives, bad git commits, and verify that check mode never needs
network access (fixtures use local file:// URLs only).
"""
from __future__ import annotations

import contextlib
import hashlib
import http.server
import importlib.machinery
import importlib.util
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOADER = importlib.machinery.SourceFileLoader("raphael_fetch_inputs", str(ROOT / "tools" / "fetch-inputs"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
fetch_inputs = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = fetch_inputs
LOADER.exec_module(fetch_inputs)


def _git(cwd: Path, *args: str) -> str:
    cp = subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return cp.stdout.strip()


def _make_git_repo(path: Path, content: str = "fixture\n") -> str:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    (path / "file.txt").write_text(content, encoding="utf-8")
    _git(path, "add", "file.txt")
    _git(path, "commit", "-q", "-m", "fixture")
    return _git(path, "rev-parse", "HEAD")


def _write_archive(path: Path, content: bytes) -> tuple[str, str, int]:
    path.write_bytes(content)
    return (
        path.resolve().as_uri(),
        hashlib.sha256(content).hexdigest(),
        len(content),
    )


def _make_tar_gz(dest: Path, src: Path) -> bytes:
    with tarfile.open(dest, "w:gz") as archive:
        archive.add(src, arcname=src.name)
    return dest.read_bytes()


def _turnip_table(
    *,
    url: str | None = None,
    sha: str | None = None,
    size: int | str | None = None,
) -> str:
    lines = ["", "[turnipmetal]"]
    if url is not None:
        lines.append(f'archive_url = "{url}"')
    if sha is not None:
        lines.append(f'archive_sha256 = "{sha}"')
    if size is not None:
        lines.append(f"archive_size = {size}")
    return "\n".join(lines) + "\n"


@contextlib.contextmanager
def _serve_archive_responses(responses: list[bytes]):
    """Serve fixed HTTP 200 bodies from 127.0.0.1 and record request paths."""
    recorded: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
            recorded.append(self.path)
            body = responses[min(len(recorded) - 1, len(responses) - 1)]
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}", recorded
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def _write_pins(
    root: Path,
    *,
    git_url: str,
    commit: str,
    wpa_url: str,
    wpa_sha: str,
    ldid_url: str,
    ldid_sha: str,
    ldid_size: int,
    pkg_url: str,
    pkg_sha: str,
    break_xnu_commit: bool = False,
    break_ldid_sha: bool = False,
    turnip_table: str = "",
) -> Path:
    pins = root / "pins"
    pins.mkdir(parents=True, exist_ok=True)
    xnu_commit = "not-a-commit" if break_xnu_commit else commit
    ldid_sha_value = "not-a-sha" if break_ldid_sha else ldid_sha
    (pins / "boot.toml").write_text("schema_version = 1\n", encoding="utf-8")
    (pins / "xnu.toml").write_text(
        f"""schema_version = 1
[xnu]
url = "{git_url}"
version = "xnu-test"
tag = "fixture-tag"
commit = "{xnu_commit}"
[darwin-xnu-build]
url = "{git_url}"
ref = "main"
commit = "{commit}"
""",
        encoding="utf-8",
    )
    (pins / "linux-reference.toml").write_text(
        f"""schema_version = 1
[mainline]
url = "{git_url}"
tag = "fixture-tag"
commit = "{commit}"
[raphael-dts]
url = "{git_url}"
branch = "main"
commit = "{commit}"
""",
        encoding="utf-8",
    )
    (pins / "wifi.toml").write_text(
        f"""schema_version = 1
[cfg80211_mac80211]
url = "{git_url}"
tag = "fixture-tag"
commit = "{commit}"
[wpa_supplicant]
url = "{git_url}"
version = "2.11"
tag = "fixture-tag"
commit = "{commit}"
release_url = "{wpa_url}"
release_sha256 = "{wpa_sha}"
""",
        encoding="utf-8",
    )
    (pins / "gpu-userland.toml").write_text(
        f"""schema_version = 1
[mesa]
url = "{git_url}"
tag = "fixture-tag"
commit = "{commit}"
[llvm]
url = "{git_url}"
version = "1"
tag = "fixture-tag"
commit = "{commit}"
""",
        encoding="utf-8",
    )
    if turnip_table:
        with (pins / "gpu-userland.toml").open("a", encoding="utf-8") as fh:
            fh.write(turnip_table)
    (pins / "tooling.toml").write_text(
        f"""schema_version = 1
[ldid]
url = "{git_url}"
version = "v1"
tag = "fixture-tag"
commit = "{commit}"
release_url = "{ldid_url}"
asset = "ldid_linux_x86_64"
size = {ldid_size}
sha256 = "{ldid_sha_value}"
[[python.package]]
name = "remotezip"
version = "1"
source = "sdist"
url = "{pkg_url}"
sha256 = "{pkg_sha}"
""",
        encoding="utf-8",
    )
    return pins


class FetchInputsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source_repo = self.root / "source-repo"
        self.commit = _make_git_repo(self.source_repo)
        self.git_url = self.source_repo.resolve().as_uri()

        archive_dir = self.root / "archives"
        archive_dir.mkdir()
        self.wpa = _write_archive(archive_dir / "wpa.tar.gz", b"wpa fixture")
        self.ldid = _write_archive(archive_dir / "ldid_linux_x86_64", b"ldid fixture")
        self.pkg = _write_archive(archive_dir / "pkg.tar.gz", b"pkg fixture")
        _write_pins(
            self.root,
            git_url=self.git_url,
            commit=self.commit,
            wpa_url=self.wpa[0],
            wpa_sha=self.wpa[1],
            ldid_url=self.ldid[0],
            ldid_sha=self.ldid[1],
            ldid_size=self.ldid[2],
            pkg_url=self.pkg[0],
            pkg_sha=self.pkg[1],
        )
        self.cache = self.root / "research" / "inputs"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = fetch_inputs.main(["--root", str(self.root), *args])
        return rc, out.getvalue(), err.getvalue()

    def _rewrite_pins_with_turnip(self, turnip_table: str) -> None:
        _write_pins(
            self.root,
            git_url=self.git_url,
            commit=self.commit,
            wpa_url=self.wpa[0],
            wpa_sha=self.wpa[1],
            ldid_url=self.ldid[0],
            ldid_sha=self.ldid[1],
            ldid_size=self.ldid[2],
            pkg_url=self.pkg[0],
            pkg_sha=self.pkg[1],
            turnip_table=turnip_table,
        )

    def _make_turnip_payload(self) -> bytes:
        src = self.root / "TurnipMetal" / "kernel"
        src.mkdir(parents=True)
        (src / "GpuMemory.cpp").write_text("// turnipmetal fixture\n", encoding="utf-8")
        (src / "GpuSpace.cpp").write_text("// turnipmetal fixture 2\n", encoding="utf-8")
        return _make_tar_gz(self.root / "turnipmetal.tar.gz", self.root / "TurnipMetal")

    def _turnip_cache_path(self) -> Path:
        return self.cache / "releases" / "TurnipMetal-fixture.tar.gz"

    def test_check_reports_all_missing_without_fetching(self) -> None:
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 1)
        self.assertIn("MISSING", out)
        self.assertIn("fetch-inputs: FAIL", out)
        self.assertEqual(err, "")
        self.assertFalse(self.cache.exists())
        # 9 git pins + 3 archive pins, even when several share one cache path.
        self.assertEqual(out.count("MISSING"), 12)
        self.assertIn("pins/xnu.toml:xnu", out)
        self.assertIn("pins/linux-reference.toml:mainline", out)
        self.assertIn("pins/tooling.toml:python:remotezip", out)

    def test_fetch_populates_cache_then_check_and_json_pass(self) -> None:
        rc, out, err = self.run_cli("--fetch")
        self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
        self.assertIn("fetch-inputs: OK", out)
        self.assertTrue(self.cache.is_dir())
        self.assertTrue(any(self.cache.glob("git/*.git")))
        self.assertTrue(list((self.cache / "releases").iterdir()))

        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
        self.assertIn("fetch-inputs: OK", out)

        rc, out, err = self.run_cli("--json")
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertGreater(payload["checked"], 0)
        self.assertTrue(all(r["status"] == "OK" for r in payload["results"]))

    def test_corrupted_archive_and_missing_git_commit_fail(self) -> None:
        rc, _, _ = self.run_cli("--fetch")
        self.assertEqual(rc, 0)

        release = self.cache / "releases" / "ldid_linux_x86_64"
        release.write_bytes(b"corrupted")
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 1)
        self.assertIn("MISMATCH", out)
        self.assertIn("pins/tooling.toml:ldid", out)

        # Replace the bare cache repo with an empty bare repo: the pinned
        # commit no longer exists, but the cache path itself is valid.
        git_repos = list((self.cache / "git").glob("*.git"))
        self.assertTrue(git_repos)
        target = git_repos[0]
        for child in list(target.iterdir()):
            if child.is_dir():
                subprocess.run(["rm", "-rf", str(child)], check=True)
            else:
                child.unlink()
        _git(target, "init", "-q", "--bare")
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 1)
        self.assertIn("MISMATCH", out)
        self.assertIn("commit", out)

    def test_bad_archive_sha_fails_fetch_and_check(self) -> None:
        _write_pins(
            self.root,
            git_url=self.git_url,
            commit=self.commit,
            wpa_url=self.wpa[0],
            wpa_sha="0" * 64,
            ldid_url=self.ldid[0],
            ldid_sha=self.ldid[1],
            ldid_size=self.ldid[2],
            pkg_url=self.pkg[0],
            pkg_sha=self.pkg[1],
        )
        rc, out, err = self.run_cli("--fetch")
        self.assertEqual(rc, 1)
        self.assertIn("downloaded sha256 check failed", err)
        self.assertFalse((self.cache / "releases" / "wpa.tar.gz").exists())

        rc, out, err = self.run_cli()
        self.assertEqual(rc, 1)
        self.assertIn("MISSING", out)

    def test_malformed_pins_report_multiple_errors(self) -> None:
        _write_pins(
            self.root,
            git_url=self.git_url,
            commit=self.commit,
            wpa_url=self.wpa[0],
            wpa_sha=self.wpa[1],
            ldid_url=self.ldid[0],
            ldid_sha=self.ldid[1],
            ldid_size=self.ldid[2],
            pkg_url=self.pkg[0],
            pkg_sha=self.pkg[1],
            break_xnu_commit=True,
            break_ldid_sha=True,
        )
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 1)
        self.assertIn("pins/xnu.toml:[xnu]: commit must be", err)
        self.assertIn("pins/tooling.toml:ldid: sha256 must be", err)
        # Remaining valid pins are still checked and reported in one pass.
        self.assertIn("pins/xnu.toml:darwin-xnu-build", out)
        self.assertIn("MISSING", out)

    def test_missing_pin_files_and_bad_toml_listed_together(self) -> None:
        (self.root / "pins" / "wifi.toml").write_text("not = [valid", encoding="utf-8")
        (self.root / "pins" / "boot.toml").unlink()
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 1)
        self.assertIn("missing pin file: pins/boot.toml", err)
        self.assertIn("invalid TOML pins/wifi.toml", err)
        self.assertIn("pins/xnu.toml:xnu", out)

    def test_wrong_git_commit_fails_fetch(self) -> None:
        bad_commit = "f" * 40
        pins = self.root / "pins" / "xnu.toml"
        text = pins.read_text(encoding="utf-8")
        pins.write_text(text.replace(self.commit, bad_commit), encoding="utf-8")
        # Other files still pin the real commit; xnu's bad commit must fail
        # fetch and remain missing/mismatched.
        rc, out, err = self.run_cli("--fetch")
        self.assertEqual(rc, 1)
        self.assertIn("did not produce commit", err)

    def test_turnipmetal_check_missing_does_not_open_network(self) -> None:
        payload = self._make_turnip_payload()
        sha = hashlib.sha256(payload).hexdigest()
        with _serve_archive_responses([payload]) as (base, requests):
            self._rewrite_pins_with_turnip(
                _turnip_table(
                    url=f"{base}/TurnipMetal-fixture.tar.gz",
                    sha=sha,
                    size=len(payload),
                )
            )
            rc, out, err = self.run_cli("--check")
            self.assertEqual(rc, 1)
            self.assertIn("MISSING", out)
            self.assertIn("pins/gpu-userland.toml:turnipmetal", out)
            self.assertEqual(err, "")
            self.assertEqual(requests, [])
            self.assertFalse(self.cache.exists())

    def test_turnipmetal_fetch_populates_cache_then_check_passes(self) -> None:
        payload = self._make_turnip_payload()
        sha = hashlib.sha256(payload).hexdigest()
        with _serve_archive_responses([payload]) as (base, requests):
            self._rewrite_pins_with_turnip(
                _turnip_table(
                    url=f"{base}/TurnipMetal-fixture.tar.gz",
                    sha=sha,
                    size=len(payload),
                )
            )
            rc, out, err = self.run_cli("--fetch")
            self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
            self.assertIn("fetch-inputs: OK", out)
            self.assertEqual(len(requests), 1)
            cached = self._turnip_cache_path()
            self.assertTrue(cached.is_file())
            self.assertEqual(cached.read_bytes(), payload)
            self.assertEqual(list(cached.parent.glob("*.part*")), [])

            rc, out, err = self.run_cli("--check")
            self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
            self.assertIn("pins/gpu-userland.toml:turnipmetal", out)
            self.assertNotIn("MISSING", out)
            self.assertEqual(len(requests), 1)

    def test_turnipmetal_bad_sha_fails_fetch_and_leaves_no_cache(self) -> None:
        payload = self._make_turnip_payload()
        bad_sha = hashlib.sha256(payload + b"tampered").hexdigest()
        with _serve_archive_responses([payload]) as (base, requests):
            self._rewrite_pins_with_turnip(
                _turnip_table(
                    url=f"{base}/TurnipMetal-fixture.tar.gz",
                    sha=bad_sha,
                    size=len(payload),
                )
            )
            rc, out, err = self.run_cli("--fetch")
            self.assertEqual(rc, 1)
            self.assertIn("pins/gpu-userland.toml:turnipmetal", err)
            self.assertIn("downloaded sha256 check failed", err)
            self.assertEqual(len(requests), 1)
            cached = self._turnip_cache_path()
            self.assertFalse(cached.exists())
            self.assertEqual(list(cached.parent.glob("*.part*")), [])

            rc, out, err = self.run_cli("--check")
            self.assertEqual(rc, 1)
            self.assertIn("MISSING", out)
            self.assertIn("pins/gpu-userland.toml:turnipmetal", out)

    def test_turnipmetal_bad_sha_does_not_replace_existing_cache(self) -> None:
        payload = self._make_turnip_payload()
        good_sha = hashlib.sha256(payload).hexdigest()
        bad_sha = hashlib.sha256(payload + b"tampered").hexdigest()
        with _serve_archive_responses([payload]) as (base, requests):
            url = f"{base}/TurnipMetal-fixture.tar.gz"
            self._rewrite_pins_with_turnip(
                _turnip_table(url=url, sha=good_sha, size=len(payload))
            )
            rc, out, err = self.run_cli("--fetch")
            self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
            cached = self._turnip_cache_path()
            self.assertEqual(cached.read_bytes(), payload)

            self._rewrite_pins_with_turnip(
                _turnip_table(url=url, sha=bad_sha, size=len(payload))
            )
            rc, out, err = self.run_cli("--fetch")
            self.assertEqual(rc, 1)
            self.assertIn("downloaded sha256 check failed", err)
            self.assertIn("pins/gpu-userland.toml:turnipmetal", err)
            self.assertEqual(cached.read_bytes(), payload)
            self.assertEqual(list(cached.parent.glob("*.part*")), [])
            self.assertEqual(len(requests), 2)

            rc, out, err = self.run_cli("--check")
            self.assertEqual(rc, 1)
            self.assertIn("MISMATCH", out)
            self.assertIn("pins/gpu-userland.toml:turnipmetal", out)

    def test_turnipmetal_bad_size_fails_fetch(self) -> None:
        payload = self._make_turnip_payload()
        sha = hashlib.sha256(payload).hexdigest()
        bad_size = len(payload) + 1
        with _serve_archive_responses([payload]) as (base, requests):
            self._rewrite_pins_with_turnip(
                _turnip_table(
                    url=f"{base}/TurnipMetal-fixture.tar.gz",
                    sha=sha,
                    size=bad_size,
                )
            )
            rc, out, err = self.run_cli("--fetch")
            self.assertEqual(rc, 1)
            self.assertIn(
                f"downloaded size {len(payload)} != expected {bad_size}", err
            )
            self.assertIn("pins/gpu-userland.toml:turnipmetal", err)
            self.assertEqual(len(requests), 1)
            cached = self._turnip_cache_path()
            self.assertFalse(cached.exists())
            self.assertEqual(list(cached.parent.glob("*.part*")), [])

    def test_turnipmetal_truncated_download_fails_then_retry_succeeds(self) -> None:
        payload = self._make_turnip_payload()
        self.assertGreater(len(payload), 8)
        truncated = payload[:-8]
        sha = hashlib.sha256(payload).hexdigest()
        with _serve_archive_responses([truncated, payload]) as (base, requests):
            self._rewrite_pins_with_turnip(
                _turnip_table(
                    url=f"{base}/TurnipMetal-fixture.tar.gz",
                    sha=sha,
                    size=len(payload),
                )
            )
            rc, out, err = self.run_cli("--fetch")
            self.assertEqual(rc, 1)
            self.assertIn(
                f"downloaded size {len(truncated)} != expected {len(payload)}",
                err,
            )
            cached = self._turnip_cache_path()
            self.assertFalse(cached.exists())
            self.assertEqual(list(cached.parent.glob("*.part*")), [])

            rc, out, err = self.run_cli("--fetch")
            self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
            self.assertEqual(len(requests), 2)
            self.assertEqual(cached.read_bytes(), payload)
            self.assertEqual(list(cached.parent.glob("*.part*")), [])

            rc, out, err = self.run_cli("--check")
            self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
            self.assertIn("pins/gpu-userland.toml:turnipmetal", out)

    def test_turnipmetal_bad_config_reports_errors_without_network(self) -> None:
        payload = self._make_turnip_payload()
        sha = hashlib.sha256(payload).hexdigest()
        with _serve_archive_responses([payload]) as (base, requests):
            url = f"{base}/TurnipMetal-fixture.tar.gz"
            cases = (
                (
                    "missing archive_url",
                    _turnip_table(sha=sha, size=len(payload)),
                    "pins/gpu-userland.toml:turnipmetal: missing or empty url",
                ),
                (
                    "missing archive_sha256",
                    _turnip_table(url=url, size=len(payload)),
                    "pins/gpu-userland.toml:turnipmetal: sha256 must be a 64-char lowercase hex digest",
                ),
                (
                    "non-positive archive_size",
                    _turnip_table(url=url, sha=sha, size=0),
                    "pins/gpu-userland.toml:turnipmetal: size must be a positive integer",
                ),
                (
                    "non-integer archive_size",
                    _turnip_table(url=url, sha=sha, size='"big"'),
                    "pins/gpu-userland.toml:turnipmetal: size must be a positive integer",
                ),
            )
            for name, table, needle in cases:
                with self.subTest(case=name):
                    self._rewrite_pins_with_turnip(table)
                    rc, out, err = self.run_cli("--fetch")
                    self.assertEqual(rc, 1)
                    self.assertIn(needle, err)
                    self.assertEqual(requests, [])
                    self.assertFalse(self._turnip_cache_path().exists())

    @unittest.skipUnless(hasattr(fetch_inputs, "run"), "implementation missing")
    def test_check_mode_does_not_open_network_urls(self) -> None:
        pins = self.root / "pins" / "gpu-userland.toml"
        text = pins.read_text(encoding="utf-8")
        url = "https://invalid.invalid/mesa.git"
        pins.write_text(text.replace(self.git_url, url, 1), encoding="utf-8")
        # check mode must return MISSING without attempting the network; if it
        # tried, the URL would fail differently or hang.
        rc, out, err = self.run_cli("--check")
        self.assertEqual(rc, 1)
        self.assertIn("MISSING", out)
        self.assertNotIn("download failed", err)


class ConcurrentCacheSafetyTest(unittest.TestCase):
    """Catches shared-cache temp file and bare git fetch races across worktrees."""

    def _run_threads(self, target, count: int) -> list:
        import threading

        barrier = threading.Barrier(count)
        results = []
        errors = []
        lock = threading.Lock()

        def wrapper(idx: int):
            try:
                barrier.wait(timeout=10)
                res = target(idx)
                with lock:
                    results.append((idx, res))
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append((idx, f"{type(exc).__name__}: {exc}"))

        threads = [
            threading.Thread(target=wrapper, args=(i,), name=("fast" if i == 0 else f"slow-{i}"))
            for i in range(count)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        for t in threads:
            self.assertFalse(t.is_alive(), "concurrent worker thread hung")
        self.assertEqual(errors, [])
        return [res for _, res in sorted(results, key=lambda r: r[0])]

    def _interleave_urlopen(self, payload: bytes, fast_replaced, real_replace):
        import threading

        class _SyncResp:
            def __init__(self):
                self._data = payload
                self._pos = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n=-1):
                if self._pos == 0:
                    # First read: deliver all but last byte so both threads
                    # are mid-download simultaneously.
                    end = len(self._data) - 1
                    chunk = self._data[:end]
                    self._pos = end
                    return chunk
                if self._pos < len(self._data):
                    if threading.current_thread().name != "fast":
                        # Slow threads finish only after fast has replaced its
                        # temp into place (deterministic old-.part failure).
                        fast_replaced.wait(timeout=10)
                    end = len(self._data)
                    chunk = self._data[self._pos : end]
                    self._pos = end
                    return chunk
                return b""

        def fake_urlopen(req, timeout=None):
            return _SyncResp()

        def tracking_replace(src, dst):
            real_replace(src, dst)
            if threading.current_thread().name == "fast":
                fast_replaced.set()

        return fake_urlopen, tracking_replace

    def test_fetch_inputs_archive_concurrent_downloads_no_part_collision(self):
        import os as os_mod
        import threading
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_root = root / "cache"
            payload = (bytes(range(256)) * 8)
            sha = hashlib.sha256(payload).hexdigest()
            item = fetch_inputs.Item(
                kind="archive",
                id="test-pkg",
                url="https://example.invalid/pkg.tar",
                cache_rel="releases/pkg.tar",
                sha256=sha,
                size=len(payload),
            )
            fast_replaced = threading.Event()
            real_replace = os_mod.replace
            fake_urlopen, tracking_replace = self._interleave_urlopen(
                payload, fast_replaced, real_replace
            )
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "os.replace", side_effect=tracking_replace
            ):
                results = self._run_threads(
                    lambda idx: fetch_inputs._fetch_archive(root, cache_root, item), 3
                )
            self.assertEqual(results, [None, None, None])
            final = cache_root / "releases" / "pkg.tar"
            self.assertTrue(final.is_file())
            self.assertEqual(hashlib.sha256(final.read_bytes()).hexdigest(), sha)
            leftovers = list(final.parent.glob("*.part*"))
            self.assertEqual(leftovers, [])

    def test_hfs_setup_obtain_archive_concurrent_downloads_no_part_collision(self):
        import os as os_mod
        import threading
        from unittest import mock

        hfs_path = ROOT / "kernel" / "setup" / "10-stage-hfs-source.py"
        loader = importlib.machinery.SourceFileLoader("hfs_setup_concurrency", str(hfs_path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        hfs_mod = importlib.util.module_from_spec(spec)
        loader.exec_module(hfs_mod)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = b"HFS-SOURCE-FIXTURE" * 300
            sha = hashlib.sha256(payload).hexdigest()
            pin = {
                "archive_url": "https://example.invalid/hfs.tar.xz",
                "commit": "a" * 40,
                "size": len(payload),
                "tarball_sha256": sha,
            }
            fast_replaced = threading.Event()
            real_replace = os_mod.replace
            fake_urlopen, tracking_replace = self._interleave_urlopen(
                payload, fast_replaced, real_replace
            )
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch(
                "os.replace", side_effect=tracking_replace
            ):
                results = self._run_threads(
                    lambda idx: hfs_mod._obtain_archive(root, pin), 3
                )
            self.assertEqual(len(results), 3)
            expected_path = root / "research" / "inputs" / "releases" / pin["archive_url"].rsplit("/", 1)[-1]
            for r in results:
                self.assertEqual(r, expected_path)
                self.assertEqual(hashlib.sha256(r.read_bytes()).hexdigest(), sha)
            leftovers = list((root / "research" / "inputs" / "releases").glob("*.part*"))
            self.assertEqual(leftovers, [])

    def test_fetch_git_concurrent_threads_share_bare_cache_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            upstream = root / "upstream"
            commit = _make_git_repo(upstream, "git-cache-fixture\n")
            cache_root = root / "cache"
            item = fetch_inputs.Item(
                kind="git",
                id="test-git",
                url=str(upstream),
                cache_rel="git/test.git",
                commit=commit,
                ref="HEAD",
            )
            results = self._run_threads(
                lambda idx: fetch_inputs._fetch_git(root, cache_root, item), 4
            )
            self.assertEqual(results, [None, None, None, None])
            bare = cache_root / "git" / "test.git"
            self.assertTrue(fetch_inputs._git_commit_present(bare, commit))
            self.assertTrue((cache_root / "git" / "test.git.fetch.lock").is_file())


if __name__ == "__main__":
    unittest.main()
