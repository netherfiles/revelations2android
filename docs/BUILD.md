# Build local — Revelations2Arm64

Criador: **rcm_70mill / @netherfiles** (créditos obrigatórios em obra
derivada — [../CREDITS.md](../CREDITS.md)).

Este repositório é só-fonte: **nenhum arquivo do jogo e nenhum código gerado**
são commitados, porque o código gerado deriva do executável do jogo. Por
isso o build é local, com a sua cópia, e o CI sozinho não gera o APK
(o workflow de exemplo em [ci/android.yml](ci/android.yml) valida o patch e
o manifesto e documenta o pipeline completo).

## Como o porte é montado

1. **Codegen (recompilação estática).** O `default.xex` do Episódio 1 passa
   pelo ReXGlue SDK 0.10.0 (família XenonRecomp) com
   `rev2_manifest_android.toml`. A varredura completa do XEX registrou todas
   as funções chamadas por ponteiro; o manifesto final tem 3.578 entradas e
   o codegen gera **152.145 funções** (~13,5 milhões de linhas de C++), com
   zero jump targets não resolvidos.
2. **Runtime / camada de compatibilidade.** O ReXGlue SDK fixado
   (commit `0c7b01a0ac0479801757507d80533f662fa0815d`) recebe o patch
   Android do EvilNathan/cod3-android e depois os patches deste projeto em
   `tools/patch_rexglue.py` (kernel/XAM, Xenos → Vulkan, direct resolve,
   pacing, áudio, HUD, drivers embutidos etc.). O patch é idempotente —
   rode duas vezes para provar antes de um build longo.
3. **App Android.** `android/` traz launcher, HUD touch, extrator STFS do
   pacote e a ponte nativa (`android/app/src/main/cpp/main.cpp`). Os
   drivers Vulkan (RADV/MaliSX2), o ícone e a arte do launcher são binários
   que vão no APK da Release, não neste repositório de fontes em texto.

## Passo a passo

Pré-requisitos: JDK 17, Android SDK, NDK `27.3.13750724`, Gradle `8.10.2`,
CMake `3.30.5`, Python 3.

1. Coloque o seu `default.xex` (28.364.800 bytes, Title ID `5841144C`) em
   `assets/` (gitignored — nunca sobe).
2. Baixe o ReXGlue SDK 0.10.0 no commit fixado para `rexglue-sdk/`, aplique
   o patch Android (origem em `android/patches/README.md`) e rode
   `python3 tools/patch_rexglue.py` a partir da raiz.
3. Gere o código: `rexglue codegen rev2_manifest_android.toml`
   (lê `assets/default.xex`, escreve `generated/default/`, gitignored).
4. Coloque os binários locais nos lugares esperados pelo Gradle/CMake
   (drivers em `android/app/src/main/jniLibs/arm64-v8a/`, ícone e arte do
   launcher nos `res/`/`assets/` do app) — eles vêm no APK da Release.
5. `cd android && gradle assembleRelease` — APK arm64, `debuggable=false`.
   Para depurar: `assembleDebug` (não distribua esse APK).

## Regras da casa

- Nunca commite arquivo do jogo, código gerado, SDK ou binário de driver.
  O `.gitignore` já barra; o workflow de exemplo tem uma guarda para isso.
- Meça antes de otimizar: a linha `perf` do log traz frame time, draws,
  resolves, direct resolve, barriers, CPU e temperatura. Ganho sem contador
  provando adoção não é ganho.
- Alvo de frame rate é 30 fps, o original do Xbox 360.

## English summary

Source-only repository: no game files and no generated code are committed,
so builds are local with your own copy. Static recompilation via ReXGlue
SDK 0.10.0 (XenonRecomp family) + Android patch + `tools/patch_rexglue.py`;
codegen from `rev2_manifest_android.toml` produces 152,145 functions; the
Android app in `android/` provides launcher, touch HUD, STFS extraction and
the Vulkan runtime glue. Creator: **rcm_70mill / @netherfiles** — derivative
work must give credit.
