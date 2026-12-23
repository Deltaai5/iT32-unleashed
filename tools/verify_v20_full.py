#!/usr/bin/env python3
"""
Verification suite for Stage 4: beta/v2.0_full/iT32_V1.18.bin
  Suite 1: Binary integrity, MD5, SRAM ceiling, 0 B X5 diff vs Stage 3, protected zones,
           free Flash (0x080AA800..0x080ABFFF), and exact VA_FONT_UNDO_ICON ABI & horizontal-mirror check.
  Suite 2: `0x080230F8` HOLD gate (blocks 0x09 & 0x19), `0x09` TEST isolation (no shutter_pending),
           `0x19` shutter capture, and all-6-parameter Capture/Restore round-trip (Mode, M pwr + clamp,
           TTL FEC, Zoom, Modlamp On/Off & Brightness).
  Suite 3: Full symmetric 2-slot Undo/Redo state machine emulation:
           - Flow A (post-shot): Shot1(A) -> Shot2(B) -> Burst(B) -> Undo(A) -> Redo(B) -> Undo(A) -> Shot3(C) evicts A.
           - Flow B (pre-shot tweak): Shot2(B) -> tweak(C) -> Undo(B) -> Redo(C) -> Undo(B).
"""
import hashlib
import os
import re
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v20_full as p
from verify_v20_solo_lock import MiniThumbM4

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

SRC_ORIG = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20L = os.path.join(ROOT, "beta", "v2.0_solo_lock", "iT32_V1.18.bin")
BIN_OUT  = os.path.join(ROOT, "beta", "v2.0_full", "iT32_V1.18.bin")

CANON_FEC = [0x18, 0x15, 0x13, 0x10, 0x0D, 0x0B, 0x08, 0x05, 0x03, 0x00,
             0xFD, 0xFB, 0xF8, 0xF5, 0xF3, 0xF0, 0xED, 0xEB, 0xE8]


def suite1(orig: bytes, prev: bytes, cur: bytes):
    assert len(cur) == TOTAL_SIZE
    assert hashlib.md5(cur[:BODY_SIZE]).digest() == cur[BODY_SIZE:BODY_SIZE + 16]
    assert struct.unpack_from("<I", cur, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78
    assert cur[:0x280] == orig[:0x280]
    assert cur[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]
    assert cur[0x0E1010:] == orig[0x0E1010:]
    assert cur[0x0B0000:0x0E1000] == prev[0x0B0000:0x0E1000], "X5 region changed vs Stage 3!"
    assert cur[0x080AA800 - FLASH_BASE:0x080AC000 - FLASH_BASE] == b"\xFF" * 0x1800, "Free Flash after Stage 4 dirty!"

    # Assert ZERO calls to LV_STYLE_OPA (0x0804FE4C) across Stages 2..4 (0x080A6C00..0x080AA800)
    for i in range(0x080A6C00 - FLASH_BASE, 0x080AA800 - FLASH_BASE, 2):
        hw1, hw2 = struct.unpack_from("<HH", cur, i)
        if (hw1 & 0xF800) == 0xF000 and ((hw2 & 0xD000) == 0xD000 or (hw2 & 0xD000) == 0x9000):
            S = (hw1 >> 10) & 1; J1 = (hw2 >> 13) & 1; J2 = (hw2 >> 11) & 1
            I1 = ~(J1 ^ S) & 1; I2 = ~(J2 ^ S) & 1
            imm = (S << 24) | (I1 << 23) | (I2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
            if S: imm -= (1 << 25)
            tgt = FLASH_BASE + i + 4 + imm
            assert tgt != 0x0804FE4C, f"Found forbidden LV_STYLE_OPA call @ 0x{FLASH_BASE+i:08x}!"

    # Verify Stage 3 -> Stage 4 poll chain & slider r0 preservation hook intact
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    for va, exp_tgt in [
        (0x080A7DE6, 0x080A8500),
        (0x080A855E, p.VA_STUB_POLL_FULL),
        (0x080A8566, p.VA_STUB_POLL_FULL),
        (0x080A9C4C, p.FN_MAIN_POLL_ORIG),
        (0x080230F8, p.VA_STUB_RF_D5_HOOK),
        (0x08030C38, p.VA_STUB_RF_HSS_HOOK),
        (0x08030CBC, p.VA_STUB_RF_D5_ALT_HOOK),
    ]:
        ins = next(md.disasm(cur[va - FLASH_BASE:va - FLASH_BASE + 4], va))
        assert ins.mnemonic == "b.w" and int(ins.op_str.lstrip("#"), 0) == exp_tgt, \
            f"Bad hook @ 0x{va:08x}: {ins.mnemonic} {ins.op_str} (exp 0x{exp_tgt:08x})"
    ins_drw = next(md.disasm(cur[0x080A7B3E - FLASH_BASE:0x080A7B3E - FLASH_BASE + 4], 0x080A7B3E))
    assert ins_drw.mnemonic == "bl" and int(ins_drw.op_str.lstrip("#"), 0) == p.VA_HELPER_INIT_UNDO_SLOT, \
        f"Bad drawer hook @ 0x080A7B3E: {ins_drw.mnemonic} {ins_drw.op_str}"

    # Verify VA_FONT_UNDO_ICON exact ABI & horizontal mirror bitmap
    foff = p.VA_FONT_UNDO_ICON - FLASH_BASE
    fw = struct.unpack_from("<8I", cur, foff)
    assert fw[0] == p.VA_FONT_GET_DSC and fw[1] == p.VA_FONT_GET_BMP
    assert fw[2] == 21 and fw[4] == p.VA_FONT_UNDO_ICON + 0x20
    dw = struct.unpack_from("<8I", cur, foff + 0x20)
    assert dw[4] == 0x08010000 and dw[5] == 0  # bpp=4, cmap_num=1, cache=NULL
    cw = struct.unpack_from("<5I", cur, foff + 0x40)
    assert cw[0] == 0xE692 and cw[1] == 0x00010002 and cw[4] == 0x00020000
    g1 = struct.unpack_from("<IIHHHH", cur, foff + 0x54 + 16)
    g2 = struct.unpack_from("<IIHHHH", cur, foff + 0x54 + 32)
    assert g1 == (0, 25 * 16, 25, 21, 0, 0)
    assert g2 == (264, 25 * 16, 25, 21, 0, 0)
    bmp_off = foff + 0x54 + 0x30
    u_bmp = cur[bmp_off:bmp_off + 263]
    r_bmp = cur[bmp_off + 264:bmp_off + 264 + 263]
    for y in range(21):
        for x in range(25):
            iu = y * 25 + x
            ir = y * 25 + (24 - x)
            vu = (u_bmp[iu // 2] >> 4) if (iu % 2 == 0) else (u_bmp[iu // 2] & 0xF)
            vr = (r_bmp[ir // 2] >> 4) if (ir % 2 == 0) else (r_bmp[ir // 2] & 0xF)
            assert vu == vr, f"Mirror mismatch at ({x},{y}): {vu} != {vr}"

    # Emulate firmware's actual lv_font_get_glyph_dsc_fmt_txt (0x08047A94) & bitmap (0x08047998)
    def emu_font(start_va, r0, r1=0, r2=0, r3=0, out_mem=None):
        md_f = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        regs = [r0, r1, r2, r3] + [0] * 12
        regs[13] = 0x2001F000
        STOP = 0xDEADBEE0
        regs[14] = STOP | 1
        mem = {} if out_mem is None else out_mem
        n = z = c = v = 0
        it_queue = []

        def r8(a):
            a &= 0xFFFFFFFF
            return cur[a - FLASH_BASE] if FLASH_BASE <= a < FLASH_BASE + len(cur) else mem.get(a, 0)
        def w8(a, val): mem[a & 0xFFFFFFFF] = val & 0xFF
        def r16(a): return r8(a) | (r8(a + 1) << 8)
        def w16(a, val): w8(a, val); w8(a + 1, val >> 8)
        def r32(a): return sum(r8(a + i) << (8 * i) for i in range(4))
        def w32(a, val):
            for i in range(4): w8(a + i, val >> (8 * i))
        def ri(s):
            s = s.strip()
            return {"sp": 13, "lr": 14, "pc": 15, "ip": 12, "sb": 9, "sl": 10, "fp": 11}.get(s) if s in ("sp","lr","pc","ip","sb","sl","fp") else int(s[1:])
        def cc_ok(cc):
            return {"eq": z==1,"ne": z==0,"cs": c==1,"hs": c==1,"cc": c==0,"lo": c==0,"hi": c==1 and z==0,"ls": c==0 or z==1}[cc]
        def set_nz(val):
            nonlocal n, z
            val &= 0xFFFFFFFF; n = (val >> 31) & 1; z = 1 if val == 0 else 0
        def set_sub(a, b):
            nonlocal c, v
            a &= 0xFFFFFFFF; b &= 0xFFFFFFFF
            res = (a - b) & 0xFFFFFFFF; set_nz(res)
            c = 1 if a >= b else 0
            v = 1 if ((a ^ b) & (a ^ res) & 0x80000000) else 0
            return res
        def parse_mem(mem_op, pc):
            ps = [x.strip() for x in mem_op.strip("[]").split(",")]
            base = ((pc + 4) & ~3) if ps[0] == "pc" else regs[ri(ps[0])]
            if len(ps) == 1: return base
            off = int(ps[1].lstrip("#"), 0) if ps[1].startswith("#") else regs[ri(ps[1])]
            if len(ps) == 3:
                sh = int(ps[2].split()[1].lstrip("#"), 0)
                off <<= sh
            return (base + off) & 0xFFFFFFFF
        def eval_rhs(tok):
            tok = tok.strip()
            return (int(tok.lstrip("#"), 0) & 0xFFFFFFFF) if tok.startswith("#") else regs[ri(tok)]

        pc = start_va & ~1
        for _ in range(500):
            if pc == STOP: return regs[0]
            ins = next(md_f.disasm(cur[pc - FLASH_BASE:pc - FLASH_BASE + 4], pc))
            m, op = ins.mnemonic, ins.op_str
            npc = pc + ins.size
            if m.startswith("it") and m[1:].strip("te") == "":
                base_cc = op.strip()
                inv = {"eq":"ne","ne":"eq","cs":"cc","cc":"cs","hs":"lo","lo":"hs","hi":"ls","ls":"hi"}[base_cc]
                it_queue = [base_cc if ch == "t" else inv for ch in m[1:]]
                pc = npc; continue
            if it_queue:
                cond_cc = it_queue.pop(0)
                # Strip trailing condition from mnemonic if present
                if m.endswith(cond_cc):
                    m = m[:-len(cond_cc)]
                    if m.endswith("."): m = m[:-1]
                if not cc_ok(cond_cc):
                    pc = npc; continue
            base_m = m.replace(".w", "")
            if base_m == "push":
                for r in reversed([ri(x) for x in op.strip("{}").split(",")]):
                    regs[13] -= 4; w32(regs[13], regs[r])
            elif base_m == "pop":
                for r in [ri(x) for x in op.strip("{}").split(",")]:
                    val = r32(regs[13]); regs[13] += 4
                    if r == 15: npc = val & ~1
                    else: regs[r] = val
            elif base_m in ("mov", "movs", "movw"):
                d, s = [x.strip() for x in op.split(",")]
                val = eval_rhs(s); regs[ri(d)] = val
                if base_m == "movs" and not it_queue: set_nz(val)
            elif base_m in ("add", "adds"):
                ps = [x.strip() for x in op.split(",")]
                if len(ps) == 2: d, a, b, sh = ps[0], ps[0], ps[1], 0
                elif len(ps) == 3: d, a, b, sh = ps[0], ps[1], ps[2], 0
                else: d, a, b, sh = ps[0], ps[1], ps[2], int(ps[3].split()[1].lstrip("#"), 0)
                val = (regs[ri(a)] + (eval_rhs(b) << sh)) & 0xFFFFFFFF
                regs[ri(d)] = val
                if base_m == "adds": set_nz(val)
            elif base_m in ("sub", "subs"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                regs[ri(d)] = set_sub(regs[ri(a)], eval_rhs(b)) if base_m == "subs" else ((regs[ri(a)] - eval_rhs(b)) & 0xFFFFFFFF)
            elif base_m == "mul":
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                regs[ri(d)] = (regs[ri(a)] * regs[ri(b)]) & 0xFFFFFFFF
            elif base_m in ("lsl", "lsls"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                val = (regs[ri(a)] << eval_rhs(b)) & 0xFFFFFFFF; regs[ri(d)] = val
                if base_m == "lsls": set_nz(val)
            elif base_m in ("lsr", "lsrs"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                val = (regs[ri(a)] >> eval_rhs(b)) & 0xFFFFFFFF; regs[ri(d)] = val
                if base_m == "lsrs": set_nz(val)
            elif base_m in ("asr", "asrs"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                av = regs[ri(a)]; av = av - 0x100000000 if av & 0x80000000 else av
                val = (av >> eval_rhs(b)) & 0xFFFFFFFF; regs[ri(d)] = val
            elif base_m == "ubfx":
                d, rn, lsb, width = [x.strip() for x in op.split(",")]
                regs[ri(d)] = (regs[ri(rn)] >> eval_rhs(lsb)) & ((1 << eval_rhs(width)) - 1)
            elif base_m == "bfi":
                d, rn, lsb, width = [x.strip() for x in op.split(",")]
                l, w = eval_rhs(lsb), eval_rhs(width); mask = ((1 << w) - 1) << l
                regs[ri(d)] = (regs[ri(d)] & ~mask) | ((regs[ri(rn)] << l) & mask)
            elif base_m == "bic":
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                regs[ri(d)] = (regs[ri(a)] & ~eval_rhs(b)) & 0xFFFFFFFF
            elif base_m == "uxth":
                d, s = [x.strip() for x in op.split(",")]
                regs[ri(d)] = regs[ri(s)] & 0xFFFF
            elif base_m == "cmp":
                a, b = [x.strip() for x in op.split(",")]
                set_sub(regs[ri(a)], eval_rhs(b))
            elif base_m == "tst":
                a, b = [x.strip() for x in op.split(",")]
                set_nz(regs[ri(a)] & eval_rhs(b))
            elif base_m == "cbz":
                rn, tgt = [x.strip() for x in op.split(",")]
                if regs[ri(rn)] == 0: npc = int(tgt.lstrip("#"), 0) & ~1
            elif base_m in ("ldr", "ldrh", "ldrb"):
                d, mo = [x.strip() for x in op.split(",", 1)]
                addr = parse_mem(mo, pc)
                regs[ri(d)] = r32(addr) if base_m == "ldr" else (r16(addr) if base_m == "ldrh" else r8(addr))
            elif base_m in ("str", "strh", "strb"):
                s, mo = [x.strip() for x in op.split(",", 1)]
                addr = parse_mem(mo, pc)
                if base_m == "str": w32(addr, regs[ri(s)])
                elif base_m == "strh": w16(addr, regs[ri(s)])
                else: w8(addr, regs[ri(s)])
            elif base_m == "b":
                npc = int(op.lstrip("#"), 0) & ~1
            elif base_m == "bl":
                regs[14] = (pc + ins.size) | 1; npc = int(op.lstrip("#"), 0) & ~1
            elif base_m == "bx":
                npc = regs[ri(op)] & ~1
            elif re.fullmatch(r"b(eq|ne|cs|hs|cc|lo|hi|ls)", base_m):
                if cc_ok(base_m[1:]): npc = int(op.lstrip("#"), 0) & ~1
            else:
                raise RuntimeError(f"FontEmu unsupported @ 0x{pc:08x}: {m} {op}")
            pc = npc
        raise RuntimeError("FontEmu max steps")

    for cp, exp_bmp in [(0xE692, 0x080A90A4), (0xE693, 0x080A91AC)]:
        fmem = {}
        ret = emu_font(0x08047A94, p.VA_FONT_UNDO_ICON, 0x20010000, cp, 0, fmem)
        assert ret == 1, f"get_glyph_dsc failed for 0x{cp:04X}: ret={ret}"
        adv_w, box_w, box_h, ofs_x, ofs_y, bpp_byte = struct.unpack("<HHHhhB", bytes(fmem.get(0x20010004 + i, 0) for i in range(11)))
        assert (adv_w, box_w, box_h, ofs_x, ofs_y) == (25, 25, 21, 0, 0), f"Bad metrics for 0x{cp:04X}: {(adv_w, box_w, box_h, ofs_x, ofs_y)}"
        assert (bpp_byte & 0x0F) == 4 and (bpp_byte & 0x10) == 0, f"Bad bpp/placeholder for 0x{cp:04X}: 0x{bpp_byte:02x}"
        bmp = emu_font(0x08047998, p.VA_FONT_UNDO_ICON, cp)
        assert bmp == exp_bmp, f"Bad bmp ptr for 0x{cp:04X}: 0x{bmp:08x} != 0x{exp_bmp:08x}"

    print("[PASS] Suite 1: integrity, MD5, SRAM ceiling, 0B X5 diff, 0 LV_STYLE_OPA, poll chain, real LVGL font emu")


def make_sim(cur: bytes):
    e = MiniThumbM4(cur, FLASH_BASE)
    e.w8(p.RAM_SYS_MODE, 3)
    e.w8(p.RAM_BRAND, 1)  # Canon (A..E)
    e.w8(p.RAM_D5_FLAG + 1, 0)
    e.w32(p.SRAM_SYS_FLAGS, 0)
    e.w32(p.SRAM_UNDO_BTN, 0)
    for i, v in enumerate(CANON_FEC):
        e.w8(p.RAM_FEC_TABLE + i, v)
    rf_log = []
    e.hooks[p.FN_RF_SEND_A9] = lambda em: rf_log.append((em.regs[0], em.regs[1], em.regs[2]))
    e.hooks[p.VA_V18_GET_MIN_PWR] = lambda em: em.regs.__setitem__(0, 0x50)
    e.hooks[p.VA_V18_UPD_VAL] = lambda em: None
    e.hooks[p.VA_V20_SET_SOLO] = lambda em: em.w32(p.SRAM_SYS_FLAGS, em.r32(p.SRAM_SYS_FLAGS) & ~7)
    e.hooks[p.FN_TX_BAR_REDRAW] = lambda em: None
    e.hooks[p.FN_TX_SLIDER_REFRESH] = lambda em: None
    e.hooks[p.FN_TX_SYNC_STATE] = lambda em: None
    e.hooks[p.VA_V17_SYNC_GRP_LBL] = lambda em: None
    e.hooks[p.VA_HELPER_SYNC_BTN] = lambda em: None
    e.hooks[p.FN_MAIN_POLL_ORIG] = lambda em: None
    e.hooks[p.FN_LV_EVT_GET_CODE] = lambda em: em.regs.__setitem__(0, 4)
    return e, rf_log


def write_state(e: MiniThumbM4, state):
    for g, (mode, mpwr, fec_idx, zoom, mod_on, mod_br) in enumerate(state):
        e.w8(p.RAM_GRP_MODE + g, mode)
        e.w8(p.RAM_GRP_M_PWR + g, mpwr)
        e.w8(p.RAM_GRP_TTL_FEC + g, CANON_FEC[fec_idx])
        e.w8(p.SRAM_GRP_ZOOM + g, zoom)
        e.w8(p.SRAM_MODLAMP_ON + g, mod_on)
        e.w8(p.SRAM_MODLAMP_BRIGHT + g, mod_br)


def read_state(e: MiniThumbM4):
    out = []
    for g in range(5):
        fec_b = e.r8(p.RAM_GRP_TTL_FEC + g)
        fec_idx = CANON_FEC.index(fec_b)
        out.append((
            e.r8(p.RAM_GRP_MODE + g),
            e.r8(p.RAM_GRP_M_PWR + g),
            fec_idx,
            e.r8(p.SRAM_GRP_ZOOM + g),
            e.r8(p.SRAM_MODLAMP_ON + g),
            e.r8(p.SRAM_MODLAMP_BRIGHT + g),
        ))
    return out


def suite2(cur: bytes):
    e, rf_log = make_sim(cur)

    # A) 0x080230F8 HOLD gate & 0x09 vs 0x19/0x21/0x29 isolation
    e.w32(p.SRAM_SYS_FLAGS, 6)  # HOLD
    for code in (0x09, 0x19, 0x21, 0x29):
        e.run(p.VA_STUB_RF_D5_HOOK, r0=code, stop_addrs={0x080230FC})
        assert (e.regs[15] & ~1) != 0x080230FC, f"HOLD failed to block 0x{code:02x}!"
    assert (e.r32(p.SRAM_SYS_FLAGS) & 0x400) == 0

    for code, expect_pend in [(0x09, 0), (0x19, 0x400), (0x21, 0x400), (0x29, 0x400)]:
        e.w32(p.SRAM_SYS_FLAGS, 1)  # Solo-A
        e.run(p.VA_STUB_RF_D5_HOOK, r0=code, stop_addrs={0x080230FC})
        assert (e.regs[15] & ~1) == 0x080230FC
        assert (e.r32(p.SRAM_SYS_FLAGS) & 0x400) == expect_pend, f"0x{code:02x} shutter_pending mismatch!"

    # A2) 0x08030C38 (HSS/sync fire) & 0x08030CBC (alt D5 fire)
    for hook_va, resume_va in [(p.VA_STUB_RF_HSS_HOOK, 0x08030C3E), (p.VA_STUB_RF_D5_ALT_HOOK, 0x08030CC2)]:
        e.hooks[0x08022454] = lambda em: None
        e.w32(p.SRAM_SYS_FLAGS, 6)
        e.run(hook_va, stop_addrs={resume_va})
        assert (e.regs[15] & ~1) != resume_va, f"HOLD failed to block 0x{hook_va:08x}!"
        assert (e.r32(p.SRAM_SYS_FLAGS) & 0x400) == 0
        e.w32(p.SRAM_SYS_FLAGS, 0)
        e.run(hook_va, stop_addrs={resume_va})
        assert (e.regs[15] & ~1) == resume_va, f"0x{hook_va:08x} failed to resume!"
        assert (e.r32(p.SRAM_SYS_FLAGS) & 0x400) == 0x400, f"0x{hook_va:08x} failed to set shutter_pending!"

    # Slider r0 preservation check (Stage 2 fix intact through Stage 4)
    e.w8(p.RAM_SYS_MODE, 3); e.w8(0x20000DA4, 0); e.w8(p.RAM_GRP_MODE, 1)
    e.w32(p.SRAM_SYS_FLAGS, 0)
    e.regs[8] = 0x20000DA4; e.regs[9] = p.RAM_GRP_MODE
    e.run(0x080A7FD0, r0=0x37)
    assert e.regs[0] == 0x37 and e.regs[1] == 0 and e.regs[2] == 1, f"Slider r0 clobbered: {e.regs[0]:#x}"

    # B) All-6-parameter Capture / Restore round-trip (with M clamp test!)
    st_a = [
        (0, 0x12, 3,  1, 1, 8),   # A: TTL +2.0, zoom 20mm, mod ON br=8
        (1, 0x3C, 9,  5, 0, 4),   # B: M 0x3C, zoom 50mm, mod OFF br=4
        (2, 0x55, 15, 10, 1, 10), # C: OFF, M 0x55 (clamped to 0x50!), zoom 200mm, mod ON br=10
        (0, 0x05, 0,  2, 1, 1),   # D: TTL +3.0, zoom 24mm, mod ON br=1
        (1, 0x20, 18, 0, 0, 0),   # E: M 0x20, TTL -3.0, zoom --, mod OFF br=0
    ]
    write_state(e, st_a)
    e.run(p.VA_HELPER_CAPTURE, r0=p.SRAM_UNDO_SLOT0)
    # Wipe RAM
    write_state(e, [(2, 0, 9, 0, 0, 0)] * 5)
    rf_log.clear()
    e.w32(p.SRAM_SYS_FLAGS, 0x101)  # undo_valid=1, solo=1
    e.run(p.VA_HELPER_RESTORE, r0=p.SRAM_UNDO_SLOT0)
    got = read_state(e)
    exp = list(st_a)
    exp[2] = (2, 0x50, 15, 10, 1, 10)  # clamped by VA_V18_GET_MIN_PWR=0x50
    assert got == exp, f"Round-trip mismatch:\n got={got}\n exp={exp}"
    assert (e.r32(p.SRAM_SYS_FLAGS) & 7) == 0, "Restore should reset Solo to OFF!"
    assert e.r8(p.RAM_EEPROM_MGR + 4) == 1
    assert any(cmd == 0xD3 for _, cmd, _ in rf_log)
    assert any(cmd == 0xD1 for _, cmd, _ in rf_log)
    assert any(cmd == 0xB2 for _, cmd, _ in rf_log)
    print("[PASS] Suite 2: 0x080230F8/0x08030C38/0x08030CBC HOLD+trigger gates, slider r0, all-6-param round-trip")


def suite3(cur: bytes):
    A = [(0, 0x10, 9, 1, 0, 0)] * 5
    B = [(1, 0x25, 5, 3, 1, 6)] * 5
    C = [(1, 0x40, 12, 7, 1, 9)] * 5

    # ---- Flow A: Shot1(A) -> Shot2(B) -> Burst(B) -> Undo(A) -> Redo(B) -> Undo(A) -> Shot3(C) ----
    e, _ = make_sim(cur)
    write_state(e, A)
    e.w32(p.SRAM_SYS_FLAGS, 0x400)
    e.run(p.VA_STUB_POLL_FULL, stop_addrs={p.FN_MAIN_POLL_ORIG})
    assert (e.r32(p.SRAM_SYS_FLAGS) & 0x100) == 0x100

    write_state(e, B)
    e.w32(p.SRAM_SYS_FLAGS, e.r32(p.SRAM_SYS_FLAGS) | 0x400)
    e.run(p.VA_STUB_POLL_FULL, stop_addrs={p.FN_MAIN_POLL_ORIG})

    # Burst duplicate B must NOT evict A!
    e.w32(p.SRAM_SYS_FLAGS, e.r32(p.SRAM_SYS_FLAGS) | 0x400)
    e.run(p.VA_STUB_POLL_FULL, stop_addrs={p.FN_MAIN_POLL_ORIG})

    e.run(p.VA_CB_UNDO_BTN)  # Undo -> A
    assert read_state(e) == A and (e.r32(p.SRAM_SYS_FLAGS) & 0x200) == 0x200
    e.run(p.VA_CB_UNDO_BTN)  # Redo -> B
    assert read_state(e) == B and (e.r32(p.SRAM_SYS_FLAGS) & 0x200) == 0
    e.run(p.VA_CB_UNDO_BTN)  # Undo -> A
    assert read_state(e) == A and (e.r32(p.SRAM_SYS_FLAGS) & 0x200) == 0x200

    # Shot 3 (C) evicts A -> Slot0=B, Slot1=C, undo_is_redo=0
    write_state(e, C)
    e.w32(p.SRAM_SYS_FLAGS, e.r32(p.SRAM_SYS_FLAGS) | 0x400)
    e.run(p.VA_STUB_POLL_FULL, stop_addrs={p.FN_MAIN_POLL_ORIG})
    assert (e.r32(p.SRAM_SYS_FLAGS) & 0x200) == 0
    e.run(p.VA_CB_UNDO_BTN)  # Undo -> B (NOT A!)
    assert read_state(e) == B

    # ---- Flow B: Pre-shot tweak: Shot(B) -> tweak to C -> Undo(B) -> Redo(C) -> Undo(B) ----
    e, _ = make_sim(cur)
    write_state(e, B)
    e.w32(p.SRAM_SYS_FLAGS, 0x400)
    e.run(p.VA_STUB_POLL_FULL, stop_addrs={p.FN_MAIN_POLL_ORIG})

    write_state(e, C)  # unsaved tweak before shutter!
    e.run(p.VA_CB_UNDO_BTN)  # Undo -> B (saves C in Slot1!)
    assert read_state(e) == B and (e.r32(p.SRAM_SYS_FLAGS) & 0x200) == 0x200
    e.run(p.VA_CB_UNDO_BTN)  # Redo -> C
    assert read_state(e) == C and (e.r32(p.SRAM_SYS_FLAGS) & 0x200) == 0
    e.run(p.VA_CB_UNDO_BTN)  # Undo -> B
    assert read_state(e) == B

    # ---- Negative test: non-CLICKED event (code=1 PRESSED) must be ignored ----
    e.hooks[p.FN_LV_EVT_GET_CODE] = lambda em: em.regs.__setitem__(0, 1)
    before = read_state(e)
    before_flags = e.r32(p.SRAM_SYS_FLAGS)
    e.run(p.VA_CB_UNDO_BTN)
    assert read_state(e) == before and e.r32(p.SRAM_SYS_FLAGS) == before_flags, "PRESSED event must be ignored!"
    e.hooks[p.FN_LV_EVT_GET_CODE] = lambda em: em.regs.__setitem__(0, 4)

    # ---- Real HELPER_INIT_UNDO_SLOT & HELPER_SYNC_UNDO_BTN (drawer Row 3 right) ----
    eb = MiniThumbM4(cur, FLASH_BASE)
    btn_ptr, icon_ptr, txt_ptr = 0x20006100, 0x20006140, 0x20006180
    lbl_seq = [icon_ptr, txt_ptr]
    evt_args, lbl_parents, texts, txt_cols, bg_cols, brd_cols, fonts, aligns, misc_calls, add_flags = (
        [], [], [], [], [], [], [], [], [], []
    )
    eb.hooks[p.FN_LV_OBJ_IS_VALID] = lambda em: em.regs.__setitem__(0, 1)
    eb.hooks[p.FN_LV_OBJ_ADD_FLAG] = lambda em: add_flags.append((em.regs[0], em.regs[1]))
    eb.hooks[p.FN_LV_OBJ_ADD_EVT] = lambda em: evt_args.append((em.regs[0], em.regs[1], em.regs[2], em.regs[3]))
    eb.hooks[p.FN_LV_LABEL_CREATE] = lambda em: (lbl_parents.append(em.regs[0]), em.regs.__setitem__(0, lbl_seq.pop(0)))
    eb.hooks[p.FN_LV_SET_TEXT_FONT] = lambda em: fonts.append((em.regs[0], em.regs[1], em.regs[2]))
    eb.hooks[p.FN_LV_SET_TEXT_OPA] = lambda em: misc_calls.append(("text_opa", em.regs[0], em.regs[1], em.regs[2]))
    eb.hooks[p.FN_LV_SET_TEXT_ALIGN] = lambda em: misc_calls.append(("text_align", em.regs[0], em.regs[1], em.regs[2]))
    eb.hooks[p.FN_LV_OBJ_ALIGN] = lambda em: aligns.append((em.regs[0], em.regs[1], em.regs[2], em.regs[3]))
    eb.hooks[p.FN_LV_OBJ_GET_CHILD] = lambda em: em.regs.__setitem__(0, icon_ptr if em.regs[1] == 0 else txt_ptr)
    eb.hooks[p.FN_LV_LABEL_SET_TEXT] = lambda em: texts.append((em.regs[0], em.r_cstr(em.regs[1])))
    eb.hooks[p.FN_LV_COLOR_HEX] = lambda em: None
    eb.hooks[p.FN_LV_SET_BG_COLOR] = lambda em: bg_cols.append((em.regs[0], em.regs[1], em.regs[2]))
    eb.hooks[p.FN_LV_SET_BORDER_COL] = lambda em: brd_cols.append((em.regs[0], em.regs[1], em.regs[2]))
    eb.hooks[p.FN_LV_SET_TEXT_COL] = lambda em: txt_cols.append((em.regs[0], em.regs[1], em.regs[2]))

    # Drawer closed (SRAM_UNDO_BTN == 0): SYNC must be a complete no-op (zero LVGL calls!)
    eb.w32(p.SRAM_UNDO_BTN, 0)
    eb.w32(p.SRAM_SYS_FLAGS, 0x100)
    eb.run(p.VA_HELPER_SYNC_BTN)
    assert texts == [] and bg_cols == [] and txt_cols == []

    # Open drawer with undo_valid=0 -> INIT creates 2 labels & paints Disabled state
    eb.w32(p.SRAM_SYS_FLAGS, 0)
    eb.run(p.VA_HELPER_INIT_UNDO_SLOT, r0=btn_ptr)
    assert eb.r32(p.SRAM_UNDO_BTN) == btn_ptr
    assert add_flags == [(btn_ptr, 2)]
    assert evt_args == [(btn_ptr, p.VA_CB_UNDO_BTN | 1, 0, 0)]
    assert lbl_parents == [btn_ptr, btn_ptr]
    assert fonts == [(icon_ptr, p.VA_FONT_UNDO_ICON, 0), (txt_ptr, p.VA_FONT_STOCK_24, 0)]
    assert aligns == [(icon_ptr, 7, 24, 0), (txt_ptr, 7, 58, 0)]
    assert misc_calls == [
        ("text_opa", icon_ptr, 0xFF, 0), ("text_align", icon_ptr, 2, 0),
        ("text_opa", txt_ptr, 0xFF, 0), ("text_align", txt_ptr, 2, 0),
    ]
    assert texts[-2:] == [(icon_ptr, "\uE692"), (txt_ptr, "Undo")]
    assert bg_cols[-1] == (btn_ptr, 0x001A1A1A, 0)
    assert brd_cols[-1] == (btn_ptr, 0x00282828, 0)
    assert txt_cols[-2:] == [(icon_ptr, 0x00555555, 0), (txt_ptr, 0x00555555, 0)]

    # Undo ready (bit 8=1, bit 9=0)
    eb.w32(p.SRAM_SYS_FLAGS, 0x100)
    eb.run(p.VA_HELPER_SYNC_BTN)
    assert texts[-2:] == [(icon_ptr, "\uE692"), (txt_ptr, "Undo")]
    assert bg_cols[-1] == (btn_ptr, 0x00242424, 0)
    assert brd_cols[-1] == (btn_ptr, 0x003A3A3A, 0)
    assert txt_cols[-2:] == [(icon_ptr, 0x00FFFFFF, 0), (txt_ptr, 0x00FFFFFF, 0)]

    # Redo ready (bit 8=1, bit 9=1)
    eb.w32(p.SRAM_SYS_FLAGS, 0x300)
    eb.run(p.VA_HELPER_SYNC_BTN)
    assert texts[-2:] == [(icon_ptr, "\uE693"), (txt_ptr, "Redo")]
    assert bg_cols[-1] == (btn_ptr, 0x003D2B00, 0)
    assert brd_cols[-1] == (btn_ptr, 0x00FFAA00, 0)
    assert txt_cols[-2:] == [(icon_ptr, 0x00FFAA00, 0), (txt_ptr, 0x00FFAA00, 0)]

    # Poll clears stale SRAM_UNDO_BTN when drawer is closed (SRAM_DRAWER_BG == 0)
    e.w32(p.SRAM_DRAWER_BG, 0)
    e.w32(p.SRAM_UNDO_BTN, 0x20006100)
    e.w32(p.SRAM_SYS_FLAGS, 0x100)
    e.run(p.VA_STUB_POLL_FULL, stop_addrs={p.FN_MAIN_POLL_ORIG})
    assert e.r32(p.SRAM_UNDO_BTN) == 0, "POLL_FULL must clear SRAM_UNDO_BTN when drawer_bg == 0!"

    # Keep SRAM_UNDO_BTN clear in teardown too

    # ---- Teardown clears SRAM_UNDO_BTN ----
    e.w32(p.SRAM_UNDO_BTN, 0x20007777)
    e.hooks[p.VA_V181_BAR_PRE_CLR] = lambda em: None
    e.run(p.VA_STUB_BAR_CLR_FULL, stop_addrs={p.VA_V181_BAR_PRE_CLR})
    assert e.r32(p.SRAM_UNDO_BTN) == 0

    print("[PASS] Suite 3: post-shot & pre-shot Undo/Redo flows, burst dedup, eviction, teardown")


def main():
    orig = open(SRC_ORIG, "rb").read()
    prev = open(SRC_V20L, "rb").read()
    cur = open(BIN_OUT, "rb").read()
    suite1(orig, prev, cur)
    suite2(cur)
    suite3(cur)
    print(f"ALL 3 SUITES PASSED — Body MD5: {hashlib.md5(cur[:BODY_SIZE]).hexdigest()}")


if __name__ == "__main__":
    main()
