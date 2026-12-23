#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta Patcher — Stage 1: v1.9.2 (P0-1: Detached Canon TTL FEC Sync + Group A OFF Fix)
  Builds cleanly on top of read-only `releases/v1.9.1/iT32_V1.18.bin`
  and outputs ONLY to `beta/v1.9.2_x5c_ttl_fix/iT32_V1.18.bin`.

  Fixes delivered in v1.9.2:
    1) Detached Canon Group A OFF Fix (`X5C` & `X5C2` MCU1, 2 B each):
       - `X5C 0x08006240` (`beq #0x800624a` -> `nop`) & `X5C2 0x0800636C` (`beq #0x8006374` -> `nop`):
         Stops the periodic detached poll from forcibly rewriting `grp_mode[0]` from `2 (OFF)` back
         to `1 (M, 1/128)` every ~200 ms, which caused Group A OFF on the camera menu to crash/revert.
    2) Detached Canon Group TTL FEC Display Sync (`X5C`, `X5C2` MCU1, and `iT32` RX):
       - In `X5C 0x08006744` / `X5C2 0x08006868` (detached RF sync loop):
         * Loop 1 (`0x0800676A` / `0x0800688E`): on any `grp_mode[r4]` change, invalidate shadow byte
           `0x200001A5[5+r4] = 0xFE` so Loop 2 always pushes the current value after mode transitions.
         * Loop 2 (`0x0800677E` / `0x080068A2`): when `grp_mode[r4] == 0 (TTL)`, diff
           `0x2000017C[r4]` against shadow `0x200001A5[5+r4]`; if changed, send
           `rf_send(r4, 0xBB, fec)` (unused in stock Godox X slaves, so V480/AD600BM safely ignore it),
           update shadow byte, and wait stock delay (`0x1F4`).
       - In `iT32` RX command dispatcher (`0x0802690A` -> `STUB_RX_CMD_BB @ 0x080A6B00`):
         * When `cmd == 0xBB` (group already matched at `0x08026900..0x08026908`), look up `r2` in the
           19-byte Canon FEC table (`0x18..0xE8`). If valid at index `idx`, write brand-native
           `0x200000DE[idx]` to `0x20000B2C` (RX TTL FEC display RAM) and set `[0x20000828 + 0x1B] = 1`
           (UI refresh flag). Invalid bytes are safely ignored.
    3) Boot SRAM ceiling `0x0809D11C == 0x2001FF78`, 0 B extra SRAM, all non-Canon X5 sub-firmwares
       and `X5C2` MCU2 remain 100% UNCHANGED.
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")
SRC_V191_BIN = os.path.join(ROOT, "releases", "v1.9.1", "iT32_V1.18.bin")
OUT_DIR = os.path.join(ROOT, "beta", "v1.9.2_x5c_ttl_fix")
OUT_BIN = os.path.join(OUT_DIR, "iT32_V1.18.bin")
REPORT_PATH = os.path.join(OUT_DIR, "PATCH_REPORT.txt")

ORIG_BODY_MD5 = "fb7063e25ebc0803b3a3d6edc4afcdf6"
V191_BODY_MD5 = "c6ad5a755e36feaaecb765eae7bdf7d9"
V191_FULL_MD5 = "076769063d206d59a263041069512349"

FLASH_BASE = 0x0800C000
X5_FLASH_BASE = 0x08002000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

X5C_OFF, X5C_SIZE = 0x0B8000, 0x9000
X5C2_OFF, X5C2_MCU1_SIZE = 0x0D3000, 0x9800

# Free Flash allocations
VA_IT32_RX_CMD_BB = 0x080A6B00
VA_IT32_CANON_FEC_TBL = 0x080A6B60  # 19 bytes (+0xFF pad)
VA_IT32_RX_FEC_FIX = 0x080A6B80     # Differential residual FEC stub (hooks 0x08025EF4)
SRAM_RX_CAM_FEC = 0x2001FE82        # 1 B isolated camera-synced Canon FEC byte (inside boot-cleared region)

X5C_STUB_MODE_INV = 0x0800ABA0
X5C_STUB_TTL_SYNC = 0x0800ABC0
X5C2_STUB_MODE_INV = 0x0800B090
X5C2_STUB_TTL_SYNC = 0x0800B0B0

# Canon 19-step FEC table (+3.0 .. 0.0 .. -3.0 EV, matches 0x08055996..0x080559FA)
CANON_FEC_TBL = bytes([
    0x18, 0x15, 0x13, 0x10, 0x0D, 0x0B, 0x08, 0x05, 0x03,
    0x00,
    0xFD, 0xFB, 0xF8, 0xF5, 0xF3, 0xF0, 0xED, 0xEB, 0xE8,
])
assert len(CANON_FEC_TBL) == 19

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)


def enc_t32_bl(from_addr: int, to_addr: int) -> bytes:
    """Valid on both ARMv6-M (Cortex-M0+) and ARMv7-M (Cortex-M4)."""
    rel = to_addr - (from_addr + 4)
    assert -16777216 <= rel <= 16777214 and (rel & 1) == 0, f"BL out of range: {rel}"
    s = (rel >> 24) & 1
    i1 = (rel >> 23) & 1
    i2 = (rel >> 22) & 1
    j1 = (~(i1 ^ s)) & 1
    j2 = (~(i2 ^ s)) & 1
    imm10 = (rel >> 12) & 0x3FF
    imm11 = (rel >> 1) & 0x7FF
    return struct.pack("<HH", 0xF000 | (s << 10) | imm10, 0xD000 | (j1 << 13) | (1 << 12) | (j2 << 11) | imm11)


def enc_t32_b(from_addr: int, to_addr: int) -> bytes:
    """ARMv7-M (Cortex-M4) unconditional B.W."""
    rel = to_addr - (from_addr + 4)
    assert -16777216 <= rel <= 16777214 and (rel & 1) == 0, f"B.W out of range: {rel}"
    s = (rel >> 24) & 1
    i1 = (rel >> 23) & 1
    i2 = (rel >> 22) & 1
    j1 = (~(i1 ^ s)) & 1
    j2 = (~(i2 ^ s)) & 1
    imm10 = (rel >> 12) & 0x3FF
    imm11 = (rel >> 1) & 0x7FF
    return struct.pack("<HH", 0xF000 | (s << 10) | imm10, 0x9000 | (j1 << 13) | (1 << 12) | (j2 << 11) | imm11)


class Thumb1Asm:
    """Strict ARMv6-M (Cortex-M0+) mini-assembler for X5C / X5C2."""
    def __init__(self, base_va: int):
        self.base_va = base_va
        self.code = bytearray()
        self.labels = {}
        self.branches = []
        self.lits = []

    def pc(self) -> int:
        return self.base_va + len(self.code)

    def label(self, name: str):
        self.labels[name] = self.pc()

    def h(self, hw: int):
        self.code.extend(struct.pack("<H", hw & 0xFFFF))

    def raw(self, b: bytes):
        self.code.extend(b)

    def bl(self, target_va: int):
        self.raw(enc_t32_bl(self.pc(), target_va))

    def ldr_lit(self, rt: int, val: int):
        assert 0 <= rt <= 7
        self.lits.append((len(self.code), rt, val))
        self.h(0x4800 | (rt << 8))

    def b_cond(self, cond: int, lbl: str):
        self.branches.append((len(self.code), cond, lbl))
        self.h(0xD000 | (cond << 8))

    def finish(self) -> bytes:
        for off, cond, lbl in self.branches:
            delta = self.labels[lbl] - (self.base_va + off + 4)
            assert (delta & 1) == 0 and -256 <= delta <= 254, f"Branch out of range: {lbl} ({delta})"
            struct.pack_into("<H", self.code, off, 0xD000 | (cond << 8) | ((delta >> 1) & 0xFF))
        while len(self.code) & 3:
            self.h(0x46C0)  # Thumb-1 nop
        for off, rt, val in self.lits:
            lit_va = self.pc()
            self.code.extend(struct.pack("<I", val))
            pc_aligned = (self.base_va + off + 4) & ~3
            diff = lit_va - pc_aligned
            assert diff >= 0 and (diff & 3) == 0 and (diff >> 2) <= 255
            struct.pack_into("<H", self.code, off, 0x4800 | (rt << 8) | (diff >> 2))
        return bytes(self.code)


def build_x5_mode_inv_stub(base_va: int) -> bytes:
    """
    Hooked at Loop 1 write of grp_mode[r4] -> shadow[r4] (`ldrb r0, [r5, r4]; strb r0, [r6, r4]`):
    Also invalidates Loop 2 shadow byte `shadow[5 + r4] = 0xFE` so Loop 2 always pushes fresh value.
    Clobbers only r0, r1, r2 (all scratch before `adds r4, #1`).
    """
    a = Thumb1Asm(base_va)
    a.h(0x5D28)  # ldrb r0, [r5, r4]
    a.h(0x5530)  # strb r0, [r6, r4]
    a.h(0x21FE)  # movs r1, #0xFE
    a.h(0x1D72)  # adds r2, r6, #5
    a.h(0x5511)  # strb r1, [r2, r4]
    a.h(0x4770)  # bx lr
    return a.finish()


def build_x5_ttl_sync_stub(base_va: int, fn_rf_send: int, fn_delay: int) -> bytes:
    """
    Hooked at Loop 2 entry (`ldrb r0, [r5, r4]; cmp r0, #1`, 4 B):
      - If grp_mode[r4] == 0 (TTL):
          diff 0x2000017C[r4] against shadow r6[r4] (0x200001AA + r4).
          If changed: rf_send(r4, 0xBB, fec), shadow[r4] = fec, delay(0x1F4).
          Returns with r0 = 0 and flags from `cmp r0, #1` (NE), skipping M & OFF branches.
      - Else: returns with r0 = mode and flags from `cmp r0, #1`.
    Stack: push {r3, lr} = 8 B -> keeps 8-byte SP alignment inside X5C 0x08006744 (24 B frame).
    """
    a = Thumb1Asm(base_va)
    a.h(0xB508)              # push {r3, lr}
    a.h(0x5D28)              # ldrb r0, [r5, r4]
    a.h(0x2800)              # cmp r0, #0
    a.b_cond(1, "ret_orig")  # bne ret_orig
    a.ldr_lit(3, 0x2000017C) # ldr r3, =0x2000017C
    a.h(0x5D1A)              # ldrb r2, [r3, r4]  (cur_fec)
    a.h(0x5D31)              # ldrb r1, [r6, r4]  (shadow_fec)
    a.h(0x428A)              # cmp r2, r1
    a.b_cond(0, "ttl_done")  # beq ttl_done
    a.h(0x5532)              # strb r2, [r6, r4]  (update shadow before delay/call)
    a.h(0x21BB)              # movs r1, #0xBB
    a.h(0x0020)              # movs r0, r4
    a.bl(fn_rf_send)
    a.h(0x20FF)              # movs r0, #0xFF
    a.h(0x30F5)              # adds r0, #0xF5  (=0x1F4)
    a.bl(fn_delay)
    a.label("ttl_done")
    a.h(0x2000)              # movs r0, #0
    a.label("ret_orig")
    a.h(0x2801)              # cmp r0, #1
    a.h(0xBD08)              # pop {r3, pc}
    return a.finish()


def build_it32_rx_cmd_bb(base_va: int, fec_tbl_va: int) -> bytes:
    """
    Hooked at `0x0802690A` (`sub.w r0, r1, #0xb0`, 4 B):
      - If r1 == 0xB1 (mode change): clear SRAM_RX_CAM_FEC (0x2001FE82) = 0 so stale X5C FEC
        never persists across triggers/mode switches, then run `sub.w r0, r1, #0xb0; bx lr`.
      - If r1 != 0xBB: execute `sub.w r0, r1, #0xb0; bx lr` (zero stack usage, returns to 0x0802690E).
      - If r1 == 0xBB: look up r2 in CANON_FEC_TBL[0..18].
          * Found at idx: store raw Canon byte r2 -> SRAM_RX_CAM_FEC (0x2001FE82),
            write 0x200000DE[idx] -> 0x20000B2C, set [r4 + 0x1B] = 1, b.w 0x08026F04.
          * Not found: b.w 0x08026F00 (ignore cleanly).
    Note: at 0x0802690A, r4 == 0x20000828, r1 == cmd, r2 == val, lr == return to caller.
    """
    a = Thumb1Asm(base_va)
    a.h(0x29BB)              # cmp r1, #0xBB
    a.b_cond(0, "is_bb")     # beq is_bb
    a.h(0x29B1)              # cmp r1, #0xB1
    a.b_cond(1, "ret_orig")  # bne ret_orig
    a.ldr_lit(3, SRAM_RX_CAM_FEC)
    a.h(0x2000)              # movs r0, #0
    a.h(0x7018)              # strb r0, [r3]
    a.label("ret_orig")
    # Original instruction: sub.w r0, r1, #0xb0 (0xF1A1 0x00B0)
    a.raw(struct.pack("<HH", 0xF1A1, 0x00B0))
    a.h(0x4770)              # bx lr
    a.label("is_bb")
    a.ldr_lit(3, fec_tbl_va) # r3 = CANON_FEC_TBL
    a.h(0x2000)              # movs r0, #0 (idx)
    a.label("find_loop")
    a.h(0x5C19)              # ldrb r1, [r3, r0]
    a.h(0x4291)              # cmp r1, r2
    a.b_cond(0, "found")     # beq found
    a.h(0x3001)              # adds r0, #1
    a.h(0x2813)              # cmp r0, #19
    a.b_cond(3, "find_loop") # blo find_loop
    # Not found -> ignore (sets [r4+7]=1 and exits at 0x08026F00)
    a.raw(enc_t32_b(a.pc(), 0x08026F00))
    a.label("found")
    a.ldr_lit(3, SRAM_RX_CAM_FEC)
    a.h(0x701A)              # strb r2, [r3]  (raw Canon FEC byte for residual math)
    a.ldr_lit(3, 0x200000DE) # r3 = brand-native FEC table (19 B)
    a.h(0x5C1A)              # ldrb r2, [r3, r0]
    a.ldr_lit(3, 0x20000B2C) # r3 = RX TTL FEC display byte
    a.h(0x701A)              # strb r2, [r3]
    a.h(0x2001)              # movs r0, #1
    a.h(0x76E0)              # strb r0, [r4, #0x1B]  (UI refresh flag)
    a.raw(enc_t32_b(a.pc(), 0x08026F04))
    return a.finish()


def build_it32_rx_fec_fix(base_va: int) -> bytes:
    """
    Hooked at `0x08025EF4` (`uxtb r1, r4; cmp r0, #0x18`, 4 B -> b.w 0x080A6B80):
    Prevents Canon detached TTL double-FEC stacking using differential residual FEC:
      - X5C/X5C2 already baked `cam_fec` into `0xB9` payload (`r4`).
      - `r0` is the Canon-format display FEC byte (`0x18..0xE8`, signed int8 -24..+24).
      - In RX mode (`[0x20000828] == 4`), read signed `cam_fec = (int8_t)[0x2001FE82]`; else 0.
      - Compute `delta = disp_fec - cam_fec` (signed residual local tweak).
      - Compute `res = (uint8_t)r4 - delta`, clamped to `[0, 0xE0]`.
      - Return `r0 = res` via `pop {r4, r5, r6, pc}`.
    """
    a = Thumb1Asm(base_va)
    a.h(0xB240)              # sxtb r0, r0  (signed disp_fec)
    a.h(0x2818)              # cmp r0, #24
    a.b_cond(12, "clamp0")   # bgt clamp0
    a.h(0x2118)              # movs r1, #24
    a.h(0x4249)              # rsbs r1, r1, #0  (-24)
    a.h(0x4288)              # cmp r0, r1
    a.b_cond(10, "disp_ok")  # bge disp_ok
    a.label("clamp0")
    a.h(0x2000)              # movs r0, #0
    a.label("disp_ok")
    a.ldr_lit(2, 0x20000828) # sys_mode
    a.h(0x7812)              # ldrb r2, [r2]
    a.h(0x2300)              # movs r3, #0  (default cam_fec = 0)
    a.h(0x2A04)              # cmp r2, #4   (RX mode?)
    a.b_cond(1, "calc")      # bne calc
    a.ldr_lit(2, SRAM_RX_CAM_FEC)
    a.h(0x7813)              # ldrb r3, [r2]
    a.h(0xB25B)              # sxtb r3, r3  (signed cam_fec)
    a.label("calc")
    a.h(0x1AC0)              # subs r0, r0, r3  (delta = disp - cam)
    a.h(0xB2E1)              # uxtb r1, r4      (received 0xB9 payload)
    a.h(0x1A08)              # subs r0, r1, r0  (res = payload - delta)
    a.h(0x2800)              # cmp r0, #0
    a.b_cond(10, "chk_hi")   # bge chk_hi
    a.h(0x2000)              # movs r0, #0
    a.h(0xBD70)              # pop {r4, r5, r6, pc}
    a.label("chk_hi")
    a.h(0x28E0)              # cmp r0, #0xE0
    a.b_cond(13, "done")     # ble done
    a.h(0x20E0)              # movs r0, #0xE0
    a.label("done")
    a.h(0xBD70)              # pop {r4, r5, r6, pc}
    return a.finish()


def verify_disasm(data: bytes, va: int, label: str, thumb1_only: bool = False):
    insns = list(md.disasm(data, va))
    assert insns, f"Disassembly empty for {label}"
    for ins in insns:
        if thumb1_only and ins.size == 4 and ins.mnemonic != "bl":
            raise AssertionError(f"Non-Thumb1 32-bit insn in {label}: {ins.mnemonic} {ins.op_str}")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(SRC_ORIG_BIN, "rb") as f:
        orig = f.read()
    assert hashlib.md5(orig[:BODY_SIZE]).hexdigest() == ORIG_BODY_MD5

    with open(SRC_V191_BIN, "rb") as f:
        src = f.read()
    assert len(src) == TOTAL_SIZE
    assert hashlib.md5(src[:BODY_SIZE]).hexdigest() == V191_BODY_MD5
    assert hashlib.md5(src).hexdigest() == V191_FULL_MD5

    buf = bytearray(src)
    report = []
    report.append("Godox iT32 V1.18 Patch Report — Stage 1: v1.9.2 (X5C/X5C2 Detached TTL FEC Sync + Group A OFF Fix)")
    report.append(f"Base: releases/v1.9.1/iT32_V1.18.bin (Body MD5: {V191_BODY_MD5})")

    def put_patch(file_off: int, old_hex: str, new_bytes: bytes, desc: str):
        old_b = bytes.fromhex(old_hex)
        assert len(old_b) == len(new_bytes), desc
        cur = bytes(buf[file_off:file_off + len(old_b)])
        assert cur == old_b, f"{desc}: expected {old_hex}, got {cur.hex()}"
        buf[file_off:file_off + len(new_bytes)] = new_bytes
        report.append(f"  f:0x{file_off:06x} ({len(new_bytes):2d}B) {desc}: {old_b.hex()} -> {new_bytes.hex()}")

    def put_free(file_off: int, data: bytes, desc: str):
        cur = bytes(buf[file_off:file_off + len(data)])
        assert cur == b"\xFF" * len(data), f"{desc}: area at f:0x{file_off:06x} is not 0xFF!"
        buf[file_off:file_off + len(data)] = data
        report.append(f"  f:0x{file_off:06x} ({len(data):3d}B) {desc}")

    # 1. X5C patches
    x5c_sum_before = sum(buf[X5C_OFF:X5C_OFF + X5C_SIZE]) & 0xFFFFFFFF
    x5c_mode_inv = build_x5_mode_inv_stub(X5C_STUB_MODE_INV)
    x5c_ttl_sync = build_x5_ttl_sync_stub(X5C_STUB_TTL_SYNC, 0x0800630C, 0x08009FEA)
    verify_disasm(x5c_mode_inv, X5C_STUB_MODE_INV, "X5C_STUB_MODE_INV", thumb1_only=True)
    verify_disasm(x5c_ttl_sync[:24], X5C_STUB_TTL_SYNC, "X5C_STUB_TTL_SYNC", thumb1_only=True)

    put_free(X5C_OFF + (X5C_STUB_MODE_INV - X5_FLASH_BASE), x5c_mode_inv, "[X5C] STUB_MODE_INV")
    put_free(X5C_OFF + (X5C_STUB_TTL_SYNC - X5_FLASH_BASE), x5c_ttl_sync, "[X5C] STUB_TTL_SYNC")
    put_patch(X5C_OFF + (0x08006240 - X5_FLASH_BASE), "03d0", struct.pack("<H", 0x46C0),
              "[X5C] Keep Group A OFF (disable forced OFF->M)")
    put_patch(X5C_OFF + (0x0800676A - X5_FLASH_BASE), "285d3055", enc_t32_bl(0x0800676A, X5C_STUB_MODE_INV),
              "[X5C] Loop 1 invalidate Loop 2 shadow on mode change")
    put_patch(X5C_OFF + (0x0800677E - X5_FLASH_BASE), "285d0128", enc_t32_bl(0x0800677E, X5C_STUB_TTL_SYNC),
              "[X5C] Loop 2 sync TTL FEC via cmd 0xBB")
    x5c_sum_after = sum(buf[X5C_OFF:X5C_OFF + X5C_SIZE]) & 0xFFFFFFFF

    # 2. X5C2 MCU1 patches (MCU2 untouched!)
    x5c2_sum_before = sum(buf[X5C2_OFF:X5C2_OFF + X5C2_MCU1_SIZE]) & 0xFFFFFFFF
    x5c2_mode_inv = build_x5_mode_inv_stub(X5C2_STUB_MODE_INV)
    x5c2_ttl_sync = build_x5_ttl_sync_stub(X5C2_STUB_TTL_SYNC, 0x08006430, 0x0800A4C2)
    verify_disasm(x5c2_mode_inv, X5C2_STUB_MODE_INV, "X5C2_STUB_MODE_INV", thumb1_only=True)
    verify_disasm(x5c2_ttl_sync[:24], X5C2_STUB_TTL_SYNC, "X5C2_STUB_TTL_SYNC", thumb1_only=True)

    put_free(X5C2_OFF + (X5C2_STUB_MODE_INV - X5_FLASH_BASE), x5c2_mode_inv, "[X5C2] STUB_MODE_INV")
    put_free(X5C2_OFF + (X5C2_STUB_TTL_SYNC - X5_FLASH_BASE), x5c2_ttl_sync, "[X5C2] STUB_TTL_SYNC")
    put_patch(X5C2_OFF + (0x0800636C - X5_FLASH_BASE), "02d0", struct.pack("<H", 0x46C0),
              "[X5C2] Keep Group A OFF (disable forced OFF->M)")
    put_patch(X5C2_OFF + (0x0800688E - X5_FLASH_BASE), "285d3055", enc_t32_bl(0x0800688E, X5C2_STUB_MODE_INV),
              "[X5C2] Loop 1 invalidate Loop 2 shadow on mode change")
    put_patch(X5C2_OFF + (0x080068A2 - X5_FLASH_BASE), "285d0128", enc_t32_bl(0x080068A2, X5C2_STUB_TTL_SYNC),
              "[X5C2] Loop 2 sync TTL FEC via cmd 0xBB")
    x5c2_sum_after = sum(buf[X5C2_OFF:X5C2_OFF + X5C2_MCU1_SIZE]) & 0xFFFFFFFF

    # 3. iT32 Main FW RX cmd 0xBB handler + differential residual FEC fix
    it32_stub = build_it32_rx_cmd_bb(VA_IT32_RX_CMD_BB, VA_IT32_CANON_FEC_TBL)
    assert len(it32_stub) <= (VA_IT32_CANON_FEC_TBL - VA_IT32_RX_CMD_BB), f"iT32 stub too big: {len(it32_stub)}"
    verify_disasm(it32_stub[:32], VA_IT32_RX_CMD_BB, "IT32_RX_CMD_BB")

    it32_fec_fix = build_it32_rx_fec_fix(VA_IT32_RX_FEC_FIX)
    assert VA_IT32_RX_FEC_FIX + len(it32_fec_fix) <= 0x080A6C00, f"RX_FEC_FIX overflowed 0x080A6C00: {len(it32_fec_fix)}"
    verify_disasm(it32_fec_fix[:48], VA_IT32_RX_FEC_FIX, "IT32_RX_FEC_FIX", thumb1_only=True)

    put_free(VA_IT32_RX_CMD_BB - FLASH_BASE, it32_stub, "[iT32] STUB_RX_CMD_BB (0xBB+0xB1)")
    put_free(VA_IT32_CANON_FEC_TBL - FLASH_BASE, CANON_FEC_TBL, "[iT32] CANON_FEC_TBL (19B)")
    put_free(VA_IT32_RX_FEC_FIX - FLASH_BASE, it32_fec_fix, "[iT32] STUB_RX_FEC_FIX (residual delta)")
    put_patch(0x0802690A - FLASH_BASE, "a1f1b000", enc_t32_bl(0x0802690A, VA_IT32_RX_CMD_BB),
              "[iT32] Hook RX dispatcher 0x0802690A -> STUB_RX_CMD_BB")
    put_patch(0x08025EF4 - FLASH_BASE, "e1b21828", enc_t32_b(0x08025EF4, VA_IT32_RX_FEC_FIX),
              "[iT32] Hook RX Canon FEC apply 0x08025EF4 -> STUB_RX_FEC_FIX")

    # Sanity check: boot SRAM ceiling untouched
    assert struct.unpack_from("<I", buf, 0x0809D11C - FLASH_BASE)[0] == 0x2001FF78

    # Recompute 16B Body MD5
    body_md5_raw = hashlib.md5(buf[:BODY_SIZE]).digest()
    buf[BODY_SIZE:BODY_SIZE + 16] = body_md5_raw
    body_md5 = body_md5_raw.hex()
    full_md5 = hashlib.md5(buf).hexdigest()

    diff_vs_v191 = sum(1 for a, b in zip(src[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)
    diff_vs_orig = sum(1 for a, b in zip(orig[:BODY_SIZE], buf[:BODY_SIZE]) if a != b)

    with open(OUT_BIN, "wb") as f:
        f.write(buf)

    report.append(f"X5C  checksum: 0x{x5c_sum_before:08x} -> 0x{x5c_sum_after:08x}")
    report.append(f"X5C2 checksum: 0x{x5c2_sum_before:08x} -> 0x{x5c2_sum_after:08x}")
    report.append(f"Diff vs v1.9.1: {diff_vs_v191} B | Diff vs stock: {diff_vs_orig} B")
    report.append(f"Body MD5: {body_md5}")
    report.append(f"Full MD5: {full_md5}")
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(report) + "\n")

    print("\n".join(report))
    print(f"Wrote {OUT_BIN}")


if __name__ == "__main__":
    main()
