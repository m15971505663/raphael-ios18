"""Host-only semantic validation for the iOS 18.7.8 GPU SPI contract.

This test intentionally reads only repository text files (the contract JSON and
the forensic report); it does not read artifacts/, any private IPSW/rootfs image,
or invoke any Apple binary.
"""
from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = REPO_ROOT / "tests" / "gpu_ios18_spi_contract.json"
REPORT_PATH = REPO_ROOT / "docs" / "gpu-metal-ios18-spi-forensics.md"

EXPECTED_MTL4_NAMES = (
    "MTL4CommandQueue",
    "MTL4CommandBuffer",
    "MTL4Compiler",
    "MTL4CommandAllocator",
    "MTL4RenderCommandEncoder",
    "MTL4ComputeCommandEncoder",
    "MTL4ArgumentTable",
    "MTLTensor",
)
EXPECTED_ENTRY_NAMES = (
    "_MTLCompilerCreate",
    "_MTLCompilerDelete",
    "_MTLCompilerBuildRequest",
    "_MTLCompilerBuildRequestWithOptions",
    "_MTLCompilerBuildRequestWithSerializedBitcode",
    "_MTLCompilerReleaseReply",
)
ALLOWED_STATUSES = {"confirmed-static", "open-item"}

# Explicit whitelist of long hashes allowed in the forensic report:
# 40-hex TurnipMetal pin, 64-hex Apple cache hashes/Info-plist hashes that are
# quoted in the report, and TurnipMetal plugin.cpp sha256.
ALLOWED_LONG_HEX = {
    "c84ebbe5011923757825a0e3c980fcba08983913",
    "f1077bf5cacd4a5f4c0df055f57853bf1d4e6314c23a49a06cc45aa71f180dd7",
    "108e00fc1482089ab6d4a5b68492cdb062253983df2c328059a348fbdc793cf7",
    "1803229b1f16fb28b94f57ea593afb7b73a1744aa9dfb0fb713641b7eb254f60",
    "380222f3cab1ed501f7189effcf7f399abd48be35707dd709ccb87fb72cd5012",
    "fd1b355b2ad2500a9ad6a4b58dab68b336069df787b9b9b13b437ada389796c0",
    "8d55c3620f55c3c40f5e702e701bff2c87e77dd4ec5bbb7894a42ff046ba2692",
    "a1f3528db9e020cf7b8dfd027c676b0b045eda8e76d0693f9272876527fb3ef5",
    "b215c573803704a5e54bb93e8b211371820bc5633eaa41507e92fd364b097459",
    "36578b9c1671c35b8e1c70162b5cdaec187c90435b4cda15c585e44148cd99b7",
    "1bfaed875b3ecbb37d9b909f221533034b71c613223e7f795eefcc4d1589a607",
    "c8bbb51f6d9d14e1968c56b39ce2c65a4e3ddb05f3dd8a432e98bee52e2a21de",
    "d2cc8fcb7b6ca06cfd1f1af11cdab588b574846d4b07fd8675355f70289926c5",
    "2e38eb102616744aadccb4808890f0ee7adaa31c63e783f358e0a951f70111f2",
}
REQUIRED_REPORT_MARKERS = (
    "问题①",
    "问题②",
    "问题③",
    "MTLCompilerReleaseReply",
    "open items",
    "未测",
)


class ContractError(AssertionError):
    """Raised when the contract or report fails a semantic rule."""


def _require(cond, msg):
    if not cond:
        raise ContractError(msg)


def _expect_int(v, name):
    _require(isinstance(v, int) and not isinstance(v, bool), f"{name} must be an integer, got {type(v).__name__}")
    return v


def _expect_nonempty_str(v, name):
    _require(isinstance(v, str) and bool(v.strip()), f"{name} must be a non-empty string")
    return v


def _build_mapping_index(contract):
    maps = {}
    raw = contract.get("mappings")
    _require(isinstance(raw, list) and raw, "mappings must be a non-empty list")
    for i, m in enumerate(raw):
        _require(isinstance(m, dict), f"mappings[{i}] must be an object")
        f = _expect_nonempty_str(m.get("file"), f"mappings[{i}].file")
        addr = _expect_int(m.get("address"), f"mappings[{i}].address")
        size = _expect_int(m.get("size"), f"mappings[{i}].size")
        foff = _expect_int(m.get("fileOffset"), f"mappings[{i}].fileOffset")
        _require(size > 0 and addr >= 0 and foff >= 0, f"mappings[{i}] has invalid address/size/fileOffset")
        maps.setdefault(f, []).append((addr, addr + size, foff, i))
    for f, lst in maps.items():
        lst.sort()
        for a, b in zip(lst, lst[1:]):
            _require(a[1] <= b[0], f"overlapping mappings in {f}: {a} vs {b}")
    return maps


def _find_mapping(maps, file_name, va):
    for start, end, foff, idx in maps.get(file_name, []):
        if start <= va < end:
            return start, end, foff, idx
    return None


def _validate_cache_va(contract, maps, file_name, va, file_offset, label):
    _expect_int(va, f"{label}.va")
    _expect_int(file_offset, f"{label}.file_offset")
    hit = _find_mapping(maps, file_name, va)
    _require(hit is not None, f"{label}: VA {va} not in any declared mapping of {file_name}")
    start, end, foff, _ = hit
    expected = foff + (va - start)
    _require(file_offset == expected, f"{label}: file_offset {file_offset} != {expected} for VA {va} in {file_name}")


def _validate_standalone_va(contract, file_name, va, file_offset, label):
    bins = contract.get("standalone_binaries") or {}
    _require(file_name in bins, f"{label}: unknown standalone binary {file_name}")
    b = bins[file_name]
    text_va = _expect_int(b.get("text_va"), f"{file_name}.text_va")
    text_size = _expect_int(b.get("text_size"), f"{file_name}.text_size")
    text_off = _expect_int(b.get("text_file_offset"), f"{file_name}.text_file_offset")
    va = _expect_int(va, f"{label}.va")
    file_offset = _expect_int(file_offset, f"{label}.file_offset")
    _require(text_va <= va < text_va + text_size, f"{label}: VA {va} outside standalone text range")
    expected = text_off + (va - text_va)
    _require(file_offset == expected, f"{label}: file_offset {file_offset} != {expected}")
    _require(0 <= file_offset < _expect_int(b.get("size"), f"{file_name}.size"), f"{label}: file_offset outside file")


def validate_contract(contract, report_text=None):
    """Validate contract dict (and optionally report text); raise ContractError."""
    _require(isinstance(contract, dict), "contract root must be an object")
    _require(contract.get("schema") == "raphael-ios18-gpu-ios18-spi-contract-v1", "unexpected schema")
    _require(contract.get("task") == "T-M3-PRE-02", "unexpected task id")
    _require(contract.get("date") == "2026-12-31", "unexpected date")
    source = contract.get("source")
    _require(isinstance(source, dict), "source missing")
    _require(source.get("rootfs_image") == "artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img", "bad rootfs source path")
    _require(_expect_int(source.get("rootfs_image_size_bytes"), "rootfs_image_size_bytes") == 503224184832,
             "bad rootfs image size")
    for name, rec in (source.get("cache_file_sha256") or {}).items():
        _expect_nonempty_str(name, "cache_file_sha256 key")
        s = _expect_nonempty_str(rec.get("sha256"), f"cache_file_sha256[{name}].sha256")
        _require(re.fullmatch(r"[0-9a-f]{64}", s) is not None, f"bad sha256 for {name}")
        _require(_expect_int(rec.get("size"), f"cache_file_sha256[{name}].size") > 0, f"bad size for {name}")
    tm = source.get("turnipmetal") or {}
    _require(re.fullmatch(r"[0-9a-f]{40}", _expect_nonempty_str(tm.get("pin"), "turnipmetal.pin")) is not None,
             "bad turnipmetal pin")
    _require(_expect_nonempty_str(tm.get("path"), "turnipmetal.path") == "compiler/plugin.cpp", "bad plugin path")
    _require(_expect_int(tm.get("source_line_count"), "turnipmetal.source_line_count") >= 62, "bad plugin line count")

    maps = _build_mapping_index(contract)

    # standalones
    bins = contract.get("standalone_binaries") or {}
    _require(isinstance(bins, dict) and bins, "standalone_binaries missing")
    for name, b in bins.items():
        _require(re.fullmatch(r"[0-9a-f]{64}", _expect_nonempty_str(b.get("sha256"), f"{name}.sha256")) is not None,
                 f"bad sha256 for standalone {name}")
        for key in ("size", "vm_base", "text_va", "text_size", "text_file_offset"):
            _expect_int(b.get(key), f"{name}.{key}")
        _require(b["size"] > 0 and b["text_size"] > 0, f"invalid standalone sizes for {name}")

    # dylibs: legal, mapped, non-overlapping declared ranges
    dylibs = contract.get("dylibs")
    _require(isinstance(dylibs, dict) and dylibs, "dylibs missing")
    ranges = []
    for key, d in dylibs.items():
        _require(isinstance(d, dict), f"dylib {key} must be object")
        _expect_nonempty_str(d.get("path"), f"dylibs[{key}].path")
        base = _expect_int(d.get("base_va"), f"dylibs[{key}].base_va")
        size = _expect_int(d.get("size"), f"dylibs[{key}].size")
        _require(size > 0, f"dylibs[{key}] size must be positive")
        f = _expect_nonempty_str(d.get("subcache_file"), f"dylibs[{key}].subcache_file")
        hfo = _expect_int(d.get("header_file_offset"), f"dylibs[{key}].header_file_offset")
        _require(_find_mapping(maps, f, base) is not None, f"dylib {key} base {base} not mapped in {f}")
        _validate_cache_va(contract, maps, f, base, hfo, f"dylib {key} header")
        ranges.append((base, base + size, key))
    ranges.sort()
    for a, b in zip(ranges, ranges[1:]):
        _require(a[1] <= b[0], f"overlapping declared dylib ranges: {a[2]} {hex(a[0])}-{hex(a[1])} vs {b[2]} {hex(b[0])}-{hex(b[1])}")

    def validate_dangling_va(va, label):
        va = _expect_int(va, label)
        hit_any = False
        for key, d in dylibs.items():
            if d["base_va"] <= va < d["base_va"] + d["size"]:
                _require(_find_mapping(maps, d["subcache_file"], va) is not None,
                         f"{label}: VA {va} inside dylib {key} not mapped")
                hit_any = True
        _require(hit_any, f"{label}: VA {va} outside all declared dylibs")

    def validate_mapped_va(va, label):
        va = _expect_int(va, label)
        hit_any = False
        for fname in maps:
            if _find_mapping(maps, fname, va) is not None:
                hit_any = True
        _require(hit_any, f"{label}: VA {va} outside all declared mappings")

    # functions: inside declared dylib and mapping; file_offset arithmetic
    functions = contract.get("functions")
    _require(isinstance(functions, dict) and functions, "functions missing")
    for fid, fn in functions.items():
        _require(isinstance(fn, dict), f"functions[{fid}] must be object")
        dkey = _expect_nonempty_str(fn.get("dylib"), f"functions[{fid}].dylib")
        _require(dkey in dylibs, f"functions[{fid}]: unknown dylib {dkey}")
        va = _expect_int(fn.get("va"), f"functions[{fid}].va")
        size = _expect_int(fn.get("size"), f"functions[{fid}].size")
        _require(size > 0, f"functions[{fid}] size must be positive")
        d = dylibs[dkey]
        _require(d["base_va"] <= va < d["base_va"] + d["size"],
                 f"functions[{fid}]: VA {va} outside dylib {dkey} range")
        file_name = _expect_nonempty_str(fn.get("file"), f"functions[{fid}].file")
        _require(file_name == d["subcache_file"], f"functions[{fid}]: file mismatch")
        _validate_cache_va(contract, maps, file_name, va, fn.get("file_offset"), f"functions[{fid}]")

    # references: mapping + file_offset arithmetic
    refs = contract.get("references")
    _require(isinstance(refs, dict) and refs, "references missing")
    for rid, r in refs.items():
        _require(isinstance(r, dict), f"references[{rid}] must be object")
        _expect_nonempty_str(r.get("kind"), f"references[{rid}].kind")
        file_name = _expect_nonempty_str(r.get("file"), f"references[{rid}].file")
        va = _expect_int(r.get("va"), f"references[{rid}].va")
        fo = _expect_int(r.get("file_offset"), f"references[{rid}].file_offset")
        if file_name in bins:
            _validate_standalone_va(contract, file_name, va, fo, f"references[{rid}]")
        else:
            _validate_cache_va(contract, maps, file_name, va, fo, f"references[{rid}]")

    def validate_conclusion_list(conclusions, label, require_text=False):
        _require(isinstance(conclusions, list) and conclusions, f"{label} must be a non-empty list")
        for i, c in enumerate(conclusions):
            _require(isinstance(c, dict), f"{label}[{i}] must be object")
            _expect_nonempty_str(c.get("id"), f"{label}[{i}].id")
            st = c.get("status")
            _require(st in ALLOWED_STATUSES, f"{label}[{i}] invalid status {st!r}")
            if require_text:
                _expect_nonempty_str(c.get("text"), f"{label}[{i}].text")
            if st == "confirmed-static":
                ev = c.get("evidence")
                _require(isinstance(ev, list) and len(ev) > 0, f"{label}[{i}] confirmed-static missing evidence")
                for e in ev:
                    if isinstance(e, str):
                        _require(e in refs, f"{label}[{i}] unknown evidence ref {e}")
                    else:
                        _require(isinstance(e, dict) and e, f"{label}[{i}] invalid evidence")
            else:
                _expect_nonempty_str(c.get("unlock"), f"{label}[{i}] open-item missing unlock")
                if c.get("evidence") is not None:
                    _require(isinstance(c["evidence"], list), f"{label}[{i}] evidence must be list")

    # Problem 1
    p1 = contract.get("problem1")
    _require(isinstance(p1, dict), "problem1 missing")
    _require(p1.get("status") in ALLOWED_STATUSES, "problem1.status invalid")
    g = p1.get("getMetalPluginClassForService") or {}
    _require(g.get("function") in functions, "problem1 getMetalPluginClassForService.function unknown")
    _require(isinstance(g.get("callers"), list) and g["callers"], "problem1 callers missing")
    for c in g["callers"]:
        _require(c.get("kind") in ("bl", "b"), "problem1 caller kind invalid")
        validate_dangling_va(c.get("va"), "problem1 caller va")
    _require(g.get("reads_properties") == ["MetalPluginName", "MetalPluginClassName"], "problem1 reads_properties mismatch")
    _require(g.get("uses_principal_class_fallback") is True, "problem1 principalClass fallback flag must be true")
    _require(g.get("bundle_dir") == "/System/Library/Extensions", "problem1 bundle_dir mismatch")
    _require(g.get("bundle_suffix") == ".bundle", "problem1 bundle_suffix mismatch")
    _require(g.get("checks_subclass_of") == "_MTLDevice", "problem1 subclass check mismatch")
    validate_mapped_va(g.get("checks_subclass_class_va"), "problem1 subclass class VA")
    _require(p1.get("io_kit_service") == "IOAcceleratorES", "problem1 IOAcceleratorES missing")
    _require(isinstance(p1.get("loader_sequence"), list) and len(p1["loader_sequence"]) >= 4, "problem1 loader_sequence incomplete")
    for step in p1["loader_sequence"]:
        _require(_expect_int(step.get("order"), "loader_sequence.order") >= 1, "bad step order")
        _expect_nonempty_str(step.get("action"), "loader_sequence.action")
        for e in step.get("evidence") or []:
            _require(e in refs, f"loader_sequence unknown evidence {e}")
    so = p1.get("selector_ownership") or {}
    for sel in ("initWithAcceleratorPort:", "initWithAcceleratorPort:options:", "initWithAcceleratorPort:deviceClass:"):
        rec = so.get(sel)
        _require(isinstance(rec, dict), f"selector_ownership missing {sel}")
        owners = rec.get("implemented_by")
        _require(isinstance(owners, list) and owners, f"selector_ownership {sel} owners empty")
        impl = rec.get("implementations")
        _require(isinstance(impl, dict) and set(impl) == set(owners), f"selector_ownership {sel} implementations mismatch")
        for owner, va in impl.items():
            validate_dangling_va(va, f"selector_ownership {sel} {owner}")
    opts = so["initWithAcceleratorPort:options:"]
    _require(opts.get("implemented_by") == ["IOGPUMetalDevice"], "options: owner should be IOGPUMetalDevice")
    _require(opts.get("tail_branch_from") and opts["tail_branch_from"][0].get("options_reg_x3") == 0,
             "options: tail-branch evidence missing x3=0")
    validate_dangling_va(opts["tail_branch_from"][0].get("branch_va"), "options tail branch VA")
    _require(so.get("plugin_device_init_selector") == "initWithAcceleratorPort:", "plugin init selector must be initWithAcceleratorPort:")
    validate_dangling_va(so.get("plugin_device_init_call_va"), "plugin init call VA")
    ch = p1.get("class_hierarchy")
    _require(isinstance(ch, dict) and "_MTLDevice" in ch and "IOGPUMetalDevice" in ch, "class_hierarchy incomplete")
    _require(ch["_MTLDevice"].get("superclass") == "NSObject", "_MTLDevice superclass mismatch")
    _require(ch["MTLIOAccelDevice"].get("superclass") == "_MTLDevice", "MTLIOAccelDevice superclass mismatch")
    _require(ch["IOGPUMetalDevice"].get("superclass") == "_MTLDevice", "IOGPUMetalDevice superclass mismatch")
    for name, rec in ch.items():
        validate_mapped_va(rec.get("class_va"), f"class {name} VA")
    cands = p1.get("base_class_candidates")
    _require(isinstance(cands, list) and cands, "problem1 base_class_candidates empty")
    _require(p1.get("recommended_base_class") in cands, "recommended_base_class not in candidates")
    info = p1.get("info_plist") or {}
    _require(info.get("ns_principal_class_referenced_by_metal_loader") is False, "NSPrincipalClass direct-reference conclusion mismatch")
    _require(info.get("ns_principal_class_indirect_via_ns_bundle") is True, "NSPrincipalClass indirect fallback conclusion missing")
    ent = p1.get("entitlements") or {}
    _require(ent.get("status") in ALLOWED_STATUSES, "entitlements status invalid")
    _expect_nonempty_str(ent.get("unlock"), "entitlements unlock missing")
    cp = p1.get("compiler_plugin_path_constraints") or {}
    _require(cp.get("validPathPrefixes") == ["/System/Library/Extensions/", "/System/Library/PrivateFrameworks/"], "prefixes mismatch")
    _require(cp.get("validPluginSuffixes") == [".framework", ".bundle"], "suffixes mismatch")
    validate_conclusion_list(p1.get("conclusions"), "problem1.conclusions", require_text=True)
    _require(isinstance(p1.get("open_items"), list) and p1["open_items"], "problem1.open_items empty")

    # Problem 2
    p2 = contract.get("problem2")
    _require(isinstance(p2, dict), "problem2 missing")
    _require(p2.get("status") in ALLOWED_STATUSES, "problem2.status invalid")
    counts = p2.get("public_metal4_names")
    _require(isinstance(counts, dict), "problem2.public_metal4_names missing")
    for name in EXPECTED_MTL4_NAMES:
        _require(name in counts, f"problem2 missing MTL4 name {name}")
        _require(_expect_int(counts[name], f"problem2 count {name}") == 0, f"problem2 MTL4 {name} count must be 0")
    _require(set(counts) == set(EXPECTED_MTL4_NAMES), "problem2 unexpected MTL4 key set")
    _require(p2.get("all_zero") is True, "problem2.all_zero must be true")
    _require(p2.get("scope_file_count") == 69 and p2.get("scope_total_bytes") == 5122335914, "problem2 scope mismatch")
    validate_conclusion_list([p2.get("conclusion")], "problem2.conclusion")

    # Problem 3
    p3 = contract.get("problem3")
    _require(isinstance(p3, dict), "problem3 missing")
    scan = p3.get("image_scan") or {}
    _require(scan.get("images_scanned") == 3860, "problem3 images_scanned mismatch")
    _require(scan.get("exports_scanned") == 2943948, "problem3 exports_scanned mismatch")
    _require(len(scan.get("dylib_paths_with_mtlcompiler") or []) == 3, "problem3 MTLCompiler dylib list count mismatch")
    versions = p3.get("mtlcompiler_versions")
    _require(isinstance(versions, dict) and {"32023", "32024"} <= set(versions), "problem3 mtlcompiler_versions must contain 32023/32024")
    export_sets = {}
    for ver, rec in versions.items():
        _require(isinstance(rec, dict), f"mtlcompiler_versions[{ver}] not object")
        _require(rec.get("dylib") in dylibs, f"mtlcompiler_versions[{ver}].dylib unknown")
        d = dylibs[rec["dylib"]]
        _require(rec.get("base_va") == d["base_va"] and rec.get("size") == d["size"],
                 f"mtlcompiler_versions[{ver}] does not match declared dylib")
        exps = rec.get("exported_symbols")
        _require(isinstance(exps, list) and exps, f"mtlcompiler_versions[{ver}].exported_symbols empty")
        names = set()
        for sym in exps:
            _require(isinstance(sym, dict), f"mtlcompiler_versions[{ver}] symbol not object")
            nm = _expect_nonempty_str(sym.get("name"), f"mtlcompiler_versions[{ver}] symbol name")
            va = sym.get("va")
            _require(d["base_va"] <= va < d["base_va"] + d["size"],
                     f"mtlcompiler_versions[{ver}] symbol {nm} VA outside dylib")
            _require(_find_mapping(maps, d["subcache_file"], va) is not None,
                     f"mtlcompiler_versions[{ver}] symbol {nm} not mapped")
            names.add(nm)
        export_sets[rec["dylib"]] = names
        pref = rec.get("mtlcompiler_prefix_exports")
        _require(isinstance(pref, list) and pref == [], f"mtlcompiler_versions[{ver}] must not claim _MTLCompiler* exports")
        for nm in pref:
            _expect_nonempty_str(nm, f"mtlcompiler_versions[{ver}] prefix export name")
            _require(nm in names, f"mtlcompiler_versions[{ver}] export {nm} not in declared export set")
    impls = p3.get("compiler_plugin_implementations")
    _require(isinstance(impls, dict) and len(impls) >= 2, "problem3 compiler_plugin_implementations missing")
    for iname, rec in impls.items():
        dk = rec.get("dylib")
        _require(dk in dylibs, f"plugin impl {iname} unknown dylib")
        d = dylibs[dk]
        exps = rec.get("exported_symbols")
        _require(isinstance(exps, list) and exps, f"plugin impl {iname} exported_symbols empty")
        names = set()
        for sym in exps:
            nm = _expect_nonempty_str(sym.get("name"), f"plugin impl {iname} symbol")
            va = sym.get("va")
            _require(d["base_va"] <= va < d["base_va"] + d["size"],
                     f"plugin impl {iname} symbol {nm} VA outside dylib")
            _require(_find_mapping(maps, d["subcache_file"], va) is not None,
                     f"plugin impl {iname} symbol {nm} not mapped")
            names.add(nm)
        export_sets[dk] = names
        pref = rec.get("mtlcompiler_prefix_exports")
        _require(isinstance(pref, list) and len(pref) > 0, f"plugin impl {iname} prefix exports empty")
        for nm in pref:
            _expect_nonempty_str(nm, f"plugin impl {iname} prefix export name")
            _require(nm in names, f"plugin impl {iname} listed export {nm} not in declared export set")
    six = p3.get("six_entry_names")
    _require(isinstance(six, list) and tuple(six) == EXPECTED_ENTRY_NAMES, "problem3 six_entry_names mismatch")
    for iname, rec in impls.items():
        _require(set(rec.get("mtlcompiler_prefix_exports") or []) == set(EXPECTED_ENTRY_NAMES),
                 f"plugin impl {iname} must list all six _MTLCompiler* exports")
    abi = p3.get("abi_entries")
    _require(isinstance(abi, dict), "problem3 abi_entries missing")
    for name in EXPECTED_ENTRY_NAMES:
        rec = abi.get(name)
        _require(isinstance(rec, dict), f"abi_entries missing {name}")
        st = rec.get("status")
        _require(st in ALLOWED_STATUSES, f"abi_entries {name} invalid status")
        _expect_nonempty_str(rec.get("turnipmetal_prototype"), f"abi_entries {name} prototype")
        ev = rec.get("evidence")
        _require(isinstance(ev, list) and ev, f"abi_entries {name} evidence empty")
        for e in ev:
            _require(e in refs, f"abi_entries {name} unknown evidence {e}")
        lines = rec.get("turnipmetal_lines")
        _require(isinstance(lines, list), f"abi_entries {name}.turnipmetal_lines must be list")
        for ln in lines:
            _require(_expect_int(ln, f"abi_entries {name} line") >= 1 and ln <= 62, f"abi_entries {name} line out of range")
        if st == "open-item":
            _expect_nonempty_str(rec.get("unlock"), f"abi_entries {name} open-item missing unlock")
    rr = p3.get("release_reply") or {}
    _require(rr.get("status") in ALLOWED_STATUSES, "release_reply status invalid")
    _require(_expect_int(rr.get("arg_count"), "release_reply.arg_count") == 1, "release_reply arg_count must be 1")
    _require(rr.get("reads_x1") is False, "release_reply.reads_x1 must be false")
    _require(rr.get("sret_x8_used") is False, "release_reply.sret_x8_used must be false")
    _require(rr.get("turnipmetal_lines") == [62], "release_reply turnipmetal_lines must be [62]")
    sites = rr.get("caller_sites")
    _require(isinstance(sites, list) and len(sites) >= 4, "release_reply caller_sites missing")
    for va in sites:
        validate_dangling_va(va, "release_reply caller site VA")
    dl = p3.get("dlopen_selection") or {}
    _require(dl.get("version_key") == "llvmVersion", "dlopen version key mismatch")
    _require(dl.get("version_constants") == {"32023": 32023, "32024": 32024}, "dlopen version constants mismatch")
    _require(dl.get("fallback_or_retry") is False, "dlopen must not use fallback/retry")
    _require(_expect_int(dl.get("dlopen_flags"), "dlopen_flags") == 5, "dlopen flags mismatch")
    _require(dl.get("status") in ALLOWED_STATUSES, "dlopen status invalid")
    for k in ("32023", "32024"):
        _require(isinstance(dl.get("paths", {}).get(k), str) and "Versions/" + k in dl["paths"][k], f"dlopen path {k} mismatch")
    for va in dl.get("comparison_vas") or []:
        _validate_standalone_va(contract, "MTLCompilerService", va, va - 0x100000000, "dlopen comparison VA")
    vp = p3.get("valid_path_validation") or {}
    _require(vp.get("validPathPrefixes") == ["/System/Library/Extensions/", "/System/Library/PrivateFrameworks/"], "problem3 prefixes mismatch")
    _require(vp.get("validPluginSuffixes") == [".framework", ".bundle"], "problem3 suffixes mismatch")
    _require(vp.get("status") in ALLOWED_STATUSES, "valid_path_validation status invalid")
    bv = p3.get("bitcode_version_and_flags") or {}
    _require(bv.get("bitcodeVersion") == {"32023": 32023, "32024": 32024}, "bitcodeVersion mapping mismatch")
    for key in ("serviceFlags", "openGLServiceFlags"):
        rec = bv.get(key) or {}
        _require(rec.get("status") in ALLOWED_STATUSES, f"{key} status invalid")
        _expect_nonempty_str(rec.get("unlock"), f"{key} unlock missing")
    cmp_rows = p3.get("turnipmetal_comparison")
    _require(isinstance(cmp_rows, list) and len(cmp_rows) == 6, "turnipmetal_comparison must have 6 entries")
    _require(tuple(r.get("entry") for r in cmp_rows) == EXPECTED_ENTRY_NAMES, "turnipmetal_comparison entry names mismatch")
    for r in cmp_rows:
        _require(r.get("status") in ALLOWED_STATUSES, f"turnipmetal_comparison {r.get('entry')} status invalid")
        _expect_nonempty_str(r.get("turnipmetal_prototype"), f"turnipmetal_comparison {r.get('entry')} prototype")
        _expect_nonempty_str(r.get("ios_slot_evidence"), f"turnipmetal_comparison {r.get('entry')} ios evidence")
    validate_conclusion_list(p3.get("conclusions"), "problem3.conclusions", require_text=True)
    _require(isinstance(p3.get("open_items"), list) and p3["open_items"], "problem3.open_items empty")

    for i, item in enumerate(contract.get("open_items") or []):
        _require(isinstance(item, dict), f"open_items[{i}] must be object")
        _expect_nonempty_str(item.get("id"), f"open_items[{i}].id")
        _expect_nonempty_str(item.get("unlock"), f"open_items[{i}].unlock")

    if report_text is not None:
        validate_report_text(report_text)
    return True


def validate_report_text(report_text):
    _require(isinstance(report_text, str) and report_text.strip(), "report is empty")
    for marker in REQUIRED_REPORT_MARKERS:
        _require(marker in report_text, f"report missing required marker {marker}")
    for forbidden in ("/home/", "/Users/"):
        _require(forbidden not in report_text, f"report contains forbidden path prefix {forbidden}")
    for m in re.finditer(r"[0-9a-fA-F]{32,}", report_text):
        token = m.group(0)
        _require(token in ALLOWED_LONG_HEX, f"report contains non-whitelisted long hex token of length {len(token)}")
    # release reply conclusion must state 1 arg / x1 not read in prose
    _require("1 个参数" in report_text or "一个参数" in report_text, "report missing ReleaseReply 1-arg conclusion prose")
    _require("x1" in report_text, "report missing x1 argument analysis")
    return True


def validate_loaded(contract, report_path=REPORT_PATH):
    report_text = Path(report_path).read_text(encoding="utf-8")
    return validate_contract(contract, report_text)


def load_and_validate_file(json_path, report_path=REPORT_PATH):
    with open(json_path, "r", encoding="utf-8") as f:
        contract = json.load(f)
    return validate_loaded(contract, report_path)


class ContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
        cls.report_path = REPORT_PATH
        cls.report_text = REPORT_PATH.read_text(encoding="utf-8")
        validate_contract(cls.contract, cls.report_text)

    def _mutate_and_validate(self, mutate, expect_substr):
        contract = copy.deepcopy(self.contract)
        mutate(contract)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "mutated.json"
            p.write_text(json.dumps(contract), encoding="utf-8")
            with self.assertRaises(ContractError) as cm:
                load_and_validate_file(p, self.report_path)
            self.assertIn(expect_substr, str(cm.exception))

    def test_contract_semantics(self):
        self.assertTrue(validate_contract(self.contract, self.report_text))

    def test_report_hash_whitelist_and_paths(self):
        self.assertTrue(validate_report_text(self.report_text))
        # report mutation: non-whitelisted 32+ hex must be rejected
        bad = self.report_text + "\nDEADBEEFDEADBEEFDEADBEEFDEADBEEF\n"
        with self.assertRaises(ContractError):
            validate_report_text(bad)
        with tempfile.TemporaryDirectory() as td:
            rp = Path(td) / "report.md"
            rp.write_text(bad, encoding="utf-8")
            with self.assertRaises(ContractError):
                validate_loaded(self.contract, rp)

    def test_mutation_function_va_outside_dylib(self):
        def m(c):
            fn = c["functions"]["getMetalPluginClassForService"]
            d = c["dylibs"][fn["dylib"]]
            fn["va"] = d["base_va"] + d["size"] + 0x10
            fn["file_offset"] += 0x100
        self._mutate_and_validate(m, "outside dylib")

    def test_mutation_reference_file_offset_arithmetic(self):
        def m(c):
            c["references"]["getMetalPluginClassForService_entry"]["file_offset"] += 1
        self._mutate_and_validate(m, "file_offset")

    def test_mutation_confirmed_static_empty_evidence(self):
        def m(c):
            c["problem1"]["conclusions"][0]["evidence"] = []
        self._mutate_and_validate(m, "confirmed-static missing evidence")

    def test_mutation_mtl4_count_nonzero(self):
        def m(c):
            c["problem2"]["public_metal4_names"]["MTL4Compiler"] = 1
        self._mutate_and_validate(m, "count must be 0")

    def test_mutation_open_item_empty_unlock(self):
        def m(c):
            # first open-item conclusion in problem1
            for cc in c["problem1"]["conclusions"]:
                if cc["status"] == "open-item":
                    cc["unlock"] = ""
                    return
            raise AssertionError("no open item")
        self._mutate_and_validate(m, "open-item missing unlock")

    def test_mutation_missing_plugin_export(self):
        def m(c):
            rec = c["problem3"]["compiler_plugin_implementations"]["AGXCompilerCore"]
            rec["exported_symbols"] = [x for x in rec["exported_symbols"] if x["name"] != "_MTLCompilerReleaseReply"]
        self._mutate_and_validate(m, "not in declared export set")

    def test_mutation_release_reply_arg_count(self):
        def m(c):
            c["problem3"]["release_reply"]["arg_count"] = 2
        self._mutate_and_validate(m, "arg_count must be 1")

    def test_mutation_mtlcompiler_versions_empty_export(self):
        def m(c):
            c["problem3"]["mtlcompiler_versions"]["32023"]["exported_symbols"] = []
        self._mutate_and_validate(m, "exported_symbols empty")

    def test_mutation_dylib_overlap(self):
        def m(c):
            # make 32024 overlap 32023 while keeping the header mapping arithmetic consistent
            shift = 0x100
            c["dylibs"]["mtlc_32024"]["base_va"] = c["dylibs"]["mtlc_32023"]["base_va"] + shift
            c["dylibs"]["mtlc_32024"]["header_file_offset"] = c["dylibs"]["mtlc_32023"]["header_file_offset"] + shift
        self._mutate_and_validate(m, "overlapping declared dylib ranges")

    def test_mutation_subprocess_cli_nonzero(self):
        def m(c):
            c["problem2"]["public_metal4_names"]["MTLTensor"] = 1
        contract = copy.deepcopy(self.contract)
        m(contract)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "mutated.json"
            p.write_text(json.dumps(contract), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--validate-json", str(p)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--validate-json":
        try:
            load_and_validate_file(sys.argv[2])
        except Exception as exc:
            print(f"CONTRACT INVALID: {exc}", file=sys.stderr)
            raise SystemExit(1)
        print("contract OK")
        raise SystemExit(0)
    unittest.main()
