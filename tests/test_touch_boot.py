"""Host tests for the T-M2-21 GT9886 touch boot state machine.

These tests catch:
  - doze/命令/分块协议常量漂移（doze 0x30F0/0x3100、0xAA/0xBB/0xCC、
    命令 0x80/0x81/0x82/0x83/0xFF、轮询上界 10/30、>32 large 阈值）；
  - 寄存器地址打包字节序错误（每次 I2C 写事务前 2 字节必须是大端寄存器
    地址）或 254B 分块步长错误（max_transfer - 2，784B 必须拆成
    254+254+254+22 共 4 次写事务）；
  - 3 字节命令帧补码错误（{cmd,0x00,(0-cmd)}，三字节和 mod 256 == 0）；
  - large 握手顺序错误（0xFF -> 0x80 -> 0x82 -> 配置 -> 0x83 -> 0xFF）与
    small 路径多发 0x83、异常 cmd_flag 不重发 0x80、doze 状态非 0xAA/0xBB
    不重发 0xAA、轮询上界放宽或丢失；
  - doze disable_refs 引用计数在硬件失败时被污染（成功才更新计数）、
    不平衡 enable 触碰硬件；
  - I2C/GPIO/延时回调失败被隐式重试（必须 fail-fast 一次传播）、
    784B 配置校验失败仍发起 I2C、cfg_addr 越界时写半个块；
  - freestanding C 核心混入 libc 依赖（nm -u 未定义符号必须为 0）；
  - 缓冲区越界/未定义行为（严格 UBSan；ASan 在本机 shadow 无法映射时以
    最小探针确认环境原因后跳过本地运行，CI runner 上真实执行）；
  - 任何被 5 个 C 源码变异（大端写反、分块不扣地址头、跳过 0x82 握手、
    命令补码清零、命令空闲轮询上界放宽）静默放过的回归。

独立 Python 参考模型（本文件不读 C 源码推导逻辑）按协议事实独立实现同一
状态机，对 50 组随机合法 784B 配置与 8 个脚本化边界场景逐字节比对 C
--dump 事件流（PWR/RST/DELAY/RD/WR/RESULT），两端任何字节差异都会失败。
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "touch-boot"
HEADER = MODULE_DIR / "include" / "touch_boot.h"
SOURCE = MODULE_DIR / "src" / "touch_boot.c"
HOST_TEST = MODULE_DIR / "tests" / "test_touch_boot.c"
README = MODULE_DIR / "README.md"
BOARD = ROOT / "boards" / "raphael" / "board.toml"

FLAGS = [
    "-std=c11",
    "-O2",
    "-fno-builtin",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wsign-conversion",
]

# Frozen board facts fed to the C dump binary (mirrors board.toml [touch]).
DUMP_BOARD = {
    "i2c_addr7": 93,
    "i2c_max_transfer": 256,
    "power_on_delay_us": 300000,
    "reset_assert_us": 2000,
    "reset_release_ms": 100,
    "reset_assert_level": 0,
    "reset_release_level": 1,
    "vdd_pin": 98,
    "avdd_pin": 100,
    "reset_pin": 54,
}
DUMP_REGS = {"cfg_addr": 0x8047, "command_addr": 0x8046}

# Protocol facts the model is written against (pinned GT9886 vendor driver).
CFG_LEN = 784
DOZE_CTRL = 0x30F0
DOZE_STAT = 0x3100
DOZE_DISABLE_DATA = 0xAA
DOZE_CLOSE_OK = 0xBB
DOZE_ENABLE_DATA = 0xCC
CMD_START = 0x80
CMD_SMALL = 0x81
CMD_PREPARE_OK = 0x82
CMD_END = 0x83
CMD_READY = 0xFF
CMD_FREE_RETRIES = 10
CFG_READY_RETRIES = 30
DOZE_RETRIES = 10
POLL_DELAY_US = 10000
DOZE_SETTLE_DELAY_US = 1000
SMALL_MAX = 32

ERR_CMD_NOT_READY = -8
ERR_PREPARE_TIMEOUT = -9
ERR_DOZE_DISABLE_TIMEOUT = -10


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _compile(compiler: str, out: Path, *sources: Path,
             extra: list[str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [compiler, *FLAGS, f"-I{MODULE_DIR / 'include'}", *(extra or []),
         *[str(p) for p in sources], "-o", str(out)],
        capture_output=True, text=True,
    )


def _compile_and_run(compiler: str, out: Path, *sources: Path,
                     extra: list[str] | None = None,
                     argv: list[str] | None = None) -> subprocess.CompletedProcess:
    built = _compile(compiler, out, *sources, extra=extra)
    if built.returncode != 0:
        return built
    return subprocess.run([str(out), *(argv or [])],
                          capture_output=True, text=True)


class _XorShift32:
    """Deterministic PRNG independent of the stdlib random implementation."""

    def __init__(self, seed: int) -> None:
        self.state = seed & 0xFFFFFFFF or 0x9E3779B9

    def next(self) -> int:
        s = self.state
        s ^= (s << 13) & 0xFFFFFFFF
        s ^= s >> 17
        s ^= (s << 5) & 0xFFFFFFFF
        self.state = s
        return s

    def below(self, bound: int) -> int:
        return self.next() % bound


# ----------------------------------------------------------------------
# Independent Python reference model (written from the protocol facts,
# not from the C source).
# ----------------------------------------------------------------------

def _frame(reg: int, payload: bytes) -> bytes:
    return bytes(((reg >> 8) & 0xFF, reg & 0xFF)) + payload


def _cmd_frame(command_addr: int, cmd: int) -> bytes:
    return _frame(command_addr, bytes((cmd, 0x00, (0x100 - cmd) & 0xFF)))


def _model_send_raw(cfg: bytes, script: bytes, board: dict, regs: dict):
    """Return (events, rc, disable_refs) mirroring the C state machine."""
    events: list[str] = []
    script_pos = 0

    def rd(reg: int, length: int) -> bytes:
        nonlocal script_pos
        data = script[script_pos:script_pos + length]
        data = data + b"\x00" * (length - len(data))
        script_pos += length
        events.append(
            f"RD {reg:04X} {length} {data.hex().upper()}"
        )
        return data

    def wr(frame: bytes) -> int:
        events.append(f"WR {len(frame)} {frame.hex().upper()}")
        return 0  # dump mode injects no bus errors

    def delay(us: int) -> int:
        events.append(f"DELAY {us}")
        return 0

    max_transfer = board["i2c_max_transfer"]
    addr = regs["cfg_addr"]
    cmd_addr = regs["command_addr"]

    def wr_chunked(reg: int, payload: bytes) -> int:
        chunk_max = max_transfer - 2
        pos = 0
        while pos < len(payload):
            chunk = min(len(payload) - pos, chunk_max)
            rc = wr(_frame(reg, payload[pos:pos + chunk]))
            if rc != 0:
                return rc
            reg = (reg + chunk) & 0xFFFF
            pos += chunk
        return 0

    def write_reg_byte(reg: int, value: int) -> int:
        return wr_chunked(reg, bytes((value,)))

    def doze_disable(refs: int):
        if refs > 0:
            return 0, refs + 1
        rc = write_reg_byte(DOZE_CTRL, DOZE_DISABLE_DATA)
        if rc != 0:
            return rc, refs
        rc = delay(DOZE_SETTLE_DELAY_US)
        if rc != 0:
            return rc, refs
        for _ in range(DOZE_RETRIES):
            status = rd(DOZE_STAT, 1)[0]
            if status == DOZE_CLOSE_OK:
                return 0, 1
            if status != DOZE_DISABLE_DATA:
                rc = write_reg_byte(DOZE_CTRL, DOZE_DISABLE_DATA)
                if rc != 0:
                    return rc, refs
            rc = delay(POLL_DELAY_US)
            if rc != 0:
                return rc, refs
        return ERR_DOZE_DISABLE_TIMEOUT, refs

    def doze_enable(refs: int):
        if refs == 0:
            return -11, refs
        if refs > 1:
            return 0, refs - 1
        rc = write_reg_byte(DOZE_CTRL, DOZE_ENABLE_DATA)
        if rc != 0:
            return rc, refs
        return 0, 0

    def wait_command_free() -> int:
        for _ in range(CMD_FREE_RETRIES):
            flag = rd(cmd_addr, 1)[0]
            if flag == CMD_READY:
                return 0
            rc = delay(POLL_DELAY_US)
            if rc != 0:
                return rc
        return ERR_CMD_NOT_READY

    def wait_cfg_cmd_ready() -> int:
        for _ in range(CFG_READY_RETRIES):
            buf = rd(cmd_addr, 3)
            if buf[0] == CMD_PREPARE_OK:
                return 0
            if buf[0] != CMD_START:
                rc = wr(_cmd_frame(cmd_addr, CMD_START))
                if rc != 0:
                    return rc
            rc = delay(POLL_DELAY_US)
            if rc != 0:
                return rc
        return ERR_PREPARE_TIMEOUT

    refs = 0
    rc, refs = doze_disable(refs)
    if rc != 0:
        return events, rc, refs

    if len(cfg) > SMALL_MAX:
        rc = wait_command_free()
        if rc == 0:
            rc = wr(_cmd_frame(cmd_addr, CMD_START))
        if rc == 0:
            rc = wait_cfg_cmd_ready()
        if rc == 0:
            rc = wr_chunked(addr, cfg)
        if rc == 0:
            rc = wr(_cmd_frame(cmd_addr, CMD_END))
        if rc == 0:
            rc = wait_command_free()
    else:
        rc = wait_command_free()
        if rc == 0:
            rc = wr_chunked(addr, cfg)
        if rc == 0:
            rc = wr(_cmd_frame(cmd_addr, CMD_SMALL))

    restore_rc, refs = doze_enable(refs)
    if rc != 0:
        return events, rc, refs
    return events, restore_rc, refs


def _model_dump(cfg: bytes, script: bytes) -> list[str]:
    """Full expected --dump event stream for one scripted run."""
    b = DUMP_BOARD
    events = [
        f"PWR {b['vdd_pin']} 1",
        f"PWR {b['avdd_pin']} 1",
        f"DELAY {b['power_on_delay_us']}",
        f"RST {b['reset_pin']} {b['reset_assert_level']}",
        f"DELAY {b['reset_assert_us']}",
        f"RST {b['reset_pin']} {b['reset_release_level']}",
        f"DELAY {b['reset_release_ms'] * 1000}",
    ]
    line_events, rc, refs = _model_send_raw(cfg, script, b, DUMP_REGS)
    events.extend(line_events)
    events.append(f"RESULT {rc} {refs} {1}")
    return events


def _gen_valid_cfg(rng: _XorShift32) -> bytes:
    """Deterministic random valid 784-byte normandy config."""
    cfg = bytearray(784)
    cfg[0] = 0x5A
    cfg[1] = rng.below(256)
    pos = 4
    count = 0
    while pos < 784:
        remaining = 784 - pos
        if remaining > 40:
            bag_len = 3 + rng.below(31)  # 3..33, remaining - bag_len >= 8
        else:
            bag_len = remaining  # final bag covers exactly to 784
        cfg[pos] = (count + 1) & 0xFF
        cfg[pos + 1] = (bag_len - 3) & 0xFF
        for i in range(2, bag_len - 1):
            cfg[pos + i] = rng.next() & 0xFF
        cfg[pos + bag_len - 1] = (
            0x100 - (sum(cfg[pos:pos + bag_len - 1]) & 0xFF)
        ) & 0xFF
        pos += bag_len
        count += 1
    cfg[2] = count & 0xFF
    cfg[3] = (0x100 - (sum(cfg[0:3]) & 0xFF)) & 0xFF
    return bytes(cfg)


class TouchBootSourceContractTest(unittest.TestCase):
    def test_header_constants_match_protocol_values(self) -> None:
        text = HEADER.read_text(encoding="utf-8")
        macros = dict(re.findall(
            r"^#define[ \t]+([A-Z0-9_]+)[ \t]+(0x[0-9a-fA-F]+u?|\d+u?)[ \t]*$",
            text, re.MULTILINE,
        ))

        def value(name: str) -> int:
            self.assertIn(name, macros, msg=f"missing macro {name}")
            return int(macros[name].rstrip("uU"), 0)

        self.assertEqual(value("TOUCH_BOOT_GT9886_CFG_LEN"), 784)
        self.assertEqual(value("TOUCH_BOOT_REG_DOZE_CTRL"), 0x30F0)
        self.assertEqual(value("TOUCH_BOOT_REG_DOZE_STAT"), 0x3100)
        self.assertEqual(value("TOUCH_BOOT_DOZE_DISABLE_DATA"), 0xAA)
        self.assertEqual(value("TOUCH_BOOT_DOZE_CLOSE_OK_DATA"), 0xBB)
        self.assertEqual(value("TOUCH_BOOT_DOZE_ENABLE_DATA"), 0xCC)
        self.assertEqual(value("TOUCH_BOOT_CMD_START_SEND_CFG"), 0x80)
        self.assertEqual(value("TOUCH_BOOT_CMD_SEND_SMALL_CFG"), 0x81)
        self.assertEqual(value("TOUCH_BOOT_CMD_SEND_CFG_PREPARE_OK"), 0x82)
        self.assertEqual(value("TOUCH_BOOT_CMD_END_SEND_CFG"), 0x83)
        self.assertEqual(value("TOUCH_BOOT_CMD_REG_READY"), 0xFF)
        self.assertEqual(value("TOUCH_BOOT_WAIT_CMD_FREE_RETRIES"), 10)
        self.assertEqual(value("TOUCH_BOOT_WAIT_CFG_READY_RETRIES"), 30)
        self.assertEqual(value("TOUCH_BOOT_WAIT_DOZE_RETRIES"), 10)
        self.assertEqual(value("TOUCH_BOOT_POLL_DELAY_US"), 10000)
        self.assertEqual(value("TOUCH_BOOT_DOZE_SETTLE_DELAY_US"), 1000)
        self.assertEqual(value("TOUCH_BOOT_CFG_SMALL_MAX"), 32)
        self.assertEqual(value("TOUCH_BOOT_I2C_MAX_TRANSFER_MIN"), 32)
        self.assertEqual(value("TOUCH_BOOT_I2C_MAX_TRANSFER_MAX"), 512)

    def test_c_core_is_freestanding_without_libc(self) -> None:
        header_text = HEADER.read_text(encoding="utf-8")
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertEqual(
            sorted(re.findall(r"^\s*#\s*include\s+<([^>]+)>", header_text,
                              re.MULTILINE)),
            ["stdbool.h", "stddef.h", "stdint.h"],
        )
        self.assertEqual(
            re.findall(r"^\s*#\s*include\s+<", source_text, re.MULTILINE),
            [],
            msg="source must not include any system header",
        )
        for forbidden in ("malloc", "calloc", "realloc", "free(", "memcpy",
                          "memset", "memmove", "stdio", "stdlib", "string.h"):
            self.assertNotIn(forbidden, source_text,
                             msg=f"portable core must not use {forbidden}")

    def test_readme_documents_semantics_and_deviations(self) -> None:
        text = README.read_text(encoding="utf-8")
        for snippet in (
            "disable_refs",
            "TOUCH_BOOT_ERR_DOZE_UNBALANCED",
            "goodix_ts_i2c.c:444-495",
            "goodix_ts_i2c.c:856-887",
            "goodix_ts_i2c.c:937-1014",
            "518-575",
            "goodix_ts_core.c:1175-1186",
            "无隐式总线重试",
            "GOODIX_BUS_RETRY_TIMES",
            "large",
            "0x81",
            "784",
            "254",
        ):
            self.assertIn(snippet, text, msg=f"README must document {snippet}")

    def test_dump_board_inputs_match_board_toml(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))["touch"]
        self.assertEqual(board["i2c_addr"], 0x5D)
        self.assertEqual(DUMP_BOARD["i2c_addr7"], board["i2c_addr"])
        self.assertEqual(DUMP_BOARD["i2c_max_transfer"],
                         board["i2c_max_transfer"])
        self.assertEqual(DUMP_BOARD["power_on_delay_us"],
                         board["power_on_delay_us"])
        self.assertEqual(DUMP_BOARD["reset_assert_us"],
                         board["reset_assert_us"])
        self.assertEqual(DUMP_BOARD["reset_release_ms"],
                         board["reset_release_ms"])
        self.assertEqual(DUMP_BOARD["reset_assert_level"],
                         board["reset_assert_level"])
        self.assertEqual(DUMP_BOARD["reset_release_level"],
                         board["reset_release_level"])
        self.assertEqual(DUMP_BOARD["vdd_pin"], board["vdd_gpio"])
        self.assertEqual(DUMP_BOARD["avdd_pin"], board["avdd_gpio"])
        self.assertEqual(DUMP_BOARD["reset_pin"], board["reset_gpio"])
        self.assertEqual(board["register_addr_bytes"], 2)


class TouchBootBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.compiler = _compiler()
        if self.compiler is None:
            self.skipTest("no host C compiler available")

    def test_host_test_baseline_compiles_warning_free_and_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run(
                self.compiler, Path(tmp) / "touch_boot_host", SOURCE,
                HOST_TEST,
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"baseline build/run failed:\n{result.stderr}",
            )
            self.assertIn("PASS", result.stdout)

    def test_freestanding_object_has_zero_undefined_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "touch_boot.o"
            built = subprocess.run(
                [self.compiler, *FLAGS, "-ffreestanding",
                 f"-I{MODULE_DIR / 'include'}", "-c", str(SOURCE),
                 "-o", str(obj)],
                capture_output=True, text=True,
            )
            self.assertEqual(built.returncode, 0,
                             msg=f"object build failed:\n{built.stderr}")
            nm = shutil.which("llvm-nm") or shutil.which("nm")
            self.assertIsNotNone(nm, msg="nm required for symbol check")
            symbols = subprocess.run([nm, "-u", str(obj)],
                                     capture_output=True, text=True)
            self.assertEqual(symbols.returncode, 0, msg=symbols.stderr)
            undefined = [line for line in symbols.stdout.splitlines()
                         if line.strip()]
            self.assertEqual(
                undefined, [],
                msg="freestanding core object must have no undefined symbols",
            )

    def test_undefined_behavior_sanitizer_run_is_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run(
                self.compiler, Path(tmp) / "touch_boot_ubsan", SOURCE,
                HOST_TEST,
                extra=["-g", "-fsanitize=undefined", "-fno-sanitize-recover=all"],
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"UBSan build/run failed:\n{result.stderr}",
            )
            self.assertIn("PASS", result.stdout)

    def test_address_sanitizer_run_is_clean_or_environment_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run(
                self.compiler, Path(tmp) / "touch_boot_asan", SOURCE,
                HOST_TEST,
                extra=["-g", "-fsanitize=address,undefined",
                       "-fno-sanitize-recover=all"],
            )
            if result.returncode != 0:
                # Minimal probe: an empty main with ASan. If even that
                # cannot map the shadow, this host cannot run ASan at all
                # (environment limitation, not a code defect); CI runners
                # execute this run for real.
                probe_src = Path(tmp) / "asan_probe.c"
                probe_src.write_text("int main(void) { return 0; }\n")
                probe = _compile_and_run(
                    self.compiler, Path(tmp) / "asan_probe", probe_src,
                    extra=["-fsanitize=address"],
                )
                if probe.returncode != 0:
                    self.skipTest(
                        "host cannot map the ASan shadow (minimal empty-main "
                        "probe fails identically); the ASan build runs on CI"
                    )
            self.assertEqual(
                result.returncode, 0,
                msg=f"ASan/UBSan run failed:\n{result.stderr}",
            )
            self.assertNotIn("ERROR: AddressSanitizer", result.stderr)
            self.assertNotIn("runtime error", result.stderr)


class TouchBootReferenceModelTest(unittest.TestCase):
    """Byte-exact comparison of the C --dump event stream against the
    independent Python model."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.compiler = _compiler()
        if cls.compiler is None:
            raise unittest.SkipTest("no host C compiler available")
        cls.tmp = tempfile.TemporaryDirectory()
        dump = Path(cls.tmp.name) / "touch_boot_dump"
        built = _compile(cls.compiler, dump, SOURCE, HOST_TEST)
        if built.returncode != 0:
            cls.tmp.cleanup()
            raise AssertionError(f"dump build failed:\n{built.stderr}")
        cls.dump = dump

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def _run_dump(self, cfg: bytes, script: bytes) -> list[str]:
        result = subprocess.run(
            [str(self.dump), "--dump", cfg.hex(),
             ",".join(f"{b:02X}" for b in script)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(
            result.returncode, 0,
            msg=f"dump run failed:\n{result.stderr}",
        )
        return result.stdout.strip().splitlines()

    def test_reference_model_50_random_configs(self) -> None:
        rng = _XorShift32(0x1D0C21)
        happy = bytes((DOZE_CLOSE_OK, CMD_READY, CMD_PREPARE_OK, 0x00, 0x00,
                       CMD_READY))
        for case in range(50):
            with self.subTest(case=case):
                cfg = _gen_valid_cfg(rng)
                self.assertEqual(len(cfg), CFG_LEN)
                self.assertEqual(sum(cfg[:4]) & 0xFF, 0)
                actual = self._run_dump(cfg, happy)
                expected = _model_dump(cfg, happy)
                self.assertEqual(
                    actual, expected,
                    msg=f"case {case}: C event stream diverges from the "
                        f"independent model",
                )

    def test_reference_model_edge_scenarios(self) -> None:
        rng = _XorShift32(0x5EED)
        cfg = _gen_valid_cfg(rng)
        small = bytes(range(0x20, 0x40))          # 32 bytes
        large = bytes(range(0x40, 0x61))          # 33 bytes
        zeros = lambda n: bytes(n)                # noqa: E731
        scenarios = (
            ("small-32B", small, bytes((DOZE_CLOSE_OK, CMD_READY))),
            ("large-33B", large, bytes((DOZE_CLOSE_OK, CMD_READY,
                                        CMD_PREPARE_OK, 0x00, 0x00,
                                        CMD_READY))),
            ("cmd-not-ready-once", cfg,
             bytes((DOZE_CLOSE_OK, 0x00, CMD_READY, CMD_PREPARE_OK, 0x00,
                    0x00, CMD_READY))),
            ("prepare-anomaly-resend", cfg,
             bytes((DOZE_CLOSE_OK, CMD_READY, 0x00, 0x00, 0x00,
                    CMD_PREPARE_OK, 0x00, 0x00, CMD_READY))),
            ("doze-retry-once", cfg,
             bytes((0x00, DOZE_CLOSE_OK, CMD_READY, CMD_PREPARE_OK, 0x00,
                    0x00, CMD_READY))),
            ("doze-disable-timeout", cfg, zeros(DOZE_RETRIES)),
            ("cmd-free-timeout", cfg,
             bytes((DOZE_CLOSE_OK,)) + zeros(CMD_FREE_RETRIES)),
            ("prepare-timeout", large,
             bytes((DOZE_CLOSE_OK, CMD_READY)) + zeros(3 * CFG_READY_RETRIES)),
        )
        for name, payload, script in scenarios:
            with self.subTest(scenario=name):
                actual = self._run_dump(payload, script)
                expected = _model_dump(payload, script)
                self.assertEqual(
                    actual, expected,
                    msg=f"scenario {name}: C event stream diverges from the "
                        f"independent model",
                )
        # The timeout scenarios really do end in the documented errors.
        for name, payload, script in (
            ("doze-disable-timeout", cfg, zeros(DOZE_RETRIES)),
            ("cmd-free-timeout", cfg,
             bytes((DOZE_CLOSE_OK,)) + zeros(CMD_FREE_RETRIES)),
            ("prepare-timeout", large,
             bytes((DOZE_CLOSE_OK, CMD_READY)) + zeros(3 * CFG_READY_RETRIES)),
        ):
            with self.subTest(scenario=f"{name}-result"):
                result_line = self._run_dump(payload, script)[-1]
                self.assertTrue(result_line.startswith("RESULT -"),
                                msg=f"{name} must end in an error result")

    def test_model_matches_expected_chunk_boundaries(self) -> None:
        rng = _XorShift32(0xC0DE)
        cfg = _gen_valid_cfg(rng)
        happy = bytes((DOZE_CLOSE_OK, CMD_READY, CMD_PREPARE_OK, 0x00, 0x00,
                       CMD_READY))
        lines = self._run_dump(cfg, happy)
        wr_lines = [line for line in lines if line.startswith("WR ")]
        cfg_writes = [line for line in wr_lines
                      if line.startswith("WR 256") or line.startswith("WR 24")]
        self.assertEqual(
            [line.split()[1] for line in cfg_writes],
            ["256", "256", "256", "24"],
            msg="784B config must split into 254+254+254+22 (4 transactions)",
        )
        starts = [0x8047, 0x8047 + 254, 0x8047 + 508, 0x8047 + 762]
        for line, start in zip(cfg_writes, starts):
            frame = bytes.fromhex(line.split()[2])
            self.assertEqual((frame[0] << 8) | frame[1], start)
        self.assertEqual(cfg_writes[0].split()[2][4:].upper(),
                         cfg[:254].hex().upper())
        self.assertEqual(cfg_writes[3].split()[2][4:].upper(),
                         cfg[762:].hex().upper())


class TouchBootMutationTest(unittest.TestCase):
    """Each mutation compiles (rc == 0) and must fail the host test at
    runtime with a FAIL: diagnostic, proving the suite catches the seeded
    defect."""

    def setUp(self) -> None:
        self.compiler = _compiler()
        if self.compiler is None:
            self.skipTest("no host C compiler available")

    def _mutate_source(self, old: str, new: str, defect: str) -> None:
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertEqual(
            source_text.count(old), 1,
            msg=f"mutation anchor for {defect} must match exactly once",
        )
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "src").mkdir()
            (work / "src" / "touch_boot.c").write_text(
                source_text.replace(old, new, 1), encoding="utf-8"
            )
            built = _compile(
                self.compiler, work / "mutated",
                work / "src" / "touch_boot.c", HOST_TEST,
            )
            self.assertEqual(
                built.returncode, 0,
                msg=f"mutated source must still compile for {defect}:\n"
                    f"{built.stderr}",
            )
            result = subprocess.run([str(work / "mutated")],
                                    capture_output=True, text=True)
            self.assertNotEqual(
                result.returncode, 0,
                msg=f"host test must fail when {defect}\n"
                    f"stdout={result.stdout}",
            )
            self.assertIn(
                "FAIL:", result.stdout + result.stderr,
                msg=f"mutation for {defect} must fail at a runtime assertion",
            )

    def test_mutation_writes_little_endian_register_address(self) -> None:
        self._mutate_source(
            "        frame[0] = (uint8_t)(((uint32_t)reg >> 8) & 0xFFu);\n"
            "        frame[1] = (uint8_t)((uint32_t)reg & 0xFFu);\n",
            "        frame[0] = (uint8_t)((uint32_t)reg & 0xFFu);\n"
            "        frame[1] = (uint8_t)(((uint32_t)reg >> 8) & 0xFFu);\n",
            "register addresses are written little-endian on the wire",
        )

    def test_mutation_chunks_without_deducting_address_bytes(self) -> None:
        self._mutate_source(
            "    const uint32_t chunk_max = board->i2c_max_transfer - 2u;\n",
            "    const uint32_t chunk_max = board->i2c_max_transfer;\n",
            "chunks ignore the 2-byte register address header",
        )

    def test_mutation_skips_cfg_prepare_handshake(self) -> None:
        self._mutate_source(
            "    for (tries = 0u; tries < TOUCH_BOOT_WAIT_CFG_READY_RETRIES; tries++) {\n",
            "    if (1) { return TOUCH_BOOT_OK; }\n"
            "    for (tries = 0u; tries < TOUCH_BOOT_WAIT_CFG_READY_RETRIES; tries++) {\n",
            "the 0x82 prepare handshake is skipped and config is written "
            "immediately",
        )

    def test_mutation_zeroes_command_frame_checksum(self) -> None:
        self._mutate_source(
            "    frame[4] = (uint8_t)((0u - (uint32_t)cmd) & 0xFFu);\n",
            "    frame[4] = 0x00u;\n",
            "command frames no longer carry the 0-sum checksum byte",
        )

    def test_mutation_relaxes_command_free_poll_bound(self) -> None:
        self._mutate_source(
            "    for (tries = 0u; tries < TOUCH_BOOT_WAIT_CMD_FREE_RETRIES; tries++) {\n",
            "    for (tries = 0u; tries < 100u; tries++) {\n",
            "the command-free poll bound exceeds the vendor budget of 10",
        )


if __name__ == "__main__":
    unittest.main()
