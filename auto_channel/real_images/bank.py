"""Política e chave do banco de imagens REAIS, montadas sobre o asset_bank.

DUAS DIFERENÇAS DELIBERADAS em relação ao banco de imagens geradas:

1. A CHAVE NÃO TEM CANAL. Para material gerado, dois canais nunca devem colidir.
   Para foto real é o contrário do desejado: o Getúlio Vargas que um canal baixou
   tem que servir o outro. bank_key(channel=None) já produz isso.

2. OS NÚMEROS DA POLÍTICA SÃO OUTROS. Prompt é infinito; foto histórica não —
   existem cinco fotos conhecidas do Getúlio Vargas, e "peça material fresco" não
   produz uma sexta. max_uses sobe de 4 para 10 e max_fraction de 0.4 para 0.7.
   never_same_video FICA: imagem repetida dentro do mesmo vídeo é punição do
   YouTube, e essa regra é firme.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..asset_bank import AssetBank, BankPolicy, bank_key

CANAL_COMUM = "_comum"


def chave_real(query: str, kind: str) -> str:
    """Chave GLOBAL (sem canal) da consulta. `kind` entra em `aspect` porque é o
    campo livre que sobrou na assinatura — 'Berlim' como lugar e como evento são
    buscas diferentes e não devem colidir."""
    return bank_key(channel=None, kind="real", prompt=query, aspect=kind)


def abrir_banco_real(db_path, storage_dir, *, enabled: bool = True,
                     max_uses: int = 10, max_fraction: float = 0.7) -> AssetBank:
    return AssetBank(
        db_path, storage_dir, enabled=enabled,
        policy=BankPolicy(never_same_video=True, max_uses=max_uses,
                          max_fraction=max_fraction),
    )


# ─── procedência (achado da revisão final) ──────────────────────────────────
# AssetBank.register() (asset_bank.py, COMPARTILHADO com o fluxo de material
# GERADO -- por isso não mexemos nele) só guarda key/channel/kind/path/prompt/
# model/aspect. Sem mais nada, um acerto do banco (real_fonte="banco") nunca
# teria como recuperar de onde a foto veio: url_origem e licenca existiriam
# só no spec.json de OUTRO canal, dentro de um diretório de run que ninguém
# vai achar. Com a política permitindo 10 reusos e até 70% de um vídeo, a
# MAIORIA das fotos reais publicadas depois que o cache esquenta ficaria sem
# fonte rastreável -- exatamente o cenário de reclamação de direitos autorais
# que os campos real_url_origem/real_licenca do Beat existem para cobrir.
#
# Fix contido: sidecar JSON ao lado do arquivo armazenado (mesmo caminho +
# ".json"), escrito aqui, lido aqui. Sidecar ausente ou ilegível degrada para
# campos vazios -- nunca levanta, mesma regra do módulo real_images inteiro.
def _sidecar(caminho) -> Path:
    return Path(str(caminho) + ".json")


def registrar_real(banco: AssetBank, *, key: str, src_path, prompt: str = "",
                   url_origem: str = "", licenca: str = "") -> str:
    """Registra no AssetBank compartilhado E grava o sidecar de procedência.
    Retorna o caminho ARMAZENADO (dentro do banco), igual AssetBank.register."""
    caminho = banco.register(key=key, channel=CANAL_COMUM, kind="real",
                             src_path=src_path, prompt=prompt)
    if not caminho:
        # AssetBank.register() SEMPRE devolve uma string de caminho
        # (asset_bank.py:88-109) -- mas um `banco` que não segue esse
        # contrato (dublê mal escrito, versão futura com bug) devolvendo
        # `None`/`""` não pode fazer isto gravar sidecar nenhum. Sem caminho
        # utilizável não há ONDE gravar a procedência, e `Path(str(None) +
        # ".json") == Path("None.json")` resolve contra o cwd do PROCESSO —
        # fora de qualquer pasta do banco, sujando a árvore de trabalho a
        # cada execução (achado da revisão final, item 3 entrando por outra
        # porta). Gravar ali é pior que não gravar.
        return caminho
    try:
        _sidecar(caminho).write_text(
            json.dumps({"url_origem": url_origem, "licenca": licenca}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass  # sem sidecar, o proximo hit degrada pra campos vazios -- nao aborta
    return caminho


def procedencia(caminho: str) -> tuple[str, str]:
    """(url_origem, licenca) gravadas por registrar_real para este arquivo do
    banco. Sidecar ausente/corrompido -> ("", "") -- é o comportamento de hoje,
    nunca uma exceção."""
    try:
        dados = json.loads(_sidecar(caminho).read_text(encoding="utf-8"))
        return str(dados.get("url_origem") or ""), str(dados.get("licenca") or "")
    except Exception:
        return "", ""
