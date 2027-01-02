#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Tests for tools/tasks and docs/tasks single-source migration (T-FW-05).

Failure-catching scope: dependency cycles, unknown numeric dependencies,
illegal status tokens, duplicate card IDs, missing done-card evidence, filename
vs heading ID mismatch, hand-edited/stale TASKS.md, non-card notes misclassified
as cards, migration loss, stale opening templates and ADR numbering drift.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parent.parent
TASKS_CLI = ROOT / "tools" / "tasks"


def _load_board_lib():
    path = ROOT / "tools" / "lib" / "tasks_board.py"
    loader = importlib.machinery.SourceFileLoader("test_tasks_board_lib", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


tb = _load_board_lib()


def write_card(
    root: Path,
    area: str,
    cid: str,
    *,
    status: str = "todo",
    deps: str = "无",
    body_extra: str = "",
    heading_id: str | None = None,
) -> Path:
    heading_cid = heading_id if heading_id is not None else cid
    lines = [
        f"# {heading_cid} — fixture {heading_cid}",
        "",
        f"- **状态**：{status}",
        f"- **依赖**：{deps}",
        "- **目标**：单元测试夹具",
    ]
    if body_extra:
        lines.append(body_extra)
    path = root / "docs" / "tasks" / area / f"{cid}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def run_cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TASKS_CLI), *args, "--root", str(root)],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


class TaskBoardFixtureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="fw05-tasks-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_generate_list_and_skip_non_card_notes(self) -> None:
        write_card(
            self.root,
            "M0",
            "T-M0-01",
            status="done",
            body_extra="- **证据**：验收 commit `deadbeef`",
        )
        write_card(self.root, "M1", "T-M1-PRE-01", status="done", body_extra="- **证据**：commit `abc1234`")
        write_card(self.root, "M1", "T-M1-01", status="doing", deps="T-M0-01, T-M1-PRE-01")
        notes_dir = self.root / "docs" / "tasks" / "M1"
        for note in ("README.md", "GATE.md", "RISKS.md", "T-M1-99-notes.md"):
            (notes_dir / note).write_text("not a card at all\n", encoding="utf-8")

        gen = run_cli(self.root, "generate")
        self.assertEqual(gen.returncode, 0, gen.stderr)
        board = (self.root / "docs" / "TASKS.md").read_text(encoding="utf-8")
        self.assertIn("本文件由 `tools/tasks generate`", board)
        self.assertIn("T-M1-01", board)
        self.assertIn("T-M0-01", board)
        self.assertNotIn("T-M1-99", board)

        val = run_cli(self.root, "validate", "--check-board")
        self.assertEqual(val.returncode, 0, val.stderr)

        lst = run_cli(self.root, "list", "--active", "--json")
        self.assertEqual(lst.returncode, 0, lst.stderr)
        import json

        rows = json.loads(lst.stdout)
        self.assertEqual([r["id"] for r in rows], ["T-M1-01"])
        self.assertEqual(rows[0]["deps"], ["T-M0-01", "T-M1-PRE-01"])

        # --print outputs the canonical board and must not overwrite a dirty file.
        board_path = self.root / "docs" / "TASKS.md"
        board_path.write_text(board + "\nmanual edit\n", encoding="utf-8")
        pr = run_cli(self.root, "generate", "--print")
        self.assertEqual(pr.returncode, 0, pr.stderr)
        self.assertEqual(pr.stdout, board)
        self.assertTrue(board_path.read_text(encoding="utf-8").endswith("manual edit\n"))

    def test_dependency_cycle_fails_and_fix_passes(self) -> None:
        write_card(self.root, "M1", "T-M1-01", deps="T-M1-02")
        p_b = write_card(self.root, "M1", "T-M1-02", deps="T-M1-01")
        rc = run_cli(self.root, "validate")
        self.assertNotEqual(rc.returncode, 0)
        self.assertIn("cycle", rc.stderr)
        self.assertIn("T-M1-01", rc.stderr)

        p_b.write_text(p_b.read_text(encoding="utf-8").replace("T-M1-01", "无"), encoding="utf-8")
        ok = run_cli(self.root, "validate")
        self.assertEqual(ok.returncode, 0, ok.stderr)

    def test_self_dependency_cycle_fails(self) -> None:
        write_card(self.root, "M2", "T-M2-03", deps="T-M2-03")
        rc = run_cli(self.root, "validate")
        self.assertNotEqual(rc.returncode, 0)
        self.assertIn("cycle", rc.stderr)

    def test_unknown_dependency_fails_and_range_note_ok(self) -> None:
        p = write_card(self.root, "M1", "T-M1-01", deps="T-M9-99")
        rc = run_cli(self.root, "validate")
        self.assertNotEqual(rc.returncode, 0)
        self.assertIn("unknown dependency T-M9-99", rc.stderr)

        write_card(self.root, "M1", "T-M1-02", deps="T-M1-01～02（T-M1-15 已延后）")
        # T-M1-01 range start is known; parenthetical T-M1-15 is not a dependency edge.
        ok = run_cli(self.root, "validate")
        self.assertNotEqual(ok.returncode, 0)  # only T-M9-99 on T-M1-01 is still invalid
        p.write_text(p.read_text(encoding="utf-8").replace("T-M9-99", "无"), encoding="utf-8")
        ok2 = run_cli(self.root, "validate")
        self.assertEqual(ok2.returncode, 0, ok2.stderr)

    def test_invalid_status_fails(self) -> None:
        p = write_card(self.root, "M0", "T-M0-02", status="almost-done")
        rc = run_cli(self.root, "validate")
        self.assertNotEqual(rc.returncode, 0)
        self.assertIn("invalid status", rc.stderr)

        p.write_text('status = "almost-done"\n- **依赖**：无\n', encoding="utf-8")
        rc2 = run_cli(self.root, "validate")
        self.assertNotEqual(rc2.returncode, 0)

    def test_duplicate_id_and_heading_filename_mismatch_fail(self) -> None:
        write_card(self.root, "M1", "T-M1-01")
        write_card(self.root, "engineering", "T-M1-01")
        rc = run_cli(self.root, "validate")
        self.assertNotEqual(rc.returncode, 0)
        self.assertIn("duplicate task ID T-M1-01", rc.stderr)

    def test_heading_filename_mismatch_alone_fails(self) -> None:
        write_card(self.root, "M1", "T-M1-02", heading_id="T-M1-03")
        rc = run_cli(self.root, "validate")
        self.assertNotEqual(rc.returncode, 0)
        self.assertIn("filename ID", rc.stderr)

    def test_done_without_evidence_fails(self) -> None:
        p = write_card(
            self.root,
            "M0",
            "T-M0-01",
            status="done",
            body_extra="- **证据**：验收 commit `a3bebb4`，测试通过",
        )
        ok = run_cli(self.root, "validate")
        self.assertEqual(ok.returncode, 0, ok.stderr)

        text = p.read_text(encoding="utf-8")
        stripped = text.replace("证据", "说明").replace("commit", "记录").replace("`a3bebb4`", "完成")
        p.write_text(stripped, encoding="utf-8")
        bad = run_cli(self.root, "validate")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("lacks acceptance evidence", bad.stderr)

    def test_hand_edited_board_detected_until_regenerated(self) -> None:
        write_card(self.root, "M2", "T-M2-16", status="blocked", deps="无")
        self.assertEqual(run_cli(self.root, "generate").returncode, 0)
        board_path = self.root / "docs" / "TASKS.md"
        board_path.write_text(board_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

        plain = run_cli(self.root, "validate")
        self.assertEqual(plain.returncode, 0, plain.stderr)
        checked = run_cli(self.root, "validate", "--check-board")
        self.assertNotEqual(checked.returncode, 0)
        self.assertIn("out of sync", checked.stderr)

        self.assertEqual(run_cli(self.root, "generate").returncode, 0)
        self.assertEqual(run_cli(self.root, "validate", "--check-board").returncode, 0)


class RealRepositoryMigrationTest(unittest.TestCase):
    def expected_ids(self) -> set[str]:
        return (
            {f"T-M0-{i:02d}" for i in range(1, 11)}
            |             {f"T-M1-{i:02d}" for i in range(1, 82)}
            | {"T-M1-PRE-01", "T-M1-PRE-02", "T-M1-PRE-03", "T-M1-PRE-04", "T-M1-PRE-05", "T-M1-PRE-06", "T-M1-PRE-07", "T-M1-PRE-08", "T-M1-PRE-09", "T-M1-PRE-10", "T-M1-PRE-11", "T-M1-PRE-12"}
            | {f"T-M2-{i:02d}" for i in range(1, 25)}
            | {"T-M2-PRE-01"}
            | {f"T-FW-{i:02d}" for i in range(1, 9)}
            | {"T-M3-PRE-01", "T-M3-PRE-02", "T-M3-PRE-03", "T-M3-PRE-04", "T-M3-PRE-05", "T-M3-PRE-06", "T-M3-PRE-07"}
            |             {f"T-M3-{i:02d}" for i in range(1, 10)}
        )

    def test_exact_152_cards_and_status_and_original_evidence(self) -> None:
        cards, load_errors = tb.load_cards(ROOT)
        self.assertEqual(load_errors, [])
        self.assertEqual({c.id for c in cards}, self.expected_ids())
        self.assertEqual(len(cards), 152)
        by_id = {c.id: c for c in cards}
        self.assertEqual(by_id["T-M1-49"].status, "done")
        self.assertEqual(by_id["T-M1-50"].status, "done")
        self.assertEqual(by_id["T-M1-51"].status, "done")
        self.assertEqual(by_id["T-M1-52"].status, "done")
        self.assertEqual(by_id["T-M1-53"].status, "done")
        self.assertEqual(by_id["T-M1-54"].status, "done")
        self.assertEqual(by_id["T-M1-55"].status, "done")
        self.assertEqual(by_id["T-M1-56"].status, "done")
        self.assertEqual(by_id["T-M1-57"].status, "done")
        self.assertEqual(by_id["T-M1-58"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-10"].status, "done")
        self.assertEqual(by_id["T-M1-59"].status, "done")
        self.assertEqual(by_id["T-M1-60"].status, "done")
        self.assertEqual(by_id["T-M1-61"].status, "done")
        self.assertEqual(by_id["T-M1-62"].status, "done")
        self.assertEqual(by_id["T-M1-63"].status, "done")
        self.assertEqual(by_id["T-M1-64"].status, "done")
        self.assertEqual(by_id["T-M1-65"].status, "done")
        self.assertEqual(by_id["T-M1-66"].status, "done")
        self.assertEqual(by_id["T-M1-67"].status, "done")
        self.assertEqual(by_id["T-M1-68"].status, "done")
        self.assertEqual(by_id["T-M1-69"].status, "done")
        self.assertEqual(by_id["T-M1-70"].status, "done")
        self.assertEqual(by_id["T-M1-71"].status, "done")
        self.assertEqual(by_id["T-M1-72"].status, "done")
        self.assertEqual(by_id["T-M1-73"].status, "done")
        self.assertEqual(by_id["T-M1-74"].status, "done")
        self.assertEqual(by_id["T-M1-75"].status, "done")
        self.assertEqual(by_id["T-M1-76"].status, "done")
        self.assertEqual(by_id["T-M1-77"].status, "done")
        self.assertEqual(by_id["T-M1-78"].status, "done")
        self.assertEqual(by_id["T-M1-79"].status, "done")
        self.assertEqual(by_id["T-M3-01"].status, "done")
        self.assertEqual(by_id["T-M3-02"].status, "done")
        self.assertEqual(by_id["T-M3-03"].status, "done")
        self.assertEqual(by_id["T-M2-21"].status, "done")
        self.assertEqual(by_id["T-M2-22"].status, "done")
        self.assertEqual(by_id["T-M2-23"].status, "done")
        self.assertEqual(by_id["T-M2-24"].status, "done")
        self.assertEqual(by_id["T-M3-04"].status, "done")
        self.assertEqual(by_id["T-M3-05"].status, "done")
        self.assertEqual(by_id["T-M3-06"].status, "done")
        self.assertEqual(by_id["T-M3-07"].status, "done")
        self.assertEqual(by_id["T-M3-08"].status, "done")
        self.assertEqual(by_id["T-M3-09"].status, "todo")
        self.assertEqual(by_id["T-M1-80"].status, "done")
        self.assertEqual(by_id["T-M1-81"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-11"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-12"].status, "done")
        self.assertEqual(by_id["T-M1-40"].status, "done")
        self.assertEqual(by_id["T-M1-38"].status, "done")
        self.assertEqual(by_id["T-M1-41"].status, "done")
        self.assertEqual(by_id["T-M1-42"].status, "done")
        self.assertEqual(by_id["T-M1-43"].status, "done")
        self.assertEqual(by_id["T-M1-44"].status, "done")
        self.assertEqual(by_id["T-M1-45"].status, "done")
        self.assertEqual(by_id["T-M1-46"].status, "done")
        self.assertEqual(by_id["T-M1-47"].status, "done")
        self.assertEqual(by_id["T-M1-48"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-07"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-08"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-09"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-04"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-05"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-06"].status, "done")
        self.assertEqual(by_id["T-M1-39"].status, "done")
        self.assertEqual(by_id["T-M2-20"].status, "done")
        self.assertEqual(by_id["T-M1-37"].status, "done")
        self.assertEqual(by_id["T-FW-08"].status, "done")
        self.assertEqual(by_id["T-M1-36"].status, "done")
        self.assertEqual(by_id["T-M3-PRE-07"].status, "done")
        self.assertEqual(by_id["T-M2-PRE-01"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-03"].status, "done")
        self.assertEqual(by_id["T-M3-PRE-01"].status, "done")
        self.assertEqual(by_id["T-M3-PRE-02"].status, "done")
        self.assertEqual(by_id["T-M3-PRE-03"].status, "done")
        self.assertEqual(by_id["T-M3-PRE-04"].status, "todo")
        self.assertEqual(by_id["T-M3-PRE-05"].status, "done")
        self.assertEqual(by_id["T-M3-PRE-06"].status, "done")
        self.assertEqual(by_id["T-FW-06"].status, "done")
        self.assertEqual(by_id["T-FW-07"].status, "done")
        self.assertEqual(by_id["T-M1-PRE-02"].status, "done")
        by_id = {c.id: c for c in cards}
        for i in range(1, 6):
            self.assertEqual(by_id[f"T-FW-{i:02d}"].status, "done")
        by_id = {c.id: c for c in cards}
        self.assertEqual(by_id["T-M1-16"].status, "doing")
        self.assertEqual(by_id["T-M0-01"].status, "done")
        self.assertEqual(by_id["T-M1-15"].status, "blocked")
        self.assertEqual(by_id["T-M2-16"].status, "todo")
        self.assertIn("a3bebb4", by_id["T-M0-01"].text)
        self.assertIn("1d515c6", by_id["T-M1-16"].text)
        self.assertIn("52875929901", by_id["T-M1-35"].text)
        self.assertIn("245a1e9", by_id["T-M1-35"].text)
        self.assertIn("52605702062", by_id["T-M2-19"].text)

        _, errors = tb.validate_root(ROOT, check_board=True)
        self.assertEqual(errors, [])

        for rel in (
            "docs/tasks/M0/README.md",
            "docs/tasks/M1/README.md",
            "docs/tasks/M1/RISKS.md",
            "docs/tasks/M2/README.md",
            "docs/tasks/engineering/README.md",
        ):
            self.assertTrue((ROOT / rel).is_file(), rel)

        risks = (ROOT / "docs/tasks/M1/RISKS.md").read_text(encoding="utf-8")
        self.assertIn("T-M1-待决/风险登记", risks)
        self.assertIn("DEVELOPMENT 内核配置", risks)
        m2_readme = (ROOT / "docs/tasks/M2/README.md").read_text(encoding="utf-8")
        self.assertIn("设备离线期间的执行边界（2026-12-29 主控约定）", m2_readme)
        self.assertIn("规则时点说明", m2_readme)
        self.assertIn("历史约定", m2_readme)

    def test_board_size_and_active_rows(self) -> None:
        board_bytes = (ROOT / "docs/TASKS.md").read_bytes()
        self.assertLess(len(board_bytes), 20_000, f"TASKS.md too large: {len(board_bytes)}")
        cp = subprocess.run(
            [sys.executable, str(TASKS_CLI), "validate", "--check-board"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        board = board_bytes.decode("utf-8")
        self.assertIn("本文件由 `tools/tasks generate` 根据 `docs/tasks/**` 下的任务卡自动生成，请勿手工编辑", board)
        active_sec = board.split("## 2. 活动任务", 1)[1].split("## 3.", 1)[0]
        for cid in ("T-M1-15", "T-M1-16", "T-M2-16"):
            self.assertIn(cid, active_sec)
        self.assertIn("tasks/M1/T-M1-16.md", active_sec)
        self.assertNotIn("T-M1-待决", board)

    def test_subsystem_block_in_sync_with_evidence_tool(self) -> None:
        """Catches: docs/SUBSYSTEMS.md block drifting from tools/evidence renderer.

        Runs in ./tools/check so local pre-commit gate enforces the exact same
        byte-identical marked block as CI's `tools/evidence --check`.
        """
        ev_path = ROOT / "tools" / "evidence"
        loader = importlib.machinery.SourceFileLoader("ev_block_sync", str(ev_path))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        ev = importlib.util.module_from_spec(spec)
        loader.exec_module(ev)
        subsystems, errs = ev.scan_subsystems(ROOT)
        self.assertEqual(errs, [])
        expected_block = ev.render_subsystems_block(subsystems)
        text = (ROOT / "docs" / "SUBSYSTEMS.md").read_text(encoding="utf-8")
        self.assertIn(expected_block, text)
        cp = subprocess.run(
            [sys.executable, str(ev_path), "--check"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr + cp.stdout)

    def test_status_archive_and_compact_status(self) -> None:
        archive = ROOT / "docs/archive/status-2026-12.md"
        raw = archive.read_bytes()
        self.assertGreaterEqual(len(raw), 370_000)
        text = raw.decode("utf-8")
        for token in (
            "T-M2-12",
            "raphael_recovery_payload.h",
            "boot/recovery/README.md",
            "T-M1-15",
            "T-M2-02",
            "ifnet",
            "T-M2-10",
            "## 待取证项（board.toml）",
        ):
            self.assertIn(token, text)

        status_lines = (ROOT / "docs/STATUS.md").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(status_lines), 80)
        self.assertLessEqual(max(len(l) for l in status_lines), 600)
        status = "\n".join(status_lines)
        for token in (
            "2026-12-31",
            "M0 已验收",
            "T-M1-16",
            "电源+音量下 10–15 s",
            "1d515c6",
            "kernel_offset=0xF84000",
            "kernel_base=0x81004000",
            "24e3350441663628e4c95abe52c46bae577e7358c9effcc820b2dbbae70934a1",
            "artifacts/m1-ram-align/boot-daily-run1/",
            "5,718,016",
            "601969e",
            "52875929901",
            "590949c0",
            "runtime/overlay.toml",
            "docs/archive/status-2026-12.md",
        ):
            self.assertIn(token, status)

    def test_subsystems_generated_block_manifest_consistency_and_migration(self) -> None:
        text = (ROOT / "docs/SUBSYSTEMS.md").read_text(encoding="utf-8")
        begin = "<!-- GENERATED:SUBSYSTEMS:BEGIN -->"
        end = "<!-- GENERATED:SUBSYSTEMS:END -->"
        self.assertEqual(text.count(begin), 1)
        self.assertEqual(text.count(end), 1)
        block = text.split(begin, 1)[1].split(end, 1)[0]

        manifests = {}
        for mp in (ROOT / "kernel/subsystems").glob("*/manifest.toml"):
            data = tomllib.loads(mp.read_text(encoding="utf-8"))
            manifests[data["name"]] = data
        self.assertEqual(len(manifests), 8)

        rows = dict(re.findall(r"^\|\s*`([^`]+)`\s*\|\s*([a-z]+)\s*\|", block, re.M))
        self.assertEqual(set(rows), set(manifests))
        for name, m in manifests.items():
            self.assertEqual(rows[name], m["status"])
            self.assertTrue((ROOT / "docs/subsystems" / f"{name}.md").is_file())

        expected_details = {
            "core-kernel": "boot_args",
            "cpu": "PSCI",
            "display": "DCS",
            "platform": "PON",
            "storage": "HFS+",
            "touch": "GT9886",
            "usb": "CDC-ECM",
            "gpu": "Adreno 640",
            "wifi": "mac80211",
            "bluetooth": "H4BC",
            "audio": "HAL",
            "camera": "CSID",
            "cellular": "MPSS",
            "sensors": "霍尔",
        }
        for name, marker in expected_details.items():
            detail = (ROOT / "docs/subsystems" / f"{name}.md").read_text(encoding="utf-8")
            self.assertIn(marker, detail, f"{name} lost {marker}")
            self.assertIn("## 原总表行原文", detail)

        hist = (ROOT / "docs/subsystems/history-notes.md").read_text(encoding="utf-8")
        self.assertGreater(len(hist.encode("utf-8")), 100_000)
        for anchor in ("T-M2-12", "T-M1-16", "retry-9", "T-M2-18", "设备只读观测入口"):
            self.assertIn(anchor, hist)
        # test_userland_safari.py keeps reading T-M2-12 directly from SUBSYSTEMS.md.
        self.assertIn("T-M2-12", text)

    def test_minimal_context_opening_templates_and_gate_rules(self) -> None:
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        skill = (ROOT / ".opencode/skills/raphael-ios18-dev/SKILL.md").read_text(encoding="utf-8")
        board = (ROOT / "docs/TASKS.md").read_text(encoding="utf-8")
        arch = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")

        old_agents_line = "先读 AGENTS.md、docs/ARCHITECTURE.md、docs/STATUS.md、docs/SUBSYSTEMS.md、docs/TASKS.md"
        old_skill_item = "`AGENTS.md`、`docs/ARCHITECTURE.md`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`"
        for text in (agents, skill, board):
            self.assertNotIn(old_agents_line, text)
            self.assertNotIn(old_skill_item, text)

        agents_s1 = agents.split("## 1.", 1)[1].split("参考项目", 1)[0]
        must_line = next(l for l in agents_s1.splitlines() if "**所有会话必读**" in l)
        self.assertIn("AGENTS.md", must_line)
        self.assertNotIn("docs/STATUS.md", must_line)
        self.assertNotIn("docs/SUBSYSTEMS.md", must_line)
        self.assertIn("仅自己的那张任务卡文件", agents_s1)
        self.assertIn("docs/tasks/<Area>/<ID>.md", agents_s1)
        self.assertIn("按需选读", agents_s1)

        skill_open = skill.split("## 开工阅读", 1)[1].split("## 门禁与分支", 1)[0]
        self.assertIn("仅自己的那张任务卡文件", skill_open)
        self.assertIn("docs/tasks/<Area>/<ID>.md", skill_open)

        board_open = board.split("### 执行会话开场模板", 1)[1].split("### 并行执行会话", 1)[0]
        self.assertIn("仅自己的那张任务卡文件", board_open)
        self.assertIn("AGENTS.md", board_open)
        self.assertNotIn("docs/SUBSYSTEMS.md", board_open)

        # Gate vs parallel rules are aligned everywhere; stale absolute ban gone.
        self.assertNotIn("未过 Gate 不进入下一阶段", arch)
        self.assertIn("未通过某里程碑 Gate 不得宣称该 Gate 通过", arch)
        self.assertIn("独立 worktree 任务中提前并行开发", arch)
        self.assertIn("低层未过不得宣称高层通过", agents)
        self.assertNotIn("验证分层（未过前层不进下一层）", agents)
        self.assertIn("L5 真机 RAM 冒烟未通过不得宣称 Gate 通过", agents)
        self.assertIn("tools/tasks generate", agents)
        self.assertIn("tools/evidence --write-subsystems-md", agents)
        self.assertIn("工具链与独立模块可在独立 worktree", skill)

    def test_architecture_adr_numbering_pack_release_and_tree_facts(self) -> None:
        arch = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
        adr_sec = arch.split("## 12. 架构决策记录（ADR）", 1)[1].split("## 13.", 1)[0]
        rows = re.findall(r"^\| (ADR-\d{4}) \|", adr_sec, re.M)
        self.assertEqual(rows, [f"ADR-000{i}" for i in range(1, 10)])

        links = re.findall(r"\]\(adr/(000\d-[^)]+\.md)\)", adr_sec)
        expected_files = sorted(p.name for p in (ROOT / "docs/adr").glob("*.md"))
        self.assertEqual(sorted(links), expected_files)
        self.assertNotIn("ADR-0010", adr_sec)
        self.assertNotIn("| ADR-012 |", adr_sec)

        for token in (
            "boot/recovery/",
            "image/recovery/",
            "0009-recovery-payload-abi.md",
            "0009-…",
            "Android boot v0/v2",
            "tools/release",
            "validate-manifest",
            "assembly",
            "pins/xnu.toml",
            "未采用",
            "tools/tasks generate",
            "docs/tasks/<Area>/<ID>.md",
            "docs/subsystems/<name>.md",
        ):
            self.assertIn(token, arch)
        self.assertNotIn("├── lock.toml", arch)
        # board.toml spec anchors must still have real sections/files.
        self.assertIn("### A.1 `boards/raphael/board.toml`", arch)
        self.assertIn("### 4.1 `boards/raphael/board.toml`", arch)

        tree = arch.split("### 3.3 目标仓库结构", 1)[1].split("### 3.4", 1)[0]
        self.assertNotIn("lock.toml                    #", tree)
        self.assertIn("Android boot v0/v2", tree)


if __name__ == "__main__":
    unittest.main()
