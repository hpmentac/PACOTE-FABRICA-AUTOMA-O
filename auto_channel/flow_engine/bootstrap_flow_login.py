"""Login 1x por conta em PERFIL CHROME PERSISTENTE (modo --persistent).

Abre o Chrome real (nao o Chromium do Playwright) apontando para um perfil
dedicado em .auth/flow-profile-chrome-<conta>/. Voce loga manualmente com a
conta Google desejada e fecha a janela. A sessao fica salva no perfil e o
Chrome renova o token sozinho (nao expira como o storage.json).

Diferente de gerar_storage.py (que importa cookies p/ storage.json):
  - gerar_storage.py  -> modo cookies (storage.json), usado SEM --persistent
  - bootstrap_flow_login.py -> modo perfil persistente, usado COM --persistent

Uso:
    python bootstrap_flow_login.py --account thiagonascimento8838
    python bootstrap_flow_login.py --account marinapimenta76

Depois, rode a automacao com:  --persistent --account <nome>
Liste contas configuradas:     python flow_auto.py --list-accounts
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
FLOW_URL = "https://labs.google/fx/pt-br/tools/flow"

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    str(Path.home() / "AppData/Local/Google/Chrome/Application/chrome.exe"),
]


def _find_chrome() -> str | None:
    for path in CHROME_CANDIDATES:
        if Path(path).exists():
            return path
    return None


def profile_dir_for(account: str) -> Path:
    return PROJECT_ROOT / ".auth" / f"flow-profile-chrome-{account}"


def main(account: str) -> int:
    chrome = _find_chrome()
    if not chrome:
        print("[bootstrap] Chrome nao encontrado. Instale o Google Chrome.", file=sys.stderr)
        return 2

    profile_dir = profile_dir_for(account)
    profile_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 70, flush=True)
    print(f" BOOTSTRAP FLOW LOGIN (perfil persistente) - conta: {account!r}", flush=True)
    print("=" * 70, flush=True)
    print(f" Chrome:  {chrome}", flush=True)
    print(f" Perfil:  {profile_dir}", flush=True)
    print(" 1) O Chrome abre em labs.google/fx/pt-br/tools/flow", flush=True)
    print(" 2) Faca login com a conta Google desejada", flush=True)
    print(" 3) Aguarde a UI do Flow carregar logada", flush=True)
    print(" 4) FECHE a janela do Chrome quando terminar", flush=True)
    print("=" * 70, flush=True)

    args = [
        chrome,
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        FLOW_URL,
    ]
    proc = subprocess.Popen(args)
    print(f"[bootstrap] Chrome PID {proc.pid} - aguardando voce fechar...", flush=True)

    try:
        proc.wait()
    except KeyboardInterrupt:
        print("\n[bootstrap] Ctrl+C - encerrando Chrome.", file=sys.stderr)
        try:
            proc.terminate()
        except Exception:
            pass
        return 1

    cookies_file = profile_dir / "Default" / "Network" / "Cookies"
    print("", flush=True)
    print(f"[bootstrap] OK - perfil salvo em {profile_dir}", flush=True)
    if cookies_file.exists():
        print(f"[bootstrap] Cookies: {cookies_file.stat().st_size / 1024:.1f} KB", flush=True)
        print(f"[bootstrap] Pra usar: adicione  --persistent --account {account}", flush=True)
    else:
        print("[bootstrap] AVISO: arquivo de cookies nao criado - o login pode ter falhado.", flush=True)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Bootstrap login Flow em perfil persistente (multi-conta).")
    ap.add_argument("--account", default="main",
                    help="nome da conta (cria .auth/flow-profile-chrome-<NOME>/)")
    args = ap.parse_args()
    sys.exit(main(args.account))
