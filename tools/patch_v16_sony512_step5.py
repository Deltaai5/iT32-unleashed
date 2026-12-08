#!/usr/bin/env python3
"""
Patch Godox iT32 beta/v1.6_sony512_fix -> beta/v1.6_sony512_fix_step5:
  Change the 0.1 / 0.3 EV step toggle threshold at 1/1 from 3 consecutive wheel-UP
  clicks to 5 consecutive wheel-UP clicks (to prevent accidental triggers).

Scope:
  - Strictly 1 byte in firmware body: VA 0x08099252 (file 0x091252)
      03 29 (cmp r1, #3) -> 05 29 (cmp r1, #5)
  - Recompute trailing 16-byte Body MD5 footer (file 0x0E1000..0x0E100F).
  - ZERO other bytes modified (X5S Sony 1/512 fix, v1.6 zoom/TCM, 5-group,
    rear curtain, modlamp, etc. remain 100% bit-for-bit identical).
"""

import hashlib
import os
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB

BASE_BIN = "beta/v1.6_sony512_fix/iT32_V1.18.bin"
BASE_BODY_MD5 = "c610801449084a9abe948de0e1b0e9f4"
OUT_DIR = "beta/v1.6_sony512_fix_step5"
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
OUT_REPORT = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

TOTAL_SIZE = 0xE1028
BODY_SIZE = 0xE1000
MD5_END = 0xE1010
FLASH_BASE = 0x08008000

PATCH_VA = 0x08099252
PATCH_OFF = PATCH_VA - FLASH_BASE  # 0x091252
OLD_BYTES = bytes.fromhex("0329")  # cmp r1, #3
NEW_BYTES = bytes.fromhex("0529")  # cmp r1, #5


def main() -> int:
    assert os.path.exists(BASE_BIN), f"Missing base firmware: {BASE_BIN}"
    with open(BASE_BIN, "rb") as f:
        base_data = f.read()

    assert len(base_data) == TOTAL_SIZE, f"Unexpected size: 0x{len(base_data):x}"
    base_body_md5 = hashlib.md5(base_data[:BODY_SIZE]).hexdigest()
    assert base_body_md5 == BASE_BODY_MD5, (
        f"Base Body MD5 mismatch: expected {BASE_BODY_MD5}, got {base_body_md5}"
    )
    assert base_data[BODY_SIZE:MD5_END] == bytes.fromhex(BASE_BODY_MD5), "Base footer MD5 invalid"

    actual = base_data[PATCH_OFF : PATCH_OFF + 2]
    assert actual == OLD_BYTES, (
        f"Unexpected bytes at VA 0x{PATCH_VA:08x} (file 0x{PATCH_OFF:06x}): "
        f"expected {OLD_BYTES.hex()}, got {actual.hex()}"
    )

    out = bytearray(base_data)
    out[PATCH_OFF : PATCH_OFF + 2] = NEW_BYTES

    new_body_md5 = hashlib.md5(out[:BODY_SIZE]).digest()
    out[BODY_SIZE:MD5_END] = new_body_md5
    new_body_md5_hex = new_body_md5.hex()
    new_full_md5_hex = hashlib.md5(out).hexdigest()

    # Verify strictly 1 byte diff in body
    body_diffs = [i for i in range(BODY_SIZE) if base_data[i] != out[i]]
    assert body_diffs == [PATCH_OFF], f"Unexpected body diffs: {body_diffs}"

    # Verify Capstone disassembly
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    old_insns = list(md.disasm(OLD_BYTES, PATCH_VA))
    new_insns = list(md.disasm(NEW_BYTES, PATCH_VA))
    assert len(old_insns) == 1 and f"{old_insns[0].mnemonic} {old_insns[0].op_str}" == "cmp r1, #3"
    assert len(new_insns) == 1 and f"{new_insns[0].mnemonic} {new_insns[0].op_str}" == "cmp r1, #5"

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OUT_BIN, "wb") as f:
        f.write(out)

    report = "\n".join([
        "Godox iT32 V1.18 Beta Patch Report — v1.6_sony512_fix_step5",
        "=" * 64,
        f"Base Firmware : {BASE_BIN}",
        f"Base Body MD5 : {BASE_BODY_MD5}",
        f"Out Firmware  : {OUT_BIN}",
        f"Out Body MD5  : {new_body_md5_hex}",
        f"Out Full MD5  : {new_full_md5_hex}",
        "",
        "Change Summary:",
        f"  - VA 0x{PATCH_VA:08X} (file 0x{PATCH_OFF:06X}): "
        f"{OLD_BYTES.hex()} (cmp r1, #3) -> {NEW_BYTES.hex()} (cmp r1, #5)",
        "  - 1/1 wheel-UP consecutive clicks to toggle 0.1/0.3 EV step: 3 -> 5",
        "  - Body diff: strictly 1 byte (0x091252) + 16-byte Body MD5 footer",
        "  - X5S Sony 1/512 fix & all v1.6 features: 100% bit-for-bit unchanged",
        "",
    ])
    with open(OUT_REPORT, "w", encoding="utf-8") as f:
        f.write(report)

    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
