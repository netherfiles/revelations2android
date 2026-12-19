# Revelations 2 Android 1.0

## ⭐ JOGO COMPLETO — todos os episódios e DLCs

**Não é só o Episódio 1.** O jogo está completo: Episódios 1, 2, 3 e 4,
os episódios extras The Struggle e Little Miss e o Compatibility Pack
com Raid Mode — todos os episódios e todos os DLCs num APK só.

**Criador: 73suave (@netherfiles).** Qualquer obra feita em cima — fork,
porte, modificação ou redistribuição — tem que dar os créditos, mantendo o
aviso e o link do repositório original.

Resident Evil Revelations 2 de Xbox 360 recompilado estaticamente para
Android — sem emulador e **sem nenhum arquivo do jogo**: traga a sua
cópia (bring-your-own-game). Um APK só monta todos os pacotes que você
colocar soltos na pasta do jogo:

- Episódio 1 (pacote base)
- Episódio 2: Contemplation
- Episódio 3: Judgment
- Episódio 4: Metamorphosis
- Extra Episode: The Struggle (Moira)
- Extra Episode: Little Miss (Natalia)
- Compatibility Pack (necessário para o Raid Mode)

## Como instalar

1. Instale o APK e abra o app; conceda acesso aos arquivos. A pasta
   `/sdcard/Revelations2/` é criada sozinha.
2. Coloque os seus pacotes soltos direto nessa pasta — sem zip e sem
   subpasta — e reabra o app. O launcher reconhece e monta tudo sozinho
   na abertura; espere a montagem terminar antes de jogar. Depois de
   instalado, pode apagar o pacote pra liberar espaço.
3. Toque em Jogar. Episódios e extras destravam conforme o progresso da
   campanha, como no original; o Raid Mode pede o Compatibility Pack e
   episódio da campanha concluído.

## O trabalho de otimização, etapa por etapa

Cada etapa foi medida em log no aparelho antes de ficar — nada de botão
que finge:

1. **Recompilação estática**: o executável do Xbox 360 traduzido
   antecipadamente para código nativo arm64, com camada de
   compatibilidade do sistema e da GPU do console para Vulkan.
2. **Sincronização**: esperas e ritmo de quadros refeitos para a cadência
   original de 30 fps, sem queimar CPU à toa.
3. **Memória de vídeo**: o caminho dos resolves da EDRAM encurtado —
   era ele o dono dos engasgos ao virar a câmera e revelar cena nova.
4. **Driver de verdade**: drivers Vulkan embutidos ([RADV Xclipse do JimVulkan](https://github.com/JimVulkan/radv-xclipse) para Xclipse,
   MaliSX2 para Mali). Turnip (Adreno/Snapdragon) e PowerVR não vão
   embutidos: são opções/slot para o driver do próprio usuário entrando pela rota certa do Android, com fallback
   limpo para o driver do sistema e detecção do aparelho para indicar o
   driver e a configuração certos. Um RADV mais novo vai como opção
   experimental separada.
5. **Resolução interna real 540p (3/4)**: escala de verdade do
   framebuffer, opcional, para segurar os 30 fps nos trechos pesados —
   junto do preset "Raid leve" para o modo mais exigente.
6. **Launcher e HUD**: abas de Jogo, Imagem, Desempenho, Sistema, Driver
   GPU, Pasta, Conquistas, Logs e Créditos; idioma automático
   (português, inglês e espanhol); HUD touch com ícone 3D por ação e
   posição personalizável salva; save com importar, exportar e backup;
   conquistas locais estilo Xbox 360, com o aviso na tela ao
   desbloquear jogando.

## Estado medido e aviso honesto

Testado no Galaxy S24 FE (Exynos 2400e, GPU Xclipse 940) — o Xclipse
foi testado de verdade, é o aparelho de referência. Não testado em GPU
Mali ainda — pode funcionar ou não. Alvo de 30 fps, o original do
Xbox 360.

Médias medidas em log no S24 FE (cap de 30 fps, modo economia
desligado, Raid leve + 540p interno, RADV novo experimental):

| Área | Média de FPS |
|---|---:|
| Leve (trechos simples) | **30,4 fps** |
| Pesada estável (Raid/combate denso, já carregado) | **30,5 fps** |
| Transição/carregando área nova | **26,7 fps** nas janelas com travada |

Ou seja: área leve e área pesada já carregada seguram os 30 fps do
original na maior parte do tempo. O ponto fraco honesto são as
transições: ao revelar/carregar área nova ainda há travadas pontuais
(no log, janelas caindo para 20,1–29,5 fps, com picos de 0,54–1,20 s),
que puxam a média dessas janelas para baixo. Não é 30 cravado o tempo
todo — é 30 estável no trecho carregado, com engasgo de transição.

**Snapdragon 8 Gen 2 e Snapdragon 8 Gen 3: 30 FPS, não 60 FPS** —
esse é o alvo/cadência original do Xbox 360 também nesses chips.

**O desempenho pode variar de dispositivo para dispositivo.** Chip, GPU,
driver, temperatura e configuração mudam o resultado; aparelho quente
reduz o desempenho em qualquer jogo. Se algo travar, encaminhe os logs
pela aba Logs do próprio app.

---

## English summary

Resident Evil Revelations 2 (Xbox 360) statically recompiled for Android
— no emulator. **COMPLETE GAME — not Episode 1 only:** Episodes 1, 2, 3
and 4, extra episodes The Struggle and Little Miss, and the
Compatibility Pack with Raid Mode — all episodes and all DLCs. and no game files included: bring your own copy. One
APK mounts every package you place loose in `/sdcard/Revelations2/`:
Episodes 1–4, the extra episodes The Struggle and Little Miss, and the
Compatibility Pack for Raid Mode. Optimization was done stage by stage
and measured on device: native recompilation, synchronization and frame
pacing, shortened EDRAM resolve paths, embedded Vulkan drivers ([RADV Xclipse by JimVulkan](https://github.com/JimVulkan/radv-xclipse) for
Xclipse, MaliSX2 for Mali; Turnip/PowerVR are user-driver slots, not embedded) with clean fallback, a real optional 540p
(3/4) internal resolution, device detection, local Xbox 360-style
achievements, and a full launcher with customizable touch HUD.
Tested on the Galaxy S24 FE (Exynos 2400e, Xclipse 940 GPU) — Xclipse
is the tested reference device. Not yet tested on Mali GPUs — it may or
may not work there. Measured averages on the S24 FE (30 fps cap, eco
mode off, Raid leve + 540p internal, experimental new RADV): light
areas **30.4 fps**, heavy stable areas (dense Raid/combat, already
loaded) **30.5 fps**, and area transitions/loading **26.7 fps** in the
windows with a hitch (dips to 20.1–29.5 fps, 0.54–1.20 s spikes).
Snapdragon 8 Gen 2 and Snapdragon 8 Gen 3: **30 FPS**, not 60 FPS —
that is the original Xbox 360 target/frame pacing on those chips too.
Performance may vary from device to device.
Creator: **73suave (@netherfiles)** — derivative work must give credit.
