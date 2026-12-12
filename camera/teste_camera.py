#!/usr/bin/env python3
"""
Teste da câmera Yoosee (KAP-S069) na rede de casa.

Descobre se a câmera libera:
  - o vídeo ao vivo por RTSP (necessário para ver sem o app e gravar no Google Drive)
  - o controle do motor por ONVIF PTZ (necessário para seguir as cachorrinhas)

Funciona sem instalar nada além do Python 3 (tablet Android com Termux, Windows,
Mac ou Linux). Se o ffmpeg estiver instalado, também tira uma foto de teste.

Uso:
    python teste_camera.py                 # procura a câmera sozinho
    python teste_camera.py --ip 192.168.0.50
    python teste_camera.py --ajuda-senha   # onde achar a senha no app Yoosee
"""

import argparse
import base64
import concurrent.futures
import datetime
import getpass
import hashlib
import http.client
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

VERSAO = "1.7"

USUARIO_PADRAO = "admin"
# Senhas de fábrica comuns em câmeras Yoosee e similares ("" = senha vazia).
SENHAS_DE_FABRICA = ["", "123", "admin", "123456", "888888"]

PORTAS_RTSP = [554, 8554]
PORTAS_ONVIF = [5000, 80, 8000, 8899, 2020, 8080]
PORTAS_TODAS = PORTAS_RTSP + PORTAS_ONVIF

# Caminhos RTSP mais comuns; os do Yoosee primeiro.
CAMINHOS_RTSP = [
    "/onvif1",
    "/onvif2",
    "/live/ch00_0",
    "/live/ch00_1",
    "/11",
    "/12",
    "/stream1",
    "/stream2",
    "/h264/ch1/main/av_stream",
    "/cam/realmonitor?channel=1&subtype=0",
    "/live.sdp",
    "/videoMain",
    "/",
]

TIMEOUT_PORTA = 0.8
TIMEOUT_RTSP = 4
TIMEOUT_ONVIF = 5


# ----------------------------------------------------------------------------
# Saída no terminal
# ----------------------------------------------------------------------------

def titulo(texto):
    print(f"\n=== {texto} ===")


def ok(texto):
    print(f"  [OK] {texto}")


def falha(texto):
    print(f"  [--] {texto}")


def info(texto):
    print(f"       {texto}")


def perguntar_sim_nao(pergunta):
    if not sys.stdin.isatty():
        return False
    try:
        return input(f"{pergunta} [s/N]: ").strip().lower() in ("s", "sim", "y")
    except EOFError:
        return False


# ----------------------------------------------------------------------------
# Rede local
# ----------------------------------------------------------------------------

def descobrir_ip_local():
    """IP deste aparelho na rede Wi-Fi (não envia nada pela internet)."""
    for destino in ("8.8.8.8", "10.255.255.255"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((destino, 80))
            ip = s.getsockname()[0]
            if not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            s.close()
    return None


def porta_aberta(ip, porta, timeout=TIMEOUT_PORTA):
    try:
        with socket.create_connection((ip, porta), timeout=timeout):
            return True
    except OSError:
        return False


def fala_rtsp(ip, porta):
    """True se o serviço nessa porta responde como servidor de vídeo RTSP."""
    try:
        with socket.create_connection((ip, porta), timeout=2) as s:
            s.settimeout(2)
            s.sendall(f"OPTIONS rtsp://{ip}:{porta}/ RTSP/1.0\r\nCSeq: 1\r\n\r\n".encode())
            return s.recv(64).startswith(b"RTSP/")
    except OSError:
        return False


def varrer_rede(ips, portas, timeout=TIMEOUT_PORTA):
    """Retorna {ip: [portas abertas]} para os IPs com alguma porta aberta."""
    abertas = {}
    tarefas = [(ip, p) for ip in ips for p in portas]
    with concurrent.futures.ThreadPoolExecutor(max_workers=200) as ex:
        futuros = {ex.submit(porta_aberta, ip, p, timeout): (ip, p) for ip, p in tarefas}
        for f in concurrent.futures.as_completed(futuros):
            ip, p = futuros[f]
            if f.result():
                abertas.setdefault(ip, []).append(p)
    for ip in abertas:
        abertas[ip].sort()
    return abertas


SONDA_WS_DISCOVERY = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
    'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
    'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
    "<e:Header><w:MessageID>uuid:ID_MSG</w:MessageID>"
    '<w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>'
    '<w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>'
    "</e:Header><e:Body><d:Probe>TIPOS</d:Probe></e:Body></e:Envelope>"
)


def ws_discovery(ip_local, espera=3.0):
    """Pergunta na rede 'quem é câmera ONVIF?'. Retorna {ip: [endereços ONVIF]}."""
    achados = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        if ip_local:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip_local))
            s.bind((ip_local, 0))
        for tipos in ("<d:Types>dn:NetworkVideoTransmitter</d:Types>", ""):
            msg = SONDA_WS_DISCOVERY.replace("ID_MSG", str(uuid.uuid4())).replace("TIPOS", tipos)
            s.sendto(msg.encode(), ("239.255.255.250", 3702))
        fim = time.time() + espera
        while time.time() < fim:
            s.settimeout(max(0.05, fim - time.time()))
            try:
                dados, (origem, _) = s.recvfrom(65535)
            except socket.timeout:
                break
            try:
                raiz = ET.fromstring(dados)
            except ET.ParseError:
                continue
            xaddrs = texto_de(raiz, "XAddrs") or ""
            urls = [u for u in xaddrs.split() if u.startswith("http://") and "[" not in u]
            achados.setdefault(origem, set()).update(urls)
    except OSError:
        pass
    finally:
        s.close()
    return {ip: sorted(urls) for ip, urls in achados.items()}


# ----------------------------------------------------------------------------
# XML
# ----------------------------------------------------------------------------

def _nome_local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def achar(raiz, nome):
    if raiz is None:
        return None
    for el in raiz.iter():
        if _nome_local(el.tag) == nome:
            return el
    return None


def achar_todos(raiz, nome):
    if raiz is None:
        return []
    return [el for el in raiz.iter() if _nome_local(el.tag) == nome]


def texto_de(raiz, nome):
    el = achar(raiz, nome)
    if el is not None and el.text:
        return el.text.strip()
    return None


# ----------------------------------------------------------------------------
# RTSP (vídeo)
# ----------------------------------------------------------------------------

def _md5(texto):
    return hashlib.md5(texto.encode()).hexdigest()


def _ler_resposta_rtsp(sock):
    dados = b""
    while b"\r\n\r\n" not in dados:
        parte = sock.recv(4096)
        if not parte:
            break
        dados += parte
        if len(dados) > 65536:
            break
    cabecalho, _, resto = dados.partition(b"\r\n\r\n")
    linhas = cabecalho.decode("latin-1").split("\r\n")
    m = re.match(r"RTSP/\d\.\d\s+(\d+)", linhas[0] if linhas else "")
    if not m:
        raise ValueError("resposta não é RTSP")
    status = int(m.group(1))
    cabecalhos = []
    for linha in linhas[1:]:
        if ":" in linha:
            nome, valor = linha.split(":", 1)
            cabecalhos.append((nome.strip().lower(), valor.strip()))
    tamanho = 0
    for nome, valor in cabecalhos:
        if nome == "content-length" and valor.isdigit():
            tamanho = int(valor)
    corpo = resto
    while len(corpo) < tamanho:
        parte = sock.recv(4096)
        if not parte:
            break
        corpo += parte
    return status, cabecalhos, corpo[:tamanho].decode("utf-8", "replace")


def _ler_desafio(valor):
    esquema, _, params = valor.partition(" ")
    campos = {}
    for chave, entre_aspas, sem_aspas in re.findall(r'(\w+)\s*=\s*(?:"([^"]*)"|([^,\s]*))', params):
        campos[chave.lower()] = entre_aspas or sem_aspas
    return esquema.lower(), campos


def _autorizacao(desafios, metodo, uri, usuario, senha):
    for esquema, p in desafios:
        if esquema == "digest":
            realm, nonce = p.get("realm", ""), p.get("nonce", "")
            ha1 = _md5(f"{usuario}:{realm}:{senha}")
            ha2 = _md5(f"{metodo}:{uri}")
            extra = f', opaque="{p["opaque"]}"' if "opaque" in p else ""
            qop = p.get("qop", "")
            if "auth" in [q.strip() for q in qop.split(",")]:
                nc, cnonce = "00000001", uuid.uuid4().hex[:16]
                resposta = _md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
                extra += f', qop=auth, nc={nc}, cnonce="{cnonce}"'
            else:
                resposta = _md5(f"{ha1}:{nonce}:{ha2}")
            return (f'Digest username="{usuario}", realm="{realm}", nonce="{nonce}", '
                    f'uri="{uri}", response="{resposta}"{extra}')
    for esquema, _ in desafios:
        if esquema == "basic":
            return "Basic " + base64.b64encode(f"{usuario}:{senha}".encode()).decode()
    return None


def rtsp_describe(ip, porta, caminho, usuario=None, senha=None, uri=None):
    """Pede a descrição do vídeo. Retorna (código de status, SDP)."""
    status, _, corpo = rtsp_describe_completo(ip, porta, caminho, usuario, senha, uri)
    return status, corpo


def rtsp_describe_completo(ip, porta, caminho, usuario=None, senha=None, uri=None):
    """Como rtsp_describe, mas devolve (status, cabeçalhos, corpo) da última resposta.
    uri: endereço escrito no pedido (padrão: rtsp://ip:porta/caminho). Para diagnóstico."""
    uri = uri or f"rtsp://{ip}:{porta}{caminho}"

    def pedido(cseq, autorizacao=None):
        texto = (f"DESCRIBE {uri} RTSP/1.0\r\nCSeq: {cseq}\r\n"
                 "User-Agent: teste-camera\r\nAccept: application/sdp\r\n")
        if autorizacao:
            texto += f"Authorization: {autorizacao}\r\n"
        return (texto + "\r\n").encode()

    with socket.create_connection((ip, porta), timeout=TIMEOUT_RTSP) as s:
        s.settimeout(TIMEOUT_RTSP)
        s.sendall(pedido(1))
        status, cabecalhos, corpo = _ler_resposta_rtsp(s)
        if status != 401 or usuario is None:
            return status, cabecalhos, corpo
        desafios = [_ler_desafio(v) for n, v in cabecalhos if n == "www-authenticate"]
        autorizacao = _autorizacao(desafios, "DESCRIBE", uri, usuario, senha)
        if not autorizacao:
            return status, cabecalhos, corpo
        try:
            s.sendall(pedido(2, autorizacao))
            return _ler_resposta_rtsp(s)
        except (OSError, ValueError):
            pass  # algumas câmeras fecham a conexão depois do 401

    with socket.create_connection((ip, porta), timeout=TIMEOUT_RTSP) as s:
        s.settimeout(TIMEOUT_RTSP)
        s.sendall(pedido(1, autorizacao))
        return _ler_resposta_rtsp(s)


def ler_sdp(sdp):
    """{'video': 'H264', 'audio': 'PCMA', 'resolucao': '1920x1080'} quando disponível."""
    dados, midia = {}, None
    for linha in sdp.splitlines():
        if linha.startswith("m="):
            midia = linha[2:].split()[0] if linha[2:].split() else None
        elif linha.startswith("a=rtpmap:") and midia and midia not in dados:
            partes = linha.split(None, 1)
            if len(partes) == 2:
                dados[midia] = partes[1].split("/")[0]
        elif linha.startswith("a=x-dimensions:"):
            dados["resolucao"] = linha.split(":", 1)[1].strip().replace(",", "x")
    return dados


def testar_rtsp(ip, portas_abertas, usuario, senhas_extras, pedir_senha):
    """Procura os fluxos de vídeo. pedir_senha() é chamado se as senhas conhecidas falharem."""
    resultado = {"porta": None, "precisa_senha": None, "senha": None,
                 "origem_senha": None, "fluxos": [], "senha_errada": False}
    for porta in [p for p in PORTAS_RTSP if p in portas_abertas]:
        credencial = None          # (senha, origem) que funcionou
        desistiu = False
        for caminho in CAMINHOS_RTSP:
            if desistiu or len(resultado["fluxos"]) >= 2:
                break
            time.sleep(0.3)  # vai com calma: câmeras baratas travam com muitas conexões seguidas
            try:
                if credencial:
                    status, sdp = rtsp_describe(ip, porta, caminho, usuario, credencial[0])
                else:
                    status, sdp = rtsp_describe(ip, porta, caminho)
            except (OSError, ValueError):
                continue
            if status == 401 and credencial is None:
                tentativas = [(s, "digitada") for s in senhas_extras]
                tentativas += [(s, "fabrica") for s in SENHAS_DE_FABRICA]
                ja_testadas = set()
                achou = False
                while not achou:
                    for senha, origem in tentativas:
                        if senha in ja_testadas:
                            continue
                        ja_testadas.add(senha)
                        try:
                            status, sdp = rtsp_describe(ip, porta, caminho, usuario, senha)
                        except (OSError, ValueError):
                            continue
                        if status != 401:
                            credencial = (senha, origem)
                            achou = True
                            break
                    if achou:
                        break
                    nova = pedir_senha()
                    if nova is None:
                        resultado["senha_errada"] = True
                        desistiu = True
                        break
                    tentativas = [(nova, "digitada")]
                    ja_testadas.discard(nova)
                if desistiu:
                    break
            if status == 200:
                resultado["porta"] = porta
                resultado["precisa_senha"] = credencial is not None
                if credencial:
                    resultado["senha"], resultado["origem_senha"] = credencial
                resultado["fluxos"].append({"caminho": caminho, **ler_sdp(sdp)})
        if resultado["fluxos"]:
            break
    return resultado


def _resumo(dados, limite=400):
    texto = dados.decode("utf-8", "replace") if isinstance(dados, bytes) else str(dados)
    texto = texto.strip().replace("\r\n", "\n")
    return (texto[:limite] + " [...]") if len(texto) > limite else (texto or "(resposta vazia)")


def _conversa_crua(ip, porta, mensagem, timeout=8):
    """Envia bytes crus e devolve (segundos, resposta ou erro). Para diagnóstico."""
    inicio = time.time()
    try:
        with socket.create_connection((ip, porta), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(mensagem)
            dados = b""
            while len(dados) < 4096:
                try:
                    parte = s.recv(4096)
                except socket.timeout:
                    break
                if not parte:
                    break
                dados += parte
                if b"\r\n\r\n" in dados and len(dados) > 20:
                    s.settimeout(1)
            return time.time() - inicio, _resumo(dados)
    except OSError as e:
        return time.time() - inicio, f"ERRO: {type(e).__name__}: {e}"


def diagnostico_rtsp(ip, porta):
    titulo(f"Diagnóstico do vídeo (porta {porta}) - copie esta parte")
    pedidos = [
        ("OPTIONS", f"OPTIONS rtsp://{ip}:{porta}/onvif1 RTSP/1.0\r\nCSeq: 1\r\n\r\n"),
        ("DESCRIBE /onvif1", f"DESCRIBE rtsp://{ip}:{porta}/onvif1 RTSP/1.0\r\nCSeq: 2\r\n"
                             "Accept: application/sdp\r\n\r\n"),
        ("DESCRIBE /", f"DESCRIBE rtsp://{ip}:{porta}/ RTSP/1.0\r\nCSeq: 3\r\n"
                       "Accept: application/sdp\r\n\r\n"),
    ]
    for nome, texto in pedidos:
        segundos, resposta = _conversa_crua(ip, porta, texto.encode())
        print(f"  >> {nome} ({segundos:.1f}s):")
        for linha in resposta.splitlines():
            print(f"     {linha}")


def diagnostico_onvif(ip, portas, urls_descobertas=()):
    titulo("Diagnóstico do motor (ONVIF) - copie esta parte")
    corpo = (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope {NAMESPACES_SOAP}><s:Body>'
             "<tds:GetSystemDateAndTime/></s:Body></s:Envelope>").encode()
    alvos = []
    for url in urls_descobertas:
        partes = urllib.parse.urlsplit(url)
        alvos.append((partes.port or 80, partes.path or "/"))
    for porta in portas:
        for caminho in ("/onvif/device_service", "/"):
            alvos.append((porta, caminho))
    vistos = set()
    for porta, caminho in alvos:
        if (porta, caminho) in vistos:
            continue
        vistos.add((porta, caminho))
        pedido = (f"POST {caminho} HTTP/1.1\r\nHost: {ip}:{porta}\r\n"
                  "Content-Type: application/soap+xml; charset=utf-8\r\n"
                  f"Content-Length: {len(corpo)}\r\nConnection: close\r\n\r\n").encode() + corpo
        segundos, resposta = _conversa_crua(ip, porta, pedido)
        print(f"  >> POST {caminho} na porta {porta} ({segundos:.1f}s):")
        for linha in resposta.splitlines()[:12]:
            print(f"     {linha}")


def montar_url_rtsp(ip, porta, caminho, usuario, senha, esconder=False):
    if senha is None:
        return f"rtsp://{ip}:{porta}{caminho}"
    s = "****" if esconder else urllib.parse.quote(senha, safe="")
    return f"rtsp://{urllib.parse.quote(usuario, safe='')}:{s}@{ip}:{porta}{caminho}"


def tirar_foto(url, destino):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None, "ffmpeg não instalado"
    erro = ""
    for transporte in ("tcp",):
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-rtsp_transport", transporte,
               "-i", url, "-frames:v", "1", "-q:v", "2", destino]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            erro = "a câmera demorou demais para mandar a imagem"
            continue
        if r.returncode == 0 and os.path.exists(destino) and os.path.getsize(destino) > 0:
            return destino, None
        erro = (r.stderr or "").strip().splitlines()[-1:] or ["erro desconhecido"]
        erro = erro[0]
    return None, erro


# ----------------------------------------------------------------------------
# ONVIF (motor e informações)
# ----------------------------------------------------------------------------

NAMESPACES_SOAP = (
    'xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
    'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
    'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
    'xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" '
    'xmlns:tt="http://www.onvif.org/ver10/schema"'
)

WSSE = (
    '<Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/'
    'oasis-200401-wss-wssecurity-secext-1.0.xsd"><UsernameToken>'
    "<Username>{usuario}</Username>"
    '<Password Type="http://docs.oasis-open.org/wss/2004/01/'
    'oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest}</Password>'
    '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/'
    'oasis-200401-soap-message-security-1.0#Base64Binary">{nonce}</Nonce>'
    '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/'
    'oasis-200401-wss-wssecurity-utility-1.0.xsd">{criado}</Created>'
    "</UsernameToken></Security>"
)


def _escapar_xml(texto):
    return (texto.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def montar_envelope(corpo, usuario=None, senha=None, diferenca_relogio=0.0):
    """Monta o pedido ONVIF (com a senha WS-Security, se houver usuário)."""
    cabecalho = ""
    if usuario is not None:
        nonce = os.urandom(16)
        agora = datetime.datetime.now(datetime.timezone.utc)
        criado = (agora + datetime.timedelta(seconds=diferenca_relogio)).strftime("%Y-%m-%dT%H:%M:%SZ")
        digest = base64.b64encode(hashlib.sha1(nonce + criado.encode() + senha.encode()).digest()).decode()
        cabecalho = WSSE.format(usuario=_escapar_xml(usuario), digest=digest,
                                nonce=base64.b64encode(nonce).decode(), criado=criado)
    return (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope {NAMESPACES_SOAP}>'
            f"<s:Header>{cabecalho}</s:Header><s:Body>{corpo}</s:Body></s:Envelope>").encode()


def soap(url, corpo, usuario=None, senha=None, diferenca_relogio=0.0):
    """Envia um comando ONVIF. Retorna (status HTTP, XML da resposta ou None)."""
    envelope = montar_envelope(corpo, usuario, senha, diferenca_relogio)
    pedido = urllib.request.Request(url, data=envelope, method="POST",
                                    headers={"Content-Type": "application/soap+xml; charset=utf-8"})
    manipuladores = [urllib.request.ProxyHandler({})]  # a câmera está na rede local: nunca usar proxy
    if usuario is not None:
        senhas = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        senhas.add_password(None, url, usuario, senha)
        manipuladores += [urllib.request.HTTPDigestAuthHandler(senhas),
                          urllib.request.HTTPBasicAuthHandler(senhas)]
    abridor = urllib.request.build_opener(*manipuladores)
    try:
        with abridor.open(pedido, timeout=TIMEOUT_ONVIF) as r:
            status, dados = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, dados = e.code, e.read() if e.fp else b""
    except (OSError, ValueError, http.client.HTTPException):
        return None, None
    try:
        return status, ET.fromstring(dados)
    except ET.ParseError:
        return status, None


def _eh_falha(status, raiz):
    return status != 200 or raiz is None or achar(raiz, "Fault") is not None


def _falha_de_senha(status, raiz):
    # Sem resposta também conta: algumas câmeras fecham a conexão em vez de pedir senha.
    if status in (None, 401) or raiz is None:
        return True
    falha_xml = achar(raiz, "Fault")
    if falha_xml is None:
        return False
    texto = " ".join(t for t in falha_xml.itertext()).lower()
    return any(p in texto for p in ("auth", "password", "senha", "credential", "sender not"))


def _corrigir_host(url, url_base):
    """Algumas câmeras informam endereços com IP errado; usa o IP que realmente respondeu."""
    if not url:
        return url
    partes, base = urllib.parse.urlsplit(url), urllib.parse.urlsplit(url_base)
    if partes.hostname != base.hostname:
        partes = partes._replace(netloc=base.netloc)
    return urllib.parse.urlunsplit(partes)


class Onvif:
    def __init__(self, url, usuario, senhas):
        self.url = url
        self.usuario = usuario
        self.senhas = senhas            # [(senha, origem)]
        self.senha = None               # senha que funcionou
        self.origem_senha = None
        self.sem_acesso = False         # nenhuma senha funcionou
        self.diferenca_relogio = 0.0

    def chamar(self, corpo, url=None, com_senha=True):
        url = url or self.url
        if not com_senha:
            tentativas = [(None, None)]
        elif self.senha is not None:
            tentativas = [(self.senha, self.origem_senha)]
        elif self.sem_acesso:
            tentativas = [(None, None)]
        else:
            tentativas = [(None, None)] + self.senhas
        precisou_senha = False
        for senha, origem in tentativas:
            usuario = None if senha is None else self.usuario
            status, raiz = soap(url, corpo, usuario, senha, self.diferenca_relogio)
            if not _eh_falha(status, raiz):
                if senha is not None:
                    self.senha, self.origem_senha = senha, origem
                return raiz
            if not _falha_de_senha(status, raiz):
                return None
            precisou_senha = precisou_senha or senha is None
        if precisou_senha and self.senha is None and len(tentativas) > 1:
            self.sem_acesso = True
        return None

    def acertar_relogio(self):
        # Pela especificação ONVIF este pedido não exige senha; assim nenhuma senha
        # é enviada a aparelhos que não são câmeras.
        raiz = self.chamar("<tds:GetSystemDateAndTime/>", com_senha=False)
        utc = achar(raiz, "UTCDateTime")
        if utc is None:
            return raiz is not None
        try:
            campos = {k.lower(): int(texto_de(utc, k)) for k in
                      ("Year", "Month", "Day", "Hour", "Minute", "Second")}
            hora_camera = datetime.datetime(tzinfo=datetime.timezone.utc, **campos)
            agora = datetime.datetime.now(datetime.timezone.utc)
            self.diferenca_relogio = (hora_camera - agora).total_seconds()
        except (TypeError, ValueError):
            pass
        return True


def enderecos_onvif(ip, portas_abertas, descobertos):
    urls = list(descobertos)
    for porta in PORTAS_ONVIF:
        if porta in portas_abertas:
            netloc = ip if porta == 80 else f"{ip}:{porta}"
            urls.append(f"http://{netloc}/onvif/device_service")
    vistos, unicos = set(), []
    for u in urls:
        if u not in vistos:
            vistos.add(u)
            unicos.append(u)
    return unicos


def testar_onvif(ip, portas_abertas, descobertos, usuario, senhas, permitir_senha=False):
    resultado = {"endereco": None, "fabricante": None, "modelo": None, "firmware": None,
                 "precisa_senha": None, "senha": None, "origem_senha": None, "sem_acesso": False,
                 "perfis": [], "url_video": None, "ptz": False, "url_ptz": None,
                 "perfil_ptz": None}
    cam = None
    for url in enderecos_onvif(ip, portas_abertas, descobertos):
        candidata = Onvif(url, usuario, senhas)
        if candidata.acertar_relogio():
            cam = candidata
            break
        # Algumas câmeras exigem senha até para dizer a hora. Só tentamos com senha
        # quando já temos certeza de que é a câmera (o vídeo funcionou ou o IP foi informado).
        if permitir_senha and candidata.chamar("<tds:GetDeviceInformation/>") is not None:
            cam = candidata
            break
    if cam is None:
        return resultado
    resultado["endereco"] = cam.url

    raiz = cam.chamar("<tds:GetDeviceInformation/>")
    if raiz is not None:
        resultado["fabricante"] = texto_de(raiz, "Manufacturer")
        resultado["modelo"] = texto_de(raiz, "Model")
        resultado["firmware"] = texto_de(raiz, "FirmwareVersion")

    url_media, url_ptz = cam.url, None
    raiz = cam.chamar("<tds:GetCapabilities><tds:Category>All</tds:Category></tds:GetCapabilities>")
    if raiz is not None:
        media, ptz = achar(raiz, "Media"), achar(raiz, "PTZ")
        url_media = _corrigir_host(texto_de(media, "XAddr"), cam.url) or cam.url
        url_ptz = _corrigir_host(texto_de(ptz, "XAddr"), cam.url)

    raiz = cam.chamar("<trt:GetProfiles/>", url_media)
    for perfil in achar_todos(raiz, "Profiles"):
        res = achar(achar(perfil, "VideoEncoderConfiguration"), "Resolution")
        resultado["perfis"].append({
            "token": perfil.get("token"),
            "nome": texto_de(perfil, "Name"),
            "resolucao": (f"{texto_de(res, 'Width')}x{texto_de(res, 'Height')}"
                          if res is not None else None),
            "tem_ptz": achar(perfil, "PTZConfiguration") is not None,
        })

    if resultado["perfis"]:
        token = resultado["perfis"][0]["token"]
        raiz = cam.chamar(
            "<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream>"
            "<tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>"
            f"<trt:ProfileToken>{_escapar_xml(token or '')}</trt:ProfileToken></trt:GetStreamUri>",
            url_media)
        resultado["url_video"] = texto_de(raiz, "Uri")
        perfil_ptz = next((p for p in resultado["perfis"] if p["tem_ptz"]), None)
        if url_ptz or perfil_ptz:
            resultado["ptz"] = True
            resultado["url_ptz"] = url_ptz or cam.url
            resultado["perfil_ptz"] = (perfil_ptz or resultado["perfis"][0])["token"]

    resultado["precisa_senha"] = cam.senha is not None
    resultado["senha"], resultado["origem_senha"] = cam.senha, cam.origem_senha
    resultado["sem_acesso"] = cam.sem_acesso
    resultado["_cam"] = cam
    return resultado


SERVICOS_CONHECIDOS = {
    "device": "dispositivo", "media": "vídeo", "ptz": "motor", "events": "eventos (ex.: movimento)",
    "imaging": "imagem", "deviceio": "entradas/saídas", "analytics": "análise",
    "recording": "GRAVAÇÕES DO CARTÃO", "search": "BUSCA NAS GRAVAÇÕES", "replay": "REPRODUZIR GRAVAÇÕES",
}


def listar_servicos_onvif(cam):
    """Mostra os serviços ONVIF da câmera. Se aparecerem recording/search/replay (Profile G),
    as gravações do cartão SD podem ser lidas sem o app Yoosee."""
    titulo("Serviços ONVIF da câmera")
    raiz = cam.chamar("<tds:GetServices><tds:IncludeCapability>false</tds:IncludeCapability></tds:GetServices>")
    servicos = achar_todos(raiz, "Service")
    if not servicos:
        falha("A câmera não respondeu à lista de serviços.")
        return []
    nomes = []
    for serv in servicos:
        ns = texto_de(serv, "Namespace") or ""
        chave = ns.rstrip("/").split("/")[-2] if ns.endswith("wsdl") else ns
        chave = chave.lower()
        nomes.append(chave)
        info(f"{SERVICOS_CONHECIDOS.get(chave, chave)}: {texto_de(serv, 'XAddr') or '?'}")
    if any(n in nomes for n in ("recording", "search", "replay")):
        ok("A câmera parece liberar as gravações do cartão SD por ONVIF (Profile G)!")
    else:
        falha("As gravações do cartão SD não aparecem por ONVIF (só pelo app Yoosee ou lendo o cartão).")
    return nomes


def testar_motor(cam, url_ptz, token):
    """Gira um pouco para a direita e volta. Retorna True se a câmera aceitou os comandos."""
    token = _escapar_xml(token or "")

    def mover(x):
        return cam.chamar(
            f"<tptz:ContinuousMove><tptz:ProfileToken>{token}</tptz:ProfileToken>"
            f'<tptz:Velocity><tt:PanTilt x="{x}" y="0"/></tptz:Velocity>'
            "<tptz:Timeout>PT2S</tptz:Timeout></tptz:ContinuousMove>", url_ptz) is not None

    def parar():
        cam.chamar(f"<tptz:Stop><tptz:ProfileToken>{token}</tptz:ProfileToken>"
                   "<tptz:PanTilt>true</tptz:PanTilt><tptz:Zoom>true</tptz:Zoom></tptz:Stop>",
                   url_ptz)

    aceitou = mover(0.5)
    time.sleep(1.2)
    parar()
    if aceitou:
        time.sleep(0.5)
        mover(-0.5)
        time.sleep(1.2)
        parar()
    return aceitou


# ----------------------------------------------------------------------------
# Programa principal
# ----------------------------------------------------------------------------

AJUDA_SENHA = """
Onde achar a senha da câmera no app Yoosee:
  1. Abra o Yoosee e toque na engrenagem (configurações) da câmera.
  2. Entre em "Configurações de segurança" (ou "Segurança").
  3. Procure "Senha de administrador" / "Senha do dispositivo".
     Se não lembrar dela, você pode definir uma nova ali mesmo.
  O usuário é sempre "admin".

Algumas versões do app têm uma opção chamada "NVR", "ONVIF" ou
"Conexão com NVR". Se existir, deixe ativada: é ela que libera o vídeo
para outros programas.
"""


def pasta_de_saida():
    downloads = os.path.expanduser("~/storage/downloads")   # Termux (Android)
    if os.path.isdir(downloads):
        return downloads
    return os.getcwd()


def descrever_senha(origem):
    return {
        "digitada": "a senha que você digitou",
        "fabrica": "uma senha de fábrica (troque-a no app Yoosee!)",
    }.get(origem, "nenhuma")


def main():
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

    parser = argparse.ArgumentParser(description="Testa se a câmera Yoosee libera vídeo (RTSP) e motor (ONVIF).")
    parser.add_argument("--ip", help="testa só este IP (pula a busca na rede)")
    parser.add_argument("--rede", help="faixa da rede, ex.: 192.168.0.0/24")
    parser.add_argument("--usuario", default=USUARIO_PADRAO, help="usuário da câmera (padrão: admin)")
    parser.add_argument("--senha", help="senha da câmera (prefira digitar quando o programa pedir)")
    parser.add_argument("--testar-motor", action="store_true", help="gira a câmera sem perguntar")
    parser.add_argument("--sem-foto", action="store_true", help="não tenta tirar a foto de teste")
    parser.add_argument("--servicos", action="store_true",
                        help="lista os serviços ONVIF (ex.: se as gravações do cartão SD ficam acessíveis)")
    parser.add_argument("--varrer-portas", action="store_true",
                        help="com --ip: verifica as portas antes (algumas câmeras travam com isso)")
    parser.add_argument("--ajuda-senha", action="store_true", help="mostra onde achar a senha no app Yoosee")
    args = parser.parse_args()

    if args.ajuda_senha:
        print(AJUDA_SENHA)
        return 0

    print(f"Teste da câmera Yoosee - v{VERSAO}")
    print("Nada é enviado para a internet: o teste conversa só com aparelhos da sua rede Wi-Fi.")

    senhas_digitadas = [args.senha] if args.senha is not None else []
    pedidos_de_senha = []

    def pedir_senha():
        if not sys.stdin.isatty():
            return None
        if pedidos_de_senha:
            print("\n  Essa senha não funcionou. Confira no app Yoosee e tente de novo.")
        else:
            print("\n  A câmera pediu senha e as senhas de fábrica não funcionaram.")
            print("  (Rode com --ajuda-senha para ver onde achar a senha no app Yoosee.)")
        pedidos_de_senha.append(1)
        try:
            senha = getpass.getpass("  Digite a senha da câmera (ou só Enter para pular): ")
        except (EOFError, KeyboardInterrupt):
            return None
        if not senha:
            return None
        senhas_digitadas.insert(0, senha)
        return senha

    # 1. Encontrar a câmera ---------------------------------------------------
    titulo("1. Procurando a câmera na rede")
    ip_local = descobrir_ip_local()
    if ip_local:
        info(f"Este aparelho está na rede com o IP {ip_local}")
    descobertos = {}
    if args.ip:
        ips = [args.ip]
    else:
        try:
            rede = ipaddress.ip_network(args.rede or f"{ip_local}/24", strict=False)
        except ValueError:
            falha("Não consegui descobrir a rede. Conecte no Wi-Fi ou use --rede 192.168.0.0/24")
            return 1
        if rede.num_addresses > 4096:
            falha("Rede grande demais para varrer; use --rede com uma faixa /24")
            return 1
        info(f"Varrendo {rede} (leva uns 15 segundos)...")
        descobertos = ws_discovery(ip_local)
        ips = [str(h) for h in rede.hosts()]
    if args.ip and not args.varrer_portas:
        # Vai direto ao vídeo, como o VLC: algumas câmeras Yoosee param de aceitar
        # conexões depois de uma verificação de portas.
        info(f"Testando direto em {args.ip} (sem verificar portas antes)")
        abertas = {args.ip: [554, 5000]}
        info("Perguntando na rede onde fica o controle ONVIF da câmera...")
        achados = ws_discovery(ip_local, espera=4.0)
        descobertos = {ip: urls for ip, urls in achados.items() if ip == args.ip}
        if descobertos.get(args.ip):
            ok("A câmera informou o endereço ONVIF: " + ", ".join(descobertos[args.ip]))
            for url in descobertos[args.ip]:
                porta = urllib.parse.urlsplit(url).port or 80
                if porta not in abertas[args.ip]:
                    abertas[args.ip].append(porta)
        else:
            falha("A câmera não respondeu à busca ONVIF.")
            outros = [f"{ip} {urls}" for ip, urls in achados.items()]
            if outros:
                info("Outros aparelhos ONVIF na rede: " + "; ".join(outros))
        if args.senha is None and sys.stdin.isatty():
            print("\n  Digite a senha da 'Conexão NVR' do app Yoosee.")
            print("  (As letras não aparecem enquanto você digita. Só Enter = tentar senhas de fábrica.)")
            try:
                senha = getpass.getpass("  Senha: ")
            except (EOFError, KeyboardInterrupt):
                senha = ""
            if senha:
                senhas_digitadas.append(senha)
    else:
        abertas = varrer_rede(ips, PORTAS_TODAS)

    candidatas = sorted(
        {ip for ip, portas in abertas.items()
         if any(p in portas for p in PORTAS_RTSP) or 5000 in portas} | set(descobertos),
        key=lambda ip: tuple(int(x) for x in ip.split(".")))
    if args.ip and args.ip not in candidatas and args.ip in abertas:
        candidatas.append(args.ip)

    if args.ip and not candidatas and args.varrer_portas:
        falha(f"{args.ip} não abriu as portas de vídeo/motor mais comuns.")
        info("Procurando em TODAS as portas da câmera (pode levar até 3 minutos)...")
        todas = varrer_rede([args.ip], range(1, 65536), timeout=0.4).get(args.ip, [])
        if todas:
            ok(f"Portas abertas na câmera: {todas}")
            rtsp_extra = [p for p in todas if p not in PORTAS_RTSP and fala_rtsp(args.ip, p)]
            for p in rtsp_extra:
                ok(f"A porta {p} é de vídeo (RTSP)!")
            PORTAS_RTSP.extend(rtsp_extra)
            PORTAS_ONVIF.extend(p for p in todas if p not in PORTAS_ONVIF and p not in PORTAS_RTSP)
            abertas[args.ip] = todas
            candidatas = [args.ip]
        else:
            falha("A câmera não abriu nenhuma porta na rede local.")

    if not candidatas:
        falha("Nenhum aparelho com vídeo (RTSP) ou ONVIF foi encontrado.")
        if abertas:
            info("Aparelhos que responderam (portas abertas):")
            for ip, portas in sorted(abertas.items()):
                info(f"  {ip}: {portas}")
        print("""
O que verificar:
  - O tablet/PC está no MESMO Wi-Fi da câmera? (redes "convidado" não servem)
  - A câmera está ligada e aparece online no app Yoosee?
  - No app Yoosee, ative a opção "NVR"/"ONVIF" se ela existir (veja --ajuda-senha).
  - Se souber o IP da câmera (aparece no app ou no roteador), rode:
        python teste_camera.py --ip 192.168.X.Y
  - Se nada disso resolver, essa câmera provavelmente não libera o vídeo.
    Me mande esta tela que pensamos no plano B.""")
        return 2

    for ip in candidatas:
        motivo = "respondeu à busca ONVIF" if ip in descobertos else f"portas abertas {abertas.get(ip, [])}"
        ok(f"Possível câmera em {ip} ({motivo})")

    # 2. Testar cada candidata -------------------------------------------------
    relatorio = {"versao": VERSAO, "data": datetime.datetime.now().isoformat(timespec="seconds"),
                 "ip_deste_aparelho": ip_local, "cameras": []}
    pasta = pasta_de_saida()

    for ip in candidatas:
        portas = abertas.get(ip, [])
        titulo(f"2. Testando o vídeo (RTSP) em {ip}")
        rtsp = testar_rtsp(ip, portas, args.usuario, senhas_digitadas, pedir_senha)
        if rtsp["fluxos"]:
            for f in rtsp["fluxos"]:
                detalhes = ", ".join(x for x in (f.get("video"), f.get("resolucao"),
                                                 f.get("audio") and f"áudio {f['audio']}") if x)
                url = montar_url_rtsp(ip, rtsp["porta"], f["caminho"], args.usuario, rtsp["senha"], esconder=True)
                ok(f"Vídeo encontrado: {url}" + (f"  ({detalhes})" if detalhes else ""))
            info(f"Senha usada: {descrever_senha(rtsp['origem_senha'])}")
        elif rtsp["senha_errada"]:
            falha("A câmera tem vídeo RTSP, mas a senha não foi aceita.")
        elif any(p in portas for p in PORTAS_RTSP):
            falha("A porta de vídeo está aberta, mas nenhum caminho conhecido respondeu.")
            for p in [p for p in PORTAS_RTSP if p in portas]:
                diagnostico_rtsp(ip, p)
        else:
            falha("A câmera não abriu a porta de vídeo RTSP (554/8554).")

        titulo(f"3. Testando o motor e informações (ONVIF) em {ip}")
        senhas_onvif = []
        if rtsp["senha"] is not None:
            senhas_onvif.append((rtsp["senha"], rtsp["origem_senha"]))
        senhas_onvif += [(s, "digitada") for s in senhas_digitadas]
        senhas_onvif += [(s, "fabrica") for s in SENHAS_DE_FABRICA]
        vistos, senhas_unicas = set(), []
        for s, origem in senhas_onvif:
            if s not in vistos:
                vistos.add(s)
                senhas_unicas.append((s, origem))
        onvif = testar_onvif(ip, portas, descobertos.get(ip, []), args.usuario, senhas_unicas,
                             permitir_senha=bool(rtsp["fluxos"]) or ip == args.ip)
        cam = onvif.pop("_cam", None)
        if args.servicos and cam is not None:
            listar_servicos_onvif(cam)
        motor_testado = None
        if onvif["endereco"]:
            ok(f"ONVIF respondeu em {onvif['endereco']}")
            if onvif["fabricante"] or onvif["modelo"]:
                info(f"Aparelho: {onvif['fabricante'] or '?'} {onvif['modelo'] or ''} "
                     f"(firmware {onvif['firmware'] or '?'})")
            if onvif["sem_acesso"]:
                falha("O ONVIF pediu senha e nenhuma senha conhecida funcionou.")
            for p in onvif["perfis"]:
                info(f"Perfil de vídeo '{p['nome'] or p['token']}': {p['resolucao'] or '?'}")
            if onvif["ptz"]:
                ok("A câmera anuncia controle de motor (PTZ)!")
                if args.testar_motor or perguntar_sim_nao(
                        "       Testar agora? A câmera vai girar um pouco para a direita e voltar."):
                    motor_testado = testar_motor(cam, onvif["url_ptz"], onvif["perfil_ptz"])
                    if motor_testado:
                        ok("A câmera aceitou o comando de girar. Ela se mexeu? Me conte!")
                    else:
                        falha("A câmera recusou o comando de girar.")
            elif onvif["perfis"]:
                falha("A câmera não anunciou controle de motor (PTZ) pelo ONVIF.")
        else:
            falha("ONVIF não respondeu (sem controle do motor por esse caminho).")
            portas_onvif = [p for p in PORTAS_ONVIF if p in portas]
            if portas_onvif or descobertos.get(ip):
                diagnostico_onvif(ip, portas_onvif, descobertos.get(ip, []))

        foto = None
        if rtsp["fluxos"] and not args.sem_foto:
            titulo(f"4. Foto de teste de {ip}")
            destino = os.path.join(pasta, f"foto_camera_{ip.replace('.', '_')}.jpg")
            foto, erro = None, None
            for fluxo in reversed(rtsp["fluxos"]):  # o fluxo mais leve primeiro
                info(f"Pedindo uma imagem de {fluxo['caminho']} (até 20 segundos)...")
                time.sleep(2)
                url = montar_url_rtsp(ip, rtsp["porta"], fluxo["caminho"], args.usuario, rtsp["senha"])
                foto, erro = tirar_foto(url, destino)
                if foto:
                    break
            if foto:
                ok(f"Foto salva em {foto}")
                if "storage" in foto:
                    info("Ela está na pasta Downloads do celular (abra pela Galeria ou Arquivos).")
            else:
                falha(f"Não consegui tirar a foto: {erro}")
                if erro == "ffmpeg não instalado":
                    info("Opcional: no Termux rode 'pkg install ffmpeg' e teste de novo.")

        relatorio["cameras"].append({
            "ip": ip,
            "portas_abertas": portas,
            "achada_por_onvif": ip in descobertos,
            "rtsp": {
                "funciona": bool(rtsp["fluxos"]),
                "porta": rtsp["porta"],
                "precisa_senha": rtsp["precisa_senha"],
                "senha_usada": descrever_senha(rtsp["origem_senha"]),
                "senha_recusada": rtsp["senha_errada"],
                "fluxos": [dict(f, url=montar_url_rtsp(ip, rtsp["porta"], f["caminho"], args.usuario,
                                                       rtsp["senha"], esconder=True))
                           for f in rtsp["fluxos"]],
            },
            "onvif": {
                "funciona": bool(onvif["endereco"]),
                "endereco": onvif["endereco"],
                "fabricante": onvif["fabricante"],
                "modelo": onvif["modelo"],
                "firmware": onvif["firmware"],
                "senha_recusada": onvif["sem_acesso"],
                "perfis": onvif["perfis"],
                "url_video": (re.sub(r"//[^/@]*@", "//****@", onvif["url_video"])
                              if onvif["url_video"] else None),
                "ptz_anunciado": onvif["ptz"],
                "ptz_aceitou_comando": motor_testado,
            },
            "foto": foto,
        })

    # 3. Resumo ----------------------------------------------------------------
    titulo("RESUMO")
    tem_video = any(c["rtsp"]["funciona"] for c in relatorio["cameras"])
    tem_motor = any(c["onvif"]["ptz_anunciado"] for c in relatorio["cameras"])
    if tem_video and tem_motor:
        print("  Ótima notícia! A câmera libera o VÍDEO e o MOTOR.")
        print("  Dá para fazer o app sem propaganda, gravar no Google Drive e seguir as cachorrinhas.")
    elif tem_video:
        print("  A câmera libera o VÍDEO: dá para o app sem propaganda e gravar no Google Drive.")
        print("  O motor não apareceu pelo ONVIF; o rastreamento precisa de outro caminho.")
    elif any(c["rtsp"]["senha_recusada"] for c in relatorio["cameras"]):
        print("  A câmera tem vídeo, mas falta a senha certa. Rode com --ajuda-senha e tente de novo.")
    else:
        print("  Não achei o vídeo liberado. Veja as dicas acima e me mande esta tela.")

    arquivo = os.path.join(pasta, "resultado_camera.json")
    try:
        with open(arquivo, "w", encoding="utf-8") as f:
            json.dump(relatorio, f, ensure_ascii=False, indent=2)
        info(f"Relatório salvo em {arquivo} (sem a sua senha).")
    except OSError as e:
        info(f"Não consegui salvar o relatório: {e}")
    print("\n  Copie tudo o que apareceu aqui e cole na conversa com o Claude.")
    return 0


if __name__ == "__main__":
    try:
        codigo = main()
    except KeyboardInterrupt:
        print("\nTeste interrompido.")
        codigo = 130
    if os.name == "nt" and sys.stdin.isatty():
        input("\nPressione Enter para fechar...")
    sys.exit(codigo)
