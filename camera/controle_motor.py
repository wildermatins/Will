#!/usr/bin/env python3
"""
Controle remoto do motor da câmera Yoosee pelo Termux (ONVIF PTZ).

Serve para entender como o motor se comporta (quanto gira por segundo, se aceita
posições salvas) antes de montarmos a ronda e o rastreamento automáticos.

Precisa do teste_camera.py na mesma pasta.

Uso:
    python controle_motor.py --ip 192.168.0.116
"""

import argparse
import collections
import statistics
import threading
import getpass
import math
import sys
import time

from teste_camera import _escapar_xml, achar_todos, testar_onvif, texto_de

AJUDA = """
Comandos (digite e aperte Enter):
  d [seg]       gira para a DIREITA   (ex.: d   ou   d 5)
  a [seg]       gira para a ESQUERDA
  w [seg]       inclina para CIMA
  s [seg]       inclina para BAIXO
  cd [seg]      gira CONTÍNUO para a direita, com um só comando (ex.: cd 3)
  ca [seg]      gira CONTÍNUO para a esquerda
  v <número>    muda a velocidade (agora: {vel}; o padrão ONVIF vai até 1)
  info          mostra as velocidades que a câmera aceita
  salvar <nome> salva a posição atual (ex.: salvar caminha)
  ir <nome>     volta para uma posição salva
  pontos        lista as posições salvas na câmera
  ajuda         mostra esta lista
  sair          termina
Sem número, o movimento dura {seg} segundo(s).
"""

DIRECOES = {"d": (1, 0), "a": (-1, 0), "w": (0, 1), "s": (0, -1)}


class Motor:
    def __init__(self, cam, url_ptz, perfil):
        self.cam = cam
        self.url = url_ptz
        self.perfil = _escapar_xml(perfil or "")
        self.velocidade = 1.0
        self.rajada = False   # True: manda os comandos sem esperar a resposta do anterior
        self.tempos = collections.deque(maxlen=40)  # quanto a câmera demorou nos últimos comandos

    def _chamar(self, corpo):
        inicio = time.time()
        resposta = self.cam.chamar(corpo, self.url)
        if resposta is not None:
            self.tempos.append(time.time() - inicio)
        return resposta

    def resposta_recente(self):
        """Tempo típico (mediana) que a câmera levou para responder os últimos comandos do motor."""
        tempos = list(self.tempos)
        return statistics.median(tempos) if tempos else None

    def esquecer_tempos(self):
        self.tempos.clear()

    def responde(self):
        """A câmera está ligada e aceitando a senha? (pergunta a hora, que não mexe em nada)"""
        return self.cam.chamar("<tds:GetSystemDateAndTime/>") is not None

    def reiniciar_camera(self):
        """Pede à câmera para reiniciar (ONVIF SystemReboot). Devolve True se ela respondeu que sim.
        Algumas câmeras desligam antes de responder: quem chama deve conferir se ela caiu mesmo."""
        return self.cam.chamar("<tds:SystemReboot/>") is not None

    def trocar_conexao(self, cam, url_ptz, perfil):
        """Depois de a câmera reiniciar: usa a conexão ONVIF nova sem trocar o objeto Motor."""
        self.cam = cam
        self.url = url_ptz
        self.perfil = _escapar_xml(perfil or "")

    def _comando(self, dx, dy, limite):
        x, y = dx * self.velocidade, dy * self.velocidade
        return (f"<tptz:ContinuousMove><tptz:ProfileToken>{self.perfil}</tptz:ProfileToken>"
                f'<tptz:Velocity><tt:PanTilt x="{x:.2f}" y="{y:.2f}"/></tptz:Velocity>'
                f"<tptz:Timeout>PT{limite}S</tptz:Timeout></tptz:ContinuousMove>")

    def passos(self, dx, dy, quantidade, intervalo=0.5):
        """Manda 'quantidade' comandos de movimento (esta câmera anda um passo por
        comando) e depois para. Retorna quantos a câmera aceitou."""
        if self.rajada:
            return self.passos_em_rajada(dx, dy, quantidade, intervalo)
        comando = self._comando(dx, dy, limite=1)
        aceitos = 0
        for _ in range(quantidade):
            inicio = time.time()
            if self._chamar(comando) is not None:
                aceitos += 1
            time.sleep(max(0.0, intervalo - (time.time() - inicio)))  # um comando a cada 'intervalo'
        self.parar()
        return aceitos

    def passos_em_rajada(self, dx, dy, quantidade, intervalo):
        """Manda os comandos um atrás do outro, sem esperar a câmera responder o anterior
        (ela demora para responder). Espera todas as respostas antes de parar."""
        comando = self._comando(dx, dy, limite=1)
        respostas = []

        def enviar():
            respostas.append(self._chamar(comando) is not None)

        fios = []
        for _ in range(quantidade):
            fio = threading.Thread(target=enviar, daemon=True)
            fio.start()
            fios.append(fio)
            time.sleep(intervalo)
        for fio in fios:
            fio.join(timeout=10)
        self.parar()
        return sum(respostas)

    def tempo_de_resposta(self, vezes=3):
        """Quanto a câmera demora para responder um comando do motor (segundos)."""
        inicio = time.time()
        for _ in range(vezes):
            self.parar()
        return (time.time() - inicio) / vezes

    def continuo(self, dx, dy, segundos):
        """Um único comando de girar (sem repetir) e Stop depois de 'segundos'."""
        limite = max(2, math.ceil(segundos) + 2)
        aceitou = self._chamar(self._comando(dx, dy, limite=limite)) is not None
        time.sleep(segundos)
        self.parar()
        return aceitou

    def mover(self, dx, dy, segundos):
        """Repete o comando a cada meio segundo: funciona tanto em câmeras que giram
        enquanto o comando dura quanto nas que dão um 'passo' por comando."""
        comando = self._comando(dx, dy, limite=max(1, math.ceil(segundos) + 1))
        fim = time.time() + segundos
        aceitos = 0
        while True:
            if self._chamar(comando) is not None:
                aceitos += 1
            restante = fim - time.time()
            if restante <= 0:
                break
            time.sleep(min(0.5, restante))
        self.parar()
        return aceitos

    def um_passo(self, dx, dy):
        """Um comando de movimento, sem parar depois (para segurar a seta)."""
        return self._chamar(self._comando(dx, dy, limite=1)) is not None

    def comecar_continuo(self, dx, dy, limite=10):
        """Começa a girar sem parar (até 'limite' segundos ou até parar())."""
        return self._chamar(self._comando(dx, dy, limite=limite)) is not None

    def info(self):
        """Faixas de velocidade e tipos de movimento que a câmera diz aceitar (ONVIF GetNodes)."""
        raiz = self._chamar("<tptz:GetNodes/>")
        if raiz is None:
            return ["A câmera não respondeu ao pedido de informações do motor."]
        linhas = []
        for el in raiz.iter():
            nome = el.tag.rsplit("}", 1)[-1]
            if nome.endswith(("Space", "Speed")) and len(el):
                uri = (texto_de(el, "URI") or "").rsplit("/", 1)[-1]
                faixas = []
                for eixo in ("XRange", "YRange"):
                    faixa = achar_todos(el, eixo)
                    if faixa:
                        faixas.append(f"{eixo[0]}: {texto_de(faixa[0], 'Min')} a {texto_de(faixa[0], 'Max')}")
                linhas.append(f"{nome}: {uri} {' | '.join(faixas)}".strip())
        return linhas or ["A câmera respondeu, mas sem faixas de velocidade."]

    def parar(self):
        self._chamar(f"<tptz:Stop><tptz:ProfileToken>{self.perfil}</tptz:ProfileToken>"
                     "<tptz:PanTilt>true</tptz:PanTilt><tptz:Zoom>true</tptz:Zoom></tptz:Stop>")

    def pontos(self):
        raiz = self._chamar(f"<tptz:GetPresets><tptz:ProfileToken>{self.perfil}"
                            "</tptz:ProfileToken></tptz:GetPresets>")
        if raiz is None:
            return None
        return [(p.get("token"), texto_de(p, "Name") or "") for p in achar_todos(raiz, "Preset")]

    def salvar(self, nome):
        raiz = self._chamar(f"<tptz:SetPreset><tptz:ProfileToken>{self.perfil}</tptz:ProfileToken>"
                            f"<tptz:PresetName>{_escapar_xml(nome)}</tptz:PresetName></tptz:SetPreset>")
        return None if raiz is None else (texto_de(raiz, "PresetToken") or "?")

    def ir(self, token):
        raiz = self._chamar(f"<tptz:GotoPreset><tptz:ProfileToken>{self.perfil}</tptz:ProfileToken>"
                            f"<tptz:PresetToken>{_escapar_xml(token)}</tptz:PresetToken></tptz:GotoPreset>")
        return raiz is not None


def main():
    parser = argparse.ArgumentParser(description="Controle remoto do motor da câmera (ONVIF PTZ).")
    parser.add_argument("--ip", required=True, help="IP da câmera, ex.: 192.168.0.116")
    parser.add_argument("--usuario", default="admin")
    parser.add_argument("--segundos", type=float, default=1.0, help="duração padrão de cada movimento")
    args = parser.parse_args()

    print("Controle do motor da câmera")
    print("Digite a senha da 'Conexão NVR' (as letras não aparecem enquanto você digita).")
    try:
        senha = getpass.getpass("Senha: ")
    except (EOFError, KeyboardInterrupt):
        return 1

    print("Conectando...")
    onvif = testar_onvif(args.ip, [554, 5000], [], args.usuario, [(senha, "digitada")],
                         permitir_senha=True)
    cam = onvif.get("_cam")
    if cam is None or not onvif["ptz"]:
        print("Não consegui falar com o motor. Confira o IP, a senha e se a Conexão NVR está ativada.")
        return 2
    motor = Motor(cam, onvif["url_ptz"], onvif["perfil_ptz"])
    print(f"Conectado: {onvif['fabricante'] or ''} {onvif['modelo'] or ''}".strip())
    print(AJUDA.format(vel=motor.velocidade, seg=args.segundos))

    nomes = {}  # nome -> token das posições salvas nesta sessão ou lidas da câmera
    while True:
        try:
            linha = input("motor> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not linha:
            continue
        partes = linha.split(maxsplit=1)
        cmd, resto = partes[0].lower(), (partes[1].strip() if len(partes) > 1 else "")

        if cmd in DIRECOES:
            try:
                segundos = float(resto.replace(",", ".")) if resto else args.segundos
            except ValueError:
                print("  Use um número de segundos, ex.: d 3")
                continue
            segundos = max(0.2, min(segundos, 60))
            inicio = time.time()
            aceitos = motor.mover(*DIRECOES[cmd], segundos)
            if aceitos:
                print(f"  Movimento enviado ({aceitos} comando(s) em {time.time() - inicio:.1f}s).")
            else:
                print("  A câmera recusou o movimento.")
        elif cmd in ("cd", "ca"):
            try:
                segundos = float(resto.replace(",", ".")) if resto else 2.0
            except ValueError:
                print("  Use um número de segundos, ex.: cd 3")
                continue
            segundos = max(0.3, min(segundos, 20))
            inicio = time.time()
            ok = motor.continuo(1 if cmd == "cd" else -1, 0, segundos)
            print(f"  Giro contínuo {'enviado' if ok else 'RECUSADO pela câmera'} ({time.time() - inicio:.1f}s)."
                  " Compare com o app Yoosee: foi contínuo e rápido, ou aos trancos?")
        elif cmd == "v":
            try:
                motor.velocidade = max(0.05, min(100.0, float(resto.replace(",", "."))))
                print(f"  Velocidade: {motor.velocidade}"
                      + ("  (acima de 1: só funciona se o 'info' mostrar uma faixa maior)" if motor.velocidade > 1 else ""))
            except ValueError:
                print("  Use um número, ex.: v 0.5")
        elif cmd == "info":
            for linha in motor.info():
                print(f"  {linha}")
        elif cmd == "pontos":
            lista = motor.pontos()
            if lista is None:
                print("  A câmera não respondeu ao pedido de posições salvas.")
            elif not lista:
                print("  Nenhuma posição salva ainda.")
            else:
                for token, nome in lista:
                    nomes.setdefault(nome or token, token)
                    print(f"  - {nome or '(sem nome)'} (código {token})")
        elif cmd == "salvar":
            if not resto:
                print("  Diga um nome, ex.: salvar caminha")
                continue
            token = motor.salvar(resto)
            if token is None:
                print("  A câmera não aceitou salvar a posição.")
            else:
                nomes[resto] = token
                print(f"  Posição '{resto}' salva (código {token}).")
        elif cmd == "ir":
            token = nomes.get(resto, resto)
            if not token:
                print("  Diga o nome, ex.: ir caminha")
            elif motor.ir(token):
                print(f"  Indo para '{resto}'...")
            else:
                print("  A câmera não aceitou ir para essa posição. Use 'pontos' para ver os nomes.")
        elif cmd in ("ajuda", "?"):
            print(AJUDA.format(vel=motor.velocidade, seg=args.segundos))
        elif cmd in ("sair", "q"):
            break
        else:
            print("  Comando desconhecido. Digite 'ajuda'.")
    motor.parar()
    print("Até mais!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
