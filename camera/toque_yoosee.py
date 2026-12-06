#!/usr/bin/env python3
"""Gira a câmera pelo app Yoosee, "tocando" na tela do próprio S20 FE.

O comando do app Yoosee vai criptografado (blocos de 8 bytes que mudam a cada
conexão), então não dá para copiar e mandar direto. Em vez disso, a central
aperta as setas do app, como se fosse o seu dedo, pela Depuração sem fio (adb).
Assim o giro fica tão rápido quanto no app.

Passo 1, ensinar onde ficam as setas (só uma vez):
    python toque_yoosee.py
Passo 2, ver a câmera girar sozinha pelo app:
    python toque_yoosee.py --testar

O que ele aprende fica em ~/.camera-cachorrinhas/toque_yoosee.json (só no celular).
"""

import json
import os
import re
import subprocess
import sys
import threading
import time

PASTA = os.path.expanduser("~/.camera-cachorrinhas")
ARQUIVO = os.path.join(PASTA, "toque_yoosee.json")
SEGUNDOS_GRAVANDO = 25
LADOS = (("direita", "DIREITA"), ("esquerda", "ESQUERDA"))


def adb(*args, timeout=10):
    try:
        r = subprocess.run(["adb", *args], capture_output=True, text=True, timeout=timeout)
        return r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def conectado():
    return any(l.strip().endswith("device") for l in adb("devices").splitlines()[1:])


def conectar():
    """Liga o adb ao próprio celular. O pareamento já foi feito pelo liberar_termux.sh."""
    if conectado():
        return True
    adb("start-server", timeout=20)
    for _ in range(4):   # o celular demora uns segundos para anunciar a porta
        for porta in re.findall(r"_adb-tls-connect\._tcp\S*\s+[\d.]+:(\d+)", adb("mdns", "services")):
            adb("connect", f"127.0.0.1:{porta}")
            if conectado():
                return True
        time.sleep(1.5)
    adb("connect", "127.0.0.1:5555")
    if conectado():
        return True
    if sys.stdin.isatty():
        print("Não achei a porta sozinho. Abra Configurações > Opções do desenvolvedor >")
        print("Depuração sem fio (toque em cima do nome). Lá aparece 'Endereço IP e porta',")
        print("por exemplo 192.168.0.117:37123.")
        porta = input("Digite só o número depois dos dois-pontos: ").strip()
        if porta.isdigit():
            print(adb("connect", f"127.0.0.1:{porta}").strip())
    return conectado()


def tela_natural():
    m = re.search(r"Physical size:\s*(\d+)x(\d+)", adb("shell", "wm", "size"))
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    return min(w, h), max(w, h)   # em pé


def achar_toque():
    """Acha o arquivo /dev/input do toque e o maior valor de X e Y que ele manda."""
    texto = adb("shell", "getevent", "-lp", timeout=15)
    dispositivo = None
    achados = {}
    for linha in texto.splitlines():
        m = re.match(r"add device \d+:\s*(\S+)", linha)
        if m:
            dispositivo = m.group(1)
            continue
        m = re.search(r"ABS_MT_POSITION_([XY])\s*:.*max\s+(\d+)", linha)
        if m and dispositivo:
            achados.setdefault(dispositivo, {})[m.group(1)] = int(m.group(2))
    for disp, eixos in achados.items():
        if "X" in eixos and "Y" in eixos:
            return disp, eixos["X"], eixos["Y"]
    return None


def rotacao_agora():
    """0, 1, 2 ou 3 (em pé, deitado, de cabeça para baixo, deitado do outro lado)."""
    m = re.search(r"SurfaceOrientation:\s*(\d)", adb("shell", "dumpsys", "input", timeout=5))
    if m:
        return int(m.group(1))
    m = re.search(r"mCurrentRotation=(?:ROTATION_)?(\d+)", adb("shell", "dumpsys", "window", "displays", timeout=5))
    if m:
        v = int(m.group(1))
        return {0: 0, 90: 1, 180: 2, 270: 3}.get(v, v if v < 4 else 0)
    return 0


def gravar_gestos(disp, segundos):
    os.makedirs(PASTA, exist_ok=True)
    """Grava os toques por alguns segundos. Devolve [(inicio, fim, [(x, y), ...]), ...]."""
    # "-tt" abre um terminal no celular: sem ele o getevent guarda as linhas e só
    # entrega no fim (aí não chega nada). Lê todos os aparelhos de toque, não só um.
    # stdin=DEVNULL: assim o adb não mexe no teclado do Termux (antes ele travava o Enter).
    proc = subprocess.Popen(["adb", "shell", "-tt", "getevent", "-lt"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    rotacoes = []          # (hora, rotação), para saber se o app estava deitado
    parar = threading.Event()

    def olhar_rotacao():
        while not parar.is_set():
            rotacoes.append((time.time(), rotacao_agora()))
            parar.wait(1.0)

    threading.Thread(target=olhar_rotacao, daemon=True).start()
    linhas = []

    def ler():
        for linha in proc.stdout:
            linhas.append((time.time(), linha))

    leitor = threading.Thread(target=ler, daemon=True)
    leitor.start()
    fim = time.time() + segundos
    while time.time() < fim:
        restante = int(fim - time.time())
        print(f"\r  gravando... {restante:2d} s ", end="", flush=True)
        time.sleep(0.5)
    print()
    parar.set()
    proc.terminate()
    leitor.join(2)
    if sys.stdin.isatty():
        subprocess.run(["stty", "sane"], stderr=subprocess.DEVNULL)   # garante o teclado normal

    gestos, atual, x, y = [], None, None, None
    for hora, linha in linhas:
        if "ABS_MT_TRACKING_ID" in linha:
            valor = linha.split()[-1]
            if valor.lower() == "ffffffff":
                if atual and atual[2]:
                    gestos.append((atual[0], hora, atual[2]))
                atual = None
            else:
                atual = (hora, None, [])
        elif "ABS_MT_POSITION_X" in linha:
            x = int(linha.split()[-1], 16)
        elif "ABS_MT_POSITION_Y" in linha:
            y = int(linha.split()[-1], 16)
        elif "SYN_REPORT" in linha and atual is not None and x is not None and y is not None:
            atual[2].append((x, y))
    try:
        with open(os.path.join(PASTA, "toque_yoosee_bruto.txt"), "w") as f:
            f.writelines(l for _, l in linhas[:3000])
    except OSError:
        pass
    return gestos, rotacoes, len(linhas)


def para_tela(xr, yr, max_x, max_y, larg, alt, rot):
    """Converte o número cru do toque para o ponto da tela que o 'input swipe' usa."""
    xn = xr * larg / (max_x + 1)
    yn = yr * alt / (max_y + 1)
    if rot == 1:
        return yn, larg - xn
    if rot == 2:
        return larg - xn, alt - yn
    if rot == 3:
        return alt - yn, xn
    return xn, yn


def ensinar():
    print("\n=== Ensinar onde ficam as setas do app Yoosee ===\n")
    if not conectar():
        print("A Depuração sem fio não está conectada.")
        print("Ligue em Configurações > Opções do desenvolvedor > Depuração sem fio")
        print("e rode de novo. Se pedir pareamento: bash ~/Will/camera/liberar_termux.sh")
        return 1
    tela = tela_natural()
    toque = achar_toque()
    if not tela or not toque:
        print("Não consegui ler a tela ou o toque do celular. Me mande esta tela.")
        return 1
    larg, alt = tela
    disp, max_x, max_y = toque
    salvo = {"tela": [larg, alt], "toque_max": [max_x, max_y]}

    for chave, nome in LADOS:
        print(f"Quando apertar Enter, você terá {SEGUNDOS_GRAVANDO} segundos para:")
        print("  1. abrir o app Yoosee na imagem da câmera (do jeito que você usa as setas)")
        print(f"  2. SEGURAR a seta da {nome} por uns 3 segundos, como sempre faz")
        print("  3. voltar para o Termux")
        input("Pronto? Enter... ")
        gestos, rotacoes, n = gravar_gestos(disp, SEGUNDOS_GRAVANDO)
        if not gestos:
            print(f"Não vi nenhum toque ({n} linhas recebidas). Me mande esta tela e o")
            print("resultado de:  head -40 ~/.camera-cachorrinhas/toque_yoosee_bruto.txt")
            return 1
        ini, fim, pontos = max(gestos, key=lambda g: g[1] - g[0])
        duracao = fim - ini
        meio = (ini + fim) / 2
        rot = min(rotacoes, key=lambda r: abs(r[0] - meio))[1] if rotacoes else 0
        a = para_tela(*pontos[0], max_x, max_y, larg, alt, rot)
        b = para_tela(*pontos[-1], max_x, max_y, larg, alt, rot)
        salvo[chave] = {"de": [round(a[0]), round(a[1])], "ate": [round(b[0]), round(b[1])],
                        "segundos": round(duracao, 2), "rotacao": rot}
        tipo = "segurou parado" if abs(a[0] - b[0]) + abs(a[1] - b[1]) < 40 else "arrastou o dedo"
        print(f"  Entendi: {tipo}, {duracao:.1f} s, ponto {salvo[chave]['de']}"
              f"{' até ' + str(salvo[chave]['ate']) if tipo == 'arrastou o dedo' else ''},"
              f" tela {'deitada' if rot in (1, 3) else 'em pé'}.\n")

    os.makedirs(PASTA, exist_ok=True)
    with open(ARQUIVO, "w") as f:
        json.dump(salvo, f, indent=2)
    print("Guardado. Agora teste:  python toque_yoosee.py --testar")
    return 0


def apertar(gesto, segundos):
    """Faz o mesmo gesto, segurando pelo tempo pedido."""
    (x1, y1), (x2, y2) = gesto["de"], gesto["ate"]
    ms = max(50, int(segundos * 1000))
    adb("shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(ms), timeout=ms / 1000 + 10)


def testar():
    try:
        with open(ARQUIVO) as f:
            salvo = json.load(f)
    except (OSError, ValueError):
        print("Ainda não ensinei as setas. Rode primeiro:  python toque_yoosee.py")
        return 1
    if not conectar():
        print("A Depuração sem fio não está conectada. Ligue e rode de novo.")
        return 1
    print("\n=== Teste: a central aperta as setas do Yoosee ===\n")
    print("Quando apertar Enter, abra o app Yoosee na imagem da câmera em até 10 segundos")
    print("e NÃO toque na tela. A câmera vai:")
    print("  - girar para a DIREITA por 1 segundo")
    print("  - esperar 3 segundos")
    print("  - girar para a ESQUERDA por 1 segundo")
    print("  - esperar 3 segundos")
    print("  - dar um toque rápido para a DIREITA")
    input("Pronto? Enter... ")
    for i in range(10, 0, -1):
        print(f"\r  começa em {i:2d} s ", end="", flush=True)
        time.sleep(1)
    print()
    for chave, segundos in (("direita", 1.0), ("esquerda", 1.0), ("direita", 0.1)):
        print(f"  {chave} por {segundos} s")
        t = time.time()
        apertar(salvo[chave], segundos)
        print(f"    (levou {time.time() - t:.2f} s)")
        time.sleep(3)
    print("\nPronto. Me conte: girou? Foi rápido como no app? Quanto girou em cada vez?")
    return 0


if __name__ == "__main__":
    sys.exit(testar() if "--testar" in sys.argv else ensinar())
