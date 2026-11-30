"""CLI thin wrapper around `job_queue.enqueue` for `auto_channel`.

Usage:
    python -m auto_channel.enqueue --channel <slug> --script-file <path> \
        [--priority N] [--args "--no-overlays --gate-images"] [--jobs-dir <path>]

Prints the new `job_id` (and the path of the created JSON) to stdout for
scriptability. Exit code 0 on success, 1 on validation/IO error.
"""

from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

from . import job_queue
from .env_loader import ensure_env_loaded

ensure_env_loaded()


def _repo_root() -> Path:
    # auto_channel/<this file>.py  -->  parent of auto_channel/
    return Path(__file__).resolve().parent.parent


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m auto_channel.enqueue",
        description=(
            "Enfileira um job de geracao de video do auto_channel. "
            "O job vai pra jobs/pending/ e e capturado por um worker."
        ),
    )
    p.add_argument(
        "--channel",
        required=True,
        help="Slug do canal (deve existir como channels/<slug>.json).",
    )
    # --script-file OU --title (mutuamente exclusivos). Exatamente 1 e obrigatorio.
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--script-file",
        type=Path,
        help="Caminho absoluto pro roteiro .txt (modo: roteiro pronto).",
    )
    src.add_argument(
        "--title",
        type=str,
        help="Titulo do video. Aciona o Roteirista IA do run.py (modo: gerar via IA).",
    )
    p.add_argument(
        "--priority",
        type=int,
        default=0,
        help="Prioridade do job (maior = mais urgente). Default: 0.",
    )
    p.add_argument(
        "--args",
        type=str,
        default="",
        help=(
            "Argumentos extras pra run.py, como string shell-quotada. "
            'Ex.: --args "--no-overlays --gate-images"'
        ),
    )
    p.add_argument(
        "--jobs-dir",
        type=Path,
        default=None,
        help="Override do diretorio de jobs (default: auto_channel/jobs/).",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    # Valida que o canal existe (channels/<slug>.json) no repo root.
    channel_json = _repo_root() / "auto_channel" / "channels" / f"{args.channel}.json"
    if not channel_json.is_file():
        print(
            f"ERRO: canal '{args.channel}' nao encontrado em {channel_json}",
            file=sys.stderr,
        )
        return 1

    extra_args: list[str] = shlex.split(args.args) if args.args else []

    # Modo 1: --script-file (roteiro pronto).
    # Modo 2: --title (gerar via IA — adiciona --title nos args do run.py).
    if args.script_file:
        script_file_arg: Path = args.script_file.expanduser().resolve()
        if not script_file_arg.is_file():
            print(
                f"ERRO: --script-file nao encontrado: {script_file_arg}",
                file=sys.stderr,
            )
            return 1
        script_file_str = str(script_file_arg)
    else:
        # Modo titulo: passa o titulo via --title no args do run.py.
        # job_queue.script_file fica vazio (worker.py ignora se vazio).
        script_file_str = ""
        if "--title" not in extra_args:
            extra_args = ["--title", args.title, *extra_args]

    try:
        job_id = job_queue.enqueue(
            channel=args.channel,
            script_file=script_file_str,
            priority=args.priority,
            args=extra_args,
            jobs_dir=args.jobs_dir,
        )
    except Exception as exc:  # noqa: BLE001 - CLI surface
        print(f"ERRO: falha ao enfileirar job: {exc}", file=sys.stderr)
        return 1

    # Path do JSON em pending/ (pra inspecao manual / debug).
    try:
        jobs_dir = args.jobs_dir or (Path(__file__).resolve().parent / "jobs")
        pending_dir = Path(jobs_dir) / "pending"
        # Nome do arquivo pode ter prefixo de prioridade -> faz match por job_id.
        match = next(
            (p for p in pending_dir.glob(f"*{job_id}.json")),
            None,
        )
        path_str = str(match) if match else f"{pending_dir}/<{job_id}>.json"
    except Exception:  # noqa: BLE001 - resolution-only
        path_str = "<unknown>"

    print(job_id)
    print(f"json={path_str}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
