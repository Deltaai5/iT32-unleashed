import sys
import struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB

BIN_PATH = "iT32_V1.18.bin"
IT32_BASE = 0x0800C000
X5_BASE = 0x08002000

with open(BIN_PATH, "rb") as f:
    DATA = f.read()

MD = Cs(CS_ARCH_ARM, CS_MODE_THUMB)

def disasm_region(data, start_off, length, base):
    code = data[start_off:start_off + length]
    for ins in MD.disasm(code, base + start_off):
        extra = ""
        if ins.mnemonic.startswith("ldr") and "[pc," in ins.op_str:
            try:
                imm_str = ins.op_str.split("#")[1].split("]")[0]
                imm = int(imm_str, 0)
                pc_aligned = ((ins.address + 4) & ~3) + imm
                poff = pc_aligned - base
                if 0 <= poff <= len(data) - 4:
                    val = struct.unpack_from("<I", data, poff)[0]
                    extra = f"  ; =0x{val:08x}"
                    if base <= val < base + len(data):
                        soff = val - base
                        s = data[soff:soff+40].split(b"\x00")[0]
                        if len(s) >= 2 and all(32 <= b < 127 for b in s):
                            extra += f' "{s.decode()}"'
            except Exception:
                pass
        elif ins.mnemonic.startswith("adr"):
            try:
                imm_str = ins.op_str.split("#")[1]
                target = int(imm_str, 0)
                if base <= target < base + len(data):
                    soff = target - base
                    s = data[soff:soff+40].split(b"\x00")[0]
                    if len(s) >= 2 and all(32 <= b < 127 for b in s):
                        extra = f'  ; "{s.decode()}"'
            except Exception:
                pass
        print(f"  0x{ins.address:08x} (f:0x{ins.address-base:06x}): {ins.mnemonic:<10} {ins.op_str:<32}{extra}")

def find_u32_refs(data, target_va, base=IT32_BASE, limit=0x90300):
    pat = struct.pack("<I", target_va)
    hits = []
    p = 0
    while True:
        p = data.find(pat, p, limit)
        if p == -1:
            break
        hits.append(p)
        p += 1
    return hits

def find_code_refs_to_pool(data, target_va, base=IT32_BASE, limit=0x58000):
    pool_offs = find_u32_refs(data, target_va, base, limit)
    results = []
    for poff in pool_offs:
        pva = base + poff
        # scan up to 0x410 bytes before poff for pc-relative ldr loading pva
        start = max(0x280, poff - 0x410)
        for ins in MD.disasm(data[start:poff], base + start):
            if ins.mnemonic.startswith("ldr") and "[pc," in ins.op_str:
                try:
                    imm_str = ins.op_str.split("#")[1].split("]")[0]
                    imm = int(imm_str, 0)
                    target = ((ins.address + 4) & ~3) + imm
                    if target == pva:
                        results.append((ins.address, pva))
                except Exception:
                    pass
    return results

if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "dis":
        off = int(sys.argv[2], 0)
        length = int(sys.argv[3], 0)
        base = int(sys.argv[4], 0) if len(sys.argv) > 4 else IT32_BASE
        # If addr >= 0x08000000, convert to file offset for iT32
        if off >= base:
            off -= base
        disasm_region(DATA, off, length, base)
    elif cmd == "dis_sub":
        sub_off = int(sys.argv[2], 0)
        sub_len = int(sys.argv[3], 0)
        rel_off = int(sys.argv[4], 0)
        length = int(sys.argv[5], 0)
        sub_data = DATA[sub_off:sub_off+sub_len]
        if rel_off >= X5_BASE:
            rel_off -= X5_BASE
        disasm_region(sub_data, rel_off, length, X5_BASE)
    elif cmd == "xref":
        va = int(sys.argv[2], 0)
        hits = find_u32_refs(DATA, va)
        print(f"Literal refs to 0x{va:08x}: {[f'f:0x{h:x} (VA 0x{h+IT32_BASE:08x})' for h in hits]}")
    elif cmd == "hex":
        off = int(sys.argv[2], 0)
        length = int(sys.argv[3], 0)
        if off >= IT32_BASE:
            off -= IT32_BASE
        for i in range(off, off + length, 16):
            chunk = DATA[i:i+16]
            hx = " ".join(f"{b:02x}" for b in chunk)
            asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            print(f"  0x{IT32_BASE+i:08x} (f:0x{i:06x}): {hx:<48} {asc}")
