# Revelations2Arm64

**Resident Evil Revelations 2 (Xbox 360) statically recompiled for
Android arm64** — no emulator. The game's PowerPC code is translated
ahead of time into native arm64 code with
[ReXGlue](https://github.com/rexglue/rexglue-sdk) and runs directly on the
device, with a compatibility layer (kernel/XAM, Xenos → Vulkan, audio,
input) written for this port.

> 🇧🇷 Versão em português: [README.md](README.md)

## Creator and credits

**Creator of this project: 73suave ([@netherfiles](https://github.com/netherfiles)).**

Any work built on top of this project — fork, port, modification,
redistribution or derivative work — **must give credit to the creator**,
keeping this notice and the [CREDITS.md](CREDITS.md) file. See also
[NOTICE.md](NOTICE.md) and the license in [LICENSE](LICENSE) (GPL-3.0).

## How the port was made

- **Static recompilation, not emulation.** The Episode 1 executable
  (`default.xex`, Title ID `5841144C`) goes through the ReXGlue SDK codegen
  (XenonRecomp family): a full sweep of the XEX registered every function
  called through pointers, and the final manifest
  (`rev2_manifest_android.toml`) produced **152,145 recompiled functions**
  with zero unresolved jump targets. The generated C++ is compiled as native
  arm64 (`-O3`, NEON/dotprod/fp16) and linked into the app.
- **Compatibility layer.** Around the recompiled code sits a runtime that
  implements what the game expects from the Xbox 360: kernel/XAM services
  (threads, timers, synchronization, licensing — the game checks
  `license_mask == 1` exactly), filesystem over the extracted game folder,
  XMA audio, XInput, and the Xenos GPU translated to **Vulkan**.
- **GPU path.** Render targets live in host Vulkan images; EDRAM resolves
  that used to round-trip through shared memory and re-upload as textures
  are now **direct resolves** (copy/compute straight from render target to
  texture, including channel swap and format conversion), which killed the
  main source of hitches. Shader/pipeline cache persists between sessions,
  with async compilation and precompilation.
- **Embedded Vulkan drivers.** The APK bundles
  [RADV Xclipse by JimVulkan](https://github.com/JimVulkan/radv-xclipse)
  (for Xclipse GPUs) and MaliSX2 (for Mali GPUs) next to the system driver
  option, entering through the proper Android loader route, with clean
  fallback and logging of which driver actually ran. The launcher detects
  your device (weak / mid-range / strong) and points to the right driver
  and settings for your GPU — Xclipse, Mali/MediaTek, Adreno/Snapdragon
  or PowerVR.
- **Touch HUD.** Every action has its own 3D icon (aim, shoot, run, dodge,
  virtual stick, switch character, etc.) — no Xbox button labels — with
  fully customizable, saved layout and real multitouch. Physical controllers
  work too.
- **Bring your own game.** Neither this repository nor the APK contains any
  game files: no package, no executable, no assets, no generated code. The
  app extracts **your** packages on the phone.

More detail: [docs/OTIMIZACOES.md](docs/OTIMIZACOES.md) (PT) and
[docs/BUILD.md](docs/BUILD.md).

## Current status: 1.0

- **1.0** (`versionName 1.0`, versionCode 36); APK on the
  [Releases](../../releases) page. One APK mounts Episodes 1–4, the extra
  episodes (The Struggle, Little Miss) and the Compatibility Pack / Raid
  Mode from your own packages placed loose in the game folder.
- Original Xbox 360 target: **30 fps**. Measured log averages on the
  Galaxy S24 FE (Exynos 2400e / Xclipse 940, 30 fps cap, eco off, Raid
  leve + 540p internal): light areas **30.4 fps**, heavy stable areas
  (dense Raid/combat, already loaded) **30.5 fps**; area transitions/
  loading **26.7 fps** in windows with a hitch (dips to 20.1–29.5 fps).
  **Performance may vary from device to device.**
- Custom launcher with **Game / Image / Performance / System / GPU Driver /
  Folder / Achievements / Logs / Credits** tabs, automatic language
  (Portuguese, English, Spanish), a recommended preset, and only options
  the runtime actually honors — no fake buttons.
- **Local Xbox 360-style achievements**: the pop-up on screen when you
  unlock one while playing, plus an Achievements tab with the game's own
  icons. No Xbox Live involved.
- Save management in the app: import, export, backup and restore.

## Install and play

1. Download the APK from the [Release](../../releases) and install it
   (Android arm64, Android 10 / API 29+).
2. Open the app and grant file access. It creates `/sdcard/Revelations2/`
   by itself (with `driver/`, `rev2-data/` and a `LEIA-ME.txt`).
3. Drop **your** Xbox 360 packages (Title ID `5841144C`; Episode 1 is the
   single ~1.67 GB file) loose directly inside `/sdcard/Revelations2/` —
   no subfolder, not zipped — and reopen the app. It mounts everything by
   itself; wait for it to finish before playing. Once installed, you may
   delete the loose package to free space.
4. Tap **Play**. Episodes and extras unlock with campaign progress, as in
   the original; Raid Mode needs the Compatibility Pack and a finished
   campaign episode.

**Bring your own game:** this repository and the APK **contain no game
files at all** — no package, no executable, no assets, no generated code.
You need your own copy. Episodes 2–4, the extras and the Compatibility
Pack are separate packages: drop each one loose in the same folder and
reopen the app.

## Repository layout

```
Revelations2Arm64/
├── README.md / README.en.md   this file (PT / EN)
├── CREDITS.md / NOTICE.md     creator and mandatory credits (PT / EN)
├── CHANGELOG.md               version history
├── LICENSE                    GPL-3.0
├── rev2_manifest_android.toml codegen manifest (XEX functions)
├── tools/
│   └── patch_rexglue.py       runtime/SDK and generated-code patches
├── android/                   Android app (launcher, HUD, STFS extractor)
│   ├── app/src/main/java/     launcher, touch HUD, package extraction
│   ├── app/src/main/cpp/      native bridge (main.cpp, CMake)
│   └── patches/               origin of the SDK Android patch
├── assets/                    README only — local default.xex never uploads
├── generated/                 README only — generated code never uploads
└── docs/                      install, build, optimizations and CI
```

Binaries (icon, launcher art, driver `.so` files) ship inside the Release
APK; this repository holds the text sources. The ReXGlue SDK is not
committed either — it is fetched at the pinned version and patched by
`tools/patch_rexglue.py` (see [docs/BUILD.md](docs/BUILD.md)).

## Build

Local build, with your own copy of the game. Summary in
[docs/BUILD.md](docs/BUILD.md): codegen with the manifest, SDK 0.10.0 +
Android patch, `assembleRelease` (NDK 27.3.13750724, Gradle 8.10.2,
CMake 3.30.5). Since the generated code derives from the game executable,
it is never committed — so CI alone cannot produce the APK.

## Documentation

- [docs/INSTALACAO.md](docs/INSTALACAO.md) — install, game folder, drivers, HUD (PT)
- [docs/BUILD.md](docs/BUILD.md) — build locally
- [docs/OTIMIZACOES.md](docs/OTIMIZACOES.md) — what was optimized and what is left (PT)
- [CHANGELOG.md](CHANGELOG.md) — from alpha1 to 1.0

## Legal notice

Fan-made preservation project, not affiliated with Capcom or Microsoft.
Resident Evil / Biohazard is a Capcom trademark; Xbox is a Microsoft
trademark. No game files are distributed here. Use only your purchased copy.

## Third-party credits

- [ReXGlue SDK](https://github.com/rexglue/rexglue-sdk) — recompiler and runtime
- SDK Android patch: EvilNathan/cod3-android (BSD-3-Clause)
- [RADV Xclipse by JimVulkan](https://github.com/JimVulkan/radv-xclipse) —
  embedded Vulkan driver for Xclipse GPUs. Thank you!
- MaliSX2 — embedded Vulkan driver for Mali GPUs

And again: **creator of this port — 73suave / @netherfiles.** Derivative
work must give credit.
