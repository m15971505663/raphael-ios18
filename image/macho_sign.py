#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Ad-hoc re-signing of rewritten arm64e Mach-O files with pinned ldid.

PAC instruction rewriting invalidates the embedded ``LC_CODE_SIGNATURE`` page
hashes.  Every rewritten binary is therefore re-signed with the pinned
``ldid v2.1.5-procursus8`` (``pins/tooling.toml [ldid]``) using ``-Cadhoc``
and the binary's original entitlements (preserved verbatim), matching the
repository signing rule recorded in AGENTS.md and userland/TOOLCHAIN.md.

The module never prints entitlements or private paths; errors are reduced to
the ldid exit code and a bounded, sanitized diagnostic.
"""
from __future__ import annotations

import argparse
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

LC_CODE_SIGNATURE = 0x1D
MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
MAX_DIAGNOSTIC = 300


class MachoSignError(RuntimeError):
    """A user-facing Mach-O signing failure."""


def has_code_signature(data: bytes) -> bool:
    """Return True when a thin/fat Mach-O carries a bounded LC_CODE_SIGNATURE."""
    if len(data) < 32:
        return False
    (magic,) = struct.unpack_from("<I", data, 0)
    if magic == MH_MAGIC_64:
        slices = [(0, len(data))]
    else:
        (fat_be,) = struct.unpack_from(">I", data, 0)
        if fat_be not in (FAT_MAGIC, FAT_MAGIC_64):
            return False
        if len(data) < 8:
            return False
        nfat = struct.unpack_from(">I", data, 4)[0]
        entry_size = 32 if fat_be == FAT_MAGIC_64 else 20
        if nfat == 0 or nfat > 64 or 8 + nfat * entry_size > len(data):
            return False
        slices = []
        for index in range(nfat):
            base = 8 + index * entry_size
            if fat_be == FAT_MAGIC_64:
                cputype, _sub, offset, size, _align, _res = struct.unpack_from(
                    ">IIQQII", data, base
                )
            else:
                cputype, _sub, offset, size, _align = struct.unpack_from(
                    ">IIIII", data, base
                )
            if cputype == 0x0100000C:
                slices.append((offset, size))
    for offset, size in slices:
        if offset + 32 > len(data) or size < 32:
            return False
        end = offset + size
        ncmds, sizeofcmds = struct.unpack_from("<II", data, offset + 16)
        cursor = offset + 32
        cmd_end = cursor + sizeofcmds
        if cmd_end > end:
            return False
        for _ in range(ncmds):
            if cursor + 8 > cmd_end:
                return False
            cmd, cmdsize = struct.unpack_from("<II", data, cursor)
            if cmdsize < 8 or cursor + cmdsize > cmd_end:
                return False
            if cmd == LC_CODE_SIGNATURE:
                if cmdsize < 16:
                    return False
                dataoff, datasize = struct.unpack_from("<II", data, cursor + 8)
                if datasize == 0 or offset + dataoff + datasize > len(data):
                    return False
                return True
            cursor += cmdsize
    return False


def _run_ldid(argv: list[str], path: Path, timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            timeout=timeout,
            env={
                "PATH": "/usr/bin:/bin",
                "LC_ALL": "C",
                "TZ": "UTC",
                "SOURCE_DATE_EPOCH": "0",
            },
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise MachoSignError(f"cannot run ldid: {type(exc).__name__}") from exc


def _sanitize(raw: bytes, path: Path) -> str:
    text = raw.decode("utf-8", errors="replace").strip()
    text = text.replace(str(path), "<binary>")
    if len(text) > MAX_DIAGNOSTIC:
        text = text[-MAX_DIAGNOSTIC:]
    return text


def extract_entitlements(path: Path, ldid_path: Path, *, timeout: int = 120) -> bytes:
    cp = _run_ldid([str(ldid_path), "-e", str(path)], path, timeout)
    if cp.returncode != 0:
        detail = _sanitize(cp.stderr or cp.stdout, path)
        raise MachoSignError(
            f"ldid -e failed (rc={cp.returncode}){': ' + detail if detail else ''}"
        )
    return cp.stdout


def resign_adhoc(
    path: Path,
    ldid_path: Path,
    *,
    timeout: int = 120,
    verify: bool = True,
) -> dict:
    """Re-sign ``path`` ad-hoc with preserved entitlements; returns safe metadata."""
    path = Path(path)
    ldid_path = Path(ldid_path)
    if not path.is_file() or path.is_symlink():
        raise MachoSignError("target is not a regular file")
    if not ldid_path.is_file() or not os.access(ldid_path, os.X_OK):
        raise MachoSignError("ldid tool is not executable")
    data = path.read_bytes()
    if len(data) < 32 or struct.unpack_from("<I", data, 0)[0] != MH_MAGIC_64:
        # Fat containers are handled by signing the file as a whole with ldid.
        (magic,) = struct.unpack_from("<I", data, 0) if len(data) >= 4 else (0,)
        if not (
            magic in (FAT_MAGIC, FAT_MAGIC_64)
            or (len(data) >= 4 and struct.unpack_from(">I", data, 0)[0] in (FAT_MAGIC, FAT_MAGIC_64))
        ):
            raise MachoSignError("target is not a supported Mach-O file")
    entitlements = extract_entitlements(path, ldid_path, timeout=timeout)
    entitlements_present = bool(entitlements.strip())
    temp_path: Path | None = None
    try:
        argv = [str(ldid_path), "-Cadhoc"]
        if entitlements_present:
            fd, name = tempfile.mkstemp(prefix="raphael-ents-", suffix=".plist")
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(entitlements)
                os.chmod(name, 0o600)
                temp_path = Path(name)
                argv.append(f"-S{name}")
                cp = _run_ldid(argv + [str(path)], path, timeout)
            finally:
                if temp_path is not None:
                    try:
                        temp_path.unlink()
                    except FileNotFoundError:
                        pass
        else:
            argv.append("-S")
            cp = _run_ldid(argv + [str(path)], path, timeout)
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass
    if cp.returncode != 0:
        detail = _sanitize(cp.stderr or cp.stdout, path)
        raise MachoSignError(
            f"ldid -Cadhoc failed (rc={cp.returncode}){': ' + detail if detail else ''}"
        )
    if verify:
        signed = path.read_bytes()
        if not has_code_signature(signed):
            raise MachoSignError("re-signed binary has no valid LC_CODE_SIGNATURE")
    return {
        "entitlements_present": entitlements_present,
        "entitlements_size": len(entitlements),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Re-sign a Mach-O ad-hoc with preserved entitlements."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sign_p = sub.add_parser("sign")
    sign_p.add_argument("--file", required=True)
    sign_p.add_argument("--ldid", required=True)
    args = parser.parse_args(argv)
    try:
        info = resign_adhoc(Path(args.file), Path(args.ldid))
        print(
            f"resigned: entitlements_present={str(info['entitlements_present']).lower()} "
            f"entitlements_size={info['entitlements_size']}"
        )
        return 0
    except (MachoSignError, OSError) as exc:
        print(f"macho-sign: FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
