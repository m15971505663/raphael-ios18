#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Git worktree provisioning and private-input sharing for raphael-ios18.

Invariants enforced here:
- Worktrees are placed outside the main working tree (default sibling
  <main_root>/../worktrees/<name>).
- Private inputs, lock files and caches are never copied or modified:
  - real directory `inputs/` (matches `/inputs/*` in .gitignore) with symlinked
    children pointing to the main checkout's `inputs/` entries;
  - `boards/raphael/{firmware,device}.lock.toml` symlinked to main checkout
    (matched by exact .gitignore entries); never written by tools;
  - real `research/xnu/` with only the bare caches (`xnu.git`,
    `darwin-xnu-build.git`) symlinked; the mutable `darwin-xnu-build` checkout
    is per-worktree so concurrent `xnu-tree sync` never touch one checkout;
  - real `research/inputs/` with symlinked children for shared tarballs/git caches
    (fetchers use unique temp names and fetch locks for concurrent safety);
  - `../` lock paths resolve read-only via `artifacts/raphael-worktree.json`
    (`shared_root`), handled by `tools/inputs`.
- Bootstrap ends by asserting `git status --porcelain` is clean, so a broken
  ignore/link rule fails loudly instead of leaving dirty worktrees.
- Removal never uses `git worktree remove --force` or `git branch -D` and
  refuses dirty worktrees or commits not merged into the base ref.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

WORKTREE_META_REL = "artifacts/raphael-worktree.json"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
DEFAULT_WORKTREES_DIRNAME = "worktrees"
LOCK_RELATIVE_PATHS = (
    "boards/raphael/firmware.lock.toml",
    "boards/raphael/device.lock.toml",
)
# Only immutable bare caches are shared in research/xnu; mutable checkouts
# (`darwin-xnu-build`) are created per worktree.
XNU_CACHE_CHILDREN = ("xnu.git", "darwin-xnu-build.git")


class WorktreeError(RuntimeError):
    """User-facing worktree operation error."""


def _run_git(
    args: list[str], cwd: Path, *, check: bool = True
) -> subprocess.CompletedProcess[str]:
    cp = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if check and cp.returncode != 0:
        detail = (cp.stderr or cp.stdout).strip().splitlines()
        raise WorktreeError(
            f"git {' '.join(args[:2])} failed (rc={cp.returncode}): "
            + (detail[-1] if detail else "unknown git error")
        )
    return cp


def _load_inputs_module(wt_root: Path):
    path = wt_root / "tools" / "inputs"
    if not path.is_file():
        raise WorktreeError(f"worktree missing tools/inputs: {path}")
    loader = importlib.machinery.SourceFileLoader("raphael_wt_inputs", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise WorktreeError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


def _read_meta(wt_root: Path) -> dict | None:
    marker = wt_root / WORKTREE_META_REL
    try:
        if not marker.is_file() or marker.is_symlink():
            return None
        data = json.loads(marker.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def resolve_main_root(root: Path | str) -> Path:
    path = Path(root).resolve()
    meta = _read_meta(path)
    if meta:
        shared = meta.get("shared_root")
        if isinstance(shared, str) and shared:
            candidate = Path(shared).resolve()
            if candidate.is_dir():
                return candidate
    return path


def _ensure_real_dir(path: Path) -> None:
    if path.is_symlink():
        raise WorktreeError(f"refusing to write through symlinked directory: {path}")
    path.mkdir(parents=True, exist_ok=True)


def _symlink_children(src_dir: Path, dst_dir: Path, only: tuple[str, ...] | None = None) -> list[str]:
    _ensure_real_dir(dst_dir)
    linked: list[str] = []
    if not src_dir.is_dir():
        return linked
    for child in sorted(src_dir.iterdir(), key=lambda p: p.name):
        if only is not None and child.name not in only:
            continue
        target = dst_dir / child.name
        if target.exists() or target.is_symlink():
            # Never overwrite existing tracked files (e.g. inputs/.gitkeep).
            continue
        os.symlink(str(child), str(target))
        linked.append(child.name)
    return linked


def bootstrap_worktree(root: Path | str, worktree: Path | str) -> dict:
    main_root = resolve_main_root(root)
    wt = Path(worktree).resolve()
    if wt == main_root:
        raise WorktreeError("refusing to bootstrap main checkout as a worktree")
    if not (wt / ".git").exists():
        raise WorktreeError(f"not a git worktree/checkout (.git missing): {wt}")

    # 1. inputs/: real dir with per-child symlinks (ignored by /inputs/*).
    _ensure_real_dir(main_root / "inputs")
    linked_inputs = _symlink_children(main_root / "inputs", wt / "inputs")

    # 2. private lock files: symlink to main's lock (never written or rewritten).
    linked_locks: list[str] = []
    for rel in LOCK_RELATIVE_PATHS:
        src = main_root / rel
        dst = wt / rel
        if dst.exists() or dst.is_symlink():
            continue
        if src.is_file():
            _ensure_real_dir(dst.parent)
            os.symlink(str(src), str(dst))
            linked_locks.append(rel)

    # 3. research/xnu: link only bare git caches; mutable checkout stays local.
    _ensure_real_dir(main_root / "research" / "xnu")
    xnu_children = _symlink_children(
        main_root / "research" / "xnu", wt / "research" / "xnu", only=XNU_CACHE_CHILDREN
    )

    # 4. research/inputs: link top-level children (archives & git caches).
    _ensure_real_dir(main_root / "research" / "inputs")
    research_inputs_children = _symlink_children(
        main_root / "research" / "inputs", wt / "research" / "inputs"
    )

    # 5. Record shared_root pointer in gitignored artifacts/.
    _ensure_real_dir(wt / "artifacts")
    meta_path = wt / WORKTREE_META_REL
    if meta_path.is_symlink():
        raise WorktreeError(f"refusing to overwrite symlink metadata file: {meta_path}")
    meta = {
        "schema_version": 1,
        "shared_root": str(main_root),
        "worktree": str(wt),
    }
    tmp_meta = meta_path.with_name(meta_path.name + f".{os.getpid()}.tmp")
    tmp_meta.write_text(json.dumps(meta, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_meta, meta_path)
    os.chmod(meta_path, 0o600)

    status = _run_git(["status", "--porcelain"], wt).stdout
    if status.strip():
        raise WorktreeError(
            f"worktree is dirty after bootstrap (gitignore/symlink mismatch): "
            + "; ".join(status.splitlines()[:10])
        )
    return {
        "main_root": str(main_root),
        "worktree": str(wt),
        "linked_inputs": linked_inputs,
        "linked_locks": linked_locks,
        "linked_xnu_cache": xnu_children,
        "linked_research_inputs": research_inputs_children,
        "clean": True,
    }


def add_worktree(
    root: Path | str,
    name: str,
    *,
    branch: str | None = None,
    base: str = "HEAD",
    worktrees_root: Path | str | None = None,
) -> dict:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise WorktreeError(
            f"invalid worktree name {name!r}: expected [A-Za-z0-9][A-Za-z0-9_-]{{0,63}}"
        )
    main_root = resolve_main_root(root)
    wt_base = (
        Path(worktrees_root).resolve()
        if worktrees_root is not None
        else (main_root.parent / DEFAULT_WORKTREES_DIRNAME).resolve()
    )
    if wt_base == main_root or wt_base.is_relative_to(main_root):
        raise WorktreeError(
            f"worktrees root must be outside the main checkout: {wt_base}"
        )
    target = (wt_base / name).resolve()
    if target.parent != wt_base or target.is_relative_to(main_root):
        raise WorktreeError(f"invalid worktree target path: {target}")

    branch_name = branch or f"feat/{name}"
    _run_git(["check-ref-format", "--branch", branch_name], main_root)
    _run_git(["rev-parse", "--verify", f"{base}^{{commit}}"], main_root)

    existed_before = target.exists()
    if existed_before and (not target.is_dir() or any(target.iterdir())):
        raise WorktreeError(f"target directory already exists and is not empty: {target}")

    wt_base.mkdir(parents=True, exist_ok=True)
    try:
        _run_git(
            ["worktree", "add", "-b", branch_name, str(target), base],
            main_root,
        )
        summary = bootstrap_worktree(main_root, target)
    except Exception:
        # Clean up only artifacts created by this failed add; never delete a
        # directory that existed before we started.
        try:
            _run_git(["worktree", "remove", "--force", str(target)], main_root, check=False)
        except WorktreeError:
            pass
        if not existed_before and target.exists():
            shutil.rmtree(target, ignore_errors=True)
        _run_git(["worktree", "prune"], main_root, check=False)
        raise

    return {
        "ok": True,
        "worktree": str(target),
        "branch": branch_name,
        "base": base,
        **summary,
    }


def check_worktree(path: Path | str, *, full: bool = False) -> dict:
    wt = Path(path).resolve()
    errors: list[str] = []
    if not (wt / ".git").exists():
        errors.append("not a git worktree/checkout (.git missing)")
    meta = _read_meta(wt)
    shared_root = None
    if meta is not None:
        raw = meta.get("shared_root")
        if isinstance(raw, str) and Path(raw).is_dir():
            shared_root = str(Path(raw).resolve())
        else:
            errors.append(f"{WORKTREE_META_REL} has invalid shared_root")

    clean = False
    dirty_count = 0
    if (wt / ".git").exists():
        cp = _run_git(["status", "--porcelain"], wt, check=False)
        if cp.returncode != 0:
            errors.append("git status failed in worktree")
        else:
            lines = [ln for ln in cp.stdout.splitlines() if ln.strip()]
            dirty_count = len(lines)
            clean = dirty_count == 0
            if not clean:
                errors.append(f"worktree has {dirty_count} uncommitted/untracked change(s)")

    firmware_lock = wt / "boards/raphael/firmware.lock.toml"
    inputs_ok = False
    inputs_checked = 0
    if firmware_lock.is_file():
        try:
            inputs_mod = _load_inputs_module(wt)
            inputs_checked, lock_errors = inputs_mod.verify_lock(
                wt, firmware_lock, hash_files=full
            )
            if lock_errors:
                errors.extend(lock_errors)
            else:
                inputs_ok = True
        except Exception as exc:  # noqa: BLE001 - report lock parse failure safely
            errors.append(f"firmware lock verification error: {type(exc).__name__}")
    else:
        errors.append("firmware.lock.toml is missing (worktree not linked to private lock)")

    ok = not errors and clean and inputs_ok
    return {
        "ok": ok,
        "worktree": str(wt),
        "shared_root": shared_root,
        "clean": clean,
        "dirty_count": dirty_count,
        "inputs_ok": inputs_ok,
        "inputs_checked": inputs_checked,
        "hash_files": full,
        "errors": errors,
    }


def list_worktrees(root: Path | str) -> list[dict]:
    main_root = resolve_main_root(root)
    out = _run_git(["worktree", "list", "--porcelain"], main_root).stdout
    items: list[dict] = []
    cur: dict = {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            if cur:
                wt_path = Path(cur["worktree"])
                meta = _read_meta(wt_path) if wt_path.is_dir() else None
                cur["managed"] = bool(meta and meta.get("shared_root"))
                items.append(cur)
                cur = {}
            continue
        key, _, val = line.partition(" ")
        if key == "worktree":
            cur["worktree"] = val
        elif key == "branch":
            cur["branch"] = val.removeprefix("refs/heads/")
        elif key in ("bare", "detached"):
            cur[key] = True
    return items


def _resolve_target_arg(root: Path, target: str | Path) -> Path:
    t = Path(target)
    if t.exists():
        return t.resolve()
    s = str(target)
    if NAME_RE.fullmatch(s):
        candidate = root.parent / DEFAULT_WORKTREES_DIRNAME / s
        if candidate.exists():
            return candidate.resolve()
    return t.resolve()


def remove_worktree(
    root: Path | str,
    target: Path | str,
    *,
    base_ref: str = "main",
    delete_branch: bool = False,
) -> dict:
    main_root = resolve_main_root(root)
    wt = _resolve_target_arg(main_root, target)
    if wt == main_root:
        raise WorktreeError("refusing to remove the main checkout")
    registered = {Path(item["worktree"]).resolve() for item in list_worktrees(main_root)}
    if wt not in registered:
        raise WorktreeError(f"path is not a registered git worktree: {wt}")

    status = _run_git(["status", "--porcelain"], wt, check=False)
    if status.returncode != 0:
        raise WorktreeError(f"cannot read git status of worktree: {wt}")
    if status.stdout.strip():
        raise WorktreeError(
            "worktree has uncommitted or untracked non-ignored changes; refusing to remove"
        )

    # Refuse if commits are reachable from neither base_ref nor origin/main.
    branches = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], wt, check=False)
    branch = branches.stdout.strip() if branches.returncode == 0 else ""
    for ref in (base_ref, f"origin/{base_ref}"):
        cp = _run_git(["rev-parse", "--verify", ref], main_root, check=False)
        if cp.returncode == 0:
            base_ref = ref
            break
    unmerged = _run_git(["rev-list", f"{base_ref}..HEAD"], wt, check=False)
    if unmerged.returncode == 0 and unmerged.stdout.strip():
        count = len(unmerged.stdout.splitlines())
        raise WorktreeError(
            f"worktree HEAD has {count} commit(s) not merged into {base_ref}; "
            "merge or push them first (refusing data loss)"
        )

    _run_git(["worktree", "remove", str(wt)], main_root)
    branch_deleted = False
    if delete_branch and branch and branch != "HEAD":
        _run_git(["branch", "-d", branch], main_root)
        branch_deleted = True
    return {
        "ok": True,
        "removed": str(wt),
        "branch": branch or None,
        "branch_deleted": branch_deleted,
    }
