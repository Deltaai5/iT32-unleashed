#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v2.X UI Polish (UI-only pass on top of v2.X TTL fix + space opt)
  Reproducibly builds `beta/v2.X/iT32_V1.18.bin` from read-only `beta/v2.0_shoot/iT32_V1.18.bin`
  by first running `patch_v2x_ttl_fix.main()` and then applying ONLY UI polish changes:

  1) Unified larger drawer font (`px_height=23, line_height=28, base_line=5, weight=500`, strictly
     larger than official `0x0806FFD0` `19px / line_h=24` menu font):
       - `VA_FONT_DRW_CN_24` @ `0x0809C274` (inside `0x0809C274..0x0809CFFF` 3,468 B free block):
         12 glyphs `体,光,全,单,拍,比,认,设,锁,预,群,默`, `fallback -> VA_FONT_DRW_EN_24`.
       - `VA_FONT_DRW_EN_24` @ `0x080AB380` (inside `0x080AB380..0x080ABFFF` 3,200 B free tail):
         21 glyphs `:ABCDEFHLMORSUacdelno`, `fallback -> 0x0806FFD0` (handles space `' '` cleanly).
     (Keeps `all_bar` `-`/`0.0`/`+` on `VA_V18_FONT_DRW_BIG` and `Undo/Redo` icon on `VA_FONT_UNDO_ICON`.)

  2) Boxed, enlarged Back buttons across all 5 custom popups/pages (`selector=0`, zero multi-selector leak):
       - Shared `VA_HELPER_STYLE_BACK_BTN(r0=btn, r1=w, r2=h, r3=xy_packed)` @ `0x080A2B00`
         (`bg=#2A2A2A`, `border=#555555`, `border_w=1`, `radius=8`, `pad_all=0`, calls `lv_group_remove_obj`).
       - `v1.5` Modeling lamp (`0x0809DCF0`): `52x36 @ (6, 6)` (title at `x=64`).
       - `v1.6` Remote Zoom (`0x0809F272`): `50x32 @ (4, 4)` (title at `x=58`).
       - `v1.7` Group Alias (`0x080A0EFA`): `52x32 @ (4, 4)` (title at `x=58`).
       - `v1.8` Min Power (`0x080A4948`): `56x34 @ (6, 6)` (centered title `TOP_MID`).
       - `v1.9` Preset Manager (`0x080A6292`): `84x32 @ (4, 2)` (centered title `TOP_MID`, slots at `y>=36`),
         plus icon centered (`LV_ALIGN_CENTER`, `(0, 0)`).

  3) Drawer layout reorder, shorter `all_bar`, zero gray borders, unified shoot mode (`默认拍`/`单拍`/`群拍`):
       - Preserves exact `drawer_scroll` child order (`0..7, -2, -1`) so child-index helpers need 0 changes.
       - Row 1 (`y=4..56`, `h=52`, `16 px` gap below): `all_bar` `170x52@(12,4)`, `-`/`+` `48x48`,
         `光比锁` `(186,17)`, `lock_sw` `(258,15)`.
       - Row 2 (`y=72..128`, `h=56`): `Undo/Redo` `144x56@(12,72)` (icon `(14,0)`, txt `(46,0)`), `预设` `144x56@(164,72)`.
       - Row 3 (`y=138..194`, `h=56`): `Solo/HOLD` `144x56@(12,138)`, `Roll Call` `144x56@(164,138)`.
       - Row 4 (`y=204..260`, `h=56`): `全体OFF` `144x56@(12,204)`, `默认拍/单拍/群拍` `144x56@(164,204)`.
       - Spacer: `1x12@(0,264)`.
       - `border_w = 0` on all drawer boxes, plus shake-end (`0x080A39EE`) and ALL_OFF release (`0x080A36C0`)
         patched to restore `border_w = 0`.
       - `VA_HELPER_SYNC_SHOOT_BTN_V2` (`0x080AAF00 -> b.w`):
           * `0 (默认拍)`: `bg=#242424`, `border_w=0`, `"默认拍"`
           * `1 (单拍)` & `2 (群拍)`: `bg=#1A332A`, `border_w=2`, `border_col=#2ECC71`, `"单拍"` / `"群拍"`.

  Zero non-UI logic touched; X5 sub-firmwares & SRAM layout identical to v2.X TTL fix + space opt.
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV_SITE = os.path.join(ROOT, ".venv", "Lib", "site-packages")
if VENV_SITE not in sys.path:
    sys.path.insert(0, VENV_SITE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import patch_v18_global_drawer as v18p
import patch_v2x_ttl_fix as v2x_base
from patch_v20_solo_lock import enc_bl, enc_bw

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v2.X")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

# ---- Stock LVGL v8.2 functions ----
FN_LV_COLOR_HEX      = 0x08042A7C
FN_LV_COLOR_WHITE    = 0x08042BCE
FN_LV_GRP_REM_OBJ    = 0x0804860C
FN_LV_LABEL_CREATE   = 0x08049E04
FN_LV_LABEL_SET_TEXT = 0x0804AB8C
FN_LV_OBJ_ALIGN      = 0x0804B8CA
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
FN_LV_SET_TEXT_COL   = 0x0804FEEC
FN_LV_SET_TEXT_FONT  = 0x0804FF04
FN_LV_SET_TEXT_LSP   = 0x0804FF18
FN_UI_CREATE_SWITCH  = 0x08057794
FN_LOCK_INIT_HELPER  = 0x0805A42C
FN_LV_FONT_MAIN_24   = 0x0806FFD0

SRAM_DRAWER_SCROLL   = 0x2001FEFC
SRAM_SYS_FLAGS       = 0x2001FE7C

# ---- New UI Polish Allocations (all verified 0xFF free) ----
VA_FONT_DRW_CN_24    = 0x0809C274  # 3,468 B block 0x0809C274..0x0809CFFF
VA_FONT_DRW_EN_24    = 0x080AB380  # 3,200 B tail  0x080AB380..0x080ABFFF

# Reclaimed v1.8 dead block: 0x080A2AF4..0x080A309F (1,452 B contiguous 0xFF)
VA_HELPER_STYLE_BACK_BTN   = 0x080A2B00
VA_STUB_BACK_MODLAMP       = 0x080A2BC0
VA_STUB_BACK_ZOOM          = 0x080A2BE0
VA_STUB_BACK_ALIAS         = 0x080A2C00
VA_STUB_BACK_MINP          = 0x080A2C20
VA_STUB_BACK_PRESET        = 0x080A2C40
VA_STUB_CREATE_LOCK_SW     = 0x080A2C60  # passes w=53, h=29 stack args to FN_UI_CREATE_SWITCH
VA_STR_SHOOT_MODES_V2      = 0x080A2C80  # 3 x 12 B = 36 B: "默认拍", "单拍", "群拍"
VA_HELPER_SYNC_SHOOT_V2    = 0x080A2CC0  # green border on 单拍 & 群拍, border_w=0 on 默认拍
VA_STR_LOCK_CREDITS        = 0x080A2DC0  # 3-line UTF-8 lock-screen credits
VA_STUB_LOCK_CREDITS       = 0x080A2E20  # calls FN_LOCK_INIT_HELPER(0) then creates credits label
VA_FONT_CREDIT_15          = 0x080A8750  # 2,224 B free in 0x080A874E..0x080A8FFF (15px credit font)

ThumbAsm = v18p.ThumbAsm


def build_helper_style_back_btn() -> bytes:
    """
    Shared boxed back-button helper (`selector=0`, 0 B multi-selector leak):
      r0 = btn (lv_obj_t*)
      r1 = w
      r2 = h
      r3 = x | (y << 8)
    Calls: lv_group_remove_obj(btn), lv_obj_set_size(btn, w, h),
           lv_obj_align(btn, TOP_LEFT=1, x, y),
           bg=#2A2A2A (opa 0xFF), border=#555555 (w=1, opa 0xFF), radius=8, pad_all=0.
    Preserves r4..r7!
    """
    a = ThumbAsm(VA_HELPER_STYLE_BACK_BTN)
    a.push([4, 5, 6, 7], lr=True)
    a.mov(4, 0)                      # btn
    a.mov(5, 1)                      # w
    a.mov(6, 2)                      # h
    a.mov(7, 3)                      # x | (y << 8)

    a.mov(0, 4); a.bl(FN_LV_GRP_REM_OBJ)
    a.mov(0, 4); a.mov(1, 5); a.mov(2, 6); a.bl(FN_LV_OBJ_SET_SIZE)
    a.mov(0, 4); a.movs(1, 1)        # LV_ALIGN_TOP_LEFT = 1
    a.raw(struct.pack("<HH", 0xB2FA, 0x0000)[:2])  # uxtb r2, r7 (x)
    a.lsrs_imm(3, 7, 8)              # y = r7 >> 8
    a.bl(FN_LV_OBJ_ALIGN)

    a.ldr_lit(0, 0x002A2A2A); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BG_COLOR)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BG_OPA)

    a.ldr_lit(0, 0x00555555); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(1, 1); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BORDER_W)
    a.movs(1, 0xFF); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_BORDER_OPA)

    a.movs(1, 8); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_RADIUS)
    a.movs(1, 0); a.movs(2, 0); a.mov(0, 4); a.bl(FN_LV_SET_PAD_ALL)

    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_back_wrapper(base_va: int, w: int, h: int, x: int, y: int) -> bytes:
    """Thin wrapper setting (w, h, x, y) and tail-calling VA_HELPER_STYLE_BACK_BTN."""
    a = ThumbAsm(base_va)
    a.movs(1, w)
    a.movs(2, h)
    a.mov_w_imm(3, (y << 8) | x)
    a.b_w(VA_HELPER_STYLE_BACK_BTN)
    return a.build()[0]


def build_stub_create_lock_sw() -> bytes:
    """
    Wrapper around FN_UI_CREATE_SWITCH(r0=parent, r1=align, r2=x, r3=y, [sp]=53, [sp+4]=29).
    Fixes missing stack args in v2.0_solo_hold that caused width=(int16_t)0xC274=-15756.
    """
    a = ThumbAsm(VA_STUB_CREATE_LOCK_SW)
    a.push([4], lr=True)
    a.raw(struct.pack("<H", 0xB082))  # sub sp, #8
    a.movs(4, 53)
    a.raw(struct.pack("<H", 0x9400))  # str r4, [sp, #0]
    a.movs(4, 29)
    a.raw(struct.pack("<H", 0x9401))  # str r4, [sp, #4]
    a.bl(FN_UI_CREATE_SWITCH)
    a.raw(struct.pack("<H", 0xB002))  # add sp, #8
    a.pop([4], pc=True)
    return a.build()[0]


def build_helper_sync_shoot_v2() -> bytes:
    """
    Updated shoot-mode button sync (selector=0, zero LV_STYLE_OPA):
      * 0 (默认拍): bg=#242424, border_w=0,               text="默认拍"
      * 1 (单拍):   bg=#1A332A, border_w=2, brd=#2ECC71,  text="单拍"
      * 2 (群拍):   bg=#1A332A, border_w=2, brd=#2ECC71,  text="群拍"
    """
    a = ThumbAsm(VA_HELPER_SYNC_SHOOT_V2)
    a.push([4, 5, 6, 7], lr=True)

    a.ldr_lit(0, SRAM_DRAWER_SCROLL)
    a.ldr_imm(4, 0, 0)
    a.cmp_imm(4, 0); a.bcc_w("done", "eq")
    a.mov(0, 4); a.bl(FN_LV_OBJ_IS_VALID)
    a.cmp_imm(0, 0); a.bcc_w("done", "eq")

    # shoot_btn = lv_obj_get_child(scroll, -2)
    a.mov(0, 4); a.raw(struct.pack("<HH", 0xF06F, 0x0101))  # mvn r1, #1 (-2)
    a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(5, 0)
    a.cmp_imm(5, 0); a.bcc_w("done", "eq")

    # lbl = lv_obj_get_child(shoot_btn, 0)
    a.mov(0, 5); a.movs(1, 0)
    a.bl(FN_LV_OBJ_GET_CHILD)
    a.mov(6, 0)
    a.cmp_imm(6, 0); a.bcc_w("done", "eq")

    # mode = (SRAM_SYS_FLAGS >> 28) & 3; clamp >= 3 to 0
    a.ldr_lit(0, SRAM_SYS_FLAGS)
    a.ldr_imm(0, 0, 0)
    a.lsrs_imm(3, 0, 28)
    a.raw(struct.pack("<HH", 0xF003, 0x0303))  # and r3, r3, #3
    a.cmp_imm(3, 2); a.bcc("mode_ok", "ls")
    a.movs(3, 0)
    a.label("mode_ok")

    # Default (mode == 0): bg=#242424, border_w=0
    a.cmp_imm(3, 0); a.bcc("is_active", "ne")
    a.ldr_lit(4, 0x00242424)
    a.movs(7, 0)              # border_w = 0
    a.b("apply")

    # Active (mode == 1 单拍 or mode == 2 群拍): bg=#1A332A, border_w=2, border_col=#2ECC71
    a.label("is_active")
    a.ldr_lit(4, 0x001A332A)
    a.movs(7, 2)              # border_w = 2

    a.label("apply")
    # Save mode (r3) across LVGL calls using push {r3, r7} (8-byte aligned)
    a.push([3, 7], lr=False)
    a.mov(0, 4); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 5); a.movs(2, 0); a.bl(FN_LV_SET_BG_COLOR)

    a.ldr_imm(7, 13, 4)       # peek border_w
    a.mov(0, 5); a.mov(1, 7); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_W)
    a.cmp_imm(7, 0); a.bcc("skip_bcol", "eq")
    a.ldr_lit(0, 0x002ECC71); a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0); a.mov(0, 5); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_COL)
    a.movs(1, 0xFF); a.mov(0, 5); a.movs(2, 0); a.bl(FN_LV_SET_BORDER_OPA)
    a.label("skip_bcol")

    a.pop([3, 7], pc=False)
    # text = VA_STR_SHOOT_MODES_V2 + mode * 12
    a.movs(0, 12)
    a.raw(struct.pack("<H", 0x4358))          # muls r0, r3
    a.ldr_lit(1, VA_STR_SHOOT_MODES_V2)
    a.raw(struct.pack("<H", 0x1809))          # adds r1, r1, r0
    a.mov(0, 6); a.bl(FN_LV_LABEL_SET_TEXT)

    a.label("done")
    a.pop([4, 5, 6, 7], pc=True)
    return a.build()[0]


def build_stub_lock_credits() -> bytes:
    """
    Hooked at 0x0805B8C8 inside the boot lock-screen builder (r4 = ui struct, [r4+0x58] = lock_scr):
      1) Calls original FN_LOCK_INIT_HELPER(0)
      2) Creates a child label on [r4+0x58] with VA_FONT_CREDIT_15, color #B0B0B0,
         line_space=3, TOP_LEFT (46, 94), selector=0, text=VA_STR_LOCK_CREDITS.
    Preserves r4..r5 (and r6..r7).
    """
    a = ThumbAsm(VA_STUB_LOCK_CREDITS)
    a.push([4, 5], lr=True)
    a.bl(FN_LOCK_INIT_HELPER)

    a.ldr_imm(0, 4, 0x58)
    a.bl(FN_LV_LABEL_CREATE)
    a.mov(5, 0)

    a.ldr_lit(1, VA_FONT_CREDIT_15)
    a.movs(2, 0)
    a.mov(0, 5)
    a.bl(FN_LV_SET_TEXT_FONT)

    a.ldr_lit(0, 0x00B0B0B0)
    a.bl(FN_LV_COLOR_HEX)
    a.mov(1, 0)
    a.movs(2, 0)
    a.mov(0, 5)
    a.bl(FN_LV_SET_TEXT_COL)

    a.movs(1, 3)
    a.movs(2, 0)
    a.mov(0, 5)
    a.bl(FN_LV_SET_TEXT_LSP)

    a.movs(3, 94)
    a.movs(2, 46)
    a.movs(1, 1)  # LV_ALIGN_TOP_LEFT
    a.mov(0, 5)
    a.bl(FN_LV_OBJ_ALIGN)

    a.ldr_lit(1, VA_STR_LOCK_CREDITS)
    a.mov(0, 5)
    a.bl(FN_LV_LABEL_SET_TEXT)

    a.pop([4, 5], pc=True)
    return a.build()[0]


def movs_r1(val: int) -> bytes:
    assert 0 <= val <= 255
    return struct.pack("<H", 0x2100 | val)


def movs_r2(val: int) -> bytes:
    assert 0 <= val <= 255
    return struct.pack("<H", 0x2200 | val)


def movs_r3(val: int) -> bytes:
    assert 0 <= val <= 255
    return struct.pack("<H", 0x2300 | val)


def main():
    # Step 0: Reproducibly build beta/v2.X from v2.0_shoot + TTL fix + space opt
    v2x_base.main()

    with open(SRC_ORIG_BIN, "rb") as f:
        orig = f.read()
    with open(OUT_BIN, "rb") as f:
        base_v2x = f.read()

    buf = bytearray(base_v2x)
    report = [
        "",
        "=== v2.X UI Polish Pass ===",
    ]

    def put_free(va: int, data: bytes, desc: str):
        off = va - FLASH_BASE
        assert buf[off:off + len(data)] == b"\xFF" * len(data), f"{desc}: not 0xFF at 0x{va:08X}"
        buf[off:off + len(data)] = data
        report.append(f"  VA 0x{va:08X} ({len(data):4d}B) {desc}")

    def put_patch(va: int, old_hex: str, new_b: bytes, desc: str):
        off = va - FLASH_BASE
        old_b = bytes.fromhex(old_hex)
        assert len(old_b) == len(new_b), f"{desc}: length mismatch"
        cur = bytes(buf[off:off + len(old_b)])
        assert cur == old_b, f"{desc} @ 0x{va:08X}: expected {old_hex}, got {cur.hex()}"
        buf[off:off + len(new_b)] = new_b
        report.append(f"  VA 0x{va:08X} ({len(new_b):2d}B) {desc}: {old_b.hex()} -> {new_b.hex()}")

    def put_u32(va: int, old_val: int, new_val: int, desc: str):
        off = va - FLASH_BASE
        cur = struct.unpack_from("<I", buf, off)[0]
        assert cur == old_val, f"{desc} @ 0x{va:08X}: expected 0x{old_val:08X}, got 0x{cur:08X}"
        struct.pack_into("<I", buf, off, new_val)
        report.append(f"  VA 0x{va:08X} ( 4B) {desc}: 0x{old_val:08X} -> 0x{new_val:08X}")

    # 1. Unified larger drawer fonts (px_height=23, line_height=28, base_line=5, weight=500)
    fcn = bytearray(v18p.build_custom_4bpp_font(
        VA_FONT_DRW_CN_24,
        list("体光全单拍比认设锁预群默"),
        px_height=23, line_height=28, base_line=5, weight=500, cjk_adv_px=23,
    ))
    struct.pack_into("<I", fcn, 0x14, VA_FONT_DRW_EN_24)  # chain fallback -> EN 24
    assert len(fcn) <= 3468, f"FONT_DRW_CN_24 overflow: {len(fcn)} B"
    put_free(VA_FONT_DRW_CN_24, bytes(fcn), "FONT_DRW_CN_24 (12 CN glyphs, px=23 lh=28, fb->EN_24)")

    fen = bytearray(v18p.build_custom_4bpp_font(
        VA_FONT_DRW_EN_24,
        list(":ABCDEFHLMORSUacdelno"),
        px_height=23, line_height=28, base_line=5, weight=500, cjk_adv_px=23,
    ))
    struct.pack_into("<I", fen, 0x14, FN_LV_FONT_MAIN_24)  # chain fallback -> stock 0x0806FFD0
    assert VA_FONT_DRW_EN_24 + len(fen) <= 0x080AC000, f"FONT_DRW_EN_24 overflow: {len(fen)} B"
    put_free(VA_FONT_DRW_EN_24, bytes(fen), "FONT_DRW_EN_24 (21 EN glyphs, px=23 lh=28, fb->0x0806FFD0)")

    # 2. Shared boxed back-button helper + 5 popup/page hooks
    put_free(VA_HELPER_STYLE_BACK_BTN, build_helper_style_back_btn(), "HELPER_STYLE_BACK_BTN (selector=0)")
    for va_stub, w, h, x, y, hook_va, old_bl, name in [
        (VA_STUB_BACK_MODLAMP, 52, 36, 6, 6, 0x0809DCF0, "aaf78cfc", "v1.5 modlamp back btn"),
        (VA_STUB_BACK_ZOOM,    50, 32, 4, 4, 0x0809F272, "a9f7cbf9", "v1.6 zoom back btn"),
        (VA_STUB_BACK_ALIAS,   52, 32, 4, 4, 0x080A0EFA, "a7f787fb", "v1.7 alias back btn"),
        (VA_STUB_BACK_MINP,    56, 34, 6, 6, 0x080A4948, "a3f760fe", "v1.8 minp back btn"),
        (VA_STUB_BACK_PRESET,  76, 30, 10, 3, 0x080A6FF0, "a1f70cfb", "v2.0 preset back btn"),
    ]:
        put_free(va_stub, build_back_wrapper(va_stub, w, h, x, y), f"STUB_BACK {name} ({w}x{h}@({x},{y}))")
        put_patch(hook_va, old_bl, enc_bl(hook_va, va_stub), f"Hook {name} -> boxed")
    # Center active v2.0 preset back arrow icon (was LEFT_MID +14, 0 for 110px wide invisible btn)
    put_patch(0x080A7018, "00230e220721", bytes.fromhex("002300220921"), "v2.0 preset back icon -> CENTER(0,0)")

    # 3. Unified shoot-mode strings (3 x 12 B) + sync helper (green border on 单拍 & 群拍, none on 默认拍)
    strs_v2 = b"".join(s.encode("utf-8").ljust(12, b"\x00") for s in ["默认拍", "单拍", "群拍"])
    assert len(strs_v2) == 36
    put_free(VA_STR_SHOOT_MODES_V2, strs_v2, "STR_SHOOT_MODES_V2[3] (默认拍/单拍/群拍)")
    put_free(VA_HELPER_SYNC_SHOOT_V2, build_helper_sync_shoot_v2(), "HELPER_SYNC_SHOOT_V2 (green brd on 单拍/群拍)")
    put_patch(0x080AAF00, "f8b5dff8", enc_bw(0x080AAF00, VA_HELPER_SYNC_SHOOT_V2),
              "Redirect HELPER_SYNC_SHOOT_BTN -> V2")

    # 4. Drawer scroll & Row 1: shift scroll up 10px (y:26->16, h:146->156), grow all_bar upward
    #    166x54@(12,0) [drawer_bg y=16..70, bottom edge unchanged], -/+ 50x50,
    #    光比锁 @(184,27), lock_sw 53x29@(258,27)
    put_patch(0x080A7634, "9222", movs_r2(156), "drawer_scroll h 146 -> 156")
    put_patch(0x080A763C, "1a23", movs_r3(16),  "drawer_scroll y 26 -> 16")
    put_patch(0x080A7698, "b4214022", movs_r1(166) + movs_r2(54), "all_bar size 180x64 -> 166x54")
    put_patch(0x080A76A2, "0423", movs_r3(0), "all_bar align y 4 -> 0")
    put_patch(0x080A7722, "34213c22", movs_r1(50) + movs_r2(50),  "all_bar minus 52x60 -> 50x50")
    put_patch(0x080A77C2, "34213c22", movs_r1(50) + movs_r2(50),  "all_bar plus  52x60 -> 50x50")
    put_patch(0x080A784E, "1923c622", movs_r3(27) + movs_r2(184), "光比锁 align (198,25) -> (184,27)")
    put_patch(0x080A785A, "152340f20012", movs_r3(27) + bytes.fromhex("40f20212"), "lock_sw align (256,21) -> (258,27)")
    put_free(VA_STUB_CREATE_LOCK_SW, build_stub_create_lock_sw(), "STUB_CREATE_LOCK_SW (w=53, h=29)")
    put_patch(0x080A7864, "aff796ff", enc_bl(0x080A7864, VA_STUB_CREATE_LOCK_SW),
              "Hook lock_sw create -> STUB_CREATE_LOCK_SW")

    # 4b. Active Solo text color: #000000 (black) -> #FFFFFF (lv_color_white)
    put_patch(0x080A7382, "00209bf77afb", b"\x00\xbf" + enc_bl(0x080A7384, FN_LV_COLOR_WHITE),
              "Solo active text -> white (#FFFFFF)")

    # 5. Drawer Rows 2-4 reorder (shifted +10px inside drawer_scroll to keep screen y unchanged;
    #    preserving exact child indices 3..7, -2, -1!)
    # child 3: 预设 -> Row 2 Right: 144x56 @ (164, 82)
    put_patch(0x080A789A, "8e214022", movs_r1(144) + movs_r2(56), "预设 size -> 144x56")
    put_patch(0x080A78A4, "4c230c22", movs_r3(82) + movs_r2(164), "预设 align -> (164,82) [R2R]")
    # child 4: 全体OFF -> Row 4 Left: 144x56 @ (12, 214)
    put_patch(0x080A794E, "94214022", movs_r1(144) + movs_r2(56), "全体OFF size -> 144x56")
    put_patch(0x080A7958, "4c23a222", movs_r3(214) + movs_r2(12), "全体OFF align -> (12,214) [R4L]")
    # child 5: Solo/HOLD -> Row 3 Left: 144x56 @ (12, 148)
    put_patch(0x080A7A04, "8e214022", movs_r1(144) + movs_r2(56), "Solo size -> 144x56")
    put_patch(0x080A7A0E, "94230c22", movs_r3(148) + movs_r2(12), "Solo align -> (12,148) [R3L]")
    # child 6: Undo/Redo -> Row 2 Left: 144x56 @ (12, 82), icon (14,0), txt (46,0)
    put_patch(0x080A7ABE, "94214022", movs_r1(144) + movs_r2(56), "Undo size -> 144x56")
    put_patch(0x080A7AC8, "9423a222", movs_r3(82) + movs_r2(12),  "Undo align -> (12,82) [R2L]")
    put_patch(0x080A9ED0, "1822", movs_r2(14), "Undo icon x -> 14")
    put_patch(0x080A9F08, "3a22", movs_r2(46), "Undo text x -> 46")
    # child 7: spacer -> 1x20 @ (0, 255) (255+20=275 > R4 bottom 270)
    put_patch(0x080A7B4C, "0a22", movs_r2(20), "spacer h -> 20")
    put_patch(0x080A7B54, "d623", movs_r3(255), "spacer y -> 255 (255+20=275, clears R4 y=270)")
    # child -1: Roll Call -> Row 3 Right: 144x56 @ (164, 148)
    put_patch(0x080AA7CE, "8e2100bf3c22", movs_r1(144) + b"\x00\xbf" + movs_r2(56), "Roll Call size -> 144x56")
    put_patch(0x080AA7DA, "dc230c22", movs_r3(148) + movs_r2(164), "Roll Call align -> (164,148) [R3R]")
    # child -2: Shoot Mode -> Row 4 Right: 144x56 @ (164, 214)
    put_patch(0x080AB092, "94213c22", movs_r1(144) + movs_r2(56), "Shoot size -> 144x56")
    put_patch(0x080AB09C, "dc23a222", movs_r3(214) + movs_r2(164), "Shoot align -> (164,214) [R4R]")

    # 6. Remove ALL gray borders on drawer boxes (border_w = 0) + shake end + ALL_OFF release
    for va, desc in [
        (0x080A76CA, "all_bar border_w 1 -> 0"),
        (0x080A78CC, "预设 border_w 1 -> 0"),
        (0x080A7980, "全体OFF border_w 1 -> 0"),
        (0x080A7A36, "Solo border_w 1 -> 0"),
        (0x080A7AF0, "Undo border_w 1 -> 0"),
        (0x080AA802, "Roll Call border_w 1 -> 0"),
        (0x080AB0C4, "Shoot border_w 1 -> 0"),
        (0x080A36C0, "CB_ALL_OFF release border_w 1 -> 0"),
        (0x080A39EE, "all_bar shake end border_w 1 -> 0"),
    ]:
        put_patch(va, "0121", movs_r1(0), desc)

    # 7. Unify all 7 drawer text labels to VA_FONT_DRW_CN_24 (px=23, lh=28 > stock 24!)
    for va, old_val, desc in [
        (0x080A7BC8, 0x080A1480, "Drawer DRW_20 (光比锁/全体OFF) -> DRW_CN_24"),
        (0x080A7BDC, 0x080A5480, "Drawer PRESET_20 (预设) -> DRW_CN_24"),
        (0x080A7BF4, 0x0806FFD0, "Drawer STOCK_24 (Solo/HOLD) -> DRW_CN_24"),
        (0x080A9F24, 0x0806FFD0, "Undo text STOCK_24 -> DRW_CN_24"),
        (0x080AA8A0, 0x0806FFD0, "Roll Call STOCK_24 -> DRW_CN_24"),
        (0x080AB15C, 0x080AA9C0, "Shoot SHOOT_20 -> DRW_CN_24"),
    ]:
        put_u32(va, old_val, VA_FONT_DRW_CN_24, desc)
    put_u32(0x080AB160, 0x080AA9A0, VA_STR_SHOOT_MODES_V2, "Shoot initial label -> 默认拍")

    # 8. Boot lock-screen credit text (3 lines below shifted unlock prompt)
    credit_chars = list("固件开发：当前版本免费源·禁止商用Delta2.X")
    fcr = bytearray(v18p.build_custom_4bpp_font(
        VA_FONT_CREDIT_15,
        credit_chars,
        px_height=15, line_height=19, base_line=3, weight=400, cjk_adv_px=15,
    ))
    struct.pack_into("<I", fcr, 0x14, FN_LV_FONT_MAIN_24)
    assert VA_FONT_CREDIT_15 + len(fcr) <= 0x080A9000, f"FONT_CREDIT_15 overflow: {len(fcr)} B"
    put_free(VA_FONT_CREDIT_15, bytes(fcr), "FONT_CREDIT_15 (25 glyphs, px=15 lh=19, fb->0x0806FFD0)")

    credit_str = "固件开发：Delta\n当前版本：2.X\n免费开源·禁止商用\x00".encode("utf-8")
    put_free(VA_STR_LOCK_CREDITS, credit_str, "STR_LOCK_CREDITS (3 lines UTF-8)")
    put_free(VA_STUB_LOCK_CREDITS, build_stub_lock_credits(), "STUB_LOCK_CREDITS (selector=0)")
    put_patch(0x0805B8C8, "fef7b0fd", enc_bl(0x0805B8C8, VA_STUB_LOCK_CREDITS),
              "Hook lock screen builder -> STUB_LOCK_CREDITS")
    # Shift CN unlock prompt: LEFT_MID (46,0) lh+14 -> TOP_LEFT (46,18) lsp=8
    put_patch(0x0805B918, "00232e220721", movs_r3(18) + movs_r2(46) + movs_r1(1),
              "Lock CN prompt -> TOP_LEFT (46,18)")
    put_patch(0x0805B934, "0e21", movs_r1(8), "Lock CN prompt line_space 14 -> 8")
    # Shift EN unlock prompt: LEFT_MID (26,0) lh+13 -> TOP_LEFT (26,20) lsp=8
    put_patch(0x0805B8EE, "00231a220721", movs_r3(20) + movs_r2(26) + movs_r1(1),
              "Lock EN prompt -> TOP_LEFT (26,20)")
    put_patch(0x0805B90A, "0d21", movs_r1(8), "Lock EN prompt line_space 13 -> 8")

    # Sanity check: boot SRAM ceiling untouched, X5 sub-firmwares untouched vs base_v2x
    assert struct.unpack_from("<I", buf, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78
    assert buf[0x0A0000:0x0E1000] == base_v2x[0x0A0000:0x0E1000], "UI pass unexpectedly modified X5 sub-firmwares!"

    # Recompute 16-byte Body MD5
    body_md5_raw = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_raw
    body_md5 = body_md5_raw.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    diff_vs_prev = sum(1 for a, b in zip(base_v2x[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    report.append(f"FONT_DRW_CN_24: {len(fcn)} B @ 0x{VA_FONT_DRW_CN_24:08X} (line_h=28, fb=0x{VA_FONT_DRW_EN_24:08X})")
    report.append(f"FONT_DRW_EN_24: {len(fen)} B @ 0x{VA_FONT_DRW_EN_24:08X} (line_h=28, fb=0x{FN_LV_FONT_MAIN_24:08X})")
    report.append(f"UI Polish diff vs TTL+opt base: {diff_vs_prev} B | Diff vs stock: {diff_vs_orig} B")
    report.append(f"Body MD5: {body_md5}")
    report.append(f"Full MD5: {full_md5}")

    with open(REPORT_PATH, "a", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")
    print("\n".join(report))


if __name__ == "__main__":
    main()
