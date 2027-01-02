# touch-boot — GT9886 上电/复位/doze/配置下发纯状态机（T-M2-21）

纯 C11、freestanding、零 libc、零全局可变状态的 GT9886 触控上电与配置下载状态机。
所有硬件效应（电源/复位 GPIO、延时、I2C 读写）都经 `struct touch_boot_ops`
回调在调用方 `ctx` 指针下注入，因此整个状态机可在主机上用 mock 精确测试，
后续平台任务再把它接到 GENI I2C / GPIO pinctrl 上。

本目录**不是内核模块**：没有 `module.json`，不进 `modules.toml`，不改任何既有
文件；由 `tests/test_touch_boot.py` 驱动其 C 测试与独立 Python 参考模型。

## 覆盖范围与分工

- 本卡：`power_on_and_reset`（上电 + 硬复位）、`touch_boot_doze_disable/enable`
  （显式引用计数）、`touch_boot_validate_cfg`（784B normandy 校验）、
  `touch_boot_send_raw` / `touch_boot_send_config`（large/small 阈值分派 +
  254B 分块下载 + doze 包裹恢复）。
- `touch-core`（T-M2-07，既有）：784B 配置与 cfg-bin 容器的**字节级解析校验**
  与版本块解析。本卡的 `touch_boot_validate_cfg` 是下载路径上的同一 784B
  规则的独立实现（与 `touch_core_validate_config` 注释同源）；配合方式：
  调用方先用 `touch-core` 解析 cfg-bin 取出 cfg 载荷，再用本卡下发。
- 不在本卡：GENI I2C MMIO、GPIO pinctrl、中断、冷启动重试（真机验证留
  T-M2-16，且须 M1 Gate 前置）。

## 协议事实来源（独立重写，未复制厂商源码）

pinned raphael-dts（`pins/linux-reference.toml` →
`commit 59220a048d04516e7fe1dfc094507930166a1e60`，
`drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/`）：

- `goodix_ts_i2c.c:34-39` `I2C_MAX_TRANSFER_SIZE 256`、`TS_ADDR_LENGTH 2`、
  重试上界 30 / 10；
- `goodix_ts_i2c.c:444-495` `goodix_i2c_write_trans`：一次寄存器写按
  `max_transfer - 2 = 254` 字节分块，**每次 I2C 写事务线上前 2 字节是
  大端寄存器地址**（`frame[0]=reg>>8, frame[1]=reg&0xFF`）后接数据块，
  下一块起始 `reg += chunk`；
- `goodix_ts_i2c.c:46-47,79-81,518-575` doze：`0x30F0` 写 `0xAA`（关请求）/
  `0xCC`（开），`0x3100` 读 `0xBB`（关闭完成）；轮询上界 10、间隔 10 ms、
  首次写后 1 ms 静置；
- `goodix_ts_i2c.c:62-65,82,696-726` 命令帧：写向 command 寄存器的
  3 字节 `{cmd, 0x00, (uint8_t)(0-cmd)}`，三字节和 mod 256 == 0
  （`0x80`→`0x80`、`0x81`→`0x7F`、`0x83`→`0x7D`），线上单事务 5 字节；
- `goodix_ts_i2c.c:856-887` `goodix_wait_cfg_cmd_ready`：≤30 轮读 3 字节
  command，`buf[0]==0x82` 成功；异常值（既非 `0x82` 也非刚发的 `0x80`）
  重发一次 `0x80` 命令帧；每轮未命中末尾延时 10 ms；
- `goodix_ts_i2c.c:890-934` small 路径：等 command `0xFF`（≤10）→ 写配置 →
  发 `0x81` → **结束（不发 `0x83`）**；
- `goodix_ts_i2c.c:937-1014` large 路径：等 command `0xFF`（≤10）→ 发
  `0x80` → 等 `0x82`（≤30，异常值重发）→ 写配置 → 发 `0x83` → 再等
  `0xFF`（≤10）；
- `goodix_ts_i2c.c:1045-1095,1104-1156` 784B normandy 校验（头 4 字节和
  mod 256 == 0、`cfg[0]!=0`、`cfg[2]` 个 bag、每 bag `cfg[pos+1]+3` 字节、
  bag 内和 mod 256 == 0、恰好覆盖 784 字节）与 `goodix_send_config`
  （先 doze disable；`length > 32` 走 large 否则 small；结束恢复 doze
  enable，下发错误优先于 enable 错误）；
- `goodix_ts_core.c:1175-1186` `goodix_ts_power_on`：幂等，`vdd` 高 →
  `avdd` 高。

板级数值（`i2c_addr7=93/0x5D`、`i2c_max_transfer=256`、
`power_on_delay_us=300000`、`reset_assert_us=2000`、`reset_release_ms=100`、
`reset_assert_level=0`、`reset_release_level=1`、`vdd_gpio=98`、
`avdd_gpio=100`、`reset_gpio=54`）一律由调用方从
`boards/raphael/board.toml [touch]` 传入 `struct touch_boot_board`，
C 代码不把它们硬编码为唯一真相；`cfg_addr`/`command_addr` 由调用方从
`touch-core` 的 cfg 包 reg_info 传入（如 `0x8047`/`0x8046` 一类值），
不硬编码。

## 与厂商代码的明确差异（有意为之，均已测试锁定）

1. **无隐式总线重试**：厂商在 I2C 传输失败时有 `GOODIX_BUS_RETRY_TIMES`
   隐式重试；本卡按 AGENTS 规则 1 禁止无依据隐式重试——任何回调返回非 0
   立即中止返回该错误，绝不重发总线传输。只保留厂商协议**明确规定**的
   状态级重发：`wait_cfg_cmd_ready` 异常 `cmd_flag` 重发 `0x80`、doze
   轮询中状态既非 `0xAA` 也非 `0xBB` 时重发 `0xAA`；所有轮询上界
   （10 / 30）严格有界。
2. **doze 包裹粒度**：厂商 NORMANDY 的 `goodix_i2c_read/write`
   （`goodix_ts_i2c.c:590-608`）在每次单寄存器访问外层自动包
   doze disable/enable；本卡只在配置下发入口/出口显式做一次
   disable/enable（`goodix_send_config` 同款语义），无递归副作用、时序
   显式可控。
3. **doze enable 单次写**：厂商对 `0xCC` 写失败重试最多 10 次；本卡单次
   写，失败即报错（同规则 1）。

## doze 引用计数语义（`state.disable_refs`）

厂商的 `doze_mode_set_count` 语义在本卡被明确定义为
`disable_refs`（禁用 doze 的嵌套计数），初值 0：

| 调用 | `disable_refs` 进入值 | 硬件动作 | 退出值 | 结果 |
| --- | --- | --- | --- | --- |
| disable | 0 | `0x30F0=0xAA` → 1 ms → ≤10 轮读 `0x3100`，`0xBB` 成功（期间非 `0xAA`/`0xBB` 重发 `0xAA`，每轮末 10 ms） | 1（仅成功后） | OK / 失败传播，refs 保持 0 |
| disable | >0 | 无 | +1 | OK |
| enable | 0 | 无 | 不变 | `TOUCH_BOOT_ERR_DOZE_UNBALANCED` |
| enable | 1 | `0x30F0=0xCC` 单次写 | 0（仅成功后） | OK / 失败传播，refs 保持 1 |
| enable | >1 | 无 | −1 | OK |

关键不变量：**硬件操作失败绝不更新 `disable_refs`**（失败路径保持原计数，
重试会完整重走硬件序列）；上电后 `powered=0`、`disable_refs=0`
（doze 默认开启）。每条路径在 `tests/test_touch_boot.c` 中逐条断言。

## 发送接口

- `touch_boot_send_config(ops, ctx, board, regs, st, cfg, cfg_len)`：
  先 `touch_boot_validate_cfg`（失败零回调调用），再 `send_raw`。784B
  normandy 配置下载入口。
- `touch_boot_send_raw(ops, ctx, board, regs, st, cfg, cfg_len)`：跳过
  784B 校验，任意长度（>0）预验证配置的下载入口；`cfg_len > 32` 走
  large（`0x80`/`0x82` 握手/`0x83`），否则 small（`0x81` 结束）。测试用
  它直接覆盖 small/阈值分支（`send_config` 固定 784B 永远走 large）。
- 错误合并：doze disable 失败 → 立即返回，不下载也不 enable；下载失败 →
  仍尝试 doze enable 恢复，返回**下载错误**（下载错误吞掉 enable 错误）；
  下载成功但 enable 失败 → 返回 enable 错误。
- 地址预检：`(uint32_t)cfg_addr + cfg_len > 0x10000` 时在写任何配置字节前
  返回 `TOUCH_BOOT_ERR_ADDR_RANGE`（不写半个块）。

## 构建与验证

```sh
cc -std=c11 -O2 -fno-builtin -ffreestanding -Wall -Wextra -Werror \
   -Wsign-conversion -Iinclude -c src/touch_boot.c -o touch_boot.o
cc -std=c11 -O2 -fno-builtin -Wall -Wextra -Werror -Wsign-conversion \
   -Iinclude src/touch_boot.c tests/test_touch_boot.c -o test_touch_boot
./test_touch_boot            # 全部场景断言，输出 PASS
./test_touch_boot --dump <cfg-hex> [read-script-hex]   # 事件流（供 Python 参考模型比对）
python3 tests/test_touch_boot.py   # 仓库根目录执行
```

- `src/touch_boot.c` 零系统头 include、手写清零/拷贝循环，
  `-fno-builtin -ffreestanding` 目标 `nm -u` 未定义符号必须为 0。
- `tests/test_touch_boot.py`（Python 标准库）：编译并运行 C 测试；独立
  Python 参考模型（不读 C 源码）对 50 组随机合法 784B 配置 + 若干脚本化
  边界场景逐字节比对 `--dump` 事件流；`board.toml [touch]` 事实核对；
  UBSan 严格构建；ASan 在本机 shadow 无法映射时以最小探针说明原因后跳过
  本地运行（CI runner 上真实执行）；≥4 个 C 源码变异负例（大端写反、
  分块不扣地址头、跳过 `0x82` 握手、命令补码清零、轮询上界放宽），每个
  变异可编译且必须让测试运行时以 `FAIL:` 非零退出。
