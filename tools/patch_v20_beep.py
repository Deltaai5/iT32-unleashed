#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — Stage 5: v2.0_beep
  (Per-Group Wireless Buzzer "Beep" Toggle in TX Double-Tap Popup + EEPROM + Presets + Undo/Redo)
  Builds cleanly on top of `beta/v2.0_full/iT32_V1.18.bin`
  (Body MD5: `f38f108fde782b861802b1e3e9d6cd75`)
  and outputs ONLY to `beta/v2.0_beep/iT32_V1.18.bin`.

  Key design (0 B extra static SRAM, 0 B new font, 0 B X5 diff vs v2.0_full,
  boot SRAM ceiling `0x0809D11C == 0x2001FF78` UNCHANGED):
    1) State & Polarity:
       - 5-bit `beep_off_mask` in `SRAM_SYS_FLAGS (0x2001FE7C)` bits 14..18 (`0x0007C000`).
       - `0 = Beep ON` (default, white text), `1 = Beep OFF` (gray text).
       - 100% backward compatible with untouched EEPROM, existing saved Presets, and zero-init SRAM.
       - RF/local sync (`VA_HELPER_BEEP_SEND(grp, beep_off)`):
           * Non-Canon local M (`grp == 0 && [0x200000BC] != 1`): writes `(beep_off ^ 1)` to `[0x2000153C]`.
           * Wireless group: calls `FN_RF_SEND_A9(grp, 0xD4, (beep_off ^ 1))` (`0x08022DBC`).
    2) Double-Tap Popup Row 3 Layout (`popup_card` 290x152 px, Row 3 y=102, h=38):
       - `popup_zoom_btn`  resized/moved in-place: 84x38  @ TOP_LEFT (10, 102)
       - `popup_beep_btn`  new middle button:      68x38  @ TOP_LEFT (100, 102) — last child of `popup_card`
       - `popup_minp_btn`  resized/moved in-place: 106x38 @ TOP_LEFT (174, 102)
       - Total width: 10 + 84 + 6 + 68 + 6 + 106 + 10 = 290 px.
       - Text "Beep" (stock font `0x0806FFD0`), bg `#2D2D2D`, white `#FFFFFF` (ON) / gray `#666666` (OFF).
       - Strictly `selector=0`, zero `LV_STYLE_OPA` (`0x0804FE4C`) usage.
    3) EEPROM Persistence (v1.8.2 111-bit pool bits 32..36 = `[SRAM_EXT_EEPROM_BUF + 4]` bits 0..4):
       - Pack hook at `0x080A8602` (`b.w 0x080A5260` -> `b.w VA_STUB_EEPROM_PACK_BEEP`).
       - Unpack hook at `0x080A5B62` (`bl 0x080A8640` -> `bl VA_STUB_EEPROM_UNPK_BEEP`).
       - Does NOT auto-send RF on boot.
    4) 6-Group Preset Save & Apply (bit 7 of `b2` in each 20 B preset slot; 0 extra Sector 2 bytes):
       - Save hook at `0x080A65DA` (`strb r3, [r4, #2]; ldr.w r0, [pc, #0x60]` -> `bl VA_STUB_PRESET_SAVE_BEEP; nop`).
       - Apply hook at `0x080A67DE` (`ldrb r0, [r4, #2]; cmp r0, #0x12; bls; movs r0, #9` -> `bl VA_STUB_PRESET_APPLY_BEEP; nop; nop`).
    5) Undo / Redo Snapshot Capture, 16-Byte Compare & Restore (byte 15 of 16 B slot; 0 extra SRAM):
       - Capture hook at `0x080A93EC` (`movs r0, #0; strb r0, [r4]` -> `b.w VA_STUB_UNDO_CAPTURE_BEEP`).
       - Upgrade 15-byte compare to full 16-byte compare at `0x080A99DA` (`CB_UNDO_BTN`) and `0x080A9BDE` (`POLL_FULL`).
       - Restore hook at `0x080A95BA` (`bl 0x080A2870` -> `bl VA_STUB_UNDO_RESTORE_BEEP`).
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v20_solo_lock as v20l
from patch_v20_solo_lock import enc_bl, enc_bw

SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V20F_BIN = os.path.join(ROOT, "beta", "v2.0_full", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v2.0_beep")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V20F_BODY_MD5 = "f38f108fde782b861802b1e3e9d6cd75"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# ---- Existing RAM / SRAM Symbols ----
RAM_BRAND            = 0x200000BC  # 1 = Canon, other = non-Canon (M,A..D)
RAM_EEPROM_MGR       = 0x2000081C  # +4 dirty flag
RAM_LOCAL_BEEP       = 0x2000153C  # 0x2000152C + 0x10 (1 = ON, 0 = OFF)

SRAM_SYS_FLAGS       = 0x2001FE7C  # bits 14..18 = beep_off_mask (0x0007C000)
SRAM_PM_STATE        = 0x2001FE84  # +3 (0x2001FE87) popup_grp, +0x14 (0x2001FE98) popup_card
SRAM_POPUP_GRP       = 0x2001FE87
SRAM_POPUP_CARD      = 0x2001FE98
SRAM_TX_GRP_ZOOM     = 0x2001FEBA
SRAM_EXT_EEPROM_BUF  = 0x2001FEDC  # 16 B; byte +4..+7 holds bits 32..63

# ---- Stock Firmware / LVGL v8.2 Functions ----
FN_RF_SEND_A9        = 0x08022DBC  # rf_send(grp, cmd, val)
FN_LV_COLOR_HEX      = 0x08042A7C
FN_LV_EVT_GET_CODE   = 0x08047854
FN_LV_GRP_REM_OBJ    = 0x0804860C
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
FN_LV_SET_BORDER_W   = 0x0804FE0C
FN_LV_SET_PAD_ALL    = 0x0804FE82
FN_LV_SET_RADIUS     = 0x0804FED8
FN_LV_SET_TEXT_COL   = 0x0804FEEC
FN_UI_CREATE_LABEL   = 0x0805745C
VA_FONT_STOCK_24     = 0x0806FFD0

# ---- Existing Patch Helpers ----
VA_V18_UPD_VAL          = 0x080A2870
VA_V182_EXT_PACK        = 0x080A5260
VA_HELPER_POPUP_SYNC_MINP = 0x080A46D0
VA_STUB_EEPROM_UNPK_LOCK  = 0x080A8640

# ---- Stage 5 Flash Layout (within verified free 0xFF region 0x080AA000..0x080AA7FF) ----
VA_STR_BEEP               = 0x080AA000  # "Beep\0\0\0\0" (8 B)
VA_HELPER_BEEP_SEND       = 0x080AA010
VA_HELPER_SYNC_BEEP_UI    = 0x080AA050
VA_HELPER_POPUP_SYNC_BEEP = 0x080AA0E0
VA_CB_BEEP_BTN_CLICK      = 0x080AA100
VA_STUB_POPUP_BUILD_BEEP  = 0x080AA180
VA_STUB_EEPROM_PACK_BEEP  = 0x080AA280
VA_STUB_EEPROM_UNPK_BEEP  = 0x080AA2C0
VA_STUB_PRESET_SAVE_BEEP  = 0x080AA300
VA_STUB_PRESET_APPLY_BEEP = 0x080AA340
VA_STUB_UNDO_CAPTURE_BEEP = 0x080AA3C0
VA_STUB_UNDO_RESTORE_BEEP = 0x080AA400

BEEP_FLAG_SHIFT = 14
BEEP_FLAG_MASK  = 0x0007C000  # bits 14..18 (5 bits)


class ThumbAsm(v20l.ThumbAsm):
    def eors_reg(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0x4040 | (rm << 3) | rd)

    def mvn_imm(self, rd: int, imm8: int):
        # MVN.W Rd, #imm8 (T1 modified immediate)
        self.w(0xF06F, (rd << 8) | (imm8 & 0xFF))

    def eor_imm(self, rd: int, rn: int, imm8: int):
        # EOR.W Rd, Rn, #imm8
        self.w(0xF080 | rn, (rd << 8) | (imm8 & 0xFF))


def build_helper_beep_send() -> bytes:
    """
    void helper_beep_send(uint32_t grp, uint32_t beep_off)
      - grp >= 5 -> return
      - val = (beep_off ^ 1) & 1  (1=ON, 0=OFF)
      - if grp == 0 && [RAM_BRAND] != 1: [RAM_LOCAL_BEEP] = val
      - else: FN_RF_SEND_A9(grp, 0xD4, val)
    Preserves r4..r11 (AAPCS compliant).
    """
    a = ThumbAsm(VA_HELPER_BEEP_SEND)
    a.push([4], lr=True)               # 8 B aligned
    a.cmp_imm(0, 5)
    a.bcc("done", "hs")
    # r2 = val = (r1 ^ 1) & 1
    a.and_imm(1, 1, 1)
    a.eor_imm(2, 1, 1)
    # Check non-Canon local M group (grp == 0 && brand != 1)
    a.cmp_imm(0, 0)
    a.bcc("send_rf", "ne")
    a.ldr_lit(3, RAM_BRAND)
    a.ldrb_imm(3, 3, 0)
    a.cmp_imm(3, 1)
    a.bcc("send_rf", "eq")
    a.ldr_lit(3, RAM_LOCAL_BEEP)
    a.strb_imm(2, 3, 0)
    a.b("done")

    a.label("send_rf")
    a.movs(1, 0xD4)
    a.bl(FN_RF_SEND_A9)

    a.label("done")
    a.pop([4], pc=True)
    return a.build()[0]


def build_helper_sync_beep_ui() -> bytes:
    """
    void helper_sync_beep_ui(void)
      - popup_card = [SRAM_POPUP_CARD] (0x2001FE98)
      - Validates popup_card != 0 && lv_obj_is_valid(popup_card)
      - beep_btn = lv_obj_get_child(popup_card, -1) (always last child of popup_card)
      - beep_lbl = lv_obj_get_child(beep_btn, 0)
      - Clears HIDDEN flag on beep_btn
      - Sets beep_lbl text color (selector=0): #FFFFFF if beep_off==0 (ON), #666666 if beep_off==1 (OFF)
    """
    a = ThumbAsm(VA_HELPER_SYNC_BEEP_UI)
    a.push([4, 5, 6], lr=True)         # 16 B aligned
    a.ldr_lit(0, SRAM_POPUP_CARD)
    a.ldr_imm(4, 0, 0)                 # r4 = popup_card
    a.cmp_imm(4, 0)
    a.bcc("done", "eq")
    a.mov(0, 4)
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")

    # beep_btn = lv_obj_get_child(popup_card, -1)
    a.mov(0, 4)
    a.mvn_imm(1, 0)                    # -1
    a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(5, 0)                        # r5 = beep_btn
    a.cmp_imm(5, 0)
    a.bcc("done", "eq")

    # beep_lbl = lv_obj_get_child(beep_btn, 0)
    a.mov(0, 5)
    a.movs(1, 0)
    a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(6, 0)                        # r6 = beep_lbl
    a.cmp_imm(6, 0)
    a.bcc("done", "eq")

    # Ensure visible (clear LV_OBJ_FLAG_HIDDEN = 1)
    a.mov(0, 5)
    a.movs(1, 1)
    a.bl(FN_LV_OBJ_CLR_FLAG)

    # Read grp = [SRAM_POPUP_GRP] (< 5)
    a.ldr_lit(0, SRAM_POPUP_GRP)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 5)
    a.bcc("grp_ok", "lo")
    a.movs(0, 0)
    a.label("grp_ok")
    a.ldr_lit(1, SRAM_SYS_FLAGS)
    a.ldr_imm(1, 1, 0)
    a.adds_imm8(0, BEEP_FLAG_SHIFT)
    a.lsrs_reg(1, 0)
    a.and_imm(1, 1, 1)
    a.cmp_imm(1, 0)
    a.bcc("is_off", "ne")
    a.ldr_lit(0, 0x00FFFFFF)           # ON: white text
    a.b("apply_col")
    a.label("is_off")
    a.ldr_lit(0, 0x00666666)           # OFF: gray text
    a.label("apply_col")
    a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0)
    a.mov(0, 6)
    a.movs(2, 0)                       # selector = 0
    a.bl(FN_LV_SET_TEXT_COL)

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()[0]


def build_helper_popup_sync_beep() -> bytes:
    """Hooked at 0x0809EB36: calls VA_HELPER_POPUP_SYNC_MINP then VA_HELPER_SYNC_BEEP_UI."""
    a = ThumbAsm(VA_HELPER_POPUP_SYNC_BEEP)
    a.push([4], lr=True)               # 8 B aligned
    a.bl(VA_HELPER_POPUP_SYNC_MINP)
    a.bl(VA_HELPER_SYNC_BEEP_UI)
    a.pop([4], pc=True)
    return a.build()[0]


def build_cb_beep_btn_click() -> bytes:
    """
    LV_EVENT_CLICKED (code == 4) callback for popup_beep_btn:
      - Reads grp = [SRAM_POPUP_GRP] (< 5)
      - Toggles bit (14 + grp) in SRAM_SYS_FLAGS
      - Calls VA_HELPER_BEEP_SEND(grp, new_bit)
      - Sets EEPROM dirty flag [0x2000081C + 4] = 1
      - Calls VA_HELPER_SYNC_BEEP_UI()
    """
    a = ThumbAsm(VA_CB_BEEP_BTN_CLICK)
    a.push([4, 5, 6], lr=True)         # 16 B aligned
    a.bl(FN_LV_EVT_GET_CODE)
    a.cmp_imm(0, 4)                    # LV_EVENT_CLICKED = 4
    a.bcc("done", "ne")

    a.ldr_lit(0, SRAM_POPUP_GRP)
    a.ldrb_imm(4, 0, 0)                # r4 = grp
    a.cmp_imm(4, 5)
    a.bcc("done", "hs")

    # Toggle bit (14 + r4) in SRAM_SYS_FLAGS
    a.ldr_lit(5, SRAM_SYS_FLAGS)
    a.ldr_imm(6, 5, 0)
    a.movs(1, 1)
    a.mov(2, 4)
    a.adds_imm8(2, BEEP_FLAG_SHIFT)
    a.lsls_reg(1, 2)
    a.eors_reg(6, 1)
    a.str_imm(6, 5, 0)

    # new_bit = (r6 >> (14 + r4)) & 1
    a.lsrs_reg(6, 2)
    a.and_imm(1, 6, 1)
    a.mov(0, 4)
    a.bl(VA_HELPER_BEEP_SEND)

    # Set EEPROM dirty flag
    a.ldr_lit(0, RAM_EEPROM_MGR)
    a.movs(1, 1)
    a.strb_imm(1, 0, 4)

    a.bl(VA_HELPER_SYNC_BEEP_UI)

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()[0]


def build_stub_popup_build_beep() -> bytes:
    """
    Hooked at 0x080A45FA (`bl FN_LV_GRP_REM_OBJ` inside STUB_POPUP_BUILD_MINP).
    Entry: r0 = popup_minp_btn, r5 = popup_card (290x152), r6 = SRAM_MINP_BASE, r7 = popup_minp_btn.
    Creates `popup_beep_btn` (68x38 @ TOP_LEFT (100, 102)) as last child of `popup_card` (0 B extra SRAM).
    """
    a = ThumbAsm(VA_STUB_POPUP_BUILD_BEEP)
    a.push([4, 5, 6, 7, 8], lr=True)   # 24 B
    a.sub_sp(0x10)                     # +16 B = 40 B (8 B SP aligned)
    a.bl(FN_LV_GRP_REM_OBJ)            # exact original call for popup_minp_btn

    # Create popup_beep_btn inside popup_card (r5)
    a.mov(0, 5)
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(4, 0)                        # r4 = popup_beep_btn
    a.movs(1, 68); a.movs(2, 38); a.mov(0, 4); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 102); a.movs(2, 100); a.movs(1, 1); a.mov(0, 4); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 8); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_PAD_ALL)
    a.ldr_lit(0, 0x002D2D2D); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BG_OPA)
    a.mov_w_imm(1, 0x8110); a.mov(0, 4); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.movs(1, 2); a.mov(0, 4); a.bl(FN_LV_OBJ_ADD_FLAG)   # CLICKABLE = 2
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_BEEP_BTN_CLICK | 1); a.mov(0, 4)
    a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)

    # Child 0 label: "Beep" centered in stock 24px font, white (synced on open)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX)
    a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_STOCK_24); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_BEEP); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 4)
    a.bl(FN_UI_CREATE_LABEL)

    a.add_sp(0x10)
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()[0]


def build_stub_eeprom_pack_beep() -> bytes:
    """Hooked at 0x080A8602 (`b.w 0x080A5260`). Copies bits 14..18 -> ext_buf[+4] bits 0..4."""
    a = ThumbAsm(VA_STUB_EEPROM_PACK_BEEP)
    a.push([0, 1, 2, 3], lr=False)
    a.ldr_lit(1, SRAM_SYS_FLAGS)
    a.ldr_imm(1, 1, 0)
    a.lsrs_imm(1, 1, BEEP_FLAG_SHIFT)
    a.and_imm(1, 1, 0x1F)
    a.ldr_lit(2, SRAM_EXT_EEPROM_BUF)
    a.ldrb_imm(3, 2, 4)
    a.bic_imm(3, 3, 0x1F)              # preserve upper 3 bits of byte +4
    a.orrs_reg(3, 1)
    a.strb_imm(3, 2, 4)
    a.pop([0, 1, 2, 3], pc=False)
    a.b_w(VA_V182_EXT_PACK)
    return a.build()[0]


def build_stub_eeprom_unpk_beep() -> bytes:
    """Hooked at 0x080A5B62 (`bl 0x080A8640`). Restores ext_buf[+4] bits 0..4 -> SRAM_SYS_FLAGS bits 14..18."""
    a = ThumbAsm(VA_STUB_EEPROM_UNPK_BEEP)
    a.push([3], lr=True)               # 8 B aligned
    a.bl(VA_STUB_EEPROM_UNPK_LOCK)
    a.ldr_lit(0, SRAM_EXT_EEPROM_BUF)
    a.ldrb_imm(0, 0, 4)
    a.and_imm(0, 0, 0x1F)
    a.lsls_imm(0, 0, BEEP_FLAG_SHIFT)
    a.ldr_lit(1, SRAM_SYS_FLAGS)
    a.ldr_imm(2, 1, 0)
    a.ldr_lit(3, BEEP_FLAG_MASK)
    a.bics_reg(2, 3)
    a.orrs_reg(2, 0)
    a.str_imm(2, 1, 0)
    a.pop([3], pc=True)
    return a.build()[0]


def build_stub_preset_save_beep() -> bytes:
    """
    Hooked at 0x080A65DA (replaces `strb r3, [r4, #2]; ldr.w r0, [pc, #0x60]` -> 0x2001FEBA).
    Stores `(r3 & 0x1F) | (beep_off << 7)` into `[r4, #2]`, loads `r0 = SRAM_TX_GRP_ZOOM`.
    Live registers: r4 = slot_grp_ptr, r6 = grp (0..4), r3 = fec_idx (0..18).
    """
    a = ThumbAsm(VA_STUB_PRESET_SAVE_BEEP)
    a.push([1, 2, 3], lr=True)         # 16 B aligned
    a.ldr_lit(1, SRAM_SYS_FLAGS)
    a.ldr_imm(1, 1, 0)
    a.mov(2, 6)
    a.adds_imm8(2, BEEP_FLAG_SHIFT)
    a.lsrs_reg(1, 2)
    a.and_imm(1, 1, 1)
    a.lsls_imm(1, 1, 7)                # beep_off << 7
    a.and_imm(3, 3, 0x1F)
    a.orrs_reg(3, 1)
    a.strb_imm(3, 4, 2)
    a.ldr_lit(0, SRAM_TX_GRP_ZOOM)
    a.pop([1, 2, 3], pc=True)
    return a.build()[0]


def build_stub_preset_apply_beep() -> bytes:
    """
    Hooked at 0x080A67DE (replaces `ldrb r0, [r4, #2]; cmp r0, #0x12; bls +2; movs r0, #9`).
    Extracts bit 7 -> updates SRAM_SYS_FLAGS bit (14 + r6) -> calls VA_HELPER_BEEP_SEND(r6, beep_off).
    Returns r0 = fec_idx (0..18, fallback 9). Preserves r4..r10.
    """
    a = ThumbAsm(VA_STUB_PRESET_APPLY_BEEP)
    a.push([1, 2, 3, 4, 5, 6, 7], lr=True)  # 32 B aligned
    a.ldrb_imm(5, 4, 2)                # r5 = b2
    a.lsrs_imm(7, 5, 7)                # r7 = beep_off (0/1)
    a.and_imm(4, 5, 0x1F)              # r4 = fec_idx (0..31)
    a.cmp_imm(4, 18)
    a.bcc("fec_ok", "ls")
    a.movs(4, 9)
    a.label("fec_ok")

    # Update SRAM_SYS_FLAGS bit (14 + r6)
    a.ldr_lit(1, SRAM_SYS_FLAGS)
    a.ldr_imm(2, 1, 0)
    a.movs(3, 1)
    a.mov(0, 6)
    a.adds_imm8(0, BEEP_FLAG_SHIFT)
    a.lsls_reg(3, 0)
    a.bics_reg(2, 3)
    a.cmp_imm(7, 0)
    a.bcc("clr_bit", "eq")
    a.orrs_reg(2, 3)
    a.label("clr_bit")
    a.str_imm(2, 1, 0)

    # Send live RF 0xD4 / update local buzzer
    a.mov(0, 6)
    a.mov(1, 7)
    a.bl(VA_HELPER_BEEP_SEND)

    a.mov(0, 4)                        # return fec_idx
    a.pop([1, 2, 3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_stub_undo_capture_beep() -> bytes:
    """
    Hooked at 0x080A93EC (`b.w VA_STUB_UNDO_CAPTURE_BEEP`, replaces `movs r0, #0; strb r0, [r4]`).
    At entry r4 = dst16 + 15. Stores beep_off_mask (bits 14..18) into [r4], then returns from HELPER_CAPTURE.
    """
    a = ThumbAsm(VA_STUB_UNDO_CAPTURE_BEEP)
    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(0, 0, 0)
    a.lsrs_imm(0, 0, BEEP_FLAG_SHIFT)
    a.and_imm(0, 0, 0x1F)
    a.strb_imm(0, 4, 0)
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_stub_undo_restore_beep() -> bytes:
    """
    Hooked at 0x080A95BA (`bl VA_V18_UPD_VAL`).
    At entry r4 = src16 + 15 (after 5x adds r4, #3).
    Restores beep_off_mask into SRAM_SYS_FLAGS bits 14..18, sends RF 0xD4 / local sync for g=0..4,
    then calls VA_V18_UPD_VAL.
    """
    a = ThumbAsm(VA_STUB_UNDO_RESTORE_BEEP)
    a.push([4, 5, 6], lr=True)         # 16 B aligned
    a.ldrb_imm(5, 4, 0)                # r5 = beep_mask (byte 15)
    a.and_imm(5, 5, 0x1F)
    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(1, 0, 0)
    a.ldr_lit(2, BEEP_FLAG_MASK)
    a.bics_reg(1, 2)
    a.lsls_imm(2, 5, BEEP_FLAG_SHIFT)
    a.orrs_reg(1, 2)
    a.str_imm(1, 0, 0)

    a.movs(6, 0)                       # g = 0..4
    a.label("loop")
    a.mov(1, 5)
    a.lsrs_reg(1, 6)
    a.and_imm(1, 1, 1)
    a.mov(0, 6)
    a.bl(VA_HELPER_BEEP_SEND)
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 5)
    a.bcc("loop", "lo")

    a.bl(VA_V18_UPD_VAL)
    a.pop([4, 5, 6], pc=True)
    return a.build()[0]


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    orig = open(SRC_ORIG_BIN, "rb").read()
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5, "Original firmware MD5 mismatch!"
    src = open(SRC_V20F_BIN, "rb").read()
    assert len(src) == TOTAL_SIZE
    assert hashlib.md5(src[:BODY_SIZE]).hexdigest() == V20F_BODY_MD5, "Base v2.0_full MD5 mismatch!"

    buf = bytearray(src)
    report = [
        "Godox iT32 V1.18 Patch Report — Stage 5: v2.0_beep",
        f"Base: beta/v2.0_full/iT32_V1.18.bin (Body MD5: {V20F_BODY_MD5})",
    ]

    def put_free(va: int, data: bytes, desc: str):
        assert 0x080AA000 <= va and va + len(data) <= 0x080AA800, f"{desc} out of budget!"
        off = va - FLASH_BASE
        assert buf[off:off + len(data)] == b"\xFF" * len(data), f"{desc}: not 0xFF at 0x{va:08x}"
        buf[off:off + len(data)] = data
        report.append(f"  VA 0x{va:08x} ({len(data):4d}B) {desc}")

    def put_patch(va: int, old_hex: str, new_b: bytes, desc: str):
        off = va - FLASH_BASE
        old_b = bytes.fromhex(old_hex)
        assert len(old_b) == len(new_b), f"{desc}: length mismatch {len(old_b)} vs {len(new_b)}"
        cur = bytes(buf[off:off + len(old_b)])
        assert cur == old_b, f"{desc} @ 0x{va:08x}: expected {old_hex}, got {cur.hex()}"
        buf[off:off + len(new_b)] = new_b
        report.append(f"  VA 0x{va:08x} ({len(new_b):2d}B) {desc}: {old_b.hex()} -> {new_b.hex()}")

    # 1. Free-space string, helpers & stubs
    put_free(VA_STR_BEEP, b"Beep\x00\x00\x00\x00", "STR_BEEP")
    put_free(VA_HELPER_BEEP_SEND, build_helper_beep_send(), "HELPER_BEEP_SEND")
    put_free(VA_HELPER_SYNC_BEEP_UI, build_helper_sync_beep_ui(), "HELPER_SYNC_BEEP_UI")
    put_free(VA_HELPER_POPUP_SYNC_BEEP, build_helper_popup_sync_beep(), "HELPER_POPUP_SYNC_BEEP")
    put_free(VA_CB_BEEP_BTN_CLICK, build_cb_beep_btn_click(), "CB_BEEP_BTN_CLICK")
    put_free(VA_STUB_POPUP_BUILD_BEEP, build_stub_popup_build_beep(), "STUB_POPUP_BUILD_BEEP")
    put_free(VA_STUB_EEPROM_PACK_BEEP, build_stub_eeprom_pack_beep(), "STUB_EEPROM_PACK_BEEP")
    put_free(VA_STUB_EEPROM_UNPK_BEEP, build_stub_eeprom_unpk_beep(), "STUB_EEPROM_UNPK_BEEP")
    put_free(VA_STUB_PRESET_SAVE_BEEP, build_stub_preset_save_beep(), "STUB_PRESET_SAVE_BEEP")
    put_free(VA_STUB_PRESET_APPLY_BEEP, build_stub_preset_apply_beep(), "STUB_PRESET_APPLY_BEEP")
    put_free(VA_STUB_UNDO_CAPTURE_BEEP, build_stub_undo_capture_beep(), "STUB_UNDO_CAPTURE_BEEP")
    put_free(VA_STUB_UNDO_RESTORE_BEEP, build_stub_undo_restore_beep(), "STUB_UNDO_RESTORE_BEEP")

    # 2. Row 3 layout adjustments: Zoom 84@(10,102), Beep 68@(100,102), MinP 106@(174,102)
    put_patch(0x0809E782, "7c21", bytes.fromhex("5421"), "Zoom btn width 124 -> 84")
    put_patch(0x0809E78C, "01210e22", bytes.fromhex("01210a22"), "Zoom btn x 14 -> 10")
    put_patch(0x080A4588, "7c21", bytes.fromhex("6a21"), "MinP btn width 124 -> 106")
    put_patch(0x080A4594, "9822", bytes.fromhex("ae22"), "MinP btn x 152 -> 174")
    put_patch(0x080A45FA, "a4f707f8", enc_bl(0x080A45FA, VA_STUB_POPUP_BUILD_BEEP), "Build popup_beep_btn")
    put_patch(0x0809EB36, "05f0cbfd", enc_bl(0x0809EB36, VA_HELPER_POPUP_SYNC_BEEP), "Sync popup_beep_btn on open")

    # 3. EEPROM persistence (bits 32..36 = ext_buf[+4] bits 0..4)
    put_patch(0x080A8602, "fcf72dbe", enc_bw(0x080A8602, VA_STUB_EEPROM_PACK_BEEP), "EEPROM pack beep bits")
    put_patch(0x080A5B62, "02f06dfd", enc_bl(0x080A5B62, VA_STUB_EEPROM_UNPK_BEEP), "EEPROM unpack beep bits")

    # 4. 6-group Preset save & apply (b2 bit 7)
    put_patch(0x080A65DA, "a370dff86000", enc_bl(0x080A65DA, VA_STUB_PRESET_SAVE_BEEP) + b"\x00\xbf", "Preset save beep bit")
    put_patch(0x080A67DE, "a078122800d90920", enc_bl(0x080A67DE, VA_STUB_PRESET_APPLY_BEEP) + b"\x00\xbf\x00\xbf", "Preset apply beep bit")

    # 5. Undo / Redo capture, full 16-byte compare & restore (byte 15)
    put_patch(0x080A93EC, "00202070", enc_bw(0x080A93EC, VA_STUB_UNDO_CAPTURE_BEEP), "Undo capture beep_mask")
    put_patch(
        0x080A99DA,
        "017b3a7b914208d1417b7a7b914204d1817bba7b914200d1",
        bytes.fromhex("c168fa68914208d1") + b"\x00\xbf" * 8,
        "CB_UNDO_BTN 16-byte compare",
    )
    put_patch(
        0x080A9BDE,
        "017b3a7b914208d1417b7a7b914204d1817bba7b914200d1",
        bytes.fromhex("c168fa68914208d1") + b"\x00\xbf" * 8,
        "POLL_FULL 16-byte compare",
    )
    put_patch(0x080A95BA, "f9f759f9", enc_bl(0x080A95BA, VA_STUB_UNDO_RESTORE_BEEP), "Undo restore beep_mask")

    # Safety assertions
    assert struct.unpack_from("<I", buf, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78, "Boot SRAM ceiling changed!"
    assert buf[:0x280] == orig[:0x280], "Vector table modified!"
    assert buf[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "IGBT LUT modified!"
    assert buf[0x0A0000:BODY_SIZE] == src[0x0A0000:BODY_SIZE], "X5 sub-firmwares changed vs v2.0_full!"
    assert buf[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:], "Footer metadata modified!"

    # Recompute Body MD5
    body_md5_raw = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_raw
    body_md5 = body_md5_raw.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    diff_vs_v20f = sum(1 for a, b in zip(src[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    # Free Flash remaining after 0x080AA000..0x080ABFFF
    p_end = 0x080ABFFF - FLASH_BASE
    while p_end >= (0x080AA000 - FLASH_BASE) and buf[p_end] == 0xFF:
        p_end -= 1
    free_start = FLASH_BASE + p_end + 1
    free_bytes = (0x080ABFFF - FLASH_BASE) - p_end

    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    report.append(f"Diff vs v2.0_full: {diff_vs_v20f} B | Diff vs stock: {diff_vs_orig} B")
    report.append(f"Free Flash after Stage 5: 0x{free_start:08X}..0x080ABFFF ({free_bytes} B)")
    report.append(f"Body MD5: {body_md5}")
    report.append(f"Full MD5: {full_md5}")
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    print("\n".join(report))


if __name__ == "__main__":
    main()
