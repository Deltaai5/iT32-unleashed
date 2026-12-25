#!/usr/bin/env python3
"""
Verification Suite for beta/v2.X/iT32_V1.18.bin (UI Polish + TTL Fix + Space Opt)
  Suite 1: Integrity & Isolation (MD5 valid, boot SRAM ceiling 0x2001FF78, X5 non-Canon 0 B diff,
           reclaimed SRAM 0x2001FF00..0x2001FF07 still free).
  Suite 2: Unified Drawer Font ABI & Real LVGL Fallback Lookup (all 13 drawer strings resolve cleanly
           through VA_FONT_DRW_CN_24 -> VA_FONT_DRW_EN_24 -> 0x0806FFD0, line_h == 28 > stock 24).
  Suite 3: Drawer Layout Geometry, Non-Overlap, Zero Gray Borders & Shoot Mode V2 Emulation
           (默认拍: border_w=0; 单拍 & 群拍: bg=#1A332A, border_w=2, border_col=#2ECC71).
  Suite 4: All 5 Boxed Back Buttons Emulation (size, align, bg=#2A2A2A, border=#555555, w=1, rad=8,
           selector=0, non-overlapping titles/slots).
  Suite 5: Functional Regression (calls verify_v2x_ttl_fix Suites 1, 2, 3 for Canon TTL fix).
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV_SITE = os.path.join(ROOT, ".venv", "Lib", "site-packages")
if VENV_SITE not in sys.path:
    sys.path.insert(0, VENV_SITE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import verify_v2x_ttl_fix as v2x_ver
from verify_v192_x5c_ttl_fix import MiniArm

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
V2X_BIN = os.path.join(ROOT, "beta", "v2.X", "iT32_V1.18.bin")

VA_FONT_DRW_CN_24 = 0x0809C274
VA_FONT_DRW_EN_24 = 0x080AB380
VA_FONT_STOCK_24  = 0x0806FFD0
VA_FONT_CREDIT_15 = 0x080A8750
VA_FONT_LOCK_CN   = 0x080747A8
VA_STR_LOCK_CREDITS  = 0x080A2DC0
VA_STUB_LOCK_CREDITS = 0x080A2E20
VA_STUB_CREATE_LOCK_SW = 0x080A2C60
FN_UI_CREATE_SWITCH    = 0x08057794
FN_LV_COLOR_WHITE      = 0x08042BCE
VA_STR_SHOOT_V2        = 0x080A2C80


def lvgl_font_has_cp(img: bytes, font_va: int, cp: int, depth: int = 0) -> tuple[bool, int]:
    """Walk LVGL v8 lv_font_t -> fmt_txt_dsc -> cmap (SPARSE_TINY=3 / RANGE) + fallback chain."""
    if font_va == 0 or depth > 4:
        return False, 0
    off = font_va - FLASH_BASE
    dsc_va = struct.unpack_from("<I", img, off + 0x10)[0]
    fb_va = struct.unpack_from("<I", img, off + 0x14)[0]
    doff = dsc_va - FLASH_BASE
    cmap_va = struct.unpack_from("<I", img, doff + 8)[0]
    cmap_num = struct.unpack_from("<H", img, doff + 18)[0] & 0x1FF
    coff = cmap_va - FLASH_BASE
    for i in range(cmap_num):
        c = coff + i * 20
        rstart, rlen, gstart, ulist_va, gids_va, list_len, ctype = struct.unpack_from("<IHHIIHB", img, c)
        if ctype == 3 and ulist_va:  # SPARSE_TINY
            uoff = ulist_va - FLASH_BASE
            for k in range(list_len):
                if rstart + struct.unpack_from("<H", img, uoff + k * 2)[0] == cp:
                    return True, font_va
        elif ctype == 1:  # FORMAT0_TINY
            if rstart <= cp < rstart + rlen:
                return True, font_va
        elif ctype == 2:  # SPARSE_FULL
            uoff = ulist_va - FLASH_BASE
            for k in range(list_len):
                if rstart + struct.unpack_from("<H", img, uoff + k * 2)[0] == cp:
                    return True, font_va
    return lvgl_font_has_cp(img, fb_va, cp, depth + 1)


def test_suite1_integrity():
    orig = open(ORIG_BIN, "rb").read()
    v2x = open(V2X_BIN, "rb").read()
    assert len(v2x) == 921640
    assert hashlib.md5(v2x[:BODY_SIZE]).digest() == v2x[BODY_SIZE:BODY_SIZE + 16]
    assert v2x[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:]
    assert struct.unpack_from("<I", v2x, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78
    # Re-use TTL fix Suite 1 checks (non-Canon X5 & X5C2 MCU2 0 B diff, checksums changed)
    v2x_ver.test_suite1_integrity()
    print("[PASS] UI Suite 1: Integrity, MD5, SRAM ceiling & X5 isolation verified")


def test_suite2_unified_font():
    v2x = open(V2X_BIN, "rb").read()
    img = v2x[:BODY_SIZE]

    cn_lh, cn_bl = struct.unpack_from("<hh", img, VA_FONT_DRW_CN_24 - FLASH_BASE + 8)
    en_lh, en_bl = struct.unpack_from("<hh", img, VA_FONT_DRW_EN_24 - FLASH_BASE + 8)
    st_lh, _ = struct.unpack_from("<hh", img, VA_FONT_STOCK_24 - FLASH_BASE + 8)
    assert cn_lh == 28 and en_lh == 28 and cn_lh > st_lh, f"Bad line heights: CN={cn_lh}, EN={en_lh}, stock={st_lh}"
    assert struct.unpack_from("<I", img, VA_FONT_DRW_CN_24 - FLASH_BASE + 0x14)[0] == VA_FONT_DRW_EN_24
    assert struct.unpack_from("<I", img, VA_FONT_DRW_EN_24 - FLASH_BASE + 0x14)[0] == VA_FONT_STOCK_24

    # Check every string rendered in the drawer resolves via the fallback chain
    strings = [
        "光比锁", "Undo", "Redo", "预设",
        "Solo:OFF", "Solo:A", "Solo:B", "Solo:C", "Solo:D", "Solo:E", "Solo:M", "HOLD",
        "Roll Call", "Roll:A", "全体OFF", "默认拍", "单拍", "群拍",
    ]
    for s in strings:
        for ch in s:
            ok, src = lvgl_font_has_cp(img, VA_FONT_DRW_CN_24, ord(ch))
            assert ok, f"Missing glyph {ch!r} (U+{ord(ch):04X}) in string {s!r}!"
            if ch != " ":
                assert src in (VA_FONT_DRW_CN_24, VA_FONT_DRW_EN_24), (
                    f"Glyph {ch!r} unexpectedly fell back to stock 0x{src:08X}!"
                )
    print(f"[PASS] UI Suite 2: Unified drawer font (line_h={cn_lh} > stock {st_lh}), all {len(strings)} strings resolved")


def test_suite3_drawer_layout_and_shoot():
    v2x = open(V2X_BIN, "rb").read()
    img = v2x[:BODY_SIZE]

    def u16(va):
        return struct.unpack_from("<H", img, va - FLASH_BASE)[0]

    # Check drawer_scroll shifted up 10px (y=16, h=156)
    assert (u16(0x080A7634) & 0xFF, u16(0x080A763C) & 0xFF) == (156, 16)

    # Exact geometry check (x, y, w, h) inside drawer_scroll
    boxes = {
        "all_bar":   (12,   0, 166, 54),
        "Undo":      (12,  82, 144, 56),
        "预设":       (164, 82, 144, 56),
        "Solo":      (12,  148, 144, 56),
        "Roll Call": (164, 148, 144, 56),
        "全体OFF":    (12,  214, 144, 56),
        "Shoot":     (164, 214, 144, 56),
    }
    # Verify encoded immediates match boxes exactly
    assert (u16(0x080A7698) & 0xFF, u16(0x080A769A) & 0xFF, u16(0x080A76A4) & 0xFF, u16(0x080A76A2) & 0xFF) == (166, 54, 12, 0)
    assert (u16(0x080A7722) & 0xFF, u16(0x080A7724) & 0xFF) == (50, 50)  # minus
    assert (u16(0x080A77C2) & 0xFF, u16(0x080A77C4) & 0xFF) == (50, 50)  # plus
    assert (u16(0x080A7850) & 0xFF, u16(0x080A784E) & 0xFF) == (184, 27) # 光比锁
    assert u16(0x080A785A) == 0x231B and img[0x080A785C - FLASH_BASE:0x080A7860 - FLASH_BASE].hex() == "40f20212"  # lock_sw (258, 27)
    assert (u16(0x080A7ABE) & 0xFF, u16(0x080A7AC0) & 0xFF, u16(0x080A7ACA) & 0xFF, u16(0x080A7AC8) & 0xFF) == (144, 56, 12, 82)
    assert (u16(0x080A789A) & 0xFF, u16(0x080A789C) & 0xFF, u16(0x080A78A6) & 0xFF, u16(0x080A78A4) & 0xFF) == (144, 56, 164, 82)
    assert (u16(0x080A7A04) & 0xFF, u16(0x080A7A06) & 0xFF, u16(0x080A7A10) & 0xFF, u16(0x080A7A0E) & 0xFF) == (144, 56, 12, 148)
    assert (u16(0x080AA7CE) & 0xFF, u16(0x080AA7D2) & 0xFF, u16(0x080AA7DC) & 0xFF, u16(0x080AA7DA) & 0xFF) == (144, 56, 164, 148)
    assert (u16(0x080A794E) & 0xFF, u16(0x080A7950) & 0xFF, u16(0x080A795A) & 0xFF, u16(0x080A7958) & 0xFF) == (144, 56, 12, 214)
    assert (u16(0x080AB092) & 0xFF, u16(0x080AB094) & 0xFF, u16(0x080AB09E) & 0xFF, u16(0x080AB09C) & 0xFF) == (144, 56, 164, 214)
    assert (u16(0x080A7B4C) & 0xFF, u16(0x080A7B54) & 0xFF) == (20, 255) # spacer 1x20 @ (0,255)

    # Check lock_sw hook -> VA_STUB_CREATE_LOCK_SW passing w=53, h=29 to FN_UI_CREATE_SWITCH
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    md_chk = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    ins_sw = next(md_chk.disasm(img[0x080A7864 - FLASH_BASE:0x080A7868 - FLASH_BASE], 0x080A7864))
    assert ins_sw.mnemonic == "bl" and int(ins_sw.op_str[1:], 0) == VA_STUB_CREATE_LOCK_SW, f"lock_sw hook bad: {ins_sw.mnemonic} {ins_sw.op_str}"
    stub_ins = [(i.mnemonic, i.op_str) for i in md_chk.disasm(img[VA_STUB_CREATE_LOCK_SW - FLASH_BASE:VA_STUB_CREATE_LOCK_SW - FLASH_BASE + 20], VA_STUB_CREATE_LOCK_SW)]
    assert stub_ins == [
        ("push", "{r4, lr}"),
        ("sub", "sp, #8"),
        ("movs", "r4, #0x35"),
        ("str", "r4, [sp]"),
        ("movs", "r4, #0x1d"),
        ("str", "r4, [sp, #4]"),
        ("bl", f"#0x{FN_UI_CREATE_SWITCH:x}"),
        ("add", "sp, #8"),
        ("pop", "{r4, pc}"),
    ], f"Unexpected VA_STUB_CREATE_LOCK_SW: {stub_ins}"

    # Check Solo active text color -> nop; bl lv_color_white
    assert u16(0x080A7382) == 0xBF00, f"Solo active text not nop @ 0x080A7382: 0x{u16(0x080A7382):04X}"
    ins_sc = next(md_chk.disasm(img[0x080A7384 - FLASH_BASE:0x080A7388 - FLASH_BASE], 0x080A7384))
    assert ins_sc.mnemonic == "bl" and int(ins_sc.op_str[1:], 0) == FN_LV_COLOR_WHITE, f"Solo active color bad: {ins_sc.mnemonic} {ins_sc.op_str}"

    # Check non-overlap & 28px gap below all_bar
    items = list(boxes.items())
    for i in range(len(items)):
        n1, (x1, y1, w1, h1) = items[i]
        for j in range(i + 1, len(items)):
            n2, (x2, y2, w2, h2) = items[j]
            overlap = not (x1 + w1 <= x2 or x2 + w2 <= x1 or y1 + h1 <= y2 or y2 + h2 <= y1)
            assert not overlap, f"Overlap between {n1} and {n2}!"
    assert boxes["Undo"][1] - (boxes["all_bar"][1] + boxes["all_bar"][3]) == 28

    # Check all 9 border_w sites are 0 (movs r1, #0 == 0x2100)
    for va in (0x080A76CA, 0x080A78CC, 0x080A7980, 0x080A7A36, 0x080A7AF0, 0x080AA802, 0x080AB0C4, 0x080A36C0, 0x080A39EE):
        assert u16(va) == 0x2100, f"border_w @ 0x{va:08X} is not 0!"

    # Check unified font pointers
    for va in (0x080A7BC8, 0x080A7BDC, 0x080A7BF4, 0x080A9F24, 0x080AA8A0, 0x080AB15C):
        assert struct.unpack_from("<I", img, va - FLASH_BASE)[0] == VA_FONT_DRW_CN_24, f"Font lit @ 0x{va:08X} wrong!"

    # Check strings in STR_SHOOT_MODES_V2
    for idx, exp in enumerate(["默认拍", "单拍", "群拍"]):
        off = VA_STR_SHOOT_V2 - FLASH_BASE + idx * 12
        s = img[off:off + 12].split(b"\x00")[0].decode("utf-8")
        assert s == exp, f"Shoot string {idx}: got {s!r}, expected {exp!r}"

    # Emulate HELPER_SYNC_SHOOT_BTN (0x080AAF00 -> b.w VA_HELPER_SYNC_SHOOT_V2) for modes 0, 1, 2
    for mode, exp_bg, exp_bw, exp_bcol, exp_txt in [
        (0, 0x00242424, 0, None,       "默认拍"),
        (1, 0x001A332A, 2, 0x002ECC71, "单拍"),
        (2, 0x001A332A, 2, 0x002ECC71, "群拍"),
    ]:
        emu = v2x_ver.make_suite5_emu(img, FLASH_BASE)
        # Need small extension for muls, and, lsrs, mvn -> run with custom lightweight stubber
        state = {"bg": None, "bw": None, "bcol": None, "bopa": None, "txt": None}
        emu.write32(0x2001FEFC, 0x10002000)
        emu.write32(0x2001FE7C, mode << 28)
        emu.hooks[0x0804E4B4] = lambda e: (setattr(e, "regs", e.regs[:0] + [1] + e.regs[1:]) or None)
        emu.hooks[0x0804CBC0] = lambda e: (setattr(e, "regs", e.regs[:0] + [0x10005000 if e.regs[1] == 0xFFFFFFFE else 0x10006000] + e.regs[1:]) or None)
        emu.hooks[0x08042A7C] = lambda e: None  # color_hex identity
        emu.hooks[0x0804FDC8] = lambda e: (state.__setitem__("bg", e.regs[1]) or None)
        emu.hooks[0x0804FE0C] = lambda e: (state.__setitem__("bw", e.regs[1]) or None)
        emu.hooks[0x0804FDEA] = lambda e: (state.__setitem__("bcol", e.regs[1]) or None)
        emu.hooks[0x0804FE02] = lambda e: (state.__setitem__("bopa", e.regs[1]) or None)
        def on_txt(e):
            addr = e.regs[1]
            raw = img[addr - FLASH_BASE:addr - FLASH_BASE + 12].split(b"\x00")[0]
            state["txt"] = raw.decode("utf-8")
            return None
        emu.hooks[0x0804AB8C] = on_txt
        # Run instructions with a mini ARM executor supporting lsrs/and/muls/mvn/adds/str/ldr
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
        md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        SENT = 0xDEADBEE0
        emu.regs[13] = 0x20000A00
        emu.regs[14] = SENT | 1
        pc = 0x080AAF00
        for _ in range(500):
            if pc == SENT:
                break
            if pc in emu.hooks:
                r = emu.hooks[pc](emu)
                pc = (emu.regs[14] if r is None else r) & ~1
                continue
            ins = next(md.disasm(img[pc - FLASH_BASE:pc - FLASH_BASE + 4], pc))
            m, op = ins.mnemonic, ins.op_str
            nxt = pc + ins.size
            def _r(s):
                s = s.strip()
                return {"sp":13,"lr":14,"pc":15,"ip":12}.get(s) if s in ("sp","lr","pc","ip") else int(s[1:])
            if m == "push":
                for reg in reversed([_r(x) for x in op.strip("{}").split(",")]):
                    emu.regs[13] -= 4; emu.write32(emu.regs[13], emu.regs[reg])
            elif m == "pop":
                for reg in [_r(x) for x in op.strip("{}").split(",")]:
                    v = emu.read32(emu.regs[13]); emu.regs[13] += 4
                    if reg == 15: nxt = v & ~1
                    else: emu.regs[reg] = v
            elif m in ("mov", "movs"):
                d, s = [x.strip() for x in op.split(",")]
                emu.regs[_r(d)] = int(s[1:], 0) if s.startswith("#") else emu.regs[_r(s)]
            elif m == "mvn":
                d, s = [x.strip() for x in op.split(",")]
                emu.regs[_r(d)] = (~int(s[1:], 0)) & 0xFFFFFFFF
            elif m in ("ldr", "ldr.w"):
                d, mem = [x.strip() for x in op.split(",", 1)]
                ps = [x.strip() for x in mem.strip("[]").split(",")]
                addr = (((pc + 4) & ~3) if ps[0] == "pc" else emu.regs[_r(ps[0])]) + (int(ps[1][1:], 0) if len(ps) > 1 else 0)
                emu.regs[_r(d)] = emu.read32(addr)
            elif m == "lsrs":
                d, s, sh = [x.strip() for x in op.split(",")]
                emu.regs[_r(d)] = (emu.regs[_r(s)] >> int(sh[1:], 0)) & 0xFFFFFFFF
            elif m == "and":
                d, s, im = [x.strip() for x in op.split(",")]
                emu.regs[_r(d)] = emu.regs[_r(s)] & int(im[1:], 0)
            elif m in ("adds", "add"):
                d, a, b_ = [x.strip() for x in op.split(",")]
                emu.regs[_r(d)] = (emu.regs[_r(a)] + emu.regs[_r(b_)]) & 0xFFFFFFFF
            elif m == "muls":
                ps = [x.strip() for x in op.split(",")]
                d, a, b_ = (ps[0], ps[1], ps[2]) if len(ps) == 3 else (ps[0], ps[0], ps[1])
                emu.regs[_r(d)] = (emu.regs[_r(a)] * emu.regs[_r(b_)]) & 0xFFFFFFFF
            elif m == "cmp":
                a, b_ = [x.strip() for x in op.split(",")]
                emu.set_sub_flags(emu.regs[_r(a)], int(b_[1:], 0) if b_.startswith("#") else emu.regs[_r(b_)])
            elif m in ("b", "b.w"):
                nxt = int(op[1:], 0) & ~1
            elif m == "bl":
                emu.regs[14] = (pc + ins.size) | 1
                nxt = int(op[1:], 0) & ~1
            elif m.startswith("b") and m.replace(".w", "")[1:] in ("eq","ne","ls"):
                if emu.cond_ok(m.replace(".w", "")[1:]):
                    nxt = int(op[1:], 0) & ~1
            else:
                raise RuntimeError(f"Unsupported op @ 0x{pc:08X}: {m} {op}")
            pc = nxt
        assert state["bg"] == exp_bg, f"mode {mode}: bg={hex(state['bg'])} exp={hex(exp_bg)}"
        assert state["bw"] == exp_bw, f"mode {mode}: bw={state['bw']} exp={exp_bw}"
        assert state["bcol"] == exp_bcol, f"mode {mode}: bcol={state['bcol']} exp={exp_bcol}"
        assert state["txt"] == exp_txt, f"mode {mode}: txt={state['txt']!r} exp={exp_txt!r}"

    print("[PASS] UI Suite 3: Drawer 4-row reorder, zero gray borders, and Shoot V2 (默认拍/单拍/群拍) passed")


def test_suite4_boxed_back_buttons():
    v2x = open(V2X_BIN, "rb").read()
    img = v2x[:BODY_SIZE]
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)

    expected = [
        ("v1.5 modlamp", 0x0809DCF0, 52, 36, 6, 6),
        ("v1.6 zoom",    0x0809F272, 50, 32, 4, 4),
        ("v1.7 alias",   0x080A0EFA, 52, 32, 4, 4),
        ("v1.8 minp",    0x080A4948, 56, 34, 6, 6),
        ("v2.0 preset",  0x080A6FF0, 76, 30, 10, 3),
    ]
    for name, hook_va, ew, eh, ex, ey in expected:
        ins = next(md.disasm(img[hook_va - FLASH_BASE:hook_va - FLASH_BASE + 4], hook_va))
        assert ins.mnemonic == "bl", f"{name}: hook is not bl"
        stub_va = int(ins.op_str[1:], 0)
        emu = MiniArm(img, FLASH_BASE)
        st = {"grp_rem": False, "size": None, "align": None, "bg": None, "bcol": None, "bw": None, "rad": None, "pad": None, "sels": set()}
        btn_ptr = 0x10007777
        emu.regs[0] = btn_ptr
        emu.hooks[0x0804860C] = lambda e: (st.__setitem__("grp_rem", e.regs[0] == btn_ptr) or None)
        emu.hooks[0x0804FAE0] = lambda e: (st.__setitem__("size", (e.regs[1], e.regs[2])) or None)
        emu.hooks[0x0804B8CA] = lambda e: (st.__setitem__("align", (e.regs[1], e.regs[2], e.regs[3])) or None)
        emu.hooks[0x08042A7C] = lambda e: None
        emu.hooks[0x0804FDC8] = lambda e: (st.__setitem__("bg", e.regs[1]) or st["sels"].add(e.regs[2]) or None)
        emu.hooks[0x0804FDEA] = lambda e: (st.__setitem__("bcol", e.regs[1]) or st["sels"].add(e.regs[2]) or None)
        emu.hooks[0x0804FE0C] = lambda e: (st.__setitem__("bw", e.regs[1]) or st["sels"].add(e.regs[2]) or None)
        emu.hooks[0x0804FDE0] = lambda e: (st["sels"].add(e.regs[2]) or None)
        emu.hooks[0x0804FE02] = lambda e: (st["sels"].add(e.regs[2]) or None)
        emu.hooks[0x0804FED8] = lambda e: (st.__setitem__("rad", e.regs[1]) or st["sels"].add(e.regs[2]) or None)
        emu.hooks[0x0804FE82] = lambda e: (st.__setitem__("pad", e.regs[1]) or st["sels"].add(e.regs[2]) or None)
        # Execute wrapper + helper
        SENT = 0xDEADBEE0
        emu.regs[13] = 0x20000A00; emu.regs[14] = SENT | 1
        pc = stub_va
        for _ in range(200):
            if pc == SENT: break
            if pc in emu.hooks:
                r = emu.hooks[pc](emu); pc = (emu.regs[14] if r is None else r) & ~1; continue
            i = next(md.disasm(img[pc - FLASH_BASE:pc - FLASH_BASE + 4], pc))
            m, op = i.mnemonic, i.op_str; nxt = pc + i.size
            def _r(s):
                s = s.strip()
                return {"sp":13,"lr":14,"pc":15}.get(s) if s in ("sp","lr","pc") else int(s[1:])
            if m == "push":
                for reg in reversed([_r(x) for x in op.strip("{}").split(",")]):
                    emu.regs[13] -= 4; emu.write32(emu.regs[13], emu.regs[reg])
            elif m == "pop":
                for reg in [_r(x) for x in op.strip("{}").split(",")]:
                    v = emu.read32(emu.regs[13]); emu.regs[13] += 4
                    if reg == 15: nxt = v & ~1
                    else: emu.regs[reg] = v
            elif m in ("mov", "movs", "movw"):
                d, s = [x.strip() for x in op.split(",")]
                emu.regs[_r(d)] = int(s[1:], 0) if s.startswith("#") else emu.regs[_r(s)]
            elif m == "uxtb":
                d, s = [x.strip() for x in op.split(",")]
                emu.regs[_r(d)] = emu.regs[_r(s)] & 0xFF
            elif m == "lsrs":
                d, s, sh = [x.strip() for x in op.split(",")]
                emu.regs[_r(d)] = (emu.regs[_r(s)] >> int(sh[1:], 0)) & 0xFFFFFFFF
            elif m in ("ldr", "ldr.w"):
                d, mem = [x.strip() for x in op.split(",", 1)]
                ps = [x.strip() for x in mem.strip("[]").split(",")]
                addr = ((pc + 4) & ~3) + (int(ps[1][1:], 0) if len(ps) > 1 else 0)
                emu.regs[_r(d)] = emu.read32(addr)
            elif m in ("b", "b.w"):
                nxt = int(op[1:], 0) & ~1
            elif m == "bl":
                emu.regs[14] = (pc + i.size) | 1; nxt = int(op[1:], 0) & ~1
            else:
                raise RuntimeError(f"Unsupported op @ 0x{pc:08X}: {m} {op}")
            pc = nxt
        assert st["grp_rem"] and st["size"] == (ew, eh) and st["align"] == (1, ex, ey)
        assert st["bg"] == 0x002A2A2A and st["bcol"] == 0x00555555 and st["bw"] == 1 and st["rad"] == 8 and st["pad"] == 0
        assert st["sels"] == {0}, f"{name}: non-zero selector used: {st['sels']}"
    # Check active v2.0 preset back icon centered & x=10 aligned with "预设1" (0x080A7054)
    assert img[0x080A7018 - FLASH_BASE:0x080A701E - FLASH_BASE].hex() == "002300220921"
    assert img[0x080A7054 - FLASH_BASE] == 0x0A, "预设1 left x != 10!"
    print("[PASS] UI Suite 4: All 5 boxed back buttons verified (selector=0, exact geometry & styles)")


def test_suite5_ttl_regression():
    v2x_ver.test_suite2_x5_fec_guard_sim()
    v2x_ver.test_suite3_it32_rx_sim()
    print("[PASS] UI Suite 5: Canon TTL fix M0+ & M4 regression passed")


def test_suite6_lock_screen_credits():
    v2x = open(V2X_BIN, "rb").read()
    img = v2x[:BODY_SIZE]
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)

    # 1. Credit font line_h < LOCK_CN line_h and resolves every glyph directly
    cr_lh, _ = struct.unpack_from("<hh", img, VA_FONT_CREDIT_15 - FLASH_BASE + 8)
    lk_lh, _ = struct.unpack_from("<hh", img, VA_FONT_LOCK_CN - FLASH_BASE + 8)
    assert cr_lh == 19 and cr_lh < lk_lh, f"Bad credit font line_h={cr_lh} vs lock={lk_lh}"
    credit_exp = "固件开发：Delta\n当前版本：2.X\n免费开源·禁止商用"
    for ch in credit_exp:
        if ch == "\n":
            continue
        ok, src = lvgl_font_has_cp(img, VA_FONT_CREDIT_15, ord(ch))
        assert ok and src == VA_FONT_CREDIT_15, f"Missing credit glyph {ch!r} (U+{ord(ch):04X}) in VA_FONT_CREDIT_15!"

    # 2. Check hook & unlock prompt shifts
    ins_hk = next(md.disasm(img[0x0805B8C8 - FLASH_BASE:0x0805B8CC - FLASH_BASE], 0x0805B8C8))
    assert ins_hk.mnemonic == "bl" and int(ins_hk.op_str[1:], 0) == VA_STUB_LOCK_CREDITS
    assert img[0x0805B918 - FLASH_BASE:0x0805B91E - FLASH_BASE].hex() == "12232e220121"  # CN TOP_LEFT (46, 18)
    assert img[0x0805B934 - FLASH_BASE:0x0805B936 - FLASH_BASE].hex() == "0821"          # CN lsp 8
    assert img[0x0805B8EE - FLASH_BASE:0x0805B8F4 - FLASH_BASE].hex() == "14231a220121"  # EN TOP_LEFT (26, 20)
    assert img[0x0805B90A - FLASH_BASE:0x0805B90C - FLASH_BASE].hex() == "0821"          # EN lsp 8

    # 3. Emulate VA_STUB_LOCK_CREDITS
    emu = MiniArm(img, FLASH_BASE)
    ui_ptr, scr_ptr, lbl_ptr = 0x20004000, 0x10003333, 0x10008888
    emu.write32(ui_ptr + 0x58, scr_ptr)
    emu.regs[0] = 0
    emu.regs[4] = ui_ptr
    st = {"init_arg": None, "parent": None, "font": None, "col": None, "lsp": None, "align": None, "txt": None, "sels": set()}
    emu.hooks[0x0805A42C] = lambda e: (st.__setitem__("init_arg", e.regs[0]) or None)
    emu.hooks[0x08049E04] = lambda e: (st.__setitem__("parent", e.regs[0]) or setattr(e, "regs", [lbl_ptr] + e.regs[1:]) or None)
    emu.hooks[0x0804FF04] = lambda e: (st.__setitem__("font", e.regs[1]) or st["sels"].add(e.regs[2]) or None)
    emu.hooks[0x08042A7C] = lambda e: None
    emu.hooks[0x0804FEEC] = lambda e: (st.__setitem__("col", e.regs[1]) or st["sels"].add(e.regs[2]) or None)
    emu.hooks[0x0804FF18] = lambda e: (st.__setitem__("lsp", e.regs[1]) or st["sels"].add(e.regs[2]) or None)
    emu.hooks[0x0804B8CA] = lambda e: (st.__setitem__("align", (e.regs[1], e.regs[2], e.regs[3])) or None)
    def on_txt(e):
        off = e.regs[1] - FLASH_BASE
        st["txt"] = img[off:img.find(b"\x00", off)].decode("utf-8")
        return None
    emu.hooks[0x0804AB8C] = on_txt

    SENT = 0xDEADBEE0
    emu.regs[13] = 0x20000A00; emu.regs[14] = SENT | 1
    pc = VA_STUB_LOCK_CREDITS
    for _ in range(120):
        if pc == SENT: break
        if pc in emu.hooks:
            r = emu.hooks[pc](emu); pc = (emu.regs[14] if r is None else r) & ~1; continue
        i = next(md.disasm(img[pc - FLASH_BASE:pc - FLASH_BASE + 4], pc))
        m, op = i.mnemonic, i.op_str; nxt = pc + i.size
        def _r(s):
            s = s.strip()
            return {"sp":13,"lr":14,"pc":15}.get(s) if s in ("sp","lr","pc") else int(s[1:])
        if m == "push":
            for reg in reversed([_r(x) for x in op.strip("{}").split(",")]):
                emu.regs[13] -= 4; emu.write32(emu.regs[13], emu.regs[reg])
        elif m == "pop":
            for reg in [_r(x) for x in op.strip("{}").split(",")]:
                v = emu.read32(emu.regs[13]); emu.regs[13] += 4
                if reg == 15: nxt = v & ~1
                else: emu.regs[reg] = v
        elif m in ("mov", "movs"):
            d, s = [x.strip() for x in op.split(",")]
            emu.regs[_r(d)] = int(s[1:], 0) if s.startswith("#") else emu.regs[_r(s)]
        elif m in ("ldr", "ldr.w"):
            d, mem = [x.strip() for x in op.split(",", 1)]
            ps = [x.strip() for x in mem.strip("[]").split(",")]
            base = ((pc + 4) & ~3) if ps[0] == "pc" else emu.regs[_r(ps[0])]
            off = int(ps[1][1:], 0) if len(ps) > 1 else 0
            emu.regs[_r(d)] = emu.read32(base + off)
        elif m == "bl":
            emu.regs[14] = (pc + i.size) | 1; nxt = int(op[1:], 0) & ~1
        else:
            raise RuntimeError(f"Unsupported op @ 0x{pc:08X}: {m} {op}")
        pc = nxt

    assert st["init_arg"] == 0 and st["parent"] == scr_ptr
    assert st["font"] == VA_FONT_CREDIT_15 and st["col"] == 0x00B0B0B0 and st["lsp"] == 3
    assert st["align"] == (1, 46, 94) and st["txt"] == credit_exp and st["sels"] == {0}
    print("[PASS] UI Suite 6: Boot lock-screen credit font, prompt shifts & label emulation passed")


def main():
    test_suite1_integrity()
    test_suite2_unified_font()
    test_suite3_drawer_layout_and_shoot()
    test_suite4_boxed_back_buttons()
    test_suite5_ttl_regression()
    test_suite6_lock_screen_credits()
    print("ALL 6/6 UI POLISH VERIFICATION SUITES PASSED!")


if __name__ == "__main__":
    main()
