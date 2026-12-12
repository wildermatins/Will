#!/data/data/com.termux/files/usr/bin/bash
# Confere, de uma vez, por que a central não consegue falar com a câmera.
# Só olha o celular e testa as 2 portas que a central usa (não varre a rede).
# Uso:  bash ~/Will/camera/diagnostico.sh            (usa o IP salvo na central)
#       bash ~/Will/camera/diagnostico.sh 192.168.0.101

IP="$1"
if [ -z "$IP" ]; then
    IP=$(python -c "import json,os;print(json.load(open(os.path.expanduser('~/.camera-cachorrinhas/config.json')))['ip'])" 2>/dev/null)
fi
[ -z "$IP" ] && { echo "Diga o IP: bash diagnostico.sh 192.168.0.101"; exit 1; }

command -v ip >/dev/null 2>&1 || pkg install -y iproute2 >/dev/null 2>&1   # só na 1ª vez
echo "=== Diagnóstico da conexão com a câmera ($IP) ==="
echo
echo "-- Programas da central rodando agora:"
pgrep -af "central.py|mediamtx|ffmpeg" | grep -v pgrep || echo "   nenhum"
echo
echo "-- VPN ligada no celular (Tailscale, PCAPdroid...):"
ip -o addr 2>/dev/null | grep -E ": (tun|ppp|wg)" | awk '{print "   " $2, $4}' || true
ip -o addr 2>/dev/null | grep -qE ": (tun|ppp|wg)" || echo "   nenhuma visível"
echo
echo "-- Por onde o celular manda os pacotes para a câmera:"
ip route get "$IP" 2>&1 | head -2 | sed 's/^/   /'
echo
echo "-- Ping na câmera:"
ping -c 3 -W 2 "$IP" 2>&1 | tail -3 | sed 's/^/   /'
echo
for porta in 554 5000; do
    nome=$([ "$porta" = 554 ] && echo "vídeo" || echo "motor")
    if timeout 5 bash -c "exec 3<>/dev/tcp/$IP/$porta" 2>"${TMPDIR:-/tmp}/diag_erro_$$"; then
        echo "-- Porta $porta ($nome): ABERTA"
    else
        echo "-- Porta $porta ($nome): NÃO abriu ($(tr -d "\n" < "${TMPDIR:-/tmp}/diag_erro_$$" | sed "s/.*: //"; true))"
    fi
    rm -f "${TMPDIR:-/tmp}/diag_erro_$$"
done
echo
echo "Copie tudo isto e mande para o Claude."
