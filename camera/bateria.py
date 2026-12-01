"""
Bateria do S20 FE (usada pela central.py).

Lê a bateria pelo Termux:API (app "Termux:API" da F-Droid + `pkg install termux-api`)
a cada 2 minutos: porcentagem, se está carregando e a temperatura. O painel mostra, e os
avisos (se ligados) avisam quando o celular para de carregar, fica com pouca bateria ou
esquenta demais, antes de ele desligar.
"""

import json
import shutil
import subprocess
import threading
import time

INTERVALO = 120
LIMITE_BAIXA = 25           # %: bateria baixa e sem carregar
LIMITE_SEM_CARREGAR = 90    # %: abaixo disso e sem carregar = carregador parado
LIMITE_QUENTE = 45.0        # °C


class Bateria:
    def __init__(self, log=print):
        self.log = log
        self.programa = shutil.which("termux-battery-status")
        self.dados = None
        self.motivo = None if self.programa else "instale o app Termux:API e rode: pkg install termux-api"

    def iniciar(self):
        if self.programa:
            threading.Thread(target=self._laco, daemon=True).start()

    def _laco(self):
        while True:
            self.ler()
            time.sleep(INTERVALO)

    def ler(self):
        try:
            r = subprocess.run([self.programa], capture_output=True, text=True, timeout=20)
            d = json.loads(r.stdout or "{}")
            fonte = d.get("plugged", "UNPLUGGED")
            self.dados = {
                "percentual": d.get("percentage"),
                "carregando": d.get("status") in ("CHARGING", "FULL") and fonte != "UNPLUGGED",
                "fonte": {"PLUGGED_WIRELESS": "indução", "PLUGGED_AC": "tomada", "PLUGGED_USB": "USB"}.get(fonte, "nenhuma"),
                "temperatura": d.get("temperature"),
                "hora": time.time(),
            }
            self.motivo = None
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            # Sem o app Termux:API o comando fica esperando até o tempo acabar.
            self.motivo = f"não consegui ler a bateria ({type(e).__name__}); o app Termux:API está instalado?"
        return self.dados

    def estado(self):
        if not self.dados:
            return {"disponivel": False, "motivo": self.motivo}
        return dict(self.dados, disponivel=True, motivo=self.motivo)

    def problemas(self):
        """Problemas atuais para os avisos: {chave: texto}."""
        d = self.dados
        if not d or d["percentual"] is None or time.time() - d["hora"] > 3 * INTERVALO:
            return {}
        atuais = {}
        if not d["carregando"] and d["percentual"] < LIMITE_SEM_CARREGAR:
            atuais["sem_carregar"] = (f"O S20 FE não está carregando (bateria em {d['percentual']}%). "
                                      "Confira se ele está em cima da base de indução.")
        if not d["carregando"] and d["percentual"] <= LIMITE_BAIXA:  # soma-se ao "sem carregar"
            atuais["bateria_baixa"] = (f"A bateria do S20 FE está em {d['percentual']}% e ele não está carregando. "
                                       "Se acabar, a central para.")
        if d["temperatura"] is not None and d["temperatura"] >= LIMITE_QUENTE:
            atuais["bateria_quente"] = (f"A bateria do S20 FE está a {d['temperatura']:.0f} °C. "
                                        "Com calor, a Samsung pausa a carga sem fio.")
        return atuais
