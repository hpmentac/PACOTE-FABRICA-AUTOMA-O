from auto_channel.editor import _fit_plan


def test_fit_plan_trim_quando_clipe_cobre():
    mode, inp, factor = _fit_plan(5.0, 8.0)
    assert mode == "trim" and factor == 1.0 and inp >= 0.0


def test_fit_plan_slowmo_quando_plano_maior():
    # Veo de 8s num plano de 13s -> desacelera ~1.6x (respira, sem loop/congelar)
    mode, inp, factor = _fit_plan(13.0, 8.0)
    assert mode == "slowmo" and 1.6 <= factor <= 1.65


def test_fit_plan_slowmo_limitado():
    mode, _inp, factor = _fit_plan(40.0, 8.0)   # plano absurdo -> fator limitado (sem ficar lerdo demais)
    assert mode == "slowmo" and factor == 3.0


def test_fit_plan_sem_clipe():
    assert _fit_plan(5.0, 0.0)[0] == "trim"
