"""
Avisos no celular pelo app ntfy (https://ntfy.sh), usados pela central.py.

- Começam DESLIGADOS; liga e desliga pelo painel.
- Só texto: nenhuma imagem da casa sai do celular. Tocar no aviso abre o painel.
- Tipos (cada um pode ser ligado ou desligado):
    movimento     no máximo um aviso a cada N minutos
    sem_movimento muitas horas sem movimento, só no horário escolhido (padrão 7h às 22h)
    problemas     câmera sem imagem ou Drive recusando vídeos por mais de 10 minutos
"""

import json
import secrets
import threading
import time
import urllib.error
import urllib.request

from ronda import limpar_config

PADRAO = {
    "ativo": False,
    "servidor": "https://ntfy.sh",
    "topico": None,                 # criado na primeira vez: funciona como uma senha do canal
    "movimento": True,
    "minutos_entre_avisos": 30,
    "sem_movimento": True,
    "horas_sem_movimento": 4,
    "hora_inicio": 7,
    "hora_fim": 22,
    "problemas": True,
    "pessoa": False,                # pessoa na sala (útil quando a casa deveria estar vazia)
}
TIPOS = ("movimento", "pessoa", "sem_movimento", "problemas")
GUARDAR = ("ativo", "topico") + TIPOS  # o resto segue o PADRAO (para melhorias futuras valerem)
MINUTOS_PARA_PROBLEMA = 10


def novo_topico():
    return "cachorrinhas-" + secrets.token_hex(8)


class Avisos:
    def __init__(self, config, salvar, link_painel=None, log=print):
        """salvar(config): grava as preferências; link_painel: endereço aberto ao tocar no aviso."""
        self.config_usuario = limpar_config(config, GUARDAR, {}, PADRAO)
        self.cfg = dict(PADRAO, **self.config_usuario)
        self.salvar = salvar
        self.link_painel = link_painel
        self.log = log
        self.gravador = None
        self.bateria = None
        self.trava = threading.Lock()
        self.inicio = time.time()
        self.ultimo_aviso = {}          # tipo -> hora do último aviso (limite de 1 a cada N minutos)
        self.avisou_sem_movimento = False
        self.problema_desde = {}
        self.problemas_avisados = set()
        self.ultimo_envio = None
        if not self.cfg["topico"]:
            self.cfg["topico"] = novo_topico()
            self._salvar()

    # ------------------------------------------------------------------ painel

    def estado(self):
        c = self.cfg
        return {
            "ativo": c["ativo"],
            "topico": c["topico"],
            "servidor": c["servidor"],
            "tipos": {t: c[t] for t in TIPOS},
            "minutos_entre_avisos": c["minutos_entre_avisos"],
            "horas_sem_movimento": c["horas_sem_movimento"],
            "horario": [c["hora_inicio"], c["hora_fim"]],
            "ultimo_envio": self.ultimo_envio,
        }

    def configurar(self, mudancas):
        with self.trava:
            for chave in ("ativo",) + TIPOS:
                if chave in mudancas:
                    self.cfg[chave] = bool(mudancas[chave])
            self._salvar()
        return self.estado()

    def _salvar(self):
        for chave in GUARDAR:
            self.config_usuario[chave] = self.cfg[chave]
        self.salvar(dict(self.config_usuario))

    def teste(self):
        return self._enviar("Teste da câmera", "Os avisos estão chegando. Toque para abrir o painel.",
                            prioridade=3, tags=["white_check_mark"], forcar=True)

    # ------------------------------------------------------------------ eventos

    def iniciar(self):
        threading.Thread(target=self._laco, daemon=True).start()

    def movimento_detectado(self, quando, tipo="movimento"):
        """Chamado pelo gravador: tipo "movimento" (sem IA), "cachorro" ou "pessoa" (com a IA)."""
        if tipo is True:  # compatibilidade com a versão anterior
            tipo = "cachorro"
        c = self.cfg
        chave = "pessoa" if tipo == "pessoa" else "movimento"
        if not (c["ativo"] and c[chave]):
            return
        with self.trava:
            if time.time() - self.ultimo_aviso.get(chave, 0) < c["minutos_entre_avisos"] * 60:
                return
            self.ultimo_aviso[chave] = time.time()
        hora = time.strftime("%H:%M", time.localtime(quando))
        if tipo == "pessoa":
            self._enviar("Pessoa na sala", f"Vista às {hora}. Toque para ver ao vivo.",
                         prioridade=4, tags=["bust_in_silhouette"])
        elif tipo == "cachorro":
            self._enviar("Cachorrinha apareceu", f"Vista às {hora}. Toque para ver ao vivo.",
                         prioridade=3, tags=["dog"])
        else:
            self._enviar("Movimento na sala", f"Algo se mexeu às {hora}. Toque para ver ao vivo.",
                         prioridade=3, tags=["eyes"])

    def _laco(self):
        while True:
            time.sleep(60)
            try:
                self._verificar(time.time())
            except Exception as e:  # um aviso nunca pode derrubar a central
                self.log(f"[avisos] erro: {e}")

    def _verificar(self, agora):
        c, g = self.cfg, self.gravador
        if not g:
            return
        estado = g.estado()

        # Muito tempo sem movimento (só com a gravação ligada e dentro do horário escolhido)
        ultimo = g.ultimo_movimento or self.inicio
        horas = (agora - ultimo) / 3600
        if horas < c["horas_sem_movimento"]:
            self.avisou_sem_movimento = False
        else:
            hora_local = time.localtime(agora).tm_hour
            no_horario = c["hora_inicio"] <= hora_local < c["hora_fim"]
            if (c["ativo"] and c["sem_movimento"] and estado["ativo"] and no_horario
                    and not self.avisou_sem_movimento):
                self.avisou_sem_movimento = True
                desde = time.strftime("%H:%M", time.localtime(ultimo))
                self._enviar("Nenhum movimento", f"Nada se mexeu desde as {desde} ({horas:.0f} h). "
                             "Toque para ver se está tudo bem.", prioridade=4, tags=["warning"])

        # Problemas que duram mais de alguns minutos
        erros = estado.get("erros", {})
        atuais = {}
        if "detector" in erros or "memória" in erros:
            atuais["camera"] = "A central não está recebendo imagem da câmera."
        if estado.get("drive") not in ("ok", "verificando"):
            atuais["drive"] = f"Os vídeos não estão indo para o Google Drive ({estado.get('drive')})."
        if self.bateria:
            atuais.update(self.bateria.problemas())
        for chave in list(self.problema_desde):
            if chave not in atuais:
                del self.problema_desde[chave]
                if chave in self.problemas_avisados:
                    self.problemas_avisados.discard(chave)
                    if c["ativo"] and c["problemas"]:
                        texto = ("O S20 FE voltou a carregar normalmente." if chave.startswith(("bateria", "sem_carregar"))
                                 else "A central voltou a funcionar normalmente.")
                        self._enviar("Problema resolvido", texto, prioridade=2, tags=["white_check_mark"])
        for chave, texto in atuais.items():
            desde = self.problema_desde.setdefault(chave, agora)
            if (agora - desde >= MINUTOS_PARA_PROBLEMA * 60 and chave not in self.problemas_avisados
                    and c["ativo"] and c["problemas"]):
                self.problemas_avisados.add(chave)
                titulo = "Bateria da central" if chave.startswith(("bateria", "sem_carregar")) else "Problema na central"
                self._enviar(titulo, texto, prioridade=4, tags=["rotating_light"])

    # ------------------------------------------------------------------ envio

    def _enviar(self, titulo, mensagem, prioridade=3, tags=(), forcar=False):
        if not (self.cfg["ativo"] or forcar):
            return False
        corpo = {"topic": self.cfg["topico"], "title": titulo, "message": mensagem,
                 "priority": prioridade, "tags": list(tags)}
        if self.link_painel:
            corpo["click"] = self.link_painel
        pedido = urllib.request.Request(self.cfg["servidor"].rstrip("/"), method="POST",
                                        data=json.dumps(corpo).encode("utf-8"),
                                        headers={"Content-Type": "application/json"})
        hora = time.strftime("%H:%M")
        try:
            with urllib.request.urlopen(pedido, timeout=15) as r:
                ok = 200 <= r.status < 300
        except (urllib.error.URLError, OSError, ValueError) as e:
            ok = False
            self.log(f"[avisos] não consegui enviar: {e}")
        self.ultimo_envio = {"hora": hora, "titulo": titulo, "ok": ok}
        return ok
