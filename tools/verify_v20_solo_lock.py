#!/usr/bin/env python3
"""
Verification suite for Stage 3: beta/v2.0_solo_lock/iT32_V1.18.bin (fixed)
  Suite 1: Binary integrity, MD5, boot SRAM ceiling, 0 B X5 diff vs Stage 2, protected zones, free Flash.
  Suite 2: 0x20000BDC non-zero regression check + 0x20000BDE menu guard, double-tap (<=400ms) + >320ms timeout,
           triple-tap (<=400ms, <=320ms) LOCK toggle, PM reset tap_cnt preserving r0 & r3,
           EEPROM bits 25..29 round-trip, LOCK badge lifecycle.
  Suite 3: Unified VA_HELPER_IS_ADJ_BLOCKED (LOCK + Solo/HOLD) + Stage 2's 6 TX paths & Drawer/Stock ALL
           + force-unlock on ALL OFF & Preset Apply.
"""
import hashlib
import os
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v20_solo_lock as p
import patch_v20_solo_hold as ph

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

SRC_ORIG = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20H = os.path.join(ROOT, "beta", "v2.0_solo_hold", "iT32_V1.18.bin")
BIN_OUT  = os.path.join(ROOT, "beta", "v2.0_solo_lock", "iT32_V1.18.bin")

_md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


class MiniThumbM4:
    """Compact ARMv7-M (Thumb-2) emulator for patch stub verification."""
    def __init__(self, image: bytes, base: int = FLASH_BASE):
        self.img = image
        self.base = base
        self.regs = [0] * 16
        self.mem = {}
        self.n = self.z = self.c = self.v = 0
        self.hooks = {}
        self.regs[13] = 0x2001FB00

    def r8(self, a):
        a &= 0xFFFFFFFF
        if self.base <= a < self.base + len(self.img):
            return self.img[a - self.base]
        return self.mem.get(a, 0)

    def w8(self, a, v):
        self.mem[a & 0xFFFFFFFF] = v & 0xFF

    def r32(self, a):
        return sum(self.r8(a + i) << (8 * i) for i in range(4))

    def w32(self, a, v):
        for i in range(4):
            self.w8(a + i, (v >> (8 * i)) & 0xFF)

    def r_cstr(self, a):
        out = bytearray()
        for i in range(64):
            b = self.r8(a + i)
            if b == 0:
                break
            out.append(b)
        return out.decode("utf-8", errors="replace")

    def sp_push(self, v):
        self.regs[13] = (self.regs[13] - 4) & 0xFFFFFFFF
        self.w32(self.regs[13], v)

    def set_nz(self, v):
        v &= 0xFFFFFFFF
        self.n = (v >> 31) & 1
        self.z = 1 if v == 0 else 0

    def set_sub(self, a, b):
        a &= 0xFFFFFFFF; b &= 0xFFFFFFFF
        r = (a - b) & 0xFFFFFFFF
        self.set_nz(r)
        self.c = 1 if a >= b else 0
        self.v = 1 if ((a ^ b) & (a ^ r) & 0x80000000) else 0
        return r

    def ridx(self, s):
        s = s.strip()
        m = {"sp": 13, "lr": 14, "pc": 15, "ip": 12, "sb": 9, "sl": 10, "fp": 11}
        return m[s] if s in m else int(s[1:])

    def imm(self, s):
        return int(s.strip().lstrip("#"), 0)

    def val(self, s):
        s = s.strip()
        return self.imm(s) & 0xFFFFFFFF if s.startswith("#") else self.regs[self.ridx(s)]

    def cond(self, cc):
        return {
            "eq": self.z == 1, "ne": self.z == 0,
            "cs": self.c == 1, "hs": self.c == 1,
            "cc": self.c == 0, "lo": self.c == 0,
            "hi": self.c == 1 and self.z == 0,
            "ls": self.c == 0 or self.z == 1,
            "lt": self.n != self.v, "ge": self.n == self.v,
            "gt": self.z == 0 and self.n == self.v,
            "le": self.z == 1 or self.n != self.v,
            "al": True,
        }[cc]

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
                if (self.regs[15] & ~1) != prev_pc:
                    pc = self.regs[15] & ~1
                else:
                    pc = self.regs[14] & ~1
                continue
            off = pc - self.base
            ins = next(_md.disasm(self.img[off:off + 4], pc))
            m, op = ins.mnemonic, ins.op_str
            npc = pc + ins.size
            if m == "nop":
                pass
            elif m in ("push", "push.w"):
                rl = [self.ridx(x) for x in op.strip("{}").split(",")]
                for r in reversed(rl):
                    self.regs[13] = (self.regs[13] - 4) & 0xFFFFFFFF
                    self.w32(self.regs[13], self.regs[r])
            elif m in ("pop", "pop.w"):
                rl = [self.ridx(x) for x in op.strip("{}").split(",")]
                for r in rl:
                    v = self.r32(self.regs[13])
                    self.regs[13] = (self.regs[13] + 4) & 0xFFFFFFFF
                    if r == 15:
                        npc = v & ~1
                    else:
                        self.regs[r] = v
            elif m in ("movs", "mov", "mov.w", "movw"):
                d, s = [x.strip() for x in op.split(",")]
                v = self.val(s)
                self.regs[self.ridx(d)] = v
                if m == "movs": self.set_nz(v)
            elif m in ("mvn", "mvn.w", "mvns"):
                d, s = [x.strip() for x in op.split(",")]
                v = (~self.val(s)) & 0xFFFFFFFF
                self.regs[self.ridx(d)] = v
                if m == "mvns": self.set_nz(v)
            elif m in ("ands", "and", "and.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = (self.val(a) & self.val(b)) & 0xFFFFFFFF
                self.regs[self.ridx(d)] = v; self.set_nz(v)
            elif m in ("orrs", "orr", "orr.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = (self.val(a) | self.val(b)) & 0xFFFFFFFF
                self.regs[self.ridx(d)] = v; self.set_nz(v)
            elif m in ("bics", "bic", "bic.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = (self.val(a) & (~self.val(b))) & 0xFFFFFFFF
                self.regs[self.ridx(d)] = v; self.set_nz(v)
            elif m in ("eors", "eor", "eor.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = (self.val(a) ^ self.val(b)) & 0xFFFFFFFF
                self.regs[self.ridx(d)] = v; self.set_nz(v)
            elif m in ("tst", "tst.w"):
                a, b = [x.strip() for x in op.split(",")]
                self.set_nz(self.val(a) & self.val(b))
            elif m in ("adds", "add", "add.w"):
                ps = [x.strip() for x in op.split(",")]
                if len(ps) == 4 and ps[3].startswith("lsl"):
                    v = (self.val(ps[1]) + (self.val(ps[2]) << self.imm(ps[3].split()[1]))) & 0xFFFFFFFF
                    self.regs[self.ridx(ps[0])] = v
                else:
                    d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                    v = (self.val(a) + self.val(b)) & 0xFFFFFFFF
                    self.regs[self.ridx(d)] = v
                    if m == "adds": self.set_nz(v)
            elif m in ("subs", "sub", "sub.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                av, bv = self.val(a), self.val(b)
                self.regs[self.ridx(d)] = self.set_sub(av, bv) if m == "subs" else ((av - bv) & 0xFFFFFFFF)
            elif m in ("muls", "mul"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = (self.val(a) * self.val(b)) & 0xFFFFFFFF
                self.regs[self.ridx(d)] = v
                if m == "muls": self.set_nz(v)
            elif m in ("lsls", "lsl.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = (self.val(a) << (self.val(b) & 0xFF)) & 0xFFFFFFFF
                self.regs[self.ridx(d)] = v
                if m == "lsls": self.set_nz(v)
            elif m in ("lsrs", "lsr.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = (self.val(a) >> (self.val(b) & 0xFF)) & 0xFFFFFFFF
                self.regs[self.ridx(d)] = v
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
                if len(ps) == 1:
                    addr = self.regs[self.ridx(ps[0])]
                elif len(ps) == 2:
                    addr = self.regs[self.ridx(ps[0])] + self.val(ps[1])
                else:
                    sh = self.imm(ps[2].split()[1])
                    addr = self.regs[self.ridx(ps[0])] + (self.regs[self.ridx(ps[1])] << sh)
                v = self.regs[self.ridx(s)]
                if "strb" in m:
                    self.w8(addr, v)
                else:
                    self.w32(addr, v)
            elif m in ("b", "b.w"):
                npc = self.imm(op) & ~1
            elif m == "bl":
                self.regs[14] = (pc + ins.size) | 1
                npc = self.imm(op) & ~1
            elif m == "bx":
                npc = self.regs[self.ridx(op)] & ~1
            elif m.startswith("b") and (m[1:3] in ("eq", "ne", "cs", "hs", "cc", "lo", "hi", "ls", "lt", "ge", "gt", "le")):
                if self.cond(m[1:3]):
                    npc = self.imm(op) & ~1
            else:
                raise NotImplementedError(f"@{pc:#010x}: {m} {op}")
            pc = npc
        raise RuntimeError(f"max_steps exceeded at {pc:#010x}")


def suite1(orig: bytes, prev: bytes, cur: bytes):
    assert len(cur) == TOTAL_SIZE
    assert hashlib.md5(cur[:BODY_SIZE]).digest() == cur[BODY_SIZE:BODY_SIZE + 16]
    assert struct.unpack_from("<I", cur, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78
    assert cur[:0x280] == orig[:0x280], "Vector table modified!"
    assert cur[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "LUT modified!"
    assert cur[0x0E1010:] == orig[0x0E1010:], "Tail metadata modified!"
    assert cur[0x0B0000:0x0E1000] == prev[0x0B0000:0x0E1000], "X5 region changed vs Stage 2!"
    assert cur[0x080A9000 - FLASH_BASE:0x080AC000 - FLASH_BASE] == b"\xFF" * 0x3000, "Stage 4 Flash not 0xFF!"
    print("[PASS] Suite 1: integrity, MD5, SRAM ceiling, 0B X5 diff, protected zones, free Flash")


def make_emu(cur: bytes):
    e = MiniThumbM4(cur, FLASH_BASE)
    e.w8(p.RAM_SYS_MODE, 3)
    e.w8(0x20000BDC, 0xA8)            # REALISTIC non-zero TX UI mgr pointer byte!
    e.w8(p.RAM_UI_MENU_OPEN, 0)       # 0x20000BDE = 0 (no menu open)
    e.w8(p.SRAM_PM_STATE + 2, 0)
    e.w32(p.SRAM_SYS_FLAGS, 0)
    e.w32(p.SRAM_PM_STATE + 0x0C, 0)
    e.w8(p.SRAM_PM_STATE + 9, 0)
    e.w8(p.RAM_EEPROM_MGR + 4, 0)
    badge_calls, popup_calls = [], []
    e.hooks[p.VA_HELPER_SYNC_BADGE] = lambda em: badge_calls.append(em.regs[0])
    e.hooks[p.VA_HELPER_POPUP_OPEN] = lambda em: popup_calls.append(em.regs[0])
    e.hooks[p.FN_MAIN_POLL_ORIG] = lambda em: None
    return e, badge_calls, popup_calls


def suite2(cur: bytes):
    # Regression: MUST exit immediately when 0x20000BDE != 0
    e, badges, popups = make_emu(cur)
    e.w8(p.RAM_UI_MENU_OPEN, 1)
    e.w32(p.RAM_TICK_MS, 1000)
    e.run(p.VA_HELPER_TAP_V20, r0=2)
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 12) & 3) == 0

    # A) Double-tap (<=400ms) + >320ms timeout -> opens popup (EVEN with [0x20000BDC] == 0xA8!)
    e, badges, popups = make_emu(cur)
    e.w32(p.RAM_TICK_MS, 1000)
    e.run(p.VA_HELPER_TAP_V20, r0=2)
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 12) & 3) == 1
    e.w32(p.RAM_TICK_MS, 1380)  # +380ms <= 400ms
    e.run(p.VA_HELPER_TAP_V20, r0=2)
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 12) & 3) == 2
    assert popups == [] and badges == []
    e.w32(p.RAM_TICK_MS, 1680)  # +300ms <= 320ms
    e.run(p.VA_STUB_POLL_LOCK_TAIL, stop_addrs={p.FN_MAIN_POLL_ORIG})
    assert popups == []
    e.w32(p.RAM_TICK_MS, 1701)  # +321ms > 320ms
    e.run(p.VA_STUB_POLL_LOCK_TAIL, stop_addrs={p.FN_MAIN_POLL_ORIG})
    assert popups == [2]
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 12) & 3) == 0
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 3) & 0x1F) == 0

    # B) Triple-tap (<=400ms, <=320ms) -> locks group 1, NO popup, dirty flag set
    e, badges, popups = make_emu(cur)
    e.w32(p.RAM_TICK_MS, 2000); e.run(p.VA_HELPER_TAP_V20, r0=1)
    e.w32(p.RAM_TICK_MS, 2380); e.run(p.VA_HELPER_TAP_V20, r0=1)
    e.w32(p.RAM_TICK_MS, 2680); e.run(p.VA_HELPER_TAP_V20, r0=1)
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 3) & 0x1F) == (1 << 1)
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 12) & 3) == 0
    assert e.r8(p.RAM_EEPROM_MGR + 4) == 1
    assert badges == [1] and popups == []
    # Triple-tap again -> unlocks group 1
    e.w32(p.RAM_TICK_MS, 3000); e.run(p.VA_HELPER_TAP_V20, r0=1)
    e.w32(p.RAM_TICK_MS, 3250); e.run(p.VA_HELPER_TAP_V20, r0=1)
    e.w32(p.RAM_TICK_MS, 3500); e.run(p.VA_HELPER_TAP_V20, r0=1)
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 3) & 0x1F) == 0
    assert badges == [1, 1]

    # C) PM_RESET_TAP clears tap_cnt AND preserves r0 & r3 identically!
    e.w32(p.SRAM_SYS_FLAGS, 0x2028)
    e.regs[0] = 0x12345678; e.regs[1] = 0x2001FE90; e.regs[3] = 0x2001FC40; e.regs[12] = 0
    e.run(p.VA_STUB_PM_RST_TAP_V20)
    assert e.r32(p.SRAM_SYS_FLAGS) == 0x0028
    assert e.regs[0] == 0x12345678 and e.regs[3] == 0x2001FC40, "PM_RESET_TAP clobbered r0 or r3!"

    # D) EEPROM pack/unpack round-trip preserving bits 0..24 and 30..31
    e, _, _ = make_emu(cur)
    packed_calls = []
    e.hooks[p.VA_V182_EXT_PACK] = lambda em: packed_calls.append(em.r32(p.SRAM_EXT_EEPROM_BUF))
    e.hooks[p.VA_V182_EXT_UNPACK] = lambda em: None
    orig_bits = (0b10 << 30) | 0x01ABCDEF
    e.w32(p.SRAM_EXT_EEPROM_BUF, orig_bits)
    e.w32(p.SRAM_SYS_FLAGS, (0b10110 << 3) | 3)
    e.run(p.VA_STUB_EEPROM_PACK_LOCK, r0=0, stop_addrs={p.VA_V182_EXT_PACK})
    packed = packed_calls[0]
    assert (packed & 0x01FFFFFF) == 0x01ABCDEF
    assert ((packed >> 30) & 3) == 0b10
    assert ((packed >> 25) & 0x1F) == 0b10110
    e.w32(p.SRAM_SYS_FLAGS, 5)
    e.run(p.VA_STUB_EEPROM_UNPK_LOCK)
    assert e.r32(p.SRAM_SYS_FLAGS) == ((0b10110 << 3) | 5)

    # E) Real HELPER_SYNC_LOCK_BADGE create & delete lifecycle
    e2 = MiniThumbM4(cur, FLASH_BASE)
    card_ptr, badge_ptr = 0x20005000, 0x20005040
    e2.w32(p.SRAM_UI_TX_STRUCT + 4 + 4 * 2, card_ptr)
    e2.w32(p.SRAM_SYS_FLAGS, 1 << (3 + 2))
    child_cnt = [13]
    created, deleted, texts = [], [], []
    e2.hooks[p.FN_LV_OBJ_IS_VALID] = lambda em: em.regs.__setitem__(0, 1)
    e2.hooks[p.FN_LV_OBJ_GET_CH_CNT] = lambda em: em.regs.__setitem__(0, child_cnt[0])
    e2.hooks[p.FN_LV_LABEL_CREATE] = lambda em: (created.append(em.regs[0]), em.regs.__setitem__(0, badge_ptr))
    e2.hooks[p.FN_LV_LABEL_SET_TEXT] = lambda em: texts.append(em.r_cstr(em.regs[1]))
    e2.hooks[p.FN_LV_SET_TEXT_FONT] = lambda em: None
    e2.hooks[p.FN_LV_COLOR_HEX] = lambda em: None
    e2.hooks[p.FN_LV_SET_TEXT_COL] = lambda em: None
    e2.hooks[p.FN_LV_OBJ_CLR_FLAG] = lambda em: None
    e2.hooks[p.FN_LV_OBJ_ALIGN] = lambda em: None
    e2.hooks[p.FN_LV_OBJ_GET_CHILD] = lambda em: em.regs.__setitem__(0, badge_ptr)
    e2.hooks[p.FN_LV_OBJ_DEL] = lambda em: deleted.append(em.regs[0])

    e2.run(p.VA_HELPER_SYNC_BADGE, r0=2)
    assert created == [card_ptr] and texts == ["LOCK"]
    child_cnt[0] = 14
    e2.run(p.VA_HELPER_SYNC_BADGE, r0=2)
    assert len(created) == 1
    e2.w32(p.SRAM_SYS_FLAGS, 0)
    e2.run(p.VA_HELPER_SYNC_BADGE, r0=2)
    assert deleted == [badge_ptr]
    print("[PASS] Suite 2: 0x20000BDE fix, 400/320ms tap, r0/r3 save, EEPROM bits 25..29, LOCK badge")


def suite3(cur: bytes):
    e, badges, _ = make_emu(cur)
    # 1) Unified VA_HELPER_IS_ADJ_BLOCKED via Stage 2's entry 0x080A7F94!
    # Lock group 2 only (bit 5), Solo:OFF
    e.w32(p.SRAM_SYS_FLAGS, 1 << (3 + 2))
    for g in range(5):
        e.run(p.VA_V20H_IS_SOLO_BLOCKED, r0=g)
        assert e.regs[0] == (1 if g == 2 else 0), f"lock-only g={g}"
    # Lock group 2 + Solo:A (solo=1) -> ONLY group 0 allowed!
    e.w32(p.SRAM_SYS_FLAGS, (1 << (3 + 2)) | 1)
    for g in range(5):
        e.run(p.VA_V20H_IS_SOLO_BLOCKED, r0=g)
        assert e.regs[0] == (0 if g == 0 else 1), f"lock+soloA g={g}"
    # Lock group 0 + Solo:A (solo=1) -> group 0 blocked by LOCK!
    e.w32(p.SRAM_SYS_FLAGS, (1 << 3) | 1)
    e.run(p.VA_V20H_IS_SOLO_BLOCKED, r0=0); assert e.regs[0] == 1
    # HOLD (solo=6) blocks ALL groups
    e.w32(p.SRAM_SYS_FLAGS, 6)
    for g in range(5):
        e.run(p.VA_V20H_IS_SOLO_BLOCKED, r0=g); assert e.regs[0] == 1

    # 2) Verify Stage 2's 6 TX paths & Drawer/Stock ALL honor Stage 3 LOCK!
    e.w32(p.SRAM_SYS_FLAGS, 1 << (3 + 2))  # Lock grp 2, Solo:OFF
    r8_addr, sb_addr = 0x20000DA4, ph.RAM_GRP_MODE
    for g in range(5):
        e.w8(sb_addr + g, 1)
    e.hooks[ph.FN_TX_SLIDER_REFRESH] = lambda em: None
    e.w8(r8_addr, 2); e.regs[8] = r8_addr; e.regs[9] = sb_addr
    e.run(ph.VA_STUB_SOLO_SLIDER, r0=0x37, stop_addrs={0x080257E4}); assert (e.regs[15] & ~1) == 0x080257E4
    e.w8(r8_addr, 1); e.regs[8] = r8_addr; e.regs[9] = sb_addr
    e.run(ph.VA_STUB_SOLO_SLIDER, r0=0x37)
    assert e.regs[0] == 0x37 and e.regs[1] == 1 and e.regs[2] == 1, f"Slider r0 clobbered: r0={e.regs[0]:#x}"
    e.w8(r8_addr, 2); e.regs[4] = r8_addr; e.run(ph.VA_STUB_SOLO_PM_BTN); assert e.regs[0] == 5
    e.w8(r8_addr, 1); e.regs[4] = r8_addr; e.run(ph.VA_STUB_SOLO_PM_BTN); assert e.regs[0] == 1
    e.sp_push(0x0801CCCC); e.sp_push(7); e.sp_push(6); e.sp_push(5); e.sp_push(4)
    e.run(ph.VA_STUB_SOLO_DIAL, r1=2, stop_addrs={0x0801CCCC}); assert (e.regs[15] & ~1) == 0x0801CCCC
    e.w8(r8_addr, 2); e.regs[8] = r8_addr
    e.run(ph.VA_STUB_SOLO_CARD_LP, stop_addrs={0x0802C5EE}); assert (e.regs[15] & ~1) == 0x0802C5EE
    e.w8(r8_addr, 2); e.regs[8] = r8_addr; e.regs[7] = 0x20003000; e.regs[4] = 0x42
    e.run(ph.VA_STUB_SOLO_SLD_LP, stop_addrs={0x080257E4}); assert (e.regs[15] & ~1) == 0x080257E4
    e.regs[9] = sb_addr; e.regs[8] = 2; e.run(ph.VA_STUB_SOLO_DRW_ALL); assert e.regs[0] == 2
    e.regs[8] = sb_addr; e.run(ph.VA_STUB_SOLO_STK_ALL_R0, r0=2); assert e.regs[9] == 2
    e.regs[8] = sb_addr; e.regs[4] = 2; e.run(ph.VA_STUB_SOLO_STK_ALL_R4); assert e.regs[0] == 2

    # 3) Force-unlock on ALL OFF & Preset Apply
    e.w32(p.SRAM_SYS_FLAGS, (0b11111 << 3) | 2)
    e.w8(p.RAM_EEPROM_MGR + 4, 0)
    badges.clear()
    e.hooks[p.VA_V18_UPD_VAL] = lambda em: None
    e.run(p.VA_STUB_ALL_OFF_UNLOCK, stop_addrs={p.VA_V18_UPD_VAL})
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 3) & 0x1F) == 0
    assert (e.r32(p.SRAM_SYS_FLAGS) & 7) == 2
    assert badges == [0, 1, 2, 3, 4] and e.r8(p.RAM_EEPROM_MGR + 4) == 1

    e.w32(p.SRAM_SYS_FLAGS, 0b01010 << 3)
    e.w8(p.RAM_EEPROM_MGR + 4, 0)
    badges.clear()
    e.hooks[p.FN_TX_SYNC_STATE] = lambda em: None
    e.run(p.VA_STUB_APPLY_UNLOCK, stop_addrs={p.FN_TX_SYNC_STATE})
    assert ((e.r32(p.SRAM_SYS_FLAGS) >> 3) & 0x1F) == 0
    assert badges == [0, 1, 2, 3, 4] and e.r8(p.RAM_EEPROM_MGR + 4) == 1

    # 4) Verify Pogo RX 0xB0 stage (0x080A72C4) & commit (0x080A72E0) also honor Stage 3 LOCK!
    e.w8(p.RAM_SYS_MODE, 3)
    e.w32(p.SRAM_SYS_FLAGS, 1 << (3 + 2))  # Lock grp 2 only, Solo:OFF
    # Stage stub: grp 2 skips to 0x0801D088; grp 1 returns to caller with r1 = r3 + r2*2
    e.regs[3] = 0x20014000
    e.run(ph.VA_STUB_POGO_RX_STAGE, r0=0x55, r2=2, stop_addrs={0x0801D088})
    assert (e.regs[15] & ~1) == 0x0801D088
    e.run(ph.VA_STUB_POGO_RX_STAGE, r0=0x55, r2=1)
    assert e.regs[0] == 0x55 and e.regs[1] == 0x20014002
    # Commit stub: grp 2 skips to 0x0801D3C8 keeping lr=0x20000B26; grp 1 resumes at 0x0801D396 keeping lr=0x20000B26
    e.run(ph.VA_STUB_POGO_RX_COMMIT, r0=2, lr=0x20000B26, stop_addrs={0x0801D3C8})
    assert (e.regs[15] & ~1) == 0x0801D3C8 and e.regs[14] == 0x20000B26
    e.run(ph.VA_STUB_POGO_RX_COMMIT, r0=1, lr=0x20000B26, stop_addrs={0x0801D396})
    assert (e.regs[15] & ~1) == 0x0801D396 and e.regs[14] == 0x20000B26 and e.regs[2] == 3
    print("[PASS] Suite 3: unified LOCK+Solo+HOLD check, all 6 paths + ALL skip, Pogo RX LOCK guard, force-unlock")


def main():
    orig = open(SRC_ORIG, "rb").read()
    prev = open(SRC_V20H, "rb").read()
    cur = open(BIN_OUT, "rb").read()
    suite1(orig, prev, cur)
    suite2(cur)
    suite3(cur)
    print(f"ALL 3 SUITES PASSED — Body MD5: {hashlib.md5(cur[:BODY_SIZE]).hexdigest()}")


if __name__ == "__main__":
    main()
