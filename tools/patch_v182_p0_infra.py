#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v1.8.2 (P0-1: Low-Level Resource Reclamation & 111-bit EEPROM Pool):
  Builds cleanly on top of `beta/v1.8.1_ui_fix/iT32_V1.18.bin`
  and outputs ONLY to `beta/v1.8.2_p0_infra/iT32_V1.18.bin`.

  Zero UI / behavioral changes vs v1.8.1. Delivers P0-1 infrastructure for P0-2 (Presets) & P2-P4:
    1) Shared Mutually-Exclusive Overlay Button Pool (`SRAM_SHARED_OPT_BTNS @ 0x2001FF24`, 48 B):
       - Redirects v1.6 `SRAM_ZOOM_OPT_BTNS` (3 literal pools: 0x0809EBAC, 0x0809EE2C, 0x0809F3A8)
         and v1.8 `SRAM_MINP_OPT_BTNS` (4 literal pools: 0x080A3A6C, 0x080A47AC, 0x080A4A68, 0x080A4D2C)
         to share `0x2001FF24..0x2001FF53` with v1.7 `SRAM_ALIAS_OPT_BTNS` (100% mutually exclusive).
       - Reclaims 76 B of contiguous, already boot-zeroed static SRAM while keeping the proven boot
         redline `0x0809D11C == 0x2001FF78` UNTOUCHED:
           * `0x2001FEDC .. 0x2001FEEB` (16 B): `SRAM_EXT_EEPROM_BUF[15]` (111-bit persistent pool)
           * `0x2001FEEC .. 0x2001FF07` (28 B): FREE contiguous 4-byte aligned static SRAM
           * `0x2001FC24 .. 0x2001FC3F` (28 B): FREE contiguous 4-byte aligned static SRAM
           * `0x2001FE7C .. 0x2001FE7F` ( 4 B): `SRAM_SYS_FLAGS` (32-bit unified runtime flags)
    2) Generic Table-Driven 111-bit Native EEPROM Extension Pool (`0x080A5260 .. 0x080A53FF`):
       - Chains onto v1.8's `STUB_EEPROM_PACK (0x080A2680)` at `0x0801FEFC` & `0x0802A20E`, and
         onto v1.8's `STUB_EEPROM_UNPACK (0x080A2720)` at `0x08023A18`.
       - Maps 111 verified unused upper bits across 18 fixed-offset stock EEPROM bytes (ZERO overlap
         with v1.8's `eeprom[1]` bit 7 or `eeprom[0x29..0x2D]`), strictly masking destination RAM
         variables on unpack so stock validation sees 100% pure values and downgrading is 100% safe.
       - Enough for P0-2 Preset 1 (91 bits) + 20 spare persistent bits for P2/P3/P4 switches!
    3) All 7 embedded X5 sub-firmwares remain 100% UNCHANGED (0 B diff).
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V18_BIN = os.path.join(ROOT, "releases", "v1.8", "iT32_V1.18.bin")
SRC_V181_BIN = os.path.join(ROOT, "beta", "v1.8.1_ui_fix", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v1.8.2_p0_infra")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V181_BODY_MD5 = "dee34bf829684816c231ba40f2825f13"
V181_FULL_MD5 = "f361755b3e998be173e985db09790fc7"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# Reclaimed & Standardized SRAM Map (boot-cleared up to 0x2001FF78 unchanged)
SRAM_SHARED_OPT_BTNS = 0x2001FF24  # 48 B: lv_obj_t*[12] shared by Zoom/Alias/MinP/future Preset
SRAM_EXT_EEPROM_BUF  = 0x2001FEDC  # 16 B (15 B used = 120 bits capacity, 111 bits persisted)
SRAM_FREE_BLOCK_A    = 0x2001FC24  # 28 B contiguous FREE (0x2001FC24..0x2001FC3F)
SRAM_FREE_BLOCK_B    = 0x2001FEEC  # 28 B contiguous FREE (0x2001FEEC..0x2001FF07)
SRAM_SYS_FLAGS       = 0x2001FE7C  #  4 B unified 32-bit runtime bitfield flags

# Literal pools to redirect -> SRAM_SHARED_OPT_BTNS (0x2001FF24)
ZOOM_OPT_POOLS = [
    (0x0809EBAC, 0x2001FEDC),
    (0x0809EE2C, 0x2001FEDC),
    (0x0809F3A8, 0x2001FEDC),
]
MINP_OPT_POOLS = [
    (0x080A3A6C, 0x2001FC24),
    (0x080A47AC, 0x2001FC24),
    (0x080A4A68, 0x2001FC24),
    (0x080A4D2C, 0x2001FC24),
]

# Existing v1.8 EEPROM hooks
VA_CALL_PACK_1 = 0x0801FEFC     # bl 0x080A2680
VA_CALL_PACK_2 = 0x0802A20E     # bl 0x080A2680
VA_CALL_UNPACK = 0x08023A18     # bl 0x080A2720
VA_V18_EEPROM_PACK = 0x080A2680
VA_V18_EEPROM_UNPACK = 0x080A2720
RAM_EEPROM_SHADOW = 0x200011A8  # stock 80-byte read buffer

# New Flash addresses (inside verified 0xFF free Flash after v1.8.1's 0x080A5200..0x080A523B)
VA_STUB_EXT_PACK   = 0x080A5260
VA_STUB_EXT_UNPACK = 0x080A52E0
VA_EXT_EEPROM_MAP  = 0x080A5380  # 18 entries x 8 B + 8 B terminator = 152 B

# 18 verified fixed-offset EEPROM slots (ZERO overlap with v1.8's eeprom[1] or eeprom[0x29..0x2D])
# Tuple: (ram_addr, ee_ofs, shift, nbits, low_mask)
EXT_EEPROM_MAP = [
    (0x20000B00,      0x02, 5, 3, 0x1F),  # bits 0..2    (3)
    (0x20000AFA + 0,  0x1F, 2, 6, 0x03),  # bits 3..8    (6) grp0 mode
    (0x20000AFA + 1,  0x20, 2, 6, 0x03),  # bits 9..14   (6) grp1 mode
    (0x20000AFA + 2,  0x21, 2, 6, 0x03),  # bits 15..20  (6) grp2 mode
    (0x20000AFA + 3,  0x22, 2, 6, 0x03),  # bits 21..26  (6) grp3 mode
    (0x20000AFA + 4,  0x23, 2, 6, 0x03),  # bits 27..32  (6) grp4 mode
    (0x2000152C+0x0D, 0x2F, 1, 7, 0x01),  # bits 33..39  (7)
    (0x2000152C+0x1C, 0x33, 1, 7, 0x01),  # bits 40..46  (7)
    (0x2000152C+0x1B, 0x34, 1, 7, 0x01),  # bits 47..53  (7)
    (0x2000152C+0x0E, 0x3A, 2, 6, 0x03),  # bits 54..59  (6)
    (0x20000AF1,      0x3C, 1, 7, 0x01),  # bits 60..66  (7) modlamp inter
    (0x20000AE8,      0x3D, 1, 7, 0x01),  # bits 67..73  (7) modlamp on/off
    (0x20000AE9,      0x3E, 4, 4, 0x0F),  # bits 74..77  (4) modlamp bright (0..9)
    (0x2000152C+0x10, 0x40, 1, 7, 0x01),  # bits 78..84  (7) beep
    (0x2000152C+0x11, 0x41, 1, 7, 0x01),  # bits 85..91  (7) modlamp sync
    (0x2000152C+0x14, 0x44, 3, 5, 0x07),  # bits 92..96  (5) menu[0x14] (0..4)
    (0x2000152C+0x19, 0x4B, 1, 7, 0x01),  # bits 97..103 (7) menu[0x19]
    (0x2000152C+0x1A, 0x4F, 1, 7, 0x01),  # bits 104..110(7) menu[0x1A]
]
TOTAL_EXT_BITS = sum(e[3] for e in EXT_EEPROM_MAP)
assert TOTAL_EXT_BITS == 111


def enc_bl(pc: int, target: int) -> bytes:
    delta = target - (pc + 4)
    assert -16777216 <= delta <= 16777214 and (delta & 1) == 0
    s = (delta >> 24) & 1
    i1 = (delta >> 23) & 1
    i2 = (delta >> 22) & 1
    imm10 = (delta >> 12) & 0x3FF
    imm11 = (delta >> 1) & 0x7FF
    j1 = (~i1 ^ s) & 1
    j2 = (~i2 ^ s) & 1
    return struct.pack("<HH", 0xF000 | (s << 10) | imm10, 0xD000 | (j1 << 13) | (j2 << 11) | imm11)


class MiniAsm:
    def __init__(self, base_va: int):
        self.base_va = base_va
        self.code = bytearray()
        self.labels = {}
        self.branches = []   # (off, kind, label)
        self.lits = []       # (off, rt, val)

    def pc(self) -> int:
        return self.base_va + len(self.code)

    def label(self, name: str):
        self.labels[name] = self.pc()

    def e16(self, hw: int):
        self.code.extend(struct.pack("<H", hw))

    def e32(self, hw1: int, hw2: int):
        self.code.extend(struct.pack("<HH", hw1, hw2))

    def bl(self, target_va: int):
        self.code.extend(enc_bl(self.pc(), target_va))

    def ldr_lit(self, rt: int, val: int):
        assert 0 <= rt <= 7
        self.lits.append((len(self.code), rt, val))
        self.e16(0x4800 | (rt << 8))

    def b_cond(self, cond: int, lbl: str):
        self.branches.append((len(self.code), ("cond", cond), lbl))
        self.e16(0xD000 | (cond << 8))

    def b(self, lbl: str):
        self.branches.append((len(self.code), ("b", 0), lbl))
        self.e16(0xE000)

    def finish(self) -> bytes:
        for off, (kind, cond), lbl in self.branches:
            src_pc = self.base_va + off + 4
            dst = self.labels[lbl]
            delta = dst - src_pc
            assert (delta & 1) == 0
            if kind == "cond":
                imm8 = delta >> 1
                assert -128 <= imm8 <= 127, f"b_cond out of range: {lbl} ({delta})"
                struct.pack_into("<H", self.code, off, 0xD000 | (cond << 8) | (imm8 & 0xFF))
            else:
                imm11 = delta >> 1
                assert -1024 <= imm11 <= 1023, f"b out of range: {lbl} ({delta})"
                struct.pack_into("<H", self.code, off, 0xE000 | (imm11 & 0x7FF))
        while len(self.code) & 3:
            self.e16(0xBF00)
        for off, rt, val in self.lits:
            lit_va = self.pc()
            self.code.extend(struct.pack("<I", val))
            pc_aligned = (self.base_va + off + 4) & ~3
            diff = lit_va - pc_aligned
            assert diff >= 0 and (diff & 3) == 0 and (diff >> 2) <= 255
            struct.pack_into("<H", self.code, off, 0x4800 | (rt << 8) | (diff >> 2))
        return bytes(self.code)


def build_ext_pack_stub(base_va: int) -> bytes:
    """
    STUB_EXT_EEPROM_PACK(r0 = eeprom_buf):
      1) Calls v1.8 STUB_EEPROM_PACK(r0) @ 0x080A2680 (which calls stock 0x08014664 + v1.8 pack).
      2) Walks VA_EXT_EEPROM_MAP (8B entries: ram_addr, ee_ofs, shift, nbits, low_mask; end: ee_ofs==0xFF).
         Packs bits 0..110 from SRAM_EXT_EEPROM_BUF into eeprom_buf[ee_ofs] upper bits.
    """
    a = MiniAsm(base_va)
    # push {r4-r7, lr}; mov r4, r0; bl 0x080A2680
    a.e16(0xB5F0)            # push {r4, r5, r6, r7, lr}
    a.e16(0x4604)            # mov r4, r0  (r4 = eeprom_buf)
    a.bl(VA_V18_EEPROM_PACK)
    # push {r8-r10} -> actually we can use r4=eeprom_buf, r5=map_ptr, r6=ext_buf, r7=bit_pos
    # Wait: we need r0..r3 inside inner loop! Let's save r8, r9 too via push.w {r4-r9, lr}!
    # Rebuild cleanly with push.w {r4-r9, lr} (7 regs -> push {r4-r10, lr} = 8 regs = 8B aligned!)
    a = MiniAsm(base_va)
    a.e32(0xE92D, 0x47F0)    # push.w {r4, r5, r6, r7, r8, r9, r10, lr}
    a.e16(0x4604)            # mov r4, r0 (eeprom_buf)
    a.bl(VA_V18_EEPROM_PACK)
    a.ldr_lit(5, VA_EXT_EEPROM_MAP)   # r5 = map_ptr
    a.ldr_lit(6, SRAM_EXT_EEPROM_BUF) # r6 = ext_buf
    a.e16(0x2700)            # movs r7, #0 (bit_pos = 0)

    a.label("entry_loop")
    a.e16(0x7928)            # ldrb r0, [r5, #4] (ee_ofs)
    a.e16(0x28FF)            # cmp r0, #0xFF
    a.b_cond(0, "done")      # beq done
    # r8 = ee_ofs, r9 = shift, r10 = nbits
    a.e16(0x4680)            # mov r8, r0
    a.e16(0x7969)            # ldrb r1, [r5, #5] (shift)
    a.e16(0x4689)            # mov r9, r1
    a.e16(0x79AA)            # ldrb r2, [r5, #6] (nbits)
    a.e16(0x4692)            # mov r10, r2
    a.e16(0x79EB)            # ldrb r3, [r5, #7] (low_mask)
    # r0 = eeprom_buf[ee_ofs] & low_mask
    a.e16(0x5C20)            # ldrb r0, [r4, r0]
    a.e16(0x4018)            # ands r0, r3
    # Inner loop: k = r9 .. r9 + r10 - 1 (or shift in r9, count down r10)
    a.label("bit_loop")
    a.e16(0x08F9)            # lsrs r1, r7, #3  (byte_idx = bit_pos >> 3)
    a.e16(0x5C71)            # ldrb r1, [r6, r1]
    a.e16(0x2207)            # movs r2, #7
    a.e16(0x403A)            # ands r2, r7      (bit_idx = bit_pos & 7)
    a.e16(0x40D1)            # lsrs r1, r2
    a.e16(0x2201)            # movs r2, #1
    a.e16(0x4011)            # ands r1, r2      (bit = 0/1)
    a.e16(0x464A)            # mov r2, r9       (cur_shift)
    a.e16(0x4091)            # lsls r1, r2
    a.e16(0x4308)            # orrs r0, r1
    a.e16(0x3701)            # adds r7, #1      (bit_pos++)
    a.e16(0x3201)            # adds r2, #1      (cur_shift++)
    a.e16(0x4691)            # mov r9, r2
    a.e16(0x4652)            # mov r2, r10
    a.e16(0x3A01)            # subs r2, #1      (rem--)
    a.e16(0x4692)            # mov r10, r2
    a.b_cond(1, "bit_loop")  # bne bit_loop

    # eeprom_buf[ee_ofs] = r0
    a.e16(0x4641)            # mov r1, r8 (ee_ofs)
    a.e16(0x5460)            # strb r0, [r4, r1]
    a.e16(0x3508)            # adds r5, #8
    a.b("entry_loop")

    a.label("done")
    a.e32(0xE8BD, 0x87F0)    # pop.w {r4, r5, r6, r7, r8, r9, r10, pc}
    return a.finish()


def build_ext_unpack_stub(base_va: int) -> bytes:
    """
    STUB_EXT_EEPROM_UNPACK():
      1) Calls v1.8 STUB_EEPROM_UNPACK() @ 0x080A2720 (which calls stock 0x080407BC + v1.8 unpack).
      2) Zeroes SRAM_EXT_EEPROM_BUF[0..15] (4 words).
      3) Walks VA_EXT_EEPROM_MAP:
         - Masks *ram_addr &= low_mask so stock validation sees 100% pure stock values.
         - Extracts nbits starting at `shift` from RAM_EEPROM_SHADOW[ee_ofs] into SRAM_EXT_EEPROM_BUF.
    """
    a = MiniAsm(base_va)
    a.e32(0xE92D, 0x47F0)    # push.w {r4, r5, r6, r7, r8, r9, r10, lr}
    a.bl(VA_V18_EEPROM_UNPACK)
    a.ldr_lit(4, RAM_EEPROM_SHADOW)   # r4 = 0x200011A8
    a.ldr_lit(5, VA_EXT_EEPROM_MAP)   # r5 = map_ptr
    a.ldr_lit(6, SRAM_EXT_EEPROM_BUF) # r6 = ext_buf
    # Zero 16 B at SRAM_EXT_EEPROM_BUF
    a.e16(0x2000)            # movs r0, #0
    a.e16(0x6030)            # str r0, [r6, #0]
    a.e16(0x6070)            # str r0, [r6, #4]
    a.e16(0x60B0)            # str r0, [r6, #8]
    a.e16(0x60F0)            # str r0, [r6, #12]
    a.e16(0x2700)            # movs r7, #0 (bit_pos = 0)

    a.label("entry_loop")
    a.e16(0x7928)            # ldrb r0, [r5, #4] (ee_ofs)
    a.e16(0x28FF)            # cmp r0, #0xFF
    a.b_cond(0, "done")      # beq done
    # Scrub *ram_addr &= low_mask
    a.e16(0x6829)            # ldr r1, [r5, #0]  (ram_addr)
    a.e16(0x79EA)            # ldrb r2, [r5, #7] (low_mask)
    a.e16(0x780B)            # ldrb r3, [r1, #0] (*ram_addr)
    a.e16(0x4013)            # ands r3, r2
    a.e16(0x700B)            # strb r3, [r1, #0]
    # r8 = raw = shadow[ee_ofs], r9 = shift, r10 = nbits
    a.e16(0x5C20)            # ldrb r0, [r4, r0]
    a.e16(0x4680)            # mov r8, r0
    a.e16(0x7969)            # ldrb r1, [r5, #5] (shift)
    a.e16(0x4689)            # mov r9, r1
    a.e16(0x79AA)            # ldrb r2, [r5, #6] (nbits)
    a.e16(0x4692)            # mov r10, r2

    a.label("bit_loop")
    a.e16(0x4640)            # mov r0, r8 (raw)
    a.e16(0x4649)            # mov r1, r9 (cur_shift)
    a.e16(0x40C8)            # lsrs r0, r1
    a.e16(0x2201)            # movs r2, #1
    a.e16(0x4010)            # ands r0, r2 (bit = 0/1)
    a.b_cond(0, "skip_set")  # beq skip_set
    # ext_buf[bit_pos >> 3] |= (1 << (bit_pos & 7))
    a.e16(0x08FA)            # lsrs r2, r7, #3
    a.e16(0x5CB3)            # ldrb r3, [r6, r2]
    a.e16(0x2007)            # movs r0, #7
    a.e16(0x4038)            # ands r0, r7
    a.e16(0x2101)            # movs r1, #1
    a.e16(0x4081)            # lsls r1, r0
    a.e16(0x430B)            # orrs r3, r1
    a.e16(0x54B3)            # strb r3, [r6, r2]

    a.label("skip_set")
    a.e16(0x3701)            # adds r7, #1
    a.e16(0x4649)            # mov r1, r9
    a.e16(0x3101)            # adds r1, #1
    a.e16(0x4689)            # mov r9, r1
    a.e16(0x4652)            # mov r2, r10
    a.e16(0x3A01)            # subs r2, #1
    a.e16(0x4692)            # mov r10, r2
    a.b_cond(1, "bit_loop")  # bne bit_loop

    a.e16(0x3508)            # adds r5, #8
    a.b("entry_loop")

    a.label("done")
    a.e32(0xE8BD, 0x87F0)    # pop.w {r4, r5, r6, r7, r8, r9, r10, pc}
    return a.finish()


def build_ext_map_table() -> bytes:
    tbl = bytearray()
    for ram_addr, ee_ofs, shift, nbits, low_mask in EXT_EEPROM_MAP:
        assert (low_mask & (((1 << nbits) - 1) << shift)) == 0, f"Overlap at ee_ofs=0x{ee_ofs:02X}"
        assert shift + nbits <= 8
        tbl.extend(struct.pack("<IBBBB", ram_addr, ee_ofs, shift, nbits, low_mask))
    tbl.extend(struct.pack("<IBBBB", 0, 0xFF, 0, 0, 0))
    return bytes(tbl)


def main():
    with open(SRC_ORIG_BIN, "rb") as f:
        orig = f.read()
    assert len(orig) == TOTAL_SIZE and hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5

    with open(SRC_V181_BIN, "rb") as f:
        v181 = f.read()
    assert len(v181) == TOTAL_SIZE
    assert hashlib.md5(v181[:BODY_SIZE]).hexdigest() == V181_BODY_MD5
    assert hashlib.md5(v181).hexdigest() == V181_FULL_MD5

    out = bytearray(v181)

    # 1) Redirect 7 overlay option-button literal pools -> SRAM_SHARED_OPT_BTNS (0x2001FF24)
    for va, expected in ZOOM_OPT_POOLS + MINP_OPT_POOLS:
        off = va - FLASH_BASE
        got = struct.unpack_from("<I", out, off)[0]
        assert got == expected, f"Pool 0x{va:08X} expected 0x{expected:08X}, got 0x{got:08X}"
        struct.pack_into("<I", out, off, SRAM_SHARED_OPT_BTNS)

    # 2) Build & place STUB_EXT_EEPROM_PACK, STUB_EXT_EEPROM_UNPACK, and EXT_EEPROM_MAP
    pack_stub = build_ext_pack_stub(VA_STUB_EXT_PACK)
    unpack_stub = build_ext_unpack_stub(VA_STUB_EXT_UNPACK)
    map_tbl = build_ext_map_table()

    assert VA_STUB_EXT_PACK + len(pack_stub) <= VA_STUB_EXT_UNPACK, "pack_stub overlaps unpack_stub"
    assert VA_STUB_EXT_UNPACK + len(unpack_stub) <= VA_EXT_EEPROM_MAP, "unpack_stub overlaps map_tbl"

    for va, blob, name in [
        (VA_STUB_EXT_PACK, pack_stub, "STUB_EXT_EEPROM_PACK"),
        (VA_STUB_EXT_UNPACK, unpack_stub, "STUB_EXT_EEPROM_UNPACK"),
        (VA_EXT_EEPROM_MAP, map_tbl, "VA_EXT_EEPROM_MAP"),
    ]:
        off = va - FLASH_BASE
        assert all(b == 0xFF for b in out[off:off + len(blob)]), f"{name} flash region not 0xFF!"
        out[off:off + len(blob)] = blob

    # 3) Hook EEPROM pack/unpack calls
    for va, exp_tgt, new_tgt in [
        (VA_CALL_PACK_1, VA_V18_EEPROM_PACK, VA_STUB_EXT_PACK),
        (VA_CALL_PACK_2, VA_V18_EEPROM_PACK, VA_STUB_EXT_PACK),
        (VA_CALL_UNPACK, VA_V18_EEPROM_UNPACK, VA_STUB_EXT_UNPACK),
    ]:
        off = va - FLASH_BASE
        assert bytes(out[off:off + 4]) == enc_bl(va, exp_tgt), f"Unexpected BL at 0x{va:08X}"
        out[off:off + 4] = enc_bl(va, new_tgt)

    # 4) Recompute Body MD5
    body_md5 = hashlib.md5(out[:BODY_SIZE]).digest()
    out[BODY_SIZE:BODY_SIZE + 16] = body_md5
    full_md5 = hashlib.md5(out).hexdigest()

    # Capstone sanity check
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    for name, va, blob, n_lits in [
        ("STUB_EXT_EEPROM_PACK", VA_STUB_EXT_PACK, pack_stub, 2),
        ("STUB_EXT_EEPROM_UNPACK", VA_STUB_EXT_UNPACK, unpack_stub, 3),
    ]:
        print(f"[{name}] 0x{va:08X} ({len(blob)} B):")
        for ins in md.disasm(blob[:-n_lits * 4], va):
            print(f"  0x{ins.address:08X}: {ins.mnemonic:8s} {ins.op_str}")

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(out)

    diff_vs_v181 = sum(1 for a, b in zip(v181[:BODY_SIZE], out[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], out[:BODY_SIZE]) if a != b)
    x5_diff = sum(1 for a, b in zip(v181[0x0A0000:BODY_SIZE], out[0x0A0000:BODY_SIZE]) if a != b)
    assert x5_diff == 0
    flash_end = VA_EXT_EEPROM_MAP + len(map_tbl)
    flash_free = 0x080AC000 - flash_end

    report = (
        f"Godox iT32 V1.18 Beta v1.8.2 — P0-1 Resource Reclamation & 111-bit EEPROM Pool\n"
        f"==============================================================================\n"
        f"Base:     beta/v1.8.1_ui_fix/iT32_V1.18.bin (Body MD5: {V181_BODY_MD5})\n"
        f"Output:   beta/v1.8.2_p0_infra/iT32_V1.18.bin\n"
        f"Body MD5: {body_md5.hex()}\n"
        f"Full MD5: {full_md5}\n"
        f"Delta vs v1.8.1: +{diff_vs_v181} B (7 pool redirects + Pack {len(pack_stub)}B + Unpack {len(unpack_stub)}B + Map {len(map_tbl)}B)\n"
        f"Delta vs orig:   {diff_vs_orig} B\n"
        f"X5 sub-fw diff:  {x5_diff} B\n"
        f"\n"
        f"--- Reclaimed Static SRAM Map (Boot Clear Ceiling UNCHANGED at 0x2001FF78) ---\n"
        f"  0x2001FF24..0x2001FF53 (48 B): SRAM_SHARED_OPT_BTNS[12] (Zoom + Alias + MinP + future Preset)\n"
        f"  0x2001FEDC..0x2001FEEB (16 B): SRAM_EXT_EEPROM_BUF[15]  (111-bit generic persistent pool)\n"
        f"  0x2001FE7C..0x2001FE7F ( 4 B): SRAM_SYS_FLAGS           (32-bit unified runtime bitfield)\n"
        f"  0x2001FC24..0x2001FC3F (28 B): FREE contiguous 4B-aligned static SRAM\n"
        f"  0x2001FEEC..0x2001FF07 (28 B): FREE contiguous 4B-aligned static SRAM\n"
        f"  => Total reclaimed: 76 B (56 B still completely free contiguous!)\n"
        f"\n"
        f"--- 111-bit Native 80B EEPROM Extension Pool (ZERO overlap with v1.8) ---\n"
        f"  18 fixed-offset stock slots -> 111 bits (13.875 B) persisted via native 25-slot wear leveling\n"
        f"  Bits   0..90  (91 bits): Reserved for P0-2 Preset 1 (5 groups x 18b + 1b valid)\n"
        f"  Bits  91..110 (20 bits): Reserved for P2 (Group-Shot) / P3 (Single-Pin) / P4 (Night Mode)\n"
        f"\n"
        f"--- Free Flash Remaining ---\n"
        f"  Last used VA: 0x{flash_end - 1:08X} -> Free: {flash_free} B ({flash_free/1024:.2f} KB)\n"
    )
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write(report)
    print("\n" + report)


if __name__ == "__main__":
    main()
