"""Testes do Roteirista IA (auto_channel.script_writer + integracao com run.py)."""
import json
from pathlib import Path

import pytest

from auto_channel import script_writer, skill_loader


# ----------------------------------------------------------------- helpers

def _make_channel(tmp_path: Path, slug: str, *, claude_model: str = "model-x",
                  duration: int = 600, wpm: int = 160) -> Path:
    """Cria um channels/<slug>.json minimal num tmp_path e devolve o dir base."""
    channels_dir = tmp_path / "channels"
    channels_dir.mkdir(parents=True, exist_ok=True)
    config = {
        "channel": f"Canal {slug}",
        "slug": slug,
        "niche": "teste",
        "sub_niche": "subteste",
        "language": "pt-BR",
        "format": "16:9",
        "target_duration_seconds": duration,
        "wpm_target": wpm,
        "claude_model": claude_model,
        "script_template": {
            "framework": "educational-explainer",
            "tone": ["authoritative", "dramatic"],
            "beats_outline": [
                {"beat_type": "cold_open", "purpose": "cena cinematografica"},
                {"beat_type": "development", "purpose": "explique"},
                {"beat_type": "outro", "purpose": "encerre"},
            ],
            "anchor_phrases": {
                "cold_open": ["Voce esta", "as 2 da manha"],
                "outro": ["Obrigado por assistir ate aqui"],
            },
        },
        "titles": {"rules": "pergunta de curiosidade", "examples": ["Por que ..."]},
    }
    (channels_dir / f"{slug}.json").write_text(json.dumps(config), encoding="utf-8")
    return channels_dir


def _make_skill(tmp_path: Path, name: str, body: str) -> Path:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    (skills_dir / f"{name}.md").write_text(body, encoding="utf-8")
    return skills_dir


def _fake_script(paragraphs: int = 6) -> str:
    paras = []
    for i in range(paragraphs):
        # ~250 chars/paragrafo para passar o piso de 200 chars de validacao
        paras.append(
            f"Paragrafo {i+1}. " + ("texto coerente da narracao com varias palavras para preencher o conteudo. " * 4)
        )
    return "\n\n".join(paras)


# ----------------------------------------------------------------- tests

def test_write_script_loads_skill_per_channel(monkeypatch, tmp_path):
    """O prompt enviado ao Claude DEVE incluir o corpo da skill especifica do canal."""
    channels_dir = _make_channel(tmp_path, "fatos_mecanicos")
    skill_marker = "MARCADOR_UNICO_FATOS_MECANICOS_12345"
    skills_dir = _make_skill(
        tmp_path, "skill-roteiro-fatos_mecanicos",
        f"# Roteiro FM\n{skill_marker}\nregras autoritativas e dramaticas",
    )
    # Garante que NAO existe default — provando que o canal-especifico foi carregado.
    # (skills_dir so contem o do canal.)
    monkeypatch.setattr(script_writer, "CHANNELS_DIR", channels_dir)
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()

    captured: dict = {}

    def fake_run(prompt, *, build_fn, label, model=None, timeout_s=600, attempts=3, max_tokens=None):
        captured["prompt"] = prompt
        captured["label"] = label
        captured["model"] = model
        return build_fn({"script": _fake_script()})

    monkeypatch.setattr(script_writer, "run_claude_json", fake_run)

    result = script_writer.write_script("fatos_mecanicos", "Por que caminhoes")
    assert isinstance(result, str)
    assert len(result) > 200
    assert skill_marker in captured["prompt"], "skill do canal NAO foi injetada no prompt"
    assert "Por que caminhoes" in captured["prompt"]
    assert captured["label"] == "script_writer"
    assert captured["model"] == "model-x"


def test_write_script_falls_back_to_default_skill(monkeypatch, tmp_path):
    """Quando `skill-roteiro-<canal>.md` nao existe, deve cair em skill-roteiro-default.md."""
    channels_dir = _make_channel(tmp_path, "canal_sem_skill")
    default_marker = "MARCADOR_DEFAULT_FALLBACK_67890"
    skills_dir = _make_skill(
        tmp_path, "skill-roteiro-default",
        f"# Roteiro DEFAULT\n{default_marker}\ntemplate 3 atos generico",
    )
    monkeypatch.setattr(script_writer, "CHANNELS_DIR", channels_dir)
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()

    captured: dict = {}

    def fake_run(prompt, *, build_fn, label, model=None, timeout_s=600, attempts=3, max_tokens=None):
        captured["prompt"] = prompt
        return build_fn({"script": _fake_script()})

    monkeypatch.setattr(script_writer, "run_claude_json", fake_run)

    result = script_writer.write_script("canal_sem_skill", "Algum titulo")
    assert isinstance(result, str)
    assert default_marker in captured["prompt"], (
        "fallback para skill-roteiro-default NAO injetou o conteudo da skill"
    )


def test_script_skill_config_override(monkeypatch, tmp_path):
    """config['script_skill'] tem prioridade sobre a convencao skill-roteiro-<canal>."""
    channels_dir = _make_channel(tmp_path, "ecosdasenzala")
    # injeta script_skill na config gravada
    cfg_path = channels_dir / "ecosdasenzala.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["script_skill"] = "skill-custom-override"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    override_marker = "MARCADOR_SCRIPT_SKILL_OVERRIDE_999"
    skills_dir = _make_skill(
        tmp_path, "skill-custom-override",
        f"# Skill custom\n{override_marker}\nmetodologia apontada por config",
    )
    # tambem cria a skill da convencao + default, pra provar que o override ganha
    _make_skill(tmp_path, "skill-roteiro-ecosdasenzala", "# convencao\nNAO_DEVE_USAR_ESTA")
    _make_skill(tmp_path, "skill-roteiro-default", "# default\nNAO_DEVE_USAR_DEFAULT")
    monkeypatch.setattr(script_writer, "CHANNELS_DIR", channels_dir)
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()

    captured: dict = {}

    def fake_run(prompt, *, build_fn, label, model=None, timeout_s=600, attempts=3, max_tokens=None):
        captured["prompt"] = prompt
        return build_fn({"script": _fake_script()})

    monkeypatch.setattr(script_writer, "run_claude_json", fake_run)

    script_writer.write_script("ecosdasenzala", "titulo")
    assert override_marker in captured["prompt"], "script_skill override NAO foi usado"
    assert "NAO_DEVE_USAR_ESTA" not in captured["prompt"]
    assert "NAO_DEVE_USAR_DEFAULT" not in captured["prompt"]
    # headless-guard presente no prompt
    assert "MODO DE EXECUCAO" in captured["prompt"]
    assert "NUNCA faca perguntas" in captured["prompt"]


def test_multipass_dispatch_canon_then_segments(monkeypatch, tmp_path):
    """script_passes=5 -> 1 passada de CANON + 5 de segmento; segmentos costurados; canon NAO no roteiro."""
    channels_dir = _make_channel(tmp_path, "ecosdasenzala")
    cfg_path = channels_dir / "ecosdasenzala.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["script_passes"] = 5
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    _make_skill(tmp_path, "skill-roteiro-ecosdasenzala", "# Skill\nmetodologia de vinganca")
    monkeypatch.setattr(script_writer, "CHANNELS_DIR", channels_dir)
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", tmp_path / "skills")
    skill_loader.clear_cache()

    calls: list = []
    canon_prompts: list = []
    seg_prompts: list = []

    def fake_run(prompt, *, build_fn, label, model=None, timeout_s=600, attempts=3, max_tokens=None):
        calls.append(label)
        if label == "script_writer[canon]":
            canon_prompts.append(prompt)
            return build_fn({k: f"valor de {k}" for k in script_writer._CANON_KEYS})
        if label == "script_writer[revisao]":
            # editor devolve o roteiro "corrigido" (aqui igual, so marca que rodou)
            return build_fn({"script": prompt.split('"""')[1].strip()})
        seg_prompts.append(prompt)
        # ato realista: passa o piso de palavras (~40% do alvo do ato) do validador
        seg = f"Segmento {len(seg_prompts)}. " + ("frase com varias palavras pra encher o conteudo. " * 40)
        return build_fn({"segment": seg})

    monkeypatch.setattr(script_writer, "run_claude_json", fake_run)

    result = script_writer.write_script("ecosdasenzala", "titulo de vinganca")
    # 1 canon + 5 segmentos + 1 revisao = 7 chamadas
    assert calls[0] == "script_writer[canon]", calls
    assert len([c for c in calls if c == "script_writer[canon]"]) == 1
    assert len([c for c in calls if c.startswith("script_writer[") and "/" in c]) == 5
    assert "script_writer[revisao]" in calls
    assert calls[-1] == "script_writer[revisao]"  # revisao por ULTIMO
    # 5 segmentos costurados; "valor de cenario" (canon) NAO vaza pro roteiro final
    for n in range(1, 6):
        assert f"Segmento {n}." in result
    assert "valor de cenario" not in result
    # a CANON aparece nos prompts dos segmentos (continuidade)
    assert all("CANON DA HISTORIA" in p for p in seg_prompts)
    assert any("valor de cenario" in p for p in seg_prompts)


def test_revision_fallback_when_too_short(monkeypatch, tmp_path):
    """Se a revisao encurta demais (<80%), mantem o roteiro pre-revisao (fallback de seguranca)."""
    channels_dir = _make_channel(tmp_path, "ecosdasenzala")
    cfg_path = channels_dir / "ecosdasenzala.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["script_passes"] = 5
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    _make_skill(tmp_path, "skill-roteiro-ecosdasenzala", "# Skill\nx")
    monkeypatch.setattr(script_writer, "CHANNELS_DIR", channels_dir)
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", tmp_path / "skills")
    skill_loader.clear_cache()

    def fake_run(prompt, *, build_fn, label, model=None, timeout_s=600, attempts=3, max_tokens=None):
        if label == "script_writer[canon]":
            return build_fn({k: "v" for k in script_writer._CANON_KEYS})
        if label == "script_writer[revisao]":
            return build_fn({"script": "roteiro corrigido bem curtinho que perdeu metade do conteudo todo"})
        return build_fn({"segment": "Segmento. " + ("palavra longa de conteudo aqui. " * 70)})

    monkeypatch.setattr(script_writer, "run_claude_json", fake_run)
    result = script_writer.write_script("ecosdasenzala", "titulo")
    # revisao curta foi DESCARTADA -> resultado mantem os segmentos (muito maiores que a revisao)
    assert "Segmento." in result
    assert "bem curtinho" not in result


def test_revision_skipped_when_disabled(monkeypatch, tmp_path):
    """config['script_revise']=False pula a passada de revisao (so canon + segmentos)."""
    channels_dir = _make_channel(tmp_path, "ecosdasenzala")
    cfg_path = channels_dir / "ecosdasenzala.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["script_passes"] = 5
    cfg["script_revise"] = False
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    _make_skill(tmp_path, "skill-roteiro-ecosdasenzala", "# Skill\nx")
    monkeypatch.setattr(script_writer, "CHANNELS_DIR", channels_dir)
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", tmp_path / "skills")
    skill_loader.clear_cache()

    calls: list = []

    def fake_run(prompt, *, build_fn, label, model=None, timeout_s=600, attempts=3, max_tokens=None):
        calls.append(label)
        if label == "script_writer[canon]":
            return build_fn({k: "v" for k in script_writer._CANON_KEYS})
        return build_fn({"segment": "Seg. " + ("palavra de conteudo. " * 110)})

    monkeypatch.setattr(script_writer, "run_claude_json", fake_run)
    script_writer.write_script("ecosdasenzala", "titulo")
    assert "script_writer[revisao]" not in calls  # revisao pulada
    assert len([c for c in calls if c == "script_writer[canon]"]) == 1


def test_multipass_tail_not_full_text(monkeypatch, tmp_path):
    """Passadas tardias recebem so o TAIL do acumulado (nao o texto inteiro)."""
    channels_dir = _make_channel(tmp_path, "ecosdasenzala")
    cfg_path = channels_dir / "ecosdasenzala.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    cfg["script_passes"] = 5
    cfg["script_revise"] = False  # foca no tail; revisao receberia o roteiro inteiro
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    _make_skill(tmp_path, "skill-roteiro-ecosdasenzala", "# Skill\nx")
    monkeypatch.setattr(script_writer, "CHANNELS_DIR", channels_dir)
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", tmp_path / "skills")
    skill_loader.clear_cache()

    seg_prompts: list = []
    marker = "MARCADOR_INICIO_PARTE_1_UNICO_XYZ"

    def fake_run(prompt, *, build_fn, label, model=None, timeout_s=600, attempts=3, max_tokens=None):
        if label == "script_writer[canon]":
            return build_fn({k: "v" for k in script_writer._CANON_KEYS})
        seg_prompts.append(prompt)
        n = len(seg_prompts)
        if n == 1:
            # parte 1 comeca com marcador unico + MUITO texto (> _TAIL_CHARS) pra empurrar o inicio pra fora do tail
            return build_fn({"segment": marker + ". " + ("palavra " * 2000)})
        return build_fn({"segment": f"Parte {n}. " + ("texto " * 300)})

    monkeypatch.setattr(script_writer, "run_claude_json", fake_run)
    script_writer.write_script("ecosdasenzala", "titulo")
    # o prompt da ULTIMA parte NAO deve conter o marcador do inicio da parte 1 (saiu do tail)
    assert marker not in seg_prompts[-1], "tail deveria ter cortado o inicio do roteiro"


def test_target_words_clamps(monkeypatch, tmp_path):
    """_target_words = duracao*wpm clampado por target_word_count_min/max."""
    base = {"target_duration_seconds": 1800, "wpm_target": 155, "script_template": {}}
    assert script_writer._target_words(base) == 4650  # 1800/60*155, sem clamp
    base["script_template"] = {"target_word_count_min": 5000, "target_word_count_max": 6500}
    assert script_writer._target_words(base) == 5000  # piso eleva
    base["script_template"] = {"target_word_count_max": 4000}
    assert script_writer._target_words(base) == 4000  # teto corta


def test_singleshot_when_no_passes(monkeypatch, tmp_path):
    """Sem script_passes (ou <=1), mantem single-shot (1 chamada)."""
    channels_dir = _make_channel(tmp_path, "fatos_mecanicos")
    _make_skill(tmp_path, "skill-roteiro-fatos_mecanicos", "# Skill\nregras")
    monkeypatch.setattr(script_writer, "CHANNELS_DIR", channels_dir)
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", tmp_path / "skills")
    skill_loader.clear_cache()

    calls: list = []

    def fake_run(prompt, *, build_fn, label, model=None, timeout_s=600, attempts=3, max_tokens=None):
        calls.append(label)
        return build_fn({"script": _fake_script()})

    monkeypatch.setattr(script_writer, "run_claude_json", fake_run)
    script_writer.write_script("fatos_mecanicos", "titulo")
    assert len(calls) == 1 and calls[0] == "script_writer"  # single-shot


def test_write_script_truncates_when_output_exceeds_cap(monkeypatch, tmp_path):
    """Output > MAX_SCRIPT_CHARS deve ser truncado em ponto de quebra seguro."""
    channels_dir = _make_channel(tmp_path, "ecosdasenzala")
    skills_dir = _make_skill(
        tmp_path, "skill-roteiro-default", "fallback body suficientemente longo",
    )
    monkeypatch.setattr(script_writer, "CHANNELS_DIR", channels_dir)
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    monkeypatch.setattr(script_writer, "MAX_SCRIPT_CHARS", 2000)
    skill_loader.clear_cache()

    huge_script = "\n\n".join(
        f"Paragrafo {i}. " + ("conteudo longo de roteiro com muitas palavras escritas em sequencia. " * 5)
        for i in range(200)
    )

    def fake_run(prompt, *, build_fn, label, model=None, timeout_s=600, attempts=3, max_tokens=None):
        return build_fn({"script": huge_script})

    monkeypatch.setattr(script_writer, "run_claude_json", fake_run)

    result = script_writer.write_script("ecosdasenzala", "titulo")
    assert len(result) <= 2010, f"truncamento falhou; len={len(result)}"


def test_run_with_title_dispatches_script_writer(monkeypatch, tmp_path):
    """run.py main() com --title chama script_writer.write_script e segue o pipeline ate dry-run.

    Patcheamos:
      - script_writer.write_script -> retorna roteiro canonico
      - run.load_channel_config    -> nossa config minimal (sem ler disco real)
    E rodamos main() com --dry-run para parar APOS gerar o spec, sem TTS/Flow/etc.
    """
    from auto_channel import run as run_module

    sentinel_script = (
        "Voce esta na cabine. Sao duas da manha.\n\n"
        + "Paragrafo do meio. " + ("conteudo " * 30) + "\n\n"
        "Obrigado por assistir ate aqui."
    )
    calls: dict = {}

    def fake_write(channel, title, *, claude_model=None, timeout_s=600, attempts=3):
        calls["channel"] = channel
        calls["title"] = title
        calls["claude_model"] = claude_model
        return sentinel_script

    config = {
        "channel": "Fatos Mecanicos",
        "slug": "fatos_mecanicos",
        "niche": "automotivo",
        "sub_niche": "caminhoes",
        "language": "pt-BR",
        "format": "16:9",
        "target_duration_seconds": 600,
        "wpm_target": 170,
        "claude_model": "claude-test",
    }

    def fake_load_config(channel):
        calls["loaded_channel"] = channel
        return config

    def fake_load_env():  # nao mexer no env real
        return None

    monkeypatch.setattr(run_module.script_writer, "write_script", fake_write)
    monkeypatch.setattr(run_module, "load_channel_config", fake_load_config)
    monkeypatch.setattr(run_module, "_load_env_file", fake_load_env)

    out_root = tmp_path / "runs"
    out_root.mkdir()

    rc = run_module.main([
        "--channel", "fatos_mecanicos",
        "--title", "Por que motoristas dormem na cabine",
        "--dry-run",
        "--output-root", str(out_root),
    ])
    assert rc == 0
    assert calls["channel"] == "fatos_mecanicos"
    assert calls["title"] == "Por que motoristas dormem na cabine"
    assert calls["loaded_channel"] == "fatos_mecanicos"

    # spec + roteiro foram persistidos
    run_dirs = list(out_root.iterdir())
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]
    roteiro = (run_dir / "roteiro.txt").read_text(encoding="utf-8")
    assert "Voce esta na cabine" in roteiro
    assert (run_dir / "spec.json").exists()


def test_run_title_and_script_file_are_mutually_exclusive(monkeypatch, tmp_path):
    """argparse deve rejeitar --title e --script-file juntos (mutually exclusive)."""
    from auto_channel import run as run_module

    monkeypatch.setattr(run_module, "_load_env_file", lambda: None)
    script = tmp_path / "r.txt"
    script.write_text("x", encoding="utf-8")

    with pytest.raises(SystemExit):
        run_module.main([
            "--channel", "fatos_mecanicos",
            "--title", "X",
            "--script-file", str(script),
        ])


def test_run_with_script_file_still_works(monkeypatch, tmp_path):
    """Backward compat: --script-file sem --title continua funcionando (nao chama IA)."""
    from auto_channel import run as run_module

    script_path = tmp_path / "roteiro_legado.txt"
    script_path.write_text(
        "Paragrafo um.\n\nParagrafo dois.\n", encoding="utf-8",
    )

    config = {
        "channel": "Fatos Mecanicos",
        "niche": "n",
        "sub_niche": "s",
        "language": "pt-BR",
        "format": "16:9",
        "target_duration_seconds": 120,
        "wpm_target": 160,
        "claude_model": "m",
    }
    monkeypatch.setattr(run_module, "load_channel_config", lambda ch: config)
    monkeypatch.setattr(run_module, "_load_env_file", lambda: None)

    called = {"writer": False}

    def boom(*a, **kw):
        called["writer"] = True
        raise AssertionError("script_writer NAO deveria ser chamado quando --script-file e usado")

    monkeypatch.setattr(run_module.script_writer, "write_script", boom)

    out_root = tmp_path / "runs"
    out_root.mkdir()
    rc = run_module.main([
        "--channel", "fatos_mecanicos",
        "--script-file", str(script_path),
        "--dry-run",
        "--output-root", str(out_root),
    ])
    assert rc == 0
    assert called["writer"] is False
