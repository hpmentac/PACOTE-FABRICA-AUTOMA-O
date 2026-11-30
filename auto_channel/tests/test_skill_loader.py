import pytest
from auto_channel import skill_loader


def test_load_skill_returns_content(tmp_path, monkeypatch):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "demo.md").write_text("# Demo\nregra X", encoding="utf-8")
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()
    assert "regra X" in skill_loader.load_skill("demo")


def test_load_skill_strips_frontmatter(tmp_path, monkeypatch):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "fm.md").write_text(
        "---\nname: fm\ndescription: y\n---\nCORPO AQUI", encoding="utf-8")
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()
    out = skill_loader.load_skill("fm")
    assert out.strip() == "CORPO AQUI"
    assert "description:" not in out


def test_load_skill_missing_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", tmp_path)
    skill_loader.clear_cache()
    with pytest.raises(skill_loader.SkillNotFound):
        skill_loader.load_skill("naoexiste")


def test_cache_returns_same_object(tmp_path, monkeypatch):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "c.md").write_text("body", encoding="utf-8")
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()
    assert skill_loader.load_skill("c") is skill_loader.load_skill("c")  # cache hit


def test_skill_prompt_imagem_existe_e_tem_secoes():
    # usa o SKILLS_DIR real do pacote (nenhum monkeypatch ativo aqui)
    skill_loader.clear_cache()
    body = skill_loader.load_skill("skill-prompt-imagem")
    for marca in ("SHOT", "ILUMINAÇÃO", "Visual Anchors", "video_prompt", "no text"):
        assert marca in body, f"faltou seção/marcador: {marca}"


def test_load_skill_directory_inlines_references(tmp_path, monkeypatch):
    """Skill em PASTA (SKILL.md + references/*.md) -> refs inlinados no corpo."""
    skills_dir = tmp_path / "skills"
    sk = skills_dir / "minha-skill"
    (sk / "references").mkdir(parents=True)
    (sk / "SKILL.md").write_text(
        "---\nname: minha-skill\ndescription: y\n---\n# Corpo\nabra references/extra.md",
        encoding="utf-8")
    (sk / "references" / "extra.md").write_text("CONTEUDO_DO_REFERENCE_123", encoding="utf-8")
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()

    out = skill_loader.load_skill("minha-skill")
    assert "# Corpo" in out                       # corpo da SKILL.md
    assert "description:" not in out              # frontmatter removido
    assert "CONTEUDO_DO_REFERENCE_123" in out     # reference inlinado
    assert "references/extra.md" in out           # cabecalho do reference
    assert "MATERIAIS DE REFER" in out            # preambulo headless


def test_load_skill_directory_without_references(tmp_path, monkeypatch):
    """Skill em pasta SEM references/ ainda carrega só o SKILL.md."""
    skills_dir = tmp_path / "skills"
    sk = skills_dir / "so-skill"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("# Apenas corpo\nregra Z", encoding="utf-8")
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", skills_dir)
    skill_loader.clear_cache()
    out = skill_loader.load_skill("so-skill")
    assert "regra Z" in out
    assert "MATERIAIS DE REFER" not in out  # sem refs -> sem preambulo


def test_load_real_roteiro_historia_viral_bundle():
    """Integra com a skill real em pasta do pacote (roteiro-historia-viral)."""
    skill_loader.clear_cache()
    body = skill_loader.load_skill("roteiro-historia-viral")
    assert "references/adaptacao-cultural.md" in body
    assert "references/banco-criativo.md" in body
    assert "Antebellum American South" in body  # conteudo de um reference
    assert "name: roteiro-historia-viral" not in body  # frontmatter strip
