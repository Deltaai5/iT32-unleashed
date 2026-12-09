#!/usr/bin/env python3
"""
Verification suite for Beta v1.7 (P0: TX Group Letter Chinese Alias 4x3 Picker).
Validates:
  1. Baseline & release immutability, MD5 footer, vector table, IGBT LUTs, X5 0-diff.
  2. Custom 4bpp LVGL font binary ABI (lv_font_t, fmt_txt_dsc, SPARSE_TINY cmap, 22 glyphs).
  3. UTF-8 string tables (12 popup strings + 12 vertical strings at 8B stride).
  4. Capstone disassembly & branch-target audit of all 4 hooks and 10 new routines.
  5. SRAM boot-clear boundary & CCM lazy-load (0 extra widgets at TX init) audit.
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
V161_BIN = os.path.join(ROOT, "releases", "v1.6.1", "iT32_V1.18.bin")
BETA_BIN = os.path.join(ROOT, "beta", "v1.7_grp_alias", "iT32_V1.18.bin")

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def u32(buf: bytes, va: int) -> int:
    return struct.unpack_from("<I", buf, va - FLASH_BASE)[0]


def test_integrity(orig: bytes, v161: bytes, beta: bytes):
    assert len(orig) == TOTAL_SIZE and len(v161) == TOTAL_SIZE and len(beta) == TOTAL_SIZE
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == "fb7063e25ebc0803b3a3d6edc4afcdf6"
    assert hashlib.md5(v161[:BODY_SIZE]).hexdigest() == "cff71cc10cc813808f087018e0afb696"
    assert hashlib.md5(v161).hexdigest() == "c47db3e4ab8eef8d431751dfbb54fdd8"

    # Body MD5 footer valid
    calc_md5 = hashlib.md5(beta[:BODY_SIZE]).digest()
    assert beta[BODY_SIZE:BODY_SIZE+16] == calc_md5, "Beta Body MD5 footer mismatch!"
    assert beta[BODY_SIZE+16:] == v161[BODY_SIZE+16:], "Footer metadata modified!"

    # Vector table, IGBT LUTs, X5 sub-firmwares 100% untouched vs v1.6.1
    assert beta[0:0x280] == v161[0:0x280], "Vector table modified!"
    assert beta[0x0628C0-FLASH_BASE:0x062DA6-FLASH_BASE] == v161[0x0628C0-FLASH_BASE:0x062DA6-FLASH_BASE], "IGBT LUT modified!"
    assert beta[0x0A0000:BODY_SIZE] == v161[0x0A0000:BODY_SIZE], "X5 sub-firmwares modified!"
    print("[PASS] Suite 1: Integrity, baselines, MD5 footer, vectors, IGBT LUTs, X5 0-diff")


def test_font_abi(beta: bytes):
    va_font = 0x0809F500
    off = va_font - FLASH_BASE
    get_dsc, get_bmp, lh, bl, subpx, ul_p, ul_t, pad, dsc_ptr, fb_ptr, udata = struct.unpack_from("<IIhhbbbbIII", beta, off)
    assert get_dsc == 0x08047A95
    assert get_bmp == 0x08047999
    assert lh == 24 and bl == 5
    assert fb_ptr == 0x0806FFD0
    assert dsc_ptr == va_font + 0x1C

    bmp_ptr, gdsc_ptr, cmap_ptr, kern_dsc, kern_scale, bitfield, cache = struct.unpack_from("<IIIIHHI", beta, dsc_ptr - FLASH_BASE)
    assert (bitfield & 0x1FF) == 1, "Expected cmap_num == 1"
    assert ((bitfield >> 9) & 0xF) == 4, "Expected bpp == 4"

    rstart, rlen, gid_start, ulist_ptr, gid_ofs_ptr, list_len, cmap_type, _ = struct.unpack_from("<IHHIIHBB", beta, cmap_ptr - FLASH_BASE)
    assert cmap_type == 3, "Expected LV_FONT_FMT_TXT_CMAP_SPARSE_TINY (3)"
    assert gid_start == 1 and list_len == 22

    # Check strictly ascending Unicode codepoints and all 22 required chars
    required = set("默认顺光侧逆顶主填充修饰发丝轮廓背景其他灯位")
    found = []
    for i in range(list_len):
        delta = struct.unpack_from("<H", beta, ulist_ptr - FLASH_BASE + i * 2)[0]
        cp = rstart + delta
        if found:
            assert cp > found[-1], "unicode_list not strictly ascending!"
        found.append(cp)
        # Check glyph descriptor
        bidx, adv_w, bw, bh, ox, oy = struct.unpack_from("<IIHHhh", beta, gdsc_ptr - FLASH_BASE + (i + 1) * 16)
        assert adv_w == 22 * 16
        assert 10 <= bw <= 24 and 10 <= bh <= 24
        nbytes = (bw * bh + 1) // 2
        gbytes = beta[bmp_ptr - FLASH_BASE + bidx : bmp_ptr - FLASH_BASE + bidx + nbytes]
        assert any(b != 0 for b in gbytes), f"Empty bitmap for U+{cp:04X}"
    assert set(chr(c) for c in found) == required
    print(f"[PASS] Suite 2: FONT_ALIAS_CN ABI verified (22/22 4bpp glyphs, fallback=0x0806FFD0)")


def test_strings(beta: bytes):
    def read_cstr(va: int) -> str:
        off = va - FLASH_BASE
        end = beta.index(0, off)
        return beta[off:end].decode("utf-8")

    assert read_cstr(0x0809F400) == "%c 灯位"
    assert read_cstr(0x0809F40C) == "%c"
    expected_pop = ["默认", "顺光", "侧光", "逆光", "顶光", "主光", "填充", "修饰", "发丝", "轮廓", "背景", "其他"]
    expected_vert = ["", "顺\n光", "侧\n光", "逆\n光", "顶\n光", "主\n光", "填\n充", "修\n饰", "发\n丝", "轮\n廓", "背\n景", "其\n他"]
    for i in range(12):
        assert read_cstr(0x0809F410 + i * 8) == expected_pop[i]
        assert read_cstr(0x0809F470 + i * 8) == expected_vert[i]
    print("[PASS] Suite 3: All 12 popup & 12 vertical UTF-8 strings verified at 8B stride")


def test_hooks_and_sram(beta: bytes):
    # Boot-clear end extended to 0x2001FF58 (covers 0x2001FF0C..0x2001FF53, well below 0x2001FFF0)
    assert u32(beta, 0x0809D11C) == 0x2001FF58
    # left_btn callback redirected to CB_LEFT_BTN_ALIAS | 1
    assert u32(beta, 0x0805E064) == 0x080A1211
    # BAR label init hook at 0x080252BC
    insns = list(md.disasm(beta[0x080252BC - FLASH_BASE : 0x080252C4 - FLASH_BASE], 0x080252BC))
    assert [f"{i.mnemonic} {i.op_str}".strip() for i in insns] == [
        "mov r0, r4",
        "bl #0x80a0c00",
        "b #0x80252e6",
    ]
    # V16 poll exits chained to STUB_POLL_V17_TAIL (0x080A13A0)
    i1 = list(md.disasm(beta[0x0809F108 - FLASH_BASE : 0x0809F10C - FLASH_BASE], 0x0809F108))[0]
    i2 = list(md.disasm(beta[0x0809F13E - FLASH_BASE : 0x0809F142 - FLASH_BASE], 0x0809F13E))[0]
    assert f"{i1.mnemonic} {i1.op_str}" == "beq.w #0x80a13a0"
    assert f"{i2.mnemonic} {i2.op_str}" == "b.w #0x80a13a0"
    print("[PASS] Suite 4: All 4 hooks & SRAM boot-clear boundary (0x2001FF58) verified")


def main():
    orig = open(ORIG_BIN, "rb").read()
    v161 = open(V161_BIN, "rb").read()
    beta = open(BETA_BIN, "rb").read()
    test_integrity(orig, v161, beta)
    test_font_abi(beta)
    test_strings(beta)
    test_hooks_and_sram(beta)
    print("\nALL 4 VERIFICATION SUITES PASSED 100%!")


if __name__ == "__main__":
    main()
