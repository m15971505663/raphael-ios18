# SPDX-License-Identifier: BSD-2-Clause-Patent
"""T-M1-77: host tests for the builtin platform expert personality patch.

Extracts the real delivered content from core/0013 (new
iokit/Kernel/RaphaelPlatformExpert.cpp source, iokit/conf/files hunk and the
iokit/KernelConfigTables.cpp hunks applied onto the pinned 47-line template
with a small unified-diff apply function), reconstructs the
gIOKernelConfigTables OpenStep string, parses it with a strict recursive
descent subset parser, checks the personality/class-name/anchor contract,
compiles the delivered .cpp against a minimal mock IOKit header with
-Werror and asserts start() behaviour, models IOKit probe-score matching
with the retained IOPanicPlatform fallback, and runs four compiled or
parsed mutation negatives.
Catches: wrong personality keys/score, missing fallback personality,
class-name drift between config tables and C++ source, missing metaclass
anchor, start() that skips the IOPlatformExpert base-class initialization,
missing registerService(), OpenStep syntax breakage that would make
OSUnserialize return NULL, and silent compilation of a broken harness.
"""

from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
PATCH_REL = "core/0013-builtin-platform-expert-personality.patch"
PATCH_PATH = PATCH_DIR / PATCH_REL
SERIES_PATH = PATCH_DIR / "series"

CPP_REL = "iokit/Kernel/RaphaelPlatformExpert.cpp"
CONF_REL = "iokit/conf/files"
TABLES_REL = "iokit/KernelConfigTables.cpp"
CLASS_NAME = "RaphaelPlatformExpert"

# Pinned xnu-11215.81.4 iokit/KernelConfigTables.cpp (47 lines, unmodified).
PINNED_TABLES = """/*
 * Copyright (c) 1998-2012 Apple Inc. All rights reserved.
 *
 * @APPLE_OSREFERENCE_LICENSE_HEADER_START@
 *
 * This file contains Original Code and/or Modifications of Original Code
 * as defined in and that are subject to the Apple Public Source License
 * Version 2.0 (the 'License'). You may not use this file except in
 * compliance with the License. The rights granted to you under the License
 * may not be used to create, or enable the creation or redistribution of,
 * unlawful or unlicensed copies of an Apple operating system, or to
 * circumvent, violate or enable the circumvention of violation of, any
 * terms of an Apple operating system software license agreement.
 *
 * Please obtain a copy of the License at
 * http://www.opensource.apple.com/apsl/ and read it before using this file.
 *
 * The Original Code and all software distributed under the License are
 * distributed on an 'AS IS' basis, WITHOUT WARRANTY OF ANY KIND, EITHER
 * EXPRESS OR IMPLIED, AND APPLE HEREBY DISCLAIMS ALL SUCH WARRANTIES,
 * INCLUDING WITHOUT LIMITATION, ANY WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE, QUIET ENJOYMENT OR NON-INFRINGEMENT.
 * Please see the License for the specific language governing rights and
 * limitations under the License.
 *
 * @APPLE_OSREFERENCE_LICENSE_HEADER_END@
 */
/*
 * NOTICE: This file was modified by SPARTA, Inc. in 2005 to introduce
 * support for mandatory and extensible security protections.  This notice
 * is included in support of clause 2.2 (b) of the Apple Public License,
 * Version 2.0.
 */

const char * gIOKernelConfigTables =
    "("
    "   {"
    "     'IOClass'         = IOPanicPlatform;"
    "     'IOProviderClass' = IOPlatformExpertDevice;"
    "     'IOProbeScore'    = 0:32;"
    "   },"
    "   {"
    "     'IOClass'         = IOExclaveProxy;"
    "     'IOProviderClass' = IOService;"
    "     'IOExclaveProxy'  = 1:32;"
    "   }"
    ")";
"""


class OpenStepParseError(ValueError):
    """Raised when the strict OpenStep subset parser rejects input."""


class _OpenStepParser:
    """Recursive descent parser for the gIOKernelConfigTables subset.

    Supports one outer (...) array of {...} dictionaries whose entries are
    'key' = value; pairs, quoted 'string' scalars and integers with an
    optional :<width> type suffix. Anything else is rejected.
    """

    _WIDTHS = (8, 16, 32, 64)

    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.n = len(text)
        self.number_widths: list[int] = []

    def _error(self, msg: str) -> None:
        raise OpenStepParseError(f"{msg} at offset {self.pos}")

    def _peek(self) -> str:
        while self.pos < self.n and self.text[self.pos] in " \t\r\n":
            self.pos += 1
        return self.text[self.pos] if self.pos < self.n else ""

    def _expect(self, ch: str) -> None:
        if self._peek() != ch:
            self._error(f"expected {ch!r}")
        self.pos += 1

    def parse_document(self) -> list:
        value = self._parse_array()
        self._peek()
        if self.pos != self.n:
            self._error("trailing garbage after top-level array")
        return value

    def _parse_array(self) -> list:
        self._expect("(")
        items: list = []
        if self._peek() == ")":
            self.pos += 1
            return items
        while True:
            items.append(self._parse_element())
            nxt = self._peek()
            if nxt == ",":
                self.pos += 1
                if self._peek() == ")":
                    self._error("missing array element after ','")
                continue
            if nxt == ")":
                self.pos += 1
                return items
            self._error("expected ',' or ')' between array elements")

    def _parse_element(self):
        if self._peek() == "{":
            return self._parse_dict()
        return self._parse_value()

    def _parse_dict(self) -> dict:
        self._expect("{")
        result: dict = {}
        if self._peek() == "}":
            self.pos += 1
            return result
        while True:
            key = self._parse_quoted()
            if self._peek() != "=":
                self._error("expected '=' in dictionary entry")
            self.pos += 1
            value = self._parse_value()
            if self._peek() != ";":
                self._error("expected ';' after dictionary entry")
            self.pos += 1
            result[key] = value
            nxt = self._peek()
            if nxt == "}":
                self.pos += 1
                return result
            if nxt == "," or nxt == "=" or nxt == ";":
                self._error("comma is not valid between dictionary entries")
            # OpenStep dictionary entries are whitespace separated.

    def _parse_value(self):
        ch = self._peek()
        if ch == "'":
            return self._parse_quoted()
        if ch.isdigit() or ch == "-":
            return self._parse_number()
        if ch.isalpha() or ch == "_":
            return self._parse_bare_word()
        self._error("expected quoted string, bare word or number")

    _BARE_STOP = "{}(),;="

    def _parse_bare_word(self) -> str:
        out: list[str] = []
        while self.pos < self.n:
            ch = self.text[self.pos]
            if ch in self._BARE_STOP or ch in " \t\r\n":
                break
            out.append(ch)
            self.pos += 1
        if not out:
            self._error("empty bare word")
        return "".join(out)

    def _parse_quoted(self) -> str:
        if self._peek() != "'":
            self._error("expected quoted string")
        self.pos += 1
        out: list[str] = []
        while True:
            if self.pos >= self.n:
                self._error("unterminated quoted string")
            ch = self.text[self.pos]
            if ch == "'":
                self.pos += 1
                return "".join(out)
            if ch == "\\":
                self._error("escape sequences not in strict subset")
            out.append(ch)
            self.pos += 1

    def _parse_number(self) -> int:
        start = self.pos
        if self.text[self.pos] == "-":
            self.pos += 1
        digits_start = self.pos
        while self.pos < self.n and self.text[self.pos].isdigit():
            self.pos += 1
        if self.pos == digits_start:
            self._error("invalid number")
        value = int(self.text[start:self.pos])
        if self._peek() == ":":
            self.pos += 1
            wstart = self.pos
            while self.pos < self.n and self.text[self.pos].isdigit():
                self.pos += 1
            if self.pos == wstart:
                self._error("missing bit width after ':'")
            width = int(self.text[wstart:self.pos])
            if width not in self._WIDTHS:
                self._error("unsupported integer bit width")
            self.number_widths.append(width)
        return value


def parse_openstep(text: str) -> tuple[list, list[int]]:
    parser = _OpenStepParser(text)
    return parser.parse_document(), parser.number_widths


def read_patch_text() -> str:
    return PATCH_PATH.read_text(encoding="utf-8")


def split_patch_sections(patch_text: str) -> dict[str, list[str]]:
    """Split a git format-patch file into path -> section body lines."""
    sections: dict[str, list[str]] = {}
    current_path: str | None = None
    current: list[str] = []
    for line in patch_text.splitlines():
        if line.startswith("diff --git a/"):
            if current_path is not None:
                sections[current_path] = current
            match = re.match(r"diff --git a/(.*) b/(.*)$", line)
            if not match or match.group(1) != match.group(2):
                raise AssertionError(f"unparsable diff --git header: {line!r}")
            current_path = match.group(1)
            current = []
        elif current_path is not None:
            current.append(line)
    if current_path is not None:
        sections[current_path] = current
    return sections


def apply_unified_hunks(orig_text: str, section: list[str]) -> str:
    """Apply a plain unified diff section to original text (no fuzz)."""
    assert orig_text.endswith("\n"), "pinned template must end with newline"
    orig_lines = orig_text.splitlines()
    result: list[str] = []
    pos = 0
    hunks: list[list[str]] = []
    starts: list[int] = []
    index = -1
    for line in section:
        match = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
        if match:
            index += 1
            starts.append(int(match.group(1)))
            hunks.append([])
            continue
        if index >= 0:
            if line.startswith((" ", "+", "-")) or line.startswith("\\"):
                hunks[index].append(line)
            elif line == "":
                hunks[index].append(" ")
            elif line.startswith(("--- ", "+++ ", "index ")):
                continue
            else:
                raise AssertionError(f"unexpected hunk line: {line!r}")
        elif not line.startswith(("--- ", "+++ ", "index ", "new file mode",
                                  "deleted file mode")):
            raise AssertionError(f"unexpected patch line: {line!r}")
    if not hunks:
        raise AssertionError("section contains no hunks")
    for i, body in enumerate(hunks):
        target = starts[i] - 1
        if target < pos:
            raise AssertionError("overlapping hunks in section")
        result.extend(orig_lines[pos:target])
        pos = target
        for body_line in body:
            if body_line.startswith("\\"):
                continue
            tag = body_line[0] if body_line else " "
            payload = body_line[1:] if body_line else ""
            if tag == " ":
                if pos >= len(orig_lines) or orig_lines[pos] != payload:
                    raise AssertionError(
                        f"context mismatch at line {pos + 1}: {payload!r}"
                    )
                result.append(payload)
                pos += 1
            elif tag == "-":
                if pos >= len(orig_lines) or orig_lines[pos] != payload:
                    raise AssertionError(
                        f"deletion mismatch at line {pos + 1}: {payload!r}"
                    )
                pos += 1
            elif tag == "+":
                result.append(payload)
            else:
                raise AssertionError(f"unexpected hunk line: {body_line!r}")
    result.extend(orig_lines[pos:])
    return "\n".join(result) + "\n"


def extract_new_file_source(section: list[str]) -> str:
    if not any(line == "--- /dev/null" for line in section):
        raise AssertionError("new-file section lacks --- /dev/null")
    if sum(1 for l in section if l.startswith("+++ b/")) != 1:
        raise AssertionError("new-file section lacks single +++ header")
    body = False
    lines: list[str] = []
    for line in section:
        if line.startswith("@@"):
            body = True
            continue
        if body and line.startswith("+") and not line.startswith("+++"):
            lines.append(line[1:])
    return "\n".join(lines) + "\n"


_C_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "'": "'",
              "0": "\0"}


def decode_c_string(body: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            if i + 1 >= len(body) or body[i + 1] not in _C_ESCAPES:
                raise AssertionError(f"unsupported C escape: {body[i:i + 2]!r}")
            out.append(_C_ESCAPES[body[i + 1]])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def extract_config_tables_string(file_text: str) -> str:
    match = re.search(
        r"const char \* gIOKernelConfigTables =\s*(.*?\"\)\"\s*;)", file_text, re.S
    )
    if not match:
        raise AssertionError("gIOKernelConfigTables assignment not found")
    literals = re.findall(r'"((?:\\.|[^"\\])*)"', match.group(1), re.S)
    if not literals:
        raise AssertionError("no C string literals in config tables expression")
    return "".join(decode_c_string(lit) for lit in literals)


def validate_personalities(entries: list, widths: list[int],
                           cpp_source: str) -> None:
    """Full personality/source contract; raises AssertionError with FAIL."""
    def fail(msg: str) -> None:
        raise AssertionError(f"FAIL: {msg}")

    if len(entries) != 3:
        fail(f"expected exactly 3 personalities, got {len(entries)}")
    by_class: dict[str, dict] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            fail(f"personality is not a dict: {entry!r}")
        for key in ("IOClass", "IOProviderClass"):
            if key not in entry:
                fail(f"personality missing {key}: {entry!r}")
        if entry["IOClass"] in by_class:
            fail(f"duplicate IOClass {entry['IOClass']}")
        by_class[entry["IOClass"]] = entry

    panic = by_class.get("IOPanicPlatform")
    if panic is None:
        fail("IOPanicPlatform fallback personality missing")
    if panic["IOProviderClass"] != "IOPlatformExpertDevice":
        fail("IOPanicPlatform provider class changed")
    if panic["IOProbeScore"] != 0 or type(panic["IOProbeScore"]) is not int:
        fail("IOPanicPlatform probe score changed from int 0")
    proxy = by_class.get("IOExclaveProxy")
    if proxy is None:
        fail("IOExclaveProxy personality missing")
    if proxy["IOProviderClass"] != "IOService":
        fail("IOExclaveProxy provider class changed")
    if proxy["IOExclaveProxy"] != 1 or type(proxy["IOExclaveProxy"]) is not int:
        fail("IOExclaveProxy marker changed from int 1")

    raphael = by_class.get(CLASS_NAME)
    if raphael is None:
        fail(f"{CLASS_NAME} personality missing")
    if raphael["IOProviderClass"] != "IOPlatformExpertDevice":
        fail(f"{CLASS_NAME} must match IOPlatformExpertDevice")
    score = raphael["IOProbeScore"]
    if type(score) is not int or score <= 0:
        fail(f"{CLASS_NAME} IOProbeScore must be int > 0, got {score!r}")
    if not all(w == 32 for w in widths):
        fail(f"integer widths not all 32: {widths}")

    # Class-name contract between config tables and the C++ source.
    if f"class {CLASS_NAME} : public IOPlatformExpert" not in cpp_source:
        fail(f"class {CLASS_NAME} declaration drift")
    if f"OSDeclareDefaultStructors({CLASS_NAME})" not in cpp_source:
        fail("OSDeclareDefaultStructors identifier drift")
    needed = f"OSDefineMetaClassAndStructors({CLASS_NAME}, IOPlatformExpert)"
    if needed not in cpp_source:
        fail("OSDefineMetaClassAndStructors identifier drift")
    anchor = "raphael_platform_expert_metaclass_anchor"
    if 'extern "C" __attribute__((used))' not in cpp_source:
        fail("anchor function lacks extern C used attribute")
    if anchor not in cpp_source:
        fail("metaclass anchor function missing")
    if f"return {CLASS_NAME}::metaClass;" not in cpp_source:
        fail("anchor does not return the class metaclass")
    if "if (!super::start(provider))" not in cpp_source:
        fail("start does not honour super::start failure")
    if "registerService();" not in cpp_source:
        fail("start does not call registerService")
    if "__startup_func" in cpp_source or "__startup_const" in cpp_source:
        fail("startup-section marker present")


MOCK_HEADER = """#ifndef MOCK_IOKIT_IOPLATFORMEXPERT_H
#define MOCK_IOKIT_IOPLATFORMEXPERT_H

#include <cstddef>

extern int g_mock_super_start_calls;
extern int g_mock_register_calls;
extern bool g_mock_super_start_result;

class OSMetaClass {
public:
    const char *className;
    OSMetaClass(const char *name) : className(name) {}
    virtual ~OSMetaClass() {}
};

#define APPLE_KEXT_OVERRIDE override

class IOService {
public:
    virtual ~IOService() {}
    virtual bool start(IOService *provider) { (void)provider; return true; }
    virtual void registerService() { ++g_mock_register_calls; }
    virtual bool setProperty(const char *key, bool value)
        { (void)key; (void)value; return true; }
    virtual const char *getName() const { return "IOPlatformExpertDevice"; }
};

class IOPlatformExpert : public IOService {
public:
    bool start(IOService *provider) override
    {
        (void)provider;
        ++g_mock_super_start_calls;
        return g_mock_super_start_result;
    }
};

#define OSDeclareDefaultStructors(name)                                    \\
public:                                                                    \\
    static const OSMetaClass *const metaClass;                             \\
    static class MetaClass : public OSMetaClass {                          \\
    public:                                                                \\
        MetaClass();                                                       \\
    } gMetaClass;                                                          \\
    virtual const OSMetaClass *getMetaClass() const;                       \\
    name();                                                                \\
    virtual ~name();                                                       \\
private:

#define OSDefineMetaClassAndStructors(name, supername)                     \\
    const OSMetaClass *const name::metaClass = &name::gMetaClass;          \\
    name::MetaClass name::gMetaClass;                               \\
    name::MetaClass::MetaClass() : OSMetaClass(#name) {}                   \\
    const OSMetaClass *name::getMetaClass() const { return &gMetaClass; }  \\
    name::name() : supername() {}                                          \\
    name::~name() {}

#endif
"""

HARNESS_MAIN_BODY = """#include <cstdio>
#include <cstring>

int g_mock_super_start_calls = 0;
int g_mock_register_calls = 0;
bool g_mock_super_start_result = true;

extern "C" const OSMetaClass *raphael_platform_expert_metaclass_anchor(void);

static int check(bool ok, const char *msg)
{
    if (!ok) {
        std::printf("FAIL: %s\\n", msg);
        return 1;
    }
    return 0;
}

int main()
{
    int failures = 0;
    const OSMetaClass *mc = raphael_platform_expert_metaclass_anchor();
    failures += check(mc != NULL, "anchor returned NULL metaclass");
    if (mc != NULL) {
        failures += check(
            std::strcmp(mc->className, "RaphaelPlatformExpert") == 0,
            "anchor metaclass has wrong class name");
    }
    failures += check(
        std::strcmp(RaphaelPlatformExpert::metaClass->className,
                    "RaphaelPlatformExpert") == 0,
        "static metaClass has wrong class name");
    failures += check(
        std::strcmp(RaphaelPlatformExpert::gMetaClass.className,
                    "RaphaelPlatformExpert") == 0,
        "gMetaClass class name mismatch");

    IOService provider;
    {
        g_mock_super_start_calls = 0;
        g_mock_register_calls = 0;
        g_mock_super_start_result = true;
        RaphaelPlatformExpert obj;
        failures += check(obj.start(NULL) == false,
                          "start(NULL) must return false");
        failures += check(g_mock_super_start_calls == 0,
                          "super::start called with NULL provider");
        failures += check(g_mock_register_calls == 0,
                          "registerService called with NULL provider");
    }
    {
        g_mock_super_start_calls = 0;
        g_mock_register_calls = 0;
        g_mock_super_start_result = true;
        RaphaelPlatformExpert obj;
        bool ok = obj.start(&provider);
        failures += check(ok, "start returned false on super success");
        failures += check(g_mock_super_start_calls == 1,
                          "super::start not called exactly once");
        failures += check(g_mock_register_calls == 1,
                          "registerService not called exactly once");
    }
    {
        g_mock_super_start_calls = 0;
        g_mock_register_calls = 0;
        g_mock_super_start_result = false;
        RaphaelPlatformExpert obj;
        failures += check(obj.start(&provider) == false,
                          "start returned true on super failure");
        failures += check(g_mock_super_start_calls == 1,
                          "super::start not called on failure path");
        failures += check(g_mock_register_calls == 0,
                          "registerService called on super failure");
    }
    if (failures == 0) {
        std::printf("harness OK\\n");
        return 0;
    }
    return 1;
}
"""


def compile_and_run_harness(testcase: unittest.TestCase,
                            cpp_source: str) -> subprocess.CompletedProcess:
    """Compile delivered source + harness with -Werror, run the binary."""
    clangpp = shutil.which("clang++")
    testcase.assertIsNotNone(clangpp, "clang++ not available on host")
    match = re.search(
        r"^class RaphaelPlatformExpert : public IOPlatformExpert \{.*?\};$",
        cpp_source, re.S | re.M,
    )
    testcase.assertIsNotNone(match, "class declaration block not found")
    class_decl = match.group(0)
    with tempfile.TemporaryDirectory(prefix="tm177-harness-") as tmp:
        inc = pathlib.Path(tmp) / "include" / "IOKit"
        inc.mkdir(parents=True)
        (inc / "IOPlatformExpert.h").write_text(MOCK_HEADER)
        (pathlib.Path(tmp) / "RaphaelPlatformExpert.cpp").write_text(cpp_source)
        harness = pathlib.Path(tmp) / "harness.cpp"
        harness.write_text(
            "#include <IOKit/IOPlatformExpert.h>\n\n"
            + class_decl + "\n\n" + HARNESS_MAIN_BODY
        )
        binary = pathlib.Path(tmp) / "harness"
        compile_rc = subprocess.run(
            [clangpp, "-std=gnu++17", "-fno-exceptions", "-fno-rtti",
             "-Wall", "-Wextra", "-Werror",
             "-I", str(inc.parent),
             str(harness), str(pathlib.Path(tmp) / "RaphaelPlatformExpert.cpp"),
             "-o", str(binary)],
            capture_output=True, text=True,
        )
        testcase.assertEqual(
            compile_rc.returncode, 0,
            f"harness compilation failed:\n{compile_rc.stderr}")
        return subprocess.run([str(binary)], capture_output=True, text=True)


class PlatformExpertPatchTest(unittest.TestCase):
    """Contract tests over the real exported core/0013 patch bytes."""

    def setUp(self) -> None:
        self.patch_text = read_patch_text()
        self.sections = split_patch_sections(self.patch_text)
        self.cpp_source = extract_new_file_source(self.sections[CPP_REL])
        tables_text = apply_unified_hunks(PINNED_TABLES, self.sections[TABLES_REL])
        self.tables_text = tables_text
        self.config_string = extract_config_tables_string(tables_text)
        self.entries, self.widths = parse_openstep(self.config_string)

    def test_patch_and_series_shape(self) -> None:
        self.assertIn(PATCH_REL,
                      [l.strip() for l in SERIES_PATH.read_text().splitlines()
                       if l.strip() and not l.startswith("#")])
        license_text = PATCH_PATH.with_name(
            PATCH_PATH.name + ".license").read_text()
        self.assertIn("SPDX-License-Identifier: APSL-2.0", license_text)
        subject = re.search(r"^Subject: \[PATCH\] (.*)$", self.patch_text, re.M)
        self.assertIsNotNone(subject)
        self.assertEqual(subject.group(1),
                         "core: builtin platform expert personality")
        self.assertNotIn("/home/", self.patch_text)
        self.assertNotIn("/Users/", self.patch_text)

    def test_patch_sections_are_exactly_three_target_files(self) -> None:
        self.assertEqual(set(self.sections), {CPP_REL, CONF_REL, TABLES_REL})

    def test_conf_files_adds_single_iokitcpp_line(self) -> None:
        section = self.sections[CONF_REL]
        plus = [l for l in section if l.startswith("+") and not l.startswith("+++")]
        minus = [l for l in section if l.startswith("-") and not l.startswith("---")]
        self.assertEqual(minus, [])
        self.assertEqual(len(plus), 1)
        self.assertIn("iokit/Kernel/RaphaelPlatformExpert.cpp", plus[0])
        self.assertIn("optional iokitcpp", plus[0])

    def test_tables_patch_applies_cleanly_onto_pinned_template(self) -> None:
        section = self.sections[TABLES_REL]
        minus = [l for l in section if l.startswith("-") and not l.startswith("---")]
        self.assertEqual(minus, [])
        plus = [l for l in section if l.startswith("+") and not l.startswith("+++")]
        self.assertEqual(len(plus), 5)
        self.assertTrue(any("RaphaelPlatformExpert" in l for l in plus))
        self.assertTrue(any("IOPlatformExpertDevice" in l for l in plus))
        self.assertTrue(any("100:32" in l for l in plus))
        # The applied result keeps the pinned skeleton and both old dicts.
        self.assertIn("'IOClass'         = IOPanicPlatform;", self.tables_text)
        self.assertIn("'IOClass'         = IOExclaveProxy;", self.tables_text)
        self.assertIn("'IOExclaveProxy'  = 1:32;", self.tables_text)
        self.assertIn("'IOProbeScore'    = 0:32;", self.tables_text)

    def test_config_string_parses_with_three_personalities(self) -> None:
        validate_personalities(self.entries, self.widths, self.cpp_source)
        raphael = [e for e in self.entries
                   if e.get("IOClass") == CLASS_NAME][0]
        self.assertEqual(raphael["IOProviderClass"], "IOPlatformExpertDevice")
        self.assertEqual(raphael["IOProbeScore"], 100)
        self.assertIs(type(raphael["IOProbeScore"]), int)

    def test_cpp_source_contract(self) -> None:
        self.assertIn(f"class {CLASS_NAME} : public IOPlatformExpert",
                      self.cpp_source)
        self.assertIn("if (provider == NULL)", self.cpp_source)
        self.assertNotIn("__startup_func", self.cpp_source)
        self.assertNotIn("__startup_const", self.cpp_source)
        self.assertNotIn("/home/", self.cpp_source)
        self.assertNotIn("/Users/", self.cpp_source)

    def test_openstep_parser_rejects_bad_syntax(self) -> None:
        base = ("(   {     'IOClass' = IOPanicPlatform;"
                "     'IOProbeScore' = 0:32;   },   {"
                "     'IOClass' = IOExclaveProxy;   })")
        bad_inputs = {
            "trailing garbage": base + " junk",
            "double comma": base.replace("},   {", "},   ,   {", 1),
            "missing semicolon": base.replace("= IOPanicPlatform;",
                                              "= IOPanicPlatform", 1),
            "missing comma": base.replace("},   {", "}   {", 1),
            "unclosed bracket": base[:-1],
        }
        for name, bad in bad_inputs.items():
            with self.assertRaises(OpenStepParseError, msg=name):
                parse_openstep(bad)


class PlatformExpertHarnessTest(unittest.TestCase):
    """Compile the delivered .cpp against mock IOKit and assert start()."""

    def test_harness_start_behaviour(self) -> None:
        cpp_source = extract_new_file_source(
            split_patch_sections(read_patch_text())[CPP_REL])
        run = compile_and_run_harness(self, cpp_source)
        self.assertEqual(run.returncode, 0,
                         f"harness run failed:\n{run.stdout}\n{run.stderr}")
        self.assertIn("harness OK", run.stdout)


class MatchPriorityModelTest(unittest.TestCase):
    """Model probe-score matching with the retained panic fallback."""

    PERSONALITIES = [
        {"IOClass": "IOPanicPlatform",
         "IOProviderClass": "IOPlatformExpertDevice",
         "IOProbeScore": 0},
        {"IOClass": CLASS_NAME,
         "IOProviderClass": "IOPlatformExpertDevice",
         "IOProbeScore": 100},
        {"IOClass": "IOExclaveProxy",
         "IOProviderClass": "IOService",
         "IOProbeScore": 0},
    ]

    class PanicSimulated(Exception):
        pass

    @staticmethod
    def _matching_order(entries: list) -> list:
        return sorted(
            (e for e in entries
             if e["IOProviderClass"] == "IOPlatformExpertDevice"),
            key=lambda e: e["IOProbeScore"],
            reverse=True,
        )

    def _run_matching(self, entries: list, raphael_starts: bool = True) -> dict:
        started: dict[str, bool] = {}
        for candidate in self._matching_order(entries):
            if candidate["IOClass"] == CLASS_NAME:
                started[candidate["IOClass"]] = raphael_starts
                if raphael_starts:
                    break
                continue
            if candidate["IOClass"] == "IOPanicPlatform":
                started[candidate["IOClass"]] = True
                raise self.PanicSimulated(
                    "Unable to find driver for this platform")
        return started

    def test_higher_score_starts_and_fallback_stays_silent(self) -> None:
        started = self._run_matching(self.PERSONALITIES)
        self.assertTrue(started.get(CLASS_NAME))
        self.assertNotIn("IOPanicPlatform", started)

    def test_fallback_panics_when_raphael_absent(self) -> None:
        baseline = [e for e in self.PERSONALITIES
                    if e["IOClass"] != CLASS_NAME]
        with self.assertRaises(self.PanicSimulated):
            self._run_matching(baseline)

    def test_fallback_panics_when_raphael_start_fails(self) -> None:
        with self.assertRaises(self.PanicSimulated):
            self._run_matching(self.PERSONALITIES, raphael_starts=False)


class MutationNegativeTest(unittest.TestCase):
    """Four anchor-exact mutations that must fail loudly (not by syntax)."""

    def setUp(self) -> None:
        self.patch_text = read_patch_text()
        self.sections = split_patch_sections(self.patch_text)
        self.cpp_source = extract_new_file_source(self.sections[CPP_REL])
        self.config_string = extract_config_tables_string(
            apply_unified_hunks(PINNED_TABLES, self.sections[TABLES_REL]))

    def _assert_contract_fails(self, entries: list, widths: list[int],
                               cpp_source: str) -> None:
        with self.assertRaises(AssertionError) as ctx:
            validate_personalities(entries, widths, cpp_source)
        self.assertIn("FAIL", str(ctx.exception))

    def test_mutation_io_class_replaced_by_panic_platform(self) -> None:
        anchor = "'IOClass'         = RaphaelPlatformExpert;"
        self.assertEqual(self.config_string.count(anchor), 1)
        mutated = self.config_string.replace(
            anchor, "'IOClass'         = IOPanicPlatform;")
        entries, widths = parse_openstep(mutated)
        self._assert_contract_fails(entries, widths, self.cpp_source)

    def test_mutation_probe_score_zeroed(self) -> None:
        anchor = "'IOProbeScore'    = 100:32;"
        self.assertEqual(self.config_string.count(anchor), 1)
        mutated = self.config_string.replace(anchor, "'IOProbeScore'    = 0:32;")
        entries, widths = parse_openstep(mutated)
        self._assert_contract_fails(entries, widths, self.cpp_source)

    def test_mutation_personality_dict_removed(self) -> None:
        anchor = ("   {     'IOClass'         = RaphaelPlatformExpert;"
                  "     'IOProviderClass' = IOPlatformExpertDevice;"
                  "     'IOProbeScore'    = 100:32;   },")
        self.assertEqual(self.config_string.count(anchor), 1)
        mutated = self.config_string.replace(anchor, "")
        entries, widths = parse_openstep(mutated)
        self.assertEqual(len(entries), 2)
        self._assert_contract_fails(entries, widths, self.cpp_source)

    def test_mutation_register_service_removed_compiles_and_fails(self) -> None:
        anchor = "\tregisterService();\n"
        self.assertEqual(self.cpp_source.count(anchor), 1)
        mutated = self.cpp_source.replace(anchor, "")
        run = compile_and_run_harness(self, mutated)
        self.assertNotEqual(run.returncode, 0,
                            "mutated harness must exit non-zero")
        self.assertIn("FAIL", run.stdout)


if __name__ == "__main__":
    unittest.main()
