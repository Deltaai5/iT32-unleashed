#!/usr/bin/env python3
"""
Independent Machine-Code Verifier for beta/v1.5_sony512_fix/iT32_V1.18.bin:
  Suite 1: File integrity, read-only baseline protection (orig + v1.0..v1.5), strict X5S-only diff,
           X5S 32-bit byte-sum delta, and pure ARMv6-M (Cortex-M0+) opcode check.
  Suite 2: Real Cortex-M0+ machine-code execution of X5S 0x0800A2A2 (M mode) and 0x0800A25E (Multi mode)
           through the patched hook (0x0800A264), trampoline (0x0800BD70), real __aeabi_uidivmod
           (0x080022D8), and MI frame encoder (0x0800A268..0x0800A288) across ALL 256 u8 inputs (0..255).
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BETA_BIN = os.path.join(ROOT, "beta", "v1.5_sony512_fix", "iT32_V1.18.bin")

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
]

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def run_x5s_m0(x5s: bytes, entry_va: int, stop_va: int, pwr_val: int, is_multi: bool = False):
    """
    Real Cortex-M0+ (ARMv6-M) interpreter executing ACTUAL bytes of X5S from entry_va to stop_va.
    Verifies 8-byte SP alignment at every BL call and returns (frame[0x41], frame[0x42], regs, ram).
    """
    ram = bytearray(0x1000)  # Maps 0x20000000 .. 0x20000FFF
    RAM_BASE = 0x20000000

    # Initialize X5S RAM state
    ram[0x0112] = 0  # group index = 0 (M = iT32 itself)
    if is_multi:
        ram[0x013b] = pwr_val & 0xFF
    else:
        ram[0x0135] = pwr_val & 0xFF
    # Sentinel values in MI frame
    ram[0x0441] = 0xAA
    ram[0x0442] = 0xBB

    init_sp = 0x20000D00  # 8-byte aligned
    regs = {
        "r0": 0x11111111, "r1": 0x22222222, "r2": 0x33333333, "r3": 0x44444444,
        "r4": 0x20000420, "r5": 0x20000440, "r6": 0x20000400, "r7": 0x00000000,
        "ip": 0x88888888, "sp": init_sp, "lr": 0xDEADBEEF,
    }
    N = Z = C = V = 0

    def rd_u8(addr):
        if RAM_BASE <= addr < RAM_BASE + len(ram):
            return ram[addr - RAM_BASE]
        if X5_BASE <= addr < X5_BASE + len(x5s):
            return x5s[addr - X5_BASE]
        raise AssertionError(f"OOB read8 0x{addr:08x}")

    def rd_u32(addr):
        assert (addr & 3) == 0, f"Unaligned read32 0x{addr:08x}"
        if RAM_BASE <= addr <= RAM_BASE + len(ram) - 4:
            return struct.unpack_from("<I", ram, addr - RAM_BASE)[0]
        if X5_BASE <= addr <= X5_BASE + len(x5s) - 4:
            return struct.unpack_from("<I", x5s, addr - X5_BASE)[0]
        raise AssertionError(f"OOB read32 0x{addr:08x}")

    def wr_u8(addr, val):
        assert RAM_BASE <= addr < RAM_BASE + len(ram), f"OOB write8 0x{addr:08x}"
        ram[addr - RAM_BASE] = val & 0xFF

    def wr_u32(addr, val):
        assert (addr & 3) == 0 and RAM_BASE <= addr <= RAM_BASE + len(ram) - 4, f"Bad write32 0x{addr:08x}"
        struct.pack_into("<I", ram, addr - RAM_BASE, val & 0xFFFFFFFF)

    def set_nz(v):
        nonlocal N, Z
        v &= 0xFFFFFFFF
        N = (v >> 31) & 1
        Z = 1 if v == 0 else 0

    def add_flags(a, b, carry_in=0):
        nonlocal N, Z, C, V
        a &= 0xFFFFFFFF
        b &= 0xFFFFFFFF
        full = a + b + carry_in
        res = full & 0xFFFFFFFF
        C = 1 if full > 0xFFFFFFFF else 0
        V = 1 if (((~(a ^ b)) & (a ^ res)) >> 31) & 1 else 0
        set_nz(res)
        return res

    def sub_flags(a, b):
        return add_flags(a, (~b) & 0xFFFFFFFF, 1)

    def cond_ok(cc):
        if cc == "eq": return Z == 1
        if cc == "ne": return Z == 0
        if cc in ("hs", "cs"): return C == 1
        if cc in ("lo", "cc"): return C == 0
        if cc == "hi": return C == 1 and Z == 0
        if cc == "ls": return C == 0 or Z == 1
        if cc == "mi": return N == 1
        if cc == "pl": return N == 0
        raise AssertionError(f"Unhandled cond {cc}")

    pc = entry_va
    steps = 0
    while pc != stop_va:
        steps += 1
        assert steps < 400, f"Loop/timeout at pc=0x{pc:08x} for pwr={pwr_val}"
        off = pc - X5_BASE
        ins = list(md.disasm(x5s[off:off + 4], pc))[0]
        m, op = ins.mnemonic, ins.op_str
        next_pc = pc + ins.size

        if m == "movs":
            rd, src = [x.strip() for x in op.split(",")]
            val = int(src.lstrip("#"), 0) if src.startswith("#") else regs[src]
            regs[rd] = val & 0xFFFFFFFF
            set_nz(regs[rd])
        elif m == "mov":
            rd, src = [x.strip() for x in op.split(",")]
            regs[rd] = regs[src] & 0xFFFFFFFF
        elif m == "cmp":
            rn, src = [x.strip() for x in op.split(",")]
            val = int(src.lstrip("#"), 0) if src.startswith("#") else regs[src]
            sub_flags(regs[rn], val)
        elif m == "adds":
            parts = [x.strip() for x in op.split(",")]
            if len(parts) == 2:
                rd, rn, src = parts[0], parts[0], parts[1]
            else:
                rd, rn, src = parts[0], parts[1], parts[2]
            val = int(src.lstrip("#"), 0) if src.startswith("#") else regs[src]
            regs[rd] = add_flags(regs[rn], val)
        elif m == "subs":
            parts = [x.strip() for x in op.split(",")]
            if len(parts) == 2:
                rd, rn, src = parts[0], parts[0], parts[1]
            else:
                rd, rn, src = parts[0], parts[1], parts[2]
            val = int(src.lstrip("#"), 0) if src.startswith("#") else regs[src]
            regs[rd] = sub_flags(regs[rn], val)
        elif m == "adcs":
            rd, rm = [x.strip() for x in op.split(",")]
            regs[rd] = add_flags(regs[rd], regs[rm], C)
        elif m == "lsls":
            rd, rm, sh = [x.strip() for x in op.split(",")]
            s = int(sh.lstrip("#"), 0)
            v = regs[rm]
            if s > 0:
                C = (v >> (32 - s)) & 1
                v = (v << s) & 0xFFFFFFFF
            regs[rd] = v
            set_nz(v)
        elif m == "lsrs":
            rd, rm, sh = [x.strip() for x in op.split(",")]
            s = int(sh.lstrip("#"), 0)
            v = regs[rm]
            if s > 0:
                C = (v >> (s - 1)) & 1
                v = (v >> s) & 0xFFFFFFFF
            regs[rd] = v
            set_nz(v)
        elif m == "ldr":
            rd, mem = [x.strip() for x in op.split(",", 1)]
            assert "[pc," in mem, f"Unhandled ldr {op}"
            imm = int(mem.split("#")[1].rstrip("]"), 0)
            pool_va = ((pc + 4) & ~3) + imm
            regs[rd] = rd_u32(pool_va)
        elif m == "ldrb":
            rd, mem = [x.strip() for x in op.split(",", 1)]
            inner = [x.strip() for x in mem.strip("[]").split(",")]
            if len(inner) == 1:
                addr = regs[inner[0]]
            elif inner[1].startswith("#"):
                addr = regs[inner[0]] + int(inner[1].lstrip("#"), 0)
            else:
                addr = regs[inner[0]] + regs[inner[1]]
            regs[rd] = rd_u8(addr)
        elif m == "strb":
            rt, mem = [x.strip() for x in op.split(",", 1)]
            inner = [x.strip() for x in mem.strip("[]").split(",")]
            addr = regs[inner[0]] + (int(inner[1].lstrip("#"), 0) if len(inner) > 1 else 0)
            wr_u8(addr, regs[rt])
        elif m == "push":
            rlist = [x.strip() for x in op.strip("{}").split(",")]
            regs["sp"] -= 4 * len(rlist)
            for idx, r in enumerate(rlist):
                wr_u32(regs["sp"] + 4 * idx, regs[r])
        elif m == "pop":
            rlist = [x.strip() for x in op.strip("{}").split(",")]
            for idx, r in enumerate(rlist):
                val = rd_u32(regs["sp"] + 4 * idx)
                if r == "pc":
                    assert (val & 1) == 1, f"Popped even PC 0x{val:08x}"
                    next_pc = val & ~1
                else:
                    regs[r] = val
            regs["sp"] += 4 * len(rlist)
        elif m == "bl":
            assert (regs["sp"] & 7) == 0, f"Unaligned SP 0x{regs['sp']:08x} at BL 0x{pc:08x}"
            regs["lr"] = (next_pc | 1) & 0xFFFFFFFF
            next_pc = int(op.lstrip("#"), 0)
        elif m == "bx":
            assert op.strip() == "lr"
            assert (regs["lr"] & 1) == 1
            next_pc = regs["lr"] & ~1
        elif m == "b":
            next_pc = int(op.lstrip("#"), 0)
        elif m.startswith("b"):
            cc = m[1:]
            if cond_ok(cc):
                next_pc = int(op.lstrip("#"), 0)
        else:
            raise AssertionError(f"Unhandled M0+ ins @ 0x{pc:08x}: {m} {op}")

        pc = next_pc

    assert regs["sp"] == init_sp, f"SP imbalance: 0x{regs['sp']:08x} != 0x{init_sp:08x}"
    assert regs["r4"] == 0x20000420 and regs["r5"] == 0x20000440 and regs["r6"] == 0x20000400 and regs["r7"] == 0
    return ram[0x0441], ram[0x0442], ram


def main():
    print("=== [Suite 1] Read-Only Baselines, Isolation & ARMv6-M Integrity ===")
    for rel, exp_md5 in BASELINES:
        path = os.path.join(ROOT, rel)
        with open(path, "rb") as f:
            d = f.read()
        got = hashlib.md5(d[:BODY_SIZE]).hexdigest()
        assert got == exp_md5, f"Baseline {rel} altered! got {got}, exp {exp_md5}"
    print(f"  PASS: All {len(BASELINES)} read-only baselines (stock + v1.0..v1.5) verified intact.")

    with open(os.path.join(ROOT, "releases", "v1.5", "iT32_V1.18.bin"), "rb") as f:
        v15 = f.read()
    with open(BETA_BIN, "rb") as f:
        beta = f.read()

    assert len(beta) == TOTAL_SIZE
    assert hashlib.md5(beta[:BODY_SIZE]).digest() == beta[BODY_SIZE:BODY_SIZE + 16], "Body MD5 trailer invalid!"
    assert beta[BODY_SIZE + 16:] == v15[BODY_SIZE + 16:], "Trailer metadata altered!"
    assert beta[:X5S_OFF] == v15[:X5S_OFF], "Data before X5S modified!"
    assert beta[X5S_OFF + X5S_SIZE:BODY_SIZE] == v15[X5S_OFF + X5S_SIZE:BODY_SIZE], "Data after X5S modified!"

    v15_x5s = v15[X5S_OFF:X5S_OFF + X5S_SIZE]
    beta_x5s = beta[X5S_OFF:X5S_OFF + X5S_SIZE]
    diff_offs = [i for i in range(X5S_SIZE) if v15_x5s[i] != beta_x5s[i]]
    expected_offs = list(range(0x0800A264 - X5_BASE, 0x0800A268 - X5_BASE)) + \
                    list(range(0x0800BD70 - X5_BASE, 0x0800BD7E - X5_BASE))
    assert diff_offs == expected_offs, f"Unexpected diff offsets in X5S: {diff_offs}"

    old_sum = sum(v15_x5s) & 0xFFFFFFFF
    new_sum = sum(beta_x5s) & 0xFFFFFFFF
    assert new_sum != old_sum, "X5S byte-sum did not change!"

    # Verify every stub instruction is pure ARMv6-M (16-bit Thumb or 32-bit BL)
    stub_insns = list(md.disasm(beta_x5s[0x0800BD70 - X5_BASE:0x0800BD7E - X5_BASE], 0x0800BD70))
    for i in stub_insns:
        assert i.size == 2 or i.mnemonic == "bl", f"Non-ARMv6-M instruction in X5S stub: {i.mnemonic} {i.op_str}"
    print(f"  PASS: Strictly 18B changed inside X5S; pure ARMv6-M; X5S byte-sum 0x{old_sum:08x} -> 0x{new_sum:08x}.")

    print("\n=== [Suite 2] Real Cortex-M0+ Machine-Code Emulation (All 256 M values + 91 Multi values) ===")
    # 2a. M mode (0x0800A2A2 -> 0x0800A288) for all 0..255
    for pwr in range(256):
        b41_new, b42_new, ram_new = run_x5s_m0(beta_x5s, 0x0800A2A2, 0x0800A288, pwr, is_multi=False)
        assert ram_new[0x0135] == pwr, f"M_power[0] in RAM mutated for pwr={pwr}!"
        if pwr <= 0x50:
            b41_old, b42_old, _ = run_x5s_m0(v15_x5s, 0x0800A2A2, 0x0800A288, pwr, is_multi=False)
            assert (b41_new, b42_new) == (b41_old, b42_old), (
                f"Regression at pwr=0x{pwr:02x}: new=({b41_new:02x},{b42_new:02x}) != old=({b41_old:02x},{b42_old:02x})"
            )
        else:
            assert (b41_new, b42_new) == (0x40, 0x20), (
                f"Clamp failed at pwr=0x{pwr:02x}: got ({b41_new:02x},{b42_new:02x}), expected (40,20)"
            )

    # Spot-check key boundary stops explicitly
    key_checks = [
        (0x00, 0x00, 0x20, "1/1"),
        (0x46, 0x38, 0x20, "1/128"),
        (0x49, 0xB8, 0x2E, "1/256+0.7"),
        (0x4D, 0xB8, 0x2C, "1/256+0.3"),
        (0x50, 0x40, 0x20, "1/256"),
        (0x51, 0x40, 0x20, "1/256-0.1 (clamped -> 1/256)"),
        (0x53, 0x40, 0x20, "1/512+0.7 (clamped -> 1/256)"),
        (0x57, 0x40, 0x20, "1/512+0.3 (clamped -> 1/256)"),
        (0x5A, 0x40, 0x20, "1/512     (clamped -> 1/256)"),
        (0xFF, 0x40, 0x20, "OFF/0xFF  (defensive clamp)"),
    ]
    for pwr, exp41, exp42, label in key_checks:
        got41, got42, _ = run_x5s_m0(beta_x5s, 0x0800A2A2, 0x0800A288, pwr, is_multi=False)
        assert (got41, got42) == (exp41, exp42)
        print(f"    M pwr=0x{pwr:02x} ({label:28s}) -> frame[0x41]=0x{got41:02x}, frame[0x42]=0x{got42:02x}  OK")

    # 2b. Multi mode (0x0800A25E -> 0x0800A288) for 0..90
    for pwr in range(91):
        b41_new, b42_new, ram_new = run_x5s_m0(beta_x5s, 0x0800A25E, 0x0800A288, pwr, is_multi=True)
        assert ram_new[0x013b] == pwr
        if pwr <= 0x50:
            b41_old, b42_old, _ = run_x5s_m0(v15_x5s, 0x0800A25E, 0x0800A288, pwr, is_multi=True)
            assert (b41_new, b42_new) == (b41_old, b42_old)
        else:
            assert (b41_new, b42_new) == (0x40, 0x20)

    print("  PASS: All 256 M-mode + 91 Multi-mode vectors executed on real Cortex-M0+ machine code, 0 errors!")
    print("\nALL VERIFICATION SUITES PASSED!")


if __name__ == "__main__":
    main()
