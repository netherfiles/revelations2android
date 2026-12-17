# generated/ (local only)

The final generated C++ tree lands here, produced by the ReXGlue
0.10.0 codegen from the repository root:

```
rexglue codegen rev2_manifest_android.toml
# reads assets/default.xex, writes generated/default/
```

Expected contents of `generated/default/` (project name `rev2`):

```
sources.cmake          list of generated sources (GENERATED_SOURCES)
rev2_init.h            PPCImageConfig, included by main.cpp
rev2_init.cpp
rev2_register.cpp
rev2_pch.h             precompiled header (patch script injects into it)
rev2_recomp.*.cpp      ~380 files, ~13.5M lines
rev2_funcs.*.h
codegen.partition.json function starts (patch fallthrough repair)
codegen*.stamp, codegen.d
```

How it is consumed:

- `android/app/src/main/cpp/CMakeLists.txt` includes
  `generated/default/sources.cmake` when present and builds it as the
  `rev2_default` OBJECT library (`-O3`, strict FP model, PCH from
  `rev2_pch.h` when present), linked into `libmain.so`. The generated
  dir is also on `main.cpp`'s include path for `rev2_init.h`. When
  `sources.cmake` is absent CMake only warns and the APK presents a
  cleared swapchain — that is the skeleton state, not a build error.
- `tools/patch_rexglue.py` runs at CMake configure time (working
  directory = repository root) and patches the generated tree in
  place: `fix_generated_gotos` rewrites `rev2_recomp.*.cpp`
  (musttail gotos, unresolved jump/call dispatch, switch-default
  traps dispatching `ctx.ctr.u32` — this manifest has no
  `ctr_as_local` — fallthrough repair, db16cyc yields) and injects
  `REX_TAIL_CALL_INDIRECT_FUNC` into `rev2_pch.h`. It is idempotent;
  run it twice to prove that before a long build.

Everything here except this README is gitignored: the generated code
is derived from the game executable and is never committed. Do not
copy another title's generated tree in here.
