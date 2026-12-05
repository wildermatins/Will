"""
Gravação por movimento e envio para o Google Drive (usado pela central.py).

Como funciona:
  1. "Memória curta": um ffmpeg grava o vídeo HD em pedaços de alguns segundos e
     guarda só os últimos minutos (para o vídeo começar um pouco ANTES do movimento).
  2. Detector: outro ffmpeg entrega o vídeo leve em tons de cinza, bem pequeno
     (160x90, 2 por segundo). Comparamos cada imagem com a anterior.
  3. Quando o movimento termina, juntamos os pedaços certos num MP4 com som (AAC).
  4. O vídeo vai para o Google Drive pelo rclone; se falhar, fica no celular e tenta de novo.
     Vídeos mais antigos que N dias são apagados do Drive.
"""

import collections
import datetime
import glob
import json
import os
import queue
import shutil
import subprocess
import threading
import time

try:
    from ia import separar
except ImportError:  # a IA é opcional
    def separar(achados):
        return list(achados), []

LARGURA, ALTURA = 160, 90
TAM_QUADRO = LARGURA * ALTURA
FORMATO_PEDACO = "%Y%m%d-%H%M%S"

PADRAO = {
    "ativo": True,
    "segundos_por_pedaco": 10,
    "segundos_antes": 5,            # quanto o vídeo começa antes do movimento
    "segundos_depois": 8,           # quanto continua depois do último movimento
    "fim_apos_segundos_parado": 10, # parado por esse tempo = fim do movimento
    "duracao_maxima": 120,          # vídeos longos são divididos
    "quadros_por_segundo": 2,
    "diferenca_pixel": 25,          # 0-255: quanto um ponto precisa mudar
    "fracao_minima": 0.008,         # 0,8% da imagem mudando = movimento
    "fracao_luz": 0.5,              # mais de 50% mudando de uma vez = mudança de luz
    "quadros_para_confirmar": 2,
    "minutos_de_memoria": 15,
    "rclone_remoto": "drive",
    "pasta_drive": "Cachorrinhas",
    "dias_no_drive": 14,
    "limite_local_mb": 2000,        # se o Drive ficar fora do ar, não lotar o celular
    "dias_no_celular": 3,           # cópia dos vídeos no S20 FE, para assistir pelo painel
    "limite_celular_mb": 5000,
    "enviar_sem_cachorro": True,    # com a IA: False = só vai para o Drive vídeo com cachorro ou pessoa
    "segundos_entre_ia": 1.0,       # com a IA: uma análise por segundo durante o movimento
}

LARGURA_IA, ALTURA_IA = 640, 360   # imagem do vídeo leve usada pela IA
TAM_QUADRO_IA = LARGURA_IA * ALTURA_IA * 3


def diferenca(quadro_a, quadro_b, limite=25):
    """Fração (0 a 1) dos pontos que mudaram entre dois quadros pequenos em tons de cinza."""
    mudou = sum(1 for a, b in zip(quadro_a, quadro_b) if a - b > limite or b - a > limite)
    return mudou / max(1, min(len(quadro_a), len(quadro_b)))


def _arquivos_para_enviar(pasta):
    return sorted(a for a in glob.glob(os.path.join(pasta, "*"))
                  if a.endswith((".mp4", ".jpg")) and ".parcial." not in a)


def _hora_do_pedaco(caminho):
    nome = os.path.splitext(os.path.basename(caminho))[0]
    try:
        return time.mktime(time.strptime(nome, FORMATO_PEDACO))
    except ValueError:
        return None


class Gravador:
    def __init__(self, config, entrada_hd, entrada_leve, pasta, log=print, ia=None):
        """entrada_hd/entrada_leve: argumentos de entrada do ffmpeg (ex.: ["-i", "rtsp://..."]).
        ia: DetectorIA (opcional) para saber se o movimento é de cachorro."""
        self.cfg = dict(PADRAO, **(config or {}))
        self.entrada_hd = entrada_hd
        self.entrada_leve = entrada_leve
        self.pasta_memoria = os.path.join(pasta, "memoria")
        self.pasta_videos = os.path.join(pasta, "gravacoes")     # fila para o Drive
        self.pasta_arquivo = os.path.join(pasta, "arquivo")      # cópia para assistir no painel
        self.log = log
        self.ffmpeg = shutil.which("ffmpeg")
        self.rclone = shutil.which("rclone")

        self.rodando = False
        self.ativo = bool(self.cfg["ativo"])
        self.trava = threading.Lock()
        self.processos = []
        self.fila_envio = queue.Queue()
        self.pendentes = []             # janelas (inicio, fim) esperando os pedaços fecharem
        self.evento = None
        self.seguidos = 0
        self.anterior = None
        self.ignorar_ate = 0.0
        self.ultima_fracao = 0.0
        self.ultimo_movimento = None    # hora (time.time) do último quadro com movimento
        self.ao_movimento = None        # função(inicio, cachorro) chamada no começo do movimento
                                        # (com a IA: quando o cachorro é visto)
        self.ia = ia
        self.fila_ia = queue.Queue(maxsize=1)
        self.ultima_ia = 0.0
        self.ultimo_cachorro = None     # hora em que a IA viu cachorro pela última vez
        self.ultima_deteccao = None
        self.ultima_pessoa = None       # hora em que a IA viu pessoa pela última vez
        self.ultimas_deteccoes = (0.0, [], (LARGURA_IA, ALTURA_IA))  # (hora, achados, tamanho) p/ acompanhar
        self.ao_vivo_ate = 0.0
        self.intervalo_ao_vivo = 0.4
        self.manter_evento_ate = 0.0    # o Acompanhar está girando: não encerra o vídeo nesse tempo          # painel aberto com os quadrados: a IA olha mesmo sem movimento
        self.videos_pessoa_hoje = collections.Counter()
        self.videos_cachorro_hoje = collections.Counter()
        self.descartados_hoje = collections.Counter()
        self.quadro_pequeno = None      # último quadro 160x90 cinza (bytes) e a hora dele
        self.quadro_hora = 0.0
        self.pressa_ate = 0.0           # a câmera acabou de voltar: reconecta o vídeo sem esperar muito
        self.quadro_rgb = None          # último quadro colorido 640x360 (só com a IA)
        self.erros = {}                 # parte -> última mensagem de erro
        self.ultimo_video = None
        self.videos_hoje = collections.Counter()
        self.estado_drive = "verificando"
        self.total_drive = None

    # ------------------------------------------------------------------ controle

    def iniciar(self):
        if not self.ffmpeg:
            self.erros["ffmpeg"] = "ffmpeg não instalado (pkg install ffmpeg)"
            self.log("Gravação desligada: " + self.erros["ffmpeg"])
            return False
        os.makedirs(self.pasta_memoria, exist_ok=True)
        os.makedirs(self.pasta_videos, exist_ok=True)
        os.makedirs(self.pasta_arquivo, exist_ok=True)
        for antigo in glob.glob(os.path.join(self.pasta_memoria, "*.mp4")):
            os.remove(antigo)  # pedaços de uma execução anterior já não servem
        for sobra in _arquivos_para_enviar(self.pasta_videos):
            self.fila_envio.put(sobra)  # vídeos e fotos que não chegaram a ser enviados
        self.rodando = True
        lacos = [self._laco_memoria, self._laco_detector, self._laco_montagem,
                 self._laco_envio, self._laco_manutencao_drive]
        if self.ia:
            lacos.append(self._laco_ia)
        for alvo in lacos:
            threading.Thread(target=alvo, daemon=True).start()
        return True

    def parar(self):
        self.rodando = False
        for p in list(self.processos):
            if p.poll() is None:
                p.terminate()

    def definir_ativo(self, ativo):
        with self.trava:
            self.ativo = bool(ativo)
            if not self.ativo and self.evento:
                self._fechar_evento(time.time())

    def definir_opcao(self, chave, valor):
        with self.trava:
            self.cfg[chave] = valor

    def ignorar_movimento(self, segundos, manter_gravacao=False):
        """Chamado quando o motor gira: a imagem inteira muda, mas não é movimento real.
        manter_gravacao=True (só o Acompanhar): o vídeo de quem está sendo seguido não é cortado."""
        with self.trava:
            self.ignorar_ate = max(self.ignorar_ate, time.time() + segundos)
            if manter_gravacao:
                self.manter_evento_ate = max(self.manter_evento_ate, time.time() + segundos)
            self.anterior = None
            self.seguidos = 0

    def estado(self):
        hoje = datetime.date.today().isoformat()
        ia = None
        if self.ia:
            hora = lambda t: time.strftime("%H:%M", time.localtime(t)) if t else None  # noqa: E731
            ia = {"ultimo_cachorro": hora(self.ultimo_cachorro),
                  "ultima_pessoa": hora(self.ultima_pessoa),
                  "cachorro_agora": bool(self.evento and self.evento.get("cachorro")),
                  "pessoa_agora": bool(self.evento and self.evento.get("pessoa")),
                  "videos_com_cachorro_hoje": self.videos_cachorro_hoje[hoje],
                  "videos_com_pessoa_hoje": self.videos_pessoa_hoje[hoje],
                  "descartados_hoje": self.descartados_hoje[hoje],
                  "enviar_sem_cachorro": bool(self.cfg["enviar_sem_cachorro"])}
        return {
            "ia": ia,
            "ativo": self.ativo,
            "gravando_agora": self.evento is not None,
            "movimento_agora": round(self.ultima_fracao * 100, 2),
            "videos_hoje": self.videos_hoje[hoje],
            "ultimo_video": self.ultimo_video,
            "fila_envio": self.fila_envio.qsize(),
            "drive": self.estado_drive,
            "total_drive": self.total_drive,
            "erros": dict(self.erros),
        }

    # ------------------------------------------------------------------ ffmpeg

    def _rodar(self, nome, cmd, leitor=None):
        """Roda um processo até ele terminar, guardando as últimas mensagens de erro."""
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE if leitor else subprocess.DEVNULL,
                                stderr=subprocess.PIPE)
        self.processos.append(proc)
        ultimas = collections.deque(maxlen=4)

        def drenar():
            for linha in proc.stderr:
                ultimas.append(linha.decode("utf-8", "replace").strip())

        dreno = threading.Thread(target=drenar, daemon=True)
        dreno.start()
        inicio = time.time()
        try:
            if leitor:
                leitor(proc.stdout)
            proc.wait()
        finally:
            dreno.join(timeout=2)
            self.processos.remove(proc)
        if self.rodando:
            msg = ultimas[-1] if ultimas else f"terminou (código {proc.returncode})"
            self.erros[nome] = msg
            self.log(f"[{nome}] parou: {msg}")
        return time.time() - inicio

    def _laco_com_reinicio(self, nome, cmd, leitor=None):
        time.sleep(4)  # dá tempo para o MediaMTX ficar pronto
        espera = 5
        while self.rodando:
            duracao = self._rodar(nome, cmd, leitor)
            if not self.rodando:
                break
            espera = 5 if duracao > 60 else min(espera * 2, 60)
            inicio = time.time()
            while self.rodando and time.time() - inicio < espera:
                if time.time() < self.pressa_ate and time.time() - inicio >= 3:
                    espera = 5  # a câmera voltou: tenta de novo já, e o intervalo volta ao começo
                    break
                time.sleep(0.5)

    def tentar_de_novo_logo(self, segundos=180):
        """A câmera acabou de voltar (ex.: reiniciou): reconecta o vídeo sem esperar o intervalo, que
        cresce até 1 minuto quando ela fica fora do ar. Se a imagem está parada, recomeça o ffmpeg."""
        self.pressa_ate = time.time() + segundos
        if time.time() - self.quadro_hora > 10:
            for p in list(self.processos):
                if p.poll() is None:
                    p.terminate()

    def _laco_memoria(self):
        c = self.cfg
        cmd = [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", *self.entrada_hd,
               "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy",
               "-c:a", "aac", "-ar", "16000", "-b:a", "32k",
               "-f", "segment", "-segment_time", str(c["segundos_por_pedaco"]),
               "-segment_format", "mp4", "-reset_timestamps", "1", "-strftime", "1",
               os.path.join(self.pasta_memoria, FORMATO_PEDACO + ".mp4")]
        self._laco_com_reinicio("memória", cmd)

    def _laco_detector(self):
        c = self.cfg
        if self.ia:
            # Com a IA o ffmpeg entrega a imagem colorida 640x360; o quadro pequeno em cinza
            # para o detector de movimento é calculado aqui, com o numpy.
            import numpy as np
            filtro, tamanho = f"fps={c['quadros_por_segundo']},scale={LARGURA_IA}:{ALTURA_IA}", TAM_QUADRO_IA
            formato = ["-pix_fmt", "rgb24"]
        else:
            filtro, tamanho = f"fps={c['quadros_por_segundo']},scale={LARGURA}:{ALTURA},format=gray", TAM_QUADRO
            formato = []
        cmd = [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", *self.entrada_leve,
               "-an", "-vf", filtro, "-f", "rawvideo", *formato, "pipe:1"]

        def ler(saida):
            while self.rodando:
                dados = saida.read(tamanho)
                if not dados or len(dados) < tamanho:
                    break
                self.erros.pop("detector", None)
                agora = time.time()
                if self.ia:
                    rgb = np.frombuffer(dados, np.uint8).reshape(ALTURA_IA, LARGURA_IA, 3)
                    fx, fy = LARGURA_IA // LARGURA, ALTURA_IA // ALTURA
                    cinza = rgb.mean(axis=2).reshape(ALTURA, fy, LARGURA, fx).mean(axis=(1, 3))
                    quadro = cinza.astype(np.uint8).tobytes()
                    self.quadro_rgb = rgb
                else:
                    quadro = dados
                self.quadro_pequeno, self.quadro_hora = quadro, agora
                self._analisar(quadro, agora)
                if self.ia:
                    self._talvez_analisar_ia(agora)

        self._laco_com_reinicio("detector", cmd, ler)

    # ------------------------------------------------------------------ IA

    def pedir_ia_ao_vivo(self, segundos=6, intervalo=0.4):
        """O painel está mostrando os quadrados (ou o Acompanhar está seguindo alguém): mantém a
        IA olhando por mais alguns segundos, uma vez a cada 'intervalo' segundos."""
        agora = time.time()
        if agora >= self.ao_vivo_ate or intervalo < self.intervalo_ao_vivo:
            self.intervalo_ao_vivo = intervalo
        self.ao_vivo_ate = max(self.ao_vivo_ate, agora + segundos)

    def _talvez_analisar_ia(self, agora):
        ev = self.evento
        ao_vivo = agora < self.ao_vivo_ate
        if (not ev and not ao_vivo) or self.quadro_rgb is None:
            return
        if ao_vivo:
            intervalo = self.intervalo_ao_vivo  # o detector entrega 2 imagens por segundo
        else:
            intervalo = self.cfg["segundos_entre_ia"] * (5 if ev.get("cachorro") else 1)
        if agora - self.ultima_ia < intervalo:
            return
        try:
            self.fila_ia.put_nowait((self.quadro_rgb, ev["inicio"] if ev else None))
            self.ultima_ia = agora
        except queue.Full:
            pass  # a IA ainda está analisando o quadro anterior

    def analisar_agora(self, rgb):
        """Pergunta à IA o que há na imagem. Devolve a lista de achados [(nome, confiança, caixa)]."""
        achados = self.ia.detectar(rgb) if self.ia else []
        agora = time.time()
        cachorros, pessoas = separar(achados)
        if cachorros:
            self.ultimo_cachorro = agora
        if pessoas:
            self.ultima_pessoa = agora
        if achados:
            self.ultima_deteccao = achados[0]
        self.ultimas_deteccoes = (agora, achados, (rgb.shape[1], rgb.shape[0]))
        return achados

    def _laco_ia(self):
        while self.rodando:
            try:
                rgb, id_evento = self.fila_ia.get(timeout=2)
            except queue.Empty:
                continue
            try:
                achados = self.analisar_agora(rgb)
            except Exception as e:  # a IA nunca pode derrubar a gravação
                self.erros["ia"] = str(e)
                continue
            self.erros.pop("ia", None)
            if not achados:
                continue
            novos = []
            with self.trava:
                ev = self.evento
                if ev and ev["inicio"] == id_evento:
                    for tipo, lista in zip(("cachorro", "pessoa"), separar(achados)):
                        if lista and not ev.get(tipo):
                            ev[tipo] = True
                            novos.append((tipo, lista[0]))
                    ev["confianca"] = max(ev.get("confianca", 0), achados[0][1])
            for tipo, (nome, conf, _) in novos:
                self.log(f"A IA viu {nome} ({conf * 100:.0f}%)")
                if self.ao_movimento:
                    threading.Thread(target=self.ao_movimento, args=(id_evento, tipo), daemon=True).start()

    def salvar_foto(self, rgb, nome):
        """Guarda uma foto (ex.: cachorro achado na ronda) e coloca na fila do Drive."""
        destino = os.path.join(self.pasta_videos, nome)
        altura, largura = rgb.shape[:2]
        r = subprocess.run([self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{largura}x{altura}", "-i", "-",
                            "-frames:v", "1", "-q:v", "3", destino],
                           input=rgb.tobytes(), capture_output=True, timeout=30)
        if r.returncode == 0 and os.path.exists(destino):
            self._arquivar(destino)
            self.fila_envio.put(destino)
            return destino
        return None

    # ------------------------------------------------------------------ detecção

    def _analisar(self, quadro, agora):
        c = self.cfg
        novo_evento = None
        with self.trava:
            anterior, self.anterior = self.anterior, quadro
            if anterior is None:
                return
            fracao = diferenca(quadro, anterior, c["diferenca_pixel"])
            self.ultima_fracao = fracao
            movimento = (self.ativo and agora >= self.ignorar_ate
                         and c["fracao_minima"] <= fracao < c["fracao_luz"])
            self.seguidos = self.seguidos + 1 if movimento else 0
            if movimento:
                self.ultimo_movimento = agora

            if self.evento is not None and agora < self.manter_evento_ate:
                self.evento["ultimo"] = agora  # a câmera está girando atrás de alguém: não encerra o vídeo
            if self.evento is None:
                if self.seguidos >= c["quadros_para_confirmar"]:
                    inicio = agora - self.seguidos / c["quadros_por_segundo"]
                    self.evento = {"inicio": inicio, "ultimo": agora}
                    novo_evento = inicio
                    self.log(f"Movimento às {time.strftime('%H:%M:%S', time.localtime(inicio))} "
                             f"({fracao * 100:.1f}% da imagem)")
            else:
                if movimento:
                    self.evento["ultimo"] = agora
                parado = agora - self.evento["ultimo"] >= c["fim_apos_segundos_parado"]
                longo = agora - self.evento["inicio"] >= c["duracao_maxima"]
                if parado or longo:
                    self._fechar_evento(agora)
        if novo_evento is not None and self.ao_movimento and not self.ia:
            threading.Thread(target=self.ao_movimento, args=(novo_evento, "movimento"), daemon=True).start()

    def _fechar_evento(self, agora):
        c = self.cfg
        ev, self.evento = self.evento, None
        if not ev:
            return
        inicio = ev["inicio"] - c["segundos_antes"]
        fim = min(ev["ultimo"] + c["segundos_depois"], ev["inicio"] + c["duracao_maxima"])
        marcas = {t for t in ("cachorro", "pessoa") if ev.get(t)} if self.ia else None
        self.pendentes.append((inicio, max(fim, ev["inicio"] + 1), ev["inicio"], marcas))

    # ------------------------------------------------------------------ montagem

    def _pedacos_fechados(self):
        arquivos = sorted(glob.glob(os.path.join(self.pasta_memoria, "*.mp4")))
        lista = []
        for atual, proximo in zip(arquivos, arquivos[1:]):  # o último ainda está sendo gravado
            ini, fim = _hora_do_pedaco(atual), _hora_do_pedaco(proximo)
            if ini is not None and fim is not None:
                lista.append((atual, ini, fim))
        return lista

    def _laco_montagem(self):
        ultima_limpeza = 0
        while self.rodando:
            time.sleep(2)
            agora = time.time()
            with self.trava:
                prontos = [p for p in self.pendentes
                           if any(fim >= p[1] for _, _, fim in self._pedacos_fechados())
                           or agora - p[1] > 3 * self.cfg["segundos_por_pedaco"] + 30]
                self.pendentes = [p for p in self.pendentes if p not in prontos]
            for janela in prontos:
                try:
                    self._montar(*janela)
                except Exception as e:  # nunca derrubar a central por causa de um vídeo
                    self.erros["montagem"] = str(e)
                    self.log(f"[montagem] erro: {e}")
            fechados = self._pedacos_fechados()
            if fechados and agora - fechados[-1][2] < 3 * self.cfg["segundos_por_pedaco"]:
                self.erros.pop("memória", None)  # a memória voltou a gravar
            if agora - ultima_limpeza > 30:
                ultima_limpeza = agora
                self._limpar_memoria(agora)
                self._limpar_arquivo(agora)

    def _montar(self, inicio, fim, inicio_movimento, marcas=None):
        """marcas: None (sem IA) ou o conjunto do que a IA viu: {"cachorro", "pessoa"}."""
        hoje = datetime.date.today().isoformat()
        if marcas is not None and not marcas and not self.cfg["enviar_sem_cachorro"]:
            self.descartados_hoje[hoje] += 1
            self.log("Movimento sem cachorro nem pessoa: vídeo descartado (opção do painel)")
            return
        escolhidos = [arq for arq, ini, f in self._pedacos_fechados() if ini < fim and f > inicio]
        if not escolhidos:
            self.log("[montagem] não havia vídeo gravado para esse movimento")
            return
        if marcas is None:
            sufixo = ""
        else:
            sufixo = "".join(f"_{t}" for t in ("cachorro", "pessoa") if t in marcas) or "_movimento"
        cachorro = None if marcas is None else "cachorro" in marcas
        nome = time.strftime("%Y-%m-%d_%Hh%Mm%Ss", time.localtime(inicio_movimento)) + sufixo + ".mp4"
        destino = os.path.join(self.pasta_videos, nome)
        lista = os.path.join(self.pasta_memoria, "lista.txt")
        with open(lista, "w", encoding="utf-8") as f:
            for arq in escolhidos:
                f.write("file '" + arq.replace("'", "'\\''") + "'\n")
        temporario = destino + ".parcial.mp4"
        r = subprocess.run([self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "concat", "-safe", "0", "-i", lista, "-c", "copy",
                            "-movflags", "+faststart", temporario],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or not os.path.exists(temporario):
            raise RuntimeError((r.stderr or "falha ao juntar os pedaços").strip().splitlines()[-1])
        os.replace(temporario, destino)
        self._arquivar(destino)
        tamanho = os.path.getsize(destino) / 1e6
        self.ultimo_video = {"nome": nome, "hora": time.strftime("%H:%M", time.localtime(inicio_movimento)),
                             "mb": round(tamanho, 1), "enviado": False, "cachorro": cachorro,
                             "pessoa": None if marcas is None else "pessoa" in marcas}
        self.videos_hoje[hoje] += 1
        if cachorro:
            self.videos_cachorro_hoje[hoje] += 1
        if marcas and "pessoa" in marcas:
            self.videos_pessoa_hoje[hoje] += 1
        self.log(f"Vídeo pronto: {nome} ({tamanho:.1f} MB)")
        self.fila_envio.put(destino)

    # ------------------------------------------------------------------ cópia no celular

    def _arquivar(self, caminho):
        """Guarda uma cópia para o painel. Nunca pode impedir o vídeo de ir para o Drive."""
        destino = os.path.join(self.pasta_arquivo, os.path.basename(caminho))
        link = getattr(os, "link", None)  # o Python do Android (Termux) não tem os.link
        try:
            if link:
                try:
                    link(caminho, destino)  # link físico: não ocupa espaço dobrado
                    return
                except (OSError, NotImplementedError):
                    pass
            shutil.copy2(caminho, destino)
        except Exception as e:
            self.log(f"[arquivo] não consegui guardar a cópia para o painel: {e}")

    def _limpar_arquivo(self, agora):
        arquivos = sorted(_arquivos_para_enviar(self.pasta_arquivo), key=os.path.getmtime)
        limite = agora - self.cfg["dias_no_celular"] * 86400
        total = sum(os.path.getsize(a) for a in arquivos)
        for arq in arquivos:
            if os.path.getmtime(arq) < limite or total > self.cfg["limite_celular_mb"] * 1e6:
                total -= os.path.getsize(arq)
                try:
                    os.remove(arq)
                except OSError:
                    pass

    def listar_arquivo(self):
        """Vídeos e fotos guardados no celular, do mais novo para o mais antigo."""
        itens = []
        for arq in _arquivos_para_enviar(self.pasta_arquivo):
            nome = os.path.basename(arq)
            try:
                quando = time.strptime(nome[:19], "%Y-%m-%d_%Hh%Mm%S")
            except ValueError:
                continue
            itens.append({
                "nome": nome,
                "dia": time.strftime("%Y-%m-%d", quando),
                "hora": time.strftime("%H:%M", quando),
                "tipo": "foto" if nome.endswith(".jpg") else "video",
                "cachorro": True if "cachorro" in nome else (False if ("_movimento" in nome or "_pessoa" in nome) else None),
                "pessoa": "_pessoa" in nome,
                "ronda": "_ronda" in nome,
                "mb": round(os.path.getsize(arq) / 1e6, 1),
            })
        return sorted(itens, key=lambda i: i["nome"], reverse=True)

    def caminho_no_arquivo(self, nome):
        """Caminho seguro de um arquivo do arquivo (ou None)."""
        if nome != os.path.basename(nome) or not nome.endswith((".mp4", ".jpg")) or ".parcial." in nome:
            return None
        caminho = os.path.join(self.pasta_arquivo, nome)
        return caminho if os.path.isfile(caminho) else None

    def _limpar_memoria(self, agora):
        limite = agora - self.cfg["minutos_de_memoria"] * 60
        with self.trava:
            if self.pendentes:
                limite = min(limite, min(p[0] for p in self.pendentes) - 60)
            if self.evento:
                limite = min(limite, self.evento["inicio"] - self.cfg["segundos_antes"] - 60)
        for arq, ini, _ in self._pedacos_fechados():
            if ini < limite:
                try:
                    os.remove(arq)
                except OSError:
                    pass

    # ------------------------------------------------------------------ Google Drive

    def _rclone(self, *args, timeout=600):
        return subprocess.run([self.rclone, *args], capture_output=True, text=True, timeout=timeout)

    def _drive_configurado(self):
        if not self.rclone:
            self.estado_drive = "rclone não instalado"
            return False
        try:
            r = self._rclone("listremotes", timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            self.estado_drive = "rclone não respondeu"
            return False
        if f"{self.cfg['rclone_remoto']}:" not in r.stdout.split():
            self.estado_drive = "não configurado"
            return False
        return True

    def _destino_drive(self, caminho):
        nome = os.path.basename(caminho)
        dia = nome[:10]  # AAAA-MM-DD
        return f"{self.cfg['rclone_remoto']}:{self.cfg['pasta_drive']}/{dia}/{nome}"

    def _laco_envio(self):
        while self.rodando:
            try:
                caminho = self.fila_envio.get(timeout=5)
            except queue.Empty:
                continue
            if not os.path.exists(caminho):
                continue
            if not self._drive_configurado():
                self._proteger_espaco_local()
                self.fila_envio.put(caminho)
                time.sleep(60)
                continue
            try:
                r = self._rclone("moveto", caminho, self._destino_drive(caminho))
                ok = r.returncode == 0
                erro = (r.stderr or "").strip().splitlines()[-1:] if not ok else []
            except (OSError, subprocess.TimeoutExpired) as e:
                ok, erro = False, [str(e)]
            if ok:
                self.estado_drive = "ok"
                self.erros.pop("drive", None)
                if self.ultimo_video and self.ultimo_video["nome"] == os.path.basename(caminho):
                    self.ultimo_video["enviado"] = True
            else:
                texto = erro[0] if erro else "erro desconhecido"
                if any(p in texto.lower() for p in ("invalid_client", "unauthorized_client",
                                                    "invalid_grant", "deleted_client", "oauth2")):
                    # A chave do rclone foi recusada pelo Google (ex.: chave compartilhada desativada
                    # ou autorização expirada): precisa refazer o "rclone config".
                    self.estado_drive = "Google recusou o acesso: refaça o rclone config"
                else:
                    self.estado_drive = "erro ao enviar"
                self.erros["drive"] = texto
                self.log(f"[drive] não consegui enviar {os.path.basename(caminho)}: {self.erros['drive']}")
                self._proteger_espaco_local()
                self.fila_envio.put(caminho)
                time.sleep(60)

    def _proteger_espaco_local(self):
        videos = _arquivos_para_enviar(self.pasta_videos)
        total = sum(os.path.getsize(v) for v in videos)
        while videos and total > self.cfg["limite_local_mb"] * 1e6:
            antigo = videos.pop(0)
            total -= os.path.getsize(antigo)
            os.remove(antigo)
            self.log(f"[drive] sem espaço: apaguei {os.path.basename(antigo)} do celular sem enviar")

    def _laco_manutencao_drive(self):
        ultima_limpeza = 0
        while self.rodando:
            if self._drive_configurado():
                if self.estado_drive != "erro ao enviar":
                    self.estado_drive = "ok"
                pasta = f"{self.cfg['rclone_remoto']}:{self.cfg['pasta_drive']}"
                agora = time.time()
                try:
                    if agora - ultima_limpeza > 6 * 3600:
                        ultima_limpeza = agora
                        self._rclone("delete", pasta, "--min-age", f"{self.cfg['dias_no_drive']}d",
                                     "--drive-use-trash=false")
                        self._rclone("rmdirs", pasta, "--leave-root")
                    r = self._rclone("size", pasta, "--json", timeout=120)
                    if r.returncode == 0:
                        dados = json.loads(r.stdout or "{}")
                        self.total_drive = {"videos": dados.get("count", 0),
                                            "gb": round(dados.get("bytes", 0) / 1e9, 2)}
                except (OSError, subprocess.TimeoutExpired, ValueError) as e:
                    self.erros["drive_manutencao"] = str(e)
            for _ in range(30 * 60 // 5):
                if not self.rodando:
                    return
                time.sleep(5)
