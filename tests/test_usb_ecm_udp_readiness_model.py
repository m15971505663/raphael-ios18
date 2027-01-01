# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host-only dual-implementation readiness model for USB CDC-ECM + UDP 5140 logs.

T-M1-PRE-08. Pure standard library, offline, <5 s. All MACs are synthetic
locally-administered unicast constants; no network, /tmp or private files.

What these tests catch (AGENTS.md section 4.6):
  - breaking the dependency DAG between GDSC/PHY power, core clock votes, MAC
    property validity, controller reset/enum-enable, host ECM enumeration,
    ECM data altsetting 1 link-up, kernel-log sink readiness and UDP TX;
  - accepting a text/17-byte ASCII MAC string or multicast/all-zero MAC instead
    of 6 raw unicast non-zero bytes (adtlib.py vs xnu_usb glue byte contract);
  - enabling EP0/enumeration progress when neither XNU polled pumping nor a
    working GIC/IRQ path exists (IRQ timeout stalls event-pump stages);
  - moving kernel-log hook readiness ahead of USB controller init, or losing
    altsetting 1 / clock-rpmh initialization prerequisites;
  - drift between the documented source anchors (property names, 6-byte size
    check, core/0004 bsd_init hook order, VID:PID/UDP port observation fields)
    and the real repository files.

Mutations covered (assertNotEqual on fixed affected scenarios):
  M1 relax MAC validation from 6-byte binary to arbitrary non-empty strings;
  M2 ignore GIC/IRQ not-ready constraints when polled mode is disabled;
  M3 move log-hook readiness before USB controller initialization and allow
     UDP frame readiness from the hook alone.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import random
import unittest
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------------------
# Source-traced constants (relative repo paths:line numbers; no private data).
# ---------------------------------------------------------------------------
MAC_LEN = 6  # boot/adt/adtlib.py:550; sm8150_usb_xnu_glue.c:235
MULTICAST_MASK = 0x01  # boot/adt/adtlib.py:553; sm8150_usb_xnu_glue.c:244
UDP_LOG_PORT = 5140  # include/sm8150_usb.h:80; boards/raphael/board.toml:721
FRAME_OVERHEAD = 42  # include/sm8150_usb.h:247 (14 eth + 20 ipv4 + 8 udp)
MAX_LOG_PAYLOAD = 1472  # include/sm8150_usb.h:249 (1500 - 20 - 8)
ECM_DATA_ALT_ACTIVE = 1  # include/sm8150_usb.h:205
GIC_SPI_DWC3 = 133  # include/sm8150_usb_glue.h:51 (recorded, unused by polled path)
POLL_INTERVAL_US = 1000  # include/sm8150_usb_glue.h:59 (1 ms XNU pump interval)
GDSC_TIMEOUT_US = 1500  # include/sm8150_usb_glue.h:69
FASTBOOT_VID_PID = "18d1:d00d"  # tools/lib/early_observe.py:41
ECM_VID_PIDS = frozenset({"0525:a4a1", "1209:0001"})  # early_observe.py:42

# Synthetic locally-administered unicast MACs (never a real device address).
SYNTH_LOCAL_MAC = bytes.fromhex("020000000001")
SYNTH_PEER_MAC = bytes.fromhex("020000000002")

# Eight readiness stage nodes from the task card.
STAGE_PHY_GDSC = "phy_gdsc_power_ready"
STAGE_CORE_CLOCK = "core_clock_vote"
STAGE_MAC_VALID = "mac_property_valid"
STAGE_CTRL_RESET = "usb_ctrl_reset_enum"
STAGE_HOST_ENUM = "host_enum_ecm"
STAGE_ECM_LINK = "ecm_link_up"
STAGE_LOG_HOOK = "log_hook_registered_target_ready"
STAGE_UDP_SEND = "udp_frame_sendable"
STAGES: tuple[str, ...] = (
    STAGE_PHY_GDSC,
    STAGE_CORE_CLOCK,
    STAGE_MAC_VALID,
    STAGE_CTRL_RESET,
    STAGE_HOST_ENUM,
    STAGE_ECM_LINK,
    STAGE_LOG_HOOK,
    STAGE_UDP_SEND,
)

# Partial order matching real code dependencies:
# - MAC bytes are read from /chosen before GDSC/clocks in xnu_glue.c:275-279,
#   so MAC validation has no hardware dependency (parallel with PHY/GDSC).
# - GDSC power-on (glue.c:544) precedes CXO clock vote (glue.c:566); GCC branch
#   clocks follow in sm8150_usb_init (sm8150_usb.c:469). Model groups them in
#   CORE_CLOCK after PHY/GDSC.
# - Controller reset/run-stop + EP0 enable (sm8150_usb.c:465-475,601-642) and
#   xfer init (glue.c:605) gate both host enumeration and kernel-log sink bind
#   (sink registered at glue.c:619-622 after sm8150_usb_init succeeded).
# - Host enumeration requires pump/EP0 handling; ECM link ready requires
#   configured + data_alt == 1 (sm8150_usb_xfer.c:470-478); UDP log frame TX
#   requires ecm_ready plus a registered sink (glue.c:458-460, 645-651).
BASE_DEPS: dict[str, tuple[str, ...]] = {
    STAGE_PHY_GDSC: (),
    STAGE_CORE_CLOCK: (STAGE_PHY_GDSC,),
    STAGE_MAC_VALID: (),
    STAGE_CTRL_RESET: (STAGE_PHY_GDSC, STAGE_CORE_CLOCK, STAGE_MAC_VALID),
    STAGE_HOST_ENUM: (STAGE_CTRL_RESET,),
    STAGE_ECM_LINK: (STAGE_HOST_ENUM,),
    STAGE_LOG_HOOK: (STAGE_CTRL_RESET,),
    STAGE_UDP_SEND: (STAGE_ECM_LINK, STAGE_LOG_HOOK),
}

# Stages that cannot complete without either polled event-pump iterations or
# a working GIC/IRQ path (DWC3 events -> EP0 / SET_INTERFACE handling).
EVENT_PUMP_STAGES = frozenset({STAGE_HOST_ENUM, STAGE_ECM_LINK})


@dataclass(frozen=True)
class Policy:
    """Mutation knobs used only to build the three negative mutants."""

    deps: Mapping[str, tuple[str, ...]] = field(default_factory=lambda: BASE_DEPS)
    mac_lenient: bool = False
    ignore_irq_gate: bool = False


BASE_POLICY = Policy()


def is_valid_unicast_mac(value: Any) -> bool:
    """Exact 6-byte, non-zero, unicast rule (adtlib.py:549-555, xnu_glue.c:235-249)."""
    if not isinstance(value, (bytes, bytearray)) or len(value) != MAC_LEN:
        return False
    if all(b == 0 for b in value):
        return False
    return (value[0] & MULTICAST_MASK) == 0


def _check_mac(value: Any, policy: Policy) -> bool:
    if policy.mac_lenient:
        # Mutant M1: accept arbitrary-length text strings as "MAC".
        return isinstance(value, str) and len(value) > 0
    return is_valid_unicast_mac(value)


def default_context() -> dict[str, Any]:
    """Mirror XNU M1 defaults: polled pump on, GIC not ready (PRE-04 finding)."""
    return {
        "mac_local": SYNTH_LOCAL_MAC,
        "mac_peer": SYNTH_PEER_MAC,
        "clock_backend_initialized": True,  # bringup inits clock-rpmh in arm_init
        "polled_mode": True,  # xnu_usb_thread always polls in current code
        "gic_irq_ready": False,  # RAPHAEL pe_init_fiq is an empty stub
        "irq_timed_out": False,
        "altsetting_1": True,
    }


def _local_ok(stage: str, ctx: Mapping[str, Any], policy: Policy) -> bool:
    """Stage-local condition independent of other stages' completion."""
    if stage == STAGE_MAC_VALID:
        return _check_mac(ctx.get("mac_local"), policy) and _check_mac(
            ctx.get("mac_peer"), policy
        )
    if stage == STAGE_CORE_CLOCK:
        # sm8150_clock_enable returns ERR_NOT_INITIALIZED unless clock-rpmh
        # was initialized (clock-rpmh/src/sm8150_clock_rpmh.c:835-837).
        return ctx.get("clock_backend_initialized") is True
    if stage in EVENT_PUMP_STAGES:
        if not policy.ignore_irq_gate:
            polled = ctx.get("polled_mode") is True
            irq_ready = ctx.get("gic_irq_ready") is True
            irq_timeout = (
                ctx.get("irq_timed_out") is True and not polled
            )
            if not (polled or irq_ready) or irq_timeout:
                return False
        if stage == STAGE_ECM_LINK:
            return ctx.get("altsetting_1") is True
    elif stage == STAGE_ECM_LINK:
        return ctx.get("altsetting_1") is True
    return True


@dataclass(frozen=True)
class ModelSnapshot:
    """Comparable output of both implementations."""

    reached: frozenset[str]
    can_enter: frozenset[str]
    all_ready: bool
    udp_frame_sendable: bool

    def as_tuple(self) -> tuple[Any, ...]:
        return (
            self.reached,
            self.can_enter,
            self.all_ready,
            self.udp_frame_sendable,
        )


def _snapshot_from_reached(
    reached: Iterable[str], failed: Iterable[str], ctx: Mapping[str, Any], policy: Policy
) -> ModelSnapshot:
    reach_set = frozenset(reached)
    fail_set = frozenset(failed)
    deps = policy.deps
    can_enter = frozenset(
        s
        for s in STAGES
        if s not in fail_set
        and all(d in reach_set for d in deps[s])
        and _local_ok(s, ctx, policy)
    )
    return ModelSnapshot(
        reached=reach_set,
        can_enter=can_enter,
        all_ready=len(reach_set) == len(STAGES) and not (reach_set & fail_set),
        udp_frame_sendable=STAGE_UDP_SEND in reach_set,
    )


def closed_form_evaluate(
    completed: Iterable[str],
    failed: Iterable[str] = (),
    ctx: Mapping[str, Any] | None = None,
    policy: Policy = BASE_POLICY,
) -> ModelSnapshot:
    """Implementation A: dependency-closure fixed point over set equations.

    A stage is reachable iff it is in `completed`, not in `failed`, its local
    gate passes, and ALL of its dependencies are themselves reachable. Starting
    from the empty set (least fixed point), downstream stages whose prerequisite
    was merely asserted in `completed` but failed/invalid cannot bootstrap.
    """
    evidence = frozenset(completed)
    fail_set = frozenset(failed)
    context = default_context() if ctx is None else ctx
    deps = policy.deps
    reach: set[str] = set()
    while True:
        additions = {
            s
            for s in STAGES
            if s in evidence
            and s not in fail_set
            and all(d in reach for d in deps[s])
            and _local_ok(s, context, policy)
        }
        if additions.issubset(reach):
            break
        reach.update(additions)
    return _snapshot_from_reached(reach, fail_set, context, policy)


class EventReplaySimulator:
    """Implementation B: step-by-step event replay state machine.

    Maintains per-stage state slots (idle -> waiting -> done / failed), an
    adjacency-indexed worklist queue and explicit IRQ timeout latches. Events
    may arrive in any order: completion evidence that arrives before its
    prerequisites sits in `waiting` until prerequisite transitions fire.
    """

    def __init__(
        self, ctx: Mapping[str, Any] | None = None, policy: Policy = BASE_POLICY
    ) -> None:
        self.ctx = dict(default_context() if ctx is None else ctx)
        self.policy = policy
        self.dependents: dict[str, list[str]] = {s: [] for s in STAGES}
        for s in STAGES:
            for d in policy.deps[s]:
                self.dependents[d].append(s)
        self.evidence: set[str] = set()
        self.failed: set[str] = set()
        self.state: dict[str, str] = {s: "idle" for s in STAGES}
        self.irq_timeouts = 0
        self.rejections = 0
        self._propagate()

    def _next_state(self, stage: str) -> str:
        if stage in self.failed:
            return "failed"
        if stage not in self.evidence:
            return "idle"
        deps_done = all(self.state[d] == "done" for d in self.policy.deps[stage])
        if deps_done and _local_ok(stage, self.ctx, self.policy):
            return "done"
        return "waiting"

    def _propagate(self) -> None:
        queue = deque(STAGES)
        while queue:
            stage = queue.popleft()
            new_state = self._next_state(stage)
            if new_state != self.state[stage]:
                self.state[stage] = new_state
                for nxt in self.dependents[stage]:
                    queue.append(nxt)

    def apply(self, event: tuple[Any, ...]) -> None:
        kind = event[0]
        if kind == "complete":
            stage = event[1]
            if stage in self.failed:
                self.rejections += 1
            else:
                self.evidence.add(stage)
        elif kind == "fail":
            self.failed.add(event[1])
            self.evidence.discard(event[1])
        elif kind == "ctx":
            self.ctx[event[1]] = event[2]
        elif kind == "irq_timeout":
            self.irq_timeouts += 1
            if not self.ctx.get("polled_mode"):
                self.ctx["irq_timed_out"] = True
        elif kind == "irq_clear":
            self.ctx["irq_timed_out"] = False
        else:
            raise ValueError(f"unknown simulator event kind: {kind!r}")
        self._propagate()

    def run(self, events: Iterable[tuple[Any, ...]]) -> "EventReplaySimulator":
        for event in events:
            self.apply(event)
        return self

    def snapshot(self) -> ModelSnapshot:
        reached = frozenset(s for s in STAGES if self.state[s] == "done")
        return _snapshot_from_reached(
            reached, self.failed, self.ctx, self.policy
        )


def topological_orders() -> list[tuple[str, ...]]:
    """Enumerate all valid topological orders of the base dependency DAG."""
    orders: list[tuple[str, ...]] = []

    def backtrack(prefix: tuple[str, ...], used: frozenset[str]) -> None:
        if len(prefix) == len(STAGES):
            orders.append(prefix)
            return
        for s in STAGES:
            if s in used:
                continue
            if all(d in used for d in BASE_DEPS[s]):
                backtrack(prefix + (s,), used | {s})

    backtrack((), frozenset())
    return orders


class UsbEcmUdpReadinessModelTests(unittest.TestCase):
    def assertBothAgree(
        self,
        completed: Iterable[str],
        failed: Iterable[str] = (),
        ctx: Mapping[str, Any] | None = None,
        policy: Policy = BASE_POLICY,
        events: Sequence[tuple[Any, ...]] | None = None,
    ) -> ModelSnapshot:
        comp = tuple(completed)
        fail = tuple(failed)
        closed = closed_form_evaluate(comp, fail, ctx, policy)
        if events is None:
            ev: list[tuple[Any, ...]] = [("ctx", k, v) for k, v in (ctx or {}).items()]
            ev.extend(("complete", s) for s in comp)
            ev.extend(("fail", s) for s in fail)
        else:
            ev = list(events)
        sim = EventReplaySimulator(ctx, policy).run(ev).snapshot()
        self.assertEqual(closed.as_tuple(), sim.as_tuple())
        return closed

    def test_constants_and_synthetic_mac_sanity(self) -> None:
        self.assertEqual(UDP_LOG_PORT, 5140)
        self.assertEqual(MAC_LEN, 6)
        self.assertEqual(FRAME_OVERHEAD, 42)
        self.assertEqual(MAX_LOG_PAYLOAD, 1472)
        self.assertEqual(ECM_DATA_ALT_ACTIVE, 1)
        self.assertEqual(GIC_SPI_DWC3, 133)
        self.assertEqual(POLL_INTERVAL_US, 1000)
        self.assertEqual(GDSC_TIMEOUT_US, 1500)
        self.assertIn("0525:a4a1", ECM_VID_PIDS)
        self.assertTrue(is_valid_unicast_mac(SYNTH_LOCAL_MAC))
        self.assertTrue(is_valid_unicast_mac(SYNTH_PEER_MAC))
        self.assertNotEqual(SYNTH_LOCAL_MAC, SYNTH_PEER_MAC)

    def test_happy_path_default_context_polled_despite_gic_not_ready(self) -> None:
        ctx = default_context()
        self.assertFalse(ctx["gic_irq_ready"])
        self.assertTrue(ctx["polled_mode"])
        snap = self.assertBothAgree(set(STAGES), ctx=ctx)
        self.assertTrue(snap.all_ready)
        self.assertTrue(snap.udp_frame_sendable)
        self.assertEqual(snap.reached, frozenset(STAGES))

    def test_legal_topological_orders_step_by_step(self) -> None:
        orders = topological_orders()
        self.assertGreaterEqual(len(orders), 9)
        # Expand to dozens of distinct legal sequences by inserting benign
        # context refreshes and re-completions of already-done stages.
        sequences = 0
        for order in orders:
            for extra_at in range(len(order) + 1):
                events: list[tuple[Any, ...]] = []
                sim = EventReplaySimulator()
                for idx, stage in enumerate(order):
                    if idx == extra_at:
                        events.append(("ctx", "polled_mode", True))
                        sim.apply(("ctx", "polled_mode", True))
                    events.append(("complete", stage))
                    sim.apply(("complete", stage))
                    closed = closed_form_evaluate(
                        [e[1] for e in events if e[0] == "complete"], (), sim.ctx
                    )
                    self.assertEqual(closed.as_tuple(), sim.snapshot().as_tuple())
                    self.assertTrue(closed.can_enter.issuperset(sim.snapshot().can_enter))
                sequences += 1
                self.assertTrue(sim.snapshot().all_ready)
        self.assertGreaterEqual(sequences, 50)

    def test_shuffled_event_orders_agree_with_closed_form(self) -> None:
        rng = random.Random(20270101)
        for _ in range(250):
            ctx = default_context()
            events: list[tuple[Any, ...]] = [
                ("ctx", "mac_local", SYNTH_LOCAL_MAC),
                ("ctx", "mac_peer", SYNTH_PEER_MAC),
            ]
            stages = list(STAGES)
            rng.shuffle(stages)
            for s in stages:
                events.append(("complete", s))
                if rng.random() < 0.2:
                    events.append(("fail", s))  # failure overrides completion
            # Derive exact failure/evidence state by replaying on simulator and
            # cross-check with closed form fed the final sets.
            sim = EventReplaySimulator(ctx).run(events)
            closed = closed_form_evaluate(
                sim.evidence, sim.failed, sim.ctx
            )
            self.assertEqual(closed.as_tuple(), sim.snapshot().as_tuple())

    def test_missing_prerequisites_subsets(self) -> None:
        all_set = set(STAGES)
        # All 8 single omissions + pairwise omissions (36 cases) + random gaps.
        cases = [{s} for s in STAGES] + [
            {a, b} for i, a in enumerate(STAGES) for b in STAGES[i + 1 :]
        ]
        for missing in cases:
            snap = self.assertBothAgree(all_set - missing)
            self.assertFalse(snap.all_ready)
            self.assertFalse(snap.reached & missing)
        for snap in [
            self.assertBothAgree({STAGE_PHY_GDSC, STAGE_MAC_VALID}),
            self.assertBothAgree({STAGE_LOG_HOOK}),
        ]:
            self.assertFalse(snap.all_ready)

    def test_single_point_failures_block_exact_downstream(self) -> None:
        # Compute expected upstream/downstream purely from BASE_DEPS graph.
        for failed_stage in STAGES:
            downstream = {failed_stage}
            changed = True
            while changed:
                changed = False
                for s, deps in BASE_DEPS.items():
                    if s not in downstream and any(d in downstream for d in deps):
                        downstream.add(s)
                        changed = True
            upstream = set(STAGES) - downstream
            snap = self.assertBothAgree(set(STAGES), {failed_stage})
            self.assertFalse(snap.all_ready)
            self.assertFalse(snap.udp_frame_sendable)
            self.assertEqual(snap.reached, frozenset(upstream))

    def test_mixed_multi_failure_and_out_of_order_replay(self) -> None:
        rng = random.Random(5140)
        for _ in range(200):
            ctx = default_context()
            ctx["altsetting_1"] = rng.choice([True, True, False])
            ctx["clock_backend_initialized"] = rng.choice([True, True, False])
            failed = {s for s in STAGES if rng.random() < 0.2}
            completed = {s for s in STAGES if rng.random() < 0.85}
            stream: list[tuple[Any, ...]] = []
            for s in STAGES:
                stream.append(("complete", s) if s in completed else ("fail", s))
            rng.shuffle(stream)
            sim = EventReplaySimulator(ctx).run(stream)
            closed = closed_form_evaluate(sim.evidence, sim.failed, sim.ctx)
            self.assertEqual(closed.as_tuple(), sim.snapshot().as_tuple())

    def test_mac_format_matrix_strict_6_raw_bytes(self) -> None:
        bad_values: list[Any] = [
            "02:00:00:00:00:01",  # 17-byte ASCII text instead of 6 raw bytes
            b"02:00:00:00:00:01",  # 17 raw bytes of ASCII MAC text
            b"\x02\x00\x00\x00\x00",  # 5 bytes
            b"\x02\x00\x00\x00\x00\x01\x00",  # 7 bytes
            b"\x00\x00\x00\x00\x00\x00",  # all-zero
            b"\x03\x00\x00\x00\x00\x01",  # multicast bit set (group MAC)
            b"\xff\xff\xff\xff\xff\xff",  # broadcast
            None,
            0x020000000001,
        ]
        for val in bad_values:
            ctx = default_context()
            ctx["mac_local"] = val
            snap = self.assertBothAgree(set(STAGES), ctx=ctx)
            self.assertFalse(snap.all_ready, f"mac_local={val!r} accepted")
            self.assertNotIn(STAGE_CTRL_RESET, snap.reached)
            self.assertFalse(snap.udp_frame_sendable)

            ctx2 = default_context()
            ctx2["mac_peer"] = val
            snap2 = self.assertBothAgree(set(STAGES), ctx=ctx2)
            self.assertFalse(snap2.all_ready, f"mac_peer={val!r} accepted")

    def test_gic_irq_polled_and_timeout_matrix(self) -> None:
        for polled in (True, False):
            for irq_ready in (True, False):
                for timed_out in (True, False):
                    ctx = default_context()
                    ctx["polled_mode"] = polled
                    ctx["gic_irq_ready"] = irq_ready
                    ctx["irq_timed_out"] = timed_out
                    snap = self.assertBothAgree(set(STAGES), ctx=ctx)
                    expected_pump_ok = (polled or irq_ready) and not (
                        timed_out and not polled
                    )
                    self.assertEqual(snap.all_ready, expected_pump_ok)
                    self.assertEqual(snap.udp_frame_sendable, expected_pump_ok)

        # Explicit IRQ timeout event on the simulator matches closed form.
        ctx = default_context()
        ctx["polled_mode"] = False
        ctx["gic_irq_ready"] = False
        sim = EventReplaySimulator(ctx)
        for s in STAGES:
            sim.apply(("complete", s))
        self.assertFalse(sim.snapshot().all_ready)  # no pump, no IRQ
        sim.apply(("irq_timeout",))
        self.assertTrue(sim.ctx["irq_timed_out"])
        self.assertBothAgree(sim.evidence, sim.failed, sim.ctx, events=[
            ("complete", s) for s in STAGES
        ] + [("irq_timeout",)])

    def test_clock_backend_uninitialized_blocks_core_clock(self) -> None:
        ctx = default_context()
        ctx["clock_backend_initialized"] = False
        snap = self.assertBothAgree(set(STAGES), ctx=ctx)
        self.assertIn(STAGE_PHY_GDSC, snap.reached)
        self.assertNotIn(STAGE_CORE_CLOCK, snap.reached)
        self.assertNotIn(STAGE_CTRL_RESET, snap.reached)
        self.assertFalse(snap.all_ready)
        # MAC validity is independent and still reachable.
        self.assertIn(STAGE_MAC_VALID, snap.reached)

    def test_altsetting_zero_explains_ecm_seen_but_zero_udp(self) -> None:
        # usb_ecm_seen maps to host_enum_ecm (VID:PID seen), UDP packets need
        # data altsetting 1 (sm8150_usb_glue.c:645, sm8150_usb_xfer.c:475-476).
        ctx = default_context()
        ctx["altsetting_1"] = False
        snap = self.assertBothAgree(set(STAGES), ctx=ctx)
        self.assertIn(STAGE_HOST_ENUM, snap.reached)
        self.assertNotIn(STAGE_ECM_LINK, snap.reached)
        self.assertIn(STAGE_LOG_HOOK, snap.reached)  # sink bound, but no flush
        self.assertFalse(snap.udp_frame_sendable)
        self.assertFalse(snap.all_ready)

    def test_source_contract_anchors_exist_in_repo(self) -> None:
        def read(rel: str) -> str:
            path = REPO_ROOT / rel
            self.assertTrue(path.is_file(), f"missing source file: {rel}")
            return path.read_text(encoding="utf-8")

        adtlib = read("boot/adt/adtlib.py")
        for anchor in (
            "def _validate_runtime_mac(",
            "len(value) != 6",
            '"raphael-usb-mac"',
            '"raphael-usb-peer-mac"',
            "def load_usb_macs_from_device_lock(",
            "device lock missing [private_note].usb_peer_mac",
            "return raw",
        ):
            self.assertIn(anchor, adtlib, f"adtlib anchor missing: {anchor}")

        adt_cli = read("boot/adt/adt.py")
        self.assertIn("--usb-mac-from-lock", adt_cli)
        self.assertIn("load_usb_macs_from_device_lock(", adt_cli)

        xnu_hdr = read("drivers/soc/sm8150/usb/include/sm8150_usb_xnu.h")
        self.assertIn('#define RAPHAEL_USB_XNU_MAC_PROPERTY "raphael-usb-mac"', xnu_hdr)
        self.assertIn(
            '#define RAPHAEL_USB_XNU_PEER_MAC_PROPERTY "raphael-usb-peer-mac"', xnu_hdr
        )

        xnu_glue = read("drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c")
        for anchor in (
            "int raphael_kernel_usb_start(void)",
            'SecureDTLookupEntry(NULL, "/chosen", &chosen)',
            "size != 6u",
            "RAPHAEL_USB_XNU_ERR_MAC",
            "ops.phy_power = NULL;",
            "IOCreateThread(xnu_usb_thread, NULL)",
            "sm8150_usb_glue_poll()",
        ):
            self.assertIn(anchor, xnu_glue, f"xnu glue anchor missing: {anchor}")

        glue = read("drivers/soc/sm8150/usb/src/sm8150_usb_glue.c")
        for anchor in (
            "raphael_kernel_log_set_sink(&sink);",
            "glue_log_emit",
            "sm8150_usb_log_build_frame(",
            "sm8150_usb_xfer_tx_ecm(",
            "sm8150_usb_xfer_ecm_ready(&glue_state.xfer)",
        ):
            self.assertIn(anchor, glue, f"glue anchor missing: {anchor}")

        usb_h = read("drivers/soc/sm8150/usb/include/sm8150_usb.h")
        self.assertIn("#define SM8150_USB_LOG_UDP_PORT 5140u", usb_h)

        patch = read(
            "kernel/patches/xnu-11215.81.4/core/"
            "0004-start-usb-glue-before-root-mount.patch"
        )
        self.assertIn(
            "Subject: [PATCH] core: start USB glue before root mount", patch
        )
        i_net = patch.index("net_init_run();")
        i_usb = patch.index("raphael_kernel_usb_start();")
        i_todr = patch.index("inittodr(0);")
        self.assertTrue(i_net < i_usb < i_todr, "core/0004 hook order drifted")

        observe = read("tools/lib/early_observe.py")
        for anchor in (
            '"udp_packets": packets',
            '"usb_new_ids": sorted',
            '"usb_ecm_seen": self._usb_ecm_seen',
            "ECM_USB_IDS",
        ):
            self.assertIn(anchor, observe, f"early_observe anchor missing: {anchor}")

    def test_mutation_1_mac_relaxed_to_string_is_caught(self) -> None:
        mutant = Policy(mac_lenient=True)
        ctx = default_context()
        # Fixed input: 17-char text strings passed where 6-byte binary expected.
        ctx["mac_local"] = "02:00:00:00:00:01"
        ctx["mac_peer"] = "peer-mac-any-length"

        base = closed_form_evaluate(set(STAGES), ctx=ctx)
        bad = closed_form_evaluate(set(STAGES), ctx=ctx, policy=mutant)
        self.assertNotEqual(base.all_ready, bad.all_ready)
        self.assertNotEqual(base.udp_frame_sendable, bad.udp_frame_sendable)
        self.assertFalse(base.all_ready)
        self.assertTrue(bad.all_ready)

        # The simulator under the same mutant also diverges on the same input.
        events = [("ctx", k, v) for k, v in ctx.items()] + [
            ("complete", s) for s in STAGES
        ]
        sim_base = EventReplaySimulator(policy=BASE_POLICY).run(events).snapshot()
        sim_mut = EventReplaySimulator(policy=mutant).run(events).snapshot()
        self.assertEqual(base.as_tuple(), sim_base.as_tuple())
        self.assertEqual(bad.as_tuple(), sim_mut.as_tuple())
        self.assertNotEqual(sim_base.all_ready, sim_mut.all_ready)

    def test_mutation_2_ignore_gic_when_not_polled_is_caught(self) -> None:
        mutant = Policy(ignore_irq_gate=True)
        ctx = default_context()
        ctx["polled_mode"] = False
        ctx["gic_irq_ready"] = False
        ctx["irq_timed_out"] = True

        base = closed_form_evaluate(set(STAGES), ctx=ctx)
        bad = closed_form_evaluate(set(STAGES), ctx=ctx, policy=mutant)
        self.assertNotEqual(base.all_ready, bad.all_ready)
        self.assertNotEqual(base.reached, bad.reached)
        self.assertFalse(base.all_ready)
        self.assertFalse(base.udp_frame_sendable)
        self.assertTrue(bad.all_ready)

        events = [("complete", s) for s in STAGES] + [("irq_timeout",)]
        sim_base = EventReplaySimulator(ctx).run(events).snapshot()
        sim_mut = EventReplaySimulator(ctx, mutant).run(events).snapshot()
        self.assertEqual(base.as_tuple(), sim_base.as_tuple())
        self.assertEqual(bad.as_tuple(), sim_mut.as_tuple())
        self.assertNotEqual(sim_base.udp_frame_sendable, sim_mut.udp_frame_sendable)

    def test_mutation_3_hook_before_controller_init_is_caught(self) -> None:
        # Mutant M3: log hook has no controller-init prerequisite and UDP TX is
        # declared ready from log-hook alone (bypassing host enum / link up).
        mutant_deps = dict(BASE_DEPS)
        mutant_deps[STAGE_LOG_HOOK] = ()
        mutant_deps[STAGE_UDP_SEND] = (STAGE_LOG_HOOK,)
        mutant = Policy(deps=mutant_deps)
        ctx = default_context()

        # Fixed input: hook + UDP TX claimed done, controller init and ECM
        # link never completed.
        claimed = {
            STAGE_PHY_GDSC,
            STAGE_MAC_VALID,
            STAGE_LOG_HOOK,
            STAGE_UDP_SEND,
        }
        base = closed_form_evaluate(claimed, ctx=ctx)
        bad = closed_form_evaluate(claimed, ctx=ctx, policy=mutant)
        self.assertNotEqual(base.udp_frame_sendable, bad.udp_frame_sendable)
        self.assertNotEqual(base.reached, bad.reached)
        self.assertFalse(base.udp_frame_sendable)
        self.assertTrue(bad.udp_frame_sendable)

        events = [("complete", s) for s in reversed(tuple(claimed))]
        sim_base = EventReplaySimulator(ctx).run(events).snapshot()
        sim_mut = EventReplaySimulator(ctx, mutant).run(events).snapshot()
        self.assertEqual(base.as_tuple(), sim_base.as_tuple())
        self.assertEqual(bad.as_tuple(), sim_mut.as_tuple())
        self.assertNotEqual(sim_base.udp_frame_sendable, sim_mut.udp_frame_sendable)


if __name__ == "__main__":
    unittest.main()
