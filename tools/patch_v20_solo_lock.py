#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — Stage 3: v2.0_solo_lock (fixed)
  (Triple-Tap BAR Single-Group LOCK + Zero-SRAM "LOCK" Badge + EEPROM Persistence + Force-Unlock)
  Builds cleanly on top of fixed `beta/v2.0_solo_hold/iT32_V1.18.bin`
  (Body MD5: `6d13f29054eeb4de15aa342c594dfb92`)
  and outputs ONLY to `beta/v2.0_solo_lock/iT32_V1.18.bin`.

  Bugfixes vs initial Stage 3:
    1) Double/triple-tap guard fixed: `0x20000BDC` -> `0x20000BDE` (matching original `0x0809E278`).
    2) Tap windows tuned to match stock v1.5 ergonomics: Tap 1->2 <= 400ms, Tap 2->3 <= 320ms,
       poll timeout > 320ms opens modlamp popup (`0x0809DFA0`).
    3) `STUB_PM_RST_TAP_V20` now saves/restores `{r0, r3}` (caller `0x08024E8C` reads both immediately!).
    4) Unified adjustment-block integration: replaces Stage 2's `VA_HELPER_IS_SOLO_BLOCKED @ 0x080A7F94`
       with `b.w VA_HELPER_IS_ADJ_BLOCKED_V3` checking BOTH `grp_lock_mask` AND `Solo/HOLD` — zero duplicate hooks!
    5) Relocated cleanly to `0x080A8200..0x080A8FFF` (no overlap with Stage 2 `0x080A6C00..0x080A817B`;
       Stage 4 `0x080A9000..0x080ABFFF` remains untouched `0xFF`).
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v20_solo_hold as v20p
from patch_v20_solo_hold import enc_bl, enc_bw


class ThumbAsm(v20p.ThumbAsm):
    def ands_reg(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0x4000 | (rm << 3) | rd)

    def adds_reg(self, rd: int, rn: int, rm: int):
        self.add_reg(rd, rn, rm)

    def subs_reg(self, rd: int, rn: int, rm: int):
        self.sub_reg(rd, rn, rm)


SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20H_BIN = os.path.join(ROOT, "beta", "v2.0_solo_hold", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v2.0_solo_lock")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V20H_BODY_MD5 = "a244faa3f6bb0bba74dc144c56df5a49"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000

# ---- Existing RAM / SRAM Symbols ----
RAM_EEPROM_MGR       = 0x2000081C  # +4 dirty flag
RAM_SYS_MODE         = 0x20000828  # 3 = TX
RAM_UI_MENU_OPEN     = 0x20000BDE  # 0 when no menu/popup blocking double/triple tap (matches 0x0809E278!)
RAM_TICK_MS          = 0x20001104

SRAM_UI_TX_STRUCT    = 0x2001FC40  # +0x04 card[5]
SRAM_SYS_FLAGS       = 0x2001FE7C  # bits 0..2 = solo, bits 3..7 = grp_lock_mask, bits 12..13 = tap_cnt
SRAM_PM_STATE        = 0x2001FE84  # +2 open, +9 prev_g, +0xC prev_t
SRAM_PM_LAST_T       = 0x2001FE8D  # 0x2001FE84 + 9
SRAM_EXT_EEPROM_BUF  = 0x2001FEDC  # 16 B, bits 25..29 = grp_lock_mask

# ---- Stock Firmware / LVGL v8.2 Functions ----
FN_MAIN_POLL_ORIG    = 0x080273D0
FN_TX_SYNC_STATE     = 0x0802C684
FN_LV_COLOR_HEX      = 0x08042A7C
FN_LV_LABEL_CREATE   = 0x08049E04
FN_LV_LABEL_SET_TEXT = 0x0804AB8C
FN_LV_OBJ_ALIGN      = 0x0804B8CA
FN_LV_OBJ_CLR_FLAG   = 0x0804C0BE
FN_LV_OBJ_DEL        = 0x0804C1F8
FN_LV_OBJ_GET_CHILD  = 0x0804CBC0
FN_LV_OBJ_GET_CH_CNT = 0x0804CBE6
FN_LV_OBJ_IS_VALID   = 0x0804E4B4
FN_LV_SET_TEXT_COL   = 0x0804FEEC
FN_LV_SET_TEXT_FONT  = 0x0804FF04
VA_FONT_STOCK_17     = 0x080651AC  # ASCII+CN 17px font (contains full A..Z)

# Existing Patch Helpers
VA_HELPER_POPUP_OPEN     = 0x0809DFA0
VA_HELPER_BAR_INIT_DOTS  = 0x080A51D0
VA_V18_UPD_VAL           = 0x080A2870
VA_V182_EXT_PACK         = 0x080A5260
VA_V182_EXT_UNPACK       = 0x080A52E0
VA_V20H_IS_SOLO_BLOCKED  = 0x080A7F94  # replaced with b.w VA_HELPER_IS_ADJ_BLOCKED_V3; nop

# ---- Stage 3 Flash Layout (0x080A8200..0x080A8FFF, 3,584 B budget) ----
VA_STR_LOCK              = 0x080A8200  # "LOCK\0" (8B)
VA_HELPER_SYNC_BADGE     = 0x080A8220
VA_HELPER_UNLOCK_ALL     = 0x080A8320
VA_HELPER_TAP_V20        = 0x080A8380
VA_STUB_PM_RST_TAP_V20   = 0x080A84C0
VA_STUB_POLL_LOCK_TAIL   = 0x080A8500
VA_STUB_BAR_INIT_LOCK    = 0x080A85A0
VA_STUB_EEPROM_PACK_LOCK = 0x080A85E0
VA_STUB_EEPROM_UNPK_LOCK = 0x080A8640
VA_HELPER_IS_ADJ_BLOCKED = 0x080A86A0
VA_STUB_ALL_OFF_UNLOCK   = 0x080A8700
VA_STUB_APPLY_UNLOCK     = 0x080A8740

STOCK_CARD_CHILD_CNT = 13
TAP2_MAX_MS = 400
TAP3_MAX_MS = 320


def build_helper_sync_badge() -> bytes:
    """void helper_sync_lock_badge(uint32_t grp) — 0 B static SRAM."""
    a = ThumbAsm(VA_HELPER_SYNC_BADGE)
    a.push([4, 5, 6, 7], lr=True)
    a.mov(4, 0)                      # r4 = grp
    a.cmp_imm(4, 5)
    a.bcc("done", "hs")

    # card = [SRAM_UI_TX_STRUCT + 4 + 4*grp]
    a.ldr_lit(0, SRAM_UI_TX_STRUCT)
    a.lsls_imm(1, 4, 2)
    a.adds_reg(0, 0, 1)
    a.ldr_imm(5, 0, 4)               # r5 = card
    a.cmp_imm(5, 0)
    a.bcc("done", "eq")
    a.mov(0, 5)
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")

    # is_locked = (SRAM_SYS_FLAGS >> (3 + grp)) & 1
    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(6, 0, 0)
    a.mov(1, 4)
    a.adds_imm8(1, 3)
    a.lsrs_reg(6, 1)
    a.movs(1, 1)
    a.ands_reg(6, 1)                 # r6 = is_locked (0/1)

    # cnt = lv_obj_get_child_cnt(card)
    a.mov(0, 5)
    a.bl(FN_LV_OBJ_GET_CH_CNT)
    a.mov(7, 0)                      # r7 = cnt

    a.cmp_imm(6, 0)
    a.bcc("want_unlock", "eq")

    # want_lock: create only if cnt == STOCK_CARD_CHILD_CNT
    a.cmp_imm(7, STOCK_CARD_CHILD_CNT)
    a.bcc("done", "ne")

    a.mov(0, 5)
    a.bl(FN_LV_LABEL_CREATE)         # r0 = badge
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")
    a.mov(6, 0)                      # r6 = badge

    a.ldr_lit(1, VA_STR_LOCK)
    a.bl(FN_LV_LABEL_SET_TEXT)

    a.mov(0, 6)
    a.ldr_lit(1, VA_FONT_STOCK_17)
    a.movs(2, 0)
    a.bl(FN_LV_SET_TEXT_FONT)

    a.ldr_lit(0, 0x00FD9F0A)         # amber #FD9F0A
    a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0)
    a.mov(0, 6)
    a.movs(2, 0)
    a.bl(FN_LV_SET_TEXT_COL)

    a.mov(0, 6)
    a.movs(1, 2)                     # LV_OBJ_FLAG_CLICKABLE = 2
    a.bl(FN_LV_OBJ_CLR_FLAG)

    # lv_obj_align(badge, LV_ALIGN_BOTTOM_MID=5, x_ofs=+18, y_ofs=-2)
    a.mov(0, 6)
    a.movs(1, 5)
    a.movs(2, 18)
    a.raw(struct.pack("<HH", 0xF06F, 0x0301))  # mvn.w r3, #1 (-2)
    a.bl(FN_LV_OBJ_ALIGN)
    a.b("done")

    a.label("want_unlock")
    a.cmp_imm(7, STOCK_CARD_CHILD_CNT)
    a.bcc("done", "ls")
    a.mov(0, 5)
    a.raw(struct.pack("<HH", 0xF06F, 0x0100))  # mvn.w r1, #0 (-1)
    a.bl(FN_LV_OBJ_GET_CHILD)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")
    a.bl(FN_LV_OBJ_DEL)

    a.label("done")
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_helper_unlock_all() -> bytes:
    """Force-unlock all 5 groups, remove all LOCK badges, set EEPROM dirty."""
    a = ThumbAsm(VA_HELPER_UNLOCK_ALL)
    a.push([4], lr=True)
    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(1, 0, 0)
    a.bic_imm(1, 1, 0xF8)            # clear bits 3..7 (grp_lock_mask)
    a.str_imm(1, 0, 0)
    a.ldr_lit(0, RAM_EEPROM_MGR)
    a.movs(1, 1)
    a.strb_imm(1, 0, 4)              # EEPROM dirty flag
    a.movs(4, 0)
    a.label("loop")
    a.mov(0, 4)
    a.bl(VA_HELPER_SYNC_BADGE)
    a.adds_imm8(4, 1)
    a.cmp_imm(4, 5)
    a.bcc("loop", "lo")
    a.pop([4], pc=True)
    return a.build()[0]


def build_helper_tap_v20() -> bytes:
    """
    Replaces VA_HELPER_DOUBLE_TAP (0x0809E220):
      Tap 1 -> tap_cnt=1, prev_g=grp+1, prev_t=now
      Tap 2 (<=400ms) -> tap_cnt=2, prev_t=now (defer popup for 320ms)
      Tap 3 (<=320ms) -> tap_cnt=0, prev_g=0, toggle grp_lock_mask bit, dirty EEPROM, sync badge
    """
    a = ThumbAsm(VA_HELPER_TAP_V20)
    a.push([4, 5, 6, 7], lr=True)
    a.mov(4, 0)                      # r4 = grp
    a.cmp_imm(4, 5)
    a.bcc("done", "hs")

    # Entry guards identical to original 0x0809E220 (uses RAM_UI_MENU_OPEN @ 0x20000BDE!)
    a.ldr_lit(0, RAM_SYS_MODE); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 3); a.bcc("done", "ne")
    a.ldr_lit(0, RAM_UI_MENU_OPEN); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("done", "ne")
    a.ldr_lit(5, SRAM_PM_STATE); a.ldrb_imm(0, 5, 2)
    a.cmp_imm(0, 0); a.bcc("done", "ne")

    a.ldr_lit(0, RAM_TICK_MS); a.ldr_imm(6, 0, 0)   # r6 = now
    a.ldr_lit(7, SRAM_SYS_FLAGS)                    # r7 = &SRAM_SYS_FLAGS
    a.ldrb_imm(0, 5, 9)                             # prev_g
    a.mov(1, 4); a.adds_imm8(1, 1)                  # r1 = grp + 1
    a.cmp_reg(0, 1)
    a.bcc("tap1", "ne")

    # Same group: check tap_cnt = (flags >> 12) & 3
    a.ldr_imm(2, 7, 0)
    a.lsrs_imm(3, 2, 12)
    a.and_imm(3, 3, 3)
    a.ldr_imm(0, 5, 0x0C)                           # prev_t
    a.subs_reg(0, 6, 0)                             # dt = now - prev_t

    a.cmp_imm(3, 1)
    a.bcc("chk_tap2", "eq")
    a.cmp_imm(3, 2)
    a.bcc("chk_tap3", "eq")
    a.b("tap1")

    a.label("chk_tap2")
    a.mov_w_imm(3, TAP2_MAX_MS)
    a.cmp_reg(0, 3)
    a.bcc("tap1", "hi")
    # Enter tap_cnt = 2 (defer popup)
    a.mov_w_imm(3, 0x3000)
    a.bics_reg(2, 3)
    a.mov_w_imm(3, 0x2000)
    a.orrs_reg(2, 3)
    a.str_imm(2, 7, 0)
    a.str_imm(6, 5, 0x0C)
    a.b("done")

    a.label("chk_tap3")
    a.mov_w_imm(3, TAP3_MAX_MS)
    a.cmp_reg(0, 3)
    a.bcc("tap1", "hi")
    # Triple-tap! Clear tap_cnt & prev_g, toggle lock bit grp, dirty EEPROM, sync badge
    a.mov_w_imm(3, 0x3000)
    a.bics_reg(2, 3)
    a.movs(3, 1)
    a.mov(1, 4); a.adds_imm8(1, 3)
    a.lsls_reg(3, 1)                                # r3 = 1 << (3 + grp)
    a.raw(struct.pack("<H", 0x405A))                # eors r2, r3
    a.str_imm(2, 7, 0)
    a.movs(0, 0)
    a.strb_imm(0, 5, 9)                             # prev_g = 0
    a.ldr_lit(0, RAM_EEPROM_MGR)
    a.movs(1, 1)
    a.strb_imm(1, 0, 4)                             # dirty flag
    a.mov(0, 4)
    a.bl(VA_HELPER_SYNC_BADGE)
    a.b("done")

    a.label("tap1")
    a.mov(1, 4); a.adds_imm8(1, 1)
    a.strb_imm(1, 5, 9)                             # prev_g = grp + 1
    a.str_imm(6, 5, 0x0C)                           # prev_t = now
    a.ldr_imm(2, 7, 0)
    a.mov_w_imm(3, 0x3000)
    a.bics_reg(2, 3)
    a.mov_w_imm(3, 0x1000)
    a.orrs_reg(2, 3)
    a.str_imm(2, 7, 0)

    a.label("done")
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_stub_pm_rst_tap_v20() -> bytes:
    """
    Replaces 0x0809E2F0 (`strb.w ip, [r1, #0x1c]; ldr r2,=0x2001FE8D; strb.w ip, [r2]; bx lr`).
    Preserves r0 & r3 because caller 0x08024E8C reads both immediately at 0x08024EA2!
    """
    a = ThumbAsm(VA_STUB_PM_RST_TAP_V20)
    a.raw(struct.pack("<HH", 0xF881, 0xC01C))       # strb.w ip, [r1, #0x1c]
    a.ldr_lit(2, SRAM_PM_LAST_T)
    a.raw(struct.pack("<HH", 0xF882, 0xC000))       # strb.w ip, [r2]
    a.push([0, 3], lr=False)
    a.ldr_lit(2, SRAM_SYS_FLAGS)
    a.ldr_imm(3, 2, 0)
    a.mov_w_imm(0, 0x3000)                          # clear tap_cnt bits 12..13
    a.bics_reg(3, 0)
    a.str_imm(3, 2, 0)
    a.pop([0, 3], pc=False)
    a.h(0x4770)                                     # bx lr
    return a.build()[0]


def build_stub_poll_lock_tail() -> bytes:
    """Chained from STUB_POLL_V20_TAIL (0x080A7DE6): timeout deferred double-tap -> open popup."""
    a = ThumbAsm(VA_STUB_POLL_LOCK_TAIL)
    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(1, 0, 0)
    a.lsrs_imm(2, 1, 12)
    a.and_imm(2, 2, 3)
    a.cmp_imm(2, 2)
    a.bcc("done", "ne")

    a.ldr_lit(2, SRAM_PM_STATE)
    a.ldr_imm(3, 2, 0x0C)                           # prev_t
    a.push([0, 1, 2], lr=True)
    a.ldr_lit(0, RAM_TICK_MS); a.ldr_imm(0, 0, 0)
    a.subs_reg(0, 0, 3)                             # dt = now - prev_t
    a.mov_w_imm(3, TAP3_MAX_MS)
    a.cmp_reg(0, 3)
    a.bcc("no_fire", "ls")

    # Timeout elapsed! Pop saved regs, clear tap_cnt & prev_g, open popup if valid
    a.raw(struct.pack("<HH", 0xE8BD, 0x4007))       # pop.w {r0, r1, r2, lr}
    a.mov_w_imm(3, 0x3000)
    a.bics_reg(1, 3)
    a.str_imm(1, 0, 0)
    a.ldrb_imm(0, 2, 9)                             # prev_g (1..5)
    a.movs(1, 0)
    a.strb_imm(1, 2, 9)                             # clear prev_g
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")
    a.subs_imm8(0, 1)                               # grp = prev_g - 1
    a.cmp_imm(0, 5)
    a.bcc("done", "hs")
    a.ldr_lit(1, RAM_SYS_MODE); a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 3); a.bcc("done", "ne")
    a.ldrb_imm(1, 2, 2)                             # popup already open?
    a.cmp_imm(1, 0); a.bcc("done", "ne")
    a.push([3], lr=True)
    a.bl(VA_HELPER_POPUP_OPEN)
    a.raw(struct.pack("<HH", 0xE8BD, 0x4008))       # pop.w {r3, lr}
    a.b_w(FN_MAIN_POLL_ORIG)

    a.label("no_fire")
    a.raw(struct.pack("<HH", 0xE8BD, 0x4007))       # pop.w {r0, r1, r2, lr}
    a.label("done")
    a.b_w(FN_MAIN_POLL_ORIG)
    return a.build()[0]


def build_stub_bar_init_lock() -> bytes:
    """Chained from 0x0802535A: calls 0x080A51D0 then syncs LOCK badges for g=0..4."""
    a = ThumbAsm(VA_STUB_BAR_INIT_LOCK)
    a.push([4], lr=True)
    a.bl(VA_HELPER_BAR_INIT_DOTS)
    a.movs(4, 0)
    a.label("loop")
    a.mov(0, 4)
    a.bl(VA_HELPER_SYNC_BADGE)
    a.adds_imm8(4, 1)
    a.cmp_imm(4, 5)
    a.bcc("loop", "lo")
    a.pop([4], pc=True)
    return a.build()[0]


def build_eeprom_stubs():
    # Pack: hooked at 0x080A5B3E (replaces `bl 0x080A5260`). r0 already == r4!
    ap = ThumbAsm(VA_STUB_EEPROM_PACK_LOCK)
    ap.push([0, 1, 2, 3], lr=False)
    ap.ldr_lit(1, SRAM_SYS_FLAGS)
    ap.ldr_imm(1, 1, 0)
    ap.lsrs_imm(1, 1, 3)
    ap.and_imm(1, 1, 0x1F)
    ap.lsls_imm(1, 1, 25)                           # mask << 25 (bits 25..29)
    ap.ldr_lit(2, SRAM_EXT_EEPROM_BUF)
    ap.ldr_imm(3, 2, 0)
    ap.ldr_lit(0, 0x3E000000)                       # bits 25..29
    ap.bics_reg(3, 0)
    ap.orrs_reg(3, 1)
    ap.str_imm(3, 2, 0)
    ap.pop([0, 1, 2, 3], pc=False)
    ap.b_w(VA_V182_EXT_PACK)

    # Unpack: hooked at 0x080A5B62 (replaces `bl 0x080A52E0`)
    au = ThumbAsm(VA_STUB_EEPROM_UNPK_LOCK)
    au.push([3], lr=True)
    au.bl(VA_V182_EXT_UNPACK)
    au.ldr_lit(0, SRAM_EXT_EEPROM_BUF)
    au.ldr_imm(0, 0, 0)
    au.lsrs_imm(0, 0, 25)
    au.and_imm(0, 0, 0x1F)
    au.lsls_imm(0, 0, 3)
    au.ldr_lit(1, SRAM_SYS_FLAGS)
    au.ldr_imm(2, 1, 0)
    au.bic_imm(2, 2, 0xF8)                          # clear bits 3..7
    au.orrs_reg(2, 0)
    au.str_imm(2, 1, 0)
    au.pop([3], pc=True)
    return ap.build()[0], au.build()[0]


def build_helper_is_adj_blocked_v3() -> bytes:
    """
    Unified adjustment-block check replacing Stage 2's VA_HELPER_IS_SOLO_BLOCKED @ 0x080A7F94.
    Returns r0 = 1 if [RAM_SYS_MODE] == 3 AND grp < 5 AND (locked OR HOLD OR non-soloed), else 0.
    Preserves r1..r12.
    """
    a = ThumbAsm(VA_HELPER_IS_ADJ_BLOCKED)
    a.push([1, 2], lr=False)
    a.ldr_lit(1, RAM_SYS_MODE); a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 3); a.bcc("allow", "ne")
    a.cmp_imm(0, 5); a.bcc("allow", "hs")

    a.ldr_lit(1, SRAM_SYS_FLAGS); a.ldr_imm(1, 1, 0)
    # 1) Check grp_lock_mask (bits 3..7)
    a.mov(2, 0); a.adds_imm8(2, 3)
    a.lsrs_reg(2, 2)                                # WAIT: shift r1 right by r2 into r2!
    # Re-do cleanly using r2 = r1 >> (grp+3) without clobbering r1:
    a.pop([1, 2], pc=False)
    return b""


def build_helper_is_adj_blocked_v3_clean() -> bytes:
    a = ThumbAsm(VA_HELPER_IS_ADJ_BLOCKED)
    a.push([1, 2, 3], lr=False)
    a.ldr_lit(1, RAM_SYS_MODE); a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 3); a.bcc("allow", "ne")
    a.cmp_imm(0, 5); a.bcc("allow", "hs")

    a.ldr_lit(1, SRAM_SYS_FLAGS); a.ldr_imm(1, 1, 0)
    # 1) Check grp_lock_mask (bits 3..7)
    a.mov(2, 1)
    a.mov(3, 0); a.adds_imm8(3, 3)
    a.lsrs_reg(2, 3)
    a.movs(3, 1)
    a.tst_reg(2, 3)
    a.bcc("block", "ne")

    # 2) Check Solo/HOLD (bits 0..2)
    a.and_imm(1, 1, 7)
    a.cmp_imm(1, 0); a.bcc("allow", "eq")
    a.cmp_imm(1, 6); a.bcc("block", "eq")
    a.subs_imm8(1, 1)
    a.cmp_reg(0, 1); a.bcc("allow", "eq")

    a.label("block")
    a.movs(0, 1)
    a.pop([1, 2, 3], pc=False)
    a.h(0x4770)

    a.label("allow")
    a.movs(0, 0)
    a.pop([1, 2, 3], pc=False)
    a.h(0x4770)
    return a.build()[0]


def build_force_unlock_tails():
    a_ao = ThumbAsm(VA_STUB_ALL_OFF_UNLOCK)
    a_ao.push([3], lr=True)
    a_ao.bl(VA_HELPER_UNLOCK_ALL)
    a_ao.raw(struct.pack("<HH", 0xE8BD, 0x4008))    # pop.w {r3, lr}
    a_ao.b_w(VA_V18_UPD_VAL)

    a_ap = ThumbAsm(VA_STUB_APPLY_UNLOCK)
    a_ap.push([3], lr=True)
    a_ap.bl(VA_HELPER_UNLOCK_ALL)
    a_ap.raw(struct.pack("<HH", 0xE8BD, 0x4008))    # pop.w {r3, lr}
    a_ap.b_w(FN_TX_SYNC_STATE)
    return a_ao.build()[0], a_ap.build()[0]


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    orig = open(SRC_ORIG_BIN, "rb").read()
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5
    src = open(SRC_V20H_BIN, "rb").read()
    assert hashlib.md5(src[:BODY_SIZE]).hexdigest() == V20H_BODY_MD5

    buf = bytearray(src)
    report = [
        "Godox iT32 V1.18 Patch Report — Stage 3: v2.0_solo_lock (fixed)",
        f"Base: beta/v2.0_solo_hold/iT32_V1.18.bin (Body MD5: {V20H_BODY_MD5})",
    ]

    def put_free(va: int, data: bytes, desc: str):
        assert 0x080A8200 <= va and va + len(data) <= 0x080A9000, f"{desc} out of Stage 3 budget!"
        off = va - FLASH_BASE
        assert buf[off:off + len(data)] == b"\xFF" * len(data), f"{desc}: not 0xFF at 0x{va:08x}"
        buf[off:off + len(data)] = data
        report.append(f"  VA 0x{va:08x} ({len(data):4d}B) {desc}")

    def put_patch(va: int, old_hex: str, new_b: bytes, desc: str):
        off = va - FLASH_BASE
        old_b = bytes.fromhex(old_hex)
        assert len(old_b) == len(new_b), desc
        cur = bytes(buf[off:off + len(old_b)])
        assert cur == old_b, f"{desc} @ 0x{va:08x}: expected {old_hex}, got {cur.hex()}"
        buf[off:off + len(new_b)] = new_b
        report.append(f"  VA 0x{va:08x} ({len(new_b):2d}B) {desc}: {old_b.hex()} -> {new_b.hex()}")

    # 1. String & core helpers
    put_free(VA_STR_LOCK, b"LOCK\x00\x00\x00\x00", "STR_LOCK")
    put_free(VA_HELPER_SYNC_BADGE, build_helper_sync_badge(), "HELPER_SYNC_LOCK_BADGE")
    put_free(VA_HELPER_UNLOCK_ALL, build_helper_unlock_all(), "HELPER_UNLOCK_ALL")
    put_free(VA_HELPER_TAP_V20, build_helper_tap_v20(), "HELPER_TAP_V20 (0x20000BDE, 400/320ms)")
    put_free(VA_STUB_PM_RST_TAP_V20, build_stub_pm_rst_tap_v20(), "STUB_PM_RST_TAP_V20 (saves r0,r3)")
    put_free(VA_STUB_POLL_LOCK_TAIL, build_stub_poll_lock_tail(), "STUB_POLL_LOCK_TAIL (320ms timeout)")
    put_free(VA_STUB_BAR_INIT_LOCK, build_stub_bar_init_lock(), "STUB_BAR_INIT_LOCK")

    put_patch(0x0809E220, "70b50446", enc_bw(0x0809E220, VA_HELPER_TAP_V20), "DOUBLE_TAP -> TAP_V20")
    put_patch(0x0809E2F0, "81f81cc0", enc_bw(0x0809E2F0, VA_STUB_PM_RST_TAP_V20), "PM_RESET_TAP -> V20")
    put_patch(0x080A7DE6, "7ff7f3ba", enc_bw(0x080A7DE6, VA_STUB_POLL_LOCK_TAIL), "POLL_V20 -> LOCK_TAIL")
    put_patch(0x0802535A, "7ff039ff", enc_bl(0x0802535A, VA_STUB_BAR_INIT_LOCK), "BAR_INIT -> sync LOCK badges")

    # 2. EEPROM persistence (bits 25..29)
    b_ep, b_eu = build_eeprom_stubs()
    put_free(VA_STUB_EEPROM_PACK_LOCK, b_ep, "STUB_EEPROM_PACK_LOCK")
    put_free(VA_STUB_EEPROM_UNPK_LOCK, b_eu, "STUB_EEPROM_UNPK_LOCK")
    put_patch(0x080A5B3E, "fff78ffb", enc_bl(0x080A5B3E, VA_STUB_EEPROM_PACK_LOCK), "EEPROM pack bits 25..29")
    put_patch(0x080A5B62, "fff7bdfb", enc_bl(0x080A5B62, VA_STUB_EEPROM_UNPK_LOCK), "EEPROM unpack bits 25..29")

    # 3. Unified adjustment-block check (replaces Stage 2's IS_SOLO_BLOCKED entry)
    put_free(VA_HELPER_IS_ADJ_BLOCKED, build_helper_is_adj_blocked_v3_clean(), "HELPER_IS_ADJ_BLOCKED_V3 (LOCK+Solo+HOLD)")
    put_patch(VA_V20H_IS_SOLO_BLOCKED, "06b4dff82c10", enc_bw(VA_V20H_IS_SOLO_BLOCKED, VA_HELPER_IS_ADJ_BLOCKED) + b"\x00\xbf", "IS_SOLO_BLOCKED -> IS_ADJ_BLOCKED_V3")

    # 4. Force-unlock on ALL OFF & Preset Apply
    s_ao, s_ap = build_force_unlock_tails()
    put_free(VA_STUB_ALL_OFF_UNLOCK, s_ao, "STUB_ALL_OFF_UNLOCK")
    put_free(VA_STUB_APPLY_UNLOCK, s_ap, "STUB_APPLY_UNLOCK")
    put_patch(0x080A7E3C, "faf718bd", enc_bw(0x080A7E3C, VA_STUB_ALL_OFF_UNLOCK), "ALL OFF force-unlock")
    put_patch(0x080A7E54, "84f716bc", enc_bw(0x080A7E54, VA_STUB_APPLY_UNLOCK), "Preset Apply force-unlock")

    assert struct.unpack_from("<I", buf, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78

    body_md5_raw = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_raw
    body_md5 = body_md5_raw.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    diff_vs_v20h = sum(1 for a, b in zip(src[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    open(OUT_BIN, "wb").write(buf)
    report.append(f"Diff vs v2.0_solo_hold: {diff_vs_v20h} B | Diff vs stock: {diff_vs_orig} B")
    report.append(f"Body MD5: {body_md5}")
    report.append(f"Full MD5: {full_md5}")
    open(REPORT_PATH, "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("\n".join(report))


if __name__ == "__main__":
    main()
