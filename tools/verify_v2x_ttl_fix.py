#!/usr/bin/env python3
"""
Verification Suite for beta/v2.X/iT32_V1.18.bin (Canon Detached TTL Brightness Surge Fix)
  Suite 1: Integrity & Isolation (MD5s, boot SRAM ceiling 0x2001FF78, non-Canon X5 & X5C2 MCU2 0 B diff,
           X5C & X5C2 MCU1 checksums changed to trigger auto-update on dock).
  Suite 2: Cortex-M0+ Thumb-1 Emulation of X5C (`0x08006F14..0x08006F34`) & X5C2 (`0x08007038..0x08007058`):
           - `[0x20000110] == 1` (modern Canon Gr): no double subtraction across +3.0/+1.0/0.0/-1.0/-3.0 & grp 0..4.
           - `[0x20000110] == 0` (legacy body): preserves `(clamp(metered,0x30,0xD8) - grp_fec - [0x2000014E]) & 0xFF`.
  Suite 3: Cortex-M4 Emulation of iT32 RX `STUB_RX_CMD_BB` (`0x0802690A -> 0x080A6B00`) + `STUB_RX_FEC_FIX` (`0x08025EF4 -> 0x080A6B80`):
           - Sequence A: `0xBB (+3.0/+1.0/-1.0/-3.0)` -> `0xB1(0)` keeps `SRAM_RX_CAM_FEC` -> `STUB_RX_FEC_FIX` returns exact 1x payload.
           - Sequence B: `0xBB (+1.0)` -> `0xB1(0)` -> manual local tweak to `+2.0` -> returns `0x90 - 8 = 0x88`.
           - Sequence C: `0xB1(1)` / `0xB1(2)` clears `SRAM_RX_CAM_FEC` to `0`.
           - Sequence D: other cmds (`0xB9`, `0xBC`, `0xD3`) return `cmd - 0xB0` cleanly and leave `SRAM_RX_CAM_FEC` untouched.
  Suite 4: Regression check vs `beta/v2.0_shoot`: key Stage 7 hooks and `STUB_RX_FEC_FIX` untouched.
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

from verify_v192_x5c_ttl_fix import MiniArm, CANON_FEC_TBL, NON_CANON_FEC_TBL

ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
V191_BIN = os.path.join(ROOT, "releases", "v1.9.1", "iT32_V1.18.bin")
V20S_BIN = os.path.join(ROOT, "beta", "v2.0_shoot", "iT32_V1.18.bin")
V2X_BIN = os.path.join(ROOT, "beta", "v2.X", "iT32_V1.18.bin")

FLASH_BASE = 0x0800C000
X5_BASE = 0x08002000
BODY_SIZE = 0x0E1000
SRAM_RX_CAM_FEC = 0x2001FE82


def test_suite1_integrity():
    orig = open(ORIG_BIN, "rb").read()
    v191 = open(V191_BIN, "rb").read()
    v20s = open(V20S_BIN, "rb").read()
    v2x = open(V2X_BIN, "rb").read()

    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == "fb7063e25ebc0803b3a3d6edc4afcdf6"
    assert hashlib.md5(v191[:BODY_SIZE]).hexdigest() == "c6ad5a755e36feaaecb765eae7bdf7d9"
    assert hashlib.md5(v20s[:BODY_SIZE]).hexdigest() == "a1f8c27732a056f29910880ef84254ec"
    assert hashlib.md5(v20s).hexdigest() == "d9a89c0ff1ba27b0956d4ed4f4905f92"

    assert len(v2x) == 921640
    assert hashlib.md5(v2x[:BODY_SIZE]).digest() == v2x[BODY_SIZE:BODY_SIZE + 16]
    assert v2x[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:]

    # Boot SRAM ceiling unchanged
    assert struct.unpack_from("<I", v2x, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78

    # Vector table & IGBT LUTs untouched vs v2.0_shoot
    assert v2x[:0x280] == v20s[:0x280]
    assert v2x[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == v20s[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]

    # Non-Canon X5 sub-firmwares & X5C2 MCU2 0 B diff vs v2.0_shoot
    assert v2x[0x0A0000:0x0B8000] == v20s[0x0A0000:0x0B8000]  # X5N, X5O, X5F
    assert v2x[0x0C1000:0x0D3000] == v20s[0x0C1000:0x0D3000]  # X5S, X5L
    assert v2x[0x0DC800:0x0E1000] == v20s[0x0DC800:0x0E1000]  # X5C2 MCU2

    # X5C and X5C2 MCU1 checksums changed (triggers auto-update on dock)
    x5c_old = sum(v20s[0x0B8000:0x0C1000]) & 0xFFFFFFFF
    x5c_new = sum(v2x[0x0B8000:0x0C1000]) & 0xFFFFFFFF
    x5c2_old = sum(v20s[0x0D3000:0x0DC800]) & 0xFFFFFFFF
    x5c2_new = sum(v2x[0x0D3000:0x0DC800]) & 0xFFFFFFFF
    assert x5c_new != x5c_old, "X5C checksum did not change!"
    assert x5c2_new != x5c2_old, "X5C2 checksum did not change!"

    print(
        f"[PASS] Suite 1: Integrity & Isolation "
        f"(X5C 0x{x5c_old:08x}->0x{x5c_new:08x}, X5C2 0x{x5c2_old:08x}->0x{x5c2_new:08x})"
    )


def test_suite2_x5_fec_guard_sim():
    v2x = open(V2X_BIN, "rb").read()
    fecs = [0x18, 0x08, 0x00, 0xF8, 0xE8]  # +3.0, +1.0, 0.0, -1.0, -3.0
    metereds = [0x20, 0x30, 0x80, 0x90, 0xD8, 0xF0]  # includes below/above clamp [0x30..0xD8]

    for name, off, size, start_va, rf_va, ngrp in [
        ("X5C",  0x0B8000, 0x9000, 0x08006F14, 0x0800630C, 5),
        ("X5C2", 0x0D3000, 0x9800, 0x08007038, 0x08006430, 4),
    ]:
        img = v2x[off:off + size]
        cases = 0
        for flag_110 in (1, 0):
            for grp in range(ngrp):
                for fec in fecs:
                    for metered in metereds:
                        for global_fec in (0x00, 0x05):
                            emu = MiniArm(img, X5_BASE)
                            captured = {}

                            def on_rf(e):
                                captured["r0"] = e.regs[0]
                                captured["r1"] = e.regs[1]
                                captured["r2"] = e.regs[2]
                                # Jump straight to caller return sentinel
                                return 0xDEADBEE0

                            emu.hooks[rf_va] = on_rf
                            emu.write8(0x20000110, flag_110)
                            emu.write8(0x2000014E, global_fec)
                            emu.write8(0x20000188 + grp, metered)
                            emu.write8(0x2000017C + grp, fec)
                            emu.regs[4] = grp
                            emu.regs[6] = 0x20000188
                            emu.regs[7] = 0x2000017C
                            emu.run(start_va)

                            clamped = min(max(metered, 0x30), 0xD8)
                            if flag_110 != 0:
                                exp = (clamped - global_fec) & 0xFF
                            else:
                                exp = (clamped - fec - global_fec) & 0xFF
                            assert captured["r0"] == grp and captured["r1"] == 0xB9, (
                                f"{name}: bad cmd r0={captured['r0']} r1={captured['r1']}"
                            )
                            assert captured["r2"] == exp, (
                                f"{name} flag={flag_110} grp={grp} fec=0x{fec:02x} "
                                f"metered=0x{metered:02x} gfec=0x{global_fec:02x}: "
                                f"got 0x{captured['r2']:02x}, expected 0x{exp:02x}"
                            )
                            cases += 1
        print(f"[PASS] Suite 2 ({name}): {cases} Cortex-M0+ Thumb-1 FEC guard cases passed")


def test_suite3_it32_rx_sim():
    v2x = open(V2X_BIN, "rb").read()
    img = v2x[:0x0E1000]

    def run_cmd_bb_entry(emu: MiniArm, cmd: int, val: int):
        """Executes `bl STUB_RX_CMD_BB` from 0x0802690A."""
        hit_exit = {}

        def on_f00(e):
            hit_exit["kind"] = "ignore_f00"
            return 0xDEADBEE0

        def on_f04(e):
            hit_exit["kind"] = "handled_f04"
            return 0xDEADBEE0

        emu.hooks[0x08026F00] = on_f00
        emu.hooks[0x08026F04] = on_f04
        emu.regs[1] = cmd
        emu.regs[2] = val
        emu.regs[4] = 0x20000828
        emu.run(0x080A6B00)
        return hit_exit.get("kind", "returned")

    def run_fec_fix(emu: MiniArm, disp_fec: int, payload: int, sys_mode: int = 4) -> int:
        """Executes `STUB_RX_FEC_FIX @ 0x080A6B80` (which ends with `pop {r4, r5, r6, pc}`)."""
        sp = 0x200009E0
        emu.write32(sp + 0, 0x11111111)   # r4
        emu.write32(sp + 4, 0x22222222)   # r5
        emu.write32(sp + 8, 0x33333333)   # r6
        emu.write32(sp + 12, 0xDEADBEE1)  # pc -> SENTINEL
        emu.write8(0x20000828, sys_mode)
        emu.regs[0] = disp_fec & 0xFF
        emu.regs[4] = payload & 0xFF
        emu.run(0x080A6B80, sp=sp)
        return emu.regs[0]

    def init_emu(tbl=CANON_FEC_TBL):
        emu = MiniArm(img, FLASH_BASE)
        for i, b in enumerate(tbl):
            emu.write8(0x200000DE + i, b)
        return emu

    # Sequence A: 0xBB -> 0xB1(0) keeps SRAM_RX_CAM_FEC -> STUB_RX_FEC_FIX returns exact 1x payload
    for tbl_name, tbl in (("Canon", CANON_FEC_TBL), ("NonCanon", NON_CANON_FEC_TBL)):
        for fec in (0x18, 0x08, 0x00, 0xF8, 0xE8):
            emu = init_emu(tbl)
            assert run_cmd_bb_entry(emu, 0xBB, fec) == "handled_f04"
            assert emu.read8(SRAM_RX_CAM_FEC) == fec
            assert emu.read8(0x20000828 + 0x1B) == 1
            # Pre-flash / trigger 0xB1(0) must NOT wipe SRAM_RX_CAM_FEC
            assert run_cmd_bb_entry(emu, 0xB1, 0) == "returned"
            assert emu.regs[0] == 1
            assert emu.read8(SRAM_RX_CAM_FEC) == fec, f"{tbl_name} fec=0x{fec:02x}: 0xB1(0) wiped SRAM_RX_CAM_FEC!"
            out = run_fec_fix(emu, fec, 0x90, sys_mode=4)
            assert out == 0x90, f"{tbl_name} fec=0x{fec:02x}: got 0x{out:02x}, expected 0x90"

    # Sequence B: manual local tweak on top of camera FEC (+1.0 cam -> +2.0 local disp => 0x90 - 8 = 0x88)
    emu = init_emu(CANON_FEC_TBL)
    assert run_cmd_bb_entry(emu, 0xBB, 0x08) == "handled_f04"
    assert run_cmd_bb_entry(emu, 0xB1, 0) == "returned"
    assert emu.read8(SRAM_RX_CAM_FEC) == 0x08
    out = run_fec_fix(emu, 0x10, 0x90, sys_mode=4)
    assert out == 0x88, f"Sequence B: got 0x{out:02x}, expected 0x88"

    # Sequence C: mode switch away from TTL (`0xB1(1)` / `0xB1(2)`) clears SRAM_RX_CAM_FEC
    for mode_val in (1, 2):
        emu = init_emu(CANON_FEC_TBL)
        emu.write8(SRAM_RX_CAM_FEC, 0x18)
        assert run_cmd_bb_entry(emu, 0xB1, mode_val) == "returned"
        assert emu.regs[0] == 1
        assert emu.read8(SRAM_RX_CAM_FEC) == 0, f"0xB1({mode_val}) did not clear SRAM_RX_CAM_FEC!"

    # Sequence D: other commands return `cmd - 0xB0` cleanly and leave SRAM_RX_CAM_FEC untouched
    for cmd in (0xB9, 0xBC, 0xD3):
        emu = init_emu(CANON_FEC_TBL)
        emu.write8(SRAM_RX_CAM_FEC, 0x13)
        assert run_cmd_bb_entry(emu, cmd, 0x42) == "returned"
        assert emu.regs[0] == (cmd - 0xB0)
        assert emu.read8(SRAM_RX_CAM_FEC) == 0x13

    # Sequence E: invalid 0xBB ignored cleanly
    emu = init_emu(CANON_FEC_TBL)
    emu.write8(SRAM_RX_CAM_FEC, 0x08)
    assert run_cmd_bb_entry(emu, 0xBB, 0x55) == "ignore_f00"
    assert emu.read8(SRAM_RX_CAM_FEC) == 0x08

    print("[PASS] Suite 3: Cortex-M4 RX STUB_RX_CMD_BB + STUB_RX_FEC_FIX Sequences A–E passed")


def test_suite4_regression_vs_v20s():
    v20s = open(V20S_BIN, "rb").read()
    v2x = open(V2X_BIN, "rb").read()

    # Key v2.0_shoot hook sites & Stage 1 residual FEC stub untouched
    for label, va, size in [
        ("STUB_POLL_SHOOT_GATE hook 0x0802746A", 0x0802746A, 4),
        ("STUB_SHUTTER_C0 hook 0x0802988E",      0x0802988E, 4),
        ("STUB_SHUTTER_BC hook 0x08029C6E",      0x08029C6E, 4),
        ("STUB_DRAWER_BUILD_SHOOT hook 0x080AA7C2", 0x080AA7C2, 4),
        ("CANON_FEC_TBL 0x080A6B60",             0x080A6B60, 0x20),
        ("STUB_RX_FEC_FIX 0x080A6B80",           0x080A6B80, 0x40),
        ("RX dispatcher hook 0x0802690A",        0x0802690A, 4),
    ]:
        off = va - FLASH_BASE
        assert v2x[off:off + size] == v20s[off:off + size], f"Regression diff at {label}!"

    # Ensure total iT32 main FW diff vs v2.0_shoot is strictly inside allowed v2.X ranges
    allowed_ranges = [
        (0x080A6B00, 0x080A6B60),  # STUB_RX_CMD_BB rebuild
        (0x080A2BC0, 0x080A30A0),  # dead v1.8 VA_HELPER_DRAWER_BUILD erased to 0xFF
        (0x080AB340, 0x080AB380),  # HELPER_GET_SCROLL_CHILD
        (0x080A7302, 0x080A7308),  # HELPER_SYNC_SOLO_BTN read patch
        (0x080A9782, 0x080A9788),  # HELPER_SYNC_UNDO_BTN read patch
        (0x080A7A80, 0x080A7A86),  # NOP write 0x2001FF00
        (0x080A7D88, 0x080A7D8E),  # NOP clear 0x2001FF00
        (0x080A7DB8, 0x080A7DBE),  # NOP clear 0x2001FF00
        (0x080A9E84, 0x080A9E8A),  # NOP write 0x2001FF04
        (0x080A9B8A, 0x080A9B90),  # NOP clear 0x2001FF04
        (0x080A9D82, 0x080A9D88),  # NOP clear 0x2001FF04
    ]
    it32_diffs = [
        FLASH_BASE + i
        for i in range(0x0A0000)
        if v2x[i] != v20s[i]
    ]
    bad = [va for va in it32_diffs if not any(lo <= va < hi for lo, hi in allowed_ranges)]
    assert not bad, f"Unexpected iT32 diffs outside allowed v2.X ranges: {[hex(x) for x in bad[:10]]}"

    print(f"[PASS] Suite 4: Regression vs v2.0_shoot passed ({len(it32_diffs)} B changed strictly in allowed v2.X ranges)")


def make_suite5_emu(img: bytes, base_va: int):
    """Wrap MiniArm to also support `beq.w` and `ldr.w` used by stock v2.0 stubs."""
    class MiniArmEx(MiniArm):
        def run(self, start_va: int, sp: int = 0x20000A00, max_steps: int = 20000):
            SENTINEL = 0xDEADBEE0
            self.regs[13] = sp
            self.regs[14] = SENTINEL | 1
            pc = start_va & ~1
            for _ in range(max_steps):
                if pc == SENTINEL:
                    return
                if pc in self.hooks:
                    ret = self.hooks[pc](self)
                    pc = (self.regs[14] if ret is None else ret) & ~1
                    continue
                off = pc - self.base
                ins = next(self.md.disasm(self.img[off:off + 4], pc))
                m, op = ins.mnemonic, ins.op_str
                if m == "beq.w":
                    pc = (int(op.strip().lstrip("#"), 0) & ~1) if self.z == 1 else (pc + ins.size)
                    continue
                if m == "ldr.w":
                    dst, mem_op = [x.strip() for x in op.split(",", 1)]
                    parts = [x.strip() for x in mem_op.strip("[]").split(",")]
                    ridx = {"sp": 13, "lr": 14, "pc": 15, "ip": 12}.get(dst)
                    if ridx is None:
                        ridx = int(dst[1:])
                    if parts[0] == "pc":
                        addr = ((pc + 4) & ~3) + (int(parts[1].lstrip("#"), 0) if len(parts) > 1 else 0)
                    else:
                        bidx = {"sp": 13, "lr": 14, "pc": 15, "ip": 12}.get(parts[0])
                        if bidx is None:
                            bidx = int(parts[0][1:])
                        addr = self.regs[bidx] + (int(parts[1].lstrip("#"), 0) if len(parts) > 1 else 0)
                    self.regs[ridx] = self.read32(addr)
                    pc += ins.size
                    continue
                if m == "str":
                    src, mem_op = [x.strip() for x in op.split(",", 1)]
                    parts = [x.strip() for x in mem_op.strip("[]").split(",")]
                    sidx = int(src[1:])
                    bidx = int(parts[0][1:])
                    off_i = int(parts[1].lstrip("#"), 0) if len(parts) > 1 else 0
                    self.write32(self.regs[bidx] + off_i, self.regs[sidx])
                    pc += ins.size
                    continue
                # Step a single instruction using base MiniArm logic
                orig_hooks = self.hooks
                self.hooks = {}
                try:
                    # Execute 1 instruction by hooking next_pc? Better: handle directly via MiniArm for non-wide.
                    if m in ("push", "pop", "movs", "mov", "adds", "add", "subs", "sub", "cmp", "ldr", "ldrb", "strb", "b", "b.w", "bl", "bx", "nop"):
                        # Delegate single step via temporary stop isn't needed; re-run inline for these simple ops
                        pass
                finally:
                    self.hooks = orig_hooks
                def _r(s):
                    s = s.strip()
                    return {"sp": 13, "lr": 14, "pc": 15, "ip": 12, "sb": 9, "sl": 10, "fp": 11}.get(s) if s in ("sp","lr","pc","ip","sb","sl","fp") else int(s[1:])
                def _i(s):
                    return int(s.strip().lstrip("#"), 0)
                next_pc = pc + ins.size
                if m == "nop":
                    pass
                elif m == "push":
                    for r in reversed([_r(x) for x in op.strip("{}").split(",")]):
                        self.regs[13] -= 4
                        self.write32(self.regs[13], self.regs[r])
                elif m == "pop":
                    for r in [_r(x) for x in op.strip("{}").split(",")]:
                        val = self.read32(self.regs[13]); self.regs[13] += 4
                        if r == 15:
                            next_pc = val & ~1
                        else:
                            self.regs[r] = val
                elif m in ("movs", "mov"):
                    dst, src = [x.strip() for x in op.split(",")]
                    val = _i(src) if src.startswith("#") else self.regs[_r(src)]
                    self.regs[_r(dst)] = val & 0xFFFFFFFF
                    if m == "movs":
                        self.set_nz(val)
                elif m == "cmp":
                    a, b = [x.strip() for x in op.split(",")]
                    self.set_sub_flags(self.regs[_r(a)], _i(b) if b.startswith("#") else self.regs[_r(b)])
                elif m == "ldr":
                    dst, mem_op = [x.strip() for x in op.split(",", 1)]
                    parts = [x.strip() for x in mem_op.strip("[]").split(",")]
                    addr = (((pc + 4) & ~3) if parts[0] == "pc" else self.regs[_r(parts[0])]) + (_i(parts[1]) if len(parts) > 1 else 0)
                    self.regs[_r(dst)] = self.read32(addr)
                elif m in ("b", "b.w"):
                    next_pc = int(op.strip().lstrip("#"), 0) & ~1
                elif m == "bl":
                    self.regs[14] = (pc + ins.size) | 1
                    next_pc = int(op.strip().lstrip("#"), 0) & ~1
                elif m == "bx":
                    next_pc = self.regs[_r(op)] & ~1
                elif m.startswith("b") and len(m) == 3 and m[1:] in ("eq", "ne"):
                    if self.cond_ok(m[1:]):
                        next_pc = int(op.strip().lstrip("#"), 0) & ~1
                else:
                    raise RuntimeError(f"Unsupported insn @ 0x{pc:08x}: {m} {op}")
                pc = next_pc
            raise RuntimeError(f"Max steps exceeded at 0x{pc:08x}")
    return MiniArmEx(img, base_va)


def test_suite5_space_optimization():
    v2x = open(V2X_BIN, "rb").read()
    img = v2x[:0x0E1000]

    # 1. Verify 0x080A2AF4..0x080A309F is 1,452 B contiguous 0xFF and ZERO refs point into 0x080A2BC0..0x080A309F
    lo_gap = 0x080A2AF4 - FLASH_BASE
    hi_gap = 0x080A30A0 - FLASH_BASE
    assert hi_gap - lo_gap == 1452
    assert all(b == 0xFF for b in v2x[lo_gap:hi_gap]), "0x080A2AF4..0x080A309F is not all 0xFF!"

    dead_lo, dead_hi = 0x080A2BC0, 0x080A30A0
    for off in range(0, 0x0A0000 - 4, 2):
        hw1, hw2 = struct.unpack_from("<HH", v2x, off)
        if (hw1 & 0xF800) == 0xF000 and ((hw2 & 0xD000) == 0xD000 or (hw2 & 0xD000) == 0x9000):
            s = (hw1 >> 10) & 1; j1 = (hw2 >> 13) & 1; j2 = (hw2 >> 11) & 1
            i1 = (~(j1 ^ s)) & 1; i2 = (~(j2 ^ s)) & 1
            rel = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
            if s:
                rel -= (1 << 25)
            t = FLASH_BASE + off + 4 + rel
            assert not (dead_lo <= t < dead_hi), f"Branch from 0x{FLASH_BASE+off:08X} into dead block 0x{t:08X}!"
        val = struct.unpack_from("<I", v2x, off)[0] & ~1
        assert not (dead_lo <= val < dead_hi), f"Literal ref at 0x{FLASH_BASE+off:08X} into dead block 0x{val:08X}!"

    # 2. Verify no literal pool references remain to 0x2001FF00 or 0x2001FF04 inside iT32 code?
    #    (Old pools in place may still contain dead 0x2001FF00/04 words, so verify via live emulation.)
    #    Emulate HELPER_SYNC_SOLO_BTN (0x080A7300) and HELPER_SYNC_UNDO_BTN (0x080A9780) entry paths
    for label, entry_va, exp_idx, exp_child, after_valid_va in [
        ("SOLO_BTN", 0x080A7300, 5, 0x10005555, 0x080A7314),
        ("UNDO_BTN", 0x080A9780, 6, 0x10006666, 0x080A9794),
    ]:
        for case_name, scroll_ptr, scroll_valid, exp_r4 in [
            ("NULL",    0x00000000, 0, 0x00000000),
            ("INVALID", 0x10002000, 0, 0x00000000),
            ("VALID",   0x10002000, 1, exp_child),
        ]:
            emu = make_suite5_emu(img, FLASH_BASE)
            # Fill reclaimed SRAM 0x2001FF00..0x2001FF07 with 0xAA canary
            for a in range(0x2001FF00, 0x2001FF08):
                emu.write8(a, 0xAA)
            emu.write32(0x2001FEFC, scroll_ptr)
            seen = {"child_calls": 0, "after_valid": False, "valid_args": []}

            def on_is_valid(e, sv=scroll_valid, sp_val=scroll_ptr, ec=exp_child):
                seen["valid_args"].append(e.regs[0])
                if e.regs[0] == sp_val:
                    e.regs[0] = sv
                    return None
                if e.regs[0] == ec:
                    e.regs[0] = 1
                    seen["after_valid"] = True
                    return 0xDEADBEE0
                raise AssertionError(f"Unexpected lv_obj_is_valid arg: 0x{e.regs[0]:08x}")

            def on_get_child(e, ei=exp_idx, ec=exp_child, sp_val=scroll_ptr):
                assert e.regs[0] == sp_val and e.regs[1] == ei, (
                    f"{label} {case_name}: bad get_child args (0x{e.regs[0]:08x}, {e.regs[1]})"
                )
                seen["child_calls"] += 1
                e.regs[0] = ec
                return None

            # Stop early when NULL/INVALID jumps to function exit (pop {r4..r7, pc})
            emu.hooks[0x080A7402 if label == "SOLO_BTN" else 0x080A98A6] = lambda e: 0xDEADBEE0
            emu.hooks[0x0804E4B4] = on_is_valid
            emu.hooks[0x0804CBC0] = on_get_child
            emu.run(entry_va)

            assert emu.regs[4] == exp_r4, f"{label} {case_name}: r4=0x{emu.regs[4]:08x}, expected 0x{exp_r4:08x}"
            if case_name == "VALID":
                assert seen["child_calls"] == 1 and seen["after_valid"]
            else:
                assert seen["child_calls"] == 0
            # Canary untouched
            assert all(emu.read8(a) == 0xAA for a in range(0x2001FF00, 0x2001FF08)), (
                f"{label} {case_name}: reclaimed SRAM canary corrupted!"
            )

    # 3. Verify all 6 NOP'd write/clear sites leave 0x2001FF00..0x2001FF07 canary untouched
    nop6 = b"\x00\xbf\x00\xbf\x00\xbf"
    for va in (0x080A7A80, 0x080A7D88, 0x080A7DB8, 0x080A9E84, 0x080A9B8A, 0x080A9D82):
        off = va - FLASH_BASE
        assert v2x[off:off + 6] == nop6, f"Site 0x{va:08X} is not NOPx3!"

    # Execute STUB_BAR_PRE_CLR_V20 (0x080A7D80..0x080A7D8E) and STUB_BAR_CLR_FULL (0x080A9D80..0x080A9D88)
    for start_va, tail_va in [(0x080A7D80, 0x080A9D80), (0x080A9D80, 0x080A5200)]:
        emu = make_suite5_emu(img, FLASH_BASE)
        for a in range(0x2001FF00, 0x2001FF08):
            emu.write8(a, 0xAA)
        emu.write32(0x2001FEFC, 0x12345678)
        emu.hooks[tail_va] = lambda e: 0xDEADBEE0
        emu.run(start_va)
        assert all(emu.read8(a) == 0xAA for a in range(0x2001FF00, 0x2001FF08)), (
            f"Clear stub 0x{start_va:08X} corrupted reclaimed SRAM canary!"
        )
        if start_va == 0x080A7D80:
            assert emu.read32(0x2001FEFC) == 0, "SRAM_DRAWER_SCROLL was not cleared!"

    print("[PASS] Suite 5: Space optimization verified (1,452 B contiguous 0xFF + 8 B SRAM canary intact)")


def main():
    test_suite1_integrity()
    test_suite2_x5_fec_guard_sim()
    test_suite3_it32_rx_sim()
    test_suite4_regression_vs_v20s()
    test_suite5_space_optimization()
    print("ALL 5/5 VERIFICATION SUITES PASSED!")


if __name__ == "__main__":
    main()
