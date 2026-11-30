from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

try:
    from .schemas import VideoSpec, load_spec
except ImportError:  # pragma: no cover
    from auto_channel.schemas import VideoSpec, load_spec


def _norm(value: str) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _timed_duration_s(spec: VideoSpec) -> float:
    total_ms = 0
    for beat in spec.beats:
        if beat.start_ms is None or beat.end_ms is None:
            continue
        try:
            total_ms += max(0, int(beat.end_ms) - int(beat.start_ms))
        except (TypeError, ValueError):
            continue
    return round(total_ms / 1000, 1)


def _prompt_groups(spec: VideoSpec) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    groups: dict[str, dict[str, Any]] = {}
    for beat in spec.beats:
        if beat.clip_ref is not None or beat.kind not in ("still", "flow"):
            continue
        key = _norm(beat.image_prompt)
        if not key:
            continue
        group = groups.setdefault(key, {
            "prompt": beat.image_prompt,
            "orders": [],
            "count": 0,
        })
        group["orders"].append(beat.order)
        group["count"] += 1
    duplicates = [
        {"prompt": group["prompt"], "orders": group["orders"], "count": group["count"]}
        for group in groups.values()
        if group["count"] > 1
    ]
    duplicates.sort(key=lambda item: (-int(item["count"]), item["orders"][0]))
    return groups, duplicates


def _image_budget(spec: VideoSpec, image_budget: int | None = None) -> int:
    if image_budget is not None:
        return max(1, int(image_budget))
    dur = int(spec.target_duration_seconds or 0)
    if dur > 0:
        return max(1, dur // 18)
    return 0


def _contar_por_fonte(reais: list) -> dict[str, int]:
    """So conta quem resolveu de verdade (kind=='real' com image_file) -- um beat
    degradado nao tem fonte que preste pra contar aqui, mesmo estando em `reais`."""
    contagem: dict[str, int] = {}
    for b in reais:
        if b.kind == "real" and b.image_file and b.real_fonte:
            contagem[b.real_fonte] = contagem.get(b.real_fonte, 0) + 1
    return contagem


def audit_spec(spec: VideoSpec, *, image_budget: int | None = None,
               real_stats: dict[str, Any] | None = None) -> dict[str, Any]:
    """Summarize the true visual generation cost of an already planned spec.

    `clip_ref` beats reuse media in the editor, so they must not count as new
    Nano Banana, Veo or stock work.
    """
    total = len(spec.beats)
    clip_ref_beats = [beat for beat in spec.beats if beat.clip_ref is not None]
    new_beats = [beat for beat in spec.beats if beat.clip_ref is None]
    prompt_groups, duplicate_prompt_groups = _prompt_groups(spec)
    orders = {beat.order for beat in spec.beats}
    missing_refs = [
        {"order": beat.order, "clip_ref": beat.clip_ref}
        for beat in clip_ref_beats
        if beat.clip_ref not in orders
    ]
    forward_refs = [
        {"order": beat.order, "clip_ref": beat.clip_ref}
        for beat in clip_ref_beats
        if beat.clip_ref in orders and int(beat.clip_ref) >= beat.order
    ]
    stock_queries = {
        _norm(query)
        for beat in new_beats
        if beat.kind == "stock"
        for query in beat.broll_queries
        if _norm(query)
    }
    new_stock = sum(1 for beat in new_beats if beat.kind == "stock")
    new_still = sum(1 for beat in new_beats if beat.kind == "still")
    new_flow = sum(1 for beat in new_beats if beat.kind == "flow")
    budget = _image_budget(spec, image_budget)
    estimated_images = len(prompt_groups)
    over_by = max(0, estimated_images - budget) if budget else 0
    # kind=="real": tentou e resolveu (kind ainda "real"). real_degradado=True:
    # tentou e falhou -- resolve_real ja rebaixou o kind pra "still", entao SO a
    # marca no beat prova que ele um dia foi "real". clip_ref fica de fora (herda
    # midia de outro beat, nao tem procedencia propria pra reportar aqui).
    reais = [b for b in new_beats if b.kind == "real" or getattr(b, "real_degradado", False)]
    return {
        "title": spec.title,
        "format": spec.format,
        "target_duration_seconds": spec.target_duration_seconds,
        "timed_duration_seconds": _timed_duration_s(spec),
        "total_shots": total,
        "clip_refs": len(clip_ref_beats),
        "clip_ref_ratio": round(len(clip_ref_beats) / total, 3) if total else 0,
        "generation_beats": len(new_beats),
        "new_stock_beats": new_stock,
        "new_still_beats": new_still,
        "new_flow_beats": new_flow,
        "unique_image_prompts": estimated_images,
        "unique_stock_queries": len(stock_queries),
        "estimated_nano_banana_images": estimated_images,
        "estimated_veo_clips": new_flow,
        "estimated_stock_searches": new_stock,
        "image_budget": budget,
        "image_budget_status": "over" if over_by else "ok",
        "image_budget_over_by": over_by,
        "duplicate_image_prompt_groups": duplicate_prompt_groups,
        "missing_clip_refs": missing_refs,
        "forward_clip_refs": forward_refs,
        # Funcao PURA do spec, sem ler nada de fora: cada beat carrega a propria
        # procedencia (real_fonte/real_url_origem/real_licenca/real_degradado,
        # gravados por resolve_real). `reais` junta quem resolveu (kind=="real")
        # com quem tentou e falhou (real_degradado=True, kind ja virou "still") --
        # a marca e o que sobrevive a degradacao destruir a evidencia de kind.
        # Nao ha preservacao entre execucoes: 4 rodadas provaram que nenhuma regra
        # bastava, porque a informacao que faltava nao estava no spec. Agora esta.
        "real_beats": len(reais),
        "real_resolvidos": sum(1 for b in reais if b.kind == "real" and b.image_file),
        "real_degradados": sum(1 for b in reais if getattr(b, "real_degradado", False)),
        "real_do_banco": sum(1 for b in reais if b.real_fonte == "banco"),
        "real_por_fonte": _contar_por_fonte(reais),
        # `descartados` NAO tem beat onde morar: conta imagens CANDIDATAS jogadas
        # fora na conferencia, nao beats -- um beat pode gerar varios descartes
        # antes de resolver ou de esgotar a cascata. Por isso e do RUN (o que
        # `resolve_real` apurou agora), nunca do spec, e o nome da chave diz isso.
        "real_descartados_neste_run": int((real_stats or {}).get("descartados") or 0),
    }


def _plural(n: int, singular: str, plural: str) -> str:
    return singular if n == 1 else plural


def format_audit(audit: dict[str, Any]) -> str:
    pct = round(float(audit.get("clip_ref_ratio") or 0) * 100, 1)
    dupes = list(audit.get("duplicate_image_prompt_groups") or [])
    lines = [
        "Auditoria visual",
        f"Titulo: {audit.get('title') or '(sem titulo)'}",
        f"Cenas totais: {audit.get('total_shots', 0)}",
        f"Reuso por clip_ref: {audit.get('clip_refs', 0)} ({pct}%)",
        f"Mídia nova: {audit.get('generation_beats', 0)} cenas",
        (
            "Mix novo: "
            f"{audit.get('new_flow_beats', 0)} flow + "
            f"{audit.get('new_still_beats', 0)} still + "
            f"{audit.get('new_stock_beats', 0)} stock"
        ),
        f"Nano Banana estimado: {audit.get('estimated_nano_banana_images', 0)} imagens",
        (
            "Orcamento de imagens: "
            f"{'acima' if audit.get('image_budget_status') == 'over' else 'ok'} "
            f"({audit.get('estimated_nano_banana_images', 0)}/{audit.get('image_budget', 0)}, "
            f"+{audit.get('image_budget_over_by', 0)})"
        ),
        f"Veo estimado: {audit.get('estimated_veo_clips', 0)} clipes",
        f"Buscas stock estimadas: {audit.get('estimated_stock_searches', 0)} cenas",
        (
            "Duplicações exatas de prompt: "
            f"{len(dupes)} {_plural(len(dupes), 'grupo', 'grupos')}"
        ),
    ]
    missing = list(audit.get("missing_clip_refs") or [])
    forward = list(audit.get("forward_clip_refs") or [])
    if missing:
        lines.append(f"Atenção: {len(missing)} clip_ref aponta para cena inexistente.")
    if forward:
        lines.append(f"Atenção: {len(forward)} clip_ref aponta para a mesma cena ou para frente.")
    if dupes:
        top = dupes[0]
        orders = ", ".join(str(order) for order in top.get("orders", [])[:8])
        lines.append(f"Maior prompt repetido: cenas {orders}")
    if audit.get("real_beats"):
        fontes = ", ".join(f"{k} {v}" for k, v in (audit.get("real_por_fonte") or {}).items())
        lines.append(
            f"Foto real: {audit.get('real_resolvidos', 0)}/{audit.get('real_beats', 0)} "
            f"resolvidas ({fontes or 'nenhuma fonte'}); "
            f"{audit.get('real_do_banco', 0)} do banco; "
            f"{audit.get('real_degradados', 0)} degradaram pro Flow; "
            f"{audit.get('real_descartados_neste_run', 0)} descartadas na conferencia (neste run)"
        )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audita o custo visual de um spec.json sem chamar IA, DP, TTS ou bancos de mídia."
    )
    parser.add_argument("spec", type=Path, help="caminho para spec.json")
    parser.add_argument("--json", action="store_true", help="imprime JSON em vez do resumo humano")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    spec = load_spec(args.spec)
    audit = audit_spec(spec)
    if args.json:
        print(json.dumps(audit, ensure_ascii=False, indent=2))
    else:
        print(format_audit(audit))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
