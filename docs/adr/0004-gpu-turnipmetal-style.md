# ADR-0004: GPU 用户态采用自研 TurnipMetal 式架构

- 状态：已采纳（2026-12-28，用户决定）
- 对应：`docs/ARCHITECTURE.md` ADR-013

## 背景

原讨论选项为 Mesa freedreno + 薄 Metal 兼容层、或参考 `onepluspad-2pro-macos` 自研完整 Metal 驱动（TurnipMetal 式）。用户选择自研 TurnipMetal 式。

## 决策

- 用户态 `userland/gpu/` 按四层自研/组织，接口清晰分离：
  1. `driver/`：Metal.framework 驱动（资源、编码器、屏障、Metal/Metal 4 入口）；复用系统 Metal 框架对象/状态/着色器缓存；
  2. `backend/`：把 Metal 命令转换为 Adreno 640 命令流（可参考 Mesa Turnip/freedreno 实现，如使用其代码则按许可与 `Origin`/pin 引入）；
  3. `compiler/`：AIR → Adreno GPU 机器码的着色器编译器插件（由系统 Metal 编译服务加载）；
  4. 内核侧 `drivers/soc/sm8150/gpu/`：内存归属、时间线、队列与 GPU ABI 头文件（driver/backend 与内核共享头部契约）。
- 不依赖无法溯源的预编译 dylib；每个模块带主机测试/夹具与版本化 ABI。
- `runtime/` 仅负责安装/注入策略（如有）并声明在 overlay 中；以 GPU 提交/完成/恢复/丢帧计数与帧率/温度作为证据。

## 后果

- 完整自研 Metal 栈周期长、测试面大；M2 仍先交付 CPU 合成可用，M3 逐层点亮 GPU 驱动→后端→编译器并向系统 Metal 切换。
- 需要建立自己的 shader/命令流一致性测试与回归基线。
