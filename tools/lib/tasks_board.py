#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Task-card parser, validator and deterministic TASKS.md renderer (T-FW-05).

Single machine-readable source of truth:
  docs/tasks/<Area>/<TaskID>.md

Only files directly inside a one-level area directory whose filename matches
CARD_FILENAME_RE (e.g. T-M1-16.md, T-M1-PRE-01.md) are treated as task cards.
README.md, GATE.md, RISKS.md and other notes are never parsed as cards.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re

TASKS_DIR_REL = Path("docs/tasks")
BOARD_REL = Path("docs/TASKS.md")

VALID_STATUSES = frozenset({"todo", "doing", "review", "done", "blocked"})
ACTIVE_STATUSES = ("todo", "doing", "review", "blocked")

CARD_FILENAME_RE = re.compile(r"^T-[A-Z0-9]+(?:-[A-Z0-9]+)*\.md$")
CARD_ID_RE = re.compile(r"^T-[A-Z0-9]+(?:-[A-Z0-9]+)*$")
HEADING_RE = re.compile(r"^# (T-[A-Z0-9]+(?:-[A-Z0-9]+)*) — (.+?)\s*$")
STATUS_RE = re.compile(r"^-\s*\*\*状态\*\*：\s*([a-z][a-z-]*)", re.M)
STATUS_FULL_LINE_RE = re.compile(r"^-\s*\*\*状态\*\*：.*$", re.M)
DEP_RE = re.compile(r"^-\s*\*\*依赖\*\*：(.*)$", re.M)
DEP_TOKEN_RE = re.compile(r"T-[A-Z0-9]+(?:-[A-Z0-9]+)*")
STRICT_NUMERIC_DEP_RE = re.compile(r"^T-M[0-9]+-[0-9]+$")


class TasksBoardError(RuntimeError):
    """Raised for unreadable card or board I/O failures."""


@dataclass(frozen=True)
class TaskCard:
    id: str
    title: str
    status: str
    status_line: str
    deps_text: str
    body: str
    text: str
    area: str
    rel_path: str

    def dep_tokens(self) -> list[str]:
        # Parenthetical notes may mention non-dependencies (e.g. deferred tasks).
        clean = re.sub(r"（[^）]*）|\([^)]*\)", "", self.deps_text)
        return DEP_TOKEN_RE.findall(clean)

    def deps_for(self, known_ids: set[str]) -> list[str]:
        tokens = self.dep_tokens()
        return list(dict.fromkeys(t for t in tokens if t in known_ids))

    def to_dict(self, known_ids: set[str]) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "area": self.area,
            "deps": self.deps_for(known_ids),
            "path": self.rel_path,
        }


def is_card_path(path: Path) -> bool:
    return CARD_FILENAME_RE.match(path.name) is not None


def parse_card_text(text: str, area: str, rel_path: str) -> tuple[TaskCard | None, list[str]]:
    errors: list[str] = []
    lines = text.splitlines()
    heading = lines[0] if lines else ""
    hm = HEADING_RE.match(heading)
    if not hm:
        errors.append(f"{rel_path}: first line must be '# <ID> — <title>', got {heading!r}")
        cid = Path(rel_path).stem
        title = ""
    else:
        cid, title = hm.group(1), hm.group(2)
        if not CARD_ID_RE.fullmatch(cid):
            errors.append(f"{rel_path}: invalid task ID {cid!r}")
        filename_id = Path(rel_path).stem
        if cid != filename_id:
            errors.append(f"{rel_path}: heading ID {cid} != filename ID {filename_id}")

    sm = STATUS_RE.search(text)
    status_line_m = STATUS_FULL_LINE_RE.search(text)
    status_line = status_line_m.group(0) if status_line_m else ""
    status = sm.group(1) if sm else ""
    if sm is None:
        errors.append(f"{rel_path}: missing '- **状态**：<status>' line")
    elif status not in VALID_STATUSES:
        errors.append(f"{rel_path}: invalid status {status!r}")

    dm = DEP_RE.search(text)
    deps_text = dm.group(1).strip() if dm else ""
    body = "\n".join(lines[1:]) if len(lines) > 1 else ""

    card = TaskCard(
        id=cid,
        title=title,
        status=status,
        status_line=status_line,
        deps_text=deps_text,
        body=body,
        text=text,
        area=area,
        rel_path=rel_path,
    )
    return card, errors


def load_cards(root: Path) -> tuple[list[TaskCard], list[str]]:
    root = Path(root)
    tasks_dir = root / TASKS_DIR_REL
    if not tasks_dir.is_dir():
        return [], [f"missing tasks directory: {TASKS_DIR_REL.as_posix()}"]
    cards: list[TaskCard] = []
    errors: list[str] = []
    for path in sorted(tasks_dir.glob("*/*.md"), key=lambda p: p.as_posix()):
        if not path.is_file() or not is_card_path(path):
            continue
        area = path.parent.name
        rel_path = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{rel_path}: cannot read UTF-8 card: {exc}")
            continue
        card, card_errors = parse_card_text(text, area, rel_path)
        errors.extend(card_errors)
        if card is not None:
            cards.append(card)
    return cards, errors


def find_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
    cycles: list[list[str]] = []
    color: dict[str, int] = {node: 0 for node in graph}
    stack: list[str] = []

    def visit(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if nxt not in graph:
                continue
            if color[nxt] == 0:
                visit(nxt)
            elif color[nxt] == 1 and nxt in stack:
                cycle = stack[stack.index(nxt):] + [nxt]
                key = frozenset(cycle[:-1])
                if not any(frozenset(c[:-1]) == key for c in cycles):
                    cycles.append(cycle)
        stack.pop()
        color[node] = 2

    for node in sorted(graph):
        if color[node] == 0:
            visit(node)
    return cycles


def validate_cards(cards: list[TaskCard]) -> list[str]:
    errors: list[str] = []
    by_id: dict[str, TaskCard] = {}
    for card in cards:
        if card.id in by_id:
            errors.append(
                f"duplicate task ID {card.id}: {by_id[card.id].rel_path} and {card.rel_path}"
            )
        else:
            by_id[card.id] = card

    for card in cards:
        if card.status == "done":
            body_without_status = STATUS_FULL_LINE_RE.sub("", card.body)
            if "证据" not in body_without_status and "commit" not in body_without_status:
                errors.append(
                    f"done task {card.id} ({card.rel_path}) lacks acceptance evidence "
                    "(expected commit reference or 证据 section)"
                )

    known_ids = set(by_id)
    reported_unknown: set[tuple[str, str]] = set()
    graph: dict[str, list[str]] = {}
    for cid, card in by_id.items():
        tokens = card.dep_tokens()
        for tok in tokens:
            if STRICT_NUMERIC_DEP_RE.fullmatch(tok) and tok not in known_ids:
                key = (cid, tok)
                if key not in reported_unknown:
                    reported_unknown.add(key)
                    errors.append(f"unknown dependency {tok} in {cid} ({card.rel_path})")
        graph[cid] = card.deps_for(known_ids)

    for cycle in find_cycles(graph):
        errors.append("dependency cycle: " + " -> ".join(cycle))
    return errors


def _natural_key(value: str) -> list[object]:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", value)]


def sort_cards(cards: list[TaskCard]) -> list[TaskCard]:
    area_rank = {"M0": 0, "M1": 1, "M2": 2, "engineering": 3}
    return sorted(
        cards,
        key=lambda c: (area_rank.get(c.area, 4), c.area, _natural_key(c.id)),
    )


def _escape_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


BOARD_HEADER = """# 任务看板（TASKS）

> 本文件由 `tools/tasks generate` 根据 `docs/tasks/**` 下的任务卡自动生成，请勿手工编辑；状态变更请改对应任务卡后由主控运行 `tools/tasks generate`。
> 架构依据：[`ARCHITECTURE.md`](ARCHITECTURE.md) 第 10 节；一屏高层状态：[`STATUS.md`](STATUS.md)；子系统状态：[`SUBSYSTEMS.md`](SUBSYSTEMS.md)。

任务卡（`docs/tasks/<Area>/<ID>.md`）是任务范围、依赖、验收标准与状态的唯一机器可读来源；本文件只是由卡片生成的紧凑索引。

---

## 1. 工作流与规则

1. 用户在**主控会话**索取任务；主控给出任务 ID、任务卡路径（`docs/tasks/<Area>/<ID>.md`）与执行提示（见下方精简开场模板）。
2. 执行会话只做该任务卡声明的范围，不跨任务扩展；发现范围过大立即停下报告，由主控拆成子任务。
3. 执行会话结束前：运行验收命令（含 `./tools/check`）、在指定 worktree/分支本地提交（是否 push 按主控派发指令），并返回固定报告。
4. 用户回到主控会话报告“任务 ID + 结果 + commit/证据路径”；主控检查分支 `git log`/`git diff`、验收命令与证据，合并到 `main` 后才验收并更新任务卡状态。
5. **worktree 并行开发 + 设备锁串行**：多个执行会话可在各自独立 git worktree（经 `./tools/worktree add <name>` 创建，默认在仓库外 `../worktrees/<name>`，分支 `feat/<任务ID>`）并行开发不同任务；同一任务/模块声明路径不得被两个执行会话同时修改；`main` 合并、验收与任务卡状态更新只由主控执行。触机操作必须经 `./tools/device`（内置跨 worktree 排他文件锁 `/tmp/raphael-device.lock`）串行执行，需要排队时传 `--wait-lock <秒>`，禁止绕过锁直接裸跑 `fastboot` 触机命令；设备操作不可并行。
6. 状态值：`todo`（待派发）· `doing`（已派发，执行中）· `review`（执行完成，待主控验收）· `done`（已验收，卡片须含 commit 或证据）· `blocked`（有明确阻塞）。
7. **任务卡是唯一状态来源**：执行会话**不直接改生成的 `docs/TASKS.md`**，也不改他人任务卡；主控在验收合并后修改 `docs/tasks/<Area>/<ID>.md` 的 `- **状态**` 行，运行 `python3 tools/tasks validate` 与 `python3 tools/tasks generate` 重新生成看板，并在合并任务后由主控执行 `tools/evidence --write-subsystems-md` 刷新子系统状态生成块。
8. 每个任务必须满足：`./tools/check` 通过、新增测试能抓到缺陷、无私有/敏感内容入库、证据可追溯；否则退回执行会话或记为 `blocked`。
9. 校验命令：`python3 tools/tasks validate --check-board`（卡片合法 + 看板与生成器输出一致）；查看队列：`python3 tools/tasks list --active`。

### 执行会话开场模板（最小上下文）

```text
工作目录：<本任务专属 worktree 绝对路径>
所有会话必读：AGENTS.md（按需加载 skill raphael-ios18-dev）。
执行任务：<任务 ID 与标题>
任务卡：docs/tasks/<Area>/<ID>.md
加读：仅自己的那张任务卡文件，以及卡内指定的源码、module.json、manifest.toml、README。
按需选读：docs/STATUS.md（一屏摘要）、docs/ARCHITECTURE.md 对应章节、docs/subsystems/<name>.md、boards/raphael/board.toml 相关小节。
规则：不直接改 docs/TASKS.md 或他人任务卡；不宣称未通过的 Gate；触机只走 ./tools/device；完成后本地提交并返回固定报告。
```

### 并行执行会话补充规则

- 并行执行会话在 `tools/worktree add` 创建的独立 worktree 中工作（开场模板工作目录为该 worktree 绝对路径），分支为 `feat/<任务ID>`。
- 执行会话只改任务卡声明的代码/测试、任务允许的证据记录与明确授权的源文件；共享状态索引与看板由主控在合并后统一更新并跑全量 `./tools/check`。
- 所有手机操作一律调用 `./tools/device` 子命令利用其设备锁互斥；禁止手写并行轮询 `fastboot` 的临时脚本。

### 执行会话返回报告模板

```text
任务：<任务 ID>
结果：完成 / 阻塞 / 失败
提交：<commit sha>
验证：<执行的命令与结果，例如 ./tools/check 全绿>
证据/产物：<文件路径、CI run、日志/截图路径>
未测/遗留：<...>
```
"""


def render_board(cards: list[TaskCard]) -> str:
    ordered = sort_cards(cards)
    known_ids = {c.id for c in ordered}
    active = [c for c in ordered if c.status in ACTIVE_STATUSES]
    done = [c for c in ordered if c.status == "done"]

    out: list[str] = [BOARD_HEADER.rstrip("\n"), "", "---", ""]
    out.append("## 2. 活动任务（todo / doing / review / blocked）")
    out.append("")
    out.append("| ID | 标题 | 状态 | 卡片 | 依赖 |")
    out.append("| --- | --- | --- | --- | --- |")
    if active:
        for c in active:
            link = f"[卡片](tasks/{c.area}/{Path(c.rel_path).name})"
            deps = ", ".join(c.deps_for(known_ids)) or "—"
            out.append(
                f"| {c.id} | {_escape_cell(c.title)} | {c.status} | {link} | {_escape_cell(deps)} |"
            )
    else:
        out.append("| — | 当前无活动任务 | — | — | — |")

    out += [
        "",
        "---",
        "",
        "## 3. 里程碑总表、Gate 追踪与风险登记",
        "",
        "各里程碑总看板表格与 Gate 勾选清单完整保存在以下文件（不在本索引重复展开）：",
        "",
        "- M0：[总看板与 Gate 追踪](tasks/M0/README.md)",
        "- M1：[总看板与 Gate 追踪](tasks/M1/README.md) · [M1 待决/风险登记](tasks/M1/RISKS.md)",
        "- M2：[总看板与 Gate 追踪](tasks/M2/README.md)",
        "",
        "---",
        "",
        f"## 4. 已验收任务汇总（done：{len(done)}）",
        "",
        "| ID | 标题 | 卡片 |",
        "| --- | --- | --- |",
    ]
    for c in done:
        link = f"[卡片](tasks/{c.area}/{Path(c.rel_path).name})"
        out.append(f"| {c.id} | {_escape_cell(c.title)} | {link} |")
    return "\n".join(out) + "\n"


def validate_root(root: Path, check_board: bool = False) -> tuple[list[TaskCard], list[str]]:
    cards, errors = load_cards(root)
    errors.extend(validate_cards(cards))
    by_id: dict[str, TaskCard] = {}
    for card in cards:
        by_id.setdefault(card.id, card)
    unique_cards = list(by_id.values())
    if check_board and not errors:
        board_path = Path(root) / BOARD_REL
        try:
            actual = board_path.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"cannot read {BOARD_REL.as_posix()}: {exc}")
        else:
            expected = render_board(unique_cards)
            if actual != expected:
                errors.append(
                    "docs/TASKS.md is out of sync with docs/tasks cards; "
                    "run `tools/tasks generate`"
                )
    return unique_cards, errors


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
