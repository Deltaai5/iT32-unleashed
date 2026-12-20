#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v1.9.1 (Remove Group Letter from Modeling Lamp & Min Power Popup Titles):
  Builds cleanly on top of verified read-only `releases/v1.9/iT32_V1.18.bin`
  and outputs ONLY to `beta/v1.9.1_modlamp_title/iT32_V1.18.bin`.

  Change:
    - VA_STR_FMT_CN   (0x0809DBD0, 16 B): "%c 造型灯\0"   -> "造型灯\0"   (0xFF padded)
    - VA_STR_FMT_EN   (0x0809DBE0, 12 B): "%c Model\0"    -> "Model\0"    (0xFF padded)
    - VA_STR_MINP_CN  (0x080A4414, 16 B): "%c 最低功率\0" -> "最低功率\0" (0xFF padded)
    - 0 B code changes, 0 B X5 sub-firmware changes, 0 B SRAM changes.
    - When `lv_label_set_text_fmt(lbl, fmt, ch)` is called without `%c `, it simply
      displays plain "造型灯" / "Model" / "最低功率" regardless of brand/group index.
"""

import ctypes
import hashlib
import os
import struct

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V19_BIN = os.path.join(ROOT, "releases", "v1.9", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v1.9.1_modlamp_title")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V19_BODY_MD5 = "1847cb227d2bf5bce36724b13a9dc4c7"
V19_FULL_MD5 = "e44c8ab0538dd6319f7bc5b49d472e42"

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

VA_STR_FMT_CN = 0x0809DBD0
OLD_CN = b"%c \xe9\x80\xa0\xe5\x9e\x8b\xe7\x81\xaf\x00\xff\xff\xff"  # 16 B
NEW_CN = b"\xe9\x80\xa0\xe5\x9e\x8b\xe7\x81\xaf\x00\xff\xff\xff\xff\xff\xff"  # 16 B

VA_STR_FMT_EN = 0x0809DBE0
OLD_EN = b"%c Model\x00\xff\xff\xff"  # 12 B
NEW_EN = b"Model\x00\xff\xff\xff\xff\xff\xff"  # 12 B

VA_STR_MINP_CN = 0x080A4414
OLD_MINP = b"%c \xe6\x9c\x80\xe4\xbd\x8e\xe5\x8a\x9f\xe7\x8e\x87\x00"  # 16 B
NEW_MINP = b"\xe6\x9c\x80\xe4\xbd\x8e\xe5\x8a\x9f\xe7\x8e\x87\x00\xff\xff\xff"  # 16 B

VA_FONT_PRESET_20 = 0x080A5480
VA_STUB_V19_EEPROM_PACK = 0x080A5B00
VA_NEW_YU_BMP = 0x080A5A1C  # inside free 0xFF tail of FONT_PRESET_20 (before 0x080A5B00)


def render_yu_22px_4bpp() -> tuple[int, int, bytes]:
    """Rasterize '预' with Windows GDI Microsoft YaHei px_height=22, weight=400 -> (bw, bh, 4bpp bytes)."""
    gdi32 = ctypes.windll.gdi32
    user32 = ctypes.windll.user32

    class FIXED(ctypes.Structure):
        _fields_ = [("fract", ctypes.c_ushort), ("value", ctypes.c_short)]

    class MAT2(ctypes.Structure):
        _fields_ = [("eM11", FIXED), ("eM12", FIXED), ("eM21", FIXED), ("eM22", FIXED)]

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class GLYPHMETRICS(ctypes.Structure):
        _fields_ = [
            ("gmBlackBoxX", ctypes.c_uint),
            ("gmBlackBoxY", ctypes.c_uint),
            ("gmptGlyphOrigin", POINT),
            ("gmCellIncX", ctypes.c_short),
            ("gmCellIncY", ctypes.c_short),
        ]

    hdc = user32.GetDC(0)
    memdc = gdi32.CreateCompatibleDC(hdc)
    hfont = gdi32.CreateFontW(-22, 0, 0, 0, 400, 0, 0, 0, 134, 0, 0, 4, 0, "Microsoft YaHei")
    oldf = gdi32.SelectObject(memdc, hfont)
    mat = MAT2(FIXED(0, 1), FIXED(0, 0), FIXED(0, 0), FIXED(0, 1))
    gm = GLYPHMETRICS()
    sz = gdi32.GetGlyphOutlineW(memdc, ord("预"), 6, ctypes.byref(gm), 0, None, ctypes.byref(mat))
    assert sz > 0
    raw_buf = ctypes.create_string_buffer(sz)
    gdi32.GetGlyphOutlineW(memdc, ord("预"), 6, ctypes.byref(gm), sz, raw_buf, ctypes.byref(mat))
    bw, bh = int(gm.gmBlackBoxX), int(gm.gmBlackBoxY)
    stride = (bw + 3) & ~3
    pixels = []
    for y in range(bh):
        for x in range(bw):
            v = raw_buf.raw[y * stride + x]
            pixels.append(min(15, (v * 15 + 32) // 64))
    if len(pixels) & 1:
        pixels.append(0)
    packed = bytearray()
    for i in range(0, len(pixels), 2):
        packed.append((pixels[i] << 4) | pixels[i + 1])
    gdi32.SelectObject(memdc, oldf)
    gdi32.DeleteObject(hfont)
    gdi32.DeleteDC(memdc)
    user32.ReleaseDC(0, hdc)
    return bw, bh, bytes(packed)


def main():
    with open(SRC_ORIG_BIN, "rb") as f:
        orig = f.read()
    assert len(orig) == TOTAL_SIZE
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5

    with open(SRC_V19_BIN, "rb") as f:
        v19 = f.read()
    assert len(v19) == TOTAL_SIZE
    assert hashlib.md5(v19[:BODY_SIZE]).hexdigest() == V19_BODY_MD5
    assert hashlib.md5(v19).hexdigest() == V19_FULL_MD5

    out = bytearray(v19)

    off_cn = VA_STR_FMT_CN - FLASH_BASE
    assert bytes(out[off_cn:off_cn + len(OLD_CN)]) == OLD_CN, f"Unexpected CN string: {out[off_cn:off_cn+len(OLD_CN)]!r}"
    out[off_cn:off_cn + len(NEW_CN)] = NEW_CN

    off_en = VA_STR_FMT_EN - FLASH_BASE
    assert bytes(out[off_en:off_en + len(OLD_EN)]) == OLD_EN, f"Unexpected EN string: {out[off_en:off_en+len(OLD_EN)]!r}"
    out[off_en:off_en + len(NEW_EN)] = NEW_EN

    off_minp = VA_STR_MINP_CN - FLASH_BASE
    assert bytes(out[off_minp:off_minp + len(OLD_MINP)]) == OLD_MINP, f"Unexpected MINP string: {out[off_minp:off_minp+len(OLD_MINP)]!r}"
    out[off_minp:off_minp + len(NEW_MINP)] = NEW_MINP

    # Align '预' glyph (gid=7 in FONT_PRESET_20 @ 0x080A5480) to match stock '设' (22x20, ofs_y=-2, adv=22)
    yu_bw, yu_bh, yu_bmp = render_yu_22px_4bpp()
    assert yu_bw == 21 and yu_bh == 20 and len(yu_bmp) == 210, f"Unexpected '预' metrics: {yu_bw}x{yu_bh}, {len(yu_bmp)} B"
    assert VA_NEW_YU_BMP + len(yu_bmp) <= VA_STUB_V19_EEPROM_PACK
    new_yu_off = VA_NEW_YU_BMP - FLASH_BASE
    assert all(b == 0xFF for b in out[new_yu_off:new_yu_off + len(yu_bmp)]), "New '预' bmp region not 0xFF!"
    out[new_yu_off:new_yu_off + len(yu_bmp)] = yu_bmp

    dsc_va = struct.unpack_from("<I", out, VA_FONT_PRESET_20 - FLASH_BASE + 16)[0]
    va_bmp, va_gdsc = struct.unpack_from("<II", out, dsc_va - FLASH_BASE)
    gdsc_yu_off = (va_gdsc - FLASH_BASE) + 7 * 16  # gid=7 ('预')
    old_bi, old_adv, old_bw, old_bh, old_ox, old_oy = struct.unpack_from("<IIHHhh", out, gdsc_yu_off)
    assert (old_bw, old_bh, old_ox, old_oy) == (18, 19, 1, -4), (
        f"Unexpected original '预' dsc: {(old_bw, old_bh, old_ox, old_oy)}"
    )
    new_bi = VA_NEW_YU_BMP - va_bmp
    # Match stock '设' (0x0806FFD0): box=22x20, ofs=(0,-2), adv=22.0, y=[-2,18]
    struct.pack_into("<IIHHhh", out, gdsc_yu_off, new_bi, 22 * 16, yu_bw, yu_bh, 0, -2)

    # Recompute 16-byte Body MD5 trailer at 0x0E1000..0x0E100F
    body_md5 = hashlib.md5(out[:BODY_SIZE]).digest()
    out[BODY_SIZE:BODY_SIZE + 16] = body_md5
    full_md5 = hashlib.md5(out).hexdigest()

    # Verify diffs
    changed_offsets = [i for i in range(BODY_SIZE) if v19[i] != out[i]]
    assert all(
        (off_cn <= i < off_en + len(NEW_EN))
        or (off_minp <= i < off_minp + len(NEW_MINP))
        or (gdsc_yu_off <= i < gdsc_yu_off + 16)
        or (new_yu_off <= i < new_yu_off + len(yu_bmp))
        for i in changed_offsets
    ), f"Unexpected diff offsets: {changed_offsets}"
    x5_diff = sum(1 for a, b in zip(v19[0x0A0000:BODY_SIZE], out[0x0A0000:BODY_SIZE]) if a != b)
    assert x5_diff == 0, f"X5 sub-firmwares unexpectedly modified ({x5_diff} B)!"

    # Verify trailing strings untouched (VAL/ICON/EMPTY)
    assert bytes(out[0x0809DBEC - FLASH_BASE:0x0809DBF0 - FLASH_BASE]) == b"%d\x00\xff"
    assert bytes(out[0x0809DBF0 - FLASH_BASE:0x0809DBF8 - FLASH_BASE]) == b"\xee\x9a\x92\x00\xff\xff\xff\xff"
    assert bytes(out[0x0809DBF8 - FLASH_BASE:0x0809DC00 - FLASH_BASE]) == b"\x00\xff\xff\xff\xff\xff\xff\xff"

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(out)

    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], out[:BODY_SIZE]) if a != b)
    report = (
        f"Godox iT32 V1.18 Beta v1.9.1 — Plain Modeling Lamp & Min Power Popup Titles\n"
        f"============================================================================\n"
        f"Base:     releases/v1.9/iT32_V1.18.bin (Body MD5: {V19_BODY_MD5})\n"
        f"Output:   beta/v1.9.1_modlamp_title/iT32_V1.18.bin\n"
        f"Body MD5: {body_md5.hex()}\n"
        f"Full MD5: {full_md5}\n"
        f"Changes:\n"
        f"  - 0x0809DBD0 (CN fmt):   \"%c 造型灯\"   -> \"造型灯\"\n"
        f"  - 0x0809DBE0 (EN fmt):   \"%c Model\"    -> \"Model\"\n"
        f"  - 0x080A4414 (MINP fmt): \"%c 最低功率\" -> \"最低功率\"\n"
        f"  - FONT_PRESET_20 gid=7 ('预'): 18x19 ofs=(1,-4) adv=20 -> 21x20 ofs=(0,-2) adv=22 (bmp @ 0x{VA_NEW_YU_BMP:08X}, {len(yu_bmp)} B)\n"
        f"Delta vs v1.9: {len(changed_offsets)} B changed\n"
        f"Delta vs orig: {diff_vs_orig} B\n"
        f"X5 sub-fw delta vs v1.9: {x5_diff} B\n"
    )
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write(report)
    print(report)


if __name__ == "__main__":
    main()
