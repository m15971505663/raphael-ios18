# drivers/protocol/wifi-wpa2 — WPA2-PSK (CCMP-128) 四次握手纯主机核心

纯可移植 C11 freestanding 的 WPA2-PSK（AKM `00-0F-AC:2`，CCMP-128）安全握手核心：
PBKDF2-HMAC-SHA1 PMK 派生、SHA-1/HMAC-SHA1、PRF-384 PTK 派生、AES-128 解密与
RFC 3394 AES Key Unwrap、RSN IE 校验/构造、EAPOL-Key 严格编解码与四次握手状态机
（MIC 常量时间校验、replay counter 单调、msg1 重传幂等、msg3 Key Data 解封装 GTK）。
全部自包含、零 libc、零分配、无递归、无可变全局状态；不实现 mac80211/cfg80211
接口，GTK/TK 解析后由调用方经 `wifi_wpa2_install_keys` 安装。

## 参考机制来源（独立重写，未复制 hostap 源码）

按 `pins/wifi.toml` 锁定的 wpa_supplicant **2.11**（pinned commit
`d945ddd368085f255e68328f2d3b020ceea359af`，tag `hostap_2_11`，BSD-3-Clause）
参考以下位置重新实现（行号按 pinned commit）：

- `src/common/wpa_common.h:19-240`：长度常量、`key_info` 位定义（BE16 存储）、
  `struct wpa_eapol_key` 固定 77 字节布局（MIC 16B、key_data_length 2B）。
- `src/common/eapol_common.h:36-50`：`IEEE802_1X_TYPE_EAPOL_KEY = 3`、
  `EAPOL_KEY_TYPE_RSN = 2`、`EAPOL_VERSION = 2`。
- `src/common/wpa_common.c:393-437`：`wpa_pmk_to_ptk`——76 字节 PRF data 域
  （MAC 对与 nonce 对按字典序 min/max 排列），48B PTK = KCK 16 ‖ KEK 16 ‖ TK 16。
- `src/crypto/sha1-prf.c:29-69`：PRF，counter 单字节从 0 递增，
  label 含末尾 NUL（`sizeof("Pairwise key expansion")` = 23）。
- `src/common/wpa.c:3648-3905`：EAPOL-Key 接收解析与消息分派；
  `:610-621` msg2 构造（key_info `0x010A`）；`:2266-2290` msg4 构造
  （key_info = `(msg3 key_info & SECURE) | ver | KEY_TYPE | MIC`）。

## 与上游 wpa_supplicant 的刻意收紧差异（README 声明）

1. **严格帧长**：EAPOL-Key 帧必须满足 `pkt_len == 99 + key_data_len`（上游
   `wpa.c:3700` 忽略尾随多余字节，本卡拒绝尾随垃圾）。
2. **仅 EAPOL version 2** 与 `key_info` type `HMAC_SHA1_AES (0x0002)`；MD5/RC4
   与 AES-128-CMAC 版本直接拒绝（不做 802.11r/PMF 的 CMAC 兼容）。
3. **初始握手 msg3 必须携带 16 字节 GTK KDE**（`00:0F:AC:01`），否则返回
   `WIFI_WPA2_ERR_GTK`——简单明确，不做无依据猜测。
4. Key Data 尾部不足 2 字节的残余只允许全零填充（IEEE 802.11 在 RFC 3394
   包裹前把 Key Data 补齐到 8 字节倍数；全零残余按 IE 规则安全跳过，非零残余
   拒绝）。
5. 同 ANonce 的 msg1 重传直接重发缓存的 msg2（SNonce/PTK 不轮换）；ANonce
   变化的 msg1 视为重新开始握手（生成新 SNonce、重派生 PTK）。

## EAPOL-Key 帧字节布局（绝对偏移）

完整帧总长 `L = 99 + key_data_len`，EAPOL `length = 95 + key_data_len`（BE16）：

| 偏移 | 字段 |
| --- | --- |
| 0 | version（固定 2） |
| 1 | type（固定 3 = EAPOL-Key） |
| 2..3 | EAPOL length BE16 |
| 4 | `wpa_eapol_key.type`（固定 2 = RSN） |
| 5..6 | key_info BE16 |
| 7..8 | key_length BE16 |
| 9..16 | replay_counter（8B） |
| 17..48 | key_nonce（32B） |
| 49..64 | key_iv，65..72 key_rsc，73..80 key_id |
| **81..96** | key_mic（16B） |
| **97..98** | key_data_length BE16 |
| 99..L-1 | Key Data |

MIC：完整帧（含 4B EAPOL 头）拷入缓冲、`buf[81..96]` 清零后用 KCK(16B) 做
HMAC-SHA1 取前 16 字节；验证用 16 字节固定循环 XOR 累积（常量时间、不提前退出）。

## 状态机契约

- `wifi_wpa2_sm_init`：注入 PMK、STA/AP MAC 与 `rng_fill` 回调（SNonce 来源）。
- `wifi_wpa2_sm_rx`：纯返回值风格（无隐藏回调 IO）——返回 `WIFI_WPA2_EVENT_SEND_MSG2`
  / `SEND_MSG4` 时把待发完整 EAPOL 帧写入调用方输出缓冲（119/99 字节）。
- msg3 处理顺序固定：严格帧校验 → replay counter 严格递增（大端无符号）→
  MIC 常量时间验证 → ANonce 一致性 → Key Data（`ENCR_KEY_DATA` 置位时用 KEK
  做 RFC 3394 解封）→ GTK KDE 提取 → 全部通过后才提交
  `rx_replay_counter`/GTK/状态并构造 msg4。
- `wifi_wpa2_install_keys`：仅在 `COMPLETED` 状态可调用一次，拷出 TK(PTK[32..47])
  与 GTK。
- 失败路径绝不修改 `rx_replay_counter`、状态、PTK/GTK；敏感局部缓冲返回前用
  `volatile` 字节循环清零。

## 密码原语与官方向量

- SHA-1：FIPS 180-1 / RFC 3174（流式 `sha1_ctx`，64 位 bit 计数）。
- HMAC-SHA1：RFC 2104（block 64；key >64 先 SHA-1 压缩）。
- PBKDF2-HMAC-SHA1：RFC 2898；802.11i PMK 固定 `c=4096`、`dkLen=32`。
  passphrase 规则：长度 8..63 且每字节可打印 ASCII `0x20..0x7E`；SSID 1..32 字节
  （`wifi_wpa2_pmk_from_passphrase` 校验；通用 `wifi_wpa2_pbkdf2_sha1` 只校验
  passphrase 规则，salt 长度放宽到缓冲上限以支持 RFC 6070 的 36 字节盐）。
- PRF-384 / PTK：如上；MAC/nonce 排序对称（交换顺序 PTK 相同）。
- AES-128：仅解密（RFC 3394 unwrap 只需 AES 解密 + XOR `t`）；FIPS-197 向量与
  RFC 3394 §4.1 向量双重验证。
- RFC 3394 §2.2.2 unwrap：`j=5..0`、`i=n..1`，`t = n*j+i`（64 位大端）先 XOR 进
  `A` 再 AES 解密；`A == A6×8` 用常量时间检查；失败时输出缓冲零写入
  （完整性判定在内部栈缓冲完成后才拷出）。

## freestanding 纪律

`src/wifi_wpa2.c` 仅允许 `<stdint.h>`/`<stddef.h>`/`<stdbool.h>`，零 libc 调用，
无 malloc、无可变全局、无递归；多字节字段全部显式字节移位拼装，绝不 cast 未对齐
指针。构建用 `-std=c11 -O2 -ffreestanding -fno-builtin -Wall -Wextra -Werror`，
`nm -u` 必须为 0 个未定义外部符号（`tests/test_wifi_wpa2.py::test_02` 固化）。

## 测试

- `tests/test_wifi_wpa2.c`：自测（官方向量 + 状态机端到端 + 负例 + fuzz）与
  `--harness` stdin 行协议两种模式。
- `tests/test_wifi_wpa2.py`：Python 标准库 `hashlib`/`hmac` 独立预言机互验
  （含运行时重算的 RFC 3174/2202/6070 向量）、纯 Python AES（S-box 由 GF(2^8)
  逆元动态计算，与 C 硬编码表结构独立）实现 RFC 3394 wrap 生成加密 msg3、
  Python 充当 AP 的端到端 4-way（逐字节验证 msg2/msg4 与 MIC）、负例、
  10000 帧畸形 fuzz、7 个真实 C 变异负例（编译 rc==0、自测运行非 0 且含
  `FAIL`）、UBSan（`-fno-sanitize-recover=all`）与 ASan（本机硬 `RLIMIT_DATA`
  无法映射 shadow 时以最小探针证明后 skip，CI ubuntu runner 真实执行）。

未测/遗留：未经 `wpa_supplicant`/真实 AP 空口联调；未实现 mac80211/cfg80211
接口或 GTK 安装到内核网络栈；WPA3/SAE/PMF、AES-CMAC MIC、FT 快速漫游不在本卡
范围。
