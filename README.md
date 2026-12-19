# Revelations 2 Android 1.0

## ⭐ JOGO COMPLETO — todos os episódios e DLCs

**Não é só o Episódio 1.** Esta é a versão completa de Resident Evil
Revelations 2: **Episódio 1 + Episódio 2: Contemplation + Episódio 3:
Judgment + Episódio 4: Metamorphosis + episódios extras The Struggle
(Moira) e Little Miss (Natalia) + Compatibility Pack com Raid Mode** —
todos os episódios e todos os DLCs, num APK só, montados dos seus
próprios pacotes de Xbox 360 colocados na pasta do jogo.

**Resident Evil Revelations 2 (Xbox 360) recompilado estaticamente
para Android** — sem emulador. O código PowerPC do jogo é traduzido
antecipadamente para código nativo arm64 com o
[ReXGlue](https://github.com/rexglue/rexglue-sdk) e roda direto no aparelho,
com uma camada de compatibilidade (kernel/XAM, Xenos → Vulkan, áudio, input)
escrita para este porte.

> 🇬🇧 English version: [README.en.md](README.en.md)

## Criador e créditos

**Criador deste projeto: 73suave ([@netherfiles](https://github.com/netherfiles)).**

Qualquer obra feita em cima deste projeto — fork, porte, modificação,
redistribuição ou trabalho derivado — **tem que dar os créditos ao criador**,
mantendo este aviso e o arquivo [CREDITS.md](CREDITS.md). Veja também
[NOTICE.md](NOTICE.md) e a licença em [LICENSE](LICENSE) (GPL-3.0).

## Como o porte foi feito

- **Recompilação estática, não emulação.** O executável do Episódio 1
  (`default.xex`, Title ID `5841144C`) passa pelo codegen do ReXGlue SDK
  (família XenonRecomp): uma varredura completa do XEX registrou todas as
  funções chamadas por ponteiro e o manifesto final
  (`rev2_manifest_android.toml`) gerou **152.145 funções recompiladas**, com
  zero jump targets não resolvidos. O C++ gerado compila como arm64 nativo
  (`-O3`, NEON/dotprod/fp16) e entra linkado no app.
- **Camada de compatibilidade.** Em volta do código recompilado roda um
  runtime que implementa o que o jogo espera do Xbox 360: kernel/XAM
  (threads, timers, sincronização, licença — o jogo compara
  `license_mask == 1` exatamente), filesystem sobre a pasta do jogo
  extraída, áudio XMA, XInput e a GPU Xenos traduzida para **Vulkan**.
- **Caminho de GPU.** Os render targets vivem em imagens Vulkan do host; os
  resolves de EDRAM que antes faziam round-trip pela memória compartilhada e
  re-subiam como textura viraram **direct resolve** (cópia/compute direto do
  render target para a textura, com troca de canais e conversão de formato),
  matando a principal fonte de engasgos. Cache de shader/pipeline persiste
  entre sessões, com compilação assíncrona e pré-compilação.
- **Drivers Vulkan embutidos.** O APK traz o
  [RADV Xclipse do JimVulkan](https://github.com/JimVulkan/radv-xclipse)
  (GPU Xclipse) e o MaliSX2 (GPU Mali) ao lado da opção do driver do
  sistema, entrando pela rota certa do Android, com fallback limpo e log
  de qual driver realmente rodou. O launcher detecta o aparelho
  (fraco / intermediário / forte) e indica driver e configuração certos
  para cada GPU — Xclipse, Mali/MediaTek, Adreno/Snapdragon ou PowerVR.
  Turnip e PowerVR não vão embutidos: são slot para o driver do usuário.
- **HUD touch.** Cada ação com seu ícone (mirar, atirar, correr, esquiva,
  analógico virtual, trocar de personagem etc.), sem rótulo de botão de
  Xbox, com layout totalmente personalizável, salvo, e multitouch de
  verdade. Controle físico também funciona.
- **Bring your own game.** Nem este repositório nem o APK contêm arquivo do
  jogo: sem pacote, sem executável, sem assets, sem código gerado. O app
  extrai e monta **os seus** pacotes — Episódios 1, 2, 3 e 4, extras
  The Struggle e Little Miss e o Compatibility Pack/Raid — no celular.

Detalhes: [docs/OTIMIZACOES.md](docs/OTIMIZACOES.md) e
[docs/BUILD.md](docs/BUILD.md).

## Estado atual: 1.0

- **1.0** (`versionName 1.0`, versionCode 36), APK na aba
  [Releases](../../releases) para baixar. Um APK só monta Episódios 1–4,
  extras (The Struggle, Little Miss) e Compatibility Pack/Raid Mode a
  partir dos pacotes do usuário soltos na pasta do jogo.
- Alvo original do Xbox 360: **30 fps**. Médias medidas em log no
  Galaxy S24 FE (Exynos 2400e / Xclipse 940, cap 30, economia desligada,
  Raid leve + 540p interno): área leve **30,4 fps**, área pesada estável
  (Raid/combate denso já carregado) **30,5 fps**; nas transições/
  carregamento de área nova, **26,7 fps** nas janelas com travada
  (quedas pontuais para 20,1–29,5 fps).
- Snapdragon 8 Gen 2 e Snapdragon 8 Gen 3: **30 FPS**, não 60 FPS —
  esse é o alvo/cadência original do Xbox 360 também nesses chips.
- Resolução interna real 540p (3/4) opcional + preset Raid leve;
  conquistas locais estilo Xbox 360; idioma automático pt/en/es.
  **O desempenho pode variar de dispositivo para dispositivo.**
- Launcher próprio, com abas **Jogo / Imagem / Desempenho / Sistema /
  Driver GPU / Pasta / Conquistas / Logs / Créditos**, preset
  recomendado e opções reais (nada de botão falso).
- **HUD touch intuitivo**: cada ação com seu ícone (mirar, atirar, correr,
  esquiva, analógico virtual, trocar de personagem etc.), sem botões de
  Xbox, com **localização personalizável** e salva. Controle físico também
  funciona.
- **Drivers Vulkan embutidos no APK**: RADV (para GPU Xclipse) e MaliSX2
  (para GPU Mali), além do driver do sistema, com fallback limpo.

## Como instalar e jogar

1. Baixe o APK da [Release](../../releases) e instale (Android arm64,
   Android 10 / API 29 ou mais novo).
2. Abra o app e conceda acesso aos arquivos. Ele cria sozinho a pasta
   `/sdcard/Revelations2/` (com `driver/`, `rev2-data/` e um `LEIA-ME.txt`).
3. Coloque **todos os seus** pacotes de Xbox 360 (Title ID `5841144C`)
   soltos direto dentro de `/sdcard/Revelations2/`, sem subpasta e sem
   zip: Episódio 1 (~1,67 GB), Episódio 2, Episódio 3, Episódio 4,
   extras The Struggle e Little Miss e o Compatibility Pack. Reabra o
   app — ele monta o jogo completo sozinho.
4. Em **Ajustes → Driver GPU**, escolha o driver do seu aparelho
   (RADV Xclipse, MaliSX2 ou Sistema) e toque em **Jogar**.

**Traga o seu jogo:** este repositório e o APK **não contêm nenhum arquivo
do jogo** — nem pacote, nem executável, nem assets, nem código gerado.
Você precisa da sua própria cópia completa. Episódios 1–4, os extras
The Struggle e Little Miss e o Compatibility Pack são pacotes
separados: coloque **todos** soltos na mesma pasta e reabra o app —
ele monta o jogo completo, com todos os episódios e DLCs, sozinho.

## Estrutura do repositório

```
Revelations2Arm64/
├── README.md / README.en.md   este arquivo (PT / EN)
├── CREDITS.md / NOTICE.md     criador e créditos obrigatórios (PT / EN)
├── CHANGELOG.md               histórico de versões
├── LICENSE                    GPL-3.0
├── rev2_manifest_android.toml manifesto do codegen (funções do XEX)
├── tools/
│   └── patch_rexglue.py       patches do runtime/SDK e do código gerado
├── android/                   app Android (launcher, HUD, extrator STFS)
│   ├── app/src/main/java/     launcher, HUD touch, extração do pacote
│   ├── app/src/main/cpp/      ponte nativa (main.cpp, CMake)
│   └── patches/               origem do patch Android do SDK
├── assets/                    só README — o default.xex local nunca sobe
├── generated/                 só README — código gerado nunca sobe
└── docs/                      instalação, build, otimizações e CI
```

Os binários (ícone, arte do launcher e os drivers `.so`) vão dentro do APK
da Release; este repositório guarda as fontes em texto. O SDK ReXGlue também
não é commitado — ele é baixado na versão fixada e patcheado por
`tools/patch_rexglue.py` (veja [docs/BUILD.md](docs/BUILD.md)).

## Build

Build local, com a sua cópia do jogo. Resumo em
[docs/BUILD.md](docs/BUILD.md): codegen com o manifesto, SDK 0.10.0 +
patch Android, `assembleRelease` (NDK 27.3.13750724, Gradle 8.10.2,
CMake 3.30.5). Como o código gerado deriva do executável do jogo, ele nunca
é commitado — por isso o CI sozinho não gera o APK.

## Documentação

- [docs/INSTALACAO.md](docs/INSTALACAO.md) — instalar, pasta do jogo, drivers, HUD
- [docs/BUILD.md](docs/BUILD.md) — compilar localmente
- [docs/OTIMIZACOES.md](docs/OTIMIZACOES.md) — o que já foi otimizado e o que falta
- [CHANGELOG.md](CHANGELOG.md) — da alfa1 à 1.0

## Aviso legal

Projeto de preservação feito por fãs, sem afiliação com Capcom ou Microsoft.
Resident Evil / Biohazard é marca da Capcom; Xbox é marca da Microsoft.
Nenhum arquivo do jogo é distribuído aqui. Use apenas a sua cópia comprada.

## Créditos de terceiros

- [ReXGlue SDK](https://github.com/rexglue/rexglue-sdk) — recompilador e runtime
- Patch Android do SDK: EvilNathan/cod3-android (BSD-3-Clause)
- [RADV Xclipse do JimVulkan](https://github.com/JimVulkan/radv-xclipse) —
  driver Vulkan embutido para GPU Xclipse. Obrigado!
- MaliSX2 — driver Vulkan embutido para GPU Mali

E, de novo: **criador deste porte — 73suave / @netherfiles.** Obra
derivada tem que creditar. 🇧🇷
