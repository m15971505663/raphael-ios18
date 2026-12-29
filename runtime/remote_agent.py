#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Remote overlay transaction agent (T-M2-15).

Shipped by `tools/device overlay ... --via ssh` inside a deterministic streamed
USTAR payload together with `runtime/build.py`, `runtime/transaction.py` and the
built overlay package.  Runs on the device with the Python standard library
only and drives the T-M2-03 transaction engine through `LocalTransport`, which
maps device absolute paths onto the live root filesystem (`/`).

Protocol:
  argv: remote_agent.py <request.json> <runtime-dir>

  request.json:
    {"action": "install"|"verify"|"rollback",
     "version": "<expected version or rollback version, optional>",
     "root": "/"}

Prints a single result line prefixed with RAPHAEL_OVERLAY_RESULT= containing a
JSON object and exits 0 when the transaction succeeded, 1 otherwise.

The agent never shells out, never talks to the network, and never reads
private inputs; error strings only contain overlay target paths/messages from
the transaction engine.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

RESULT_PREFIX = "RAPHAEL_OVERLAY_RESULT="


def _load_transaction(runtime_dir: Path):
    path = runtime_dir / "transaction.py"
    if not path.is_file():
        raise RuntimeError(f"missing runtime transaction module: {path.name}")
    loader = importlib.machinery.SourceFileLoader(
        "raphael_device_remote_transaction", str(path)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError("cannot load runtime transaction module")
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def run(request: dict, runtime_dir: Path, payload_dir: Path) -> dict:
    if not isinstance(request, dict):
        return {"ok": False, "error": "request must be an object"}
    action = request.get("action")
    if action not in ("install", "verify", "rollback"):
        return {"ok": False, "error": f"unsupported action: {action!r}"}
    root = request.get("root", "/")
    if not isinstance(root, str) or not root.startswith("/"):
        return {"ok": False, "error": "request root must be an absolute path"}
    transaction = _load_transaction(runtime_dir)
    try:
        transport = transaction.LocalTransport(Path(root))
    except transaction.TransportError as exc:
        return {"ok": False, "error": str(exc)}
    package_path = payload_dir / "package.tar"
    if action == "rollback":
        version = request.get("version")
        if not isinstance(version, str) or not version:
            return {"ok": False, "error": "rollback requires a version"}
        try:
            return transaction.rollback_overlay(transport, version)
        except transaction.TransactionError as exc:
            return {"ok": False, "error": str(exc)}
    if not package_path.is_file():
        return {"ok": False, "error": "remote payload is missing package.tar"}
    if action == "install":
        expected = request.get("version")
        try:
            return transaction.install_overlay(
                transport,
                package_path,
                expected_version=expected if isinstance(expected, str) else None,
            )
        except transaction.TransactionError as exc:
            return {
                "ok": False,
                "error": str(exc),
                "rolled_back": bool(getattr(exc, "rolled_back", False)),
            }
    return transaction.verify_overlay(transport, package_path)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print(f"{RESULT_PREFIX}" + json.dumps({"ok": False, "error": "usage: remote_agent.py <request.json> <runtime-dir>"}, sort_keys=True))
        return 1
    request_path = Path(args[0])
    runtime_dir = Path(args[1])
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
        result = run(request, runtime_dir, request_path.resolve().parent)
    except Exception as exc:  # noqa: BLE001 - report every remote failure as JSON
        result = {"ok": False, "error": f"remote agent failed: {exc}"}
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result.get("ok") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
