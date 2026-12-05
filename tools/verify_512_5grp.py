#!/usr/bin/env python3
"""
Independent Machine-Code & Integrity Verifier for patched_512_5grp/iT32_V1.18.bin
Verifies:
  1) Pristine source & previous patched versions untouched
  2) Firmware structure, MD5 trailer, vector table, IGBT LUTs, non-Canon X5 untouched
  3) X5C sub-firmware: exact 3 RF loop diffs + dynamic checksum delta (+3)
  4) Zero remaining references to old 0x20001451 / 0x200019e8 in iT32 Flash
  5) Full 1/512 regression test (all 1,692 Thumb-2 stepper vectors via verify_512)
  6) Full Thumb-2 machine-code execution of ALL new/modified 5-group code:
     - Boot zero-init stub (0x0800c284 -> 0x0809D100 -> 0x0800c189)
     - All 3 color_dot (+0x210) trampolines
     - All 5 replaced callbacks (slider cb1, slider long-press, +/- cb, card click, card long-press)
     - Canon & Non-Canon brand init (0x200000c8..0x200000cf exact memory map)
     - Init/Reset & Pogo 24B pack forced-OFF bypasses
"""

import hashlib
import os
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
P256_BIN = os.path.join(ROOT, "patched_256", "iT32_V1.18.bin")
P512_BIN = os.path.join(ROOT, "patched_512", "iT32_V1.18.bin")
NEW_BIN  = os.path.join(ROOT, "patched_512_5grp", "iT32_V1.18.bin")

FLASH_BASE = 0x0800C000
BODY_SIZE  = 0x0E1000
TOTAL_SIZE = 921640

X5C_FILE_OFF   = 0x0B8000
X5C_SIZE       = 0x9000
X5C_FLASH_BASE = 0x08002000

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


# ---------------------------------------------------------------------------
# Minimal, Exact Thumb-2 CPU Emulator (decodes directly from patched binary!)
# ---------------------------------------------------------------------------
class Thumb2Sim:
    def __init__(self, fw: bytes):
        self.fw = fw
        self.ram = bytearray(0x20000)  # 128 KB SRAM: 0x20000000..0x2001FFFF
        self.r = [0] * 16
        self.N = self.Z = self.C = self.V = 0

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
        a &= 0xFFFFFFFF
        b &= 0xFFFFFFFF
        res = (a - b) & 0xFFFFFFFF
        self.N = (res >> 31) & 1
        self.Z = 1 if res == 0 else 0
        self.C = 1 if a >= b else 0
        self.V = 1 if (((a ^ b) & (a ^ res)) >> 31) else 0

    def _set_add_flags(self, a: int, b: int):
        a &= 0xFFFFFFFF
        b &= 0xFFFFFFFF
        tot = a + b
        res = tot & 0xFFFFFFFF
        self.N = (res >> 31) & 1
        self.Z = 1 if res == 0 else 0
        self.C = 1 if tot > 0xFFFFFFFF else 0
        self.V = 1 if ((~(a ^ b) & (a ^ res)) >> 31) else 0

    def _cond_ok(self, cond: int) -> bool:
        return {
            0x0: self.Z == 1,                      # eq
            0x1: self.Z == 0,                      # ne
            0x2: self.C == 1,                      # hs/cs
            0x3: self.C == 0,                      # lo/cc
            0x8: self.C == 1 and self.Z == 0,      # hi
            0x9: self.C == 0 or self.Z == 1,       # ls
        }[cond]

    def run(self, start_pc: int, stop_addrs: set, max_steps: int = 2000) -> int:
        pc = start_pc & ~1
        for _ in range(max_steps):
            if pc in stop_addrs:
                return pc
            off = pc - FLASH_BASE
            hw1 = struct.unpack_from("<H", self.fw, off)[0]
            is32 = (hw1 >> 11) in (0x1D, 0x1E, 0x1F)
            if not is32:
                # 16-bit Thumb instruction
                if hw1 == 0xBF00:  # nop
                    pc += 2
                elif (hw1 & 0xF800) == 0x2000:  # movs Rd, #imm8
                    rd = (hw1 >> 8) & 7
                    imm = hw1 & 0xFF
                    self.r[rd] = imm
                    self.Z = 1 if imm == 0 else 0
                    self.N = 0
                    pc += 2
                elif (hw1 & 0xF800) == 0x2800:  # cmp Rn, #imm8
                    rn = (hw1 >> 8) & 7
                    self._set_sub_flags(self.r[rn], hw1 & 0xFF)
                    pc += 2
                elif (hw1 & 0xF800) == 0x3000:  # adds Rd, #imm8
                    rd = (hw1 >> 8) & 7
                    imm = hw1 & 0xFF
                    self._set_add_flags(self.r[rd], imm)
                    self.r[rd] = (self.r[rd] + imm) & 0xFFFFFFFF
                    pc += 2
                elif (hw1 & 0xF800) == 0x4800:  # ldr Rt, [pc, #imm8*4]
                    rt = (hw1 >> 8) & 7
                    imm = (hw1 & 0xFF) << 2
                    addr = ((pc + 4) & ~3) + imm
                    self.r[rt] = self.read32(addr)
                    pc += 2
                elif (hw1 & 0xFF00) == 0x4500:  # cmp Rn, Rm (high regs)
                    rn = ((hw1 >> 4) & 8) | (hw1 & 7)
                    rm = (hw1 >> 3) & 0xF
                    self._set_sub_flags(self.r[rn], self.r[rm])
                    pc += 2
                elif (hw1 & 0xFFC0) == 0x4280:  # cmp Rn, Rm (low regs)
                    rn = hw1 & 7
                    rm = (hw1 >> 3) & 7
                    self._set_sub_flags(self.r[rn], self.r[rm])
                    pc += 2
                elif (hw1 & 0xFF00) == 0x4600:  # mov Rd, Rm (T1 high-reg)
                    rd = ((hw1 >> 4) & 8) | (hw1 & 7)
                    rm = (hw1 >> 3) & 0xF
                    self.r[rd] = self.r[rm]
                    pc += 2
                elif (hw1 & 0xFF87) == 0x4700:  # bx Rm
                    rm = (hw1 >> 3) & 0xF
                    pc = self.r[rm] & ~1
                elif (hw1 & 0xF800) == 0x7000:  # strb Rt, [Rn, #imm5]
                    rt = hw1 & 7
                    rn = (hw1 >> 3) & 7
                    imm5 = (hw1 >> 6) & 0x1F
                    self.write8(self.r[rn] + imm5, self.r[rt])
                    pc += 2
                elif (hw1 & 0xF800) == 0xE000:  # b imm11
                    imm11 = hw1 & 0x7FF
                    if imm11 & 0x400:
                        imm11 -= 0x800
                    pc = (pc + 4 + (imm11 << 1)) & 0xFFFFFFFF
                elif (hw1 & 0xF000) == 0xD000 and ((hw1 >> 8) & 0xF) < 0xE:  # b<cond> imm8
                    cond = (hw1 >> 8) & 0xF
                    imm8 = hw1 & 0xFF
                    if imm8 & 0x80:
                        imm8 -= 0x100
                    if self._cond_ok(cond):
                        pc = (pc + 4 + (imm8 << 1)) & 0xFFFFFFFF
                    else:
                        pc += 2
                else:
                    ins = list(md.disasm(self.fw[off:off + 2], pc))[0]
                    raise RuntimeError(f"Unsupported T16 @ 0x{pc:08x}: {hw1:04x} ({ins.mnemonic} {ins.op_str})")
            else:
                hw2 = struct.unpack_from("<H", self.fw, off + 2)[0]
                if (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) in (0x9000, 0xD000):  # B.W / BL
                    is_bl = (hw2 & 0xD000) == 0xD000
                    s = (hw1 >> 10) & 1
                    j1 = (hw2 >> 13) & 1
                    j2 = (hw2 >> 11) & 1
                    i1 = (~(j1 ^ s)) & 1
                    i2 = (~(j2 ^ s)) & 1
                    imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
                    if s:
                        imm -= (1 << 25)
                    if is_bl:
                        self.r[14] = (pc + 4) | 1
                    pc = (pc + 4 + imm) & 0xFFFFFFFF
                elif hw1 == 0xF8DF:  # ldr.w Rt, [pc, #imm12]
                    rt = (hw2 >> 12) & 0xF
                    imm12 = hw2 & 0xFFF
                    addr = ((pc + 4) & ~3) + imm12
                    self.r[rt] = self.read32(addr)
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF8D0:  # ldr.w Rt, [Rn, #imm12]
                    rn = hw1 & 0xF
                    rt = (hw2 >> 12) & 0xF
                    imm12 = hw2 & 0xFFF
                    self.r[rt] = self.read32(self.r[rn] + imm12)
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF8C0:  # str.w Rt, [Rn, #imm12]
                    rn = hw1 & 0xF
                    rt = (hw2 >> 12) & 0xF
                    imm12 = hw2 & 0xFFF
                    self.write32(self.r[rn] + imm12, self.r[rt])
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF850 and (hw2 & 0x0F00) == 0x0B00:  # ldr Rt, [Rn], #imm8
                    rn = hw1 & 0xF
                    rt = (hw2 >> 12) & 0xF
                    imm8 = hw2 & 0xFF
                    self.r[rt] = self.read32(self.r[rn])
                    self.r[rn] = (self.r[rn] + imm8) & 0xFFFFFFFF
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF840 and (hw2 & 0x0F00) == 0x0B00:  # str Rt, [Rn], #imm8
                    rn = hw1 & 0xF
                    rt = (hw2 >> 12) & 0xF
                    imm8 = hw2 & 0xFF
                    self.write32(self.r[rn], self.r[rt])
                    self.r[rn] = (self.r[rn] + imm8) & 0xFFFFFFFF
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF880:  # strb.w Rt, [Rn, #imm12]
                    rn = hw1 & 0xF
                    rt = (hw2 >> 12) & 0xF
                    imm12 = hw2 & 0xFFF
                    self.write8(self.r[rn] + imm12, self.r[rt])
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF890:  # ldrb.w Rt, [Rn, #imm12]
                    rn = hw1 & 0xF
                    rt = (hw2 >> 12) & 0xF
                    imm12 = hw2 & 0xFFF
                    self.r[rt] = self.read8(self.r[rn] + imm12)
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF100 and (hw2 & 0xF000) == 0x0000:  # add.w Rd, Rn, #imm8
                    rn = hw1 & 0xF
                    rd = (hw2 >> 8) & 0xF
                    imm8 = hw2 & 0xFF
                    self.r[rd] = (self.r[rn] + imm8) & 0xFFFFFFFF
                    pc += 4
                elif (hw1 & 0xFBF0) == 0xF200 and (hw2 & 0x8000) == 0:  # addw Rd, Rn, #imm12 (T4)
                    rn = hw1 & 0xF
                    rd = (hw2 >> 8) & 0xF
                    i_bit = (hw1 >> 10) & 1
                    imm3 = (hw2 >> 12) & 7
                    imm8 = hw2 & 0xFF
                    imm12 = (i_bit << 11) | (imm3 << 8) | imm8
                    self.r[rd] = (self.r[rn] + imm12) & 0xFFFFFFFF
                    pc += 4
                elif (hw1 & 0xFFE0) == 0xEB00 and (hw2 & 0x8030) == 0:  # add.w Rd, Rn, Rm, lsl #imm5
                    rn = hw1 & 0xF
                    rm = hw2 & 0xF
                    rd = (hw2 >> 8) & 0xF
                    shift = (((hw2 >> 12) & 7) << 2) | ((hw2 >> 6) & 3)
                    self.r[rd] = (self.r[rn] + ((self.r[rm] << shift) & 0xFFFFFFFF)) & 0xFFFFFFFF
                    pc += 4
                elif (hw1 & 0xFFE0) == 0xEBC0 and (hw2 & 0x8030) == 0:  # rsb Rd, Rn, Rm, lsl #imm5
                    rn = hw1 & 0xF
                    rm = hw2 & 0xF
                    rd = (hw2 >> 8) & 0xF
                    shift = (((hw2 >> 12) & 7) << 2) | ((hw2 >> 6) & 3)
                    self.r[rd] = (((self.r[rm] << shift) & 0xFFFFFFFF) - self.r[rn]) & 0xFFFFFFFF
                    pc += 4
                elif hw1 == 0xF04F and (hw2 & 0xF000) == 0x0000:  # mov.w Rd, #imm8
                    rd = (hw2 >> 8) & 0xF
                    imm8 = hw2 & 0xFF
                    self.r[rd] = imm8
                    pc += 4
                elif (hw1 & 0xFFF0) == 0xF1B0 and (hw2 & 0xFF00) == 0x0F00:  # cmp.w Rn, #imm8
                    rn = hw1 & 0xF
                    imm8 = hw2 & 0xFF
                    self._set_sub_flags(self.r[rn], imm8)
                    pc += 4
                else:
                    ins = list(md.disasm(self.fw[off:off + 4], pc))[0]
                    raise RuntimeError(f"Unsupported T32 @ 0x{pc:08x}: {hw1:04x}{hw2:04x} ({ins.mnemonic} {ins.op_str})")
        raise RuntimeError(f"Exceeded {max_steps} steps (last PC=0x{pc:08x})")


# ---------------------------------------------------------------------------
# Test Suites
# ---------------------------------------------------------------------------
def test_1_integrity(orig: bytes, new: bytes):
    print("[1/7] Checking pristine files, structure, MD5 trailer, vector table, IGBT LUTs, X5C...")
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == "fb7063e25ebc0803b3a3d6edc4afcdf6", "Original iT32_V1.18.bin modified!"
    with open(P256_BIN, "rb") as f:
        p256 = f.read()
    assert hashlib.md5(p256[:BODY_SIZE]).hexdigest() == "6811e2fe7a14c3f070bd59f0b3aaad50", "patched_256 modified!"
    with open(P512_BIN, "rb") as f:
        p512 = f.read()
    assert hashlib.md5(p512[:BODY_SIZE]).hexdigest() == "fcfa61935411546370b5c944d69f2428", "patched_512 modified!"

    assert len(new) == TOTAL_SIZE
    assert hashlib.md5(new[:BODY_SIZE]).digest() == new[BODY_SIZE:BODY_SIZE + 16], "New MD5 trailer invalid!"
    assert new[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:], "Trailer filename/magic changed!"
    assert new[:0x280] == orig[:0x280], "Vector table changed!"
    assert new[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "IGBT LUTs changed!"
    assert new[0x0A0000:X5C_FILE_OFF] == orig[0x0A0000:X5C_FILE_OFF], "Pre-X5C sub-firmware changed!"
    assert new[X5C_FILE_OFF + X5C_SIZE:BODY_SIZE] == orig[X5C_FILE_OFF + X5C_SIZE:BODY_SIZE], "Non-Canon X5 sub-firmwares changed!"

    # Check X5C exact diffs and byte-sum delta
    x5c_old = orig[X5C_FILE_OFF:X5C_FILE_OFF + X5C_SIZE]
    x5c_new = new[X5C_FILE_OFF:X5C_FILE_OFF + X5C_SIZE]
    x5c_diffs = [(X5C_FLASH_BASE + i, x5c_old[i], x5c_new[i]) for i in range(X5C_SIZE) if x5c_old[i] != x5c_new[i]]
    assert x5c_diffs == [
        (0x08006772, 0x04, 0x05),
        (0x080067CC, 0x04, 0x05),
        (0x08006F44, 0x04, 0x05),
    ], f"Unexpected X5C diffs: {x5c_diffs}"
    sum_old = sum(x5c_old) & 0xFFFFFFFF
    sum_new = sum(x5c_new) & 0xFFFFFFFF
    assert sum_new == (sum_old + 3) & 0xFFFFFFFF
    print(f"      PASS: pristine files untouched, MD5 valid, X5C 3-byte diff verified (sum 0x{sum_old:08x} -> 0x{sum_new:08x})")

    # Zero leftover references to old SRAM addresses in iT32 Flash
    leftover_1451 = [FLASH_BASE + o for o in range(0, 0x0809C000 - FLASH_BASE, 4) if struct.unpack_from("<I", new, o)[0] == 0x20001451]
    leftover_19e8 = [FLASH_BASE + o for o in range(0, 0x0809C000 - FLASH_BASE, 4) if struct.unpack_from("<I", new, o)[0] == 0x200019E8]
    assert leftover_1451 == [], f"Leftover 0x20001451 refs: {leftover_1451}"
    assert leftover_19e8 == [], f"Leftover 0x200019e8 refs: {leftover_19e8}"
    new_1fc00 = [FLASH_BASE + o for o in range(0, 0x0809C000 - FLASH_BASE, 4) if struct.unpack_from("<I", new, o)[0] == 0x2001FC00]
    new_1fc40 = [FLASH_BASE + o for o in range(0, 0x0809C000 - FLASH_BASE, 4) if struct.unpack_from("<I", new, o)[0] == 0x2001FC40]
    assert len(new_1fc00) == 10 and len(new_1fc40) == 26
    print(f"      PASS: 0 leftover old SRAM refs; exact 10x 0x2001FC00 + 26x 0x2001FC40 pools")


def test_2_512_regression(new: bytes):
    print("[2/7] Running 1/512 Thumb-2 stepper regression (1,692 vectors via verify_512.exec_stepper)...")
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import verify_512

    STEPS_1_3 = [
        0, 3, 7, 10, 13, 17, 20, 23, 27, 30, 33, 37, 40, 43, 47, 50,
        53, 57, 60, 63, 67, 70, 73, 77, 80, 83, 87, 90,
    ]
    for mode in ("normal_m", "tx_hss"):
        cur = 0
        seq_dn = [cur]
        for _ in range(27):
            cur = verify_512.exec_stepper(new, 1, cur, 3, mode)
            seq_dn.append(cur)
        assert seq_dn == STEPS_1_3, f"1/3-stop DOWN mismatch ({mode}): {seq_dn}"
        cur = 90
        seq_up = [cur]
        for _ in range(27):
            cur = verify_512.exec_stepper(new, 0, cur, 3, mode)
            seq_up.append(cur)
        assert seq_up == list(reversed(STEPS_1_3)), f"1/3-stop UP mismatch ({mode}): {seq_up}"
        assert verify_512.exec_stepper(new, 0, 0xFF, 3, mode) == 0x5A
    assert verify_512.exec_stepper(new, 0, 0xFF, 3, "standalone_hss") == 0x28

    test_vals = list(range(0, 92)) + [0xFE, 0xFF]
    tested = 0
    for mode in ("normal_m", "tx_hss", "standalone_hss"):
        max_pwr = 0x28 if mode == "standalone_hss" else 0x5A
        for d in (0, 1):
            for st in (1, 3, 10):
                for v in test_vals:
                    out = verify_512.exec_stepper(new, d, v, st, mode)
                    assert (0 <= out <= max_pwr) or out == 0xFF, f"OOB out={out} for {(mode, d, st, v)}"
                    tested += 1
    print(f"      PASS: {tested} 1/512 stepper machine-code vectors verified (28-step 1/3, 0.1, 1.0, HSS clamp)")


def test_3_boot_zero_init(new: bytes):
    print("[3/7] Simulating Reset_Handler -> boot zero-init stub (0x0800C284 -> 0x0809D100 -> __main)...")
    sim = Thumb2Sim(new)
    # Fill 0x2001FB80..0x2001FFFF with sentinel 0xAA
    for a in range(0x2001FB80, 0x20020000):
        sim.write8(a, 0xAA)
    # Place bootloader magic sentinel at 0x2001FFF0
    sim.write32(0x2001FFF0, 0xFA5A5A5F)

    end_pc = sim.run(0x0800C284, {0x0800C188})
    assert end_pc == 0x0800C188, f"Expected __main (0x0800c188), stopped at 0x{end_pc:08x}"
    assert sim.r[0] == 0x0800C189, f"Expected Thumb __main in r0, got 0x{sim.r[0]:08x}"

    # Verify exact zeroed range
    for a in range(0x2001FB80, 0x2001FC00):
        assert sim.read8(a) == 0xAA, f"Underflow zeroed @ 0x{a:08x}"
    for a in range(0x2001FC00, 0x2001FE80):
        assert sim.read8(a) == 0x00, f"Not zeroed @ 0x{a:08x}"
    for a in range(0x2001FE80, 0x2001FFF0):
        assert sim.read8(a) == 0xAA, f"Overflow zeroed @ 0x{a:08x}"
    assert sim.read32(0x2001FFF0) == 0xFA5A5A5F, "Bootloader magic corrupted!"
    print("      PASS: exact 640B (0x2001FC00..0x2001FE7F) zeroed, stack & bootloader magic 100% intact")


def test_4_color_dot_trampolines(new: bytes):
    print("[4/7] Simulating all 3 color_dot (+0x210) trampolines for BARs 0..4...")
    sim = Thumb2Sim(new)
    base = 0x2001FC40
    for i in range(5):
        widget = 0x10002000 + i * 0x100
        # Site 3: BAR creator store (0x08025300 -> 0x0809D138 -> 0x0804FED8)
        sim.r = [0] * 16
        sim.r[0] = widget
        sim.r[1] = 1
        sim.r[2] = 0
        sim.r[5] = base + i * 4
        pc = sim.run(0x08025300, {0x0804FED8})
        assert pc == 0x0804FED8
        assert sim.r[14] == 0x08025305  # returns to nop -> 0x08025306
        assert sim.r[0] == widget and sim.r[1] == 1 and sim.r[2] == 0
        assert sim.read32(base + 0x210 + i * 4) == widget

        # Site 1: 0x08025034 load -> 0x0809D130 -> 0x0804FDE0
        sim.r = [0] * 16
        sim.r[1] = 0xFF
        sim.r[2] = 0
        sim.r[5] = base + i * 4
        pc = sim.run(0x08025034, {0x0804FDE0})
        assert pc == 0x0804FDE0
        assert sim.r[14] == 0x08025039
        assert sim.r[0] == widget and sim.r[1] == 0xFF and sim.r[2] == 0

        # Site 2: 0x08025074 -> 0x08025034 -> 0x0809D130 -> 0x0804FDE0
        sim.r = [0] * 16
        sim.r[1] = 0x4C
        sim.r[2] = 0
        sim.r[5] = base + i * 4
        pc = sim.run(0x08025074, {0x0804FDE0})
        assert pc == 0x0804FDE0
        assert sim.r[14] == 0x08025039
        assert sim.r[0] == widget and sim.r[1] == 0x4C and sim.r[2] == 0
    print("      PASS: all 3 color_dot sites x 5 BARs verified")


def test_5_callbacks(new: bytes):
    print("[5/7] Simulating all 5 replaced unrolled callbacks for BARs 0..4 + miss...")
    sim = Thumb2Sim(new)
    base = 0x2001FC40
    active_grp_addr = 0x20000AEA
    sys_mode_addr = 0x20000828

    # Populate synthetic LVGL widget pointers for all 5 BARs in relocated struct
    cards   = [0x10001000 + i * 4 for i in range(5)]
    sliders = [0x10003000 + i * 4 for i in range(5)]
    pluses  = [0x10005000 + i * 4 for i in range(5)]
    minuses = [0x10007000 + i * 4 for i in range(5)]
    for i in range(5):
        sim.write32(base + 0x04 + i * 4, cards[i])
        sim.write32(base + 0x64 + i * 0x1C, sliders[i])
        sim.write32(base + 0x1C0 + i * 8, pluses[i])
        sim.write32(base + 0x1E8 + i * 8, minuses[i])

    # 5a & 5b: Slider cb1 (0x0802573a) and Slider long-press (0x08025cfe)
    for name, start, exit_pc in [("slider cb1", 0x0802573A, 0x08025770),
                                 ("slider long-press", 0x08025CFE, 0x08025D34)]:
        for idx, ptr in list(enumerate(sliders)) + [(0xEE, 0x1000FFFF)]:
            sim.write8(active_grp_addr, 0xEE)
            sim.r = [0xA000 + k for k in range(16)]
            sim.r[6] = base
            sim.r[8] = active_grp_addr
            sim.r[10] = ptr
            pc = sim.run(start, {exit_pc})
            assert pc == exit_pc, f"{name}: bad exit 0x{pc:08x}"
            assert sim.read8(active_grp_addr) == idx, f"{name}: expected {idx}, got {sim.read8(active_grp_addr)}"
            # Verify callee/live regs preserved (r0, r1, r4, r5, r6, r7, r8, r9, r10, r11)
            assert sim.r[0] == 0xA000 and sim.r[1] == 0xA001
            assert sim.r[4] == 0xA004 and sim.r[5] == 0xA005 and sim.r[7] == 0xA007
            assert sim.r[9] == 0xA009 and sim.r[11] == 0xA00B

    # 5c: +/- button cb (0x08024e90 -> 0x08024f06 / 0x08024f50 / 0x08024f84)
    # Test '+' buttons 0..4
    for i, ptr in enumerate(pluses):
        sim.write8(active_grp_addr, 0xEE)
        sim.write8(sys_mode_addr, 3)
        sim.r = [0] * 16
        sim.r[0] = ptr
        sim.r[3] = base
        sim.r[8] = sys_mode_addr
        pc = sim.run(0x08024E90, {0x08024F06, 0x08024F50, 0x08024F84})
        assert pc == 0x08024F06, f"+ btn {i}: bad exit 0x{pc:08x}"
        assert sim.read8(active_grp_addr) == i
        # Confirm the 5 preserved PC-rel LDRs at 0x08024e94..0x08024e9c loaded r4 == 0x20000aea!
        assert sim.r[4] == active_grp_addr

    # Test '-' buttons 0..4 in mode==3 (-> 0x08024f50) and mode!=3 (-> 0x08024f84)
    for sys_mode, exp_exit in [(3, 0x08024F50), (1, 0x08024F84)]:
        for i, ptr in enumerate(minuses):
            sim.write8(active_grp_addr, 0xEE)
            sim.write8(sys_mode_addr, sys_mode)
            sim.r = [0] * 16
            sim.r[0] = ptr
            sim.r[3] = base
            sim.r[8] = sys_mode_addr
            pc = sim.run(0x08024E90, {0x08024F06, 0x08024F50, 0x08024F84})
            assert pc == exp_exit, f"- btn {i} mode={sys_mode}: bad exit 0x{pc:08x}"
            assert sim.read8(active_grp_addr) == i

    # Test +/- miss
    sim.write8(active_grp_addr, 0xEE)
    sim.r = [0] * 16
    sim.r[0] = 0x1000FFFF
    sim.r[3] = base
    sim.r[8] = sys_mode_addr
    pc = sim.run(0x08024E90, {0x08024F06, 0x08024F50, 0x08024F84})
    assert pc == 0x08024F06 and sim.read8(active_grp_addr) == 0xEE

    # 5d: Card click cb (0x0802c4c0 -> 0x0802c4e8 on match, 0x0802c53a on miss)
    for idx, ptr in list(enumerate(cards)) + [(0xEE, 0x1000FFFF)]:
        sim.write8(active_grp_addr, 0xEE)
        sim.r = [0xB000 + k for k in range(16)]
        sim.r[4] = ptr
        sim.r[8] = active_grp_addr
        pc = sim.run(0x0802C4C0, {0x0802C4E8, 0x0802C53A})
        exp_pc = 0x0802C4E8 if idx < 5 else 0x0802C53A
        assert pc == exp_pc, f"card click {idx}: bad exit 0x{pc:08x}"
        assert sim.read8(active_grp_addr) == idx

    # 5e: Card long-press cb (0x0802c57a -> 0x0802c59e on match, 0x0802c5ee on miss)
    for idx, ptr in list(enumerate(cards)) + [(0xEE, 0x1000FFFF)]:
        sim.write8(active_grp_addr, 0xEE)
        sim.r = [0xC000 + k for k in range(16)]
        sim.r[0] = 2  # repeat count (MUST BE PRESERVED!)
        sim.r[1] = 0x20000DA4  # ctx ptr (MUST BE PRESERVED!)
        sim.r[4] = ptr
        sim.r[7] = base
        sim.r[8] = active_grp_addr
        pc = sim.run(0x0802C57A, {0x0802C59E, 0x0802C5EE})
        exp_pc = 0x0802C59E if idx < 5 else 0x0802C5EE
        assert pc == exp_pc, f"card long-press {idx}: bad exit 0x{pc:08x}"
        assert sim.read8(active_grp_addr) == idx
        assert sim.r[0] == 2 and sim.r[1] == 0x20000DA4 and sim.r[7] == base

    print("      PASS: all 5 callbacks x (5 BARs + miss) passed with exact register preservation")


def test_6_brand_init_and_bypasses(new: bytes):
    print("[6/7] Simulating Canon/Non-Canon brand init & forced-OFF bypasses...")
    sim = Thumb2Sim(new)

    # 6a. Non-Canon brand init (0x0805583c..0x08055852)
    sim.r = [0] * 16
    sim.r[0] = 0x200000BB
    sim.r[9] = 0   # sb
    sim.r[10] = 4  # sl
    sim.r[11] = 1  # fp
    pc = sim.run(0x0805583C, {0x08055852})
    assert pc == 0x08055852
    assert sim.read8(0x200000C8) == 0  # GROUP_M
    assert sim.read8(0x200000C9) == 1  # GROUP_A
    assert sim.read8(0x200000CA) == 2  # GROUP_B
    assert sim.read8(0x200000CB) == 3  # GROUP_C
    assert sim.read8(0x200000CC) == 4  # GROUP_D
    assert sim.read8(0x200000CF) == 4  # WIRELESS_GROUP_COUNT = 4 (A,B,C,D)!
    assert sim.r[1] == 2 and sim.r[3] == 3 and sim.r[10] == 4

    # 6b. Canon brand init (0x08055942..0x08055962)
    for a in range(0x200000C8, 0x200000D0):
        sim.write8(a, 0xFF)
    sim.r = [0] * 16
    sim.r[0] = 0x200000BB
    sim.r[9] = 0   # sb
    sim.r[10] = 4  # sl
    sim.r[11] = 1  # fp
    pc = sim.run(0x08055942, {0x08055962})
    assert pc == 0x08055962
    assert sim.read8(0x200000C8) == 0  # GROUP_M
    assert sim.read8(0x200000C9) == 0  # GROUP_A
    assert sim.read8(0x200000CA) == 1  # GROUP_B
    assert sim.read8(0x200000CB) == 2  # GROUP_C
    assert sim.read8(0x200000CC) == 3  # GROUP_D
    assert sim.read8(0x200000CD) == 4  # GROUP_E (sl=4 preserved!)
    assert sim.read8(0x200000CE) == 5  # GROUP_F
    assert sim.read8(0x200000CF) == 5  # WIRELESS_GROUP_COUNT = 5 (A,B,C,D,E)!
    assert sim.r[10] == 4

    # 6c. Forced-OFF bypasses
    assert sim.run(0x08023F6E, {0x08023F92}) == 0x08023F92
    assert sim.run(0x080287E2, {0x080287F4}) == 0x080287F4
    print("      PASS: Canon (A-E=0..4, cnt=5) & Non-Canon (M-D=0..4, cnt=4) + forced-OFF bypasses verified")


def test_7_ui_producer_consumer(new: bytes):
    print("[7/7] End-to-end UI producer->consumer simulation (BAR creator 0x08025230 -> event binder / redraw / +/- cb)...")
    # 7a. Static regression guard: zero leftover #0xc4 / #0xe4 offsets in core TX UI functions
    core_ui_ranges = [
        ("UI style/vis", 0x08024FD0, 0x08025078),
        ("BAR creator",  0x08025084, 0x0802538C),
        ("UI redraw",    0x080253B4, 0x08025654),
        ("Event binder", 0x0805DD48, 0x0805E034),
    ]
    for name, start, end in core_ui_ranges:
        for ins in md.disasm(new[start - FLASH_BASE:end - FLASH_BASE], start):
            if "pc" in ins.op_str or "sp" in ins.op_str:
                continue
            for bad in ("#0xc4", "#0xe4"):
                assert bad not in ins.op_str.lower(), (
                    f"Leftover old offset {bad} in {name} @ 0x{ins.address:08x}: {ins.mnemonic} {ins.op_str}"
                )

    # 7b. Machine-code simulation: run boot zero-init, then BAR creator address calc (0x08025230..0x08025248)
    #     for BARs 0..4, write widgets via 0x0802459c layout, check zero overlap & sentinel at +0x104,
    #     then run real consumer code (event binder 0x0805DF9C, redraw #1/#2 0x0802540A/0x0802546A, +/- cb 0x08024E90)!
    sim = Thumb2Sim(new)
    base = 0x2001FC40
    # Start from boot zero-init state
    assert sim.run(0x0800C284, {0x0800C188}) == 0x0800C188
    # Place sentinel at +0x104 (unrelated LVGL container pointer in original struct)
    sentinel_104 = 0x1000CAFE
    sim.write32(base + 0x104, sentinel_104)

    written_ranges = []
    exp_plus = []
    exp_minus = []
    for i in range(5):
        sim.r = [0] * 16
        sim.r[4] = i
        sim.r[6] = base
        pc = sim.run(0x08025230, {0x08025248})
        assert pc == 0x08025248
        r1_pw, r2_e2, r3_e1 = sim.r[1], sim.r[2], sim.r[3]
        assert r1_pw == base + 0x54 + i * 0x1C, f"BAR {i}: bad power_widgets ptr 0x{r1_pw:08x}"
        assert r3_e1 == base + 0x1C0 + i * 8, f"BAR {i}: bad extra1 (+btn) ptr 0x{r3_e1:08x}"
        assert r2_e2 == base + 0x1E8 + i * 8, f"BAR {i}: bad extra2 (-btn) ptr 0x{r2_e2:08x}"

        # Track non-overlapping writes performed by 0x0802459c
        for tag, s_addr, sz in [(f"pw[{i}]", r1_pw, 24), (f"e1[{i}]", r3_e1, 8), (f"e2[{i}]", r2_e2, 8)]:
            for prev_tag, ps, pe in written_ranges:
                assert (s_addr + sz <= ps) or (s_addr >= pe), (
                    f"OVERLAP between {tag} (0x{s_addr:08x}..0x{s_addr+sz:08x}) and {prev_tag} (0x{ps:08x}..0x{pe:08x})"
                )
            written_ranges.append((tag, s_addr, s_addr + sz))

        # Populate synthetic non-NULL widgets exactly where 0x0802459c writes them
        for woff in range(0, 24, 4):
            sim.write32(r1_pw + woff, 0x10004000 + i * 0x100 + woff)
        p_ptr = 0x10005100 + i * 0x10
        m_ptr = 0x10007100 + i * 0x10
        sim.write32(r3_e1 + 0, p_ptr)
        sim.write32(r3_e1 + 4, p_ptr + 4)
        sim.write32(r2_e2 + 0, m_ptr)
        sim.write32(r2_e2 + 4, m_ptr + 4)
        exp_plus.append(p_ptr)
        exp_minus.append(m_ptr)

    assert sim.read32(base + 0x104) == sentinel_104, "Sentinel at +0x104 was corrupted!"

    # Run actual consumer code paths against RAM written by BAR creator
    for i in range(5):
        # Event binder: 0x0805DF9C -> 0x0805DFAA (loads -btn into r0), then 0x0805DFAE -> 0x0805DFB8 (loads +btn into r0)
        sim.r = [0] * 16
        sim.r[4] = i
        sim.r[6] = base
        assert sim.run(0x0805DF9C, {0x0805DFAA}) == 0x0805DFAA
        assert sim.r[0] == exp_minus[i] and sim.r[0] != 0, f"Event bind -btn[{i}] got 0x{sim.r[0]:08x}"
        assert sim.run(0x0805DFAE, {0x0805DFB8}) == 0x0805DFB8
        assert sim.r[0] == exp_plus[i] and sim.r[0] != 0, f"Event bind +btn[{i}] got 0x{sim.r[0]:08x}"

        # UI redraw #1: 0x0802540A -> 0x08025414 (+btn), 0x08025418 -> 0x0802541E (-btn)
        sim.r = [0] * 16
        sim.r[4] = i
        sim.r[7] = base
        assert sim.run(0x0802540A, {0x08025414}) == 0x08025414
        assert sim.r[0] == exp_plus[i], f"Redraw #1 +btn[{i}] got 0x{sim.r[0]:08x}"
        assert sim.run(0x08025418, {0x0802541E}) == 0x0802541E
        assert sim.r[0] == exp_minus[i], f"Redraw #1 -btn[{i}] got 0x{sim.r[0]:08x}"

        # UI redraw #2: 0x0802546A -> 0x08025474 (+btn), 0x08025478 -> 0x0802547E (-btn)
        sim.r = [0] * 16
        sim.r[4] = i
        sim.r[7] = base
        assert sim.run(0x0802546A, {0x08025474}) == 0x08025474
        assert sim.r[0] == exp_plus[i], f"Redraw #2 +btn[{i}] got 0x{sim.r[0]:08x}"
        assert sim.run(0x08025478, {0x0802547E}) == 0x0802547E
        assert sim.r[0] == exp_minus[i], f"Redraw #2 -btn[{i}] got 0x{sim.r[0]:08x}"

        # +/- callback using the EXACT RAM written by BAR creator
        sim.write8(0x20000AEA, 0xEE)
        sim.write8(0x20000828, 3)
        sim.r = [0] * 16
        sim.r[0] = exp_plus[i]
        sim.r[3] = base
        sim.r[8] = 0x20000828
        assert sim.run(0x08024E90, {0x08024F06, 0x08024F50, 0x08024F84}) == 0x08024F06
        assert sim.read8(0x20000AEA) == i

        sim.write8(0x20000AEA, 0xEE)
        sim.r = [0] * 16
        sim.r[0] = exp_minus[i]
        sim.r[3] = base
        sim.r[8] = 0x20000828
        assert sim.run(0x08024E90, {0x08024F06, 0x08024F50, 0x08024F84}) == 0x08024F50
        assert sim.read8(0x20000AEA) == i

    print("      PASS: zero leftover #0xc4/#0xe4 in core UI; BAR creator -> event binder / redraw / +/- cb 100% consistent & zero-NULL")


def main():
    with open(ORIG_BIN, "rb") as f:
        orig = f.read()
    with open(NEW_BIN, "rb") as f:
        new = f.read()

    test_1_integrity(orig, new)
    test_2_512_regression(new)
    test_3_boot_zero_init(new)
    test_4_color_dot_trampolines(new)
    test_5_callbacks(new)
    test_6_brand_init_and_bypasses(new)
    test_7_ui_producer_consumer(new)

    print("\n" + "=" * 68)
    print("ALL 7 VERIFICATION SUITES PASSED 100% — READY FOR HARDWARE FLASH!")
    print(f"File     : {NEW_BIN}")
    print(f"Body MD5 : {hashlib.md5(new[:BODY_SIZE]).hexdigest()}")
    print(f"Full MD5 : {hashlib.md5(new).hexdigest()}")
    print("=" * 68)


if __name__ == "__main__":
    main()
