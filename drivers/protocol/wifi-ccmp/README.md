# drivers/protocol/wifi-ccmp — Wi-Fi CCMP-128 封装核心（AES-CCM + 重放保护）

纯可移植 C11 freestanding 的 802.11 CCMP-128（AES-CCM，`M=8` MIC 8 字节、
`L=2`、PN 48 位）封装/解封装与重放保护协议核心，覆盖 WPA2-PSK 四次握手产出
16 字节临时密钥（TK）之后的 802.11 数据/管理帧链路：

- AES-128 单块加密（FIPS-197）；
- 通用 AES-CCM 加密/解密校验（NIST SP 800-38C 附录 B、RFC 3610 §2.2）；
- PN-48 与 8 字节 CCMP 头编解码；
- 802.11 AAD 掩码构造与 13 字节 CCM nonce 推导（四种帧头形状）；
- 帧级封装（MAC 头 ‖ 8B CCMP 头 ‖ 密文 ‖ 8B MIC）与带重放保护的解封装。

全部自包含、零 libc、零分配、无递归、无可变全局状态；多字节字段一律显式
字节移位拼装，绝不使用未对齐指针转型。不实现 mac80211/cfg80211 接口，密钥
由调用方（`wifi-wpa2` 的 PTK → TK）传入。

## 参考机制来源（独立重写，未复制 Linux 源码）

按 `pins/wifi.toml` 锁定的 Linux `v6.12` mac80211（pinned commit
`adc218676eef25575469234709c2d87185ca223a`，GPL-2.0-only；本卡仅参考字节与
算法契约独立重写，许可证用 `BSD-2-Clause-Patent`）参考以下位置重新实现
（行号按 pinned commit）：

- `net/mac80211/wpa.c:402-412` `ccmp_pn2hdr`：8 字节 CCMP 头精确映射
  （`hdr[0]=pn[5]` … `hdr[3]=0x20|(key_id<<6)` … `hdr[7]=pn[0]`）。
- `net/mac80211/wpa.c:415-423` `ccmp_hdr2pn`：精确逆映射。
- `net/mac80211/wpa.c:318-377` `ccmp_gcmp_aad`：AAD 掩码规则（清
  RETRY/PM/MOREDATA，非管理帧清 subtype b4..b6（`0x0070`），置 PROTECTED，
  QoS 数据清 ORDER；A1A2A3 = 帧 4..21；SC 只留 Fragment Number
  （`frame[22]&0x0f`）；可选 A4 = 帧 24..29；可选 QC 两字节
  `tid,0`；`spp_amsdu` 时保留 A-MSDU 位 `0x80`）。
- `net/mac80211/wpa.c:392-399` `ccmp_special_blocks`：`B_0`/`A_i` 布局
  （13 字节 nonce = `qos_tid|(mgmt<<4)` ‖ A2（帧 10..15） ‖ 大端 PN）。
- `net/mac80211/wpa.c:464-493` 与 `:503`：发送帧布局与 Protected 位置位。
- `net/mac80211/wpa.c:546-589`：接收顺序与重放语义（见下「安全不变量」）。
- `include/linux/ieee80211.h`：FC 位掩码、`hdrlen = 24 + (a4?6:0) +
  (qos?2:0)`（管理帧不进 QoS 分支）、`MSDU` 上限 2304 octets。

CCM 结构（`B_0` flags `0x40|0x18|0x01=0x59`、AAD 前置 2 字节 BE 长度、
CTR 块 flags 仅为 `L-1=0x01`、`S_0` 掩码 `T` 得 MIC）按 NIST SP 800-38C
附录 B 与 RFC 3610 §2.2 实现。

## 与 Linux 的刻意差异（README 声明）

1. **宽松接收与 Linux 一致**：解 CCMP 头时不校验保留字节 `hdr[2]` 与
   `hdr[3]` 的 Key ID/ExtIV 位，只按映射解出 PN（同 `ccmp_hdr2pn`）；
   Key ID 只在**发送**打包时校验 `<= 3`。
2. **AAD 输出无 2 字节长度前缀**：`wifi_ccmp_build_aad_nonce` 输出原始
   802.11 AAD（22/24/28/30 字节）到 32 字节缓冲，超出 `aad_len` 的尾部
   字节全部清零；2 字节 BE 前缀在通用 CCM 层内部拼接（SP 800-38C B.1），
   `aad_len` 上限 32（远小于 65280 分界，无需 4 字节前缀分支）。
3. **帧级 payload 上限 4096 字节**：IEEE 802.11 常规单帧 MSDU 上限为
   2304 octets；本卡把固定软件上限放宽到 4096（A-MSDU 子帧与实现余量），
   作为编译期常量在帧接口检查并在测试覆盖 4096/4097 边界。实现不设帧级
   内部临时缓冲——加解密直接在调用方缓冲间流式进行，因此没有任何该数量级
   的栈占用；通用 CCM 接口的 `pt_len` 上限为 `2^16-1`（`L=2` 长度字段）。
4. **MIC 失败清零输出区**：CCM 解密按 16 字节块边解边流式写入
   `pt_out` 并累积 MAC（零大栈缓冲）；标签常量时间比较失败后把已写的
   `ct_len` 字节全部覆写为 `0x00` 再返回 `ERR_MIC`——输出区不泄露任何
   明文字节，`ct_len` 之后（canary 区）永不触碰。测试断言该契约。
5. **容量检查先于一切副作用**：`wifi_ccmp_decrypt_frame` 在解析头类型后
   立即检查 `out_cap >= hdrlen + ct_len`，容量不足返回 `ERR_CAP` 且不动
   `last_pn`/`pn_valid`/计数器、不写输出字节；随后同一帧可用足够容量重试
   成功（顺序不变量测试覆盖）。

## 接收侧安全不变量（与 mac80211 `wpa.c:546-589` 一致）

严格顺序：

1. 参数与帧长校验（`frame_in_len >= hdrlen + 8 + 8`，`ct_len <= 4096`）；
2. 输出容量检查（`ERR_CAP`，无任何状态变化）；
3. **重放门先于任何解密**：6 字节大端数组字典序比较（等价 48 位整数），
   `pn < last_pn` 或（`pn == last_pn` 且 `!allow_same_pn`）→
   `replay_drops++`、返回 `ERR_REPLAY`、不改状态不写输出；
4. MIC 常量时间校验失败 → `mic_fail_drops++`、返回 `ERR_MIC`、
   **绝不推进 `last_pn`/`pn_valid`**、输出有效长度 0 且明文区清零；
5. 全部成功后才 `last_pn = pn`、`pn_valid = true`、拷贝 MAC 头（保留原
   Protected 位，与 Linux 接收侧一致）与明文。

`allow_same_pn` 参数允许调用方放开等 PN 拒绝（常规路径传 `false`）。
`replay_drops`/`mic_fail_drops` 为纯诊断计数器，只增不清。

## 密钥材料卫生

密钥展开表（11×16 字节 round keys）与中间 MAC 状态在使用后经 volatile
指针手写清零（`mem_scrub`），避免 `-O2` 把清零优化掉。

## 测试

- `tests/test_wifi_ccmp.c`：FIPS-197、双库交叉验证的 CCMP KAT、头/PN
  编解码边界、四种帧形 AAD 掩码手工向量、重放/MIC/容量安全不变量
  （含 canary）、4096/4097 边界、AAD Protected 位无关性。
- `tests/test_wifi_ccmp.py`：内嵌纯 Python GF(2^8) 代数逆 S-box AES +
  SP 800-38C CCM 预言机（主控自写，封装前已与系统 mbedTLS 100/100 随机
  向量逐字节交叉核对；测试文件内自包含，CI 无外部依赖），经
  `--harness` 行协议对拍 ≥3000 组随机帧（AAD/nonce/头字段与完整密文帧
  逐字节）与 ≥320 步随机接收状态序列（乱序/同 PN/篡改 MIC/AAD/PN、
  短帧、容量不足，逐步比对返回码、计数器与 `last_pn`/`pn_valid`）；
  存在 mbedTLS 时追加 50 组 ctypes 交叉（否则 skip）；8 个精确锚点变异
  负例（变异编译必须通过、自测必须失败含 `FAIL`）；`nm -u` 为 0 的
  freestanding 证明；UBSan 必跑，ASan 按仓内 `RLIMIT_DATA` 模式（本机
  skip、CI 实跑）。
