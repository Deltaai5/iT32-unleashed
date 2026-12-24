#!/usr/bin/env python3
"""
Verification suite for Stage 6: beta/v2.0_rollcall/iT32_V1.18.bin
  Suite 1: Binary integrity, MD5, SRAM ceiling, 0 B X5 diff vs v2.0_beep, protected zones,
           free Flash (0x080AA984..0x080ABFFF), hooks (0x080A7B7C, 0x080A9C4C), zero
           LV_STYLE_OPA (0x0804FE4C) calls, and fixed-stride string tables.
  Suite 2: Drawer build (`STUB_DRAWER_BUILD_ROLL`) verifying spacer at y=286 created FIRST,
           `roll_btn` (298x60 @ (12, 220)) as LAST child of `drawer_scroll`, `"Roll Call"` label,
           `selector=0`, and r4..r9 preserved.
  Suite 3: Full 5-group Roll Call timing & behavior on Canon (A..E, with C=OFF kept displayed
           for full 1.0s without firing) AND non-Canon (M, A..D), plus 16-bit tick wrap-around
           (0xFF00 -> 0x0100 -> ...) and zero 0xD4 RF calls (buzzer follows group setting).
  Suite 4: Touch state machine & abort paths — short tap ignored, LONG_PRESSED->PRESS_LOST
           cancels, LONG_PRESSED->RELEASED starts, PRESSED mid-run aborts & enters ABORT_WAIT
           (ignoring LONG_PRESSED until RELEASED), drawer close auto-aborts and restores saved_solo.
"""

import hashlib
import os
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v20_rollcall as p
from verify_v20_solo_lock import MiniThumbM4

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

SRC_ORIG = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20B = os.path.join(ROOT, "beta", "v2.0_beep", "iT32_V1.18.bin")
BIN_OUT  = os.path.join(ROOT, "beta", "v2.0_rollcall", "iT32_V1.18.bin")

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


class RollThumbM4(MiniThumbM4):
    """Extends MiniThumbM4 with ldrh, strh, uxth for 16-bit wrap-safe tick logic."""
    def r16(self, a):
        return self.r8(a) | (self.r8(a + 1) << 8)

    def w16(self, a, v):
        self.w8(a, v & 0xFF)
        self.w8(a + 1, (v >> 8) & 0xFF)

    def run(self, start_va, r0=None, r1=None, r2=None, r3=None, lr=None, stop_addrs=None, max_steps=10000):
        STOP = 0xDEADBEE0
        stops = {STOP}
        if stop_addrs:
            stops |= {a & ~1 for a in stop_addrs}
        if r0 is not None: self.regs[0] = r0 & 0xFFFFFFFF
        if r1 is not None: self.regs[1] = r1 & 0xFFFFFFFF
        if r2 is not None: self.regs[2] = r2 & 0xFFFFFFFF
        if r3 is not None: self.regs[3] = r3 & 0xFFFFFFFF
        self.regs[14] = (lr & 0xFFFFFFFF) if lr is not None else (STOP | 1)
        pc = start_va & ~1
        for _ in range(max_steps):
            self.regs[15] = pc
            if pc in stops:
                if pc in self.hooks:
                    self.hooks[pc](self)
                return
            if pc in self.hooks:
                prev_pc = pc
                self.hooks[pc](self)
                pc = (self.regs[15] & ~1) if (self.regs[15] & ~1) != prev_pc else (self.regs[14] & ~1)
                continue
            off = pc - self.base
            ins = next(md.disasm(self.img[off:off + 4], pc))
            m, op = ins.mnemonic, ins.op_str
            if m in ("ldrh", "ldrh.w"):
                d, mem_op = [x.strip() for x in op.split(",", 1)]
                ps = [x.strip() for x in mem_op.strip("[]").split(",")]
                addr = self.regs[self.ridx(ps[0])] + (self.val(ps[1]) if len(ps) > 1 else 0)
                self.regs[self.ridx(d)] = self.r16(addr)
                pc += ins.size
                continue
            if m in ("strh", "strh.w"):
                s, mem_op = [x.strip() for x in op.split(",", 1)]
                ps = [x.strip() for x in mem_op.strip("[]").split(",")]
                addr = self.regs[self.ridx(ps[0])] + (self.val(ps[1]) if len(ps) > 1 else 0)
                self.w16(addr, self.regs[self.ridx(s)])
                pc += ins.size
                continue
            if m == "uxth":
                d, s = [x.strip() for x in op.split(",")]
                self.regs[self.ridx(d)] = self.regs[self.ridx(s)] & 0xFFFF
                pc += ins.size
                continue
            # Delegate single instruction to MiniThumbM4
            saved_lr = self.regs[14]
            self._step_one(ins, pc)
            pc = self.regs[15]

        raise RuntimeError(f"max_steps exceeded at pc=0x{pc:08x}")

    def _step_one(self, ins, pc):
        m, op = ins.mnemonic, ins.op_str
        npc = pc + ins.size
        if m == "nop":
            pass
        elif m in ("push", "push.w"):
            for r in reversed([self.ridx(x) for x in op.strip("{}").split(",")]):
                self.regs[13] = (self.regs[13] - 4) & 0xFFFFFFFF
                self.w32(self.regs[13], self.regs[r])
        elif m in ("pop", "pop.w"):
            for r in [self.ridx(x) for x in op.strip("{}").split(",")]:
                v = self.r32(self.regs[13]); self.regs[13] = (self.regs[13] + 4) & 0xFFFFFFFF
                if r == 15: npc = v & ~1
                else: self.regs[r] = v
        elif m in ("movs", "mov", "mov.w", "movw"):
            d, s = [x.strip() for x in op.split(",")]
            v = self.val(s); self.regs[self.ridx(d)] = v
            if m == "movs": self.set_nz(v)
        elif m in ("mvn", "mvn.w", "mvns"):
            d, s = [x.strip() for x in op.split(",")]
            v = (~self.val(s)) & 0xFFFFFFFF; self.regs[self.ridx(d)] = v
            if m == "mvns": self.set_nz(v)
        elif m in ("ands", "and", "and.w"):
            ps = [x.strip() for x in op.split(",")]
            d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
            v = (self.val(a) & self.val(b)) & 0xFFFFFFFF; self.regs[self.ridx(d)] = v; self.set_nz(v)
        elif m in ("orrs", "orr", "orr.w"):
            ps = [x.strip() for x in op.split(",")]
            d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
            v = (self.val(a) | self.val(b)) & 0xFFFFFFFF; self.regs[self.ridx(d)] = v; self.set_nz(v)
        elif m in ("bics", "bic", "bic.w"):
            ps = [x.strip() for x in op.split(",")]
            d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
            v = (self.val(a) & (~self.val(b))) & 0xFFFFFFFF; self.regs[self.ridx(d)] = v; self.set_nz(v)
        elif m in ("tst", "tst.w"):
            a, b = [x.strip() for x in op.split(",")]
            self.set_nz(self.val(a) & self.val(b))
        elif m in ("adds", "add", "add.w"):
            ps = [x.strip() for x in op.split(",")]
            d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
            v = (self.val(a) + self.val(b)) & 0xFFFFFFFF; self.regs[self.ridx(d)] = v
            if m == "adds": self.set_nz(v)
        elif m in ("subs", "sub", "sub.w"):
            ps = [x.strip() for x in op.split(",")]
            d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
            av, bv = self.val(a), self.val(b)
            self.regs[self.ridx(d)] = self.set_sub(av, bv) if m == "subs" else ((av - bv) & 0xFFFFFFFF)
        elif m in ("lsls", "lsl.w"):
            ps = [x.strip() for x in op.split(",")]
            d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
            v = (self.val(a) << (self.val(b) & 0xFF)) & 0xFFFFFFFF; self.regs[self.ridx(d)] = v
            if m == "lsls": self.set_nz(v)
        elif m in ("lsrs", "lsr.w"):
            ps = [x.strip() for x in op.split(",")]
            d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
            v = (self.val(a) >> (self.val(b) & 0xFF)) & 0xFFFFFFFF; self.regs[self.ridx(d)] = v
            if m == "lsrs": self.set_nz(v)
        elif m in ("cmp", "cmp.w"):
            a, b = [x.strip() for x in op.split(",")]
            self.set_sub(self.val(a), self.val(b))
        elif m in ("ldr", "ldr.w", "ldrb", "ldrb.w"):
            d, mem_op = [x.strip() for x in op.split(",", 1)]
            ps = [x.strip() for x in mem_op.strip("[]").split(",")]
            if ps[0] == "pc":
                addr = ((pc + 4) & ~3) + (self.imm(ps[1]) if len(ps) > 1 else 0)
            elif len(ps) == 1:
                addr = self.regs[self.ridx(ps[0])]
            elif len(ps) == 2:
                addr = self.regs[self.ridx(ps[0])] + self.val(ps[1])
            else:
                sh = self.imm(ps[2].split()[1])
                addr = self.regs[self.ridx(ps[0])] + (self.regs[self.ridx(ps[1])] << sh)
            self.regs[self.ridx(d)] = self.r32(addr) if "ldrb" not in m else self.r8(addr)
        elif m in ("str", "str.w", "strb", "strb.w"):
            s, mem_op = [x.strip() for x in op.split(",", 1)]
            ps = [x.strip() for x in mem_op.strip("[]").split(",")]
            addr = self.regs[self.ridx(ps[0])] + (self.val(ps[1]) if len(ps) > 1 else 0)
            if "strb" in m: self.w8(addr, self.regs[self.ridx(s)])
            else: self.w32(addr, self.regs[self.ridx(s)])
        elif m in ("b", "b.w"):
            npc = self.imm(op) & ~1
        elif m == "bl":
            self.regs[14] = (pc + ins.size) | 1
            npc = self.imm(op) & ~1
        elif m == "bx":
            npc = self.regs[self.ridx(op)] & ~1
        elif m.startswith("b") and len(m) >= 3 and m[1:3] in ("eq","ne","cs","hs","cc","lo","hi","ls","lt","ge","gt","le"):
            if self.cond(m[1:3]):
                npc = self.imm(op) & ~1
        else:
            raise NotImplementedError(f"Unsupported insn @ 0x{pc:08x}: {m} {op}")
        self.regs[15] = npc


def dis_one(img: bytes, va: int):
    return next(md.disasm(img[va - FLASH_BASE:va - FLASH_BASE + 4], va))


def suite1(orig: bytes, prev: bytes, cur: bytes):
    assert len(cur) == TOTAL_SIZE
    assert hashlib.md5(cur[:BODY_SIZE]).digest() == cur[BODY_SIZE:BODY_SIZE + 16]
    assert struct.unpack_from("<I", cur, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78
    assert cur[:0x280] == orig[:0x280]
    assert cur[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]
    assert cur[0x0E1010:] == orig[0x0E1010:]
    assert cur[0x0A0000:BODY_SIZE] == prev[0x0A0000:BODY_SIZE], "X5 region changed vs v2.0_beep!"

    # Free Flash after Stage 6
    assert cur[0x080AA984 - FLASH_BASE:0x080AC000 - FLASH_BASE] == b"\xFF" * (0x080AC000 - 0x080AA984)

    # Zero LV_STYLE_OPA (0x0804FE4C) calls in Stages 2..6 (0x080A6C00..0x080AB000)
    for i in range(0x080A6C00 - FLASH_BASE, 0x080AB000 - FLASH_BASE, 2):
        hw1, hw2 = struct.unpack_from("<HH", cur, i)
        if (hw1 & 0xF800) == 0xF000 and ((hw2 & 0xD000) == 0xD000 or (hw2 & 0xD000) == 0x9000):
            S = (hw1 >> 10) & 1; J1 = (hw2 >> 13) & 1; J2 = (hw2 >> 11) & 1
            I1 = ~(J1 ^ S) & 1; I2 = ~(J2 ^ S) & 1
            imm = (S << 24) | (I1 << 23) | (I2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
            if S: imm -= (1 << 25)
            assert FLASH_BASE + i + 4 + imm != 0x0804FE4C, f"Forbidden LV_STYLE_OPA @ 0x{FLASH_BASE+i:08x}!"

    # Verify hooks
    for va, mnem, exp in [
        (0x080A7B7C, "bl",  p.VA_STUB_DRAWER_BUILD_ROLL),
        (0x080A9C4C, "b.w", p.VA_STUB_POLL_ROLL),
    ]:
        ins = dis_one(cur, va)
        assert ins.mnemonic == mnem and int(ins.op_str.lstrip("#"), 0) == exp, \
            f"Bad hook @ 0x{va:08x}: {ins.mnemonic} {ins.op_str}"

    # Verify string tables
    assert cur[p.VA_STR_ROLL_CALL - FLASH_BASE:p.VA_STR_ROLL_CALL - FLASH_BASE + 10] == b"Roll Call\x00"
    for g, ch in enumerate("ABCDE"):
        s = cur[p.VA_STR_ROLL_CANON - FLASH_BASE + g * 8:p.VA_STR_ROLL_CANON - FLASH_BASE + g * 8 + 7]
        assert s == f"Roll:{ch}\x00".encode()
    for g, ch in enumerate("MABCD"):
        s = cur[p.VA_STR_ROLL_OTHER - FLASH_BASE + g * 8:p.VA_STR_ROLL_OTHER - FLASH_BASE + g * 8 + 7]
        assert s == f"Roll:{ch}\x00".encode()

    print("[PASS] Suite 1: integrity, MD5, SRAM ceiling, 0B X5 diff, hooks, strings, zero LV_STYLE_OPA")


def make_env(cur: bytes):
    emu = RollThumbM4(cur)
    objects = {}
    events = []
    solo_calls = []
    flash_calls = []
    rf_calls = []
    evt_code = [0]
    next_obj = [0x10003000]

    def new_obj(parent):
        o = next_obj[0]; next_obj[0] += 0x40
        objects[o] = {"parent": parent, "children": [], "size": None, "align": None, "bg": None,
                      "bg_opa": None, "brd": None, "brd_w": None, "brd_opa": None, "rad": None,
                      "pad": None, "evt": None, "flags_clr": [], "flags_add": [], "text": None, "font": None}
        if parent in objects:
            objects[parent]["children"].append(o)
        return o

    scroll = new_obj(0x10001000)
    emu.w32(p.SRAM_DRAWER_SCROLL, scroll)
    emu.w32(p.SRAM_DRAWER_BG, 0x10001000)
    emu.w8(p.RAM_SYS_MODE, 3)

    emu.hooks = {
        p.VA_V20_SYNC_SOLO_BTN: lambda m: events.append(("sync_solo_btn",)),
        p.FN_LV_OBJ_CREATE: lambda m: setattr(m, "regs", [new_obj(m.regs[0])] + m.regs[1:]),
        p.FN_LV_OBJ_SET_SIZE: lambda m: objects[m.regs[0]].__setitem__("size", (m.regs[1], m.regs[2])),
        p.FN_LV_OBJ_ALIGN: lambda m: objects[m.regs[0]].__setitem__("align", (m.regs[1], m.regs[2], m.regs[3])),
        p.FN_LV_SET_BG_COLOR: lambda m: objects[m.regs[0]].__setitem__("bg", (m.regs[1], m.regs[2])),
        p.FN_LV_SET_BG_OPA: lambda m: objects[m.regs[0]].__setitem__("bg_opa", (m.regs[1], m.regs[2])),
        p.FN_LV_SET_BORDER_COL: lambda m: objects[m.regs[0]].__setitem__("brd", (m.regs[1], m.regs[2])),
        p.FN_LV_SET_BORDER_OPA: lambda m: objects[m.regs[0]].__setitem__("brd_opa", (m.regs[1], m.regs[2])),
        p.FN_LV_SET_BORDER_W: lambda m: objects[m.regs[0]].__setitem__("brd_w", (m.regs[1], m.regs[2])),
        p.FN_LV_SET_RADIUS: lambda m: objects[m.regs[0]].__setitem__("rad", (m.regs[1], m.regs[2])),
        p.FN_LV_SET_PAD_ALL: lambda m: objects[m.regs[0]].__setitem__("pad", (m.regs[1], m.regs[2])),
        p.FN_LV_COLOR_HEX: lambda m: None,
        p.FN_LV_OBJ_CLR_FLAG: lambda m: objects[m.regs[0]]["flags_clr"].append(m.regs[1]),
        p.FN_LV_OBJ_ADD_FLAG: lambda m: objects[m.regs[0]]["flags_add"].append(m.regs[1]),
        p.FN_LV_GRP_REM_OBJ: lambda m: events.append(("grp_rem", m.regs[0])),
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
        p.VA_V20_SET_SOLO: lambda m: (
            solo_calls.append(m.regs[0]),
            emu.w32(p.SRAM_SYS_FLAGS, (emu.r32(p.SRAM_SYS_FLAGS) & ~7) | (m.regs[0] & 7)),
        ),
        p.FN_TEST_FLASH: lambda m: flash_calls.append((emu.r32(p.SRAM_SYS_FLAGS) & 7, emu.r32(p.RAM_TICK_MS))),
        0x08022DBC: lambda m: rf_calls.append((m.regs[0], m.regs[1], m.regs[2])),
    }
    return emu, scroll, objects, events, solo_calls, flash_calls, rf_calls, evt_code


def suite2(cur: bytes):
    emu, scroll, objects, events, _, _, _, _ = make_env(cur)
    emu.regs[4] = 0x44444444; emu.regs[5] = 0x55555555; emu.regs[6] = scroll
    emu.regs[7] = 0x77777777; emu.regs[8] = 0x88888888; emu.regs[9] = 0x99999999
    emu.regs[13] = 0x2001FB00
    emu.run(p.VA_STUB_DRAWER_BUILD_ROLL)

    assert emu.regs[4] == 0x44444444 and emu.regs[5] == 0x55555555 and emu.regs[6] == scroll
    assert emu.regs[7] == 0x77777777 and emu.regs[8] == 0x88888888 and emu.regs[9] == 0x99999999
    assert ("sync_solo_btn",) in events

    children = objects[scroll]["children"]
    assert len(children) == 2
    spacer = objects[children[0]]
    btn = objects[children[1]]
    assert spacer["size"] == (1, 10) and spacer["align"] == (1, 0, 286)
    assert btn["size"] == (298, 60) and btn["align"] == (1, 12, 220)
    assert btn["bg"] == (0x00242424, 0) and btn["brd"] == (0x003A3A3A, 0)
    assert btn["evt"] == (p.VA_CB_ROLL_BTN | 1)
    lbl = objects[btn["children"][0]]
    assert lbl["text"] == "Roll Call" and lbl["font"] == p.VA_FONT_STOCK_24

    print("[PASS] Suite 2: drawer build Row 4 spacer + Roll Call btn, child -1, r4..r9 preserved")


def suite3(cur: bytes):
    # Test Canon (A..E, with C=OFF) AND non-Canon (M, A..D) with 16-bit tick wrap-around!
    for brand, names, start_t, saved_solo in [
        (1, ["Roll:A", "Roll:B", "Roll:C", "Roll:D", "Roll:E"], 0x0000FF00, 3),  # wrap-around + saved Solo:B
        (3, ["Roll:M", "Roll:A", "Roll:B", "Roll:C", "Roll:D"], 0x00012000, 0),  # non-Canon + Solo:OFF
    ]:
        emu, scroll, objects, _, solo_calls, flash_calls, rf_calls, evt_code = make_env(cur)
        emu.regs[6] = scroll
        emu.run(p.VA_STUB_DRAWER_BUILD_ROLL)
        lbl = objects[objects[objects[scroll]["children"][-1]]["children"][0]]
        btn = objects[objects[scroll]["children"][-1]]

        emu.w8(p.RAM_BRAND, brand)
        # Preserve beep_off_mask = 0b10101 in bits 14..18!
        emu.w32(p.SRAM_SYS_FLAGS, saved_solo | (0b10101 << 14))
        for g in range(5):
            emu.w8(p.RAM_GRP_MODE + g, 2 if g == 2 else 1)  # grp 2 is OFF!
        emu.w32(p.RAM_TICK_MS, start_t)

        # Long-press (5) -> arms (yellow)
        evt_code[0] = 5
        emu.run(p.VA_CB_ROLL_BTN, r0=0)
        assert btn["bg"] == (0x00FD9F0A, 0) and lbl["text"] == "Roll Call"

        # Release (8) -> starts grp 0
        evt_code[0] = 8
        emu.run(p.VA_CB_ROLL_BTN, r0=0)
        assert lbl["text"] == names[0] and btn["bg"] == (0x00FD9F0A, 0)
        assert solo_calls[-1] == 1

        # Step through 5 groups x 1000ms (checking 499ms does NOT advance)
        t = start_t
        for g in range(5):
            assert lbl["text"] == names[g], f"grp {g}: expected {names[g]}, got {lbl['text']}"
            # 499ms: no fire yet
            emu.w32(p.RAM_TICK_MS, (t + 499) & 0xFFFFFFFF)
            f_before = len(flash_calls)
            emu.run(p.VA_STUB_POLL_ROLL, stop_addrs=[p.FN_MAIN_POLL_ORIG])
            assert len(flash_calls) == f_before

            # 500ms: fires if mode != OFF (g != 2)
            t = (t + 500) & 0xFFFFFFFF
            emu.w32(p.RAM_TICK_MS, t)
            emu.run(p.VA_STUB_POLL_ROLL, stop_addrs=[p.FN_MAIN_POLL_ORIG])
            if g == 2:
                assert len(flash_calls) == f_before, f"OFF group {g} must NOT fire!"
            else:
                assert len(flash_calls) == f_before + 1
                assert flash_calls[-1][0] == g + 1, f"Expected Solo={g+1} during flash!"

            # +499ms: still showing same group label
            emu.w32(p.RAM_TICK_MS, (t + 499) & 0xFFFFFFFF)
            emu.run(p.VA_STUB_POLL_ROLL, stop_addrs=[p.FN_MAIN_POLL_ORIG])
            assert lbl["text"] == names[g]

            # +500ms: advance to next group (or finish & restore)
            t = (t + 500) & 0xFFFFFFFF
            emu.w32(p.RAM_TICK_MS, t)
            emu.run(p.VA_STUB_POLL_ROLL, stop_addrs=[p.FN_MAIN_POLL_ORIG])

        # Finished! Restored saved_solo, beep_off_mask untouched, idle dark gray
        assert (emu.r32(p.SRAM_SYS_FLAGS) & 7) == saved_solo
        assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 14) & 0x1F) == 0b10101
        assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 0x1FF) == 0
        assert lbl["text"] == "Roll Call" and btn["bg"] == (0x00242424, 0)
        assert not any(c[1] == 0xD4 for c in rf_calls), "Roll Call must NOT force 0xD4 beep!"
        assert len(flash_calls) == 4

    print("[PASS] Suite 3: Canon (A..E) + non-Canon (M,A..D), OFF kept unlit, tick wrap, 0xD4 untouched")


def suite4(cur: bytes):
    emu, scroll, objects, _, solo_calls, flash_calls, _, evt_code = make_env(cur)
    emu.regs[6] = scroll
    emu.run(p.VA_STUB_DRAWER_BUILD_ROLL)
    btn = objects[objects[scroll]["children"][-1]]
    lbl = objects[btn["children"][0]]
    emu.w8(p.RAM_BRAND, 1)
    emu.w32(p.SRAM_SYS_FLAGS, 4)  # saved_solo = 4 (Solo:C)
    emu.w32(p.RAM_TICK_MS, 1000)

    # 1) Short tap (PRESSED -> RELEASED) does NOT start Roll Call
    evt_code[0] = 1; emu.run(p.VA_CB_ROLL_BTN)
    evt_code[0] = 8; emu.run(p.VA_CB_ROLL_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 3) == 0 and lbl["text"] == "Roll Call"

    # 2) LONG_PRESSED (5) -> PRESS_LOST (3) cancels cleanly
    evt_code[0] = 5; emu.run(p.VA_CB_ROLL_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 3) == 1 and btn["bg"] == (0x00FD9F0A, 0)
    evt_code[0] = 3; emu.run(p.VA_CB_ROLL_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 3) == 0 and btn["bg"] == (0x00242424, 0)

    # 3) Start Roll Call, abort mid-run via PRESSED (1), verify ABORT_WAIT blocks re-arming
    evt_code[0] = 5; emu.run(p.VA_CB_ROLL_BTN)
    evt_code[0] = 8; emu.run(p.VA_CB_ROLL_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 3) == 2 and lbl["text"] == "Roll:A"

    evt_code[0] = 1; emu.run(p.VA_CB_ROLL_BTN)
    assert (emu.r32(p.SRAM_SYS_FLAGS) & 7) == 4, "Abort did not restore saved_solo!"
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 3) == 3, "Expected ABORT_WAIT (3)"
    assert lbl["text"] == "Roll Call" and btn["bg"] == (0x00242424, 0)

    # Holding finger down triggers LONG_PRESSED (5) — MUST be ignored in ABORT_WAIT!
    evt_code[0] = 5; emu.run(p.VA_CB_ROLL_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 3) == 3 and btn["bg"] == (0x00242424, 0)

    # RELEASED (8) clears ABORT_WAIT -> IDLE
    evt_code[0] = 8; emu.run(p.VA_CB_ROLL_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 3) == 0

    # 4) Closing drawer mid-run auto-aborts and restores saved_solo
    evt_code[0] = 5; emu.run(p.VA_CB_ROLL_BTN)
    evt_code[0] = 8; emu.run(p.VA_CB_ROLL_BTN)
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 3) == 2
    emu.w32(p.SRAM_DRAWER_BG, 0)
    emu.run(p.VA_STUB_POLL_ROLL, stop_addrs=[p.FN_MAIN_POLL_ORIG])
    assert ((emu.r32(p.SRAM_SYS_FLAGS) >> 19) & 3) == 0
    assert (emu.r32(p.SRAM_SYS_FLAGS) & 7) == 4

    print("[PASS] Suite 4: short tap, PRESS_LOST, PRESSED abort + ABORT_WAIT, drawer-close auto-abort")


def main():
    orig = open(SRC_ORIG, "rb").read()
    prev = open(SRC_V20B, "rb").read()
    cur = open(BIN_OUT, "rb").read()
    suite1(orig, prev, cur)
    suite2(cur)
    suite3(cur)
    suite4(cur)
    print("\nALL 4 SUITES PASSED for beta/v2.0_rollcall/iT32_V1.18.bin")


if __name__ == "__main__":
    main()
