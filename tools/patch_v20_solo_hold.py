#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — Stage 2: v2.0_solo_hold
  (SRAM Reclaim from v1.9 Preset Manager + Drawer Vertical Scroll Refactor + Solo & HOLD)
  Builds cleanly on top of `beta/v1.9.2_x5c_ttl_fix/iT32_V1.18.bin`
  and outputs ONLY to `beta/v2.0_solo_hold/iT32_V1.18.bin`.

  Key changes (boot SRAM ceiling `0x0809D11C == 0x2001FF78` UNCHANGED, X5 sub-firmwares 0 B diff vs Stage 1):
    1) Cleanly reclaims 28 B of static SRAM from v1.9 Preset Manager:
       - `slot_lbls[0..5]` fetched via `lv_obj_get_child(slot_btn[i], 0)` (stock 0x0804CBC0).
       - `preset_act_btns[0..2]` moved to `0x2001FF3C..0x2001FF47` (`SRAM_SHARED_OPT_BTNS + 24`).
       - `preset_act_lbls[0..2]` moved to `0x2001FF48..0x2001FF53` (`SRAM_SHARED_OPT_BTNS + 36`).
       - `preset_back_btn` no longer cached at `0x2001FC30`.
       - Frees: `0x2001FC30..0x2001FC3F` (16 B) + `0x2001FEEC..0x2001FF07` (28 B) = 44 B!
         * `0x2001FEFC..0x2001FEFF`: `SRAM_DRAWER_SCROLL` (4 B)
         * `0x2001FF00..0x2001FF03`: `SRAM_DRAWER_SOLO_BTN` (4 B)
         * `0x2001FC30..0x2001FC3F` + `0x2001FEEC..0x2001FEFB` + `0x2001FF04..0x2001FF07`: reserved for Stages 3 & 4!
    2) Drawer Vertical Scroll Refactor (strict single-selector `selector=0`):
       - Top `y=0..25` fixed grabber strip (immediate drag-close unchanged).
       - Inner vertical scroll container `320x146 @ (0, 26)` containing:
         * Row 1 (`y=4`):   ALL +/-0.3 bar + 光比锁 switch
         * Row 2 (`y=76`):  预设 button + long-press 全体OFF button
         * Row 3 (`y=148`): Solo / HOLD cycle button (`142x64`) + reserved right slot (`148x64`)
       - `STUB_TOUCH_PRESS` (`0x080A339A`): below `y=26`, only drag-closes if `lv_obj_get_scroll_y(scroll) <= 0`.
    3) Solo / HOLD (`SRAM_SYS_FLAGS @ 0x2001FE7C`, bits 0..2 = `0..6`, bit 11 = RF resync req):
       - Cycle: `Solo:OFF` -> `Solo:A/M` -> `B` -> `C` -> `D` -> `E` -> `HOLD` -> `Solo:OFF`.
       - Non-destructive: NEVER modifies `0x20000AFA` or `0x20000B05`!
       - Virtual mode filter `HELPER_GET_EFF_MODE(grp)` hooked on ALL RF/Pogo/TTL/local-flash sync paths.
       - `HOLD` (6) silences `0xD5 0x19` broadcast, local flash, AND physical `TEST` key (`0x09`).
       - `Solo-k` (1..5) allows shutter & `TEST` flash for group `k` only, and allows adjusting `k` on TX/camera.
       - TX main screen dims non-soloed/HOLD cards (`opa = 0x60`) without mutating modes.
       - Auto-resets to `Solo:OFF` on long-press `全体OFF` and `应用预设`.
"""

import hashlib
import os
import struct
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v18_global_drawer as v18p

SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V192_BIN = os.path.join(ROOT, "beta", "v1.9.2_x5c_ttl_fix", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v2.0_solo_hold")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V192_BODY_MD5 = "554181ec613341bde5c292760f62d6a8"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# ---- SRAM Layout (boot-clear ceiling 0x0809D11C == 0x2001FF78 UNCHANGED) ----
SRAM_SYS_FLAGS       = 0x2001FE7C  # bits 0..2=solo(0..6), bit 11=solo_rf_resync_req
SRAM_PRESET_BASE     = 0x2001FC24  # +0 open, +1 del_req, +2 sel, +3 flash_btn, +4 flash_tick, +8 bg (12B only!)
SRAM_SHARED_OPT_BTNS = 0x2001FF24  # [0..5] slot_btns (+0x00..+0x17), [6..8] act_btns (+0x18..+0x23), [9..11] act_lbls (+0x24..+0x2F)
SRAM_DRAWER_SCROLL   = 0x2001FEFC  # 4 B lv_obj_t*
SRAM_DRAWER_SOLO_BTN = 0x2001FF00  # 4 B lv_obj_t*
SRAM_DRAWER_BG       = 0x2001FF64  # v1.8 drawer_bg
SRAM_DRAWER_ALL_BAR  = 0x2001FF68
SRAM_DRAWER_VAL_LBL  = 0x2001FF6C
SRAM_DRAWER_LOCK_SW  = 0x2001FF70
SRAM_DRAWER_OFF_BTN  = 0x2001FF74
SRAM_RATIO_LOCK_OFF  = 0x2001FF5A
SRAM_UI_TX_STRUCT    = 0x2001FC40  # +0x04 card[5]

# ---- Stock Firmware Symbols ----
RAM_BRAND            = 0x200000BC  # 1 = Canon (A..E), other = Non-Canon (M,A..D)
RAM_BASE_GRP         = 0x200000C9  # group offset base (0 on Canon)
RAM_SYS_MODE         = 0x20000828  # 3 = TX
RAM_RF_SHADOW_MODE   = 0x20000854  # u8[6]
RAM_RF_SHADOW_PWR    = 0x20000859  # u8[6]
RAM_GRP_MODE         = 0x20000AFA  # u8[6]
RAM_UI_MGR           = 0x20000BDC  # +0x78 tx_scr

FN_UI_REFRESH_MODES  = 0x08024FD0
FN_RF_SEND_D5        = 0x080230F8
FN_MAIN_POLL_ORIG    = 0x080273D0
FN_TX_SYNC_STATE     = 0x0802C684
FN_LV_COLOR_HEX      = 0x08042A7C
FN_LV_EVT_GET_CODE   = 0x08047854
FN_LV_GRP_REM_OBJ    = 0x0804860C
FN_LV_LABEL_SET_TEXT = 0x0804AB8C
FN_LV_OBJ_ADD_EVT    = 0x0804B6F0
FN_LV_OBJ_ADD_FLAG   = 0x0804B792
FN_LV_OBJ_ADD_STATE  = 0x0804B806
FN_LV_OBJ_ALIGN      = 0x0804B8CA
FN_LV_OBJ_CLR_FLAG   = 0x0804C0BE
FN_LV_OBJ_CREATE     = 0x0804C1E0
FN_LV_OBJ_GET_CHILD  = 0x0804CBC0
FN_LV_OBJ_GET_SCROLL_Y = 0x0804D15C
FN_LV_OBJ_IS_VALID   = 0x0804E4B4
FN_LV_OBJ_SET_SCROLL_DIR     = 0x0804FA72
FN_LV_OBJ_SET_SCROLLBAR_MODE = 0x0804FAB8
FN_LV_OBJ_SET_SIZE   = 0x0804FAE0
FN_LV_SET_STYLE_OPA  = 0x0804FE4C  # LV_STYLE_OPA (prop 0x60); 0x0804FDBE was arc_width (0x50)!
FN_LV_SET_BG_COLOR   = 0x0804FDC8
FN_LV_SET_BG_OPA     = 0x0804FDE0
FN_LV_SET_BORDER_COL = 0x0804FDEA
FN_LV_SET_BORDER_OPA = 0x0804FE02
FN_LV_SET_BORDER_W   = 0x0804FE0C
FN_LV_SET_PAD_ALL    = 0x0804FE82
FN_LV_SET_RADIUS     = 0x0804FED8
FN_LV_SET_TEXT_COL   = 0x0804FEEC
FN_LV_SET_TEXT_OPA   = 0x0804FF22
FN_UI_CREATE_LABEL   = 0x0805745C
FN_UI_CREATE_SWITCH  = 0x08057794
FN_TX_SLIDER_REFRESH = 0x08059290
VA_FONT_STOCK_24     = 0x0806FFD0
VA_FONT_ICON_BACK    = 0x08087910

# Existing v1.5/v1.8/v1.9 Symbols
VA_V15_STR_ICON_BACK = 0x0809DBF0
VA_V18_STR_LOCK_CN   = 0x080A1400
VA_V18_STR_ALL_OFF   = 0x080A140C
VA_V18_STR_MINUS     = 0x080A1418
VA_V18_STR_PLUS      = 0x080A141C
VA_V18_STR_ZERO      = 0x080A1420
VA_V18_FONT_DRW_20   = 0x080A1480
VA_V18_FONT_DRW_BIG  = 0x080A1C00
VA_V18_UPD_VAL       = 0x080A2870
VA_V18_CB_MINUS      = 0x080A34D0
VA_V18_CB_PLUS       = 0x080A3500
VA_V18_CB_LOCK_SW    = 0x080A3530
VA_V18_CB_ALL_OFF    = 0x080A3590
VA_V181_BAR_PRE_CLR  = 0x080A5200
VA_V19_STR_PRESET_TITLE = 0x080A5420
VA_V19_STR_PRESET_SLOTS = 0x080A5428
VA_V19_STR_ACT_SAVE  = 0x080A5458
VA_V19_FONT_PRESET_20 = 0x080A5480
VA_V19_CB_DRW_PRESET = 0x080A69A0
VA_V19_CB_BACK       = 0x080A69E0
VA_V19_CB_SLOT       = 0x080A6A10
VA_V19_PRESET_APPLY  = 0x080A6720
FLASH_PRESET_BASE    = 0x0800BF30
PRESET_MAGIC         = 0x50525331

# ---- Stage 2 Flash Layout (0x080A6C00 .. 0x080A7FFF, 5,120 B budget) ----
VA_STR_SOLO_CANON     = 0x080A6C00  # 7 x 12B = 84B
VA_STR_SOLO_NONCANON  = 0x080A6C54  # 7 x 12B = 84B

VA_HELPER_PRESET_SYNC_V20 = 0x080A6CC0  # 0x254 -> ends 0x080A6F14
VA_HELPER_PRESET_BUILD_V20 = 0x080A6F20 # 0x2C8 -> ends 0x080A71E8
VA_CB_PRESET_ACT_V20      = 0x080A7200  # 0x098 -> ends 0x080A7298

VA_HELPER_GET_EFF_MODE    = 0x080A72C0  # 0x034 -> ends 0x080A72F4
VA_HELPER_SYNC_SOLO_BTN   = 0x080A7300  # 0x130 -> ends 0x080A7430
VA_HELPER_SYNC_SOLO_UI    = 0x080A7440  # 0x054 -> ends 0x080A7494
VA_HELPER_SET_SOLO_STATE  = 0x080A74A0  # 0x048 -> ends 0x080A74E8
VA_CB_DRAWER_SOLO         = 0x080A7500  # 0x028 -> ends 0x080A7528
VA_HELPER_DRAWER_BUILD_V20 = 0x080A7540 # 0x6C4 -> ends 0x080A7C04

VA_STUB_EFF_MODE_R1_R0    = 0x080A7C20  # 0x00A
VA_STUB_EFF_MODE_R0_R1    = 0x080A7C34  # 0x00A
VA_STUB_EFF_MODE_POGO     = 0x080A7C48  # 0x028
VA_STUB_EFF_MODE_29A52    = 0x080A7C80  # 0x00E
VA_STUB_EFF_MODE_LOCAL    = 0x080A7C98  # 0x00C
VA_STUB_HOLD_GATE_FIRE    = 0x080A7CB0  # 0x034
VA_STUB_HOLD_GATE_TEST    = 0x080A7CF0  # 0x024
VA_STUB_HOLD_GATE_D5      = 0x080A8144  # 0x028 -> ends 0x080A816C (0x080A8200..0x080ABFFF stays FF)
VA_STUB_SCROLL_WATCH      = 0x080A7D40  # 0x030
VA_STUB_BAR_PRE_CLR_V20   = 0x080A7D80  # 0x01C
VA_STUB_POLL_V20_TAIL     = 0x080A7DA8  # 0x05C
VA_STUB_TX_BAR_DIM        = 0x080A7E10  # 0x012
VA_STUB_ALL_OFF_RST_SOLO  = 0x080A7E30  # 0x010
VA_STUB_APPLY_RST_SOLO    = 0x080A7E48  # 0x010

# Stage 2 Bugfix Blocks (0x080A7E60 .. 0x080A81FF; 0x080A8200..0x080ABFFF stays 0xFF)
VA_HELPER_RF_A9_FILTER    = 0x080A7E60  # 0x70
VA_STUB_RF_A9_ENTRY       = 0x080A7ED4  # 0x20
VA_STUB_RF_A9_FAST_ENTRY  = 0x080A7EF8  # 0x20
VA_HELPER_LOCAL_TEST_MUTE = 0x080A7F1C  # 0x2C
VA_STUB_LTEST_M           = 0x080A7F4C  # 0x14
VA_STUB_LTEST_MULTI       = 0x080A7F64  # 0x14
VA_STUB_LTEST_TTL         = 0x080A7F7C  # 0x14
VA_HELPER_IS_SOLO_BLOCKED = 0x080A7F94  # 0x38
VA_STUB_SOLO_SLIDER       = 0x080A7FD0  # 0x26
VA_STUB_SOLO_PM_BTN       = 0x080A7FF8  # 0x1A
VA_STUB_SOLO_DIAL         = 0x080A8018  # 0x18
VA_STUB_SOLO_CARD_LP      = 0x080A8034  # 0x2C
VA_STUB_SOLO_SLD_LP       = 0x080A8064  # 0x28
VA_STUB_SOLO_DRW_ALL      = 0x080A8090  # 0x1A
VA_STUB_SOLO_STK_ALL_R0   = 0x080A80B0  # 0x1A
VA_STUB_SOLO_STK_ALL_R4   = 0x080A80D0  # 0x1A
VA_HELPER_EFF_MODE_V2     = 0x080A80F0  # 0x50 -> ends 0x080A8140 (0x080A8140..0x080ABFFF free!)
VA_HELPER_APPLY_CARD_DIM  = 0x080A817C  # zero-layer card dim helper (fits inside 0x080A817C..0x080A81F7)
VA_STUB_BAR_REDRAW_TAIL   = 0x080A7490  # 8 B tail hook at 0x08025042 (right after 80B SYNC_SOLO_UI)
VA_STUB_POGO_RX_STAGE     = 0x080A72C4  # 26 B gap 0x080A72C4..0x080A72DF (Canon Pogo 0xB0 stage guard @ 0x0801D008)
VA_STUB_POGO_RX_COMMIT    = 0x080A72E0  # 26 B gap 0x080A72E0..0x080A72FF (Canon Pogo 0xB0 commit guard @ 0x0801D392)
VA_STUB_POGO_RX_SONY      = 0x080A7D14  # 36 B gap 0x080A7D14..0x080A7D3F (Sony Pogo 0xB0 M-grp guard @ 0x0801CFA8)


class ThumbAsm(v18p.ThumbAsm):
    def lsls_reg(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0x4080 | (rm << 3) | rd)

    def lsrs_reg(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0x40C0 | (rm << 3) | rd)

    def orrs_reg(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0x4300 | (rm << 3) | rd)

    def tst_reg(self, rn: int, rm: int):
        assert 0 <= rn <= 7 and 0 <= rm <= 7
        self.h(0x4200 | (rm << 3) | rn)

    def muls_reg(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0x4340 | (rm << 3) | rd)

    def bics_reg(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0x4380 | (rm << 3) | rd)


def enc_bl(pc: int, target: int) -> bytes:
    return v18p.enc_t32_bl(pc, target)


def enc_bw(pc: int, target: int) -> bytes:
    return v18p.enc_t32_b(pc, target)


def make_fixed_strs(items, stride=12) -> bytes:
    out = bytearray()
    for s in items:
        b = s.encode("utf-8") + b"\x00"
        assert len(b) <= stride, f"String too long for stride {stride}: {s}"
        out.extend(b + b"\xFF" * (stride - len(b)))
    return bytes(out)


def build_preset_sync_v20() -> bytes:
    """Identical visual behavior to v1.9 HELPER_PRESET_SYNC_UI, using zero static SRAM for slot_lbls/act_btns/act_lbls."""
    a = ThumbAsm(VA_HELPER_PRESET_SYNC_V20)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)
    a.sub_sp(8)  # [sp, #0] = act_lbl[k]
    a.ldr_lit(4, SRAM_PRESET_BASE)
    a.ldrb_imm(0, 4, 0)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "eq")
    a.ldr_imm(0, 4, 8)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "eq")

    a.ldr_lit(0, FLASH_PRESET_BASE)
    a.ldr_imm(1, 0, 0)
    a.ldr_lit(2, PRESET_MAGIC)
    a.cmp_reg(1, 2)
    a.bcc("no_magic", "ne")
    a.ldrb_imm(0, 0, 0x7C)
    a.mov(8, 0)
    a.b("got_mask")
    a.label("no_magic")
    a.movs(0, 0); a.mov(8, 0)

    a.label("got_mask")
    a.ldrb_imm(0, 4, 2); a.mov(9, 0)
    a.ldr_lit(5, SRAM_SHARED_OPT_BTNS)
    a.movs(6, 0)
    a.label("slot_loop")
    a.lsls_imm(0, 6, 2)
    a.ldr_reg(7, 5, 0)
    a.cmp_reg(6, 9)
    a.bcc("slot_unsel", "ne")
    a.movs(1, 2); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.b("slot_tc")
    a.label("slot_unsel")
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.ldr_lit(0, 0x00333333); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.label("slot_tc")
    a.mov(0, 7); a.movs(1, 0); a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(7, 0)
    a.mov(0, 8); a.lsrs_reg(0, 6); a.and_imm(0, 0, 1)
    a.cmp_imm(0, 0)
    a.bcc("slot_dim", "eq")
    a.ldr_lit(0, 0x00FFFFFF)
    a.b("slot_set_tc")
    a.label("slot_dim")
    a.ldr_lit(0, 0x00666666)
    a.label("slot_set_tc")
    a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_TEXT_COL)
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 6)
    a.bcc("slot_loop", "lo")

    a.movs(0, 0); a.mov(10, 0)
    a.cmp_imm(9, 6)
    a.bcc("act_init", "hs")
    a.mov(0, 8); a.mov(1, 9); a.lsrs_reg(0, 1); a.and_imm(0, 0, 1)
    a.mov(10, 0)

    a.label("act_init")
    a.movs(6, 0)
    a.label("act_loop")
    a.adds_imm3(0, 6, 6)
    a.lsls_imm(0, 0, 2)
    a.ldr_reg(7, 5, 0)            # act_btn[k] from SRAM_SHARED_OPT_BTNS[6+k]
    a.adds_imm3(0, 6, 9) if False else None
    a.mov(0, 7); a.movs(1, 0); a.bl(FN_LV_OBJ_GET_CHILD)
    a.str_sp(0, 0)                # save act_lbl[k]

    a.ldrb_imm(0, 4, 3)
    a.adds_imm3(1, 6, 1)
    a.cmp_reg(0, 1)
    a.bcc("act_chk", "ne")
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(0, 0); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.ldr_sp(0, 0); a.bl(FN_LV_SET_TEXT_COL)
    a.b("act_next")

    a.label("act_chk")
    a.cmp_imm(9, 6); a.bcc("act_dim", "hs")
    a.cmp_imm(6, 0); a.bcc("act_save", "eq")
    a.cmp_imm(10, 0); a.bcc("act_dim", "eq")
    a.cmp_imm(6, 1); a.bcc("act_clr", "eq")
    # 应用: orange pill
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(0, 0); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.ldr_sp(0, 0); a.bl(FN_LV_SET_TEXT_COL)
    a.b("act_next")

    a.label("act_save")
    a.ldr_lit(0, 0x001A3D66); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x004A90E2); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.ldr_sp(0, 0); a.bl(FN_LV_SET_TEXT_COL)
    a.b("act_next")

    a.label("act_clr")
    a.ldr_lit(0, 0x004D1919); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00D94848); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.ldr_sp(0, 0); a.bl(FN_LV_SET_TEXT_COL)
    a.b("act_next")

    a.label("act_dim")
    a.ldr_lit(0, 0x00181818); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x002C2C2C); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x004E4E4E); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.ldr_sp(0, 0); a.bl(FN_LV_SET_TEXT_COL)

    a.label("act_next")
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 3)
    a.bcc_w("act_loop", "lo")

    a.label("done")
    a.add_sp(8)
    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()[0]


def build_preset_build_v20() -> bytes:
    """Rebuilds v1.9.1 Preset Manager without touching 0x2001FC30..0x2001FC3F or 0x2001FEEC..0x2001FEF7."""
    a = ThumbAsm(VA_HELPER_PRESET_BUILD_V20)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)
    a.sub_sp(0x10)
    a.ldr_lit(4, SRAM_PRESET_BASE)
    a.ldr_imm(0, 4, 8)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "ne")

    a.ldr_lit(0, RAM_UI_MGR)
    a.ldr_imm(0, 0, 0x78)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "eq")

    a.bl(FN_LV_OBJ_CREATE)
    a.mov(5, 0)
    a.str_imm(5, 4, 8)
    a.mov_w_imm(1, 320); a.movs(2, 172); a.mov(0, 5); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 1); a.mov(0, 5); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00121212); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 5); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 5); a.bl(FN_LV_GRP_REM_OBJ)

    # Top-left back button (110x34 @ (0,0)) — NOT cached in static SRAM!
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.movs(1, 110); a.movs(2, 34); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_V19_CB_BACK | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)

    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_ICON_BACK); a.str_sp(0, 0)
    a.ldr_lit(0, VA_V15_STR_ICON_BACK); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 14); a.movs(1, 7); a.mov(0, 7); a.bl(FN_UI_CREATE_LABEL)

    # 6 preset slot buttons -> SRAM_SHARED_OPT_BTNS[0..5]
    a.ldr_lit(8, SRAM_SHARED_OPT_BTNS)
    a.movs(6, 0)
    a.label("slot_mk")
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.lsls_imm(0, 6, 2); a.str_reg(7, 8, 0)
    a.movs(1, 94); a.movs(2, 36); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.cmp_imm(6, 3); a.bcc("r0", "lo")
    a.subs_imm3(2, 6, 3); a.movs(3, 78); a.b("pos_calc")
    a.label("r0")
    a.mov(2, 6); a.movs(3, 36)
    a.label("pos_calc")
    a.movs(0, 103); a.muls_reg(2, 0); a.adds_imm8(2, 10)
    a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00222222); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_OPA)
    a.movs(1, 6); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_V19_CB_SLOT | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)

    a.ldr_lit(0, 0x00666666); a.bl(FN_LV_COLOR_HEX); a.str_sp(0, 4)
    a.ldr_lit(0, VA_V19_FONT_PRESET_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_V19_STR_PRESET_SLOTS); a.lsls_imm(1, 6, 3); a.add_reg(0, 0, 1); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7); a.bl(FN_UI_CREATE_LABEL)

    a.adds_imm8(6, 1)
    a.cmp_imm(6, 6)
    a.bcc_w("slot_mk", "lo")

    # 3 bottom pill buttons -> SRAM_SHARED_OPT_BTNS[6..8] (act_lbls fetched via lv_obj_get_child!)
    a.movs(6, 0)
    a.label("act_mk")
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.adds_imm3(0, 6, 6); a.lsls_imm(0, 0, 2); a.str_reg(7, 8, 0)
    a.movs(1, 94); a.movs(2, 38); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.mov(2, 6); a.movs(0, 103); a.muls_reg(2, 0); a.adds_imm8(2, 10)
    a.movs(3, 126); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_OPA)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 19); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_PRESET_ACT_V20 | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)

    a.ldr_lit(0, 0x00555555); a.bl(FN_LV_COLOR_HEX); a.str_sp(0, 4)
    a.ldr_lit(0, VA_V19_FONT_PRESET_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_V19_STR_ACT_SAVE); a.lsls_imm(1, 6, 3); a.add_reg(0, 0, 1); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7); a.bl(FN_UI_CREATE_LABEL)

    a.adds_imm8(6, 1)
    a.cmp_imm(6, 3)
    a.bcc_w("act_mk", "lo")

    a.movs(0, 1); a.strb_imm(0, 4, 0)
    a.movs(0, 0xFF); a.strb_imm(0, 4, 2)
    a.movs(0, 0); a.strb_imm(0, 4, 3)
    a.bl(VA_HELPER_PRESET_SYNC_V20)

    a.label("done")
    a.add_sp(0x10)
    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()[0]


def build_cb_preset_act_v20() -> bytes:
    """Same as v1.9 CB_PRESET_ACT (0x080A6A70), reading act_btns from SRAM_SHARED_OPT_BTNS[6..8]."""
    a = ThumbAsm(VA_CB_PRESET_ACT_V20)
    a.push([3, 4, 5, 6, 7], lr=True)
    a.mov(4, 0)
    a.bl(FN_LV_EVT_GET_CODE)
    a.cmp_imm(0, 4)  # LV_EVENT_CLICKED
    a.bcc_w("done", "ne")
    a.mov(0, 4)
    a.bl(0x0804785C)  # lv_event_get_target
    a.ldr_lit(4, SRAM_PRESET_BASE)
    a.ldrb_imm(5, 4, 2)  # sel
    a.cmp_imm(5, 6)
    a.bcc_w("done", "hs")
    a.ldr_lit(7, SRAM_SHARED_OPT_BTNS)
    a.movs(6, 0)
    a.label("find")
    a.adds_imm3(1, 6, 6)
    a.lsls_imm(1, 1, 2)
    a.ldr_reg(2, 7, 1)
    a.cmp_reg(0, 2)
    a.bcc("found", "eq")
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 3)
    a.bcc("find", "lo")
    a.b("done")

    a.label("found")
    a.cmp_imm(6, 0)
    a.bcc("do_save", "eq")
    a.ldr_lit(0, FLASH_PRESET_BASE)
    a.ldr_imm(1, 0, 0)
    a.ldr_lit(2, PRESET_MAGIC)
    a.cmp_reg(1, 2)
    a.bcc("done", "ne")
    a.ldrb_imm(1, 0, 0x7C)
    a.movs(2, 1); a.lsls_reg(2, 5)
    a.tst_reg(1, 2)
    a.bcc("done", "eq")
    a.cmp_imm(6, 1)
    a.bcc("do_clear", "eq")
    a.mov(0, 5); a.bl(VA_V19_PRESET_APPLY)
    a.b("flash")
    a.label("do_save")
    a.mov(0, 5); a.bl(0x080A6540)  # VA_HELPER_PRESET_SAVE
    a.b("flash")
    a.label("do_clear")
    a.mov(0, 5); a.bl(0x080A66A0)  # VA_HELPER_PRESET_CLEAR
    a.label("flash")
    a.adds_imm3(0, 6, 1)
    a.strb_imm(0, 4, 3)
    a.ldr_lit(0, 0x20001104)
    a.ldr_imm(0, 0, 0)
    a.str_imm(0, 4, 4)
    a.bl(VA_HELPER_PRESET_SYNC_V20)
    a.label("done")
    a.pop([3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_helper_get_eff_mode() -> bytes:
    """Trampoline at VA_HELPER_GET_EFF_MODE -> VA_HELPER_EFF_MODE_V2 (fits in 0x080A72C0..0x080A72FF)."""
    a = ThumbAsm(VA_HELPER_GET_EFF_MODE)
    a.b_w(VA_HELPER_EFF_MODE_V2)
    return a.build()[0]


def build_helper_get_eff_mode_v2() -> bytes:
    """
    HELPER_GET_EFF_MODE(r0 = grp) -> r0 = effective mode (0=TTL, 1=M, 2=OFF).
    Only filters when [RAM_SYS_MODE] == 3 (TX); normalizes grp via [RAM_BASE_GRP].
    Does NOT touch 0x20000AFA. Preserves r1..r12!
    """
    a = ThumbAsm(VA_HELPER_EFF_MODE_V2)
    a.push([1, 2, 3], lr=False)
    a.ldr_lit(1, RAM_SYS_MODE)
    a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 3)
    a.bcc("raw", "ne")
    a.ldr_lit(1, SRAM_SYS_FLAGS)
    a.ldr_imm(1, 1, 0)
    a.and_imm(1, 1, 7)       # solo_state (0=OFF, 1..5=grp+1, 6=HOLD)
    a.cmp_imm(1, 0)
    a.bcc("raw", "eq")
    a.cmp_imm(1, 6)
    a.bcc("off", "hs")
    a.ldr_lit(2, RAM_BASE_GRP)
    a.ldrb_imm(2, 2, 0)
    a.sub_reg(3, 0, 2)       # logical group index = r0 - [0x200000C9]
    a.and_imm(3, 3, 0xFF)
    a.subs_imm8(1, 1)        # solo_grp = solo - 1
    a.cmp_reg(3, 1)
    a.bcc("raw", "eq")
    a.label("off")
    a.movs(0, 2)             # OFF
    a.pop([1, 2, 3], pc=False)
    a.h(0x4770)              # bx lr
    a.label("raw")
    a.ldr_lit(2, RAM_GRP_MODE)
    a.ldrb_reg(0, 2, 0)
    a.pop([1, 2, 3], pc=False)
    a.h(0x4770)              # bx lr
    return a.build()[0]


def build_helper_sync_solo_btn() -> bytes:
    """Updates SRAM_DRAWER_SOLO_BTN text & single-selector (selector=0) color based on solo_state."""
    a = ThumbAsm(VA_HELPER_SYNC_SOLO_BTN)
    a.push([4, 5, 6, 7], lr=True)
    a.ldr_lit(4, SRAM_DRAWER_SOLO_BTN)
    a.ldr_imm(4, 4, 0)
    a.cmp_imm(4, 0)
    a.bcc_w("done", "eq")
    a.mov(0, 4); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "eq")

    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(5, 0, 0)
    a.and_imm(5, 5, 7)       # r5 = solo_state (0..6)
    a.cmp_imm(5, 7)
    a.bcc("ok_s", "lo")
    a.movs(5, 0)
    a.label("ok_s")

    # Fetch label = lv_obj_get_child(btn, 0) -> r6
    a.mov(0, 4); a.movs(1, 0); a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(6, 0)
    # String table (Canon == 1 vs non-Canon)
    a.ldr_lit(0, RAM_BRAND)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 1)
    a.bcc("noncanon", "ne")
    a.ldr_lit(1, VA_STR_SOLO_CANON)
    a.b("str_go")
    a.label("noncanon")
    a.ldr_lit(1, VA_STR_SOLO_NONCANON)
    a.label("str_go")
    a.mov(0, 5); a.movs(2, 12); a.muls_reg(0, 2)
    a.add_reg(1, 1, 0)
    a.mov(0, 6); a.bl(FN_LV_LABEL_SET_TEXT)

    # Color semantics: 0=dark gray, 1..5=Godox Orange, 6=deep red
    a.cmp_imm(5, 0)
    a.bcc("c_off", "eq")
    a.cmp_imm(5, 6)
    a.bcc("c_hold", "hs")
    # Solo A..E: orange bg, orange border, black text
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(0, 0); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_TEXT_COL)
    a.b("done")
    a.label("c_hold")
    # HOLD: deep red bg, bright red border, white text
    a.ldr_lit(0, 0x008B1A1A); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00FF4D4D); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_TEXT_COL)
    a.b("done")
    a.label("c_off")
    a.ldr_lit(0, 0x00242424); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x003A3A3A); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_TEXT_COL)

    a.label("done")
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_helper_sync_solo_ui() -> bytes:
    """Zero-layer flat dimming for non-soloed/HOLD TX group cards (NO LV_STYLE_OPA 0x0804FE4C!)."""
    a = ThumbAsm(VA_HELPER_SYNC_SOLO_UI)
    a.push([4, 5, 6, 7], lr=True)
    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(5, 0, 0)
    a.and_imm(5, 5, 7)       # r5 = solo_state
    a.ldr_lit(6, SRAM_UI_TX_STRUCT)
    a.movs(4, 0)
    a.label("loop")
    a.lsls_imm(0, 4, 2)
    a.add_reg(7, 6, 0)       # r7 = &ui_tx[g] (+0x04 card, +0x18 badge, +0x2C bar, +0x40 lbl, +0x210 dot)
    a.ldr_imm(0, 7, 4)       # card[g]
    a.cmp_imm(0, 0)
    a.bcc("next", "eq")
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("next", "eq")
    # is_dimmed = (solo == 6) or (solo != 0 and g != solo - 1)
    a.movs(1, 0)             # bright
    a.cmp_imm(5, 0)
    a.bcc("apply", "eq")
    a.cmp_imm(5, 6)
    a.bcc("dim", "hs")
    a.subs_imm3(0, 5, 1)
    a.cmp_reg(4, 0)
    a.bcc("apply", "eq")
    a.label("dim")
    a.movs(1, 1)             # dimmed
    a.label("apply")
    a.mov(0, 7)              # r0 = &ui_tx[g]
    a.mov(2, 4)              # r2 = g
    a.bl(VA_HELPER_APPLY_CARD_DIM)
    a.label("next")
    a.adds_imm8(4, 1)
    a.cmp_imm(4, 5)
    a.bcc("loop", "lo")
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_helper_apply_card_dim() -> bytes:
    """
    HELPER_APPLY_CARD_DIM(r0 = &ui_tx[g], r1 = is_dimmed, r2 = g)
    Applies ONLY zero-layer selector=0 styles (text_opa 0x56, bg_color 0x20, bg_opa 0x21).
    NEVER touches LV_STYLE_OPA (0x60 / 0x0804FE4C), so LVGL layer_type stays 0 (no lag).
    """
    a = ThumbAsm(VA_HELPER_APPLY_CARD_DIM)
    a.push([4, 5, 6, 7], lr=True)
    a.mov(4, 0)              # r4 = &ui_tx[g]
    a.cmp_imm(1, 0)
    a.bcc("bright", "eq")
    # Dimmed palette (Solo non-selected / HOLD)
    a.movs(5, 0x45)          # card_text_opa (inherited by all labels on card)
    a.mov_w_imm(6, 0x1082)   # bg_565 (#101010)
    a.mov_w_imm(7, 0x2845)   # lbl_opa=0x45 (low byte), dot_opa=0x28 (high byte)
    a.b("do_apply")
    a.label("bright")
    a.movs(5, 0xFF)          # card_text_opa normal
    a.ldr_lit(0, RAM_GRP_MODE)
    a.ldrb_reg(0, 0, 2)      # real mode[g]
    a.cmp_imm(0, 2)
    a.bcc("mode_off", "eq")
    # Active TTL/M stock colors (matches 0x08024FD0)
    a.mov_w_imm(6, 0x39C7)
    a.mov_w_imm(7, 0xFFFF)
    a.b("do_apply")
    a.label("mode_off")
    # OFF stock colors (matches 0x08024FD0)
    a.mov_w_imm(6, 0x2945)
    a.mov_w_imm(7, 0x4C7F)

    a.label("do_apply")
    # 1) card[g] (+0x04): text_opa (inherited!)
    a.ldr_imm(0, 4, 0x04); a.cmp_imm(0, 0); a.bcc("s1", "eq")
    a.mov(1, 5); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_OPA)
    a.label("s1")
    # 2) left_badge[g] (+0x18): bg_color
    a.ldr_imm(0, 4, 0x18); a.cmp_imm(0, 0); a.bcc("s2", "eq")
    a.mov(1, 6); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.label("s2")
    # 3) left_bar[g] (+0x2C): bg_color
    a.ldr_imm(0, 4, 0x2C); a.cmp_imm(0, 0); a.bcc("s3", "eq")
    a.mov(1, 6); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.label("s3")
    # 4) grp_lbl[g] (+0x40): text_opa
    a.ldr_imm(0, 4, 0x40); a.cmp_imm(0, 0); a.bcc("s4", "eq")
    a.and_imm(1, 7, 0xFF); a.movs(2, 0); a.bl(FN_LV_SET_TEXT_OPA)
    a.label("s4")
    # 5) dot[g] (+0x210): bg_opa (Thumb-2 ldr.w r0, [r4, #0x210])
    a.raw(struct.pack("<HH", 0xF8D4, 0x0210))
    a.cmp_imm(0, 0); a.bcc("s5", "eq")
    a.lsrs_imm(1, 7, 8); a.movs(2, 0); a.bl(FN_LV_SET_BG_OPA)
    a.label("s5")
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_stub_bar_redraw_tail() -> bytes:
    """Replaces `pop.w {r3, r4, r5, r6, r7, r8, sb, pc}` at 0x08025042 (4 B)."""
    a = ThumbAsm(VA_STUB_BAR_REDRAW_TAIL)
    a.raw(struct.pack("<HH", 0xE8BD, 0x43F8))   # pop.w {r3, r4, r5, r6, r7, r8, sb, lr}
    a.b_w(VA_HELPER_SYNC_SOLO_UI)
    return a.build()[0]


def build_helper_set_solo_state() -> bytes:
    """HELPER_SET_SOLO_STATE(r0 = 0..6): updates solo bits, marks RF resync req, refreshes btn & TX UI."""
    a = ThumbAsm(VA_HELPER_SET_SOLO_STATE)
    a.push([4, 5], lr=True)
    a.and_imm(0, 0, 7)
    a.ldr_lit(4, SRAM_SYS_FLAGS)
    a.ldr_imm(1, 4, 0)
    a.bic_imm(1, 1, 7)
    a.orrs_reg(1, 0)
    # Set bit 11 (solo_rf_resync_req = 0x800)
    a.mov_w_imm(2, 0x800)
    a.orrs_reg(1, 2)
    a.str_imm(1, 4, 0)
    # Invalidate RF shadow caches 0x20000854[0..4] and 0x20000859[0..4] immediately
    a.ldr_lit(4, RAM_RF_SHADOW_MODE)
    a.ldr_lit(5, RAM_RF_SHADOW_PWR)
    a.movs(1, 0xFE)
    a.movs(2, 0)
    a.label("inv")
    a.strb_reg(1, 4, 2)
    a.strb_reg(1, 5, 2)
    a.adds_imm8(2, 1)
    a.cmp_imm(2, 5)
    a.bcc("inv", "lo")
    a.bl(VA_HELPER_SYNC_SOLO_BTN)
    a.bl(VA_HELPER_SYNC_SOLO_UI)
    a.pop([4, 5], pc=True)
    return a.build()[0]


def build_cb_drawer_solo() -> bytes:
    """Cycles solo_state on click: 0 -> 1 -> 2 -> 3 -> 4 -> 5 -> 6 (HOLD) -> 0."""
    a = ThumbAsm(VA_CB_DRAWER_SOLO)
    a.push([4], lr=True)
    a.bl(FN_LV_EVT_GET_CODE)
    a.cmp_imm(0, 4)  # LV_EVENT_CLICKED
    a.bcc("done", "ne")
    a.ldr_lit(4, SRAM_SYS_FLAGS)
    a.ldr_imm(0, 4, 0)
    a.and_imm(0, 0, 7)
    a.adds_imm8(0, 1)
    a.cmp_imm(0, 7)
    a.bcc("ok", "lo")
    a.movs(0, 0)
    a.label("ok")
    a.bl(VA_HELPER_SET_SOLO_STATE)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()[0]


def build_drawer_build_v20() -> bytes:
    """
    Replaces v1.8 HELPER_DRAWER_BUILD with scrollable 3-row Global Console Drawer:
      drawer_bg (320x172, non-scrollable):
        - Top grabber bar (36x4 @ y=6, fixed grabber strip y=0..25)
        - Inner vertical scroll container (320x146 @ (0, 26)):
            Row 1 (y=4):   ALL +/-0.3 bar (180x64 @ x=12) + 光比锁 & Switch
            Row 2 (y=76):  预设 (142x64 @ x=12) + long-press 全体OFF (148x64 @ x=162)
            Row 3 (y=148): Solo/HOLD (142x64 @ x=12) + reserved placeholder (148x64 @ x=162)
            Bottom spacer (1x8 @ (0, 216))
    """
    a = ThumbAsm(VA_HELPER_DRAWER_BUILD_V20)
    a.push([4, 5, 6, 7, 8, 9], lr=True)
    a.sub_sp(0x10)
    a.ldr_lit(4, SRAM_DRAWER_BG)
    # 0x2001FF58 = base (drawer_bg=+0x0C, all_bar=+0x10, val_lbl=+0x14, lock_sw=+0x18, off_btn=+0x1C)
    a.ldr_lit(4, 0x2001FF58)
    a.ldr_imm(0, 4, 0x0C)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "ne")

    # Parent = tx_scr (*[RAM_UI_MGR + 0x78])
    a.ldr_lit(0, RAM_UI_MGR)
    a.ldr_imm(0, 0, 0x78)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "eq")

    # 1) drawer_bg (320x172 @ (0, 172) initially off-screen)
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(5, 0)
    a.str_imm(5, 4, 0x0C)
    a.mov_w_imm(1, 320); a.movs(2, 172); a.mov(0, 5); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 172); a.movs(2, 0); a.movs(1, 1); a.mov(0, 5); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00121212); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 5); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 5); a.bl(FN_LV_GRP_REM_OBJ)

    # Top grabber pill (36x4 @ TOP_MID (0, 8))
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.movs(1, 36); a.movs(2, 4); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 8); a.movs(2, 0); a.movs(1, 2); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00555555); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 2); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 2); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)  # non-clickable

    # 2) Inner vertical scroll container (320x146 @ (0, 26))
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(6, 0)
    a.ldr_lit(0, SRAM_DRAWER_SCROLL); a.str_imm(6, 0, 0)
    a.mov_w_imm(1, 320); a.movs(2, 146); a.mov(0, 6); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 26); a.movs(2, 0); a.movs(1, 1); a.mov(0, 6); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_PAD_ALL)
    a.movs(1, 0x0C); a.mov(0, 6); a.bl(FN_LV_OBJ_SET_SCROLL_DIR)       # LV_DIR_VER
    a.movs(1, 0); a.mov(0, 6); a.bl(FN_LV_OBJ_SET_SCROLLBAR_MODE)      # OFF (clean)
    a.mov_w_imm(1, 0x8100); a.mov(0, 6); a.bl(FN_LV_OBJ_CLR_FLAG)      # clear SCROLL_CHAIN | GESTURE_BUBBLE
    a.mov(0, 6); a.bl(FN_LV_GRP_REM_OBJ)

    # Helper macro for styled rounded box
    def mk_box(parent_reg, w, h, x, y, bg_hex, brd_hex, brd_w, rad):
        a.mov(0, parent_reg); a.bl(FN_LV_OBJ_CREATE)
        a.mov(7, 0)
        a.movs(1, w); a.movs(2, h); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
        a.movs(3, y); a.movs(2, x); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
        a.ldr_lit(0, bg_hex); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
        a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
        a.movs(1, brd_w); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
        if brd_w:
            a.ldr_lit(0, brd_hex); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
            a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_OPA)
        a.movs(1, rad); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
        a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
        a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
        a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)

    def mk_lbl(parent_reg, font_va, color_hex, text_va, align, x, y):
        a.ldr_lit(0, color_hex); a.bl(FN_LV_COLOR_HEX); a.str_sp(0, 4)
        a.ldr_lit(0, font_va); a.str_sp(0, 0)
        a.ldr_lit(0, text_va); a.str_sp(0, 8)
        a.movs(3, y); a.movs(2, x); a.movs(1, align); a.mov(0, parent_reg); a.bl(FN_UI_CREATE_LABEL)

    # ---- Row 1 (y=4): ALL +/-0.3 bar (180x64 @ (12, 4)) ----
    mk_box(6, 180, 64, 12, 4, 0x00242424, 0x003A3A3A, 1, 10)
    a.mov(8, 7)
    a.str_imm(8, 4, 0x10)  # all_bar
    # Minus btn (52x60 @ LEFT_MID (2,0))
    a.mov(0, 8); a.bl(FN_LV_OBJ_CREATE); a.mov(7, 0)
    a.movs(1, 52); a.movs(2, 60); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 2); a.movs(1, 7); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_V18_CB_MINUS | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)
    mk_lbl(7, VA_V18_FONT_DRW_BIG, 0x00FFFFFF, VA_V18_STR_MINUS, 9, 0, 0)
    # Center value label ("0.0")
    mk_lbl(8, VA_V18_FONT_DRW_BIG, 0x00FFFFFF, VA_V18_STR_ZERO, 9, 0, 0)
    a.str_imm(0, 4, 0x14)  # val_lbl
    # Plus btn (52x60 @ RIGHT_MID (-2,0))
    a.mov(0, 8); a.bl(FN_LV_OBJ_CREATE); a.mov(7, 0)
    a.movs(1, 52); a.movs(2, 60); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.raw(struct.pack("<HH", 0xF06F, 0x0201)); a.movs(1, 8); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_V18_CB_PLUS | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)
    mk_lbl(7, VA_V18_FONT_DRW_BIG, 0x00FFFFFF, VA_V18_STR_PLUS, 9, 0, 0)

    # 光比锁 label + official switch (TOP_LEFT (198, 25) & (256, 21))
    mk_lbl(6, VA_V18_FONT_DRW_20, 0x00FFFFFF, VA_V18_STR_LOCK_CN, 1, 198, 25)
    a.movs(3, 21); a.mov_w_imm(2, 256); a.movs(1, 1); a.mov(0, 6); a.bl(FN_UI_CREATE_SWITCH)
    a.mov(7, 0)
    a.str_imm(7, 4, 0x18)  # lock_sw
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.ldr_lit(0, SRAM_RATIO_LOCK_OFF); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("sw_off", "ne")
    a.mov(0, 7); a.movs(1, 1); a.bl(FN_LV_OBJ_ADD_STATE)
    a.label("sw_off")
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_V18_CB_LOCK_SW | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)

    # ---- Row 2 (y=76): 预设 (142x64 @ (12, 76)) & 全体OFF (148x64 @ (162, 76)) ----
    mk_box(6, 142, 64, 12, 76, 0x00242424, 0x003A3A3A, 1, 10)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_V19_CB_DRW_PRESET | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)
    mk_lbl(7, VA_V19_FONT_PRESET_20, 0x00FFFFFF, VA_V19_STR_PRESET_TITLE, 9, 0, 0)

    mk_box(6, 148, 64, 162, 76, 0x00242424, 0x003A3A3A, 1, 10)
    a.str_imm(7, 4, 0x1C)  # off_btn
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_V18_CB_ALL_OFF | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)
    mk_lbl(7, VA_V18_FONT_DRW_20, 0x00FFFFFF, VA_V18_STR_ALL_OFF, 9, 0, 0)

    # ---- Row 3 (y=148): Solo/HOLD (142x64 @ (12, 148)) & Reserved (148x64 @ (162, 148)) ----
    mk_box(6, 142, 64, 12, 148, 0x00242424, 0x003A3A3A, 1, 10)
    a.ldr_lit(0, SRAM_DRAWER_SOLO_BTN); a.str_imm(7, 0, 0)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_DRAWER_SOLO | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)
    mk_lbl(7, VA_FONT_STOCK_24, 0x00FFFFFF, VA_STR_SOLO_CANON, 9, 0, 0)

    # Reserved right slot shape for P2
    mk_box(6, 148, 64, 162, 148, 0x001A1A1A, 0x00282828, 1, 10)
    a.movs(1, 2); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)  # non-clickable placeholder

    # Bottom padding spacer (1x10 @ (0, 214)) so row 3 scrolls cleanly clear of screen edge
    a.mov(0, 6); a.bl(FN_LV_OBJ_CREATE); a.mov(7, 0)
    a.movs(1, 1); a.movs(2, 10); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 214); a.movs(2, 0); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 2); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)

    # Sync Solo button state & ALL value
    a.bl(VA_HELPER_SYNC_SOLO_BTN)
    a.bl(VA_V18_UPD_VAL)

    a.label("done")
    a.add_sp(0x10)
    a.pop([4, 5, 6, 7, 8, 9], pc=True)
    return a.build()[0]


def build_eff_mode_stubs():
    # R1 = HELPER_GET_EFF_MODE(R0)
    a1 = ThumbAsm(VA_STUB_EFF_MODE_R1_R0)
    a1.push([0], lr=True)
    a1.bl(VA_HELPER_GET_EFF_MODE)
    a1.mov(1, 0)
    a1.pop([0], pc=True)

    # R0 = HELPER_GET_EFF_MODE(R1)
    a2 = ThumbAsm(VA_STUB_EFF_MODE_R0_R1)
    a2.push([1], lr=True)
    a2.mov(0, 1)
    a2.bl(VA_HELPER_GET_EFF_MODE)
    a2.pop([1], pc=True)

    # Pogo 0x20000D0 filter at 0x08028778 (r2=grp 0..4, r1=r2*3, r6=0x2001FC00 -> r1=eff_mode)
    a3 = ThumbAsm(VA_STUB_EFF_MODE_POGO)
    a3.push([0, 3], lr=False)
    a3.lsls_imm(1, 1, 1)
    a3.ldrb_reg(1, 6, 1)     # raw mode from stage buffer
    a3.ldr_lit(0, SRAM_SYS_FLAGS)
    a3.ldr_imm(0, 0, 0)
    a3.and_imm(0, 0, 7)
    a3.cmp_imm(0, 0); a3.bcc("p_done", "eq")
    a3.cmp_imm(0, 6); a3.bcc("p_off", "hs")
    a3.subs_imm8(0, 1)
    a3.cmp_reg(2, 0); a3.bcc("p_done", "eq")
    a3.label("p_off")
    a3.movs(1, 2)
    a3.label("p_done")
    a3.pop([0, 3], pc=False)
    a3.h(0x4770)

    # TTL 0xB9 loop at 0x08029A52 (replaces `ldrb r2, [r2, r0]; strb.w r2, [ip, r3, lsl #1]`)
    a4 = ThumbAsm(VA_STUB_EFF_MODE_29A52)
    a4.push([0, 1], lr=True)
    a4.bl(VA_HELPER_GET_EFF_MODE)
    a4.mov(2, 0)
    a4.raw(struct.pack("<HH", 0xF80C, 0x2013))  # strb.w r2, [ip, r3, lsl #1] (r3 untouched by HELPER_GET_EFF_MODE!)
    a4.pop([0, 1], pc=True)

    # Local flash at 0x08013B1C (`ldrb r1, [r1]; ldrb r0, [r0, r1]`, 4 B)
    a5 = ThumbAsm(VA_STUB_EFF_MODE_LOCAL)
    a5.push([2], lr=True)
    a5.ldrb_imm(1, 1, 0)
    a5.mov(0, 1)
    a5.bl(VA_HELPER_GET_EFF_MODE)
    a5.pop([2], pc=True)

    return a1.build()[0], a2.build()[0], a3.build()[0], a4.build()[0], a5.build()[0]


def build_hold_gates():
    # 0x08013A9E: replaces `cmp r0, #0xa; beq 0x8013aac` (4 B)
    a1 = ThumbAsm(VA_STUB_HOLD_GATE_FIRE)
    a1.push([1, 2], lr=False)
    a1.ldr_lit(1, RAM_SYS_MODE); a1.ldrb_imm(1, 1, 0)
    a1.cmp_imm(1, 3); a1.bcc("normal", "ne")
    a1.ldr_lit(1, SRAM_SYS_FLAGS); a1.ldr_imm(1, 1, 0)
    a1.and_imm(1, 1, 7)
    a1.cmp_imm(1, 6); a1.bcc("normal", "ne")
    a1.pop([1, 2], pc=False)
    a1.b_w(0x08013AC8)  # skip D5 0x19 straight to cpsie i
    a1.label("normal")
    a1.pop([1, 2], pc=False)
    a1.cmp_imm(0, 0x0A)
    a1.bcc("ret", "ne")
    a1.b_w(0x08013AAC)
    a1.label("ret")
    a1.h(0x4770)

    # 0x08030410: replaces `ldrb r0, [r0]; cmp r0, #3` (4 B) inside 0x08030400
    a2 = ThumbAsm(VA_STUB_HOLD_GATE_TEST)
    a2.ldrb_imm(0, 0, 0)
    a2.cmp_imm(0, 3)
    a2.bcc("ret", "ne")
    a2.ldr_lit(1, SRAM_SYS_FLAGS); a2.ldr_imm(1, 1, 0)
    a2.and_imm(1, 1, 7)
    a2.cmp_imm(1, 6)
    a2.bcc("blocked", "eq")
    a2.cmp_imm(0, 3)
    a2.label("ret")
    a2.h(0x4770)
    a2.label("blocked")
    a2.cmp_imm(0, 0)  # Z=0? Wait: 0x0803040C is `popeq {r4, r5, r6, pc}`! Set Z=1!
    a2.cmp_imm(0, 3)  # r0==3 -> Z=1!
    a2.b_w(0x0803040C)

    # 0x080230F8 prologue (checks r0 = 0x09 or 0x19 trigger in HOLD): replaces first 4B (`0549 4978`)!
    a3 = ThumbAsm(VA_STUB_HOLD_GATE_D5)
    a3.push([1, 2], lr=False)
    a3.ldr_lit(1, RAM_SYS_MODE); a3.ldrb_imm(1, 1, 0)
    a3.cmp_imm(1, 3); a3.bcc("pass", "ne")
    a3.ldr_lit(1, SRAM_SYS_FLAGS); a3.ldr_imm(2, 1, 0)
    a3.and_imm(2, 2, 7)
    a3.cmp_imm(2, 6); a3.bcc("blocked", "eq")
    a3.label("pass")
    a3.pop([1, 2], pc=False)
    a3.ldr_lit(1, 0x200000A4)
    a3.ldrb_imm(1, 1, 1)
    a3.b_w(0x080230FC)
    a3.label("blocked")
    a3.pop([1, 2], pc=False)
    a3.h(0x4770)  # bx lr -> block ALL 0x09 TEST & 0x19 shutter triggers in HOLD
    return a1.build()[0], a2.build()[0], a3.build()[0]


def build_scroll_watch_stub() -> bytes:
    """
    Hooked at 0x080A339A (`cmp r0, #0x10; blt 0x80a33d0`):
      When in drawer watch (down_y >= 26), check if inner scroll container is scrolled down
      (`lv_obj_get_scroll_y(SRAM_DRAWER_SCROLL) > 0`). If so, pass touch straight through to scroll!
    """
    a = ThumbAsm(VA_STUB_SCROLL_WATCH)
    a.push([0, 1, 2, 3], lr=True)
    a.ldr_lit(2, SRAM_DRAWER_SCROLL)
    a.ldr_imm(0, 2, 0)
    a.cmp_imm(0, 0); a.bcc("ok", "eq")
    a.bl(FN_LV_OBJ_GET_SCROLL_Y)
    a.cmp_imm(0, 0)
    a.bcc("scrolling", "gt")
    a.label("ok")
    a.raw(struct.pack("<HH", 0xE8BD, 0x400F))  # pop.w {r0, r1, r2, r3, lr}
    a.cmp_imm(0, 0x10)
    a.bcc("to_lt", "lt")
    a.h(0x4770)  # bx lr -> 0x080A339E
    a.label("to_lt")
    a.b_w(0x080A33D0)
    a.label("scrolling")
    a.raw(struct.pack("<HH", 0xE8BD, 0x400F))  # pop.w {r0, r1, r2, r3, lr}
    a.b_w(0x080A3418)  # pass_orig -> let LVGL scroll container handle it!
    return a.build()[0]


def build_misc_stubs():
    # STUB_BAR_PRE_CLR_V20 (chained from 0x080A5D6E)
    a_clr = ThumbAsm(VA_STUB_BAR_PRE_CLR_V20)
    a_clr.movs(1, 0)
    a_clr.ldr_lit(2, SRAM_DRAWER_SCROLL); a_clr.str_imm(1, 2, 0)
    a_clr.ldr_lit(2, SRAM_DRAWER_SOLO_BTN); a_clr.str_imm(1, 2, 0)
    a_clr.b_w(VA_V181_BAR_PRE_CLR)

    # STUB_POLL_V20_TAIL (chained from 0x080A5E6E and 0x080A5EB4)
    a_poll = ThumbAsm(VA_STUB_POLL_V20_TAIL)
    a_poll.ldr_lit(0, SRAM_DRAWER_BG)
    a_poll.ldr_imm(1, 0, 0)
    a_poll.cmp_imm(1, 0)
    a_poll.bcc("chk_rf", "ne")
    a_poll.ldr_lit(2, SRAM_DRAWER_SCROLL); a_poll.str_imm(1, 2, 0)
    a_poll.ldr_lit(2, SRAM_DRAWER_SOLO_BTN); a_poll.str_imm(1, 2, 0)
    a_poll.label("chk_rf")
    a_poll.ldr_lit(0, SRAM_SYS_FLAGS)
    a_poll.ldr_imm(1, 0, 0)
    a_poll.mov_w_imm(2, 0x800)
    a_poll.tst_reg(1, 2)
    a_poll.bcc("done", "eq")
    a_poll.bics_reg(1, 2)
    a_poll.str_imm(1, 0, 0)
    a_poll.ldr_lit(0, RAM_RF_SHADOW_MODE)
    a_poll.ldr_lit(1, RAM_RF_SHADOW_PWR)
    a_poll.movs(2, 0xFE)
    a_poll.movs(3, 0)
    a_poll.label("inv")
    a_poll.strb_reg(2, 0, 3)
    a_poll.strb_reg(2, 1, 3)
    a_poll.adds_imm8(3, 1)
    a_poll.cmp_imm(3, 5)
    a_poll.bcc("inv", "lo")
    a_poll.label("done")
    a_poll.b_w(FN_MAIN_POLL_ORIG)

    # STUB_TX_BAR_DIM (replaces `movs r1, #1; ldr.w r0, [r7, #0x104]` at 0x0802542A, 6B)
    a_dim = ThumbAsm(VA_STUB_TX_BAR_DIM)
    a_dim.push([0, 1, 2, 3], lr=True)
    a_dim.bl(VA_HELPER_SYNC_SOLO_UI)
    a_dim.raw(struct.pack("<HH", 0xE8BD, 0x400F))  # pop {r0-r3, lr}
    a_dim.movs(1, 1)
    a_dim.raw(struct.pack("<HH", 0xF8D7, 0x0104))  # ldr.w r0, [r7, #0x104]
    a_dim.h(0x4770)

    # STUB_ALL_OFF_RST_SOLO (at 0x080A35DC)
    a_ao = ThumbAsm(VA_STUB_ALL_OFF_RST_SOLO)
    a_ao.push([3], lr=True)
    a_ao.movs(0, 0); a_ao.bl(VA_HELPER_SET_SOLO_STATE)
    a_ao.raw(struct.pack("<HH", 0xE8BD, 0x4008))  # pop {r3, lr}
    a_ao.b_w(VA_V18_UPD_VAL)

    # STUB_APPLY_RST_SOLO (at 0x080A6898)
    a_ap = ThumbAsm(VA_STUB_APPLY_RST_SOLO)
    a_ap.push([3], lr=True)
    a_ap.movs(0, 0); a_ap.bl(VA_HELPER_SET_SOLO_STATE)
    a_ap.raw(struct.pack("<HH", 0xE8BD, 0x4008))  # pop {r3, lr}
    a_ap.b_w(FN_TX_SYNC_STATE)

    return a_clr.build()[0], a_poll.build()[0], a_dim.build()[0], a_ao.build()[0], a_ap.build()[0]


def build_rf_a9_filter_stubs():
    """
    Universal RF backstop for `0x08022DBC` (rf_send_a9) and `0x08022DFC` (rf_send_a9_fast).
    When TX + Solo/HOLD active:
      - Muted group (HOLD or grp != solo-1): 0xB1 -> r2=1 (never TTL 0), 0xBC/0xBD -> r2=0xFF (OFF), 0xB4 -> drop (r3=1)
      - HOLD + r0==0x50 + r1==0xB4 -> drop (r3=1)
    Returns updated r2 and r3=drop(0/1); preserves r0, r1, r4..r12.
    """
    af = ThumbAsm(VA_HELPER_RF_A9_FILTER)
    af.push([0, 1, 4, 5], lr=False)
    af.movs(3, 0)                        # default: send (r3=0)
    af.ldr_lit(4, RAM_SYS_MODE); af.ldrb_imm(4, 4, 0)
    af.cmp_imm(4, 3); af.bcc("done", "ne")
    af.ldr_lit(4, SRAM_SYS_FLAGS); af.ldr_imm(4, 4, 0)
    af.and_imm(4, 4, 7)                  # r4 = solo_state (0..6)
    af.cmp_imm(4, 0); af.bcc("done", "eq")

    af.cmp_imm(0, 0x50); af.bcc("chk_grp", "ne")
    af.cmp_imm(4, 6); af.bcc("done", "ne")
    af.cmp_imm(1, 0xB4); af.bcc("done", "ne")
    af.movs(3, 1)                        # drop broadcast TTL trigger in HOLD
    af.b("done")

    af.label("chk_grp")
    af.ldr_lit(5, RAM_BASE_GRP); af.ldrb_imm(5, 5, 0)
    af.sub_reg(0, 0, 5)                  # logical grp = r0 - [0x200000C9]
    af.and_imm(0, 0, 0xFF)
    af.cmp_imm(0, 5); af.bcc("done", "hs")
    af.cmp_imm(4, 6); af.bcc("muted", "eq")
    af.subs_imm8(4, 1)
    af.cmp_reg(0, 4); af.bcc("done", "eq")

    af.label("muted")
    af.cmp_imm(1, 0xB1); af.bcc("chk_pwr", "ne")
    af.movs(2, 1)                        # force non-TTL mode byte (1)
    af.b("done")
    af.label("chk_pwr")
    af.cmp_imm(1, 0xBC); af.bcc("force_off", "eq")
    af.cmp_imm(1, 0xBD); af.bcc("chk_b4", "ne")
    af.label("force_off")
    af.movs(2, 0xFF)                     # force OFF power byte (0xFF)
    af.b("done")
    af.label("chk_b4")
    af.cmp_imm(1, 0xB4); af.bcc("done", "ne")
    af.movs(3, 1)                        # drop TTL trigger for muted group

    af.label("done")
    af.pop([0, 1, 4, 5], pc=False)
    af.h(0x4770)

    def make_entry(va, resume_va):
        ae = ThumbAsm(va)
        ae.push([3], lr=True)
        ae.bl(VA_HELPER_RF_A9_FILTER)
        ae.cmp_imm(3, 0)
        ae.raw(struct.pack("<HH", 0xE8BD, 0x4008))  # pop.w {r3, lr} (preserves Z flag!)
        ae.bcc("drop", "ne")
        ae.ldr_lit(3, 0x200000A4)
        ae.ldrb_imm(3, 3, 1)
        ae.b_w(resume_va)
        ae.label("drop")
        ae.h(0x4770)
        return ae.build()[0]

    return (
        af.build()[0],
        make_entry(VA_STUB_RF_A9_ENTRY, 0x08022DC0),
        make_entry(VA_STUB_RF_A9_FAST_ENTRY, 0x08022E00),
    )


def build_local_test_gate_stubs():
    """
    Blocks local flash TEST firing in 0x080181F4 when in TX mode and effective mode of
    base group [0x200000C9] is 2 (muted in Solo B..E or HOLD).
    """
    ah = ThumbAsm(VA_HELPER_LOCAL_TEST_MUTE)
    ah.push([1], lr=True)
    ah.ldr_lit(0, RAM_SYS_MODE); ah.ldrb_imm(0, 0, 0)
    ah.cmp_imm(0, 3); ah.bcc("allow", "ne")
    ah.ldr_lit(0, RAM_BASE_GRP); ah.ldrb_imm(0, 0, 0)
    ah.bl(VA_HELPER_EFF_MODE_V2)
    ah.cmp_imm(0, 2); ah.bcc("allow", "ne")
    ah.movs(0, 1)
    ah.pop([1], pc=True)
    ah.label("allow")
    ah.movs(0, 0)
    ah.pop([1], pc=True)

    def make_gate(va, orig_fn):
        ag = ThumbAsm(va)
        ag.push([0, 1], lr=True)
        ag.bl(VA_HELPER_LOCAL_TEST_MUTE)
        ag.cmp_imm(0, 0)
        ag.raw(struct.pack("<HH", 0xE8BD, 0x4003))  # pop.w {r0, r1, lr} (preserves Z flag!)
        ag.bcc("skip", "ne")
        ag.b_w(orig_fn)
        ag.label("skip")
        ag.h(0x4770)
        return ag.build()[0]

    return (
        ah.build()[0],
        make_gate(VA_STUB_LTEST_M, 0x0801F20C),
        make_gate(VA_STUB_LTEST_MULTI, 0x08020EF4),
        make_gate(VA_STUB_LTEST_TTL, 0x0801672C),
    )


def build_solo_adj_block_stubs():
    """
    Blocks TX parameter/mode adjustments for non-soloed groups in Solo-k and ALL groups in HOLD.
    Allows Solo-A adjusting group A (0) and Solo:OFF adjusting all groups.
    """
    ah = ThumbAsm(VA_HELPER_IS_SOLO_BLOCKED)
    ah.push([1, 2], lr=False)
    ah.ldr_lit(1, RAM_SYS_MODE); ah.ldrb_imm(1, 1, 0)
    ah.cmp_imm(1, 3); ah.bcc("allow", "ne")
    ah.ldr_lit(1, SRAM_SYS_FLAGS); ah.ldr_imm(1, 1, 0)
    ah.and_imm(1, 1, 7)                  # solo_state (0..6)
    ah.cmp_imm(1, 0); ah.bcc("allow", "eq")
    ah.cmp_imm(1, 6); ah.bcc("block", "eq")
    ah.subs_imm8(1, 1)                   # solo_grp = solo - 1
    ah.cmp_reg(0, 1); ah.bcc("allow", "eq")
    ah.label("block")
    ah.movs(0, 1)
    ah.pop([1, 2], pc=False)
    ah.h(0x4770)
    ah.label("allow")
    ah.movs(0, 0)
    ah.pop([1, 2], pc=False)
    ah.h(0x4770)

    # 1) Slider drag @ 0x080257C8 (8B: `ldrb.w r1, [r8]; ldrb.w r2, [sb, r1]`)
    a_sld = ThumbAsm(VA_STUB_SOLO_SLIDER)
    a_sld.raw(struct.pack("<HH", 0xF898, 0x1000))   # ldrb.w r1, [r8]
    a_sld.cmp_imm(1, 5); a_sld.bcc("pass", "hs")
    a_sld.push([0, 1], lr=True)                     # MUST preserve incoming r0 (slider drag value)!
    a_sld.mov(0, 1); a_sld.bl(VA_HELPER_IS_SOLO_BLOCKED)
    a_sld.cmp_imm(0, 0)
    a_sld.raw(struct.pack("<HH", 0xE8BD, 0x4003))   # pop.w {r0, r1, lr}
    a_sld.bcc("pass", "eq")
    a_sld.bl(FN_TX_SLIDER_REFRESH)
    a_sld.b_w(0x080257E4)
    a_sld.label("pass")
    a_sld.raw(struct.pack("<HH", 0xF819, 0x2001))   # ldrb.w r2, [sb, r1]
    a_sld.h(0x4770)

    # 2) TX +/- touch buttons @ 0x08024F0E & 0x08024F50 (4B: `ldrb r0, [r4]; cmp r0, #4`)
    a_pm = ThumbAsm(VA_STUB_SOLO_PM_BTN)
    a_pm.ldrb_imm(0, 4, 0)
    a_pm.cmp_imm(0, 4); a_pm.bcc("done", "hi")
    a_pm.push([0], lr=True)
    a_pm.bl(VA_HELPER_IS_SOLO_BLOCKED)
    a_pm.cmp_imm(0, 0)
    a_pm.raw(struct.pack("<HH", 0xE8BD, 0x4001))    # pop.w {r0, lr}
    a_pm.bcc("pass", "eq")
    a_pm.movs(0, 5)                                 # force > 4 so `bhi 0x08024F84` skips!
    a_pm.label("pass")
    a_pm.cmp_imm(0, 4)
    a_pm.label("done")
    a_pm.h(0x4770)

    # 3) TX dial @ 0x0801D948 (6B: `cmp r1, #4; it hi; pophi {r4-r7, pc}`)
    a_dial = ThumbAsm(VA_STUB_SOLO_DIAL)
    a_dial.cmp_imm(1, 4); a_dial.bcc("block", "hi")
    a_dial.push([0, 1], lr=True)
    a_dial.mov(0, 1); a_dial.bl(VA_HELPER_IS_SOLO_BLOCKED)
    a_dial.cmp_imm(0, 0)
    a_dial.raw(struct.pack("<HH", 0xE8BD, 0x4003))  # pop.w {r0, r1, lr}
    a_dial.bcc("block", "ne")
    a_dial.h(0x4770)
    a_dial.label("block")
    a_dial.pop([4, 5, 6, 7], pc=True)

    # 4) Card LP mode switch @ 0x0802C5B4 (4B: `ldr r0, =0x200000bc; ldr r3, =0x20000b3c`)
    a_clp = ThumbAsm(VA_STUB_SOLO_CARD_LP)
    a_clp.raw(struct.pack("<HH", 0xF898, 0x0000))   # ldrb.w r0, [r8]
    a_clp.cmp_imm(0, 5); a_clp.bcc("pass", "hs")
    a_clp.push([0], lr=True)
    a_clp.bl(VA_HELPER_IS_SOLO_BLOCKED)
    a_clp.cmp_imm(0, 0)
    a_clp.raw(struct.pack("<HH", 0xE8BD, 0x4001))   # pop.w {r0, lr}
    a_clp.bcc("pass", "eq")
    a_clp.b_w(0x0802C5EE)                           # pop.w {r4..ip, pc}
    a_clp.label("pass")
    a_clp.ldr_lit(0, RAM_BRAND)
    a_clp.ldr_lit(3, 0x20000B3C)                    # RAM_GRP_EN
    a_clp.h(0x4770)

    # 5) Slider LP mode switch @ 0x08025D4A (4B: `strb r4, [r7, #6]; ldr r0, =0x200000bc`)
    a_slp = ThumbAsm(VA_STUB_SOLO_SLD_LP)
    a_slp.strb_imm(4, 7, 6)
    a_slp.raw(struct.pack("<HH", 0xF898, 0x0000))   # ldrb.w r0, [r8]
    a_slp.cmp_imm(0, 5); a_slp.bcc("pass", "hs")
    a_slp.push([0], lr=True)
    a_slp.bl(VA_HELPER_IS_SOLO_BLOCKED)
    a_slp.cmp_imm(0, 0)
    a_slp.raw(struct.pack("<HH", 0xE8BD, 0x4001))   # pop.w {r0, lr}
    a_slp.bcc("pass", "eq")
    a_slp.b_w(0x080257E4)                           # pop.w {r3..fp, pc}
    a_slp.label("pass")
    a_slp.ldr_lit(0, RAM_BRAND)
    a_slp.h(0x4770)

    # 6a) Drawer ALL +/-0.3 @ 0x080A2984 & 0x080A2A26 (4B: `ldrb.w r0, [sb, r8]`)
    a_drw = ThumbAsm(VA_STUB_SOLO_DRW_ALL)
    a_drw.push([1], lr=True)
    a_drw.mov(0, 8); a_drw.bl(VA_HELPER_IS_SOLO_BLOCKED)
    a_drw.cmp_imm(0, 0)
    a_drw.raw(struct.pack("<HH", 0xE8BD, 0x4002))   # pop.w {r1, lr}
    a_drw.bcc("pass", "eq")
    a_drw.movs(0, 2)                                # pretend OFF so Ratio Lock & ALL skip!
    a_drw.h(0x4770)
    a_drw.label("pass")
    a_drw.raw(struct.pack("<HH", 0xF819, 0x0008))   # ldrb.w r0, [sb, r8]
    a_drw.h(0x4770)

    # 6b) Stock ALL r0-indexed @ 0x0802E188 & 0x0802E1A4 (4B: `ldrb.w sb, [r8, r0]`)
    a_s0 = ThumbAsm(VA_STUB_SOLO_STK_ALL_R0)
    a_s0.push([0, 1], lr=True)
    a_s0.bl(VA_HELPER_IS_SOLO_BLOCKED)
    a_s0.cmp_imm(0, 0)
    a_s0.raw(struct.pack("<HH", 0xE8BD, 0x4003))    # pop.w {r0, r1, lr}
    a_s0.bcc("pass", "eq")
    a_s0.raw(struct.pack("<HH", 0xF04F, 0x0902))    # mov.w sb, #2 (OFF)
    a_s0.h(0x4770)
    a_s0.label("pass")
    a_s0.raw(struct.pack("<HH", 0xF818, 0x9000))    # ldrb.w sb, [r8, r0]
    a_s0.h(0x4770)

    # 6c) Stock ALL r4-indexed @ 0x0802E206 & 0x0802E282 (4B: `ldrb.w r0, [r8, r4]`)
    a_s4 = ThumbAsm(VA_STUB_SOLO_STK_ALL_R4)
    a_s4.push([1], lr=True)
    a_s4.mov(0, 4); a_s4.bl(VA_HELPER_IS_SOLO_BLOCKED)
    a_s4.cmp_imm(0, 0)
    a_s4.raw(struct.pack("<HH", 0xE8BD, 0x4002))    # pop.w {r1, lr}
    a_s4.bcc("pass", "eq")
    a_s4.movs(0, 2)                                 # pretend OFF
    a_s4.h(0x4770)
    a_s4.label("pass")
    a_s4.raw(struct.pack("<HH", 0xF818, 0x0004))    # ldrb.w r0, [r8, r4]
    a_s4.h(0x4770)

    return (
        ah.build()[0], a_sld.build()[0], a_pm.build()[0], a_dial.build()[0],
        a_clp.build()[0], a_slp.build()[0], a_drw.build()[0], a_s0.build()[0], a_s4.build()[0],
    )


def build_pogo_rx_guard_stubs():
    """
    Prevents Pogo RX 0xB0 echo-back (on camera half-press shutter) from overwriting
    Solo-muted, HOLD, or (via Stage 3 redirect at 0x080A7F94) LOCKed groups to OFF/stale values.
    """
    # 1) Canon Pogo 0xB0 staging loop @ 0x0801D008 (r2 = grp 0..4; bl hook)
    a_stg = ThumbAsm(VA_STUB_POGO_RX_STAGE)
    a_stg.push([0], lr=True)
    a_stg.mov(0, 2)                                 # r0 = grp 0..4
    a_stg.bl(VA_HELPER_IS_SOLO_BLOCKED)             # preserves r1..r12; Stage 3 upgrades to LOCK+Solo+HOLD
    a_stg.cmp_imm(0, 0)
    a_stg.raw(struct.pack("<HH", 0xE8BD, 0x4001))   # pop.w {r0, lr} (preserves Z flag)
    a_stg.bcc("skip", "ne")
    a_stg.raw(bytes.fromhex("03eb4201"))            # add.w r1, r3, r2, lsl #1
    a_stg.h(0x4770)                                 # bx lr -> 0x0801D00C
    a_stg.label("skip")
    a_stg.b_w(0x0801D088)                           # loop increment (adds r0, r2, #1)

    # 2) Canon Pogo 0xB0 commit loop @ 0x0801D392 (r0 = grp 0..4; b.w hook — lr = 0x20000B26!)
    a_cmt = ThumbAsm(VA_STUB_POGO_RX_COMMIT)
    a_cmt.push([0], lr=True)                        # saves r0 (grp) AND lr (0x20000B26)
    a_cmt.bl(VA_HELPER_IS_SOLO_BLOCKED)             # preserves r1..r12
    a_cmt.cmp_imm(0, 0)
    a_cmt.raw(struct.pack("<HH", 0xE8BD, 0x4001))   # pop.w {r0, lr} (restores lr=0x20000B26, preserves Z)
    a_cmt.bcc("skip", "ne")
    a_cmt.raw(bytes.fromhex("00eb4002"))            # add.w r2, r0, r0, lsl #1
    a_cmt.b_w(0x0801D396)                           # resume Loop 2
    a_cmt.label("skip")
    a_cmt.b_w(0x0801D3C8)                           # skip writing 0x20000AFA/0B05/0B26

    # 3) Sony single-group M path @ 0x0801CFA8 ([r2] = [0x200000C8]; bl hook)
    a_sny = ThumbAsm(VA_STUB_POGO_RX_SONY)
    a_sny.push([0], lr=True)                        # preserves incoming mode in r0
    a_sny.ldrb_imm(0, 2, 0)                         # r0 = *[0x200000C8]
    a_sny.bl(VA_HELPER_IS_SOLO_BLOCKED)
    a_sny.cmp_imm(0, 0)
    a_sny.raw(struct.pack("<HH", 0xE8BD, 0x4001))   # pop.w {r0, lr} (preserves Z flag)
    a_sny.bcc("skip", "ne")
    a_sny.push([1], lr=False)
    a_sny.ldr_lit(1, RAM_GRP_MODE)
    a_sny.mov(12, 1)                                # ip = 0x20000AFA
    a_sny.pop([1], pc=False)
    a_sny.h(0x4770)                                 # bx lr -> 0x0801CFAC
    a_sny.label("skip")
    a_sny.b_w(0x0801D0C8)                           # skip M-group overwrite

    return a_stg.build()[0], a_cmt.build()[0], a_sny.build()[0]


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    orig = open(SRC_ORIG_BIN, "rb").read()
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5
    src = open(SRC_V192_BIN, "rb").read()
    assert hashlib.md5(src[:BODY_SIZE]).hexdigest() == V192_BODY_MD5

    buf = bytearray(src)
    report = [
        "Godox iT32 V1.18 Patch Report — Stage 2: v2.0_solo_hold (fixed)",
        f"Base: beta/v1.9.2_x5c_ttl_fix/iT32_V1.18.bin (Body MD5: {V192_BODY_MD5})",
    ]

    def put_free(va: int, data: bytes, desc: str):
        assert va + len(data) <= 0x080A8200, f"{desc} overflowed 0x080A8200! end=0x{va+len(data):08x}"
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

    # 1. Strings
    s_canon = make_fixed_strs(["Solo:OFF", "Solo:A", "Solo:B", "Solo:C", "Solo:D", "Solo:E", "HOLD"])
    s_nonc  = make_fixed_strs(["Solo:OFF", "Solo:M", "Solo:A", "Solo:B", "Solo:C", "Solo:D", "HOLD"])
    put_free(VA_STR_SOLO_CANON, s_canon, "STR_SOLO_CANON")
    put_free(VA_STR_SOLO_NONCANON, s_nonc, "STR_SOLO_NONCANON")

    # 2. v1.9 Preset Manager SRAM reclaim functions
    put_free(VA_HELPER_PRESET_SYNC_V20, build_preset_sync_v20(), "HELPER_PRESET_SYNC_V20")
    put_free(VA_HELPER_PRESET_BUILD_V20, build_preset_build_v20(), "HELPER_PRESET_BUILD_V20")
    put_free(VA_CB_PRESET_ACT_V20, build_cb_preset_act_v20(), "CB_PRESET_ACT_V20")

    put_patch(0x080A5EAC, "00f038f8", enc_bl(0x080A5EAC, VA_HELPER_PRESET_SYNC_V20), "STUB_POLL_V19_TAIL -> SYNC_V20")
    put_patch(0x080A69AA, "fff709fc", enc_bl(0x080A69AA, VA_HELPER_PRESET_BUILD_V20), "CB_DRAWER_PRESET_OPEN -> BUILD_V20")
    put_patch(0x080A6A42, "fff76dfa", enc_bl(0x080A6A42, VA_HELPER_PRESET_SYNC_V20), "CB_PRESET_SLOT -> SYNC_V20")
    # Redirect CB_PRESET_ACT entry (0x080A6A70) straight to CB_PRESET_ACT_V20
    put_patch(0x080A6A70, "f8b50446", enc_bw(0x080A6A70, VA_CB_PRESET_ACT_V20), "CB_PRESET_ACT -> ACT_V20")

    # 3. Solo / HOLD helpers & Drawer build
    put_free(VA_HELPER_GET_EFF_MODE, build_helper_get_eff_mode(), "HELPER_GET_EFF_MODE trampoline")
    put_free(VA_HELPER_EFF_MODE_V2, build_helper_get_eff_mode_v2(), "HELPER_EFF_MODE_V2 (TX+base_grp)")
    put_free(VA_HELPER_SYNC_SOLO_BTN, build_helper_sync_solo_btn(), "HELPER_SYNC_SOLO_BTN (0x200000BC)")
    put_free(VA_HELPER_SYNC_SOLO_UI, build_helper_sync_solo_ui(), "HELPER_SYNC_SOLO_UI (zero-layer flat dim)")
    put_free(VA_HELPER_APPLY_CARD_DIM, build_helper_apply_card_dim(), "HELPER_APPLY_CARD_DIM (0x56/0x20/0x21)")
    put_free(VA_STUB_BAR_REDRAW_TAIL, build_stub_bar_redraw_tail(), "STUB_BAR_REDRAW_TAIL")
    put_free(VA_HELPER_SET_SOLO_STATE, build_helper_set_solo_state(), "HELPER_SET_SOLO_STATE")
    put_free(VA_CB_DRAWER_SOLO, build_cb_drawer_solo(), "CB_DRAWER_SOLO")
    put_free(VA_HELPER_DRAWER_BUILD_V20, build_drawer_build_v20(), "HELPER_DRAWER_BUILD_V20")

    # Redirect drawer build caller at 0x080A30D2
    put_patch(0x080A30D2, "fff775fd", enc_bl(0x080A30D2, VA_HELPER_DRAWER_BUILD_V20), "DRAWER_OPEN -> DRAWER_BUILD_V20")

    # 4. RF / Pogo / TTL / Local / TEST / HOLD stubs
    s_r1r0, s_r0r1, s_pogo, s_29a52, s_loc = build_eff_mode_stubs()
    put_free(VA_STUB_EFF_MODE_R1_R0, s_r1r0, "STUB_EFF_MODE_R1_R0")
    put_free(VA_STUB_EFF_MODE_R0_R1, s_r0r1, "STUB_EFF_MODE_R0_R1")
    put_free(VA_STUB_EFF_MODE_POGO, s_pogo, "STUB_EFF_MODE_POGO")
    put_free(VA_STUB_EFF_MODE_29A52, s_29a52, "STUB_EFF_MODE_29A52")
    put_free(VA_STUB_EFF_MODE_LOCAL, s_loc, "STUB_EFF_MODE_LOCAL")

    put_patch(0x080274BA, "19f80010", enc_bl(0x080274BA, VA_STUB_EFF_MODE_R1_R0), "Main poll RF mode sync")
    put_patch(0x080274DE, "19f80010", enc_bl(0x080274DE, VA_STUB_EFF_MODE_R1_R0), "Main poll RF shadow write")
    put_patch(0x08027512, "19f80010", enc_bl(0x08027512, VA_STUB_EFF_MODE_R1_R0), "Main poll RF power sync")
    put_patch(0x0802725E, "18f80010", enc_bl(0x0802725E, VA_STUB_EFF_MODE_R1_R0), "TEST TX RF mode sync")
    put_patch(0x0802729C, "18f80010", enc_bl(0x0802729C, VA_STUB_EFF_MODE_R1_R0), "TEST TX RF power/OFF loop")
    put_patch(0x080272E6, "18f80010", enc_bl(0x080272E6, VA_STUB_EFF_MODE_R1_R0), "TEST TX MULTI loop")
    put_patch(0x08018F4A, "18f80100", enc_bl(0x08018F4A, VA_STUB_EFF_MODE_R0_R1), "Full TX RF sync")
    put_patch(0x08028778, "16f81110", enc_bl(0x08028778, VA_STUB_EFF_MODE_POGO), "Pogo 0xD0 pack")
    put_patch(0x08029A52, "125c0cf81320", enc_bl(0x08029A52, VA_STUB_EFF_MODE_29A52) + b"\x00\xbf", "TTL 0xB9 loop")
    put_patch(0x08013B1C, "0978405c", enc_bl(0x08013B1C, VA_STUB_EFF_MODE_LOCAL), "Local flash mode gate")

    s_gfire, s_gtest, s_gd5 = build_hold_gates()
    put_free(VA_STUB_HOLD_GATE_FIRE, s_gfire, "STUB_HOLD_GATE_FIRE")
    put_free(VA_STUB_HOLD_GATE_TEST, s_gtest, "STUB_HOLD_GATE_TEST")
    put_free(VA_STUB_HOLD_GATE_D5, s_gd5, "STUB_HOLD_GATE_D5 (0x080230F8)")
    put_patch(0x08013A9E, "0a2804d0", enc_bl(0x08013A9E, VA_STUB_HOLD_GATE_FIRE), "HOLD blocks D5 0x19 broadcast")
    put_patch(0x08030410, "00780328", enc_bl(0x08030410, VA_STUB_HOLD_GATE_TEST), "HOLD blocks physical TEST key")
    put_patch(0x080230F8, "05494978", enc_bw(0x080230F8, VA_STUB_HOLD_GATE_D5), "HOLD blocks all rf_send_d5 (0x09/0x19)")

    # 4b. Universal RF backstop (rf_send_a9 & rf_send_a9_fast)
    rf_f, rf_e1, rf_e2 = build_rf_a9_filter_stubs()
    put_free(VA_HELPER_RF_A9_FILTER, rf_f, "HELPER_RF_A9_FILTER")
    put_free(VA_STUB_RF_A9_ENTRY, rf_e1, "STUB_RF_A9_ENTRY")
    put_free(VA_STUB_RF_A9_FAST_ENTRY, rf_e2, "STUB_RF_A9_FAST_ENTRY")
    put_patch(0x08022DBC, "0c4b5b78", enc_bw(0x08022DBC, VA_STUB_RF_A9_ENTRY), "RF A9 universal solo filter")
    put_patch(0x08022DFC, "0c4b5b78", enc_bw(0x08022DFC, VA_STUB_RF_A9_FAST_ENTRY), "RF A9 fast universal solo filter")

    # 4c. Local TEST flash fire gates (0x080181F4 -> M/MULTI/TTL)
    lt_h, lt_m, lt_mu, lt_t = build_local_test_gate_stubs()
    put_free(VA_HELPER_LOCAL_TEST_MUTE, lt_h, "HELPER_LOCAL_TEST_MUTE")
    put_free(VA_STUB_LTEST_M, lt_m, "STUB_LTEST_M")
    put_free(VA_STUB_LTEST_MULTI, lt_mu, "STUB_LTEST_MULTI")
    put_free(VA_STUB_LTEST_TTL, lt_t, "STUB_LTEST_TTL")
    put_patch(0x080182BC, "06f0a6ff", enc_bl(0x080182BC, VA_STUB_LTEST_M), "Local TEST M solo gate")
    put_patch(0x08018320, "08f0e8fd", enc_bl(0x08018320, VA_STUB_LTEST_MULTI), "Local TEST MULTI solo gate")
    put_patch(0x08018330, "fef7fcf9", enc_bl(0x08018330, VA_STUB_LTEST_TTL), "Local TEST TTL solo gate")

    # 4d. Block non-soloed/HOLD TX adjustments (all 6 paths + Drawer ALL + Stock ALL)
    sb_h, sb_sld, sb_pm, sb_dial, sb_clp, sb_slp, sb_drw, sb_s0, sb_s4 = build_solo_adj_block_stubs()
    put_free(VA_HELPER_IS_SOLO_BLOCKED, sb_h, "HELPER_IS_SOLO_BLOCKED")
    put_free(VA_STUB_SOLO_SLIDER, sb_sld, "STUB_SOLO_SLIDER")
    put_free(VA_STUB_SOLO_PM_BTN, sb_pm, "STUB_SOLO_PM_BTN")
    put_free(VA_STUB_SOLO_DIAL, sb_dial, "STUB_SOLO_DIAL")
    put_free(VA_STUB_SOLO_CARD_LP, sb_clp, "STUB_SOLO_CARD_LP")
    put_free(VA_STUB_SOLO_SLD_LP, sb_slp, "STUB_SOLO_SLD_LP")
    put_free(VA_STUB_SOLO_DRW_ALL, sb_drw, "STUB_SOLO_DRW_ALL")
    put_free(VA_STUB_SOLO_STK_ALL_R0, sb_s0, "STUB_SOLO_STK_ALL_R0")
    put_free(VA_STUB_SOLO_STK_ALL_R4, sb_s4, "STUB_SOLO_STK_ALL_R4")

    put_patch(0x080257C8, "98f8001019f80120", enc_bl(0x080257C8, VA_STUB_SOLO_SLIDER) + b"\x00\xbf\x00\xbf", "Slider drag Solo/HOLD gate")
    put_patch(0x08024F0E, "20780428", enc_bl(0x08024F0E, VA_STUB_SOLO_PM_BTN), "TX - button Solo/HOLD gate")
    put_patch(0x08024F50, "20780428", enc_bl(0x08024F50, VA_STUB_SOLO_PM_BTN), "TX + button Solo/HOLD gate")
    put_patch(0x0801D948, "042988bff0bd", enc_bl(0x0801D948, VA_STUB_SOLO_DIAL) + b"\x00\xbf", "TX dial Solo/HOLD gate")
    put_patch(0x0802C5B4, "1e481f4b", enc_bl(0x0802C5B4, VA_STUB_SOLO_CARD_LP), "Card LP mode Solo/HOLD gate")
    put_patch(0x08025D4A, "bc714448", enc_bl(0x08025D4A, VA_STUB_SOLO_SLD_LP), "Slider LP mode Solo/HOLD gate")
    put_patch(0x080A2984, "19f80800", enc_bl(0x080A2984, VA_STUB_SOLO_DRW_ALL), "Drawer ALL Pass1 Solo/HOLD gate")
    put_patch(0x080A2A26, "19f80800", enc_bl(0x080A2A26, VA_STUB_SOLO_DRW_ALL), "Drawer ALL Pass2 Solo/HOLD gate")
    put_patch(0x0802E188, "18f80090", enc_bl(0x0802E188, VA_STUB_SOLO_STK_ALL_R0), "Stock ALL loop1 Solo/HOLD gate")
    put_patch(0x0802E1A4, "18f80090", enc_bl(0x0802E1A4, VA_STUB_SOLO_STK_ALL_R0), "Stock ALL loop2 Solo/HOLD gate")
    put_patch(0x0802E206, "18f80400", enc_bl(0x0802E206, VA_STUB_SOLO_STK_ALL_R4), "Stock ALL loop3 Solo/HOLD gate")
    put_patch(0x0802E282, "18f80400", enc_bl(0x0802E282, VA_STUB_SOLO_STK_ALL_R4), "Stock ALL loop4 Solo/HOLD gate")

    # 4e. Pogo RX 0xB0 echo-back guards (prevent half-press shutter from overwriting muted/HOLD/LOCK groups to OFF)
    prx_stg, prx_cmt, prx_sny = build_pogo_rx_guard_stubs()
    put_free(VA_STUB_POGO_RX_STAGE, prx_stg, "STUB_POGO_RX_STAGE (0x0801D008)")
    put_free(VA_STUB_POGO_RX_COMMIT, prx_cmt, "STUB_POGO_RX_COMMIT (0x0801D392, b.w)")
    put_free(VA_STUB_POGO_RX_SONY, prx_sny, "STUB_POGO_RX_SONY (0x0801CFA8)")
    put_patch(0x0801D008, "03eb4201", enc_bl(0x0801D008, VA_STUB_POGO_RX_STAGE), "Pogo RX Canon stage Solo/HOLD/LOCK guard")
    put_patch(0x0801D392, "00eb4002", enc_bw(0x0801D392, VA_STUB_POGO_RX_COMMIT), "Pogo RX Canon commit Solo/HOLD/LOCK guard")
    put_patch(0x0801CFA8, "dff884c1", enc_bl(0x0801CFA8, VA_STUB_POGO_RX_SONY), "Pogo RX Sony M-grp Solo/HOLD/LOCK guard")

    # 5. Scroll watch, pre-clear, poll tail, TX bar dim, auto-reset Solo on ALL OFF & Preset Apply
    put_free(VA_STUB_SCROLL_WATCH, build_scroll_watch_stub(), "STUB_SCROLL_WATCH")
    s_clr, s_poll, s_dim, s_ao, s_ap = build_misc_stubs()
    put_free(VA_STUB_BAR_PRE_CLR_V20, s_clr, "STUB_BAR_PRE_CLR_V20")
    put_free(VA_STUB_POLL_V20_TAIL, s_poll, "STUB_POLL_V20_TAIL")
    put_free(VA_STUB_TX_BAR_DIM, s_dim, "STUB_TX_BAR_DIM")
    put_free(VA_STUB_ALL_OFF_RST_SOLO, s_ao, "STUB_ALL_OFF_RST_SOLO")
    put_free(VA_STUB_APPLY_RST_SOLO, s_ap, "STUB_APPLY_RST_SOLO")

    put_patch(0x080A339A, "102818db", enc_bl(0x080A339A, VA_STUB_SCROLL_WATCH), "STUB_TOUCH_PRESS scroll check")
    put_patch(0x080A5D6E, "fff747ba", enc_bw(0x080A5D6E, VA_STUB_BAR_PRE_CLR_V20), "BAR_PRE_CLR_V19 -> V20")
    put_patch(0x080A5E6E, "81f7afba", enc_bw(0x080A5E6E, VA_STUB_POLL_V20_TAIL), "POLL_V19 fast -> V20")
    put_patch(0x080A5EB4, "81f78cba", enc_bw(0x080A5EB4, VA_STUB_POLL_V20_TAIL), "POLL_V19 tail -> V20")
    put_patch(0x0802542A, "0121d7f80401", enc_bl(0x0802542A, VA_STUB_TX_BAR_DIM) + b"\x00\xbf", "TX bar refresh dim non-solo")
    put_patch(0x08025042, "bde8f883", enc_bw(0x08025042, VA_STUB_BAR_REDRAW_TAIL), "FN_TX_BAR_REDRAW tail -> SYNC_SOLO_UI")
    put_patch(0x080A35DC, "fff748f9", enc_bl(0x080A35DC, VA_STUB_ALL_OFF_RST_SOLO), "ALL OFF resets Solo/HOLD")
    put_patch(0x080A6898, "85f7f4fe", enc_bl(0x080A6898, VA_STUB_APPLY_RST_SOLO), "Preset Apply resets Solo/HOLD")

    assert struct.unpack_from("<I", buf, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78

    body_md5_raw = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_raw
    body_md5 = body_md5_raw.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    diff_vs_v192 = sum(1 for a, b in zip(src[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    open(OUT_BIN, "wb").write(buf)
    report.append(f"Diff vs v1.9.2: {diff_vs_v192} B | Diff vs stock: {diff_vs_orig} B")
    report.append(f"Body MD5: {body_md5}")
    report.append(f"Full MD5: {full_md5}")
    open(REPORT_PATH, "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("\n".join(report))


if __name__ == "__main__":
    main()
