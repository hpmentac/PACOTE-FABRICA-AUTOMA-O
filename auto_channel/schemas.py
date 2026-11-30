from __future__ import annotations

import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- constants

ASPECT_SIZES: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
}
ASPECT_CHOICES = tuple(ASPECT_SIZES.keys())

# Narrative beat taxonomy for the Fatos Mecânicos / educational-explainer DNA.
BEAT_TYPES = (
    "cold_open",     # cinematic 2nd-person scene ("Você está ... às 2 da manhã")
    "hook",          # contrarian reframe of an obvious assumption
    "soft_cta",      # early like/subscribe with the weekly promise
    "premise",       # the question/promise that structures the video
    "development",   # the mechanism explained in parts
    "climax",        # synthesis ("é um sistema, cada parte depende da outra")
    "outro",         # callback + signature line + thanks
)

# Where each beat's visual comes from.
BROLL_KINDS = (
    "stock",    # Pexels/Pixabay real footage (MVP)
    "flow",     # generated image -> Veo video (real motion)
    "still",    # generated image -> Ken Burns no editor (zoom/pan, sem Veo, barato)
    "real",     # FOTO REAL buscada na web (Wikimedia/Getty/Yandex) -> Ken Burns.
                # Degrada para "still" quando a busca nao acha: por isso um beat
                # "real" carrega TAMBEM image_prompt, que e o plano B do Flow.
)
# NB: motion-graphics NÃO são mais um "kind" de beat (tela cheia). Agora são OVERLAYS
# sincronizados sobre o footage -> ver `Overlay` / `spec.overlays` / OVERLAY_COMPOSITIONS.

# Tipos de assunto que um beat kind=="real" pode buscar. Descreve o Beat, nao o
# planejador -- por isso mora aqui, ao lado do BROLL_KINDS, e nao no
# visual_director.py (onde nasceu, na Tarefa 13, so porque foi la que a
# feature comecou). visual_director.py importa daqui; so a leitura de CONFIG
# (_real_kinds()) fica la, porque config nao e assunto do schema.
REAL_KINDS = ("pessoa", "lugar", "evento", "objeto")
# pessoa fica FORA do default: publicar o rosto errado e irreversivel e atinge
# terceiro; nao buscar custa uma imagem gerada, que e o comportamento de hoje.
REAL_KINDS_PADRAO = ["lugar", "evento", "objeto"]

# O prompt do visual director e majoritariamente em ingles -- o modelo deriva
# pro vocabulario do resto do texto e escreve "object" em vez de "objeto". Nao
# e o modelo desobedecendo, e ele sendo consistente com o que recebeu. Mapa
# pequeno e explicito (nao regex, nao heuristica), aplicado nas DUAS portas de
# entrada de um Beat: visual_director._items_to_beats (plano fresco do
# modelo) e Beat.from_dict logo abaixo (spec.json recarregado -- ex.:
# --from-spec/retomada).
SINONIMOS_REAL_KIND = {
    "person": "pessoa", "people": "pessoa",
    "place": "lugar", "location": "lugar",
    "event": "evento",
    "object": "objeto", "item": "objeto",
}

# Como o PLANO (shot) se move — o montador SEMPRE aplica algum (anti-estático/anti-loop).
MOTIONS = (
    "push_in",    # zoom-in lento (default cinematográfico)
    "pan",        # deslocamento lateral lento
    "ken_burns",  # zoom + pan (ideal p/ imagem still)
    "slowmo",     # desacelera o clipe p/ preencher um plano mais longo
    "hold",       # quase parado, com leve drift (raro)
)
# Papel editorial do plano — guia o RITMO (emphasis tende a ser curto; establish, mais longo).
SHOT_ROLES = ("establish", "detail", "emphasis")


class SpecValidationError(ValueError):
    """Raised when a VideoSpec cannot be safely executed."""


def slugify(value: str, fallback: str = "item") -> str:
    value = unicodedata.normalize("NFKD", value or "")
    value = value.encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^a-zA-Z0-9]+", "_", value).strip("_").lower()
    return value or fallback


# ---------------------------------------------------------------- dataclasses

@dataclass
class Beat:
    order: int
    beat_type: str
    text: str
    broll_queries: list[str]
    kind: str = "stock"
    image_prompt: str = ""   # Flow: prompt da imagem (Nano Banana), usado quando kind=="flow"
    video_prompt: str = ""   # Flow: prompt do movimento (Veo), usado quando kind=="flow"
    real_query: str = ""     # kind=="real": o que procurar ("Getulio Vargas 1930")
    real_kind: str = ""      # kind=="real": pessoa | lugar | evento | objeto
    # Procedencia da foto real, gravada por resolve_real() -- exigencia da spec de
    # desenho ("cada imagem guarda fonte + url_origem + licenca, entao uma imagem
    # especifica pode ser localizada e trocada se um dia chegar uma reclamacao").
    # Tambem e o sinal que faz audit_spec() ser funcao pura do spec: sem isto, um
    # beat degradado fica indistinguivel de um "still" nativo, e o audit teria que
    # adivinhar historia lendo arquivo de execucao anterior (a preservacao que a
    # Tarefa 7 tentou 4 vezes e nunca fechou).
    real_fonte: str = ""        # "wikimedia" | "getty" | "yandex" | "banco"
    real_url_origem: str = ""   # a pagina de origem -- o que permite reagir a um claim
    real_licenca: str = ""      # "Public domain" | "CC BY-SA 4.0" | "desconhecida"
    real_degradado: bool = False  # era "real", a busca nao achou, virou "still"
    # Higienizacao opt-in de marca d'agua. A foto de origem nunca e sobrescrita:
    # estes campos guardam a trilha que permite comparar, retomar e desfazer.
    # Tri-state: None=nunca analisada, False=analisada sem marca, True=marca.
    # Bool puro faria um run retomado perguntar de novo sobre TODA foto limpa.
    watermark_detected: bool | None = None
    watermark_cleaned: bool = False
    watermark_original_file: str | None = None
    watermark_cleanup_job_id: str | None = None
    watermark_cleanup_model: str | None = None
    graphic: dict[str, Any] | None = None  # kind=="graphic": {"composition","props"} p/ Remotion
    # filled by the automation, not by Claude:
    start_ms: int | None = None
    end_ms: int | None = None
    clip_file: str | None = None
    image_file: str | None = None   # Flow: imagem intermediária (âncora do i2v)
    image_job_id: str | None = None  # Flow: job_id da imagem no DP (ref do i2v); persistido p/ evitar re-submit no resume/gate
    image_model: str | None = None  # Flow: modelo DP que realmente gerou a imagem (pode ser fallback)
    flow_account_id: str | None = None  # Flow: conta/lane do DP onde a imagem foi gerada; o video i2v TEM que rodar nela (ref e por-conta). Persistido p/ resume estavel.
    extra_clips: list[str] = field(default_factory=list)  # stock: clipes adicionais p/ o editor cortar dentro do beat
    # Shot (Editor-IA): como o plano se move + papel editorial + rastreabilidade + reuso de clipe.
    motion: str = "push_in"          # ver MOTIONS — o montador SEMPRE aplica algum (anti-estático)
    role: str = "detail"             # ver SHOT_ROLES — guia o ritmo
    narration_span: str = ""         # palavras exatas faladas neste plano (rastreabilidade/sync)
    anchor_phrase: str = ""           # trecho literal da fala que ancora o corte; independe da fonte
    clip_ref: int | None = None      # reusa o clip_file do shot cujo order == clip_ref (gera 1x)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Beat":
        queries = data.get("broll_queries") or []
        if not isinstance(queries, list):
            queries = [str(queries)]
        motion = str(data.get("motion") or "push_in").strip()
        if motion not in MOTIONS:
            motion = "push_in"
        role = str(data.get("role") or "detail").strip()
        if role not in SHOT_ROLES:
            role = "detail"
        try:
            clip_ref = int(data["clip_ref"]) if data.get("clip_ref") not in (None, "") else None
        except (TypeError, ValueError):
            clip_ref = None
        watermark_detected_raw = data.get("watermark_detected")
        watermark_detected = (
            None if watermark_detected_raw is None else bool(watermark_detected_raw)
        )

        kind = str(data.get("kind") or "stock").strip()
        real_query = str(data.get("real_query") or "").strip()
        # .lower() na FRONTEIRA de leitura: real_kind vira chave do banco
        # compartilhado (bank_key(aspect=kind)), que nao normaliza esse campo.
        # spec.json editado a mao ou vindo de fora com "Pessoa" abriria um
        # segundo balde no cache, em silencio.
        bruto = str(data.get("real_kind") or "").strip().lower()
        # SINONIMOS_REAL_KIND: mesma normalizacao de visual_director._items_to_beats
        # -- um spec.json pode ter sido escrito com o rotulo em ingles (o prompt
        # do visual director e majoritariamente em ingles e o modelo deriva pro
        # vocabulario do resto do texto).
        real_kind = SINONIMOS_REAL_KIND.get(bruto, bruto)
        image_file = (str(data["image_file"]).strip() if data.get("image_file") else None)
        # SEM guarda de truthy em `real_kind`: um campo AUSENTE vira "" apos o
        # .strip().lower() acima, e "" tambem nunca esta em REAL_KINDS -- tem
        # que cair no MESMO tratamento de "presente mas desconhecido" (achado
        # da revisao: a guarda `and real_kind` fazia o campo ausente escapar
        # do rebaixamento em silencio, reabrindo a confusao vocabulario-vs-
        # conteudo que este mecanismo existe pra fechar).
        if kind == "real" and real_kind not in REAL_KINDS:
            if image_file:
                # Beat JA RESOLVIDO: uma foto real ja foi baixada e confirmada
                # num run anterior (image_file existe). Rebaixar pra still AQUI
                # seria DESTRUTIVO -- perderia a foto real ja resolvida so
                # porque o ROTULO historico nao bate com o vocabulario de hoje
                # (ou nem existe). Nem precisa: _beats_reais() (resolve.py) ja
                # exclui beat com image_file existente do proprio filtro,
                # entao este beat nunca ia bater no portao de tipo de
                # qualquer jeito. Mantem kind="real" -- a normalizacao do
                # rotulo (linha acima) ja e o que da pra fazer sem apagar
                # trabalho feito. Diferente do caso NAO resolvido logo abaixo,
                # de proposito: os dois pedem tratamento diferente porque um
                # tem algo real a perder e o outro nao tem nada ainda.
                pass
            else:
                # Ainda NAO resolvido (sem image_file): mesmo tratamento do
                # planejamento (visual_director._items_to_beats) -- um beat
                # "real" sem tipo reconhecido (ausente OU desconhecido) e
                # MALFORMADO e nasce still, nao "real" pra ser recusado sem
                # explicacao la na frente em resolve.py (que confundiria
                # degradados: pareceria "nao achei foto" quando foi "tipo no
                # vocabulario errado ou nem declarado").
                kind = "still"
                real_query = ""
                real_kind = ""

        return cls(
            order=int(data.get("order") or 0),
            beat_type=str(data.get("beat_type") or "development").strip(),
            text=str(data.get("text") or "").strip(),
            broll_queries=[str(q).strip() for q in queries if str(q).strip()],
            kind=kind,
            image_prompt=str(data.get("image_prompt") or "").strip(),
            video_prompt=str(data.get("video_prompt") or "").strip(),
            real_query=real_query,
            real_kind=real_kind,
            real_fonte=str(data.get("real_fonte") or "").strip(),
            real_url_origem=str(data.get("real_url_origem") or "").strip(),
            real_licenca=str(data.get("real_licenca") or "").strip(),
            real_degradado=bool(data.get("real_degradado", False)),
            watermark_detected=watermark_detected,
            watermark_cleaned=bool(data.get("watermark_cleaned", False)),
            watermark_original_file=(
                str(data["watermark_original_file"]).strip()
                if data.get("watermark_original_file") else None
            ),
            watermark_cleanup_job_id=(
                str(data["watermark_cleanup_job_id"]).strip()
                if data.get("watermark_cleanup_job_id") else None
            ),
            watermark_cleanup_model=(
                str(data["watermark_cleanup_model"]).strip()
                if data.get("watermark_cleanup_model") else None
            ),
            graphic=(data.get("graphic") if isinstance(data.get("graphic"), dict) else None),
            start_ms=data.get("start_ms"),
            end_ms=data.get("end_ms"),
            clip_file=(str(data["clip_file"]).strip() if data.get("clip_file") else None),
            image_file=image_file,
            image_job_id=(str(data["image_job_id"]).strip() if data.get("image_job_id") else None),
            image_model=(str(data["image_model"]).strip() if data.get("image_model") else None),
            flow_account_id=(str(data["flow_account_id"]).strip() if data.get("flow_account_id") else None),
            extra_clips=[str(c).strip() for c in (data.get("extra_clips") or []) if str(c).strip()],
            motion=motion,
            role=role,
            narration_span=str(data.get("narration_span") or "").strip(),
            anchor_phrase=str(data.get("anchor_phrase") or "").strip(),
            clip_ref=clip_ref,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "order": self.order,
            "beat_type": self.beat_type,
            "text": self.text,
            "broll_queries": self.broll_queries,
            "kind": self.kind,
            "image_prompt": self.image_prompt,
            "video_prompt": self.video_prompt,
            "real_query": self.real_query,
            "real_kind": self.real_kind,
            "real_fonte": self.real_fonte,
            "real_url_origem": self.real_url_origem,
            "real_licenca": self.real_licenca,
            "real_degradado": self.real_degradado,
            "watermark_detected": self.watermark_detected,
            "watermark_cleaned": self.watermark_cleaned,
            "watermark_original_file": self.watermark_original_file,
            "watermark_cleanup_job_id": self.watermark_cleanup_job_id,
            "watermark_cleanup_model": self.watermark_cleanup_model,
            "graphic": self.graphic,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "clip_file": self.clip_file,
            "image_file": self.image_file,
            "image_job_id": self.image_job_id,
            "image_model": self.image_model,
            "flow_account_id": self.flow_account_id,
            "extra_clips": self.extra_clips,
            "motion": self.motion,
            "role": self.role,
            "narration_span": self.narration_span,
            "anchor_phrase": self.anchor_phrase,
            "clip_ref": self.clip_ref,
        }


# Composições de OVERLAY (Remotion, fundo transparente) compostas SOBRE o footage,
# ancoradas a uma frase da narração (sincronizadas). Substituem o antigo "graphic" beat.
OVERLAY_COMPOSITIONS = ("StatOverlay", "CompareOverlay", "ProcessOverlay", "LowerThird", "TitleOverlay", "PeriodCard")


@dataclass
class Overlay:
    trigger_phrase: str               # trecho VERBATIM da narração onde o overlay entra
    composition: str                  # uma de OVERLAY_COMPOSITIONS
    props: dict[str, Any] = field(default_factory=dict)
    duration_s: float = 4.0           # quanto tempo fica na tela
    # filled by the automation (sync + render):
    start_ms: int | None = None
    end_ms: int | None = None
    clip_file: str | None = None      # overlay alpha (.mov) renderizado

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Overlay":
        return cls(
            trigger_phrase=str(data.get("trigger_phrase") or "").strip(),
            composition=str(data.get("composition") or "").strip(),
            props=dict(data.get("props") or {}),
            duration_s=float(data.get("duration_s") or 4.0),
            start_ms=data.get("start_ms"),
            end_ms=data.get("end_ms"),
            clip_file=(str(data["clip_file"]).strip() if data.get("clip_file") else None),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "trigger_phrase": self.trigger_phrase,
            "composition": self.composition,
            "props": self.props,
            "duration_s": self.duration_s,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "clip_file": self.clip_file,
        }


@dataclass
class VisualEntity:
    """Descrição CANÔNICA fixa de um sujeito/locação/objeto recorrente, criada pelo
    planejador visual (visual_planner.py). Reutilizada IDÊNTICA em todo image_prompt
    que usa a entidade — é o mecanismo de consistência visual entre cenas geradas
    ('IA não tem memória entre prompts; sempre repita a descrição'). Futuro: gerar 1
    imagem-referência por entidade e reusar como âncora i2v."""
    eid: str                   # tag, ex.: "caminhao_heroi"
    etype: str = "subject"     # subject | location | object
    description: str = ""      # descrição canônica (inglês, no estilo do canal)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VisualEntity":
        return cls(
            eid=str(data.get("id") or data.get("eid") or "").strip(),
            etype=str(data.get("type") or data.get("etype") or "subject").strip(),
            description=str(data.get("description") or "").strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.eid, "type": self.etype, "description": self.description}


@dataclass
class VideoSpec:
    title: str
    format: str
    niche: str
    sub_niche: str
    target_duration_seconds: int
    beats: list[Beat] = field(default_factory=list)
    overlays: list[Overlay] = field(default_factory=list)  # gráficos sincronizados sobre o footage
    visual_entities: list[VisualEntity] = field(default_factory=list)  # biblioteca de consistência (planejador visual)
    # filled by the automation:
    audio_file: str | None = None
    srt_file: str | None = None
    ass_file: str | None = None          # legacy (Talkify ASS); unused with Dark Planner
    srt_veo_file: str | None = None      # "SRT VEO" (8s blocks) for phase-2 generated scenes
    final_output: str = "video.mp4"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VideoSpec":
        beats = [
            Beat.from_dict(b)
            for b in data.get("beats", [])
            if isinstance(b, dict)
        ]
        overlays = [
            Overlay.from_dict(o)
            for o in data.get("overlays", [])
            if isinstance(o, dict)
        ]
        entities = [
            VisualEntity.from_dict(e)
            for e in data.get("visual_entities", [])
            if isinstance(e, dict)
        ]
        return cls(
            title=str(data.get("title") or "").strip(),
            format=str(data.get("format") or "16:9").strip(),
            niche=str(data.get("niche") or "").strip(),
            sub_niche=str(data.get("sub_niche") or "").strip(),
            target_duration_seconds=int(data.get("target_duration_seconds") or 0),
            beats=beats,
            overlays=overlays,
            visual_entities=entities,
            audio_file=(str(data["audio_file"]).strip() if data.get("audio_file") else None),
            srt_file=(str(data["srt_file"]).strip() if data.get("srt_file") else None),
            ass_file=(str(data["ass_file"]).strip() if data.get("ass_file") else None),
            srt_veo_file=(str(data["srt_veo_file"]).strip() if data.get("srt_veo_file") else None),
            final_output=str(data.get("final_output") or "video.mp4").strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "format": self.format,
            "niche": self.niche,
            "sub_niche": self.sub_niche,
            "target_duration_seconds": self.target_duration_seconds,
            "word_count": self.word_count,
            "beats": [b.to_dict() for b in self.beats],
            "overlays": [o.to_dict() for o in self.overlays],
            "visual_entities": [e.to_dict() for e in self.visual_entities],
            "audio_file": self.audio_file,
            "srt_file": self.srt_file,
            "ass_file": self.ass_file,
            "srt_veo_file": self.srt_veo_file,
            "final_output": self.final_output,
        }

    @property
    def script_text(self) -> str:
        """The full narration text fed to the TTS provider (Dark Planner), beats in order."""
        return "\n\n".join(b.text for b in sorted(self.beats, key=lambda b: b.order) if b.text)

    @property
    def word_count(self) -> int:
        return len(self.script_text.split())

    def repair(self) -> None:
        # Re-number beats sequentially from 1, keeping given order.
        for index, beat in enumerate(sorted(self.beats, key=lambda b: b.order), 1):
            beat.order = index
        self.beats = sorted(self.beats, key=lambda b: b.order)
        # Default kind + fallback query.
        for beat in self.beats:
            if beat.kind not in BROLL_KINDS:
                beat.kind = "stock"
            if beat.kind == "stock" and not beat.broll_queries:
                beat.broll_queries = [f"{self.sub_niche or self.niche} cinematic"]

    def validate(self) -> None:
        errors: list[str] = []
        if not self.title:
            errors.append("title is required")
        if self.format not in ASPECT_SIZES:
            errors.append(f"format must be one of {', '.join(ASPECT_CHOICES)}")
        if self.target_duration_seconds < 30:
            errors.append("target_duration_seconds must be at least 30")
        if not self.beats:
            errors.append("at least one beat is required")
        numbers = [b.order for b in self.beats]
        if numbers != list(range(1, len(self.beats) + 1)):
            errors.append(f"beat order must be sequential from 1; got {numbers!r}")
        order_set = set(numbers)
        for beat in self.beats:
            if not beat.text:
                errors.append(f"beat {beat.order} has empty text")
            if beat.beat_type not in BEAT_TYPES:
                errors.append(f"beat {beat.order} has unknown beat_type {beat.beat_type!r}")
            if beat.clip_ref is not None:
                if beat.clip_ref < 1 or beat.clip_ref == beat.order:
                    errors.append(f"beat {beat.order} has invalid clip_ref {beat.clip_ref!r}")
                elif beat.clip_ref not in order_set:
                    errors.append(f"beat {beat.order} has unknown clip_ref {beat.clip_ref!r}")
                elif beat.clip_ref > beat.order:
                    errors.append(
                        f"beat {beat.order} clip_ref {beat.clip_ref!r} must reference an earlier beat"
                    )
                continue
            if beat.kind == "stock" and not beat.broll_queries:
                errors.append(f"beat {beat.order} (stock) needs at least one broll query")
            if beat.kind == "flow" and not (beat.image_prompt and beat.video_prompt):
                errors.append(f"beat {beat.order} (flow) needs image_prompt and video_prompt")
            if beat.kind == "still" and not beat.image_prompt:
                errors.append(f"beat {beat.order} (still) needs image_prompt")
            if beat.kind == "real":
                if not beat.real_query:
                    errors.append(f"beat {beat.order} (real) needs real_query")
                if not beat.image_prompt:
                    # Sem isto, degradar para "still" produz um beat invalido e o
                    # video aborta justo no caminho de escape da busca.
                    errors.append(f"beat {beat.order} (real) needs image_prompt as Flow fallback")
        for i, ov in enumerate(self.overlays):
            if not ov.trigger_phrase:
                errors.append(f"overlay {i} needs trigger_phrase")
            if ov.composition not in OVERLAY_COMPOSITIONS:
                errors.append(f"overlay {i} has unknown composition {ov.composition!r}")
        if errors:
            raise SpecValidationError("; ".join(errors))


# ---------------------------------------------------------------- persistence

def load_spec(path: Path) -> VideoSpec:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    spec = VideoSpec.from_dict(data)
    spec.repair()
    spec.validate()
    return spec


# os.replace e atomico no NTFS, MAS no Windows um leitor transitorio (antivirus/
# indexador abrindo o arquivo recem-escrito) faz o rename falhar com WinError 5
# "Acesso negado". Nao e teorico: matou o run 20260817_130054 aos 7 minutos, na
# fase de marcas d'agua -- que salva o spec a cada beat conferido, dezenas de
# renames em rajada no mesmo arquivo. O lock dura milissegundos; desistir na
# primeira tentativa transforma um engasgo do AV em video perdido.
_ESPERAS_REPLACE = (0.1, 0.25, 0.5, 1.0, 2.0)


def save_spec(spec: VideoSpec, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Escrita ATOMICA (tmp + os.replace): save_spec roda muitas vezes (apos cada onda
    # do Flow, cada estagio). Um crash/kill no meio de um write_text direto deixava o
    # spec.json TRUNCADO -> --from-spec dava traceback cru. os.replace e atomico no NTFS.
    payload = json.dumps(spec.to_dict(), ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    for tentativa in range(len(_ESPERAS_REPLACE) + 1):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            # Lock transitorio se espera; permissao negada de verdade continua
            # levantando depois da escada (~4s no total).
            if tentativa >= len(_ESPERAS_REPLACE):
                raise
            time.sleep(_ESPERAS_REPLACE[tentativa])
