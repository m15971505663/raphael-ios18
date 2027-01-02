"""Host tests for boot/adt (T-M0-10).

These tests catch ADT binary framing errors (truncation/trailing bytes/
bad lengths/duplicate properties), missing required nodes/properties,
non-deterministic or wrong identity overlay generation, missing manifest
hashes, private lock resolution/hash mismatches, and CLI failures.
Fixtures are synthetic ADTs — no Apple private template is used or required.
"""
from __future__ import annotations

import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADT_DIR = ROOT / "boot" / "adt"
ADT_CLI = ADT_DIR / "adt.py"
sys.path.insert(0, str(ADT_DIR))
import adtlib  # noqa: E402


def _prop(key: str, value: bytes, flag: int = 0) -> bytes:
    key_raw = key.encode("utf-8") + b"\0"
    key_raw = key_raw.ljust(32, b"\0")
    raw_len = len(value) | (flag << 31)
    return key_raw + struct.pack("<I", raw_len) + value + b"\0" * ((-len(value)) & 3)


def _node(props: list[tuple[str, bytes, int]], children: list[bytes]) -> bytes:
    out = struct.pack("<II", len(props), len(children))
    for key, value, flag in props:
        out += _prop(key, value, flag)
    return out + b"".join(children)


def _s(value: str) -> bytes:
    return value.encode("utf-8") + b"\0"


def synthetic_template() -> bytes:
    product = _node(
        [
            ("name", _s("product"), 0),
            ("product-name", _s("iPhone X"), 0),
            ("product-description", _s("iPhone X"), 0),
        ],
        [],
    )
    chosen = _node(
        [
            ("name", _s("chosen"), 0),
            ("crypto-hash-method", _s("sha2-384"), 0),
            ("unique-chip-id", b"\0" * 8, 0),
            ("chip-id", b"\0" * 4, 0),
            ("osenvironment", b"\0" * 32, 0),
        ],
        [],
    )
    root = _node(
        [
            ("name", _s("device-tree"), 0),
            ("model", _s("iPhone10,3"), 0),
            ("target-type", _s("D22"), 0),
            ("target-sub-type", _s("D22AP"), 0),
            ("compatible", _s("D22AP") + _s("iPhone10,3") + _s("AppleARM"), 0),
            ("#address-cells", struct.pack("<I", 2), 0),
            ("#size-cells", struct.pack("<I", 2), 0),
            ("device_type", _s("bootrom"), 0),
            ("ref-prop", _s("syscfg/example"), 1),
        ],
        [product, chosen],
    )
    return root


def board_data(**overrides) -> dict:
    adt = {
        "model": "iPhone10,3",
        "target_type": "D22",
        "target_sub_type": "D22AP",
        "compatible": ["D22AP", "iPhone10,3", "AppleARM"],
        "product_name": "iPhone X",
        "crypto_hash_method": "sha2-384",
        "unique_chip_id": "required",
    }
    adt.update(overrides)
    return {"adt": adt}


def board_toml_text(**overrides) -> str:
    adt = board_data(**overrides)["adt"]
    lines = ["schema_version = 1", "", "[adt]"]
    for key in (
        "model",
        "target_type",
        "target_sub_type",
        "product_name",
        "crypto_hash_method",
        "unique_chip_id",
    ):
        lines.append(f'{key} = "{adt[key]}"')
    compat = ", ".join(f'"{x}"' for x in adt["compatible"])
    lines.append(f"compatible = [{compat}]")
    return "\n".join(lines) + "\n"


class AdtFormatTest(unittest.TestCase):
    def test_parse_serialize_roundtrip_byte_identical(self) -> None:
        template = synthetic_template()
        root = adtlib.parse_adt(template)
        self.assertEqual(adtlib.serialize_adt(root), template)
        counts = adtlib.tree_counts(root)
        self.assertEqual(counts.nodes, 3)
        self.assertEqual(counts.properties, 17)
        self.assertEqual(root.name, "device-tree")
        self.assertEqual(root.child("product").name, "product")
        # High-bit property flag is preserved.
        ref = root.require("ref-prop", "/")
        self.assertEqual(ref.flag, 1)
        self.assertEqual(adtlib.serialize_adt(root), template)

    def test_set_chosen_properties_clears_placeholder_flags(self) -> None:
        # Catches kernel-facing ADT regression: XNU SecureDT reads the raw
        # 32-bit property length word; a set bit-31 placeholder flag makes
        # ASSERT_PROP_IN_DT compute a bound past DTEnd and panic during
        # pe_identify_machine's SecureDTFindEntry walk.
        template = synthetic_template()
        out = adtlib.set_chosen_properties(
            template, {"raphael-boot-version": "0.1.0"}
        )
        image = adtlib.parse_adt(out)
        ref = image.require("ref-prop", "/")
        self.assertEqual(ref.flag, 0)
        self.assertEqual(ref.value, _s("syscfg/example"))
        chosen = image.child("chosen")
        self.assertEqual(
            chosen.require("raphael-boot-version", "/chosen").value,
            _s("0.1.0"),
        )
        idx = out.index(b"ref-prop".ljust(32, b"\0"))
        raw_len = struct.unpack_from("<I", out, idx + 32)[0]
        self.assertEqual(raw_len, len(_s("syscfg/example")))
        self.assertNotEqual(out, template)
        self.assertEqual(
            out,
            adtlib.set_chosen_properties(
                template, {"raphael-boot-version": "0.1.0"}
            ),
        )

    def test_parse_rejects_malformed_adt(self) -> None:
        good = synthetic_template()
        cases = {
            "short": b"\x00\x00",
            "truncated": good[:-1],
            "trailing": good + b"\x00",
            "duplicate-prop": _node(
                [
                    ("name", _s("device-tree"), 0),
                    ("model", _s("iPhone10,3"), 0),
                    ("model", _s("iPhone10,3"), 0),
                ],
                [],
            ),
            "unterminated-key": struct.pack("<II", 1, 0)
            + b"A" * 32
            + struct.pack("<I", 0),
            "empty-key": struct.pack("<II", 1, 0)
            + b"\0" * 32
            + struct.pack("<I", 0),
            "value-overflow": struct.pack("<II", 1, 0)
            + _s("name").ljust(32, b"\0")
            + struct.pack("<I", 999),
        }
        for name, data in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(adtlib.AdtError):
                    adtlib.parse_adt(data)

    def test_parse_rejects_missing_root_name(self) -> None:
        data = _node([("model", _s("iPhone10,3"), 0)], [])
        with self.assertRaises(adtlib.AdtError) as ctx:
            adtlib.parse_adt(data)
        self.assertIn("missing 'name'", str(ctx.exception))


def synthetic_cpu_template() -> bytes:
    """Synthetic two-CPU template with the D22AP placeholder zero timebase."""
    def cpu_node(index: int) -> bytes:
        return _node(
            [
                ("name", _s(f"cpu{index}"), 0),
                ("device_type", _s("cpu"), 0),
                ("state", _s("running" if index == 0 else "waiting"), 0),
                ("cluster-type", b"E\0", 0),
                ("reg", struct.pack("<I", index), 0),
                ("cpu-id", struct.pack("<I", index), 0),
                ("cluster-core-id", struct.pack("<I", index), 0),
                ("l2-cache-id", struct.pack("<I", index), 0),
                ("AAPL,phandle", struct.pack("<I", 0x20 + index), 0),
                ("timebase-frequency", struct.pack("<Q", 0), 0),
                ("clock-frequency", struct.pack("<Q", 0), 0),
                ("function-enable_core", struct.pack("<I", 0), 0),
            ],
            [],
        )
    cpus = _node(
        [
            ("name", _s("cpus"), 0),
            ("#address-cells", struct.pack("<I", 1), 0),
            ("#size-cells", struct.pack("<I", 0), 0),
            ("AAPL,phandle", struct.pack("<I", 0x10), 0),
        ],
        [cpu_node(0), cpu_node(1)],
    )
    root = adtlib.parse_adt(synthetic_template())
    root.children.append(adtlib.parse_adt(cpus))
    return adtlib.serialize_adt(root)


def cpu_board_data() -> dict:
    return {
        "core_count": 8,
        "timebase_frequency_hz": 19200000,
        "cpu0_max_frequency_hz": 1785600000,
        "core": [
            {"index": index, "mpidr": f"0x{index * 0x100:x}"}
            for index in range(8)
        ],
    }


class AdtGenerateTest(unittest.TestCase):
    def test_generate_applies_identity_and_preserves_other_properties(self) -> None:
        template = synthetic_template()
        board = board_data(
            model="iPhone11,8",
            target_type="N104",
            target_sub_type="D22AP",
            compatible=["D22AP", "iPhone11,8", "AppleARM"],
            product_name="iPhone XR",
            crypto_hash_method="sha2-384",
        )
        out, manifest = adtlib.generate_adt(adtlib.parse_adt(template), board)
        self.assertNotEqual(out, template)
        image = adtlib.parse_adt(out)
        self.assertEqual(image.require("model", "/").value, _s("iPhone11,8"))
        self.assertEqual(image.require("target-type", "/").value, _s("N104"))
        self.assertEqual(image.require("target-sub-type", "/").value, _s("D22AP"))
        self.assertEqual(
            image.require("compatible", "/").value,
            _s("D22AP") + _s("iPhone11,8") + _s("AppleARM"),
        )
        product = image.child("product")
        self.assertEqual(product.require("product-name", "/product").value, _s("iPhone XR"))
        self.assertEqual(
            product.require("product-description", "/product").value,
            _s("iPhone X"),
        )
        chosen = image.child("chosen")
        self.assertEqual(
            chosen.require("crypto-hash-method", "/chosen").value,
            _s("sha2-384"),
        )
        self.assertEqual(image.require("device_type", "/").value, _s("bootrom"))
        self.assertEqual(image.require("ref-prop", "/").flag, 1)
        self.assertEqual(manifest["required_fields_present"], True)
        self.assertIn("/model", manifest["updated_properties"])
        self.assertIn("/compatible", manifest["updated_properties"])
        self.assertIn("/product/product-name", manifest["updated_properties"])
        self.assertNotIn("/chosen/crypto-hash-method", manifest["updated_properties"])

        # Same board on a fresh tree is byte-deterministic.
        out2, _ = adtlib.generate_adt(adtlib.parse_adt(template), board)
        self.assertEqual(out, out2)

        validated = adtlib.validate_adt(out, board)
        self.assertEqual(validated["sha256"], hashlib.sha256(out).hexdigest())
        self.assertTrue(validated["identity_matches_board"])
        with self.assertRaises(adtlib.AdtError):
            adtlib.validate_adt(out, board_data())

    def test_generate_rejects_missing_required_structure(self) -> None:
        template = synthetic_template()
        root = adtlib.parse_adt(template)
        root.children = [c for c in root.children if c.name != "product"]
        with self.assertRaises(adtlib.AdtError) as ctx:
            adtlib.generate_adt(root, board_data())
        self.assertIn("missing required child node 'product'", str(ctx.exception))

    def test_generate_applies_cpu_timebase_and_extends_to_core_count(self) -> None:
        template = synthetic_cpu_template()
        board = board_data()
        board["cpu"] = cpu_board_data()
        out, manifest = adtlib.generate_adt(adtlib.parse_adt(template), board)
        image = adtlib.parse_adt(out)
        cpus = image.child("cpus")
        self.assertIsNotNone(cpus)
        assert cpus is not None
        self.assertEqual(len(cpus.children), 8)
        self.assertEqual(
            [c.name for c in cpus.children],
            [f"cpu{i}" for i in range(8)],
        )
        running = []
        phandles = []
        for index, node in enumerate(cpus.children):
            tb = node.require("timebase-frequency", f"/cpus/cpu{index}")
            self.assertEqual(int.from_bytes(tb.value, "little"), 19200000)
            reg = node.require("reg", f"/cpus/cpu{index}")
            self.assertEqual(int.from_bytes(reg.value, "little"), index * 0x100)
            self.assertEqual(node.require("state", f"/cpus/cpu{index}").value,
                             b"running\0" if index == 0 else b"waiting\0")
            if node.require("state", f"/cpus/cpu{index}").value == b"running\0":
                running.append(node.name)
            ph = node.require("AAPL,phandle", f"/cpus/cpu{index}")
            phandles.append(int.from_bytes(ph.value, "little"))
            # New nodes must not copy Apple-only callback/MMIO properties.
            if index >= 2:
                self.assertIsNone(node.get("function-enable_core"))
                self.assertIsNone(node.get("cpu-impl-reg"))
        self.assertEqual(running, ["cpu0"])
        self.assertEqual(len(set(phandles)), 8)
        clock = cpus.children[0].require("clock-frequency", "/cpus/cpu0")
        self.assertEqual(int.from_bytes(clock.value, "little"), 1785600000)
        self.assertEqual(manifest["cpu_facts"]["added_cpu_nodes"], ["cpu2", "cpu3", "cpu4", "cpu5", "cpu6", "cpu7"])
        validated = adtlib.validate_adt(out, board)
        self.assertTrue(validated["cpu_facts_valid"])
        out2, _ = adtlib.generate_adt(adtlib.parse_adt(template), board)
        self.assertEqual(out, out2)

    def test_generate_cpu_template_requires_cpu_board_facts(self) -> None:
        template = synthetic_cpu_template()
        with self.assertRaises(adtlib.AdtError) as ctx:
            adtlib.generate_adt(adtlib.parse_adt(template), board_data())
        self.assertIn("missing [cpu] facts", str(ctx.exception))

    def test_validate_rejects_zero_or_wrong_cpu_timebase(self) -> None:
        template = synthetic_cpu_template()
        board = board_data()
        board["cpu"] = cpu_board_data()
        # The raw two-CPU template is rejected before generation.
        with self.assertRaises(adtlib.AdtError) as ctx:
            adtlib.validate_adt(template, board)
        self.assertIn("CPU nodes, expected 8", str(ctx.exception))
        out, _ = adtlib.generate_adt(adtlib.parse_adt(template), board)
        root = adtlib.parse_adt(out)
        cpu0 = root.child("cpus").child("cpu0")
        cpu0.require("timebase-frequency", "/cpus/cpu0").value = struct.pack("<Q", 0)
        with self.assertRaises(adtlib.AdtError) as ctx:
            adtlib.validate_adt(adtlib.serialize_adt(root), board)
        self.assertIn("timebase-frequency", str(ctx.exception))
        root = adtlib.parse_adt(out)
        cpu1 = root.child("cpus").child("cpu1")
        cpu1.require("timebase-frequency", "/cpus/cpu1").value = struct.pack("<Q", 24000000)
        with self.assertRaises(adtlib.AdtError) as ctx:
            adtlib.validate_adt(adtlib.serialize_adt(root), board)
        self.assertIn("timebase-frequency", str(ctx.exception))
        root = adtlib.parse_adt(out)
        root.child("cpus").child("cpu1").require("reg", "/cpus/cpu1").value = struct.pack("<I", 0x999)
        with self.assertRaises(adtlib.AdtError) as ctx:
            adtlib.validate_adt(adtlib.serialize_adt(root), board)
        self.assertIn("/reg", str(ctx.exception))

        root = adtlib.parse_adt(template)
        root.properties = [p for p in root.properties if p.key != "model"]
        with self.assertRaises(adtlib.AdtError) as ctx:
            adtlib.generate_adt(root, board_data())
        self.assertIn("missing required property 'model'", str(ctx.exception))

    def test_invalid_board_adt_fields_rejected(self) -> None:
        template = adtlib.parse_adt(synthetic_template())
        for overrides in (
            {"model": ""},
            {"target_type": "D22\0x"},
            {"compatible": []},
            {"compatible": "D22AP"},
            {"compatible": ["D22AP", ""]},
            {"product_name": 123},
            {"crypto_hash_method": ""},
            {"unique_chip_id": ""},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(adtlib.AdtError):
                    adtlib.generate_adt(adtlib.parse_adt(synthetic_template()), board_data(**overrides))


class AdtPrivateLockTest(unittest.TestCase):
    def test_resolve_template_from_firmware_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "boards" / "raphael").mkdir(parents=True)
            (root / "inputs" / "apple" / "d22ap").mkdir(parents=True)
            template = root / "inputs" / "apple" / "d22ap" / "base.adt"
            template.write_bytes(synthetic_template())
            digest = hashlib.sha256(template.read_bytes()).hexdigest()
            (root / "boards" / "raphael" / "board.toml").write_text(
                board_toml_text() + 'template_lock_entry = "apple.d22ap"\n',
                encoding="utf-8",
            )
            lock = root / "boards" / "raphael" / "firmware.lock.toml"
            lock.write_text(
                "schema_version = 1\n\n[apple.d22ap]\n"
                'adt = "inputs/apple/d22ap/base.adt"\n'
                f'adt_sha256 = "{digest}"\n',
                encoding="utf-8",
            )
            path, sha = adtlib.resolve_template_from_lock(root)
            self.assertEqual(path, template)
            self.assertEqual(sha, digest)

            template.write_bytes(template.read_bytes() + b"X")
            with self.assertRaises(adtlib.AdtError) as ctx:
                adtlib.resolve_template_from_lock(root)
            self.assertIn("sha256 mismatch", str(ctx.exception))

            lock.unlink()
            with self.assertRaises(adtlib.AdtError) as ctx:
                adtlib.resolve_template_from_lock(root)
            self.assertIn("lock not found", str(ctx.exception))


class AdtCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.template = self.root / "template.adt"
        self.template.write_bytes(synthetic_template())
        self.board = self.root / "board.toml"
        self.board.write_text(board_toml_text(), encoding="utf-8")
        self.out = self.root / "out" / "kernel.adt"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ADT_CLI), *args], capture_output=True, text=True
        )

    def test_cli_generate_and_validate(self) -> None:
        cp = self.run_cli(
            "generate",
            "--template", str(self.template),
            "--board", str(self.board),
            "--output", str(self.out),
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertTrue(self.out.is_file())
        manifest_path = self.out.with_name(self.out.name + ".manifest.json")
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["output_sha256"], hashlib.sha256(self.out.read_bytes()).hexdigest())
        self.assertEqual(manifest["template_sha256"], hashlib.sha256(self.template.read_bytes()).hexdigest())
        self.assertEqual(manifest["board_sha256"], hashlib.sha256(self.board.read_bytes()).hexdigest())
        self.assertEqual(manifest["identity"]["unique_chip_id"], "required")

        cp = self.run_cli("validate", str(self.out), "--board", str(self.board), "--json")
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        payload = json.loads(cp.stdout)
        self.assertTrue(payload["identity_matches_board"])
        self.assertEqual(payload["sha256"], manifest["output_sha256"])

        # Changing board identity without regenerating must fail validation.
        self.board.write_text(board_toml_text(model="iPhone11,8"), encoding="utf-8")
        cp = self.run_cli("validate", str(self.out), "--board", str(self.board))
        self.assertEqual(cp.returncode, 1)
        self.assertIn("FAIL:", cp.stderr)

    def test_cli_generate_failures(self) -> None:
        cp = self.run_cli(
            "generate",
            "--template", str(self.root / "missing.adt"),
            "--board", str(self.board),
            "--output", str(self.out),
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("adt generate: FAIL:", cp.stderr)

        bad_board = self.root / "bad-board.toml"
        bad_board.write_text("schema_version = 1\n[adt]\nmodel = ''\n", encoding="utf-8")
        cp = self.run_cli(
            "generate",
            "--template", str(self.template),
            "--board", str(bad_board),
            "--output", str(self.out),
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("adt generate: FAIL:", cp.stderr)

    def test_cli_validate_rejects_corrupt_adt(self) -> None:
        bad = self.root / "bad.adt"
        bad.write_bytes(synthetic_template()[:-1])
        cp = self.run_cli("validate", str(bad), "--board", str(self.board))
        self.assertEqual(cp.returncode, 1)
        self.assertIn("adt validate: FAIL:", cp.stderr)


class AdtChosenBinaryPropertiesTest(unittest.TestCase):
    """T-M1-42: raw binary /chosen properties for XNU random-seed."""

    def test_binary_values_roundtrip_exact_flag_cleared_and_input_untouched(self) -> None:
        template = synthetic_template()
        original = bytes(template)
        seed = b"\x00\xffraphael-seed\x00\x00" + bytes(range(256))
        extra = bytearray(b"\x00\x01\xfe\xff\x00")

        out = adtlib.set_chosen_binary_properties(
            template, {"random-seed": seed, "extra-bin": extra}
        )
        self.assertEqual(template, original)
        image = adtlib.parse_adt(out)
        chosen = image.child("chosen")
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen.require("random-seed", "/chosen").value, seed)
        self.assertEqual(chosen.require("extra-bin", "/chosen").value, bytes(extra))
        self.assertEqual(chosen.require("random-seed", "/chosen").flag, 0)
        self.assertEqual(image.require("ref-prop", "/").flag, 0)
        self.assertEqual(
            chosen.require("crypto-hash-method", "/chosen").value, _s("sha2-384")
        )
        # Raw serialized 32-bit length word for random-seed must have bit 31 clear.
        key_offset = out.index(b"random-seed".ljust(32, b"\0"))
        raw_length = struct.unpack_from("<I", out, key_offset + 32)[0]
        self.assertEqual(raw_length & 0x80000000, 0)
        self.assertEqual(raw_length, len(seed))

        # bytearray input also accepted and not mutated.
        buf = bytearray(template)
        buf_copy = bytearray(buf)
        out2 = adtlib.set_chosen_binary_properties(buf, {"random-seed": seed})
        self.assertEqual(buf, buf_copy)
        self.assertEqual(
            adtlib.parse_adt(out2).require_child("chosen", "/").require("random-seed", "/chosen").value,
            seed,
        )
        self.assertEqual(
            adtlib.set_chosen_binary_properties(out, {"random-seed": seed}), out
        )

        # Re-setting the same key overwrites without stacking duplicate entries.
        replaced = adtlib.set_chosen_binary_properties(
            out, {"random-seed": b"\x01\x00\xff"}
        )
        r_chosen = adtlib.parse_adt(replaced).require_child("chosen", "/")
        matches = [p for p in r_chosen.properties if p.key == "random-seed"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].value, b"\x01\x00\xff")
        # Other binary properties already on /chosen are preserved.
        self.assertEqual(
            r_chosen.require("extra-bin", "/chosen").value, bytes(extra)
        )

    def test_binary_properties_reject_invalid_inputs(self) -> None:
        template = synthetic_template()
        bad_cases = [
            (template, {}),
            (template, []),
            (template, None),
            (template, {"random-seed": b""}),
            (template, {"random-seed": b"a" * 4097}),
            (template, {"random-seed": "not-bytes"}),
            (template, {"random-seed": None}),
            (template, {"random-seed": [1, 2, 3]}),
            (template, {"": b"x"}),
            (template, {"bad\0key": b"x"}),
            (template, {"k" * 32: b"x"}),
            (template, {1: b"x", "ok": b"y"}),
            ("not-bytes", {"random-seed": b"x"}),
            (1234, {"random-seed": b"x"}),
        ]
        for data, props in bad_cases:
            with self.subTest(props=props):
                with self.assertRaises(adtlib.AdtError):
                    adtlib.set_chosen_binary_properties(data, props)

        # 31-byte key and max 4096-byte value are accepted boundaries.
        ok = adtlib.set_chosen_binary_properties(
            template, {"k" * 31: b"\x00" * 4096}
        )
        self.assertEqual(
            adtlib.parse_adt(ok).require_child("chosen", "/").require("k" * 31, "/chosen").value,
            b"\x00" * 4096,
        )

        # Missing /chosen (or missing required structure) raises AdtError.
        root = adtlib.parse_adt(template)
        root.children = [c for c in root.children if c.name != "chosen"]
        no_chosen = adtlib.serialize_adt(root)
        with self.assertRaises(adtlib.AdtError):
            adtlib.set_chosen_binary_properties(no_chosen, {"random-seed": b"\x01" * 64})

    def test_max_value_size_override_and_validation(self) -> None:
        template = synthetic_template()
        big = bytes(range(256)) * 32
        self.assertEqual(len(big), 8192)
        with self.assertRaises(adtlib.AdtError):
            adtlib.set_chosen_binary_properties(template, {"big": big})
        out = adtlib.set_chosen_binary_properties(
            template, {"big": big}, max_value_size=0x2000
        )
        chosen = adtlib.parse_adt(out).require_child("chosen", "/")
        self.assertEqual(chosen.require("big", "/chosen").value, big)
        key_offset = out.index(b"big".ljust(32, b"\0"))
        raw_length = struct.unpack_from("<I", out, key_offset + 32)[0]
        self.assertEqual(raw_length & 0x80000000, 0)
        self.assertEqual(raw_length, 8192)

        out2 = adtlib.set_chosen_binary_properties(
            template, {"big": big}, max_value_size=8192
        )
        self.assertEqual(out2, out)
        with self.assertRaises(adtlib.AdtError):
            adtlib.set_chosen_binary_properties(
                template, {"big": big + b"x"}, max_value_size=8192
            )
        for bad_size in (0, -1, True, 4096.5):
            with self.subTest(max_value_size=bad_size):
                with self.assertRaises(adtlib.AdtError):
                    adtlib.set_chosen_binary_properties(
                        template, {"seed": b"\x01" * 64}, max_value_size=bad_size
                    )

    def test_binary_and_string_injection_coexist_without_overwrite(self) -> None:
        template = synthetic_template()
        seed = b"\x00\xff\x00seed-with-nul"
        step1 = adtlib.set_chosen_properties(
            template, {"raphael-boot-version": "0.1.0"}
        )
        step2 = adtlib.set_chosen_binary_properties(step1, {"random-seed": seed})
        step3 = adtlib.set_chosen_properties(
            step2, {"raphael-kernel-sha256": "ab" * 32}
        )
        for blob in (step2, step3):
            chosen = adtlib.parse_adt(blob).require_child("chosen", "/")
            self.assertEqual(chosen.require("random-seed", "/chosen").value, seed)
            self.assertEqual(
                chosen.require("raphael-boot-version", "/chosen").value, _s("0.1.0")
            )
        final_chosen = adtlib.parse_adt(step3).require_child("chosen", "/")
        self.assertEqual(
            final_chosen.require("raphael-kernel-sha256", "/chosen").value,
            _s("ab" * 32),
        )


if __name__ == "__main__":
    unittest.main()
