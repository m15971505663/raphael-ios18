# 子系统状态

> 更新时间：2026-12-28
> 状态：`todo` 未开始 · `porting` 开发中 · `done` 已通过 RAM/持久验证 · `blocked` 有明确阻塞
> 详细职责与依赖见 `docs/ARCHITECTURE.md` 第 5 节。M1 子系统 manifest 已落地（`kernel/subsystems/{core-kernel,platform,cpu,storage,usb}/manifest.toml`，由 `tools/check` 校验）；尚无通过内核/真机验证的 M1 子系统。
> 任务看板、依赖与任务卡见 [`docs/TASKS.md`](TASKS.md)。

| 子系统 | 状态 | 关键模块/职责 | 依赖 | 已归档证据 | 下一步 |
| --- | --- | --- | --- | --- | --- |
| `core-kernel` | porting | XNU 11215 通用适配、外部模块链接 hook、日志/trace、驱动模块框架（`module.json` v1 / `tools/build drivers` / 通用 kernel CI manifest） | — | CI run 52243104410：vanilla XNU `kernel.macho` + hello marker（commit `27d8dc5`）；CI run `52252872999`：通用模块框架 CI 成功，`kernel.macho` sha256 `ded2bcff…` 含 hello marker（T-M1-02，验收 commit `9da98ec`） | M1：保持 RELEASE CI 绿灯，补 DEVELOPMENT 工具链方案；后续模块按 `module.json` 接入 |
| `platform` | porting | SM8150 时钟/RPMh/SPMI/TLMM、PON/按键/RTC/电量计/充电、重启/关机语义；可移植策略模块 `protocol/power-policy`（restart/PON/halt 纯逻辑） | core-kernel | 主机测试：`drivers/protocol/power-policy` `power_policy_host` 与 `tests/test_power_policy.py` 通过（T-M1-03，验收 commit `3e4849b`；来源 `pins/linux-reference.toml` `pm8941-pwrkey.c:116-128`）；尚无内核/真机证据 | M1：T-M1-10/11 最小 SPMI/PMIC/PON/RTC（复用 `power-policy`，补齐 PON reset type/spare reason/PS_HOLD 寄存器取证）与时钟/RPMh |
| `cpu` | todo | 8 核 PSCI、cpufreq/DVFS、拓扑 | platform | — | M1：T-M1-12 8 核 PSCI bring-up |
| `storage` | todo | UFS、HFS+ root、flush/durability | platform | — | M1：T-M1-13 UFS + HFS+ 只读根卷挂载 |
| `usb` | todo | DWC3 device、CDC-ECM、日志/SSH/控制 | platform | — | M1：T-M1-14 DWC3/CDC-ECM + 内核日志/SSH |
| `display` | todo | AMOLED DSI/MDP、时序/亮度、scanout/缩放 | platform | — | M2：点亮面板与扫描输出 |
| `touch` | todo | GT9886 I2C/HID、坐标、按键 | platform | — | M2：触控与按键 |
| `gpu` | todo | Adreno 640 GMU/HFI/zap/CP、SMMU、GPU ABI + 自研 TurnipMetal 式用户态（driver/backend/compiler，ADR-0004） | platform, display | — | M3：GPU 驱动 + 自研用户态逐层点亮 |
| `wifi` | todo | WCN3990 SNOC/QMI + mainline cfg80211/mac80211 + wpa_supplicant（受控 LinuxKPI/兼容层，ADR-0005）、wifi-core、Apple80211 桥 | platform, usb | — | M3：2.4G 扫描/关联/DHCP；后续 5G/WPA3 |
| `bluetooth` | todo | WCN3990 UART H4BC、hci-core、BTServer 配置 | platform | — | M3：开关/扫描稳定 |
| `audio` | todo | ADSP/音频 DSP、扬声器/麦克风/路由、HAL | platform | — | M4：音频通路 |
| `camera` | todo | CSID/ISP、前后摄/升降、用户态插件 | platform, gpu | — | M4：相机预览/切换 |
| `cellular` | todo | MPSS、IPA/GSI2、QMI、CommCenter 适配 | platform, usb | — | M4：数据上网 |
| `sensors` | todo | 手电、振动、按键、光感、霍尔 | platform | — | M4：基础传感器 |

> 当前为手工初始表；M1 阶段已建立 `kernel/subsystems/{core-kernel,platform,cpu,storage,usb}/manifest.toml`、`boards/profiles/*.toml`、`boards/raphael/modules.toml`（T-M1-01）与驱动模块契约/主机测试/CI 框架（T-M1-02：`drivers/README.md`、`kernel/module_contract.py`、`tools/build drivers`、`kernel/ci_modules.py`、通用 `kernel/manifest.py`），由 `tools/check` 校验 schema/依赖/模块引用/boot-arg/module.json；各子系统证据落地后由 `tools/evidence` 生成/校验，避免手工漂移。
>
> 设备只读观测入口 `tools/device`（T-M1-04，验收 commit `43951a3`）已落地：`state`/`preflight`/`logs`/`ssh` 严格只读，`fastboot getvar all` 重定向绝对 0600 文件不接管道，UDP 5140 日志写绝对路径，SSH 目标/身份仅由 CLI/环境/本机 config 提供且 USB 优先 Wi-Fi 回退，命令有超时与恢复提示；`ram-boot`/`flash-boot`/`erase`/`overlay`/`reboot`/`shot` 未实现并明确非零拒绝。`usb` 等 M1 子系统驱动仍未实现，真机日志/SSH 验证归 T-M1-14/T-M1-16。
>
> 自研引导链共享契约与 `boot/menu` 选择器（T-M1-05，验收 commit `71cd8ef`）已落地：`boot/common/include/raphael_boot_contract.h` 定义 freestanding C11 交接 ABI（一次性启动请求、profile、内存图/ADT/bootargs 配置、错误码、版本/对齐编译期断言）；`boot/menu/` 实现配置校验与 profile 选择（一次性请求 > 默认 profile > 配置的 recovery/回退顺序；未知/坏版本/重复/空配置明确失败，不静默 fallback），配置由 `boot/menu/config.py` 从 `boards/profiles/` + `boot/menu/menu.toml` 生成，不复制板级常量；主机测试 `boot/menu/run_tests.sh` / `tests/test_boot_menu.py`（13 项）通过。`boot/stage0` 最小入口（T-M1-06，验收 commit `8a9b3a5`）已实现 freestanding payload 严格边界/一次性请求转发/交接 context 构造与 aarch64-none-elf 交叉编译（`boot/stage0/build.sh`，产物仅 gitignored `artifacts/boot-stage0/`），主机测试 `boot/stage0/run_tests.sh` / `tests/test_boot_stage0.py`（9 项）覆盖请求优先级、坏载荷/越界/重叠拒绝、交接字段/版本、失败不跳转与 mutation；`boot/uefi` 最小环境（T-M1-07，验收 commit `aefddae`）已实现 freestanding 内存图构建/查询（页对齐/溢出/重叠/合并）、设备路径解析/handle 数据库、只读块设备抽象与后端错误传播、FAT16/FAT32 只读目录/LFN/链/文件加载（坏镜像/FAT12/截断/环链/容量拒绝）、回调 console/input/timer/runtime，合成 FAT fixture 的 C host 测试 `boot/uefi/run_tests.sh` / `tests/test_boot_uefi.py`（7 项）与 aarch64-none-elf 交叉编译 `boot/uefi/build.sh`（仅 gitignored `artifacts/boot-uefi/`）通过，硬件 UFS/定时器/按键/控制台后端与显示面板驱动未在 T-M1-07 实现；`boot/darwin` 最小交接（T-M1-08，验收 commit `410e91b`）已实现 freestanding 确定性 bootargs 组装（profile 顺序/规范引号与反斜杠转义/重复与非法字符拒绝/空 profile/容量长度检查，消费 `boot/menu` 选择结果，不发明诊断开关）、内存图/保留区校验与重叠拒绝、ADT 基址/大小/对齐/区域包含校验与传递、`raphael_boot_handoff_t` 构造、XNU 入口校验与 aarch64 asm 跳转封装，`boot/darwin/config.py` 从 `boards/profiles/` + 子系统 `[[boot_args]]` 生成确定性 `raphael_boot_config_t` 头，C host 测试 `boot/darwin/run_tests.sh` / `tests/test_boot_darwin.py`（11 项，含 mutation 与生成器负例）与 aarch64-none-elf 交叉编译 `boot/darwin/build.sh`（仅 gitignored `artifacts/boot-darwin/`，无未定义符号）通过；XNU 内核补丁/Apple `boot_args` 桥接与真机行为留待 T-M1-09/T-M1-16；`boot/` 尚无真机证据。`tools/build boot` 引导链集成打包（T-M1-09，验收 commit `7d28f36`）已落地：`boot/integrate.py` 校验 ADT/profile/子系统 bootargs/启用模块/尺寸/敏感路径后，把 kernel（kernel 段）、生成 ADT（dtb 段）与确定性引导组件 tar（stage0/UEFI/DarwinLoader/menu+darwin 配置，ramdisk 段）经 `boot/pack` 打成 boot v2 镜像并输出 `boot-manifest.json`（commit/profile/board/kernel/ADT/组件/模块/镜像哈希与构建环境/时间策略）；主机测试 `tests/test_boot_integrate.py`（8 项合成 fixture，双构建字节一致）通过，`./tools/check` 212 项全绿；本机私有 ADT/kernel artifact smoke 产物仅在 gitignored `artifacts/boot/daily/`（image sha256 `652aa1d6…`、manifest sha256 `24e494f1…`，证据 `调试记录/2026-12-28-boot-integrate-smoke/`）；load addresses/AVB/真机 RAM 启动与 boot_args 内核桥接仍留待 T-M1-16/后续内核集成。
