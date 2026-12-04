#!/usr/bin/env python3
"""
Procura um jeito mais rápido de girar a câmera, sem mexer no software interno dela.

Hoje cada comando do motor anda um passinho (~4°) e a câmera demora ~0,7 s para
responder. Este teste descobre:
  1. se parte dessa demora é nossa (senha pedida de novo a cada comando,
     conexão nova a cada comando) e quanto se ganha mantendo a conexão aberta;
  2. que tipos de movimento a câmera diz aceitar (GetNodes);
  3. se ela informa a posição (GetStatus);
  4. se um comando só consegue andar vários passos (movimento contínuo mais
     longo, RelativeMove, AbsoluteMove).

Antes de rodar, pare a central (a câmera só atende um comando por vez):
    pkill -f central.py
Fique olhando para a câmera: em alguns testes ela vai girar e o programa
pergunta o que você viu. No fim ela volta para perto de onde estava.

Uso:
    python testar_motor_rapido.py
O resultado fica em ~/.camera-cachorrinhas/teste_motor_rapido.txt
"""

import argparse
import http.client
import json
import os
import statistics
import sys
import time
import urllib.parse

from teste_camera import (_autorizacao, _eh_falha, _escapar_xml, _ler_desafio, achar,
                          achar_todos, montar_envelope, testar_onvif, texto_de)
import teste_camera

PASTA = os.path.expanduser("~/.camera-cachorrinhas")
ARQ_CONFIG = os.path.join(PASTA, "config.json")
ARQ_RESULTADO = os.path.join(PASTA, "teste_motor_rapido.txt")
REPETICOES = 5

LINHAS = []


def registrar(texto=""):
    print(f"[motor] {texto}" if texto else "")
    LINHAS.append(texto)


def seg(s):
    return f"{s:.2f} s".replace(".", ",")


def perguntar(texto, opcoes):
    """opcoes: {"1": "descrição", ...}. Devolve a chave escolhida."""
    print()
    print(texto)
    for chave, desc in opcoes.items():
        print(f"   {chave}) {desc}")
    while True:
        try:
            resp = input("Sua resposta: ").strip().lower()
        except EOFError:
            resp = "?"
        if resp in opcoes:
            return resp
        if resp == "?":
            return next(iter(opcoes))
        print("Digite só o número de uma das opções.")


class ConexaoAberta:
    """Fala com a câmera usando UMA conexão HTTP que fica aberta, e guarda o pedido
    de senha (digest) para não precisar de uma ida e volta a mais em cada comando."""

    def __init__(self, url, usuario, senha, diferenca_relogio=0.0, senha_no_comando=True):
        partes = urllib.parse.urlsplit(url)
        self.host, self.porta = partes.hostname, partes.port or 80
        self.caminho = partes.path or "/"
        self.usuario, self.senha = usuario, senha
        # Esta câmera aceita comandos sem a senha dentro do envelope (WS-Security):
        # nesse caso o envelope vai sem ela; a senha só é usada se a câmera pedir (HTTP 401).
        self.senha_no_comando = senha_no_comando
        self.diferenca_relogio = diferenca_relogio
        self.desafios = None
        self.conexao = None
        self.idas = 0               # quantos pedidos HTTP foram feitos (inclui os 401)
        self.reconexoes = 0

    def _conectar(self):
        if self.conexao is None:
            self.conexao = http.client.HTTPConnection(self.host, self.porta, timeout=teste_camera.TIMEOUT_ONVIF)
            self.reconexoes += 1

    def _envelope(self, corpo):
        if not self.senha_no_comando:
            return montar_envelope(corpo)
        return montar_envelope(corpo, self.usuario, self.senha, self.diferenca_relogio)

    def _post(self, dados, autorizacao):
        cabecalhos = {"Content-Type": "application/soap+xml; charset=utf-8", "Connection": "keep-alive"}
        if autorizacao:
            cabecalhos["Authorization"] = autorizacao
        for tentativa in range(2):
            self._conectar()
            try:
                self.idas += 1
                self.conexao.request("POST", self.caminho, body=dados, headers=cabecalhos)
                r = self.conexao.getresponse()
                corpo = r.read()
                if (r.getheader("Connection") or "").lower() == "close":
                    self.conexao.close()
                    self.conexao = None
                return r.status, r.getheader("WWW-Authenticate"), corpo
            except (OSError, http.client.HTTPException):
                if self.conexao:
                    self.conexao.close()
                self.conexao = None
                if tentativa:
                    return None, None, b""
        return None, None, b""

    def chamar(self, corpo):
        """Devolve (raiz XML ou None, segundos)."""
        inicio = time.time()
        dados = self._envelope(corpo)
        autorizacao = (_autorizacao(self.desafios, "POST", self.caminho, self.usuario, self.senha)
                       if self.desafios else None)
        status, desafio, resposta = self._post(dados, autorizacao)
        if status == 401 and desafio:
            self.desafios = [_ler_desafio(desafio)]
            autorizacao = _autorizacao(self.desafios, "POST", self.caminho, self.usuario, self.senha)
            status, _, resposta = self._post(dados, autorizacao)
        try:
            raiz = teste_camera.ET.fromstring(resposta) if resposta else None
        except teste_camera.ET.ParseError:
            raiz = None
        if _eh_falha(status, raiz):
            raiz = None
        return raiz, time.time() - inicio

    def fechar(self):
        if self.conexao:
            self.conexao.close()


def pede_senha_http(url):
    """A câmera pede senha HTTP (digest) antes de aceitar o comando? Isso custa uma ida e volta."""
    partes = urllib.parse.urlsplit(url)
    c = http.client.HTTPConnection(partes.hostname, partes.port or 80, timeout=teste_camera.TIMEOUT_ONVIF)
    try:
        c.request("POST", partes.path or "/", body=b"<x/>",
                  headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        r = c.getresponse()
        r.read()
        return r.status == 401 and bool(r.getheader("WWW-Authenticate"))
    except (OSError, http.client.HTTPException):
        return None
    finally:
        c.close()


class Testes:
    def __init__(self, cam, url_ptz, perfil, senha):
        self.cam = cam
        self.url = url_ptz
        self.perfil = _escapar_xml(perfil or "")
        self.aberta = ConexaoAberta(url_ptz, cam.usuario, cam.senha or senha, cam.diferenca_relogio,
                                    senha_no_comando=cam.senha is not None)
        self.tem_posicao = False

    # ---- comandos ----
    def parar(self):
        return (f"<tptz:Stop><tptz:ProfileToken>{self.perfil}</tptz:ProfileToken>"
                "<tptz:PanTilt>true</tptz:PanTilt><tptz:Zoom>true</tptz:Zoom></tptz:Stop>")

    def continuo(self, x, y=0.0, segundos=1):
        return (f"<tptz:ContinuousMove><tptz:ProfileToken>{self.perfil}</tptz:ProfileToken>"
                f'<tptz:Velocity><tt:PanTilt x="{x:.2f}" y="{y:.2f}"/></tptz:Velocity>'
                f"<tptz:Timeout>PT{segundos}S</tptz:Timeout></tptz:ContinuousMove>")

    def relativo(self, x, y=0.0):
        return (f"<tptz:RelativeMove><tptz:ProfileToken>{self.perfil}</tptz:ProfileToken>"
                f'<tptz:Translation><tt:PanTilt x="{x:.3f}" y="{y:.3f}"/></tptz:Translation>'
                f'<tptz:Speed><tt:PanTilt x="1" y="1"/></tptz:Speed></tptz:RelativeMove>')

    def absoluto(self, x, y):
        return (f"<tptz:AbsoluteMove><tptz:ProfileToken>{self.perfil}</tptz:ProfileToken>"
                f'<tptz:Position><tt:PanTilt x="{x:.3f}" y="{y:.3f}"/></tptz:Position>'
                f'<tptz:Speed><tt:PanTilt x="1" y="1"/></tptz:Speed></tptz:AbsoluteMove>')

    def status(self):
        return f"<tptz:GetStatus><tptz:ProfileToken>{self.perfil}</tptz:ProfileToken></tptz:GetStatus>"

    def do_jeito_atual(self, corpo):
        inicio = time.time()
        raiz = self.cam.chamar(corpo, self.url)
        return raiz, time.time() - inicio

    def posicao(self):
        raiz, _ = self.aberta.chamar(self.status())
        pos = achar(achar(raiz, "Position"), "PanTilt")
        if pos is None:
            return None
        try:
            return float(pos.get("x")), float(pos.get("y"))
        except (TypeError, ValueError):
            return None

    # ---- 1. tempo de resposta, sem mexer a câmera ----
    def tempos(self):
        registrar("== 1. Tempo de resposta (a câmera não se mexe) ==")
        senha_http = pede_senha_http(self.url)
        if senha_http:
            registrar("A câmera pede senha HTTP (digest): o jeito atual faz 2 pedidos por comando.")
        elif senha_http is False:
            registrar("A câmera não pede senha HTTP extra.")
        atual = [self.do_jeito_atual(self.parar())[1] for _ in range(REPETICOES)]
        self.aberta.idas = 0
        aberta = []
        for _ in range(REPETICOES):
            raiz, t = self.aberta.chamar(self.parar())
            if raiz is not None:
                aberta.append(t)
        registrar(f"Jeito atual (conexão nova a cada comando): {seg(statistics.median(atual))} por comando")
        if aberta:
            registrar(f"Conexão aberta e senha guardada: {seg(statistics.median(aberta))} por comando "
                      f"({self.aberta.idas} pedidos para {REPETICOES} comandos, "
                      f"{self.aberta.reconexoes} conexão(ões))")
            ganho = statistics.median(atual) - statistics.median(aberta)
            registrar(f"Diferença: {seg(ganho)} por comando")
        else:
            registrar("A conexão aberta não funcionou com esta câmera.")
        return atual, aberta

    # ---- 2. o que a câmera diz aceitar ----
    def nos(self):
        registrar("== 2. Tipos de movimento que a câmera diz aceitar ==")
        raiz, _ = self.aberta.chamar("<tptz:GetNodes/>")
        if raiz is None:
            registrar("A câmera não respondeu GetNodes.")
            return set()
        tipos = set()
        for espaco in achar_todos(raiz, "SupportedPTZSpaces"):
            for filho in list(espaco):
                nome = filho.tag.split("}")[-1]
                tipos.add(nome)
                faixa_x = achar(filho, "XRange")
                faixa = (f" x {texto_de(faixa_x, 'Min')}..{texto_de(faixa_x, 'Max')}"
                         if faixa_x is not None else "")
                registrar(f"  {nome}{faixa}")
        presets = texto_de(raiz, "MaximumNumberOfPresets")
        if presets:
            registrar(f"  Posições salvas (presets) máximo: {presets}")
        return tipos

    # ---- 3. posição ----
    def status_inicial(self):
        registrar("== 3. A câmera informa a posição? ==")
        raiz, t = self.aberta.chamar(self.status())
        if raiz is None:
            registrar("Não respondeu GetStatus.")
            return
        pos = self.posicao()
        mov = achar(raiz, "MoveStatus")
        registrar(f"GetStatus respondeu em {seg(t)}; posição: {pos if pos else 'não informa'}"
                  + (f"; movimento: {''.join(mov.itertext()).strip()}" if mov is not None else ""))
        self.tem_posicao = pos is not None and pos != (0.0, 0.0)

    # ---- 4. testes que mexem a câmera ----
    def perguntar_quanto(self, o_que):
        return perguntar(f"Quanto a câmera girou no {o_que}?", {
            "1": "nada",
            "2": "um passinho só (igual a uma setinha do painel)",
            "3": "uns 2 a 5 passinhos",
            "4": "bastante (mais de 5 passinhos)",
        })

    def medir(self, nome, corpo_ida, corpo_volta, espera):
        antes = self.posicao()
        raiz, t = self.aberta.chamar(corpo_ida)
        if raiz is None:
            registrar(f"{nome}: a câmera RECUSOU o comando ({seg(t)}).")
            return None
        time.sleep(espera)
        depois = self.posicao()
        resp = self.perguntar_quanto(nome)
        texto = {"1": "nada", "2": "1 passo", "3": "2-5 passos", "4": "mais de 5 passos"}[resp]
        extra = f"; posição {antes} -> {depois}" if antes and depois and antes != depois else ""
        registrar(f"{nome}: aceito em {seg(t)}; girou: {texto}{extra}")
        if resp != "1" and corpo_volta:
            self.aberta.chamar(corpo_volta)
            time.sleep(espera)
            self.aberta.chamar(self.parar())
        return resp

    def mexendo(self, tipos):
        registrar("== 4. Testes que mexem a câmera ==")
        # a) um comando contínuo mais longo, sem mandar parar
        self.medir("contínuo de 3 s (um comando, sem parar no meio)",
                   self.continuo(1.0, 0, 3), self.continuo(-1.0, 0, 3), 3.5)
        self.aberta.chamar(self.parar())
        # b) velocidade baixa: o passinho fica menor ou igual?
        self.medir("contínuo com velocidade 0,2", self.continuo(0.2, 0, 1), self.continuo(-0.2, 0, 1), 1.5)
        self.aberta.chamar(self.parar())
        # c) vários comandos seguidos na conexão aberta
        inicio = time.time()
        aceitos = 0
        for _ in range(8):
            raiz, _ = self.aberta.chamar(self.continuo(1.0, 0, 1))
            aceitos += raiz is not None
        self.aberta.chamar(self.parar())
        duracao = time.time() - inicio
        resp = self.perguntar_quanto("teste de 8 comandos seguidos (conexão aberta)")
        texto = {"1": "nada", "2": "1 passo", "3": "2-5 passos", "4": "mais de 5 passos"}[resp]
        registrar(f"8 comandos seguidos: {aceitos} aceitos em {seg(duracao)} "
                  f"({seg(duracao / 8)} cada); girou: {texto}")
        if resp != "1":
            for _ in range(8):
                self.aberta.chamar(self.continuo(-1.0, 0, 1))
            self.aberta.chamar(self.parar())
            time.sleep(1)
        # d) RelativeMove: andar vários passos com um comando só
        for tamanho in (0.05, 0.2):
            r = self.medir(f"RelativeMove {tamanho}".replace(".", ","),
                           self.relativo(tamanho), self.relativo(-tamanho), 3)
            if r in (None, "1"):
                break
        # e) AbsoluteMove: ir direto para uma posição
        pos = self.posicao()
        if pos is not None:
            alvo = max(-1.0, min(1.0, pos[0] + 0.2))
            self.medir(f"AbsoluteMove para x={alvo:.2f}".replace(".", ","),
                       self.absoluto(alvo, pos[1]), self.absoluto(pos[0], pos[1]), 4)
        else:
            registrar("AbsoluteMove não testado: a câmera não informa a posição.")


def carregar_config():
    if not os.path.exists(ARQ_CONFIG):
        print("Não achei ~/.camera-cachorrinhas/config.json. Rode a central.py uma vez antes.")
        sys.exit(1)
    with open(ARQ_CONFIG, encoding="utf-8") as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sem-mexer", action="store_true", help="só os testes em que a câmera não se mexe")
    args = parser.parse_args()

    cfg = carregar_config()
    print("Conectando à câmera (pare a central antes: pkill -f central.py)...")
    onvif = testar_onvif(cfg["ip"], [554, 5000], [], cfg.get("usuario", "admin"),
                         [(cfg["senha"], "config")], permitir_senha=True)
    cam = onvif.get("_cam")
    if cam is None or not onvif["ptz"]:
        print("A câmera não respondeu pelo ONVIF. Ela está ligada? A central está parada?")
        sys.exit(1)
    registrar(f"Câmera: {onvif.get('fabricante')} {onvif.get('modelo')} firmware {onvif.get('firmware')}")
    registrar("A câmera " + ("exige" if cam.senha else "NÃO exige") + " a senha dentro dos comandos ONVIF.")
    t = Testes(cam, onvif["url_ptz"], onvif["perfil_ptz"], cfg["senha"])
    try:
        t.tempos()
        tipos = t.nos()
        t.status_inicial()
        if not args.sem_mexer:
            resp = perguntar("Agora a câmera vai girar um pouco (e voltar). Você está olhando para ela?",
                             {"1": "sim, pode girar", "2": "não, parar aqui"})
            if resp == "1":
                t.mexendo(tipos)
    finally:
        t.aberta.fechar()
        os.makedirs(PASTA, exist_ok=True)
        with open(ARQ_RESULTADO, "w", encoding="utf-8") as f:
            f.write("\n".join(LINHAS) + "\n")
    print()
    print(f"Pronto. Resultado salvo em {ARQ_RESULTADO}")
    print("Mande para o Claude:  cat ~/.camera-cachorrinhas/teste_motor_rapido.txt")


if __name__ == "__main__":
    main()
