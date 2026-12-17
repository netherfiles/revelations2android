# assets/ (local only)

Put your own `default.xex` here for the local codegen step:

```
assets/default.xex   <- from your own copy of Revelations 2 Episode 1
                        (28,364,800 bytes, v0.0.0.3, Title ID 5841144C)
```

Everything in this folder except this README is gitignored. Game files
are never committed or uploaded; see the top-level README. No
placeholder is needed here for the skeleton: without `default.xex`
the codegen step simply cannot run, and the Android build without
`generated/default/` produces only a cleared swapchain (CMake warns).
The APK itself never bundles the XEX — on the phone the game files
live in `/sdcard/Revelations2/`.
