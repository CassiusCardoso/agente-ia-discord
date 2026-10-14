"""Regras puras do cronômetro de chamados (sem I/O).

O "cronômetro" não conta segundos: cada sessão guarda só início/fim. Todas as funções
recebem `now` como parâmetro e trabalham com datetimes aware.
"""

import re
from datetime import datetime, time, timedelta
from typing import Iterable, Optional, Protocol
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Sao_Paulo")
HORARIO_SAIDA_PADRAO = "17:00"
EXTENSAO = timedelta(hours=2)        # hora extra / "Continuar" adia por 2h
GRACA_AVISO = timedelta(minutes=30)  # espera pela resposta ao aviso antes de auto-pausar
DURACAO_MAXIMA_SEG = 16 * 3600


class _SessaoLike(Protocol):
    inicio: datetime
    corte: datetime
    aviso_em: Optional[datetime]


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("datetime precisa ser aware (com fuso)")
    return dt


def parse_horario(texto: str) -> time:
    """'17:00' / '9:30' / '17h' / '17h30' -> time. ValueError se inválido."""
    m = re.fullmatch(r"\s*(\d{1,2})\s*(?:[:hH]\s*(\d{2})?)?\s*", texto or "")
    if not m:
        raise ValueError(f"Horário inválido: {texto!r} (use HH:MM)")
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        raise ValueError(f"Horário fora do intervalo: {texto!r}")
    return time(h, mi)


def normalizar_horario(texto: str) -> str:
    """Devolve 'HH:MM' canônico (ValueError se inválido)."""
    t = parse_horario(texto)
    return f"{t.hour:02d}:{t.minute:02d}"


def calcular_corte(inicio: datetime, horario_saida: str = HORARIO_SAIDA_PADRAO) -> datetime:
    """Corte de uma sessão recém-iniciada.

    Começou antes da saída do dia do início -> saída daquele dia.
    Começou na/depois da saída (hora extra) -> início + 2h.
    """
    local = _aware(inicio).astimezone(TZ)
    saida = datetime.combine(local.date(), parse_horario(horario_saida), tzinfo=TZ)
    if local < saida:
        return saida
    return local + EXTENSAO


def corte_apos_continuar(now: datetime) -> datetime:
    """Depois de clicar em 'Continuar', o próximo corte é agora + 2h."""
    return _aware(now).astimezone(TZ) + EXTENSAO


def duracao_segundos(inicio: datetime, fim: datetime) -> int:
    """Duração inteira em segundos (nunca negativa)."""
    return max(0, int((_aware(fim) - _aware(inicio)).total_seconds()))


def sessoes_para_avisar(sessoes: Iterable[_SessaoLike], now: datetime) -> list:
    """Sessões abertas cujo corte já passou e ainda não receberam aviso."""
    _aware(now)
    return [s for s in sessoes if s.aviso_em is None and s.corte <= now]


def prazo_auto_pausa(sessao: _SessaoLike) -> datetime:
    """Momento a partir do qual a sessão é auto-pausada: 30 min após o aviso.

    Sem aviso registrado (bot fora do ar), conta a partir do corte, como se o aviso
    tivesse saído na hora.
    """
    return (sessao.aviso_em or sessao.corte) + GRACA_AVISO


def sessoes_para_auto_pausar(sessoes: Iterable[_SessaoLike], now: datetime) -> list[tuple]:
    """[(sessao, fim)] das sessões a pausar automaticamente; fim = corte (não `now`)."""
    _aware(now)
    return [(s, max(s.corte, s.inicio)) for s in sessoes
            if s.corte <= now and prazo_auto_pausa(s) <= now]


def formatar_duracao(segundos: int) -> str:
    """7500 -> '2h05'; 2700 -> '45min'. Arredonda para o minuto mais próximo."""
    minutos = (max(0, int(segundos)) + 30) // 60
    h, m = divmod(minutos, 60)
    return f"{h}h{m:02d}" if h else f"{m}min"


_RE_HM = re.compile(r"(\d+)\s*h\s*(?:(\d+)\s*(?:min|m)?)?")
_RE_MIN = re.compile(r"(\d+)\s*(?:min|m)")


def parse_duracao(texto: str) -> int:
    """Interpreta '2h05', '2h', '45min', '1:30', '90' (minutos) -> segundos.

    ValueError se não entender, ou se for <= 0 ou > 16h.
    """
    t = (texto or "").strip().lower().replace(",", ".")
    if not t:
        raise ValueError("Informe uma duração (ex.: 1h30, 45min).")
    if re.fullmatch(r"\d+:\d{1,2}", t):
        h, m = t.split(":")
        if int(m) > 59:
            raise ValueError(f"Minutos inválidos em {texto!r}")
        seg = int(h) * 3600 + int(m) * 60
    elif re.fullmatch(r"\d+", t):
        seg = int(t) * 60
    elif (m := _RE_HM.fullmatch(t)):
        mi = int(m.group(2) or 0)
        if mi > 59:
            raise ValueError(f"Minutos inválidos em {texto!r}")
        seg = int(m.group(1)) * 3600 + mi * 60
    elif (m := _RE_MIN.fullmatch(t)):
        seg = int(m.group(1)) * 60
    else:
        raise ValueError(f"Duração não reconhecida: {texto!r} (ex.: 2h05, 45min, 1:30)")
    validar_duracao(seg)
    return seg


def validar_duracao(segundos: int) -> int:
    if segundos <= 0:
        raise ValueError("A duração deve ser maior que zero.")
    if segundos > DURACAO_MAXIMA_SEG:
        raise ValueError("A duração não pode passar de 16h.")
    return segundos
