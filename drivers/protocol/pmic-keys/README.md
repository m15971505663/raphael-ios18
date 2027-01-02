# pmic-keys — PMIC 按键去抖与事件纯主机核心（T-M2-22）

纯 C11、freestanding、零 MMIO/零 SPMI/零 libc 的 PMIC 按键去抖与事件状态机：
PM8150 PON 的 KPDPWR（电源）与 RESIN（音量下）按键，以及 PM8150 GPIO6 音量上
按键。硬件寄存器读取/写入、GPIO 电气电平、IRQ/GPIO 通知与 HID/IOHIDSystem
事件投递留给后续内核胶水；本模块只消费已掩码的 PON 状态位或原始 GPIO 电平，
把去抖后的按下/释放事件放入调用方持有的固定容量队列。

本目录**不是内核模块**：没有 `module.json`，不进 `modules.toml`，不改任何既有
文件；由 `tests/test_pmic_keys.py` 驱动其 C 自测、`--harness` 行协议与独立
Python 参考模型对拍。

## 来源与硬件事实（独立重写，未复制参考驱动源码）

本仓 `boards/raphael/board.toml:661-678` `[keys]` 是运行时板级事实来源
（C 代码不硬编码 GPIO6/键码）：

- `power_source = "pm8150_pon_kpdpwr"`、`power_code = "KEY_POWER"`；
- `volume_up_source = "pm8150_gpio6"`、`volume_up_active_low = true`、
  `volume_up_debounce_ms = 15`（15 ms = `15000` µs）、
  `volume_up_code = "KEY_VOLUMEUP"`；
- `volume_down_source = "pm8150_pon_resin"`、`volume_down_code = "KEY_VOLUMEDOWN"`。

pinned Linux mainline v6.12（`pins/linux-reference.toml` `[mainline]`，
commit `adc218676eef25575469234709c2d87185ca223a`）：

- `drivers/input/misc/pm8941-pwrkey.c:33-36`：`PON_RT_STS = 0x10`、
  `PON_KPDPWR_N_SET = BIT(0)`（`PMIC_KEYS_PON_KPDPWR_N_SET = 0x1`）、
  `PON_RESIN_N_SET = BIT(1)`（`PMIC_KEYS_PON_RESIN_N_SET = 0x2`）；状态位为 1
  表示按下（`pm8941-pwrkey.c:167` 的 `sts &= status_bit` 非零即按下）。
- `pm8941-pwrkey.c:419-437`：`pwrkey_data.status_bit = PON_KPDPWR_N_SET`、
  `resin_data.status_bit = PON_RESIN_N_SET`（逻辑槽位
  `PMIC_KEYS_KEY_POWER = 0` 对应 `"pm8941_pwrkey"`/KPDPWR，
  `PMIC_KEYS_KEY_VOLDOWN = 1` 对应 `"pm8941_resin"`/RESIN；
  `PMIC_KEYS_KEY_VOLUP = 2` 对应 pm8150_gpio6 音量上键）。
- `pm8941-pwrkey.c:148-187` `pm8941_pwrkey_irq` 软件去抖精确语义：
  - `:154-160` 若去抖时间非 0 且 `now_us < sw_debounce_end_time_us`，直接忽略
    本次事件：不更新 `last_status`、不发事件、**不刷新**截止时间；
  - `:169-171` 只有释放（`!pressed`）才刷新
    `sw_debounce_end_time_us = now_us + sw_debounce_time_us`；
  - `:177-180` 若 `!last_status && !pressed`（从未见过按下却收到释放），先补
    发一次按下事件，再发释放事件；
  - `:181-184` 更新 `last_status = pressed` 并发出当前状态事件（按下 1 / 释放 0）。
- `pm8941-pwrkey.c:189-220` `pm8941_pwrkey_sw_debounce_init`：GEN2
  （`subtype >= PON_SUBTYPE_GEN2_PRIMARY (0x04)`，`:28,208`）用 `mask = 0xf`，
  否则 GEN1 `mask = 0x7`（`:211`）；换算
  `sw_debounce_time_us = (2 * 1000000ULL) / (1ULL << (mask - (val & mask)))`
  （`:213-214`），精确无符号整数除法（如 GEN2 `val=0` 时
  `2000000 / 32768 = 61` µs）。本模块以纯函数
  `pmic_keys_hw_debounce_us(dbc_reg_val, is_gen2)` 提供，`val & mask` 恒不
  超过 `mask`，移位范围合法（GEN2 0..15 / GEN1 0..7）。
- `pm8941-pwrkey.c:245-260`：DT 缺省去抖 `15625` µs（`:255-256`），合法范围
  `1..2000000` µs（`:257-259`）。
- `arch/arm64/boot/dts/qcom/pm8150.dtsi:50,55-58,65-68`：`pon` compatible
  `"qcom,pm8998-pon"`，`pon_pwrkey`/`pon_resin` compatible
  `"qcom,pm8941-pwrkey"`/`"qcom,pm8941-resin"`，`debounce = <15625>`。
- `drivers/power/reset/qcom-pon.c:15,17-18,20,37-41,72-75,88-94`：重启原因
  spare `PON_SOFT_RB_SPARE = 0x8f`、`GEN1_REASON_SHIFT = 2`、
  `GEN2_REASON_SHIFT = 1`、`NO_REASON_SHIFT = 0`；字段掩码
  `GENMASK(7, reason_shift)`；`"qcom,pm8998-pon"`（本机 pm8150 PON）对应
  GEN2，即 `reason_shift = 1`。

pinned raphael-dts（`pins/linux-reference.toml` `[raphael-dts]`，commit
`59220a048d04516e7fe1dfc094507930166a1e60`）：

- `arch/arm64/boot/dts/qcom/xiaomi/overlay/common/xiaomi-sm8150-common.dtsi:67-80`：
  `vol_up` `gpios = <&pm8150_gpios 6 GPIO_ACTIVE_LOW>`、
  `linux,code = <KEY_VOLUMEUP>`、`debounce-interval = <15>`（15 ms = `15000` µs，
  与 `board.toml [keys].volume_up_debounce_ms` 一致）。

在册参考项目检索结论：`hackios-raphael/kernel/bsd/dev/hakios.buttons.c:14-28`
给出可借鉴的硬件无关策略——power/volume down 取 PON 实时状态位、volume up 取
PMIC GPIO，且「在第一次见到释放之前已经处于按下状态的键不可信」（避免恒低或
配置不符的 GPIO 被当成整个会话一直按住）。本模块只实现这些策略与状态机，
**不复制**该文件；它是 POCO X5 Pro（redwood，PMK8350/PM7325，第 3 行自述）驱动，
其 `PON_GEN3_KPDPWR_N_SET`（BIT7）、PMIC 地址与 GPIO 编号均与本机不同，本机
一律以 pm8150 Gen2 PON（BIT(0)/BIT(1)）与 `board.toml` 为准。

## API 契约

- 常量：`PMIC_KEYS_NUM_KEYS = 3`；`PMIC_KEYS_EVENT_QUEUE_CAP = 16`（软件固定
  缓冲上限，非硬件魔数）；`PMIC_KEYS_PON_KPDPWR_N_SET = 0x1`、
  `PMIC_KEYS_PON_RESIN_N_SET = 0x2`；`PMIC_KEYS_PON_DEFAULT_DEBOUNCE_US = 15625`；
  `PMIC_KEYS_DEBOUNCE_MAX_US = 2000000`。
- 错误码：`PMIC_KEYS_OK = 0`、`PMIC_KEYS_ERR_ARG = -1`（NULL/参数越界）、
  `PMIC_KEYS_ERR_KEY = -2`（键槽位越界）、`PMIC_KEYS_ERR_TIME = -3`
  （`now_us` 回退）、`PMIC_KEYS_ERR_EMPTY = -4`（空队列）、
  `PMIC_KEYS_ERR_FULL = -5`（队列满，同时置 sticky `overflow`）。
- `pmic_keys_init(ctx, cfg)`：校验配置后清零上下文并复制配置，队列为空、
  `overflow = false`、所有键未 primed（`INIT` 状态）。配置校验：
  - PON 两键 `sw_debounce_us` 允许 `0..2000000`（`0` 明确表示完全关闭窗口；
    最大 2000000 来自 `pm8941-pwrkey.c:257-259`）；PON 的 `debounce_us` 与
    `active_low` 字段不使用（PON 状态位高有效，1 = 按下）；
  - VOLUP `debounce_us` 必须 `1..2000000`（`board.toml` 的 15 ms 由调用方换算
    为 `15000` 传入）；`sw_debounce_us` 不使用；
  - 允许任意 `enabled` 子集（含全部禁用）。禁用键收到输入直接返回 OK、不发
    事件、不推进时间、状态保持初始未 primed；
  - 配置非法返回 `PMIC_KEYS_ERR_ARG` 且不修改 `ctx`（校验先于清零）。
- `pmic_keys_input(ctx, key, raw, now_us)`：
  - `POWER`/`VOLDOWN`：`raw` 传 `PON_RT_STS` 或已掩码的状态位，内部按本键
    对应 bit（`KPDPWR_N_SET`/`RESIN_N_SET`）提取，非 0 即按下；
  - `VOLUP`：`raw` 是 GPIO 原始电平（任意非 0 视为高电平），按每键
    `active_low` 换算（`true` 时 `raw == 0` 为按下）。
  - 时间：每个键独立维护上次采样时间，`now_us` 小于该键上次采样时间返回
    `PMIC_KEYS_ERR_TIME`，且**不修改任何状态**（防负时间差绕过候选/去抖窗口）；
    相等允许。单调检查先于 primed/窗口/候选处理，被窗口忽略或候选等待的采样
    也会推进该键 `last_now_us`。
  - PON 初始可信规则：未 primed 时收到释放采样仅置 `primed = true`、
    `last_status = false` 且不发事件；收到按下采样直接忽略（不置 primed、
    不改 `last_status`、不发事件）。primed 后完全按 `pm8941_pwrkey_irq`
    （`:148-187`）语义：窗口内忽略且不刷新截止时间；仅释放刷新
    `sw_debounce_end_time_us = saturating_add(now_us, sw_debounce_us)`（`uint64`
    加法溢出饱和到 `UINT64_MAX`，不会回绕）；`!last_status && !pressed` 时先
    补发按下再发释放；事件时间戳均为本次 `now_us`。
  - VOLUP 轮询去抖：未 primed 时按下采样保持未 primed 并记录
    `stable_pressed = true` 不发事件；释放采样置 `primed = true`、
    `stable_pressed = false`、`candidate_pressed = false`、
    `candidate_since_us = now_us`，不发事件。primed 后：采样等于稳定值则取消
    候选（`candidate_pressed = stable_pressed`）不发事件；采样不同于稳定值且
    不同于候选则开始新候选（记录 `candidate_pressed`/`candidate_since_us`）；
    候选重复采样满足 `now_us - candidate_since_us >= debounce_us` 时提交
    `stable_pressed = candidate_pressed` 并发出**单个** 事件（GPIO 路径不套用
    PON 的释放补按下合成）。GPIO 路径时间差用无符号 64 位减，单调时间下安全。
  - 事件发射：事件写入 `ctx` 内嵌固定容量 16 队列（FIFO）；队列满时返回
    `PMIC_KEYS_ERR_FULL`、置 sticky `overflow = true`、绝不覆盖旧事件，且本次
    状态转移仍然完成，同一调用中较早的事件按顺序保留（如合成按下已入队、
    随后释放满队失败时返回 `ERR_FULL` 且队列保留已入队事件）。
- `pmic_keys_pop_event(ctx, &ev)`：按 FIFO 弹出最旧事件；空队列返回
  `PMIC_KEYS_ERR_EMPTY` 且不修改 `ev`；`overflow` 保持 sticky 直到下一次
  `pmic_keys_init`。事件字段：`key`（0=POWER/1=VOLDOWN/2=VOLUP）、
  `pressed`（0/1）、`now_us`（本次触发时间戳）。
- `pmic_keys_hw_debounce_us(dbc_reg_val, is_gen2)`：按
  `2000000 / (1 << (mask - (val & mask)))` 精确无符号整数除法返回微秒，
  GEN2 `mask = 0xf`、GEN1 `mask = 0x7`。
- `pmic_keys_reboot_mode_encode(reason_shift, magic, cur_byte, &out_byte,
  &field_mask)` / `pmic_keys_reboot_mode_decode(reason_shift, byte, &magic)`：
  纯位域打包/解包，不写寄存器。`reason_shift == 0`（`NO_REASON_SHIFT`）或
  `> 7` 拒绝（`PMIC_KEYS_ERR_ARG`）；字段宽度 `8 - reason_shift`（1..7 位），
  `field_mask = GENMASK(7, reason_shift)`；`magic >= (1u << width)` 拒绝且
  **不静默截断**；编码先清 `cur_byte` 的字段位再或入 `magic << reason_shift`，
  保留非字段位；解码为 `(byte & field_mask) >> reason_shift`。失败时输出参数
  原样保留并返回 `PMIC_KEYS_ERR_ARG`（NULL 指针同样是 `ERR_ARG`）。

## 与 Linux 原驱动及参考项目的差异取舍

1. **不照抄 ioctl/IRQ/SPMI 胶水**：Linux `pm8941-pwrkey.c` 的输入子系统上报、
   `pm_power_off`/重启处理与 `regmap` 读寄存器都留在未来内核胶水；本模块只把
   `pm8941_pwrkey_irq` 的状态/窗口规则重写为可注入 `now_us` 的纯状态机。
2. **primed 初始规则**：本卡要求未 primed 时按下采样忽略、首次释放才 primed
   （来自参考仓机制），不模拟 Linux probe 时的初始读取；因此首次释放不发事件，
   避免上电即按下/恒低 GPIO 被误当成长按。
3. **时间单位严格微秒**：`now_us` 与 `sw_debounce_us`/`debounce_us` 统一 µs，
   `pm8941_pwrkey_sw_debounce_init` 的公式直接返回 µs；并增加 per-key 单调
   校验拒绝回退（Linux 驱动假设时间单调，本卡显式返回 `ERR_TIME` 且不改状态）。
4. **PON 去抖允许 0**：GPIO/Linux 合法范围是 1..2000000 µs，但本卡契约明确
   「`sw_debounce_time_us == 0` 时窗口逻辑完全关闭」，故 PON 配置允许 0。
5. **溢出饱和**：`now_us + sw_debounce_us` 在 `uint64` 上溢出时饱和到
   `UINT64_MAX`（避免回绕导致窗口提前结束），VOLUP 去抖阈值上限 2000000 µs。
6. **事件队列固定容量**：不使用动态分配/回调，改为 16 槽 FIFO + sticky
   `overflow` 与 `ERR_FULL`，不静默丢旧事件。
7. **VOLUP 单事件不合成**：GPIO 轮询确认路径只发一次按下/释放事件，不套用
   PON 的 `!last_status && !pressed` 补按合成（避免轮询重复释放产生伪按键）。
8. **POCO X5 Pro 参考驱动差异**：`hackios-raphael` 的 `hakios.buttons.c` 是
   redwood PM8350/PM7325 Gen3 PON 的 IOKit 驱动（`BIT7` 状态位），不能跨机型
   照抄；本机用 PM8150 Gen2 PON 的 `BIT(0)`/`BIT(1)` 与 PM8150 GPIO6 低有效
   15 ms 去抖，配置全部由调用方从 `board.toml` 传入。

## 构建、测试与未测项

```sh
cc -std=c11 -O2 -ffreestanding -fno-builtin -Wall -Wextra -Werror \
   -Idrivers/protocol/pmic-keys/include \
   -c drivers/protocol/pmic-keys/src/pmic_keys.c -o pmic_keys.o
cc -std=c11 -O2 -Wall -Wextra -Werror \
   -Idrivers/protocol/pmic-keys/include \
   drivers/protocol/pmic-keys/src/pmic_keys.c \
   drivers/protocol/pmic-keys/tests/test_pmic_keys.c -o test_pmic_keys
./test_pmic_keys
python3 -m unittest tests.test_pmic_keys -v
```

- `src/pmic_keys.c` 仅 include `pmic_keys.h`，无 libc/无分配/无全局可变状态/
  无递归，清零为手写字节循环；用上述 freestanding 选项编译后 `nm -u` 未定义
  外部符号必须为 0（Python 测试固化）。
- `tests/test_pmic_keys.c`：自测覆盖初始化校验、PON primed/窗口忽略不刷新/
  仅释放刷新/合成按下/窗口关闭/时间回退/`UINT64_MAX` 饱和、VOLUP 14999 vs
  15000 µs 精确边界/候选确认与取消/active_low 双语/时间回退、队列 FIFO 与
  sticky overflow、硬件去抖样本、重启原因边界与 round-trip；`--harness`
  行协议供 Python 对拍。
- `tests/test_pmic_keys.py`：`tomllib` 读取 `boards/raphael/board.toml`
  `[keys]` 交叉断言并驱动 VOLUP 边界；全部 256 个 `dbc_reg_val` × GEN2/GEN1
  独立公式对拍（GEN2 val 0 = 61 µs）；重启原因全 shift/magic/cur_byte 对拍与
  越界不截断；≥5000 步独立 Python 参考模型随机对拍；≥5 个精确文本替换的 C
  源码变异负例（编译 rc=0、运行 rc!=0 且输出 `FAIL`）；UBSan 实跑，ASan 在
  本机 shadow 无法映射时按仓内既有模式以最小探针说明后 skip（CI runner 实跑）。
- 未测/遗留：纯主机模拟，未在真机 PMIC/SPMI/SPMI arbiter 上读写
  `PON_RT_STS`/`PON_DBC_CTL` 或 GPIO6，也未接 IOKit `IOHIDSystem`/中断时序；
  真机验证留 `T-M2-16`，且依赖 `M1 Gate` 通过。
