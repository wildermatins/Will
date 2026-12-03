"""
Reiniciar a câmera pelo painel e, se você quiser, sozinha de madrugada (usado pela central.py).

Por quê: a câmera demora para responder cada comando do motor (0,70 s medido), e talvez isso
piore com os dias ligada. Reiniciar pode deixar o motor mais rápido.

Como funciona um reinício:
  1. leva a câmera ao ponto padrão e guarda uma imagem (para comparar depois);
  2. mede quanto o motor demora para responder;
  3. pede o reinício pela rede (ONVIF SystemReboot) e espera a câmera desligar e voltar;
  4. espera a imagem voltar e ficar parada (ao ligar, a câmera gira sozinha para se calibrar);
  5. reencontra a posição: se a imagem não é a mesma de antes, encosta na ponta para acertar a
     contagem, volta ao ponto padrão e acerta a inclinação comparando com a imagem guardada;
  6. mede o motor de novo e escreve no registro: "respondia em X s e agora responde em Y s".

Reinício automático: "nunca" (padrão), "diario" ou "semanal" (domingo), às 3h, antes do acerto da
contagem das 4h. Não reinicia enquanto está gravando um movimento (tenta de novo até o fim da hora).
"""

import threading
import time

from gravador import diferenca

PADRAO = {
    "automatico": "nunca",      # "nunca", "diario" ou "semanal"
    "hora": 3,                  # de madrugada; o acerto da contagem é às 4h
    "dia_semana": 6,            # para o "semanal": 0 = segunda ... 6 = domingo
}
OPCOES = ("nunca", "diario", "semanal")
GUARDAR = ("automatico", "ultimo_automatico", "historico")
DIAS = ("segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo")
LIMIAR_PARADA = 0.06            # menos de 6% da imagem mudando em 2 s = a câmera parou de girar


def seg(valor):
    return f"{valor:.2f}".replace(".", ",") + " s"


class Reinicio:
    # tempos (em segundos); os testes usam valores menores
    PARA_DESLIGAR = 60          # quanto espera a câmera cair depois do pedido
    PARA_VOLTAR = 300           # quanto espera ela voltar a responder
    PARA_IMAGEM = 240           # quanto espera a imagem voltar depois que ela responde
    IMAGEM_PARADA = 12          # imagem parada por esse tempo = terminou o giro de calibração dela
    LIMITE_PARADA = 240
    SEM_IMAGEM = 60             # sem a imagem da central: espera esse tempo pelo giro dela
    INTERVALO = 2.0

    def __init__(self, config, motor, ronda, gravador, trava_motor, salvar, reconectar=None, log=print):
        self.config_usuario = {k: v for k, v in (config or {}).items()
                               if k in GUARDAR or (k in PADRAO and PADRAO[k] != v)}
        self.cfg = dict(PADRAO, **self.config_usuario)
        if self.cfg["automatico"] not in OPCOES:
            self.cfg["automatico"] = "nunca"
        self.motor = motor
        self.ronda = ronda
        self.gravador = gravador
        self.trava_motor = trava_motor
        self.salvar = salvar
        self.reconectar = reconectar    # função que refaz a conexão ONVIF (True se conseguiu)
        self.log = log
        self.fazendo = None
        self.mensagem = ""
        self.historico = list(self.cfg.get("historico") or [])[-10:]

    # ------------------------------------------------------------------ painel

    def estado(self):
        resposta = self.motor.resposta_recente() if hasattr(self.motor, "resposta_recente") else None
        return {
            "fazendo": self.fazendo,
            "mensagem": self.mensagem,
            "automatico": self.cfg["automatico"],
            "hora": self.cfg["hora"],
            "proximo": self._texto_proximo(),
            "resposta_motor": round(resposta, 2) if resposta is not None else None,
            "ultimo": self.historico[-1] if self.historico else None,
        }

    def _texto_proximo(self):
        c = self.cfg
        if c["automatico"] == "diario":
            return f"todo dia às {c['hora']}h"
        if c["automatico"] == "semanal":
            return f"todo {DIAS[c['dia_semana']]} às {c['hora']}h"
        return None

    def configurar(self, mudancas):
        if mudancas.get("automatico") in OPCOES:
            self.cfg["automatico"] = mudancas["automatico"]
            self.log(f"[câmera] reinício automático: {self._texto_proximo() or 'desligado'}")
            self._salvar()
        return self.estado()

    def pedir(self, acao):
        if acao != "reiniciar":
            return False, "ação desconhecida"
        if self.fazendo:
            return False, "a câmera já está reiniciando"
        if self.ronda and self.ronda.fazendo:
            return False, "a câmera está ocupada (ronda ou acerto); tente quando terminar"
        threading.Thread(target=self.reiniciar, args=("pelo painel",), daemon=True).start()
        return True, "reiniciando a câmera (uns 5 minutos; a imagem some e volta)"

    # ------------------------------------------------------------------ agenda

    def iniciar(self):
        threading.Thread(target=self._laco, daemon=True).start()

    def _medir_ao_ligar(self):
        """Mede o motor uma vez ao ligar a central (3 comandos de parar, que não mexem a câmera)."""
        if self.motor.resposta_recente() is None and self.trava_motor.acquire(blocking=False):
            try:
                resposta = self.motor.tempo_de_resposta()
                self.log(f"[câmera] o motor está respondendo em {seg(resposta)}")
            finally:
                self.trava_motor.release()

    def _laco(self):
        time.sleep(5)
        try:
            self._medir_ao_ligar()
        except Exception as e:
            self.log(f"[câmera] não consegui medir o motor: {e}")
        while True:
            time.sleep(20)
            try:
                if self._hora_de_reiniciar(time.time()):
                    self.cfg["ultimo_automatico"] = time.strftime("%Y-%m-%d")
                    self._salvar()
                    self.reiniciar("automático")
            except Exception as e:  # o reinício nunca pode derrubar a central
                self.mensagem = f"erro: {e}"
                self.log(f"[câmera] erro: {e}")

    def _hora_de_reiniciar(self, agora):
        c = self.cfg
        local = time.localtime(agora)
        if c["automatico"] == "nunca" or self.fazendo or local.tm_hour != c["hora"]:
            return False
        if c["automatico"] == "semanal" and local.tm_wday != c["dia_semana"]:
            return False
        if c.get("ultimo_automatico") == time.strftime("%Y-%m-%d", local):
            return False
        if self.ronda and self.ronda.fazendo:
            return False
        if self.gravador and self.gravador.evento:  # gravando um movimento: espera terminar
            return False
        return True

    # ------------------------------------------------------------------ reinício

    def _ignorar(self, segundos):
        if self.gravador:
            self.gravador.ignorar_movimento(segundos)  # o giro de calibração não é movimento delas

    def _imagem_chegando(self, desde):
        g = self.gravador
        return bool(g and g.quadro_pequeno and g.quadro_hora > desde and time.time() - g.quadro_hora < 5)

    def _esperar(self, condicao, limite):
        fim = time.time() + limite
        while time.time() < fim:
            self._ignorar(30)
            if condicao():
                return True
            time.sleep(self.INTERVALO)
        return False

    def _esperar_desligar(self, pedido):
        """A câmera caiu? (não responde mais, ou a imagem parou de chegar)"""
        def caiu():
            if self.gravador and self.gravador.quadro_hora and time.time() - self.gravador.quadro_hora > 8 \
                    and self.gravador.quadro_hora > pedido - 30:
                return True
            return not self.motor.responde()
        return self._esperar(caiu, self.PARA_DESLIGAR)

    def _esperar_voltar(self):
        inicio, reconectou = time.time(), False

        def voltou():
            nonlocal reconectou
            if self.motor.responde():
                return True
            # metade do tempo sem resposta: talvez a conexão ONVIF antiga não sirva mais
            if self.reconectar and not reconectou and time.time() - inicio > self.PARA_VOLTAR / 2:
                reconectou = True
                self.log("[câmera] refazendo a conexão com o motor")
                return bool(self.reconectar())
            return False
        time.sleep(min(10, self.PARA_VOLTAR / 10))  # ela leva alguns segundos para desligar de vez
        return self._esperar(voltou, self.PARA_VOLTAR)

    def _esperar_imagem_parada(self):
        """Espera a câmera terminar o giro de calibração dela: imagem quase igual à de 2 s antes,
        por alguns segundos seguidos."""
        g = self.gravador
        recentes, parada_desde, ultimo = [], None, 0.0
        fim = time.time() + self.LIMITE_PARADA
        while time.time() < fim:
            self._ignorar(30)
            if g.quadro_hora > ultimo and g.quadro_pequeno:
                ultimo, quadro = g.quadro_hora, g.quadro_pequeno
                velhos = [q for t, q in recentes if ultimo - t >= 2]
                recentes = [(t, q) for t, q in recentes if ultimo - t < 4] + [(ultimo, quadro)]
                if velhos:
                    if diferenca(velhos[-1], quadro) < LIMIAR_PARADA:
                        parada_desde = parada_desde or ultimo
                        if ultimo - parada_desde >= self.IMAGEM_PARADA:
                            return True
                    else:
                        parada_desde = None
            time.sleep(0.25)
        return False

    def reiniciar(self, motivo):
        """Faz o reinício completo (demora alguns minutos). Devolve True se tudo deu certo."""
        if not self.trava_motor.acquire(timeout=60):
            self.mensagem = "o motor está ocupado; tente de novo daqui a pouco"
            return False
        r, g = self.ronda, self.gravador
        self.fazendo = "preparando"
        if r:
            r.fazendo = "reiniciando"   # a ronda e o Acompanhar esperam
        registro = {"quando": time.strftime("%d/%m %H:%M"), "motivo": motivo, "antes": None,
                    "depois": None, "ok": False}
        try:
            referencia = None
            if r and r.calibrada():
                self.mensagem = "indo para o ponto padrão antes de reiniciar"
                r._ir_para(r.cfg["ponto_padrao"])
                r._desfazer_inclinacao()
                try:
                    referencia = r.quadro_parado()
                except RuntimeError:
                    referencia = None   # sem imagem agora: reencontra a posição sem comparar
            self.motor.esquecer_tempos()
            antes = self.motor.tempo_de_resposta()
            registro["antes"] = round(antes, 2)
            self.log(f"[câmera] reiniciando ({motivo}); o motor responde em {seg(antes)}")

            self.fazendo = "desligando"
            self.mensagem = "pedindo para a câmera reiniciar…"
            pedido = time.time()
            self._ignorar(60)
            aceitou = self.motor.reiniciar_camera()
            if not self._esperar_desligar(pedido):
                self.mensagem = ("a câmera não aceitou reiniciar pela rede: tire-a da tomada por 10 s e "
                                 "depois use 'Acertar contagem agora'" if not aceitou else
                                 "a câmera disse que ia reiniciar, mas continuou ligada")
                self.log(f"[câmera] {self.mensagem}")
                registro["erro"] = self.mensagem
                return False
            desligou = time.time()
            self.log(f"[câmera] desligou {desligou - pedido:.0f}s depois do pedido; esperando voltar")

            self.fazendo = "voltando"
            self.mensagem = "câmera reiniciando… (a imagem some por 1 a 2 minutos)"
            if not self._esperar_voltar():
                self.mensagem = "a câmera não voltou em 5 minutos; confira se ela está ligada"
                self.log(f"[câmera] {self.mensagem}")
                registro["erro"] = self.mensagem
                return False
            voltou = time.time()
            self.log(f"[câmera] voltou a responder {voltou - desligou:.0f}s depois de desligar")

            self.fazendo = "esperando_imagem"
            if g:
                self.mensagem = "câmera de volta; esperando a imagem e o giro de calibração dela terminar"
                g.tentar_de_novo_logo()
                if not self._esperar(lambda: self._imagem_chegando(voltou), self.PARA_IMAGEM):
                    self.log("[câmera] a imagem não voltou; acerto a posição sem conferir pela imagem")
                    referencia = None
                elif not self._esperar_imagem_parada():
                    self.log("[câmera] a imagem não parou de mudar; sigo assim mesmo")
            else:
                self.mensagem = "câmera de volta; esperando o giro de calibração dela terminar"
                time.sleep(self.SEM_IMAGEM)

            if r:
                self.fazendo = "reencontrando"
                self.mensagem = "reencontrando a posição (pode girar até a ponta e voltar)"
                try:
                    resultado = r.reencontrar_posicao(referencia)
                except RuntimeError as e:   # a imagem sumiu no meio: pelo menos acerta a contagem
                    self.log(f"[câmera] {e}; acertando só a contagem")
                    r._encostar_na_ponta(completo=True)
                    r._ir_para(r.cfg["ponto_padrao"])
                    r.inclinacao = 0
                    resultado = "contagem acertada (sem conferir a inclinação)"
                self.log(f"[câmera] posição: {resultado}")
            else:
                resultado = "a posição pode ter mudado"

            self.motor.esquecer_tempos()
            depois = self.motor.tempo_de_resposta()
            registro.update(depois=round(depois, 2), ok=True, resultado=resultado)
            self.mensagem = (f"câmera reiniciada às {time.strftime('%H:%M')}: o motor respondia em "
                             f"{seg(antes)} e agora responde em {seg(depois)}; {resultado}")
            self.log(f"[câmera] {self.mensagem}")
            return True
        except Exception as e:
            self.mensagem = f"erro no reinício: {e}"
            self.log(f"[câmera] {self.mensagem}")
            registro["erro"] = str(e)
            return False
        finally:
            self.fazendo = None
            if r:
                r.fazendo = None
                r.ultimo_movimento = time.time()
            self.historico = (self.historico + [registro])[-10:]
            self._salvar()
            self._ignorar(10)
            self.trava_motor.release()

    def _salvar(self):
        self.cfg["historico"] = self.historico
        for chave in GUARDAR:
            if chave in self.cfg:
                self.config_usuario[chave] = self.cfg[chave]
        self.salvar(dict(self.config_usuario))
