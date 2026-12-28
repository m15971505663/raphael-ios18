"""Host tests for tools/fetch-inputs.

These tests catch missing/mismatched cache entries, malformed pin files,
corrupted archives, bad git commits, and verify that check mode never needs
network access (fixtures use local file:// URLs only).
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
