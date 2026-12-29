# 驱动模块（drivers/）

`drivers/` 存放可独立编译、主机可测、通过稳定链接 hook 链入 XNU 的外部驱动模块。`common/hello` 是 M0 链接验证模块，`protocol/display-panel` 是 `display` 子系统可移植 DSI DCS 命令/序列、面板时序/亮度与 MDP scanout 校验核心（T-M2-06），`protocol/touch-core` 是 `touch` 子系统 GT9886（`goodix,gt9889`）cfg-bin/784 B 配置/版本块/事件帧/坐标变换/按键映射可移植核心（T-M2-07），`protocol/power-policy` 是 M1 可移植策略模块，`soc/sm8150/platform` 是 `platform` 子系统最小 SPMI/PMIC/PON/RTC 驱动（T-M1-10）及 SPMI PMIC arbiter v5/trigger 真机后端（T-M1-24），`soc/sm8150/charger-fg` 是 `platform` 子系统 PM8150B SMB5 充电状态/ICL 最小输入策略与 FG gen4 电量计读取/单位换算/状态校验可移植核心（T-M2-08），`soc/sm8150/clock-rpmh` 是 UFS/USB/CPU bring-up 最小 GCC 时钟 + RPMh 资源投票模块（T-M1-11）及 GCC MMIO/RPMh RSC/TCS/cmd-db 真机后端（T-M1-24），`soc/sm8150/cpu` 是 PSCI 8 核启动与拓扑最小模块（T-M1-12）、SMC conduit/触发绑定真机后端（T-M1-24）及 `qcom,cpufreq-hw` OSM 硬件 DVFS 可移植核心（T-M2-09：DT OPP 校验/选频、LUT 解码/读取、域映射与 perf-state 读写），`soc/sm8150/ufs` 是 UFS 几何/只读块路径与 HFS+ 只读根卷挂载契约最小模块（T-M1-13），`soc/sm8150/usb` 是 DWC3 device/CDC-ECM/UDP 5140 日志最小模块（T-M1-14）、HS PHY/DWC3 事件/TRB/EP0/ECM 真机胶水与 XNU 日志 sink（T-M1-26）及 USB ECM `ue0` BSD ifnet 桥（T-M2-17，可移植队列/状态机 + XNU ifnet/dlil/mbuf 胶水），`common/kernel-log` 是内核日志 ring/sink 接口（T-M1-24，供 T-M1-26 接入），`board/raphael/bringup` 是 XNU boot_args 消费与 clock→platform→CPU 最小 bring-up 胶水（T-M1-24）；十二者由 `boards/raphael/modules.toml` 在所有 profile 启用并进入内核 CI 链接，后续模块按任务卡逐项加入，不在此处手写硬件常量。

## 目录与边界

```
drivers/
├── common/      公共基础设施与最小链接验证模块（如 hello）
├── protocol/    可移植协议/策略库（纯逻辑、主机可测，C/C++）
├── soc/sm8150/  SM8150 SoC 公共驱动
└── board/raphael/ raphael 板级驱动
```

- 每个模块一个目录，至少包含 `module.json`、声明源码、`README.md`；有主机可测逻辑时带 `tests/`。
- 模块间只通过公开头文件（`exports`）或 `drivers/common/` 共享辅助交互；不得直接写其他模块负责的寄存器，不复制板级常量（硬件事实以 `boards/raphael/board.toml` 为准）。
- 可移植逻辑（协议编解码、状态机、策略）放 `drivers/protocol/` 或模块的纯逻辑源文件，主机编译测试；内核胶水只做 MMIO/IOKit/ABI 翻译。
- 命名：SM8150 公共模块用 `Sm8150*`/`sm8150_*`，raphael 板级模块用 `Raphael*`/`raphael_*`；协议/纯逻辑用功能名（如 `power_policy`）；Apple 按名查找的接口保持 Apple 名。
- 不引入 Kconfig、旧仓脚本、预编译二进制或来源不明对象；导入上游代码需记录来源/许可/`Origin`。

## `module.json` v1 契约

所有模块必须声明的字段（未知字段会被 `tools/check` 拒绝）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `schema_version` | int | 固定为 `1` |
| `name` | string | 全仓唯一模块名，`[a-z][a-z0-9_]*` |
| `subsystem` | string | 必须对应 `kernel/subsystems/<subsystem>/manifest.toml` 存在 |
| `description` | string | 非空说明 |
| `sources` | string[] | 模块内核源码相对路径（非空，`.c/.cc/.cpp/.cxx`） |
| `include_dirs` | string[] | 模块内头文件搜索目录（可为空，必须存在） |
| `depends` | string[] | 依赖模块路径（相对 `drivers/`，如 `"protocol/power-policy"`），必须存在且无环 |
| `exports` | string[] | 公开导出头相对路径（`.h/.hpp`，必须存在；可为空） |
| `tests` | object[] | 主机测试目标列表（可为空） |
| `link_check` | object | `{"symbol": "...", "marker": "..."}`，用于链接后核验 |

- 所有相对路径都相对模块目录；禁止绝对路径、`..`/`.` 路径穿越、反斜杠和通过符号链接逃出模块目录；源码/导出头/测试源必须实际存在。
- 依赖模块必须在同一 profile 的 `boards/raphael/modules.toml` 中一并启用；依赖图必须无环。
- 源文件/测试文件 `#include` 其他模块的导出头时，该模块必须列在直接 `depends` 中且头文件属于其 `exports`，否则 `tools/check` 失败。
- `link_check.symbol` 必须是合法 C 标识符且出现在模块源码中；`link_check.marker` 必须出现在模块源码中。macOS CI 编译对象后校验 symbol 存在，链接内核后校验 marker 出现在 `kernel.macho` 中，并把结果写入 `kernel-manifest.json`。
- 主机测试目标：`{"name": "唯一测试名", "sources": ["tests/test_x.c", ...]}`。`sources` 是该测试可执行文件的完整模块内翻译单元列表（包含被测模块源文件），按文件后缀分别用 C/C++ 编译器编译；模块自身 `include_dirs`、直接依赖的导出头目录会作为 `-I` 传入，`tools/build drivers` 还会自动编译并链接直接/传递依赖模块声明的内核 `sources`（不含依赖的测试目标），以便主机测试覆盖跨模块调用（如 `soc/sm8150/platform` 复用 `protocol/power-policy`）。

最小示例（`drivers/common/hello/module.json`）：

```json
{
  "schema_version": 1,
  "name": "hello",
  "subsystem": "core-kernel",
  "description": "Minimal external XNU link-check module.",
  "sources": ["hello.c"],
  "include_dirs": [],
  "depends": [],
  "exports": [],
  "tests": [
    {"name": "hello_host", "sources": ["tests/test_hello.c", "hello.c"]}
  ],
  "link_check": {
    "symbol": "raphael_hello_probe",
    "marker": "raphael-ios18-hello-module"
  }
}
```

## 构建与主机测试

- `./tools/check`：校验全部 `drivers/**/module.json`（名称唯一、subsystem manifest 存在、路径/文件、依赖图、跨模块 include、测试目标、link_check 声明）并运行 Python 主机测试。
- `./tools/build drivers [--root DIR] [--output DIR]`：发现全部模块，校验契约，按 `tests` 声明编译并运行 C/C++ 主机测试。编译器默认依次取 `clang`/`gcc`/`cc`（C++：`clang++`/`g++`/`c++`），可用环境变量 `CC`/`CXX` 覆盖。固定 flags：
  - C：`-std=c11 -Wall -Wextra -Werror -O2`
  - C++：`-std=c++17 -Wall -Wextra -Werror -O2`
  - 每个测试的中间对象与可执行文件输出到 `artifacts/drivers/`（gitignored；默认不用 `--output` 时），任何编译警告/错误或测试非零退出都使命令返回非零。
- macOS CI `.github/workflows/kernel.yml`：从 `boards/raphael/modules.toml` 读取全部启用的模块，按 `module.json` 通用构建对象（`kernel/ci_modules.py`，arm64e `-mkernel`），通过 `EXTERNAL_MODULE_OBJECTS` 链接进 XNU，生成并校验通用 `kernel-manifest.json`（模块列表、源码/模块/对象 sha256、`link_check` marker 结果）。`kernel/manifest.py validate` 会对照仓库 `modules.toml`/`module.json`/源码复核模块集合与哈希。
