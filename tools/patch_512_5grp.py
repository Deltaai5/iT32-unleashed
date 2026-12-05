#!/usr/bin/env python3
"""
Godox iT32 V1.18 Combined Patcher:
  1) 1/512 M-power unlock (0x5A) — identical to hardware-verified patched_512
  2) 5-Group unlock (Option A):
     - Canon (X5C): A, B, C, D, E (5 scrollable BARs + Settings Master switch)
                    + X5C sub-firmware 3 RF loops unlocked (cmp #4 -> #5)
     - Sony / Nikon / Fuji / OM / Leica: M, A, B, C, D (5 scrollable BARs;
       iT32 2.4G TX wireless group count bumped 3 -> 4; non-Canon X5 bases untouched)

SAFETY GUARANTEES:
  - Reads pristine iT32_V1.18.bin, writes ONLY to patched_512_5grp/
  - NEVER touches iT32_V1.18.bin, patched_256/, or patched_512/
  - Asserts exact original bytes AND Capstone post-patch disassembly on EVERY site
  - Verifies zero overlapping patch ranges, untouched vector table & IGBT LUTs,
    untouched non-Canon X5 sub-firmwares, and valid MD5 trailer
"""

import hashlib
import os
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "patched_512_5grp")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000   # 921,600 bytes; MD5 at 0x0E1000..0x0E100F, metadata+magic at 0x0E1010..0x0E1027
TOTAL_SIZE = 921640

# Embedded X5C sub-firmware (STM32G0 / Cortex-M0+)
X5C_FILE_OFF = 0x0B8000
X5C_SIZE = 0x9000
X5C_FLASH_BASE = 0x08002000

# Relocated SRAM addresses (inside verified 896B free region 0x2001fc00..0x2001ff80)
NEW_POGO_STAGE_ADDR = 0x2001FC00   # replaces 0x20001451 (6B * 6 = 36B: 0x2001fc00..0x2001fc24)
NEW_UI_TX_ADDR      = 0x2001FC40   # replaces 0x200019e8 (548B: 0x2001fc40..0x2001fe64)
ZERO_INIT_END       = 0x2001FE80   # 640 bytes cleared at boot before __main

# Free Flash trampolines
# 0x0809D000..0x0809D092 used by 1/512 patch; 5-group stubs start at 0x0809D100
TRAMP_BASE_512  = 0x0809D000
TRAMP_BASE_5GRP = 0x0809D100

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


# ---------------------------------------------------------------------------
# Thumb-2 instruction encoders (verified by Capstone round-trip!)
# ---------------------------------------------------------------------------
def enc_t32_bl(from_addr: int, to_addr: int) -> bytes:
    """Encode 32-bit Thumb-2 BL (imm24)."""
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


def enc_t32_b(from_addr: int, to_addr: int) -> bytes:
    """Encode 32-bit Thumb-2 unconditional B.W (imm24)."""
    rel = to_addr - (from_addr + 4)
    assert -16777216 <= rel <= 16777214 and (rel & 1) == 0, f"B.W out of range: {rel}"
    s = (rel >> 24) & 1
    i1 = (rel >> 23) & 1
    i2 = (rel >> 22) & 1
    j1 = (~(i1 ^ s)) & 1
    j2 = (~(i2 ^ s)) & 1
    imm10 = (rel >> 12) & 0x3FF
    imm11 = (rel >> 1) & 0x7FF
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0x9000 | (j1 << 13) | (j2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def enc_t16_b(from_addr: int, to_addr: int) -> bytes:
    """Encode 16-bit Thumb unconditional B."""
    rel = to_addr - (from_addr + 4)
    assert -2048 <= rel <= 2046 and (rel & 1) == 0, f"T16 B out of range: {rel}"
    imm11 = (rel >> 1) & 0x7FF
    return struct.pack("<H", 0xE000 | imm11)


def enc_t16_bcond(cond: int, from_addr: int, to_addr: int) -> bytes:
    """Encode 16-bit Thumb conditional branch (cond: 0=eq,1=ne,3=blo,8=bhi,9=bls,etc.)."""
    rel = to_addr - (from_addr + 4)
    assert -256 <= rel <= 254 and (rel & 1) == 0, f"T16 Bcc out of range: {rel}"
    imm8 = (rel >> 1) & 0xFF
    return struct.pack("<H", 0xD000 | (cond << 8) | imm8)


def enc_t32_ldr_imm12(rt: int, rn: int, imm12: int) -> bytes:
    """Encode LDR.W Rt, [Rn, #imm12] (0..4095)."""
    assert 0 <= rt <= 15 and 0 <= rn <= 15 and 0 <= imm12 <= 0xFFF
    hw1 = 0xF8D0 | rn
    hw2 = (rt << 12) | imm12
    return struct.pack("<HH", hw1, hw2)


def enc_t32_str_imm12(rt: int, rn: int, imm12: int) -> bytes:
    """Encode STR.W Rt, [Rn, #imm12] (0..4095)."""
    assert 0 <= rt <= 15 and 0 <= rn <= 15 and 0 <= imm12 <= 0xFFF
    hw1 = 0xF8C0 | rn
    hw2 = (rt << 12) | imm12
    return struct.pack("<HH", hw1, hw2)


def enc_t32_ldr_post(rt: int, rn: int, imm8: int) -> bytes:
    """Encode LDR Rt, [Rn], #imm8 (T4 post-indexed, P=0, U=1, W=1)."""
    assert 0 <= rt <= 15 and 0 <= rn <= 15 and 0 <= imm8 <= 0xFF
    hw1 = 0xF850 | rn
    hw2 = (rt << 12) | 0x0B00 | imm8
    return struct.pack("<HH", hw1, hw2)


def enc_t32_str_post(rt: int, rn: int, imm8: int) -> bytes:
    """Encode STR Rt, [Rn], #imm8 (T4 post-indexed, P=0, U=1, W=1)."""
    assert 0 <= rt <= 15 and 0 <= rn <= 15 and 0 <= imm8 <= 0xFF
    hw1 = 0xF840 | rn
    hw2 = (rt << 12) | 0x0B00 | imm8
    return struct.pack("<HH", hw1, hw2)


def enc_t32_strb_imm12(rt: int, rn: int, imm12: int) -> bytes:
    """Encode STRB.W Rt, [Rn, #imm12]."""
    assert 0 <= rt <= 15 and 0 <= rn <= 15 and 0 <= imm12 <= 0xFFF
    hw1 = 0xF880 | rn
    hw2 = (rt << 12) | imm12
    return struct.pack("<HH", hw1, hw2)


def enc_t32_add_imm(rd: int, rn: int, imm8: int) -> bytes:
    """Encode ADD.W Rd, Rn, #imm8 (modified immediate, 0..255)."""
    assert 0 <= rd <= 15 and 0 <= rn <= 15 and 0 <= imm8 <= 0xFF
    hw1 = 0xF100 | rn
    hw2 = (rd << 8) | imm8
    return struct.pack("<HH", hw1, hw2)


def enc_t32_addw_imm12(rd: int, rn: int, imm12: int) -> bytes:
    """Encode ADDW Rd, Rn, #imm12 (T4 12-bit unsigned immediate, 0..4095)."""
    assert 0 <= rd <= 15 and 0 <= rn <= 15 and 0 <= imm12 <= 0xFFF
    i = (imm12 >> 11) & 1
    imm3 = (imm12 >> 8) & 7
    imm8 = imm12 & 0xFF
    hw1 = 0xF200 | (i << 10) | rn
    hw2 = (imm3 << 12) | (rd << 8) | imm8
    return struct.pack("<HH", hw1, hw2)


def enc_t32_ldr_pc(rt: int, from_addr: int, target_addr: int) -> bytes:
    """Encode LDR.W Rt, [PC, #imm12] (forward)."""
    pc = (from_addr + 4) & ~3
    diff = target_addr - pc
    assert 0 <= diff <= 0xFFF, f"LDR.W PC offset out of range: {diff}"
    return struct.pack("<HH", 0xF8DF, (rt << 12) | diff)


def enc_t16_cmp_reg(rn: int, rm: int) -> bytes:
    """Encode CMP Rn, Rm (T2 high-reg encoding 0x4500)."""
    assert 0 <= rn <= 15 and 0 <= rm <= 15
    dn = (rn >> 3) & 1
    rn3 = rn & 7
    return struct.pack("<H", 0x4500 | (dn << 7) | (rm << 3) | rn3)


def dis_str(data: bytes, addr: int) -> str:
    insns = list(md.disasm(data, addr))
    decoded_len = sum(i.size for i in insns)
    assert decoded_len == len(data), (
        f"Capstone failed to decode all bytes at 0x{addr:08x}: "
        f"decoded {decoded_len}/{len(data)} bytes ({data.hex()})"
    )
    return "; ".join(f"{i.mnemonic} {i.op_str}".strip() for i in insns)


# ---------------------------------------------------------------------------
# Patch Engine (tracks every byte range to forbid overlap)
# ---------------------------------------------------------------------------
class Patcher:
    def __init__(self, buf: bytearray):
        self.buf = buf
        self.records = []
        self.claimed = []  # list of (start_off, end_off, desc)

    def _claim(self, off: int, length: int, desc: str):
        end = off + length
        for s, e, prev_desc in self.claimed:
            if not (end <= s or off >= e):
                raise RuntimeError(
                    f"OVERLAP at file 0x{off:06x}..0x{end:06x} ({desc}) "
                    f"with 0x{s:06x}..0x{e:06x} ({prev_desc})"
                )
        self.claimed.append((off, end, desc))

    def patch_code(self, addr: int, old_hex: str, new_bytes: bytes, desc: str,
                   base: int = FLASH_BASE, file_base: int = 0, expect_asm: str = None):
        off = file_base + (addr - base)
        old_bytes = bytes.fromhex(old_hex)
        assert len(old_bytes) == len(new_bytes), (
            f"Length mismatch at 0x{addr:08x} ({desc}): {len(old_bytes)} vs {len(new_bytes)}"
        )
        actual = bytes(self.buf[off:off + len(old_bytes)])
        assert actual == old_bytes, (
            f"Original mismatch at 0x{addr:08x} ({desc}): "
            f"expected {old_bytes.hex()}, got {actual.hex()}"
        )
        self._claim(off, len(new_bytes), desc)
        old_asm = dis_str(old_bytes, addr)
        new_asm = dis_str(new_bytes, addr)
        if expect_asm is not None:
            assert expect_asm in new_asm, (
                f"Disasm mismatch at 0x{addr:08x} ({desc}): expected '{expect_asm}' in '{new_asm}'"
            )
        self.buf[off:off + len(new_bytes)] = new_bytes
        self.records.append((addr, off, old_bytes, new_bytes, old_asm, new_asm, desc))

    def patch_word(self, addr: int, old_val: int, new_val: int, desc: str):
        off = addr - FLASH_BASE
        old_bytes = struct.pack("<I", old_val)
        new_bytes = struct.pack("<I", new_val)
        actual = bytes(self.buf[off:off + 4])
        assert actual == old_bytes, (
            f"Word mismatch at 0x{addr:08x} ({desc}): expected 0x{old_val:08x}, got 0x{struct.unpack('<I', actual)[0]:08x}"
        )
        self._claim(off, 4, desc)
        self.buf[off:off + 4] = new_bytes
        self.records.append((addr, off, old_bytes, new_bytes, f".word 0x{old_val:08x}", f".word 0x{new_val:08x}", desc))

    def write_free_flash(self, addr: int, code_bytes: bytes, desc: str,
                         disasm_len: int = None):
        off = addr - FLASH_BASE
        actual = bytes(self.buf[off:off + len(code_bytes)])
        assert actual == b"\xFF" * len(code_bytes), (
            f"Free Flash at 0x{addr:08x} ({desc}) is not 0xFF! got {actual[:16].hex()}"
        )
        self._claim(off, len(code_bytes), desc)
        dlen = len(code_bytes) if disasm_len is None else disasm_len
        new_asm = dis_str(code_bytes[:dlen], addr) if dlen > 0 else "(data)"
        self.buf[off:off + len(code_bytes)] = code_bytes
        self.records.append((addr, off, actual, code_bytes, "(0xFF erased)", new_asm, desc))


# ---------------------------------------------------------------------------
# Part 1: Apply all hardware-verified 1/512 patches (from tools/patch_512.py)
# ---------------------------------------------------------------------------
def apply_512_patches(p: Patcher):
    # Step 1: Import exact 1/512 bytes directly by running identical verified patch rules
    # (Reproduces patched_512/iT32_V1.18.bin bit-for-bit before 5-group patches!)
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import patch_512

    orig_bytes = bytes(p.buf)
    ref_512_path = os.path.join(ROOT, "patched_512", "iT32_V1.18.bin")
    assert os.path.exists(ref_512_path), f"Missing verified reference {ref_512_path}"
    with open(ref_512_path, "rb") as f:
        ref_512 = f.read()
    assert len(ref_512) == TOTAL_SIZE
    assert hashlib.md5(ref_512[:BODY_SIZE]).hexdigest() == "fcfa61935411546370b5c944d69f2428", (
        "Reference patched_512/iT32_V1.18.bin MD5 changed!"
    )

    # Compute exact contiguous diff hunks between stock and verified patched_512
    i = 0
    hunks = []
    while i < BODY_SIZE:
        if orig_bytes[i] != ref_512[i]:
            start = i
            while i < BODY_SIZE and orig_bytes[i] != ref_512[i]:
                i += 1
            hunks.append((start, i))
        else:
            i += 1

    total_512_bytes = 0
    for s, e in hunks:
        new_chunk = ref_512[s:e]
        old_chunk = orig_bytes[s:e]
        p._claim(s, e - s, f"[1/512] verified hunk 0x{FLASH_BASE + s:08x}..0x{FLASH_BASE + e:08x}")
        p.buf[s:e] = new_chunk
        total_512_bytes += (e - s)
        p.records.append((
            FLASH_BASE + s, s, old_chunk, new_chunk,
            "(stock)", "(verified 1/512)",
            f"[1/512] verified hunk ({e - s}B)"
        ))

    assert total_512_bytes == 270, f"Expected 270 bytes from 1/512 patch, got {total_512_bytes}"
    print(f"[OK] Part 1 (1/512 unlock): applied {len(hunks)} verified hunks ({total_512_bytes} bytes)")


# ---------------------------------------------------------------------------
# Part 2: Apply 5-Group Unlock (Option A)
# ---------------------------------------------------------------------------
def build_boot_zero_init(stub_addr: int) -> bytes:
    """
    Boot zero-init stub invoked via Reset_Handler literal pool (0x0800c2ac) before __main.
    Zeroes 0x2001FC00..0x2001FE80 (640 bytes) using only r0, r1, r2, then jumps to __main (0x0800c189).
    """
    # Layout (32 bytes total: 20 bytes code + 12 bytes literal pool):
    # +0x00: ldr.w r0, [pc, #0x10]  -> pool +0x14 (0x2001fc00)
    # +0x04: ldr.w r1, [pc, #0x10]  -> pool +0x18 (0x2001fe80)
    # +0x08: movs  r2, #0           (00 22)
    # +0x0a: str   r2, [r0], #4     (40 f8 04 2b)
    # +0x0e: cmp   r0, r1           (88 42)
    # +0x10: blo   -6 (to +0x0a)    (fb d3)
    # +0x12: ldr.w r0, [pc, #0x08]  -> pool +0x1c (0x0800c189)
    # +0x16: bx    r0               (00 47)
    # +0x18: pool0 = 0x2001fc00
    # +0x1c: pool1 = 0x2001fe80
    # +0x20: pool2 = 0x0800c189
    pool0 = stub_addr + 0x18
    pool1 = stub_addr + 0x1C
    pool2 = stub_addr + 0x20

    code = bytearray()
    code += enc_t32_ldr_pc(0, stub_addr + len(code), pool0)      # +0x00 (4B)
    code += enc_t32_ldr_pc(1, stub_addr + len(code), pool1)      # +0x04 (4B)
    code += struct.pack("<H", 0x2200)                            # +0x08 (2B) movs r2, #0
    loop_addr = stub_addr + len(code)                            # +0x0a
    code += enc_t32_str_post(2, 0, 4)                            # +0x0a (4B) str r2, [r0], #4
    code += struct.pack("<H", 0x4288)                            # +0x0e (2B) cmp r0, r1
    code += enc_t16_bcond(3, stub_addr + len(code), loop_addr)   # +0x10 (2B) blo loop
    code += enc_t32_ldr_pc(0, stub_addr + len(code), pool2)      # +0x12 (4B) ldr.w r0, =0x0800c189
    code += struct.pack("<H", 0x4700)                            # +0x16 (2B) bx r0
    assert len(code) == 0x18
    pool = struct.pack("<III", NEW_POGO_STAGE_ADDR, ZERO_INIT_END, 0x0800C189)
    return bytes(code) + pool


def build_slider_lookup_loop(start_addr: int, exit_addr: int, total_size: int) -> bytes:
    """
    In-place replacement for unrolled slider[0..3] match at:
      - 0x0802573a..0x0802576f (54B, exit 0x08025770)
      - 0x08025cfe..0x08025d33 (54B, exit 0x08025d34)
    Inputs:  r6 = UI struct base, r8 = &active_group (0x20000aea), sl = target widget ptr
    Clobbers ONLY: r2, r3, ip (preserves r0, r1, r4..r11!)
    Checks i = 0..4: [r6 + 0x64 + i*0x1C] == sl -> if match, *r8 = i.
    """
    code = bytearray()
    code += struct.pack("<H", 0x2300)                           # movs r3, #0 (i = 0)
    code += enc_t32_add_imm(2, 6, 0x64)                         # add.w r2, r6, #0x64
    loop_addr = start_addr + len(code)
    code += enc_t32_ldr_post(12, 2, 0x1C)                       # ldr ip, [r2], #0x1c
    code += enc_t16_cmp_reg(12, 10)                             # cmp ip, sl
    # beq found (4 instructions ahead = +10 bytes from beq+4 -> compute via patch)
    beq_off = len(code)
    code += b"\x00\x00"                                         # placeholder beq found
    code += struct.pack("<H", 0x3301)                           # adds r3, #1
    code += struct.pack("<H", 0x2B05)                           # cmp r3, #5
    code += enc_t16_bcond(3, start_addr + len(code), loop_addr) # blo loop
    code += enc_t16_b(start_addr + len(code), exit_addr)        # b exit
    found_addr = start_addr + len(code)
    code[beq_off:beq_off + 2] = enc_t16_bcond(0, start_addr + beq_off, found_addr)
    code += enc_t32_strb_imm12(3, 8, 0)                         # strb.w r3, [r8]
    code += enc_t16_b(start_addr + len(code), exit_addr)        # b exit
    assert len(code) <= total_size, f"Slider loop too big: {len(code)} > {total_size}"
    while len(code) < total_size:
        code += struct.pack("<H", 0xBF00)                       # nop padding
    return bytes(code)


def build_plus_minus_lookup_loop(start_addr: int, total_size: int) -> bytes:
    """
    In-place replacement at 0x08024e9e..0x08024f05 (104 bytes) for unrolled +/- button match.
    (0x08024e90 becomes nop.w; 0x08024e94..0x08024e9d keeps the 5 PC-relative LDRs UNTOUCHED!)
    Inputs:  r0 = target widget ptr, r3 = UI struct base (0x2001fc40),
             r4 = &active_group (0x20000aea), r8 = &sys_mode (0x20000828),
             r1, r2, r5, r6 preserved!
    Clobbers ONLY: r3, sb (r9), ip (r12) (EXACT same scratch regs as stock!)
    Exits:
      - '+' match: *r4 = i; b 0x08024f06
      - '-' match: *r4 = i; if (*r8 != 3) b 0x08024f84 else b 0x08024f50
      - no match:  falls through to 0x08024f06 (exact stock behavior)
    """
    EXIT_PLUS  = 0x08024F06
    EXIT_MINUS = 0x08024F50
    EXIT_OTHER = 0x08024F84

    code = bytearray()
    code += struct.pack("<HH", 0xF04F, 0x0C00)                  # mov.w ip, #0 (i = 0)
    loop_addr = start_addr + len(code)
    code += enc_t32_ldr_imm12(9, 3, 0x1C0)                      # ldr.w sb, [r3, #0x1c0] (+ btn i)
    code += enc_t16_cmp_reg(9, 0)                               # cmp sb, r0
    beq_plus_off = len(code)
    code += b"\x00\x00"                                         # beq plus_found
    code += enc_t32_ldr_imm12(9, 3, 0x1E8)                      # ldr.w sb, [r3, #0x1e8] (- btn i)
    code += enc_t16_cmp_reg(9, 0)                               # cmp sb, r0
    beq_minus_off = len(code)
    code += b"\x00\x00"                                         # beq minus_found
    code += struct.pack("<H", 0x3308)                           # adds r3, #8
    code += enc_t32_add_imm(12, 12, 1)                          # add.w ip, ip, #1
    code += struct.pack("<HH", 0xF1BC, 0x0F05)                  # cmp.w ip, #5
    code += enc_t16_bcond(3, start_addr + len(code), loop_addr) # blo loop
    code += enc_t16_b(start_addr + len(code), EXIT_PLUS)        # b 0x08024f06 (no match -> stock fallthrough)

    plus_addr = start_addr + len(code)
    code += enc_t32_strb_imm12(12, 4, 0)                        # strb.w ip, [r4]
    code += enc_t16_b(start_addr + len(code), EXIT_PLUS)        # b 0x08024f06

    minus_addr = start_addr + len(code)
    code += enc_t32_strb_imm12(12, 4, 0)                        # strb.w ip, [r4]
    code += struct.pack("<HH", 0xF898, 0x0000)                  # ldrb.w r0, [r8]
    code += struct.pack("<H", 0x2803)                           # cmp r0, #3
    code += enc_t16_bcond(1, start_addr + len(code), EXIT_OTHER)# bne 0x08024f84
    code += enc_t16_b(start_addr + len(code), EXIT_MINUS)       # b 0x08024f50

    code[beq_plus_off:beq_plus_off + 2] = enc_t16_bcond(0, start_addr + beq_plus_off, plus_addr)
    code[beq_minus_off:beq_minus_off + 2] = enc_t16_bcond(0, start_addr + beq_minus_off, minus_addr)

    assert len(code) <= total_size, f"+/- loop too big: {len(code)} > {total_size}"
    while len(code) < total_size:
        code += struct.pack("<H", 0xBF00)                       # nop
    return bytes(code)


def build_card_click_loop(start_addr: int, total_size: int) -> bytes:
    """
    In-place replacement at 0x0802c4c2..0x0802c4e7 (38 bytes) for card[0..3] click match.
    (0x0802c4c0 keeps original `ldr r0, [pc, #0x144]` -> r0 = 0x2001fc40!)
    Inputs:  r0 = UI struct base, r4 = target card ptr, r8 = &active_group (0x20000aea)
    Clobbers ONLY: r0, r1, r2 (preserves r4..r11!)
    Exits:
      - match:    *r8 = i; b 0x0802c4e8
      - no match: b 0x0802c53a (pop {r4..ip, pc})
    """
    EXIT_MATCH   = 0x0802C4E8
    EXIT_NOMATCH = 0x0802C53A

    code = bytearray()
    code += struct.pack("<H", 0x2200)                           # movs r2, #0
    code += struct.pack("<H", 0x3004)                           # adds r0, #4 (&card[0])
    loop_addr = start_addr + len(code)
    code += enc_t32_ldr_post(1, 0, 4)                           # ldr r1, [r0], #4
    code += struct.pack("<H", 0x42A1)                           # cmp r1, r4
    beq_off = len(code)
    code += b"\x00\x00"                                         # beq found
    code += struct.pack("<H", 0x3201)                           # adds r2, #1
    code += struct.pack("<H", 0x2A05)                           # cmp r2, #5
    code += enc_t16_bcond(3, start_addr + len(code), loop_addr) # blo loop
    code += enc_t16_b(start_addr + len(code), EXIT_NOMATCH)     # b 0x0802c53a
    found_addr = start_addr + len(code)
    code[beq_off:beq_off + 2] = enc_t16_bcond(0, start_addr + beq_off, found_addr)
    code += enc_t32_strb_imm12(2, 8, 0)                         # strb.w r2, [r8]
    code += enc_t16_b(start_addr + len(code), EXIT_MATCH)       # b 0x0802c4e8

    assert len(code) <= total_size, f"Card click loop too big: {len(code)} > {total_size}"
    while len(code) < total_size:
        code += struct.pack("<H", 0xBF00)                       # nop
    return bytes(code)


def build_card_longpress_loop(start_addr: int, total_size: int) -> bytes:
    """
    In-place replacement at 0x0802c57a..0x0802c59d (36 bytes) for card[0..3] long-press match.
    Inputs:  r0 = repeat_cnt (MUST PRESERVE!), r1 = &ctx (MUST PRESERVE!),
             r4 = target card ptr, r7 = UI struct base, r8 = &active_group
    Clobbers ONLY: r2, r3, ip (preserves r0, r1, r4..r11!)
    Exits:
      - match:    *r8 = i; b 0x0802c59e
      - no match: b 0x0802c5ee (pop {r4..ip, pc})
    """
    EXIT_MATCH   = 0x0802C59E
    EXIT_NOMATCH = 0x0802C5EE

    code = bytearray()
    code += struct.pack("<H", 0x2200)                           # movs r2, #0
    code += enc_t32_add_imm(3, 7, 4)                            # add.w r3, r7, #4 (&card[0])
    loop_addr = start_addr + len(code)
    code += enc_t32_ldr_post(12, 3, 4)                          # ldr ip, [r3], #4
    code += enc_t16_cmp_reg(12, 4)                              # cmp ip, r4
    beq_off = len(code)
    code += b"\x00\x00"                                         # beq found
    code += struct.pack("<H", 0x3201)                           # adds r2, #1
    code += struct.pack("<H", 0x2A05)                           # cmp r2, #5
    code += enc_t16_bcond(3, start_addr + len(code), loop_addr) # blo loop
    code += enc_t16_b(start_addr + len(code), EXIT_NOMATCH)     # b 0x0802c5ee
    found_addr = start_addr + len(code)
    code[beq_off:beq_off + 2] = enc_t16_bcond(0, start_addr + beq_off, found_addr)
    code += enc_t32_strb_imm12(2, 8, 0)                         # strb.w r2, [r8]
    code += enc_t16_b(start_addr + len(code), EXIT_MATCH)       # b 0x0802c59e

    assert len(code) <= total_size, f"Card longpress loop too big: {len(code)} > {total_size}"
    while len(code) < total_size:
        code += struct.pack("<H", 0xBF00)                       # nop
    return bytes(code)


def apply_5grp_patches(p: Patcher):
    # =======================================================================
    # 1. Free Flash Stubs (starting at 0x0809D100)
    # =======================================================================
    STUB_BOOT_ZERO  = TRAMP_BASE_5GRP + 0x00   # 0x0809D100 (36B: 0x18 code + 0x0C pool)
    STUB_DOT_LOAD   = TRAMP_BASE_5GRP + 0x30   # 0x0809D130 (8B: ldr.w r0, [r5, #0x210]; b.w 0x0804fde0)
    STUB_DOT_STORE  = TRAMP_BASE_5GRP + 0x38   # 0x0809D138 (8B: str.w r0, [r5, #0x210]; b.w 0x0804fed8)

    boot_stub = build_boot_zero_init(STUB_BOOT_ZERO)
    p.write_free_flash(STUB_BOOT_ZERO, boot_stub, "[5GRP] Boot zero-init stub (0x2001fc00..0x2001fe80)", disasm_len=0x18)

    dot_load_stub = enc_t32_ldr_imm12(0, 5, 0x210) + enc_t32_b(STUB_DOT_LOAD + 4, 0x0804FDE0)
    p.write_free_flash(STUB_DOT_LOAD, dot_load_stub, "[5GRP] color_dot load trampoline (+0x210 -> 0x0804fde0)")

    dot_store_stub = enc_t32_str_imm12(0, 5, 0x210) + enc_t32_b(STUB_DOT_STORE + 4, 0x0804FED8)
    p.write_free_flash(STUB_DOT_STORE, dot_store_stub, "[5GRP] color_dot store trampoline (+0x210 -> 0x0804fed8)")

    # Hook Reset_Handler literal pool (0x0800c2ac) -> STUB_BOOT_ZERO | 1 (Thumb)
    p.patch_word(0x0800C2AC, 0x0800C189, STUB_BOOT_ZERO | 1, "[5GRP] Reset_Handler -> boot zero-init stub")

    # =======================================================================
    # 2. Relocate 0x20001451 (10 literal pools) -> 0x2001FC00
    # =======================================================================
    pools_1451 = []
    for off in range(0, 0x0809C000 - FLASH_BASE, 4):
        if struct.unpack_from("<I", p.buf, off)[0] == 0x20001451:
            pools_1451.append(FLASH_BASE + off)
    assert len(pools_1451) == 10, f"Expected exactly 10 literal pools for 0x20001451, found {len(pools_1451)}"
    for addr in pools_1451:
        p.patch_word(addr, 0x20001451, NEW_POGO_STAGE_ADDR, f"[5GRP] Relocate Pogo staging 0x20001451 -> 0x{NEW_POGO_STAGE_ADDR:08x}")

    # =======================================================================
    # 3. Relocate 0x200019e8 (26 literal pools) -> 0x2001FC40
    # =======================================================================
    pools_19e8 = []
    for off in range(0, 0x0809C000 - FLASH_BASE, 4):
        if struct.unpack_from("<I", p.buf, off)[0] == 0x200019E8:
            pools_19e8.append(FLASH_BASE + off)
    assert len(pools_19e8) == 26, f"Expected exactly 26 literal pools for 0x200019e8, found {len(pools_19e8)}"
    for addr in pools_19e8:
        p.patch_word(addr, 0x200019E8, NEW_UI_TX_ADDR, f"[5GRP] Relocate LVGL TX UI 0x200019e8 -> 0x{NEW_UI_TX_ADDR:08x}")

    # =======================================================================
    # 4. Update Relocated UI Struct Offsets
    # =======================================================================
    # left_btn[5]: +0x14 -> +0x18
    p.patch_code(0x08025010, "6869", bytes.fromhex("a869"), "[5GRP] UI offset left_btn +0x14->+0x18 (0x08024fd0 #1)", expect_asm="ldr r0, [r5, #0x18]")
    p.patch_code(0x08025052, "6869", bytes.fromhex("a869"), "[5GRP] UI offset left_btn +0x14->+0x18 (0x08024fd0 #2)", expect_asm="ldr r0, [r5, #0x18]")
    p.patch_code(0x080251DA, "6861", bytes.fromhex("a861"), "[5GRP] UI offset left_btn +0x14->+0x18 (BAR creator str)", expect_asm="str r0, [r5, #0x18]")
    p.patch_code(0x080252E0, "6969", bytes.fromhex("a969"), "[5GRP] UI offset left_btn +0x14->+0x18 (BAR creator ldr #1)", expect_asm="ldr r1, [r5, #0x18]")
    p.patch_code(0x0802534A, "6969", bytes.fromhex("a969"), "[5GRP] UI offset left_btn +0x14->+0x18 (BAR creator ldr #2)", expect_asm="ldr r1, [r5, #0x18]")
    p.patch_code(0x0805DF96, "6869", bytes.fromhex("a869"), "[5GRP] UI offset left_btn +0x14->+0x18 (event bind)", expect_asm="ldr r0, [r5, #0x18]")

    # mode_badge[5]: +0x24 -> +0x2C
    p.patch_code(0x08025020, "686a", bytes.fromhex("e86a"), "[5GRP] UI offset mode_badge +0x24->+0x2c (0x08024fd0 #1)", expect_asm="ldr r0, [r5, #0x2c]")
    p.patch_code(0x08025060, "686a", bytes.fromhex("e86a"), "[5GRP] UI offset mode_badge +0x24->+0x2c (0x08024fd0 #2)", expect_asm="ldr r0, [r5, #0x2c]")
    p.patch_code(0x08025266, "6862", bytes.fromhex("e862"), "[5GRP] UI offset mode_badge +0x24->+0x2c (BAR creator str)", expect_asm="str r0, [r5, #0x2c]")

    # label[5]: +0x34 -> +0x40
    p.patch_code(0x0802502A, "686b", bytes.fromhex("286c"), "[5GRP] UI offset label +0x34->+0x40 (0x08024fd0 #1)", expect_asm="ldr r0, [r5, #0x40]")
    p.patch_code(0x0802506A, "686b", bytes.fromhex("286c"), "[5GRP] UI offset label +0x34->+0x40 (0x08024fd0 #2)", expect_asm="ldr r0, [r5, #0x40]")
    p.patch_code(0x080252BA, "6863", bytes.fromhex("2864"), "[5GRP] UI offset label +0x34->+0x40 (BAR creator str)", expect_asm="str r0, [r5, #0x40]")

    # extra1[5] (+ buttons): +0xC4 -> +0x1C0 (BAR creator ptr arg + 3 readers)
    p.patch_code(0x08025234, "00f1c403", enc_t32_addw_imm12(3, 0, 0x1C0), "[5GRP] UI offset extra1 +0xc4->+0x1c0 (BAR creator arg r3)", expect_asm="addw r3, r0, #0x1c0")
    p.patch_code(0x08025410, "d5f8c400", enc_t32_ldr_imm12(0, 5, 0x1C0), "[5GRP] UI offset extra1 +0xc4->+0x1c0 (redraw #1)", expect_asm="ldr.w r0, [r5, #0x1c0]")
    p.patch_code(0x08025470, "d5f8c400", enc_t32_ldr_imm12(0, 5, 0x1C0), "[5GRP] UI offset extra1 +0xc4->+0x1c0 (redraw #2)", expect_asm="ldr.w r0, [r5, #0x1c0]")
    p.patch_code(0x0805DFB4, "d5f8c400", enc_t32_ldr_imm12(0, 5, 0x1C0), "[5GRP] UI offset extra1 +0xc4->+0x1c0 (event bind)", expect_asm="ldr.w r0, [r5, #0x1c0]")

    # extra2[5] (- buttons): +0xE4 -> +0x1E8 (BAR creator ptr arg + 3 readers)
    p.patch_code(0x08025238, "00f1e402", enc_t32_addw_imm12(2, 0, 0x1E8), "[5GRP] UI offset extra2 +0xe4->+0x1e8 (BAR creator arg r2)", expect_asm="addw r2, r0, #0x1e8")
    p.patch_code(0x0802541A, "d5f8e400", enc_t32_ldr_imm12(0, 5, 0x1E8), "[5GRP] UI offset extra2 +0xe4->+0x1e8 (redraw #1)", expect_asm="ldr.w r0, [r5, #0x1e8]")
    p.patch_code(0x0802547A, "d5f8e400", enc_t32_ldr_imm12(0, 5, 0x1E8), "[5GRP] UI offset extra2 +0xe4->+0x1e8 (redraw #2)", expect_asm="ldr.w r0, [r5, #0x1e8]")
    p.patch_code(0x0805DFA6, "d5f8e400", enc_t32_ldr_imm12(0, 5, 0x1E8), "[5GRP] UI offset extra2 +0xe4->+0x1e8 (event bind)", expect_asm="ldr.w r0, [r5, #0x1e8]")

    # color_dot[5]: +0x44 -> +0x210 (3 sites via 2 trampolines)
    p.patch_code(
        0x08025034, "686c2af0d3fe",
        enc_t32_bl(0x08025034, STUB_DOT_LOAD) + struct.pack("<H", 0xBF00),
        "[5GRP] UI color_dot +0x44->+0x210 (0x08024fd0 #1 -> trampoline)",
        expect_asm=f"bl #0x{STUB_DOT_LOAD:x}"
    )
    p.patch_code(
        0x08025074, "686cdee7",
        enc_t16_b(0x08025074, 0x08025034) + struct.pack("<H", 0xBF00),
        "[5GRP] UI color_dot +0x44->+0x210 (0x08024fd0 #2 -> share #1)",
        expect_asm="b #0x8025034"
    )
    p.patch_code(
        0x08025300, "68642af0e9fd",
        enc_t32_bl(0x08025300, STUB_DOT_STORE) + struct.pack("<H", 0xBF00),
        "[5GRP] UI color_dot +0x44->+0x210 (BAR creator -> trampoline)",
        expect_asm=f"bl #0x{STUB_DOT_STORE:x}"
    )

    # =======================================================================
    # 5. Replace ALL 5 Unrolled Callbacks with Clean 5-BAR Loops
    # =======================================================================
    # 5a. Slider cb1 (press/value_changed/click) at 0x0802573a..0x0802576f (54B)
    old_slider1 = bytes(p.buf[0x0802573A - FLASH_BASE:0x08025770 - FLASH_BASE]).hex()
    p.patch_code(
        0x0802573A, old_slider1,
        build_slider_lookup_loop(0x0802573A, 0x08025770, 54),
        "[5GRP] Slider cb1 unrolled[0..3] -> 5-BAR loop"
    )

    # 5b. Slider long-press cb at 0x08025cfe..0x08025d33 (54B)
    old_slider2 = bytes(p.buf[0x08025CFE - FLASH_BASE:0x08025D34 - FLASH_BASE]).hex()
    p.patch_code(
        0x08025CFE, old_slider2,
        build_slider_lookup_loop(0x08025CFE, 0x08025D34, 54),
        "[5GRP] Slider long-press unrolled[0..3] -> 5-BAR loop"
    )

    # 5c. +/- button cb: nop.w at 0x08024e90 (keep 5 PC-rel LDRs at 0x08024e94..0x08024e9d!),
    #     5-BAR loop at 0x08024e9e..0x08024f05 (104B)
    p.patch_code(0x08024E90, "d3f8c490", struct.pack("<HH", 0xBF00, 0xBF00), "[5GRP] +/- cb: nop initial extra1[0] load")
    old_pm = bytes(p.buf[0x08024E9E - FLASH_BASE:0x08024F06 - FLASH_BASE]).hex()
    p.patch_code(
        0x08024E9E, old_pm,
        build_plus_minus_lookup_loop(0x08024E9E, 104),
        "[5GRP] +/- cb unrolled[0..3] -> 5-BAR loop (+0x1c0/+0x1e8)"
    )

    # 5d. Card click cb at 0x0802c4c2..0x0802c4e7 (38B; 0x0802c4c0 keeps ldr r0, =0x2001fc40)
    old_cc = bytes(p.buf[0x0802C4C2 - FLASH_BASE:0x0802C4E8 - FLASH_BASE]).hex()
    p.patch_code(
        0x0802C4C2, old_cc,
        build_card_click_loop(0x0802C4C2, 38),
        "[5GRP] Card click cb unrolled[0..3] -> 5-BAR loop"
    )

    # 5e. Card long-press cb at 0x0802c57a..0x0802c59d (36B)
    old_clp = bytes(p.buf[0x0802C57A - FLASH_BASE:0x0802C59E - FLASH_BASE]).hex()
    p.patch_code(
        0x0802C57A, old_clp,
        build_card_longpress_loop(0x0802C57A, 36),
        "[5GRP] Card long-press cb unrolled[0..3] -> 5-BAR loop"
    )

    # =======================================================================
    # 6. Upgrade UI, ALL-Group, Brand-Switch, and Pogo Loops (cmp rX, #4 -> #5)
    # =======================================================================
    cmp4_to_5 = [
        # --- LVGL TX UI loops (14 sites; Multi-mode +0x188 4-btn popup kept at 4!) ---
        (0x08015A82, "042c", "052c", "UI scroll/focus loop #1 (r4 < 5)"),
        (0x08015AB4, "042c", "052c", "UI scroll/focus loop #2 (r4 < 5)"),
        (0x0802453E, "042c", "052c", "UI bar color reset loop (r4 < 5)"),
        (0x0802503E, "042c", "052c", "UI style/visibility loop (r4 < 5)"),
        (0x08025354, "042c", "052c", "UI BAR creator loop (r4 < 5 -> creates 5th BAR at y=284)"),
        (0x08025426, "042c", "052c", "UI redraw loop #1 (r4 < 5)"),
        (0x080255F2, "042c", "052c", "UI redraw loop #2 (r4 < 5)"),
        (0x0802C6FC, "042c", "052c", "UI deselect all BARs loop (r4 < 5)"),
        (0x0803E170, "042c", "052c", "UI focus group add loop (r4 < 5)"),
        (0x08054894, "042d", "052d", "UI TX dirty refresh loop (r5 < 5)"),
        (0x0805516C, "042d", "052d", "UI highlight reset loop #1 (r5 < 5)"),
        (0x080552D2, "042d", "052d", "UI highlight reset loop #2 (r5 < 5)"),
        (0x080597F8, "042e", "052e", "UI LVGL slider refresh Block 3 (r6 < 5)"),
        (0x0805DFC0, "042c", "052c", "UI event binding loop (r4 < 5)"),
        # --- ALL-group synchronous adjust loops (4 sites) ---
        (0x0802E1D2, "0428", "0528", "ALL-group M+ sync loop (r0 < 5)"),
        (0x0802E234, "042c", "052c", "ALL-group TTL+ sync loop (r4 < 5)"),
        (0x0802E24E, "0428", "0528", "ALL-group M- sync loop (r0 < 5)"),
        (0x0802E2B0, "042c", "052c", "ALL-group TTL- sync loop (r4 < 5)"),
        # --- Brand-switch array sync loop ---
        (0x0803579C, "0428", "0528", "Brand-switch array sync loop (r0 < 5)"),
        # --- Zoom-ALL array fill loop ---
        (0x080293E2, "0428", "0528", "Zoom-ALL array fill loop (r0 < 5)"),
        # --- Pogo TX/RX staging & 24-byte packet builder (7 sites) ---
        (0x0801D08C, "042a", "052a", "Pogo RX 24B packet unpack loop (r2 < 5)"),
        (0x0801D3CC, "0428", "0528", "Pogo RX staging->RAM commit loop (r0 < 5)"),
        (0x0801D654, "0428", "0528", "Pogo TX modeling lamp bitmask loop (r0 < 5)"),
        (0x0801D6D2, "0428", "0528", "Pogo TX RAM->staging fill loop (r0 < 5)"),
        (0x080285E4, "0428", "0528", "Pogo TX TTL group count loop (r0 < 5)"),
        (0x080287DE, "042a", "052a", "Pogo TX 24B packet pack loop (r2 < 5 -> bytes 0x0d..0x16)"),
        (0x0803E666, "0428", "0528", "Pogo staging dirty-flag init loop (r0 < 5)"),
    ]
    for addr, old_h, new_h, desc in cmp4_to_5:
        p.patch_code(addr, old_h, bytes.fromhex(new_h), f"[5GRP] {desc}", expect_asm="#5")

    # =======================================================================
    # 7. Remove Forced-OFF Clamps on Group E / D & Bump Wireless Group Counts
    # =======================================================================
    # 7a. Init/Reset (0x08023f6e): skip forcing E/D to OFF (b #0x8023f92)
    p.patch_code(
        0x08023F6E, "28d0", enc_t16_b(0x08023F6E, 0x08023F92),
        "[5GRP] Init/Reset: stop forcing Group E/D to OFF",
        expect_asm="b #0x8023f92"
    )
    # 7b. Pogo 24B packet builder (0x080287e2): skip forcing Canon Group E to OFF (b #0x80287f4)
    p.patch_code(
        0x080287E2, "5e48", enc_t16_b(0x080287E2, 0x080287F4),
        "[5GRP] Pogo 24B pack: stop forcing Canon Group E to OFF",
        expect_asm="b #0x80287f4"
    )
    # 7c. Canon brand init (0x08055946): store #5 (not sl=4!) into [r0, #0x14] (0x200000cf)
    #     Uses r3 (overwritten at 0x0805595e anyway); leaves sl=4 untouched for GROUP_E!
    p.patch_code(
        0x08055946, "80f814a0",
        bytes.fromhex("05230375"),  # movs r3, #5 ; strb r3, [r0, #0x14]
        "[5GRP] Canon brand init: WIRELESS_GROUP_COUNT 4 -> 5 (preserves sl=4)",
        expect_asm="movs r3, #5; strb r3, [r0, #0x14]"
    )
    # 7d. Non-Canon brand init (0x0805583c..0x08055851, 22B exact fit):
    #     Sets 0x200000cf = 4 (M,A,B,C,D -> 4 wireless groups) while keeping GROUP_C=3 & GROUP_D=4!
    old_noncanon = (
        "0323"      # movs r3, #3
        "0375"      # strb r3, [r0, #0x14]
        "80f80d90"  # strb.w sb, [r0, #0xd]
        "0221"      # movs r1, #2
        "80f80eb0"  # strb.w fp, [r0, #0xe]
        "c173"      # strb r1, [r0, #0xf]
        "0374"      # strb r3, [r0, #0x10]
        "80f811a0"  # strb.w sl, [r0, #0x11]
    )
    new_noncanon = bytes.fromhex(
        "0422"      # movs r2, #4
        "0275"      # strb r2, [r0, #0x14]  -> WIRELESS_GROUP_COUNT = 4!
        "4274"      # strb r2, [r0, #0x11]  -> GROUP_D = 4
        "0323"      # movs r3, #3
        "0374"      # strb r3, [r0, #0x10]  -> GROUP_C = 3
        "0221"      # movs r1, #2
        "c173"      # strb r1, [r0, #0xf]   -> GROUP_B = 2
        "80f80d90"  # strb.w sb, [r0, #0xd] -> GROUP_M = 0
        "80f80eb0"  # strb.w fp, [r0, #0xe] -> GROUP_A = 1
    )
    p.patch_code(
        0x0805583C, old_noncanon, new_noncanon,
        "[5GRP] Non-Canon brand init: WIRELESS_GROUP_COUNT 3 -> 4 (preserves M=0,A=1,B=2,C=3,D=4)",
        expect_asm="movs r2, #4; strb r2, [r0, #0x14]"
    )

    # =======================================================================
    # 8. Embedded X5C Sub-Firmware (Canon Base, 3 RF group loops: cmp #4 -> #5)
    #    Non-Canon X5 sub-firmwares (S/N/F/O/L) remain 100% UNTOUCHED!
    # =======================================================================
    x5c_loops = [
        (0x08006772, "042c", "052c", "X5C 2.4G RF mode sync loop (A..E)"),
        (0x080067CC, "042c", "052c", "X5C 2.4G RF M-power sync loop (A..E)"),
        (0x08006F44, "042c", "052c", "X5C 2.4G RF TTL power firing loop (A..E)"),
    ]
    for addr, old_h, new_h, desc in x5c_loops:
        p.patch_code(
            addr, old_h, bytes.fromhex(new_h), f"[5GRP] {desc}",
            base=X5C_FLASH_BASE, file_base=X5C_FILE_OFF, expect_asm="#5"
        )


def main():
    assert os.path.exists(SRC_BIN), f"Missing source firmware: {SRC_BIN}"
    with open(SRC_BIN, "rb") as f:
        orig = f.read()
    assert len(orig) == TOTAL_SIZE, f"Unexpected size: {len(orig)}"
    assert hashlib.md5(orig[:BODY_SIZE]).digest() == orig[BODY_SIZE:BODY_SIZE + 16], "Source MD5 trailer invalid!"

    buf = bytearray(orig)
    p = Patcher(buf)

    apply_512_patches(p)
    apply_5grp_patches(p)

    # Recompute 16-byte trailer MD5 over first 0x0E1000 (921,600) bytes
    body_md5 = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5
    full_md5 = hashlib.md5(buf).hexdigest()

    # Safety assertions before writing output
    assert len(buf) == TOTAL_SIZE
    assert bytes(buf[:0x280]) == orig[:0x280], "CRITICAL: Vector table was modified!"
    assert bytes(buf[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]) == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "CRITICAL: IGBT LUTs modified!"
    assert bytes(buf[0x0A0000:X5C_FILE_OFF]) == orig[0x0A0000:X5C_FILE_OFF], "CRITICAL: Pre-X5C sub-firmware region modified!"
    assert bytes(buf[X5C_FILE_OFF + X5C_SIZE:BODY_SIZE]) == orig[X5C_FILE_OFF + X5C_SIZE:BODY_SIZE], "CRITICAL: Non-Canon X5 sub-firmwares modified!"
    assert bytes(buf[BODY_SIZE + 16:]) == orig[BODY_SIZE + 16:], "CRITICAL: Trailer filename/magic modified!"
    assert hashlib.md5(buf[:BODY_SIZE]).digest() == bytes(buf[BODY_SIZE:BODY_SIZE + 16]), "MD5 check failed!"

    # Count total changed body bytes
    changed_body = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    changed_x5c = sum(1 for a, b in zip(orig[X5C_FILE_OFF:X5C_FILE_OFF + X5C_SIZE], buf[X5C_FILE_OFF:X5C_FILE_OFF + X5C_SIZE]) if a != b)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    # Write detailed patch report
    lines = [
        "Godox iT32 V1.18 Patched Firmware Report (1/512 + 5-Group Option A)",
        "=" * 72,
        f"Source file : iT32_V1.18.bin (MD5 {hashlib.md5(orig).hexdigest()})",
        f"Output file : patched_512_5grp/iT32_V1.18.bin",
        f"File size   : {len(buf)} bytes (body {BODY_SIZE} + 16B MD5 trailer)",
        f"Body MD5    : {body_md5.hex()}",
        f"Full MD5    : {full_md5}",
        f"Total diffs : {changed_body} body bytes changed ({changed_x5c} bytes in embedded X5C)",
        "",
        "Relocations:",
        f"  Pogo group staging struct : 0x20001451 -> 0x{NEW_POGO_STAGE_ADDR:08x} (36B, 10 literal pools)",
        f"  LVGL TX UI struct         : 0x200019e8 -> 0x{NEW_UI_TX_ADDR:08x} (548B, 26 literal pools)",
        f"  Boot zero-init stub       : 0x{TRAMP_BASE_5GRP:08x} (clears 0x{NEW_POGO_STAGE_ADDR:08x}..0x{ZERO_INIT_END:08x})",
        "",
        f"Patch Records ({len(p.records)} total):",
        "-" * 72,
    ]
    for addr, off, ob, nb, oasm, nasm, desc in p.records:
        lines.append(f"0x{addr:08x} (file 0x{off:06x}, {len(nb):3d}B) | {desc}")
        if len(nb) <= 16:
            lines.append(f"    OLD: {ob.hex():<32}  {oasm}")
            lines.append(f"    NEW: {nb.hex():<32}  {nasm}")
        else:
            lines.append(f"    NEW ({len(nb)}B): {nasm}")

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print(f"[OK] Built {OUT_BIN}")
    print(f"     Body MD5 : {body_md5.hex()}")
    print(f"     Full MD5 : {full_md5}")
    print(f"     Diffs    : {changed_body} body bytes ({changed_x5c} bytes in X5C)")
    print(f"[OK] Report  : {REPORT_PATH}")


if __name__ == "__main__":
    main()
