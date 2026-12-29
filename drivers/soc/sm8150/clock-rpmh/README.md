# SM8150/raphael minimal clock + RPMh vote module (T-M1-11)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/clock-rpmh` provides the minimal clock and RPMh
resource-vote surface needed by UFS, USB and CPU bring-up:

- `sm8150_clock_rpmh_init(backend)` / `sm8150_clock_rpmh_deinit()` — bind the
  MMIO/delay/RPMh-send callbacks and the mapped `aop_cmd_db` image; resolve
  RPMh clock resource `"xo.lvl"` from the command DB at init.
- `sm8150_clock_enable(id)` / `sm8150_clock_disable(id)` — GCC branch enable /
  disable with pinned masks, halt checks and critical-clock guard; RPMh
  `CXO`/`CXO_A` enable / disable with peer-state aggregation and vote release.
- `sm8150_clock_set_rate(id, hz)` / `sm8150_clock_get_rate(id, *hz)` —
  GCC RCG rate-table selection (ceil semantics), CFG programming and
  `CMD_RCGR` update polling; get_rate maps configured CFG fields back to the
  pinned table and returns the fixed RPMh CXO rate.
- `sm8150_rpmh_vote(state, addr, data, wait)` — single RPMh resource vote
  forwarded to the backend (validated state/address; transport errors
  propagate immediately).
- `sm8150_rpmh_bcm_cmd(...)` — BCM TCS command bit encoder.
- `sm8150_rpmh_cmd_db_lookup(...)` — bounds-checked command DB lookup for
  resource address and auxiliary payload.

The module is portable C11 with no MMIO, libc, allocation or locking. Kernel
glue supplies `struct sm8150_clock_rpmh_backend` (MMIO read/write taking the
absolute physical offset, delay microseconds, RPMh send, mapped command DB).
The host tests compile the same source with a mock backend.

## Files

- `include/sm8150_clock_rpmh.h` — public API, shared board constants, RPMh/BCM
  and RCG/branch field constants and source citations.
- `include/sm8150_clock_rpmh_facts.h` — per-clock facts mirroring
  `boards/raphael/board.toml [clock]` (tests verify it stays in sync).
- `src/sm8150_clock_rpmh.c` — branch/RCG tables, command DB parser, RPMh vote
  and CXO aggregation core.
- `tests/test_clock_rpmh.c` — mock-backend host tests
  (`sm8150_clock_rpmh_host`).
- `module.json` — module contract (`subsystem = "platform"`, exports the
  public header, link_check symbol `sm8150_rpmh_vote`, marker
  `raphael-ios18-sm8150-clock-rpmh-module`).

## Supported clocks (subset only)

Sources are the pinned mainline commit
`adc218676eef25575469234709c2d87185ca223a` (`pins/linux-reference.toml`).
All numeric facts are mirrored in `boards/raphael/board.toml [clock]` and
checked by `tests/test_clock_rpmh_driver.py`.

### GCC (base `0x100000`, size `0x1f0000`; `sm8150.dtsi:905-907`)

UFS (`sm8150.dtsi:2066-2111`, clocks `core_clk`, `bus_aggr_clk`, `iface_clk`,
`core_clk_unipro`, `ref_clk`, `tx_lane0_sync_clk`, `rx_lane0_sync_clk`,
`rx_lane1_sync_clk`, `ice_core_clk`):

| Clock | Enable reg/mask | Halt reg/check | Rate RCG / table |
| --- | --- | --- | --- |
| `gcc_ufs_phy_axi_clk` | `0x77010` / bit0 | `0x77010` halt, hwcg bit1 | `gcc_ufs_phy_axi_clk_src` `0x77020` (25/37.5/75/150/300 MHz, `gcc-sm8150.c:934-956`) |
| `gcc_aggre_ufs_phy_axi_clk` | `0x770c0` / bit0 | `0x770c0` halt, hwcg bit1 | shares `gcc_ufs_phy_axi_clk_src` (`gcc-sm8150.c:1160-1177`) |
| `gcc_ufs_phy_ahb_clk` | `0x77014` / bit0 | `0x77014` halt, hwcg bit1 | fixed (`gcc-sm8150.c:2923-2936`) |
| `gcc_ufs_phy_unipro_core_clk` | `0x77058` / bit0 | `0x77058` halt, hwcg bit1 | `gcc_ufs_phy_unipro_core_clk_src` `0x77078` (37.5/75/150/300 MHz, `:869-875,988-1001`) |
| `gcc_ufs_phy_ice_core_clk` | `0x7705c` / bit0 | `0x7705c` halt, hwcg bit1 | `gcc_ufs_phy_ice_core_clk_src` `0x77060` (same table, `:958-971`) |
| `gcc_ufs_phy_tx_symbol_0_clk` | `0x77018` / bit0 | skip (`:3079-3089`) | fixed |
| `gcc_ufs_phy_rx_symbol_0_clk` | `0x7701c` / bit0 | skip (`:3053-3063`) | fixed |
| `gcc_ufs_phy_rx_symbol_1_clk` | `0x770ac` / bit0 | skip (`:3066-3076`) | fixed |
| RPMh `RPMH_CXO_CLK` | resource `xo.lvl` vote | — | fixed `xo_board/2` = 19.2 MHz |

USB (`sm8150.dtsi:3609-3633,3654-3656`; `cfg_noc`, `core`, `iface`, `sleep`,
`mock_utmi`, `xo`):

| Clock | Enable reg/mask | Halt reg/check | Rate RCG / table |
| --- | --- | --- | --- |
| `gcc_cfg_noc_usb3_prim_axi_clk` | `0xf078` / bit0 | `0xf078` halt | shares `gcc_usb30_prim_master_clk_src` (`gcc-sm8150.c:1308-1323`) |
| `gcc_usb30_prim_master_clk` | `0xf010` / bit0 | `0xf010` halt | `gcc_usb30_prim_master_clk_src` `0xf01c` (33.333/66.667/133.333/200/240 MHz, `gcc-sm8150.c:1003-1025`) |
| `gcc_aggre_usb3_prim_axi_clk` | `0xf07c` / bit0 | `0xf07c` halt | shares `gcc_usb30_prim_master_clk_src` (`:1198-1213`) |
| `gcc_usb30_prim_sleep_clk` | `0xf014` / bit0 | `0xf014` halt | fixed (`:3163-3174`) |
| `gcc_usb30_prim_mock_utmi_clk` | `0xf018` / bit0 | `0xf018` halt | `gcc_usb30_prim_mock_utmi_clk_src` `0xf034` (19.2/20/60 MHz, `:1027-1047`) |
| `gcc_usb3_sec_clkref_clk` | `0x8c028` / bit0 | `0x8c028` halt | fixed (`:3282-3293`) |

CPU subsystem minimum (`gcc-sm8150.c:1342-1385`, critical flags
`:1351,1368`; `clk-provider.h:30`, `clk.c:1203-1205`):

| Clock | Enable reg/mask | Halt reg/check |
| --- | --- | --- |
| `gcc_cpuss_dvm_bus_clk` | `0x48190` / bit0, critical | `0x48190` halt |
| `gcc_cpuss_gnoc_clk` | `0x52004` / bit22 (`0x400000`), critical | `0x48004` halt-voted, hwcg bit1 |
| `gcc_cpuss_rbcpr_clk` | `0x48008` / bit0 | `0x48008` halt |

Rate tables store `pre_div = 2*h - 1` (`clk-rcg.h:10`) and parent selector
from `gcc_parent_map_0` (`bi_tcxo=0`, `gpll0_out_main=1`,
`gpll0_out_even=6`, `gcc-sm8150.c:114-118`): UFS AXI 25/37.5/75 MHz use
even (pre 23/15/7), 150/300 MHz use main (pre 7/3); UFS common and USB master
tables use `:869-875,1003-1010`; USB mock_utmi uses `bi_tcxo` (pre 1) or
even (pre 29/9) per `:1027-1032`. All supported table entries have `m=n=0`;
fractional M/N/D dividers are not implemented.

RCG sequence (`clk-rcg2.c:24-49,111-135,405-489`): read CFG (`cmd_rcgr+4`),
replace src/div and clear mode/hw-control bits, write CFG, set `CMD_UPDATE`
and poll up to 500 times with 1 us delay. Branch sequence
(`clk-branch.c:17-136`, `clk-branch.h:25-67`): regmap-style update_bits on
`enable_reg`, halt check skips when `hwcg` bit is set or `halt_check=skip`,
otherwise checks `CBCR_CLK_OFF` and `FSM_STATUS_ON` (field value 2) up to
200 x 1 us; `halt_voted` delays 10 us on disable; critical clocks refuse
disable.

### RPMh resource vote and command DB

- Resource vote state values `SLEEP=0`, `WAKE=1`, `ACTIVE=2`
  (`include/soc/qcom/tcs.h:22-26`); max payload 16 (`tcs.h:9`).
- BCM command fields `tcs.h:63-79`: commit bit30, valid bit29, vote_x/vote_y
  masked to 14 bits at bit14/bit0 (the Linux macro uses `BCM_TCS_CMD_VOTE_MASK`
  for both votes).
- Command DB (`drivers/soc/qcom/cmd-db.c:18-115,133-221`): header 144 bytes
  (version, magic `db 30 03 0c`, 8 x 16-byte `rsc_hdr`, checksum, reserved),
  entry header 24 bytes (`id[8]`, two priority words, `addr`, `len`, `offset`),
  id padded with zero bytes to 8. The kernel maps the `aop_cmd_db` region
  (`sm8150.dtsi:705-708`: base `0x85f20000`, size `0x20000`).
- RPMh clock votes follow `clk-rpmh.c:72-115,137-211,234-249,466-480`, with
  CXO resource `xo.lvl`, on value `0x3` and div 2 at `clk-rpmh.c:344-345`:
  CXO (valid states mask `0x7`) and CXO_A (mask `0x6`) share resource `xo.lvl`
  with on value `0x3`; aggregated enable/disable sends only changed states in
  sleep -> wake -> active order, active waits only when aggregate is non-zero,
  failure restores the prior clock state and does not advance last-sent,
  disable drives all states to 0 (resource release). Linux's active/wake/sleep
  requests go through `rpmh_write`/`rpmh_write_async` (`rpmh.c:170-210,253-272`);
  the backend receives `wait_for_completion=false` for async sleep/wake votes.
- RSC MMIO facts are recorded for the future transport glue
  (`sm8150.dtsi:4444-4460`: apps RSC base `0x18200000`, 3 x `0x10000` DRV
  windows, drv-id 2, TCS offset `0xd00`, active/sleep/wake/control counts
  2/3/3/1; register offsets in `rpmh-rsc.c:157-193`). T-M1-11 exposes these
  constants but does not implement the RSC interrupt/TCS transport.

## Pending evidence / deliberate limits

- The backend must provide the GCC MMIO, delay, RPMh send and mapped cmd-db
  plumbing; no MMIO/IRQ/TCS transport is implemented here.
- Rate selection uses the pinned table and parent selector, but GPLL0
  main/even rates are not read or verified on device; UFS/USB output
  frequency verification and the per-clock min/max ranges remain for
  T-M1-13/T-M1-14 and on-device T-M1-16.
- Remaining RPMh clocks from `sm8150_rpmh_clocks` (LN_BB/RF/IPA/QPIC etc.),
  RPMh power domains (`rpmhpds`), BCM vote state machines, GDSD/power
  domains, resets (BCR), PHY clocks and UFS ICE core setup are out of scope
  for this task. `sm8150_rpmh_vote` + command DB lookup are the generic
  building blocks for later consumers.
- MND fractional dividers, DFS, thermal/DVFS, display/GPU clocks and full
  clock tree are not implemented. No boot-arg, retry or unsourced delay is
  added; polling bounds 200/500 and 1/10 us delays are exactly the pinned
  Linux constants.

## Verification

- `./tools/build drivers` compiles and runs `sm8150_clock_rpmh_host` alongside
  the other modules.
- `tests/test_clock_rpmh_driver.py` checks board/header/facts sync, pinned
  source citations, module wiring and mutations that must fail the C host test
  (opened critical disable, wrong FSM status value, wrong CXO_A mask, missing
  RCG mode mask clear, missing cmd-db bounds check).

## Real-device GCC MMIO + RPMh RSC/TCS backend (T-M1-24)

`include/sm8150_clock_rpmh_backend.h` + `src/sm8150_clock_rpmh_backend.c`
provide the concrete backend for the portable clock/RPMh module:

- `sm8150_clock_rpmh_hw_bind()` takes caller-mapped GCC and RSC driver-window
  pointers plus the mapped `aop_cmd_db` image, probes the RSC version
  (`DRV_PRNT_CHLD_CONFIG` at `+0x0c`: `max_tcs` bits for drv-id 2 and
  `ncpt`), validates the board TCS counts (ACTIVE 2 / SLEEP 3 / WAKE 3,
  sequential offsets 0/2/5 per DT order and Linux probe), writes the active
  TCS IRQ-enable mask, and fills `struct sm8150_clock_rpmh_backend`.
- GCC `mmio_read32/write32` translate absolute `SM8150_CLOCK_GCC_BASE+offset`
  addresses over the mapped window with alignment/range/overflow checks;
  `delay_us` forwards to the injected XNU delay callback.
- RPMh `rpmh_send` mirrors pinned mainline `drivers/soc/qcom/rpmh-rsc.c`:
  - version 2.7 vs 3.0 register tables (`:157-193`), TCS stride 672,
    CMD_MSGID LEN|WRITE|RESP_REQ, CMD_ENABLE bits, AMC enable/trigger
    sequence (`__tcs_set_trigger :383-406`) with `write_tcs_reg_sync`
    readback polling up to 1,000,000 x 1 us (`:230-248`);
  - active TCS: reclaim completed TCS via IRQ_STATUS -> CMD_ENABLE=0 +
    IRQ_CLEAR (`tcs_tx_done :440-480`), reject conflicting in-flight
    addresses/all-busy (no wait/retry), trigger, bounded completion poll
    (10 s `RPMH_TIMEOUT_MS` from `drivers/soc/qcom/rpmh.c:25` with 1 us poll
    step); asynchronous sends return after trigger and are reclaimed on the
    next call;
  - sleep/wake TCS: slot allocation/reuse over `tcs_count * ncpt` slots with
    the same single-TCS contiguous rule as Linux `find_slots` (`:706-740`);
    slots are written without AP trigger; writes/readbacks propagate errors
    immediately; no interrupts are used.
- `tests/test_clock_rpmh_backend.c` (`sm8150_clock_rpmh_backend_host`) covers
  bind validation (config/ncpt/window/version), v2.7/v3.0 register offsets,
  GCC absolute-address bounds, active sync/async/conflict/busy sequences,
  delay failure propagation, sleep/wake slot placement/reuse/exhaustion,
  cmd-db `xo.lvl` resolution and portable `sm8150_clock_enable` GCC + CXO
  votes through the real backend. `tests/test_kernel_boot_glue.py` mutates
  v3 offsets, inflight conflict check, IRQ_CLEAR ack and trigger bit; all
  must fail the host test.

Pending device evidence (T-M1-16): actual RSC version (2.7 vs 3.0), TCS
config/`ncpt` values, completion latency/status behavior, GCC halt bits and
output frequencies, cmd-db contents/aux data. RSC interrupts, CONTROL TCS
wakeup data, power domains, BCM state machines, remaining clocks, fractional
MND dividers and DVFS/thermal remain out of scope (see limits above).
