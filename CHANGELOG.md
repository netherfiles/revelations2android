# Changelog — Revelations2Arm64

Criador: **73suave / @netherfiles**. Obra derivada tem que dar os créditos
([CREDITS.md](CREDITS.md)).

## Revelations 2 Android 1.0 — 2026-12-18

**JOGO COMPLETO — não é só o Episódio 1.** Todos os episódios e DLCs
num APK só: Episódios 1–4, extras The
Struggle (Moira) e Little Miss (Natalia) e Compatibility Pack/Raid
Mode, montados dos pacotes do usuário soltos na pasta do jogo.

- Conquistas locais estilo Xbox 360: toast na tela ao desbloquear
  jogando, aba Conquistas no launcher com ícones do próprio jogo.
- Launcher renovado: notas/recomendados atualizados, detecção de
  aparelho (fraco/intermediário/forte + driver certo), idioma
  automático pt/en/es, abas Logs e Créditos, fullscreen sem barra
  preta, Dados do jogo em linguagem fácil.
- HUD touch com ícones 3D; mira arrastável.
- Otimização etapa por etapa (ver docs/RELEASE-1.0.md): driver RADV
  via loader, resolução interna real 540p (3/4), preset Raid leve,
  VRS consertado. Desempenho pode variar de dispositivo pra
  dispositivo.

## Beta 5 — 2026-12-17

Aprovada pelo criador depois de teste no Galaxy S24 FE: eco desligado,
28,8–31 fps na maior parte de uma sessão de 6 minutos.

- **Beta2:** codegen `skip_msr` + `cr/ctr/xer_as_local` (lock global guest
  fora; CPU pesada ~350–390% → ~211–266%), GPU ms por frame, driver
  efetivo visível, modo economia, present interval, ADPF confirmado.
- **Beta3:** GPU por render pass, fusão de passes (área cheia), DONT_CARE
  loadOp, `texture_quality` alta/baixa, estado do ADPF no overlay,
  RSS/PSS detalhado.
- **Beta4:** cobertura do passgpu corrigida (escalada; transfer ~40% e
  resolve/barrier ~37% da GPU, shading só ~20%), área de render guest
  apertada para a união dos scissors, VmSwap/pressão de memória/corrente
  da bateria no perf.
- **Beta5:** botão Modo eco visível na tela inicial (antes era cortado
  pelo layout), ícones das seções com nome, inventário completo de
  opções conferido, tentativa de surface do RADV documentada (a
  superfície Android é do loader do sistema, não do driver).
- APK de 57.905.985 bytes, SHA-256
  `1ee30240819c1c752f734eda69c0514e10d4c4db3d2b123228e7bd4765b69a9f`,
  `versionName beta5`, versionCode 18, mesma assinatura da beta2–beta4.

## Beta 1 — 2026-12-17

Virada para Beta depois do review completo pedra por pedra.

- Nome do app: **Revelations 2 Beta** (`versionName beta1`, versionCode 14).
- GPU: resolve com espelho pulado sem flush à toa, skip de espelho
  generalizado com índice de páginas, fast-path de `RequestRanges`,
  instrumentação de estágios e de elegibilidade da fusão transfer → guest.
- Áudio fora do lock no callback; ADPF com tempo de CPU real.
- Launcher: defaults alinhados, preset recomendado completo, LEIA-ME que
  atualiza, carimbo beta1 no launcher e no overlay.
- HUD touch: invalidate por região, cancelar toque libera todos os dedos.
- Release de verdade (`debuggable=false`), APK de 59.268.381 bytes,
  SHA-256 `97343fef16a9e1c818d523a335e25882c4f6a0b888f090077a6d8948c0b35894`.

## Alfa 13 — 2026-12-17

- Espelho duplicado dos resolves pulado com detecção de overlap e
  contadores poison (ataque à cutscene pesada do save).

## Alfa 12 — 2026-12-17

- FIFO como padrão, voto de 120 Hz no painel, vblank em microssegundos,
  flush do direct resolve fundido (ataque ao jitter/lentidão sentida).

## Alfa 11 — 2026-12-17

- **HUD touch intuitivo** com ícone por ação e layout personalizável/salvo.
- Log provou: spin morto, direct resolve pegando, 30 fps cravado.

## Alfa 10 — 2026-12-17

- Causa real do spin de timer (comparação unsigned do disruptorplus).
- Direct resolve fase 2: troca de canais e conversão de formato.

## Alfa 9 — 2026-12-17

- Primeira cópia direta render target → textura (subconjunto estreito) e
  histograma de resolves por motivo de fallback.

## Alfa 8 — 2026-12-16

- Pesquisa de otimização aplicada: pass breaks/flips cortados, contadores
  de watch de textura nomeando o round-trip do resolve.

## Alfa 7 — 2026-12-16

- Driver **MaliSX2 embutido** como opção; pasta `/sdcard/Revelations2`
  criada sozinha ao abrir, com LEIA-ME.

## Alfa 6 — 2026-12-16

- Launcher premium (abas Jogo/Ajustes, cards, medidores), ícone do olho,
  opção Esperar Vsync (Mailbox/FIFO).

## Alfa 5 — 2026-12-16

- Camada de sincronização refeita, contador de milissegundos no overlay,
  RADV subindo de verdade; melhora grande sentida no aparelho.

## Alfa 4 — 2026-12-16

- Fluxo demo resolvido (`license_mask == 1`), **RADV embutido no APK**,
  VRS como alívio de pixel, nome Alfa no app.

## Alfa 1–3 — 2026-12-16

- Bring-up: codegen de 152.145 funções, primeiro APK, correção do
  entrypoint cortado pelo manifesto, jogo rodando no Galaxy S24 FE,
  pré-compilação de shaders.
