#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — beta/v2.X_sony
Combines:
  1) Read-only `releases/v2.X/iT32_V1.18.bin` (iT32 main MCU + X5N/X5O/X5F/X5C/X5L/X5C2)
  2) `Liz-Nozomi/better-godox-sony` X5-S P6 (`tools/X5-S_iT32_V1.18_P6.bsdiff`) applied
     strictly to the X5S 40 KB partition (`0x0C1000..0x0CAFFF`, base VA `0x08002000`)
  3) Our 24-byte Cortex-M0+ `<= 0x50` (`1/512..1/256`) Sony anti-reboot power clamp
     injected into verified-dead X5S space (`0x08005CA2..0x08005CB9`), protecting both:
       - Docked traditional MI status frame path: `0x08009A3A` -> `STUB_CLAMP_R1`
       - ExtFl/BF extended protocol path:         `0x0800A256` -> `STUB_CLAMP_R0`

Strictly read-only on `iT32_V1.18.bin`, `releases/`, `roadmaps/`, and other `beta/` dirs.
Outputs ONLY to `beta/v2.X_sony/iT32_V1.18.bin` and `beta/v2.X_sony/PATCH_REPORT.txt`.
"""

import bz2
import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENV_SITE = os.path.join(ROOT, ".venv", "Lib", "site-packages")
if os.path.isdir(VENV_SITE) and VENV_SITE not in sys.path:
    sys.path.insert(0, VENV_SITE)

from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs

TOTAL_SIZE = 921640
BODY_SIZE = 0x0E1000
X5S_START = 0x0C1000
X5S_END = 0x0CB000
X5S_BASE = 0x08002000

STOCK_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
V2X_BIN = os.path.join(ROOT, "releases", "v2.X", "iT32_V1.18.bin")
P6_BSDIFF = os.path.join(ROOT, "tools", "X5-S_iT32_V1.18_P6.bsdiff")
OUT_DIR = os.path.join(ROOT, "beta", "v2.X_sony")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
OUT_REPORT = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

STOCK_SHA256 = "34667d1b2b9dabad7b368cd8c711ad56520b327eddf34e76273cef9985705dc2"
STOCK_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V2X_BODY_MD5 = "03b4ff7cb676dc97ef3adbe8fa318244"
P6_SHA256 = "a61cd52d9f9f72bb91283e826bff2eeea321b92bc533dc7867982e425c8a0f3b"
P6_BSDIFF_SIZE = 8112

VA_STUB_CLAMP_R1 = 0x08005CA2
VA_STUB_CLAMP_R0 = 0x08005CAE
VA_HOOK_DOCKED_MI = 0x08009A3A
VA_HOOK_EXTFL_BF = 0x0800A256

# ldrb r1, [r4, r1]; cmp r1, #0x50; bls #0x8005caa; movs r1, #0x50; movs r0, #0xcd; bx lr
STUB_CLAMP_R1 = bytes.fromhex("615c502900d95021cd207047")
# ldrb r0, [r0, #5]; cmp r0, #0x50; bls #0x8005cb6; movs r0, #0x50; movs r1, #0xcd; bx lr
STUB_CLAMP_R0 = bytes.fromhex("4079502800d95020cd217047")


def va_to_off(va: int) -> int:
    return X5S_START + (va - X5S_BASE)


def enc_bl_thumb(from_va: int, to_va: int) -> bytes:
    """Encode 32-bit Thumb-1/2 BL (ARMv6-M compatible)."""
    off = to_va - (from_va + 4)
    assert off % 2 == 0 and -(1 << 24) <= off < (1 << 24), f"BL out of range: {off:#x}"
    s = (off >> 24) & 1
    i1 = (off >> 23) & 1
    i2 = (off >> 22) & 1
    j1 = (~(i1 ^ s)) & 1
    j2 = (~(i2 ^ s)) & 1
    imm10 = (off >> 12) & 0x3FF
    imm11 = (off >> 1) & 0x7FF
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0xD000 | (j1 << 13) | (j2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def bz2_unpack_exact(data: bytes, size: int) -> bytes:
    dec = bz2.BZ2Decompressor()
    block = dec.decompress(data, max_length=size + 1)
    if not dec.eof or dec.unused_data or len(block) != size:
        raise ValueError("Invalid bz2 block in bsdiff patch")
    return block


def apply_bsdiff_single_delta(stock: bytes, patch: bytes) -> bytes:
    if len(patch) < 32 or patch[:8] != b"BSDIFF40":
        raise ValueError("Invalid BSDIFF40 header")
    ctrl_len, diff_len, out_size = struct.unpack_from("<QQQ", patch, 8)
    mid = 32 + ctrl_len
    end = mid + diff_len
    if out_size != TOTAL_SIZE or not (32 < mid < end < len(patch)):
        raise ValueError("Unexpected BSDIFF40 dimensions")
    ctrl = bz2_unpack_exact(patch[32:mid], 24)
    if ctrl != struct.pack("<QQQ", TOTAL_SIZE, 0, 0):
        raise ValueError("Unexpected BSDIFF40 control tuple")
    delta = bz2_unpack_exact(patch[mid:end], TOTAL_SIZE)
    bz2_unpack_exact(patch[end:], 0)
    return bytes((a + b) & 0xFF for a, b in zip(stock, delta))


def x5s_checksum(img: bytes) -> int:
    return sum(img[X5S_START:X5S_END]) & 0xFFFFFFFF


def body_md5(img: bytes) -> str:
    return hashlib.md5(img[:BODY_SIZE]).hexdigest()


def main() -> None:
    with open(STOCK_BIN, "rb") as f:
        stock = f.read()
    with open(V2X_BIN, "rb") as f:
        v2x = f.read()
    with open(P6_BSDIFF, "rb") as f:
        bsdiff_data = f.read()

    assert len(stock) == TOTAL_SIZE
    assert hashlib.sha256(stock).hexdigest() == STOCK_SHA256, "Stock SHA-256 mismatch"
    assert body_md5(stock) == STOCK_BODY_MD5, "Stock Body MD5 mismatch"
    assert len(v2x) == TOTAL_SIZE
    assert body_md5(v2x) == V2X_BODY_MD5, "v2.X Body MD5 mismatch"
    assert len(bsdiff_data) == P6_BSDIFF_SIZE, f"Unexpected bsdiff size: {len(bsdiff_data)}"

    p6 = apply_bsdiff_single_delta(stock, bsdiff_data)
    p6_sha = hashlib.sha256(p6).hexdigest()
    assert p6_sha == P6_SHA256, f"Reconstructed P6 SHA-256 mismatch: {p6_sha}"

    # Verify non-X5S regions in P6 match stock identically
    assert p6[:X5S_START] == stock[:X5S_START], "P6 unexpectedly modified pre-X5S bytes"
    assert p6[X5S_END:BODY_SIZE] == stock[X5S_END:BODY_SIZE], "P6 unexpectedly modified post-X5S bytes"

    # Merge: v2.X everywhere except X5S, which comes from P6
    out = bytearray(v2x)
    out[X5S_START:X5S_END] = p6[X5S_START:X5S_END]

    # Verify pre-patch bytes inside X5S P6
    assert out[va_to_off(VA_HOOK_DOCKED_MI) : va_to_off(VA_HOOK_DOCKED_MI) + 4] == bytes.fromhex("615ccd20")
    assert out[va_to_off(VA_HOOK_EXTFL_BF) : va_to_off(VA_HOOK_EXTFL_BF) + 4] == bytes.fromhex("4079cd21")
    assert out[va_to_off(VA_STUB_CLAMP_R1) : va_to_off(VA_STUB_CLAMP_R1) + 2] == bytes.fromhex("10b5")

    # Apply 24-byte clamp stubs + two 4-byte BL hooks (32 bytes total vs P6)
    bl_r1 = enc_bl_thumb(VA_HOOK_DOCKED_MI, VA_STUB_CLAMP_R1)
    bl_r0 = enc_bl_thumb(VA_HOOK_EXTFL_BF, VA_STUB_CLAMP_R0)

    out[va_to_off(VA_STUB_CLAMP_R1) : va_to_off(VA_STUB_CLAMP_R1) + len(STUB_CLAMP_R1)] = STUB_CLAMP_R1
    out[va_to_off(VA_STUB_CLAMP_R0) : va_to_off(VA_STUB_CLAMP_R0) + len(STUB_CLAMP_R0)] = STUB_CLAMP_R0
    out[va_to_off(VA_HOOK_DOCKED_MI) : va_to_off(VA_HOOK_DOCKED_MI) + 4] = bl_r1
    out[va_to_off(VA_HOOK_EXTFL_BF) : va_to_off(VA_HOOK_EXTFL_BF) + 4] = bl_r0

    # Capstone disassemble & verify exact encodings
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)

    stub_r1_ins = [(i.mnemonic, i.op_str) for i in md.disasm(bytes(out[va_to_off(VA_STUB_CLAMP_R1) : va_to_off(VA_STUB_CLAMP_R1) + 12]), VA_STUB_CLAMP_R1)]
    assert stub_r1_ins == [
        ("ldrb", "r1, [r4, r1]"),
        ("cmp", "r1, #0x50"),
        ("bls", "#0x8005caa"),
        ("movs", "r1, #0x50"),
        ("movs", "r0, #0xcd"),
        ("bx", "lr"),
    ], f"Unexpected STUB_CLAMP_R1 disasm: {stub_r1_ins}"

    stub_r0_ins = [(i.mnemonic, i.op_str) for i in md.disasm(bytes(out[va_to_off(VA_STUB_CLAMP_R0) : va_to_off(VA_STUB_CLAMP_R0) + 12]), VA_STUB_CLAMP_R0)]
    assert stub_r0_ins == [
        ("ldrb", "r0, [r0, #5]"),
        ("cmp", "r0, #0x50"),
        ("bls", "#0x8005cb6"),
        ("movs", "r0, #0x50"),
        ("movs", "r1, #0xcd"),
        ("bx", "lr"),
    ], f"Unexpected STUB_CLAMP_R0 disasm: {stub_r0_ins}"

    hook1_ins = [(i.mnemonic, i.op_str) for i in md.disasm(bl_r1, VA_HOOK_DOCKED_MI)]
    hook2_ins = [(i.mnemonic, i.op_str) for i in md.disasm(bl_r0, VA_HOOK_EXTFL_BF)]
    assert hook1_ins == [("bl", "#0x8005ca2")], f"Unexpected hook1: {hook1_ins}"
    assert hook2_ins == [("bl", "#0x8005cae")], f"Unexpected hook2: {hook2_ins}"

    # Recompute Body MD5 (keep META 0x0E1010..0x0E1027 intact)
    new_bmd5_bytes = hashlib.md5(out[:BODY_SIZE]).digest()
    out[BODY_SIZE : BODY_SIZE + 16] = new_bmd5_bytes
    assert out[BODY_SIZE + 16 :] == stock[BODY_SIZE + 16 :]

    out_bytes = bytes(out)
    bmd5 = new_bmd5_bytes.hex()
    fmd5 = hashlib.md5(out_bytes).hexdigest()
    fsha = hashlib.sha256(out_bytes).hexdigest()
    diff_vs_stock = sum(1 for a, b in zip(stock[:BODY_SIZE], out_bytes[:BODY_SIZE]) if a != b)
    diff_vs_v2x = sum(1 for a, b in zip(v2x[:BODY_SIZE], out_bytes[:BODY_SIZE]) if a != b)
    diff_x5s_vs_p6 = sum(1 for a, b in zip(p6[X5S_START:X5S_END], out_bytes[X5S_START:X5S_END]) if a != b)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(out_bytes)

    report = "\n".join([
        "Godox iT32 V1.18 — Beta v2.X_sony Build Report",
        "================================================================",
        f"Base main/other X5 : releases/v2.X/iT32_V1.18.bin (Body MD5: {V2X_BODY_MD5})",
        f"Sony X5-S source   : Liz-Nozomi/better-godox-sony X5-S P6 (bsdiff: tools/X5-S_iT32_V1.18_P6.bsdiff)",
        f"                     P6 reconstructed SHA-256: {P6_SHA256}",
        f"Output firmware    : beta/v2.X_sony/iT32_V1.18.bin ({len(out_bytes)} bytes)",
        f"Body MD5           : {bmd5}",
        f"Full MD5           : {fmd5}",
        f"Full SHA-256       : {fsha}",
        f"Diff vs stock body : {diff_vs_stock} B",
        f"Diff vs v2.X body  : {diff_vs_v2x} B (strictly inside X5S 0x0C1000..0x0CAFFF)",
        f"Diff X5S vs P6     : {diff_x5s_vs_p6} B (24 B clamp stubs + two 4 B BL hooks)",
        "",
        "X5S 32-bit byte-sum checksums (auto-upgrade trigger):",
        f"  stock    : 0x{x5s_checksum(stock):08x}",
        f"  v2.X     : 0x{x5s_checksum(v2x):08x}",
        f"  P6       : 0x{x5s_checksum(p6):08x}",
        f"  v2.X_sony: 0x{x5s_checksum(out_bytes):08x}",
        "",
        "Sony 1/512..1/256 (<= 0x50) Anti-Reboot Clamp Patches (X5S Cortex-M0+):",
        f"  STUB_CLAMP_R1 @ VA 0x{VA_STUB_CLAMP_R1:08x} (file 0x{va_to_off(VA_STUB_CLAMP_R1):06x}, 12 B): {STUB_CLAMP_R1.hex()}",
        "    ldrb r1, [r4, r1]; cmp r1, #0x50; bls #0x8005caa; movs r1, #0x50; movs r0, #0xcd; bx lr",
        f"  STUB_CLAMP_R0 @ VA 0x{VA_STUB_CLAMP_R0:08x} (file 0x{va_to_off(VA_STUB_CLAMP_R0):06x}, 12 B): {STUB_CLAMP_R0.hex()}",
        "    ldrb r0, [r0, #5]; cmp r0, #0x50; bls #0x8005cb6; movs r0, #0x50; movs r1, #0xcd; bx lr",
        f"  HOOK_DOCKED_MI @ VA 0x{VA_HOOK_DOCKED_MI:08x} (file 0x{va_to_off(VA_HOOK_DOCKED_MI):06x}, 4 B): {bl_r1.hex()} (bl #0x{VA_STUB_CLAMP_R1:08x})",
        f"  HOOK_EXTFL_BF  @ VA 0x{VA_HOOK_EXTFL_BF:08x} (file 0x{va_to_off(VA_HOOK_EXTFL_BF):06x}, 4 B): {bl_r0.hex()} (bl #0x{VA_STUB_CLAMP_R0:08x})",
        "",
        "Credits:",
        "  X5-S standalone Sony ExtFl/BF menu support merged from:",
        "  https://github.com/Liz-Nozomi/better-godox-sony (X5-S P6)",
        "",
        "Docking Reminder:",
        "  After flashing iT32, dock X5-S onto iT32 and power on (do NOT mount on camera yet).",
        "  Wait until the automatic X5-S base upgrade progress bar completes before use.",
        "",
    ])
    with open(OUT_REPORT, "w", encoding="utf-8") as f:
        f.write(report)

    print(report)


if __name__ == "__main__":
    main()
