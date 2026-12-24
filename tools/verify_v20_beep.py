#!/usr/bin/env python3
"""
Verification suite for Stage 5: beta/v2.0_beep/iT32_V1.18.bin
  Suite 1: Binary integrity, MD5, SRAM ceiling, 0 B X5 diff vs v2.0_full, protected zones,
           free Flash (0x080AA440..0x080ABFFF), hook verification, Row 3 exact geometry
           (Zoom 84@10, Beep 68@100, MinP 106@174), and zero LV_STYLE_OPA (0x0804FE4C) calls.
  Suite 2: Popup build (`STUB_POPUP_BUILD_BEEP`), open sync (`HELPER_POPUP_SYNC_BEEP`), and
           click toggle (`CB_BEEP_BTN_CLICK`) for wireless groups (RF 0xD4) and non-Canon
           local M (`[0x2000153C]`), verifying #FFFFFF <-> #666666, bit 14+grp toggle,
           non-CLICK ignore, and EEPROM dirty flag.
  Suite 3: EEPROM Pack & Unpack round-trip verifying modlamp (bits 0..24), lock (bits 25..29),
           and beep (bits 32..36) coexist with zero clobbering, and upper bits of ext_buf[+4]
           remain intact; unpack sends 0 RF packets.
  Suite 4: Preset Save & Apply (`HELPER_PRESET_SAVE` / `HELPER_PRESET_APPLY`) end-to-end
           machine-code emulation verifying b2 bit 7 + FEC 0..18 round-trip, backward compat
           with old v1.9 preset (bit 7 == 0 => Beep ON), and live RF 0xD4 / local sync.
  Suite 5: Undo/Redo Capture (`HELPER_CAPTURE`), 16-byte Compare (`CB_UNDO_BTN` & `POLL_FULL`
           detecting Beep-only tweak!), and Restore (`HELPER_RESTORE`) verifying SRAM_SYS_FLAGS
           bits 14..18 and RF 0xD4 / local sync.
"""

import hashlib
import os
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v20_beep as p
from verify_v20_solo_lock import MiniThumbM4

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

SRC_ORIG = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20F = os.path.join(ROOT, "beta", "v2.0_full", "iT32_V1.18.bin")
BIN_OUT  = os.path.join(ROOT, "beta", "v2.0_beep", "iT32_V1.18.bin")

CANON_FEC = [0x18, 0x15, 0x13, 0x10, 0x0D, 0x0B, 0x08, 0x05, 0x03, 0x00,
             0xFD, 0xFB, 0xF8, 0xF5, 0xF3, 0xF0, 0xED, 0xEB, 0xE8]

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
    assert cur[0x0A0000:BODY_SIZE] == prev[0x0A0000:BODY_SIZE], "X5 region changed vs v2.0_full!"

    # Free Flash after Stage 5
    assert cur[0x080AA440 - FLASH_BASE:0x080AC000 - FLASH_BASE] == b"\xFF" * (0x080AC000 - 0x080AA440)

    # Zero LV_STYLE_OPA (0x0804FE4C) calls in Stages 2..5 (0x080A6C00..0x080AA800)
    for i in range(0x080A6C00 - FLASH_BASE, 0x080AA800 - FLASH_BASE, 2):
        hw1, hw2 = struct.unpack_from("<HH", cur, i)
        if (hw1 & 0xF800) == 0xF000 and ((hw2 & 0xD000) == 0xD000 or (hw2 & 0xD000) == 0x9000):
            S = (hw1 >> 10) & 1; J1 = (hw2 >> 13) & 1; J2 = (hw2 >> 11) & 1
            I1 = ~(J1 ^ S) & 1; I2 = ~(J2 ^ S) & 1
            imm = (S << 24) | (I1 << 23) | (I2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
            if S: imm -= (1 << 25)
            tgt = FLASH_BASE + i + 4 + imm
            assert tgt != 0x0804FE4C, f"Forbidden LV_STYLE_OPA call @ 0x{FLASH_BASE+i:08x}!"

    # Verify all branch hooks
    for va, mnem, exp_tgt in [
        (0x080A45FA, "bl",  p.VA_STUB_POPUP_BUILD_BEEP),
        (0x0809EB36, "bl",  p.VA_HELPER_POPUP_SYNC_BEEP),
        (0x080A8602, "b.w", p.VA_STUB_EEPROM_PACK_BEEP),
        (0x080A5B62, "bl",  p.VA_STUB_EEPROM_UNPK_BEEP),
        (0x080A65DA, "bl",  p.VA_STUB_PRESET_SAVE_BEEP),
        (0x080A67DE, "bl",  p.VA_STUB_PRESET_APPLY_BEEP),
        (0x080A93EC, "b.w", p.VA_STUB_UNDO_CAPTURE_BEEP),
        (0x080A95BA, "bl",  p.VA_STUB_UNDO_RESTORE_BEEP),
    ]:
        ins = dis_one(cur, va)
        assert ins.mnemonic == mnem and int(ins.op_str.lstrip("#"), 0) == exp_tgt, \
            f"Bad hook @ 0x{va:08x}: {ins.mnemonic} {ins.op_str} (exp {mnem} 0x{exp_tgt:08x})"

    # Verify Row 3 exact geometry: Zoom 84@(10,102), Beep 68@(100,102), MinP 106@(174,102)
    assert cur[0x0809E782 - FLASH_BASE:0x0809E784 - FLASH_BASE] == bytes.fromhex("5421")  # w=84
    assert cur[0x0809E78C - FLASH_BASE:0x0809E790 - FLASH_BASE] == bytes.fromhex("01210a22")  # TOP_LEFT, x=10
    assert cur[0x080A4588 - FLASH_BASE:0x080A458A - FLASH_BASE] == bytes.fromhex("6a21")  # w=106
    assert cur[0x080A4594 - FLASH_BASE:0x080A4596 - FLASH_BASE] == bytes.fromhex("ae22")  # x=174
    assert 10 + 84 + 6 + 68 + 6 + 106 + 10 == 290

    # Verify string
    assert cur[p.VA_STR_BEEP - FLASH_BASE:p.VA_STR_BEEP - FLASH_BASE + 5] == b"Beep\x00"

    # Verify 16-byte compare patches (CB_UNDO_BTN & POLL_FULL)
    for va, exp_bne in [(0x080A99DA, 0x080A99F4), (0x080A9BDE, 0x080A9BF8)]:
        insns = list(md.disasm(cur[va - FLASH_BASE:va - FLASH_BASE + 24], va))
        assert [i.mnemonic for i in insns[:4]] == ["ldr", "ldr", "cmp", "bne"]
        assert insns[0].op_str == "r1, [r0, #0xc]"
        assert insns[1].op_str == "r2, [r7, #0xc]"
        assert insns[2].op_str == "r1, r2"
        assert int(insns[3].op_str.lstrip("#"), 0) == exp_bne
        assert all(i.mnemonic == "nop" for i in insns[4:]), f"Expected trailing nops @ 0x{va:08x}"

    print("[PASS] Suite 1: integrity, MD5, SRAM ceiling, 0B X5 diff, hooks, Row 3 geometry, zero LV_STYLE_OPA")


def suite2(cur: bytes):
    emu = MiniThumbM4(cur)
    objects = {}
    calls = []
    rf_calls = []
    next_obj = [0x10002000]
    evt_code = [4]

    def new_obj(parent):
        o = next_obj[0]
        next_obj[0] += 0x40
        objects[o] = {"parent": parent, "children": [], "size": None, "align": None, "bg": None,
                      "bg_opa": None, "border_w": None, "pad": None, "radius": None, "evt": None,
                      "flags_clr": [], "flags_add": [], "lbl_text": None, "lbl_font": None, "text_col": None}
        if parent in objects:
            objects[parent]["children"].append(o)
        return o

    popup_card = new_obj(0x10001000)
    minp_btn = new_obj(popup_card)
    emu.w32(p.SRAM_POPUP_CARD, popup_card)

    def h_grp_rem(m): calls.append(("grp_rem", m.regs[0]))
    def h_create(m): m.regs[0] = new_obj(m.regs[0])
    def h_set_size(m): objects[m.regs[0]]["size"] = (m.regs[1], m.regs[2])
    def h_align(m): objects[m.regs[0]]["align"] = (m.regs[1], m.regs[2], m.regs[3])
    def h_radius(m): objects[m.regs[0]]["radius"] = (m.regs[1], m.regs[2])
    def h_border_w(m): objects[m.regs[0]]["border_w"] = (m.regs[1], m.regs[2])
    def h_pad(m): objects[m.regs[0]]["pad"] = (m.regs[1], m.regs[2])
    def h_color_hex(m): pass  # r0 stays 0x00RRGGBB
    def h_bg_col(m): objects[m.regs[0]]["bg"] = (m.regs[1], m.regs[2])
    def h_bg_opa(m): objects[m.regs[0]]["bg_opa"] = (m.regs[1], m.regs[2])
    def h_clr_flag(m): objects[m.regs[0]]["flags_clr"].append(m.regs[1])
    def h_add_flag(m): objects[m.regs[0]]["flags_add"].append(m.regs[1])
    def h_add_evt(m): objects[m.regs[0]]["evt"] = m.regs[1]
    def h_create_lbl(m):
        lbl = new_obj(m.regs[0])
        objects[lbl]["lbl_font"] = m.r32(m.regs[13] + 0)
        objects[lbl]["text_col"] = (m.r32(m.regs[13] + 4), 0)
        objects[lbl]["lbl_text"] = m.r_cstr(m.r32(m.regs[13] + 8))
        m.regs[0] = lbl
    def h_is_valid(m): m.regs[0] = 1 if m.regs[0] in objects else 0
    def h_get_child(m):
        o = m.regs[0]; idx = m.regs[1]
        if idx >= 0x80000000:
            idx -= 0x100000000
        ch = objects[o]["children"]
        m.regs[0] = ch[idx] if (-len(ch) <= idx < len(ch)) else 0
    def h_set_text_col(m):
        assert m.regs[2] == 0, f"Expected selector=0, got {m.regs[2]}"
        objects[m.regs[0]]["text_col"] = (m.regs[1], m.regs[2])
    def h_evt_code(m): m.regs[0] = evt_code[0]
    def h_rf_send(m): rf_calls.append((m.regs[0], m.regs[1], m.regs[2]))
    def h_sync_minp(m): calls.append(("sync_minp",))

    emu.hooks = {
        p.FN_LV_GRP_REM_OBJ: h_grp_rem,
        p.FN_LV_OBJ_CREATE: h_create,
        p.FN_LV_OBJ_SET_SIZE: h_set_size,
        p.FN_LV_OBJ_ALIGN: h_align,
        p.FN_LV_SET_RADIUS: h_radius,
        p.FN_LV_SET_BORDER_W: h_border_w,
        p.FN_LV_SET_PAD_ALL: h_pad,
        p.FN_LV_COLOR_HEX: h_color_hex,
        p.FN_LV_SET_BG_COLOR: h_bg_col,
        p.FN_LV_SET_BG_OPA: h_bg_opa,
        p.FN_LV_OBJ_CLR_FLAG: h_clr_flag,
        p.FN_LV_OBJ_ADD_FLAG: h_add_flag,
        p.FN_LV_OBJ_ADD_EVT: h_add_evt,
        p.FN_UI_CREATE_LABEL: h_create_lbl,
        p.FN_LV_OBJ_IS_VALID: h_is_valid,
        p.FN_LV_OBJ_GET_CHILD: h_get_child,
        p.FN_LV_SET_TEXT_COL: h_set_text_col,
        p.FN_LV_EVT_GET_CODE: h_evt_code,
        p.FN_RF_SEND_A9: h_rf_send,
        p.VA_HELPER_POPUP_SYNC_MINP: h_sync_minp,
    }

    # 1) Build popup_beep_btn, verifying r4..r8 preserved
    emu.regs[4] = 0x11111111; emu.regs[5] = popup_card; emu.regs[6] = 0x2001FE64
    emu.regs[7] = minp_btn; emu.regs[8] = 0x88888888
    emu.regs[13] = 0x2001FB00
    emu.run(p.VA_STUB_POPUP_BUILD_BEEP, r0=minp_btn)
    assert emu.regs[4] == 0x11111111 and emu.regs[5] == popup_card
    assert emu.regs[6] == 0x2001FE64 and emu.regs[7] == minp_btn and emu.regs[8] == 0x88888888
    assert ("grp_rem", minp_btn) in calls
    beep_btn = objects[popup_card]["children"][-1]
    assert beep_btn != minp_btn
    b = objects[beep_btn]
    assert b["size"] == (68, 38)
    assert b["align"] == (1, 100, 102)
    assert b["bg"] == (0x002D2D2D, 0) and b["bg_opa"] == (0xFF, 0)
    assert b["radius"] == (8, 0) and b["border_w"] == (0, 0) and b["pad"] == (0, 0)
    assert b["evt"] == (p.VA_CB_BEEP_BTN_CLICK | 1)
    assert 2 in b["flags_add"] and 0x8110 in b["flags_clr"]
    beep_lbl = b["children"][0]
    assert objects[beep_lbl]["lbl_text"] == "Beep"
    assert objects[beep_lbl]["lbl_font"] == p.VA_FONT_STOCK_24

    # 2) Open sync on Canon grp 2 (default Beep ON -> white #FFFFFF)
    emu.w8(p.RAM_BRAND, 1)
    emu.w8(p.SRAM_POPUP_GRP, 2)
    emu.w32(p.SRAM_SYS_FLAGS, 0x00000000)
    emu.run(p.VA_HELPER_POPUP_SYNC_BEEP)
    assert ("sync_minp",) in calls
    assert objects[beep_lbl]["text_col"] == (0x00FFFFFF, 0)
    assert 1 in objects[beep_btn]["flags_clr"]

    # 3) Click toggle wireless grp 2: ON -> OFF (bit 16 = 1, RF 0xD4 val=0, gray #666666, dirty=1)
    emu.w8(p.RAM_EEPROM_MGR + 4, 0)
    emu.run(p.VA_CB_BEEP_BTN_CLICK, r0=0x1234)
    assert (emu.r32(p.SRAM_SYS_FLAGS) & p.BEEP_FLAG_MASK) == (1 << 16)
    assert rf_calls[-1] == (2, 0xD4, 0)
    assert emu.r8(p.RAM_EEPROM_MGR + 4) == 1
    assert objects[beep_lbl]["text_col"] == (0x00666666, 0)

    # 4) Click again: OFF -> ON (bit 16 = 0, RF 0xD4 val=1, white #FFFFFF)
    emu.run(p.VA_CB_BEEP_BTN_CLICK, r0=0x1234)
    assert (emu.r32(p.SRAM_SYS_FLAGS) & p.BEEP_FLAG_MASK) == 0
    assert rf_calls[-1] == (2, 0xD4, 1)
    assert objects[beep_lbl]["text_col"] == (0x00FFFFFF, 0)

    # 5) Non-CLICK event ignored
    rf_before = len(rf_calls)
    evt_code[0] = 5  # LONG_PRESSED
    emu.run(p.VA_CB_BEEP_BTN_CLICK, r0=0x1234)
    assert len(rf_calls) == rf_before and emu.r32(p.SRAM_SYS_FLAGS) == 0

    # 6) Non-Canon local M (grp 0, brand 3): toggles [0x2000153C], NO RF packet
    evt_code[0] = 4
    emu.w8(p.RAM_BRAND, 3)
    emu.w8(p.SRAM_POPUP_GRP, 0)
    emu.w8(p.RAM_LOCAL_BEEP, 1)
    emu.run(p.VA_CB_BEEP_BTN_CLICK, r0=0x1234)
    assert len(rf_calls) == rf_before
    assert emu.r8(p.RAM_LOCAL_BEEP) == 0
    assert (emu.r32(p.SRAM_SYS_FLAGS) & p.BEEP_FLAG_MASK) == (1 << 14)
    assert objects[beep_lbl]["text_col"] == (0x00666666, 0)

    emu.run(p.VA_CB_BEEP_BTN_CLICK, r0=0x1234)
    assert emu.r8(p.RAM_LOCAL_BEEP) == 1
    assert (emu.r32(p.SRAM_SYS_FLAGS) & p.BEEP_FLAG_MASK) == 0
    assert objects[beep_lbl]["text_col"] == (0x00FFFFFF, 0)

    # 7) grp >= 5 guard
    emu.w8(p.SRAM_POPUP_GRP, 5)
    emu.run(p.VA_CB_BEEP_BTN_CLICK, r0=0x1234)
    assert len(rf_calls) == rf_before

    # 8) Null popup_card guard
    emu.w32(p.SRAM_POPUP_CARD, 0)
    emu.run(p.VA_HELPER_SYNC_BEEP_UI)

    print("[PASS] Suite 2: popup build, sync, click toggle (RF 0xD4 & local M), guards, colors")


def suite3(cur: bytes):
    emu = MiniThumbM4(cur)
    rf_calls = []
    ee_shadow = bytearray(80)
    def h_rf_send(m): rf_calls.append((m.regs[0], m.regs[1], m.regs[2]))
    def h_ext_pack(m):
        # Simulate copying ext_buf[0..7] -> ee_shadow[0..7]
        for i in range(8):
            ee_shadow[i] = m.r8(p.SRAM_EXT_EEPROM_BUF + i)
    def h_ext_unpack(m):
        for i in range(8):
            m.w8(p.SRAM_EXT_EEPROM_BUF + i, ee_shadow[i])

    emu.hooks = {
        p.FN_RF_SEND_A9: h_rf_send,
        0x080A5260: h_ext_pack,
        0x080A52E0: h_ext_unpack,
    }

    # Pre-populate modlamp (bits 0..24), lock (bits 3..7 of flags -> bits 25..29 of ee),
    # beep (bits 14..18 of flags -> byte+4 bits 0..4), and upper bits of byte+4 = 0b101
    modlamp_25b = 0x0155AA55 & 0x01FFFFFF
    lock_mask = 0b10110
    beep_mask = 0b11001
    emu.w32(p.SRAM_EXT_EEPROM_BUF, modlamp_25b)
    emu.w8(p.SRAM_EXT_EEPROM_BUF + 4, 0b10100000)
    flags = (lock_mask << 3) | (beep_mask << 14) | 0x00000305  # solo=5, undo=3
    emu.w32(p.SRAM_SYS_FLAGS, flags)

    # Pack chain: STUB_EEPROM_PACK_LOCK (0x080A85E0) -> STUB_EEPROM_PACK_BEEP (0x080AA280) -> ext_pack
    emu.run(0x080A85E0, r0=0x200011A8)
    packed_w0 = struct.unpack_from("<I", ee_shadow, 0)[0]
    packed_b4 = ee_shadow[4]
    assert (packed_w0 & 0x01FFFFFF) == modlamp_25b
    assert ((packed_w0 >> 25) & 0x1F) == lock_mask
    assert (packed_b4 & 0x1F) == beep_mask
    assert (packed_b4 & 0xE0) == 0b10100000, "Upper 3 bits of ext_buf[+4] clobbered!"

    # Scramble SRAM, then unpack via STUB_EEPROM_UNPK_BEEP (0x080AA2C0) -> STUB_EEPROM_UNPK_LOCK -> ext_unpack
    emu.w32(p.SRAM_EXT_EEPROM_BUF, 0)
    emu.w8(p.SRAM_EXT_EEPROM_BUF + 4, 0)
    emu.w32(p.SRAM_SYS_FLAGS, 0x00080203)  # unrelated bits (bit 19, bit 9, bits 0..1)
    emu.run(p.VA_STUB_EEPROM_UNPK_BEEP)
    assert (emu.r32(p.SRAM_EXT_EEPROM_BUF) & 0x01FFFFFF) == modlamp_25b
    got_flags = emu.r32(p.SRAM_SYS_FLAGS)
    assert ((got_flags >> 3) & 0x1F) == lock_mask
    assert ((got_flags >> 14) & 0x1F) == beep_mask
    assert (got_flags & 0x00080203) == 0x00080203, "Unrelated SRAM_SYS_FLAGS bits clobbered!"
    assert len(rf_calls) == 0, "EEPROM unpack must NOT send RF on boot!"

    print("[PASS] Suite 3: EEPROM pack/unpack round-trip (modlamp + lock + beep coexist, 0 RF on boot)")


def suite4(cur: bytes):
    emu = MiniThumbM4(cur)
    flash_presets = bytearray(b"\xFF" * 128)
    rf_calls = []

    def h_commit(m):
        for i in range(128):
            flash_presets[i] = m.r8(m.regs[0] + i)
        # Real HELPER_PRESET_COMMIT writes PRESET_MAGIC to buf[0..3] before flashing.
        struct.pack_into("<I", flash_presets, 0, 0x50525331)
    def h_rf_send(m): rf_calls.append((m.regs[0], m.regs[1], m.regs[2]))
    def h_noop(m): pass

    emu.hooks = {
        0x080A5C60: h_commit,       # VA_HELPER_PRESET_COMMIT
        p.FN_RF_SEND_A9: h_rf_send,
        0x080A2870: h_noop,         # VA_V18_UPD_VAL
        0x08024FD0: h_noop,         # FN_TX_BAR_REDRAW
        0x08059290: h_noop,         # FN_TX_SLIDER_REFRESH
        0x0802C684: h_noop,         # FN_TX_SYNC_STATE
        0x080A0C00: h_noop,         # VA_V17_HELPER_SYNC_GRP_LABEL
    }

    # Populate RAM_FEC_TABLE (Canon 19 bytes)
    for i, v in enumerate(CANON_FEC):
        emu.w8(0x200000DE + i, v)

    # Set up Canon brand, 5 groups with distinct FEC & beep_off_mask = 0b10101 (A,C,E OFF; B,D ON)
    emu.w8(p.RAM_BRAND, 1)
    beep_mask = 0b10101
    emu.w32(p.SRAM_SYS_FLAGS, beep_mask << 14)
    fec_indices = [0, 3, 9, 14, 18]
    for g in range(5):
        emu.w8(0x20000AFA + g, 1)              # M
        emu.w8(0x20000B05 + g, 0x20 + g)       # M pwr
        emu.w8(0x20000B26 + g, CANON_FEC[fec_indices[g]])
        emu.w8(0x2001FEBA + g, g + 1)          # zoom
        emu.w8(0x2001FE88 + g, g & 1)          # modlamp on
        emu.w8(0x2001FEA4 + g, 3 + g)          # modlamp bright
        emu.w8(0x2001FE64 + g, 0)              # min_idx = 0 (1/512)
        emu.w8(0x2001FF0C + g, g)              # alias

    # Run HELPER_PRESET_SAVE(slot=2)
    emu.run(0x080A6540, r0=2)
    assert struct.unpack_from("<I", flash_presets, 0)[0] == 0x50525331
    assert flash_presets[0x7C] == (1 << 2)
    for g in range(5):
        b2 = flash_presets[4 + 2 * 20 + g * 4 + 2]
        assert (b2 & 0x1F) == fec_indices[g], f"grp {g} FEC idx mismatch: {b2:#x}"
        assert ((b2 >> 7) & 1) == ((beep_mask >> g) & 1), f"grp {g} beep bit mismatch: {b2:#x}"

    # Mount flash_presets into emulator RAM-like read for FLASH_PRESET_BASE (0x0800BF30)
    # (0x0800BF30 < FLASH_BASE so MiniThumbM4.r8 reads from emu.mem!)
    for i, b in enumerate(flash_presets):
        emu.w8(0x0800BF30 + i, b)

    # Clear SRAM beep flags & FEC, then run HELPER_PRESET_APPLY(slot=2)
    emu.w32(p.SRAM_SYS_FLAGS, 0)
    for g in range(5):
        emu.w8(0x20000B26 + g, 0)
    rf_calls.clear()
    emu.run(0x080A6720, r0=2)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 14) & 0x1F) == beep_mask
    for g in range(5):
        assert emu.r8(0x20000B26 + g) == CANON_FEC[fec_indices[g]], f"grp {g} FEC restore mismatch"
        exp_val = ((beep_mask >> g) & 1) ^ 1
        assert (g, 0xD4, exp_val) in rf_calls, f"Missing RF 0xD4 for grp {g} val={exp_val}: {rf_calls}"

    # Backward compatibility: old v1.9 preset (bit 7 == 0 for all groups) => all Beep ON (mask=0)
    for g in range(5):
        off = 4 + 2 * 20 + g * 4 + 2
        flash_presets[off] &= 0x1F
        emu.w8(0x0800BF30 + off, flash_presets[off])
    emu.w32(p.SRAM_SYS_FLAGS, 0x1F << 14)
    rf_calls.clear()
    emu.run(0x080A6720, r0=2)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 14) & 0x1F) == 0
    for g in range(5):
        assert (g, 0xD4, 1) in rf_calls

    # Non-Canon local M preset apply check (grp 0 -> RAM_LOCAL_BEEP, no RF 0xD4 for grp 0)
    emu.w8(p.RAM_BRAND, 3)
    emu.w8(0x0800BF30 + 4 + 2 * 20 + 2, 0x80 | 9)  # grp 0 beep_off=1, FEC idx=9
    emu.w8(p.RAM_LOCAL_BEEP, 1)
    rf_calls.clear()
    emu.run(0x080A6720, r0=2)
    assert emu.r8(p.RAM_LOCAL_BEEP) == 0
    assert not any(c[0] == 0 and c[1] == 0xD4 for c in rf_calls)

    print("[PASS] Suite 4: Preset Save/Apply round-trip, b2 bit 7 + FEC, v1.9 compat, RF 0xD4 & local M")


def suite5(cur: bytes):
    emu = MiniThumbM4(cur)
    rf_calls = []
    def h_rf_send(m): rf_calls.append((m.regs[0], m.regs[1], m.regs[2]))
    def h_noop(m): pass
    def h_evt_code(m): m.regs[0] = 4  # LV_EVENT_CLICKED

    emu.hooks = {
        p.FN_RF_SEND_A9: h_rf_send,
        0x080A2870: h_noop,         # VA_V18_UPD_VAL
        0x080A74A0: h_noop,         # VA_V20_SET_SOLO
        0x08024FD0: h_noop,         # FN_TX_BAR_REDRAW
        0x08059290: h_noop,         # FN_TX_SLIDER_REFRESH
        0x0802C684: h_noop,         # FN_TX_SYNC_STATE
        0x080A0C00: h_noop,         # VA_V17_SYNC_GRP_LBL
        0x080A9780: h_noop,         # VA_HELPER_SYNC_BTN
        0x08047854: h_evt_code,     # FN_LV_EVT_GET_CODE
    }

    for i, v in enumerate(CANON_FEC):
        emu.w8(0x200000DE + i, v)

    emu.w8(p.RAM_BRAND, 1)
    emu.w8(0x20000828, 3)  # TX mode

    # State A: all Beep ON (mask=0)
    for g in range(5):
        emu.w8(0x20000AFA + g, 1)
        emu.w8(0x20000B05 + g, 0x30)
        emu.w8(0x20000B26 + g, 0x00)
        emu.w8(0x2001FEBA + g, 0)
        emu.w8(0x2001FE88 + g, 0)
        emu.w8(0x2001FEA4 + g, 5)
        emu.w8(0x2001FE64 + g, 0)

    slot0 = 0x2001FC30
    slot1 = 0x2001FEEC
    emu.w32(p.SRAM_SYS_FLAGS, 0x00000100)  # undo_valid=1, is_redo=0, beep_mask=0
    emu.run(0x080A9380, r0=slot0)          # capture A -> slot0
    emu.run(0x080A9380, r0=slot1)          # capture A -> slot1
    assert emu.r8(slot0 + 15) == 0 and emu.r8(slot1 + 15) == 0

    # User ONLY toggles Beep on grp 1 & 4 -> mask = 0b10010
    beep_tweak = 0b10010
    emu.w32(p.SRAM_SYS_FLAGS, 0x00000100 | (beep_tweak << 14))

    # Click Undo: 16-byte compare MUST detect byte 15 changed -> tweak_shift (Slot0=A, Slot1=B), restore A!
    rf_calls.clear()
    emu.run(0x080A9980, r0=0)
    assert emu.r8(slot0 + 15) == 0, "Slot0 should hold old shot A (mask=0)"
    assert emu.r8(slot1 + 15) == beep_tweak, "Slot1 should hold tweaked state B (mask=0b10010)"
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 14) & 0x1F) == 0, "Undo did not restore beep_mask=0!"
    assert (emu.r32(p.SRAM_SYS_FLAGS) & 0x200) != 0, "Expected undo_is_redo=1"
    for g in range(5):
        assert (g, 0xD4, 1) in rf_calls, f"Missing RF 0xD4=1 on Undo for grp {g}"

    # Click Redo: restores B (mask=0b10010)
    rf_calls.clear()
    emu.run(0x080A9980, r0=0)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 14) & 0x1F) == beep_tweak, "Redo did not restore beep_mask=0b10010!"
    assert (emu.r32(p.SRAM_SYS_FLAGS) & 0x200) == 0, "Expected undo_is_redo=0"
    for g in range(5):
        exp_val = ((beep_tweak >> g) & 1) ^ 1
        assert (g, 0xD4, exp_val) in rf_calls, f"Missing RF 0xD4={exp_val} on Redo for grp {g}"

    # Verify POLL_FULL 16-byte compare also detects Beep-only change on formal shutter
    emu.w32(p.SRAM_SYS_FLAGS, 0x00000500 | (0b00101 << 14))  # undo_valid=1, shutter_pending=1, beep=0b00101
    emu.w32(0x2001FF64, 0)  # drawer closed
    emu.w32(p.SRAM_UNDO_BTN if hasattr(p, "SRAM_UNDO_BTN") else 0x2001FF04, 0)
    emu.run(0x080A9B80, stop_addrs=[0x080273D0])
    assert emu.r8(slot0 + 15) == beep_tweak, "POLL_FULL did not shift old Slot1 into Slot0 on Beep-only change!"
    assert emu.r8(slot1 + 15) == 0b00101, "POLL_FULL did not capture new beep_mask=0b00101 into Slot1!"

    print("[PASS] Suite 5: Undo/Redo capture, 16-byte compare (CB & POLL_FULL), restore & RF 0xD4 sync")


def main():
    orig = open(SRC_ORIG, "rb").read()
    prev = open(SRC_V20F, "rb").read()
    cur = open(BIN_OUT, "rb").read()
    suite1(orig, prev, cur)
    suite2(cur)
    suite3(cur)
    suite4(cur)
    suite5(cur)
    print("\nALL 5 SUITES PASSED for beta/v2.0_beep/iT32_V1.18.bin")


if __name__ == "__main__":
    main()
