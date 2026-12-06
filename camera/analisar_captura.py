#!/usr/bin/env python3
"""
Lê uma captura de rede feita com o PCAPdroid enquanto o app Yoosee gira a câmera,
e mostra de forma resumida o que o app mandou para a câmera.

A captura fica só no celular: este programa não envia nada para lugar nenhum.

Uso:
    python analisar_captura.py ~/storage/downloads/ARQUIVO.pcap
    python analisar_captura.py ARQUIVO.pcap --fluxo 3      # detalhes de um fluxo da lista
    python analisar_captura.py ARQUIVO.pcap --ip 192.168.0.116

Aceita .pcap e .pcapng. Um relatório completo fica em
~/.camera-cachorrinhas/captura_detalhada.txt
"""

import argparse
import collections
import datetime
import ipaddress
import json
import os
import struct
import sys

PASTA = os.path.expanduser("~/.camera-cachorrinhas")
ARQ_CONFIG = os.path.join(PASTA, "config.json")
ARQ_DETALHE = os.path.join(PASTA, "captura_detalhada.txt")
LIMITE_TELA = 60        # pacotes mostrados por fluxo na tela

Pacote = collections.namedtuple("Pacote", "t origem porta_origem destino porta_destino proto dados")


# ----------------------------------------------------------------------------
# Leitura do arquivo
# ----------------------------------------------------------------------------

def _ip_de_quadro(linktype, quadro):
    """Devolve os bytes do pacote IP dentro do quadro, ou None."""
    if linktype in (101, 228, 229, 12, 14):          # IP puro (o PCAPdroid usa este)
        return quadro
    if linktype == 1:                                # Ethernet
        tipo, resto = struct.unpack("!H", quadro[12:14])[0], quadro[14:]
        while tipo == 0x8100 and len(resto) >= 4:    # VLAN
            tipo, resto = struct.unpack("!H", resto[2:4])[0], resto[4:]
        return resto if tipo in (0x0800, 0x86DD) else None
    if linktype == 113:                              # Linux "cooked"
        return quadro[16:]
    if linktype == 276:                              # Linux "cooked" v2
        return quadro[20:]
    if linktype == 0:                                # loopback BSD
        return quadro[4:]
    return None


def ler_pcap(dados):
    magica = dados[:4]
    if magica in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        fim = "<"
    elif magica in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        fim = ">"
    else:
        raise ValueError("não é um arquivo pcap")
    nano = magica in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d")
    linktype = struct.unpack(fim + "I", dados[20:24])[0] & 0xFFFF
    pos = 24
    while pos + 16 <= len(dados):
        s, frac, incl, _ = struct.unpack(fim + "IIII", dados[pos:pos + 16])
        pos += 16
        quadro = dados[pos:pos + incl]
        pos += incl
        yield s + frac / (1e9 if nano else 1e6), _ip_de_quadro(linktype, quadro)


def ler_pcapng(dados):
    pos, fim = 0, "<"
    interfaces = []          # (linktype, divisor do tempo)
    while pos + 12 <= len(dados):
        if dados[pos:pos + 4] == b"\x0a\x0d\x0d\x0a":
            fim = "<" if dados[pos + 8:pos + 12] == b"\x4d\x3c\x2b\x1a" else ">"
            interfaces = []
        tipo, tamanho = struct.unpack(fim + "II", dados[pos:pos + 8])
        if tamanho < 12:
            break
        corpo = dados[pos + 8:pos + tamanho - 4]
        if tipo == 1:                                   # descrição da interface
            linktype = struct.unpack(fim + "H", corpo[:2])[0]
            divisor = 1e6
            op = 8
            while op + 4 <= len(corpo):
                codigo, comp = struct.unpack(fim + "HH", corpo[op:op + 4])
                if codigo == 0:
                    break
                if codigo == 9 and comp >= 1:
                    v = corpo[op + 4]
                    divisor = 2 ** (v & 0x7F) if v & 0x80 else 10 ** v
                op += 4 + comp + (-comp % 4)
            interfaces.append((linktype, divisor))
        elif tipo == 6 and interfaces:                  # pacote
            iface, alto, baixo, incl = struct.unpack(fim + "IIII", corpo[:16])
            linktype, divisor = interfaces[min(iface, len(interfaces) - 1)]
            quadro = corpo[20:20 + incl]
            yield ((alto << 32) | baixo) / divisor, _ip_de_quadro(linktype, quadro)
        elif tipo == 3 and interfaces:                  # pacote simples
            incl = struct.unpack(fim + "I", corpo[:4])[0]
            yield None, _ip_de_quadro(interfaces[0][0], corpo[4:4 + incl])
        pos += tamanho


def decodificar_ip(ip):
    if not ip:
        return None
    versao = ip[0] >> 4
    if versao == 4:
        cab = (ip[0] & 0x0F) * 4
        total = struct.unpack("!H", ip[2:4])[0] or len(ip)
        proto = ip[9]
        origem, destino = str(ipaddress.IPv4Address(ip[12:16])), str(ipaddress.IPv4Address(ip[16:20]))
        carga = ip[cab:total]
    elif versao == 6:
        proto = ip[6]
        origem, destino = str(ipaddress.IPv6Address(ip[8:24])), str(ipaddress.IPv6Address(ip[24:40]))
        carga = ip[40:]
    else:
        return None
    if proto == 17 and len(carga) >= 8:
        po, pd = struct.unpack("!HH", carga[:4])
        return origem, po, destino, pd, "UDP", carga[8:]
    if proto == 6 and len(carga) >= 20:
        po, pd = struct.unpack("!HH", carga[:4])
        cab_tcp = (carga[12] >> 4) * 4
        return origem, po, destino, pd, "TCP", carga[cab_tcp:]
    return None


def ler_captura(caminho):
    with open(caminho, "rb") as f:
        dados = f.read()
    leitor = ler_pcapng if dados[:4] == b"\x0a\x0d\x0d\x0a" else ler_pcap
    pacotes, ultimo_t = [], 0.0
    for t, ip in leitor(dados):
        t = ultimo_t if t is None else t
        ultimo_t = t
        campos = decodificar_ip(ip)
        if campos:
            pacotes.append(Pacote(t, *campos))
    return pacotes


# ----------------------------------------------------------------------------
# Resumo
# ----------------------------------------------------------------------------

def eh_local(ip):
    try:
        e = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return e.is_private or e.is_link_local


def ip_do_celular(pacotes):
    contagem = collections.Counter()
    for p in pacotes:
        contagem[p.origem] += 1
        contagem[p.destino] += 1
    return contagem.most_common(1)[0][0] if contagem else None


def montar_fluxos(pacotes, celular):
    fluxos = collections.OrderedDict()
    for p in pacotes:
        if p.origem == celular:
            chave, saindo = (p.proto, p.porta_origem, p.destino, p.porta_destino), True
        else:
            chave, saindo = (p.proto, p.porta_destino, p.origem, p.porta_origem), False
        fluxos.setdefault(chave, []).append((p, saindo))
    return fluxos


def hexa(dados, limite=48):
    parte = dados[:limite]
    texto = "".join(chr(b) if 32 <= b < 127 else "." for b in parte)
    return f"{parte.hex(' ')}{' …' if len(dados) > limite else ''}  |{texto}|"


def rajadas(itens, pausa=1.5):
    """Agrupa os pacotes em rajadas separadas por pelo menos 'pausa' segundos parados."""
    grupos, atual, anterior = [], [], None
    for p, saindo in itens:
        if anterior is not None and p.t - anterior > pausa:
            grupos.append(atual)
            atual = []
        atual.append((p, saindo))
        anterior = p.t
    if atual:
        grupos.append(atual)
    return grupos


def tipo_de(dados):
    return (len(dados), dados[:4].hex(" "))


def descrever_fluxo(n, chave, itens, inicio, completo):
    proto, porta_local, remoto, porta_remota = chave
    linhas = []
    saindo = [p for p, s in itens if s]
    chegando = [p for p, s in itens if not s]
    linhas.append(f"--- Fluxo {n}: {proto} porta {porta_local} <-> {remoto}:{porta_remota} "
                  f"({len(saindo)} saindo, {len(chegando)} chegando, "
                  f"{sum(len(p.dados) for p in chegando)} bytes chegando) ---")
    if completo:
        for p, s in itens:
            seta = "->" if s else "<-"
            linhas.append(f"    {p.t - inicio:7.2f} {seta} {len(p.dados):5d}  {hexa(p.dados, 64 if s else 16)}")
        return linhas
    if not saindo:
        return linhas
    # Tipos de pacote que o app manda (tamanho + começo). Os que só aparecem quando
    # você segura a seta são os comandos do motor.
    tipos = collections.OrderedDict()
    for p in saindo:
        tipos.setdefault(tipo_de(p.dados), []).append(p)
    linhas.append("  Tipos de pacote que o app mandou:")
    for (tam, comeco), lista in sorted(tipos.items(), key=lambda kv: kv[1][0].t)[:30]:
        momentos = sorted({int(p.t - inicio) for p in lista})
        txt = ", ".join(str(m) for m in momentos[:12]) + (" ..." if len(momentos) > 12 else "")
        linhas.append(f"    {len(lista):4d}x  {tam:5d} bytes  começa {comeco}  nos segundos: {txt}")
    linhas.append("  Linha do tempo (só o que o app mandou):")
    for g, grupo in enumerate(rajadas([(p, True) for p in saindo]), 1):
        linhas.append(f"  Rajada {g}: {grupo[0][0].t - inicio:.1f} s a {grupo[-1][0].t - inicio:.1f} s, "
                      f"{len(grupo)} pacotes")
        mostrados, repetido, anterior = 0, 0, None
        for p, _ in grupo:
            assinatura = p.dados
            if assinatura == anterior:
                repetido += 1
                continue
            if repetido:
                linhas.append(f"      (igual ao de cima mais {repetido}x)")
                repetido = 0
            anterior = assinatura
            mostrados += 1
            if mostrados > LIMITE_TELA:
                continue
            linhas.append(f"    {p.t - inicio:7.2f} -> {len(p.dados):4d}  {hexa(p.dados, 40)}")
        if repetido:
            linhas.append(f"      (igual ao de cima mais {repetido}x)")
        if mostrados > LIMITE_TELA:
            linhas.append(f"    ... (mais {mostrados - LIMITE_TELA} no relatório completo)")
    return linhas


def mostrar_tipo(ordem, numeros, fluxos_pedidos, ip_camera, tipo, inicio):
    """Mostra inteiros os pacotes enviados de um tipo, e quais bytes mudam entre eles."""
    comeco = bytes.fromhex(tipo.replace(" ", ""))
    for chave, itens in ordem:
        if fluxos_pedidos and numeros[chave] not in fluxos_pedidos:
            continue
        if not fluxos_pedidos and chave[2] != ip_camera:
            continue
        pacotes = [p for p, saindo in itens if saindo and p.dados.startswith(comeco)]
        if not pacotes:
            continue
        print(f"--- Fluxo {numeros[chave]}: {len(pacotes)} pacotes enviados começando com {tipo} ---")
        tamanho = max(len(p.dados) for p in pacotes)
        muda = [i for i in range(tamanho)
                if len({p.dados[i] if i < len(p.dados) else None for p in pacotes}) > 1]
        modelo = " ".join(".." if i in muda else f"{pacotes[0].dados[i]:02x}"
                          for i in range(len(pacotes[0].dados)))
        print(f"Bytes que mudam (posições): {muda}")
        print(f"Modelo (.. = muda):\n  {modelo}")
        print("Pacotes (tempo, bytes que mudam):")
        anterior = None
        for p in pacotes:
            variaveis = " ".join(f"{p.dados[i]:02x}" if i < len(p.dados) else "--" for i in muda)
            if variaveis == anterior:
                continue
            anterior = variaveis
            print(f"  {p.t - inicio:7.2f}  {variaveis}")
        for g, grupo in enumerate(rajadas([(p, True) for p in pacotes], pausa=3), 1):
            p = grupo[0][0]
            print(f"Rajada {g} ({p.t - inicio:.1f} s a {grupo[-1][0].t - inicio:.1f} s, {len(grupo)} pacotes),"
                  f" primeiro inteiro:\n  {p.dados.hex(' ')}")
        print()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("arquivo")
    parser.add_argument("--ip", help="IP da câmera (padrão: o do config.json)")
    parser.add_argument("--fluxo", type=int, action="append", help="mostra este fluxo da lista em detalhe")
    parser.add_argument("--tipo", help='mostra inteiros os pacotes enviados que começam assim (ex.: "c0 10 02 0d")')
    args = parser.parse_args()

    ip_camera = args.ip
    if not ip_camera and os.path.exists(ARQ_CONFIG):
        with open(ARQ_CONFIG, encoding="utf-8") as f:
            ip_camera = json.load(f).get("ip")

    try:
        pacotes = ler_captura(os.path.expanduser(args.arquivo))
    except (OSError, ValueError, struct.error) as e:
        print(f"Não consegui ler a captura: {e}")
        sys.exit(1)
    if not pacotes:
        print("A captura não tem pacotes. O PCAPdroid estava capturando o app Yoosee?")
        sys.exit(1)

    pacotes.sort(key=lambda p: p.t)
    inicio = pacotes[0].t
    celular = ip_do_celular(pacotes)
    fluxos = montar_fluxos(pacotes, celular)
    ordem = sorted(fluxos.items(), key=lambda kv: -len(kv[1]))
    numeros = {chave: n for n, (chave, _) in enumerate(ordem, 1)}

    saida = []
    hora = datetime.datetime.fromtimestamp(inicio).strftime("%H:%M:%S")
    saida.append(f"Captura: {len(pacotes)} pacotes em {pacotes[-1].t - inicio:.0f} s (começou {hora}); "
                 f"celular = {celular}; câmera = {ip_camera or '?'}")
    saida.append("")
    saida.append("Fluxos (do mais movimentado):")
    for chave, itens in ordem[:25]:
        proto, porta_local, remoto, porta_remota = chave
        marca = "  <== CÂMERA" if remoto == ip_camera else ("  (rede de casa)" if eh_local(remoto) else "")
        saem = sum(1 for _, s in itens if s)
        bytes_ = sum(len(p.dados) for p, _ in itens)
        saida.append(f"  {numeros[chave]:3d}) {proto} {porta_local:5d} <-> {remoto}:{porta_remota}  "
                     f"{saem} saem / {len(itens) - saem} chegam, {bytes_} bytes, "
                     f"{len(rajadas(itens))} rajada(s){marca}")
    if len(ordem) > 25:
        saida.append(f"  ... e mais {len(ordem) - 25} fluxos pequenos")

    if args.tipo:
        mostrar_tipo(ordem, numeros, args.fluxo, ip_camera, args.tipo, inicio)
        return

    escolhidos = []
    if args.fluxo:
        escolhidos = [ordem[n - 1] for n in args.fluxo if 0 < n <= len(ordem)]
    else:
        escolhidos = [kv for kv in ordem if kv[0][2] == ip_camera]
        if not escolhidos:
            saida.append("")
            saida.append("Nenhum fluxo direto com a câmera: o app deve estar passando pelo servidor do Yoosee.")
            escolhidos = [kv for kv in ordem if kv[0][0] == "UDP"][:2] or ordem[:2]
    for chave, itens in escolhidos:
        saida.append("")
        saida += descrever_fluxo(numeros[chave], chave, itens, inicio, completo=False)

    print("\n".join(saida))

    detalhe = []
    for chave, itens in ordem:
        detalhe += descrever_fluxo(numeros[chave], chave, itens, inicio, completo=True) + [""]
    os.makedirs(PASTA, exist_ok=True)
    with open(ARQ_DETALHE, "w", encoding="utf-8") as f:
        f.write("\n".join(saida[:len(ordem[:25]) + 4]) + "\n\n" + "\n".join(detalhe))
    print()
    print(f"Relatório completo (todos os fluxos) em {ARQ_DETALHE}")


if __name__ == "__main__":
    main()
