#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v1.6 (Stage B: Remote Zoom Picker + Global TX TCM):
  Builds cleanly on top of verified read-only `releases/v1.5/iT32_V1.18.bin`
  and outputs ONLY to `beta/v1.6_zoom_tcm/iT32_V1.18.bin`.

  Features added on top of v1.5:
    1) B1 — Per-Group Remote Zoom (2.4G cmd 0xB2) in Row 3 of TX Double-Tap Popup:
       - Row 3 of v1.5 290x152 popup gains a centered Zoom button (`140x38 px`):
         * Default (`--`, uncontrolled by trigger): displays "变焦" (CN) / "Zoom" (EN)
           using a custom 4bpp anti-aliased LVGL font (`FONT_ZOOM_CN`: '变','焦' with
           native `fallback = 0x0806FFD0`).
         * When a focal length is chosen: displays "20mm" .. "200mm".
         * Automatically hidden on Non-Canon BAR 0 (local `M` flash, no zoom motor).
       - Clicking the Row 3 button opens a top-most Zoom Picker overlay (`304x160 px`):
         * Top-left Back button (`44x32 px`, native `U+E692` icon) + "%c 变焦" / "%c Zoom".
         * 4x3 grid of 11 tactile buttons (`68x34 px`, font `0x080651AC` 17px):
           Row 1: 20mm | 24mm | 28mm | 35mm
           Row 2: 50mm | 70mm | 80mm | 105mm
           Row 3: 135mm | 200mm | --
         * Tapping an option immediately highlights it in Godox Orange (`#FD9F0A`),
           updates the Row 3 button label, and (for 20..200mm) sends `0x08022DBC(grp, 0xB2, mm)`.
         * Tapping `--` marks that group uncontrolled (sends NO `0xB2`; Row 3 shows "变焦"/"Zoom").
         * Tapping Back / outside / short-pressing MENU closes the Zoom overlay and returns
           to the 3-row group popup (pressing MENU again closes the 3-row popup).
       - Replaces stock trigger-sync broadcast `0x08019048` (`0x50, 0xB2, [0x200009F7]`)
         with per-group sync: only groups with explicit manual zoom (`1..10`) receive
         `0x08022DBC(grp, 0xB2, mm)`; groups at `--` (`0`) are never touched by the trigger.

    2) B2 — Global TX TCM (Menu TCM Switch Extended to All Wireless + Local Groups):
       - Reuses the existing persistent Settings Menu TCM toggle (`0x2000152C + [0x200000D3]`).
       - Captures per-group TTL metered power on every TX TTL shot:
         * Wireless groups (`0x08029C1E`, `cmd = 0xB9`): converts each group's exact 2.4G `0xB9`
           byte to M-power `0..0x5A` (`1/1..1/512`) using native brand formulas (Canon/Sony/
           Nikon/OM/Fuji/Leica) and sets `tcm_valid_mask |= (1 << grp)`.
         * Non-Canon local `M` group (BAR 0, `0x08018A4E`): captures `[0x20000B90]` when firing
           in TX mode with BAR 0 in TTL.
       - On TX mode switch `TTL (0) -> M (1)` via EITHER Card Long-Press (`0x0802C5D4`) OR
         Slider Long-Press (`0x08025D6C`), while preserving all registers & live APSR flags:
         * If Menu TCM == ON and `tcm_valid_mask & (1 << grp)`: writes `tcm_grp_pwr[grp]`
           to `0x20000B05[grp]` (snapped to nearest 1/3-stop when `[0x20000115]!=0`, exact
           0.1-stop when `[0x20000115]==0`).
         * Retains `tcm_valid_mask` across M->TTL->M switches per user spec (only refreshed
           on a new TTL shot; never overwrites a group that has never fired in TTL).
       - All 7 embedded X5 sub-firmwares remain 100% UNCHANGED relative to v1.5!
"""

import ctypes
import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V15_BIN = os.path.join(ROOT, "releases", "v1.5", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "releases", "v1.6")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V15_BODY_MD5 = "f1688878bef505be2722616f52a9c069"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# ---- Existing v1.5 SRAM Addresses ----
SRAM_V15_BASE      = 0x2001FE84
SRAM_POPUP_OPEN    = 0x2001FE86
SRAM_POPUP_GRP     = 0x2001FE87

# ---- New v1.6 SRAM Layout (0x2001FEB8 .. 0x2001FF07, boot-cleared to 0x2001FF20) ----
SRAM_V16_BASE       = 0x2001FEB8
SRAM_ZOOM_OPEN      = 0x2001FEB8  # +0x00 u8
SRAM_TCM_VALID_MASK = 0x2001FEB9  # +0x01 u8 (bit grp = 1 if group has metered TTL value)
SRAM_TX_GRP_ZOOM    = 0x2001FEBA  # +0x02 u8[5] (0=uncontrolled '--', 1..10=20..200mm)
SRAM_TCM_GRP_PWR    = 0x2001FEBF  # +0x07 u8[5] (0..0x5A M-power scale)
SRAM_POPUP_ZOOM_BTN = 0x2001FEC4  # +0x0C lv_obj_t*
SRAM_POPUP_ZOOM_LBL = 0x2001FEC8  # +0x10 lv_obj_t*
SRAM_ZOOM_BG        = 0x2001FECC  # +0x14 lv_obj_t*
SRAM_ZOOM_CARD      = 0x2001FED0  # +0x18 lv_obj_t*
SRAM_ZOOM_BACK_BTN  = 0x2001FED4  # +0x1C lv_obj_t*
SRAM_ZOOM_TITLE_LBL = 0x2001FED8  # +0x20 lv_obj_t*
SRAM_ZOOM_OPT_BTNS  = 0x2001FEDC  # +0x24 lv_obj_t*[11] (0x2001FEDC..0x2001FF07)
SRAM_ZOOM_DEL_REQ   = 0x2001FF08  # +0x50 u8 (1 = deferred lv_obj_del(zoom_bg) on next main tick)
SRAM_CLEAR_END_V16  = 0x2001FF20

# ---- Free Flash Layout (inside verified 0xFF region 0x0809E400 .. 0x0809F5FF) ----
VA_STR_ZOOM_CN          = 0x0809E400  # "变焦\0"
VA_STR_ZOOM_EN          = 0x0809E408  # "Zoom\0"
VA_STR_ZOOM_TITLE_CN    = 0x0809E410  # "%c 变焦\0"
VA_STR_ZOOM_TITLE_EN    = 0x0809E41C  # "%c Zoom\0"
VA_SNAP_03_LUT          = 0x0809E424  # 10B: [0,0,3,3,3,7,7,7,7,10]
VA_ZOOM_OPT_STRS        = 0x0809E430  # 11 x 8B fixed-stride strings ("--", "20mm".."200mm")
VA_FONT_ZOOM_CN         = 0x0809E490  # Custom 4bpp lv_font_t ('变','焦', fallback=0x0806FFD0)

VA_STUB_ZOOM_INIT_TAIL       = 0x0809E740
VA_HELPER_POPUP_SYNC_ZOOM    = 0x0809EA80
VA_HELPER_POPUP_SYNC_ALL     = 0x0809EB30
VA_HELPER_ZOOM_SYNC_HL       = 0x0809EB50
VA_HELPER_ZOOM_OPEN          = 0x0809EBD0
VA_HELPER_ZOOM_HIDE          = 0x0809EC80
VA_STUB_MENU_CLOSE_V16       = 0x0809ECD0
VA_STUB_POPUP_HIDE_TAIL      = 0x0809ED00
VA_CB_ZOOM_BTN_CLICK         = 0x0809ED30
VA_CB_ZOOM_BG                = 0x0809ED60
VA_CB_ZOOM_BACK              = 0x0809EDA0
VA_CB_ZOOM_OPT               = 0x0809EDD0
VA_STUB_RF_SYNC_ZOOM         = 0x0809EE80

VA_STUB_TCM_CAPTURE_RF       = 0x0809EF00
VA_STUB_TCM_CAPTURE_LOCAL    = 0x0809EFB0
VA_STUB_TCM_ON_MODE_SWITCH   = 0x0809F040
VA_STUB_POLL_V16_TAIL        = 0x0809F100
VA_HELPER_ZOOM_BUILD_OVERLAY = 0x0809F180

# ---- Stock & v1.5 Firmware Symbols ----
FN_RF_SEND_A9           = 0x08022DBC
FN_MAIN_POLL_ORIG       = 0x080273D0
FN_DELAY_US             = 0x08036C28
FN_LOCAL_FLASH_EXIT     = 0x0801F190
FN_LV_COLOR_BLACK       = 0x08042868
FN_LV_COLOR_HEX         = 0x08042A7C
FN_LV_COLOR_WHITE       = 0x08042B7A
FN_LV_EVT_CODE          = 0x08047854
FN_LV_EVT_TARGET        = 0x0804785C
FN_LV_EVT_CURR_TGT      = 0x080478CC
FN_LV_FONT_GET_BMP_TXT  = 0x08047998
FN_LV_FONT_GET_DSC_TXT  = 0x08047A94
FN_LV_GRP_REM_OBJ       = 0x0804860C
FN_LV_LBL_SET_TEXT      = 0x0804AB8C
FN_LV_LBL_SET_FMT       = 0x0804AC0A
FN_LV_OBJ_ADD_EVT       = 0x0804B6F0
FN_LV_OBJ_ADD_FLAG      = 0x0804B792
FN_LV_OBJ_ALIGN         = 0x0804B8CA
FN_LV_OBJ_CLR_FLAG      = 0x0804C0BE
FN_LV_OBJ_CREATE        = 0x0804C1E0
FN_LV_OBJ_DEL           = 0x0804C1F8
FN_LV_OBJ_IS_VALID      = 0x0804E4B4
FN_LV_OBJ_SET_SIZE      = 0x0804FAE0
FN_LV_SET_BG_COLOR      = 0x0804FDC8
FN_LV_SET_BG_OPA        = 0x0804FDE0
FN_LV_SET_BORDER_W      = 0x0804FE0C
FN_LV_SET_PAD_ALL       = 0x0804FE82
FN_LV_SET_RADIUS        = 0x0804FED8
FN_UI_CREATE_CARD       = 0x0805712C
FN_UI_CREATE_LABEL      = 0x0805745C

ADDR_ZOOM_MM_LUT        = 0x08062276  # Stock 10B: [20,24,28,35,50,70,80,105,135,200]
ADDR_FONT_SMALL_17      = 0x080651AC  # Stock 17px ASCII/digits font (for 68x34 grid)
ADDR_FONT_MAIN_24       = 0x0806FFD0  # Stock 24px CN/EN main font (fallback)
ADDR_FONT_BACK_ICON     = 0x08087910  # Stock Godox Back-Arrow icon font (U+E692)
VA_V15_STR_ICON_BACK    = 0x0809DBF0  # Existing "\xee\x9a\x92\0" from v1.5
VA_V15_STR_EMPTY        = 0x0809DBF8  # Existing "\0" from v1.5
VA_V15_HELPER_SYNC_SW   = 0x0809DEA0  # Existing v1.5 HELPER_POPUP_SYNC_SW
VA_V15_HELPER_HIDE      = 0x0809E040  # Existing v1.5 HELPER_POPUP_HIDE

# Stock RAM Addresses
RAM_BRAND               = 0x200000BC
RAM_START_RF            = 0x200000C9
RAM_RF_GRP_CNT          = 0x200000CF
RAM_TCM_CFG_IDX         = 0x200000D3
RAM_LANG_IDX            = 0x200000D8
RAM_STEP_MODE           = 0x20000115  # 1 = 0.3 stop, 0 = 0.1 stop
RAM_SYS_MODE            = 0x20000828  # 3 = TX
RAM_GRP_MODE            = 0x20000AFA  # 0=TTL, 1=M, 2=OFF
RAM_GRP_MPWR            = 0x20000B05  # 0..0x5A (1/1..1/512)
RAM_LOCAL_TTL_CACHE     = 0x20000B90  # 0..100 (100=1/1, 10=1/512)
RAM_UI_MGR              = 0x20000BDC
RAM_CFG_TABLE           = 0x2000152C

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
    def bx(self, rm: int): self.h(0x4700 | (rm << 3))
    def movs(self, rd: int, imm8: int):
        assert 0 <= rd <= 7 and 0 <= imm8 <= 255
        self.h(0x2000 | (rd << 8) | imm8)
    def mov(self, rd: int, rm: int):
        self.h(0x4600 | (((rd >> 3) & 1) << 7) | (rm << 3) | (rd & 7))
    def movw(self, rd: int, imm16: int):
        assert 0 <= rd <= 12 and 0 <= imm16 <= 0xFFFF
        self.w(0xF240 | (((imm16 >> 11) & 1) << 10) | ((imm16 >> 12) & 0xF),
               (((imm16 >> 8) & 7) << 12) | (rd << 8) | (imm16 & 0xFF))
    def cmp_imm(self, rn: int, imm8: int):
        if 0 <= rn <= 7: self.h(0x2800 | (rn << 8) | imm8)
        else: self.w(0xF1B0 | rn, 0x0F00 | imm8)
    def cmp_reg(self, rn: int, rm: int):
        if rn <= 7 and rm <= 7: self.h(0x4280 | (rm << 3) | rn)
        else: self.h(0x4500 | (((rn >> 3) & 1) << 7) | (rm << 3) | (rn & 7))
    def tst_reg(self, rn: int, rm: int):
        assert rn <= 7 and rm <= 7
        self.h(0x4200 | (rm << 3) | rn)
    def and_imm(self, rd: int, rn: int, imm8: int):
        self.w(0xF000 | rn, (rd << 8) | imm8)
    def orrs_reg(self, rdn: int, rm: int):
        assert rdn <= 7 and rm <= 7
        self.h(0x4300 | (rm << 3) | rdn)
    def lsls_imm(self, rd: int, rm: int, imm5: int):
        assert rd <= 7 and rm <= 7
        self.h(0x0000 | (imm5 << 6) | (rm << 3) | rd)
    def lsrs_imm(self, rd: int, rm: int, imm5: int):
        assert rd <= 7 and rm <= 7 and 1 <= imm5 <= 31
        self.h(0x0800 | (imm5 << 6) | (rm << 3) | rd)
    def lsls_reg(self, rdn: int, rm: int):
        assert rdn <= 7 and rm <= 7
        self.h(0x4080 | (rm << 3) | rdn)
    def adds_imm3(self, rd: int, rn: int, imm3: int):
        self.h(0x1C00 | (imm3 << 6) | (rn << 3) | rd)
    def adds_imm8(self, rdn: int, imm8: int):
        self.h(0x3000 | (rdn << 8) | imm8)
    def adds_reg(self, rd: int, rn: int, rm: int):
        self.h(0x1800 | (rm << 6) | (rn << 3) | rd)
    def add_reg_lsl(self, rd: int, rn: int, rm: int, shift: int):
        # ADD.W Rd, Rn, Rm, LSL #shift (T3: 0 imm3 Rd imm2 00 Rm)
        assert 0 <= shift <= 31
        imm3 = (shift >> 2) & 7
        imm2 = shift & 3
        self.w(0xEB00 | rn, (imm3 << 12) | (rd << 8) | (imm2 << 6) | rm)
    def subs_imm3(self, rd: int, rn: int, imm3: int):
        self.h(0x1E00 | (imm3 << 6) | (rn << 3) | rd)
    def subs_imm8(self, rdn: int, imm8: int):
        self.h(0x3800 | (rdn << 8) | imm8)
    def subs_reg(self, rd: int, rn: int, rm: int):
        self.h(0x1A00 | (rm << 6) | (rn << 3) | rd)
    def rsb_imm(self, rd: int, rn: int, imm8: int):
        # RSB.W Rd, Rn, #imm8
        self.w(0xF1C0 | rn, (rd << 8) | imm8)
    def mul_w(self, rd: int, rn: int, rm: int):
        # MUL Rd, Rn, Rm (T2)
        self.w(0xFB00 | rn, 0xF000 | (rd << 8) | rm)
    def udiv(self, rd: int, rn: int, rm: int):
        # UDIV Rd, Rn, Rm (Cortex-M4)
        self.w(0xFBB0 | rn, 0xF0F0 | (rd << 8) | rm)
    def mrs_apsr(self, rd: int):
        # MRS Rd, APSR (SYSm = 0)
        self.w(0xF3EF, 0x8000 | (rd << 8))
    def msr_apsr(self, rn: int):
        # MSR APSR_nzcvq, Rn (mask = 0b10 -> 0x8800)
        self.w(0xF380 | rn, 0x8800)
    def sub_sp(self, imm_bytes: int): self.h(0xB080 | (imm_bytes >> 2))
    def add_sp(self, imm_bytes: int): self.h(0xB000 | (imm_bytes >> 2))
    def ldr_imm(self, rt: int, rn: int, imm: int = 0):
        assert imm % 4 == 0
        if rt <= 7 and rn <= 7 and imm <= 124: self.h(0x6800 | ((imm >> 2) << 6) | (rn << 3) | rt)
        elif rn == 13 and rt <= 7 and imm <= 1020: self.h(0x9800 | (rt << 8) | (imm >> 2))
        else: self.w(0xF8D0 | rn, (rt << 12) | imm)
    def str_imm(self, rt: int, rn: int, imm: int = 0):
        assert imm % 4 == 0
        if rt <= 7 and rn <= 7 and imm <= 124: self.h(0x6000 | ((imm >> 2) << 6) | (rn << 3) | rt)
        elif rn == 13 and rt <= 7 and imm <= 1020: self.h(0x9000 | (rt << 8) | (imm >> 2))
        else: self.w(0xF8C0 | rn, (rt << 12) | imm)
    def ldr_reg_lsl2(self, rt: int, rn: int, rm: int):
        # LDR.W Rt, [Rn, Rm, LSL #2]
        self.w(0xF850 | rn, (rt << 12) | (2 << 4) | rm)
    def str_reg_lsl2(self, rt: int, rn: int, rm: int):
        # STR.W Rt, [Rn, Rm, LSL #2]
        self.w(0xF840 | rn, (rt << 12) | (2 << 4) | rm)
    def ldrb_imm(self, rt: int, rn: int, imm: int = 0):
        if rt <= 7 and rn <= 7 and imm <= 31: self.h(0x7800 | (imm << 6) | (rn << 3) | rt)
        else: self.w(0xF890 | rn, (rt << 12) | imm)
    def strb_imm(self, rt: int, rn: int, imm: int = 0):
        if rt <= 7 and rn <= 7 and imm <= 31: self.h(0x7000 | (imm << 6) | (rn << 3) | rt)
        else: self.w(0xF880 | rn, (rt << 12) | imm)
    def ldrb_reg(self, rt: int, rn: int, rm: int):
        if rt <= 7 and rn <= 7 and rm <= 7: self.h(0x5C00 | (rm << 6) | (rn << 3) | rt)
        else: self.w(0xF810 | rn, (rt << 12) | rm)
    def strb_reg(self, rt: int, rn: int, rm: int):
        if rt <= 7 and rn <= 7 and rm <= 7: self.h(0x5400 | (rm << 6) | (rn << 3) | rt)
        else: self.w(0xF800 | rn, (rt << 12) | rm)
    def push(self, regs: list[int], lr: bool = False):
        if all(r <= 7 for r in regs): self.h(0xB400 | sum(1 << r for r in regs) | ((1 << 8) if lr else 0))
        else: self.w(0xE92D, sum(1 << r for r in regs) | ((1 << 14) if lr else 0))
    def pop(self, regs: list[int], pc: bool = False, lr: bool = False):
        assert not (pc and lr)
        if all(r <= 7 for r in regs) and not lr: self.h(0xBC00 | sum(1 << r for r in regs) | ((1 << 8) if pc else 0))
        else: self.w(0xE8BD, sum(1 << r for r in regs) | ((1 << 15) if pc else 0) | ((1 << 14) if lr else 0))
    def b(self, target):
        if isinstance(target, int): self._emit(4, lambda pc, t=target: enc_t32_b(pc, t))
        else: self._emit(2, lambda pc, lbl=target: enc_t16_b(pc, self.base_va + self.labels[lbl]))
    def b_w(self, target):
        if isinstance(target, int): self._emit(4, lambda pc, t=target: enc_t32_b(pc, t))
        else: self._emit(4, lambda pc, lbl=target: enc_t32_b(pc, self.base_va + self.labels[lbl]))
    def bcc(self, cond: str, target):
        if isinstance(target, int): self._emit(4, lambda pc, c=cond, t=target: enc_t32_bcc(c, pc, t))
        else: self._emit(2, lambda pc, c=cond, lbl=target: enc_t16_bcc(c, pc, self.base_va + self.labels[lbl]))
    def bcc_w(self, cond: str, target):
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
# Custom 4bpp Anti-Aliased LVGL Font Builder ('变' U+53D8, '焦' U+7126)
# with native fallback = 0x0806FFD0
# ============================================================================

def build_custom_zoom_font(base_va: int) -> bytes:
    """
    Rasterize '变' (U+53D8) and '焦' (U+7126) via Windows GDI Microsoft YaHei
    into an exact LVGL v8 4bpp lv_font_t struct (lh=24, bl=5, bpp=4, fallback=0x0806FFD0).
    """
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
    hfont = gdi32.CreateFontW(-21, 0, 0, 0, 400, 0, 0, 0, 134, 0, 0, 4, 0, "Microsoft YaHei")
    oldf = gdi32.SelectObject(memdc, hfont)
    mat = MAT2(FIXED(0, 1), FIXED(0, 0), FIXED(0, 0), FIXED(0, 1))
    GGO_GRAY8_BITMAP = 6

    glyph_entries = []  # list of (adv_w, bw, bh, ox, oy, packed_4bpp_bytes)
    for ch in ("变", "焦"):
        gm = GLYPHMETRICS()
        sz = gdi32.GetGlyphOutlineW(memdc, ord(ch), GGO_GRAY8_BITMAP, ctypes.byref(gm), 0, None, ctypes.byref(mat))
        assert sz > 0, f"GetGlyphOutlineW failed for {ch}"
        raw_buf = ctypes.create_string_buffer(sz)
        gdi32.GetGlyphOutlineW(memdc, ord(ch), GGO_GRAY8_BITMAP, ctypes.byref(gm), sz, raw_buf, ctypes.byref(mat))
        bw, bh = int(gm.gmBlackBoxX), int(gm.gmBlackBoxY)
        assert 14 <= bw <= 24 and 14 <= bh <= 24, f"Unexpected glyph box {bw}x{bh} for {ch}"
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
            packed.append((pixels[i] << 4) | pixels[i + 1])  # high nibble first (verified vs 0x0806FFD0!)
        adv_w = 22 * 16  # 352 (exact match to 0x0806FFD0 gid[70] '主')
        ox = max(0, (22 - bw) // 2)
        oy = int(gm.gmptGlyphOrigin.y) - bh  # LVGL ofs_y: bottom of box relative to baseline
        glyph_entries.append((adv_w, bw, bh, ox, oy, bytes(packed)))

    gdi32.SelectObject(memdc, oldf)
    gdi32.DeleteObject(hfont)
    gdi32.DeleteDC(memdc)
    user32.ReleaseDC(0, hdc)

    # Layout inside block starting at base_va (4-byte aligned throughout):
    #   +0x00 (28B): lv_font_t
    #   +0x1C (24B): lv_font_fmt_txt_dsc_t
    #   +0x34 (20B): lv_font_fmt_txt_cmap_t[1]
    #   +0x48 ( 4B): unicode_list[2] = {0x0000, 0x1D4E}
    #   +0x4C (48B): lv_font_fmt_txt_glyph_dsc_t[3] (gid 0=empty, 1='变', 2='焦')
    #   +0x7C (..B): glyph_bitmap (packed 4bpp)
    va_font   = base_va + 0x00
    va_dsc    = base_va + 0x1C
    va_cmaps  = base_va + 0x34
    va_ulist  = base_va + 0x48
    va_gdsc   = base_va + 0x4C
    va_bitmap = base_va + 0x7C

    lv_font = struct.pack(
        "<IIhhbbbbIII",
        FN_LV_FONT_GET_DSC_TXT | 1,  # get_glyph_dsc
        FN_LV_FONT_GET_BMP_TXT | 1,  # get_glyph_bitmap
        24, 5,                       # line_height=24, base_line=5 (matches 0x0806FFD0)
        0, -2, 1, 0,                 # subpx=0, underline_pos=-2, underline_thick=1, pad=0
        va_dsc,                      # dsc
        ADDR_FONT_MAIN_24,           # fallback = 0x0806FFD0!
        0,                           # user_data
    )
    assert len(lv_font) == 28

    lv_dsc = struct.pack(
        "<IIIIHHI",
        va_bitmap,                   # glyph_bitmap
        va_gdsc,                     # glyph_dsc
        va_cmaps,                    # cmaps
        0,                           # kern_dsc = NULL
        0,                           # kern_scale = 0
        (4 << 9) | 1,                # bpp=4 (bits 9..12), cmap_num=1 (bits 0..8), uncompressed
        0,                           # cache = NULL (verified NULL-safe at 0x0803D2B8)
    )
    assert len(lv_dsc) == 24

    rstart = ord("变")  # 0x53D8
    rend = ord("焦")    # 0x7126
    lv_cmap = struct.pack(
        "<IHHIIHBB",
        rstart,
        rend - rstart + 1,           # range_length = 0x1D4F
        1,                           # glyph_id_start = 1
        va_ulist,                    # unicode_list
        0,                           # glyph_id_ofs_list = NULL
        2,                           # list_length = 2
        3,                           # LV_FONT_FMT_TXT_CMAP_SPARSE_TINY
        0,                           # pad
    )
    assert len(lv_cmap) == 20

    ulist = struct.pack("<HH", 0, rend - rstart)
    assert len(ulist) == 4

    gdsc = bytearray(struct.pack("<IIHHhh", 0, 0, 0, 0, 0, 0))  # gid 0 reserved
    bitmap = bytearray()
    for adv_w, bw, bh, ox, oy, packed in glyph_entries:
        bidx = len(bitmap)
        gdsc.extend(struct.pack("<IIHHhh", bidx, adv_w, bw, bh, ox, oy))
        bitmap.extend(packed)
    assert len(gdsc) == 48

    blob = bytearray()
    blob.extend(lv_font)
    blob.extend(lv_dsc)
    blob.extend(lv_cmap)
    blob.extend(ulist)
    blob.extend(gdsc)
    blob.extend(bitmap)
    while len(blob) & 3:
        blob.append(0)
    return bytes(blob)


# ============================================================================
# Zone A: Zoom UI Init, Helpers, Callbacks & 2.4G Sync Hook
# ============================================================================

def build_stub_zoom_init_tail() -> tuple[bytes, int]:
    """
    Hooked at 0x0809DE2A (tail of v1.5 STUB_POPUP_INIT).
    Entry state: r5 = popup_card (only valid if tx_scr != 0), r6 = 0x2001FE84,
                 caller frame has 20B (sub sp, #0x14) + push {r4..r7, lr} = 40B (8-byte aligned).
    MEMORY-SAFE DESIGN (fixes 64KB CCM TLSF OOM during Single->TX transition):
      - During Single->TX, Single screen (~18.9KB) + TX screen (~40.2KB) already occupy ~59.1KB
        of the 65.5KB CCM heap, leaving only ~6.4KB free until lv_scr_load_anim deletes Single!
      - Therefore, STUB_ZOOM_INIT_TAIL ONLY creates the 2 lightweight Row 3 widgets (~560B):
          * `popup_zoom_btn` (140x38 @ TOP_MID 0,+102) + `popup_zoom_lbl` inside popup_card
      - Resets `zoom_open = 0`, `zoom_del_req = 0`, and clears cached overlay pointers
        (`zoom_bg`, `zoom_card`, `zoom_back_btn`, `zoom_title_lbl` = 0).
      - The 27-object top-most Zoom Picker overlay is lazily built by `HELPER_ZOOM_BUILD_OVERLAY`
        on tap of Row 3 (when Single is gone and ~24KB CCM is free), and cleanly freed back to
        CCM TLSF via `lv_obj_del(zoom_bg)` on the next main-loop tick after closing!
    """
    a = ThumbAsm(VA_STUB_ZOOM_INIT_TAIL)
    a.push([8, 9])                  # +8B
    a.sub_sp(0x10)                  # +16B -> total frame +24B (still 8-byte SP aligned!)

    a.ldr_lit(8, SRAM_V16_BASE)     # r8 = 0x2001FEB8
    a.movs(0, 0)
    a.strb_imm(0, 8, 0)             # zoom_open = 0
    a.strb_imm(0, 8, 0x50)          # zoom_del_req = 0
    a.str_imm(0, 8, 0x14)           # zoom_bg = 0
    a.str_imm(0, 8, 0x18)           # zoom_card = 0
    a.str_imm(0, 8, 0x1C)           # zoom_back_btn = 0
    a.str_imm(0, 8, 0x20)           # zoom_title_lbl = 0

    # Check tx_scr = [RAM_UI_MGR + 0x78]
    a.ldr_lit(0, RAM_UI_MGR)
    a.ldr_imm(9, 0, 0x78)           # r9 = tx_scr
    a.cmp_imm(9, 0)
    a.bcc_w("eq", "exit")

    # Row 3 Zoom Button inside popup_card (r5): 140x38 @ TOP_MID (0, +102)
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(4, 0)                     # r4 = popup_zoom_btn
    a.str_imm(4, 8, 0x0C)           # [SRAM_POPUP_ZOOM_BTN] = r4

    a.mov(0, 4); a.movs(1, 140); a.movs(2, 38); a.bl(FN_LV_OBJ_SET_SIZE)
    a.mov(0, 4); a.movs(1, 2); a.movs(2, 0); a.movs(3, 102); a.bl(FN_LV_OBJ_ALIGN)  # TOP_MID (0, +102)
    a.mov(0, 4); a.movs(1, 8); a.movs(2, 0); a.bl(FN_LV_SET_RADIUS)
    a.mov(0, 4); a.movs(1, 0); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_W)
    a.mov(0, 4); a.movs(1, 0); a.movs(2, 0); a.bl(FN_LV_SET_PAD_ALL)
    a.ldr_lit(0, 0x00343434); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.mov(0, 4); a.movs(1, 0xFF); a.movs(2, 0); a.bl(FN_LV_SET_BG_OPA)
    a.mov(0, 4); a.movs(1, 0x10); a.bl(FN_LV_OBJ_CLR_FLAG)  # !SCROLLABLE
    a.mov(0, 4); a.movs(1, 0x02); a.bl(FN_LV_OBJ_ADD_FLAG)  # CLICKABLE
    a.mov(0, 4); a.ldr_lit(1, VA_CB_ZOOM_BTN_CLICK | 1); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)

    # Label centered inside popup_zoom_btn (FONT_ZOOM_CN, white, "")
    a.bl(FN_LV_COLOR_WHITE); a.str_imm(0, 13, 4)
    a.ldr_lit(0, VA_FONT_ZOOM_CN); a.str_imm(0, 13, 0)
    a.ldr_lit(0, VA_V15_STR_EMPTY); a.str_imm(0, 13, 8)
    a.mov(0, 4); a.movs(1, 9); a.movs(2, 0); a.movs(3, 0)   # CENTER (0, 0)
    a.bl(FN_UI_CREATE_LABEL)
    a.str_imm(0, 8, 0x10)           # [SRAM_POPUP_ZOOM_LBL]

    a.label("exit")
    a.add_sp(0x10)
    a.pop([8, 9])
    # Execute replaced epilogue of STUB_POPUP_INIT (0x0809DE2A..0x0809DE2D)
    a.add_sp(0x14)
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()


def build_helper_zoom_build_overlay() -> tuple[bytes, int]:
    """
    Lazily builds the top-most Zoom Picker overlay on active `tx_scr` (~24KB CCM free!):
      - `zoom_bg` (320x172 on tx_scr, HIDDEN|CLICKABLE) + `zoom_card` (304x160)
      - `zoom_back_btn` (44x32 @ TOP_LEFT +6,+4, U+E692) + `zoom_title_lbl` (TOP_LEFT +58,+8)
      - 11 option buttons `zoom_opt_btns[0..10]` (68x34, 4x3 grid: 20mm..200mm + --)
    """
    a = ThumbAsm(VA_HELPER_ZOOM_BUILD_OVERLAY)
    a.push([4, 5, 6, 7, 8, 9], lr=True)     # 7 regs = 28B
    a.sub_sp(0x14)                          # +20B -> 48B (8-byte SP aligned!)

    a.ldr_lit(8, SRAM_V16_BASE)             # r8 = 0x2001FEB8
    a.ldr_lit(0, RAM_UI_MGR)
    a.ldr_imm(9, 0, 0x78)                   # r9 = tx_scr
    a.cmp_imm(9, 0)
    a.bcc_w("eq", "exit")

    # 1) Top-most zoom_bg = lv_obj_create(tx_scr) (320x172, opa=0xC8, HIDDEN|CLICKABLE)
    a.mov(0, 9); a.bl(FN_LV_OBJ_CREATE)
    a.mov(4, 0)                             # r4 = zoom_bg
    a.str_imm(4, 8, 0x14)                   # [SRAM_ZOOM_BG]

    a.mov(0, 4); a.movw(1, 320); a.movs(2, 172); a.bl(FN_LV_OBJ_SET_SIZE)
    a.mov(0, 4); a.movs(1, 9); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ALIGN)
    a.mov(0, 4); a.movs(1, 0); a.movs(2, 0); a.bl(FN_LV_SET_RADIUS)
    a.mov(0, 4); a.movs(1, 0); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_W)
    a.bl(FN_LV_COLOR_BLACK); a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.mov(0, 4); a.movs(1, 0xC8); a.movs(2, 0); a.bl(FN_LV_SET_BG_OPA)
    a.mov(0, 4); a.movs(1, 0x10); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 4); a.movs(1, 0x03); a.bl(FN_LV_OBJ_ADD_FLAG)  # HIDDEN | CLICKABLE
    a.mov(0, 4); a.ldr_lit(1, VA_CB_ZOOM_BG | 1); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)

    # 2) zoom_card = FN_UI_CREATE_CARD(zoom_bg, CENTER=9, 0, 0, w=304, h=160, style=1)
    a.movw(0, 304); a.str_imm(0, 13, 0)
    a.movs(0, 160); a.str_imm(0, 13, 4)
    a.movs(0, 1);   a.str_imm(0, 13, 8)
    a.mov(0, 4); a.movs(1, 9); a.movs(2, 0); a.movs(3, 0)
    a.bl(FN_UI_CREATE_CARD)
    a.mov(5, 0)                             # r5 = zoom_card
    a.str_imm(5, 8, 0x18)                   # [SRAM_ZOOM_CARD]
    a.mov(0, 5); a.movs(1, 0x10); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 5); a.bl(FN_LV_GRP_REM_OBJ)

    # 3) zoom_back_btn (44x32 @ TOP_LEFT +6,+4) + native Back Icon U+E692
    a.movs(0, 44); a.str_imm(0, 13, 0)
    a.movs(0, 32); a.str_imm(0, 13, 4)
    a.movs(0, 1);  a.str_imm(0, 13, 8)
    a.mov(0, 5); a.movs(1, 1); a.movs(2, 6); a.movs(3, 4)
    a.bl(FN_UI_CREATE_CARD)
    a.mov(4, 0)
    a.str_imm(4, 8, 0x1C)                   # [SRAM_ZOOM_BACK_BTN]
    a.mov(0, 4); a.movs(1, 0x10); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 4); a.ldr_lit(1, VA_CB_ZOOM_BACK | 1); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)

    a.bl(FN_LV_COLOR_WHITE); a.str_imm(0, 13, 4)
    a.ldr_lit(0, ADDR_FONT_BACK_ICON); a.str_imm(0, 13, 0)
    a.ldr_lit(0, VA_V15_STR_ICON_BACK); a.str_imm(0, 13, 8)
    a.mov(0, 4); a.movs(1, 9); a.movs(2, 0); a.movs(3, 0)
    a.bl(FN_UI_CREATE_LABEL)

    # 4) zoom_title_lbl (TOP_LEFT +58,+8, FONT_ZOOM_CN, white, "")
    a.bl(FN_LV_COLOR_WHITE); a.str_imm(0, 13, 4)
    a.ldr_lit(0, VA_FONT_ZOOM_CN); a.str_imm(0, 13, 0)
    a.ldr_lit(0, VA_V15_STR_EMPTY); a.str_imm(0, 13, 8)
    a.mov(0, 5); a.movs(1, 1); a.movs(2, 58); a.movs(3, 8)
    a.bl(FN_UI_CREATE_LABEL)
    a.str_imm(0, 8, 0x20)                   # [SRAM_ZOOM_TITLE_LBL]

    # 5) Loop idx = 0..10 to create 11 option buttons (68x34, 4 cols x 3 rows)
    a.movs(7, 0)                            # r7 = idx (0..10)
    a.ldr_lit(6, SRAM_ZOOM_OPT_BTNS)        # r6 = &zoom_opt_btns[0]
    a.label("opt_loop")
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(4, 0)                             # r4 = btn
    a.str_reg_lsl2(4, 6, 7)                 # zoom_opt_btns[idx] = btn

    a.mov(0, 4); a.movs(1, 68); a.movs(2, 34); a.bl(FN_LV_OBJ_SET_SIZE)

    a.cmp_imm(7, 0)
    a.bcc("ne", "opt_nonzero")
    a.movs(0, 10)
    a.b("opt_pos_ok")
    a.label("opt_nonzero")
    a.subs_imm3(0, 7, 1)
    a.label("opt_pos_ok")
    a.and_imm(2, 0, 3)
    a.movs(3, 74)
    a.mul_w(2, 2, 3)
    a.adds_imm8(2, 8)
    a.lsrs_imm(3, 0, 2)
    a.movs(1, 38)
    a.mul_w(3, 3, 1)
    a.adds_imm8(3, 40)
    a.mov(0, 4); a.movs(1, 1); a.bl(FN_LV_OBJ_ALIGN)        # TOP_LEFT (x, y)

    a.mov(0, 4); a.movs(1, 6); a.movs(2, 0); a.bl(FN_LV_SET_RADIUS)
    a.mov(0, 4); a.movs(1, 0); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_W)
    a.mov(0, 4); a.movs(1, 0); a.movs(2, 0); a.bl(FN_LV_SET_PAD_ALL)
    a.ldr_lit(0, 0x00282828); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.mov(0, 4); a.movs(1, 0xFF); a.movs(2, 0); a.bl(FN_LV_SET_BG_OPA)
    a.mov(0, 4); a.movs(1, 0x10); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 4); a.movs(1, 0x02); a.bl(FN_LV_OBJ_ADD_FLAG)
    a.mov(0, 4); a.ldr_lit(1, VA_CB_ZOOM_OPT | 1); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)

    a.bl(FN_LV_COLOR_WHITE); a.str_imm(0, 13, 4)
    a.ldr_lit(0, ADDR_FONT_SMALL_17); a.str_imm(0, 13, 0)
    a.ldr_lit(0, VA_ZOOM_OPT_STRS)
    a.add_reg_lsl(0, 0, 7, 3)               # r0 = VA_ZOOM_OPT_STRS + idx * 8
    a.str_imm(0, 13, 8)
    a.mov(0, 4); a.movs(1, 9); a.movs(2, 0); a.movs(3, 0)
    a.bl(FN_UI_CREATE_LABEL)

    a.adds_imm3(7, 7, 1)
    a.cmp_imm(7, 11)
    a.bcc_w("lo", "opt_loop")

    a.label("exit")
    a.add_sp(0x14)
    a.pop([4, 5, 6, 7, 8, 9], pc=True)
    return a.build()


def build_helper_popup_sync_zoom() -> tuple[bytes, int]:
    """
    Sync Row 3 Zoom button visibility & label for current popup_grp:
      - Non-Canon BAR 0 (local M flash): hide popup_zoom_btn
      - Wireless group: show popup_zoom_btn; text = "变焦"/"Zoom" if z==0 else "20mm".."200mm"
    """
    a = ThumbAsm(VA_HELPER_POPUP_SYNC_ZOOM)
    a.push([4, 5, 6], lr=True)
    a.ldr_lit(4, SRAM_V16_BASE)
    a.ldr_imm(5, 4, 0x0C)           # popup_zoom_btn
    a.cmp_imm(5, 0); a.bcc("eq", "done")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("eq", "done")

    a.ldr_lit(0, SRAM_POPUP_GRP); a.ldrb_imm(6, 0, 0)   # r6 = grp
    a.cmp_imm(6, 5); a.bcc("hs", "done")

    # Non-Canon local M group (start_rf != 0 && grp == 0) -> hide button
    a.ldr_lit(0, RAM_START_RF); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("eq", "show_btn")
    a.cmp_imm(6, 0); a.bcc("ne", "show_btn")
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_ADD_FLAG) # HIDDEN
    a.b("done")

    a.label("show_btn")
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_CLR_FLAG) # visible

    # z = tx_grp_zoom[grp]
    a.ldr_lit(0, SRAM_TX_GRP_ZOOM)
    a.ldrb_reg(2, 0, 6)             # r2 = z (0..10)
    a.cmp_imm(2, 0); a.bcc("eq", "use_default_str")
    a.cmp_imm(2, 10); a.bcc("hi", "use_default_str")

    # Manual focal length: VA_ZOOM_OPT_STRS + z*8
    a.ldr_lit(1, VA_ZOOM_OPT_STRS)
    a.add_reg_lsl(1, 1, 2, 3)
    a.b("set_lbl")

    a.label("use_default_str")
    a.ldr_lit(0, RAM_LANG_IDX); a.ldrb_imm(0, 0, 0)
    a.ldr_lit(1, RAM_CFG_TABLE); a.ldrb_reg(0, 1, 0)
    a.cmp_imm(0, 0); a.bcc("ne", "en_str")
    a.ldr_lit(1, VA_STR_ZOOM_CN); a.b("set_lbl")
    a.label("en_str")
    a.ldr_lit(1, VA_STR_ZOOM_EN)

    a.label("set_lbl")
    a.ldr_imm(0, 4, 0x10)           # popup_zoom_lbl
    a.cmp_imm(0, 0); a.bcc("eq", "done")
    a.bl(FN_LV_LBL_SET_TEXT)

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_helper_popup_sync_all() -> tuple[bytes, int]:
    """Called from v1.5 HELPER_POPUP_OPEN (0x0809DFFC): sync switch/slider AND zoom button."""
    a = ThumbAsm(VA_HELPER_POPUP_SYNC_ALL)
    a.push([4], lr=True)
    a.bl(VA_V15_HELPER_SYNC_SW)
    a.bl(VA_HELPER_POPUP_SYNC_ZOOM)
    a.pop([4], pc=True)
    return a.build()


def build_helper_zoom_sync_hl() -> tuple[bytes, int]:
    """Update orange (#FD9F0A) vs dark (#282828) highlight across all 11 zoom option buttons."""
    a = ThumbAsm(VA_HELPER_ZOOM_SYNC_HL)
    a.push([4, 5, 6, 7, 8], lr=True)
    a.ldr_lit(0, SRAM_POPUP_GRP); a.ldrb_imm(0, 0, 0)
    a.ldr_lit(1, SRAM_TX_GRP_ZOOM); a.ldrb_reg(4, 1, 0)  # r4 = selected idx (0..10)

    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX); a.mov(5, 0)  # r5 = orange
    a.ldr_lit(0, 0x00282828); a.bl(FN_LV_COLOR_HEX); a.mov(6, 0)  # r6 = dark

    a.ldr_lit(8, SRAM_ZOOM_OPT_BTNS)
    a.movs(7, 0)                    # r7 = i (0..10)
    a.label("hl_loop")
    a.ldr_reg_lsl2(0, 8, 7)         # btn = zoom_opt_btns[i]
    a.cmp_imm(0, 0); a.bcc("eq", "hl_next")
    a.cmp_reg(7, 4)
    a.bcc("eq", "is_sel")
    a.mov(1, 6); a.b("do_col")
    a.label("is_sel")
    a.mov(1, 5)
    a.label("do_col")
    a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.label("hl_next")
    a.adds_imm3(7, 7, 1)
    a.cmp_imm(7, 11); a.bcc("lo", "hl_loop")
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_helper_zoom_open() -> tuple[bytes, int]:
    """Open top-most Zoom Picker overlay for current popup_grp (lazy-builds overlay if needed)."""
    a = ThumbAsm(VA_HELPER_ZOOM_OPEN)
    a.push([4, 5, 6], lr=True)
    a.ldr_lit(4, SRAM_V16_BASE)
    a.movs(0, 0); a.strb_imm(0, 4, 0x50)    # cancel any pending zoom_del_req!

    a.ldr_imm(5, 4, 0x14)                   # zoom_bg
    a.cmp_imm(5, 0); a.bcc("eq", "need_build")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("ne", "have_bg")

    a.label("need_build")
    a.bl(VA_HELPER_ZOOM_BUILD_OVERLAY)
    a.ldr_imm(5, 4, 0x14)
    a.cmp_imm(5, 0); a.bcc("eq", "done")

    a.label("have_bg")
    a.movs(0, 1); a.strb_imm(0, 4, 0)       # zoom_open = 1

    # Compute group letter in r2 (same logic as v1.5 HELPER_POPUP_OPEN)
    a.ldr_lit(0, SRAM_POPUP_GRP); a.ldrb_imm(6, 0, 0)   # r6 = grp
    a.ldr_lit(0, RAM_START_RF); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("ne", "noncanon")
    a.mov(2, 6); a.adds_imm8(2, 0x41); a.b("ch_ok")     # 'A' + grp
    a.label("noncanon")
    a.cmp_imm(6, 0); a.bcc("ne", "nc_rf")
    a.movs(2, 0x4D); a.b("ch_ok")                       # 'M'
    a.label("nc_rf")
    a.subs_imm3(2, 6, 1); a.adds_imm8(2, 0x41)          # 'A' + grp - 1

    a.label("ch_ok")
    a.ldr_lit(0, RAM_LANG_IDX); a.ldrb_imm(0, 0, 0)
    a.ldr_lit(1, RAM_CFG_TABLE); a.ldrb_reg(0, 1, 0)
    a.cmp_imm(0, 0); a.bcc("ne", "title_en")
    a.ldr_lit(1, VA_STR_ZOOM_TITLE_CN); a.b("do_title")
    a.label("title_en")
    a.ldr_lit(1, VA_STR_ZOOM_TITLE_EN)
    a.label("do_title")
    a.ldr_imm(0, 4, 0x20)           # zoom_title_lbl
    a.bl(FN_LV_LBL_SET_FMT)

    a.bl(VA_HELPER_ZOOM_SYNC_HL)
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_CLR_FLAG) # show zoom_bg!
    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_helper_zoom_hide() -> tuple[bytes, int]:
    """Hide Zoom Picker overlay immediately, request deferred lv_obj_del on next tick, refresh Row 3 btn."""
    a = ThumbAsm(VA_HELPER_ZOOM_HIDE)
    a.push([4, 5, 6], lr=True)
    a.ldr_lit(4, SRAM_V16_BASE)
    a.movs(0, 0); a.strb_imm(0, 4, 0)   # zoom_open = 0
    a.ldr_imm(5, 4, 0x14)               # zoom_bg
    a.cmp_imm(5, 0); a.bcc("eq", "sync_btn")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("eq", "clear_stale")
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_ADD_FLAG) # instant HIDDEN
    a.movs(0, 1); a.strb_imm(0, 4, 0x50)                # zoom_del_req = 1 (freed in main loop!)
    a.b("sync_btn")
    a.label("clear_stale")
    a.movs(0, 0); a.str_imm(0, 4, 0x14)
    a.label("sync_btn")
    a.bl(VA_HELPER_POPUP_SYNC_ZOOM)
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_stub_menu_close_v16() -> tuple[bytes, int]:
    """Hooked from v1.5 STUB_MAIN_POLL (0x0809D4C2): MENU closes zoom picker first, then main popup."""
    a = ThumbAsm(VA_STUB_MENU_CLOSE_V16)
    a.push([4], lr=True)
    a.ldr_lit(0, SRAM_ZOOM_OPEN); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("eq", "close_main")
    a.bl(VA_HELPER_ZOOM_HIDE)
    a.pop([4], pc=True)
    a.label("close_main")
    a.bl(VA_V15_HELPER_HIDE)
    a.pop([4], pc=True)
    return a.build()


def build_stub_popup_hide_tail() -> tuple[bytes, int]:
    """Hooked from v1.5 HELPER_POPUP_HIDE (0x0809E05E): hide popup_bg AND any open zoom_bg."""
    a = ThumbAsm(VA_STUB_POPUP_HIDE_TAIL)
    a.push([4], lr=True)
    a.bl(FN_LV_OBJ_ADD_FLAG)            # original call: hide popup_bg
    a.ldr_lit(0, SRAM_ZOOM_OPEN); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("eq", "done")
    a.bl(VA_HELPER_ZOOM_HIDE)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_zoom_btn_click() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_ZOOM_BTN_CLICK)
    a.push([4], lr=True)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 4); a.bcc("ne", "done")    # LV_EVENT_SHORT_CLICKED == 4 (matches v1.5!)
    a.bl(VA_HELPER_ZOOM_OPEN)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_zoom_bg() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_ZOOM_BG)
    a.push([4, 5, 6], lr=True)
    a.mov(4, 0)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 4); a.bcc("ne", "done")    # LV_EVENT_SHORT_CLICKED == 4
    a.mov(0, 4); a.bl(FN_LV_EVT_TARGET); a.mov(5, 0)
    a.mov(0, 4); a.bl(FN_LV_EVT_CURR_TGT)
    a.cmp_reg(5, 0); a.bcc("ne", "done")    # only outside card
    a.bl(VA_HELPER_ZOOM_HIDE)
    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_cb_zoom_back() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_ZOOM_BACK)
    a.push([4], lr=True)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 4); a.bcc("ne", "done")    # LV_EVENT_SHORT_CLICKED == 4
    a.bl(VA_HELPER_ZOOM_HIDE)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_zoom_opt() -> tuple[bytes, int]:
    """Click handler for all 11 zoom option buttons: store choice, highlight, update btn, send 0xB2."""
    a = ThumbAsm(VA_CB_ZOOM_OPT)
    a.push([4, 5, 6, 7, 8], lr=True)
    a.mov(4, 0)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 4); a.bcc("ne", "done")    # LV_EVENT_SHORT_CLICKED == 4
    a.mov(0, 4); a.bl(FN_LV_EVT_TARGET)
    a.mov(5, 0)                             # r5 = target btn

    # Find idx (0..10) in zoom_opt_btns[0..10]
    a.ldr_lit(8, SRAM_ZOOM_OPT_BTNS)
    a.movs(6, 0)
    a.label("find_loop")
    a.ldr_reg_lsl2(0, 8, 6)
    a.cmp_reg(0, 5); a.bcc("eq", "found")
    a.adds_imm3(6, 6, 1)
    a.cmp_imm(6, 11); a.bcc("lo", "find_loop")
    a.b("done")

    a.label("found")
    # r6 = idx (0..10)
    a.ldr_lit(0, SRAM_POPUP_GRP); a.ldrb_imm(7, 0, 0)   # r7 = grp
    a.cmp_imm(7, 5); a.bcc("hs", "done")
    a.ldr_lit(0, SRAM_TX_GRP_ZOOM)
    a.strb_reg(6, 0, 7)                     # tx_grp_zoom[grp] = idx

    # Refresh orange highlight + Row 3 button text immediately
    a.bl(VA_HELPER_ZOOM_SYNC_HL)
    a.bl(VA_HELPER_POPUP_SYNC_ZOOM)

    # If idx != 0 (i.e. 1..10 -> 20..200mm), send 2.4G cmd 0xB2 to this group!
    a.cmp_imm(6, 0); a.bcc("eq", "done")
    a.subs_imm3(1, 6, 1)
    a.ldr_lit(0, ADDR_ZOOM_MM_LUT)
    a.ldrb_reg(2, 0, 1)                     # r2 = mm value (20..200)
    a.mov(0, 7)                             # r0 = grp
    a.movs(1, 0xB2)                         # r1 = 0xB2 (Zoom)
    a.bl(FN_RF_SEND_A9)

    a.label("done")
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_stub_rf_sync_zoom() -> tuple[bytes, int]:
    """
    Replaces stock 0x08019048..0x08019053 broadcast `0x50, 0xB2, [0x200009F7]`.
    Sends per-group `0xB2` ONLY for wireless groups whose `tx_grp_zoom[grp]` is 1..10.
    Groups at 0 (`--`) receive NO `0xB2` packet (uncontrolled by trigger).
    """
    a = ThumbAsm(VA_STUB_RF_SYNC_ZOOM)
    a.push([4, 5, 6, 7, 8], lr=True)
    a.ldr_lit(0, RAM_RF_GRP_CNT); a.ldrb_imm(4, 0, 0)   # r4 = wireless count (5 Canon / 4 Non-Canon)
    a.ldr_lit(0, RAM_START_RF);   a.ldrb_imm(5, 0, 0)   # r5 = start_rf (0 Canon / 1 Non-Canon)
    a.ldr_lit(7, SRAM_TX_GRP_ZOOM)
    a.ldr_lit(8, ADDR_ZOOM_MM_LUT)
    a.movs(6, 0)                                        # r6 = i (0..r4-1)
    a.label("loop")
    a.cmp_reg(6, 4); a.bcc("hs", "done")
    a.adds_reg(0, 5, 6)                                 # grp = start_rf + i
    a.cmp_imm(0, 5); a.bcc("hs", "next")
    a.ldrb_reg(1, 7, 0)                                 # z = tx_grp_zoom[grp]
    a.cmp_imm(1, 0); a.bcc("eq", "next")
    a.cmp_imm(1, 10); a.bcc("hi", "next")
    a.subs_imm3(1, 1, 1)
    a.ldrb_reg(2, 8, 1)                                 # mm = LUT[z-1]
    a.movs(1, 0xB2)
    a.bl(FN_RF_SEND_A9)                                 # RF_SEND_A9(grp, 0xB2, mm)
    a.movs(0, 0xC8); a.bl(FN_DELAY_US)                  # 200 us spacing
    a.label("next")
    a.adds_imm3(6, 6, 1)
    a.b("loop")
    a.label("done")
    a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


# ============================================================================
# Zone B: Global TX TCM Capture & Apply Routines
# ============================================================================

def build_stub_tcm_capture_rf() -> tuple[bytes, int]:
    """
    Hooked at 0x08029C1E (`bl #0x8022dbc` inside TX per-group 0xB9 TTL loop).
    Entry: r0 = grp (0..4), r1 = 0xB9, r2 = final 0xB9 byte sent to slave group.
    1) Immediately calls 0x08022DBC(r0, r1, r2) (zero RF latency impact!).
    2) Converts (brand, b9_val) -> M-power 0..0x5A (1/1..1/512):
         - Canon (1): clamp [0x70, 0xC0] -> ttl_idx = ((v - 0x70) * 10) >> 3
         - Sony  (2): ttl_idx = min((v * 10) / 12, 100)
         - Nikon/OM/Fuji/Leica (3/4/5/7): ttl_idx = min(v, 100)
         - m_pwr = min(100 - ttl_idx, 0x5A)
    3) Stores `tcm_grp_pwr[grp] = m_pwr` and sets `tcm_valid_mask |= (1 << grp)`.
    """
    a = ThumbAsm(VA_STUB_TCM_CAPTURE_RF)
    a.push([4, 5, 6], lr=True)
    a.mov(4, 0)                     # r4 = grp
    a.mov(5, 2)                     # r5 = b9_val
    a.bl(FN_RF_SEND_A9)             # original call FIRST!

    a.cmp_imm(4, 5); a.bcc("hs", "done")
    a.ldr_lit(0, RAM_BRAND); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 1); a.bcc("eq", "brand_canon")
    a.cmp_imm(0, 2); a.bcc("eq", "brand_sony")

    # Nikon / OM / Fuji / Leica: r5 is directly 0..100
    a.mov(0, 5)
    a.b("clamp_ttl")

    a.label("brand_canon")
    a.mov(0, 5)
    a.cmp_imm(0, 0x70); a.bcc("hs", "c_hi")
    a.movs(0, 0x70); a.b("c_calc")
    a.label("c_hi")
    a.cmp_imm(0, 0xC0); a.bcc("ls", "c_calc")
    a.movs(0, 0xC0)
    a.label("c_calc")
    a.subs_imm8(0, 0x70)            # 0..0x50 (0..80)
    a.movs(1, 10)
    a.mul_w(0, 0, 1)                # 0..800
    a.lsrs_imm(0, 0, 3)             # >> 3 -> 0..100
    a.b("clamp_ttl")

    a.label("brand_sony")
    a.mov(0, 5)
    a.movs(1, 10); a.mul_w(0, 0, 1)
    a.movs(1, 12); a.udiv(0, 0, 1)  # (v * 10) / 12

    a.label("clamp_ttl")
    a.cmp_imm(0, 100); a.bcc("ls", "to_mpwr")
    a.movs(0, 100)
    a.label("to_mpwr")
    a.rsb_imm(0, 0, 100)            # m_pwr = 100 - ttl_idx (0..100)
    a.cmp_imm(0, 0x5A); a.bcc("ls", "store")
    a.movs(0, 0x5A)                 # clamp to 1/512 (0x5A)

    a.label("store")
    a.ldr_lit(1, SRAM_TCM_GRP_PWR)
    a.strb_reg(0, 1, 4)             # tcm_grp_pwr[grp] = m_pwr
    a.ldr_lit(1, SRAM_TCM_VALID_MASK)
    a.ldrb_imm(2, 1, 0)
    a.movs(3, 1); a.lsls_reg(3, 4)
    a.orrs_reg(2, 3)
    a.strb_imm(2, 1, 0)             # tcm_valid_mask |= (1 << grp)

    a.label("done")
    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_stub_tcm_capture_local() -> tuple[bytes, int]:
    """
    Hooked at 0x08018A4E (`b.w #0x801f190`, shared exit of all 6 brand local flash functions).
    For Non-Canon TX mode when BAR 0 (`M` local flash) is in TTL mode:
    captures `[0x20000B90]` into `tcm_grp_pwr[0]` and sets `tcm_valid_mask |= 1`.
    Preserves ALL registers (r0..r3) before tail-jumping to 0x0801F190.
    """
    a = ThumbAsm(VA_STUB_TCM_CAPTURE_LOCAL)
    a.push([0, 1, 2, 3])
    a.ldr_lit(0, RAM_SYS_MODE); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 3); a.bcc("ne", "done")            # only TX mode
    a.ldr_lit(0, RAM_START_RF); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("eq", "done")            # only Non-Canon (BAR 0 == local M)
    a.ldr_lit(0, RAM_GRP_MODE); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 0); a.bcc("ne", "done")            # only when BAR 0 is in TTL (0)

    a.ldr_lit(0, RAM_LOCAL_TTL_CACHE); a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 100); a.bcc("ls", "sub_it")
    a.movs(0, 100)
    a.label("sub_it")
    a.rsb_imm(0, 0, 100)                            # m_pwr = 100 - ttl_idx
    a.cmp_imm(0, 0x5A); a.bcc("ls", "store")
    a.movs(0, 0x5A)
    a.label("store")
    a.ldr_lit(1, SRAM_TCM_GRP_PWR); a.strb_imm(0, 1, 0)
    a.ldr_lit(1, SRAM_TCM_VALID_MASK)
    a.ldrb_imm(2, 1, 0); a.movs(3, 1); a.orrs_reg(2, 3); a.strb_imm(2, 1, 0)

    a.label("done")
    a.pop([0, 1, 2, 3])
    a.b_w(FN_LOCAL_FLASH_EXIT)
    return a.build()


def build_stub_tcm_on_mode_switch() -> tuple[bytes, int]:
    """
    Hooked at BOTH Card Long-Press (`0x0802C5D4`) AND Slider Long-Press (`0x08025D6C`).
    Replaces `strb.w r1, [ip, r0]` (`mode[grp] = new_mode`).
    CRITICAL: Preserves ALL registers AND live APSR flags (used by `beq` right after hook)!
    When transitioning strictly `TTL (0) -> M (1)` (`r1 == 1`):
      - Checks Menu TCM switch (`RAM_CFG_TABLE[[RAM_TCM_CFG_IDX]] != 0`)
      - Checks `tcm_valid_mask & (1 << grp)` (retained across M->TTL->M per user spec!)
      - Writes `tcm_grp_pwr[grp]` to `RAM_GRP_MPWR[grp]` (snapped to 1/3-stop if `RAM_STEP_MODE!=0`)
    """
    a = ThumbAsm(VA_STUB_TCM_ON_MODE_SWITCH)
    a.strb_reg(1, 12, 0)            # exact original instruction: strb.w r1, [ip, r0]
    a.push([0, 1, 2, 3, 4], lr=True)
    a.mrs_apsr(4)                   # SAVE live APSR flags in r4!

    a.cmp_imm(1, 1); a.bcc("ne", "restore")         # only TTL (0) -> M (1)
    a.cmp_imm(0, 5); a.bcc("hs", "restore")         # safety bounds check

    # Check persistent Settings Menu TCM switch
    a.ldr_lit(2, RAM_TCM_CFG_IDX); a.ldrb_imm(2, 2, 0)
    a.ldr_lit(3, RAM_CFG_TABLE);   a.ldrb_reg(2, 3, 2)
    a.cmp_imm(2, 0); a.bcc("eq", "restore")

    # Check if this group has a valid metered TTL value (never clear valid bit!)
    a.ldr_lit(2, SRAM_TCM_VALID_MASK); a.ldrb_imm(2, 2, 0)
    a.movs(3, 1); a.lsls_reg(3, 0)
    a.tst_reg(2, 3); a.bcc("eq", "restore")

    # Load metered M power (0..0x5A)
    a.ldr_lit(2, SRAM_TCM_GRP_PWR); a.ldrb_reg(1, 2, 0)  # r1 = pwr

    # If 0.3-stop mode ([RAM_STEP_MODE] != 0), snap to nearest valid 1/3-stop step
    a.ldr_lit(2, RAM_STEP_MODE); a.ldrb_imm(2, 2, 0)
    a.cmp_imm(2, 0); a.bcc("eq", "write_pwr")

    # decade = pwr / 10; rem = pwr - decade * 10; pwr = decade*10 + SNAP_03[rem]
    a.movs(2, 10)
    a.udiv(3, 1, 2)                 # r3 = decade
    a.mul_w(3, 3, 2)                # r3 = decade * 10
    a.subs_reg(2, 1, 3)             # r2 = rem (0..9)
    a.ldr_lit(1, VA_SNAP_03_LUT)
    a.ldrb_reg(2, 1, 2)             # r2 = SNAP_03[rem] (0, 3, 7, or 10)
    a.adds_reg(1, 3, 2)             # r1 = snapped pwr
    a.cmp_imm(1, 0x5A); a.bcc("ls", "write_pwr")
    a.movs(1, 0x5A)

    a.label("write_pwr")
    a.ldr_lit(2, RAM_GRP_MPWR)
    a.strb_reg(1, 2, 0)             # 0x20000B05[grp] = pwr!

    a.label("restore")
    a.msr_apsr(4)                   # RESTORE live APSR flags!
    a.pop([0, 1, 2, 3, 4], pc=True)
    return a.build()


def build_stub_poll_v16_tail() -> tuple[bytes, int]:
    """
    Tail-hooked from v1.5 STUB_MAIN_POLL exits (0x0809D4B0 and 0x0809D4D8).
    Runs in the main LVGL loop (outside any event callback) so `lv_obj_del(zoom_bg)` is 100% safe!
    - Fast path (99.99% of ticks): checks `zoom_del_req == 0` -> immediately `b.w 0x080273D0`.
    - Slow path (1 tick after Zoom overlay hides): deletes `zoom_bg` + all 26 children via
      `lv_obj_del(0x0804C1F8)`, returning ~6.0 KB to the 64 KB CCM TLSF heap so subsequent
      `TX -> Single/RX/Menu` screen transitions never OOM!
    """
    a = ThumbAsm(VA_STUB_POLL_V16_TAIL)
    a.ldr_lit(0, SRAM_ZOOM_DEL_REQ)
    a.ldrb_imm(1, 0, 0)
    a.cmp_imm(1, 0)
    a.bcc_w("eq", FN_MAIN_POLL_ORIG)    # fast exit when nothing to delete!

    a.push([4], lr=True)
    a.movs(1, 0); a.strb_imm(1, 0, 0)   # zoom_del_req = 0
    a.ldr_lit(4, SRAM_V16_BASE)
    a.ldrb_imm(0, 4, 0)                 # if user re-opened zoom before tick, skip delete!
    a.cmp_imm(0, 0); a.bcc("ne", "done")

    a.ldr_imm(0, 4, 0x14)               # zoom_bg
    a.cmp_imm(0, 0); a.bcc("eq", "clear_ptrs")
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc("eq", "clear_ptrs")
    a.ldr_imm(0, 4, 0x14)
    a.bl(FN_LV_OBJ_DEL)                 # frees zoom_bg + card + back + title + 11 buttons & labels!

    a.label("clear_ptrs")
    a.movs(0, 0)
    a.str_imm(0, 4, 0x14)               # zoom_bg = 0
    a.str_imm(0, 4, 0x18)               # zoom_card = 0
    a.str_imm(0, 4, 0x1C)               # zoom_back_btn = 0
    a.str_imm(0, 4, 0x20)               # zoom_title_lbl = 0

    a.label("done")
    a.pop([4], lr=True)
    a.b_w(FN_MAIN_POLL_ORIG)
    return a.build()


# ============================================================================
# Patch Engine
# ============================================================================

class Patcher:
    def __init__(self, buf: bytearray):
        self.buf = buf
        self.records = []
        self.claimed = []

    def _claim(self, off: int, length: int, desc: str):
        end = off + length
        for s, e, prev in self.claimed:
            if not (end <= s or off >= e):
                raise RuntimeError(f"OVERLAP 0x{off:06x}..0x{end:06x} ({desc}) vs 0x{s:06x}..0x{e:06x} ({prev})")
        self.claimed.append((off, end, desc))

    def patch_code(self, addr: int, old_hex: str, new_bytes: bytes, desc: str, expect_asm: str = None):
        off = addr - FLASH_BASE
        old_bytes = bytes.fromhex(old_hex)
        assert len(old_bytes) == len(new_bytes), f"Len mismatch at 0x{addr:08x}: {len(old_bytes)} vs {len(new_bytes)}"
        actual = bytes(self.buf[off:off + len(old_bytes)])
        assert actual == old_bytes, f"Orig mismatch at 0x{addr:08x} ({desc}): exp {old_bytes.hex()}, got {actual.hex()}"
        self._claim(off, len(new_bytes), desc)
        old_asm = dis_verify(old_bytes, addr)
        new_asm = dis_verify(new_bytes, addr)
        if expect_asm:
            assert expect_asm in new_asm, f"Disasm mismatch at 0x{addr:08x}: '{expect_asm}' not in '{new_asm}'"
        self.buf[off:off + len(new_bytes)] = new_bytes
        self.records.append((addr, off, len(new_bytes), old_asm, new_asm, desc))

    def patch_word(self, addr: int, old_val: int, new_val: int, desc: str):
        off = addr - FLASH_BASE
        actual = struct.unpack_from("<I", self.buf, off)[0]
        assert actual == old_val, f"Word mismatch at 0x{addr:08x}: exp 0x{old_val:08x}, got 0x{actual:08x}"
        self._claim(off, 4, desc)
        struct.pack_into("<I", self.buf, off, new_val)
        self.records.append((addr, off, 4, f".word 0x{old_val:08x}", f".word 0x{new_val:08x}", desc))

    def write_free_data(self, addr: int, data: bytes, desc: str):
        off = addr - FLASH_BASE
        assert bytes(self.buf[off:off + len(data)]) == b"\xFF" * len(data), f"Not 0xFF at 0x{addr:08x} ({desc})"
        self._claim(off, len(data), desc)
        self.buf[off:off + len(data)] = data
        self.records.append((addr, off, len(data), "<0xFF>", f"<data {len(data)}B>", desc))

    def write_free_code(self, addr: int, built: tuple[bytes, int], desc: str):
        data, code_len = built
        off = addr - FLASH_BASE
        assert bytes(self.buf[off:off + len(data)]) == b"\xFF" * len(data), f"Not 0xFF at 0x{addr:08x} ({desc})"
        self._claim(off, len(data), desc)
        asm = dis_verify(data, addr, code_len)
        self.buf[off:off + len(data)] = data
        self.records.append((addr, off, len(data), "<0xFF>", asm, desc))


def main():
    assert os.path.exists(SRC_ORIG_BIN), f"Missing {SRC_ORIG_BIN}"
    assert os.path.exists(SRC_V15_BIN), f"Missing {SRC_V15_BIN}"

    orig = open(SRC_ORIG_BIN, "rb").read()
    v15  = open(SRC_V15_BIN, "rb").read()
    assert len(orig) == TOTAL_SIZE and len(v15) == TOTAL_SIZE
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5
    assert hashlib.md5(v15[:BODY_SIZE]).hexdigest()  == V15_BODY_MD5

    buf = bytearray(v15)
    p = Patcher(buf)

    # 1. Extend boot SRAM zero-clear end (0x2001FF00 -> 0x2001FF20)
    p.patch_word(0x0809D11C, 0x2001FF00, SRAM_CLEAR_END_V16,
                 "[V16] Boot zero-clear end 0x2001FF00 -> 0x2001FF20 (covers v1.6 SRAM)")

    # 2. Write static strings, 0.3-stop snap LUT, 11 zoom option strings, and custom 4bpp font
    p.write_free_data(VA_STR_ZOOM_CN,       "变焦\0".encode("utf-8"),    "[V16] Str '变焦'")
    p.write_free_data(VA_STR_ZOOM_EN,       b"Zoom\0",                   "[V16] Str 'Zoom'")
    p.write_free_data(VA_STR_ZOOM_TITLE_CN, "%c 变焦\0".encode("utf-8"), "[V16] Str '%c 变焦'")
    p.write_free_data(VA_STR_ZOOM_TITLE_EN, b"%c Zoom\0",                "[V16] Str '%c Zoom'")
    p.write_free_data(VA_SNAP_03_LUT, bytes([0, 0, 3, 3, 3, 7, 7, 7, 7, 10]), "[V16] 0.3-stop snap LUT")

    opt_labels = ["--", "20mm", "24mm", "28mm", "35mm", "50mm", "70mm", "80mm", "105mm", "135mm", "200mm"]
    opt_blob = bytearray()
    for s in opt_labels:
        eb = s.encode("ascii") + b"\x00"
        assert len(eb) <= 8
        opt_blob.extend(eb.ljust(8, b"\x00"))
    p.write_free_data(VA_ZOOM_OPT_STRS, bytes(opt_blob), "[V16] 11x8B Zoom option strings")

    font_blob = build_custom_zoom_font(VA_FONT_ZOOM_CN)
    assert VA_FONT_ZOOM_CN + len(font_blob) <= VA_STUB_ZOOM_INIT_TAIL, (
        f"Font blob {len(font_blob)}B overlaps STUB_ZOOM_INIT_TAIL!"
    )
    p.write_free_data(VA_FONT_ZOOM_CN, font_blob, f"[V16] Custom 4bpp lv_font_t ('变','焦' + fallback 0x0806FFD0)")

    # 3. Write all v1.6 code stubs into free Flash
    p.write_free_code(VA_STUB_ZOOM_INIT_TAIL,       build_stub_zoom_init_tail(),       "[V16] STUB_ZOOM_INIT_TAIL (Row 3 btn only)")
    p.write_free_code(VA_HELPER_ZOOM_BUILD_OVERLAY, build_helper_zoom_build_overlay(), "[V16] HELPER_ZOOM_BUILD_OVERLAY (lazy build)")
    p.write_free_code(VA_HELPER_POPUP_SYNC_ZOOM,    build_helper_popup_sync_zoom(),    "[V16] HELPER_POPUP_SYNC_ZOOM")
    p.write_free_code(VA_HELPER_POPUP_SYNC_ALL,     build_helper_popup_sync_all(),     "[V16] HELPER_POPUP_SYNC_ALL")
    p.write_free_code(VA_HELPER_ZOOM_SYNC_HL,       build_helper_zoom_sync_hl(),       "[V16] HELPER_ZOOM_SYNC_HL")
    p.write_free_code(VA_HELPER_ZOOM_OPEN,          build_helper_zoom_open(),          "[V16] HELPER_ZOOM_OPEN")
    p.write_free_code(VA_HELPER_ZOOM_HIDE,          build_helper_zoom_hide(),          "[V16] HELPER_ZOOM_HIDE")
    p.write_free_code(VA_STUB_MENU_CLOSE_V16,       build_stub_menu_close_v16(),       "[V16] STUB_MENU_CLOSE_V16")
    p.write_free_code(VA_STUB_POPUP_HIDE_TAIL,      build_stub_popup_hide_tail(),      "[V16] STUB_POPUP_HIDE_TAIL")
    p.write_free_code(VA_CB_ZOOM_BTN_CLICK,         build_cb_zoom_btn_click(),         "[V16] CB_ZOOM_BTN_CLICK")
    p.write_free_code(VA_CB_ZOOM_BG,                build_cb_zoom_bg(),                "[V16] CB_ZOOM_BG")
    p.write_free_code(VA_CB_ZOOM_BACK,              build_cb_zoom_back(),              "[V16] CB_ZOOM_BACK")
    p.write_free_code(VA_CB_ZOOM_OPT,               build_cb_zoom_opt(),               "[V16] CB_ZOOM_OPT")
    p.write_free_code(VA_STUB_RF_SYNC_ZOOM,         build_stub_rf_sync_zoom(),         "[V16] STUB_RF_SYNC_ZOOM")

    p.write_free_code(VA_STUB_TCM_CAPTURE_RF,       build_stub_tcm_capture_rf(),       "[V16] STUB_TCM_CAPTURE_RF")
    p.write_free_code(VA_STUB_TCM_CAPTURE_LOCAL,    build_stub_tcm_capture_local(),    "[V16] STUB_TCM_CAPTURE_LOCAL")
    p.write_free_code(VA_STUB_TCM_ON_MODE_SWITCH,   build_stub_tcm_on_mode_switch(),   "[V16] STUB_TCM_ON_MODE_SWITCH")
    p.write_free_code(VA_STUB_POLL_V16_TAIL,        build_stub_poll_v16_tail(),        "[V16] STUB_POLL_V16_TAIL (deferred lv_obj_del)")

    # 4. Install Zoom UI & Sync Hooks (6 in v1.5 stubs + 1 in stock 0x08019048)
    p.patch_code(
        0x0809DE2A, "05b0f0bd",
        enc_t32_b(0x0809DE2A, VA_STUB_ZOOM_INIT_TAIL),
        "[V16] Hook v1.5 STUB_POPUP_INIT tail -> create Row 3 Zoom btn only (lazy overlay)",
        expect_asm=f"b.w #0x{VA_STUB_ZOOM_INIT_TAIL:x}"
    )
    p.patch_code(
        0x0809DFFC, "fff750ff",
        enc_t32_bl(0x0809DFFC, VA_HELPER_POPUP_SYNC_ALL),
        "[V16] Hook v1.5 HELPER_POPUP_OPEN -> sync switch/slider + Row 3 Zoom btn",
        expect_asm=f"bl #0x{VA_HELPER_POPUP_SYNC_ALL:x}"
    )
    p.patch_code(
        0x0809D4C2, "00f0bdfd",
        enc_t32_bl(0x0809D4C2, VA_STUB_MENU_CLOSE_V16),
        "[V16] Hook v1.5 STUB_MAIN_POLL MENU close -> close Zoom overlay first",
        expect_asm=f"bl #0x{VA_STUB_MENU_CLOSE_V16:x}"
    )
    p.patch_code(
        0x0809D4B0, "89f78ebf",
        enc_t32_b(0x0809D4B0, VA_STUB_POLL_V16_TAIL),
        "[V16] Hook v1.5 STUB_MAIN_POLL fast exit -> deferred lv_obj_del(zoom_bg)",
        expect_asm=f"b.w #0x{VA_STUB_POLL_V16_TAIL:x}"
    )
    p.patch_code(
        0x0809D4D8, "89f77abf",
        enc_t32_b(0x0809D4D8, VA_STUB_POLL_V16_TAIL),
        "[V16] Hook v1.5 STUB_MAIN_POLL slow exit -> deferred lv_obj_del(zoom_bg)",
        expect_asm=f"b.w #0x{VA_STUB_POLL_V16_TAIL:x}"
    )
    p.patch_code(
        0x0809E05E, "adf798fb",
        enc_t32_bl(0x0809E05E, VA_STUB_POPUP_HIDE_TAIL),
        "[V16] Hook v1.5 HELPER_POPUP_HIDE -> also hide Zoom overlay if open",
        expect_asm=f"bl #0x{VA_STUB_POPUP_HIDE_TAIL:x}"
    )
    p.patch_code(
        0x08019048, "1048b2210278502009f0b4fe",
        enc_t32_bl(0x08019048, VA_STUB_RF_SYNC_ZOOM) + bytes.fromhex("00bf00bf00bf00bf"),
        "[V16] Hook stock 0x08019048 -> per-group 0xB2 Zoom sync (skip '--' groups!)",
        expect_asm=f"bl #0x{VA_STUB_RF_SYNC_ZOOM:x}"
    )

    # 5. Install Global TX TCM Hooks (4 sites in stock firmware)
    p.patch_code(
        0x08029C1E, "f9f7cdf8",
        enc_t32_bl(0x08029C1E, VA_STUB_TCM_CAPTURE_RF),
        "[V16] Hook TX per-group 0xB9 RF send -> capture metered TTL power",
        expect_asm=f"bl #0x{VA_STUB_TCM_CAPTURE_RF:x}"
    )
    p.patch_code(
        0x08018A4E, "06f09fbb",
        enc_t32_b(0x08018A4E, VA_STUB_TCM_CAPTURE_LOCAL),
        "[V16] Hook local flash shared exit -> capture Non-Canon BAR 0 M-group TTL",
        expect_asm=f"b.w #0x{VA_STUB_TCM_CAPTURE_LOCAL:x}"
    )
    p.patch_code(
        0x0802C5D4, "0cf80010",
        enc_t32_bl(0x0802C5D4, VA_STUB_TCM_ON_MODE_SWITCH),
        "[V16] Hook Card Long-Press mode store -> apply TX TCM on TTL->M",
        expect_asm=f"bl #0x{VA_STUB_TCM_ON_MODE_SWITCH:x}"
    )
    p.patch_code(
        0x08025D6C, "0cf80010",
        enc_t32_bl(0x08025D6C, VA_STUB_TCM_ON_MODE_SWITCH),
        "[V16] Hook Slider Long-Press mode store -> apply TX TCM on TTL->M",
        expect_asm=f"bl #0x{VA_STUB_TCM_ON_MODE_SWITCH:x}"
    )

    # Recompute 16-byte Body MD5
    body_md5 = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5
    full_md5 = hashlib.md5(buf).hexdigest()

    # Safety assertions
    assert len(buf) == TOTAL_SIZE
    assert bytes(buf[:0x280]) == orig[:0x280], "Vector table modified!"
    assert bytes(buf[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]) == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "IGBT LUT modified!"
    assert bytes(buf[0x0A0000:BODY_SIZE]) == v15[0x0A0000:BODY_SIZE], "X5 sub-firmwares must be 0 bytes changed vs v1.5!"
    assert bytes(buf[BODY_SIZE + 16:]) == orig[BODY_SIZE + 16:], "Trailer metadata/magic modified!"
    assert hashlib.md5(buf[:BODY_SIZE]).digest() == bytes(buf[BODY_SIZE:BODY_SIZE + 16])

    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_v15  = sum(1 for a, b in zip(v15[:BODY_SIZE],  buf[:BODY_SIZE]) if a != b)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    lines = [
        "Godox iT32 V1.18 Beta Firmware Report — v1.6 (Remote Zoom Picker + Global TX TCM)",
        "=" * 78,
        f"Base release : releases/v1.5/iT32_V1.18.bin (Body MD5 {V15_BODY_MD5})",
        f"Output file  : releases/v1.6/iT32_V1.18.bin",
        f"Body MD5     : {body_md5.hex()}",
        f"Full MD5     : {full_md5}",
        f"Diff vs orig : {diff_vs_orig} body bytes",
        f"Diff vs v1.5 : +{diff_vs_v15} body bytes (0 B in X5 sub-firmwares)",
        f"Custom font  : VA 0x{VA_FONT_ZOOM_CN:08x} ({len(font_blob)} B, '变'+'焦' 4bpp, fallback=0x0806FFD0)",
        f"SRAM v1.6    : 0x{SRAM_V16_BASE:08x}..0x{SRAM_ZOOM_DEL_REQ:08x} (cleared to 0x{SRAM_CLEAR_END_V16:08x})",
        "",
        f"Patch Records ({len(p.records)} total):",
        "-" * 78,
    ]
    for addr, off, sz, oasm, nasm, desc in p.records:
        lines.append(f"0x{addr:08x} (file 0x{off:06x}, {sz:4d}B) | {desc}")
        if sz <= 16:
            lines.append(f"    OLD: {oasm}")
            lines.append(f"    NEW: {nasm}")
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print(f"[OK] Built {OUT_BIN}")
    print(f"     Body MD5     : {body_md5.hex()}")
    print(f"     Full MD5     : {full_md5}")
    print(f"     Diff vs orig : {diff_vs_orig} B (vs v1.5: +{diff_vs_v15} B, X5 diff: 0 B)")
    print(f"     Custom font  : {len(font_blob)} B at 0x{VA_FONT_ZOOM_CN:08x}")
    print(f"[OK] Report       : {REPORT_PATH}")


if __name__ == "__main__":
    main()
