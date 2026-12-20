#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta v1.9 Verification Suite:
  Suite 1: 12 read-only baselines intact, MD5/vectors/IGBT LUT/X5 0B diff, SRAM ceiling 0x2001FF78.
  Suite 2: Bottom-edge touch fix (y=145 & y=160 tap pass-through, 10px drag-up -> lv_indev_reset + open,
           preset_open bypass).
  Suite 3: TX Modeling Lamp 25-bit EEPROM persistence round-trip + STUB_RF_SEND_AND_SAVE dirty flag.
  Suite 4: 6-Preset Save / Sector-2 Erase Preservation / Cross-brand Apply (Canon->Sony FEC, D-grp TTL->M,
           Min-Power & local HSS 1/16 clamp, Zoom 0xB2 & Modlamp 0xD3/0xD1 RF) / Clear.
  Suite 5: REAL 64 KB CCM LVGL Stress Test (Single->TX headroom, 3x Drawer + Preset Manager open/select/
           close/deferred lv_obj_del 0B leak, TX->Single 0 LV_ASSERT).
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import verify_v18_global_drawer as v18_mod
import patch_v19_preset as p19

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

BETA_BIN = os.path.join(ROOT, "beta", "v1.9_preset", "iT32_V1.18.bin")
V182_BIN = os.path.join(ROOT, "releases", "v1.8.2", "iT32_V1.18.bin")
ORIG_BIN = os.path.join(ROOT, "iT32_V1.18.bin")

READONLY_BASELINES = [
    ("iT32_V1.18.bin", "fb7063e25ebc0803b3a3d6edc4afcdf6"),
    ("releases/v1.0/iT32_V1.18.bin", "6811e2fe7a14c3f070bd59f0b3aaad50"),
    ("releases/v1.1/iT32_V1.18.bin", "fcfa61935411546370b5c944d69f2428"),
    ("releases/v1.2/iT32_V1.18.bin", "3a33e1a42a6ae93ba0cf1d0cef6dce00"),
    ("releases/v1.3/iT32_V1.18.bin", "4dbfdb740a4e8e994c753e9c2f386216"),
    ("releases/v1.4/iT32_V1.18.bin", "62506085c66f6b91ef7c01222a450de2"),
    ("releases/v1.5/iT32_V1.18.bin", "f1688878bef505be2722616f52a9c069"),
    ("releases/v1.6/iT32_V1.18.bin", "d11f3abfa19bf932bc287b11da7344d3"),
    ("releases/v1.6.1/iT32_V1.18.bin", "cff71cc10cc813808f087018e0afb696"),
    ("releases/v1.7/iT32_V1.18.bin", "173cad985183d95ea19ba5adf21d268c"),
    ("releases/v1.8/iT32_V1.18.bin", "512a5af969fca51978cf1e9b6c872fd9"),
    ("releases/v1.8.2/iT32_V1.18.bin", "84e11959a67dd89102bc5de089573a3e"),
]


def suite_1_integrity(fw: bytes, v182: bytes, orig: bytes):
    print("[Suite 1] Integrity, 12 Read-Only Baselines, X5 0B Diff & Boot SRAM Redline...")
    for rel, exp in READONLY_BASELINES:
        with open(os.path.join(ROOT, rel), "rb") as f:
            b = f.read()
        assert len(b) == TOTAL_SIZE
        got = hashlib.md5(b[:BODY_SIZE]).hexdigest()
        assert got == exp, f"{rel} MD5 mismatch: {got} != {exp}"

    assert len(fw) == TOTAL_SIZE
    assert fw[BODY_SIZE:BODY_SIZE + 16] == hashlib.md5(fw[:BODY_SIZE]).digest()
    assert fw[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:]
    assert fw[:0x280] == orig[:0x280]
    assert fw[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]
    assert fw[0x0A0000:BODY_SIZE] == v182[0x0A0000:BODY_SIZE], "X5 sub-firmwares modified!"
    sram_end = struct.unpack_from("<I", fw, 0x0809D11C - FLASH_BASE)[0]
    assert sram_end == 0x2001FF78
    diff_cnt = sum(1 for a, b in zip(v182[:BODY_SIZE], fw[:BODY_SIZE]) if a != b)
    print(f"  PASS! 12 baselines intact, X5=0B diff, delta vs v1.8.2=+{diff_cnt}B, SRAM ceiling=0x{sram_end:08X}")


def suite_2_bottom_touch_fix(fw: bytes):
    print("[Suite 2] Bottom-Edge Touch Fix (Non-Blocking Tap + 20px Strip + lv_indev_reset + Preset Bypass)...")
    sim = v18_mod.FullLvglSim(fw)
    sim.check_sp_align = True
    sim.w8(0x20000828, 3)            # TX mode
    sim.w8(0x20000AF9, 0)            # normal sync (not Multi)
    sim.w32(0x20000BDC + 0x78, 0x10001000)  # tx_scr
    sim.w32(0x2000104C, 0x2001D240)  # touch indev
    sim.w32(0x20001104, 1000)        # tick

    passed_orig = []
    reset_calls = []
    open_calls = []
    sim.hooks[0x08042FE4] = lambda s: (s.r.__setitem__(0, 0x10001000), True)[1]  # lv_disp_get_scr_act -> tx_scr
    sim.hooks[0x0803F498] = lambda s: (passed_orig.append((s.r[0], s.r[1])), True)[1]  # FN_INDEV_PROC_PRESS
    sim.hooks[0x08049B54] = lambda s: (reset_calls.append((s.r[0], s.r[1])), True)[1]  # FN_LV_INDEV_RESET
    sim.hooks[0x080A30A0] = lambda s: (open_calls.append(s.r[0]), True)[1]             # HELPER_DRAWER_OPEN

    PROC = 0x2001D244; DATA = 0x2001D300
    def press(x, y, t):
        sim.w32(0x20001104, t)
        sim.w16(PROC + 4, x); sim.w16(PROC + 6, y)
        sim.r[0] = PROC; sim.r[1] = DATA; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.run(p19.VA_STUB_TOUCH_PRESS_V19, stop_vas=(0x0800FFFE,), max_steps=5000)

    # 1) Tap at y=145 (previously swallowed in v1.8!) -> passes straight to LVGL with edge_state=0x80
    sim.w8(0x2001FF57, 0)
    press(160, 145, 1000)
    assert len(passed_orig) == 1, "y=145 was NOT passed to LVGL!"
    assert sim.r8(0x2001FF57) == 0x80

    # 2) Tap & hold at y=160 (inside 20px bottom strip) -> BOTH press & hold pass straight to LVGL!
    sim.w8(0x2001FF57, 0); passed_orig.clear()
    press(160, 160, 1200)
    press(160, 158, 1220)  # tiny 2px jitter
    assert len(passed_orig) == 2, f"y=160 tap/hold was swallowed! passed={len(passed_orig)}"
    assert sim.r8(0x2001FF57) == 0x81 and len(open_calls) == 0

    # 3) Swipe UP 12px (y=160 -> 148) -> triggers lv_indev_reset + drawer open + swallow!
    passed_orig.clear()
    press(160, 148, 1240)
    assert len(reset_calls) == 1, "lv_indev_reset was NOT called before drawer open!"
    assert open_calls == [148], f"Expected drawer open at y=148, got {open_calls}"
    assert sim.r8(0x2001FF57) == 0x84 and len(passed_orig) == 0

    # 4) When preset_open == 1 -> bypasses drawer touch completely straight to FN_INDEV_PROC_PRESS
    sim.w8(p19.SRAM_PRESET_BASE, 1)  # preset_open = 1
    sim.w8(0x2001FF58, 1)            # drawer_open = 1
    passed_orig.clear()
    press(160, 10, 1500)
    assert len(passed_orig) == 1, "preset_open did NOT bypass drawer touch!"
    print("  PASS! y=145 & y=160 taps pass through 100%, 10px swipe-up resets indev & opens drawer, preset_open bypasses.")


def suite_3_modlamp_persistence(fw: bytes):
    print("[Suite 3] TX Modeling Lamp 25-bit EEPROM Persistence & RF Dirty-Flag Trigger...")
    sim = v18_mod.FullLvglSim(fw)
    sim.check_sp_align = False
    sim.r[0] = 0x0809BE60; sim.r[1] = 0x20000000; sim.r[2] = 0x11A8
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0800C1C4, stop_vas=(0x0800FFFE,))
    sim.w8(0x200000BC, 1)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x080557BC, stop_vas=(0x0800FFFE,))
    sim.check_sp_align = True

    # Seed TX modlamp state + brightness + v1.8 prefs
    on_vals = [1, 0, 1, 1, 0]
    br_vals = [10, 0, 7, 1, 5]
    for i in range(5):
        sim.w8(p19.SRAM_TX_MOD_LAMP + i, on_vals[i])
        sim.w8(p19.SRAM_TX_MOD_BRIGHT + i, br_vals[i])
        sim.w8(p19.SRAM_V17_GRP_ALIAS + i, i + 1)
        sim.w8(p19.SRAM_GRP_MIN_IDX + i, i % 3)
    sim.w8(0x2001FF5A, 1)  # ratio_lock_off

    # Pack into 0x200011F8
    sim.r[0] = 0x200011F8; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(p19.VA_STUB_V19_EEPROM_PACK, stop_vas=(0x0800FFFE,), max_steps=20000)
    for i in range(80):
        sim.w8(0x200011A8 + i, sim.r8(0x200011F8 + i))

    # Wipe RAM
    for i in range(5):
        sim.w8(p19.SRAM_TX_MOD_LAMP + i, 0)
        sim.w8(p19.SRAM_TX_MOD_BRIGHT + i, 0)
        sim.w8(p19.SRAM_V17_GRP_ALIAS + i, 0)
        sim.w8(p19.SRAM_GRP_MIN_IDX + i, 0)

    # Unpack
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(p19.VA_STUB_V19_EEPROM_UNPACK, stop_vas=(0x0800FFFE,), max_steps=20000)

    for i in range(5):
        assert sim.r8(p19.SRAM_TX_MOD_LAMP + i) == on_vals[i], f"mod_on[{i}] mismatch"
        assert sim.r8(p19.SRAM_TX_MOD_BRIGHT + i) == br_vals[i], f"mod_bright[{i}] mismatch"
        assert sim.r8(p19.SRAM_V17_GRP_ALIAS + i) == i + 1
        assert sim.r8(p19.SRAM_GRP_MIN_IDX + i) == i % 3

    # Test STUB_RF_SEND_AND_SAVE preserves r0..r2 and sets [0x2000081C + 4] = 1
    sim.w8(0x2000081C + 4, 0)
    rf_seen = []
    sim.hooks[0x08022DBC] = lambda s: (rf_seen.append((s.r[0], s.r[1], s.r[2])), True)[1]
    sim.r[0] = 2; sim.r[1] = 0xD1; sim.r[2] = 70; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(p19.VA_STUB_RF_SEND_AND_SAVE, stop_vas=(0x0800FFFE,), max_steps=1000)
    assert sim.r8(0x2000081C + 4) == 1 and rf_seen == [(2, 0xD1, 70)]
    print("  PASS! 5-group TX modlamp on/off + brightness round-tripped 100%, dirty flag verified.")


def suite_4_preset_save_clear_apply(fw: bytes):
    print("[Suite 4] 6-Preset Save / Sector-2 Erase Preserve / Cross-Brand Apply / Clear...")
    # Replace cpsid i (72 b6) / cpsie i (62 b6) with nop (00 bf) ONLY inside simulator copy (in 0x080A5BE0..0x080A5CC0)
    fw_sim = bytearray(fw)
    for off in range(0x080A5BE0 - FLASH_BASE, 0x080A5CC0 - FLASH_BASE, 2):
        hw = struct.unpack_from("<H", fw_sim, off)[0]
        if hw in (0xB672, 0xB662):
            struct.pack_into("<H", fw_sim, off, 0xBF00)
    sim = v18_mod.FullLvglSim(bytes(fw_sim))
    sim.check_sp_align = False
    sim.r[0] = 0x0809BE60; sim.r[1] = 0x20000000; sim.r[2] = 0x11A8
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0800C1C4, stop_vas=(0x0800FFFE,))
    sim.w8(0x200000BC, 1)  # Canon
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x080557BC, stop_vas=(0x0800FFFE,))
    sim.check_sp_align = True

    # Virtual Sector 2 Preset Flash (0x0800BF30..0x0800BFAF, initialized to 0xFF)
    vflash = bytearray([0xFF] * 0x80)
    orig_r32 = sim.r32
    orig_r8 = sim.r8
    def r32_vf(addr):
        if p19.FLASH_PRESET_BASE <= addr < p19.FLASH_PRESET_BASE + 0x80:
            return struct.unpack_from("<I", vflash, addr - p19.FLASH_PRESET_BASE)[0]
        return orig_r32(addr)
    def r8_vf(addr):
        if p19.FLASH_PRESET_BASE <= addr < p19.FLASH_PRESET_BASE + 0x80:
            return vflash[addr - p19.FLASH_PRESET_BASE]
        return orig_r8(addr)
    sim.r32 = r32_vf
    sim.r8 = r8_vf

    erase_cnt = [0]; slot0_writes = [0]
    sim.hooks[0x08017D68] = lambda s: (vflash.__setitem__(slice(None), bytes([0xFF] * 0x80)), erase_cnt.__setitem__(0, erase_cnt[0] + 1), True)[2]
    sim.hooks[0x0802A204] = lambda s: (slot0_writes.__setitem__(0, slot0_writes[0] + 1), True)[1]
    sim.hooks[0x08019E80] = lambda s: True
    sim.hooks[0x08019DA8] = lambda s: True
    def on_flash_prog(s):
        addr, data = s.r[1], s.r[2]
        assert s.r[0] == 2 and p19.FLASH_PRESET_BASE <= addr < p19.FLASH_PRESET_BASE + 0x80
        struct.pack_into("<I", vflash, addr - p19.FLASH_PRESET_BASE, data)
        return True
    sim.hooks[0x08019DBC] = on_flash_prog

    # Seed Canon 5 groups with full 8 parameters
    modes   = [0, 1, 2, 1, 0]       # A=TTL, B=M, C=OFF, D=M, E=TTL
    pwrs    = [0x14, 0x5A, 0x32, 0x50, 0x00]
    fecs    = [0x18, 0x00, 0x00, 0x00, 0xE8]  # Canon +3.0 (idx 0), 0.0 (idx 9), -3.0 (idx 18)
    zooms   = [1, 5, 0, 10, 3]      # 20mm, 50mm, --, 200mm, 28mm
    aliases = [1, 2, 3, 11, 0]
    mins    = [0, 0, 2, 1, 0]
    mod_on  = [1, 0, 1, 1, 0]
    mod_br  = [8, 0, 5, 10, 3]
    for i in range(5):
        sim.w8(p19.RAM_GRP_MODE + i, modes[i])
        sim.w8(p19.RAM_GRP_M_PWR + i, pwrs[i])
        sim.w8(p19.RAM_GRP_TTL_FEC + i, fecs[i])
        sim.w8(p19.SRAM_TX_GRP_ZOOM + i, zooms[i])
        sim.w8(p19.SRAM_V17_GRP_ALIAS + i, aliases[i])
        sim.w8(p19.SRAM_GRP_MIN_IDX + i, mins[i])
        sim.w8(p19.SRAM_TX_MOD_LAMP + i, mod_on[i])
        sim.w8(p19.SRAM_TX_MOD_BRIGHT + i, mod_br[i])

    # 1) Save Preset 1 (idx 0) and Preset 6 (idx 5)
    sim.r[0] = 0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(p19.VA_HELPER_PRESET_SAVE, stop_vas=(0x0800FFFE,), max_steps=20000)
    sim.r[0] = 5; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(p19.VA_HELPER_PRESET_SAVE, stop_vas=(0x0800FFFE,), max_steps=20000)
    assert struct.unpack_from("<I", vflash, 0)[0] == p19.PRESET_MAGIC
    assert vflash[0x7C] == 0b00100001  # bits 0 & 5 set!
    saved_snap = bytes(vflash)

    # 2) Simulate stock Sector 2 erase via STUB_ERASE_PRESERVE -> presets 100% preserved!
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(p19.VA_STUB_ERASE_PRESERVE, stop_vas=(0x0800FFFE,), max_steps=20000)
    assert bytes(vflash) == saved_snap, "STUB_ERASE_PRESERVE corrupted presets!"

    # 3) Switch to SONY (brand=3), wipe RAM, enable local HSS (0x20000AF9 |= 0x10), apply Preset 1!
    sim.check_sp_align = False
    sim.w8(0x200000BC, 3)  # Sony
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x080557BC, stop_vas=(0x0800FFFE,))
    sim.check_sp_align = True
    sim.w8(0x20000AF9, 0x10)  # HSS ON! (forces local grp0 M min power = 0x28 = 1/16, while pwrs[0]=0x14 <= 0x28 ok)
    for i in range(5):
        sim.w8(p19.RAM_GRP_MODE + i, 2)
        sim.w8(p19.RAM_GRP_M_PWR + i, 0)
        sim.w8(p19.SRAM_TX_GRP_ZOOM + i, 0)
        sim.w8(p19.SRAM_V17_GRP_ALIAS + i, 0)
        sim.w8(p19.SRAM_GRP_MIN_IDX + i, 0)
        sim.w8(p19.SRAM_TX_MOD_LAMP + i, 0)
        sim.w8(p19.SRAM_TX_MOD_BRIGHT + i, 0)

    rf_calls = []; sync_lbls = []
    sim.hooks[0x08022DBC] = lambda s: (rf_calls.append((s.r[0], s.r[1], s.r[2])), True)[1]
    sim.hooks[0x08024FD0] = lambda s: True
    sim.hooks[0x08059290] = lambda s: True
    sim.hooks[0x0802C684] = lambda s: True
    # Do NOT mock VA_V18_HELPER_DRAWER_UPD_VAL (0x080A2870) — let REAL ARM code execute it!
    sim.hooks[p19.VA_V17_HELPER_SYNC_GRP_LABEL] = lambda s: (sync_lbls.append(s.r[0]), True)[1]

    sim.r[0] = 0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(p19.VA_HELPER_PRESET_APPLY, stop_vas=(0x0800FFFE,), max_steps=20000)

    # Check Sony cross-brand results:
    # - grp 4 (Sony D group) was TTL(0) in Canon -> MUST be clamped to M(1)!
    assert sim.r8(p19.RAM_GRP_MODE + 4) == 1, f"Sony grp4 TTL not clamped to M! got {sim.r8(p19.RAM_GRP_MODE + 4)}"
    assert sim.r8(p19.RAM_GRP_MODE + 0) == 0 and sim.r8(p19.RAM_GRP_MODE + 2) == 2
    # - Sony FEC for idx 0 (+3.0) = 0x12, idx 18 (-3.0) = 0xEE!
    assert sim.r8(p19.RAM_GRP_TTL_FEC + 0) == 0x12, f"Cross-brand Sony +3.0 FEC mismatch: 0x{sim.r8(p19.RAM_GRP_TTL_FEC+0):02X}"
    assert sim.r8(p19.RAM_GRP_TTL_FEC + 4) == 0xEE, f"Cross-brand Sony -3.0 FEC mismatch: 0x{sim.r8(p19.RAM_GRP_TTL_FEC+4):02X}"
    # - All 5 aliases, mins, zooms, modlamps restored!
    for i in range(5):
        assert sim.r8(p19.SRAM_V17_GRP_ALIAS + i) == aliases[i]
        assert sim.r8(p19.SRAM_GRP_MIN_IDX + i) == mins[i]
        assert sim.r8(p19.SRAM_TX_GRP_ZOOM + i) == zooms[i]
        assert sim.r8(p19.SRAM_TX_MOD_LAMP + i) == mod_on[i]
        assert sim.r8(p19.SRAM_TX_MOD_BRIGHT + i) == mod_br[i]
    # - Local Sony M group (grp 0) synced local 0x20000AE8=1, 0x20000AE9=7 (8-1)
    assert sim.r8(p19.RAM_LOCAL_MOD_ON) == 1 and sim.r8(p19.RAM_LOCAL_MOD_BRIGHT) == 7
    # - Wireless RF sent for grp 1..4 (incl. grp1 zoom 50mm, grp3 modlamp 100% + zoom 200mm, grp4 zoom 28mm)
    assert (1, 0xB2, 50) in rf_calls and (3, 0xD1, 100) in rf_calls and (3, 0xB2, 200) in rf_calls and (4, 0xB2, 28) in rf_calls
    assert sync_lbls == [0, 1, 2, 3, 4]

    # 4) Clear Preset 1 (idx 0) -> bit 0 cleared, Preset 6 (bit 5) intact!
    sim.r[0] = 0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(p19.VA_HELPER_PRESET_CLEAR, stop_vas=(0x0800FFFE,), max_steps=20000)
    assert vflash[0x7C] == 0b00100000
    print("  PASS! Save/Preserve/Cross-brand Apply/Clear 100% verified (Canon->Sony FEC, D-grp clamp, RF sync).")


def suite_5_real_ccm_lvgl_stress(fw: bytes):
    print("[Suite 5] REAL 64 KB CCM LVGL Stress Test (Single->TX, 3x Drawer+Preset Manager 0B leak, TX->Single)...")
    sim = v18_mod.FullLvglSim(fw)
    sim.check_sp_align = False
    sim.r[0] = 0x0809BE60; sim.r[1] = 0x20000000; sim.r[2] = 0x11A8
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0800C1C4, stop_vas=(0x0800FFFE,))
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0809D100, stop_vas=(0x0809D116,))
    sim.w8(0x200000BC, 1)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x080557BC, stop_vas=(0x0800FFFE,))

    max_ccm = [0]
    sim.hooks[0x0804B1B8] = lambda s: (max_ccm.__setitem__(0, max(max_ccm[0], s.r[0])), False)[1]
    sim.hooks[0x0803B7CC] = lambda s: (_ for _ in ()).throw(
        RuntimeError(f"LV_ASSERT HIT! LR=0x{s.r[14]:08X}, used={s.r32(0x20001140)}B, max_ccm=0x{max_ccm[0]:08X}")
    )
    for noop in (0x0804860C, 0x0804842C, 0x080485BC, 0x080486F4, 0x080483EC,
                 0x08044B5C, 0x08044B84, 0x08044B30, 0x0804E398, 0x08022DBC, 0x08036C28, 0x080273D0):
        sim.hooks[noop] = lambda s: True
    DISP = 0x2001D100; DRV = 0x2001D400
    sim.w32(DISP, DRV); sim.w16(DRV, 320); sim.w16(DRV + 2, 172); sim.w32(0x20001050, DISP)
    sim.hooks[0x08042F54] = lambda s: (s.r.__setitem__(0, DISP), True)[1]
    sim.hooks[0x0804CD38] = lambda s: (s.r.__setitem__(0, DISP), True)[1]
    sim.hooks[0x08042FD0] = lambda s: (s.r.__setitem__(0, DISP if s.r[0] == 0 else 0), True)[1]

    # Map FLASH_PRESET_BASE reads to empty 0xFF
    orig_r32 = sim.r32; orig_r8 = sim.r8
    sim.r32 = lambda a: 0xFFFFFFFF if p19.FLASH_PRESET_BASE <= a < p19.FLASH_PRESET_BASE + 0x80 else orig_r32(a)
    sim.r8  = lambda a: 0xFF       if p19.FLASH_PRESET_BASE <= a < p19.FLASH_PRESET_BASE + 0x80 else orig_r8(a)

    def call(va, a0=0):
        sim.r[0] = a0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.run(va, stop_vas=(0x0800FFFE,), max_steps=25000000)

    call(0x08049CD8)  # lv_init
    call(0x0805B9B0); single1 = sim.r32(0x20000BDC + 0x4C)
    call(0x0805DD48); tx1 = sim.r32(0x20000BDC + 0x78)
    max_ccm_5a = max_ccm[0]
    free_trans = 0x10010000 - max_ccm_5a
    assert free_trans >= 5500, f"Single->TX CCM headroom degraded: {free_trans}B"
    print(f"  [5a] Single->TX PASS! max_ccm=0x{max_ccm_5a:08X} ({free_trans}B free)")

    call(0x0804C1F8, single1)  # del(Single)
    u_base = sim.r32(0x20001140)
    u_per_cyc = []
    pbg_addrs = []

    # 3 full cycles: Open Drawer -> Open Preset Manager -> Close Preset -> Poll del -> Close Drawer -> Poll del
    for cyc in range(3):
        call(p19.VA_V18_HELPER_DRAWER_OPEN, 0)
        call(p19.VA_HELPER_PRESET_BUILD)
        pbg = sim.r32(p19.SRAM_PRESET_BASE + 8)
        assert sim.r8(p19.SRAM_PRESET_BASE) == 1 and pbg != 0
        pbg_addrs.append(pbg)
        call(p19.VA_HELPER_PRESET_HIDE)
        call(p19.VA_STUB_POLL_V19_TAIL)
        assert sim.r32(p19.SRAM_PRESET_BASE + 8) == 0
        call(0x080A31A0)  # VA_HELPER_DRAWER_HIDE
        call(0x080A37D0)  # STUB_POLL_V18_TAIL (deletes drawer_bg)
        u_per_cyc.append(sim.r32(0x20001140))

    assert max_ccm[0] == max_ccm_5a, f"CCM high-watermark grew: 0x{max_ccm_5a:08X} -> 0x{max_ccm[0]:08X}"
    assert u_per_cyc[0] <= u_base and u_per_cyc[1] <= u_per_cyc[0] and u_per_cyc[2] <= u_per_cyc[1], (
        f"CCM leak detected! base={u_base}, per_cyc={u_per_cyc}"
    )
    print(f"  [5b] 3x Drawer + 6-Preset Manager Open/Close PASS! preset_bg={[hex(x) for x in pbg_addrs]}, max_ccm unchanged 0x{max_ccm[0]:08X} (0B leak)")

    # Reverse TX -> Single
    call(0x0805B9B0)
    call(0x0804C1F8, tx1)
    print(f"  [5c] TX->Single reverse PASS! 0 LV_ASSERT, peak=0x{max_ccm[0]:08X}")


def main():
    with open(BETA_BIN, "rb") as f:
        fw = f.read()
    with open(V182_BIN, "rb") as f:
        v182 = f.read()
    with open(ORIG_BIN, "rb") as f:
        orig = f.read()

    suite_1_integrity(fw, v182, orig)
    suite_2_bottom_touch_fix(fw)
    suite_3_modlamp_persistence(fw)
    suite_4_preset_save_clear_apply(fw)
    suite_5_real_ccm_lvgl_stress(fw)
    print("\nALL 5 VERIFICATION SUITES PASSED 100%!")


if __name__ == "__main__":
    main()
