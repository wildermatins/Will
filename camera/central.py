#!/usr/bin/env python3
"""
Central da câmera das cachorrinhas (roda no S20 FE, pelo Termux).

- Mostra a imagem ao vivo no navegador, sem propaganda (via MediaMTX + WebRTC).
- Controla o motor da câmera com setas (ONVIF PTZ).
- Reinicia a câmera pelo painel (e, se você ligar, sozinha de madrugada).

Uso:
    pkg install -y mediamtx
    python central.py                  # na primeira vez pergunta o IP e a senha
    python central.py --reconfigurar   # para trocar o IP ou a senha

Depois abra no navegador: http://localhost:8080 (no próprio S20 FE) ou
http://IP-DO-S20FE:8080 em qualquer aparelho da casa.
"""

import argparse
import getpass
import glob
import ipaddress
import re
import socket
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from avisos import Avisos
from bateria import Bateria
from controle_motor import Motor
import ia
from gravador import Gravador
from reinicio import Reinicio
from ronda import Ronda
from seguir import Seguidor
from toque_yoosee import MotorRapido, Toque, medir_velocidade
from teste_camera import descobrir_ip_local, rtsp_describe, testar_onvif

AQUI = os.path.dirname(os.path.abspath(__file__))
PASTA = os.path.expanduser("~/.camera-cachorrinhas")
ARQ_CONFIG = os.path.join(PASTA, "config.json")
ARQ_MEDIAMTX = os.path.join(PASTA, "mediamtx.yml")

PORTA_PAINEL = 8080
PORTA_WEBRTC = 8889
PORTA_HLS = 8888
PORTA_RTSP = 8554
MAX_PASSOS = 20
SEGUNDOS_POR_PASSO = 0.5  # padrão; o teste de velocidade da ronda pode deixar mais rápido


def segundos_por_passo():
    return Estado.ronda.cfg["segundos_por_passo"] if Estado.ronda else SEGUNDOS_POR_PASSO

DIRECOES = {"d": (1, 0), "a": (-1, 0), "w": (0, 1), "s": (0, -1)}


# ----------------------------------------------------------------------------
# Configuração (fica só no celular, com permissão só para o Termux)
# ----------------------------------------------------------------------------

def salvar_privado(caminho, texto):
    os.makedirs(PASTA, exist_ok=True)
    os.chmod(PASTA, 0o700)
    fd = os.open(caminho, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(texto)


def perguntar_config(ip_sugerido):
    print("\nConfiguração da central (fica salva só neste celular).")
    ip = input(f"IP da câmera [{ip_sugerido}]: ").strip() or ip_sugerido
    while True:
        senha = getpass.getpass("Senha da 'Conexão NVR' (não aparece enquanto você digita): ")
        print("Conferindo a senha na câmera...")
        try:
            status, _ = rtsp_describe(ip, 554, "/onvif2", "admin", senha)
        except (OSError, ValueError) as e:
            print(f"Não consegui falar com a câmera em {ip}: {e}")
            if input("Salvar mesmo assim? [s/N]: ").strip().lower() == "s":
                break
            return None
        if status == 200:
            print("Senha certa!")
            break
        if status == 401:
            print("A câmera recusou essa senha. Tente de novo.")
            continue
        print(f"A câmera respondeu com o código {status}. Vou salvar mesmo assim.")
        break
    return {"ip": ip, "usuario": "admin", "senha": senha, "porta_rtsp": 554,
            "caminho_hd": "/onvif1", "caminho_leve": "/onvif2"}


def carregar_config(reconfigurar):
    atual = None
    if os.path.exists(ARQ_CONFIG):
        with open(ARQ_CONFIG, encoding="utf-8") as f:
            atual = json.load(f)
    if atual and not reconfigurar:
        return atual
    cfg = perguntar_config((atual or {}).get("ip", "192.168.0.116"))
    if cfg:
        salvar_privado(ARQ_CONFIG, json.dumps(cfg, indent=2))
    return cfg


# ----------------------------------------------------------------------------
# Vídeo (MediaMTX)
# ----------------------------------------------------------------------------

def url_camera(cfg, caminho):
    usuario = urllib.parse.quote(cfg["usuario"], safe="")
    senha = urllib.parse.quote(cfg["senha"], safe="")
    return f"rtsp://{usuario}:{senha}@{cfg['ip']}:{cfg['porta_rtsp']}{caminho}"


def registrar(prefixo=""):
    """Função de log que começa cada linha com a hora local do celular."""
    return lambda texto: print(f"{time.strftime('%H:%M:%S')} {prefixo}{texto}", flush=True)


HORA_UTC_DO_MEDIAMTX = re.compile(r"^\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2} ")


def descobrir_ip_tailscale():
    """IP do S20 FE na rede Tailscale (100.64.0.0/10), ou None se o Tailscale estiver desligado.
    Só pergunta ao sistema qual seria o caminho até o endereço interno do Tailscale;
    nenhum pacote é enviado."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("100.100.100.100", 53))
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    try:
        return ip if ipaddress.ip_address(ip) in ipaddress.ip_network("100.64.0.0/10") else None
    except ValueError:
        return None


def gerar_config_mediamtx(cfg, ips_central):
    """ips_central: endereços pelos quais os navegadores chegam ao S20 FE (Wi-Fi, Tailscale)."""
    hosts = "[" + ", ".join(f'"{ip}"' for ip in ips_central if ip) + "]"
    return f"""# Gerado pela central.py. Não edite e não compartilhe: contém a senha da câmera.
logLevel: warn
api: no
rtsp: yes
rtspAddress: :{PORTA_RTSP}
rtmp: no
hls: yes
hlsAddress: :{PORTA_HLS}
webrtc: yes
webrtcAddress: :{PORTA_WEBRTC}
webrtcAdditionalHosts: {hosts}
srt: no
paths:
  sala:
    source: "{url_camera(cfg, cfg['caminho_hd'])}"
    sourceOnDemand: yes
  sala_leve:
    source: "{url_camera(cfg, cfg['caminho_leve'])}"
    sourceOnDemand: yes
"""


def iniciar_mediamtx(cfg, ips_central):
    programa = shutil.which("mediamtx")
    if not programa:
        print("\nO MediaMTX não está instalado. Rode:  pkg install -y mediamtx")
        return None
    # Se a central anterior foi morta pelo Android, o MediaMTX dela pode ter ficado rodando
    # sozinho e segurando as portas ("address already in use"): fecha esse resto antes.
    if shutil.which("pkill") and subprocess.run(["pkill", "-f", ARQ_MEDIAMTX]).returncode == 0:
        print("Fechando o vídeo que tinha ficado aberto da vez anterior...")
        time.sleep(2)
    salvar_privado(ARQ_MEDIAMTX, gerar_config_mediamtx(cfg, ips_central))
    proc = subprocess.Popen([programa, ARQ_MEDIAMTX], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace")

    def repassar_mensagens():
        for linha in proc.stdout:
            # o MediaMTX escreve a hora em UTC no Android: troca pela hora local
            print(f"{time.strftime('%H:%M:%S')} [vídeo] {HORA_UTC_DO_MEDIAMTX.sub('', linha.rstrip())}")

    threading.Thread(target=repassar_mensagens, daemon=True).start()
    time.sleep(2)
    if proc.poll() is not None:
        print("\nO MediaMTX fechou logo ao abrir. Copie as mensagens [vídeo] acima e mande para o Claude.")
        return None
    return proc


# ----------------------------------------------------------------------------
# Painel web e motor
# ----------------------------------------------------------------------------

class Estado:
    motor = None
    gravador = None
    avisos = None
    ronda = None
    seguidor = None
    bateria = None
    reinicio = None
    toque = None      # giro rápido pelo app Yoosee (toque_yoosee.py)
    cfg = None
    trava_config = threading.Lock()
    painel_html = b""
    versao_arquivos = {}
    trava_motor = threading.Lock()
    ip_central = None
    ip_tailscale = None
    ip_camera = None


def central_ja_rodando():
    """Outra central já está usando a porta do painel? (ex.: iniciada pelo Termux:Boot)"""
    try:
        with socket.create_connection(("127.0.0.1", PORTA_PAINEL), timeout=1):
            return True
    except OSError:
        return False


def assinatura_dos_arquivos():
    """Data de modificação dos arquivos da central, para saber se um 'git pull' trouxe novidade."""
    arquivos = glob.glob(os.path.join(AQUI, "*.py")) + [os.path.join(AQUI, "painel.html")]
    return {a: os.path.getmtime(a) for a in arquivos if os.path.exists(a)}


def atualizacao_pendente():
    return assinatura_dos_arquivos() != Estado.versao_arquivos


def salvar_secao(nome, valor):
    """Grava uma seção do config.json (avisos, ronda, gravacao...) sem perder o resto."""
    with Estado.trava_config:
        Estado.cfg[nome] = valor
        salvar_privado(ARQ_CONFIG, json.dumps(Estado.cfg, indent=2))


class Segurar:
    """Seta segurada no painel: gira até soltar (o painel renova o pedido enquanto segura)."""
    trava = threading.Lock()
    ate = 0.0
    direcao = (0, 0)
    rodando = False


def modo_continuo_vale_a_pena():
    """Usa o giro contínuo quando o teste de velocidade mostrou que ele é bem mais rápido."""
    tv = Estado.ronda.teste_velocidade if Estado.ronda else None
    if not tv or not tv.get("resultados") or not tv.get("escolhido"):
        return None
    base = tv["resultados"][0]["por_passo"]
    melhor = max(r["velocidade"] for r in tv["resultados"])
    if base >= 1 and tv["continuo"] > 1.3 * melhor:
        return tv["continuo"] / base  # passos por segundo no giro contínuo
    return None


def segurar_em_segundo_plano():
    dx, dy = Segurar.direcao
    andou = 0
    try:
        if Estado.seguidor:
            Estado.seguidor.pausar_por_mexida_manual()
        passos_por_segundo = modo_continuo_vale_a_pena()
        toque = Estado.toque
        if dx and not dy and toque and toque.usar():
            # pelo app Yoosee: aperta a seta em pedaços curtos enquanto o dedo está no painel
            segurado = 0.0
            while time.time() < Segurar.ate and segurado < 20:
                if Estado.gravador:
                    Estado.gravador.ignorar_movimento(5)
                toque.segurar(dx, 0.4)
                segurado += 0.4
            andou = round(segurado / toque.segundos_por_passo)
        elif passos_por_segundo:
            inicio = time.time()
            Estado.motor.comecar_continuo(dx, dy, limite=12)
            while time.time() < Segurar.ate and time.time() - inicio < 10:
                if Estado.gravador:
                    Estado.gravador.ignorar_movimento(5)
                time.sleep(0.1)
            Estado.motor.parar()
            andou = round((time.time() - inicio) * passos_por_segundo)
        else:
            spp = segundos_por_passo()
            em_rajada = getattr(Estado.motor, "rajada", False)
            fios = []
            while time.time() < Segurar.ate and andou < 200:
                inicio = time.time()
                if Estado.gravador:
                    Estado.gravador.ignorar_movimento(spp + 5)
                if em_rajada:  # não espera a câmera responder o comando anterior
                    fio = threading.Thread(target=Estado.motor.um_passo, args=(dx, dy), daemon=True)
                    fio.start()
                    fios.append(fio)
                else:
                    Estado.motor.um_passo(dx, dy)
                andou += 1
                time.sleep(max(0.0, spp - (time.time() - inicio)))
            for fio in fios:
                fio.join(timeout=10)
            Estado.motor.parar()
        if Estado.gravador:
            Estado.gravador.ignorar_movimento(5)
    finally:
        if Estado.ronda and dx:
            Estado.ronda.registrar_movimento(dx * andou)
        if Estado.ronda and dy:
            Estado.ronda.registrar_inclinacao(dy * andou)
        Segurar.rodando = False
        Estado.trava_motor.release()


def cuidar_do_giro_rapido():
    """Confere de tempos em tempos se o Yoosee está aberto (para o painel mostrar) e, na
    primeira vez que estiver, mede quantos passos o giro pelo Yoosee anda por segundo."""
    toque, falhas, ultimo_motivo = Estado.toque, 0, None
    while True:
        time.sleep(5)
        try:
            pronto = toque.pronto()
            if toque.motivo != ultimo_motivo:   # conta no Termux quando muda (rápido/lento e por quê)
                ultimo_motivo = toque.motivo
                toque.log("[giro rápido] " + ("ligado: o Yoosee está aberto" if pronto
                                               else f"desligado: {toque.motivo}"))
            if not pronto or toque.segundos_por_passo or falhas >= 3:
                continue
            ronda = Estado.ronda
            if not ronda or not ronda.calibrada() or ronda.fazendo:
                continue
            if Estado.seguidor and Estado.seguidor.procura:
                continue
            if not Estado.trava_motor.acquire(blocking=False):
                continue
            try:
                toque.log("[giro rápido] Yoosee aberto: medindo a velocidade do giro (uns 20 s)")
                spp = medir_velocidade(toque, ronda, Estado.motor.onvif, log=toque.log)
            finally:
                Estado.trava_motor.release()
            if spp:
                toque.guardar_velocidade(spp)
                toque.log(f"[giro rápido] pronto: {1 / spp:.1f} passos por segundo "
                          f"(antes: {1 / segundos_por_passo():.1f}). Setas, ronda e Acompanhar usam o Yoosee.")
            else:
                falhas += 1
                toque.log("[giro rápido] não consegui medir (imagem escura ou parede lisa?); "
                          "tento de novo daqui a pouco")
                time.sleep(120)
        except Exception as e:
            toque.log(f"[giro rápido] erro: {e}")
            time.sleep(60)


def mover_em_segundo_plano(dx, dy, quantidade):
    if Estado.seguidor:
        Estado.seguidor.pausar_por_mexida_manual()  # não briga com quem está mexendo na câmera
    try:
        if Estado.ronda and dx:
            Estado.ronda.registrar_movimento(dx * quantidade)
        if Estado.ronda and dy:
            Estado.ronda.registrar_inclinacao(dy * quantidade)
        if Estado.gravador:
            # a imagem inteira muda quando a câmera gira: isso não é movimento das cachorrinhas
            Estado.gravador.ignorar_movimento(quantidade * segundos_por_passo() + 4)
        Estado.motor.passos(dx, dy, quantidade, intervalo=segundos_por_passo())
        if Estado.gravador:
            Estado.gravador.ignorar_movimento(4)  # o motor pode ter demorado mais que o previsto
    finally:
        Estado.trava_motor.release()


class Painel(BaseHTTPRequestHandler):
    server_version = "CentralCachorrinhas"

    def log_message(self, *args):
        pass

    def _responder(self, codigo, corpo, tipo="application/json; charset=utf-8"):
        dados = corpo.encode("utf-8") if isinstance(corpo, str) else corpo
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(dados)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(dados)

    def _servir_arquivo(self, caminho, tipo):
        """Entrega um arquivo aceitando pedidos de pedaço (Range), que os players de vídeo usam."""
        tamanho = os.path.getsize(caminho)
        inicio, fim, codigo = 0, tamanho - 1, 200
        pedido = self.headers.get("Range", "")
        if pedido.startswith("bytes="):
            a, _, b = pedido[6:].split(",")[0].strip().partition("-")
            try:
                if a:
                    inicio, fim = int(a), (int(b) if b else tamanho - 1)
                else:
                    inicio = max(0, tamanho - int(b))
            except ValueError:
                inicio, fim = 0, tamanho - 1
            fim = min(fim, tamanho - 1)
            if inicio > fim:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{tamanho}")
                self.end_headers()
                return
            codigo = 206
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(fim - inicio + 1))
        if codigo == 206:
            self.send_header("Content-Range", f"bytes {inicio}-{fim}/{tamanho}")
        self.end_headers()
        try:
            with open(caminho, "rb") as f:
                f.seek(inicio)
                falta = fim - inicio + 1
                while falta > 0:
                    bloco = f.read(min(256 * 1024, falta))
                    if not bloco:
                        break
                    self.wfile.write(bloco)
                    falta -= len(bloco)
        except (BrokenPipeError, ConnectionResetError):
            pass  # o player fechou a conexão (normal ao pular para outro ponto do vídeo)

    def _json(self, codigo, obj):
        self._responder(codigo, json.dumps(obj, ensure_ascii=False))

    def do_GET(self):
        caminho = urllib.parse.urlsplit(self.path).path
        if caminho in ("/", "/index.html"):
            # a página é a da versão que está rodando (lida ao ligar), para não misturar versões
            self._responder(200, Estado.painel_html, "text/html; charset=utf-8")
        elif caminho == "/api/deteccoes":
            # O painel pede os quadrados: liga a IA ao vivo e devolve o que ela viu por último.
            g = Estado.gravador
            if not g or not g.ia:
                return self._json(200, {"ativo": False, "itens": []})
            g.pedir_ia_ao_vivo()
            hora, achados, (largura, altura) = g.ultimas_deteccoes
            idade = time.time() - hora
            itens = [{"nome": nome, "confianca": round(conf, 2), "caixa": list(caixa)}
                     for nome, conf, caixa in achados] if idade < 3 else []
            self._json(200, {"ativo": True, "largura": largura, "altura": altura,
                             "idade": round(idade, 1), "itens": itens})
        elif caminho == "/api/videos":
            self._json(200, {"itens": Estado.gravador.listar_arquivo() if Estado.gravador else [],
                             "dias": Estado.gravador.cfg["dias_no_celular"] if Estado.gravador else 0})
        elif caminho.startswith("/videos/"):
            nome = urllib.parse.unquote(caminho[len("/videos/"):])
            arquivo = Estado.gravador.caminho_no_arquivo(nome) if Estado.gravador else None
            if not arquivo:
                return self._json(404, {"erro": "vídeo não encontrado"})
            self._servir_arquivo(arquivo, "image/jpeg" if nome.endswith(".jpg") else "video/mp4")
        elif caminho == "/api/estado":
            self._json(200, {
                "motor": Estado.motor is not None,
                "motor_ocupado": Estado.trava_motor.locked(),
                "giro_rapido": Estado.toque.estado() if Estado.toque else None,
                "ip_central": Estado.ip_central,
                "ip_tailscale": Estado.ip_tailscale,
                "ip_camera": Estado.ip_camera,
                "portas": {"webrtc": PORTA_WEBRTC, "hls": PORTA_HLS, "rtsp": PORTA_RTSP},
                "gravacao": Estado.gravador.estado() if Estado.gravador else None,
                "avisos": Estado.avisos.estado() if Estado.avisos else None,
                "ronda": Estado.ronda.estado() if Estado.ronda else None,
                "seguir": Estado.seguidor.estado() if Estado.seguidor else None,
                "bateria": Estado.bateria.estado() if Estado.bateria else None,
                "reinicio": Estado.reinicio.estado() if Estado.reinicio else None,
                "atualizacao_pendente": atualizacao_pendente(),
            })
        else:
            self._json(404, {"erro": "não encontrado"})

    def _ler_json(self):
        tamanho = min(int(self.headers.get("Content-Length") or 0), 1024)
        return json.loads(self.rfile.read(tamanho) or b"{}")

    def do_POST(self):
        caminho = urllib.parse.urlsplit(self.path).path
        if caminho in ("/api/avisos", "/api/avisos/teste"):
            if Estado.avisos is None:
                return self._json(503, {"erro": "avisos indisponíveis"})
            if caminho.endswith("/teste"):
                ok = Estado.avisos.teste()
                return self._json(200 if ok else 502, dict(Estado.avisos.estado(), teste_ok=ok))
            try:
                pedido = self._ler_json()
                if not isinstance(pedido, dict):
                    raise TypeError
            except (ValueError, TypeError):
                return self._json(400, {"erro": "pedido inválido"})
            return self._json(200, Estado.avisos.configurar(pedido))
        if caminho == "/api/segurar":
            if Estado.motor is None:
                return self._json(503, {"erro": "motor não conectado"})
            try:
                pedido = self._ler_json()
                if pedido.get("parar"):
                    Segurar.ate = 0.0
                    return self._json(200, {"ok": True})
                direcao = DIRECOES[pedido.get("dir")]
            except (ValueError, KeyError, TypeError, AttributeError):
                return self._json(400, {"erro": "pedido inválido"})
            procurando = bool(Estado.seguidor and Estado.seguidor.procura)
            if procurando:  # o Acompanhar está procurando o alvo: a seta tem prioridade
                Estado.seguidor.pausar_por_mexida_manual()
            with Segurar.trava:
                if Segurar.rodando:  # renovação enquanto o dedo continua na seta
                    if direcao == Segurar.direcao:
                        Segurar.ate = time.time() + 0.8
                    return self._json(200, {"ok": True})
                pegou = (Estado.trava_motor.acquire(timeout=4) if procurando
                         else Estado.trava_motor.acquire(blocking=False))
                if not pegou:
                    return self._json(409, {"erro": "a câmera está ocupada"})
                Segurar.direcao, Segurar.ate, Segurar.rodando = direcao, time.time() + 0.8, True
            threading.Thread(target=segurar_em_segundo_plano, daemon=True).start()
            return self._json(200, {"ok": True})
        if caminho == "/api/seguir":
            if Estado.seguidor is None:
                return self._json(503, {"erro": "acompanhar indisponível (precisa do motor, da gravação e da IA)"})
            try:
                pedido = self._ler_json()
                if not isinstance(pedido, dict):
                    raise TypeError
            except (ValueError, TypeError):
                return self._json(400, {"erro": "pedido inválido"})
            return self._json(200, Estado.seguidor.configurar(pedido))
        if caminho == "/api/ronda":
            if Estado.ronda is None:
                return self._json(503, {"erro": "ronda indisponível (precisa do motor e da gravação)"})
            try:
                pedido = self._ler_json()
                if not isinstance(pedido, dict):
                    raise TypeError
            except (ValueError, TypeError):
                return self._json(400, {"erro": "pedido inválido"})
            if "acao" in pedido:
                ok, mensagem = Estado.ronda.pedir(str(pedido["acao"]))
                return self._json(200 if ok else 409, dict(Estado.ronda.estado(), resposta=mensagem))
            return self._json(200, Estado.ronda.configurar(pedido))
        if caminho == "/api/reinicio":
            if Estado.reinicio is None:
                return self._json(503, {"erro": "motor não conectado"})
            try:
                pedido = self._ler_json()
                if not isinstance(pedido, dict):
                    raise TypeError
            except (ValueError, TypeError):
                return self._json(400, {"erro": "pedido inválido"})
            if "acao" in pedido:
                ok, mensagem = Estado.reinicio.pedir(str(pedido["acao"]))
                return self._json(200 if ok else 409, dict(Estado.reinicio.estado(), resposta=mensagem))
            return self._json(200, Estado.reinicio.configurar(pedido))
        if caminho == "/api/gravacao":
            if Estado.gravador is None:
                return self._json(503, {"erro": "gravação desligada"})
            try:
                pedido = self._ler_json()
                if "ativo" in pedido:
                    Estado.gravador.definir_ativo(bool(pedido["ativo"]))
                if "enviar_sem_cachorro" in pedido:
                    valor = bool(pedido["enviar_sem_cachorro"])
                    Estado.gravador.definir_opcao("enviar_sem_cachorro", valor)
                    salvar_secao("gravacao", dict(Estado.cfg.get("gravacao") or {}, enviar_sem_cachorro=valor))
            except (ValueError, KeyError, TypeError, AttributeError):
                return self._json(400, {"erro": "pedido inválido"})
            return self._json(200, Estado.gravador.estado())
        if caminho != "/api/mover":
            return self._json(404, {"erro": "não encontrado"})
        try:
            pedido = self._ler_json()
            dx, dy = DIRECOES[pedido.get("dir")]
            quantidade = max(1, min(int(pedido.get("passos", 1)), MAX_PASSOS))
        except (ValueError, KeyError, TypeError):
            return self._json(400, {"erro": "pedido inválido"})
        if Estado.motor is None:
            return self._json(503, {"erro": "motor não conectado"})
        pegou = Estado.trava_motor.acquire(blocking=False)
        if not pegou and Estado.seguidor and Estado.seguidor.procura:
            # o Acompanhar está procurando o alvo: a seta tem prioridade, ele para e solta a câmera
            Estado.seguidor.pausar_por_mexida_manual()
            pegou = Estado.trava_motor.acquire(timeout=4)
        if not pegou:
            if Estado.ronda and Estado.ronda.fazendo:
                ocupada = {"calibrando": "calibrando", "ronda": "fazendo a ronda",
                           "indo": "indo para o ponto padrão", "testando": "testando a velocidade",
                           "reiniciando": "reiniciando"}.get(Estado.ronda.fazendo, "ocupada")
                return self._json(409, {"erro": f"a câmera está {ocupada}; espere terminar"})
            return self._json(409, {"erro": "a câmera ainda está se mexendo"})
        threading.Thread(target=mover_em_segundo_plano, args=(dx, dy, quantidade), daemon=True).start()
        self._json(200, {"ok": True, "passos": quantidade})


# ----------------------------------------------------------------------------
# Programa principal
# ----------------------------------------------------------------------------

def main():
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(description="Central da câmera das cachorrinhas.")
    parser.add_argument("--reconfigurar", action="store_true", help="pergunta o IP e a senha de novo")
    parser.add_argument("--sem-video", action="store_true", help="não inicia o MediaMTX (só o motor)")
    parser.add_argument("--sem-gravacao", action="store_true", help="não grava os movimentos")
    args = parser.parse_args()

    print("Central da câmera das cachorrinhas")
    ja_rodando = central_ja_rodando()
    if ja_rodando and not args.reconfigurar:
        print(f"\nA central já está rodando (talvez iniciada sozinha quando o celular ligou).\n"
              f"Painel: http://localhost:{PORTA_PAINEL}   Registro: tail -f ~/central.log\n"
              "Para reiniciar: pkill -f central.py  e depois  python central.py")
        return 3
    cfg = carregar_config(args.reconfigurar)
    if not cfg:
        return 1
    if ja_rodando:
        print("Configuração salva. Reinicie a central para usar: pkill -f central.py  e depois  python central.py")
        return 0
    Estado.ip_central = descobrir_ip_local()
    Estado.ip_tailscale = descobrir_ip_tailscale()
    Estado.ip_camera = cfg["ip"]
    Estado.cfg = cfg
    Estado.versao_arquivos = assinatura_dos_arquivos()
    with open(os.path.join(AQUI, "painel.html"), "rb") as f:
        Estado.painel_html = f.read()
    Estado.bateria = Bateria(log=registrar("[bateria] "))
    Estado.bateria.iniciar()
    if Estado.bateria.motivo:
        print(f"Bateria: {Estado.bateria.motivo}")

    mediamtx = None
    if not args.sem_video:
        print("Ligando o vídeo...")
        mediamtx = iniciar_mediamtx(cfg, [Estado.ip_central, Estado.ip_tailscale])
        if mediamtx is None:
            return 2

    if mediamtx and not args.sem_gravacao:
        print("Ligando a gravação por movimento...")

        def entrada(caminho):
            return ["-rtsp_transport", "tcp", "-i", f"rtsp://127.0.0.1:{PORTA_RTSP}/{caminho}"]

        detector = None
        cfg_ia = dict({"ativa": True, "limiar": 0.35}, **(cfg.get("ia") or {}))
        if cfg_ia["ativa"]:
            if ia.dependencias_ok():
                modelo = ia.preparar_modelo(os.path.join(PASTA, "ia"), log=registrar("[IA] "))
                if modelo:
                    try:
                        detector = ia.DetectorIA(modelo, limiar=cfg_ia["limiar"])
                        print("  [IA] reconhecimento de cachorros e pessoas ligado.")
                    except Exception as e:
                        print(f"  [IA] não consegui carregar o modelo: {e}")
            else:
                print("  [IA] desligada: rode  pkg install -y python-numpy python-onnxruntime")
        Estado.gravador = Gravador(cfg.get("gravacao"), entrada("sala"), entrada("sala_leve"), PASTA,
                                   log=registrar("[gravação] "), ia=detector)
        if not Estado.gravador.iniciar():
            Estado.gravador = None

    if Estado.gravador:
        def salvar_avisos(preferencias):
            salvar_secao("avisos", preferencias)

        ip_link = Estado.ip_tailscale or Estado.ip_central
        Estado.avisos = Avisos(cfg.get("avisos"), salvar_avisos,
                               link_painel=f"http://{ip_link}:{PORTA_PAINEL}" if ip_link else None,
                               log=registrar())
        Estado.avisos.gravador = Estado.gravador
        Estado.avisos.bateria = Estado.bateria
        Estado.gravador.ao_movimento = Estado.avisos.movimento_detectado
        Estado.avisos.iniciar()

    print("Conectando ao motor...")
    onvif = testar_onvif(cfg["ip"], [554, 5000], [], cfg["usuario"], [(cfg["senha"], "digitada")],
                         permitir_senha=True)
    if onvif.get("_cam") is not None and onvif["ptz"]:
        Estado.toque = Toque(log=registrar())
        Estado.motor = MotorRapido(Motor(onvif["_cam"], onvif["url_ptz"], onvif["perfil_ptz"]), Estado.toque)
        print("Motor conectado.")
        if Estado.toque.ensinado():
            print("Giro rápido pelo app Yoosee: ligado quando o Yoosee estiver aberto na tela.")
            threading.Thread(target=cuidar_do_giro_rapido, daemon=True).start()
        if Estado.gravador:
            Estado.ronda = Ronda(cfg.get("ronda"), Estado.motor, Estado.gravador, Estado.trava_motor,
                                 lambda c: salvar_secao("ronda", c), log=registrar())
            Estado.ronda.iniciar()
            if Estado.gravador.ia:
                Estado.seguidor = Seguidor(cfg.get("seguir"), Estado.motor, Estado.gravador, Estado.ronda,
                                           Estado.trava_motor, lambda c: salvar_secao("seguir", c),
                                           log=registrar())
                Estado.seguidor.iniciar()
                Estado.ronda.alvo_visto_ha = Estado.seguidor.alvo_visto_ha
                print(f"Acompanhar: {'ligado' if Estado.seguidor.cfg['ativo'] else 'desligado'} "
                      f"(alvo: {Estado.seguidor.cfg['alvo']}).")
            situacao = "calibrada" if Estado.ronda.calibrada() else "será calibrada na primeira vez"
            print(f"Ronda ligada ({situacao}); a primeira em {Estado.ronda.cfg['minutos_ate_a_primeira']} min.")

        def reconectar_motor():
            novo = testar_onvif(cfg["ip"], [554, 5000], [], cfg["usuario"], [(cfg["senha"], "digitada")],
                                permitir_senha=True)
            if novo.get("_cam") is None or not novo["ptz"]:
                return False
            Estado.motor.trocar_conexao(novo["_cam"], novo["url_ptz"], novo["perfil_ptz"])
            return True

        Estado.reinicio = Reinicio(cfg.get("reinicio"), Estado.motor, Estado.ronda, Estado.gravador,
                                   Estado.trava_motor, lambda c: salvar_secao("reinicio", c),
                                   reconectar=reconectar_motor, log=registrar())
        Estado.reinicio.iniciar()
        auto = Estado.reinicio.estado()["proximo"]
        print(f"Reinício automático da câmera: {auto or 'desligado'}.")
    else:
        print("Não consegui conectar ao motor; o painel vai mostrar só a imagem.")

    travou_tela = False
    if shutil.which("termux-wake-lock"):
        subprocess.run(["termux-wake-lock"], check=False)
        travou_tela = True

    servidor = ThreadingHTTPServer(("0.0.0.0", PORTA_PAINEL), Painel)
    print("\n================================================")
    print(" Central ligada! Abra no navegador:")
    print(f"   neste celular:          http://localhost:{PORTA_PAINEL}")
    if Estado.ip_central:
        print(f"   outros aparelhos da casa: http://{Estado.ip_central}:{PORTA_PAINEL}")
    if Estado.ip_tailscale:
        print(f"   de fora de casa (Tailscale): http://{Estado.ip_tailscale}:{PORTA_PAINEL}")
    else:
        print("   (Tailscale desligado: sem acesso de fora de casa)")
    print(" Para desligar: Volume para baixo + C")
    print("================================================\n")
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        print("\nDesligando...")
    finally:
        servidor.server_close()
        if Estado.gravador:
            Estado.gravador.parar()
        if mediamtx and mediamtx.poll() is None:
            mediamtx.terminate()
            try:
                mediamtx.wait(timeout=5)
            except subprocess.TimeoutExpired:
                mediamtx.kill()
        if travou_tela:
            subprocess.run(["termux-wake-unlock"], check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
