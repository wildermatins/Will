# Passagem de sessão — Central da câmera das cachorrinhas

Ramo desta sessão: `ccr-a027909f-n6cpe9`, com PR para `claude/camera-app-improvements-9t8nte` (o ramo
padrão, que o celular usa). Até o PR ser aceito, o celular atualiza com
`cd ~/Will && git pull origin ccr-a027909f-n6cpe9`.
Leia também `CONTEXTO.md` (histórico completo) e `README.md` (instruções para o usuário).

## 1. Objetivo

Manter funcionando a central própria da câmera Yoosee KAP-S069 (firmware 37.0.14), que roda
no Samsung S20 FE com Termux. A central substitui o app Yoosee: imagem ao vivo, gravação por
movimento no Google Drive, IA (cachorro/pessoa), avisos, setas do painel, ronda e reinício
da câmera.

**Agora:** fazer a central voltar a receber **vídeo (RTSP, porta 554)** e **motor (ONVIF,
porta 5000)** da câmera. A conexão parou depois que o celular desligou e religou.

O objetivo antigo, girar a câmera mais rápido e acompanhar pessoas e cachorros, foi
**abandonado pelo usuário**. Ele passou a usar o **rastreamento da própria câmera**, pelo app
Yoosee.

## 2. Onde paramos

- A câmera mudou de endereço: **192.168.0.116 → 192.168.0.101**. O app Yoosee confirma, em
  Informações do dispositivo > IP da rede local.
- O S20 FE (central) é o **192.168.0.117**.
- O config da central já tem 192.168.0.101, salvo com `python central.py --reconfigurar`.
  Nessa hora, a conferência da senha recebeu **código 400**, e a central salvou mesmo assim.
- Com a câmera em .101, os testes passaram por três situações, nesta ordem:
  1. A central rodou com o motor conectado ("o motor está respondendo em 0,79 s"), mas o
     vídeo deu **RTSP 400 Bad Request** em `/onvif1` e `/onvif2`.
  2. Depois, `teste_camera.py --ip 192.168.0.101` deu **"Connection refused"** imediato
     nas portas 554 e 5000, várias vezes, mesmo **sem nenhuma central rodando**.
  3. No **último teste**, `bash camera/diagnostico.sh` mostrou **portas 554 e 5000 ABERTAS**,
     ping OK (20–58 ms) e nenhuma central escondida. Dizia também "nenhuma VPN visível",
     mas **essa linha não valia**: o `ip addr` falha no Android 13 sem root (o mesmo erro
     do `ip route get`), e o script escondia o erro. **Não se sabe se havia VPN.**
- Não se sabe qual ação fez as portas voltarem. Provavelmente a câmera terminou de
  reiniciar.
- O usuário recebeu a instrução de rodar `cd ~/Will/camera && python central.py` e mandar
  as primeiras linhas. **Ainda não respondeu.** Não se sabe se o erro RTSP 400 voltou.
- No painel, a **Ronda** deve ficar **desligada** enquanto o rastreamento da câmera estiver
  ligado. Quando a câmera gira sozinha, a contagem de passos da ronda fica errada.

## 3. Arquivos envolvidos

Todos dentro de `camera/`:

- `central.py`: servidor do painel. Teve o Acompanhar e o giro rápido retirados e ganhou a
  trava "uma central só".
- `painel.html`: teve o cartão Acompanhar e o aviso "giro rápido" retirados.
- `ronda.py`: o teste de velocidade mede só o ONVIF (`getattr(self.motor, "onvif", ...)`).
  Ficou inofensivo depois da limpeza.
- `diagnostico.sh`: confere centrais rodando, ping, se o caminho até a câmera passa por
  VPN, o que a porta 554 responde (sem e com a senha salva) e o que a porta 5000 responde.
  Reescrito na sessão de 12/dez à tarde (ver seção 4).
- `teste_camera.py`: diagnóstico da câmera. Ganhou `montar_envelope()` numa sessão anterior.
- `README.md` e `CONTEXTO.md`: documentação atualizada.
- `passagem.md`: este arquivo.
- **Removidos:** `seguir.py` (Acompanhar), `toque_yoosee.py` (giro pelo app Yoosee),
  `analisar_captura.py` (PCAP) e `testar_motor_rapido.py`.
- Sem mudança nesta etapa, mas fazem parte do sistema: `gravador.py`, `ia.py`, `avisos.py`,
  `reinicio.py`, `controle_motor.py`, `bateria.py`, `configurar_drive.py`,
  `liberar_termux.sh` (evita o "signal 9") e `iniciar_no_boot.sh` (Termux:Boot).
- No celular, fora do Git: `~/.camera-cachorrinhas/config.json` guarda IP e senha, que
  **nunca vão para o GitHub**. `~/.camera-cachorrinhas/central.trava` é a trava de uma
  central só.

## 4. O que mudou

- **Limpeza de código**, a pedido do usuário. Saíram o Acompanhar, o giro rápido pelo
  Yoosee e as ferramentas de captura e teste de motor. Foram cerca de 1.750 linhas a menos.
  Continuam: vídeo, gravação no Drive, IA, avisos, setas, ronda e reinício da câmera.
  Testado com câmera simulada: o painel abre sem erros, as setas funcionam e `/api/seguir`
  dá 404.
- **Uma central só por vez.** A central usa uma trava de arquivo (`fcntl.flock` em
  `~/.camera-cachorrinhas/central.trava`) e avisa se já existe outra ligada. A suspeita era
  a central do Termux:Boot e uma aberta à mão puxando a câmera juntas. Isso **não foi
  confirmado**: o diagnóstico depois mostrou nenhuma central rodando.
- **`diagnostico.sh` reescrito (12/dez, tarde)**, com o resto em Python:
  - Saíram o `ip route get` e o `ip addr`, que não funcionam no Android 13 sem root.
  - O caminho até a câmera agora é visto com um socket UDP: `connect` e `getsockname`,
    sem mandar pacote. Diz se sai direto pelo Wi-Fi (192.168.0.x), pelo Tailscale
    (100.64.0.0/10) ou pelo PCAPdroid (10.215.173.x).
  - As portas não recebem mais conexão vazia, que a câmera não gosta. A 554 recebe um
    DESCRIBE sem senha: o normal é 401. Se vier outro código, o script mostra a resposta
    inteira. Depois testa a senha salva em `/onvif1` e `/onvif2`, sem mostrá-la.
  - A 5000 recebe um GetSystemDateAndTime e o script mostra o código e o tempo.
  - Testado com câmera falsa: tudo certo, 400 Bad Request, senha errada, portas
    fechadas e IP diferente do salvo. **Não testado no celular nem na câmera real.**
- **`diagnostico.sh` (versão anterior)**: conferência da conexão num comando só, sem
  varrer a rede.
- Em sessões anteriores, e mantido:
  - `liberar_termux.sh` resolve o "signal 9" (o Android matava o Termux).
  - A central fecha o MediaMTX que sobrou antes de ligar o vídeo.

## 5. O que falhou e por quê

- **[FALHA] Acelerar o giro pelo ONVIF.** A câmera anda 1 passo (~4°) por ContinuousMove,
  com ~0,7 s por comando. Velocidade 0,2 não anda. Comandos em rajada se perdem (8 comandos
  viram 2 a 5 passos). RelativeMove é recusado, e não existe GetNodes nem GetStatus. Não dá
  para acelerar por esse caminho.
- **[FALHA] Copiar o comando do app Yoosee (PCAPdroid).** O giro é o pacote UDP
  `c0 10 03 0b` (91 bytes, porta 44122 da câmera), repetido a cada 0,2 s. O conteúdo vai
  **criptografado**: 7 blocos de 8 bytes, um deles muda a cada pacote e todos mudam a cada
  sessão. Repetir o pacote é inviável sem abrir o app.
- **[FALHA] Capturar com o PCAPdroid com o Tailscale ligado.** Dá "A Configuração da VPN
  falhou" por causa da VPN "sempre ativa" do Tailscale. É preciso desligá-la antes.
- **[FALHA] Giro rápido tocando nas setas do Yoosee pelo adb (`toque_yoosee.py`).** O teste
  isolado funcionou ("foi perfeito"), mas **nunca funcionou dentro da central na câmera
  real**. Ele depende da Depuração sem fio, que desliga quando o celular reinicia; da tela
  ligada; e do Yoosee aberto na frente. O usuário desistiu e o código foi retirado.
  - **[FALHA]** Ler os toques com `adb shell getevent` sem `-tt`: a saída ficava presa no
    buffer e nenhum toque aparecia.
  - **[FALHA]** Usar `adb shell -tt` sem `stdin=DEVNULL`: travou o teclado do Termux (o
    Enter parou de funcionar).
  - **[FALHA]** Usar `adb mdns services` logo após ligar o adb: o celular ainda não tinha
    anunciado a porta. Precisa esperar e tentar de novo.
- **[FALHA] Passos manuais com o adb** (`adb pair` e `adb connect` digitados à mão): o
  usuário achou complicado demais. Use o script `liberar_termux.sh`.
- **[FALHA] Procura do Acompanhar comparando imagens de posições diferentes.** A direção
  saía errada. Foi corrigido na época; hoje o Acompanhar não existe mais.
- **[FALHA] `ping 192.168.0.116`** deu "Destination Host Unreachable": a câmera tinha
  mudado para .101 (o roteador entrega os endereços sozinho, por DHCP).
- **[FALHA] Instruções por tentativa para recuperar a conexão.** Foram: religar a Conexão
  NVR, desligar o rastreamento, desligar a VPN e tirar a câmera da tomada. O usuário disse
  que "não estão funcionando", e nenhuma foi confirmada como causa ou solução. O
  `teste_camera.py` deu "Connection refused" várias vezes seguidas. Não se sabe qual ação,
  ou só o tempo, fez as portas voltarem.
- **[FALHA] Achar que a limpeza do código resolveria as portas.** O `teste_camera.py` roda
  sozinho, sem a central, e mesmo assim recebia a recusa. O código não era a causa da porta
  fechada.
- **[FALHA] `ip route get` no Termux** (dentro do `diagnostico.sh`): "Cannot bind netlink
  socket: Permission denied". O Android 13 sem root não deixa. Não serve para ver a rota.
- **[FALHA] "Nenhuma VPN visível" no diagnóstico antigo.** Era falso: o `ip addr` falhava
  calado e o script mostrava "nenhuma visível" mesmo sem conseguir olhar. Corrigido.
- **[FALHA] Conferir a senha com `--reconfigurar` em .101.** A câmera respondeu **400**, e
  não 401. A causa do 400 ainda é desconhecida: ele não indica senha errada.
- **[FALHA] Não fazer:** varrer portas na câmera, porque ela trava. Use sempre `--ip`.

## 6. Próximo passo

O usuário ainda não mandou o resultado da central. Pedir, nesta ordem:

```
cd ~/Will && git pull origin ccr-a027909f-n6cpe9
bash ~/Will/camera/diagnostico.sh
cd ~/Will/camera && python central.py
```

O diagnóstico novo já diz se o vídeo vai abrir com a senha salva e mostra a resposta
inteira se vier 400. Depois, ver os primeiros registros da central:

- **Se aparecer "Motor conectado." e o vídeo vier sem `400 Bad Request`:** está resolvido.
  Em seguida:
  1. Desligar a **Ronda** no painel, porque o rastreamento da câmera está ligado.
  2. Fixar o IP da câmera no roteador. É uma "reserva de DHCP" pelo endereço MAC, que
     aparece no Yoosee > Informações do dispositivo. Assim o IP não muda mais.
  3. Lembrar o usuário de religar a "VPN sempre ativa" do Tailscale e de apagar a captura
     PCAP do Google Drive.
- **Se voltar o `400 Bad Request`:**
  1. Parar a central.
  2. Rodar `python teste_camera.py --ip 192.168.0.101 --sem-foto` e ver a resposta RTSP
     completa (OPTIONS/DESCRIBE) com a senha.
  3. Depois `python central.py --reconfigurar`, com a senha da Conexão NVR, e só seguir se
     aparecer **"Senha certa!"**.
- **Se as portas voltarem a recusar:** anotar a hora e o que aconteceu antes (rastreamento
  ligado, celular reiniciado, queda de luz) e rodar `bash ~/Will/camera/diagnostico.sh`.
