#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — Stage 7: v2.0_shoot
  (Drawer Row 4 Right: "默认" / "单拍" / "群拍" Shoot Mode Toggle + EEPROM Persistence)
  Builds cleanly on top of `beta/v2.0_rollcall/iT32_V1.18.bin`
  (Body MD5: `8bd88524cb0a35849b17132c0d87ebab`)
  and outputs ONLY to `beta/v2.0_shoot/iT32_V1.18.bin`.

  Key design (0 B extra SRAM ceiling, 0 B X5 diff vs v2.0_rollcall,
  boot SRAM ceiling `0x0809D11C == 0x2001FF78` UNCHANGED):
    1) State & EEPROM Persistence:
       - `SRAM_SYS_FLAGS (0x2001FE7C)` bits 28..29 (`mask = 0x30000000`):
           * 0 = `默认` (stock hybrid: live idle diff sync + shutter resend)
           * 1 = `单拍` (live idle diff sync ON; shutter skips redundant M resend)
           * 2 = `群拍` (idle diff sync SILENCED; shutter pushes all modes + powers before firing)
       - EEPROM v1.8.2 111-bit pool bits 37..38 (`[SRAM_EXT_EEPROM_BUF + 4]` bits 5..6).
         Pack hook at `0x080AA29E`, unpack hook at `0x080A5B62`.
    2) Custom 5-Glyph Regular 4bpp Font (`VA_FONT_SHOOT_20`, fallback = `0x0806FFD0`):
       - Glyphs sorted by Unicode: 单 (U+5355), 拍 (U+62CD), 群 (U+7FA4), 认 (U+8BA4), 默 (U+9ED8).
       - `px_height=19, line_height=24, base_line=5, weight=400, cjk_adv_px=19`.
    3) Drawer Row 4 Split Layout (0 B extra widget pointer SRAM; selector=0, zero LV_STYLE_OPA):
       - Resizes `roll_btn` in-place: `298 -> 142` (`142x60 @ (12, 220)`).
       - Hook `0x080AA7C2` (right BEFORE `roll_btn` creation) -> `STUB_DRAWER_BUILD_SHOOT`:
         creates `shoot_btn` (`148x60 @ (162, 220)`) as `drawer_scroll` child -2, keeping
         `roll_btn` as child -1 (Stage 6 untouched!).
    4) Combined TX RF Behavior Hooks (detached X5 mode 100% unchanged):
       - `0x0802746A` (`STUB_POLL_SHOOT_GATE`): silences idle diff loop when `shoot_mode == 2`.
       - `0x0802988E` (`STUB_SHUTTER_C0`): in `群拍`, pushes full `0xC0` + all `0xB1` via `0x0802DA64`.
       - `0x080298A6` (`STUB_SHUTTER_DA64`): in `单拍`, skips redundant `0x0802DA64`.
       - `0x08029942` (`STUB_SHUTTER_FULLSYNC`): in `单拍`, skips `tx_full_sync (0x08018E84)`.
       - `0x08029C6E` (`STUB_SHUTTER_BC`): in `单拍`, skips `0xBC` when `pwr == shadow[grp]`,
         else updates shadow and sends `0xBC`.
       - Explicit user actions (`TEST`, `Roll Call`, `Modlamp`, `Zoom`, `Beep`, `Preset Apply`,
         `Undo/Redo`), TTL `0xB9`, and `0xD5 0x19` trigger work identically in all 3 modes.
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v18_global_drawer as v18p
import patch_v20_rollcall as v20r
from patch_v20_solo_lock import enc_bl, enc_bw

SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20R_BIN = os.path.join(ROOT, "beta", "v2.0_rollcall", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v2.0_shoot")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V20R_BODY_MD5 = "8bd88524cb0a35849b17132c0d87ebab"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# ---- Existing RAM / SRAM Symbols ----
RAM_EEPROM_MGR       = 0x2000081C  # +4 dirty flag
RAM_RF_SHADOW_MODE   = 0x20000854  # u8[5]
RAM_RF_SHADOW_PWR    = 0x20000859  # u8[5]

SRAM_SYS_FLAGS       = 0x2001FE7C  # bits 28..29 = shoot_mode (0=默认, 1=单拍, 2=群拍)
SRAM_EXT_EEPROM_BUF  = 0x2001FEDC  # byte +4 bits 5..6 = pool bits 37..38
SRAM_DRAWER_SCROLL   = 0x2001FEFC  # lv_obj_t*

SHOOT_SHIFT          = 28
SHOOT_MASK           = 0x30000000

# ---- Stock Firmware / LVGL v8.2 Functions ----
FN_TX_FULL_SYNC      = 0x08018E84
FN_RF_SEND_A9        = 0x08022DBC
FN_SHUTTER_DA64      = 0x0802DA64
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

# ---- Existing Patch Helpers ----
VA_V182_EXT_PACK         = 0x080A5260
VA_STUB_EEPROM_UNPK_BEEP = 0x080AA2C0
VA_HELPER_SYNC_ROLL_BTN  = 0x080AA560

# ---- Stage 7 Flash Layout (within free 0xFF region 0x080AA9A0..0x080ABFFF, 5,728 B) ----
VA_STR_SHOOT_MODES        = 0x080AA9A0  # 3 x 8 B = 24 B: "默认", "单拍", "群拍"
VA_FONT_SHOOT_20          = 0x080AA9C0  # 5-glyph regular 4bpp font (~1.1 KB)
VA_HELPER_SYNC_SHOOT_BTN  = 0x080AAF00
VA_CB_SHOOT_BTN           = 0x080AAFE0
VA_STUB_DRAWER_BUILD_SHOOT = 0x080AB080
VA_STUB_EEPROM_PACK_SHOOT = 0x080AB1A0
VA_STUB_EEPROM_UNPK_SHOOT = 0x080AB1E0
VA_STUB_POLL_SHOOT_GATE   = 0x080AB220
VA_STUB_SHUTTER_C0        = 0x080AB260
VA_STUB_SHUTTER_DA64      = 0x080AB290
VA_STUB_SHUTTER_FULLSYNC  = 0x080AB2C0
VA_STUB_SHUTTER_BC        = 0x080AB2F0
VA_STUB_SYNC_ROW4         = 0x080AB330

ThumbAsm = v20r.ThumbAsm


def build_helper_sync_shoot_btn() -> bytes:
    """
    void helper_sync_shoot_btn(void)
      - Loads scroll = [SRAM_DRAWER_SCROLL]; guards non-null & lv_obj_is_valid.
      - shoot_btn = lv_obj_get_child(scroll, -2), shoot_lbl = lv_obj_get_child(shoot_btn, 0).
      - mode = (SRAM_SYS_FLAGS >> 28) & 3 (clamp >= 3 -> 0):
          * 0 (默认): bg #242424, border #3A3A3A, "默认"
          * 1 (单拍): bg #1A332A, border #2ECC71, "单拍"
          * 2 (群拍): bg #3D2B00, border #FD9F0A, "群拍"
    """
    a = ThumbAsm(VA_HELPER_SYNC_SHOOT_BTN)
    a.push([3, 4, 5, 6, 7], lr=True)   # 24 B aligned
    a.ldr_lit(0, SRAM_DRAWER_SCROLL)
    a.ldr_imm(4, 0, 0)                 # r4 = scroll
    a.cmp_imm(4, 0); a.bcc_w("done", "eq")
    a.mov(0, 4); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc_w("done", "eq")

    # shoot_btn = lv_obj_get_child(scroll, -2)
    a.mov(0, 4)
    a.mvn_imm(1, 1)                    # -2
    a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(5, 0)                        # r5 = shoot_btn
    a.cmp_imm(5, 0); a.bcc_w("done", "eq")

    # shoot_lbl = lv_obj_get_child(shoot_btn, 0)
    a.mov(0, 5); a.movs(1, 0)
    a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(6, 0)                        # r6 = shoot_lbl
    a.cmp_imm(6, 0); a.bcc_w("done", "eq")

    a.ldr_lit(0, SRAM_SYS_FLAGS); a.ldr_imm(0, 0, 0)
    a.lsrs_imm(3, 0, SHOOT_SHIFT)
    a.and_imm(3, 3, 3)
    a.cmp_imm(3, 2); a.bcc("m_ok", "ls")
    a.movs(3, 0)
    a.label("m_ok")

    a.cmp_imm(3, 1); a.bcc("m_single", "eq")
    a.cmp_imm(3, 2); a.bcc("m_group", "eq")

    # 默认 (0)
    a.ldr_lit(4, 0x00242424)
    a.ldr_lit(7, 0x003A3A3A)
    a.b("apply")

    # 单拍 (1)
    a.label("m_single")
    a.ldr_lit(4, 0x001A332A)
    a.ldr_lit(7, 0x002ECC71)
    a.b("apply")

    # 群拍 (2)
    a.label("m_group")
    a.ldr_lit(4, 0x003D2B00)
    a.ldr_lit(7, 0x00FD9F0A)

    a.label("apply")
    a.ldr_lit(1, VA_STR_SHOOT_MODES)
    a.lsls_imm(3, 3, 3)                # mode * 8
    a.add_reg(1, 1, 3)
    a.push([1, 3], lr=False)           # 8 B aligned
    a.mov(0, 4); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 5); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.mov(0, 7); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 5); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_COL)
    a.pop([1, 3], pc=False)
    a.mov(0, 6); a.bl(FN_LV_LABEL_SET_TEXT)

    a.label("done")
    a.pop([3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_cb_shoot_btn() -> bytes:
    """
    LV_EVENT_CLICKED (code == 4) callback:
      - Cycles shoot_mode: 0 -> 1 -> 2 -> 0 in SRAM_SYS_FLAGS bits 28..29.
      - Transitioning FROM 2 (群拍) to 0/1 invalidates RF mode & power shadows (0xFE x 5).
      - Sets EEPROM dirty flag [0x2000081C + 4] = 1.
      - Calls VA_HELPER_SYNC_SHOOT_BTN().
    """
    a = ThumbAsm(VA_CB_SHOOT_BTN)
    a.push([4, 5, 6], lr=True)         # 16 B aligned
    a.bl(FN_LV_EVT_GET_CODE)
    a.cmp_imm(0, 4); a.bcc("done", "ne")

    a.ldr_lit(4, SRAM_SYS_FLAGS)
    a.ldr_imm(5, 4, 0)
    a.lsrs_imm(6, 5, SHOOT_SHIFT)
    a.and_imm(6, 6, 3)                 # r6 = old_mode
    a.adds_imm3(0, 6, 1)               # new_mode = old_mode + 1
    a.cmp_imm(0, 3); a.bcc("no_wrap", "lo")
    a.movs(0, 0)
    a.label("no_wrap")

    a.ldr_lit(1, SHOOT_MASK)
    a.bics_reg(5, 1)
    a.lsls_imm(2, 0, SHOOT_SHIFT)
    a.orrs_reg(5, 2)
    a.str_imm(5, 4, 0)

    # Leaving 群拍 (old_mode == 2) -> invalidate RF shadows so main poll pushes pending tweaks
    a.cmp_imm(6, 2); a.bcc("no_inv", "ne")
    a.ldr_lit(0, RAM_RF_SHADOW_MODE)
    a.ldr_lit(1, RAM_RF_SHADOW_PWR)
    a.movs(2, 0xFE); a.movs(3, 0)
    a.label("inv")
    a.strb_reg(2, 0, 3); a.strb_reg(2, 1, 3)
    a.adds_imm8(3, 1); a.cmp_imm(3, 5); a.bcc("inv", "lo")
    a.label("no_inv")

    # Set EEPROM dirty flag
    a.ldr_lit(0, RAM_EEPROM_MGR)
    a.movs(1, 1)
    a.strb_imm(1, 0, 4)

    a.bl(VA_HELPER_SYNC_SHOOT_BTN)

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()[0]


def build_stub_drawer_build_shoot() -> bytes:
    """
    Hooked at 0x080AA7C2 (`bl FN_LV_OBJ_CLR_FLAG` for bottom spacer, BEFORE `roll_btn` creation).
    Entry: r6 = drawer_scroll. Preserves r4..r9 and 8-byte SP alignment.
    Creates `shoot_btn` (148x60 @ TOP_LEFT(162, 220)) as child -2 (leaving `roll_btn` as child -1!).
    """
    a = ThumbAsm(VA_STUB_DRAWER_BUILD_SHOOT)
    a.push([4, 5, 6, 7, 8, 9], lr=True)  # 28 B + 20 B = 48 B (8 B aligned)
    a.sub_sp(0x14)
    a.bl(FN_LV_OBJ_CLR_FLAG)             # exact original call for spacer

    a.mov(0, 6); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.movs(1, 148); a.movs(2, 60); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 220); a.movs(2, 162); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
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
    a.movs(1, 2); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_FLAG)  # CLICKABLE = 2
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_SHOOT_BTN | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX)
    a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_SHOOT_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_SHOOT_MODES); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)

    # NOTE: VA_HELPER_SYNC_SHOOT_BTN must run AFTER roll_btn is created (via VA_STUB_SYNC_ROW4
    # at 0x080AA884) so lv_obj_get_child(scroll, -2) resolves to shoot_btn instead of the spacer.

    a.add_sp(0x14)
    a.pop([4, 5, 6, 7, 8, 9], pc=True)
    return a.build()[0]


def build_stub_sync_row4() -> bytes:
    """Hooked at 0x080AA884 (after both shoot_btn [child -2] and roll_btn [child -1] exist)."""
    a = ThumbAsm(VA_STUB_SYNC_ROW4)
    a.push([4], lr=True)               # 8 B aligned
    a.bl(VA_HELPER_SYNC_ROLL_BTN)
    a.bl(VA_HELPER_SYNC_SHOOT_BTN)
    a.pop([4], pc=True)
    return a.build()[0]


def build_eeprom_stubs():
    # Pack: hooked at 0x080AA29E (replaces `b.w 0x080A5260`). Stores bits 28..29 -> ext_buf[+4] bits 5..6.
    ap = ThumbAsm(VA_STUB_EEPROM_PACK_SHOOT)
    ap.push([0, 1, 2, 3], lr=False)
    ap.ldr_lit(1, SRAM_SYS_FLAGS); ap.ldr_imm(1, 1, 0)
    ap.lsrs_imm(1, 1, SHOOT_SHIFT)
    ap.and_imm(1, 1, 3)
    ap.lsls_imm(1, 1, 5)               # bits 5..6
    ap.ldr_lit(2, SRAM_EXT_EEPROM_BUF)
    ap.ldrb_imm(3, 2, 4)
    ap.bic_imm(3, 3, 0x60)             # clear bits 5..6, preserve bits 0..4 (beep) and bit 7
    ap.orrs_reg(3, 1)
    ap.strb_imm(3, 2, 4)
    ap.pop([0, 1, 2, 3], pc=False)
    ap.b_w(VA_V182_EXT_PACK)

    # Unpack: hooked at 0x080A5B62 (replaces `bl VA_STUB_EEPROM_UNPK_BEEP`).
    au = ThumbAsm(VA_STUB_EEPROM_UNPK_SHOOT)
    au.push([3], lr=True)
    au.bl(VA_STUB_EEPROM_UNPK_BEEP)
    au.ldr_lit(0, SRAM_EXT_EEPROM_BUF); au.ldrb_imm(0, 0, 4)
    au.lsrs_imm(0, 0, 5)
    au.and_imm(0, 0, 3)
    au.cmp_imm(0, 2); au.bcc("ok", "ls")
    au.movs(0, 0)
    au.label("ok")
    au.lsls_imm(0, 0, SHOOT_SHIFT)
    au.ldr_lit(1, SRAM_SYS_FLAGS); au.ldr_imm(2, 1, 0)
    au.ldr_lit(3, SHOOT_MASK)
    au.bics_reg(2, 3)
    au.orrs_reg(2, 0)
    au.str_imm(2, 1, 0)
    au.pop([3], pc=True)
    return ap.build()[0], au.build()[0]


def build_rf_hooks():
    # Hook A: 0x0802746A (`ldrb r0, [r7]; cmp r0, #3`).
    # Must preserve r1..r12 and return APSR matching `cmp r0, #3`!
    a_poll = ThumbAsm(VA_STUB_POLL_SHOOT_GATE)
    a_poll.push([1, 2], lr=False)
    a_poll.ldrb_imm(0, 7, 0)
    a_poll.cmp_imm(0, 3)
    a_poll.bcc("out", "ne")
    a_poll.ldr_lit(1, SRAM_SYS_FLAGS); a_poll.ldr_imm(1, 1, 0)
    a_poll.lsrs_imm(1, 1, SHOOT_SHIFT)
    a_poll.and_imm(1, 1, 3)
    a_poll.cmp_imm(1, 2)
    a_poll.bcc("out", "ne")
    a_poll.movs(0, 0)                  # force Z=0 so `it ne; popne.w` exits idle diff loop
    a_poll.label("out")
    a_poll.pop([1, 2], pc=False)
    a_poll.cmp_imm(0, 3)
    a_poll.h(0x4770)                   # bx lr

    # Hook B: 0x0802988E (`bl FN_RF_SEND_A9`). In 群拍 (2), call 0x0802DA64 instead.
    a_c0 = ThumbAsm(VA_STUB_SHUTTER_C0)
    a_c0.push([0, 1], lr=False)
    a_c0.ldr_lit(0, SRAM_SYS_FLAGS); a_c0.ldr_imm(0, 0, 0)
    a_c0.lsrs_imm(0, 0, SHOOT_SHIFT); a_c0.and_imm(0, 0, 3)
    a_c0.cmp_imm(0, 2)
    a_c0.pop([0, 1], pc=False)
    a_c0.bcc("is_grp", "eq")
    a_c0.b_w(FN_RF_SEND_A9)
    a_c0.label("is_grp")
    a_c0.b_w(FN_SHUTTER_DA64)

    # Hook C: 0x080298A6 (`bl 0x0802DA64`). In 单拍 (1), skip redundant resend.
    a_da = ThumbAsm(VA_STUB_SHUTTER_DA64)
    a_da.push([0, 1], lr=False)
    a_da.ldr_lit(0, SRAM_SYS_FLAGS); a_da.ldr_imm(0, 0, 0)
    a_da.lsrs_imm(0, 0, SHOOT_SHIFT); a_da.and_imm(0, 0, 3)
    a_da.cmp_imm(0, 1)
    a_da.pop([0, 1], pc=False)
    a_da.bcc("skip", "eq")
    a_da.b_w(FN_SHUTTER_DA64)
    a_da.label("skip")
    a_da.h(0x4770)

    # Hook D: 0x08029942 (`bleq 0x08018E84` inside `ittt eq`). In 单拍 (1), skip tx_full_sync.
    a_fs = ThumbAsm(VA_STUB_SHUTTER_FULLSYNC)
    a_fs.push([0, 1], lr=False)
    a_fs.ldr_lit(0, SRAM_SYS_FLAGS); a_fs.ldr_imm(0, 0, 0)
    a_fs.lsrs_imm(0, 0, SHOOT_SHIFT); a_fs.and_imm(0, 0, 3)
    a_fs.cmp_imm(0, 1)
    a_fs.pop([0, 1], pc=False)
    a_fs.bcc("skip", "eq")
    a_fs.b_w(FN_TX_FULL_SYNC)
    a_fs.label("skip")
    a_fs.h(0x4770)

    # Hook E: 0x08029C6E (`bl FN_RF_SEND_A9`, r0=grp, r1=0xBC, r2=pwr).
    # In 单拍 (1), skip if shadow_pwr[grp] == pwr; else update shadow and send.
    a_bc = ThumbAsm(VA_STUB_SHUTTER_BC)
    a_bc.push([0, 1, 2, 3], lr=False)
    a_bc.ldr_lit(3, SRAM_SYS_FLAGS); a_bc.ldr_imm(3, 3, 0)
    a_bc.lsrs_imm(3, 3, SHOOT_SHIFT); a_bc.and_imm(3, 3, 3)
    a_bc.cmp_imm(3, 1); a_bc.bcc("send_it", "ne")
    a_bc.cmp_imm(0, 5); a_bc.bcc("send_it", "hs")
    a_bc.ldr_lit(3, RAM_RF_SHADOW_PWR)
    a_bc.ldrb_reg(1, 3, 0)             # r1 = shadow_pwr[grp]
    a_bc.cmp_reg(1, 2)
    a_bc.bcc("skip_it", "eq")
    a_bc.strb_reg(2, 3, 0)             # update shadow_pwr[grp] = new pwr
    a_bc.label("send_it")
    a_bc.pop([0, 1, 2, 3], pc=False)
    a_bc.b_w(FN_RF_SEND_A9)
    a_bc.label("skip_it")
    a_bc.pop([0, 1, 2, 3], pc=False)
    a_bc.h(0x4770)

    return a_poll.build()[0], a_c0.build()[0], a_da.build()[0], a_fs.build()[0], a_bc.build()[0]


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    orig = open(SRC_ORIG_BIN, "rb").read()
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5, "Original MD5 mismatch!"
    src = open(SRC_V20R_BIN, "rb").read()
    assert len(src) == TOTAL_SIZE
    assert hashlib.md5(src[:BODY_SIZE]).hexdigest() == V20R_BODY_MD5, "Base v2.0_rollcall MD5 mismatch!"

    buf = bytearray(src)
    report = [
        "Godox iT32 V1.18 Patch Report — Stage 7: v2.0_shoot",
        f"Base: beta/v2.0_rollcall/iT32_V1.18.bin (Body MD5: {V20R_BODY_MD5})",
    ]

    def put_free(va: int, data: bytes, desc: str):
        assert 0x080AA9A0 <= va and va + len(data) <= 0x080AC000, f"{desc} out of budget!"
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

    # 1. Strings & custom 5-glyph regular 4bpp font (单, 拍, 群, 认, 默)
    strs = b"".join(s.encode("utf-8").ljust(8, b"\x00") for s in ["默认", "单拍", "群拍"])
    assert len(strs) == 24
    put_free(VA_STR_SHOOT_MODES, strs, "STR_SHOOT_MODES[3]")

    font_shoot = v18p.build_custom_4bpp_font(
        VA_FONT_SHOOT_20,
        list("默认单拍群"),
        px_height=19, line_height=24, base_line=5, weight=400, cjk_adv_px=19,
    )
    assert VA_FONT_SHOOT_20 + len(font_shoot) <= VA_HELPER_SYNC_SHOOT_BTN, \
        f"FONT_SHOOT_20 overflow: {len(font_shoot)} B"
    put_free(VA_FONT_SHOOT_20, font_shoot, "FONT_SHOOT_20 Regular (5 glyphs: 单,拍,群,认,默)")

    # 2. UI helpers, callback, drawer build hook
    put_free(VA_HELPER_SYNC_SHOOT_BTN, build_helper_sync_shoot_btn(), "HELPER_SYNC_SHOOT_BTN")
    put_free(VA_CB_SHOOT_BTN, build_cb_shoot_btn(), "CB_SHOOT_BTN")
    put_free(VA_STUB_DRAWER_BUILD_SHOOT, build_stub_drawer_build_shoot(), "STUB_DRAWER_BUILD_SHOOT")
    put_free(VA_STUB_SYNC_ROW4, build_stub_sync_row4(), "STUB_SYNC_ROW4 (sync roll + shoot)")

    # 3. EEPROM stubs
    b_ep, b_eu = build_eeprom_stubs()
    put_free(VA_STUB_EEPROM_PACK_SHOOT, b_ep, "STUB_EEPROM_PACK_SHOOT")
    put_free(VA_STUB_EEPROM_UNPK_SHOOT, b_eu, "STUB_EEPROM_UNPK_SHOOT")

    # 4. RF behavior hooks
    b_poll, b_c0, b_da, b_fs, b_bc = build_rf_hooks()
    put_free(VA_STUB_POLL_SHOOT_GATE, b_poll, "STUB_POLL_SHOOT_GATE")
    put_free(VA_STUB_SHUTTER_C0, b_c0, "STUB_SHUTTER_C0")
    put_free(VA_STUB_SHUTTER_DA64, b_da, "STUB_SHUTTER_DA64")
    put_free(VA_STUB_SHUTTER_FULLSYNC, b_fs, "STUB_SHUTTER_FULLSYNC")
    put_free(VA_STUB_SHUTTER_BC, b_bc, "STUB_SHUTTER_BC")

    # 5. Patch hook sites
    put_patch(0x080AA7CE, "40f22a11", bytes.fromhex("8e2100bf"), "Roll Call btn width 298 -> 142")
    put_patch(0x080AA7C2, "a1f77cfc", enc_bl(0x080AA7C2, VA_STUB_DRAWER_BUILD_SHOOT), "Build shoot_btn (child -2)")
    put_patch(0x080AA884, "fff76cfe", enc_bl(0x080AA884, VA_STUB_SYNC_ROW4), "Sync Row 4 after both btns exist")
    put_patch(0x080AA29E, "faf7dfbf", enc_bw(0x080AA29E, VA_STUB_EEPROM_PACK_SHOOT), "EEPROM pack shoot_mode bits 37..38")
    put_patch(0x080A5B62, "04f0adfb", enc_bl(0x080A5B62, VA_STUB_EEPROM_UNPK_SHOOT), "EEPROM unpack shoot_mode bits 37..38")
    put_patch(0x0802746A, "38780328", enc_bl(0x0802746A, VA_STUB_POLL_SHOOT_GATE), "Idle poll silence in 群拍")
    put_patch(0x0802988E, "f9f795fa", enc_bl(0x0802988E, VA_STUB_SHUTTER_C0), "Shutter C0 -> full push in 群拍")
    put_patch(0x080298A6, "04f0ddf8", enc_bl(0x080298A6, VA_STUB_SHUTTER_DA64), "Shutter DA64 skip in 单拍")
    put_patch(0x08029942, "eff79ffa", enc_bl(0x08029942, VA_STUB_SHUTTER_FULLSYNC), "Shutter full_sync skip in 单拍")
    put_patch(0x08029C6E, "f9f7a5f8", enc_bl(0x08029C6E, VA_STUB_SHUTTER_BC), "Shutter 0xBC smart skip in 单拍")

    # Safety assertions
    assert struct.unpack_from("<I", buf, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78, "Boot SRAM ceiling changed!"
    assert buf[:0x280] == orig[:0x280], "Vector table modified!"
    assert buf[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "IGBT LUT modified!"
    assert buf[0x0A0000:BODY_SIZE] == src[0x0A0000:BODY_SIZE], "X5 sub-firmwares changed vs v2.0_rollcall!"
    assert buf[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:], "Footer metadata modified!"

    # Recompute Body MD5
    body_md5_raw = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_raw
    body_md5 = body_md5_raw.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    diff_vs_v20r = sum(1 for a, b in zip(src[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    p_end = 0x080ABFFF - FLASH_BASE
    while p_end >= (0x080AA9A0 - FLASH_BASE) and buf[p_end] == 0xFF:
        p_end -= 1
    free_start = FLASH_BASE + p_end + 1
    free_bytes = (0x080ABFFF - FLASH_BASE) - p_end

    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    report.append(f"Diff vs v2.0_rollcall: {diff_vs_v20r} B | Diff vs stock: {diff_vs_orig} B")
    report.append(f"Free Flash after Stage 7: 0x{free_start:08X}..0x080ABFFF ({free_bytes} B)")
    report.append(f"Body MD5: {body_md5}")
    report.append(f"Full MD5: {full_md5}")
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    print("\n".join(report))


if __name__ == "__main__":
    main()
