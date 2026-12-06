"""
Acompanhar: gira a câmera atrás das cachorrinhas (e/ou de pessoas) que a IA enxerga.

Quando a IA vê o alvo fora do centro, a câmera gira alguns passos na direção dele, espera a
imagem nova chegar e confere de novo (o motor anda em passos e a imagem chega com atraso,
então ela segue "em saltos"). Cachorro tem prioridade sobre pessoa. Nunca sai do trecho da
ronda. Quando você mexe na câmera pelo painel, ela para de acompanhar por 2 minutos para não
brigar com você. A volta ao ponto padrão é feita pela ronda (câmera parada por 3 minutos),
que não volta enquanto o Acompanhar estiver vendo o alvo.

Procurar: se o alvo some da imagem (andou mais rápido que o motor), a câmera continua
girando para o lado em que ele foi, conferindo a imagem a cada 2 passos, até reencontrá-lo
ou chegar ao fim do trecho da ronda.
"""

import collections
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
    "procurar": True,                # alvo sumiu da imagem: continua girando para o lado dele
    "passos_por_conferida": 2,       # procurando: confere a IA a cada 2 passos
    "faltas_para_procurar": 2,       # a IA precisa não ver o alvo em 2 imagens seguidas
    "segundos_para_procurar": 15,    # lado/sentido do alvo valem por esse tempo
    "segundos_procura_max": 60,
    "segundos_ia_rapida": 10,        # depois de ver o alvo, a IA olha mais vezes por esse tempo
    "intervalo_ia_rapida": 0.9,      # ...uma vez a cada 0,9 s (mais que isso pesa no celular)
}
GUARDAR = ("ativo", "alvo", "procurar")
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
        self.procura = None             # {"direcao", "inicio", "andou"} enquanto procura
        self.faltas = 0                 # imagens seguidas sem o alvo
        self.tinha_alvo = False         # a última imagem usada (antes das faltas) tinha o alvo
        self.fim_ultima_procura = 0.0
        self.rastro = collections.deque(maxlen=6)   # (hora, posição do alvo na imagem, em passos)
        # Pistas de para onde o alvo foi: (sentido, hora). Vale a mais recente.
        self.lado_saida = (0, 0.0)      # alvo visto perto da borda
        self.direcao_alvo = (0, 0.0)    # alvo andando na imagem (câmera parada)
        self.direcao_giro = (0, 0.0)    # último giro do Acompanhar (foi para o lado do alvo)

    # ------------------------------------------------------------------ painel

    def estado(self):
        agora = time.time()
        if not self.cfg["ativo"]:
            situacao = "desligado"
        elif self.fazendo == "seguindo":
            situacao = "girando atrás do alvo…"
        elif self.fazendo == "procurando" and self.procura:
            seta = "→" if self.procura["direcao"] > 0 else "←"
            situacao = f"procurando {seta} (o alvo saiu da imagem)…"
        elif agora < self.pausado_ate:
            situacao = f"pausado (você mexeu na câmera) até {time.strftime('%H:%M', time.localtime(self.pausado_ate))}"
        elif self.ronda and self.ronda.fazendo:
            situacao = "esperando a ronda terminar"
        else:
            situacao = "de olho"
        return {"ativo": self.cfg["ativo"], "alvo": self.cfg["alvo"], "procurar": self.cfg["procurar"],
                "situacao": situacao,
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
        if "procurar" in mudancas:
            self.cfg["procurar"] = bool(mudancas["procurar"])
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

    # ------------------------------------------------------------------ procurar

    def _anotar_direcao(self, hora, desvio_x, ppl):
        """Guarda para que lado o alvo está indo e se está perto da borda da imagem.
        Só compara imagens com a câmera parada no mesmo lugar: a conta de passos por largura
        é aproximada, e comparar antes/depois de um giro inventaria um movimento."""
        deslocamento = desvio_x * ppl * (-1 if self.cfg["inverter_horizontal"] else 1)  # em passos
        if abs(desvio_x) > 0.25:
            self.lado_saida = (1 if deslocamento > 0 else -1, hora)
        for hora_antes, x_antes in reversed(self.rastro):
            if hora - hora_antes > 6:
                break
            if abs(deslocamento - x_antes) >= 1:
                self.direcao_alvo = (1 if deslocamento > x_antes else -1, hora)
                break
        self.rastro.append((hora, deslocamento))

    def _direcao_provavel(self, agora):
        pistas = [p for p in (self.lado_saida, self.direcao_alvo, self.direcao_giro)
                  if p[0] and agora - p[1] < self.cfg["segundos_para_procurar"]]
        return max(pistas, key=lambda p: p[1])[0] if pistas else 0

    def _talvez_procurar(self, agora):
        c, r = self.cfg, self.ronda
        if (not self.tinha_alvo or not c["procurar"] or r is None or not r.calibrada()
                or r.posicao is None):
            self.tinha_alvo = False
            return
        self.faltas += 1
        if self.faltas < c["faltas_para_procurar"]:
            return
        self.tinha_alvo = False
        direcao = self._direcao_provavel(agora)
        if not direcao:
            return
        trecho_inicio, trecho_fim = r.trecho()
        if (r.posicao >= trecho_fim) if direcao > 0 else (r.posicao <= trecho_inicio):
            nome = getattr(self, "nome_alvo", "alvo")
            self.mensagem = f"{nome} saiu da imagem pelo fim do trecho"
            self.log(f"[acompanhar] {nome} saiu da imagem, mas a câmera já está no fim do trecho "
                     f"({'→' if direcao > 0 else '←'}): não procura")
            return
        self._procurar(direcao, getattr(self, "nome_alvo", "alvo"))

    def _procurar(self, direcao, nome):
        """Gira para o lado 'direcao' (+1 = passos crescentes) até a IA ver o alvo de novo
        ou chegar ao fim do trecho. Solta a câmera se você mexer nas setas."""
        c, g, r = self.cfg, self.gravador, self.ronda
        if not self.trava_motor.acquire(blocking=False):
            return
        inicio = time.time()
        seta = "→" if direcao > 0 else "←"
        achou, motivo = False, "fim do trecho"
        try:
            self.fazendo = "procurando"
            self.procura = {"direcao": direcao, "inicio": inicio, "andou": 0}
            self.mensagem = f"{nome} saiu da imagem: procurando {seta}"
            self.log(f"[acompanhar] {nome} saiu da imagem: procurando {seta} até o fim do trecho")
            spp = r.cfg["segundos_por_passo"]
            trecho_inicio, trecho_fim = r.trecho()
            limite = trecho_fim if direcao > 0 else trecho_inicio
            while True:
                if not c["ativo"] or not c["procurar"] or time.time() < self.pausado_ate:
                    motivo = "interrompida"
                    break
                if time.time() - inicio > c["segundos_procura_max"]:
                    motivo = "tempo esgotado"
                    break
                n = min(c["passos_por_conferida"], abs(limite - r.posicao))
                if n <= 0:
                    break
                g.pedir_ia_ao_vivo(3, c["intervalo_ia_rapida"])
                g.ignorar_movimento(n * spp + c["segundos_imagem"] + 2, manter_gravacao=True)
                self.motor.passos(direcao, 0, n, intervalo=spp)
                r.registrar_movimento(direcao * n)
                self.procura["andou"] += n
                if self._viu_alvo_desde(inicio):
                    achou = True
                    break
            if not achou and motivo == "fim do trecho":
                # a imagem chega atrasada: confere mais um pouco antes de desistir
                espera = time.time() + c["segundos_imagem"]
                while time.time() < espera and not achou:
                    g.pedir_ia_ao_vivo(3, c["intervalo_ia_rapida"])
                    time.sleep(0.2)
                    achou = self._viu_alvo_desde(inicio)
            g.ignorar_movimento(c["segundos_imagem"] + 2, manter_gravacao=True)
            andou = self.procura["andou"]
            self.ultimo_giro = {"hora": time.strftime("%H:%M"), "alvo": nome, "passos": max(1, andou),
                                "direcao": seta}
            if achou:
                self.mensagem = f"reencontrou {nome} depois de {andou} passos {seta}"
                self.log(f"[acompanhar] reencontrou {nome} depois de {andou} passos {seta}")
            else:
                self.mensagem = f"não reencontrou {nome} ({motivo}, {andou} passos {seta})"
                self.log(f"[acompanhar] não reencontrou {nome}: {motivo} depois de {andou} passos {seta}")
        finally:
            self.rastro.clear()
            self.fim_ultimo_giro = self.fim_ultima_procura = time.time()
            self.faltas = 0
            self.procura = None
            self.fazendo = None
            self.trava_motor.release()

    def _viu_alvo_desde(self, inicio):
        hora, achados, (largura, _) = self.gravador.ultimas_deteccoes
        if hora > inicio and self._escolher_alvo(achados, largura):
            self.ultimo_alvo = max(self.ultimo_alvo, hora)
            return True
        return False

    # ------------------------------------------------------------------ seguir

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
        if self.ultimo_alvo and agora - self.ultimo_alvo < c["segundos_ia_rapida"]:
            g.pedir_ia_ao_vivo(3, c["intervalo_ia_rapida"])   # alvo à vista: não perdê-lo

        # Só usa imagens novas, de depois que a câmera parou do último giro.
        if hora <= self.deteccao_usada or hora < self.fim_ultimo_giro + c["segundos_imagem"]:
            return
        self.deteccao_usada = hora
        if not alvo:
            self._talvez_procurar(agora)
            return
        self.faltas = 0
        self.tinha_alvo = True
        cx, cy, nome = alvo
        self.nome_alvo = nome
        desvio_x, desvio_y = cx / largura - 0.5, cy / altura - 0.5
        ppl = self._passos_por_largura()
        self._anotar_direcao(hora, desvio_x, ppl)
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
                self.direcao_giro = (1 if passos_h > 0 else -1, time.time())
                self.rastro.clear()   # a câmera mudou de lugar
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
