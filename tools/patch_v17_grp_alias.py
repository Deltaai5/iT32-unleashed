#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v1.7 (P0: TX Group Letter Chinese Alias 4x3 Picker):
  Builds cleanly on top of verified read-only `releases/v1.6.1/iT32_V1.18.bin`
  and outputs ONLY to `beta/v1.7_grp_alias/iT32_V1.18.bin`.

  Features added on top of v1.6.1:
    - Long-pressing any TX group's left letter area (`left_btn[0..4]`, 46x65 px)
      opens a lazy-loaded 304x160 px 4x3 Alias Picker overlay:
        * Top-left Back button (44x32 px, native U+E692 icon) + "%c 灯位" title.
        * 4x3 grid of 12 tactile buttons (68x34 px, custom 4bpp anti-aliased Chinese font
          `FONT_ALIAS_CN` with `fallback = 0x0806FFD0`):
            0: 默认 (restores A..E / M..D)
            1: 顺光 -> 顺\n光      2: 侧光 -> 侧\n光      3: 逆光 -> 逆\n光
            4: 顶光 -> 顶\n光      5: 主光 -> 主\n光      6: 填充 -> 填\n充
            7: 修饰 -> 修\n饰      8: 发丝 -> 发\n丝      9: 轮廓 -> 轮\n廓
           10: 背景 -> 背\n景     11: 其他 -> 其\n他
        * Current selection highlighted in Godox Orange (#FD9F0A).
        * Pure UI skinning: underlying group index 0..4, Pogo 0xD0 sync, and 2.4G RF
          commands are 100% untouched.
        * Strict CCM RAM lazy-load + deferred next-tick `lv_obj_del` release:
          zero extra widgets created during Single -> TX screen transition.
        * All 7 embedded X5 sub-firmwares remain 100% UNCHANGED relative to v1.6.1.
"""

import ctypes
import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V161_BIN = os.path.join(ROOT, "releases", "v1.6.1", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v1.7_grp_alias")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V161_BODY_MD5 = "cff71cc10cc813808f087018e0afb696"
V161_FULL_MD5 = "c47db3e4ab8eef8d431751dfbb54fdd8"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

# ---- New v1.7 SRAM Layout (0x2001FF0C .. 0x2001FF53, boot-cleared to 0x2001FF58) ----
SRAM_V17_BASE        = 0x2001FF0C
SRAM_GRP_ALIAS       = 0x2001FF0C  # +0x00 u8[5] (0=default letter, 1..11=CN alias)
SRAM_ALIAS_OPEN      = 0x2001FF11  # +0x05 u8
SRAM_ALIAS_GRP       = 0x2001FF12  # +0x06 u8 (0..4)
SRAM_ALIAS_DEL_REQ   = 0x2001FF13  # +0x07 u8 (1 = deferred lv_obj_del(alias_bg))
SRAM_ALIAS_BG        = 0x2001FF14  # +0x08 lv_obj_t*
SRAM_ALIAS_CARD      = 0x2001FF18  # +0x0C lv_obj_t*
SRAM_ALIAS_BACK_BTN  = 0x2001FF1C  # +0x10 lv_obj_t*
SRAM_ALIAS_TITLE_LBL = 0x2001FF20  # +0x14 lv_obj_t*
SRAM_ALIAS_OPT_BTNS  = 0x2001FF24  # +0x18 lv_obj_t*[12] (0x2001FF24..0x2001FF53)
SRAM_CLEAR_END_V17   = 0x2001FF58

# ---- Free Flash Layout (inside verified 0xFF region 0x0809F400 .. 0x080ABFFF) ----
VA_STR_ALIAS_TITLE   = 0x0809F400  # "%c 灯位\0"
VA_STR_FMT_C         = 0x0809F40C  # "%c\0"
VA_ALIAS_POPUP_STRS  = 0x0809F410  # 12 x 8B fixed-stride ("默认", "顺光", ..., "其他")
VA_ALIAS_VERT_STRS   = 0x0809F470  # 12 x 8B fixed-stride ("", "顺\n光", ..., "其\n他")
VA_FONT_ALIAS_CN     = 0x0809F500  # Custom 4bpp lv_font_t (22 CN glyphs, fallback=0x0806FFD0)

VA_HELPER_SYNC_GRP_LABEL    = 0x080A0C00
VA_HELPER_ALIAS_SYNC_HL     = 0x080A0D40
VA_HELPER_ALIAS_BUILD       = 0x080A0DC0
VA_HELPER_ALIAS_OPEN        = 0x080A1100
VA_HELPER_ALIAS_HIDE        = 0x080A11C0
VA_CB_LEFT_BTN_ALIAS        = 0x080A1210
VA_CB_ALIAS_BG              = 0x080A1280
VA_CB_ALIAS_BACK            = 0x080A12C0
VA_CB_ALIAS_OPT             = 0x080A12F0
VA_STUB_POLL_V17_TAIL       = 0x080A13A0

# ---- Stock & v1.5/v1.6 Firmware Symbols ----
FN_MAIN_POLL_ORIG       = 0x080273D0
FN_LEFT_BTN_CB_ORIG     = 0x0802C850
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
FN_LV_OBJ_ALIGN_TO      = 0x0804B8E6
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
FN_LV_SET_TEXT_FONT     = 0x0804FF04
FN_UI_CREATE_CARD       = 0x0805712C
FN_UI_CREATE_LABEL      = 0x0805745C

ADDR_FONT_MAIN_24       = 0x0806FFD0  # Stock 24px CN/EN main font (fallback)
ADDR_FONT_GRP_LETTER    = 0x08078DA4  # Stock 25px TX group letter font
ADDR_FONT_BACK_ICON     = 0x08087910  # Stock Godox Back-Arrow icon font (U+E692)
VA_V15_STR_ICON_BACK    = 0x0809DBF0  # Existing "\xee\x9a\x92\0" from v1.5

RAM_BRAND               = 0x200000BC
RAM_UI_MGR              = 0x20000BDC
RAM_UI_TX               = 0x2001FC40  # Relocated TX UI struct (+0x18 left_btn[5], +0x40 label[5])

ALIAS_ITEMS = [
    ("默认", ""),
    ("顺光", "顺\n光"),
    ("侧光", "侧\n光"),
    ("逆光", "逆\n光"),
    ("顶光", "顶\n光"),
    ("主光", "主\n光"),
    ("填充", "填\n充"),
    ("修饰", "修\n饰"),
    ("发丝", "发\n丝"),
    ("轮廓", "轮\n廓"),
    ("背景", "背\n景"),
    ("其他", "其\n他"),
]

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
    def mov_w_imm(self, rd: int, imm12: int):
        assert 0 <= rd <= 12 and 0 <= imm12 <= 0xFFFF
        if imm12 <= 255 and rd <= 7:
            self.movs(rd, imm12)
        else:
            imm4 = (imm12 >> 12) & 0xF; i = (imm12 >> 11) & 1
            imm3 = (imm12 >> 8) & 0x7; imm8 = imm12 & 0xFF
            self.w(0xF240 | (i << 10) | imm4, (imm3 << 12) | (rd << 8) | imm8)
    def mvn_imm(self, rd: int, imm8: int):
        assert 0 <= rd <= 12 and 0 <= imm8 <= 255
        self.w(0xF06F, (rd << 8) | imm8)
    def mov(self, rd: int, rm: int):
        self.h(0x4600 | ((rd & 8) << 4) | (rm << 3) | (rd & 7))
    def adds_imm3(self, rd: int, rn: int, imm3: int):
        assert 0 <= rd <= 7 and 0 <= rn <= 7 and 0 <= imm3 <= 7
        self.h(0x1C00 | (imm3 << 6) | (rn << 3) | rd)
    def adds_imm8(self, rd: int, imm8: int):
        assert 0 <= rd <= 7 and 0 <= imm8 <= 255
        self.h(0x3000 | (rd << 8) | imm8)
    def add_reg(self, rd: int, rn: int, rm: int):
        assert 0 <= rd <= 7 and 0 <= rn <= 7 and 0 <= rm <= 7
        self.h(0x1800 | (rm << 6) | (rn << 3) | rd)
    def add_w_imm(self, rd: int, rn: int, imm12: int):
        assert 0 <= rd <= 12 and 0 <= rn <= 12 and 0 <= imm12 <= 4095
        i = (imm12 >> 11) & 1; imm3 = (imm12 >> 8) & 7; imm8 = imm12 & 0xFF
        self.w(0xF200 | (i << 10) | rn, (imm3 << 12) | (rd << 8) | imm8)
    def lsls_imm(self, rd: int, rm: int, imm5: int):
        assert 0 <= rd <= 7 and 0 <= rm <= 7 and 0 <= imm5 <= 31
        self.h(0x0000 | (imm5 << 6) | (rm << 3) | rd)
    def cmp_imm(self, rn: int, imm8: int):
        assert 0 <= rn <= 7 and 0 <= imm8 <= 255
        self.h(0x2800 | (rn << 8) | imm8)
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
    def ldrb_imm(self, rt: int, rn: int, imm: int):
        if rt <= 7 and rn <= 7 and imm <= 31:
            self.h(0x7800 | (imm << 6) | (rn << 3) | rt)
        else:
            self.w(0xF890 | rn, (rt << 12) | imm)
    def strb_imm(self, rt: int, rn: int, imm: int):
        if rt <= 7 and rn <= 7 and imm <= 31:
            self.h(0x7000 | (imm << 6) | (rn << 3) | rt)
        else:
            self.w(0xF880 | rn, (rt << 12) | imm)
    def ldrb_reg(self, rt: int, rn: int, rm: int):
        assert 0 <= rt <= 7 and 0 <= rn <= 7 and 0 <= rm <= 7
        self.h(0x5C00 | (rm << 6) | (rn << 3) | rt)
    def strb_reg(self, rt: int, rn: int, rm: int):
        assert 0 <= rt <= 7 and 0 <= rn <= 7 and 0 <= rm <= 7
        self.h(0x5400 | (rm << 6) | (rn << 3) | rt)
    def ldr_reg(self, rt: int, rn: int, rm: int):
        assert 0 <= rt <= 7 and 0 <= rn <= 7 and 0 <= rm <= 7
        self.h(0x5800 | (rm << 6) | (rn << 3) | rt)
    def str_reg(self, rt: int, rn: int, rm: int):
        assert 0 <= rt <= 7 and 0 <= rn <= 7 and 0 <= rm <= 7
        self.h(0x5000 | (rm << 6) | (rn << 3) | rt)
    def str_sp(self, rt: int, imm_bytes: int):
        assert 0 <= rt <= 7 and imm_bytes % 4 == 0 and imm_bytes <= 1020
        self.h(0x9000 | (rt << 8) | (imm_bytes // 4))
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
# Custom 4bpp Anti-Aliased LVGL Font Builder (22 unique CN glyphs)
# with native fallback = 0x0806FFD0
# ============================================================================

def build_custom_alias_font(base_va: int) -> bytes:
    """
    Rasterize all 20 unique alias characters + '灯','位' via Windows GDI Microsoft YaHei
    into an exact LVGL v8 4bpp lv_font_t struct (lh=24, bl=5, bpp=4, fallback=0x0806FFD0).
    """
    chars_set = set("灯位")
    for popup_s, _ in ALIAS_ITEMS:
        for ch in popup_s:
            chars_set.add(ch)
    chars = sorted(chars_set, key=ord)
    assert len(chars) == 22, f"Expected 22 unique chars, got {len(chars)}: {chars}"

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
    hfont = gdi32.CreateFontW(-21, 0, 0, 0, 700, 0, 0, 0, 134, 0, 0, 4, 0, "Microsoft YaHei")
    oldf = gdi32.SelectObject(memdc, hfont)
    mat = MAT2(FIXED(0, 1), FIXED(0, 0), FIXED(0, 0), FIXED(0, 1))
    GGO_GRAY8_BITMAP = 6

    glyph_entries = []
    for ch in chars:
        gm = GLYPHMETRICS()
        sz = gdi32.GetGlyphOutlineW(memdc, ord(ch), GGO_GRAY8_BITMAP, ctypes.byref(gm), 0, None, ctypes.byref(mat))
        assert sz > 0, f"GetGlyphOutlineW failed for {ch}"
        raw_buf = ctypes.create_string_buffer(sz)
        gdi32.GetGlyphOutlineW(memdc, ord(ch), GGO_GRAY8_BITMAP, ctypes.byref(gm), sz, raw_buf, ctypes.byref(mat))
        bw, bh = int(gm.gmBlackBoxX), int(gm.gmBlackBoxY)
        assert 10 <= bw <= 24 and 10 <= bh <= 24, f"Unexpected glyph box {bw}x{bh} for {ch}"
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
        adv_w = 22 * 16  # 352 (matches 0x0806FFD0)
        ox = max(0, (22 - bw) // 2)
        oy = int(gm.gmptGlyphOrigin.y) - bh
        glyph_entries.append((adv_w, bw, bh, ox, oy, bytes(packed)))

    gdi32.SelectObject(memdc, oldf)
    gdi32.DeleteObject(hfont)
    gdi32.DeleteDC(memdc)
    user32.ReleaseDC(0, hdc)

    n = len(chars)
    range_start = ord(chars[0])
    range_length = ord(chars[-1]) - range_start + 1
    assert range_length <= 0xFFFF

    # Layout (4-byte aligned):
    #   +0x00 (28B): lv_font_t
    #   +0x1C (24B): lv_font_fmt_txt_dsc_t
    #   +0x34 (20B): lv_font_fmt_txt_cmap_t[1]
    #   +0x48 (2*n B, padded to 4B): unicode_list[n]
    #   +off_gdsc (16*(n+1) B): lv_font_fmt_txt_glyph_dsc_t[n+1]
    #   +off_bmp: glyph_bitmap
    off_font  = 0x00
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

    # lv_font_t (28 B): matches v1.6 FONT_ZOOM_CN exact ABI
    lv_font = struct.pack(
        "<IIhhbbbbIII",
        FN_LV_FONT_GET_DSC_TXT | 1,  # get_glyph_dsc
        FN_LV_FONT_GET_BMP_TXT | 1,  # get_glyph_bitmap
        24, 5,                       # line_height=24, base_line=5
        0, -2, 1, 0,                 # subpx=0, underline_pos=-2, underline_thick=1, pad=0
        va_dsc,                      # dsc
        ADDR_FONT_MAIN_24,           # fallback -> 0x0806FFD0
        0,                           # user_data
    )
    assert len(lv_font) == 28

    # lv_font_fmt_txt_dsc_t (24 B)
    fmt_dsc = struct.pack(
        "<IIIIHHI",
        va_bmp,                      # glyph_bitmap
        va_gdsc,                     # glyph_dsc
        va_cmaps,                    # cmaps
        0,                           # kern_dsc = NULL
        0,                           # kern_scale = 0
        (4 << 9) | 1,                # bpp=4 (bits 9..12), cmap_num=1 (bits 0..8)
        0,                           # cache = NULL
    )
    assert len(fmt_dsc) == 24

    # lv_font_fmt_txt_cmap_t (20 B): LV_FONT_FMT_TXT_CMAP_SPARSE_TINY (type=3)
    cmap = struct.pack(
        "<IHHIIHBB",
        range_start,
        range_length,
        1,                           # glyph_id_start = 1
        va_ulist,                    # unicode_list
        0,                           # glyph_id_ofs_list = NULL
        n,                           # list_length
        3,                           # LV_FONT_FMT_TXT_CMAP_SPARSE_TINY
        0,                           # pad
    )
    assert len(cmap) == 20

    # lv_font_fmt_txt_glyph_dsc_t[n+1] (16 B each: bitmap_index u32, adv_w u32, box_w u16, box_h u16, ofs_x i16, ofs_y i16)
    gdsc_bytes = bytearray(struct.pack("<IIHHhh", 0, 0, 0, 0, 0, 0))  # gid 0 = empty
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
# Machine-Code Builders (All Verified via Capstone Round-Trip)
# ============================================================================

def build_helper_sync_grp_label() -> tuple[bytes, int]:
    """
    void HELPER_SYNC_GRP_LABEL(uint32_t grp)
      Updates ui_tx->label[grp] font, text, and alignment based on SRAM_GRP_ALIAS[grp].
      grp = 0..4. Preserves all callee-saved registers.
    """
    a = ThumbAsm(VA_HELPER_SYNC_GRP_LABEL)
    a.push([4, 5, 6, 7], lr=True)
    a.sub_sp(8)  # keep 8-byte SP alignment; [sp, #0] = y_ofs for lv_obj_align_to
    a.mov(4, 0)  # r4 = grp
    a.cmp_imm(4, 5)
    a.bcc("done", "hs")

    # r5 = ui_tx + grp*4; r6 = label[grp]; r7 = left_btn[grp]
    a.ldr_lit(5, RAM_UI_TX)
    a.lsls_imm(0, 4, 2)
    a.add_reg(5, 5, 0)
    a.ldr_imm(6, 5, 0x40)  # label[grp]
    a.ldr_imm(7, 5, 0x18)  # left_btn[grp]
    a.cmp_imm(6, 0)
    a.bcc("done", "eq")
    a.mov(0, 6)
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")

    # r5 = SRAM_GRP_ALIAS[grp]
    a.ldr_lit(0, SRAM_GRP_ALIAS)
    a.ldrb_reg(5, 0, 4)
    a.cmp_imm(5, 0)
    a.bcc("use_default", "eq")
    a.cmp_imm(5, 12)
    a.bcc("use_default", "hs")

    # ---- Chinese vertical alias (1..11) ----
    a.mov(0, 6)
    a.ldr_lit(1, VA_FONT_ALIAS_CN)
    a.movs(2, 0)
    a.bl(FN_LV_SET_TEXT_FONT)

    a.mov(0, 6)
    a.ldr_lit(1, VA_ALIAS_VERT_STRS)
    a.lsls_imm(2, 5, 3)  # alias * 8
    a.add_reg(1, 1, 2)
    a.bl(FN_LV_LBL_SET_TEXT)

    # lv_obj_align_to(label, left_btn, LV_ALIGN_CENTER(9), 0, -4)
    a.mvn_imm(0, 3)  # -4
    a.str_sp(0, 0)
    a.movs(3, 0)
    a.movs(2, 9)
    a.mov(1, 7)
    a.mov(0, 6)
    a.bl(FN_LV_OBJ_ALIGN_TO)

    # Move color_dot[grp] down & dead-center in 46px left_btn: x=16 ((46-14)/2), y=-3
    a.movs(2, 16)    # x_ofs = 16
    a.mvn_imm(7, 2)  # r7 = -3
    a.b("align_dot")

    # ---- Default letter (A..E / M..D) ----
    a.label("use_default")
    a.mov(0, 6)
    a.ldr_lit(1, ADDR_FONT_GRP_LETTER)
    a.movs(2, 0)
    a.bl(FN_LV_SET_TEXT_FONT)

    a.ldr_lit(0, RAM_BRAND)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 1)
    a.bcc("canon_ch", "eq")
    a.cmp_imm(4, 0)
    a.bcc("noncanon_m", "eq")
    a.mov(2, 4)
    a.adds_imm8(2, 0x40)  # '@' + grp -> 'A'..'D'
    a.b("set_ch")
    a.label("noncanon_m")
    a.movs(2, 0x4D)       # 'M'
    a.b("set_ch")
    a.label("canon_ch")
    a.mov(2, 4)
    a.adds_imm8(2, 0x41)  # 'A' + grp -> 'A'..'E'

    a.label("set_ch")
    a.ldr_lit(1, VA_STR_FMT_C)
    a.mov(0, 6)
    a.bl(FN_LV_LBL_SET_FMT)

    # lv_obj_align_to(label, left_btn, LV_ALIGN_CENTER(9), 0, -3)
    a.mvn_imm(0, 2)  # -3
    a.str_sp(0, 0)
    a.movs(3, 0)
    a.movs(2, 9)
    a.mov(1, 7)
    a.mov(0, 6)
    a.bl(FN_LV_OBJ_ALIGN_TO)

    # Restore color_dot[grp] to default y=-12 while keeping dead-center x=16
    a.movs(2, 16)     # x_ofs = 16
    a.mvn_imm(7, 11)  # r7 = -12

    a.label("align_dot")
    a.str_sp(2, 4)    # save x_ofs across lv_obj_is_valid
    a.ldr_lit(5, RAM_UI_TX)
    a.lsls_imm(0, 4, 2)
    a.add_reg(5, 5, 0)
    a.ldr_imm(6, 5, 0x210)  # color_dot[grp]
    a.cmp_imm(6, 0)
    a.bcc("done", "eq")
    a.mov(0, 6)
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")
    a.mov(3, 7)      # y_ofs (-3 or -12)
    a.ldr_imm(2, 13, 4)  # restore x_ofs (16 or 13)
    a.movs(1, 4)     # LV_ALIGN_BOTTOM_LEFT = 4
    a.mov(0, 6)      # color_dot[grp]
    a.bl(FN_LV_OBJ_ALIGN)

    a.label("done")
    a.add_sp(8)
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()


def build_helper_alias_sync_hl() -> tuple[bytes, int]:
    """
    void HELPER_ALIAS_SYNC_HL(void)
      Highlights the active alias button (0..11) in #FD9F0A, others in #3A3A3A.
    """
    a = ThumbAsm(VA_HELPER_ALIAS_SYNC_HL)
    a.push([4, 5, 6, 7], lr=True)
    a.ldr_lit(4, SRAM_V17_BASE)
    a.ldrb_imm(0, 4, 6)      # grp = SRAM_ALIAS_GRP
    a.ldrb_reg(5, 4, 0)      # cur_alias = SRAM_GRP_ALIAS[grp]
    a.movs(6, 0)             # i = 0

    a.label("loop")
    a.lsls_imm(0, 6, 2)
    a.add_w_imm(1, 4, 0x18)  # &SRAM_ALIAS_OPT_BTNS[0]
    a.ldr_reg(7, 1, 0)       # btn = alias_opt_btns[i]
    a.cmp_imm(7, 0)
    a.bcc("next", "eq")
    a.cmp_reg(6, 5)
    a.bcc("orange", "eq")
    a.ldr_lit(0, 0x003A3A3A)
    a.b("set_col")
    a.label("orange")
    a.ldr_lit(0, 0x00FD9F0A)
    a.label("set_col")
    a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0)
    a.movs(2, 0)
    a.mov(0, 7)
    a.bl(FN_LV_SET_BG_COLOR)

    a.label("next")
    a.adds_imm3(6, 6, 1)
    a.cmp_imm(6, 12)
    a.bcc("loop", "lo")
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()


def build_helper_alias_build() -> tuple[bytes, int]:
    """
    void HELPER_ALIAS_BUILD(void)
      Lazy-creates the 304x160 px 4x3 Alias Picker overlay on top layer.
      Uses ~6.6 KB CCM RAM only while open; freed via deferred lv_obj_del on close.
    """
    a = ThumbAsm(VA_HELPER_ALIAS_BUILD)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)
    a.sub_sp(20)  # 8 words pushed (32B) + 20B? Wait: 7+1=8 regs (32B), +24B = 56B (8B aligned!)
    # Let's use sub_sp(24) for strict 8-byte AAPCS alignment!
    a = ThumbAsm(VA_HELPER_ALIAS_BUILD)
    a.push([4, 5, 6, 7, 8, 9, 10], lr=True)
    a.sub_sp(24)

    a.ldr_lit(4, SRAM_V17_BASE)
    # Parent = *[RAM_UI_MGR + 0x78] (tx_scr, exact match to v1.6 zoom_bg!)
    a.ldr_lit(0, RAM_UI_MGR)
    a.ldr_imm(0, 0, 0x78)
    a.cmp_imm(0, 0)
    a.bcc_w("exit", "eq")
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(5, 0)               # r5 = alias_bg
    a.str_imm(5, 4, 0x08)     # SRAM_ALIAS_BG

    a.mov_w_imm(1, 320)
    a.movs(2, 172)
    a.mov(0, 5)
    a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 5)
    a.bl(FN_LV_OBJ_ALIGN)
    a.bl(FN_LV_COLOR_BLACK)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 5)
    a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xB0); a.movs(2, 0); a.mov(0, 5)
    a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5)
    a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5)
    a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 5)
    a.bl(FN_LV_SET_PAD_ALL)
    a.movs(1, 0x10); a.mov(0, 5)  # LV_OBJ_FLAG_SCROLLABLE
    a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 5)
    a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_ALIAS_BG | 1); a.mov(0, 5)
    a.bl(FN_LV_OBJ_ADD_EVT)

    # Card: 304x160 centered inside alias_bg
    a.mov(0, 5)
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(6, 0)               # r6 = alias_card
    a.str_imm(6, 4, 0x0C)     # SRAM_ALIAS_CARD
    a.mov_w_imm(1, 304); a.movs(2, 160); a.mov(0, 6)
    a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 6)
    a.bl(FN_LV_OBJ_ALIGN)
    a.ldr_lit(0, 0x00222222)
    a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 6)
    a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 6)
    a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 6)
    a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 10); a.movs(2, 0); a.mov(0, 6)
    a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 6)
    a.bl(FN_LV_SET_PAD_ALL)
    a.movs(1, 0x10); a.mov(0, 6)
    a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 6)
    a.bl(FN_LV_GRP_REM_OBJ)

    # Back button: 44x32 at (6, 4) top-left (align=1 LV_ALIGN_TOP_LEFT)
    a.mov(0, 6)
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)               # r7 = back_btn
    a.str_imm(7, 4, 0x10)     # SRAM_ALIAS_BACK_BTN
    a.movs(1, 44); a.movs(2, 32); a.mov(0, 7)
    a.bl(FN_LV_OBJ_SET_SIZE)
    a.movs(3, 4); a.movs(2, 6); a.movs(1, 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ALIGN)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7)
    a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7)
    a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7)
    a.bl(FN_LV_SET_PAD_ALL)
    a.movs(1, 0x10); a.mov(0, 7)
    a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7)
    a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_ALIAS_BACK | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    # Back icon label inside back_btn: ui_create_label(back_btn, 9, 0, 0, FONT_BACK_ICON, white, "\xee\x9a\x92")
    a.bl(FN_LV_COLOR_WHITE)
    a.str_sp(0, 4)
    a.ldr_lit(0, ADDR_FONT_BACK_ICON)
    a.str_sp(0, 0)
    a.ldr_lit(0, VA_V15_STR_ICON_BACK)
    a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)

    # Title label: ui_create_label(card, 2(TOP_MID), 0, 8, FONT_ALIAS_CN, white, "")
    a.bl(FN_LV_COLOR_WHITE)
    a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_ALIAS_CN)
    a.str_sp(0, 0)
    a.ldr_lit(0, VA_STR_ALIAS_TITLE)
    a.str_sp(0, 8)
    a.movs(3, 8); a.movs(2, 0); a.movs(1, 2); a.mov(0, 6)
    a.bl(FN_UI_CREATE_LABEL)
    a.str_imm(0, 4, 0x14)     # SRAM_ALIAS_TITLE_LBL

    # 12 option buttons in 4x3 grid: 68x34 px, x = 8 + col*74, y = 40 + row*38
    a.mov_w_imm(8, 0)   # r8 = i (0..11)
    a.mov_w_imm(9, 0)   # r9 = col (0..3)
    a.mov_w_imm(10, 0)  # r10 = row (0..2)

    a.label("btn_loop")
    a.mov(0, 6)
    a.bl(FN_LV_OBJ_CREATE)
    a.mov(7, 0)  # r7 = btn

    # Store btn in SRAM_ALIAS_OPT_BTNS[i]
    a.mov(0, 8)
    a.lsls_imm(0, 0, 2)
    a.add_w_imm(1, 4, 0x18)
    a.str_reg(7, 1, 0)

    a.movs(1, 68); a.movs(2, 34); a.mov(0, 7)
    a.bl(FN_LV_OBJ_SET_SIZE)

    # x = 8 + col*74; y = 40 + row*38
    a.mov(0, 9)
    a.movs(1, 74)
    a.w(0xFB00, 0xF201)  # mul r2, r0, r1
    a.adds_imm8(2, 8)    # r2 = x
    a.mov(0, 10)
    a.movs(1, 38)
    a.w(0xFB00, 0xF301)  # mul r3, r0, r1
    a.adds_imm8(3, 40)   # r3 = y
    a.movs(1, 1)         # LV_ALIGN_TOP_LEFT
    a.mov(0, 7)
    a.bl(FN_LV_OBJ_ALIGN)

    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 7)
    a.bl(FN_LV_SET_BG_OPA)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7)
    a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 6); a.movs(2, 0); a.mov(0, 7)
    a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 7)
    a.bl(FN_LV_SET_PAD_ALL)
    a.movs(1, 0x10); a.mov(0, 7)
    a.bl(FN_LV_OBJ_CLR_FLAG)
    a.mov(0, 7)
    a.bl(FN_LV_GRP_REM_OBJ)
    a.movs(3, 0); a.movs(2, 0); a.ldr_lit(1, VA_CB_ALIAS_OPT | 1); a.mov(0, 7)
    a.bl(FN_LV_OBJ_ADD_EVT)

    # Button label: ui_create_label(btn, 9(CENTER), 0, 0, FONT_ALIAS_CN, white, VA_ALIAS_POPUP_STRS + i*8)
    a.bl(FN_LV_COLOR_WHITE)
    a.str_sp(0, 4)
    a.ldr_lit(0, VA_FONT_ALIAS_CN)
    a.str_sp(0, 0)
    a.mov(0, 8)
    a.lsls_imm(0, 0, 3)
    a.ldr_lit(1, VA_ALIAS_POPUP_STRS)
    a.add_reg(0, 0, 1)
    a.str_sp(0, 8)
    a.movs(3, 0); a.movs(2, 0); a.movs(1, 9); a.mov(0, 7)
    a.bl(FN_UI_CREATE_LABEL)

    # col++, if col == 4 { col = 0; row++ }
    a.mov(0, 9)
    a.adds_imm3(0, 0, 1)
    a.cmp_imm(0, 4)
    a.bcc("col_ok", "lo")
    a.movs(0, 0)
    a.mov(1, 10)
    a.adds_imm3(1, 1, 1)
    a.mov(10, 1)
    a.label("col_ok")
    a.mov(9, 0)

    a.mov(0, 8)
    a.adds_imm3(0, 0, 1)
    a.mov(8, 0)
    a.cmp_imm(0, 12)
    a.bcc_w("btn_loop", "lo")

    a.label("exit")
    a.add_sp(24)
    a.pop([4, 5, 6, 7, 8, 9, 10], pc=True)
    return a.build()


def build_helper_alias_open() -> tuple[bytes, int]:
    """
    void HELPER_ALIAS_OPEN(uint32_t grp)
      Lazy-builds overlay if needed, sets title "%c 灯位", syncs highlight, shows overlay.
    """
    a = ThumbAsm(VA_HELPER_ALIAS_OPEN)
    a.push([4, 5, 6], lr=True)
    a.mov(5, 0)  # r5 = grp
    a.ldr_lit(4, SRAM_V17_BASE)
    a.strb_imm(5, 4, 6)  # SRAM_ALIAS_GRP = grp
    a.movs(0, 0)
    a.strb_imm(0, 4, 7)  # SRAM_ALIAS_DEL_REQ = 0

    # Check if alias_bg already exists & is valid
    a.ldr_imm(0, 4, 0x08)
    a.cmp_imm(0, 0)
    a.bcc("need_build", "eq")
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("have_bg", "ne")

    a.label("need_build")
    a.bl(VA_HELPER_ALIAS_BUILD)

    a.label("have_bg")
    # Format title "%c 灯位"
    a.ldr_lit(0, RAM_BRAND)
    a.ldrb_imm(0, 0, 0)
    a.cmp_imm(0, 1)
    a.bcc("canon_t", "eq")
    a.cmp_imm(5, 0)
    a.bcc("m_t", "eq")
    a.mov(2, 5)
    a.adds_imm8(2, 0x40)
    a.b("fmt_t")
    a.label("m_t")
    a.movs(2, 0x4D)
    a.b("fmt_t")
    a.label("canon_t")
    a.mov(2, 5)
    a.adds_imm8(2, 0x41)
    a.label("fmt_t")
    a.ldr_lit(1, VA_STR_ALIAS_TITLE)
    a.ldr_imm(0, 4, 0x14)  # alias_title_lbl
    a.bl(FN_LV_LBL_SET_FMT)

    a.bl(VA_HELPER_ALIAS_SYNC_HL)

    # Clear LV_OBJ_FLAG_HIDDEN (1) on alias_bg and set SRAM_ALIAS_OPEN = 1
    a.ldr_imm(0, 4, 0x08)
    a.movs(1, 1)
    a.bl(FN_LV_OBJ_CLR_FLAG)
    a.movs(0, 1)
    a.strb_imm(0, 4, 5)  # SRAM_ALIAS_OPEN = 1

    a.pop([4, 5, 6], pc=True)
    return a.build()


def build_helper_alias_hide() -> tuple[bytes, int]:
    """
    void HELPER_ALIAS_HIDE(void)
      Hides alias_bg immediately and schedules deferred lv_obj_del on next main tick.
    """
    a = ThumbAsm(VA_HELPER_ALIAS_HIDE)
    a.push([4], lr=True)
    a.ldr_lit(4, SRAM_V17_BASE)
    a.movs(0, 0)
    a.strb_imm(0, 4, 5)  # SRAM_ALIAS_OPEN = 0
    a.movs(0, 1)
    a.strb_imm(0, 4, 7)  # SRAM_ALIAS_DEL_REQ = 1
    a.ldr_imm(0, 4, 0x08)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("done", "eq")
    a.ldr_imm(0, 4, 0x08)
    a.movs(1, 1)         # LV_OBJ_FLAG_HIDDEN
    a.bl(FN_LV_OBJ_ADD_FLAG)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_left_btn_alias() -> tuple[bytes, int]:
    """
    void CB_LEFT_BTN_ALIAS(lv_event_t *e)
      Intercepts LV_EVENT_LONG_PRESSED (5) on ui_tx->left_btn[0..4] to open Alias Picker.
      All other events tail-call stock 0x0802C850.
    """
    a = ThumbAsm(VA_CB_LEFT_BTN_ALIAS)
    a.push([4, 5, 6], lr=True)
    a.mov(4, 0)  # r4 = e
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 5)  # LV_EVENT_LONG_PRESSED
    a.bcc("orig", "ne")

    a.mov(0, 4)
    a.bl(FN_LV_EVT_CURR_TGT)
    a.mov(5, 0)  # r5 = target
    a.ldr_lit(6, RAM_UI_TX + 0x18)  # &left_btn[0]
    a.movs(4, 0)  # grp = 0
    a.label("find_grp")
    a.lsls_imm(0, 4, 2)
    a.ldr_reg(1, 6, 0)
    a.cmp_reg(1, 5)
    a.bcc("found", "eq")
    a.adds_imm3(4, 4, 1)
    a.cmp_imm(4, 5)
    a.bcc("find_grp", "lo")
    a.pop([4, 5, 6], pc=True)

    a.label("found")
    a.mov(0, 4)
    a.bl(VA_HELPER_ALIAS_OPEN)
    a.pop([4, 5, 6], pc=True)

    a.label("orig")
    a.mov(0, 4)
    a.pop([4, 5, 6], lr=True)
    a.b_w(FN_LEFT_BTN_CB_ORIG)
    return a.build()


def build_cb_alias_bg() -> tuple[bytes, int]:
    """Close Alias Picker when clicking the dimmed backdrop outside the card."""
    a = ThumbAsm(VA_CB_ALIAS_BG)
    a.push([4, 5], lr=True)
    a.mov(4, 0)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 7)  # LV_EVENT_CLICKED
    a.bcc("done", "ne")
    a.mov(0, 4)
    a.bl(FN_LV_EVT_TARGET)
    a.mov(5, 0)
    a.mov(0, 4)
    a.bl(FN_LV_EVT_CURR_TGT)
    a.cmp_reg(0, 5)
    a.bcc("done", "ne")
    a.bl(VA_HELPER_ALIAS_HIDE)
    a.label("done")
    a.pop([4, 5], pc=True)
    return a.build()


def build_cb_alias_back() -> tuple[bytes, int]:
    """Close Alias Picker when clicking the top-left Back button."""
    a = ThumbAsm(VA_CB_ALIAS_BACK)
    a.push([4], lr=True)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 7)  # LV_EVENT_CLICKED
    a.bcc("done", "ne")
    a.bl(VA_HELPER_ALIAS_HIDE)
    a.label("done")
    a.pop([4], pc=True)
    return a.build()


def build_cb_alias_opt() -> tuple[bytes, int]:
    """
    void CB_ALIAS_OPT(lv_event_t *e)
      Handles clicking one of the 12 alias buttons:
        SRAM_GRP_ALIAS[grp] = idx;
        HELPER_SYNC_GRP_LABEL(grp);
        HELPER_ALIAS_HIDE();
    """
    a = ThumbAsm(VA_CB_ALIAS_OPT)
    a.push([4, 5, 6, 7], lr=True)
    a.mov(4, 0)
    a.bl(FN_LV_EVT_CODE)
    a.cmp_imm(0, 7)  # LV_EVENT_CLICKED
    a.bcc("done", "ne")

    a.mov(0, 4)
    a.bl(FN_LV_EVT_CURR_TGT)
    a.mov(5, 0)  # r5 = clicked btn
    a.ldr_lit(4, SRAM_V17_BASE)
    a.add_w_imm(6, 4, 0x18)  # &SRAM_ALIAS_OPT_BTNS[0]
    a.movs(7, 0)             # idx = 0

    a.label("find_opt")
    a.lsls_imm(0, 7, 2)
    a.ldr_reg(1, 6, 0)
    a.cmp_reg(1, 5)
    a.bcc("found", "eq")
    a.adds_imm3(7, 7, 1)
    a.cmp_imm(7, 12)
    a.bcc("find_opt", "lo")
    a.b("done")

    a.label("found")
    a.ldrb_imm(6, 4, 6)      # grp = SRAM_ALIAS_GRP
    a.cmp_imm(6, 5)
    a.bcc("done", "hs")
    a.strb_reg(7, 4, 6)      # SRAM_GRP_ALIAS[grp] = idx
    a.mov(0, 6)
    a.bl(VA_HELPER_SYNC_GRP_LABEL)
    a.bl(VA_HELPER_ALIAS_HIDE)

    a.label("done")
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()


def build_stub_poll_v17_tail() -> tuple[bytes, int]:
    """
    Chained from VA_STUB_POLL_V16_TAIL:
      If SRAM_ALIAS_DEL_REQ != 0 and SRAM_ALIAS_OPEN == 0, safely lv_obj_del(alias_bg)
      and clear cached pointers, then tail-call FN_MAIN_POLL_ORIG (0x080273D0).
    """
    a = ThumbAsm(VA_STUB_POLL_V17_TAIL)
    a.ldr_lit(0, SRAM_ALIAS_DEL_REQ)
    a.ldrb_imm(1, 0, 0)
    a.cmp_imm(1, 0)
    a.bcc_w(FN_MAIN_POLL_ORIG, "eq")

    a.push([4], lr=True)
    a.movs(1, 0)
    a.strb_imm(1, 0, 0)      # clear SRAM_ALIAS_DEL_REQ
    a.ldr_lit(4, SRAM_V17_BASE)
    a.ldrb_imm(0, 4, 5)      # SRAM_ALIAS_OPEN
    a.cmp_imm(0, 0)
    a.bcc("exit", "ne")

    a.ldr_imm(0, 4, 0x08)    # SRAM_ALIAS_BG
    a.cmp_imm(0, 0)
    a.bcc("clr_ptrs", "eq")
    a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0)
    a.bcc("clr_ptrs", "eq")
    a.ldr_imm(0, 4, 0x08)
    a.bl(FN_LV_OBJ_DEL)

    a.label("clr_ptrs")
    a.movs(0, 0)
    a.str_imm(0, 4, 0x08)    # alias_bg = NULL
    a.str_imm(0, 4, 0x0C)    # alias_card = NULL
    a.str_imm(0, 4, 0x10)    # alias_back_btn = NULL
    a.str_imm(0, 4, 0x14)    # alias_title_lbl = NULL

    a.label("exit")
    a.pop([4], lr=True)
    a.b_w(FN_MAIN_POLL_ORIG)
    return a.build()


# ============================================================================
# Patch Application
# ============================================================================

class Patcher:
    def __init__(self, buf: bytearray):
        self.buf = buf
        self.log = []

    def _off(self, va: int) -> int:
        off = va - FLASH_BASE
        assert 0 <= off < BODY_SIZE, f"VA out of range: 0x{va:08x}"
        return off

    def write_free_data(self, va: int, data: bytes, desc: str):
        off = self._off(va)
        assert all(b == 0xFF for b in self.buf[off:off+len(data)]), f"Target 0x{va:08x} ({len(data)}B) not 0xFF!"
        self.buf[off:off+len(data)] = data
        self.log.append(f"  [DATA] 0x{va:08X} ({len(data):4d} B): {desc}")

    def write_free_code(self, va: int, built: tuple[bytes, int], desc: str):
        data, code_len = built
        dis_verify(data, va, code_len)
        self.write_free_data(va, data, f"{desc} (code={code_len}B, total={len(data)}B)")

    def patch_exact(self, va: int, expect: bytes, repl: bytes, desc: str, check_asm: bool = True):
        assert len(expect) == len(repl)
        off = self._off(va)
        cur = bytes(self.buf[off:off+len(expect)])
        assert cur == expect, f"Mismatch at 0x{va:08X}: got {cur.hex()}, expected {expect.hex()}"
        if check_asm:
            dis_verify(repl, va)
        self.buf[off:off+len(repl)] = repl
        self.log.append(f"  [HOOK] 0x{va:08X} ({len(repl):2d} B): {expect.hex()} -> {repl.hex()} | {desc}")


def main():
    orig_data = open(SRC_ORIG_BIN, "rb").read()
    assert hashlib.md5(orig_data[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5, "Original baseline corrupted!"

    v161_data = open(SRC_V161_BIN, "rb").read()
    assert len(v161_data) == TOTAL_SIZE
    assert hashlib.md5(v161_data[:BODY_SIZE]).hexdigest() == V161_BODY_MD5, "v1.6.1 Body MD5 mismatch!"
    assert hashlib.md5(v161_data).hexdigest() == V161_FULL_MD5, "v1.6.1 Full MD5 mismatch!"

    buf = bytearray(v161_data)
    p = Patcher(buf)

    # 1. String tables
    p.write_free_data(VA_STR_ALIAS_TITLE, "%c 灯位\x00".encode("utf-8"), "Title format '%c 灯位'")
    p.write_free_data(VA_STR_FMT_C, b"%c\x00", "Default letter format '%c'")

    popup_blob = bytearray()
    vert_blob = bytearray()
    for pop_s, vert_s in ALIAS_ITEMS:
        pb = pop_s.encode("utf-8") + b"\x00"
        vb = vert_s.encode("utf-8") + b"\x00"
        assert len(pb) <= 8, f"Popup string too long: {pop_s} ({len(pb)}B)"
        assert len(vb) <= 8, f"Vert string too long: {vert_s!r} ({len(vb)}B)"
        popup_blob.extend(pb.ljust(8, b"\x00"))
        vert_blob.extend(vb.ljust(8, b"\x00"))
    p.write_free_data(VA_ALIAS_POPUP_STRS, bytes(popup_blob), "12x8B popup option strings")
    p.write_free_data(VA_ALIAS_VERT_STRS, bytes(vert_blob), "12x8B vertical main-screen strings")

    # 2. Custom 4bpp anti-aliased Chinese font (22 glyphs)
    font_blob = build_custom_alias_font(VA_FONT_ALIAS_CN)
    assert VA_FONT_ALIAS_CN + len(font_blob) <= VA_HELPER_SYNC_GRP_LABEL, (
        f"Font overflow: ends at 0x{VA_FONT_ALIAS_CN + len(font_blob):08X}"
    )
    p.write_free_data(VA_FONT_ALIAS_CN, font_blob, f"FONT_ALIAS_CN (22 CN glyphs, 4bpp, fallback=0x0806FFD0)")

    # 3. Code helpers & callbacks
    p.write_free_code(VA_HELPER_SYNC_GRP_LABEL, build_helper_sync_grp_label(), "HELPER_SYNC_GRP_LABEL")
    p.write_free_code(VA_HELPER_ALIAS_SYNC_HL,  build_helper_alias_sync_hl(),  "HELPER_ALIAS_SYNC_HL")
    p.write_free_code(VA_HELPER_ALIAS_BUILD,    build_helper_alias_build(),    "HELPER_ALIAS_BUILD")
    p.write_free_code(VA_HELPER_ALIAS_OPEN,     build_helper_alias_open(),     "HELPER_ALIAS_OPEN")
    p.write_free_code(VA_HELPER_ALIAS_HIDE,     build_helper_alias_hide(),     "HELPER_ALIAS_HIDE")
    p.write_free_code(VA_CB_LEFT_BTN_ALIAS,     build_cb_left_btn_alias(),     "CB_LEFT_BTN_ALIAS")
    p.write_free_code(VA_CB_ALIAS_BG,           build_cb_alias_bg(),           "CB_ALIAS_BG")
    p.write_free_code(VA_CB_ALIAS_BACK,         build_cb_alias_back(),         "CB_ALIAS_BACK")
    p.write_free_code(VA_CB_ALIAS_OPT,          build_cb_alias_opt(),          "CB_ALIAS_OPT")
    p.write_free_code(VA_STUB_POLL_V17_TAIL,    build_stub_poll_v17_tail(),    "STUB_POLL_V17_TAIL")

    # 4. Hooks
    # 4.1 Extend boot-clear end from 0x2001FF20 to 0x2001FF58
    p.patch_exact(
        0x0809D11C,
        struct.pack("<I", 0x2001FF20),
        struct.pack("<I", SRAM_CLEAR_END_V17),
        "Extend boot-clear SRAM end to 0x2001FF58",
        check_asm=False,
    )

    # 4.2 Hook BAR label init at 0x080252BC:
    #     Original 8B: 99 f8 00 00 (ldrb.w r0, [sb]) 01 28 (cmp r0, #1) 56 d0 (beq 0x08025372)
    #     New 8B:      20 46 (mov r0, r4) + bl HELPER_SYNC_GRP_LABEL (4B) + b 0x080252E6 (2B)
    hook_lbl = struct.pack("<H", 0x4620) + enc_t32_bl(0x080252BE, VA_HELPER_SYNC_GRP_LABEL) + enc_t16_b(0x080252C2, 0x080252E6)
    p.patch_exact(
        0x080252BC,
        bytes.fromhex("99f80000012856d0"),
        hook_lbl,
        "Hook BAR label init -> HELPER_SYNC_GRP_LABEL(r4)",
    )

    # 4.3 Hook left_btn[0..4] callback literal pool at 0x0805E064
    p.patch_exact(
        0x0805E064,
        struct.pack("<I", FN_LEFT_BTN_CB_ORIG | 1),
        struct.pack("<I", VA_CB_LEFT_BTN_ALIAS | 1),
        "Hook left_btn[0..4] callback -> CB_LEFT_BTN_ALIAS",
        check_asm=False,
    )

    # 4.4 Chain VA_STUB_POLL_V16_TAIL exits (0x0809F108 beq.w, 0x0809F13E b.w) -> VA_STUB_POLL_V17_TAIL
    p.patch_exact(
        0x0809F108,
        enc_t32_bcc("eq", 0x0809F108, FN_MAIN_POLL_ORIG),
        enc_t32_bcc("eq", 0x0809F108, VA_STUB_POLL_V17_TAIL),
        "Chain V16 poll fast-exit -> STUB_POLL_V17_TAIL",
    )
    p.patch_exact(
        0x0809F13E,
        enc_t32_b(0x0809F13E, FN_MAIN_POLL_ORIG),
        enc_t32_b(0x0809F13E, VA_STUB_POLL_V17_TAIL),
        "Chain V16 poll slow-exit -> STUB_POLL_V17_TAIL",
    )

    # 5. Recompute Body MD5
    body_md5_bytes = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE+16] = body_md5_bytes
    body_md5 = body_md5_bytes.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    # Verify X5 sub-firmwares (0x0A0000..0x0E0FFF) 100% unchanged vs v1.6.1
    assert buf[0x0A0000:BODY_SIZE] == v161_data[0x0A0000:BODY_SIZE], "X5 region unexpectedly modified!"
    assert buf[BODY_SIZE+16:] == v161_data[BODY_SIZE+16:], "Footer metadata unexpectedly modified!"

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    diff_vs_v161 = sum(1 for a, b in zip(v161_data[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig_data[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    report = [
        "Godox iT32 V1.18 — Beta v1.7 (P0: TX Group Letter Chinese Alias 4x3 Picker)",
        "=" * 78,
        f"Base     : releases/v1.6.1/iT32_V1.18.bin (Body MD5: {V161_BODY_MD5})",
        f"Output   : beta/v1.7_grp_alias/iT32_V1.18.bin",
        f"Body MD5 : {body_md5}",
        f"Full MD5 : {full_md5}",
        f"Diff vs v1.6.1: +{diff_vs_v161} B (X5 sub-firmwares: 0 B)",
        f"Diff vs stock : {diff_vs_orig} B",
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
