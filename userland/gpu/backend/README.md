# userland/gpu/backend — Adreno PM4 command stream core

纯 C11 freestanding 的 Adreno PM4 命令流编码核心（任务卡 `T-M3-03`）：Type-4 /
Type-7 包头编码、结构化解析（`parse_plan`）与 GPU ringbuffer 环形装配。**纯
主机数据结构与逻辑库**，不做寄存器授权、地址校验、opcode 语义、MMIO 或硬件
提交，不覆盖 A6XX 专有 opcode/draw-state 语义。

## 格式来源与实现边界

Type-4/Type-7 包头位域与奇偶校验位公式来自任务卡 `T-M3-03` 主控检索结论
（参考项目 `onepluspad-2pro-macos` 的 `drivers/soc/gpu/Sm8750Gpu/kits/
AdrenoPM4/`，MIT）。该位域格式属于 A 系（Adreno 6xx/7xx）通用 PM4 格式。
本目录代码为面向本仓的**独立重写**（`pm4_` 前缀新实现），未复制参考项目
代码；参考实现仅用于核对公式与两遍扫描/环形装配机制。

- Type-4（寄存器序列包）：18 位寄存器索引 `reg <= 0x3ffff`，`1 <= count <=
  127`，且 `count - 1 <= 0x3ffff - reg`；
  `header = 0x40000000 | count | (odd_bit(count) << 7) | (reg << 8) |
  (odd_bit(reg) << 27)`。
- Type-7（opcode 包）：7 位 opcode `opcode <= 127`，`0 <= count <= 0x3fff`
  （允许 count=0 的空负载包）；
  `header = 0x70000000 | count | (odd_bit(count) << 15) | (opcode << 16) |
  (odd_bit(opcode) << 23)`。
- `odd_bit(field)` 为奇数奇偶位：field 的 popcount 为偶数时取 1、奇数时取
  0，使字段（含校验位）的 1 总数为奇数。
- 解码校验采用**重建比对**：抽取字段后用编码函数重建 header，要求
  `rebuilt == word`，一次性拒绝奇偶位翻转、未用位垃圾与越界字段。

## API 语义

- `pm4_type4_header` / `pm4_type7_header`：失败时不改写 `*out_header`
  （局部计算完成后一次写入）；`out_header == NULL` 返回
  `PM4_INVALID_ARGUMENT`。
- `pm4_parse_plan`：**两遍扫描**。第一遍完整校验全部包头（重建比对）、用
  减法 `payload_words > word_count - at - 1` 防溢出查截断并统计包数；
  全部通过后第二遍才写输出。任何失败：`*out_count = 0` 且输出数组一个
  字节都不写、输入不可变。空输入成功返回 0 包；`words` 与 `out` 内存
  区间相交返回 `PM4_INVALID_ARGUMENT`；包数超过 `capacity` 返回
  `PM4_CAPACITY`。仅识别 type 4/7，其它（含 type-0 NOP 字）返回
  `PM4_INVALID_HEADER`。
- `pm4_store_le32`：小端字节写入辅助，逐字节显式移位写，不对非对齐地址
  强转 `uint32_t*`。

## Ringbuffer 装配语义

`pm4_ring_t` 状态全部在调用方结构体中（`words` 数组由调用方拥有，容量
`ring_words` 必须为 2 的幂，`rptr`/`wptr` 为模下标）。

- **空闲槽位模型（留 1 槽区分满空）**：可用空闲槽位
  `free = (rptr + ring_words - wptr - 1) mod ring_words`。环满（
  `wptr + 1 == rptr`，mod `ring_words`）时 `free == 0`。
- `pm4_ring_append_packet` 追加一段已编码完整 PM4 包（先用
  `pm4_parse_plan` 验证恰好 1 个完整包，尾随多余字或截断都拒绝）：
  - 若 `wptr + pkt_word_count <= ring_words`：从 `wptr` 连续写包，无 NOP；
  - 否则（会跨越 ring 末尾）：**先**在 wrap 区 `[wptr, ring_words)` 填
    `PM4_NOP_WORD`（type-0 零负载 NOP 字 `0x00000000`），**再**从下标 0
    连续写整个包。wrap 区每格都有确定值，读者永不解码脏数据；
  - 所需总槽位（wrap 时含 NOP 数）超过 `free` 时返回 `PM4_CAPACITY`，
    整个 ring 数组与 `wptr`/`rptr` 逐位不变（先判容量后写环）；
  - `pkt_word_count == 0` 或 `> ring_words` 返回 `PM4_INVALID_ARGUMENT`；
  - 成功时 `*written_words` = 实际写入环内的总字数（**含 wrap NOP 字数**），
    `wptr` 更新为模 `ring_words` 后的新写指针。
- `pm4_ring_init`：`ring_words` 非 2 的幂（含 0）或
  `initial_rptr >= ring_words` 拒绝。

## 纯 freestanding 保证

- 不调用任何 libc 函数（无 `memcpy`/`memset`，手写循环），无动态分配，
  无全局可变状态（线程安全可重入）。
- 构建验证：`clang -std=c11 -O2 -fno-builtin -Wall -Wextra -Werror
  -Wsign-conversion -Iinclude -c src/pm4_stream.c` 零告警，且 `nm
  pm4_stream.o` 无 `U`（未定义）符号。

## 构建与测试

```sh
# 纯主机测试（普通 + UBSan 必跑；ASan 运行时视主机内存硬限制探测可用后执行）
python3 -m unittest tests.test_pm4_stream -v
```

`tests/test_pm4_stream.py`（仓库根 `tests/`）负责：严格标志编译、`nm`
外部未定义符号为零的 freestanding 证明、C 测试二进制普通/UBSan/ASan
运行、用 `bin(x).count('1')` 独立计算奇偶期望的固定种子随机向量交叉
验证（60+ 组）、随机 PM4 流结构解析交叉验证、以及 4 个变异负例
（删除 Type4 count 奇偶位项、Type7 count 上界校验删除并掩码截断、
`parse_plan` 先写后校验破坏零改动、ring wrap 区不填 NOP）必须编译
成功且运行时非零退出输出 `FAIL`。

注：本机（16 GiB 硬 `RLIMIT_DATA`）无法满足 ASan 约 20 TB 虚拟 shadow
映射，Python 测试用最小 ASan 探测二进制判定运行时可用性；不可用时跳过
ASan 运行并注明原因，CI（ubuntu-24.04 runner）上 ASan/UBSan 双构建
全量执行。
