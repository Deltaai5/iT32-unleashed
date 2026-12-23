#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — Stage 4: v2.0_full
  (Top-Bar Shutter Snapshot Undo/Redo [All 6 Params] + Complete 0x080230F8 HOLD Gate)
  Builds cleanly on top of `beta/v2.0_solo_lock/iT32_V1.18.bin`
  and outputs ONLY to `beta/v2.0_full/iT32_V1.18.bin`.

  Key changes (boot SRAM ceiling `0x0809D11C == 0x2001FF78` UNCHANGED, all 7 X5 sub-firmwares
  0 B diff vs Stage 3, Flash budget 0x080A9000..0x080AA7FF):
    1) Custom 2-glyph 4bpp Icon Font (`VA_FONT_UNDO_ICON`):
       - `U+E692`: stock 25x21 curved back/undo arrow (from `0x080877BC`).
       - `U+E693`: exact horizontal mirror of `U+E692` (redo arrow).
       - Normalized `adv_w=25*16=400`, `ofs_x=0, ofs_y=0`, `line_height=21, base_line=0` for crisp centering.
    2) Complete `0x080230F8` (`rf_send_d5`) Prologue Hook:
       - In TX + HOLD (`solo_state==6`): returns immediately (blocks ALL `TEST` `0x09` and shutter `0x19`).
       - In TX + `r0==0x19` (formal shutter fire only; `0x09` TEST flash ignored): sets `shutter_pending` (bit 10).
    3) All-Parameter Snapshot Capture/Restore (5 groups x 3B = 15B + 1B spare = 16B per slot):
       - Slot 0 (`SRAM_UNDO_SLOT0 = 0x2001FC30`, 16B): prev_shot / undo target.
       - Slot 1 (`SRAM_UNDO_SLOT1 = 0x2001FEEC`, 16B): last_shot / redo target.
       - `b0 = (m_pwr & 0x7F) | ((mod_on & 1) << 7)`
       - `b1 = (fec_idx & 0x1F) | ((mode & 3) << 5)`
       - `b2 = (zoom & 0x0F) | ((mod_bright & 0x0F) << 4)`
       - Restore updates ALL 6 parameter families, handles Canon/non-Canon Group E TTL guard,
         clamps M power via `0x080A4500`, sends RF `0xD3`/`0xD1`/`0xB2`, invalidates RF mode/pwr shadows,
         updates local modlamp (`g==0 && brand!=1`), resets `solo_state=0`, marks EEPROM dirty, refreshes UI.
    4) Symmetric 2-Slot Undo/Redo State Machine:
       - Handles BOTH post-shot Undo back to `n`-th shot AND pre-shot Undo of unsaved tweaks back to last shot.
       - Burst deduplication (`cur == Slot1` does not overwrite `Slot0`).
    5) Lazy Top-Bar Button (`SRAM_UNDO_BTN = 0x2001FF04`, 4B):
       - Zero widgets allocated before first shutter (`undo_valid == 0`).
       - `32x22 px @ TOP_LEFT(122, 2)`, transparent bg, `selector=0`, cleared in `STUB_BAR_PRE_CLR_V20`.
       - Icon white (`U+E692`) in Undo mode, amber `#FFAA00` (`U+E693`) in Redo mode.
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v20_solo_lock as v20l
from patch_v20_solo_lock import ThumbAsm, enc_bl, enc_bw

SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20L_BIN = os.path.join(ROOT, "beta", "v2.0_solo_lock", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v2.0_full")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V20L_BODY_MD5 = "b6ea1d46ace014708033ccc044a7774b"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000

# ---- SRAM (all inside reclaimed v1.9 space; ceiling 0x0809D11C == 0x2001FF78 UNCHANGED) ----
SRAM_UNDO_SLOT0      = 0x2001FC30  # 16 B prev_shot
SRAM_UNDO_SLOT1      = 0x2001FEEC  # 16 B last_shot / redo target
SRAM_UNDO_BTN        = 0x2001FF04  # 4 B lv_obj_t*
SRAM_DRAWER_BG       = 0x2001FF64  # v1.8 drawer_bg (0 when drawer closed)
SRAM_SYS_FLAGS       = 0x2001FE7C  # bit 8=undo_valid, bit 9=undo_is_redo, bit 10=shutter_pending
SRAM_GRP_ZOOM        = 0x2001FEBA  # u8[5]
SRAM_MODLAMP_ON      = 0x2001FE88  # u8[5]
SRAM_MODLAMP_BRIGHT  = 0x2001FEA4  # u8[5]
SRAM_RATIO_LOCK_OFF  = 0x2001FF5A
SRAM_ALL_STEPS       = 0x2001FF5B

# ---- Stock RAM Symbols (verified from HELPER_PRESET_APPLY literal pool) ----
RAM_D5_FLAG          = 0x200000A4
RAM_BRAND            = 0x200000BC
RAM_FEC_TABLE        = 0x200000DE  # 19 B
RAM_EEPROM_MGR       = 0x2000081C  # +4 dirty
RAM_SYS_MODE         = 0x20000828  # 3 = TX
RAM_RF_SHADOW_MODE   = 0x20000854  # u8[5]
RAM_RF_SHADOW_PWR    = 0x20000859  # u8[5]
RAM_GRP_ACTIVE_MASK  = 0x200009FA
RAM_LOCAL_MOD_ON     = 0x20000AE8
RAM_LOCAL_MOD_BRIGHT = 0x20000AE9
RAM_GRP_MODE         = 0x20000AFA  # u8[5]
RAM_GRP_M_PWR        = 0x20000B05  # u8[5]
RAM_GRP_TTL_FEC      = 0x20000B26  # u8[5]
RAM_GRP_ACTIVE_ARR   = 0x20000B3C  # u8[5]
RAM_UI_MGR           = 0x20000BDC  # +0x78 tx_scr
RAM_LOCAL_MOD_SYNC   = 0x2000153D

# ---- Stock Firmware / LVGL v8.2 Functions ----
FN_RF_SEND_A9        = 0x08022DBC
FN_TX_BAR_REDRAW     = 0x08024FD0
FN_MAIN_POLL_ORIG    = 0x080273D0
FN_TX_SYNC_STATE     = 0x0802C684
FN_LV_COLOR_HEX      = 0x08042A7C
FN_LV_EVT_GET_CODE   = 0x08047854
FN_LV_GRP_REM_OBJ    = 0x0804860C
FN_LV_LABEL_CREATE   = 0x08049E04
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
FN_LV_SET_TEXT_ALIGN = 0x0804FEE2
FN_LV_SET_TEXT_COL   = 0x0804FEEC
FN_LV_SET_TEXT_FONT  = 0x0804FF04
FN_LV_SET_TEXT_OPA   = 0x0804FF22
FN_TX_SLIDER_REFRESH = 0x08059290
VA_ZOOM_MM_TBL       = 0x08062276
VA_FONT_STOCK_24     = 0x0806FFD0
VA_STOCK_ICON_BMP    = 0x080877BC  # U+E692 25x21 4bpp = 263 B
VA_FONT_GET_DSC      = 0x08047A95
VA_FONT_GET_BMP      = 0x08047999

# Existing Patch Helpers
VA_V17_SYNC_GRP_LBL  = 0x080A0C00
VA_V18_UPD_VAL       = 0x080A2870
VA_V18_GET_MIN_PWR   = 0x080A4500
VA_V181_BAR_PRE_CLR  = 0x080A5200
VA_V20_SET_SOLO      = 0x080A74A0

# ---- Stage 4 Flash Layout (0x080A9000..0x080AA7FF, 6,144 B budget) ----
VA_STR_UNDO_GLYPH    = 0x080A9000  # "\xEE\x9A\x92\x00" (4B)
VA_STR_REDO_GLYPH    = 0x080A9004  # "\xEE\x9A\x93\x00" (4B)
VA_STR_UNDO_TXT      = 0x080A9008  # "Undo\x00" (5B)
VA_STR_REDO_TXT      = 0x080A9010  # "Redo\x00" (5B)
VA_FONT_UNDO_ICON    = 0x080A9020  # lv_font_t + dsc + cmap + 3x gdsc + 2x 264B bitmaps (660B)
VA_STUB_RF_D5_HOOK   = 0x080A9300
VA_HELPER_CAPTURE    = 0x080A9380
VA_HELPER_RESTORE    = 0x080A9480
VA_HELPER_SYNC_BTN   = 0x080A9780
VA_CB_UNDO_BTN       = 0x080A9980
VA_STUB_POLL_FULL    = 0x080A9B80
VA_STUB_BAR_CLR_FULL = 0x080A9D80
VA_STUB_RF_HSS_HOOK  = 0x080A9E00
VA_STUB_RF_D5_ALT_HOOK = 0x080A9E40
VA_HELPER_INIT_UNDO_SLOT = 0x080A9E80

ICON_W = 25
ICON_H = 21
BMP_LEN = (ICON_W * ICON_H + 1) // 2  # 263 B
BMP_STRIDE = 264                      # 4-byte aligned


def build_undo_icon_font(src_img: bytes) -> bytes:
    """Build 2-glyph 4bpp lv_font_t: U+E692 (Undo) + U+E693 (horizontal mirror Redo)."""
    raw_undo = src_img[VA_STOCK_ICON_BMP - FLASH_BASE:VA_STOCK_ICON_BMP - FLASH_BASE + BMP_LEN]
    # Unpack 25x21 4bpp (high nibble first), mirror each row horizontally, repack
    redo = bytearray(BMP_STRIDE)
    for y in range(ICON_H):
        row = []
        for x in range(ICON_W):
            idx = y * ICON_W + x
            b = raw_undo[idx // 2]
            row.append((b >> 4) if (idx % 2 == 0) else (b & 0xF))
        row.reverse()
        for x, v in enumerate(row):
            idx = y * ICON_W + x
            if idx % 2 == 0:
                redo[idx // 2] |= (v << 4)
            else:
                redo[idx // 2] |= v

    undo_padded = raw_undo + b"\x00"  # 264 B
    assert len(undo_padded) == BMP_STRIDE and len(redo) == BMP_STRIDE

    va_font = VA_FONT_UNDO_ICON
    va_dsc  = va_font + 0x20
    va_cmap = va_dsc + 0x20
    va_gdsc = va_cmap + 0x14
    va_bmp  = va_gdsc + 0x30  # 3 entries x 16B

    # lv_font_t (32B)
    font = struct.pack(
        "<8I",
        VA_FONT_GET_DSC,
        VA_FONT_GET_BMP,
        0x00000015,     # line_height = 21, base_line = 0 (int16_t pairs)
        0x00000000,     # subpx=0, underline flags=0
        va_dsc,
        0x00000000,     # fallback = NULL
        0x00000000,     # user_data = NULL
        va_bmp,
    )
    # lv_font_fmt_txt_dsc_t (32B)
    dsc = struct.pack(
        "<8I",
        va_bmp,
        va_gdsc,
        va_cmap,
        0x00000000,     # kern_dsc = NULL
        0x08010000,     # kern_scale=0, cmap_num=1, bpp=4, kern_classes=0, bitmap_format=0
        0x00000000,     # cache = NULL (verified safe in v1.9 VA_FONT_PRESET_20)
        VA_FONT_GET_DSC,
        VA_FONT_GET_BMP,
    )
    # lv_font_fmt_txt_cmap_t (20B): range_start=0xE692, range_length=2, glyph_id_start=1, type=2 (FORMAT0_TINY)
    cmap = struct.pack(
        "<5I",
        0x0000E692,
        0x00010002,
        0x00000000,
        0x00000000,
        0x00020000,
    )
    # 3 x lv_font_fmt_txt_glyph_dsc_t (48B): [0] dummy, [1] U+E692, [2] U+E693
    gdsc0 = struct.pack("<IIHHHH", 0, 0, 0, 0, 0, 0)
    gdsc1 = struct.pack("<IIHHHH", 0, ICON_W * 16, ICON_W, ICON_H, 0, 0)
    gdsc2 = struct.pack("<IIHHHH", BMP_STRIDE, ICON_W * 16, ICON_W, ICON_H, 0, 0)

    blob = font + dsc + cmap + gdsc0 + gdsc1 + gdsc2 + undo_padded + bytes(redo)
    assert len(blob) == 0x20 + 0x20 + 0x14 + 0x30 + 2 * BMP_STRIDE
    return blob


def build_stub_rf_d5_hook() -> bytes:
    """Replaces `ldr r1, =0x200000A4; ldrb r1, [r1, #1]` (4B) at 0x080230F8."""
    a = ThumbAsm(VA_STUB_RF_D5_HOOK)
    a.push([1, 2], lr=False)
    a.ldr_lit(1, RAM_SYS_MODE); a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 3)
    a.bcc("pass", "ne")

    a.ldr_lit(1, SRAM_SYS_FLAGS)
    a.ldr_imm(2, 1, 0)
    a.and_imm(2, 2, 7)
    a.cmp_imm(2, 6)
    a.bcc("blocked", "eq")

    # Any non-TEST rf_send_d5 (0x19, 0x21, 0x29) sets shutter_pending (bit 10). r0 == 0x09 TEST ignored!
    a.cmp_imm(0, 0x09)
    a.bcc("pass", "eq")
    a.ldr_imm(2, 1, 0)
    a.mov_w_imm(1, 0x400)
    a.orrs_reg(2, 1)
    a.ldr_lit(1, SRAM_SYS_FLAGS)
    a.str_imm(2, 1, 0)

    a.label("pass")
    a.pop([1, 2], pc=False)
    a.ldr_lit(1, RAM_D5_FLAG)
    a.ldrb_imm(1, 1, 1)
    a.b_w(0x080230FC)

    a.label("blocked")
    a.pop([1, 2], pc=False)
    a.h(0x4770)                                     # bx lr (suppress D5 trigger in HOLD)
    return a.build()[0]


def build_helper_capture() -> bytes:
    """void helper_undo_capture(uint8_t *dst16) — packs 5 groups x 3B + byte 15 = 0."""
    a = ThumbAsm(VA_HELPER_CAPTURE)
    a.push([4, 5, 6, 7], lr=True)
    a.mov(4, 0)                                     # r4 = dst
    a.movs(5, 0)                                    # r5 = grp 0..4

    a.label("grp_loop")
    # b0 = (m_pwr[g] & 0x7F) | ((mod_on[g] & 1) << 7)
    a.ldr_lit(0, RAM_GRP_M_PWR); a.ldrb_reg(6, 0, 5)
    a.and_imm(6, 6, 0x7F)
    a.ldr_lit(0, SRAM_MODLAMP_ON); a.ldrb_reg(1, 0, 5)
    a.and_imm(1, 1, 1)
    a.lsls_imm(1, 1, 7)
    a.orrs_reg(6, 1)
    a.strb_imm(6, 4, 0)

    # b1 = (fec_idx & 0x1F) | ((mode[g] & 3) << 5)
    a.ldr_lit(0, RAM_GRP_TTL_FEC); a.ldrb_reg(6, 0, 5)  # target fec value
    a.ldr_lit(7, RAM_FEC_TABLE)
    a.movs(1, 0)                                    # idx = 0..18
    a.label("fec_srch")
    a.ldrb_reg(2, 7, 1)
    a.cmp_reg(2, 6)
    a.bcc("fec_hit", "eq")
    a.adds_imm8(1, 1)
    a.cmp_imm(1, 19)
    a.bcc("fec_srch", "lo")
    a.movs(1, 9)                                    # fallback 0.0 EV
    a.label("fec_hit")
    a.ldr_lit(0, RAM_GRP_MODE); a.ldrb_reg(6, 0, 5)
    a.and_imm(6, 6, 3)
    a.lsls_imm(6, 6, 5)
    a.orrs_reg(6, 1)
    a.strb_imm(6, 4, 1)

    # b2 = (zoom[g] & 0x0F) | ((mod_bright[g] & 0x0F) << 4)
    a.ldr_lit(0, SRAM_GRP_ZOOM); a.ldrb_reg(6, 0, 5)
    a.and_imm(6, 6, 0x0F)
    a.ldr_lit(0, SRAM_MODLAMP_BRIGHT); a.ldrb_reg(1, 0, 5)
    a.and_imm(1, 1, 0x0F)
    a.lsls_imm(1, 1, 4)
    a.orrs_reg(6, 1)
    a.strb_imm(6, 4, 2)

    a.adds_imm8(4, 3)
    a.adds_imm8(5, 1)
    a.cmp_imm(5, 5)
    a.bcc("grp_loop", "lo")

    a.movs(0, 0)
    a.strb_imm(0, 4, 0)                             # byte 15 = 0
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_helper_restore() -> bytes:
    """void helper_undo_restore(const uint8_t *src16) — restores all 6 params + RF + UI."""
    a = ThumbAsm(VA_HELPER_RESTORE)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)
    a.mov(4, 0)                                     # r4 = src ptr
    a.ldr_lit(0, RAM_BRAND); a.ldrb_imm(0, 0, 0)
    a.mov(8, 0)                                     # r8 = brand
    a.movs(6, 0)                                    # r6 = grp 0..4

    a.label("loop")
    # Unpack b0: m_pwr (bits 0..6), mod_on (bit 7)
    a.ldrb_imm(5, 4, 0)
    a.and_imm(7, 5, 0x7F)                           # r7 = m_pwr
    a.mov(0, 6)
    a.bl(VA_V18_GET_MIN_PWR)
    a.cmp_reg(7, 0)
    a.bcc("pwr_ok", "ls")
    a.mov(7, 0)
    a.label("pwr_ok")
    a.ldr_lit(1, RAM_GRP_M_PWR); a.strb_reg(7, 1, 6)

    a.lsrs_imm(0, 5, 7)
    a.mov(9, 0)                                     # r9 = mod_on (0/1)
    a.ldr_lit(1, SRAM_MODLAMP_ON); a.strb_reg(0, 1, 6)

    # Unpack b1: fec_idx (bits 0..4), mode (bits 5..6)
    a.ldrb_imm(5, 4, 1)
    a.and_imm(0, 5, 0x1F)
    a.cmp_imm(0, 18)
    a.bcc("fec_ok", "ls")
    a.movs(0, 9)
    a.label("fec_ok")
    a.ldr_lit(1, RAM_FEC_TABLE); a.ldrb_reg(0, 1, 0)
    a.ldr_lit(1, RAM_GRP_TTL_FEC); a.strb_reg(0, 1, 6)

    a.lsrs_imm(0, 5, 5)
    a.and_imm(0, 0, 3)                              # mode
    a.cmp_imm(0, 2)
    a.bcc("mode_ok", "ls")
    a.movs(0, 2)
    a.label("mode_ok")
    # Canon/non-Canon Group E (g>=4) TTL guard (brand 2 or 3 -> M)
    a.cmp_imm(0, 0); a.bcc("store_mode", "ne")
    a.cmp_imm(6, 4); a.bcc("store_mode", "lo")
    a.mov(1, 8); a.cmp_imm(1, 2); a.bcc("force_m", "eq")
    a.cmp_imm(1, 3); a.bcc("store_mode", "ne")
    a.label("force_m")
    a.movs(0, 1)
    a.label("store_mode")
    a.ldr_lit(1, RAM_GRP_MODE); a.strb_reg(0, 1, 6)

    # Update active mask & active array
    a.movs(2, 1); a.lsls_reg(2, 6)
    a.ldr_lit(3, RAM_GRP_ACTIVE_MASK); a.ldrb_imm(7, 3, 0)
    a.cmp_imm(0, 2); a.bcc("is_off", "eq")
    a.movs(1, 1); a.orrs_reg(7, 2)
    a.b("save_act")
    a.label("is_off")
    a.movs(1, 0); a.bics_reg(7, 2)
    a.label("save_act")
    a.strb_imm(7, 3, 0)
    a.ldr_lit(3, RAM_GRP_ACTIVE_ARR); a.strb_reg(1, 3, 6)

    # Unpack b2: zoom (bits 0..3), mod_bright (bits 4..7)
    a.ldrb_imm(5, 4, 2)
    a.and_imm(7, 5, 0x0F)                           # r7 = zoom
    a.cmp_imm(7, 10); a.bcc("z_ok", "ls"); a.movs(7, 0)
    a.label("z_ok")
    a.ldr_lit(1, SRAM_GRP_ZOOM); a.strb_reg(7, 1, 6)

    a.lsrs_imm(0, 5, 4)
    a.cmp_imm(0, 10); a.bcc("mb_ok", "ls"); a.movs(0, 0)
    a.label("mb_ok")
    a.mov(10, 0)                                    # r10 = mod_bright
    a.ldr_lit(1, SRAM_MODLAMP_BRIGHT); a.strb_reg(0, 1, 6)

    # Local modlamp (g==0 && brand!=1) vs RF 0xD3/0xD1/0xB2
    a.cmp_imm(6, 0); a.bcc("send_rf", "ne")
    a.mov(0, 8); a.cmp_imm(0, 1); a.bcc("send_rf", "eq")
    a.mov(2, 9)
    a.ldr_lit(0, RAM_LOCAL_MOD_ON); a.strb_imm(2, 0, 0)
    a.ldr_lit(0, RAM_LOCAL_MOD_SYNC); a.strb_imm(2, 0, 0)
    a.mov(0, 10); a.cmp_imm(0, 0); a.bcc("next_grp", "eq")
    a.subs_imm8(0, 1)
    a.ldr_lit(1, RAM_LOCAL_MOD_BRIGHT); a.strb_imm(0, 1, 0)
    a.b("next_grp")

    a.label("send_rf")
    a.mov(0, 6); a.movs(1, 0xD3); a.mov(2, 9); a.bl(FN_RF_SEND_A9)
    a.mov(0, 9); a.cmp_imm(0, 0); a.bcc("chk_zoom", "eq")
    a.mov(2, 10); a.cmp_imm(2, 0); a.bcc("chk_zoom", "eq")
    a.movs(0, 10); a.muls_reg(2, 0)
    a.mov(0, 6); a.movs(1, 0xD1); a.bl(FN_RF_SEND_A9)
    a.label("chk_zoom")
    a.cmp_imm(7, 0); a.bcc("next_grp", "eq")
    a.mov(2, 7); a.subs_imm8(2, 1)
    a.ldr_lit(1, VA_ZOOM_MM_TBL); a.ldrb_reg(2, 1, 2)
    a.mov(0, 6); a.movs(1, 0xB2); a.bl(FN_RF_SEND_A9)

    a.label("next_grp")
    a.adds_imm8(4, 3)
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 5)
    a.bcc_w("loop", "lo")

    # Invalidate RF mode & power shadows so main poll pushes Mode/M/TTL cleanly
    a.ldr_lit(0, RAM_RF_SHADOW_MODE)
    a.ldr_lit(1, RAM_RF_SHADOW_PWR)
    a.movs(2, 0xFE); a.movs(3, 0)
    a.label("inv")
    a.strb_reg(2, 0, 3); a.strb_reg(2, 1, 3)
    a.adds_imm8(3, 1); a.cmp_imm(3, 5); a.bcc("inv", "lo")

    a.ldr_lit(0, SRAM_RATIO_LOCK_OFF); a.movs(1, 0); a.strb_imm(1, 0, 0)
    a.bl(VA_V18_UPD_VAL)
    a.movs(0, 0); a.bl(VA_V20_SET_SOLO)             # reset Solo/HOLD -> OFF
    a.ldr_lit(0, RAM_EEPROM_MGR); a.movs(1, 1); a.strb_imm(1, 0, 4)
    a.bl(FN_TX_BAR_REDRAW)
    a.bl(FN_TX_SLIDER_REFRESH)
    a.bl(FN_TX_SYNC_STATE)

    a.movs(6, 0)
    a.label("lbl_loop")
    a.mov(0, 6); a.bl(VA_V17_SYNC_GRP_LBL)
    a.adds_imm8(6, 1); a.cmp_imm(6, 5); a.bcc("lbl_loop", "lo")

    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()[0]


def build_helper_init_undo_slot() -> bytes:
    """
    Hooked at 0x080A7B3E inside HELPER_DRAWER_BUILD_V20 (replaces lv_obj_clear_flag(btn, 2)).
    Turns the 148x64 @ (162, 148) Row 3 right placeholder into the Undo/Redo button.
    """
    a = ThumbAsm(VA_HELPER_INIT_UNDO_SLOT)
    a.push([4, 5], lr=True)
    a.mov(4, 0)                                     # r4 = btn
    a.ldr_lit(1, SRAM_UNDO_BTN); a.str_imm(4, 1, 0)

    a.mov(0, 4); a.movs(1, 2); a.bl(FN_LV_OBJ_ADD_FLAG)     # CLICKABLE=2
    a.mov(0, 4); a.ldr_lit(1, VA_CB_UNDO_BTN | 1); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ADD_EVT)

    # child 0: icon label (25x21 icon @ LEFT_MID(24, 0))
    a.mov(0, 4); a.bl(FN_LV_LABEL_CREATE)
    a.cmp_imm(0, 0); a.bcc("done", "eq")
    a.mov(5, 0)
    a.mov(0, 5); a.ldr_lit(1, VA_FONT_UNDO_ICON); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_FONT)
    a.mov(0, 5); a.movs(1, 0xFF); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_OPA)
    a.mov(0, 5); a.movs(1, 2); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_ALIGN)
    a.mov(0, 5); a.movs(1, 7); a.movs(2, 24); a.movs(3, 0); a.bl(FN_LV_OBJ_ALIGN)   # LV_ALIGN_LEFT_MID=7

    # child 1: text label ("Undo" / "Redo" @ LEFT_MID(58, 0))
    a.mov(0, 4); a.bl(FN_LV_LABEL_CREATE)
    a.cmp_imm(0, 0); a.bcc("done", "eq")
    a.mov(5, 0)
    a.mov(0, 5); a.ldr_lit(1, VA_FONT_STOCK_24); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_FONT)
    a.mov(0, 5); a.movs(1, 0xFF); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_OPA)
    a.mov(0, 5); a.movs(1, 2); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_ALIGN)
    a.mov(0, 5); a.movs(1, 7); a.movs(2, 58); a.movs(3, 0); a.bl(FN_LV_OBJ_ALIGN)   # LV_ALIGN_LEFT_MID=7

    a.bl(VA_HELPER_SYNC_BTN)
    a.label("done")
    a.pop([4, 5], pc=True)
    return a.build()[0]


def build_helper_sync_btn() -> bytes:
    """Sync drawer Row 3 right Undo/Redo button (no widget creation; selector=0)."""
    a = ThumbAsm(VA_HELPER_SYNC_BTN)
    a.push([4, 5, 6, 7], lr=True)
    a.ldr_lit(0, SRAM_UNDO_BTN); a.ldr_imm(4, 0, 0)   # r4 = btn
    a.cmp_imm(4, 0); a.bcc_w("done", "eq")
    a.mov(0, 4); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc_w("done", "eq")

    a.mov(0, 4); a.movs(1, 0); a.bl(FN_LV_OBJ_GET_CHILD)
    a.cmp_imm(0, 0); a.bcc_w("done", "eq")
    a.mov(5, 0)                                       # r5 = icon_lbl

    a.mov(0, 4); a.movs(1, 1); a.bl(FN_LV_OBJ_GET_CHILD)
    a.cmp_imm(0, 0); a.bcc_w("done", "eq")
    a.mov(7, 0)                                       # r7 = txt_lbl

    a.ldr_lit(0, SRAM_SYS_FLAGS); a.ldr_imm(6, 0, 0)  # r6 = flags
    a.mov_w_imm(1, 0x100)                             # undo_valid (bit 8)
    a.tst_reg(6, 1); a.bcc("is_disabled", "eq")

    a.mov_w_imm(1, 0x200)                             # undo_is_redo (bit 9)
    a.tst_reg(6, 1); a.bcc("is_undo", "eq")

    # ---- REDO READY (bit 8=1, bit 9=1) ----
    a.mov(0, 5); a.ldr_lit(1, VA_STR_REDO_GLYPH); a.bl(FN_LV_LABEL_SET_TEXT)
    a.mov(0, 7); a.ldr_lit(1, VA_STR_REDO_TXT); a.bl(FN_LV_LABEL_SET_TEXT)
    a.ldr_lit(0, 0x003D2B00); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00FFAA00); a.bl(FN_LV_COLOR_HEX)
    a.mov(6, 0)                                       # r6 = #FFAA00
    a.mov(1, 6); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_COL)
    a.b("set_txt_col")

    # ---- UNDO READY (bit 8=1, bit 9=0) ----
    a.label("is_undo")
    a.mov(0, 5); a.ldr_lit(1, VA_STR_UNDO_GLYPH); a.bl(FN_LV_LABEL_SET_TEXT)
    a.mov(0, 7); a.ldr_lit(1, VA_STR_UNDO_TXT); a.bl(FN_LV_LABEL_SET_TEXT)
    a.ldr_lit(0, 0x00242424); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x003A3A3A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX)
    a.mov(6, 0)                                       # r6 = #FFFFFF
    a.b("set_txt_col")

    # ---- DISABLED (bit 8=0, no shot yet) ----
    a.label("is_disabled")
    a.mov(0, 5); a.ldr_lit(1, VA_STR_UNDO_GLYPH); a.bl(FN_LV_LABEL_SET_TEXT)
    a.mov(0, 7); a.ldr_lit(1, VA_STR_UNDO_TXT); a.bl(FN_LV_LABEL_SET_TEXT)
    a.ldr_lit(0, 0x001A1A1A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00282828); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x00555555); a.bl(FN_LV_COLOR_HEX)
    a.mov(6, 0)                                       # r6 = #555555

    a.label("set_txt_col")
    a.mov(1, 6); a.mov(0, 5); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_COL)
    a.mov(1, 6); a.mov(0, 7); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_COL)

    a.label("done")
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def emit_copy16(a: ThumbAsm, dst_reg: int, src_reg: int, tmp1: int, tmp2: int):
    for off in (0, 4, 8, 12):
        a.ldr_imm(tmp1, src_reg, off)
        a.str_imm(tmp1, dst_reg, off)


def emit_cmp15(a: ThumbAsm, p1: int, p2: int, t1: int, t2: int, t3: int, ne_lbl: str):
    """Compare 15 bytes at [p1] vs [p2] (3 words + 3 bytes). Branches to ne_lbl if different."""
    for off in (0, 4, 8):
        a.ldr_imm(t1, p1, off); a.ldr_imm(t2, p2, off)
        a.cmp_reg(t1, t2); a.bcc(ne_lbl, "ne")
    for off in (12, 13, 14):
        a.ldrb_imm(t1, p1, off); a.ldrb_imm(t2, p2, off)
        a.cmp_reg(t1, t2); a.bcc(ne_lbl, "ne")


def build_cb_undo_btn() -> bytes:
    """LV_EVENT_CLICKED (code==4) callback: symmetric Undo/Redo supporting both post-shot & pre-shot tweaks."""
    a = ThumbAsm(VA_CB_UNDO_BTN)
    a.push([4, 5, 6, 7], lr=True)
    a.sub_sp(16)                                    # sp = cur[16]

    a.bl(FN_LV_EVT_GET_CODE)
    a.cmp_imm(0, 4); a.bcc_w("done", "ne")          # LV_EVENT_CLICKED = 4

    a.ldr_lit(0, RAM_SYS_MODE); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 3); a.bcc_w("done", "ne")
    a.ldr_lit(4, SRAM_SYS_FLAGS); a.ldr_imm(5, 4, 0)
    a.mov_w_imm(0, 0x100)
    a.tst_reg(5, 0); a.bcc_w("done", "eq")          # !undo_valid

    a.ldr_lit(6, SRAM_UNDO_SLOT0)
    a.ldr_lit(7, SRAM_UNDO_SLOT1)

    a.mov_w_imm(0, 0x200)                           # undo_is_redo
    a.tst_reg(5, 0); a.bcc("do_redo", "ne")

    # ---- UNDO ----
    a.mov(0, 13); a.bl(VA_HELPER_CAPTURE)
    a.mov(0, 13)                                    # r0 clobbered by bl!
    # if memcmp(cur, Slot1, 15) != 0 -> Slot0 = Slot1; Slot1 = cur
    emit_cmp15(a, 0, 7, 1, 2, 3, "tweak_shift")
    a.b("apply_undo")
    a.label("tweak_shift")
    emit_copy16(a, 6, 7, 1, 2)
    emit_copy16(a, 7, 0, 1, 2)
    a.label("apply_undo")
    a.ldr_imm(5, 4, 0)
    a.mov_w_imm(1, 0x200); a.orrs_reg(5, 1)         # undo_is_redo = 1
    a.str_imm(5, 4, 0)
    a.mov(0, 6); a.bl(VA_HELPER_RESTORE)
    a.b("sync")

    # ---- REDO ----
    a.label("do_redo")
    a.mov_w_imm(1, 0x200); a.bics_reg(5, 1)         # undo_is_redo = 0
    a.str_imm(5, 4, 0)
    a.mov(0, 7); a.bl(VA_HELPER_RESTORE)

    a.label("sync")
    a.bl(VA_HELPER_SYNC_BTN)
    a.label("done")
    a.add_sp(16)
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_stub_poll_full() -> bytes:
    """Chained from STUB_POLL_LOCK_TAIL (both exits): clear stale SRAM_UNDO_BTN & handle shutter_pending."""
    a = ThumbAsm(VA_STUB_POLL_FULL)
    # Mirror STUB_POLL_V20_TAIL: when drawer is closed (drawer_bg == 0), clear SRAM_UNDO_BTN
    a.ldr_lit(0, SRAM_DRAWER_BG)
    a.ldr_imm(1, 0, 0)
    a.cmp_imm(1, 0)
    a.bcc("chk_shot", "ne")
    a.ldr_lit(2, SRAM_UNDO_BTN)
    a.str_imm(1, 2, 0)

    a.label("chk_shot")
    a.ldr_lit(0, SRAM_SYS_FLAGS); a.ldr_imm(1, 0, 0)
    a.mov_w_imm(2, 0x400)                           # shutter_pending (bit 10)
    a.tst_reg(1, 2); a.bcc("done", "eq")

    # Capture cur on stack, update 2-slot rolling window
    a.push([4, 5, 6, 7], lr=True)
    a.sub_sp(16)
    a.mov(4, 0)                                     # r4 = &SRAM_SYS_FLAGS
    a.mov_w_imm(2, 0x600)                           # clear bit 10 & bit 9 (undo_is_redo)
    a.bics_reg(1, 2)
    a.str_imm(1, 4, 0)
    a.mov(5, 1)                                     # r5 = flags

    a.mov(0, 13); a.bl(VA_HELPER_CAPTURE)
    a.ldr_lit(6, SRAM_UNDO_SLOT0)
    a.ldr_lit(7, SRAM_UNDO_SLOT1)
    a.mov(0, 13)

    a.mov_w_imm(1, 0x100)                           # undo_valid?
    a.tst_reg(5, 1); a.bcc("first_shot", "eq")
    # Burst dedup: only shift if cur != Slot1
    emit_cmp15(a, 0, 7, 1, 2, 3, "shift_shot")
    a.b("after_slot")
    a.label("shift_shot")
    emit_copy16(a, 6, 7, 1, 2)
    emit_copy16(a, 7, 0, 1, 2)
    a.b("after_slot")

    a.label("first_shot")
    emit_copy16(a, 6, 0, 1, 2)
    emit_copy16(a, 7, 0, 1, 2)
    a.mov_w_imm(1, 0x100); a.orrs_reg(5, 1)
    a.str_imm(5, 4, 0)

    a.label("after_slot")
    a.bl(VA_HELPER_SYNC_BTN)
    a.add_sp(16)
    a.raw(struct.pack("<HH", 0xE8BD, 0x40F0))       # pop.w {r4, r5, r6, r7, lr}

    a.label("done")
    a.b_w(FN_MAIN_POLL_ORIG)
    return a.build()[0]


def build_stub_bar_clr_full() -> bytes:
    """Chained from STUB_BAR_PRE_CLR_V20 (0x080A7D8E): clear SRAM_UNDO_BTN on TX teardown."""
    a = ThumbAsm(VA_STUB_BAR_CLR_FULL)
    a.movs(1, 0)
    a.ldr_lit(2, SRAM_UNDO_BTN); a.str_imm(1, 2, 0)
    a.b_w(VA_V181_BAR_PRE_CLR)
    return a.build()[0]


def build_stub_rf_hss_hook() -> bytes:
    """Hooks 0x08030C38 (`push {r4,r5,r6,lr}; bl 0x08022454`, 6 B) — HSS/sync fire path."""
    a = ThumbAsm(VA_STUB_RF_HSS_HOOK)
    a.push([1, 2], lr=False)
    a.ldr_lit(1, RAM_SYS_MODE); a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 3); a.bcc("pass", "ne")
    a.ldr_lit(1, SRAM_SYS_FLAGS); a.ldr_imm(2, 1, 0)
    a.and_imm(2, 2, 7); a.cmp_imm(2, 6); a.bcc("blocked", "eq")
    a.ldr_imm(2, 1, 0)
    a.mov_w_imm(1, 0x400); a.orrs_reg(2, 1)
    a.ldr_lit(1, SRAM_SYS_FLAGS); a.str_imm(2, 1, 0)
    a.label("pass")
    a.pop([1, 2], pc=False)
    a.push([4, 5, 6], lr=True)
    a.bl(0x08022454)
    a.b_w(0x08030C3E)
    a.label("blocked")
    a.pop([1, 2], pc=False)
    a.h(0x4770)
    return a.build()[0]


def build_stub_rf_d5_alt_hook() -> bytes:
    """Hooks 0x08030CBC (`push {r4,r5,r6,lr}; movs r1,#1; movs r0,#6`, 6 B) — alt D5 fire path."""
    a = ThumbAsm(VA_STUB_RF_D5_ALT_HOOK)
    a.push([1, 2], lr=False)
    a.ldr_lit(1, RAM_SYS_MODE); a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 3); a.bcc("pass", "ne")
    a.ldr_lit(1, SRAM_SYS_FLAGS); a.ldr_imm(2, 1, 0)
    a.and_imm(2, 2, 7); a.cmp_imm(2, 6); a.bcc("blocked", "eq")
    a.ldr_imm(2, 1, 0)
    a.mov_w_imm(1, 0x400); a.orrs_reg(2, 1)
    a.ldr_lit(1, SRAM_SYS_FLAGS); a.str_imm(2, 1, 0)
    a.label("pass")
    a.pop([1, 2], pc=False)
    a.push([4, 5, 6], lr=True)
    a.movs(1, 1)
    a.movs(0, 6)
    a.b_w(0x08030CC2)
    a.label("blocked")
    a.pop([1, 2], pc=False)
    a.h(0x4770)
    return a.build()[0]


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    orig = open(SRC_ORIG_BIN, "rb").read()
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5
    src = open(SRC_V20L_BIN, "rb").read()
    assert hashlib.md5(src[:BODY_SIZE]).hexdigest() == V20L_BODY_MD5

    buf = bytearray(src)
    report = [
        "Godox iT32 V1.18 Patch Report — Stage 4: v2.0_full",
        f"Base: beta/v2.0_solo_lock/iT32_V1.18.bin (Body MD5: {V20L_BODY_MD5})",
    ]

    def put_free(va: int, data: bytes, desc: str):
        assert 0x080A9000 <= va and va + len(data) <= 0x080AA800, f"{desc} out of Stage 4 budget!"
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

    # 1. Glyph strings & 2-glyph 4bpp icon font
    put_free(VA_STR_UNDO_GLYPH, "\uE692".encode("utf-8") + b"\x00", "STR_UNDO_GLYPH")
    put_free(VA_STR_REDO_GLYPH, "\uE693".encode("utf-8") + b"\x00", "STR_REDO_GLYPH")
    put_free(VA_STR_UNDO_TXT, b"Undo\x00", "STR_UNDO_TXT")
    put_free(VA_STR_REDO_TXT, b"Redo\x00", "STR_REDO_TXT")
    put_free(VA_FONT_UNDO_ICON, build_undo_icon_font(src), "FONT_UNDO_ICON (U+E692 + mirrored U+E693)")

    # 2. Code blocks
    put_free(VA_STUB_RF_D5_HOOK, build_stub_rf_d5_hook(), "STUB_RF_D5_HOOK (HOLD gate + shutter_pending)")
    put_free(VA_HELPER_CAPTURE, build_helper_capture(), "HELPER_UNDO_CAPTURE")
    put_free(VA_HELPER_RESTORE, build_helper_restore(), "HELPER_UNDO_RESTORE")
    put_free(VA_HELPER_SYNC_BTN, build_helper_sync_btn(), "HELPER_SYNC_UNDO_BTN")
    put_free(VA_CB_UNDO_BTN, build_cb_undo_btn(), "CB_UNDO_BTN")
    put_free(VA_STUB_POLL_FULL, build_stub_poll_full(), "STUB_POLL_FULL_TAIL")
    put_free(VA_STUB_BAR_CLR_FULL, build_stub_bar_clr_full(), "STUB_BAR_CLR_FULL")
    put_free(VA_STUB_RF_HSS_HOOK, build_stub_rf_hss_hook(), "STUB_RF_HSS_HOOK (0x08030C38)")
    put_free(VA_STUB_RF_D5_ALT_HOOK, build_stub_rf_d5_alt_hook(), "STUB_RF_D5_ALT_HOOK (0x08030CBC)")
    put_free(VA_HELPER_INIT_UNDO_SLOT, build_helper_init_undo_slot(), "HELPER_INIT_UNDO_SLOT (drawer Row 3 right)")

    # 3. Hooks
    put_patch(0x080A7B3E, "a4f7befa", enc_bl(0x080A7B3E, VA_HELPER_INIT_UNDO_SLOT), "Drawer Row 3 right -> Undo/Redo slot")
    put_patch(0x080230F8, enc_bw(0x080230F8, 0x080A8144).hex(), enc_bw(0x080230F8, VA_STUB_RF_D5_HOOK), "RF 0xD5 HOLD gate + shutter_pending (0x19/0x21/0x29)")
    put_patch(0x08030C38, "70b5f1f70bfc", enc_bw(0x08030C38, VA_STUB_RF_HSS_HOOK) + b"\x00\xbf", "RF HSS fire HOLD gate + shutter_pending")
    put_patch(0x08030CBC, "70b501210620", enc_bw(0x08030CBC, VA_STUB_RF_D5_ALT_HOOK) + b"\x00\xbf", "RF D5 alt fire HOLD gate + shutter_pending")
    put_patch(0x080A855E, enc_bw(0x080A855E, FN_MAIN_POLL_ORIG).hex(), enc_bw(0x080A855E, VA_STUB_POLL_FULL), "POLL_LOCK exit1 -> POLL_FULL")
    put_patch(0x080A8566, enc_bw(0x080A8566, FN_MAIN_POLL_ORIG).hex(), enc_bw(0x080A8566, VA_STUB_POLL_FULL), "POLL_LOCK exit2 -> POLL_FULL")
    put_patch(0x080A7D8E, "fdf737ba", enc_bw(0x080A7D8E, VA_STUB_BAR_CLR_FULL), "BAR_PRE_CLR_V20 -> clear UNDO_BTN")

    assert struct.unpack_from("<I", buf, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78

    body_md5_raw = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_raw
    body_md5 = body_md5_raw.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    diff_vs_v20l = sum(1 for a, b in zip(src[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    open(OUT_BIN, "wb").write(buf)
    report.append(f"Diff vs v2.0_solo_lock: {diff_vs_v20l} B | Diff vs stock: {diff_vs_orig} B")
    report.append(f"Body MD5: {body_md5}")
    report.append(f"Full MD5: {full_md5}")
    open(REPORT_PATH, "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("\n".join(report))


if __name__ == "__main__":
    main()
