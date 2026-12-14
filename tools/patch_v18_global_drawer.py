#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v1.8 (P1: Global Console Drawer + ALL +/- with Ratio Lock + Long-Press All-OFF):
  Builds cleanly on top of verified read-only `releases/v1.7/iT32_V1.18.bin`
  and outputs ONLY to `beta/v1.8_global_drawer/iT32_V1.18.bin`.

  Features added on top of v1.7:
    1) Bottom-Edge Swipe-UP / Anywhere Swipe-DOWN Finger-Following Global Console Drawer
       (strict CCM RAM lazy-load + deferred lv_obj_del, matching native top-down dropdown):
       - Hooked ONLY at LVGL pointer press (`0x08049730 -> STUB_TOUCH_PRESS`); `0x0804972A`
         (`indev_proc_release`) and `0x0805E054` (`tx_scr` cb) remain 100% unmodified stock.
       - On TX main screen (normal TX mode, unlocked, official dropdown closed, no other popup),
         swiping UP from the bottom 34px strip (`y >= 138`) lazy-builds `drawer_bg` on 8px upward
         movement and tracks the finger live (`drawer_y = clamp(cur_y, 0, 172)`) at 50 FPS without
         touching any TX group slider. Releasing above `y <= 132` glides smoothly to `y = 0` (open);
         releasing below glides back down and frees all CCM RAM.
       - On the drawer screen, swiping DOWN (`dy >= 16px && dy >= |dx|`) from anywhere cancels
         any button press via `lv_indev_reset`, tracks the finger live (`drawer_y = cur_y - down_y`),
         and releasing past `y >= 40` glides smoothly off-screen and runs deferred `lv_obj_del`.
       - Short-pressing physical `MENU` also cleanly closes the drawer (or v1.7 alias popup).
       - Zero extra widgets created during Single -> TX screen transition (CCM peak unchanged at 0x1000E720).

    2) X3-Pro-Style Global `ALL -` / `ALL +` Bar with Cumulative Delta & Persistent Ratio Lock:
       - Top-left rounded bar (`180x64 px` at x=12, y=14): `-` | `+1.7` (starts at `0.0`) | `+`.
       - Every press steps ALL active (non-OFF) groups by +/- 1/3 stop (`+/-0.3`, X3 Pro style)
         regardless of whether the device is in 0.3 or 0.1 stop mode — including TTL groups (via
         stock FEC stepper `0x0802E2D8`) and 0.1-stop M values (via exact 1/3-stop delta LUTs).
       - Top-right `光比锁` + official 53x29 orange Toggle-Switch (`0x08057794`):
         * Persisted across power cycles inside bit 7 of EEPROM slot byte `eeprom[1]` (`0x20000AF9`
           slot, whose upper 3 bits are always stripped by stock `0x08023A2C: and #0x1f`, so factory
           EEPROM defaults to Ratio Lock ON and downgrading to stock firmware is 100% safe!).
         * Ratio Lock ON: if ANY active group would clip past `1/1 (0x00)`, `1/512 (0x5A)`, or
           TTL `+3.0`/`-3.0` (including e.g. `1/2 +0.9` + 0.3), blocks the entire step and plays a
           non-blocking red-border flash + horizontal shake animation on the ALL bar.
         * Ratio Lock OFF: clamps groups that reach their limit while continuing to adjust all
           other active groups until every active group hits the boundary.

    3) Bottom Row: Reserved Left Button Shape + Right Long-Press `全体OFF` Button:
       - Bottom-left (`142x64 px` at x=12, y=92): empty dark rounded button placeholder ready for P2.
       - Bottom-right (`148x64 px` at x=162, y=92): `全体OFF` button triggered ONLY on
         `LV_EVENT_LONG_PRESSED (5)` to prevent accidental trigger. Sets all 5 groups to OFF
         (`0x20000AFA[i]=2`, `0x20000B3C[i]=0`, clears bits 0..4 of `0x200009FA`), redraws TX UI
         (`0x08024FD0` + `0x08059290`), resets cumulative delta to `0.0`, and briefly flashes orange.

    4) All 7 embedded X5 sub-firmwares remain 100% UNCHANGED relative to v1.7 / v1.6.1.
"""

import ctypes
import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V17_BIN = os.path.join(ROOT, "releases", "v1.7", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v1.8_global_drawer")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V17_BODY_MD5 = "173cad985183d95ea19ba5adf21d268c"
V17_FULL_MD5 = "f15a4e10855211d5b5406ab1d07fdebe"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# ---- New v1.8 SRAM Layout (0x2001FF54..0x2001FF77; boot-cleared to 0x2001FF78, SAME ceiling as rev1!) ----
SRAM_V18_EXT            = 0x2001FF54  # 4B inside v1.7's already-cleared 0x2001FF54..0x2001FF57 padding!
SRAM_LAST_PRESS_T16     = 0x2001FF54  # ext+0x00 u16 (low 16-bit ms tick of last press)
SRAM_TOUCH_DOWN_Y       = 0x2001FF56  # ext+0x02 u8  (0..171)
SRAM_EDGE_STATE         = 0x2001FF57  # ext+0x03 u8  (0=idle, 0x80=normal, 0x81=TX bottom armed, 0x82=Drawer watch, 0x83=swallow, 0x84=drag-open, 0x85=drag-close)
SRAM_V18_BASE           = 0x2001FF58  # ext+0x04 (32B: 0x2001FF58..0x2001FF77, identical ceiling to rev1!)
SRAM_DRAWER_OPEN        = 0x2001FF58  # +0x00 u8 (0=closed, 1=open@y=0, 2=anim/drag UP->0, 3=anim/drag DOWN->172)
SRAM_DRAWER_DEL_REQ     = 0x2001FF59  # +0x01 u8 (1=deferred lv_obj_del(drawer_bg))
SRAM_RATIO_LOCK_OFF     = 0x2001FF5A  # +0x02 u8 (0=Ratio Lock ON [default], 1=OFF; persisted in EEPROM)
SRAM_ALL_STEPS          = 0x2001FF5B  # +0x03 i8 (signed 1/3-stop delta count since open: -27..+27)
SRAM_TOUCH_DOWN_X_HALF  = 0x2001FF5C  # +0x04 u8 (cur_x >> 1, 0..159)
SRAM_DRAWER_CUR_Y       = 0x2001FF5D  # +0x05 u8 (live drawer_bg top Y in 0..172)
SRAM_SHAKE_PHASE        = 0x2001FF5E  # +0x06 u8 (0=idle, 1..6=shake/red-border flash)
SRAM_OFF_FLASH_PHASE    = 0x2001FF5F  # +0x07 u8 (0=idle, 1=orange flash on 全体OFF)
SRAM_ANIM_TICK          = 0x2001FF60  # +0x08 u32 (ms timestamp from 0x20001104)
SRAM_DRAWER_BG          = 0x2001FF64  # +0x0C lv_obj_t*
SRAM_DRAWER_ALL_BAR     = 0x2001FF68  # +0x10 lv_obj_t*
SRAM_DRAWER_VAL_LBL     = 0x2001FF6C  # +0x14 lv_obj_t*
SRAM_DRAWER_LOCK_SW     = 0x2001FF70  # +0x18 lv_obj_t*
SRAM_DRAWER_OFF_BTN     = 0x2001FF74  # +0x1C lv_obj_t*
SRAM_CLEAR_END_V18      = 0x2001FF78  # IDENTICAL ceiling to rev1 (leaves 0x2001FF78..0x2001FF7F 8B untouched!)

# ---- Existing v1.5 / v1.6 / v1.7 SRAM Addresses ----
SRAM_V15_PENDING_CLOSE  = 0x2001FE85
SRAM_V15_POPUP_OPEN     = 0x2001FE86
SRAM_V15_POPUP_GRP      = 0x2001FE87
SRAM_V16_ZOOM_OPEN      = 0x2001FEB8
SRAM_V17_GRP_ALIAS      = 0x2001FF0C  # u8[5] (0=default letter, 1..11=CN alias)
SRAM_V17_ALIAS_OPEN     = 0x2001FF11
VA_V15_STR_ICON_BACK    = 0x0809DBF0  # "\xee\x9a\x92\0"
VA_V16_HELPER_SYNC_ZOOM = 0x0809EA80
VA_V16_HELPER_ZOOM_HIDE = 0x0809EC80
VA_V16_STUB_MENU_CLOSE  = 0x0809ECD0
VA_V17_HELPER_SYNC_GRP_LABEL = 0x080A0C00
VA_V17_HELPER_ALIAS_HIDE     = 0x080A11C0

# ---- Per-Group Min-Power SRAM (inside ALREADY boot-cleared unused gaps! 0x0809D11C stays 0x2001FF78!) ----
# Gap A: 0x2001FE64..0x2001FE83 (32B between NEW_UI_TX_ADDR end 0x2001FE64 and SRAM_V15_BASE 0x2001FE84)
SRAM_MINP_BASE          = 0x2001FE64
SRAM_GRP_MIN_IDX        = 0x2001FE64  # +0x00 u8[5] (0=1/512 [0x5A], 1=1/256 [0x50], 2=1/128 [0x46])
SRAM_MINP_OPEN          = 0x2001FE69  # +0x05 u8 (0=closed, 1=3-option overlay open)
SRAM_MINP_DEL_REQ       = 0x2001FE6A  # +0x06 u8 (1=deferred lv_obj_del(minp_bg))
SRAM_POPUP_MINP_BTN     = 0x2001FE6C  # +0x08 lv_obj_t* (Row 3 right button inside popup_card)
SRAM_POPUP_MINP_LBL     = 0x2001FE70  # +0x0C lv_obj_t*
SRAM_MINP_BG            = 0x2001FE74  # +0x10 lv_obj_t* (lazy-loaded 3-option overlay backdrop)
SRAM_MINP_TITLE_LBL     = 0x2001FE78  # +0x14 lv_obj_t*
# Gap B: 0x2001FC24..0x2001FC3F (28B between NEW_POGO_STAGE_ADDR end 0x2001FC24 and NEW_UI_TX_ADDR 0x2001FC40)
SRAM_MINP_OPT_BTNS      = 0x2001FC24  # lv_obj_t*[3] (0x2001FC24..0x2001FC2F: 1/512, 1/256, 1/128)

# ---- Free Flash Layout (inside verified 0xFF region 0x080A13EC .. 0x080ABFFF) ----
VA_STR_LOCK_CN          = 0x080A1400  # "光比锁\0" (10B)
VA_STR_ALL_OFF_CN       = 0x080A140C  # "全体OFF\0" (10B)
VA_STR_MINUS            = 0x080A1418  # "-\0" (2B)
VA_STR_PLUS             = 0x080A141C  # "+\0" (2B)
VA_STR_ZERO             = 0x080A1420  # "0.0\0" (4B)
VA_STR_FMT_POS          = 0x080A1424  # "+%d.%d\0" (7B)
VA_STR_FMT_NEG          = 0x080A142C  # "-%d.%d\0" (7B)
VA_LUT_STEP_UP          = 0x080A1434  # 10B: [3,3,3,3,3,3,3,4,4,4]
VA_LUT_STEP_DN          = 0x080A1440  # 10B: [3,3,3,4,4,4,3,3,3,3]
VA_LUT_REM_TENTHS       = 0x080A144C  # 3B:  [0,3,7]
VA_LUT_SHAKE_X          = 0x080A1450  # 7B:  [12,6,18,8,16,10,12]

VA_FONT_DRAWER_20       = 0x080A1480  # 19px Bold 4bpp font (F,O,全,体,光,比,锁; ~1.5 KB)
VA_FONT_DRAWER_BIG      = 0x080A1C00  # 26px Bold 4bpp font (+,-,.,0..9; ~2.5 KB)

VA_STUB_EEPROM_PACK          = 0x080A2680
VA_STUB_EEPROM_UNPACK        = 0x080A2720
VA_HELPER_DRAWER_SYNC_VAL    = 0x080A2870
VA_HELPER_DRAWER_START_SHAKE = 0x080A2900
VA_HELPER_DRAWER_STEP_ALL    = 0x080A2970
VA_HELPER_DRAWER_BUILD       = 0x080A2BC0
VA_HELPER_DRAWER_OPEN        = 0x080A30A0
VA_HELPER_DRAWER_HIDE        = 0x080A31A0
VA_STUB_TOUCH_PRESS          = 0x080A3210
VA_CB_DRAWER_MINUS           = 0x080A34D0
VA_CB_DRAWER_PLUS            = 0x080A3500
VA_CB_DRAWER_LOCK_SW         = 0x080A3530
VA_CB_DRAWER_ALL_OFF         = 0x080A3590
VA_STUB_KEY_REL_V18          = 0x080A3720
VA_STUB_MENU_CLOSE_V18       = 0x080A3760
VA_STUB_POLL_V18_TAIL        = 0x080A37D0

# ---- Per-Group Min-Power Font, Tables & Code (0x080A3B00..0x080A5800) ----
VA_FONT_MINP_20              = 0x080A3B00  # 19px Bold 4bpp font (最,低,功,率,/,1,2,5,6,8; ~2.2 KB)
VA_LUT_MIN_PWR               = 0x080A4400  # 3B: [0x5A, 0x50, 0x46] (1/512, 1/256, 1/128)
VA_LUT_MIN_THIRD             = 0x080A4404  # 3B: [0x1B, 0x18, 0x15] (27, 24, 21)
VA_LUT_DEC_TO_THIRD          = 0x080A4408  # 10B: [0,0,1,1,1,2,2,2,2,3]
VA_STR_MINP_TITLE            = 0x080A4414  # "%c 最低功率\0" (16B)
VA_MINP_BTN_STRS             = 0x080A4424  # 3 x 12B fixed-stride: "最低1/512", "最低1/256", "最低1/128"
VA_MINP_OPT_STRS             = 0x080A4448  # 3 x 8B  fixed-stride: "1/512", "1/256", "1/128"

VA_HELPER_GET_GRP_MIN_PWR    = 0x080A4500
VA_STUB_POPUP_BUILD_MINP     = 0x080A4570
VA_HELPER_POPUP_SYNC_MINP    = 0x080A46D0
VA_HELPER_MINP_SYNC_HL       = 0x080A4750
VA_HELPER_MINP_BUILD         = 0x080A47E0
VA_HELPER_MINP_OPEN          = 0x080A4AF0
VA_HELPER_MINP_HIDE          = 0x080A4BC0
VA_CB_MINP_BTN_CLICK         = 0x080A4C20
VA_CB_MINP_BG                = 0x080A4C50
VA_CB_MINP_BACK              = 0x080A4C90
VA_CB_MINP_OPT               = 0x080A4CC0
VA_STUB_POPUP_HIDE_V18       = 0x080A4DC0
VA_STUB_ALIAS_SAVE_HIDE      = 0x080A4E00
VA_STUB_STEP_TX_BTN          = 0x080A4E30
VA_STUB_STEP_TX_DIAL         = 0x080A4E80
VA_STUB_STOCK_ALL_MIN_CHK    = 0x080A4EE0
VA_STUB_STEP_STOCK_ALL       = 0x080A4F30
VA_STUB_TCM_CLAMP_MINP       = 0x080A4F80
VA_STUB_SLIDER_REFRESH_M     = 0x080A4FC0
VA_STUB_SLIDER_CB_M          = 0x080A50B0
VA_STUB_BAR_INIT_SYNC_DOTS   = 0x080A51D0

# ---- Stock Firmware Symbols ----
FN_EEPROM_PACK          = 0x08014664
FN_MENU_SHORT           = 0x080209F8
FN_UI_REFRESH_MODES     = 0x08024FD0
FN_MAIN_POLL_ORIG       = 0x080273D0
FN_UI_DESELECT_BARS     = 0x0802C684
FN_TTL_FEC_STEP         = 0x0802E2D8
FN_POWER_STEP_ORIG      = 0x0802E504
FN_INDEV_PROC_PRESS     = 0x0803F498
FN_INDEV_PROC_RELEASE   = 0x0803F940
FN_EEPROM_UNPACK        = 0x080407BC
FN_LV_BAR_SET_RANGE     = 0x0804193C
FN_LV_BAR_SET_VAL       = 0x080419D8
FN_LV_COLOR_HEX         = 0x08042A7C
FN_LV_COLOR_WHITE       = 0x08042B7A
FN_LV_DISP_GET_SCR_ACT  = 0x08042FE4  # lv_disp_get_scr_act ([disp+0x10], NOT 0x08042FBE which is layer_top!)
FN_LV_EVT_CODE          = 0x08047854
FN_LV_EVT_TARGET        = 0x0804785C
FN_LV_EVT_CURR_TGT      = 0x080478CC
FN_LV_FONT_GET_BMP_TXT  = 0x08047998
FN_LV_FONT_GET_DSC_TXT  = 0x08047A94
FN_LV_GRP_REM_OBJ       = 0x0804860C
FN_LV_INDEV_GET_ACT     = 0x080494CC
FN_LV_INDEV_GET_GESTURE = 0x080494D8
FN_LV_INDEV_RESET       = 0x08049B54
FN_LV_LBL_SET_TEXT      = 0x0804AB8C
FN_LV_LBL_SET_FMT       = 0x0804AC0A
FN_LV_OBJ_ADD_EVT       = 0x0804B6F0
FN_LV_OBJ_ADD_FLAG      = 0x0804B792
FN_LV_OBJ_ADD_STATE     = 0x0804B806
FN_LV_OBJ_ALIGN         = 0x0804B8CA
FN_LV_OBJ_CLR_FLAG      = 0x0804C0BE
FN_LV_OBJ_CLR_STATE     = 0x0804C138
FN_LV_OBJ_CREATE        = 0x0804C1E0
FN_LV_OBJ_DEL           = 0x0804C1F8
FN_LV_OBJ_HAS_STATE     = 0x0804DD18
FN_LV_OBJ_IS_VALID      = 0x0804E4B4
FN_LV_OBJ_SET_SIZE      = 0x0804FAE0
FN_LV_SET_BG_COLOR      = 0x0804FDC8
FN_LV_SET_BG_OPA        = 0x0804FDE0
FN_LV_SET_BORDER_COLOR  = 0x0804FDEA
FN_LV_SET_BORDER_OPA    = 0x0804FE02
FN_LV_SET_BORDER_W      = 0x0804FE0C
FN_LV_SET_PAD_ALL       = 0x0804FE82
FN_LV_SET_RADIUS        = 0x0804FED8
FN_LV_OBJ_SET_Y         = 0x0804FFBA
FN_UI_CREATE_LABEL      = 0x0805745C
FN_UI_CREATE_SWITCH     = 0x08057794
FN_UI_REFRESH_SLIDERS   = 0x08059290

ADDR_FONT_MAIN_24       = 0x0806FFD0
ADDR_FONT_ICON_24       = 0x08087910  # Native icon font containing U+E692 back arrow

# Stock RAM Addresses
RAM_CAMERA_BRAND        = 0x200000BC  # 1 = Canon
RAM_IS_CANON            = 0x200000C8  # 1 = Canon (A..E), 0 = non-Canon (M,A..D)
RAM_TTL_MIN_FEC         = 0x200000DE
RAM_TTL_MAX_FEC         = 0x200000F0
RAM_HSS_ACTIVE          = 0x2000010B  # != 0 when HSS active
RAM_STEP_MODE           = 0x20000115  # 0 = 0.1-stop, != 0 = 0.3-stop
RAM_EEPROM_MGR          = 0x2000081C  # +0x04 u8 save_req flag
RAM_SYS_MODE            = 0x20000828  # 3 = TX
RAM_GRP_EN_MASK         = 0x200009FA  # u8 bitmask of enabled groups (bit i)
RAM_SYNC_MODE           = 0x20000AF9  # bits 0..1 == 2 -> Multi mode; bit 7 unused!
RAM_GRP_MODE            = 0x20000AFA  # u8[6] (0=TTL, 1=M, 2=OFF)
RAM_GRP_M_PWR           = 0x20000B05  # u8[6] (0x00=1/1 .. 0x5A=1/512)
RAM_GRP_TTL_FEC         = 0x20000B26  # u8[6]
RAM_CANON_LOCAL_M       = 0x20000B30  # != 0 when Canon on-camera M flash active
RAM_GRP_EN              = 0x20000B3C  # u8[6] (1=active, 0=OFF)
RAM_UI_MGR              = 0x20000BDC  # +0x78 tx_scr
RAM_TOUCH_LOCK          = 0x20000BDE  # u8 (0=unlocked)
RAM_TX_SEL_GRP          = 0x20000DA4  # u8 currently selected TX group (0..4)
RAM_TX_SWIPE_BLOCK      = 0x20000DB4  # u8 (1=block gesture in 0x0802C86C)
RAM_LV_TICK_MS          = 0x20001104  # u32 ms tick
RAM_INDEV_TOUCHPAD_PTR  = 0x2000104C  # lv_indev_t* written by lv_port_indev_init (0x0805038C)
RAM_EEPROM_BUF          = 0x200011A8  # 80B active EEPROM slot (+0x01 = RAM_SYNC_MODE, +0x29..0x2D = RAM_GRP_EN[0..4])

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


# ============================================================================
# Thumb-2 Encoders & Mini-Assembler (Verified via Capstone Round-Trip)
# ============================================================================

def enc_t32_bl(from_addr: int, to_addr: int) -> bytes:
    rel = to_addr - (from_addr + 4)
    assert -16777216 <= rel <= 16777214 and (rel & 1) == 0, f"BL out of range: {rel}"
    s = (rel >> 24) & 1; i1 = (rel >> 23) & 1; i2 = (rel >> 22) & 1
    j1 = (~(i1 ^ s)) & 1; j2 = (~(i2 ^ s)) & 1
    imm10 = (rel >> 12) & 0x3FF; imm11 = (rel >> 1) & 0x7FF
    return struct.pack("<HH", 0xF000 | (s << 10) | imm10, 0xD000 | (j1 << 13) | (1 << 12) | (j2 << 11) | imm11)


def enc_t32_b(from_addr: int, to_addr: int) -> bytes:
    rel = to_addr - (from_addr + 4)
    assert -16777216 <= rel <= 16777214 and (rel & 1) == 0, f"B.W out of range: {rel}"
    s = (rel >> 24) & 1; i1 = (rel >> 23) & 1; i2 = (rel >> 22) & 1
    j1 = (~(i1 ^ s)) & 1; j2 = (~(i2 ^ s)) & 1
    imm10 = (rel >> 12) & 0x3FF; imm11 = (rel >> 1) & 0x7FF
    return struct.pack("<HH", 0xF000 | (s << 10) | imm10, 0x9000 | (j1 << 13) | (1 << 12) | (j2 << 11) | imm11)


COND_CODES = {
    "eq": 0, "ne": 1, "cs": 2, "hs": 2, "cc": 3, "lo": 3,
    "mi": 4, "pl": 5, "vs": 6, "vc": 7, "hi": 8, "ls": 9,
    "ge": 10, "lt": 11, "gt": 12, "le": 13,
}


def enc_t32_bcc(cond: str, from_addr: int, to_addr: int) -> bytes:
    c = COND_CODES[cond]
    rel = to_addr - (from_addr + 4)
    assert -1048576 <= rel <= 1048574 and (rel & 1) == 0, f"B{cond}.W out of range: {rel}"
    s = (rel >> 20) & 1; j2 = (rel >> 19) & 1; j1 = (rel >> 18) & 1
    imm6 = (rel >> 12) & 0x3F; imm11 = (rel >> 1) & 0x7FF
    return struct.pack("<HH", 0xF000 | (s << 10) | (c << 6) | imm6, 0x8000 | (j1 << 13) | (j2 << 11) | imm11)


def enc_t16_bcc(cond: str, from_addr: int, to_addr: int) -> bytes:
    c = COND_CODES[cond]
    rel = to_addr - (from_addr + 4)
    assert -256 <= rel <= 254 and (rel & 1) == 0, f"B{cond} out of range: {rel}"
    return struct.pack("<H", 0xD000 | (c << 8) | ((rel >> 1) & 0xFF))


def enc_t16_b(from_addr: int, to_addr: int) -> bytes:
    rel = to_addr - (from_addr + 4)
    assert -2048 <= rel <= 2046 and (rel & 1) == 0, f"B out of range: {rel}"
    return struct.pack("<H", 0xE000 | ((rel >> 1) & 0x7FF))


class ThumbAsm:
    def __init__(self, base_va: int):
        self.base_va = base_va
        self.items = []
        self.labels = {}
        self.pool_vals = []
        self.pool_map = {}
        self.offset = 0

    def label(self, name: str):
        assert name not in self.labels, f"Duplicate label {name}"
        self.labels[name] = self.offset

    def _emit(self, size: int, fn):
        self.items.append((self.offset, size, fn))
        self.offset += size

    def h(self, hw: int): self._emit(2, lambda pc, v=hw: struct.pack("<H", v))
    def w(self, hw1: int, hw2: int): self._emit(4, lambda pc, a=hw1, b=hw2: struct.pack("<HH", a, b))
    def raw(self, data: bytes): self._emit(len(data), lambda pc, d=data: d)
    def nop(self): self.h(0xBF00)

    def movs(self, rd: int, imm8: int):
        assert 0 <= rd <= 7 and 0 <= imm8 <= 255
        self.h(0x2000 | (rd << 8) | imm8)

    def mov_w_imm(self, rd: int, imm16: int):
        assert 0 <= rd <= 12 and 0 <= imm16 <= 0xFFFF
        if imm16 <= 255 and rd <= 7:
            self.movs(rd, imm16)
        else:
            imm4 = (imm16 >> 12) & 0xF; i = (imm16 >> 11) & 1
            imm3 = (imm16 >> 8) & 0x7; imm8 = imm16 & 0xFF
            self.w(0xF240 | (i << 10) | imm4, (imm3 << 12) | (rd << 8) | imm8)

    def mvn_imm(self, rd: int, imm8: int):
        assert 0 <= rd <= 12 and 0 <= imm8 <= 255
        self.w(0xF06F, (rd << 8) | imm8)

    def mov(self, rd: int, rm: int):
        self.h(0x4600 | ((rd & 8) << 4) | (rm << 3) | (rd & 7))

    def adds_imm3(self, rd: int, rn: int, imm3: int):
        assert 0 <= rd <= 7 and 0 <= rn <= 7 and 0 <= imm3 <= 7
        self.h(0x1C00 | (imm3 << 6) | (rn << 3) | rd)

    def subs_imm3(self, rd: int, rn: int, imm3: int):
        assert 0 <= rd <= 7 and 0 <= rn <= 7 and 0 <= imm3 <= 7
        self.h(0x1E00 | (imm3 << 6) | (rn << 3) | rd)

    def adds_imm8(self, rd: int, imm8: int):
        assert 0 <= rd <= 7 and 0 <= imm8 <= 255
        self.h(0x3000 | (rd << 8) | imm8)

    def subs_imm8(self, rd: int, imm8: int):
        assert 0 <= rd <= 7 and 0 <= imm8 <= 255
        self.h(0x3800 | (rd << 8) | imm8)

    def add_reg(self, rd: int, rn: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rn <= 7 and 0 <= rm <= 7
        self.h(0x1800 | (rm << 6) | (rn << 3) | rd)

    def sub_reg(self, rd: int, rn: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rn <= 7 and 0 <= rm <= 7
        self.h(0x1A00 | (rm << 6) | (rn << 3) | rd)

    def rsbs_zero(self, rd: int, rn: int):
        assert 0 <= rd <= 7 and 0 <= rn <= 7
        self.h(0x4240 | (rn << 3) | rd)

    def uxth(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0xB280 | (rm << 3) | rd)

    def sxtb(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0xB240 | (rm << 3) | rd)

    def lsls_imm(self, rd: int, rm: int, imm5: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7 and 0 <= imm5 <= 31
        self.h(0x0000 | (imm5 << 6) | (rm << 3) | rd)

    def lsrs_imm(self, rd: int, rm: int, imm5: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7 and 1 <= imm5 <= 32
        self.h(0x0800 | ((imm5 & 31) << 6) | (rm << 3) | rd)

    def orr_imm(self, rd: int, rn: int, imm8: int):
        assert 0 <= rd <= 12 and 0 <= rn <= 12 and 0 <= imm8 <= 255
        self.w(0xF040 | rn, (rd << 8) | imm8)

    def orr_reg(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0x4300 | (rm << 3) | rd)

    def mul_w(self, rd: int, rn: int, rm: int):
        assert 0 <= rd <= 12 and 0 <= rn <= 12 and 0 <= rm <= 12
        self.w(0xFB00 | rn, 0xF000 | (rd << 8) | rm)

    def bic_imm(self, rd: int, rn: int, imm8: int):
        assert 0 <= rd <= 12 and 0 <= rn <= 12 and 0 <= imm8 <= 255
        self.w(0xF020 | rn, (rd << 8) | imm8)

    def and_imm(self, rd: int, rn: int, imm8: int):
        assert 0 <= rd <= 12 and 0 <= rn <= 12 and 0 <= imm8 <= 255
        self.w(0xF000 | rn, (rd << 8) | imm8)

    def tst_imm(self, rn: int, imm8: int):
        assert 0 <= rn <= 12 and 0 <= imm8 <= 255
        self.w(0xF010 | rn, 0x0F00 | imm8)

    def udiv(self, rd: int, rn: int, rm: int):
        assert 0 <= rd <= 12 and 0 <= rn <= 12 and 0 <= rm <= 12
        self.w(0xFBB0 | rn, 0xF0F0 | (rd << 8) | rm)

    def mls(self, rd: int, rn: int, rm: int, ra: int):
        """Rd = Ra - Rn * Rm"""
        assert 0 <= rd <= 12 and 0 <= rn <= 12 and 0 <= rm <= 12 and 0 <= ra <= 12
        self.w(0xFB00 | rn, (ra << 12) | (rd << 8) | 0x0010 | rm)

    def cmp_imm(self, rn: int, imm8: int):
        if rn <= 7:
            assert 0 <= imm8 <= 255
            self.h(0x2800 | (rn << 8) | imm8)
        else:
            assert 0 <= rn <= 12 and 0 <= imm8 <= 255
            self.w(0xF1B0 | rn, 0x0F00 | imm8)

    def cmp_reg(self, rn: int, rm: int):
        if rn <= 7 and rm <= 7:
            self.h(0x4280 | (rm << 3) | rn)
        else:
            self.h(0x4500 | ((rn & 8) << 4) | (rm << 3) | (rn & 7))

    def ldr_imm(self, rt: int, rn: int, imm_bytes: int):
        assert imm_bytes % 4 == 0
        if rt <= 7 and rn <= 7 and imm_bytes <= 124:
            self.h(0x6800 | ((imm_bytes // 4) << 6) | (rn << 3) | rt)
        else:
            self.w(0xF8D0 | rn, (rt << 12) | imm_bytes)

    def str_imm(self, rt: int, rn: int, imm_bytes: int):
        assert imm_bytes % 4 == 0
        if rt <= 7 and rn <= 7 and imm_bytes <= 124:
            self.h(0x6000 | ((imm_bytes // 4) << 6) | (rn << 3) | rt)
        else:
            self.w(0xF8C0 | rn, (rt << 12) | imm_bytes)

    def ldrh_imm(self, rt: int, rn: int, imm_bytes: int):
        assert imm_bytes % 2 == 0
        if rt <= 7 and rn <= 7 and imm_bytes <= 62:
            self.h(0x8800 | ((imm_bytes // 2) << 6) | (rn << 3) | rt)
        else:
            self.w(0xF8B0 | rn, (rt << 12) | imm_bytes)

    def ldrsh_imm(self, rt: int, rn: int, imm_bytes: int):
        assert 0 <= rt <= 12 and 0 <= rn <= 12 and 0 <= imm_bytes <= 4095
        self.w(0xF9B0 | rn, (rt << 12) | imm_bytes)

    def strh_imm(self, rt: int, rn: int, imm_bytes: int):
        assert imm_bytes % 2 == 0
        if rt <= 7 and rn <= 7 and imm_bytes <= 62:
            self.h(0x8000 | ((imm_bytes // 2) << 6) | (rn << 3) | rt)
        else:
            self.w(0xF8A0 | rn, (rt << 12) | imm_bytes)

    def ldrb_imm(self, rt: int, rn: int, imm: int):
        if rt <= 7 and rn <= 7 and imm <= 31:
            self.h(0x7800 | (imm << 6) | (rn << 3) | rt)
        else:
            self.w(0xF890 | rn, (rt << 12) | imm)

    def ldrsb_imm(self, rt: int, rn: int, imm: int):
        assert 0 <= rt <= 12 and 0 <= rn <= 12 and 0 <= imm <= 4095
        self.w(0xF990 | rn, (rt << 12) | imm)

    def strb_imm(self, rt: int, rn: int, imm: int):
        if rt <= 7 and rn <= 7 and imm <= 31:
            self.h(0x7000 | (imm << 6) | (rn << 3) | rt)
        else:
            self.w(0xF880 | rn, (rt << 12) | imm)

    def ldrb_reg(self, rt: int, rn: int, rm: int):
        if rt <= 7 and rn <= 7 and rm <= 7:
            self.h(0x5C00 | (rm << 6) | (rn << 3) | rt)
        else:
            self.w(0xF810 | rn, (rt << 12) | rm)

    def strb_reg(self, rt: int, rn: int, rm: int):
        if rt <= 7 and rn <= 7 and rm <= 7:
            self.h(0x5400 | (rm << 6) | (rn << 3) | rt)
        else:
            self.w(0xF800 | rn, (rt << 12) | rm)

    def ldr_reg(self, rt: int, rn: int, rm: int):
        if rt <= 7 and rn <= 7 and rm <= 7:
            self.h(0x5800 | (rm << 6) | (rn << 3) | rt)
        else:
            self.w(0xF850 | rn, (rt << 12) | rm)

    def str_reg(self, rt: int, rn: int, rm: int):
        if rt <= 7 and rn <= 7 and rm <= 7:
            self.h(0x5000 | (rm << 6) | (rn << 3) | rt)
        else:
            self.w(0xF840 | rn, (rt << 12) | rm)

    def str_sp(self, rt: int, imm_bytes: int):
        assert 0 <= rt <= 7 and imm_bytes % 4 == 0 and imm_bytes <= 1020
        self.h(0x9000 | (rt << 8) | (imm_bytes // 4))

    def ldr_sp(self, rt: int, imm_bytes: int):
        assert 0 <= rt <= 7 and imm_bytes % 4 == 0 and imm_bytes <= 1020
        self.h(0x9800 | (rt << 8) | (imm_bytes // 4))

    def sub_sp(self, imm_bytes: int):
        assert imm_bytes % 4 == 0 and imm_bytes <= 508
        self.h(0xB080 | (imm_bytes // 4))

    def add_sp(self, imm_bytes: int):
        assert imm_bytes % 4 == 0 and imm_bytes <= 508
        self.h(0xB000 | (imm_bytes // 4))

    def push(self, regs, lr: bool = False):
        if all(r <= 7 for r in regs):
            self.h(0xB400 | ((1 << 8) if lr else 0) | sum(1 << r for r in regs))
        else:
            self.w(0xE92D, sum(1 << r for r in regs) | ((1 << 14) if lr else 0))

    def pop(self, regs, pc: bool = False, lr: bool = False):
        if all(r <= 7 for r in regs) and not lr:
            self.h(0xBC00 | ((1 << 8) if pc else 0) | sum(1 << r for r in regs))
        else:
            self.w(0xE8BD, sum(1 << r for r in regs) | ((1 << 15) if pc else 0) | ((1 << 14) if lr else 0))

    def b(self, target):
        if isinstance(target, int): self._emit(4, lambda pc, t=target: enc_t32_b(pc, t))
        else: self._emit(2, lambda pc, lbl=target: enc_t16_b(pc, self.base_va + self.labels[lbl]))

    def b_w(self, target):
        if isinstance(target, int): self._emit(4, lambda pc, t=target: enc_t32_b(pc, t))
        else: self._emit(4, lambda pc, lbl=target: enc_t32_b(pc, self.base_va + self.labels[lbl]))

    def bcc(self, target, cond: str):
        if isinstance(target, int): self._emit(4, lambda pc, c=cond, t=target: enc_t32_bcc(c, pc, t))
        else: self._emit(2, lambda pc, c=cond, lbl=target: enc_t16_bcc(c, pc, self.base_va + self.labels[lbl]))

    def bcc_w(self, target, cond: str):
        if isinstance(target, int): self._emit(4, lambda pc, c=cond, t=target: enc_t32_bcc(c, pc, t))
        else: self._emit(4, lambda pc, c=cond, lbl=target: enc_t32_bcc(c, pc, self.base_va + self.labels[lbl]))

    def bl(self, target):
        if isinstance(target, int): self._emit(4, lambda pc, t=target: enc_t32_bl(pc, t))
        else: self._emit(4, lambda pc, lbl=target: enc_t32_bl(pc, self.base_va + self.labels[lbl]))

    def ldr_lit(self, rt: int, val: int):
        val &= 0xFFFFFFFF
        if val not in self.pool_map:
            lbl = f"__pool_{len(self.pool_vals)}"
            self.pool_map[val] = lbl
            self.pool_vals.append(val)
        lbl = self.pool_map[val]
        def emit_ldr_pc(pc: int, reg=rt, name=lbl):
            diff = (self.base_va + self.labels[name]) - ((pc + 4) & ~3)
            assert 0 <= diff < 4096, f"Pool out of range: {diff}"
            return struct.pack("<HH", 0xF8DF, (reg << 12) | diff)
        self._emit(4, emit_ldr_pc)

    def build(self) -> tuple[bytes, int]:
        code_end = self.offset
        if self.pool_vals:
            if self.offset & 2: self.nop()
            for idx, val in enumerate(self.pool_vals):
                self.label(f"__pool_{idx}")
                self.raw(struct.pack("<I", val))
        out = bytearray()
        for off, size, fn in self.items:
            chunk = fn(self.base_va + off)
            assert len(chunk) == size
            out.extend(chunk)
        return bytes(out), code_end


def dis_verify(data: bytes, addr: int, code_len: int = None) -> str:
    code = data[:len(data) if code_len is None else code_len]
    insns = list(md.disasm(code, addr))
    assert sum(i.size for i in insns) == len(code), f"Capstone decode failed at 0x{addr:08x}"
    return "; ".join(f"{i.mnemonic} {i.op_str}".strip() for i in insns)


# ============================================================================
# Custom 4bpp Anti-Aliased LVGL Font Builder (GDI Microsoft YaHei Bold)
# ============================================================================

def build_custom_4bpp_font(
    base_va: int,
    chars: list[str],
    px_height: int,
    line_height: int,
    base_line: int,
    weight: int = 700,
    glyph_override: dict[str, str] = None,
    cjk_adv_px: int = None,
) -> bytes:
    """
    Rasterize `chars` via Windows GDI Microsoft YaHei into an exact LVGL v8 4bpp
    lv_font_t struct with `fallback = 0x0806FFD0`.
    """
    chars = sorted(set(chars), key=ord)
    glyph_override = glyph_override or {}

    gdi32 = ctypes.windll.gdi32
    user32 = ctypes.windll.user32

    class FIXED(ctypes.Structure):
        _fields_ = [("fract", ctypes.c_ushort), ("value", ctypes.c_short)]
    class MAT2(ctypes.Structure):
        _fields_ = [("eM11", FIXED), ("eM12", FIXED), ("eM21", FIXED), ("eM22", FIXED)]
    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
    class GLYPHMETRICS(ctypes.Structure):
        _fields_ = [("gmBlackBoxX", ctypes.c_uint), ("gmBlackBoxY", ctypes.c_uint),
                    ("gmptGlyphOrigin", POINT), ("gmCellIncX", ctypes.c_short), ("gmCellIncY", ctypes.c_short)]

    hdc = user32.GetDC(0)
    memdc = gdi32.CreateCompatibleDC(hdc)
    hfont = gdi32.CreateFontW(-px_height, 0, 0, 0, weight, 0, 0, 0, 134, 0, 0, 4, 0, "Microsoft YaHei")
    oldf = gdi32.SelectObject(memdc, hfont)
    mat = MAT2(FIXED(0, 1), FIXED(0, 0), FIXED(0, 0), FIXED(0, 1))
    GGO_GRAY8_BITMAP = 6

    glyph_entries = []
    for ch in chars:
        render_ch = glyph_override.get(ch, ch)
        gm = GLYPHMETRICS()
        sz = gdi32.GetGlyphOutlineW(memdc, ord(render_ch), GGO_GRAY8_BITMAP, ctypes.byref(gm), 0, None, ctypes.byref(mat))
        assert sz > 0, f"GetGlyphOutlineW failed for {ch!r} (render {render_ch!r})"
        raw_buf = ctypes.create_string_buffer(sz)
        gdi32.GetGlyphOutlineW(memdc, ord(render_ch), GGO_GRAY8_BITMAP, ctypes.byref(gm), sz, raw_buf, ctypes.byref(mat))
        bw, bh = int(gm.gmBlackBoxX), int(gm.gmBlackBoxY)
        assert 1 <= bw <= 32 and 1 <= bh <= 32, f"Unexpected glyph box {bw}x{bh} for {ch!r}"
        stride = (bw + 3) & ~3
        pixels = []
        for y in range(bh):
            for x in range(bw):
                v = raw_buf.raw[y * stride + x]  # 0..64
                pixels.append(min(15, (v * 15 + 32) // 64))
        if len(pixels) & 1:
            pixels.append(0)
        packed = bytearray()
        for i in range(0, len(pixels), 2):
            packed.append((pixels[i] << 4) | pixels[i + 1])  # high nibble first
        if ord(ch) >= 0x4E00 and cjk_adv_px is not None:
            adv_px = max(cjk_adv_px, bw)
            ox = max(0, (adv_px - bw) // 2)
        else:
            adv_px = max(int(gm.gmCellIncX), bw + 1)
            ox = int(gm.gmptGlyphOrigin.x)
        oy = int(gm.gmptGlyphOrigin.y) - bh
        glyph_entries.append((adv_px * 16, bw, bh, ox, oy, bytes(packed)))

    gdi32.SelectObject(memdc, oldf)
    gdi32.DeleteObject(hfont)
    gdi32.DeleteDC(memdc)
    user32.ReleaseDC(0, hdc)

    n = len(chars)
    range_start = ord(chars[0])
    range_length = ord(chars[-1]) - range_start + 1
    assert range_length <= 0xFFFF

    off_dsc   = 0x1C
    off_cmaps = 0x34
    off_ulist = 0x48
    ulist_bytes = bytearray()
    for ch in chars:
        ulist_bytes.extend(struct.pack("<H", ord(ch) - range_start))
    while len(ulist_bytes) & 3:
        ulist_bytes.append(0)
    off_gdsc = off_ulist + len(ulist_bytes)
    off_bmp  = off_gdsc + 16 * (n + 1)

    va_dsc   = base_va + off_dsc
    va_cmaps = base_va + off_cmaps
    va_ulist = base_va + off_ulist
    va_gdsc  = base_va + off_gdsc
    va_bmp   = base_va + off_bmp

    lv_font = struct.pack(
        "<IIhhbbbbIII",
        FN_LV_FONT_GET_DSC_TXT | 1,
        FN_LV_FONT_GET_BMP_TXT | 1,
        line_height, base_line,
        0, -2, 1, 0,
        va_dsc,
        ADDR_FONT_MAIN_24,
        0,
    )
    fmt_dsc = struct.pack(
        "<IIIIHHI",
        va_bmp, va_gdsc, va_cmaps,
        0, 0,
        (4 << 9) | 1,
        0,
    )
    cmap = struct.pack(
        "<IHHIIHBB",
        range_start, range_length, 1,
        va_ulist, 0, n,
        3,  # LV_FONT_FMT_TXT_CMAP_SPARSE_TINY
        0,
    )
    gdsc_bytes = bytearray(struct.pack("<IIHHhh", 0, 0, 0, 0, 0, 0))
    bmp_bytes = bytearray()
    for adv_w, bw, bh, ox, oy, packed in glyph_entries:
        gdsc_bytes.extend(struct.pack("<IIHHhh", len(bmp_bytes), adv_w, bw, bh, ox, oy))
        bmp_bytes.extend(packed)

    blob = bytearray()
    blob.extend(lv_font)
    blob.extend(fmt_dsc)
    blob.extend(cmap)
    blob.extend(ulist_bytes)
    blob.extend(gdsc_bytes)
    blob.extend(bmp_bytes)
    while len(blob) & 3:
        blob.append(0xFF)
    return bytes(blob)


# ============================================================================
# Machine-Code Builders (Strict 8-Byte SP Alignment + Capstone Round-Trip)
# ============================================================================

def build_stub_eeprom_pack() -> tuple[bytes, int]:
    """
    Hooked at 0x0801FEFC and 0x0802A20E (`bl 0x08014664`).
    Entry: r0 = 80-byte EEPROM staging buffer (0x200011F8).
    Calls stock 0x08014664(buf), then packs:
      1) SRAM_RATIO_LOCK_OFF -> bit 7 of buf[1] (RAM_SYNC_MODE slot).
      2) For i = 0..4 into buf[0x29 + i] (RAM_GRP_EN[i] slot, stock uses bit 0 only!):
           - bits 2..5: SRAM_V17_GRP_ALIAS[i] (0..11, custom group alias)
           - bits 6..7: SRAM_GRP_MIN_IDX[i]   (0=1/512, 1=1/256, 2=1/128)
    """
    a = ThumbAsm(VA_STUB_EEPROM_PACK)
    a.push([4, 5, 6, 7, 8], lr=True)  # 24B (8B aligned)
    a.mov(4, 0)                       # r4 = buf
    a.bl(FN_EEPROM_PACK)

    # 1) Ratio Lock -> buf[1] bit 7
    a.ldr_lit(0, SRAM_RATIO_LOCK_OFF)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("pack_grps", "eq")
    a.ldrb_imm(1, 4, 1)
    a.orr_imm(1, 1, 0x80)
    a.strb_imm(1, 4, 1)

    # 2) Alias (bits 2..5) + Min-Power idx (bits 6..7) -> buf[0x29 + i] (i = 0..4)
    a.label("pack_grps")
    a.ldr_lit(5, SRAM_V17_GRP_ALIAS)
    a.ldr_lit(6, SRAM_GRP_MIN_IDX)
    a.adds_imm8(4, 0x29)              # r4 = &buf[0x29]
    a.movs(7, 0)                      # i = 0
    a.label("pg_loop")
    a.ldrb_reg(0, 4, 7)               # stock grp_en[i]
    a.and_imm(0, 0, 1)                # preserve bit 0 ONLY
    a.ldrb_reg(1, 5, 7)               # alias (0..11)
    a.and_imm(1, 1, 0x0F)
    a.lsls_imm(1, 1, 2)               # bits 2..5
    a.orr_reg(0, 1)
    a.ldrb_reg(2, 6, 7)               # min_idx (0..2)
    a.and_imm(2, 2, 0x03)
    a.lsls_imm(2, 2, 6)               # bits 6..7
    a.orr_reg(0, 2)
    a.strb_reg(0, 4, 7)
    a.adds_imm3(7, 7, 1)
    a.cmp_imm(7, 5)
    a.bcc("pg_loop", "lo")

    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_stub_eeprom_unpack() -> tuple[bytes, int]:
    """
    Hooked at 0x08023A18 (`bl 0x080407BC`).
    Calls stock 0x080407BC(), then restores:
      1) Ratio Lock from bit 7 of RAM_EEPROM_BUF[1], stripping bit 7 from RAM_SYNC_MODE.
      2) For i = 0..4 from RAM_EEPROM_BUF[0x29 + i]:
           - bits 2..5 -> SRAM_V17_GRP_ALIAS[i] (validated <= 11)
           - bits 6..7 -> SRAM_GRP_MIN_IDX[i]   (validated <= 2)
           - strips bits 1..7 from RAM_GRP_EN[i] (keeps stock 0/1)
           - clamps RAM_GRP_M_PWR[i] <= VA_LUT_MIN_PWR[min_idx] (if != 0xFF)
    """
    a = ThumbAsm(VA_STUB_EEPROM_UNPACK)
    a.push([4, 5, 6, 7, 8], lr=True)  # 24B (8B aligned)
    a.bl(FN_EEPROM_UNPACK)

    # 1) Ratio Lock
    a.ldr_lit(0, RAM_EEPROM_BUF + 1)
    a.ldrb_imm(1, 0, 0)
    a.lsrs_imm(1, 1, 7)
    a.ldr_lit(2, SRAM_RATIO_LOCK_OFF)
    a.strb_imm(1, 2, 0)
    a.ldr_lit(0, RAM_SYNC_MODE)
    a.ldrb_imm(1, 0, 0)
    a.bic_imm(1, 1, 0x80)
    a.strb_imm(1, 0, 0)

    # 2) Restore per-group Alias + Min-Power from RAM_EEPROM_BUF[0x29..0x2D]
    a.ldr_lit(4, RAM_EEPROM_BUF + 0x29)
    a.ldr_lit(5, SRAM_V17_GRP_ALIAS)
    a.ldr_lit(6, SRAM_GRP_MIN_IDX)
    a.ldr_lit(8, RAM_GRP_EN)
    a.movs(7, 0)                      # i = 0
    a.label("ug_loop")
    a.ldrb_reg(0, 4, 7)               # raw = buf[0x29 + i]
    # Clean RAM_GRP_EN[i] &= 1
    a.and_imm(1, 0, 1)
    a.strb_reg(1, 8, 7)
    # Extract alias = (raw >> 2) & 0xF; if > 11 -> 0
    a.lsrs_imm(1, 0, 2)
    a.and_imm(1, 1, 0x0F)
    a.cmp_imm(1, 11)
    a.bcc("ug_al_ok", "ls")
    a.movs(1, 0)
    a.label("ug_al_ok")
    a.strb_reg(1, 5, 7)
    # Extract min_idx = (raw >> 6) & 3; if > 2 -> 0
    a.lsrs_imm(2, 0, 6)
    a.cmp_imm(2, 2)
    a.bcc("ug_mp_ok", "ls")
    a.movs(2, 0)
    a.label("ug_mp_ok")
    a.strb_reg(2, 6, 7)
    # Defensive clamp RAM_GRP_M_PWR[i] <= VA_LUT_MIN_PWR[min_idx] (if != 0xFF)
    a.ldr_lit(1, VA_LUT_MIN_PWR)
    a.ldrb_reg(2, 1, 2)               # r2 = limit (0x5A / 0x50 / 0x46)
    a.ldr_lit(1, RAM_GRP_M_PWR)
    a.ldrb_reg(3, 1, 7)               # r3 = cur_pwr
    a.cmp_imm(3, 0xFF)
    a.bcc("ug_next", "eq")
    a.cmp_reg(3, 2)
    a.bcc("ug_next", "ls")
    a.strb_reg(2, 1, 7)

    a.label("ug_next")
    a.adds_imm3(7, 7, 1)
    a.cmp_imm(7, 5)
    a.bcc("ug_loop", "lo")

    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_helper_drawer_sync_val() -> tuple[bytes, int]:
    """
    void HELPER_DRAWER_SYNC_VAL(void)
      Formats signed SRAM_ALL_STEPS (-27..+27, 1/3-stop clicks) onto drawer_val_lbl:
        0  -> "0.0"
        +5 -> "+1.7"  (q = abs/3, r = abs%3 -> tenths = [0,3,7][r])
        -2 -> "-0.7"
    """
    a = ThumbAsm(VA_HELPER_DRAWER_SYNC_VAL)
    a.push([4, 5, 6], lr=True)     # 16B aligned
    a.ldr_lit(4, SRAM_V18_BASE)
    a.ldr_imm(5, 4, 0x14)          # drawer_val_lbl
    a.cmp_imm(5, 0)
    a.bcc("done", "eq")
    a.mov(0, 5)
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")

    a.ldrsb_imm(6, 4, 3)           # r6 = (int8_t)all_steps
    a.cmp_imm(6, 0)
    a.bcc("is_zero", "eq")
    a.bcc("is_neg", "lt")

    # Positive: r1 = "+%d.%d", r0 = abs(steps)
    a.mov(0, 6)
    a.ldr_lit(4, VA_STR_FMT_POS)
    a.b("fmt_signed")

    a.label("is_neg")
    a.rsbs_zero(0, 6)              # r0 = -steps
    a.ldr_lit(4, VA_STR_FMT_NEG)

    a.label("fmt_signed")
    a.movs(1, 3)
    a.udiv(2, 0, 1)                # r2 = q = abs / 3
    a.mls(3, 2, 1, 0)              # r3 = r = abs - q*3 (0, 1, 2)
    a.ldr_lit(1, VA_LUT_REM_TENTHS)
    a.ldrb_reg(3, 1, 3)            # r3 = [0, 3, 7][r]
    a.mov(1, 4)                    # fmt string
    a.mov(0, 5)                    # drawer_val_lbl
    a.bl(FN_LV_LBL_SET_FMT)
    a.b("done")

    a.label("is_zero")
    a.mov(0, 5)
    a.ldr_lit(1, VA_STR_ZERO)
    a.bl(FN_LV_LBL_SET_TEXT)

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_helper_drawer_start_shake() -> tuple[bytes, int]:
    """
    void HELPER_DRAWER_START_SHAKE(void)
      Immediately triggers phase 1 of the ALL bar bounce + red-border flash
      (x=6, border=#FF3B30) and arms SRAM_SHAKE_PHASE=1 + SRAM_ANIM_TICK=now.
    """
    a = ThumbAsm(VA_HELPER_DRAWER_START_SHAKE)
    a.push([4, 5], lr=True)        # 12B? Wait: 3 regs = 12B! Push 3+lr = 16B!
    a = ThumbAsm(VA_HELPER_DRAWER_START_SHAKE)
    a.push([4, 5, 6], lr=True)     # 16B aligned
    a.ldr_lit(4, SRAM_V18_BASE)
    a.ldr_imm(5, 4, 0x10)          # drawer_all_bar
    a.cmp_imm(5, 0)
    a.bcc("done", "eq")
    a.mov(0, 5)
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")

    a.movs(0, 1)
    a.strb_imm(0, 4, 6)            # shake_phase = 1
    a.ldr_lit(0, RAM_LV_TICK_MS)
    a.ldr_imm(0, 0, 0)
    a.str_imm(0, 4, 8)             # anim_tick = now

    # Immediate visual snap to phase 1: x=6, y=14, red border #FF3B30
    a.mov(0, 5); a.movs(1, 1); a.movs(2, 6); a.movs(3, 14)
    a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00FF3B30)
    a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5)
    a.bl(FN_LV_SET_BORDER_COLOR)

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_helper_drawer_step_all() -> tuple[bytes, int]:
    """
    void HELPER_DRAWER_STEP_ALL(uint32_t dir)
      dir == 0: ALL + (+0.3 stop, M pwr decreases toward 0x00, TTL FEC increases toward max_fec)
      dir == 1: ALL - (-0.3 stop, M pwr increases toward 0x5A, TTL FEC decreases toward min_fec)

      Pass 1 (pre-scan groups 0..4):
        - active_cnt: count of groups with mode in {0, 1}
        - would_clip: 1 if any active group cannot complete a full 1/3-stop step
        - can_move:   1 if any active group is not already pinned at the limit
      Decision:
        - If active_cnt == 0 -> shake & return
        - If ratio_lock_off == 0 (LOCK ON) and would_clip != 0 -> shake & return
        - If ratio_lock_off != 0 (LOCK OFF) and can_move == 0 -> shake & return
      Pass 2 (apply to groups 0..4):
        - M (mode==1): subtract/add LUT[pwr % 10], clamped to [0, 0x5A]
        - TTL (mode==0): call stock FN_TTL_FEC_STEP(dir, fec)
      Pass 3:
        - Update SRAM_ALL_STEPS (+1 or -1, clamped to [-27, +27])
        - Refresh label (HELPER_DRAWER_SYNC_VAL) + TX UI (0x08059290 + 0x0802C684)
    """
    a = ThumbAsm(VA_HELPER_DRAWER_STEP_ALL)
    # Push 8 regs (32B, 8-byte SP aligned!)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)
    a.mov(4, 0)                    # r4 = dir (0=+, 1=-)

    # r5 = active_cnt, r6 = would_clip, r7 = can_move, r8 = i (0..4)
    a.movs(5, 0)
    a.movs(6, 0)
    a.movs(7, 0)
    a.mov_w_imm(8, 0)
    a.ldr_lit(9, RAM_GRP_MODE)     # r9 = 0x20000AFA

    # ---- PASS 1: Pre-scan all 5 groups ----
    a.label("p1_loop")
    a.ldrb_reg(0, 9, 8)            # mode = grp_mode[i]
    a.cmp_imm(0, 1)
    a.bcc("p1_m", "eq")
    a.cmp_imm(0, 0)
    a.bcc("p1_ttl", "eq")
    a.b("p1_next")

    a.label("p1_m")
    a.adds_imm3(5, 5, 1)           # active_cnt++
    a.ldr_lit(1, RAM_GRP_M_PWR)
    a.ldrb_reg(0, 1, 8)            # r0 = pwr (0..0x5A)
    # Compute rem = pwr % 10
    a.movs(2, 10)
    a.udiv(1, 0, 2)
    a.mls(3, 1, 2, 0)              # r3 = rem (0..9)
    a.cmp_imm(4, 0)
    a.bcc("p1_m_dn", "ne")

    # M UP (dir==0): delta = LUT_STEP_UP[rem]; clip if pwr < delta; can_move if pwr > 0
    a.ldr_lit(1, VA_LUT_STEP_UP)
    a.ldrb_reg(2, 1, 3)            # r2 = delta (3 or 4)
    a.cmp_reg(0, 2)
    a.bcc("p1_m_up_noclip", "hs")
    a.movs(6, 1)                   # would_clip = 1
    a.label("p1_m_up_noclip")
    a.cmp_imm(0, 0)
    a.bcc("p1_next", "eq")
    a.movs(7, 1)                   # can_move = 1
    a.b("p1_next")

    a.label("p1_m_dn")
    # M DOWN (dir==1): delta = LUT_STEP_DN[rem]; limit = HELPER_GET_GRP_MIN_PWR(i) (0x5A/0x50/0x46 or 0x28 HSS)!
    a.ldr_lit(1, VA_LUT_STEP_DN)
    a.ldrb_reg(2, 1, 3)            # r2 = delta (3 or 4)
    a.add_reg(3, 0, 2)             # r3 = pwr + delta
    a.mov(10, 0)                   # save pwr in r10
    a.mov(0, 8)                    # r0 = i
    a.bl(VA_HELPER_GET_GRP_MIN_PWR)  # r0 = limit (preserves r3, r4..r10!)
    a.cmp_reg(3, 0)                # if pwr + delta > limit -> would_clip = 1
    a.bcc("p1_m_dn_noclip", "ls")
    a.movs(6, 1)                   # would_clip = 1
    a.label("p1_m_dn_noclip")
    a.cmp_reg(10, 0)               # if pwr < limit -> can_move = 1
    a.bcc("p1_next", "hs")
    a.movs(7, 1)                   # can_move = 1
    a.b("p1_next")

    a.label("p1_ttl")
    a.adds_imm3(5, 5, 1)           # active_cnt++
    a.ldr_lit(1, RAM_GRP_TTL_FEC)
    a.ldrb_reg(0, 1, 8)            # r0 = fec
    a.cmp_imm(4, 0)
    a.bcc("p1_ttl_dn", "ne")
    a.ldr_lit(1, RAM_TTL_MAX_FEC)
    a.b("p1_ttl_chk")
    a.label("p1_ttl_dn")
    a.ldr_lit(1, RAM_TTL_MIN_FEC)
    a.label("p1_ttl_chk")
    a.ldrb_imm(2, 1, 0)            # limit fec
    a.cmp_reg(0, 2)
    a.bcc("p1_ttl_ok", "ne")
    a.movs(6, 1)                   # would_clip = 1
    a.b("p1_next")
    a.label("p1_ttl_ok")
    a.movs(7, 1)                   # can_move = 1

    a.label("p1_next")
    a.mov(0, 8)
    a.adds_imm3(0, 0, 1)
    a.mov(8, 0)
    a.cmp_imm(0, 5)
    a.bcc("p1_loop", "lo")

    # ---- DECISION ----
    a.cmp_imm(5, 0)
    a.bcc("do_shake", "eq")        # no active groups -> shake
    a.ldr_lit(0, SRAM_RATIO_LOCK_OFF)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("lock_off_chk", "ne")
    # Lock ON: block if would_clip != 0
    a.cmp_imm(6, 0)
    a.bcc("do_shake", "ne")
    a.b("pass2_start")

    a.label("lock_off_chk")
    # Lock OFF: block only if can_move == 0 (all active groups already at boundary)
    a.cmp_imm(7, 0)
    a.bcc("do_shake", "eq")

    # ---- PASS 2: Apply to all active groups ----
    a.label("pass2_start")
    a.mov_w_imm(8, 0)              # i = 0
    a.label("p2_loop")
    a.ldrb_reg(0, 9, 8)            # mode = grp_mode[i]
    a.cmp_imm(0, 1)
    a.bcc("p2_m", "eq")
    a.cmp_imm(0, 0)
    a.bcc("p2_ttl", "eq")
    a.b("p2_next")

    a.label("p2_m")
    a.ldr_lit(5, RAM_GRP_M_PWR)
    a.ldrb_reg(0, 5, 8)            # r0 = pwr
    a.movs(2, 10)
    a.udiv(1, 0, 2)
    a.mls(3, 1, 2, 0)              # r3 = rem
    a.cmp_imm(4, 0)
    a.bcc("p2_m_dn", "ne")

    # M UP: new_pwr = (pwr >= delta) ? (pwr - delta) : 0
    a.ldr_lit(1, VA_LUT_STEP_UP)
    a.ldrb_reg(2, 1, 3)
    a.cmp_reg(0, 2)
    a.bcc("p2_m_up_clamp", "lo")
    a.sub_reg(0, 0, 2)
    a.b("p2_m_store")
    a.label("p2_m_up_clamp")
    a.movs(0, 0)
    a.b("p2_m_store")

    a.label("p2_m_dn")
    # M DOWN: new_pwr = min(pwr + delta, HELPER_GET_GRP_MIN_PWR(i))
    a.ldr_lit(1, VA_LUT_STEP_DN)
    a.ldrb_reg(2, 1, 3)
    a.add_reg(3, 0, 2)             # r3 = pwr + delta
    a.mov(0, 8)                    # r0 = i
    a.bl(VA_HELPER_GET_GRP_MIN_PWR)  # r0 = limit (preserves r3!)
    a.cmp_reg(3, 0)
    a.bcc("p2_m_dn_ok", "ls")
    a.b("p2_m_store")              # r0 is already limit!
    a.label("p2_m_dn_ok")
    a.mov(0, 3)

    a.label("p2_m_store")
    a.strb_reg(0, 5, 8)
    a.b("p2_next")

    a.label("p2_ttl")
    a.ldr_lit(5, RAM_GRP_TTL_FEC)
    a.ldrb_reg(1, 5, 8)            # r1 = fec
    a.mov(0, 4)                    # r0 = dir
    a.bl(FN_TTL_FEC_STEP)          # returns stepped/clamped fec in r0
    a.strb_reg(0, 5, 8)

    a.label("p2_next")
    a.mov(0, 8)
    a.adds_imm3(0, 0, 1)
    a.mov(8, 0)
    a.cmp_imm(0, 5)
    a.bcc("p2_loop", "lo")

    # ---- PASS 3: Update all_steps & refresh UI ----
    a.ldr_lit(5, SRAM_ALL_STEPS)
    a.ldrsb_imm(0, 5, 0)           # signed int8
    a.cmp_imm(4, 0)
    a.bcc("dec_step", "ne")
    a.adds_imm3(0, 0, 1)
    a.cmp_imm(0, 27)
    a.bcc("store_step", "le")
    a.movs(0, 27)
    a.b("store_step")

    a.label("dec_step")
    a.subs_imm3(0, 0, 1)
    a.mvn_imm(1, 26)               # -27
    a.cmp_reg(0, 1)
    a.bcc("store_step", "ge")
    a.mov(0, 1)

    a.label("store_step")
    a.strb_imm(0, 5, 0)
    a.bl(VA_HELPER_DRAWER_SYNC_VAL)
    a.bl(FN_UI_REFRESH_SLIDERS)
    a.bl(FN_UI_DESELECT_BARS)
    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)

    a.label("do_shake")
    a.bl(VA_HELPER_DRAWER_START_SHAKE)
    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()


def build_helper_drawer_build() -> tuple[bytes, int]:
    """
    void HELPER_DRAWER_BUILD(void)
      Lazy-creates the 320x172 Global Console Drawer on *[RAM_UI_MGR + 0x78] (tx_scr):
        - drawer_bg (320x172 @ TOP_LEFT (0,0), #111111, GESTURE_BUBBLE|SCROLL_CHAIN|SCROLLABLE cleared!)
        - Top subtle drag-handle pill (36x4 @ TOP_MID (0,5), #666666)
        - Row 1 Left: drawer_all_bar (180x64 @ (12,14)) with `-` btn, `0.0` label, `+` btn (with LV_STATE_PRESSED highlight)
        - Row 1 Right: "光比锁" label (@ (198,34)) + official 53x29 Toggle-Switch (@ TOP_RIGHT (-8,31))
        - Row 2 Left: empty dark rounded placeholder button (142x64 @ (12,92))
        - Row 2 Right: "全体OFF" long-press button (148x64 @ (162,92), with instant LV_STATE_PRESSED #6B1D1A/#FD9F0A feedback)
    """
    a = ThumbAsm(VA_HELPER_DRAWER_BUILD)
    # Push 6 regs (24B) + sub_sp 16B = 40B (strict 8-byte SP alignment!)
    a.push([4, 5, 6, 7, 8], lr=True)
    a.sub_sp(16)

    a.ldr_lit(4, SRAM_V18_BASE)
    a.ldr_lit(0, RAM_UI_MGR)
    a.ldr_imm(0, 0, 0x78)          # tx_scr
    a.cmp_imm(0, 0)
    a.bcc_w("exit", "eq")

    # 1) Full-screen drawer_bg (320x172 @ TOP_LEFT (0, 0) so lv_obj_set_y sets exact Y in 0..172!)
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(5, 0)                    # r5 = drawer_bg
    a.str_imm(5, 4, 0x0C)          # SRAM_DRAWER_BG

    a.mov_w_imm(1, 320); a.movs(2, 172); a.mov(0, 5); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 1); a.mov(0, 5); a.bl(FN_LV_OBJ_ALIGN)  # TOP_LEFT (0, 0)
    a.ldr_lit(0, 0x00111111); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_PAD_ALL)
    # Clear SCROLLABLE (0x10) | SCROLL_CHAIN (0x100) | GESTURE_BUBBLE (0x8000) = 0x8110
    a.mov_w_imm(1, 0x8110); a.mov(0, 5); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 5); a.bl(FN_LV_GRP_REM_OBJ)

    # 1b) Subtle top drag-handle pill (36x4 @ TOP_MID (0, 5), #666666, non-clickable)
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.movs(1, 36); a.movs(2, 4); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 5); a.movs(2, 0); a.movs(1, 2); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)  # TOP_MID (0, 5)
    a.ldr_lit(0, 0x00666666); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 2); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0x12); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)  # clear CLICKABLE | SCROLLABLE
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)

    # 2) Row 1 Left: drawer_all_bar (180x64 @ TOP_LEFT (12, 14))
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(6, 0)                    # r6 = drawer_all_bar
    a.str_imm(6, 4, 0x10)          # SRAM_DRAWER_ALL_BAR

    a.movs(1, 180); a.movs(2, 64); a.mov(0, 6); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 14); a.movs(2, 12); a.movs(1, 1); a.mov(0, 6); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00222222); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BG_OPA)
    a.ldr_lit(0, 0x00444444); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BORDER_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BORDER_OPA)
    a.movs(1, 2); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 10); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 6); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 6); a.bl(FN_LV_GRP_REM_OBJ)

    # 2a) Minus button inside drawer_all_bar (48x60 @ LEFT_MID (7), (0, 0))
    #     Uses ONLY selector=0 (bg_color=#3A3A3A, default bg_opa=0; CB toggles bg_opa=0xFF on PRESSED)
    #     to avoid stock LVGL v8.2's multi-local-style leak on lv_obj_del!
    a.mov(0, 6); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.movs(1, 48); a.movs(2, 60); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 7); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x003A3A3A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 8); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_DRAWER_MINUS | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    a.bl(FN_LV_COLOR_WHITE); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_DRAWER_BIG); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_MINUS); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)

    # 2b) Plus button inside drawer_all_bar (48x60 @ RIGHT_MID (8), (0, 0))
    a.mov(0, 6); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.movs(1, 48); a.movs(2, 60); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 8); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x003A3A3A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 8); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_DRAWER_PLUS | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    a.bl(FN_LV_COLOR_WHITE); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_DRAWER_BIG); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_PLUS); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)

    # 2c) Cumulative delta label centered in drawer_all_bar ("0.0")
    a.bl(FN_LV_COLOR_WHITE); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_DRAWER_BIG); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_ZERO); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 6)
    a.bl(FN_UI_CREATE_LABEL)
    a.str_imm(0, 4, 0x14)          # SRAM_DRAWER_VAL_LBL

    # 3) Row 1 Right: "光比锁" label @ TOP_LEFT (198, 34) + official 53x29 Toggle-Switch @ TOP_RIGHT (-8, 31)
    a.bl(FN_LV_COLOR_WHITE); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_DRAWER_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_LOCK_CN); a.str_sp(0, 8)
    a.movs(3, 34); a.movs(2, 198); a.movs(1, 1); a.mov(0, 5)
    a.bl(FN_UI_CREATE_LABEL)

    a.movs(0, 53); a.str_sp(0, 0)
    a.movs(0, 29); a.str_sp(0, 4)
    a.movs(3, 31); a.mvn_imm(2, 7); a.movs(1, 3); a.mov(0, 5)  # TOP_RIGHT (-8, 31)
    a.bl(FN_UI_CREATE_SWITCH)
    a.mov(7, 0)
    a.str_imm(7, 4, 0x18)          # SRAM_DRAWER_LOCK_SW
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_DRAWER_LOCK_SW | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)

    # 4) Row 2 Left: Empty rounded button placeholder (142x64 @ TOP_LEFT (12, 92), no callback)
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.movs(1, 142); a.movs(2, 64); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 92); a.movs(2, 12); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x001E1E1E); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.ldr_lit(0, 0x00383838); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_OPA)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 12); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)

    # 5) Row 2 Right: "全体OFF" long-press button (148x64 @ TOP_LEFT (162, 92))
    #    Uses ONLY selector=0 styles (CB_DRAWER_ALL_OFF handles PRESSED/RELEASED/LONG_PRESSED colors!)
    #    so lv_obj_del frees 100% of local styles with 0B CCM leak!
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.str_imm(7, 4, 0x1C)          # SRAM_DRAWER_OFF_BTN
    a.movs(1, 148); a.movs(2, 64); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 92); a.movs(2, 162); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x002A2A2A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.ldr_lit(0, 0x00555555); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_OPA)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 12); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    # Clear SCROLLABLE|SCROLL_CHAIN|GESTURE_BUBBLE (0x8110) so thumb drift NEVER cancels long-press!
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_DRAWER_ALL_OFF | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    a.bl(FN_LV_COLOR_WHITE); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_DRAWER_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_ALL_OFF_CN); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)

    a.label("exit")
    a.add_sp(16)
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_helper_drawer_open() -> tuple[bytes, int]:
    """
    void HELPER_DRAWER_OPEN(uint32_t init_y)
      init_y in [0..172]: 0 = open immediately at top (drawer_open=1);
                          >0 = start live finger-following drag at y=init_y (drawer_open=2).
      Lazy-builds drawer if needed, resets cumulative delta to 0.0, syncs Ratio Lock switch,
      restores default bar/button styles, positions drawer_bg at y=init_y, clears HIDDEN.
    """
    a = ThumbAsm(VA_HELPER_DRAWER_OPEN)
    a.push([4, 5, 6, 7, 8], lr=True)  # 24B (strict 8-byte SP aligned!)
    # Clamp init_y to [0, 172]
    a.mov(7, 0)
    a.cmp_imm(7, 0)
    a.bcc("y_ge0", "ge")
    a.movs(7, 0)
    a.label("y_ge0")
    a.cmp_imm(7, 172)
    a.bcc("y_ok", "ls")
    a.movs(7, 172)
    a.label("y_ok")

    a.ldr_lit(4, SRAM_V18_BASE)
    a.movs(0, 0)
    a.strb_imm(0, 4, 1)            # drawer_del_req = 0
    a.strb_imm(0, 4, 3)            # all_steps = 0
    a.strb_imm(7, 4, 5)            # drawer_cur_y = init_y
    a.strb_imm(0, 4, 6)            # shake_phase = 0
    a.strb_imm(0, 4, 7)            # off_flash_phase = 0

    a.ldr_imm(5, 4, 0x0C)          # drawer_bg
    a.cmp_imm(5, 0)
    a.bcc("need_build", "eq")
    a.mov(0, 5)
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("have_bg", "ne")

    a.label("need_build")
    a.bl(VA_HELPER_DRAWER_BUILD)
    a.ldr_imm(5, 4, 0x0C)
    a.cmp_imm(5, 0)
    a.bcc("done", "eq")

    a.label("have_bg")
    # Sync cumulative delta label -> "0.0"
    a.bl(VA_HELPER_DRAWER_SYNC_VAL)

    # Sync Toggle-Switch state from ratio_lock_off (0 -> CHECKED, 1 -> UNCHECKED)
    a.ldr_imm(6, 4, 0x18)          # drawer_lock_sw
    a.cmp_imm(6, 0)
    a.bcc("sync_bar", "eq")
    a.ldrb_imm(0, 4, 2)            # ratio_lock_off
    a.cmp_imm(0, 0)
    a.bcc("sw_off", "ne")
    a.mov(0, 6); a.movs(1, 1); a.bl(FN_LV_OBJ_ADD_STATE)
    a.b("sync_bar")
    a.label("sw_off")
    a.mov(0, 6); a.movs(1, 1); a.bl(FN_LV_OBJ_CLR_STATE)

    a.label("sync_bar")
    # Ensure ALL bar is at resting (12, 14) with neutral #444444 border
    a.ldr_imm(6, 4, 0x10)          # drawer_all_bar
    a.cmp_imm(6, 0)
    a.bcc("show_bg", "eq")
    a.mov(0, 6); a.movs(1, 1); a.movs(2, 12); a.movs(3, 14); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00444444); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BORDER_COLOR)

    a.label("show_bg")
    # Set live vertical position Y = init_y (0..172) & show!
    a.mov(0, 5); a.mov(1, 7); a.bl(FN_LV_OBJ_SET_Y)
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_CLR_FLAG)  # clear HIDDEN
    a.cmp_imm(7, 0)
    a.bcc("st_drag", "ne")
    a.movs(0, 1)                   # drawer_open = 1 (resting open at y=0)
    a.b("st_store")
    a.label("st_drag")
    a.movs(0, 2)                   # drawer_open = 2 (active drag-open / gliding UP)
    a.label("st_store")
    a.strb_imm(0, 4, 0)

    a.label("done")
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_helper_drawer_hide() -> tuple[bytes, int]:
    """
    void HELPER_DRAWER_HIDE(void)
      Hides drawer_bg immediately and requests deferred lv_obj_del on next main loop tick.
    """
    a = ThumbAsm(VA_HELPER_DRAWER_HIDE)
    a.push([4], lr=True)           # 8B aligned
    a.ldr_lit(4, SRAM_V18_BASE)
    a.movs(0, 0)
    a.strb_imm(0, 4, 0)            # drawer_open = 0
    a.strb_imm(0, 4, 6)            # shake_phase = 0
    a.strb_imm(0, 4, 7)            # off_flash_phase = 0
    a.movs(0, 172)
    a.strb_imm(0, 4, 5)            # drawer_cur_y = 172
    a.movs(0, 1)
    a.strb_imm(0, 4, 1)            # drawer_del_req = 1

    a.ldr_imm(0, 4, 0x0C)          # drawer_bg
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")
    a.ldr_imm(0, 4, 0x0C)
    a.movs(1, 1)                   # LV_OBJ_FLAG_HIDDEN
    a.bl(FN_LV_OBJ_ADD_FLAG)

    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_stub_touch_press() -> tuple[bytes, int]:
    """
    Hooked at 0x08049730 (`bl 0x0803F498`, LVGL pointer indev_proc_press) ONLY!
    0x0804972A (indev_proc_release) stays 100% UNMODIFIED STOCK for boot safety!
    Entry: r0 = &indev->proc (indev + 4), [r0+4] = act_point.x (i16), [r0+6] = act_point.y (i16).

    Implements smooth 50-FPS finger-following vertical gestures (上划呼出 / 下滑退出):
      - SRAM_V18_EXT (0x2001FF54):
          +0x00 u16 last_press_t16
          +0x02 u8  touch_down_y      (0..171)
          +0x03 u8  edge_state:
              0x00 = idle (released)
              0x80 = normal passthrough
              0x81 = TX bottom-edge armed (down_y >= 138; swallows until up_dy >= 8 -> 0x84 or abort -> 0x80)
              0x82 = Drawer touch watch (passes through until dy_down >= 16 && dy_down >= |dx| -> reset indev + 0x85)
              0x83 = post-gesture swallow
              0x84 = ACTIVE DRAG-OPEN  (drawer_bg live at y = clamp(cur_y, 0, 172))
              0x85 = ACTIVE DRAG-CLOSE (drawer_bg live at y = clamp(cur_y - down_y, 0, 172))
          +0x04 u8  drawer_open       (0=closed, 1=open@y=0, 2=drag/anim UP, 3=drag/anim DOWN)
          +0x08 u8  touch_down_x_half (cur_x >> 1, 0..159)
          +0x09 u8  drawer_cur_y      (0..172)
          +0x10 ptr drawer_bg         (0x2001FF64)
    """
    a = ThumbAsm(VA_STUB_TOUCH_PRESS)
    a.push([4, 5, 6, 7, 8], lr=True)  # 24B (strict 8-byte SP aligned!)
    a.mov(4, 0)                       # r4 = proc (&indev->proc)
    a.ldr_lit(5, SRAM_V18_EXT)        # r5 = 0x2001FF54

    # Check elapsed16 = (uint16_t)(now16 - last_press_t16); if >= 80ms -> reset edge_state = 0
    a.ldr_lit(0, RAM_LV_TICK_MS)
    a.ldrh_imm(1, 0, 0)               # r1 = now16
    a.ldrh_imm(2, 5, 0)               # r2 = prev16
    a.strh_imm(1, 5, 0)               # last_press_t16 = now16
    a.sub_reg(1, 1, 2)
    a.uxth(1, 1)                      # elapsed16
    a.cmp_imm(1, 80)
    a.bcc("chk_state", "lo")
    a.movs(0, 0)
    a.strb_imm(0, 5, 3)               # edge_state = 0 (fresh press!)

    a.label("chk_state")
    a.ldrb_imm(0, 5, 3)               # edge_state
    a.cmp_imm(0, 0x80)
    a.bcc_w("pass_orig", "eq")
    a.cmp_imm(0, 0x83)
    a.bcc_w("swallow", "eq")
    a.cmp_imm(0, 0x84)
    a.bcc_w("mode_drag_open", "eq")
    a.cmp_imm(0, 0x85)
    a.bcc_w("mode_drag_close", "eq")
    a.cmp_imm(0, 0x81)
    a.bcc("mode_tx_bottom", "eq")
    a.cmp_imm(0, 0x82)
    a.bcc_w("mode_drawer_watch", "eq")

    # ---- edge_state == 0: FIRST frame of new press ----
    a.movs(0, 0x80)
    a.strb_imm(0, 5, 3)               # default: normal passthrough (0x80)

    a.ldrsh_imm(6, 4, 4)              # r6 = cur_x (signed)
    a.ldrsh_imm(7, 4, 6)              # r7 = cur_y (signed)
    # Clamp cur_x >= 0, cur_y in [0, 171] for storage
    a.cmp_imm(6, 0)
    a.bcc("x_ge0", "ge")
    a.movs(6, 0)
    a.label("x_ge0")
    a.cmp_imm(7, 0)
    a.bcc("y_ge0", "ge")
    a.movs(7, 0)
    a.label("y_ge0")

    # Check drawer_open (0=closed, 1=open@y=0, 2/3=mid-glide)
    a.ldrb_imm(0, 5, 4)               # SRAM_DRAWER_OPEN
    a.cmp_imm(0, 0)
    a.bcc("chk_tx_open", "eq")
    a.cmp_imm(0, 1)
    a.bcc("in_mid_anim", "ne")

    # Drawer OPEN (resting at y=0):
    # - Top 26px strip (cur_y < 26): immediately start finger-following drag-close (0x85) & SWALLOW
    #   so the official top-down dropdown on layer_top NEVER receives a touch or gets stuck mid-pull!
    # - Anywhere else (cur_y >= 26): watch for swipe-DOWN close (0x82) while passing through immediately
    #   so all buttons (-, +, 光比锁, 全体OFF) & long-press have 0 latency!
    a.lsrs_imm(0, 6, 1)               # cur_x >> 1 (0..159)
    a.strb_imm(0, 5, 8)               # touch_down_x_half (0x2001FF5C)
    a.strb_imm(7, 5, 2)               # touch_down_y (0x2001FF56)
    a.cmp_imm(7, 26)
    a.bcc("drawer_top_grab", "lt")
    a.movs(0, 0x82)
    a.strb_imm(0, 5, 3)               # edge_state = 0x82 (watch)
    a.b_w("pass_orig")

    a.label("drawer_top_grab")
    a.movs(0, 0x85); a.strb_imm(0, 5, 3)  # edge_state = 0x85 (ACTIVE DRAG-CLOSE!)
    a.movs(0, 3);    a.strb_imm(0, 5, 4)  # drawer_open = 3 (dragging/closing)
    a.b_w("swallow")

    a.label("in_mid_anim")
    # Touch arrived during 60ms snap glide -> swallow cleanly until finger lifts
    a.movs(0, 0x83)
    a.strb_imm(0, 5, 3)
    a.b_w("swallow")

    # Drawer CLOSED: check bottom 34px edge strip (cur_y >= 138; top 138px & dropdown 100% untouched!)
    a.label("chk_tx_open")
    a.cmp_imm(7, 138)
    a.bcc_w("pass_orig", "lt")

    # Guards: TX mode, not Multi, unlocked, dropdown closed, no other popup open
    a.ldr_lit(0, RAM_SYS_MODE); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 3); a.bcc_w("pass_orig", "ne")
    a.ldr_lit(0, RAM_SYNC_MODE); a.ldrb_imm(0, 0, 0)
    a.and_imm(0, 0, 3); a.cmp_imm(0, 2); a.bcc_w("pass_orig", "eq")
    a.ldr_lit(0, RAM_TOUCH_LOCK); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc_w("pass_orig", "ne")
    a.ldr_lit(0, RAM_TX_SWIPE_BLOCK); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 1); a.bcc_w("pass_orig", "eq")
    a.ldr_lit(0, SRAM_V15_POPUP_OPEN); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc_w("pass_orig", "ne")
    a.ldr_lit(0, SRAM_V16_ZOOM_OPEN); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc_w("pass_orig", "ne")
    a.ldr_lit(0, SRAM_V17_ALIAS_OPEN); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc_w("pass_orig", "ne")
    a.ldr_lit(0, SRAM_MINP_OPEN); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc_w("pass_orig", "ne")

    # Active screen MUST be tx_scr (*[RAM_UI_MGR + 0x78], non-NULL)
    a.ldr_lit(0, RAM_UI_MGR); a.ldr_imm(8, 0, 0x78)
    a.cmp_imm(8, 0); a.bcc_w("pass_orig", "eq")
    a.movs(0, 0); a.bl(FN_LV_DISP_GET_SCR_ACT)
    a.cmp_reg(0, 8); a.bcc_w("pass_orig", "ne")

    # Capture TX bottom-edge touch BEFORE bottom BAR slider sees it!
    a.lsrs_imm(0, 6, 1)
    a.strb_imm(0, 5, 8)               # touch_down_x_half
    a.strb_imm(7, 5, 2)               # touch_down_y
    a.movs(0, 0x81)
    a.strb_imm(0, 5, 3)               # edge_state = 0x81 (TX bottom armed)
    a.b_w("swallow")

    # ---- edge_state == 0x81: TX bottom-edge armed (swipe UP >= 8px starts live drag-open!) ----
    a.label("mode_tx_bottom")
    a.ldrsh_imm(6, 4, 4)              # cur_x
    a.ldrsh_imm(7, 4, 6)              # cur_y
    a.cmp_imm(6, 0); a.bcc("tx_x_ge0", "ge"); a.movs(6, 0)
    a.label("tx_x_ge0")
    a.ldrb_imm(0, 5, 2)               # down_y
    a.sub_reg(0, 0, 7)                # r0 = up_dy = down_y - cur_y (positive = swiped UP!)
    a.lsrs_imm(1, 6, 1)               # cur_x >> 1
    a.ldrb_imm(2, 5, 8)               # down_x_half
    a.sub_reg(1, 1, 2)
    a.cmp_imm(1, 0)
    a.bcc("tx_dx_pos", "ge")
    a.rsbs_zero(1, 1)
    a.label("tx_dx_pos")
    a.lsls_imm(1, 1, 1)               # r1 = abs_dx (~2px resolution)
    # Commit to live finger-following drag-open if up_dy >= 8 && up_dy >= abs_dx!
    a.cmp_imm(0, 8)
    a.bcc("tx_chk_abort", "lt")
    a.cmp_reg(0, 1)
    a.bcc("tx_chk_abort", "lt")
    a.movs(0, 0x84)
    a.strb_imm(0, 5, 3)               # edge_state = 0x84 (ACTIVE DRAG-OPEN!)
    a.mov(0, 7)                       # init_y = cur_y (top edge of drawer glued to fingertip!)
    a.bl(VA_HELPER_DRAWER_OPEN)
    a.b_w("swallow")

    a.label("tx_chk_abort")
    # Release capture if horizontal drag (abs_dx >= 20) or downward move (up_dy <= -14)
    a.cmp_imm(1, 20)
    a.bcc_w("release_to_orig", "ge")
    a.mvn_imm(2, 13)                  # -14
    a.cmp_reg(0, 2)
    a.bcc_w("release_to_orig", "le")
    a.b_w("swallow")

    # ---- edge_state == 0x82: Drawer touch watch (swipe DOWN >= 16px anywhere starts live drag-close!) ----
    a.label("mode_drawer_watch")
    a.ldrsh_imm(6, 4, 4)              # cur_x
    a.ldrsh_imm(7, 4, 6)              # cur_y
    a.cmp_imm(6, 0); a.bcc("dr_x_ge0", "ge"); a.movs(6, 0)
    a.label("dr_x_ge0")
    a.ldrb_imm(2, 5, 2)               # down_y
    a.sub_reg(0, 7, 2)                # r0 = dy_down = cur_y - down_y (positive = swiped DOWN!)
    a.lsrs_imm(1, 6, 1)
    a.ldrb_imm(3, 5, 8)               # down_x_half
    a.sub_reg(1, 1, 3)
    a.cmp_imm(1, 0)
    a.bcc("dr_dx_pos", "ge")
    a.rsbs_zero(1, 1)
    a.label("dr_dx_pos")
    a.lsls_imm(1, 1, 1)               # r1 = abs_dx
    # Trigger live drag-close if dy_down >= 16 && dy_down >= abs_dx
    a.cmp_imm(0, 16)
    a.bcc("dr_chk_abort", "lt")
    a.cmp_reg(0, 1)
    a.bcc("dr_chk_abort", "lt")

    # Cancel any pressed button state & reset indev cleanly so ZERO ghost clicks/long-presses fire!
    a.mov(8, 0)                       # save dy_down in r8
    a.ldr_imm(6, 4, 0x24)             # proc->act_obj
    a.cmp_imm(6, 0)
    a.bcc("do_indev_rst", "eq")
    a.mov(0, 6); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("do_indev_rst", "eq")
    a.mov(0, 6); a.movs(1, 0x20); a.bl(FN_LV_OBJ_CLR_STATE)  # clear LV_STATE_PRESSED
    a.label("do_indev_rst")
    a.subs_imm3(0, 4, 4)              # r0 = indev (proc - 4)
    a.movs(1, 0)                      # r1 = NULL
    a.bl(FN_LV_INDEV_RESET)

    a.movs(0, 0x85); a.strb_imm(0, 5, 3)  # edge_state = 0x85 (ACTIVE DRAG-CLOSE!)
    a.movs(0, 3);    a.strb_imm(0, 5, 4)  # drawer_open = 3 (dragging/closing)
    a.mov(7, 8)                       # r7 = y = dy_down (already >= 16)
    a.b("apply_drag_y")

    a.label("dr_chk_abort")
    # If user moved horizontally (e.g. switch drag, abs_dx >= 18) or upward (dy_down <= -16) -> normal passthrough
    a.cmp_imm(1, 18)
    a.bcc("release_to_orig", "ge")
    a.mvn_imm(2, 15)                  # -16
    a.cmp_reg(0, 2)
    a.bcc("release_to_orig", "le")
    a.b("pass_orig")                  # still <16px: keep passing frames to LVGL buttons/long-press!

    # ---- edge_state == 0x84: ACTIVE DRAG-OPEN (drawer top Y = clamp(cur_y, 0, 172)) ----
    a.label("mode_drag_open")
    a.ldrsh_imm(7, 4, 6)              # cur_y
    a.b("apply_drag_y")

    # ---- edge_state == 0x85: ACTIVE DRAG-CLOSE (drawer top Y = clamp(cur_y - down_y, 0, 172)) ----
    a.label("mode_drag_close")
    a.ldrsh_imm(7, 4, 6)              # cur_y
    a.ldrb_imm(0, 5, 2)               # down_y
    a.sub_reg(7, 7, 0)                # cur_y - down_y

    a.label("apply_drag_y")
    a.cmp_imm(7, 0)
    a.bcc("drag_y_ge0", "ge")
    a.movs(7, 0)
    a.label("drag_y_ge0")
    a.cmp_imm(7, 172)
    a.bcc("drag_y_ok", "ls")
    a.movs(7, 172)
    a.label("drag_y_ok")
    a.strb_imm(7, 5, 9)               # SRAM_DRAWER_CUR_Y (0x2001FF5D)
    a.ldr_imm(6, 5, 0x10)             # SRAM_DRAWER_BG (0x2001FF64)
    a.cmp_imm(6, 0)
    a.bcc("swallow", "eq")
    a.mov(0, 6); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("swallow", "eq")
    a.mov(0, 6); a.mov(1, 7); a.bl(FN_LV_OBJ_SET_Y)
    a.b("swallow")

    a.label("release_to_orig")
    a.movs(0, 0x80)
    a.strb_imm(0, 5, 3)               # edge_state = 0x80 (normal)

    a.label("pass_orig")
    a.mov(0, 4)
    a.pop([4, 5, 6, 7, 8], lr=True)
    a.b_w(FN_INDEV_PROC_PRESS)

    a.label("swallow")
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_cb_drawer_minus() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_DRAWER_MINUS)
    a.push([4], lr=True)           # 8B aligned
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 4)                # LV_EVENT_SHORT_CLICKED == 4
    a.bcc("done", "ne")
    a.movs(0, 1)                   # dir = 1 (ALL -)
    a.bl(VA_HELPER_DRAWER_STEP_ALL)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_drawer_plus() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_DRAWER_PLUS)
    a.push([4], lr=True)           # 8B aligned
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 4)                # LV_EVENT_SHORT_CLICKED == 4
    a.bcc("done", "ne")
    a.movs(0, 0)                   # dir = 0 (ALL +)
    a.bl(VA_HELPER_DRAWER_STEP_ALL)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_drawer_lock_sw() -> tuple[bytes, int]:
    """
    Toggle-Switch VALUE_CHANGED (0x1C):
      CHECKED -> ratio_lock_off = 0 (ON), UNCHECKED -> ratio_lock_off = 1 (OFF).
      Sets [0x2000081C + 4] = 1 to trigger native wear-leveled EEPROM persistence!
    """
    a = ThumbAsm(VA_CB_DRAWER_LOCK_SW)
    a.push([4, 5, 6], lr=True)     # 16B aligned
    a.mov(4, 0)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 0x1C)             # LV_EVENT_VALUE_CHANGED
    a.bcc("done", "ne")

    a.ldr_lit(5, SRAM_V18_BASE)
    a.ldr_imm(0, 5, 0x18)          # drawer_lock_sw
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")
    a.movs(1, 1)                   # LV_STATE_CHECKED
    a.bl(FN_LV_OBJ_HAS_STATE)
    a.cmp_imm(0, 0)
    a.bcc("is_off", "eq")
    a.movs(0, 0)                   # checked -> ratio_lock_off = 0 (ON)
    a.b("save_flag")
    a.label("is_off")
    a.movs(0, 1)                   # unchecked -> ratio_lock_off = 1 (OFF)

    a.label("save_flag")
    a.strb_imm(0, 5, 2)            # SRAM_RATIO_LOCK_OFF
    a.ldr_lit(1, RAM_EEPROM_MGR)
    a.movs(2, 1)
    a.strb_imm(2, 1, 4)            # trigger native EEPROM auto-save!

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_cb_drawer_all_off() -> tuple[bytes, int]:
    """
    Event callback for "全体OFF" button (uses ONLY selector=0 styles -> 0B CCM leak on lv_obj_del!):
      - LV_EVENT_PRESSED (1): instant tactile arming highlight (#6B1D1A bg + 2px #FD9F0A border).
      - LV_EVENT_PRESS_LOST (3) / LV_EVENT_RELEASED (8): if off_flash_phase == 0, restore #2A2A2A / #555555 (1px).
      - LV_EVENT_LONG_PRESSED (5, 600ms, anti-accidental):
          1) Loops i = 0..4: sets grp_mode[i] = 2 (OFF), grp_en[i] = 0.
          2) Clears bits 0..4 of 0x200009FA (`RAM_GRP_EN_MASK &= ~0x1F`) & triggers EEPROM auto-save.
          3) Resets SRAM_ALL_STEPS = 0 & refreshes delta label ("0.0").
          4) Refreshes TX UI (`0x08024FD0` + `0x08059290` + `0x0802C684`).
          5) Flashes "全体OFF" button bright orange (#FD9F0A bg + #FFFFFF 2px border) for 300ms!
    """
    a = ThumbAsm(VA_CB_DRAWER_ALL_OFF)
    a.push([4, 5, 6], lr=True)     # 16B aligned
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 1)                # LV_EVENT_PRESSED == 1
    a.bcc("on_pressed", "eq")
    a.cmp_imm(0, 3)                # LV_EVENT_PRESS_LOST == 3
    a.bcc("on_release", "eq")
    a.cmp_imm(0, 8)                # LV_EVENT_RELEASED == 8
    a.bcc("on_release", "eq")
    a.cmp_imm(0, 5)                # LV_EVENT_LONG_PRESSED == 5 (anti-accidental!)
    a.bcc_w("done", "ne")

    # ---- LV_EVENT_LONG_PRESSED (5): Execute ALL OFF! ----
    a.ldr_lit(4, RAM_GRP_MODE)
    a.ldr_lit(5, RAM_GRP_EN)
    a.movs(6, 0)                   # i = 0
    a.movs(1, 2)                   # OFF = 2
    a.movs(2, 0)
    a.label("off_loop")
    a.strb_reg(1, 4, 6)            # grp_mode[i] = 2
    a.strb_reg(2, 5, 6)            # grp_en[i] = 0
    a.adds_imm3(6, 6, 1)
    a.cmp_imm(6, 5)
    a.bcc("off_loop", "lo")

    # Clear bits 0..4 of RAM_GRP_EN_MASK (0x200009FA) & trigger EEPROM auto-save
    a.ldr_lit(0, RAM_GRP_EN_MASK)
    a.ldrb_imm(1, 0, 0)
    a.bic_imm(1, 1, 0x1F)
    a.strb_imm(1, 0, 0)
    a.ldr_lit(0, RAM_EEPROM_MGR)
    a.movs(1, 1)
    a.strb_imm(1, 0, 4)

    # Reset all_steps = 0 & update label
    a.ldr_lit(4, SRAM_V18_BASE)
    a.movs(0, 0)
    a.strb_imm(0, 4, 3)            # all_steps = 0
    a.bl(VA_HELPER_DRAWER_SYNC_VAL)

    # Refresh TX UI (modes + sliders + deselect)
    a.bl(FN_UI_REFRESH_MODES)
    a.bl(FN_UI_REFRESH_SLIDERS)
    a.bl(FN_UI_DESELECT_BARS)

    # Flash "全体OFF" button bright orange (#FD9F0A) + white 2px border (selector=0 only!)
    a.ldr_imm(5, 4, 0x1C)          # drawer_off_btn
    a.cmp_imm(5, 0)
    a.bcc_w("done", "eq")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "eq")
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_COLOR)
    a.bl(FN_LV_COLOR_WHITE)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_COLOR)
    a.movs(1, 2); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_W)
    a.movs(0, 1); a.strb_imm(0, 4, 7)          # off_flash_phase = 1
    a.ldr_lit(0, RAM_LV_TICK_MS); a.ldr_imm(0, 0, 0)
    a.str_imm(0, 4, 8)                         # anim_tick = now
    a.b("done")

    # ---- LV_EVENT_PRESSED (1): instant crimson-amber hold feedback (#6B1D1A + 2px #FD9F0A) ----
    a.label("on_pressed")
    a.ldr_lit(4, SRAM_V18_BASE)
    a.ldrb_imm(0, 4, 7)            # if already flashing orange, keep flash!
    a.cmp_imm(0, 0); a.bcc("done", "ne")
    a.ldr_imm(5, 4, 0x1C)
    a.cmp_imm(5, 0); a.bcc("done", "eq")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("done", "eq")
    a.ldr_lit(0, 0x006B1D1A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_COLOR)
    a.movs(1, 2); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_W)
    a.b("done")

    # ---- LV_EVENT_PRESS_LOST (3) / LV_EVENT_RELEASED (8): restore resting style if not flashing ----
    a.label("on_release")
    a.ldr_lit(4, SRAM_V18_BASE)
    a.ldrb_imm(0, 4, 7)            # off_flash_phase
    a.cmp_imm(0, 0); a.bcc("done", "ne")
    a.ldr_imm(5, 4, 0x1C)
    a.cmp_imm(5, 0); a.bcc("done", "eq")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("done", "eq")
    a.ldr_lit(0, 0x002A2A2A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00555555); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_COLOR)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_W)

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_stub_key_rel_v18() -> tuple[bytes, int]:
    """
    Hooked at v1.5 STUB_KEY_RELEASE 0x0809D478 (`bl 0x080209F8`).
    When SRAM_DRAWER_OPEN != 0 or SRAM_V17_ALIAS_OPEN != 0 or SRAM_MINP_OPEN != 0,
    sets pending_popup_close = 1 instead of invoking stock FN_MENU_SHORT (0x080209F8).
    """
    a = ThumbAsm(VA_STUB_KEY_REL_V18)
    a.ldr_lit(0, SRAM_DRAWER_OPEN)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("req_close", "ne")
    a.ldr_lit(0, SRAM_V17_ALIAS_OPEN)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("req_close", "ne")
    a.ldr_lit(0, SRAM_MINP_OPEN)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("req_close", "ne")
    a.b_w(FN_MENU_SHORT)

    a.label("req_close")
    a.movs(0, 1)
    a.ldr_lit(1, SRAM_V15_PENDING_CLOSE)
    a.strb_imm(0, 1, 0)
    a.h(0x4770)                    # bx lr
    return a.build()


def build_stub_menu_close_v18() -> tuple[bytes, int]:
    """
    Hooked at v1.5 STUB_MAIN_POLL 0x0809D4C2 (`bl 0x0809ECD0`).
    Closes drawer first -> minp picker -> alias picker -> chains to v1.6 STUB_MENU_CLOSE_V16.
    """
    a = ThumbAsm(VA_STUB_MENU_CLOSE_V18)
    a.push([4], lr=True)           # 8B aligned
    a.ldr_lit(0, SRAM_DRAWER_OPEN)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("chk_minp", "eq")
    a.bl(VA_HELPER_DRAWER_HIDE)
    a.pop([4], pc=True)

    a.label("chk_minp")
    a.ldr_lit(0, SRAM_MINP_OPEN)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("chk_alias", "eq")
    a.bl(VA_HELPER_MINP_HIDE)
    a.pop([4], pc=True)

    a.label("chk_alias")
    a.ldr_lit(0, SRAM_V17_ALIAS_OPEN)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("to_v16", "eq")
    a.bl(VA_V17_HELPER_ALIAS_HIDE)
    a.pop([4], pc=True)

    a.label("to_v16")
    a.pop([4], lr=True)
    a.b_w(VA_V16_STUB_MENU_CLOSE)
    return a.build()


def build_stub_poll_v18_tail() -> tuple[bytes, int]:
    """
    Chained from v1.7 STUB_POLL_V17_TAIL (0x080A13A8 & 0x080A13DE):
      0) Fast-path exit (T4 b.w FN_MAIN_POLL_ORIG, zero long T3 beq.w!) when
         del_req == 0 && shake == 0 && off_flash == 0 && edge_state == 0 && (drawer_open >> 1) == 0.
      1) Finger-release detection (`indev->proc.state == 0`): clears edge_state = 0; if user was
         in active drag-open (0x84) or drag-close (0x85), chooses snap target (drawer_open=2 UP->0
         vs drawer_open=3 DOWN->172) using 40px snap threshold!
      2) Smooth non-blocking 60fps slide glide animation (28px / 15ms) when drawer_open in {2,3}
         and edge_state == 0; calls HELPER_DRAWER_HIDE on reaching y >= 172.
      3) Deferred lv_obj_del(drawer_bg) when drawer_del_req != 0 and drawer_open == 0.
      4) Non-blocking ALL bar shake + red-border flash (phases 1..6, 45ms per step).
      5) Non-blocking "全体OFF" button orange confirmation restore after 300ms (both 0 & 0x20).
    """
    a = ThumbAsm(VA_STUB_POLL_V18_TAIL)
    a.ldr_lit(0, SRAM_V18_EXT)
    a.ldrb_imm(1, 0, 5)            # drawer_del_req (0x2001FF59)
    a.ldrb_imm(2, 0, 10)           # shake_phase    (0x2001FF5E)
    a.ldrb_imm(3, 0, 11)           # off_flash_phase(0x2001FF5F)
    a.add_reg(1, 1, 2)
    a.add_reg(1, 1, 3)
    a.ldrb_imm(2, 0, 3)            # edge_state     (0x2001FF57)
    a.add_reg(1, 1, 2)
    a.ldrb_imm(3, 0, 4)            # drawer_open    (0x2001FF58)
    a.lsrs_imm(3, 3, 1)            # != 0 only when drawer_open >= 2 (gliding!)
    a.add_reg(1, 1, 3)
    a.ldr_lit(3, SRAM_MINP_DEL_REQ)
    a.ldrb_imm(3, 3, 0)            # minp_del_req   (0x2001FE6A)
    a.add_reg(1, 1, 3)
    a.cmp_imm(1, 0)
    a.bcc("do_work", "ne")
    a.b_w(FN_MAIN_POLL_ORIG)

    a.label("do_work")
    # 1) Finger-release detection: if edge_state != 0 and touchpad indev->proc.state == 0
    a.cmp_imm(2, 0)
    a.bcc("chk_heavy", "eq")
    a.ldr_lit(1, RAM_INDEV_TOUCHPAD_PTR)
    a.ldr_imm(1, 1, 0)
    a.cmp_imm(1, 0)
    a.bcc("chk_heavy", "eq")
    a.ldrb_imm(1, 1, 4)            # indev->proc.state (0=RELEASED, 1=PRESSED)
    a.cmp_imm(1, 0)
    a.bcc("chk_heavy", "ne")
    # Finger just lifted! Clear edge_state = 0 and handle drag-open (0x84) / drag-close (0x85) snap!
    a.strb_imm(1, 0, 3)            # edge_state = 0
    a.cmp_imm(2, 0x84)
    a.bcc("snap_open_dec", "eq")
    a.cmp_imm(2, 0x85)
    a.bcc("snap_close_dec", "eq")
    a.b("chk_heavy")

    a.label("snap_open_dec")
    # Drag-open release: if drawer_cur_y <= 132 (pulled up >= 40px) -> snap UP (2), else cancel DOWN (3)
    a.ldrb_imm(3, 0, 9)            # drawer_cur_y (0x2001FF5D)
    a.cmp_imm(3, 132)
    a.bcc("set_snap_down", "hi")
    a.b("set_snap_up")

    a.label("snap_close_dec")
    # Drag-close release: if drawer_cur_y >= 40 (pulled down >= 40px) -> snap DOWN (3), else snap back UP (2)
    a.ldrb_imm(3, 0, 9)            # drawer_cur_y
    a.cmp_imm(3, 40)
    a.bcc("set_snap_up", "lo")

    a.label("set_snap_down")
    a.movs(3, 3)                   # drawer_open = 3 (glide DOWN -> 172 & hide)
    a.b("store_snap")
    a.label("set_snap_up")
    a.movs(3, 2)                   # drawer_open = 2 (glide UP -> 0 & open)
    a.label("store_snap")
    a.strb_imm(3, 0, 4)            # SRAM_DRAWER_OPEN
    a.ldr_lit(1, RAM_LV_TICK_MS)
    a.ldr_imm(1, 1, 0)
    a.str_imm(1, 0, 12)            # SRAM_ANIM_TICK (0x2001FF60 = ext+0x0C)

    a.label("chk_heavy")
    a.ldrb_imm(1, 0, 5)            # drawer_del_req
    a.ldrb_imm(2, 0, 10)           # shake_phase
    a.ldrb_imm(3, 0, 11)           # off_flash_phase
    a.add_reg(1, 1, 2)
    a.add_reg(1, 1, 3)
    a.ldrb_imm(2, 0, 4)            # drawer_open
    a.lsrs_imm(2, 2, 1)            # gliding?
    a.add_reg(1, 1, 2)
    a.ldr_lit(2, SRAM_MINP_DEL_REQ)
    a.ldrb_imm(2, 2, 0)
    a.add_reg(1, 1, 2)
    a.cmp_imm(1, 0)
    a.bcc("push_work", "ne")
    a.b_w(FN_MAIN_POLL_ORIG)

    a.label("push_work")
    a.push([4, 5, 6], lr=True)     # 16B aligned
    a.adds_imm3(4, 0, 4)           # r4 = SRAM_V18_BASE (0x2001FF58)

    # ---- 2. Smooth 60fps slide glide animation (drawer_open in {2, 3} && edge_state == 0) ----
    a.ldrb_imm(5, 4, 0)            # drawer_open
    a.cmp_imm(5, 2)
    a.bcc("chk_del", "lo")
    a.ldr_lit(0, SRAM_EDGE_STATE)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("chk_del", "ne")         # still finger-dragging; do not auto-glide!

    a.ldr_lit(0, RAM_LV_TICK_MS); a.ldr_imm(6, 0, 0)  # r6 = now
    a.ldr_imm(1, 4, 8)             # anim_tick
    a.sub_reg(2, 6, 1)
    a.cmp_imm(2, 15)               # step every 15ms
    a.bcc("chk_del", "lo")
    a.str_imm(6, 4, 8)             # anim_tick = now

    a.ldrb_imm(6, 4, 5)            # r6 = drawer_cur_y (0..172)
    a.cmp_imm(5, 2)
    a.bcc("glide_down", "ne")

    # Gliding UP toward 0: y = max(0, y - 28)
    a.cmp_imm(6, 28)
    a.bcc("glide_up_done", "ls")
    a.subs_imm8(6, 28)
    a.strb_imm(6, 4, 5)
    a.ldr_imm(0, 4, 0x0C)          # drawer_bg
    a.cmp_imm(0, 0); a.bcc("chk_del", "eq")
    a.bl(FN_LV_OBJ_IS_VALID); a.cmp_imm(0, 0); a.bcc("chk_del", "eq")
    a.ldr_imm(0, 4, 0x0C); a.mov(1, 6); a.bl(FN_LV_OBJ_SET_Y)
    a.b("chk_del")

    a.label("glide_up_done")
    a.movs(0, 0); a.strb_imm(0, 4, 5)  # drawer_cur_y = 0
    a.movs(0, 1); a.strb_imm(0, 4, 0)  # drawer_open = 1 (resting open!)
    a.ldr_imm(0, 4, 0x0C)
    a.cmp_imm(0, 0); a.bcc("chk_del", "eq")
    a.bl(FN_LV_OBJ_IS_VALID); a.cmp_imm(0, 0); a.bcc("chk_del", "eq")
    a.ldr_imm(0, 4, 0x0C); a.movs(1, 0); a.bl(FN_LV_OBJ_SET_Y)
    a.b("chk_del")

    a.label("glide_down")
    # Gliding DOWN toward 172: y = min(172, y + 28)
    a.adds_imm8(6, 28)
    a.cmp_imm(6, 172)
    a.bcc("glide_dn_done", "hs")
    a.strb_imm(6, 4, 5)
    a.ldr_imm(0, 4, 0x0C)
    a.cmp_imm(0, 0); a.bcc("chk_del", "eq")
    a.bl(FN_LV_OBJ_IS_VALID); a.cmp_imm(0, 0); a.bcc("chk_del", "eq")
    a.ldr_imm(0, 4, 0x0C); a.mov(1, 6); a.bl(FN_LV_OBJ_SET_Y)
    a.b("chk_del")

    a.label("glide_dn_done")
    a.bl(VA_HELPER_DRAWER_HIDE)    # hides, sets drawer_open=0, drawer_del_req=1!

    # ---- 3. Deferred lv_obj_del(drawer_bg) ----
    a.label("chk_del")
    a.ldrb_imm(0, 4, 1)            # drawer_del_req
    a.cmp_imm(0, 0)
    a.bcc("chk_shake", "eq")
    a.movs(1, 0)
    a.strb_imm(1, 4, 1)            # clear drawer_del_req
    a.ldrb_imm(0, 4, 0)            # drawer_open
    a.cmp_imm(0, 0)
    a.bcc("chk_shake", "ne")

    a.ldr_imm(0, 4, 0x0C)          # drawer_bg
    a.cmp_imm(0, 0)
    a.bcc("clr_ptrs", "eq")
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("clr_ptrs", "eq")
    a.ldr_imm(0, 4, 0x0C)
    a.bl(FN_LV_OBJ_DEL)

    a.label("clr_ptrs")
    a.movs(0, 0)
    a.str_imm(0, 4, 0x0C)          # drawer_bg = NULL
    a.str_imm(0, 4, 0x10)          # drawer_all_bar = NULL
    a.str_imm(0, 4, 0x14)          # drawer_val_lbl = NULL
    a.str_imm(0, 4, 0x18)          # drawer_lock_sw = NULL
    a.str_imm(0, 4, 0x1C)          # drawer_off_btn = NULL

    # ---- 4. Non-blocking ALL bar shake + red-border flash ----
    a.label("chk_shake")
    a.ldrb_imm(5, 4, 6)            # shake_phase
    a.cmp_imm(5, 0)
    a.bcc("chk_off_flash", "eq")
    a.ldrb_imm(0, 4, 0)            # drawer_open
    a.cmp_imm(0, 1)
    a.bcc("stop_shake", "ne")

    a.ldr_lit(0, RAM_LV_TICK_MS); a.ldr_imm(6, 0, 0)  # r6 = now
    a.ldr_imm(1, 4, 8)             # anim_tick
    a.sub_reg(2, 6, 1)             # elapsed = now - anim_tick
    a.cmp_imm(2, 45)
    a.bcc("chk_off_flash", "lo")

    # Advance shake phase
    a.str_imm(6, 4, 8)             # anim_tick = now
    a.adds_imm3(5, 5, 1)           # next phase (2..6)
    a.ldr_imm(6, 4, 0x10)          # drawer_all_bar
    a.cmp_imm(6, 0)
    a.bcc("stop_shake", "eq")
    a.mov(0, 6); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("stop_shake", "eq")

    a.cmp_imm(5, 6)
    a.bcc("shake_end", "hs")

    # Phase 2..5: move x = VA_LUT_SHAKE_X[phase]
    a.strb_imm(5, 4, 6)
    a.ldr_lit(0, VA_LUT_SHAKE_X)
    a.ldrb_reg(2, 0, 5)            # x_ofs
    a.movs(3, 14); a.movs(1, 1); a.mov(0, 6)
    a.bl(FN_LV_OBJ_ALIGN)
    a.cmp_imm(5, 5)
    a.bcc("chk_off_flash", "ne")
    # Phase 5: fade border to orange #FD9F0A
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BORDER_COLOR)
    a.b("chk_off_flash")

    a.label("shake_end")
    a.movs(0, 0); a.strb_imm(0, 4, 6)
    a.movs(3, 14); a.movs(2, 12); a.movs(1, 1); a.mov(0, 6)
    a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00444444); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BORDER_COLOR)
    a.b("chk_off_flash")

    a.label("stop_shake")
    a.movs(0, 0); a.strb_imm(0, 4, 6)

    # ---- 5. Non-blocking "全体OFF" button orange confirmation restore after 300ms ----
    a.label("chk_off_flash")
    a.ldrb_imm(5, 4, 7)            # off_flash_phase
    a.cmp_imm(5, 0)
    a.bcc("chk_minp_del", "eq")
    a.ldrb_imm(0, 4, 0)            # drawer_open
    a.cmp_imm(0, 1)
    a.bcc("stop_off", "ne")

    a.ldr_lit(0, RAM_LV_TICK_MS); a.ldr_imm(6, 0, 0)
    a.ldr_imm(1, 4, 8)
    a.sub_reg(2, 6, 1)
    a.mov_w_imm(3, 300)
    a.cmp_reg(2, 3)
    a.bcc("chk_minp_del", "lo")

    a.movs(0, 0); a.strb_imm(0, 4, 7)
    a.ldr_imm(6, 4, 0x1C)          # drawer_off_btn
    a.cmp_imm(6, 0)
    a.bcc("chk_minp_del", "eq")
    a.mov(0, 6); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("chk_minp_del", "eq")
    # Restore resting selector=0 style (#2A2A2A bg, #555555 1px border)
    a.ldr_lit(0, 0x002A2A2A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00555555); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BORDER_COLOR)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 6); a.bl(FN_LV_SET_BORDER_W)
    a.b("chk_minp_del")

    a.label("stop_off")
    a.movs(0, 0); a.strb_imm(0, 4, 7)

    # ---- 6. Deferred lv_obj_del(minp_bg) ----
    a.label("chk_minp_del")
    a.ldr_lit(5, SRAM_MINP_BASE)
    a.ldrb_imm(0, 5, 6)            # SRAM_MINP_DEL_REQ
    a.cmp_imm(0, 0)
    a.bcc("exit", "eq")
    a.movs(1, 0)
    a.strb_imm(1, 5, 6)            # clear del_req
    a.ldrb_imm(0, 5, 5)            # SRAM_MINP_OPEN
    a.cmp_imm(0, 0)
    a.bcc("exit", "ne")
    a.ldr_imm(0, 5, 0x10)          # SRAM_MINP_BG
    a.cmp_imm(0, 0)
    a.bcc("clr_minp_ptrs", "eq")
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("clr_minp_ptrs", "eq")
    a.ldr_imm(0, 5, 0x10)
    a.bl(FN_LV_OBJ_DEL)
    a.label("clr_minp_ptrs")
    a.movs(0, 0)
    a.str_imm(0, 5, 0x10)          # minp_bg = NULL
    a.str_imm(0, 5, 0x14)          # minp_title_lbl = NULL
    a.ldr_lit(6, SRAM_MINP_OPT_BTNS)
    a.str_imm(0, 6, 0)
    a.str_imm(0, 6, 4)
    a.str_imm(0, 6, 8)

    a.label("exit")
    a.pop([4, 5, 6], lr=True)
    a.b_w(FN_MAIN_POLL_ORIG)
    return a.build()


# ============================================================================
# Per-Group Minimum Power (1/512, 1/256, 1/128) UI, Picker & 6-Path Clamps
# ============================================================================

def build_helper_get_grp_min_pwr() -> tuple[bytes, int]:
    """
    uint32_t HELPER_GET_GRP_MIN_PWR(uint32_t grp)
      Returns max allowed M-power byte for `grp` (0..4):
        - Local M group (grp==0) with HSS active (non-Canon, or Canon with on-cam M enabled): 0x28 (1/16)
        - Otherwise: [0x5A (1/512), 0x50 (1/256), 0x46 (1/128)][SRAM_GRP_MIN_IDX[grp]]
      Preserves r3..r11 (clobbers only r0, r1, r2)!
    """
    a = ThumbAsm(VA_HELPER_GET_GRP_MIN_PWR)
    a.cmp_imm(0, 5)
    a.bcc("in_range", "lo")
    a.movs(0, 0x5A)
    a.h(0x4770)                    # bx lr

    a.label("in_range")
    # Check local M HSS (grp == 0 && HSS_ACTIVE != 0 && (brand != 1 || CANON_LOCAL_M != 0))
    a.cmp_imm(0, 0)
    a.bcc("lookup", "ne")
    a.ldr_lit(1, RAM_HSS_ACTIVE); a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 0); a.bcc("lookup", "eq")
    a.ldr_lit(1, RAM_CAMERA_BRAND); a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 1); a.bcc("ret_hss", "ne")
    a.ldr_lit(1, RAM_CANON_LOCAL_M); a.ldrb_imm(1, 1, 0)
    a.cmp_imm(1, 0); a.bcc("lookup", "eq")
    a.label("ret_hss")
    a.movs(0, 0x28)
    a.h(0x4770)

    a.label("lookup")
    a.ldr_lit(1, SRAM_GRP_MIN_IDX)
    a.ldrb_reg(2, 1, 0)            # idx (0..2)
    a.cmp_imm(2, 2)
    a.bcc("idx_ok", "ls")
    a.movs(2, 0)
    a.label("idx_ok")
    a.ldr_lit(1, VA_LUT_MIN_PWR)
    a.ldrb_reg(0, 1, 2)            # 0x5A / 0x50 / 0x46
    a.h(0x4770)
    return a.build()


def build_stub_popup_build_minp() -> tuple[bytes, int]:
    """
    Hooked at v1.6 ZOOM_INIT_TAIL 0x0809E7F0 (`bl 0x0804860C`, lv_group_remove_obj(popup_zoom_btn)).
    Entry: r0 = r4 = popup_zoom_btn, r5 = popup_card (290x152).
    Calls original lv_group_remove_obj(r0), then creates Row 3 right button `popup_minp_btn`
    (124x38 @ TOP_LEFT (152, 102)) + centered label `popup_minp_lbl` (selector=0 only!).
    """
    a = ThumbAsm(VA_STUB_POPUP_BUILD_MINP)
    a.push([4, 5, 6, 7, 8], lr=True)  # 24B + sub_sp 16 = 40B (8B SP aligned!)
    a.sub_sp(16)
    a.bl(FN_LV_GRP_REM_OBJ)           # exact original call for popup_zoom_btn

    a.ldr_lit(6, SRAM_MINP_BASE)
    # Create popup_minp_btn inside popup_card (r5): 124x38 @ TOP_LEFT (152, 102)
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.str_imm(7, 6, 0x08)             # SRAM_POPUP_MINP_BTN
    a.movs(1, 124); a.movs(2, 38); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 102); a.movs(2, 152); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 8); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.ldr_lit(0, 0x002D2D2D); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.movs(1, 2); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_FLAG)  # CLICKABLE
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_MINP_BTN_CLICK | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)

    # Label centered inside popup_minp_btn ("最低1/512")
    a.bl(FN_LV_COLOR_WHITE); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_MINP_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_MINP_BTN_STRS); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)
    a.str_imm(0, 6, 0x0C)             # SRAM_POPUP_MINP_LBL

    a.add_sp(16)
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_helper_popup_sync_minp() -> tuple[bytes, int]:
    """
    Hooked at v1.6 HELPER_POPUP_SYNC_ALL 0x0809EB36 (`bl 0x0809EA80`).
    Calls original VA_V16_HELPER_SYNC_ZOOM, then shows `popup_minp_btn` (on ALL 5 groups,
    including non-Canon local M!) and updates `popup_minp_lbl` to "最低1/512" / "最低1/256" / "最低1/128".
    """
    a = ThumbAsm(VA_HELPER_POPUP_SYNC_MINP)
    a.push([4, 5, 6], lr=True)        # 16B aligned
    a.bl(VA_V16_HELPER_SYNC_ZOOM)

    a.ldr_lit(4, SRAM_MINP_BASE)
    a.ldr_imm(5, 4, 0x08)             # popup_minp_btn
    a.cmp_imm(5, 0); a.bcc("done", "eq")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("done", "eq")
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_CLR_FLAG)  # always visible (incl. local M!)

    a.ldr_imm(5, 4, 0x0C)             # popup_minp_lbl
    a.cmp_imm(5, 0); a.bcc("done", "eq")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("done", "eq")

    a.ldr_lit(0, SRAM_V15_POPUP_GRP); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 5); a.bcc("grp_ok", "lo")
    a.movs(0, 0)
    a.label("grp_ok")
    a.ldrb_reg(1, 4, 0)               # idx = SRAM_GRP_MIN_IDX[grp] (0..2)
    a.cmp_imm(1, 2); a.bcc("idx_ok", "ls")
    a.movs(1, 0)
    a.label("idx_ok")
    a.movs(2, 12); a.mul_w(1, 1, 2)   # idx * 12
    a.ldr_lit(2, VA_MINP_BTN_STRS)
    a.add_reg(1, 2, 1)                # str ptr
    a.mov(0, 5); a.bl(FN_LV_LBL_SET_TEXT)

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_helper_minp_sync_hl() -> tuple[bytes, int]:
    """Highlight the active option (0..2) in Godox orange #FD9F0A, others #2D2D2D (selector=0 only!)."""
    a = ThumbAsm(VA_HELPER_MINP_SYNC_HL)
    a.push([4, 5, 6, 7, 8], lr=True)  # 24B aligned
    a.ldr_lit(0, SRAM_V15_POPUP_GRP); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 5); a.bcc("g_ok", "lo"); a.movs(0, 0)
    a.label("g_ok")
    a.ldr_lit(1, SRAM_GRP_MIN_IDX); a.ldrb_reg(4, 1, 0)  # r4 = selected idx (0..2)
    a.ldr_lit(5, SRAM_MINP_OPT_BTNS)
    a.movs(6, 0)                      # i = 0
    a.label("loop")
    a.lsls_imm(0, 6, 2)
    a.ldr_reg(7, 5, 0)                # btn = opt_btns[i]
    a.cmp_imm(7, 0); a.bcc("next", "eq")
    a.mov(0, 7); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("next", "eq")
    a.cmp_reg(6, 4)
    a.bcc("sel", "eq")
    a.ldr_lit(0, 0x002D2D2D)
    a.b("setc")
    a.label("sel")
    a.ldr_lit(0, 0x00FD9F0A)
    a.label("setc")
    a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.label("next")
    a.adds_imm3(6, 6, 1)
    a.cmp_imm(6, 3)
    a.bcc("loop", "lo")
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_helper_minp_build() -> tuple[bytes, int]:
    """
    Lazy-builds the 3-option Min-Power Picker overlay on tx_scr (selector=0 only -> 0B CCM leak!):
      - minp_bg (320x172 dim #000000 opa 0xC0, click outside closes)
      - minp_card (290x126 centered #1E1E1E, radius 10, border #444444 1px)
      - Back button (44x32 @ TOP_LEFT (6,6), U+E692 native icon)
      - Title label ("%c 最低功率" @ TOP_MID (0,10))
      - 3 big option buttons (82x54 @ x=14, 104, 194, y=54): "1/512", "1/256", "1/128"
    """
    a = ThumbAsm(VA_HELPER_MINP_BUILD)
    a.push([4, 5, 6, 7, 8], lr=True)  # 24B + 16B = 40B (8B aligned!)
    a.sub_sp(16)

    a.ldr_lit(4, SRAM_MINP_BASE)
    a.ldr_lit(0, RAM_UI_MGR); a.ldr_imm(0, 0, 0x78)  # tx_scr
    a.cmp_imm(0, 0); a.bcc_w("exit", "eq")

    # 1) Backdrop minp_bg (320x172)
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(5, 0); a.str_imm(5, 4, 0x10)               # SRAM_MINP_BG
    a.mov_w_imm(1, 320); a.movs(2, 172); a.mov(0, 5); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 5); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(0, 0); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xC0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 5); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_MINP_BG | 1); a.mov(0, 5); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 5); a.bl(FN_LV_GRP_REM_OBJ)

    # 2) Card minp_card (290x126 centered)
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(5, 0)                                      # r5 = minp_card
    a.mov_w_imm(1, 290); a.movs(2, 126); a.mov(0, 5); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 5); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x001E1E1E); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BG_OPA)
    a.ldr_lit(0, 0x00444444); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_OPA)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 10); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 5); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 5); a.bl(FN_LV_GRP_REM_OBJ)

    # 3) Back button (44x32 @ TOP_LEFT (6, 6), native U+E692 back arrow)
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.movs(1, 44); a.movs(2, 32); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 6); a.movs(2, 6); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_MINP_BACK | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.bl(FN_LV_COLOR_WHITE); a.str_sp(0, 4)
    a.ldr_lit(0, ADDR_FONT_ICON_24); a.str_sp(0, 0)
    a.ldr_lit(0, VA_V15_STR_ICON_BACK); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7); a.bl(FN_UI_CREATE_LABEL)

    # 4) Title label @ TOP_MID (0, 10)
    a.bl(FN_LV_COLOR_WHITE); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_MINP_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_MINP_TITLE); a.str_sp(0, 8)
    a.movs(3, 10); a.movs(2, 0); a.movs(1, 2); a.mov(0, 5); a.bl(FN_UI_CREATE_LABEL)
    a.str_imm(0, 4, 0x14)                            # SRAM_MINP_TITLE_LBL

    # 5) 3 option buttons (82x54 @ x = 14 + i*90, y = 54)
    a.movs(6, 0)                                     # i = 0..2
    a.ldr_lit(8, SRAM_MINP_OPT_BTNS)
    a.label("opt_loop")
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.lsls_imm(0, 6, 2)
    a.str_reg(7, 8, 0)                               # opt_btns[i] = r7
    a.movs(1, 82); a.movs(2, 54); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(0, 90); a.mul_w(2, 6, 0); a.adds_imm8(2, 14)  # x = 14 + i*90 (14, 104, 194)
    a.movs(3, 54); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x002D2D2D); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 8); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_MINP_OPT | 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)

    # Option text label ("1/512", "1/256", "1/128")
    a.bl(FN_LV_COLOR_WHITE); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_MINP_20); a.str_sp(0, 0)
    a.lsls_imm(0, 6, 3)                              # i * 8
    a.ldr_lit(1, VA_MINP_OPT_STRS); a.add_reg(0, 1, 0)
    a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7); a.bl(FN_UI_CREATE_LABEL)

    a.adds_imm3(6, 6, 1)
    a.cmp_imm(6, 3)
    a.bcc("opt_loop", "lo")

    a.label("exit")
    a.add_sp(16)
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_helper_minp_open() -> tuple[bytes, int]:
    """Open lazy-loaded 3-option Min-Power overlay for current SRAM_V15_POPUP_GRP."""
    a = ThumbAsm(VA_HELPER_MINP_OPEN)
    a.push([4, 5, 6], lr=True)        # 16B aligned
    a.ldr_lit(4, SRAM_MINP_BASE)
    a.movs(0, 0); a.strb_imm(0, 4, 6)  # minp_del_req = 0

    a.ldr_imm(5, 4, 0x10)             # minp_bg
    a.cmp_imm(5, 0); a.bcc("build", "eq")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("ready", "ne")

    a.label("build")
    a.bl(VA_HELPER_MINP_BUILD)
    a.ldr_imm(5, 4, 0x10)
    a.cmp_imm(5, 0); a.bcc("done", "eq")

    a.label("ready")
    # Update title "%c 最低功率" with correct group letter ('A'..'E' Canon, 'M'/'A'..'D' non-Canon)
    a.ldr_lit(0, SRAM_V15_POPUP_GRP); a.ldrb_imm(6, 0, 0)
    a.ldr_lit(0, RAM_IS_CANON); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 1); a.bcc("is_canon", "eq")
    a.cmp_imm(6, 0); a.bcc("is_m", "eq")
    a.adds_imm3(2, 6, 0)              # grp 1..4 -> 'A'..'D' (0x40 + grp)
    a.adds_imm8(2, 0x40)
    a.b("fmt_title")
    a.label("is_m")
    a.movs(2, ord('M'))
    a.b("fmt_title")
    a.label("is_canon")
    a.mov(2, 6); a.adds_imm8(2, ord('A'))
    a.label("fmt_title")
    a.ldr_imm(0, 4, 0x14)             # minp_title_lbl
    a.ldr_lit(1, VA_STR_MINP_TITLE)
    a.bl(FN_LV_LBL_SET_FMT)

    a.bl(VA_HELPER_MINP_SYNC_HL)
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_CLR_FLAG)  # show
    a.movs(0, 1); a.strb_imm(0, 4, 5)                    # SRAM_MINP_OPEN = 1

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_helper_minp_hide() -> tuple[bytes, int]:
    """Hide minp_bg immediately and request deferred lv_obj_del on next main loop tick."""
    a = ThumbAsm(VA_HELPER_MINP_HIDE)
    a.push([4], lr=True)
    a.ldr_lit(4, SRAM_MINP_BASE)
    a.movs(0, 0); a.strb_imm(0, 4, 5)  # SRAM_MINP_OPEN = 0
    a.movs(0, 1); a.strb_imm(0, 4, 6)  # SRAM_MINP_DEL_REQ = 1
    a.ldr_imm(0, 4, 0x10)
    a.cmp_imm(0, 0); a.bcc("done", "eq")
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("done", "eq")
    a.ldr_imm(0, 4, 0x10); a.movs(1, 1); a.bl(FN_LV_OBJ_ADD_FLAG)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_minp_btn_click() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_MINP_BTN_CLICK)
    a.push([4], lr=True)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 7)                   # LV_EVENT_CLICKED == 7
    a.bcc("done", "ne")
    a.bl(VA_HELPER_MINP_OPEN)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_minp_bg() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_MINP_BG)
    a.push([4, 5, 6], lr=True)        # 16B aligned
    a.mov(4, 0)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 7); a.bcc("done", "ne")
    a.mov(0, 4); a.bl(FN_LV_EVT_TARGET); a.mov(5, 0)
    a.mov(0, 4); a.bl(FN_LV_EVT_CURR_TGT)
    a.cmp_reg(0, 5); a.bcc("done", "ne")  # only if clicked backdrop itself
    a.bl(VA_HELPER_MINP_HIDE)
    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_cb_minp_back() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_MINP_BACK)
    a.push([4], lr=True)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 7); a.bcc("done", "ne")
    a.bl(VA_HELPER_MINP_HIDE)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_minp_opt() -> tuple[bytes, int]:
    """
    On clicking 1/512 (0), 1/256 (1), or 1/128 (2):
      1) SRAM_GRP_MIN_IDX[grp] = idx
      2) Immediately clamp RAM_GRP_M_PWR[grp] <= [0x5A, 0x50, 0x46][idx] (if != 0xFF)
      3) Trigger EEPROM auto-save ([RAM_EEPROM_MGR + 4] = 1)
      4) Update popup button label & refresh TX sliders dynamically
      5) Close overlay (deferred lv_obj_del)
    """
    a = ThumbAsm(VA_CB_MINP_OPT)
    a.push([4, 5, 6, 7, 8], lr=True)  # 24B aligned
    a.mov(4, 0)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 7); a.bcc("done", "ne")

    a.mov(0, 4); a.bl(FN_LV_EVT_CURR_TGT)
    a.mov(5, 0)                       # r5 = clicked button
    a.ldr_lit(6, SRAM_MINP_OPT_BTNS)
    a.movs(7, 0)                      # idx = 0..2
    a.label("find")
    a.lsls_imm(0, 7, 2); a.ldr_reg(1, 6, 0)
    a.cmp_reg(1, 5); a.bcc("found", "eq")
    a.adds_imm3(7, 7, 1)
    a.cmp_imm(7, 3); a.bcc("find", "lo")
    a.b("done")

    a.label("found")
    a.ldr_lit(0, SRAM_V15_POPUP_GRP); a.ldrb_imm(6, 0, 0)  # r6 = grp (0..4)
    a.cmp_imm(6, 5); a.bcc("done", "hs")
    a.ldr_lit(4, SRAM_GRP_MIN_IDX)
    a.strb_reg(7, 4, 6)               # SRAM_GRP_MIN_IDX[grp] = idx

    # Immediately clamp current M power of this group if below new floor!
    a.mov(0, 6); a.bl(VA_HELPER_GET_GRP_MIN_PWR)  # r0 = limit (incl. HSS priority!)
    a.ldr_lit(1, RAM_GRP_M_PWR)
    a.ldrb_reg(2, 1, 6)               # cur_pwr
    a.cmp_imm(2, 0xFF); a.bcc("save_ee", "eq")
    a.cmp_reg(2, 0); a.bcc("save_ee", "ls")
    a.strb_reg(0, 1, 6)               # clamp RAM_GRP_M_PWR[grp] = limit

    a.label("save_ee")
    a.ldr_lit(0, RAM_EEPROM_MGR); a.movs(1, 1); a.strb_imm(1, 0, 4)  # EEPROM auto-save!
    a.bl(VA_HELPER_POPUP_SYNC_MINP)
    a.bl(FN_UI_REFRESH_SLIDERS)
    a.bl(VA_HELPER_MINP_HIDE)

    a.label("done")
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_stub_popup_hide_v18() -> tuple[bytes, int]:
    """Hooked at v1.6 STUB_POPUP_HIDE_TAIL 0x0809ED02 (`bl FN_LV_OBJ_ADD_FLAG`). Also hides minp_bg!"""
    a = ThumbAsm(VA_STUB_POPUP_HIDE_V18)
    a.push([4], lr=True)
    a.bl(FN_LV_OBJ_ADD_FLAG)          # original call: hide popup_bg
    a.ldr_lit(0, SRAM_MINP_OPEN); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("done", "eq")
    a.bl(VA_HELPER_MINP_HIDE)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_stub_alias_save_hide() -> tuple[bytes, int]:
    """Hooked at v1.7 CB_ALIAS_OPT 0x080A132C (`bl VA_V17_HELPER_ALIAS_HIDE`). Persists alias to EEPROM!"""
    a = ThumbAsm(VA_STUB_ALIAS_SAVE_HIDE)
    a.ldr_lit(0, RAM_EEPROM_MGR); a.movs(1, 1); a.strb_imm(1, 0, 4)
    a.b_w(VA_V17_HELPER_ALIAS_HIDE)
    return a.build()


def build_stub_step_tx_btn() -> tuple[bytes, int]:
    """Hooked at TX '-' button 0x08024F7C & 0x08024F9E (`bl FN_POWER_STEP_ORIG`). Clamps to grp_min_pwr!"""
    a = ThumbAsm(VA_STUB_STEP_TX_BTN)
    a.push([4], lr=True)
    a.bl(FN_POWER_STEP_ORIG)          # r0 = new_pwr
    a.mov(4, 0)
    a.cmp_imm(4, 0xFF); a.bcc("ret", "eq")
    a.ldr_lit(0, RAM_TX_SEL_GRP); a.ldrb_imm(0, 0, 0)
    a.bl(VA_HELPER_GET_GRP_MIN_PWR)   # r0 = limit
    a.cmp_reg(4, 0); a.bcc("ret", "ls")
    a.mov(4, 0)
    a.label("ret")
    a.mov(0, 4)
    a.pop([4], pc=True)
    return a.build()


def build_stub_step_tx_dial() -> tuple[bytes, int]:
    """Hooked at dial stepper 0x08026E6C & 0x08026E8A (`bl FN_POWER_STEP_ORIG`, r6=&grp). Clamps in TX mode!"""
    a = ThumbAsm(VA_STUB_STEP_TX_DIAL)
    a.push([4], lr=True)
    a.bl(FN_POWER_STEP_ORIG)          # r0 = new_pwr (r6 preserved across callee-saved!)
    a.mov(4, 0)
    a.cmp_imm(4, 0xFF); a.bcc("ret", "eq")
    a.ldr_lit(0, RAM_SYS_MODE); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 3); a.bcc("ret", "ne")  # TX mode ONLY!
    a.ldrb_imm(0, 6, 0)               # grp = [r6]
    a.bl(VA_HELPER_GET_GRP_MIN_PWR)   # r0 = limit
    a.cmp_reg(4, 0); a.bcc("ret", "ls")
    a.mov(4, 0)
    a.label("ret")
    a.mov(0, 4)
    a.pop([4], pc=True)
    return a.build()


def build_stub_stock_all_min_chk() -> tuple[bytes, int]:
    """
    Hooked at stock ALL stop check 0x0802E23C..0x0802E243 (8B: `ldrb.w sb,[r6,r0]; cmp.w sb,#0x5a`).
    Entry: r0 = grp (0..4), r6 = RAM_GRP_M_PWR. Preserves r0, r2, r3, r4..r8!
    Sets sb = [r6, r0], returns r1 = 0 if sb >= grp_min_pwr(grp) (causes `cmp r1,#0; it eq; popeq` to stop!),
    else returns r1 = [saved original r1]? Wait: 0x0802E24A uses r1 later at 0x0802E256 (`subeq r0, r1, #1`)!
    So preserve r1 and return status in APSR flags directly! (Even cleaner: `cmp r2, #0` before `bx lr` ->
    after `bl` flags stay live for `it eq; popeq`!)
    """
    a = ThumbAsm(VA_STUB_STOCK_ALL_MIN_CHK)
    a.push([0, 1, 2], lr=True)        # 16B aligned; preserves r0, r1, r2!
    a.ldrb_reg(9, 6, 0)               # sb = [r6, r0] (exact original load)
    a.bl(VA_HELPER_GET_GRP_MIN_PWR)   # r0 = limit
    a.mov(1, 9)                       # r1 = cur_pwr
    a.cmp_reg(1, 0)                   # cur_pwr >= limit?
    a.bcc("not_at_lim", "lo")
    a.movs(0, 0)                      # at/past limit -> Z=1
    a.b("set_z")
    a.label("not_at_lim")
    a.movs(0, 1)                      # can move -> Z=0
    a.label("set_z")
    a.cmp_imm(0, 0)                   # sets Z=1 iff pinned (pop does NOT alter APSR!)
    a.pop([0, 1, 2], pc=True)
    return a.build()


def build_stub_step_stock_all() -> tuple[bytes, int]:
    """Hooked at stock ALL loop 0x0802E29A (`bl FN_POWER_STEP_ORIG`, r4=grp). Clamps to grp_min_pwr(r4)!"""
    a = ThumbAsm(VA_STUB_STEP_STOCK_ALL)
    a.push([5], lr=True)
    a.bl(FN_POWER_STEP_ORIG)
    a.mov(5, 0)
    a.cmp_imm(5, 0xFF); a.bcc("ret", "eq")
    a.mov(0, 4); a.bl(VA_HELPER_GET_GRP_MIN_PWR)
    a.cmp_reg(5, 0); a.bcc("ret", "ls")
    a.mov(5, 0)
    a.label("ret")
    a.mov(0, 5)
    a.pop([5], pc=True)
    return a.build()


def build_stub_tcm_clamp_minp() -> tuple[bytes, int]:
    """
    Hooked at v1.6 STUB_TCM_ON_MODE_SWITCH 0x0809F094..0x0809F099 (6B: `cmp r1,#0x5a; bls; movs r1,#0x5a`).
    Entry: r0 = grp (0..4), r1 = snapped TCM pwr. Preserves r0, r4 (saved APSR)! Clamps r1 <= grp_min_pwr(r0).
    """
    a = ThumbAsm(VA_STUB_TCM_CLAMP_MINP)
    a.push([0, 2, 3], lr=True)        # 16B aligned
    a.mov(3, 1)                       # r3 = pwr
    a.bl(VA_HELPER_GET_GRP_MIN_PWR)   # r0 = limit (preserves r3!)
    a.cmp_reg(3, 0)
    a.bcc("ok", "ls")
    a.mov(3, 0)
    a.label("ok")
    a.mov(1, 3)
    a.pop([0, 2, 3], pc=True)
    return a.build()


def build_stub_slider_refresh_m() -> tuple[bytes, int]:
    """
    Hooked at FN_UI_REFRESH_SLIDERS 0x0805974A (`b.w VA_STUB_SLIDER_REFRESH_M`), exits to `b.w 0x080597E2`.
    Entry live regs (from 0x08059290..0x0805974A):
      r4 = NEW_UI_TX_ADDR (0x2001FC40), r5 = RAM_STEP_MODE (0x20000115),
      r6 = grp (0..4), r7 = prev_slider_val[0..4], sb = RAM_GRP_M_PWR (0x20000B05).
    Dynamically sets per-group visual bar range [0..max_pwr+1], visual value (max_pwr - pwr + 1),
    and touch slider range [0..max_pwr] (0.1-stop) or [0..max_third] (1/3-stop)!
    (Note: local M HSS 0x28 is already handled BEFORE 0x0805974A at 0x08059798..0x080597E0!)
    """
    a = ThumbAsm(VA_STUB_SLIDER_REFRESH_M)
    # Compute bar widget base r8 = r4 + r6 * 28 (exact stock formula: (r6*7) << 2)
    a.movs(0, 28); a.mul_w(0, 6, 0); a.add_reg(0, 4, 0); a.mov(8, 0)

    # Load min_idx = SRAM_GRP_MIN_IDX[r6] (0..2) -> r10 = max_pwr (90/80/70), r11 = max_third (27/24/21)
    # Wait: preserve r11 (fp = 0)! Use stack for max_pwr / max_third (push [0, 1] -> 8B aligned)!
    a.sub_sp(8)
    a.ldr_lit(0, SRAM_GRP_MIN_IDX); a.ldrb_reg(1, 0, 6)
    a.cmp_imm(1, 2); a.bcc("mi_ok", "ls"); a.movs(1, 0)
    a.label("mi_ok")
    a.ldr_lit(0, VA_LUT_MIN_PWR);   a.ldrb_reg(2, 0, 1); a.str_sp(2, 0)  # [sp+0] = max_pwr
    a.ldr_lit(0, VA_LUT_MIN_THIRD); a.ldrb_reg(3, 0, 1); a.str_sp(3, 4)  # [sp+4] = max_third

    # 1) Visual bar [r8 + 0x68]: set_range(0, max_pwr + 1)
    a.adds_imm3(2, 2, 1)              # max_pwr + 1
    a.movs(1, 0)
    a.ldr_imm(0, 8, 0x68)
    a.bl(FN_LV_BAR_SET_RANGE)

    # 2) Visual bar [r8 + 0x68]: set_val(max_pwr - min(pwr, max_pwr) + 1, 0)
    a.ldrb_reg(0, 9, 6)               # pwr = RAM_GRP_M_PWR[r6]
    a.ldr_sp(2, 0)                    # max_pwr
    a.cmp_reg(0, 2); a.bcc("pwr_ok", "ls")
    a.mov(0, 2)
    a.label("pwr_ok")
    a.sub_reg(1, 2, 0)                # max_pwr - pwr
    a.adds_imm3(1, 1, 1)              # + 1
    a.movs(2, 0)
    a.ldr_imm(0, 8, 0x68)
    a.bl(FN_LV_BAR_SET_VAL)

    # 3) Touch slider [r8 + 0x64]: range = max_pwr (if [r5]==0) else max_third; clamp [r7, r6]
    a.ldrb_imm(0, 5, 0)               # RAM_STEP_MODE
    a.cmp_imm(0, 0)
    a.bcc("use_01", "eq")
    a.ldr_sp(2, 4)                    # max_third (27/24/21)
    a.b("set_sl_rng")
    a.label("use_01")
    a.ldr_sp(2, 0)                    # max_pwr (90/80/70)
    a.label("set_sl_rng")
    a.str_sp(2, 0)                    # save chosen max in [sp+0]
    a.movs(1, 0)
    a.ldr_imm(0, 8, 0x64)
    a.bl(FN_LV_BAR_SET_RANGE)
    a.ldr_sp(2, 0)                    # chosen max
    a.ldrb_reg(0, 7, 6)               # prev_slider_val[r6]
    a.cmp_reg(0, 2); a.bcc("sl_ok", "ls")
    a.strb_reg(2, 7, 6)               # clamp prev_slider_val[r6] <= max
    a.label("sl_ok")
    a.add_sp(8)
    a.b_w(0x080597E2)                 # rejoin stock loop: lv_bar_set_value(slider, [r7,r6], 0); r6++
    return a.build()


def build_stub_slider_cb_m() -> tuple[bytes, int]:
    """
    Hooked at TX_slider_value_changed_M 0x08025882 (`b.w VA_STUB_SLIDER_CB_M`), exits to `b.w 0x08025B2A`.
    Entry live regs (from 0x08025858..0x08025882):
      r0 = slider_val (0..max_pwr or 0..max_third), r1 = grp (0..4),
      r2 = RAM_STEP_MODE (0x20000115), r3 = RAM_GRP_M_PWR (0x20000B05),
      r5 = prev_slider_val[0..4], r6..r11 must be preserved (exit 0x08025B2A expects r0 = bar_val)!
    Preserves Godox's exact relative-drag + edge-nudge feel while dynamically respecting
    each group's min-power limit (1/512 -> 90/27, 1/256 -> 80/24, 1/128 -> 70/21)!
    """
    a = ThumbAsm(VA_STUB_SLIDER_CB_M)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)  # 32B (8B SP aligned; note we read r5 BEFORE clobbering, and pop restores ALL!)
    a.mov(4, 0)                       # r4 = new_sl_val
    a.mov(6, 1)                       # r6 = grp (0..4)
    a.mov(7, 2)                       # r7 = RAM_STEP_MODE
    a.mov(8, 3)                       # r8 = RAM_GRP_M_PWR
    # r5 = prev_slider_val[0..4] (kept intact!)

    # Load min_idx = SRAM_GRP_MIN_IDX[grp] -> r9 = max_pwr (90/80/70), r10 = max_third (27/24/21)
    a.ldr_lit(0, SRAM_GRP_MIN_IDX); a.ldrb_reg(1, 0, 6)
    a.cmp_imm(1, 2); a.bcc("idx_ok", "ls"); a.movs(1, 0)
    a.label("idx_ok")
    a.ldr_lit(0, VA_LUT_MIN_PWR);   a.ldrb_reg(9, 0, 1)
    a.ldr_lit(0, VA_LUT_MIN_THIRD); a.ldrb_reg(10, 0, 1)

    # Load cur_pwr = RAM_GRP_M_PWR[grp]; if 0xFF -> init to min(0x46, max_pwr) = 0x46
    a.ldrb_reg(0, 8, 6)               # r0 = cur_pwr
    a.cmp_imm(0, 0xFF)
    a.bcc("pwr_valid", "ne")
    a.movs(0, 0x46)
    a.strb_reg(0, 8, 6)
    a.label("pwr_valid")
    # Clamp cur_pwr <= max_pwr defensively
    a.cmp_reg(0, 9); a.bcc("pwr_clamped", "ls")
    a.mov(0, 9)
    a.label("pwr_clamped")

    # Branch on RAM_STEP_MODE: 0 = 0.1-stop, != 0 = 1/3-stop
    a.ldrb_imm(1, 7, 0)
    a.cmp_imm(1, 0)
    a.bcc("mode_03", "ne")

    # ---- 0.1-stop relative drag (range 0..max_pwr) ----
    a.mov(1, 9); a.sub_reg(2, 1, 0)   # r2 = cur_pos = max_pwr - cur_pwr (0..max_pwr)
    a.ldrb_reg(3, 5, 6)               # r3 = old_sl
    # Left-edge nudge: new_sl==0 && old_sl==0 -> new_pos = max(0, cur_pos - 1)
    a.cmp_imm(4, 0); a.bcc("m01_chk_hi", "ne")
    a.cmp_imm(3, 0); a.bcc("m01_rel", "ne")
    a.cmp_imm(2, 0); a.bcc("m01_apply", "eq")
    a.subs_imm3(2, 2, 1)
    a.b("m01_apply")

    a.label("m01_chk_hi")
    # Right-edge nudge: new_sl==max_pwr && old_sl==max_pwr -> new_pos = min(max_pwr, cur_pos + 1)
    a.cmp_reg(4, 9); a.bcc("m01_rel", "ne")
    a.cmp_reg(3, 9); a.bcc("m01_rel", "ne")
    a.adds_imm3(2, 2, 1)
    a.b("m01_clamp")

    a.label("m01_rel")
    a.sub_reg(0, 4, 3)                # signed delta = new_sl - old_sl
    a.add_reg(2, 2, 0)                # new_pos = cur_pos + delta

    a.label("m01_clamp")
    a.cmp_imm(2, 0); a.bcc("m01_ge0", "ge")
    a.movs(2, 0)
    a.label("m01_ge0")
    a.cmp_reg(2, 9); a.bcc("m01_apply", "ls")
    a.mov(2, 9)

    a.label("m01_apply")
    a.mov(1, 9); a.sub_reg(0, 1, 2)   # new_pwr = max_pwr - new_pos
    a.strb_reg(0, 8, 6)               # RAM_GRP_M_PWR[grp] = new_pwr
    a.adds_imm3(0, 2, 1)              # bar_val = new_pos + 1 (1..max_pwr+1)
    a.b("done")

    # ---- 1/3-stop relative drag (range 0..max_third) ----
    a.label("mode_03")
    # Convert cur_pwr (r0) -> cur_inv_third = (cur_pwr/10)*3 + DEC_TO_THIRD[cur_pwr%10]
    a.movs(1, 10)
    a.udiv(2, 0, 1)                   # q = cur_pwr / 10
    a.mls(3, 2, 1, 0)                 # rem = cur_pwr % 10
    a.movs(1, 3); a.mul_w(2, 2, 1)    # q * 3
    a.ldr_lit(1, VA_LUT_DEC_TO_THIRD); a.ldrb_reg(3, 1, 3)
    a.add_reg(2, 2, 3)                # cur_inv_third
    a.mov(1, 10); a.sub_reg(2, 1, 2)  # r2 = cur_step = max_third - cur_inv_third
    a.cmp_imm(2, 0); a.bcc("m03_cge0", "ge"); a.movs(2, 0)
    a.label("m03_cge0")
    a.cmp_reg(2, 10); a.bcc("m03_cok", "ls"); a.mov(2, 10)
    a.label("m03_cok")

    a.ldrb_reg(3, 5, 6)               # r3 = old_sl
    # Left-edge nudge
    a.cmp_imm(4, 0); a.bcc("m03_chk_hi", "ne")
    a.cmp_imm(3, 0); a.bcc("m03_rel", "ne")
    a.cmp_imm(2, 0); a.bcc("m03_apply", "eq")
    a.subs_imm3(2, 2, 1)
    a.b("m03_apply")

    a.label("m03_chk_hi")
    # Right-edge nudge
    a.cmp_reg(4, 10); a.bcc("m03_rel", "ne")
    a.cmp_reg(3, 10); a.bcc("m03_rel", "ne")
    a.adds_imm3(2, 2, 1)
    a.b("m03_clamp")

    a.label("m03_rel")
    a.sub_reg(0, 4, 3)                # delta = new_sl - old_sl
    a.add_reg(2, 2, 0)                # new_step

    a.label("m03_clamp")
    a.cmp_imm(2, 0); a.bcc("m03_ge0", "ge")
    a.movs(2, 0)
    a.label("m03_ge0")
    a.cmp_reg(2, 10); a.bcc("m03_apply", "ls")
    a.mov(2, 10)

    a.label("m03_apply")
    # inv = max_third - new_step; new_pwr = (inv/3)*10 + [0,3,7][inv%3]
    a.mov(1, 10); a.sub_reg(0, 1, 2)  # r0 = inv (0..max_third)
    a.movs(1, 3)
    a.udiv(2, 0, 1)                   # q = inv / 3
    a.mls(3, 2, 1, 0)                 # rem = inv % 3
    a.movs(1, 10); a.mul_w(2, 2, 1)   # q * 10
    a.ldr_lit(1, VA_LUT_REM_TENTHS); a.ldrb_reg(3, 1, 3)
    a.add_reg(0, 2, 3)                # r0 = new_pwr (0..max_pwr)
    a.strb_reg(0, 8, 6)               # RAM_GRP_M_PWR[grp] = new_pwr
    a.mov(1, 9); a.sub_reg(0, 1, 0)   # max_pwr - new_pwr
    a.adds_imm3(0, 0, 1)              # bar_val = max_pwr - new_pwr + 1

    a.label("done")
    a.pop([4, 5, 6, 7, 8, 9, 10], lr=True)
    a.b_w(0x08025B2A)                 # rejoin stock slider epilogue!
    return a.build()


def build_stub_bar_init_sync_dots() -> tuple[bytes, int]:
    """
    Hooked at TX BAR init loop end 0x0802535A (`bl FN_UI_REFRESH_MODES`).
    Calls FN_UI_REFRESH_MODES first, then re-syncs v1.7 HELPER_SYNC_GRP_LABEL(i) for any group
    with a persisted Chinese alias (`SRAM_V17_GRP_ALIAS[i] != 0`) AFTER all 5 color_dot[0..4]
    objects have been created and aligned, so color_dot sits at y=-3 instead of y=-12 on reboot!
    """
    a = ThumbAsm(VA_STUB_BAR_INIT_SYNC_DOTS)
    a.push([4, 5, 6], lr=True)        # 16B aligned
    a.bl(FN_UI_REFRESH_MODES)         # exact original call
    a.ldr_lit(5, SRAM_V17_GRP_ALIAS)
    a.movs(4, 0)                      # i = 0..4
    a.label("loop")
    a.ldrb_reg(0, 5, 4)               # alias_idx = SRAM_V17_GRP_ALIAS[i]
    a.cmp_imm(0, 0)
    a.bcc("next", "eq")
    a.mov(0, 4)
    a.bl(VA_V17_HELPER_SYNC_GRP_LABEL)
    a.label("next")
    a.adds_imm3(4, 4, 1)
    a.cmp_imm(4, 5)
    a.bcc("loop", "lo")
    a.pop([4, 5, 6], pc=True)
    return a.build()


# ============================================================================
# Patch Engine
# ============================================================================

class Patcher:
    def __init__(self, buf: bytearray):
        self.buf = buf
        self.log = []
        self.claimed = []

    def _off(self, va: int) -> int:
        off = va - FLASH_BASE
        assert 0 <= off < BODY_SIZE, f"VA out of range: 0x{va:08x}"
        return off

    def _claim(self, va: int, length: int, desc: str):
        end = va + length
        for s, e, pdesc in self.claimed:
            if not (end <= s or va >= e):
                raise RuntimeError(f"OVERLAP 0x{va:08X}..0x{end:08X} ({desc}) vs 0x{s:08X}..0x{e:08X} ({pdesc})")
        self.claimed.append((va, end, desc))

    def write_free_data(self, va: int, data: bytes, desc: str):
        off = self._off(va)
        self._claim(va, len(data), desc)
        assert all(b == 0xFF for b in self.buf[off:off+len(data)]), f"Target 0x{va:08X} ({len(data)}B) not 0xFF!"
        self.buf[off:off+len(data)] = data
        self.log.append(f"  [DATA] 0x{va:08X}..0x{va+len(data)-1:08X} ({len(data):4d} B): {desc}")

    def write_free_code(self, va: int, built: tuple[bytes, int], desc: str):
        data, code_len = built
        dis_verify(data, va, code_len)
        self.write_free_data(va, data, f"{desc} (code={code_len}B, total={len(data)}B)")

    def patch_exact(self, va: int, expect: bytes, repl: bytes, desc: str, check_asm: bool = True):
        assert len(expect) == len(repl)
        off = self._off(va)
        self._claim(va, len(repl), desc)
        cur = bytes(self.buf[off:off+len(expect)])
        assert cur == expect, f"Mismatch at 0x{va:08X}: got {cur.hex()}, expected {expect.hex()}"
        if check_asm:
            dis_verify(repl, va)
        self.buf[off:off+len(repl)] = repl
        self.log.append(f"  [HOOK] 0x{va:08X} ({len(repl):2d} B): {expect.hex()} -> {repl.hex()} | {desc}")


def main():
    orig_data = open(SRC_ORIG_BIN, "rb").read()
    assert hashlib.md5(orig_data[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5, "Original baseline corrupted!"

    v17_data = open(SRC_V17_BIN, "rb").read()
    assert len(v17_data) == TOTAL_SIZE
    assert hashlib.md5(v17_data[:BODY_SIZE]).hexdigest() == V17_BODY_MD5, "v1.7 Body MD5 mismatch!"
    assert hashlib.md5(v17_data).hexdigest() == V17_FULL_MD5, "v1.7 Full MD5 mismatch!"

    buf = bytearray(v17_data)
    p = Patcher(buf)

    # 1. Strings & LUTs
    p.write_free_data(VA_STR_LOCK_CN,    "光比锁\x00".encode("utf-8"), "Label '光比锁'")
    p.write_free_data(VA_STR_ALL_OFF_CN, "全体OFF\x00".encode("utf-8"), "Button '全体OFF'")
    p.write_free_data(VA_STR_MINUS,      b"-\x00", "Button '-'")
    p.write_free_data(VA_STR_PLUS,       b"+\x00", "Button '+'")
    p.write_free_data(VA_STR_ZERO,       b"0.0\x00", "Zero delta '0.0'")
    p.write_free_data(VA_STR_FMT_POS,    b"+%d.%d\x00", "Positive delta format")
    p.write_free_data(VA_STR_FMT_NEG,    b"-%d.%d\x00", "Negative delta format")
    p.write_free_data(VA_LUT_STEP_UP,    bytes([3, 3, 3, 3, 3, 3, 3, 4, 4, 4]), "M 1/3-stop UP delta LUT[0..9]")
    p.write_free_data(VA_LUT_STEP_DN,    bytes([3, 3, 3, 4, 4, 4, 3, 3, 3, 3]), "M 1/3-stop DN delta LUT[0..9]")
    p.write_free_data(VA_LUT_REM_TENTHS, bytes([0, 3, 7]), "1/3-stop tenths LUT [0,3,7]")
    p.write_free_data(VA_LUT_SHAKE_X,    bytes([12, 6, 18, 8, 16, 10, 12]), "Shake X positions")

    # 1b. Per-Group Min-Power LUTs & Fixed-Stride Strings
    p.write_free_data(VA_LUT_MIN_PWR,      bytes([0x5A, 0x50, 0x46]), "Min-Power M-byte LUT [1/512, 1/256, 1/128]")
    p.write_free_data(VA_LUT_MIN_THIRD,    bytes([0x1B, 0x18, 0x15]), "Min-Power 1/3-stop LUT [27, 24, 21]")
    p.write_free_data(VA_LUT_DEC_TO_THIRD, bytes([0, 0, 1, 1, 1, 2, 2, 2, 2, 3]), "Tenths -> 1/3-stop rounding LUT")
    p.write_free_data(VA_STR_MINP_TITLE,   "%c 最低功率\x00".encode("utf-8"), "Min-Power picker title fmt")
    minp_btn_strs = b"".join(s.encode("utf-8").ljust(12, b"\x00") for s in ["最低1/512", "最低1/256", "最低1/128"])
    assert len(minp_btn_strs) == 36
    p.write_free_data(VA_MINP_BTN_STRS,    minp_btn_strs, "Popup min-power button labels (3 x 12B)")
    minp_opt_strs = b"".join(s.encode("utf-8").ljust(8, b"\x00") for s in ["1/512", "1/256", "1/128"])
    assert len(minp_opt_strs) == 24
    p.write_free_data(VA_MINP_OPT_STRS,    minp_opt_strs, "Min-power picker option labels (3 x 8B)")

    # 2. Custom 4bpp anti-aliased fonts (Regular weight=400 matching official Godox UI & v1.6 '变焦')
    font20 = build_custom_4bpp_font(
        VA_FONT_DRAWER_20,
        list("光比锁全体OF"),
        px_height=19, line_height=24, base_line=5, weight=400, cjk_adv_px=19,
    )
    assert VA_FONT_DRAWER_20 + len(font20) <= VA_FONT_DRAWER_BIG, f"FONT_DRAWER_20 overflow: {len(font20)}B"
    p.write_free_data(VA_FONT_DRAWER_20, font20, "FONT_DRAWER_20 Regular (7 glyphs: F,O,全,体,光,比,锁)")

    font_big = build_custom_4bpp_font(
        VA_FONT_DRAWER_BIG,
        list("+-0123456789."),
        px_height=26, line_height=32, base_line=6, weight=700,
        glyph_override={"-": "\u2212"},  # wide math minus '−' mapped to ASCII '-'
    )
    assert VA_FONT_DRAWER_BIG + len(font_big) <= VA_STUB_EEPROM_PACK, f"FONT_DRAWER_BIG overflow: {len(font_big)}B"
    p.write_free_data(VA_FONT_DRAWER_BIG, font_big, "FONT_DRAWER_BIG (13 glyphs: +,-,.,0..9)")

    font_minp = build_custom_4bpp_font(
        VA_FONT_MINP_20,
        list("最低功率/12568"),
        px_height=19, line_height=24, base_line=5, weight=400, cjk_adv_px=19,
    )
    assert VA_FONT_MINP_20 + len(font_minp) <= VA_LUT_MIN_PWR, f"FONT_MINP_20 overflow: {len(font_minp)}B"
    p.write_free_data(VA_FONT_MINP_20, font_minp, "FONT_MINP_20 Regular (10 glyphs: /,1,2,5,6,8,低,功,最,率)")

    # 3. Code helpers, callbacks & stubs
    p.write_free_code(VA_STUB_EEPROM_PACK,          build_stub_eeprom_pack(),          "STUB_EEPROM_PACK")
    p.write_free_code(VA_STUB_EEPROM_UNPACK,        build_stub_eeprom_unpack(),        "STUB_EEPROM_UNPACK")
    p.write_free_code(VA_HELPER_DRAWER_SYNC_VAL,    build_helper_drawer_sync_val(),    "HELPER_DRAWER_SYNC_VAL")
    p.write_free_code(VA_HELPER_DRAWER_START_SHAKE, build_helper_drawer_start_shake(), "HELPER_DRAWER_START_SHAKE")
    p.write_free_code(VA_HELPER_DRAWER_STEP_ALL,    build_helper_drawer_step_all(),    "HELPER_DRAWER_STEP_ALL")
    p.write_free_code(VA_HELPER_DRAWER_BUILD,       build_helper_drawer_build(),       "HELPER_DRAWER_BUILD")
    p.write_free_code(VA_HELPER_DRAWER_OPEN,        build_helper_drawer_open(),        "HELPER_DRAWER_OPEN")
    p.write_free_code(VA_HELPER_DRAWER_HIDE,        build_helper_drawer_hide(),        "HELPER_DRAWER_HIDE")
    p.write_free_code(VA_STUB_TOUCH_PRESS,          build_stub_touch_press(),          "STUB_TOUCH_PRESS")
    p.write_free_code(VA_CB_DRAWER_MINUS,           build_cb_drawer_minus(),           "CB_DRAWER_MINUS")
    p.write_free_code(VA_CB_DRAWER_PLUS,            build_cb_drawer_plus(),            "CB_DRAWER_PLUS")
    p.write_free_code(VA_CB_DRAWER_LOCK_SW,         build_cb_drawer_lock_sw(),         "CB_DRAWER_LOCK_SW")
    p.write_free_code(VA_CB_DRAWER_ALL_OFF,         build_cb_drawer_all_off(),         "CB_DRAWER_ALL_OFF")
    p.write_free_code(VA_STUB_KEY_REL_V18,          build_stub_key_rel_v18(),          "STUB_KEY_REL_V18")
    p.write_free_code(VA_STUB_MENU_CLOSE_V18,       build_stub_menu_close_v18(),       "STUB_MENU_CLOSE_V18")
    p.write_free_code(VA_STUB_POLL_V18_TAIL,        build_stub_poll_v18_tail(),        "STUB_POLL_V18_TAIL")

    # 3b. Per-Group Min-Power Helpers, Callbacks & 6-Path Clamp Stubs
    p.write_free_code(VA_HELPER_GET_GRP_MIN_PWR,    build_helper_get_grp_min_pwr(),    "HELPER_GET_GRP_MIN_PWR")
    p.write_free_code(VA_STUB_POPUP_BUILD_MINP,     build_stub_popup_build_minp(),     "STUB_POPUP_BUILD_MINP")
    p.write_free_code(VA_HELPER_POPUP_SYNC_MINP,    build_helper_popup_sync_minp(),    "HELPER_POPUP_SYNC_MINP")
    p.write_free_code(VA_HELPER_MINP_SYNC_HL,       build_helper_minp_sync_hl(),       "HELPER_MINP_SYNC_HL")
    p.write_free_code(VA_HELPER_MINP_BUILD,         build_helper_minp_build(),         "HELPER_MINP_BUILD")
    p.write_free_code(VA_HELPER_MINP_OPEN,          build_helper_minp_open(),          "HELPER_MINP_OPEN")
    p.write_free_code(VA_HELPER_MINP_HIDE,          build_helper_minp_hide(),          "HELPER_MINP_HIDE")
    p.write_free_code(VA_CB_MINP_BTN_CLICK,         build_cb_minp_btn_click(),         "CB_MINP_BTN_CLICK")
    p.write_free_code(VA_CB_MINP_BG,                build_cb_minp_bg(),                "CB_MINP_BG")
    p.write_free_code(VA_CB_MINP_BACK,              build_cb_minp_back(),              "CB_MINP_BACK")
    p.write_free_code(VA_CB_MINP_OPT,               build_cb_minp_opt(),               "CB_MINP_OPT")
    p.write_free_code(VA_STUB_POPUP_HIDE_V18,       build_stub_popup_hide_v18(),       "STUB_POPUP_HIDE_V18")
    p.write_free_code(VA_STUB_ALIAS_SAVE_HIDE,      build_stub_alias_save_hide(),      "STUB_ALIAS_SAVE_HIDE")
    p.write_free_code(VA_STUB_STEP_TX_BTN,          build_stub_step_tx_btn(),          "STUB_STEP_TX_BTN")
    p.write_free_code(VA_STUB_STEP_TX_DIAL,         build_stub_step_tx_dial(),         "STUB_STEP_TX_DIAL")
    p.write_free_code(VA_STUB_STOCK_ALL_MIN_CHK,    build_stub_stock_all_min_chk(),    "STUB_STOCK_ALL_MIN_CHK")
    p.write_free_code(VA_STUB_STEP_STOCK_ALL,       build_stub_step_stock_all(),       "STUB_STEP_STOCK_ALL")
    p.write_free_code(VA_STUB_TCM_CLAMP_MINP,       build_stub_tcm_clamp_minp(),       "STUB_TCM_CLAMP_MINP")
    p.write_free_code(VA_STUB_SLIDER_REFRESH_M,     build_stub_slider_refresh_m(),     "STUB_SLIDER_REFRESH_M")
    p.write_free_code(VA_STUB_SLIDER_CB_M,          build_stub_slider_cb_m(),          "STUB_SLIDER_CB_M")
    p.write_free_code(VA_STUB_BAR_INIT_SYNC_DOTS,   build_stub_bar_init_sync_dots(),   "STUB_BAR_INIT_SYNC_DOTS")

    # 4. Hooks
    # 4.1 Extend boot-clear SRAM end from 0x2001FF58 to 0x2001FF78 (IDENTICAL ceiling to rev1!)
    p.patch_exact(
        0x0809D11C,
        struct.pack("<I", 0x2001FF58),
        struct.pack("<I", SRAM_CLEAR_END_V18),
        "Extend boot-clear SRAM end to 0x2001FF78 (same ceiling as rev1)",
        check_asm=False,
    )

    # 4.2 Hook LVGL pointer press (0x08049730) ONLY (0x0804972A stays 100% stock!)
    p.patch_exact(
        0x08049730,
        enc_t32_bl(0x08049730, FN_INDEV_PROC_PRESS),
        enc_t32_bl(0x08049730, VA_STUB_TOUCH_PRESS),
        "Hook pointer indev_proc_press -> STUB_TOUCH_PRESS (edge-swipe capture before slider)",
    )

    # 4.3 Hook EEPROM pack (2 call sites) & unpack (1 call site) for Ratio Lock persistence
    p.patch_exact(
        0x0801FEFC,
        enc_t32_bl(0x0801FEFC, FN_EEPROM_PACK),
        enc_t32_bl(0x0801FEFC, VA_STUB_EEPROM_PACK),
        "Hook EEPROM auto-save pack -> STUB_EEPROM_PACK",
    )
    p.patch_exact(
        0x0802A20E,
        enc_t32_bl(0x0802A20E, FN_EEPROM_PACK),
        enc_t32_bl(0x0802A20E, VA_STUB_EEPROM_PACK),
        "Hook EEPROM write pack -> STUB_EEPROM_PACK",
    )
    p.patch_exact(
        0x08023A18,
        enc_t32_bl(0x08023A18, FN_EEPROM_UNPACK),
        enc_t32_bl(0x08023A18, VA_STUB_EEPROM_UNPACK),
        "Hook EEPROM boot unpack -> STUB_EEPROM_UNPACK",
    )

    # 4.4 Hook physical MENU short-press release & close chain
    p.patch_exact(
        0x0809D478,
        enc_t32_bl(0x0809D478, FN_MENU_SHORT),
        enc_t32_bl(0x0809D478, VA_STUB_KEY_REL_V18),
        "Hook v1.5 MENU release -> STUB_KEY_REL_V18 (drawer/alias close)",
    )
    p.patch_exact(
        0x0809D4C2,
        enc_t32_bl(0x0809D4C2, VA_V16_STUB_MENU_CLOSE),
        enc_t32_bl(0x0809D4C2, VA_STUB_MENU_CLOSE_V18),
        "Hook v1.5 MENU close -> STUB_MENU_CLOSE_V18",
    )

    # 4.6 Chain v1.7 STUB_POLL_V17_TAIL exits (0x080A13A8 beq.w, 0x080A13DE b.w) -> STUB_POLL_V18_TAIL
    p.patch_exact(
        0x080A13A8,
        enc_t32_bcc("eq", 0x080A13A8, FN_MAIN_POLL_ORIG),
        enc_t32_bcc("eq", 0x080A13A8, VA_STUB_POLL_V18_TAIL),
        "Chain v1.7 poll fast-exit -> STUB_POLL_V18_TAIL",
    )
    p.patch_exact(
        0x080A13DE,
        enc_t32_b(0x080A13DE, FN_MAIN_POLL_ORIG),
        enc_t32_b(0x080A13DE, VA_STUB_POLL_V18_TAIL),
        "Chain v1.7 poll slow-exit -> STUB_POLL_V18_TAIL",
    )

    # 4.7 Double-click Popup Row 3: shift '变焦' left (124x38 @ 14,102) & add '最低功率' right (124x38 @ 152,102)
    p.patch_exact(
        0x0809E782,
        bytes.fromhex("8c21"),        # movs r1, #0x8c (140)
        bytes.fromhex("7c21"),        # movs r1, #0x7c (124)
        "Shrink popup_zoom_btn width 140 -> 124 to fit sibling min-power button",
    )
    p.patch_exact(
        0x0809E78C,
        bytes.fromhex("02210022"),    # movs r1, #2 (TOP_MID); movs r2, #0
        bytes.fromhex("01210e22"),    # movs r1, #1 (TOP_LEFT); movs r2, #14
        "Shift popup_zoom_btn left to TOP_LEFT (14, 102)",
    )
    p.patch_exact(
        0x0809E7F0,
        enc_t32_bl(0x0809E7F0, FN_LV_GRP_REM_OBJ),
        enc_t32_bl(0x0809E7F0, VA_STUB_POPUP_BUILD_MINP),
        "Hook popup_zoom_btn build tail -> STUB_POPUP_BUILD_MINP (add Row 3 right min-power btn)",
    )
    p.patch_exact(
        0x0809EB36,
        enc_t32_bl(0x0809EB36, VA_V16_HELPER_SYNC_ZOOM),
        enc_t32_bl(0x0809EB36, VA_HELPER_POPUP_SYNC_MINP),
        "Hook HELPER_POPUP_SYNC_ALL -> HELPER_POPUP_SYNC_MINP (sync min-power btn & label)",
    )
    p.patch_exact(
        0x0809ED02,
        enc_t32_bl(0x0809ED02, FN_LV_OBJ_ADD_FLAG),
        enc_t32_bl(0x0809ED02, VA_STUB_POPUP_HIDE_V18),
        "Hook STUB_POPUP_HIDE_TAIL -> STUB_POPUP_HIDE_V18 (auto-close min-power overlay)",
    )

    # 4.8 Persist v1.7 custom group alias on selection (EEPROM auto-save)
    p.patch_exact(
        0x080A132C,
        enc_t32_bl(0x080A132C, VA_V17_HELPER_ALIAS_HIDE),
        enc_t32_bl(0x080A132C, VA_STUB_ALIAS_SAVE_HIDE),
        "Hook v1.7 CB_ALIAS_OPT hide -> STUB_ALIAS_SAVE_HIDE (trigger EEPROM save)",
    )

    # 4.9 All 6 M-Power Adjustment & Slider Clamp Paths (per-group min power + HSS priority)
    p.patch_exact(
        0x08024F7C,
        enc_t32_bl(0x08024F7C, FN_POWER_STEP_ORIG),
        enc_t32_bl(0x08024F7C, VA_STUB_STEP_TX_BTN),
        "Clamp TX '-' button (0.1-stop) to per-group min power",
    )
    p.patch_exact(
        0x08024F9E,
        enc_t32_bl(0x08024F9E, FN_POWER_STEP_ORIG),
        enc_t32_bl(0x08024F9E, VA_STUB_STEP_TX_BTN),
        "Clamp TX '-' button (0.3-stop) to per-group min power",
    )
    p.patch_exact(
        0x08026E6C,
        enc_t32_bl(0x08026E6C, FN_POWER_STEP_ORIG),
        enc_t32_bl(0x08026E6C, VA_STUB_STEP_TX_DIAL),
        "Clamp TX physical dial (0.1-stop) to per-group min power",
    )
    p.patch_exact(
        0x08026E8A,
        enc_t32_bl(0x08026E8A, FN_POWER_STEP_ORIG),
        enc_t32_bl(0x08026E8A, VA_STUB_STEP_TX_DIAL),
        "Clamp TX physical dial (0.3-stop) to per-group min power",
    )
    p.patch_exact(
        0x0802E23C,
        bytes.fromhex("16f80090b9f15a0f"),  # ldrb.w sb, [r6, r0]; cmp.w sb, #0x5a
        enc_t32_bl(0x0802E23C, VA_STUB_STOCK_ALL_MIN_CHK) + bytes.fromhex("00bf00bf"),
        "Hook stock ALL stop check -> STUB_STOCK_ALL_MIN_CHK (per-group floor)",
    )
    p.patch_exact(
        0x0802E29A,
        enc_t32_bl(0x0802E29A, FN_POWER_STEP_ORIG),
        enc_t32_bl(0x0802E29A, VA_STUB_STEP_STOCK_ALL),
        "Clamp stock ALL step loop -> STUB_STEP_STOCK_ALL (per-group floor)",
    )
    p.patch_exact(
        0x0809F094,
        bytes.fromhex("5a2900d95a21"),      # cmp r1, #0x5a; bls +2; movs r1, #0x5a
        enc_t32_bl(0x0809F094, VA_STUB_TCM_CLAMP_MINP) + bytes.fromhex("00bf"),
        "Clamp v1.6 remote TCM conversion -> STUB_TCM_CLAMP_MINP (per-group floor)",
    )
    p.patch_exact(
        0x0805974A,
        bytes.fromhex("c6ebc600"),          # rsb r0, r6, r6, lsl #3
        enc_t32_b(0x0805974A, VA_STUB_SLIDER_REFRESH_M),
        "Dynamic per-group TX bar/slider range -> STUB_SLIDER_REFRESH_M",
    )
    p.patch_exact(
        0x08025882,
        bytes.fromhex("13f801b0"),          # ldrb.w fp, [r3, r1]
        enc_t32_b(0x08025882, VA_STUB_SLIDER_CB_M),
        "Dynamic per-group TX relative slider cb -> STUB_SLIDER_CB_M",
    )

    # 4.10 Re-sync color_dot[grp] Y-position (-3) after TX BAR creation loop for persisted Chinese aliases
    p.patch_exact(
        0x0802535A,
        enc_t32_bl(0x0802535A, FN_UI_REFRESH_MODES),
        enc_t32_bl(0x0802535A, VA_STUB_BAR_INIT_SYNC_DOTS),
        "Hook TX BAR init end -> STUB_BAR_INIT_SYNC_DOTS (align color_dot for persisted CN aliases)",
    )

    # 5. Recompute Body MD5
    body_md5_bytes = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE+16] = body_md5_bytes
    body_md5 = body_md5_bytes.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    # Safety assertions
    assert buf[0:0x280] == v17_data[0:0x280], "Vector table modified!"
    assert buf[0x080628C0-FLASH_BASE:0x08062DA6-FLASH_BASE] == v17_data[0x080628C0-FLASH_BASE:0x08062DA6-FLASH_BASE], "IGBT LUT modified!"
    assert buf[0x0A0000:BODY_SIZE] == v17_data[0x0A0000:BODY_SIZE], "X5 sub-firmwares unexpectedly modified!"
    assert buf[BODY_SIZE+16:] == v17_data[BODY_SIZE+16:], "Footer metadata unexpectedly modified!"

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    diff_vs_v17 = sum(1 for a, b in zip(v17_data[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig_data[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    # Measure remaining free Flash
    end_off = 0x09FFFF
    while end_off >= 0x091000 and buf[end_off] == 0xFF:
        end_off -= 1
    free_flash_start = FLASH_BASE + end_off + 1
    free_flash_bytes = 0x09FFFF - end_off

    report = [
        "Godox iT32 V1.18 — Beta v1.8 rev7 (Regular Fonts + Top-Edge Drawer Close Fix + Reboot Alias Dot Align)",
        "=" * 88,
        f"Base     : releases/v1.7/iT32_V1.18.bin (Body MD5: {V17_BODY_MD5})",
        f"Output   : beta/v1.8_global_drawer/iT32_V1.18.bin",
        f"Body MD5 : {body_md5}",
        f"Full MD5 : {full_md5}",
        f"Diff vs v1.7  : +{diff_vs_v17} B (X5 sub-firmwares: 0 B)",
        f"Diff vs stock : {diff_vs_orig} B",
        f"Free Flash    : 0x{free_flash_start:08X}..0x080ABFFF ({free_flash_bytes} B / {free_flash_bytes/1024:.1f} KB remaining)",
        f"Free SRAM     : 0x{SRAM_CLEAR_END_V18:08X}..0x2001FF7F ({0x2001FF80 - SRAM_CLEAR_END_V18} B remaining before 0x2001FF80)",
        "",
        "Patch Log:",
        *p.log,
        "",
    ]
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(report))

    print("\n".join(report))


if __name__ == "__main__":
    main()
