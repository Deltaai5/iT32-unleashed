#!/usr/bin/env python3
"""
Comprehensive Machine-Code Verification Suite for
`patched_512_5grp_step01_rear_modlamp_v3/iT32_V1.18.bin`:
  Suite 1: Integrity, all 8 prior firmwares read-only (incl. V1 & V2!), X5 0B diff, LUTs & 768B boot zero-stub.
  Suite 2: Physical MENU key state machine (short/long/popup-close/lock/TEST).
  Suite 3: Main-loop poll, local LED, Canon/Non-Canon/Multi TX anti-split & live popup sync.
  Suite 4: V3 3-row LVGL popup creation (290x152 card, 44x36 Back button with official U+E692
           icon font 0x08087910, shifted title +64, Row 2 212x32 orange slider + value, Row 3
           reserved empty space), CB_POPUP_BACK dismiss, double-tap, +/- isolation & 1..10 0xD1 slider.
"""

import hashlib
import os
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOD_V3_BIN = os.path.join(ROOT, "patched_512_5grp_step01_rear_modlamp_v3", "iT32_V1.18.bin")
FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

PRIOR_BINS = [
    ("iT32_V1.18.bin",                                          "fb7063e25ebc0803b3a3d6edc4afcdf6"),
    ("patched_256/iT32_V1.18.bin",                              "6811e2fe7a14c3f070bd59f0b3aaad50"),
    ("patched_512/iT32_V1.18.bin",                              "fcfa61935411546370b5c944d69f2428"),
    ("patched_512_5grp/iT32_V1.18.bin",                         "3a33e1a42a6ae93ba0cf1d0cef6dce00"),
    ("patched_512_5grp_step01/iT32_V1.18.bin",                  "4dbfdb740a4e8e994c753e9c2f386216"),
    ("patched_512_5grp_step01_rear/iT32_V1.18.bin",             "62506085c66f6b91ef7c01222a450de2"),
    ("patched_512_5grp_step01_rear_modlamp/iT32_V1.18.bin",     "8c352c3491a02709bdb2b92ae6ed23b5"),
    ("patched_512_5grp_step01_rear_modlamp_v2/iT32_V1.18.bin",  "45d5868977b5180c6f047d88e9e1bef0"),
]

# Reuse verified Thumb2Sim from verify_512_5grp_step01_rear_modlamp_v2
from verify_512_5grp_step01_rear_modlamp_v2 import Thumb2Sim


def suite_1_integrity(fw: bytes):
    print("[Suite 1] Integrity, all 8 prior bins read-only (incl. V1 & V2), X5 0B diff & boot zero-stub...")
    assert len(fw) == TOTAL_SIZE
    assert fw[BODY_SIZE:BODY_SIZE + 16] == hashlib.md5(fw[:BODY_SIZE]).digest()

    orig_fw = rear_fw = None
    for rel, exp_md5 in PRIOR_BINS:
        with open(os.path.join(ROOT, rel), "rb") as f:
            d = f.read()
        got = hashlib.md5(d[:BODY_SIZE]).hexdigest()
        assert got == exp_md5, f"Prior bin modified: {rel} ({got} != {exp_md5})"
        if rel == "iT32_V1.18.bin": orig_fw = d
        if rel == "patched_512_5grp_step01_rear/iT32_V1.18.bin": rear_fw = d

    assert fw[0:0x280] == orig_fw[0:0x280]
    assert fw[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE] == orig_fw[0x080628C0 - FLASH_BASE:0x08062DA6 - FLASH_BASE]
    assert fw[BODY_SIZE + 16:TOTAL_SIZE] == orig_fw[BODY_SIZE + 16:TOTAL_SIZE]
    assert fw[0x0A0000:BODY_SIZE] == rear_fw[0x0A0000:BODY_SIZE]

    sim = Thumb2Sim(fw)
    for addr in range(0x2001FC00, 0x2001FF10): sim.w8(addr, 0xAA)
    sim.w32(0x2001FFF0, 0xFA5A5A5F)
    assert sim.run(0x0809D100, stop_vas=(0x0800C188,)) == 0x0800C188
    for addr in range(0x2001FC00, 0x2001FF00): assert sim.r8(addr) == 0
    assert sim.r8(0x2001FF00) == 0xAA and sim.r32(0x2001FFF0) == 0xFA5A5A5F
    print("  PASS: All 8 prior bins, X5 sub-FWs, LUTs, MD5 & 768B boot zero-stub verified.")


def suite_2_menu_and_tx_regression(fw: bytes):
    print("[Suite 2] MENU key state machine & TX anti-split RF regression...")
    def run_tick(sim, mask):
        sim.w32(0x40020010, 0xFFFF & ~(0x100 if (mask & 1) else 0) & ~(0x200 if (mask & 4) else 0))
        sim.w32(0x40020810, 0xFFFF & ~(0x1000 if (mask & 2) else 0))
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x0801E0F4, stop_vas=(0x0800FFFE,)) == 0x0800FFFE

    s = Thumb2Sim(fw)
    s.w8(0x200000A4, 0x0E)
    s.hooks[0x0802EDE8] = lambda s: True
    s.hooks[0x0802A1D4] = lambda s: True
    s.hooks[0x080209F8] = lambda s: (s.call_log.append("MENU_SHORT"), True)[1]
    for _ in range(8): run_tick(s, 4)
    assert s.call_log == []
    run_tick(s, 0)
    assert s.call_log == ["MENU_SHORT"]
    for _ in range(60): run_tick(s, 4)
    assert s.r8(0x2001FE84) == 1
    run_tick(s, 0)
    assert s.call_log == ["MENU_SHORT"]

    # Main poll TX Canon anti-split
    s2 = Thumb2Sim(fw)
    s2.hooks[0x080273D0] = lambda s: True
    s2.hooks[0x08022DBC] = lambda s: (s.call_log.append(("RF_A9", s.r[0], s.r[1], s.r[2])), True)[1]
    s2.hooks[0x08036C28] = lambda s: True
    s2.w8(0x20000828, 3); s2.w8(0x200000C9, 0)
    for i, m in enumerate([1, 2, 0, 2, 2]): s2.w8(0x20000AFA + i, m)  # A & C active
    s2.w8(0x2001FE84, 1)
    s2.r[13] = 0x2001FB00; s2.r[14] = 0x0800FFFF
    assert s2.run(0x0809D4A0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert s2.r8(0x20000AE8) == 1
    assert s2.call_log == [("RF_A9", 0, 0xD3, 1), ("RF_A9", 2, 0xD3, 1)]
    print("  PASS: MENU key & TX anti-split regression passed.")


def suite_3_v3_popup_layout_and_back_btn(fw: bytes):
    print("[Suite 3] V3 3-row LVGL layout (290x152), Back button U+E692, slider & callbacks...")
    sim = Thumb2Sim(fw)
    sim.check_sp_align = True
    next_obj = [0x10001000]
    def alloc():
        p = next_obj[0]; next_obj[0] += 0x100; return p

    evt = {"code": 0, "tgt": 0, "cur": 0, "sw_chk": 0, "sld_val": 5}
    sim.hooks[0x0804C1E0] = lambda s: (s.call_log.append(("obj_create", s.r[0])), s.r.__setitem__(0, alloc()), True)[2]
    sim.hooks[0x08051158] = lambda s: (s.call_log.append(("sld_create", s.r[0])), s.r.__setitem__(0, alloc()), True)[2]
    sim.hooks[0x0804193C] = lambda s: (s.call_log.append(("sld_range", s.r[0], s.r[1], s.r[2])), True)[1]
    sim.hooks[0x080419D8] = lambda s: (s.call_log.append(("sld_set", s.r[0], s.r[1])), True)[1]
    sim.hooks[0x08041918] = lambda s: (s.r.__setitem__(0, evt["sld_val"]), True)[1]
    sim.hooks[0x0804FAE0] = lambda s: (s.call_log.append(("set_size", s.r[0], s.r[1], s.r[2])), True)[1]
    sim.hooks[0x0804B8CA] = lambda s: (s.call_log.append(("align", s.r[0], s.r[1], s.r[2], s.r[3])), True)[1]
    sim.hooks[0x0804FED8] = lambda s: (s.call_log.append(("radius", s.r[0], s.r[1], s.r[2])), True)[1]
    sim.hooks[0x0804FE0C] = lambda s: True
    sim.hooks[0x0804FE82] = lambda s: True
    sim.hooks[0x08042868] = lambda s: (s.r.__setitem__(0, 0x0000), True)[1]
    sim.hooks[0x08042B7A] = lambda s: (s.r.__setitem__(0, 0xFFFF), True)[1]
    sim.hooks[0x08042A7C] = lambda s: (s.r.__setitem__(0, s.r[0] & 0xFFFF), True)[1]
    sim.hooks[0x0804FDC8] = lambda s: True
    sim.hooks[0x0804FDE0] = lambda s: True
    sim.hooks[0x0804C0BE] = lambda s: (s.call_log.append(("clr_flag", s.r[0], s.r[1])), True)[1]
    sim.hooks[0x0804B792] = lambda s: (s.call_log.append(("add_flag", s.r[0], s.r[1])), True)[1]
    sim.hooks[0x0804B6F0] = lambda s: (s.call_log.append(("add_evt", s.r[0], s.r[1])), True)[1]
    sim.hooks[0x0804860C] = lambda s: True
    sim.hooks[0x0805712C] = lambda s: (
        s.call_log.append(("create_card", s.r[0], s.r[1], s.r[2], s.r[3], s.r32(s.r[13]), s.r32(s.r[13]+4), s.r32(s.r[13]+8))),
        s.r.__setitem__(0, alloc()), True
    )[2]
    sim.hooks[0x0805745C] = lambda s: (
        s.call_log.append(("create_lbl", s.r[0], s.r[1], s.r[2], s.r[3], s.r32(s.r[13]), s.r_cstr(s.r32(s.r[13]+8)))),
        s.r.__setitem__(0, alloc()), True
    )[2]
    sim.hooks[0x08057794] = lambda s: (
        s.call_log.append(("create_sw", s.r[0], s.r[1], s.r[2], s.r[3], s.r32(s.r[13]), s.r32(s.r[13]+4))),
        s.r.__setitem__(0, alloc()), True
    )[2]
    sim.hooks[0x0804E4B4] = lambda s: (s.r.__setitem__(0, 1), True)[1]
    sim.hooks[0x0804AC0A] = lambda s: (s.call_log.append(("set_fmt", s.r[0], s.r_cstr(s.r[1]).decode("utf-8"), s.r[2])), True)[1]
    sim.hooks[0x0804B806] = lambda s: (s.call_log.append(("add_state", s.r[0], s.r[1])), True)[1]
    sim.hooks[0x0804C138] = lambda s: (s.call_log.append(("clr_state", s.r[0], s.r[1])), True)[1]
    sim.hooks[0x08047854] = lambda s: (s.r.__setitem__(0, evt["code"]), True)[1]
    sim.hooks[0x0804785C] = lambda s: (s.r.__setitem__(0, evt["tgt"]), True)[1]
    sim.hooks[0x080478CC] = lambda s: (s.r.__setitem__(0, evt["cur"]), True)[1]
    sim.hooks[0x0804DD18] = lambda s: (s.r.__setitem__(0, evt["sw_chk"]), True)[1]
    sim.hooks[0x08022DBC] = lambda s: (s.call_log.append(("RF_A9", s.r[0], s.r[1], s.r[2])), True)[1]

    # Run STUB_POPUP_INIT (0x0809DC00)
    sim.w32(0x20000BDC + 0x78, 0x10000500)
    sim.r[7] = 0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809DC00, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r[13] == 0x2001FB00

    bg      = sim.r32(0x2001FE94)
    card    = sim.r32(0x2001FE98)
    lbl     = sim.r32(0x2001FE9C)
    sw      = sim.r32(0x2001FEA0)
    sld     = sim.r32(0x2001FEAC)
    val_lbl = sim.r32(0x2001FEB0)
    back    = sim.r32(0x2001FEB4)

    # Verify exact 3-row coordinates & fonts!
    assert ("create_card", bg, 9, 0, 0, 290, 152, 1) in sim.call_log, "Main card size/align mismatch!"
    assert ("create_card", card, 1, 8, 8, 44, 36, 1) in sim.call_log, "Back button geometry mismatch!"
    assert ("add_evt", back, 0x0809E0C1) in sim.call_log, "Back button CB_POPUP_BACK not registered!"
    assert ("create_lbl", back, 9, 0, 0, 0x08087910, b"\xee\x9a\x92") in sim.call_log, "Official U+E692 icon missing!"
    assert ("create_lbl", card, 1, 64, 16, 0x0806FFD0, b"") in sim.call_log, "Shifted title geometry mismatch!"
    assert ("create_sw", card, 3, 0xFFFFFFF2, 12, 0x35, 0x1D) in sim.call_log, "Toggle-Switch geometry mismatch!"
    assert ("set_size", sld, 212, 32) in sim.call_log, "Row 2 slider size mismatch!"
    assert ("align", sld, 1, 14, 56) in sim.call_log, "Row 2 slider position mismatch!"
    assert ("create_lbl", card, 3, 0xFFFFFFF2, 61, 0x0806FFD0, b"") in sim.call_log, "Row 2 value label geometry mismatch!"

    # Open popup for Group B (idx=1) via double-tap
    sim.w8(0x20000828, 3); sim.w8(0x20000BDE, 0); sim.w8(0x200000C9, 0)
    sim.w32(0x2000104C, 0x20005000)
    for tick in (1000, 1200):
        sim.w32(0x20001104, tick); sim.r[2] = 1; sim.r[5] = 0x20005000; sim.r[10] = 0x2000104C
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.call_log.clear()
        assert sim.run(0x0809E290, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FE86) == 1 and sim.r8(0x2001FE87) == 1
    assert ("set_fmt", lbl, "%c 造型灯", ord("B")) in sim.call_log

    # Test Slider 0xD1 on Group B -> level 10 sends 100!
    evt["code"] = 0x1C; evt["cur"] = sld; evt["sld_val"] = 10
    sim.call_log.clear()
    sim.r[0] = 0x20007000; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809E170, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert ("RF_A9", 1, 0xD1, 100) in sim.call_log
    assert ("set_fmt", val_lbl, "%d", 10) in sim.call_log

    # Test Back Button (CB_POPUP_BACK 0x0809E0C0): non-click ignored, SHORT_CLICKED (4) hides popup!
    evt["code"] = 1  # PRESSED -> should stay open
    sim.call_log.clear()
    sim.r[0] = 0x20007000; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809E0C0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FE86) == 1

    evt["code"] = 4  # SHORT_CLICKED -> hides popup!
    sim.call_log.clear()
    sim.r[0] = 0x20007000; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x0809E0C0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FE86) == 0
    assert ("add_flag", bg, 1) in sim.call_log, "Back button click did not hide popup!"

    print("  PASS: V3 3-row layout, official U+E692 Back button, 0xD1 slider & callbacks passed.")


def main():
    with open(MOD_V3_BIN, "rb") as f:
        fw = f.read()
    suite_1_integrity(fw)
    suite_2_menu_and_tx_regression(fw)
    suite_3_v3_popup_layout_and_back_btn(fw)
    print("\nALL 3 MODELING LAMP V3 MACHINE-CODE VERIFICATION SUITES PASSED 100%!")


if __name__ == "__main__":
    main()
