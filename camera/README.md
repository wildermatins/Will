# Câmera das cachorrinhas — teste inicial

Câmera: Yoosee **KAP-S069** (motorizada, Wi-Fi).

Antes de criar o app próprio (sem propaganda, gravando no Google Drive e seguindo
as cachorrinhas), precisamos saber se a câmera libera duas coisas na rede de casa:

| O quê | Para que serve | Como o script testa |
|---|---|---|
| **Vídeo (RTSP)** | ver ao vivo sem o app Yoosee e gravar no Google Drive | porta 554, caminhos `/onvif1` e `/onvif2` |
| **Motor (ONVIF PTZ)** | girar a câmera pelo nosso app e seguir as cachorrinhas | porta 5000 e outras comuns |

O script `teste_camera.py` procura a câmera sozinho, testa as duas coisas, tira uma
foto de teste (se o ffmpeg estiver instalado) e pode girar a câmera um pouquinho para
confirmar que o motor responde. Ele não envia nada para a internet e não grava a sua senha.

## Antes de começar

1. Tenha a **senha da câmera** em mãos. No app Yoosee: engrenagem da câmera →
   **Configurações de segurança** → **Senha de administrador**. O usuário é sempre `admin`.
   Se não lembrar, dá para definir uma nova ali mesmo.
2. Se nas configurações da câmera no Yoosee existir uma opção **NVR** / **ONVIF**,
   deixe **ativada**.
3. O aparelho do teste precisa estar no **mesmo Wi-Fi** da câmera (rede de convidados não serve).

> O tablet Lenovo Yoga Tablet 10 (B8000-F) tem Android 4.4, e o Termux só roda no
> Android 7 ou mais novo. Por isso o teste é feito no **celular** ou num **computador**.

## Rodando no celular Android (Termux)

1. Instale o **Termux** pela F-Droid (https://f-droid.org/packages/com.termux/). Precisa de Android 7 ou mais novo.
2. Abra o Termux e cole, um de cada vez:

   ```sh
   pkg update -y && pkg install -y python ffmpeg
   termux-setup-storage
   ```

   O segundo comando pede permissão de acesso aos arquivos: toque em **Permitir**.
   Assim a foto de teste vai para a pasta **Downloads** do celular.
   (O `ffmpeg` é opcional, só serve para a foto. Se demorar muito para instalar, pode pular.)

3. Baixe e rode o teste:

   ```sh
   curl -LO https://raw.githubusercontent.com/wildermatins/Will/refs/heads/claude/camera-app-improvements-9t8nte/camera/teste_camera.py
   python teste_camera.py
   ```

4. Se a câmera pedir senha, o script pergunta (a senha não aparece enquanto você digita,
   é normal). Se ele perguntar se pode testar o motor, responda `s` e olhe a câmera.
5. Copie todo o texto que apareceu e cole na conversa com o Claude.

## Rodando num computador (Windows, Mac ou Linux)

1. Instale o Python 3 (https://www.python.org/downloads/; no Windows marque
   **"Add Python to PATH"**).
2. Baixe o `teste_camera.py` (link acima) e, no terminal, na pasta onde ele está:

   ```sh
   python teste_camera.py
   ```

## Opções

```
python teste_camera.py --ajuda-senha        # onde achar a senha no app Yoosee
python teste_camera.py --ip 192.168.0.50    # se você já sabe o IP da câmera
python teste_camera.py --rede 192.168.1.0/24
python teste_camera.py --sem-foto
python teste_camera.py --testar-motor       # gira sem perguntar
```

## O que acontece depois

- **Vídeo e motor funcionando:** um aparelho ligado em casa vira a central. Ele grava os trechos com
  movimento, manda para o Google Drive, avisa no celular e controla o motor.
- **Só o vídeo funcionando:** app e gravação no Drive continuam possíveis, e procuramos
  outro jeito de mexer o motor.
- **Nada funcionando:** avaliamos trocar o firmware ou usar uma câmera que já venha
  aberta (por exemplo a Tapo C200/C210).

## Resultado na câmera de casa (v1.6)

| Item | Resultado |
|---|---|
| Firmware | 37.00.14 ("Technology IPC") |
| Opção necessária no Yoosee | **Conexão NVR** ativada, com senha própria |
| Vídeo principal | `rtsp://admin:SENHA@IP:554/onvif1`: H264, 2304x1296, com áudio PCMA |
| Vídeo leve | `rtsp://admin:SENHA@IP:554/onvif2`: H264, 640x360 |
| ONVIF | porta 5000, `/onvif/device_service`; exige senha até para pedir a hora |
| Motor (PTZ) | aceita `ContinuousMove` e `Stop` |
| Cuidados | a câmera trava com verificação de portas (use `--ip`); não responde à busca WS-Discovery; o ffmpeg ainda não conseguiu tirar foto, mas o VLC abre o vídeo |

## Controle remoto do motor

`controle_motor.py` gira a câmera pelo Termux e testa as posições salvas (presets),
que vão ser usadas na ronda automática. Ele precisa do `teste_camera.py` na mesma pasta.

```sh
curl -LO https://raw.githubusercontent.com/wildermatins/Will/refs/heads/claude/camera-app-improvements-9t8nte/camera/controle_motor.py
python controle_motor.py --ip 192.168.0.116
```

Comandos: `d`/`a`/`w`/`s` com segundos opcionais (ex.: `d 5`), `v 0.5` (velocidade),
`salvar caminha`, `ir caminha`, `pontos`, `sair`.

## Central no S20 FE (imagem ao vivo + motor)

A central roda no S20 FE pelo Termux. Ela usa o **MediaMTX** (pacote do Termux) para
mostrar a câmera no navegador por WebRTC, sem propaganda e com som, e tem setas para o motor.

### Instalar (uma vez)

```sh
pkg install -y git mediamtx
git clone -b claude/camera-app-improvements-9t8nte https://github.com/wildermatins/Will.git
```

### Ligar

```sh
cd ~/Will/camera
python central.py
```

Na primeira vez ela pergunta o IP da câmera e a senha da Conexão NVR, confere a senha e
salva tudo em `~/.camera-cachorrinhas/`. Essa pasta só pode ser lida pelo Termux, e
a senha nunca vai para o GitHub. Para trocar: `python central.py --reconfigurar`.

Abra no navegador:
- no próprio S20 FE: `http://localhost:8080`
- em outro aparelho da casa: `http://IP-DO-S20FE:8080` (a central mostra o endereço)

### Atualizar quando houver novidades

```sh
cd ~/Will && git pull
```

### Para a central não ser fechada pelo Android

Configurações → Aplicativos → Termux → Bateria → **Sem restrições**. A central também
pede ao Android para não dormir (`termux-wake-lock`) enquanto estiver ligada.

## Gravação por movimento no Google Drive

Com a central ligada, o S20 FE:

1. analisa o vídeo leve (2 imagens por segundo, bem pequenas) procurando movimento.
   Ignora mudanças de luz (lâmpada, modo noturno) e o giro do próprio motor;
2. guarda os últimos 15 minutos do vídeo HD em pedaços de 10 s (memória curta);
3. quando o movimento termina, junta os pedaços num MP4 (H264 + áudio AAC) que começa
   5 s antes e termina 8 s depois;
4. envia para o Google Drive em `Cachorrinhas/AAAA-MM-DD/` e apaga do Drive os vídeos
   com mais de 14 dias. Se a internet cair, os vídeos esperam no celular.

O painel mostra o quadro **Gravações**, com o movimento atual, os vídeos de hoje,
o estado do Drive e um botão para **pausar** (por exemplo, quando você está em casa).

### Conectar o Google Drive (uma vez)

```sh
pkg install -y rclone
rclone config
```

Responda assim:

| Pergunta | Resposta |
|---|---|
| `n) New remote` | `n` |
| `name>` | `drive` |
| `Storage>` | `drive` |
| `client_id>` e `client_secret>` | só Enter |
| `scope>` | `drive.file` (o rclone só enxerga os arquivos que ele mesmo criar) |
| `service_account_file>` | só Enter |
| `Edit advanced config?` | `n` |
| `Continue using the shared client_id anyway?` | `y` (veja a nota abaixo) |
| `Use web browser to automatically authenticate?` | `y` |

Aparece um link `http://127.0.0.1:53682/auth?...`. Segure o dedo sobre ele no Termux,
copie, abra no Chrome do S20 FE, entre na sua conta Google e toque em **Permitir**.
Volte ao Termux, responda `n` para *Shared Drive*, `y` para salvar e `q` para sair.
Depois reinicie a central (Volume para baixo + C e `python central.py`).

> **Nota sobre a chave compartilhada:** o rclone avisa que a chave compartilhada do Google
> Drive (`client_id`) vai parar de funcionar durante 2026. Por enquanto usamos ela; quando
> o Google recusar, o painel mostra "Google recusou o acesso" e os vídeos ficam guardados
> no celular (até 2 GB) até criarmos uma chave própria
> (https://rclone.org/drive/#making-your-own-client-id) e refazermos o `rclone config`.

### Ajustes

As opções ficam em `~/.camera-cachorrinhas/config.json`, numa seção `"gravacao"`
(ex.: `"dias_no_drive": 30`, `"fracao_minima": 0.005` para ficar mais sensível).
A lista completa está no começo de `gravador.py`. Para rodar sem gravar:
`python central.py --sem-gravacao`.

## Ver de fora de casa (Tailscale)

O Tailscale cria uma rede particular entre os seus aparelhos: o celular enxerga o S20 FE
de qualquer lugar, sem abrir portas no roteador, e ninguém de fora consegue entrar.

1. **No S20 FE:** instale o **Tailscale** pela Play Store, abra, entre com a sua conta
   (ex.: Google) e permita a conexão VPN.
   - Configurações → Conexões → Mais configurações de conexão → VPN → engrenagem do
     Tailscale → ative **VPN sempre ativa**.
   - Configurações → Aplicativos → Tailscale → Bateria → **Sem restrições**.
2. **No seu celular:** instale o Tailscale e entre com a **mesma conta**.
3. Reinicie a central. Ela mostra o endereço de fora de casa, algo como
   `http://100.x.y.z:8080`. Salve esse endereço nos favoritos do celular.

A central descobre o IP do Tailscale ao ligar. Se o Tailscale foi ligado depois da
central, reinicie a central.

## Chave própria do Google Drive (substitui a chave compartilhada do rclone)

A chave compartilhada do rclone vai deixar de funcionar durante 2026. A chave própria é
gratuita. Para ela **não expirar a cada 7 dias**, o app precisa estar **publicado**, e o
Google só deixa publicar com uma página inicial e uma política de privacidade. Essas duas
páginas estão na pasta `docs/` deste repositório e são servidas pelo GitHub Pages.

1. **GitHub Pages:** repositório → Settings → Pages → *Deploy from a branch* → branch
   `claude/camera-app-improvements-9t8nte`, pasta `/docs` → Save. As páginas ficam em
   `https://wildermatins.github.io/Will/` e `https://wildermatins.github.io/Will/privacidade.html`.
2. **Google Cloud** (https://console.cloud.google.com/):
   - criar um projeto (ex.: `camera-cachorrinhas`);
   - *APIs e serviços → Biblioteca*: ativar a **Google Drive API**;
   - *Google Auth Platform*: começar e escolher o público **Externo**;
   - *Branding*: página inicial e política de privacidade (endereços acima) e o domínio
     autorizado `wildermatins.github.io`;
   - *Acesso a dados*: adicionar só o escopo `.../auth/drive.file`;
   - *Público*: **Publicar app**;
   - *Clientes*: criar um cliente do tipo **App para computador** e copiar o ID e a chave secreta.
3. **rclone** no Termux: `rclone config` → `e` (editar) → `drive` → colar o `client_id` e o
   `client_secret` → `scope` = `drive.file` → refazer a autorização no navegador. O Google
   mostra o aviso "app não verificado": toque em *Avançado* e depois em *Acessar*.

### Colocar a chave própria no rclone (S20 FE)

Baixe o `client_secret_....json` do Google Cloud para a pasta Downloads do S20 FE e rode:

```sh
cd ~/Will && git pull
python camera/configurar_drive.py
```

O script coloca o client ID e o client secret no remoto `drive` do rclone e refaz a
autorização no navegador. Ele também renomeia a pasta antiga do Drive para
"Cachorrinhas (chave antiga)": com a permissão `drive.file`, a chave nova não enxerga os
arquivos criados pela chave anterior. Por fim, oferece apagar o JSON do celular.

## Avisos no celular (opcional, começam desligados)

A central pode mandar notificações pelo app gratuito **ntfy** (Play Store/App Store), sem
cadastro. No painel, o quadro **Avisos no celular** tem um botão para ligar e desligar
e três tipos, cada um com a sua caixinha:

- **Movimento:** no máximo um aviso a cada 30 minutos;
- **Muito tempo sem movimento:** 4 h parado, só das 7h às 22h (não avisa de madrugada);
- **Problemas na central:** câmera sem imagem ou Drive parado por mais de 10 minutos
  (e um aviso quando volta ao normal).

Os avisos são só texto (nenhuma imagem sai de casa). Tocar num aviso abre o painel
pelo Tailscale. Para receber: no app ntfy, toque em **+** e digite o tópico que aparece no
painel em "Como receber no celular". O tópico funciona como uma senha: não compartilhe.
Os tempos e horários ficam em `~/.camera-cachorrinhas/config.json`, seção `"avisos"`.

## IA: reconhecer as cachorrinhas

Com a IA ligada, cada movimento é analisado pelo **YOLOX-Nano** (licença Apache-2.0,
3,6 MB, baixado na primeira vez e conferido pelo SHA-256). Ele roda no próprio S20 FE,
uma imagem por segundo só enquanto há movimento.

- Os vídeos ganham o final `_cachorro` ou `_movimento` no nome.
- O painel mostra quando as cachorrinhas foram vistas e quantos vídeos tiveram cachorro.
- Opção no painel: **enviar ao Drive só vídeos com cachorro** (os outros são descartados).
- Os avisos de movimento (se ligados) viram "Cachorrinha apareceu".

Instalar (uma vez): `pkg install -y python-numpy python-onnxruntime` e reiniciar a central.
Ajustes em `config.json`, seção `"ia"`: `"ativa"` e `"limiar"` (0,35; menor = mais sensível).

## Ronda horizontal

A ronda vem ligada e é **bem espaçada**: a cada 3 horas, só das 8h às 21h, só com a
gravação ligada e só se nada se mexeu nos últimos 15 minutos. Na primeira vez, ela se
**calibra sozinha**: gira até as duas pontas para contar os passos e volta. Depois, cada
ronda vai até a ponta esquerda, percorre tudo parando 6 s a cada 10 passos e volta ao
**ponto padrão**. Se a IA vir as cachorrinhas, a melhor foto vai para o Drive (`..._ronda_cachorro.jpg`).

No painel, o quadro **Ronda** liga e desliga, faz uma ronda na hora e leva a câmera ao
ponto padrão. Em **Marcar o trecho e o ponto padrão**, com as setas do painel você marca o
**início** e o **fim** da área que interessa (para a ronda não ficar olhando a parede) e o
**ponto padrão**. A ronda vai direto ao início do trecho e só para e olha dentro dele.
Uma vez por dia, às 4h, a câmera gira até a ponta e volta ao ponto padrão, para a contagem
de passos não acumular erro (também há o botão "Acertar contagem agora"). Ela anda o giro
inteiro até a ponta, então acerta mesmo se a câmera foi desligada da tomada ou girada pelo app
Yoosee. Ajustes em `config.json`, seção `"ronda"`:
`"intervalo_horas"`, `"hora_inicio"`, `"hora_fim"`, `"minutos_sem_movimento"`,
`"passos_por_parada"`, `"segundos_por_parada"`.

## Vídeos no painel

O S20 FE guarda uma cópia dos vídeos e fotos dos **últimos 3 dias** (até 5 GB) em
`~/.camera-cachorrinhas/arquivo/`, usando link físico, sem ocupar o espaço em dobro.
O quadro **Vídeos gravados** do painel lista tudo por dia, com filtro "🐶 Cachorro",
e toca o vídeo ali mesmo. Os mais antigos ficam só no Google Drive.
Ajustes em `config.json`, seção `"gravacao"`: `"dias_no_celular"` e `"limite_celular_mb"`.

## Dar acesso a outra pessoa

Pelo Tailscale, compartilhe **só o S20 FE**: em https://login.tailscale.com/admin/machines,
nos **⋯** do S20 FE escolha **Share…** e mande o convite. A pessoa instala o Tailscale com a
conta dela, aceita e abre `http://IP-TAILSCALE-DO-S20FE:8080`. Ela vê o painel inteiro
(imagem, motor, vídeos e ajustes), mas não vê os outros aparelhos da sua rede. Em casa, no
mesmo Wi-Fi, também funciona pelo IP local do S20 FE.

## Pessoas e acompanhar (Parte B)

A IA também reconhece **pessoas**. Os vídeos ganham `_cachorro`, `_pessoa` ou
`_cachorro_pessoa`, o painel mostra quando cada um foi visto e o quadro de vídeos tem
filtros 🐶 e 🧑. Nos avisos há o tipo **Pessoa na sala**, desligado de início.

O quadro **Acompanhar** liga e desliga a câmera seguindo **cachorros, pessoas ou ambos**
(cachorro tem prioridade). Quando a IA vê o alvo fora do centro, a câmera gira até 4 passos
na direção dele, espera a imagem nova e confere de novo. Ela segue em saltos, nunca sai do
trecho da ronda e não volta ao ponto padrão enquanto estiver vendo o alvo. Quando você
usa as setas do painel, ela pausa por 2 minutos.

**Quando sair da imagem → Continuar procurando** (ligado de início): se o alvo sai da
imagem mais rápido do que o motor consegue acompanhar, a câmera continua girando para o lado
em que ele foi (pela borda por onde saiu ou pela direção em que andava), conferindo a IA a
cada 2 passos, até reencontrá-lo ou chegar ao fim do trecho da ronda. Ela só começa a
procurar depois de 2 imagens seguidas sem o alvo e não procura de novo até rever o alvo.
Apertar uma seta interrompe a procura. Logo depois de ver o alvo, a IA olha 2 a 3 vezes por
segundo, para não perdê-lo. No Termux aparecem linhas como
`[acompanhar] cachorro saiu da imagem: procurando →` e `reencontrou cachorro depois de 8 passos →`.

Ajustes em `config.json`, seção `"seguir"`:
- `"passos_por_largura"`: quantos passos andam uma largura de imagem; o padrão é 1/4 do giro;
- `"zona_morta"`;
- `"seguir_vertical"`;
- `"inverter_horizontal"`;
- `"procurar"` (true/false), `"passos_por_conferida"` (2), `"segundos_procura_max"` (60).

## Bateria do S20 FE e ligar sozinha

**Bateria no painel e avisos.** Instale o app **Termux:API** pela F-Droid (da mesma origem
do Termux) e rode `pkg install -y termux-api`. O painel passa a mostrar a bateria no topo
(🔋 72% ⚡). Com os avisos e a opção "Problemas na central" ligados, chega um aviso quando o
celular fica 10 minutos **sem carregar**, quando a bateria passa de 25% para baixo ou quando
a bateria passa de 45 °C.

**Dicas para celular ligado 24 h:** ative **Proteger bateria** (carga até 85%), desligue o
**carregamento sem fio rápido** (esquenta menos e a Samsung não pausa a carga), tire a capinha
e deixe o celular ventilado. Se a base de indução "dorme" depois de encher, ligue-a numa tomada
inteligente para poder desligar e religar de longe.

**Ligar a central quando o celular liga.** Instale o app **Termux:Boot** pela F-Droid, abra-o
uma vez e rode:

```sh
mkdir -p ~/.termux/boot
cp ~/Will/camera/iniciar_no_boot.sh ~/.termux/boot/
chmod +x ~/.termux/boot/iniciar_no_boot.sh
```

O que ela escreve vai para `~/central.log` (`tail -f ~/central.log` para acompanhar). Se
você tentar abrir a central de novo com ela já rodando, ela avisa em vez de abrir outra.

## Cartão SD da câmera

O cartão é a **gravação reserva**: a câmera grava nele sozinha, mesmo se o S20 FE desligar.
No Yoosee, deixe a câmera em **gravação contínua** (em loop). As gravações do cartão
geralmente só abrem pelo app Yoosee ou lendo o cartão no computador. Para saber se a sua
câmera também as libera por ONVIF (Profile G), o que permitiria a central buscar no cartão
os trechos que perdeu, rode:

```sh
python teste_camera.py --ip 192.168.0.116 --servicos --sem-foto
```

## Volta automática ao ponto padrão

Se a câmera ficar **3 minutos parada fora do ponto padrão**, ela volta para ele e desfaz a
inclinação. Vale para qualquer motivo: as setas do painel, o Acompanhar, etc. A exceção é
quando o **Acompanhar** está ligado e viu o alvo nesses 3 minutos: aí ela fica, para não
perder a cachorrinha. Ajuste em `config.json`, seção `"ronda"`: `"minutos_para_voltar"`
(0 = nunca volta sozinha).

## Quadrados da IA na imagem

Com o painel aberto, a IA desenha um **quadrado verde** em cada pessoa e um **laranja** em cada
cachorro, com a confiança (ex.: "pessoa 87%"). Enquanto o painel está aberto, a IA olha a
imagem 2 vezes por segundo, mesmo sem movimento. Com o painel fechado, ela só analisa
quando há movimento. O quadrado chega com 1 a 2 segundos de atraso em relação ao vídeo.
Para desligar, use **Quadrados: Não** no painel; a escolha fica salva no navegador.

## Motor mais rápido

- **Segurar a seta:** no painel, segurar uma seta faz a câmera girar até você soltar, como no
  app Yoosee. Um toque rápido continua dando poucos passos.
- **Testar velocidade do motor:** fica no quadro Ronda → "Marcar o trecho e o ponto
  padrão". A câmera gira um pouco com comandos cada vez mais rápidos (0,5 s, 0,3 s, 0,2 s e
  0,12 s) e também no modo contínuo, e mede pela imagem quanto andou em cada caso. Ela fica
  com o mais rápido que ainda anda um passo inteiro por comando, para a contagem da ronda
  continuar certa. Se o giro contínuo for bem mais rápido, "segurar a seta" passa a usá-lo.
  O resultado vale para o painel, a ronda e o Acompanhar. Faça o teste de dia, com a sala
  clara.

### Procurar um jeito mais rápido (teste sem mexer no software da câmera)

`testar_motor_rapido.py` mede quanto da demora de cada comando é nossa (senha pedida
de novo e conexão nova a cada comando) e testa se um comando só consegue andar vários
passos (contínuo mais longo, RelativeMove, AbsoluteMove). Pare a central antes e fique
olhando para a câmera: ela gira um pouco e o programa pergunta o que você viu.

```
pkill -f central.py
cd ~/Will && git pull
cd camera && python testar_motor_rapido.py
cat ~/.camera-cachorrinhas/teste_motor_rapido.txt
```

Use `--sem-mexer` para fazer só a parte em que a câmera fica parada.

### Copiar o comando do app Yoosee (que gira mais rápido)

O app Yoosee não usa ONVIF: fala com a câmera numa "língua" própria. Para descobrir qual
comando ele manda ao segurar a seta, grave a conversa do app com o **PCAPdroid** (Play
Store, sem root) no formato PCAP e analise no Termux. O arquivo fica só no celular:

```
termux-setup-storage          # só na primeira vez
cd ~/Will/camera && python analisar_captura.py ~/storage/downloads/NOME_DO_ARQUIVO.pcap
```

O programa lista as conversas do app (marca a que vai direto para a câmera) e mostra os
tipos de pacote que o app mandou e em que segundos. `--fluxo N` detalha outra conversa
da lista. Tudo fica também em `~/.camera-cachorrinhas/captura_detalhada.txt`.

## Reiniciar a câmera

O quadro **Câmera** do painel mostra quanto o motor demora para responder cada comando
(**Motor responde em**) e tem o botão **Reiniciar câmera**. Um reinício leva uns 5 minutos:

1. a câmera vai ao ponto padrão e a central guarda uma imagem dela;
2. a central mede o motor e pede o reinício pela rede (ONVIF);
3. a imagem some por 1 a 2 minutos; ao ligar, a câmera gira sozinha para se calibrar;
4. quando a imagem volta e para de mexer, a central compara com a imagem guardada. Se a câmera
   voltou para o mesmo lugar, pronto. Se não, ela gira até a ponta (acerta a contagem), volta ao
   ponto padrão e acerta a inclinação comparando as duas imagens;
5. no fim aparece quanto o motor demorava **antes** e quanto demora **depois**.

Durante o reinício as setas, a ronda e o Acompanhar esperam, e o giro da câmera não vira vídeo.
Se a câmera não aceitar o pedido pela rede, o painel avisa: tire-a da tomada por 10 segundos,
ligue de novo, espere 2 minutos e use **Acertar contagem agora** (no quadro Ronda).

**Reiniciar sozinha às 3h:** Nunca (padrão), Todo dia ou Domingo. Fica antes do acerto das 4h e
não reinicia enquanto está gravando um movimento. O registro mostra linhas `[câmera]` com os
tempos de antes e depois de cada reinício. Ajustes em `config.json`, seção `"reinicio"`:
`"hora"` e `"dia_semana"` (0 = segunda … 6 = domingo).
