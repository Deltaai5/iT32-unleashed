#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — Stage 6: v2.0_rollcall
  (Drawer Bottom Long-Press "Roll Call" Sequential Group Flash Self-Test + Interrupt/Abort)
  Builds cleanly on top of `beta/v2.0_beep/iT32_V1.18.bin`
  (Body MD5: `fed80416ebb857c2e88f430708bd85a9`)
  and outputs ONLY to `beta/v2.0_rollcall/iT32_V1.18.bin`.

  Key design (0 B extra SRAM ceiling, 0 B new font, 0 B X5 diff vs v2.0_beep,
  boot SRAM ceiling `0x0809D11C == 0x2001FF78` UNCHANGED):
    1) State storage:
       - `SRAM_SYS_FLAGS (0x2001FE7C)` bits 19..27 (`mask = 0x0FF80000`):
           * bits 19..20: `rc_state` (0=IDLE, 1=ARMED, 2=ACTIVE, 3=ABORT_WAIT)
           * bits 21..23: `rc_grp`   (0..4)
           * bit  24:     `rc_phase` (0=label shown / wait 500ms -> flash, 1=post-flash / wait 500ms -> next)
           * bits 25..27: `rc_saved_solo` (0..6, original Solo/HOLD state restored on end/abort)
       - `SRAM_ROLL_TICK16 (0x2001FF0A)`: 2-byte aligned u16 ms timestamp (wrap-safe `(u16)(now16 - t16) >= 500`).
       - `roll_btn` is the LAST child of `drawer_scroll (0x2001FEFC)` -> 0 B widget pointer SRAM.
    2) Drawer Row 4 UI (`drawer_scroll` child -1, strictly selector=0, zero LV_STYLE_OPA):
       - Hook `0x080A7B7C` (`bl VA_HELPER_SYNC_SOLO_BTN` at end of `HELPER_DRAWER_BUILD_V20`)
         -> `bl VA_STUB_DRAWER_BUILD_ROLL`.
       - Bottom spacer `1x10 @ TOP_LEFT(0, 286)` created FIRST.
       - `roll_btn` `298x60 @ TOP_LEFT(12, 220)` created LAST (flush with Rows 2-3 left/right edges).
       - Stock font `0x0806FFD0`, centered label `"Roll Call"` (idle `#242424`/`#3A3A3A`),
         yellow `#FD9F0A`/`#FD9F0A` during ARMED / ACTIVE (`"Roll:A..E"` Canon, `"Roll:M,A..D"` non-Canon).
    3) Interaction & Timing:
       - Long-press (`LONG_PRESSED=5`) arms (yellow feedback); release (`RELEASED=8`) starts Roll Call.
       - `PRESS_LOST=3` cancels ARMED / ABORT_WAIT cleanly.
       - For each group g = 0..4:
           * Shows `"Roll:X"` + `VA_V20_SET_SOLO(g+1)` immediately (0.0s).
           * At +0.5s: if `[RAM_GRP_MODE + g] != 2 (OFF)`, calls `FN_TEST_FLASH (0x08030400)`
             (uses `0xD5 0x09` so Undo/Redo ignores it; never touches `0xD4` so buzzer follows group setting).
             If OFF, stays OFF (unlit) while retaining `"Roll:X"` display for the full 1.0s.
           * At +1.0s: advances to next group; after g=4 restores `saved_solo` & `"Roll Call"`.
       - Pressing `roll_btn` at any moment while ACTIVE (`PRESSED=1`) immediately aborts, restores
         `saved_solo` & `"Roll Call"`, and enters `ABORT_WAIT=3` until `RELEASED=8` (no re-arming).
       - Closing drawer (`[SRAM_DRAWER_BG] == 0`) or leaving TX mode auto-aborts and restores `saved_solo`.
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v20_beep as v20b
from patch_v20_solo_lock import enc_bl, enc_bw

SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20B_BIN = os.path.join(ROOT, "beta", "v2.0_beep", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v2.0_rollcall")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V20B_BODY_MD5 = "fed80416ebb857c2e88f430708bd85a9"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# ---- Existing RAM / SRAM Symbols ----
RAM_BRAND            = 0x200000BC  # 1 = Canon (A..E), other = non-Canon (M,A..D)
RAM_SYS_MODE         = 0x20000828  # 3 = TX
RAM_GRP_MODE         = 0x20000AFA  # u8[5]: 0=TTL, 1=M, 2=OFF
RAM_TICK_MS          = 0x20001104

SRAM_SYS_FLAGS       = 0x2001FE7C  # bits 19..27 = Roll Call state (0x0FF80000)
SRAM_DRAWER_SCROLL   = 0x2001FEFC  # lv_obj_t*
SRAM_ROLL_TICK16     = 0x2001FF0A  # 2-byte aligned u16 inside already boot-cleared gap 0x2001FF09..0x2001FF0B
SRAM_DRAWER_BG       = 0x2001FF64  # lv_obj_t* (0 when drawer closed)

# ---- Roll Call Bitfield inside SRAM_SYS_FLAGS ----
RC_STATE_SHIFT       = 19
RC_STATE_MASK        = 0x00180000  # bits 19..20 (0=IDLE, 1=ARMED, 2=ACTIVE, 3=ABORT_WAIT)
RC_GRP_SHIFT         = 21
RC_GRP_MASK          = 0x00E00000  # bits 21..23 (0..4)
RC_PHASE_SHIFT       = 24
RC_PHASE_MASK        = 0x01000000  # bit  24    (0=pre-flash, 1=post-flash)
RC_SOLO_SHIFT        = 25
RC_SOLO_MASK         = 0x0E000000  # bits 25..27 (saved Solo/HOLD 0..6)
RC_ALL_MASK          = 0x0FF80000  # bits 19..27

# ---- Stock Firmware / LVGL v8.2 Functions ----
FN_MAIN_POLL_ORIG    = 0x080273D0
FN_TEST_FLASH        = 0x08030400  # physical TEST fire (uses D5 0x09, respects Solo/HOLD)
FN_LV_COLOR_HEX      = 0x08042A7C
FN_LV_EVT_GET_CODE   = 0x08047854
FN_LV_GRP_REM_OBJ    = 0x0804860C
FN_LV_LABEL_SET_TEXT = 0x0804AB8C
FN_LV_OBJ_ADD_EVT    = 0x0804B6F0
FN_LV_OBJ_ADD_FLAG   = 0x0804B792
FN_LV_OBJ_ALIGN      = 0x0804B8CA
FN_LV_OBJ_CLR_FLAG   = 0x0804C0BE
FN_LV_OBJ_CREATE     = 0x0804C1E0
FN_LV_OBJ_GET_CHILD  = 0x0804CBC0
FN_LV_OBJ_IS_VALID   = 0x0804E4B4
FN_LV_OBJ_SET_SIZE   = 0x0804FAE0
FN_LV_SET_BG_COLOR   = 0x0804FDC8
FN_LV_SET_BG_OPA     = 0x0804FDE0
FN_LV_SET_BORDER_COL = 0x0804FDEA
FN_LV_SET_BORDER_OPA = 0x0804FE02
FN_LV_SET_BORDER_W   = 0x0804FE0C
FN_LV_SET_PAD_ALL    = 0x0804FE82
FN_LV_SET_RADIUS     = 0x0804FED8
FN_UI_CREATE_LABEL   = 0x0805745C
VA_FONT_STOCK_24     = 0x0806FFD0

# ---- Existing Patch Helpers ----
VA_V20_SYNC_SOLO_BTN = 0x080A7300
VA_V20_SET_SOLO      = 0x080A74A0

# ---- Stage 6 Flash Layout (within verified free 0xFF region 0x080AA500..0x080AAFFF) ----
VA_STR_ROLL_CALL         = 0x080AA500  # "Roll Call\0" (12 B)
VA_STR_ROLL_CANON        = 0x080AA50C  # 5 x 8 B: "Roll:A".."Roll:E" (40 B)
VA_STR_ROLL_OTHER        = 0x080AA534  # 5 x 8 B: "Roll:M","Roll:A".."Roll:D" (40 B)
VA_HELPER_SYNC_ROLL_BTN  = 0x080AA560
VA_HELPER_ROLL_STOP      = 0x080AA660
VA_CB_ROLL_BTN           = 0x080AA6A0
VA_STUB_DRAWER_BUILD_ROLL = 0x080AA780
VA_STUB_POLL_ROLL        = 0x080AA8C0


class ThumbAsm(v20b.ThumbAsm):
    def ldrh_imm(self, rt: int, rn: int, imm: int = 0):
        assert 0 <= rt <= 7 and 0 <= rn <= 7 and imm % 2 == 0 and 0 <= imm <= 62
        self.h(0x8800 | ((imm >> 1) << 6) | (rn << 3) | rt)

    def strh_imm(self, rt: int, rn: int, imm: int = 0):
        assert 0 <= rt <= 7 and 0 <= rn <= 7 and imm % 2 == 0 and 0 <= imm <= 62
        self.h(0x8000 | ((imm >> 1) << 6) | (rn << 3) | rt)

    def uxth(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0xB280 | (rm << 3) | rd)


def build_helper_sync_roll_btn() -> bytes:
    """
    void helper_sync_roll_btn(void)
      - Loads scroll = [SRAM_DRAWER_SCROLL], validates non-null & lv_obj_is_valid.
      - roll_btn = lv_obj_get_child(scroll, -1), roll_lbl = lv_obj_get_child(roll_btn, 0).
      - state = (flags >> 19) & 3, grp = (flags >> 21) & 7:
          * ACTIVE (2): bg/border #FD9F0A, text (brand==1 ? CANON : OTHER)[grp]
          * ARMED  (1): bg/border #FD9F0A, text "Roll Call"
          * else (0/3): bg #242424, border #3A3A3A, text "Roll Call"
    """
    a = ThumbAsm(VA_HELPER_SYNC_ROLL_BTN)
    a.push([4, 5, 6, 7], lr=True)      # 20 B -> push {r3..r7, lr} = 24 B (8 B aligned)
    a = ThumbAsm(VA_HELPER_SYNC_ROLL_BTN)
    a.push([3, 4, 5, 6, 7], lr=True)   # 24 B aligned
    a.ldr_lit(0, SRAM_DRAWER_SCROLL)
    a.ldr_imm(4, 0, 0)                 # r4 = scroll
    a.cmp_imm(4, 0)
    a.bcc_w("done", "eq")
    a.mov(0, 4)
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "eq")

    # roll_btn = lv_obj_get_child(scroll, -1)
    a.mov(0, 4)
    a.mvn_imm(1, 0)                    # -1
    a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(5, 0)                        # r5 = roll_btn
    a.cmp_imm(5, 0)
    a.bcc_w("done", "eq")

    # roll_lbl = lv_obj_get_child(roll_btn, 0)
    a.mov(0, 5)
    a.movs(1, 0)
    a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(6, 0)                        # r6 = roll_lbl
    a.cmp_imm(6, 0)
    a.bcc_w("done", "eq")

    # Read rc_state (r7) & rc_grp (r3)
    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(0, 0, 0)
    a.lsrs_imm(7, 0, RC_STATE_SHIFT)
    a.and_imm(7, 7, 3)                 # r7 = rc_state
    a.lsrs_imm(3, 0, RC_GRP_SHIFT)
    a.and_imm(3, 3, 7)                 # r3 = rc_grp

    a.cmp_imm(7, 2)
    a.bcc("is_active", "eq")
    a.cmp_imm(7, 1)
    a.bcc("is_armed", "eq")

    # IDLE / ABORT_WAIT: bg #242424, border #3A3A3A, text "Roll Call"
    a.ldr_lit(4, 0x00242424)
    a.ldr_lit(7, 0x003A3A3A)
    a.ldr_lit(1, VA_STR_ROLL_CALL)
    a.b("apply")

    a.label("is_armed")
    a.ldr_lit(4, 0x00FD9F0A)
    a.mov(7, 4)
    a.ldr_lit(1, VA_STR_ROLL_CALL)
    a.b("apply")

    a.label("is_active")
    a.cmp_imm(3, 5)
    a.bcc("grp_ok", "lo")
    a.movs(3, 0)
    a.label("grp_ok")
    a.ldr_lit(4, 0x00FD9F0A)
    a.mov(7, 4)
    a.ldr_lit(0, RAM_BRAND)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 1)
    a.bcc("canon_tbl", "eq")
    a.ldr_lit(1, VA_STR_ROLL_OTHER)
    a.b("idx_tbl")
    a.label("canon_tbl")
    a.ldr_lit(1, VA_STR_ROLL_CANON)
    a.label("idx_tbl")
    a.lsls_imm(3, 3, 3)                # grp * 8
    a.add_reg(1, 1, 3)

    a.label("apply")
    # Save text ptr (r1) in r3, wait FN_LV_COLOR_HEX clobbers r0..r3 -> push {r1, r3}
    a.push([1, 3], lr=False)           # 8 B aligned
    a.mov(0, 4); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 5); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.mov(0, 7); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 5); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_COL)
    a.pop([1, 3], pc=False)
    a.mov(0, 6)
    a.bl(FN_LV_LABEL_SET_TEXT)

    a.label("done")
    a.pop([3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_helper_roll_stop() -> bytes:
    """
    void helper_roll_stop(void)
      - Extracts saved_solo & was_active from SRAM_SYS_FLAGS.
      - Clears bits 19..27 (0x0FF80000).
      - If was_active: calls VA_V20_SET_SOLO(saved_solo).
      - Calls VA_HELPER_SYNC_ROLL_BTN().
    """
    a = ThumbAsm(VA_HELPER_ROLL_STOP)
    a.push([4, 5], lr=True)            # 12 B -> push {r3, r4, r5, lr} = 16 B (8 B aligned)
    a = ThumbAsm(VA_HELPER_ROLL_STOP)
    a.push([3, 4, 5], lr=True)
    a.ldr_lit(3, SRAM_SYS_FLAGS)
    a.ldr_imm(0, 3, 0)
    a.lsrs_imm(4, 0, RC_SOLO_SHIFT)
    a.and_imm(4, 4, 7)                 # r4 = saved_solo
    a.lsrs_imm(5, 0, RC_STATE_SHIFT)
    a.and_imm(5, 5, 3)                 # r5 = prev rc_state
    a.ldr_lit(1, RC_ALL_MASK)
    a.bics_reg(0, 1)
    a.str_imm(0, 3, 0)

    a.cmp_imm(5, 2)
    a.bcc("no_restore", "ne")
    a.mov(0, 4)
    a.bl(VA_V20_SET_SOLO)
    a.label("no_restore")
    a.bl(VA_HELPER_SYNC_ROLL_BTN)
    a.pop([3, 4, 5], pc=True)
    return a.build()[0]


def build_cb_roll_btn() -> bytes:
    """
    LVGL event callback for roll_btn:
      - PRESSED (1):      if ACTIVE (2) -> stop() and set ABORT_WAIT (3)
      - LONG_PRESSED (5): if IDLE (0) && TX mode (3) -> ARMED (1) + sync_btn() (yellow)
      - PRESS_LOST (3):   if ARMED (1) or ABORT_WAIT (3) -> IDLE (0) + sync_btn()
      - RELEASED (8):     if ABORT_WAIT (3) -> IDLE (0)
                          if ARMED (1) -> save solo, set ACTIVE/grp=0/phase=0/tick16,
                                          VA_V20_SET_SOLO(1), sync_btn()
    """
    a = ThumbAsm(VA_CB_ROLL_BTN)
    a.push([3, 4, 5], lr=True)         # 16 B aligned
    a.bl(FN_LV_EVT_GET_CODE)
    a.mov(4, 0)                        # r4 = event code
    a.ldr_lit(5, SRAM_SYS_FLAGS)
    a.ldr_imm(3, 5, 0)                 # r3 = flags
    a.lsrs_imm(2, 3, RC_STATE_SHIFT)
    a.and_imm(2, 2, 3)                 # r2 = rc_state

    # PRESSED (1): abort immediately if ACTIVE
    a.cmp_imm(4, 1)
    a.bcc("chk_long", "ne")
    a.cmp_imm(2, 2)
    a.bcc("done", "ne")
    a.bl(VA_HELPER_ROLL_STOP)
    # Set ABORT_WAIT (3) so holding finger down won't re-arm LONG_PRESSED
    a.ldr_imm(3, 5, 0)
    a.ldr_lit(1, RC_STATE_MASK)
    a.bics_reg(3, 1)
    a.ldr_lit(1, 3 << RC_STATE_SHIFT)
    a.orrs_reg(3, 1)
    a.str_imm(3, 5, 0)
    a.b("done")

    # LONG_PRESSED (5): arm if IDLE and TX mode
    a.label("chk_long")
    a.cmp_imm(4, 5)
    a.bcc("chk_lost", "ne")
    a.cmp_imm(2, 0)
    a.bcc("done", "ne")
    a.ldr_lit(0, RAM_SYS_MODE)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 3)
    a.bcc("done", "ne")
    a.ldr_lit(1, RC_STATE_MASK)
    a.bics_reg(3, 1)
    a.ldr_lit(1, 1 << RC_STATE_SHIFT)
    a.orrs_reg(3, 1)
    a.str_imm(3, 5, 0)
    a.bl(VA_HELPER_SYNC_ROLL_BTN)
    a.b("done")

    # PRESS_LOST (3): cancel ARMED or ABORT_WAIT
    a.label("chk_lost")
    a.cmp_imm(4, 3)
    a.bcc("chk_rel", "ne")
    a.cmp_imm(2, 1)
    a.bcc("do_cancel", "eq")
    a.cmp_imm(2, 3)
    a.bcc("done", "ne")
    a.label("do_cancel")
    a.ldr_lit(1, RC_STATE_MASK)
    a.bics_reg(3, 1)
    a.str_imm(3, 5, 0)
    a.bl(VA_HELPER_SYNC_ROLL_BTN)
    a.b("done")

    # RELEASED (8): clear ABORT_WAIT, or start Roll Call from ARMED
    a.label("chk_rel")
    a.cmp_imm(4, 8)
    a.bcc("done", "ne")
    a.cmp_imm(2, 3)
    a.bcc("not_abort_wait", "ne")
    a.ldr_lit(1, RC_STATE_MASK)
    a.bics_reg(3, 1)
    a.str_imm(3, 5, 0)
    a.b("done")

    a.label("not_abort_wait")
    a.cmp_imm(2, 1)
    a.bcc("done", "ne")
    # Save current solo (bits 0..2) -> bits 25..27; set state=2, grp=0, phase=0
    a.and_imm(0, 3, 7)                 # r0 = cur_solo
    a.ldr_lit(1, RC_ALL_MASK)
    a.bics_reg(3, 1)
    a.lsls_imm(0, 0, RC_SOLO_SHIFT)
    a.orrs_reg(3, 0)
    a.ldr_lit(1, 2 << RC_STATE_SHIFT)
    a.orrs_reg(3, 1)
    a.str_imm(3, 5, 0)

    # Record start tick16 = [RAM_TICK_MS] & 0xFFFF
    a.ldr_lit(0, RAM_TICK_MS)
    a.ldr_imm(0, 0, 0)
    a.ldr_lit(1, SRAM_ROLL_TICK16)
    a.strh_imm(0, 1, 0)

    # Solo group 0 immediately + update UI ("Roll:A" / "Roll:M" on yellow bg)
    a.movs(0, 1)
    a.bl(VA_V20_SET_SOLO)
    a.bl(VA_HELPER_SYNC_ROLL_BTN)

    a.label("done")
    a.pop([3, 4, 5], pc=True)
    return a.build()[0]


def build_stub_drawer_build_roll() -> bytes:
    """
    Hooked at 0x080A7B7C (`bl VA_HELPER_SYNC_SOLO_BTN` at end of HELPER_DRAWER_BUILD_V20).
    Entry: r6 = drawer_scroll. Preserves r4..r9 and 8-byte SP alignment.
    Creates bottom spacer FIRST (y=286), then roll_btn LAST (298x60 @ (12, 220)).
    """
    a = ThumbAsm(VA_STUB_DRAWER_BUILD_ROLL)
    a.push([4, 5, 6, 7, 8, 9], lr=True)  # 28 B -> + sub_sp(0x14) = 48 B (8 B aligned)
    a.sub_sp(0x14)
    a.bl(VA_V20_SYNC_SOLO_BTN)

    # 1) Bottom spacer 1x10 @ TOP_LEFT (0, 286) — created FIRST so roll_btn stays child -1!
    a.mov(0, 6); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.movs(1, 1); a.movs(2, 10); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.mov_w_imm(3, 286); a.movs(2, 0); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 2); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)  # non-clickable

    # 2) Roll Call button 298x60 @ TOP_LEFT (12, 220) — LAST child of drawer_scroll!
    a.mov(0, 6); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.mov_w_imm(1, 298); a.movs(2, 60); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 220); a.movs(2, 12); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00242424); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.ldr_lit(0, 0x003A3A3A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_OPA)
    a.movs(1, 10); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.movs(1, 2); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_FLAG)   # CLICKABLE = 2
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_ROLL_BTN | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    # Child 0 label: "Roll Call" centered, stock 24px font, #FFFFFF
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX)
    a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_STOCK_24); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_ROLL_CALL); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)

    a.bl(VA_HELPER_SYNC_ROLL_BTN)

    a.add_sp(0x14)
    a.pop([4, 5, 6, 7, 8, 9], pc=True)
    return a.build()[0]


def build_stub_poll_roll() -> bytes:
    """
    Hooked at 0x080A9C4C (replaces `b.w FN_MAIN_POLL_ORIG`).
    Fast path (zero stack push): if rc_state != 2, tail-calls FN_MAIN_POLL_ORIG.
    Active path:
      - If sys_mode != 3 OR drawer_bg == 0: helper_roll_stop(), tail-call orig.
      - If (u16)(now16 - tick16) < 500: tail-call orig.
      - Else update tick16 = now16:
          * phase == 0: set phase=1; if RAM_GRP_MODE[grp] != 2: FN_TEST_FLASH()
          * phase == 1: grp++; if grp >= 5: helper_roll_stop()
                        else: write grp, phase=0, VA_V20_SET_SOLO(grp+1), helper_sync_roll_btn()
    """
    a = ThumbAsm(VA_STUB_POLL_ROLL)
    # Fast idle path
    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(1, 0, 0)
    a.lsrs_imm(2, 1, RC_STATE_SHIFT)
    a.and_imm(2, 2, 3)
    a.cmp_imm(2, 2)
    a.bcc("fast_exit", "ne")
    a.b("active")
    a.label("fast_exit")
    a.b_w(FN_MAIN_POLL_ORIG)

    # Active path (push {r4-r7, lr} = 20 B -> push {r3-r7, lr} = 24 B, 8 B aligned)
    a.label("active")
    a.push([3, 4, 5, 6, 7], lr=True)
    a.mov(4, 0)                        # r4 = &SRAM_SYS_FLAGS

    # Auto-abort if leaving TX mode or drawer closed
    a.ldr_lit(0, RAM_SYS_MODE); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 3); a.bcc("do_stop", "ne")
    a.ldr_lit(0, SRAM_DRAWER_BG); a.ldr_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("do_stop", "eq")

    # 16-bit wrap-safe elapsed check (>= 500ms)
    a.ldr_lit(0, RAM_TICK_MS); a.ldr_imm(5, 0, 0)
    a.uxth(5, 5)                       # r5 = now16
    a.ldr_lit(6, SRAM_ROLL_TICK16)
    a.ldrh_imm(0, 6, 0)                # r0 = prev16
    a.sub_reg(0, 5, 0)
    a.uxth(0, 0)                       # r0 = dt16
    a.mov_w_imm(1, 500)
    a.cmp_reg(0, 1)
    a.bcc("exit", "lo")

    # Commit new tick16 = now16
    a.strh_imm(5, 6, 0)

    a.ldr_imm(1, 4, 0)                 # r1 = flags
    a.lsrs_imm(5, 1, RC_GRP_SHIFT); a.and_imm(5, 5, 7)    # r5 = grp
    a.lsrs_imm(6, 1, RC_PHASE_SHIFT); a.and_imm(6, 6, 1)  # r6 = phase

    a.cmp_imm(6, 0)
    a.bcc("phase1", "ne")

    # ---- phase 0 -> set phase=1 and fire TEST if group != OFF ----
    a.ldr_lit(2, RC_PHASE_MASK)
    a.orrs_reg(1, 2)
    a.str_imm(1, 4, 0)

    a.cmp_imm(5, 5)
    a.bcc("exit", "hs")
    a.ldr_lit(0, RAM_GRP_MODE)
    a.ldrb_reg(0, 0, 5)
    a.cmp_imm(0, 2)                    # 2 = OFF -> stay OFF, do NOT fire
    a.bcc("exit", "eq")
    a.bl(FN_TEST_FLASH)
    a.b("exit")

    # ---- phase 1 -> next group or stop ----
    a.label("phase1")
    a.adds_imm8(5, 1)                  # grp++
    a.cmp_imm(5, 5)
    a.bcc("do_stop", "hs")

    # Update grp (bits 21..23) and clear phase (bit 24)
    a.ldr_lit(2, RC_GRP_MASK | RC_PHASE_MASK)
    a.bics_reg(1, 2)
    a.lsls_imm(2, 5, RC_GRP_SHIFT)
    a.orrs_reg(1, 2)
    a.str_imm(1, 4, 0)

    # Solo (grp + 1) & update label ("Roll:X")
    a.adds_imm3(0, 5, 1)
    a.bl(VA_V20_SET_SOLO)
    a.bl(VA_HELPER_SYNC_ROLL_BTN)
    a.b("exit")

    a.label("do_stop")
    a.bl(VA_HELPER_ROLL_STOP)

    a.label("exit")
    a.pop([3, 4, 5, 6, 7], lr=True)
    a.b_w(FN_MAIN_POLL_ORIG)
    return a.build()[0]


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    orig = open(SRC_ORIG_BIN, "rb").read()
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5, "Original MD5 mismatch!"
    src = open(SRC_V20B_BIN, "rb").read()
    assert len(src) == TOTAL_SIZE
    assert hashlib.md5(src[:BODY_SIZE]).hexdigest() == V20B_BODY_MD5, "Base v2.0_beep MD5 mismatch!"

    buf = bytearray(src)
    report = [
        "Godox iT32 V1.18 Patch Report — Stage 6: v2.0_rollcall",
        f"Base: beta/v2.0_beep/iT32_V1.18.bin (Body MD5: {V20B_BODY_MD5})",
    ]

    def put_free(va: int, data: bytes, desc: str):
        assert 0x080AA500 <= va and va + len(data) <= 0x080AB000, f"{desc} out of budget!"
        off = va - FLASH_BASE
        assert buf[off:off + len(data)] == b"\xFF" * len(data), f"{desc}: not 0xFF at 0x{va:08x}"
        buf[off:off + len(data)] = data
        report.append(f"  VA 0x{va:08x} ({len(data):4d}B) {desc}")

    def put_patch(va: int, old_hex: str, new_b: bytes, desc: str):
        off = va - FLASH_BASE
        old_b = bytes.fromhex(old_hex)
        assert len(old_b) == len(new_b), f"{desc}: length mismatch"
        cur = bytes(buf[off:off + len(old_b)])
        assert cur == old_b, f"{desc} @ 0x{va:08x}: expected {old_hex}, got {cur.hex()}"
        buf[off:off + len(new_b)] = new_b
        report.append(f"  VA 0x{va:08x} ({len(new_b):2d}B) {desc}: {old_b.hex()} -> {new_b.hex()}")

    # 1. String tables (fixed 8-byte stride)
    s_call = b"Roll Call\x00\x00\x00"
    assert len(s_call) == 12
    s_canon = b"".join(s.ljust(8, b"\x00") for s in [b"Roll:A", b"Roll:B", b"Roll:C", b"Roll:D", b"Roll:E"])
    s_other = b"".join(s.ljust(8, b"\x00") for s in [b"Roll:M", b"Roll:A", b"Roll:B", b"Roll:C", b"Roll:D"])
    put_free(VA_STR_ROLL_CALL, s_call, "STR_ROLL_CALL")
    put_free(VA_STR_ROLL_CANON, s_canon, "STR_ROLL_CANON[5]")
    put_free(VA_STR_ROLL_OTHER, s_other, "STR_ROLL_OTHER[5]")

    # 2. Helpers, callback, drawer build hook & poll state machine
    put_free(VA_HELPER_SYNC_ROLL_BTN, build_helper_sync_roll_btn(), "HELPER_SYNC_ROLL_BTN")
    put_free(VA_HELPER_ROLL_STOP, build_helper_roll_stop(), "HELPER_ROLL_STOP")
    put_free(VA_CB_ROLL_BTN, build_cb_roll_btn(), "CB_ROLL_BTN")
    put_free(VA_STUB_DRAWER_BUILD_ROLL, build_stub_drawer_build_roll(), "STUB_DRAWER_BUILD_ROLL")
    put_free(VA_STUB_POLL_ROLL, build_stub_poll_roll(), "STUB_POLL_ROLL")

    # 3. Hooks
    put_patch(0x080A7B7C, "fff7c0fb", enc_bl(0x080A7B7C, VA_STUB_DRAWER_BUILD_ROLL), "Drawer build Row 4 Roll Call")
    put_patch(0x080A9C4C, "7df7c0bb", enc_bw(0x080A9C4C, VA_STUB_POLL_ROLL), "Main poll Roll Call state machine")

    # Safety assertions
    assert struct.unpack_from("<I", buf, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78, "Boot SRAM ceiling changed!"
    assert buf[:0x280] == orig[:0x280], "Vector table modified!"
    assert buf[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "IGBT LUT modified!"
    assert buf[0x0A0000:BODY_SIZE] == src[0x0A0000:BODY_SIZE], "X5 sub-firmwares changed vs v2.0_beep!"
    assert buf[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:], "Footer metadata modified!"

    # Recompute Body MD5
    body_md5_raw = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_raw
    body_md5 = body_md5_raw.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    diff_vs_v20b = sum(1 for a, b in zip(src[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    p_end = 0x080ABFFF - FLASH_BASE
    while p_end >= (0x080AA500 - FLASH_BASE) and buf[p_end] == 0xFF:
        p_end -= 1
    free_start = FLASH_BASE + p_end + 1
    free_bytes = (0x080ABFFF - FLASH_BASE) - p_end

    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    report.append(f"Diff vs v2.0_beep: {diff_vs_v20b} B | Diff vs stock: {diff_vs_orig} B")
    report.append(f"Free Flash after Stage 6: 0x{free_start:08X}..0x080ABFFF ({free_bytes} B)")
    report.append(f"Body MD5: {body_md5}")
    report.append(f"Full MD5: {full_md5}")
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    print("\n".join(report))


if __name__ == "__main__":
    main()
