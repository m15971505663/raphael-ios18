#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build the pinned one-shot QEMU rootfs-assembly toolchain (T-M2-18, ADR-0006).

The Dockerfile builds a minimal Ubuntu runtime containing unzip, hfsprogs,
e2fsprogs, Python cryptography, pinned lzfse, pinned ldid, apfs-fuse (built
from a pinned commit + pinned lzfse submodule tarball) and the pinned Ubuntu
generic kernel/image modules.  The container root filesystem is exported as a
deterministic newc cpio + zstd initramfs together with the kernel image; the
host later runs it with qemu-system-x86_64 -accel kvm and two virtio block
devices (rootfs image + scratch) plus 9p shares (workspace + IPSW directory).

All tool versions/sources/licenses are pinned in pins/tooling.toml
[rootfs_toolchain]; this script verifies the built image's installed package
versions and tool binary hashes against those pins and writes a deterministic
toolchain.json (no timestamps or private paths).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
DOCKERFILE = HERE / "Dockerfile"
INIT_SCRIPT = HERE / "vm_init.sh"
SCHEMA_VERSION = 1
TOOLCHAIN_KIND = "raphael-rootfs-vm-toolchain"
DEFAULT_OUTPUT = "artifacts/toolchain/rootfs-vm"
REQUIRED_FILES = ("vmlinuz", "initramfs.cpio.zst", "toolchain.json")

HELPER_SCRIPT = r"""
set -euo pipefail
cd /
cp -f /opt/raphael/toolchain/vmlinuz /out/vmlinuz
find / -xdev \
  \( -path /out -o -path /proc -o -path /sys -o -path /dev -o -path /tmp \
     -o -path /run -o -path /etc/hosts -o -path /etc/resolv.conf \
     -o -path /etc/hostname \) -prune \
  -o -exec touch -h -d @0 {} +
find . -xdev \
  \( -path ./out -o -path ./proc -o -path ./sys -o -path ./dev -o -path ./tmp \
     -o -path ./run -o -path ./etc/hosts -o -path ./etc/resolv.conf \
     -o -path ./etc/hostname -o -path ./opt/raphael/toolchain/vmlinuz \) -prune \
  -o -print0 \
  | cpio --null -o --format=newc --owner=0:0 --reproducible 2>/dev/null \
  | zstd -T1 -19 -q -o /out/initramfs.cpio.zst
dpkg-query -W -f='${Package}\t${Version}\n' | LC_ALL=C sort > /out/packages.tsv
sha256sum \
  /opt/raphael/bin/apfs-fuse \
  /opt/raphael/bin/ldid \
  /usr/sbin/mkfs.hfsplus \
  /usr/sbin/fsck.hfsplus \
  /init \
  /opt/raphael/toolchain/modules/*.ko > /out/tool-hashes.txt
{
  printf 'python3=%s\n' "$(python3 --version 2>&1)"
  printf 'fsck_hfsplus=%s\n' "$(fsck.hfsplus -v 2>&1 | head -1)"
  printf 'ldid_banner=%s\n' "$(ldid 2>&1 | head -1)"
  printf 'cryptography=%s\n' "$(PYTHONPATH=/opt/raphael/pylib python3 -c 'import cryptography; print(cryptography.__version__)')"
  printf 'lzfse_import=%s\n' "$(PYTHONPATH=/opt/raphael/pylib python3 -c 'import lzfse; print("ok")')"
  printf 'kernel=%s\n' "$(basename "$(ls /opt/raphael/toolchain/vmlinuz)")"
} > /out/tool-versions.txt
"""


class ToolchainError(RuntimeError):
    pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sanitize(text: str, replacements) -> str:
    value = text.strip()
    for old, new in replacements:
        if old:
            value = value.replace(old, new)
    if len(value) > 1200:
        value = "..." + value[-1200:]
    return value


def load_pins(root: Path) -> dict:
    path = Path(root) / "pins" / "tooling.toml"
    if not path.is_file():
        raise ToolchainError(f"missing tooling pin file: {path}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ToolchainError(f"invalid pins/tooling.toml: {exc}") from exc
    table = data.get("rootfs_toolchain")
    if not isinstance(table, dict):
        raise ToolchainError("pins/tooling.toml missing [rootfs_toolchain]")
    required = (
        "name",
        "tag",
        "base_image",
        "kernel_version",
        "kernel_package_version",
        "apfs_fuse_commit",
        "apfs_fuse_sha256",
        "apfs_fuse_license",
        "lzfse_commit",
        "lzfse_sha256",
        "lzfse_license",
        "lzfse_python_url",
        "lzfse_python_sha256",
        "lzfse_python_license",
        "ldid_url",
        "ldid_sha256",
        "ldid_license",
        "guest_memory_mib",
        "guest_scratch_bytes",
    )
    for key in required:
        if key not in table:
            raise ToolchainError(f"pins/tooling.toml [rootfs_toolchain] missing {key}")
    for key in ("apfs_fuse_sha256", "lzfse_sha256", "lzfse_python_sha256", "ldid_sha256"):
        value = table[key]
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ToolchainError(f"pins/tooling.toml [rootfs_toolchain].{key} invalid sha256")
    for key in ("apfs_fuse_commit", "lzfse_commit"):
        value = table[key]
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
            raise ToolchainError(f"pins/tooling.toml [rootfs_toolchain].{key} invalid commit")
    packages = table.get("packages")
    if not isinstance(packages, dict) or not packages:
        raise ToolchainError("pins/tooling.toml [rootfs_toolchain.packages] missing")
    for key, value in packages.items():
        if not isinstance(value, str) or not value.strip():
            raise ToolchainError(f"invalid pinned package version for {key}")
    for key in ("guest_memory_mib", "guest_scratch_bytes"):
        if type(table[key]) is not int or table[key] <= 0:
            raise ToolchainError(f"pins/tooling.toml [rootfs_toolchain].{key} must be positive int")
    return table


def _run(argv: list[str], *, timeout: int = 3600, sanitize=()) -> subprocess.CompletedProcess:
    try:
        cp = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolchainError(f"cannot run {argv[0]}: {type(exc).__name__}") from exc
    if cp.returncode != 0:
        detail = _sanitize((cp.stderr or "") + (cp.stdout or ""), sanitize)
        raise ToolchainError(
            f"{Path(argv[0]).name} failed (rc={cp.returncode}): {detail or 'no output'}"
        )
    return cp


def _parse_tsv(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in text.splitlines():
        if "\t" not in line:
            continue
        name, version = line.split("\t", 1)
        result[name.strip()] = version.strip()
    return result


def _parse_hash_file(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, path = parts
        result[path.strip()] = digest
    return result


def validate_toolchain(directory: Path, *, pins: dict | None = None) -> tuple[dict | None, list[str]]:
    """Validate a prepared toolchain directory and its toolchain.json."""
    errors: list[str] = []
    directory = Path(directory)
    if not directory.is_dir():
        return None, [f"toolchain directory does not exist: {directory.name or directory}"]
    manifest_path = directory / "toolchain.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return None, ["toolchain.json missing or not a regular file"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, [f"toolchain.json unreadable: {type(exc).__name__}"]
    if not isinstance(manifest, dict):
        return None, ["toolchain.json must be an object"]
    expected_keys = {
        "schema_version",
        "kind",
        "name",
        "tag",
        "docker",
        "base_image",
        "kernel",
        "initramfs",
        "tools",
        "packages",
        "guest",
    }
    keys = set(manifest)
    if keys != expected_keys:
        missing = sorted(expected_keys - keys)
        extra = sorted(keys - expected_keys)
        if missing:
            errors.append(f"toolchain.json missing key(s): {', '.join(missing)}")
        if extra:
            errors.append(f"toolchain.json unknown key(s): {', '.join(extra)}")
        return manifest, errors
    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"toolchain.json schema_version must be {SCHEMA_VERSION}")
    if manifest.get("kind") != TOOLCHAIN_KIND:
        errors.append(f"toolchain.json kind must be {TOOLCHAIN_KIND!r}")
    for section, filename in (("kernel", "vmlinuz"), ("initramfs", "initramfs.cpio.zst")):
        entry = manifest.get(section)
        if not isinstance(entry, dict):
            errors.append(f"toolchain.json {section} must be an object")
            continue
        if entry.get("filename") != filename:
            errors.append(f"toolchain.json {section}.filename must be {filename!r}")
        path = directory / filename
        if not path.is_file() or path.is_symlink():
            errors.append(f"toolchain file missing or not regular: {filename}")
            continue
        actual_size = path.stat().st_size
        if entry.get("size") != actual_size:
            errors.append(f"toolchain {filename} size mismatch")
        actual_sha = _sha256_file(path)
        if entry.get("sha256") != actual_sha:
            errors.append(f"toolchain {filename} sha256 mismatch")
    if pins is not None:
        if manifest.get("base_image") != pins.get("base_image"):
            errors.append("toolchain base_image does not match pin")
        docker = manifest.get("docker")
        expected_ref = f"{pins.get('name')}:{pins.get('tag')}"
        if isinstance(docker, dict) and docker.get("image_tag") != expected_ref:
            errors.append("toolchain docker tag does not match pin")
        tools = manifest.get("tools")
        if isinstance(tools, dict):
            if tools.get("ldid_sha256") != pins.get("ldid_sha256"):
                errors.append("toolchain ldid hash does not match pin")
            if tools.get("apfs_fuse_commit") != pins.get("apfs_fuse_commit"):
                errors.append("toolchain apfs-fuse commit does not match pin")
            if tools.get("lzfse_commit") != pins.get("lzfse_commit"):
                errors.append("toolchain lzfse commit does not match pin")
    return manifest, errors


def build_toolchain(
    root: Path,
    *,
    output: Path | None = None,
    docker_engine: str = "docker",
) -> dict:
    root = Path(root).resolve()
    pins = load_pins(root)
    output_dir = (
        Path(output) if output is not None else root / DEFAULT_OUTPUT
    )
    if not output_dir.is_absolute():
        output_dir = root / output_dir
    output_dir = output_dir.resolve()
    if "," in str(output_dir) or ":" in str(output_dir):
        raise ToolchainError("toolchain output path must not contain ':' or ','")
    engine = shutil.which(docker_engine)
    if not engine:
        raise ToolchainError(f"docker engine not found: {docker_engine}")
    dockerfile = root / "image" / "vm" / "Dockerfile"
    init_script = root / "image" / "vm" / "vm_init.sh"
    for path in (dockerfile, init_script):
        if not path.is_file():
            raise ToolchainError(f"missing toolchain build input: {path.relative_to(root)}")
    engine_version = _run([engine, "--version"]).stdout.strip().splitlines()[0][:200]
    tag = pins["tag"]
    image_ref = f"{pins['name']}:{pins['tag']}"
    build_args = {
        "BASE_IMAGE": pins["base_image"],
        "APFS_FUSE_COMMIT": pins["apfs_fuse_commit"],
        "APFS_FUSE_SHA256": pins["apfs_fuse_sha256"],
        "LZFSE_COMMIT": pins["lzfse_commit"],
        "LZFSE_SHA256": pins["lzfse_sha256"],
        "LZFSE_PY_URL": pins["lzfse_python_url"],
        "LZFSE_PY_SHA256": pins["lzfse_python_sha256"],
        "LDID_URL": pins["ldid_url"],
        "LDID_SHA256": pins["ldid_sha256"],
        "KERNEL_IMAGE_PKG": f"linux-image-{pins['kernel_version']}={pins['kernel_package_version']}",
        "KERNEL_MODULES_PKG": f"linux-modules-{pins['kernel_version']}={pins['kernel_package_version']}",
        "KERNEL_MODULES_EXTRA_PKG": f"linux-modules-extra-{pins['kernel_version']}={pins['kernel_package_version']}",
    }
    proxy = (
        os.environ.get("https_proxy")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("http_proxy")
        or os.environ.get("HTTP_PROXY")
        or ""
    )
    if proxy:
        build_args["BUILD_PROXY"] = proxy
    argv = [engine, "build", "--network", "host", "-t", image_ref, "-f", str(dockerfile)]
    for key, value in build_args.items():
        argv += ["--build-arg", f"{key}={value}"]
    argv.append(str(dockerfile.parent))
    # Build output can be long; use run() without failing silently.
    try:
        cp = subprocess.run(argv, capture_output=True, text=True, timeout=3600)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolchainError(f"docker build could not run: {type(exc).__name__}") from exc
    if cp.returncode != 0:
        detail = _sanitize((cp.stderr or "") + (cp.stdout or ""), ((str(root), "<root>"),))
        raise ToolchainError(f"docker build failed (rc={cp.returncode}): {detail or 'no output'}")
    image_id = _run(
        [engine, "image", "inspect", image_ref, "--format", "{{.Id}}"]
    ).stdout.strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
        raise ToolchainError("docker image inspect did not return a sha256 image id")

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(
        tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=str(output_dir.parent))
    )
    os.chmod(tmp_dir, 0o777)
    try:
        run_argv = [
            engine,
            "run",
            "--rm",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--cap-add",
            "DAC_OVERRIDE",
            "--cap-add",
            "FOWNER",
            "--user",
            "0:0",
            "-v",
            f"{tmp_dir}:/out:rw",
            "--entrypoint",
            "/bin/bash",
            image_ref,
            "-euo",
            "pipefail",
            "-c",
            HELPER_SCRIPT,
        ]
        try:
            cp = subprocess.run(run_argv, capture_output=True, text=True, timeout=3600)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ToolchainError(f"toolchain export failed to start: {type(exc).__name__}") from exc
        if cp.returncode != 0:
            detail = _sanitize(
                (cp.stderr or "") + (cp.stdout or ""),
                ((str(tmp_dir), "<tmp>"), (str(root), "<root>")),
            )
            raise ToolchainError(f"toolchain export failed (rc={cp.returncode}): {detail}")
        for name in ("vmlinuz", "initramfs.cpio.zst", "packages.tsv", "tool-hashes.txt", "tool-versions.txt"):
            path = tmp_dir / name
            if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
                raise ToolchainError(f"toolchain export missing expected file: {name}")
        packages = _parse_tsv((tmp_dir / "packages.tsv").read_text(encoding="utf-8"))
        pinned_packages = pins["packages"]
        for package, expected_version in pinned_packages.items():
            actual = packages.get(package)
            if actual != expected_version:
                raise ToolchainError(
                    f"installed package version mismatch for {package}: "
                    f"got {actual!r}, expected {expected_version!r}"
                )
        hashes = _parse_hash_file((tmp_dir / "tool-hashes.txt").read_text(encoding="utf-8"))
        ldid_hash = hashes.get("/opt/raphael/bin/ldid")
        if ldid_hash != pins["ldid_sha256"]:
            raise ToolchainError("exported ldid binary hash does not match pin")
        tool_versions = {}
        for line in (tmp_dir / "tool-versions.txt").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                tool_versions[key] = value.strip()
        if tool_versions.get("lzfse_import") != "ok":
            raise ToolchainError("lzfse Python module failed to import in guest image")
        if "cryptography" not in tool_versions:
            raise ToolchainError("cryptography version probe missing in guest image")
        modules_hashes = {
            Path(path).name: digest
            for path, digest in sorted(hashes.items())
            if path.startswith("/opt/raphael/toolchain/modules/")
        }
        if len(modules_hashes) < 6:
            raise ToolchainError("expected kernel modules missing from initramfs")
        vmlinuz = tmp_dir / "vmlinuz"
        initramfs = tmp_dir / "initramfs.cpio.zst"
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "kind": TOOLCHAIN_KIND,
            "name": pins["name"],
            "tag": tag,
            "docker": {
                "engine": Path(docker_engine).name,
                "engine_version": engine_version,
                "image_tag": image_ref,
                "image_id": image_id,
            },
            "base_image": pins["base_image"],
            "kernel": {
                "filename": "vmlinuz",
                "version": pins["kernel_version"],
                "package_version": pins["kernel_package_version"],
                "size": vmlinuz.stat().st_size,
                "sha256": _sha256_file(vmlinuz),
            },
            "initramfs": {
                "filename": "initramfs.cpio.zst",
                "format": "newc-cpio+zstd",
                "size": initramfs.stat().st_size,
                "sha256": _sha256_file(initramfs),
                "modules": modules_hashes,
            },
            "tools": {
                "apfs_fuse_commit": pins["apfs_fuse_commit"],
                "apfs_fuse_tarball_sha256": pins["apfs_fuse_sha256"],
                "apfs_fuse_license": pins["apfs_fuse_license"],
                "apfs_fuse_sha256": hashes.get("/opt/raphael/bin/apfs-fuse"),
                "lzfse_commit": pins["lzfse_commit"],
                "lzfse_tarball_sha256": pins["lzfse_sha256"],
                "lzfse_license": pins["lzfse_license"],
                "lzfse_python_url": pins["lzfse_python_url"],
                "lzfse_python_sha256": pins["lzfse_python_sha256"],
                "lzfse_python_license": pins["lzfse_python_license"],
                "ldid_url": pins["ldid_url"],
                "ldid_sha256": pins["ldid_sha256"],
                "ldid_license": pins["ldid_license"],
                "python": tool_versions.get("python3", ""),
                "python_cryptography": tool_versions.get("cryptography", ""),
                "fsck_hfsplus": tool_versions.get("fsck_hfsplus", ""),
                "ldid_banner": tool_versions.get("ldid_banner", ""),
                "mkfs_hfsplus_sha256": hashes.get("/usr/sbin/mkfs.hfsplus"),
                "fsck_hfsplus_sha256": hashes.get("/usr/sbin/fsck.hfsplus"),
                "init_sha256": hashes.get("/init"),
            },
            "packages": {
                "pinned": dict(sorted(pinned_packages.items())),
                "installed_count": len(packages),
                "all_sha256": hashlib.sha256(
                    (tmp_dir / "packages.tsv").read_bytes()
                ).hexdigest(),
            },
            "guest": {
                "memory_mib": pins["guest_memory_mib"],
                "scratch_bytes": pins["guest_scratch_bytes"],
            },
        }
        (tmp_dir / "toolchain.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        # Drop helper outputs not part of the toolchain directory.
        for name in ("packages.tsv", "tool-hashes.txt", "tool-versions.txt"):
            (tmp_dir / name).unlink()
        manifest_check, errors = validate_toolchain(tmp_dir, pins=pins)
        if errors or manifest_check is None:
            raise ToolchainError("generated toolchain failed validation: " + "; ".join(errors))
        os.chmod(tmp_dir, 0o755)
        if output_dir.exists():
            shutil.rmtree(output_dir)
        tmp_dir.rename(output_dir)
        return manifest
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build_p = sub.add_parser("build")
    build_p.add_argument("--root", default=str(REPO_ROOT))
    build_p.add_argument("--output", default=None)
    build_p.add_argument("--docker-engine", default="docker")
    validate_p = sub.add_parser("validate")
    validate_p.add_argument("--root", default=str(REPO_ROOT))
    validate_p.add_argument("--toolchain", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            pins = load_pins(Path(args.root))
            manifest, errors = validate_toolchain(Path(args.toolchain), pins=pins)
            if errors:
                for error in errors:
                    print(f"FAIL: {error}", file=sys.stderr)
                return 1
            print(
                f"toolchain: OK name={manifest['name']} tag={manifest['tag']} "
                f"kernel_sha256={manifest['kernel']['sha256'][:16]} "
                f"initramfs_sha256={manifest['initramfs']['sha256'][:16]}"
            )
            return 0
        manifest = build_toolchain(
            Path(args.root), output=Path(args.output) if args.output else None,
            docker_engine=args.docker_engine,
        )
        print(
            f"toolchain: built {manifest['name']} {manifest['tag']} "
            f"initramfs={manifest['initramfs']['size']} B "
            f"sha256={manifest['initramfs']['sha256']}"
        )
        return 0
    except ToolchainError as exc:
        print(f"toolchain: FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
