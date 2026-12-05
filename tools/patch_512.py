import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB

ORIG_BIN = "iT32_V1.18.bin"
PATCHED_256_BIN = os.path.join("patched_256", "iT32_V1.18.bin")
OUT_DIR = "patched_512"
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_TXT = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

IT32_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
ORIG_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
ORIG_256_MD5 = "6811e2fe7a14c3f070bd59f0b3aaad50"

# ============================================================================
# Thumb-2 Encoders (verified by Capstone round-trip on every single emitted ins)
# ============================================================================
def enc_t16_cmp_imm(rn: int, imm8: int) -> bytes:
    assert 0 <= rn <= 7 and 0 <= imm8 <= 0xFF
    return struct.pack("<H", 0x2800 | (rn << 8) | imm8)

def enc_t16_movs_imm(rd: int, imm8: int) -> bytes:
    assert 0 <= rd <= 7 and 0 <= imm8 <= 0xFF
    return struct.pack("<H", 0x2000 | (rd << 8) | imm8)

def enc_t16_b(src_va: int, dst_va: int) -> bytes:
    diff = dst_va - (src_va + 4)
    assert diff % 2 == 0 and -2048 <= diff <= 2046, f"T16 B out of range: {diff}"
    imm11 = (diff >> 1) & 0x7FF
    return struct.pack("<H", 0xE000 | imm11)

def enc_t16_bcc(cond: int, src_va: int, dst_va: int) -> bytes:
    diff = dst_va - (src_va + 4)
    assert diff % 2 == 0 and -256 <= diff <= 254, f"T16 Bcc out of range: {diff}"
    imm8 = (diff >> 1) & 0xFF
    return struct.pack("<H", 0xD000 | (cond << 8) | imm8)

def enc_t16_it(firstcond: int, mask: int = 0x8) -> bytes:
    # Single-instruction IT: mask = 0x8
    return struct.pack("<H", 0xBF00 | (firstcond << 4) | mask)

def enc_t16_nop() -> bytes:
    return struct.pack("<H", 0xBF00)

def enc_t32_b(src_va: int, dst_va: int) -> bytes:
    """Thumb-2 B.W (Encoding T4): range +/-16MB."""
    diff = dst_va - (src_va + 4)
    assert diff % 2 == 0 and -(1 << 24) <= diff < (1 << 24), f"B.W out of range: {diff}"
    S = (diff >> 24) & 1
    I1 = (diff >> 23) & 1
    I2 = (diff >> 22) & 1
    J1 = (~(I1 ^ S)) & 1
    J2 = (~(I2 ^ S)) & 1
    imm10 = (diff >> 12) & 0x3FF
    imm11 = (diff >> 1) & 0x7FF
    hw1 = 0xF000 | (S << 10) | imm10
    hw2 = 0x9000 | (J1 << 13) | (J2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)

def enc_t32_bcc(cond: int, src_va: int, dst_va: int) -> bytes:
    """Thumb-2 B<cond>.W (Encoding T3): range +/-1MB."""
    assert 0 <= cond <= 13
    diff = dst_va - (src_va + 4)
    assert diff % 2 == 0 and -(1 << 20) <= diff < (1 << 20), f"Bcc.W out of range: {diff}"
    S = (diff >> 20) & 1
    J2 = (diff >> 19) & 1
    J1 = (diff >> 18) & 1
    imm6 = (diff >> 12) & 0x3F
    imm11 = (diff >> 1) & 0x7FF
    hw1 = 0xF000 | (S << 10) | (cond << 6) | imm6
    hw2 = 0x8000 | (J1 << 13) | (J2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)

def enc_t32_add_imm(rd: int, rn: int, imm8: int) -> bytes:
    """Thumb-2 ADD.W Rd, Rn, #imm8 (Encoding T3, S=0, i=0, imm3=0)."""
    assert 0 <= rd <= 12 and 0 <= rn <= 12 and 0 <= imm8 <= 0xFF
    hw1 = 0xF100 | rn
    hw2 = (rd << 8) | imm8
    return struct.pack("<HH", hw1, hw2)

# Condition codes
COND_LO = 0x3  # CC / LO (unsigned <)
COND_HS = 0x2  # CS / HS (unsigned >=)
COND_HI = 0x8  # HI (unsigned >)
COND_LS = 0x9  # LS (unsigned <=)

# ============================================================================
# 1. Immediate-byte patches (M-mode -> 0x5A = 1/512; S1/S2 -> 0x50 = 1/256)
# ============================================================================
IMM_PATCHES = [
    # 1a. Central power step clamp & 0.1-stop DOWN (0x0802e504)
    (0x0802e59c, 0x50, 0x5a, "Power step helper: 0.1-stop DOWN limit cmp #0x50 -> #0x5a"),
    (0x0802e694, 0x46, 0x5a, "Power step helper: normal M lower-power clamp cmp #0x46 -> #0x5a"),
    (0x0802e69c, 0x46, 0x5a, "Power step helper: normal M lower-power clamp movs #0x46 -> #0x5a"),
    (0x0802e6b6, 0x46, 0x5a, "Power step helper: wireless TX HSS lower-power clamp cmp #0x46 -> #0x5a"),

    # 1b. ALL-groups synchronous dimming stop check (0x0802e150)
    (0x0802e240, 0x50, 0x5a, "ALL-groups sync adjust: M lower-power stop cmp.w sb, #0x50 -> #0x5a"),

    # 2. M-mode UI display clamp (0x08020010) -- UI natively supports 512 (0x200) at 0x080200de!
    (0x08020028, 0x46, 0x5a, "UI display: M power clamp cmp #0x46 -> #0x5a"),
    (0x08020030, 0x46, 0x5a, "UI display: M power clamp movne #0x46 -> #0x5a"),

    # 3. Mode / HSS switch group array clamp (0x0801fd60)
    (0x0801fd86, 0x46, 0x5a, "Group clamp: clamp register lr #0x46 -> #0x5a"),
    (0x0801fde8, 0x46, 0x5a, "Group clamp: normal M group power cmp #0x46 -> #0x5a"),
    (0x0801fe5e, 0x46, 0x5a, "Group clamp: wireless TX HSS group power cmp #0x46 -> #0x5a"),

    # 4. EEPROM restore, direct set, and TCM clamp (0x20000b05)
    (0x08023b4e, 0x46, 0x5a, "EEPROM restore: group M power cmp #0x46 -> #0x5a"),
    (0x08023b52, 0x46, 0x5a, "EEPROM restore: group M power movhi #0x46 -> #0x5a"),
    (0x08026dc4, 0x46, 0x5a, "Direct M power setter: cmp #0x46 -> #0x5a"),
    (0x08026dcc, 0x46, 0x5a, "Direct M power setter: movne #0x46 -> #0x5a"),
    (0x0802fac2, 0x46, 0x5a, "TCM (TTL->M): clamp cmp #0x46 -> #0x5a"),
    (0x0802fac6, 0x46, 0x5a, "TCM (TTL->M): clamp movhs #0x46 -> #0x5a"),

    # 5. Optical S1/S2 standalone power (0x20000af6 -> safely capped at 0x50 = 1/256 for 0x08062d04[0..80])
    (0x08014a80, 0x46, 0x50, "S1/S2 dial dec 1: cmp #0x46 -> #0x50 (LUT 0x08062d04 safe max)"),
    (0x08014a84, 0x46, 0x50, "S1/S2 dial dec 1: movs #0x46 -> #0x50"),
    (0x08014a9a, 0x46, 0x50, "S1/S2 dial dec 2: cmp #0x46 -> #0x50"),
    (0x08014a9e, 0x46, 0x50, "S1/S2 dial dec 2: movhs #0x46 -> #0x50"),
    (0x0801d9d2, 0x46, 0x50, "S1/S2 dial inc 1: cmp #0x46 -> #0x50"),
    (0x0801d9d6, 0x46, 0x50, "S1/S2 dial inc 1: movhi #0x46 -> #0x50"),
    (0x0801da04, 0x46, 0x50, "S1/S2 dial inc 2: cmp #0x46 -> #0x50"),
    (0x0801da08, 0x46, 0x50, "S1/S2 dial inc 2: movhi #0x46 -> #0x50"),
    (0x08023f02, 0x46, 0x50, "S1/S2 EEPROM restore: cmp #0x46 -> #0x50"),
    (0x08023f06, 0x46, 0x50, "S1/S2 EEPROM restore: movhi #0x46 -> #0x50"),

    # 6. LVGL slider refresh (0x08059290) -> 0x5A (90) / 0x1B (27) / 0x5B (91)
    (0x080592c6, 0x46, 0x5a, "Slider refresh init: r8 (0.1-stop max) #0x46 -> #0x5a"),
    (0x080592ca, 0x15, 0x1b, "Slider refresh init: sb (1/3-stop max) #0x15 -> #0x1b"),
    # Block 1
    (0x080593fa, 0x47, 0x5b, "Slider refresh blk1: visual bar max #0x47 -> #0x5b"),
    (0x08059408, 0x46, 0x5a, "Slider refresh blk1: visual bar invert #0x46 -> #0x5a"),
    (0x08059426, 0x15, 0x1b, "Slider refresh blk1: 1/3-stop slider range #0x15 -> #0x1b"),
    (0x0805942e, 0x15, 0x1b, "Slider refresh blk1: 1/3-stop slider clamp #0x15 -> #0x1b"),
    (0x0805943c, 0x46, 0x5a, "Slider refresh blk1: 0.1-stop slider range #0x46 -> #0x5a"),
    (0x08059444, 0x46, 0x5a, "Slider refresh blk1: 0.1-stop slider clamp #0x46 -> #0x5a"),
    # Block 2
    (0x08059574, 0x47, 0x5b, "Slider refresh blk2: visual bar max #0x47 -> #0x5b"),
    (0x08059582, 0x46, 0x5a, "Slider refresh blk2: visual bar invert #0x46 -> #0x5a"),
    (0x080595a0, 0x15, 0x1b, "Slider refresh blk2: 1/3-stop slider range #0x15 -> #0x1b"),
    (0x080595a8, 0x15, 0x1b, "Slider refresh blk2: 1/3-stop slider clamp #0x15 -> #0x1b"),
    (0x080595ae, 0x46, 0x5a, "Slider refresh blk2: 0.1-stop slider range #0x46 -> #0x5a"),
    (0x080595b6, 0x46, 0x5a, "Slider refresh blk2: 0.1-stop slider clamp #0x46 -> #0x5a"),
    # Block 3 (4-group cards)
    (0x08059754, 0x47, 0x5b, "Slider refresh blk3: visual bar max #0x47 -> #0x5b"),
    (0x08059766, 0x46, 0x5a, "Slider refresh blk3: visual bar invert #0x46 -> #0x5a"),
    (0x08059784, 0x15, 0x1b, "Slider refresh blk3: 1/3-stop slider range #0x15 -> #0x1b"),
    (0x0805978c, 0x15, 0x1b, "Slider refresh blk3: 1/3-stop slider clamp cmp #0x15 -> #0x1b"),
    (0x08059790, 0x15, 0x1b, "Slider refresh blk3: 1/3-stop slider clamp movhi #0x15 -> #0x1b"),
    (0x08059802, 0x46, 0x5a, "Slider refresh blk3: 0.1-stop slider range #0x46 -> #0x5a"),
    (0x0805980a, 0x46, 0x5a, "Slider refresh blk3: 0.1-stop slider clamp cmp #0x46 -> #0x5a"),
    (0x0805980e, 0x46, 0x5a, "Slider refresh blk3: 0.1-stop slider clamp movhi #0x46 -> #0x5a"),

    # 7. LVGL Slider callback #1 (0x08025882)
    (0x0802589c, 0x46, 0x5a, "Slider cb1: pos_01 = 0x5a - power"),
    (0x080258ae, 0x15, 0x1b, "Slider cb1: 1/3-stop edge check r0 #0x15 -> #0x1b"),
    (0x080258b2, 0x15, 0x1b, "Slider cb1: 1/3-stop edge check fp #0x15 -> #0x1b"),
    (0x080258f2, 0x15, 0x1b, "Slider cb1: 1/3-stop max check r0 #0x15 -> #0x1b"),
    (0x080258fa, 0x15, 0x1b, "Slider cb1: 1/3-stop max check sl #0x15 -> #0x1b"),
    (0x08025998, 0x46, 0x5a, "Slider cb1: 0.1-stop max check r0 #0x46 -> #0x5a"),
    (0x080259a0, 0x46, 0x5a, "Slider cb1: 0.1-stop max check ip #0x46 -> #0x5a"),
    (0x080259c6, 0x46, 0x5a, "Slider cb1: 0.1-stop clamp cmp #0x46 -> #0x5a"),
    (0x080259d6, 0x46, 0x5a, "Slider cb1: 0.1-stop clamp movhi #0x46 -> #0x5a"),
    (0x080259d8, 0x46, 0x5a, "Slider cb1: 0.1-stop invert power = 0x5a - pos"),
    (0x08025a76, 0x15, 0x1b, "Slider cb1: 1/3-stop clamp cmp #0x15 -> #0x1b"),
    (0x08025a7a, 0x15, 0x1b, "Slider cb1: 1/3-stop clamp movhi #0x15 -> #0x1b"),
    (0x08025a7c, 0x15, 0x1b, "Slider cb1: 1/3-stop invert #0x15 -> #0x1b"),
    (0x08025ab0, 0x46, 0x5a, "Slider cb1: visual bar invert #0x46 -> #0x5a (+1 at 0x08025ca6)"),

    # 8. LVGL Slider callback #2 (0x080264e6)
    (0x080264f8, 0x46, 0x5a, "Slider cb2: pos_01 = 0x5a - power"),
    (0x08026508, 0x15, 0x1b, "Slider cb2: 1/3-stop edge check r2 #0x15 -> #0x1b"),
    (0x0802650c, 0x15, 0x1b, "Slider cb2: 1/3-stop edge check r7 #0x15 -> #0x1b"),
    (0x0802654c, 0x15, 0x1b, "Slider cb2: 1/3-stop max check r2 #0x15 -> #0x1b"),
    (0x08026550, 0x15, 0x1b, "Slider cb2: 1/3-stop max check r7 #0x15 -> #0x1b"),
    (0x08026562, 0x15, 0x1b, "Slider cb2: 1/3-stop clamp cmp #0x15 -> #0x1b"),
    (0x08026566, 0x15, 0x1b, "Slider cb2: 1/3-stop clamp movhi #0x15 -> #0x1b"),
    (0x08026568, 0x15, 0x1b, "Slider cb2: 1/3-stop invert #0x15 -> #0x1b"),
    (0x0802659c, 0x47, 0x5b, "Slider cb2: visual bar invert #0x47 -> #0x5b"),
    (0x080265b0, 0x46, 0x5a, "Slider cb2: 0.1-stop max check r2 #0x46 -> #0x5a"),
    (0x080265b4, 0x46, 0x5a, "Slider cb2: 0.1-stop max check ip #0x46 -> #0x5a"),
    (0x080265ca, 0x46, 0x5a, "Slider cb2: 0.1-stop clamp cmp #0x46 -> #0x5a"),
    (0x080265ce, 0x46, 0x5a, "Slider cb2: 0.1-stop clamp movhi #0x46 -> #0x5a"),
    (0x080265d0, 0x46, 0x5a, "Slider cb2: 0.1-stop invert power = 0x5a - pos"),

    # 9. LVGL Slider callback #3 (0x0802ab92)
    (0x0802aba4, 0x46, 0x5a, "Slider cb3: pos_01 = 0x5a - power"),
    (0x0802abb4, 0x15, 0x1b, "Slider cb3: 1/3-stop edge check r2 #0x15 -> #0x1b"),
    (0x0802abb8, 0x15, 0x1b, "Slider cb3: 1/3-stop edge check r7 #0x15 -> #0x1b"),
    (0x0802abf8, 0x15, 0x1b, "Slider cb3: 1/3-stop max check r2 #0x15 -> #0x1b"),
    (0x0802abfc, 0x15, 0x1b, "Slider cb3: 1/3-stop max check r7 #0x15 -> #0x1b"),
    (0x0802ac0e, 0x15, 0x1b, "Slider cb3: 1/3-stop clamp cmp #0x15 -> #0x1b"),
    (0x0802ac12, 0x15, 0x1b, "Slider cb3: 1/3-stop clamp movhi #0x15 -> #0x1b"),
    (0x0802ac14, 0x15, 0x1b, "Slider cb3: 1/3-stop invert #0x15 -> #0x1b"),
    (0x0802ac48, 0x47, 0x5b, "Slider cb3: visual bar invert #0x47 -> #0x5b"),
    (0x0802ac5c, 0x46, 0x5a, "Slider cb3: 0.1-stop max check r2 #0x46 -> #0x5a"),
    (0x0802ac60, 0x46, 0x5a, "Slider cb3: 0.1-stop max check ip #0x46 -> #0x5a"),
    (0x0802ac76, 0x46, 0x5a, "Slider cb3: 0.1-stop clamp cmp #0x46 -> #0x5a"),
    (0x0802ac7a, 0x46, 0x5a, "Slider cb3: 0.1-stop clamp movhi #0x46 -> #0x5a"),
    (0x0802ac7c, 0x46, 0x5a, "Slider cb3: 0.1-stop invert power = 0x5a - pos"),

    # 10. IGBT M + Multi LUT index reversal: rsb #0x50 -> #0x64 (100 - idx, indexing TTL0[0..100])
    (0x0800dcd8, 0x50, 0x64, "IGBT M LUT idx (fn1): rsb #0x50 -> #0x64 (TTL0)"),
    (0x0800dde4, 0x50, 0x64, "IGBT Multi LUT idx (fn1): rsb #0x50 -> #0x64 (TTL0)"),
    (0x08017606, 0x50, 0x64, "IGBT M LUT idx (fn2): rsb #0x50 -> #0x64 (TTL0)"),
    (0x08017840, 0x50, 0x64, "IGBT Multi LUT idx (fn2): rsb #0x50 -> #0x64 (TTL0)"),
    (0x08018e0e, 0x50, 0x64, "IGBT M LUT idx (fn3): rsb #0x50 -> #0x64 (TTL0)"),
    (0x08018e4e, 0x50, 0x64, "IGBT Multi LUT idx (fn4): rsb #0x50 -> #0x64 (TTL0)"),
    (0x0801e986, 0x50, 0x64, "IGBT M LUT idx (fn5): rsb #0x50 -> #0x64 (TTL0)"),
    (0x0801eb3a, 0x50, 0x64, "IGBT Multi LUT idx (fn5): rsb #0x50 -> #0x64 (TTL0)"),
    (0x080214bc, 0x50, 0x64, "IGBT M LUT idx (fn6): rsb #0x50 -> #0x64 (TTL0)"),
    (0x080215d6, 0x50, 0x64, "IGBT Multi LUT idx (fn6): rsb #0x50 -> #0x64 (TTL0)"),
    (0x08021d32, 0x50, 0x64, "IGBT M LUT idx (fn7): rsb #0x50 -> #0x64 (TTL0)"),
    (0x08021f22, 0x50, 0x64, "IGBT Multi LUT idx (fn7): rsb #0x50 -> #0x64 (TTL0)"),
    (0x080277bc, 0x50, 0x64, "IGBT M LUT idx (fn8): rsb #0x50 -> #0x64 (TTL0)"),
    (0x08027a48, 0x50, 0x64, "IGBT Multi LUT idx (fn8): rsb #0x50 -> #0x64 (TTL0)"),

    # 11. IGBT HSS M LUT index reversal: rsb #0x50 -> #0x64 (100 - idx, indexing HSS_TTL[0..100])
    (0x0800dfbc, 0x50, 0x64, "IGBT HSS M LUT idx (fn1): rsb #0x50 -> #0x64 (HSS_TTL)"),
    (0x08017a96, 0x50, 0x64, "IGBT HSS M LUT idx (fn2): rsb #0x50 -> #0x64 (HSS_TTL)"),
    (0x08018d80, 0x50, 0x64, "IGBT HSS M LUT idx (fn3): rsb #0x50 -> #0x64 (HSS_TTL)"),
    (0x0801ed18, 0x50, 0x64, "IGBT HSS M LUT idx (fn4): rsb #0x50 -> #0x64 (HSS_TTL)"),
    (0x08021742, 0x50, 0x64, "IGBT HSS M LUT idx (fn5): rsb #0x50 -> #0x64 (HSS_TTL)"),
    (0x0802214a, 0x50, 0x64, "IGBT HSS M LUT idx (fn6): rsb #0x50 -> #0x64 (HSS_TTL)"),
    (0x08027cde, 0x50, 0x64, "IGBT HSS M LUT idx (fn7): rsb #0x50 -> #0x64 (HSS_TTL)"),
]

# ============================================================================
# 2. IGBT LUT literal pool redirections (8 M -> TTL0, 7 HSS_M -> HSS_TTL)
# ============================================================================
POOL_PATCHES = [
    # 8 M/Multi pools: 0x080628c0 (M0[2][81]) -> 0x08062a04 (TTL0[2][101], TTL0[20:101]==M0[0:81])
    (0x0800de18, 0x080628c0, 0x08062a04, "IGBT M/Multi LUT pool (fn1): M0 -> TTL0"),
    (0x0801786c, 0x080628c0, 0x08062a04, "IGBT M/Multi LUT pool (fn2): M0 -> TTL0"),
    (0x08018e40, 0x080628c0, 0x08062a04, "IGBT M LUT pool (fn3): M0 -> TTL0"),
    (0x08018e80, 0x080628c0, 0x08062a04, "IGBT Multi LUT pool (fn4): M0 -> TTL0"),
    (0x0801eb64, 0x080628c0, 0x08062a04, "IGBT M/Multi LUT pool (fn5): M0 -> TTL0"),
    (0x080215f0, 0x080628c0, 0x08062a04, "IGBT M/Multi LUT pool (fn6): M0 -> TTL0"),
    (0x08021f4c, 0x080628c0, 0x08062a04, "IGBT M/Multi LUT pool (fn7): M0 -> TTL0"),
    (0x08027a70, 0x080628c0, 0x08062a04, "IGBT M/Multi LUT pool (fn8): M0 -> TTL0"),

    # 7 HSS M pools: 0x08062b98 (HSS_M[81]) -> 0x08062c3a (HSS_TTL[101], HSS_TTL[20:101]==HSS_M[0:81])
    (0x0800e058, 0x08062b98, 0x08062c3a, "IGBT HSS M LUT pool (fn1): HSS_M -> HSS_TTL"),
    (0x08017b34, 0x08062b98, 0x08062c3a, "IGBT HSS M LUT pool (fn2): HSS_M -> HSS_TTL"),
    (0x08018da8, 0x08062b98, 0x08062c3a, "IGBT HSS M LUT pool (fn3): HSS_M -> HSS_TTL"),
    (0x0801edac, 0x08062b98, 0x08062c3a, "IGBT HSS M LUT pool (fn4): HSS_M -> HSS_TTL"),
    (0x080217dc, 0x08062b98, 0x08062c3a, "IGBT HSS M LUT pool (fn5): HSS_M -> HSS_TTL"),
    (0x080221e8, 0x08062b98, 0x08062c3a, "IGBT HSS M LUT pool (fn6): HSS_M -> HSS_TTL"),
    (0x08027d7c, 0x08062b98, 0x08062c3a, "IGBT HSS M LUT pool (fn7): HSS_M -> HSS_TTL"),
]

# ============================================================================
# 3. 8 M-LUT row-offset zeroing: add.w rD, rBASE, rROW, lsl #1 -> add.w rD, rBASE, #0
#    Safe because M0 == M1 AND TTL0 == TTL1 bit-for-bit! Prevents 81-vs-101 stride mismatch.
# ============================================================================
ROW_OFFSET_PATCHES = [
    # (va, rd, rn, expected_old_asm, expected_new_asm)
    (0x0800dcca, 0, 12, "add.w r0, ip, r0, lsl #1", "add.w r0, ip, #0"),
    (0x08017610, 2,  9, "add.w r2, sb, r2, lsl #1", "add.w r2, sb, #0"),
    (0x08018e24, 0,  2, "add.w r0, r2, r0, lsl #1", "add.w r0, r2, #0"),
    (0x08018e64, 0,  2, "add.w r0, r2, r0, lsl #1", "add.w r0, r2, #0"),
    (0x0801e990, 2,  9, "add.w r2, sb, r2, lsl #1", "add.w r2, sb, #0"),
    (0x080214b0, 0,  1, "add.w r0, r1, r0, lsl #1", "add.w r0, r1, #0"),
    (0x08021d3c, 2,  9, "add.w r2, sb, r2, lsl #1", "add.w r2, sb, #0"),
    (0x080277c6, 2,  8, "add.w r2, r8, r2, lsl #1", "add.w r2, r8, #0"),
]

# ============================================================================
# 4. Stepper 0x0802e504 trampolines in verified 100%-0xFF free Flash (0x0809D000)
# ============================================================================
TRAMP_UP_VA    = 0x0809D000  # 1/3-stop UP (hooked from 0x0802e536)
TRAMP_DOWN_VA  = 0x0809D040  # 1/3-stop DOWN (hooked from 0x0802e5a6)
TRAMP_1STOP_VA = 0x0809D080  # 1.0-stop DOWN (hooked from 0x0802e668)

def build_tramp_up(base_va: int) -> bytes:
    """
    Replaces 0x0802e536 (cmp r1, #0x51; bhs #0x802e5b0):
      if r1 < 0x51: goto 0x0802e53a (original tbb_up; 80 -> 77)
      if r1 <= 0x53: r1 = 0x50; goto 0x0802e676 (81..83 -> 1/256)
      if r1 <= 0x57: r1 = 0x53; goto 0x0802e676 (84..87 -> 1/512+0.7)
      if r1 <= 0x5a: r1 = 0x57; goto 0x0802e676 (88..90 -> 1/512+0.3)
      else:          r1 = 0x5a; goto 0x0802e676 (defensive clamp)
    """
    code = bytearray()
    def pc(): return base_va + len(code)

    code += enc_t16_cmp_imm(1, 0x51)                 # +0x00 (2B)
    code += enc_t32_bcc(COND_LO, pc(), 0x0802e53a)   # +0x02 (4B) blo.w 0x0802e53a

    code += enc_t16_cmp_imm(1, 0x53)                 # +0x06 (2B)
    code += enc_t16_bcc(COND_HI, pc(), pc() + 8)     # +0x08 (2B) bhi +0x10
    code += enc_t16_movs_imm(1, 0x50)                # +0x0A (2B)
    code += enc_t32_b(pc(), 0x0802e676)              # +0x0C (4B)

    code += enc_t16_cmp_imm(1, 0x57)                 # +0x10 (2B)
    code += enc_t16_bcc(COND_HI, pc(), pc() + 8)     # +0x12 (2B) bhi +0x1A
    code += enc_t16_movs_imm(1, 0x53)                # +0x14 (2B)
    code += enc_t32_b(pc(), 0x0802e676)              # +0x16 (4B)

    code += enc_t16_cmp_imm(1, 0x5a)                 # +0x1A (2B)
    code += enc_t16_bcc(COND_HI, pc(), pc() + 8)     # +0x1C (2B) bhi +0x24
    code += enc_t16_movs_imm(1, 0x57)                # +0x1E (2B)
    code += enc_t32_b(pc(), 0x0802e676)              # +0x20 (4B)

    code += enc_t16_movs_imm(1, 0x5a)                # +0x24 (2B)
    code += enc_t32_b(pc(), 0x0802e676)              # +0x26 (4B)
    assert len(code) == 0x2A
    return bytes(code)

def build_tramp_down(base_va: int) -> bytes:
    """
    Replaces 0x0802e5a6 (cmp r1, #0x51; bhs #0x802e664):
      if r1 < 0x50: goto 0x0802e5b2 (original tbb_down; 77..79 -> 0x0802e674 -> 80)
      if r1 < 0x53: r1 = 0x53; goto 0x0802e676 (80..82 -> 1/512+0.7)
      if r1 < 0x57: r1 = 0x57; goto 0x0802e676 (83..86 -> 1/512+0.3)
      else:         r1 = 0x5a; goto 0x0802e676 (87..90 -> 1/512)
    """
    code = bytearray()
    def pc(): return base_va + len(code)

    code += enc_t16_cmp_imm(1, 0x50)                 # +0x00 (2B)
    code += enc_t32_bcc(COND_LO, pc(), 0x0802e5b2)   # +0x02 (4B) blo.w 0x0802e5b2

    code += enc_t16_cmp_imm(1, 0x53)                 # +0x06 (2B)
    code += enc_t16_bcc(COND_HS, pc(), pc() + 8)     # +0x08 (2B) bhs +0x10
    code += enc_t16_movs_imm(1, 0x53)                # +0x0A (2B)
    code += enc_t32_b(pc(), 0x0802e676)              # +0x0C (4B)

    code += enc_t16_cmp_imm(1, 0x57)                 # +0x10 (2B)
    code += enc_t16_bcc(COND_HS, pc(), pc() + 8)     # +0x12 (2B) bhs +0x1A
    code += enc_t16_movs_imm(1, 0x57)                # +0x14 (2B)
    code += enc_t32_b(pc(), 0x0802e676)              # +0x16 (4B)

    code += enc_t16_movs_imm(1, 0x5a)                # +0x1A (2B)
    code += enc_t32_b(pc(), 0x0802e676)              # +0x1C (4B)
    assert len(code) == 0x20
    return bytes(code)

def build_tramp_1stop(base_va: int) -> bytes:
    """
    Replaces 0x0802e668 (1.0-stop DOWN: cmp r1, #0x46; it ls; addls.w r0, r1, #0xa; bls.w 0x0802e532):
      if r1 <= 0x50: r0 = r1 + 0x0a; goto 0x0802e532 (uxtb r1, r0; b 0x0802e676)
      else:          r1 = 0x5a; goto 0x0802e676
    Leaves 0x0802e674 (movs r1, #0x50) 100% untouched for tbb_down[77..79]!
    """
    code = bytearray()
    def pc(): return base_va + len(code)

    code += enc_t16_cmp_imm(1, 0x50)                 # +0x00 (2B)
    code += enc_t16_it(COND_LS)                      # +0x02 (2B) it ls
    code += enc_t32_add_imm(0, 1, 0x0a)              # +0x04 (4B) addls.w r0, r1, #0xa
    code += enc_t32_bcc(COND_LS, pc(), 0x0802e532)   # +0x08 (4B) bls.w 0x0802e532
    code += enc_t16_movs_imm(1, 0x5a)                # +0x0C (2B) movs r1, #0x5a
    code += enc_t32_b(pc(), 0x0802e676)              # +0x0E (4B) b.w 0x0802e676
    assert len(code) == 0x12
    return bytes(code)

def main():
    with open(ORIG_BIN, "rb") as f:
        orig = f.read()

    # Guard: original firmware & patched_256 must be pristine
    assert len(orig) == BODY_SIZE + 40, f"Unexpected size: {len(orig)}"
    orig_body_md5 = hashlib.md5(orig[:BODY_SIZE]).hexdigest()
    assert orig_body_md5 == ORIG_MD5, f"Unexpected original MD5: {orig_body_md5}"
    assert orig[BODY_SIZE:BODY_SIZE+16].hex() == ORIG_MD5
    assert orig[BODY_SIZE+16:] == b"iT32_V1.18.bin\x0e\x00\xaa\x55\x66\x99\x77\x88\x22\x33"
    if os.path.exists(PATCHED_256_BIN):
        with open(PATCHED_256_BIN, "rb") as f256:
            d256 = f256.read()
        assert hashlib.md5(d256[:BODY_SIZE]).hexdigest() == ORIG_256_MD5, "patched_256 unexpectedly altered!"

    # Verify LUT equivalence theorems directly from binary before patching!
    def read_u16_arr(va, n):
        off = va - IT32_BASE
        return struct.unpack_from(f"<{n}H", orig, off)
    m0 = read_u16_arr(0x080628c0, 81)
    m1 = read_u16_arr(0x080628c0 + 81 * 2, 81)
    ttl0 = read_u16_arr(0x08062a04, 101)
    ttl1 = read_u16_arr(0x08062a04 + 101 * 2, 101)
    hss_m = read_u16_arr(0x08062b98, 81)
    hss_ttl = read_u16_arr(0x08062c3a, 101)
    assert m0 == m1, "M0 != M1!"
    assert ttl0 == ttl1, "TTL0 != TTL1!"
    assert ttl0[20:101] == m0, "TTL0[20:101] != M0[0:81]!"
    assert hss_ttl[20:101] == hss_m, "HSS_TTL[20:101] != HSS_M[0:81]!"
    assert ttl0[10:21] == (19, 19, 20, 20, 21, 21, 21, 22, 22, 23, 23), f"Unexpected TTL0[10:21]: {ttl0[10:21]}"
    assert all(v == 20523 for v in hss_ttl[0:61]), "Unexpected HSS_TTL[0:61]"

    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    buf = bytearray(orig)
    report = []
    report.append("Godox iT32 V1.18 -> 1/512 (0x5A) Power Unlock Patch Report")
    report.append("=" * 76)
    report.append(f"Original file:     {ORIG_BIN} ({len(orig)} bytes)")
    report.append(f"Original body MD5: {orig_body_md5}")
    report.append(f"Factory LUT check: M0==M1, TTL0==TTL1, TTL0[20:101]==M0[0:81], HSS_TTL[20:101]==HSS_M[0:81] PASSED")
    report.append(f"1/512..1/256 IGBT: TTL0[10..20] = {list(ttl0[10:21])} (factory-calibrated)")
    report.append("")

    touched_ranges = []
    def mark_touched(va, size, tag):
        for s, e, t in touched_ranges:
            assert va + size <= s or va >= e, f"OVERLAP! {tag} 0x{va:08x}+{size} overlaps {t} 0x{s:08x}..0x{e:08x}"
        touched_ranges.append((va, va + size, tag))

    # --- Phase A: Immediate-byte patches ---
    report.append(f"--- [A] Immediate-Byte Patches ({len(IMM_PATCHES)} instructions) ---")
    for va, old_imm, new_imm, desc in IMM_PATCHES:
        off = va - IT32_BASE
        ins_before = list(md.disasm(bytes(buf[off:off+4]), va))[0]
        assert ins_before.address == va
        old_tok = f"#{hex(old_imm)}"
        assert old_tok in ins_before.op_str, f"0x{va:08x}: expected {old_tok} in '{ins_before.mnemonic} {ins_before.op_str}'"
        if ins_before.size == 2:
            assert buf[off] == old_imm
            imm_off = off
        elif ins_before.size == 4:
            assert buf[off + 2] == old_imm
            imm_off = off + 2
        else:
            raise AssertionError(f"Unexpected size {ins_before.size} at 0x{va:08x}")
        mark_touched(va, ins_before.size, desc)
        old_hex = bytes(buf[off:off+ins_before.size]).hex()
        buf[imm_off] = new_imm
        new_hex = bytes(buf[off:off+ins_before.size]).hex()
        ins_after = list(md.disasm(bytes(buf[off:off+ins_before.size]), va))[0]
        exp_op = ins_before.op_str.replace(old_tok, f"#{hex(new_imm)}")
        assert ins_after.size == ins_before.size and ins_after.mnemonic == ins_before.mnemonic and ins_after.op_str == exp_op, (
            f"0x{va:08x}: got '{ins_after.mnemonic} {ins_after.op_str}', expected '{ins_before.mnemonic} {exp_op}'"
        )
        report.append(f"0x{va:08x}: [{old_hex}->{new_hex}] {ins_before.mnemonic} {ins_before.op_str} => {ins_after.mnemonic} {ins_after.op_str} | {desc}")

    # --- Phase B: Literal pool redirects ---
    report.append("")
    report.append(f"--- [B] IGBT LUT Literal Pool Redirections ({len(POOL_PATCHES)} pools) ---")
    for va, old_val, new_val, desc in POOL_PATCHES:
        off = va - IT32_BASE
        cur = struct.unpack_from("<I", buf, off)[0]
        assert cur == old_val, f"Pool 0x{va:08x}: got 0x{cur:08x}, expected 0x{old_val:08x}"
        mark_touched(va, 4, desc)
        struct.pack_into("<I", buf, off, new_val)
        report.append(f"0x{va:08x}: 0x{old_val:08x} => 0x{new_val:08x} | {desc}")

    # --- Phase C: 8 M-LUT row-offset zeroing ---
    report.append("")
    report.append(f"--- [C] IGBT M-LUT Row-Offset Zeroing ({len(ROW_OFFSET_PATCHES)} instructions) ---")
    for va, rd, rn, exp_old, exp_new in ROW_OFFSET_PATCHES:
        off = va - IT32_BASE
        ins_before = list(md.disasm(bytes(buf[off:off+4]), va))[0]
        got_old = f"{ins_before.mnemonic} {ins_before.op_str}"
        assert ins_before.size == 4 and got_old == exp_old, f"0x{va:08x}: got '{got_old}', expected '{exp_old}'"
        mark_touched(va, 4, f"row-offset zero 0x{va:08x}")
        old_hex = bytes(buf[off:off+4]).hex()
        new_bytes = enc_t32_add_imm(rd, rn, 0)
        buf[off:off+4] = new_bytes
        ins_after = list(md.disasm(new_bytes, va))[0]
        got_new = f"{ins_after.mnemonic} {ins_after.op_str}"
        assert ins_after.size == 4 and got_new == exp_new, f"0x{va:08x}: got '{got_new}', expected '{exp_new}'"
        report.append(f"0x{va:08x}: [{old_hex}->{new_bytes.hex()}] {got_old} => {got_new}")

    # --- Phase D: Central Power Stepper (0x0802e504) hooks & free-Flash trampolines ---
    report.append("")
    report.append("--- [D] Central Power Stepper (0x0802e504) Hooks & Trampolines ---")

    def patch_bytes_verified(va, expected_old_asm_list, new_bytes, expected_new_asm_list, desc):
        off = va - IT32_BASE
        n = len(new_bytes)
        old_ins = list(md.disasm(bytes(buf[off:off+n]), va))
        got_old = [f"{i.mnemonic} {i.op_str}".strip() for i in old_ins]
        assert got_old == expected_old_asm_list, f"0x{va:08x} old: got {got_old}, expected {expected_old_asm_list}"
        mark_touched(va, n, desc)
        old_hex = bytes(buf[off:off+n]).hex()
        buf[off:off+n] = new_bytes
        new_ins = list(md.disasm(new_bytes, va))
        got_new = [f"{i.mnemonic} {i.op_str}".strip() for i in new_ins]
        assert sum(i.size for i in new_ins) == n and got_new == expected_new_asm_list, (
            f"0x{va:08x} new: got {got_new}, expected {expected_new_asm_list}"
        )
        report.append(f"0x{va:08x}: [{old_hex}->{new_bytes.hex()}] {'; '.join(got_old)} => {'; '.join(got_new)} | {desc}")

    # Hook 1: 0x0802e536 (1/3-stop UP) -> b.w TRAMP_UP_VA
    patch_bytes_verified(
        0x0802e536,
        ["cmp r1, #0x51", "bhs #0x802e5b0"],
        enc_t32_b(0x0802e536, TRAMP_UP_VA),
        [f"b.w #{hex(TRAMP_UP_VA)}"],
        "Stepper 1/3-stop UP hook -> trampoline"
    )

    # Hook 2: 0x0802e5a6 (1/3-stop DOWN) -> b.w TRAMP_DOWN_VA
    patch_bytes_verified(
        0x0802e5a6,
        ["cmp r1, #0x51", "bhs #0x802e664"],
        enc_t32_b(0x0802e5a6, TRAMP_DOWN_VA),
        [f"b.w #{hex(TRAMP_DOWN_VA)}"],
        "Stepper 1/3-stop DOWN hook -> trampoline"
    )

    # Hook 3: 0x0802e5b0 (OFF -> UP exit) -> b #0x802e66c (movs r1, #0x5a; b #0x802e676)
    patch_bytes_verified(
        0x0802e5b0,
        ["b #0x802e674"],
        enc_t16_b(0x0802e5b0, 0x0802e66c),
        ["b #0x802e66c"],
        "Stepper OFF->UP exit -> 1/512 (0x5a) stub (leaving 0x0802e674 untouched for tbb_down)"
    )

    # Hook 4: 0x0802e668..0x0802e673 (12 bytes):
    #   0x0802e668: b.w TRAMP_1STOP_VA (4B)
    #   0x0802e66c: movs r1, #0x5a (2B); b #0x802e676 (2B)   [target of OFF->UP exit 0x0802e5b0]
    #   0x0802e670: nop (2B); nop (2B)                        [dead padding before 0x0802e674]
    hook4_bytes = (
        enc_t32_b(0x0802e668, TRAMP_1STOP_VA)
        + enc_t16_movs_imm(1, 0x5a)
        + enc_t16_b(0x0802e66e, 0x0802e676)
        + enc_t16_nop()
        + enc_t16_nop()
    )
    patch_bytes_verified(
        0x0802e668,
        ["cmp r1, #0x46", "it ls", "addls.w r0, r1, #0xa", "bls.w #0x802e532"],
        hook4_bytes,
        [f"b.w #{hex(TRAMP_1STOP_VA)}", "movs r1, #0x5a", "b #0x802e676", "nop", "nop"],
        "Stepper 1.0-stop DOWN hook + OFF->UP 0x5a stub"
    )

    # Assert 0x0802e674 (movs r1, #0x50) is 100% UNTOUCHED!
    ins_674 = list(md.disasm(bytes(buf[0x0802e674-IT32_BASE:0x0802e676-IT32_BASE]), 0x0802e674))[0]
    assert f"{ins_674.mnemonic} {ins_674.op_str}" == "movs r1, #0x50", "0x0802e674 altered!"

    # Write the 3 trampolines into verified 100%-0xFF free Flash at 0x0809D000..0x0809D0A0
    trampolines = [
        (TRAMP_UP_VA,    build_tramp_up(TRAMP_UP_VA),       "Trampoline 1: 1/3-stop UP (0x51..0x5a)"),
        (TRAMP_DOWN_VA,  build_tramp_down(TRAMP_DOWN_VA),   "Trampoline 2: 1/3-stop DOWN (0x50..0x5a)"),
        (TRAMP_1STOP_VA, build_tramp_1stop(TRAMP_1STOP_VA), "Trampoline 3: 1.0-stop DOWN (<=0x50 -> +10, else 0x5a)"),
    ]
    for tva, tbytes, tdesc in trampolines:
        toff = tva - IT32_BASE
        assert all(b == 0xFF for b in orig[toff:toff+len(tbytes)]), f"Free Flash at 0x{tva:08x} not 0xFF!"
        mark_touched(tva, len(tbytes), tdesc)
        buf[toff:toff+len(tbytes)] = tbytes
        tins = list(md.disasm(tbytes, tva))
        assert sum(i.size for i in tins) == len(tbytes), f"Disasm length mismatch in {tdesc}"
        report.append(f"\n  {tdesc} @ 0x{tva:08x} ({len(tbytes)} bytes):")
        for i in tins:
            report.append(f"    0x{i.address:08x}: {i.bytes.hex():8s} {i.mnemonic:10s} {i.op_str}")

    # --- Phase E: Recompute MD5 trailer ---
    new_md5_bytes = hashlib.md5(bytes(buf[:BODY_SIZE])).digest()
    buf[BODY_SIZE:BODY_SIZE+16] = new_md5_bytes

    # --- Phase F: Untouched-region & integrity assertions ---
    assert buf[:0x280] == orig[:0x280], "ERROR: Vector table modified!"
    assert buf[0x0A0000:BODY_SIZE] == orig[0x0A0000:BODY_SIZE], "ERROR: X5 sub-firmware area modified!"
    lut_start = 0x080628c0 - IT32_BASE
    lut_end = 0x08062da6 - IT32_BASE
    assert buf[lut_start:lut_end] == orig[lut_start:lut_end], "ERROR: IGBT LUT tables modified!"
    assert buf[BODY_SIZE+16:] == orig[BODY_SIZE+16:], "ERROR: Trailer metadata/magic modified!"
    assert len(buf) == len(orig), "ERROR: Output file size changed!"
    assert hashlib.md5(bytes(buf[:BODY_SIZE])).digest() == bytes(buf[BODY_SIZE:BODY_SIZE+16]), "MD5 check failed!"

    body_diffs = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    report.append("")
    report.append("=" * 76)
    report.append("Build & Static Verification PASSED:")
    report.append(f"  - Immediate-byte patches:       {len(IMM_PATCHES)}")
    report.append(f"  - LUT literal pool redirects:   {len(POOL_PATCHES)}")
    report.append(f"  - M-LUT row-offset zeroing:     {len(ROW_OFFSET_PATCHES)}")
    report.append(f"  - Stepper hooks + trampolines:  4 hooks + 3 trampolines ({sum(len(tb) for _, tb, _ in trampolines)} bytes in free Flash 0x0809D000)")
    report.append(f"  - Total body byte differences:  {body_diffs} bytes")
    report.append(f"  - Vector table (0x000000..0x000280):   UNTOUCHED")
    report.append(f"  - IGBT LUT tables (0x080628c0..0x08062da6): UNTOUCHED")
    report.append(f"  - All 8 X5 sub-firmwares (0x0A0000..0x0E1000): UNTOUCHED")
    report.append(f"  - Output size: {len(buf)} bytes (identical to original)")
    report.append(f"  - New body MD5: {new_md5_bytes.hex()} (written & verified at 0x0E1000..0x0E100F)")
    report.append(f"  - Trailer filename & magic: iT32_V1.18.bin + 0e00 + aa55669977882233 (UNCHANGED)")

    with open(REPORT_TXT, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")

    print(f"SUCCESS! Wrote {OUT_BIN} and {REPORT_TXT}")
    print(f"Total body byte diffs: {body_diffs} bytes")
    print(f"New body MD5:          {new_md5_bytes.hex()}")
    print(f"Full file MD5:         {hashlib.md5(bytes(buf)).hexdigest()}")

if __name__ == "__main__":
    main()
