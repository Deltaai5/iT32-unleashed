#!/usr/bin/env python3
"""
Godox iT32 V1.18 Combined Patcher — Modeling Lamp Edition V3 (3-Row Popup UI + Back Button):
  Builds on top of verified `patched_512_5grp_step01_rear/iT32_V1.18.bin`,
  keeping V1 (`patched_512_5grp_step01_rear_modlamp/`) and V2 (`..._modlamp_v2/`) 100% untouched.

  UI Layout Upgrade (matching user sketch on 320x172 screen):
    - Full-screen dark dim backdrop (320x172, opa=0xB4) — tap outside / Back button / short MENU closes.
    - Centered official dark rounded card (0x0805712C, 290x152 px, style=1):
        * Row 1 (Header, y=8..44):
            - Left: Official Back button (44x36 at x=+8, y=+8) with Godox native 4bpp
              back-arrow icon font 0x08087910 (U+E692, 25x21 px) -> closes popup on click.
            - Middle-Right (shifted right): Group title ("%c 造型灯" / "%c Model") at x=+64, y=+16
              + Official orange Toggle-Switch (53x29) at TOP_RIGHT x=-14, y=+12.
        * Row 2 (Brightness, y=56..88, auto-shown when ON / auto-hidden when OFF):
            - Left: Godox orange flat-bar slider (212x32 at x=+14, y=+56, range 1..10,
              track #282828, fill #FD9F0A, transparent knob).
            - Right: Numeric brightness label ("%d", 1..10) at TOP_RIGHT x=-14, y=+61.
        * Row 3 (Reserved bottom row, y=98..144, ~46 px clean empty space):
            - Pre-reserved for future per-group sliders (e.g., Remote Zoom).
    - All V1/V2 functionality preserved 100% (MENU short/long-press, Canon/Non-Canon/Multi,
      400ms BAR double-tap, +/- isolation, 2.4G 0xD3 & 0xD1, X5 sub-firmwares 0 B modified).
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_REAR_BIN = os.path.join(ROOT, "patched_512_5grp_step01_rear", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "patched_512_5grp_step01_rear_modlamp_v3")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
REAR_BODY_MD5 = "62506085c66f6b91ef7c01222a450de2"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# ---- SRAM Layout (0x2001FE84 .. 0x2001FEFF, cleared at boot by 0x0809D100) ----
SRAM_BASE            = 0x2001FE84
SRAM_PENDING_LONG    = 0x2001FE84  # +0x00 u8
SRAM_PENDING_CLOSE   = 0x2001FE85  # +0x01 u8
SRAM_POPUP_OPEN      = 0x2001FE86  # +0x02 u8
SRAM_POPUP_GRP       = 0x2001FE87  # +0x03 u8
SRAM_TX_MOD_LAMP     = 0x2001FE88  # +0x04 u8[5]
SRAM_LAST_TAP_GRP_P1 = 0x2001FE8D  # +0x09 u8
SRAM_LAST_TAP_TICK   = 0x2001FE90  # +0x0C u32
SRAM_POPUP_BG        = 0x2001FE94  # +0x10 lv_obj_t*
SRAM_POPUP_CARD      = 0x2001FE98  # +0x14 lv_obj_t*
SRAM_POPUP_LBL       = 0x2001FE9C  # +0x18 lv_obj_t*
SRAM_POPUP_SW        = 0x2001FEA0  # +0x1C lv_obj_t*
SRAM_TX_MOD_BRIGHT   = 0x2001FEA4  # +0x20 u8[5]
SRAM_POPUP_SLD       = 0x2001FEAC  # +0x28 lv_obj_t*
SRAM_POPUP_VAL_LBL   = 0x2001FEB0  # +0x2C lv_obj_t*
SRAM_POPUP_BACK_BTN  = 0x2001FEB4  # +0x30 lv_obj_t*
SRAM_CLEAR_END       = 0x2001FF00

# ---- Flash Allocation (inside free 0xFF Flash 0x0809D400 .. 0x0809E3FF) ----
VA_STUB_MENU_LONG_ISR   = 0x0809D400
VA_STUB_KEY_RELEASE     = 0x0809D440
VA_STUB_MAIN_POLL       = 0x0809D4A0
VA_HELPER_IS_GRP_ACTIVE = 0x0809D500
VA_HELPER_SET_LOCAL_LED = 0x0809D550
VA_HELPER_MENU_EXEC     = 0x0809D580

VA_STR_FMT_CN           = 0x0809DBD0  # "%c \xe9\x80\xa0\xe5\x9e\x8b\xe7\x81\xaf\0"
VA_STR_FMT_EN           = 0x0809DBE0  # "%c Model\0"
VA_STR_FMT_VAL          = 0x0809DBEC  # "%d\0"
VA_STR_ICON_BACK        = 0x0809DBF0  # "\xee\x9a\x92\0" (U+E692 in font 0x08087910)
VA_STR_EMPTY            = 0x0809DBF8  # "\0"

VA_STUB_POPUP_INIT      = 0x0809DC00
VA_HELPER_POPUP_SYNC_SW = 0x0809DEA0
VA_HELPER_POPUP_OPEN    = 0x0809DFA0
VA_HELPER_POPUP_HIDE    = 0x0809E040
VA_CB_POPUP_BG          = 0x0809E080
VA_CB_POPUP_BACK        = 0x0809E0C0
VA_CB_POPUP_SW          = 0x0809E0F0
VA_CB_POPUP_SLD         = 0x0809E170
VA_HELPER_DOUBLE_TAP    = 0x0809E220
VA_STUB_CARD_TAP        = 0x0809E290
VA_STUB_SLIDER_CLICK    = 0x0809E2C0
VA_STUB_PM_RESET_TAP    = 0x0809E2F0

# ---- Stock Firmware Symbols ----
FN_MENU_SHORT        = 0x080209F8
FN_RF_SEND_A9        = 0x08022DBC
FN_MAIN_POLL_ORIG    = 0x080273D0
FN_DELAY_US          = 0x08036C28
FN_LV_SLD_GET_VAL    = 0x08041918
FN_LV_SLD_SET_RNG    = 0x0804193C
FN_LV_SLD_SET_VAL    = 0x080419D8
FN_LV_COLOR_BLACK    = 0x08042868
FN_LV_COLOR_HEX      = 0x08042A7C
FN_LV_COLOR_WHITE    = 0x08042B7A
FN_LV_EVT_CODE       = 0x08047854
FN_LV_EVT_TARGET     = 0x0804785C
FN_LV_EVT_CURR_TGT   = 0x080478CC
FN_LV_GRP_REM_OBJ    = 0x0804860C
FN_LV_LBL_SET_FMT    = 0x0804AC0A
FN_LV_OBJ_ADD_EVT    = 0x0804B6F0
FN_LV_OBJ_ADD_FLAG   = 0x0804B792
FN_LV_OBJ_ADD_STATE  = 0x0804B806
FN_LV_OBJ_ALIGN      = 0x0804B8CA
FN_LV_OBJ_CLR_FLAG   = 0x0804C0BE
FN_LV_OBJ_CLR_STATE  = 0x0804C138
FN_LV_OBJ_CREATE     = 0x0804C1E0
FN_LV_OBJ_HAS_STATE  = 0x0804DD18
FN_LV_OBJ_IS_VALID   = 0x0804E4B4
FN_LV_OBJ_SET_SIZE   = 0x0804FAE0
FN_LV_SET_BG_COLOR   = 0x0804FDC8
FN_LV_SET_BG_OPA     = 0x0804FDE0
FN_LV_SET_BORDER_W   = 0x0804FE0C
FN_LV_SET_PAD_ALL    = 0x0804FE82
FN_LV_SET_RADIUS     = 0x0804FED8
FN_LV_SLD_CREATE     = 0x08051158
FN_UI_CREATE_CARD    = 0x0805712C
FN_UI_CREATE_LABEL   = 0x0805745C
FN_UI_CREATE_SWITCH  = 0x08057794
ADDR_FONT_MAIN       = 0x0806FFD0  # Official CN/EN text font (24px)
ADDR_FONT_BACK_ICON  = 0x08087910  # Official Godox Back-Arrow icon font (U+E692, 25x21px)

# Stock RAM Addresses
RAM_START_RF         = 0x200000C9
RAM_LANG_IDX         = 0x200000D8
RAM_SYS_MODE         = 0x20000828
RAM_MOD_LAMP_ON      = 0x20000AE8
RAM_MOD_LAMP_BRIGHT  = 0x20000AE9
RAM_SEL_GRP          = 0x20000AEA
RAM_SYNC_MODE        = 0x20000AF9
RAM_GRP_MODE         = 0x20000AFA
RAM_GRP_EN           = 0x20000B3C
RAM_LOCK_KEY         = 0x20000B86
RAM_UI_MGR           = 0x20000BDC
RAM_TOUCH_LOCK       = 0x20000BDE
RAM_DC0_INIT_FLAG    = 0x20000DC0
RAM_LV_TICK_MS       = 0x20001104
RAM_CFG_TABLE        = 0x2000152C

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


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
    def mvn_imm(self, rd: int, imm8: int):
        assert 0 <= rd <= 12 and 0 <= imm8 <= 255
        self.w(0xF06F, (rd << 8) | imm8)
    def cmp_imm(self, rn: int, imm8: int):
        if 0 <= rn <= 7: self.h(0x2800 | (rn << 8) | imm8)
        else: self.w(0xF1B0 | rn, 0x0F00 | imm8)
    def cmp_reg(self, rn: int, rm: int):
        if rn <= 7 and rm <= 7: self.h(0x4280 | (rm << 3) | rn)
        else: self.h(0x4500 | (((rn >> 3) & 1) << 7) | (rm << 3) | (rn & 7))
    def tst_imm(self, rn: int, imm8: int): self.w(0xF010 | rn, 0x0F00 | imm8)
    def and_imm(self, rd: int, rn: int, imm8: int): self.w(0xF000 | rn, (rd << 8) | imm8)
    def lsls_imm(self, rd: int, rm: int, imm5: int): self.h(0x0000 | (imm5 << 6) | (rm << 3) | rd)
    def adds_imm3(self, rd: int, rn: int, imm3: int): self.h(0x1C00 | (imm3 << 6) | (rn << 3) | rd)
    def adds_imm8(self, rdn: int, imm8: int): self.h(0x3000 | (rdn << 8) | imm8)
    def adds_reg(self, rd: int, rn: int, rm: int): self.h(0x1800 | (rm << 6) | (rn << 3) | rd)
    def subs_imm3(self, rd: int, rn: int, imm3: int): self.h(0x1E00 | (imm3 << 6) | (rn << 3) | rd)
    def subs_reg(self, rd: int, rn: int, rm: int): self.h(0x1A00 | (rm << 6) | (rn << 3) | rd)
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
    def ldrb_imm(self, rt: int, rn: int, imm: int = 0):
        if rt <= 7 and rn <= 7 and imm <= 31: self.h(0x7800 | (imm << 6) | (rn << 3) | rt)
        else: self.w(0xF890 | rn, (rt << 12) | imm)
    def strb_imm(self, rt: int, rn: int, imm: int = 0):
        if rt <= 7 and rn <= 7 and imm <= 31: self.h(0x7000 | (imm << 6) | (rn << 3) | rt)
        else: self.w(0xF880 | rn, (rt << 12) | imm)
    def ldrb_reg(self, rt: int, rn: int, rm: int): self.h(0x5C00 | (rm << 6) | (rn << 3) | rt)
    def strb_reg(self, rt: int, rn: int, rm: int): self.h(0x5400 | (rm << 6) | (rn << 3) | rt)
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
# Zone 1 Stubs: MENU Key & Modeling Lamp Core (identical verified logic)
# ============================================================================

def build_stub_menu_long_isr() -> tuple[bytes, int]:
    a = ThumbAsm(VA_STUB_MENU_LONG_ISR)
    a.cmp_imm(1, 0x32); a.bcc("lo", "done")
    a.cmp_imm(0, 0); a.bcc("ne", "done")
    a.strb_imm(3, 7, 1)
    a.ldrb_imm(0, 5, 0); a.tst_imm(0, 2); a.bcc("eq", "done")
    a.ldr_lit(2, RAM_LOCK_KEY); a.ldrb_imm(0, 2, 0); a.cmp_imm(0, 0); a.bcc("ne", "done")
    a.ldr_lit(2, SRAM_PENDING_LONG); a.strb_imm(3, 2, 0)
    a.label("done"); a.b_w(0x0801E17E)
    return a.build()


def build_stub_key_release() -> tuple[bytes, int]:
    a = ThumbAsm(VA_STUB_KEY_RELEASE)
    a.cmp_imm(10, 4); a.bcc("eq", "is_menu")
    a.cmp_imm(10, 1); a.bx(14)
    a.label("is_menu")
    a.push([4], lr=True)
    a.cmp_imm(0, 0); a.bcc("ne", "menu_done")
    a.ldrb_imm(2, 5, 0); a.tst_imm(2, 2); a.bcc("eq", "menu_done")
    a.ldr_lit(4, RAM_LOCK_KEY); a.ldrb_imm(2, 4, 0); a.cmp_imm(2, 0); a.bcc("ne", "menu_done")
    a.ldr_lit(4, SRAM_POPUP_OPEN); a.ldrb_imm(2, 4, 0); a.cmp_imm(2, 0); a.bcc("eq", "call_orig_menu")
    a.movs(2, 1); a.ldr_lit(4, SRAM_PENDING_CLOSE); a.strb_imm(2, 4, 0); a.b("menu_done")
    a.label("call_orig_menu"); a.bl(FN_MENU_SHORT)
    a.label("menu_done"); a.cmp_imm(10, 1); a.pop([4], pc=True)
    return a.build()


def build_stub_main_poll() -> tuple[bytes, int]:
    a = ThumbAsm(VA_STUB_MAIN_POLL)
    a.ldr_lit(0, SRAM_BASE)
    a.ldrb_imm(1, 0, 0); a.ldrb_imm(2, 0, 1)
    a.cmp_imm(1, 0); a.bcc("ne", "do_work")
    a.cmp_imm(2, 0); a.bcc("ne", "do_work")
    a.b_w(FN_MAIN_POLL_ORIG)
    a.label("do_work")
    a.push([4], lr=True); a.mov(4, 0); a.movs(3, 0)
    a.ldrb_imm(2, 4, 1); a.cmp_imm(2, 0); a.bcc("eq", "chk_long")
    a.strb_imm(3, 4, 1); a.bl(VA_HELPER_POPUP_HIDE)
    a.label("chk_long")
    a.ldrb_imm(1, 4, 0); a.cmp_imm(1, 0); a.bcc("eq", "tail")
    a.movs(3, 0); a.strb_imm(3, 4, 0); a.bl(VA_HELPER_MENU_EXEC)
    a.label("tail"); a.pop([4], lr=True); a.b_w(FN_MAIN_POLL_ORIG)
    return a.build()


def build_helper_is_grp_active() -> tuple[bytes, int]:
    a = ThumbAsm(VA_HELPER_IS_GRP_ACTIVE)
    a.ldr_lit(1, RAM_SYNC_MODE); a.ldrb_imm(2, 1, 0); a.and_imm(2, 2, 3)
    a.cmp_imm(2, 2); a.bcc("eq", "is_multi")
    a.ldr_lit(1, RAM_GRP_MODE); a.ldrb_reg(2, 1, 0); a.cmp_imm(2, 2); a.bcc("eq", "ret0")
    a.movs(0, 1); a.bx(14)
    a.label("is_multi")
    a.ldr_lit(1, RAM_GRP_EN); a.ldrb_reg(2, 1, 0); a.cmp_imm(2, 1); a.bcc("ne", "ret0")
    a.movs(0, 1); a.bx(14)
    a.label("ret0"); a.movs(0, 0); a.bx(14)
    return a.build()


def build_helper_set_local_led() -> tuple[bytes, int]:
    a = ThumbAsm(VA_HELPER_SET_LOCAL_LED)
    a.ldr_lit(1, RAM_MOD_LAMP_ON); a.strb_imm(0, 1, 0)
    a.ldr_lit(1, RAM_CFG_TABLE); a.strb_imm(0, 1, 0x11)
    a.bx(14)
    return a.build()


def build_helper_menu_exec() -> tuple[bytes, int]:
    a = ThumbAsm(VA_HELPER_MENU_EXEC)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)
    a.ldr_lit(0, RAM_SYS_MODE); a.ldrb_imm(0, 0, 0); a.cmp_imm(0, 3); a.bcc("eq", "tx_mode")
    a.ldr_lit(1, RAM_MOD_LAMP_ON); a.ldrb_imm(0, 1, 0); a.cmp_imm(0, 0); a.bcc("ne", "local_off")
    a.movs(0, 1); a.b("local_apply")
    a.label("local_off"); a.movs(0, 0)
    a.label("local_apply"); a.bl(VA_HELPER_SET_LOCAL_LED); a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)

    a.label("tx_mode")
    a.ldr_lit(0, RAM_START_RF); a.ldrb_imm(4, 0, 0); a.ldr_lit(9, SRAM_TX_MOD_LAMP)
    a.cmp_imm(4, 0); a.bcc("ne", "non_canon_self")
    a.movs(5, 1); a.b("scan_start")
    a.label("non_canon_self"); a.movs(0, 0); a.bl(VA_HELPER_IS_GRP_ACTIVE); a.mov(5, 0)

    a.label("scan_start")
    a.movs(6, 0); a.movs(7, 0)
    a.cmp_imm(5, 0); a.bcc("eq", "scan_rf_init")
    a.movs(6, 1)
    a.ldr_lit(0, RAM_MOD_LAMP_ON); a.ldrb_imm(0, 0, 0); a.cmp_imm(0, 0); a.bcc("ne", "scan_rf_init")
    a.movs(7, 1)

    a.label("scan_rf_init"); a.mov(8, 4)
    a.label("scan_rf_loop")
    a.cmp_imm(8, 5); a.bcc("hs", "scan_done")
    a.mov(0, 8); a.bl(VA_HELPER_IS_GRP_ACTIVE); a.cmp_imm(0, 0); a.bcc("eq", "scan_rf_next")
    a.movs(6, 1); a.mov(0, 8); a.mov(1, 9); a.ldrb_reg(2, 1, 0); a.cmp_imm(2, 0); a.bcc("ne", "scan_rf_next")
    a.movs(7, 1)
    a.label("scan_rf_next"); a.mov(0, 8); a.adds_imm3(0, 0, 1); a.mov(8, 0); a.b("scan_rf_loop")

    a.label("scan_done"); a.cmp_imm(6, 0); a.bcc("eq", "tx_exit")
    a.cmp_imm(5, 0); a.bcc("eq", "apply_rf_init")
    a.mov(0, 7); a.bl(VA_HELPER_SET_LOCAL_LED)

    a.label("apply_rf_init"); a.mov(8, 4)
    a.label("apply_rf_loop")
    a.cmp_imm(8, 5); a.bcc("hs", "apply_done")
    a.mov(0, 8); a.bl(VA_HELPER_IS_GRP_ACTIVE); a.cmp_imm(0, 0); a.bcc("eq", "apply_rf_next")
    a.mov(0, 8); a.mov(1, 9); a.strb_reg(7, 1, 0)
    a.mov(0, 8); a.movs(1, 0xD3); a.mov(2, 7); a.bl(FN_RF_SEND_A9)
    a.movw(0, 0x1F4); a.bl(FN_DELAY_US)
    a.label("apply_rf_next"); a.mov(0, 8); a.adds_imm3(0, 0, 1); a.mov(8, 0); a.b("apply_rf_loop")

    a.label("apply_done")
    a.ldr_lit(0, SRAM_POPUP_OPEN); a.ldrb_imm(0, 0, 0); a.cmp_imm(0, 0); a.bcc("eq", "tx_exit")
    a.bl(VA_HELPER_POPUP_SYNC_SW)

    a.label("tx_exit"); a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()


# ============================================================================
# Zone 2 Stubs: Native 3-Row LVGL Popup V3 (Back Button + Modeling + Reserved Row 3)
# ============================================================================

def build_stub_popup_init() -> tuple[bytes, int]:
    """
    0x0809DC00 — Pre-creates 3-row modal card (290x152) on tx_scr (320x172):
      Row 1 (y=8..44)  : Back btn (44x36 @ +8,+8, official icon 0x08087910 U+E692)
                         | Title ("%c 造型灯" @ +64,+16) | Toggle-Switch (53x29 @ TOP_RIGHT -14,+12)
      Row 2 (y=56..88) : Orange flat-bar Slider (212x32 @ +14,+56, 1..10) | Value "%d" (@ TOP_RIGHT -14,+61)
      Row 3 (y=98..144): Cleanly reserved empty row (~46px) for future per-group sliders!
    """
    a = ThumbAsm(VA_STUB_POPUP_INIT)
    a.push([4, 5, 6, 7], lr=True)   # 20 B
    a.sub_sp(0x14)                  # +20 B = 40 B (8-byte SP aligned!)

    # Original instruction at 0x0805E00A..0x0805E00D: [0x20000DC0] = 0
    a.movs(7, 0)
    a.ldr_lit(0, RAM_DC0_INIT_FLAG)
    a.strb_imm(7, 0, 0)

    a.ldr_lit(6, SRAM_BASE)         # r6 = 0x2001FE84
    a.strb_imm(7, 6, 2)             # popup_open = 0
    a.strb_imm(7, 6, 9)             # last_tap_grp_p1 = 0

    a.ldr_lit(0, RAM_UI_MGR)
    a.ldr_imm(0, 0, 0x78)           # tx_scr
    a.cmp_imm(0, 0)
    a.bcc_w("eq", "init_done")

    # 1) popup_bg = lv_obj_create(tx_scr) (320x172 dark semi-transparent backdrop)
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(4, 0)
    a.str_imm(4, 6, 0x10)           # [0x2001FE94] = popup_bg

    a.mov(0, 4); a.movw(1, 320); a.movs(2, 172); a.bl(FN_LV_OBJ_SET_SIZE)
    a.mov(0, 4); a.movs(1, 9); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ALIGN)
    a.mov(0, 4); a.movs(1, 0); a.movs(2, 0); a.bl(FN_LV_SET_RADIUS)
    a.mov(0, 4); a.movs(1, 0); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_W)
    a.bl(FN_LV_COLOR_BLACK); a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.mov(0, 4); a.movs(1, 0xB4); a.movs(2, 0); a.bl(FN_LV_SET_BG_OPA)
    a.mov(0, 4); a.movs(1, 0x10); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 4); a.movs(1, 0x03); a.bl(FN_LV_OBJ_ADD_FLAG)   # HIDDEN | CLICKABLE
    a.mov(0, 4); a.ldr_lit(1, VA_CB_POPUP_BG | 1); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)

    # 2) popup_card = FN_UI_CREATE_CARD(popup_bg, CENTER=9, 0, 0, w=290, h=152, style=1)
    a.movw(0, 290); a.str_imm(0, 13, 0)
    a.movs(0, 152); a.str_imm(0, 13, 4)
    a.movs(0, 1);   a.str_imm(0, 13, 8)
    a.mov(0, 4); a.movs(1, 9); a.movs(2, 0); a.movs(3, 0)
    a.bl(FN_UI_CREATE_CARD)
    a.mov(5, 0)                     # r5 = popup_card
    a.str_imm(5, 6, 0x14)           # [0x2001FE98] = popup_card
    a.mov(0, 5); a.movs(1, 0x10); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 5); a.bl(FN_LV_GRP_REM_OBJ)

    # 3) Row 1 Left: popup_back_btn (44x36 @ TOP_LEFT +8,+8) + official Back Icon U+E692 (0x08087910)
    a.movs(0, 44); a.str_imm(0, 13, 0)
    a.movs(0, 36); a.str_imm(0, 13, 4)
    a.movs(0, 1);  a.str_imm(0, 13, 8)
    a.mov(0, 5); a.movs(1, 1); a.movs(2, 8); a.movs(3, 8)   # TOP_LEFT (+8, +8)
    a.bl(FN_UI_CREATE_CARD)
    a.mov(4, 0)                     # r4 = popup_back_btn
    a.str_imm(4, 6, 0x30)           # [0x2001FEB4] = popup_back_btn
    a.mov(0, 4); a.movs(1, 0x10); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 4); a.ldr_lit(1, VA_CB_POPUP_BACK | 1); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)

    # Back icon label centered inside popup_back_btn (font 0x08087910, U+E692, white)
    a.bl(FN_LV_COLOR_WHITE); a.str_imm(0, 13, 4)
    a.ldr_lit(0, ADDR_FONT_BACK_ICON); a.str_imm(0, 13, 0)
    a.ldr_lit(0, VA_STR_ICON_BACK);    a.str_imm(0, 13, 8)
    a.mov(0, 4); a.movs(1, 9); a.movs(2, 0); a.movs(3, 0)   # LV_ALIGN_CENTER (0, 0)
    a.bl(FN_UI_CREATE_LABEL)

    # 4) Row 1 Mid-Right (shifted right): popup_lbl (TOP_LEFT x=+64, y=+16)
    a.bl(FN_LV_COLOR_WHITE); a.str_imm(0, 13, 4)
    a.ldr_lit(0, ADDR_FONT_MAIN); a.str_imm(0, 13, 0)
    a.ldr_lit(0, VA_STR_EMPTY);   a.str_imm(0, 13, 8)
    a.mov(0, 5); a.movs(1, 1); a.movs(2, 64); a.movs(3, 16)
    a.bl(FN_UI_CREATE_LABEL)
    a.str_imm(0, 6, 0x18)           # [0x2001FE9C] = popup_lbl

    # 5) Row 1 Right: popup_sw (TOP_RIGHT x=-14, y=+12, w=53, h=29)
    a.movs(0, 0x35); a.str_imm(0, 13, 0)
    a.movs(0, 0x1D); a.str_imm(0, 13, 4)
    a.mov(0, 5); a.movs(1, 3); a.mvn_imm(2, 13); a.movs(3, 12)  # TOP_RIGHT (-14, +12)
    a.bl(FN_UI_CREATE_SWITCH)
    a.mov(4, 0)
    a.str_imm(4, 6, 0x1C)           # [0x2001FEA0] = popup_sw
    a.mov(0, 4); a.ldr_lit(1, VA_CB_POPUP_SW | 1); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)

    # 6) Row 2 Left: popup_sld (212x32 @ TOP_LEFT x=+14, y=+56, range 1..10)
    a.mov(0, 5); a.bl(FN_LV_SLD_CREATE)
    a.mov(4, 0)                     # r4 = popup_sld
    a.str_imm(4, 6, 0x28)           # [0x2001FEAC] = popup_sld

    a.mov(0, 4); a.movs(1, 212); a.movs(2, 32); a.bl(FN_LV_OBJ_SET_SIZE)
    a.mov(0, 4); a.movs(1, 1); a.movs(2, 14); a.movs(3, 56); a.bl(FN_LV_OBJ_ALIGN)  # TOP_LEFT (+14, +56)
    a.mov(0, 4); a.movs(1, 1); a.movs(2, 10); a.bl(FN_LV_SLD_SET_RNG)

    # Radius 8 on MAIN & INDICATOR
    a.mov(0, 4); a.movs(1, 8); a.movs(2, 0); a.bl(FN_LV_SET_RADIUS)
    a.mov(0, 4); a.movs(1, 8); a.ldr_lit(2, 0x00020000); a.bl(FN_LV_SET_RADIUS)

    # Track #282828, Indicator #FD9F0A, Knob transparent
    a.ldr_lit(0, 0x00282828); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.mov(0, 4); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)
    a.mov(0, 4); a.movs(1, 0xFF); a.movs(2, 0); a.bl(FN_LV_SET_BG_OPA)
    a.ldr_lit(0, 0x00FD9F0A); a.bl(FN_LV_COLOR_HEX); a.mov(1, 0); a.mov(0, 4); a.ldr_lit(2, 0x00020000); a.bl(FN_LV_SET_BG_COLOR)
    a.mov(0, 4); a.movs(1, 0xFF); a.ldr_lit(2, 0x00020000); a.bl(FN_LV_SET_BG_OPA)
    a.mov(0, 4); a.movs(1, 0); a.ldr_lit(2, 0x00030000); a.bl(FN_LV_SET_PAD_ALL)
    a.mov(0, 4); a.movs(1, 0); a.ldr_lit(2, 0x00030000); a.bl(FN_LV_SET_BG_OPA)

    a.mov(0, 4); a.ldr_lit(1, VA_CB_POPUP_SLD | 1); a.movs(2, 0); a.movs(3, 0); a.bl(FN_LV_OBJ_ADD_EVT)
    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)

    # 7) Row 2 Right: popup_val_lbl (TOP_RIGHT x=-14, y=+61, "%d")
    a.bl(FN_LV_COLOR_WHITE); a.str_imm(0, 13, 4)
    a.ldr_lit(0, ADDR_FONT_MAIN); a.str_imm(0, 13, 0)
    a.ldr_lit(0, VA_STR_EMPTY);   a.str_imm(0, 13, 8)
    a.mov(0, 5); a.movs(1, 3); a.mvn_imm(2, 13); a.movs(3, 61)  # TOP_RIGHT (-14, +61)
    a.bl(FN_UI_CREATE_LABEL)
    a.str_imm(0, 6, 0x2C)           # [0x2001FEB0] = popup_val_lbl

    # Row 3 (y=98..144) intentionally left clean/empty for future per-group sliders!

    a.label("init_done")
    a.add_sp(0x14)
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()


def build_helper_popup_sync_sw() -> tuple[bytes, int]:
    a = ThumbAsm(VA_HELPER_POPUP_SYNC_SW)
    a.push([4, 5, 6, 7, 8], lr=True)
    a.ldr_lit(4, SRAM_BASE)
    a.ldr_imm(5, 4, 0x1C)
    a.cmp_imm(5, 0); a.bcc("eq", "sync_ret")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID); a.cmp_imm(0, 0); a.bcc("eq", "sync_ret")

    a.ldrb_imm(6, 4, 3)
    a.ldr_lit(0, RAM_START_RF); a.ldrb_imm(0, 0, 0)
    a.cmp_reg(6, 0); a.bcc("hs", "sync_rf")

    a.ldr_lit(0, RAM_MOD_LAMP_ON); a.ldrb_imm(7, 0, 0)
    a.ldr_lit(0, RAM_MOD_LAMP_BRIGHT); a.ldrb_imm(0, 0, 0)
    a.adds_imm3(0, 0, 1); a.cmp_imm(0, 10); a.bcc("ls", "bright_ok")
    a.movs(0, 10); a.b("bright_ok")

    a.label("sync_rf")
    a.adds_imm3(1, 4, 4); a.ldrb_reg(7, 1, 6)
    a.ldr_lit(1, SRAM_TX_MOD_BRIGHT); a.ldrb_reg(0, 1, 6)
    a.cmp_imm(0, 0); a.bcc("ne", "bright_ok")
    a.movs(0, 5)

    a.label("bright_ok"); a.mov(8, 0)

    a.mov(0, 5); a.movs(1, 1); a.cmp_imm(7, 0); a.bcc("eq", "sw_off")
    a.bl(FN_LV_OBJ_ADD_STATE); a.b("sync_slider")
    a.label("sw_off"); a.bl(FN_LV_OBJ_CLR_STATE)

    a.label("sync_slider")
    a.ldr_imm(5, 4, 0x28); a.cmp_imm(5, 0); a.bcc("eq", "sync_ret")
    a.cmp_imm(7, 0); a.bcc("eq", "hide_sld")

    a.mov(0, 5); a.mov(1, 8); a.movs(2, 0); a.bl(FN_LV_SLD_SET_VAL)
    a.ldr_imm(0, 4, 0x2C); a.ldr_lit(1, VA_STR_FMT_VAL); a.mov(2, 8); a.bl(FN_LV_LBL_SET_FMT)
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.ldr_imm(0, 4, 0x2C); a.movs(1, 1); a.bl(FN_LV_OBJ_CLR_FLAG)
    a.pop([4, 5, 6, 7, 8], pc=True)

    a.label("hide_sld")
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_ADD_FLAG)
    a.ldr_imm(0, 4, 0x2C); a.movs(1, 1); a.bl(FN_LV_OBJ_ADD_FLAG)

    a.label("sync_ret"); a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_helper_popup_open() -> tuple[bytes, int]:
    a = ThumbAsm(VA_HELPER_POPUP_OPEN)
    a.push([4, 5, 6, 7, 8], lr=True)
    a.mov(5, 0); a.ldr_lit(4, SRAM_BASE)
    a.ldr_imm(6, 4, 0x10); a.cmp_imm(6, 0); a.bcc("eq", "open_ret")
    a.mov(0, 6); a.bl(FN_LV_OBJ_IS_VALID); a.cmp_imm(0, 0); a.bcc("eq", "open_ret")

    a.strb_imm(5, 4, 3); a.movs(0, 1); a.strb_imm(0, 4, 2)

    a.ldr_lit(0, RAM_START_RF); a.ldrb_imm(0, 0, 0); a.cmp_imm(0, 0); a.bcc("ne", "chr_non_canon")
    a.mov(2, 5); a.adds_imm8(2, ord('A')); a.b("chr_done")
    a.label("chr_non_canon"); a.cmp_imm(5, 0); a.bcc("ne", "chr_ad")
    a.movs(2, ord('M')); a.b("chr_done")
    a.label("chr_ad"); a.subs_imm3(2, 5, 1); a.adds_imm8(2, ord('A'))

    a.label("chr_done")
    a.ldr_lit(0, RAM_LANG_IDX); a.ldrb_imm(0, 0, 0)
    a.ldr_lit(1, RAM_CFG_TABLE); a.ldrb_reg(0, 1, 0)
    a.cmp_imm(0, 0); a.bcc("ne", "fmt_en")
    a.ldr_lit(1, VA_STR_FMT_CN); a.b("fmt_call")
    a.label("fmt_en"); a.ldr_lit(1, VA_STR_FMT_EN)

    a.label("fmt_call")
    a.ldr_imm(0, 4, 0x18); a.bl(FN_LV_LBL_SET_FMT)
    a.bl(VA_HELPER_POPUP_SYNC_SW)
    a.mov(0, 6); a.movs(1, 1); a.bl(FN_LV_OBJ_CLR_FLAG)

    a.label("open_ret"); a.pop([4, 5, 6, 7, 8], pc=True)
    return a.build()


def build_helper_popup_hide() -> tuple[bytes, int]:
    a = ThumbAsm(VA_HELPER_POPUP_HIDE)
    a.push([4, 5, 6], lr=True)
    a.ldr_lit(4, SRAM_BASE); a.movs(0, 0); a.strb_imm(0, 4, 2)
    a.ldr_imm(5, 4, 0x10); a.cmp_imm(5, 0); a.bcc("eq", "hide_ret")
    a.mov(0, 5); a.bl(FN_LV_OBJ_IS_VALID); a.cmp_imm(0, 0); a.bcc("eq", "hide_ret")
    a.mov(0, 5); a.movs(1, 1); a.bl(FN_LV_OBJ_ADD_FLAG)
    a.label("hide_ret"); a.pop([4, 5, 6], pc=True)
    return a.build()


def build_cb_popup_bg() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_POPUP_BG)
    a.push([4, 5, 6], lr=True)
    a.mov(4, 0); a.bl(FN_LV_EVT_CODE); a.cmp_imm(0, 4); a.bcc("ne", "bg_ret")
    a.mov(0, 4); a.bl(FN_LV_EVT_TARGET); a.mov(5, 0)
    a.mov(0, 4); a.bl(FN_LV_EVT_CURR_TGT); a.cmp_reg(5, 0); a.bcc("ne", "bg_ret")
    a.bl(VA_HELPER_POPUP_HIDE)
    a.label("bg_ret"); a.pop([4, 5, 6], pc=True)
    return a.build()


def build_cb_popup_back() -> tuple[bytes, int]:
    """0x0809E0C0 — Back button LV_EVENT_SHORT_CLICKED (4) -> closes popup."""
    a = ThumbAsm(VA_CB_POPUP_BACK)
    a.push([4], lr=True)            # 8 B (8-byte SP aligned!)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 4)                 # LV_EVENT_SHORT_CLICKED == 4
    a.bcc("ne", "bk_ret")
    a.bl(VA_HELPER_POPUP_HIDE)
    a.label("bk_ret")
    a.pop([4], pc=True)
    return a.build()


def build_cb_popup_sw() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_POPUP_SW)
    a.push([4, 5, 6], lr=True)
    a.mov(4, 0); a.bl(FN_LV_EVT_CODE); a.cmp_imm(0, 0x1C); a.bcc("ne", "sw_ret")
    a.mov(0, 4); a.bl(FN_LV_EVT_CURR_TGT); a.movs(1, 1); a.bl(FN_LV_OBJ_HAS_STATE)
    a.cmp_imm(0, 0); a.bcc("eq", "st_zero")
    a.movs(5, 1); a.b("st_ready")
    a.label("st_zero"); a.movs(5, 0)

    a.label("st_ready")
    a.ldr_lit(4, SRAM_BASE); a.ldrb_imm(6, 4, 3)
    a.ldr_lit(0, RAM_START_RF); a.ldrb_imm(0, 0, 0)
    a.cmp_reg(6, 0); a.bcc("hs", "sw_rf")
    a.mov(0, 5); a.bl(VA_HELPER_SET_LOCAL_LED); a.b("sw_sync_ui")

    a.label("sw_rf")
    a.adds_imm3(1, 4, 4); a.strb_reg(5, 1, 6)
    a.mov(0, 6); a.movs(1, 0xD3); a.mov(2, 5); a.bl(FN_RF_SEND_A9)

    a.label("sw_sync_ui"); a.bl(VA_HELPER_POPUP_SYNC_SW)
    a.label("sw_ret"); a.pop([4, 5, 6], pc=True)
    return a.build()


def build_cb_popup_sld() -> tuple[bytes, int]:
    a = ThumbAsm(VA_CB_POPUP_SLD)
    a.push([4, 5, 6], lr=True)
    a.mov(4, 0); a.bl(FN_LV_EVT_CODE); a.cmp_imm(0, 0x1C); a.bcc("ne", "sld_ret")
    a.mov(0, 4); a.bl(FN_LV_EVT_CURR_TGT); a.bl(FN_LV_SLD_GET_VAL)
    a.cmp_imm(0, 1); a.bcc("hs", "chk_max"); a.movs(0, 1)
    a.label("chk_max"); a.cmp_imm(0, 10); a.bcc("ls", "val_clamped"); a.movs(0, 10)
    a.label("val_clamped"); a.mov(5, 0)

    a.ldr_lit(4, SRAM_BASE)
    a.ldr_imm(0, 4, 0x2C); a.ldr_lit(1, VA_STR_FMT_VAL); a.mov(2, 5); a.bl(FN_LV_LBL_SET_FMT)

    a.ldrb_imm(6, 4, 3)
    a.ldr_lit(0, RAM_START_RF); a.ldrb_imm(0, 0, 0)
    a.cmp_reg(6, 0); a.bcc("hs", "sld_rf")
    a.subs_imm3(0, 5, 1); a.ldr_lit(1, RAM_MOD_LAMP_BRIGHT); a.strb_imm(0, 1, 0)
    a.pop([4, 5, 6], pc=True)

    a.label("sld_rf")
    a.ldr_lit(1, SRAM_TX_MOD_BRIGHT); a.ldrb_reg(2, 1, 6)
    a.cmp_reg(2, 5); a.bcc("eq", "sld_ret")
    a.strb_reg(5, 1, 6)
    a.lsls_imm(2, 5, 3); a.lsls_imm(3, 5, 1); a.adds_reg(2, 2, 3)
    a.mov(0, 6); a.movs(1, 0xD1); a.bl(FN_RF_SEND_A9)

    a.label("sld_ret"); a.pop([4, 5, 6], pc=True)
    return a.build()


def build_helper_double_tap() -> tuple[bytes, int]:
    a = ThumbAsm(VA_HELPER_DOUBLE_TAP)
    a.push([4, 5, 6], lr=True)
    a.mov(4, 0); a.cmp_imm(4, 5); a.bcc("hs", "dt_ret")
    a.ldr_lit(0, RAM_SYS_MODE); a.ldrb_imm(0, 0, 0); a.cmp_imm(0, 3); a.bcc("ne", "dt_ret")
    a.ldr_lit(0, RAM_TOUCH_LOCK); a.ldrb_imm(0, 0, 0); a.cmp_imm(0, 0); a.bcc("ne", "dt_ret")
    a.ldr_lit(5, SRAM_BASE); a.ldrb_imm(0, 5, 2); a.cmp_imm(0, 0); a.bcc("ne", "dt_ret")

    a.ldr_lit(0, RAM_LV_TICK_MS); a.ldr_imm(6, 0, 0)
    a.ldrb_imm(0, 5, 9); a.adds_imm3(1, 4, 1); a.cmp_reg(0, 1); a.bcc("ne", "dt_record")
    a.ldr_imm(2, 5, 0x0C); a.subs_reg(2, 6, 2); a.movw(3, 400); a.cmp_reg(2, 3); a.bcc("hi", "dt_record")

    a.movs(0, 0); a.strb_imm(0, 5, 9); a.mov(0, 4); a.bl(VA_HELPER_POPUP_OPEN)
    a.pop([4, 5, 6], pc=True)

    a.label("dt_record")
    a.adds_imm3(1, 4, 1); a.strb_imm(1, 5, 9); a.str_imm(6, 5, 0x0C)
    a.label("dt_ret"); a.pop([4, 5, 6], pc=True)
    return a.build()


def build_stub_card_tap() -> tuple[bytes, int]:
    a = ThumbAsm(VA_STUB_CARD_TAP)
    a.push([2, 3, 4], lr=True)
    a.ldr_imm(0, 10, 0); a.cmp_reg(5, 0); a.bcc("ne", "card_ret")
    a.mov(0, 2); a.bl(VA_HELPER_DOUBLE_TAP)
    a.label("card_ret"); a.pop([2, 3, 4], pc=True)
    return a.build()


def build_stub_slider_click() -> tuple[bytes, int]:
    a = ThumbAsm(VA_STUB_SLIDER_CLICK)
    a.ldrb_imm(1, 0, 0); a.cmp_imm(1, 0); a.bcc("ne", "locked_exit")
    a.ldrb_imm(0, 8, 0); a.bl(VA_HELPER_DOUBLE_TAP); a.b_w(0x08025E2C)
    a.label("locked_exit"); a.b_w(0x08025CE0)
    return a.build()


def build_stub_pm_reset_tap() -> tuple[bytes, int]:
    a = ThumbAsm(VA_STUB_PM_RESET_TAP)
    a.w(0xF881, 0xC01C)
    a.ldr_lit(2, SRAM_LAST_TAP_GRP_P1); a.strb_imm(12, 2, 0)
    a.bx(14)
    return a.build()


class Patcher:
    def __init__(self, buf: bytearray):
        self.buf = buf
        self.records = []
        self.claimed = []

    def _claim(self, off: int, length: int, desc: str):
        end = off + length
        for s, e, prev_desc in self.claimed:
            if not (end <= s or off >= e):
                raise RuntimeError(f"OVERLAP at 0x{off:06x}..0x{end:06x} ({desc}) vs 0x{s:06x}..0x{e:06x} ({prev_desc})")
        self.claimed.append((off, end, desc))

    def patch_bytes(self, va: int, expected: bytes, replacement: bytes, desc: str, check_dis=True):
        assert len(expected) == len(replacement)
        off = va - FLASH_BASE
        self._claim(off, len(replacement), desc)
        actual = bytes(self.buf[off:off + len(expected)])
        assert actual == expected, f"Mismatch at 0x{va:08x} ({desc})"
        old_s = dis_verify(expected, va) if check_dis else expected.hex()
        new_s = dis_verify(replacement, va) if check_dis else replacement.hex()
        self.buf[off:off + len(replacement)] = replacement
        self.records.append((va, len(replacement), desc, old_s, new_s))

    def place_free(self, va: int, data: bytes, desc: str, code_len: int = None):
        off = va - FLASH_BASE
        self._claim(off, len(data), desc)
        assert bytes(self.buf[off:off + len(data)]) == b"\xff" * len(data), f"Not 0xFF at 0x{va:08x} ({desc})"
        new_s = dis_verify(data, va, code_len) if code_len is not None else f"data({len(data)}B): {data.hex()}"
        self.buf[off:off + len(data)] = data
        self.records.append((va, len(data), desc, "0xFF free Flash", new_s))


def main():
    with open(SRC_ORIG_BIN, "rb") as f:
        orig_data = f.read()
    assert len(orig_data) == TOTAL_SIZE and hashlib.md5(orig_data[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5

    with open(SRC_REAR_BIN, "rb") as f:
        rear_data = f.read()
    assert len(rear_data) == TOTAL_SIZE and hashlib.md5(rear_data[:BODY_SIZE]).hexdigest() == REAR_BODY_MD5

    buf = bytearray(rear_data)
    p = Patcher(buf)

    p.patch_bytes(0x0809D11C, struct.pack("<I", 0x2001FE84), struct.pack("<I", SRAM_CLEAR_END),
                  "Expand boot SRAM zero-stub end 0x2001FE84 -> 0x2001FF00", check_dis=False)

    p.place_free(VA_STR_FMT_CN, "%c 造型灯\x00".encode("utf-8"), 'CN popup format "%c 造型灯"')
    p.place_free(VA_STR_FMT_EN, b"%c Model\x00", 'EN popup format "%c Model"')
    p.place_free(VA_STR_FMT_VAL, b"%d\x00", 'Brightness format "%d"')
    p.place_free(VA_STR_ICON_BACK, b"\xee\x9a\x92\x00", 'Official Back Icon U+E692 (font 0x08087910)')
    p.place_free(VA_STR_EMPTY, b"\x00", 'Empty initial label ""')

    stubs = [
        (VA_STUB_MENU_LONG_ISR,   build_stub_menu_long_isr(),   "STUB_MENU_LONG_ISR"),
        (VA_STUB_KEY_RELEASE,     build_stub_key_release(),     "STUB_KEY_RELEASE"),
        (VA_STUB_MAIN_POLL,       build_stub_main_poll(),       "STUB_MAIN_POLL"),
        (VA_HELPER_IS_GRP_ACTIVE, build_helper_is_grp_active(), "HELPER_IS_GRP_ACTIVE"),
        (VA_HELPER_SET_LOCAL_LED, build_helper_set_local_led(), "HELPER_SET_LOCAL_LED"),
        (VA_HELPER_MENU_EXEC,     build_helper_menu_exec(),     "HELPER_MENU_EXEC"),
        (VA_STUB_POPUP_INIT,      build_stub_popup_init(),      "STUB_POPUP_INIT (3-row card + back btn + slider)"),
        (VA_HELPER_POPUP_SYNC_SW, build_helper_popup_sync_sw(), "HELPER_POPUP_SYNC_SW"),
        (VA_HELPER_POPUP_OPEN,    build_helper_popup_open(),    "HELPER_POPUP_OPEN"),
        (VA_HELPER_POPUP_HIDE,    build_helper_popup_hide(),    "HELPER_POPUP_HIDE"),
        (VA_CB_POPUP_BG,          build_cb_popup_bg(),          "CB_POPUP_BG"),
        (VA_CB_POPUP_BACK,        build_cb_popup_back(),        "CB_POPUP_BACK (Back button dismiss)"),
        (VA_CB_POPUP_SW,          build_cb_popup_sw(),          "CB_POPUP_SW"),
        (VA_CB_POPUP_SLD,         build_cb_popup_sld(),         "CB_POPUP_SLD"),
        (VA_HELPER_DOUBLE_TAP,    build_helper_double_tap(),    "HELPER_DOUBLE_TAP"),
        (VA_STUB_CARD_TAP,        build_stub_card_tap(),        "STUB_CARD_TAP"),
        (VA_STUB_SLIDER_CLICK,    build_stub_slider_click(),    "STUB_SLIDER_CLICK"),
        (VA_STUB_PM_RESET_TAP,    build_stub_pm_reset_tap(),    "STUB_PM_RESET_TAP"),
    ]
    for va, (code_bytes, code_len), desc in stubs:
        p.place_free(va, code_bytes, desc, code_len=code_len)

    p.patch_bytes(0x0801E28E, bytes.fromhex("bde8f05f02f0b1bb"), bytes.fromhex("bde8f09f00bf00bf"),
                  "MENU key-down: defer short-press to key-release")
    p.patch_bytes(0x0801E172, bytes.fromhex("322928bf002804bf7b702878"),
                  enc_t32_b(0x0801E172, VA_STUB_MENU_LONG_ISR) + b"\x00\xbf" * 4,
                  "MENU key-hold -> STUB_MENU_LONG_ISR")
    p.patch_bytes(0x0801E188, bytes.fromhex("baf1010f"), enc_t32_bl(0x0801E188, VA_STUB_KEY_RELEASE),
                  "Key release -> STUB_KEY_RELEASE")
    p.patch_bytes(0x08055D6E, enc_t32_bl(0x08055D6E, FN_MAIN_POLL_ORIG), enc_t32_bl(0x08055D6E, VA_STUB_MAIN_POLL),
                  "Main loop -> STUB_MAIN_POLL")
    p.patch_bytes(0x0805E00A, bytes.fromhex("1a480770"), enc_t32_bl(0x0805E00A, VA_STUB_POPUP_INIT),
                  "TX screen init tail -> STUB_POPUP_INIT (V3 3-row UI)")
    p.patch_bytes(0x0802C4DA, bytes.fromhex("05e000bf00bf"),
                  enc_t32_bl(0x0802C4DA, VA_STUB_CARD_TAP) + enc_t16_b(0x0802C4DE, 0x0802C4E8),
                  "TX BAR card short-click -> STUB_CARD_TAP")
    p.patch_bytes(0x08025776, enc_t32_bcc("eq", 0x08025776, 0x08025CDA),
                  enc_t32_bcc("eq", 0x08025776, VA_STUB_SLIDER_CLICK),
                  "TX BAR slider SHORT_CLICKED -> STUB_SLIDER_CLICK")
    p.patch_bytes(0x08024E8C, bytes.fromhex("81f81cc0"), enc_t32_bl(0x08024E8C, VA_STUB_PM_RESET_TAP),
                  "TX BAR +/- button -> STUB_PM_RESET_TAP")

    assert buf[0x0A0000:BODY_SIZE] == rear_data[0x0A0000:BODY_SIZE], "X5 sub-firmwares modified!"
    assert buf[BODY_SIZE + 16:TOTAL_SIZE] == orig_data[BODY_SIZE + 16:TOTAL_SIZE], "Footer metadata modified!"

    body_md5_digest = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_digest
    body_md5_hex = body_md5_digest.hex()
    full_md5_hex = hashlib.md5(buf).hexdigest()

    diff_vs_orig = sum(1 for a, b in zip(orig_data[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_rear = sum(1 for a, b in zip(rear_data[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    lines = [
        "Godox iT32 V1.18 Patch Report — Modeling Lamp Edition V3 (3-Row UI + Back Button)",
        "=" * 78,
        f"Base firmware : patched_512_5grp_step01_rear/iT32_V1.18.bin (Body MD5: {REAR_BODY_MD5})",
        f"Output file   : {OUT_BIN}",
        f"Body MD5      : {body_md5_hex}",
        f"Full MD5      : {full_md5_hex}",
        f"Changed bytes : {diff_vs_orig} B vs stock ({diff_vs_rear:+d} B vs rear V3), {len(p.records)} incremental patches",
        "X5 sub-FWs    : 100% identical to patched_512_5grp_step01_rear (0 B modified)",
        "",
        "Incremental Patches Applied:",
    ]
    for va, sz, desc, old_s, new_s in p.records:
        lines.append(f"  0x{va:08x} ({sz:3d} B) | {desc}")
        lines.append(f"      OLD: {old_s[:120]}")
        lines.append(f"      NEW: {new_s[:120]}")

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print(f"[OK] Built {OUT_BIN}")
    print(f"     Body MD5 : {body_md5_hex}")
    print(f"     Full MD5 : {full_md5_hex}")
    print(f"     Diff     : {diff_vs_orig} B vs stock (+{diff_vs_rear} B vs rear V3, {len(p.records)} entries)")


if __name__ == "__main__":
    main()
