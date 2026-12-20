#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v1.8.1 (Fix TX UI layout corruption after mode switch + Menu/Channel exit):
  Builds cleanly on top of verified read-only `releases/v1.8/iT32_V1.18.bin`
  and outputs ONLY to `beta/v1.8.1_ui_fix/iT32_V1.18.bin`.

  Root Cause Fixed:
    During `setup_scr_tx (0x0805DD48) -> create_tx_bars (0x08025084)`, the BAR creation loop
    calls `0x080252BE -> HELPER_SYNC_GRP_LABEL(i)` BEFORE `0x080252F6` creates the new
    `color_dot[i]` and writes `[0x2001FC40 + 0x210 + i*4]`.
    On the 2nd+ entry to TX (e.g. TX -> RX -> Single -> TX -> Function Menu / Channel Settings -> TX),
    `color_dot[0..4]` still held stale CCM RAM pointers from the previously deleted TX screen.
    Because CCM TLSF reuses those freed addresses for newly created live `lv_obj_t` objects
    (`cont`, `card[0]`, `left_btn[0]`, `label[0]`, etc.), `lv_obj_is_valid(stale_ptr)` returned TRUE
    and `HELPER_SYNC_GRP_LABEL` executed `lv_obj_align(stale_ptr, LV_ALIGN_BOTTOM_LEFT, 16, -12)`
    on the hijacked live widget — shifting Group A or the entire TX container out of place (and even
    risking CCM corruption).

  Fix (minimal surgical patch, +64 B total, 0 B X5 changes, 0 B SRAM ceiling change):
    Hook `0x080250B0` (`bl 0x0804C1E0` at the very start of `create_tx_bars`, before any TX child
    widget is allocated) -> `STUB_BAR_PRE_CLEAR @ 0x080A5200`:
      1) Zeroes `color_dot[0..4]` (`0x2001FC40 + 0x210 .. 0x223`) so `HELPER_SYNC_GRP_LABEL` at
         `0x080252BE` can NEVER touch a stale `color_dot` pointer. (Fresh `color_dot[0..4]` are then
         created at `0x080252F6` and synced for Chinese aliases at `0x0802535A -> STUB_BAR_INIT_SYNC_DOTS`.)
      2) Proactively zeroes stale custom overlay state/pointers (`alias_open/del_req/bg`,
         `minp_open/del_req/bg`, `edge_state`, `drawer_open/del_req/shake/off_flash/bg`) so no
         dangling overlay pointer can survive a screen transition.
      3) Tail-calls `0x0804C1E0` (`lv_obj_create(r0)`), preserving `r0` and all callee-saved regs.
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V18_BIN = os.path.join(ROOT, "releases", "v1.8", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v1.8.1_ui_fix")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V18_BODY_MD5 = "512a5af969fca51978cf1e9b6c872fd9"
V18_FULL_MD5 = "2e8436e0cbd3f4fb397bfc4417d91e63"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

VA_HOOK_SITE = 0x080250B0       # inside create_tx_bars (0x08025084): bl #0x0804C1E0
VA_LV_OBJ_CREATE = 0x0804C1E0
VA_STUB_BAR_PRE_CLEAR = 0x080A5200

SRAM_COLOR_DOT_0 = 0x2001FC40 + 0x210  # 0x2001FE50 (5 x 4B = 20B)
SRAM_MINP_BASE   = 0x2001FE64          # +5: open, +6: del_req, +0x10: minp_bg
SRAM_ALIAS_BASE  = 0x2001FF0C          # +5: open, +7: del_req, +8: alias_bg
SRAM_V18_EXT     = 0x2001FF54          # +3: edge_state, +4: drawer_open, +5: del_req, +10: shake, +11: off_flash, +0x10: drawer_bg


def enc_bl(pc: int, target: int) -> bytes:
    delta = target - (pc + 4)
    assert -16777216 <= delta <= 16777214 and (delta & 1) == 0, f"BL out of range: 0x{pc:08x}->0x{target:08x}"
    s = (delta >> 24) & 1
    i1 = (delta >> 23) & 1
    i2 = (delta >> 22) & 1
    imm10 = (delta >> 12) & 0x3FF
    imm11 = (delta >> 1) & 0x7FF
    j1 = (~i1 ^ s) & 1
    j2 = (~i2 ^ s) & 1
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0xD000 | (j1 << 13) | (j2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def enc_bw(pc: int, target: int) -> bytes:
    delta = target - (pc + 4)
    assert -16777216 <= delta <= 16777214 and (delta & 1) == 0, f"B.W out of range: 0x{pc:08x}->0x{target:08x}"
    s = (delta >> 24) & 1
    i1 = (delta >> 23) & 1
    i2 = (delta >> 22) & 1
    imm10 = (delta >> 12) & 0x3FF
    imm11 = (delta >> 1) & 0x7FF
    j1 = (~i1 ^ s) & 1
    j2 = (~i2 ^ s) & 1
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0x9000 | (j1 << 13) | (j2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def build_stub(base_va: int) -> bytes:
    """
    STUB_BAR_PRE_CLEAR @ 0x080A5200:
      Entry: r0 = tx_scr (must be preserved for lv_obj_create!), r1/r2/r3 scratch.
      Zeroes:
        - color_dot[0..4] (0x2001FE50..0x2001FE63)
        - minp_open (0x2001FE69), minp_del_req (0x2001FE6A), minp_bg (0x2001FE74)
        - alias_open (0x2001FF11), alias_del_req (0x2001FF13), alias_bg (0x2001FF14)
        - edge_state (0x2001FF57), drawer_open (0x2001FF58), drawer_del_req (0x2001FF59),
          shake_phase (0x2001FF5E), off_flash_phase (0x2001FF5F), drawer_bg (0x2001FF64)
      Then tail-calls b.w 0x0804C1E0 (lv_obj_create(r0)).
    """
    code = bytearray()
    lit_patches = []  # (offset_in_code, reg, value)

    def emit16(hw: int):
        code.extend(struct.pack("<H", hw))

    def emit32(hw1: int, hw2: int):
        code.extend(struct.pack("<HH", hw1, hw2))

    def ldr_lit(rt: int, val: int):
        lit_patches.append((len(code), rt, val))
        emit16(0x4800 | (rt << 8))  # placeholder ldr rt, [pc, #imm]

    # r1 = 0
    emit16(0x2100)  # movs r1, #0

    # 1) Zero color_dot[0..4] at 0x2001FE50..0x2001FE63
    ldr_lit(2, SRAM_COLOR_DOT_0)
    emit16(0x6011)  # str r1, [r2, #0]
    emit16(0x6051)  # str r1, [r2, #4]
    emit16(0x6091)  # str r1, [r2, #8]
    emit16(0x60D1)  # str r1, [r2, #12]
    emit16(0x6111)  # str r1, [r2, #16]

    # 2) Zero minp overlay state/ptr relative to r2 = 0x2001FE50:
    #    minp_open = +0x19, minp_del_req = +0x1A, minp_bg = +0x24
    emit16(0x7651)  # strb r1, [r2, #0x19]
    emit16(0x7691)  # strb r1, [r2, #0x1A]
    emit16(0x6251)  # str  r1, [r2, #0x24]

    # 3) Zero alias overlay state/ptr at 0x2001FF0C:
    #    alias_open = +5, alias_del_req = +7, alias_bg = +8
    ldr_lit(2, SRAM_ALIAS_BASE)
    emit16(0x7151)  # strb r1, [r2, #5]
    emit16(0x71D1)  # strb r1, [r2, #7]
    emit16(0x6091)  # str  r1, [r2, #8]

    # 4) Zero drawer overlay state/ptr at 0x2001FF54:
    #    edge_state = +3, drawer_open = +4, drawer_del_req = +5,
    #    shake_phase = +10, off_flash_phase = +11, drawer_bg = +0x10
    ldr_lit(2, SRAM_V18_EXT)
    emit16(0x70D1)  # strb r1, [r2, #3]
    emit16(0x7111)  # strb r1, [r2, #4]
    emit16(0x7151)  # strb r1, [r2, #5]
    emit16(0x7291)  # strb r1, [r2, #10]
    emit16(0x72D1)  # strb r1, [r2, #11]
    emit16(0x6111)  # str  r1, [r2, #0x10]

    # 5) Tail-call lv_obj_create(r0)
    bw_va = base_va + len(code)
    code.extend(enc_bw(bw_va, VA_LV_OBJ_CREATE))

    # Align to 4 bytes for literal pool
    while len(code) & 3:
        emit16(0xBF00)  # nop

    # Append literal pool & patch LDR PC-relative immediates
    for off, rt, val in lit_patches:
        lit_va = base_va + len(code)
        code.extend(struct.pack("<I", val))
        pc_aligned = (base_va + off + 4) & ~3
        diff = lit_va - pc_aligned
        assert diff >= 0 and (diff & 3) == 0 and (diff >> 2) <= 255
        hw = 0x4800 | (rt << 8) | (diff >> 2)
        struct.pack_into("<H", code, off, hw)

    return bytes(code)


def main():
    with open(SRC_ORIG_BIN, "rb") as f:
        orig = f.read()
    assert len(orig) == TOTAL_SIZE
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5

    with open(SRC_V18_BIN, "rb") as f:
        v18 = f.read()
    assert len(v18) == TOTAL_SIZE
    assert hashlib.md5(v18[:BODY_SIZE]).hexdigest() == V18_BODY_MD5
    assert hashlib.md5(v18).hexdigest() == V18_FULL_MD5

    out = bytearray(v18)

    # Verify hook site has exact expected instruction: bl #0x0804C1E0
    hook_off = VA_HOOK_SITE - FLASH_BASE
    expected_orig_bl = enc_bl(VA_HOOK_SITE, VA_LV_OBJ_CREATE)
    assert bytes(out[hook_off:hook_off + 4]) == expected_orig_bl, (
        f"Unexpected bytes at 0x{VA_HOOK_SITE:08X}: {out[hook_off:hook_off+4].hex()}"
    )

    # Verify stub flash region is 100% 0xFF free
    stub = build_stub(VA_STUB_BAR_PRE_CLEAR)
    stub_off = VA_STUB_BAR_PRE_CLEAR - FLASH_BASE
    assert all(b == 0xFF for b in out[stub_off:stub_off + len(stub)]), "Stub flash region not 0xFF!"

    # Apply patches
    out[hook_off:hook_off + 4] = enc_bl(VA_HOOK_SITE, VA_STUB_BAR_PRE_CLEAR)
    out[stub_off:stub_off + len(stub)] = stub

    # Recompute 16-byte Body MD5 at 0x0E1000..0x0E100F
    body_md5 = hashlib.md5(out[:BODY_SIZE]).digest()
    out[BODY_SIZE:BODY_SIZE + 16] = body_md5
    full_md5 = hashlib.md5(out).hexdigest()

    # Capstone disassembly sanity check
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    hook_ins = list(md.disasm(bytes(out[hook_off:hook_off + 4]), VA_HOOK_SITE))
    assert len(hook_ins) == 1 and hook_ins[0].mnemonic == "bl" and f"0x{VA_STUB_BAR_PRE_CLEAR:x}" in hook_ins[0].op_str, (
        f"Hook disasm mismatch: {hook_ins}"
    )
    print(f"[HOOK] 0x{VA_HOOK_SITE:08X}: {hook_ins[0].mnemonic} {hook_ins[0].op_str}")
    print(f"[STUB] 0x{VA_STUB_BAR_PRE_CLEAR:08X} ({len(stub)} B):")
    # Disassemble code part (before literal pool: 12 bytes = 3 literals)
    for ins in md.disasm(stub[:-12], VA_STUB_BAR_PRE_CLEAR):
        print(f"  0x{ins.address:08X}: {ins.mnemonic:8s} {ins.op_str}")

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(out)

    diff_vs_v18 = sum(1 for a, b in zip(v18[:BODY_SIZE], out[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], out[:BODY_SIZE]) if a != b)
    x5_diff = sum(1 for a, b in zip(v18[0x0A0000:BODY_SIZE], out[0x0A0000:BODY_SIZE]) if a != b)
    assert x5_diff == 0, f"X5 sub-firmwares unexpectedly modified ({x5_diff} B)!"

    report = (
        f"Godox iT32 V1.18 Beta v1.8.1 — TX UI Layout Corruption Fix\n"
        f"==========================================================\n"
        f"Base:     releases/v1.8/iT32_V1.18.bin (Body MD5: {V18_BODY_MD5})\n"
        f"Output:   beta/v1.8.1_ui_fix/iT32_V1.18.bin\n"
        f"Body MD5: {body_md5.hex()}\n"
        f"Full MD5: {full_md5}\n"
        f"Delta vs v1.8: +{diff_vs_v18} B (Hook 4 B @ 0x{VA_HOOK_SITE:08X} + Stub {len(stub)} B @ 0x{VA_STUB_BAR_PRE_CLEAR:08X})\n"
        f"Delta vs orig: {diff_vs_orig} B\n"
        f"X5 sub-fw delta vs v1.8: {x5_diff} B\n"
        f"Free Flash remaining: {0x080AC000 - (VA_STUB_BAR_PRE_CLEAR + len(stub))} B\n"
    )
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write(report)
    print("\n" + report)


if __name__ == "__main__":
    main()
