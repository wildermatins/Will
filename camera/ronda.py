"""
Ronda horizontal da câmera, bem espaçada (usada pela central.py).

Calibração (uma vez, automática): a câmera vai para a esquerda até a imagem parar de mudar
(chegou na ponta), depois para a direita até a outra ponta, contando os passos, e volta.
A posição de onde ela saiu vira o "ponto padrão".

Trecho: com as setas do painel você marca o INÍCIO e o FIM da área que interessa (para não
ficar olhando a parede) e o PONTO PADRÃO, onde a câmera fica no resto do tempo.

Ronda: vai direto ao início do trecho, percorre até o fim parando alguns segundos a cada
pedaço e volta ao ponto padrão. Se a IA vir cachorro, manda para o Drive uma foto (a melhor
da ronda).

Acerto da contagem: como a posição é contada em passos, uma vez por dia (de madrugada, sem
ninguém olhando) a câmera encosta numa ponta e volta ao ponto padrão, para a contagem não ir
acumulando erro. Ela anda o giro inteiro até a ponta: assim acerta mesmo se a posição contada
estiver bem errada (a câmera reiniciou, faltou luz, alguém girou pelo app Yoosee...).

Depois de um reinício da câmera (reinicio.py), reencontrar_posicao() faz esse acerto e ainda
corrige a inclinação, comparando a imagem com a de antes do reinício.
"""

import threading
import time

from gravador import diferenca, separar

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
    "trecho_inicio": None,      # área da ronda (passos a partir da ponta esquerda);
    "trecho_fim": None,         # sem marcar = o giro inteiro
    "encostar_na_ponta": False,  # True = acertar a contagem antes de toda ronda (passa pela parede)
    "hora_acerto": 4,            # acerto diário da contagem (None = nunca)
    "minutos_para_voltar": 3,    # parada fora do ponto padrão por esse tempo -> volta (0 = nunca)
    "segundos_imagem": 3.0,     # tempo para a imagem nova chegar depois de mexer
    "segundos_por_passo": 0.5,
    "motor_em_rajada": False,   # o teste de velocidade liga se a câmera aceitar comandos sobrepostos
}
LIMIAR_PARADO = 0.06  # menos de 6% da imagem mudou depois de mandar andar = câmera parada
LIMIAR_MESMO_LUGAR = 0.08  # depois de reiniciar: menos de 8% diferente da imagem de antes = mesmo lugar
OCUPADA = {"calibrando": "a câmera está calibrando", "ronda": "a câmera está fazendo a ronda",
           "indo": "a câmera está indo para o ponto padrão", "testando": "a câmera está testando a velocidade",
           "reiniciando": "a câmera está reiniciando"}

# O que a ronda guarda no config.json: só o que você marcou/mediu. O resto segue o PADRAO do
# programa, para as melhorias novas valerem sem precisar apagar nada.
GUARDAR = ("ativa", "total_passos", "ponto_padrao", "trecho_inicio", "trecho_fim", "segundos_por_passo",
           "motor_em_rajada")
INTERVALOS_TESTE = (0.5, 0.3, 0.2, 0.12)  # segundos entre comandos testados no teste de velocidade
# Padrões da primeira versão, que eram salvos junto por engano: se o valor salvo é igual a
# um deles, era só o padrão antigo (não uma escolha sua) e é descartado ao ligar.
PADRAO_V1 = {"intervalo_horas": 3, "hora_inicio": 8, "hora_fim": 21, "minutos_sem_movimento": 15,
             "minutos_ate_a_primeira": 30, "passos_por_parada": 10, "segundos_por_parada": 6,
             "passos_calibracao": 8, "max_passos": 400, "segundos_imagem": 3.0,
             "segundos_por_passo": 0.5, "encostar_na_ponta": True}


def limpar_config(config, guardar, padroes_antigos, padrao_atual):
    """Tira do config salvo os valores que eram só padrões (antigos ou atuais)."""
    limpo = {}
    for chave, valor in (config or {}).items():
        if chave in guardar:
            limpo[chave] = valor
        elif chave in padroes_antigos and padroes_antigos[chave] == valor:
            continue
        elif chave in padrao_atual and padrao_atual[chave] == valor:
            continue
        else:
            limpo[chave] = valor  # um ajuste feito à mão no config.json: mantém
    return limpo


class Ronda:
    def __init__(self, config, motor, gravador, trava_motor, salvar, log=print):
        self.config_usuario = limpar_config(config, GUARDAR, PADRAO_V1, PADRAO)
        self.cfg = dict(PADRAO, **self.config_usuario)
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
        self.inclinacao = 0              # passos para cima (+) ou para baixo (-) desde o ponto padrão
        self.ultimo_movimento = time.time()
        self.alvo_visto_ha = None        # (central) segundos desde que o Acompanhar viu o alvo, ou None
        self.teste_velocidade = None     # resultado do último teste de velocidade do motor
        if hasattr(motor, "rajada"):
            motor.rajada = bool(self.cfg["motor_em_rajada"])
        self._dia_do_acerto = time.strftime("%Y-%m-%d")  # o primeiro acerto é na próxima madrugada

    # ------------------------------------------------------------------ painel

    def calibrada(self):
        return bool(self.cfg["total_passos"]) and self.cfg["ponto_padrao"] is not None

    def trecho(self):
        """(início, fim) da área da ronda, em passos a partir da ponta esquerda."""
        c = self.cfg
        total = c["total_passos"] or 0
        inicio = c["trecho_inicio"] if c["trecho_inicio"] is not None else 0
        fim = c["trecho_fim"] if c["trecho_fim"] is not None else total
        inicio, fim = sorted((max(0, min(total, inicio)), max(0, min(total, fim))))
        return inicio, fim

    def estado(self):
        c = self.cfg
        return {
            "trecho": list(self.trecho()) if self.calibrada() else None,
            "trecho_marcado": c["trecho_inicio"] is not None or c["trecho_fim"] is not None,
            "ativa": c["ativa"],
            "calibrada": self.calibrada(),
            "fazendo": self.fazendo,
            "segundos_por_passo": c["segundos_por_passo"],
            "motor_em_rajada": c["motor_em_rajada"],
            "teste_velocidade": self.teste_velocidade,
            "mensagem": self.mensagem,
            "proxima": time.strftime("%H:%M", time.localtime(self.proxima)) if c["ativa"] else None,
            "ultima": self.ultima,
            "intervalo_horas": c["intervalo_horas"],
            "horario": [c["hora_inicio"], c["hora_fim"]],
            "total_passos": c["total_passos"],
            "ponto_padrao": c["ponto_padrao"],
            "posicao": self.posicao,
            "inclinacao": self.inclinacao,
            "minutos_para_voltar": c["minutos_para_voltar"],
        }

    def configurar(self, mudancas):
        if "ativa" in mudancas:
            self.cfg["ativa"] = bool(mudancas["ativa"])
            if self.cfg["ativa"]:
                self.proxima = max(self.proxima, time.time() + 60)
            self._salvar()
        return self.estado()

    def pedir(self, acao):
        """acao: agora, calibrar, ir_padrao, ponto_padrao, marcar_inicio, marcar_fim ou
        limpar_trecho. Devolve (ok, mensagem)."""
        if self.fazendo:
            return False, OCUPADA.get(self.fazendo, "a câmera está ocupada")
        marcas = {"ponto_padrao": ("ponto_padrao", "ponto padrão"),
                  "marcar_inicio": ("trecho_inicio", "início do trecho"),
                  "marcar_fim": ("trecho_fim", "fim do trecho")}
        if acao in marcas:
            if self.posicao is None or not self.calibrada():
                return False, "faça a primeira ronda (calibração) antes de marcar posições"
            chave, nome = marcas[acao]
            self.cfg[chave] = self.posicao
            if chave == "ponto_padrao":
                self.inclinacao = 0  # a inclinação de agora passa a ser a do ponto padrão
            self._salvar()
            self.mensagem = f"{nome} marcado no passo {self.posicao}"
            self.log(f"[ronda] {self.mensagem}")
            return True, self.mensagem
        if acao == "limpar_trecho":
            self.cfg["trecho_inicio"] = self.cfg["trecho_fim"] = None
            self._salvar()
            self.mensagem = "trecho apagado: a ronda volta a percorrer o giro inteiro"
            self.log(f"[ronda] {self.mensagem}")
            return True, self.mensagem
        if acao in ("ir_padrao", "acertar"):
            if not self.calibrada() or self.posicao is None:
                return False, "faça a primeira ronda (calibração) antes"
            if acao == "ir_padrao":
                threading.Thread(target=self._executar, args=(False, True), daemon=True).start()
                return True, "indo para o ponto padrão"
            threading.Thread(target=self._executar, kwargs={"calibrar": False, "so_acertar": True},
                             daemon=True).start()
            return True, "acertando a contagem (gira até a ponta e volta; 1 a 3 minutos)"
        if acao == "velocidade":
            if not self.calibrada():
                return False, "faça a primeira ronda (calibração) antes"
            threading.Thread(target=self._executar_teste_velocidade, daemon=True).start()
            return True, "testando a velocidade do motor (uns 2 minutos; a câmera vai girar)"
        if acao not in ("agora", "calibrar"):
            return False, "ação desconhecida"
        threading.Thread(target=self._executar, args=(acao == "calibrar",), daemon=True).start()
        return True, "começando"

    def registrar_movimento(self, passos_horizontais):
        """Alguém girou a câmera (painel ou Acompanhar): atualiza a posição estimada."""
        self.ultimo_movimento = time.time()
        if self.posicao is None or not self.cfg["total_passos"]:
            return
        self.posicao = max(0, min(self.cfg["total_passos"], self.posicao + passos_horizontais))

    def registrar_inclinacao(self, passos_verticais):
        """Alguém inclinou a câmera: guarda quanto, para desfazer ao voltar ao ponto padrão."""
        self.ultimo_movimento = time.time()
        self.inclinacao += passos_verticais

    # ------------------------------------------------------------------ agenda

    def iniciar(self):
        threading.Thread(target=self._laco, daemon=True).start()

    def _laco(self):
        while True:
            time.sleep(10)
            try:
                if self._hora_do_acerto(time.time()):
                    self._dia_do_acerto = time.strftime("%Y-%m-%d")
                    self._executar(calibrar=False, so_acertar=True)
                elif self._hora_de_voltar(time.time()):
                    minutos = self.cfg["minutos_para_voltar"]
                    self.log(f"[ronda] câmera parada há {minutos} min fora do ponto padrão: voltando")
                    self._executar(calibrar=False, so_ir_padrao=True)
                    self.mensagem = f"voltou ao ponto padrão ({minutos} min parada)"
                elif self._pode_comecar(time.time()):
                    self._executar(calibrar=not self.calibrada())
            except Exception as e:  # a ronda nunca pode derrubar a central
                self.mensagem = f"erro: {e}"
                self.log(f"[ronda] erro: {e}")

    def _hora_de_voltar(self, agora):
        c = self.cfg
        minutos = c["minutos_para_voltar"]
        if not minutos or self.fazendo or not self.calibrada() or self.posicao is None:
            return False
        if self.posicao == c["ponto_padrao"] and self.inclinacao == 0:
            return False
        if agora - self.ultimo_movimento < minutos * 60:
            return False
        if self.alvo_visto_ha:  # o Acompanhar está de olho em alguém aqui: não sai
            visto = self.alvo_visto_ha()
            if visto is not None and visto < minutos * 60:
                return False
        return True

    def _hora_do_acerto(self, agora):
        hora = self.cfg["hora_acerto"]
        return (hora is not None and self.calibrada() and not self.fazendo
                and time.localtime(agora).tm_hour == hora
                and self._dia_do_acerto != time.strftime("%Y-%m-%d", time.localtime(agora)))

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

    def _executar(self, calibrar, so_ir_padrao=False, so_acertar=False):
        if not self.trava_motor.acquire(timeout=30):
            self.mensagem = "motor ocupado; tento mais tarde"
            return
        if so_ir_padrao or so_acertar:
            try:
                self.fazendo = "indo"
                if so_acertar:
                    self.mensagem = "acertando a contagem de passos (gira até a ponta e volta)"
                    self.log("[ronda] acertando a contagem de passos")
                    self._encostar_na_ponta(completo=True)
                self._ir_para(self.cfg["ponto_padrao"])
                self._desfazer_inclinacao()
                self.mensagem = ("contagem acertada; câmera no ponto padrão" if so_acertar
                                 else "câmera no ponto padrão")
                if so_acertar:
                    self.log(f"[ronda] {self.mensagem}{self._texto_resposta()}")
            except Exception as e:
                self.mensagem = f"erro: {e}"
                self.log(f"[ronda] erro: {e}")
            finally:
                self.fazendo = None
                self.trava_motor.release()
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

    def _texto_resposta(self):
        resposta = self.motor.resposta_recente() if hasattr(self.motor, "resposta_recente") else None
        if resposta is None:
            return ""
        return f" (o motor está respondendo em {resposta:.2f} s)".replace(".", ",")

    def _mover(self, dx, passos):
        if passos <= 0:
            return
        spp = self.cfg["segundos_por_passo"]
        self.gravador.ignorar_movimento(passos * spp + self.cfg["segundos_imagem"] + 2)
        self.motor.passos(dx, 0, passos, intervalo=spp)
        self._fim_movimento = time.time()
        # o motor de verdade pode demorar mais que o previsto: ignora a partir de quando parou
        self.gravador.ignorar_movimento(self.cfg["segundos_imagem"] + 2)

    # ------------------------------------------------------------------ velocidade do motor

    @staticmethod
    def deslocamento_horizontal(antes, depois, largura=160, altura=90, max_lag=100):
        """Quantos pontos (de 160) a imagem andou para a esquerda entre dois quadros pequenos.
        Positivo = a câmera girou para a direita. Compara a média de cada coluna."""
        def perfil(q):
            return [sum(q[y * largura + x] for y in range(altura)) / altura for x in range(largura)]
        pa, pb = perfil(antes), perfil(depois)
        melhor, melhor_lag = None, 0
        for lag in range(-max_lag, max_lag + 1):
            xs = range(max(0, lag), min(largura, largura + lag))
            if len(xs) < 40:
                continue
            erro = sum(abs(pa[x] - pb[x - lag]) for x in xs) / len(xs)
            if melhor is None or erro < melhor:
                melhor, melhor_lag = erro, lag
        return melhor_lag

    @staticmethod
    def deslocamento_vertical(antes, depois, largura=160, altura=90, max_lag=50, minimo=40):
        """Quantas linhas (de 90) a imagem SUBIU entre dois quadros pequenos e quão parecidas as duas
        ficam com esse ajuste (correlação de -1 a 1). Positivo = a câmera está apontando mais para
        baixo do que antes. Compara o brilho médio de cada linha, sem ligar para a claridade geral."""
        def perfil(q):
            return [sum(q[y * largura:(y + 1) * largura]) / largura for y in range(altura)]

        def correlacao(a, b):
            n = len(a)
            ma, mb = sum(a) / n, sum(b) / n
            va = sum((x - ma) ** 2 for x in a)
            vb = sum((y - mb) ** 2 for y in b)
            if va < 1e-6 or vb < 1e-6:
                return 0.0
            return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (va * vb) ** 0.5

        pa, pb = perfil(antes), perfil(depois)
        melhor, melhor_lag = -2.0, 0
        for lag in range(-max_lag, max_lag + 1):
            ys = range(max(0, lag), min(altura, altura + lag))
            if len(ys) < minimo:
                continue
            r = correlacao([pa[y] for y in ys], [pb[y - lag] for y in ys])
            if r > melhor + 1e-9 or (abs(r - melhor) <= 1e-9 and abs(lag) < abs(melhor_lag)):
                melhor, melhor_lag = r, lag
        return melhor_lag, melhor

    @staticmethod
    def diferenca_deslocada(antes, depois, dx=0, dy=0, largura=160, altura=90, limite=25):
        """Como diferenca(), mas comparando 'antes' com 'depois' deslocado (dx colunas para a esquerda,
        dy linhas para cima), só na parte que aparece nas duas."""
        mudou = conta = 0
        for y in range(max(0, dy), min(altura, altura + dy)):
            la, lb = y * largura, (y - dy) * largura
            for x in range(max(0, dx), min(largura, largura + dx)):
                d = antes[la + x] - depois[lb + x - dx]
                conta += 1
                if d > limite or d < -limite:
                    mudou += 1
        return mudou / max(1, conta)

    def _medir(self, funcao_movimento):
        """Executa um movimento e devolve (quanto a imagem andou, segundos que levou)."""
        antes, _ = self._quadro_depois(self._fim_movimento + self.cfg["segundos_imagem"])
        self.gravador.ignorar_movimento(30)
        inicio = time.time()
        funcao_movimento()
        duracao = time.time() - inicio
        self._fim_movimento = time.time()
        depois, _ = self._quadro_depois(self._fim_movimento + self.cfg["segundos_imagem"])
        return self.deslocamento_horizontal(antes, depois), duracao

    def _executar_teste_velocidade(self):
        if not self.trava_motor.acquire(timeout=30):
            self.mensagem = "motor ocupado; tente de novo"
            return
        try:
            self.fazendo = "testando"
            self.mensagem = "testando a velocidade do motor…"
            self.log("[ronda] teste de velocidade do motor")
            self._desfazer_inclinacao()
            meio = self.cfg["total_passos"] // 2   # longe das pontas, para ter espaço dos dois lados
            rajada_antes = getattr(self.motor, "rajada", False)
            if hasattr(self.motor, "rajada"):
                self.motor.rajada = False
            self._ir_para(meio)
            resposta = self.motor.tempo_de_resposta() if hasattr(self.motor, "tempo_de_resposta") else None
            if resposta is not None:
                self.log(f"[ronda] a câmera demora {resposta:.2f}s para responder cada comando")
            resultados, n = [], 4
            onvif = getattr(self.motor, "onvif", self.motor)   # mede o ONVIF, não o giro pelo Yoosee
            modos = [("normal", i) for i in INTERVALOS_TESTE]
            if hasattr(self.motor, "passos_em_rajada"):
                modos += [("rajada", 0.3), ("rajada", 0.15)]
            for modo, intervalo in modos:
                if modo == "rajada":
                    ida = lambda: self.motor.passos_em_rajada(+1, 0, n, intervalo)  # noqa: E731
                    volta = lambda: self.motor.passos_em_rajada(-1, 0, n, intervalo)  # noqa: E731
                else:
                    ida = lambda: onvif.passos(+1, 0, n, intervalo=intervalo)  # noqa: E731
                    volta = lambda: onvif.passos(-1, 0, n, intervalo=intervalo)  # noqa: E731
                andou, duracao = self._medir(ida)
                self._medir(volta)
                resultados.append({"modo": modo, "intervalo": intervalo, "por_passo": round(andou / n, 2),
                                   "velocidade": round(andou / max(duracao, 0.01), 1)})
                nome = "sem esperar resposta, " if modo == "rajada" else ""
                self.log(f"[ronda] {nome}comando a cada {intervalo}s: {andou / n:.1f} pontos por passo, "
                         f"{andou / max(duracao, 0.01):.0f} pontos/s")
            continuo, duracao = self._medir(lambda: self.motor.continuo(+1, 0, 0.6))
            self._medir(lambda: self.motor.continuo(-1, 0, 0.6))
            vel_continuo = round(continuo / max(duracao, 0.01), 1)
            self.log(f"[ronda] modo contínuo: {vel_continuo:.0f} pontos/s")

            base = resultados[0]["por_passo"]
            if base < 1:
                self.mensagem = "não consegui medir: a imagem quase não mudou (sala escura ou parede lisa?)"
                escolhido = None
            else:
                # o mais rápido que ainda anda um passo inteiro por comando (senão a contagem erra)
                bons = [r for r in resultados if r["por_passo"] >= 0.8 * base]
                escolhido = max(bons, key=lambda r: r["velocidade"])
                self.cfg["segundos_por_passo"] = escolhido["intervalo"]
                self.cfg["motor_em_rajada"] = escolhido["modo"] == "rajada"
                rajada_antes = self.cfg["motor_em_rajada"]
                self._salvar()
                ganho = escolhido["velocidade"] / max(resultados[0]["velocidade"], 0.1)
                como = "sem esperar resposta, " if escolhido["modo"] == "rajada" else ""
                self.mensagem = (f"motor ajustado: {como}um comando a cada {escolhido['intervalo']}s "
                                 f"({ganho:.1f}x a velocidade de antes)")
            self.teste_velocidade = {"hora": time.strftime("%H:%M"), "resultados": resultados,
                                     "continuo": vel_continuo, "resposta": resposta,
                                     "escolhido": escolhido["intervalo"] if escolhido else None,
                                     "modo": escolhido["modo"] if escolhido else None}
            if hasattr(self.motor, "rajada"):
                self.motor.rajada = rajada_antes
            self.log(f"[ronda] {self.mensagem}")
            self._ir_para(self.cfg["ponto_padrao"])
        except Exception as e:
            self.mensagem = f"erro no teste de velocidade: {e}"
            self.log(f"[ronda] {self.mensagem}")
        finally:
            self.fazendo = None
            self.trava_motor.release()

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
        self.inclinacao = 0
        self._salvar()
        self.log(f"[ronda] calibrada: {total} passos de ponta a ponta; ponto padrão no passo {esquerda}")
        return True

    def _desfazer_inclinacao(self):
        if not self.inclinacao:
            return
        passos = abs(self.inclinacao)
        spp = self.cfg["segundos_por_passo"]
        self.gravador.ignorar_movimento(passos * spp + self.cfg["segundos_imagem"] + 2)
        self.motor.passos(0, -1 if self.inclinacao > 0 else 1, passos, intervalo=spp)
        self._fim_movimento = time.time()
        self.gravador.ignorar_movimento(self.cfg["segundos_imagem"] + 2)
        self.inclinacao = 0

    def _ir_para(self, alvo):
        atual = self.posicao if self.posicao is not None else self.cfg["ponto_padrao"]
        if alvo > atual:
            self._mover(+1, alvo - atual)
        elif alvo < atual:
            self._mover(-1, atual - alvo)
        self.posicao = alvo

    def _encostar_na_ponta(self, completo=False):
        """Encosta numa ponta (sem parar para olhar) e acerta a contagem.
        completo=True: a posição contada pode estar bem errada (a câmera reiniciou, faltou luz...),
        então anda o giro inteiro na direção da ponta mais perto do ponto padrão. Ao chegar na ponta a
        câmera só para, e os comandos que sobram não fazem nada."""
        c = self.cfg
        total = c["total_passos"]
        folga = 2 * c["passos_calibracao"]
        if completo:
            padrao = c["ponto_padrao"]
            if padrao <= total - padrao:
                self._mover(-1, total + folga)
                self.posicao = 0
            else:
                self._mover(+1, total + folga)
                self.posicao = total
            return
        atual = self.posicao if self.posicao is not None else c["ponto_padrao"]
        if atual <= total - atual:
            self._mover(-1, atual + folga)
            self.posicao = 0
        else:
            self._mover(+1, total - atual + folga)
            self.posicao = total

    # ------------------------------------------------------------------ depois de reiniciar

    def quadro_parado(self):
        """Imagem pequena (cinza) de depois que a câmera parou de mexer."""
        return self._quadro_depois(self._fim_movimento + self.cfg["segundos_imagem"])[0]

    def reencontrar_posicao(self, referencia=None):
        """Depois de a câmera reiniciar (quem chama já segura a trava do motor). Ao ligar, ela gira
        sozinha para se calibrar e pode parar em outro lugar. Se a imagem é a mesma de antes, nada a
        fazer; senão encosta na ponta (acerta a contagem), volta ao ponto padrão e acerta a
        inclinação comparando com a imagem de antes. Devolve um texto curto do que fez."""
        c = self.cfg
        if not self.calibrada():
            return "a ronda ainda não foi calibrada; a posição não foi conferida"
        if referencia is not None:
            agora = self._quadro_depois(time.time())[0]
            dif = diferenca(referencia, agora)
            lado = self.deslocamento_horizontal(referencia, agora)
            linhas, parecido = self.deslocamento_vertical(referencia, agora)
            self.log(f"[ronda] depois de reiniciar, a imagem está {dif * 100:.0f}% diferente da de antes "
                     f"(parece deslocada {lado} pontos para o lado e {linhas} para cima/baixo; "
                     f"semelhança {parecido:.2f})")
            if dif < LIMIAR_MESMO_LUGAR:
                self.posicao, self.inclinacao = c["ponto_padrao"], 0
                self._dia_do_acerto = time.strftime("%Y-%m-%d")
                return "a câmera voltou sozinha para o mesmo lugar"
        self.inclinacao = 0  # a de agora não se sabe; quem acerta é a comparação das imagens
        self._encostar_na_ponta(completo=True)
        self._ir_para(c["ponto_padrao"])
        self._dia_do_acerto = time.strftime("%Y-%m-%d")  # o acerto das 4h já foi feito
        if referencia is None:
            return "contagem acertada (sem imagem de antes para conferir a inclinação)"
        return "contagem acertada; " + self._alinhar_inclinacao(referencia)

    def _inclinar(self, dy, passos):
        spp = self.cfg["segundos_por_passo"]
        self.gravador.ignorar_movimento(passos * spp + self.cfg["segundos_imagem"] + 2)
        self.motor.passos(0, dy, passos, intervalo=spp)
        self._fim_movimento = time.time()
        self.gravador.ignorar_movimento(self.cfg["segundos_imagem"] + 2)

    def _comparavel(self, referencia, atual, linhas, parecido):
        """Dá para confiar na comparação das alturas? (as duas imagens mostram a mesma coisa)"""
        antes = diferenca(referencia, atual)
        if antes < LIMIAR_MESMO_LUGAR:
            return True
        return parecido >= 0.8 and self.diferenca_deslocada(referencia, atual, 0, linhas) <= 0.6 * antes

    def _alinhar_inclinacao(self, referencia):
        """Acerta a inclinação comparando com a imagem de antes. Se as duas não têm nada em comum
        (a câmera voltou olhando bem mais para cima ou para baixo), desce até o fim e sobe aos poucos
        até achar a imagem de antes."""
        situacao, texto = self._ajustar_inclinacao(referencia)
        if situacao != "sem_comparacao":
            return texto
        self.log("[ronda] a imagem não se parece com a de antes: procurando a altura "
                 "(inclina até o fim e volta aos poucos)")
        self._inclinar(-1, 40)          # vai até um dos limites (o que sobrar, a câmera ignora)
        anterior, parados = self.quadro_parado(), 0
        for _ in range(20):
            self._inclinar(+1, 3)
            atual = self.quadro_parado()
            linhas, parecido = self.deslocamento_vertical(referencia, atual)
            if self._comparavel(referencia, atual, linhas, parecido):
                situacao, texto = self._ajustar_inclinacao(referencia)
                if situacao != "sem_comparacao":
                    return texto
                break
            if diferenca(anterior, atual) < LIMIAR_PARADO:
                parados += 1
                if parados >= 2:        # a imagem parou de mudar: chegou no outro limite
                    break
            else:
                parados = 0
            anterior = atual
        texto = "não achei a inclinação de antes pela imagem (acerte com as setas ▲▼)"
        self.log(f"[ronda] {texto}")
        return texto

    def _ajustar_inclinacao(self, referencia, tentativas=8, max_passos=40):
        """Inclina até a altura da imagem bater com a de antes. Aprende pelo caminho quantos pontos
        da imagem cada passo anda e se 'para cima' é mesmo para cima. Para se não der para comparar
        com segurança (luz muito diferente, alguém na frente...).
        Devolve (situação, texto): situação = "ok", "quase" ou "sem_comparacao"."""
        sentido, px_por_passo, andou, sem_efeito = 1, 7.0, 0, 0
        atual = self.quadro_parado()
        linhas, parecido = self.deslocamento_vertical(referencia, atual)
        for _ in range(tentativas):
            antes = diferenca(referencia, atual)
            if abs(linhas) <= 2 or antes < LIMIAR_MESMO_LUGAR:
                texto = "inclinação certa" if not andou else f"inclinação acertada ({andou} passos)"
                self.log(f"[ronda] {texto} (diferença para a imagem de antes: {antes * 100:.0f}%)")
                return "ok", texto
            if not self._comparavel(referencia, atual, linhas, parecido):
                texto = "não deu para conferir a inclinação pela imagem (confira com as setas)"
                self.log(f"[ronda] {texto}: semelhança {parecido:.2f}, diferença {antes * 100:.0f}%")
                return ("sem_comparacao" if not andou else "quase"), texto
            if andou >= max_passos:
                break
            passos = max(1, min(6, round(abs(linhas) / px_por_passo), max_passos - andou))
            dy = (1 if linhas > 0 else -1) * sentido   # a imagem subiu = a câmera olha mais baixo: sobe
            self._inclinar(dy, passos)
            andou += passos
            atual = self.quadro_parado()
            novo, parecido = self.deslocamento_vertical(referencia, atual)
            self.log(f"[ronda] inclinação: {passos} passo(s) {'para cima' if dy > 0 else 'para baixo'}; "
                     f"faltavam {linhas} linhas, agora {novo}")
            if abs(novo) < abs(linhas) - 1:
                px_por_passo = min(20.0, max(2.0, (abs(linhas) - abs(novo)) / passos))
                sem_efeito = 0
            elif abs(novo) > abs(linhas) + 1:
                sentido = -sentido  # foi para o lado errado: na próxima vai para o outro
                sem_efeito = 0
            else:
                sem_efeito += 1     # não mudou: chegou no limite da inclinação?
                if sem_efeito >= 2:
                    linhas = novo
                    break
            linhas = novo
        texto = f"inclinação quase certa (faltam {linhas} linhas da imagem)"
        self.log(f"[ronda] {texto}")
        return "quase", texto

    def _olhar(self, numero, melhor):
        """Espera a imagem da parada e pergunta à IA. Devolve a melhor visão até agora."""
        c = self.cfg
        inicio_parada = time.time()
        _, rgb = self._quadro_depois(self._fim_movimento + c["segundos_imagem"])
        if rgb is not None and self.gravador.ia:
            cachorros, _ = separar(self.gravador.analisar_agora(rgb))  # a foto da ronda é das cachorrinhas
            if cachorros and (melhor is None or cachorros[0][1] > melhor[0]):
                melhor = (cachorros[0][1], rgb, numero)
        time.sleep(max(0, c["segundos_por_parada"] - (time.time() - inicio_parada)))
        return melhor

    def _ronda(self):
        c = self.cfg
        padrao = c["ponto_padrao"]
        inicio, fim = self.trecho()
        self._desfazer_inclinacao()  # a ronda olha na altura do ponto padrão
        if c["encostar_na_ponta"]:
            self._encostar_na_ponta()
        total_paradas = 1 + -(-(fim - inicio) // max(1, c["passos_por_parada"]))
        self.mensagem = "indo para o início do trecho"
        self._ir_para(inicio)
        melhor, paradas = None, 1  # melhor = (confiança, imagem, parada) da melhor visão de cachorro
        self.mensagem = f"ronda: parada {paradas} de {total_paradas} (passo {self.posicao})"
        melhor = self._olhar(paradas, melhor)
        while self.posicao < fim:
            self._ir_para(min(fim, self.posicao + c["passos_por_parada"]))
            paradas += 1
            self.mensagem = f"ronda: parada {paradas} de {total_paradas} (passo {self.posicao})"
            melhor = self._olhar(paradas, melhor)
        self.mensagem = "voltando ao ponto padrão"
        self._ir_para(padrao)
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
        for chave in GUARDAR:
            self.config_usuario[chave] = self.cfg[chave]
        self.salvar(dict(self.config_usuario))
