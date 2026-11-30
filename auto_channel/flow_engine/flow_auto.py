"""
Automacao Google Flow (labs.google) - imagem ou video, com retry em falhas
e download automatico ao terminar.

Uso:
    python flow_auto.py --prompt "anime girl dancing on stage" \
        --mode video --model "Veo 3.1 - Fast" --aspect 9:16 --quantity 1

    python flow_auto.py --prompt "fotografia hiperrealista de gato samurai" \
        --mode image --model "Nano Banana 2" --aspect 16:9 --quantity 2

    # i2v (anima uma imagem):
    python flow_auto.py --prompt "personagem gesticulando enquanto fala" \
        --mode video --model "Veo 3.1 - Fast" --aspect 9:16 \
        --image "C:/caminho/para/ref.jpg"

Requisitos:
    - storage.json no mesmo diretorio (gerar com gerar_storage.py)
    - playwright instalado (pip install playwright; playwright install chromium)
"""

from __future__ import annotations

import argparse
import random
import re
import sys
import time
from pathlib import Path
from playwright.sync_api import (
    sync_playwright,
    Page,
    TimeoutError as PWTimeout,
)

# Forca UTF-8 no stdout/stderr para nao quebrar com emojis (ex.: 🍌)
# em consoles Windows que usam cp1252 por padrao.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #
BASE = Path(__file__).parent
STORAGE = BASE / "storage.json"
AUTH_DIR = BASE / ".auth"


def _profile_dir_for(account: str) -> Path:
    """Diretorio do perfil Chrome persistente de uma conta (modo --persistent).
    Espelha a convencao da automacao de imagem: .auth/flow-profile-chrome-<nome>/"""
    return AUTH_DIR / f"flow-profile-chrome-{account}"


def list_available_accounts() -> list[str]:
    """Lista contas que ja tem perfil persistente em .auth/flow-profile-chrome-*/."""
    if not AUTH_DIR.exists():
        return []
    out: list[str] = []
    for d in AUTH_DIR.iterdir():
        if d.is_dir() and d.name.startswith("flow-profile-chrome-"):
            name = d.name[len("flow-profile-chrome-"):]
            if name:
                out.append(name)
    return sorted(out)


DEFAULT_PROJECT_URL = (
    "https://labs.google/fx/pt-br/tools/flow/project/"
    "87f7aab5-98a4-4c6d-9094-628b96c13f9a"
)

ASPECT_TAB = {
    "16:9": "crop_16_9 16:",
    "9:16": "crop_9_16 9:",
    "1:1":  "crop_square 1:",
    "4:3":  "crop_landscape 4:",
    "3:4":  "crop_portrait 3:",
}

QUANTITY_TAB = {1: "1x", 2: "x2", 4: "x4"}

IMAGE_MODELS = ["Nano Banana 2", "Nano Banana Pro"]
VIDEO_MODELS = [
    "Omni Flash",
    "Veo 3.1 - Lite",
    "Veo 3.1 - Lite [Lower Priority]",
    "Veo 3.1 - Fast",
    "Veo 3.1 - Quality",
]

# Tempo minimo (segundos) que cada modelo costuma demorar pra terminar
MIN_WAIT_BY_MODEL = {
    "Nano Banana 2":                    35,
    "Nano Banana Pro":                  60,
    "Omni Flash":                       70,
    "Veo 3.1 - Lite":                   100,
    "Veo 3.1 - Lite [Lower Priority]":  150,
    "Veo 3.1 - Fast":                   130,
    "Veo 3.1 - Quality":                240,
}

QUALITY_MENU = {
    "720p":  "720p Tamanho original",
    "1080p": "1080p Aumentada",
}
# Regex flexivel (o nome real do menuitem tem \n entre "720p" e "Tamanho original")
QUALITY_RE = {
    "720p":  re.compile(r"^720p\b", re.I),
    "1080p": re.compile(r"^1080p\b", re.I),
}

# --------------------------------------------------------------------------- #
# Stealth / anti-deteccao (Fase 2). Portado de automacao de imagem
# (D:\automacao freepik\src\flow\client.py). So e aplicado quando stealth=True.
# --------------------------------------------------------------------------- #
STEALTH_INIT = r"""
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'plugins', {
  get: () => [1, 2, 3, 4, 5].map(i => ({ name: 'Plugin ' + i }))
});
Object.defineProperty(navigator, 'languages', {
  get: () => ['pt-BR', 'pt', 'en-US', 'en']
});
window.chrome = window.chrome || { runtime: {} };
"""

STEALTH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--no-first-run",
    "--no-default-browser-check",
]

# Sentinela para distinguir "viewport nao passado" de "viewport=None".
_UNSET = object()

# Jitter (Fase 3): quando ligado, varia os tempos de espera +/- JITTER_SPREAD
# para parecer menos robotico. Default desligado = comportamento atual.
JITTER_ENABLED = False
JITTER_SPREAD = 0.35


def jitter_wait(page, base_ms: int, spread: float | None = None) -> None:
    """page.wait_for_timeout(base_ms), com variacao aleatoria +/- spread quando
    JITTER_ENABLED. Use SO em delays de cortesia / polling — nunca em waits de
    hidratacao pos-goto (manter deterministico para evitar flakiness)."""
    if JITTER_ENABLED and base_ms > 0:
        s = JITTER_SPREAD if spread is None else spread
        page.wait_for_timeout(int(base_ms * random.uniform(1 - s, 1 + s)))
    else:
        page.wait_for_timeout(base_ms)


def jitter_sleep(base_s: float, spread: float | None = None) -> None:
    """time.sleep(base_s) com variacao +/- spread quando JITTER_ENABLED.
    Para staggers de thread (flow_parallel) onde nao ha objeto page."""
    if JITTER_ENABLED and base_s > 0:
        s = JITTER_SPREAD if spread is None else spread
        time.sleep(base_s * random.uniform(1 - s, 1 + s))
    else:
        time.sleep(base_s)


# Delay anti-ban ENTRE SUBMISSOES consecutivas (cada novo job disparado).
# Intervalo aleatorio real (nao e o jitter de +/-%). Default 5-15s.
# Independe de JITTER_ENABLED: e o espacamento entre disparos. Min=Max=0 desliga.
SUBMIT_DELAY_MIN = 5.0
SUBMIT_DELAY_MAX = 15.0


def submit_delay() -> float:
    """Dorme um intervalo ALEATORIO entre SUBMIT_DELAY_MIN e SUBMIT_DELAY_MAX
    segundos, usado como espacamento anti-ban entre submissoes consecutivas.
    Retorna os segundos efetivamente dormidos (0.0 se desligado)."""
    lo = max(0.0, float(SUBMIT_DELAY_MIN))
    hi = max(lo, float(SUBMIT_DELAY_MAX))
    if hi <= 0:
        return 0.0
    secs = random.uniform(lo, hi)
    time.sleep(secs)
    return secs


# --------------------------------------------------------------------------- #
# Logs
# --------------------------------------------------------------------------- #
def log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # fallback: troca caracteres nao representaveis no encoding do console
        enc = (getattr(sys.stdout, "encoding", None) or "utf-8")
        print(line.encode(enc, errors="replace").decode(enc, errors="replace"), flush=True)


# --------------------------------------------------------------------------- #
# Criacao centralizada de browser/contexto (Fase 1).
# Unifica os 4 call-sites (run_once, run_chain, run_one_chain, _retry_phase_2).
# Com os defaults, reproduz EXATAMENTE o comportamento atual:
#   p.chromium.launch(headless=...) + new_context(storage_state=..., viewport=...)
# Suporta tambem (Fase 2) perfil persistente + stealth, desligados por default.
# --------------------------------------------------------------------------- #
class _NullBrowser:
    """Placeholder retornado no modo persistente: launch_persistent_context nao
    expoe um Browser separado e ctx.close() ja encerra tudo. .close() e no-op
    para nao quebrar call-sites que chamam browser.close()."""
    def close(self):
        pass


def build_context(
    p,
    *,
    storage_path=None,
    launch_args=None,
    headless: bool = False,
    viewport=_UNSET,
    locale=None,
    channel=None,
    timezone_id=None,
    persistent: bool = False,
    stealth: bool = False,
    user_data_dir=None,
):
    """Cria (browser, ctx, page). Retorna browser=None no modo persistente
    (launch_persistent_context nao expoe um Browser separado).

    - persistent=False (default): p.chromium.launch + browser.new_context.
    - persistent=True: p.chromium.launch_persistent_context(user_data_dir,...).
    - stealth=True: adiciona flags anti-automacao + add_init_script(STEALTH_INIT).
    """
    args = list(launch_args or [])
    if stealth:
        for a in STEALTH_ARGS:
            if a not in args:
                args.append(a)

    if persistent:
        if not user_data_dir:
            raise ValueError("build_context(persistent=True) requer user_data_dir")
        kwargs = {"user_data_dir": str(user_data_dir), "headless": headless, "args": args}
        if channel:
            kwargs["channel"] = channel
        if viewport is not _UNSET:
            kwargs["viewport"] = viewport
        if locale:
            kwargs["locale"] = locale
        if timezone_id:
            kwargs["timezone_id"] = timezone_id
        if stealth:
            kwargs["ignore_default_args"] = ["--enable-automation"]
        ctx = p.chromium.launch_persistent_context(**kwargs)
        if stealth:
            ctx.add_init_script(STEALTH_INIT)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        return _NullBrowser(), ctx, page

    # Modo nao-persistente (default = comportamento atual)
    launch_kwargs = {"headless": headless, "args": args}
    if channel:
        launch_kwargs["channel"] = channel
    if stealth:
        launch_kwargs["ignore_default_args"] = ["--enable-automation"]
    browser = p.chromium.launch(**launch_kwargs)

    ctx_kwargs = {}
    if storage_path:
        ctx_kwargs["storage_state"] = str(storage_path)
    if viewport is not _UNSET:
        ctx_kwargs["viewport"] = viewport
    if locale:
        ctx_kwargs["locale"] = locale
    if timezone_id:
        ctx_kwargs["timezone_id"] = timezone_id
    ctx = browser.new_context(**ctx_kwargs)
    if stealth:
        ctx.add_init_script(STEALTH_INIT)
    page = ctx.new_page()
    return browser, ctx, page


def _ctx_auth_kwargs(persistent: bool, stealth: bool, account: str) -> dict:
    """Kwargs de auth/stealth para build_context, compartilhado por run_once e
    run_chain_image_to_video. persistent=False reproduz o comportamento atual
    (storage_state=STORAGE, sem locale). persistent=True usa perfil Chrome real."""
    if persistent:
        return {
            "persistent": True,
            "stealth": stealth,
            "channel": "chrome",
            "user_data_dir": _profile_dir_for(account),
            "storage_path": None,
            "locale": "pt-BR",
            "timezone_id": "America/Sao_Paulo",
        }
    return {"persistent": False, "stealth": stealth, "storage_path": STORAGE}


# --------------------------------------------------------------------------- #
# UI helpers - cada acao em uma funcao, com try/except pra ignorar quando
# o elemento ja esta no estado correto
# --------------------------------------------------------------------------- #
def safe_click(locator, timeout=3000) -> bool:
    try:
        locator.click(timeout=timeout)
        return True
    except PWTimeout:
        return False
    except Exception:
        return False


SUMMARY_RE = re.compile(r"crop_\w+\s*x?\d", re.I)

# Modal "Welcome to Google Flow" / "what's new" cobre a UI do projeto e trava tudo
# (o painel de configuracoes some atras do overlay). DIAGNOSTICADO: e um dialog com
# overlay de tela cheia SEM botao de fechar util (o 'See what's new' NAVEGA p/ changelog;
# Escape nao fecha). O que fecha e clicar no BACKDROP -> o overlay absorve o clique e
# NAO atinge a UI embaixo (testado: o botao 'Voltar' nao e acionado, o projeto continua).
def dismiss_welcome(page: Page) -> bool:
    """Fecha o modal 'Welcome to Google Flow' clicando no backdrop. So age quando ha um
    dialog E a UI principal (botao resumo) esta BLOQUEADA -> evita fechar dialog legitimo
    (ex.: crop). Para assim que o botao resumo reaparece. Idempotente."""
    try:
        if page.get_by_role("dialog").count() == 0:
            return False
        if page.get_by_role("button", name=SUMMARY_RE).count() > 0:
            return False  # UI ja acessivel -> nao e o modal bloqueante
        log("Modal do Flow ('Welcome to Google Flow') bloqueando a UI - fechando via backdrop")
        for _ in range(4):
            if page.get_by_role("button", name=SUMMARY_RE).count() > 0:
                return True
            try:
                page.mouse.click(15, 15)  # canto: o overlay do modal absorve o clique
            except Exception:
                pass
            page.wait_for_timeout(700)
        return page.get_by_role("button", name=SUMMARY_RE).count() > 0
    except Exception:
        return False


def open_settings_panel(page: Page) -> None:
    """A UI esconde tabs/dropdowns ate clicar no botao 'resumo' (modelo+crop+qty).
    Esse botao tem nome tipo '🍌 Nano Banana 2 crop_16_9 x2' ou
    'Veo 3.1 - Fast crop_9_16 x1' - regex pega 'crop_*' + 'x*'."""
    dismiss_welcome(page)  # tira o onboarding 'Welcome to Google Flow' que cobre o painel
    log("Abrindo painel de configuracoes (botao resumo)")
    summary = page.get_by_role("button", name=SUMMARY_RE)
    if summary.count() == 0:
        log("AVISO: botao resumo nao encontrado - talvez painel ja aberto")
        return
    safe_click(summary.first, timeout=4000)
    page.wait_for_timeout(800)


def select_mode(page: Page, mode: str) -> None:
    """Alterna entre as abas Imagem / Vídeo (no painel de configuracoes).

    A UI usa singular: 'image Imagem' / 'play_circle Vídeo'.
    Antes era plural - usar regex pra cobrir os dois casos."""
    if mode == "image":
        pattern = re.compile(r"image\s+Ima(g|gem|gens)", re.I)
        label = "Imagem"
    else:
        pattern = re.compile(r"play_circle\s+V[íi]deo", re.I)
        label = "Vídeo"
    log(f"Selecionando modo: {label}")
    if not safe_click(page.get_by_role("tab", name=pattern).first, timeout=3000):
        log("AVISO: aba modo nao apareceu - reabrindo painel")
        open_settings_panel(page)
        safe_click(page.get_by_role("tab", name=pattern).first, timeout=3000)


def select_aspect(page: Page, aspect: str) -> None:
    name = ASPECT_TAB.get(aspect)
    if not name:
        return
    log(f"Selecionando aspect ratio: {aspect}")
    safe_click(page.get_by_role("tab", name=name))


def select_quantity(page: Page, n: int) -> None:
    name = QUANTITY_TAB.get(n)
    if not name:
        return
    log(f"Selecionando quantidade: {name}")
    # exact=True pra nao matchar 'x2' quando o user pede '1x' por confusao de substring
    tab = page.get_by_role("tab", name=name, exact=True)

    def _selected() -> bool:
        # Confirma via aria-selected: garante que a aba REALMENTE foi aplicada.
        # Sem isso, se o painel ainda esta abrindo o click falha silencioso e fica
        # o valor PADRAO da sessao (x2/x4) -> Flow gera 2/4 imagens de 1 submit.
        try:
            return (tab.first.get_attribute("aria-selected") or "").lower() == "true"
        except Exception:
            return False

    for attempt in range(3):
        if not safe_click(tab, timeout=3000):
            # fallback: regex
            safe_click(page.get_by_role("tab", name=re.compile(rf"^{re.escape(name)}$")), timeout=2000)
        page.wait_for_timeout(300)
        if _selected():
            return
        if attempt < 2:
            try:
                open_settings_panel(page)
            except Exception:
                pass
            page.wait_for_timeout(300)
    log(f"  AVISO: quantidade '{name}' nao confirmada (aria-selected) apos 3 tentativas")


def select_model(page: Page, model: str) -> None:
    """Abre o dropdown do modelo atual e escolhe o desejado.

    Padroes reais (do codegen):
      - Imagens: botao tem prefixo emoji: "🍌 Nano Banana 2 arrow_drop_down"
                 opcao no menu:           "🍌 Nano Banana Pro"
      - Videos:  botao:                   "Veo 3.1 - Fast arrow_drop_down"
                 opcao no menu:           "volume_up Veo 3.1 - Quality"
    """
    log(f"Selecionando modelo: {model}")

    is_image_model = model in IMAGE_MODELS
    target_prefix = "🍌 " if is_image_model else ""

    # 1) Abrir o dropdown atual. Tenta TODAS as variacoes com regex (com ou sem emoji)
    opened = False
    dropdown_re = re.compile(r".*arrow_drop_down\s*$")
    candidates = page.get_by_role("button", name=dropdown_re)
    n = candidates.count()
    log(f"  dropdowns candidatos na pagina: {n}")
    for i in range(n):
        btn = candidates.nth(i)
        try:
            name = btn.get_attribute("aria-label") or btn.inner_text(timeout=1000)
        except Exception:
            name = ""
        # Heuristica: imagem tem 🍌, video tem "Veo" ou "Omni" ou "Flash"
        is_img_btn = "🍌" in name or "Nano" in name
        is_vid_btn = any(k in name for k in ("Veo", "Omni", "Flash"))
        if is_image_model and is_img_btn:
            if safe_click(btn, timeout=2000):
                opened = True
                log(f"  abriu dropdown de imagem: '{name.strip()}'")
                break
        if (not is_image_model) and is_vid_btn:
            if safe_click(btn, timeout=2000):
                opened = True
                log(f"  abriu dropdown de video: '{name.strip()}'")
                break

    if not opened:
        log("AVISO: nao achei dropdown de modelo - talvez modo errado. Pulando.")
        return

    page.wait_for_timeout(600)

    # 2) Clicar na opcao desejada. exact=True evita "Veo 3.1 - Lite" casar
    # acidentalmente "Veo 3.1 - Lite [Lower Priority]" via substring match.
    if is_image_model:
        # opcao: "🍌 Nano Banana Pro"
        opt = page.get_by_role("button", name=f"{target_prefix}{model}", exact=True)
        if not safe_click(opt, timeout=3000):
            # fallback regex: ancora $ pra exigir fim de string
            safe_click(page.get_by_role(
                "button", name=re.compile(re.escape(model) + r"\s*$"),
            ))
    else:
        # opcao: "volume_up Veo 3.1 - Fast"
        opt = page.get_by_role("button", name=f"volume_up {model}", exact=True)
        if not safe_click(opt, timeout=3000):
            safe_click(page.get_by_role(
                "button", name=re.compile(re.escape(model) + r"\s*$"),
            ))

    page.wait_for_timeout(400)
    log(f"  modelo selecionado: {model}")


def fill_prompt(page: Page, prompt: str) -> None:
    """Foca no textbox do prompt e enche via keyboard.insert_text (paste-like,
    instantaneo). Se a verificacao falhar, fallback p/ keyboard.type rapido."""
    log(f"Preenchendo prompt ({len(prompt)} chars)")

    # Fecha popovers (radix-popper) que ficaram abertos apos selecionar modelo
    try:
        for _ in range(2):
            page.keyboard.press("Escape")
        page.wait_for_timeout(80)
    except Exception:
        pass
    try:
        page.wait_for_selector(
            "[data-radix-popper-content-wrapper]", state="detached", timeout=1500,
        )
    except Exception:
        pass

    placeholder = page.get_by_role("paragraph").filter(has_text="O que você quer criar?")
    if placeholder.count() > 0:
        try:
            if placeholder.first.is_visible():
                placeholder.first.click()
        except Exception:
            pass

    tb = page.get_by_role("textbox").filter(has_text="O que você quer criar?")
    if tb.count() == 0:
        tb = page.get_by_role("textbox").last
    else:
        tb = tb.first

    try:
        tb.click(timeout=4000)
    except Exception:
        log("  click bloqueado por popover — dispensando e force-click")
        try:
            page.keyboard.press("Escape")
            page.mouse.click(10, 10)
        except Exception:
            pass
        tb.click(force=True, timeout=4000)

    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")

    # insert_text e equivalente a colar - INSTANTANEO mesmo pra prompts grandes
    page.keyboard.insert_text(prompt)
    page.wait_for_timeout(200)

    # Verifica que o prompt entrou; se nao, fallback p/ type
    try:
        current = tb.inner_text(timeout=1200).strip()
        prefix = prompt[:30].strip()
        if prefix not in current:
            log("  insert_text nao surtiu efeito - fallback p/ type rapido")
            page.keyboard.press("Control+A")
            page.keyboard.press("Delete")
            page.keyboard.type(prompt, delay=2)
            page.wait_for_timeout(300)
            current = tb.inner_text(timeout=1200).strip()
            if prefix not in current:
                log(f"  AVISO: prompt ainda nao no textbox. Atual: {current[:80]!r}")
            else:
                log(f"  prompt confirmado via type ({len(current)} chars)")
        else:
            log(f"  prompt confirmado via insert_text ({len(current)} chars)")
    except Exception:
        pass


def diagnostic_dump(page: Page, tag: str) -> None:
    """Salva screenshot e lista de buttons quando algo da errado em _debug/."""
    try:
        dbg_dir = BASE / "_debug"
        dbg_dir.mkdir(exist_ok=True)
        out = dbg_dir / f"diag_{tag}_{int(time.time())}"
        page.screenshot(path=str(out) + ".png", full_page=False)
        lines = []
        for role in ("button",):
            loc = page.get_by_role(role)
            n = loc.count()
            for i in range(min(n, 80)):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    name = el.get_attribute("aria-label") or el.inner_text(timeout=300)
                    name = (name or "").replace("\n", " | ").strip()[:200]
                    lines.append(f"  [{i}] {name!r}")
                except Exception:
                    pass
        (out.with_suffix(".txt")).write_text("\n".join(lines), encoding="utf-8")
        log(f"  diagnostico salvo em {out.name}.png/.txt")
    except Exception as e:
        log(f"  diagnostico falhou: {e}")


# Botoes tipicos de um modal de confirmar/rejeitar (pt-BR + en, varias variacoes)
_DIALOG_BTN_RE = re.compile(
    r"(aceitar|rejeitar|confirmar|cancelar|continuar|concordo|recusar|entendi|"
    r"prosseguir|revisar|\bok\b|got it|i agree|i understand|accept|reject|"
    r"decline|allow|continue|agree)",
    re.I,
)
_AUTO_ACCEPT_DIALOG_BTN_RE = re.compile(r"^\s*(concordo|i agree)\s*$", re.I)
AUTO_ACCEPT_WARNINGS = True


def capture_warning_dialog(page: Page, tag: str = "warning") -> str | None:
    """Detecta um modal/dialogo BLOQUEANTE na tela do Flow (ex.: aviso de
    'confirmar/rejeitar' que trava a geracao). Se achar, SALVA screenshot +
    texto em _debug/. Com AUTO_ACCEPT_WARNINGS ligado, clica somente em
    "Concordo"/"I agree" e retorna None para o fluxo continuar. Outros avisos
    seguem bloqueantes e retornam o texto visivel.
    Considera bloqueante: role=alertdialog visivel, OU role=dialog visivel que
    contenha um botao de confirmar/rejeitar/continuar. Retorna None se nada."""
    try:
        dlgs = page.locator('[role="alertdialog"], [role="dialog"]')
        n = dlgs.count()
    except Exception:
        return None
    for i in range(min(n, 6)):
        d = dlgs.nth(i)
        try:
            if not d.is_visible():
                continue
        except Exception:
            continue
        try:
            role = (d.get_attribute("role") or "").lower()
        except Exception:
            role = ""
        is_alert = role == "alertdialog"
        has_confirm_btn = False
        if not is_alert:
            try:
                has_confirm_btn = d.get_by_role("button", name=_DIALOG_BTN_RE).count() > 0
            except Exception:
                has_confirm_btn = False
        if not (is_alert or has_confirm_btn):
            continue
        try:
            txt = (d.inner_text(timeout=1000) or "").strip()
        except Exception:
            txt = ""
        if not txt:
            continue
        try:
            dbg = BASE / "_debug"
            dbg.mkdir(exist_ok=True)
            out = dbg / f"aviso_{tag}_{int(time.time())}"
            page.screenshot(path=str(out) + ".png", full_page=False)
            out.with_suffix(".txt").write_text(txt, encoding="utf-8")
            log(f"  *** AVISO NA TELA detectado — print: {out.name}.png | texto: {out.name}.txt ***")
        except Exception:
            pass
        primeira = " | ".join(l.strip() for l in txt.splitlines() if l.strip())[:300]
        log(f"  TEXTO DO AVISO: {primeira}")
        if AUTO_ACCEPT_WARNINGS:
            try:
                agree_btn = d.get_by_role("button", name=_AUTO_ACCEPT_DIALOG_BTN_RE).first
                if agree_btn.count() > 0 and agree_btn.is_visible():
                    btn_name = (agree_btn.inner_text(timeout=500) or "").strip()
                    agree_btn.click(timeout=5000)
                    try:
                        d.wait_for(state="hidden", timeout=5000)
                    except Exception:
                        page.wait_for_timeout(500)
                    try:
                        if d.is_visible():
                            log("  AVISO: auto-aceite clicou, mas o modal continuou visivel")
                            return txt
                    except Exception:
                        pass
                    log(f"  AVISO aceito automaticamente: {btn_name or 'Concordo/I agree'}")
                    return None
            except Exception as e:
                log(f"  AVISO: auto-aceite falhou ({type(e).__name__}: {e})")
        return txt
    return None


def count_done_items(page: Page) -> int:
    """Conta itens 'prontos' (more_vert Mais) MAS exclui cards de falha
    (que tambem podem ter botoes parecidos)."""
    try:
        all_mais = page.get_by_test_id("virtuoso-item-list").get_by_role(
            "button", name=re.compile(r"more_vert.*Mais", re.I)
        ).count()
        # Subtrai cards de falha (que aparecem na mesma lista)
        fail_in_list = page.get_by_test_id("virtuoso-item-list").get_by_role(
            "button", name=FAIL_RE
        ).count()
        return max(0, all_mais - fail_in_list)
    except Exception:
        return 0


# Textos de falha sinalizadores (toast/dialog)
FAIL_TEXTS = [
    re.compile(r"Falha ao gerar", re.I),
    re.compile(r"N[ãa]o houve cobran[çc]a", re.I),
    re.compile(r"pol[íi]ticas", re.I),
]


def has_failure_toast(page: Page) -> bool:
    for pat in FAIL_TEXTS:
        try:
            loc = page.get_by_text(pat)
            if loc.count() > 0 and loc.first.is_visible():
                return True
        except Exception:
            pass
    return False


# Toast de "fila cheia / X ao mesmo tempo" (limite de geracoes simultaneas da conta).
# Heuristico (cobre varias frases pt/en) — usado pro backoff inline da Onda 3.
QUEUE_FULL_TEXTS = [
    re.compile(r"fila (cheia|est[áa] cheia)", re.I),
    re.compile(r"queue (is )?full", re.I),
    re.compile(r"\b5\b.*(de cada vez|ao mesmo tempo|at a time)", re.I),
    re.compile(r"(muitas|too many).*(gera|solicita|request)", re.I),
    re.compile(r"limite de (gera|v[íi]deos|imagens|solicita)", re.I),
    re.compile(r"aguarde.*(conclu|terminar|fila|andamento)", re.I),
]


def has_queue_full_toast(page: Page) -> bool:
    for pat in QUEUE_FULL_TEXTS:
        try:
            loc = page.get_by_text(pat)
            if loc.count() > 0 and loc.first.is_visible():
                return True
        except Exception:
            pass
    return False


_CROP_DIALOG_RE = re.compile(r"cort(ar|e)|recort|crop|ajust(ar|e).*imagem", re.I)
_CROP_CONFIRM_RE = re.compile(r"salvar|cortar|concluir|aplicar|confirmar|save|crop|done", re.I)


def _maybe_confirm_crop_dialog(page: Page) -> bool:
    """Onda 3 (defensivo): se um dialog de CORTE aparecer apos o upload, confirma
    (salvar/cortar). So age se houver um dialog VISIVEL com texto de corte — nao
    dispara p/ imagem que ja bate o aspecto (ex: 16:9 no projeto 16:9)."""
    for _ in range(2):
        try:
            dlg = page.get_by_role("dialog").first
            if dlg.count() > 0 and dlg.is_visible():
                try:
                    txt = dlg.inner_text(timeout=600) or ""
                except Exception:
                    txt = ""
                if _CROP_DIALOG_RE.search(txt):
                    log("  dialog de corte detectado - confirmando")
                    if safe_click(dlg.get_by_role("button", name=_CROP_CONFIRM_RE).first, timeout=3000):
                        page.wait_for_timeout(1200)
                        return True
        except Exception:
            pass
        page.wait_for_timeout(500)
    return False


def upload_reference_image(page: Page, image_path: Path) -> bool:
    """Upload de imagem como referencia (i2v).

    Fluxo VALIDADO via probe:
      1. Click 'add_2 Criar' abre painel de midia
      2. Aba 'image Imagens' (plural neste painel)
      3. Click 'upload Enviar mídia' -> file chooser do SO
      4. set_files -> upload acontece
      5. Espera role=option com o filename aparecer
      6. CLICK na option (seleciona, marca com check)
      7. CLICK no botao 'Incluir no comando' pra anexar de fato
      8. Painel fecha automaticamente, chip da imagem aparece no prompt
    """
    log(f"Upload de imagem referencia: {image_path.name}")
    safe_click(page.get_by_role("button", name="add_2 Criar"))
    page.wait_for_timeout(1000)

    # Aba Imagens (plural aqui, com 's')
    img_tab = page.get_by_role("tab", name=re.compile(r"image\s+Imagens", re.I))
    safe_click(img_tab.first, timeout=3000)
    page.wait_for_timeout(500)

    # Upload via file chooser (com retry caso a 1a tentativa nao registre)
    filename = image_path.name
    options = page.get_by_role("option", name=re.compile(re.escape(filename), re.I))
    n_found = 0
    upload_attempts = 2
    for attempt in range(1, upload_attempts + 1):
        log(f"  abrindo file chooser (tentativa {attempt}/{upload_attempts})...")
        try:
            with page.expect_file_chooser(timeout=8000) as fc_info:
                page.get_by_role("button", name=re.compile(r"upload.*Enviar", re.I)).first.click()
            fc_info.value.set_files(str(image_path))
        except Exception as e:
            log(f"  erro file_chooser tentativa {attempt}: {type(e).__name__}: {e}")
            if attempt < upload_attempts:
                page.wait_for_timeout(2000)
                continue
            return False

        # Onda 3 (defensivo): alguns uploads abrem um dialog de CORTE antes de virar
        # option. Confirma se aparecer (no-op p/ imagem que ja bate o aspecto).
        _maybe_confirm_crop_dialog(page)

        # Espera option aparecer. Timeout aumenta com tentativas pra cobrir
        # contencao quando varios uploads acontecem em paralelo.
        wait_ms = 90_000 if attempt == 1 else 60_000
        log(f"  aguardando option '{filename}' (timeout={wait_ms//1000}s)...")
        try:
            options.first.wait_for(state="visible", timeout=wait_ms)
            n_found = options.count()
            log(f"  {n_found} option(s) com esse nome encontradas")
            break
        except PWTimeout:
            log(f"  option nao apareceu em {wait_ms//1000}s na tentativa {attempt}")
            if attempt >= upload_attempts:
                log("  ERRO: upload falhou apos retries")
                return False
            log("  tentando re-upload...")
            page.wait_for_timeout(1500)
    if n_found == 0:
        return False

    # Pega a ULTIMA (upload mais recente fica no fim)
    opt = options.last
    try:
        opt.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass
    page.wait_for_timeout(400)

    # Tenta clicar na IMG dentro da option (mais confiavel que clicar na option)
    img_inside = opt.get_by_role("img").first
    clicked = False
    try:
        img_inside.click(timeout=3000)
        clicked = True
        log("  imagem clicada (via <img> dentro da option)")
    except Exception:
        pass

    if not clicked:
        if safe_click(opt, timeout=3000):
            clicked = True
            log("  option clicada (fallback)")
        else:
            try:
                opt.click(force=True, timeout=3000)
                clicked = True
                log("  option clicada (force=True)")
            except Exception as e:
                log(f"  ERRO: nao consegui clicar na option: {e}")
                return False

    page.wait_for_timeout(2000)

    # Match flexivel: filename completo OU pedaco significativo (>= 8 chars)
    # Flow as vezes normaliza nome (remove (1), encurta, etc)
    name_parts = re.findall(r"\w{8,}", image_path.stem)
    log(f"  buscando chip por palavras: {name_parts[:3]}")
    incluir = page.get_by_role("button", name=re.compile(r"Incluir no comando", re.I))

    def is_chip_attached() -> bool:
        # Verifica se algum botao tem 'image | <parte do filename>'
        for part in name_parts[:3]:
            try:
                loc = page.get_by_role("button", name=re.compile(rf"image.*{re.escape(part)}", re.I))
                if loc.count() > 0 and loc.first.is_visible():
                    log(f"  chip detectado contendo '{part}'")
                    return True
            except Exception:
                pass
        return False

    # Loop: espera ate 8s pra ver Incluir aparecer OU chip ser anexado
    for tick in range(16):
        if is_chip_attached():
            log("  imagem auto-anexada no comando")
            return True
        try:
            if incluir.is_visible():
                log("  botao 'Incluir' visivel - clicando")
                incluir.click(timeout=3000)
                page.wait_for_timeout(1500)
                return True
        except Exception:
            pass
        page.wait_for_timeout(500)

    # Tentativa final: re-clica option (force) e espera mais
    log("  re-click force na option")
    try:
        opt.click(force=True, timeout=3000)
    except Exception:
        pass
    page.wait_for_timeout(2000)

    for tick in range(12):
        if is_chip_attached():
            log("  chip apareceu apos re-click")
            return True
        try:
            if incluir.is_visible():
                incluir.click(timeout=3000)
                page.wait_for_timeout(1500)
                log("  Incluir clicado apos re-click")
                return True
        except Exception:
            pass
        page.wait_for_timeout(500)

    log("  ERRO: upload falhou - nenhum chip detectado nem botao Incluir apareceu")
    return False


def _submit_btn(page: Page):
    return page.get_by_role("button", name=re.compile(r"arrow_forward\s+Criar", re.I)).first


def _submit_took_effect(page: Page, watcher, baseline_wf: int) -> bool:
    """Sinais (qualquer um) de que o submit REGISTROU: o watcher capturou um novo
    workflow, ou o botao 'arrow_forward Criar' sumiu/desabilitou (prompt enviado)."""
    if watcher is not None and len(getattr(watcher, "workflows", {})) > baseline_wf:
        return True
    try:
        btn = _submit_btn(page)
        if btn.count() == 0 or not btn.is_enabled(timeout=300):
            return True
    except Exception:
        pass
    return False


def submit(page: Page, watcher=None) -> None:
    """Clica 'arrow_forward Criar' (gerar). GUARD ANTI-DUPLO-DISPARO:
    - se o Playwright confirma o click -> retorna (sem fallback);
    - se o click der TIMEOUT, checa se surtiu efeito (watcher pegou workflow OU o
      botao desabilitou) antes de re-clicar, e re-clica no MESMO botao.
    NUNCA usa o fallback generico '.*Criar'.last (que casava tambem 'add_2 Criar'
    = abrir painel, gerando 2 imagens quando o 1o click chegava apos o timeout)."""
    log("Clicando Criar (submit)")
    baseline_wf = len(getattr(watcher, "workflows", {})) if watcher is not None else 0
    if safe_click(_submit_btn(page), timeout=5000):
        return
    log("  AVISO: click do Criar deu timeout - checando efeito antes de re-clicar")
    for _ in range(8):
        if _submit_took_effect(page, watcher, baseline_wf):
            log("  submit surtiu efeito apesar do timeout; sem re-click")
            return
        page.wait_for_timeout(200)
    log("  sem efeito detectado - 1 retry no arrow_forward Criar")
    safe_click(_submit_btn(page), timeout=5000)


def submit_video_and_capture_wid(page: Page, watcher, timeout_ms: int = 25000) -> str | None:
    """Submete um VIDEO e captura seu workflowId de forma DETERMINISTICA, lendo a
    response do POST video:batchAsyncGenerateVideo... (retorna workflows[0].name
    imediatamente, antes do render). Garante pareamento certo no concurrent mesmo
    com prompts de video identicos. Se um aviso "Concordo" aparecer entre o
    click e a response, aceita o modal e continua aguardando. Cai pro
    last_created_id se nao capturar."""
    wid = None
    captured = []

    def _on_video_response(response):
        try:
            if "batchAsyncGenerateVideo" in response.url and response.request.method == "POST":
                captured.append(response)
        except Exception:
            pass

    try:
        page.on("response", _on_video_response)
    except Exception:
        pass
    try:
        submit(page, watcher)
        start = time.time()
        last_dlg_check = 0.0
        while (time.time() - start) * 1000 < timeout_ms:
            if captured:
                body = captured.pop(0).json()
                wfs = body.get("workflows") or []
                if wfs:
                    wid = wfs[0].get("name")
                if not wid:
                    media = body.get("media") or []
                    if media:
                        wid = media[0].get("workflowId")
                if wid:
                    break
            now = time.time()
            if now - last_dlg_check >= 1.0:
                last_dlg_check = now
                dtxt = capture_warning_dialog(page, tag="submit_video")
                if dtxt:
                    try:
                        watcher.dialog_blocked = True
                        watcher.dialog_text = dtxt
                    except Exception:
                        pass
                    break
            page.wait_for_timeout(500)
    except Exception:
        wid = None
    finally:
        try:
            page.remove_listener("response", _on_video_response)
        except Exception:
            try:
                page.off("response", _on_video_response)
            except Exception:
                pass
    if not wid:
        wid = getattr(watcher, "last_created_id", None)
    return wid


# --------------------------------------------------------------------------- #
# Polling + retry
# --------------------------------------------------------------------------- #
FAIL_RE = re.compile(r"warning.*Falha", re.I)


def count_failed_items(page: Page) -> int:
    try:
        return page.get_by_role("button", name=FAIL_RE).count()
    except Exception:
        return 0


def capture_first_video_signature(page: Page) -> str:
    """Captura assinatura do PRIMEIRO video da virtuoso-item-list.
    Filtra Videos antes pra evitar pegar imagem uploadada.
    Retorna inner_text completo do primeiro card visivel."""
    try:
        page.get_by_role("button", name=re.compile(r"videocam\s*Ver v[ií]deos", re.I)).click(timeout=2000)
        page.wait_for_timeout(1200)
    except Exception:
        pass
    try:
        container = page.get_by_test_id("virtuoso-item-list")
        if container.count() == 0:
            return ""
        first = container.locator("> div").first
        first.scroll_into_view_if_needed(timeout=2000)
        # Move mouse pra cima pra triggar lazy-render
        try:
            bb = first.bounding_box()
            if bb:
                page.mouse.move(bb["x"] + bb["width"]/2, bb["y"] + bb["height"]/2, steps=3)
                page.wait_for_timeout(500)
        except Exception:
            pass
        txt = first.inner_text(timeout=2000) or ""
        return txt.replace("\n", " | ").strip()[:200]
    except Exception:
        return ""


def snapshot_item_names(page: Page) -> set[str]:
    """Captura aria-labels (ou inner_text) de TODOS items visiveis na pagina.
    Usado como baseline antes do submit."""
    names: set[str] = set()
    for role in ("button", "link"):
        loc = page.get_by_role(role)
        n = loc.count()
        for i in range(min(n, 150)):
            try:
                el = loc.nth(i)
                if not el.is_visible():
                    continue
                name = el.get_attribute("aria-label") or el.inner_text(timeout=150)
                if name and len(name) > 5:
                    names.add(name.strip())
            except Exception:
                pass
    return names


# --------------------------------------------------------------------------- #
# Erros de quota / moderacao (Fase 4). Portado da automacao de imagem.
# --------------------------------------------------------------------------- #
class FlowError(Exception):
    pass


class FlowQuotaExceeded(FlowError):
    """Conta atingiu limite (quota / rate-limit). O batch deve abortar e o
    usuario trocar de conta (--account / outro storage)."""
    pass


class FlowModerated(FlowError):
    """Conteudo bloqueado por moderacao do Flow."""
    pass


QUOTA_KEYWORDS = (
    "quota", "limit", "exhausted", "credit",
    "resource_exhausted", "rate_limit", "out of",
)


def _is_quota_error(text: str) -> bool:
    t = (text or "").lower()
    return any(k in t for k in QUOTA_KEYWORDS)


class WorkflowWatcher:
    """Escuta network requests do Flow pra detectar quando workflow termina."""
    def __init__(self, debug_file: Path | None = None):
        self.workflows: dict[str, dict] = {}
        self.last_created_id: str | None = None
        # Fase 4: setado quando uma response indica quota/rate-limit (429/403
        # ou erro com palavra-chave de quota). Lido por _wait_done / call-sites.
        self.quota_exceeded: bool = False
        self.quota_reason: str = ""
        # Setado quando um modal/dialogo bloqueante (confirmar/rejeitar) aparece
        # na tela e trava a geracao. dialog_text guarda o texto capturado.
        self.dialog_blocked: bool = False
        self.dialog_text: str | None = None
        # Deteccao por estado (status real do video, via batchCheckAsync...):
        # creditos restantes da conta (None ate a 1a response de video).
        self.remaining_credits: int | None = None
        self.debug_file = debug_file
        if debug_file:
            debug_file.write_text("", encoding="utf-8")

    def attach(self, page: Page):
        page.on("response", self._on_response)

    def _dbg(self, msg: str):
        if self.debug_file:
            with self.debug_file.open("a", encoding="utf-8") as f:
                f.write(msg + "\n")

    def _on_response(self, response):
        try:
            url = response.url
            method = response.request.method
            # Log TUDO que parece API do Flow/Google
            if any(k in url for k in ("aisandbox", "labs.google", "flowWorkflows", "googleapis")):
                self._dbg(f"{method} {response.status} {url[:200]}")
                # Deteccao de quota/rate-limit (Fase 4): status HTTP relevante.
                if response.status in (429, 403):
                    self.quota_exceeded = True
                    self.quota_reason = f"HTTP {response.status} em {url[:80]}"
                    self._dbg(f"  QUOTA detectada: {self.quota_reason}")
            # Endpoints de VIDEO (batchAsyncGenerate / batchCheckAsyncVideoGenerationStatus):
            # parseia o estado real de cada video (ACTIVE/SUCCESSFUL/FAILED) + creditos.
            _ul = url.lower()
            if "video:batchasyncgenerate" in _ul or "video:batchcheck" in _ul:
                try:
                    _vb = response.json()
                except Exception:
                    _vb = None
                if isinstance(_vb, dict):
                    self._dbg(f"  VIDEO_BODY [{method} ...{url[-58:]}]: {str(_vb)[:1200]}")
                    self._ingest_video_status(_vb)
            if "flowWorkflows" not in url and "Workflow" not in url and "workflow" not in url:
                return
            try:
                body = response.json()
                self._dbg(f"  BODY: {str(body)[:500]}")
            except Exception:
                return
            # Erro de quota embutido no body (200 com error.code/message)
            if isinstance(body, dict):
                _err = body.get("error") or {}
                _blob = f"{_err.get('code', '')} {_err.get('message', '')}".strip()
                if _blob and _is_quota_error(_blob):
                    self.quota_exceeded = True
                    self.quota_reason = f"error: {_blob[:120]}"
                    self._dbg(f"  QUOTA detectada (body): {self.quota_reason}")
            # POST de criacao: retorna name = workflowId
            if method == "POST" and isinstance(body, dict):
                wid = body.get("name") or (body.get("workflow") or {}).get("name")
                if wid:
                    md = body.get("metadata") or (body.get("workflow") or {}).get("metadata") or {}
                    self.workflows[wid] = {
                        "displayName": md.get("displayName", ""),
                        "primaryMediaId": md.get("primaryMediaId", ""),
                        "createTime": md.get("createTime", ""),
                        "updateTime": md.get("updateTime", ""),
                    }
                    self.last_created_id = wid
            # PATCH de update: pode setar primaryMediaId (= DONE)
            if method == "PATCH" and isinstance(body, dict):
                wid = body.get("name") or (body.get("workflow") or {}).get("name")
                if wid:
                    md = body.get("metadata") or (body.get("workflow") or {}).get("metadata") or {}
                    if wid not in self.workflows:
                        self.workflows[wid] = {}
                    if md.get("displayName"):
                        self.workflows[wid]["displayName"] = md["displayName"]
                    if md.get("primaryMediaId"):
                        self.workflows[wid]["primaryMediaId"] = md["primaryMediaId"]
                    if md.get("updateTime"):
                        self.workflows[wid]["updateTime"] = md["updateTime"]
        except Exception:
            pass

    def _ingest_video_status(self, body: dict) -> None:
        """Extrai o estado real de cada video das responses de
        batchAsyncGenerateVideo / batchCheckAsyncVideoGenerationStatus.
        Atualiza self.workflows[wid] com mediaStatus/displayName/primaryMediaId,
        captura remainingCredits e marca workflows que FALHARAM."""
        rc = body.get("remainingCredits")
        if isinstance(rc, int):
            self.remaining_credits = rc
        # workflows[] (retornado no submit) — so registra displayName/criacao.
        # NAO marca primaryMediaId aqui: no submit o video ainda esta ACTIVE, e
        # o primaryMediaId ja vem preenchido — marca-lo seria "pronto" prematuro.
        for wf in body.get("workflows") or []:
            wid = wf.get("name")
            if not wid:
                continue
            md = wf.get("metadata") or {}
            entry = self.workflows.setdefault(wid, {})
            if md.get("displayName") and not entry.get("displayName"):
                entry["displayName"] = md["displayName"]
            self.last_created_id = wid
        # media[] — estado de geracao (mediaGenerationStatus)
        for m in body.get("media") or []:
            wid = m.get("workflowId")
            if not wid:
                continue
            mm = m.get("mediaMetadata") or {}
            status = ((mm.get("mediaStatus") or {}).get("mediaGenerationStatus") or "")
            entry = self.workflows.setdefault(wid, {})
            if mm.get("mediaTitle") and not entry.get("displayName"):
                entry["displayName"] = mm["mediaTitle"]
            if status:
                entry["mediaStatus"] = status
                su = status.upper()
                if "FAIL" in su or "ERROR" in su or "REJECT" in su:
                    entry["failed"] = True
                    self._dbg(f"  VIDEO FALHOU wid={wid[:8]} status={status}")
                elif "SUCCESS" in su and m.get("name") and not entry.get("primaryMediaId"):
                    # so AGORA (status SUCCESSFUL) o media esta pronto p/ download
                    entry["primaryMediaId"] = m["name"]

    def find_failed_for_prompt(self, prompt: str, baseline_ids: set[str],
                               expected_wid: str | None = None) -> dict | None:
        """Análogo a find_done_for_prompt, mas para workflows que FALHARAM
        (mediaGenerationStatus FAILED/ERROR). Permite abortar cedo, sem timeout."""
        if expected_wid:
            info = self.workflows.get(expected_wid)
            if info and info.get("failed"):
                return {"workflowId": expected_wid, **info}
            return None
        prompt_words = set(re.findall(r"\w+", prompt.strip().lower()))
        for wid, info in self.workflows.items():
            if wid in baseline_ids or not info.get("failed"):
                continue
            dn = (info.get("displayName") or "").lower()
            if not dn or (set(re.findall(r"\w+", dn)) & prompt_words):
                return {"workflowId": wid, **info}
        return None

    def workflow_done(self, workflow_id: str) -> bool:
        wf = self.workflows.get(workflow_id) or {}
        return bool(wf.get("primaryMediaId"))

    def find_done_for_prompt(self, prompt: str, baseline_ids: set[str],
                             expected_wid: str | None = None) -> dict | None:
        """Retorna info do workflow DONE (com primaryMediaId) cujo displayName
        bate com o prompt e nao estava no baseline. None se nao achou.

        Match strategy:
          0) Se expected_wid for passado (Fase 5 / concurrent), casa DIRETO por
             workflowId — ignora a heuristica de palavras. Determinístico e
             seguro quando ha varios workflows em voo no mesmo projeto.
          1) DisplayName tem palavras em comum com o prompt (>= 1)
          2) FALLBACK: se nao houve match por palavra mas existe APENAS 1
             workflow novo com primaryMediaId (fora do baseline), assume que
             eh o nosso. Isso cobre o caso em que o Flow parafraseia/traduz
             o prompt no displayName (ex: prompt em pt-BR -> dn em ingles).
             Seguro porque cada watcher escuta APENAS sua propria page, entao
             so vai existir 1 novo workflow no contexto da thread/task atual.
        """
        # Modo concurrent: casamento determinístico por workflowId.
        if expected_wid:
            info = self.workflows.get(expected_wid)
            if info and info.get("primaryMediaId"):
                return {"workflowId": expected_wid, **info}
            return None

        prompt_low = prompt.strip().lower()
        prompt_words = set(re.findall(r"\w+", prompt_low))

        new_done: list[tuple[str, dict]] = []  # acumula candidatos sem baseline e c/ primaryMediaId

        for wid, info in self.workflows.items():
            if wid in baseline_ids:
                continue
            if not info.get("primaryMediaId"):
                continue
            new_done.append((wid, info))
            dn = (info.get("displayName") or "").lower()
            if not dn:
                continue
            # Match por palavra: melhor caso
            dn_words = set(re.findall(r"\w+", dn))
            if dn_words & prompt_words:
                return {"workflowId": wid, **info}

        # Fallback: 1 unico workflow novo com primaryMediaId = o nosso
        if len(new_done) == 1:
            wid, info = new_done[0]
            return {"workflowId": wid, "_match": "fallback_unique_new", **info}

        # Se >1 candidato, retorna o MAIS RECENTE (maior updateTime) p/ desempate
        if len(new_done) > 1:
            def _ts(p):
                return p[1].get("updateTime") or p[1].get("createTime") or ""
            new_done.sort(key=_ts)
            wid, info = new_done[-1]
            return {"workflowId": wid, "_match": "fallback_newest", **info}
        return None


def query_items_by_prompt(page: Page, prompt: str) -> list[str]:
    """Via JavaScript: acha TODOS elementos cujo aria-label/innerText contem
    o prefixo do prompt. JS ve o DOM inteiro, ignora lazy-render."""
    prefix = prompt.strip()[:25].lower()
    if not prefix:
        return []
    try:
        return page.evaluate(
            """(prefix) => {
                const out = [];
                const els = document.querySelectorAll('a, button, [role="link"], [role="button"], [aria-label]');
                const seen = new Set();
                for (const el of els) {
                    const aria = el.getAttribute('aria-label') || el.innerText || '';
                    const low = aria.toLowerCase();
                    if (low.includes(prefix) && !seen.has(aria)) {
                        seen.add(aria);
                        out.push(aria.substring(0, 300));
                    }
                }
                return out;
            }""",
            prefix,
        )
    except Exception:
        return []


def check_status_js(page: Page, prompt: str, baseline_items: list[str]) -> tuple[str, str]:
    """Retorna (status, debug). Usa JS pra ver itens ignorando viewport."""
    items = query_items_by_prompt(page, prompt)
    new_items = [it for it in items if it not in baseline_items]
    if not new_items:
        # Pode ser que ja terminou e DOM removeu progresso - reaparece sem prompt prefix?
        return ("unknown", "")

    # Verifica cada item novo
    has_progress = False
    has_done = False
    best_debug = ""
    progress_pct = -1
    for aria in new_items:
        low = aria.lower()
        if "warning" in low and "falha" in low:
            return ("failed", aria[:120])
        m = re.search(r"(\d+)\s*%", aria)
        if m and "play_circle" in low:
            has_progress = True
            progress_pct = max(progress_pct, int(m.group(1)))
            best_debug = f"{m.group(1)}% - {aria[:80]}"
        elif "more_vert" in low or ("favorite" in low and "%" not in low):
            has_done = True
            best_debug = aria[:120]

    if has_progress:
        return (f"running ({progress_pct}%)", best_debug)
    if has_done:
        return ("done", best_debug)
    return ("unknown", new_items[0][:120] if new_items else "")


def check_status_new_item(page: Page, baseline_names: set[str], prompt: str = "") -> tuple[str, str]:
    """Procura items que (a) NAO estavam no baseline E (b) contem o prefixo
    do prompt. So assim conta como NOSSO item.

    Retorna (status, found_label_for_debug)."""
    prefix = prompt.strip()[:12].lower() if prompt else ""

    found_running = False
    found_done = False
    found_failed = False
    debug = ""

    for role in ("button", "link"):
        loc = page.get_by_role(role)
        n = loc.count()
        for i in range(min(n, 150)):
            try:
                el = loc.nth(i)
                if not el.is_visible():
                    continue
                name = el.get_attribute("aria-label") or el.inner_text(timeout=150)
                if not name or len(name) <= 5:
                    continue
                name = name.strip()
                low = name.lower()

                # Item deve ser NOVO (nao no baseline) E ter o prompt prefix
                # (sem prefix, qualquer 'favorite' button matcharia)
                if name in baseline_names:
                    continue
                if prefix and prefix not in low:
                    continue

                # Classifica
                if "warning" in low or "falha" in low:
                    found_failed = True
                    debug = name[:80]
                    break
                if ("%" in low and "play_circle" in low) or ("na fila" in low) or ("fila" in low and "movie" in low):
                    found_running = True
                    debug = name[:80]
                if ("more_vert" in low or "favorite" in low) and "%" not in low and "fila" not in low and "warning" not in low:
                    found_done = True
                    debug = name[:80]
            except Exception:
                pass
        if found_failed:
            break

    if found_failed:
        return ("failed", debug)
    if found_done:
        return ("done", debug)
    if found_running:
        return ("running", debug)

    # Toast global de falha
    if has_failure_toast(page):
        return ("failed", "toast")

    return ("unknown", "")


def check_status_by_prompt(page: Page, prompt: str) -> str:
    """[DEPRECATED] mantido pra compat. Usar check_status_new_item."""
    s, _ = check_status_new_item(page, set(), prompt)
    return s


def check_status(page: Page, baseline_done: int = 0, baseline_failed: int = 0) -> str:
    """[DEPRECATED] Use check_status_by_prompt. Mantido pra compat."""
    if has_failure_toast(page):
        return "failed"
    fail_now = count_failed_items(page)
    if fail_now > baseline_failed:
        return "failed"
    done_now = count_done_items(page)
    if done_now > baseline_done:
        return "done"

    # Rodando? "Na fila" ou progresso play_circle X%
    try:
        running = page.get_by_text(re.compile(r"(Na fila|play_circle\s*\d+%|\d+%)", re.I))
        if running.count() > 0:
            return "running"
    except Exception:
        pass

    # Tambem detecta rodando se aparecer um botao com "movie Na fila ..."
    try:
        movie_fila = page.get_by_role("button", name=re.compile(r"movie.*Na fila", re.I))
        if movie_fila.count() > 0:
            return "running"
    except Exception:
        pass

    return "unknown"


def wait_for_completion(
    page: Page,
    prompt: str = "",
    baseline_names: set[str] | None = None,
    baseline_done: int = 0,
    baseline_failed: int = 0,
    timeout_sec: int = 900,
    grace_sec: int = 30,
) -> str:
    """Aguarda ate done/failed/timeout.

    Se baseline_names passado, rastreia items NOVOS (nao presentes no baseline).
    Maximo confiavel - cards antigos nao confundem mesmo com prompt parecido."""
    if baseline_names is not None:
        log(f"Aguardando geracao (rastreando items novos, baseline={len(baseline_names)} items, timeout {timeout_sec}s)")
    elif prompt:
        log(f"Aguardando geracao (rastreando prompt: '{prompt[:30]}...', timeout {timeout_sec}s)")
    else:
        log(
            f"Aguardando geracao (baseline_done={baseline_done}, "
            f"baseline_failed={baseline_failed}, grace={grace_sec}s, "
            f"timeout {timeout_sec}s)..."
        )
    start = time.time()
    last_status = ""
    dumped = False
    poll_n = 0
    while time.time() - start < timeout_sec:
        elapsed = time.time() - start

        # Move mouse pra simular atividade (Flow rerenderiza so com hover real)
        try:
            x = 600 + (poll_n * 73) % 400
            y = 300 + (poll_n * 47) % 200
            page.mouse.move(x, y, steps=4)
        except Exception:
            pass
        poll_n += 1

        debug = ""
        if baseline_names is not None:
            st, debug = check_status_new_item(page, baseline_names, prompt)
        elif prompt:
            st = check_status_by_prompt(page, prompt)
        else:
            st = check_status(
                page,
                baseline_done=baseline_done,
                baseline_failed=baseline_failed,
            )
        if st != last_status:
            extra = f" [{debug}]" if debug else ""
            log(f"  status = {st}  (elapsed {int(elapsed)}s){extra}")
            last_status = st
            if st == "failed" and not dumped:
                diagnostic_dump(page, "fail")
                dumped = True
        if st == "done":
            return st
        if st == "failed":
            if prompt or elapsed >= grace_sec:
                return st
        jitter_wait(page, 3000)
    return "timeout"


def retry_after_failure(page: Page, prompt: str) -> None:
    """Reutiliza o comando da ultima falha e re-submete."""
    log("Falha detectada - tentando 'Reutilizar comando' + resubmit")
    # Clica no card de falha
    safe_click(page.get_by_role("button", name=FAIL_RE).last, timeout=4000)
    # Reutilizar
    safe_click(
        page.get_by_role("button", name="undo Reutilizar comando", exact=True),
        timeout=4000,
    )
    page.wait_for_timeout(1000)
    # Garante o prompt correto e re-submete
    fill_prompt(page, prompt)
    submit(page)


# --------------------------------------------------------------------------- #
# Download
# --------------------------------------------------------------------------- #
def _count_visible_more_vert(page: Page) -> int:
    """Conta quantos botoes 'more_vert Mais' estao visiveis na pagina."""
    loc = page.get_by_role("button", name=re.compile(r"more_vert.*Mais", re.I))
    n = loc.count()
    visible = 0
    for i in range(n):
        try:
            if loc.nth(i).is_visible():
                visible += 1
        except Exception:
            pass
    return visible


def download_by_media_id(
    page: Page, media_id: str, display_name: str, out_dir: Path,
) -> Path:
    """Baixa o video/imagem DIRETO via URL do Flow usando primaryMediaId.

    URL pattern: https://labs.google/fx/api/trpc/media.getMediaUrlRedirect?name=<id>
    Usa a session da page (cookies ja autenticados) via page.request.
    A extensao do arquivo eh detectada via Content-Type / sniffing dos primeiros bytes
    (imagens nao podem virar .mp4, videos nao podem virar .png).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    url = f"https://labs.google/fx/api/trpc/media.getMediaUrlRedirect?name={media_id}"
    log(f"Download direto via primaryMediaId: {media_id[:8]}...")

    # Sanitiza display_name pra filename (sem extensao ainda)
    safe_name = re.sub(r"[^\w\s-]", "_", display_name or media_id).strip()
    safe_name = re.sub(r"\s+", "_", safe_name)[:80]
    # Sufixo unico: timestamp (sort cronologico) + 8 chars do media_id (uuid).
    # Garante zero colisao quando 4+ tasks paralelas tem display_name igual
    # (Flow parafraseia prompts similares pro mesmo nome).
    uniq = f"{int(time.time())}_{(media_id or 'na').replace('-', '')[:8]}"

    # Usa request context da page (mesmas cookies).
    # timeout 120s: video (alguns MB + redirect do CDN) estoura os 30s default.
    response = page.request.get(url, timeout=120000)
    if not response.ok:
        raise RuntimeError(f"HTTP {response.status} ao baixar media")
    body = response.body()

    # Detecta extensao: 1) Content-Type, 2) magic bytes, 3) URL final, 4) default .mp4
    ext = ".mp4"
    headers = response.headers or {}
    ctype = (headers.get("content-type") or "").lower()
    final_url = (response.url or "").lower()
    CTYPE_MAP = {
        "image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg",
        "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif",
        "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov",
    }
    for ct, e in CTYPE_MAP.items():
        if ct in ctype:
            ext = e
            break
    else:
        # Fallback magic-bytes
        if body[:8] == b"\x89PNG\r\n\x1a\n":
            ext = ".png"
        elif body[:3] == b"\xff\xd8\xff":
            ext = ".jpg"
        elif body[:4] == b"RIFF" and body[8:12] == b"WEBP":
            ext = ".webp"
        elif body[:6] in (b"GIF87a", b"GIF89a"):
            ext = ".gif"
        elif b"ftyp" in body[:32]:
            ext = ".mp4"
        else:
            # Ultimo recurso: extensao no URL final
            for e in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov"):
                if e in final_url:
                    ext = ".jpg" if e == ".jpeg" else e
                    break

    target = out_dir / f"{safe_name}_{uniq}{ext}"
    target.write_bytes(body)
    log(f"OK salvo -> {target}  ({len(body)/1024/1024:.1f} MB)  ctype={ctype!r}")
    return target


def download_by_match(
    page: Page, display_name: str, prompt: str, out_dir: Path, quality: str = "720p",
) -> Path:
    """Baixa item cujo card text faz match com displayName OU palavras do prompt.
    Match flexivel: qualquer palavra significativa (>3 chars)."""
    quality_label = QUALITY_MENU.get(quality, QUALITY_MENU["720p"])

    # Coleta palavras pra match (do displayName e do prompt, em ambas linguas)
    keywords = set()
    for src in (display_name, prompt):
        for w in re.findall(r"\w+", (src or "").lower()):
            if len(w) > 3:
                keywords.add(w)
    log(f"Keywords pra match: {sorted(keywords)[:10]}")

    # Filtro Videos
    try:
        page.get_by_role("button", name=re.compile(r"videocam\s*Ver v[ií]deos", re.I)).click(timeout=3000)
        page.wait_for_timeout(2000)
    except Exception:
        pass

    # Acha o card cujo texto INTEIRO (recursivo) tem mais keywords
    result = page.evaluate(
        """({keywords}) => {
            const cont = document.querySelector('[data-testid=\"virtuoso-item-list\"]');
            if (!cont) return {idx: -1, debug: 'no container'};
            // Pega TODOS direct children (cada um é um item da lista)
            const children = Array.from(cont.children);
            const scores = [];
            for (let i = 0; i < children.length; i++) {
                const el = children[i];
                // innerText pega texto recursivo de todos descendentes
                let txt = (el.innerText || el.textContent || '').toLowerCase();
                // Tambem inclui aria-labels de descendentes
                const arias = el.querySelectorAll('[aria-label]');
                for (const a of arias) {
                    txt += ' ' + (a.getAttribute('aria-label') || '').toLowerCase();
                }
                let score = 0;
                const matched = [];
                for (const kw of keywords) {
                    if (txt.includes(kw)) {
                        score++;
                        matched.push(kw);
                    }
                }
                scores.push({i, score, matched, preview: txt.substring(0, 150)});
            }
            scores.sort((a, b) => b.score - a.score);
            return {idx: scores[0] && scores[0].score > 0 ? scores[0].i : -1, debug: scores.slice(0, 5)};
        }""",
        {"keywords": list(keywords)},
    )
    target_idx = result.get("idx", -1)
    log(f"  top 5 items por score: {result.get('debug')}")
    log(f"  item index com mais match: {target_idx}")
    if target_idx < 0:
        target_idx = 0
        log("  fallback: usando first")

    return _download_item_at(page, target_idx, quality, out_dir)


def _download_item_at(page: Page, target_idx: int, quality: str, out_dir: Path) -> Path:
    """Baixa o item no index dado da virtuoso-item-list."""
    out_dir.mkdir(parents=True, exist_ok=True)
    container = page.get_by_test_id("virtuoso-item-list")
    target_item = container.locator("> div").nth(target_idx)
    try:
        target_item.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass

    bbox = None
    try:
        bbox = target_item.bounding_box()
    except Exception:
        pass

    baseline_mv = _count_visible_more_vert(page)
    item_mv_loc = None
    for attempt in range(8):
        try:
            if bbox:
                page.mouse.move(bbox["x"] + bbox["width"]/2, bbox["y"] + bbox["height"]/2, steps=6)
            else:
                target_item.hover(force=True)
        except Exception:
            pass
        page.wait_for_timeout(900)
        now = _count_visible_more_vert(page)
        if now > baseline_mv:
            all_mv = page.get_by_role("button", name=re.compile(r"more_vert.*Mais", re.I))
            for i in range(all_mv.count() - 1, -1, -1):
                try:
                    if all_mv.nth(i).is_visible():
                        item_mv_loc = all_mv.nth(i)
                        break
                except Exception:
                    pass
            if item_mv_loc:
                break
    if item_mv_loc is None:
        raise RuntimeError("hover nao revelou more_vert do item")

    item_mv_loc.click()
    page.wait_for_timeout(1000)

    baixar = page.get_by_role("menuitem", name=re.compile(r"Baixar", re.I)).first
    baixar.wait_for(state="visible", timeout=5000)
    base_count = page.get_by_role("menuitem").count()
    for attempt in range(6):
        try:
            baixar.hover()
        except Exception:
            pass
        page.wait_for_timeout(700)
        if page.get_by_role("menuitem").count() > base_count:
            break
        try:
            baixar.click(timeout=1500)
        except Exception:
            pass
        page.wait_for_timeout(500)
        if page.get_by_role("menuitem").count() > base_count:
            break

    menuitems = page.get_by_role("menuitem")
    target = None
    for i in range(menuitems.count()):
        try:
            el = menuitems.nth(i)
            if not el.is_visible():
                continue
            txt = (el.inner_text(timeout=300) or "").strip()
            first = txt.split()[0].lower() if txt else ""
            if first == quality.lower():
                target = el
                break
        except Exception:
            pass
    if target is None:
        for i in range(menuitems.count()):
            try:
                el = menuitems.nth(i)
                if not el.is_visible():
                    continue
                txt = (el.inner_text(timeout=300) or "").strip()
                first = txt.split()[0].lower() if txt else ""
                if first in ("720p", "1080p"):
                    target = el
                    break
            except Exception:
                pass
    if target is None:
        raise RuntimeError("menuitem qualidade nao encontrado")

    with page.expect_download(timeout=180_000) as dl_info:
        target.click()
    dl = dl_info.value
    suggested = dl.suggested_filename or f"flow_{int(time.time())}.bin"
    target_path = out_dir / suggested
    dl.save_as(str(target_path))
    log(f"OK salvo -> {target_path}")
    return target_path


def download_by_displayname(
    page: Page, display_name: str, out_dir: Path, quality: str = "720p",
) -> Path:
    """Baixa o item especifico cujo nome contem display_name (caso-insensitive).
    Reload + filtra Videos + hover no item certo (nao no top necessariamente)."""
    quality_label = QUALITY_MENU.get(quality, QUALITY_MENU["720p"])
    log(f"Baixando item com displayName='{display_name}' em {quality}")
    out_dir.mkdir(parents=True, exist_ok=True)

    # Filtro Videos pra ter so videos
    try:
        page.get_by_role("button", name=re.compile(r"videocam\s*Ver v[ií]deos", re.I)).click(timeout=3000)
        page.wait_for_timeout(2000)
    except Exception:
        pass

    # Acha o card que contem nosso displayName via JS
    target_idx = page.evaluate(
        """(dn) => {
            const cont = document.querySelector('[data-testid=\"virtuoso-item-list\"]');
            if (!cont) return -1;
            const children = cont.querySelectorAll(':scope > div');
            const low = dn.toLowerCase();
            for (let i = 0; i < children.length; i++) {
                const txt = (children[i].innerText || '').toLowerCase();
                const aria = (children[i].getAttribute('aria-label') || '').toLowerCase();
                if (txt.includes(low) || aria.includes(low)) return i;
            }
            return -1;
        }""",
        display_name,
    )
    log(f"  item index encontrado: {target_idx}")
    if target_idx < 0:
        log(f"  AVISO: nao achei item com '{display_name}', usando first")
        target_idx = 0

    container = page.get_by_test_id("virtuoso-item-list")
    target_item = container.locator("> div").nth(target_idx)
    try:
        target_item.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass

    # Hover REAL no centro do item
    bbox = None
    try:
        bbox = target_item.bounding_box()
    except Exception:
        pass
    baseline_mv = _count_visible_more_vert(page)
    item_mv_loc = None
    for attempt in range(8):
        try:
            if bbox:
                page.mouse.move(bbox["x"] + bbox["width"]/2, bbox["y"] + bbox["height"]/2, steps=6)
            else:
                target_item.hover(force=True)
        except Exception:
            pass
        page.wait_for_timeout(900)
        now = _count_visible_more_vert(page)
        if now > baseline_mv:
            all_mv = page.get_by_role("button", name=re.compile(r"more_vert.*Mais", re.I))
            for i in range(all_mv.count() - 1, -1, -1):
                try:
                    if all_mv.nth(i).is_visible():
                        item_mv_loc = all_mv.nth(i)
                        break
                except Exception:
                    pass
            if item_mv_loc:
                break
    if item_mv_loc is None:
        raise RuntimeError("hover nao revelou more_vert do item alvo")

    item_mv_loc.click()
    page.wait_for_timeout(1000)

    baixar = page.get_by_role("menuitem", name=re.compile(r"Baixar", re.I)).first
    baixar.wait_for(state="visible", timeout=5000)
    base_count = page.get_by_role("menuitem").count()
    for attempt in range(6):
        try:
            baixar.hover()
        except Exception:
            pass
        page.wait_for_timeout(700)
        if page.get_by_role("menuitem").count() > base_count:
            break
        try:
            baixar.click(timeout=1500)
        except Exception:
            pass
        page.wait_for_timeout(500)
        if page.get_by_role("menuitem").count() > base_count:
            break

    # Acha menuitem da qualidade
    menuitems = page.get_by_role("menuitem")
    target = None
    for i in range(menuitems.count()):
        try:
            el = menuitems.nth(i)
            if not el.is_visible():
                continue
            txt = (el.inner_text(timeout=300) or "").strip()
            first = txt.split()[0].lower() if txt else ""
            if first == quality.lower():
                target = el
                break
        except Exception:
            pass
    if target is None:
        for i in range(menuitems.count()):
            try:
                el = menuitems.nth(i)
                if not el.is_visible():
                    continue
                txt = (el.inner_text(timeout=300) or "").strip()
                first = txt.split()[0].lower() if txt else ""
                if first in ("720p", "1080p"):
                    target = el
                    break
            except Exception:
                pass
    if target is None:
        raise RuntimeError("menuitem de qualidade nao encontrado")

    with page.expect_download(timeout=180_000) as dl_info:
        target.click()
    dl = dl_info.value
    suggested = dl.suggested_filename or f"flow_{int(time.time())}.bin"
    target_path = out_dir / suggested
    dl.save_as(str(target_path))
    log(f"OK salvo -> {target_path}")
    return target_path


def download_first(page: Page, out_dir: Path, quality: str = "720p") -> Path:
    """Baixa o primeiro item da lista (mais recente) na qualidade pedida.

    720p = Tamanho original (nativo, instantaneo)
    1080p = Aumentada (upscale)
    """
    quality_label = QUALITY_MENU.get(quality, QUALITY_MENU["720p"])
    log(f"Baixando primeiro item em {quality}")

    out_dir.mkdir(parents=True, exist_ok=True)

    # Filtra so videos (evita pegar imagem uploadada da biblioteca)
    try:
        page.get_by_role("button", name=re.compile(r"videocam\s*Ver v[ií]deos", re.I)).click(timeout=3000)
        page.wait_for_timeout(1500)
        log("  view filtrada: Videos")
    except Exception:
        pass

    list_container = page.get_by_test_id("virtuoso-item-list")
    list_container.wait_for(state="visible", timeout=15_000)
    first_item = list_container.locator("> div").first
    try:
        first_item.scroll_into_view_if_needed(timeout=3000)
    except Exception:
        pass

    # Conta more_vert antes de qualquer hover (toolbar-only)
    baseline_mv = _count_visible_more_vert(page)
    log(f"  more_vert visiveis antes do hover: {baseline_mv}")

    # Pega bounding box do first_item pra hover REAL com o mouse
    bbox = None
    try:
        bbox = first_item.bounding_box()
    except Exception:
        pass

    # Tenta hover REAL (mouse.move pro centro do thumb) ate revelar more_vert
    item_mv_loc = None
    for attempt in range(8):
        try:
            if bbox:
                cx = bbox["x"] + bbox["width"] / 2
                cy = bbox["y"] + bbox["height"] / 2
                # Move em passos pra simular cursor humano
                page.mouse.move(cx, cy, steps=6)
            else:
                first_item.hover(force=True)
        except Exception:
            try:
                page.mouse.move(640, 350, steps=4)
            except Exception:
                pass
        page.wait_for_timeout(900)
        now = _count_visible_more_vert(page)
        log(f"  tentativa {attempt+1}: more_vert visiveis = {now}")
        if now > baseline_mv:
            all_mv = page.get_by_role("button", name=re.compile(r"more_vert.*Mais", re.I))
            for i in range(all_mv.count() - 1, -1, -1):
                try:
                    if all_mv.nth(i).is_visible():
                        item_mv_loc = all_mv.nth(i)
                        break
                except Exception:
                    pass
            if item_mv_loc:
                break

    if item_mv_loc is None:
        # Ultimo recurso: click direto no item pra abrir detalhe
        log("  hover nao revelou more_vert - clicando no item pra abrir detalhe")
        try:
            first_item.click()
            page.wait_for_timeout(1500)
            # Procura more_vert na view de detalhe
            all_mv = page.get_by_role("button", name=re.compile(r"more_vert.*Mais", re.I))
            for i in range(all_mv.count() - 1, -1, -1):
                try:
                    if all_mv.nth(i).is_visible():
                        item_mv_loc = all_mv.nth(i)
                        break
                except Exception:
                    pass
        except Exception as e:
            raise RuntimeError(f"Nao foi possivel abrir o menu do item: {e}")

    if item_mv_loc is None:
        raise RuntimeError("Nao foi possivel achar o botao more_vert do item")

    item_mv_loc.click()
    page.wait_for_timeout(1000)

    # 3) Hover no menuitem "Baixar" pra abrir submenu de qualidade
    log("  abrindo submenu Baixar...")
    baixar = page.get_by_role("menuitem", name=re.compile(r"Baixar", re.I)).first
    baixar.wait_for(state="visible", timeout=5000)

    base_count = page.get_by_role("menuitem").count()
    log(f"  menuitems antes hover: {base_count}")

    submenu_opened = False
    for attempt in range(6):
        try:
            baixar.hover()
        except Exception:
            pass
        page.wait_for_timeout(800)
        now = page.get_by_role("menuitem").count()
        if now > base_count:
            submenu_opened = True
            log(f"  submenu aberto (attempt {attempt+1}, {now} items)")
            break
        try:
            baixar.click(timeout=1500)
        except Exception:
            pass
        page.wait_for_timeout(600)
        now = page.get_by_role("menuitem").count()
        if now > base_count:
            submenu_opened = True
            log(f"  submenu aberto via click (attempt {attempt+1}, {now} items)")
            break

    if not submenu_opened:
        log("  AVISO: submenu nao abriu - tentando iterar mesmo assim")

    # 4) Itera menuitems e clica o que comeca com a qualidade pedida
    log(f"  procurando menuitem '{quality}'...")
    menuitems = page.get_by_role("menuitem")
    target = None
    n = menuitems.count()
    for i in range(n):
        try:
            el = menuitems.nth(i)
            if not el.is_visible():
                continue
            txt = (el.inner_text(timeout=300) or "").strip()
            first = txt.split()[0].lower() if txt else ""
            if first == quality.lower():
                target = el
                log(f"    achei [{i}]: {txt[:60]!r}")
                break
        except Exception:
            pass
    if target is None:
        for i in range(n):
            try:
                el = menuitems.nth(i)
                if not el.is_visible():
                    continue
                txt = (el.inner_text(timeout=300) or "").strip()
                first = txt.split()[0].lower() if txt else ""
                if first in ("720p", "1080p"):
                    target = el
                    log(f"    fallback [{i}]: {txt[:60]!r}")
                    break
            except Exception:
                pass
    if target is None:
        raise RuntimeError("nenhum menuitem de qualidade 720p/1080p encontrado")

    # 5) Click -> download
    with page.expect_download(timeout=180_000) as dl_info:
        target.click()
    dl = dl_info.value

    suggested = dl.suggested_filename or f"flow_{int(time.time())}.bin"
    target = out_dir / suggested
    dl.save_as(str(target))
    log(f"OK salvo -> {target}")
    return target


# --------------------------------------------------------------------------- #
# Pipeline principal
# --------------------------------------------------------------------------- #
def run_once(
    prompt: str,
    mode: str,
    model: str,
    aspect: str,
    quantity: int,
    image: Path | None,
    quality: str,
    out_dir: Path,
    retries: int,
    project_url: str,
    headless: bool,
    offscreen: bool = False,
    persistent: bool = False,
    stealth: bool = False,
    account: str = "main",
) -> list[Path]:

    if not persistent and not STORAGE.exists():
        sys.exit(f"ERRO: {STORAGE} nao encontrado - rode gerar_storage.py antes")

    downloaded: list[Path] = []

    with sync_playwright() as p:
        # Offscreen: janela existe mas posicionada fora da tela (-3000,-3000)
        # Flow exige render real, headless puro nao funciona
        if offscreen:
            browser_args = ["--window-position=-3000,-3000", "--window-size=1280,800"]
            vp = {"width": 1280, "height": 800}
        else:
            browser_args = ["--start-maximized"]
            vp = None

        browser, ctx, page = build_context(
            p, launch_args=browser_args, headless=headless, viewport=vp,
            **_ctx_auth_kwargs(persistent, stealth, account),
        )

        # Watcher de network requests com debug log
        watcher = WorkflowWatcher(debug_file=BASE / "network_debug.log")
        watcher.attach(page)

        log(f"Abrindo projeto: {project_url}")
        page.goto(project_url, wait_until="domcontentloaded")
        page.wait_for_timeout(5000)

        # 0) Abre o painel de configuracoes (tabs e dropdowns ficam escondidos ate isso)
        open_settings_panel(page)

        # 1) Modo (Imagens / Video) - tabs DENTRO do painel
        select_mode(page, mode)
        page.wait_for_timeout(800)

        # 2) Modelo
        select_model(page, model)
        page.wait_for_timeout(500)

        # 3) Aspect ratio
        select_aspect(page, aspect)

        # 4) Quantidade
        select_quantity(page, quantity)
        page.wait_for_timeout(500)

        # 5) Upload de referencia (opcional)
        if image:
            if not image.exists():
                sys.exit(f"ERRO: imagem nao encontrada: {image}")
            ok = upload_reference_image(page, image)
            if not ok:
                log("ABORTANDO: upload da imagem falhou. NAO submetendo pra evitar baixar video errado.")
                diagnostic_dump(page, "upload_fail")
                ctx.close()
                browser.close()
                sys.exit(3)


        # 7) Snapshot dos workflowIds JA registrados pelo watcher (antes do submit)
        baseline_workflow_ids = set(watcher.workflows.keys())
        log(f"Workflows pre-existentes capturados pela rede: {len(baseline_workflow_ids)}")

        # 8) Prompt + submit
        fill_prompt(page, prompt)
        submit(page)

        # 9) Loop: aguarda watcher capturar PATCH com primaryMediaId
        #    cujo displayName tenha palavras do nosso prompt
        log("Aguardando completion (PATCH /flowWorkflows com primaryMediaId)...")
        timeout_total = 900
        start = time.time()
        last_pct_log = 0
        done_info = None
        while time.time() - start < timeout_total:
            elapsed = int(time.time() - start)
            try:
                page.mouse.move(400 + (elapsed * 13) % 600, 300 + (elapsed * 7) % 200, steps=2)
            except Exception:
                pass

            # Watcher detectou done com match no prompt?
            done_info = watcher.find_done_for_prompt(prompt, baseline_workflow_ids)
            if done_info:
                log(f"DONE via network! workflowId={done_info['workflowId'][:8]}... "
                    f"displayName={done_info.get('displayName')!r} "
                    f"primaryMediaId={done_info.get('primaryMediaId')}")
                break

            # Log periodico de progresso via DOM
            if elapsed - last_pct_log >= 15:
                status, debug = check_status_js(page, prompt, [])
                log(f"  [{elapsed}s] progresso DOM: {status} {debug[:80]}  | workflows captados: {len(watcher.workflows)}")
                last_pct_log = elapsed

            if has_failure_toast(page):
                log("Toast de falha detectado")
                diagnostic_dump(page, "toast_fail")
                ctx.close(); browser.close(); sys.exit(2)

            jitter_wait(page, 3000)
        else:
            log(f"TIMEOUT apos {timeout_total}s sem detectar primaryMediaId")
            diagnostic_dump(page, "timeout")
            ctx.close(); browser.close(); sys.exit(4)

        # 8) Download DIRETO via primaryMediaId (URL fixa de Flow)
        media_id = (done_info or {}).get("primaryMediaId", "")
        display_name = (done_info or {}).get("displayName", "")
        if media_id:
            try:
                f = download_by_media_id(page, media_id, display_name, out_dir)
                downloaded.append(f)
            except Exception as e:
                log(f"ERRO no download direto: {e}")
                # Fallback: tentar via UI
                log("Fallback: tentando download via UI...")
                page.goto(project_url, wait_until="domcontentloaded")
                page.wait_for_timeout(5000)
                try:
                    f = download_by_match(page, display_name, prompt, out_dir, quality)
                    downloaded.append(f)
                except Exception as e2:
                    log(f"ERRO fallback UI: {e2}")
                    diagnostic_dump(page, "download_fail")
        else:
            log("AVISO: sem primaryMediaId - tentando download via UI")
            page.goto(project_url, wait_until="domcontentloaded")
            page.wait_for_timeout(5000)
            try:
                f = download_by_match(page, display_name, prompt, out_dir, quality)
                downloaded.append(f)
            except Exception as e:
                log(f"ERRO no download: {e}")
                diagnostic_dump(page, "download_fail")

        ctx.close()
        browser.close()

    return downloaded


# --------------------------------------------------------------------------- #
# Chain: imagem -> usar como referencia pra video (i2v) na MESMA sessao
# --------------------------------------------------------------------------- #
def _apply_zoom_crop_110(video_path: Path) -> bool:
    """Aplica scale 110% + center-crop de volta pras dimensoes EXATAS originais.
    Efeito: zoom in de 10% que empurra marca d'agua (bottom) pra fora do frame,
    mantendo a proporcao e o tamanho do video.

    Probes as dimensoes via ffprobe (math inteira evita perda de 2px por
    imprecisao float). Substitui o arquivo in-place.
    Retorna True se sucesso, False se falhou.
    """
    import shutil, subprocess as sp
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        log("[CHAIN/POST] ffmpeg/ffprobe nao encontrados - pulando zoom 110%")
        return False

    # Probe dimensoes originais
    try:
        r = sp.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height",
             "-of", "csv=p=0:s=x", str(video_path)],
            capture_output=True, text=True, check=True,
        )
        w, h = map(int, r.stdout.strip().split("x"))
    except Exception as e:
        log(f"[CHAIN/POST] erro no ffprobe: {e}")
        return False

    # Calcula dimensoes escaladas (110%, arredondadas p/ par)
    nw = (int(w * 11 / 10) // 2) * 2
    nh = (int(h * 11 / 10) // 2) * 2
    # crop volta pras dimensoes ORIGINAIS exatas (ffmpeg centraliza por default)
    vf = f"scale={nw}:{nh}:flags=lanczos,crop={w}:{h}"

    tmp = video_path.with_suffix(".zoom.tmp.mp4")
    cmd = [
        ffmpeg, "-y", "-i", str(video_path),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(tmp),
    ]
    log(f"[CHAIN/POST] zoom 110% {w}x{h} -> scale {nw}x{nh} -> crop {w}x{h}")
    try:
        r = sp.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except Exception as e:
        log(f"[CHAIN/POST] erro ao executar ffmpeg: {e}")
        return False
    if r.returncode != 0:
        log(f"[CHAIN/POST] ffmpeg retornou {r.returncode}")
        tail = "\n".join((r.stderr or "").splitlines()[-8:])
        log(f"[CHAIN/POST] stderr tail:\n{tail}")
        try:
            tmp.unlink()
        except Exception:
            pass
        return False

    try:
        video_path.unlink()
        tmp.rename(video_path)
        log(f"[CHAIN/POST] zoom 110% aplicado in-place ({w}x{h} preservado)")
        return True
    except Exception as e:
        log(f"[CHAIN/POST] erro ao substituir arquivo: {e}")
        return False


def _wait_done(page: Page, watcher, prompt: str, baseline: set, timeout_total: int = 900,
               expected_wid: str | None = None):
    """Helper: aguarda watcher detectar primaryMediaId pro prompt dado.
    expected_wid (Fase 5): se passado, casa por workflowId em vez de prompt.
    Retorna uma tupla (status, info):
      - ("ok", done_info_dict) em sucesso
      - ("failed", info) se o video reportou status FAILED/ERROR (deteccao por estado)
      - ("failure_toast", None) se Flow mostrou toast de erro
      - ("quota", None) se a conta atingiu limite de quota/rate-limit
      - ("timeout", None) se passou o tempo limite sem completar
    """
    start = time.time()
    last_pct_log = 0
    last_dlg_check = 0
    while time.time() - start < timeout_total:
        elapsed = int(time.time() - start)
        try:
            page.mouse.move(400 + (elapsed * 13) % 600, 300 + (elapsed * 7) % 200, steps=2)
        except Exception:
            pass

        done = watcher.find_done_for_prompt(prompt, baseline, expected_wid=expected_wid)
        if done:
            return ("ok", done)

        # Detecta modal de confirmar/rejeitar que trava a geracao (a cada ~9s).
        if elapsed - last_dlg_check >= 9:
            last_dlg_check = elapsed
            dtxt = capture_warning_dialog(page, tag="wait")
            if dtxt:
                watcher.dialog_blocked = True
                watcher.dialog_text = dtxt
                return ("dialog", dtxt)

        # Deteccao por estado: aborta CEDO se o video reportou falha (sem esperar timeout).
        failed = watcher.find_failed_for_prompt(prompt, baseline, expected_wid=expected_wid)
        if failed:
            log(f"  Geracao FALHOU (status={failed.get('mediaStatus')})")
            return ("failed", failed)

        # Fase 4: aborta cedo se o watcher detectou quota/rate-limit.
        if getattr(watcher, "quota_exceeded", False):
            log(f"  LIMITE/QUOTA detectado: {getattr(watcher, 'quota_reason', '')}")
            return ("quota", None)

        if elapsed - last_pct_log >= 15:
            _cred = getattr(watcher, "remaining_credits", None)
            _cred_txt = f" | creditos restantes: {_cred}" if _cred is not None else ""
            log(f"  [{elapsed}s] aguardando... | workflows captados: {len(watcher.workflows)}{_cred_txt}")
            last_pct_log = elapsed

        if has_failure_toast(page):
            log("  Toast de falha detectado")
            return ("failure_toast", None)

        jitter_wait(page, 3000)

    log(f"  TIMEOUT apos {timeout_total}s")
    return ("timeout", None)


def run_chain_image_to_video(
    image_prompt: str,
    image_model: str,
    image_aspect: str,
    video_prompt: str,
    video_model: str,
    video_aspect: str,
    video_quantity: int,
    quality: str,
    out_dir: Path,
    project_url: str,
    headless: bool = False,
    offscreen: bool = False,
    keep_intermediate_image: bool = False,
    zoom_crop_110: bool = True,
    persistent: bool = False,
    stealth: bool = False,
    account: str = "main",
) -> list[Path]:
    """Chain i2v: gera imagem, depois usa essa imagem como referencia num
    prompt de video, tudo na MESMA sessao do browser (evita reabrir e
    re-fazer setup do projeto Flow).

    Exit codes:
      3 = upload da imagem gerada falhou
      4 = timeout aguardando primaryMediaId
      5 = falha no download
      6 = Flow retornou toast de falha (rate limit / content policy)
    """
    if not persistent and not STORAGE.exists():
        sys.exit(f"ERRO: {STORAGE} nao encontrado - rode gerar_storage.py antes")

    downloaded: list[Path] = []
    exit_code: int | None = None
    img_path: Path | None = None
    video_ok = False

    with sync_playwright() as p:
        if offscreen:
            browser_args = ["--window-position=-3000,-3000", "--window-size=1280,800"]
            vp = {"width": 1280, "height": 800}
        else:
            browser_args = ["--start-maximized"]
            vp = None
        browser, ctx, page = build_context(
            p, launch_args=browser_args, headless=headless, viewport=vp,
            **_ctx_auth_kwargs(persistent, stealth, account),
        )

        try:
            watcher = WorkflowWatcher(debug_file=BASE / "network_debug.log")
            watcher.attach(page)

            log(f"[CHAIN] Abrindo projeto: {project_url}")
            page.goto(project_url, wait_until="domcontentloaded")
            page.wait_for_timeout(3500)

            # ============ FASE 1: IMAGEM ============
            log("=" * 60)
            log("[CHAIN] FASE 1: gerar imagem")
            log("=" * 60)
            open_settings_panel(page)
            select_mode(page, "image")
            page.wait_for_timeout(500)
            select_model(page, image_model)
            page.wait_for_timeout(300)
            select_aspect(page, image_aspect)
            select_quantity(page, 1)
            page.wait_for_timeout(300)

            baseline = set(watcher.workflows.keys())
            log(f"[CHAIN/IMG] baseline workflows: {len(baseline)}")
            fill_prompt(page, image_prompt)
            submit(page)

            log("[CHAIN/IMG] Aguardando completion...")
            img_status, img_done = _wait_done(
                page, watcher, image_prompt, baseline, timeout_total=600,
            )
            if img_status == "quota":
                log("[CHAIN] LIMITE/QUOTA atingido na conta - troque de conta "
                    "(--account NOME ou outro storage). Abortando.")
                exit_code = 7
                return downloaded
            if img_status != "ok":
                log(f"[CHAIN/IMG] FALHA status={img_status!r}")
                diagnostic_dump(page, f"chain_img_{img_status}")
                exit_code = 6 if img_status == "failure_toast" else 4
                return downloaded  # finally fecha browser

            media_id = img_done.get("primaryMediaId", "")
            display_name = img_done.get("displayName", "")
            log(f"[CHAIN/IMG] DONE: {display_name!r} media={media_id[:8]}...")
            try:
                img_path = download_by_media_id(page, media_id, display_name, out_dir)
            except Exception as e:
                log(f"[CHAIN/IMG] ERRO no download: {e}")
                diagnostic_dump(page, "chain_img_dl_fail")
                exit_code = 5
                return downloaded
            downloaded.append(img_path)
            log(f"[CHAIN/IMG] imagem salva em {img_path}")

            # ============ FASE 2: VIDEO COM REFERENCIA ============
            log("=" * 60)
            log("[CHAIN] FASE 2: video usando imagem gerada")
            log("=" * 60)

            # Apos submit, settings panel normalmente colapsa - re-abre
            open_settings_panel(page)
            page.wait_for_timeout(300)
            select_mode(page, "video")
            page.wait_for_timeout(500)
            select_model(page, video_model)
            page.wait_for_timeout(300)
            select_aspect(page, video_aspect)
            select_quantity(page, video_quantity)
            page.wait_for_timeout(300)

            # Upload da imagem gerada como referencia
            ok = upload_reference_image(page, img_path)
            if not ok:
                log("[CHAIN/VID] ABORTANDO: upload da imagem gerada falhou")
                diagnostic_dump(page, "chain_upload_fail")
                exit_code = 3
                return downloaded

            baseline = set(watcher.workflows.keys())
            log(f"[CHAIN/VID] baseline workflows: {len(baseline)}")
            fill_prompt(page, video_prompt)
            submit(page)

            log("[CHAIN/VID] Aguardando completion...")
            vid_status, vid_done = _wait_done(
                page, watcher, video_prompt, baseline, timeout_total=900,
            )
            if vid_status == "quota":
                log("[CHAIN] LIMITE/QUOTA atingido na conta - troque de conta "
                    "(--account NOME ou outro storage). Abortando.")
                exit_code = 7
                return downloaded
            if vid_status != "ok":
                log(f"[CHAIN/VID] FALHA status={vid_status!r}")
                diagnostic_dump(page, f"chain_vid_{vid_status}")
                exit_code = 6 if vid_status == "failure_toast" else 4
                return downloaded

            media_id = vid_done.get("primaryMediaId", "")
            display_name = vid_done.get("displayName", "")
            log(f"[CHAIN/VID] DONE: {display_name!r} media={media_id[:8]}...")
            try:
                vid_path = download_by_media_id(page, media_id, display_name, out_dir)
                downloaded.append(vid_path)
                video_ok = True
            except Exception as e:
                log(f"[CHAIN/VID] ERRO no download direto: {e}, tentando fallback UI")
                try:
                    page.goto(project_url, wait_until="domcontentloaded")
                    page.wait_for_timeout(5000)
                    vid_path = download_by_match(
                        page, display_name, video_prompt, out_dir, quality,
                    )
                    downloaded.append(vid_path)
                    video_ok = True
                except Exception as e2:
                    log(f"[CHAIN/VID] ERRO fallback UI: {e2}")
                    diagnostic_dump(page, "chain_vid_dl_fail")
                    exit_code = 5
        finally:
            # Cleanup garantido (mesmo em early-return ou excecao)
            try:
                ctx.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass

    # Pos-processamento: zoom 110% in-place (remove marca d'agua do bottom)
    if video_ok and zoom_crop_110:
        for f in downloaded:
            if f.suffix.lower() in (".mp4", ".webm", ".mov"):
                _apply_zoom_crop_110(f)

    # Auto-delete da imagem intermediaria quando o video saiu OK (chain limpo)
    if video_ok and img_path and not keep_intermediate_image:
        try:
            img_path.unlink()
            log(f"[CHAIN] imagem intermediaria removida: {img_path.name}")
            # Remove tambem do downloaded p/ nao listar no resumo
            downloaded = [f for f in downloaded if f != img_path]
        except Exception as e:
            log(f"[CHAIN] aviso: nao consegui remover imagem intermediaria: {e}")

    if exit_code is not None:
        sys.exit(exit_code)

    return downloaded


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main() -> None:
    global JITTER_ENABLED, JITTER_SPREAD, AUTO_ACCEPT_WARNINGS
    ap = argparse.ArgumentParser(description="Automacao Google Flow")
    ap.add_argument("--prompt", help="Prompt de geracao (obrigatorio, exceto com --list-accounts)")
    ap.add_argument(
        "--mode",
        choices=["image", "video"],
        default="video",
        help="Tipo de saida",
    )
    ap.add_argument(
        "--model",
        default="Veo 3.1 - Fast",
        help=f"Modelo. Image: {IMAGE_MODELS}  Video: {VIDEO_MODELS}",
    )
    ap.add_argument(
        "--aspect",
        choices=list(ASPECT_TAB.keys()),
        default="9:16",
        help="Aspect ratio",
    )
    ap.add_argument(
        "--quantity", type=int, choices=[1, 2, 4], default=1,
        help="Quantos outputs gerar",
    )
    ap.add_argument(
        "--image", type=Path, default=None,
        help="Imagem de referencia (para i2v)",
    )
    ap.add_argument(
        "--quality", choices=list(QUALITY_MENU.keys()), default="720p",
        help="Qualidade do download",
    )
    ap.add_argument(
        "--output-dir", type=Path, default=BASE / "downloads",
        help="Pasta destino dos arquivos baixados",
    )
    ap.add_argument(
        "--retries", type=int, default=0,
        help="Quantas vezes reutilizar comando apos falha (0 = nao retry; "
             "evita perder imagem anexada que 'Reutilizar comando' descarta)",
    )
    ap.add_argument(
        "--project-url", default=DEFAULT_PROJECT_URL,
        help="URL do projeto Flow",
    )
    ap.add_argument("--offscreen", action="store_true",
                    help="Janela visivel mas fora da tela (-3000,-3000)")
    ap.add_argument("--headless", action="store_true",
                    help="Sem janela (NAO recomendado - Flow exige render real)")
    # ---- Chain i2v: gera imagem -> usa pra fazer video ----
    ap.add_argument("--chain-i2v", action="store_true",
                    help="Chain: gera imagem com Nano Banana e usa como referencia "
                         "pra video (--video-prompt obrigatorio). Ignora --mode/--image.")
    ap.add_argument("--video-prompt", default=None,
                    help="Prompt da fase de video (so usado com --chain-i2v)")
    ap.add_argument("--video-model", default="Veo 3.1 - Fast",
                    help=f"Modelo de video pro chain. Opcoes: {VIDEO_MODELS}")
    ap.add_argument("--video-aspect", default=None,
                    choices=list(ASPECT_TAB.keys()),
                    help="Aspect ratio do video (default: mesmo de --aspect)")
    ap.add_argument("--video-quantity", type=int, choices=[1, 2, 4], default=1,
                    help="Quantidade de videos no chain")
    ap.add_argument("--video-quality", default=None,
                    choices=list(QUALITY_MENU.keys()),
                    help="Qualidade do video (default: mesmo de --quality)")
    ap.add_argument("--keep-intermediate-image", action="store_true",
                    help="No chain i2v: NAO apaga a imagem intermediaria apos o video "
                         "(default: apaga p/ deixar so o video final)")
    ap.add_argument("--no-zoom-crop", action="store_true",
                    help="No chain i2v: NAO aplica zoom 110%% + center-crop no video "
                         "final (default: aplica p/ remover marca d'agua do bottom)")
    # ---- Fase 2: perfil persistente + stealth ----
    ap.add_argument("--persistent", action="store_true",
                    help="Usa perfil Chrome real persistente (.auth/flow-profile-chrome-<conta>) "
                         "em vez de storage.json. Faca login com bootstrap_flow_login.py.")
    ap.add_argument("--stealth", action="store_true",
                    help="Aplica anti-deteccao (navigator.webdriver, flags, init script).")
    ap.add_argument("--account", default="main",
                    help="Nome da conta (perfil persistente). Veja --list-accounts.")
    ap.add_argument("--jitter", action="store_true",
                    help="Varia tempos de espera/polling aleatoriamente (anti-bot).")
    ap.add_argument("--jitter-spread", type=float, default=JITTER_SPREAD,
                    help=f"Amplitude do jitter como fracao (default {JITTER_SPREAD}).")
    ap.add_argument("--no-auto-accept-warnings", action="store_true",
                    help="Nao clica automaticamente em avisos 'Concordo'/'I agree'.")
    ap.add_argument("--list-accounts", action="store_true",
                    help="Lista contas com perfil persistente e sai.")
    args = ap.parse_args()

    JITTER_ENABLED = args.jitter
    JITTER_SPREAD = args.jitter_spread
    AUTO_ACCEPT_WARNINGS = not args.no_auto_accept_warnings

    if args.list_accounts:
        accs = list_available_accounts()
        if accs:
            print("Contas com perfil persistente:")
            for a in accs:
                print(f"  - {a}")
        else:
            print("Nenhum perfil persistente. Rode: python bootstrap_flow_login.py --account NOME")
        return

    if not args.prompt:
        sys.exit("ERRO: --prompt e obrigatorio (exceto com --list-accounts)")

    if args.chain_i2v:
        if not args.video_prompt:
            sys.exit("ERRO: --chain-i2v requer --video-prompt")
        # Pra fase imagem: usa --model se for de imagem, senao Nano Banana 2
        img_model = args.model if args.model in IMAGE_MODELS else "Nano Banana 2"
        files = run_chain_image_to_video(
            image_prompt=args.prompt,
            image_model=img_model,
            image_aspect=args.aspect,
            video_prompt=args.video_prompt,
            video_model=args.video_model,
            video_aspect=args.video_aspect or args.aspect,
            video_quantity=args.video_quantity,
            quality=args.video_quality or args.quality,
            out_dir=args.output_dir,
            project_url=args.project_url,
            headless=args.headless,
            offscreen=args.offscreen,
            keep_intermediate_image=args.keep_intermediate_image,
            zoom_crop_110=not args.no_zoom_crop,
            persistent=args.persistent,
            stealth=args.stealth,
            account=args.account,
        )
    else:
        files = run_once(
            prompt=args.prompt,
            mode=args.mode,
            model=args.model,
            aspect=args.aspect,
            quantity=args.quantity,
            image=args.image,
            quality=args.quality,
            out_dir=args.output_dir,
            retries=args.retries,
            project_url=args.project_url,
            headless=args.headless,
            offscreen=args.offscreen,
            persistent=args.persistent,
            stealth=args.stealth,
            account=args.account,
        )

    print("\n=== ARQUIVOS BAIXADOS ===")
    for f in files:
        print(f)


if __name__ == "__main__":
    main()
