# T-M3-PRE-04 — 真机 Adreno 640 revision/patchid 与 preemption 能力只读取证（延后卡）

- **状态**：todo
- **依赖**：T-M1-16（M1 RAM 启动冒烟与内核日志/USB 观测通道已打通；另需设备在线、电量充足且用户确认可做一次只读 RAM 实验。即便 `T-M1-16` 标 `done`，本卡也必须由主控在用户确认设备条件后**显式派发**才执行，不得自动触机）
- **目标**：只读取证本机 raphael（Adreno 640）真实的 GPU revision/patchid 与是否具备/启用 `ADRENO_PREEMPTION` 条件，判定它对应下游 KGSL 表中 `patchid=0`（不含 `ADRENO_PREEMPTION`）还是其它 patchid 条目，为内核单环 vs a6xx preempt 路线提供真机硬件事实输入。
- **当前状态说明**：用户已于 2026-12-31 明确同意本取证**延后到 M1 Gate 与设备条件满足后**再做；本次建卡仅作跟踪，主控当前不派发、不触机。

## 背景与参考线索（全部须重新核对来源，不把线索当真机结论）

- `docs/gpu-pre-research.md` §3.2 已核线索：
  - `pins/linux-reference.toml [mainline]`（Linux v6.12，commit `adc218676eef25575469234709c2d87185ca223a`）`drivers/gpu/drm/msm/adreno/a6xx_gpu.c` 按 1 ring 初始化，v6.12 无 a6xx preemption 实现，但有 `a6xx_progress()`；`a6xx.xml` 有 context-switch 相关寄存器（寄存器存在 ≠ 启用抢占）。
  - `pins/linux-reference.toml [raphael-dts]`（LineageOS `sm8150` commit `59220a048d04516e7fe1dfc094507930166a1e60`）下游 KGSL `drivers/gpu/msm/adreno-gpulist.h` 中 `ADRENO_REV_A640` `patchid=0` 条目 features **不含** `ADRENO_PREEMPTION`，另一 `patchid=ANY_ID` 条目含 `ADRENO_PREEMPTION | ADRENO_ACD | ADRENO_LM`；`adreno_ringbuffer.c` 按 `ADRENO_PREEMPTION` feature 决定 ringbuffer 数量。真机具体 patchid 未取证，不能直接写 `board.toml`。
- 相关 ADR-0004 B1 约束：取证结论前正式驱动按单环设计；若真机不支持或难以启用 preemption，单环模型（`tests/gpu_pre/` / `drivers/soc/sm8150/gpu-core`）即作为正式路线，无需强行实现抢占。

## 执行前强制门禁（未来被派发时首先检查）

1. 确认 `T-M1-16` 已完成且 `docs/STATUS.md` 记录的 M1 RAM 观测链路（内核日志 UDP 5140 / USB ECM / SSH / fastboot RAM boot）可用；向用户确认手机当前可进入 fastboot、电量充足、允许做一次 RAM-only 只读实验。
2. 所有触机操作**只能**通过仓内 `./tools/device`（内置 `/tmp/raphael-device.lock` 全局排他锁，必要时 `--wait-lock <秒>`）；禁止绕过锁裸跑 `fastboot`/`adb` 占用手机；严禁 `fastboot flash/erase/format`、`fastboot oem lock`、`fastboot fetch`；`fastboot getvar all` 输出重定向到文件不接管道。
3. **先写实验假设、判决条件、回退与停止条件再动手**：只读 RAM 启动失败或出现 panic/黑屏/挂死，按停止条件立即停止，不连续盲刷（panic 自动回 fastboot 或手动救砖按工作区救砖 skill 流程，需用户配合时明确报告用户）；持久 `boot` 分区已有可用回退镜像记录但本任务本身**绝不写闪存**（RAM-only）。

## 范围（未来执行时允许修改的文件；当前不执行）

- 仅允许新增一份取证报告 `docs/gpu-a640-preemption-facts.md` 与对应只读解析/校验测试（如 `tests/test_gpu_a640_facts.py` + 小型只读事实 JSON，或者只出报告与证据——为避免过度工程，优先 1 份报告 + 证据目录；如要落可机读事实供 `board.toml` 引用，格式参考仓内其它事实测试，不贴寄存器固件大段转储）。
- **默认不改 `boards/raphael/board.toml`**：真机硬件事实写入 `board.toml` 由主控核验证据后执行或另行显式授权；本卡产出经复核的原始寄存器值/日志证据与建议字段来源。
- 不修改其它源码、`drivers/`、`kernel/`、`pins/`、任务卡状态或 `docs/TASKS.md`；证据归档工作区 `调试记录/<YYYY-MM-DD>-a640-preemption-facts/`（脱敏 `commands.txt`、`README.md`/`结论.md`、原始只读日志/寄存器值、`evidence.json`）。

## 取证方法与红线（未来执行时）

1. **先查 pin 源码确定精确寄存器地址与读取条件（给出文件+行号）**：从 pin 的 Linux v6.12 `a6xx_gpu.c`/`adreno-gpulist.h`/`msm_gpu.h` 或 pin Mesa `a6xx.xml`（若存在于本地私有输入缓存）查出 KGSL/Mesa 用于识别 Adreno 型号/revision/patchid 的具体只读寄存器（如 GPU ID / chip ID 寄存器，名称与偏移必须抄自源码并核对位段定义：哪几位是 major/minor/patchid/revn，如何换算到 `revn`/`patchid`）。
2. **硬件前置边界（重要，禁止为读 ID 强行写未验证硬件）**：
   - 读取 GPU ID 寄存器通常需要 GPU 电源/时钟/GMU/CP 域已处于可访问状态。若当前 XNU 最小 bring-up 尚无可用的 GPU 总线/时钟/电源只读通道，**严禁**直接往未验证的 GMU/clock/reset 寄存器写魔数强开 GPU 或绕过 zap/固件安全认证；
   - 若只读寄存器读取依赖尚未实现的 GPU 上电前置，立即停止该硬件路径并如实报告“前置条件未就绪”，由主控拆独立的 GPU 最小上电/只读通道前置卡（前置卡验收后再回来读本卡），本卡不得扩范围顺手实现 GMU 驱动；
   - 作为**辅助旁证**（明确标注证据等级，不替代硬件寄存器真值）：只读检查本机已有授权备份或原厂线刷包内设备树/vendor 固件中的 GPU compatible/revision 描述或既有已授权运行系统内核日志中的 GPU revision 打印（来源必须写明，私有固件/dump 不入库）。
3. 一次实验只改一个变量；记录镜像 sha256、内核 commit、boot-args（不含私密凭据）、`tools/device` 命令与锁等待、读取到的原始寄存器 32 位值（多次读取一致性，如读 3 次均相同）及按源码位段解析出的 `revn`/`patchid`；把解析结果与 `adreno-gpulist.h` 各 `ADRENO_REV_A640` 条目逐行对照，得出“命中哪条条目 → features 是否含 `ADRENO_PREEMPTION` → 推断 ring 数配置”的链条（区分“KGSL 表定义特性”与“固件/驱动实际启用抢占”，后者还需固件/接口证据，未测即写未验证）。

## 验收（未来实际派发后适用）

- [ ] 有真机只读寄存器原始值（读多次一致）与源码位段出处、或明确证明当前硬件前置未就绪并按红线停止的 `blocked` 证据；没有把推断当实测。
- [ ] 报告给出与 pin 的 `adreno-gpulist.h` 对应条目的逐字段对照与对单环/抢占路线的影响建议；明确列出仍未验证项（如 GMU 固件实际 preemption 接口支持、preempt record 初始化等）。
- [ ] 全程只经 `./tools/device` 触机且持锁，无任何 `flash`/`erase`/`oem lock`/`fetch`，未改闪存；手机实验结束后处于可恢复状态（RAM 测试重启回既有可用系统或停在用户确认的 fastboot 状态并明确告知用户）。
- [ ] 证据归档完整且 `python3 tools/evidence --check --evidence-dir <工作区调试记录目录>` 通过；无私钥、凭据、序列号/MAC 入库；若改了入库文件则 `./tools/check` 全绿。
