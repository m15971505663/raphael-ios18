"""Host tests for the T-M2-17 SM8150/raphael USB ECM ue0 ifnet bridge.

These tests catch:
  - missing module/manifest/README/pin wiring or drift in the pinned XNU
    ifnet/dlil/ether KPI source citations;
  - accidental MAC literals, private paths/values, legacy repo references or
    prints in the new kernel glue;
  - portable bridge behavior regressions (lifecycle/MAC/frame bounds, RX
    delivery/error propagation, TX queue/backpressure/error/order, status
    mapping) via the C host test and source mutations;
  - XNU ifnet glue ABI/binding regressions (ifnet_allocate/attach/attrs/lladdr/
    flags, rx callback bind, mbuf RX layout, output mbuf free/TX queue, stop
    cleanup, lock balance) via a synthetic XNU KPI header/implementation
    harness and source mutations;
  - macOS CI losing `-DKERNEL`/Kernel.framework headers needed to compile the
    XNU ifnet glue object.
"""
from __future__ import annotations

import copy
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "usb"
IFNET_HEADER = MODULE_DIR / "include" / "sm8150_usb_ifnet.h"
IFNET_SOURCE = MODULE_DIR / "src" / "sm8150_usb_ifnet.c"
IFNET_XNU_HEADER = MODULE_DIR / "include" / "sm8150_usb_ifnet_xnu.h"
IFNET_XNU_SOURCE = MODULE_DIR / "src" / "sm8150_usb_ifnet_xnu.c"
GLUE_HEADER = MODULE_DIR / "include" / "sm8150_usb_glue.h"
GLUE_SOURCE = MODULE_DIR / "src" / "sm8150_usb_glue.c"
XNU_SOURCE = MODULE_DIR / "src" / "sm8150_usb_xnu_glue.c"
IFNET_TEST = MODULE_DIR / "tests" / "test_usb_ifnet.c"
IFNET_XNU_TEST = MODULE_DIR / "tests" / "test_usb_ifnet_xnu.c"
README = MODULE_DIR / "README.md"
MODULE_JSON = MODULE_DIR / "module.json"
MANIFEST = ROOT / "kernel" / "subsystems" / "usb" / "manifest.toml"
PINS_XNU = ROOT / "pins" / "xnu.toml"
CLOCK_DIR = ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh"
LOG_DIR = ROOT / "drivers" / "common" / "kernel-log"

LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_usb_ifnet", str(ROOT / "tools" / "check")
)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = check
LOADER.exec_module(check)

CI_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_ci_modules_usb_ifnet", str(ROOT / "kernel" / "ci_modules.py")
)
CI_SPEC = importlib.util.spec_from_loader(CI_LOADER.name, CI_LOADER)
assert CI_SPEC is not None
ci_modules = importlib.util.module_from_spec(CI_SPEC)
sys.modules[CI_LOADER.name] = ci_modules
CI_LOADER.exec_module(ci_modules)

MAC_LIKE_RE = re.compile(
    r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])"
)

MOCK_XNU_KPI = r"""/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef RAPHAEL_TEST_MOCK_XNU_KPI_H
#define RAPHAEL_TEST_MOCK_XNU_KPI_H
#include <stddef.h>
#include <stdint.h>

typedef int errno_t;
typedef unsigned char u_char;
typedef uint8_t u_int8_t;
typedef uint16_t u_int16_t;
typedef uint32_t u_int32_t;
typedef uint64_t u_int64_t;

typedef struct mock_ifnet *ifnet_t;
typedef struct mock_mbuf *mbuf_t;
typedef uint32_t protocol_family_t;
typedef uint32_t ifnet_family_t;

typedef enum {
    MBUF_WAITOK = 0,
    MBUF_DONTWAIT = 1
} mbuf_how_t;
typedef enum {
    MBUF_TYPE_HEADER = 1,
    MBUF_TYPE_DATA = 2
} mbuf_type_t;

#define EINVAL 22
#define ENOMEM 12
#define EIO 5
#define ENXIO 6
#define EMSGSIZE 40
#define ENOBUFS 105
#define EOPNOTSUPP 102

#define IFNET_FAMILY_ETHERNET 2u
#define IFT_ETHER 6u
#define IFF_UP 0x1u
#define IFF_BROADCAST 0x2u
#define IFF_RUNNING 0x40u
#define IFF_SIMPLEX 0x800u
#define IFF_MULTICAST 0x8000u
#define SIOCSIFMTU 0x80106923ul

struct sockaddr;
struct sockaddr_dl;
struct ifnet_demux_desc;

struct ifreq {
    char ifr_name[16];
    int ifr_mtu;
};

struct ifnet_stat_increment_param {
    u_int32_t packets_in;
    u_int32_t bytes_in;
    u_int32_t errors_in;
    u_int32_t packets_out;
    u_int32_t bytes_out;
    u_int32_t errors_out;
    u_int32_t collisions;
    u_int32_t dropped;
};

typedef errno_t (*ifnet_output_func)(ifnet_t, mbuf_t);
typedef errno_t (*ifnet_demux_func)(ifnet_t, mbuf_t, char *,
                                    protocol_family_t *);
typedef errno_t (*ifnet_add_proto_func)(ifnet_t, protocol_family_t,
                                        const struct ifnet_demux_desc *,
                                        u_int32_t);
typedef errno_t (*ifnet_del_proto_func)(ifnet_t, protocol_family_t);
typedef errno_t (*ifnet_check_multi)(ifnet_t, const struct sockaddr *);
typedef errno_t (*ifnet_framer_func)(ifnet_t, mbuf_t *,
                                     const struct sockaddr *, const char *,
                                     const char *);
typedef errno_t (*ifnet_ioctl_func)(ifnet_t, unsigned long, void *);
typedef errno_t (*ifnet_set_bpf_tap)(ifnet_t, int, void *);
typedef void (*ifnet_detached_func)(ifnet_t);
typedef void (*ifnet_event_func)(ifnet_t, const void *);

struct ifnet_init_params {
    const void *uniqueid;
    u_int32_t uniqueid_len;
    const char *name;
    u_int32_t unit;
    ifnet_family_t family;
    u_int32_t type;
    ifnet_output_func output;
    ifnet_demux_func demux;
    ifnet_add_proto_func add_proto;
    ifnet_del_proto_func del_proto;
    ifnet_check_multi check_multi;
    ifnet_framer_func framer;
    void *softc;
    ifnet_ioctl_func ioctl;
    ifnet_set_bpf_tap set_bpf_tap;
    ifnet_detached_func detach;
    ifnet_event_func event;
    const void *broadcast_addr;
    u_int32_t broadcast_len;
};

typedef struct mock_lck_grp lck_grp_t;
typedef struct mock_lck_mtx lck_mtx_t;
typedef struct mock_lck_attr lck_attr_t;
typedef struct mock_lck_grp_attr lck_grp_attr_t;
#define LCK_GRP_ATTR_NULL ((lck_grp_attr_t *)0)
#define LCK_ATTR_NULL ((lck_attr_t *)0)

lck_grp_t *lck_grp_alloc_init(const char *name, lck_grp_attr_t *attr);
void lck_grp_free(lck_grp_t *group);
lck_mtx_t *lck_mtx_alloc_init(lck_grp_t *group, lck_attr_t *attr);
void lck_mtx_lock(lck_mtx_t *lock);
void lck_mtx_unlock(lck_mtx_t *lock);

void *mbuf_data(const mbuf_t mbuf);
errno_t mbuf_gethdr(mbuf_how_t how, mbuf_type_t type, mbuf_t *mbuf);
errno_t mbuf_copyback(mbuf_t mbuf, size_t offset, size_t length,
                      const void *data, mbuf_how_t how);
errno_t mbuf_copydata(const mbuf_t mbuf, size_t offset, size_t length,
                      void *out_data);
void mbuf_freem(mbuf_t mbuf);
void mbuf_adj(mbuf_t mbuf, int len);
size_t mbuf_pkthdr_len(const mbuf_t mbuf);
errno_t mbuf_pkthdr_setrcvif(mbuf_t mbuf, ifnet_t ifp);
void mbuf_pkthdr_setheader(mbuf_t mbuf, void *header);

errno_t ether_demux(ifnet_t ifp, mbuf_t packet, char *frame_header,
                    protocol_family_t *protocol_family);
errno_t ether_add_proto(ifnet_t ifp, protocol_family_t protocol,
                        const struct ifnet_demux_desc *demux_list,
                        u_int32_t demux_count);
errno_t ether_del_proto(ifnet_t ifp, protocol_family_t protocol);
errno_t ether_check_multi(ifnet_t ifp, const struct sockaddr *multicast);
errno_t ether_frameout(ifnet_t ifp, mbuf_t *packet,
                       const struct sockaddr *dest, const char *dest_lladdr,
                       const char *frame_type);

errno_t ifnet_allocate(const struct ifnet_init_params *init, ifnet_t *ifp);
errno_t ifnet_release(ifnet_t ifp);
errno_t ifnet_attach(ifnet_t ifp, const struct sockaddr_dl *ll_addr);
errno_t ifnet_detach(ifnet_t ifp);
errno_t ifnet_set_addrlen(ifnet_t ifp, u_char addrlen);
errno_t ifnet_set_hdrlen(ifnet_t ifp, u_char hdrlen);
errno_t ifnet_set_mtu(ifnet_t ifp, u_int32_t mtu);
errno_t ifnet_set_baudrate(ifnet_t ifp, uint64_t baudrate);
errno_t ifnet_set_lladdr(ifnet_t ifp, const void *lladdr,
                         size_t lladdr_len);
errno_t ifnet_set_flags(ifnet_t ifp, u_int16_t new_flags, u_int16_t mask);
errno_t ifnet_input(ifnet_t ifp, mbuf_t m,
                    const struct ifnet_stat_increment_param *s);
#endif
"""

MOCK_HEADERS = (
    "net/kpi_interface.h",
    "net/if.h",
    "net/if_dl.h",
    "net/if_types.h",
    "net/if_ether.h",
    "net/ethernet.h",
    "sys/mbuf.h",
    "sys/kpi_mbuf.h",
    "sys/sockio.h",
    "sys/errno.h",
    "kern/locks.h",
)


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _write_mock_headers(root: Path) -> None:
    for rel in MOCK_HEADERS:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(MOCK_XNU_KPI, encoding="utf-8")


class UsbIfnetWiringTest(unittest.TestCase):
    def test_board_config_and_module_wiring(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])
        self.assertEqual(check.validate_config_truth(ROOT), [])
        module = json.loads(MODULE_JSON.read_text(encoding="utf-8"))
        self.assertEqual(module["name"], "sm8150_usb")
        for source in (
            "src/sm8150_usb_ifnet.c",
            "src/sm8150_usb_ifnet_xnu.c",
            "src/sm8150_usb_xnu_glue.c",
        ):
            self.assertIn(source, module["sources"])
        for export in (
            "include/sm8150_usb_ifnet.h",
            "include/sm8150_usb_ifnet_xnu.h",
        ):
            self.assertIn(export, module["exports"])
        self.assertEqual(
            module["link_check"],
            {
                "symbol": "sm8150_usb_init",
                "marker": "raphael-ios18-sm8150-usb-module",
            },
        )
        test_names = {entry["name"] for entry in module["tests"]}
        self.assertIn("sm8150_usb_ifnet_host", test_names)
        ifnet_target = next(
            entry for entry in module["tests"] if entry["name"] == "sm8150_usb_ifnet_host"
        )
        self.assertIn("tests/test_usb_ifnet.c", ifnet_target["sources"])
        self.assertIn("src/sm8150_usb_ifnet.c", ifnet_target["sources"])
        glue_target = next(
            entry for entry in module["tests"] if entry["name"] == "sm8150_usb_glue_host"
        )
        self.assertIn("src/sm8150_usb_ifnet.c", glue_target["sources"])

        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertIn("ue0 BSD ifnet bridge", manifest["description"])
        for test_rel in (
            "drivers/soc/sm8150/usb/tests/test_usb_ifnet.c",
            "drivers/soc/sm8150/usb/tests/test_usb_ifnet_xnu.c",
            "tests/test_usb_ifnet.py",
        ):
            self.assertIn(test_rel, manifest["host_tests"])
        self.assertTrue(any("T-M2-16" in limit for limit in manifest["limits"]))
        self.assertIn("T-M2-16", manifest["next_action"])

        self.assertIn(
            "raphael-ios18-sm8150-usb-ifnet-module",
            IFNET_SOURCE.read_text(encoding="utf-8"),
        )
        glue_header = GLUE_HEADER.read_text(encoding="utf-8")
        self.assertIn("sm8150_usb_glue_set_rx_callback", glue_header)
        self.assertIn("sm8150_usb_glue_tx_ecm", glue_header)
        glue_source = GLUE_SOURCE.read_text(encoding="utf-8")
        for symbol in (
            "sm8150_usb_glue_set_rx_callback",
            "sm8150_usb_glue_tx_ecm",
            "sm8150_usb_xfer_tx_ecm",
            "sm8150_usb_xfer_set_rx_callback",
        ):
            self.assertIn(symbol, glue_source)
        xnu_glue = XNU_SOURCE.read_text(encoding="utf-8")
        for symbol in (
            "raphael_kernel_usb_ifnet_start",
            "raphael_kernel_usb_ifnet_poll",
            "raphael_kernel_usb_ifnet_stop",
            "RAPHAEL_USB_XNU_ERR_IFNET",
        ):
            self.assertIn(symbol, xnu_glue)

        # Existing T-M1-26 dispatch/error cleanup behavior remains wired.
        self.assertIn("sm8150_usb_glue_start(&ops, local_mac, peer_mac)", xnu_glue)
        self.assertIn("raphael_kernel_usb_ifnet_poll();", xnu_glue)
        self.assertIn("sm8150_usb_glue_set_rx_callback(", glue_source)

    def test_pins_and_readme_citations(self) -> None:
        pins = tomllib.loads(PINS_XNU.read_text(encoding="utf-8"))
        self.assertEqual(
            pins["xnu"]["commit"], "d4514f0bc1d3f944c22d92e68b646ac3fb40d452"
        )
        ifnet = pins["usb_ifnet"]
        expected = {
            "allocate": "bsd/net/kpi_interface.c:181",
            "attribute_setters": (
                "bsd/net/kpi_interface.c:650-696,1369-1377,1392-1400,"
                "1409-1417,1443-1455,2450-2453"
            ),
            "attach_detach": "bsd/net/dlil.c:8600-9100,9244-9430",
            "input_output": (
                "bsd/net/dlil.c:3542-3547,6551-7059; "
                "bsd/net/kpi_interface.c:1342-1353"
            ),
            "ethernet_helpers": (
                "bsd/net/ether_if_module.c:448-589,625-687,730-747; "
                "bsd/net/ether_inet_pr_module.c:173-235,560-589"
            ),
            "legacy_ifnet_example": (
                "bsd/net/if_fake.c:3406-3417,3557-3667,3701-3708,3863-3891"
            ),
            "mbuf_rx": (
                "bsd/sys/kpi_mbuf.h:397,638,783,832,858,1013,1070,1088; "
                "bsd/net/if_stf.c:807-827"
            ),
        }
        self.assertEqual(set(ifnet.keys()), set(expected.keys()))
        for key, value in expected.items():
            self.assertEqual(ifnet[key], value, key)
        combined = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (
                README,
                IFNET_HEADER,
                IFNET_SOURCE,
                IFNET_XNU_HEADER,
                IFNET_XNU_SOURCE,
                GLUE_HEADER,
                GLUE_SOURCE,
            )
        )
        for needle in (
            "bsd/net/kpi_interface.c:181",
            "bsd/net/kpi_interface.c:650-696",
            "bsd/net/dlil.c:3542-3547,6551-7059",
            "bsd/net/ether_if_module.c:448-589",
            "bsd/net/ether_inet_pr_module.c:173-235,560-589",
            "bsd/net/if_fake.c:3406-3417,3557-3667,3701-3708,3863-3891",
            "bsd/sys/kpi_mbuf.h:397",
            "docs/adr/0009-recovery-payload-abi.md",
        ):
            self.assertIn(needle, combined, f"missing citation {needle}")
        self.assertIn("sm8150_usb_ifnet.c", README.read_text(encoding="utf-8"))
        self.assertIn("sm8150_usb_ifnet_xnu.c", README.read_text(encoding="utf-8"))

    def test_no_private_legacy_or_mac_literals(self) -> None:
        files = (
            IFNET_HEADER,
            IFNET_SOURCE,
            IFNET_XNU_HEADER,
            IFNET_XNU_SOURCE,
            IFNET_TEST,
            IFNET_XNU_TEST,
            Path(__file__).resolve(),
        )
        for path in files:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(
                MAC_LIKE_RE.search(text),
                f"literal MAC address must not appear in {path}",
            )
        for path in (IFNET_HEADER, IFNET_SOURCE, IFNET_XNU_HEADER, IFNET_XNU_SOURCE):
            text = path.read_text(encoding="utf-8")
            for forbidden in (
                "UniXNU-raphael-" + "iOS18-K20Pro",
                "UniXNU-raphael-" + "next",
                "device.lock.toml",
                "inputs/",
            ):
                self.assertNotIn(forbidden, text, f"forbidden content in {path.name}")
        for path in (IFNET_XNU_SOURCE,):
            text = path.read_text(encoding="utf-8")
            for forbidden in ("printf", "kprintf", "IOLog"):
                self.assertNotIn(forbidden, text)

    def test_ci_modules_adds_kernel_flags_and_sdk_headers(self) -> None:
        self.assertIn("-DKERNEL", ci_modules.KERNEL_CFLAGS)
        self.assertIn("-DAPPLE", ci_modules.KERNEL_CFLAGS)
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp)
            headers = (
                sdk
                / "System"
                / "Library"
                / "Frameworks"
                / "Kernel.framework"
                / "Versions"
                / "A"
                / "Headers"
            )
            headers.mkdir(parents=True)
            with mock.patch.object(ci_modules.sys, "platform", "darwin"), mock.patch.dict(
                os.environ, {"SDKROOT": str(sdk)}
            ):
                flags = ci_modules._kernel_header_flags(["clang"])
            self.assertIn(f"-I{headers}", flags)
        # On non-Darwin hosts the helper must not inject unrelated headers.
        with mock.patch.object(ci_modules.sys, "platform", "linux"):
            self.assertEqual(ci_modules._kernel_header_flags(["clang"]), [])


class UsbIfnetHostTest(unittest.TestCase):
    def _compile_portable(
        self, module: Path, compiler: str, output: Path
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                compiler,
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-O2",
                f"-I{module / 'include'}",
                str(module / "tests" / "test_usb_ifnet.c"),
                str(module / "src" / "sm8150_usb_ifnet.c"),
                "-o",
                str(output),
            ],
            capture_output=True,
            text=True,
        )

    def _compile_xnu_glue(
        self, module: Path, mock_root: Path, compiler: str, output: Path
    ) -> subprocess.CompletedProcess:
        built = subprocess.run(
            [
                compiler,
                "-std=c11",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-O2",
                f"-I{mock_root}",
                f"-I{module / 'include'}",
                f"-I{CLOCK_DIR / 'include'}",
                f"-I{LOG_DIR / 'include'}",
                str(module / "tests" / "test_usb_ifnet_xnu.c"),
                str(module / "src" / "sm8150_usb_ifnet_xnu.c"),
                str(module / "src" / "sm8150_usb_ifnet.c"),
                "-o",
                str(output),
            ],
            capture_output=True,
            text=True,
        )
        if built.returncode != 0:
            return built
        return subprocess.run([str(output)], capture_output=True, text=True)

    def test_portable_and_xnu_mock_host_tests_pass(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            portable = self._compile_portable(
                MODULE_DIR, compiler, tmp_path / "test_usb_ifnet"
            )
            self.assertEqual(portable.returncode, 0, msg=portable.stderr)
            run = subprocess.run(
                [str(tmp_path / "test_usb_ifnet")], capture_output=True, text=True
            )
            self.assertEqual(run.returncode, 0, msg=run.stderr)
            self.assertIn("all checks passed", run.stdout)

            mock_root = tmp_path / "mock"
            _write_mock_headers(mock_root)
            xnu = self._compile_xnu_glue(
                MODULE_DIR, mock_root, compiler, tmp_path / "test_usb_ifnet_xnu"
            )
            self.assertEqual(xnu.returncode, 0, msg=xnu.stderr)
            self.assertIn("sm8150_usb_ifnet_xnu_host: all checks passed", xnu.stdout)

    def _mutation_portable(
        self, rel: str, old: str, new: str, defect: str
    ) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / "usb"
            shutil.copytree(MODULE_DIR, module)
            path = module / rel
            text = path.read_text(encoding="utf-8")
            self.assertIn(old, text, msg=f"mutation anchor missing: {defect}")
            self.assertEqual(text.count(old), 1, msg=f"anchor not unique: {defect}")
            path.write_text(text.replace(old, new, 1), encoding="utf-8")
            built = self._compile_portable(module, compiler, Path(tmp) / "t")
            self.assertEqual(
                built.returncode, 0, msg=f"mutation must compile ({defect}): {built.stderr}"
            )
            run = subprocess.run(
                [str(Path(tmp) / "t")], capture_output=True, text=True
            )
            self.assertNotEqual(run.returncode, 0, msg=f"must fail when {defect}")
            self.assertIn("FAIL:", run.stderr, msg=f"host check must fail: {defect}")

    def _mutation_xnu(self, rel: str, old: str, new: str, defect: str) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            module = tmp_path / "usb"
            shutil.copytree(MODULE_DIR, module)
            path = module / rel
            text = path.read_text(encoding="utf-8")
            self.assertIn(old, text, msg=f"mutation anchor missing: {defect}")
            self.assertEqual(text.count(old), 1, msg=f"anchor not unique: {defect}")
            path.write_text(text.replace(old, new, 1), encoding="utf-8")
            mock_root = tmp_path / "mock"
            _write_mock_headers(mock_root)
            result = self._compile_xnu_glue(
                module, mock_root, compiler, tmp_path / "t"
            )
            self.assertIn("FAIL:", result.stderr, msg=f"host check must fail: {defect}")
            self.assertNotEqual(result.returncode, 0, msg=f"must fail when {defect}")

    def test_portable_mutations_fail(self) -> None:
        self._mutation_portable(
            "src/sm8150_usb_ifnet.c",
            "    if (mac == NULL || (mac[0] & 0x01u) != 0u) {",
            "    if (mac == NULL) {",
            "multicast runtime MAC accepted",
        )
        self._mutation_portable(
            "src/sm8150_usb_ifnet.c",
            "    if (frame_len < SM8150_USB_IFNET_FRAME_MIN) {",
            "    if (0) {",
            "short frame bound check removed",
        )
        self._mutation_portable(
            "src/sm8150_usb_ifnet.c",
            "    if (status != SM8150_USB_IFNET_OK) {\n"
            "        state->stats.rx_errors++;\n"
            "        return status;\n"
            "    }\n"
            "    state->stats.rx_frames++;",
            "    if (status != SM8150_USB_IFNET_OK) {\n"
            "        state->stats.rx_errors++;\n"
            "    }\n"
            "    state->stats.rx_frames++;",
            "RX deliver error swallowed",
        )
        self._mutation_portable(
            "src/sm8150_usb_ifnet.c",
            "        if (status == SM8150_USB_IFNET_ERR_BUSY) {\n"
            "            state->stats.tx_busy++;\n"
            "            return SM8150_USB_IFNET_ERR_BUSY;\n"
            "        }",
            "        if (status == SM8150_USB_IFNET_ERR_BUSY) {\n"
            "            state->stats.tx_busy++;\n"
            "        }",
            "busy TX frame dropped instead of retained",
        )
        self._mutation_portable(
            "src/sm8150_usb_ifnet.c",
            "        state->stats.queue_drops++;\n"
            "        return SM8150_USB_IFNET_ERR_QUEUE_FULL;",
            "        state->stats.queue_drops++;\n"
            "        return SM8150_USB_IFNET_OK;",
            "full TX queue silently accepted",
        )
        self._mutation_portable(
            "src/sm8150_usb_ifnet.c",
            "    case SM8150_USB_XFER_ERR_INVALID_STATE:\n"
            "        /* ECM data altsetting not active yet: link backpressure, keep queued. */\n"
            "        return SM8150_USB_IFNET_ERR_BUSY;",
            "    case SM8150_USB_XFER_ERR_INVALID_STATE:\n"
            "        return SM8150_USB_IFNET_ERR_TX;",
            "not-ready ECM mapped to hard TX error",
        )

    def test_xnu_glue_mutations_fail(self) -> None:
        self._mutation_xnu(
            "src/sm8150_usb_ifnet_xnu.c",
            "    error = ifnet_set_lladdr(ifp, config->local_mac,\n"
            "                             SM8150_USB_IFNET_ADDR_LEN);",
            "    error = 0;",
            "runtime MAC no longer programmed into ifnet",
        )
        self._mutation_xnu(
            "src/sm8150_usb_ifnet_xnu.c",
            "        error = ifnet_set_mtu(ifp, SM8150_USB_IFNET_MTU);",
            "        error = ifnet_set_mtu(ifp, 1514u);",
            "ifnet MTU drifts from 1500",
        )
        self._mutation_xnu(
            "src/sm8150_usb_ifnet_xnu.c",
            "                                IFF_BROADCAST | IFF_MULTICAST | IFF_SIMPLEX |\n"
            "                                    IFF_UP | IFF_RUNNING,",
            "                                IFF_BROADCAST | IFF_MULTICAST | IFF_SIMPLEX |\n"
            "                                    IFF_RUNNING,",
            "IFF_UP not set on ue0",
        )
        self._mutation_xnu(
            "src/sm8150_usb_ifnet_xnu.c",
            "    mbuf_adj(m, (int)SM8150_USB_IFNET_HDR_LEN);",
            "    mbuf_adj(m, 0);",
            "RX Ethernet header not stripped from mbuf data",
        )
        self._mutation_xnu(
            "src/sm8150_usb_ifnet_xnu.c",
            "    error = mbuf_copydata(m, 0, frame_len, frame);\n"
            "    mbuf_freem(m);",
            "    error = mbuf_copydata(m, 0, frame_len, frame);\n"
            "    (void)m;",
            "output callback leaks the mbuf",
        )
        self._mutation_xnu(
            "src/sm8150_usb_ifnet_xnu.c",
            "        (void)sm8150_usb_glue_set_rx_callback(NULL, NULL);",
            "        (void)0;",
            "stop leaves stale RX callback bound",
        )


if __name__ == "__main__":
    unittest.main()
