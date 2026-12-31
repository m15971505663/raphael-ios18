# T-FW-04 — 修复 tools/evidence 证据契约并接入 CI 一致性门禁

- **状态**：done（实现提交 `70ad44765b918cec06a955580097ab5d28675d14` 已快进合入 `main` 并推送 `origin/main`）
- **依赖**：T-FW-02
- **目标**：修复 `tools/evidence` 在真实证据目录上的 22 个误报错误，区分 host-pass 与显式 pass，提供确定性 `SUBSYSTEMS` 生成标记块 CLI 契约与严格只读 `--check` 并接入 `host.yml`。
- **证据**：实现 commit `70ad447`；`tests/test_evidence_tool.py` 15 项全过（安全负例全保留）；`./tools/check` 796 tests OK（34.775s）；`tools/evidence --check` 在本地与真实 `调试记录` 均 0 error（28 证据通过、17 目录 skipped、2 warning）；远端 `host.yml` run `52900139118`（含新 `evidence --check` 步骤）成功。
- **未测/遗留**：无安全校验放宽；date/topic 与目录名差异保留为 warning 供审计。

---

## T-FW-04 — 修好 `tools/evidence`、消除存量误报与 host-pass 混淆、定义子系统生成块 CLI 契约并接入 `host.yml` CI

## 任务说明

原 `tools/evidence` 存在以下问题：

1. 默认把 `调试记录/` 下所有 `<YYYY-MM-DD>-<topic>` 目录都要求有 `evidence.json`，旧仓遗留目录和未写 `evidence.json` 的新目录产生大量 `missing evidence.json` 误报。
2. 存量 `evidence.json` 中合法的 `"result": "success"`、跨天完成导致的 `date` 与目录名不一致、`topic` 简写与目录名不一致被判为 error。
3. 仅有 `local_checks.tools_check.ok == true` 的纯主机验证被 `_derive_status` 标成 `"pass"`，与真机验证通过混淆。
4. `tools/evidence` 未接入 `host.yml` CI；`docs/SUBSYSTEMS.md` 靠手改，与 `ARCHITECTURE.md` 描述不符；`--check-subsystems` 仍会在默认路径写 `status/` 文件。

本任务在不动历史 `调试记录/*/evidence.json` 原件、不放宽任何安全校验的前提下修复上述问题，并与并行任务 T-FW-05 约定固定标记块 CLI 契约。

## 固定 CLI 契约（供 T-FW-05 与主控直接使用）

模块级常量：

- `SUBSYSTEMS_BEGIN = "<!-- GENERATED:SUBSYSTEMS:BEGIN -->"`
- `SUBSYSTEMS_END = "<!-- GENERATED:SUBSYSTEMS:END -->"`

对外行为：

- `--render-subsystems-md`：只读输出到 stdout 的完整标记块（含首尾标记行、末尾 `\n`），内容只依赖 `kernel/subsystems/*/manifest.toml`（`name`、`status`、`evidence`、`device_smoke`，按 `name` 排序，稳定确定），格式为 `## Subsystems` + `| Subsystem | Status | Evidence | Device smoke |` 表格（行格式 `| \`<name>\` | <status> | <evidence或—> | <device_smoke或—> |`）。绝不创建 `--out` 或任何文件；manifest 扫描出错时非零退出且 stdout 为空（不输出半个坏块）。与 `--write-subsystems-md` 互斥（同时给出返回 2）。
- `--write-subsystems-md`：读取 `<root>/docs/SUBSYSTEMS.md`，要求两个标记各自单独成行、各恰好一次且 `BEGIN` 在 `END` 之前；先完成全部校验，再经 `_atomic_write`（同目录临时文件 + `os.replace`）原子替换两标记行之间（含标记行本身）的内容，标记外字节逐字保留（按原始 bytes 解码 UTF-8，不做换行符转换）。文件缺失、缺标记、重复标记、顺序颠倒、内联非独立行标记均非零退出并在 stderr 报错，文件一个字节不改；不改动 `status/` 或 `--out`。
- `--check`：严格只读，绝不调用 `_atomic_write`、不创建 `status/` 或 `--out`：
  - 校验 `scan_subsystems`；
  - `docs/SUBSYSTEMS.md`：含任一标记时校验标记合法性并截取标记块（统一末尾单换行后）与新生成块做整块文本逐字节比较（手改成非法字符串同样 mismatch），不一致报错并提示运行 `tools/evidence --write-subsystems-md`；完全不含标记时回退旧 `check_subsystems_docs` 表格行检查（兼容 T-FW-05 合入前/后）；
  - 证据目录存在时扫描（默认无 `evidence.json` 目录计入 `skipped_dirs` 不报错，`--require-all-dirs` 时升级为 error；warnings 不导致非零）；证据目录不存在时不报错，在结果 `evidence_dir_absent_skipped`（及 `summary.evidence_dir_absent_skipped`）记为 `true`；
  - 退出码：errors 为空返回 `0`，否则返回 `1`；`--json` 输出含 `ok`、`errors`、`warnings`/`warning_count`、`skipped`/`skipped_dirs`、`evidence_dir_absent_skipped`、`summary` 的 JSON，非 JSON 输出 `evidence: OK (...)` 或 `FAIL: ...`。

证据扫描 API 兼容：

- 保留 `scan_evidence_dir(evidence_dir) -> (items, errors)` 与 `collect(root, evidence_dir, release_paths, *, check_subsystems=False)`（`collect` 新增可选关键字参数 `strict_all_dirs: bool = False`）。
- 新增 `scan_evidence_dir_detail(evidence_dir, *, strict_all_dirs=False) -> (items, errors, skipped_dirs, warnings)`。
- `RESULTS` 增加 `"success"`（`_derive_status` 中 `result` 为 `ok`/`pass`/`success` 映射 `"pass"`）；仅靠 `local_checks.tools_check.ok is True` 推断时返回 `"host-pass"`；无信息返回 `"unknown"`。
- `date`/`topic` 非字符串或不匹配 `DATE_RE`/`TOPIC_RE` 仍报 error，与目录名部分不同改为记入 `warnings`；`verdict`/`result` 枚举、四个 bool 字段类型检查保持 error。
- 安全校验全部保留：拒绝 symlink `evidence.json`、>1MB 上限、非 UTF-8、NaN/Infinity 非严格 JSON 常量、根非 dict、`task` 格式；release manifest 严格校验与安全投影不变；不读取 logs/camera/notes。

## CI 接线

`.github/workflows/host.yml` 的 `check` job 在 `Repository checks and host tests` 之后新增：

```yaml
      - name: Evidence and subsystem matrix consistency check
        run: python3 tools/evidence --check
```

GitHub `ubuntu-24.04` runner 无 sibling `调试记录/`，走 `evidence_dir_absent_skipped=True` 分支；`docs/SUBSYSTEMS.md` 在无标记时走旧行状态检查，T-FW-05 合入标记块后自动走整块字节比较。

## 验证结果

1. `python3 -m unittest discover -s tests -p 'test_evidence_tool.py'`：15 项全部通过（保留原 7 项含全部安全/mutation/canary 测试，更新 1 项旧契约断言，新增 8 项），单模块耗时约 1.3–1.6 s。
2. `python3 tools/evidence --check`（worktree 无 sibling `调试记录`）：rc=0，输出 `evidence: OK (7 subsystem(s), 0 evidence, 0 skipped dir(s), 0 warning(s), evidence_dir_absent_skipped=True)`。
3. `python3 tools/evidence --check --evidence-dir <工作区>/调试记录 --json`（对真实历史证据目录只读扫描，未写入任何文件）：
   - `ok: true`，`errors: 0`（0 error）；
   - `warnings: 2`（`warning_count: 2`）：
     - `2026-12-30-tm1-34-xnu-start-markers`：`date` 字段 `2026-12-31` 与目录日期 `2026-12-30` 不同；
     - `2026-12-31-tm1-35-baremetal-xnu-config`：`topic` 字段 `baremetal-xnu-config` 与目录 topic `tm1-35-baremetal-xnu-config` 不同；
   - `skipped: 17`（17 个无 `evidence.json` 的 `<date>-<topic>` 目录进 `skipped_dirs`：13 个 12-26~12-29 历史主题目录 `2026-12-26-{bluetooth,display-seam,firstboot,opt4,wholephone,wifi}`、`2026-12-27-bluetooth-wifi`、`2026-12-28-{adt-smoke,audio,board-peripherals,board-toml,system-fixes}`、`2026-12-29-battery-capacity`，以及 `2026-12-29-tm2-05-storage`、`2026-12-30-tm2-14-userland-boot`、`2026-12-31-fw-parallel-foundation`、`2026-12-31-tm1-16-layout-l2-align`），`evidence_dir_absent_skipped: false`。
4. 在临时目录复制真实 `kernel/` 与 `docs/SUBSYSTEMS.md` 加标记后测试 `--write-subsystems-md` → `--render-subsystems-md` → `--check` 全链通过（仓库内 `docs/SUBSYSTEMS.md` 未被改动）。
5. `./tools/check -j 4` 全绿：`check tests: OK (796 tests across 63 modules, jobs=4, 56.508s)`，`check: OK`；`yaml.safe_load` 校验 `.github/workflows/host.yml` 语法通过。

## 调整过的旧测试断言（仅 1 处测试函数，全部为被本任务明确替换的旧行为）

`tests/test_evidence_tool.py::test_status_derivation_and_invalid_evidence_errors_aggregate`：

1. 原断言 `assertIn("date field does not match directory name", joined)` 与 `assertIn("topic field does not match directory name", joined)` → 改为 `assertNotIn("date field", joined)` / `assertNotIn("topic field", joined)`（新契约：合法格式的 date/topic 与目录名不一致仅记 warning；warnings 非空与格式非法报错由新增测试 `test_success_result_and_date_topic_drift_warn_and_bad_formats_error` 覆盖）。
2. 原断言 `assertIn("2026-12-23-missing: missing evidence.json", joined)` → 改为 `assertNotIn("2026-12-23-missing: missing evidence.json", joined)`（新契约：默认进 `skipped_dirs`，`--require-all-dirs` 开关报错由新增测试 `test_missing_evidence_json_skipped_by_default_and_strict_flag` 覆盖）。

安全类测试断言（canary 私有内容不泄漏、坏 JSON/非对象/坏 task/非法 verdict/非 bool 字段、release manifest 全部篡改与私钥/MAC/legacy-ref/家目录拒绝、`--check-subsystems` mutation 必须失败）一条未删未放宽；另新增 `test_evidence_security_guards_preserved_in_check_mode` 覆盖 symlink/1MB 超限/NaN 常量/bool 类型/非法 `result`。

## 给主控与 T-FW-05 的合并注意事项

- T-FW-05 若需给 `docs/SUBSYSTEMS.md` 加生成块：在希望插入表格的位置各放一行 `SUBSYSTEMS_BEGIN` 与 `SUBSYSTEMS_END`（单独成行、各一次），运行 `python3 tools/evidence --write-subsystems-md` 填充，再运行 `python3 tools/evidence --check` 自检；正文其它段落（手工职责说明、长证据叙述）保持不动即可。
- 若 T-FW-05 与本任务并行修改了 `docs/SUBSYSTEMS.md`：本任务未提交对 `docs/SUBSYSTEMS.md` 的任何修改，直接保留 T-FW-05 的 `docs/SUBSYSTEMS.md` 并在合并后跑一次 `tools/evidence --write-subsystems-md`（如含标记）+ `tools/evidence --check` 即可。
- `status/` 下的 `evidence.json` 与 `SUBSYSTEMS.generated.md` 仍只在显式 `--out`/默认汇总模式生成，CI 的 `--check` 与 `--render-subsystems-md` 均为零写盘只读。
