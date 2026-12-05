#!/data/data/com.termux/files/usr/bin/bash
# Impede o Android (12 e 13) de matar a central ("Process completed (signal 9)").
# Faz tudo sozinho; você só digita a porta e o código que aparecem na tela de
# "Depuração sem fio". Uso:  bash ~/Will/camera/liberar_termux.sh

set -u
echo
echo "=== Liberar o Termux para a central não cair ==="
echo

if ! command -v adb >/dev/null 2>&1; then
    echo "Instalando a ferramenta (só na primeira vez)..."
    pkg install -y android-tools >/dev/null 2>&1 || { echo "Não consegui instalar. Rode: pkg install android-tools"; exit 1; }
fi

pronto() {
    adb devices 2>/dev/null | grep -q "device$"
}

if ! pronto; then
    cat <<'TXT'
Faça assim (deixe esta tela aberta ao lado, em tela dividida):
  1. Configurações > Opções do desenvolvedor > Depuração sem fio: LIGUE
  2. Toque em cima de "Depuração sem fio" para entrar
  3. Toque em "Parear dispositivo com código de pareamento"
     Vai aparecer um código de 6 números e um endereço terminando em :NÚMERO

TXT
    read -r -p "Digite o NÚMERO depois dos dois-pontos (ex.: 41234): " porta_par
    read -r -p "Digite o código de 6 números: " codigo
    adb pair "127.0.0.1:${porta_par}" "${codigo}" || { echo; echo "Não pareou. Confira os números e rode de novo."; exit 1; }
    sleep 2
    # Depois de parear, o próprio celular anuncia a porta de conexão.
    porta=$(adb mdns services 2>/dev/null | grep -o "_adb-tls-connect._tcp[^0-9]*[0-9.]*:[0-9]*" | grep -o "[0-9]*$" | head -1)
    if [ -n "${porta}" ]; then
        adb connect "127.0.0.1:${porta}" >/dev/null 2>&1
    fi
    if ! pronto; then
        echo
        echo "Quase lá. Na tela 'Depuração sem fio' aparece 'Endereço IP e porta'"
        echo "(outro número, diferente do pareamento)."
        read -r -p "Digite o número depois dos dois-pontos: " porta
        adb connect "127.0.0.1:${porta}"
    fi
fi

if ! pronto; then
    echo "Não consegui conectar. Desligue e ligue a Depuração sem fio e rode de novo."
    exit 1
fi

echo "Conectado. Liberando..."
adb shell "/system/bin/device_config set_sync_disabled_for_tests persistent" >/dev/null 2>&1
adb shell "/system/bin/device_config put activity_manager max_phantom_processes 2147483647" >/dev/null 2>&1
adb shell "settings put global settings_enable_monitor_phantom_procs false" >/dev/null 2>&1
adb shell "dumpsys deviceidle whitelist +com.termux" >/dev/null 2>&1   # bateria sem restrição

valor=$(adb shell "/system/bin/device_config get activity_manager max_phantom_processes" 2>/dev/null | tr -d '\r')
echo
if [ "${valor}" = "2147483647" ]; then
    echo "PRONTO! O Android não vai mais matar a central."
    echo "Pode desligar a Depuração sem fio."
else
    echo "Não confirmou (resposta: '${valor}'). Me mande esta tela."
fi
