# Instalação e uso — Revelations2Arm64 (Beta 1)

Criador: **rcm_70mill / @netherfiles**. Obra derivada tem que dar os créditos
(veja [../CREDITS.md](../CREDITS.md)).

## Requisitos

- Android arm64 (arm64-v8a), Android 10 (API 29) ou mais novo.
- Espaço para o APK (~59 MB), o pacote do jogo (~1,67 GB) e a extração.
- A sua cópia do **Resident Evil Revelations 2 — Episódio 1 de Xbox 360**
  (Title ID `5841144C`). Nenhum arquivo do jogo vem no APK ou neste repo.

## Passo a passo

1. Baixe `revelations2-beta1.apk` na aba Releases e instale.
2. Abra o app **Revelations 2 Beta** e conceda acesso a todos os arquivos.
   Ele cria sozinho:
   ```
   /sdcard/Revelations2/
   ├── driver/       (opcional: driver Vulkan externo)
   ├── rev2-data/    (dados do runtime, cache de shader, save)
   └── LEIA-ME.txt
   ```
3. Coloque o pacote do Episódio 1 **solto direto** em
   `/sdcard/Revelations2/` — sem pasta dentro de pasta
   (nada de `5841144C/000D0000/...`) e sem estar zipado. É só esse arquivo
   de ~1,67 GB.
4. Reabra o app e espere a extração terminar sozinha.
5. Em **Ajustes → Driver GPU**, escolha:
   - **RADV Xclipse** — aparelhos com GPU Xclipse (ex.: Galaxy S24 FE);
   - **MaliSX2** — aparelhos com GPU Mali;
   - **Sistema** — driver Vulkan do próprio aparelho.
   Os dois primeiros já vão embutidos no APK. Se um driver falhar, o app cai
   para o do sistema e registra o motivo no log.
6. Toque em **Jogar**. O preset recomendado (30 fps, VRS 2x2, submit
   coalescido, shader assíncrono, Esperar Vsync ligado) já vem aplicado.

## Controles

- **HUD touch** (ligado por padrão): analógico virtual, câmera arrastando o
  dedo na tela e um botão com ícone para cada ação — mirar, atirar,
  mirar+atirar, correr, esquiva, ação/interagir, pegar/recarregar, faca,
  trocar de personagem, cura, sub-arma, lanterna, armas 1–4, mapa e pausa.
- **Editar** (topo da tela): arraste cada botão para onde quiser; o layout
  salva sozinho e persiste. **Padrão** volta ao original.
- Opacidade e tamanho do HUD ficam em **Ajustes → Sistema**.
- **Controle físico** (USB-C/Bluetooth) funciona junto com o HUD.

## Problemas comuns

- **"Arquivo faltando"**: confira se o pacote está solto em
  `/sdcard/Revelations2/`, sem subpasta/zip, e se a permissão de arquivos
  foi concedida. Depois feche e reabra o app.
- **Driver não adotado**: veja `rev2-log.txt` / `rev2-stderr.txt` na pasta
  `Revelations2` — a linha do driver diz qual carregou e por que caiu para
  o sistema, se caiu.
- **Calor**: teste com o aparelho frio; o jogo mira 30 fps (alvo original
  do Xbox 360). Cutscenes pesadas ainda estão em otimização na beta1.
- Para reportar problema, mande `rev2-log.txt` + `rev2-stderr.txt` e diga o
  aparelho, a GPU e o driver escolhido.

## English summary

Install the Release APK (Android arm64, API 29+), grant file access, let the
app create `/sdcard/Revelations2/`, drop **your** Xbox 360 Episode 1 package
(Title ID `5841144C`, ~1.67 GB, loose in that folder, not zipped, no
subfolder), reopen the app to extract, pick your GPU driver under
Settings → GPU Driver (RADV Xclipse / MaliSX2 / System, embedded in the APK)
and tap Play. No game files are included anywhere. Creator:
**rcm_70mill / @netherfiles** — derivative work must give credit.
