#!/usr/bin/env python3
"""
Troca a chave do rclone pela chave própria do Google Drive.

Lê o arquivo client_secret_*.json baixado do Google Cloud (pasta Downloads do celular),
coloca o client_id e o client_secret no remoto "drive" do rclone e refaz a autorização
no navegador.

Uso (no Termux do S20 FE):
    python configurar_drive.py
    python configurar_drive.py --arquivo ~/storage/downloads/client_secret_XXXX.json
"""

import argparse
import configparser
import glob
import json
import os
import shutil
import subprocess
import sys

REMOTO = "drive"
ESCOPO = "drive.file"
CONFIG_CENTRAL = os.path.expanduser("~/.camera-cachorrinhas/config.json")


def achar_json(caminho):
    if caminho:
        return os.path.expanduser(caminho)
    pastas = ["~/storage/downloads", "~/storage/shared/Download", "~/storage/shared/Downloads", "."]
    candidatos = []
    for pasta in pastas:
        candidatos += glob.glob(os.path.join(os.path.expanduser(pasta), "client_secret*.json"))
    if not candidatos:
        return None
    return max(candidatos, key=os.path.getmtime)  # o mais recente


def ler_chave(caminho):
    with open(caminho, encoding="utf-8") as f:
        dados = json.load(f)
    bloco = dados.get("installed") or dados.get("web") or {}
    client_id, secret = bloco.get("client_id"), bloco.get("client_secret")
    if not client_id or not secret:
        raise ValueError("o arquivo não tem client_id e client_secret")
    return client_id, secret


def arquivo_config_rclone(rclone):
    r = subprocess.run([rclone, "config", "file"], capture_output=True, text=True, check=True)
    linhas = [l.strip() for l in r.stdout.splitlines() if l.strip()]
    return linhas[-1]


def pasta_do_drive():
    try:
        with open(CONFIG_CENTRAL, encoding="utf-8") as f:
            return json.load(f).get("gravacao", {}).get("pasta_drive", "Cachorrinhas")
    except (OSError, ValueError):
        return "Cachorrinhas"


def renomear_pasta_antiga(rclone):
    """Com a chave nova (drive.file), o rclone deixa de enxergar a pasta criada com a chave
    antiga e criaria outra com o mesmo nome. Renomeamos a antiga enquanto ainda dá."""
    pasta = pasta_do_drive()
    nova = f"{pasta} (chave antiga)"
    r = subprocess.run([rclone, "lsf", f"{REMOTO}:", "--dirs-only"], capture_output=True, text=True, timeout=120)
    if r.returncode != 0 or f"{pasta}/" not in r.stdout.splitlines():
        return None
    r = subprocess.run([rclone, "moveto", f"{REMOTO}:{pasta}", f"{REMOTO}:{nova}"],
                       capture_output=True, text=True, timeout=300)
    return nova if r.returncode == 0 else None


def main():
    parser = argparse.ArgumentParser(description="Coloca a chave própria do Google Drive no rclone.")
    parser.add_argument("--arquivo", help="caminho do client_secret_*.json")
    parser.add_argument("--pular-autorizacao", action="store_true", help=argparse.SUPPRESS)  # para testes
    args = parser.parse_args()

    rclone = shutil.which("rclone")
    if not rclone:
        print("O rclone não está instalado. Rode: pkg install -y rclone")
        return 1

    caminho = achar_json(args.arquivo)
    if not caminho:
        print("Não achei o arquivo client_secret_....json na pasta Downloads do celular.")
        print("Baixe o arquivo para o celular e rode de novo, ou use --arquivo CAMINHO.")
        return 1
    try:
        client_id, secret = ler_chave(caminho)
    except (OSError, ValueError) as e:
        print(f"Não consegui ler {caminho}: {e}")
        return 1
    print(f"Chave encontrada em: {caminho}")
    print(f"Client ID: {client_id[:12]}...{client_id[-28:]}")

    conf = arquivo_config_rclone(rclone)
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str  # manter os nomes como o rclone escreve
    if os.path.exists(conf):
        cp.read(conf, encoding="utf-8")

    if cp.has_section(REMOTO) and cp.get(REMOTO, "client_id", fallback="") == client_id:
        print("O rclone já está usando essa chave.")
    else:
        if cp.has_section(REMOTO) and cp.get(REMOTO, "token", fallback=""):
            print("Renomeando a pasta criada com a chave antiga (para não ficarem duas com o mesmo nome)...")
            nova = renomear_pasta_antiga(rclone)
            if nova:
                print(f"  Pasta antiga agora se chama \"{nova}\" no Drive. Pode apagar quando quiser.")
            else:
                print("  Não deu para renomear (sem problema: talvez apareçam duas pastas com o mesmo nome).")

        if os.path.exists(conf):
            copia = conf + ".antes-da-chave-propria"
            shutil.copy2(conf, copia)
            os.chmod(copia, 0o600)
            print(f"Cópia da configuração antiga: {copia}")
        if not cp.has_section(REMOTO):
            cp.add_section(REMOTO)
            cp.set(REMOTO, "type", "drive")
        cp.set(REMOTO, "client_id", client_id)
        cp.set(REMOTO, "client_secret", secret)
        cp.set(REMOTO, "scope", ESCOPO)
        if cp.has_option(REMOTO, "token"):
            cp.remove_option(REMOTO, "token")  # a autorização antiga era da chave antiga
        os.makedirs(os.path.dirname(conf), exist_ok=True)
        fd = os.open(conf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            cp.write(f)
        os.chmod(conf, 0o600)  # só o Termux lê (o arquivo já podia existir com outra permissão)
        print("Chave própria gravada no rclone.")

    if args.pular_autorizacao:
        return 0

    print("""
Agora a autorização no navegador:
  - Quando perguntar "Use web browser to automatically authenticate", responda y
  - Copie o link http://127.0.0.1:53682/auth?... e abra no Chrome deste celular
  - Entre na sua conta. Se aparecer "O Google não verificou este app":
    toque em "Avançado" e depois em "Acessar Camera das Cachorrinhas (não seguro)"
    (é o seu próprio app; o aviso aparece porque ele não foi enviado para verificação)
  - Toque em Continuar/Permitir
""")
    r = subprocess.run([rclone, "config", "reconnect", f"{REMOTO}:"])
    if r.returncode != 0:
        print("A autorização não terminou. Rode de novo: python configurar_drive.py")
        return 2

    print("Testando o acesso ao Drive...")
    r = subprocess.run([rclone, "lsd", f"{REMOTO}:"], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        print("O Drive não respondeu como esperado:")
        print((r.stderr or "").strip()[-500:])
        return 3
    print("Pronto! O rclone agora usa a sua chave própria.")

    resposta = input(f"\nApagar o arquivo da chave do celular ({os.path.basename(caminho)})? [S/n]: ")
    if resposta.strip().lower() in ("", "s", "sim", "y"):
        os.remove(caminho)
        print("Arquivo apagado do celular.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
