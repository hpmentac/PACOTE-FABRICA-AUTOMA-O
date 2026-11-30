"""
gerar_storage.py - importa cookies exportados do navegador (extensao
Cookie-Editor / EditThisCookie) e gera o storage.json no formato que o
Playwright entende (storage_state).

------------------------------------------------------------------------
PASSO A PASSO
------------------------------------------------------------------------
1. No Chrome, instale a extensao "Cookie-Editor" (Chrome Web Store).
2. Abra  https://labs.google/fx/pt-br/tools/flow  JA LOGADO na sua conta.
3. Clique no icone da Cookie-Editor -> botao "Export" (canto inferior) ->
   "Export as JSON".  Isso COPIA todos os cookies do site pro clipboard.
4. Gere o storage de um destes 2 jeitos:

   a) Direto do clipboard (mais facil):
        python gerar_storage.py --clipboard

   b) Colando num arquivo: cole o conteudo num arquivo "cookies.json"
      nesta pasta e rode:
        python gerar_storage.py

5. Para salvar em outro "slot" (uso multi-conta):
        python gerar_storage.py --clipboard --saida storage2.json

O script faz backup automatico do arquivo de saida anterior (.bak) e
valida que o cookie de sessao (__Secure-next-auth.session-token) veio.
Depois confirme tudo com:  python verificar_setup.py
------------------------------------------------------------------------
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = Path(__file__).parent

# Cookie-Editor usa nomes do Chrome ("lax", "no_restriction"...).
# Playwright quer "Lax" / "Strict" / "None".
SAMESITE_MAP = {
    "no_restriction": "None",
    "unspecified": "Lax",
    "lax": "Lax",
    "strict": "Strict",
    "none": "None",
    "": "Lax",
}

# So nos interessam os cookies do Flow/Google.
DOMINIOS_OK = ("labs.google", "google.com")

SESSION_COOKIE = "__Secure-next-auth.session-token"


def _samesite(v) -> str:
    return SAMESITE_MAP.get(str(v or "lax").lower(), "Lax")


def converter_cookie(c: dict) -> dict | None:
    """Converte 1 cookie do formato extensao -> formato Playwright.
    Retorna None se faltar campo essencial."""
    name = c.get("name")
    value = c.get("value")
    domain = c.get("domain")
    if not name or value is None or not domain:
        return None
    item = {
        "name": name,
        "value": value,
        "domain": domain,
        "path": c.get("path", "/"),
        "httpOnly": bool(c.get("httpOnly", False)),
        "secure": bool(c.get("secure", False)),
        "sameSite": _samesite(c.get("sameSite")),
    }
    # Expiracao: extensao usa "expirationDate" (float, epoch). Cookie de
    # sessao (session=True ou sem data) vira expires=-1.
    if c.get("session") or ("expirationDate" not in c and "expires" not in c):
        item["expires"] = -1
    else:
        raw = c.get("expirationDate", c.get("expires", -1))
        try:
            item["expires"] = float(raw)
        except (TypeError, ValueError):
            item["expires"] = -1
    return item


def extrair_lista(data) -> list[dict]:
    """Aceita varios formatos de export e devolve a lista crua de cookies:
      - lista direta (Cookie-Editor / EditThisCookie)
      - {"cookies": [...]} (ja storage_state, ou export aninhado)
    """
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if isinstance(data.get("cookies"), list):
            return data["cookies"]
    raise ValueError(
        "Formato de cookies nao reconhecido. Esperado uma LISTA de cookies "
        "(export da Cookie-Editor) ou um objeto com a chave 'cookies'."
    )


def ler_clipboard() -> str:
    import tkinter as tk
    r = tk.Tk()
    r.withdraw()
    try:
        txt = r.clipboard_get()
    finally:
        r.destroy()
    return txt


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Importa cookies exportados -> storage.json (Playwright)"
    )
    ap.add_argument("--entrada", type=Path, default=BASE / "cookies.json",
                    help="Arquivo com os cookies exportados (default: cookies.json)")
    ap.add_argument("--clipboard", action="store_true",
                    help="Le os cookies direto do clipboard (cole o export antes)")
    ap.add_argument("--saida", type=Path, default=BASE / "storage.json",
                    help="Arquivo de saida (default: storage.json)")
    args = ap.parse_args()

    # 1) Carrega o texto bruto (clipboard ou arquivo)
    if args.clipboard:
        try:
            raw_text = ler_clipboard()
        except Exception as e:
            sys.exit(f"ERRO ao ler clipboard: {e}")
        if not raw_text or not raw_text.strip():
            sys.exit("ERRO: clipboard vazio. Copie o export da Cookie-Editor antes.")
        origem = "clipboard"
    else:
        if not args.entrada.exists():
            sys.exit(
                f"ERRO: '{args.entrada.name}' nao encontrado.\n"
                f"Cole o export da Cookie-Editor nesse arquivo, ou use --clipboard.\n"
                f"(veja as instrucoes no topo de gerar_storage.py)"
            )
        raw_text = args.entrada.read_text(encoding="utf-8")
        origem = str(args.entrada)

    # 2) Parseia o JSON
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as e:
        sys.exit(f"ERRO: conteudo nao e JSON valido ({origem}): {e}")

    # 3) Converte
    try:
        crus = extrair_lista(data)
    except ValueError as e:
        sys.exit(f"ERRO: {e}")

    cookies: list[dict] = []
    ignorados = 0
    for c in crus:
        if not isinstance(c, dict):
            ignorados += 1
            continue
        conv = converter_cookie(c)
        if conv is None:
            ignorados += 1
            continue
        cookies.append(conv)

    if not cookies:
        sys.exit("ERRO: nenhum cookie valido encontrado no export.")

    # 4) Valida o cookie de sessao (sem ele, nao loga)
    nomes = {c["name"] for c in cookies}
    tem_sessao = any("session-token" in n for n in nomes)
    if not tem_sessao:
        print("AVISO: o cookie de sessao", SESSION_COOKIE)
        print("       NAO foi encontrado no export. Sem ele a automacao NAO loga.")
        print("       Confirme que voce exportou estando LOGADO em labs.google.")
        print(f"       Cookies encontrados: {sorted(nomes)}")
        resp = input("Continuar mesmo assim? (s/N) ").strip().lower()
        if resp != "s":
            sys.exit("Abortado.")

    # 5) Backup do arquivo anterior
    if args.saida.exists():
        bak = args.saida.with_suffix(args.saida.suffix + ".bak")
        try:
            bak.write_text(args.saida.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"Backup do anterior -> {bak.name}")
        except Exception as e:
            print(f"AVISO: nao consegui fazer backup: {e}")

    # 6) Grava no formato storage_state
    storage = {"cookies": cookies, "origins": []}
    args.saida.write_text(json.dumps(storage, indent=2), encoding="utf-8")

    print(f"\nOK -> {args.saida.name}  ({len(cookies)} cookies, {ignorados} ignorados)")

    # 7) Mostra validade do cookie de sessao
    now = time.time()
    for c in cookies:
        if "session-token" in c["name"]:
            exp = c.get("expires", -1)
            if exp and exp > 0:
                dias = (exp - now) / 86400
                quando = time.strftime("%Y-%m-%d", time.gmtime(exp))
                print(f"Cookie de sessao valido por ~{dias:.0f} dias (ate {quando})")
            else:
                print("Cookie de sessao presente (tipo sessao, sem data fixa)")
            break

    print("\nAgora confirme tudo com:  python verificar_setup.py")


if __name__ == "__main__":
    main()
