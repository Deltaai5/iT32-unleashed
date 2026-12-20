#!/usr/bin/env python3
"""
Godox iT32 V1.18 Beta v1.8.1 Verification Suite (TX UI Layout Corruption Fix):
  Suite 1: Read-only baseline integrity, MD5 trailer, vector table, IGBT LUT, X5 0B diff, SRAM redline.
  Suite 2: Unit simulation of STUB_BAR_PRE_CLEAR (0x080A5200) — exact zeroing of stale color_dot &
           overlay pointers/flags with zero collateral damage to adjacent user preferences.
  Suite 3: REAL 64 KB CCM LVGL end-to-end repro (TX_1 -> Menu -> TX_2 -> Channel -> TX_3 -> Menu -> TX_4
           with Chinese alias) proving 0 stale-pointer hijacks, 0 crashes, 0 LV_ASSERT, and intact
           Chinese alias dot alignment (16, -3).
"""

import hashlib
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import verify_v18_global_drawer as v18_mod

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

BETA_BIN = os.path.join(ROOT, "beta", "v1.8.1_ui_fix", "iT32_V1.18.bin")
V18_BIN = os.path.join(ROOT, "releases", "v1.8", "iT32_V1.18.bin")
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
]


def suite_1_integrity(fw: bytes, v18: bytes, orig: bytes):
    print("[Suite 1] Integrity, Read-Only Baselines, X5 0B Diff & Boot SRAM Redline...")
    for rel, expected_md5 in READONLY_BASELINES:
        p = os.path.join(ROOT, rel)
        with open(p, "rb") as f:
            b = f.read()
        assert len(b) == TOTAL_SIZE, f"{rel} bad size"
        got = hashlib.md5(b[:BODY_SIZE]).hexdigest()
        assert got == expected_md5, f"{rel} MD5 mismatch: {got} != {expected_md5}"

    assert len(fw) == TOTAL_SIZE
    body_md5 = hashlib.md5(fw[:BODY_SIZE]).digest()
    assert fw[BODY_SIZE:BODY_SIZE + 16] == body_md5, "Trailer MD5 mismatch!"
    assert fw[BODY_SIZE + 16:] == orig[BODY_SIZE + 16:], "Trailer filename/magic modified!"
    assert fw[:0x280] == orig[:0x280], "Vector table modified!"
    assert fw[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE], "IGBT LUT modified!"
    assert fw[0x0A0000:BODY_SIZE] == v18[0x0A0000:BODY_SIZE], "X5 sub-firmwares modified!"
    sram_clear_end = struct.unpack_from("<I", fw, 0x0809D11C - FLASH_BASE)[0]
    assert sram_clear_end == 0x2001FF78, f"SRAM boot clear ceiling changed: 0x{sram_clear_end:08X}"
    diff_cnt = sum(1 for a, b in zip(v18[:BODY_SIZE], fw[:BODY_SIZE]) if a != b)
    assert diff_cnt <= 64, f"Unexpectedly large delta vs v1.8: {diff_cnt} B"
    print(f"  PASS! 11 read-only baselines intact, X5=0B diff, delta vs v1.8=+{diff_cnt}B, SRAM ceiling=0x{sram_clear_end:08X}")


def suite_2_stub_unit_test(fw: bytes):
    print("[Suite 2] Unit Simulation of STUB_BAR_PRE_CLEAR (0x080A5200)...")
    sim = v18_mod.Thumb2Sim(fw)
    # Fill 0x2001FE40..0x2001FF77 with non-zero sentinels
    for a in range(0x2001FE40, 0x2001FF78):
        sim.w8(a, 0xA5)

    # Plant distinct user-preference sentinels that MUST NOT be clobbered
    keep_bytes = {
        0x2001FE64: 0x01,  # SRAM_GRP_MIN_IDX[0]
        0x2001FE65: 0x02,  # SRAM_GRP_MIN_IDX[1]
        0x2001FE68: 0x01,  # SRAM_GRP_MIN_IDX[4]
        0x2001FF0C: 0x03,  # SRAM_V17_GRP_ALIAS[0]
        0x2001FF10: 0x07,  # SRAM_V17_GRP_ALIAS[4]
        0x2001FF5A: 0x01,  # SRAM_RATIO_LOCK_OFF
        0x2001FF5B: 0x05,  # SRAM_ALL_STEPS
        0x2001FF5D: 0x22,  # SRAM_DRAWER_CUR_Y
    }
    for a, v in keep_bytes.items():
        sim.w8(a, v)

    called_create = []
    def on_lv_obj_create(s):
        called_create.append(s.r[0])
        s.r[0] = 0x10009999
        return True
    sim.hooks[0x0804C1E0] = on_lv_obj_create

    sim.r[0] = 0x10001234  # tx_scr
    sim.r[4] = 0x10001234
    sim.r[6] = 0x2001FC40
    sim.r[13] = 0x2001FB00
    sim.r[14] = 0x080250B5
    sim.run(0x080A5200, stop_vas=(0x080250B4,), max_steps=1000)

    assert called_create == [0x10001234], f"lv_obj_create not called with tx_scr! got {called_create}"
    assert sim.r[0] == 0x10009999

    # Verify all 5 color_dot slots are 0
    for i in range(5):
        assert sim.r32(0x2001FE50 + i * 4) == 0, f"color_dot[{i}] not zeroed!"
    # Verify overlay flags/ptrs are 0
    for a in (0x2001FE69, 0x2001FE6A, 0x2001FF11, 0x2001FF13,
              0x2001FF57, 0x2001FF58, 0x2001FF59, 0x2001FF5E, 0x2001FF5F):
        assert sim.r8(a) == 0, f"Flag 0x{a:08X} not zeroed!"
    for a in (0x2001FE74, 0x2001FF14, 0x2001FF64):
        assert sim.r32(a) == 0, f"Pointer 0x{a:08X} not zeroed!"
    # Verify adjacent user preferences untouched
    for a, v in keep_bytes.items():
        assert sim.r8(a) == v, f"Adjacent byte 0x{a:08X} clobbered! got 0x{sim.r8(a):02X} != 0x{v:02X}"
    print("  PASS! All 5 color_dot slots + 9 overlay flags + 3 overlay ptrs zeroed, 0 collateral damage.")


def _run_lvgl_repro_case(fw: bytes, label: str, mid_setup_va: int, mid_scr_ofs: int, alias0: int = 0):
    sim = v18_mod.FullLvglSim(fw)
    sim.check_sp_align = False

    # Boot init
    sim.r[0] = 0x0809BE60; sim.r[1] = 0x20000000; sim.r[2] = 0x11A8
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0800C1C4, stop_vas=(0x0800FFFE,))
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0809D100, stop_vas=(0x0809D116,))
    sim.w8(0x200000BC, 1)  # Canon
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x080557BC, stop_vas=(0x0800FFFE,))

    for noop in (0x0804860C, 0x0804842C, 0x080485BC, 0x080486F4, 0x080483EC,
                 0x08044B5C, 0x08044B84, 0x08044B30, 0x0804E398, 0x08022DBC, 0x08036C28):
        sim.hooks[noop] = lambda s: True
    DISP = 0x2001D100; DRV = 0x2001D400
    sim.w32(DISP, DRV); sim.w16(DRV, 320); sim.w16(DRV + 2, 172); sim.w32(0x20001050, DISP)
    sim.hooks[0x08042F54] = lambda s: (s.r.__setitem__(0, DISP), True)[1]
    sim.hooks[0x0804CD38] = lambda s: (s.r.__setitem__(0, DISP), True)[1]
    sim.hooks[0x08042FD0] = lambda s: (s.r.__setitem__(0, DISP if s.r[0] == 0 else 0), True)[1]
    sim.hooks[0x0803B7CC] = lambda s: (_ for _ in ()).throw(
        RuntimeError(f"LV_ASSERT HIT! LR=0x{s.r[14]:08X}, used={s.r32(0x20001140)}B")
    )

    align_events = []
    def on_align(s):
        if s.r[14] == 0x080A0CDB:
            obj = s.r[0]
            y = s.r[3] - (1 << 32) if s.r[3] > 0x7FFFFFFF else s.r[3]
            align_events.append((obj, s.r[1], s.r[2], y))
        return False
    sim.hooks[0x0804B8CA] = on_align

    def call(va, a0=0):
        sim.r[0] = a0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.run(va, stop_vas=(0x0800FFFE,), max_steps=25000000)

    call(0x08049CD8)  # lv_init
    if alias0:
        sim.w8(0x2001FF0C, alias0)

    # 1. TX_1
    align_events.clear()
    call(0x0805DD48)
    tx1 = sim.r32(0x20000BDC + 0x78)
    dots1 = [sim.r32(0x2001FE50 + i * 4) for i in range(5)]

    # 2. TX_1 -> Mid Screen (Menu or Channel) -> del(TX_1)
    call(mid_setup_va)
    mid_scr = sim.r32(0x20000BDC + mid_scr_ofs)
    call(0x0804C1F8, tx1)

    # 3. Exit Mid Screen -> TX_2 -> del(Mid Screen)
    align_events.clear()
    call(0x0805DD48)
    tx2 = sim.r32(0x20000BDC + 0x78)
    call(0x0804C1F8, mid_scr)
    fresh_dot0 = sim.r32(0x2001FE50)

    if alias0 == 0:
        assert len(align_events) == 0, f"[{label}] STALE HIJACK DETECTED: {align_events} (old dots={dots1})"
        print(f"  [{label}] PASS! tx1=0x{tx1:08X} -> tx2=0x{tx2:08X}, 0 stale color_dot hijacks!")
    else:
        assert align_events == [(fresh_dot0, 4, 16, -3)], (
            f"[{label}] Expected single fresh dot0 (0x{fresh_dot0:08X}) align (4,16,-3), got {align_events}"
        )
        print(f"  [{label}] PASS! Fresh color_dot[0]=0x{fresh_dot0:08X} aligned to (16, -3), 0 hijacks!")


def suite_3_real_lvgl_repro(fw: bytes):
    print("[Suite 3] REAL 64 KB CCM LVGL Multi-Screen Repro (Menu->TX, Channel->TX, Menu->TX+CN Alias)...")
    _run_lvgl_repro_case(fw, "3a: TX->Menu->TX",         0x0805D144, 0x54, alias0=0)
    _run_lvgl_repro_case(fw, "3b: TX->Channel->TX",      0x0805B6F4, 0x58, alias0=0)
    _run_lvgl_repro_case(fw, "3c: TX->Menu->TX (Alias)", 0x0805D144, 0x54, alias0=1)


def main():
    with open(BETA_BIN, "rb") as f:
        fw = f.read()
    with open(V18_BIN, "rb") as f:
        v18 = f.read()
    with open(ORIG_BIN, "rb") as f:
        orig = f.read()

    suite_1_integrity(fw, v18, orig)
    suite_2_stub_unit_test(fw)
    suite_3_real_lvgl_repro(fw)
    print("\nALL 3 VERIFICATION SUITES PASSED 100%!")


if __name__ == "__main__":
    main()
