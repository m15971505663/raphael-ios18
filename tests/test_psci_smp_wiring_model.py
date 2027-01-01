# SPDX-License-Identifier: BSD-2-Clause-Patent
"""T-M1-PRE-05 host-only double-model tests for PSCI CPU_ON and XNU SMP wiring.

Pure stdlib unittest; no network, no device, no external ADT files read.
Pinned XNU commit: d4514f0bc1d3f944c22d92e68b646ac3fb40d452 (xnu-11215.81.4,
pins/xnu.toml:19). Paths without a repo prefix below are relative to that pin.
"""

import struct
import unittest

# --- PSCI / SMC constants ---------------------------------------------------
# sm8150_cpu.h = drivers/soc/sm8150/cpu/include/sm8150_cpu.h.
PSCI_FN_VERSION = 0x84000000  # sm8150_cpu.h:76 (32-bit convention, bit30=0).
PSCI_FN_CPU_ON = 0xC4000003  # sm8150_cpu.h:77 (64-bit FN64 convention, bit30=1).
PSCI_FN_AFFINITY_INFO = 0xC4000004  # sm8150_cpu.h:78 (64-bit FN64).
PSCI_FN_SYSTEM_OFF = 0x84000008  # sm8150_cpu.h:79.
PSCI_FN_SYSTEM_RESET = 0x84000009  # sm8150_cpu.h:80.
# Bit31 fast-call marker plus PSCI service byte 0x84/0xC4 and bit30 64-bit flag;
# bit positions verified arithmetically from the five values at sm8150_cpu.h:76-80.
SMC_FAST_BIT31 = 1 << 31
SMC64_BIT30 = 1 << 30
PSCI_BITS27_24 = 0x04
PSCI_FN_NUM_MASK = 0xFFFF

# PSCI return codes and affinity states (sm8150_cpu.h:87-101, include/uapi/linux/psci.h:89-92,125-135).
PSCI_RET_SUCCESS = 0
PSCI_RET_NOT_SUPPORTED = -1
PSCI_RET_INVALID_PARAMS = -2
PSCI_RET_ALREADY_ON = -4
PSCI_RET_ON_PENDING = -5
PSCI_RET_INVALID_ADDRESS = -9
PSCI_AFFINITY_ON = 0
PSCI_AFFINITY_OFF = 1
PSCI_AFFINITY_ON_PENDING = 2

# --- Topology / MPIDR constants --------------------------------------------
SM8150_CORE_COUNT = 8  # boards/raphael/board.toml:1249; MAX_CPUS=8 board_config.h:254 (core/0001 applied).
# boards/raphael/board.toml:1273,1282,1291,1300,1309,1318,1327,1336 and
# sm8150_cpu_facts.h:6,11,16,21,26,31,36,41 (SM8150 puts core id in MPIDR AFF1, AFF0=0).
SM8150_CPU_MPIDRS = (
    0x000,
    0x100,
    0x200,
    0x300,
    0x400,
    0x500,
    0x600,
    0x700,
)
# Explicit measured/transcribed 4-byte ADT `reg` byte patterns (LE uint32).
# Provenance: boot/adt/adtlib.py:307-310 packs `struct.pack("<I", mpidr)` preserving
# the 4-byte template width at adtlib.py:439; cpu1 bytes are 00 01 00 00 -> LE uint32
# 0x00000100 (matches board.toml:1282 mpidr = "0x100"), NOT big-endian 0x00010000
# and NOT AFF0=1. Tests use these constants only and never read private ADT files.
ADT_REG_BYTES_CPU0 = (0x00, 0x00, 0x00, 0x00)
ADT_REG_BYTES_CPU1 = (0x00, 0x01, 0x00, 0x00)
ADT_REG_BYTES_CPU2 = (0x00, 0x02, 0x00, 0x00)
ADT_REG_BYTES_CPU3 = (0x00, 0x03, 0x00, 0x00)
ADT_REG_BYTES_CPU4 = (0x00, 0x04, 0x00, 0x00)
ADT_REG_BYTES_CPU5 = (0x00, 0x05, 0x00, 0x00)
ADT_REG_BYTES_CPU6 = (0x00, 0x06, 0x00, 0x00)
ADT_REG_BYTES_CPU7 = (0x00, 0x07, 0x00, 0x00)
ADT_REG_BYTES_ALL = (
    ADT_REG_BYTES_CPU0,
    ADT_REG_BYTES_CPU1,
    ADT_REG_BYTES_CPU2,
    ADT_REG_BYTES_CPU3,
    ADT_REG_BYTES_CPU4,
    ADT_REG_BYTES_CPU5,
    ADT_REG_BYTES_CPU6,
    ADT_REG_BYTES_CPU7,
)

# osfmk/arm64/proc_reg.h:949-954 MPIDR_AFF0_SHIFT/MASK and MPIDR_AFF1_SHIFT/MASK.
MPIDR_AFF0_SHIFT = 0
MPIDR_AFF0_MASK = 0xFF
MPIDR_AFF1_SHIFT = 8
MPIDR_AFF1_WIDTH_MASK = 0xFF
MPIDR_AFF1_MASK = MPIDR_AFF1_WIDTH_MASK << MPIDR_AFF1_SHIFT  # 0xFF00 (proc_reg.h:954).
# osfmk/arm64/machine_routines.c:1385: phys_id &= MPIDR_AFF1_MASK | MPIDR_AFF0_MASK.
ML_PHYS_ID_MASK = MPIDR_AFF1_MASK | MPIDR_AFF0_MASK  # 0xFFFF.
# osfmk/arm64/start.s:147 (`and x0, x15, #0xFFFF`) when HAS_CLUSTER=1, vs :149
# (`and x0, x15, #0xFF`) when HAS_CLUSTER is undefined. RAPHAEL.h:45-59 and
# board_config.h:240-257 (core/0001 applied) do NOT define HAS_CLUSTER.
RESET_VECTOR_AFF_MASK_HAS_CLUSTER = 0xFFFF
RESET_VECTOR_AFF_MASK_NO_CLUSTER = 0xFF

# --- Entry / context / stack layout constants -------------------------------
# A64 instruction alignment: start.s:298,305 `.align 2` (4 bytes); 4-byte entry
# alignment check pattern also at boot/device/layout.py:627 (`entry_offset & 3`).
CPU_ON_ENTRY_ALIGN_BYTES = 4
# AAPCS64 requires SP % 16 == 0; XNU exception path pushes 16-byte pairs
# (`stp x0, x1, [sp, #-16]!`, osfmk/arm64/locore.s:502) and boot stacks start in a
# section aligned `.align 14` (16 KiB, osfmk/arm/data.s:44, excepstack_top :67-68).
STACK_ALIGN_BYTES = 16

# SMC x0..x3 64-bit register slot byte offsets (sm8150_cpu_backend.h:50-52:
# x0=function_id, x1=arg0, x2=arg1, x3=arg2; sm8150_cpu_backend.c:31-34).
SMC_X0_OFFSET = 0
SMC_X1_OFFSET = 8
SMC_X2_OFFSET = 16
SMC_X3_OFFSET = 24
SMC_REG_STRIDE = 8
SMC_REGISTERS_TOTAL = 8  # x0..x7, with x4..x7 zeroed (sm8150_cpu_backend.h:50-51).

# CpuDataEntries element layout: {void *cpu_data_paddr; cpu_data_t *cpu_data_vaddr;}
# (osfmk/arm/cpu_data_internal.h:72-74, genassym.c:340-341) and stride 16 at
# start.s:152 (`MAX_CPUS * 16`) and :160 (`add x1, x1, #16`).
CPU_DATA_ENTRY_PADDR_OFF = 0
CPU_DATA_ENTRY_VADDR_OFF = 8
CPU_DATA_ENTRY_STRIDE = 16

# KVA/PA fixture window (synthetic slide, sources for bases/slide math):
# board.toml:128 dram_base = "0x80000000", board.toml:55 xnu_owned_size = "0xbe000000";
# KVA base geometry docs/PRE-MORTEM.md:48 (xnu_virt_base=0xfffffe0006000000);
# VA->PA formula `va - virtBase + physBase` at osfmk/arm64/start.s:795-797 and
# ml_static_vtop at osfmk/arm64/arm_vm_init.c:420-431.
MODEL_PHYS_BASE = 0x80000000
MODEL_PHYS_SIZE = 0xBE000000
MODEL_VIRT_BASE = 0xFFFFFE0006000000


def is_valid_entry_pa(entry_pa):
    """Non-zero, uint64 and 4-byte aligned physical entry (sm8150_cpu.c:302,326; start.s:298)."""
    return (
        isinstance(entry_pa, int)
        and 0 < entry_pa < (1 << 64)
        and entry_pa % CPU_ON_ENTRY_ALIGN_BYTES == 0
    )


def is_stack_16_aligned(sp):
    """AAPCS64 SP alignment check (16-byte boundary, non-zero)."""
    return isinstance(sp, int) and sp > 0 and sp % STACK_ALIGN_BYTES == 0


def phys_window_contains(pa):
    """Model PA membership in [physBase, physBase + memSize) (start.s:482-484,591-619)."""
    return MODEL_PHYS_BASE <= pa < (MODEL_PHYS_BASE + MODEL_PHYS_SIZE)


def kva_to_pa_linear(kva):
    """Model start.s:796-797 `x0 - x22 + x23` linear conversion for in-window KVA."""
    if not (MODEL_VIRT_BASE <= kva < MODEL_VIRT_BASE + MODEL_PHYS_SIZE):
        raise ValueError("KVA outside modeled kernel linear window")
    return kva - MODEL_VIRT_BASE + MODEL_PHYS_BASE


# --- Model family 1: SMC function id and CPU_ON parameter packing ------------

def encode_psci_function_id_closed(func_num, smc64=True):
    """Closed-form bit arithmetic for PSCI function id (32-bit vs 64-bit convention)."""
    if not isinstance(func_num, int) or not (0 <= func_num <= PSCI_FN_NUM_MASK):
        raise ValueError("PSCI function number out of range")
    return (
        SMC_FAST_BIT31
        | (SMC64_BIT30 if smc64 else 0)
        | (PSCI_BITS27_24 << 24)
        | func_num
    )


def pack_psci_function_id_fields_ref(func_num, smc64=True):
    """Independent field-dictionary reference model, then positional reassembly."""
    if not isinstance(func_num, int) or not (0 <= func_num <= PSCI_FN_NUM_MASK):
        raise ValueError("PSCI function number out of range")
    fields = {
        "bit31_fast": 1,
        "bit30_64bit": 1 if smc64 else 0,
        "bits27_24_service": PSCI_BITS27_24,
        "bits15_0_number": func_num,
    }
    return (
        fields["bit31_fast"] * (1 << 31)
        + fields["bit30_64bit"] * (1 << 30)
        + fields["bits27_24_service"] * (1 << 24)
        + fields["bits15_0_number"]
    )


def pack_cpu_on_smc_closed(index, entry_pa, context_id):
    """Closed-form CPU_ON packing -> (x0, x1, x2, x3) matching sm8150_cpu.c:284-310.

    Mirrors start_core guards: index in 1..7 (index 0 is boot core, sm8150_cpu.c:299),
    entry_point non-zero and aligned, target_cpu = MPIDR AFF1 index (not CPU index).
    """
    if not isinstance(index, int) or not (1 <= index < SM8150_CORE_COUNT):
        raise ValueError("CPU_ON index must be a secondary core in 1..7")
    if not is_valid_entry_pa(entry_pa):
        raise ValueError("entry_pa must be non-zero 4-byte aligned physical address")
    if not isinstance(context_id, int) or not (0 <= context_id < (1 << 64)):
        raise ValueError("context_id out of uint64 range")
    target_cpu = (index << MPIDR_AFF1_SHIFT) & MPIDR_AFF1_MASK
    return (PSCI_FN_CPU_ON, target_cpu, entry_pa, context_id)


def pack_cpu_on_smc_regs_ref(index, entry_pa, context_id):
    """Register-file reference model writing x0..x7 slots explicitly, plus byte frame."""
    regs = [0] * SMC_REGISTERS_TOTAL
    if not isinstance(index, int) or not (1 <= index < SM8150_CORE_COUNT):
        raise ValueError("CPU_ON index must be a secondary core in 1..7")
    if not is_valid_entry_pa(entry_pa):
        raise ValueError("entry_pa must be non-zero 4-byte aligned physical address")
    if not isinstance(context_id, int) or not (0 <= context_id < (1 << 64)):
        raise ValueError("context_id out of uint64 range")
    # Mirror sm8150_cpu.c:305 invoke_initialized(FN_CPU_ON, entry->mpidr, entry, ctx)
    # -> backend x1=arg0, x2=arg1, x3=arg2 (sm8150_cpu.h:143-146, backend.c:31-34).
    regs[0] = PSCI_FN_CPU_ON
    regs[1] = SM8150_CPU_MPIDRS[index]  # explicit table lookup, not formula
    regs[2] = entry_pa
    regs[3] = context_id
    # x4..x7 stay zero (sm8150_cpu_backend.c:35-38).
    frame = bytearray(SMC_REGISTERS_TOTAL * SMC_REG_STRIDE)
    for slot, value in enumerate(regs):
        frame[slot * SMC_REG_STRIDE : (slot + 1) * SMC_REG_STRIDE] = value.to_bytes(
            SMC_REG_STRIDE, "little"
        )
    return regs, bytes(frame)


def read_u64_le_bytes(byte_seq, offset):
    """Explicit byte-by-byte LE uint64 reader used by reference model."""
    if offset < 0 or offset + 8 > len(byte_seq):
        raise ValueError("uint64 read out of bounds")
    value = 0
    for i in range(8):
        value |= (byte_seq[offset + i] & 0xFF) << (8 * i)
    return value


def entry_x0_from_psci_regs(smc_regs):
    """PSCI CPU_ON delivers `context_id` (SMC x3) into secondary's initial x0 (DEN0022 CPU_ON)."""
    return smc_regs[3]


# --- Model family 2: ADT reg bytes -> phys_id -> target_cpu and ml_get_cpu_number

def adt_reg_bytes_to_u32_ref(byte_seq):
    """Reference model: explicit LE byte accumulation matching ml_readprop (:1018-1023)."""
    n = len(byte_seq)
    if n not in (4, 8):  # ml_readprop sizes uint8/16/32/64; adtlib preserves 4 or 8 (adtlib.py:305-312).
        raise ValueError("unsupported ADT integer property width")
    value = 0
    for idx, byte in enumerate(byte_seq):
        value = value | ((byte & 0xFF) << (8 * idx))
    return value


def adt_reg_bytes_to_phys_id_closed(byte_seq):
    """Closed-form conversion `int.from_bytes(..., 'little')` for phys_id (machine_routines.c:1190)."""
    if len(byte_seq) not in (4, 8):
        raise ValueError("unsupported ADT integer property width")
    return int.from_bytes(bytes(byte_seq), byteorder="little", signed=False) & 0xFFFFFFFF


def target_cpu_from_phys_id_closed(phys_id):
    """PSCI target_cpu for SM8150 is the MPIDR affinity value (AFF1 in bits 15:8).

    sm8150_cpu.c:305 passes `entry->mpidr` as PSCI arg0 (x1); phys_id from ADT reg
    equals that MPIDR after XNU's AFF1|AFF0 mask (machine_routines.c:1385).
    """
    if not isinstance(phys_id, int) or phys_id < 0:
        raise ValueError("phys_id must be non-negative int")
    return phys_id & ML_PHYS_ID_MASK


def target_cpu_from_mpidr_ref(mpidr):
    """Reference model: extract AFF0/AFF1 via named masks then shift back (field dictionary)."""
    aff0 = (mpidr >> MPIDR_AFF0_SHIFT) & MPIDR_AFF0_MASK
    aff1 = (mpidr >> MPIDR_AFF1_SHIFT) & MPIDR_AFF1_WIDTH_MASK
    fields = {"aff1": aff1, "aff0": aff0}
    return (fields["aff1"] << 8) | fields["aff0"]


def ml_get_cpu_number_ref(phys_id, phys_id_table):
    """Line-faithful reference of machine_routines.c:1383-1394 (manual loop + -1)."""
    masked = phys_id & (MPIDR_AFF1_MASK | MPIDR_AFF0_MASK)
    for i in range(len(phys_id_table)):
        if phys_id_table[i] == masked:
            return i
    return -1


def ml_get_cpu_number_closed(phys_id, phys_id_table):
    """Closed-form table lookup of machine_routines.c:1387-1393 (tuple.index or -1)."""
    masked = phys_id & ML_PHYS_ID_MASK
    try:
        return tuple(phys_id_table).index(masked)
    except ValueError:
        return -1


def reset_vector_match_index(mpidr_el1, cpu_phys_ids, has_cluster=False):
    """Model start.s:145-163 reset_vector MPIDR match against CPU_PHYS_ID entries.

    cpu_phys_ids entries are `cpu_phys_id` values (0 means empty slot for loop exit
    purposes except phys_id 0 slot; we pass explicit non-None sentinel separately).
    """
    mask = (
        RESET_VECTOR_AFF_MASK_HAS_CLUSTER
        if has_cluster
        else RESET_VECTOR_AFF_MASK_NO_CLUSTER
    )
    cpu_number = mpidr_el1 & mask  # start.s:147 or :149
    for idx, phys_id in enumerate(cpu_phys_ids):
        if phys_id is None:  # stands for `cbz x21` empty cpu_data_paddr slot (:155)
            continue
        # start.s:156-158 ldr w2, [x21, CPU_PHYS_ID]; cmp x0, x2; b.eq found
        if (cpu_number & 0xFFFFFFFF) == (phys_id & 0xFFFFFFFF):
            return idx
    return None  # Lskip_cpu_reset_handler -> `b .` infinite spin at start.s:205


# --- Model family 3: ml_parse_cpu_topology num_cpus/boot_cpu (cpus/cpumask/state) ---

def topology_num_cpus_ref(states, cpus_arg=None, cpumask_arg=None):
    """Step-by-step loop model of ml_parse_cpu_topology (machine_routines.c:1125-1179,1270-1274)."""
    max_cpus = SM8150_CORE_COUNT
    cpu_boot_arg = max_cpus if cpus_arg is None else cpus_arg
    ullong_max = (1 << 64) - 1
    cpumask = ullong_max if cpumask_arg is None else (cpumask_arg & ullong_max)
    num_cpus = 0
    boot_cpu_logical = None  # topology_info.boot_cpu pointer proxy
    cpu_config_correct = True
    assigned = []
    for child_idx in range(len(states)):
        is_boot_cpu = states[child_idx] == "running"  # ml_is_boot_cpu :1064
        cpu_enabled = cpumask & 1
        cpumask >>= 1
        if is_boot_cpu and not cpu_enabled:
            cpu_config_correct = False
        if (not is_boot_cpu) and (not cpu_enabled):
            continue
        if num_cpus >= (cpu_boot_arg - 1) and boot_cpu_logical is None and not is_boot_cpu:
            continue
        if num_cpus >= cpu_boot_arg:
            break
        cpu_id = num_cpus
        num_cpus += 1
        assert cpu_id < max_cpus
        assigned.append(child_idx)
        if is_boot_cpu:
            boot_cpu_logical = cpu_id
    return num_cpus, boot_cpu_logical, cpu_config_correct, tuple(assigned)


def topology_num_cpus_closed(states, cpus_arg=None, cpumask_arg=None):
    """Closed-form slice formula for ml_parse_cpu_topology (no iterative break loop)."""
    cap = SM8150_CORE_COUNT if cpus_arg is None else cpus_arg
    mask = ((1 << 64) - 1) if cpumask_arg is None else (cpumask_arg & ((1 << 64) - 1))
    boot_positions = [i for i, s in enumerate(states) if s == "running"]
    if cap <= 0 or not boot_positions:
        # num_cpus(0) >= cap triggers `break` at :1177 before adding any CPU;
        # missing boot_cpu leaves topology_info.boot_cpu NULL (assert at :1304).
        return 0, None, False, ()
    bpos = boot_positions[0]
    cpu_config_correct = bool(mask & (1 << bpos))

    def enabled(i):
        return bool((mask >> i) & 1)

    pre_non_boot = [i for i in range(bpos) if states[i] != "running" and enabled(i)]
    pre_taken = pre_non_boot[: max(0, cap - 1)]
    post_non_boot = [
        i for i in range(bpos + 1, len(states)) if states[i] != "running" and enabled(i)
    ]
    selected = pre_taken + [bpos] + post_non_boot
    selected = selected[:cap]
    assigned = tuple(selected)
    boot_logical = selected.index(bpos) if bpos in selected else None
    return len(selected), boot_logical, cpu_config_correct, assigned


# --- Model family 4: CpuDataEntries slot addressing and stack selection -------

def cpu_data_paddr_slot_closed(slot, paddr_table):
    """Closed-form offset `slot * 16 + 0` (start.s:152,160, genassym.c:340)."""
    if not (0 <= slot < SM8150_CORE_COUNT):
        raise ValueError("CpuDataEntries slot out of range")
    base = slot * CPU_DATA_ENTRY_STRIDE + CPU_DATA_ENTRY_PADDR_OFF
    packed = b"".join(
        struct.pack("<QQ", pa, va) for pa, va in paddr_table
    )
    return struct.unpack_from("<Q", packed, base)[0]


def cpu_data_paddr_slot_ref(slot, paddr_table):
    """Reference model: manually walk 16-byte records via byte reader (start.s:151-163)."""
    if not (0 <= slot < SM8150_CORE_COUNT):
        raise ValueError("CpuDataEntries slot out of range")
    packed = bytearray()
    for paddr, vaddr in paddr_table:
        packed.extend(paddr.to_bytes(8, "little"))
        packed.extend(vaddr.to_bytes(8, "little"))
    cursor = 0
    for idx in range(SM8150_CORE_COUNT):
        candidate_pa = read_u64_le_bytes(packed, cursor + CPU_DATA_ENTRY_PADDR_OFF)
        candidate_va = read_u64_le_bytes(packed, cursor + CPU_DATA_ENTRY_VADDR_OFF)
        if idx == slot:
            assert candidate_va != 0
            return candidate_pa
        cursor += CPU_DATA_ENTRY_STRIDE  # start.s:160 `add x1, x1, #16`
    raise AssertionError("unreachable")


def start_cpu_stack_tops(cpu_data_fields):
    """Model start.s:335-351 reading excepstack_top and intstack_top KVA tops from cpu_data."""
    excep = cpu_data_fields["excepstack_top"]
    intr = cpu_data_fields["intstack_top"]
    if not is_stack_16_aligned(excep) or not is_stack_16_aligned(intr):
        raise ValueError("secondary exception/interrupt stack top must be 16-byte aligned")
    return {"sp_el1": excep, "sp_el0": intr}  # SPSel #1 then SPSel #0 (start.s:344-351)


# --- Tests -------------------------------------------------------------------


class TestPsciFunctionAndCpuOnPacking(unittest.TestCase):
    def test_function_id_32_vs_64_dual_model(self):
        cases = [
            (0, False, PSCI_FN_VERSION),
            (0, True, PSCI_FN_VERSION | SMC64_BIT30),
            (3, False, 0x84000003),
            (3, True, PSCI_FN_CPU_ON),
            (4, False, 0x84000004),
            (4, True, PSCI_FN_AFFINITY_INFO),
            (8, False, PSCI_FN_SYSTEM_OFF),
            (9, False, PSCI_FN_SYSTEM_RESET),
        ]
        for num, smc64, expected in cases:
            with self.subTest(num=num, smc64=smc64):
                self.assertEqual(encode_psci_function_id_closed(num, smc64), expected)
                self.assertEqual(pack_psci_function_id_fields_ref(num, smc64), expected)
                self.assertEqual(
                    encode_psci_function_id_closed(num, smc64),
                    pack_psci_function_id_fields_ref(num, smc64),
                )
        self.assertEqual(PSCI_FN_CPU_ON ^ 0x84000003, SMC64_BIT30)
        self.assertEqual(PSCI_FN_AFFINITY_INFO ^ 0x84000004, SMC64_BIT30)

    def test_function_id_range_edges(self):
        self.assertEqual(
            encode_psci_function_id_closed(0xFFFF, True),
            pack_psci_function_id_fields_ref(0xFFFF, True),
        )
        for bad in (-1, 0x10000):
            with self.assertRaises(ValueError):
                encode_psci_function_id_closed(bad, True)
            with self.assertRaises(ValueError):
                pack_psci_function_id_fields_ref(bad, True)

    def test_cpu_on_packing_all_secondaries_dual_model(self):
        for idx in range(1, SM8150_CORE_COUNT):
            entry_pa = 0x80A00000 + idx * 0x10000
            context_id = 0x81B00000 + idx * 0x1000
            closed = pack_cpu_on_smc_closed(idx, entry_pa, context_id)
            regs, frame = pack_cpu_on_smc_regs_ref(idx, entry_pa, context_id)
            with self.subTest(index=idx):
                self.assertEqual(tuple(regs[:4]), closed)
                self.assertEqual(regs[4:], [0, 0, 0, 0])
                self.assertEqual(
                    tuple(read_u64_le_bytes(frame, k * 8) for k in range(4)),
                    closed,
                )
                self.assertEqual(closed[0], PSCI_FN_CPU_ON)
                self.assertEqual(closed[1], SM8150_CPU_MPIDRS[idx])
                self.assertEqual(closed[1], (idx << MPIDR_AFF1_SHIFT))
                self.assertEqual(closed[1] & MPIDR_AFF0_MASK, 0)
                self.assertNotEqual(closed[1], idx)  # never raw CPU index
                # Secondary entry x0 must be context_id (from SMC x3), not entry_pa.
                self.assertEqual(entry_x0_from_psci_regs(regs), context_id)
                self.assertNotEqual(entry_x0_from_psci_regs(regs), closed[2])

    def test_cpu_on_rejects_boot_index_out_of_range_and_bad_entry(self):
        good_pa = 0x80A00000
        for bad_idx in (-1, 0, 8, 9, 100):
            with self.assertRaises(ValueError):
                pack_cpu_on_smc_closed(bad_idx, good_pa, 0x81000000)
            with self.assertRaises(ValueError):
                pack_cpu_on_smc_regs_ref(bad_idx, good_pa, 0x81000000)
        for bad_pa in (0, 1, 2, 3, 0x80000002, 1 << 64):
            with self.assertRaises(ValueError):
                pack_cpu_on_smc_closed(1, bad_pa, 0x81000000)
            with self.assertRaises(ValueError):
                pack_cpu_on_smc_regs_ref(1, bad_pa, 0x81000000)

    def test_psci_return_and_affinity_code_values_pinned(self):
        self.assertEqual(
            (PSCI_RET_SUCCESS, PSCI_RET_NOT_SUPPORTED, PSCI_RET_INVALID_PARAMS),
            (0, -1, -2),
        )
        self.assertEqual((PSCI_RET_ALREADY_ON, PSCI_RET_ON_PENDING), (-4, -5))
        self.assertEqual(PSCI_RET_INVALID_ADDRESS, -9)
        self.assertEqual(
            (PSCI_AFFINITY_ON, PSCI_AFFINITY_OFF, PSCI_AFFINITY_ON_PENDING),
            (0, 1, 2),
        )


class TestAdtRegMpidrMapping(unittest.TestCase):
    def test_adt_bytes_to_phys_id_and_target_cpu_dual_model(self):
        for idx, raw_bytes in enumerate(ADT_REG_BYTES_ALL):
            with self.subTest(index=idx):
                phys_ref = adt_reg_bytes_to_u32_ref(raw_bytes)
                phys_closed = adt_reg_bytes_to_phys_id_closed(raw_bytes)
                self.assertEqual(phys_ref, phys_closed)
                self.assertEqual(phys_ref, SM8150_CPU_MPIDRS[idx])
                target_closed = target_cpu_from_phys_id_closed(phys_ref)
                target_ref = target_cpu_from_mpidr_ref(phys_closed)
                self.assertEqual(target_closed, target_ref)
                self.assertEqual(target_closed, SM8150_CPU_MPIDRS[idx])
                # cpu1 explicit byte-level anchor: 00 01 00 00 -> 0x100 (AFF1=1, AFF0=0).
                if idx == 1:
                    self.assertEqual(raw_bytes, (0x00, 0x01, 0x00, 0x00))
                    self.assertEqual(target_closed, 0x100)
                    self.assertEqual((target_closed >> 8) & 0xFF, 1)
                    self.assertEqual(target_closed & 0xFF, 0)
                logical_a = ml_get_cpu_number_ref(phys_ref, SM8150_CPU_MPIDRS)
                logical_b = ml_get_cpu_number_closed(phys_ref, SM8150_CPU_MPIDRS)
                self.assertEqual(logical_a, idx)
                self.assertEqual(logical_b, idx)

    def test_adt_width_and_endian_negative_inputs(self):
        with self.assertRaises(ValueError):
            adt_reg_bytes_to_u32_ref((0x00, 0x01))
        with self.assertRaises(ValueError):
            adt_reg_bytes_to_phys_id_closed((0x00, 0x01, 0x00))
        # 8-byte LE width (adtlib.py:305-306) also reads back 0x100.
        wide8 = (0x00, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00)
        self.assertEqual(adt_reg_bytes_to_u32_ref(wide8), 0x100)
        self.assertEqual(adt_reg_bytes_to_phys_id_closed(wide8), 0x100)

    def test_mpidr_aff0_aff1_bitfield_and_upper_bit_boundaries(self):
        # ml_get_cpu_number masks AFF1|AFF0 = 0xFFFF (machine_routines.c:1385):
        # bit31 (0x80000000) and MT/U upper bits are stripped before comparing.
        for upper in (0x0, 0x10000, 0x80000000, 0xFF000000):
            for idx in range(SM8150_CORE_COUNT):
                mpidr = upper | SM8150_CPU_MPIDRS[idx]
                self.assertEqual(ml_get_cpu_number_ref(mpidr, SM8150_CPU_MPIDRS), idx)
                self.assertEqual(ml_get_cpu_number_closed(mpidr, SM8150_CPU_MPIDRS), idx)
        # AFF0 non-zero (e.g. 0x101) or out-of-range AFF1 (0x800, 0xFF00) do not match.
        for unmatched in (0x1, 0x101, 0x800, 0x1000, 0xFF00, 0xFFFF):
            self.assertEqual(ml_get_cpu_number_ref(unmatched, SM8150_CPU_MPIDRS), -1)
            self.assertEqual(ml_get_cpu_number_closed(unmatched, SM8150_CPU_MPIDRS), -1)
        # Bitfield boundary sanity for extraction model.
        self.assertEqual(target_cpu_from_mpidr_ref(0x00FF), 0x00FF)
        self.assertEqual(target_cpu_from_mpidr_ref(0xFF00), 0xFF00)
        self.assertEqual(target_cpu_from_mpidr_ref(0xFFFF), 0xFFFF)
        self.assertEqual(target_cpu_from_mpidr_ref(0x0001), 0x0001)

    def test_reset_vector_aff0_mask_breaks_sm8150_aff1_numbering(self):
        # cpu_phys_id comes from in_processor_info->phys_id (machine_routines.c:1628)
        # which originates from ADT reg phys_id (0x0, 0x100, ...).
        phys_ids = list(SM8150_CPU_MPIDRS)
        # Without HAS_CLUSTER (current RAPHAEL.h:45-59 / board_config.h:240-257):
        # every hardware MPIDR 0x0..0x700 has AFF0 == 0 (start.s:149), which matches
        # slot 0's CPU_PHYS_ID (cpu0 phys_id == 0) — WRONG cpu_data alias to cpu0!
        self.assertEqual(reset_vector_match_index(0x100, phys_ids, has_cluster=False), 0)
        self.assertEqual(reset_vector_match_index(0x000, phys_ids, has_cluster=False), 0)
        for idx in range(1, SM8150_CORE_COUNT):
            matched = reset_vector_match_index(SM8150_CPU_MPIDRS[idx], phys_ids, has_cluster=False)
            self.assertEqual(matched, 0)
            self.assertNotEqual(matched, idx)
        # If slot 0 were empty (cbz x21 skip at :155), no slot matches -> spin at :162/:205.
        phys_ids_slot0_empty = [None] + phys_ids[1:]
        for idx in range(1, SM8150_CORE_COUNT):
            self.assertIsNone(
                reset_vector_match_index(SM8150_CPU_MPIDRS[idx], phys_ids_slot0_empty, has_cluster=False)
            )
        # With HAS_CLUSTER (start.s:147 `& 0xFFFF`) the match would find every core.
        for idx in range(SM8150_CORE_COUNT):
            self.assertEqual(
                reset_vector_match_index(
                    SM8150_CPU_MPIDRS[idx], phys_ids, has_cluster=True
                ),
                idx,
            )


class TestTopologyCpuBootArgs(unittest.TestCase):
    def test_waiting_state_counted_and_cpus_cpumask_matrix_dual_model(self):
        states = ("running",) + ("waiting",) * 7  # adtlib.py:443 cpu0 running, cpu1..7 waiting.
        # Default (no boot-args): "waiting" is NOT skipped by ml_parse_cpu_topology.
        num_ref, boot_ref, ok_ref, list_ref = topology_num_cpus_ref(states)
        self.assertEqual((num_ref, boot_ref, ok_ref), (8, 0, True))
        self.assertEqual(list_ref, tuple(range(8)))

        mask_cases = [None, 0xFF, 0x81, 0x01, 0x00, 0xF0, 0x80]
        cpus_cases = [None, 1, 2, 3, 4, 8, 9]
        for cpus in cpus_cases:
            for cpumask in mask_cases:
                with self.subTest(cpus=cpus, cpumask=cpumask):
                    ref = topology_num_cpus_ref(states, cpus, cpumask)
                    closed = topology_num_cpus_closed(states, cpus, cpumask)
                    self.assertEqual(ref, closed)
                    self.assertIsNotNone(ref[1])  # boot CPU always retained (cap >= 1)

    def test_cpus_and_cpumask_semantic_points(self):
        states = ("running",) + ("waiting",) * 7
        # cpus=1 -> only boot CPU, even though 7 "waiting" nodes exist.
        self.assertEqual(topology_num_cpus_ref(states, cpus_arg=1)[0], 1)
        # cpumask=0x01 -> non-boot disabled by cpumask skipped at :1164, only boot remains.
        self.assertEqual(topology_num_cpus_ref(states, cpumask_arg=0x01)[0], 1)
        # cpumask=0x00 disables boot CPU bit too: cpu_config_correct=False (:1159-1160)
        # but boot CPU is still NOT skipped (:1164 requires !is_boot_cpu).
        num, boot_l, ok, _ = topology_num_cpus_ref(states, cpumask_arg=0x00)
        self.assertEqual((num, boot_l, ok), (1, 0, False))
        self.assertEqual(topology_num_cpus_ref(states, cpus_arg=0)[0], 0)
        self.assertEqual(topology_num_cpus_closed(states, cpus_arg=0)[0], 0)

    def test_nonzero_boot_cpu_ordinal_topology_order(self):
        # If running node were at /cpus child 5 and cpus=3: cpu0,cpu1,cpu5 per :1172-1175 comment.
        states = ["waiting"] * 8
        states[5] = "running"
        states = tuple(states)
        ref = topology_num_cpus_ref(states, cpus_arg=3)
        closed = topology_num_cpus_closed(states, cpus_arg=3)
        self.assertEqual(ref, closed)
        self.assertEqual(ref[3], (0, 1, 5))
        self.assertEqual(ref[1], 2)


class TestEntryContextAndStacks(unittest.TestCase):
    def test_cpu_data_entries_slot_offsets_dual_model(self):
        table = []
        for idx in range(SM8150_CORE_COUNT):
            pa = 0x82000000 + idx * 0x4000
            va = 0xFFFFFE0080000000 + idx * 0x4000
            table.append((pa, va))
        for slot in range(SM8150_CORE_COUNT):
            self.assertEqual(
                cpu_data_paddr_slot_closed(slot, table),
                cpu_data_paddr_slot_ref(slot, table),
            )
            self.assertEqual(cpu_data_paddr_slot_closed(slot, table), table[slot][0])
        for bad in (-1, SM8150_CORE_COUNT, 99):
            with self.assertRaises(ValueError):
                cpu_data_paddr_slot_closed(bad, table)
            with self.assertRaises(ValueError):
                cpu_data_paddr_slot_ref(bad, table)

    def test_start_cpu_stack_and_trampoline_register_contract(self):
        # start_cpu reads x20 (boot_args PA) and x21 (cpu_data PA) (start.s:315-335),
        # loads excepstack_top/intstack_top KVA into SP_EL1/SP_EL0 (:335-351).
        for idx in range(1, SM8150_CORE_COUNT):
            cpu_data_pa = 0x83000000 + idx * 0x1000
            smc_regs, _ = pack_cpu_on_smc_regs_ref(idx, 0x80A00000, cpu_data_pa)
            entry_x0 = entry_x0_from_psci_regs(smc_regs)
            # Chosen trampoline: x21 = x0 (context_id = cpu_data PA); x20 via adrp/add
            # const_boot_args physical page offset (same pattern as start.s:174-175).
            x21 = entry_x0
            x20 = MODEL_PHYS_BASE + 0x5000  # physical address of const_boot_args
            self.assertEqual(x21, cpu_data_pa)
            self.assertTrue(phys_window_contains(x20))
            self.assertTrue(phys_window_contains(x21))
            fields = {
                "excepstack_top": 0xFFFFFE0040001000 - idx * 0x10000,
                "intstack_top": 0xFFFFFE0040100000 - idx * 0x10000,
            }
            tops = start_cpu_stack_tops(fields)
            self.assertTrue(is_stack_16_aligned(tops["sp_el1"]))
            self.assertTrue(is_stack_16_aligned(tops["sp_el0"]))

    def test_trampoline_entry_pa_kva_to_pa_window_and_alignment(self):
        kva = MODEL_VIRT_BASE + 0x4000
        pa_closed = kva_to_pa_linear(kva)
        pa_ml_static = kva - MODEL_VIRT_BASE + MODEL_PHYS_BASE
        self.assertEqual(pa_closed, pa_ml_static)
        self.assertTrue(phys_window_contains(pa_closed))
        self.assertTrue(is_valid_entry_pa(pa_closed))
        self.assertFalse(phys_window_contains(kva))
        with self.assertRaises(ValueError):
            kva_to_pa_linear(0x1234)


class TestModelMutationsCaught(unittest.TestCase):
    """Fixed-input mutation negatives: each mutation MUST differ/fail on fixed points."""

    def test_mutation_a_big_endian_adt_reg_byte_order_caught(self):
        # Mutant A: reads cpu1 ADT bytes `00 01 00 00` as big-endian uint32.
        raw = ADT_REG_BYTES_CPU1
        good_phys = adt_reg_bytes_to_u32_ref(raw)
        mutant_phys = int.from_bytes(bytes(raw), byteorder="big", signed=False)
        self.assertEqual(good_phys, 0x100)
        self.assertEqual(mutant_phys, 0x00010000)
        good_target = target_cpu_from_phys_id_closed(good_phys)
        mutant_target = target_cpu_from_phys_id_closed(mutant_phys)
        self.assertNotEqual(mutant_target, good_target)  # 0 vs 0x100 after 0xFFFF mask
        # And ml_get_cpu_number misresolves it to boot CPU 0 instead of logical 1.
        self.assertEqual(ml_get_cpu_number_ref(mutant_phys, SM8150_CPU_MPIDRS), 0)
        self.assertNotEqual(
            ml_get_cpu_number_ref(mutant_phys, SM8150_CPU_MPIDRS),
            ml_get_cpu_number_ref(good_phys, SM8150_CPU_MPIDRS),
        )

    def test_mutation_a2_raw_cpu_index_or_aff0_only_target_caught(self):
        # Mutant A2: passes logical CPU index (1) or shifted AFF0 instead of MPIDR 0x100.
        good_smc = pack_cpu_on_smc_closed(1, 0x80A00000, 0x83000000)
        mutant_target = 1  # wrong: AFF0=1, AFF1=0 instead of AFF1=1, AFF0=0
        self.assertNotEqual(mutant_target, good_smc[1])
        self.assertNotIn(mutant_target, SM8150_CPU_MPIDRS)
        mutant_regs = list(pack_cpu_on_smc_regs_ref(1, 0x80A00000, 0x83000000)[0])
        mutant_regs[1] = mutant_target
        self.assertNotEqual(tuple(mutant_regs[:4]), good_smc)

    def test_mutation_b_kva_passed_unconverted_as_entry_pa_caught(self):
        trampoline_kva = MODEL_VIRT_BASE + 0x8000
        good_pa = kva_to_pa_linear(trampoline_kva)
        # Mutant B: forgets ml_static_vtop/kvtophys and sends KVA straight to CPU_ON x2.
        # Our packing model only checks uint64/4B alignment (like sm8150_cpu.c:302), so
        # the unconverted KVA passes packing and MUST be caught by PA window checks.
        mutant_pack = pack_cpu_on_smc_closed(1, trampoline_kva, 0x83000000)
        self.assertNotEqual(mutant_pack[2], good_pa)
        self.assertFalse(phys_window_contains(mutant_pack[2]))
        self.assertTrue(phys_window_contains(good_pa))
        # Also cross-check raw SMC frame slots: x2 in mutant != x2 in reference.
        good_regs, _ = pack_cpu_on_smc_regs_ref(1, good_pa, 0x83000000)
        mutant_regs = list(good_regs)
        mutant_regs[2] = trampoline_kva  # wrong slot content (KVA)
        self.assertNotEqual(
            read_u64_le_bytes(b"".join(v.to_bytes(8, "little") for v in mutant_regs), SMC_X2_OFFSET),
            read_u64_le_bytes(b"".join(v.to_bytes(8, "little") for v in good_regs), SMC_X2_OFFSET),
        )
        # KVA above 64-bit boundary or zero-converted entry is rejected by both models.
        with self.assertRaises(ValueError):
            pack_cpu_on_smc_closed(1, 1 << 64, 0x83000000)
        # KVA with non-4-byte-aligned low bits cannot be hidden by conversion.
        with self.assertRaises(ValueError):
            pack_cpu_on_smc_closed(1, kva_to_pa_linear(trampoline_kva) + 2, 0x83000000)

    def test_mutation_c_context_shifted_into_entry_slot_and_unaligned_stack_caught(self):
        fn, target, entry_pa, context_id = pack_cpu_on_smc_closed(
            2, 0x80B00000, 0x83005000
        )
        good_regs, _ = pack_cpu_on_smc_regs_ref(2, entry_pa, context_id)
        self.assertEqual((fn, target, entry_pa, context_id), tuple(good_regs[:4]))

        # Mutant C1: context_id written into x2 (entry_pa slot) and x3 left 0.
        mutant_regs = list(good_regs)
        mutant_regs[SMC_X2_OFFSET // SMC_REG_STRIDE] = context_id
        mutant_regs[SMC_X3_OFFSET // SMC_REG_STRIDE] = 0
        self.assertNotEqual(mutant_regs[SMC_X2_OFFSET // 8], good_regs[SMC_X2_OFFSET // 8])
        self.assertEqual(mutant_regs[2], context_id)
        self.assertNotEqual(entry_x0_from_psci_regs(mutant_regs), context_id)
        self.assertNotEqual(entry_x0_from_psci_regs(mutant_regs), entry_x0_from_psci_regs(good_regs))
        # Decoding via byte frame offsets independently catches the slot swap.
        mut_frame = b"".join(v.to_bytes(8, "little") for v in mutant_regs)
        good_frame = b"".join(v.to_bytes(8, "little") for v in good_regs)
        self.assertNotEqual(
            read_u64_le_bytes(mut_frame, SMC_X2_OFFSET),
            read_u64_le_bytes(good_frame, SMC_X2_OFFSET),
        )
        self.assertNotEqual(
            read_u64_le_bytes(mut_frame, SMC_X3_OFFSET),
            read_u64_le_bytes(good_frame, SMC_X3_OFFSET),
        )

        # Mutant C2: context pointer not instruction-aligned (offset +2) put in entry slot.
        unaligned_ctx_as_entry = context_id + 2
        self.assertFalse(is_valid_entry_pa(unaligned_ctx_as_entry))
        with self.assertRaises(ValueError):
            pack_cpu_on_smc_closed(2, unaligned_ctx_as_entry, context_id)
        with self.assertRaises(ValueError):
            pack_cpu_on_smc_regs_ref(2, unaligned_ctx_as_entry, context_id)

        # Mutant C3: stack top misaligned by 8 bytes; lenient 8-byte checker accepts,
        # strict 16-byte checker rejects.
        top = 0xFFFFFE0040001000
        bad_sp = top - 8
        lenient_valid = (bad_sp % 8) == 0
        strict_valid = is_stack_16_aligned(bad_sp)
        self.assertTrue(lenient_valid)
        self.assertFalse(strict_valid)
        self.assertNotEqual(lenient_valid, strict_valid)
        with self.assertRaises(ValueError):
            start_cpu_stack_tops({"excepstack_top": bad_sp, "intstack_top": top})

    def test_mutation_d_has_cluster_assumption_hides_broken_aff0_match(self):
        # Mutant D assumes reset_vector masks 0xFFFF on RAPHAEL; on actual build
        # HAS_CLUSTER is undefined so mask is 0xFF and cpu1 wrongly matches slot 0.
        mpidr_cpu1 = 0x100
        phys_ids = list(SM8150_CPU_MPIDRS)
        actual = reset_vector_match_index(mpidr_cpu1, phys_ids, has_cluster=False)
        assumed = reset_vector_match_index(mpidr_cpu1, phys_ids, has_cluster=True)
        self.assertEqual(actual, 0)  # wrong slot: cpu0's cpu_data
        self.assertEqual(assumed, 1)
        self.assertNotEqual(actual, assumed)


if __name__ == "__main__":
    unittest.main()
