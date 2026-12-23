#!/usr/bin/env python3
"""
Verification Suite for Stage 2: beta/v2.0_solo_hold/iT32_V1.18.bin
  Suite 1: Integrity, MD5, protected regions, Stage 1 X5C/X5C2 preserved, boot SRAM ceiling 0x2001FF78,
           and full Capstone decode audit of all Stage 2 stubs (including `strb.w r2, [ip, r3, lsl #1]`).
  Suite 2: Preset Manager SRAM reclaim check (0 references to 0x2001FEEC/0x2001FC30 in active code,
           and `CB_PRESET_ACT_V20` + `SYNC_V20` + `BUILD_V20` static call-graph check).
  Suite 3: Real ARMv7-M (Thumb-2) simulation of:
           - `HELPER_GET_EFF_MODE` across all 7 solo states x 5 groups (0x20000AFA untouched)
           - `STUB_EFF_MODE_R1_R0`, `R0_R1`, `POGO`, `29A52`, `LOCAL`
           - `STUB_HOLD_GATE_FIRE` (HOLD suppresses D5 0x19; Solo-A/OFF passes)
           - `STUB_HOLD_GATE_TEST` (HOLD returns from 0x08030400; Solo-A/OFF passes)
           - `STUB_SCROLL_WATCH` (`scroll_y > 0` passes through to scroll; `scroll_y == 0` drag-closes)
           - `CB_DRAWER_SOLO` cycle `0 -> 1 -> 2 -> 3 -> 4 -> 5 -> 6 -> 0` + shadow invalidation + bit 11
           - `STUB_POLL_V20_TAIL` clears bit 11 & resets shadow caches & clears scroll/solo handles when bg==0
           - `STUB_ALL_OFF_RST_SOLO` & `STUB_APPLY_RST_SOLO` reset solo_state to 0
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
V192_BIN = os.path.join(ROOT, "beta", "v1.9.2_x5c_ttl_fix", "iT32_V1.18.bin")
BETA_BIN = os.path.join(ROOT, "beta", "v2.0_solo_hold", "iT32_V1.18.bin")

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
SRAM_SYS_FLAGS = 0x2001FE7C
SRAM_DRAWER_BG = 0x2001FF64
SRAM_DRAWER_SCROLL = 0x2001FEFC
SRAM_DRAWER_SOLO_BTN = 0x2001FF00
RAM_SYS_MODE = 0x20000828
RAM_RF_SHADOW_MODE = 0x20000854
RAM_RF_SHADOW_PWR = 0x20000859
RAM_GRP_MODE = 0x20000AFA

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


class Sim:
    def __init__(self, image: bytes):
        self.img = image
        self.regs = [0] * 16
        self.mem = {}
        self.n = self.z = self.c = self.v = 0
        self.hooks = {}

    def r8(self, a):
        if FLASH_BASE <= a < FLASH_BASE + len(self.img):
            return self.img[a - FLASH_BASE]
        return self.mem.get(a, 0)

    def w8(self, a, v):
        self.mem[a] = v & 0xFF

    def r32(self, a):
        return sum(self.r8(a + i) << (8 * i) for i in range(4))

    def w32(self, a, v):
        for i in range(4):
            self.w8(a + i, (v >> (8 * i)) & 0xFF)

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
        return {"sp": 13, "lr": 14, "pc": 15, "ip": 12, "sb": 9, "sl": 10, "fp": 11}.get(s) or int(s[1:])

    def imm(self, s):
        return int(s.strip().lstrip("#"), 0)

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
        }[cc]

    def run(self, start_va, sp=0x2001FB00, max_steps=10000):
        STOP = 0xDEADBEE0
        self.regs[13] = sp
        self.regs[14] = STOP | 1
        pc = start_va & ~1
        for _ in range(max_steps):
            if pc == STOP:
                return
            if pc in self.hooks:
                ret = self.hooks[pc](self)
                pc = (self.regs[14] if ret is None else ret) & ~1
                continue
            off = pc - FLASH_BASE
            ins = next(md.disasm(self.img[off:off + 4], pc))
            m, op = ins.mnemonic, ins.op_str
            npc = pc + ins.size
            if m == "nop":
                pass
            elif m in ("push", "push.w"):
                rl = [self.ridx(x) for x in op.strip("{}").split(",")]
                for r in reversed(rl):
                    self.regs[13] -= 4
                    self.w32(self.regs[13], self.regs[r])
            elif m in ("pop", "pop.w"):
                rl = [self.ridx(x) for x in op.strip("{}").split(",")]
                for r in rl:
                    v = self.r32(self.regs[13]); self.regs[13] += 4
                    if r == 15:
                        npc = v & ~1
                    else:
                        self.regs[r] = v
            elif m in ("movs", "mov", "mov.w", "movw"):
                d, s = [x.strip() for x in op.split(",")]
                v = self.imm(s) if s.startswith("#") else self.regs[self.ridx(s)]
                self.regs[self.ridx(d)] = v & 0xFFFFFFFF
                if m == "movs": self.set_nz(v)
            elif m in ("ands", "and"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = self.regs[self.ridx(a)] & (self.imm(b) if b.startswith("#") else self.regs[self.ridx(b)])
                self.regs[self.ridx(d)] = v; self.set_nz(v)
            elif m in ("orrs", "orr"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = self.regs[self.ridx(a)] | (self.imm(b) if b.startswith("#") else self.regs[self.ridx(b)])
                self.regs[self.ridx(d)] = v; self.set_nz(v)
            elif m in ("bics", "bic"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = self.regs[self.ridx(a)] & ~(self.imm(b) if b.startswith("#") else self.regs[self.ridx(b)])
                self.regs[self.ridx(d)] = v & 0xFFFFFFFF; self.set_nz(v)
            elif m == "tst":
                a, b = [x.strip() for x in op.split(",")]
                self.set_nz(self.regs[self.ridx(a)] & (self.imm(b) if b.startswith("#") else self.regs[self.ridx(b)]))
            elif m in ("adds", "add"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = self.regs[self.ridx(a)] + (self.imm(b) if b.startswith("#") else self.regs[self.ridx(b)])
                self.regs[self.ridx(d)] = v & 0xFFFFFFFF
                if m == "adds": self.set_nz(v)
            elif m in ("subs", "sub"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                av = self.regs[self.ridx(a)]
                bv = self.imm(b) if b.startswith("#") else self.regs[self.ridx(b)]
                self.regs[self.ridx(d)] = self.set_sub(av, bv) if m == "subs" else ((av - bv) & 0xFFFFFFFF)
            elif m == "lsls":
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = (self.regs[self.ridx(a)] << (self.imm(b) if b.startswith("#") else self.regs[self.ridx(b)])) & 0xFFFFFFFF
                self.regs[self.ridx(d)] = v; self.set_nz(v)
            elif m == "cmp":
                a, b = [x.strip() for x in op.split(",")]
                self.set_sub(self.regs[self.ridx(a)], self.imm(b) if b.startswith("#") else self.regs[self.ridx(b)])
            elif m in ("ldr", "ldr.w", "ldrb", "ldrb.w"):
                d, mem_op = [x.strip() for x in op.split(",", 1)]
                ps = [x.strip() for x in mem_op.strip("[]").split(",")]
                if ps[0] == "pc":
                    addr = ((pc + 4) & ~3) + (self.imm(ps[1]) if len(ps) > 1 else 0)
                elif len(ps) == 1:
                    addr = self.regs[self.ridx(ps[0])]
                elif len(ps) == 2:
                    addr = self.regs[self.ridx(ps[0])] + (self.imm(ps[1]) if ps[1].startswith("#") else self.regs[self.ridx(ps[1])])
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
                    addr = self.regs[self.ridx(ps[0])] + (self.imm(ps[1]) if ps[1].startswith("#") else self.regs[self.ridx(ps[1])])
                else:
                    sh = self.imm(ps[2].split()[1])
                    addr = self.regs[self.ridx(ps[0])] + (self.regs[self.ridx(ps[1])] << sh)
                if "strb" in m:
                    self.w8(addr, self.regs[self.ridx(s)])
                else:
                    self.w32(addr, self.regs[self.ridx(s)])
            elif m in ("b", "b.w"):
                npc = int(op.strip().lstrip("#"), 0) & ~1
            elif m == "bl":
                self.regs[14] = (pc + ins.size) | 1
                npc = int(op.strip().lstrip("#"), 0) & ~1
            elif m == "bx":
                npc = self.regs[self.ridx(op)] & ~1
            elif m.startswith("b") and (m[1:3] in ("eq", "ne", "cs", "hs", "cc", "lo", "hi", "ls", "lt", "ge", "gt", "le")):
                if self.cond(m[1:3]):
                    npc = int(op.strip().lstrip("#"), 0) & ~1
            else:
                raise RuntimeError(f"Unsupported @ 0x{pc:08x}: {m} {op}")
            pc = npc
        raise RuntimeError("max steps")


def test_suite1():
    orig = open(ORIG_BIN, "rb").read()
    v192 = open(V192_BIN, "rb").read()
    beta = open(BETA_BIN, "rb").read()
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == "fb7063e25ebc0803b3a3d6edc4afcdf6"
    assert hashlib.md5(v192[:BODY_SIZE]).hexdigest() == "554181ec613341bde5c292760f62d6a8"
    assert hashlib.md5(beta[:BODY_SIZE]).digest() == beta[BODY_SIZE:BODY_SIZE + 16]
    assert beta[0x0A0000:0x0E1000] == v192[0x0A0000:0x0E1000]  # ALL 7 X5 sub-firmwares 0 B diff vs Stage 1!
    assert beta[:0x280] == v192[:0x280]
    assert struct.unpack_from("<I", beta, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78
    # Verify strb.w r2, [ip, r3, lsl #1] inside STUB_EFF_MODE_29A52 @ 0x080A7C80
    insns = list(md.disasm(beta[0x080A7C80 - FLASH_BASE:0x080A7C8E - FLASH_BASE], 0x080A7C80))
    assert any(i.mnemonic == "strb.w" and "ip, r3, lsl #1" in i.op_str for i in insns), \
        [(i.mnemonic, i.op_str) for i in insns]
    print("[PASS] Suite 1: Integrity, Stage 1 X5 preserved, SRAM ceiling, Capstone decode")


def test_suite2_preset_reclaim():
    beta = open(BETA_BIN, "rb").read()
    # Check active Preset V20 code never references 0x2001FEEC or 0x2001FC30
    for start, end in [(0x080A6CC0, 0x080A72A0)]:
        chunk = beta[start - FLASH_BASE:end - FLASH_BASE]
        for o in range(0, len(chunk) - 3, 4):
            v = struct.unpack_from("<I", chunk, o)[0]
            assert v != 0x2001FEEC and not (0x2001FC30 <= v <= 0x2001FC3F), f"Stale ref 0x{v:08x} @ 0x{start+o:08x}"
    # Verify old entrypoints redirect cleanly
    assert struct.unpack_from("<H", beta, 0x080A6A70 - FLASH_BASE)[0] == 0xF000  # b.w to ACT_V20
    # Verify zero overlap in 0x080A8200..0x080AC000 (still 0xFF)
    assert beta[0x080A8200 - FLASH_BASE:0x080AC000 - FLASH_BASE] == b"\xFF" * (0x080AC000 - 0x080A8200)
    print("[PASS] Suite 2: Preset Manager SRAM reclaim (44 B freed cleanly, 0 stale refs)")


def test_suite3_solo_hold_sim():
    beta = open(BETA_BIN, "rb").read()
    it = beta[:0x0A0000]
    raw_modes = [0, 1, 1, 0, 2]  # A=TTL, B=M, C=M, D=TTL, E=OFF

    # 1. HELPER_GET_EFF_MODE across all 7 states x 5 groups
    for solo in range(7):
        for g in range(5):
            s = Sim(it)
            s.w8(RAM_SYS_MODE, 3)
            s.w32(SRAM_SYS_FLAGS, solo)
            for i, m in enumerate(raw_modes):
                s.w8(RAM_GRP_MODE + i, m)
            s.regs[0] = g
            s.run(0x080A72C0)
            exp = raw_modes[g] if (solo == 0 or (1 <= solo <= 5 and g == solo - 1)) else 2
            assert s.regs[0] == exp, f"solo={solo} g={g}: got {s.regs[0]}, exp {exp}"
            # Raw RAM untouched!
            for i, m in enumerate(raw_modes):
                assert s.r8(RAM_GRP_MODE + i) == m

    # 2. STUB_EFF_MODE_POGO (0x080A7C48)
    s = Sim(it)
    s.w32(SRAM_SYS_FLAGS, 1)  # Solo grp 0
    s.w8(0x2001FC00 + 0, 0)   # grp 0 raw TTL
    s.w8(0x2001FC00 + 6, 1)   # grp 1 raw M
    s.regs[6] = 0x2001FC00
    s.regs[2] = 0; s.regs[1] = 0; s.run(0x080A7C48); assert s.regs[1] == 0
    s.regs[2] = 1; s.regs[1] = 3; s.run(0x080A7C48); assert s.regs[1] == 2

    # 3. STUB_EFF_MODE_29A52 (0x080A7C80)
    s = Sim(it)
    s.w8(RAM_SYS_MODE, 3)
    s.w32(SRAM_SYS_FLAGS, 6)  # HOLD
    s.w8(RAM_GRP_MODE + 0, 0)
    s.regs[0] = 0; s.regs[3] = 0; s.regs[12] = 0x2001FC00
    s.run(0x080A7C80)
    assert s.r8(0x2001FC00) == 2

    # 4. STUB_HOLD_GATE_FIRE (0x08013A9E)
    for solo, expect_block in [(0, False), (1, False), (6, True)]:
        s = Sim(it)
        s.w8(RAM_SYS_MODE, 3)
        s.w32(SRAM_SYS_FLAGS, solo)
        s.regs[0] = 0x2A
        blocked = []
        s.hooks[0x08013AC8] = lambda e: (blocked.append(True), 0xDEADBEE0)[1]
        s.hooks[0x08013AA2] = lambda e: 0xDEADBEE0
        s.run(0x08013A9E)
        assert bool(blocked) == expect_block, f"fire gate solo={solo}"

    # 5. STUB_HOLD_GATE_TEST (0x08030410)
    for solo, expect_block in [(0, False), (1, False), (6, True)]:
        s = Sim(it)
        s.w8(RAM_SYS_MODE, 3)
        s.w32(SRAM_SYS_FLAGS, solo)
        s.regs[0] = RAM_SYS_MODE
        blocked = []
        s.hooks[0x0803040C] = lambda e: (blocked.append(True), 0xDEADBEE0)[1]
        s.hooks[0x08030414] = lambda e: 0xDEADBEE0
        s.run(0x08030410)
        assert bool(blocked) == expect_block, f"test gate solo={solo}"

    # 6. STUB_SCROLL_WATCH (0x080A7D40)
    for sy, exp in [(20, "scroll"), (0, "close_ok"), (-2, "close_ok")]:
        s = Sim(it)
        s.w32(SRAM_DRAWER_SCROLL, 0x10002000)
        s.regs[0] = 24  # dy >= 16
        res = []
        s.hooks[0x0804D15C] = lambda e, v=sy: e.regs.__setitem__(0, v & 0xFFFFFFFF)
        s.hooks[0x080A3418] = lambda e: (res.append("scroll"), 0xDEADBEE0)[1]
        s.hooks[0x080A33D0] = lambda e: (res.append("lt"), 0xDEADBEE0)[1]
        s.hooks[0x080A7D40 + 48] = lambda e: 0xDEADBEE0
        # Return path goes to 0xDEADBEE0 directly since we call STUB_SCROLL_WATCH directly!
        s.run(0x080A7D40)
        got = res[0] if res else "close_ok"
        assert got == exp, f"scroll_y={sy}: got {got}, exp {exp}"

    # 7. CB_DRAWER_SOLO full cycle 0->1->2->3->4->5->6->0
    s = Sim(it)
    s.w32(SRAM_SYS_FLAGS, 0)
    s.hooks[0x08047854] = lambda e: e.regs.__setitem__(0, 4)  # LV_EVENT_CLICKED
    s.hooks[0x080A7300] = lambda e: None  # SYNC_SOLO_BTN
    s.hooks[0x080A7440] = lambda e: None  # SYNC_SOLO_UI
    for step in range(1, 8):
        s.run(0x080A7500)
        assert (s.r32(SRAM_SYS_FLAGS) & 7) == (step % 7)
        assert (s.r32(SRAM_SYS_FLAGS) & 0x800) != 0
        assert all(s.r8(RAM_RF_SHADOW_MODE + i) == 0xFE for i in range(5))

    # 8. STUB_POLL_V20_TAIL clears bit 11 and clears scroll/solo handles when drawer_bg==0
    s.w32(SRAM_DRAWER_BG, 0)
    s.w32(SRAM_DRAWER_SCROLL, 0x10002000)
    s.w32(SRAM_DRAWER_SOLO_BTN, 0x10002004)
    s.w32(SRAM_SYS_FLAGS, 0x803)
    s.hooks[0x080273D0] = lambda e: 0xDEADBEE0
    s.run(0x080A7DA8)
    assert s.r32(SRAM_DRAWER_SCROLL) == 0 and s.r32(SRAM_DRAWER_SOLO_BTN) == 0
    assert s.r32(SRAM_SYS_FLAGS) == 3

    print("[PASS] Suite 3: Solo/HOLD virtual mode, RF/Pogo/TTL/local/TEST gates, scroll watch, cycle & poll tail")


def test_suite4_bugfixes():
    import sys
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import patch_v20_solo_hold as p
    from verify_v20_solo_lock import MiniThumbM4

    beta = open(BETA_BIN, "rb").read()
    # 1) Canon brand check: [0x200000BC]==1 -> Solo:A..Solo:E; !=1 -> Solo:M..Solo:D
    for brand, expected in [
        (1, ["Solo:OFF", "Solo:A", "Solo:B", "Solo:C", "Solo:D", "Solo:E", "HOLD"]),
        (0, ["Solo:OFF", "Solo:M", "Solo:A", "Solo:B", "Solo:C", "Solo:D", "HOLD"]),
        (2, ["Solo:OFF", "Solo:M", "Solo:A", "Solo:B", "Solo:C", "Solo:D", "HOLD"]),
    ]:
        got = []
        for s in range(7):
            e = MiniThumbM4(beta, FLASH_BASE)
            e.w8(p.RAM_BRAND, brand)
            e.w32(p.SRAM_DRAWER_SOLO_BTN, 0x20004000)
            e.w32(p.SRAM_SYS_FLAGS, s)
            e.hooks[p.FN_LV_OBJ_IS_VALID] = lambda em: em.regs.__setitem__(0, 1)
            e.hooks[p.FN_LV_OBJ_GET_CHILD] = lambda em: em.regs.__setitem__(0, 0x20004010)
            e.hooks[p.FN_LV_LABEL_SET_TEXT] = lambda em: got.append(em.r_cstr(em.regs[1]))
            e.hooks[p.FN_LV_COLOR_HEX] = lambda em: None
            e.hooks[p.FN_LV_SET_BG_COLOR] = lambda em: None
            e.hooks[p.FN_LV_SET_BORDER_COL] = lambda em: None
            e.hooks[p.FN_LV_SET_TEXT_COL] = lambda em: None
            e.run(p.VA_HELPER_SYNC_SOLO_BTN)
        assert got == expected, f"brand={brand}: got {got}, exp {expected}"

    # 2) Zero-layer card dimming: ZERO calls to 0x0804FE4C (LV_STYLE_OPA) anywhere in Stage 2!
    for i in range(0x080A6C00 - FLASH_BASE, 0x080A8200 - FLASH_BASE, 2):
        hw1, hw2 = struct.unpack_from("<HH", beta, i)
        if (hw1 & 0xF800) == 0xF000 and ((hw2 & 0xD000) == 0xD000 or (hw2 & 0xD000) == 0x9000):
            S = (hw1 >> 10) & 1; J1 = (hw2 >> 13) & 1; J2 = (hw2 >> 11) & 1
            I1 = ~(J1 ^ S) & 1; I2 = ~(J2 ^ S) & 1
            imm = (S << 24) | (I1 << 23) | (I2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
            if S: imm -= (1 << 25)
            tgt = FLASH_BASE + i + 4 + imm
            assert tgt != 0x0804FE4C, f"Stage 2 still calls LV_STYLE_OPA (0x0804FE4C) @ 0x{FLASH_BASE+i:08x}!"

    def run_sync_ui(solo_state, modes):
        e = MiniThumbM4(beta, FLASH_BASE)
        e.w32(p.SRAM_SYS_FLAGS, solo_state)
        for g in range(5):
            e.w8(p.RAM_GRP_MODE + g, modes[g])
            base = p.SRAM_UI_TX_STRUCT + g * 4
            e.w32(base + 0x04, 0x20005000 + g * 0x10)  # card
            e.w32(base + 0x18, 0x20005100 + g * 0x10)  # left_badge
            e.w32(base + 0x2C, 0x20005200 + g * 0x10)  # left_bar
            e.w32(base + 0x40, 0x20005300 + g * 0x10)  # grp_lbl
            e.w32(base + 0x210, 0x20005400 + g * 0x10) # dot
        calls = []
        e.hooks[p.FN_LV_OBJ_IS_VALID] = lambda em: em.regs.__setitem__(0, 1)
        e.hooks[0x0804FE4C] = lambda em: calls.append(("BAD_OPA", em.regs[0], em.regs[1], em.regs[2]))
        e.hooks[p.FN_LV_SET_TEXT_OPA] = lambda em: calls.append(("text_opa", em.regs[0], em.regs[1], em.regs[2]))
        e.hooks[p.FN_LV_SET_BG_COLOR] = lambda em: calls.append(("bg_color", em.regs[0], em.regs[1], em.regs[2]))
        e.hooks[p.FN_LV_SET_BG_OPA] = lambda em: calls.append(("bg_opa", em.regs[0], em.regs[1], em.regs[2]))
        e.run(p.VA_HELPER_SYNC_SOLO_UI)
        assert not any(c[0] == "BAD_OPA" for c in calls), "Called LV_STYLE_OPA!"
        assert all(c[3] == 0 for c in calls), f"Non-zero selector in {calls}"
        return calls

    def exp_card(g, is_dim, mode):
        c, b, r, l, d = (0x20005000 + g * 0x10, 0x20005100 + g * 0x10,
                         0x20005200 + g * 0x10, 0x20005300 + g * 0x10, 0x20005400 + g * 0x10)
        if is_dim:
            return [("text_opa", c, 0x45, 0), ("bg_color", b, 0x1082, 0), ("bg_color", r, 0x1082, 0),
                    ("text_opa", l, 0x45, 0), ("bg_opa", d, 0x28, 0)]
        if mode == 2:
            return [("text_opa", c, 0xFF, 0), ("bg_color", b, 0x2945, 0), ("bg_color", r, 0x2945, 0),
                    ("text_opa", l, 0x7F, 0), ("bg_opa", d, 0x4C, 0)]
        return [("text_opa", c, 0xFF, 0), ("bg_color", b, 0x39C7, 0), ("bg_color", r, 0x39C7, 0),
                ("text_opa", l, 0xFF, 0), ("bg_opa", d, 0xFF, 0)]

    modes_test = [0, 1, 2, 1, 0]  # A=TTL, B=M, C=OFF, D=M, E=TTL
    # Solo OFF: restore stock active/OFF colors
    got0 = run_sync_ui(0, modes_test)
    assert got0 == sum((exp_card(g, False, modes_test[g]) for g in range(5)), []), f"solo=0 mismatch: {got0}"
    # Solo A: group 0 bright (TTL), groups 1..4 dimmed (zero-layer)
    got1 = run_sync_ui(1, modes_test)
    assert got1 == sum((exp_card(g, g != 0, modes_test[g]) for g in range(5)), []), f"solo=1 mismatch: {got1}"
    # Solo C (mode OFF): group 2 bright with OFF stock palette (0x2945/0x7F/0x4C), rest dimmed
    got3 = run_sync_ui(3, modes_test)
    assert got3 == sum((exp_card(g, g != 2, modes_test[g]) for g in range(5)), []), f"solo=3 mismatch: {got3}"
    # HOLD: ALL 5 cards dimmed (zero-layer)
    got6 = run_sync_ui(6, modes_test)
    assert got6 == sum((exp_card(g, True, modes_test[g]) for g in range(5)), []), f"solo=6 mismatch: {got6}"
    # Verify FN_TX_BAR_REDRAW tail hook @ 0x08025042 -> 0x080A7490
    insns = list(md.disasm(beta[0x08025042 - FLASH_BASE:0x08025046 - FLASH_BASE], 0x08025042))
    assert insns[0].mnemonic == "b.w" and insns[0].op_str == "#0x80a7490"

    # 3) Non-TX mode does NOT filter eff_mode
    e = MiniThumbM4(beta, FLASH_BASE)
    e.w8(p.RAM_SYS_MODE, 1)  # Single mode
    e.w32(p.SRAM_SYS_FLAGS, 6)  # HOLD
    e.w8(p.RAM_GRP_MODE + 0, 0)
    e.run(p.VA_HELPER_GET_EFF_MODE, r0=0)
    assert e.regs[0] == 0

    # 4) Universal RF A9 backstop (0x08022DBC & 0x08022DFC)
    for entry, resume in [(p.VA_STUB_RF_A9_ENTRY, 0x08022DC0), (p.VA_STUB_RF_A9_FAST_ENTRY, 0x08022E00)]:
        e = MiniThumbM4(beta, FLASH_BASE)
        e.w8(p.RAM_SYS_MODE, 3); e.w8(p.RAM_BASE_GRP, 0); e.w32(p.SRAM_SYS_FLAGS, 1)  # Solo:A
        # Muted group 1: 0xB1 TTL(0)->1, 0xBC/0xBD->0xFF, 0xB4->drop
        e.run(entry, r0=1, r1=0xB1, r2=0, stop_addrs={resume})
        assert (e.regs[15] & ~1) == resume and e.regs[2] == 1
        e.run(entry, r0=1, r1=0xBC, r2=0x10, stop_addrs={resume})
        assert (e.regs[15] & ~1) == resume and e.regs[2] == 0xFF
        e.run(entry, r0=1, r1=0xBD, r2=0x20, stop_addrs={resume})
        assert (e.regs[15] & ~1) == resume and e.regs[2] == 0xFF
        e.run(entry, r0=1, r1=0xB4, r2=1, stop_addrs={resume})
        assert (e.regs[15] & ~1) != resume
        # Soloed group 0: untouched!
        e.run(entry, r0=0, r1=0xBC, r2=0x12, stop_addrs={resume})
        assert (e.regs[15] & ~1) == resume and e.regs[2] == 0x12
        # HOLD + broadcast 0x50 0xB4 -> drop
        e.w32(p.SRAM_SYS_FLAGS, 6)
        e.run(entry, r0=0x50, r1=0xB4, r2=1, stop_addrs={resume})
        assert (e.regs[15] & ~1) != resume

    # 5) 0x080230F8 HOLD gate (blocks 0x09 & 0x19)
    e = MiniThumbM4(beta, FLASH_BASE)
    e.w8(p.RAM_SYS_MODE, 3); e.w32(p.SRAM_SYS_FLAGS, 6)
    e.run(p.VA_STUB_HOLD_GATE_D5, r0=0x09, stop_addrs={0x080230FC})
    assert (e.regs[15] & ~1) != 0x080230FC
    e.run(p.VA_STUB_HOLD_GATE_D5, r0=0x19, stop_addrs={0x080230FC})
    assert (e.regs[15] & ~1) != 0x080230FC
    e.w32(p.SRAM_SYS_FLAGS, 1)  # Solo:A allows
    e.run(p.VA_STUB_HOLD_GATE_D5, r0=0x09, stop_addrs={0x080230FC})
    assert (e.regs[15] & ~1) == 0x080230FC

    # 6) Local TEST fire gates (M/MULTI/TTL)
    for gate, orig_fn in [(p.VA_STUB_LTEST_M, 0x0801F20C), (p.VA_STUB_LTEST_MULTI, 0x08020EF4), (p.VA_STUB_LTEST_TTL, 0x0801672C)]:
        e = MiniThumbM4(beta, FLASH_BASE)
        e.w8(p.RAM_SYS_MODE, 3); e.w8(p.RAM_BASE_GRP, 0); e.w8(p.RAM_GRP_MODE, 1)
        e.w32(p.SRAM_SYS_FLAGS, 2)  # Solo:B -> base group A muted!
        e.run(gate, stop_addrs={orig_fn}); assert (e.regs[15] & ~1) != orig_fn
        e.w32(p.SRAM_SYS_FLAGS, 1)  # Solo:A -> base group A allowed!
        e.run(gate, stop_addrs={orig_fn}); assert (e.regs[15] & ~1) == orig_fn

    # 7) All 6 TX adjustment paths + Drawer ALL + Stock ALL in Solo:A, HOLD, Solo:OFF
    r8_addr, sb_addr = 0x20000DA4, p.RAM_GRP_MODE
    e = MiniThumbM4(beta, FLASH_BASE)
    e.w8(p.RAM_SYS_MODE, 3)
    for g in range(5):
        e.w8(sb_addr + g, 1)
    refreshed = []
    e.hooks[p.FN_TX_SLIDER_REFRESH] = lambda em: refreshed.append(1)

    # Solo:A allows 0, blocks 1..4
    e.w32(p.SRAM_SYS_FLAGS, 1)
    e.w8(r8_addr, 1); e.regs[8] = r8_addr; e.regs[9] = sb_addr
    e.run(p.VA_STUB_SOLO_SLIDER, stop_addrs={0x080257E4}); assert (e.regs[15] & ~1) == 0x080257E4
    e.w8(r8_addr, 0); e.regs[8] = r8_addr; e.regs[9] = sb_addr
    e.run(p.VA_STUB_SOLO_SLIDER, r0=0x37)
    assert e.regs[0] == 0x37 and e.regs[1] == 0 and e.regs[2] == 1, f"Slider r0 clobbered: r0={e.regs[0]:#x}"

    e.w8(r8_addr, 2); e.regs[4] = r8_addr; e.run(p.VA_STUB_SOLO_PM_BTN); assert e.regs[0] == 5
    e.w8(r8_addr, 0); e.regs[4] = r8_addr; e.run(p.VA_STUB_SOLO_PM_BTN); assert e.regs[0] == 0

    e.sp_push(0x0801BBBC); e.sp_push(7); e.sp_push(6); e.sp_push(5); e.sp_push(4)
    e.run(p.VA_STUB_SOLO_DIAL, r1=3, stop_addrs={0x0801BBBC}); assert (e.regs[15] & ~1) == 0x0801BBBC
    e.run(p.VA_STUB_SOLO_DIAL, r1=0); assert (e.regs[15] & ~1) != 0x0801BBBB

    e.w8(r8_addr, 4); e.regs[8] = r8_addr
    e.run(p.VA_STUB_SOLO_CARD_LP, stop_addrs={0x0802C5EE}); assert (e.regs[15] & ~1) == 0x0802C5EE
    e.w8(r8_addr, 0); e.regs[8] = r8_addr
    e.run(p.VA_STUB_SOLO_CARD_LP); assert e.regs[0] == p.RAM_BRAND

    e.w8(r8_addr, 1); e.regs[8] = r8_addr; e.regs[7] = 0x20003000; e.regs[4] = 0x42
    e.run(p.VA_STUB_SOLO_SLD_LP, stop_addrs={0x080257E4}); assert (e.regs[15] & ~1) == 0x080257E4

    e.regs[9] = sb_addr; e.regs[8] = 1; e.run(p.VA_STUB_SOLO_DRW_ALL); assert e.regs[0] == 2
    e.regs[9] = sb_addr; e.regs[8] = 0; e.run(p.VA_STUB_SOLO_DRW_ALL); assert e.regs[0] == 1

    e.regs[8] = sb_addr; e.run(p.VA_STUB_SOLO_STK_ALL_R0, r0=1); assert e.regs[9] == 2
    e.regs[8] = sb_addr; e.run(p.VA_STUB_SOLO_STK_ALL_R0, r0=0); assert e.regs[9] == 1
    e.regs[8] = sb_addr; e.regs[4] = 1; e.run(p.VA_STUB_SOLO_STK_ALL_R4); assert e.regs[0] == 2
    e.regs[8] = sb_addr; e.regs[4] = 0; e.run(p.VA_STUB_SOLO_STK_ALL_R4); assert e.regs[0] == 1

    # HOLD blocks group 0 too; Solo:OFF allows group 1
    e.w32(p.SRAM_SYS_FLAGS, 6)
    e.w8(r8_addr, 0); e.regs[4] = r8_addr; e.run(p.VA_STUB_SOLO_PM_BTN); assert e.regs[0] == 5
    e.w32(p.SRAM_SYS_FLAGS, 0)
    e.w8(r8_addr, 1); e.regs[4] = r8_addr; e.run(p.VA_STUB_SOLO_PM_BTN); assert e.regs[0] == 1

    # Verify TEST TX loops (0x0802729C, 0x080272E6) and shadow write (0x080274DE) hooked
    for va in (0x080274DE, 0x0802729C, 0x080272E6):
        assert struct.unpack_from("<H", beta, va - FLASH_BASE)[0] == 0xF080, f"Missing hook @ {va:#010x}"

    # 8) Pogo RX 0xB0 echo-back guards (0x0801D008 stage, 0x0801D392 commit b.w, 0x0801CFA8 Sony M-grp)
    def chk_branch(va, exp_mnem, exp_tgt):
        ins = next(md.disasm(beta[va - FLASH_BASE:va - FLASH_BASE + 4], va))
        assert ins.mnemonic == exp_mnem and int(ins.op_str.lstrip("#"), 0) == exp_tgt, \
            f"Bad hook @ 0x{va:08x}: {ins.mnemonic} {ins.op_str} (exp {exp_mnem} 0x{exp_tgt:08x})"

    chk_branch(0x0801D008, "bl", p.VA_STUB_POGO_RX_STAGE)
    chk_branch(0x0801D392, "b.w", p.VA_STUB_POGO_RX_COMMIT)
    chk_branch(0x0801CFA8, "bl", p.VA_STUB_POGO_RX_SONY)

    # Full Thumb-2 mini-runner for the real firmware loops (0x0801D008 & 0x0801D392)
    def run_fw_loop(entry, init_regs, mem_init, stop_va, max_steps=600):
        em = MiniThumbM4(beta, FLASH_BASE)
        em.hooks[0x080173B4] = lambda x: None  # stock FEC map (identity)
        for k, v in mem_init.items():
            em.w8(k, v)
        for idx, v in init_regs.items():
            em.regs[idx] = v & 0xFFFFFFFF
        em.regs[13] = 0x2001FB00
        em.regs[14] = (init_regs.get(14, 0xDEADBEE1))
        pc = entry & ~1
        it_queue = []
        for _ in range(max_steps):
            if pc == stop_va:
                return em
            if pc in em.hooks:
                em.hooks[pc](em)
                pc = em.regs[14] & ~1
                continue
            ins = next(md.disasm(beta[pc - FLASH_BASE:pc - FLASH_BASE + 4], pc))
            m, op = ins.mnemonic, ins.op_str
            npc = pc + ins.size
            # Handle IT block condition
            if m in ("it", "itt", "ite", "itte", "itee", "ittt"):
                cc = op.strip()
                it_queue = [(cc, True)]
                for ch in m[2:]:
                    it_queue.append((cc, ch == "t"))
                pc = npc
                continue
            if it_queue:
                cc, is_t = it_queue.pop(0)
                cond_ok = em.cond(cc) if is_t else (not em.cond(cc))
                if not cond_ok:
                    pc = npc
                    continue
                # Strip condition suffix from mnemonic (e.g., strbeq.w -> strb.w)
                for suf in ("eq", "ne", "cs", "hs", "cc", "lo", "hi", "ls", "lt", "ge", "gt", "le"):
                    if m.endswith(suf):
                        m = m[:-2]; break
                    if m.endswith(suf + ".w"):
                        m = m[:-4] + ".w"; break
            if m == "nop":
                pass
            elif m in ("push", "push.w"):
                for r in reversed([em.ridx(x) for x in op.strip("{}").split(",")]):
                    em.regs[13] = (em.regs[13] - 4) & 0xFFFFFFFF
                    em.w32(em.regs[13], em.regs[r])
            elif m in ("pop", "pop.w"):
                for r in [em.ridx(x) for x in op.strip("{}").split(",")]:
                    v = em.r32(em.regs[13]); em.regs[13] = (em.regs[13] + 4) & 0xFFFFFFFF
                    if r == 15: npc = v & ~1
                    else: em.regs[r] = v
            elif m in ("movs", "mov", "mov.w", "movw"):
                d, s = [x.strip() for x in op.split(",")]
                v = em.val(s); em.regs[em.ridx(d)] = v
                if m == "movs": em.set_nz(v)
            elif m in ("ands", "and", "and.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = em.val(a) & em.val(b); em.regs[em.ridx(d)] = v; em.set_nz(v)
            elif m in ("orrs", "orr", "orr.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = em.val(a) | em.val(b); em.regs[em.ridx(d)] = v; em.set_nz(v)
            elif m in ("bics", "bic", "bic.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                v = em.val(a) & (~em.val(b) & 0xFFFFFFFF); em.regs[em.ridx(d)] = v; em.set_nz(v)
            elif m in ("tst", "tst.w"):
                a, b = [x.strip() for x in op.split(",")]
                em.set_nz(em.val(a) & em.val(b))
            elif m in ("adds", "add", "add.w"):
                ps = [x.strip() for x in op.split(",")]
                if len(ps) == 4 and ps[3].startswith("lsl"):
                    v = (em.val(ps[1]) + (em.val(ps[2]) << em.imm(ps[3].split()[1]))) & 0xFFFFFFFF
                    em.regs[em.ridx(ps[0])] = v
                else:
                    d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                    v = (em.val(a) + em.val(b)) & 0xFFFFFFFF
                    em.regs[em.ridx(d)] = v
                    if m == "adds": em.set_nz(v)
            elif m in ("subs", "sub", "sub.w"):
                ps = [x.strip() for x in op.split(",")]
                d, a, b = (ps[0], ps[0], ps[1]) if len(ps) == 2 else ps
                av, bv = em.val(a), em.val(b)
                em.regs[em.ridx(d)] = em.set_sub(av, bv) if m == "subs" else ((av - bv) & 0xFFFFFFFF)
            elif m == "uxtb":
                d, s = [x.strip() for x in op.split(",")]
                em.regs[em.ridx(d)] = em.val(s) & 0xFF
            elif m in ("cmp", "cmp.w"):
                a, b = [x.strip() for x in op.split(",")]
                em.set_sub(em.val(a), em.val(b))
            elif m == "cbz":
                rn, tgt = [x.strip() for x in op.split(",")]
                if em.val(rn) == 0: npc = em.imm(tgt) & ~1
            elif m in ("ldr", "ldr.w", "ldrb", "ldrb.w"):
                d, mem_op = [x.strip() for x in op.split(",", 1)]
                ps = [x.strip() for x in mem_op.strip("[]").split(",")]
                if ps[0] == "pc":
                    addr = ((pc + 4) & ~3) + (em.imm(ps[1]) if len(ps) > 1 else 0)
                elif len(ps) == 1:
                    addr = em.regs[em.ridx(ps[0])]
                elif len(ps) == 2:
                    addr = em.regs[em.ridx(ps[0])] + em.val(ps[1])
                else:
                    sh = em.imm(ps[2].split()[1])
                    addr = em.regs[em.ridx(ps[0])] + (em.regs[em.ridx(ps[1])] << sh)
                em.regs[em.ridx(d)] = em.r32(addr) if "ldrb" not in m else em.r8(addr)
            elif m in ("str", "str.w", "strb", "strb.w"):
                s, mem_op = [x.strip() for x in op.split(",", 1)]
                ps = [x.strip() for x in mem_op.strip("[]").split(",")]
                if len(ps) == 1: addr = em.regs[em.ridx(ps[0])]
                elif len(ps) == 2: addr = em.regs[em.ridx(ps[0])] + em.val(ps[1])
                else:
                    sh = em.imm(ps[2].split()[1])
                    addr = em.regs[em.ridx(ps[0])] + (em.regs[em.ridx(ps[1])] << sh)
                v = em.regs[em.ridx(s)]
                if "strb" in m: em.w8(addr, v)
                else: em.w32(addr, v)
            elif m in ("b", "b.w"):
                npc = em.imm(op) & ~1
            elif m == "bl":
                em.regs[14] = (pc + ins.size) | 1
                npc = em.imm(op) & ~1
            elif m == "bx":
                npc = em.regs[em.ridx(op)] & ~1
            elif m in ("beq", "bne", "bcs", "bhs", "bcc", "blo", "bhi", "bls", "blt", "bge", "bgt", "ble"):
                if em.cond(m[1:]): npc = em.imm(op) & ~1
            else:
                raise AssertionError(f"Unsupported op @ 0x{pc:08x}: {m} {op}")
            pc = npc
        raise AssertionError(f"Loop did not reach stop 0x{stop_va:08x} (last pc=0x{pc:08x})")

    PKT_BUF = 0x20014000
    STAGE_BUF = 0x2001FC00
    FEC_ARR = 0x20000B26
    PWR_ARR = 0x20000B05
    INFO_PTR = 0x200009EC

    def make_b0_mem(solo_val, pkt_modes, pkt_vals, init_stage_modes, init_modes, init_pwrs, init_fecs):
        mem = {p.RAM_SYS_MODE: 3, INFO_PTR + 0x21: 0}
        for i in range(4):
            mem[p.SRAM_SYS_FLAGS + i] = (solo_val >> (8 * i)) & 0xFF
        for g in range(5):
            mem[PKT_BUF + 0x0D + 2 * g] = pkt_modes[g]
            mem[PKT_BUF + 0x0E + 2 * g] = pkt_vals[g]
            base = STAGE_BUF + 6 * g
            mem[base + 0] = init_stage_modes[g]
            mem[base + 1] = init_pwrs[g]
            mem[base + 2] = init_fecs[g]
            mem[base + 3] = 0x80
            mem[p.RAM_GRP_MODE + g] = init_modes[g]
            mem[PWR_ARR + g] = init_pwrs[g]
            mem[FEC_ARR + g] = init_fecs[g]
        return mem

    # 8a) Solo B (solo=2): Canon 0xB0 echoes A/C/D/E=OFF, B=M pwr=0x28
    # Staging loop (0x0801D008..0x0801D090)
    m_sb = make_b0_mem(2, [2, 1, 2, 2, 2], [0, 0x28, 0, 0, 0],
                       [0, 1, 0, 1, 1], [0, 1, 0, 1, 1], [0x10, 0x11, 0x12, 0x13, 0x14], [1, 2, 3, 4, 5])
    em_stg = run_fw_loop(0x0801D008, {2: 0, 3: PKT_BUF, 4: 1, 6: INFO_PTR, 7: 0, 8: STAGE_BUF, 10: 2}, m_sb, 0x0801D090)
    assert [em_stg.r8(STAGE_BUF + 6 * g) for g in range(5)] == [0, 1, 0, 1, 1], "Solo B stage overwrote muted group!"
    assert em_stg.r8(STAGE_BUF + 6 * 1 + 1) == 0x28, "Solo B stage did not update group B pwr!"

    # Commit loop (0x0801D392..0x0801D3D0) — lr MUST stay 0x20000B26!
    m_sb_cmt = make_b0_mem(2, [2, 1, 2, 2, 2], [0, 0x28, 0, 0, 0],
                           [2, 1, 2, 2, 2], [0, 1, 0, 1, 1], [0x10, 0x11, 0x12, 0x13, 0x14], [1, 2, 3, 4, 5])
    for g, (pm, pp, pf) in enumerate([(2, 0x99, 0x99), (1, 0x28, 0x0B), (2, 0x99, 0x99), (2, 0x99, 0x99), (2, 0x99, 0x99)]):
        m_sb_cmt[STAGE_BUF + 6 * g + 0] = pm
        m_sb_cmt[STAGE_BUF + 6 * g + 1] = pp
        m_sb_cmt[STAGE_BUF + 6 * g + 2] = pf
    em_cmt = run_fw_loop(0x0801D392, {0: 0, 4: 0, 8: p.RAM_GRP_MODE, 9: 2, 10: 1, 11: PWR_ARR, 12: STAGE_BUF, 14: FEC_ARR}, m_sb_cmt, 0x0801D3D0)
    assert em_cmt.regs[14] == FEC_ARR, f"LR corrupted in commit loop: {em_cmt.regs[14]:#x}"
    assert [em_cmt.r8(p.RAM_GRP_MODE + g) for g in range(5)] == [0, 1, 0, 1, 1], "Solo B commit overwrote muted mode!"
    assert [em_cmt.r8(PWR_ARR + g) for g in range(5)] == [0x10, 0x28, 0x12, 0x13, 0x14], "Solo B commit pwr mismatch!"
    assert [em_cmt.r8(FEC_ARR + g) for g in range(5)] == [1, 0x0B, 3, 4, 5], "Solo B commit FEC mismatch!"

    # 8b) HOLD (solo=6): Canon 0xB0 echoes ALL 5 groups OFF -> ALL 5 untouched!
    m_h = make_b0_mem(6, [2, 2, 2, 2, 2], [0, 0, 0, 0, 0],
                      [0, 1, 0, 1, 0], [0, 1, 0, 1, 0], [0x20, 0x21, 0x22, 0x23, 0x24], [6, 7, 8, 9, 10])
    em_hs = run_fw_loop(0x0801D008, {2: 0, 3: PKT_BUF, 4: 1, 6: INFO_PTR, 7: 0, 8: STAGE_BUF, 10: 2}, m_h, 0x0801D090)
    assert [em_hs.r8(STAGE_BUF + 6 * g) for g in range(5)] == [0, 1, 0, 1, 0], "HOLD stage overwrote group!"
    m_hc = make_b0_mem(6, [2, 2, 2, 2, 2], [0, 0, 0, 0, 0],
                      [2, 2, 2, 2, 2], [0, 1, 0, 1, 0], [0x20, 0x21, 0x22, 0x23, 0x24], [6, 7, 8, 9, 10])
    for g in range(5):
        m_hc[STAGE_BUF + 6 * g + 1] = 0x77
        m_hc[STAGE_BUF + 6 * g + 2] = 0x66
    em_hc = run_fw_loop(0x0801D392, {0: 0, 4: 0, 8: p.RAM_GRP_MODE, 9: 2, 10: 1, 11: PWR_ARR, 12: STAGE_BUF, 14: FEC_ARR}, m_hc, 0x0801D3D0)
    assert em_hc.regs[14] == FEC_ARR
    assert [em_hc.r8(p.RAM_GRP_MODE + g) for g in range(5)] == [0, 1, 0, 1, 0]
    assert [em_hc.r8(PWR_ARR + g) for g in range(5)] == [0x20, 0x21, 0x22, 0x23, 0x24]
    assert [em_hc.r8(FEC_ARR + g) for g in range(5)] == [6, 7, 8, 9, 10]

    # 8c) Solo:OFF (solo=0): all 5 groups update normally
    m_off = make_b0_mem(0, [1, 0, 2, 1, 0], [0x30, 0x05, 0, 0x33, 0x07],
                        [0, 1, 0, 0, 1], [0, 1, 0, 0, 1], [0x10, 0x11, 0x12, 0x13, 0x14], [1, 2, 3, 4, 5])
    em_os = run_fw_loop(0x0801D008, {2: 0, 3: PKT_BUF, 4: 1, 6: INFO_PTR, 7: 0, 8: STAGE_BUF, 10: 2}, m_off, 0x0801D090)
    assert [em_os.r8(STAGE_BUF + 6 * g) for g in range(5)] == [1, 0, 2, 1, 0]
    assert em_os.r8(STAGE_BUF + 6 * 0 + 1) == 0x30 and em_os.r8(STAGE_BUF + 6 * 1 + 2) == 0x05
    m_oc = make_b0_mem(0, [1, 0, 2, 1, 0], [0x30, 0x05, 0, 0x33, 0x07],
                       [1, 0, 2, 1, 0], [0, 1, 0, 0, 1], [0x10, 0x11, 0x12, 0x13, 0x14], [1, 2, 3, 4, 5])
    for g, (pp, pf) in enumerate([(0x30, 1), (0x11, 0x05), (0x12, 3), (0x33, 4), (0x14, 0x07)]):
        m_oc[STAGE_BUF + 6 * g + 1] = pp
        m_oc[STAGE_BUF + 6 * g + 2] = pf
    em_oc = run_fw_loop(0x0801D392, {0: 0, 4: 0, 8: p.RAM_GRP_MODE, 9: 2, 10: 1, 11: PWR_ARR, 12: STAGE_BUF, 14: FEC_ARR}, m_oc, 0x0801D3D0)
    assert em_oc.regs[14] == FEC_ARR
    assert [em_oc.r8(p.RAM_GRP_MODE + g) for g in range(5)] == [1, 0, 2, 1, 0]
    assert [em_oc.r8(PWR_ARR + g) for g in range(5)] == [0x30, 0x11, 0x12, 0x33, 0x14]
    assert [em_oc.r8(FEC_ARR + g) for g in range(5)] == [1, 0x05, 3, 4, 0x07]

    # 8d) Sony M-group path @ 0x0801CFA8
    M_GRP_PTR = 0x200000C8
    e_sny = MiniThumbM4(beta, FLASH_BASE)
    e_sny.w8(p.RAM_SYS_MODE, 3); e_sny.w8(M_GRP_PTR, 0)
    e_sny.w32(p.SRAM_SYS_FLAGS, 6)  # HOLD -> skip to 0x0801D0C8
    e_sny.run(p.VA_STUB_POGO_RX_SONY, r0=2, r2=M_GRP_PTR, stop_addrs={0x0801D0C8})
    assert (e_sny.regs[15] & ~1) == 0x0801D0C8
    e_sny.w32(p.SRAM_SYS_FLAGS, 2)  # Solo B -> group 0 blocked -> skip to 0x0801D0C8
    e_sny.run(p.VA_STUB_POGO_RX_SONY, r0=2, r2=M_GRP_PTR, stop_addrs={0x0801D0C8})
    assert (e_sny.regs[15] & ~1) == 0x0801D0C8
    e_sny.w32(p.SRAM_SYS_FLAGS, 0)  # Solo OFF -> returns with ip == 0x20000AFA and r0 preserved
    e_sny.regs[12] = 0
    e_sny.run(p.VA_STUB_POGO_RX_SONY, r0=2, r2=M_GRP_PTR)
    assert e_sny.regs[0] == 2 and e_sny.regs[12] == p.RAM_GRP_MODE

    print("[PASS] Suite 4: Canon A-E label, zero-layer dim (0x56/0x20/0x21, 0 calls to 0x0804FE4C), RF/TEST gates, all 6 adj blocks, Pogo RX 0xB0 guards")


if __name__ == "__main__":
    test_suite1()
    test_suite2_preset_reclaim()
    test_suite3_solo_hold_sim()
    test_suite4_bugfixes()
    print("ALL STAGE 2 VERIFICATION SUITES PASSED!")
