# Revelations2Arm64

**Resident Evil Revelations 2 (Xbox 360, Episode 1) statically recompiled
for Android arm64** — no emulator. The game's PowerPC code is translated
ahead of time into native arm64 code with
[ReXGlue](https://github.com/rexglue/rexglue-sdk) and runs directly on the
device, with a compatibility layer (kernel/XAM, Xenos → Vulkan, audio,
input) written for this port.

> 🇧🇷 Versão em português: [README.md](README.md)

## Creator and credits

**Creator of this project: rcm_70mill ([@netherfiles](https://github.com/netherfiles)).**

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
- **Embedded Vulkan drivers.** The APK bundles RADV (for Xclipse GPUs) and
  MaliSX2 (for Mali GPUs) next to the system driver option, with clean
  fallback and logging of which driver actually ran.
- **Touch HUD.** Every action has its own icon (aim, shoot, run, dodge,
  virtual stick, switch character, etc.) — no Xbox button labels — with
  fully customizable, saved layout and real multitouch. Physical controllers
  work too.
- **Bring your own game.** Neither this repository nor the APK contains any
  game files: no package, no executable, no assets, no generated code. The
  app extracts **your** Episode 1 package on the phone.

More detail: [docs/OTIMIZACOES.md](docs/OTIMIZACOES.md) (PT) and
[docs/BUILD.md](docs/BUILD.md).

## Current status: Beta 1

- **Beta 1** (`versionName beta1`, versionCode 14); APK on the
  [Releases](../../releases) page.
- Original Xbox 360 target: **30 fps**. Light areas hold a locked 30 fps on
  the test device (Galaxy S24 FE, Exynos 2400e / Xclipse 940).
- Heavy real-time cutscenes are still being optimized — current focus.
- Custom launcher (PT-BR) with **Game / Settings** tabs, a recommended
  preset, and only options the runtime actually honors.

## Install and play

1. Download the APK from the [Release](../../releases) and install it
   (Android arm64, Android 10 / API 29+).
2. Open the app and grant file access. It creates `/sdcard/Revelations2/`
   by itself (with `driver/`, `rev2-data/` and a `LEIA-ME.txt`).
3. Drop **your** Xbox 360 Episode 1 package (Title ID `5841144C`, the single
   ~1.67 GB file, loose directly inside `/sdcard/Revelations2/`, no
   subfolder, not zipped) and reopen the app — it extracts automatically.
4. Under **Settings → GPU Driver**, pick your device's driver
   (RADV Xclipse, MaliSX2 or System) and tap **Play**.

Episodes 2–4 are separate DLC packages and are not mounted yet.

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
├── assets/                    README only — local default.xex never uploads
├── generated/                 README only — generated code never uploads
└── docs/                      install, build, optimizations and CI
```

Binaries (icon, launcher art, driver `.so` files) ship inside the Release
APK; this repository holds the text sources. The ReXGlue SDK is not
committed either — it is fetched at the pinned version and patched by
`tools/patch_rexglue.py` (see [docs/BUILD.md](docs/BUILD.md)).

## Legal notice

Fan-made preservation project, not affiliated with Capcom or Microsoft.
Resident Evil / Biohazard is a Capcom trademark; Xbox is a Microsoft
trademark. No game files are distributed here. Use only your purchased copy.

## Third-party credits

- [ReXGlue SDK](https://github.com/rexglue/rexglue-sdk) — recompiler and runtime
- SDK Android patch: EvilNathan/cod3-android (BSD-3-Clause)
- Embedded Vulkan drivers in the APK: RADV (Mesa) for Xclipse, MaliSX2 for Mali

And again: **creator of this port — rcm_70mill / @netherfiles.** Derivative
work must give credit.
