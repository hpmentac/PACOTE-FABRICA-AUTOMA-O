"""Deixa a foto pronta para a timeline: amplia se precisar, enquadra sempre.

TRES DECISOES QUE VEM DA MEDICAO:

1. ENTREGA ACIMA DA RESOLUCAO DA TIMELINE (lado maior ~2560). O editor aplica Ken
   Burns; imagem do tamanho exato do quadro nao tem para onde ampliar sem cortar.

2. NUNCA RECORTA (2026-08-13, decisao do dono do produto apos ver o resultado
   real). Enquadra por CABER (fit, min()) -- a foto inteira fica visivel,
   centralizada, com barra PRETA SOLIDA (nao blur, estilo cinema) preenchendo o
   que sobra. Um retrato real 402x612 escalado por PREENCHER (cover, max(), o
   modo antigo) jogava fora 63% da altura -- em foto de arquivo de PESSOA (quase
   sempre retrato) isso corta a cabeca fora.

3. SO AMPLIA O QUE A ESCALA DO CABER DE FATO EXIGE. Sem recorte, a escala caiu
   muito: o mesmo retrato que precisava de 6.37x pra cobrir precisa de so' 2.35x
   pra caber. Abaixo de ~2x o LANCZOS sozinho e indistinguivel do Real-ESRGAN
   (medido) e instantaneo; o Real-ESRGAN so ganha o proprio custo (~4s,
   disputando GPU com o render) acima disso.

Pillow e OPCIONAL: sem ele, devolve o caminho original intocado. Nunca levanta —
foto sem enquadrar e pior que enquadrada, mas melhor que perder a foto.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

ASPECTOS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1)}

# NAO e' o default do binario -- a propria ajuda do realesrgan-ncnn-vulkan diz
# "-n model-name (default=realesr-animevideov3, ...)", o modelo de ANIME.
# Achado em 2026-08-13 (regressao muda): sem -n, TODA foto real publicada por
# este passo saia com sobrancelha em traco solido desenhado, cabelo achatado
# em blob "cel-shaded" com speckle, pele com aspecto de plastico ceroso --
# comparado lado a lado na MESMA foto (recorte de rosto 1:1) contra
# realesrgan-x4plus, que resolve fio de cabelo e sobrancelha individual e
# preserva o gradiente fotografico de pele. O scraper original ja escolhia
# isto de proposito (IA_MODELO = "realesrgan-x4plus"  # modelo geral para
# fotos) -- a escolha se perdeu na portagem. NUNCA remover o -n: sem ele o
# binario volta pro anime sozinho, em silencio, com o arquivo existindo e o
# tamanho certo -- os testes passam, a foto vira ilustracao.
#
# CONFIGURAVEL (2026-08-13): o nome do modelo agora vem de
# `real_images.upscale_modelo` (default = este mesmo IA_MODELO). Dois modelos
# extras de foto foram baixados pra pasta de modelos (4xNomos8kSC,
# 4x_NMKD-Siax_200k) pro dono comparar por olho -- medido num Getty real
# (nitidez = variancia do Laplaciano): 4x_NMKD-Siax_200k 903.6,
# realesrgan-x4plus 130.5, 4xNomos8kSC 77.1, o default de ANIME do binario
# (realesr-animevideov3) 22.6 -- estatisticamente igual ao LANCZOS puro (18.6).
IA_MODELO = "realesrgan-x4plus"


def _realesrgan_exe(realesrgan_dir: str | None) -> Path | None:
    if not realesrgan_dir:
        return None
    exe = Path(realesrgan_dir) / "realesrgan-ncnn-vulkan.exe"
    return exe if exe.exists() else None


def _modelo_disponivel(modelos_dir: Path, modelo: str) -> bool:
    """.bin + .param dos DOIS -- o ncnn-vulkan precisa dos dois arquivos do
    modelo nomeado. Um so' presente e' modelo incompleto, trata como ausente."""
    return (modelos_dir / f"{modelo}.bin").exists() and \
        (modelos_dir / f"{modelo}.param").exists()


def _upscale_realesrgan(caminho: str, realesrgan_dir: str | None,
                        modelo: str = IA_MODELO) -> str:
    """Amplia 4x com o executavel portatil, com o modelo de FOTOS nomeado
    explicitamente (nunca o de anime, que e' o default do binario). Sem o
    .exe OU sem o modelo nomeado na pasta de modelos, devolve a origem --
    nunca cai no anime em silencio."""
    exe = _realesrgan_exe(realesrgan_dir)
    if exe is None:
        return caminho
    modelos_dir = Path(realesrgan_dir) / "models"
    if not _modelo_disponivel(modelos_dir, modelo):
        return caminho
    tmp = tempfile.mkdtemp(prefix="rimg_")
    saida = str(Path(tmp) / "up.png")
    try:
        subprocess.run([str(exe), "-i", caminho, "-o", saida, "-s", "4",
                         "-n", modelo, "-m", str(modelos_dir), "-f", "png"],
                       check=True, capture_output=True, timeout=180)
    except Exception:
        # A pasta ja foi criada: sair sem apagar deixa lixo permanente no %TEMP%.
        # E o caminho MAIS provavel de falhar, porque o Real-ESRGAN disputa a GPU
        # com o render e pode estourar o timeout.
        shutil.rmtree(tmp, ignore_errors=True)
        return caminho
    if not Path(saida).exists():
        shutil.rmtree(tmp, ignore_errors=True)
        return caminho
    return saida


def preparar(caminho: str, *, aspecto: str = "16:9", lado_maior_alvo: int = 2560,
             upscale_acima_de: float = 2.0, upscale_modelo: str = IA_MODELO,
             realesrgan_dir: str | None = None, _upscale=None) -> str:
    """Devolve o caminho da imagem pronta (pode ser o mesmo, se nada foi feito).

    NUNCA corta a foto: enquadra por CABER (fit, min()) -- a imagem inteira
    fica visivel, centralizada, com barra preta solida no que sobra.
    """
    try:
        from PIL import Image
    except ImportError:
        return caminho
    try:
        with Image.open(caminho) as im:
            im.load()
            largura, altura = im.size
    except Exception:
        return caminho  # arquivo quebrado: quem chamou decide o que fazer

    aw, ah = ASPECTOS.get(aspecto, ASPECTOS["16:9"])
    alvo_w = lado_maior_alvo if aw >= ah else round(lado_maior_alvo * aw / ah)
    alvo_h = lado_maior_alvo if ah > aw else round(lado_maior_alvo * ah / aw)

    # Escala que o CABER de fato exige. Sem recorte, e' ela (nao o tamanho
    # bruto da fonte) que decide se vale a pena chamar o Real-ESRGAN: o mesmo
    # arquivo de 1024px pode precisar de 1.4x pra caber num quadro e nao
    # precisar de nada pra caber noutro. Abaixo de ~2x o LANCZOS sozinho fica
    # indistinguivel do Real-ESRGAN (medido) e e instantaneo; o Real-ESRGAN so
    # ganha o proprio custo (~4s, disputando GPU com o render) acima disso.
    escala_necessaria = min(alvo_w / largura, alvo_h / altura)

    fonte = caminho
    if escala_necessaria > upscale_acima_de:
        modelo = upscale_modelo or IA_MODELO
        ampliar = _upscale or (lambda p, d: _upscale_realesrgan(p, d, modelo))
        try:
            fonte = ampliar(caminho, realesrgan_dir) or caminho
        except Exception:
            # O try/except de _upscale_realesrgan cobre o subprocess, mas o
            # mkdtemp acontece ANTES dele: disco cheio ou permissao negada
            # escapariam daqui e quebrariam o "nunca levanta". Imagem sem
            # ampliar e pior que ampliada; perder a foto e pior que as duas.
            fonte = caminho

    try:
        with Image.open(fonte) as im:
            im = im.convert("RGB")
            escala = min(alvo_w / im.width, alvo_h / im.height)  # CABER: nunca corta
            # min() com o alvo defende de rounding empurrar 1px pra fora do
            # quadro nos dois lados (ex: escala calculada sobre a fonte
            # original, mas aplicada apos o upscale arredondar diferente) --
            # paste() truncaria em vez de levantar, o que seria um recorte
            # silencioso de 1px, exatamente o que esta mudanca elimina.
            novo_w = min(alvo_w, max(1, round(im.width * escala)))
            novo_h = min(alvo_h, max(1, round(im.height * escala)))
            novo = im.resize((novo_w, novo_h), Image.LANCZOS)
            quadro = Image.new("RGB", (alvo_w, alvo_h), (0, 0, 0))  # barra preta solida, sem blur
            esq = (alvo_w - novo_w) // 2
            topo = (alvo_h - novo_h) // 2
            quadro.paste(novo, (esq, topo))
            destino = str(Path(caminho).with_suffix(".pronta.jpg"))
            quadro.save(destino, "JPEG", quality=92)
    except Exception:
        return caminho
    finally:
        # finally e nao depois do try: se o enquadramento falhar DEPOIS do upscale,
        # o `return caminho` do except pularia a limpeza e deixaria a pasta temp
        # com o PNG ampliado (que e grande) orfa pra sempre.
        # str() defensivo: um _upscale que devolva Path em vez de str faria
        # .startswith levantar aqui — e este modulo nao pode levantar.
        if str(fonte) != caminho and str(fonte).startswith(tempfile.gettempdir()):
            shutil.rmtree(Path(fonte).parent, ignore_errors=True)
    return destino
