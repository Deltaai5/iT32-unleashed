#!/usr/bin/env python3
"""
Verification Suite for Stage 1: beta/v1.9.2_x5c_ttl_fix/iT32_V1.18.bin
  Suite 1: Integrity, read-only baselines, MD5, protected regions, non-Canon X5 & X5C2 MCU2 0 B diff,
           boot SRAM ceiling 0x2001FF78, and X5C/X5C2 checksum updates.
  Suite 2: Real ARMv6-M (Thumb-1) simulation of X5C & X5C2:
           - Group A OFF preservation (`0x0800623C` / `0x08006368`)
           - Detached RF sync (`0x08006744` / `0x08006868`): TTL FEC sync via `cmd 0xBB`,
             shadow dedup, mode-transition invalidation (`0xFE`), M & OFF regression.
  Suite 3: Real ARMv7-M (Thumb-2) simulation of iT32 RX dispatcher `0x080268FC`:
           - `cmd 0xBB` with all 19 valid Canon FEC bytes on BOTH Canon and non-Canon brand tables
           - Invalid `cmd 0xBB` bytes ignored without corrupting `0x20000B2C`
           - Existing commands (`0xB1`, `0xB9`, `0xBC`, `0xC2`, `0xD1`, `0xD3`) unaffected.
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
V191_BIN = os.path.join(ROOT, "releases", "v1.9.1", "iT32_V1.18.bin")
BETA_BIN = os.path.join(ROOT, "beta", "v1.9.2_x5c_ttl_fix", "iT32_V1.18.bin")

FLASH_BASE = 0x0800C000
X5_BASE = 0x08002000
BODY_SIZE = 0x0E1000
CANON_FEC_TBL = [0x18, 0x15, 0x13, 0x10, 0x0D, 0x0B, 0x08, 0x05, 0x03, 0x00,
                 0xFD, 0xFB, 0xF8, 0xF5, 0xF3, 0xF0, 0xED, 0xEB, 0xE8]
NON_CANON_FEC_TBL = [0x12, 0x10, 0x0E, 0x0C, 0x0A, 0x08, 0x06, 0x04, 0x02, 0x00,
                     0xFE, 0xFC, 0xFA, 0xF8, 0xF6, 0xF4, 0xF2, 0xF0, 0xEE]


class MiniArm:
    """Minimal Thumb-1 / Thumb-2 executor for unit-simulating our exact patched machine code."""
    def __init__(self, image: bytes, base_va: int):
        self.img = image
        self.base = base_va
        self.md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        self.regs = [0] * 16
        self.mem = {}
        self.n = self.z = self.c = self.v = 0
        self.hooks = {}  # addr -> fn(emu) -> return_pc or None (to pop lr)

    def read8(self, addr: int) -> int:
        if self.base <= addr < self.base + len(self.img):
            return self.img[addr - self.base]
        return self.mem.get(addr, 0)

    def write8(self, addr: int, val: int):
        self.mem[addr] = val & 0xFF

    def read32(self, addr: int) -> int:
        return sum(self.read8(addr + i) << (8 * i) for i in range(4))

    def write32(self, addr: int, val: int):
        for i in range(4):
            self.write8(addr + i, (val >> (8 * i)) & 0xFF)

    def set_nz(self, val: int):
        v = val & 0xFFFFFFFF
        self.n = (v >> 31) & 1
        self.z = 1 if v == 0 else 0

    def set_sub_flags(self, a: int, b: int):
        a &= 0xFFFFFFFF; b &= 0xFFFFFFFF
        res = (a - b) & 0xFFFFFFFF
        self.set_nz(res)
        self.c = 1 if a >= b else 0
        self.v = 1 if ((a ^ b) & (a ^ res) & 0x80000000) else 0
        return res

    def cond_ok(self, cond: str) -> bool:
        return {
            "eq": self.z == 1,
            "ne": self.z == 0,
            "cs": self.c == 1, "hs": self.c == 1,
            "cc": self.c == 0, "lo": self.c == 0,
            "hi": self.c == 1 and self.z == 0,
            "ls": self.c == 0 or self.z == 1,
            "mi": self.n == 1,
            "pl": self.n == 0,
        }[cond]

    def run(self, start_va: int, sp: int = 0x20000A00, max_steps: int = 20000):
        SENTINEL = 0xDEADBEE0
        self.regs[13] = sp
        self.regs[14] = SENTINEL | 1
        pc = start_va & ~1
        for _ in range(max_steps):
            if pc == SENTINEL:
                return
            if pc in self.hooks:
                ret = self.hooks[pc](self)
                pc = (self.regs[14] if ret is None else ret) & ~1
                continue
            off = pc - self.base
            ins = next(self.md.disasm(self.img[off:off + 4], pc))
            m, op = ins.mnemonic, ins.op_str
            next_pc = pc + ins.size

            def r_idx(s):
                s = s.strip()
                return {"sp": 13, "lr": 14, "pc": 15, "ip": 12, "sb": 9, "sl": 10, "fp": 11}.get(s) or int(s[1:])

            def imm(s):
                return int(s.strip().lstrip("#"), 0)

            if m == "nop":
                pass
            elif m == "push":
                rl = [r_idx(x) for x in op.strip("{}").split(",")]
                for r in reversed(rl):
                    self.regs[13] -= 4
                    self.write32(self.regs[13], self.regs[r])
            elif m == "pop":
                rl = [r_idx(x) for x in op.strip("{}").split(",")]
                for r in rl:
                    val = self.read32(self.regs[13])
                    self.regs[13] += 4
                    if r == 15:
                        next_pc = val & ~1
                    else:
                        self.regs[r] = val
            elif m in ("movs", "mov"):
                dst, src = [x.strip() for x in op.split(",")]
                val = imm(src) if src.startswith("#") else self.regs[r_idx(src)]
                self.regs[r_idx(dst)] = val & 0xFFFFFFFF
                if m == "movs":
                    self.set_nz(val)
            elif m in ("adds", "add"):
                parts = [x.strip() for x in op.split(",")]
                if len(parts) == 2:
                    dst, src = parts
                    a = self.regs[r_idx(dst)]
                    b = imm(src) if src.startswith("#") else self.regs[r_idx(src)]
                else:
                    dst, rn, src = parts
                    a = self.regs[r_idx(rn)]
                    b = imm(src) if src.startswith("#") else self.regs[r_idx(src)]
                self.regs[r_idx(dst)] = (a + b) & 0xFFFFFFFF
                if m == "adds":
                    self.set_nz(self.regs[r_idx(dst)])
            elif m in ("subs", "sub", "sub.w"):
                parts = [x.strip() for x in op.split(",")]
                if len(parts) == 2:
                    dst, src = parts
                    a = self.regs[r_idx(dst)]
                    b = imm(src) if src.startswith("#") else self.regs[r_idx(src)]
                else:
                    dst, rn, src = parts
                    a = self.regs[r_idx(rn)]
                    b = imm(src) if src.startswith("#") else self.regs[r_idx(src)]
                self.regs[r_idx(dst)] = self.set_sub_flags(a, b) if m == "subs" else ((a - b) & 0xFFFFFFFF)
            elif m == "uxtb":
                dst, src = [x.strip() for x in op.split(",")]
                self.regs[r_idx(dst)] = self.regs[r_idx(src)] & 0xFF
            elif m == "sxtb":
                dst, src = [x.strip() for x in op.split(",")]
                v = self.regs[r_idx(src)] & 0xFF
                self.regs[r_idx(dst)] = (v - 0x100) & 0xFFFFFFFF if v & 0x80 else v
            elif m == "rsbs":
                parts = [x.strip() for x in op.split(",")]
                dst, rn, src = (parts[0], parts[0], parts[1]) if len(parts) == 2 else parts
                av = imm(src) if src.startswith("#") else self.regs[r_idx(src)]
                bv = self.regs[r_idx(rn)]
                self.regs[r_idx(dst)] = self.set_sub_flags(av, bv)
            elif m == "cmp":
                a, b = [x.strip() for x in op.split(",")]
                av = self.regs[r_idx(a)]
                bv = imm(b) if b.startswith("#") else self.regs[r_idx(b)]
                self.set_sub_flags(av, bv)
            elif m == "ldr":
                dst, mem_op = [x.strip() for x in op.split(",", 1)]
                inner = mem_op.strip("[]")
                parts = [x.strip() for x in inner.split(",")]
                if parts[0] == "pc":
                    addr = ((pc + 4) & ~3) + (imm(parts[1]) if len(parts) > 1 else 0)
                else:
                    addr = self.regs[r_idx(parts[0])] + (imm(parts[1]) if len(parts) > 1 else 0)
                self.regs[r_idx(dst)] = self.read32(addr)
            elif m == "ldrb":
                dst, mem_op = [x.strip() for x in op.split(",", 1)]
                parts = [x.strip() for x in mem_op.strip("[]").split(",")]
                if len(parts) == 1:
                    addr = self.regs[r_idx(parts[0])]
                elif parts[1].startswith("#"):
                    addr = self.regs[r_idx(parts[0])] + imm(parts[1])
                else:
                    addr = self.regs[r_idx(parts[0])] + self.regs[r_idx(parts[1])]
                self.regs[r_idx(dst)] = self.read8(addr)
            elif m == "strb":
                src, mem_op = [x.strip() for x in op.split(",", 1)]
                parts = [x.strip() for x in mem_op.strip("[]").split(",")]
                if len(parts) == 1:
                    addr = self.regs[r_idx(parts[0])]
                elif parts[1].startswith("#"):
                    addr = self.regs[r_idx(parts[0])] + imm(parts[1])
                else:
                    addr = self.regs[r_idx(parts[0])] + self.regs[r_idx(parts[1])]
                self.write8(addr, self.regs[r_idx(src)])
            elif m in ("b", "b.w"):
                next_pc = int(op.strip().lstrip("#"), 0) & ~1
            elif m == "bl":
                self.regs[14] = (pc + ins.size) | 1
                next_pc = int(op.strip().lstrip("#"), 0) & ~1
            elif m == "bx":
                next_pc = self.regs[r_idx(op)] & ~1
            elif m.startswith("b") and len(m) == 3 and m[1:] in ("eq", "ne", "cs", "hs", "cc", "lo", "hi", "ls", "mi", "pl", "gt", "ge", "le", "lt"):
                ok = {
                    "gt": (self.z == 0 and self.n == self.v),
                    "ge": (self.n == self.v),
                    "le": (self.z == 1 or self.n != self.v),
                    "lt": (self.n != self.v),
                }.get(m[1:])
                if ok is None:
                    ok = self.cond_ok(m[1:])
                if ok:
                    next_pc = int(op.strip().lstrip("#"), 0) & ~1
            else:
                raise RuntimeError(f"Unsupported insn @ 0x{pc:08x}: {m} {op}")
            pc = next_pc
        raise RuntimeError(f"Max steps exceeded at 0x{pc:08x}")


def test_suite1_integrity():
    orig = open(ORIG_BIN, "rb").read()
    v191 = open(V191_BIN, "rb").read()
    beta = open(BETA_BIN, "rb").read()

    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == "fb7063e25ebc0803b3a3d6edc4afcdf6"
    assert hashlib.md5(v191[:BODY_SIZE]).hexdigest() == "c6ad5a755e36feaaecb765eae7bdf7d9"
    assert len(beta) == 921640
    assert hashlib.md5(beta[:BODY_SIZE]).digest() == beta[BODY_SIZE:BODY_SIZE + 16]
    assert beta[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:]
    # Vector table & IGBT LUTs untouched
    assert beta[:0x280] == v191[:0x280]
    assert beta[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == v191[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]
    # Non-Canon X5 sub-firmwares & X5C2 MCU2 0 B diff
    assert beta[0x0A0000:0x0B8000] == v191[0x0A0000:0x0B8000]  # X5N, X5O, X5F
    assert beta[0x0C1000:0x0D3000] == v191[0x0C1000:0x0D3000]  # X5S, X5L
    assert beta[0x0DC800:0x0E1000] == v191[0x0DC800:0x0E1000]  # X5C2 MCU2
    # Boot SRAM ceiling unchanged
    assert struct.unpack_from("<I", beta, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78
    # Checksum delta
    assert sum(beta[0x0B8000:0x0C1000]) != sum(v191[0x0B8000:0x0C1000])
    assert sum(beta[0x0D3000:0x0DC800]) != sum(v191[0x0D3000:0x0DC800])
    print("[PASS] Suite 1: Integrity, MD5, protected regions, X5 isolation, SRAM ceiling")


def test_suite2_x5_sim():
    beta = open(BETA_BIN, "rb").read()
    for name, off, size, ngrp, sync_va, rf_va, dly_va, off_chk_va in [
        ("X5C",  0x0B8000, 0x9000, 5, 0x08006744, 0x0800630C, 0x08009FEA, 0x0800623C),
        ("X5C2", 0x0D3000, 0x9800, 4, 0x08006868, 0x08006430, 0x0800A4C2, 0x08006368),
    ]:
        img = beta[off:off + size]
        sent = []
        emu = MiniArm(img, X5_BASE)
        emu.hooks[rf_va] = lambda e: sent.append((e.regs[0], e.regs[1], e.regs[2]))
        emu.hooks[dly_va] = lambda e: None

        # Init RAM: groups 0..ngrp-1 in TTL(0) with FEC=0, shadow mode=0xFE, shadow fec/pwr=0xFE
        for g in range(ngrp):
            emu.write8(0x20000169 + g, 0)
            emu.write8(0x2000017C + g, 0)
            emu.write8(0x2000016F + g, 0x30)
            emu.write8(0x200001A5 + g, 0xFE)
            emu.write8(0x200001AA + g, 0xFE)

        # Pass 1: Initial TTL sync emits B1=0 and BB=0x00 for all groups
        sent.clear()
        emu.run(sync_va)
        for g in range(ngrp):
            assert (g, 0xB1, 0) in sent, f"{name} missing B1=0 for grp {g}: {sent}"
            assert (g, 0xBB, 0x00) in sent, f"{name} missing BB=0x00 for grp {g}: {sent}"

        # Pass 2: Unchanged -> 0 packets
        sent.clear()
        emu.run(sync_va)
        assert sent == [], f"{name} duplicate RF packets: {sent}"

        # Pass 3: Change FEC on grp 0 (+0.3 -> 0xFD), grp 1 (+3.0 -> 0xE8), grp 2 (-3.0 -> 0x18)
        emu.write8(0x2000017C + 0, 0xFD)
        emu.write8(0x2000017C + 1, 0xE8)
        emu.write8(0x2000017C + 2, 0x18)
        sent.clear()
        emu.run(sync_va)
        assert sent == [(0, 0xBB, 0xFD), (1, 0xBB, 0xE8), (2, 0xBB, 0x18)], f"{name} bad TTL FEC sync: {sent}"

        # Pass 4: Set grp 0 to OFF (2), grp 1 to M (1, 0x46=1/128), then grp 1 back to TTL (0, 0xE8)
        emu.write8(0x20000169 + 0, 2)
        emu.write8(0x20000169 + 1, 1)
        emu.write8(0x2000016F + 1, 0x46)
        sent.clear()
        emu.run(sync_va)
        assert (0, 0xB1, 1) in sent and (0, 0xBC, 0xFF) in sent, f"{name} OFF fail: {sent}"
        assert (1, 0xBC, 0x46) in sent, f"{name} M fail: {sent}"

        # Switch grp 1 back to TTL (same FEC 0xE8 -> must STILL resend 0xBB because shadow was invalidated!)
        emu.write8(0x20000169 + 1, 0)
        sent.clear()
        emu.run(sync_va)
        assert (1, 0xBB, 0xE8) in sent, f"{name} TTL re-entry did not resend BB: {sent}"

        # Group A OFF check: verify NOP at beq avoids overwriting r7[0]=2
        emu2 = MiniArm(img, X5_BASE)
        emu2.regs[7] = 0x20000169
        emu2.regs[0] = 1
        emu2.write8(0x20000169, 2)
        # Execute just the instructions from off_chk_va up to the post-if merge point
        off_end = 0x0800624C if name == "X5C" else 0x08006376
        emu2.hooks[off_end] = lambda e: 0xDEADBEE0
        emu2.run(off_chk_va)
        assert emu2.read8(0x20000169) == 2, f"{name} Group A OFF was overwritten to {emu2.read8(0x20000169)}!"
        print(f"[PASS] Suite 2 ({name}): Detached TTL FEC 0xBB sync, dedup, mode-transition resend, Group A OFF kept")


def test_suite3_it32_rx_bb():
    beta = open(BETA_BIN, "rb").read()
    it = beta[:0x0A0000]
    for brand_name, tbl in [("Canon", CANON_FEC_TBL), ("Sony/Nikon", NON_CANON_FEC_TBL)]:
        for idx, canon_val in enumerate(CANON_FEC_TBL):
            emu = MiniArm(it, FLASH_BASE)
            for i, v in enumerate(tbl):
                emu.write8(0x200000DE + i, v)
            emu.write8(0x20000B2C, 0xAA)
            emu.regs[4] = 0x20000828
            emu.regs[1] = 0xBB
            emu.regs[2] = canon_val
            emu.hooks[0x08026F04] = lambda e: 0xDEADBEE0
            emu.hooks[0x08026F00] = lambda e: (_ for _ in ()).throw(AssertionError("unexpected ignore"))
            emu.run(0x0802690A)
            assert emu.read8(0x20000B2C) == tbl[idx], f"{brand_name} idx={idx}: got {hex(emu.read8(0x20000B2C))}"
            assert emu.read8(0x2001FE82) == canon_val, f"{brand_name} idx={idx}: SRAM_RX_CAM_FEC mismatch!"
            assert emu.read8(0x20000828 + 0x1B) == 1

    # Invalid byte ignored
    emu = MiniArm(it, FLASH_BASE)
    for i, v in enumerate(CANON_FEC_TBL):
        emu.write8(0x200000DE + i, v)
    emu.write8(0x20000B2C, 0x55)
    emu.regs[4] = 0x20000828
    emu.regs[1] = 0xBB
    emu.regs[2] = 0x99
    ignored = []
    emu.hooks[0x08026F00] = lambda e: (ignored.append(True), 0xDEADBEE0)[1]
    emu.run(0x0802690A)
    assert ignored and emu.read8(0x20000B2C) == 0x55 and emu.read8(0x20000828 + 0x1B) == 0

    # 0xB1 clears SRAM_RX_CAM_FEC and returns r0 = 1
    emu_b1 = MiniArm(it, FLASH_BASE)
    emu_b1.write8(0x2001FE82, 0x18)
    emu_b1.regs[4] = 0x20000828
    emu_b1.regs[1] = 0xB1
    emu_b1.hooks[0x0802690E] = lambda e: 0xDEADBEE0
    emu_b1.run(0x0802690A)
    assert emu_b1.regs[0] == 1 and emu_b1.read8(0x2001FE82) == 0, "0xB1 must clear SRAM_RX_CAM_FEC!"

    # Non-0xBB command passes through untouched with r0 = r1 - 0xB0
    for cmd in [0xB1, 0xB2, 0xB9, 0xBC, 0xC2, 0xD1, 0xD3, 0xD5]:
        emu = MiniArm(it, FLASH_BASE)
        emu.regs[4] = 0x20000828
        emu.regs[1] = cmd
        emu.hooks[0x0802690E] = lambda e: 0xDEADBEE0
        emu.run(0x0802690A)
        assert emu.regs[0] == cmd - 0xB0

    print("[PASS] Suite 3: iT32 RX cmd 0xBB cross-brand (19x2 FEC + 0x2001FE82), 0xB1 clear, noise rejection, pass-through")


def test_suite4_residual_fec():
    beta = open(BETA_BIN, "rb").read()
    it = beta[:0x0A0000]
    cases = [
        # (desc, sys_mode, r4_payload, r0_disp_fec, cam_fec_2001FE82, expected_r0)
        ("Cam +1.0 synced -> 0 double-sub",     4, 0x90, 0x08, 0x08, 0x90),
        ("Cam +3.0 synced -> 0 double-sub",     4, 0x80, 0x18, 0x18, 0x80),
        ("Cam -2.0 synced -> 0 double-sub",     4, 0xA8, 0xF0, 0xF0, 0xA8),
        ("Cam 0.0, manual +3.0 -> exact 1x",    4, 0x98, 0x18, 0x00, 0x80),
        ("Cam +1.0, manual +2.0 -> delta +1.0", 4, 0x90, 0x10, 0x08, 0x88),
        ("Underflow clamp -> 0x00",             4, 0x10, 0x18, 0xE8, 0x00),
        ("Overflow clamp -> 0xE0",              4, 0xD0, 0xE8, 0x18, 0xE0),
        ("Out-of-range disp clamped to 0",      4, 0x90, 0x20, 0x00, 0x90),
        ("Non-RX ignores cam_fec",              0, 0x98, 0x18, 0x18, 0x80),
    ]
    for desc, sm, payload, disp, cam, exp in cases:
        emu = MiniArm(it, FLASH_BASE)
        emu.write8(0x20000828, sm)
        emu.write8(0x2001FE82, cam)
        # Simulate prologue stack frame `{r4, r5, r6, lr}` popped at 0x080A6B80 exit
        sp = 0x20000A00 - 16
        emu.write32(sp + 0, 0x4444)
        emu.write32(sp + 4, 0x5555)
        emu.write32(sp + 8, 0x6666)
        emu.write32(sp + 12, 0xDEADBEE1)
        emu.regs[4] = payload
        emu.regs[0] = disp
        emu.run(0x08025EF4, sp=sp)
        assert emu.regs[0] == exp, f"{desc}: got 0x{emu.regs[0]:02x}, exp 0x{exp:02x}"
        assert emu.regs[4] == 0x4444 and emu.regs[5] == 0x5555 and emu.regs[6] == 0x6666
    print("[PASS] Suite 4: Differential residual FEC (0x08025EF4 -> 0x080A6B80) all 9 cases")


if __name__ == "__main__":
    test_suite1_integrity()
    test_suite2_x5_sim()
    test_suite3_it32_rx_bb()
    test_suite4_residual_fec()
    print("ALL STAGE 1 VERIFICATION SUITES PASSED!")
