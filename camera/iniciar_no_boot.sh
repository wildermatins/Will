#!/data/data/com.termux/files/usr/bin/sh
# Liga a central sozinha quando o S20 FE liga (app Termux:Boot, da F-Droid).
# Instalação (uma vez):
#   mkdir -p ~/.termux/boot
#   cp ~/Will/camera/iniciar_no_boot.sh ~/.termux/boot/
#   chmod +x ~/.termux/boot/iniciar_no_boot.sh
# O que a central escreve fica em ~/central.log  (para ver: tail -f ~/central.log)
termux-wake-lock
sleep 30   # dá tempo para o Wi-Fi e o Tailscale conectarem
cd "$HOME/Will/camera" || exit 1
exec python central.py >> "$HOME/central.log" 2>&1
