# T-FW-06 — 外部驱动模块 CI 与 kernel-manifest 按单一启动 profile 构建（消除跨 profile 并集链接）

- **状态**：done
- **依赖**：无
- **证据**：执行提交 `fc64319b60837c0a8d217a286c1198d0b6f2d1fa`，经主控 `--no-ff` 合并入 `main`（合并时 `main` 已含基线 `TASKS.md` 修复 `3705d1d`）；L3 macOS CI `kernel.yml` run `52932592804` **success**（URL `https://github.com/m15971505663/raphael-ios18/actions/runs/52932592804`，debug 链接、daily 非链接独立编译校验、XNU 链接 hook 与 `manifest.py validate --profile debug` 全部通过）；合并后 `main` 与 `fc64319` 的差异**仅为** `docs/TASKS.md` 4 行基线修复，CI/内核代码树完全一致；合并后干净 `main` 上 `./tools/check` 全绿（837 tests across 66 modules）、`python3 tools/evidence --check` 与 `python3 tools/tasks validate --check-board` 通过；`test_ci_modules`/`test_kernel_manifest` 的 profile 忽略源码 mutation 负例均验证可击杀。证据归档 `调试记录/2026-12-31-ci-modules-profile/`。
- **未测/遗留**：未接触真机、无 L5 RAM 冒烟；当前 `boards/raphael/modules.toml` 三个 profile 模块列表仍相同，隔离效果已由 CI 非链接步骤与单测（不同集合 fixture）保证，后续首个只进 `debug` 的候选模块（如 `T-M3-PRE-03`）将实际检验分叉场景；`ci_modules.py` 与 `manifest.py` 的 `--profile` 默认值均为 `debug`，未来若持久 release 链接需用 `daily` 时须由调用方显式传 `--profile daily`。远端 `origin/feat/T-FW-06` 分支保留在 `fc64319`（本地分支已随验收清理，远端分支未删除）。
- **目标**：修复 `kernel/ci_modules.py` 与 `kernel/manifest.py` 忽略 profile、把 `boards/raphael/modules.toml` 中 `daily`/`debug`/`recovery` 三列表取并集链接进同一个 `kernel.macho` 的根因问题。一个启动内核只对应一个 boot profile（`daily`/`debug`/`recovery`），链接对象集合、`kernel-manifest.json` 的 `modules` 清单与校验必须三者同源一致，使后续候选模块（如 GPU）可以只启用进 `debug` 做 CI 编译/链接与 RAM 验证，而**不进入 `daily`**。
- **非目标/边界一句话**：只打通“按单一既有 profile 选择模块并保证 manifest 一致”，不改 `module_contract.py`、不改 `modules.toml` 中任何模块列表、不新增 profile/环境变量/boot-arg、不启用任何 GPU 模块。

## 背景与已核实事实（执行前只读复核，行号来自 `main` 提交 `6caf9f0`）

- `kernel/module_contract.py` **已经支持**按 profile 选择：
  - `PROFILE_NAMES = ("daily", "debug", "recovery")`（第 46 行）；
  - `enabled_module_paths(root, profile=None)`（118–129 行）：`profile is None` 返回三 profile 排序并集；指定 `profile` 只返回该 profile 列表（未知 profile 抛 `ModuleContractError`）；
  - `enabled_module_specs(root, profile=None)`（131–156 行）：按 profile 过滤并做依赖优先拓扑排序，且**强制检查所选模块 `module.json` 的每个 `depends` 也在所选 profile 内**，否则抛 `ModuleContractError("module ... depends on ... which is not enabled")`；
  - `validate_modules(root)`（约 612–627 行）会检查 `modules.toml` **每个 profile 内**模块的依赖闭包。
  - 因此本卡**不需要也不允许修改 `kernel/module_contract.py`**。现有 `tests/test_module_contract.py:114` 直接断言无参 `enabled_module_specs(ROOT)` 返回并集 13 模块精确顺序——不改 `module_contract.py` 该测试就不受影响。
- `kernel/ci_modules.py` 现状缺口：
  - `build_objects(root, output_dir, object_list=None, cc_command=None)`（115 行起）第 130 行调用 `MODULE_CONTRACT.enabled_module_specs(root)`（无 profile → 并集）；
  - `main()`（约 207–229 行）`build-objects` 子命令**没有 `--profile` 参数**；只捕获 `CiBuildError`，若 `enabled_module_specs` 抛 `ModuleContractError` 会打印未捕获 traceback。
- `kernel/manifest.py` 现状缺口：
  - `validate_manifest`（334 行，内部第 **273** 行）与 `build_manifest`（403 行，内部第 **433** 行）都调用无参 `MODULE_CONTRACT.enabled_module_specs(root)`；
  - CLI（540 行起）`build` 与 `validate` 子命令均无 `--profile` 参数。
- `.github/workflows/kernel.yml` 现状（约 93–135 行）：
  - `Build enabled driver module objects` 调 `python3 kernel/ci_modules.py build-objects --root . --output-dir kernel-ci/objects --object-list kernel-ci/external_objects.txt`（未传 profile），随后 `export EXTERNAL_MODULE_OBJECTS=...` 供 `build.sh` 链接；
  - `Collect kernel and manifest` 调 `python3 kernel/manifest.py build ...` 与 `python3 kernel/manifest.py validate out/kernel-manifest.json --root .`（均未传 profile）。
- `boards/raphael/modules.toml` 当前 `daily`、`debug`、`recovery` 三个列表完全相同（13 个模块）；`tools/check`（`MODULES_ALLOWED_KEYS` / `PROFILE_NAMES`，约 3165–3194 行）要求 `modules.toml` 顶层只能有 `schema_version`/`profiles`，`[profiles]` 只能有 `daily`/`debug`/`recovery`。
- `kernel.yml` 触发器：`on.push.paths` 含 `kernel/ci_modules.py`、`kernel/manifest.py`、`.github/workflows/kernel.yml`、`boards/raphael/modules.toml` 等，**无分支名过滤**（push 特性分支到 `origin` 会自动触发）；另有 `workflow_dispatch`。`runs-on: macos-15-intel`。

## 范围（允许修改的文件白名单，除此之外零改动）

1. `kernel/ci_modules.py`：
   - `build_objects` 在参数末尾增加带默认值参数 `profile: str = "debug"`，内部改为 `MODULE_CONTRACT.enabled_module_specs(root, profile=profile)`（不传 profile 的默认行为改为单一 `debug` profile，而不是并集；RAM 测试 CI 与 `boards/profiles/debug.toml` 的 RAM-test 定位一致）；
   - 未知 `profile` 或 `enabled_module_specs` 抛出的 `ModuleContractError` 必须被包装成 `CiBuildError` 抛出（保留原始原因文本）；`main` 中统一捕获 `CiBuildError` 输出 `ci modules: FAIL: ...` 并返回 `1`，**不得泄漏 Python traceback**；
   - CLI `build-objects` 增加 `--profile`，`choices` 为 `("daily", "debug", "recovery")`，`default="debug"`；模块 docstring/帮助文本写清“按单一 profile 编译模块对象（默认 debug）”；
   - `module_include_dirs` 的候选集合保持只传入选中的模块集合（不得把其它 profile 独有模块的头文件路径泄进编译 `-I`）。
2. `kernel/manifest.py`：
   - `build_manifest` 与 `validate_manifest` 在各自参数列表**末尾**增加 `profile: str = "debug"`（不得插入到现有位置参数中间破坏位置调用），内部两处 `enabled_module_specs` 均传 `profile=profile`；
   - `validate_manifest` 遇到非法 `profile` 或 `ModuleContractError` 时把错误记入返回的 `errors` 列表并正常返回（不向外抛未捕获异常）；
   - CLI `build` 与 `validate` 均增加 `--profile`（`choices=("daily","debug","recovery")`，`default="debug"`）；
   - **不新增/不修改 `kernel-manifest.json` 的任何字段或 schema 规则**（profile 一致性由 `build`/`validate` 的 `modules` 与 `--profile` 所选列表精确比对保证，保持现状的对象/符号校验不放宽）。
3. `.github/workflows/kernel.yml`（只改 `Build enabled driver module objects` 与 `Collect kernel and manifest` 及紧邻的一个新步骤，其余 job/步骤不动）：
   - `Build enabled driver module objects` 显式加 `--profile debug`；
   - 紧接着新增一步 `Build daily profile module objects (non-linked check)`：在独立目录 `kernel-ci/daily-objects` 运行 `python3 kernel/ci_modules.py build-objects --root . --profile daily --output-dir kernel-ci/daily-objects --object-list kernel-ci/daily_external_objects.txt`，随后用一段内联 `python3 -`（`tomllib` 解析 `boards/raphael/modules.toml`）校验 `daily_external_objects.txt` 中对象所属模块目录集合（从 `daily-objects/<module_path 把 / 换成 __>/...` 前缀还原并与 `profiles["daily"]` 集合精确比对相等）且所有对象都在 `kernel-ci/daily-objects/` 目录下；**该步骤的对象绝不 export 进 `EXTERNAL_MODULE_OBJECTS`、绝不参与 `build.sh` 链接**；
   - `manifest.py build` 与 `manifest.py validate` 都显式加 `--profile debug`（与链接对象一致）。
4. `tests/test_ci_modules.py`、`tests/test_kernel_manifest.py`（仅这两个测试文件，新增/修改测试；不改 `tests/test_module_contract.py` 或其它测试）。

## 非目标 / 红线

- **禁止修改**：`kernel/module_contract.py`、`boards/raphael/modules.toml`、`boards/profiles/*.toml`、`drivers/**`、`kernel/subsystems/**`、`kernel/manifest.py` 与 `kernel/ci_modules.py` 以外的 `kernel/` 文件、`tools/**`、`tests/` 下白名单以外的任何测试文件（含 `tests/test_tasks_board.py`）、`docs/**`（本卡也不改任何 `docs/` 文件）、任何 `docs/tasks/**` 任务卡与 `docs/TASKS.md`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`、ADR 与 `pins/`。状态变更全由主控负责。
- 不新增 profile 名称、环境变量开关、`boot-arg` 或 `modules.toml` 字段；不放宽现有测试断言或删除负例检查；默认 `debug` 链接在现有仓库（三列表相同）下产生的 13 个模块对象集合必须与改动前并集完全一致。
- 不在提交的任何文本文件（含注释、测试字符串、脚本字符串）中出现 `/home/`、`/Users/` 家目录绝对路径、旧废弃仓名（`UniXNU-raphael-iOS18-K20Pro` / `UniXNU-raphael-next`）、sudo 口令、私钥、设备序列号/MAC；不提交构建产物或日志二进制。新文件（若新建临时文件不入库则忽略；本卡原则上不新建仓内文件）须先 `git add` 再跑 `./tools/check`。
- 不接触手机、不调用 `tools/device`、不运行 `fastboot`/`adb`；不声称 M1 或任何硬件 Gate 通过。

## 测试必须能失败（L1 强制项）

1. 修改 `tests/test_ci_modules.py` fixture（新增测试用 fixture，或调整现有 `setUp` 并确保原有用例按真实预期同步更新且不弱化），让三个 profile 模块集合**不同**（例如 `daily=["common/hello"]`，`debug=["common/hello","protocol/extra"]`（`protocol/extra` depends `common/hello` 满足闭包），`recovery=["common/hello"]`）：
   - 覆盖：`build_objects` 默认（不传 profile）只产出 `debug` 集合（含 `protocol/extra` 与 `common/hello`，顺序符合依赖优先）；`profile="daily"` 只产出 `common/hello` 的对象，`object_list` 文件只写这些对象，`protocol__extra` 不出现；跨模块 `-I` 只指向所选 profile 闭包内模块；未选中的模块即使源文件含 `MOCK_FAIL` 也不会导致 `daily` 构建失败（证明根本没编译它）；
   - `profile="bogus"` 函数调用抛 `CiBuildError`；CLI 传非法 `--profile bogus` 非零退出，CLI 传闭包不合法 profile（如临时让 `debug` 漏掉 `depends` 模块触发 `validate_modules` 报错）返回 rc=1、stderr 以 `ci modules: FAIL:` 开头且不含 `Traceback`。
2. 修改 `tests/test_kernel_manifest.py`：在 `daily`/`debug` 模块列表不同的临时根上验证 `build_manifest(..., profile="daily")` 生成的 manifest `modules` 仅含 daily 模块；用 `profile="daily"` 校验通过、用 `profile="debug"` 校验失败；`profile="bogus"` 校验返回错误而非异常崩溃；CLI `build --profile` / `validate --profile` 行为一致；`daily` 链接对应对象目录与 `debug` 分开时不互相污染。
3. **源码 mutation 负例测试（两个测试文件各自至少 1 个，必须在临时目录复制源码后运行测试子进程/独立脚本，不得原地改坏仓内源码）**：
   - 对 `kernel/ci_modules.py` 做 mutation：把 `enabled_module_specs(root, profile=profile)` 替换回 `enabled_module_specs(root)`（或让 `profile` 形参被忽略改传 `None`）→ 断言针对 `tests/test_ci_modules.py` 的测试进程**非零退出**；
   - 对 `kernel/manifest.py` 做 mutation：让 `build_manifest` 或 `validate_manifest` 中其中一处忽略 `profile` 退回无参 `enabled_module_specs(root)` → 断言针对 `tests/test_kernel_manifest.py` 的测试进程**非零退出**；
   - 注意 mutation 测试内调用 `unittest` 子进程时过滤掉 mutation 测试自身以避免无限递归（用 `-k` 或指定具体测试类/方法名运行非 mutation 用例，且加 `timeout` 有界超时；mutation 子进程测试环境变量加标记或只跑目标测试方法）。

## 验收

- [x] `git diff --name-only main...HEAD` 严格只含白名单 5 个文件（`kernel/ci_modules.py`、`kernel/manifest.py`、`.github/workflows/kernel.yml`、`tests/test_ci_modules.py`、`tests/test_kernel_manifest.py`）；所有任务卡、`docs/`、`module_contract.py`、`modules.toml` 零改动。
- [x] `tests/test_ci_modules.py` 与 `tests/test_kernel_manifest.py` 单独运行全过，mutation 负例确实使非变异测试进程非零退出；默认无参 `build_objects` 在当前仓库（三 profile 相同）生成的对象相对路径列表与 `main` 基线完全一致。
- [x] 新改动提交后 `./tools/check` 全绿，`python3 tools/tasks validate` 通过，`python3 tools/evidence --check` 通过（注意 worktree 下默认证据目录可能 absent skip，属正常；也可从主仓路径加 `--evidence-dir` 校验证据目录）。
- [x] **L3 macOS CI 实证（本卡改 CI 链接与 manifest 逻辑，合并前必须过 L3）**：按下方授权把特性分支 push 到 `origin` 触发 `kernel.yml`，`kernel.yml` 全流程 success（含新增 daily 非链接检查步、`Build XNU with external module link hook`、`Collect kernel and manifest` 的 `manifest.py validate --profile debug`），报告中给出 run ID、URL、head commit sha 与各步骤结果；不得拿 Linux mock 测试冒充 L3 通过。
- [x] 证据归档到工作区 `调试记录/<YYYY-MM-DD>-ci-modules-profile/`（`README.md`/`结论.md`、脱敏 `commands.txt`、`logs/`（本地测试与 mutation 输出、CI 步骤日志摘录或 `gh run view --log` 脱敏保存）、`evidence.json`）。证据文件在仓库外，不入 git，不含 token/家目录私密路径（仓库外日志也尽量用 `<repo>` 脱敏）。

## 派发授权与执行纪律（主控给定）

- 工作目录仅限主控创建的专属 worktree（默认 `../worktrees/T-FW-06`，分支 `feat/T-FW-06`）。所有 shell 命令在 worktree 内执行，所有编辑文件使用 worktree 内路径。
- **push 授权**：允许将本地提交推送到 `origin`（`https://github.com/m15971505663/raphael-ios18.git`）的 **`feat/T-FW-06` 分支**（仅普通 `git push -u origin feat/T-FW-06` 或对同名分支后续非强推更新；**若远端已有同名分支且需强推，立即停下报告主控，不得 `--force`**）。**严禁 push `main`、严禁 `--force`、严禁 tag/Release、严禁修改远端默认分支或 GitHub Settings**。
- CI 查询用 `gh run list -R m15971505663/raphael-ios18 --workflow kernel.yml --branch feat/T-FW-06` 按 `headSha` 匹配本次提交（**必须匹配 commit sha，不能把别人旧 run 当成本次结果**）；`gh run watch <id> -R m15971505663/raphael-ios18 --exit-status` 可加外层 `timeout` 分段等待。若 runner 排队超过合理时间或 CI 失败，读取失败日志定位并修复；非代码原因的配额/网络阻塞如实返回“阻塞”并附证据，不虚报通过。
- 完成后本地提交（如有审查后追加修复也逐笔提交），返回固定报告：任务 ID / 结果 / commit sha 列表 / 验证命令与结果（含 CI run URL 与结论）/ 证据路径 / 未测与遗留。不合并 `main`。
