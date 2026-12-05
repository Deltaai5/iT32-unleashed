import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB

ORIG_BIN = "iT32_V1.18.bin"
OUT_DIR = "patched_256"
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_TXT = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

IT32_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
ORIG_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"

# Each entry: (va, old_imm, new_imm, desc)
# The script automatically disassembles the instruction at `va`, asserts it is a
# 16-bit or 32-bit Thumb immediate instruction carrying `old_imm`, patches ONLY
# the immediate byte to `new_imm`, and re-disassembles to assert the EXACT
# expected instruction transformation!
PATCHES = [
    # 1. Central power step clamp (0x0802e504)
    (0x0802e694, 0x46, 0x50, "Power step helper: normal M lower-power clamp cmp #0x46 -> #0x50"),
    (0x0802e69c, 0x46, 0x50, "Power step helper: normal M lower-power clamp movs #0x46 -> #0x50"),
    (0x0802e6b6, 0x46, 0x50, "Power step helper: wireless TX HSS lower-power clamp cmp #0x46 -> #0x50"),

    # 2. M-mode UI display clamp (0x08020010)
    (0x08020028, 0x46, 0x50, "UI display: M power clamp cmp #0x46 -> #0x50"),
    (0x08020030, 0x46, 0x50, "UI display: M power clamp movne #0x46 -> #0x50"),

    # 3. Mode / HSS switch group array clamp (0x0801fd60)
    (0x0801fd86, 0x46, 0x50, "Group clamp: clamp register lr #0x46 -> #0x50"),
    (0x0801fde8, 0x46, 0x50, "Group clamp: normal M group power cmp #0x46 -> #0x50"),
    (0x0801fe5e, 0x46, 0x50, "Group clamp: wireless TX HSS group power cmp #0x46 -> #0x50"),

    # 4. EEPROM restore, direct set, and TCM clamp (0x20000b05)
    (0x08023b4e, 0x46, 0x50, "EEPROM restore: group M power cmp #0x46 -> #0x50"),
    (0x08023b52, 0x46, 0x50, "EEPROM restore: group M power movhi #0x46 -> #0x50"),
    (0x08026dc4, 0x46, 0x50, "Direct M power setter: cmp #0x46 -> #0x50"),
    (0x08026dcc, 0x46, 0x50, "Direct M power setter: movne #0x46 -> #0x50"),
    (0x0802fac2, 0x46, 0x50, "TCM (TTL->M): clamp cmp #0x46 -> #0x50"),
    (0x0802fac6, 0x46, 0x50, "TCM (TTL->M): clamp movhs #0x46 -> #0x50"),

    # 5. Optical S1/S2 standalone power (0x20000af6 -> safely backed by 0x08062d04[0..80])
    (0x08014a80, 0x46, 0x50, "S1/S2 dial dec 1: cmp #0x46 -> #0x50"),
    (0x08014a84, 0x46, 0x50, "S1/S2 dial dec 1: movs #0x46 -> #0x50"),
    (0x08014a9a, 0x46, 0x50, "S1/S2 dial dec 2: cmp #0x46 -> #0x50"),
    (0x08014a9e, 0x46, 0x50, "S1/S2 dial dec 2: movhs #0x46 -> #0x50"),
    (0x0801d9d2, 0x46, 0x50, "S1/S2 dial inc 1: cmp #0x46 -> #0x50"),
    (0x0801d9d6, 0x46, 0x50, "S1/S2 dial inc 1: movhi #0x46 -> #0x50"),
    (0x0801da04, 0x46, 0x50, "S1/S2 dial inc 2: cmp #0x46 -> #0x50"),
    (0x0801da08, 0x46, 0x50, "S1/S2 dial inc 2: movhi #0x46 -> #0x50"),
    (0x08023f02, 0x46, 0x50, "S1/S2 EEPROM restore: cmp #0x46 -> #0x50"),
    (0x08023f06, 0x46, 0x50, "S1/S2 EEPROM restore: movhi #0x46 -> #0x50"),

    # 6. LVGL slider refresh (0x08059290)
    (0x080592c6, 0x46, 0x50, "Slider refresh init: r8 (0.1-stop max) #0x46 -> #0x50"),
    (0x080592ca, 0x15, 0x18, "Slider refresh init: sb (1/3-stop max) #0x15 -> #0x18"),
    # Block 1
    (0x080593fa, 0x47, 0x51, "Slider refresh blk1: visual bar max #0x47 -> #0x51"),
    (0x08059408, 0x46, 0x50, "Slider refresh blk1: visual bar invert #0x46 -> #0x50"),
    (0x08059426, 0x15, 0x18, "Slider refresh blk1: 1/3-stop slider range #0x15 -> #0x18"),
    (0x0805942e, 0x15, 0x18, "Slider refresh blk1: 1/3-stop slider clamp #0x15 -> #0x18"),
    (0x0805943c, 0x46, 0x50, "Slider refresh blk1: 0.1-stop slider range #0x46 -> #0x50"),
    (0x08059444, 0x46, 0x50, "Slider refresh blk1: 0.1-stop slider clamp #0x46 -> #0x50"),
    # Block 2
    (0x08059574, 0x47, 0x51, "Slider refresh blk2: visual bar max #0x47 -> #0x51"),
    (0x08059582, 0x46, 0x50, "Slider refresh blk2: visual bar invert #0x46 -> #0x50"),
    (0x080595a0, 0x15, 0x18, "Slider refresh blk2: 1/3-stop slider range #0x15 -> #0x18"),
    (0x080595a8, 0x15, 0x18, "Slider refresh blk2: 1/3-stop slider clamp #0x15 -> #0x18"),
    (0x080595ae, 0x46, 0x50, "Slider refresh blk2: 0.1-stop slider range #0x46 -> #0x50"),
    (0x080595b6, 0x46, 0x50, "Slider refresh blk2: 0.1-stop slider clamp #0x46 -> #0x50"),
    # Block 3 (4-group cards)
    (0x08059754, 0x47, 0x51, "Slider refresh blk3: visual bar max #0x47 -> #0x51"),
    (0x08059766, 0x46, 0x50, "Slider refresh blk3: visual bar invert #0x46 -> #0x50"),
    (0x08059784, 0x15, 0x18, "Slider refresh blk3: 1/3-stop slider range #0x15 -> #0x18"),
    (0x0805978c, 0x15, 0x18, "Slider refresh blk3: 1/3-stop slider clamp cmp #0x15 -> #0x18"),
    (0x08059790, 0x15, 0x18, "Slider refresh blk3: 1/3-stop slider clamp movhi #0x15 -> #0x18"),
    (0x08059802, 0x46, 0x50, "Slider refresh blk3: 0.1-stop slider range #0x46 -> #0x50"),
    (0x0805980a, 0x46, 0x50, "Slider refresh blk3: 0.1-stop slider clamp cmp #0x46 -> #0x50"),
    (0x0805980e, 0x46, 0x50, "Slider refresh blk3: 0.1-stop slider clamp movhi #0x46 -> #0x50"),

    # 7. LVGL Slider callback #1 (0x08025882)
    (0x0802589c, 0x46, 0x50, "Slider cb1: pos_01 = 0x50 - power"),
    (0x080258ae, 0x15, 0x18, "Slider cb1: 1/3-stop edge check r0 #0x15 -> #0x18"),
    (0x080258b2, 0x15, 0x18, "Slider cb1: 1/3-stop edge check fp #0x15 -> #0x18"),
    (0x080258f2, 0x15, 0x18, "Slider cb1: 1/3-stop max check r0 #0x15 -> #0x18"),
    (0x080258fa, 0x15, 0x18, "Slider cb1: 1/3-stop max check sl #0x15 -> #0x18"),
    (0x08025998, 0x46, 0x50, "Slider cb1: 0.1-stop max check r0 #0x46 -> #0x50"),
    (0x080259a0, 0x46, 0x50, "Slider cb1: 0.1-stop max check ip #0x46 -> #0x50"),
    (0x080259c6, 0x46, 0x50, "Slider cb1: 0.1-stop clamp cmp #0x46 -> #0x50"),
    (0x080259d6, 0x46, 0x50, "Slider cb1: 0.1-stop clamp movhi #0x46 -> #0x50"),
    (0x080259d8, 0x46, 0x50, "Slider cb1: 0.1-stop invert power = 0x50 - pos"),
    (0x08025a76, 0x15, 0x18, "Slider cb1: 1/3-stop clamp cmp #0x15 -> #0x18"),
    (0x08025a7a, 0x15, 0x18, "Slider cb1: 1/3-stop clamp movhi #0x15 -> #0x18"),
    (0x08025a7c, 0x15, 0x18, "Slider cb1: 1/3-stop invert #0x15 -> #0x18"),
    (0x08025ab0, 0x46, 0x50, "Slider cb1: visual bar invert #0x46 -> #0x50 (+1 at 0x08025ca6)"),

    # 8. LVGL Slider callback #2 (0x080264e6)
    (0x080264f8, 0x46, 0x50, "Slider cb2: pos_01 = 0x50 - power"),
    (0x08026508, 0x15, 0x18, "Slider cb2: 1/3-stop edge check r2 #0x15 -> #0x18"),
    (0x0802650c, 0x15, 0x18, "Slider cb2: 1/3-stop edge check r7 #0x15 -> #0x18"),
    (0x0802654c, 0x15, 0x18, "Slider cb2: 1/3-stop max check r2 #0x15 -> #0x18"),
    (0x08026550, 0x15, 0x18, "Slider cb2: 1/3-stop max check r7 #0x15 -> #0x18"),
    (0x08026562, 0x15, 0x18, "Slider cb2: 1/3-stop clamp cmp #0x15 -> #0x18"),
    (0x08026566, 0x15, 0x18, "Slider cb2: 1/3-stop clamp movhi #0x15 -> #0x18"),
    (0x08026568, 0x15, 0x18, "Slider cb2: 1/3-stop invert #0x15 -> #0x18"),
    (0x0802659c, 0x47, 0x51, "Slider cb2: visual bar invert #0x47 -> #0x51"),
    (0x080265b0, 0x46, 0x50, "Slider cb2: 0.1-stop max check r2 #0x46 -> #0x50"),
    (0x080265b4, 0x46, 0x50, "Slider cb2: 0.1-stop max check ip #0x46 -> #0x50"),
    (0x080265ca, 0x46, 0x50, "Slider cb2: 0.1-stop clamp cmp #0x46 -> #0x50"),
    (0x080265ce, 0x46, 0x50, "Slider cb2: 0.1-stop clamp movhi #0x46 -> #0x50"),
    (0x080265d0, 0x46, 0x50, "Slider cb2: 0.1-stop invert power = 0x50 - pos"),

    # 9. LVGL Slider callback #3 (0x0802ab92)
    (0x0802aba4, 0x46, 0x50, "Slider cb3: pos_01 = 0x50 - power"),
    (0x0802abb4, 0x15, 0x18, "Slider cb3: 1/3-stop edge check r2 #0x15 -> #0x18"),
    (0x0802abb8, 0x15, 0x18, "Slider cb3: 1/3-stop edge check r7 #0x15 -> #0x18"),
    (0x0802abf8, 0x15, 0x18, "Slider cb3: 1/3-stop max check r2 #0x15 -> #0x18"),
    (0x0802abfc, 0x15, 0x18, "Slider cb3: 1/3-stop max check r7 #0x15 -> #0x18"),
    (0x0802ac0e, 0x15, 0x18, "Slider cb3: 1/3-stop clamp cmp #0x15 -> #0x18"),
    (0x0802ac12, 0x15, 0x18, "Slider cb3: 1/3-stop clamp movhi #0x15 -> #0x18"),
    (0x0802ac14, 0x15, 0x18, "Slider cb3: 1/3-stop invert #0x15 -> #0x18"),
    (0x0802ac48, 0x47, 0x51, "Slider cb3: visual bar invert #0x47 -> #0x51"),
    (0x0802ac5c, 0x46, 0x50, "Slider cb3: 0.1-stop max check r2 #0x46 -> #0x50"),
    (0x0802ac60, 0x46, 0x50, "Slider cb3: 0.1-stop max check ip #0x46 -> #0x50"),
    (0x0802ac76, 0x46, 0x50, "Slider cb3: 0.1-stop clamp cmp #0x46 -> #0x50"),
    (0x0802ac7a, 0x46, 0x50, "Slider cb3: 0.1-stop clamp movhi #0x46 -> #0x50"),
    (0x0802ac7c, 0x46, 0x50, "Slider cb3: 0.1-stop invert power = 0x50 - pos"),
]

def main():
    with open(ORIG_BIN, "rb") as f:
        orig = f.read()

    assert len(orig) == BODY_SIZE + 40, f"Unexpected size: {len(orig)}"
    orig_body_md5 = hashlib.md5(orig[:BODY_SIZE]).hexdigest()
    assert orig_body_md5 == ORIG_MD5, f"Unexpected original MD5: {orig_body_md5}"
    assert orig[BODY_SIZE:BODY_SIZE+16].hex() == ORIG_MD5, "Trailer MD5 mismatch in original file"
    assert orig[BODY_SIZE+16:] == b"iT32_V1.18.bin\x0e\x00\xaa\x55\x66\x99\x77\x88\x22\x33", "Unexpected trailer"

    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    buf = bytearray(orig)
    report_lines = []
    report_lines.append("Godox iT32 V1.18 -> 1/256 (0x50) Power Unlock Patch Report")
    report_lines.append("=" * 72)
    report_lines.append(f"Original file: {ORIG_BIN} ({len(orig)} bytes)")
    report_lines.append(f"Original body MD5: {orig_body_md5}")
    report_lines.append(f"Total instruction patches: {len(PATCHES)}")
    report_lines.append("")

    seen_vas = set()
    for va, old_imm, new_imm, desc in PATCHES:
        assert va not in seen_vas, f"Duplicate VA: {hex(va)}"
        seen_vas.add(va)
        off = va - IT32_BASE
        ins_before = list(md.disasm(bytes(buf[off:off+4]), va))[0]
        assert ins_before.address == va
        old_token = f"#{hex(old_imm)}"
        assert old_token in ins_before.op_str, (
            f"At 0x{va:08x}: expected {old_token} in '{ins_before.mnemonic} {ins_before.op_str}'"
        )

        # Determine exact immediate byte offset inside the 2-byte or 4-byte Thumb instruction
        if ins_before.size == 2:
            # Thumb-16 CMP/MOVS Rd, #imm8: low byte of halfword is imm8
            assert buf[off] == old_imm, f"At 0x{va:08x} (T16): byte 0 is 0x{buf[off]:02x}, expected 0x{old_imm:02x}"
            imm_off = off
        elif ins_before.size == 4:
            # Thumb-32 CMP.W / MOV.W / RSB.W with imm8 (i=0, imm3=0): low byte of second halfword (off+2) is imm8
            assert buf[off + 2] == old_imm, f"At 0x{va:08x} (T32): byte 2 is 0x{buf[off+2]:02x}, expected 0x{old_imm:02x}"
            imm_off = off + 2
        else:
            raise AssertionError(f"Unexpected instruction size {ins_before.size} at 0x{va:08x}")

        orig_hex = bytes(buf[off:off+ins_before.size]).hex()
        buf[imm_off] = new_imm
        new_hex = bytes(buf[off:off+ins_before.size]).hex()

        ins_after = list(md.disasm(bytes(buf[off:off+ins_before.size]), va))[0]
        expected_op = ins_before.op_str.replace(old_token, f"#{hex(new_imm)}")
        assert ins_after.size == ins_before.size, f"Size changed at 0x{va:08x}"
        assert ins_after.mnemonic == ins_before.mnemonic, f"Mnemonic changed at 0x{va:08x}"
        assert ins_after.op_str == expected_op, (
            f"At 0x{va:08x}: got '{ins_after.mnemonic} {ins_after.op_str}', expected '{ins_before.mnemonic} {expected_op}'"
        )

        report_lines.append(
            f"0x{va:08x} (f:0x{off:06x}): [{orig_hex} -> {new_hex}] "
            f"{ins_before.mnemonic} {ins_before.op_str}  ==>  {ins_after.mnemonic} {ins_after.op_str}  | {desc}"
        )

    # Recompute body MD5 and update 16-byte trailer MD5
    new_md5_bytes = hashlib.md5(bytes(buf[:BODY_SIZE])).digest()
    buf[BODY_SIZE:BODY_SIZE+16] = new_md5_bytes

    # Safety assertions on untouched regions!
    assert buf[:0x280] == orig[:0x280], "ERROR: Vector table modified!"
    assert buf[0x0A0000:BODY_SIZE] == orig[0x0A0000:BODY_SIZE], "ERROR: X5 sub-firmware area modified!"
    lut_start = 0x080628c0 - IT32_BASE
    lut_end = 0x08062da6 - IT32_BASE
    assert buf[lut_start:lut_end] == orig[lut_start:lut_end], "ERROR: IGBT LUT area modified!"
    assert buf[BODY_SIZE+16:] == orig[BODY_SIZE+16:], "ERROR: Trailer metadata/magic modified!"
    assert len(buf) == len(orig), "ERROR: File size changed!"

    # Count exact byte differences in body and trailer
    body_diffs = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    assert body_diffs == len(PATCHES), f"Expected {len(PATCHES)} byte diffs in body, got {body_diffs}"
    assert hashlib.md5(bytes(buf[:BODY_SIZE])).digest() == bytes(buf[BODY_SIZE:BODY_SIZE+16]), "MD5 self-check failed!"

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    report_lines.append("")
    report_lines.append("=" * 72)
    report_lines.append(f"Verification PASSED:")
    report_lines.append(f"  - Body byte differences: {body_diffs} (100% matched {len(PATCHES)} verified immediate bytes)")
    report_lines.append(f"  - Vector table (0x000000..0x000280): UNTOUCHED")
    report_lines.append(f"  - IGBT LUT tables (0x080628c0..0x08062da6): UNTOUCHED (all 81 entries 0..80 cover 1/256..1/1)")
    report_lines.append(f"  - All 8 X5 sub-firmwares (0x0A0000..0x0E1000): UNTOUCHED")
    report_lines.append(f"  - Output size: {len(buf)} bytes (identical to original)")
    report_lines.append(f"  - New body MD5: {new_md5_bytes.hex()} (written & verified at 0x0E1000..0x0E100F)")
    report_lines.append(f"  - Trailer filename & magic: iT32_V1.18.bin + 0e00 + aa55669977882233 (UNCHANGED)")

    with open(REPORT_TXT, "w", encoding="utf-8") as f:
        f.write("\n".join(report_lines) + "\n")

    print(f"SUCCESS! Wrote {OUT_BIN} and {REPORT_TXT}")
    print(f"Body diffs: {body_diffs} bytes, New MD5: {new_md5_bytes.hex()}")

if __name__ == "__main__":
    main()
