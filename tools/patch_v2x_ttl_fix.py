#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v2.X (Canon Detached TTL Brightness Surge Fix)
  Builds cleanly on top of `beta/v2.0_shoot/iT32_V1.18.bin`
  (Body MD5: `a1f8c27732a056f29910880ef84254ec`, Full MD5: `d9a89c0ff1ba27b0956d4ed4f4905f92`)
  and outputs ONLY to `beta/v2.X/iT32_V1.18.bin` and `beta/v2.X/PATCH_REPORT.txt`.

  Root causes fixed:
    1) Bug #1 (Stock X5C & X5C2 MCU1 missing `[0x20000110]` guard -> 2x FEC on all slaves incl. V480):
       - In detached `0xB9` sender (`X5C 0x08006EE4`, `X5C2 0x08007008`), unconditionally subtracted
         `grp_fec = [0x2000017C + grp]` from metered `[0x20000188 + grp]` even when `[0x20000110] != 0`
         (modern Canon Gr bodies already bake `grp_fec` into metered values).
       - Fix: hook `X5C 0x08006F24` -> `STUB_TTL_FEC_GUARD @ 0x0800ABF0` and
         `X5C2 0x08007048` -> `STUB_TTL_FEC_GUARD @ 0x0800B0E0`. Skip subtraction when `[0x20000110] != 0`;
         preserve subtraction on legacy bodies where `[0x20000110] == 0`.
    2) Bug #2 (Beta Stage 1 `STUB_RX_CMD_BB` cleared `SRAM_RX_CAM_FEC` on every `0xB1` -> 3x FEC on iT32 RX):
       - Detached X5C sends `0xB1, val=0` (TTL mode sync) before pre-flash/trigger, wiping `SRAM_RX_CAM_FEC`
         (`0x2001FE82`) to 0 while `0x20000B2C` stayed at camera FEC, causing `STUB_RX_FEC_FIX` to subtract
         FEC a third time.
       - Fix: rebuild `STUB_RX_CMD_BB` in-place at `0x080A6B00..0x080A6B5F` and insert `cmp r2, #0; beq ret_orig`
         so only switching away from TTL (`val != 0`, i.e. M/Multi) clears `SRAM_RX_CAM_FEC`.

  Safety invariants:
    - Boot SRAM ceiling `0x0809D11C == 0x2001FF78` unchanged; 0 B extra SRAM.
    - Non-Canon X5 sub-firmwares (`X5N`, `X5O`, `X5F`, `X5S`, `X5L`) and `X5C2` MCU2 100% unchanged vs v2.0_shoot.
    - `0x0802690A`, `CANON_FEC_TBL` (`0x080A6B60`), and `STUB_RX_FEC_FIX` (`0x080A6B80`) untouched.

  Space Optimization passes added in v2.X:
    3) Dead Flash Reclamation (`0x080A2BC0..0x080A309F`, 1,248 B):
       - Erases superseded v1.8 `VA_HELPER_DRAWER_BUILD` (0 callers/refs in v2.X) back to `0xFF`,
         merging with `0x080A2AF4..0x080A2BBF` (204 B) into a 1,452 B contiguous `0xFF` block.
    4) Static SRAM Reclamation (`0x2001FF00..0x2001FF07`, 8 B contiguous 4-byte-aligned = 64 flag bits):
       - Eliminates `SRAM_DRAWER_SOLO_BTN (0x2001FF00)` and `SRAM_UNDO_BTN (0x2001FF04)` by looking up
         `lv_obj_get_child(SRAM_DRAWER_SCROLL, idx)` (`child 5` = solo_btn, `child 6` = undo_btn) via
         shared helper `VA_HELPER_GET_SCROLL_CHILD @ 0x080AB340` and NOP'ing all 6 redundant write/clear sites.
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV_SITE = os.path.join(ROOT, ".venv", "Lib", "site-packages")
if VENV_SITE not in sys.path:
    sys.path.insert(0, VENV_SITE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
from patch_v192_x5c_ttl_fix import (
    Thumb1Asm,
    enc_t32_bl,
    enc_t32_b,
    SRAM_RX_CAM_FEC,
    VA_IT32_RX_CMD_BB,
    VA_IT32_CANON_FEC_TBL,
    X5C_OFF,
    X5C_SIZE,
    X5C2_OFF,
    X5C2_MCU1_SIZE,
    FLASH_BASE,
    X5_FLASH_BASE,
    BODY_SIZE,
    TOTAL_SIZE,
)

SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20S_BIN = os.path.join(ROOT, "beta", "v2.0_shoot", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v2.X")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V20S_BODY_MD5 = "a1f8c27732a056f29910880ef84254ec"
V20S_FULL_MD5 = "d9a89c0ff1ba27b0956d4ed4f4905f92"

X5C_STUB_TTL_FEC_GUARD = 0x0800ABF0
X5C_HOOK_TTL_FEC = 0x08006F24
X5C2_STUB_TTL_FEC_GUARD = 0x0800B0E0
X5C2_HOOK_TTL_FEC = 0x08007048

# Space optimization constants
DEAD_V18_DRAWER_BUILD_START = 0x080A2BC0
DEAD_V18_DRAWER_BUILD_END   = 0x080A30A0  # exclusive (1,248 B)
VA_HELPER_GET_SCROLL_CHILD  = 0x080AB340
SRAM_DRAWER_SCROLL          = 0x2001FEFC
FN_LV_OBJ_IS_VALID          = 0x0804E4B4
FN_LV_OBJ_GET_CHILD         = 0x0804CBC0

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def build_helper_get_scroll_child(base_va: int) -> bytes:
    """
    Shared helper at `0x080AB340` for reclaiming `SRAM_DRAWER_SOLO_BTN (0x2001FF00)` and
    `SRAM_UNDO_BTN (0x2001FF04)`:
      - Input:  r1 = child index (5 = solo_btn, 6 = undo_btn)
      - Output: r4 = lv_obj_t* child (or 0 if scroll == NULL or invalid)
    Preserves caller's 8-byte SP alignment (`push {r5, lr}` = 8 B).
    """
    a = Thumb1Asm(base_va)
    a.h(0xB520)                      # push {r5, lr}
    a.h(0x000D)                      # movs r5, r1  (save child_idx)
    a.ldr_lit(0, SRAM_DRAWER_SCROLL) # ldr r0, =0x2001FEFC
    a.h(0x6804)                      # ldr r4, [r0]
    a.h(0x2C00)                      # cmp r4, #0
    a.b_cond(0, "done")              # beq done (r4 == 0)
    a.h(0x0020)                      # movs r0, r4
    a.bl(FN_LV_OBJ_IS_VALID)         # bl lv_obj_is_valid(scroll)
    a.h(0x2800)                      # cmp r0, #0
    a.b_cond(0, "ret_zero")          # beq ret_zero
    a.h(0x0020)                      # movs r0, r4
    a.h(0x0029)                      # movs r1, r5
    a.bl(FN_LV_OBJ_GET_CHILD)        # bl lv_obj_get_child(scroll, child_idx)
    a.h(0x0004)                      # movs r4, r0
    a.h(0xBD20)                      # pop {r5, pc}
    a.label("ret_zero")
    a.h(0x2400)                      # movs r4, #0
    a.label("done")
    a.h(0xBD20)                      # pop {r5, pc}
    return a.finish()


def build_x5_ttl_fec_guard_stub(base_va: int) -> bytes:
    """
    Hooked at X5C 0x08006F24 / X5C2 0x08007048 (`ldrb r1, [r7, r4]; subs r1, r0, r1`, 4 B).
    Aligns detached X5C/X5C2 with combined iT32 TX `0x08029BEC` (`[0x20000AC5]` guard):
      - Input:  r0 = clamped metered byte [0x30..0xD8], r7 = 0x2000017C, r4 = grp
      - Output: r1 = metered (if [0x20000110] != 0) or metered - grp_fec (if [0x20000110] == 0)
    Pure Thumb-1, 0 stack usage, clobbers only r1 + flags.
    """
    a = Thumb1Asm(base_va)
    a.ldr_lit(1, 0x20000110)   # ldr r1, =0x20000110
    a.h(0x7809)                # ldrb r1, [r1]
    a.h(0x2900)                # cmp r1, #0
    a.b_cond(1, "skip_sub")    # bne skip_sub
    a.h(0x5D39)                # ldrb r1, [r7, r4]
    a.h(0x1A41)                # subs r1, r0, r1
    a.h(0x4770)                # bx lr
    a.label("skip_sub")
    a.h(0x0001)                # movs r1, r0 (Thumb-1 `mov r1, r0`)
    a.h(0x4770)                # bx lr
    return a.finish()


def build_it32_rx_cmd_bb_v2x(base_va: int, fec_tbl_va: int) -> bytes:
    """
    Rebuilt `STUB_RX_CMD_BB` at `0x080A6B00..0x080A6B5F` (<= 96 B).
    Only clears `SRAM_RX_CAM_FEC (0x2001FE82)` on `cmd == 0xB1` when `r2 != 0` (leaving TTL
    for M/Multi). Pre-flash/trigger `0xB1, val=0` keeps `SRAM_RX_CAM_FEC` intact.
    """
    a = Thumb1Asm(base_va)
    a.h(0x29BB)                # cmp r1, #0xBB
    a.b_cond(0, "is_bb")       # beq is_bb
    a.h(0x29B1)                # cmp r1, #0xB1
    a.b_cond(1, "ret_orig")    # bne ret_orig
    a.h(0x2A00)                # cmp r2, #0
    a.b_cond(0, "ret_orig")    # beq ret_orig (keep SRAM_RX_CAM_FEC on TTL 0xB1(0))
    a.ldr_lit(3, SRAM_RX_CAM_FEC)
    a.h(0x2000)                # movs r0, #0
    a.h(0x7018)                # strb r0, [r3]
    a.label("ret_orig")
    a.raw(struct.pack("<HH", 0xF1A1, 0x00B0))  # sub.w r0, r1, #0xb0
    a.h(0x4770)                # bx lr
    a.label("is_bb")
    a.ldr_lit(3, fec_tbl_va)   # r3 = CANON_FEC_TBL
    a.h(0x2000)                # movs r0, #0 (idx)
    a.label("find_loop")
    a.h(0x5C19)                # ldrb r1, [r3, r0]
    a.h(0x4291)                # cmp r1, r2
    a.b_cond(0, "found")       # beq found
    a.h(0x3001)                # adds r0, #1
    a.h(0x2813)                # cmp r0, #19
    a.b_cond(3, "find_loop")   # blo find_loop
    a.raw(enc_t32_b(a.pc(), 0x08026F00))
    a.label("found")
    a.ldr_lit(3, SRAM_RX_CAM_FEC)
    a.h(0x701A)                # strb r2, [r3]
    a.ldr_lit(3, 0x200000DE)   # r3 = brand-native FEC table (19 B)
    a.h(0x5C1A)                # ldrb r2, [r3, r0]
    a.ldr_lit(3, 0x20000B2C)   # r3 = RX TTL FEC display byte
    a.h(0x701A)                # strb r2, [r3]
    a.h(0x2001)                # movs r0, #1
    a.h(0x76E0)                # strb r0, [r4, #0x1B]
    a.raw(enc_t32_b(a.pc(), 0x08026F04))
    return a.finish()


def verify_disasm(data: bytes, va: int, label: str, thumb1_only: bool = False):
    insns = list(md.disasm(data, va))
    assert insns, f"Disassembly empty for {label}"
    for ins in insns:
        if thumb1_only and ins.size == 4 and ins.mnemonic != "bl":
            raise AssertionError(f"Non-Thumb1 32-bit insn in {label}: {ins.mnemonic} {ins.op_str}")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(SRC_ORIG_BIN, "rb") as f:
        orig = f.read()
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5

    with open(SRC_V20S_BIN, "rb") as f:
        src = f.read()
    assert len(src) == TOTAL_SIZE
    assert hashlib.md5(src[:BODY_SIZE]).hexdigest() == V20S_BODY_MD5
    assert hashlib.md5(src).hexdigest() == V20S_FULL_MD5

    buf = bytearray(src)
    report = []
    report.append("Godox iT32 V1.18 Patch Report — beta/v2.X (Canon Detached TTL Brightness Surge Fix)")
    report.append(f"Base: beta/v2.0_shoot/iT32_V1.18.bin (Body MD5: {V20S_BODY_MD5})")

    def put_patch(file_off: int, old_hex: str, new_bytes: bytes, desc: str):
        old_b = bytes.fromhex(old_hex)
        assert len(old_b) == len(new_bytes), desc
        cur = bytes(buf[file_off:file_off + len(old_b)])
        assert cur == old_b, f"{desc}: expected {old_hex}, got {cur.hex()}"
        buf[file_off:file_off + len(new_bytes)] = new_bytes
        report.append(f"  f:0x{file_off:06x} ({len(new_bytes):2d}B) {desc}: {old_b.hex()} -> {new_bytes.hex()}")

    def put_free(file_off: int, data: bytes, desc: str):
        cur = bytes(buf[file_off:file_off + len(data)])
        assert cur == b"\xFF" * len(data), f"{desc}: area at f:0x{file_off:06x} is not 0xFF!"
        buf[file_off:file_off + len(data)] = data
        report.append(f"  f:0x{file_off:06x} ({len(data):3d}B) {desc}")

    # 1. X5C detached TTL FEC guard
    x5c_sum_before = sum(buf[X5C_OFF:X5C_OFF + X5C_SIZE]) & 0xFFFFFFFF
    x5c_guard = build_x5_ttl_fec_guard_stub(X5C_STUB_TTL_FEC_GUARD)
    verify_disasm(x5c_guard[:-4], X5C_STUB_TTL_FEC_GUARD, "X5C_STUB_TTL_FEC_GUARD", thumb1_only=True)
    put_free(X5C_OFF + (X5C_STUB_TTL_FEC_GUARD - X5_FLASH_BASE), x5c_guard,
             "[X5C] STUB_TTL_FEC_GUARD (0x20000110)")
    put_patch(X5C_OFF + (X5C_HOOK_TTL_FEC - X5_FLASH_BASE), "395d411a",
              enc_t32_bl(X5C_HOOK_TTL_FEC, X5C_STUB_TTL_FEC_GUARD),
              "[X5C] Hook 0x08006F24 -> STUB_TTL_FEC_GUARD")
    x5c_sum_after = sum(buf[X5C_OFF:X5C_OFF + X5C_SIZE]) & 0xFFFFFFFF

    # 2. X5C2 MCU1 detached TTL FEC guard (MCU2 untouched!)
    x5c2_sum_before = sum(buf[X5C2_OFF:X5C2_OFF + X5C2_MCU1_SIZE]) & 0xFFFFFFFF
    x5c2_guard = build_x5_ttl_fec_guard_stub(X5C2_STUB_TTL_FEC_GUARD)
    verify_disasm(x5c2_guard[:-4], X5C2_STUB_TTL_FEC_GUARD, "X5C2_STUB_TTL_FEC_GUARD", thumb1_only=True)
    put_free(X5C2_OFF + (X5C2_STUB_TTL_FEC_GUARD - X5_FLASH_BASE), x5c2_guard,
             "[X5C2] STUB_TTL_FEC_GUARD (0x20000110)")
    put_patch(X5C2_OFF + (X5C2_HOOK_TTL_FEC - X5_FLASH_BASE), "395d411a",
              enc_t32_bl(X5C2_HOOK_TTL_FEC, X5C2_STUB_TTL_FEC_GUARD),
              "[X5C2] Hook 0x08007048 -> STUB_TTL_FEC_GUARD")
    x5c2_sum_after = sum(buf[X5C2_OFF:X5C2_OFF + X5C2_MCU1_SIZE]) & 0xFFFFFFFF

    # 3. iT32 STUB_RX_CMD_BB in-place rebuild at 0x080A6B00..0x080A6B5F
    slot_size = VA_IT32_CANON_FEC_TBL - VA_IT32_RX_CMD_BB
    assert slot_size == 96
    it32_stub = build_it32_rx_cmd_bb_v2x(VA_IT32_RX_CMD_BB, VA_IT32_CANON_FEC_TBL)
    assert len(it32_stub) <= slot_size, f"STUB_RX_CMD_BB overflowed 96 B: {len(it32_stub)} B"
    verify_disasm(it32_stub[:36], VA_IT32_RX_CMD_BB, "IT32_RX_CMD_BB_V2X")
    padded = it32_stub + b"\xFF" * (slot_size - len(it32_stub))
    stub_off = VA_IT32_RX_CMD_BB - FLASH_BASE
    buf[stub_off:stub_off + slot_size] = padded
    report.append(
        f"  f:0x{stub_off:06x} ({len(it32_stub):2d}B / {slot_size}B) [iT32] Rebuild STUB_RX_CMD_BB "
        f"(preserve SRAM_RX_CAM_FEC on 0xB1 val==0)"
    )

    # 4. Dead Flash Reclamation: erase superseded v1.8 VA_HELPER_DRAWER_BUILD (0x080A2BC0..0x080A309F, 1,248 B)
    dead_off = DEAD_V18_DRAWER_BUILD_START - FLASH_BASE
    dead_len = DEAD_V18_DRAWER_BUILD_END - DEAD_V18_DRAWER_BUILD_START
    assert dead_len == 1248
    dead_slice = bytes(buf[dead_off:dead_off + dead_len])
    assert any(b != 0xFF for b in dead_slice), "Dead v1.8 drawer build block is already all 0xFF!"
    buf[dead_off:dead_off + dead_len] = b"\xFF" * dead_len
    report.append(
        f"  f:0x{dead_off:06x} ({dead_len}B) [iT32 OPT] Erase dead v1.8 VA_HELPER_DRAWER_BUILD "
        f"(0x{DEAD_V18_DRAWER_BUILD_START:08X}..0x{DEAD_V18_DRAWER_BUILD_END-1:08X} -> 0xFF)"
    )

    # 5. Static SRAM Reclamation: reclaim 0x2001FF00 (SOLO_BTN) & 0x2001FF04 (UNDO_BTN) via child index
    helper_bytes = build_helper_get_scroll_child(VA_HELPER_GET_SCROLL_CHILD)
    assert len(helper_bytes) <= 0x40, f"HELPER_GET_SCROLL_CHILD too big: {len(helper_bytes)} B"
    verify_disasm(helper_bytes[:-4], VA_HELPER_GET_SCROLL_CHILD, "HELPER_GET_SCROLL_CHILD", thumb1_only=True)
    put_free(VA_HELPER_GET_SCROLL_CHILD - FLASH_BASE, helper_bytes,
             "[iT32 OPT] HELPER_GET_SCROLL_CHILD (child 5=solo, 6=undo)")

    # Patch the 2 read sites: movs r1, #idx (2 B) + bl VA_HELPER_GET_SCROLL_CHILD (4 B)
    put_patch(0x080A7302 - FLASH_BASE, "dff800412468",
              struct.pack("<H", 0x2105) + enc_t32_bl(0x080A7304, VA_HELPER_GET_SCROLL_CHILD),
              "[iT32 OPT] HELPER_SYNC_SOLO_BTN read child 5 (reclaim 0x2001FF00)")
    put_patch(0x080A9782 - FLASH_BASE, "dff824010468",
              struct.pack("<H", 0x2106) + enc_t32_bl(0x080A9784, VA_HELPER_GET_SCROLL_CHILD),
              "[iT32 OPT] HELPER_SYNC_UNDO_BTN read child 6 (reclaim 0x2001FF04)")

    # NOP out all 6 redundant write/clear sites (6 B each -> 00bf00bf00bf)
    nop6 = b"\x00\xbf\x00\xbf\x00\xbf"
    for va, old_hex, desc in [
        (0x080A7A80, "dff868010760", "[iT32 OPT] NOP STUB_DRAWER_BUILD_V20 write 0x2001FF00"),
        (0x080A7D88, "dff80c201160", "[iT32 OPT] NOP STUB_BAR_PRE_CLR_V20 clear 0x2001FF00"),
        (0x080A7DB8, "dff838201160", "[iT32 OPT] NOP STUB_POLL_V20_TAIL clear 0x2001FF00"),
        (0x080A9E84, "dff890100c60", "[iT32 OPT] NOP HELPER_INIT_UNDO_SLOT write 0x2001FF04"),
        (0x080A9B8A, "dff8c8201160", "[iT32 OPT] NOP STUB_POLL_FULL clear 0x2001FF04"),
        (0x080A9D82, "dff808201160", "[iT32 OPT] NOP STUB_BAR_CLR_FULL clear 0x2001FF04"),
    ]:
        put_patch(va - FLASH_BASE, old_hex, nop6, desc)

    # Sanity checks
    assert struct.unpack_from("<I", buf, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78
    # Verify non-Canon X5 sub-firmwares and X5C2 MCU2 are 100% untouched vs v2.0_shoot
    for name, off, size in [
        ("X5N", 0x0A0000, 0x8000),
        ("X5O", 0x0A8000, 0x8000),
        ("X5F", 0x0B0000, 0x8000),
        ("X5S", 0x0C1000, 0xA000),
        ("X5L", 0x0CB000, 0x8000),
        ("X5C2_MCU2", 0x0DC800, 0x4800),
    ]:
        assert buf[off:off + size] == src[off:off + size], f"{name} unexpectedly modified!"

    # Verify untouched neighboring iT32 areas
    assert buf[0x0802690A - FLASH_BASE:0x0802690E - FLASH_BASE] == src[0x0802690A - FLASH_BASE:0x0802690E - FLASH_BASE]
    assert buf[0x080A6B60 - FLASH_BASE:0x080A6C00 - FLASH_BASE] == src[0x080A6B60 - FLASH_BASE:0x080A6C00 - FLASH_BASE]

    # Recompute 16 B Body MD5
    body_md5_raw = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_raw
    body_md5 = body_md5_raw.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    diff_vs_v20s = sum(1 for a, b in zip(src[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    report.append(f"X5C  checksum: 0x{x5c_sum_before:08x} -> 0x{x5c_sum_after:08x}")
    report.append(f"X5C2 checksum: 0x{x5c2_sum_before:08x} -> 0x{x5c2_sum_after:08x}")
    report.append(f"STUB_RX_CMD_BB size: {len(it32_stub)} B / {slot_size} B")
    report.append(f"X5C_STUB_TTL_FEC_GUARD size: {len(x5c_guard)} B @ 0x{X5C_STUB_TTL_FEC_GUARD:08X}")
    report.append(f"X5C2_STUB_TTL_FEC_GUARD size: {len(x5c2_guard)} B @ 0x{X5C2_STUB_TTL_FEC_GUARD:08X}")
    report.append(f"Dead Flash reclaimed: {dead_len} B (0x080A2AF4..0x080A309F = 1,452 B contiguous 0xFF)")
    report.append(f"HELPER_GET_SCROLL_CHILD size: {len(helper_bytes)} B @ 0x{VA_HELPER_GET_SCROLL_CHILD:08X}")
    report.append("Static SRAM reclaimed: 8 B contiguous (0x2001FF00..0x2001FF07 = 64 flag bits)")
    report.append(f"Diff vs v2.0_shoot: {diff_vs_v20s} B | Diff vs stock: {diff_vs_orig} B")
    report.append(f"Body MD5: {body_md5}")
    report.append(f"Full MD5: {full_md5}")
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")

    print("\n".join(report))
    print(f"Wrote {OUT_BIN}")


if __name__ == "__main__":
    main()
