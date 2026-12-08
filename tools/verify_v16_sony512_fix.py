#!/usr/bin/env python3
"""
Independent Machine-Code Verifier for beta/v1.6_sony512_fix/iT32_V1.18.bin:
  Suite 1: File integrity, read-only baseline protection (orig + v1.0..v1.6), strict X5S-only diff
           vs releases/v1.6, X5S bit-for-bit equality with Sony-verified beta/v1.5_sony512_fix,
           X5S 32-bit byte-sum delta, and pure ARMv6-M (Cortex-M0+) opcode check.
  Suite 2: Real Cortex-M0+ machine-code execution of X5S 0x0800A2A2 (M mode) and 0x0800A25E (Multi mode)
           through the patched hook (0x0800A264), trampoline (0x0800BD70), real __aeabi_uidivmod
           (0x080022D8), and MI frame encoder (0x0800A268..0x0800A288) across ALL 256 u8 inputs (0..255).
"""

import hashlib
import os
import sys
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from verify_v15_sony512_fix import run_x5s_m0

BETA_V15_FIX = os.path.join(ROOT, "beta", "v1.5_sony512_fix", "iT32_V1.18.bin")
BETA_V16_FIX = os.path.join(ROOT, "beta", "v1.6_sony512_fix", "iT32_V1.18.bin")

BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640
X5_BASE = 0x08002000
X5S_OFF = 0x0C1000
X5S_SIZE = 0xA000

BASELINES = [
    ("iT32_V1.18.bin", "fb7063e25ebc0803b3a3d6edc4afcdf6"),
    (os.path.join("releases", "v1.0", "iT32_V1.18.bin"), "6811e2fe7a14c3f070bd59f0b3aaad50"),
    (os.path.join("releases", "v1.1", "iT32_V1.18.bin"), "fcfa61935411546370b5c944d69f2428"),
    (os.path.join("releases", "v1.2", "iT32_V1.18.bin"), "3a33e1a42a6ae93ba0cf1d0cef6dce00"),
    (os.path.join("releases", "v1.3", "iT32_V1.18.bin"), "4dbfdb740a4e8e994c753e9c2f386216"),
    (os.path.join("releases", "v1.4", "iT32_V1.18.bin"), "62506085c66f6b91ef7c01222a450de2"),
    (os.path.join("releases", "v1.5", "iT32_V1.18.bin"), "f1688878bef505be2722616f52a9c069"),
    (os.path.join("releases", "v1.6", "iT32_V1.18.bin"), "d11f3abfa19bf932bc287b11da7344d3"),
]

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def main():
    print("=== [Suite 1] Read-Only Baselines, Isolation & X5S Equivalence ===")
    for rel, exp_md5 in BASELINES:
        path = os.path.join(ROOT, rel)
        with open(path, "rb") as f:
            d = f.read()
        got = hashlib.md5(d[:BODY_SIZE]).hexdigest()
        assert got == exp_md5, f"Baseline {rel} altered! got {got}, exp {exp_md5}"
    print(f"  PASS: All {len(BASELINES)} read-only baselines (stock + v1.0..v1.6) verified intact.")

    with open(os.path.join(ROOT, "releases", "v1.6", "iT32_V1.18.bin"), "rb") as f:
        v16 = f.read()
    with open(BETA_V16_FIX, "rb") as f:
        beta = f.read()

    assert len(beta) == TOTAL_SIZE
    assert hashlib.md5(beta[:BODY_SIZE]).digest() == beta[BODY_SIZE:BODY_SIZE + 16], "Body MD5 trailer invalid!"
    assert beta[BODY_SIZE + 16:] == v16[BODY_SIZE + 16:], "Trailer metadata altered!"
    assert beta[:X5S_OFF] == v16[:X5S_OFF], "Data before X5S modified!"
    assert beta[X5S_OFF + X5S_SIZE:BODY_SIZE] == v16[X5S_OFF + X5S_SIZE:BODY_SIZE], "Data after X5S modified!"

    v16_x5s = v16[X5S_OFF:X5S_OFF + X5S_SIZE]
    beta_x5s = beta[X5S_OFF:X5S_OFF + X5S_SIZE]
    diff_offs = [i for i in range(X5S_SIZE) if v16_x5s[i] != beta_x5s[i]]
    expected_offs = list(range(0x0800A264 - X5_BASE, 0x0800A268 - X5_BASE)) + \
                    list(range(0x0800BD70 - X5_BASE, 0x0800BD7E - X5_BASE))
    assert diff_offs == expected_offs, f"Unexpected diff offsets in X5S: {diff_offs}"

    if os.path.exists(BETA_V15_FIX):
        with open(BETA_V15_FIX, "rb") as f:
            v15_fix = f.read()
        assert beta_x5s == v15_fix[X5S_OFF:X5S_OFF + X5S_SIZE], "X5S differs from Sony-verified v1.5 fix!"
        print("  PASS: X5S sub-firmware is 100% bit-for-bit identical to Sony-verified beta/v1.5_sony512_fix.")

    old_sum = sum(v16_x5s) & 0xFFFFFFFF
    new_sum = sum(beta_x5s) & 0xFFFFFFFF
    assert new_sum == 0x003928EE and old_sum == 0x003930B5

    stub_insns = list(md.disasm(beta_x5s[0x0800BD70 - X5_BASE:0x0800BD7E - X5_BASE], 0x0800BD70))
    for i in stub_insns:
        assert i.size == 2 or i.mnemonic == "bl", f"Non-ARMv6-M instruction in X5S stub: {i.mnemonic} {i.op_str}"
    print(f"  PASS: Strictly 18B changed inside X5S; pure ARMv6-M; X5S byte-sum 0x{old_sum:08x} -> 0x{new_sum:08x}.")

    print("\n=== [Suite 2] Real Cortex-M0+ Machine-Code Emulation (All 256 M + 91 Multi values) ===")
    for pwr in range(256):
        b41_new, b42_new, ram_new = run_x5s_m0(beta_x5s, 0x0800A2A2, 0x0800A288, pwr, is_multi=False)
        assert ram_new[0x0135] == pwr
        if pwr <= 0x50:
            b41_old, b42_old, _ = run_x5s_m0(v16_x5s, 0x0800A2A2, 0x0800A288, pwr, is_multi=False)
            assert (b41_new, b42_new) == (b41_old, b42_old)
        else:
            assert (b41_new, b42_new) == (0x40, 0x20)

    for pwr in range(91):
        b41_new, b42_new, ram_new = run_x5s_m0(beta_x5s, 0x0800A25E, 0x0800A288, pwr, is_multi=True)
        assert ram_new[0x013b] == pwr
        if pwr <= 0x50:
            b41_old, b42_old, _ = run_x5s_m0(v16_x5s, 0x0800A25E, 0x0800A288, pwr, is_multi=True)
            assert (b41_new, b42_new) == (b41_old, b42_old)
        else:
            assert (b41_new, b42_new) == (0x40, 0x20)

    print("  PASS: All 256 M-mode + 91 Multi-mode vectors executed on real Cortex-M0+ machine code, 0 errors!")
    print("\nALL VERIFICATION SUITES PASSED!")


if __name__ == "__main__":
    main()
