# drivers/protocol/wifi-bss — Wi-Fi 扫描关联状态机

纯主机 freestanding C11 可移植核心：802.11 管理帧编解码（Beacon/ProbeResp 解析、
Auth/Assoc 请求构造与响应解析）、BSS 候选选择，以及 `IDLE → SCANNING →
AUTH_SENT → ASSOC_SENT → ASSOCIATED`（失败进 `FAILED`）的站点关联状态机。
这是 `drivers/protocol/wifi-wpa2`（T-M3-06 四次握手）的**前置链路层阶段**：
本模块产出选中 BSS 的 BSSID/信道/SSID/RSN IE 参数，交给上层启动 4-way 握手。

本机芯片为 WCN3990（`boards/raphael/board.toml` `[wifi]`，`transport = "snoc"`），
Linux 侧走 ath10k FullMAC；本卡只做纯字节帧编解码与状态迁移，
不触碰 WMI/QRTR/HTT/硬件寄存器，无任何 libc/分配/递归/全局可变状态。

## pinned 来源（wpa_supplicant 2.11，commit `d945ddd368085f255e68328f2d3b020ceea359af`，tag hostap_2_11）

机制参考（独立重写，未复制 hostap 代码），逐条行号：

| 内容 | pinned 出处 |
| --- | --- |
| `WLAN_FC_TYPE_MGMT 0` / subtype 定义（ASSOC_REQ 0、ASSOC_RESP 1、PROBE_RESP 5、BEACON 8） | `src/common/ieee802_11_defs.h:43,49,50,54,55,58` |
| AUTH subtype 11、`WLAN_AUTH_OPEN 0`、`WLAN_AUTH_SHARED_KEY 1`（仅支持 OPEN） | `src/common/ieee802_11_defs.h:53,93-94` |
| `WLAN_CAPABILITY_ESS BIT(0)`、`WLAN_CAPABILITY_PRIVACY BIT(4)` | `src/common/ieee802_11_defs.h:105,109` |
| status code：SUCCESS 0、UNSPECIFIED_FAILURE 1、ASSOC_DENIED_UNSPEC 12、AUTH_TIMEOUT 16、ASSOC_DENIED_RATES 18 | `src/common/ieee802_11_defs.h:123,124,132,136,138` |
| element ID：SSID 0、SUPP_RATES 1、DS_PARAMS 3、RSN 48、EXT_SUPP_RATES 50、VENDOR 221 | `src/common/ieee802_11_defs.h:302-304,331-332,475` |
| 24B 管理帧头（`struct ieee80211_mgmt`：fc/duration/da/sa/bssid/seq_ctrl，FC 按 LE16 读：bits0..1 version、2..3 type、4..7 subtype） | `src/common/ieee802_11_defs.h:989-995` |
| auth 固定体 6B（alg/txn/status）→ 帧最小 30B，IE 从 30 起 | `src/common/ieee802_11_defs.h:997-1003` |
| assoc_req 固定体 4B（capab/listen_interval）→ IE 从偏移 28 起 | `src/common/ieee802_11_defs.h:1008-1013` |
| assoc_resp 固定体 6B（capab/status/aid）→ 帧最小 30B；AID 低 14 位有效 1..2007 | `src/common/ieee802_11_defs.h:1014-1020` |
| beacon/probe_resp 固定体 12B（timestamp[8]+beacon_int+capab）→ 帧最小 36B，IE 从 36 起 | `src/common/ieee802_11_defs.h:1032-1039,1041-1048` |
| element 头 2B、`for_each_element` 前进条件（`remaining >= 2 && remaining >= 2+datalen`）、`for_each_element_completed` 精确消耗 | `src/common/ieee802_11_common.h:15-19,314-320,354-358` |
| SSID：`elen > 32` 忽略、首个有效生效、重复忽略（`SSID_MAX_LEN 32`） | `src/common/ieee802_11_common.c:433-447`；`src/utils/common.h:488` |
| DS_PARAMS：`elen >= 1` 才记录 | `src/common/ieee802_11_common.c:452-456` |
| SUPP_RATES/EXT_SUPP_RATES：首个有效 IE 生效 | `src/common/ieee802_11_common.c:448-450,469-471` |
| RSN IE 记录（首个生效） | `src/common/ieee802_11_common.c:479-482` |
| 未知 IE 仅计数不失败（ParseOK=0 / ParseUnknown=1 / ParseFailed=-1） | `src/common/ieee802_11_common.c:652-680`；`ieee802_11_common.h:194` |
| `RSN_SELECTOR_LEN 4`、CCMP = `00:0F:AC:04`、AKM PSK = `00:0F:AC:02`、WPA1 OUI `00:50:F2`（绝不当 RSN） | `src/common/wpa_common.h:54,63,66,71,106` |

## 与 hostap 的差异（fail-closed 收紧，全部为刻意策略）

1. **SSID IE 强制存在**：Beacon/ProbeResp 至少要有一个合法 SSID IE（含 len=0
   隐藏 SSID），否则返回 `WIFI_BSS_ERR_MISSING_SSID`。hostap 允许缺省。
2. **重复 RSN IE 内容不同 → 解析失败**（`WIFI_BSS_ERR_PARSE`）；内容相同则忽略
   后续重复（首个生效）。hostap 只是静默保留第一个——两个不同 RSN IE 属于
   帧混淆攻击面，直接判死更安全。
3. **RSN data 必须精确消费到末尾**：version 之后 pairwise/AKM 列表按 count 精确
   步进，尾部只允许恰好 0 字节（无 capabilities 的短格式）或恰好 2 字节（RSN
   Capabilities，仅记录不强制 PMF）；出现 PMKID 列表或尾随垃圾一律判
   `WIFI_BSS_ERR_RSN`。hostap 允许 PMKID 等可选尾随字段。count 溢出缓冲、
   body < 2 字节同样判 `WIFI_BSS_ERR_RSN`。解析器不硬编码 len==20，支持多
   pairwise/多 AKM。
4. **信道限制 2.4 GHz**：DS_PARAMS 信道必须落在 1..14（0 或 >14 拒绝，即使调用
   方给了 fallback）；无 DS_PARAMS 时允许调用方传入非零 fallback 信道（扫描固件
   元数据），两者都缺失/越界返回 `WIFI_BSS_ERR_CHANNEL`。5 GHz/DFS 不在范围。
5. **RSN 策略固定 WPA2-PSK CCMP**：version==1 且 group==CCMP(`00 0f ac 04`) 且
   pairwise 至少一个 CCMP 且 AKM 至少一个 PSK(`00 0f ac 02`) 才置
   `rsn_psk_ccmp_supported`。只匹配 SAE/802.1X/PSK-SHA256、WPA1 vendor IE
   (`00:50:F2`) 或 TKIP group 的网络解析为事实但不被选择层接受（与
   `wifi-wpa2` 只实现 `00-0F-AC:2` 对齐）。RSN body **结构损坏**与**策略不符**
   区分：前者整帧判失败（`ERR_RSN`），后者解析成功、由选择层跳过。
6. **AUTH/ASSOC 响应允许固定体之后的可选 IE 尾部**（不要求精确消耗）；Beacon/
   ProbeResp 的 IE 区则严格要求精确走完，任何尾随残字节/datalen 溢出都判
   `WIFI_BSS_ERR_PARSE`，绝不产出半解析结构（所有解析结果先写局部变量，
   成功后一次性 `*out = tmp`）。

## API 契约

- **解析**：
  - `wifi_bss_parse_bss(frame, frame_len, fallback_channel, rssi_dbm, out)`：
    校验 `frame_len >= 36`、FC version==0、type==mgmt、subtype ∈ {5,8}；IE 遍历
    精确消耗；提取 SSID（可 hidden）、信道、RSN 事实与策略布尔、速率 IE。
    `rssi_dbm` 为调用方扫描元数据，不从空口帧伪造。状态机内部调用时
    `fallback_channel=0`（Beacon 无 DS_PARAMS 即不可用——丢弃计数）。
  - `wifi_bss_parse_auth_resp` / `wifi_bss_parse_assoc_resp`：纯解析固定 30B
    体（`frame_len >= 30`、FC version 0、type mgmt、subtype 11/1）。
- **构造**：
  - `wifi_bss_build_auth_req(out[30], da, sa, bssid, seq_ctrl)`：固定 30 字节
    开放系统认证请求，`frame_control = 0x00B0`（subtype 11 << 4）、duration 0、
    alg 0 / transaction 1 / status 0。序号分配留给胶水层（seq_ctrl 0 直至接入）。
  - `wifi_bss_build_assoc_req(out, out_cap, &written, da_bssid, sa_mac, bssid,
    seq_ctrl, capab_info, listen_interval, ssid, ssid_len, supp_rates,
    supp_rates_len, rsn_ie_data, rsn_ie_len)`：24B 头 + capab/listen + SSID IE
    (id 0) + SUPP_RATES IE（id 1，长度 1..255，**调用方必须提供速率字节**，绝不
    发空 SUPP_RATES 骗 AP；测试用 `{0x82,0x84,0x8b,0x96,0x0c,0x12,0x18,0x24}`
    仅为 802.11b/g 常见速率编码示例，不是模块默认值）+ 可选 RSN IE (id 48)。
    容量不足返回 `ERR_CAPACITY` 且**一个字节都不写**（canary 测试覆盖）。
    上界 `WIFI_BSS_MAX_FRAME_BUILD = 576`：24+4 + (2+32) + (2+255) + (2+255)。
- **状态机**（`struct wifi_bss_sm`，字段全公开便于测试）：
  - 配置全部来自 `wifi_bss_config`（sta_mac、`scan_timeout_ms`/`auth_timeout_ms`/
    `assoc_timeout_ms` 必须 > 0、`allow_open`），**无自造超时常量**；
  - 时间 `now_ms` 毫秒、严格单调：回退返回 `ERR_TIME` 不改任何状态；
  - 统一超时规则（每个带 `now_ms` 的入口）：若当前阶段
    `now - start >= timeout`（**恰好等于即超时**）→ 迁移 `FAILED` 并入队
    `EV_CONNECT_FAIL(TIMEOUT_*)`；`tick` 报 `OK`，其余入口拒绝对应操作返回
    `ERR_STATE` 并丢弃输入帧（绝不半处理）。**超时绝不自动重发/重试**；
  - `start_scan`：仅 `IDLE`/`FAILED` 可用（等价重置新事务），入队
    `EV_START_SCAN`；`scan_result`：畸形帧计 `dropped_frames`、不匹配目标 SSID
    /安全策略的帧计 `ignored_frames`；候选集 16 个，重复 BSSID 覆盖旧条目，
    集满时仅严格更强的 RSSI 替换最弱者（同分不动，确定性）；
  - `scan_done`：选 RSSI 最大者（同分取 BSSID 字典序小者）；无候选 → `FAILED`
    + `NO_BSS`；有则记录 selected、进 `AUTH_SENT`、入队 `EV_SEND_AUTH`（帧内嵌
    事件，30B）；`auth_resp`：BSSID/DA 不匹配或畸形帧只计数忽略；alg/txn/status
    全过才进 `ASSOC_SENT` 并构造关联请求（速率取选中 BSS SUPP_RATES，缺失则
    EXT_SUPP_RATES，两者都无 → `FAILED` + `NO_RATES`；RSN 网络附原始 RSN IE）；
    拒绝状态进 `FAILED` + `AUTH_REJECTED`（带 AP status）；
  - `assoc_resp`：`status==0` 且 `(aid & 0x3fff)` 在 1..2007 → `ASSOCIATED` +
    `EV_ASSOCIATED`（附 BSSID/信道/SSID/安全类型，供 `wifi-wpa2` 启动 4-way）；
    否则 `FAILED` + `ASSOC_REJECTED`；
  - `disconnect`：任何非 `IDLE` 状态回 `IDLE` 并入队 `EV_DISCONNECTED`；
  - 事件队列固定 16 容量 + `wifi_bss_pop_event`；事件结构内嵌
    `frame[WIFI_BSS_MAX_FRAME_BUILD]`，SEND_AUTH/SEND_ASSOC 携带完整待发帧字节，
    ASSOCIATED 携带 BSSID/信道/SSID/安全类型；
  - 关联请求策略：capab_info 原样回显选中 BSS；listen_interval 固定 1
    （802.11 以 beacon period 为单位，1 = 每信标唤醒，协议下限；非可调阈值）；
    seq_ctrl 0 直至胶水层分配序号；目标 SSID 为 wildcard（len 0）时只接受非隐藏
    SSID，因此隐藏 BSS 永远不会被选中（关联请求不会携带空 SSID）。

## 测试

`tests/test_wifi_bss.c`（自测 + `--harness` 行协议）与 `tests/test_wifi_bss.py`
（独立纯 Python 802.11/RSN 组包解析预言机 + 状态机模型）对拍：确定性解析用例、
5000 组随机 IE/RSN 变异对拍、3×150 步随机状态机序列逐步对拍（rc + 状态/计数器 +
完整事件队列）、构造帧字节对拍、`-ffreestanding -fno-builtin` 下 `nm -u` 为空、
UBSan 必跑（ASan 按本机 RLIMIT_DATA 情况 skip，CI 实跑）、7 个精确变异负例
（编译须成功、自测必须 FAIL 输出）。本模块测试能抓到的缺陷示例：subtype 掩码
写错、IE 尾随残字节被容忍、SSID 33B 误收、RSN suite 比较短字节、超时边界差一、
BSSID/DA 匹配检查丢失、AID 下界丢失。

## 未测项 / 边界

- 未与真实 AP / ath10k 固件空口联调（纯主机离线测试）；M3 阶段仅 2.4 GHz。
- 序号分配（seq_ctrl）、扫描触发与帧发送由内核胶水层完成，本卡未覆盖。
- u32 `now_ms` 回绕未处理（调用方须保证单调 ms 计数在 u32 范围内）。
- WEP/静态 WPA（PRIVACY 无 RSN）与开放网络（`allow_open`）仅实现选择层策略，
  实际加密路径不在本卡范围。
