"""
Acompanhar: gira a câmera atrás das cachorrinhas (e/ou de pessoas) que a IA enxerga.

Quando a IA vê o alvo fora do centro, a câmera gira alguns passos na direção dele, espera a
imagem nova chegar e confere de novo (o motor anda em passos e a imagem chega com atraso,
então ela segue "em saltos"). Cachorro tem prioridade sobre pessoa. Nunca sai do trecho da
ronda. Quando você mexe na câmera pelo painel, ela para de acompanhar por 2 minutos para não
brigar com você. A volta ao ponto padrão é feita pela ronda (câmera parada por 3 minutos),
que não volta enquanto o Acompanhar estiver vendo o alvo.
"""

import threading
import time

from gravador import separar
from ronda import limpar_config

PADRAO = {
    "ativo": True,
    "alvo": "ambos",                 # "cachorro", "pessoa" ou "ambos" (cachorro tem prioridade)
    "zona_morta": 0.15,              # até 15% da largura longe do centro: não mexe
    "zona_morta_vertical": 0.22,
    "passos_max": 4,                 # no máximo 4 passos por vez (depois confere de novo)
    "passos_max_vertical": 2,
    "seguir_vertical": True,
    "passos_por_largura": None,      # passos para a imagem andar uma largura inteira (None = estimar)
    "passos_por_altura": None,       # None = 9/16 do horizontal
    "inverter_horizontal": False,
    "inverter_vertical": False,
    "segundos_entre_conferidas": 20,  # fora do ponto padrão, pergunta à IA de tempos em tempos
    "minutos_pausa_manual": 2,
    "segundos_imagem": 3.0,
    "segundos_por_passo": 0.5,
}
GUARDAR = ("ativo", "alvo")
ALVOS = ("cachorro", "pessoa", "ambos")


class Seguidor:
    def __init__(self, config, motor, gravador, ronda, trava_motor, salvar, log=print):
        self.config_usuario = limpar_config(config, GUARDAR, {}, PADRAO)
        self.cfg = dict(PADRAO, **self.config_usuario)
        self.motor = motor
        self.gravador = gravador
        self.ronda = ronda
        self.trava_motor = trava_motor
        self.salvar = salvar
        self.log = log
        self.fazendo = None
        self.mensagem = ""
        self.ultimo_giro = None
        self.ultimo_alvo = 0.0          # hora em que o alvo foi visto pela última vez
        self.fim_ultimo_giro = 0.0
        self.deteccao_usada = 0.0
        self.ultima_conferida = 0.0
        self.pausado_ate = 0.0

    # ------------------------------------------------------------------ painel

    def estado(self):
        agora = time.time()
        if not self.cfg["ativo"]:
            situacao = "desligado"
        elif self.fazendo == "seguindo":
            situacao = "girando atrás do alvo…"
        elif agora < self.pausado_ate:
            situacao = f"pausado (você mexeu na câmera) até {time.strftime('%H:%M', time.localtime(self.pausado_ate))}"
        elif self.ronda and self.ronda.fazendo:
            situacao = "esperando a ronda terminar"
        else:
            situacao = "de olho"
        return {"ativo": self.cfg["ativo"], "alvo": self.cfg["alvo"], "situacao": situacao,
                "mensagem": self.mensagem, "ultimo_giro": self.ultimo_giro,
                "minutos_para_voltar": self.ronda.cfg["minutos_para_voltar"] if self.ronda else None}

    def alvo_visto_ha(self):
        """Segundos desde que o alvo foi visto (None se o Acompanhar está desligado)."""
        if not self.cfg["ativo"] or not self.ultimo_alvo:
            return None
        return time.time() - self.ultimo_alvo

    def configurar(self, mudancas):
        if "ativo" in mudancas:
            self.cfg["ativo"] = bool(mudancas["ativo"])
        if mudancas.get("alvo") in ALVOS:
            self.cfg["alvo"] = mudancas["alvo"]
        for chave in GUARDAR:
            self.config_usuario[chave] = self.cfg[chave]
        self.salvar(dict(self.config_usuario))
        return self.estado()

    def pausar_por_mexida_manual(self):
        self.pausado_ate = time.time() + self.cfg["minutos_pausa_manual"] * 60

    # ------------------------------------------------------------------ laço

    def iniciar(self):
        threading.Thread(target=self._laco, daemon=True).start()

    def _laco(self):
        while True:
            time.sleep(0.5)
            try:
                self._passo(time.time())
            except Exception as e:  # acompanhar nunca pode derrubar a central
                self.mensagem = f"erro: {e}"
                self.log(f"[acompanhar] erro: {e}")

    def _passos_por_largura(self):
        if self.cfg["passos_por_largura"]:
            return self.cfg["passos_por_largura"]
        r = self.ronda
        if r and r.cfg.get("total_passos"):
            return max(6, round(r.cfg["total_passos"] * 0.25))  # lente de ~90° num giro de ~355°
        return 24

    def _escolher_alvo(self, achados, largura):
        cachorros, pessoas = separar(achados)
        alvo = self.cfg["alvo"]
        grupo = cachorros if alvo in ("cachorro", "ambos") and cachorros else []
        if not grupo and alvo in ("pessoa", "ambos"):
            grupo = pessoas
        if not grupo:
            return None
        x1 = min(a[2][0] for a in grupo)
        x2 = max(a[2][2] for a in grupo)
        if len(grupo) > 1 and x2 - x1 <= 0.8 * largura:  # cabem todos: enquadra o grupo
            y1 = min(a[2][1] for a in grupo)
            y2 = max(a[2][3] for a in grupo)
        else:                                            # não cabem: fica com o mais certo
            x1, y1, x2, y2 = grupo[0][2]
        return (x1 + x2) / 2, (y1 + y2) / 2, grupo[0][0]

    def _passo(self, agora):
        c, g, r = self.cfg, self.gravador, self.ronda
        if not c["ativo"] or not g.ativo or agora < self.pausado_ate or (r and r.fazendo):
            return
        padrao = r.cfg.get("ponto_padrao") if r else None
        longe = r is not None and r.calibrada() and r.posicao is not None and r.posicao != padrao

        # Fora do ponto padrão e sem movimento: confere com a IA de tempos em tempos.
        if (longe and not g.evento and g.quadro_rgb is not None
                and agora - self.ultima_conferida > c["segundos_entre_conferidas"]
                and agora - self.fim_ultimo_giro > c["segundos_imagem"]):
            self.ultima_conferida = agora
            g.analisar_agora(g.quadro_rgb)

        hora, achados, (largura, altura) = g.ultimas_deteccoes
        alvo = self._escolher_alvo(achados, largura) if hora > self.fim_ultimo_giro else None
        if alvo:
            self.ultimo_alvo = max(self.ultimo_alvo, hora)

        # Só usa imagens novas, de depois que a câmera parou do último giro.
        if hora <= self.deteccao_usada or hora < self.fim_ultimo_giro + c["segundos_imagem"]:
            return
        self.deteccao_usada = hora
        if not alvo:
            return
        cx, cy, nome = alvo
        desvio_x, desvio_y = cx / largura - 0.5, cy / altura - 0.5
        ppl = self._passos_por_largura()
        ppa = c["passos_por_altura"] or ppl * 9 / 16

        passos_h = 0
        if abs(desvio_x) > c["zona_morta"]:
            passos_h = max(1, min(c["passos_max"], round(abs(desvio_x) * ppl)))
            passos_h *= 1 if desvio_x > 0 else -1
            if c["inverter_horizontal"]:
                passos_h = -passos_h
        passos_v = 0
        if c["seguir_vertical"] and abs(desvio_y) > c["zona_morta_vertical"]:
            passos_v = max(1, min(c["passos_max_vertical"], round(abs(desvio_y) * ppa)))
            passos_v *= -1 if desvio_y > 0 else 1   # alvo embaixo -> inclina para baixo
            if c["inverter_vertical"]:
                passos_v = -passos_v

        if passos_h and r is not None and r.calibrada() and r.posicao is not None:
            inicio, fim = r.trecho()                # nunca sai do trecho marcado
            destino = max(inicio, min(fim, r.posicao + passos_h))
            passos_h = destino - r.posicao
        if not passos_h and not passos_v:
            return
        if not self.trava_motor.acquire(blocking=False):
            return
        try:
            self.fazendo = "seguindo"
            spp = r.cfg["segundos_por_passo"] if r is not None else c["segundos_por_passo"]
            total = abs(passos_h) + abs(passos_v)
            g.ignorar_movimento(total * spp + c["segundos_imagem"] + 2, manter_gravacao=True)
            if passos_h:
                self.motor.passos(1 if passos_h > 0 else -1, 0, abs(passos_h), intervalo=spp)
                if r is not None:
                    r.registrar_movimento(passos_h)
            if passos_v:
                self.motor.passos(0, 1 if passos_v > 0 else -1, abs(passos_v), intervalo=spp)
                if r is not None:
                    r.registrar_inclinacao(passos_v)
            g.ignorar_movimento(c["segundos_imagem"] + 2, manter_gravacao=True)
            self.fim_ultimo_giro = time.time()
            seta = ("→" if passos_h > 0 else "←") * bool(passos_h) + ("↑" if passos_v > 0 else "↓") * bool(passos_v)
            self.ultimo_giro = {"hora": time.strftime("%H:%M"), "alvo": nome,
                                "passos": abs(passos_h) or abs(passos_v), "direcao": seta}
            self.mensagem = f"girou {seta} atrás de {nome}"
            self.log(f"[acompanhar] {nome}: {passos_h:+d} passos na horizontal, {passos_v:+d} na vertical")
        finally:
            self.fazendo = None
            self.trava_motor.release()
