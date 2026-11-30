"""verificar_setup.py - checagem completa de prontidao da automacao Flow.

Roda uma bateria de verificacoes e diz se a automacao esta pronta pra uso:
  1. Dependencias Python (playwright, customtkinter, pillow)
  2. Navegador Chromium do Playwright
  3. ffmpeg / ffprobe (pos-processamento de video)
  4. Arquivos de config (storage.json, storage2.json, profiles.json)
  5. Validade temporal dos cookies de sessao
  6. SESSAO REAL: abre o Flow com cada profile e confirma que o login
     do Google ainda esta ativo (nao gera nada / nao gasta cota).

Uso:
    python verificar_setup.py            # checa tudo, incluindo sessao real
    python verificar_setup.py --rapido   # pula o teste de sessao (so ambiente)
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = Path(__file__).parent

OK = "[ OK ]"
WARN = "[AVISO]"
ERR = "[FALHA]"

_problemas: list[str] = []
_avisos: list[str] = []


def diz(tag: str, msg: str) -> None:
    print(f"{tag} {msg}", flush=True)
    if tag == ERR:
        _problemas.append(msg)
    elif tag == WARN:
        _avisos.append(msg)


def secao(titulo: str) -> None:
    print("\n" + "=" * 64)
    print(titulo)
    print("=" * 64)


# --------------------------------------------------------------------------- #
# 1) Dependencias Python
# --------------------------------------------------------------------------- #
def checar_dependencias() -> None:
    secao("1) Dependencias Python")
    print(f"Python {sys.version.split()[0]}  ({sys.executable})")
    # (modulo, nome_pip, obrigatorio?)
    pacotes = [
        ("playwright", "playwright", True),
        ("customtkinter", "customtkinter", True),
        ("PIL", "pillow", False),  # opcional - so se a GUI usar imagens
    ]
    for mod, pip_name, obrig in pacotes:
        try:
            m = __import__(mod)
            ver = getattr(m, "__version__", "?")
            diz(OK, f"{pip_name} importa (versao {ver})")
        except Exception as e:
            if obrig:
                diz(ERR, f"{pip_name} NAO importa: {e}  ->  pip install {pip_name}")
            else:
                diz(WARN, f"{pip_name} (opcional) ausente: {e}")


# --------------------------------------------------------------------------- #
# 2) Navegador Chromium do Playwright
# --------------------------------------------------------------------------- #
def checar_chromium() -> None:
    secao("2) Navegador Chromium do Playwright")
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        diz(ERR, f"playwright nao disponivel: {e}")
        return
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            diz(OK, f"Chromium lanca (versao {b.version})")
            b.close()
    except Exception as e:
        diz(ERR, f"Chromium NAO lanca: {e}  ->  python -m playwright install chromium")


# --------------------------------------------------------------------------- #
# 3) ffmpeg / ffprobe
# --------------------------------------------------------------------------- #
def checar_ffmpeg() -> None:
    secao("3) ffmpeg / ffprobe (pos-processamento de video)")
    ff = shutil.which("ffmpeg")
    fp = shutil.which("ffprobe")
    if ff:
        diz(OK, f"ffmpeg encontrado: {ff}")
    else:
        diz(WARN, "ffmpeg NAO encontrado - o zoom 110% (remove marca d'agua) sera pulado")
    if fp:
        diz(OK, f"ffprobe encontrado: {fp}")
    else:
        diz(WARN, "ffprobe NAO encontrado - o zoom 110% sera pulado")


# --------------------------------------------------------------------------- #
# 7) Hardening (perfil persistente + stealth) — Fase 6
# --------------------------------------------------------------------------- #
def checar_hardening() -> None:
    secao("7) Hardening (perfil persistente + stealth)")
    # Chrome real e' necessario para --persistent (channel="chrome")
    chrome_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        str(Path.home() / "AppData/Local/Google/Chrome/Application/chrome.exe"),
    ]
    chrome = next((p for p in chrome_paths if Path(p).exists()), None)
    if chrome:
        diz(OK, f"Chrome real encontrado (modo --persistent): {chrome}")
    else:
        diz(WARN, "Chrome real NAO encontrado - modo --persistent indisponivel; "
                  "use storage.json (sem --persistent)")
    # Perfis persistentes ja configurados em .auth/flow-profile-chrome-*
    auth = BASE / ".auth"
    perfis: list[tuple[str, bool]] = []
    if auth.exists():
        for d in sorted(auth.iterdir()):
            if d.is_dir() and d.name.startswith("flow-profile-chrome-"):
                nome = d.name[len("flow-profile-chrome-"):]
                cookies_ok = (d / "Default" / "Network" / "Cookies").exists()
                perfis.append((nome, cookies_ok))
    if perfis:
        for nome, cookies_ok in perfis:
            if cookies_ok:
                diz(OK, f"perfil persistente '{nome}' (com cookies)")
            else:
                diz(WARN, f"perfil persistente '{nome}' SEM cookies - rode "
                          f"bootstrap_flow_login.py --account {nome}")
    else:
        diz(WARN, "Nenhum perfil persistente em .auth/ - modo --persistent indisponivel "
                  "ate rodar bootstrap_flow_login.py. storage.json segue funcionando.")


# --------------------------------------------------------------------------- #
# 4) + 5) Arquivos de config + validade dos cookies
# --------------------------------------------------------------------------- #
def _check_storage_file(path: Path) -> bool:
    """Valida 1 storage.json: existe, parseia e tem session-token nao expirado."""
    if not path.exists():
        diz(ERR, f"{path.name} NAO existe")
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        diz(ERR, f"{path.name} invalido (JSON): {e}")
        return False
    cookies = data.get("cookies", [])
    sess = [c for c in cookies if "session-token" in c.get("name", "")]
    if not sess:
        diz(ERR, f"{path.name} sem cookie de sessao (__Secure-next-auth.session-token)")
        return False
    now = time.time()
    c = sess[0]
    exp = c.get("expires", -1)
    if exp and exp > 0:
        dias = (exp - now) / 86400
        quando = time.strftime("%Y-%m-%d", time.gmtime(exp))
        if exp <= now:
            diz(ERR, f"{path.name}: cookie de sessao EXPIROU em {quando} ({dias:.0f} dias)")
            return False
        if dias < 2:
            diz(WARN, f"{path.name}: cookie de sessao expira em {dias:.1f} dias ({quando}) - renove logo")
        else:
            diz(OK, f"{path.name}: cookie de sessao valido por +{dias:.0f} dias (ate {quando})")
    else:
        diz(OK, f"{path.name}: cookie de sessao presente (sessao, sem data fixa)")
    return True


def checar_configs() -> list[dict]:
    """Valida profiles.json + storages. Retorna lista de profiles validos."""
    secao("4) Arquivos de configuracao + validade dos cookies")
    pf = BASE / "profiles.json"
    profiles_validos: list[dict] = []
    if not pf.exists():
        diz(WARN, "profiles.json NAO existe - modo paralelo multi-perfil indisponivel")
        # ainda checa storage.json solto (usado pelo modo sequencial)
        if _check_storage_file(BASE / "storage.json"):
            profiles_validos.append(
                {"name": "(storage.json solto)", "storage": BASE / "storage.json"}
            )
        return profiles_validos
    try:
        data = json.loads(pf.read_text(encoding="utf-8"))
    except Exception as e:
        diz(ERR, f"profiles.json invalido: {e}")
        return profiles_validos
    profs = data.get("profiles", [])
    diz(OK, f"profiles.json: {len(profs)} profile(s) definido(s)")
    for prof in profs:
        nome = prof.get("name", "?")
        storage_rel = prof.get("storage", "")
        n_proj = len(prof.get("projects", []))
        storage_path = (BASE / storage_rel).resolve()
        print(f"\n  Profile '{nome}'  ->  storage={storage_rel}  ({n_proj} projetos)")
        if n_proj == 0:
            diz(WARN, f"  profile '{nome}' sem projetos")
        if _check_storage_file(storage_path):
            profiles_validos.append({
                "name": nome,
                "storage": storage_path,
                "projects": prof.get("projects", []),
            })
    return profiles_validos


# --------------------------------------------------------------------------- #
# 6) Teste de sessao real
# --------------------------------------------------------------------------- #
def testar_sessao(profiles: list[dict], headless: bool = True) -> None:
    secao("6) Teste de sessao REAL (login do Google ainda ativo?)")
    if not profiles:
        diz(WARN, "Nenhum profile valido para testar")
        return
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        diz(ERR, f"playwright indisponivel: {e}")
        return

    FLOW_HOME = "https://labs.google/fx/pt-br/tools/flow"

    with sync_playwright() as p:
        for prof in profiles:
            nome = prof["name"]
            storage = prof["storage"]
            projects = prof.get("projects", [])
            url = projects[0] if projects else FLOW_HOME
            print(f"\n  -> Profile '{nome}': abrindo Flow...")
            browser = None
            try:
                browser = p.chromium.launch(
                    headless=headless,
                    args=["--window-position=-3000,-3000", "--window-size=1280,800"],
                )
                ctx = browser.new_context(
                    storage_state=str(storage),
                    viewport={"width": 1280, "height": 800},
                    locale="pt-BR",
                )
                page = ctx.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                # da tempo de hidratar e de eventual redirect de auth acontecer
                page.wait_for_timeout(6000)
                final_url = page.url

                deslogado = (
                    "accounts.google.com" in final_url
                    or "/auth/" in final_url
                    or "ServiceLogin" in final_url
                )
                # Sinais de UI autenticada do Flow
                logado = False
                try:
                    tb = page.get_by_role("textbox").filter(
                        has_text="O que você quer criar?"
                    )
                    placeholder = page.get_by_role("paragraph").filter(
                        has_text="O que você quer criar?"
                    )
                    import re as _re
                    resumo = page.get_by_role(
                        "button", name=_re.compile(r"crop_\w+\s*x?\d", _re.I)
                    )
                    if (tb.count() > 0 or placeholder.count() > 0
                            or resumo.count() > 0):
                        logado = True
                except Exception:
                    pass

                if deslogado and not logado:
                    diz(ERR, f"  '{nome}': SESSAO EXPIRADA - redirecionou p/ login "
                             f"({final_url[:60]}...). Refaca o storage.")
                elif logado:
                    diz(OK, f"  '{nome}': sessao ATIVA - UI do Flow carregou logada")
                else:
                    # inconclusivo: nem login claro, nem UI clara
                    titulo = ""
                    try:
                        titulo = page.title()
                    except Exception:
                        pass
                    diz(WARN, f"  '{nome}': inconclusivo (titulo={titulo!r}, "
                              f"url={final_url[:60]}...). Verifique manualmente.")
                ctx.close()
            except Exception as e:
                diz(ERR, f"  '{nome}': erro ao testar sessao: {type(e).__name__}: {e}")
            finally:
                if browser:
                    try:
                        browser.close()
                    except Exception:
                        pass


# --------------------------------------------------------------------------- #
def main() -> None:
    ap = argparse.ArgumentParser(description="Verificador de prontidao da automacao Flow")
    ap.add_argument("--rapido", action="store_true",
                    help="Pula o teste de sessao real (so checa ambiente)")
    ap.add_argument("--ver-janela", action="store_true",
                    help="Mostra a janela do navegador no teste de sessao (debug)")
    args = ap.parse_args()

    print("VERIFICADOR DE PRONTIDAO - Automacao Google Flow")
    print(f"Pasta: {BASE}")

    checar_dependencias()
    checar_chromium()
    checar_ffmpeg()
    checar_hardening()
    profiles = checar_configs()
    if not args.rapido:
        testar_sessao(profiles, headless=not args.ver_janela)
    else:
        secao("6) Teste de sessao real")
        print("(pulado: --rapido)")

    # Resumo final
    secao("RESUMO")
    if _problemas:
        print(f"{ERR} {len(_problemas)} problema(s) que IMPEDEM o uso:")
        for p in _problemas:
            print(f"     - {p}")
    if _avisos:
        print(f"{WARN} {len(_avisos)} aviso(s) (nao impedem, mas atencao):")
        for a in _avisos:
            print(f"     - {a}")
    if not _problemas:
        print("\n>>> PRONTO PARA USO. Rode a interface com:  python gui.py")
        print(">>> (ou clique em flow.bat)")
        sys.exit(0)
    else:
        print("\n>>> AINDA NAO esta pronto - resolva os problemas acima.")
        sys.exit(1)


if __name__ == "__main__":
    main()
