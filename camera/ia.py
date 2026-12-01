"""
Reconhecimento de cachorros (e gatos) nas imagens da câmera.

Usa o YOLOX-Nano (licença Apache-2.0, https://github.com/Megvii-BaseDetection/YOLOX),
um detector pequeno (3,6 MB) treinado no conjunto COCO, rodando no ONNX Runtime.
No Termux: pkg install -y python-numpy python-onnxruntime
O modelo é baixado na primeira vez e conferido pelo SHA-256.
"""

import hashlib
import os
import urllib.request

MODELO_URL = "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_nano.onnx"
MODELO_SHA256 = "c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d"
MODELO_ARQUIVO = "yolox_nano.onnx"
TAMANHO = 416
CLASSES = {0: "pessoa", 15: "gato", 16: "cachorro"}  # índices do COCO
CACHORRO = {"cachorro", "gato"}  # gato entra porque cachorro pequeno às vezes vira "gato"
PESSOA = {"pessoa"}


def separar(achados):
    """Divide os achados em (cachorros, pessoas)."""
    return ([a for a in achados if a[0] in CACHORRO], [a for a in achados if a[0] in PESSOA])


def dependencias_ok():
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def _sha256(caminho):
    h = hashlib.sha256()
    with open(caminho, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def preparar_modelo(pasta, log=print):
    """Devolve o caminho do modelo, baixando e conferindo se for preciso (ou None se falhar)."""
    os.makedirs(pasta, exist_ok=True)
    caminho = os.path.join(pasta, MODELO_ARQUIVO)
    if os.path.exists(caminho) and _sha256(caminho) == MODELO_SHA256:
        return caminho
    log("Baixando o modelo de IA (3,6 MB, só na primeira vez)...")
    temporario = caminho + ".baixando"
    try:
        urllib.request.urlretrieve(MODELO_URL, temporario)
    except OSError as e:
        log(f"Não consegui baixar o modelo de IA: {e}")
        return None
    if _sha256(temporario) != MODELO_SHA256:
        os.remove(temporario)
        log("O modelo baixado não confere (SHA-256 diferente); IA desligada por segurança.")
        return None
    os.replace(temporario, caminho)
    return caminho


class DetectorIA:
    def __init__(self, caminho_modelo, limiar=0.35, threads=2, limiar_pessoa=0.45):
        import numpy as np
        import onnxruntime as ort

        self.np = np
        self.limiar = limiar
        self.limiar_pessoa = limiar_pessoa  # um pouco mais exigente: evita casaco no sofá virar pessoa
        opcoes = ort.SessionOptions()
        opcoes.intra_op_num_threads = threads
        opcoes.log_severity_level = 3
        self.sessao = ort.InferenceSession(caminho_modelo, opcoes, providers=["CPUExecutionProvider"])
        self.entrada = self.sessao.get_inputs()[0].name
        grades, passos = [], []
        for passo in (8, 16, 32):
            lado = TAMANHO // passo
            ys, xs = np.meshgrid(np.arange(lado), np.arange(lado), indexing="ij")
            grades.append(np.stack((xs, ys), axis=2).reshape(-1, 2))
            passos.append(np.full((lado * lado, 1), passo))
        self.grades = np.concatenate(grades).astype(np.float32)
        self.passos = np.concatenate(passos).astype(np.float32)

    def _preparar(self, rgb):
        np = self.np
        altura, largura = rgb.shape[:2]
        escala = min(TAMANHO / altura, TAMANHO / largura)
        nova_a, nova_l = int(altura * escala), int(largura * escala)
        linhas = (np.arange(nova_a) / escala).astype(np.int32).clip(0, altura - 1)
        colunas = (np.arange(nova_l) / escala).astype(np.int32).clip(0, largura - 1)
        reduzida = rgb[linhas][:, colunas]
        quadro = np.full((TAMANHO, TAMANHO, 3), 114, dtype=np.uint8)
        quadro[:nova_a, :nova_l] = reduzida[:, :, ::-1]  # o YOLOX foi treinado com BGR
        return quadro.transpose(2, 0, 1)[None].astype(np.float32), escala

    def detectar(self, rgb):
        """rgb: matriz numpy (altura, largura, 3) uint8. Devolve [(nome, confiança, (x1, y1, x2, y2))]."""
        np = self.np
        entrada, escala = self._preparar(rgb)
        saida = self.sessao.run(None, {self.entrada: entrada})[0][0]
        xy = (saida[:, :2] + self.grades) * self.passos
        wh = np.exp(saida[:, 2:4]) * self.passos
        caixas = np.concatenate((xy - wh / 2, xy + wh / 2), axis=1) / escala
        achados = []
        for indice, nome in CLASSES.items():
            notas = saida[:, 4] * saida[:, 5 + indice]
            manter = notas >= (self.limiar_pessoa if nome in PESSOA else self.limiar)
            for i in self._nms(caixas[manter], notas[manter]):
                caixa = caixas[manter][i]
                achados.append((nome, float(notas[manter][i]), tuple(int(v) for v in caixa)))
        return sorted(achados, key=lambda a: -a[1])

    def _nms(self, caixas, notas, limite=0.45):
        np = self.np
        ordem = notas.argsort()[::-1]
        manter = []
        while ordem.size:
            i = ordem[0]
            manter.append(i)
            x1 = np.maximum(caixas[i, 0], caixas[ordem[1:], 0])
            y1 = np.maximum(caixas[i, 1], caixas[ordem[1:], 1])
            x2 = np.minimum(caixas[i, 2], caixas[ordem[1:], 2])
            y2 = np.minimum(caixas[i, 3], caixas[ordem[1:], 3])
            inter = np.clip(x2 - x1, 0, None) * np.clip(y2 - y1, 0, None)
            area = lambda c: (c[..., 2] - c[..., 0]) * (c[..., 3] - c[..., 1])  # noqa: E731
            iou = inter / (area(caixas[i]) + area(caixas[ordem[1:]]) - inter + 1e-6)
            ordem = ordem[1:][iou < limite]
        return manter
