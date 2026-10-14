from datetime import datetime, timezone

import pytest

from src.integrations.chamados import timer
from src.integrations.chamados.timer import TZ


def sp(d, h, m=0, mes=10):
    return datetime(2026, mes, d, h, m, tzinfo=TZ)


class S:
    def __init__(self, inicio, corte, aviso_em=None):
        self.inicio, self.corte, self.aviso_em = inicio, corte, aviso_em


def test_corte_antes_da_saida():
    assert timer.calcular_corte(sp(13, 14, 55), "17:00") == sp(13, 17)


def test_corte_depois_da_saida_e_hora_extra():
    assert timer.calcular_corte(sp(13, 17, 30), "17:00") == sp(13, 19, 30)
    assert timer.calcular_corte(sp(13, 17, 0), "17:00") == sp(13, 19, 0)


def test_corte_usa_dia_local_do_inicio_com_utc():
    # 22:00 UTC = 19:00 em SP -> hora extra
    ini = datetime(2026, 10, 13, 22, 0, tzinfo=timezone.utc)
    assert timer.calcular_corte(ini, "17:00") == sp(13, 21)


def test_sessao_atravessando_o_dia():
    # iniciou 16:50: corte 17:00 do mesmo dia
    assert timer.calcular_corte(sp(13, 16, 50), "17:00") == sp(13, 17)
    # hora extra perto da meia-noite cruza o dia
    assert timer.calcular_corte(sp(13, 23, 0), "17:00") == sp(14, 1)


def test_continuar_adia_duas_horas():
    assert timer.corte_apos_continuar(sp(13, 17, 5)) == sp(13, 19, 5)


def test_duracao_segundos():
    assert timer.duracao_segundos(sp(13, 14, 55), sp(13, 17)) == 2 * 3600 + 5 * 60
    assert timer.duracao_segundos(sp(13, 17), sp(13, 14)) == 0


def test_avisar_so_apos_corte_e_sem_aviso():
    a = S(sp(13, 14), sp(13, 17))
    b = S(sp(13, 14), sp(13, 17), aviso_em=sp(13, 17))
    c = S(sp(13, 14), sp(13, 18))
    assert timer.sessoes_para_avisar([a, b, c], sp(13, 17, 0)) == [a]
    assert timer.sessoes_para_avisar([a], sp(13, 16, 59)) == []


def test_auto_pausa_30min_apos_aviso_com_fim_no_corte():
    s = S(sp(13, 14), sp(13, 17), aviso_em=sp(13, 17, 1))
    assert timer.sessoes_para_auto_pausar([s], sp(13, 17, 30)) == []
    assert timer.sessoes_para_auto_pausar([s], sp(13, 17, 31)) == [(s, sp(13, 17))]


def test_auto_pausa_retroativa_bot_fora_do_ar():
    # nunca avisada; bot volta no dia seguinte -> fim = corte, nao agora
    s = S(sp(13, 14), sp(13, 17))
    assert timer.sessoes_para_auto_pausar([s], sp(14, 9, 0)) == [(s, sp(13, 17))]
    # voltou 10min depois do corte: ainda deve avisar, nao pausar
    assert timer.sessoes_para_auto_pausar([s], sp(13, 17, 10)) == []
    assert timer.sessoes_para_avisar([s], sp(13, 17, 10)) == [s]


def test_continuar_nao_pausa():
    novo = timer.corte_apos_continuar(sp(13, 17, 10))
    s = S(sp(13, 14), novo, aviso_em=None)
    assert timer.sessoes_para_auto_pausar([s], sp(13, 19, 0)) == []


def test_requer_datetime_aware():
    with pytest.raises(ValueError):
        timer.calcular_corte(datetime(2026, 10, 13, 14), "17:00")


@pytest.mark.parametrize("seg,txt", [
    (7500, "2h05"), (7200, "2h00"), (2700, "45min"), (0, "0min"), (3600, "1h00"),
    (59 * 60 + 40, "1h00"), (90, "2min"),
])
def test_formatar_duracao(seg, txt):
    assert timer.formatar_duracao(seg) == txt


@pytest.mark.parametrize("txt,seg", [
    ("2h05", 7500), ("2h", 7200), ("45min", 2700), ("1:30", 5400), ("90", 5400),
    (" 1H30 ", 5400), ("1h30min", 5400), ("2h5", 7500), ("45m", 2700), ("16h", 57600),
])
def test_parse_duracao_ok(txt, seg):
    assert timer.parse_duracao(txt) == seg


@pytest.mark.parametrize("txt", ["", "0", "0min", "0h", "0:00", "-5", "17h", "16h01", "abc",
                                 "1:75", "2h75", "1.5h", "961"])
def test_parse_duracao_invalida(txt):
    with pytest.raises(ValueError):
        timer.parse_duracao(txt)


def test_parse_horario():
    assert timer.normalizar_horario("9:30") == "09:30"
    assert timer.normalizar_horario("17") == "17:00"
    assert timer.normalizar_horario("17h30") == "17:30"
    for ruim in ["25:00", "12:60", "", "abc", "17:5"]:
        with pytest.raises(ValueError):
            timer.parse_horario(ruim)
