from auto_channel.overlays import find_phrase_ms


def test_find_phrase_nao_casa_palavra_comum_solta():
    # reproduz o bug do LowerThird: a frase real está em ~89s; "o" reaparece em ~152s.
    entries = [
        (89000, 91000, "o eixo elevavel sobe quando o caminhao vai vazio"),
        (152000, 154000, "o freio entra em acao na descida"),
    ]
    # com after_ms=152s a frase (em ~89s) NÃO existe depois -> None (não pode casar o "o" solto)
    assert find_phrase_ms(entries, "o eixo elevável", after_ms=152000) is None
    # sem restrição, acha a frase real em ~89s (match contíguo)
    ms = find_phrase_ms(entries, "o eixo elevável", after_ms=-1)
    assert ms is not None and 89000 <= ms < 91000


def test_find_phrase_contiguo_e_distintiva():
    entries = [(1000, 3000, "entao a suspensao pneumatica do caminhao")]
    ms = find_phrase_ms(entries, "suspensão pneumática", after_ms=-1)   # contíguo
    assert ms is not None and 1000 <= ms < 3000

    entries2 = [(5000, 7000, "isso e o tal do retarder hidraulico ai")]
    ms2 = find_phrase_ms(entries2, "o retarder", after_ms=-1)           # palavra distintiva
    assert ms2 is not None and 5000 <= ms2 < 7000


def test_compute_rise_ms_mede_a_fala():
    from auto_channel.overlays import compute_rise_ms
    entries = [
        (1000, 1300, "sao"),
        (1300, 3300, "cinquenta e sete toneladas"),
        (3300, 3700, "total"),
    ]
    start = find_phrase_ms(entries, "cinquenta e sete toneladas", after_ms=-1)
    rise = compute_rise_ms(entries, "cinquenta e sete toneladas", start)
    assert 1800 <= rise <= 2300   # mediu ~2000ms (não caiu no default 1500)


def test_compute_rise_ms_fallback_default():
    from auto_channel.overlays import compute_rise_ms
    rise = compute_rise_ms([(1000, 2000, "outra coisa qualquer")], "nao existe aqui", start_ms=1000)
    assert rise == 1500


_SRT = """1
00:00:00,000 --> 00:00:04,000
o caminhao pesa setenta e quatro toneladas

2
00:00:04,000 --> 00:00:10,000
e usa dezoito marchas para subir a serra agora
"""


def test_sync_overlays_lead_min_dur_sem_overlap(tmp_path):
    import auto_channel.overlays as ovl
    from auto_channel.schemas import VideoSpec
    (tmp_path / "narracao.srt").write_text(_SRT, encoding="utf-8")
    spec = VideoSpec.from_dict({
        "title": "teste de overlays sincronizados", "format": "16:9",
        "niche": "n", "sub_niche": "s", "target_duration_seconds": 60, "srt_file": "narracao.srt",
        "beats": [{"order": 1, "beat_type": "development", "text": "um texto qualquer do beat aqui"}],
        "overlays": [
            {"trigger_phrase": "setenta e quatro toneladas", "composition": "StatOverlay",
             "props": {"value": 74, "unit": "t", "label": "x", "kicker": "k"}, "duration_s": 6},
            {"trigger_phrase": "dezoito marchas", "composition": "CompareOverlay",
             "props": {"title": "x", "unit": "u", "items": [{"label": "a", "value": 6}]}, "duration_s": 6},
        ],
    })
    stats = ovl.sync_overlays(spec, tmp_path)
    assert stats["synced"] == 2
    o0, o1 = spec.overlays
    assert o0.start_ms < 1714              # lead-in: começa antes do gatilho falado (~1.71s)
    assert o0.end_ms < o1.start_ms         # sem sobreposição
    assert (o1.end_ms - o1.start_ms) >= 5000   # último fica >= 5s na tela (não some rápido)


def _spec_2_overlays():
    from auto_channel.schemas import VideoSpec
    return VideoSpec.from_dict({
        "title": "teste de render de overlays", "format": "16:9",
        "niche": "n", "sub_niche": "s", "target_duration_seconds": 60, "srt_file": "narracao.srt",
        "beats": [{"order": 1, "beat_type": "development", "text": "um texto qualquer do beat aqui"}],
        "overlays": [
            {"trigger_phrase": "setenta e quatro toneladas", "composition": "StatOverlay",
             "props": {"value": 74, "unit": "t", "label": "x", "kicker": "k"}, "duration_s": 6},
            {"trigger_phrase": "dezoito marchas", "composition": "CompareOverlay",
             "props": {"title": "x", "unit": "u", "items": [{"label": "a", "value": 6}]}, "duration_s": 6},
        ],
    })


def test_resolve_overlays_renderiza_janela_cortada(tmp_path, monkeypatch):
    # o .mov do overlay precoce deve ser RENDERIZADO mais curto (cortado p/ não invadir o próximo),
    # não com o duration_s bruto do roteiro — senão dois gráficos se sobrepõem.
    import auto_channel.overlays as ovl
    import auto_channel.remotion_runner as rr
    (tmp_path / "narracao.srt").write_text(_SRT, encoding="utf-8")
    captured = {}

    def fake_render(comp, props, out):
        captured[comp] = props.get("durationInSeconds")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x")

    monkeypatch.setattr(rr, "render_overlay", fake_render)
    spec = _spec_2_overlays()
    ovl.resolve_overlays(spec, tmp_path, {})
    o0 = spec.overlays[0]
    assert captured["StatOverlay"] < 6.0                              # cortado, não o bruto
    assert abs(captured["StatOverlay"] - (o0.end_ms - o0.start_ms) / 1000.0) < 0.05  # = janela


def test_compute_item_reveals_na_ordem_da_fala(tmp_path):
    import auto_channel.overlays as ovl
    from auto_channel.schemas import VideoSpec
    srt = "\n\n".join([
        "1\n00:00:00,000 --> 00:00:04,000\num carro tem seis marchas",
        "2\n00:00:04,000 --> 00:00:09,000\nmas um caminhao pesado precisa de dezoito marchas",
    ])
    (tmp_path / "narracao.srt").write_text(srt, encoding="utf-8")
    spec = VideoSpec.from_dict({
        "title": "teste reveal de itens", "format": "16:9", "niche": "n", "sub_niche": "s",
        "target_duration_seconds": 60, "srt_file": "narracao.srt",
        "beats": [{"order": 1, "beat_type": "development", "text": "um texto qualquer do beat"}],
        "overlays": [{"trigger_phrase": "seis marchas", "composition": "CompareOverlay",
            "props": {"title": "x", "unit": "marchas",
                      "items": [{"label": "Carro", "value": 6}, {"label": "Caminhao", "value": 18}]},
            "duration_s": 6}],
    })
    ovl.sync_overlays(spec, tmp_path)
    items = spec.overlays[0].props["items"]
    assert "revealMs" in items[0] and "revealMs" in items[1]
    assert items[0]["revealMs"] < items[1]["revealMs"]   # a coluna do carro sobe antes da do caminhão


def test_compare_ancora_no_primeiro_item(tmp_path):
    # rótulos ditos ANTES do trigger -> o Compare deve ancorar no 1º item (quando a comparação
    # começa), p/ as colunas subirem em sequência (não todas juntas).
    import auto_channel.overlays as ovl
    from auto_channel.schemas import VideoSpec
    srt = "\n\n".join([
        "1\n00:00:01,000 --> 00:00:01,800\ncarro",
        "2\n00:00:03,000 --> 00:00:03,800\ncaminhao",
        "3\n00:00:06,000 --> 00:00:06,800\nresolve",
    ])
    (tmp_path / "narracao.srt").write_text(srt, encoding="utf-8")
    spec = VideoSpec.from_dict({
        "title": "teste ancora do compare", "format": "16:9", "niche": "n", "sub_niche": "s",
        "target_duration_seconds": 60, "srt_file": "narracao.srt",
        "beats": [{"order": 1, "beat_type": "development", "text": "um texto qualquer do beat aqui"}],
        "overlays": [{"trigger_phrase": "resolve", "composition": "CompareOverlay",
            "props": {"title": "x", "unit": "u",
                      "items": [{"label": "Carro", "value": 6}, {"label": "Caminhao", "value": 18}]},
            "duration_s": 6}],
    })
    ovl.sync_overlays(spec, tmp_path)
    ov = spec.overlays[0]
    assert ov.start_ms < 3000   # ancorou no "carro" (~1s), não no trigger "resolve" (~6s)
    items = ov.props["items"]
    assert items[1]["revealMs"] - items[0]["revealMs"] > 1000   # stagger real entre as colunas


def test_compute_item_reveals_clamp_fora_da_janela(tmp_path):
    # rótulo do 2º item falado MUITO depois (fora da janela do overlay) -> o reveal não pode
    # vazar p/ fora; deve ser cortado p/ dentro, ainda em ordem (senão a coluna nunca aparece).
    import auto_channel.overlays as ovl
    from auto_channel.schemas import VideoSpec
    srt = "\n\n".join([
        "1\n00:00:01,000 --> 00:00:01,800\ncarro",
        "2\n00:00:02,000 --> 00:00:02,800\nfiller",
        "3\n00:00:40,000 --> 00:00:40,800\ncaminhao",
    ])
    (tmp_path / "narracao.srt").write_text(srt, encoding="utf-8")
    spec = VideoSpec.from_dict({
        "title": "teste clamp da janela", "format": "16:9", "niche": "n", "sub_niche": "s",
        "target_duration_seconds": 60, "srt_file": "narracao.srt",
        "beats": [{"order": 1, "beat_type": "development", "text": "um texto qualquer do beat aqui"}],
        "overlays": [{"trigger_phrase": "carro", "composition": "CompareOverlay",
            "props": {"title": "x", "unit": "u",
                      "items": [{"label": "Carro", "value": 2}, {"label": "Caminhao", "value": 40}]},
            "duration_s": 6}],
    })
    ovl.sync_overlays(spec, tmp_path)
    ov = spec.overlays[0]
    window = ov.end_ms - ov.start_ms
    items = ov.props["items"]
    assert items[1]["revealMs"] <= window - 1000          # caminhão NÃO vaza p/ fora da janela
    assert items[1]["revealMs"] > items[0]["revealMs"]    # ainda na ordem (carro -> caminhão)
