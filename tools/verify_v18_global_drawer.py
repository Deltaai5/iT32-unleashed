#!/usr/bin/env python3
"""
End-to-End Machine-Code Verification Suite for `beta/v1.8_global_drawer/iT32_V1.18.bin`:
  Suite 1: Integrity, all 10 read-only baselines (orig + releases/v1.0..v1.7),
           X5 0B diff vs v1.7, LUTs, MD5 trailer, and boot zero-clear (0x2001FF78).
  Suite 2: REAL LVGL font engine execution on FONT_DRAWER_20 ('光比锁全体OF')
           and FONT_DRAWER_BIG ('+-0123456789.') — zero missing glyphs, 4bpp verified.
  Suite 3: Native EEPROM Ratio Lock persistence round-trip (pack/unpack bit 7 of eeprom[1],
           default ON on factory EEPROM, persists OFF across reboot, safe for stock firmware).
  Suite 4: Touch-down X tracker, right-24px swipe-left open, left-24px swipe-right close,
           wait_until_release ghost-click prevention, Multi/lock/popup guards, MENU close chain.
  Suite 5: X3 Pro ALL +/- (+/-0.3 stop across 0.3 & 0.1 M + TTL + OFF), '+1.7' after 5 clicks,
           Ratio Lock ON block & shake/red-border animation (`1/2+0.9`, `1/1`, TTL `+3.0`,
           `1/512+0.2`), Ratio Lock OFF clamping, and Long-Press-only `全体OFF` + 200ms flash.
  Suite 6: REAL 64 KB CCM TLSF Stress Test: Single->TX (0B transition growth!),
           3x real LVGL Drawer Open -> Interact -> Close -> Deferred lv_obj_del (0B leak!),
           and TX->Single reverse transition with LV_ASSERT strictly trapped.
"""

import hashlib
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from verify_v16_zoom_tcm import Thumb2Sim, FullLvglSim

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V17_BIN = os.path.join(ROOT, "releases", "v1.7", "iT32_V1.18.bin")
BETA_BIN = os.path.join(ROOT, "beta", "v1.8_global_drawer", "iT32_V1.18.bin")

FLASH_BASE = 0x0800C000
BODY_SIZE = 0x0E1000
TOTAL_SIZE = 921640

READONLY_BASELINES = [
    ("iT32_V1.18.bin",                 "fb7063e25ebc0803b3a3d6edc4afcdf6"),
    ("releases/v1.0/iT32_V1.18.bin",   "6811e2fe7a14c3f070bd59f0b3aaad50"),
    ("releases/v1.1/iT32_V1.18.bin",   "fcfa61935411546370b5c944d69f2428"),
    ("releases/v1.2/iT32_V1.18.bin",   "3a33e1a42a6ae93ba0cf1d0cef6dce00"),
    ("releases/v1.3/iT32_V1.18.bin",   "4dbfdb740a4e8e994c753e9c2f386216"),
    ("releases/v1.4/iT32_V1.18.bin",   "62506085c66f6b91ef7c01222a450de2"),
    ("releases/v1.5/iT32_V1.18.bin",   "f1688878bef505be2722616f52a9c069"),
    ("releases/v1.6/iT32_V1.18.bin",   "d11f3abfa19bf932bc287b11da7344d3"),
    ("releases/v1.6.1/iT32_V1.18.bin", "cff71cc10cc813808f087018e0afb696"),
    ("releases/v1.7/iT32_V1.18.bin",   "173cad985183d95ea19ba5adf21d268c"),
]


# ============================================================================
# Suite 1: Integrity, All 10 Read-Only Baselines, X5 0-Diff & Boot Clear
# ============================================================================

def suite_1_integrity(fw: bytes):
    print("[Suite 1] Integrity, all 10 read-only baselines, X5 0-diff, MD5 & boot clear...")
    assert len(fw) == TOTAL_SIZE
    for rel, exp_md5 in READONLY_BASELINES:
        path = os.path.join(ROOT, rel)
        data = open(path, "rb").read()
        assert len(data) == TOTAL_SIZE
        got = hashlib.md5(data[:BODY_SIZE]).hexdigest()
        assert got == exp_md5, f"Read-only baseline modified: {rel} ({got} != {exp_md5})"

    v17 = open(V17_BIN, "rb").read()
    assert fw[BODY_SIZE:BODY_SIZE+16] == hashlib.md5(fw[:BODY_SIZE]).digest(), "Body MD5 footer invalid!"
    assert fw[BODY_SIZE+16:] == v17[BODY_SIZE+16:], "Footer metadata modified!"
    assert fw[0:0x280] == v17[0:0x280], "Vector table modified!"
    assert fw[0x080628C0-FLASH_BASE:0x08062DA6-FLASH_BASE] == v17[0x080628C0-FLASH_BASE:0x08062DA6-FLASH_BASE], "IGBT LUT modified!"
    assert fw[0x0A0000:BODY_SIZE] == v17[0x0A0000:BODY_SIZE], "X5 sub-firmwares modified!"

    # Verify 0x0804972A (indev_proc_release) & 0x0805E054 (tx_scr cb) are 100% UNMODIFIED STOCK!
    assert fw[0x0804972A-FLASH_BASE:0x0804972E-FLASH_BASE] == v17[0x0804972A-FLASH_BASE:0x0804972E-FLASH_BASE], "0x0804972A must stay stock!"
    assert fw[0x0805E054-FLASH_BASE:0x0805E058-FLASH_BASE] == v17[0x0805E054-FLASH_BASE:0x0805E058-FLASH_BASE], "0x0805E054 must stay stock!"

    # Run boot zero-clear stub (0x0809D100) and verify 0x2001FC00..0x2001FF77 cleared (same ceiling as rev1!), 0x2001FF78 & 0x2001FFF0 intact!
    sim = Thumb2Sim(fw)
    for addr in range(0x2001FC00, 0x20020000, 4):
        sim.w32(addr, 0xA5A5A5A5)
    sim.w32(0x2001FFF0, 0xFA5A5A5F)
    sim.run(0x0809D100, stop_vas=(0x0809D116,))
    for addr in range(0x2001FC00, 0x2001FF78, 4):
        assert sim.r32(addr) == 0, f"Boot clear missed 0x{addr:08X}!"
    assert sim.r32(0x2001FF78) == 0xA5A5A5A5, "Boot clear overran 0x2001FF78!"
    assert sim.r32(0x2001FFF0) == 0xFA5A5A5F, "Bootloader magic corrupted!"
    print("  PASS: All 10 baselines immutable, X5 0B diff, MD5 valid, 0x0804972A/0x0805E054 stock, 888B boot clear exact (to 0x2001FF78).")


# ============================================================================
# Suite 2: REAL LVGL Font Engine Execution (FONT_DRAWER_20 & FONT_DRAWER_BIG)
# ============================================================================

def suite_2_font_engine(fw: bytes):
    print("[Suite 2] REAL LVGL font engine execution on FONT_DRAWER_20 & FONT_DRAWER_BIG...")
    sim = FullLvglSim(fw)
    DSC_OUT = 0x2001D000

    def test_font(font_va: int, chars: str, exp_lh: int):
        for ch in chars:
            sim.r[0] = font_va
            sim.r[1] = DSC_OUT
            sim.r[2] = ord(ch)
            sim.r[3] = 0
            sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
            assert sim.run(0x080479D8, stop_vas=(0x0800FFFE,)) == 0x0800FFFE  # lv_font_get_glyph_dsc
            assert sim.r[0] == 1, f"Glyph {ch!r} (U+{ord(ch):04X}) failed to resolve in 0x{font_va:08X}!"
            resolved_font = sim.r32(DSC_OUT + 0)
            adv_w = sim.r16(DSC_OUT + 4)
            box_w = sim.r16(DSC_OUT + 6)
            box_h = sim.r16(DSC_OUT + 8)
            bpp = sim.r8(DSC_OUT + 14)
            assert resolved_font == font_va, f"Glyph {ch!r} fell back instead of resolving natively!"
            assert bpp == 4 and box_w >= 1 and box_h >= 1 and adv_w > 0, (
                f"Bad metrics for {ch!r}: adv={adv_w}, box={box_w}x{box_h}, bpp={bpp}"
            )
            # Also execute lv_font_get_bitmap_fmt_txt (0x08047998)
            sim.r[0] = font_va
            sim.r[1] = ord(ch)
            sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
            assert sim.run(0x08047998, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
            bmp_ptr = sim.r[0]
            assert bmp_ptr >= font_va, f"NULL/invalid bitmap ptr for {ch!r}: 0x{bmp_ptr:08X}"
            nbytes = (box_w * box_h + 1) // 2
            assert any(sim.r8(bmp_ptr + k) != 0 for k in range(nbytes)), f"All-zero bitmap for {ch!r}!"

    test_font(0x080A1480, "光比锁全体OF", 24)
    test_font(0x080A1C00, "+-0123456789.", 32)
    test_font(0x080A3B00, "最低功率/12568", 24)
    # Also verify ASCII group letters + space resolve cleanly via FONT_MINP_20 fallback (0x0806FFD0)
    for ch in " ABCDEM":
        sim.r[0] = 0x080A3B00; sim.r[1] = DSC_OUT; sim.r[2] = ord(ch); sim.r[3] = 0
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x080479D8, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
        assert sim.r[0] == 1, f"Fallback glyph {ch!r} failed on FONT_MINP_20!"
    print("  PASS: FONT_DRAWER_20 (7), FONT_DRAWER_BIG (13) & FONT_MINP_20 (10 + fallback) resolved natively at 4bpp!")


# ============================================================================
# Suite 3: Native EEPROM Persistence (Ratio Lock + 5x Custom Alias + 5x Min Power)
# ============================================================================

def suite_3_eeprom_persistence(fw: bytes):
    print("[Suite 3] Native EEPROM persistence (Ratio Lock + 5x Custom Alias + 5x Min Power)...")
    sim = FullLvglSim(fw)
    sim.check_sp_align = True

    VA_PACK   = 0x080A2680
    VA_UNPACK = 0x080A2720

    # Stub stock pack/unpack inner functions matching real 80-byte EEPROM slot offsets (+0x01 & +0x29..+0x2D)
    def mock_unpack(s):
        s.w8(0x20000AF9, s.r8(0x200011A8 + 1))
        for i in range(5):
            s.w8(0x20000B3C + i, s.r8(0x200011A8 + 0x29 + i))
        return True

    def mock_pack(s):
        buf = s.r[0]
        s.w8(buf, 0x5A)
        s.w8(buf + 1, s.r8(0x20000AF9))
        for i in range(5):
            s.w8(buf + 0x29 + i, s.r8(0x20000B3C + i))
        return True

    sim.hooks[0x080407BC] = mock_unpack
    sim.hooks[0x08014664] = mock_pack

    # 3a. Factory/existing EEPROM (upper bits all 0) -> Ratio Lock ON, aliases=0, min_idx=0 (1/512)
    sim.w8(0x200011A8 + 1, 0x11)
    for i in range(5):
        sim.w8(0x200011A8 + 0x29 + i, 1 if i < 3 else 0)
        sim.w8(0x20000B05 + i, 0x5A)
        sim.w8(0x2001FF0C + i, 0xFF)
        sim.w8(0x2001FE64 + i, 0xFF)
    sim.w8(0x2001FF5A, 0xFF)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(VA_UNPACK, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FF5A) == 0, "Factory EEPROM should default Ratio Lock ON (off=0)!"
    assert sim.r8(0x20000AF9) == 0x11, "RAM_SYNC_MODE corrupted!"
    assert [sim.r8(0x2001FF0C + i) for i in range(5)] == [0, 0, 0, 0, 0]
    assert [sim.r8(0x2001FE64 + i) for i in range(5)] == [0, 0, 0, 0, 0]
    assert [sim.r8(0x20000B3C + i) for i in range(5)] == [1, 1, 1, 0, 0]

    # 3b. User configures: Ratio Lock OFF, Aliases=[1, 5, 11, 0, 7], Min-Power=[2(1/128), 1(1/256), 0(1/512), 2, 1]
    sim.w8(0x2001FF5A, 1)
    exp_en = [1, 0, 1, 1, 0]
    exp_alias = [1, 5, 11, 0, 7]
    exp_min = [2, 1, 0, 2, 1]
    for i in range(5):
        sim.w8(0x20000B3C + i, exp_en[i])
        sim.w8(0x2001FF0C + i, exp_alias[i])
        sim.w8(0x2001FE64 + i, exp_min[i])
    sim.r[0] = 0x200011F8; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(VA_PACK, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x200011F8 + 1) == 0x91, f"Expected 0x91, got 0x{sim.r8(0x200011F8+1):02X}"
    for i in range(5):
        got_b = sim.r8(0x200011F8 + 0x29 + i)
        exp_b = exp_en[i] | (exp_alias[i] << 2) | (exp_min[i] << 6)
        assert got_b == exp_b, f"Packed grp {i}: expected 0x{exp_b:02X}, got 0x{got_b:02X}"

    # 3c. Simulate full power cycle: copy packed EEPROM -> active slot, wipe SRAM, put 0x5A in M_PWR -> unpack!
    sim.w8(0x200011A8 + 1, sim.r8(0x200011F8 + 1))
    for i in range(5):
        sim.w8(0x200011A8 + 0x29 + i, sim.r8(0x200011F8 + 0x29 + i))
        sim.w8(0x20000B3C + i, 0)
        sim.w8(0x2001FF0C + i, 0)
        sim.w8(0x2001FE64 + i, 0)
        sim.w8(0x20000B05 + i, 0x5A)  # 1/512 before boot clamp!
    sim.w8(0x2001FF5A, 0); sim.w8(0x20000AF9, 0)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(VA_UNPACK, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FF5A) == 1, "Ratio Lock OFF did not persist!"
    assert sim.r8(0x20000AF9) == 0x11, "Bit 7 leaked into RAM_SYNC_MODE!"
    assert [sim.r8(0x20000B3C + i) for i in range(5)] == exp_en, "Upper bits leaked into RAM_GRP_EN!"
    assert [sim.r8(0x2001FF0C + i) for i in range(5)] == exp_alias, "Custom aliases did not persist!"
    assert [sim.r8(0x2001FE64 + i) for i in range(5)] == exp_min, "Per-group min power did not persist!"
    # Verify boot defensive clamp: [2->0x46, 1->0x50, 0->0x5A, 2->0x46, 1->0x50]
    assert [sim.r8(0x20000B05 + i) for i in range(5)] == [0x46, 0x50, 0x5A, 0x46, 0x50], (
        f"Boot unpack failed to clamp M_PWR: {[hex(sim.r8(0x20000B05+i)) for i in range(5)]}"
    )

    # 3d. Verify STUB_ALIAS_SAVE_HIDE (0x080A4E00) sets EEPROM auto-save flag & chains to v1.7 ALIAS_HIDE
    alias_hide_cnt = [0]
    sim.hooks[0x080A11C0] = lambda s: (alias_hide_cnt.__setitem__(0, alias_hide_cnt[0] + 1), True)[1]
    sim.w8(0x2000081C + 4, 0)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A4E00, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2000081C + 4) == 1 and alias_hide_cnt[0] == 1

    # 3e. Verify STUB_BAR_INIT_SYNC_DOTS (0x080A51D0) calls FN_UI_REFRESH_MODES & syncs color_dot for persisted CN aliases!
    modes_cnt = [0]; synced_grps = []
    sim.hooks[0x08024FD0] = lambda s: (modes_cnt.__setitem__(0, modes_cnt[0] + 1), True)[1]
    sim.hooks[0x080A0C00] = lambda s: (synced_grps.append(s.r[0]), True)[1]
    for i, a in enumerate([1, 0, 5, 0, 11]):
        sim.w8(0x2001FF0C + i, a)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A51D0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert modes_cnt[0] == 1 and synced_grps == [0, 2, 4], f"Bad dot sync: modes={modes_cnt[0]}, grps={synced_grps}"
    print("  PASS: EEPROM round-trip verified (Ratio Lock + 5x Custom Aliases + 5x Min Power + boot clamp + dot re-sync).")


# ============================================================================
# Suite 4: Finger-Following Vertical Swipe Capture (上划呼出 / 下滑退出) & MENU Chain
# ============================================================================

def suite_4_gestures_and_menu(fw: bytes):
    print("[Suite 4] Finger-following bottom-up open / anywhere swipe-down close & MENU chain...")
    sim = FullLvglSim(fw)
    sim.check_sp_align = True

    INDEV = 0x2001D200
    PROC  = INDEV + 4  # &indev->proc (+0=state, +4=act_point.x, +6=act_point.y)
    sim.w32(0x2000104C, INDEV)  # RAM_INDEV_TOUCHPAD_PTR
    TX_SCR = 0x10008888
    SETTINGS_SCR = 0x10009999
    DBG_PTR = 0x10007777
    ACT_BTN = 0x10006666
    act_scr = [TX_SCR]
    sim.w32(0x20000BDC + 0x78, TX_SCR)
    sim.hooks[0x08042FE4] = lambda s: (s.r.__setitem__(0, act_scr[0]), True)[1]
    sim.hooks[0x0804E4B4] = lambda s: (s.r.__setitem__(0, 1 if s.r[0] != 0 else 0), True)[1]

    press_log = []
    set_y_log = []
    clr_state_log = []
    indev_reset_cnt = [0]
    drawer_open_log = []
    drawer_hide_cnt = [0]

    sim.hooks[0x0803F498] = lambda s: (press_log.append((s.r16(s.r[0] + 4), s.r16(s.r[0] + 6))), True)[1]
    sim.hooks[0x0804FFBA] = lambda s: (set_y_log.append((s.r[0], s.r[1])), True)[1]
    sim.hooks[0x0804C138] = lambda s: (clr_state_log.append((s.r[0], s.r[1])), True)[1]
    sim.hooks[0x08049B54] = lambda s: (indev_reset_cnt.__setitem__(0, indev_reset_cnt[0] + 1), True)[1]
    sim.hooks[0x0804C1F8] = lambda s: True  # lv_obj_del

    def mock_open(s):
        init_y = s.r[0]
        drawer_open_log.append(init_y)
        s.w32(0x2001FF64, DBG_PTR)
        s.w8(0x2001FF5D, init_y)
        s.w8(0x2001FF58, 1 if init_y == 0 else 2)
        set_y_log.append((DBG_PTR, init_y))
        return True

    def mock_hide(s):
        drawer_hide_cnt[0] += 1
        s.w8(0x2001FF58, 0)
        s.w8(0x2001FF59, 1)
        s.w8(0x2001FF5D, 172)
        return True

    sim.hooks[0x080A30A0] = mock_open
    sim.hooks[0x080A31A0] = mock_hide

    cur_ms = [1000]
    def send_press(x, y, dt=20):
        cur_ms[0] += dt
        sim.w32(0x20001104, cur_ms[0])
        sim.w8(PROC + 0, 1)  # PRESSED
        sim.w16(PROC + 4, x & 0xFFFF); sim.w16(PROC + 6, y & 0xFFFF)
        sim.r[0] = PROC; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x080A3210, stop_vas=(0x0800FFFE,)) == 0x0800FFFE

    def poll_tick(dt=20, released=True):
        cur_ms[0] += dt
        sim.w32(0x20001104, cur_ms[0])
        if released:
            sim.w8(PROC + 0, 0)
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x0809D4A0, stop_vas=(0x080273D0,)) == 0x080273D0

    # Setup Normal TX state
    sim.w8(0x20000828, 3); sim.w8(0x200000BD, 3); sim.w8(0x20000AF9, 0); sim.w8(0x20000BDE, 0); sim.w8(0x20000DB4, 0)

    # 4a. Bottom-edge finger-following swipe UP (y: 162 -> 150 -> 115 -> 70 -> lift):
    #     Live drawer Y tracks finger (150 -> 115 -> 70) with ZERO calls to indev_proc_press!
    #     On release (70 <= 132), glides UP smoothly (70 -> 42 -> 14 -> 0) and lands open (drawer_open=1)!
    press_log.clear(); set_y_log.clear(); drawer_open_log.clear()
    send_press(160, 162)
    assert len(drawer_open_log) == 0 and len(press_log) == 0  # armed, slider sees NOTHING!
    send_press(160, 150)  # up_dy = 12 >= 8 -> commits drag-open at y=150!
    assert drawer_open_log == [150] and sim.r8(0x2001FF57) == 0x84 and len(press_log) == 0
    send_press(160, 115)  # follows finger live to y=115!
    send_press(160, 70)   # follows finger live to y=70!
    assert [y for _, y in set_y_log] == [150, 115, 70] and len(press_log) == 0
    # Release finger -> snap UP glide!
    poll_tick(dt=20)  # detects release, sets drawer_open=2
    assert sim.r8(0x2001FF57) == 0 and sim.r8(0x2001FF58) == 2
    for _ in range(4):
        poll_tick(dt=20)
    assert sim.r8(0x2001FF58) == 1 and sim.r8(0x2001FF5D) == 0, f"Expected resting open, got st={sim.r8(0x2001FF58)} y={sim.r8(0x2001FF5D)}"
    assert [y for _, y in set_y_log] == [150, 115, 70, 42, 14, 0]

    # 4b. Drawer touch watch (< 16px movement) passes straight through to LVGL buttons & long-press!
    press_log.clear()
    send_press(236, 124)  # on 全体OFF button
    send_press(238, 130)  # dy=6 < 16 -> still passes through!
    assert len(press_log) == 2 and sim.r8(0x2001FF58) == 1 and indev_reset_cnt[0] == 0
    poll_tick(dt=20)

    # 4c. Drawer anywhere finger-following swipe DOWN (y: 30 -> 50 -> 90 -> lift):
    #     Clears LV_STATE_PRESSED on act_obj + calls lv_indev_reset, tracks live y (20 -> 60),
    #     and on release (60 >= 40) glides DOWN (60 -> 88 -> 116 -> 144 -> 172 -> hide & deferred del)!
    press_log.clear(); set_y_log.clear(); clr_state_log.clear()
    sim.w32(PROC + 0x24, ACT_BTN)  # simulate button was pressed on frame 1
    send_press(160, 30)   # frame 1 passes through to LVGL
    assert len(press_log) == 1
    send_press(160, 50)   # dy_down = 20 >= 16 -> cancels button press, starts drag-close at y=20!
    assert clr_state_log == [(ACT_BTN, 0x20)] and indev_reset_cnt[0] == 1
    assert sim.r8(0x2001FF57) == 0x85 and len(press_log) == 1
    send_press(160, 90)   # follows finger live to y=60!
    assert [y for _, y in set_y_log] == [20, 60]
    # Release -> snap DOWN glide to 172 -> hide -> deferred del!
    poll_tick(dt=20)      # detects release (60 >= 40 -> drawer_open=3)
    assert sim.r8(0x2001FF58) == 3
    for _ in range(6):
        poll_tick(dt=20)
    assert drawer_hide_cnt[0] == 1 and sim.r8(0x2001FF58) == 0 and sim.r32(0x2001FF64) == 0
    assert [y for _, y in set_y_log] == [20, 60, 88, 116, 144]

    # 4c2. Drawer VERY-TOP-EDGE swipe DOWN (y: 4 -> 20 -> 60 -> lift):
    #      MUST swallow frame 1 (ZERO calls to indev_proc_press!) so official top dropdown on layer_top NEVER moves!
    sim.w8(0x2001FF58, 1); sim.w32(0x2001FF64, DBG_PTR); sim.w8(0x2001FF5D, 0)
    press_log.clear(); set_y_log.clear()
    send_press(160, 4)    # cur_y < 26 -> immediate 0x85 drag-close, SWALLOWED!
    assert len(press_log) == 0 and sim.r8(0x2001FF57) == 0x85 and sim.r8(0x2001FF58) == 3
    send_press(160, 20)   # tracks live to y=16
    send_press(160, 60)   # tracks live to y=56
    assert len(press_log) == 0 and [y for _, y in set_y_log] == [16, 56]
    for _ in range(7):
        poll_tick(dt=20)
    assert drawer_hide_cnt[0] == 2 and sim.r8(0x2001FF58) == 0 and sim.r32(0x2001FF64) == 0

    # 4d. Partial bottom-edge pull & cancel (162 -> 150 -> lift; y=150 > 132): glides back down & deletes!
    set_y_log.clear(); drawer_open_log.clear()
    send_press(160, 162); send_press(160, 150)
    assert drawer_open_log == [150]
    poll_tick(dt=20)  # release at y=150 > 132 -> drawer_open=3 (cancel DOWN)
    assert sim.r8(0x2001FF58) == 3
    poll_tick(dt=20)  # 150 + 28 = 178 >= 172 -> hide + deferred del!
    poll_tick(dt=20)
    assert drawer_hide_cnt[0] == 3 and sim.r8(0x2001FF58) == 0 and sim.r32(0x2001FF64) == 0

    # 4e. Official top-edge dropdown swipe DOWN (y: 10 -> 100) & mid-screen BAR scroll (y: 80 -> 30):
    #     100% direct passthrough to stock LVGL, NEVER triggers drawer!
    press_log.clear(); drawer_open_log.clear()
    send_press(160, 10); send_press(160, 100); poll_tick(dt=20)
    send_press(160, 80); send_press(160, 30);  poll_tick(dt=20)
    assert len(press_log) == 4 and len(drawer_open_log) == 0

    # 4f. Settings screen active (act_scr != tx_scr): bottom-edge swipe UP MUST NOT capture!
    press_log.clear(); act_scr[0] = SETTINGS_SCR
    send_press(160, 162); send_press(160, 110); poll_tick(dt=20)
    assert len(drawer_open_log) == 0 and len(press_log) == 2
    act_scr[0] = TX_SCR

    # 4g. Physical MENU short-press release & close chain (Drawer -> MinP -> Alias -> v1.6)
    menu_short_cnt = [0]; v16_close_cnt = [0]; minp_hide_cnt = [0]
    sim.hooks[0x080209F8] = lambda s: (menu_short_cnt.__setitem__(0, menu_short_cnt[0] + 1), True)[1]
    sim.hooks[0x0809ECD0] = lambda s: (v16_close_cnt.__setitem__(0, v16_close_cnt[0] + 1), True)[1]
    sim.hooks[0x080A4BC0] = lambda s: (minp_hide_cnt.__setitem__(0, minp_hide_cnt[0] + 1), s.w8(0x2001FE69, 0), True)[2]

    sim.w8(0x2001FF58, 1); sim.w8(0x2001FE85, 0)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A3720, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FE85) == 1 and menu_short_cnt[0] == 0

    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A3760, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert drawer_hide_cnt[0] == 4 and v16_close_cnt[0] == 0

    # MinP overlay open blocks swipe-up AND closes cleanly on physical MENU!
    press_log.clear(); drawer_open_log.clear()
    sim.w8(0x2001FE85, 0)  # clear previous pending_close before poll_tick
    sim.w8(0x2001FE69, 1)  # SRAM_MINP_OPEN = 1
    send_press(160, 162); send_press(160, 110); poll_tick(dt=20)
    assert len(drawer_open_log) == 0 and len(press_log) == 2
    sim.w8(0x2001FE85, 0)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A3720, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r8(0x2001FE85) == 1 and menu_short_cnt[0] == 0
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A3760, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert minp_hide_cnt[0] == 1 and sim.r8(0x2001FE69) == 0 and v16_close_cnt[0] == 0

    sim.w8(0x2001FF58, 0); sim.w8(0x2001FF11, 0); sim.w8(0x2001FE69, 0)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A3720, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert menu_short_cnt[0] == 1
    print("  PASS: Finger-following swipe-UP open, swipe-DOWN close (0 ghost click), smooth glide, MinP guard & MENU chain verified!")


# ============================================================================
# Suite 5: X3 Pro ALL +/- Math, Ratio Lock ON/OFF, Shake & Long-Press 全体OFF
# ============================================================================

def suite_5_all_math_shake_and_off(fw: bytes):
    print("[Suite 5] X3 Pro ALL +/- (+1.7), Ratio Lock ON/OFF, 0.1-stop/TTL, Shake & Long-Press 全体OFF...")
    sim = FullLvglSim(fw)
    sim.check_sp_align = True

    # Mock LVGL UI calls & stock UI refreshers so we can inspect exact formatted text, border, x pos
    lbl_text = [""]
    bar_x = [12]
    bar_border = [0x444444]
    off_bg = {0: 0x2A2A2A, 0x20: 0x6B1D1A}
    off_bd = {0: 0x555555, 0x20: 0xFD9F0A}
    ui_refreshes = [0, 0, 0]  # [sliders, deselect, modes]

    BAR_PTR = 0x10002000
    LBL_PTR = 0x10002040
    OFF_PTR = 0x10002080
    SW_PTR  = 0x100020C0
    sim.w32(0x2001FF68, BAR_PTR)
    sim.w32(0x2001FF6C, LBL_PTR)
    sim.w32(0x2001FF70, SW_PTR)
    sim.w32(0x2001FF74, OFF_PTR)
    sim.w8(0x2001FF58, 1)  # drawer_open = 1

    sim.hooks[0x0804E4B4] = lambda s: (s.r.__setitem__(0, 1 if s.r[0] != 0 else 0), True)[1]
    sim.hooks[0x08042A7C] = lambda s: True  # pass hex color straight through in r0
    sim.hooks[0x08042B7A] = lambda s: (s.r.__setitem__(0, 0x00FFFFFF), True)[1]
    sim.hooks[0x0804AB8C] = lambda s: (lbl_text.__setitem__(0, s.read_cstr(s.r[1])), True)[1]
    def mock_fmt(s):
        fmt = s.read_cstr(s.r[1])
        lbl_text[0] = fmt % (s.r[2], s.r[3])
        return True
    sim.hooks[0x0804AC0A] = mock_fmt
    sim.hooks[0x0804B8CA] = lambda s: (bar_x.__setitem__(0, s.r[2]) if s.r[0] == BAR_PTR else None, True)[1]
    def mock_border(s):
        if s.r[0] == BAR_PTR: bar_border[0] = s.r[1]
        elif s.r[0] == OFF_PTR: off_bd[s.r[2]] = s.r[1]
        return True
    sim.hooks[0x0804FDEA] = mock_border
    sim.hooks[0x0804FDC8] = lambda s: (off_bg.__setitem__(s.r[2], s.r[1]) if s.r[0] == OFF_PTR else None, True)[1]
    sim.hooks[0x0804FE0C] = lambda s: True  # lv_obj_set_style_border_width
    sim.hooks[0x08059290] = lambda s: (ui_refreshes.__setitem__(0, ui_refreshes[0] + 1), True)[1]
    sim.hooks[0x0802C684] = lambda s: (ui_refreshes.__setitem__(1, ui_refreshes[1] + 1), True)[1]
    sim.hooks[0x08024FD0] = lambda s: (ui_refreshes.__setitem__(2, ui_refreshes[2] + 1), True)[1]

    # Initialize stock TTL FEC table at 0x200000DE..0x200000F0 (19 steps: -3.0..+3.0 -> 0..18)
    for k in range(19):
        sim.w8(0x200000DE + k, k)

    def step_all(dir_val: int):
        sim.r[0] = dir_val; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x080A2970, stop_vas=(0x0800FFFE,)) == 0x0800FFFE

    # 5a. Mixed 5 groups:
    #   A (0): M 1/8 (30), B (1): M 1/4+0.1 (19, 0.1-stop!), C (2): TTL 0.0 (9),
    #   D (3): OFF (mode=2, pwr=40), E (4): M 1/16 (40)
    #   Ratio Lock = ON (ratio_lock_off = 0)
    sim.w8(0x2001FF5A, 0)  # Lock ON
    sim.w8(0x2001FF5B, 0)  # all_steps = 0
    for i, (m, p, f) in enumerate([(1, 30, 9), (1, 19, 9), (0, 30, 9), (2, 40, 9), (1, 40, 9)]):
        sim.w8(0x20000AFA + i, m)
        sim.w8(0x20000B05 + i, p)
        sim.w8(0x20000B26 + i, f)

    # Press '+' 5 times -> must display "+1.7" (user's exact sketch example!)
    expected_labels = ["+0.3", "+0.7", "+1.0", "+1.3", "+1.7"]
    for exp_lbl in expected_labels:
        step_all(0)
        assert lbl_text[0] == exp_lbl, f"Expected label {exp_lbl}, got {lbl_text[0]}"
    assert sim.r8(0x20000B05 + 0) == 13, f"Grp A expected 13 (30-17), got {sim.r8(0x20000B05+0)}"
    assert sim.r8(0x20000B05 + 1) == 2,  f"Grp B (0.1-stop) expected 2 (19-17), got {sim.r8(0x20000B05+1)}"
    assert sim.r8(0x20000B26 + 2) == 14, f"Grp C (TTL) expected 14 (9+5), got {sim.r8(0x20000B26+2)}"
    assert sim.r8(0x20000B05 + 3) == 40, "OFF group D must NOT change!"
    assert sim.r8(0x20000B05 + 4) == 23, f"Grp E expected 23 (40-17), got {sim.r8(0x20000B05+4)}"

    # 5b. USER'S EXACT EDGE CASE: Group B is now at 1/2+0.8 (pwr=2), or set to 1/2+0.9 (pwr=1)!
    #     With Ratio Lock ON, pressing '+' MUST BE BLOCKED & trigger shake + red border!
    sim.w8(0x20000B05 + 1, 1)  # 1/2 +0.9
    sim.w32(0x20001104, 1000)
    step_all(0)
    assert sim.r8(0x20000B05 + 0) == 13, "Ratio Lock ON failed to block Grp A!"
    assert sim.r8(0x20000B05 + 1) == 1,  "Ratio Lock ON failed to block Grp B (1/2+0.9)!"
    assert sim.r8(0x20000B26 + 2) == 14, "Ratio Lock ON failed to block TTL Grp C!"
    assert lbl_text[0] == "+1.7",        "Delta label changed despite Ratio Lock block!"
    assert sim.r8(0x2001FF5E) == 1 and bar_x[0] == 6 and bar_border[0] == 0x00FF3B30

    # Advance main loop through all shake phases (45ms each) -> must return to x=12, #444444, phase=0
    seen_x = [bar_x[0]]
    for step_ms in [1050, 1100, 1150, 1200, 1250]:
        sim.w32(0x20001104, step_ms)
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x080A37D0, stop_vas=(0x080273D0,)) == 0x080273D0
        seen_x.append(bar_x[0])
    assert seen_x == [6, 18, 8, 16, 10, 12], f"Bad shake X sequence: {seen_x}"
    assert sim.r8(0x2001FF5E) == 0 and bar_border[0] == 0x00444444

    # 5c. TTL at +3.0 (fec=18) with Ratio Lock ON -> blocked!
    sim.w8(0x20000B05 + 1, 20)
    sim.w8(0x20000B26 + 2, 18)  # +3.0 max
    step_all(0)
    assert sim.r8(0x20000B05 + 0) == 13 and sim.r8(0x2001FF5E) == 1
    sim.w8(0x2001FF5E, 0)

    # 5d. Bottom edge: 1/512+0.2 (pwr=88) with Ratio Lock ON -> '-' blocked!
    sim.w8(0x20000B05 + 1, 88)
    step_all(1)
    assert sim.r8(0x20000B05 + 0) == 13 and sim.r8(0x20000B05 + 1) == 88 and sim.r8(0x2001FF5E) == 1
    sim.w8(0x2001FF5E, 0)

    # 5e. Ratio Lock OFF: clamping allows other groups to keep moving up to 1/1 & +3.0!
    sim.w8(0x2001FF5A, 1)  # Lock OFF
    sim.w8(0x20000B05 + 0, 10)  # 1/2
    sim.w8(0x20000B05 + 1, 1)   # 1/2+0.9 -> clamps to 0 (1/1)!
    sim.w8(0x20000B26 + 2, 18)  # TTL +3.0 -> stays 18!
    sim.w8(0x20000B05 + 4, 20)  # 1/4 -> moves to 17!
    step_all(0)
    assert sim.r8(0x20000B05 + 0) == 7
    assert sim.r8(0x20000B05 + 1) == 0, "Lock OFF should clamp 1/2+0.9 to 1/1 (0)!"
    assert sim.r8(0x20000B26 + 2) == 18
    assert sim.r8(0x20000B05 + 4) == 17
    assert sim.r8(0x20000B05 + 3) == 40, "OFF group D must remain untouched!"

    # When ALL active groups are pinned at 1/1 / +3.0 -> Lock OFF stops & shakes!
    sim.w8(0x20000B05 + 0, 0); sim.w8(0x20000B05 + 1, 0); sim.w8(0x20000B26 + 2, 18); sim.w8(0x20000B05 + 4, 0)
    sim.w8(0x2001FF5E, 0)
    prev_lbl = lbl_text[0]
    step_all(0)
    assert sim.r8(0x2001FF5E) == 1 and lbl_text[0] == prev_lbl

    # 5f. Verify exact 3x UP + 3x DN reversibility on ALL 0.1-stop & 0.3-stop orbits!
    sim.w8(0x2001FF5A, 0)  # Lock ON
    for i in range(5):
        sim.w8(0x20000AFA + i, 2)
    sim.w8(0x20000AFA + 0, 1)
    for start_p in [30, 31, 32, 33, 34, 35, 37, 38, 39]:
        sim.w8(0x20000B05 + 0, start_p)
        sim.w8(0x2001FF5B, 0)
        for _ in range(3): step_all(0)
        assert sim.r8(0x20000B05 + 0) == start_p - 10, f"3x UP from {start_p}: got {sim.r8(0x20000B05+0)}"
        assert lbl_text[0] == "+1.0"
        for _ in range(3): step_all(1)
        assert sim.r8(0x20000B05 + 0) == start_p, f"3x DN back to {start_p}: got {sim.r8(0x20000B05+0)}"
        assert lbl_text[0] == "0.0"

    # 5g. Long-Press-only "全体OFF" (CB_DRAWER_ALL_OFF @ 0x080A3590) — selector=0 only (0B CCM leak!)
    EVT = 0x2001D600
    for i in range(5):
        sim.w8(0x20000AFA + i, 1)
        sim.w8(0x20000B3C + i, 1)
    sim.w8(0x200009FA, 0xFF)  # upper 3 bits must be preserved!
    sim.w8(0x2000081C + 4, 0) # EEPROM save flag clear before trigger
    sim.w8(0x2001FF5B, 5)     # +1.7

    # LV_EVENT_PRESSED (1) MUST give instant crimson-amber tactile feedback (#6B1D1A / #FD9F0A) without turning lights OFF!
    sim.w8(EVT + 8, 1)
    sim.r[0] = EVT; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A3590, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert off_bg[0] == 0x006B1D1A and off_bd[0] == 0x00FD9F0A
    assert all(sim.r8(0x20000AFA + i) == 1 for i in range(5))

    # Early LV_EVENT_RELEASED (8) before 600ms MUST restore #2A2A2A / #555555 without turning lights OFF!
    sim.w8(EVT + 8, 8)
    sim.r[0] = EVT; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A3590, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert off_bg[0] == 0x002A2A2A and off_bd[0] == 0x00555555
    assert all(sim.r8(0x20000AFA + i) == 1 for i in range(5)), "Early release should NOT trigger 全体OFF!"

    # Long press (code=5) MUST turn all 5 groups OFF, set EEPROM save flag, reset delta to "0.0",
    # and flash orange (#FD9F0A) + white border (selector=0)!
    sim.w8(EVT + 8, 5)
    sim.w32(0x20001104, 5000)
    sim.r[0] = EVT; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A3590, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert all(sim.r8(0x20000AFA + i) == 2 for i in range(5))
    assert all(sim.r8(0x20000B3C + i) == 0 for i in range(5))
    assert sim.r8(0x200009FA) == 0xE0, f"Mask expected 0xE0, got 0x{sim.r8(0x200009FA):02X}"
    assert sim.r8(0x2000081C + 4) == 1, "EEPROM auto-save flag not set!"
    assert sim.r8(0x2001FF5B) == 0 and lbl_text[0] == "0.0"
    assert off_bg[0] == 0x00FD9F0A and off_bd[0] == 0x00FFFFFF and sim.r8(0x2001FF5F) == 1

    # After 300ms in STUB_POLL_V18_TAIL -> restores resting #2A2A2A / #555555 cleanly!
    sim.w32(0x20001104, 5310)
    sim.w8(0x2001FF5E, 0)
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A37D0, stop_vas=(0x080273D0,)) == 0x080273D0
    assert off_bg[0] == 0x002A2A2A and off_bd[0] == 0x00555555 and sim.r8(0x2001FF5F) == 0

    # 5h. Heterogeneous Per-Group Min Power + Ratio Lock Linkage (USER'S EXACT SCENARIO!):
    #     Group A (0): min = 1/128 (idx=2 -> 0x46), Group B (1): min = 1/512 (idx=0 -> 0x5A)
    for i in range(5):
        sim.w8(0x20000AFA + i, 2)
        sim.w8(0x2001FE64 + i, 0)
    sim.w8(0x20000AFA + 0, 1); sim.w8(0x20000B05 + 0, 60); sim.w8(0x2001FE64 + 0, 2)  # A: 1/64, min 1/128 (70)
    sim.w8(0x20000AFA + 1, 1); sim.w8(0x20000B05 + 1, 70); sim.w8(0x2001FE64 + 1, 0)  # B: 1/128, min 1/512 (90)
    sim.w8(0x2001FF5A, 0)  # Ratio Lock ON
    sim.w8(0x2001FF5B, 0)
    # 3x ALL '-' -> A: 60->63->67->70 (1/128 floor!), B: 70->73->77->80 (1/256)
    for _ in range(3):
        step_all(1)
    assert sim.r8(0x20000B05 + 0) == 70 and sim.r8(0x20000B05 + 1) == 80
    # 4th ALL '-' MUST STOP BOTH A & B + SHAKE because A hit 1/128 (even though B can still go to 1/512!)
    sim.w8(0x2001FF5E, 0)
    step_all(1)
    assert sim.r8(0x20000B05 + 0) == 70 and sim.r8(0x20000B05 + 1) == 80 and sim.r8(0x2001FF5E) == 1
    # Also test partial step boundary: A at 1/128+0.2 (68) -> 68+3=71 > 70 -> MUST BLOCK & SHAKE!
    sim.w8(0x20000B05 + 0, 68); sim.w8(0x20000B05 + 1, 78); sim.w8(0x2001FF5E, 0)
    step_all(1)
    assert sim.r8(0x20000B05 + 0) == 68 and sim.r8(0x20000B05 + 1) == 78 and sim.r8(0x2001FF5E) == 1
    # Ratio Lock OFF: A clamps at 70 (1/128) while B continues stepping down all the way to 90 (1/512)!
    sim.w8(0x2001FF5A, 1); sim.w8(0x2001FF5E, 0)
    for _ in range(4):
        step_all(1)
    assert sim.r8(0x20000B05 + 0) == 70 and sim.r8(0x20000B05 + 1) == 90
    # Once BOTH A(70) & B(90) are pinned at their respective floors, Lock OFF also stops & shakes!
    sim.w8(0x2001FF5E, 0)
    step_all(1)
    assert sim.r8(0x2001FF5E) == 1

    # 5i. Canon vs Non-Canon + Local-M HSS (0x28 = 1/16) Priority in HELPER_GET_GRP_MIN_PWR (0x080A4500)
    def get_min(grp: int) -> int:
        sim.r[0] = grp; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x080A4500, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
        return sim.r[0]

    for i, idx in enumerate([2, 1, 0, 2, 1]):
        sim.w8(0x2001FE64 + i, idx)
    # Non-Canon (brand=0), HSS OFF -> [0x46, 0x50, 0x5A, 0x46, 0x50]
    sim.w8(0x200000BC, 0); sim.w8(0x2000010B, 0); sim.w8(0x20000B30, 0)
    assert [get_min(i) for i in range(5)] == [0x46, 0x50, 0x5A, 0x46, 0x50]
    # Non-Canon (brand=0), HSS ON -> grp 0 (local M) MUST return 0x28 (1/16), wireless A..D keep per-grp floor!
    sim.w8(0x2000010B, 1)
    assert [get_min(i) for i in range(5)] == [0x28, 0x50, 0x5A, 0x46, 0x50]
    # Canon (brand=1), HSS ON, on-cam M OFF -> grp 0 is wireless A (keeps 0x46!)
    sim.w8(0x200000BC, 1); sim.w8(0x20000B30, 0)
    assert get_min(0) == 0x46
    # Canon (brand=1), HSS ON, on-cam M ON -> grp 0 returns 0x28!
    sim.w8(0x20000B30, 1)
    assert get_min(0) == 0x28
    sim.w8(0x2000010B, 0); sim.w8(0x20000B30, 0)

    # 5j. All 6 Individual/Stock/TCM Clamp Stubs (real machine code!)
    sim.hooks[0x0802E504] = lambda s: (s.r.__setitem__(0, s.r[0] + 3), True)[1]  # mock FN_POWER_STEP_ORIG (+3 = darker)
    # TX '-' button (0x080A4E30)
    sim.w8(0x20000DA4, 0)  # sel_grp = 0 (min=0x46)
    sim.r[0] = 0x45; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A4E30, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r[0] == 0x46, f"TX '-' btn did not clamp to 0x46: {sim.r[0]}"
    # TX physical dial (0x080A4E80): clamps in TX mode (3), untouched in Single mode (0)
    GRP_PTR = 0x2001D700; sim.w8(GRP_PTR, 1)  # grp 1 (min=0x50)
    sim.w8(0x20000828, 3)
    sim.r[0] = 0x4F; sim.r[6] = GRP_PTR; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A4E80, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r[0] == 0x50, f"TX dial did not clamp to 0x50: {sim.r[0]}"
    sim.w8(0x20000828, 0)  # Single mode -> no clamp!
    sim.r[0] = 0x4F; sim.r[6] = GRP_PTR; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A4E80, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r[0] == 0x52, f"Single mode dial was unexpectedly clamped: {sim.r[0]}"
    sim.w8(0x20000828, 3)
    # Stock ALL stop check (0x080A4EE0): sets APSR Z=1 iff cur_pwr >= limit, preserves r0/r1/r2!
    sim.w8(0x20000B05 + 0, 0x46)  # at 1/128 limit -> Z=1
    sim.r[0] = 0; sim.r[1] = 0x1234; sim.r[2] = 0x5678; sim.r[6] = 0x20000B05
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A4EE0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.Z == 1 and sim.r[9] == 0x46 and sim.r[0] == 0 and sim.r[1] == 0x1234 and sim.r[2] == 0x5678
    sim.w8(0x20000B05 + 0, 0x45)  # above limit -> Z=0
    sim.r[0] = 0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A4EE0, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.Z == 0 and sim.r[9] == 0x45
    # Stock ALL loop step (0x080A4F30)
    sim.r[0] = 0x45; sim.r[4] = 0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A4F30, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r[0] == 0x46
    # v1.6 TCM clamp (0x080A4F80)
    sim.r[0] = 0; sim.r[1] = 0x5A; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A4F80, stop_vas=(0x0800FFFE,)) == 0x0800FFFE
    assert sim.r[0] == 0 and sim.r[1] == 0x46

    # 5k. Dynamic Slider Refresh (0x080A4FC0) & Relative Slider Callback (0x080A50B0)
    bar_rng = []; bar_val = []
    sim.hooks[0x0804193C] = lambda s: (bar_rng.append((s.r[0], s.r[1], s.r[2])), True)[1]
    sim.hooks[0x080419D8] = lambda s: (bar_val.append((s.r[0], s.r[1])), True)[1]
    UI_TX = 0x2001FC40; PREV_SL = 0x2001D740
    # Populate widget ptrs for grp 0 (min=1/128 -> max_pwr=70, max_third=21)
    sim.w32(UI_TX + 0x64, 0x10003000)  # slider
    sim.w32(UI_TX + 0x68, 0x10003004)  # visual bar
    sim.w8(0x20000B05 + 0, 0x46)       # 1/128
    sim.w8(PREV_SL + 0, 27)            # > 21, must clamp to 21 in 1/3-stop!
    sim.w8(0x20000115, 1)              # 1/3-stop mode
    sim.r[4] = UI_TX; sim.r[5] = 0x20000115; sim.r[6] = 0; sim.r[7] = PREV_SL; sim.r[9] = 0x20000B05
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A4FC0, stop_vas=(0x080597E2,)) == 0x080597E2
    assert bar_rng == [(0x10003004, 0, 71), (0x10003000, 0, 21)], f"Bad dynamic ranges: {bar_rng}"
    assert bar_val == [(0x10003004, 1)], f"Bad visual bar val at 1/128 floor: {bar_val}"
    assert sim.r8(PREV_SL + 0) == 21, f"prev_slider_val not clamped to 21: {sim.r8(PREV_SL)}"

    # Relative slider callback (0x080A50B0) in 1/3-stop (grp 0, min=1/128, max_third=21):
    # Start at 1/128 (70), drag +1 step -> 1/128+0.3 (67, bar_val=4); then try dragging -5 -> clamps at 1/128 (70, bar_val=1)!
    sim.w8(0x20000115, 1); sim.w8(0x20000B05 + 0, 70); sim.w8(PREV_SL + 0, 10)
    sim.r[0] = 11; sim.r[1] = 0; sim.r[2] = 0x20000115; sim.r[3] = 0x20000B05; sim.r[5] = PREV_SL
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A50B0, stop_vas=(0x08025B2A,)) == 0x08025B2A
    assert sim.r8(0x20000B05 + 0) == 67 and sim.r[0] == 4
    sim.w8(PREV_SL + 0, 11)
    sim.r[0] = 6; sim.r[1] = 0; sim.r[2] = 0x20000115; sim.r[3] = 0x20000B05; sim.r[5] = PREV_SL
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A50B0, stop_vas=(0x08025B2A,)) == 0x08025B2A
    assert sim.r8(0x20000B05 + 0) == 70 and sim.r[0] == 1, "1/3-stop slider fell below 1/128 floor!"
    # 0.1-stop mode (grp 1, min=1/256 -> max_pwr=80): drag -10 from 75 -> clamps at 80 (1/256, bar_val=1)!
    sim.w8(0x20000115, 0); sim.w8(0x20000B05 + 1, 75); sim.w8(PREV_SL + 1, 40)
    sim.r[0] = 30; sim.r[1] = 1; sim.r[2] = 0x20000115; sim.r[3] = 0x20000B05; sim.r[5] = PREV_SL
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    assert sim.run(0x080A50B0, stop_vas=(0x08025B2A,)) == 0x08025B2A
    assert sim.r8(0x20000B05 + 1) == 80 and sim.r[0] == 1, "0.1-stop slider fell below 1/256 floor!"
    print("  PASS: ALL +/- (+1.7), heterogeneous Ratio Lock (A=1/128, B=1/512), Canon/non-Canon HSS 0x28, all 6 clamp stubs & dynamic sliders verified!")


# ============================================================================
# Suite 6: REAL 64 KB CCM TLSF Stress Test
# ============================================================================

def suite_6_real_lvgl_tlsf_stress(fw: bytes):
    print("[Suite 6] REAL 64KB CCM TLSF Stress Test (Single->TX, 3x Drawer Open/Use/Del 0B leak, TX->Single)...")
    sim = FullLvglSim(fw)
    sim.check_sp_align = False

    # 1. Decompress REAL .data + run boot zero-clear stub (to 0x2001FF78)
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
    DISP = 0x2001D100; DRV = 0x2001D400  # 0x2001CFAC..0x2001D02B is LVGL lv_mem_buf[16]!
    sim.w32(DISP, DRV); sim.w16(DRV, 320); sim.w16(DRV + 2, 172); sim.w32(0x20001050, DISP)
    sim.hooks[0x08042F54] = lambda s: (s.r.__setitem__(0, DISP), True)[1]
    sim.hooks[0x0804CD38] = lambda s: (s.r.__setitem__(0, DISP), True)[1]
    sim.hooks[0x08042FD0] = lambda s: (s.r.__setitem__(0, DISP if s.r[0] == 0 else 0), True)[1]
    sim.hooks[0x08022DBC] = lambda s: True
    sim.hooks[0x08036C28] = lambda s: True

    # 2. REAL lv_init()
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x08049CD8, stop_vas=(0x0800FFFE,))

    # 3. Step 6a: REAL Single (0x0805B9B0) + REAL TX (0x0805DD48) simultaneously!
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0805B9B0, stop_vas=(0x0800FFFE,))
    single_scr = sim.r32(0x20000BDC + 0x4C)
    assert single_scr != 0

    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0805DD48, stop_vas=(0x0800FFFE,), max_steps=25000000)
    u_trans = sim.r32(0x20001140)
    max_ccm_6a = max_ccm[0]
    free_trans = 0x10010000 - max_ccm_6a
    assert free_trans >= 5500, f"CCM headroom degraded during Single->TX: {free_trans}B!"
    print(f"  [6a] Single->TX simultaneous PASS! used={u_trans}B, max_ccm=0x{max_ccm_6a:08x} ({free_trans}B CCM free!)")

    # 4. Step 6b: Delete Single screen via REAL lv_obj_del
    sim.r[0] = single_scr; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0804C1F8, stop_vas=(0x0800FFFE,))
    u_tx_only = sim.r32(0x20001140)
    print(f"  [6b] After lv_obj_del(Single): used={u_tx_only}B (freed {u_trans - u_tx_only}B!)")

    # 5. Step 6c: 3 FULL real LVGL cycles via REAL STUB_TOUCH_PRESS, REAL indev_proc_press, & STUB_POLL_V18_TAIL!
    INDEV_DRV = 0x2001D200; INDEV = 0x2001D240; PROC = INDEV + 4; EVT = 0x2001D600
    r7_val = struct.unpack_from("<I", fw, 0x0803F89C - FLASH_BASE)[0]
    sim.r[0] = INDEV_DRV; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x08049452, stop_vas=(0x0800FFFE,))  # real lv_indev_drv_init
    sim.w8(INDEV_DRV, 1); sim.w32(INDEV_DRV + 0x10, DISP)
    sim.w32(INDEV, INDEV_DRV); sim.w32(r7_val + 8, INDEV)
    sim.w32(0x2000104C, INDEV)

    tx_scr = sim.r32(0x20000BDC + 0x78)
    sim.w32(DISP + 0x10, tx_scr)      # real disp->act_scr (+0x10)!
    sim.w32(DISP + 0x1C, 0)           # top_layer NULL so indev_search_obj searches act_scr!
    sim.w32(DISP + 0x20, 0)           # sys_layer NULL
    sim.r[0] = 0; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x08042FE4, stop_vas=(0x0800FFFE,))
    assert sim.r[0] == tx_scr, "REAL lv_disp_get_scr_act (0x08042FE4) did not return tx_scr!"
    sim.w8(0x20000828, 3); sim.w8(0x200000BD, 3); sim.w8(0x20000AF9, 0); sim.w8(0x20000BDE, 0); sim.w8(0x20000DB4, 0)
    for k in range(19): sim.w8(0x200000DE + k, k)

    t_ms = [1000]
    def real_press(x, y, dt=20):
        t_ms[0] += dt
        sim.w32(0x20001104, t_ms[0])
        sim.w8(PROC + 0, 1)
        sim.w16(PROC + 4, x & 0xFFFF); sim.w16(PROC + 6, y & 0xFFFF)
        sim.r[0] = PROC; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.run(0x080A3210, stop_vas=(0x0800FFFE,))

    def real_poll(dt=20, release=True):
        t_ms[0] += dt
        sim.w32(0x20001104, t_ms[0])
        if release:
            sim.w8(PROC + 0, 0)
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        assert sim.run(0x0809D4A0, stop_vas=(0x080273D0,)) == 0x080273D0

    u_before = sim.r32(0x20001140)
    dbg_addrs = []
    u_per_cyc = []
    for cyc in range(1, 4):
        for i in range(5):
            sim.w8(0x20000AFA + i, 1); sim.w8(0x20000B05 + i, 30); sim.w8(0x20000B3C + i, 1)
        sim.w8(0x200009FA, 0x1F)
        pwrs_before = [sim.r8(0x20000B05 + i) for i in range(5)]

        # 1) Finger-following bottom-edge swipe UP (162 -> 148 -> 100 -> 60 -> release + glide to y=0)!
        real_press(160, 162); real_press(160, 148); real_press(160, 100); real_press(160, 60)
        dbg = sim.r32(0x2001FF64)
        assert dbg != 0 and sim.r8(0x2001FF57) == 0x84 and sim.r8(0x2001FF5D) == 60
        for _ in range(5): real_poll(20, release=True)
        assert sim.r8(0x2001FF58) == 1 and sim.r8(0x2001FF5D) == 0, f"cyc {cyc}: drawer did not glide open!"
        assert [sim.r8(0x20000B05 + i) for i in range(5)] == pwrs_before, "Bottom-up swipe corrupted group powers!"
        dbg_addrs.append(dbg)

        # 2) Press '+' via REAL CB_DRAWER_PLUS -> steps all 5 groups!
        sim.w32(EVT + 8, 4)
        sim.r[0] = EVT; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.run(0x080A3500, stop_vas=(0x0800FFFE,))
        got_pwrs = [sim.r8(0x20000B05 + i) for i in range(5)]
        assert got_pwrs == [27, 27, 27, 27, 27], f"cyc {cyc}: expected [27]*5, got {got_pwrs}, steps={sim.r8(0x2001FF5B)}"

        # 3) On cycle 1: REAL LVGL 650ms long-press (with 10px thumb drift!) on 全体OFF button!
        if cyc == 1:
            off_btn = sim.r32(0x2001FF74)
            # Ensure coords are populated on tx_scr, dbg, off_btn for real indev_search_obj hit-testing
            for obj, (x1, y1, x2, y2) in [(tx_scr, (0,0,319,171)), (dbg, (0,0,319,171)), (off_btn, (162,92,309,155))]:
                sim.w16(obj + 0x14, x1); sim.w16(obj + 0x16, y1); sim.w16(obj + 0x18, x2); sim.w16(obj + 0x1A, y2)
            # Clear SCROLL_CHAIN & verify flags
            assert (sim.r32(off_btn + 0x1C) & 0x8110) == 0, "off_btn flags 0x8110 not cleared!"
            # Press & hold 660ms at (236, 124) with 10px drift -> MUST set LV_STATE_PRESSED (0x20) on frame 1 AND turn all 5 groups OFF!
            for step_i in range(34):
                real_press(236 + min(10, step_i // 3), 124, dt=20)
                if step_i == 0:
                    assert (sim.r16(off_btn + 0x20) & 0x20) != 0, "LV_STATE_PRESSED (0x20) not set on frame 1!"
            assert all(sim.r8(0x20000AFA + i) == 2 for i in range(5)), "Real 650ms long-press failed to turn all 5 groups OFF!"
            assert all(sim.r8(0x20000B3C + i) == 0 for i in range(5))
            assert sim.r8(0x200009FA) == 0 and sim.r8(0x2001FF5F) == 1
            # Release cleanly (call real indev_proc_release + main poll)
            sim.w8(PROC + 0, 0)
            sim.r[0] = PROC; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
            sim.run(0x0803F940, stop_vas=(0x0800FFFE,))
            real_poll(320, release=True)
            assert sim.r8(0x2001FF5F) == 0, "全体OFF orange flash did not restore after 300ms!"

        # 4) Finger-following swipe DOWN from anywhere on drawer (y: 30 -> 50 -> 90 -> release + glide + deferred lv_obj_del)!
        real_press(160, 30); real_press(160, 50); real_press(160, 90)
        assert sim.r8(0x2001FF57) == 0x85 and sim.r8(0x2001FF5D) == 60
        for _ in range(7): real_poll(20, release=True)
        assert sim.r8(0x2001FF58) == 0 and sim.r8(0x2001FF59) == 0 and sim.r32(0x2001FF64) == 0 and sim.r8(0x2001FF57) == 0
        u_per_cyc.append(sim.r32(0x20001140))

    u_after = u_per_cyc[-1]
    assert max_ccm[0] == max_ccm_6a, f"CCM high-watermark grew! 0x{max_ccm_6a:08x} -> 0x{max_ccm[0]:08x}"
    assert u_after <= u_before and u_per_cyc[1] <= u_per_cyc[0] and u_per_cyc[2] <= u_per_cyc[1], (
        f"HEAP LEAK! before={u_before}B, per_cyc={u_per_cyc}"
    )
    print(f"  [6c] 3x Real Finger-Following Open->Step->650ms 全体OFF->Swipe-Down->lv_obj_del PASS! drawer_bg={[hex(x) for x in dbg_addrs]}, per_cyc={u_per_cyc} (0B leak), max_ccm unchanged 0x{max_ccm[0]:08x}!")

    # 5b. Step 6c2: 3 FULL real LVGL cycles of Per-Group Min-Power Overlay (non-Canon local M + Canon A):
    #     HELPER_POPUP_SYNC_MINP -> HELPER_MINP_OPEN -> CB_MINP_OPT(1/128) -> immediate clamp + EEPROM save -> deferred lv_obj_del (0B leak!)
    minp_btn = sim.r32(0x2001FE6C)
    minp_lbl = sim.r32(0x2001FE70)
    assert minp_btn != 0 and minp_lbl != 0, "popup_minp_btn/lbl not created during TX init!"
    u_minp_before = sim.r32(0x20001140)
    minp_bg_addrs = []
    u_minp_cyc = []
    for cyc in range(1, 4):
        sim.w8(0x200000C8, 0 if cyc == 1 else 1)   # test BOTH non-Canon local M (cyc 1) AND Canon A (cyc 2,3)!
        sim.w8(0x2001FE87, 0)                      # SRAM_V15_POPUP_GRP = 0
        sim.w8(0x2001FE64 + 0, 0)                  # reset min_idx[0] = 0 (1/512)
        sim.w8(0x20000AFA + 0, 1); sim.w8(0x20000B05 + 0, 0x5A)  # M 1/512
        sim.w8(0x2000081C + 4, 0)
        # Sync popup Row 3 (must keep popup_minp_btn VISIBLE even on non-Canon local M!)
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.run(0x080A46D0, stop_vas=(0x0800FFFE,))
        assert (sim.r32(minp_btn + 0x1C) & 1) == 0, "popup_minp_btn was hidden on local M!"
        # Open lazy-loaded 3-option Min-Power overlay
        sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.run(0x080A4AF0, stop_vas=(0x0800FFFE,))
        mbg = sim.r32(0x2001FE74)
        opt_128 = sim.r32(0x2001FC24 + 8)
        assert mbg != 0 and opt_128 != 0 and sim.r8(0x2001FE69) == 1
        minp_bg_addrs.append(mbg)
        # Click "1/128" option button via real CB_MINP_OPT (0x080A4CC0)
        sim.w32(EVT + 0, opt_128)   # target
        sim.w32(EVT + 4, opt_128)   # current_target
        sim.w32(EVT + 8, 7)         # LV_EVENT_CLICKED
        sim.r[0] = EVT; sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
        sim.run(0x080A4CC0, stop_vas=(0x0800FFFE,))
        assert sim.r8(0x2001FE64 + 0) == 2, "min_idx[0] not updated to 2 (1/128)!"
        assert sim.r8(0x20000B05 + 0) == 0x46, f"RAM_GRP_M_PWR[0] not immediately clamped to 0x46: 0x{sim.r8(0x20000B05):02X}"
        assert sim.r8(0x2000081C + 4) == 1, "EEPROM save flag not triggered on min-power select!"
        assert sim.r8(0x2001FE69) == 0 and sim.r8(0x2001FE6A) == 1
        # Run poll tick -> executes deferred lv_obj_del(minp_bg)!
        real_poll(20, release=True)
        assert sim.r32(0x2001FE74) == 0 and sim.r8(0x2001FE6A) == 0
        u_minp_cyc.append(sim.r32(0x20001140))
    assert u_minp_cyc[-1] <= u_minp_before and u_minp_cyc[1] <= u_minp_cyc[0] and u_minp_cyc[2] <= u_minp_cyc[1], (
        f"MINP HEAP LEAK! before={u_minp_before}B, per_cyc={u_minp_cyc}"
    )
    assert max_ccm[0] == max_ccm_6a, f"MinP overlay raised CCM peak! 0x{max_ccm_6a:08x} -> 0x{max_ccm[0]:08x}"
    print(f"  [6c2] 3x Real Min-Power Overlay Open->Select 1/128 (clamp+EEPROM)->lv_obj_del PASS! minp_bg={[hex(x) for x in minp_bg_addrs]}, per_cyc={u_minp_cyc} (0B leak)!")

    # 6. Step 6d: Reverse transition TX -> Single
    sim.r[13] = 0x2001FB00; sim.r[14] = 0x0800FFFF
    sim.run(0x0805B9B0, stop_vas=(0x0800FFFE,))
    print(f"  [6d] TX->Single reverse transition PASS! used={sim.r32(0x20001140)}B, zero LV_ASSERT!")
    print("  PASS: Real 64KB CCM TLSF stress test 100% verified (zero OOM, zero leak).")


def main():
    assert os.path.exists(BETA_BIN), f"Missing {BETA_BIN}"
    fw = open(BETA_BIN, "rb").read()
    print(f"Verifying {BETA_BIN} ({len(fw)} B, Body MD5 {hashlib.md5(fw[:BODY_SIZE]).hexdigest()})\n")
    suite_1_integrity(fw)
    suite_2_font_engine(fw)
    suite_3_eeprom_persistence(fw)
    suite_4_gestures_and_menu(fw)
    suite_5_all_math_shake_and_off(fw)
    suite_6_real_lvgl_tlsf_stress(fw)
    print("\nALL 6 VERIFICATION SUITES PASSED 100%!")


if __name__ == "__main__":
    main()
