"""Host tests for pins/*.toml source lock files.

These tests catch missing pin files, incomplete or malformed pin entries
(missing/malformed commits, empty versions/tags, missing checksums), private
input/key path leakage, and accidental pinning of upstream boot-chain code.
"""
from __future__ import annotations

import re
import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN_FILES = (
    "xnu.toml",
    "boot.toml",
    "linux-reference.toml",
    "wifi.toml",
    "gpu-userland.toml",
    "tooling.toml",
)

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PACKAGE_VERSION_RE = re.compile(r"^\d+(?:\.\d+)+(?:[A-Za-z0-9._+-]*)$")
BOOT_FORBIDDEN_URL_RE = re.compile(r"aloha|unixnu|darwinboot", re.IGNORECASE)
PRIVATE_VALUE_PATTERNS = (
    ("private input path", re.compile(r"(?:^|/)inputs/")),
    ("private lock file path", re.compile(r"(?:device|firmware)\.lock\.toml")),
    ("home directory path", re.compile(r"(?:/home/|/Users/|~[/\\]\.ssh)")),
    ("private key file path", re.compile(r"(?:^|/)(?:id_rsa|id_ed25519|id_ecdsa)(?:\.pub)?$")),
    ("private key suffix", re.compile(r"\.(?:pem|key)$")),
)


def _walk_items(value: object, path: str = "") -> list[tuple[str, str, object]]:
    items: list[tuple[str, str, object]] = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            items.append((child_path, str(key), child))
            items.extend(_walk_items(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            items.extend(_walk_items(child, f"{path}[{index}]"))
    return items


def _walk_strings(value: object) -> list[tuple[str, str]]:
    return [
        (path, item)
        for path, _key, item in _walk_items(value)
        if isinstance(item, str)
    ]


def _require_str(table: dict, key: str, where: str, errors: list[str]) -> str | None:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{where}: missing or empty {key}")
        return None
    return value


def _require_table(data: dict, key: str, where: str, errors: list[str]) -> dict:
    value = data.get(key)
    if not isinstance(value, dict):
        errors.append(f"{where}: missing table [{key}]")
        return {}
    return value


def _require_commit(table: dict, key: str, where: str, errors: list[str]) -> str | None:
    value = _require_str(table, key, where, errors)
    if value is not None and not COMMIT_RE.fullmatch(value):
        errors.append(f"{where}: {key} must be a 40-char lowercase hex commit, got {value!r}")
    return value


def _require_sha256(table: dict, key: str, where: str, errors: list[str]) -> str | None:
    value = _require_str(table, key, where, errors)
    if value is not None and not SHA256_RE.fullmatch(value):
        errors.append(f"{where}: {key} must be a 64-char lowercase hex sha256, got {value!r}")
    return value


def _require_str_list(table: dict, key: str, where: str, errors: list[str]) -> list[str]:
    value = table.get(key)
    if not isinstance(value, list) or not value:
        errors.append(f"{where}: {key} must be a non-empty list")
        return []
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{where}: {key}[{index}] must be a non-empty string")
        else:
            result.append(item)
    return result


def _validate_xnu(data: dict, errors: list[str]) -> None:
    where = "pins/xnu.toml"
    xnu = _require_table(data, "xnu", where, errors)
    _require_str(xnu, "url", f"{where} [xnu]", errors)
    _require_str(xnu, "version", f"{where} [xnu]", errors)
    _require_str(xnu, "tag", f"{where} [xnu]", errors)
    tag_object = _require_commit(xnu, "tag_object", f"{where} [xnu]", errors)
    commit = _require_commit(xnu, "commit", f"{where} [xnu]", errors)
    if tag_object and commit and tag_object == commit:
        errors.append(f"{where} [xnu]: annotated tag_object and dereferenced commit must differ")

    dxb = _require_table(data, "darwin-xnu-build", where, errors)
    _require_str(dxb, "url", f"{where} [darwin-xnu-build]", errors)
    _require_str(dxb, "ref", f"{where} [darwin-xnu-build]", errors)
    _require_commit(dxb, "commit", f"{where} [darwin-xnu-build]", errors)
    _require_str(dxb, "xnu_series", f"{where} [darwin-xnu-build]", errors)
    _require_str(dxb, "patch_dir", f"{where} [darwin-xnu-build]", errors)

    runner = _require_table(data, "runner", where, errors)
    for key in (
        "label",
        "image",
        "image_version",
        "os_version",
        "xcode_version",
        "xcode_build",
        "apple_clang_version",
        "python_version",
    ):
        _require_str(runner, key, f"{where} [runner]", errors)

    config = _require_table(data, "config", where, errors)
    _require_str(config, "kernel_config", f"{where} [config]", errors)
    _require_str(config, "target_arch", f"{where} [config]", errors)

    hfs = _require_table(data, "hfs", where, errors)
    if hfs:
        for key in (
            "name",
            "url",
            "version",
            "tag",
            "license",
            "archive_url",
            "verified_with",
        ):
            _require_str(hfs, key, f"{where} [hfs]", errors)
        tag_object = _require_commit(hfs, "tag_object", f"{where} [hfs]", errors)
        commit = _require_commit(hfs, "commit", f"{where} [hfs]", errors)
        if (
            tag_object
            and commit
            and tag_object == commit
        ):
            errors.append(
                f"{where} [hfs]: annotated tag_object and dereferenced commit must differ"
            )
        _require_sha256(hfs, "tarball_sha256", f"{where} [hfs]", errors)
        size = hfs.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            errors.append(f"{where} [hfs]: size must be a positive integer")
        archive_url = hfs.get("archive_url")
        if isinstance(archive_url, str) and commit and commit not in archive_url:
            errors.append(f"{where} [hfs]: archive_url must reference commit {commit}")


def _validate_boot(data: dict, errors: list[str]) -> None:
    where = "pins/boot.toml"
    policy = _require_table(data, "policy", where, errors)
    _require_str(policy, "mode", f"{where} [policy]", errors)
    _require_str(policy, "adr", f"{where} [policy]", errors)
    if policy and policy.get("upstream_boot_code_pinned") is not False:
        errors.append(f"{where} [policy]: upstream_boot_code_pinned must be false")

    references = _require_table(data, "references", where, errors)
    if not references:
        errors.append(f"{where}: [references] must define at least one reference spec")
    for name, ref in references.items():
        if not isinstance(ref, dict):
            errors.append(f"{where}: reference {name!r} must be a table")
            continue
        _require_str(ref, "version", f"{where} [references.{name}]", errors)
        _require_str(ref, "url", f"{where} [references.{name}]", errors)

    components = data.get("components")
    if not isinstance(components, list) or not components:
        errors.append(f"{where}: [[components]] must be a non-empty list")
        components = []
    for index, component in enumerate(components):
        label = f"{where} components[{index}]"
        if not isinstance(component, dict):
            errors.append(f"{label}: must be a table")
            continue
        _require_str(component, "name", label, errors)
        _require_str(component, "owner", label, errors)
        _require_str(component, "test_baseline", label, errors)
        if component.get("external_source") is not False:
            errors.append(f"{label}: external_source must be false")

    apple = _require_table(data, "apple", where, errors)
    d22ap = _require_table(apple, "d22ap", f"{where} [apple]", errors)
    for key in ("logical_name", "kind", "lock_entry", "storage_policy", "format"):
        _require_str(d22ap, key, f"{where} [apple.d22ap]", errors)
    _require_str_list(d22ap, "validation", f"{where} [apple.d22ap]", errors)

    for path, key, value in _walk_items(data):
        if key == "commit":
            errors.append(f"{where}: must not pin upstream boot-chain code commit ({path})")
    for path, value in _walk_strings(data):
        if value.startswith("http") and BOOT_FORBIDDEN_URL_RE.search(value):
            errors.append(f"{where}: forbidden upstream boot-chain URL at {path}: {value}")


def _validate_linux_reference(data: dict, errors: list[str]) -> None:
    where = "pins/linux-reference.toml"
    mainline = _require_table(data, "mainline", where, errors)
    _require_str(mainline, "url", f"{where} [mainline]", errors)
    _require_str(mainline, "tag", f"{where} [mainline]", errors)
    _require_commit(mainline, "tag_object", f"{where} [mainline]", errors)
    _require_commit(mainline, "commit", f"{where} [mainline]", errors)
    _require_str_list(mainline, "paths", f"{where} [mainline]", errors)

    raphael = _require_table(data, "raphael-dts", where, errors)
    _require_str(raphael, "url", f"{where} [raphael-dts]", errors)
    _require_str(raphael, "branch", f"{where} [raphael-dts]", errors)
    _require_commit(raphael, "commit", f"{where} [raphael-dts]", errors)
    _require_str_list(raphael, "paths", f"{where} [raphael-dts]", errors)


def _validate_wifi(data: dict, errors: list[str]) -> None:
    where = "pins/wifi.toml"
    linux = _require_table(data, "cfg80211_mac80211", where, errors)
    _require_str(linux, "url", f"{where} [cfg80211_mac80211]", errors)
    _require_str(linux, "tag", f"{where} [cfg80211_mac80211]", errors)
    _require_commit(linux, "tag_object", f"{where} [cfg80211_mac80211]", errors)
    _require_commit(linux, "commit", f"{where} [cfg80211_mac80211]", errors)
    _require_str_list(linux, "paths", f"{where} [cfg80211_mac80211]", errors)

    wpa = _require_table(data, "wpa_supplicant", where, errors)
    _require_str(wpa, "url", f"{where} [wpa_supplicant]", errors)
    _require_str(wpa, "version", f"{where} [wpa_supplicant]", errors)
    _require_str(wpa, "tag", f"{where} [wpa_supplicant]", errors)
    _require_commit(wpa, "tag_object", f"{where} [wpa_supplicant]", errors)
    _require_commit(wpa, "commit", f"{where} [wpa_supplicant]", errors)
    _require_str(wpa, "release_url", f"{where} [wpa_supplicant]", errors)
    _require_sha256(wpa, "release_sha256", f"{where} [wpa_supplicant]", errors)


def _validate_gpu_userland(data: dict, errors: list[str]) -> None:
    where = "pins/gpu-userland.toml"
    policy = _require_table(data, "policy", where, errors)
    if policy and policy.get("prebuilt_binaries_allowed") is not False:
        errors.append(f"{where} [policy]: prebuilt_binaries_allowed must be false")
    _require_str(policy, "architecture", f"{where} [policy]", errors)

    turnip = _require_table(data, "turnipmetal", where, errors)
    for key in (
        "name", "version", "branch", "license", "import_scope",
        "excluded_scope", "verified_with", "fetch_note",
    ):
        _require_str(turnip, key, f"{where} [turnipmetal]", errors)
    _require_commit(turnip, "commit", f"{where} [turnipmetal]", errors)
    _require_sha256(turnip, "archive_sha256", f"{where} [turnipmetal]", errors)
    archive_url = _require_str(turnip, "archive_url", f"{where} [turnipmetal]", errors)
    if archive_url is not None:
        if not archive_url.startswith("https://"):
            errors.append(f"{where} [turnipmetal]: archive_url must be an https URL")
        commit = turnip.get("commit")
        if isinstance(commit, str) and commit and commit not in archive_url:
            errors.append(f"{where} [turnipmetal]: archive_url must reference commit {commit}")
    turnip_size = turnip.get("archive_size")
    if not isinstance(turnip_size, int) or isinstance(turnip_size, bool) or turnip_size <= 0:
        errors.append(f"{where} [turnipmetal]: archive_size must be a positive integer")
    _require_str_list(turnip, "import_candidates", f"{where} [turnipmetal]", errors)

    mesa = _require_table(data, "mesa", where, errors)
    _require_str(mesa, "url", f"{where} [mesa]", errors)
    _require_str(mesa, "tag", f"{where} [mesa]", errors)
    _require_commit(mesa, "tag_object", f"{where} [mesa]", errors)
    _require_commit(mesa, "commit", f"{where} [mesa]", errors)
    _require_str_list(mesa, "reference_paths", f"{where} [mesa]", errors)

    llvm = _require_table(data, "llvm", where, errors)
    _require_str(llvm, "url", f"{where} [llvm]", errors)
    _require_str(llvm, "version", f"{where} [llvm]", errors)
    _require_str(llvm, "tag", f"{where} [llvm]", errors)
    _require_commit(llvm, "tag_object", f"{where} [llvm]", errors)
    _require_commit(llvm, "commit", f"{where} [llvm]", errors)
    _require_str(llvm, "license", f"{where} [llvm]", errors)
    _require_str(llvm, "verified_with", f"{where} [llvm]", errors)
    for prefix in ("", "clang_", "lld_"):
        url_key = f"{prefix}release_url"
        sha_key = f"{prefix}release_sha256"
        size_key = f"{prefix}release_size"
        url = _require_str(llvm, url_key, f"{where} [llvm]", errors)
        if url is not None and not url.startswith("https://"):
            errors.append(f"{where} [llvm]: {url_key} must be an https URL")
        _require_sha256(llvm, sha_key, f"{where} [llvm]", errors)
        size = llvm.get(size_key)
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            errors.append(f"{where} [llvm]: {size_key} must be a positive integer")


def _validate_tooling(data: dict, errors: list[str]) -> None:
    where = "pins/tooling.toml"
    rootfs = _require_table(data, "rootfs_toolchain", where, errors)
    if rootfs:
        for key in (
            "name", "tag", "base_image", "dockerfile", "init_script",
            "kernel_version", "kernel_package_version", "kernel_source",
            "kernel_license", "apfs_fuse_source", "apfs_fuse_license",
            "lzfse_source", "lzfse_license", "lzfse_python_url",
            "lzfse_python_license", "ldid_url", "ldid_license", "verified_with",
            "host_test_requirements", "host_test_licenses",
        ):
            _require_str(rootfs, key, f"{where} [rootfs_toolchain]", errors)
        _require_commit(rootfs, "apfs_fuse_commit", f"{where} [rootfs_toolchain]", errors)
        _require_commit(rootfs, "lzfse_commit", f"{where} [rootfs_toolchain]", errors)
        for key in (
            "apfs_fuse_sha256", "lzfse_sha256", "lzfse_python_sha256",
            "ldid_sha256", "host_test_requirements_sha256",
        ):
            _require_sha256(rootfs, key, f"{where} [rootfs_toolchain]", errors)
        for key in ("apfs_fuse_archive_url", "lzfse_archive_url"):
            _require_str(rootfs, key, f"{where} [rootfs_toolchain]", errors)
        if not isinstance(rootfs.get("apfs_fuse_commit"), str) or rootfs["apfs_fuse_commit"] not in str(rootfs.get("apfs_fuse_archive_url", "")):
            errors.append(f"{where} [rootfs_toolchain]: apfs_fuse_archive_url must reference pinned commit")
        if not isinstance(rootfs.get("lzfse_commit"), str) or rootfs["lzfse_commit"] not in str(rootfs.get("lzfse_archive_url", "")):
            errors.append(f"{where} [rootfs_toolchain]: lzfse_archive_url must reference pinned commit")
        for key in ("guest_memory_mib", "guest_scratch_bytes"):
            value = rootfs.get(key)
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                errors.append(f"{where} [rootfs_toolchain]: {key} must be a positive integer")
        packages = rootfs.get("packages")
        if not isinstance(packages, dict) or not packages:
            errors.append(f"{where} [rootfs_toolchain.packages]: must be a non-empty table")
        else:
            for key, value in packages.items():
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"{where} [rootfs_toolchain.packages].{key}: must be a non-empty version string")
        host_packages = rootfs.get("host_test_packages")
        if not isinstance(host_packages, list) or not host_packages or not all(isinstance(item, str) and item.strip() for item in host_packages):
            errors.append(f"{where} [rootfs_toolchain]: host_test_packages must be a non-empty string list")
        builder = rootfs.get("builder_packages")
        if not isinstance(builder, dict) or not builder:
            errors.append(f"{where} [rootfs_toolchain.builder_packages]: must be a non-empty table")
        else:
            for key, value in builder.items():
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"{where} [rootfs_toolchain.builder_packages].{key}: must be a non-empty version string")
    ldid = _require_table(data, "ldid", where, errors)
    for key in ("version", "url", "tag", "release_url", "asset", "platform"):
        _require_str(ldid, key, f"{where} [ldid]", errors)
    _require_commit(ldid, "commit", f"{where} [ldid]", errors)
    _require_sha256(ldid, "sha256", f"{where} [ldid]", errors)
    size = ldid.get("size")
    if not isinstance(size, int) or not isinstance(size, bool) and size <= 0:
        errors.append(f"{where} [ldid]: size must be a positive integer")
    macos_asset = ldid.get("macosx_x86_64")
    if not isinstance(macos_asset, dict):
        errors.append(f"{where} [ldid.macosx_x86_64]: missing macOS x86_64 asset table")
    else:
        for key in ("name", "platform", "release_url", "asset", "license", "verified_with"):
            _require_str(macos_asset, key, f"{where} [ldid.macosx_x86_64]", errors)
        asset_url = macos_asset.get("release_url")
        if isinstance(asset_url, str) and not asset_url.startswith("https://"):
            errors.append(f"{where} [ldid.macosx_x86_64]: release_url must be an https URL")
        _require_sha256(macos_asset, "sha256", f"{where} [ldid.macosx_x86_64]", errors)
        macos_size = macos_asset.get("size")
        if not isinstance(macos_size, int) or isinstance(macos_size, bool) or macos_size <= 0:
            errors.append(f"{where} [ldid.macosx_x86_64]: size must be a positive integer")
        if macos_asset.get("platform") != "macosx-x86_64":
            errors.append(f"{where} [ldid.macosx_x86_64]: platform must be macosx-x86_64")

    python = _require_table(data, "python", where, errors)
    _require_str(python, "minimum_version", f"{where} [python]", errors)
    packages = python.get("package")
    if not isinstance(packages, list) or not packages:
        errors.append(f"{where}: [[python.package]] must be a non-empty list")
        packages = []
    for index, package in enumerate(packages):
        label = f"{where} python.package[{index}]"
        if not isinstance(package, dict):
            errors.append(f"{label}: must be a table")
            continue
        _require_str(package, "name", label, errors)
        version = _require_str(package, "version", label, errors)
        if version is not None and not PACKAGE_VERSION_RE.fullmatch(version):
            errors.append(f"{label}: invalid version {version!r}")
        _require_str(package, "source", label, errors)
        _require_str(package, "url", label, errors)
        _require_sha256(package, "sha256", label, errors)

    userland = _require_table(data, "userland_toolchain", where, errors)
    for key in (
        "target_triple",
        "target_arch",
        "min_os_version",
        "compiler",
        "linker",
        "signer",
        "compiler_pin",
        "linker_pin",
        "signer_pin",
        "sdk_input_id",
        "blocker_doc",
        "verified_with",
    ):
        _require_str(userland, key, f"{where} [userland_toolchain]", errors)
    if userland.get("schema_version") != 1:
        errors.append(f"{where} [userland_toolchain]: schema_version must be 1")
    if userland.get("status") not in {"blocked", "ready"}:
        errors.append(f"{where} [userland_toolchain]: status must be blocked or ready")
    if userland.get("status") == "blocked" and not userland.get("blocker"):
        errors.append(f"{where} [userland_toolchain]: blocker is required when blocked")
    if userland.get("status") == "ready":
        for key in (
            "macos_runner",
            "macos_runner_mode",
            "macos_runner_linker",
            "macos_runner_ldid_asset",
        ):
            _require_str(userland, key, f"{where} [userland_toolchain]", errors)
        if userland.get("macos_runner_mode") != "xcode-iphoneos-sdk":
            errors.append(f"{where} [userland_toolchain]: macos_runner_mode must be xcode-iphoneos-sdk")
        if userland.get("macos_runner_linker") != "xcode-ld":
            errors.append(f"{where} [userland_toolchain]: macos_runner_linker must be xcode-ld")
        if userland.get("macos_runner_ldid_asset") != "macosx_x86_64":
            errors.append(f"{where} [userland_toolchain]: macos_runner_ldid_asset must be macosx_x86_64")
    arch = userland.get("target_arch")
    triple = userland.get("target_triple")
    if arch not in {"arm64", "arm64e"}:
        errors.append(f"{where} [userland_toolchain]: target_arch must be arm64 or arm64e")
    if isinstance(triple, str) and not re.fullmatch(r"arm64e?-apple-ios\d+\.\d+", triple):
        errors.append(f"{where} [userland_toolchain]: invalid target_triple")
    elif isinstance(triple, str) and isinstance(arch, str) and not triple.startswith(f"{arch}-"):
        errors.append(f"{where} [userland_toolchain]: target_arch does not match target_triple")
    min_os = userland.get("min_os_version")
    if isinstance(min_os, str) and not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", min_os):
        errors.append(f"{where} [userland_toolchain]: invalid min_os_version")
    for key, expected in (("compiler", "clang"), ("linker", "ld64.lld"), ("signer", "ldid")):
        if userland.get(key) != expected:
            errors.append(f"{where} [userland_toolchain]: {key} must be {expected}")
    if userland.get("signing_flags") != ["-Cadhoc"]:
        errors.append(f"{where} [userland_toolchain]: signing_flags must be ['-Cadhoc']")
    if userland.get("prebuilt_target_binaries_allowed") is not False:
        errors.append(f"{where} [userland_toolchain]: prebuilt_target_binaries_allowed must be false")
    if userland.get("sdk_private_input") is not True:
        errors.append(f"{where} [userland_toolchain]: sdk_private_input must be true")
    _require_str_list(userland, "requirements", f"{where} [userland_toolchain]", errors)
    blocker_doc = userland.get("blocker_doc")
    if isinstance(blocker_doc, str) and (".." in Path(blocker_doc).parts or not blocker_doc.endswith(".md")):
        errors.append(f"{where} [userland_toolchain]: invalid blocker_doc")
    for ref_key in ("compiler_pin", "linker_pin", "signer_pin"):
        ref = userland.get(ref_key)
        if isinstance(ref, str) and not re.fullmatch(r"pins/[A-Za-z0-9_.-]+\.toml \[[A-Za-z0-9_.-]+\]", ref):
            errors.append(f"{where} [userland_toolchain]: invalid {ref_key} reference")

    dropbear = _require_table(data, "dropbear", where, errors)
    for key in (
        "name",
        "version",
        "url",
        "tag",
        "archive_url",
        "archive_sha256",
        "license",
        "adr",
        "verified_with",
    ):
        _require_str(dropbear, key, f"{where} [dropbear]", errors)
    _require_commit(dropbear, "commit", f"{where} [dropbear]", errors)
    _require_sha256(dropbear, "archive_sha256", f"{where} [dropbear]", errors)
    size = dropbear.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        errors.append(f"{where} [dropbear]: size must be a positive integer")
    if dropbear.get("version") != "2024.86":
        errors.append(f"{where} [dropbear]: version must be 2024.86")
    if dropbear.get("tag") != "DROPBEAR_2024.86":
        errors.append(f"{where} [dropbear]: tag must be DROPBEAR_2024.86")
    archive_url = dropbear.get("archive_url")
    if isinstance(archive_url, str) and isinstance(dropbear.get("tag"), str):
        if dropbear["tag"] not in archive_url:
            errors.append(
                f"{where} [dropbear]: archive_url must reference tag {dropbear['tag']}"
            )

    dtc = _require_table(data, "dtc_crosscheck", where, errors)
    if dtc:
        for key in (
            "name",
            "package",
            "package_version",
            "version",
            "source_url",
            "tag",
            "license",
            "linux_reference",
            "verified_with",
        ):
            _require_str(dtc, key, f"{where} [dtc_crosscheck]", errors)
        tag_object = _require_commit(
            dtc, "tag_object", f"{where} [dtc_crosscheck]", errors
        )
        commit = _require_commit(
            dtc, "commit", f"{where} [dtc_crosscheck]", errors
        )
        if tag_object and commit and tag_object == commit:
            errors.append(
                f"{where} [dtc_crosscheck]: annotated tag_object and "
                "dereferenced commit must differ"
            )
        for key in ("dtc_sha256", "fdtoverlay_sha256", "libfdt_sha256"):
            _require_sha256(dtc, key, f"{where} [dtc_crosscheck]", errors)
        for key in ("dtc_size", "fdtoverlay_size", "libfdt_size"):
            value = dtc.get(key)
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                errors.append(
                    f"{where} [dtc_crosscheck]: {key} must be a positive integer"
                )

    host = _require_table(data, "host_baseline", where, errors)
    for key in (
        "os",
        "os_version",
        "arch",
        "python",
        "clang",
        "gcc",
        "git",
        "docker",
        "qemu",
        "mtools",
        "hfsprogs",
        "lzfse_cli",
        "zstd",
    ):
        _require_str(host, key, f"{where} [host_baseline]", errors)

    guest = _require_table(data, "rootfs_guest", where, errors)
    _require_str(guest, "base_image", f"{where} [rootfs_guest]", errors)
    _require_str(guest, "strategy", f"{where} [rootfs_guest]", errors)

    runners = data.get("ci_runner")
    if not isinstance(runners, list) or not runners:
        errors.append(f"{where}: [[ci_runner]] must be a non-empty list")
        runners = []
    for index, runner in enumerate(runners):
        label = f"{where} ci_runner[{index}]"
        if not isinstance(runner, dict):
            errors.append(f"{label}: must be a table")
            continue
        _require_str(runner, "name", label, errors)
        _require_str(runner, "workflow", label, errors)
        _require_str(runner, "image", label, errors)
        name = runner.get("name", "")
        if isinstance(name, str) and name.startswith("macos"):
            _require_str(runner, "image_version", label, errors)
            _require_str(runner, "xcode", label, errors)


VALIDATORS = {
    "xnu.toml": _validate_xnu,
    "boot.toml": _validate_boot,
    "linux-reference.toml": _validate_linux_reference,
    "wifi.toml": _validate_wifi,
    "gpu-userland.toml": _validate_gpu_userland,
    "tooling.toml": _validate_tooling,
}


def _validate_userland_pin_refs(root: Path, loaded: dict[str, dict], errors: list[str]) -> None:
    tooling = loaded.get("tooling.toml")
    if not isinstance(tooling, dict):
        return
    userland = tooling.get("userland_toolchain")
    if not isinstance(userland, dict):
        return
    for ref_key in ("compiler_pin", "linker_pin", "signer_pin"):
        ref = userland.get(ref_key)
        if not isinstance(ref, str):
            continue
        match = re.fullmatch(r"pins/([A-Za-z0-9_.-]+\.toml) \[([A-Za-z0-9_.-]+)\]", ref)
        if not match:
            continue
        file_name, table_name = match.groups()
        target_pin = loaded.get(file_name)
        if not isinstance(target_pin, dict):
            errors.append(f"pins/tooling.toml [userland_toolchain]: {ref_key} points to missing pin file pins/{file_name}")
            continue
        table = target_pin.get(table_name)
        if not isinstance(table, dict):
            errors.append(f"pins/tooling.toml [userland_toolchain]: {ref_key} points to missing pin table pins/{file_name} [{table_name}]")
            continue
        if not isinstance(table.get("commit"), str) or not COMMIT_RE.fullmatch(table["commit"]):
            errors.append(f"pins/tooling.toml [userland_toolchain]: {ref_key} pin table has invalid commit")
        if not isinstance(table.get("license"), str) or not table["license"].strip():
            errors.append(f"pins/tooling.toml [userland_toolchain]: {ref_key} pin table has no license")
    llvm_ref = userland.get("compiler_pin")
    if llvm_ref == "pins/gpu-userland.toml [llvm]":
        llvm = loaded.get("gpu-userland.toml", {}).get("llvm", {})
        if not isinstance(llvm, dict) or not str(llvm.get("license", "")).startswith("Apache-2.0"):
            errors.append("pins/tooling.toml [userland_toolchain]: compiler_pin must reference the LLVM pin with LLVM license")
    # Ensure the blocker document exists when present in the repository tree.
    blocker_doc = userland.get("blocker_doc")
    if isinstance(blocker_doc, str) and blocker_doc.endswith(".md") and (root / "userland").is_dir():
        if not (root / blocker_doc).is_file():
            errors.append(f"pins/tooling.toml [userland_toolchain]: blocker_doc does not exist: {blocker_doc}")


def validate_pins(root: Path) -> list[str]:
    errors: list[str] = []
    pins_dir = root / "pins"
    loaded: dict[str, dict] = {}
    for name in PIN_FILES:
        path = pins_dir / name
        if not path.is_file():
            errors.append(f"missing pin file: pins/{name}")
            continue
        rel = f"pins/{name}"
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - report any parse failure
            errors.append(f"invalid TOML {rel}: {exc}")
            continue
        loaded[name] = data
        if data.get("schema_version") != 1:
            errors.append(f"{rel}: schema_version must be 1")
        VALIDATORS[name](data, errors)

        for item_path, value in _walk_strings(data):
            for label, pattern in PRIVATE_VALUE_PATTERNS:
                if pattern.search(value):
                    errors.append(f"{rel}: {label} leaked at {item_path}: {value!r}")
        for item_path, key, value in _walk_items(data):
            if isinstance(value, str) and key in {
                "url",
                "release_url",
                "clang_release_url",
                "lld_release_url",
            }:
                if not value.startswith("https://"):
                    errors.append(f"{rel}: {item_path} must be an https URL, got {value!r}")
    _validate_userland_pin_refs(root, loaded, errors)
    return errors


def _copy_pins(tmp: Path) -> Path:
    pins_dir = tmp / "pins"
    shutil.copytree(ROOT / "pins", pins_dir)
    return pins_dir


def _replace_key(text: str, section: str, key: str, replacement: str) -> str:
    lines = text.splitlines(keepends=True)
    in_section = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped == f"[{section}]":
            in_section = True
            continue
        if in_section and stripped.startswith("["):
            break
        if in_section and stripped.startswith(f"{key} ="):
            lines[index] = f"{replacement}\n"
            break
    return "".join(lines)


def _remove_key(text: str, section: str, key: str) -> str:
    lines = text.splitlines(keepends=True)
    in_section = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped == f"[{section}]":
            in_section = True
            continue
        if in_section and stripped.startswith("["):
            break
        if in_section and stripped.startswith(f"{key} ="):
            del lines[index]
            break
    return "".join(lines)


class PinsValidationTest(unittest.TestCase):
    def test_repository_pins_are_valid(self) -> None:
        self.assertEqual(validate_pins(ROOT), [])

    def test_missing_pin_file_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            (pins_dir / "linux-reference.toml").unlink()
            errors = validate_pins(root)
            self.assertTrue(any("missing pin file: pins/linux-reference.toml" in e for e in errors))

    def test_missing_commit_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "xnu.toml"
            path.write_text(_remove_key(path.read_text(encoding="utf-8"), "xnu", "commit"), encoding="utf-8")
            errors = validate_pins(root)
            self.assertTrue(any("missing or empty commit" in e for e in errors))

    def test_malformed_commit_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "xnu.toml"
            text = _replace_key(path.read_text(encoding="utf-8"), "xnu", "commit", 'commit = "deadbeef"')
            path.write_text(text, encoding="utf-8")
            errors = validate_pins(root)
            self.assertTrue(any("40-char lowercase hex commit" in e for e in errors))

    def test_empty_version_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "xnu.toml"
            text = _replace_key(path.read_text(encoding="utf-8"), "xnu", "version", 'version = ""')
            path.write_text(text, encoding="utf-8")
            errors = validate_pins(root)
            self.assertTrue(any("missing or empty version" in e for e in errors))

    def test_hfs_pin_malformed_and_private_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "xnu.toml"
            text = _replace_key(
                path.read_text(encoding="utf-8"),
                "hfs",
                "tarball_sha256",
                'tarball_sha256 = "not-a-sha"',
            )
            path.write_text(text, encoding="utf-8")
            errors = validate_pins(root)
            self.assertTrue(
                any("pins/xnu.toml [hfs]: tarball_sha256 must be" in e for e in errors),
                errors,
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "xnu.toml"
            text = _replace_key(
                path.read_text(encoding="utf-8"), "hfs", "size", "size = 0"
            )
            path.write_text(text, encoding="utf-8")
            errors = validate_pins(root)
            self.assertTrue(
                any("pins/xnu.toml [hfs]: size must be a positive integer" in e for e in errors),
                errors,
            )

    def test_empty_package_version_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "tooling.toml"
            text = path.read_text(encoding="utf-8")
            text = text.replace('version = "0.12.6"', 'version = ""', 1)
            path.write_text(text, encoding="utf-8")
            errors = validate_pins(root)
            self.assertTrue(any("missing or empty version" in e for e in errors))

    def test_private_input_and_key_paths_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "tooling.toml"
            text = path.read_text(encoding="utf-8")
            text += '\n[leaked]\ninput_path = "inputs/apple/d22ap/base-d22ap.adt"\n'
            path.write_text(text, encoding="utf-8")
            errors = validate_pins(root)
            self.assertTrue(any("private input path leaked" in e for e in errors))

            path.write_text(
                path.read_text(encoding="utf-8") + 'key_path = "/home/user/.ssh/id_ed25519"\n',
                encoding="utf-8",
            )
            errors = validate_pins(root)
            joined = "\n".join(errors)
            self.assertIn("private key file path", joined)
            self.assertIn("home directory path", joined)

    def test_boot_toml_rejects_upstream_boot_code_pin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "boot.toml"
            text = path.read_text(encoding="utf-8")
            text += (
                '\n[forbidden]\n'
                'url = "https://github.com/UniXNU/UniXNU"\n'
                'commit = "0123456789abcdef0123456789abcdef01234567"\n'
            )
            path.write_text(text, encoding="utf-8")
            errors = validate_pins(root)
            joined = "\n".join(errors)
            self.assertIn("must not pin upstream boot-chain code commit", joined)
            self.assertIn("forbidden upstream boot-chain URL", joined)

    def test_invalid_toml_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            (pins_dir / "wifi.toml").write_text("not = [valid", encoding="utf-8")
            errors = validate_pins(root)
            self.assertTrue(any("invalid TOML pins/wifi.toml" in e for e in errors))

    def test_userland_toolchain_pin_mutations_fail(self) -> None:
        cases = (
            ("signing_flags", 'signing_flags = ["-S"]', "signing_flags must be ['-Cadhoc']"),
            ("status", 'status = "unknown"', "status must be blocked or ready"),
            (
                "compiler_pin",
                'compiler_pin = "pins/gpu-userland.toml [missing]"',
                "compiler_pin points to missing pin table",
            ),
            (
                "blocker_doc",
                'blocker_doc = "inputs/private.md"',
                "private input path leaked",
            ),
        )
        for key, replacement, needle in cases:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                pins_dir = _copy_pins(root)
                path = pins_dir / "tooling.toml"
                text = path.read_text(encoding="utf-8")
                pattern = re.compile(rf"^({re.escape(key)} = ).*$", re.MULTILINE)
                self.assertRegex(text, pattern, msg=f"anchor missing for {key}")
                path.write_text(pattern.sub(lambda m: replacement, text, count=1), encoding="utf-8")
                errors = validate_pins(root)
                self.assertTrue(any(needle in e for e in errors), errors)

    def test_dtc_crosscheck_pin_mutations_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "tooling.toml"
            text = path.read_text(encoding="utf-8")
            pattern = re.compile(
                r"^(dtc_sha256 = ).*$", re.MULTILINE
            )
            self.assertRegex(text, pattern)
            path.write_text(
                pattern.sub(
                    lambda m: m.group(1) + '"not-a-sha"', text, count=1
                ),
                encoding="utf-8",
            )
            errors = validate_pins(root)
            self.assertTrue(
                any(
                    "pins/tooling.toml [dtc_crosscheck]" in e
                    and "dtc_sha256 must be" in e
                    for e in errors
                ),
                errors,
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "boot.toml"
            text = path.read_text(encoding="utf-8")
            path.write_text(
                text.replace(
                    'url = "https://github.com/torvalds/linux/blob/adc218676eef25575469234709c2d87185ca223a/scripts/dtc/libfdt/fdt_overlay.c"',
                    'url = ""',
                    1,
                ),
                encoding="utf-8",
            )
            errors = validate_pins(root)
            self.assertTrue(
                any(
                    "references.libfdt-overlay" in e and "missing or empty url" in e
                    for e in errors
                ),
                errors,
            )

    def test_ldid_macos_asset_mutations_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "tooling.toml"
            original = path.read_text(encoding="utf-8")
            cases = (
                (
                    'sha256 = "d15baf446b7908b202210f3d852e8ba794c6fba4d7f83fe55f9db89b2a2ff9f6"',
                    'sha256 = "bad"',
                    "sha256 must be a 64-char lowercase hex sha256",
                ),
                (
                    "size = 3234544",
                    "size = 0",
                    "size must be a positive integer",
                ),
                (
                    'platform = "macosx-x86_64"',
                    'platform = "linux-x86_64"',
                    "platform must be macosx-x86_64",
                ),
            )
            for old, new, needle in cases:
                with self.subTest(needle=needle):
                    self.assertIn(old, original)
                    path.write_text(original.replace(old, new, 1), encoding="utf-8")
                    errors = validate_pins(root)
                    self.assertTrue(any(needle in e for e in errors), errors)
            path.write_text(original, encoding="utf-8")

    def test_turnipmetal_b1_pin_mutations_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "gpu-userland.toml"
            original = path.read_text(encoding="utf-8")
            cases = (
                (
                    'commit = "c84ebbe5011923757825a0e3c980fcba08983913"',
                    'commit = "c84ebbe"',
                    "must be a 40-char lowercase hex commit",
                ),
                (
                    'archive_sha256 = "dfe0b02f0c47c5a4ac8c8b3a3b7aeda0a3896e586a4b2760b9de40fdf73cc607"',
                    'archive_sha256 = "bad"',
                    "archive_sha256 must be a 64-char lowercase hex sha256",
                ),
                (
                    "archive_size = 3593965",
                    "archive_size = 0",
                    "archive_size must be a positive integer",
                ),
                (
                    'archive_url = "https://github.com/yzddmr6/TurnipMetal/archive/c84ebbe5011923757825a0e3c980fcba08983913.tar.gz"',
                    'archive_url = "https://github.com/yzddmr6/TurnipMetal/archive/deadbeef.tar.gz"',
                    "archive_url must reference commit",
                ),
            )
            for old, new, needle in cases:
                with self.subTest(needle=needle):
                    self.assertIn(old, original)
                    path.write_text(original.replace(old, new, 1), encoding="utf-8")
                    errors = validate_pins(root)
                    self.assertTrue(any(needle in e for e in errors), errors)

    def test_llvm_archive_hash_and_size_mutations_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins_dir = _copy_pins(root)
            path = pins_dir / "gpu-userland.toml"
            original = path.read_text(encoding="utf-8")
            for old, new, needle in (
                (
                    'release_sha256 = "a8b141cbfa13f50d84ce545899bd311aaa60d59dfbf7f3a0cf84f25badc1544d"',
                    'release_sha256 = "not-a-sha"',
                    "release_sha256 must be a 64-char lowercase hex sha256",
                ),
                (
                    "clang_release_size = 23507412",
                    "clang_release_size = 0",
                    "clang_release_size must be a positive integer",
                ),
                (
                    'lld_release_url = "https://github.com/llvm/llvm-project/releases/download/llvmorg-19.1.0/lld-19.1.0.src.tar.xz"',
                    'lld_release_url = "http://insecure.invalid/lld.tar.xz"',
                    "lld_release_url must be an https URL",
                ),
            ):
                with self.subTest(needle=needle):
                    path.write_text(original.replace(old, new, 1), encoding="utf-8")
                    errors = validate_pins(root)
                    self.assertTrue(any(needle in e for e in errors), errors)
            path.write_text(original, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
