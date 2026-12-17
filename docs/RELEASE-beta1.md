# Revelations 2 Beta 1 — Android arm64

**Criador: rcm_70mill / @netherfiles.** Qualquer obra feita em cima tem que
dar os créditos. / **Creator: rcm_70mill / @netherfiles.** Derivative work
must give credit. (Veja [../CREDITS.md](../CREDITS.md).)

Primeira versão **Beta** do Revelations2Arm64: Resident Evil Revelations 2
(Xbox 360, Episódio 1) recompilado estaticamente para Android arm64 com o
ReXGlue SDK (família XenonRecomp) — 152.145 funções recompiladas, camada de
compatibilidade kernel/XAM + Xenos → Vulkan, direct resolve, drivers
embutidos e HUD touch personalizável. Sem emulador e **sem nenhum arquivo
do jogo**: traga a sua cópia do Episódio 1.

## Baixar e instalar

- Arquivo: `revelations2-beta1.apk` (59.268.381 bytes)
- SHA-256: `97343fef16a9e1c818d523a335e25882c4f6a0b888f090077a6d8948c0b35894`
- Android arm64, Android 10 (API 29) ou mais novo. Instala por cima da alfa13.

1. Instale o APK e abra o app; conceda acesso aos arquivos (a pasta
   `/sdcard/Revelations2/` é criada sozinha).
2. Coloque o seu pacote do Episódio 1 (Title ID `5841144C`, ~1,67 GB) solto
   direto nessa pasta, sem subpasta e sem zip, e reabra o app para extrair.
3. Em Ajustes → Driver GPU escolha RADV Xclipse, MaliSX2 ou Sistema
   (embutidos no APK) e toque em Jogar.

Estado: 30 fps cravado em área leve no Galaxy S24 FE (alvo original do
Xbox 360); cutscene pesada em tempo real ainda em otimização. Detalhes em
[INSTALACAO.md](INSTALACAO.md) e [OTIMIZACOES.md](OTIMIZACOES.md).

## English

First **Beta** release of Revelations2Arm64: Resident Evil Revelations 2
(Xbox 360, Episode 1) statically recompiled for Android arm64 with the
ReXGlue SDK (XenonRecomp family) — 152,145 recompiled functions, kernel/XAM
+ Xenos → Vulkan compatibility layer, direct resolves, embedded
RADV/MaliSX2 drivers and a customizable touch HUD. No emulator and **no game
files included**: bring your own Episode 1 copy, drop the package loose into
`/sdcard/Revelations2/`, reopen the app, pick your GPU driver and play.
Locked 30 fps in light areas on the Galaxy S24 FE; heavy real-time
cutscenes still being optimized.
