# UFS SCSI CDB 核心（T-M2-23）

`drivers/protocol/ufs-scsi` 提供可移植、纯 freestanding C11 的 UFS SCSI 命令层：
SCSI CDB 构造、32 字节 SCSI 命令请求 UPIU 打包、UTRD OCS + 52 字节 UPIU
响应评估，以及 fixed format SCSI sense 解析。它不访问 UFS 主机控制器、PHY、
UTRD 或任何 MMIO，也不做重试/状态机；只把字节布局、方向/长度校验、溢出边界和
结果分类固定成主机可测试的纯逻辑，供后续 `drivers/soc/sm8150/ufs` 胶水调用，
服务 M1 挂 `userdata` HFS+ 根卷（`bsd_init` 阶段）与 `T-M2-16` 的 UFS 读写验证。

## 1. 来源与逐条行号（pinned Linux）

所有字节偏移来自 `pins/linux-reference.toml` `[mainline]` 锁定的 Linux commit
`adc218676eef25575469234709c2d87185ca223a`：

- `include/scsi/scsi_proto.h:20,22,33,48,49,50,61,112,114,125,128,202-212`
  操作码与 SCSI SAM 状态：`TEST_UNIT_READY=0x00`、`REQUEST_SENSE=0x03`、
  `INQUIRY=0x12`、`READ_CAPACITY=0x25`、`READ_10=0x28`、`WRITE_10=0x2a`、
  `SYNCHRONIZE_CACHE=0x35`、`READ_16=0x88`、`WRITE_16=0x8a`、
  `SERVICE_ACTION_IN_16=0x9e`、`SAI_READ_CAPACITY_16=0x10`；`SAM_STAT_GOOD=0x00`、
  `CHECK_CONDITION=0x02`、`BUSY=0x08`、`RESERVATION_CONFLICT=0x18`、
  `TASK_SET_FULL=0x28`。
- `drivers/scsi/scsi_scan.c:675-680,701-703`
  INQUIRY 6 字节 CDB 实证：`scsi_cmd[0]=INQUIRY`、`scsi_cmd[4]=try_inquiry_len`，
  首个标准 INQUIRY 默认长度 `36`；标准 INQUIRY 字节 1 EVPD 标志为 0、字节 2
  page code 为 0、字节 3 为 0、字节 5 control 为 0。
- `include/uapi/scsi/scsi_bsg_ufs.h:17,62-94,151-154,163-170`
  `UFS_CDB_SIZE=16`；12 字节 `utp_upiu_header`（`@0` transaction_code、`@1`
  flags、`@2` lun、`@3` task_tag、`@4` 位域 `command_set_type:4` 低半字节 +
  `iid:4` 高半字节、`@5` 保留、`@6` response、`@7` status、`@8` ehs_length、
  `@9` device_information、`@10..11` data_segment_length）；`utp_upiu_cmd`
  的 `exp_data_transfer_len`（`__be32`）在命令 UPIU 偏移 `12..15`，`cdb[16]`
  在偏移 `16..31`，整个 SCSI 命令请求 UPIU 固定 32 字节。
- `include/ufs/ufs.h:23,31,35-42,85,94,475,513-518,526-529`
  `UFS_SENSE_SIZE=18`；标准 LUN 范围 `0x00..0x7f`（`UFS_UPIU_MAX_UNIT_NUM_ID`），
  W-LUN 从 0xc100 起被本核心拒绝；`UPIU_TRANSACTION_COMMAND=0x01`、
  `UPIU_TRANSACTION_RESPONSE=0x21`、`UPIU_COMMAND_SET_TYPE_SCSI=0x0`；
  `utp_cmd_rsp` 位于响应头之后：`residual_transfer_count` BE32 在响应 UPIU
  绝对偏移 `12..15`，`sense_data_len` BE16 在 `32..33`，`sense_data[18]` 在
  `34..51`，总长正好 52 字节。
- `include/ufs/ufshci.h:446-464`
  UTRD OCS 字段：`OCS_SUCCESS=0x0`、`0x1..0x0f` 为各类错误，
  `MASK_OCS=0x0f`。核心只接收调用方传入的 `ocs_raw`，取低 4 位。

## 2. 同机型参考差异（hackios-raphael）

参考机制来自同机型参考驱动
`hackios-raphael/kernel/bsd/dev/hakios.ufshc.c:117-120,134,255-258,268,274,286-289,291-307,333-349,351-361,378`：

- `:117-120` `UPIU_COMMAND 0x01`、`UPIU_RESPONSE 0x21`、`UPIU_FLAG_READ 0x40`、
  `UPIU_FLAG_WRITE 0x20`；
- `:255-258,268,274` 32 字节请求缓冲，CDB 在 `+16`，长度 BE32 在 `12..15`，
  LUN 在 `upiu[2]`、tag 在 `upiu[3]`，事务码用低 6 位掩码，`command_set_type`
  用低半字节；
- `:286-289` READ(10) 块数 `cdb[7..8]` BE16、LBA `cdb[2..5]` BE32；READ(16)
  块数 `cdb[10..13]` BE32、LBA `cdb[2..9]` BE64；
- `:333-349` 32 字节 UPIU 逐字节布局；`:351-361` TUR `flags=0` 且期望长度为 0；
  `:378` READ CAPACITY(10) 期望数据 8 字节且 READ flag 为 `0x40`。

与本核心的差异（按任务契约有意为之）：

1. 参考实现是只读白名单控制器并拒绝 WRITE；本核心同时构造 READ 与 WRITE，
   并严格校验 UPIU flag 与方向、期望传输字节数一致（NONE 必须为 0，READ/WRITE
   必须非 0）。
2. 参考把块大小 4096 与块数规则写死在驱动里；本核心 `sector_size` 与
   `capacity_lbas` 都由调用方传入，C 不硬编码板级数值。`boards/raphael/board.toml:61,75-82`
   是唯一板级事实来源（`root_partition="userdata"`、`root_lba_start=507904`、
   `root_lba_end=123365370`、`sector_size=4096`），主机测试用 `tomllib` 交叉断言。
3. 参考只做命令组包；本核心额外提供响应 UTRD OCS/UPIU/SCSI 状态分类与 fixed
   sense 严格解析。

## 3. API 契约

头文件 `include/ufs_scsi.h`，实现 `src/ufs_scsi.c`。所有函数先在局部变量完成
校验/计算，失败时不改写任何输出缓冲区/结构体；NULL 必要指针返回
`UFS_SCSI_ERR_ARG`（sense 解析为 `UFS_SCSI_SENSE_ERR_ARG`）。

- CDB 构造函数总是把 16 字节 `out_cdb` 先清零再写入命令字节，返回 `cdb_size`
  以便整块放入 UPIU `16..31`：
  - `ufs_scsi_build_tur`：`cdb[0]=0x00`，6 字节。
  - `ufs_scsi_build_request_sense`：`cdb[0]=0x03`、`cdb[4]=alloc_len`
    （`1..255`），6 字节。
  - `ufs_scsi_build_inquiry`：`cdb[0]=0x12`、`cdb[1]=evpd`、`cdb[2]=page_code`、
    `cdb[4]=alloc_len`（`1..255`）；`evpd==false` 时要求 `page_code==0`，
    非 0 page code 仅在 EVPD 时合法。
  - `ufs_scsi_build_read_capacity10`：`cdb[0]=0x25`、BE32 LBA 在 `2..5`、
    `cdb[8]=pmi`（仅 0/1），10 字节；上游约定期望传输 8 字节、方向 READ。
  - `ufs_scsi_build_read_capacity16`：`cdb[0]=0x9e`、`cdb[1]=0x10`、BE64 LBA
    在 `2..9`、BE32 alloc_len 在 `10..13`（`32..4096`），16 字节。
  - `ufs_scsi_build_synchronize_cache10`：`cdb[0]=0x35`，其余全 0，10 字节；
    无数据方向（与参考 `flags=0, expected=0` 一致）。
  - `ufs_scsi_build_rw`：READ/WRITE(10/16) 通用构造，校验 `sector_size` 非 0
    且为 2 的幂、`blocks>=1`、10 字节版 `blocks<=0xffff` 且
    `lba + blocks - 1 <= 0xffffffff`、`capacity_lbas != 0` 时要求
    `lba < capacity_lbas` 且 `blocks <= capacity_lbas - lba`（绝不做会回绕的
    `lba + blocks` 相加）、`xfer=(uint64_t)blocks*sector_size <= 0xffffffff`；
    输出 16 位/32 位块数与 64 位/32 位 LBA 的大端字节，输出方向与期望字节数。
- `ufs_scsi_build_command_upiu`：校验 `out != NULL`、`cdb != NULL`、
  `out_cap >= 32`、`lun <= UFS_SCSI_LUN_MAX (0x7f)`、方向枚举合法及方向/长度
  一致；成功时清零并写满 32 字节：`[0]=0x01`、`[1]=0x40/0x20/0x00`、
  `[2]=lun`、`[3]=task_tag`、`[4]=0x00`、`[12..15]=BE32 xfer_len_bytes`、
  `[16..31]=16 字节 CDB`，其余全 0；不写 `out_cap` 之外的任何字节。
- `ufs_scsi_evaluate_response`：硬校验 `rsp/out_res` 非 NULL、`rsp_len >= 52`、
  `(rsp[0] & 0x3f) == 0x21`、`(rsp[4] & 0x0f) == 0`（严格限定 SCSI command
  set；iid 高半字节忽略）、`BE16(rsp[32..33]) <= 18`，以及可选 task tag 匹配。
  任一硬错误返回非 0 且不修改 `*out_res`。缓冲与头部格式合法时即使传输/SCSI
  失败也返回 `UFS_SCSI_OK` 并填满 `out_res`，结局放在 `out_res->outcome`，
  避免调用方丢掉 CHECK CONDITION 的 sense：
  - 优先级 `ocs != 0` → `UFS_SCSI_OUTCOME_OCS_ERROR`；
  - 其次 `ocs==0 && response!=0` → `UFS_SCSI_OUTCOME_UPIU_ERROR`；
  - 其次 `ocs==0 && response==0 && status==0x00` → `UFS_SCSI_OUTCOME_SUCCESS`；
  - 其次 `status==0x02` → `UFS_SCSI_OUTCOME_SCSI_CHECK_CONDITION`，并尝试用
    `rsp[34..34+sense_len-1]` 解析 fixed sense（失败只置 `sense_valid=false`）；
  - 其它 status → `UFS_SCSI_OUTCOME_SCSI_STATUS_OTHER`，保留原始 `status` 字节。
  `residual_bytes = BE32(rsp[12..15]) > 0` 置 `short_transfer`（不改变 outcome），
  `is_clean_success = (outcome == SUCCESS && !short_transfer)`。
- `ufs_scsi_parse_sense_fixed`：要求 `data_len >= 8`，`(data[0] & 0x7f)` 必须为
  `0x70` 或 `0x71`，其它（含 descriptor format `0x72/0x73`）返回
  `UFS_SCSI_SENSE_ERR_UNSUPPORTED_FORMAT`；`add_len=data[7]`，
  `total=8+add_len`，`total > data_len` 返回 `UFS_SCSI_SENSE_ERR_TRUNCATED`；
  输出 `sense_key=data[2]&0x0f`、`information=BE32(data[3..6])`（fixed sense
  的 32 位 information 字段截断语义）；`add_len>=5`（total>=13）时
  `has_asc=true` 且 `asc=data[12]`（total<=data_len 保证 byte12 存在），
  `ascq` 在 `data_len>=14` 时取 `data[13]`、否则为 0（total=13 的缓冲不含
  byte13，避免越界读）；`add_len<5` 时 `has_asc=false` 且 `asc=ascq=0`。

错误码枚举：`UFS_SCSI_OK`、`UFS_SCSI_ERR_ARG`、`UFS_SCSI_ERR_LUN`、
`UFS_SCSI_ERR_PARAM`、`UFS_SCSI_ERR_RANGE`、`UFS_SCSI_ERR_DIR`、
`UFS_SCSI_ERR_LEN`、`UFS_SCSI_ERR_TRANSACTION`、`UFS_SCSI_ERR_COMMAND_SET`、
`UFS_SCSI_ERR_SENSE_LEN`、`UFS_SCSI_ERR_TAG`；sense 解析专用
`UFS_SCSI_SENSE_OK`、`UFS_SCSI_SENSE_ERR_ARG`、
`UFS_SCSI_SENSE_ERR_UNSUPPORTED_FORMAT`、`UFS_SCSI_SENSE_ERR_TRUNCATED`。

头文件公开的固定尺寸/偏移常量：`UFS_SCSI_CDB_SIZE`（16）、
`UFS_SCSI_UPIU_HEADER_SIZE`（12）、`UFS_SCSI_UPIU_COMMAND_SIZE`（32）、
`UFS_SCSI_UPIU_RESPONSE_MIN_SIZE`（52）、`UFS_SCSI_SENSE_SIZE`（18）、
`UFS_SCSI_LUN_MAX`（0x7f）、`UFS_SCSI_OCS_SUCCESS`（0）与
`UFS_SCSI_OCS_MASK`（0x0f）、`UFS_SCSI_UPIU_FLAG_READ`（0x40）、
`UFS_SCSI_UPIU_FLAG_WRITE`（0x20）。

## 4. 测试与验证

- `tests/test_ufs_scsi.c`：自测覆盖每种 CDB/UPIU 全 16/32 字节向量、全部错误
  路径与输出不变性、response 五种 outcome 及优先级、tag/格式/长度硬错误、
  fixed sense `add_len=4/10`/截断/descriptor 拒绝；`--harness` 为
  `tests/test_ufs_scsi.py` 提供逐行协议。
- `tests/test_ufs_scsi.py`：`tomllib` 交叉断言 `board.toml [storage]`
  （sector_size 4096、root_lba_start 507904、root_lba_end 123365370）；
  独立 Python 字节组包器逐字节对拍；≥5000 组随机合法/非法参数模型对拍；
  UBSan/ASan；freestanding 对象 `nm -u` 零外部符号；≥6 个精确文本替换的 C
  源码变异负例（变异后仍能编译，自测必须非 0 退出并输出 `FAIL`）。
- 未测项：纯主机字节/逻辑模型，未接入 UTRD 描述符队列、DMA 缓冲、寄存器
  MMIO 或真机 UFS 设备；未在真机验证 READ/WRITE/INQUIRY 实际响应与 HFS+ 挂载，
  真机集成留待 `T-M2-16` 且依赖 `M1 Gate`。
