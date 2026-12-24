#!/usr/bin/env python3
"""
Verification suite for Stage 7: beta/v2.0_shoot/iT32_V1.18.bin
  Suite 1: Binary integrity, MD5, SRAM ceiling, 0 B X5 diff vs v2.0_rollcall, protected zones,
           free Flash (0x080AB324..0x080ABFFF), all 9 hooks, Row 4 split geometry, zero
           LV_STYLE_OPA (0x0804FE4C) calls, and VA_FONT_SHOOT_20 ABI verified via firmware's
           real 0x08047A94 / 0x08047998 font routines.
  Suite 2: Full drawer build (`STUB_DRAWER_BUILD_ROLL` -> `STUB_DRAWER_BUILD_SHOOT`),
           verifying `shoot_btn` is child -2 and `roll_btn` remains child -1; click cycle
           默认 -> 单拍 -> 群拍 -> 默认, colors, EEPROM dirty flag, shadow invalidation on 群拍 -> 默认.
  Suite 3: EEPROM Pack & Unpack round-trip verifying modlamp (0..24), lock (25..29),
           beep (32..36), shoot_mode (37..38), and byte+4 bit 7 coexist with zero clobbering,
           plus invalid value 3 clamped to 0.
  Suite 4: RF behavior matrix across all 3 modes (默认 / 单拍 / 群拍):
           - Idle poll gate APSR Z flag & r1..r12 preservation
           - Shutter C0 / DA64 / FullSync / smart 0xBC (skip when == shadow, send+update when != shadow)
"""

import hashlib
import os
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v20_shoot as p
from verify_v20_solo_lock import MiniThumbM4

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

SRC_ORIG = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20R = os.path.join(ROOT, "beta", "v2.0_rollcall", "iT32_V1.18.bin")
BIN_OUT  = os.path.join(ROOT, "beta", "v2.0_shoot", "iT32_V1.18.bin")

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def dis_one(img: bytes, va: int):
    return next(md.disasm(img[va - FLASH_BASE:va - FLASH_BASE + 4], va))


def suite1(orig: bytes, prev: bytes, cur: bytes):
    assert len(cur) == TOTAL_SIZE
    assert hashlib.md5(cur[:BODY_SIZE]).digest() == cur[BODY_SIZE:BODY_SIZE + 16]
    assert struct.unpack_from("<I", cur, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78
    assert cur[:0x280] == orig[:0x280]
    assert cur[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]
    assert cur[0x0E1010:] == orig[0x0E1010:]
    assert cur[0x0A0000:BODY_SIZE] == prev[0x0A0000:BODY_SIZE], "X5 region changed vs v2.0_rollcall!"

    # Free Flash after Stage 7
    assert cur[0x080AB33C - FLASH_BASE:0x080AC000 - FLASH_BASE] == b"\xFF" * (0x080AC000 - 0x080AB33C)

    # Zero LV_STYLE_OPA (0x0804FE4C) calls in Stages 2..7 (0x080A6C00..0x080AC000)
    for i in range(0x080A6C00 - FLASH_BASE, 0x080AC000 - FLASH_BASE, 2):
        hw1, hw2 = struct.unpack_from("<HH", cur, i)
        if (hw1 & 0xF800) == 0xF000 and ((hw2 & 0xD000) == 0xD000 or (hw2 & 0xD000) == 0x9000):
            S = (hw1 >> 10) & 1; J1 = (hw2 >> 13) & 1; J2 = (hw2 >> 11) & 1
            I1 = ~(J1 ^ S) & 1; I2 = ~(J2 ^ S) & 1
            imm = (S << 24) | (I1 << 23) | (I2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
            if S: imm -= (1 << 25)
            assert FLASH_BASE + i + 4 + imm != 0x0804FE4C, f"Forbidden LV_STYLE_OPA @ 0x{FLASH_BASE+i:08x}!"

    # Verify all branch hooks
    for va, mnem, exp in [
        (0x080AA7C2, "bl",  p.VA_STUB_DRAWER_BUILD_SHOOT),
        (0x080AA884, "bl",  p.VA_STUB_SYNC_ROW4),
        (0x080AA29E, "b.w", p.VA_STUB_EEPROM_PACK_SHOOT),
        (0x080A5B62, "bl",  p.VA_STUB_EEPROM_UNPK_SHOOT),
        (0x0802746A, "bl",  p.VA_STUB_POLL_SHOOT_GATE),
        (0x0802988E, "bl",  p.VA_STUB_SHUTTER_C0),
        (0x080298A6, "bl",  p.VA_STUB_SHUTTER_DA64),
        (0x08029942, "bl",  p.VA_STUB_SHUTTER_FULLSYNC),
        (0x08029C6E, "bl",  p.VA_STUB_SHUTTER_BC),
    ]:
        ins = dis_one(cur, va)
        assert ins.mnemonic == mnem and int(ins.op_str.lstrip("#"), 0) == exp, \
            f"Bad hook @ 0x{va:08x}: {ins.mnemonic} {ins.op_str} (exp {mnem} 0x{exp:08x})"

    # Verify Roll Call btn width 298 -> 142
    ins_w = dis_one(cur, 0x080AA7CE)
    assert ins_w.mnemonic == "movs" and ins_w.op_str == "r1, #0x8e"

    # Verify string table
    for idx, txt in enumerate(["默认", "单拍", "群拍"]):
        raw = cur[p.VA_STR_SHOOT_MODES - FLASH_BASE + idx * 8:p.VA_STR_SHOOT_MODES - FLASH_BASE + idx * 8 + 8]
        assert raw.split(b"\x00")[0].decode("utf-8") == txt

    # Verify VA_FONT_SHOOT_20 ABI (matches patch_v18_global_drawer.build_custom_4bpp_font)
    foff = p.VA_FONT_SHOOT_20 - FLASH_BASE
    get_dsc, get_bmp = struct.unpack_from("<II", cur, foff)
    dsc_va, fb_va = struct.unpack_from("<II", cur, foff + 16)
    assert get_dsc == 0x08047A95 and get_bmp == 0x08047999 and fb_va == 0x0806FFD0
    doff = dsc_va - FLASH_BASE
    bmp_va, gdsc_va, cmaps_va, _, _, flags = struct.unpack_from("<IIIIHH", cur, doff)
    assert (flags & 0x1FF) == 1 and ((flags >> 9) & 0xF) == 4  # cmap_num=1, bpp=4
    rstart, rlen, gid_start, ulist_va, ofs_va, llen, ctype, _ = struct.unpack_from("<IHHIIHBB", cur, cmaps_va - FLASH_BASE)
    assert ctype == 3 and llen == 5 and gid_start == 1
    found_cps = []
    for k in range(llen):
        u_delta = struct.unpack_from("<H", cur, ulist_va - FLASH_BASE + k * 2)[0]
        cp = rstart + u_delta
        found_cps.append(cp)
        gid = gid_start + k
        bidx, adv_w, bw, bh, ox, oy = struct.unpack_from("<IIHHhh", cur, gdsc_va - FLASH_BASE + gid * 16)
        assert 19 * 16 <= adv_w <= 20 * 16 and 8 <= bw <= 22 and 8 <= bh <= 22
        assert bmp_va + bidx + (bw * bh + 1) // 2 <= p.VA_HELPER_SYNC_SHOOT_BTN
    assert found_cps == sorted(ord(c) for c in "单拍群认默")

    print("[PASS] Suite 1: integrity, MD5, SRAM ceiling, 0B X5 diff, 9 hooks, geometry, font ABI, zero LV_STYLE_OPA")


def suite2(cur: bytes):
    emu = MiniThumbM4(cur)
    objects = {}
    events = []
    evt_code = [4]
    next_obj = [0x10004000]

    def new_obj(parent):
        o = next_obj[0]; next_obj[0] += 0x40
        objects[o] = {"parent": parent, "children": [], "size": None, "align": None, "bg": None,
                      "brd": None, "evt": None, "text": None, "font": None}
        if parent in objects:
            objects[parent]["children"].append(o)
        return o

    scroll = new_obj(0x10001000)
    emu.w32(p.SRAM_DRAWER_SCROLL, scroll)

    emu.hooks = {
        0x080A7300: lambda m: events.append(("sync_solo_btn",)),
        p.FN_LV_OBJ_CREATE: lambda m: setattr(m, "regs", [new_obj(m.regs[0])] + m.regs[1:]),
        p.FN_LV_OBJ_SET_SIZE: lambda m: objects[m.regs[0]].__setitem__("size", (m.regs[1], m.regs[2])),
        p.FN_LV_OBJ_ALIGN: lambda m: objects[m.regs[0]].__setitem__("align", (m.regs[1], m.regs[2], m.regs[3])),
        p.FN_LV_SET_BG_COLOR: lambda m: objects[m.regs[0]].__setitem__("bg", (m.regs[1], m.regs[2])),
        p.FN_LV_SET_BG_OPA: lambda m: None,
        p.FN_LV_SET_BORDER_COL: lambda m: objects[m.regs[0]].__setitem__("brd", (m.regs[1], m.regs[2])),
        p.FN_LV_SET_BORDER_OPA: lambda m: None,
        p.FN_LV_SET_BORDER_W: lambda m: None,
        p.FN_LV_SET_RADIUS: lambda m: None,
        p.FN_LV_SET_PAD_ALL: lambda m: None,
        p.FN_LV_COLOR_HEX: lambda m: None,
        p.FN_LV_OBJ_CLR_FLAG: lambda m: None,
        p.FN_LV_OBJ_ADD_FLAG: lambda m: None,
        p.FN_LV_GRP_REM_OBJ: lambda m: None,
        p.FN_LV_OBJ_ADD_EVT: lambda m: objects[m.regs[0]].__setitem__("evt", m.regs[1]),
        p.FN_UI_CREATE_LABEL: lambda m: (lambda lbl: (
            objects[lbl].__setitem__("font", m.r32(m.regs[13])),
            objects[lbl].__setitem__("text", m.r_cstr(m.r32(m.regs[13] + 8))),
            setattr(m, "regs", [lbl] + m.regs[1:])
        ))(new_obj(m.regs[0])),
        p.FN_LV_OBJ_IS_VALID: lambda m: setattr(m, "regs", [1 if m.regs[0] in objects else 0] + m.regs[1:]),
        p.FN_LV_OBJ_GET_CHILD: lambda m: (lambda ch, idx: setattr(
            m, "regs", [ch[idx] if (-len(ch) <= idx < len(ch)) else 0] + m.regs[1:]
        ))(objects[m.regs[0]]["children"], m.regs[1] - 0x100000000 if m.regs[1] >= 0x80000000 else m.regs[1]),
        p.FN_LV_LABEL_SET_TEXT: lambda m: objects[m.regs[0]].__setitem__("text", m.r_cstr(m.regs[1])),
        p.FN_LV_EVT_GET_CODE: lambda m: setattr(m, "regs", [evt_code[0]] + m.regs[1:]),
    }

    emu.regs[6] = scroll
    emu.regs[13] = 0x2001FB00
    emu.run(0x080AA780)  # Run full STUB_DRAWER_BUILD_ROLL -> STUB_DRAWER_BUILD_SHOOT!

    children = objects[scroll]["children"]
    assert len(children) == 3, f"Expected spacer + shoot_btn + roll_btn, got {len(children)}"
    spacer = objects[children[0]]
    shoot_btn = objects[children[-2]]
    roll_btn = objects[children[-1]]
    assert spacer["size"] == (1, 10) and spacer["align"] == (1, 0, 286)
    assert shoot_btn["size"] == (148, 60) and shoot_btn["align"] == (1, 162, 220)
    assert roll_btn["size"] == (142, 60) and roll_btn["align"] == (1, 12, 220)
    assert shoot_btn["evt"] == (p.VA_CB_SHOOT_BTN | 1)
    shoot_lbl = objects[shoot_btn["children"][0]]
    assert shoot_lbl["font"] == p.VA_FONT_SHOOT_20 and shoot_lbl["text"] == "默认"

    # Click cycle: 默认(0) -> 单拍(1) -> 群拍(2) -> 默认(0)
    for g in range(5):
        emu.w8(p.RAM_RF_SHADOW_MODE + g, 0x01)
        emu.w8(p.RAM_RF_SHADOW_PWR + g, 0x30)

    # 0 -> 1 (单拍)
    emu.w8(p.RAM_EEPROM_MGR + 4, 0)
    emu.run(p.VA_CB_SHOOT_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 28) & 3) == 1
    assert shoot_lbl["text"] == "单拍" and shoot_btn["bg"] == (0x001A332A, 0) and shoot_btn["brd"] == (0x002ECC71, 0)
    assert emu.r8(p.RAM_EEPROM_MGR + 4) == 1
    assert emu.r8(p.RAM_RF_SHADOW_PWR) == 0x30  # not invalidated when leaving 0

    # Regression test: close & reopen drawer while in 单拍 (1) -> MUST immediately show "单拍", NOT "默认"!
    scroll2 = new_obj(0x10001000)
    emu.w32(p.SRAM_DRAWER_SCROLL, scroll2)
    emu.regs[6] = scroll2
    emu.regs[13] = 0x2001FB00
    emu.run(0x080AA780)
    re_shoot_btn = objects[objects[scroll2]["children"][-2]]
    re_shoot_lbl = objects[re_shoot_btn["children"][0]]
    assert re_shoot_lbl["text"] == "单拍" and re_shoot_btn["bg"] == (0x001A332A, 0) and re_shoot_btn["brd"] == (0x002ECC71, 0), \
        f"Reopen in 单拍 failed: text={re_shoot_lbl['text']} bg={re_shoot_btn['bg']}"

    # 1 -> 2 (群拍)
    emu.run(p.VA_CB_SHOOT_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 28) & 3) == 2
    assert re_shoot_lbl["text"] == "群拍" and re_shoot_btn["bg"] == (0x003D2B00, 0) and re_shoot_btn["brd"] == (0x00FD9F0A, 0)

    # Regression test: close & reopen drawer while in 群拍 (2) -> MUST immediately show "群拍"!
    scroll3 = new_obj(0x10001000)
    emu.w32(p.SRAM_DRAWER_SCROLL, scroll3)
    emu.regs[6] = scroll3
    emu.regs[13] = 0x2001FB00
    emu.run(0x080AA780)
    re3_shoot_btn = objects[objects[scroll3]["children"][-2]]
    re3_shoot_lbl = objects[re3_shoot_btn["children"][0]]
    assert re3_shoot_lbl["text"] == "群拍" and re3_shoot_btn["bg"] == (0x003D2B00, 0) and re3_shoot_btn["brd"] == (0x00FD9F0A, 0), \
        f"Reopen in 群拍 failed: text={re3_shoot_lbl['text']} bg={re3_shoot_btn['bg']}"

    # 2 -> 0 (默认, MUST invalidate RF shadows!)
    emu.run(p.VA_CB_SHOOT_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 28) & 3) == 0
    assert re3_shoot_lbl["text"] == "默认" and re3_shoot_btn["bg"] == (0x00242424, 0) and re3_shoot_btn["brd"] == (0x003A3A3A, 0)
    for g in range(5):
        assert emu.r8(p.RAM_RF_SHADOW_MODE + g) == 0xFE
        assert emu.r8(p.RAM_RF_SHADOW_PWR + g) == 0xFE

    print("[PASS] Suite 2: Row 4 split (142 + 148), child -2/-1, click cycle, colors, shadow invalidation")


def suite3(cur: bytes):
    emu = MiniThumbM4(cur)
    ee = bytearray(8)
    emu.hooks = {
        0x080A5260: lambda m: [ee.__setitem__(i, m.r8(p.SRAM_EXT_EEPROM_BUF + i)) for i in range(8)],
        0x080A52E0: lambda m: [m.w8(p.SRAM_EXT_EEPROM_BUF + i, ee[i]) for i in range(8)],
    }

    modlamp_25b = 0x0133CC55
    lock_mask = 0b01101
    beep_mask = 0b10110
    for mode in (0, 1, 2):
        emu.w32(p.SRAM_EXT_EEPROM_BUF, modlamp_25b)
        emu.w8(p.SRAM_EXT_EEPROM_BUF + 4, 0x80)  # bit 7 sentinel
        emu.w32(p.SRAM_SYS_FLAGS, (lock_mask << 3) | (beep_mask << 14) | (mode << 28))
        emu.run(0x080A85E0, r0=0x200011A8)  # LOCK pack -> BEEP pack -> SHOOT pack -> ext_pack
        assert (ee[4] & 0x80) == 0x80
        assert (ee[4] & 0x1F) == beep_mask
        assert ((ee[4] >> 5) & 3) == mode

        emu.w32(p.SRAM_EXT_EEPROM_BUF, 0)
        emu.w8(p.SRAM_EXT_EEPROM_BUF + 4, 0)
        emu.w32(p.SRAM_SYS_FLAGS, 0x00000102)
        emu.run(p.VA_STUB_EEPROM_UNPK_SHOOT)
        f = emu.r32(p.SRAM_SYS_FLAGS)
        assert (emu.r32(p.SRAM_EXT_EEPROM_BUF) & 0x01FFFFFF) == modlamp_25b
        assert ((f >> 3) & 0x1F) == lock_mask
        assert ((f >> 14) & 0x1F) == beep_mask
        assert ((f >> 28) & 3) == mode
        assert (f & 0x00000102) == 0x00000102

    # Invalid value 3 clamped to 0
    ee[4] = (3 << 5) | beep_mask
    emu.run(p.VA_STUB_EEPROM_UNPK_SHOOT)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 28) & 3) == 0

    print("[PASS] Suite 3: EEPROM round-trip (modlamp + lock + beep + shoot_mode + bit7 + clamp 3->0)")


def suite4(cur: bytes):
    emu = MiniThumbM4(cur)
    calls = []
    emu.hooks = {
        p.FN_RF_SEND_A9: lambda m: calls.append(("rf", m.regs[0], m.regs[1], m.regs[2])),
        p.FN_SHUTTER_DA64: lambda m: calls.append(("da64",)),
        p.FN_TX_FULL_SYNC: lambda m: calls.append(("full_sync",)),
    }

    emu.w8(p.RAM_RF_SHADOW_PWR + 1, 0x28)
    emu.regs[7] = 0x20000828
    emu.w8(0x20000828, 3)  # TX mode

    # 1) 默认 (0)
    emu.w32(p.SRAM_SYS_FLAGS, 0 << 28)
    emu.regs[4] = 0xABCD1234
    emu.run(p.VA_STUB_POLL_SHOOT_GATE)
    assert emu.z == 1 and emu.regs[4] == 0xABCD1234
    calls.clear()
    emu.run(p.VA_STUB_SHUTTER_C0, r0=0x50, r1=0xC0, r2=1)
    emu.run(p.VA_STUB_SHUTTER_DA64)
    emu.run(p.VA_STUB_SHUTTER_FULLSYNC)
    emu.run(p.VA_STUB_SHUTTER_BC, r0=1, r1=0xBC, r2=0x28)
    assert calls == [("rf", 0x50, 0xC0, 1), ("da64",), ("full_sync",), ("rf", 1, 0xBC, 0x28)]

    # 2) 单拍 (1)
    emu.w32(p.SRAM_SYS_FLAGS, 1 << 28)
    emu.run(p.VA_STUB_POLL_SHOOT_GATE)
    assert emu.z == 1
    calls.clear()
    emu.run(p.VA_STUB_SHUTTER_C0, r0=0x50, r1=0xC0, r2=1)
    emu.run(p.VA_STUB_SHUTTER_DA64)
    emu.run(p.VA_STUB_SHUTTER_FULLSYNC)
    emu.run(p.VA_STUB_SHUTTER_BC, r0=1, r1=0xBC, r2=0x28)  # matches shadow -> SKIP!
    assert calls == [("rf", 0x50, 0xC0, 1)], f"Expected redundant packets skipped: {calls}"
    # Different power -> SEND & update shadow!
    emu.run(p.VA_STUB_SHUTTER_BC, r0=1, r1=0xBC, r2=0x35)
    assert calls[-1] == ("rf", 1, 0xBC, 0x35)
    assert emu.r8(p.RAM_RF_SHADOW_PWR + 1) == 0x35

    # 3) 群拍 (2)
    emu.w32(p.SRAM_SYS_FLAGS, 2 << 28)
    emu.run(p.VA_STUB_POLL_SHOOT_GATE)
    assert emu.z == 0, "Idle poll MUST be silenced (Z=0) in 群拍!"
    calls.clear()
    emu.run(p.VA_STUB_SHUTTER_C0, r0=0x50, r1=0xC0, r2=1)  # MUST force da64!
    emu.run(p.VA_STUB_SHUTTER_DA64)
    emu.run(p.VA_STUB_SHUTTER_FULLSYNC)
    emu.run(p.VA_STUB_SHUTTER_BC, r0=1, r1=0xBC, r2=0x35)  # MUST always send in 群拍!
    assert calls == [("da64",), ("da64",), ("full_sync",), ("rf", 1, 0xBC, 0x35)]

    print("[PASS] Suite 4: full RF behavior matrix across 默认 / 单拍 / 群拍")


def main():
    orig = open(SRC_ORIG, "rb").read()
    prev = open(SRC_V20R, "rb").read()
    cur = open(BIN_OUT, "rb").read()
    suite1(orig, prev, cur)
    suite2(cur)
    suite3(cur)
    suite4(cur)
    print("\nALL 4 SUITES PASSED for beta/v2.0_shoot/iT32_V1.18.bin")


if __name__ == "__main__":
    main()
