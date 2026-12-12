# Contexto do projeto (para continuar em outra conversa)

Projeto pessoal: substituir o app Yoosee (cheio de propaganda) por uma central própria
para ver e gravar as cachorrinhas em casa. O usuário não é programador: fala português,
roda os comandos no Termux seguindo passo a passo e manda os logs/prints. As respostas
devem ser em português simples, com comandos prontos para copiar.

Repositório: `wildermatins/Will`. O ramo padrão, que o celular usa, é
`claude/camera-app-improvements-9t8nte`. Sessões novas podem trabalhar em outro ramo e abrir
PR para ele. Tudo fica na pasta `camera/`. O `README.md` explica cada parte.

## Equipamentos e rede

- **Câmera:** Yoosee KAP-S069 (marca "Technology IPC"), firmware 37.00.14. Motor
  horizontal e vertical. Está no **IP 192.168.0.116**, por cabo. O usuário pensa em
  mudá-la de lugar via Wi-Fi: o IP mudaria (`python central.py --reconfigurar`) e seria
  preciso calibrar a ronda de novo e marcar os pontos outra vez.
- **Central:** Samsung Galaxy S20 FE, IP 192.168.0.117, rodando tudo no **Termux**. O
  cabo não carrega: só carrega por indução e às vezes a carga para. Foram sugeridos
  "Proteger bateria" e desligar o carregamento sem fio rápido. O app Termux:API
  (bateria) e o Termux:Boot (`iniciar_no_boot.sh`) talvez ainda não estejam instalados.
- **Rede:** roteador Vivo e mais 2 roteadores (rede 192.168.0.x). O S20 FE às vezes perde
  o Wi-Fi ("network is unreachable") e há perdas de pacotes RTP.
- **Tablet Lenovo Yoga 10** (Android 4.4): não serve, porque o Termux não roda nele.
- Acesso de fora de casa pelo **Tailscale**. A Tatiana pode acessar por compartilhamento
  do S20 FE no Tailscale. Foi oferecido um "modo visitante" (só ver), ainda não feito.

## O que se sabe da câmera (descoberto em testes)

- Vídeo: `rtsp://admin:SENHA@IP:554/onvif1` (H264 2304x1296 + áudio PCMA) e `/onvif2`
  (640x360). Precisa da opção **"Conexão NVR"** ligada no Yoosee, com senha própria. A
  senha nunca vai para o GitHub: fica em `~/.camera-cachorrinhas/config.json` no S20 FE.
  O usuário ainda deve trocar essa senha, porque ela foi escrita numa conversa.
- **Só aceita UDP** no RTSP (`rtspTransport: tcp` derrubou o vídeo).
- **Trava se receber varredura de portas** (conexões vazias), por isso o teste usa `--ip`.
- ONVIF na porta 5000 (`/onvif/device_service`). Exige WS-Security até no
  GetSystemDateAndTime. Não responde ao WS-Discovery. Não tem Profile G: as gravações do
  cartão SD só aparecem pelo app Yoosee.
- **Motor:** cada ContinuousMove anda **um passo fixo** (~4°), até o "contínuo". A câmera
  demora **~0,7 s para responder** e atende **um comando por vez**. O teste de velocidade
  mostrou que não há como acelerar pela rede: o Yoosee usa protocolo próprio. São
  **96 passos** de ponta a ponta (~360°). O ponto padrão e o trecho da ronda estão
  marcados (trecho ~30–62). Ela não salva presets ONVIF.

## Arquitetura (pasta camera/)

- `central.py`: liga o MediaMTX (WebRTC/HLS/RTSP), o gravador, a IA, a ronda, o
  Acompanhar, os avisos e a bateria, e serve o painel na porta 8080. Recusa abrir uma
  segunda cópia. Mostra a hora local nos logs (o MediaMTX escreve em UTC no Android).
  Avisa no painel quando um `git pull` exige reiniciar.
- `painel.html`: imagem ao vivo, setas (toque = passos; segurar = gira até soltar),
  quadrados da IA (verde pessoa / laranja cachorro), Gravações, Vídeos gravados (por dia,
  que abre e fecha), Acompanhar, Ronda, Avisos.
- `gravador.py`: memória curta em pedaços de 10 s; detector de movimento (160x90, 2 fps);
  IA durante o movimento (e ao vivo com o painel aberto); monta o MP4
  `_cachorro/_pessoa/_movimento`; envia ao Drive pelo **rclone** (chave própria, escopo
  `drive.file`, pasta `Cachorrinhas/AAAA-MM-DD`, 14 dias); guarda uma cópia de 3 dias no
  celular para o painel. Atenção: o Python do Termux não tem `os.link`.
- `ia.py`: YOLOX-Nano (Apache-2.0, ONNX Runtime) com pessoa, cachorro e gato. O modelo é
  conferido por SHA-256.
- `ronda.py`: calibração pelas pontas (pela mudança da imagem), ronda a cada 3 h (8h–21h)
  só no trecho marcado, acerto da contagem às 4h (anda o giro inteiro até a ponta: acerta
  mesmo com a posição bem errada), volta ao ponto padrão após 3 min parada (desfaz a
  inclinação; não volta se o Acompanhar estiver vendo o alvo), teste de velocidade do motor.
  `reencontrar_posicao()` depois de um reinício: se a imagem é a de antes, nada; senão acerta
  a contagem e a inclinação (compara o brilho de cada linha com a imagem de antes, aprende o
  sentido e o tamanho do passo; se não tiver nada em comum, inclina até o fim e sobe aos poucos).
- `reinicio.py`: botão "Reiniciar câmera" (ONVIF SystemReboot) e reinício automático às 3h
  (Nunca/Todo dia/Domingo; começa em Nunca). Espera cair, voltar (refaz a conexão ONVIF se
  preciso), a imagem voltar e parar (giro de calibração da própria câmera) e chama
  `reencontrar_posicao()`. Mede o motor antes e depois (`Motor.resposta_recente()`, mediana
  dos últimos comandos) e guarda os 10 últimos em `config.json` → `"reinicio"`.
- `seguir.py` (Acompanhar): gira em saltos atrás de cachorro ou pessoa, sem sair do
  trecho. Pausa 2 min quando alguém usa as setas.
- `avisos.py`: ntfy (começa desligado). Tipos: movimento/cachorro, pessoa, sem movimento,
  problemas (câmera, Drive, bateria).
- `bateria.py`: Termux:API. `teste_camera.py`: diagnóstico. `controle_motor.py`: controle
  pelo Termux. `configurar_drive.py`: chave própria do Drive.
- O config salva só as escolhas do usuário (pontos, calibração, liga/desliga); o resto
  segue o PADRAO do código.

## Como trabalhar neste projeto

- Não dá para acessar a câmera daqui: teste com **câmeras e servidores falsos** (mocks de
  RTSP/ONVIF, MediaMTX falso, rclone falso, vídeos sintéticos com ffmpeg) antes de enviar,
  e diga ao usuário o que foi e o que não foi testado na câmera real.
- Depois de cada mudança: commit, push e passar ao usuário os comandos
  `pkill -f central.py`, `cd ~/Will && git pull`, `cd camera && python central.py`.

## Onde paramos / pendências

1. **Reiniciar a câmera (em teste):** o botão, o reencontrar a posição e o reinício
   automático já estão feitos e testados só com câmera falsa. O usuário vai usar o botão
   e mandar as linhas `[câmera]`/`[ronda]` e o que viu a câmera fazer ao ligar (onde parou,
   se mudou a inclinação). A confirmar na câmera real: aceita SystemReboot pela rede? quanto
   tempo fica fora? volta sozinha para o mesmo lugar? o acerto da inclinação pela imagem
   funciona? o motor fica mais rápido (era 0,70 s)? Se ficar, escolher Todo dia ou Domingo
   conforme o "Motor responde em" for subindo com os dias. Depois: "Testar velocidade do
   motor" de novo.
2. Feedback do Acompanhar na câmera real: direção certa? Passa do ponto? Ajustar
   `passos_por_largura` / `inverter_horizontal`.
   Novo (testado só em simulação): **procurar** — o alvo sai da imagem → continua girando
   para o lado dele (borda de saída ou direção do rastro), 2 passos por conferida, até
   reencontrar ou o fim do trecho; precisa de 2 imagens seguidas sem o alvo; IA ao vivo por
   10 s depois de ver o alvo; seta interrompe (central espera a trava até 4 s). Confirmar na
   câmera real e mandar as linhas `[acompanhar]`.
   **Confirmado na câmera real (06/12):** procurou → e reencontrou em 7 passos, procurou ←
   e reencontrou em 6 passos; no fim do trecho avisa e não procura. Corrigido antes: a
   direção errada (comparava imagens de antes/depois do giro) e o MediaMTX que sobrava
   quando o Android matava a central (signal 9). O signal 9 foi resolvido com
   `liberar_termux.sh` (adb pela depuração sem fio, max_phantom_processes).
3. Confirmar Termux:API, Termux:Boot e as configurações de bateria.
4. Mudança da câmera para Wi-Fi (quando acontecer).
5. Opcional: "modo visitante" para a Tatiana.
6. **Motor mais rápido:** `testar_motor_rapido.py` rodado na câmera real (firmware
   "Technology IPC 37.00.14"): a câmera **não exige senha** nos comandos ONVIF; conexão
   aberta não ganha nada (0,62–0,88 s por comando de qualquer jeito); GetNodes e
   GetStatus sem resposta (não informa posição); contínuo de 3 s = 1 passo só; velocidade
   0,2 = não anda; RelativeMove recusado (AbsoluteMove não testado). 8 comandos
   seguidos sem pausa = só 2–5 passos (perde comandos). Conclusão: **pelo ONVIF não dá
   para acelerar**. Próximo: perguntar se o app Yoosee gira mais rápido; se sim, capturar
   o tráfego do app (PCAPdroid, sem root) ao segurar a seta e tentar repetir o comando
   próprio do Yoosee. Firmware (OpenIPC) só como último recurso; alternativa: outra
   câmera com ONVIF PTZ completo.
   O usuário confirmou que **no app Yoosee o giro é bem mais rápido** e escolheu esse
   caminho. Feito `analisar_captura.py` (lê pcap/pcapng do PCAPdroid no Termux, lista
   fluxos, marca o da câmera, agrupa os pacotes enviados por tipo e por rajada). Aguardando
   a captura: segurar direita, esperar, segurar esquerda, esperar, tocar uma vez.
   Resultado da captura: UDP P2P direto na rede (celular:51382 ↔ câmera:44122). O giro é o
   tipo `c0 10 03 0b` (91 B), repetido a cada 0,2 s enquanto segura a seta. Do byte 34 em
   diante são 7 blocos de 8 bytes **criptografados** (estilo ECB: só um bloco muda por
   pacote; reenvio idêntico tem o mesmo bloco; outra sessão muda todos). Bytes 14–16 =
   relógio em ms, 18 = sequência, 6–8 = sessão. Copiar o comando não é viável sem abrir o
   app. Plano B em andamento: `toque_yoosee.py` aprende onde o usuário segura as setas no
   app (getevent pelo adb) e a central repete o gesto com `adb shell input swipe` (o app
   Yoosee aberto no S20 FE, tela ligada). **Testado na câmera real: "foi perfeito"**,
   gira tão rápido quanto no app (seta da direita em [744, 1627], tela em pé; o swipe de
   1 s leva 1,12 s). Próximo: levar para a central (setas, ronda, Acompanhar), com o
   S20 FE de tela sempre ligada e o Yoosee aberto; calibrar passos por segundo.
   **Na central:** `MotorRapido` (toque_yoosee.py) embrulha o Motor; `passos()` horizontais
   vão pelo Yoosee quando `Toque.usar()` (tela acesa, Yoosee em primeiro plano, mesma
   rotação, velocidade medida); senão ONVIF. Seta segurada no painel: apertos de 0,4 s.
   `cuidar_do_giro_rapido` (central) confere a cada 5 s e, na 1ª vez com o Yoosee aberto e
   a ronda calibrada, mede segundos por passo (3 passos ONVIF vs 0,5 s de seta, comparando
   o deslocamento da imagem) e guarda em toque_yoosee.json. O teste de velocidade da ronda
   mede só o ONVIF. Painel: "giro rápido ✓ / giro lento" no status. Testado com simulador.
   **Decisão do usuário (12/dez): deixar de lado o giro rápido e o Acompanhar.** Ligou o
   rastreamento de pessoas da própria câmera (pelo app Yoosee) e achou que atende. O
   código fica (desligado sem toque_yoosee.json); Acompanhar e ronda devem ficar
   desligados no painel para não brigar com o rastreamento da câmera (a contagem de
   passos da ronda fica errada quando a câmera gira sozinha).

## Limpeza (12/dez)

Depois que o celular desligou e religou, a câmera mudou para **192.168.0.101** e passou a
recusar as portas 554 (vídeo) e 5000 (motor) na hora ("Connection refused"), mesmo com só o
`teste_camera.py` rodando; o app Yoosee continua mostrando a imagem. Causa ainda não achada.
A pedido do usuário, o código foi simplificado: saíram o **Acompanhar** (`seguir.py`), o
**giro rápido pelo Yoosee** (`toque_yoosee.py`) e as ferramentas da investigação do motor
(`analisar_captura.py`, `testar_motor_rapido.py`). A central agora usa uma **trava de
arquivo** (`~/.camera-cachorrinhas/central.trava`): só uma central roda por vez (suspeita:
a do Termux:Boot + uma aberta à mão puxando a câmera juntas). O usuário usa o rastreamento
da própria câmera; a ronda deve ficar desligada com ele.

**Diagnóstico (12/dez, tarde):** `diagnostico.sh` foi reescrito. O "nenhuma VPN visível"
da versão anterior não valia, porque o `ip addr` falha no Android 13 sem root e o erro
ficava escondido. Agora ele mostra se o caminho até a câmera passa por VPN, sem usar
netlink. Também mostra o que as portas 554 e 5000 respondem: no vídeo, sem e com a senha
salva; com a resposta inteira se vier 400. Ele não abre mais conexões vazias. Testado só
com câmera falsa.

**Resultado de 12/12 (12:33):** sem senha, a porta 554 responde 401 (normal). Com a
senha salva, responde **400**, e o motor funciona. O `diagnostico.sh` agora investiga o
400: compara com uma senha errada de propósito, com o endereço sem `:554` e com o IP
antigo .116. O `--reconfigurar` não salva mais calado quando vem 400.
