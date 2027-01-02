"""Host tests for T-M1-09 tools/build boot boot-chain integration/packaging.

These tests catch:
  - non-deterministic boot v2 image/manifest output or wall-clock/path leakage;
  - manifest fields/hashes that disagree with the packed image, payload
    components, enabled modules, board config or profile bootargs;
  - broken bootargs resolution/quoting/profile selection or unknown/
    diagnostic boot-args reaching daily;
  - missing inputs, malformed/identity-mismatched ADT, oversize boot images,
    unknown profile/config mismatches leaving partial output;
  - private/artifact inputs or outputs misplaced inside tracked repository
    paths;
  - production repository configuration truth regression (synthetic inputs
    only, no private Apple/kernel artifacts).
"""
from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "tools" / "build"
INTEGRATE = ROOT / "boot" / "integrate.py"
PACK_DIR = ROOT / "boot" / "pack"
sys.path.insert(0, str(PACK_DIR))
import bootimg  # noqa: E402


def _load_integrate_module():
    loader = importlib.machinery.SourceFileLoader(
        "raphael_boot_integrate_test", str(INTEGRATE)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


integrate = _load_integrate_module()


def _prop(key: str, value: bytes) -> bytes:
    key_raw = key.encode("utf-8") + b"\0"
    key_raw = key_raw.ljust(32, b"\0")
    return key_raw + struct.pack("<I", len(value)) + value + b"\0" * ((-len(value)) & 3)


def _node(props: list[tuple[str, bytes]], children: list[bytes]) -> bytes:
    out = struct.pack("<II", len(props), len(children))
    for key, value in props:
        out += _prop(key, value)
    return out + b"".join(children)


def _s(value: str) -> bytes:
    return value.encode("utf-8") + b"\0"


def synthetic_adt(
    *,
    model: str = "iPhone10,3",
    target_type: str = "D22",
    target_sub_type: str = "D22AP",
    compatible: tuple[str, ...] = ("D22AP", "iPhone10,3", "AppleARM"),
    product_name: str = "iPhone X",
    crypto_hash_method: str = "sha2-384",
) -> bytes:
    product = _node(
        [("name", _s("product")), ("product-name", _s(product_name))], []
    )
    chosen = _node(
        [("name", _s("chosen")), ("crypto-hash-method", _s(crypto_hash_method))],
        [],
    )
    root = _node(
        [
            ("name", _s("device-tree")),
            ("model", _s(model)),
            ("target-type", _s(target_type)),
            ("target-sub-type", _s(target_sub_type)),
            ("compatible", b"".join(_s(item) for item in compatible)),
            ("device_type", _s("bootrom")),
        ],
        [product, chosen],
    )
    return root


BOARD_TEMPLATE = """schema_version = 1

[project]
name = "raphael-ios18"
device = "raphael"
soc = "sm8150"

[adt]
model = "iPhone10,3"
target_type = "D22"
target_sub_type = "D22AP"
compatible = ["D22AP", "iPhone10,3", "AppleARM"]
product_name = "iPhone X"
crypto_hash_method = "sha2-384"
unique_chip_id = "required"

[storage]
sector_size = 4096
boot_size_bytes = "0x8000000"
"""

PROFILES = {
    "daily": ["console", "raphael_boot_mode"],
    "debug": ["console", "raphael_debug"],
    "recovery": [],
}

SUBSYSTEM_MANIFEST = """schema_version = 1
name = "core-kernel"
status = "porting"
description = "fixture subsystem"
depends = []
modules = ["common/sample"]
host_tests = []
device_smoke = []
boot_args = [
  { name = "console", kind = "daily", default = "ttyS0", owner = "core-kernel", source = "fixture" },
  { name = "raphael_boot_mode", kind = "daily", default = "quiet mode", owner = "core-kernel", source = "fixture" },
  { name = "raphael_debug", kind = "debug-only", default = "1", owner = "core-kernel", source = "fixture" },
]
evidence = []
next_action = "fixture"
limits = []
"""

SAMPLE_MODULE_JSON = {
    "schema_version": 1,
    "name": "sample",
    "subsystem": "core-kernel",
    "description": "fixture module",
    "sources": ["sample.c"],
    "include_dirs": [],
    "depends": [],
    "exports": [],
    "tests": [],
    "link_check": {
        "symbol": "raphael_sample_probe",
        "marker": "raphael-sample-marker",
    },
}


class BootIntegrateFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir(parents=True)
        self.out = self.root / "artifacts" / "out"
        self._write_fixture_config()
        self.kernel_bytes = b"KERNEL-FIXTURE-" + bytes(range(256)) * 16
        self.stage0_bytes = b"STAGE0-FIXTURE-" + b"\x01" * 64
        self.uefi_bytes = b"UEFI-FIXTURE-" + b"\x02" * 96
        self.darwin_bytes = b"DARWIN-FIXTURE-" + b"\x03" * 128
        self.adt_bytes = synthetic_adt()
        self.boot_adt_bytes = integrate.inject_boot_metadata(
            self.adt_bytes, "0.1.0", hashlib.sha256(self.kernel_bytes).hexdigest()
        )
        self.paths = {
            "kernel": self.inputs / "kernel.macho",
            "adt": self.inputs / "kernel.adt",
            "stage0": self.inputs / "raphael_stage0.bin",
            "uefi": self.inputs / "raphael_uefi.o",
            "darwin": self.inputs / "raphael_darwin.o",
        }
        self.paths["kernel"].write_bytes(self.kernel_bytes)
        self.paths["adt"].write_bytes(self.adt_bytes)
        self.paths["stage0"].write_bytes(self.stage0_bytes)
        self.paths["uefi"].write_bytes(self.uefi_bytes)
        self.paths["darwin"].write_bytes(self.darwin_bytes)

    def _write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _write_fixture_config(self) -> None:
        self._write("VERSION", "0.1.0\n")
        self._write("boards/raphael/board.toml", BOARD_TEMPLATE)
        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["common/sample"]\n'
            'debug = ["common/sample"]\n'
            'recovery = ["common/sample"]\n',
        )
        for name, bootargs in PROFILES.items():
            rendered = ", ".join(f'"{item}"' for item in bootargs)
            self._write(
                f"boards/profiles/{name}.toml",
                "schema_version = 1\n"
                f'name = "{name}"\n'
                'purpose = "fixture profile"\n'
                f"bootargs = [{rendered}]\n",
            )
        self._write(
            "boot/menu/menu.toml",
            "schema_version = 1\n"
            'default_profile = "daily"\n'
            'fallback_order = ["recovery"]\n',
        )
        self._write(
            "kernel/subsystems/core-kernel/manifest.toml", SUBSYSTEM_MANIFEST
        )
        self._write(
            "drivers/common/sample/module.json",
            json.dumps(SAMPLE_MODULE_JSON, indent=2) + "\n",
        )
        self._write(
            "drivers/common/sample/sample.c",
            'const char raphael_sample_marker[] = "raphael-sample-marker";\n'
            "int raphael_sample_probe(void) { return 0; }\n",
        )

    def build(
        self,
        *,
        profile: str = "daily",
        output: Path | None = None,
        git_commit: str | None = "a" * 40,
        overrides: dict[str, str] | None = None,
        root: Path | None = None,
    ) -> subprocess.CompletedProcess:
        out = output if output is not None else self.out
        args = [
            sys.executable,
            str(BUILD),
            "boot",
            "--root",
            str(root if root is not None else self.root),
            "--profile",
            profile,
            "--kernel",
            str(self.paths["kernel"]),
            "--adt",
            str(self.paths["adt"]),
            "--stage0",
            str(self.paths["stage0"]),
            "--uefi",
            str(self.paths["uefi"]),
            "--darwin",
            str(self.paths["darwin"]),
            "--output",
            str(out),
        ]
        if git_commit is not None:
            args += ["--git-commit", git_commit]
        if overrides:
            for flag, value in overrides.items():
                idx = args.index(flag)
                args[idx + 1] = value
        return subprocess.run(args, capture_output=True, text=True)


class BootIntegrateBuildTest(BootIntegrateFixture):
    def test_build_is_byte_deterministic_and_manifest_matches_image(self) -> None:
        out1 = self.root / "artifacts" / "out1"
        out2 = self.root / "artifacts" / "out2"
        cp1 = self.build(output=out1)
        self.assertEqual(cp1.returncode, 0, msg=cp1.stderr)
        cp2 = self.build(output=out2)
        self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
        self.assertIn("==> boot daily", cp1.stdout)
        self.assertIn("bootargs: 2", cp1.stdout)

        image_name = "boot-raphael-daily-0.1.0.img"
        self.assertEqual((out1 / image_name).read_bytes(), (out2 / image_name).read_bytes())
        self.assertEqual(
            (out1 / "boot-manifest.json").read_bytes(),
            (out2 / "boot-manifest.json").read_bytes(),
        )
        self.assertEqual(
            hashlib.sha256((out1 / image_name).read_bytes()).hexdigest(),
            hashlib.sha256((out2 / image_name).read_bytes()).hexdigest(),
        )
        self.assertEqual(
            sorted(p.name for p in out1.iterdir()),
            sorted([image_name, "boot-manifest.json"]),
        )

        image_bytes = (out1 / image_name).read_bytes()
        manifest = json.loads(
            (out1 / "boot-manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(integrate.validate_boot_manifest(manifest, image_bytes), [])
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["version"], "0.1.0")
        self.assertEqual(manifest["commit"], "a" * 40)
        self.assertEqual(manifest["profile"], "daily")
        self.assertEqual(
            manifest["board"]["sha256"],
            hashlib.sha256((self.root / "boards/raphael/board.toml").read_bytes()).hexdigest(),
        )
        self.assertEqual(
            manifest["kernel"],
            {
                "size": len(self.kernel_bytes),
                "sha256": hashlib.sha256(self.kernel_bytes).hexdigest(),
            },
        )
        self.assertEqual(
            manifest["adt"],
            {
                "size": len(self.boot_adt_bytes),
                "sha256": hashlib.sha256(self.boot_adt_bytes).hexdigest(),
            },
        )
        self.assertEqual(
            manifest["bootargs"],
            ["console=ttyS0", 'raphael_boot_mode="quiet mode"'],
        )
        self.assertEqual(
            manifest["image"]["cmdline"],
            'console=ttyS0 raphael_boot_mode="quiet mode"',
        )
        self.assertEqual(
            manifest["image"]["sha256"], hashlib.sha256(image_bytes).hexdigest()
        )

        expected_components = {
            "stage0": ("boot/stage0/raphael_stage0.bin", self.stage0_bytes),
            "uefi": ("boot/uefi/raphael_uefi.o", self.uefi_bytes),
            "darwin": ("boot/darwin/raphael_darwin.o", self.darwin_bytes),
        }
        for role, (payload_path, data) in expected_components.items():
            self.assertEqual(manifest["components"][role]["payload_path"], payload_path)
            self.assertEqual(manifest["components"][role]["size"], len(data))
            self.assertEqual(
                manifest["components"][role]["sha256"],
                hashlib.sha256(data).hexdigest(),
            )
        self.assertGreater(manifest["components"]["menu_config"]["size"], 0)
        self.assertGreater(manifest["components"]["darwin_config"]["size"], 0)
        self.assertEqual(
            manifest["components"]["stage0_payload"]["payload_path"],
            "boot/stage0/raphael_stage0_payload.bin",
        )

        self.assertEqual(len(manifest["enabled_modules"]), 1)
        module = manifest["enabled_modules"][0]
        self.assertEqual(module["path"], "common/sample")
        self.assertEqual(module["name"], "sample")
        self.assertEqual(
            module["module_json_sha256"],
            hashlib.sha256(
                (self.root / "drivers/common/sample/module.json").read_bytes()
            ).hexdigest(),
        )
        self.assertEqual(
            module["sha256"],
            hashlib.sha256(
                json.dumps(
                    {
                        key: module[key]
                        for key in (
                            "name",
                            "path",
                            "subsystem",
                            "module_json_sha256",
                            "sources",
                        )
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
        )
        self.assertEqual(
            manifest["enabled_modules_sha256"],
            hashlib.sha256(
                json.dumps(
                    manifest["enabled_modules"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
        )
        self.assertEqual(manifest["build_environment"]["tool"], "tools/build boot")
        self.assertEqual(manifest["build_environment"]["project_version"], "0.1.0")
        self.assertIn("python", manifest["build_environment"])
        self.assertIn("platform", manifest["build_environment"])
        self.assertIn("deterministic", manifest["time_policy"])
        manifest_text = (out1 / "boot-manifest.json").read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), manifest_text)

        parsed = bootimg.validate_boot_image(image_bytes, max_size=0x8000000)
        self.assertEqual(parsed.header_version, 2)
        self.assertEqual(parsed.page_size, 4096)
        self.assertEqual(parsed.kernel, self.kernel_bytes)
        self.assertEqual(parsed.dtb, self.boot_adt_bytes)
        self.assertEqual(parsed.cmdline, manifest["image"]["cmdline"])
        self.assertEqual(parsed.extra_cmdline, "")
        self.assertEqual(parsed.id.hex(), manifest["image"]["boot_id_sha1"])

        with tarfile.open(fileobj=io.BytesIO(parsed.ramdisk), mode="r:") as tar:
            members = tar.getmembers()
            names = [member.name for member in members]
            self.assertEqual(names, sorted(names))
            self.assertEqual(
                set(names),
                {
                    "boot/stage0/raphael_stage0.bin",
                    "boot/stage0/raphael_stage0_payload.bin",
                    "boot/uefi/raphael_uefi.o",
                    "boot/darwin/raphael_darwin.o",
                    "boot/config/menu_config.h",
                    "boot/config/darwin_config.h",
                },
            )
            self.assertTrue(
                all(
                    member.isfile()
                    and member.mtime == 0
                    and member.uid == 0
                    and member.gid == 0
                    and member.uname == ""
                    and member.gname == ""
                    and member.mode == 0o644
                    for member in members
                )
            )
            self.assertEqual(
                tar.extractfile("boot/stage0/raphael_stage0.bin").read(),
                self.stage0_bytes,
            )
            self.assertEqual(
                tar.extractfile("boot/uefi/raphael_uefi.o").read(), self.uefi_bytes
            )
            self.assertEqual(
                tar.extractfile("boot/darwin/raphael_darwin.o").read(),
                self.darwin_bytes,
            )
            stage0_payload = tar.extractfile(
                "boot/stage0/raphael_stage0_payload.bin"
            ).read()
            self.assertEqual(
                hashlib.sha256(stage0_payload).hexdigest(),
                manifest["components"]["stage0_payload"]["sha256"],
            )
            self.assertEqual(
                len(stage0_payload), manifest["components"]["stage0_payload"]["size"]
            )
            parsed_payload = integrate.STAGE0_PAYLOAD.parse_payload(stage0_payload)
            self.assertEqual(
                parsed_payload.request_kind,
                integrate.STAGE0_PAYLOAD.REQUEST_PROFILE,
            )
            self.assertEqual(parsed_payload.request_profile, "daily")
            self.assertEqual(parsed_payload.adt_size, len(self.boot_adt_bytes))
            self.assertEqual(len(parsed_payload.regions), 4)
            darwin_header = tar.extractfile("boot/config/darwin_config.h").read()
            self.assertIn(b"raphael_boot_mode=quiet mode", darwin_header)
            self.assertEqual(
                hashlib.sha256(darwin_header).hexdigest(),
                manifest["components"]["darwin_config"]["sha256"],
            )

    def test_manifest_validation_catches_field_and_hash_tampering(self) -> None:
        cp = self.build()
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        image_bytes = (self.out / "boot-raphael-daily-0.1.0.img").read_bytes()
        manifest = json.loads((self.out / "boot-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(integrate.validate_boot_manifest(manifest, image_bytes), [])

        mutations: list[tuple[str, dict]] = []
        for label in (
            "bootargs",
            "kernel-hash",
            "adt-size",
            "component-hash",
            "stage0-payload-hash",
            "stage0-payload-missing",
            "stage0-payload-profile",
            "modules-hash",
            "image-hash",
            "build-env",
            "time-policy",
            "missing-field",
        ):
            bad = copy.deepcopy(manifest)
            if label == "bootargs":
                bad["bootargs"].append("extra=1")
            elif label == "kernel-hash":
                bad["kernel"]["sha256"] = "0" * 64
            elif label == "adt-size":
                bad["adt"]["size"] += 1
            elif label == "component-hash":
                bad["components"]["stage0"]["sha256"] = "0" * 64
            elif label == "stage0-payload-hash":
                bad["components"]["stage0_payload"]["sha256"] = "0" * 64
            elif label == "stage0-payload-missing":
                del bad["components"]["stage0_payload"]
            elif label == "stage0-payload-profile":
                bad["profile"] = "debug"
            elif label == "modules-hash":
                bad["enabled_modules_sha256"] = "0" * 64
            elif label == "image-hash":
                bad["image"]["sha256"] = "0" * 64
            elif label == "build-env":
                bad["build_environment"]["python"] = ""
            elif label == "time-policy":
                bad["time_policy"] = ""
            elif label == "missing-field":
                del bad["profile"]
            mutations.append((label, bad))
        for label, bad in mutations:
            with self.subTest(label=label):
                self.assertNotEqual(
                    integrate.validate_boot_manifest(bad, image_bytes), []
                )

        tampered = bytearray(image_bytes)
        tampered[4096] ^= 0xFF
        self.assertNotEqual(
            integrate.validate_boot_manifest(manifest, bytes(tampered)), []
        )

    def test_debug_profile_and_unknown_or_diagnostic_bootargs_fail(self) -> None:
        debug_out = self.root / "artifacts" / "debug"
        cp = self.build(profile="debug", output=debug_out)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        manifest = json.loads((debug_out / "boot-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["bootargs"], ["console=ttyS0", "raphael_debug=1"])
        with tarfile.open(
            fileobj=io.BytesIO(
                bootimg.validate_boot_image(
                    (debug_out / manifest["image"]["file"]).read_bytes()
                ).ramdisk
            ),
            mode="r:",
        ) as tar:
            debug_payload = tar.extractfile(
                "boot/stage0/raphael_stage0_payload.bin"
            ).read()
        parsed_debug = integrate.STAGE0_PAYLOAD.parse_payload(debug_payload)
        self.assertEqual(
            parsed_debug.request_kind, integrate.STAGE0_PAYLOAD.REQUEST_PROFILE
        )
        self.assertEqual(parsed_debug.request_profile, "debug")

        daily = self.root / "boards/profiles/daily.toml"
        original = daily.read_text(encoding="utf-8")
        daily.write_text(
            original.replace(
                'bootargs = ["console", "raphael_boot_mode"]',
                'bootargs = ["console", "raphael_missing"]',
            ),
            encoding="utf-8",
        )
        missing_out = self.root / "artifacts" / "missing-arg"
        cp = self.build(output=missing_out)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("boot build: FAIL:", cp.stderr)
        self.assertIn("not registered", cp.stderr)
        self.assertFalse(missing_out.exists())

        daily.write_text(
            original.replace(
                'bootargs = ["console", "raphael_boot_mode"]',
                'bootargs = ["console", "raphael_debug"]',
            ),
            encoding="utf-8",
        )
        diag_out = self.root / "artifacts" / "diag"
        cp = self.build(output=diag_out)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("daily profile cannot reference", cp.stderr)
        self.assertFalse(diag_out.exists())
        daily.write_text(original, encoding="utf-8")

    def test_missing_inputs_and_unresolvable_commit_fail_without_output(self) -> None:
        for role, flag in (
            ("kernel", "--kernel"),
            ("adt", "--adt"),
            ("stage0", "--stage0"),
            ("uefi", "--uefi"),
            ("darwin", "--darwin"),
        ):
            with self.subTest(role=role):
                out = self.root / "artifacts" / f"missing-{role}"
                cp = self.build(
                    output=out,
                    overrides={flag: str(self.root / "inputs" / f"missing-{role}")},
                )
                self.assertEqual(cp.returncode, 1)
                self.assertIn(f"missing input {role}", cp.stderr)
                self.assertFalse(out.exists())

        empty_out = self.root / "artifacts" / "empty-kernel"
        self.paths["kernel"].write_bytes(b"")
        cp = self.build(output=empty_out)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("empty input kernel", cp.stderr)
        self.assertFalse(empty_out.exists())
        self.paths["kernel"].write_bytes(self.kernel_bytes)

        cp = self.build(
            output=self.root / "artifacts" / "no-commit", git_commit=None
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("cannot determine git commit", cp.stderr)

    def test_bad_adt_and_oversize_image_fail_without_output(self) -> None:
        bad_adt = self.root / "inputs" / "bad.adt"
        bad_adt.write_bytes(b"not-an-adt")
        out = self.root / "artifacts" / "bad-adt"
        cp = self.build(output=out, overrides={"--adt": str(bad_adt)})
        self.assertEqual(cp.returncode, 1)
        self.assertIn("ADT validation failed", cp.stderr)
        self.assertFalse(out.exists())

        mismatch = self.root / "inputs" / "mismatch.adt"
        mismatch.write_bytes(synthetic_adt(model="iPhone11,8"))
        out2 = self.root / "artifacts" / "mismatch-adt"
        cp = self.build(output=out2, overrides={"--adt": str(mismatch)})
        self.assertEqual(cp.returncode, 1)
        self.assertIn("ADT validation failed", cp.stderr)
        self.assertFalse(out2.exists())

        board = self.root / "boards/raphael/board.toml"
        original = board.read_text(encoding="utf-8")
        board.write_text(
            original.replace('boot_size_bytes = "0x8000000"', 'boot_size_bytes = "0x1000"'),
            encoding="utf-8",
        )
        out3 = self.root / "artifacts" / "oversize"
        cp = self.build(output=out3)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("exceeds max size", cp.stderr)
        self.assertFalse(out3.exists())
        board.write_text(original, encoding="utf-8")

    def test_unknown_profile_and_config_mismatch_fail(self) -> None:
        out = self.root / "artifacts" / "unknown-profile"
        cp = self.build(profile="bogus", output=out)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("unknown profile", cp.stderr)
        self.assertFalse(out.exists())

        daily = self.root / "boards/profiles/daily.toml"
        original = daily.read_text(encoding="utf-8")
        daily.write_text(
            original.replace('name = "daily"', 'name = "debug"'),
            encoding="utf-8",
        )
        out2 = self.root / "artifacts" / "name-mismatch"
        cp = self.build(output=out2)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("boot build: FAIL:", cp.stderr)
        self.assertIn("must match filename", cp.stderr)
        self.assertFalse(out2.exists())
        daily.write_text(original, encoding="utf-8")

        modules = self.root / "boards/raphael/modules.toml"
        modules_original = modules.read_text(encoding="utf-8")
        modules.write_text(
            modules_original.replace(
                'daily = ["common/sample"]', 'daily = ["common/missing"]'
            ),
            encoding="utf-8",
        )
        out3 = self.root / "artifacts" / "module-mismatch"
        cp = self.build(output=out3)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("module configuration validation failed", cp.stderr)
        self.assertFalse(out3.exists())
        modules.write_text(modules_original, encoding="utf-8")

    def test_private_input_or_output_inside_tracked_path_fails(self) -> None:
        leaked = self.root / "boards/raphael/leaked.adt"
        leaked.write_bytes(self.adt_bytes)
        out = self.root / "artifacts" / "leaked-input"
        cp = self.build(output=out, overrides={"--adt": str(leaked)})
        self.assertEqual(cp.returncode, 1)
        self.assertIn("tracked repository path", cp.stderr)
        self.assertFalse(out.exists())

        tracked_out = self.root / "tracked-output"
        cp = self.build(output=tracked_out)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("tracked repository path", cp.stderr)
        self.assertFalse(tracked_out.exists())

    def test_repository_config_with_synthetic_inputs_builds(self) -> None:
        board = tomllib.loads(
            (ROOT / "boards/raphael/board.toml").read_text(encoding="utf-8")
        )
        adt_cfg = board["adt"]
        adt = synthetic_adt(
            model=adt_cfg["model"],
            target_type=adt_cfg["target_type"],
            target_sub_type=adt_cfg["target_sub_type"],
            compatible=tuple(adt_cfg["compatible"]),
            product_name=adt_cfg["product_name"],
            crypto_hash_method=adt_cfg["crypto_hash_method"],
        )
        adt_path = self.inputs / "repo.adt"
        adt_path.write_bytes(adt)
        out = self.root / "repo-out"
        cp = self.build(
            root=ROOT,
            output=out,
            overrides={"--adt": str(adt_path)},
            git_commit="b" * 40,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        manifest = json.loads((out / "boot-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["profile"], "daily")
        self.assertEqual(
            manifest["board"]["sha256"],
            hashlib.sha256((ROOT / "boards/raphael/board.toml").read_bytes()).hexdigest(),
        )
        module_paths = [entry["path"] for entry in manifest["enabled_modules"]]
        self.assertIn("common/hello", module_paths)
        image_bytes = (out / manifest["image"]["file"]).read_bytes()
        self.assertEqual(integrate.validate_boot_manifest(manifest, image_bytes), [])


class BootMetadataRandomSeedTest(unittest.TestCase):
    """T-M1-42: /chosen/random-seed injection for XNU early_random seed."""

    VERSION = "0.1.0"
    SHA_A = "4a12de34be8cea4e46bb2e6c604fd38db255da2689b2fd01c70841fe83f37f7f"
    SHA_B = "b" * 64

    def _expected_seed(self, version: str, kernel_sha256: str) -> bytes:
        return hashlib.sha512(
            b"raphael-xnu-random-seed-v1\x00"
            + version.encode("ascii")
            + bytes.fromhex(kernel_sha256)
        ).digest()

    def test_random_seed_present_64b_nonzero_flag_clear_and_strings_preserved(self) -> None:
        raw = synthetic_adt()
        injected = integrate.inject_boot_metadata(raw, self.VERSION, self.SHA_A)
        chosen = integrate.ADTLIB.parse_adt(injected).require_child("chosen", "/")
        seed_prop = chosen.get("random-seed")
        self.assertIsNotNone(seed_prop, "missing /chosen/random-seed")
        assert seed_prop is not None
        self.assertEqual(len(seed_prop.value), 64)
        self.assertNotEqual(seed_prop.value, b"\0" * 64)
        self.assertEqual(seed_prop.flag, 0)
        self.assertEqual(seed_prop.value, self._expected_seed(self.VERSION, self.SHA_A))
        key_offset = injected.index(b"random-seed".ljust(32, b"\0"))
        raw_length = struct.unpack_from("<I", injected, key_offset + 32)[0]
        self.assertEqual(raw_length & 0x80000000, 0)
        self.assertEqual(raw_length, 64)
        self.assertEqual(
            chosen.require("raphael-boot-version", "/chosen").value,
            self.VERSION.encode("ascii") + b"\0",
        )
        self.assertEqual(
            chosen.require("raphael-kernel-sha256", "/chosen").value,
            self.SHA_A.encode("ascii") + b"\0",
        )
        board = tomllib.loads(BOARD_TEMPLATE)
        integrate.ADTLIB.validate_adt(injected, board)
        integrate.ADTLIB.validate_adt(injected)

    def test_random_seed_deterministic_and_varies_with_inputs(self) -> None:
        raw = synthetic_adt()
        a1 = integrate.inject_boot_metadata(raw, self.VERSION, self.SHA_A)
        a2 = integrate.inject_boot_metadata(raw, self.VERSION, self.SHA_A)
        self.assertEqual(a1, a2)
        other_version = integrate.inject_boot_metadata(raw, "0.1.0+exp10", self.SHA_A)
        other_sha = integrate.inject_boot_metadata(raw, self.VERSION, self.SHA_B)
        seed_a = integrate.ADTLIB.parse_adt(a1).require_child("chosen", "/").require("random-seed", "/chosen").value
        seed_v = integrate.ADTLIB.parse_adt(other_version).require_child("chosen", "/").require("random-seed", "/chosen").value
        seed_s = integrate.ADTLIB.parse_adt(other_sha).require_child("chosen", "/").require("random-seed", "/chosen").value
        self.assertNotEqual(seed_a, seed_v)
        self.assertNotEqual(seed_a, seed_s)
        self.assertNotEqual(seed_v, seed_s)

    def test_random_seed_idempotent_single_property_entry(self) -> None:
        raw = synthetic_adt()
        once = integrate.inject_boot_metadata(raw, self.VERSION, self.SHA_A)
        twice_from_raw = integrate.inject_boot_metadata(raw, self.VERSION, self.SHA_A)
        reinjected = integrate.inject_boot_metadata(once, self.VERSION, self.SHA_A)
        self.assertEqual(once, twice_from_raw)
        self.assertEqual(once, reinjected)
        chosen = integrate.ADTLIB.parse_adt(reinjected).require_child("chosen", "/")
        seeds = [p for p in chosen.properties if p.key == "random-seed"]
        self.assertEqual(len(seeds), 1)
        self.assertEqual(len(seeds[0].value), 64)

    def test_nvram_v3_properties_injected_deterministic_and_idempotent(self) -> None:
        dirty = integrate.ADTLIB.set_chosen_binary_properties(
            synthetic_adt(),
            {
                "nvram-bank-size": struct.pack("<I", 0),
                "nvram-bank-count": struct.pack("<I", 0),
                "nvram-current-bank": struct.pack("<I", 0),
                "nvram-proxy-data": b"\x00" * 0x2000,
            },
            max_value_size=0x2000,
        )
        for label, raw in (("synthetic", synthetic_adt()), ("dirty-template", dirty)):
            with self.subTest(input=label):
                injected = integrate.inject_boot_metadata(
                    raw, self.VERSION, self.SHA_A
                )
                chosen = integrate.ADTLIB.parse_adt(injected).require_child(
                    "chosen", "/"
                )
                for key in (
                    "nvram-bank-size",
                    "nvram-bank-count",
                    "nvram-current-bank",
                    "nvram-raw",
                    "nvram-proxy-data",
                ):
                    matches = [p for p in chosen.properties if p.key == key]
                    self.assertEqual(
                        len(matches), 1, msg=f"{label}: {key} must appear once"
                    )
                    self.assertEqual(matches[0].flag, 0, msg=f"{label}: {key} flag")
                    key_offset = injected.index(key.encode("utf-8").ljust(32, b"\0"))
                    raw_length = struct.unpack_from("<I", injected, key_offset + 32)[0]
                    self.assertEqual(
                        raw_length & 0x80000000,
                        0,
                        msg=f"{label}: {key} length bit31 must be clear",
                    )
                self.assertEqual(
                    chosen.require("nvram-bank-size", "/chosen").value,
                    struct.pack("<I", 0x2000),
                )
                self.assertEqual(
                    chosen.require("nvram-bank-count", "/chosen").value,
                    struct.pack("<I", 1),
                )
                self.assertEqual(
                    chosen.require("nvram-current-bank", "/chosen").value,
                    struct.pack("<I", 0),
                )
                self.assertEqual(
                    chosen.require("nvram-raw", "/chosen").value,
                    struct.pack("<I", 0),
                )
                proxy = chosen.require("nvram-proxy-data", "/chosen").value
                self.assertEqual(len(proxy), 0x2000)
                header = struct.unpack_from("<IIIBBBBII", proxy, 0)
                self.assertEqual(
                    header,
                    (
                        0x4E565633,
                        0x2000,
                        1,
                        0,
                        0,
                        1,
                        0,
                        0x800,
                        0x2000 - 0x800,
                    ),
                )
                self.assertEqual(proxy[24:], b"\xff" * (0x2000 - 24))

                # Independent Python model of the XNU IONVRAM validation chain:
                # nvram-bank-size == len(proxy) == store header size,
                # isValidImage length >= 24 + NVV3/version signature,
                # unserializeImage size match and positive common region,
                # nvram-raw == 0 proxy mode.
                bank_size = struct.unpack(
                    "<I", chosen.require("nvram-bank-size", "/chosen").value
                )[0]
                name, size, _gen, _state, _flags, version, _res, system_size, common_size = header
                nvram_raw = struct.unpack(
                    "<I", chosen.require("nvram-raw", "/chosen").value
                )[0]
                self.assertTrue(len(proxy) == bank_size == size)
                self.assertEqual(name, 0x4E565633)
                self.assertEqual(version, 1)
                self.assertGreaterEqual(len(proxy), 24)
                self.assertEqual(system_size + common_size, bank_size)
                self.assertGreater(common_size, 24)
                self.assertEqual(nvram_raw, 0)

                self.assertEqual(
                    chosen.require("raphael-boot-version", "/chosen").value,
                    self.VERSION.encode("ascii") + b"\0",
                )
                self.assertEqual(
                    chosen.require("raphael-kernel-sha256", "/chosen").value,
                    self.SHA_A.encode("ascii") + b"\0",
                )
                seed = chosen.require("random-seed", "/chosen").value
                self.assertEqual(len(seed), 64)
                self.assertNotEqual(seed, b"\0" * 64)
                self.assertEqual(seed, self._expected_seed(self.VERSION, self.SHA_A))
                self.assertEqual(
                    integrate.inject_boot_metadata(injected, self.VERSION, self.SHA_A),
                    injected,
                )
                self.assertEqual(
                    integrate.inject_boot_metadata(raw, self.VERSION, self.SHA_A),
                    injected,
                )

    def test_nvram_bank_size_helper_rejects_invalid(self) -> None:
        for bad in (0, -1, 16, True, 1.5, "8192", integrate.NVRAM_SYSTEM_SIZE + 24, 0x100001):
            with self.subTest(bad=bad):
                with self.assertRaises(integrate.BootBuildError):
                    integrate.nvram_v3_chosen_properties(bad)
        default = integrate.nvram_v3_chosen_properties()
        explicit = integrate.nvram_v3_chosen_properties(integrate.NVRAM_BANK_SIZE)
        self.assertEqual(default, explicit)
        self.assertEqual(default, integrate.nvram_v3_chosen_properties(8192))
        self.assertEqual(
            default["nvram-bank-size"],
            struct.pack("<I", integrate.NVRAM_BANK_SIZE),
        )
        self.assertEqual(
            len(default["nvram-proxy-data"]), integrate.NVRAM_BANK_SIZE
        )


class BootMetadataRandomSeedMutationTest(unittest.TestCase):
    """Non-recursive source mutations of boot/integrate.py (subprocess unittest)."""

    def _run_mutation(self, label: str, old: str, new: str, target_test: str) -> None:
        import os

        with tempfile.TemporaryDirectory(prefix="t-m1-42-mut-") as tmp:
            tmp_root = Path(tmp)
            shutil.copytree(
                ROOT / "boot",
                tmp_root / "boot",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            (tmp_root / "kernel").mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                ROOT / "kernel" / "module_contract.py",
                tmp_root / "kernel" / "module_contract.py",
            )
            (tmp_root / "tests").mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                ROOT / "tests" / "test_boot_integrate.py",
                tmp_root / "tests" / "test_boot_integrate.py",
            )
            integrate_path = tmp_root / "boot" / "integrate.py"
            text = integrate_path.read_text(encoding="utf-8")
            self.assertEqual(text.count(old), 1, f"{label}: anchor count != 1")
            mutated = text.replace(old, new, 1)
            self.assertNotEqual(mutated, text)
            # Must compile cleanly before running the targeted non-mutation test.
            compile(mutated, str(integrate_path), "exec")
            integrate_path.write_text(mutated, encoding="utf-8")

            env = dict(os.environ)
            env["PYTHONPATH"] = str(tmp_root)
            cp = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "unittest",
                    f"tests.test_boot_integrate.BootMetadataRandomSeedTest.{target_test}",
                ],
                cwd=str(tmp_root),
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            combined = cp.stdout + cp.stderr
            print(
                f"[mutation {label}] compile=ok rc={cp.returncode}\n{combined.strip()}",
                flush=True,
            )
            self.assertNotEqual(cp.returncode, 0, f"{label}: mutant survived")
            self.assertIn("AssertionError", combined, f"{label}: no AssertionError")
            self.assertIn("FAIL", combined, f"{label}: unittest did not report FAIL")
        self.assertFalse(Path(tmp).exists(), f"{label}: temp dir not cleaned")


    def test_mutation_skips_random_seed_injection(self) -> None:
        old = (
            "        return ADTLIB.set_chosen_binary_properties(\n"
            "            stamped, {RANDOM_SEED_PROPERTY: seed}\n"
            "        )"
        )
        self._run_mutation(
            "skip-random-seed",
            old,
            "        return stamped",
            "test_random_seed_present_64b_nonzero_flag_clear_and_strings_preserved",
        )

    def test_mutation_truncates_random_seed_to_32_bytes(self) -> None:
        old = "{RANDOM_SEED_PROPERTY: seed}"
        self._run_mutation(
            "truncate-random-seed-32",
            old,
            "{RANDOM_SEED_PROPERTY: seed[:32]}",
            "test_random_seed_present_64b_nonzero_flag_clear_and_strings_preserved",
        )

    def test_mutation_replaces_random_seed_with_all_zero_bytes(self) -> None:
        old = "{RANDOM_SEED_PROPERTY: seed}"
        self._run_mutation(
            "all-zero-random-seed",
            old,
            '{RANDOM_SEED_PROPERTY: b"\\0" * 64}',
            "test_random_seed_present_64b_nonzero_flag_clear_and_strings_preserved",
        )

    def test_mutation_nvram_bank_size_zero(self) -> None:
        self._run_mutation(
            "nvram-bank-size-zero",
            '"nvram-bank-size": struct.pack("<I", bank_size),',
            '"nvram-bank-size": struct.pack("<I", 0),',
            "test_nvram_v3_properties_injected_deterministic_and_idempotent",
        )

    def test_mutation_omits_nvram_raw_property(self) -> None:
        self._run_mutation(
            "nvram-raw-omitted",
            '        "nvram-raw": struct.pack("<I", 0),\n',
            "",
            "test_nvram_v3_properties_injected_deterministic_and_idempotent",
        )


if __name__ == "__main__":
    unittest.main()
