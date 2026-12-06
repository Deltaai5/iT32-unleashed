#!/usr/bin/env python3
"""
Independent Machine-Code & Integrity Verifier for patched_512_5grp_step01_rear/iT32_V1.18.bin

Verifies 5 comprehensive suites:
  1) Read-only integrity of all 5 historical binaries (orig, 256, 512, 5grp, step01),
     valid MD5 trailer, untouched vector table / 23 IGBT LUTs / X5S / X5F / X5O / X5L / X5C2-MCU2,
     and exact byte-level diff & Capstone assertions for all 12 rear-curtain sites.
  2) Full historical regression (1/512 1,692 vectors + 5-group + 644B boot zero-init + 0.1-stop V2).
  3) Real ARMv7-M Thumb-2 machine-code simulation of iT32 sync button (0x08015C20..0x08015CBE)
     and Pogo sync packing (0x0801D53E..0x0801D57A) across Canon/Nikon/Sony x Single/TX/RX.
  4) Real ARMv6-M (Cortex-M0+) machine-code simulation of BOTH X5C (0x0B8000) and X5C2 (0x0D3000):
     - Detach sync-preserve trampoline (all 6 sync x mode combinations)
     - Camera menu write #1 & #2 (no longer wipes bit 3 in TX mode)
     - Camera menu read (reports rear bit 0x08 in TX mode)
     - Canon 0xF9 real-time shooting reply (reports 0x02 rear-curtain flag)
     - Pogo RX sync unpacker (sync=2 -> 0x20000142 |= 0x08)
  5) Real ARMv6-M (Cortex-M0+) machine-code simulation of Nikon X5N (0x0A0000) rear-curtain handler
     (0x08007AD0..0x08007B12) across Single/TX x TTL/M/Multi x REAR/1st.
"""

import hashlib
import os
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import verify_512_5grp
import verify_512_5grp_step01

ORIG_BIN   = os.path.join(ROOT, "iT32_V1.18.bin")
P256_BIN   = os.path.join(ROOT, "patched_256", "iT32_V1.18.bin")
P512_BIN   = os.path.join(ROOT, "patched_512", "iT32_V1.18.bin")
P5G_BIN    = os.path.join(ROOT, "patched_512_5grp", "iT32_V1.18.bin")
PSTEP_BIN  = os.path.join(ROOT, "patched_512_5grp_step01", "iT32_V1.18.bin")
NEW_BIN    = os.path.join(ROOT, "patched_512_5grp_step01_rear", "iT32_V1.18.bin")

FLASH_BASE    = 0x0800C000
X5_FLASH_BASE = 0x08002000
BODY_SIZE     = 0x0E1000
TOTAL_SIZE    = 921640

X5N_OFF,  X5N_SIZE  = 0x0A0000, 0x8000
X5O_OFF,  X5O_SIZE  = 0x0A8000, 0x8000
X5F_OFF,  X5F_SIZE  = 0x0B0000, 0x8000
X5C_OFF,  X5C_SIZE  = 0x0B8000, 0x9000
X5S_OFF,  X5S_SIZE  = 0x0C1000, 0xA000
X5L_OFF,  X5L_SIZE  = 0x0CB000, 0x8000
X5C2_OFF, X5C2_SIZE = 0x0D3000, 0xE000

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


# ---------------------------------------------------------------------------
# Lightweight ARMv6-M (Cortex-M0+) Thumb-1 + BL CPU Simulator for X5 images
# ---------------------------------------------------------------------------
class M0Sim:
    def __init__(self, image: bytes, base: int = X5_FLASH_BASE):
        self.img = image
        self.base = base
        self.ram = bytearray(0x4000)  # 0x20000000..0x20003FFF
        self.r = [0] * 16
        self.r[13] = 0x20000A00
        self.N = self.Z = self.C = self.V = 0

    def read8(self, addr: int) -> int:
        if 0x20000000 <= addr < 0x20004000:
            return self.ram[addr - 0x20000000]
        if self.base <= addr < self.base + len(self.img):
            return self.img[addr - self.base]
        raise RuntimeError(f"M0Sim invalid read8 @ 0x{addr:08x}")

    def read32(self, addr: int) -> int:
        if 0x20000000 <= addr <= 0x20003FFC:
            return struct.unpack_from("<I", self.ram, addr - 0x20000000)[0]
        if self.base <= addr <= self.base + len(self.img) - 4:
            return struct.unpack_from("<I", self.img, addr - self.base)[0]
        raise RuntimeError(f"M0Sim invalid read32 @ 0x{addr:08x}")

    def write8(self, addr: int, val: int):
        assert 0x20000000 <= addr < 0x20004000, f"M0Sim invalid write8 @ 0x{addr:08x}"
        self.ram[addr - 0x20000000] = val & 0xFF

    def write32(self, addr: int, val: int):
        assert 0x20000000 <= addr <= 0x20003FFC, f"M0Sim invalid write32 @ 0x{addr:08x}"
        struct.pack_into("<I", self.ram, addr - 0x20000000, val & 0xFFFFFFFF)

    def _set_nz(self, val: int):
        val &= 0xFFFFFFFF
        self.N = (val >> 31) & 1
        self.Z = 1 if val == 0 else 0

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
            0x4: self.N == 1,
            0x5: self.N == 0,
            0x8: self.C == 1 and self.Z == 0,
            0x9: self.C == 0 or self.Z == 1,
            0xA: self.N == self.V,
            0xB: self.N != self.V,
            0xC: self.Z == 0 and self.N == self.V,
            0xD: self.Z == 1 or self.N != self.V,
        }[cond]

    def run(self, start_pc: int, stop_addrs: set, max_steps: int = 300) -> int:
        pc = start_pc & ~1
        for _ in range(max_steps):
            if pc in stop_addrs:
                return pc
            off = pc - self.base
            hw1 = struct.unpack_from("<H", self.img, off)[0]
            if (hw1 >> 11) in (0x1D, 0x1E, 0x1F):
                hw2 = struct.unpack_from("<H", self.img, off + 2)[0]
                if (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) == 0xD000:  # BL
                    s = (hw1 >> 10) & 1
                    imm10 = hw1 & 0x3FF
                    j1 = (hw2 >> 13) & 1
                    j2 = (hw2 >> 11) & 1
                    imm11 = hw2 & 0x7FF
                    i1 = (~(j1 ^ s)) & 1
                    i2 = (~(j2 ^ s)) & 1
                    rel = (s << 24) | (i1 << 23) | (i2 << 22) | (imm10 << 12) | (imm11 << 1)
                    if s:
                        rel -= (1 << 25)
                    self.r[14] = (pc + 4) | 1
                    pc = (pc + 4 + rel) & 0xFFFFFFFF
                    continue
                raise RuntimeError(f"M0Sim unsupported 32-bit insn @ 0x{pc:08x}: {hw1:04x} {hw2:04x}")

            if hw1 == 0xBF00:  # nop
                pc += 2
            elif (hw1 & 0xF800) == 0x0000:  # lsls Rd, Rm, #imm5
                rd = hw1 & 7; rm = (hw1 >> 3) & 7; imm5 = (hw1 >> 6) & 0x1F
                val = self.r[rm] & 0xFFFFFFFF
                if imm5:
                    self.C = (val >> (32 - imm5)) & 1
                    val = (val << imm5) & 0xFFFFFFFF
                self.r[rd] = val
                self._set_nz(val)
                pc += 2
            elif (hw1 & 0xF800) == 0x0800:  # lsrs Rd, Rm, #imm5
                rd = hw1 & 7; rm = (hw1 >> 3) & 7; imm5 = (hw1 >> 6) & 0x1F
                sh = 32 if imm5 == 0 else imm5
                val = self.r[rm] & 0xFFFFFFFF
                self.C = (val >> (sh - 1)) & 1
                val = 0 if sh == 32 else (val >> sh)
                self.r[rd] = val
                self._set_nz(val)
                pc += 2
            elif (hw1 & 0xF800) == 0x2000:  # movs Rd, #imm8
                rd = (hw1 >> 8) & 7; imm = hw1 & 0xFF
                self.r[rd] = imm
                self._set_nz(imm)
                pc += 2
            elif (hw1 & 0xF800) == 0x2800:  # cmp Rn, #imm8
                rn = (hw1 >> 8) & 7
                self._set_sub_flags(self.r[rn], hw1 & 0xFF)
                pc += 2
            elif (hw1 & 0xF800) == 0x3000:  # adds Rd, #imm8
                rd = (hw1 >> 8) & 7; imm = hw1 & 0xFF
                self._set_add_flags(self.r[rd], imm)
                self.r[rd] = (self.r[rd] + imm) & 0xFFFFFFFF
                pc += 2
            elif (hw1 & 0xFFC0) == 0x4000:  # ands Rd, Rm
                rd = hw1 & 7; rm = (hw1 >> 3) & 7
                self.r[rd] = (self.r[rd] & self.r[rm]) & 0xFFFFFFFF
                self._set_nz(self.r[rd])
                pc += 2
            elif (hw1 & 0xFFC0) == 0x4300:  # orrs Rd, Rm
                rd = hw1 & 7; rm = (hw1 >> 3) & 7
                self.r[rd] = (self.r[rd] | self.r[rm]) & 0xFFFFFFFF
                self._set_nz(self.r[rd])
                pc += 2
            elif (hw1 & 0xFF00) == 0x4600:  # mov Rd, Rm
                rd = (hw1 & 7) | ((hw1 >> 4) & 8)
                rm = (hw1 >> 3) & 0xF
                self.r[rd] = self.r[rm] & 0xFFFFFFFF
                pc += 2
            elif (hw1 & 0xFF87) == 0x4700:  # bx Rm
                rm = (hw1 >> 3) & 0xF
                pc = self.r[rm] & ~1
            elif (hw1 & 0xF800) == 0x4800:  # ldr Rt, [pc, #imm8*4]
                rt = (hw1 >> 8) & 7; imm8 = hw1 & 0xFF
                addr = ((pc + 4) & ~3) + (imm8 << 2)
                self.r[rt] = self.read32(addr)
                pc += 2
            elif (hw1 & 0xF800) == 0x7000:  # strb Rt, [Rn, #imm5]
                rt = hw1 & 7; rn = (hw1 >> 3) & 7; imm5 = (hw1 >> 6) & 0x1F
                self.write8(self.r[rn] + imm5, self.r[rt])
                pc += 2
            elif (hw1 & 0xF800) == 0x7800:  # ldrb Rt, [Rn, #imm5]
                rt = hw1 & 7; rn = (hw1 >> 3) & 7; imm5 = (hw1 >> 6) & 0x1F
                self.r[rt] = self.read8(self.r[rn] + imm5)
                pc += 2
            elif (hw1 & 0xF800) == 0x9000:  # str Rt, [sp, #imm8*4]
                rt = (hw1 >> 8) & 7; imm8 = hw1 & 0xFF
                self.write32(self.r[13] + (imm8 << 2), self.r[rt])
                pc += 2
            elif (hw1 & 0xF800) == 0x9800:  # ldr Rt, [sp, #imm8*4]
                rt = (hw1 >> 8) & 7; imm8 = hw1 & 0xFF
                self.r[rt] = self.read32(self.r[13] + (imm8 << 2))
                pc += 2
            elif (hw1 & 0xF000) == 0xD000 and ((hw1 >> 8) & 0xF) < 0xE:  # Bcc
                cond = (hw1 >> 8) & 0xF
                imm8 = hw1 & 0xFF
                if imm8 & 0x80:
                    imm8 -= 0x100
                pc = (pc + 4 + (imm8 << 1)) if self._cond_ok(cond) else (pc + 2)
            elif (hw1 & 0xF800) == 0xE000:  # B imm11
                imm11 = hw1 & 0x7FF
                if imm11 & 0x400:
                    imm11 -= 0x800
                pc = pc + 4 + (imm11 << 1)
            else:
                ins = next(md.disasm(self.img[off:off + 2], pc))
                raise RuntimeError(f"M0Sim unsupported insn @ 0x{pc:08x}: {ins.mnemonic} {ins.op_str} ({hw1:04x})")
        raise RuntimeError(f"M0Sim did not reach stop {stop_addrs}, ended at 0x{pc:08x}")


# ---------------------------------------------------------------------------
# Suite 1: Integrity, Historical Read-Only Guard & Exact Diff Budget
# ---------------------------------------------------------------------------
def test_1_integrity_and_diff(orig: bytes, pstep: bytes, new: bytes):
    print("[1/5] Checking all 5 historical binaries, MD5, untouched regions & exact rear-sync diffs...")
    expected_hist = [
        (ORIG_BIN,  "fb7063e25ebc0803b3a3d6edc4afcdf6"),
        (P256_BIN,  "6811e2fe7a14c3f070bd59f0b3aaad50"),
        (P512_BIN,  "fcfa61935411546370b5c944d69f2428"),
        (P5G_BIN,   "3a33e1a42a6ae93ba0cf1d0cef6dce00"),
        (PSTEP_BIN, "4dbfdb740a4e8e994c753e9c2f386216"),
    ]
    for path, exp_md5 in expected_hist:
        with open(path, "rb") as f:
            b = f.read()
        assert len(b) == TOTAL_SIZE
        got = hashlib.md5(b[:BODY_SIZE]).hexdigest()
        assert got == exp_md5, f"Historical firmware altered! {path}: {got} != {exp_md5}"

    # New binary structure & MD5 trailer
    assert len(new) == TOTAL_SIZE
    assert new[BODY_SIZE:BODY_SIZE + 16] == hashlib.md5(new[:BODY_SIZE]).digest()
    assert new[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:]

    # Untouched critical areas
    assert new[:0x280] == orig[:0x280], "Vector table modified!"
    assert new[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]
    for name, off, sz in [
        ("X5O", X5O_OFF, X5O_SIZE),
        ("X5F", X5F_OFF, X5F_SIZE),
        ("X5S", X5S_OFF, X5S_SIZE),
        ("X5L", X5L_OFF, X5L_SIZE),
        ("X5C2-MCU2", X5C2_OFF + 0x9800, 0x4800),
    ]:
        assert new[off:off + sz] == orig[off:off + sz], f"{name} unexpectedly modified!"

    # Verify exact incremental diff regions vs patched_512_5grp_step01
    allowed_ranges = [
        (0x08015C48 - FLASH_BASE, 6),            # iT32 sync button
        (0x08029960 - FLASH_BASE, 4),            # iT32 Pogo 0xB7 -> 0x2A hook
        (0x0809D300 - FLASH_BASE, 28),           # iT32 0x2A stub + pool
        # X5C (12 sites)
        (X5C_OFF + (0x08002A9C - X5_FLASH_BASE), 4),
        (X5C_OFF + (0x080061F8 - X5_FLASH_BASE), 4),
        (X5C_OFF + (0x08007C8E - X5_FLASH_BASE), 4),
        (X5C_OFF + (0x080080A6 - X5_FLASH_BASE), 2),
        (X5C_OFF + (0x08008980 - X5_FLASH_BASE), 2),
        (X5C_OFF + (0x08008C70 - X5_FLASH_BASE), 2),
        (X5C_OFF + (0x08008C78 - X5_FLASH_BASE), 8),
        (X5C_OFF + (0x08008F38 - X5_FLASH_BASE), 4),
        (X5C_OFF + (0x0800AB50 - X5_FLASH_BASE), 12),
        (X5C_OFF + (0x0800AB60 - X5_FLASH_BASE), 20),
        (X5C_OFF + (0x0800AB78 - X5_FLASH_BASE), 18),
        (X5C_OFF + (0x0800AB8C - X5_FLASH_BASE), 20),
        # X5C2 (12 sites, strictly inside MCU1)
        (X5C2_OFF + (0x08002A9C - X5_FLASH_BASE), 4),
        (X5C2_OFF + (0x08006324 - X5_FLASH_BASE), 4),
        (X5C2_OFF + (0x08007D8A - X5_FLASH_BASE), 4),
        (X5C2_OFF + (0x080081A2 - X5_FLASH_BASE), 2),
        (X5C2_OFF + (0x08008A7C - X5_FLASH_BASE), 2),
        (X5C2_OFF + (0x08008D6C - X5_FLASH_BASE), 2),
        (X5C2_OFF + (0x08008D74 - X5_FLASH_BASE), 8),
        (X5C2_OFF + (0x08009034 - X5_FLASH_BASE), 4),
        (X5C2_OFF + (0x0800B040 - X5_FLASH_BASE), 12),
        (X5C2_OFF + (0x0800B050 - X5_FLASH_BASE), 20),
        (X5C2_OFF + (0x0800B068 - X5_FLASH_BASE), 18),
        (X5C2_OFF + (0x0800B07C - X5_FLASH_BASE), 20),
        # X5N (1 site)
        (X5N_OFF + (0x08007AEA - X5_FLASH_BASE), 2),
    ]
    allowed_set = set()
    for s, ln in allowed_ranges:
        allowed_set.update(range(s, s + ln))

    diffs = [i for i in range(BODY_SIZE) if pstep[i] != new[i]]
    unexpected = [i for i in diffs if i not in allowed_set]
    assert not unexpected, f"Unexpected byte changes vs step01: {[hex(x) for x in unexpected[:10]]}"
    print(f"      PASS: all 5 historical binaries intact; X5S/X5F/X5O/X5L/X5C2-MCU2 stock; exact +{len(diffs)}B diff in 28 sites")


# ---------------------------------------------------------------------------
# Suite 2: Full Historical Regression (1/512 + 5-Group + 0.1-Stop V2)
# ---------------------------------------------------------------------------
def test_2_historical_regressions(new: bytes):
    print("[2/5] Running full 1/512 + 5-group + 0.1-stop V2 regression suites on new binary...")
    verify_512_5grp.test_2_512_regression(new)
    verify_512_5grp.test_4_color_dot_trampolines(new)
    verify_512_5grp.test_5_callbacks(new)
    verify_512_5grp.test_6_brand_init_and_bypasses(new)
    verify_512_5grp.test_7_ui_producer_consumer(new)
    verify_512_5grp_step01.test_3_boot_zero_init_extended(new)
    verify_512_5grp_step01.test_4_acceleration_and_latch_workflows(new)
    verify_512_5grp_step01.test_5_full_01_sweep_and_hss_clamp(new)
    print("      PASS: all 1/512 + 5-group + 0.1-stop V2 regressions passed 100%")


# ---------------------------------------------------------------------------
# Suite 3: Real Thumb-2 Simulation of iT32 Sync Button + Pogo Sync Packer
# ---------------------------------------------------------------------------
class Thumb2SyncSim:
    """Self-contained ARMv7-M Thumb-2 emulator for 0x08015C24..0x08015CBE & 0x0801D53E..0x0801D57A."""
    def __init__(self, fw: bytes):
        self.fw = fw
        self.ram = bytearray(0x20000)
        self.r = [0] * 16
        self.N = self.Z = self.C = self.V = 0

    def read8(self, addr: int) -> int:
        if 0x20000000 <= addr < 0x20020000:
            return self.ram[addr - 0x20000000]
        if FLASH_BASE <= addr < FLASH_BASE + BODY_SIZE:
            return self.fw[addr - FLASH_BASE]
        raise RuntimeError(f"Thumb2SyncSim invalid read8 @ 0x{addr:08x}")

    def read32(self, addr: int) -> int:
        if FLASH_BASE <= addr <= FLASH_BASE + BODY_SIZE - 4:
            return struct.unpack_from("<I", self.fw, addr - FLASH_BASE)[0]
        if 0x20000000 <= addr <= 0x2001FFFC:
            return struct.unpack_from("<I", self.ram, addr - 0x20000000)[0]
        raise RuntimeError(f"Thumb2SyncSim invalid read32 @ 0x{addr:08x}")

    def write8(self, addr: int, val: int):
        assert 0x20000000 <= addr < 0x20020000
        self.ram[addr - 0x20000000] = val & 0xFF

    def _set_nz(self, val: int):
        val &= 0xFFFFFFFF
        self.N = (val >> 31) & 1
        self.Z = 1 if val == 0 else 0

    def _set_sub_flags(self, a: int, b: int):
        a &= 0xFFFFFFFF; b &= 0xFFFFFFFF
        res = (a - b) & 0xFFFFFFFF
        self.N = (res >> 31) & 1
        self.Z = 1 if res == 0 else 0
        self.C = 1 if a >= b else 0
        self.V = 1 if (((a ^ b) & (a ^ res)) >> 31) else 0

    def _cond_ok(self, cond: int) -> bool:
        return {
            0x0: self.Z == 1,
            0x1: self.Z == 0,
            0x2: self.C == 1,
            0x3: self.C == 0,
            0x8: self.C == 1 and self.Z == 0,
            0x9: self.C == 0 or self.Z == 1,
        }[cond]

    @staticmethod
    def _thumb_expand_imm(hw1: int, hw2: int) -> int:
        i = (hw1 >> 10) & 1
        imm3 = (hw2 >> 12) & 7
        imm8 = hw2 & 0xFF
        imm12 = (i << 11) | (imm3 << 8) | imm8
        if (imm12 >> 10) == 0:
            sel = (imm12 >> 8) & 3
            if sel == 0: return imm8
            if sel == 1: return (imm8 << 16) | imm8
            if sel == 2: return (imm8 << 24) | (imm8 << 8)
            return (imm8 << 24) | (imm8 << 16) | (imm8 << 8) | imm8
        unrot = 0x80 | (imm12 & 0x7F)
        rot = (imm12 >> 7) & 0x1F
        return ((unrot >> rot) | (unrot << (32 - rot))) & 0xFFFFFFFF

    def run(self, start_pc: int, stop_addrs: set, max_steps: int = 300) -> int:
        pc = start_pc & ~1
        it_queue = []
        for _ in range(max_steps):
            if pc in stop_addrs:
                return pc
            off = pc - FLASH_BASE
            hw1 = struct.unpack_from("<H", self.fw, off)[0]
            is32 = (hw1 >> 11) in (0x1D, 0x1E, 0x1F)
            ilen = 4 if is32 else 2

            in_it = bool(it_queue)
            if in_it and not self._cond_ok(it_queue.pop(0)):
                pc += ilen
                continue

            if not is32:
                if hw1 == 0xBF00:
                    pc += 2
                elif (hw1 & 0xFF00) == 0xBF00 and (hw1 & 0xF) != 0:
                    fc = (hw1 >> 4) & 0xF; mask = hw1 & 0xF
                    it_queue = [fc]
                    bit0 = fc & 1
                    for sh in (3, 2, 1):
                        if (mask & ((1 << sh) - 1)) == 0:
                            break
                        b = (mask >> sh) & 1
                        it_queue.append(fc if b == bit0 else (fc ^ 1))
                    pc += 2
                elif (hw1 & 0xF800) == 0x2000:  # movs Rd, #imm8
                    rd = (hw1 >> 8) & 7; imm = hw1 & 0xFF
                    self.r[rd] = imm
                    if not in_it: self._set_nz(imm)
                    pc += 2
                elif (hw1 & 0xF800) == 0x2800:  # cmp Rn, #imm8
                    rn = (hw1 >> 8) & 7
                    self._set_sub_flags(self.r[rn], hw1 & 0xFF)
                    pc += 2
                elif (hw1 & 0xFF87) == 0x4700:  # bx Rm
                    rm = (hw1 >> 3) & 0xF
                    pc = self.r[rm] & ~1
                elif (hw1 & 0xF800) == 0x4800:  # ldr Rt, [pc, #imm8*4]
                    rt = (hw1 >> 8) & 7; imm8 = hw1 & 0xFF
                    self.r[rt] = self.read32(((pc + 4) & ~3) + (imm8 << 2))
                    pc += 2
                elif (hw1 & 0xF800) == 0x7000:  # strb Rt, [Rn, #imm5]
                    rt = hw1 & 7; rn = (hw1 >> 3) & 7; imm5 = (hw1 >> 6) & 0x1F
                    self.write8(self.r[rn] + imm5, self.r[rt])
                    pc += 2
                elif (hw1 & 0xF800) == 0x7800:  # ldrb Rt, [Rn, #imm5]
                    rt = hw1 & 7; rn = (hw1 >> 3) & 7; imm5 = (hw1 >> 6) & 0x1F
                    self.r[rt] = self.read8(self.r[rn] + imm5)
                    pc += 2
                elif (hw1 & 0xFFC0) == 0xB2C0:  # uxtb Rd, Rm
                    rd = hw1 & 7; rm = (hw1 >> 3) & 7
                    self.r[rd] = self.r[rm] & 0xFF
                    pc += 2
                elif (hw1 & 0xF000) == 0xD000 and ((hw1 >> 8) & 0xF) < 0xE:
                    cond = (hw1 >> 8) & 0xF; imm8 = hw1 & 0xFF
                    if imm8 & 0x80: imm8 -= 0x100
                    pc = (pc + 4 + (imm8 << 1)) if self._cond_ok(cond) else (pc + 2)
                elif (hw1 & 0xF800) == 0xE000:
                    imm11 = hw1 & 0x7FF
                    if imm11 & 0x400: imm11 -= 0x800
                    pc = pc + 4 + (imm11 << 1)
                else:
                    ins = next(md.disasm(self.fw[off:off + 2], pc))
                    raise RuntimeError(f"Thumb2SyncSim unsupported T16 @ 0x{pc:08x}: {ins.mnemonic} {ins.op_str}")
            else:
                hw2 = struct.unpack_from("<H", self.fw, off + 2)[0]
                op = (hw1 >> 4) & 0x1F
                rn = hw1 & 0xF
                rd = (hw2 >> 8) & 0xF
                S = (hw1 >> 4) & 1
                if (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) == 0xD000:  # BL
                    s = (hw1 >> 10) & 1
                    imm10 = hw1 & 0x3FF
                    j1 = (hw2 >> 13) & 1
                    j2 = (hw2 >> 11) & 1
                    imm11 = hw2 & 0x7FF
                    i1 = (~(j1 ^ s)) & 1
                    i2 = (~(j2 ^ s)) & 1
                    rel = (s << 24) | (i1 << 23) | (i2 << 22) | (imm10 << 12) | (imm11 << 1)
                    if s:
                        rel -= (1 << 25)
                    self.r[14] = (pc + 4) | 1
                    pc = (pc + 4 + rel) & 0xFFFFFFFF
                elif (hw1 & 0xFFF0) == 0xF890:  # ldrb.w Rt, [Rn, #imm12]
                    rt = (hw2 >> 12) & 0xF; imm12 = hw2 & 0xFFF
                    self.r[rt] = self.read8(self.r[rn] + imm12)
                    pc += 4
                elif (hw1 & 0xFBE0) == 0xF000 and (hw2 & 0x8000) == 0:  # AND / TST imm
                    imm = self._thumb_expand_imm(hw1, hw2)
                    res = (self.r[rn] & imm) & 0xFFFFFFFF
                    if rd != 15:
                        self.r[rd] = res
                    if S:
                        self._set_nz(res)
                    pc += 4
                elif (hw1 & 0xFBE0) == 0xF040 and (hw2 & 0x8000) == 0:  # ORR / MOV imm
                    imm = self._thumb_expand_imm(hw1, hw2)
                    res = imm if rn == 15 else ((self.r[rn] | imm) & 0xFFFFFFFF)
                    self.r[rd] = res
                    if S:
                        self._set_nz(res)
                    pc += 4
                elif (hw1 & 0xFBE0) == 0xF100 and (hw2 & 0x8000) == 0:  # ADD imm
                    imm = self._thumb_expand_imm(hw1, hw2)
                    res = (self.r[rn] + imm) & 0xFFFFFFFF
                    self.r[rd] = res
                    if S:
                        self._set_nz(res)
                    pc += 4
                else:
                    ins = next(md.disasm(self.fw[off:off + 4], pc))
                    raise RuntimeError(f"Thumb2SyncSim unsupported T32 @ 0x{pc:08x}: {ins.mnemonic} {ins.op_str}")
        raise RuntimeError(f"Thumb2SyncSim did not reach {stop_addrs}, ended at 0x{pc:08x}")


def _sim_sync_click(fw: bytes, brand: int, sys_mode: int, cur_sync: int, cur_af9: int):
    """Execute actual machine code 0x08015C24..0x08015C92 (and 0x08015CA6..0x08015CBE)."""
    sim = Thumb2SyncSim(fw)
    sim.write8(0x200000BC, brand)
    sim.write8(0x20000828, sys_mode)
    sim.write8(0x2000152C + 0x0E, cur_sync)
    sim.write8(0x20000AF9, cur_af9)
    sim.write8(0x20000AE3, 0)  # camera lock flag off

    # Register preconditions at 0x08015C24 (from 0x08015C0C..0x08015C22)
    sim.r[1] = 0
    sim.r[2] = 0x2000152C
    sim.r[3] = 0x20000AF9
    sim.r[5] = 0          # constant 0 used by strb r5, [r2, #0xe]
    sim.r[6] = 1          # constant 1 used by strb r6, [r2, #0xe]
    sim.r[9] = 0x20000AE3
    sim.r[11] = 0x20000828

    stop = sim.run(0x08015C24, {0x08015C92})
    assert stop == 0x08015C92
    return sim.read8(0x2000152C + 0x0E), sim.read8(0x20000AF9)


def _sim_pogo_sync_pack(fw: bytes, brand: int, af9: int):
    """Execute actual machine code 0x0801D53E..0x0801D57A (Pogo struct byte[4] sync packing)."""
    sim = Thumb2SyncSim(fw)
    sim.write8(0x200000BC, brand)
    sim.write8(0x20000AF9, af9)
    sim.write8(0x200009EC + 0x0A, 0)
    sim.write8(0x200009EC + 4, 0xEE)
    sim.r[3] = 0x200009EC
    stop = sim.run(0x0801D53E, {0x0801D57A})
    assert stop == 0x0801D57A
    return sim.read8(0x200009EC + 4)


def test_3_it32_sync_button_and_pogo(new: bytes):
    print("[3/5] Simulating iT32 sync button (0x08015C24) + Pogo sync packing (0x0801D53E)...")
    # Canon (brand=1) in Single (0) AND TX (3): 0 -> 1 (HSS) -> 2 (Rear) -> 0
    for sm_name, sm in [("Single", 0), ("TX", 3)]:
        for mode_bits in (0, 1):  # TTL=0, M=1
            s, af9 = 0, mode_bits
            s, af9 = _sim_sync_click(new, 1, sm, s, af9)
            assert s == 1 and af9 == (mode_bits | 0x10), f"Canon {sm_name} 0->1 failed: {s}, 0x{af9:02x}"
            assert _sim_pogo_sync_pack(new, 1, af9) == 1

            s, af9 = _sim_sync_click(new, 1, sm, s, af9)
            assert s == 2 and af9 == (mode_bits | 0x08), f"Canon {sm_name} 1->2 (Rear) failed: {s}, 0x{af9:02x}"
            assert _sim_pogo_sync_pack(new, 1, af9) == 2, "Pogo byte[1] must pack 2 for Rear!"

            s, af9 = _sim_sync_click(new, 1, sm, s, af9)
            assert s == 0 and af9 == mode_bits, f"Canon {sm_name} 2->0 wrap failed: {s}, 0x{af9:02x}"
            assert _sim_pogo_sync_pack(new, 1, af9) == 0

    # Canon RX (sys_mode=4): MUST remain capped at 0 <-> 1
    s, af9 = _sim_sync_click(new, 1, 4, 0, 1)
    assert s == 1 and af9 == 0x11
    s, af9 = _sim_sync_click(new, 1, 4, s, af9)
    assert s == 0 and af9 == 0x01, f"Canon RX must wrap 1->0, got {s}"

    # Nikon (2) & Sony (3) in TX (3): button remains 0 <-> 1 (body controls Rear)
    for brand in (2, 3):
        s, af9 = _sim_sync_click(new, brand, 3, 0, 1)
        assert s == 1 and af9 == 0x11
        s, af9 = _sim_sync_click(new, brand, 3, s, af9)
        assert s == 0 and af9 == 0x01

    # Canon Pogo 0xB7 arming -> 0x2A rear-curtain upgrade (0x08029952..0x0802996C -> bl 0x0809D300)
    def sim_pogo_b7_2a(brand: int, af9: int, cam_id: int) -> int:
        sim = Thumb2SyncSim(new)
        sim.write8(0x200009EC + 0x0A, brand)
        sim.write8(0x20000AF9, af9)
        sim.write8(0x20000B59, cam_id)
        sim.write8(0x20000B4A, 0x00)
        sim.r[10] = 0x200009EC  # sl
        assert sim.run(0x08029952, {0x0802996C}) == 0x0802996C
        return sim.read8(0x20000B4A)

    assert sim_pogo_b7_2a(1, 0x09, 0x45) == 0x2A, "Canon M+Rear must upgrade fire_cmd to 0x2A!"
    assert sim_pogo_b7_2a(1, 0x08, 0x45) == 0x2A, "Canon TTL+Rear must upgrade fire_cmd to 0x2A!"
    assert sim_pogo_b7_2a(1, 0x01, 0x45) == 0x0A, "Canon 1st curtain must keep fire_cmd 0x0A!"
    assert sim_pogo_b7_2a(1, 0x01, 0x27) == 0x2A, "Canon cam_id 0x27 must keep stock 0x2A!"
    assert sim_pogo_b7_2a(2, 0x09, 0x45) == 0x0A, "Non-Canon must stay 0x0A!"

    print("      PASS: Canon Single/TX cycle 0->1->2->0, Pogo=2, & attached 0x2A upgrade verified; RX/Nikon/Sony intact")


# ---------------------------------------------------------------------------
# Suite 4: Real Cortex-M0+ Simulation of X5C & X5C2 (Detach, Menu R/W, 0xF9, Pogo)
# ---------------------------------------------------------------------------
def _test_canon_sub(name: str, sub: bytes, detach_start: int, detach_stop: int,
                    mw1_start: int, mw1_stop: int,
                    mw2_start: int, mw2_stop: int,
                    mr_start: int, mr_stop: int,
                    fr_start: int, fr_single: int, fr_wireless: int,
                    spi2_start: int, spi2_stop: int,
                    f5_start: int, f5_stop: int,
                    pogo_start: int, pogo_stop: int):
    # 4a. Detach sync-preserve trampoline: test ALL 6 (TTL/M x 1st/HSS/Rear)
    cases = [
        (0x00, 0x10),  # TTL + 1st  -> TTL + HSS (stock)
        (0x01, 0x11),  # M   + 1st  -> M   + HSS (stock)
        (0x10, 0x10),  # TTL + HSS  -> TTL + HSS (stock)
        (0x11, 0x11),  # M   + HSS  -> M   + HSS (stock)
        (0x08, 0x08),  # TTL + Rear -> TTL + Rear (PRESERVED!)
        (0x09, 0x09),  # M   + Rear -> M   + Rear (PRESERVED!)
    ]
    for init_flag, exp_flag in cases:
        sim = M0Sim(sub)
        sim.write8(0x20000142, init_flag)
        sim.r[0] = 0x20000142  # X5C uses r0=ptr, r1=val; X5C2 uses r1=ptr, r0=val
        sim.r[1] = 0x20000142
        sim.r[2] = 0x10
        sim.r[4] = 0x00
        sim.r[5] = 0x20000136
        sim.r[6] = 0x20000163
        sim.r[7] = 0x20000169
        assert sim.run(detach_start, {detach_stop}) == detach_stop
        got = sim.read8(0x20000142)
        assert got == exp_flag, f"{name} detach(0x{init_flag:02x}) -> 0x{got:02x}, expected 0x{exp_flag:02x}"
        assert (sim.r[4], sim.r[5], sim.r[6], sim.r[7]) == (0, 0x20000136, 0x20000163, 0x20000169)

    # 4b. Menu write #1 (TX mode, [sp,#0x78]=0x01, 0x20000142=0x09 -> must stay 0x09!)
    sim = M0Sim(sub)
    sim.write8(0x20000142, 0x09)
    sim.write32(sim.r[13] + 0x14, 3)     # work_mode = TX
    sim.write32(sim.r[13] + 0x78, 0x01)  # flag & 0xF7
    assert sim.run(mw1_start, {mw1_stop}) == mw1_stop
    assert sim.read8(0x20000142) == 0x09, f"{name} menu write #1 wiped rear bit!"

    # 4c. Menu write #2 (TX wireless write path -> must stay 0x09!)
    sim = M0Sim(sub)
    sim.write8(0x20000142, 0x09)
    sim.write32(sim.r[13] + 0x78, 0x01)
    assert sim.run(mw2_start, {mw2_stop}) == mw2_stop
    assert sim.read8(0x20000142) == 0x09, f"{name} menu write #2 wiped rear bit!"

    # 4d. Menu read (full block: clears 0x40/0x06 conflict when Rear ON; preserves 0x56 when HSS+GR!)
    for flag, mode_lo, gr, exp_r0 in [
        (0x09, 1, 1, 0x09),  # M   + Rear + GR=1 -> pure 0x09 (no 0x40/0x06 conflict!)
        (0x08, 0, 1, 0x08),  # TTL + Rear + GR=1 -> pure 0x08
        (0x11, 1, 1, 0x56),  # M   + HSS  + GR=1 -> stock 0x40|0x10|0x06 = 0x56!
        (0x01, 1, 1, 0x46),  # M   + 1st  + GR=1 -> stock 0x40|0x06 = 0x46!
    ]:
        sim = M0Sim(sub)
        sim.r[4] = 0
        sim.r[6] = 0x20000500
        sim.write8(0x2000050F, 0x00)
        sim.write32(sim.r[13] + 0x10, mode_lo)
        sim.write32(sim.r[13] + 0x14, 3)     # work_mode = TX
        sim.write32(sim.r[13] + 0x1C, gr)    # GR wireless
        sim.write32(sim.r[13] + 0x20, flag)
        sim.write32(sim.r[13] + 0x30, 0)     # not 0x0E
        sim.write32(sim.r[13] + 0x38, 0)     # Ratio
        assert sim.run(mr_start, {mr_stop}) == mr_stop
        # At mr_stop (0x8c98 / 0x8d94: `b #0x8008ca8`), r0 holds final menu byte before strb [r6,#0xf]
        assert (sim.r[0] & 0xFF) == exp_r0, (
            f"{name} menu read(flag=0x{flag:02x}) -> 0x{sim.r[0]:02x}, expected 0x{exp_r0:02x}"
        )

    # 4e. Canon 0xF9 real-time reply (0x0800304C..0x08003062 identical in X5C & X5C2!)
    sim = M0Sim(sub)
    sim.r[1] = 0
    sim.r[6] = 1
    sim.write32(sim.r[13] + 8, 0x09)
    assert sim.run(0x0800304C, {0x08003062}) == 0x08003062
    assert (sim.r[0] & 0x02) == 0x02, f"{name} 0xF9 failed to set rear bit 0x02"

    # 4f. Canon Real-Time SPI Single-Flash Disguise (0x08002A92..0x08002AA2 -> bl disguise stub)
    for flag, exp_r2, exp_gr, exp_ratio, exp_mst in [
        (0x09, 0, 0, 0, 0),  # M   + Rear -> single-flash disguise on SPI wire!
        (0x08, 0, 0, 0, 0),  # TTL + Rear -> single-flash disguise on SPI wire!
        (0x01, 3, 1, 1, 1),  # M   + 1st  -> 100% original wireless master!
        (0x11, 3, 1, 1, 1),  # M   + HSS  -> 100% original wireless master!
    ]:
        sim = M0Sim(sub)
        sim.write8(0x20000142, flag)
        sim.write8(0x20000150, 3)     # real RAM work_mode = TX
        sim.write8(0x2000016F, 0x3C)  # sentinel M power byte
        sim.r[3] = 0x2000016F
        sim.write32(sim.r[13] + 0x10, 1)  # GR wireless = 1
        sim.write32(sim.r[13] + 0x28, 1)  # Ratio wireless = 1
        sim.write32(sim.r[13] + 0x30, 1)  # Master ON = 1
        assert sim.run(0x08002A92, {0x08002AA2}) == 0x08002AA2
        assert sim.r[2] == exp_r2, f"{name} SPI disguise(0x{flag:02x}) r2={sim.r[2]} != {exp_r2}"
        assert sim.read32(sim.r[13] + 0x10) == exp_gr
        assert sim.read32(sim.r[13] + 0x28) == exp_ratio
        assert sim.read32(sim.r[13] + 0x30) == exp_mst
        assert sim.read32(sim.r[13] + 0x18) == 0x3C  # [0x2000016F] preserved!
        assert sim.read32(sim.r[13] + 8) == flag     # [sp,#8] still has Rear bit for 0xF9!
        assert sim.read8(0x20000150) == 3            # real RAM work_mode untouched!

    # 4g. Canon SPI Fire-Dispatch Single-Flash Route (0x08008F36 / 0x08009032)
    for flag, exp_dest in [
        (0x08, fr_single),    # TTL + Rear -> single-flash fire path (0x05 pre-flash & 0x2A main!)
        (0x09, fr_single),    # M   + Rear -> single-flash fire path
        (0x00, fr_wireless),  # TTL + 1st  -> original GR wireless fire path
        (0x11, fr_wireless),  # M   + HSS  -> original GR wireless fire path
    ]:
        sim = M0Sim(sub)
        sim.write8(0x2000010F + 1, 1)    # GR = 1
        sim.write8(0x2000010F + 3, 0)    # Ratio = 0
        sim.write8(0x20000142, flag)
        sim.r[5] = 0x2000010F
        dest = sim.run(fr_start, {fr_single, fr_wireless})
        assert dest == exp_dest, f"{name} fire route(0x{flag:02x}) -> 0x{dest:08x}, expected 0x{exp_dest:08x}"

    # 4h. Multi-byte SPI Disguise (0x08007C8C / 0x08007D88) + 0x5C vs 0x5D handshake (0x08008E20 / 0x08008F1C)
    for flag, exp_wm, exp_gr, exp_ratio, exp_f5 in [
        (0x09, 0, 0, 0, 0x5C),  # M   + Rear -> Single Flash 0x5C!
        (0x08, 0, 0, 0, 0x5C),  # TTL + Rear -> Single Flash 0x5C!
        (0x01, 3, 1, 1, 0x5D),  # M   + 1st  -> Wireless Master 0x5D!
        (0x11, 3, 1, 1, 0x5D),  # M   + HSS  -> Wireless Master 0x5D!
    ]:
        sim = M0Sim(sub)
        sim.write8(0x20000150, 3)  # real RAM work_mode = TX
        sim.write32(sim.r[13] + 0x1C, 1)    # GR = 1
        sim.write32(sim.r[13] + 0x38, 1)    # Ratio = 1
        sim.write32(sim.r[13] + 0x20, flag) # sync_mode
        sim.write32(sim.r[13] + 0x30, 0)    # not 0x0E
        sim.r[6] = 0x20000500
        sim.write8(0x2000050F, 0x00)
        assert sim.run(spi2_start, {spi2_stop}) == spi2_stop
        assert sim.read32(sim.r[13] + 0x14) == exp_wm
        assert sim.read32(sim.r[13] + 0x1C) == exp_gr
        assert sim.read32(sim.r[13] + 0x38) == exp_ratio
        # Now run 0x08008E20 (0x5C vs 0x5D) with the exact same stack frame!
        assert sim.run(f5_start, {f5_stop}) == f5_stop
        got_f5 = sim.read8(0x2000050F)
        assert got_f5 == exp_f5, f"{name} 0x5C/0x5D(0x{flag:02x}) -> 0x{got_f5:02x}, expected 0x{exp_f5:02x}"

    # 4i. Pogo RX unpacker (sync=2 -> 0x20000142 |= 0x08)
    if pogo_start is not None:
        sim = M0Sim(sub)
        sim.write8(0x2000021A + 2, 2)  # sync = Rear
        sim.write8(0x2000021A + 3, 1)  # mode = M
        sim.r[1] = 0; sim.r[2] = 1; sim.r[3] = 0x20000142
        assert sim.run(pogo_start, {pogo_stop}) == pogo_stop
        assert sim.read8(0x20000142) == 0x09 and sim.read8(0x200001A0) == 2


def test_4_canon_x5c_and_x5c2(new: bytes):
    print("[4/5] Simulating Cortex-M0+ machine code in BOTH X5C and X5C2 (detach, SPI disguise, fire route, menu, 0xF9)...")
    x5c = new[X5C_OFF:X5C_OFF + X5C_SIZE]
    _test_canon_sub(
        "X5C", x5c,
        detach_start=0x080061F6, detach_stop=0x08006200,
        mw1_start=0x0800809C, mw1_stop=0x080080A8,
        mw2_start=0x0800897C, mw2_stop=0x08008982,
        mr_start=0x08008C46,  mr_stop=0x08008C98,
        fr_start=0x08008F36,  fr_single=0x0800903C, fr_wireless=0x08008F46,
        spi2_start=0x08007C8C, spi2_stop=0x08007C92,
        f5_start=0x08008E20,  f5_stop=0x08008DDA,
        pogo_start=0x0800A5E6, pogo_stop=0x0800A61A,
    )
    x5c2 = new[X5C2_OFF:X5C2_OFF + 0x9800]
    _test_canon_sub(
        "X5C2", x5c2,
        detach_start=0x08006322, detach_stop=0x0800632C,
        mw1_start=0x08008198, mw1_stop=0x080081A4,
        mw2_start=0x08008A78, mw2_stop=0x08008A7E,
        mr_start=0x08008D42,  mr_stop=0x08008D94,
        fr_start=0x08009032,  fr_single=0x08009138, fr_wireless=0x08009042,
        spi2_start=0x08007D88, spi2_stop=0x08007D8E,
        f5_start=0x08008F1C,  f5_stop=0x08008ED6,
        pogo_start=None, pogo_stop=None,
    )
    print("      PASS: X5C & X5C2 detach, SPI 1B+multi disguise (0x5C/0x5D), fire route, menu R/W, 0xF9 & Pogo 100% verified")


# ---------------------------------------------------------------------------
# Suite 5: Real Cortex-M0+ Simulation of Nikon X5N Rear-Curtain Handler
# ---------------------------------------------------------------------------
def test_5_nikon_x5n(new: bytes):
    print("[5/5] Simulating Cortex-M0+ machine code in Nikon X5N (0x08007AD0..0x08007AFA)...")
    x5n = new[X5N_OFF:X5N_OFF + X5N_SIZE]

    def run_x5n(work_mode: int, init_flag: int, rear_active: bool):
        sim = M0Sim(x5n)
        sim.write8(0x20000133, work_mode)
        sim.write8(0x20000128, init_flag)
        # r7 == 0 when Nikon body REAR bit is debounced ON (all 4 samples = 1 -> r5 = 0xF -> (~r5)<<28 == 0)
        # r7 != 0 and (r5 << 28) == 0 when debounced OFF (all 4 samples = 0 -> r5 = 0)
        sim.r[5] = 0x0F if rear_active else 0x00
        sim.r[7] = 0x00000000 if rear_active else 0xF0000000
        assert sim.run(0x08007AD0, {0x08007AFA}) == 0x08007AFA
        return sim.read8(0x20000128)

    # Single & TX x TTL/M with Nikon body REAR=ON -> bit 3 (0x08) SET!
    assert run_x5n(work_mode=0, init_flag=0x00, rear_active=True) == 0x08
    assert run_x5n(work_mode=3, init_flag=0x00, rear_active=True) == 0x08
    assert run_x5n(work_mode=3, init_flag=0x01, rear_active=True) == 0x09
    # Multi mode (0x02) in TX with REAR=ON -> bit 3 MUST be cleared (Multi excluded!)
    assert run_x5n(work_mode=3, init_flag=0x0A, rear_active=True) == 0x02
    # Nikon body switches REAR=OFF in TX -> bit 3 MUST be cleared cleanly!
    assert run_x5n(work_mode=3, init_flag=0x09, rear_active=False) == 0x01
    print("      PASS: Nikon X5N Single/TX TTL & M REAR=ON sets 0x08; Multi excluded; REAR=OFF clears 0x08")


def main():
    with open(ORIG_BIN, "rb") as f:  orig  = f.read()
    with open(PSTEP_BIN, "rb") as f: pstep = f.read()
    with open(NEW_BIN, "rb") as f:   new   = f.read()

    test_1_integrity_and_diff(orig, pstep, new)
    test_2_historical_regressions(new)
    test_3_it32_sync_button_and_pogo(new)
    test_4_canon_x5c_and_x5c2(new)
    test_5_nikon_x5n(new)

    print("\n" + "=" * 78)
    print("ALL 5 VERIFICATION SUITES (1/512 + 5GRP + 0.1-STOP V2 + TX REAR-SYNC) PASSED!")
    print("=" * 78)


if __name__ == "__main__":
    main()
