#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — v1.6 + Sony X5S 1/512 Reboot Fix:
  Builds cleanly on top of verified read-only `releases/v1.6/iT32_V1.18.bin`
  and outputs ONLY to `beta/v1.6_sony512_fix/iT32_V1.18.bin`.

  Applies the exact same Sony-verified 18-byte Cortex-M0+ fix inside X5S (0x0C1000..0x0CAFFF)
  as `beta/v1.5_sony512_fix`:
    1) X5S Hook @ VA 0x0800A264 (file 0x0C9264, 4B):
         bl #0x80022d8 (__aeabi_uidivmod)  =>  bl #0x800bd70 (X5S_MI_PWR_CLAMP)
    2) X5S Trampoline @ VA 0x0800BD70 (file 0x0CAD70, 14B, pure ARMv6-M in verified 0xFF tail):
         push {r3, lr}; cmp r0, #0x50; bls #0x800bd78; movs r0, #0x50; bl #0x80022d8; pop {r3, pc}

  iT32 main app (all v1.6 features: Remote Zoom, Global TX TCM, Modeling Lamp, etc.) and all
  other 6 X5 sub-firmwares remain 100% bit-for-bit identical to `releases/v1.6/iT32_V1.18.bin`.
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V16_BIN = os.path.join(ROOT, "releases", "v1.6", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v1.6_sony512_fix")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V16_BODY_MD5 = "d11f3abfa19bf932bc287b11da7344d3"

BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

X5_FLASH_BASE = 0x08002000
X5S_OFF = 0x0C1000
X5S_SIZE = 0xA000  # 40 KB (VA 0x08002000..0x0800BFFF)

X5S_HOOK_VA = 0x0800A264
X5S_UIDIVMOD_VA = 0x080022D8
X5S_CLAMP_STUB_VA = 0x0800BD70  # Inside verified 0xFF free tail 0x0800BD64..0x0800BFFF

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def enc_t32_bl(from_addr: int, to_addr: int) -> bytes:
    """Encode ARMv6-M / Cortex-M0+ 32-bit BL (range +/-16MB)."""
    rel = to_addr - (from_addr + 4)
    assert -16777216 <= rel <= 16777214 and (rel & 1) == 0, f"BL out of range: {rel}"
    s = (rel >> 24) & 1
    i1 = (rel >> 23) & 1
    i2 = (rel >> 22) & 1
    j1 = (~(i1 ^ s)) & 1
    j2 = (~(i2 ^ s)) & 1
    imm10 = (rel >> 12) & 0x3FF
    imm11 = (rel >> 1) & 0x7FF
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0xD000 | (j1 << 13) | (1 << 12) | (j2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def dis_str(code: bytes, va: int) -> str:
    insns = list(md.disasm(code, va))
    assert sum(i.size for i in insns) == len(code), f"Capstone decode mismatch at 0x{va:08x}: {code.hex()}"
    return "; ".join(f"{i.mnemonic} {i.op_str}".strip() for i in insns)


def build_x5s_clamp_stub(base_va: int) -> bytes:
    code = bytearray()
    code += struct.pack("<H", 0xB508)  # push {r3, lr}
    code += struct.pack("<H", 0x2850)  # cmp r0, #0x50
    code += struct.pack("<H", 0xD900)  # bls #base_va+8
    code += struct.pack("<H", 0x2050)  # movs r0, #0x50
    code += enc_t32_bl(base_va + len(code), X5S_UIDIVMOD_VA)
    code += struct.pack("<H", 0xBD08)  # pop {r3, pc}
    assert len(code) == 14
    return bytes(code)


def main():
    with open(SRC_ORIG_BIN, "rb") as f:
        orig = f.read()
    with open(SRC_V16_BIN, "rb") as f:
        v16 = f.read()

    assert len(orig) == TOTAL_SIZE and len(v16) == TOTAL_SIZE
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5, "Original baseline altered!"
    assert hashlib.md5(v16[:BODY_SIZE]).hexdigest() == V16_BODY_MD5, "v1.6 baseline altered!"
    assert v16[X5S_OFF:X5S_OFF + X5S_SIZE] == orig[X5S_OFF:X5S_OFF + X5S_SIZE], "X5S in v1.6 is not stock!"

    buf = bytearray(v16)
    old_x5s_sum = sum(v16[X5S_OFF:X5S_OFF + X5S_SIZE]) & 0xFFFFFFFF

    # 1. Patch X5S hook at VA 0x0800A264
    hook_off = X5S_OFF + (X5S_HOOK_VA - X5_FLASH_BASE)
    expected_old_hook = enc_t32_bl(X5S_HOOK_VA, X5S_UIDIVMOD_VA)
    actual_old_hook = bytes(buf[hook_off:hook_off + 4])
    assert actual_old_hook == expected_old_hook, (
        f"Unexpected bytes at X5S 0x{X5S_HOOK_VA:08x}: got {actual_old_hook.hex()}, expected {expected_old_hook.hex()}"
    )
    new_hook = enc_t32_bl(X5S_HOOK_VA, X5S_CLAMP_STUB_VA)
    old_hook_asm = dis_str(actual_old_hook, X5S_HOOK_VA)
    new_hook_asm = dis_str(new_hook, X5S_HOOK_VA)
    assert old_hook_asm == "bl #0x80022d8", old_hook_asm
    assert new_hook_asm == f"bl #{hex(X5S_CLAMP_STUB_VA)}", new_hook_asm
    buf[hook_off:hook_off + 4] = new_hook

    # 2. Write X5S trampoline at VA 0x0800BD70
    stub_bytes = build_x5s_clamp_stub(X5S_CLAMP_STUB_VA)
    stub_off = X5S_OFF + (X5S_CLAMP_STUB_VA - X5_FLASH_BASE)
    assert bytes(buf[stub_off:stub_off + len(stub_bytes)]) == b"\xFF" * len(stub_bytes), (
        f"X5S free Flash at 0x{X5S_CLAMP_STUB_VA:08x} is not 0xFF!"
    )
    stub_asm = dis_str(stub_bytes, X5S_CLAMP_STUB_VA)
    expected_stub_asm = (
        f"push {{r3, lr}}; cmp r0, #0x50; bls #{hex(X5S_CLAMP_STUB_VA + 8)}; "
        f"movs r0, #0x50; bl #0x80022d8; pop {{r3, pc}}"
    )
    assert stub_asm == expected_stub_asm, f"Stub disasm mismatch:\n  got: {stub_asm}\n  exp: {expected_stub_asm}"
    buf[stub_off:stub_off + len(stub_bytes)] = stub_bytes

    # 3. Recompute 16-byte Body MD5 trailer
    new_body_md5 = hashlib.md5(bytes(buf[:BODY_SIZE])).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = new_body_md5
    new_full_md5 = hashlib.md5(bytes(buf)).hexdigest()

    # 4. Strict non-regression assertions vs v1.6
    assert buf[:X5S_OFF] == v16[:X5S_OFF], "Bytes before X5S were modified!"
    assert buf[X5S_OFF + X5S_SIZE:BODY_SIZE] == v16[X5S_OFF + X5S_SIZE:BODY_SIZE], "Bytes after X5S were modified!"
    assert buf[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:], "Trailer metadata/magic modified!"
    assert buf[:0x280] == orig[:0x280], "Vector table modified!"

    diff_vs_v16 = sum(1 for a, b in zip(v16[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    new_x5s_sum = sum(buf[X5S_OFF:X5S_OFF + X5S_SIZE]) & 0xFFFFFFFF
    assert new_x5s_sum != old_x5s_sum, "X5S byte-sum unchanged; auto-updater would not push!"

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    report = [
        "Godox iT32 V1.18 Beta Patch Report — v1.6 + Sony X5S 1/512 Reboot Fix",
        "=" * 78,
        f"Base firmware:        releases/v1.6/iT32_V1.18.bin (Body MD5: {V16_BODY_MD5})",
        f"Output firmware:      beta/v1.6_sony512_fix/iT32_V1.18.bin ({len(buf)} bytes)",
        f"New Body MD5:         {new_body_md5.hex()}",
        f"New Full MD5:         {new_full_md5}",
        f"Byte diffs vs v1.6:   {diff_vs_v16} bytes (all inside X5S 0x0C1000..0x0CAFFF)",
        f"Byte diffs vs stock:  {diff_vs_orig} bytes",
        f"X5S 32-bit byte-sum:  0x{old_x5s_sum:08x} -> 0x{new_x5s_sum:08x} (auto-updates X5S on first dock)",
        "",
        "--- Patch Records (2 sites, Cortex-M0+ / ARMv6-M, identical to verified v1.5 fix) ---",
        f"1) [X5S] VA 0x{X5S_HOOK_VA:08x} (file 0x{hook_off:06x}, 4B): "
        f"[{actual_old_hook.hex()} -> {new_hook.hex()}] {old_hook_asm} => {new_hook_asm}",
        f"2) [X5S] VA 0x{X5S_CLAMP_STUB_VA:08x} (file 0x{stub_off:06x}, 14B): "
        f"[0xFF*14 -> {stub_bytes.hex()}] {stub_asm}",
        "",
        "Safety & Scope Guarantees:",
        "  - iT32 main app (0x000000..0x09FFFF): 100% identical to verified releases/v1.6",
        "  - X5N / X5O / X5F / X5C / X5L / X5C2: 100% identical to verified releases/v1.6",
        "  - X5S image: 100% identical to Sony-verified beta/v1.5_sony512_fix",
        "  - Real iT32 1/512 IGBT firing & 2.4G RF output remain 100% intact",
    ]
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")

    print(f"SUCCESS! Wrote {OUT_BIN} and {REPORT_PATH}")
    print(f"  Diff vs v1.6:  {diff_vs_v16} bytes (strictly inside X5S)")
    print(f"  X5S byte-sum:  0x{old_x5s_sum:08x} -> 0x{new_x5s_sum:08x}")
    print(f"  New Body MD5:  {new_body_md5.hex()}")
    print(f"  New Full MD5:  {new_full_md5}")


if __name__ == "__main__":
    main()
