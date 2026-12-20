#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v1.9:
  Builds cleanly on top of read-only `releases/v1.8.2/iT32_V1.18.bin`
  and outputs ONLY to `beta/v1.9_preset/iT32_V1.18.bin`.

  Features delivered in v1.9 (all 7 X5 sub-firmwares 0 B modified, boot SRAM ceiling 0x2001FF78 unchanged):
    1) Bottom-Edge Touch Swallowing Fix:
       - Tightens bottom drawer swipe-up strip from 34px (`y >= 138`) to 20px (`y >= 152`).
       - Switches `mode_tx_bottom (0x81)` to non-blocking pass-through (`pass_orig`) so taps/long-presses
         near the bottom edge work 100% reliably; on upward drag (`up_dy >= 10 && up_dy >= abs_dx`),
         calls `lv_indev_reset(indev, NULL)` before opening the live finger-following drawer.
       - Passes all touches through when Preset Manager (`preset_open == 1`) is open.

    2) TX Modeling Lamp Power-Off Persistence (On/Off + Brightness 0..10):
       - Stores `SRAM_TX_MOD_LAMP[0..4]` (5b) + `SRAM_TX_MOD_BRIGHT[0..4]` (20b) = 25 bits in v1.8.2's
         `SRAM_EXT_EEPROM_BUF` (bits 0..24 of the 111-bit native EEPROM extension pool).
       - Hooks all 3 v1.5 modlamp RF calls (`0x0809D62A`, `0x0809E134`, `0x0809E1D0`) to set native
         EEPROM dirty flag `[0x2000081C + 4] = 1`. Does NOT auto-send RF on boot.

    3) 6-Preset Full-Parameter Manager (`预设1..预设6` + `存入` / `清除` / `应用` + Top-Left Back):
       - Opened by tapping bottom-left `"预设"` button (`142x64 px`) in the Global Drawer.
       - Saves & restores ALL 8 parameters for ALL 5 groups (A-E / M-D):
         Mode, M Power, TTL FEC (cross-brand table index 0..18), Zoom, Custom CN Alias,
         Min-Power Limit, Modeling Lamp On/Off, and Modeling Lamp Brightness!
       - Persisted in dedicated 208 B Preset Flash Zone (`0x0800BF30..0x0800BFFF`) inside Sector 2
         (reduces stock wear-leveling from 25 slots to 23 slots; hooks `0x08017D68` Sector 2 erase
         so stock EEPROM erases always preserve & rewrite the 128 B preset block!).
       - Lazy-loaded + deferred `lv_obj_del` + single selector `selector=0` + `SRAM_SHARED_OPT_BTNS[12]`
         => 0 B extra CCM at `Single->TX`, 0 B CCM leak across repeated open/close cycles!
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
SRC_V182_BIN = os.path.join(ROOT, "releases", "v1.8.2", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v1.9_preset")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V182_BODY_MD5 = "84e11959a67dd89102bc5de089573a3e"
V182_FULL_MD5 = "dc075d436201ad35a551cd7a86522fce"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# ---- Dedicated Preset Flash Zone (inside proven Sector 2 0x0800B800..0x0800BFFF) ----
FLASH_PRESET_BASE = 0x0800BF30  # 128 B (32 words): +0 magic 0x50525331, +4..+123 6x20B slots, +124 valid_mask
PRESET_MAGIC      = 0x50525331  # "PRS1"

# ---- Reclaimed SRAM (from v1.8.2, boot clear ceiling 0x2001FF78 UNCHANGED!) ----
SRAM_SHARED_OPT_BTNS = 0x2001FF24  # [0..5] slot_btns, [6..11] slot_lbls (48 B)
SRAM_EXT_EEPROM_BUF  = 0x2001FEDC  # 16 B (111-bit native EEPROM ext pool; bits 0..24 = TX modlamp!)
SRAM_PRESET_BASE     = 0x2001FC24  # 28 B block (0x2001FC24..0x2001FC3F):
#   +0x00 u8 preset_open
#   +0x01 u8 preset_del_req
#   +0x02 u8 preset_sel (0xFF=none, 0..5)
#   +0x03 u8 preset_flash_btn (0=idle, 1..3=act btn flashing)
#   +0x04 u32 preset_flash_tick
#   +0x08 lv_obj_t* preset_bg
#   +0x0C lv_obj_t* preset_back_btn
#   +0x10 lv_obj_t* preset_act_btns[3] (+0x10, +0x14, +0x18)
SRAM_PRESET_ACT_LBLS = 0x2001FEEC  # 12 B inside Block B (0x2001FEEC..0x2001FEF7): lv_obj_t*[3]

# ---- Existing RAM / Firmware Symbols ----
RAM_BRAND            = 0x200000BC
RAM_FEC_TABLE        = 0x200000DE  # 19 bytes: valid TTL FEC values (-3.0..+3.0)
RAM_EEPROM_MGR       = 0x2000081C  # +2 slot_idx, +4 dirty_save_flag
RAM_GRP_EN_MASK      = 0x200009FA  # bits 0..4
RAM_LOCAL_MOD_ON     = 0x20000AE8
RAM_LOCAL_MOD_BRIGHT = 0x20000AE9
RAM_GRP_MODE         = 0x20000AFA  # u8[5]: 0=TTL, 1=M, 2=OFF
RAM_GRP_M_PWR        = 0x20000B05  # u8[5]: 0..0x5A
RAM_GRP_TTL_FEC      = 0x20000B26  # u8[5]
RAM_GRP_EN           = 0x20000B3C  # u8[5]: 0/1
RAM_UI_MGR           = 0x20000BDC  # +0x78 tx_scr
RAM_TICK_MS          = 0x20001104
RAM_INDEV_TOUCH      = 0x2000104C
RAM_LOCAL_MOD_SYNC   = 0x2000152C + 0x11

SRAM_GRP_MIN_IDX     = 0x2001FE64  # u8[5] (0=1/512, 1=1/256, 2=1/128)
SRAM_TX_MOD_LAMP     = 0x2001FE88  # u8[5] (0/1)
SRAM_TX_MOD_BRIGHT   = 0x2001FEA4  # u8[5] (0=default 5, 1..10)
SRAM_TX_GRP_ZOOM     = 0x2001FEBA  # u8[5] (0='--', 1..10=20..200mm)
SRAM_V17_GRP_ALIAS   = 0x2001FF0C  # u8[5] (0..11)
SRAM_ALL_STEPS       = 0x2001FF5B  # i8

FN_FLASH_ERASE_SEC2  = 0x08017D68
FN_FLASH_LOCK        = 0x08019DA8
FN_FLASH_PROGRAM     = 0x08019DBC  # HAL_FLASH_Program(TypeProgram=2, Addr, DataLo, DataHi=0)
FN_FLASH_UNLOCK      = 0x08019E80
FN_EEPROM_WRITE_SLOT = 0x0802A204  # write_eeprom_slot(slot_idx)
FN_RF_SEND_A9        = 0x08022DBC  # rf_send(grp, cmd, val)
FN_TX_BAR_REDRAW     = 0x08024FD0
FN_MAIN_POLL_ORIG    = 0x080273D0
FN_TX_SYNC_STATE     = 0x0802C684
FN_LV_COLOR_HEX      = 0x08042A7C
FN_LV_COLOR_WHITE    = 0x08042868  # check: actually 0x08042A7C(0xFFFFFF) is safer!
FN_LV_GRP_REM_OBJ    = 0x0804860C
FN_INDEV_PROC_PRESS  = 0x0803F498
FN_LV_INDEV_RESET    = 0x08049B54
FN_LV_LABEL_SET_TEXT = 0x0804AB8C
FN_LV_OBJ_ADD_EVT    = 0x0804B6F0
FN_LV_OBJ_ALIGN      = 0x0804B8CA
FN_LV_OBJ_CLR_FLAG   = 0x0804C0BE
FN_LV_OBJ_CREATE     = 0x0804C1E0
FN_LV_OBJ_DEL        = 0x0804C1F8
FN_LV_OBJ_SET_SIZE   = 0x0804FAE0
FN_LV_SET_BG_COLOR   = 0x0804FDC8
FN_LV_SET_BG_OPA     = 0x0804FDE0
FN_LV_SET_BORDER_W   = 0x0804FE0C
FN_LV_SET_BORDER_COL = 0x0804FDEA
FN_LV_SET_BORDER_OPA = 0x0804FE02
FN_LV_SET_PAD_ALL    = 0x0804FE82
FN_LV_SET_RADIUS     = 0x0804FED8
FN_LV_SET_TEXT_COL   = 0x0804FEEC
FN_LV_EVT_GET_CODE   = 0x08047854
FN_LV_EVT_GET_TARGET = 0x0804785C
FN_UI_CREATE_LABEL   = 0x0805745C
FN_TX_SLIDER_REFRESH = 0x08059290
VA_FONT_STOCK_24     = 0x0806FFD0
VA_FONT_ICON_BACK    = 0x08087910
VA_ZOOM_MM_TBL       = 0x08062276  # u8[10] = [20,24,28,35,50,70,80,105,135,200]

# Existing patch helpers
VA_V15_STR_ICON_BACK         = 0x0809DBF0
VA_V17_HELPER_SYNC_GRP_LABEL = 0x080A0C00
VA_V18_HELPER_DRAWER_OPEN    = 0x080A30A0
VA_V18_HELPER_DRAWER_UPD_VAL = 0x080A2870  # VA_HELPER_DRAWER_SYNC_VAL in v1.8!
VA_V18_STUB_TOUCH_PRESS      = 0x080A3210
VA_V18_STUB_MENU_CLOSE       = 0x080A3760
VA_V18_HELPER_GET_MIN_PWR    = 0x080A4500
VA_V181_STUB_BAR_PRE_CLEAR   = 0x080A5200
VA_V182_STUB_EXT_PACK        = 0x080A5260
VA_V182_STUB_EXT_UNPACK      = 0x080A52E0

# ---- New v1.9 Flash Layout (starting at 0x080A5420 inside verified 0xFF free Flash) ----
VA_STR_PRESET_TITLE   = 0x080A5420  # "预设\0" (8B)
VA_STR_PRESET_SLOTS   = 0x080A5428  # 6 x 8B: "预设1\0" .. "预设6\0" (48B -> ends 0x080A5457)
VA_STR_ACT_SAVE       = 0x080A5458  # "存入\0" (8B)
VA_STR_ACT_CLEAR      = 0x080A5460  # "清除\0" (8B)
VA_STR_ACT_APPLY      = 0x080A5468  # "应用\0" (8B)
VA_FONT_PRESET_20     = 0x080A5480  # 7 missing CN glyphs (预存入清除应用), fallback=0x0806FFD0 (~1.2 KB)

VA_STUB_V19_EEPROM_PACK       = 0x080A5B00
VA_STUB_V19_EEPROM_UNPACK     = 0x080A5B60
VA_STUB_RF_SEND_AND_SAVE      = 0x080A5BC0
VA_STUB_ERASE_PRESERVE        = 0x080A5BE0
VA_HELPER_PRESET_COMMIT       = 0x080A5C60
VA_STUB_TOUCH_PRESS_V19       = 0x080A5D00
VA_STUB_DRAWER_OPEN_RESET     = 0x080A5D30
VA_STUB_BAR_PRE_CLEAR_V19     = 0x080A5D60
VA_STUB_DRAWER_PRESET_INIT    = 0x080A5D90
VA_STUB_MENU_CLOSE_V19        = 0x080A5E20
VA_STUB_POLL_V19_TAIL         = 0x080A5E60
VA_HELPER_PRESET_SYNC_UI      = 0x080A5F20
VA_HELPER_PRESET_BUILD        = 0x080A61C0
VA_HELPER_PRESET_HIDE         = 0x080A6500
VA_HELPER_PRESET_SAVE         = 0x080A6540
VA_HELPER_PRESET_CLEAR        = 0x080A66A0
VA_HELPER_PRESET_APPLY        = 0x080A6720
VA_CB_DRAWER_PRESET_OPEN      = 0x080A69A0
VA_CB_PRESET_BACK             = 0x080A69E0
VA_CB_PRESET_SLOT             = 0x080A6A10
VA_CB_PRESET_ACT              = 0x080A6A70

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

    def bics_reg(self, rd: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7
        self.h(0x4380 | (rm << 3) | rd)

    def tst_reg(self, rn: int, rm: int):
        assert 0 <= rn <= 7 and 0 <= rm <= 7
        self.h(0x4200 | (rm << 3) | rn)


def enc_bl(pc: int, target: int) -> bytes:
    return v18p.enc_t32_bl(pc, target)


def enc_bw(pc: int, target: int) -> bytes:
    return v18p.enc_t32_b(pc, target)


def build_v19_eeprom_pack() -> bytes:
    """Packs TX modlamp on/off (bits 0..4) + bright (bits 5..24) into SRAM_EXT_EEPROM_BUF, then calls v1.8.2 pack."""
    a = ThumbAsm(VA_STUB_V19_EEPROM_PACK)
    a.push([4, 5, 6, 7], lr=False)  # push {r4-r7} (16B) -> keep lr! wait: use push {r4-r7, lr} (20B) -> push {r3-r7, lr} (24B aligned!)
    a = ThumbAsm(VA_STUB_V19_EEPROM_PACK)
    a.push([3, 4, 5, 6, 7], lr=True)  # 6 regs = 24B (8B aligned)
    a.mov(4, 0)                       # save r0 (eeprom_buf)
    # Build 25-bit word in r5: bits 0..4 = mod_on[0..4], bits 5..24 = mod_bright[0..4] (4b each)
    a.ldr_lit(6, SRAM_TX_MOD_LAMP)
    a.ldr_lit(7, SRAM_TX_MOD_BRIGHT)
    a.movs(5, 0)                      # r5 = 0
    a.movs(3, 0)                      # i = 0
    a.label("loop")
    a.ldrb_reg(0, 6, 3)               # mod_on[i]
    a.and_imm(0, 0, 1)
    a.lsls_reg(0, 3)                  # (mod_on[i] & 1) << i
    a.orrs_reg(5, 0)
    a.ldrb_reg(0, 7, 3)               # mod_bright[i]
    a.and_imm(0, 0, 0x0F)
    a.lsls_imm(1, 3, 2)               # i * 4
    a.adds_imm3(1, 1, 5)              # 5 + i*4
    a.lsls_reg(0, 1)
    a.orrs_reg(5, 0)
    a.adds_imm8(3, 1)
    a.cmp_imm(3, 5)
    a.bcc("loop", "lo")
    # Preserve bits 25..31 of SRAM_EXT_EEPROM_BUF[0..3], write low 25 bits
    a.ldr_lit(6, SRAM_EXT_EEPROM_BUF)
    a.ldr_imm(0, 6, 0)
    a.lsrs_imm(0, 0, 25)
    a.lsls_imm(0, 0, 25)
    a.orrs_reg(0, 5)
    a.str_imm(0, 6, 0)
    a.mov(0, 4)
    a.bl(VA_V182_STUB_EXT_PACK)
    a.pop([3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_v19_eeprom_unpack() -> bytes:
    """Calls v1.8.2 unpack, then extracts TX modlamp on/off (bits 0..4) + bright (bits 5..24)."""
    a = ThumbAsm(VA_STUB_V19_EEPROM_UNPACK)
    a.push([3, 4, 5, 6, 7], lr=True)
    a.bl(VA_V182_STUB_EXT_UNPACK)
    a.ldr_lit(4, SRAM_EXT_EEPROM_BUF)
    a.ldr_imm(5, 4, 0)                # r5 = low 32 bits of ext_buf
    a.ldr_lit(6, SRAM_TX_MOD_LAMP)
    a.ldr_lit(7, SRAM_TX_MOD_BRIGHT)
    a.movs(3, 0)
    a.label("loop")
    a.mov(0, 5)
    a.lsrs_reg(0, 3)
    a.and_imm(0, 0, 1)
    a.strb_reg(0, 6, 3)               # mod_on[i]
    a.lsls_imm(1, 3, 2)
    a.adds_imm3(1, 1, 5)
    a.mov(0, 5)
    a.lsrs_reg(0, 1)
    a.and_imm(0, 0, 0x0F)
    a.cmp_imm(0, 10)
    a.bcc("ok_b", "ls")
    a.movs(0, 0)
    a.label("ok_b")
    a.strb_reg(0, 7, 3)               # mod_bright[i]
    a.adds_imm8(3, 1)
    a.cmp_imm(3, 5)
    a.bcc("loop", "lo")
    a.pop([3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_rf_send_and_save() -> bytes:
    """Sets [0x2000081C + 4] = 1 (EEPROM dirty flag) while preserving r0..r2, then tail-calls FN_RF_SEND_A9."""
    a = ThumbAsm(VA_STUB_RF_SEND_AND_SAVE)
    a.ldr_lit(3, RAM_EEPROM_MGR)
    a.movs(12, 1) if False else None
    a.push([0, 1], lr=False)
    a.movs(0, 1)
    a.strb_imm(0, 3, 4)
    a.pop([0, 1], pc=False)
    a.b_w(FN_RF_SEND_A9)
    return a.build()[0]


def build_erase_preserve_presets() -> bytes:
    """
    Replaces direct calls to FN_FLASH_ERASE_SEC2 (0x08017D68):
      1) Copies 128 B from FLASH_PRESET_BASE (0x0800BF30) onto stack.
      2) Calls stock FN_FLASH_ERASE_SEC2 (0x08017D68).
      3) If magic == 0x50525331, unlocks Flash and writes all 32 words back to 0x0800BF30 under cpsid i.
    """
    a = ThumbAsm(VA_STUB_ERASE_PRESERVE)
    a.push([4, 5, 6, 7], lr=True)     # 20B -> push {r3-r7, lr} = 24B (8B aligned)
    a = ThumbAsm(VA_STUB_ERASE_PRESERVE)
    a.push([3, 4, 5, 6, 7], lr=True)  # 24B
    a.sub_sp(0x80)                    # 128B stack buffer (8B aligned)
    a.ldr_lit(4, FLASH_PRESET_BASE)
    a.mov(5, 13)                      # r5 = sp
    a.movs(6, 0)                      # offset = 0..124
    a.label("cp")
    a.ldr_reg(0, 4, 6)
    a.str_reg(0, 5, 6)
    a.adds_imm8(6, 4)
    a.cmp_imm(6, 0x80)
    a.bcc("cp", "lo")

    a.bl(FN_FLASH_ERASE_SEC2)

    a.ldr_imm(0, 5, 0)                # check magic
    a.ldr_lit(1, PRESET_MAGIC)
    a.cmp_reg(0, 1)
    a.bcc("done", "ne")

    # Write 32 words back to FLASH_PRESET_BASE
    a.h(0xB672)                       # cpsid i
    a.ldr_lit(7, 0x40023C0C)          # FLASH_SR
    a.movs(0, 0xF3)
    a.str_imm(0, 7, 0)
    a.bl(FN_FLASH_UNLOCK)
    a.movs(6, 0)
    a.label("wr")
    a.movs(0, 0xF3)
    a.str_imm(0, 7, 0)
    a.movs(0, 2)                      # FLASH_TYPEPROGRAM_WORD
    a.add_reg(1, 4, 6)                # addr = 0x0800BF30 + off
    a.ldr_reg(2, 5, 6)                # data word
    a.movs(3, 0)
    a.bl(FN_FLASH_PROGRAM)
    a.adds_imm8(6, 4)
    a.cmp_imm(6, 0x80)
    a.bcc("wr", "lo")
    a.bl(FN_FLASH_LOCK)
    a.h(0xB662)                       # cpsie i

    a.label("done")
    a.add_sp(0x80)
    a.pop([3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_helper_preset_commit() -> bytes:
    """
    HELPER_PRESET_COMMIT(r0 = ptr to 128B preset buffer in RAM/stack):
      1) Writes PRESET_MAGIC to buf[0..3].
      2) Calls raw FN_FLASH_ERASE_SEC2 (0x08017D68).
      3) Rewrites stock EEPROM slot 0 ([0x2000081C + 2] = 0; FN_EEPROM_WRITE_SLOT(0)).
      4) Programs all 32 words of `buf` to FLASH_PRESET_BASE (0x0800BF30) under cpsid i.
    """
    a = ThumbAsm(VA_HELPER_PRESET_COMMIT)
    a.push([3, 4, 5, 6, 7], lr=True)  # 24B (8B aligned)
    a.mov(5, 0)                       # r5 = buf
    a.ldr_lit(0, PRESET_MAGIC)
    a.str_imm(0, 5, 0)
    a.bl(FN_FLASH_ERASE_SEC2)
    a.ldr_lit(1, RAM_EEPROM_MGR)
    a.movs(0, 0)
    a.strb_imm(0, 1, 2)               # slot_idx = 0
    a.bl(FN_EEPROM_WRITE_SLOT)

    a.ldr_lit(4, FLASH_PRESET_BASE)
    a.ldr_lit(7, 0x40023C0C)
    a.h(0xB672)                       # cpsid i
    a.movs(0, 0xF3)
    a.str_imm(0, 7, 0)
    a.bl(FN_FLASH_UNLOCK)
    a.movs(6, 0)
    a.label("wr")
    a.movs(0, 0xF3)
    a.str_imm(0, 7, 0)
    a.movs(0, 2)
    a.add_reg(1, 4, 6)
    a.ldr_reg(2, 5, 6)
    a.movs(3, 0)
    a.bl(FN_FLASH_PROGRAM)
    a.adds_imm8(6, 4)
    a.cmp_imm(6, 0x80)
    a.bcc("wr", "lo")
    a.bl(FN_FLASH_LOCK)
    a.h(0xB662)                       # cpsie i
    a.pop([3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_stub_touch_press_v19() -> bytes:
    """Hooked at 0x08049730: when preset_open != 0, bypass drawer touch hook completely!"""
    a = ThumbAsm(VA_STUB_TOUCH_PRESS_V19)
    a.ldr_lit(2, SRAM_PRESET_BASE)
    a.ldrb_imm(2, 2, 0)               # preset_open
    a.cmp_imm(2, 0)
    a.bcc("to_v18", "eq")
    a.b_w(FN_INDEV_PROC_PRESS)
    a.label("to_v18")
    a.b_w(VA_V18_STUB_TOUCH_PRESS)
    return a.build()[0]


def build_stub_drawer_open_reset() -> bytes:
    """Called from STUB_TOUCH_PRESS (0x080A335E) on upward drag >= 10px: cancels LVGL press then opens drawer."""
    a = ThumbAsm(VA_STUB_DRAWER_OPEN_RESET)
    a.push([4], lr=True)              # 8B aligned
    a.mov(4, 0)                       # save init_y
    a.ldr_lit(0, RAM_INDEV_TOUCH)
    a.ldr_imm(0, 0, 0)
    a.cmp_imm(0, 0)
    a.bcc("skip_rst", "eq")
    a.movs(1, 0)
    a.bl(FN_LV_INDEV_RESET)
    a.label("skip_rst")
    a.mov(0, 4)
    a.pop([4], lr=True)
    a.b_w(VA_V18_HELPER_DRAWER_OPEN)
    return a.build()[0]


def build_stub_bar_pre_clear_v19() -> bytes:
    """Chains before v1.8.1 STUB_BAR_PRE_CLEAR: also zeroes preset_open/del_req/flash_btn/bg."""
    a = ThumbAsm(VA_STUB_BAR_PRE_CLEAR_V19)
    a.movs(1, 0)
    a.ldr_lit(2, SRAM_PRESET_BASE)
    a.strb_imm(1, 2, 0)               # preset_open = 0
    a.strb_imm(1, 2, 1)               # preset_del_req = 0
    a.strb_imm(1, 2, 3)               # preset_flash_btn = 0
    a.str_imm(1, 2, 8)                # preset_bg = NULL
    a.b_w(VA_V181_STUB_BAR_PRE_CLEAR)
    return a.build()[0]


def build_stub_drawer_preset_init() -> bytes:
    """Hooked at HELPER_DRAWER_BUILD 0x080A2F36 (r0 = r7 = bottom-left 142x64 button)."""
    a = ThumbAsm(VA_STUB_DRAWER_PRESET_INIT)
    a.push([4, 5], lr=True)           # 12B -> push {r3, r4, r5, lr} = 16B (8B aligned)
    a = ThumbAsm(VA_STUB_DRAWER_PRESET_INIT)
    a.push([3, 4, 5], lr=True)        # 16B
    a.sub_sp(0x10)                    # space for FN_UI_CREATE_LABEL stack args
    a.mov(4, 0)                       # r4 = btn
    a.bl(FN_LV_GRP_REM_OBJ)
    # Match right "全体OFF" style (#2A2A2A bg, #555555 border)
    a.ldr_lit(0, 0x002A2A2A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00555555); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BORDER_COL)
    # Attach click event
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_DRAWER_PRESET_OPEN | 1); a.mov(0, 4)
    a.bl(FN_LV_OBJ_ADD_EVT)
    # Create centered white "预设" label
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX)
    a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_PRESET_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_PRESET_TITLE); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 4)
    a.bl(FN_UI_CREATE_LABEL)
    a.add_sp(0x10)
    a.pop([3, 4, 5], pc=True)
    return a.build()[0]


def build_stub_menu_close_v19() -> bytes:
    """Hooked at 0x0809D4C2: closes Preset Manager first, else chains to v1.8 STUB_MENU_CLOSE_V18."""
    a = ThumbAsm(VA_STUB_MENU_CLOSE_V19)
    a.ldr_lit(0, SRAM_PRESET_BASE)
    a.ldrb_imm(0, 0, 0)               # preset_open
    a.cmp_imm(0, 0)
    a.bcc("to_v18", "eq")
    a.b_w(VA_HELPER_PRESET_HIDE)
    a.label("to_v18")
    a.b_w(VA_V18_STUB_MENU_CLOSE)
    return a.build()[0]


def build_stub_poll_v19_tail() -> bytes:
    """Chained from STUB_POLL_V18_TAIL exits: deferred lv_obj_del(preset_bg) + 250ms action flash restore."""
    a = ThumbAsm(VA_STUB_POLL_V19_TAIL)
    a.ldr_lit(0, SRAM_PRESET_BASE)
    a.ldrb_imm(1, 0, 1)               # del_req
    a.ldrb_imm(2, 0, 3)               # flash_btn
    a.orrs_reg(1, 2)
    a.cmp_imm(1, 0)
    a.bcc("do_work", "ne")
    a.b_w(FN_MAIN_POLL_ORIG)

    a.label("do_work")
    a.push([4], lr=True)              # 8B aligned
    a.mov(4, 0)                       # r4 = SRAM_PRESET_BASE
    # 1) Deferred lv_obj_del(preset_bg)
    a.ldrb_imm(1, 4, 1)               # del_req
    a.cmp_imm(1, 0)
    a.bcc("chk_flash", "eq")
    a.movs(0, 0)
    a.strb_imm(0, 4, 1)
    a.ldr_imm(0, 4, 8)                # preset_bg
    a.cmp_imm(0, 0)
    a.bcc("chk_flash", "eq")
    a.movs(1, 0)
    a.str_imm(1, 4, 8)
    a.bl(FN_LV_OBJ_DEL)

    # 2) 250ms action button confirm flash restore
    a.label("chk_flash")
    a.ldrb_imm(1, 4, 3)               # flash_btn
    a.cmp_imm(1, 0)
    a.bcc("exit", "eq")
    a.ldr_lit(0, RAM_TICK_MS); a.ldr_imm(0, 0, 0)
    a.ldr_imm(2, 4, 4)                # flash_tick
    a.sub_reg(0, 0, 2)
    a.cmp_imm(0, 250)
    a.bcc("exit", "lo")
    a.movs(0, 0)
    a.strb_imm(0, 4, 3)
    a.ldrb_imm(0, 4, 0)               # if preset_open still 1, re-sync UI colors
    a.cmp_imm(0, 0)
    a.bcc("exit", "eq")
    a.bl(VA_HELPER_PRESET_SYNC_UI)

    a.label("exit")
    a.pop([4], lr=True)
    a.b_w(FN_MAIN_POLL_ORIG)
    return a.build()[0]


def build_helper_preset_sync_ui() -> bytes:
    """
    Updates all 6 preset slot buttons/labels + 3 action buttons/labels using ONLY selector=0 styles:
      - Reads valid_mask from FLASH_PRESET_BASE (0 if magic != PRESET_MAGIC).
      - Slot i (0..5):
        * Border: #FD9F0A (2px) if i == preset_sel else #444444 (1px)
        * Text:   #FFFFFF if (valid_mask & (1<<i)) else #666666
      - Action k (0=存入, 1=清除, 2=应用):
        * Active if: sel < 6 AND (k == 0 OR (valid_mask & (1<<sel)))
        * If flash_btn == k+1: Bg #FD9F0A, Border #FFFFFF, Text #000000
        * Else if active:      Bg #2A2A2A, Border #666666, Text #FFFFFF
        * Else (inactive):     Bg #1B1B1B, Border #333333, Text #555555
    """
    a = ThumbAsm(VA_HELPER_PRESET_SYNC_UI)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)  # 8 regs = 32B (8B aligned)
    a.ldr_lit(4, SRAM_PRESET_BASE)
    a.ldr_imm(0, 4, 8)                # preset_bg
    a.cmp_imm(0, 0)
    a.bcc_w("done", "eq")

    # Read valid_mask into r8
    a.ldr_lit(0, FLASH_PRESET_BASE)
    a.ldr_imm(1, 0, 0)
    a.ldr_lit(2, PRESET_MAGIC)
    a.cmp_reg(1, 2)
    a.bcc("valid_zero", "ne")
    a.ldrb_imm(8, 0, 0x7C)            # valid_mask
    a.b("got_valid")
    a.label("valid_zero")
    a.movs(0, 0); a.mov(8, 0)
    a.label("got_valid")

    a.ldrb_imm(9, 4, 2)               # r9 = preset_sel (0..5 or 0xFF)
    a.ldr_lit(5, SRAM_SHARED_OPT_BTNS)
    a.movs(6, 0)                      # i = 0..5

    a.label("slot_loop")
    a.lsls_imm(0, 6, 2)
    a.ldr_reg(7, 5, 0)                # r7 = slot_btn[i]
    # Border color & width
    a.cmp_reg(6, 9)
    a.bcc("slot_unsel", "ne")
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(1, 2); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.b("slot_txt")
    a.label("slot_unsel")
    a.ldr_lit(0, 0x00444444); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)

    a.label("slot_txt")
    # slot_lbl[i] = SRAM_SHARED_OPT_BTNS[6 + i]
    a.adds_imm3(0, 6, 6)
    a.lsls_imm(0, 0, 2)
    a.ldr_reg(7, 5, 0)                # r7 = slot_lbl[i]
    a.mov(0, 8)
    a.lsrs_reg(0, 6)
    a.and_imm(0, 0, 1)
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

    # ---- Update 3 bottom action buttons (k = 0: 存入, 1: 清除, 2: 应用) ----
    # r10 = sel_is_valid (0 or 1)
    a.movs(0, 0); a.mov(10, 0)
    a.cmp_imm(9, 6)
    a.bcc("act_loop_init", "hs")
    a.mov(0, 8)
    a.mov(1, 9)
    a.lsrs_reg(0, 1)
    a.and_imm(0, 0, 1)
    a.mov(10, 0)

    a.label("act_loop_init")
    a.movs(6, 0)                      # k = 0..2
    a.label("act_loop")
    a.adds_imm3(0, 6, 4)              # +0x10 + k*4 = (k+4)*4
    a.lsls_imm(0, 0, 2)
    a.ldr_reg(7, 4, 0)                # r7 = act_btn[k]
    a.ldr_lit(5, SRAM_PRESET_ACT_LBLS)
    a.lsls_imm(0, 6, 2)
    a.ldr_reg(5, 5, 0)                # r5 = act_lbl[k]

    # Check flash_btn == k + 1
    a.ldrb_imm(0, 4, 3)
    a.adds_imm3(1, 6, 1)
    a.cmp_reg(0, 1)
    a.bcc("act_chk_active", "ne")
    # Flashing crisp white confirmation!
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(0, 0); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_TEXT_COL)
    a.b("act_next")

    a.label("act_chk_active")
    # Active if sel < 6 AND (k == 0 OR sel_is_valid != 0)
    a.cmp_imm(9, 6)
    a.bcc("act_dim", "hs")
    a.cmp_imm(6, 0)
    a.bcc("act_lit_save", "eq")
    a.cmp_imm(10, 0)
    a.bcc("act_dim", "eq")
    a.cmp_imm(6, 1)
    a.bcc("act_lit_clear", "eq")

    # k == 2 (应用): Signature Godox Orange pill (#FD9F0A bg, #FD9F0A border, #000000 text)
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(0, 0); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_TEXT_COL)
    a.b("act_next")

    # k == 0 (存入): Deep Blue pill (#1A3D66 bg, #4A90E2 border, #FFFFFF text)
    a.label("act_lit_save")
    a.ldr_lit(0, 0x001A3D66); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x004A90E2); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_TEXT_COL)
    a.b("act_next")

    # k == 1 (清除): Deep Red pill (#4D1919 bg, #D94848 border, #FFFFFF text)
    a.label("act_lit_clear")
    a.ldr_lit(0, 0x004D1919); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x00D94848); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_TEXT_COL)
    a.b("act_next")

    a.label("act_dim")
    a.ldr_lit(0, 0x00181818); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.ldr_lit(0, 0x002C2C2C); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_COL)
    a.ldr_lit(0, 0x004E4E4E); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5); a.bl(FN_LV_SET_TEXT_COL)

    a.label("act_next")
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 3)
    a.bcc_w("act_loop", "lo")

    a.label("done")
    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()[0]


def build_helper_preset_build() -> bytes:
    """Lazy-builds the 320x172 Preset Manager overlay on tx_scr (strict single-selector styles)."""
    a = ThumbAsm(VA_HELPER_PRESET_BUILD)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)  # 32B (8B aligned)
    a.sub_sp(0x10)
    a.ldr_lit(4, SRAM_PRESET_BASE)
    # If already open/built, exit
    a.ldr_imm(0, 4, 8)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "ne")

    # Parent = tx_scr (*[RAM_UI_MGR + 0x78])
    a.ldr_lit(0, RAM_UI_MGR)
    a.ldr_imm(0, 0, 0x78)
    a.cmp_imm(0, 0)
    a.bcc_w("done", "eq")

    # 1) Full-screen backdrop preset_bg (320x172 @ (0,0), #121212)
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(5, 0)                       # r5 = preset_bg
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

    # 2) Enlarged top-left return button (110x34 @ (0, 0) flush to corner!) with U+E692 icon at LEFT_MID (+14, 0)
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.str_imm(7, 4, 12)               # preset_back_btn
    a.movs(1, 110); a.movs(2, 34); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_PRESET_BACK | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    a.ldr_lit(0, 0x00FFFFFF); a.bl(FN_LV_COLOR_HEX); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_ICON_BACK); a.str_sp(0, 0)
    a.ldr_lit(0, VA_V15_STR_ICON_BACK); a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 14); a.movs(1, 7); a.mov(0, 7)  # LV_ALIGN_LEFT_MID (7), x=+14, y=0
    a.bl(FN_UI_CREATE_LABEL)

    # 3) 6 Preset Slot Buttons (2 rows x 3 cols: 94x36, x = 10 + col*103, y = 36 + row*42, radius=6)
    a.ldr_lit(8, SRAM_SHARED_OPT_BTNS)
    a.movs(6, 0)                      # i = 0..5
    a.label("slot_mk")
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)                       # r7 = btn
    a.lsls_imm(0, 6, 2)
    a.str_reg(7, 8, 0)                # SRAM_SHARED_OPT_BTNS[i] = btn
    a.movs(1, 94); a.movs(2, 36); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    # row = (i >= 3) ? 1 : 0; col = i - row*3
    a.cmp_imm(6, 3)
    a.bcc("r0", "lo")
    a.subs_imm3(2, 6, 3)              # col = i - 3
    a.movs(3, 78)                     # y = 78
    a.b("pos_calc")
    a.label("r0")
    a.mov(2, 6)                       # col = i
    a.movs(3, 36)                     # y = 36
    a.label("pos_calc")
    # x = 10 + col * 103
    a.movs(0, 103)
    a.h(0x4342)                       # muls r2, r0
    a.adds_imm8(2, 10)
    a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00222222); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_OPA)
    a.movs(1, 6); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_PRESET_SLOT | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    # Label "预设1".."预设6"
    a.ldr_lit(0, 0x00666666); a.bl(FN_LV_COLOR_HEX); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_PRESET_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_PRESET_SLOTS)
    a.lsls_imm(1, 6, 3)               # i * 8
    a.add_reg(0, 0, 1)
    a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)
    # Save slot_lbl[i] at SRAM_SHARED_OPT_BTNS[6 + i]
    a.adds_imm3(1, 6, 6)
    a.lsls_imm(1, 1, 2)
    a.str_reg(0, 8, 1)

    a.adds_imm8(6, 1)
    a.cmp_imm(6, 6)
    a.bcc_w("slot_mk", "lo")

    # 4) 3 Bottom Action Buttons: 存入 (0), 清除 (1), 应用 (2) — Pill shape (94x38 @ y=126, radius=19)
    a.ldr_lit(9, SRAM_PRESET_ACT_LBLS)
    a.movs(6, 0)
    a.label("act_mk")
    a.mov(0, 5); a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)
    a.adds_imm3(0, 6, 4)              # +0x10 + k*4
    a.lsls_imm(0, 0, 2)
    a.str_reg(7, 4, 0)                # preset_act_btns[k]
    a.movs(1, 94); a.movs(2, 38); a.mov(0, 7); a.bl(FN_LV_OBJ_SET_SIZE)
    a.mov(2, 6); a.movs(0, 103); a.h(0x4342); a.adds_imm8(2, 10)
    a.movs(3, 126); a.movs(1, 1); a.mov(0, 7); a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_OPA)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 19); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7); a.bl(FN_LV_SET_PAD_ALL)
    a.mov_w_imm(1, 0x8110); a.mov(0, 7); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7); a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_PRESET_ACT | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    a.ldr_lit(0, 0x00555555); a.bl(FN_LV_COLOR_HEX); a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_PRESET_20); a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_ACT_SAVE)
    a.lsls_imm(1, 6, 3)               # k * 8
    a.add_reg(0, 0, 1)
    a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)
    a.lsls_imm(1, 6, 2)
    a.str_reg(0, 9, 1)                # preset_act_lbls[k]

    a.adds_imm8(6, 1)
    a.cmp_imm(6, 3)
    a.bcc_w("act_mk", "lo")

    # Init state: preset_open = 1, preset_sel = 0xFF, preset_flash_btn = 0, sync UI
    a.movs(0, 1);    a.strb_imm(0, 4, 0)
    a.movs(0, 0xFF); a.strb_imm(0, 4, 2)
    a.movs(0, 0);    a.strb_imm(0, 4, 3)
    a.bl(VA_HELPER_PRESET_SYNC_UI)

    a.label("done")
    a.add_sp(0x10)
    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()[0]


def build_helper_preset_hide() -> bytes:
    """Closes Preset Manager safely via deferred lv_obj_del on next main poll."""
    a = ThumbAsm(VA_HELPER_PRESET_HIDE)
    a.ldr_lit(1, SRAM_PRESET_BASE)
    a.movs(0, 0)
    a.strb_imm(0, 1, 0)               # preset_open = 0
    a.strb_imm(0, 1, 3)               # preset_flash_btn = 0
    a.ldr_imm(0, 1, 8)                # preset_bg
    a.cmp_imm(0, 0)
    a.bcc("ret", "eq")
    a.movs(0, 1)
    a.strb_imm(0, 1, 1)               # preset_del_req = 1
    a.label("ret")
    a.h(0x4770)                       # bx lr
    return a.build()[0]


def build_helper_preset_save() -> bytes:
    """
    HELPER_PRESET_SAVE(r0 = slot_idx 0..5):
      1) Loads existing 128 B preset block from FLASH_PRESET_BASE onto stack (zeroes if magic invalid).
      2) Snapshots all 5 groups' 8 parameters into slot `slot_idx` (20 B = 5 x 4B):
         b0 = (mode & 3) | ((min_idx & 3) << 2) | ((alias & 0xF) << 4)
         b1 = (m_pwr & 0x7F) | ((mod_on & 1) << 7)
         b2 = fec_idx (0..18 matched in RAM_FEC_TABLE[0..18], default 9)
         b3 = (zoom & 0xF) | ((mod_bright & 0xF) << 4)
      3) Sets valid_mask |= (1 << slot_idx) at buf[0x7C].
      4) Calls HELPER_PRESET_COMMIT(sp).
    """
    a = ThumbAsm(VA_HELPER_PRESET_SAVE)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)  # 32B
    a.sub_sp(0x80)                    # 128B buffer
    a.mov(8, 0)                       # r8 = slot_idx (0..5)
    a.mov(5, 13)                      # r5 = sp (buf)

    # Copy existing block from Flash or zero-init if magic != PRESET_MAGIC
    a.ldr_lit(4, FLASH_PRESET_BASE)
    a.ldr_imm(0, 4, 0)
    a.ldr_lit(1, PRESET_MAGIC)
    a.cmp_reg(0, 1)
    a.bcc("zero_buf", "ne")
    a.movs(6, 0)
    a.label("cp")
    a.ldr_reg(0, 4, 6)
    a.str_reg(0, 5, 6)
    a.adds_imm8(6, 4)
    a.cmp_imm(6, 0x80)
    a.bcc("cp", "lo")
    a.b("fill_slot")

    a.label("zero_buf")
    a.movs(0, 0); a.movs(6, 0)
    a.label("zb")
    a.str_reg(0, 5, 6)
    a.adds_imm8(6, 4)
    a.cmp_imm(6, 0x80)
    a.bcc("zb", "lo")

    # r4 = &buf[4 + slot_idx * 20]
    a.label("fill_slot")
    a.mov(0, 8); a.movs(1, 20); a.h(0x4348)  # muls r0, r1
    a.adds_imm8(0, 4)
    a.add_reg(4, 5, 0)

    a.movs(6, 0)                      # grp = 0..4
    a.label("grp_loop")
    # b0 = (mode & 3) | ((min_idx & 3) << 2) | ((alias & 0xF) << 4)
    a.ldr_lit(0, RAM_GRP_MODE);      a.ldrb_reg(1, 0, 6); a.and_imm(1, 1, 3)
    a.ldr_lit(0, SRAM_GRP_MIN_IDX);  a.ldrb_reg(2, 0, 6); a.and_imm(2, 2, 3); a.lsls_imm(2, 2, 2); a.orrs_reg(1, 2)
    a.ldr_lit(0, SRAM_V17_GRP_ALIAS);a.ldrb_reg(2, 0, 6); a.and_imm(2, 2, 0xF); a.lsls_imm(2, 2, 4); a.orrs_reg(1, 2)
    a.strb_imm(1, 4, 0)

    # b1 = (m_pwr & 0x7F) | ((mod_on & 1) << 7)
    a.ldr_lit(0, RAM_GRP_M_PWR);     a.ldrb_reg(1, 0, 6); a.and_imm(1, 1, 0x7F)
    a.ldr_lit(0, SRAM_TX_MOD_LAMP);  a.ldrb_reg(2, 0, 6); a.and_imm(2, 2, 1); a.lsls_imm(2, 2, 7); a.orrs_reg(1, 2)
    a.strb_imm(1, 4, 1)

    # b2 = fec_idx (find RAM_GRP_TTL_FEC[grp] in RAM_FEC_TABLE[0..18], fallback 9)
    a.ldr_lit(0, RAM_GRP_TTL_FEC);   a.ldrb_reg(1, 0, 6)
    a.ldr_lit(2, RAM_FEC_TABLE)
    a.movs(3, 0)
    a.label("fec_find")
    a.ldrb_reg(0, 2, 3)
    a.cmp_reg(0, 1)
    a.bcc("fec_found", "eq")
    a.adds_imm8(3, 1)
    a.cmp_imm(3, 19)
    a.bcc("fec_find", "lo")
    a.movs(3, 9)                      # default 0.0 EV
    a.label("fec_found")
    a.strb_imm(3, 4, 2)

    # b3 = (zoom & 0xF) | ((mod_bright & 0xF) << 4)
    a.ldr_lit(0, SRAM_TX_GRP_ZOOM);  a.ldrb_reg(1, 0, 6); a.and_imm(1, 1, 0xF)
    a.ldr_lit(0, SRAM_TX_MOD_BRIGHT);a.ldrb_reg(2, 0, 6); a.and_imm(2, 2, 0xF); a.lsls_imm(2, 2, 4); a.orrs_reg(1, 2)
    a.strb_imm(1, 4, 3)

    a.adds_imm8(4, 4)
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 5)
    a.bcc("grp_loop", "lo")

    # valid_mask |= (1 << slot_idx)
    a.movs(0, 1); a.mov(1, 8); a.lsls_reg(0, 1)
    a.ldrb_imm(2, 5, 0x7C)
    a.orrs_reg(2, 0)
    a.strb_imm(2, 5, 0x7C)

    a.mov(0, 5)
    a.bl(VA_HELPER_PRESET_COMMIT)
    a.add_sp(0x80)
    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()[0]


def build_helper_preset_clear() -> bytes:
    """HELPER_PRESET_CLEAR(r0 = slot_idx 0..5): clears bit `slot_idx` in valid_mask and commits."""
    a = ThumbAsm(VA_HELPER_PRESET_CLEAR)
    a.push([3, 4, 5, 6, 7], lr=True)  # 24B
    a.sub_sp(0x80)
    a.mov(7, 0)                       # r7 = slot_idx
    a.mov(5, 13)                      # r5 = sp
    a.ldr_lit(4, FLASH_PRESET_BASE)
    a.ldr_imm(0, 4, 0)
    a.ldr_lit(1, PRESET_MAGIC)
    a.cmp_reg(0, 1)
    a.bcc("done", "ne")
    a.movs(6, 0)
    a.label("cp")
    a.ldr_reg(0, 4, 6)
    a.str_reg(0, 5, 6)
    a.adds_imm8(6, 4)
    a.cmp_imm(6, 0x80)
    a.bcc("cp", "lo")
    a.movs(0, 1); a.lsls_reg(0, 7)
    a.ldrb_imm(1, 5, 0x7C)
    a.bics_reg(1, 0)
    a.strb_imm(1, 5, 0x7C)
    a.mov(0, 5)
    a.bl(VA_HELPER_PRESET_COMMIT)
    a.label("done")
    a.add_sp(0x80)
    a.pop([3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_helper_preset_apply() -> bytes:
    """
    HELPER_PRESET_APPLY(r0 = slot_idx 0..5):
      1) Checks magic == PRESET_MAGIC and (valid_mask & (1 << slot_idx)) != 0.
      2) For each group i = 0..4, restores all 8 parameters:
         - min_idx, alias (first, so HELPER_GET_MIN_PWR uses restored min_idx!)
         - mode (with Nikon/Sony grp>=4 TTL -> M safety clamp) + grp_en & RAM_GRP_EN_MASK
         - m_pwr (clamped via HELPER_GET_MIN_PWR(i))
         - ttl_fec (via RAM_FEC_TABLE[fec_idx])
         - zoom (and sends 0xB2 RF if wireless & zoom 1..10)
         - mod_on & mod_bright (sends 0xD3/0xD1 RF if wireless, or syncs local 0x20000AE8/AE9 if non-Canon grp 0)
      3) Resets drawer ALL cumulative delta = 0, updates ALL label, triggers EEPROM dirty flag,
         calls FN_TX_BAR_REDRAW + FN_TX_SLIDER_REFRESH + FN_TX_SYNC_STATE + HELPER_SYNC_GRP_LABEL(0..4).
    """
    a = ThumbAsm(VA_HELPER_PRESET_APPLY)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)  # 32B (8B aligned)
    a.ldr_lit(4, FLASH_PRESET_BASE)
    a.ldr_imm(1, 4, 0)
    a.ldr_lit(2, PRESET_MAGIC)
    a.cmp_reg(1, 2)
    a.bcc_w("done", "ne")
    a.ldrb_imm(1, 4, 0x7C)
    a.movs(2, 1); a.lsls_reg(2, 0)
    a.tst_reg(1, 2)
    a.bcc_w("done", "eq")

    # r4 = &FLASH_PRESET_BASE[4 + slot_idx * 20]
    a.movs(1, 20); a.h(0x4348)        # muls r0, r1
    a.adds_imm8(0, 4)
    a.add_reg(4, 4, 0)

    a.ldr_lit(0, RAM_BRAND); a.ldrb_imm(8, 0, 0)  # r8 = brand (1=Canon)
    a.movs(6, 0)                      # grp = 0..4

    a.label("grp_loop")
    a.ldrb_imm(5, 4, 0)               # b0: mode[1:0], min[3:2], alias[7:4]
    # 1) min_idx (0..2)
    a.lsrs_imm(0, 5, 2); a.and_imm(0, 0, 3)
    a.cmp_imm(0, 2); a.bcc("ok_min", "ls"); a.movs(0, 0)
    a.label("ok_min")
    a.ldr_lit(1, SRAM_GRP_MIN_IDX); a.strb_reg(0, 1, 6)

    # 2) alias (0..11)
    a.lsrs_imm(0, 5, 4)
    a.cmp_imm(0, 11); a.bcc("ok_al", "ls"); a.movs(0, 0)
    a.label("ok_al")
    a.ldr_lit(1, SRAM_V17_GRP_ALIAS); a.strb_reg(0, 1, 6)

    # 3) mode (0=TTL, 1=M, 2=OFF); Nikon(2)/Sony(3) grp>=4 cannot be TTL -> force M(1)
    a.and_imm(0, 5, 3)
    a.cmp_imm(0, 2); a.bcc("ok_m", "ls"); a.movs(0, 2)
    a.label("ok_m")
    a.cmp_imm(0, 0); a.bcc("chk_en", "ne")
    a.cmp_imm(6, 4); a.bcc("chk_en", "lo")
    a.cmp_imm(8, 2); a.bcc("force_m", "eq")
    a.cmp_imm(8, 3); a.bcc("chk_en", "ne")
    a.label("force_m")
    a.movs(0, 1)
    a.label("chk_en")
    a.ldr_lit(1, RAM_GRP_MODE); a.strb_reg(0, 1, 6)
    # grp_en[i] = (mode != 2) ? 1 : 0; update RAM_GRP_EN_MASK bit i
    a.movs(2, 1); a.lsls_reg(2, 6)
    a.ldr_lit(3, RAM_GRP_EN_MASK); a.ldrb_imm(7, 3, 0)
    a.cmp_imm(0, 2)
    a.bcc("is_off", "eq")
    a.movs(1, 1); a.orrs_reg(7, 2)
    a.b("wr_en")
    a.label("is_off")
    a.movs(1, 0); a.bics_reg(7, 2)
    a.label("wr_en")
    a.strb_imm(7, 3, 0)
    a.ldr_lit(3, RAM_GRP_EN); a.strb_reg(1, 3, 6)

    # 4) m_pwr clamped by HELPER_GET_MIN_PWR(grp) & mod_on
    a.ldrb_imm(5, 4, 1)               # b1: m_pwr[6:0], mod_on[7]
    a.and_imm(7, 5, 0x7F)             # r7 = m_pwr
    a.mov(0, 6); a.bl(VA_V18_HELPER_GET_MIN_PWR)
    a.cmp_reg(7, 0); a.bcc("ok_pwr", "ls"); a.mov(7, 0)
    a.label("ok_pwr")
    a.ldr_lit(1, RAM_GRP_M_PWR); a.strb_reg(7, 1, 6)

    a.lsrs_imm(0, 5, 7); a.mov(9, 0)  # r9 = mod_on (0/1)
    a.ldr_lit(1, SRAM_TX_MOD_LAMP); a.strb_reg(0, 1, 6)

    # 5) ttl_fec via RAM_FEC_TABLE[fec_idx]
    a.ldrb_imm(0, 4, 2)
    a.cmp_imm(0, 18); a.bcc("ok_fec", "ls"); a.movs(0, 9)
    a.label("ok_fec")
    a.ldr_lit(1, RAM_FEC_TABLE); a.ldrb_reg(0, 1, 0)
    a.ldr_lit(1, RAM_GRP_TTL_FEC); a.strb_reg(0, 1, 6)

    # 6) zoom (0..10) & mod_bright (0..10)
    a.ldrb_imm(5, 4, 3)               # b3: zoom[3:0], mod_bright[7:4]
    a.and_imm(7, 5, 0x0F)             # r7 = zoom
    a.cmp_imm(7, 10); a.bcc("ok_zm", "ls"); a.movs(7, 0)
    a.label("ok_zm")
    a.ldr_lit(1, SRAM_TX_GRP_ZOOM); a.strb_reg(7, 1, 6)

    a.lsrs_imm(0, 5, 4)               # r0 = mod_bright (0..10)
    a.cmp_imm(0, 10); a.bcc("ok_mb", "ls"); a.movs(0, 0)
    a.label("ok_mb")
    a.mov(10, 0)                      # r10 = mod_bright
    a.ldr_lit(1, SRAM_TX_MOD_BRIGHT); a.strb_reg(0, 1, 6)

    # 7) Live RF / local sync for zoom & modlamp
    # Check if local M group: brand != 1 && grp == 0
    a.cmp_imm(6, 0); a.bcc("is_wireless", "ne")
    a.cmp_imm(8, 1); a.bcc("is_wireless", "eq")
    # Local M group: sync 0x20000AE8/AE9 & 0x2000152C+0x11
    a.mov(2, 9)
    a.ldr_lit(0, RAM_LOCAL_MOD_ON);   a.strb_imm(2, 0, 0)
    a.ldr_lit(0, RAM_LOCAL_MOD_SYNC); a.strb_imm(2, 0, 0)
    a.mov(0, 10); a.cmp_imm(0, 0); a.bcc("next_grp", "eq")
    a.subs_imm3(0, 0, 1)
    a.ldr_lit(1, RAM_LOCAL_MOD_BRIGHT); a.strb_imm(0, 1, 0)
    a.b("next_grp")

    a.label("is_wireless")
    # Send 0xD3 (modlamp on/off)
    a.mov(0, 6); a.movs(1, 0xD3); a.mov(2, 9); a.bl(FN_RF_SEND_A9)
    # If mod_on == 1 and mod_bright >= 1, send 0xD1 (bright * 10)
    a.mov(0, 9);  a.cmp_imm(0, 0); a.bcc("chk_zm_rf", "eq")
    a.mov(2, 10); a.cmp_imm(2, 0); a.bcc("chk_zm_rf", "eq")
    a.movs(0, 10); a.h(0x4342)        # muls r2, r0
    a.mov(0, 6); a.movs(1, 0xD1); a.bl(FN_RF_SEND_A9)

    a.label("chk_zm_rf")
    a.cmp_imm(7, 0); a.bcc("next_grp", "eq")
    a.subs_imm3(2, 7, 1)
    a.ldr_lit(1, VA_ZOOM_MM_TBL); a.ldrb_reg(2, 1, 2)
    a.mov(0, 6); a.movs(1, 0xB2); a.bl(FN_RF_SEND_A9)

    a.label("next_grp")
    a.adds_imm8(4, 4)
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 5)
    a.bcc_w("grp_loop", "lo")

    # Reset drawer ALL steps = 0, trigger EEPROM save, refresh TX UI & all 5 Chinese alias labels/dots!
    a.ldr_lit(0, SRAM_ALL_STEPS); a.movs(1, 0); a.strb_imm(1, 0, 0)
    a.bl(VA_V18_HELPER_DRAWER_UPD_VAL)
    a.ldr_lit(0, RAM_EEPROM_MGR); a.movs(1, 1); a.strb_imm(1, 0, 4)
    a.bl(FN_TX_BAR_REDRAW)
    a.bl(FN_TX_SLIDER_REFRESH)
    a.bl(FN_TX_SYNC_STATE)
    a.movs(6, 0)
    a.label("sync_lbl")
    a.mov(0, 6); a.bl(VA_V17_HELPER_SYNC_GRP_LABEL)
    a.adds_imm8(6, 1); a.cmp_imm(6, 5); a.bcc("sync_lbl", "lo")

    a.label("done")
    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()[0]


def build_cb_drawer_preset_open() -> bytes:
    a = ThumbAsm(VA_CB_DRAWER_PRESET_OPEN)
    a.push([4], lr=True)
    a.bl(FN_LV_EVT_GET_CODE)
    a.cmp_imm(0, 4)                   # LV_EVENT_SHORT_CLICKED == 4
    a.bcc("ret", "ne")
    a.bl(VA_HELPER_PRESET_BUILD)
    a.label("ret")
    a.pop([4], pc=True)
    return a.build()[0]


def build_cb_preset_back() -> bytes:
    a = ThumbAsm(VA_CB_PRESET_BACK)
    a.push([4], lr=True)
    a.bl(FN_LV_EVT_GET_CODE)
    a.cmp_imm(0, 4)
    a.bcc("ret", "ne")
    a.bl(VA_HELPER_PRESET_HIDE)
    a.label("ret")
    a.pop([4], pc=True)
    return a.build()[0]


def build_cb_preset_slot() -> bytes:
    a = ThumbAsm(VA_CB_PRESET_SLOT)
    a.push([4, 5, 6], lr=True)        # 16B (8B aligned)
    a.mov(4, 0)
    a.bl(FN_LV_EVT_GET_CODE)
    a.cmp_imm(0, 4)
    a.bcc("ret", "ne")
    a.mov(0, 4); a.bl(FN_LV_EVT_GET_TARGET)
    a.ldr_lit(5, SRAM_SHARED_OPT_BTNS)
    a.movs(6, 0)
    a.label("find")
    a.lsls_imm(1, 6, 2)
    a.ldr_reg(2, 5, 1)
    a.cmp_reg(0, 2)
    a.bcc("hit", "eq")
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 6)
    a.bcc("find", "lo")
    a.b("ret")
    a.label("hit")
    a.ldr_lit(4, SRAM_PRESET_BASE)
    a.strb_imm(6, 4, 2)               # preset_sel = i
    a.movs(0, 0); a.strb_imm(0, 4, 3) # clear any flash
    a.bl(VA_HELPER_PRESET_SYNC_UI)
    a.label("ret")
    a.pop([4, 5, 6], pc=True)
    return a.build()[0]


def build_cb_preset_act() -> bytes:
    """Handles 存入 (k=0), 清除 (k=1), 应用 (k=2) short-clicks with active-state guards & 250ms flash."""
    a = ThumbAsm(VA_CB_PRESET_ACT)
    a.push([4, 5, 6, 7], lr=True)     # 20B -> push {r3-r7, lr} = 24B (8B aligned)
    a = ThumbAsm(VA_CB_PRESET_ACT)
    a.push([3, 4, 5, 6, 7], lr=True)  # 24B
    a.mov(4, 0)
    a.bl(FN_LV_EVT_GET_CODE)
    a.cmp_imm(0, 4)
    a.bcc_w("ret", "ne")
    a.mov(0, 4); a.bl(FN_LV_EVT_GET_TARGET)
    a.ldr_lit(4, SRAM_PRESET_BASE)
    a.ldrb_imm(5, 4, 2)               # r5 = preset_sel
    a.cmp_imm(5, 6)
    a.bcc_w("ret", "hs")              # none selected -> ignore!

    # Identify k (0..2) in preset_act_btns[0..2] (+0x10..+0x18)
    a.movs(6, 0)
    a.label("find")
    a.adds_imm3(1, 6, 4)
    a.lsls_imm(1, 1, 2)
    a.ldr_reg(2, 4, 1)
    a.cmp_reg(0, 2)
    a.bcc("hit", "eq")
    a.adds_imm8(6, 1)
    a.cmp_imm(6, 3)
    a.bcc("find", "lo")
    a.b("ret")

    a.label("hit")
    # If k != 0, require slot `sel` to be valid!
    a.cmp_imm(6, 0)
    a.bcc("do_save", "eq")
    a.ldr_lit(0, FLASH_PRESET_BASE)
    a.ldr_imm(1, 0, 0)
    a.ldr_lit(2, PRESET_MAGIC)
    a.cmp_reg(1, 2)
    a.bcc("ret", "ne")
    a.ldrb_imm(1, 0, 0x7C)
    a.movs(2, 1); a.lsls_reg(2, 5)
    a.tst_reg(1, 2)
    a.bcc("ret", "eq")

    a.cmp_imm(6, 1)
    a.bcc("do_apply", "ne")
    # k == 1: 清除
    a.mov(0, 5); a.bl(VA_HELPER_PRESET_CLEAR)
    a.b("trigger_flash")

    a.label("do_apply")
    # k == 2: 应用
    a.mov(0, 5); a.bl(VA_HELPER_PRESET_APPLY)
    a.b("trigger_flash")

    a.label("do_save")
    # k == 0: 存入
    a.mov(0, 5); a.bl(VA_HELPER_PRESET_SAVE)

    a.label("trigger_flash")
    a.adds_imm3(0, 6, 1)              # flash_btn = k + 1
    a.strb_imm(0, 4, 3)
    a.ldr_lit(0, RAM_TICK_MS); a.ldr_imm(0, 0, 0)
    a.str_imm(0, 4, 4)                # flash_tick
    a.bl(VA_HELPER_PRESET_SYNC_UI)

    a.label("ret")
    a.pop([3, 4, 5, 6, 7], pc=True)
    return a.build()[0]


def main():
    with open(SRC_ORIG_BIN, "rb") as f:
        orig = f.read()
    assert len(orig) == TOTAL_SIZE and hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5

    with open(SRC_V182_BIN, "rb") as f:
        v182 = f.read()
    assert len(v182) == TOTAL_SIZE
    assert hashlib.md5(v182[:BODY_SIZE]).hexdigest() == V182_BODY_MD5
    assert hashlib.md5(v182).hexdigest() == V182_FULL_MD5

    out = bytearray(v182)

    def write_free(va: int, blob: bytes, name: str):
        off = va - FLASH_BASE
        assert all(b == 0xFF for b in out[off:off + len(blob)]), f"{name} @ 0x{va:08X} overlaps non-FF Flash!"
        out[off:off + len(blob)] = blob
        print(f"  [FREE] 0x{va:08X}..0x{va+len(blob)-1:08X} ({len(blob):4d} B): {name}")

    def patch_exact(va: int, expected: bytes, repl: bytes, desc: str):
        assert len(expected) == len(repl)
        off = va - FLASH_BASE
        got = bytes(out[off:off + len(expected)])
        assert got == expected, f"Mismatch at 0x{va:08X} ({desc}): got {got.hex()} != exp {expected.hex()}"
        out[off:off + len(repl)] = repl
        print(f"  [HOOK] 0x{va:08X} ({len(repl)} B): {desc}")

    # 1) Write strings & 7-glyph 4bpp regular font (预存入清除应用, fallback=0x0806FFD0)
    write_free(VA_STR_PRESET_TITLE, "预设\0".encode("utf-8"), "STR_PRESET_TITLE")
    slot_strs = bytearray()
    for i in range(1, 7):
        b = f"预设{i}\0".encode("utf-8")
        assert len(b) <= 8
        slot_strs.extend(b + b"\x00" * (8 - len(b)))
    write_free(VA_STR_PRESET_SLOTS, bytes(slot_strs), "STR_PRESET_SLOTS[1..6]")
    write_free(VA_STR_ACT_SAVE,  "存入\0".encode("utf-8"), "STR_ACT_SAVE")
    write_free(VA_STR_ACT_CLEAR, "清除\0".encode("utf-8"), "STR_ACT_CLEAR")
    write_free(VA_STR_ACT_APPLY, "应用\0".encode("utf-8"), "STR_ACT_APPLY")

    font_blob = v18p.build_custom_4bpp_font(
        VA_FONT_PRESET_20,
        list("预存入清除应用"),
        px_height=20,
        line_height=24,
        base_line=5,
        weight=400,
    )
    assert VA_FONT_PRESET_20 + len(font_blob) <= VA_STUB_V19_EEPROM_PACK, (
        f"FONT_PRESET_20 too large: {len(font_blob)} B"
    )
    write_free(VA_FONT_PRESET_20, font_blob, "FONT_PRESET_20 (7 CN glyphs, 4bpp regular)")

    # 2) Write all v1.9 stubs & helpers
    blobs = [
        (VA_STUB_V19_EEPROM_PACK,    build_v19_eeprom_pack(),       "STUB_V19_EEPROM_PACK"),
        (VA_STUB_V19_EEPROM_UNPACK,  build_v19_eeprom_unpack(),     "STUB_V19_EEPROM_UNPACK"),
        (VA_STUB_RF_SEND_AND_SAVE,   build_rf_send_and_save(),      "STUB_RF_SEND_AND_SAVE"),
        (VA_STUB_ERASE_PRESERVE,     build_erase_preserve_presets(),"STUB_ERASE_PRESERVE"),
        (VA_HELPER_PRESET_COMMIT,    build_helper_preset_commit(),  "HELPER_PRESET_COMMIT"),
        (VA_STUB_TOUCH_PRESS_V19,    build_stub_touch_press_v19(),  "STUB_TOUCH_PRESS_V19"),
        (VA_STUB_DRAWER_OPEN_RESET,  build_stub_drawer_open_reset(),"STUB_DRAWER_OPEN_RESET"),
        (VA_STUB_BAR_PRE_CLEAR_V19,  build_stub_bar_pre_clear_v19(),"STUB_BAR_PRE_CLEAR_V19"),
        (VA_STUB_DRAWER_PRESET_INIT, build_stub_drawer_preset_init(),"STUB_DRAWER_PRESET_INIT"),
        (VA_STUB_MENU_CLOSE_V19,     build_stub_menu_close_v19(),   "STUB_MENU_CLOSE_V19"),
        (VA_STUB_POLL_V19_TAIL,      build_stub_poll_v19_tail(),    "STUB_POLL_V19_TAIL"),
        (VA_HELPER_PRESET_SYNC_UI,   build_helper_preset_sync_ui(), "HELPER_PRESET_SYNC_UI"),
        (VA_HELPER_PRESET_BUILD,     build_helper_preset_build(),   "HELPER_PRESET_BUILD"),
        (VA_HELPER_PRESET_HIDE,      build_helper_preset_hide(),    "HELPER_PRESET_HIDE"),
        (VA_HELPER_PRESET_SAVE,      build_helper_preset_save(),    "HELPER_PRESET_SAVE"),
        (VA_HELPER_PRESET_CLEAR,     build_helper_preset_clear(),   "HELPER_PRESET_CLEAR"),
        (VA_HELPER_PRESET_APPLY,     build_helper_preset_apply(),   "HELPER_PRESET_APPLY"),
        (VA_CB_DRAWER_PRESET_OPEN,   build_cb_drawer_preset_open(), "CB_DRAWER_PRESET_OPEN"),
        (VA_CB_PRESET_BACK,          build_cb_preset_back(),        "CB_PRESET_BACK"),
        (VA_CB_PRESET_SLOT,          build_cb_preset_slot(),        "CB_PRESET_SLOT"),
        (VA_CB_PRESET_ACT,           build_cb_preset_act(),         "CB_PRESET_ACT"),
    ]
    for idx, (va, blob, name) in enumerate(blobs):
        if idx + 1 < len(blobs):
            nxt_va = blobs[idx + 1][0]
            assert va + len(blob) <= nxt_va, f"{name} overflows into {blobs[idx+1][2]}: 0x{va+len(blob):08X} > 0x{nxt_va:08X}"
        write_free(va, blob, name)

    # 3) Apply Hooks
    # 3a) Stock EEPROM wear-leveling 25 (0x19) -> 23 (0x17) slots, freeing 0x0800BF30..0x0800BFFF (208 B)
    patch_exact(0x0801FF32, b"\x19\x28", b"\x17\x28", "EEPROM wear-level wrap cmp r0, #0x19 -> #0x17")
    patch_exact(0x080239B6, b"\x19\x21", b"\x17\x21", "EEPROM boot scan movs r1, #0x19 -> #0x17")

    # 3b) Hook all 3 stock Sector 2 erase calls -> STUB_ERASE_PRESERVE (preserves 128 B presets!)
    for va in (0x0800D338, 0x0801FF36, 0x08023A9E):
        patch_exact(va, enc_bl(va, FN_FLASH_ERASE_SEC2), enc_bl(va, VA_STUB_ERASE_PRESERVE),
                    f"Preserve presets across Sector 2 erase @ 0x{va:08X}")

    # 3c) Chain TX modlamp pack/unpack around v1.8.2 EEPROM hooks + dirty flag on 3 modlamp RF sites
    patch_exact(0x0801FEFC, enc_bl(0x0801FEFC, VA_V182_STUB_EXT_PACK), enc_bl(0x0801FEFC, VA_STUB_V19_EEPROM_PACK), "EEPROM pack #1")
    patch_exact(0x0802A20E, enc_bl(0x0802A20E, VA_V182_STUB_EXT_PACK), enc_bl(0x0802A20E, VA_STUB_V19_EEPROM_PACK), "EEPROM pack #2")
    patch_exact(0x08023A18, enc_bl(0x08023A18, VA_V182_STUB_EXT_UNPACK), enc_bl(0x08023A18, VA_STUB_V19_EEPROM_UNPACK), "EEPROM unpack")
    for va in (0x0809D62A, 0x0809E134, 0x0809E1D0):
        patch_exact(va, enc_bl(va, FN_RF_SEND_A9), enc_bl(va, VA_STUB_RF_SEND_AND_SAVE), f"Modlamp RF+save @ 0x{va:08X}")

    # 3d) Bottom-edge touch fix: y >= 152 (0x98), non-blocking pass_orig, 10px drag + lv_indev_reset, preset_open bypass
    patch_exact(0x080A329C, b"\x8a\x2f", b"\x98\x2f", "Bottom drawer strip y >= 138 -> y >= 152 (20px)")
    patch_exact(0x080A332C, enc_bw(0x080A332C, 0x080A3422), enc_bw(0x080A332C, 0x080A3418), "Bottom first press -> pass_orig")
    patch_exact(0x080A3350, b"\x08\x28", b"\x0a\x28", "Bottom upward drag threshold 8px -> 10px")
    patch_exact(0x080A335E, enc_bl(0x080A335E, VA_V18_HELPER_DRAWER_OPEN), enc_bl(0x080A335E, VA_STUB_DRAWER_OPEN_RESET), "Reset indev before drawer open")
    patch_exact(0x080A3376, enc_bw(0x080A3376, 0x080A3422), enc_bw(0x080A3376, 0x080A3418), "Bottom hold/tap -> pass_orig")
    patch_exact(0x08049730, enc_bl(0x08049730, VA_V18_STUB_TOUCH_PRESS), enc_bl(0x08049730, VA_STUB_TOUCH_PRESS_V19), "Bypass drawer touch when preset_open")

    # 3e) Drawer bottom-left "预设" button, MENU close, Poll tail, BAR pre-clear
    patch_exact(0x080A2F36, enc_bl(0x080A2F36, FN_LV_GRP_REM_OBJ), enc_bl(0x080A2F36, VA_STUB_DRAWER_PRESET_INIT), "Init drawer 预设 button")
    patch_exact(0x0809D4C2, enc_bl(0x0809D4C2, VA_V18_STUB_MENU_CLOSE), enc_bl(0x0809D4C2, VA_STUB_MENU_CLOSE_V19), "MENU close preset first")
    for va in (0x080A37F4, 0x080A3852, 0x080A3A3A):
        patch_exact(va, enc_bw(va, FN_MAIN_POLL_ORIG), enc_bw(va, VA_STUB_POLL_V19_TAIL), f"Poll tail @ 0x{va:08X}")
    patch_exact(0x080250B0, enc_bl(0x080250B0, VA_V181_STUB_BAR_PRE_CLEAR), enc_bl(0x080250B0, VA_STUB_BAR_PRE_CLEAR_V19), "BAR pre-clear preset state")

    # 4) Recompute Body MD5
    body_md5 = hashlib.md5(out[:BODY_SIZE]).digest()
    out[BODY_SIZE:BODY_SIZE + 16] = body_md5
    full_md5 = hashlib.md5(out).hexdigest()

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(out)

    diff_vs_v182 = sum(1 for a, b in zip(v182[:BODY_SIZE], out[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], out[:BODY_SIZE]) if a != b)
    x5_diff = sum(1 for a, b in zip(v182[0x0A0000:BODY_SIZE], out[0x0A0000:BODY_SIZE]) if a != b)
    assert x5_diff == 0
    last_va = blobs[-1][0] + len(blobs[-1][1])
    free_flash = 0x080AC000 - last_va

    report = (
        f"Godox iT32 V1.18 Beta v1.9 — 6-Preset Manager + TX Modlamp Persistence + Bottom-Edge Touch Fix\n"
        f"==============================================================================================\n"
        f"Base:     releases/v1.8.2/iT32_V1.18.bin (Body MD5: {V182_BODY_MD5})\n"
        f"Output:   beta/v1.9_preset/iT32_V1.18.bin\n"
        f"Body MD5: {body_md5.hex()}\n"
        f"Full MD5: {full_md5}\n"
        f"Delta vs v1.8.2: +{diff_vs_v182} B (incl. 7-glyph 4bpp font {len(font_blob)} B)\n"
        f"Delta vs orig:   {diff_vs_orig} B\n"
        f"X5 sub-fw diff:  {x5_diff} B\n"
        f"Boot SRAM clear ceiling: 0x2001FF78 (UNCHANGED)\n"
        f"Free Flash remaining:    {free_flash} B ({free_flash/1024:.2f} KB, from 0x{last_va:08X})\n"
    )
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write(report)
    print("\n" + report)


if __name__ == "__main__":
    main()
