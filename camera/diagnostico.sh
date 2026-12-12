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
from teste_camera import NAMESPACES_SOAP, Onvif, _conversa_crua, rtsp_describe_completo

PAUSA = 0.5  # vai com calma: a câmera trava com muitas conexões seguidas
SENHA_DE_TESTE = "senha-errada-de-proposito"
IP_ANTIGO = "192.168.0.116"  # onde a câmera ficava antes de 12/dez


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
usuario = senha = None
if cfg and cfg.get("ip") == ip:
    usuario, senha = cfg.get("usuario", "admin"), cfg.get("senha", "")
elif cfg:
    print(f"   (a central está configurada para outro IP: {cfg.get('ip')})")


def describe(caminho, senha_usada, uri=None):
    time.sleep(PAUSA)
    try:
        return rtsp_describe_completo(ip, 554, caminho, usuario, senha_usada, uri)
    except (OSError, ValueError) as e:
        return explicar_erro(f"{type(e).__name__}: {e}"), [], ""


if codigo == 401 and senha is not None:
    resultados = {}
    for caminho in (cfg.get("caminho_hd", "/onvif1"), cfg.get("caminho_leve", "/onvif2")):
        resultados[caminho] = describe(caminho, senha)
        status = resultados[caminho][0]
        if status == 200:
            texto = "a senha salva funciona. OK"
        elif status == 401:
            texto = "a câmera RECUSOU a senha salva (rode: python central.py --reconfigurar)"
        else:
            texto = f"a câmera respondeu {status}"
        print(f"   com a senha salva, {caminho}: {texto}")

    # Quando a senha salva recebe outro código (ex.: 400), tenta descobrir por quê
    problema = [c for c, r in resultados.items() if isinstance(r[0], int) and r[0] not in (200, 401)]
    if problema:
        caminho = problema[-1]
        status, cabecalhos, corpo = resultados[caminho]
        print()
        print(f"-- Investigando o {status} em {caminho}:")
        print("   a câmera pede a senha assim:")
        for linha in resposta.splitlines():
            if linha.lower().startswith("www-authenticate"):
                print(f"     {linha}")
        print("   e responde assim à senha salva:")
        print(f"     RTSP/1.0 {status}")
        for nome, valor in cabecalhos:
            print(f"     {nome}: {valor}")
        if corpo.strip():
            print(f"     {corpo.strip()[:300]}")
        testes = [("errada", "uma senha errada de propósito", SENHA_DE_TESTE, None),
                  ("sem_porta", "a senha salva, endereço sem o :554", senha, f"rtsp://{ip}{caminho}")]
        if ip != IP_ANTIGO:
            testes.append(("ip_antigo", f"a senha salva, endereço com o IP antigo {IP_ANTIGO}",
                           senha, f"rtsp://{IP_ANTIGO}:554{caminho}"))
        r = {}
        for chave, nome, s, uri in testes:
            r[chave] = describe(caminho, s, uri)[0]
            print(f"   {nome}: {r[chave]}")
        print()
        if r.get("sem_porta") == 200:
            print("   => A câmera ACEITA a senha quando o endereço vai sem o ':554'.")
        elif r.get("ip_antigo") == 200:
            print(f"   => A câmera só aceita com o IP antigo: ela ainda acha que está no {IP_ANTIGO}.")
        elif r.get("errada") == 401:
            print(f"   => Senha errada dá 401, e a salva dá {status}: não parece ser senha errada.")
        elif r.get("errada") == status:
            print(f"   => Uma senha errada recebe a mesma resposta ({status}). Pode ser só a senha:")
            print("      confira a senha da Conexão NVR no app Yoosee.")
        else:
            print("   => Nenhum dos testes explicou. Mande tudo isto para o Claude.")

# Motor: pergunta a hora à câmera (não mexe em nada), do mesmo jeito que a central
time.sleep(PAUSA)
cam = Onvif(f"http://{ip}:5000/onvif/device_service", usuario or "admin",
            [(senha, "salva")] if senha is not None else [])
inicio = time.time()
raiz = cam.chamar("<tds:GetSystemDateAndTime/>")
tempo = f"{time.time() - inicio:.1f}".replace(".", ",")
if raiz is not None:
    jeito = "com a senha salva" if cam.senha is not None else "sem senha"
    print(f"-- Porta 5000 (motor): ABERTA, respondeu {jeito} em {tempo} s. OK")
else:
    time.sleep(PAUSA)
    corpo = (f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope {NAMESPACES_SOAP}><s:Body>'
             "<tds:GetSystemDateAndTime/></s:Body></s:Envelope>").encode()
    pedido = (f"POST /onvif/device_service HTTP/1.1\r\nHost: {ip}:5000\r\n"
              "Content-Type: application/soap+xml; charset=utf-8\r\n"
              f"Content-Length: {len(corpo)}\r\nConnection: close\r\n\r\n").encode() + corpo
    _, crua = _conversa_crua(ip, 5000, pedido)
    if crua.startswith("ERRO:"):
        print(f"-- Porta 5000 (motor): NÃO abriu: {explicar_erro(crua)}")
    else:
        print("-- Porta 5000 (motor): ABERTA, mas não respondeu ao pedido da hora:")
        for linha in crua.splitlines()[:8]:
            print(f"     {linha}")
FIM
echo
echo "Copie tudo isto e mande para o Claude."
