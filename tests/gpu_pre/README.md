# GPU 单环调度契约主机模型（T-M3-PRE-01）

本目录是 T-M3-PRE-01 预研产出的**自包含、纯 C++17 host 契约模型**，用于在没有真机、
没有 IOKit/Metal 头文件与固定硬件常量的情况下，固定并验证 Adreno 640 无中途抢占
条件下的“单环 + job 边界优先级”调度语义与句柄/引用清理契约。

- 源码：`include/single_ring_gpu_core.h`、`src/single_ring_gpu_core.cpp`
- 契约测试：`tests/test_single_ring_core.cpp`（由仓库 `tests/test_gpu_pre_research.py`
  调用主机 C++17 编译器以 `-std=c++17 -Wall -Wextra -Werror -O2` 编译运行，并驱动源码
  mutation 验证测试能抓到缺陷）
- 许可：`BSD-2-Clause-Patent`（自研纯逻辑；未复制任何第三方代码；设计概念来源与
  逐项证据见 `docs/gpu-pre-research.md`）

## 模型契约

1. **配置/描述握手与容量**：`Config`/`JobDesc` 携带 `version` + `struct_size`，
   不符即拒绝；容量上限、`work_units`、wait/signal 数量越界拒绝；失败提交不改变
   状态；句柄带 generation，关闭/释放后旧句柄拒绝；对象引用计数在关闭、销毁队列、
   释放事件与 job 退休后归零（`live_*()` 可查）。
2. **单环不可分割 job**：一次仅一个在飞 job，`step()` 每次推进一个 `work_units`；
   运行的 job 不会被后来提交的 render-server job 中途抢占；只有 `interrupt()` 在
   job 最后一步跑完后才退休它。
3. **job 边界选择**：无在飞 job 时只在 ready job 中选：先 render-server（Desktop）
   job；再 `served_units` 最少的程序；再最久未服务的队列；再到达顺序。ready 只看
   队列前驱 `reached >= value-1` 与每个事件 wait 的 `event->value >= wait.value`。
   `served_units` 用模型内确定的 work unit 计数，不读取墙钟。
4. **挂死检测**：`tick()` 调用可注入的 `ProgressProbe`（为空时使用“自上次探测后
   `step()` 是否推进过工作单元”的默认探针）；连续 `Config::hang_ticks` 次无进展时
   仅在第一次返回 `false` 并递增 `ring_failures()`，同一停顿后续 tick 返回 `true`
   不重复通知；有进展时复位。模型不提交空探测 job、不依赖中途切换。
5. **恢复**：`recover(blame)` 在有在飞 job 时：若 `blame`、该 job 已经历过一次未归责
   恢复（`stood`）或其程序已关闭，则跳过它（计 `fault_value`、仍推进 `reached` 并
   投递 signal）；否则把它重置为待运行（replayed），已关闭程序的 job 绝不重启；
   恢复清除挂死通知状态。

## 测试能抓到的缺陷

C++ 测试的命名检查与 mutation 对应关系（`tests/test_gpu_pre_research.py` 断言 mutation
必须编译成功且以非零退出并打印对应 `FAIL <name>`）：

- `desktop_job_boundary_priority`：删去 render-server 优先后，边界选错程序（且前置检查
  覆盖“运行中 job 不被中途抢占”）。mutation：`desktop_priority_removed`。
- `wait_blocks_until_event_reached`：忽略事件 wait 后，等待 job 提前启动。mutation：
  `event_wait_removed`。
- `queue_reached_blocks_later_same_queue_job`：去掉队列前驱 `reached` 门禁
  （`q->reached >= job.value - 1`）后，同队列无事件 wait 的后序 job 越过受阻前序 job
  提前上环。mutation：`queue_predecessor_reached_removed`。
- `queue_round_robin_at_boundary`：去掉队列轮次 `served_seq` 比较后，较早已提交的后序
  队列 job 凭 `arrival` 盖过轮转顺序（测试故意让 q3b 的 job 晚于 q3a 的后序 job 提交，
  使 `arrival` 与 `served_seq` 指向相反顺序）。mutation：`queue_round_robin_removed`。
- `tick_reports_hang_once_at_threshold`：`hang_ticks` 阈值不可达/不报挂死或重复报。
  mutation：`hang_threshold_removed`。
- `recover_skips_closed_program_job`：恢复时重放已关闭程序的 job。mutation：
  `closed_program_skip_removed`。

以上共 6 个源码 mutation，均要求编译成功且以非零退出并打印对应 `FAIL <name>`。
另外还覆盖：配置版本/长度、容量与等待/信号数量越界、过期句柄、事件不回退、同队列
FIFO、多程序最少服务公平、`stood` 二次恢复规则、跳过 job 仍投递信号与 fault 序号、
事件在 job 仍引用时释放的引用计数、确定性 trace 可重复。

## 非目标

本目录不是真机 GPU 驱动，不含 GMU/HFI/zap/SMMU/CP 寄存器访问，不接触手机闪存或
`fastboot`；不进入 `boards/raphael/modules.toml`/`kernel/subsystems/`/`drivers/`，
不依赖任何 Apple/Qualcomm 私有二进制。模型阈值/上限均为 fixture 显式输入，不是硬件
事实；真机阈值必须另按 Linux/DTS/实测取证写入后续正式任务。
