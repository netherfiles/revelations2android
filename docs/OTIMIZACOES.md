# Arquitetura e otimizações — Revelations2Arm64

Criador: **rcm_70mill / @netherfiles** (créditos obrigatórios em obra
derivada — [../CREDITS.md](../CREDITS.md)).

## Arquitetura do porte

- **Recompilação estática (ReXGlue SDK, família XenonRecomp).** O XEX do
  Episódio 1 é traduzido antecipadamente: varredura completa de funções
  chamadas por ponteiro, manifesto final com 3.578 entradas, codegen de
  **152.145 funções** PowerPC → C++ → arm64 nativo. Não é emulador: não há
  interpretador nem JIT em tempo de execução.
- **Camada de compatibilidade.** Kernel/XAM do Xbox 360 (threads, timers,
  sincronização, licença `license_mask == 1`, sign-in), filesystem sobre a
  pasta extraída do jogo, áudio XMA, XInput + HUD touch, e a GPU Xenos
  traduzida para **Vulkan** (render targets em imagens do host, EDRAM
  emulado só onde precisa).
- **Bring your own game.** O APK não traz arquivo do jogo; o launcher cria
  `/sdcard/Revelations2/`, reconhece o pacote STFS do Episódio 1 do usuário
  e extrai no aparelho.
- **Drivers embutidos.** RADV (Xclipse) e MaliSX2 (Mali) dentro do APK, com
  probe, fallback limpo para o driver do sistema e log de adoção.

## O que já foi otimizado (medido em log, aparelho de teste)

Aparelho de referência: Galaxy S24 FE (Exynos 2400e, GPU Xclipse 940).
Alvo: 30 fps, o original do Xbox 360.

- **Licença/demo**: máscara de licença exata (`== 1`) — o jogo saía em fluxo
  demo com qualquer outro valor.
- **Sincronização**: fence esperando só a última submissão, submit
  coalescido, pacing sem catch-up, FIFO como padrão e voto de 120 Hz no
  painel para cadência perfeita a 30 fps.
- **Direct resolve**: o round-trip resolve → memória compartilhada →
  untile → re-upload de textura era o dono dos engasgos (quase todos os
  carregamentos de textura vinham do watch da GPU). Hoje o resolve copia
  direto do render target para a textura (cópia ou compute, com troca de
  canais R/B e conversão de formato gamma/2_10_10_10), e o espelho
  duplicado é pulado com detecção de overlap e contadores de "poison"
  provando que ninguém lia a memória pulada.
- **Spin de timer morto**: uma comparação unsigned no disruptorplus fazia a
  thread de timers queimar um core inteiro desde o launcher; corrigida para
  comparação modular (de milhões de voltas/s para ~1.000/s).
- **Áudio sem espera ocupada**, callback fora do lock, ADPF reportando tempo
  de CPU de verdade, afinidade de threads e modo sustentado desligado por
  padrão (calor).
- **Shaders**: compilação assíncrona, pré-compilação e cache de pipeline
  que sobrevive entre sessões.
- **Review pedra por pedra (beta1)**: resolve sem flush à toa, skip de
  espelho generalizado com índice de páginas, fast-path de `RequestRanges`,
  defaults alinhados, HUD com invalidate por região, release de verdade
  (`debuggable=false`).

Resultado medido: área leve cravada em 30,0–30,2 fps, fence ~0, CPU de
menu/área leve bem abaixo do começo. Cutscene pesada em tempo real
(~970 draws/frame, ~254 render pass begins/frame) ainda cai — é a frente
atual.

## Fila conhecida

- Fusão transfer → render pass do guest (medida na beta1, atrás de toggle).
- Codegen com `skip_msr` + `cr/ctr/xer_as_local` (regen completo, rodada
  isolada A/B; `non_volatile_as_local`/`skip_lr` fora por setjmp).
- Profiling de função guest por amostragem de PC → HLE nomeado.
- Episódios 2–4 (DLCs separados, mesmo executável) e, um dia, online
  próprio (o Raid original era Xbox Live).

## English summary

Static recompilation with the ReXGlue SDK (XenonRecomp family): full XEX
sweep, 152,145 recompiled functions, native arm64, Xbox 360 kernel/XAM and
Xenos → Vulkan compatibility layer, direct EDRAM resolves, embedded
RADV/MaliSX2 Vulkan drivers, customizable touch HUD and bring-your-own-game
extraction. Locked 30 fps in light areas on the test device; heavy real-time
cutscenes are the current optimization focus. Creator:
**rcm_70mill / @netherfiles** — derivative work must give credit.
