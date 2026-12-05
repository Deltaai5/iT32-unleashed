#!/usr/bin/env python3
"""
Independent Machine-Code & Integrity Verifier for patched_512_5grp_step01/iT32_V1.18.bin (V2)

Verifies:
  1) All 4 pristine/historical firmwares untouched (orig, 256, 512, 512_5grp)
  2) Structure, MD5 trailer, vector table, IGBT LUTs, non-Canon X5 untouched, X5C 3B diff
  3) Scope isolation: 1 batch-end + 10 wheel hooks verified; 19 non-wheel sites still call 0x0802e504 directly
  4) Full regression of 1/512 (1,692 vectors) + 5-group (color_dot, 5 callbacks, brand init, UI P/C)
  5) Extended boot zero-init stub simulation (exact 644B: 0x2001FC00..0x2001FE83 zeroed, stack/magic intact)
  6) End-to-end real Thumb-2 machine-code simulation of ALL 11 hooks across slow & accelerated spins:
       - Slow 1-by-1 clicks at 1/1 (TX Group E + Single): 3 clicks -> toggle + latch + 8B-aligned 0x08059290
       - Fast slam from 1/128 into 1/1 (N=30 accel calls in 1 batch): zero accidental count/toggle
       - Furious spinning at 1/1 (batches of N=8, 20, 24, 26, 30, 16, 30...): toggles ONCE on batch 3
         and stays LATCHED (0xFF) forever until wheel DOWN unlocks it!
       - Anti-accidental-trigger: 2 batches at 1/1 + wheel DOWN resets up_cnt=0
       - Full 0.1-stop 91-step sweep (1/1 <-> 1/512) & standalone HSS 1/16 hardware clamp
"""

import hashlib
import os
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import verify_512_5grp

ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
P256_BIN = os.path.join(ROOT, "patched_256", "iT32_V1.18.bin")
P512_BIN = os.path.join(ROOT, "patched_512", "iT32_V1.18.bin")
P5G_BIN  = os.path.join(ROOT, "patched_512_5grp", "iT32_V1.18.bin")
NEW_BIN  = os.path.join(ROOT, "patched_512_5grp_step01", "iT32_V1.18.bin")

FLASH_BASE = 0x0800C000
BODY_SIZE  = 0x0E1000
TOTAL_SIZE = 921640

X5C_FILE_OFF   = 0x0B8000
X5C_SIZE       = 0x9000
X5C_FLASH_BASE = 0x08002000

STEP_MODE_ADDR      = 0x20000115
STEP01_CNT_ADDR     = 0x2001FE80
STEP01_LOCK_ADDR    = 0x2001FE81
STUB_BATCH_END      = 0x0809D200
STUB_WHEEL_DN       = 0x0809D20E
STUB_WHEEL_UP       = 0x0809D222
STEPPER_ADDR        = 0x0802E504
SLIDER_REFRESH_ADDR = 0x08059290
POST_WHEEL_FN_ADDR  = 0x08020DF0

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


# ---------------------------------------------------------------------------
# Full Thumb-2 CPU Emulator (supports stack push/pop, IT blocks, TBB, cbz, etc.)
# ---------------------------------------------------------------------------
class WheelSim:
    def __init__(self, fw: bytes):
        self.fw = fw
        self.ram = bytearray(0x20000)  # 0x20000000..0x2001FFFF
        self.r = [0] * 16
        self.r[13] = 0x2001FB00
        self.N = self.Z = self.C = self.V = 0
        self.refresh_calls = []        # SP values on 0x08059290 entry
        self.post_wheel_calls = 0

    def read8(self, addr: int) -> int:
        if 0x20000000 <= addr < 0x20020000:
            return self.ram[addr - 0x20000000]
        if FLASH_BASE <= addr < FLASH_BASE + BODY_SIZE:
            return self.fw[addr - FLASH_BASE]
        raise RuntimeError(f"Invalid read8 @ 0x{addr:08x}")

    def read32(self, addr: int) -> int:
        if 0x20000000 <= addr <= 0x2001FFFC:
            return struct.unpack_from("<I", self.ram, addr - 0x20000000)[0]
        if FLASH_BASE <= addr <= FLASH_BASE + BODY_SIZE - 4:
            return struct.unpack_from("<I", self.fw, addr - FLASH_BASE)[0]
        raise RuntimeError(f"Invalid read32 @ 0x{addr:08x}")

    def write8(self, addr: int, val: int):
        assert 0x20000000 <= addr < 0x20020000, f"Invalid write8 @ 0x{addr:08x}"
        self.ram[addr - 0x20000000] = val & 0xFF

    def write32(self, addr: int, val: int):
        assert 0x20000000 <= addr <= 0x2001FFFC, f"Invalid write32 @ 0x{addr:08x}"
        struct.pack_into("<I", self.ram, addr - 0x20000000, val & 0xFFFFFFFF)

    def _set_sub_flags(self, a: int, b: int):
        a &= 0xFFFFFFFF; b &= 0xFFFFFFFF
        res = (a - b) & 0xFFFFFFFF
        self.N = (res >> 31) & 1
        self.Z = 1 if res == 0 else 0
        self.C = 1 if a >= b else 0
        self.V = 1 if (((a ^ b) & (a ^ res)) >> 31) else 0

    def _set_add_flags(self, a: int, b: int):
        a &= 0xFFFFFFFF; b &= 0xFFFFFFFF
        tot = a + b
        res = tot & 0xFFFFFFFF
        self.N = (res >> 31) & 1
        self.Z = 1 if res == 0 else 0
        self.C = 1 if tot > 0xFFFFFFFF else 0
        self.V = 1 if ((~(a ^ b) & (a ^ res)) >> 31) else 0

    def _cond_ok(self, cond: int) -> bool:
        return {
            0x0: self.Z == 1,
            0x1: self.Z == 0,
            0x2: self.C == 1,
            0x3: self.C == 0,
            0x8: self.C == 1 and self.Z == 0,
            0x9: self.C == 0 or self.Z == 1,
        }[cond]

    def run(self, start_pc: int, stop_addrs: set, max_steps: int = 1000) -> int:
        pc = start_pc & ~1
        it_queue = []
        for _ in range(max_steps):
            if pc in stop_addrs:
                return pc
            if pc == SLIDER_REFRESH_ADDR:
                self.refresh_calls.append(self.r[13])
                self.r[0] = 0xDEADB000; self.r[1] = 0xDEADB001
                self.r[2] = 0xDEADB002; self.r[3] = 0xDEADB003; self.r[12] = 0xDEADB00C
                pc = self.r[14] & ~1
                continue
            if pc == POST_WHEEL_FN_ADDR:
                self.post_wheel_calls += 1
                self.r[0] = 0xDEADC000; self.r[1] = 0xDEADC001; self.r[2] = 0xDEADC002
                pc = self.r[14] & ~1
                continue

            off = pc - FLASH_BASE
            hw1 = struct.unpack_from("<H", self.fw, off)[0]
            is32 = (hw1 >> 11) in (0x1D, 0x1E, 0x1F)
            inst_len = 4 if is32 else 2

            exec_this = True
            in_it = bool(it_queue)
            if in_it:
                c = it_queue.pop(0)
                exec_this = self._cond_ok(c)

            if not exec_this:
                pc += inst_len
                continue

            if not is32:
                if hw1 == 0xBF00:  # nop
                    pc += 2
                elif (hw1 & 0xFF00) == 0xBF00 and (hw1 & 0xF) != 0:  # IT block
                    firstcond = (hw1 >> 4) & 0xF
                    mask = hw1 & 0xF
                    it_queue = [firstcond]
                    bit0 = firstcond & 1
                    for shift in (3, 2, 1):
                        if (mask & ((1 << shift) - 1)) == 0:
                            break
                        b = (mask >> shift) & 1
                        it_queue.append(firstcond if b == bit0 else (firstcond ^ 1))
                    pc += 2
                elif (hw1 & 0xF800) == 0x2000:  # movs Rd, #imm8
                    rd = (hw1 >> 8) & 7; imm = hw1 & 0xFF
                    self.r[rd] = imm
                    if not in_it:
                        self.Z = 1 if imm == 0 else 0
                        self.N = 0
                    pc += 2
                elif (hw1 & 0xF800) == 0x2800:  # cmp Rn, #imm8
                    rn = (hw1 >> 8) & 7
                    self._set_sub_flags(self.r[rn], hw1 & 0xFF)
                    pc += 2
                elif (hw1 & 0xF800) == 0x3000:  # adds Rd, #imm8
                    rd = (hw1 >> 8) & 7; imm = hw1 & 0xFF
                    if not in_it:
                        self._set_add_flags(self.r[rd], imm)
                    self.r[rd] = (self.r[rd] + imm) & 0xFFFFFFFF
                    pc += 2
                elif (hw1 & 0xFE00) == 0x1E00:  # subs Rd, Rn, #imm3
                    rd = hw1 & 7; rn = (hw1 >> 3) & 7; imm3 = (hw1 >> 6) & 7
                    if not in_it:
                        self._set_sub_flags(self.r[rn], imm3)
                    self.r[rd] = (self.r[rn] - imm3) & 0xFFFFFFFF
                    pc += 2
                elif (hw1 & 0xFE00) == 0x1C00:  # adds Rd, Rn, #imm3
                    rd = hw1 & 7; rn = (hw1 >> 3) & 7; imm3 = (hw1 >> 6) & 7
                    if not in_it:
                        self._set_add_flags(self.r[rn], imm3)
                    self.r[rd] = (self.r[rn] + imm3) & 0xFFFFFFFF
                    pc += 2
                elif (hw1 & 0xFFC0) == 0xB2C0:  # uxtb Rd, Rm
                    rd = hw1 & 7; rm = (hw1 >> 3) & 7
                    self.r[rd] = self.r[rm] & 0xFF
                    pc += 2
                elif (hw1 & 0xF500) == 0xB100:  # cbz / cbnz
                    rn = hw1 & 7; op_nz = (hw1 >> 11) & 1; i_bit = (hw1 >> 9) & 1; imm5 = (hw1 >> 3) & 0x1F
                    disp = (i_bit << 6) | (imm5 << 1)
                    if (self.r[rn] != 0) == (op_nz == 1):
                        pc = (pc + 4 + disp) & 0xFFFFFFFF
                    else:
                        pc += 2
                elif (hw1 & 0xF800) == 0x4800:  # ldr Rt, [pc, #imm8*4]
                    rt = (hw1 >> 8) & 7; imm = (hw1 & 0xFF) << 2
                    self.r[rt] = self.read32(((pc + 4) & ~3) + imm)
                    pc += 2
                elif (hw1 & 0xFF00) == 0x4600:  # mov Rd, Rm
                    rd = ((hw1 >> 4) & 8) | (hw1 & 7); rm = (hw1 >> 3) & 0xF
                    self.r[rd] = self.r[rm]
                    pc += 2
                elif (hw1 & 0xFF87) == 0x4700:  # bx Rm
                    rm = (hw1 >> 3) & 0xF
                    pc = self.r[rm] & ~1
                elif (hw1 & 0xF800) == 0x7800:  # ldrb Rt, [Rn, #imm5]
                    rt = hw1 & 7; rn = (hw1 >> 3) & 7; imm5 = (hw1 >> 6) & 0x1F
                    self.r[rt] = self.read8(self.r[rn] + imm5)
                    pc += 2
                elif (hw1 & 0xF800) == 0x7000:  # strb Rt, [Rn, #imm5]
                    rt = hw1 & 7; rn = (hw1 >> 3) & 7; imm5 = (hw1 >> 6) & 0x1F
                    self.write8(self.r[rn] + imm5, self.r[rt])
                    pc += 2
                elif (hw1 & 0xFE00) == 0x5C00:  # ldrb Rt, [Rn, Rm]
                    rt = hw1 & 7; rn = (hw1 >> 3) & 7; rm = (hw1 >> 6) & 7
                    self.r[rt] = self.read8(self.r[rn] + self.r[rm])
                    pc += 2
                elif (hw1 & 0xFE00) == 0x5400:  # strb Rt, [Rn, Rm]
                    rt = hw1 & 7; rn = (hw1 >> 3) & 7; rm = (hw1 >> 6) & 7
                    self.write8(self.r[rn] + self.r[rm], self.r[rt])
                    pc += 2
                elif (hw1 & 0xFE00) == 0xB400:  # push {regs, lr}
                    regs = [i for i in range(8) if (hw1 >> i) & 1]
                    if (hw1 >> 8) & 1:
                        regs.append(14)
                    self.r[13] -= 4 * len(regs)
                    for idx, reg in enumerate(regs):
                        self.write32(self.r[13] + 4 * idx, self.r[reg])
                    pc += 2
                elif (hw1 & 0xFE00) == 0xBC00:  # pop {regs, pc}
                    regs = [i for i in range(8) if (hw1 >> i) & 1]
                    has_pc = (hw1 >> 8) & 1
                    n = len(regs) + has_pc
                    for idx, reg in enumerate(regs):
                        self.r[reg] = self.read32(self.r[13] + 4 * idx)
                    next_pc = (self.read32(self.r[13] + 4 * len(regs)) & ~1) if has_pc else pc + 2
                    self.r[13] += 4 * n
                    pc = next_pc
                elif (hw1 & 0xF800) == 0xE000:  # b imm11
                    imm11 = hw1 & 0x7FF
                    if imm11 & 0x400:
                        imm11 -= 0x800
                    pc = (pc + 4 + (imm11 << 1)) & 0xFFFFFFFF
                elif (hw1 & 0xF000) == 0xD000 and ((hw1 >> 8) & 0xF) < 0xE:  # b<cond> imm8
                    cond = (hw1 >> 8) & 0xF; imm8 = hw1 & 0xFF
                    if imm8 & 0x80:
                        imm8 -= 0x100
                    pc = ((pc + 4 + (imm8 << 1)) & 0xFFFFFFFF) if self._cond_ok(cond) else (pc + 2)
                else:
                    ins = list(md.disasm(self.fw[off:off + 2], pc))[0]
                    raise RuntimeError(f"Unsupported T16 @ 0x{pc:08x}: {hw1:04x} ({ins.mnemonic} {ins.op_str})")
            else:
                hw2 = struct.unpack_from("<H", self.fw, off + 2)[0]
                if (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) in (0x9000, 0xD000):  # B.W / BL
                    is_bl = (hw2 & 0xD000) == 0xD000
                    s = (hw1 >> 10) & 1; j1 = (hw2 >> 13) & 1; j2 = (hw2 >> 11) & 1
                    i1 = (~(j1 ^ s)) & 1; i2 = (~(j2 ^ s)) & 1
                    imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
                    if s:
                        imm -= (1 << 25)
                    if is_bl:
                        self.r[14] = (pc + 4) | 1
                    pc = (pc + 4 + imm) & 0xFFFFFFFF
                elif (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) == 0x8000:  # B<cond>.W
                    cond = (hw1 >> 6) & 0xF
                    s = (hw1 >> 10) & 1; j2 = (hw2 >> 11) & 1; j1 = (hw2 >> 13) & 1
                    imm = (s << 20) | (j2 << 19) | (j1 << 18) | ((hw1 & 0x3F) << 12) | ((hw2 & 0x7FF) << 1)
                    if s:
                        imm -= (1 << 21)
                    pc = ((pc + 4 + imm) & 0xFFFFFFFF) if self._cond_ok(cond) else (pc + 4)
                elif hw1 == 0xF8DF:  # ldr.w Rt, [pc, #imm12]
                    rt = (hw2 >> 12) & 0xF; imm12 = hw2 & 0xFFF
                    self.r[rt] = self.read32(((pc + 4) & ~3) + imm12)
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF880:  # strb.w Rt, [Rn, #imm12]
                    rn = hw1 & 0xF; rt = (hw2 >> 12) & 0xF; imm12 = hw2 & 0xFFF
                    self.write8(self.r[rn] + imm12, self.r[rt])
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF890:  # ldrb.w Rt, [Rn, #imm12]
                    rn = hw1 & 0xF; rt = (hw2 >> 12) & 0xF; imm12 = hw2 & 0xFFF
                    self.r[rt] = self.read8(self.r[rn] + imm12)
                    pc += 4
                elif hw1 == 0xE8DF and (hw2 & 0xFFF0) == 0xF000:  # tbb [pc, Rm]
                    rm = hw2 & 0xF; tbl_base = pc + 4
                    pc = tbl_base + 2 * self.read8(tbl_base + self.r[rm])
                elif (hw1 & 0xFFF0) == 0xF010 and (hw2 & 0x0F00) == 0x0F00:  # tst.w Rn, #imm8
                    rn = hw1 & 0xF; imm8 = hw2 & 0xFF
                    res = self.r[rn] & imm8
                    self.Z = 1 if res == 0 else 0
                    self.N = (res >> 31) & 1
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF100 and (hw2 & 0xF000) == 0x0000:  # add.w Rd, Rn, #imm8
                    rn = hw1 & 0xF; rd = (hw2 >> 8) & 0xF; imm8 = hw2 & 0xFF
                    self.r[rd] = (self.r[rn] + imm8) & 0xFFFFFFFF
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF1A0 and (hw2 & 0xF000) == 0x0000:  # sub.w Rd, Rn, #imm8
                    rn = hw1 & 0xF; rd = (hw2 >> 8) & 0xF; imm8 = hw2 & 0xFF
                    self.r[rd] = (self.r[rn] - imm8) & 0xFFFFFFFF
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF1B0 and (hw2 & 0xFF00) == 0x0F00:  # cmp.w Rn, #imm8
                    rn = hw1 & 0xF; imm8 = hw2 & 0xFF
                    self._set_sub_flags(self.r[rn], imm8)
                    pc += 4
                else:
                    ins = list(md.disasm(self.fw[off:off + 4], pc))[0]
                    raise RuntimeError(f"Unsupported T32 @ 0x{pc:08x}: {hw1:04x}{hw2:04x} ({ins.mnemonic} {ins.op_str})")
        raise RuntimeError(f"Exceeded {max_steps} steps (last PC=0x{pc:08x})")


def decode_bl_target(fw: bytes, addr: int) -> int:
    off = addr - FLASH_BASE
    hw1, hw2 = struct.unpack_from("<HH", fw, off)
    assert (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) == 0xD000, f"Not BL @ 0x{addr:08x}"
    s = (hw1 >> 10) & 1; j1 = (hw2 >> 13) & 1; j2 = (hw2 >> 11) & 1
    i1 = (~(j1 ^ s)) & 1; i2 = (~(j2 ^ s)) & 1
    imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
    if s:
        imm -= (1 << 25)
    return (addr + 4 + imm) & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# Helpers to execute real wheel callers + real batch-end hook
# ---------------------------------------------------------------------------
def run_batch_end(sim: WheelSim):
    """Execute actual 0x08014528 (`bl #STUB_BATCH_END` -> clears batch_lock -> 0x08020DF0)."""
    before = sim.post_wheel_calls
    sim.r = [0] * 16
    sim.r[4] = 0x44444444; sim.r[5] = 0x55555555; sim.r[6] = 0
    sim.r[13] = 0x2001FB00
    end = sim.run(0x08014528, {0x0801452C})
    assert end == 0x0801452C
    assert sim.post_wheel_calls == before + 1
    assert sim.read8(STEP01_LOCK_ADDR) == 0
    assert (sim.r[4], sim.r[5], sim.r[6], sim.r[13]) == (0x44444444, 0x55555555, 0, 0x2001FB00)


def run_tx_up_once(sim: WheelSim, grp: int):
    SENTINEL_RET = 0x080FFFF0
    sim.write8(0x20000AEA, grp)
    sp0 = 0x2001FB00
    sim.r = [0] * 16
    sim.r[1] = grp; sim.r[4] = 0x20000AEA
    sim.r[5] = 0x55555555; sim.r[6] = 0x66666666; sim.r[7] = 0x77777777
    sim.r[13] = sp0 - 20
    for idx, val in enumerate((0x44444444, 0x55555555, 0x66666666, 0x77777777, SENTINEL_RET | 1)):
        sim.write32(sim.r[13] + 4 * idx, val)
    assert sim.run(0x0801D960, {SENTINEL_RET}) == SENTINEL_RET
    assert sim.r[13] == sp0
    assert (sim.r[4], sim.r[5], sim.r[6], sim.r[7]) == (0x44444444, 0x55555555, 0x66666666, 0x77777777)
    return sim.read8(0x20000B05 + grp)


def run_tx_dn_once(sim: WheelSim, grp: int):
    SENTINEL_RET = 0x080FFFF0
    sim.write8(0x20000AEA, grp)
    sp0 = 0x2001FB00
    sim.r = [0] * 16
    sim.r[1] = grp; sim.r[4] = 0x20000AEA
    sim.r[13] = sp0 - 16
    for idx, val in enumerate((0x44444444, 0x55555555, 0x66666666, SENTINEL_RET | 1)):
        sim.write32(sim.r[13] + 4 * idx, val)
    assert sim.run(0x08014A20, {SENTINEL_RET}) == SENTINEL_RET
    assert sim.r[13] == sp0
    return sim.read8(0x20000B05 + grp)


def run_single_up_once(sim: WheelSim, idx: int = 0):
    SENTINEL_RET = 0x080FFFF0
    sim.write8(0x20000B17, idx)
    sp0 = 0x2001FB00
    sim.r = [0] * 16
    sim.r[13] = sp0 - 20
    for i, val in enumerate((0x44444444, 0x55555555, 0x66666666, 0x77777777, SENTINEL_RET | 1)):
        sim.write32(sim.r[13] + 4 * i, val)
    assert sim.run(0x0801DB64, {SENTINEL_RET}) == SENTINEL_RET
    assert sim.r[13] == sp0
    return sim.read8(0x20000B05 + idx)


def run_single_dn_once(sim: WheelSim, entry: int, idx: int = 0):
    SENTINEL_RET = 0x080FFFF0
    sim.write8(0x20000B17, idx)
    sp0 = 0x2001FB00
    sim.r = [0] * 16
    sim.r[13] = sp0 - 16
    for i, val in enumerate((0x44444444, 0x55555555, 0x66666666, SENTINEL_RET | 1)):
        sim.write32(sim.r[13] + 4 * i, val)
    assert sim.run(entry, {SENTINEL_RET}) == SENTINEL_RET
    assert sim.r[13] == sp0
    return sim.read8(0x20000B05 + idx)


def run_tx_up_batch(sim: WheelSim, grp: int, n_calls: int):
    """Simulate one full 0x08014434 polling batch: n_calls of UP + 0x08014528 batch end."""
    out = None
    for _ in range(n_calls):
        out = run_tx_up_once(sim, grp)
    run_batch_end(sim)
    return out


def run_tx_dn_batch(sim: WheelSim, grp: int, n_calls: int = 1):
    out = None
    for _ in range(n_calls):
        out = run_tx_dn_once(sim, grp)
    run_batch_end(sim)
    return out


def run_single_up_batch(sim: WheelSim, n_calls: int, idx: int = 0):
    out = None
    for _ in range(n_calls):
        out = run_single_up_once(sim, idx)
    run_batch_end(sim)
    return out


def run_single_dn_batch(sim: WheelSim, entry: int, n_calls: int = 1, idx: int = 0):
    out = None
    for _ in range(n_calls):
        out = run_single_dn_once(sim, entry, idx)
    run_batch_end(sim)
    return out


# ---------------------------------------------------------------------------
# Test Suites
# ---------------------------------------------------------------------------
def test_1_integrity_and_isolation(orig: bytes, p5g: bytes, new: bytes):
    print("[1/5] Checking pristine files, MD5 trailer, safety boundaries, and hook isolation...")
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == "fb7063e25ebc0803b3a3d6edc4afcdf6", "Original modified!"
    with open(P256_BIN, "rb") as f:
        assert hashlib.md5(f.read()[:BODY_SIZE]).hexdigest() == "6811e2fe7a14c3f070bd59f0b3aaad50", "patched_256 modified!"
    with open(P512_BIN, "rb") as f:
        assert hashlib.md5(f.read()[:BODY_SIZE]).hexdigest() == "fcfa61935411546370b5c944d69f2428", "patched_512 modified!"
    assert hashlib.md5(p5g[:BODY_SIZE]).hexdigest() == "3a33e1a42a6ae93ba0cf1d0cef6dce00", "patched_512_5grp modified!"

    assert len(new) == TOTAL_SIZE
    assert hashlib.md5(new[:BODY_SIZE]).digest() == new[BODY_SIZE:BODY_SIZE + 16], "MD5 trailer invalid!"
    assert new[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:], "Trailer filename/magic changed!"
    assert new[:0x280] == orig[:0x280], "Vector table changed!"
    assert new[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "IGBT LUTs changed!"
    assert new[0x0A0000:X5C_FILE_OFF] == orig[0x0A0000:X5C_FILE_OFF], "Pre-X5C sub-fw changed!"
    assert new[X5C_FILE_OFF + X5C_SIZE:BODY_SIZE] == orig[X5C_FILE_OFF + X5C_SIZE:BODY_SIZE], "Non-Canon X5 changed!"

    x5c_diffs = [(X5C_FLASH_BASE + i, orig[X5C_FILE_OFF + i], new[X5C_FILE_OFF + i])
                 for i in range(X5C_SIZE) if orig[X5C_FILE_OFF + i] != new[X5C_FILE_OFF + i]]
    assert x5c_diffs == [(0x08006772, 4, 5), (0x080067CC, 4, 5), (0x08006F44, 4, 5)]

    assert decode_bl_target(new, 0x08014528) == STUB_BATCH_END
    for addr in (0x0801D96E, 0x0801D98C, 0x0801DB76, 0x0801DB96):
        assert decode_bl_target(new, addr) == STUB_WHEEL_UP, f"UP hook mismatch @ 0x{addr:08x}"
    for addr in (0x08014A2E, 0x08014A4C, 0x08014B3C, 0x08014B54, 0x08014C40, 0x08014C64):
        assert decode_bl_target(new, addr) == STUB_WHEEL_DN, f"DN hook mismatch @ 0x{addr:08x}"

    isolated_sites = [
        0x0802E21E, 0x0802E29A,
        0x08014AA8, 0x0801D9CC, 0x0801D9FE,
        0x08024F38, 0x08024F46, 0x08024F7C, 0x08024F9E,
        0x08026E6C, 0x08026E8A,
        0x0802A850, 0x0802A85E, 0x0802A8CE, 0x0802A8DC,
        0x0802CDC8, 0x0802CDD6, 0x0802CE46, 0x0802CE54,
    ]
    for addr in isolated_sites:
        assert decode_bl_target(new, addr) == STEPPER_ADDR, f"Non-wheel site 0x{addr:08x} unexpectedly hooked!"

    delta = sum(1 for a, b in zip(p5g[:BODY_SIZE], new[:BODY_SIZE]) if a != b)
    assert delta == 168, f"Expected exact 168B delta over patched_512_5grp, got {delta}"
    print(f"      PASS: all 4 historical binaries intact, MD5 valid, 1+10 hooks + 19 isolated sites verified (+{delta}B)")


def test_2_regressions(new: bytes):
    print("[2/5] Running full 1/512 (1,692 vectors) + 5-group regression suites on new binary...")
    verify_512_5grp.test_2_512_regression(new)
    verify_512_5grp.test_4_color_dot_trampolines(new)
    verify_512_5grp.test_5_callbacks(new)
    verify_512_5grp.test_6_brand_init_and_bypasses(new)
    verify_512_5grp.test_7_ui_producer_consumer(new)
    print("      PASS: all 1/512 + 5-group regression suites passed 100%")


def test_3_boot_zero_init_extended(new: bytes):
    print("[3/5] Simulating extended Reset_Handler -> 0x0809D100 -> __main (644B incl. up_cnt & batch_lock)...")
    sim = verify_512_5grp.Thumb2Sim(new)
    for a in range(0x2001FB80, 0x20020000):
        sim.write8(a, 0xAA)
    sim.write32(0x2001FFF0, 0xFA5A5A5F)

    assert sim.run(0x0800C284, {0x0800C188}) == 0x0800C188
    assert sim.r[0] == 0x0800C189

    for a in range(0x2001FB80, 0x2001FC00):
        assert sim.read8(a) == 0xAA
    for a in range(0x2001FC00, 0x2001FE84):
        assert sim.read8(a) == 0x00
    for a in range(0x2001FE84, 0x2001FFF0):
        assert sim.read8(a) == 0xAA
    assert sim.read32(0x2001FFF0) == 0xFA5A5A5F
    print("      PASS: exact 644B (0x2001FC00..0x2001FE83) zeroed; up_cnt=0 & batch_lock=0 at boot; stack/magic intact")


def test_4_acceleration_and_latch_workflows(new: bytes):
    print("[4/5] Simulating slow clicks, fast slam into 1/1, and furious accelerated spinning (N=8..30)...")
    sim = WheelSim(new)
    sim.write8(STEP_MODE_ADDR, 1)
    sim.write8(STEP01_CNT_ADDR, 0)
    sim.write8(STEP01_LOCK_ADDR, 0)
    sim.write8(0x20000AF9, 0x00)

    # --- 4a. Fast slam from 1/128 (70) all the way past 1/1 in ONE N=30 accelerated batch ---
    grp = 4  # Group E!
    sim.write8(0x20000B05 + grp, 70)
    assert run_tx_up_batch(sim, grp, 30) == 0
    assert sim.read8(STEP01_CNT_ADDR) == 0, "Fast slam from < 1/1 into 1/1 must NOT increment up_cnt!"
    assert sim.read8(STEP_MODE_ADDR) == 1 and len(sim.refresh_calls) == 0

    # --- 4b. Furious spinning ("波轮划冒烟了") at 1/1 across ALL accel LUT values [8, 20, 24, 26, 30, 16, 30, 30] ---
    assert run_tx_up_batch(sim, grp, 8) == 0
    assert sim.read8(STEP01_CNT_ADDR) == 1 and sim.read8(STEP_MODE_ADDR) == 1
    assert run_tx_up_batch(sim, grp, 20) == 0
    assert sim.read8(STEP01_CNT_ADDR) == 2 and sim.read8(STEP_MODE_ADDR) == 1
    assert run_tx_up_batch(sim, grp, 24) == 0
    assert sim.read8(STEP01_CNT_ADDR) == 0xFF, "Must enter 0xFF LATCH after toggling!"
    assert sim.read8(STEP_MODE_ADDR) == 0, "Must toggle 1 -> 0 on 3rd batch!"
    assert len(sim.refresh_calls) == 1 and (sim.refresh_calls[0] % 8) == 0

    # Keep spinning UP furiously for 7 more accelerated batches -> MUST STAY LATCHED AT 0 (0.1 mode)!
    for n_accel in (26, 30, 16, 8, 20, 24, 30):
        assert run_tx_up_batch(sim, grp, n_accel) == 0
        assert sim.read8(STEP01_CNT_ADDR) == 0xFF
        assert sim.read8(STEP_MODE_ADDR) == 0, f"Latch broken during furious spin N={n_accel}!"
    assert len(sim.refresh_calls) == 1, "Refresh should NOT fire repeatedly while latched!"

    # Turn DOWN 1 click -> immediately 1/2 +0.9 (pwr=1) AND unlocks latch!
    assert run_tx_dn_batch(sim, grp, 1) == 1
    assert sim.read8(STEP01_CNT_ADDR) == 0
    assert run_tx_dn_batch(sim, grp, 1) == 2

    # Walk back up to 1/1 -> up_cnt stays 0
    assert run_tx_up_batch(sim, grp, 1) == 1 and sim.read8(STEP01_CNT_ADDR) == 0
    assert run_tx_up_batch(sim, grp, 1) == 0 and sim.read8(STEP01_CNT_ADDR) == 0

    # Anti-accidental-trigger: 2 batches UP at 1/1, then DOWN -> resets up_cnt=0, stays 0.1
    assert run_tx_up_batch(sim, grp, 1) == 0 and sim.read8(STEP01_CNT_ADDR) == 1
    assert run_tx_up_batch(sim, grp, 16) == 0 and sim.read8(STEP01_CNT_ADDR) == 2
    assert run_tx_dn_batch(sim, grp, 1) == 1 and sim.read8(STEP01_CNT_ADDR) == 0
    assert sim.read8(STEP_MODE_ADDR) == 0

    # Back to 1/1, then 3 furious batches UP -> toggles cleanly back 0 -> 1 (0.3 mode!) and latches!
    assert run_tx_up_batch(sim, grp, 8) == 0 and sim.read8(STEP01_CNT_ADDR) == 0  # slam from 1 -> 0
    assert run_tx_up_batch(sim, grp, 30) == 0 and sim.read8(STEP01_CNT_ADDR) == 1
    assert run_tx_up_batch(sim, grp, 26) == 0 and sim.read8(STEP01_CNT_ADDR) == 2
    assert run_tx_up_batch(sim, grp, 20) == 0 and sim.read8(STEP01_CNT_ADDR) == 0xFF
    assert sim.read8(STEP_MODE_ADDR) == 1 and len(sim.refresh_calls) == 2 and (sim.refresh_calls[1] % 8) == 0
    assert run_tx_up_batch(sim, grp, 30) == 0 and sim.read8(STEP_MODE_ADDR) == 1  # stays latched!

    # DOWN 1 click -> back to 0.3-stop (0 -> 3)!
    assert run_tx_dn_batch(sim, grp, 1) == 3 and sim.read8(STEP01_CNT_ADDR) == 0

    # --- 4c. Single/RX M paths (slow 1-by-1 clicks + both DN #1 & DN #2) ---
    sim.write8(0x20000B05, 0)
    sim.write8(STEP_MODE_ADDR, 1)
    sim.write8(STEP01_CNT_ADDR, 0)
    assert run_single_up_batch(sim, 1, 0) == 0 and sim.read8(STEP01_CNT_ADDR) == 1
    assert run_single_dn_batch(sim, 0x08014B28, 1, 0) == 3 and sim.read8(STEP01_CNT_ADDR) == 0
    assert run_single_up_batch(sim, 1, 0) == 0 and sim.read8(STEP01_CNT_ADDR) == 0
    assert run_single_up_batch(sim, 1, 0) == 0 and sim.read8(STEP01_CNT_ADDR) == 1
    assert run_single_dn_batch(sim, 0x08014C2E, 1, 0) == 3 and sim.read8(STEP01_CNT_ADDR) == 0
    assert run_single_up_batch(sim, 1, 0) == 0 and sim.read8(STEP01_CNT_ADDR) == 0
    for c in (1, 2):
        assert run_single_up_batch(sim, 1, 0) == 0 and sim.read8(STEP01_CNT_ADDR) == c
    assert run_single_up_batch(sim, 1, 0) == 0 and sim.read8(STEP01_CNT_ADDR) == 0xFF and sim.read8(STEP_MODE_ADDR) == 0
    assert run_single_dn_batch(sim, 0x08014B28, 1, 0) == 1 and sim.read8(STEP01_CNT_ADDR) == 0
    assert run_single_dn_batch(sim, 0x08014C2E, 1, 0) == 2 and sim.read8(STEP01_CNT_ADDR) == 0

    print("      PASS: fast slam, slow clicks, furious accelerated spins (N=8..30), latch & unlock all 100% verified")


def test_5_full_01_sweep_and_hss_clamp(new: bytes):
    print("[5/5] Simulating full 91-step 0.1-stop wheel sweep (1/1 <-> 1/512) & standalone HSS 1/16 clamp...")
    for mode_name, af9, sys_mode, max_pwr in [
        ("normal_m", 0x00, 0x00, 90),
        ("tx_hss",   0x10, 0x03, 90),
        ("standalone_hss", 0x10, 0x00, 40),
    ]:
        sim = WheelSim(new)
        sim.write8(STEP_MODE_ADDR, 0)
        sim.write8(STEP01_CNT_ADDR, 0)
        sim.write8(STEP01_LOCK_ADDR, 0)
        sim.write8(0x20000AF9, af9)
        sim.write8(0x20000828, sys_mode)
        sim.write8(0x20000B05, 0)

        for exp in range(1, max_pwr + 1):
            assert run_single_dn_batch(sim, 0x08014B28, 1, 0) == exp
        assert run_single_dn_batch(sim, 0x08014B28, 1, 0) == max_pwr

        for exp in range(max_pwr - 1, -1, -1):
            assert run_single_up_batch(sim, 1, 0) == exp
        assert sim.read8(STEP01_CNT_ADDR) == 0 and sim.read8(STEP_MODE_ADDR) == 0

    print("      PASS: full 1/1 <-> 1/512 (91 steps) in normal/TX-HSS and 1/16 clamp in standalone-HSS verified")


def main():
    with open(ORIG_BIN, "rb") as f: orig = f.read()
    with open(P5G_BIN,  "rb") as f: p5g  = f.read()
    with open(NEW_BIN,  "rb") as f: new  = f.read()

    test_1_integrity_and_isolation(orig, p5g, new)
    test_2_regressions(new)
    test_3_boot_zero_init_extended(new)
    test_4_acceleration_and_latch_workflows(new)
    test_5_full_01_sweep_and_hss_clamp(new)

    print("\n" + "=" * 74)
    print("ALL 5 VERIFICATION SUITES (V2 ACCEL-SAFE + LATCH) PASSED 100% — READY!")
    print("=" * 74)


if __name__ == "__main__":
    main()
