#!/usr/bin/env python3
"""
Verification Suite for `beta/v2.X_sony/iT32_V1.18.bin` (v2.X + X5-S P6 + 1/512 anti-reboot clamp).
  Suite 1: Integrity, Isolation & Dead-Space Audit
  Suite 2: Cortex-M0+ Thumb-1 Machine-Code Emulation (512 vectors across both clamp paths)
  Suite 3: X5-S P6 Integrity & Auto-Upgrade Checksum Check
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
OUT_BIN = os.path.join(ROOT, "beta", "v2.X_sony", "iT32_V1.18.bin")

STOCK_SHA256 = "34667d1b2b9dabad7b368cd8c711ad56520b327eddf34e76273cef9985705dc2"
STOCK_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V2X_BODY_MD5 = "03b4ff7cb676dc97ef3adbe8fa318244"
P6_SHA256 = "a61cd52d9f9f72bb91283e826bff2eeea321b92bc533dc7867982e425c8a0f3b"

DEAD_START = 0x08005CA2
DEAD_END = 0x08005CD4
VA_STUB_R1 = 0x08005CA2
VA_STUB_R0 = 0x08005CAE
VA_HOOK_MI = 0x08009A3A
VA_HOOK_EXT = 0x0800A256


def reconstruct_p6(stock: bytes, patch: bytes) -> bytes:
    ctrl_len, diff_len, out_size = struct.unpack_from("<QQQ", patch, 8)
    assert out_size == TOTAL_SIZE
    mid = 32 + ctrl_len
    end = mid + diff_len
    dec = bz2.BZ2Decompressor()
    delta = dec.decompress(patch[mid:end], max_length=TOTAL_SIZE + 1)
    assert dec.eof and not dec.unused_data and len(delta) == TOTAL_SIZE
    p6 = bytes((a + b) & 0xFF for a, b in zip(stock, delta))
    assert hashlib.sha256(p6).hexdigest() == P6_SHA256
    return p6


def x5s_checksum(img: bytes) -> int:
    return sum(img[X5S_START:X5S_END]) & 0xFFFFFFFF


def find_bl_callers(x5s: bytes, target_range: tuple[int, int]) -> list[tuple[int, int]]:
    hits = []
    for off in range(0, len(x5s) - 4, 2):
        h1, h2 = struct.unpack_from("<HH", x5s, off)
        if (h1 & 0xF800) == 0xF000 and (h2 & 0xD000) == 0xD000:
            s = (h1 >> 10) & 1
            j1 = (h2 >> 13) & 1
            j2 = (h2 >> 11) & 1
            i1 = (~(j1 ^ s)) & 1
            i2 = (~(j2 ^ s)) & 1
            imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
            if s:
                imm -= 1 << 25
            tgt = X5S_BASE + off + 4 + imm
            if target_range[0] <= tgt < target_range[1]:
                hits.append((X5S_BASE + off, tgt))
    return hits


class MiniM0:
    """Minimal ARMv6-M Thumb-1 emulator for X5-S power encoding snippets."""

    def __init__(self, x5s: bytes):
        self.x5s = x5s
        self.md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        self.r = [0] * 16  # r13=sp, r14=lr, r15=pc
        self.mem: dict[int, int] = {}
        self.n = self.z = self.c = self.v = 0

    def _u32(self, x: int) -> int:
        return x & 0xFFFFFFFF

    def _set_nz(self, val: int) -> None:
        val &= 0xFFFFFFFF
        self.n = (val >> 31) & 1
        self.z = int(val == 0)

    def _sub_flags(self, a: int, b: int) -> int:
        a &= 0xFFFFFFFF
        b &= 0xFFFFFFFF
        res = (a - b) & 0xFFFFFFFF
        self._set_nz(res)
        self.c = int(a >= b)
        self.v = int((((a ^ b) & (a ^ res)) >> 31) & 1)
        return res

    def _add_flags(self, a: int, b: int) -> int:
        a &= 0xFFFFFFFF
        b &= 0xFFFFFFFF
        full = a + b
        res = full & 0xFFFFFFFF
        self._set_nz(res)
        self.c = int(full > 0xFFFFFFFF)
        self.v = int((((~(a ^ b)) & (a ^ res)) >> 31) & 1)
        return res

    def read_u8(self, addr: int) -> int:
        return self.mem.get(addr, 0)

    def write_u8(self, addr: int, val: int) -> None:
        self.mem[addr] = val & 0xFF

    def _reg_idx(self, s: str) -> int:
        s = s.strip()
        if s == "sp":
            return 13
        if s == "lr":
            return 14
        if s == "pc":
            return 15
        assert s.startswith("r"), f"Bad reg: {s}"
        return int(s[1:])

    def _parse_mem(self, op: str) -> int:
        inner = op.strip()[1:-1]
        parts = [p.strip() for p in inner.split(",")]
        base = self.r[self._reg_idx(parts[0])]
        if len(parts) == 1:
            return base
        off_tok = parts[1]
        if off_tok.startswith("#"):
            return self._u32(base + int(off_tok[1:], 0))
        return self._u32(base + self.r[self._reg_idx(off_tok)])

    def run(self, start_va: int, end_va: int, max_steps: int = 128) -> None:
        pc = start_va
        for _ in range(max_steps):
            if pc == end_va:
                return
            off = pc - X5S_BASE
            ins = next(self.md.disasm(self.x5s[off : off + 4], pc))
            mnem = ins.mnemonic
            ops = [p.strip() for p in ins.op_str.split(",")] if ins.op_str else []
            next_pc = pc + ins.size

            if mnem == "ldr":
                d = self._reg_idx(ops[0])
                mem_op = ",".join(ops[1:]).strip()
                if mem_op.startswith("[pc,"):
                    imm = int(mem_op.split("#")[1].split("]")[0], 0)
                    lit_va = ((pc + 4) & ~3) + imm
                    lit_off = lit_va - X5S_BASE
                    self.r[d] = struct.unpack_from("<I", self.x5s, lit_off)[0]
                else:
                    raise AssertionError(f"Unsupported ldr at {pc:#x}: {ins.op_str}")
            elif mnem == "ldrb":
                d = self._reg_idx(ops[0])
                addr = self._parse_mem(",".join(ops[1:]))
                self.r[d] = self.read_u8(addr)
            elif mnem == "strb":
                s = self._reg_idx(ops[0])
                addr = self._parse_mem(",".join(ops[1:]))
                self.write_u8(addr, self.r[s])
            elif mnem == "movs":
                d = self._reg_idx(ops[0])
                v = int(ops[1][1:], 0) if ops[1].startswith("#") else self.r[self._reg_idx(ops[1])]
                self.r[d] = self._u32(v)
                self._set_nz(self.r[d])
            elif mnem == "adds":
                if len(ops) == 3:
                    d = self._reg_idx(ops[0])
                    a = self.r[self._reg_idx(ops[1])]
                    b = int(ops[2][1:], 0) if ops[2].startswith("#") else self.r[self._reg_idx(ops[2])]
                else:
                    d = self._reg_idx(ops[0])
                    a = self.r[d]
                    b = int(ops[1][1:], 0) if ops[1].startswith("#") else self.r[self._reg_idx(ops[1])]
                self.r[d] = self._add_flags(a, b)
            elif mnem == "subs":
                if len(ops) == 3:
                    d = self._reg_idx(ops[0])
                    a = self.r[self._reg_idx(ops[1])]
                    b = int(ops[2][1:], 0) if ops[2].startswith("#") else self.r[self._reg_idx(ops[2])]
                else:
                    d = self._reg_idx(ops[0])
                    a = self.r[d]
                    b = int(ops[1][1:], 0) if ops[1].startswith("#") else self.r[self._reg_idx(ops[1])]
                self.r[d] = self._sub_flags(a, b)
            elif mnem == "muls":
                d = self._reg_idx(ops[0])
                a = self.r[self._reg_idx(ops[1])]
                b = self.r[self._reg_idx(ops[2])]
                self.r[d] = self._u32(a * b)
                self._set_nz(self.r[d])
            elif mnem == "lsls":
                d = self._reg_idx(ops[0])
                a = self.r[self._reg_idx(ops[1])]
                sh = int(ops[2][1:], 0)
                if sh > 0:
                    self.c = (a >> (32 - sh)) & 1 if sh <= 32 else 0
                    res = self._u32(a << sh)
                else:
                    res = self._u32(a)
                self.r[d] = res
                self._set_nz(res)
            elif mnem == "lsrs":
                d = self._reg_idx(ops[0])
                a = self.r[self._reg_idx(ops[1])]
                sh = int(ops[2][1:], 0)
                self.c = (a >> (sh - 1)) & 1 if 1 <= sh <= 32 else 0
                res = self._u32(a >> sh)
                self.r[d] = res
                self._set_nz(res)
            elif mnem == "orrs":
                d = self._reg_idx(ops[0])
                a = self.r[d]
                b = self.r[self._reg_idx(ops[1])]
                self.r[d] = self._u32(a | b)
                self._set_nz(self.r[d])
            elif mnem == "cmp":
                a = self.r[self._reg_idx(ops[0])]
                b = int(ops[1][1:], 0) if ops[1].startswith("#") else self.r[self._reg_idx(ops[1])]
                self._sub_flags(a, b)
            elif mnem == "b":
                next_pc = int(ops[0][1:], 0)
            elif mnem == "blo":
                if self.c == 0:
                    next_pc = int(ops[0][1:], 0)
            elif mnem == "bls":
                if self.c == 0 or self.z == 1:
                    next_pc = int(ops[0][1:], 0)
            elif mnem == "bl":
                self.r[14] = (pc + ins.size) | 1
                next_pc = int(ops[0][1:], 0)
            elif mnem == "bx":
                next_pc = self.r[self._reg_idx(ops[0])] & ~1
            else:
                raise AssertionError(f"Unsupported instruction at {pc:#x}: {mnem} {ins.op_str}")
            pc = next_pc
        raise AssertionError(f"Exceeded max_steps at pc={pc:#x}")


def emulate_path1(x5s: bytes, pwr: int) -> tuple[int, int]:
    """Emulate docked MI status frame encoding 0x08009A36..0x08009A5E."""
    cpu = MiniM0(x5s)
    r4 = 0x20000100
    r3 = 0x20000424
    cpu.r[4] = r4
    cpu.r[3] = r3
    cpu.r[5] = 0x55555555
    cpu.r[6] = 0x66666666
    cpu.r[7] = 0x77777777
    cpu.r[13] = 0x20000F00
    cpu.r[14] = 0xDEADBEEF
    cpu.write_u8(r4 + 0x12, 0x00)
    cpu.write_u8(0x20000135, pwr)
    cpu.run(0x08009A36, 0x08009A5E)
    assert cpu.read_u8(0x20000135) == pwr, f"RAM corrupted for pwr={pwr:#x}"
    assert cpu.r[3] == r3 and cpu.r[4] == r4
    assert cpu.r[5] == 0x55555555 and cpu.r[6] == 0x66666666 and cpu.r[7] == 0x77777777
    assert cpu.r[13] == 0x20000F00
    return cpu.read_u8(r3 + 0x1D), cpu.read_u8(r3 + 0x1E)


def emulate_path2(x5s: bytes, pwr: int) -> int:
    """Emulate ExtFl/BF extended protocol encoding 0x0800A254..0x0800A26E."""
    cpu = MiniM0(x5s)
    cpu.r[4] = 0x44444444
    cpu.r[5] = 0x00000000
    cpu.r[6] = 0x66666666
    cpu.r[7] = 0x77777777
    cpu.r[13] = 0x20000F00
    cpu.r[14] = 0xDEADBEEF
    cpu.write_u8(0x20000135, pwr)
    cpu.run(0x0800A254, 0x0800A26E)
    assert cpu.read_u8(0x20000135) == pwr, f"RAM corrupted for pwr={pwr:#x}"
    assert cpu.r[4] == 0x44444444 and cpu.r[5] == 0
    assert cpu.r[6] == 0x66666666 and cpu.r[7] == 0x77777777
    assert cpu.r[13] == 0x20000F00
    return cpu.r[2]


def main() -> None:
    with open(STOCK_BIN, "rb") as f:
        stock = f.read()
    with open(V2X_BIN, "rb") as f:
        v2x = f.read()
    with open(P6_BSDIFF, "rb") as f:
        patch = f.read()
    with open(OUT_BIN, "rb") as f:
        out = f.read()

    p6 = reconstruct_p6(stock, patch)
    x5s_p6 = p6[X5S_START:X5S_END]
    x5s_out = out[X5S_START:X5S_END]

    # --- Suite 1: Integrity, Isolation & Dead-Space Audit ---
    assert len(stock) == TOTAL_SIZE and hashlib.sha256(stock).hexdigest() == STOCK_SHA256
    assert hashlib.md5(stock[:BODY_SIZE]).hexdigest() == STOCK_BODY_MD5
    assert len(v2x) == TOTAL_SIZE and hashlib.md5(v2x[:BODY_SIZE]).hexdigest() == V2X_BODY_MD5
    assert len(out) == TOTAL_SIZE
    assert hashlib.md5(out[:BODY_SIZE]).digest() == out[BODY_SIZE : BODY_SIZE + 16], "Body MD5 mismatch"
    assert out[BODY_SIZE + 16 :] == stock[BODY_SIZE + 16 :], "META footer modified"

    # Zero diff outside X5S vs v2.X
    assert out[:X5S_START] == v2x[:X5S_START], "Pre-X5S region differs from v2.X!"
    assert out[X5S_END:BODY_SIZE] == v2x[X5S_END:BODY_SIZE], "Post-X5S region differs from v2.X!"

    # Exact 32 B diff inside X5S vs P6
    diffs = [X5S_BASE + i for i in range(X5S_END - X5S_START) if x5s_p6[i] != x5s_out[i]]
    expected_set = (
        set(range(VA_STUB_R1, VA_STUB_R1 + 12))
        | set(range(VA_STUB_R0, VA_STUB_R0 + 12))
        | set(range(VA_HOOK_MI, VA_HOOK_MI + 4))
        | set(range(VA_HOOK_EXT, VA_HOOK_EXT + 4))
    )
    assert set(diffs) == expected_set, f"Unexpected X5S diffs vs P6: {[hex(x) for x in set(diffs) ^ expected_set]}"
    assert len(diffs) == 32, f"Expected 32 diff bytes vs P6, got {len(diffs)}"

    # Dead-space audit: 0 external refs in P6, exactly 2 BL hooks in out
    assert find_bl_callers(x5s_p6, (DEAD_START, DEAD_END)) == [], "Unexpected BL into dead range in P6!"
    word_refs_p6 = [
        X5S_BASE + off
        for off in range(0, len(x5s_p6) - 4, 2)
        if DEAD_START - 2 <= (struct.unpack_from("<I", x5s_p6, off)[0] & ~1) < DEAD_END
    ]
    assert word_refs_p6 == [], f"Unexpected 32-bit word refs into dead range in P6: {[hex(x) for x in word_refs_p6]}"

    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    ext_branches_p6 = []
    for ins in md.disasm(x5s_p6, X5S_BASE):
        if ins.mnemonic.startswith("b") and ins.op_str.startswith("#"):
            try:
                tgt = int(ins.op_str[1:], 0)
            except ValueError:
                continue
            if DEAD_START <= tgt < DEAD_END and not (DEAD_START <= ins.address < DEAD_END):
                ext_branches_p6.append((ins.address, tgt))
    assert ext_branches_p6 == [], f"Unexpected branches into dead range in P6: {ext_branches_p6}"

    bl_out = find_bl_callers(x5s_out, (DEAD_START, DEAD_END))
    assert bl_out == [(VA_HOOK_MI, VA_STUB_R1), (VA_HOOK_EXT, VA_STUB_R0)], f"Unexpected BL hooks in out: {bl_out}"
    print("[PASS] Suite 1: Integrity, Isolation & Dead-Space Audit (0 B non-X5S diff, exact 32 B X5S patch)")

    # --- Suite 2: Cortex-M0+ Thumb-1 Emulation (512 vectors) ---
    for pwr in range(256):
        got_p1 = emulate_path1(x5s_out, pwr)
        ref_p1 = emulate_path1(x5s_p6, min(pwr, 0x50))
        assert got_p1 == ref_p1, f"Path1 mismatch pwr={pwr:#x}: got={got_p1}, ref={ref_p1}"
        if pwr > 0x50:
            assert got_p1 == (0x40, 0x20), f"Path1 clamp mismatch pwr={pwr:#x}: got={got_p1}"

        got_p2 = emulate_path2(x5s_out, pwr)
        ref_p2 = emulate_path2(x5s_p6, min(pwr, 0x50))
        assert got_p2 == ref_p2, f"Path2 mismatch pwr={pwr:#x}: got={got_p2:#x}, ref={ref_p2:#x}"
        if pwr > 0x50:
            assert got_p2 == 0x0040, f"Path2 clamp mismatch pwr={pwr:#x}: got={got_p2:#x}"

    # Verify explicit 1/512, 1/512+0.3, 1/512+0.7, 1/256 spots
    for pwr in (0x50, 0x51, 0x53, 0x57, 0x5A):
        assert emulate_path1(x5s_out, pwr) == (0x40, 0x20)
        assert emulate_path2(x5s_out, pwr) == 0x0040
    print("[PASS] Suite 2: Cortex-M0+ Thumb-1 Emulation (512/512 vectors passed; 0x51..0xFF -> 1/256)")

    # --- Suite 3: X5-S P6 Integrity & Auto-Upgrade Checksum Check ---
    assert b"X5-S P6    " in x5s_out, "Missing X5-S P6 version string!"
    standalone_callers_p6 = find_bl_callers(x5s_p6, (0x0800A014, 0x0800A016))
    standalone_callers_out = find_bl_callers(x5s_out, (0x0800A014, 0x0800A016))
    assert len(standalone_callers_out) == 14, f"Expected 14 is_standalone callers, got {len(standalone_callers_out)}"
    assert standalone_callers_out == standalone_callers_p6

    cs_stock = x5s_checksum(stock)
    cs_v2x = x5s_checksum(v2x)
    cs_p6 = x5s_checksum(p6)
    cs_out = x5s_checksum(out)
    assert cs_out != cs_stock and cs_out != cs_v2x, "X5S checksum did not change!"
    print(
        f"[PASS] Suite 3: X5-S P6 Integrity (14/14 is_standalone gates, 'X5-S P6    ' intact)\n"
        f"       X5S byte-sums: stock=0x{cs_stock:08x}, v2.X=0x{cs_v2x:08x}, P6=0x{cs_p6:08x}, v2.X_sony=0x{cs_out:08x}"
    )
    print("\nALL 3/3 SUITES PASSED.")


if __name__ == "__main__":
    main()
