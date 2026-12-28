# ADR-0005: Wi-Fi 驱动后端采用 mainline mac80211 + wpa_supplicant

- 状态：已采纳（2026-12-28，用户决定）
- 对应：`docs/ARCHITECTURE.md` ADR-014

## 背景

原讨论选项为 LinuxKPI + ath10k + WCN3990（参考 hackios 已验证路线）或 mainline mac80211/cfg80211 + wpa_supplicant。用户选择 mainline mac80211/wpa_supplicant 路线。

## 决策

- 新 Wi-Fi 后端以 mainline Linux `cfg80211/mac80211` + `wpa_supplicant` 为核心（固定 Linux/wpa_supplicant 版本与来源 pin），通过受控 LinuxKPI/兼容层运行在 XNU 上；为 WCN3990 SNOC/QMI 提供所需驱动/固件加载/电源适配。
- 上层保持稳定边界：`Apple80211`/wifid/configd/DHCP 只面对 `wifi-core` 稳定接口；协议解析/状态机（scan/beacon、RSN/WPA2-PSK/WPA3-SAE、EAPOL-Key、Apple80211 592/900B ASSOCIATE、事件/密钥状态）在 `drivers/protocol/wifi-core/` 主机测试。
- 不使用 LinuxKPI + ath10k 作为主后端；`wpa_supplicant`/mac80211 与 XNU 的兼容层需单独模块化并测试。
- WCN3990 5GHz/WPA3 与固件限制作为真机验证项；若遇到固件限制，按根因取证并登记 `blocked`，不写临时开关进 daily。

## 后果

- 不再有已验证的 ath10k 路径可直接参照，需要从 mainline 驱动/协议栈移植并建立新的兼容层，M3 风险/周期上升。
- 架构更接近主线 Linux 网络栈，长期可维护性/协议支持更好；`wifi-core` 与 Apple80211 桥保持解耦，可在必要时替换实现细节。
