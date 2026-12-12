#!/data/data/com.termux/files/usr/bin/bash
# Confere, de uma vez, por que a central não consegue falar com a câmera.
# Só olha o celular e faz uma pergunta de verdade em cada uma das 2 portas que a central
# usa (não varre a rede e não abre conexão vazia, que a câmera não gosta).
# Uso:  bash ~/Will/camera/diagnostico.sh            (usa o IP salvo na central)
#       bash ~/Will/camera/diagnostico.sh 192.168.0.101

AQUI="$(cd "$(dirname "$0")" && pwd)"
IP="$1"
if [ -z "$IP" ]; then
    IP=$(python -c "import json,os;print(json.load(open(os.path.expanduser('~/.camera-cachorrinhas/config.json')))['ip'])" 2>/dev/null)
fi
[ -z "$IP" ] && { echo "Diga o IP: bash diagnostico.sh 192.168.0.101"; exit 1; }

echo "=== Diagnóstico da conexão com a câmera ($IP) ==="
echo "    $(date '+%d/%m %H:%M:%S')"
echo
echo "-- Programas da central rodando agora:"
pgrep -af "central.py|mediamtx|ffmpeg" | grep -v pgrep || echo "   nenhum"
echo
echo "-- Ping na câmera:"
ping -c 3 -W 2 "$IP" 2>&1 | tail -3 | sed 's/^/   /'
echo

# O resto é em Python (o "ip route" e o "ip addr" não funcionam no Android 13 sem root).
python - "$IP" "$AQUI" <<'FIM'
import ipaddress, json, os, re, socket, sys, time

ip, aqui = sys.argv[1], sys.argv[2]
sys.path.insert(0, aqui)
from teste_camera import NAMESPACES_SOAP, _conversa_crua, rtsp_describe

PAUSA = 0.5  # vai com calma: a câmera trava com muitas conexões seguidas


def caminho_ate_a_camera():
    """Qual endereço deste celular sai para a câmera. Não manda nenhum pacote:
    só pergunta ao Android por onde ele mandaria (o mesmo caminho que a central usa)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, 554))
        return s.getsockname()[0], None
    except OSError as e:
        return None, e
    finally:
        s.close()


def explicar_erro(texto):
    if "ConnectionRefused" in texto:
        return "a câmera RECUSOU na hora (Connection refused)"
    if "timed out" in texto or "Timeout" in texto:
        return "sem resposta (tempo esgotado)"
    if "Unreachable" in texto or "No route" in texto:
        return "a câmera não foi encontrada na rede"
    return texto.replace("ERRO: ", "")


print("-- Por onde o celular chega na câmera:")
origem, erro = caminho_ate_a_camera()
if origem is None:
    print(f"   não há caminho: {erro}")
else:
    o = ipaddress.ip_address(origem)
    if o in ipaddress.ip_network(f"{ip}/24", strict=False):
        print(f"   direto pelo Wi-Fi (este celular é {origem}). OK")
    elif o in ipaddress.ip_network("100.64.0.0/10"):
        print(f"   PELO TAILSCALE ({origem}): os pacotes não vão direto para a câmera!")
    elif origem.startswith("10.215.173."):
        print(f"   PELO PCAPDROID ({origem}): desligue a captura do PCAPdroid.")
    else:
        print(f"   por outra rede ou VPN ({origem}), não pela rede da câmera!")
print()

# Vídeo: primeiro sem senha (a resposta normal é "401", pedindo a senha)
time.sleep(PAUSA)
pedido = (f"DESCRIBE rtsp://{ip}:554/onvif1 RTSP/1.0\r\nCSeq: 1\r\n"
          "User-Agent: diagnostico\r\nAccept: application/sdp\r\n\r\n").encode()
_, resposta = _conversa_crua(ip, 554, pedido)
m = re.match(r"RTSP/\d\.\d\s+(\d+)", resposta)
codigo = int(m.group(1)) if m else None
if resposta.startswith("ERRO:"):
    print(f"-- Porta 554 (vídeo): NÃO abriu: {explicar_erro(resposta)}")
elif codigo == 401:
    print("-- Porta 554 (vídeo): ABERTA, responde e pede a senha. OK")
elif codigo == 200:
    print("-- Porta 554 (vídeo): ABERTA e libera o vídeo sem senha.")
else:
    motivo = f"respondeu {codigo}" if codigo else "a resposta não é de vídeo (RTSP)"
    print(f"-- Porta 554 (vídeo): ABERTA, mas {motivo}. Resposta completa:")
    for linha in resposta.splitlines():
        print(f"     {linha}")

# Vídeo com a senha salva na central (a senha nunca aparece na tela)
cfg = None
try:
    with open(os.path.expanduser("~/.camera-cachorrinhas/config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
except (OSError, ValueError):
    pass
if codigo in (401, 400) and cfg and cfg.get("ip") == ip:
    for caminho in (cfg.get("caminho_hd", "/onvif1"), cfg.get("caminho_leve", "/onvif2")):
        time.sleep(PAUSA)
        try:
            status, _ = rtsp_describe(ip, cfg.get("porta_rtsp", 554), caminho,
                                      cfg.get("usuario", "admin"), cfg.get("senha", ""))
        except (OSError, ValueError) as e:
            print(f"   com a senha salva, {caminho}: {explicar_erro(f'{type(e).__name__}: {e}')}")
            continue
        if status == 200:
            texto = "a senha salva funciona. OK"
        elif status == 401:
            texto = "a câmera RECUSOU a senha salva (rode: python central.py --reconfigurar)"
        else:
            texto = f"a câmera respondeu {status}"
        print(f"   com a senha salva, {caminho}: {texto}")
elif cfg and cfg.get("ip") != ip:
    print(f"   (a central está configurada para outro IP: {cfg.get('ip')})")

# Motor: pergunta a hora à câmera (não mexe em nada)
time.sleep(PAUSA)
corpo = (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope {NAMESPACES_SOAP}><s:Body>'
         "<tds:GetSystemDateAndTime/></s:Body></s:Envelope>").encode()
pedido = (f"POST /onvif/device_service HTTP/1.1\r\nHost: {ip}:5000\r\n"
          "Content-Type: application/soap+xml; charset=utf-8\r\n"
          f"Content-Length: {len(corpo)}\r\nConnection: close\r\n\r\n").encode() + corpo
segundos, resposta = _conversa_crua(ip, 5000, pedido)
m = re.match(r"HTTP/\d\.\d\s+(\d+)", resposta)
if resposta.startswith("ERRO:"):
    print(f"-- Porta 5000 (motor): NÃO abriu: {explicar_erro(resposta)}")
elif m:
    tempo = f"{segundos:.1f}".replace(".", ",")
    print(f"-- Porta 5000 (motor): ABERTA, respondeu em {tempo} s (código {m.group(1)}). OK")
else:
    print("-- Porta 5000 (motor): ABERTA, mas a resposta é estranha:")
    for linha in resposta.splitlines()[:8]:
        print(f"     {linha}")
FIM
echo
echo "Copie tudo isto e mande para o Claude."
