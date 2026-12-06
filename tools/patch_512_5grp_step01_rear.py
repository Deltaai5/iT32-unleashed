#!/usr/bin/env python3
"""
Godox iT32 V1.18 Combined Patcher — Rear-Curtain Sync in TX Mode (Phase 2 / V2: Canon Single-Flash Disguise):
  1) 1/512 M-power unlock (0x5A)
  2) 5-Group unlock (Option A: Canon A-E + X5C RF 3 loops; Non-Canon M-D)
  3) 0.1-Stop Fine Step Toggle V2 (3 consecutive wheel-UP batches at 1/1, accel-safe + latch)
  4) TX-Mode Rear-Curtain Sync Unlock (Phase 2 / V2):
     - iT32 Main FW:
         * 0x08015C48..0x08015C4D (6B): Canon sync button only caps RX (4) to 0..1;
           TX (3) cycles 0 (1st) -> 1 (HSS) -> 2 (2nd/Rear) -> 0.
         * 0x08029960 (bl 0x0809D300) + 28B stub at 0x0809D300:
           In attached Canon TX Pogo 0xB7 arming handler, when Rear Curtain (0x20000AF9 & 0x08)
           is active, upgrade fire_cmd [0x20000B4A] from 0x0A to 0x2A so 0x08013AA2 skips the
           1st-curtain PB15 gate and immediately fires 0xD5 0x19 at the 2nd curtain!
     - Embedded X5C (Canon standard, 0x0B8000, 36KB) & X5C2 (Canon rev2, 0x0D3000, 38KB MCU1; MCU2 untouched):
         * Menu write #1 & #2 (nop): stop Canon camera menu writes from wiping bit 3 (0x08).
         * Menu read (nop + 8B single-flash menu consistency): report pure 0x08|mode (no 0x40/0x06 wireless
           conflict) when Rear Curtain is active; 100% original wireless menu when Rear Curtain is OFF.
         * Detach sync-preserve hook + 12B Thumb-1 stub (X5C 0x0800AB50 / X5C2 0x0800B040):
           preserve 0x08 on detach if Rear Curtain is active, else stock 0x10 HSS.
         * Canon Real-Time SPI Single-Flash Disguise hook (0x08002A9C) + 20B Thumb-1 stub
           (X5C 0x0800AB60 / X5C2 0x0800B050):
           when Rear Curtain (0x20000142 & 0x08) is ON, mask r2 (work_mode), [sp,#0x10] (GR),
           [sp,#0x28] (Ratio), [sp,#0x30] (Master ON/OFF) to 0 ONLY on Canon SPI wire responses
           (0xEA/0xDA/0xF8/0xD6/0xD7/0xE7/0xEC/0xB3), while preserving 0xF9 Rear Curtain (0x02)
           and real RAM work_mode == 3 so Canon EOS R6 Mark III legally triggers 0xB4 0x2D + 2nd-curtain X-sync!
           When Rear Curtain is OFF (1st/HSS), does nothing -> 100% original Wireless Master protocol.
         * Canon SPI Fire-Dispatch Single-Flash Path hook (X5C 0x08008F38 / X5C2 0x08009034) + 18B stub
           (X5C 0x0800AB78 / X5C2 0x0800B068):
           when Rear Curtain is ON, route fire dispatch to 0x0800903C (X5C2: 0x08009138) so single-flash
           TTL pre-flash (0x05) and single-exposure TTL/M/Multi main flash (0x2A) work identically in TX mode.
     - Embedded X5N (Nikon hotshoe, file 0x0A0000, 32KB):
         * 0x08007AEA (bne -> nop, 2B): allow Nikon body REAR command to set bit 3 (0x08) in TX mode.
     - Embedded X5S (Sony), X5F (Fuji), X5O (OM), X5L (Leica), X5C2-MCU2:
         * 100% UNTOUCHED (read-only stock).
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
REF_STEP01_BIN = os.path.join(ROOT, "patched_512_5grp_step01", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "patched_512_5grp_step01_rear")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
REF_STEP01_BODY_MD5 = "4dbfdb740a4e8e994c753e9c2f386216"

FLASH_BASE = 0x0800C000
X5_FLASH_BASE = 0x08002000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# Embedded X5 sub-firmware layout (file offsets & sizes)
X5N_OFF,  X5N_SIZE  = 0x0A0000, 0x8000   # Nikon (32 KB)
X5O_OFF,  X5O_SIZE  = 0x0A8000, 0x8000   # OM/Olympus (32 KB)
X5F_OFF,  X5F_SIZE  = 0x0B0000, 0x8000   # Fuji (32 KB)
X5C_OFF,  X5C_SIZE  = 0x0B8000, 0x9000   # Canon standard (36 KB)
X5S_OFF,  X5S_SIZE  = 0x0C1000, 0xA000   # Sony (40 KB)
X5L_OFF,  X5L_SIZE  = 0x0CB000, 0x8000   # Leica (32 KB)
X5C2_OFF, X5C2_SIZE = 0x0D3000, 0xE000   # Canon rev2/multi-func (38 KB MCU1 + 18 KB MCU2)

IT32_REAR_2A_STUB_VA   = 0x0809D300      # Inside iT32 free 0xFF Flash 0x0809D288..0x080ABFFF
X5C_DETACH_STUB_VA     = 0x0800AB50      # Inside X5C free 0xFF tail 0x0800AB4C..0x0800AFFF
X5C_SPI_DISGUISE_VA    = 0x0800AB60      # 20B (0x0800AB60..0x0800AB73) 1-byte SPI table 0x08002A9C
X5C_FIRE_ROUTE_VA      = 0x0800AB78      # 18B (0x0800AB78..0x0800AB89) fire dispatch 0x08008F38
X5C_SPI2_DISGUISE_VA   = 0x0800AB8C      # 20B (0x0800AB8C..0x0800AB9F) multi-byte SPI table 0x08007C8E
X5C2_DETACH_STUB_VA    = 0x0800B040      # Inside X5C2 MCU1 free 0xFF tail 0x0800B030..0x0800B7FF
X5C2_SPI_DISGUISE_VA   = 0x0800B050      # 20B (0x0800B050..0x0800B063)
X5C2_FIRE_ROUTE_VA     = 0x0800B068      # 18B (0x0800B068..0x0800B079)
X5C2_SPI2_DISGUISE_VA  = 0x0800B07C      # 20B (0x0800B07C..0x0800B08F)

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def enc_t32_bl(from_addr: int, to_addr: int) -> bytes:
    """Encode ARMv6-M / ARMv7-M 32-bit BL (valid on both Cortex-M0+ and Cortex-M4)."""
    rel = to_addr - (from_addr + 4)
    assert -16777216 <= rel <= 16777214 and (rel & 1) == 0, f"BL out of range: {rel}"
    s = (rel >> 24) & 1
    i1 = (rel >> 23) & 1
    i2 = (rel >> 22) & 1
    j1 = (~(i1 ^ s)) & 1
    j2 = (~(i2 ^ s)) & 1
    imm10 = (rel >> 12) & 0x3FF
    imm11 = (rel >> 1) & 0x7FF
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0xD000 | (j1 << 13) | (1 << 12) | (j2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def dis_str(data: bytes, addr: int) -> str:
    insns = list(md.disasm(data, addr))
    decoded_len = sum(i.size for i in insns)
    assert decoded_len == len(data), (
        f"Capstone failed to decode all bytes at 0x{addr:08x}: "
        f"decoded {decoded_len}/{len(data)} bytes ({data.hex()})"
    )
    return "; ".join(f"{i.mnemonic} {i.op_str}".strip() for i in insns)


class Patcher:
    def __init__(self, buf: bytearray):
        self.buf = buf
        self.records = []
        self.claimed = []

    def _claim(self, off: int, length: int, desc: str):
        end = off + length
        for s, e, prev_desc in self.claimed:
            if not (end <= s or off >= e):
                raise RuntimeError(
                    f"OVERLAP at file 0x{off:06x}..0x{end:06x} ({desc}) "
                    f"with 0x{s:06x}..0x{e:06x} ({prev_desc})"
                )
        self.claimed.append((off, end, desc))

    def patch_main_code(self, va: int, old_hex: str, new_bytes: bytes, desc: str, expect_asm: str = None):
        off = va - FLASH_BASE
        self._patch_at(off, va, old_hex, new_bytes, desc, expect_asm)

    def patch_sub_code(self, sub_name: str, sub_off: int, va: int, old_hex: str, new_bytes: bytes,
                       desc: str, expect_asm: str = None):
        off = sub_off + (va - X5_FLASH_BASE)
        self._patch_at(off, va, old_hex, new_bytes, f"[{sub_name}] {desc}", expect_asm)

    def write_main_free_flash(self, va: int, code_bytes: bytes, pool_bytes: bytes,
                              desc: str, expect_asm: str = None):
        off = va - FLASH_BASE
        total = code_bytes + pool_bytes
        actual = bytes(self.buf[off:off + len(total)])
        assert actual == b"\xFF" * len(total), (
            f"Free Flash in iT32 at VA 0x{va:08x} (file 0x{off:06x}) is not 0xFF! "
            f"got {actual[:16].hex()}"
        )
        self._claim(off, len(total), desc)
        new_asm = dis_str(code_bytes, va)
        if expect_asm is not None:
            assert expect_asm in new_asm, (
                f"Disasm mismatch in iT32 at 0x{va:08x}: expected '{expect_asm}' in '{new_asm}'"
            )
        self.buf[off:off + len(total)] = total
        self.records.append((va, off, actual, total, "(0xFF erased)", new_asm, desc))

    def write_sub_free_flash(self, sub_name: str, sub_off: int, va: int, code_bytes: bytes,
                             desc: str, expect_asm: str = None):
        off = sub_off + (va - X5_FLASH_BASE)
        actual = bytes(self.buf[off:off + len(code_bytes)])
        assert actual == b"\xFF" * len(code_bytes), (
            f"Free Flash in {sub_name} at VA 0x{va:08x} (file 0x{off:06x}) is not 0xFF! "
            f"got {actual[:16].hex()}"
        )
        self._claim(off, len(code_bytes), f"[{sub_name}] {desc}")
        new_asm = dis_str(code_bytes, va)
        if expect_asm is not None:
            assert expect_asm in new_asm, (
                f"Disasm mismatch in {sub_name} at 0x{va:08x}: expected '{expect_asm}' in '{new_asm}'"
            )
        self.buf[off:off + len(code_bytes)] = code_bytes
        self.records.append((va, off, actual, code_bytes, "(0xFF erased)", new_asm, f"[{sub_name}] {desc}"))

    def _patch_at(self, off: int, va: int, old_hex: str, new_bytes: bytes, desc: str, expect_asm: str = None):
        old_bytes = bytes.fromhex(old_hex)
        assert len(old_bytes) == len(new_bytes), f"Length mismatch at VA 0x{va:08x} ({desc})"
        actual = bytes(self.buf[off:off + len(old_bytes)])
        assert actual == old_bytes, (
            f"Original mismatch at VA 0x{va:08x} (file 0x{off:06x}, {desc}): "
            f"expected {old_bytes.hex()}, got {actual.hex()}"
        )
        self._claim(off, len(new_bytes), desc)
        old_asm = dis_str(old_bytes, va)
        new_asm = dis_str(new_bytes, va)
        if expect_asm is not None:
            assert expect_asm in new_asm, (
                f"Disasm mismatch at VA 0x{va:08x} ({desc}): expected '{expect_asm}' in '{new_asm}'"
            )
        self.buf[off:off + len(new_bytes)] = new_bytes
        self.records.append((va, off, old_bytes, new_bytes, old_asm, new_asm, desc))


def apply_step01_base(p: Patcher):
    """Reproduce verified patched_512_5grp_step01/iT32_V1.18.bin bit-for-bit."""
    assert os.path.exists(REF_STEP01_BIN), f"Missing verified base {REF_STEP01_BIN}"
    with open(REF_STEP01_BIN, "rb") as f:
        ref = f.read()
    assert len(ref) == TOTAL_SIZE
    assert hashlib.md5(ref[:BODY_SIZE]).hexdigest() == REF_STEP01_BODY_MD5, (
        "Reference patched_512_5grp_step01/iT32_V1.18.bin MD5 changed!"
    )

    orig = bytes(p.buf)
    i = 0
    hunks = []
    while i < BODY_SIZE:
        if orig[i] != ref[i]:
            s = i
            while i < BODY_SIZE and orig[i] != ref[i]:
                i += 1
            hunks.append((s, i))
        else:
            i += 1

    total_bytes = 0
    for s, e in hunks:
        new_chunk = ref[s:e]
        old_chunk = orig[s:e]
        p._claim(s, e - s, f"[BASE 512+5GRP+STEP01] hunk f:0x{s:06x}..0x{e:06x}")
        p.buf[s:e] = new_chunk
        total_bytes += (e - s)
        p.records.append((
            FLASH_BASE + s, s, old_chunk, new_chunk,
            "(stock)", "(verified 512+5GRP+STEP01)",
            f"[BASE 512+5GRP+STEP01] verified hunk ({e - s}B)"
        ))

    assert total_bytes == 975, f"Expected 975 diff bytes from patched_512_5grp_step01, got {total_bytes}"
    print(f"[OK] Part 1 (512 + 5-Group + 0.1-Stop V2 base): applied {len(hunks)} hunks ({total_bytes} bytes)")


def build_detach_preserve_stub(reg_val: int) -> bytes:
    """
    Build 12-byte pure ARMv6-M (Cortex-M0+ Thumb-1) stub to preserve rear-curtain sync (bit 3 = 0x08)
    when X5C / X5C2 detaches from iT32:
      Inputs:  r<reg_val> = *(uint8_t *)0x20000142, r2 = 0x10 (stock HSS bit)
      Scratch: r3 (verified dead across both X5C 0x080061f8 and X5C2 0x08006324)
      Logic:
        lsls r3, r<reg_val>, #0x1c    ; bit 3 -> N flag
        bpl  +2                       ; if bit 3 == 0: keep r2 = 0x10 (stock HSS on detach)
        movs r2, #8                   ; if bit 3 == 1: set  r2 = 0x08 (preserve Rear Curtain!)
        lsls r<reg_val>, r<reg_val>, #0x1f  ; original: keep bit 0 (TTL=0 / M=1)
        lsrs r<reg_val>, r<reg_val>, #0x1f  ; original
        bx   lr                       ; return to `orrs r<reg_val>, r2; strb r<reg_val>, [ptr]`
    """
    assert reg_val in (0, 1)
    hw0 = (0x1C << 6) | (reg_val << 3) | 3          # lsls r3, r<reg_val>, #0x1c
    hw1 = 0xD500                                    # bpl +0 (skips next 16-bit insn: PC+4+0 = +4 from hw1)
    # Note: in Thumb, bpl imm8 target = (addr_of_bpl + 4) + 2*imm8.
    # addr_of_bpl = base+2 -> base+2+4 = base+6 = addr of lsls r<reg_val>, #0x1f! So imm8 = 0!
    hw2 = 0x2208                                    # movs r2, #8
    hw3 = (0x1F << 6) | (reg_val << 3) | reg_val    # lsls r<reg_val>, r<reg_val>, #0x1f
    hw4 = 0x0800 | (0x1F << 6) | (reg_val << 3) | reg_val  # lsrs r<reg_val>, r<reg_val>, #0x1f
    hw5 = 0x4770                                    # bx lr
    return struct.pack("<HHHHHH", hw0, hw1, hw2, hw3, hw4, hw5)


def build_it32_rear_2a_stub() -> tuple[bytes, bytes]:
    """
    20B Thumb-2 code + 8B literal pool at 0x0809D300 (called from 0x08029960):
      If [0x20000AF9] & 0x08 (Rear Curtain active): return r2 = 0x27 so 0x08029964
      writes 0x2A to [0x20000B4A] (allowing 0x08013AA2 to skip 1st-curtain PB15 gate).
      Otherwise: return original *(uint8_t *)0x20000B59.
    """
    code = struct.pack(
        "<HHHHHHHHHH",
        0x4A04,          # +0x00: ldr r2, [pc, #0x10] -> [0x0809D314] = 0x20000AF9
        0x7812,          # +0x02: ldrb r2, [r2]
        0xF012, 0x0F08,  # +0x04: tst.w r2, #8
        0xBF1C,          # +0x08: itt ne
        0x2227,          # +0x0A: movne r2, #0x27
        0x4770,          # +0x0C: bxne lr
        0x4A02,          # +0x0E: ldr r2, [pc, #8]    -> [0x0809D318] = 0x20000B59
        0x7812,          # +0x10: ldrb r2, [r2]
        0x4770,          # +0x12: bx lr
    )
    pool = struct.pack("<II", 0x20000AF9, 0x20000B59)
    return code, pool


def build_spi_disguise_stub() -> bytes:
    """
    20B pure ARMv6-M (Cortex-M0+ Thumb-1) stub hooked at X5C/X5C2 0x08002A9C:
      Original 0x08002A9C..0x08002A9F: ldrb r3, [r3]; ldrb r2, [r0]
      Entry: r0 = 0x20000150 (work_mode), r3 = 0x2000016F, [sp,#8] = [0x20000142] (sync flags)
      When Rear Curtain (bit 3 = 0x08) is ON:
        mask r2 = 0 (Single Speedlite), [sp,#0x10] = 0 (GR), [sp,#0x28] = 0 (Ratio),
        [sp,#0x30] = 0 (Master ON/OFF) ONLY on Canon SPI wire responses!
      When Rear Curtain is OFF:
        leave r2 and stack variables 100% untouched (full Wireless Master protocol).
      Note: r0 is dead after 0x08002A9E (overwritten at 0x08002AAA: movs r0, #1).
    """
    return struct.pack(
        "<HHHHHHHHHH",
        0x781B,  # +0x00: ldrb r3, [r3]
        0x7802,  # +0x02: ldrb r2, [r0]
        0x9802,  # +0x04: ldr  r0, [sp, #8]
        0x0700,  # +0x06: lsls r0, r0, #0x1c   (bit 3 -> N)
        0xD503,  # +0x08: bpl  +6 -> +0x12 (bx lr)
        0x2200,  # +0x0A: movs r2, #0
        0x9204,  # +0x0C: str  r2, [sp, #0x10] (GR wireless = 0)
        0x920A,  # +0x0E: str  r2, [sp, #0x28] (Ratio wireless = 0)
        0x920C,  # +0x10: str  r2, [sp, #0x30] (Master ON/OFF = 0)
        0x4770,  # +0x12: bx   lr
    )


def build_fire_route_stub() -> bytes:
    """
    18B pure ARMv6-M (Cortex-M0+ Thumb-1) stub hooked at X5C 0x08008F38 / X5C2 0x08009034:
      Original: ldrb r2, [r0, #3]; ldrb r1, [r0, #1]  (r0 = 0x2000010F)
      Since 0x2000010F + 0x33 == 0x20000142 (sync_mode) in BOTH X5C and X5C2:
      When Rear Curtain (bit 3 = 0x08) is ON:
        return r1 = 0, r2 = 0 so `orrs r2, r1; beq single_fire_path` takes the
        single-flash SPI fire path (handles single-flash TTL pre-flash 0x05 AND
        single-exposure TTL/M/Multi main flash 0x2A, firing 2.4G RF in work_mode==3).
      When Rear Curtain is OFF:
        preserve original r1, r2 (100% original GR/Ratio wireless fire path).
      Note: r0 is overwritten immediately at +0x08 (`ldr r0, =0x20000142`).
    """
    return struct.pack(
        "<HHHHHHHHH",
        0x78C2,  # +0x00: ldrb r2, [r0, #3]
        0x7841,  # +0x02: ldrb r1, [r0, #1]
        0x3033,  # +0x04: adds r0, #0x33       (r0 = 0x20000142)
        0x7800,  # +0x06: ldrb r0, [r0]
        0x0700,  # +0x08: lsls r0, r0, #0x1c   (bit 3 -> N)
        0xD501,  # +0x0A: bpl  +2 -> +0x10 (bx lr)
        0x2100,  # +0x0C: movs r1, #0
        0x2200,  # +0x0E: movs r2, #0
        0x4770,  # +0x10: bx   lr
    )


def build_spi2_disguise_stub() -> bytes:
    """
    20B pure ARMv6-M (Cortex-M0+ Thumb-1) stub hooked at X5C 0x08007C8E / X5C2 0x08007D8A:
      Original: ldrb r3, [r3]; str r3, [sp, #0x14]   (loads work_mode into [sp, #0x14])
      When Rear Curtain ([sp, #0x20] & 0x08) is ON:
        mask [sp, #0x14] (work_mode), [sp, #0x1c] (GR), [sp, #0x38] (Ratio) to 0 in the
        multi-byte Canon SPI handler (0x08007BC4) so 0x08008E20 returns 0x5C (Single Flash)
        instead of 0x5D (Wireless Master), eliminating the 0xEA=0x00 vs 0x5D conflict on R63!
      When Rear Curtain is OFF:
        preserve original work_mode, GR, Ratio (100% original A~E Wireless Master).
      Note: r3 is overwritten immediately at +0x04 (`ldr r3, =0x20000182`).
    """
    return struct.pack(
        "<HHHHHHHHHH",
        0x781B,  # +0x00: ldrb r3, [r3]
        0x9305,  # +0x02: str  r3, [sp, #0x14]
        0x9B08,  # +0x04: ldr  r3, [sp, #0x20]  (sync_mode)
        0x071B,  # +0x06: lsls r3, r3, #0x1c    (bit 3 -> N)
        0xD503,  # +0x08: bpl  +6 -> +0x12 (bx lr)
        0x2300,  # +0x0A: movs r3, #0
        0x9305,  # +0x0C: str  r3, [sp, #0x14]  (work_mode = 0)
        0x9307,  # +0x0E: str  r3, [sp, #0x1c]  (GR = 0)
        0x930E,  # +0x10: str  r3, [sp, #0x38]  (Ratio = 0)
        0x4770,  # +0x12: bx   lr
    )


def apply_rear_curtain_patches(p: Patcher):
    # ------------------------------------------------------------------
    # 1. iT32 Main FW: Sync button callback + Attached TX 0x2A upgrade
    # ------------------------------------------------------------------
    p.patch_main_code(
        0x08015C48,
        "032918bf0429",
        bytes.fromhex("042900bf00bf"),
        "[REAR iT32] Allow Canon TX (sys_mode==3) to cycle 1st->HSS->Rear; keep RX (4) capped at 1",
        expect_asm="cmp r1, #4; nop; nop",
    )
    it32_code, it32_pool = build_it32_rear_2a_stub()
    p.write_main_free_flash(
        IT32_REAR_2A_STUB_VA, it32_code, it32_pool,
        "[REAR iT32] Attached TX Pogo 0xB7 -> 0x2A rear-curtain fire_cmd stub (28B)",
        expect_asm="tst.w r2, #8; itt ne; movne r2, #0x27; bxne lr",
    )
    p.patch_main_code(
        0x08029960,
        "664a1278",
        enc_t32_bl(0x08029960, IT32_REAR_2A_STUB_VA),
        f"[REAR iT32] Hook attached Canon Pogo 0xB7 arming -> bl 0x{IT32_REAR_2A_STUB_VA:08x}",
        expect_asm=f"bl #0x{IT32_REAR_2A_STUB_VA:x}",
    )

    spi_disguise_stub = build_spi_disguise_stub()
    spi2_disguise_stub = build_spi2_disguise_stub()
    fire_route_stub = build_fire_route_stub()

    # ------------------------------------------------------------------
    # 2. Embedded X5C (Canon standard, file 0x0B8000, 36KB)
    # ------------------------------------------------------------------
    p.patch_sub_code(
        "X5C", X5C_OFF, 0x080080A6,
        "0370", bytes.fromhex("00bf"),
        "Menu write #1: preserve rear-curtain bit 3 in 0x20000142 during TX menu sync",
        expect_asm="nop",
    )
    p.patch_sub_code(
        "X5C", X5C_OFF, 0x08008980,
        "0370", bytes.fromhex("00bf"),
        "Menu write #2: preserve rear-curtain bit 3 in 0x20000142 during wireless menu write",
        expect_asm="nop",
    )
    p.patch_sub_code(
        "X5C", X5C_OFF, 0x08008C70,
        "06d1", bytes.fromhex("00bf"),
        "Menu read: allow reporting rear-curtain bit (0x08) in TX mode",
        expect_asm="nop",
    )
    p.patch_sub_code(
        "X5C", X5C_OFF, 0x08008C78,
        "f07b08210843f073", bytes.fromhex("0820f07309e000bf"),
        "Menu read: when Rear ON, report pure 0x08|mode (clear 0x40 wireless / 0x06 GR conflict)",
        expect_asm="movs r0, #8; strb r0, [r6, #0xf]; b #0x8008c92; nop",
    )
    x5c_stub = build_detach_preserve_stub(reg_val=1)
    p.write_sub_free_flash(
        "X5C", X5C_OFF, X5C_DETACH_STUB_VA, x5c_stub,
        "Detach sync-preserve stub (12B): preserve 0x08 if Rear active, else stock 0x10 HSS",
        expect_asm="lsls r3, r1, #0x1c; bpl #0x800ab56; movs r2, #8; lsls r1, r1, #0x1f; lsrs r1, r1, #0x1f; bx lr",
    )
    p.patch_sub_code(
        "X5C", X5C_OFF, 0x080061F8,
        "c907c90f", enc_t32_bl(0x080061F8, X5C_DETACH_STUB_VA),
        f"Detach handler hook -> bl 0x{X5C_DETACH_STUB_VA:08x}",
        expect_asm=f"bl #0x{X5C_DETACH_STUB_VA:x}",
    )
    p.write_sub_free_flash(
        "X5C", X5C_OFF, X5C_SPI_DISGUISE_VA, spi_disguise_stub,
        "Canon SPI single-flash disguise stub (20B): mask wireless flags on wire when Rear ON",
        expect_asm="ldrb r3, [r3]; ldrb r2, [r0]; ldr r0, [sp, #8]; lsls r0, r0, #0x1c; bpl #0x800ab72",
    )
    p.patch_sub_code(
        "X5C", X5C_OFF, 0x08002A9C,
        "1b780278", enc_t32_bl(0x08002A9C, X5C_SPI_DISGUISE_VA),
        f"Canon SPI prologue hook -> bl 0x{X5C_SPI_DISGUISE_VA:08x}",
        expect_asm=f"bl #0x{X5C_SPI_DISGUISE_VA:x}",
    )
    p.write_sub_free_flash(
        "X5C", X5C_OFF, X5C_FIRE_ROUTE_VA, fire_route_stub,
        "Canon SPI fire-dispatch single-flash route stub (18B): handle 0x05 pre-flash & 0x2A main when Rear ON",
        expect_asm="ldrb r2, [r0, #3]; ldrb r1, [r0, #1]; adds r0, #0x33; ldrb r0, [r0]; lsls r0, r0, #0x1c; bpl #0x800ab88",
    )
    p.patch_sub_code(
        "X5C", X5C_OFF, 0x08008F38,
        "c2784178", enc_t32_bl(0x08008F38, X5C_FIRE_ROUTE_VA),
        f"Canon SPI fire-dispatch hook -> bl 0x{X5C_FIRE_ROUTE_VA:08x}",
        expect_asm=f"bl #0x{X5C_FIRE_ROUTE_VA:x}",
    )
    p.write_sub_free_flash(
        "X5C", X5C_OFF, X5C_SPI2_DISGUISE_VA, spi2_disguise_stub,
        "Canon multi-byte SPI single-flash disguise stub (20B): return 0x5C (not 0x5D) when Rear ON",
        expect_asm="ldrb r3, [r3]; str r3, [sp, #0x14]; ldr r3, [sp, #0x20]; lsls r3, r3, #0x1c; bpl #0x800ab9e",
    )
    p.patch_sub_code(
        "X5C", X5C_OFF, 0x08007C8E,
        "1b780593", enc_t32_bl(0x08007C8E, X5C_SPI2_DISGUISE_VA),
        f"Canon multi-byte SPI prologue hook -> bl 0x{X5C_SPI2_DISGUISE_VA:08x}",
        expect_asm=f"bl #0x{X5C_SPI2_DISGUISE_VA:x}",
    )

    # ------------------------------------------------------------------
    # 3. Embedded X5C2 (Canon rev2 / multi-function, file 0x0D3000, MCU1 0x9800B)
    # ------------------------------------------------------------------
    p.patch_sub_code(
        "X5C2", X5C2_OFF, 0x080081A2,
        "0370", bytes.fromhex("00bf"),
        "Menu write #1: preserve rear-curtain bit 3 in 0x20000142 during TX menu sync",
        expect_asm="nop",
    )
    p.patch_sub_code(
        "X5C2", X5C2_OFF, 0x08008A7C,
        "0370", bytes.fromhex("00bf"),
        "Menu write #2: preserve rear-curtain bit 3 in 0x20000142 during wireless menu write",
        expect_asm="nop",
    )
    p.patch_sub_code(
        "X5C2", X5C2_OFF, 0x08008D6C,
        "06d1", bytes.fromhex("00bf"),
        "Menu read: allow reporting rear-curtain bit (0x08) in TX mode",
        expect_asm="nop",
    )
    p.patch_sub_code(
        "X5C2", X5C2_OFF, 0x08008D74,
        "f07b08210843f073", bytes.fromhex("0820f07309e000bf"),
        "Menu read: when Rear ON, report pure 0x08|mode (clear 0x40 wireless / 0x06 GR conflict)",
        expect_asm="movs r0, #8; strb r0, [r6, #0xf]; b #0x8008d8e; nop",
    )
    x5c2_stub = build_detach_preserve_stub(reg_val=0)
    p.write_sub_free_flash(
        "X5C2", X5C2_OFF, X5C2_DETACH_STUB_VA, x5c2_stub,
        "Detach sync-preserve stub (12B, MCU1 free tail): preserve 0x08 if Rear active, else stock 0x10 HSS",
        expect_asm="lsls r3, r0, #0x1c; bpl #0x800b046; movs r2, #8; lsls r0, r0, #0x1f; lsrs r0, r0, #0x1f; bx lr",
    )
    p.patch_sub_code(
        "X5C2", X5C2_OFF, 0x08006324,
        "c007c00f", enc_t32_bl(0x08006324, X5C2_DETACH_STUB_VA),
        f"Detach handler hook -> bl 0x{X5C2_DETACH_STUB_VA:08x}",
        expect_asm=f"bl #0x{X5C2_DETACH_STUB_VA:x}",
    )
    p.write_sub_free_flash(
        "X5C2", X5C2_OFF, X5C2_SPI_DISGUISE_VA, spi_disguise_stub,
        "Canon SPI single-flash disguise stub (20B, MCU1 free tail): mask wireless flags on wire when Rear ON",
        expect_asm="ldrb r3, [r3]; ldrb r2, [r0]; ldr r0, [sp, #8]; lsls r0, r0, #0x1c; bpl #0x800b062",
    )
    p.patch_sub_code(
        "X5C2", X5C2_OFF, 0x08002A9C,
        "1b780278", enc_t32_bl(0x08002A9C, X5C2_SPI_DISGUISE_VA),
        f"Canon SPI prologue hook -> bl 0x{X5C2_SPI_DISGUISE_VA:08x}",
        expect_asm=f"bl #0x{X5C2_SPI_DISGUISE_VA:x}",
    )
    p.write_sub_free_flash(
        "X5C2", X5C2_OFF, X5C2_FIRE_ROUTE_VA, fire_route_stub,
        "Canon SPI fire-dispatch single-flash route stub (18B, MCU1 free tail): handle 0x05 pre-flash & 0x2A main when Rear ON",
        expect_asm="ldrb r2, [r0, #3]; ldrb r1, [r0, #1]; adds r0, #0x33; ldrb r0, [r0]; lsls r0, r0, #0x1c; bpl #0x800b078",
    )
    p.patch_sub_code(
        "X5C2", X5C2_OFF, 0x08009034,
        "c2784178", enc_t32_bl(0x08009034, X5C2_FIRE_ROUTE_VA),
        f"Canon SPI fire-dispatch hook -> bl 0x{X5C2_FIRE_ROUTE_VA:08x}",
        expect_asm=f"bl #0x{X5C2_FIRE_ROUTE_VA:x}",
    )
    p.write_sub_free_flash(
        "X5C2", X5C2_OFF, X5C2_SPI2_DISGUISE_VA, spi2_disguise_stub,
        "Canon multi-byte SPI single-flash disguise stub (20B, MCU1 tail): return 0x5C (not 0x5D) when Rear ON",
        expect_asm="ldrb r3, [r3]; str r3, [sp, #0x14]; ldr r3, [sp, #0x20]; lsls r3, r3, #0x1c; bpl #0x800b08e",
    )
    p.patch_sub_code(
        "X5C2", X5C2_OFF, 0x08007D8A,
        "1b780593", enc_t32_bl(0x08007D8A, X5C2_SPI2_DISGUISE_VA),
        f"Canon multi-byte SPI prologue hook -> bl 0x{X5C2_SPI2_DISGUISE_VA:08x}",
        expect_asm=f"bl #0x{X5C2_SPI2_DISGUISE_VA:x}",
    )

    # ------------------------------------------------------------------
    # 4. Embedded X5N (Nikon, file 0x0A0000, 32KB)
    # ------------------------------------------------------------------
    p.patch_sub_code(
        "X5N", X5N_OFF, 0x08007AEA,
        "05d1", bytes.fromhex("00bf"),
        "Allow Nikon body REAR sync flag (0x08) in TX mode (Multi still safely excluded)",
        expect_asm="nop",
    )

    print("[OK] Part 2 (TX Rear-Curtain Sync Phase 2/V3): applied iT32 (3 sites) + X5C (12 sites) + X5C2 (12 sites) + X5N (1 site)")


def main():
    with open(SRC_BIN, "rb") as f:
        orig = f.read()
    assert len(orig) == TOTAL_SIZE
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5, "Original firmware MD5 mismatch!"

    buf = bytearray(orig)
    p = Patcher(buf)

    apply_step01_base(p)
    apply_rear_curtain_patches(p)

    # ------------------------------------------------------------------
    # Final Structural & Safety Checks
    # ------------------------------------------------------------------
    # 1. Vector table untouched
    assert buf[:0x280] == orig[:0x280], "Vector table modified!"
    # 2. All 23 IGBT hardware LUTs untouched (0x080628C0..0x08062DA5)
    lut_s, lut_e = 0x080628C0 - FLASH_BASE, 0x08062DA6 - FLASH_BASE
    assert buf[lut_s:lut_e] == orig[lut_s:lut_e], "IGBT LUT area modified!"
    # 3. Untouched X5 sub-firmwares: X5O, X5F, X5S, X5L + X5C2 MCU2 (0x0DC800..0x0E1000)
    for name, off, sz in [
        ("X5O", X5O_OFF, X5O_SIZE),
        ("X5F", X5F_OFF, X5F_SIZE),
        ("X5S", X5S_OFF, X5S_SIZE),
        ("X5L", X5L_OFF, X5L_SIZE),
        ("X5C2-MCU2", X5C2_OFF + 0x9800, 0x4800),
    ]:
        assert buf[off:off + sz] == orig[off:off + sz], f"{name} must remain 100% untouched!"
    # 4. Metadata trailer (24B filename + magic) untouched
    assert buf[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:], "Metadata trailer modified!"

    # 5. Recompute 16-byte Body MD5
    new_md5_digest = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = new_md5_digest
    new_body_md5 = new_md5_digest.hex()
    new_full_md5 = hashlib.md5(buf).hexdigest()

    # Diff accounting
    with open(REF_STEP01_BIN, "rb") as f:
        ref_s01 = f.read()
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_s01 = sum(1 for a, b in zip(ref_s01[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    # X5 byte-sum checksums (used by iT32 Pogo auto-updater)
    def bsum(b, off, sz):
        return sum(b[off:off + sz]) & 0xFFFFFFFF

    x5c_old,  x5c_new  = bsum(orig, X5C_OFF, X5C_SIZE),  bsum(buf, X5C_OFF, X5C_SIZE)
    x5c2_old, x5c2_new = bsum(orig, X5C2_OFF, 0x9800),   bsum(buf, X5C2_OFF, 0x9800)
    x5n_old,  x5n_new  = bsum(orig, X5N_OFF, X5N_SIZE),  bsum(buf, X5N_OFF, X5N_SIZE)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    # Write detailed report
    lines = [
        "==========================================================================",
        "Godox iT32 V1.18 Patch Report: 1/512 + 5-Group + 0.1-Stop V2 + TX Rear-Sync (Phase 2 / V3)",
        "==========================================================================",
        f"Source stock firmware  : {SRC_BIN}",
        f"  Stock Body MD5       : {ORIG_BODY_MD5}",
        f"Base step01 firmware   : {REF_STEP01_BIN}",
        f"  Base Body MD5        : {REF_STEP01_BODY_MD5}",
        f"Output firmware        : {OUT_BIN}",
        f"  New Body MD5         : {new_body_md5}",
        f"  New Full MD5         : {new_full_md5}",
        f"Total changed bytes    : {diff_vs_orig} B vs stock (+{diff_vs_s01} B vs step01)",
        "",
        "Embedded X5 Sub-Firmware Byte-Sums (Auto-Push Checksums):",
        f"  X5C  (Canon, 36KB)   : 0x{x5c_old:08x} -> 0x{x5c_new:08x} (auto-updates on attach)",
        f"  X5C2 (Canon2, 38KB)  : 0x{x5c2_old:08x} -> 0x{x5c2_new:08x} (MCU2 18KB untouched)",
        f"  X5N  (Nikon, 32KB)   : 0x{x5n_old:08x} -> 0x{x5n_new:08x} (auto-updates on attach)",
        "  X5S / X5F / X5O / X5L: 100% UNCHANGED (stock)",
        "",
        "Incremental Rear-Curtain Sync Patches (28 sites):",
        "--------------------------------------------------------------------------",
    ]
    for va, off, old_b, new_b, old_a, new_a, desc in p.records:
        if desc.startswith("[BASE"):
            continue
        lines.append(f"  VA 0x{va:08x} (file 0x{off:06x}) [{len(new_b):2d}B] {desc}")
        lines.append(f"    OLD: {old_b.hex()}   ; {old_a}")
        lines.append(f"    NEW: {new_b.hex()}   ; {new_a}")

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print(f"\n[DONE] Built {OUT_BIN}")
    print(f"       Body MD5 : {new_body_md5}")
    print(f"       Full MD5 : {new_full_md5}")
    print(f"       Diff     : {diff_vs_orig} B vs stock (+{diff_vs_s01} B vs step01)")
    print(f"       X5C sum  : 0x{x5c_old:08x} -> 0x{x5c_new:08x}")
    print(f"       X5C2 sum : 0x{x5c2_old:08x} -> 0x{x5c2_new:08x}")
    print(f"       X5N sum  : 0x{x5n_old:08x} -> 0x{x5n_new:08x}")
    print(f"       Report   : {REPORT_PATH}")


if __name__ == "__main__":
    main()
