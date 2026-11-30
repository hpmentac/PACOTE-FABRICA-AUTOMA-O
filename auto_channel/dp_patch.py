"""Patcher do Dark Planner Desktop — habilita ingredient tags `[nome]` em
prompts de IMAGEM (a UI nativa só suporta isso em vídeo).

Aplica 2 patches no `out/main/index.js` do Electron, dentro do app.asar:

  [DP-PATCH:tokendump]   — escreve runtime_dump/dp_token.txt com SESSION_TOKEN
                            atual a cada boot (pra clientes externos como o
                            flow_dp_backend.py do auto_channel).
  [DP-PATCH:ingredient]  — injeta um hook em window.fetch no renderer que
                            intercepta POST /api/projects/N/jobs com
                            type='image' e prompt contendo [tags]. Resolve
                            cada tag → media_id consultando os uploads do
                            projeto, popula `reference_image_ids`, e limpa
                            as tags do prompt antes do request seguir.

Comandos:
    python dp_patch.py status      # mostra estado atual
    python dp_patch.py apply       # aplica os 2 patches (idempotente)
    python dp_patch.py revert      # restaura app.asar original do backup
    python dp_patch.py reapply     # revert + apply (útil pós-update do DP)

Pré-requisitos:
    - Node.js no PATH (pra `npx @electron/asar`) — já temos.
    - DP fechado durante o swap (script avisa).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# ──────────────────────────────────────────────────── config
DP_INSTALL = Path(r"C:\Users\thyag\AppData\Local\Programs\DarkPlanner")
APP_ASAR = DP_INSTALL / "resources" / "app.asar"
BACKUP_DIR = Path(__file__).resolve().parent / "_dp_backup"
TOKEN_DUMP_DIR = Path(r"C:\Users\thyag\Downloads\audios teste\darkplanner_desktop\runtime_dump")

MARKER_TOKEN = "[DP-PATCH:tokendump]"
MARKER_HOOK = "[DP-PATCH:ingredient]"

# Texto-âncora ÚNICO no main.js do DP 1.0.4x (procurado por string match).
ANCHOR_TOKEN = "_logEvent(\"PY\", `API URL published: ${actualApiUrl}`);"
ANCHOR_HOOK_BEFORE = "let mainWindow = null;"
ANCHOR_HOOK_HANDLER = "mainWindow.loadURL(apiUrlReady);"


# ──────────────────────────────────────────────────── snippets
def _patch_a_tokendump() -> str:
    """JS que escreve dp_token.txt logo após o backend Python expor a API URL."""
    dump_dir_js = json.dumps(str(TOKEN_DUMP_DIR).replace("\\", "/"))
    return f"""
      // {MARKER_TOKEN} ─ dump SESSION_TOKEN pra clientes externos (auto_channel)
      try {{
        const _fs = require("fs");
        const _path = require("path");
        const _dumpDir = {dump_dir_js};
        _fs.mkdirSync(_dumpDir, {{ recursive: true }});
        const _dump =
          "API_URL=" + actualApiUrl + "\\n" +
          "SESSION_TOKEN=" + sessionToken + "\\n" +
          "FINGERPRINT=\\n" +
          "PID=" + process.pid + "\\n" +
          "TS=" + (new Date()).toISOString() + "\\n" +
          "APP_VERSION=" + electron.app.getVersion() + "\\n";
        _fs.writeFileSync(_path.join(_dumpDir, "dp_token.txt"), _dump);
        console.log("[DP-PATCH] token dumped to " + _dumpDir);
      }} catch (_e) {{ console.warn("[DP-PATCH] token dump falhou:", _e && _e.message); }}
"""


# Hook do renderer: usa template-string com backticks ESCAPADOS dentro do JS
# (vamos definir como string normal pra evitar conflito com a re-empacotagem).
INGREDIENT_HOOK_BODY = r"""
(function () {
  if (window.__DP_INGREDIENT_HOOK_INSTALLED__) return;
  window.__DP_INGREDIENT_HOOK_INSTALLED__ = true;
  var _origFetch = window.fetch.bind(window);
  var TAG_RE = /\[([^\[\]]+)\]/g;
  var RESERVED = { i: 1, v: 1, iv: 1 };

  window.fetch = async function (input, init) {
    try {
      var url = typeof input === "string" ? input : (input && input.url) || "";
      var method = ((init && init.method) || (input && input.method) || "GET").toUpperCase();
      var m = url.match(/\/api\/projects\/(\d+)\/jobs(?:\?|$)/);
      if (method === "POST" && m && init && init.body) {
        var body = null;
        try { body = typeof init.body === "string" ? JSON.parse(init.body) : null; }
        catch (e) { body = null; }
        if (body && body.type === "image" && body.params && typeof body.params.prompt === "string") {
          var promptStr = body.params.prompt;
          var tagsRaw = [];
          var seenRaw = {};
          var mm;
          TAG_RE.lastIndex = 0;
          while ((mm = TAG_RE.exec(promptStr)) !== null) {
            var nm = (mm[1] || "").trim().toLowerCase();
            if (!nm || RESERVED[nm] || seenRaw[mm[0]]) continue;
            tagsRaw.push({ raw: mm[0], name: nm });
            seenRaw[mm[0]] = 1;
          }
          if (tagsRaw.length > 0) {
            var projectId = m[1];
            var listRes = await _origFetch(
              "/api/projects/" + projectId + "/jobs",
              { headers: (init && init.headers) || {} }
            );
            if (listRes && listRes.ok) {
              var jobs = await listRes.json();
              var nameMap = {};
              for (var i = 0; i < (jobs || []).length; i++) {
                var j = jobs[i];
                var p = j.params;
                if (typeof p === "string") {
                  try { p = JSON.parse(p); } catch (e) { p = {}; }
                }
                p = p || {};
                var iname = (p.ingredient_name || "").toString().trim().toLowerCase();
                if (iname && j.media_id) nameMap[iname] = j.media_id;
              }
              var seenIds = {};
              (body.params.reference_image_ids || []).forEach(function (id) { seenIds[id] = 1; });
              var addIds = [];
              var removedTags = [];
              for (var k = 0; k < tagsRaw.length; k++) {
                var t = tagsRaw[k];
                var mid = nameMap[t.name];
                if (mid) {
                  if (!seenIds[mid]) { addIds.push(mid); seenIds[mid] = 1; }
                  removedTags.push(t.raw);
                }
              }
              if (addIds.length > 0 || removedTags.length > 0) {
                body.params.reference_image_ids = (body.params.reference_image_ids || []).concat(addIds);
                var newPrompt = promptStr;
                for (var r = 0; r < removedTags.length; r++) {
                  newPrompt = newPrompt.split(removedTags[r]).join("");
                }
                body.params.prompt = newPrompt.replace(/\s+/g, " ").trim();
                var newInit = Object.assign({}, init, { body: JSON.stringify(body) });
                console.log(
                  "[DP-PATCH] image ingredient hook: +" + addIds.length +
                  " refs, prompt limpo:", body.params.prompt
                );
                return _origFetch(input, newInit);
              }
            }
          }
        }
      }
    } catch (e) {
      console.warn("[DP-PATCH] ingredient hook erro:", e && e.message);
    }
    return _origFetch(input, init);
  };
  console.log("[DP-PATCH] ingredient tag hook installed (image type)");
})();
"""


def _patch_b_hook_const() -> str:
    """Define const com o hook como string serializada."""
    js_str = json.dumps(INGREDIENT_HOOK_BODY)
    return f"""
// {MARKER_HOOK} ─ ingredient tag hook source (injected via executeJavaScript)
const _DP_INGREDIENT_HOOK_SRC = {js_str};
"""


def _patch_b_hook_handler() -> str:
    """Registra o handler que injeta o hook no renderer assim que o DOM carrega."""
    return f"""
      // {MARKER_HOOK} ─ inject hook no renderer assim que DOM monta
      mainWindow.webContents.on("dom-ready", () => {{
        if (typeof _DP_INGREDIENT_HOOK_SRC === "string") {{
          mainWindow.webContents.executeJavaScript(_DP_INGREDIENT_HOOK_SRC).catch((e) => {{
            console.warn("[DP-PATCH] hook inject falhou:", e && e.message);
          }});
        }}
      }});
"""


# ──────────────────────────────────────────────────── helpers
def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] dp-patch: {msg}", flush=True)


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    log(f"$ {' '.join(cmd)}")
    # Windows: npx/.cmd não são .exe — precisa shell=True. Quote paths com espaço.
    if sys.platform == "win32":
        quoted = [f'"{a}"' if (" " in a and not a.startswith('"')) else a for a in cmd]
        return subprocess.run(" ".join(quoted), check=True, capture_output=True,
                              text=True, shell=True, **kw)
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)


def is_dp_running() -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq darkplanner-core.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=10,
        )
        return "darkplanner-core.exe" in (out.stdout or "")
    except Exception:
        return False


def read_version(extracted: Path) -> str:
    pkg = extracted / "package.json"
    if pkg.exists():
        try:
            return json.loads(pkg.read_text(encoding="utf-8")).get("version", "?")
        except Exception:
            pass
    return "?"


# ──────────────────────────────────────────────────── core ops
def cmd_status() -> int:
    if not APP_ASAR.exists():
        log(f"ERRO: app.asar não encontrado em {APP_ASAR}")
        return 2
    log(f"app.asar: {APP_ASAR}  size={APP_ASAR.stat().st_size:,}  sha={sha256(APP_ASAR)}")
    log(f"backup dir: {BACKUP_DIR}")
    if BACKUP_DIR.exists():
        for b in sorted(BACKUP_DIR.glob("app.asar_v*.bak"))[-5:]:
            log(f"  backup: {b.name}  ({b.stat().st_size:,} bytes)")
    # Extract pra ver se patches estão aplicados
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "extracted"
        run(["npx", "--yes", "@electron/asar", "extract", str(APP_ASAR), str(out)])
        ver = read_version(out)
        main_js = out / "out" / "main" / "index.js"
        if not main_js.exists():
            log("ERRO: out/main/index.js não está no asar.")
            return 2
        src = main_js.read_text(encoding="utf-8")
        has_token = MARKER_TOKEN in src
        has_hook = MARKER_HOOK in src
        log(f"versão DP: {ver}")
        log(f"  [{'X' if has_token else ' '}] token dump patch ({MARKER_TOKEN})")
        log(f"  [{'X' if has_hook else ' '}] ingredient hook patch ({MARKER_HOOK})")
    return 0


def _do_extract(src_asar: Path, dest_dir: Path) -> Path:
    extracted = dest_dir / "extracted"
    if extracted.exists():
        shutil.rmtree(extracted)
    run(["npx", "--yes", "@electron/asar", "extract", str(src_asar), str(extracted)])
    return extracted


def _do_pack(src_dir: Path, dest_asar: Path) -> None:
    if dest_asar.exists():
        dest_asar.unlink()
    run(["npx", "--yes", "@electron/asar", "pack", str(src_dir), str(dest_asar)])


def _apply_patches(main_js_path: Path) -> tuple[bool, bool]:
    """Aplica os 2 patches in-place no main.js. Retorna (token_applied, hook_applied).
    Idempotente: se o marker já existe, skipa essa parte.
    """
    src = main_js_path.read_text(encoding="utf-8")
    token_applied = False
    hook_applied = False

    # ───── Patch A: token dump
    if MARKER_TOKEN in src:
        log("  patch A já aplicado (skip)")
    else:
        if ANCHOR_TOKEN not in src:
            raise RuntimeError(
                f"Anchor do patch A não encontrado no main.js: {ANCHOR_TOKEN!r}\n"
                "O DP atualizou o código — preciso atualizar ANCHOR_TOKEN no dp_patch.py."
            )
        snippet = _patch_a_tokendump()
        src = src.replace(ANCHOR_TOKEN, ANCHOR_TOKEN + snippet, 1)
        token_applied = True
        log("  patch A (token dump) aplicado")

    # ───── Patch B: ingredient hook
    if MARKER_HOOK in src:
        log("  patch B já aplicado (skip)")
    else:
        if ANCHOR_HOOK_BEFORE not in src:
            raise RuntimeError(
                f"Anchor do patch B (const) não encontrado: {ANCHOR_HOOK_BEFORE!r}"
            )
        if ANCHOR_HOOK_HANDLER not in src:
            raise RuntimeError(
                f"Anchor do patch B (handler) não encontrado: {ANCHOR_HOOK_HANDLER!r}"
            )
        # Const fica ANTES de "let mainWindow = null;"
        src = src.replace(
            ANCHOR_HOOK_BEFORE,
            _patch_b_hook_const() + ANCHOR_HOOK_BEFORE,
            1,
        )
        # Handler fica DEPOIS de "mainWindow.loadURL(apiUrlReady);"
        src = src.replace(
            ANCHOR_HOOK_HANDLER,
            ANCHOR_HOOK_HANDLER + _patch_b_hook_handler(),
            1,
        )
        hook_applied = True
        log("  patch B (ingredient hook) aplicado")

    main_js_path.write_text(src, encoding="utf-8")
    return token_applied, hook_applied


def cmd_apply() -> int:
    if not APP_ASAR.exists():
        log(f"ERRO: app.asar não encontrado em {APP_ASAR}")
        return 2
    if is_dp_running():
        log("AVISO: Dark Planner está rodando. Feche o app (tray também) e re-execute.")
        return 3

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_DUMP_DIR.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        extracted = _do_extract(APP_ASAR, td_path)
        ver = read_version(extracted)
        log(f"DP versão detectada: {ver}")

        # Backup ANTES de modificar (uma por versão)
        backup_name = f"app.asar_v{ver}_pre_patch.bak"
        backup_path = BACKUP_DIR / backup_name
        if not backup_path.exists():
            shutil.copy2(APP_ASAR, backup_path)
            log(f"backup criado: {backup_path}")
        else:
            log(f"backup já existe (skip): {backup_path}")

        # Aplica patches
        main_js = extracted / "out" / "main" / "index.js"
        try:
            token_applied, hook_applied = _apply_patches(main_js)
        except RuntimeError as e:
            log(f"ERRO: {e}")
            return 4

        if not token_applied and not hook_applied:
            log("OK — nada a fazer (já estava patchado).")
            return 0

        # Re-pack
        new_asar = td_path / "app.asar.new"
        _do_pack(extracted, new_asar)
        log(f"novo asar: {new_asar.stat().st_size:,} bytes  sha={sha256(new_asar)}")

        # Swap atômico
        shutil.copy2(new_asar, APP_ASAR)
        log(f"swap OK -> {APP_ASAR}")

    log("")
    log("[OK] PATCH APLICADO.")
    log("Próximos passos:")
    log("  1) Abre o Dark Planner Desktop.")
    log("  2) Cria/abre um projeto, sobe um ingrediente (ex: nome 'goleiro').")
    log("  3) Na seção IMAGEM, escreve um prompt com [goleiro] e clica em Gerar.")
    log(f"  4) O dp_token.txt vai estar fresco em {TOKEN_DUMP_DIR}")
    return 0


def cmd_revert() -> int:
    if not APP_ASAR.exists():
        log(f"ERRO: app.asar não encontrado em {APP_ASAR}")
        return 2
    if is_dp_running():
        log("AVISO: Dark Planner está rodando. Feche o app e re-execute.")
        return 3
    if not BACKUP_DIR.exists():
        log(f"ERRO: backup dir não existe ({BACKUP_DIR})")
        return 5
    backups = sorted(BACKUP_DIR.glob("app.asar_v*.bak"))
    if not backups:
        log("ERRO: nenhum backup disponível.")
        return 5
    chosen = backups[-1]  # mais recente
    log(f"restaurando: {chosen}")
    shutil.copy2(chosen, APP_ASAR)
    log(f"OK — app.asar restaurado de {chosen.name}")
    return 0


def cmd_reapply() -> int:
    rc = cmd_revert()
    if rc != 0 and rc != 5:
        return rc
    return cmd_apply()


# ──────────────────────────────────────────────────── main
def main() -> int:
    ap = argparse.ArgumentParser(description="Patcher do Dark Planner Desktop.")
    ap.add_argument("cmd", choices=["status", "apply", "revert", "reapply"])
    args = ap.parse_args()
    try:
        return {
            "status": cmd_status,
            "apply": cmd_apply,
            "revert": cmd_revert,
            "reapply": cmd_reapply,
        }[args.cmd]()
    except subprocess.CalledProcessError as e:
        log(f"ERRO subprocess: cmd={e.cmd}  rc={e.returncode}")
        if e.stdout:
            log(f"stdout: {e.stdout[:500]}")
        if e.stderr:
            log(f"stderr: {e.stderr[:500]}")
        return 10
    except Exception as e:
        log(f"ERRO inesperado: {e}")
        import traceback
        traceback.print_exc()
        return 11


if __name__ == "__main__":
    sys.exit(main())
