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
}


def _hora_do_pedaco(caminho):
    nome = os.path.splitext(os.path.basename(caminho))[0]
    try:
        return time.mktime(time.strptime(nome, FORMATO_PEDACO))
    except ValueError:
        return None


class Gravador:
    def __init__(self, config, entrada_hd, entrada_leve, pasta, log=print):
        """entrada_hd/entrada_leve: argumentos de entrada do ffmpeg (ex.: ["-i", "rtsp://..."])."""
        self.cfg = dict(PADRAO, **(config or {}))
        self.entrada_hd = entrada_hd
        self.entrada_leve = entrada_leve
        self.pasta_memoria = os.path.join(pasta, "memoria")
        self.pasta_videos = os.path.join(pasta, "gravacoes")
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
        self.ao_movimento = None        # função chamada quando começa um movimento (avisos)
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
        for antigo in glob.glob(os.path.join(self.pasta_memoria, "*.mp4")):
            os.remove(antigo)  # pedaços de uma execução anterior já não servem
        for sobra in sorted(glob.glob(os.path.join(self.pasta_videos, "*.mp4"))):
            self.fila_envio.put(sobra)  # vídeos que não chegaram a ser enviados
        self.rodando = True
        for alvo in (self._laco_memoria, self._laco_detector, self._laco_montagem,
                     self._laco_envio, self._laco_manutencao_drive):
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

    def ignorar_movimento(self, segundos):
        """Chamado quando o motor gira: a imagem inteira muda, mas não é movimento real."""
        with self.trava:
            self.ignorar_ate = max(self.ignorar_ate, time.time() + segundos)
            self.anterior = None
            self.seguidos = 0

    def estado(self):
        hoje = datetime.date.today().isoformat()
        return {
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
            time.sleep(espera)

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
        cmd = [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", *self.entrada_leve,
               "-an", "-vf", f"fps={c['quadros_por_segundo']},scale={LARGURA}:{ALTURA},format=gray",
               "-f", "rawvideo", "pipe:1"]

        def ler(saida):
            while self.rodando:
                quadro = saida.read(TAM_QUADRO)
                if not quadro or len(quadro) < TAM_QUADRO:
                    break
                self.erros.pop("detector", None)
                self._analisar(quadro, time.time())

        self._laco_com_reinicio("detector", cmd, ler)

    # ------------------------------------------------------------------ detecção

    def _analisar(self, quadro, agora):
        c = self.cfg
        novo_evento = None
        with self.trava:
            anterior, self.anterior = self.anterior, quadro
            if anterior is None:
                return
            limite = c["diferenca_pixel"]
            mudou = sum(1 for a, b in zip(quadro, anterior) if a - b > limite or b - a > limite)
            fracao = mudou / TAM_QUADRO
            self.ultima_fracao = fracao
            movimento = (self.ativo and agora >= self.ignorar_ate
                         and c["fracao_minima"] <= fracao < c["fracao_luz"])
            self.seguidos = self.seguidos + 1 if movimento else 0
            if movimento:
                self.ultimo_movimento = agora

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
        if novo_evento is not None and self.ao_movimento:
            threading.Thread(target=self.ao_movimento, args=(novo_evento,), daemon=True).start()

    def _fechar_evento(self, agora):
        c = self.cfg
        ev, self.evento = self.evento, None
        if not ev:
            return
        inicio = ev["inicio"] - c["segundos_antes"]
        fim = min(ev["ultimo"] + c["segundos_depois"], ev["inicio"] + c["duracao_maxima"])
        self.pendentes.append((inicio, max(fim, ev["inicio"] + 1), ev["inicio"]))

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

    def _montar(self, inicio, fim, inicio_movimento):
        escolhidos = [arq for arq, ini, f in self._pedacos_fechados() if ini < fim and f > inicio]
        if not escolhidos:
            self.log("[montagem] não havia vídeo gravado para esse movimento")
            return
        nome = time.strftime("%Y-%m-%d_%Hh%Mm%Ss", time.localtime(inicio_movimento)) + ".mp4"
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
        tamanho = os.path.getsize(destino) / 1e6
        self.ultimo_video = {"nome": nome, "hora": time.strftime("%H:%M", time.localtime(inicio_movimento)),
                             "mb": round(tamanho, 1), "enviado": False}
        self.videos_hoje[datetime.date.today().isoformat()] += 1
        self.log(f"Vídeo pronto: {nome} ({tamanho:.1f} MB)")
        self.fila_envio.put(destino)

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
        videos = sorted(glob.glob(os.path.join(self.pasta_videos, "*.mp4")))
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
