# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UFS power-on clock/GDSC/reset/HCE/link/DMA sequence model checks (T-M1-PRE-06).

Pure-stdlib offline host model cross-checking two independent implementations:
  A. ClosedFormValidator: set-algebra dependency/topology validator over an
     explicit dependency table (completed-set -> executable-next-step set).
  B. ReplayModel: sequential reference machine simulating register updates
     (HCE/HCS/IE/UTRLBA/UTMRLBA/UTRLRSR/DOORBELL), simulated GCC CBCR/GDSC/RCG
     state, DMA ownership/free accounting and failure cleanup.

Linux citations use plain <path>:<line> form against pinned torvalds/linux
commit adc218676eef25575469234709c2d87185ca223a (v6.12, pins/linux-reference.toml).
Repo citations are relative to the repository root of this branch (includes
T-M2-20 CAP_64AS/dma_free changes).
"""
from __future__ import annotations

import random
import re
import unittest
from dataclasses import dataclass, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UFS_DIR = ROOT / "drivers" / "soc" / "sm8150" / "ufs"

# --- UFSHCI register offsets (drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h:79-96;
#     Linux include/ufs/ufshci.h:24-55) ---
REG_CAPABILITIES = 0x00  # backend.h:79
REG_IS = 0x20  # backend.h:81
REG_IE = 0x24  # backend.h:82
REG_HCS = 0x30  # backend.h:83
REG_HCE = 0x34  # backend.h:84
REG_UTRLBA = 0x50  # backend.h:85
REG_UTRLBA_H = 0x54  # backend.h:86
REG_DOORBELL = 0x58  # backend.h:87
REG_UTRLCLR = 0x5C  # backend.h:88
REG_UTRLRSR = 0x60  # backend.h:89
REG_UTMRLBA = 0x70  # backend.h:90
REG_UTMRLBA_H = 0x74  # backend.h:91
REG_UTMRLRSR = 0x80  # backend.h:92
REG_UIC_COMMAND = 0x90  # backend.h:93
REG_UIC_ARG2 = 0x98  # backend.h:95
REG_VENDOR_CFG1 = 0xDC  # backend.h:98 (REG_UFS_CFG1 drivers/ufs/host/ufs-qcom.h:37)

# --- Status/capability bit definitions ---
CAP_64AS_MASK = 0x01000000  # backend.h:117; include/ufs/ufshci.h:77 MASK_64_ADDRESSING_SUPPORT
HCE_ENABLE_BIT = 0x1  # backend.h:105; include/ufs/ufshci.h:232 CONTROLLER_ENABLE
HCS_DEVICE_PRESENT = 0x1  # backend.h:101; include/ufs/ufshci.h:210 DEVICE_PRESENT
HCS_UTRL_READY = 0x2  # backend.h:102; include/ufs/ufshci.h:211 UTP_TRANSFER_REQ_LIST_READY
HCS_UTMRL_READY = 0x4  # backend.h:103; include/ufs/ufshci.h:212 UTP_TASK_REQ_LIST_READY
HCS_UIC_COMMAND_READY = 0x8  # backend.h:104; include/ufs/ufshci.h:213 UIC_COMMAND_READY
HCS_STATUS_READY_MASK = 0xE  # sum of three bits above; include/ufs/ufshci.h:218-220 UFSHCD_STATUS_READY
IS_UIC_COMMAND_COMPL = 0x400  # backend.h:108; include/ufs/ufshci.h:186 UIC_COMMAND_COMPL
UIC_OPCODE_DME_LINK_STARTUP = 0x16  # backend.h:112; include/ufs/ufshci.h:333 UIC_CMD_DME_LINK_STARTUP
RUN_STOP_ENABLE = 0x1  # include/ufs/ufshci.h:284 UTP_TRANSFER_REQ_LIST_RUN_STOP_BIT
QUNIPRO_SEL = 0x1  # backend.h:109; drivers/ufs/host/ufs-qcom.h:85-86 CFG1 bit 0
UFS_PHY_SOFT_RESET = 0x2  # backend.h:111; drivers/ufs/host/ufs-qcom.h:87 BIT(1)

# --- DMA window layout and bounds ---
DMA_UTRL_OFFSET = 0x0000  # backend.h:190 (UTRL at DMA base)
DMA_UTMRL_OFFSET = 0x0400  # backend.h:191 (UTMRL at DMA base + 0x400)
DMA_SIZE = 0x42000  # backend.h:195 (268,800 bytes = 270,336 decimal)
UTRL_ALIGN = 0x400  # backend.h:196 (1 KiB; drivers/ufs/core/ufshcd.c:3883-3931)
UINT32_MAX = 0xFFFFFFFF  # stdint.h UINT32_MAX; backend sm8150_ufs_backend.c:680
UINT64_MAX = 0xFFFFFFFFFFFFFFFF  # stdint.h UINT64_MAX; sm8150_ufs_backend.c:674

# --- Timeout/poll upper bounds mirrored from header (and their pinned Linux sources) ---
HCE_ENABLE_DELAY_US = 1000  # backend.h:154; drivers/ufs/core/ufshcd.c:8953 hba_enable_delay_us=1000
HCE_DISABLE_POLL_INTERVAL_US = 10  # backend.h:155; drivers/ufs/core/ufshcd.c:4807 interval 10 us
HCE_DISABLE_TIMEOUT_MS = 1  # backend.h:156; drivers/ufs/core/ufshcd.c:4807 timeout 1 ms
HCE_DISABLE_POLL_COUNT = 100  # derived backend.h:170-172 (1*1000/10)
HCE_ENABLE_POLL_INTERVAL_US = 1000  # backend.h:157; drivers/ufs/core/ufshcd.c:4867 1000 us
HCE_ENABLE_POLL_COUNT = 50  # backend.h:158; drivers/ufs/core/ufshcd.c:4854 retry_inner=50
HCE_ENABLE_RETRIES = 3  # backend.h:159; drivers/ufs/core/ufshcd.c:4825 retry_outer=3
UIC_TIMEOUT_MS = 500  # backend.h:160; drivers/ufs/core/ufshcd.c:55 UIC_CMD_TIMEOUT_DEFAULT=500
UIC_POLL_INTERVAL_US = 500  # backend.h:161; drivers/ufs/core/ufshcd.c:2468 500 us poll interval
UIC_POLL_COUNT = 1000  # derived backend.h:173-174 (500*1000/500)
CMD_COMPLETE_POLL_INTERVAL_US = 1000  # backend.h:162; drivers/ufs/core/ufshcd.c:3115 1000 us interval
CMD_COMPLETE_TIMEOUT_MS = 1000  # backend.h:163; drivers/ufs/core/ufshcd.c:3112,3115 1 s max doorbell wait
CMD_COMPLETE_POLL_COUNT = 1000  # derived backend.h:175-177 (1000*1000/1000)
QMP_RESET_ASSERT_DELAY_US = 200  # backend.h:164; drivers/ufs/host/ufs-qcom.c:316 usleep_range(200,210)
QMP_RESET_DEASSERT_DELAY_US = 1000  # backend.h:165; drivers/ufs/host/ufs-qcom.c:325,997 1000 us settle
QMP_POLL_INTERVAL_US = 200  # backend.h:166; drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1703 200 us
QMP_READY_TIMEOUT_US = 10000  # backend.h:167; drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:38 PHY_INIT_COMPLETE_TIMEOUT
QMP_READY_POLL_COUNT = 50  # derived backend.h:178-179 (10000/200)

# --- GCC / PHY DT resource facts (pinned DTS + GCC driver + clock-rpmh headers) ---
# Controller clocks node arch/arm64/boot/dts/qcom/sm8150.dtsi:2066-2114:
#   reg std 0x01d84000/0x2500 (:2069), ICE 0x01d90000/0x8000 (:2070),
#   resets <&gcc GCC_UFS_PHY_BCR> (:2077), clock list (:2082-2101),
#   freq-table-hz (:2102-2111). Macro IDs from
#   include/dt-bindings/clock/qcom,gcc-sm8150.h and include/dt-bindings/clock/qcom,rpmh.h:9.
UFS_CONTROLLER_DT_CLOCKS = (
    # (clock-name, macro name, macro id, dt line, gcc CBCR branch offset, freq max Hz or 0)
    ("core_clk", "GCC_UFS_PHY_AXI_CLK", 157, 2093, 0x77010, 300000000),  # gcc-sm8150.h:167; board.toml:978
    ("bus_aggr_clk", "GCC_AGGRE_UFS_PHY_AXI_CLK", 3, 2094, 0x770C0, 0),  # gcc-sm8150.h:13; board.toml:990
    ("iface_clk", "GCC_UFS_PHY_AHB_CLK", 156, 2095, 0x77014, 0),  # gcc-sm8150.h:166; board.toml:1002
    ("core_clk_unipro", "GCC_UFS_PHY_UNIPRO_CORE_CLK", 169, 2096, 0x77058, 300000000),  # gcc-sm8150.h:179; board.toml:1014
    ("ref_clk", "RPMH_CXO_CLK", 0, 2097, None, 0),  # qcom,rpmh.h:9 (rpmhcc CXO id 0, not GCC CBCR)
    ("tx_lane0_sync_clk", "GCC_UFS_PHY_TX_SYMBOL_0_CLK", 168, 2098, 0x77018, 0),  # gcc-sm8150.h:178; board.toml:1026
    ("rx_lane0_sync_clk", "GCC_UFS_PHY_RX_SYMBOL_0_CLK", 166, 2099, 0x7701C, 0),  # gcc-sm8150.h:176; board.toml:1038
    ("rx_lane1_sync_clk", "GCC_UFS_PHY_RX_SYMBOL_1_CLK", 167, 2100, 0x770AC, 0),  # gcc-sm8150.h:177; board.toml:1050
    ("ice_core_clk", "GCC_UFS_PHY_ICE_CORE_CLK", 160, 2101, 0x7705C, 300000000),  # gcc-sm8150.h:170; board.toml:1062
)
# PHY node arch/arm64/boot/dts/qcom/sm8150.dtsi:2116-2135 clocks (:2120-2125):
#   ref=<&rpmhcc RPMH_CXO_CLK>, ref_aux=<&gcc GCC_UFS_PHY_PHY_AUX_CLK>,
#   qref=<&gcc GCC_UFS_MEM_CLKREF_CLK>; power-domains=<&gcc UFS_PHY_GDSC> (:2127).
PHY_REF_AUX_CLK = ("ref_aux", "GCC_UFS_PHY_PHY_AUX_CLK", 163, 2121, 0x77090)  # gcc-sm8150.h:173; gcc-sm8150.c:3014-3021
PHY_QREF_CLKREF_CLK = ("qref", "GCC_UFS_MEM_CLKREF_CLK", 155, 2122, 0x8C000)  # gcc-sm8150.h:165; gcc-sm8150.c:2910-2915
PHY_AUX_RCG_CMD_RCGR = 0x77094  # drivers/clk/qcom/gcc-sm8150.c:974 cmd_rcgr offset
PHY_AUX_MAX_RATE_HZ = 19200000  # drivers/clk/qcom/gcc-sm8150.c:313-316 ftbl max 19200000 Hz
CORE_RCG_CMD_RCGR = 0x77020  # board.toml:1182 (core_clk RCG gcc_ufs_phy_axi_clk_src cmd_rcgr)
UNIPRO_RCG_CMD_RCGR = 0x77078  # board.toml:1196 (unipro RCG gcc_ufs_phy_unipro_core_clk_src)
CORE_CLK_TARGET_HZ = 300000000  # sm8150.dtsi:2103,2106 freq-table max; facts.h:192,206 table entry
GCC_UFS_PHY_BCR_REG = 0x77000  # gcc-sm8150.c:3716 [GCC_UFS_PHY_BCR] = {0x77000}; board.toml:1446
GCC_UFS_PHY_BCR_MASK = 0x1  # board.toml:1447 reset_mask; drivers/clk/qcom/reset.c:34-36 bit mask
UFS_PHY_GDSC_ID = 3  # include/dt-bindings/clock/qcom,gcc-sm8150.h:250 #define UFS_PHY_GDSC 3
UFS_PHY_GDSC_GDSCR_OFFSET = 0x77004  # drivers/clk/qcom/gcc-sm8150.c:3442-3443 .gdscr = 0x77004
GDSC_PWR_ON_MASK = 0x80000000  # drivers/clk/qcom/gdsc.c:20 PWR_ON_MASK = BIT(31)
RPMH_CXO_HZ = 19200000  # drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh.c:947 XO_BOARD_HZ(38400000)/DIV(2)

# Linux reference-only device-init bounds (NOT currently implemented by repo driver;
# used by PROPOSED profile and labeled accordingly in docs/ufs-init-sequence-analysis.md):
FDEVICEINIT_TIMEOUT_MS = 1500  # drivers/ufs/core/ufshcd.c:102 FDEVICEINIT_COMPL_TIMEOUT
FDEVICEINIT_POLL_INTERVAL_US = 500  # drivers/ufs/core/ufshcd.c:4719 usleep_range(500, 1000) lower bound
QUERY_FLAG_IDN_FDEVICEINIT = 0x1  # include/ufs/ufs.h:132 QUERY_FLAG_IDN_FDEVICEINIT
NOP_OUT_TIMEOUT_MS = 50  # drivers/ufs/core/ufshcd.c:61 NOP_OUT_TIMEOUT (msecs)

# QMP v4 table counts from sm8150_ufs_backend.h:212,223,228,232,247,256,262 and
# drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:460-573 (sm8150 tables).
QMP_SERDES_COUNT = 24  # header :212 SM8150_UFS_QMP_SERDES_COUNT (phy :460-485)
QMP_TX_COUNT = 6  # header :223 SM8150_UFS_QMP_TX_COUNT (phy :491-498)
QMP_HS_G4_TX_COUNT = 1  # header :228 SM8150_UFS_QMP_HS_G4_TX_COUNT (phy :500-502)
QMP_RX_COUNT = 34  # header :232 SM8150_UFS_QMP_RX_COUNT (phy :504-539)
QMP_HS_G4_RX_COUNT = 16  # header :247 SM8150_UFS_QMP_HS_G4_RX_COUNT (phy :541-558)
QMP_PCS_COUNT = 7  # header :256 SM8150_UFS_QMP_PCS_COUNT (phy :560-568)
QMP_HS_G4_PCS_COUNT = 2  # header :262 SM8150_UFS_QMP_HS_G4_PCS_COUNT (phy :570-573)
# QMP block offsets (backend.h:138-143; drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1053-1060):
QMP_LANE_BLOCK_OFFSETS = {
    "serdes": 0x0,  # backend.h:138
    "tx0": 0x400,  # backend.h:140
    "rx0": 0x600,  # backend.h:141
    "tx1": 0x800,  # backend.h:142
    "rx1": 0xA00,  # backend.h:143
    "pcs": 0xC00,  # backend.h:139
}
QMP_PCS_READY_REG_OFFSET = 0xC00 + 0x180  # backend.h:139,147 (PCS offset + PCS_READY_STATUS_OFFSET 0x180)
QMP_PCS_READY_MASK = 0x1  # backend.h:151

# Simulated initial CAPABILITIES value with nutrs=32 and nutmrs=8:
# low 5 bits mask MASK_TRANSFER_REQ_SLOTS=0x1F -> (0x1F)+1=32, bits 18:16 = 7 -> (7&0x7)+1=8
# (sm8150_ufs_backend.c:657-663, backend.h:114-115; include/ufs/ufshci.h:71,74).
SIM_CAP_NUTRS_NUTMRS_BASE = 0x0007001F

# Phases mirror root_mount_internal return-code stages in sm8150_ufs_root.c:
#   map -> status 1 (:163-168), power_clock -> status 2 (:173-175),
#   backend_init/write_gate -> status 3 (:198-208), mount -> status 4 (:210-215),
#   runtime_io -> not a mount-return code (None).
PHASE_ROOT_STATUS = {
    "map": 1,
    "power_clock": 2,
    "backend_init": 3,
    "write_gate": 3,
    "mount": 4,
    "runtime_io": None,
}

STEP_PHASE = {
    "map_mmio": "map",
    "clock_vote": "power_clock",
    "gdsc_power": "power_clock",
    "regulator_rails": "power_clock",
    "cxo_vote": "power_clock",
    "core_rcg_rate": "power_clock",
    "core_clock_vote": "power_clock",
    "phy_aux_clkref_vote": "power_clock",
    "core_reset": "backend_init",
    "phy_init": "backend_init",
    "unipro_mode": "backend_init",
    "lane_symbol_vote": "backend_init",
    "read_caps": "backend_init",
    "dma_alloc": "backend_init",
    "dma_guard_64as": "backend_init",
    "hce_enable": "backend_init",
    "link_startup": "backend_init",
    "make_operational": "backend_init",
    "device_init": "backend_init",
    "lba_read": "runtime_io",
    "write_unlock": "write_gate",
    "lba_write": "runtime_io",
    "mount_ro": "mount",
}

STEP_ERROR_CODE = {
    "map_mmio": "ERR_MAP",
    "clock_vote": "ERR_CLOCK",
    "gdsc_power": "ERR_CLOCK",
    "regulator_rails": "ERR_RESET",
    "cxo_vote": "ERR_CLOCK",
    "core_rcg_rate": "ERR_CLOCK",
    "core_clock_vote": "ERR_CLOCK",
    "phy_aux_clkref_vote": "ERR_CLOCK",
    "core_reset": "ERR_RESET",
    "phy_init": "ERR_TIMEOUT",
    "unipro_mode": "ERR_CONTROLLER",
    "lane_symbol_vote": "ERR_CLOCK",
    "read_caps": "ERR_CONTROLLER",
    "dma_alloc": "ERR_DMA",
    "dma_guard_64as": "ERR_DMA",
    "hce_enable": "ERR_CONTROLLER",
    "link_startup": "ERR_TIMEOUT",
    "make_operational": "ERR_CONTROLLER",
    "device_init": "ERR_TIMEOUT",
    "lba_read": "ERR_TRANSPORT",
    "write_unlock": "ERR_WRITE_PROTECTED",
    "lba_write": "ERR_TRANSPORT",
    "mount_ro": "ERR_MOUNT",
}

# Steps executed inside sm8150_ufs_backend_init after a successful dma_alloc where
# the C code explicitly calls state->hw.dma_free before returning on failure
# (sm8150_ufs_backend.c:675,681,690,698,705,713). Runtime lba_read failures do NOT
# free DMA (sm8150_ufs_backend.c:1073-1076).
BACKEND_ALLOC_FAILURE_STEPS = frozenset(
    {"dma_guard_64as", "hce_enable", "link_startup", "make_operational", "device_init"}
)

# Current driver dependency graph (as-is on this branch, for M1 read-only sequence):
# map -> prepare_clocks(9 DT controller clocks) -> backend_init -> lba_read -> mount_ro.
CURRENT_DEPS = {
    "map_mmio": frozenset(),
    "clock_vote": frozenset({"map_mmio"}),
    "core_reset": frozenset({"clock_vote"}),
    "phy_init": frozenset({"core_reset"}),
    "unipro_mode": frozenset({"phy_init"}),
    "read_caps": frozenset({"unipro_mode"}),
    "dma_alloc": frozenset({"read_caps"}),
    "dma_guard_64as": frozenset({"dma_alloc"}),
    "hce_enable": frozenset({"dma_guard_64as"}),
    "link_startup": frozenset({"hce_enable"}),
    "make_operational": frozenset({"link_startup"}),
    "lba_read": frozenset({"make_operational"}),
    "mount_ro": frozenset({"lba_read"}),
    "write_unlock": frozenset({"make_operational"}),
    "lba_write": frozenset({"write_unlock"}),
}

# Proposed M1 minimal power-on model graph (text proposal in report section 3):
# GDSC/rails + CXO + RCG rates + AUX/CLKREF clocks before PHY tables, lane symbol
# clocks after PHY init/unipro (ufs-qcom.c:391 then :430-435), device_init between
# make_operational and initialized=1 so T-M2-20 post-alloc dma_free covers it.
PROPOSED_DEPS = {
    "map_mmio": frozenset(),
    "gdsc_power": frozenset({"map_mmio"}),
    "regulator_rails": frozenset({"map_mmio"}),
    "cxo_vote": frozenset({"map_mmio"}),
    "core_rcg_rate": frozenset({"cxo_vote"}),
    "core_clock_vote": frozenset({"core_rcg_rate", "gdsc_power"}),
    "phy_aux_clkref_vote": frozenset({"cxo_vote", "gdsc_power", "regulator_rails"}),
    "core_reset": frozenset({"core_clock_vote"}),
    "phy_init": frozenset({"core_reset", "phy_aux_clkref_vote"}),
    "unipro_mode": frozenset({"phy_init"}),
    "lane_symbol_vote": frozenset({"unipro_mode"}),
    "read_caps": frozenset({"core_clock_vote", "unipro_mode"}),
    "dma_alloc": frozenset({"read_caps"}),
    "dma_guard_64as": frozenset({"dma_alloc"}),
    "hce_enable": frozenset({"dma_guard_64as", "lane_symbol_vote"}),
    "link_startup": frozenset({"hce_enable"}),
    "make_operational": frozenset({"link_startup"}),
    "device_init": frozenset({"make_operational"}),
    "lba_read": frozenset({"device_init"}),
    "mount_ro": frozenset({"lba_read"}),
    "write_unlock": frozenset({"device_init"}),
    "lba_write": frozenset({"write_unlock"}),
}


@dataclass(frozen=True)
class ModelEnv:
    fail_steps: frozenset[str] = frozenset()
    # Mutation-only knob: treat these steps' failure as success and continue.
    ignore_failed_steps: frozenset[str] = frozenset()
    cap_64as: bool = True
    dma_pa: int = 0x80000000  # arbitrary mock physical address <4 GiB (aligned)
    dma_va: int = 0x40000000  # arbitrary mock virtual address (aligned)
    dma_alloc_fails: bool = False
    dma_flush_fails: bool = False
    hce_stuck: bool = False
    uic_result: int = 0
    device_present: bool = True
    doorbell_stuck: bool = False
    device_init_stuck: bool = False
    whitelist_ok: bool = True
    # Mutation-only knob (default True in both reference models): CAP_64AS check toggle.
    enforce_cap64as: bool = True


@dataclass(frozen=True)
class ModelOutcome:
    ok: bool
    completed: frozenset
    failed_step: str | None
    error: str | None
    root_status: int | None
    dma_free_calls: int
    initialized: bool
    write_unlocked: bool
    backend_writable: bool


class SequenceRejectedError(Exception):
    pass


def require_valid(outcome: ModelOutcome) -> ModelOutcome:
    if not outcome.ok:
        raise SequenceRejectedError(
            f"sequence rejected at {outcome.failed_step}: {outcome.error}"
        )
    return outcome


def compute_root_status(
    ok: bool,
    completed: frozenset,
    failed_step: str | None,
    error: str | None,
) -> int | None:
    if ok:
        return 0 if "mount_ro" in completed else None
    if failed_step is None or error == "ERR_SEQUENCE_ORDER":
        return None
    phase = STEP_PHASE[failed_step]
    return PHASE_ROOT_STATUS[phase]


def topo_order(done: frozenset, deps: dict) -> list:
    """Deterministic topological ordering of a dependency-closed step subset."""
    remaining = set(done)
    ordered = []
    while remaining:
        ready = sorted(s for s in remaining if deps[s] <= (done - remaining))
        if not ready:
            raise ValueError("done set is not dependency-closed")
        for s in ready:
            ordered.append(s)
            remaining.discard(s)
    return ordered


class ClosedFormValidator:
    """Model A: pure set-algebra dependency validator (no register simulation).

    Uses closed-form subset predicates over frozensets and arithmetic bounds.
    """

    def __init__(self, deps: dict, backend_last_step: str):
        self.deps = {k: frozenset(v) for k, v in deps.items()}
        self.backend_last_step = backend_last_step

    def is_dependency_closed(self, done) -> bool:
        done_set = frozenset(done)
        return all(s in self.deps and self.deps[s] <= done_set for s in done_set)

    def next_executable(self, done) -> frozenset:
        done_set = frozenset(done)
        return frozenset(
            s for s, reqs in self.deps.items()
            if s not in done_set and reqs <= done_set
        )

    def validate_sequence(self, steps, env: ModelEnv) -> ModelOutcome:
        done = frozenset()
        ordered_completed = []
        dma_owned = False
        write_unlocked = False
        backend_writable = False
        initialized = False

        def outcome(ok, failed_step, error, dma_frees, init_flag, wu_flag, bw_flag):
            frozen_done = frozenset(ordered_completed)
            return ModelOutcome(
                ok=ok,
                completed=frozen_done,
                failed_step=failed_step,
                error=error,
                root_status=compute_root_status(ok, frozen_done, failed_step, error),
                dma_free_calls=dma_frees,
                initialized=init_flag,
                write_unlocked=wu_flag,
                backend_writable=bw_flag,
            )

        for step in steps:
            # Closed-form legality predicates over step sets.
            known = step in self.deps
            already_done = step in done
            missing_reqs = (self.deps.get(step, frozenset()) - done)
            if not known or already_done or len(missing_reqs) != 0:
                return outcome(False, step, "ERR_SEQUENCE_ORDER", 0, initialized,
                               write_unlocked, backend_writable)

            # Determine failure and state delta purely from formulas/sets.
            failed = False
            error = None
            dma_frees = 0

            if step in env.fail_steps and step not in env.ignore_failed_steps:
                failed = True
                error = STEP_ERROR_CODE[step]

            if step == "dma_alloc" and not failed:
                alloc_bad = env.dma_alloc_fails or env.dma_pa == 0 or env.dma_va == 0
                if alloc_bad and step not in env.ignore_failed_steps:
                    failed, error = True, "ERR_DMA"
            elif step == "dma_guard_64as":
                align_mask = UTRL_ALIGN - 1
                cap_64as_set = bool(env.cap_64as)
                dma_bad = (
                    ((env.dma_va & align_mask) != 0)
                    or ((env.dma_pa & align_mask) != 0)
                    or (env.dma_pa > UINT64_MAX - DMA_SIZE)
                    or (
                        env.enforce_cap64as
                        and not cap_64as_set
                        and (env.dma_pa + DMA_SIZE - 1) > UINT32_MAX
                    )
                    or env.dma_flush_fails
                )
                if dma_bad and step not in env.ignore_failed_steps:
                    failed, error, dma_frees = True, "ERR_DMA", 1
            elif step == "hce_enable" and not failed:
                if env.hce_stuck and step not in env.ignore_failed_steps:
                    failed, error, dma_frees = True, "ERR_CONTROLLER", 1
            elif step == "link_startup" and not failed:
                if step in env.ignore_failed_steps:
                    pass
                elif env.uic_result != 0:
                    failed, error = True, "ERR_UIC"
                elif not env.device_present:
                    failed, error = True, "ERR_CONTROLLER"
            elif step == "device_init" and not failed:
                if env.device_init_stuck and step not in env.ignore_failed_steps:
                    failed, error = True, "ERR_TIMEOUT"
            elif step in ("lba_read", "lba_write"):
                # Runtime I/O: backend-level initialized/write-lock/doorbell check.
                if not failed:
                    if not initialized or not dma_owned:
                        failed, error = True, "ERR_NOT_INITIALIZED"
                    elif step == "lba_write" and not (write_unlocked and backend_writable):
                        failed, error = True, "ERR_WRITE_PROTECTED"
                    elif env.doorbell_stuck and step not in env.ignore_failed_steps:
                        failed, error = True, "ERR_TRANSPORT"
            elif step == "write_unlock" and not failed:
                if not env.whitelist_ok and step not in env.ignore_failed_steps:
                    failed, error = True, "ERR_WRITE_PROTECTED"

            if failed:
                if step in BACKEND_ALLOC_FAILURE_STEPS:
                    # Post-alloc init failures release DMA exactly once via dma_free.
                    dma_frees = 1 if dma_owned else 0
                if step in ("write_unlock", "mount_ro"):
                    # root_reset_state() on unlock/mount failure clears state, no DMA free.
                    return outcome(False, step, error, 0, False, False, False)
                return outcome(False, step, error, dma_frees, initialized,
                               write_unlocked, backend_writable)

            # Success state updates (closed-form set membership updates).
            ordered_completed.append(step)
            done = frozenset(ordered_completed)
            if step == "dma_alloc":
                dma_owned = True
            elif step == "write_unlock":
                write_unlocked = True
                backend_writable = True
            elif step == self.backend_last_step:
                initialized = True

        return outcome(True, None, None, 0, initialized, write_unlocked, backend_writable)


class ReplayModel:
    """Model B: sequential replay reference machine with simulated registers."""

    def __init__(self, deps: dict, backend_last_step: str):
        self.deps = {k: frozenset(v) for k, v in deps.items()}
        self.backend_last_step = backend_last_step

    def run_sequence(self, steps, env: ModelEnv) -> ModelOutcome:
        self.done = set()
        self.ordered_completed = []
        self.regs = {
            REG_CAPABILITIES: 0,
            REG_IS: 0,
            REG_IE: 0,
            REG_HCS: 0,
            REG_HCE: 0,
            REG_UTRLBA: 0,
            REG_UTRLBA_H: 0,
            REG_DOORBELL: 0,
            REG_UTRLRSR: 0,
            REG_UTMRLBA: 0,
            REG_UTMRLRSR: 0,
            REG_UIC_COMMAND: 0,
            REG_UIC_ARG2: 0,
            REG_VENDOR_CFG1: 0,
        }
        self.gcc_cbcr = {}
        self.rcg_hz = {}
        self.gdscr = 0
        self.gcc_bcr = 0
        self.mapped = False
        self.dma_va = None
        self.dma_pa = 0
        self.dma_free_calls = 0
        self.initialized = False
        self.in_backend_init = False
        self.device_init_done = False
        self.write_unlocked = False
        self.backend_writable = False

        for step in steps:
            if not self._admissible(step):
                return self._outcome(False, step, "ERR_SEQUENCE_ORDER")
            result = self._execute(step, env)
            if result is not None:
                return self._outcome(False, step, result)
            self.ordered_completed.append(step)
            self.done.add(step)

        return self._outcome(True, None, None)

    def _admissible(self, step) -> bool:
        if step not in self.deps:
            return False
        if step in self.done:
            return False
        for req in self.deps[step]:
            if req not in self.done:
                return False
        return True

    def _outcome(self, ok, failed_step, error) -> ModelOutcome:
        frozen_done = frozenset(self.ordered_completed)
        return ModelOutcome(
            ok=ok,
            completed=frozen_done,
            failed_step=failed_step,
            error=error,
            root_status=compute_root_status(ok, frozen_done, failed_step, error),
            dma_free_calls=self.dma_free_calls,
            initialized=self.initialized,
            write_unlocked=self.write_unlocked,
            backend_writable=self.backend_writable,
        )

    def _release_dma(self):
        # Mirrors dma_free callback contract: exact allocation released once.
        if self.dma_va is not None:
            self.dma_va = None
            self.dma_pa = 0
            self.dma_free_calls += 1

    def _backend_failure(self, code, env: ModelEnv, step: str):
        if step in env.ignore_failed_steps:
            return None
        self._release_dma()
        return code

    def _root_reset_state(self):
        # root_reset_state() calls deinit that only clears state (no DMA release):
        # sm8150_ufs_root.c:32-41, sm8150_ufs_backend.c:721-726.
        self.initialized = False
        self.write_unlocked = False
        self.backend_writable = False

    def _execute(self, step: str, env: ModelEnv):
        # Returns None on success or an error code string on failure (caller aborts).
        injected_fail = step in env.fail_steps and step not in env.ignore_failed_steps

        if step == "map_mmio":
            if injected_fail:
                return "ERR_MAP"
            self.mapped = True
            return None

        if step in ("clock_vote", "core_clock_vote"):
            if injected_fail:
                return "ERR_CLOCK"
            for _, _, _, _, cbcr_off, _ in UFS_CONTROLLER_DT_CLOCKS:
                if cbcr_off is not None:
                    self.gcc_cbcr[cbcr_off] = self.gcc_cbcr.get(cbcr_off, 0) | 0x1
            return None

        if step == "cxo_vote":
            if injected_fail:
                return "ERR_CLOCK"
            self.rcg_hz[CORE_RCG_CMD_RCGR] = self.rcg_hz.get(CORE_RCG_CMD_RCGR, 0)  # RSC vote marker
            self.rcg_hz["rpmh_cxo"] = RPMH_CXO_HZ
            return None

        if step == "core_rcg_rate":
            if injected_fail:
                return "ERR_CLOCK"
            self.rcg_hz[CORE_RCG_CMD_RCGR] = CORE_CLK_TARGET_HZ
            self.rcg_hz[UNIPRO_RCG_CMD_RCGR] = CORE_CLK_TARGET_HZ
            return None

        if step == "phy_aux_clkref_vote":
            if injected_fail:
                return "ERR_CLOCK"
            for _, _, _, _, cbcr_off in (PHY_REF_AUX_CLK, PHY_QREF_CLKREF_CLK):
                self.gcc_cbcr[cbcr_off] = self.gcc_cbcr.get(cbcr_off, 0) | 0x1
            return None

        if step == "lane_symbol_vote":
            if injected_fail:
                return "ERR_CLOCK"
            for name in ("tx_lane0_sync_clk", "rx_lane0_sync_clk", "rx_lane1_sync_clk"):
                entry = next(c for c in UFS_CONTROLLER_DT_CLOCKS if c[0] == name)
                cbcr_off = entry[4]
                self.gcc_cbcr[cbcr_off] = self.gcc_cbcr.get(cbcr_off, 0) | 0x1
            return None

        if step in ("gdsc_power", "regulator_rails"):
            if injected_fail:
                return STEP_ERROR_CODE[step]
            if step == "gdsc_power":
                self.gdscr |= GDSC_PWR_ON_MASK
            return None

        if step == "core_reset":
            self.in_backend_init = True
            if injected_fail:
                return "ERR_RESET"
            # xnu_reset_core RMW on GCC base + 0x77000 bit 0 with readback
            # (sm8150_ufs_xnu_glue.c:83-104, drivers/clk/qcom/reset.c:25-42).
            self.gcc_bcr |= GCC_UFS_PHY_BCR_MASK
            self.gcc_bcr_readback = self.gcc_bcr
            self.gcc_bcr &= ~GCC_UFS_PHY_BCR_MASK
            self.gcc_bcr_readback = self.gcc_bcr
            self.regs[REG_HCE] = 0
            return None

        if step == "phy_init":
            if injected_fail:
                return self._backend_failure("ERR_TIMEOUT", env, step)
            # Deassert PHY soft reset in VENDOR_CFG1 (sm8150_ufs_backend.c:307-308)
            # and set simulated PCS_READY after SERDES_START (:325-355).
            self.regs[REG_VENDOR_CFG1] &= ~UFS_PHY_SOFT_RESET
            self.pcs_ready = True
            return None

        if step == "unipro_mode":
            if injected_fail:
                return self._backend_failure("ERR_CONTROLLER", env, step)
            self.regs[REG_VENDOR_CFG1] |= QUNIPRO_SEL
            return None

        if step == "read_caps":
            if injected_fail:
                return self._backend_failure("ERR_CONTROLLER", env, step)
            cap = SIM_CAP_NUTRS_NUTMRS_BASE
            if env.cap_64as:
                cap |= CAP_64AS_MASK
            self.regs[REG_CAPABILITIES] = cap
            nutrs = (cap & 0x1F) + 1
            nutmrs = ((cap >> 16) & 0x7) + 1
            if nutrs == 0 or nutrs > 32 or nutmrs == 0 or nutmrs > 8:
                return self._backend_failure("ERR_CONFIG", env, step)
            return None

        if step == "dma_alloc":
            alloc_failed = (
                injected_fail or env.dma_alloc_fails or env.dma_pa == 0 or env.dma_va == 0
            )
            if alloc_failed:
                if step in env.ignore_failed_steps:
                    # Mutant treats failed allocation as owned (unrealistic by design).
                    self.dma_va = env.dma_va or 0x40000000
                    self.dma_pa = env.dma_pa or 0x80000000
                    return None
                # No dma_free when dma_alloc itself failed / NULL / pa==0
                # (sm8150_ufs_backend.c:667-671).
                return "ERR_DMA"
            self.dma_va = env.dma_va
            self.dma_pa = env.dma_pa
            return None

        if step == "dma_guard_64as":
            # Early-return guards matching sm8150_ufs_backend.c:672-694 order.
            align_mask = UTRL_ALIGN - 1
            if (self.dma_va & align_mask) != 0:
                return self._backend_failure("ERR_DMA", env, step)
            if (self.dma_pa & align_mask) != 0:
                return self._backend_failure("ERR_DMA", env, step)
            if self.dma_pa > UINT64_MAX - DMA_SIZE:
                return self._backend_failure("ERR_DMA", env, step)
            cap_now = self.regs[REG_CAPABILITIES]
            if env.enforce_cap64as and (cap_now & CAP_64AS_MASK) == 0:
                if self.dma_pa + DMA_SIZE - 1 > UINT32_MAX:
                    return self._backend_failure("ERR_DMA", env, step)
            if env.dma_flush_fails and step not in env.ignore_failed_steps:
                return self._backend_failure("ERR_DMA", env, step)
            if injected_fail:
                return self._backend_failure("ERR_DMA", env, step)
            return None

        if step == "hce_enable":
            if injected_fail or env.hce_stuck:
                if step in env.ignore_failed_steps:
                    self.regs[REG_HCE] = HCE_ENABLE_BIT
                    return None
                return self._backend_failure("ERR_CONTROLLER", env, step)
            # Write HCE=1 and after 1000us delay controller sets HCE readback=1.
            self.regs[REG_HCE] = HCE_ENABLE_BIT
            return None

        if step == "link_startup":
            if injected_fail:
                return self._backend_failure("ERR_TIMEOUT", env, step)
            self.regs[REG_UIC_COMMAND] = UIC_OPCODE_DME_LINK_STARTUP
            if env.uic_result != 0 and step not in env.ignore_failed_steps:
                self.regs[REG_UIC_ARG2] = env.uic_result
                return self._backend_failure("ERR_UIC", env, step)
            if not env.device_present and step not in env.ignore_failed_steps:
                return self._backend_failure("ERR_CONTROLLER", env, step)
            # Simulate IS UIC_COMMAND_COMPL then W1C ack (:498-518) and HCS bits.
            self.regs[REG_IS] |= IS_UIC_COMMAND_COMPL
            self.regs[REG_IS] = 0
            self.regs[REG_HCS] |= HCS_DEVICE_PRESENT | HCS_UIC_COMMAND_READY
            return None

        if step == "make_operational":
            if injected_fail:
                return self._backend_failure("ERR_CONTROLLER", env, step)
            self.regs[REG_IS] = 0
            self.regs[REG_IE] = 0  # polled mode: interrupts disabled (:551)
            utrl_pa = self.dma_pa + DMA_UTRL_OFFSET
            utmrl_pa = self.dma_pa + DMA_UTMRL_OFFSET
            self.regs[REG_UTRLBA] = utrl_pa & UINT32_MAX
            self.regs[REG_UTRLBA_H] = (utrl_pa >> 32) & UINT32_MAX
            self.regs[REG_UTMRLBA] = utmrl_pa & UINT32_MAX
            self.regs[REG_UTMRLBA_H] = (utmrl_pa >> 32) & UINT32_MAX
            self.regs[REG_HCS] |= HCS_UTRL_READY | HCS_UTMRL_READY
            self.regs[REG_UTMRLRSR] = RUN_STOP_ENABLE
            self.regs[REG_UTRLRSR] = RUN_STOP_ENABLE
            if self.backend_last_step == "make_operational":
                self.initialized = True
                self.in_backend_init = False
            return None

        if step == "device_init":
            # PROPOSED-only step (Linux fDeviceInit/NOP reference bounds):
            # budget = FDEVICEINIT_TIMEOUT_MS * 1000 / FDEVICEINIT_POLL_INTERVAL_US = 3000 polls.
            self.fdeviceinit_poll_budget = (
                FDEVICEINIT_TIMEOUT_MS * 1000 // FDEVICEINIT_POLL_INTERVAL_US
            )
            if injected_fail or env.device_init_stuck:
                if step in env.ignore_failed_steps:
                    self.device_init_done = True
                    self.initialized = True
                    self.in_backend_init = False
                    return None
                return self._backend_failure("ERR_TIMEOUT", env, step)
            # NOP OUT + fDeviceInit clear use UTP slot 0 (requires UTRLRSR=1).
            if (self.regs[REG_UTRLRSR] & RUN_STOP_ENABLE) == 0:
                return self._backend_failure("ERR_TRANSPORT", env, step)
            self.device_init_done = True
            if self.backend_last_step == "device_init":
                self.initialized = True
                self.in_backend_init = False
            return None

        if step == "lba_read":
            # Polled READ(10) backend precondition checks
            # (sm8150_ufs_backend.c:1050-1052 + UTRLRSR run/stop).
            if not self.initialized or self.dma_va is None or (self.regs[REG_UTRLRSR] & 1) == 0:
                return "ERR_NOT_INITIALIZED"
            self.regs[REG_DOORBELL] = 1
            if (injected_fail or env.doorbell_stuck) and step not in env.ignore_failed_steps:
                # Timeout writes UTRLCLR = ~1 (:877-879) and portable read maps any
                # backend failure to ERR_TRANSPORT without freeing DMA
                # (sm8150_ufs.c:424-427, backend.c:1073-1076).
                self.regs[REG_UTRLCLR] = (~1) & UINT32_MAX
                self.regs[REG_DOORBELL] = 0  # host controller clears doorbell slot 0
                return "ERR_TRANSPORT"
            self.regs[REG_DOORBELL] = 0
            return None

        if step == "write_unlock":
            if (injected_fail or not env.whitelist_ok) and step not in env.ignore_failed_steps:
                self._root_reset_state()
                return "ERR_WRITE_PROTECTED"
            self.write_unlocked = True
            self.backend_writable = True
            return None

        if step == "lba_write":
            if not self.initialized or self.dma_va is None:
                return "ERR_NOT_INITIALIZED"
            if not (self.write_unlocked and self.backend_writable):
                return "ERR_WRITE_PROTECTED"
            if (injected_fail or env.doorbell_stuck) and step not in env.ignore_failed_steps:
                self.regs[REG_UTRLCLR] = (~1) & UINT32_MAX
                self.regs[REG_DOORBELL] = 0
                return "ERR_TRANSPORT"
            return None

        if step == "mount_ro":
            if injected_fail:
                self._root_reset_state()
                return "ERR_MOUNT"
            return None

        raise AssertionError(f"unhandled step {step}")


PROFILES = (
    ("current", CURRENT_DEPS, "make_operational"),
    ("proposed", PROPOSED_DEPS, "device_init"),
)


def canonical_topo(deps: dict) -> list:
    # Stable topological order preferring graph definition order.
    done = set()
    out = []
    keys = list(deps.keys())
    while len(out) < len(keys):
        progressed = False
        for k in keys:
            if k not in done and all(r in done for r in deps[k]):
                done.add(k)
                out.append(k)
                progressed = True
        if not progressed:
            raise ValueError("cycle in dependency graph")
    return out


def closure_topo(targets, deps: dict) -> list:
    closure = set(targets)
    frontier = list(targets)
    while frontier:
        cur = frontier.pop()
        for req in deps[cur]:
            if req not in closure:
                closure.add(req)
                frontier.append(req)
    sub_deps = {k: deps[k] for k in deps if k in closure}
    return canonical_topo(sub_deps)


_CROSS_CHECK_COUNT = 0


def cross_check(tc: unittest.TestCase, deps, last_step, steps, env: ModelEnv) -> ModelOutcome:
    global _CROSS_CHECK_COUNT
    _CROSS_CHECK_COUNT += 1
    a = ClosedFormValidator(deps, last_step).validate_sequence(steps, env)
    b_model = ReplayModel(deps, last_step)
    b = b_model.run_sequence(steps, env)
    tc.assertEqual(a, b, f"model mismatch for steps={list(steps)} env={env}\nA={a}\nB={b}")
    if b_model.initialized and a.initialized:
        # Register-level invariants on initialized controller after full success.
        tc.assertEqual(b_model.regs[REG_HCE], HCE_ENABLE_BIT)
        tc.assertEqual(b_model.regs[REG_IE], 0)
        tc.assertEqual(b_model.regs[REG_UTRLRSR], RUN_STOP_ENABLE)
        tc.assertEqual(b_model.regs[REG_UTMRLRSR], RUN_STOP_ENABLE)
        tc.assertEqual(b_model.regs[REG_UTRLBA], (b_model.dma_pa + DMA_UTRL_OFFSET) & UINT32_MAX)
    return a


class UfsInitSequenceModelTests(unittest.TestCase):
    def test_header_constants_match_source_macros(self):
        header = (UFS_DIR / "include" / "sm8150_ufs_backend.h").read_text(encoding="utf-8")

        def define_int(name: str) -> int:
            m = re.search(rf"^#define\s+{re.escape(name)}\s+(0x[0-9A-Fa-f]+|\d+)u?\b", header, re.M)
            self.assertIsNotNone(m, f"missing #define {name} in sm8150_ufs_backend.h")
            return int(m.group(1), 0)

        pairs = {
            "SM8150_UFS_REG_CAPABILITIES": REG_CAPABILITIES,
            "SM8150_UFS_REG_IS": REG_IS,
            "SM8150_UFS_REG_IE": REG_IE,
            "SM8150_UFS_REG_HCS": REG_HCS,
            "SM8150_UFS_REG_HCE": REG_HCE,
            "SM8150_UFS_REG_UTRLBA": REG_UTRLBA,
            "SM8150_UFS_REG_UTRLBA_H": REG_UTRLBA_H,
            "SM8150_UFS_REG_DOORBELL": REG_DOORBELL,
            "SM8150_UFS_REG_UTRLCLR": REG_UTRLCLR,
            "SM8150_UFS_REG_UTRLRSR": REG_UTRLRSR,
            "SM8150_UFS_REG_UTMRLBA": REG_UTMRLBA,
            "SM8150_UFS_REG_UTMRLBA_H": REG_UTMRLBA_H,
            "SM8150_UFS_REG_UTMRLRSR": REG_UTMRLRSR,
            "SM8150_UFS_REG_UIC_COMMAND": REG_UIC_COMMAND,
            "SM8150_UFS_REG_UIC_ARG2": REG_UIC_ARG2,
            "SM8150_UFS_REG_VENDOR_CFG1": REG_VENDOR_CFG1,
            "SM8150_UFS_CAP_64_ADDRESSING": CAP_64AS_MASK,
            "SM8150_UFS_BIT_CONTROLLER_ENABLE": HCE_ENABLE_BIT,
            "SM8150_UFS_BIT_DEVICE_PRESENT": HCS_DEVICE_PRESENT,
            "SM8150_UFS_BIT_UTRL_READY": HCS_UTRL_READY,
            "SM8150_UFS_BIT_UTMRL_READY": HCS_UTMRL_READY,
            "SM8150_UFS_BIT_UIC_COMMAND_READY": HCS_UIC_COMMAND_READY,
            "SM8150_UFS_BIT_IS_UIC_COMMAND_COMPL": IS_UIC_COMMAND_COMPL,
            "SM8150_UFS_UIC_OPCODE_DME_LINK_STARTUP": UIC_OPCODE_DME_LINK_STARTUP,
            "SM8150_UFS_BIT_QUNIPRO_SEL": QUNIPRO_SEL,
            "SM8150_UFS_BIT_UFS_PHY_SOFT_RESET": UFS_PHY_SOFT_RESET,
            "SM8150_UFS_DMA_SIZE": DMA_SIZE,
            "SM8150_UFS_DMA_UTMRL_OFFSET": DMA_UTMRL_OFFSET,
            "SM8150_UFS_UTRL_ALIGN": UTRL_ALIGN,
            "SM8150_UFS_HCE_ENABLE_DELAY_US": HCE_ENABLE_DELAY_US,
            "SM8150_UFS_HCE_DISABLE_POLL_INTERVAL_US": HCE_DISABLE_POLL_INTERVAL_US,
            "SM8150_UFS_HCE_DISABLE_TIMEOUT_MS": HCE_DISABLE_TIMEOUT_MS,
            "SM8150_UFS_HCE_ENABLE_POLL_INTERVAL_US": HCE_ENABLE_POLL_INTERVAL_US,
            "SM8150_UFS_HCE_ENABLE_POLL_COUNT": HCE_ENABLE_POLL_COUNT,
            "SM8150_UFS_HCE_ENABLE_RETRIES": HCE_ENABLE_RETRIES,
            "SM8150_UFS_UIC_TIMEOUT_MS": UIC_TIMEOUT_MS,
            "SM8150_UFS_UIC_POLL_INTERVAL_US": UIC_POLL_INTERVAL_US,
            "SM8150_UFS_CMD_COMPLETE_POLL_INTERVAL_US": CMD_COMPLETE_POLL_INTERVAL_US,
            "SM8150_UFS_CMD_COMPLETE_TIMEOUT_MS": CMD_COMPLETE_TIMEOUT_MS,
            "SM8150_UFS_QMP_RESET_ASSERT_DELAY_US": QMP_RESET_ASSERT_DELAY_US,
            "SM8150_UFS_QMP_RESET_DEASSERT_DELAY_US": QMP_RESET_DEASSERT_DELAY_US,
            "SM8150_UFS_QMP_POLL_INTERVAL_US": QMP_POLL_INTERVAL_US,
            "SM8150_UFS_QMP_READY_TIMEOUT_US": QMP_READY_TIMEOUT_US,
            "SM8150_UFS_QMP_PCS_OFFSET": 0xC00,
            "SM8150_UFS_QMP_PCS_READY_STATUS_OFFSET": 0x180,
            "SM8150_UFS_QMP_PCS_READY_MASK": QMP_PCS_READY_MASK,
        }
        for macro, expected in pairs.items():
            self.assertEqual(define_int(macro), expected, macro)
        # Derived poll-count formulas from header lines 170-179.
        self.assertEqual(HCE_DISABLE_POLL_COUNT,
                         (HCE_DISABLE_TIMEOUT_MS * 1000) // HCE_DISABLE_POLL_INTERVAL_US)
        self.assertEqual(UIC_POLL_COUNT, (UIC_TIMEOUT_MS * 1000) // UIC_POLL_INTERVAL_US)
        self.assertEqual(CMD_COMPLETE_POLL_COUNT,
                         (CMD_COMPLETE_TIMEOUT_MS * 1000) // CMD_COMPLETE_POLL_INTERVAL_US)
        self.assertEqual(QMP_READY_POLL_COUNT, QMP_READY_TIMEOUT_US // QMP_POLL_INTERVAL_US)
        self.assertEqual(define_int("SM8150_UFS_QMP_SERDES_COUNT"), QMP_SERDES_COUNT)
        self.assertEqual(define_int("SM8150_UFS_QMP_TX_COUNT"), QMP_TX_COUNT)
        self.assertEqual(define_int("SM8150_UFS_QMP_HS_G4_TX_COUNT"), QMP_HS_G4_TX_COUNT)
        self.assertEqual(define_int("SM8150_UFS_QMP_RX_COUNT"), QMP_RX_COUNT)
        self.assertEqual(define_int("SM8150_UFS_QMP_HS_G4_RX_COUNT"), QMP_HS_G4_RX_COUNT)
        self.assertEqual(define_int("SM8150_UFS_QMP_PCS_COUNT"), QMP_PCS_COUNT)
        self.assertEqual(define_int("SM8150_UFS_QMP_HS_G4_PCS_COUNT"), QMP_HS_G4_PCS_COUNT)
        self.assertEqual(define_int("SM8150_UFS_QMP_SERDES_OFFSET"), QMP_LANE_BLOCK_OFFSETS["serdes"])
        self.assertEqual(define_int("SM8150_UFS_QMP_PCS_OFFSET"), QMP_LANE_BLOCK_OFFSETS["pcs"])
        self.assertEqual(define_int("SM8150_UFS_QMP_TX_OFFSET"), QMP_LANE_BLOCK_OFFSETS["tx0"])
        self.assertEqual(define_int("SM8150_UFS_QMP_RX_OFFSET"), QMP_LANE_BLOCK_OFFSETS["rx0"])
        self.assertEqual(define_int("SM8150_UFS_QMP_TX2_OFFSET"), QMP_LANE_BLOCK_OFFSETS["tx1"])
        self.assertEqual(define_int("SM8150_UFS_QMP_RX2_OFFSET"), QMP_LANE_BLOCK_OFFSETS["rx1"])
        self.assertEqual(
            QMP_LANE_BLOCK_OFFSETS["pcs"] + define_int("SM8150_UFS_QMP_PCS_READY_STATUS_OFFSET"),
            QMP_PCS_READY_REG_OFFSET,
        )
        self.assertEqual(define_int("SM8150_UFS_RESET_REGISTER"), GCC_UFS_PHY_BCR_REG)
        self.assertEqual(define_int("SM8150_UFS_RESET_MASK"), GCC_UFS_PHY_BCR_MASK)
        self.assertEqual(HCS_STATUS_READY_MASK,
                         HCS_UTRL_READY | HCS_UTMRL_READY | HCS_UIC_COMMAND_READY)

    def test_repo_source_symbols_and_order_exist(self):
        backend_c = (UFS_DIR / "src" / "sm8150_ufs_backend.c").read_text(encoding="utf-8")
        root_c = (UFS_DIR / "src" / "sm8150_ufs_root.c").read_text(encoding="utf-8")
        core_c = (UFS_DIR / "src" / "sm8150_ufs.c").read_text(encoding="utf-8")
        glue_c = (UFS_DIR / "src" / "sm8150_ufs_xnu_glue.c").read_text(encoding="utf-8")
        clk_h = (ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh" / "include" /
                 "sm8150_clock_rpmh.h").read_text(encoding="utf-8")
        manifest = (ROOT / "kernel" / "subsystems" / "storage" / "manifest.toml").read_text(
            encoding="utf-8"
        )

        init_start = backend_c.index("enum sm8150_ufs_backend_status sm8150_ufs_backend_init(")
        init_end = backend_c.index("void sm8150_ufs_backend_deinit(", init_start)
        init_body = backend_c[init_start:init_end]
        anchors = [
            "ufs_reset_sequence(",
            "ufs_phy_init_sequence(",
            "ufs_select_unipro_mode(",
            "SM8150_UFS_REG_CAPABILITIES",
            "dma_alloc(",
            "dma_free(",
            "SM8150_UFS_CAP_64_ADDRESSING",
            "dma_flush(",
            "ufs_hce_enable(",
            "ufs_uic_link_startup(",
            "ufs_make_operational(",
            "state->initialized = 1u;",
        ]
        positions = [init_body.index(a) for a in anchors]
        self.assertEqual(positions, sorted(positions), "backend_init call order drifted")
        self.assertEqual(init_body.count("dma_free("), 6)
        self.assertIn("sm8150_ufs_backend_init", backend_c)
        for fn in ("sm8150_ufs_backend_read_sectors", "sm8150_ufs_backend_write_sectors",
                   "sm8150_ufs_backend_set_writable", "ufs_wait_doorbell",
                   "ufs_uic_link_startup", "SM8150_UFS_REG_DOORBELL", "SM8150_UFS_REG_UTRLCLR"):
            self.assertIn(fn, backend_c, fn)
        self.assertIn("DME_LINK_STARTUP", backend_c)
        # Link startup (UIC) precedes make_operational (UTRLBA programming) in current code.
        self.assertLess(init_body.index("ufs_uic_link_startup("),
                        init_body.index("ufs_make_operational("))

        # Root orchestration: MMIO map before prepare_clocks before sm8150_ufs_init.
        r_start = root_c.index("static int root_mount_internal(")
        r_end = root_c.index("int sm8150_ufs_root_mount(", r_start)
        r_body = root_c[r_start:r_end]
        self.assertLess(r_body.index("root_map("), r_body.index("sm8150_ufs_prepare_clocks()"))
        self.assertLess(r_body.index("sm8150_ufs_prepare_clocks()"),
                        r_body.index("sm8150_ufs_init("))
        self.assertIn("root_state.hw.power_on = NULL;", r_body)
        self.assertIn("dma_free == NULL", r_body)
        self.assertIn("int sm8150_ufs_root_mount(", root_c)
        self.assertIn("sm8150_ufs_mount_root_read_only(", core_c)
        self.assertIn("sm8150_ufs_prepare_clocks(", core_c)
        self.assertIn("sm8150_ufs_unlock_root_writes(", core_c)
        self.assertIn("sm8150_clock_enable(", core_c)
        self.assertIn("sm8150_clock_enable", clk_h)

        # Clock sequence block contains the 9 controller DT clocks only (no PHY AUX/CLKREF).
        clk_seq_start = core_c.index("static const enum sm8150_clock_id ufs_clock_sequence[]")
        clk_seq_end = core_c.index("};", clk_seq_start)
        clk_block = core_c[clk_seq_start:clk_seq_end]
        expected_ids = [
            "SM8150_CLOCK_GCC_UFS_PHY_AXI",
            "SM8150_CLOCK_GCC_AGGRE_UFS_PHY_AXI",
            "SM8150_CLOCK_GCC_UFS_PHY_AHB",
            "SM8150_CLOCK_GCC_UFS_PHY_UNIPRO_CORE",
            "SM8150_CLOCK_RPMH_CXO",
            "SM8150_CLOCK_GCC_UFS_PHY_TX_SYMBOL_0",
            "SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_0",
            "SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_1",
            "SM8150_CLOCK_GCC_UFS_PHY_ICE_CORE",
        ]
        for cid in expected_ids:
            self.assertIn(cid, clk_block)
        self.assertNotIn("CLKREF", clk_block)
        self.assertNotIn("PHY_AUX", clk_block)

        # Current XNU root entry mounts read-write on this branch (core/0005 path).
        self.assertIn("sm8150_ufs_root_mount_read_write(&ops);", glue_c)
        self.assertIn("IOFreeContiguous(va, (uint64_t)size);", glue_c)
        self.assertIn("IOMallocContiguous(", glue_c)
        self.assertIn("delay((int)microseconds);", glue_c)

        self.assertIn("GDSC", manifest)
        self.assertIn("CLKREF", manifest)
        self.assertIn("next_action", manifest)

        # DT clock table facts self-consistency (macro IDs unique, offsets unique).
        ids = [row[2] for row in UFS_CONTROLLER_DT_CLOCKS] + [
            PHY_REF_AUX_CLK[2], PHY_QREF_CLKREF_CLK[2]
        ]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(UFS_CONTROLLER_DT_CLOCKS), 9)
        self.assertEqual(PHY_QREF_CLKREF_CLK[1], "GCC_UFS_MEM_CLKREF_CLK")
        self.assertEqual(PHY_QREF_CLKREF_CLK[4], 0x8C000)
        self.assertEqual(PHY_REF_AUX_CLK[4], 0x77090)
        self.assertEqual(UFS_PHY_GDSC_ID, 3)
        self.assertEqual(UFS_PHY_GDSC_GDSCR_OFFSET, 0x77004)

    def test_canonical_sequences_and_write_lock(self):
        for name, deps, last in PROFILES:
            with self.subTest(profile=name):
                full_ro = closure_topo(("mount_ro",), deps)
                out = cross_check(self, deps, last, full_ro, ModelEnv())
                self.assertTrue(out.ok)
                self.assertIn("lba_read", out.completed)
                self.assertIn("mount_ro", out.completed)
                self.assertTrue(out.initialized)
                self.assertFalse(out.write_unlocked)
                self.assertFalse(out.backend_writable)
                self.assertEqual(out.dma_free_calls, 0)
                self.assertEqual(out.root_status, 0)

                # Without write_unlock prerequisite, write cannot reach lba_write.
                prefix = [s for s in full_ro if s != "mount_ro"]
                self.assertNotIn("write_unlock", prefix)
                seq = prefix + ["lba_write"]
                out_w = cross_check(self, deps, last, seq, ModelEnv())
                self.assertFalse(out_w.ok)
                self.assertEqual(out_w.failed_step, "lba_write")
                self.assertEqual(out_w.error, "ERR_SEQUENCE_ORDER")
                self.assertTrue(out_w.initialized)
                self.assertFalse(out_w.write_unlocked)
                self.assertIsNone(out_w.root_status)
                with self.assertRaises(SequenceRejectedError):
                    require_valid(out_w)

                # Whitelist rejection at write_unlock returns ERR_WRITE_PROTECTED
                # and root_mount_internal fails with status 3 (sm8150_ufs.c:449-453,
                # sm8150_ufs_root.c:204-208), leaving state reset and DMA unfreed.
                w_un = closure_topo(("lba_write",), deps)
                out_un = cross_check(self, deps, last, w_un, ModelEnv(whitelist_ok=False))
                self.assertFalse(out_un.ok)
                self.assertEqual(out_un.failed_step, "write_unlock")
                self.assertEqual(out_un.error, "ERR_WRITE_PROTECTED")
                self.assertEqual(out_un.root_status, 3)
                self.assertFalse(out_un.initialized)
                self.assertNotIn("lba_write", out_un.completed)

                # Explicit write_unlock allows whitelisted write path in model.
                w_seq = closure_topo(("lba_write",), deps)
                out_rw = cross_check(self, deps, last, w_seq, ModelEnv())
                self.assertTrue(out_rw.ok)
                self.assertTrue(out_rw.write_unlocked)

    def test_closed_form_next_executable_and_closed_subsets(self):
        rng = random.Random(0x20270101)
        for name, deps, last in PROFILES:
            with self.subTest(profile=name):
                validator = ClosedFormValidator(deps, last)
                self.assertEqual(validator.next_executable(set()),
                                 frozenset(s for s, r in deps.items() if not r))
                all_steps = list(deps)
                # Exhaustive 2^N check on first 10 steps + random closed sets on full graph.
                subset_pool = all_steps[:10]
                closed_sets = []
                for mask in range(1 << len(subset_pool)):
                    cand = frozenset(subset_pool[i] for i in range(len(subset_pool))
                                     if mask & (1 << i))
                    if validator.is_dependency_closed(cand):
                        closed_sets.append(cand)
                for _ in range(120):
                    order = canonical_topo(deps)
                    keep = set()
                    for s in order:
                        if rng.random() < 0.5:
                            keep.add(s)
                    # Make closed by adding missing deps transitively or dropping dependents.
                    while not validator.is_dependency_closed(keep):
                        keep -= {s for s in keep if not (deps[s] <= keep)}
                    closed_sets.append(frozenset(keep))

                checked_pairs = 0
                for done in closed_sets:
                    expected_next = frozenset(
                        s for s, r in deps.items() if s not in done and r <= done
                    )
                    got_next = validator.next_executable(done)
                    self.assertEqual(got_next, expected_next)
                    self.assertTrue(validator.is_dependency_closed(done))
                    # Cross-check single-step extension admissibility vs ReplayModel
                    # preloaded by replaying a topological order of done.
                    pre_seq = topo_order(done, deps)
                    for cand in sorted(deps):
                        pre_out = cross_check(self, deps, last, pre_seq, ModelEnv())
                        self.assertTrue(pre_out.ok)
                        # Run full sequence pre_seq + [cand] on both models.
                        ext_out = cross_check(self, deps, last, pre_seq + [cand], ModelEnv())
                        expected_ok = cand in expected_next
                        self.assertEqual(ext_out.ok, expected_ok,
                                         f"done={done} cand={cand} ext={ext_out}")
                        checked_pairs += 1
                self.assertGreater(checked_pairs, 1000)

    def test_random_sequences_fault_injection_and_dma_bounds(self):
        rng = random.Random(0x64A54)
        start_count = _CROSS_CHECK_COUNT
        for name, deps, last in PROFILES:
            with self.subTest(profile=name):
                base = canonical_topo(deps)
                all_steps = list(deps)
                hce_seq = closure_topo(("hce_enable",), deps)

                # 1) Failure injection at each canonical step and random fault pairs.
                for step in base:
                    env = ModelEnv(fail_steps=frozenset({step}))
                    cross_check(self, deps, last, base, env)
                for _ in range(80):
                    pair = frozenset(rng.sample(all_steps, 2))
                    cross_check(self, deps, last, base, ModelEnv(fail_steps=pair))

                # 2) Fault-injected failure must stop downstream steps (never continue).
                env_fail_clk = ModelEnv(fail_steps=frozenset({"clock_vote"}))
                out_c = cross_check(self, CURRENT_DEPS, "make_operational",
                                    canonical_topo(CURRENT_DEPS),
                                    env_fail_clk)
                self.assertFalse(out_c.ok)
                self.assertEqual(out_c.failed_step, "clock_vote")
                self.assertEqual(out_c.root_status, 2)
                self.assertNotIn("core_reset", out_c.completed)
                self.assertEqual(out_c.dma_free_calls, 0)

                # Post-alloc init failures release DMA exactly once (T-M2-20 contract).
                for step in sorted(BACKEND_ALLOC_FAILURE_STEPS):
                    if step not in deps:
                        continue
                    out_f = cross_check(self, deps, last, base,
                                        ModelEnv(fail_steps=frozenset({step})))
                    self.assertFalse(out_f.ok)
                    self.assertEqual(out_f.failed_step, step)
                    self.assertEqual(out_f.dma_free_calls, 1)
                    self.assertEqual(out_f.root_status, 3)
                    self.assertFalse(out_f.initialized)

                # 3) DMA allocation/alignment/CAP_64AS boundary matrix.
                dma_cases = [
                    (ModelEnv(cap_64as=False, dma_pa=0x80000000), True, 0),
                    (ModelEnv(cap_64as=False, dma_pa=0x100000000 - DMA_SIZE), True, 0),
                    (ModelEnv(cap_64as=False, dma_pa=0x100000000 - DMA_SIZE + UTRL_ALIGN),
                     False, 1),
                    (ModelEnv(cap_64as=False, dma_pa=0x100000000), False, 1),
                    (ModelEnv(cap_64as=True, dma_pa=0x100000000), True, 0),
                    (ModelEnv(cap_64as=True, dma_pa=UINT64_MAX - DMA_SIZE + 2), False, 1),
                    (ModelEnv(dma_pa=0x80000001), False, 1),  # unaligned -> ERR_DMA
                    (ModelEnv(dma_pa=0), False, 0),  # dma_alloc pa==0 -> no dma_free
                    (ModelEnv(dma_alloc_fails=True), False, 0),  # alloc failure -> no free
                    (ModelEnv(dma_flush_fails=True), False, 1),  # initial flush fail frees
                ]
                for env, expect_read_ok, expected_frees in dma_cases:
                    out_d = cross_check(self, deps, last, hce_seq, env)
                    self.assertEqual(out_d.ok, expect_read_ok, str(env))
                    self.assertEqual(out_d.dma_free_calls, expected_frees, str(env))
                    if not out_d.ok:
                        self.assertIn(out_d.error, ("ERR_DMA",))
                        self.assertEqual(out_d.root_status, 3)

                # 4) Explicit hardware-state fault knobs.
                for env in (
                    ModelEnv(hce_stuck=True),
                    ModelEnv(uic_result=1),
                    ModelEnv(device_present=False),
                    ModelEnv(doorbell_stuck=True),
                    ModelEnv(dma_flush_fails=True),
                ):
                    cross_check(self, deps, last, base, env)
                if name == "proposed":
                    out_dev = cross_check(self, deps, last, base,
                                          ModelEnv(device_init_stuck=True))
                    self.assertFalse(out_dev.ok)
                    self.assertEqual(out_dev.failed_step, "device_init")
                    self.assertEqual(out_dev.dma_free_calls, 1)
                out_mount = cross_check(self, deps, last, base,
                                        ModelEnv(fail_steps=frozenset({"mount_ro"})))
                self.assertEqual(out_mount.root_status, 4)
                self.assertFalse(out_mount.initialized)
                self.assertEqual(out_mount.dma_free_calls, 0)  # root_reset_state no free

                # 5) Random arbitrary (mostly out-of-order/missing/duplicate) sequences.
                for _ in range(500):
                    length = rng.randint(1, len(deps) + 4)
                    seq = [rng.choice(all_steps) for _ in range(length)]
                    cross_check(self, deps, last, seq, ModelEnv())

                # 6) Random topological permutations of closed prefixes (valid orders).
                for _ in range(60):
                    sample = {s for s in base if rng.random() < 0.6}
                    keep = set(sample)
                    frontier = list(keep)
                    while frontier:
                        cur = frontier.pop()
                        for r in deps[cur]:
                            if r not in keep:
                                keep.add(r)
                                frontier.append(r)
                    perm_done = set()
                    seq = []
                    remaining = set(keep)
                    while remaining:
                        ready = sorted(s for s in remaining if deps[s] <= perm_done)
                        pick = rng.choice(ready)
                        seq.append(pick)
                        perm_done.add(pick)
                        remaining.discard(pick)
                    out_t = cross_check(self, deps, last, seq, ModelEnv())
                    self.assertTrue(out_t.ok)
        self.assertGreater(_CROSS_CHECK_COUNT - start_count, 1200)

    def test_mutation_hce_before_clock_and_phy_dependencies(self):
        deps = PROPOSED_DEPS
        last = "device_init"
        base = canonical_topo(deps)
        # Fixed affected input: HCE enable moved immediately after map_mmio, before
        # clock votes, GDSC, reset and PHY initialization.
        seq = ["map_mmio", "hce_enable"] + [s for s in base[1:] if s != "hce_enable"]

        ref_a = ClosedFormValidator(deps, last).validate_sequence(seq, ModelEnv())
        ref_b = ReplayModel(deps, last).run_sequence(seq, ModelEnv())
        self.assertFalse(ref_a.ok)
        self.assertEqual(ref_a, ref_b)
        self.assertEqual(ref_a.failed_step, "hce_enable")
        self.assertEqual(ref_a.error, "ERR_SEQUENCE_ORDER")
        with self.assertRaises(SequenceRejectedError):
            require_valid(ref_a)
        with self.assertRaises(SequenceRejectedError):
            require_valid(ref_b)

        # Mutant dependency table: HCE enable depends only on MMIO mapping.
        mutant_deps = dict(deps)
        mutant_deps["hce_enable"] = frozenset({"map_mmio"})
        mut_a = ClosedFormValidator(mutant_deps, last).validate_sequence(seq, ModelEnv())
        mut_b = ReplayModel(mutant_deps, last).run_sequence(seq, ModelEnv())
        self.assertEqual(mut_a, mut_b)
        self.assertTrue(mut_a.ok, f"mutant unexpectedly rejected: {mut_a}")
        self.assertIn("hce_enable", mut_a.completed)
        self.assertNotEqual(ref_a.completed, mut_a.completed)
        self.assertNotEqual(ref_a, mut_a)

    def test_mutation_skip_link_startup_and_device_init_direct_lba(self):
        deps = PROPOSED_DEPS
        last = "device_init"
        base = closure_topo(("lba_read",), deps)
        # Fixed affected input: read LBA skipping link_startup and device_init.
        prefix = [
            s for s in base
            if s not in ("link_startup", "device_init")
        ]
        self.assertIn("lba_read", prefix)
        self.assertNotIn("link_startup", prefix)
        self.assertNotIn("device_init", prefix)

        ref_a = ClosedFormValidator(deps, last).validate_sequence(prefix, ModelEnv())
        ref_b = ReplayModel(deps, last).run_sequence(prefix, ModelEnv())
        self.assertFalse(ref_a.ok)
        self.assertEqual(ref_a, ref_b)
        self.assertEqual(ref_a.failed_step, "make_operational")
        self.assertNotIn("lba_read", ref_a.completed)
        with self.assertRaises(SequenceRejectedError):
            require_valid(ref_a)

        # Mutant dependency table drops link_startup prerequisite for make_operational
        # and device_init prerequisite for lba_read.
        mutant_deps = dict(deps)
        mutant_deps["make_operational"] = deps["make_operational"] - {"link_startup"}
        mutant_deps["lba_read"] = deps["lba_read"] - {"device_init"}
        mut_a = ClosedFormValidator(mutant_deps, "make_operational").validate_sequence(
            prefix, ModelEnv()
        )
        mut_b = ReplayModel(mutant_deps, "make_operational").run_sequence(prefix, ModelEnv())
        self.assertEqual(mut_a, mut_b)
        self.assertTrue(mut_a.ok, f"mutant unexpectedly rejected: {mut_a}")
        self.assertIn("lba_read", mut_a.completed)
        self.assertNotEqual(ref_a.completed, mut_a.completed)
        self.assertNotEqual(ref_a.ok, mut_a.ok)
        self.assertNotEqual(ref_a, mut_a)

    def test_mutation_clock_vote_failure_ignored_continues_downstream(self):
        deps = CURRENT_DEPS
        last = "make_operational"
        # Fixed affected input ending after read_caps with clock_vote failing.
        seq = ["map_mmio", "clock_vote", "core_reset", "phy_init", "unipro_mode", "read_caps"]
        env = ModelEnv(fail_steps=frozenset({"clock_vote"}))

        ref_a = ClosedFormValidator(deps, last).validate_sequence(seq, env)
        ref_b = ReplayModel(deps, last).run_sequence(seq, env)
        self.assertEqual(ref_a, ref_b)
        self.assertFalse(ref_a.ok)
        self.assertEqual(ref_a.failed_step, "clock_vote")
        self.assertEqual(ref_a.error, "ERR_CLOCK")
        self.assertEqual(ref_a.root_status, 2)
        self.assertEqual(ref_a.completed, frozenset({"map_mmio"}))
        for downstream in ("core_reset", "phy_init", "unipro_mode", "read_caps"):
            self.assertNotIn(downstream, ref_a.completed)
        with self.assertRaises(SequenceRejectedError):
            require_valid(ref_a)

        # Mutant environment treats clock_vote failure as success.
        mut_env = replace(env, ignore_failed_steps=frozenset({"clock_vote"}))
        mut_a = ClosedFormValidator(deps, last).validate_sequence(seq, mut_env)
        mut_b = ReplayModel(deps, last).run_sequence(seq, mut_env)
        self.assertEqual(mut_a, mut_b)
        self.assertTrue(mut_a.ok)
        self.assertIn("clock_vote", mut_a.completed)
        self.assertIn("read_caps", mut_a.completed)
        self.assertNotEqual(ref_a.completed, mut_a.completed)
        self.assertNotEqual(ref_a.ok, mut_a.ok)
        self.assertNotEqual(ref_a, mut_a)

    def test_mutation_cap64as_guard_removed_allows_high_dma(self):
        deps = CURRENT_DEPS
        last = "make_operational"
        seq = closure_topo(("link_startup",), deps)
        # Fixed affected input: CAP_64AS=0 with DMA block at 4 GiB (>= 4 GiB).
        env_mutant = ModelEnv(cap_64as=False, dma_pa=0x100000000, enforce_cap64as=False)
        env_ref = replace(env_mutant, enforce_cap64as=True)

        ref_a = ClosedFormValidator(deps, last).validate_sequence(seq, env_ref)
        ref_b = ReplayModel(deps, last).run_sequence(seq, env_ref)
        self.assertEqual(ref_a, ref_b)
        self.assertFalse(ref_a.ok)
        self.assertEqual(ref_a.failed_step, "dma_guard_64as")
        self.assertEqual(ref_a.error, "ERR_DMA")
        self.assertEqual(ref_a.dma_free_calls, 1)
        self.assertNotIn("hce_enable", ref_a.completed)
        with self.assertRaises(SequenceRejectedError):
            require_valid(ref_b)

        mut_a = ClosedFormValidator(deps, last).validate_sequence(seq, env_mutant)
        mut_b = ReplayModel(deps, last).run_sequence(seq, env_mutant)
        self.assertEqual(mut_a, mut_b)
        self.assertTrue(mut_a.ok)
        self.assertIn("link_startup", mut_a.completed)
        self.assertEqual(mut_a.dma_free_calls, 0)
        self.assertNotEqual(ref_a.completed, mut_a.completed)
        self.assertNotEqual(ref_a, mut_a)


if __name__ == "__main__":
    unittest.main()
