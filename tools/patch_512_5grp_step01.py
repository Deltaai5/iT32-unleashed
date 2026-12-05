#!/usr/bin/env python3
"""
Godox iT32 V1.18 Combined Patcher (V2 — acceleration-safe + latch anti-bounce):
  1) 1/512 M-power unlock (0x5A)
  2) 5-Group unlock (Option A: Canon A-E + X5C RF 3 loops; Non-Canon M-D)
  3) 0.1-Stop Fine Step Toggle (3 consecutive wheel-UP gestures at 1/1):
     - Turning physical scroll wheel UP 3 consecutive polling batches while already at
       1/1 (pwr == 0) toggles global step mode *(uint8_t *)0x20000115 between
       1 (0.3-stop) and 0 (0.1-stop) and immediately refreshes LVGL slider range
       (0..27 <-> 0..90) via 0x08059290.
     - Acceleration-safe (immune to 0x08061fee = [0,1,8,16,20,24,26,30]):
       0x2001FE81 (batch_lock) ensures at most +1 count per encoder polling batch
       (cleared once per batch at 0x08014528), and prevents fast slams from < 1/1
       into 1/1 from counting residual accelerated iterations.
     - Post-toggle latch (cnt = 0xFF): once toggled at 1/1, continued UP spinning
       stays latched in the new mode and NEVER bounces back until wheel DOWN
       (or any pwr != 0 UP) resets cnt to 0.
     - Scoped strictly to physical wheel single-flash/RX M and TX single-group M
       (completely isolated from ALL-group sync, touchscreen +/-, and S1/S2).
     - Default on boot/reset remains 0.3-stop (1); 0x2001FE80..0x2001FE83 zeroed at boot.

SAFETY GUARANTEES:
  - Reads pristine iT32_V1.18.bin + verified patched_512_5grp/iT32_V1.18.bin
  - Writes ONLY to patched_512_5grp_step01/
  - NEVER modifies iT32_V1.18.bin, patched_256/, patched_512/, or patched_512_5grp/
  - Asserts exact original bytes AND Capstone post-patch disassembly on EVERY site
  - Verifies zero overlapping patch ranges, untouched vector table & IGBT LUTs,
    untouched non-Canon X5 sub-firmwares, and valid MD5 trailer
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
REF_5GRP_BIN = os.path.join(ROOT, "patched_512_5grp", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "patched_512_5grp_step01")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
REF_5GRP_BODY_MD5 = "3a33e1a42a6ae93ba0cf1d0cef6dce00"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

X5C_FILE_OFF = 0x0B8000
X5C_SIZE = 0x9000

# SRAM addresses (inside free SRAM 0x2001FE80..0x2001FF7F; cleared at boot via 0x0809D100)
STEP_MODE_ADDR = 0x20000115          # Global step flag: 1 = 0.3-stop, 0 = 0.1-stop
STEP01_STATE_ADDR = 0x2001FE80       # +0: uint8_t up_cnt (0..2, or 0xFF=latched); +1: uint8_t batch_lock (0/1)
BOOT_ZERO_END_POOL = 0x0809D11C      # Pool word inside 5-group boot zero-init stub (0x0809D100)
OLD_ZERO_INIT_END = 0x2001FE80
NEW_ZERO_INIT_END = 0x2001FE84       # Extended +4B so 0x2001FE80..0x2001FE83 is zeroed at boot

# Free Flash stub placement (0x0809D000..0x0809D092 = 1/512; 0x0809D100..0x0809D140 = 5-group)
STUB_BASE_STEP01 = 0x0809D200
STEPPER_ADDR = 0x0802E504
SLIDER_REFRESH_ADDR = 0x08059290
POST_WHEEL_FN_ADDR = 0x08020DF0      # Original target of bl at 0x08014528 (end of encoder polling batch)

TRIGGER_CLICKS = 3                   # Required consecutive UP polling batches while at 1/1 (pwr == 0)

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


# ---------------------------------------------------------------------------
# Thumb-2 Encoders (round-trip verified via Capstone)
# ---------------------------------------------------------------------------
def enc_t32_bl(from_addr: int, to_addr: int) -> bytes:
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


def enc_t16_bcond(cond: int, from_addr: int, to_addr: int) -> bytes:
    rel = to_addr - (from_addr + 4)
    assert -256 <= rel <= 254 and (rel & 1) == 0, f"T16 Bcc out of range: {rel}"
    imm8 = (rel >> 1) & 0xFF
    return struct.pack("<H", 0xD000 | (cond << 8) | imm8)


def enc_t32_ldr_pc(rt: int, from_addr: int, target_addr: int) -> bytes:
    pc = (from_addr + 4) & ~3
    diff = target_addr - pc
    assert 0 <= diff <= 0xFFF, f"LDR.W PC offset out of range: {diff}"
    return struct.pack("<HH", 0xF8DF, (rt << 12) | diff)


def enc_t32_ldrb_imm12(rt: int, rn: int, imm12: int) -> bytes:
    assert 0 <= rt <= 15 and 0 <= rn <= 15 and 0 <= imm12 <= 0xFFF
    return struct.pack("<HH", 0xF890 | rn, (rt << 12) | imm12)


def enc_t32_strb_imm12(rt: int, rn: int, imm12: int) -> bytes:
    assert 0 <= rt <= 15 and 0 <= rn <= 15 and 0 <= imm12 <= 0xFFF
    return struct.pack("<HH", 0xF880 | rn, (rt << 12) | imm12)


def dis_str(data: bytes, addr: int) -> str:
    insns = list(md.disasm(data, addr))
    decoded_len = sum(i.size for i in insns)
    assert decoded_len == len(data), (
        f"Capstone failed to decode all bytes at 0x{addr:08x}: "
        f"decoded {decoded_len}/{len(data)} bytes ({data.hex()})"
    )
    return "; ".join(f"{i.mnemonic} {i.op_str}".strip() for i in insns)


# ---------------------------------------------------------------------------
# Patch Engine (tracks every byte range to forbid accidental overlap)
# ---------------------------------------------------------------------------
class Patcher:
    def __init__(self, buf: bytearray):
        self.buf = buf
        self.records = []
        self.claimed = []

    def _claim(self, off: int, length: int, desc: str, allow_override_desc: str = None):
        end = off + length
        for s, e, prev_desc in self.claimed:
            if not (end <= s or off >= e):
                if allow_override_desc and allow_override_desc in prev_desc:
                    continue
                raise RuntimeError(
                    f"OVERLAP at file 0x{off:06x}..0x{end:06x} ({desc}) "
                    f"with 0x{s:06x}..0x{e:06x} ({prev_desc})"
                )
        self.claimed.append((off, end, desc))

    def patch_code(self, addr: int, old_hex: str, new_bytes: bytes, desc: str, expect_asm: str = None):
        off = addr - FLASH_BASE
        old_bytes = bytes.fromhex(old_hex)
        assert len(old_bytes) == len(new_bytes), f"Length mismatch at 0x{addr:08x}"
        actual = bytes(self.buf[off:off + len(old_bytes)])
        assert actual == old_bytes, (
            f"Original mismatch at 0x{addr:08x} ({desc}): expected {old_bytes.hex()}, got {actual.hex()}"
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

    def patch_word(self, addr: int, old_val: int, new_val: int, desc: str, allow_override_desc: str = None):
        off = addr - FLASH_BASE
        old_bytes = struct.pack("<I", old_val)
        new_bytes = struct.pack("<I", new_val)
        actual = bytes(self.buf[off:off + 4])
        assert actual == old_bytes, (
            f"Word mismatch at 0x{addr:08x} ({desc}): "
            f"expected 0x{old_val:08x}, got 0x{struct.unpack('<I', actual)[0]:08x}"
        )
        self._claim(off, 4, desc, allow_override_desc=allow_override_desc)
        self.buf[off:off + 4] = new_bytes
        self.records.append((addr, off, old_bytes, new_bytes, f".word 0x{old_val:08x}", f".word 0x{new_val:08x}", desc))

    def write_free_flash(self, addr: int, code_bytes: bytes, desc: str, disasm_len: int = None):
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
# Part 1: Reproduce verified patched_512_5grp bit-for-bit
# ---------------------------------------------------------------------------
def apply_512_5grp_base(p: Patcher):
    assert os.path.exists(REF_5GRP_BIN), f"Missing verified base {REF_5GRP_BIN}"
    with open(REF_5GRP_BIN, "rb") as f:
        ref = f.read()
    assert len(ref) == TOTAL_SIZE
    assert hashlib.md5(ref[:BODY_SIZE]).hexdigest() == REF_5GRP_BODY_MD5, (
        "Reference patched_512_5grp/iT32_V1.18.bin MD5 changed!"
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
        p._claim(s, e - s, f"[BASE 512+5GRP] verified hunk 0x{FLASH_BASE + s:08x}..0x{FLASH_BASE + e:08x}")
        p.buf[s:e] = new_chunk
        total_bytes += (e - s)
        p.records.append((
            FLASH_BASE + s, s, old_chunk, new_chunk,
            "(stock)", "(verified 512+5GRP)",
            f"[BASE 512+5GRP] verified hunk ({e - s}B)"
        ))

    assert total_bytes == 808, f"Expected 808 bytes from patched_512_5grp, got {total_bytes}"
    print(f"[OK] Part 1 (512 + 5-Group base): applied {len(hunks)} verified hunks ({total_bytes} bytes)")


# ---------------------------------------------------------------------------
# Part 2: Build & Apply 0.1-Stop Wheel Toggle Trampolines (V2: batch-lock + latch)
# ---------------------------------------------------------------------------
def build_step01_stubs(base_addr: int):
    """
    Build combined STUB_BATCH_END + STUB_WHEEL_DN + STUB_WHEEL_UP + shared 8B literal pool.

    State bytes at STEP01_STATE_ADDR (0x2001FE80):
      [+0] up_cnt     : 0..2 = consecutive UP polling batches while already at 1/1;
                        0xFF = LATCHED after toggle (stays locked until wheel DOWN or pwr != 0)
      [+1] batch_lock : 0 = fresh encoder polling batch;
                        1 = this polling batch already moved power or counted 1 UP at 1/1
    """
    assert (base_addr & 3) == 0, "Stub base must be 4-byte aligned"

    # Two-pass assembly: emit code with placeholder PC-rel loads & branches, then patch exact offsets
    code = bytearray()
    ldr_fixups = []  # (offset_in_code, rt, pool_slot_index)

    def emit_ldr_pc_placeholder(rt: int, slot: int):
        ldr_fixups.append((len(code), rt, slot))
        code.extend(b"\x00\x00\x00\x00")

    # --- STUB_BATCH_END (clears batch_lock once at end of 0x08014434, tail-calls 0x08020DF0) ---
    stub_batch_end = base_addr + len(code)
    emit_ldr_pc_placeholder(12, 0)                                       # ldr.w  ip, =0x2001FE80
    code += struct.pack("<H", 0x2000)                                    # movs   r0, #0
    code += enc_t32_strb_imm12(0, 12, 1)                                 # strb.w r0, [ip, #1] (batch_lock = 0)
    code += enc_t32_b(base_addr + len(code), POST_WHEEL_FN_ADDR)         # b.w    #0x08020DF0

    # --- STUB_WHEEL_DN (clears up_cnt/latch, sets batch_lock=1, tail-calls 0x0802E504) ---
    stub_dn = base_addr + len(code)
    emit_ldr_pc_placeholder(12, 0)                                       # ldr.w  ip, =0x2001FE80
    code += struct.pack("<H", 0x2000)                                    # movs   r0, #0
    code += enc_t32_strb_imm12(0, 12, 0)                                 # strb.w r0, [ip, #0] (up_cnt = 0; unlocks latch)
    code += struct.pack("<H", 0x2001)                                    # movs   r0, #1
    code += enc_t32_strb_imm12(0, 12, 1)                                 # strb.w r0, [ip, #1] (batch_lock = 1)
    code += enc_t32_b(base_addr + len(code), STEPPER_ADDR)               # b.w    #0x0802E504 (r0=1, r1/r2/r3/lr intact!)

    # --- STUB_WHEEL_UP (acceleration-safe 3-batch toggle + post-toggle 0xFF latch) ---
    stub_up = base_addr + len(code)
    emit_ldr_pc_placeholder(12, 0)                                       # ldr.w  ip, =0x2001FE80
    code += struct.pack("<H", 0x2900)                                    # cmp    r1, #0 (at 1/1?)
    beq_full_off = len(code)
    code += b"\x00\x00"                                                  # beq    at_full
    # Not at 1/1 (r1 != 0): reset up_cnt=0, lock this batch so fast slam into 1/1 won't count!
    code += enc_t32_strb_imm12(0, 12, 0)                                 # strb.w r0, [ip, #0] (up_cnt = 0; r0==0!)
    code += struct.pack("<H", 0x2001)                                    # movs   r0, #1
    code += enc_t32_strb_imm12(0, 12, 1)                                 # strb.w r0, [ip, #1] (batch_lock = 1)
    code += struct.pack("<H", 0x2000)                                    # movs   r0, #0 (restore UP dir)
    code += enc_t32_b(base_addr + len(code), STEPPER_ADDR)               # b.w    #0x0802E504 (r0=0, r1/r2/r3/lr intact!)

    at_full_addr = base_addr + len(code)
    code += enc_t32_ldrb_imm12(1, 12, 1)                                 # ldrb.w r1, [ip, #1] (batch_lock)
    code += struct.pack("<H", 0x2900)                                    # cmp    r1, #0
    bne_ret0_off = len(code)
    code += b"\x00\x00"                                                  # bne    ret_zero (already processed this batch!)
    code += struct.pack("<H", 0x2101)                                    # movs   r1, #1
    code += enc_t32_strb_imm12(1, 12, 1)                                 # strb.w r1, [ip, #1] (batch_lock = 1)
    code += enc_t32_ldrb_imm12(1, 12, 0)                                 # ldrb.w r1, [ip, #0] (up_cnt)
    code += struct.pack("<H", 0x29FF)                                    # cmp    r1, #0xFF (latched after toggle?)
    beq_ret0_off = len(code)
    code += b"\x00\x00"                                                  # beq    ret_zero (stay latched until DOWN!)
    code += struct.pack("<H", 0x3101)                                    # adds   r1, #1
    code += struct.pack("<H", 0x2900 | TRIGGER_CLICKS)                   # cmp    r1, #3
    bhs_toggle_off = len(code)
    code += b"\x00\x00"                                                  # bhs    do_toggle
    code += enc_t32_strb_imm12(1, 12, 0)                                 # strb.w r1, [ip, #0] (save up_cnt = 1 or 2)
    ret_zero_addr = base_addr + len(code)
    code += struct.pack("<H", 0x4770)                                    # bx     lr (r0 == 0, r3 intact!)

    do_toggle_addr = base_addr + len(code)
    code += struct.pack("<H", 0x21FF)                                    # movs   r1, #0xFF
    code += enc_t32_strb_imm12(1, 12, 0)                                 # strb.w r1, [ip, #0] (up_cnt = 0xFF LATCH!)
    emit_ldr_pc_placeholder(12, 1)                                       # ldr.w  ip, =0x20000115
    code += enc_t32_ldrb_imm12(1, 12, 0)                                 # ldrb.w r1, [ip]
    code += struct.pack("<H", 0x2900)                                    # cmp    r1, #0
    code += struct.pack("<H", 0xBF0C)                                    # ite    eq
    code += struct.pack("<H", 0x2101)                                    # moveq  r1, #1
    code += struct.pack("<H", 0x2100)                                    # movne  r1, #0
    code += enc_t32_strb_imm12(1, 12, 0)                                 # strb.w r1, [ip]
    code += struct.pack("<H", 0xB50C)                                    # push   {r2, r3, lr} (20+12=32B -> 8B aligned!)
    code += enc_t32_bl(base_addr + len(code), SLIDER_REFRESH_ADDR)       # bl     #0x08059290
    code += struct.pack("<H", 0x2000)                                    # movs   r0, #0 (return 1/1)
    code += struct.pack("<H", 0xBD0C)                                    # pop    {r2, r3, pc}

    # Align literal pool to 4-byte boundary
    if (len(code) & 3) != 0:
        code += struct.pack("<H", 0xBF00)                                # nop
    code_len = len(code)
    pool_base = base_addr + code_len
    pool_addrs = [pool_base + 0, pool_base + 4]

    # Patch PC-relative loads and conditional branches
    for off, rt, slot in ldr_fixups:
        code[off:off + 4] = enc_t32_ldr_pc(rt, base_addr + off, pool_addrs[slot])
    code[beq_full_off:beq_full_off + 2]     = enc_t16_bcond(0x0, base_addr + beq_full_off, at_full_addr)
    code[bne_ret0_off:bne_ret0_off + 2]     = enc_t16_bcond(0x1, base_addr + bne_ret0_off, ret_zero_addr)
    code[beq_ret0_off:beq_ret0_off + 2]     = enc_t16_bcond(0x0, base_addr + beq_ret0_off, ret_zero_addr)
    code[bhs_toggle_off:bhs_toggle_off + 2] = enc_t16_bcond(0x2, base_addr + bhs_toggle_off, do_toggle_addr)

    pool = struct.pack("<II", STEP01_STATE_ADDR, STEP_MODE_ADDR)
    return bytes(code) + pool, code_len, stub_batch_end, stub_dn, stub_up


def apply_step01_patches(p: Patcher):
    # 1. Extend boot zero-init end address 0x2001FE80 -> 0x2001FE84 (clears up_cnt & batch_lock at boot)
    p.patch_word(
        BOOT_ZERO_END_POOL, OLD_ZERO_INIT_END, NEW_ZERO_INIT_END,
        "[STEP01] Extend boot zero-init end 0x2001FE80 -> 0x2001FE84 (clears up_cnt & batch_lock)",
        allow_override_desc="[BASE 512+5GRP]"
    )

    # 2. Write combined stubs in free Flash at 0x0809D200
    stub_blob, code_len, stub_batch_end, stub_dn, stub_up = build_step01_stubs(STUB_BASE_STEP01)
    p.write_free_flash(
        STUB_BASE_STEP01, stub_blob,
        f"[STEP01] Stubs: BATCH_END=0x{stub_batch_end:08x}, DN=0x{stub_dn:08x}, UP=0x{stub_up:08x} + pool",
        disasm_len=code_len
    )

    # 3. Hook end of encoder polling batch (0x08014528: bl #0x08020DF0 -> bl #STUB_BATCH_END)
    p.patch_code(
        0x08014528, enc_t32_bl(0x08014528, POST_WHEEL_FN_ADDR).hex(),
        enc_t32_bl(0x08014528, stub_batch_end),
        "[STEP01] Encoder polling batch end: clear batch_lock -> tail-call 0x08020DF0",
        expect_asm=f"bl #0x{stub_batch_end:x}"
    )

    # 4. Redirect the 4 physical wheel UP M-mode calls (bl #0x0802e504 -> bl #STUB_WHEEL_UP)
    up_sites = [
        (0x0801D96E, "TX single-group M wheel UP (0.3-stop branch)"),
        (0x0801D98C, "TX single-group M wheel UP (0.1-stop branch)"),
        (0x0801DB76, "Single/RX M wheel UP (0.3-stop branch)"),
        (0x0801DB96, "Single/RX M wheel UP (0.1-stop branch)"),
    ]
    for addr, desc in up_sites:
        p.patch_code(
            addr, enc_t32_bl(addr, STEPPER_ADDR).hex(), enc_t32_bl(addr, stub_up),
            f"[STEP01] {desc}", expect_asm=f"bl #0x{stub_up:x}"
        )

    # 5. Redirect the 6 physical wheel DOWN M-mode calls (bl #0x0802e504 -> bl #STUB_WHEEL_DN)
    dn_sites = [
        (0x08014A2E, "TX single-group M wheel DOWN (0.3-stop branch)"),
        (0x08014A4C, "TX single-group M wheel DOWN (0.1-stop branch)"),
        (0x08014B3C, "Single/RX M wheel DOWN #1 (0.3-stop branch)"),
        (0x08014B54, "Single/RX M wheel DOWN #1 (0.1-stop branch)"),
        (0x08014C40, "Single/RX M wheel DOWN #2 (0.3-stop branch)"),
        (0x08014C64, "Single/RX M wheel DOWN #2 (0.1-stop branch)"),
    ]
    for addr, desc in dn_sites:
        p.patch_code(
            addr, enc_t32_bl(addr, STEPPER_ADDR).hex(), enc_t32_bl(addr, stub_dn),
            f"[STEP01] {desc}", expect_asm=f"bl #0x{stub_dn:x}"
        )

    print(
        f"[OK] Part 2 (0.1-stop V2 batch-safe + latched): stub @ 0x{STUB_BASE_STEP01:08x} ({len(stub_blob)}B), "
        f"BATCH_END=0x{stub_batch_end:08x}, DN=0x{stub_dn:08x}, UP=0x{stub_up:08x}, 1+4+6 hooks"
    )
    return stub_batch_end, stub_dn, stub_up, len(stub_blob)


def main():
    assert os.path.exists(SRC_BIN), f"Missing source firmware: {SRC_BIN}"
    with open(SRC_BIN, "rb") as f:
        orig = f.read()
    assert len(orig) == TOTAL_SIZE
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5, "Original iT32_V1.18.bin MD5 mismatch!"

    buf = bytearray(orig)
    p = Patcher(buf)

    apply_512_5grp_base(p)
    stub_batch_end, stub_dn, stub_up, stub_len = apply_step01_patches(p)

    # Recompute 16-byte Body MD5 trailer
    body_md5 = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5
    full_md5 = hashlib.md5(buf).hexdigest()

    # Critical anti-bricking assertions before writing
    assert len(buf) == TOTAL_SIZE
    assert bytes(buf[:0x280]) == orig[:0x280], "CRITICAL: Vector table modified!"
    assert bytes(buf[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]) == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "CRITICAL: IGBT LUTs modified!"
    assert bytes(buf[0x0A0000:X5C_FILE_OFF]) == orig[0x0A0000:X5C_FILE_OFF], "CRITICAL: Pre-X5C sub-firmware modified!"
    assert bytes(buf[X5C_FILE_OFF + X5C_SIZE:BODY_SIZE]) == orig[X5C_FILE_OFF + X5C_SIZE:BODY_SIZE], "CRITICAL: Non-Canon X5 sub-firmwares modified!"
    assert bytes(buf[BODY_SIZE + 16:]) == orig[BODY_SIZE + 16:], "CRITICAL: Trailer filename/magic modified!"
    assert hashlib.md5(buf[:BODY_SIZE]).digest() == bytes(buf[BODY_SIZE:BODY_SIZE + 16])

    changed_total = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    with open(REF_5GRP_BIN, "rb") as f:
        ref_5grp = f.read()
    changed_delta = sum(1 for a, b in zip(ref_5grp[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    changed_x5c = sum(1 for a, b in zip(orig[X5C_FILE_OFF:X5C_FILE_OFF + X5C_SIZE], buf[X5C_FILE_OFF:X5C_FILE_OFF + X5C_SIZE]) if a != b)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    lines = [
        "Godox iT32 V1.18 Patched Firmware Report (1/512 + 5-Group + 0.1-Stop Toggle V2)",
        "=" * 78,
        f"Source file  : iT32_V1.18.bin (Body MD5 {ORIG_BODY_MD5})",
        f"Base version : patched_512_5grp/iT32_V1.18.bin (Body MD5 {REF_5GRP_BODY_MD5})",
        f"Output file  : patched_512_5grp_step01/iT32_V1.18.bin",
        f"File size    : {len(buf)} bytes (body {BODY_SIZE} + 40B trailer)",
        f"Body MD5     : {body_md5.hex()}",
        f"Full MD5     : {full_md5}",
        f"Total diffs  : {changed_total} body bytes vs stock ({changed_delta} bytes over 512+5GRP, {changed_x5c} bytes in X5C)",
        "",
        "0.1-Stop Toggle V2 Design (Acceleration-Safe + Post-Toggle Latch):",
        f"  Trigger       : {TRIGGER_CLICKS} consecutive UP polling batches at 1/1 (immune to 0x08061fee accel LUT)",
        f"  Latch         : cnt=0xFF after toggle (stays locked even under furious UP spinning until wheel DOWN)",
        f"  Mode flag     : 0x{STEP_MODE_ADDR:08x} (1 = 0.3-stop default, 0 = 0.1-stop fine; bidirectional toggle)",
        f"  State SRAM    : 0x{STEP01_STATE_ADDR:08x} (+0=up_cnt, +1=batch_lock; boot zero-init to 0x{NEW_ZERO_INIT_END:08x})",
        f"  Stub Flash    : 0x{STUB_BASE_STEP01:08x}..0x{STUB_BASE_STEP01 + stub_len - 1:08x} ({stub_len} bytes)",
        f"    STUB_BATCH_END = 0x{stub_batch_end:08x}",
        f"    STUB_WHEEL_DN  = 0x{stub_dn:08x}",
        f"    STUB_WHEEL_UP  = 0x{stub_up:08x}",
        f"  Scope         : Physical wheel single/RX M + TX single-group M (ALL / +/- / S1-S2 untouched)",
        "",
        f"Step-0.1 Patch Records:",
        "-" * 78,
    ]
    for addr, off, ob, nb, oasm, nasm, desc in p.records:
        if desc.startswith("[STEP01]"):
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
    print(f"     Diffs    : {changed_total} bytes vs stock (+{changed_delta} bytes over 512+5GRP)")
    print(f"[OK] Report  : {REPORT_PATH}")


if __name__ == "__main__":
    main()
