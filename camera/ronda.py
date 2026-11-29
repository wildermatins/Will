"""
Ronda horizontal da câmera, bem espaçada (usada pela central.py).

Calibração (uma vez, automática): a câmera vai para a esquerda até a imagem parar de mudar
(chegou na ponta), depois para a direita até a outra ponta, contando os passos, e volta.
A posição de onde ela saiu vira o "ponto padrão".

Ronda: vai até a ponta esquerda, percorre tudo para a direita parando alguns segundos a
cada trecho e volta ao ponto padrão. Se a IA vir cachorro, manda para o Drive uma foto
(a melhor da ronda). Só acontece no horário escolhido, com a gravação ligada e quando
nada se mexeu nos últimos minutos (se elas estão aparecendo, não precisa procurar).
"""

import threading
import time

from gravador import diferenca

PADRAO = {
    "ativa": True,
    "intervalo_horas": 3,
    "hora_inicio": 8,
    "hora_fim": 21,
    "minutos_sem_movimento": 15,
    "minutos_ate_a_primeira": 30,
    "passos_por_parada": 10,
    "segundos_por_parada": 6,
    "passos_calibracao": 8,
    "max_passos": 400,
    "total_passos": None,       # de uma ponta à outra (medido na calibração)
    "ponto_padrao": None,       # passos contados a partir da ponta esquerda
    "segundos_imagem": 3.0,     # tempo para a imagem nova chegar depois de mexer
    "segundos_por_passo": 0.5,
}
LIMIAR_PARADO = 0.06  # menos de 6% da imagem mudou depois de mandar andar = câmera parada


class Ronda:
    def __init__(self, config, motor, gravador, trava_motor, salvar, log=print):
        self.cfg = dict(PADRAO, **(config or {}))
        self.motor = motor
        self.gravador = gravador
        self.trava_motor = trava_motor
        self.salvar = salvar
        self.log = log
        self.posicao = self.cfg["ponto_padrao"]
        self.fazendo = None             # "calibrando" | "ronda" | None
        self.mensagem = ""
        self.ultima = None
        self.proxima = time.time() + self.cfg["minutos_ate_a_primeira"] * 60
        self._fim_movimento = 0.0

    # ------------------------------------------------------------------ painel

    def calibrada(self):
        return bool(self.cfg["total_passos"]) and self.cfg["ponto_padrao"] is not None

    def estado(self):
        c = self.cfg
        return {
            "ativa": c["ativa"],
            "calibrada": self.calibrada(),
            "fazendo": self.fazendo,
            "mensagem": self.mensagem,
            "proxima": time.strftime("%H:%M", time.localtime(self.proxima)) if c["ativa"] else None,
            "ultima": self.ultima,
            "intervalo_horas": c["intervalo_horas"],
            "horario": [c["hora_inicio"], c["hora_fim"]],
            "total_passos": c["total_passos"],
            "ponto_padrao": c["ponto_padrao"],
            "posicao": self.posicao,
        }

    def configurar(self, mudancas):
        if "ativa" in mudancas:
            self.cfg["ativa"] = bool(mudancas["ativa"])
            if self.cfg["ativa"]:
                self.proxima = max(self.proxima, time.time() + 60)
            self._salvar()
        return self.estado()

    def pedir(self, acao):
        """acao: 'agora', 'calibrar' ou 'ponto_padrao'. Devolve (ok, mensagem)."""
        if self.fazendo:
            return False, "a câmera já está fazendo a " + ("calibração" if self.fazendo == "calibrando" else "ronda")
        if acao == "ponto_padrao":
            if self.posicao is None:
                return False, "calibre a ronda primeiro"
            self.cfg["ponto_padrao"] = self.posicao
            self._salvar()
            return True, "ponto padrão atualizado"
        if acao not in ("agora", "calibrar"):
            return False, "ação desconhecida"
        threading.Thread(target=self._executar, args=(acao == "calibrar",), daemon=True).start()
        return True, "começando"

    def registrar_movimento(self, passos_horizontais):
        """O painel girou a câmera: atualiza a posição estimada."""
        if self.posicao is None or not self.cfg["total_passos"]:
            return
        self.posicao = max(0, min(self.cfg["total_passos"], self.posicao + passos_horizontais))

    # ------------------------------------------------------------------ agenda

    def iniciar(self):
        threading.Thread(target=self._laco, daemon=True).start()

    def _laco(self):
        while True:
            time.sleep(30)
            try:
                if self._pode_comecar(time.time()):
                    self._executar(calibrar=not self.calibrada())
            except Exception as e:  # a ronda nunca pode derrubar a central
                self.mensagem = f"erro: {e}"
                self.log(f"[ronda] erro: {e}")

    def _pode_comecar(self, agora):
        c, g = self.cfg, self.gravador
        if not c["ativa"] or self.fazendo or agora < self.proxima:
            return False
        if not (c["hora_inicio"] <= time.localtime(agora).tm_hour < c["hora_fim"]):
            return False
        if not g.ativo:  # gravação pausada (você está em casa)
            return False
        if g.ultimo_movimento and agora - g.ultimo_movimento < c["minutos_sem_movimento"] * 60:
            return False  # elas estão aparecendo: não precisa procurar
        return True

    # ------------------------------------------------------------------ execução

    def _executar(self, calibrar):
        if not self.trava_motor.acquire(timeout=30):
            self.mensagem = "motor ocupado; tento mais tarde"
            return
        try:
            if calibrar or not self.calibrada():
                self.fazendo = "calibrando"
                self.mensagem = "calibrando: procurando as pontas (alguns minutos)"
                self.log("[ronda] calibrando...")
                if not self._calibrar():
                    return
            self.fazendo = "ronda"
            self.mensagem = "fazendo a ronda"
            self.log("[ronda] começando a ronda")
            self._ronda()
        except Exception as e:
            self.mensagem = f"erro: {e}"
            self.log(f"[ronda] erro: {e}")
        finally:
            self.fazendo = None
            self.proxima = time.time() + self.cfg["intervalo_horas"] * 3600
            self.trava_motor.release()

    def _mover(self, dx, passos):
        if passos <= 0:
            return
        spp = self.cfg["segundos_por_passo"]
        self.gravador.ignorar_movimento(passos * spp + self.cfg["segundos_imagem"] + 2)
        self.motor.passos(dx, 0, passos, intervalo=spp)
        self._fim_movimento = time.time()

    def _quadro_depois(self, momento, limite=20):
        g = self.gravador
        fim = time.time() + limite
        while time.time() < fim:
            if g.quadro_hora > momento and g.quadro_pequeno:
                return g.quadro_pequeno, g.quadro_rgb
            time.sleep(0.1)
        raise RuntimeError("a imagem da câmera não está chegando")

    def _mover_e_medir(self, dx, passos):
        antes, _ = self._quadro_depois(self._fim_movimento + self.cfg["segundos_imagem"])
        self._mover(dx, passos)
        depois, _ = self._quadro_depois(self._fim_movimento + self.cfg["segundos_imagem"])
        return diferenca(antes, depois)

    def _ate_a_ponta(self, dx):
        """Anda até a imagem parar de mudar. Devolve quantos passos andou (ou None)."""
        c = self.cfg
        trecho, andou, parados = c["passos_calibracao"], 0, 0
        while andou + parados * trecho < c["max_passos"]:
            if self._mover_e_medir(dx, trecho) < LIMIAR_PARADO:
                parados += 1
                if parados >= 2:  # dois trechos seguidos sem mudar a imagem: é a ponta
                    return andou
            else:
                andou += trecho * (parados + 1)  # um trecho "parado" no meio era só parede lisa
                parados = 0
        return None

    def _calibrar(self):
        c = self.cfg
        esquerda = self._ate_a_ponta(-1)
        if esquerda is None:
            self.mensagem = "não achei a ponta esquerda (a câmera gira sem parar?)"
            return False
        total = self._ate_a_ponta(+1)
        if not total or total < 2 * c["passos_calibracao"]:
            self.mensagem = "não consegui medir o giro; a imagem estava escura ou mexendo muito?"
            self._mover(+1, esquerda)  # devolve a câmera para onde estava
            return False
        self._mover(-1, total - esquerda)
        c["total_passos"], c["ponto_padrao"] = total, esquerda
        self.posicao = esquerda
        self._salvar()
        self.log(f"[ronda] calibrada: {total} passos de ponta a ponta; ponto padrão no passo {esquerda}")
        return True

    def _ronda(self):
        c = self.cfg
        total, padrao = c["total_passos"], c["ponto_padrao"]
        atual = self.posicao if self.posicao is not None else padrao
        self._mover(-1, atual + 2 * c["passos_calibracao"])  # com folga, para garantir a ponta
        self.posicao = 0
        melhor, paradas = None, 0  # (confiança, imagem, parada) da melhor visão de cachorro
        while self.posicao < total:
            n = min(c["passos_por_parada"], total - self.posicao)
            self._mover(+1, n)
            self.posicao += n
            paradas += 1
            inicio_parada = time.time()
            _, rgb = self._quadro_depois(self._fim_movimento + c["segundos_imagem"])
            if rgb is not None and self.gravador.ia:
                achados = self.gravador.analisar_agora(rgb)
                if achados and (melhor is None or achados[0][1] > melhor[0]):
                    melhor = (achados[0][1], rgb, paradas)
            time.sleep(max(0, c["segundos_por_parada"] - (time.time() - inicio_parada)))
        self._mover(-1, total - padrao)
        self.posicao = padrao
        foto = None
        if melhor:
            foto = self.gravador.salvar_foto(melhor[1], time.strftime("%Y-%m-%d_%Hh%Mm%Ss") + "_ronda_cachorro.jpg")
            self.log(f"[ronda] cachorro visto na parada {melhor[2]} ({melhor[0] * 100:.0f}%)")
        self.ultima = {"hora": time.strftime("%H:%M"), "paradas": paradas, "cachorro": bool(melhor)}
        self.mensagem = (f"última ronda às {self.ultima['hora']}: "
                         + ("cachorro visto (foto no Drive)" if foto else
                            "cachorro visto" if melhor else "nenhum cachorro à vista"))
        self.log("[ronda] " + self.mensagem)

    def _salvar(self):
        self.salvar(dict(self.cfg))
