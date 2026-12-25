# Godox iT32 V1.18 固件修改交接文档 (Handoff)

> **版本二选一口径（同步 `固件升级指南.txt`）**：**`releases/v2.X/iT32_V1.18.bin`【最新全功能正式版 · 佳能用户强烈建议更新】**（在 `v1.9.1` 基础上集成 `Solo/HOLD`、三击锁组、抽屉 `Undo/Redo`、双击弹窗 `Beep` 蜂鸣器开关、长按 `Roll Call` 逐组点名及 `默认拍/单拍/群拍` 切换，彻底修复佳能分体 TTL 亮度暴增 `2×/3× FEC`，完成空间优化、UI 精修及开机锁屏 3 行署名小字 `15px`）；**`releases/v1.9.1/iT32_V1.18.bin`【保底稳定版】**（含索尼 `X5S` 重启修复与 `v1.0..v1.9.1` 全部功能）。**其他品牌用户（索尼/尼康/富士/OM/徕卡）也可以更新 `v2.X`，但可能存在未验证但影响很小的 Bug，若介意可以选择 `releases/v1.9.1`，同时欢迎反馈修复！**目前全部 14 个正式版本 **`releases/v1.0` ~ `releases/v2.X`** 均已归档至 `releases/`（只读）。完整逆向架构、内存地图、IGBT 查表与修改日志见 `README.md`。

---

## 1. 当前产物与实机验证状态

| 文件路径 | 说明 | 实机验证状态 / 校验 |
| :--- | :--- | :--- |
| `iT32_V1.18.bin` | 官方原版固件（最低 1/128，4 组） | **只读基线（严禁修改）** (Body MD5: `fb7063e25ebc0803b3a3d6edc4afcdf6`) |
| `releases/v1.0/iT32_V1.18.bin` | 1/256 解锁版（原 `patched_256`） | **全平台完美运行（只读）** (Body MD5: `6811e2fe7a14c3f070bd59f0b3aaad50`) |
| `releases/v1.1/iT32_V1.18.bin` | 1/512 解锁版（原 `patched_512`，S1/S2 保持 1/256） | **佳能口完美运行，其他品牌未知（只读）** (Body MD5: `fcfa61935411546370b5c944d69f2428`) |
| `releases/v1.2/iT32_V1.18.bin` | 1/512 + 5 组解锁版（原 `patched_512_5grp`） | **已在佳能 (X5C) 和索尼 (X5S) 实机验证通过（只读）** (Body MD5: `3a33e1a42a6ae93ba0cf1d0cef6dce00`, Full MD5: `542cc483994f011901ae7e4e01d58435`, 共改 808 B，含 X5C 3 B) |
| `releases/v1.3/iT32_V1.18.bin` | **1/512 + 5 组 + 0.1 步长切换版**（原 `patched_512_5grp_step01`，`1/1` 处物理滚轮向上多拨 3 拍双向切换 `0.3 ↔ 0.1`） | **已在佳能 (X5C) 实机验证通过；5 大仿真全过（只读）** (Body MD5: `4dbfdb740a4e8e994c753e9c2f386216`, Full MD5: `b449636f700319e1c62a8441b384087a`, 共改 975 B) |
| `releases/v1.4/iT32_V1.18.bin` | **1/512 + 5 组 + 0.1 步长 + 佳能 TX/分体后帘同步版**（原 `patched_512_5grp_step01_rear`） | **已在佳能 (X5C / EOS R6 Mark III) 100% 实机验证通过；尼康/索尼原厂可在相机菜单开启后帘；5 大仿真全过（只读）** (Body MD5: `62506085c66f6b91ef7c01222a450de2`, Full MD5: `80badc7bd6dfdf4c8f8b947efb032292`, 共改 1,213 B) |
| `releases/v1.5/iT32_V1.18.bin` | **1/512 + 5 组 + 0.1 步长 + 佳能后帘 + 造型灯全功能版**（原 `modlamp_v3`，`MENU` 长按开关本机/TX 全激活组+本机 + TX 双击 BAR `290×152 px` 三行大弹窗/官方 `U+E692` 返回键/`1..10` 亮度滑块/第 3 行预留扩展位；X5 0 改动） | **已在佳能 (X5C) + V480 / AD600BM / V850III 实机验证通过；3 大仿真全过（只读）** (Body MD5: `f1688878bef505be2722616f52a9c069`, Full MD5: `d36b27014e52ac8c3910724017f6ea71`, 共改 3,157 B) |
| `releases/v1.6/iT32_V1.18.bin` | **1/512 + 5 组 + 0.1 步长 + 佳能后帘 + 造型灯 + 第 3 行单组远程变焦（`0xB2`）+ TX 全局分组 TCM**（懒加载顶层焦距弹窗 `20mm..200mm` + `--`，副灯需设为 `A--`；菜单 TCM 扩展至 TX 无线每组 `0xB9` 与本机 `0x20000B90`；X5 0 改动） | **已在实机验证通过（TCM 与 `A--` 变焦联动正常）；5 大仿真全过（只读）** (Body MD5: `d11f3abfa19bf932bc287b11da7344d3`, Full MD5: `bd84169bd1a1d4b97370675f8e22e574`, 共改 5,795 B) |
| `releases/v1.6.1/iT32_V1.18.bin` | v1.6 全功能 + 索尼 `X5S` `1/512..1/256` 重启彻底修复（`+18 B`）+ `0.1/0.3` 步长切换改为 5 格防误触（`+1 B`） | **已通过佳能 + 索尼 A7C2 / A9 III / A7M5 多轮实机验证全通（只读归档）** (Body MD5: `cff71cc10cc813808f087018e0afb696`, Full MD5: `c47db3e4ab8eef8d431751dfbb54fdd8`, 共改 5,814 B) |
| `releases/v1.7/iT32_V1.18.bin` | v1.6.1 全功能 + TX 组别字母长按切换竖排汉字别名（`4×3` 十二宫格，粗体 4bpp 字库，彩色横条居中避让，X5 底座 0 改动；Tips：建议长按屏幕左边缘触发） | 已实机验收通过；4 大验证套件全过（只读） (Body MD5: `173cad985183d95ea19ba5adf21d268c`, Full MD5: `f15a4e10855211d5b5406ab1d07fdebe`, 共改 11,549 B) |
| `releases/v1.8/iT32_V1.18.bin` | v1.7 全功能 + 底部上划跟手全局控制台抽屉（X3 Pro `ALL ±0.3` + 光比锁 + 长按 `全体OFF`）+ 每组独立 `最低功率`（`1/512 / 1/256 / 1/128` 全路径钳位与光比锁联动）+ 自定义组名/最低功率/光比锁全掉电记忆（常规细体、X5 底座 0 改动） | **已实机验收完全通过；6 大验证套件全过（只读）** (Body MD5: `512a5af969fca51978cf1e9b6c872fd9`, Full MD5: `2e8436e0cbd3f4fb397bfc4417d91e63`, 共改 21,344 B) |
| `releases/v1.8.2/iT32_V1.18.bin` | v1.8 全功能 + TX 切屏 UI 错位崩坏修复 + P0-1 底层资源腾挪（`76 B` 静态 SRAM 腾挪 + `111-bit` 原生 EEPROM 扩展池，X5 底座 0 改动） | **已归档稳定基线；4 大验证套件全过（只读）** (Body MD5: `84e11959a67dd89102bc5de089573a3e`, Full MD5: `dc075d436201ad35a551cd7a86522fce`, 共改 21,761 B) |
| `releases/v1.9/iT32_V1.18.bin` | v1.8.2 全功能 + **6 组全参数预设管理器**（`预设1..6` + 全圆角语义胶囊 `存入/清除/应用` + `110×34` 放大返回键，全 8 项参数掉电存于 Sector 2 `0x0800BF30`）+ **TX 造型灯亮灭与亮度掉电记忆** + **屏幕下边缘吞触控彻底修复**（全品牌通用、X5 底座 0 改动） | **已实机验收完全通过；5 大验证套件全过（只读）** (Body MD5: `1847cb227d2bf5bce36724b13a9dc4c7`, Full MD5: `e44c8ab0538dd6319f7bc5b49d472e42`, 共改 26,174 B) |
| **`releases/v1.9.1/iT32_V1.18.bin`** | **【保底稳定版】** v1.9 全功能 + TX 造型灯与最低功率弹窗标题去字母（`造型灯` / `Model` / `最低功率`）+ `预` 字对齐原厂 `设` 字（`21×20`, `ofs=(0,-2)`, `adv=22`；0 B 代码/SRAM/X5 改动） | **【保底稳定版】已实机验收通过（只读）** (Body MD5: `c6ad5a755e36feaaecb765eae7bdf7d9`, Full MD5: `076769063d206d59a263041069512349`, 共改 26,337 B) |
| **`releases/v2.X/iT32_V1.18.bin`** | **【最新全功能正式版 · 佳能强烈推荐】** v1.9.1 全功能 + `Solo/HOLD` + 三击 `LOCK` + 抽屉 `Undo/Redo` + `Beep` + 长按 `Roll Call` + `默认拍/单拍/群拍` + **佳能分体 TTL 亮度暴增修复** + 空间优化 + **UI 精修**（`all_bar 166×54`、`光比锁@(184,27)`/`lock_sw@(258,27)`、激活 `Solo` 白字、5 处返回键加框、4 行重排去灰框、统一 `23px/lh=28` 字号、`单拍`/`群拍` 统一绿框、开机锁屏 3 行署名小字 `15px`） | **【最新正式版 · 佳能实机验收通过】佳能用户强烈建议更新；其他品牌也可用（可能存在未验证但影响很小的 Bug，介意可选 `v1.9.1`，欢迎反馈）；6/6 仿真全过（只读）** (Body MD5: `03b4ff7cb676dc97ef3adbe8fa318244`, Full MD5: `0aeb61f7e8401d22a9283ce6561a7e71`, 共改 44,723 B) |

### 1.1 历史 Beta 中间版（`beta/`，`v2.X` 已正式转正至 `releases/v2.X/`）

| 文件路径 | 说明 | 状态 / 校验 |
| :--- | :--- | :--- |
| `beta/v1.9.2_x5c_ttl_fix/iT32_V1.18.bin` | **Stage 1 Beta**（基于 `v1.9.1`）：佳能分体 TTL FEC 数值同步（`0xBB`）+ A 组 `OFF` 闪退/回弹修复 + 差分残余 FEC 实验补丁 | **Beta · 部分通过 / 亮度暴增未解决** (Body MD5: `554181ec613341bde5c292760f62d6a8`, Full MD5: `b858a83ea13ddaec92ce253fee4eba28`, 较原版 26,644 B) |
| `beta/v2.0_solo_hold/iT32_V1.18.bin` | **Stage 2 Beta**（基于 Stage 1）：滚动三行全局控制台 + 无损 `Solo / HOLD`（佳能 `A..E` / 非佳能 `M,A..D`）+ 零图层无卡顿变灰 + 滑块修复 + **Pogo `0xB0` 半按快门防覆写守卫** | **Beta · 4/4 仿真通过，待实机复测半按快门修复** (Body MD5: `a244faa3f6bb0bba74dc144c56df5a49`, Full MD5: `da13780aabb1aa0875870c1c73baa54d`, 较原版 31,786 B) |
| `beta/v2.0_solo_lock/iT32_V1.18.bin` | **Stage 3 Beta**（基于 Stage 2）：三击 BAR 单组 `LOCK` + 零 SRAM `"LOCK"` 角标 + EEPROM bits `25..29` 持久化 + 强制解锁（含 Pogo `0xB0` 保护） | **Beta · 3/3 仿真通过，待实机复测半按快门修复** (Body MD5: `b6ea1d46ace014708033ccc044a7774b`, Full MD5: `3302497ba6bc8f88460f2178358a1107`, 较原版 32,610 B) |
| `beta/v2.0_full/iT32_V1.18.bin` | **Stage 4 Beta**（基于 Stage 3）：抽屉第 3 行右下角 `Undo/Redo` 全 6 参数快门快照（`0x080230F8`/`0x08030C38`/`0x08030CBC`）+ 继承 Stage 1~3 全部改动 | **Beta · 3/3 仿真通过，待实机复测半按快门修复（含 Stage 1 未解 TTL 亮度问题）** (Body MD5: `f38f108fde782b861802b1e3e9d6cd75`, Full MD5: `f218dc2f87fe41f381d30385dbd3483e`, 较原版 34,905 B) |
| `beta/v2.0_beep/iT32_V1.18.bin` | **Stage 5 Beta**（基于 Stage 4）：双击弹窗第 3 行新增引闪组 `Beep` 蜂鸣器开关（灰底白字开 / 灰底灰字关，无线 `0xD4` + 非佳能本机 `0x2000153C`）+ EEPROM bits `32..36` + 预设 `b2` bit 7 + Undo/Redo byte 15 | **Beta · 5/5 仿真通过，待实机验收（含 Stage 1 未解 TTL 亮度问题）** (Body MD5: `fed80416ebb857c2e88f430708bd85a9`, Full MD5: `3012d3aadab4680cdc3a3055ccb644bc`, 较原版 35,641 B) |
| `beta/v2.0_rollcall/iT32_V1.18.bin` | **Stage 6 Beta**（基于 Stage 5）：上滑抽屉底部 `Roll Call` 长按逐组点名（佳能 `A..E` / 非佳能 `M,A..D`，`0.5 s` 发光、`OFF` 组保留显示不发光、跟随组蜂鸣器设置、点击立即打断） | **Beta · 已实机验收通过（4/4 仿真全过）** (Body MD5: `8bd88524cb0a35849b17132c0d87ebab`, Full MD5: `efd3e651cbeb5c005d0dec645b216a6a`, 较原版 36,696 B) |
| `beta/v2.0_shoot/iT32_V1.18.bin` | **Stage 7 Beta**（基于 Stage 6）：抽屉第 4 行右侧 `默认 / 单拍 / 群拍` 切换（5 字常规字库 + EEPROM bits `37..38` 掉电记忆；已修复重开抽屉显示回退 Bug；仅合体 TX 生效，X5 底座 0 B 改动） | **Beta · 已实机验收通过**（作为 `v2.X` 构建基线保留） (Body MD5: `a1f8c27732a056f29910880ef84254ec`, Full MD5: `d9a89c0ff1ba27b0956d4ed4f4905f92`, 较原版 38,477 B) |
| `tools/patch_v192_x5c_ttl_fix.py` / `verify_v192_x5c_ttl_fix.py` | Beta Stage 1 构建与验证脚本（4/4 PASS） | 已同步 |
| `tools/patch_v20_solo_hold.py` / `verify_v20_solo_hold.py` | Beta Stage 2 构建与验证脚本（4/4 PASS，含 Pogo `0xB0` 循环仿真） | 已同步 |
| `tools/patch_v20_solo_lock.py` / `verify_v20_solo_lock.py` | Beta Stage 3 构建与验证脚本（3/3 PASS，含 LOCK 组 Pogo `0xB0` 保护仿真） | 已同步 |
| `tools/patch_v20_full.py` / `verify_v20_full.py` | Beta Stage 4 构建与验证脚本（3/3 PASS，含字库与 Undo/Redo 仿真） | 已同步 |
| `tools/patch_v20_beep.py` / `verify_v20_beep.py` | Beta Stage 5 构建与验证脚本（5/5 PASS，含弹窗/EEPROM/预设/16B Undo 仿真） | 已同步 |
| `tools/patch_v20_rollcall.py` / `verify_v20_rollcall.py` | Beta Stage 6 构建与验证脚本（4/4 PASS，含抽屉构建/双品牌点名/打断仿真） | 已同步 |
| `tools/patch_v20_shoot.py` / `verify_v20_shoot.py` | Beta Stage 7 构建与验证脚本（4/4 PASS，含字库/EEPROM/三模式 RF 矩阵仿真） | 已同步 |
| `tools/patch_v2x_ttl_fix.py` / `verify_v2x_ttl_fix.py` | `v2.X` TTL 修复 + 空间优化构建与验证脚本（4/4 PASS） | 已同步 |
| `tools/patch_v2x_ui_polish.py` / `verify_v2x_ui_polish.py` | `v2.X` UI 精修与锁屏署名构建与验证脚本（6/6 PASS） | 已同步 |
| `tools/patch_v191_modlamp_title.py` | v1.9.1 造型灯与最低功率弹窗标题去字母一键构建脚本 | 已通过 |
| `tools/patch_v19_preset.py` | v1.9 6 组预设管理器 + 造型灯掉电记忆 + 下边缘触控修复一键构建脚本 | 已通过 |
| `tools/verify_v19_preset.py` | v1.9 5 大机器码与真机 64 KB CCM LVGL 验证套件 | 全通过 |
| `tools/patch_v18_global_drawer.py` | v1.8 全局控制台 + 每组最低功率 + 掉电记忆一键构建脚本 | 已通过 |
| `tools/verify_v18_global_drawer.py` | v1.8 6 大机器码与真机 64 KB CCM TLSF 验证套件 | 全通过 |
| `beta/` | **新功能开发与测试版专用目录**（含 `beta/README.md`） | 所有未验收的测试版固件均输出于此，验收后再转正至 `releases/v1.x/` |
| `tools/patch_v16_zoom_tcm.py` | v1.6 远程变焦 + TX 全局 TCM 一键构建脚本 | 已通过 |
| `tools/verify_v16_zoom_tcm.py` | v1.6 5 大机器码验证套件（含真实 64 KB CCM TLSF 全流程压测） | 全通过 |
| `tools/patch_512_5grp_step01_rear_modlamp_v3.py` | v1.5 造型灯一键构建脚本（3 行 UI + 官方返回图标 + 亮度滑块 + Capstone 全断言） | 已通过 |
| `tools/verify_512_5grp_step01_rear_modlamp_v3.py` | v1.5 3 大机器码验证套件 | 全通过 |
| `tools/patch_512_5grp_step01_rear.py` | v1.4 TX 后帘同步一键构建脚本 | 已通过 |
| `tools/verify_512_5grp_step01_rear.py` | v1.4 5 大机器码验证套件 | 全通过 |
| `tools/patch_512_5grp_step01.py` | v1.3 0.1 步长一键构建脚本 | 已通过 |
| `tools/verify_512_5grp_step01.py` | v1.3 5 大机器码验证套件 | 全通过 |
| `README.md` | 完整逆向知识库、内存/LUT 地图、协议真相与修改日志 (Changelog) | 已同步至最新 |
| `固件升级指南.md` / `固件升级指南.txt` | 面向普通用户的版本二选一（`v2.X` / `v1.9.1`）、用法、风险警告与强刷救砖说明（Markdown + 纯文本双版） | 已同步至最新 |
| `核心功能总结.txt` | 截至 `v2.X` 的核心新增功能总结（不含 Bug 修复与底层优化） | 已同步至最新 |

---

## 2. 已确认的关键底层资源与安全边界（新功能开发直接复用）

1. **可用空闲空间（截至 `Beta v2.X` 空间优化后实测）**：
   - **空闲 Flash（合计约 `23.83 KB` = `24,403 B`）**：
     - 尾部连续：`0x080AB36C .. 0x080ABFFF`（**`3,220 B`**，`VA_HELPER_GET_SCROLL_CHILD` 占用 `0x080AB340..0x080AB36B` `44 B`）。
     - 前置隐藏连续区：`0x0809C274 .. 0x0809CFFF`（**`3,468 B`**，未动过的原厂 `0xFF`）。
     - 内部 `>=32 B` 空洞：`112` 处共 **`17,715 B`**（最大：`0x080A874E..0x080A8FFF` `2,226 B`；`v2.X` 擦除 `v1.8` 死代码后合并出的 **`0x080A2AF4..0x080A309F` `1,452 B`**；`0x0809D664..0x0809DBCF` `1,388 B`）。
   - **X5C / X5C2 底座尾部空闲 Flash**：`X5C` `STUB_TTL_FEC_GUARD` 占用 `0x0800ABF0..0x0800AC07`（`24 B`），余 `0x0800AC08..0x0800AFFF`（`1,016 B`）；`X5C2` MCU1 `STUB_TTL_FEC_GUARD` 占用 `0x0800B0E0..0x0800B0F7`（`24 B`），余 `0x0800B0F8..0x0800B7FF`（`1,800 B`）。
   - **空闲静态 SRAM（开机清零红线维持 `0x0809D11C == 0x2001FF78` 不变）**：
     - `v2.X` 将 `SOLO_BTN`/`UNDO_BTN` 改为 `lv_obj_get_child(SRAM_DRAWER_SCROLL, 5/6)` 查询，**回收 `8 B` 连续 4 字节对齐静态 SRAM（`0x2001FF00..0x2001FF07` = `64` 个标志位）**。
     - 既有分配：`0x2001FC30`（16 B `SRAM_UNDO_SLOT0`）、`0x2001FE7C`（4 B `SRAM_SYS_FLAGS`，余 bits `30..31`）、`0x2001FE82`（1 B `SRAM_RX_CAM_FEC`）、`0x2001FEEC`（16 B `SRAM_UNDO_SLOT1`）、`0x2001FEFC`（4 B `SRAM_DRAWER_SCROLL`）、`0x2001FF0A`（2 B `SRAM_ROLL_TICK16`）。
     - 互斥浮层按钮数组 `SRAM_SHARED_OPT_BTNS` (`0x2001FF24..0x2001FF53`, `48 B`) 可继续复用。**严禁覆盖 `0x2001FFF0..0x2001FFFF`（Bootloader 软复位 magic）**。
   - **原生 80 B EEPROM 扩展池（`v1.8.2` `111-bit` 通用池）**：`v1.9` TX 造型灯占用 bits `0..24`（25b），Beta Stage 3 `grp_lock_mask` 占用 bits `25..29`（5b），Beta Stage 5 `beep_off_mask` 占用 bits `32..36`（5b），Beta Stage 7 `shoot_mode` 占用 bits `37..38`（2b，byte `+4` bits `5..6`），共占 `37 bits`，仍余 **`74 bits`** 可直接用于后续掉电开关。
   - **Sector 2 专属预设 Flash 区（`0x0800BF30..0x0800BFFF`, `208 B`）**：6 组预设占 `128 B`（`0x0800BF30..0x0800BFAF`），尾部仍余 **`80 B`**（`0x0800BFB0..0x0800BFFF`）。
   - **LVGL 64 KB CCM RAM (`0x10000000..0x1000FFFF`)**：`Single -> TX` 双屏并发高水位稳定在 `0x1000E8D0`（仍余 **`5,936 B`**，0 增长、0 泄漏）；TX 常态约余 `~24 KB` 供懒加载浮层使用。
2. **严禁触碰区域**：
   - 向量表 (`0x000000..0x00027F`)、全部 23 处 IGBT 硬件 LUT (`0x080628C0..0x08062DA5`)、`X5S/X5F/X5O/X5L` 与 `X5C2` 后 18 KB MCU2 镜像、尾部文件名与 Magic (`0x0E1010..0x0E1027`)。
   - 每次修改 `.bin` 必须重算 `0x0E1000..0x0E100F` 的 16 字节 Body MD5（覆盖 `0x000000..0x0E0FFF`）。
3. **佳能 TX 后帘同步实测进展（Phase 1 → V2 → V3 已验收）**：
   - V3 补齐 `X5C 0x08007C8E -> 0x0800AB8C` / `X5C2 0x08007D8A -> 0x0800B07C` 多字节 SPI 伪装（`0x5C/0x5D` 握手），**已在佳能 EOS R6 Mark III + X5C 上 100% 实机验证通过**（拔下的 iT32 本体与被引闪副灯均实现后帘同步）。已知操作特性：须先在合体状态下切到后帘同步再拔下，拔下后 iT32 按钮不改变 X5C 后帘状态（已写入说明文档）。
3. **无损救砖机制（已实机验证有效）**：
   - App 区 `.bin` 刷写不会破坏 `0x08000000..0x0800BFFF` 出厂 Bootloader；若测试版发生 HardFault 黑屏，拔线取下 X5 底座、按住机身 `SET` 键直连电脑主板 USB 口，用管理员权限的 Godox G3 刷入根目录官方原版 `iT32_V1.18.bin` 并装一次 X5 底座即可完全复原。

---

## 3. 已知待观察现象与新对话开发纪律

### 3.1 当前已知待解 Bug 与待复测项
- **【已佳能实机验收并转正至 `releases/v2.X/`】佳能分体模式 TTL 亮度暴增 / 档位缩放异常**：
  - **两处根因均已定位并修复**（`releases/v2.X/iT32_V1.18.bin`，Body MD5 `03b4ff7cb676dc97ef3adbe8fa318244`）：
    1. **Bug #1（原厂 `X5C`/`X5C2` 导致所有副灯 incl. `V480` 2× FEC）**：分体 `0xB9` 发包函数（`X5C 0x08006EE4` / `X5C2 0x08007008`）未检查 `[0x20000110]`（现代佳能 Gr 机身已将分组 FEC 计入测光值 `0x20000188+g`），导致无条件再减一次 `[0x2000017C+g]`。已在 `X5C 0x08006F24`（`STUB_TTL_FEC_GUARD @ 0x0800ABF0`）与 `X5C2 0x08007048`（`STUB_TTL_FEC_GUARD @ 0x0800B0E0`）补齐与合体 `iT32 TX (0x08029BEC)` 一致的守卫逻辑（老机身 `[0x20000110] == 0` 仍保留扣减）。
    2. **Bug #2（`beta/v1.9.2` 导致离机 `iT32 RX` 3× FEC）**：`STUB_RX_CMD_BB`（`0x080A6B00`）原先在收到任何 `cmd == 0xB1` 时都清零 `SRAM_RX_CAM_FEC (0x2001FE82)`，而分体 `X5C` 预闪/触发前会发送 `0xB1(0)`，导致 `STUB_RX_FEC_FIX` 又扣减了第 3 次。已在 `0x080A6B00` 原地加入 `cmp r2, #0; beq ret_orig`，仅在切离 TTL（`val != 0`）时清零。
  - **空间优化、UI 精修与锁屏署名**：`releases/v2.X/iT32_V1.18.bin` 同步回收 `1,248 B` 死 Flash 与 `8 B` 连续静态 SRAM，完成全套 UI 精修与开机锁屏 3 行署名小字（`15px`），通过 **6/6** 自动化验证。
- **【跨品牌兼容说明】`releases/v2.X` 非佳能品牌提醒**：索尼/尼康/富士/OM/徕卡底座均为 `0 B` 改动且主控按跨品牌逻辑编写，**其他品牌用户也可以更新 `v2.X`**，但可能存在**未验证但影响很小的 Bug**（如非佳能半按快门 Pogo `0xB0` 与 `Solo/HOLD/LOCK` 交互、`单拍/群拍` 时序）。若介意可以选择 `releases/v1.9.1`，同时欢迎反馈遇到的问题以便修复。
- **【待实机复测 · Beta Stage 2–4】Pogo `0xB0` 半按快门防覆写守卫（`2026-12-24`）**：已修复 `Solo B` / `HOLD` / `LOCK` 半按快门被 `X5C` 回传 `0xB0` 覆写为 `OFF` 的问题（`0x080A72C4`/`0x080A72E0`/`0x080A7D14`），全套机器码仿真已通过，待实机复测验收。
- **已知轻微现象（可选后续排查）**：`v1.2`（原 `patched_512_5grp`）实机运行中观察到 **E 组的长按 UI 反馈与其他组存在略微不同**（暂不影响基本使用，后续如需精修可重点排查长按回调 `0x0802C57A` / `0x08025CFE` 及高亮刷新 `0x08055130` / `0x080552A8`）。

### 3.2 新对话开发硬性纪律
1. **独立目录隔离**：所有新功能/新实验必须在根目录 **`beta/`** 下新建独立子目录输出（如 `beta/v2.0_xxx/`），**严禁覆盖** `iT32_V1.18.bin` 及 `releases/` 下任何已验证稳定版（`v1.0` ~ `v1.9.1`）。验收通过后再转正归档至 `releases/v1.x/`。
2. **严禁修改 Roadmap 文档**：**限制 Agent 与开发者禁止修改任何 Roadmap 文件（`iT32-roadmap-*.md`）**，Roadmap 仅作只读规划参考。
3. **每次改代码必须同步写日志**：每一次代码或补丁修改，都必须在 `README.md` 的 **`## 7. 修改日志 (Changelog)`** 中同步追加记录（改动原因、精确地址/字节、验证结果、MD5）。
4. **端到端机器码仿真防呆**：涉及结构体搬迁或指针偏移改动时，必须同时检查 `ldr/str` 与 `add/addw` 取地址传参指令，并在验证脚本中真实执行“写端 → 读端”联合仿真（吸取 `2026-12-04` 漏改 `0x08025234/0x08025238` 导致 `NULL` 解引用 HardFault 的教训）。
