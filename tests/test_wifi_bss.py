"""Host tests for drivers/protocol/wifi-bss (Wi-Fi scan/association core).

The Python side is an independent 802.11 oracle built only on the standard
library: pure-Python management-frame/IE/RSN builders and parsers plus a
pure-Python model of the whole IDLE -> SCANNING -> AUTH_SENT -> ASSOC_SENT
-> ASSOCIATED/FAILED state machine. It cross-checks the C implementation
through the C test's --harness line protocol:

  - deterministic parse cases re-derived by the oracle;
  - 5000 random IE/RSN mutations (random truncation, datalen overrun,
    random RSN suite/count variations) compared field-by-field;
  - 3 x 150-step random state-machine walks (random out-of-order frames,
    timeouts, malformed frames, time regressions) compared step-by-step on
    return code, state/counters and the full drained event queue;
  - assoc/auth frame byte verification against Python-built frames;
  - board.toml [wifi] chip/transport consistency;
  - freestanding cleanliness: module object compiled with -ffreestanding
    -fno-builtin -O2 has zero undefined external symbols (nm -u);
  - 7 real C source mutants that must still compile and must make the C
    self-test fail (each pinned to exactly one textual replacement).
"""
from __future__ import annotations

import re
import shutil
import struct
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "wifi-bss"
HEADER = MODULE_DIR / "include" / "wifi_bss.h"
SOURCE = MODULE_DIR / "src" / "wifi_bss.c"
CTEST = MODULE_DIR / "tests" / "test_wifi_bss.c"
README = MODULE_DIR / "README.md"
BOARD = ROOT / "boards" / "raphael" / "board.toml"

PINNED_HOSTAP_COMMIT = "d945ddd368085f255e68328f2d3b020ceea359af"

OBJ_FLAGS = [
    "-std=c11", "-O2", "-ffreestanding", "-fno-builtin",
    "-Wall", "-Wextra", "-Werror",
]
TEST_FLAGS = ["-std=c11", "-O2", "-Wall", "-Wextra", "-Werror"]
UBSAN_FLAGS = ["-std=c11", "-O1", "-g", "-fsanitize=undefined",
               "-fno-sanitize-recover=all"]
ASAN_FLAGS = ["-std=c11", "-O1", "-g", "-fsanitize=address"]

# Status codes (must stay in sync with enum wifi_bss_status).
OK = 0
ERR_ARGUMENT = 1
ERR_FRAME = 2
ERR_PARSE = 3
ERR_MISSING_SSID = 4
ERR_CHANNEL = 5
ERR_RSN = 6
ERR_CAPACITY = 7
ERR_STATE = 8
ERR_TIME = 9
ERR_EMPTY = 10

# States (enum wifi_bss_state).
ST_IDLE, ST_SCANNING, ST_AUTH_SENT, ST_ASSOC_SENT, ST_ASSOCIATED, ST_FAILED = range(6)
# Events (enum wifi_bss_event_type).
EV_NONE, EV_START_SCAN, EV_SEND_AUTH, EV_SEND_ASSOC, EV_ASSOCIATED, \
    EV_CONNECT_FAIL, EV_DISCONNECTED = range(7)
# Failure reasons (enum wifi_bss_fail_reason).
FAIL_NONE, FAIL_NO_BSS, FAIL_TIMEOUT_SCAN, FAIL_TIMEOUT_AUTH, \
    FAIL_TIMEOUT_ASSOC, FAIL_AUTH_REJECTED, FAIL_ASSOC_REJECTED, \
    FAIL_NO_RATES = range(8)
SEC_OPEN, SEC_RSN = 0, 1

SSID_MAX = 32
CHAN_MIN, CHAN_MAX = 1, 14
AID_MASK = 0x3FFF
AID_MIN, AID_MAX = 1, 2007
MAX_CANDIDATES = 16
LISTEN_INTERVAL = 1
MAX_FRAME_BUILD = 576

STA_MAC = bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x01])
AP1 = bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x02])
AP2 = bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x03])
AP3 = bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x04])
BCAST = b"\xff" * 6
SSID_WPA = b"raphael-wifi"

SEL_CCMP = bytes([0x00, 0x0F, 0xAC, 0x04])
SEL_TKIP = bytes([0x00, 0x0F, 0xAC, 0x02])
SEL_AKM_PSK = bytes([0x00, 0x0F, 0xAC, 0x02])
SEL_AKM_SAE = bytes([0x00, 0x0F, 0xAC, 0x08])
SEL_AKM_1X = bytes([0x00, 0x0F, 0xAC, 0x01])
SEL_AKM_PSK256 = bytes([0x00, 0x0F, 0xAC, 0x06])
SEL_WPA1 = bytes([0x00, 0x50, 0xF2, 0x02])
RATES_BG = bytes([0x82, 0x84, 0x8B, 0x96, 0x0C, 0x12, 0x18, 0x24])

FC_STYPE_MASK = 0x00F0


def le16(v: int) -> bytes:
    return struct.pack("<H", v)


def hd(b: bytes) -> str:
    """Hex like the C harness print_hex: '-' for empty."""
    return b.hex() if b else "-"


# --------------------------------------------------------------------- #
# Pure-Python 802.11 frame builders (independent of the C module)        #
# --------------------------------------------------------------------- #

def build_mgmt(stype: int, sa: bytes, bssid: bytes, da: bytes = BCAST,
               seq: int = 0) -> bytearray:
    return bytearray(le16((stype << 4)) + le16(0) + da + sa + bssid + le16(seq))


def emit_ie(eid: int, declared: int, data: bytes) -> bytes:
    return bytes([eid, declared]) + data


def build_beacon(stype: int, bssid: bytes, capab: int, bcn_int: int,
                 ie_bytes: bytes) -> bytes:
    buf = build_mgmt(stype, bssid, bssid)
    buf += b"\x00" * 8 + le16(bcn_int) + le16(capab) + ie_bytes
    return bytes(buf)


def build_auth_resp(bssid: bytes, da: bytes, alg: int, txn: int,
                    status: int) -> bytes:
    buf = build_mgmt(11, bssid, bssid, da=da)
    buf += le16(alg) + le16(txn) + le16(status)
    return bytes(buf)


def build_assoc_resp(bssid: bytes, da: bytes, capab: int, status: int,
                     aid: int) -> bytes:
    buf = build_mgmt(1, bssid, bssid, da=da)
    buf += le16(capab) + le16(status) + le16(aid)
    return bytes(buf)


def rsn_body(version: int = 1, group: bytes = SEL_CCMP,
             pairwise: tuple[bytes, ...] = (SEL_CCMP,),
             akms: tuple[bytes, ...] = (SEL_AKM_PSK,),
             capab: bytes = b"\x00\x00") -> bytes:
    out = le16(version) + group + le16(len(pairwise)) + b"".join(pairwise)
    out += le16(len(akms)) + b"".join(akms) + capab
    return out


def rsn_beacon_ie_bytes(ssid: bytes, channel: int, extra: bytes = b"",
                        rates: bytes = RATES_BG) -> bytes:
    out = emit_ie(0, len(ssid), ssid) + emit_ie(1, len(rates), rates)
    out += emit_ie(3, 1, bytes([channel]))
    if extra:
        out += extra
    return out


def good_rsn_beacon(bssid: bytes = AP1, ssid: bytes = SSID_WPA,
                    channel: int = 6) -> bytes:
    return build_beacon(8, bssid, 0x0431, 100,
                        rsn_beacon_ie_bytes(ssid, channel,
                                            emit_ie(48, len(rsn_body()),
                                                    rsn_body())))


def open_beacon(bssid: bytes = AP3, channel: int = 11,
                capab: int = 0x0001) -> bytes:
    return build_beacon(8, bssid, capab, 100,
                        rsn_beacon_ie_bytes(SSID_WPA, channel))


# --------------------------------------------------------------------- #
# Pure-Python oracle: parse_bss                                          #
# --------------------------------------------------------------------- #

def oracle_rsn_body(body: bytes) -> tuple[int, bool, bool, int]:
    """Returns (rc, psk_ok, has_capab, capab). rc != 0 -> malformed."""
    if len(body) < 2:
        return (ERR_RSN, False, False, 0)
    version = struct.unpack_from("<H", body, 0)[0]
    off = 2
    if len(body) - off < 4:
        return (ERR_RSN, False, False, 0)
    group = body[off:off + 4]
    off += 4
    if len(body) - off < 2:
        return (ERR_RSN, False, False, 0)
    pcnt = struct.unpack_from("<H", body, off)[0]
    off += 2
    if pcnt * 4 > len(body) - off:
        return (ERR_RSN, False, False, 0)
    pairwise_ccmp = any(body[off + i * 4:off + i * 4 + 4] == SEL_CCMP
                        for i in range(pcnt))
    off += pcnt * 4
    if len(body) - off < 2:
        return (ERR_RSN, False, False, 0)
    acnt = struct.unpack_from("<H", body, off)[0]
    off += 2
    if acnt * 4 > len(body) - off:
        return (ERR_RSN, False, False, 0)
    akm_psk = any(body[off + i * 4:off + i * 4 + 4] == SEL_AKM_PSK
                  for i in range(acnt))
    off += acnt * 4
    rem = len(body) - off
    has_capab, capab = False, 0
    if rem == 2:
        has_capab, capab = True, struct.unpack_from("<H", body, off)[0]
    elif rem != 0:
        return (ERR_RSN, False, False, 0)
    psk_ok = (version == 1 and group == SEL_CCMP and pairwise_ccmp
              and akm_psk)
    return (OK, psk_ok, has_capab, capab)


def oracle_parse_bss(frame: bytes, fallback: int, rssi: int) -> str:
    """Mirrors wifi_bss_parse_bss; returns the exact harness PB line."""
    err = lambda rc: f"PB {rc}"  # noqa: E731
    if len(frame) < 36:
        return err(ERR_FRAME)
    fc = struct.unpack_from("<H", frame, 0)[0]
    if fc & 0x3:
        return err(ERR_FRAME)
    if (fc >> 2) & 0x3:
        return err(ERR_FRAME)
    if (fc & FC_STYPE_MASK) >> 4 not in (5, 8):
        return err(ERR_FRAME)
    bssid = frame[16:22]
    beacon_int = struct.unpack_from("<H", frame, 32)[0]
    capab = struct.unpack_from("<H", frame, 34)[0]
    privacy = bool(capab & 0x0010)
    ssid, ssid_len, hidden = b"", 0, False
    ssid_seen = False
    ds_channel = None
    supp, ext = b"", b""
    rsn = None  # list of (len, data)
    unknown = 0
    pos, rem = 36, len(frame) - 36
    while rem > 0:
        if rem < 2:
            return err(ERR_PARSE)
        eid, elen = frame[pos], frame[pos + 1]
        if rem - 2 < elen:
            return err(ERR_PARSE)
        data = frame[pos + 2:pos + 2 + elen]
        if eid == 0:  # SSID
            if elen <= SSID_MAX and not ssid_seen:
                ssid, ssid_len, hidden, ssid_seen = data, elen, elen == 0, True
        elif eid == 1:  # SUPP_RATES
            if elen >= 1 and not supp:
                supp = data
        elif eid == 3:  # DS_PARAMS
            if elen >= 1 and ds_channel is None:
                ds_channel = data[0]
        elif eid == 48:  # RSN
            if rsn is not None:
                if rsn[0] != elen or rsn[1] != data:
                    return err(ERR_PARSE)
            else:
                rsn = (elen, data)
        elif eid == 50:  # EXT_SUPP_RATES
            if elen >= 1 and not ext:
                ext = data
        elif eid == 221:  # vendor: recognized, never RSN
            pass
        else:
            unknown = min(unknown + 1, 0xFFFF)
        pos += 2 + elen
        rem -= 2 + elen
    if not ssid_seen:
        return err(ERR_MISSING_SSID)
    if ds_channel is not None:
        if ds_channel < CHAN_MIN or ds_channel > CHAN_MAX:
            return err(ERR_CHANNEL)
        channel = ds_channel
    elif CHAN_MIN <= fallback <= CHAN_MAX:
        channel = fallback
    else:
        return err(ERR_CHANNEL)
    security = SEC_OPEN
    psk, has_cap, rcap = False, False, 0
    rsn_hex, rsn_len = "-", 0
    if rsn is not None:
        rc2, psk, has_cap, rcap = oracle_rsn_body(rsn[1])
        if rc2 != OK:
            return err(ERR_RSN)
        security = SEC_RSN
        rsn_hex, rsn_len = hd(rsn[1]), rsn[0]
    return (f"PB 0 {unknown} {int(hidden)} {ssid_len} {hd(ssid)} "
            f"{channel} {security} {int(privacy)} {int(psk)} "
            f"{beacon_int} {capab} {int(has_cap)} {rcap} {rsn_len} "
            f"{rsn_hex} {len(supp)} {hd(supp)} {len(ext)} {hd(ext)}")


def oracle_parse_auth(frame: bytes) -> str:
    if len(frame) < 30:
        return f"AR {ERR_FRAME}"
    fc = struct.unpack_from("<H", frame, 0)[0]
    if fc & 0x3 or ((fc >> 2) & 0x3) or ((fc >> 4) & 0xF) != 11:
        return f"AR {ERR_FRAME}"
    alg, txn, status = struct.unpack_from("<HHH", frame, 24)
    return f"AR 0 {alg} {txn} {status}"


def oracle_parse_assoc(frame: bytes) -> str:
    if len(frame) < 30:
        return f"A2 {ERR_FRAME}"
    fc = struct.unpack_from("<H", frame, 0)[0]
    if fc & 0x3 or ((fc >> 2) & 0x3) or ((fc >> 4) & 0xF) != 1:
        return f"A2 {ERR_FRAME}"
    capab, status, aid = struct.unpack_from("<HHH", frame, 24)
    return f"A2 0 {capab} {status} {aid}"


def oracle_build_assoc(capab: int, listen: int, ssid: bytes, rates: bytes,
                       rsn: bytes, cap: int) -> str:
    """Mirrors wifi_bss_build_assoc_req with da=bssid=AP1, sa=STA,
    seq=0x1234 (harness fixed parameters)."""
    if (not rates) or len(rates) > 255 or len(ssid) > SSID_MAX \
            or len(rsn) > 255:
        return f"B2 {ERR_ARGUMENT} - -"
    total = 28 + 2 + len(ssid) + 2 + len(rates)
    if rsn:
        total += 2 + len(rsn)
    if cap < total:
        return f"B2 {ERR_CAPACITY} - -"
    buf = bytearray(le16(0) + le16(0) + AP1 + STA_MAC + AP1 + le16(0x1234))
    buf += le16(capab) + le16(listen)
    buf += emit_ie(0, len(ssid), ssid)
    buf += emit_ie(1, len(rates), rates)
    if rsn:
        buf += emit_ie(48, len(rsn), rsn)
    return f"B2 0 {len(buf)} {bytes(buf).hex()}"


def oracle_build_auth(seq: int) -> str:
    buf = bytearray(le16(0x00B0) + le16(0) + AP1 + STA_MAC + AP1 + le16(seq))
    buf += le16(0) + le16(1) + le16(0)
    return f"BA 0 {bytes(buf).hex()}"


# --------------------------------------------------------------------- #
# Pure-Python oracle: state machine                                      #
# --------------------------------------------------------------------- #

class OracleSM:
    """Step-exact model of struct wifi_bss_sm (see wifi_bss.c)."""

    def __init__(self, scan_to: int, auth_to: int, assoc_to: int,
                 allow_open: bool, target: bytes):
        assert scan_to > 0 and auth_to > 0 and assoc_to > 0
        self.scan_to, self.auth_to, self.assoc_to = scan_to, auth_to, assoc_to
        self.allow_open = allow_open
        self.target = target
        self.state = ST_IDLE
        self.last = 0
        self.phase = 0
        self.candidates: list[dict] = []
        self.selected: dict | None = None
        self.dropped = 0
        self.ignored = 0
        self.queue: list[tuple] = []

    # -- helpers ---------------------------------------------------- #

    def _zero_event(self, etype) -> tuple:
        return (etype, FAIL_NONE, 0, b"", b"\x00" * 6, 0, SEC_OPEN, b"")

    def _time_entry(self, now: int) -> tuple[int, bool]:
        if now < self.last:
            return (ERR_TIME, False)
        self.last = now
        limit = {ST_SCANNING: self.scan_to, ST_AUTH_SENT: self.auth_to,
                 ST_ASSOC_SENT: self.assoc_to}.get(self.state)
        if limit is None:
            return (OK, False)
        if now - self.phase >= limit:
            reason = {ST_SCANNING: FAIL_TIMEOUT_SCAN,
                      ST_AUTH_SENT: FAIL_TIMEOUT_AUTH,
                      ST_ASSOC_SENT: FAIL_TIMEOUT_ASSOC}[self.state]
            self.state = ST_FAILED
            self.queue.append((EV_CONNECT_FAIL, reason, 0, b"", b"\x00" * 6,
                               0, SEC_OPEN, b""))
            return (OK, True)
        return (OK, False)

    def _matches(self, info: dict) -> bool:
        if info["security"] == SEC_RSN:
            if not info["psk"]:
                return False
        else:
            if info["privacy"] or not self.allow_open:
                return False
        if len(self.target) == 0:
            return info["ssid_len"] > 0
        return (info["ssid_len"] == len(self.target)
                and info["ssid"] == self.target)

    def _add_candidate(self, info: dict) -> None:
        for i, c in enumerate(self.candidates):
            if c["bssid"] == info["bssid"]:
                self.candidates[i] = info
                return
        if len(self.candidates) < MAX_CANDIDATES:
            self.candidates.append(info)
            return
        min_idx = 0
        for i in range(1, len(self.candidates)):
            if self.candidates[i]["rssi"] < self.candidates[min_idx]["rssi"]:
                min_idx = i
        if info["rssi"] > self.candidates[min_idx]["rssi"]:
            self.candidates[min_idx] = info
        else:
            self.ignored += 1

    def _fail(self, reason: int, status: int) -> None:
        self.state = ST_FAILED
        self.queue.append((EV_CONNECT_FAIL, reason, status, b"", b"\x00" * 6,
                           0, SEC_OPEN, b""))

    # -- API -------------------------------------------------------- #

    def start_scan(self, now: int) -> int:
        rc, fired = self._time_entry(now)
        if rc != OK:
            return rc
        if fired:
            return ERR_STATE
        if self.state not in (ST_IDLE, ST_FAILED):
            return ERR_STATE
        self.candidates = []
        self.selected = None
        self.state = ST_SCANNING
        self.phase = now
        self.queue.append(self._zero_event(EV_START_SCAN))
        return OK

    def scan_result(self, now: int, frame: bytes, rssi: int) -> int:
        rc, fired = self._time_entry(now)
        if rc != OK:
            return rc
        if fired:
            return ERR_STATE
        if self.state != ST_SCANNING:
            self.ignored += 1
            return ERR_STATE
        line = oracle_parse_bss(frame, 0, rssi)
        parts = line.split(" ")
        if parts[1] != "0":
            self.dropped += 1
            return OK
        info = self._info_from_pb(line, rssi, frame)
        if not self._matches(info):
            self.ignored += 1
            return OK
        self._add_candidate(info)
        return OK

    def _info_from_pb(self, line: str, rssi: int, frame: bytes) -> dict:
        p = line.split(" ")
        # PB 0 unk hidden ssid_len ssid chan sec priv psk bcn capab hascap
        #     rcap rsn_len rsn sr_len sr er_len er
        return {
            "bssid": frame[16:22],
            "beacon_int": int(p[10]),
            "capab": int(p[11]),
            "privacy": p[8] == "1",
            "channel": int(p[6]),
            "ssid": bytes.fromhex(p[5]) if p[5] != "-" else b"",
            "ssid_len": int(p[4]),
            "security": int(p[7]),
            "psk": p[9] == "1",
            "rsn": bytes.fromhex(p[15]) if p[15] != "-" else b"",
            "supp": bytes.fromhex(p[17]) if p[17] != "-" else b"",
            "ext": bytes.fromhex(p[19]) if p[19] != "-" else b"",
            "rssi": rssi,
        }

    def scan_done(self, now: int) -> int:
        rc, fired = self._time_entry(now)
        if rc != OK:
            return rc
        if fired:
            return ERR_STATE
        if self.state != ST_SCANNING:
            return ERR_STATE
        if not self.candidates:
            self._fail(FAIL_NO_BSS, 0)
            return OK
        best = 0
        for i in range(1, len(self.candidates)):
            c, b = self.candidates[i], self.candidates[best]
            if c["rssi"] > b["rssi"] or (c["rssi"] == b["rssi"]
                                         and c["bssid"] < b["bssid"]):
                best = i
        self.selected = self.candidates[best]
        self.candidates = []
        self.state = ST_AUTH_SENT
        self.phase = now
        auth = bytearray(le16(0x00B0) + le16(0) + self.selected["bssid"]
                         + STA_MAC + self.selected["bssid"] + le16(0))
        auth += le16(0) + le16(1) + le16(0)
        self.queue.append((EV_SEND_AUTH, FAIL_NONE, 0, bytes(auth),
                           b"\x00" * 6, 0, SEC_OPEN, b""))
        return OK

    def auth_resp(self, now: int, frame: bytes) -> int:
        rc, fired = self._time_entry(now)
        if rc != OK:
            return rc
        if fired:
            return ERR_STATE
        if self.state != ST_AUTH_SENT:
            self.ignored += 1
            return ERR_STATE
        if oracle_parse_auth(frame).split(" ")[1] != "0":
            self.ignored += 1
            return OK
        sel = self.selected
        assert sel is not None
        if frame[16:22] != sel["bssid"] or frame[4:10] != STA_MAC:
            self.ignored += 1
            return OK
        alg, txn, status = struct.unpack_from("<HHH", frame, 24)
        if alg != 0 or txn != 2 or status != 0:
            self._fail(FAIL_AUTH_REJECTED, status)
            return OK
        rates = sel["supp"] if sel["supp"] else sel["ext"]
        if not rates:
            self._fail(FAIL_NO_RATES, 0)
            return OK
        rsn = sel["rsn"] if sel["security"] == SEC_RSN and sel["rsn"] else b""
        buf = bytearray(le16(0) + le16(0) + sel["bssid"] + STA_MAC
                        + sel["bssid"] + le16(0))
        buf += le16(sel["capab"]) + le16(LISTEN_INTERVAL)
        buf += emit_ie(0, len(sel["ssid"]), sel["ssid"])
        buf += emit_ie(1, len(rates), rates)
        if rsn:
            buf += emit_ie(48, len(rsn), rsn)
        self.queue.append((EV_SEND_ASSOC, FAIL_NONE, 0, bytes(buf),
                           b"\x00" * 6, 0, SEC_OPEN, b""))
        self.state = ST_ASSOC_SENT
        self.phase = now
        return OK

    def assoc_resp(self, now: int, frame: bytes) -> int:
        rc, fired = self._time_entry(now)
        if rc != OK:
            return rc
        if fired:
            return ERR_STATE
        if self.state != ST_ASSOC_SENT:
            self.ignored += 1
            return ERR_STATE
        if oracle_parse_assoc(frame).split(" ")[1] != "0":
            self.ignored += 1
            return OK
        sel = self.selected
        assert sel is not None
        if frame[16:22] != sel["bssid"] or frame[4:10] != STA_MAC:
            self.ignored += 1
            return OK
        capab, status, aid_raw = struct.unpack_from("<HHH", frame, 24)
        aid = aid_raw & AID_MASK
        if status == 0 and AID_MIN <= aid <= AID_MAX:
            self.state = ST_ASSOCIATED
            self.queue.append((EV_ASSOCIATED, FAIL_NONE, 0, b"",
                               sel["bssid"], sel["channel"],
                               sel["security"], sel["ssid"]))
            return OK
        self._fail(FAIL_ASSOC_REJECTED, status)
        return OK

    def tick(self, now: int) -> int:
        rc, _ = self._time_entry(now)
        return rc

    def disconnect(self) -> int:
        if self.state == ST_IDLE:
            return OK
        self.state = ST_IDLE
        self.candidates = []
        self.selected = None
        self.queue.append(self._zero_event(EV_DISCONNECTED))
        return OK

    # -- harness line renderers -------------------------------------- #

    def state_line(self) -> str:
        if self.selected is not None:
            sel = (self.selected["bssid"].hex(), self.selected["channel"],
                   self.selected["security"])
        else:
            sel = ("-", 0, 0)
        return (f"SMST {self.state} {self.dropped} {self.ignored} "
                f"{int(self.selected is not None)} {sel[0]} {sel[1]} {sel[2]}")

    def pop_line(self) -> str:
        if not self.queue:
            return "SMPOP 0"
        parts = []
        for ev in self.queue:
            etype, reason, status, frame, bssid, chan, sec, ssid = ev
            parts.append(f" {etype}:{reason}:{status}:{len(frame)}:"
                         f"{hd(frame)}:{bssid.hex()}:{chan}:{sec}:"
                         f"{hd(ssid)}:{len(ssid)}")
        self.queue = []
        return "SMPOP" + "".join(parts)


# --------------------------------------------------------------------- #
# Compiler helpers and harness plumbing                                  #
# --------------------------------------------------------------------- #

def _compiler() -> str:
    cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
    if cc is None:
        raise unittest.SkipTest("no host C compiler available")
    return cc


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


class Harness:
    def __init__(self, binary: Path) -> None:
        self.proc = subprocess.Popen(
            [str(binary), "--harness"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            bufsize=1,
        )

    def send(self, line: str) -> str:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        out = self.proc.stdout.readline()
        if not out:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise AssertionError(f"harness died on: {line[:80]}\n{err}")
        return out.strip()

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=30)


class WifiBssTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="wifi-bss-test-")
        cls.addClassCleanup(cls._tmp.cleanup)
        tmp = Path(cls._tmp.name)
        cls.cc = _compiler()
        cls.obj = tmp / "wifi_bss.o"
        proc = _run([cls.cc, *OBJ_FLAGS, "-I", str(MODULE_DIR / "include"),
                     "-c", str(SOURCE), "-o", str(cls.obj)])
        assert proc.returncode == 0, f"freestanding obj build failed:\n{proc.stderr}"
        cls.bin_plain = tmp / "test_plain"
        cls.bin_ubsan = tmp / "test_ubsan"
        cls.bin_asan = tmp / "test_asan"
        for out, flags in ((cls.bin_plain, TEST_FLAGS),
                           (cls.bin_ubsan, UBSAN_FLAGS),
                           (cls.bin_asan, ASAN_FLAGS)):
            proc = _run([cls.cc, *flags, "-I", str(MODULE_DIR / "include"),
                         str(CTEST), str(cls.obj), "-o", str(out)])
            assert proc.returncode == 0, f"test build failed ({out}):\n{proc.stderr}"
        cls.asan_runtime_ok = cls._probe_asan(tmp)
        cls.harness = Harness(cls.bin_plain)
        cls.addClassCleanup(cls.harness.close)

    @classmethod
    def _probe_asan(cls, tmp: Path) -> bool:
        probe = tmp / "asan_probe.c"
        probe.write_text("int main(void) { return 0; }\n", encoding="utf-8")
        binp = tmp / "asan_probe"
        proc = _run([cls.cc, "-fsanitize=address", str(probe), "-o", str(binp)])
        if proc.returncode != 0:
            return False
        return _run([str(binp)]).returncode == 0

    def h(self, line: str) -> str:
        return self.harness.send(line)

    # ---------------------------------------------------------------- #
    # Build proofs                                                      #
    # ---------------------------------------------------------------- #

    def test_01_strict_build_ok(self) -> None:
        self.assertTrue(self.obj.exists())
        self.assertTrue(self.bin_plain.exists())

    def test_02_nm_zero_undefined_symbols(self) -> None:
        nm = shutil.which("nm")
        if nm is None:
            self.skipTest("nm not available for freestanding proof")
        proc = _run([nm, str(self.obj)])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        undefined = [ln for ln in proc.stdout.splitlines()
                     if re.search(r"\sU\s", ln)]
        self.assertEqual(undefined, [],
                         f"undefined symbols in freestanding obj: {undefined}")

    def test_03_c_test_plain(self) -> None:
        proc = _run([str(self.bin_plain)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("WIFI-BSS-TEST-OK", proc.stdout)

    def test_04_c_test_ubsan(self) -> None:
        proc = _run([str(self.bin_ubsan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("WIFI-BSS-TEST-OK", proc.stdout)

    def test_05_c_test_asan(self) -> None:
        if not self.asan_runtime_ok:
            self.skipTest("host cannot map ASan shadow (hard RLIMIT_DATA); "
                          "covered on the CI ubuntu runner")
        proc = _run([str(self.bin_asan)])
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("WIFI-BSS-TEST-OK", proc.stdout)

    def test_00_readme_and_board(self) -> None:
        text = README.read_text(encoding="utf-8")
        self.assertIn(PINNED_HOSTAP_COMMIT,
                      text, "README must cite the pinned hostap 2.11 commit")
        with BOARD.open("rb") as fh:
            board = tomllib.load(fh)
        wifi = board["wifi"]
        self.assertEqual(wifi["chip"], "WCN3990")
        self.assertEqual(wifi["transport"], "snoc")
        self.assertEqual(wifi["compatible"], "qcom,wcn3990-wifi")

    # ---------------------------------------------------------------- #
    # Deterministic oracle comparisons                                  #
    # ---------------------------------------------------------------- #

    def test_10_parse_deterministic(self) -> None:
        cases: list[tuple[int, bytes]] = []
        # canonical RSN / open / WEP / hidden
        cases.append((0, good_rsn_beacon()))
        cases.append((6, good_rsn_beacon()))
        cases.append((0, open_beacon()))
        cases.append((0, open_beacon(capab=0x0011)))  # WEP
        cases.append((9, open_beacon(capab=0x0001)))
        cases.append((0, build_beacon(8, AP1, 0x0001, 100,
                                      emit_ie(0, 0, b"")
                                      + emit_ie(3, 1, bytes([6]))
                                      + emit_ie(48, len(rsn_body()),
                                                rsn_body()))))
        # probe resp subtype
        cases.append((0, build_beacon(5, AP1, 0x0431, 100,
                                      rsn_beacon_ie_bytes(
                                          SSID_WPA, 11,
                                          emit_ie(48, len(rsn_body()),
                                                  rsn_body())))))
        # missing SSID
        cases.append((0, build_beacon(8, AP1, 0x0001, 100,
                                      emit_ie(3, 1, bytes([6])))))
        # no SSID and no DS -> channel error with fallback 0 / 15
        cases.append((0, build_beacon(8, AP1, 0x0001, 100,
                                      emit_ie(0, 4, b"test"))))
        cases.append((15, build_beacon(8, AP1, 0x0001, 100,
                                       emit_ie(0, 4, b"test"))))
        # DS channel 0 / 15 / 1 / 14
        for ch in (0, 15, 1, 14):
            cases.append((5, build_beacon(8, AP1, 0x0001, 100,
                                          emit_ie(0, 4, b"test")
                                          + emit_ie(3, 1, bytes([ch])))))
        # 33-byte SSID ignored
        cases.append((0, build_beacon(8, AP1, 0x0001, 100,
                                      emit_ie(0, 33, bytes(range(33)))
                                      + emit_ie(3, 1, bytes([6])))))
        # trailing fragment / datalen overrun
        good = good_rsn_beacon()
        cases.append((0, good + b"\xdd"))
        cases.append((0, good[:-2]))
        # FC corruption / wrong subtypes / short frames
        cases.append((0, bytes([good[0] | 0x03]) + good[1:]))
        cases.append((0, bytes([0x04]) + good[1:]))
        cases.append((0, bytes([0x40]) + good[1:]))
        cases.append((0, bytes([0x00]) + good[1:]))
        cases.append((0, good[:35]))
        # RSN variants (each rebuilt with the oracle body helpers)
        variants = {
            "version2": rsn_body(version=2),
            "group-tkip": rsn_body(group=SEL_TKIP),
            "group-wpa1": rsn_body(group=SEL_WPA1),
            "pairwise-1x": rsn_body(pairwise=(SEL_AKM_1X,)),
            "akm-sae": rsn_body(akms=(SEL_AKM_SAE,)),
            "akm-1x": rsn_body(akms=(SEL_AKM_1X,)),
            "akm-psk256": rsn_body(akms=(SEL_AKM_PSK256,)),
            "akm-wpa1": rsn_body(akms=(SEL_WPA1,)),
            "multi-suite": rsn_body(pairwise=(SEL_TKIP, SEL_CCMP),
                                    akms=(SEL_AKM_SAE, SEL_AKM_PSK)),
            "no-capab": rsn_body(capab=b""),
            "garbage-tail": rsn_body() + b"\x77",
            "short-1": b"\x01",
            "cut-6": rsn_body()[:6],
            "pcnt-overflow": le16(1) + SEL_CCMP + le16(0x7FFF) + SEL_CCMP
                             + le16(1) + SEL_AKM_PSK + b"\x00\x00",
            "acnt-overflow": le16(1) + SEL_CCMP + le16(1) + SEL_CCMP
                             + le16(0x7FFF) + SEL_AKM_PSK + b"\x00\x00",
        }
        for name, body in variants.items():
            cases.append((0, build_beacon(8, AP1, 0x0001, 100,
                                          emit_ie(0, 4, b"test")
                                          + emit_ie(3, 1, bytes([6]))
                                          + emit_ie(48, len(body), body))))
        # duplicate RSN IE: identical vs different
        dup_same = (emit_ie(0, 4, b"test") + emit_ie(3, 1, bytes([6]))
                    + emit_ie(48, len(rsn_body()), rsn_body())
                    + emit_ie(48, len(rsn_body()), rsn_body()))
        dup_diff = (emit_ie(0, 4, b"test") + emit_ie(3, 1, bytes([6]))
                    + emit_ie(48, len(rsn_body()), rsn_body())
                    + emit_ie(48, 18, rsn_body(capab=b"")))
        cases.append((0, build_beacon(8, AP1, 0x0001, 100, dup_same)))
        cases.append((0, build_beacon(8, AP1, 0x0001, 100, dup_diff)))
        # WPA1 vendor IE never an RSN
        wpa1_ie = emit_ie(221, 16, bytes([0x00, 0x50, 0xF2, 0x01, 0x01, 0x00,
                                          0x00, 0x50, 0xF2, 0x02, 0x01, 0x00,
                                          0x00, 0x50, 0xF2, 0x02]))
        cases.append((0, build_beacon(8, AP1, 0x0011, 100,
                                      emit_ie(0, len(SSID_WPA), SSID_WPA)
                                      + emit_ie(3, 1, bytes([6])) + wpa1_ie)))

        for i, (fb, frame) in enumerate(cases):
            expected = oracle_parse_bss(frame, fb, -50)
            out = self.h(f"PARSE {fb} -50 {frame.hex()}")
            self.assertEqual(out, expected, f"case {i}")

    def test_11_auth_assoc_parse_oracle(self) -> None:
        rng = __import__("random").Random(20270103)
        for i in range(200):
            bssid = bytes(rng.randrange(256) for _ in range(6))
            da = rng.choice([STA_MAC, AP2, bssid])
            if rng.random() < 0.5:
                frame = build_auth_resp(bssid, da,
                                        rng.choice([0, 0, 0, 1, 2]),
                                        rng.choice([1, 2, 2, 3]),
                                        rng.choice([0, 0, 0, 1, 16, 18]))
                expected = oracle_parse_auth(frame)
                out = self.h(f"AUTH {frame.hex()}")
            else:
                frame = build_assoc_resp(bssid, da,
                                         rng.randrange(65536),
                                         rng.choice([0, 0, 0, 1, 12, 18]),
                                         rng.choice(
                                             [0, 1, 5, 2007, 2008, 0xC001]))
                expected = oracle_parse_assoc(frame)
                out = self.h(f"ARESP {frame.hex()}")
            self.assertEqual(out, expected, f"case {i}")
        # structural rejections
        for frame, expected in (
            (build_auth_resp(AP1, STA_MAC, 0, 2, 0)[:29],
             f"AR {ERR_FRAME}"),
            (bytes([0xB3]) + build_auth_resp(AP1, STA_MAC, 0, 2, 0)[1:],
             f"AR {ERR_FRAME}"),
            (build_assoc_resp(AP1, STA_MAC, 0, 0, 1)[:29],
             f"A2 {ERR_FRAME}"),
            (bytes([0x80]) + build_assoc_resp(AP1, STA_MAC, 0, 0, 1)[1:],
             f"A2 {ERR_FRAME}"),
        ):
            cmd = "AUTH" if expected.startswith("AR") else "ARESP"
            out = self.h(f"{cmd} {frame.hex()}")
            self.assertEqual(out, expected)

    def test_12_build_assoc_oracle(self) -> None:
        rng = __import__("random").Random(20270104)
        # deterministic exact-capacity and argument cases first
        rates8 = RATES_BG
        rsn20 = rsn_body()
        total = 28 + 2 + len(SSID_WPA) + 2 + len(rates8) + 2 + len(rsn20)
        expected = oracle_build_assoc(0x0431, 1, SSID_WPA, rates8, rsn20, total)
        self.assertEqual(self.h(f"BASSOC 1073 1 {SSID_WPA.hex()} "
                                f"{rates8.hex()} {rsn20.hex()} {total}"),
                         expected)
        self.assertEqual(
            self.h(f"BASSOC 1073 1 {SSID_WPA.hex()} {rates8.hex()} "
                   f"{rsn20.hex()} {total - 1}"),
            f"B2 {ERR_CAPACITY} - -")
        self.assertEqual(
            self.h(f"BASSOC 1073 1 {SSID_WPA.hex()} {rates8.hex()} "
                   f"{rsn20.hex()} {total + 100}"),
            oracle_build_assoc(0x0431, 1, SSID_WPA, rates8, rsn20,
                               total + 100))
        # rates empty -> argument error (harness sends '-' -> len 0)
        self.assertEqual(
            self.h(f"BASSOC 1 1 {SSID_WPA.hex()} - - 600"),
            f"B2 {ERR_ARGUMENT} - -")
        # ssid 33 bytes -> argument error
        self.assertEqual(
            self.h(f"BASSOC 1 1 {bytes(range(33)).hex()} {rates8.hex()} - 600"),
            f"B2 {ERR_ARGUMENT} - -")
        # 60 random full-coverage tuples
        for i in range(60):
            capab = rng.randrange(65536)
            listen = rng.randrange(65536)
            ssid = bytes(rng.randrange(256)
                         for _ in range(rng.choice([0, 1, 4, 12, 32])))
            rates = bytes(rng.randrange(256)
                          for _ in range(rng.choice([1, 8, 32, 255])))
            rsn = bytes(rng.randrange(256)
                        for _ in range(rng.choice([0, 20, 255])))
            cap = rng.choice([total // 2, 300, 576, 584])
            expected = oracle_build_assoc(capab, listen, ssid, rates, rsn, cap)
            out = self.h(f"BASSOC {capab} {listen} {hd(ssid)} "
                         f"{rates.hex()} {hd(rsn)} {cap}")
            self.assertEqual(out, expected, f"tuple {i}")
        # auth request frames
        for seq in (0, 1, 0x1234, 0xFFFF):
            self.assertEqual(self.h(f"BAUTH {seq}"), oracle_build_auth(seq))

    def test_13_fuzz_parse_5000(self) -> None:
        rng = __import__("random").Random(20270107)
        for i in range(5000):
            frame, fb = self._random_beacon(rng)
            rssi = rng.randrange(-128, 128)
            expected = oracle_parse_bss(frame, fb, rssi)
            out = self.h(f"PARSE {fb} {rssi} {frame.hex()}")
            self.assertEqual(out, expected, f"fuzz case {i}")

    def _random_beacon(self, rng) -> tuple[bytes, int]:
        if rng.random() < 0.10:
            # pure garbage
            n = rng.randrange(0, 220)
            return (bytes(rng.randrange(256) for _ in range(n)),
                    rng.randrange(0, 20))
        stype = rng.choice([8, 8, 8, 5, 0, 4, 11, 2])
        bssid = bytes(rng.randrange(256) for _ in range(6))
        capab = rng.choice([0x0001, 0x0011, 0x0431, 0x0501,
                            rng.randrange(65536)])
        bcn = rng.choice([100, 102, rng.randrange(65536)])
        ies = bytearray()
        # core IEs with some probability
        if rng.random() < 0.85:
            ln = rng.choice([0, 0, 1, 4, 12, 32, 33, rng.randrange(0, 40)])
            data = bytes(rng.randrange(256) for _ in range(min(ln, 40)))
            ies += emit_ie(0, ln, data[:ln])
        if rng.random() < 0.5:
            ies += emit_ie(1, len(RATES_BG), RATES_BG)
        if rng.random() < 0.7:
            ch = rng.choice([1, 6, 11, 14, 0, 15, rng.randrange(0, 20)])
            ies += emit_ie(3, 1, bytes([ch]))
        if rng.random() < 0.6:
            body = self._random_rsn_body(rng)
            ies += emit_ie(48, len(body), body)
        if rng.random() < 0.3:
            ext = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 9)))
            ies += emit_ie(50, len(ext), ext)
        if rng.random() < 0.25:
            v = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 20)))
            ies += emit_ie(221, len(v), v)
        # 0-6 junk IEs (unknown ids or truncated)
        for _ in range(rng.randrange(0, 6)):
            eid = rng.choice([74, 221, 45, 192, rng.randrange(256)])
            data = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 30)))
            declared = len(data)
            if rng.random() < 0.25:
                declared = len(data) + rng.randrange(1, 60)
            ies += emit_ie(eid, declared, data)
        frame = build_beacon(stype, bssid, capab, bcn, bytes(ies))
        if rng.random() < 0.06:
            frame = frame[:rng.randrange(0, max(1, len(frame)))]
        fb = rng.choice([0, 0, 1, 6, 11, 14, 15])
        return (frame, fb)

    def _random_rsn_body(self, rng) -> bytes:
        if rng.random() < 0.55:
            body = rsn_body(
                version=rng.choice([1, 1, 1, 1, 2, 0]),
                group=rng.choice([SEL_CCMP, SEL_CCMP, SEL_TKIP, SEL_WPA1]),
                pairwise=tuple(rng.choice([SEL_CCMP, SEL_CCMP, SEL_TKIP,
                                           SEL_AKM_1X])
                               for _ in range(rng.choice([1, 1, 1, 2, 3]))),
                akms=tuple(rng.choice([SEL_AKM_PSK, SEL_AKM_PSK, SEL_AKM_SAE,
                                       SEL_AKM_1X, SEL_AKM_PSK256, SEL_WPA1])
                           for _ in range(rng.choice([1, 1, 1, 2]))),
                capab=rng.choice([b"", b"\x00\x00", b"\x0c\x00",
                                  bytes(rng.randrange(256)
                                        for _ in range(2))]),
            )
            roll = rng.random()
            if roll < 0.08:
                body += bytes(rng.randrange(256)
                              for _ in range(rng.randrange(1, 5)))
            elif roll < 0.14:
                body = body[:rng.randrange(0, max(1, len(body)))]
            return body
        # random bytes (often malformed)
        return bytes(rng.randrange(256) for _ in range(rng.randrange(0, 40)))

    # ---------------------------------------------------------------- #
    # State machine oracle walk                                         #
    # ---------------------------------------------------------------- #

    def test_20_sm_oracle_walks(self) -> None:
        for seq in range(3):
            with self.subTest(sequence=seq):
                self._sm_walk(seq)

    def _sm_walk(self, seq: int) -> None:
        rng = __import__("random").Random(20270200 + seq)
        configs = [
            (1000, 500, 500, 0, SSID_WPA),
            (300, 200, 200, 1, b""),
            (150, 80, 90, 0, SSID_WPA),
        ]
        scan_to, auth_to, assoc_to, allow_open, target = configs[seq]
        model = OracleSM(scan_to, auth_to, assoc_to, bool(allow_open), target)
        self.assertEqual(
            self.h(f"SMINIT {scan_to} {auth_to} {assoc_to} {allow_open} "
                   f"{target.hex()}"),
            "SM 0")
        self.assertEqual(self.h("SMSTATE"), model.state_line())
        self.assertEqual(self.h("SMPOP"), model.pop_line())

        now = 0
        for step in range(150):
            roll = rng.random()
            if rng.random() < 0.08:
                now = max(0, now - rng.randrange(1, 60))
            else:
                now += rng.randrange(0, 120)
            if roll < 0.14:
                rc = model.start_scan(now)
                out = self.h(f"SMSTART {now}")
            elif roll < 0.47:
                frame, rssi = self._random_scan_frame(rng, target, allow_open)
                rc = model.scan_result(now, frame, rssi)
                out = self.h(f"SMRESULT {now} {rssi} {frame.hex()}")
            elif roll < 0.60:
                rc = model.scan_done(now)
                out = self.h(f"SMDONE {now}")
            elif roll < 0.76:
                frame = self._random_auth_frame(rng, model)
                rc = model.auth_resp(now, frame)
                out = self.h(f"SMAUTH {now} {frame.hex()}")
            elif roll < 0.88:
                frame = self._random_assoc_frame(rng, model)
                rc = model.assoc_resp(now, frame)
                out = self.h(f"SMARESP {now} {frame.hex()}")
            elif roll < 0.94:
                rc = model.tick(now)
                out = self.h(f"SMTICK {now}")
            else:
                rc = model.disconnect()
                out = self.h("SMDISC")
            self.assertEqual(out, f"SM {rc}", f"seq {seq} step {step}")
            self.assertEqual(self.h("SMSTATE"), model.state_line(),
                             f"seq {seq} step {step}")
            self.assertEqual(self.h("SMPOP"), model.pop_line(),
                             f"seq {seq} step {step}")

    def _random_scan_frame(self, rng, target: bytes,
                           allow_open: int) -> tuple[bytes, int]:
        kind = rng.random()
        rssi = rng.randrange(-95, -20)
        if kind < 0.35:
            ssid = target if target else SSID_WPA
            return (good_rsn_beacon(rng.choice([AP1, AP2]), ssid,
                                    rng.choice([1, 6, 11])), rssi)
        if kind < 0.5 and allow_open:
            return (open_beacon(rng.choice([AP1, AP3])), rssi)
        if kind < 0.6:
            frame = bytearray(good_rsn_beacon())
            frame[0] |= rng.choice([0x01, 0x04])
            return (bytes(frame), rssi)
        if kind < 0.7:
            return (good_rsn_beacon()[:rng.randrange(10, 36)], rssi)
        return self._random_beacon(rng)

    def _random_auth_frame(self, rng, model: OracleSM) -> bytes:
        kind = rng.random()
        if model.selected is not None and kind < 0.5:
            bssid = model.selected["bssid"]
            return build_auth_resp(bssid, STA_MAC, 0, 2,
                                   rng.choice([0, 0, 0, 0, 1, 16, 18]))
        if kind < 0.7:
            return build_auth_resp(rng.choice([AP1, AP2]),
                                   rng.choice([STA_MAC, AP2]), 0, 2, 0)
        if kind < 0.85:
            return build_auth_resp(AP1, STA_MAC, 0, 2, 0)[:rng.randrange(5, 30)]
        return bytes(rng.randrange(256) for _ in range(rng.randrange(0, 60)))

    def _random_assoc_frame(self, rng, model: OracleSM) -> bytes:
        kind = rng.random()
        if model.selected is not None and kind < 0.5:
            bssid = model.selected["bssid"]
            return build_assoc_resp(bssid, STA_MAC, 0x0001,
                                    rng.choice([0, 0, 0, 0, 1, 12, 18]),
                                    rng.choice([1, 5, 42, 2007, 0, 2008,
                                                0xC001]))
        if kind < 0.7:
            return build_assoc_resp(rng.choice([AP1, AP2]),
                                    rng.choice([STA_MAC, AP2]), 0x0001, 0, 5)
        if kind < 0.85:
            return build_assoc_resp(AP1, STA_MAC, 0, 0, 5)[:rng.randrange(5, 30)]
        return bytes(rng.randrange(256) for _ in range(rng.randrange(0, 60)))

    # ---------------------------------------------------------------- #
    # Real C source mutants (compile OK, self-test must FAIL)           #
    # ---------------------------------------------------------------- #

    MUTANTS = [
        (
            "beacon-subtype-mask-truncated",
            "        uint8_t subtype = (uint8_t)((fc & WIFI_BSS_FC_STYPE_MASK) >> 4);",
            "        uint8_t subtype = (uint8_t)((fc & 0x7u) >> 4);",
        ),
        (
            "ie-walk-trailing-fragment-accepted",
            """        if (remaining < 2u) {
            /* trailing 1-byte fragment */
            return WIFI_BSS_ERR_PARSE;
        }""",
            """        if (remaining < 2u) {
            /* MUTANT: trailing fragment tolerated */
            break;
        }""",
        ),
        (
            "rsn-trailing-garbage-accepted",
            """    } else {
        /* trailing fragment or PMKID list: strict exact-consumption rule */
        return -1;
    }""",
            """    } else {
        /* MUTANT: trailing garbage tolerated */
        *has_capab = false;
    }""",
        ),
        (
            "suite-compare-shortened-to-3-bytes",
            "    return bytes_equal(suite, selector, 4u);",
            "    return bytes_equal(suite, selector, 3u);",
        ),
        (
            "timeout-equality-dropped",
            "    if (now_ms - sm->phase_start_ms >= limit) {",
            "    if (now_ms - sm->phase_start_ms > limit) {",
        ),
        (
            "auth-da-match-removed",
            """    if (!bytes_equal(frame + 16u, sm->selected.bssid, WIFI_BSS_MAC_LEN) ||
        !bytes_equal(frame + 4u, sm->cfg.sta_mac, WIFI_BSS_MAC_LEN)) {
        sm->ignored_frames++;
        return WIFI_BSS_OK;
    }

    if (auth.auth_alg != WIFI_BSS_AUTH_ALG_OPEN ||""",
            """    if (!bytes_equal(frame + 16u, sm->selected.bssid, WIFI_BSS_MAC_LEN) ||
        false) {
        sm->ignored_frames++;
        return WIFI_BSS_OK;
    }

    if (auth.auth_alg != WIFI_BSS_AUTH_ALG_OPEN ||""",
        ),
        (
            "aid-lower-bound-removed",
            """    if (assoc.status_code == 0u && aid >= WIFI_BSS_AID_MIN &&
        aid <= WIFI_BSS_AID_MAX) {""",
            """    if (assoc.status_code == 0u && aid <= WIFI_BSS_AID_MAX) {""",
        ),
    ]

    def test_30_mutations_fail_the_self_test(self) -> None:
        source = SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(len(self.MUTANTS), 6,
                                "the card requires at least 6 real mutants")
        with tempfile.TemporaryDirectory(prefix="wifi-bss-mut-") as mut_tmp:
            work = Path(mut_tmp)
            for name, old, new in self.MUTANTS:
                with self.subTest(mutant=name):
                    count = source.count(old)
                    self.assertEqual(
                        count, 1,
                        f"mutation anchor {name!r} must appear exactly once")
                    mutant_src = work / f"wifi_bss_{name}.c"
                    mutant_src.write_text(source.replace(old, new, 1),
                                          encoding="utf-8")
                    obj = work / f"{name}.o"
                    built = _run(
                        [self.cc, *OBJ_FLAGS, "-I", str(MODULE_DIR / "include"),
                         "-c", str(mutant_src), "-o", str(obj)]
                    )
                    self.assertEqual(
                        built.returncode, 0,
                        f"mutant {name} must compile:\n{built.stderr}")
                    binp = work / name
                    linked = _run(
                        [self.cc, *TEST_FLAGS, "-I", str(MODULE_DIR / "include"),
                         str(CTEST), str(obj), "-o", str(binp)]
                    )
                    self.assertEqual(
                        linked.returncode, 0, f"mutant {name} test build:\n{linked.stderr}")
                    ran = _run([str(binp)])
                    self.assertNotEqual(
                        ran.returncode, 0,
                        f"mutant {name} must fail the self-test")
                    self.assertIn("FAIL", ran.stdout,
                                  f"mutant {name} must print FAIL")


if __name__ == "__main__":
    unittest.main()
