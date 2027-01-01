# USB CDC-ECM 与 UDP 5140 内核日志通道就绪核对及模型（T-M1-PRE-08）

- 性质：纯主机只读源码取证 + 双实现状态机模型；本卡未修改任何驱动源码、XNU 补丁、配置、任务卡或 manifest。
- 基线：分支 `feat/T-M1-PRE-08`（基线提交 `5e24d02`）。
- pinned XNU 只读来源：commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（xnu-11215.81.4）。下文凡引用 XNU 树内文件（如 `bsd/kern/bsd_init.c`）均指该 pin 行号；`<repo>` 指本仓根目录，`<xnu-bare>` 指本机 pinned XNU bare 仓占位路径（命令只读 `git --git-dir=<xnu-bare> show ...`）。
- 隐私：全文无真实设备 MAC/序列号；模型测试只用合成单播常量（如 `02:00:00:00:00:01`）。未读取 `device.lock.toml` 等 gitignored 私有 lock 文件，未触碰手机、`tools/device` 实机子命令、`fastboot`、`adb` 或 `tools/xnu-tree`。

---

## 1. 必须回答的取证问题

### 问题 1：USB 日志通道架构真相与精确调用链

**结论：M1 的“USB/UDP 日志”不是 XNU 原生 BSD socket/`kprintf`/`PE_putc` 通道，而是自研 `raphael_kernel_log` 内存 ring → sink 回调 → 自研裸 Ethernet/IPv4/UDP 帧封装 → CDC-ECM bulk IN 直发通道。** XNU 原生 `kprintf`/`printf` 与 `panic()` 字符串**没有**挂钩进该 ring。

1. **无 `kprintf`/`PE_putc` hook**：grep `kernel/patches/` 全部补丁，`kprintf` 仅命中 `core/0002`、`core/0003`、`core/0004`、`core/0005` 中原生已有的 `bsd_init_kprintf("...")` 上下文/调用行，不存在 `PE_putc`、`console_write_char` 或 `kprintf` 回调重定向补丁。`drivers/common/kernel-log/src/raphael_kernel_log.c:45` 的 `raphael_kernel_log_emit` 才是写 ring 的入口；`sm8150_usb_glue.c` 的 sink 注册点是 `drivers/soc/sm8150/usb/src/sm8150_usb_glue.c:622` 的 `raphael_kernel_log_set_sink(&sink)`（全仓唯一把内核日志 ring 接到 USB 的地方）。
2. **自研帧封装（绕过 BSD socket 栈）**：`glue_log_emit`（`drivers/soc/sm8150/usb/src/sm8150_usb_glue.c:448-480`）在 `state->started && sm8150_usb_xfer_ecm_ready(...)`（`:458-460`）为真时，把记录文本追加 `\n`（`:467`），调 `sm8150_usb_log_build_frame`（`:468`）并直接 `sm8150_usb_xfer_tx_ecm`（`:474-476`）。
   - `sm8150_usb_log_default_config`（`drivers/soc/sm8150/usb/src/sm8150_usb.c:1160-1181`）：源 IP `192.168.7.2`（`SM8150_USB_DEVICE_IPV4`，`drivers/soc/sm8150/usb/include/sm8150_usb.h:79`）、目的 IP `192.168.7.1`（`SM8150_USB_HOST_IPV4`，`:78`）、源/目的 UDP 端口均 5140（`SM8150_USB_LOG_UDP_PORT`，`include/sm8150_usb.h:80`；赋值 `sm8150_usb.c:1173-1174`）、TTL 64（`sm8150_usb.c:1176`）、`src_mac=local_mac`、`dst_mac=peer_mac`（`:1180`）。
   - `sm8150_usb_log_build_frame`（`sm8150_usb.c:1221`）手工填写 14B Ethernet（EtherType `0x0800`，`include/sm8150_usb.h:251`）+ 20B IPv4 + 8B UDP 头与校验和；开销 42B（`SM8150_USB_LOG_FRAME_OVERHEAD`，`include/sm8150_usb.h:247`），单帧最大日志 payload 1472B（`SM8150_USB_LOG_MAX_PAYLOAD`，`:249`）。无 ARP、无 DHCP、无 socket。
3. **启动与 flush 完整调用链**（文件相对 `<repo>`）：
   - 入口补丁：`kernel/patches/xnu-11215.81.4/core/0004-start-usb-glue-before-root-mount.patch:63-71` 在 `bsd_init` 内调 `raphael_kernel_usb_start()`，随后调 `raphael_kernel_usb_stage("stage: bsd_init pre-root-mount")`（补丁 `:71`），root mount 后再调 `raphael_kernel_usb_stage("stage: root mounted")`（补丁 `:80`）。
   - `raphael_kernel_usb_start`（`drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:265-312`）：
     1. `xnu_read_mac_property` 读两个 MAC（`:275-279`，读函数体 `:218-251`）；
     2. 填 `ops`（`map_mmio=xnu_map_mmio` 用 `ml_io_map` `:79-105`，`delay_us` 包 XNU `delay()` `:160-168`，`dma_alloc` 用 `IOMallocContiguous` `:170-198`，`ops.phy_power = NULL` `:292`）并调 `sm8150_usb_glue_start(&ops, local_mac, peer_mac)`（`:293`）；
     3. `raphael_kernel_usb_ifnet_start(local_mac)`（`:297`）attach `ue0` BSD 以太网 ifnet（`drivers/soc/sm8150/usb/src/sm8150_usb_ifnet_xnu.c:322-358`，`ifnet_attach` 在 `:199`，名字/单元 `"ue"`/`0` 见 `include/sm8150_usb_ifnet.h:45-46`）；
     4. `IOCreateThread(xnu_usb_thread, NULL)`（`:303`）创建泵线程，`xnu_usb_started=1`，emit `"usb: pump thread started"`（`:308-310`）。
   - `sm8150_usb_glue_start`（`drivers/soc/sm8150/usb/src/sm8150_usb_glue.c:482-626`）内部顺序：参数/MAC 校验（`:499-505`）→ map DWC3/HS PHY/GCC 三个 MMIO 窗口（`:519-542`）→ `glue_gdsc_power_on`（`:544`）→ DMA arena 分配（`:549-563`）→ `sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO)`（`:566`）→ `sm8150_usb_init`（`:579`：wrapper BCR 复位 → 6 个 GCC 时钟 vote → HS PHY 初始化 → DWC3 device core/软复位/Run-Stop 与 `DSTS.DEVCTRLHLT` 轮询）→ `sm8150_usb_xfer_init`（`:605`）→ `sm8150_usb_log_default_config`（`:612`）→ `glue_state.started = true` 并注册 `sink.emit = glue_log_emit`（`:619-622`）→ emit `"usb: controller up"`（`:623`）。
   - 泵循环：`xnu_usb_thread`（`sm8150_usb_xnu_glue.c:253-263`）每轮执行 `sm8150_usb_glue_poll()` + `raphael_kernel_usb_ifnet_poll()`，然后 `assert_wait_timeout(&xnu_usb_wait_event, THREAD_UNINT(0), XNU_USB_WAIT_MS, NSEC_PER_MSEC)` + `thread_block`（间隔 `XNU_USB_WAIT_MS` = `SM8150_USB_GLUE_STATUS_POLL_INTERVAL_US(1000us)/1000` = 1ms，见 `:63-66` 与 `include/sm8150_usb_glue.h:59`）。
   - 冲刷条件：`sm8150_usb_glue_poll`（`sm8150_usb_glue.c:633-653`）先 `sm8150_usb_xfer_poll` 处理 DWC3 事件，再仅当 `sm8150_usb_xfer_ecm_ready` 为真时调 `raphael_kernel_log_flush()`（`:645-651`）。`sm8150_usb_xfer_ecm_ready`（`drivers/soc/sm8150/usb/src/sm8150_usb_xfer.c:470-478`）要求 `initialized && connected && ecm.initialized && ecm.configured && data_alt == SM8150_USB_ECM_DATA_ALT_ACTIVE(1)`（`:205`）。
   - 排队不丢：`raphael_kernel_log_flush`（`drivers/common/kernel-log/src/raphael_kernel_log.c:124-145`）遇 sink 返回非 0（如 bulk IN 单槽在飞 `SM8150_USB_XFER_ERR_BUSY`，`sm8150_usb_xfer.c:1326-1328`）返回 `RAPHAEL_KERNEL_LOG_ERR_SINK` 并保留队首记录；`sm8150_usb_glue_poll` 显式容忍该错误码（`sm8150_usb_glue.c:647-649`）下轮重试。sink 尚未就绪前 `raphael_kernel_log_emit` 只写入固定容量 ring（容量上限 `RAPHAEL_KERNEL_LOG_CAPACITY = 32u` 见 `drivers/common/kernel-log/include/raphael_kernel_log.h:30`）。
   - 与 `ue0` 的关系：`ue0` 是独立的 BSD ifnet 桥（RX 回调 `ue_ifnet_rx_callback`，`sm8150_usb_ifnet_xnu.c:303,348`），供 M2 IPv4/DHCP/SSH 用；5140 日志帧**不经过** `ue0`/BSD socket 栈，只与它共享 DWC3 硬件和同一个 1ms 泵线程。

### 问题 2：启动时机、`core/0004` 等补丁核对与 `udp_packets=0` 根因

1. **`core/0004` 真实身份（已先读 subject 与 diff）**：
   - 文件名：`kernel/patches/xnu-11215.81.4/core/0004-start-usb-glue-before-root-mount.patch`；Subject（`:4`）`core: start USB glue before root mount`；只改 `bsd/kern/bsd_init.c`（diff `:35-84`）。
   - 声明外部符号在补丁 `:43-45`（`extern int raphael_kernel_usb_start(void);`、`extern void raphael_kernel_usb_stage(const char *stage);`）。
   - 调用点在补丁 `:63-71`：位于 `net_init_run()`（补丁上下文 `:50`；pinned `bsd/kern/bsd_init.c:874`）**之后**、`inittodr(0)`（pinned `bsd/kern/bsd_init.c:878`）与 `vfs_mountroot()`（pinned `bsd/kern/bsd_init.c:891`）**之前**。
   - 为什么必须这么晚：补丁说明 `:13-25` 给出证据——`IOCreateThread`/`IOMallocContiguous` 要求 `PE_init_iokit()`→`InitIOKit()`→`IOLibInit()` 已完成（在 `bsd_init` 之前完成，故 `bsd_init` 入口可用）；而 `raphael_kernel_usb_start` 内部还会 `raphael_kernel_usb_ifnet_start` 调 `ifnet_attach`（`sm8150_usb_ifnet_xnu.c:199`），需要 `mbinit`（pinned `bsd/kern/bsd_init.c:715`）、`dlil_init`（`:755`）、`socketinit`（`:759`）、`bsd_autoconf`（`:803`）、`ether_family_init`（`:832`）、`net_init_run`（`:874`）全部就绪（补丁 `:21-25`）。
2. **`arm_init` 阶段的 `raphael_kernel_bringup` 不等于 USB 启动**：
   - `core/0001`（`kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch`）只改 `arm_init` 入口蓝标 `raphael_early_stage_mark_xnu_entry()`（补丁 `:450`）、`dram-base`/`dram-size` fallback（`:465-475`）以及 `arm_vm_init` 之后、`machine_startup` 之前的 `raphael_kernel_bringup(args)`（补丁 `:494-497`，非零返回即 panic）。pinned 对照行：`osfmk/arm/arm_init.c:566`（`arm_vm_init`）、`:672`（`early_random`）、`:677`（`machine_startup`）。
   - `raphael_kernel_bringup`（`drivers/board/raphael/bringup/src/raphael_xnu_glue.c:53-64` → `raphael_bringup_init`，`drivers/board/raphael/bringup/src/raphael_bringup.c`）**不初始化 USB/DWC3/ECM**（`drivers/board/raphael/bringup/README.md` 明确列“不含 USB/ECM/UDP 5140 sink”），只 map GCC/RSC/cmd-db（`raphael_bringup.c:197,206,212`）、bind 并 `sm8150_clock_rpmh_init` 时钟后端（`:254-266`）、SPMI/WDT 等，且起始处调用 `raphael_kernel_log_reset()`（`:181`）清空 ring——所以 `arm_vm_init` 之前的早期日志也不会留在 ring 里等 USB 发出。
3. **`arm_vm_init` 前/刚返回时 USB 是否可用：不可用。** `ml_io_map` 虽在 `arm_vm_init` 后可用（`core/0004` 说明 `:18-20`），但 USB 唯一启动函数 `raphael_kernel_usb_start` 只挂在 `bsd_init` 的 `net_init_run()` 之后；此前 pump 线程、DMA 缓冲、EP0/xfer 引擎、`raphael_kernel_log` sink 全都不存在。
4. **当前实验 `udp_packets=0`、`usb_ecm_seen=false` 的代码级解释（明确回答）**：
   - 最近真机实验根本没跑到 `bsd_init`：`docs/STATUS.md:14` 记载 retry-10b 停在 `arm_init` 纯蓝 `XNU_BOOT_ARGS` 阶段、90s 内 0 新 USB/无 ECM/0 UDP，“未到 `bsd_init` `net_init_run()`”；`docs/STATUS.md:18` 记载随后进展已跨过 `ml_parse_cpu_topology`，定位到 `arm_vm_init` 内 `early_random()`→`bootseed_init`→`PE_get_random_seed` 因 `/chosen` 缺 64 字节 `random-seed` 触发 `panic("no random seed")`（对应 pinned `osfmk/arm/arm_init.c:672` 调用点），随后 30s 硬件看门狗自动回 fastboot（`docs/STATUS.md:10,18`）。
   - 由于 `raphael_kernel_usb_start` 的唯一点是 `core/0004` 补丁 `:65`（在 `bsd_init` `net_init_run()` 后），在 `arm_vm_init` panic 时该函数**一次都没执行**：`ops.map_mmio` 未跑、`sm8150_usb_init` 未把 `DCTL.RUN_STOP` 置位（`drivers/soc/sm8150/usb/src/sm8150_usb.c:622`）、USB 设备从未向总线发出 ECM gadget 描述符、sink 未注册（`raphael_kernel_log.c:112-119`）、泵线程未创建。
   - 主机侧观测定义决定了它必然为 0/false：`tools/lib/early_observe.py:327-335` 只对 host UDP socket（默认绑 `0.0.0.0:5140`，`:183-184`）收到的数据报累加 `_packet_count`，汇总为 `udp_packets`（`:495`）；`usb_ecm_seen` 只在 sysfs 检测到 `ECM_USB_IDS`（`0525:a4a1` 或 `1209:0001`，`:42,440-441`）时为真并写入 summary（`:503`）。手机停在 `arm_vm_init` 根本没枚举 USB 网卡也没发任何帧，故 `udp_packets=0`、`usb_ecm_seen=false` 是**“USB 启动点在 `bsd_init` 后期，而内核在 `bsd_init` 之前的 `arm_vm_init` 已 panic”**的必然结果，而非 USB 驱动、PHY 或 GIC 已被证伪。
   - 即便未来跨过 `bsd_init` 启动点，若 MAC 未注入（返回 `RAPHAEL_USB_XNU_ERR_MAC`）或 altsetting 1 未激活，同样会出现 `usb_ecm_seen=true` 而 `udp_packets=0`（见 §2.4 模型验证与 §4 提案）。

---

### 问题 3：PHY / 时钟 / GDSC / MAC 与 GIC 依赖清单

#### 3.1 硬件基址、复位、时钟、GDSC 与 link 状态逐项核对

| 项目 | 仓库事实与来源（相对路径:行号） | 代码实现位置与默认路径是否调用 | 状态 |
| --- | --- | --- | --- |
| DWC3 基址/大小 | `0x0a600000` / `0xcd00`（`drivers/soc/sm8150/usb/include/sm8150_usb.h:55-56`；`boards/raphael/board.toml:689-690`） | `xnu_map_mmio` 只接受 DWC3/HS PHY/GCC 三窗并经 `ml_io_map` 映射（`drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:79-105`）；`sm8150_usb_glue_start` 开头映射（`src/sm8150_usb_glue.c:522-527`） | 已实现且默认调用 |
| wrapper 基址 | `0x0a6f8800` / `0x400`（`include/sm8150_usb.h:57-58`；`board.toml:691-692`） | 仅在 `board_config` 记录（`src/sm8150_usb.c:137`），XNU `xnu_map_mmio` 不为 wrapper 建窗口（`xnu_glue.c:94-103`），实际寄存器操作走 GCC/DWC3 窗口 | 事实记录；无独立 wrapper 窗口访问 |
| HS PHY 基址/大小 | `0x088e2000` / `0x400`（`include/sm8150_usb.h:67-68`；`board.toml:712-713`） | `xnu_map_mmio` 映射；`glue_phy_read/write` 读写（`src/sm8150_usb_glue.c:260-282`），`sm8150_usb_init` 调 `backend->phy_init`（`src/sm8150_usb.c:473`） | 已实现且默认调用 |
| GCC 基址/大小 | `0x100000` / `0x1f0000`（`drivers/soc/sm8150/clock-rpmh/include/sm8150_clock_rpmh.h:41-42`） | USB glue 映射 GCC 窗（`sm8150_usb_xnu_glue.c:98,126-128`）；`clock-rpmh` 后端由 bringup 单独 map（`drivers/board/raphael/bringup/src/raphael_bringup.c:197`） | 已实现且默认调用（两处独立映射） |
| USB30_PRIM GDSC 上电检查 | `gdscr` offset `0xf004`、`CFG_GDSCR` offset `0x4`、`SW_COLLAPSE` bit0、`POWER_UP_COMPLETE` `0x10000`、超时 1500us/步长 1us（`include/sm8150_usb_glue.h:64-73`；`board.toml:844-850`） | `glue_gdsc_power_on`（`src/sm8150_usb_glue.c:130-175`）清 SW_COLLAPSE → 1us 步进轮询 POWER_UP_COMPLETE → 1us enable delay；在 `sm8150_usb_glue_start:544` 调用 | 已实现且默认调用；失败返回 `SM8150_USB_GLUE_ERR_POWER`(4) → XNU 码 14 |
| 控制器 wrapper BCR 复位 | `GCC_USB30_PRIM_BCR` offset `0xf000`（`include/sm8150_usb_glue.h:60`；`board.toml:840`） | `glue_usb_reset_controller`（`src/sm8150_usb_glue.c:236-258`）assert→1us→deassert + readback；`sm8150_usb_init:466` 调用 | 已实现且默认调用 |
| DWC3 软复位与 Run/Stop | `DCTL.CSFTRST` 轮询 1000 次×1us；`RUN_STOP` 后 `DSTS.DEVCTRLHLT==0` 轮询 2000 次（`include/sm8150_usb.h:185-188`） | `sm8150_usb.c:528-550`（软复位）、`:621-644`（置 RUN_STOP + 轮询 DEVCTRLHLT） | 已实现且默认调用 |
| HS PHY 复位 | `GCC_QUSB2PHY_PRIM_BCR` offset `0x12000`（`include/sm8150_usb_glue.h:61`；`board.toml:841`） | `glue_phy_reset_line`（`src/sm8150_usb_glue.c:295-308`）→ `sm8150_usb_phy_init` 的 `phy_reset`（`src/sm8150_usb_phy.c:80-86,110-120`） | 已实现且默认调用 |
| HS PHY `RPMH_CXO` 参考时钟 vote | `hs_phy_clock = "RPMH_CXO_CLK"`（`board.toml:714`）；`RPMH_CXO` 资源 `"xo.lvl"`、on 值 `0x3`（`sm8150_clock_rpmh.h:54-55`） | `sm8150_usb_glue_start:566` 调 `sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO)` → `rpmh_clock_apply`（`drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh.c:843-846`）走 RPMh RSC/TCS 与 cmd-db | 已实现且默认调用；**依赖 `clock-rpmh` 已 init（见下）** |
| 核心时钟 vote（6 个 GCC 分支时钟） | `board.toml:698-705` `clocks` 列表与 `assigned_mock_utmi_hz=19200000`、`assigned_master_hz=200000000`（`:706-707`） | `sm8150_usb_prepare_clocks`（`src/sm8150_usb.c:397-433`）：先 `set_rate` MOCK_UTMI 19.2MHz / MASTER 200MHz，再按数组序 enable `CFG_NOC_USB3_PRIM_AXI`、`USB30_PRIM_MASTER`、`AGGRE_USB3_PRIM_AXI`、`USB30_PRIM_SLEEP`、`USB30_PRIM_MOCK_UTMI`、`USB3_SEC_CLKREF`（`:399-406,423-427`）；`sm8150_clock_enable` 写分支 enable 位并轮询 branch halt/enable 位（`clock-rpmh/src/sm8150_clock_rpmh.c:832-860`） | 已实现且默认调用（在 `sm8150_usb_init:469`） |
| `ref_aux` 字面键核对 | 在 `boards/`、`drivers/`、`kernel/` 全量 grep `ref_aux`（忽略大小写）为 **0 命中** | DTS 对应关系：6 时钟列表来源标注为 `sm8150.dtsi:3618-3629`（`board.toml:734`）；其中第 6 个 `gcc_usb3_sec_clkref_clk` 承担 USB3 次级参考/aux 参考角色，`RPMH_CXO` 承担 HS PHY 晶振参考角色 | **无字面 `ref_aux` vote 项**，勿凭名字臆造；实际 vote 即上述 `RPMH_CXO` + 6 个 GCC 分支 |
| `clock-rpmh` 初始化前置 | `clock_state.initialized` 仅由 `sm8150_clock_rpmh_init` 置真（`clock-rpmh/src/sm8150_clock_rpmh.c:518-541`）；未初始化时 `sm8150_clock_enable` 直接返回 `ERR_NOT_INITIALIZED`（`:835-837`），`set_rate` 同理需已 init | 在 XNU 默认链中由 `arm_init` 的 `raphael_kernel_bringup` 调 `sm8150_clock_rpmh_hw_bind`+`sm8150_clock_rpmh_init` 完成（`raphael_bringup.c:254-266`，cmd-db 物理地址硬编码 `0x85f20000` size `0x20000`，`sm8150_clock_rpmh.h:52-53`）；`raphael_kernel_usb_start` **自己不初始化** `clock-rpmh` | **隐式跨模块前置**：若 bringup 未成功跑完（或被绕过/反初始化），USB 在 CXO vote 处失败，返回 `SM8150_USB_GLUE_ERR_CLOCK`(5) → XNU 码 `10+5=15`（`include/sm8150_usb_glue.h:89`、`include/sm8150_usb_xnu.h:39`） |
| PHY regulator rails（`vdda-pll`/`vdda33`/`vdda18`）与 `phy_power` | `board.toml` 无这些 regulator 键；`sm8150_usb_glue.h:116-118` 注释称 PMIC 映射待取证 | XNU glue **显式写死** `ops.phy_power = NULL`（`sm8150_usb_xnu_glue.c:292`）；`glue_phy_power` 在回调为 NULL 时返回 0 跳过（`src/sm8150_usb_glue.c:284-293`）；`sm8150_usb_phy.c:105` 视为 power_on 成功继续复位/配置序列 | **未实现真机 rails 上电代码**：代码层面静默假设 bootloader 已给 PHY 供电；若 ABL 未供电或已关电，PHY 初始化寄存器写入/readback 或后续 link 可能失败。列为 open-item |
| PHY reset 与参数/调谐序列 | `board.toml:757-792`（femto-v2 参数与 raphael 覆盖 `0x70<-0x83`、`0x74<-0x2c`） | `src/sm8150_usb_phy.c:89-222` 复位、去 siddq/lsuspend、PLL/VBUS/refclk/覆盖序列 + `param-override` | 已实现且默认调用 |
| link 状态检测/轮询 | `board.toml` 未定义主动 link poll 参数 | 未实现独立“主动 link 状态轮询函数”。代码靠 host 发起 USB 枚举 + `DEVTEN_COMMON_MASK`（`src/sm8150_usb.c:614`）使能设备事件，在泵循环里 `process_device_event` 处理 `DISCONNECT`/`RESET`（置 `connected=true`）/`CONNECT_DONE`（记录 `last_speed`）/`LINK_STATUS_CHANGE`（记录 `last_link_state`）（`src/sm8150_usb_xfer.c:1089-1141`）；`sm8150_usb_xfer_poll` 轮询 `GEVNTCOUNT(0)`（`:1264-1272`） | 被动事件驱动 + 1ms 轮询事件缓冲；无独立 link 轮询循环（物理链路依赖 host 侧 USB 连接与 VBUS） |
| `ue0` ifnet 默认路径 | `module.json` `sources` 含 `src/sm8150_usb_ifnet.c` 与 `src/sm8150_usb_ifnet_xnu.c`（`drivers/soc/sm8150/usb/module.json`） | `raphael_kernel_usb_ifnet_start`（`sm8150_usb_ifnet_xnu.c:322-358`）在 pump 线程启动前调用，若失败回滚 glue 并返回 `RAPHAEL_USB_IFNET_XNU_ERR_IFNET`（80，`sm8150_usb_xnu.h:41`） | 已实现且默认调用（XNU glue 强制先起 `ue0`） |

**错误码速查（`sm8150_usb_xnu.h:37-41` + `include/sm8150_usb_glue.h:83-102` + `sm8150_usb_glue.c:294-306`）**：
`raphael_kernel_usb_start` 返回 0=成功；1=`ERR_MAC`；`10 + glue_status` 为 glue 失败（如 POWER=4→14、CLOCK=5→15、DMA=7→17、RESET=8→18、PHY=9→19）；40=`ERR_THREAD`；80=`ERR_IFNET`。注意 `RAPHAEL_USB_XNU_ERR_GLUE_BASE(10)` 与 `SM8150_USB_GLUE_ERR_MMIO(10)` 是不同编码空间，解读 printf 的 `%d` 时先按是否属于 `{1,40,80}` 判定。

#### 3.2 MAC 属性 `raphael-usb-mac` / `raphael-usb-peer-mac` 格式核对

**结论：两侧对“6 字节原始二进制、非全零、首字节 bit0=0（单播）”的期望字节级完全一致；不会写出 17 字节冒号字符串。但属性注入是 `adt.py generate` 的可选 CLI 开关，不会由 `boot/integrate.py` 自动完成。**

- **写入端（`boot/adt/adtlib.py`）**：
  - `_validate_runtime_mac`（`boot/adt/adtlib.py:549-555`）：要求 `isinstance(value, (bytes, bytearray))` 且 `len(value) == 6`（`:550`），`raw == b"\0"*6` 或 `(raw[0] & 1) != 0` 抛 `AdtError`（`:553-554`），`return raw`（`:555`）直接返回原始 6 字节。
  - `_parse_mac_text`（`:558-568`）：把 lock 里的文本去掉空白/`:`/`-`，要求剩 12 个 hex 字符后 `bytes.fromhex` 成 **6 字节二进制**再过 `_validate_runtime_mac`。
  - `generate_adt`（`:617-689`）：对非 None 的 `usb_mac`/`usb_peer_mac` 先调 `_validate_runtime_mac`（`:628-631`），再用 `_set_or_add_prop` 把**6 字节原始 bytes**写入 `/chosen` 的 `"raphael-usb-mac"`（`:656-659`）与 `"raphael-usb-peer-mac"`（`:660-663`），manifest 只记布尔 `usb_mac_injected`/`usb_peer_mac_injected`（`:684-685`），不泄漏 MAC 值。
  - 调用者与触发时机：`boot/adt/adt.py:26-63` 的 `cmd_generate` 只在显式传入 `--usb-mac-from-lock`（`action="store_true"`，默认 False，定义于 `boot/adt/adt.py:128-132`）时才调 `load_usb_macs_from_device_lock`（`boot/adt/adt.py:46-52` → `adtlib.py:571-600`）并传给 `generate_adt`（`adt.py:53-55`）。不传该 flag 时 `usb_mac=None`，`generate_adt` 根本不写这两个属性。`load_usb_macs_from_device_lock` 读 `[private_note].usb_mac`（缺则回退 `wifi_mac`，`adtlib.py:589-594`），**强制要求** `[private_note].usb_peer_mac`（缺失即抛错，`:595-596`），并拒绝 `local == peer`（`:598-599`）。
  - `boot/integrate.py` 何时触发：它**从不调用 `generate_adt`**。它读取预先存在的 ADT 输入（默认 `"adt": "artifacts/adt/kernel.adt"`，`boot/integrate.py:80`；读入点 `:3182`），只做 `_validate_adt_input`（`:333-337,3224`）与 `inject_boot_metadata`（`:340-356,3225`），后者用 `set_chosen_properties`（`boot/adt/adtlib.py:511-546`）只覆盖 `boot-version` 与 kernel sha256 两个字符串键并调 `_clear_placeholder_flags`（`adtlib.py:494,543`），不会删除或改写已存在的 6 字节 MAC 属性。因此：**打包前必须先单独执行带 `--usb-mac-from-lock` 的 ADT 生成；直接拿未注入 MAC 的旧 `kernel.adt` 打包，设备上必然缺属性。**
- **读取端（XNU glue）**：
  - 属性名宏：`RAPHAEL_USB_XNU_MAC_PROPERTY "raphael-usb-mac"`、`RAPHAEL_USB_XNU_PEER_MAC_PROPERTY "raphael-usb-peer-mac"`（`drivers/soc/sm8150/usb/include/sm8150_usb_xnu.h:33-34`），字符串逐字符一致。
  - 读取与校验：`xnu_read_mac_property`（`drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:218-251`）用 `SecureDTLookupEntry(NULL, "/chosen", ...)`（`:229`）与 `SecureDTGetProperty`（`:233`）取 `/chosen` 属性，要求 `value != NULL && size == 6u`（`:235`），逐字节拷贝并检查非全零、`(mac[0] & 0x01u) == 0`（`:238-249`）。随后 `sm8150_usb_glue_start` 的 `mac_valid`（`src/sm8150_usb_glue.c:50-64`）与 `sm8150_usb_log_default_config`/`validate_log_config`（`src/sm8150_usb.c:1167,1215`）再次校验非全零/单播。
  - 读取失败行为：**返回错误，绝不 fallback、绝不 panic、绝不触碰硬件**。任一 MAC 属性缺失/长度不符/全零/组播，`raphael_kernel_usb_start` 在 `:275-279` 立即返回 `RAPHAEL_USB_XNU_ERR_MAC`(1)（此时还没 map MMIO 也没 `glue_start`）。`core/0004` 补丁 `:66-69` 对非零只打印 `raphael: USB glue start failed (%d)` 到原生 printf，不阻塞 root mount；因此 pump 线程永远不会启动，日志 sink 也不会注册。
  - `peer_mac` 的真机作用：`peer_mac` 被直接用作 5140 日志帧以太网目的 MAC（`sm8150_usb.c:1180,1245-1246`），而 host 侧 `peer_mac` 必须与 host USB ECM 网卡接口的实际 MAC 匹配（或 host 接口处于混杂模式），否则 host NIC 在链路层就会丢弃目的 MAC 不是自己的单播帧——“host 配了 192.168.7.1 IP”并不足以收到帧。

#### 3.3 中断 vs 轮询（对照 `T-M1-PRE-04` GIC 结论）

- **GIC 事实背景**：`T-M1-PRE-04`（`docs/gic-timer-route-analysis.md` §1.2）证明 RAPHAEL 配置未定义 `HAS_GIC_V3`，pinned `pe_fiq.c` 的 `pe_init_fiq` 编译为空函数（`pe_fiq.c:173-176`）；pinned XNU 全树不存在 `pe_fiq`/`ml_get_pic_base` 函数；`gPicBase` 只在 `pe_identify_machine.c:208-212` 按 Apple AIC ADT 节点映射，对 SM8150 GICv3 无实际驱动作用。
- **USB 是否写死依赖 IRQ：否，XNU 路径是纯轮询（polled）**：
  - DWC3 GIC SPI 133 只作事实常量记录：`SM8150_USB_GLUE_IRQ_GIC_SPI 133u`（`include/sm8150_usb_glue.h:51`）、`board.toml:831` `irq_gic_spi = 133`，源码中没有任何 GIC 中断注册（无 `ml_install_interrupt_handler`/`IOInterruptEventSource`/IRQ 使能调用）。
  - 控制器事件、DMA TRB 完成、EP0 setup/request、枚举、altsetting 切换和 bulk OUT 收包全部由 `sm8150_usb_xfer_poll`（`src/sm8150_usb_xfer.c:1249-1304`）主动读 `GEVNTCOUNT(0)` 寄存器（`:1264-1272`，掩码 `0xfffc`，非 0 则遍历事件缓冲调 `process_event` 并回写 `GEVNTCOUNT` 确认）推进，不依赖 GIC 中断投递。
  - **开启条件/参数**：不需要额外 boot-arg 或参数开启 polled——`raphael_kernel_usb_start` 成功完成 `sm8150_usb_glue_start` 和 `raphael_kernel_usb_ifnet_start` 后无条件 `IOCreateThread(xnu_usb_thread, NULL)`（`drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:303`）；线程循环体（`:256-261`）用 `assert_wait_timeout(&xnu_usb_wait_event, XNU_USB_THREAD_UNINT=0, XNU_USB_WAIT_MS=1, XNU_USB_NSEC_PER_MSEC=1000000)` + `thread_block` 周期性超时唤醒（1ms 周期，来源 `SM8150_USB_GLUE_STATUS_POLL_INTERVAL_US=1000`，`include/sm8150_usb_glue.h:59`；参数定义 `sm8150_usb_xnu_glue.c:61-66`）。因为没有任何中断源 signal `xnu_usb_wait_event`，每次唤醒靠超时，天然在无 GIC 中断环境下运行。
  - 真正约束不是 GIC，而是：**(a) 必须活到 `bsd_init` 挂钩点**（IOKit/线程调度/BSD 网络栈已就绪）；**(b) host 侧 USB 物理连接与 host 驱动 `cdc_ether` 主动完成总线复位、`SET_CONFIGURATION` 和 `SET_INTERFACE` alt=1**（`SET_INTERFACE` 处理在 `src/sm8150_usb_xfer.c:656-688`，调 `sm8150_usb_ecm_set_interface` 置 `data_alt=1` 见 `src/sm8150_usb.c:937-939`，并 `arm_bulk_out` 启动批量接收）；**(c) UDP 5140 日志是纯 TX 通道**，`glue_log_emit` 只调 `sm8150_usb_xfer_tx_ecm`（`src/sm8150_usb_glue.c:474`），主机回包/ARP 请求不在日志路径上（bulk OUT 收到的帧只送给 `ue0` RX 回调）。

---

## 4. 最小验证路径提案（纯文本）与 manifest 过期核对

### 4.1 单变量验证顺序与 host 观测判据

先引用仓库内 `tools/` 中观测字段/选项的**真实定义行号**（只读引用，本卡未运行它们）：

- `tools/lib/early_observe.py`：
  - `ECM_USB_IDS = frozenset(("0525:a4a1", "1209:0001"))`（`:42`）、`FASTBOOT_USB_ID = "18d1:d00d"`（`:41`）。
    - **细节核对**：本仓自研 gadget 默认 VID/PID 就是 `SM8150_USB_GLUE_ID_VENDOR = 0x0525`、`SM8150_USB_GLUE_ID_PRODUCT = 0xa4a1`（`include/sm8150_usb_glue.h:23-27,76-77`），即 `0525:a4a1`；`early_observe.py:40` 注释把 `1209:0001` 称为 raphael pair，但当前 C 代码默认 identity 用 `0525:a4a1`。`ECM_USB_IDS` 同时包含两者，判据功能兼容。
  - 默认值：`udp_bind="0.0.0.0"`、`udp_port=5140`（`:183-184`）。
  - `udp_packets`：定义于 summary 字典 `:495`（值来自 `self._packet_count`，由 `_udp_reader` 的 `sock.recvfrom` 每次收到任意 UDP 数据报加 1，`:327-335`——它**不校验** payload 内容或源 IP，所以任何到达 host 5140 端口的 UDP 包都会计数；`udp-5140.log` 也只记 `bytes=<len>`，`:283-286,343`）。
  - `usb_new_ids`：summary `:501`（`sorted(self._usb_new_first_seen)`；由 `:437-438` 收集 `cur_usb - self._baseline_usb` 的 VID:PID 差集）。
  - `usb_ecm_seen`：summary `:503`（`:302` 初始化 + `:440-441` 只要 `cur_usb & ECM_USB_IDS` 非空就置 True）。
  - 其它有用判据：`net_ifaces_added`（`:505`，新增 host 网卡接口名）与 `boot_ok`（`:478,492`，来自 `fastboot boot` 结果 `boot_result.get("ok")`）。
  - `compute_verdict`（`:102-114`）：`boot_ok` 为 False 一律 `"fail"`（`:106-107`）；`--expect usb-ecm` 判 `usb_ecm_seen`（`:112-113`）；`--expect udp` 判 `udp_packets > 0`（`:110-111`）。注意 `_sample_window` 在 `boot_ok=False` 时只观测 `FAILED_BOOT_TAIL_S=1.0` 秒尾窗（`:55,444-447`）——若 `fastboot boot` 本身失败，观测窗口会缩到 1s。
- `tools/device` 的 `ram-boot` 参数定义（只读位置，不执行）：子命令 `"ram-boot"`（`tools/device:2306`）、`--observe`（`:2341`）、`--udp-bind`（`:2370`）、`--udp-port`（`:2375`）、`--expect`（`:2390`）；观测结果挂到 `result["observation"]`（`tools/device:2100`），stdout 摘要打印 `verdict` 与 `udp_packets`（`tools/device:2124-2126`）。

按 M1 主线窗口推进的**单变量验证顺序建议**（每步只变一个因素，前一步判据过了再进下一步）：

1. **阶段 0（当前窗口：先跨过 `arm_vm_init` 到 `bsd_init`，不加 USB 代码）**
   - 假设/主线：USB 在 `arm_vm_init` 阶段不可能有输出；先由主线 `T-M1-42`（`random-seed` 注入）及后续 `T-M1-PRE-07`/`PRE-09` 窗口推进到 `machine_startup`/`bsd_init`。
   - 纯观测点建议（仅文本，不写代码）：若需屏幕确认已跨过 `arm_vm_init` 并触达 `arm_init` 后段，可借用独立实验分支 `feat/overnight-m1-guard`（commit `239d020`）中未合入 `main` 的色带插桩 `core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch` 的色带布局思路——其 Band 0 bar5 标在 `arm_vm_init` 之后（经 `ml_io_map`）、bar7 在 `raphael_kernel_bringup` 之前。
     - **编号陷阱必须写明**：在当前 `main`/本分支上，`kernel/patches/xnu-11215.81.4/core/0007-reserve-physmap-twig-alignment-padding-in-l1-range.patch` 是 **physmap L1 twig 对齐补丁，不是色带**（`docs/STATUS.md:33` 也说明 overnight 色带 `core/0007` 不合并 `main`，同时 `core/0007` 号在 `main` 已被占用）。若后续真做色带观测，必须在独立实验分支以新序号（如 `0008`）或替换非冲突补丁实现，不能凭编号引用。
   - host 判据：仍预期 `udp_packets=0`、`usb_ecm_seen=false`；若 `fastboot boot` 的 `boot_ok=True`（`fastboot` 返回 OKAY）且屏幕越过蓝标进入后续 `bsd_init` 色带，才进入阶段 1。
2. **阶段 1（确认 ADT MAC 注入 + 到达 `bsd_init` USB 启动点）**
   - 单变量：在打包前先跑带 `--usb-mac-from-lock` 的 `boot/adt/adt.py generate`，确认输出 manifest `usb_mac_injected=true` 且 `usb_peer_mac_injected=true`（`boot/adt/adtlib.py:684-685`），再跑 `boot/integrate.py`（它会原样保留这 6 字节属性，`boot/adt/adtlib.py:531-543`）；设备 lock 需含 `usb_peer_mac`（未确认项，见 open-item，禁止把真实 MAC 写进证据）。
   - 判据：跨过 `bsd_init` 挂钩点后 `usb_new_ids`（`tools/lib/early_observe.py:501`）出现基线外新 VID:PID；若未出现但系统继续 root mount，看屏幕原生 `printf` 是否打出 `raphael: USB glue start failed (N)`（`core/0004` 补丁 `:67-68`），按 N 查错：1=MAC 属性缺失/格式不符（未注入 `--usb-mac-from-lock` 最可能）、14=GDSC 未上电、15=时钟 vote 失败（重点查 `clock-rpmh` 是否已被 bringup init 或 RPMh CXO vote 被拒）、17=DMA arena 分配失败、18=BCR 复位失败、19=PHY init 失败、40=泵线程创建失败、80=`ue0` ifnet attach 失败。
3. **阶段 2（host 枚举 ECM：`usb_ecm_seen=true`）**
   - 判据：`usb_ecm_seen=true`（`tools/lib/early_observe.py:503`）或 `usb_new_ids` 含 `0525:a4a1`，并观察 `net_ifaces_added`（`:505`）出现新以太网接口（说明 host `cdc_ether` 已识别并 probe，通常会接着下发 `SET_INTERFACE` alt=1）。`--expect usb-ecm`（`:112-113`）对应这一层。
   - 单变量排查：若此步仍无 `0525:a4a1`，一次只查一类——USB 线/口（必须物理连到观测主机且 VBUS 有效）、PHY rails 是否真上电（当前 `phy_power=NULL` 无代码保证）、GDSC/clock 是否已 vote 成功。此阶段**不要求** `udp_packets>0`（host 驱动未 bind/altsetting 0 时 ECM 帧不会发送，`sm8150_usb_glue.c:458-460`）。
4. **阶段 3（ECM link up → UDP 5140 首包：`udp_packets>0`）**
   - 判据：`udp_packets >= 1` 且 timeline 出现 `udp_first_packet`（`tools/lib/early_observe.py:336-339`）；`--expect udp`（`:110-111`）判 pass 还需 `boot_ok=True`。
   - host 侧必要外部条件（工具**明确不做**：`early_observe.py:8-9` 声明从不运行 `nmcli`/`ip` 或改主机网络配置）：在枚举出的 host ECM 网卡接口上人工/预配置静态 IP `192.168.7.1/24`、链路 up，并使 host 接口 MAC 与注入的 `peer_mac` 一致（或接口置混杂模式）以接收 `dst_mac=peer_mac` 的单播帧；设备侧无需 ARP/DHCP（MAC/IP/端口全部硬编码自 ADT 配置，`sm8150_usb.c:1160-1181`）。
   - 验收后核对：设备泵线程会把 bringup 之后积累在 ring 中的 `"bringup: ..."`、`"usb: controller up"`、`"usb: pump thread started"`、`"stage: bsd_init pre-root-mount"`、`"stage: root mounted"` 记录以 `192.168.7.2:5140 → 192.168.7.1:5140` UDP 报文发出。注意 `early_observe.py` 只记字节数不记文本，需要看具体文本时另用只读抓包观察（另行授权窗口），证据里绝不落 MAC。

### 4.2 `kernel/subsystems/usb/manifest.toml` 原文清单与过期/不符核对

`kernel/subsystems/usb/manifest.toml` 全文无顶层 `source` 字段；源码清单在 `modules = ["soc/sm8150/usb"]`（`:6`）指向的 `drivers/soc/sm8150/usb/module.json` `sources`（7 个 `.c`，含 `sm8150_usb_xnu_glue.c`、`sm8150_usb_ifnet_xnu.c`）。`host_tests`（`:7-18`）共 10 项：
- `drivers/soc/sm8150/usb/tests/test_usb.c`（`:8`）
- `drivers/soc/sm8150/usb/tests/test_usb_phy.c`（`:9`）
- `drivers/soc/sm8150/usb/tests/test_usb_xfer.c`（`:10`）
- `drivers/soc/sm8150/usb/tests/test_usb_glue.c`（`:11`）
- `drivers/soc/sm8150/usb/tests/test_usb_ifnet.c`（`:12`）
- `drivers/soc/sm8150/usb/tests/test_usb_ifnet_xnu.c`（`:13`）
- `drivers/soc/sm8150/usb/tests/test_usb_xnu_glue.c`（`:14`）
- `tests/test_usb_driver.py`（`:15`）
- `tests/test_usb_glue.py`（`:16`）
- `tests/test_usb_ifnet.py`（`:17`）

其他配置：`boot_args = []`（`:20`）、`device_smoke = []`（`:19`）、`evidence = []`（`:21`）。profile 启用配置不在 manifest，而在 `boards/raphael/modules.toml:5-7`：`daily`、`debug`、`recovery` 三个 profile **都**包含 `"soc/sm8150/usb"`（且包含 `common/kernel-log`、`soc/sm8150/clock-rpmh`），即 USB 模块已在默认 daily 外部模块列表中链接。`boards/profiles/daily.toml:6`、`boards/profiles/debug.toml:6` 的 `bootargs` 均为 `[]`，`boards/profiles/recovery.toml:6` 为 `["raphael_recovery"]`，均无 USB/kprintf/debug boot-arg。

`next_action`（`manifest.toml:22`）原文：
> `T-M1-16 retry-4: RAM-boot smoke with T-M1-30 pre-root-mount USB log channel to collect on-device USB enumeration/UDP 5140 evidence and early bringup/stage logs; verify PHY rails/GDSC/clock/runtime ADT MAC property injection; T-M2-16: verify ue0 ifnet IPv4/DHCP/SSH path on device`

`limits`（`manifest.toml:23-32`）8 条原文位置与要点：
1. `manifest.toml:24`：T-M1-30 moved the single bsd_init hook after net_init_run() and before inittodr()/root mount ... no on-device early-log evidence yet (T-M1-16 retry-4), and arm_init/PE_init_iokit failures before bsd_init still have no USB/log transport
2. `manifest.toml:25`：Runtime local/peer MACs are injected from ADT /chosen properties generated from the gitignored private lock (boot/adt --usb-mac-from-lock); no MAC is stored in the repository. device.lock.toml currently lacks usb_peer_mac: T-M1-16 must add it or configure the host interface MAC
3. `manifest.toml:26`：HS PHY regulator rails (vdda-pll/vdda33/vdda18) have no board mapping; phy_power stays an optional injected hook pending T-M1-16 evidence
4. `manifest.toml:27`：DWC3 GIC SPI 133 is recorded; XNU uses a polled event-buffer kernel thread (1 ms pinned run/stop poll interval) because the Apple interrupt-controller path is not adapted for SM8150
5. `manifest.toml:28`：High-speed USB2 only ... USB host/mass storage/SSH server ... and Wi-Fi are out of scope
6. `manifest.toml:29`：No unsourced delay/retry value or diagnostic boot-arg is added; polling bounds are copied from the pinned Linux DWC3/GDSC/reset sources
7. `manifest.toml:30`：T-M2-17 ue0 ifnet bridge is host-tested with synthetic ifnet/mbuf/glue backends and XNU KPI references only; no full XNU link or on-device IPv4/DHCP/route/SSH evidence until T-M2-16 ...
8. `manifest.toml:31`：No on-device USB enumeration/UDP 5140 evidence until T-M1-16

**已过期或与代码现状不符的条目与建议新表述（仅建议文本，本卡不改 manifest）**：

- **A. `next_action`（`:22`）与 `limits` 第 1 条（`:24`）中的 `retry-4` 口径过期、且未交代当前卡点窗口**：
  - 现状不符点：主线已不止 retry-4（`docs/STATUS.md:11-19` 已记录 retry-10b 与 `arm_vm_init`/`early_random` panic、正推进 `T-M1-42`）；`retry-10b` 已实证在到 `bsd_init` 前 0 USB/0 UDP，所以“等 retry-4 采 early-log”表述误导读者以为只需再跑一次 USB 验证。此外 `limits[0]` 的 “arm_init ... have no USB/log transport” 方向正确，但未点明 `bringup` 在 `arm_init` 起始 `raphael_kernel_log_reset()`（`drivers/board/raphael/bringup/src/raphael_bringup.c:181`）清空 ring，且 5140 通道只承载 `raphael_kernel_log` ring 而不挂钩原生 `kprintf`。
  - 建议新表述（`limits` 第 1 条）：
    > `T-M1-30`/`core/0004` places `raphael_kernel_usb_start` in `bsd_init` after `net_init_run()` and before `inittodr(0)`/root mount; it carries only `raphael_kernel_log` ring records (not XNU `kprintf`/`panic`) as raw Ethernet/IPv4/UDP 5140 frames over CDC-ECM bulk IN. Kernels panicking before `bsd_init` (currently `arm_vm_init`/`early_random`, see `T-M1-42`) never start USB (`udp_packets=0`, `usb_ecm_seen=false`); USB log evidence must be collected on the first RAM boot that reaches `bsd_init` post-`net_init_run()`.
  - 建议新表述（`next_action`）：
    > `T-M1-42+` reach `bsd_init` pre-root-mount hook in one-variable RAM-only boots; preflight ADT generated via `boot/adt/adt.py generate --usb-mac-from-lock` (confirm `usb_mac_injected`/`usb_peer_mac_injected` manifest booleans) and host `192.168.7.1/24` + matching host interface MAC (or promiscuous); then observe `usb_new_ids` -> `usb_ecm_seen` -> `udp_packets > 0` and verify PHY rail state/GDSC/clock votes on device. `T-M2-16`: verify `ue0` IPv4/DHCP/SSH separately.

- **B. `limits` 第 2 条（`manifest.toml:25`）“or configure the host interface MAC” 与代码硬失败逻辑不符**：
  - 代码证据：`load_usb_macs_from_device_lock` 在 `usb_peer_mac` 缺失时无条件抛 `AdtError`（`boot/adt/adtlib.py:595-596`），给 host 接口改 MAC **不能**让 `--usb-mac-from-lock` 生成 ADT 成功；同时未说明 `boot/integrate.py` 不自动生成 ADT（`boot/integrate.py:80,3224-3225`）。另外本卡按隐私红线未读取私有 lock，故“lock 当前仍缺 `usb_peer_mac`”这一状态本身标为待确认 open-item（上次记录来自该 manifest 文本，未经本卡核实）。
  - 建议新表述：
    > `boot/adt/adt.py generate --usb-mac-from-lock` injects 6-byte binary `/chosen/raphael-usb-mac` and `/chosen/raphael-usb-peer-mac` from `[private_note].usb_mac` (fallback `wifi_mac`) and mandatory `[private_note].usb_peer_mac` (lock loading fails if `usb_peer_mac` is absent; host interface MAC configuration does not substitute for the lock key). `boot/integrate.py` only reuses the pre-generated ADT, so the USB-MAC-enabled ADT must be generated before integrate. Device `peer_mac` must equal the host USB ECM interface MAC (or host NIC promiscuous mode). Private lock contents are never committed.

- **C. `limits` 第 3 条（`manifest.toml:26`）“optional injected hook” 需点明 XNU 默认路径写死为 NULL 的供电假设**：
  - 代码证据：`ops.phy_power = NULL`（`drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:292`），`glue_phy_power` 在 NULL 时返回 0 静默跳过（`drivers/soc/sm8150/usb/src/sm8150_usb_glue.c:284-293`）。
  - 建议新表述：
    > HS PHY regulator rails (vdda-pll/vdda33/vdda18) have no board mapping; on the XNU path `ops.phy_power` is hardcoded NULL and `glue_phy_power` treats NULL as a no-op success, so PHY rails are assumed already powered by the bootloader. On-device PHY supply state is unverified pending M1 USB enumeration evidence.

- **D. `limits` 第 4 条（`manifest.toml:27`）基本准确，但建议补明“polled 泵在 `bsd_init` 后启动且依赖 `clock-rpmh` 已初始化”**：
  - 建议补充新表述（并入该条末尾）：
    > `sm8150_usb_xfer_poll` reads `GEVNTCOUNT(0)` in a 1 ms timeout-driven `xnu_usb_thread` created only after `raphael_kernel_usb_start` succeeds in `bsd_init`, so USB/UDP TX needs neither GIC SPI 133 nor `gPicBase`; however USB clock votes require `clock-rpmh` to have been initialized earlier by `raphael_kernel_bringup`.

- **其余条目核对结论**：
  - 第 5 条（`:28` high-speed USB2 only / `usb_nop_phy` / 无 QMP USB3）：与 `board.toml:694-695` 一致，不过期。
  - 第 6 条（`:29` polling bounds 来源）：与 `include/sm8150_usb_glue.h:15-20,59-73` 引用的 Linux 来源一致，不过期。
  - 第 7 条（`:30` `ue0` ifnet bridge 未做真机 IPv4/DHCP/SSH 验证）：`module.json` 已把 `sm8150_usb_ifnet_xnu.c` 列入正式 sources 且 `core/0004` 路径会 attach `ue0`，host 测试与真机 M2 边界描述仍准确（本卡也未做真机验证），不过期。
  - 第 8 条（`:31` “No on-device USB enumeration/UDP 5140 evidence until T-M1-16”）与第 1 条（`:24`）“no on-device early-log evidence yet”语义重复，建议后续合并为一条，避免主控维护 manifest 时两处状态漂移（本卡不修改）。

---

## 5. 双实现就绪模型与测试说明

测试文件：`tests/test_usb_ecm_udp_readiness_model.py`（纯标准库 `unittest`，离线 <1s）。

1. **8 个阶段节点**（常量与 `STAGES` 顺序）：`phy_gdsc_power_ready` → `core_clock_vote` → `mac_property_valid` → `usb_ctrl_reset_enum` → `host_enum_ecm` → `ecm_link_up` → `log_hook_registered_target_ready` → `udp_frame_sendable`。在依赖偏序 DAG（`BASE_DEPS`）中：`MAC_VALID` 与 `PHY_GDSC` 无相互硬件前置（对应 XNU glue 先读 MAC 后开 GDSC 的真实代码顺序），`CORE_CLOCK` 在 `PHY_GDSC` 后，`CTRL_RESET` 需前三者全部就绪，`LOG_HOOK` 在 `CTRL_RESET` 后（对应 `sm8150_usb_init` 成功后注册 sink，`sm8150_usb_glue.c:619-622`），`UDP_SEND` 同时需 `ECM_LINK`（含 `altsetting_1`）与 `LOG_HOOK`。
2. **实现 A（闭式依赖判定器 `closed_form_evaluate`）**：对输入 `completed`/`failed`/`ctx` 从空集求最小不动点 `Reach`，每个阶段可达要求 `∈ completed`、不在 `failed`、`deps ⊆ Reach` 且通过本阶段局部条件（6 字节 MAC、clock-rpmh 已 init、事件泵阶段满足 `polled_mode or gic_irq_ready` 且无 IRQ 超时阻断、`altsetting_1`）。由此推导 `can_enter` 与整链 `all_ready`、`udp_frame_sendable`。
3. **实现 B（逐步事件回放模拟器 `EventReplaySimulator`）**：维护每阶段状态槽（`idle/waiting/done/failed`）、邻接表驱动的 FIFO 工作表队列、上下文字典与 IRQ 超时锁存；消费 `complete`/`fail`/`ctx`/`irq_timeout`/`irq_clear` 事件。乱序到达的完成证据在依赖未满足时停留在 `waiting`，前置完成后由后继传播触发转入 `done`。测试在数百组合法拓扑序（54 组带中间刷新序列逐步对拍）、乱序流、缺失前置子集（全部单删/双删）、8 个单点失败精确上下游、多失败混合、MAC 异常矩阵、GIC/polled/超时矩阵、altsetting 未开场景下断言两实现 `ModelSnapshot` 完全一致。
4. **源码契约静态核对**：通过 `Path(__file__).resolve().parents[1]` 读取 `boot/adt/adtlib.py`、`boot/adt/adt.py`、`sm8150_usb_xnu.h`、`sm8150_usb_xnu_glue.c`、`sm8150_usb_glue.c`、`sm8150_usb.h`、`core/0004-...patch`、`tools/lib/early_observe.py`，断言 30+ 个真实属性名/函数名/常量/`core/0004` 钩子顺序锚点存在（含 `i_net < i_usb < i_todr` 顺序断言）；锚点被删改会使测试真实失败。
5. **3 个固定输入变异负例**（同时跑闭式与模拟器 `assertNotEqual`）：
   - 变异①（`mac_lenient=True`）：MAC 校验放宽为任意非空字符串；固定输入传 17 字符文本 MAC，基准判不 ready，变异判全链 ready。
   - 变异②（`ignore_irq_gate=True`）：polled 未开启且 GIC 未就绪/IRQ 超时时忽略事件泵约束；基准在枚举阶段阻断，变异判全链 ready。
   - 变异③（`deps` 改写 `LOG_HOOK: ()`、`UDP_SEND: (LOG_HOOK,)`）：把日志 hook 提前到控制器初始化之前；固定输入只给 GDSC/MAC/LOG_HOOK/UDP_SEND 完成证据（控制器与 ECM link 未完成），基准 `udp_frame_sendable=False`、变异 `True`。
6. 测试仅用合成单播 MAC 常量（`02:00:00:00:00:01`、`02:00:00:00:00:02`），不读网络、`/tmp` 或仓库外私有文件。

---

## 6. Open-items（未取证/未真机验证项）

1. **私有 lock 的 `usb_peer_mac` 当前是否已补齐**：未读取 `boards/raphael/device.lock.toml`（隐私红线），`manifest.toml:25` 声称缺失的说法未在本卡复核；打包前由主控/用户在本地用不带回显的方式确认 `load_usb_macs_from_device_lock` 成功即可，不打印 MAC。
2. **PHY 供电 rails（`vdda-pll`/`vdda33`/`vdda18`）在 XNU 启动时刻是否仍有电**：`ops.phy_power=NULL` 无代码保证；若 ABL 在跳转前断电或从未使能，需先取证再决定最小 SPMI 上电模块（本卡不写驱动）。
3. **`clock-rpmh` 在 `bsd_init` 时的持续可用性**：默认依赖 `raphael_kernel_bringup` 一次性 `sm8150_clock_rpmh_init` 后全局 `clock_state.initialized` 保持为真；`raphael_kernel_bringup` 在 `arm_init` 若因后续其它步骤 panic（`core/0001` 非零 panic），内核根本到不了 `bsd_init`，此项随主线窗口自然验证。
4. **真机 USB 枚举、`ue0` IPv4/DHCP/SSH、5140 实际吞吐/丢包与 host 侧 MAC/IP 配置**：全部未做（本卡禁止触机）；host 侧 `192.168.7.1/24` 配置与接口 MAC 匹配步骤需真机窗口在受控单变量流程中人工/脚本预先完成（不由 `tools/device ram-boot` 代做）。
5. **XNU `kprintf`/`panic` 日志是否需桥接进 `raphael_kernel_log`**：当前未桥接，属于架构取舍；若 M1 Gate 要求采集原生 panic 文本，需另行立项并评估 panic 上下文安全性（`glue_log_emit` 在 DMA/busy/ring 路径上非 panic-safe），本卡仅记录事实与提案。
