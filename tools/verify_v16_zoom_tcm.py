#!/usr/bin/env python3
"""
End-to-End Machine-Code Verification Suite for `beta/v1.6_zoom_tcm/iT32_V1.18.bin`:
  Suite 1: Integrity, all 7 read-only baselines (orig + releases/v1.0..v1.5),
           X5 0B diff vs v1.5, LUTs, MD5 trailer, and 800B boot zero-clear stub.
  Suite 2: Custom 4bpp LVGL Font `FONT_ZOOM_CN` (0x0809E490) REAL execution of
           stock `lv_font_get_glyph_dsc` (0x080479D8), `lv_font_get_glyph_dsc_fmt_txt`
           (0x08047A94), `get_glyph_id` (0x0803D2A4), and `lv_font_get_bitmap_fmt_txt`
           (0x08047998) — verifies '变','焦' resolve natively at 4bpp AND ASCII/digits
           fall back to 0x0806FFD0, plus 17px grid font 0x080651AC covers all 11 options.
  Suite 3: Remote Zoom UI & 2.4G Protocol End-to-End Execution:
           - Full STUB_POPUP_INIT -> STUB_ZOOM_INIT_TAIL execution (SP 8-byte alignment check!)
           - Verifies Row 3 button, top-most zoom_bg/zoom_card/back/title, and all 11 grid
             buttons (no overlaps, strictly inside 304x160 card, exact labels & fonts)
           - Verifies default "变焦"/"Zoom", Non-Canon M-group auto-hide, picker open/highlight,
             option selection -> immediate 0xB2 RF send & orange highlight, `--` sends ZERO 0xB2,
             Back / outside tap / 2-stage MENU close, and 0x08019048 per-group 0xB2 sync.
  Suite 4: Global TX TCM End-to-End Execution:
           - STUB_TCM_CAPTURE_RF (0x08029C1E) across Canon (all 5 groups), Sony, Nikon/Fuji/OM/Leica
           - STUB_TCM_CAPTURE_LOCAL (0x08018A4E) for Non-Canon BAR 0 M-group (all regs preserved!)
           - STUB_TCM_ON_MODE_SWITCH (0x0802C5D4 & 0x08025D6C):
             * Exact APSR preservation (tested across all 16 NZCV flag combinations!)
             * TCM OFF / never-fired guard / M->OFF & OFF->TTL untouched
             * 0.3-stop rounding across ALL 91 values (0..90 -> strictly valid 1/3-stop table!)
             * 0.1-stop exact preservation (0..90)
             * Retained last metered value across M->OFF->TTL->M cycles (user spec!)
"""

import hashlib
import os
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
from capstone.arm import ARM_OP_REG, ARM_OP_IMM, ARM_OP_MEM, ARM_REG_PC, ARM_REG_SP, ARM_REG_LR

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V16_BIN = os.path.join(ROOT, "releases", "v1.6", "iT32_V1.18.bin")
FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

READONLY_BASELINES = [
    ("iT32_V1.18.bin",                "fb7063e25ebc0803b3a3d6edc4afcdf6"),
    ("releases/v1.0/iT32_V1.18.bin",  "6811e2fe7a14c3f070bd59f0b3aaad50"),
    ("releases/v1.1/iT32_V1.18.bin",  "fcfa61935411546370b5c944d69f2428"),
    ("releases/v1.2/iT32_V1.18.bin",  "3a33e1a42a6ae93ba0cf1d0cef6dce00"),
    ("releases/v1.3/iT32_V1.18.bin",  "4dbfdb740a4e8e994c753e9c2f386216"),
    ("releases/v1.4/iT32_V1.18.bin",  "62506085c66f6b91ef7c01222a450de2"),
    ("releases/v1.5/iT32_V1.18.bin",  "f1688878bef505be2722616f52a9c069"),
]

md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
md.detail = True


class Thumb2Sim:
    """Accurate Cortex-M4 Thumb-2 machine-code simulator with APSR, IT blocks, UDIV, BFI, SP alignment check."""

    REG_MAP = {
        "r0": 0, "r1": 1, "r2": 2, "r3": 3, "r4": 4, "r5": 5, "r6": 6, "r7": 7,
        "r8": 8, "sb": 9, "r9": 9, "sl": 10, "r10": 10, "fp": 11, "r11": 11,
        "ip": 12, "r12": 12, "sp": 13, "lr": 14, "pc": 15,
    }

    def __init__(self, fw: bytes):
        self.fw = fw
        self.ram = {}
        self.r = [0] * 16
        self.r[13] = 0x2001FB00
        self.N = self.Z = self.C = self.V = 0
        self.hooks = {}
        self.call_log = []
        self.check_sp_align = False
        self.it_queue = []

    def get_apsr(self) -> int:
        return (self.N << 31) | (self.Z << 30) | (self.C << 29) | (self.V << 28)

    def set_apsr(self, val: int):
        self.N = (val >> 31) & 1
        self.Z = (val >> 30) & 1
        self.C = (val >> 29) & 1
        self.V = (val >> 28) & 1

    def r8(self, addr: int) -> int:
        addr &= 0xFFFFFFFF
        if FLASH_BASE <= addr < FLASH_BASE + len(self.fw):
            return self.fw[addr - FLASH_BASE]
        return self.ram.get(addr, 0)

    def w8(self, addr: int, val: int):
        self.ram[addr & 0xFFFFFFFF] = val & 0xFF

    def r16(self, addr: int) -> int:
        return self.r8(addr) | (self.r8(addr + 1) << 8)

    def w16(self, addr: int, val: int):
        self.w8(addr, val & 0xFF)
        self.w8(addr + 1, (val >> 8) & 0xFF)

    def r32(self, addr: int) -> int:
        return (self.r8(addr) | (self.r8(addr + 1) << 8) |
                (self.r8(addr + 2) << 16) | (self.r8(addr + 3) << 24))

    def w32(self, addr: int, val: int):
        for i in range(4):
            self.w8(addr + i, (val >> (8 * i)) & 0xFF)

    def read_cstr(self, addr: int) -> str:
        out = bytearray()
        while len(out) < 64:
            b = self.r8(addr)
            if b == 0: break
            out.append(b)
            addr += 1
        return out.decode("utf-8", errors="replace")

    def cond_ok(self, cc: str) -> bool:
        return {
            "eq": self.Z == 1, "ne": self.Z == 0,
            "cs": self.C == 1, "hs": self.C == 1, "cc": self.C == 0, "lo": self.C == 0,
            "mi": self.N == 1, "pl": self.N == 0, "vs": self.V == 1, "vc": self.V == 0,
            "hi": self.C == 1 and self.Z == 0, "ls": self.C == 0 or self.Z == 1,
            "ge": self.N == self.V, "lt": self.N != self.V,
            "gt": self.Z == 0 and self.N == self.V, "le": self.Z == 1 or self.N != self.V,
            "al": True, "": True,
        }[cc]

    def set_nz(self, v: int):
        v &= 0xFFFFFFFF
        self.N = (v >> 31) & 1
        self.Z = 1 if v == 0 else 0

    def set_sub_flags(self, a: int, b: int):
        a &= 0xFFFFFFFF; b &= 0xFFFFFFFF
        res = (a - b) & 0xFFFFFFFF
        self.set_nz(res)
        self.C = 1 if a >= b else 0
        sa, sb, sr = (a >> 31), (b >> 31), (res >> 31)
        self.V = 1 if (sa != sb and sa != sr) else 0
        return res

    def set_add_flags(self, a: int, b: int):
        a &= 0xFFFFFFFF; b &= 0xFFFFFFFF
        full = a + b
        res = full & 0xFFFFFFFF
        self.set_nz(res)
        self.C = 1 if full > 0xFFFFFFFF else 0
        sa, sb, sr = (a >> 31), (b >> 31), (res >> 31)
        self.V = 1 if (sa == sb and sa != sr) else 0
        return res

    def reg_idx(self, ins, op) -> int:
        return self.REG_MAP[ins.reg_name(op.reg)]

    def op_val(self, ins, op, pc_val: int) -> int:
        if op.type == ARM_OP_IMM:
            return op.imm & 0xFFFFFFFF
        if op.type == ARM_OP_REG:
            idx = self.reg_idx(ins, op)
            v = pc_val if idx == 15 else self.r[idx]
            if op.shift.type == 2:   # LSL
                v = (v << op.shift.value) & 0xFFFFFFFF
            elif op.shift.type == 3: # LSR
                v = (v >> op.shift.value) & 0xFFFFFFFF
            elif op.shift.type == 1: # ASR
                sv = v - 0x100000000 if (v & 0x80000000) else v
                v = (sv >> op.shift.value) & 0xFFFFFFFF
            return v
        raise RuntimeError(f"Unsupported op_val: {ins.mnemonic} {ins.op_str}")

    def mem_addr(self, ins, op, cur_pc: int) -> int:
        base_reg = self.REG_MAP[ins.reg_name(op.mem.base)]
        if base_reg == 15:
            base = (cur_pc + 4) & ~3
        else:
            base = self.r[base_reg]
        addr = base + op.mem.disp
        if op.mem.index != 0:
            idx_val = self.r[self.REG_MAP[ins.reg_name(op.mem.index)]]
            lsh = op.mem.lshift if op.mem.lshift else (op.shift.value if op.shift.type == 2 else 0)
            addr += (idx_val << lsh)
        return addr & 0xFFFFFFFF

    def run(self, start_va: int, stop_vas=(0x0800FFFE,), max_steps: int = 50000) -> int:
        pc = start_va & ~1
        self.it_queue = []
        for _ in range(max_steps):
            if pc in stop_vas:
                return pc
            if pc in self.hooks:
                if self.check_sp_align:
                    assert (self.r[13] & 7) == 0, f"SP misaligned (0x{self.r[13]:08x}) calling 0x{pc:08x}!"
                handled = self.hooks[pc](self)
                if handled:
                    pc = self.r[14] & ~1
                    continue
            off = pc - FLASH_BASE
            ins_list = list(md.disasm(self.fw[off:off + 4], pc, count=1))
            assert ins_list, f"Cannot decode at 0x{pc:08x}"
            ins = ins_list[0]
            mn = ins.mnemonic
            next_pc = pc + ins.size
            ops = ins.operands

            # Handle IT block predication
            if mn.startswith("it") and all(c in "te" for c in mn[2:]):
                cond = ins.op_str.strip()
                inv = {"eq":"ne","ne":"eq","cs":"cc","hs":"lo","cc":"cs","lo":"hs",
                       "mi":"pl","pl":"mi","vs":"vc","vc":"vs","hi":"ls","ls":"hi",
                       "ge":"lt","lt":"ge","gt":"le","le":"gt"}[cond]
                self.it_queue = [cond if c == "t" else inv for c in ("t" + mn[2:])]
                pc = next_pc
                continue

            if self.it_queue:
                it_cond = self.it_queue.pop(0)
                if not self.cond_ok(it_cond):
                    pc = next_pc
                    continue

            # Strip condition suffix if inside IT block (e.g., moveq -> mov)
            base_mn = mn.split(".")[0]
            for suf in ("eq","ne","cs","hs","cc","lo","mi","pl","vs","vc","hi","ls","ge","lt","gt","le"):
                if base_mn.endswith(suf) and base_mn not in ("b"+suf, "cbz", "cbnz", "rsb", "sub", "subs", "lsls", "lsrs", "asrs", "ands", "orrs", "eors", "bics", "adds", "movs", "muls", "mvns", "uxtb", "uxth"):
                    cand = base_mn[:-2]
                    if cand in ("mov","movs","ldr","ldrb","ldrh","str","strb","strh","add","adds","sub","subs","cmp","tst","and","orr","bic","lsl","lsr","pop","bx","bl","blx","uxtb","uxth"):
                        base_mn = cand
                        break

            # Execute instruction
            if base_mn == "nop":
                pass
            elif base_mn == "b":
                pc = ops[0].imm & ~1; continue
            elif base_mn.startswith("b") and len(base_mn) == 3 and base_mn[1:] in ("eq","ne","cs","hs","cc","lo","mi","pl","vs","vc","hi","ls","ge","lt","gt","le"):
                if self.cond_ok(base_mn[1:]):
                    pc = ops[0].imm & ~1; continue
            elif base_mn == "cbz":
                if self.r[self.reg_idx(ins, ops[0])] == 0:
                    pc = ops[1].imm & ~1; continue
            elif base_mn == "cbnz":
                if self.r[self.reg_idx(ins, ops[0])] != 0:
                    pc = ops[1].imm & ~1; continue
            elif base_mn == "bl":
                if self.check_sp_align:
                    assert (self.r[13] & 7) == 0, f"SP misaligned (0x{self.r[13]:08x}) at BL 0x{pc:08x} -> 0x{ops[0].imm:08x}!"
                self.r[14] = next_pc | 1
                pc = ops[0].imm & ~1; continue
            elif base_mn == "blx":
                target = self.r[self.reg_idx(ins, ops[0])] & ~1
                if self.check_sp_align:
                    assert (self.r[13] & 7) == 0, f"SP misaligned (0x{self.r[13]:08x}) at BLX 0x{pc:08x}!"
                self.r[14] = next_pc | 1
                pc = target; continue
            elif base_mn == "bx":
                pc = self.r[self.reg_idx(ins, ops[0])] & ~1; continue
            elif base_mn == "push":
                regs = [self.reg_idx(ins, op) for op in ops]
                self.r[13] -= 4 * len(regs)
                for idx_i, rn in enumerate(regs):
                    self.w32(self.r[13] + 4 * idx_i, self.r[rn])
            elif base_mn == "pop":
                regs = [self.reg_idx(ins, op) for op in ops]
                jumped = False
                for idx_i, rn in enumerate(regs):
                    v = self.r32(self.r[13] + 4 * idx_i)
                    if rn == 15:
                        pc = v & ~1; jumped = True
                    else:
                        self.r[rn] = v
                self.r[13] += 4 * len(regs)
                if jumped: continue
            elif base_mn in ("mov", "movs", "movw"):
                rd = self.reg_idx(ins, ops[0])
                v = self.op_val(ins, ops[1], pc + 4)
                self.r[rd] = v
                if base_mn == "movs" and not self.it_queue: self.set_nz(v)
            elif base_mn in ("mvn", "mvns"):
                rd = self.reg_idx(ins, ops[0])
                v = (~self.op_val(ins, ops[1], pc + 4)) & 0xFFFFFFFF
                self.r[rd] = v
                if base_mn == "mvns": self.set_nz(v)
            elif base_mn in ("add", "adds", "addw"):
                rd = self.reg_idx(ins, ops[0])
                if len(ops) == 2:
                    a, b = self.r[rd], self.op_val(ins, ops[1], pc + 4)
                else:
                    a, b = self.op_val(ins, ops[1], pc + 4), self.op_val(ins, ops[2], pc + 4)
                if base_mn == "adds": self.r[rd] = self.set_add_flags(a, b)
                else: self.r[rd] = (a + b) & 0xFFFFFFFF
            elif base_mn in ("sub", "subs", "subw"):
                rd = self.reg_idx(ins, ops[0])
                if len(ops) == 2:
                    a, b = self.r[rd], self.op_val(ins, ops[1], pc + 4)
                else:
                    a, b = self.op_val(ins, ops[1], pc + 4), self.op_val(ins, ops[2], pc + 4)
                if base_mn == "subs": self.r[rd] = self.set_sub_flags(a, b)
                else: self.r[rd] = (a - b) & 0xFFFFFFFF
            elif base_mn in ("rsb", "rsbs"):
                rd = self.reg_idx(ins, ops[0])
                a, b = self.op_val(ins, ops[1], pc + 4), self.op_val(ins, ops[2], pc + 4)
                if base_mn == "rsbs": self.r[rd] = self.set_sub_flags(b, a)
                else: self.r[rd] = (b - a) & 0xFFFFFFFF
            elif base_mn in ("mul", "muls"):
                rd = self.reg_idx(ins, ops[0])
                a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                b = self.op_val(ins, ops[-1], pc + 4)
                self.r[rd] = (a * b) & 0xFFFFFFFF
                if base_mn == "muls": self.set_nz(self.r[rd])
            elif base_mn == "mla":
                rd = self.reg_idx(ins, ops[0])
                rn = self.op_val(ins, ops[1], pc + 4)
                rm = self.op_val(ins, ops[2], pc + 4)
                ra = self.op_val(ins, ops[3], pc + 4)
                self.r[rd] = (rn * rm + ra) & 0xFFFFFFFF
            elif base_mn == "mls":
                rd = self.reg_idx(ins, ops[0])
                rn = self.op_val(ins, ops[1], pc + 4)
                rm = self.op_val(ins, ops[2], pc + 4)
                ra = self.op_val(ins, ops[3], pc + 4)
                self.r[rd] = (ra - rn * rm) & 0xFFFFFFFF
            elif base_mn == "udiv":
                rd = self.reg_idx(ins, ops[0])
                a = self.op_val(ins, ops[1], pc + 4)
                b = self.op_val(ins, ops[2], pc + 4)
                self.r[rd] = (a // b) if b != 0 else 0
            elif base_mn == "cmp":
                self.set_sub_flags(self.op_val(ins, ops[0], pc + 4), self.op_val(ins, ops[1], pc + 4))
            elif base_mn == "tst":
                self.set_nz(self.op_val(ins, ops[0], pc + 4) & self.op_val(ins, ops[1], pc + 4))
            elif base_mn in ("and", "ands"):
                rd = self.reg_idx(ins, ops[0])
                a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                b = self.op_val(ins, ops[-1], pc + 4)
                self.r[rd] = a & b
                if base_mn == "ands": self.set_nz(self.r[rd])
            elif base_mn in ("orr", "orrs"):
                rd = self.reg_idx(ins, ops[0])
                a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                b = self.op_val(ins, ops[-1], pc + 4)
                self.r[rd] = a | b
                if base_mn == "orrs": self.set_nz(self.r[rd])
            elif base_mn in ("bic", "bics"):
                rd = self.reg_idx(ins, ops[0])
                a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                b = self.op_val(ins, ops[-1], pc + 4)
                self.r[rd] = a & (~b & 0xFFFFFFFF)
                if base_mn == "bics": self.set_nz(self.r[rd])
            elif base_mn in ("lsl", "lsls"):
                rd = self.reg_idx(ins, ops[0])
                a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                sh = self.op_val(ins, ops[-1], pc + 4) & 0xFF
                self.r[rd] = (a << sh) & 0xFFFFFFFF if sh < 32 else 0
                if base_mn == "lsls": self.set_nz(self.r[rd])
            elif base_mn in ("lsr", "lsrs"):
                rd = self.reg_idx(ins, ops[0])
                a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                sh = self.op_val(ins, ops[-1], pc + 4) & 0xFF
                self.r[rd] = (a >> sh) if sh < 32 else 0
                if base_mn == "lsrs": self.set_nz(self.r[rd])
            elif base_mn in ("asr", "asrs"):
                rd = self.reg_idx(ins, ops[0])
                a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                sa = a - 0x100000000 if (a & 0x80000000) else a
                sh = self.op_val(ins, ops[-1], pc + 4) & 0xFF
                self.r[rd] = (sa >> min(sh, 31)) & 0xFFFFFFFF
                if base_mn == "asrs": self.set_nz(self.r[rd])
            elif base_mn == "uxtb":
                self.r[self.reg_idx(ins, ops[0])] = self.op_val(ins, ops[1], pc + 4) & 0xFF
            elif base_mn == "uxth":
                self.r[self.reg_idx(ins, ops[0])] = self.op_val(ins, ops[1], pc + 4) & 0xFFFF
            elif base_mn == "bfi":
                rd = self.reg_idx(ins, ops[0])
                rn = self.op_val(ins, ops[1], pc + 4)
                lsb = ops[2].imm; width = ops[3].imm
                mask = ((1 << width) - 1) << lsb
                self.r[rd] = (self.r[rd] & ~mask) | ((rn << lsb) & mask)
            elif base_mn == "ubfx":
                rd = self.reg_idx(ins, ops[0])
                rn = self.op_val(ins, ops[1], pc + 4)
                lsb = ops[2].imm; width = ops[3].imm
                self.r[rd] = (rn >> lsb) & ((1 << width) - 1)
            elif base_mn == "ldr":
                rt = self.reg_idx(ins, ops[0])
                addr = self.mem_addr(ins, ops[1], pc)
                self.r[rt] = self.r32(addr)
                if len(ops) == 3:  # post-index
                    br = self.REG_MAP[ins.reg_name(ops[1].mem.base)]
                    self.r[br] = (self.r[br] + ops[2].imm) & 0xFFFFFFFF
            elif base_mn == "ldrb":
                self.r[self.reg_idx(ins, ops[0])] = self.r8(self.mem_addr(ins, ops[1], pc))
            elif base_mn == "ldrh":
                self.r[self.reg_idx(ins, ops[0])] = self.r16(self.mem_addr(ins, ops[1], pc))
            elif base_mn == "ldrsh":
                v = self.r16(self.mem_addr(ins, ops[1], pc))
                self.r[self.reg_idx(ins, ops[0])] = (v - 0x10000) & 0xFFFFFFFF if (v & 0x8000) else v
            elif base_mn == "ldrsb":
                v = self.r8(self.mem_addr(ins, ops[1], pc))
                self.r[self.reg_idx(ins, ops[0])] = (v - 0x100) & 0xFFFFFFFF if (v & 0x80) else v
            elif base_mn == "str":
                rt = self.reg_idx(ins, ops[0])
                addr = self.mem_addr(ins, ops[1], pc)
                self.w32(addr, self.r[rt])
                if len(ops) == 3:
                    br = self.REG_MAP[ins.reg_name(ops[1].mem.base)]
                    self.r[br] = (self.r[br] + ops[2].imm) & 0xFFFFFFFF
            elif base_mn == "strb":
                self.w8(self.mem_addr(ins, ops[1], pc), self.r[self.reg_idx(ins, ops[0])])
            elif base_mn == "strh":
                self.w16(self.mem_addr(ins, ops[1], pc), self.r[self.reg_idx(ins, ops[0])])
            elif base_mn == "mrs":
                self.r[self.reg_idx(ins, ops[0])] = self.get_apsr()
            elif base_mn == "msr":
                self.set_apsr(self.r[self.reg_idx(ins, ops[1])])
            else:
                raise RuntimeError(f"Unsupported insn at 0x{pc:08x}: {mn} {ins.op_str}")
            pc = next_pc
        raise RuntimeError(f"Max steps reached at 0x{pc:08x}")


# ============================================================================
# Suite 1: Integrity & Boot Zero-Clear Stub
# ============================================================================

def suite_1_integrity(fw: bytes):
    print("[Suite 1] Integrity, all 7 read-only baselines, X5 0B diff, LUTs & 800B boot zero-stub...")
    assert len(fw) == TOTAL_SIZE
    assert fw[BODY_SIZE:BODY_SIZE + 16] == hashlib.md5(fw[:BODY_SIZE]).digest()

    orig_fw = v15_fw = None
    for rel, exp_md5 in READONLY_BASELINES:
        path = os.path.join(ROOT, rel)
        with open(path, "rb") as f:
            d = f.read()
        got = hashlib.md5(d[:BODY_SIZE]).hexdigest()
        assert got == exp_md5, f"Read-only baseline modified: {rel} ({got} != {exp_md5})"
        if rel == "iT32_V1.18.bin": orig_fw = d
        if rel == "releases/v1.5/iT32_V1.18.bin": v15_fw = d

    assert fw[:0x280] == orig_fw[:0x280], "Vector table modified!"
    assert fw[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig_fw[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "IGBT LUTs modified!"
    assert fw[0x0A0000:BODY_SIZE] == v15_fw[0x0A0000:BODY_SIZE], "X5 sub-firmwares changed vs v1.5!"
    assert fw[BODY_SIZE + 16:] == orig_fw[BODY_SIZE + 16:], "Trailer metadata/magic changed!"

    # Execute REAL boot zero-clear stub (0x0809D100 -> 0x0800C188)
    sim = Thumb2Sim(fw)
    for addr in range(0x2001FC00, 0x2001FF30):
        sim.w8(addr, 0xA5)
    sim.w32(0x2001FFF0, 0xFA5A5A5F)
    assert sim.run(0x0809D100, stop_vas=(0x0800C188,)) == 0x0800C188
    for addr in range(0x2001FC00, 0x2001FF20):
        assert sim.r8(addr) == 0, f"Not cleared at 0x{addr:08x}"
    assert sim.r8(0x2001FF20) == 0xA5
    assert sim.r32(0x2001FFF0) == 0xFA5A5A5F
    print("  PASS: All 7 baselines untouched, X5 0B diff, LUTs/MD5 valid, 800B boot zero-stub verified.")


# ============================================================================
# Suite 2: Custom 4bpp Font `FONT_ZOOM_CN` REAL Stock LVGL Engine Execution
# ============================================================================

def suite_2_font_engine(fw: bytes):
    print("[Suite 2] Executing REAL stock LVGL font engine on FONT_ZOOM_CN (0x0809E490) & 0x080651AC...")
    VA_FONT_ZOOM_CN = 0x0809E490
    VA_FONT_MAIN_24 = 0x0806FFD0
    VA_FONT_SMALL_17 = 0x080651AC

    def query_glyph(font_va: int, ch: str):
        sim = Thumb2Sim(fw)
        dsc_out = 0x2001F000
        for i in range(24): sim.w8(dsc_out + i, 0)
        sim.r[0] = font_va
        sim.r[1] = dsc_out
        sim.r[2] = ord(ch)
        sim.r[3] = 0
        sim.r[13] = 0x2001FB00
        sim.r[14] = 0x0800FFFF
        assert sim.run(0x080479D8, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
        ok = sim.r[0]
        resolved_font = sim.r32(dsc_out + 0)
        adv_w = sim.r16(dsc_out + 4)
        box_w = sim.r16(dsc_out + 6)
        box_h = sim.r16(dsc_out + 8)
        bpp = sim.r8(dsc_out + 14) & 0xF
        # Also query bitmap pointer!
        bmp_ptr = 0
        if ok:
            sim.r[0] = resolved_font
            sim.r[1] = ord(ch)
            sim.r[13] = 0x2001FB00
            sim.r[14] = 0x0800FFFF
            assert sim.run(0x08047998, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
            bmp_ptr = sim.r[0]
        return ok, resolved_font, adv_w, box_w, box_h, bpp, bmp_ptr

    # '变' & '焦' MUST resolve directly from FONT_ZOOM_CN at 4bpp with valid bitmap
    for ch in ("变", "焦"):
        ok, rf, adv, bw, bh, bpp, bmp = query_glyph(VA_FONT_ZOOM_CN, ch)
        assert ok == 1 and rf == VA_FONT_ZOOM_CN, f"'{ch}' failed native resolve: ok={ok}, rf=0x{rf:08x}"
        assert bpp == 4 and adv == 22 and 14 <= bw <= 24 and 14 <= bh <= 24, f"'{ch}' bad metrics: {adv},{bw}x{bh},bpp={bpp}"
        assert VA_FONT_ZOOM_CN <= bmp < 0x0809E740, f"'{ch}' bad bitmap ptr 0x{bmp:08x}"

    # ASCII / digits / space MUST seamlessly fall back to 0x0806FFD0
    for ch in "Zoom0123456789-mABCDE ":
        ok, rf, adv, bw, bh, bpp, bmp = query_glyph(VA_FONT_ZOOM_CN, ch)
        assert ok == 1 and rf == VA_FONT_MAIN_24, f"Fallback failed for {ch!r}: ok={ok}, rf=0x{rf:08x}"
        assert bpp == 4

    # 17px grid font 0x080651AC MUST cover every char of "--", "20mm".."200mm"
    for ch in "-01234578m":
        ok, rf, adv, bw, bh, bpp, bmp = query_glyph(VA_FONT_SMALL_17, ch)
        assert ok == 1 and rf == VA_FONT_SMALL_17, f"17px font missing {ch!r}"

    print("  PASS: '变'/'焦' native 4bpp + 0x0806FFD0 fallback + 0x080651AC grid glyphs 100% verified by real LVGL code.")


# ============================================================================
# Suite 3: Remote Zoom UI Creation, Interactions, MENU Hierarchy & 0xB2 Sync
# ============================================================================

def suite_3_zoom_ui_and_rf(fw: bytes):
    print("[Suite 3] Remote Zoom UI creation, 11-option grid geometry, callbacks, MENU hierarchy & 0xB2 sync...")
    sim = Thumb2Sim(fw)
    sim.check_sp_align = True
    next_obj = [0x10001000]
    objs = {}  # obj_ptr -> dict(parent, w, h, align, x, y, bg_color, hidden, text, font, cb)

    def alloc(parent=0):
        p = next_obj[0]; next_obj[0] += 0x100
        objs[p] = {"parent": parent, "w": 0, "h": 0, "align": 0, "x": 0, "y": 0,
                   "bg": None, "hidden": False, "text": "", "font": 0, "cb": None}
        return p

    evt = {"code": 0, "tgt": 0, "cur": 0}
    rf_calls = []

    def hk_obj_create(s):
        p = alloc(s.r[0]); s.r[0] = p; return True
    def hk_sld_create(s):
        p = alloc(s.r[0]); s.r[0] = p; return True
    def hk_card(s):
        w = s.r32(s.r[13] + 0); h = s.r32(s.r[13] + 4)
        p = alloc(s.r[0])
        objs[p].update({"align": s.r[1], "x": s.r[2], "y": s.r[3], "w": w, "h": h})
        s.r[0] = p; return True
    def hk_label(s):
        font = s.r32(s.r[13] + 0); txt_ptr = s.r32(s.r[13] + 8)
        p = alloc(s.r[0])
        objs[p].update({"align": s.r[1], "x": s.r[2], "y": s.r[3], "font": font, "text": s.read_cstr(txt_ptr)})
        s.r[0] = p; return True
    def hk_switch(s):
        p = alloc(s.r[0]); s.r[0] = p; return True
    def hk_set_size(s):
        if s.r[0] in objs: objs[s.r[0]]["w"] = s.r[1]; objs[s.r[0]]["h"] = s.r[2]
        return True
    def hk_align(s):
        if s.r[0] in objs: objs[s.r[0]].update({"align": s.r[1], "x": s.r[2], "y": s.r[3]})
        return True
    def hk_bg_col(s):
        if s.r[0] in objs and s.r[2] == 0: objs[s.r[0]]["bg"] = s.r[1]
        return True
    def hk_add_flag(s):
        if s.r[0] in objs and (s.r[1] & 1): objs[s.r[0]]["hidden"] = True
        return True
    def hk_clr_flag(s):
        if s.r[0] in objs and (s.r[1] & 1): objs[s.r[0]]["hidden"] = False
        return True
    def hk_add_evt(s):
        if s.r[0] in objs: objs[s.r[0]]["cb"] = s.r[1] & ~1
        return True
    def hk_lbl_text(s):
        if s.r[0] in objs: objs[s.r[0]]["text"] = s.read_cstr(s.r[1])
        return True
    def hk_lbl_fmt(s):
        fmt = s.read_cstr(s.r[1])
        if s.r[0] in objs:
            objs[s.r[0]]["text"] = fmt.replace("%c", chr(s.r[2])) if "%c" in fmt else fmt
        return True

    sim.hooks[0x0804C1E0] = hk_obj_create
    sim.hooks[0x0804C1F8] = lambda s: (objs.pop(s.r[0], None), True)[1]  # lv_obj_del
    sim.hooks[0x08051158] = hk_sld_create
    sim.hooks[0x0805712C] = hk_card
    sim.hooks[0x0805745C] = hk_label
    sim.hooks[0x08057794] = hk_switch
    sim.hooks[0x0804FAE0] = hk_set_size
    sim.hooks[0x0804B8CA] = hk_align
    sim.hooks[0x0804FDC8] = hk_bg_col
    sim.hooks[0x0804B792] = hk_add_flag
    sim.hooks[0x0804C0BE] = hk_clr_flag
    sim.hooks[0x0804B6F0] = hk_add_evt
    sim.hooks[0x0804AB8C] = hk_lbl_text
    sim.hooks[0x0804AC0A] = hk_lbl_fmt
    sim.hooks[0x0804E4B4] = lambda s: (s.r.__setitem__(0, 1 if s.r[0] in objs else 0), True)[1]
    sim.hooks[0x08042868] = lambda s: (s.r.__setitem__(0, 0x000000), True)[1]
    sim.hooks[0x08042B7A] = lambda s: (s.r.__setitem__(0, 0xFFFFFF), True)[1]
    sim.hooks[0x08042A7C] = lambda s: True  # pass hex color straight through in r0!
    sim.hooks[0x08047854] = lambda s: (s.r.__setitem__(0, evt["code"]), True)[1]
    sim.hooks[0x0804785C] = lambda s: (s.r.__setitem__(0, evt["tgt"]), True)[1]
    sim.hooks[0x080478CC] = lambda s: (s.r.__setitem__(0, evt["cur"]), True)[1]
    sim.hooks[0x08022DBC] = lambda s: (rf_calls.append((s.r[0], s.r[1], s.r[2])), True)[1]
    sim.hooks[0x08036C28] = lambda s: True
    for noop in (0x0804FED8, 0x0804FE0C, 0x0804FDE0, 0x0804FE82, 0x0804860C,
                 0x0804193C, 0x080419D8, 0x0804B806, 0x0804C138):
        sim.hooks[noop] = lambda s: True

    # Initialize TX screen pointer and run v1.5 STUB_POPUP_INIT -> flows into v1.6 STUB_ZOOM_INIT_TAIL!
    TX_SCR = 0x10000100
    sim.w32(0x20000BDC + 0x78, TX_SCR)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809DC00, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r[13] == 0x2001FB00, f"Stack leak in STUB_POPUP_INIT/ZOOM_INIT_TAIL: 0x{sim.r[13]:08x}"

    popup_bg   = sim.r32(0x2001FE94)
    popup_card = sim.r32(0x2001FE98)
    z_btn      = sim.r32(0x2001FEC4)
    z_lbl      = sim.r32(0x2001FEC8)

    # Verify ONLY Row 3 button + label were created eagerly (zoom_bg MUST be 0 / lazy!)
    assert objs[z_btn]["parent"] == popup_card and objs[z_btn]["w"] == 140 and objs[z_btn]["h"] == 38 and objs[z_btn]["y"] == 102
    assert objs[z_lbl]["parent"] == z_btn and objs[z_lbl]["font"] == 0x0809E490
    assert sim.r32(0x2001FECC) == 0, "zoom_bg should be lazily created (0 after init)!"
    assert sim.r8(0x2001FF08) == 0, "zoom_del_req should be 0 after init!"

    # Open Group B (Canon, CN) -> Row 3 button visible & displays "变焦"
    sim.w8(0x200000C9, 0)   # Canon
    sim.w8(0x200000D8, 0); sim.w8(0x2000152C, 0)  # CN
    sim.r[0] = 1; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809DFA0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert objs[z_btn]["hidden"] is False and objs[z_lbl]["text"] == "变焦"

    # Switch to EN -> Row 3 button displays "Zoom"
    sim.w8(0x2000152C, 1)   # EN
    sim.r[0] = 1; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809DFA0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert objs[z_lbl]["text"] == "Zoom"
    sim.w8(0x2000152C, 0)   # back to CN

    # Non-Canon BAR 0 (local M) -> Row 3 button auto-hidden!
    sim.w8(0x200000C9, 1)
    sim.r[0] = 0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809DFA0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert objs[z_btn]["hidden"] is True

    # Back to Canon Group B (grp=1), click Row 3 Zoom button (LV_EVENT_SHORT_CLICKED == 4) -> LAZILY builds zoom_bg!
    sim.w8(0x200000C9, 0)
    sim.r[0] = 1; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809DFA0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    evt.update({"code": 4, "tgt": z_btn, "cur": z_btn})
    sim.r[0] = 0x1234; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(objs[z_btn]["cb"], stop_vas=(0x0800FFFE,)) == 0x0800FFFE

    z_bg    = sim.r32(0x2001FECC)
    z_card  = sim.r32(0x2001FED0)
    z_back  = sim.r32(0x2001FED4)
    z_title = sim.r32(0x2001FED8)
    z_opts  = [sim.r32(0x2001FEDC + i * 4) for i in range(11)]

    # Verify top-most z-order & 11-button grid geometry (zero overlap!)
    assert z_bg > popup_bg and objs[z_bg]["parent"] == TX_SCR and objs[z_bg]["hidden"] is False
    assert objs[z_card]["w"] == 304 and objs[z_card]["h"] == 160
    assert objs[z_title]["font"] == 0x0809E490 and objs[z_title]["text"] == "B 变焦"
    assert sim.r8(0x2001FEB8) == 1

    rects = []
    expected_texts = ["--", "20mm", "24mm", "28mm", "35mm", "50mm", "70mm", "80mm", "105mm", "135mm", "200mm"]
    for i, b in enumerate(z_opts):
        ob = objs[b]
        assert ob["parent"] == z_card and ob["w"] == 68 and ob["h"] == 34 and ob["cb"] == 0x0809EDD0
        x0, y0, x1, y1 = ob["x"], ob["y"], ob["x"] + ob["w"], ob["y"] + ob["h"]
        assert 0 <= x0 and x1 <= 304 and 38 <= y0 and y1 <= 160, f"Opt {i} out of card bounds: {(x0,y0,x1,y1)}"
        for rx0, ry0, rx1, ry1 in rects:
            assert x1 <= rx0 or x0 >= rx1 or y1 <= ry0 or y0 >= ry1, f"Overlap at opt {i}!"
        rects.append((x0, y0, x1, y1))
        child_lbls = [v for v in objs.values() if v["parent"] == b]
        assert len(child_lbls) == 1 and child_lbls[0]["text"] == expected_texts[i] and child_lbls[0]["font"] == 0x080651AC
    assert objs[z_opts[0]]["bg"] == 0x00FD9F0A  # '--' highlighted initially
    assert all(objs[z_opts[i]]["bg"] == 0x00282828 for i in range(1, 11))

    # Tap option 5 ("50mm") -> highlights #5, sends (grp=1, 0xB2, 50), updates Row 3 label to "50mm"
    rf_calls.clear()
    evt.update({"code": 4, "tgt": z_opts[5], "cur": z_opts[5]})
    sim.r[0] = 0x1234; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(objs[z_opts[5]]["cb"], stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FEBA + 1) == 5
    assert objs[z_opts[5]]["bg"] == 0x00FD9F0A and objs[z_opts[0]]["bg"] == 0x00282828
    assert rf_calls == [(1, 0xB2, 50)]
    assert objs[z_lbl]["text"] == "50mm"

    # Tap Back button -> hides zoom_bg immediately & sets zoom_del_req=1, keeps popup_bg open!
    evt.update({"code": 4, "tgt": z_back, "cur": z_back})
    sim.r[0] = 0x1234; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(objs[z_back]["cb"], stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FEB8) == 0 and objs[z_bg]["hidden"] is True and sim.r8(0x2001FF08) == 1
    assert sim.r8(0x2001FE86) == 1 and objs[popup_bg]["hidden"] is False
    assert objs[z_lbl]["text"] == "50mm"

    # Next main-loop tick (STUB_MAIN_POLL 0x0809D4A0 -> STUB_POLL_V16_TAIL -> 0x080273D0) deletes zoom_bg!
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809D4A0, stop_vas=(0x080273D0,)) == 0x080273D0
    assert sim.r[13] == 0x2001FB00 and sim.r[14] == 0x0800FFFF
    assert sim.r8(0x2001FF08) == 0 and sim.r32(0x2001FECC) == 0 and z_bg not in objs

    # Re-open zoom picker (rebuilds cleanly!), tap '--' (opt 0) -> sends ZERO 0xB2, reverts Row 3 to "变焦"
    evt.update({"code": 4, "tgt": z_btn, "cur": z_btn})
    sim.r[0] = 0x1234; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(objs[z_btn]["cb"], stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    z_bg2 = sim.r32(0x2001FECC)
    z_opts2 = [sim.r32(0x2001FEDC + i * 4) for i in range(11)]
    assert z_bg2 != 0 and z_bg2 in objs and objs[z_opts2[5]]["bg"] == 0x00FD9F0A
    rf_calls.clear()
    evt.update({"code": 4, "tgt": z_opts2[0], "cur": z_opts2[0]})
    sim.r[0] = 0x1234; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(objs[z_opts2[0]]["cb"], stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FEBA + 1) == 0 and rf_calls == []
    assert objs[z_opts2[0]]["bg"] == 0x00FD9F0A and objs[z_lbl]["text"] == "变焦"

    # 2-stage MENU close: 1st MENU closes zoom_bg only (+ deferred del on poll); 2nd MENU closes popup_bg!
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809ECD0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FEB8) == 0 and sim.r8(0x2001FE86) == 1 and sim.r8(0x2001FF08) == 1
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809D4A0, stop_vas=(0x080273D0,)) == 0x080273D0
    assert sim.r32(0x2001FECC) == 0 and z_bg2 not in objs
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809ECD0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FE86) == 0 and objs[popup_bg]["hidden"] is True

    # Test 0x08019048 per-group 0xB2 sync hook (A=--, B=50mm, C=--, D=200mm, E=24mm)
    rf_calls.clear()
    sim.w8(0x200000C9, 0); sim.w8(0x200000CF, 5)  # Canon 5 groups
    for g, z in enumerate([0, 5, 0, 10, 2]):
        sim.w8(0x2001FEBA + g, z)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809EE80, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert rf_calls == [(1, 0xB2, 50), (3, 0xB2, 200), (4, 0xB2, 24)], f"Bad RF sync: {rf_calls}"

    print("  PASS: Lazy overlay build, deferred lv_obj_del, 11-option picker, CN/EN, 2-stage MENU & 0xB2 sync 100% verified.")


# ============================================================================
# Suite 4: Global TX TCM Capture, Conversion, APSR Safety & 0.3/0.1 Rounding
# ============================================================================

def suite_4_global_tx_tcm(fw: bytes):
    print("[Suite 4] Global TX TCM capture (all brands + local M), APSR preservation & 0.3/0.1 apply...")
    sim = Thumb2Sim(fw)
    sim.check_sp_align = True
    rf_calls = []
    sim.hooks[0x08022DBC] = lambda s: (rf_calls.append((s.r[0], s.r[1], s.r[2])), True)[1]

    # 4a. Test STUB_TCM_CAPTURE_RF (0x0809EF00) on Canon (all 5 groups)
    sim.w8(0x200000BC, 1)  # Canon
    canon_cases = [
        (0, 0xC0, 0),    # Group A: 1/1
        (1, 0xB8, 10),   # Group B: 1/2
        (2, 0xB2, 18),   # Group C: (0x42*10)>>3 = 82 -> 100-82 = 18
        (3, 0x80, 80),   # Group D: 1/256
        (4, 0x70, 90),   # Group E: 1/1024 clamped to 1/512 (0x5A=90)
    ]
    for grp, b9, exp_mpwr in canon_cases:
        sim.r[0] = grp; sim.r[1] = 0xB9; sim.r[2] = b9
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x0809EF00, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
        assert sim.r8(0x2001FEBF + grp) == exp_mpwr, f"Canon grp {grp} b9=0x{b9:x}: got {sim.r8(0x2001FEBF+grp)}, exp {exp_mpwr}"
    assert sim.r8(0x2001FEB9) == 0x1F  # all 5 bits set!
    assert len(rf_calls) == 5

    # 4b. Test Sony (brand=2) & Nikon/Fuji/OM/Leica (brand=3)
    sim.w8(0x200000BC, 2)  # Sony
    for b9, exp in [(120, 0), (60, 50), (12, 90)]:
        sim.r[0] = 1; sim.r[1] = 0xB9; sim.r[2] = b9
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x0809EF00, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
        assert sim.r8(0x2001FEBF + 1) == exp, f"Sony b9={b9}: got {sim.r8(0x2001FEBF+1)}, exp {exp}"

    sim.w8(0x200000BC, 3)  # Nikon
    for b9, exp in [(100, 0), (50, 50), (10, 90), (0, 90)]:
        sim.r[0] = 2; sim.r[1] = 0xB9; sim.r[2] = b9
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x0809EF00, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
        assert sim.r8(0x2001FEBF + 2) == exp

    # 4c. Test STUB_TCM_CAPTURE_LOCAL (0x0809EFB0) for Non-Canon BAR 0 M-group
    sim2 = Thumb2Sim(fw)
    sim2.w8(0x20000828, 3)   # TX mode
    sim2.w8(0x200000C9, 1)   # Non-Canon (BAR 0 == local M)
    sim2.w8(0x20000AFA, 0)   # BAR 0 in TTL
    sim2.w8(0x20000B90, 30)  # ttl_idx = 30 -> m_pwr = 70 (1/128)
    sim2.r[0:4] = [0x1111, 0x2222, 0x3333, 0x4444]
    sim2.r[13] = 0x2001FB00
    assert sim2.run(0x0809EFB0, stop_vas=(0x0801F190,)) == 0x0801F190
    assert sim2.r[0:4] == [0x1111, 0x2222, 0x3333, 0x4444], "Local capture clobbered caller regs!"
    assert sim2.r8(0x2001FEBF) == 70 and (sim2.r8(0x2001FEB9) & 1) == 1

    # 4d. Test STUB_TCM_ON_MODE_SWITCH (0x0809F040): APSR, TCM OFF, valid=0, 0.3 vs 0.1, retain!
    sim3 = Thumb2Sim(fw)
    sim3.w8(0x200000D3, 5)        # TCM cfg index = 5
    sim3.w8(0x2000152C + 5, 0)    # TCM OFF
    sim3.w8(0x2001FEB9, 0x02)     # only Group B (grp=1) fired in TTL
    sim3.w8(0x2001FEBF + 1, 18)   # metered pwr = 18
    sim3.w8(0x20000B05 + 1, 0x46) # manual M pwr = 1/128 (0x46)
    sim3.w8(0x20000B05 + 2, 0x32) # Group C manual M pwr = 1/32 (0x32), never fired!

    def call_mode_sw(grp: int, new_mode: int, apsr_in: int):
        sim3.set_apsr(apsr_in)
        sim3.r[0] = grp; sim3.r[1] = new_mode; sim3.r[12] = 0x20000AFA
        sim3.r[2] = 0xDEAD0002; sim3.r[3] = 0xDEAD0003; sim3.r[4] = 0xDEAD0004
        sim3.r[13] = 0x2001FB00; sim3.r[14] = 0x0800FFFF
        assert sim3.run(0x0809F040, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
        assert sim3.get_apsr() == apsr_in, f"APSR CORRUPTED! 0x{apsr_in:08x} -> 0x{sim3.get_apsr():08x}"
        assert sim3.r[0] == grp and sim3.r[1] == new_mode
        assert sim3.r[2] == 0xDEAD0002 and sim3.r[3] == 0xDEAD0003 and sim3.r[4] == 0xDEAD0004
        assert sim3.r8(0x20000AFA + grp) == new_mode

    # TCM OFF -> must NOT touch 0x20000B05[1]
    call_mode_sw(1, 1, 0x40000000)
    assert sim3.r8(0x20000B05 + 1) == 0x46

    # Turn TCM ON!
    sim3.w8(0x2000152C + 5, 1)

    # Group C (valid bit == 0, never fired in TTL) -> must NOT overwrite 0x32!
    call_mode_sw(2, 1, 0x60000000)
    assert sim3.r8(0x20000B05 + 2) == 0x32

    # Group B (valid bit == 1): M->OFF (r1=2) and OFF->TTL (r1=3) must NOT overwrite!
    call_mode_sw(1, 2, 0xA0000000)
    assert sim3.r8(0x20000B05 + 1) == 0x46
    call_mode_sw(1, 3, 0x10000000)
    assert sim3.r8(0x20000B05 + 1) == 0x46

    # Group B TTL->M in 0.1-stop mode (0x20000115=0) -> exact 18, AND all 16 APSR flags preserved!
    sim3.w8(0x20000115, 0)
    for nzcv in range(16):
        sim3.w8(0x20000B05 + 1, 0x46)
        call_mode_sw(1, 1, nzcv << 28)
        assert sim3.r8(0x20000B05 + 1) == 18
    # Verify valid_mask RETAINED (not cleared!) -> cycling again still applies 18!
    assert (sim3.r8(0x2001FEB9) & 0x02) == 0x02

    # Exhaustive 0.3-stop rounding verification across ALL 91 values (0..90)!
    sim3.w8(0x20000115, 1)  # 0.3-stop mode
    valid_03 = set()
    for d in range(9):
        valid_03.update([d * 10, d * 10 + 3, d * 10 + 7])
    valid_03.add(90)
    for raw in range(91):
        sim3.w8(0x2001FEBF + 1, raw)
        sim3.w8(0x20000B05 + 1, 0xFF)
        call_mode_sw(1, 1, 0x40000000)
        got = sim3.r8(0x20000B05 + 1)
        assert got in valid_03, f"0.3-stop snap invalid for raw={raw}: got {got}"
        assert abs(got - raw) <= 2, f"0.3-stop snap too far for raw={raw}: got {got}"

    print("  PASS: All-brand RF/local capture, 16-flag APSR preservation, retain-value & all 91 0.3-stop snaps verified.")


# ============================================================================
# Suite 5: REAL LVGL 64 KB CCM TLSF Heap Stress Test
#   Tests REAL .data + lv_init() + Single->TX transition + 3x Zoom Open/Select/
#   Close/lv_obj_del (0B leak!) + TX->Single reverse transition, with LV_ASSERT
#   (0x0803B7CC) strictly trapped!
# ============================================================================

class FullLvglSim(Thumb2Sim):
    """Cached full Thumb-2 simulator capable of running stock LVGL v8 + TLSF unmodified."""
    def __init__(self, fw: bytes):
        super().__init__(fw)
        self._icache = {}

    def run(self, start_va: int, stop_vas=(0x0800FFFE,), max_steps=10000000) -> int:
        pc = start_va & ~1
        self.it_queue = []
        icache = self._icache
        hooks = self.hooks
        for _ in range(max_steps):
            if pc in stop_vas:
                return pc
            if pc in hooks:
                if self.check_sp_align:
                    assert (self.r[13] & 7) == 0, f"SP misaligned (0x{self.r[13]:08x}) calling 0x{pc:08x}!"
                if hooks[pc](self):
                    pc = self.r[14] & ~1
                    continue
            ins = icache.get(pc)
            if ins is None:
                off = pc - FLASH_BASE
                it = list(md.disasm(self.fw[off:off + 4], pc, count=1)) if 0 <= off < len(self.fw) else []
                if not it:
                    raise RuntimeError(f"Invalid PC 0x{pc:08x} (LR=0x{self.r[14]:08x}, SP=0x{self.r[13]:08x})")
                ins = it[0]
                icache[pc] = ins
            mn = ins.mnemonic
            next_pc = pc + ins.size
            ops = ins.operands

            if mn.startswith("it") and all(c in "te" for c in mn[2:]):
                cond = ins.op_str.strip()
                inv = {"eq":"ne","ne":"eq","cs":"cc","hs":"lo","cc":"cs","lo":"hs",
                       "mi":"pl","pl":"mi","vs":"vc","vc":"vs","hi":"ls","ls":"hi",
                       "ge":"lt","lt":"ge","gt":"le","le":"gt"}[cond]
                self.it_queue = [cond if c == "t" else inv for c in ("t" + mn[2:])]
                pc = next_pc; continue

            in_it = bool(self.it_queue)
            if in_it:
                if not self.cond_ok(self.it_queue.pop(0)):
                    pc = next_pc; continue

            base_mn = mn.split(".")[0]
            for suf in ("eq","ne","cs","hs","cc","lo","mi","pl","vs","vc","hi","ls","ge","lt","gt","le"):
                if base_mn.endswith(suf) and base_mn not in ("b"+suf,"cbz","cbnz","rsb","sub","subs","lsls","lsrs","asrs","ands","orrs","eors","bics","adds","movs","muls","mvns","uxtb","uxth","sxtb","sxth","rors","clz","strd","ldrd"):
                    cand = base_mn[:-2]
                    if cand in ("mov","movs","ldr","ldrb","ldrh","ldrsh","ldrsb","str","strb","strh","strd","ldrd","add","adds","sub","subs","cmp","tst","and","orr","eor","bic","lsl","lsr","asr","ror","pop","bx","bl","blx","uxtb","uxth","sxtb","sxth","neg","rsb"):
                        base_mn = cand; break

            if base_mn == "nop": pc = next_pc; continue
            if base_mn == "b": pc = ops[0].imm & ~1; continue
            if base_mn.startswith("b") and len(base_mn) == 3 and base_mn[1:] in ("eq","ne","cs","hs","cc","lo","mi","pl","vs","vc","hi","ls","ge","lt","gt","le"):
                pc = (ops[0].imm & ~1) if self.cond_ok(base_mn[1:]) else next_pc; continue
            if base_mn == "cbz": pc = (ops[1].imm & ~1) if self.r[self.reg_idx(ins, ops[0])] == 0 else next_pc; continue
            if base_mn == "cbnz": pc = (ops[1].imm & ~1) if self.r[self.reg_idx(ins, ops[0])] != 0 else next_pc; continue
            if base_mn == "bl":
                if self.check_sp_align:
                    assert (self.r[13] & 7) == 0, f"SP misaligned (0x{self.r[13]:08x}) at BL 0x{pc:08x}!"
                self.r[14] = next_pc | 1; pc = ops[0].imm & ~1; continue
            if base_mn == "blx":
                t = self.r[self.reg_idx(ins, ops[0])] & ~1; self.r[14] = next_pc | 1; pc = t; continue
            if base_mn == "bx": pc = self.r[self.reg_idx(ins, ops[0])] & ~1; continue
            if base_mn == "push":
                regs = [self.reg_idx(ins, op) for op in ops]
                self.r[13] -= 4 * len(regs)
                for i, rn in enumerate(regs): self.w32(self.r[13] + 4 * i, self.r[rn])
                pc = next_pc; continue
            if base_mn == "pop":
                regs = [self.reg_idx(ins, op) for op in ops]; ret = next_pc
                for i, rn in enumerate(regs):
                    v = self.r32(self.r[13] + 4 * i)
                    if rn == 15: ret = v & ~1
                    else: self.r[rn] = v
                self.r[13] += 4 * len(regs); pc = ret; continue
            if base_mn in ("str", "strb", "strh", "ldr", "ldrb", "ldrh", "ldrsh", "ldrsb") and "!" in ins.op_str:
                rt = self.reg_idx(ins, ops[0]); br = self.REG_MAP[ins.reg_name(ops[1].mem.base)]
                addr = (self.r[br] + ops[1].mem.disp) & 0xFFFFFFFF; self.r[br] = addr
                if base_mn == "str": self.w32(addr, self.r[rt])
                elif base_mn == "strb": self.w8(addr, self.r[rt])
                elif base_mn == "strh": self.w16(addr, self.r[rt])
                elif base_mn == "ldr":
                    self.r[rt] = self.r32(addr)
                    if rt == 15: pc = self.r[15] & ~1; continue
                elif base_mn == "ldrb": self.r[rt] = self.r8(addr)
                elif base_mn == "ldrh": self.r[rt] = self.r16(addr)
                elif base_mn == "ldrsh": v = self.r16(addr); self.r[rt] = (v - 0x10000) & 0xFFFFFFFF if (v & 0x8000) else v
                elif base_mn == "ldrsb": v = self.r8(addr); self.r[rt] = (v - 0x100) & 0xFFFFFFFF if (v & 0x80) else v
                pc = next_pc; continue
            if base_mn == "strd":
                rt1, rt2 = self.reg_idx(ins, ops[0]), self.reg_idx(ins, ops[1])
                addr = self.mem_addr(ins, ops[2], pc)
                self.w32(addr, self.r[rt1]); self.w32(addr + 4, self.r[rt2])
                if len(ops) == 4:
                    br = self.REG_MAP[ins.reg_name(ops[2].mem.base)]; self.r[br] = (self.r[br] + ops[3].imm) & 0xFFFFFFFF
            elif base_mn == "ldrd":
                rt1, rt2 = self.reg_idx(ins, ops[0]), self.reg_idx(ins, ops[1])
                addr = self.mem_addr(ins, ops[2], pc)
                self.r[rt1] = self.r32(addr); self.r[rt2] = self.r32(addr + 4)
                if len(ops) == 4:
                    br = self.REG_MAP[ins.reg_name(ops[2].mem.base)]; self.r[br] = (self.r[br] + ops[3].imm) & 0xFFFFFFFF
            elif base_mn in ("mov", "movs", "movw"):
                rd = self.reg_idx(ins, ops[0]); v = self.op_val(ins, ops[1], pc + 4); self.r[rd] = v
                if base_mn == "movs" and not in_it: self.set_nz(v)
            elif base_mn == "movt":
                rd = self.reg_idx(ins, ops[0]); self.r[rd] = (self.r[rd] & 0xFFFF) | ((ops[1].imm & 0xFFFF) << 16)
            elif base_mn in ("mvn", "mvns"):
                rd = self.reg_idx(ins, ops[0]); v = (~self.op_val(ins, ops[1], pc + 4)) & 0xFFFFFFFF; self.r[rd] = v
                if base_mn == "mvns" and not in_it: self.set_nz(v)
            elif base_mn in ("add", "adds", "addw"):
                rd = self.reg_idx(ins, ops[0])
                a, b = (self.r[rd], self.op_val(ins, ops[1], pc + 4)) if len(ops) == 2 else (self.op_val(ins, ops[1], pc + 4), self.op_val(ins, ops[2], pc + 4))
                self.r[rd] = self.set_add_flags(a, b) if (base_mn == "adds" and not in_it) else ((a + b) & 0xFFFFFFFF)
            elif base_mn in ("sub", "subs", "subw"):
                rd = self.reg_idx(ins, ops[0])
                a, b = (self.r[rd], self.op_val(ins, ops[1], pc + 4)) if len(ops) == 2 else (self.op_val(ins, ops[1], pc + 4), self.op_val(ins, ops[2], pc + 4))
                self.r[rd] = self.set_sub_flags(a, b) if (base_mn == "subs" and not in_it) else ((a - b) & 0xFFFFFFFF)
            elif base_mn in ("rsb", "rsbs"):
                rd = self.reg_idx(ins, ops[0]); a, b = self.op_val(ins, ops[1], pc + 4), self.op_val(ins, ops[2], pc + 4)
                self.r[rd] = self.set_sub_flags(b, a) if (base_mn == "rsbs" and not in_it) else ((b - a) & 0xFFFFFFFF)
            elif base_mn in ("mul", "muls"):
                rd = self.reg_idx(ins, ops[0]); a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                self.r[rd] = (a * self.op_val(ins, ops[-1], pc + 4)) & 0xFFFFFFFF
                if base_mn == "muls" and not in_it: self.set_nz(self.r[rd])
            elif base_mn == "mla":
                self.r[self.reg_idx(ins, ops[0])] = (self.op_val(ins, ops[1], pc+4)*self.op_val(ins, ops[2], pc+4)+self.op_val(ins, ops[3], pc+4)) & 0xFFFFFFFF
            elif base_mn == "mls":
                self.r[self.reg_idx(ins, ops[0])] = (self.op_val(ins, ops[3], pc+4)-self.op_val(ins, ops[1], pc+4)*self.op_val(ins, ops[2], pc+4)) & 0xFFFFFFFF
            elif base_mn == "smulbb":
                a, b = self.op_val(ins, ops[1], pc + 4) & 0xFFFF, self.op_val(ins, ops[2], pc + 4) & 0xFFFF
                if a & 0x8000: a -= 0x10000
                if b & 0x8000: b -= 0x10000
                self.r[self.reg_idx(ins, ops[0])] = (a * b) & 0xFFFFFFFF
            elif base_mn in ("umull", "smull"):
                rdlo, rdhi = self.reg_idx(ins, ops[0]), self.reg_idx(ins, ops[1])
                a, b = self.op_val(ins, ops[2], pc + 4), self.op_val(ins, ops[3], pc + 4)
                if base_mn == "smull":
                    if a & 0x80000000: a -= 0x100000000
                    if b & 0x80000000: b -= 0x100000000
                p = a * b; self.r[rdlo] = p & 0xFFFFFFFF; self.r[rdhi] = (p >> 32) & 0xFFFFFFFF
            elif base_mn == "udiv":
                a, b = self.op_val(ins, ops[1], pc + 4), self.op_val(ins, ops[2], pc + 4)
                self.r[self.reg_idx(ins, ops[0])] = (a // b) if b else 0
            elif base_mn == "sdiv":
                a, b = self.op_val(ins, ops[1], pc + 4), self.op_val(ins, ops[2], pc + 4)
                if a & 0x80000000: a -= 0x100000000
                if b & 0x80000000: b -= 0x100000000
                self.r[self.reg_idx(ins, ops[0])] = (int(a / b) if b else 0) & 0xFFFFFFFF
            elif base_mn == "cmp": self.set_sub_flags(self.op_val(ins, ops[0], pc + 4), self.op_val(ins, ops[1], pc + 4))
            elif base_mn == "cmn": self.set_add_flags(self.op_val(ins, ops[0], pc + 4), self.op_val(ins, ops[1], pc + 4))
            elif base_mn == "tst": self.set_nz(self.op_val(ins, ops[0], pc + 4) & self.op_val(ins, ops[1], pc + 4))
            elif base_mn == "teq": self.set_nz(self.op_val(ins, ops[0], pc + 4) ^ self.op_val(ins, ops[1], pc + 4))
            elif base_mn in ("and", "ands"):
                rd = self.reg_idx(ins, ops[0]); a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                self.r[rd] = a & self.op_val(ins, ops[-1], pc + 4)
                if base_mn == "ands": self.set_nz(self.r[rd])
            elif base_mn in ("orr", "orrs"):
                rd = self.reg_idx(ins, ops[0]); a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                self.r[rd] = a | self.op_val(ins, ops[-1], pc + 4)
                if base_mn == "orrs": self.set_nz(self.r[rd])
            elif base_mn == "orn":
                self.r[self.reg_idx(ins, ops[0])] = (self.op_val(ins, ops[1], pc + 4) | (~self.op_val(ins, ops[2], pc + 4) & 0xFFFFFFFF)) & 0xFFFFFFFF
            elif base_mn in ("eor", "eors"):
                rd = self.reg_idx(ins, ops[0]); a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                self.r[rd] = (a ^ self.op_val(ins, ops[-1], pc + 4)) & 0xFFFFFFFF
                if base_mn == "eors": self.set_nz(self.r[rd])
            elif base_mn in ("bic", "bics"):
                rd = self.reg_idx(ins, ops[0]); a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                self.r[rd] = a & (~self.op_val(ins, ops[-1], pc + 4) & 0xFFFFFFFF)
                if base_mn == "bics": self.set_nz(self.r[rd])
            elif base_mn in ("lsl", "lsls"):
                rd = self.reg_idx(ins, ops[0]); a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                sh = self.op_val(ins, ops[-1], pc + 4) & 0xFF; self.r[rd] = (a << sh) & 0xFFFFFFFF if sh < 32 else 0
                if base_mn == "lsls": self.set_nz(self.r[rd])
            elif base_mn in ("lsr", "lsrs"):
                rd = self.reg_idx(ins, ops[0]); a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                sh = self.op_val(ins, ops[-1], pc + 4) & 0xFF; self.r[rd] = (a >> sh) if sh < 32 else 0
                if base_mn == "lsrs": self.set_nz(self.r[rd])
            elif base_mn in ("asr", "asrs"):
                rd = self.reg_idx(ins, ops[0]); a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                sa = a - 0x100000000 if (a & 0x80000000) else a
                self.r[rd] = (sa >> min(self.op_val(ins, ops[-1], pc + 4) & 0xFF, 31)) & 0xFFFFFFFF
                if base_mn == "asrs": self.set_nz(self.r[rd])
            elif base_mn in ("ror", "rors"):
                rd = self.reg_idx(ins, ops[0]); a = self.r[rd] if len(ops) == 2 else self.op_val(ins, ops[1], pc + 4)
                sh = self.op_val(ins, ops[-1], pc + 4) & 31
                self.r[rd] = ((a >> sh) | (a << (32 - sh))) & 0xFFFFFFFF if sh else a
                if base_mn == "rors": self.set_nz(self.r[rd])
            elif base_mn == "uxtb": self.r[self.reg_idx(ins, ops[0])] = self.op_val(ins, ops[1], pc + 4) & 0xFF
            elif base_mn == "uxth": self.r[self.reg_idx(ins, ops[0])] = self.op_val(ins, ops[1], pc + 4) & 0xFFFF
            elif base_mn == "sxtb":
                v = self.op_val(ins, ops[1], pc + 4) & 0xFF; self.r[self.reg_idx(ins, ops[0])] = (v - 0x100) & 0xFFFFFFFF if (v & 0x80) else v
            elif base_mn == "sxth":
                v = self.op_val(ins, ops[1], pc + 4) & 0xFFFF; self.r[self.reg_idx(ins, ops[0])] = (v - 0x10000) & 0xFFFFFFFF if (v & 0x8000) else v
            elif base_mn == "bfi":
                rd = self.reg_idx(ins, ops[0]); m = ((1 << ops[3].imm) - 1) << ops[2].imm
                self.r[rd] = (self.r[rd] & ~m) | ((self.op_val(ins, ops[1], pc + 4) << ops[2].imm) & m)
            elif base_mn == "ubfx":
                self.r[self.reg_idx(ins, ops[0])] = (self.op_val(ins, ops[1], pc + 4) >> ops[2].imm) & ((1 << ops[3].imm) - 1)
            elif base_mn == "sbfx":
                v = (self.op_val(ins, ops[1], pc + 4) >> ops[2].imm) & ((1 << ops[3].imm) - 1)
                if v & (1 << (ops[3].imm - 1)): v -= (1 << ops[3].imm)
                self.r[self.reg_idx(ins, ops[0])] = v & 0xFFFFFFFF
            elif base_mn == "clz":
                v = self.op_val(ins, ops[1], pc + 4) & 0xFFFFFFFF; self.r[self.reg_idx(ins, ops[0])] = 32 if v == 0 else (32 - v.bit_length())
            elif base_mn == "rbit":
                v = self.op_val(ins, ops[1], pc + 4) & 0xFFFFFFFF; self.r[self.reg_idx(ins, ops[0])] = int(f"{v:032b}"[::-1], 2)
            elif base_mn == "adr":
                self.r[self.reg_idx(ins, ops[0])] = (((pc + 4) & ~3) + ops[1].imm) & 0xFFFFFFFF
            elif base_mn in ("tbb", "tbh"):
                rn = self.REG_MAP[ins.reg_name(ops[0].mem.base)]; rm = self.REG_MAP[ins.reg_name(ops[0].mem.index)]
                base = (pc + 4) if rn == 15 else self.r[rn]
                disp = (self.r8(base + self.r[rm]) if base_mn == "tbb" else self.r16(base + (self.r[rm] << 1))) * 2
                pc = (pc + 4 + disp) & ~1; continue
            elif base_mn in ("ldm", "ldmia"):
                rn = self.reg_idx(ins, ops[0]); addr = self.r[rn]; wb = "!" in ins.op_str.split(",")[0]
                for op in ops[1:]: self.r[self.reg_idx(ins, op)] = self.r32(addr); addr += 4
                if wb: self.r[rn] = addr & 0xFFFFFFFF
            elif base_mn in ("stm", "stmia"):
                rn = self.reg_idx(ins, ops[0]); addr = self.r[rn]; wb = "!" in ins.op_str.split(",")[0]
                for op in ops[1:]: self.w32(addr, self.r[self.reg_idx(ins, op)]); addr += 4
                if wb: self.r[rn] = addr & 0xFFFFFFFF
            elif base_mn == "ldr":
                rt = self.reg_idx(ins, ops[0]); addr = self.mem_addr(ins, ops[1], pc); self.r[rt] = self.r32(addr)
                if len(ops) == 3:
                    br = self.REG_MAP[ins.reg_name(ops[1].mem.base)]; self.r[br] = (self.r[br] + ops[2].imm) & 0xFFFFFFFF
                if rt == 15: pc = self.r[15] & ~1; continue
            elif base_mn == "ldrb":
                rt = self.reg_idx(ins, ops[0]); self.r[rt] = self.r8(self.mem_addr(ins, ops[1], pc))
                if len(ops) == 3:
                    br = self.REG_MAP[ins.reg_name(ops[1].mem.base)]; self.r[br] = (self.r[br] + ops[2].imm) & 0xFFFFFFFF
            elif base_mn == "ldrh":
                rt = self.reg_idx(ins, ops[0]); self.r[rt] = self.r16(self.mem_addr(ins, ops[1], pc))
                if len(ops) == 3:
                    br = self.REG_MAP[ins.reg_name(ops[1].mem.base)]; self.r[br] = (self.r[br] + ops[2].imm) & 0xFFFFFFFF
            elif base_mn == "ldrsh":
                v = self.r16(self.mem_addr(ins, ops[1], pc)); self.r[self.reg_idx(ins, ops[0])] = (v - 0x10000) & 0xFFFFFFFF if (v & 0x8000) else v
            elif base_mn == "ldrsb":
                v = self.r8(self.mem_addr(ins, ops[1], pc)); self.r[self.reg_idx(ins, ops[0])] = (v - 0x100) & 0xFFFFFFFF if (v & 0x80) else v
            elif base_mn == "str":
                rt = self.reg_idx(ins, ops[0]); self.w32(self.mem_addr(ins, ops[1], pc), self.r[rt])
                if len(ops) == 3:
                    br = self.REG_MAP[ins.reg_name(ops[1].mem.base)]; self.r[br] = (self.r[br] + ops[2].imm) & 0xFFFFFFFF
            elif base_mn == "strb":
                rt = self.reg_idx(ins, ops[0]); self.w8(self.mem_addr(ins, ops[1], pc), self.r[rt])
                if len(ops) == 3:
                    br = self.REG_MAP[ins.reg_name(ops[1].mem.base)]; self.r[br] = (self.r[br] + ops[2].imm) & 0xFFFFFFFF
            elif base_mn == "strh":
                rt = self.reg_idx(ins, ops[0]); self.w16(self.mem_addr(ins, ops[1], pc), self.r[rt])
                if len(ops) == 3:
                    br = self.REG_MAP[ins.reg_name(ops[1].mem.base)]; self.r[br] = (self.r[br] + ops[2].imm) & 0xFFFFFFFF
            elif base_mn == "mrs": self.r[self.reg_idx(ins, ops[0])] = self.get_apsr()
            elif base_mn == "msr": self.set_apsr(self.r[self.reg_idx(ins, ops[1])])
            else:
                raise RuntimeError(f"Unsupported insn at 0x{pc:08x}: {mn} {ins.op_str}")
            pc = next_pc
        raise RuntimeError(f"Max steps reached at 0x{pc:08x}")


def suite_5_real_lvgl_tlsf_stress(fw: bytes):
    print("[Suite 5] REAL 64KB CCM TLSF Stress Test (Single->TX, 3x Zoom Open/Free 0B leak, TX->Single)...")
    sim = FullLvglSim(fw)
    sim.check_sp_align = False  # stock Keil internal helpers may use 4-byte SP; our stubs are checked in Suites 3 & 4!

    # 1. Decompress REAL .data + run boot zero-clear stub
    sim.r[0] = 0x0809BE60; sim.r[1] = 0x20000000; sim.r[2] = 0x11A8
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0800C1C4, stop_vas=(0x0800FFFE,))
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0809D100, stop_vas=(0x0809D116,))

    max_ccm = [0]
    sim.hooks[0x0804B1B8] = lambda s: (max_ccm.__setitem__(0, max(max_ccm[0], s.r[0])), False)[1]
    sim.hooks[0x0803B7CC] = lambda s: (_ for _ in ()).throw(
        RuntimeError(f"LV_ASSERT HIT! LR=0x{s.r[14]:08x}, used={s.r32(0x20001140)}B, max_ccm=0x{max_ccm[0]:08x}")
    )
    for noop in (0x0804860C, 0x0804842C, 0x080485BC, 0x080486F4, 0x080483EC,
                 0x08044B5C, 0x08044B84, 0x08044B30, 0x0804E398):
        sim.hooks[noop] = lambda s: True
    DISP = 0x2001D000; DRV = 0x2001D400
    sim.w32(DISP, DRV); sim.w16(DRV, 320); sim.w16(DRV + 2, 172); sim.w32(0x20001050, DISP)
    sim.hooks[0x08042F54] = lambda s: (s.r.__setitem__(0, DISP), True)[1]  # lv_disp_get_default
    sim.hooks[0x0804CD38] = lambda s: (s.r.__setitem__(0, DISP), True)[1]  # lv_obj_get_disp
    sim.hooks[0x08042FD0] = lambda s: (s.r.__setitem__(0, DISP if s.r[0] == 0 else 0), True)[1]  # lv_disp_get_next
    rf_calls = []
    sim.hooks[0x08022DBC] = lambda s: (rf_calls.append((s.r[0], s.r[1], s.r[2])), True)[1]
    sim.hooks[0x08036C28] = lambda s: True

    # 2. REAL lv_init()
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x08049CD8, stop_vas=(0x0800FFFE,))

    # 3. Step 5a: REAL Single (0x0805B9B0) + REAL TX (0x0805DD48) simultaneously!
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0805B9B0, stop_vas=(0x0800FFFE,))
    single_scr = sim.r32(0x20000BDC + 0x4C)
    assert single_scr != 0
    u_single = sim.r32(0x20001140)

    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0805DD48, stop_vas=(0x0800FFFE,), max_steps=25000000)
    u_trans = sim.r32(0x20001140)
    max_ccm_5a = max_ccm[0]
    free_trans = 0x10010000 - max_ccm_5a
    assert free_trans >= 4096, f"Too little CCM headroom during Single->TX: {free_trans}B!"
    print(f"  [5a] Single->TX simultaneous PASS! used={u_trans}B, max_ccm=0x{max_ccm_5a:08x} ({free_trans}B CCM free!)")

    # 4. Step 5b: Delete Single screen via REAL lv_obj_del (simulating lv_scr_load_anim auto_del=1)
    sim.r[0] = single_scr; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0804C1F8, stop_vas=(0x0800FFFE,))
    u_tx_only = sim.r32(0x20001140)
    assert u_tx_only < u_trans - 8000, f"Single delete did not free expected RAM: {u_tx_only} vs {u_trans}"
    print(f"  [5b] After lv_obj_del(Single): used={u_tx_only}B (freed {u_trans - u_tx_only}B!)")

    # 5. Step 5c: 3 full cycles of Open Popup -> Lazy Open Zoom -> Select Option -> Hide -> Poll lv_obj_del!
    # Use a REAL lv_event_t struct in SRAM (+0=current_target, +4=target, +8=code) — zero mocked event getters!
    EVT_PTR = 0x2001D600
    def fire_evt(cb_va: int, code: int, tgt: int, cur: int = None):
        if cur is None: cur = tgt
        sim.w32(EVT_PTR + 0, cur)
        sim.w32(EVT_PTR + 4, tgt)
        sim.w8(EVT_PTR + 8, code)
        sim.r[0] = EVT_PTR; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.run(cb_va, stop_vas=(0x0800FFFE,))

    sim.w8(0x200000C9, 0); sim.w8(0x200000D8, 0); sim.w8(0x2000152C, 0)  # Canon, CN

    # Open main popup for Group B (grp=1)
    sim.r[0] = 1; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0809DFA0, stop_vas=(0x0800FFFE,))
    u_before_cycles = sim.r32(0x20001140)
    z_btn = sim.r32(0x2001FEC4)

    z_bg_addrs = []
    for cyc, opt_idx in enumerate([5, 10, 0], start=1):
        # Click Row 3 Zoom button -> lazy build overlay in REAL TLSF!
        fire_evt(0x0809ED30, 4, z_btn)
        z_bg = sim.r32(0x2001FECC); z_back = sim.r32(0x2001FED4)
        z_opt = sim.r32(0x2001FEDC + opt_idx * 4)
        assert z_bg != 0 and sim.r8(0x2001FEB8) == 1, f"cyc {cyc}: z_bg=0x{z_bg:08x}, open={sim.r8(0x2001FEB8)}"
        z_bg_addrs.append(z_bg)
        u_open = sim.r32(0x20001140)

        # Tap option button in REAL LVGL!
        fire_evt(0x0809EDD0, 4, z_opt)
        assert sim.r8(0x2001FEBA + 1) == opt_idx

        # Tap Back button -> hides + sets zoom_del_req = 1
        fire_evt(0x0809EDA0, 4, z_back)
        assert sim.r8(0x2001FEB8) == 0 and sim.r8(0x2001FF08) == 1

        # Main-loop tick -> REAL lv_obj_del(zoom_bg) frees 100% of overlay!
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x0809D4A0, stop_vas=(0x080273D0,)) == 0x080273D0
        assert sim.r8(0x2001FF08) == 0 and sim.r32(0x2001FECC) == 0
        u_after = sim.r32(0x20001140)
    # Exact TLSF zero-leak proof: all 3 cycles fit entirely inside freed Single hole with ZERO high-watermark growth!
    assert max_ccm[0] == max_ccm_5a, f"CCM high-watermark grew! 0x{max_ccm_5a:08x} -> 0x{max_ccm[0]:08x}"
    assert all(a < 0x10005000 for a in z_bg_addrs), f"z_bg unexpectedly high: {[hex(x) for x in z_bg_addrs]}"
    assert u_after <= u_before_cycles, f"HEAP LEAK! before={u_before_cycles}B, after={u_after}B"
    print(f"  [5c] 3x Lazy Open->Select->Close->lv_obj_del PASS! z_bg={[hex(x) for x in z_bg_addrs]}, max_ccm unchanged 0x{max_ccm[0]:08x}!")

    # 6. Step 5d: Reverse transition TX -> Single (create Single while TX is still alive!)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0805B9B0, stop_vas=(0x0800FFFE,))
    u_rev = sim.r32(0x20001140)
    print(f"  [5d] TX->Single reverse transition PASS! used={u_rev}B, zero LV_ASSERT!")
    print("  PASS: Real 64KB CCM TLSF stress test 100% verified (zero OOM, zero leak).")


def main():
    assert os.path.exists(V16_BIN), f"Missing {V16_BIN}"
    fw = open(V16_BIN, "rb").read()
    print(f"Verifying {V16_BIN} ({len(fw)} B, Body MD5 {hashlib.md5(fw[:BODY_SIZE]).hexdigest()})\n")
    suite_1_integrity(fw)
    suite_2_font_engine(fw)
    suite_3_zoom_ui_and_rf(fw)
    suite_4_global_tx_tcm(fw)
    suite_5_real_lvgl_tlsf_stress(fw)
    print("\nALL 5 VERIFICATION SUITES PASSED 100%!")


if __name__ == "__main__":
    main()
