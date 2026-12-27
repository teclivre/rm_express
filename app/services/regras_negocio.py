from datetime import date, datetime, timedelta
from math import radians, sin, cos, sqrt, atan2
from typing import Optional
from sqlalchemy.orm import Session

from app.models import Empresa, RoleUsuario, Usuario, Vaga

RAIO_MAXIMO_METROS = 200


def _hora_para_minutos(hora_str: Optional[str]) -> Optional[int]:
    """Converte uma string 'HH:MM' em minutos desde a meia-noite."""
    if not hora_str:
        return None
    try:
        partes = str(hora_str).strip().split(":")
        return int(partes[0]) * 60 + int(partes[1])
    except (ValueError, IndexError):
        return None


def _horarios_sobrepoem(
    e1: Optional[int], s1: Optional[int], e2: Optional[int], s2: Optional[int]
) -> bool:
    """Retorna True se dois intervalos [e1, s1) e [e2, s2) se sobrepõem.

    Se algum horário for None (não informado), considera conflito de dia inteiro
    — ou seja, duas vagas no mesmo dia sem horário definido se excluem mutuamente.
    """
    # Sem horário definido em qualquer um dos lados: conflito de mesmo dia
    if e1 is None or s1 is None or e2 is None or s2 is None:
        return True
    return e1 < s2 and e2 < s1


def verificar_conflito_agenda(
    db: Session,
    profissional_id: int,
    data_vaga: date,
    hora_entrada: Optional[str] = None,
    hora_saida: Optional[str] = None,
    vaga_id_excluir: Optional[int] = None,
) -> bool:
    """
    Verifica se o profissional já possui uma vaga aceita/ativa na mesma data
    com sobreposição de horário.

    Retorna True se não há conflito.
    Levanta ValueError com mensagem clara se houver conflito.

    A verificação considera apenas vagas com status 'aceita' ou 'finalizada'
    (ativas), excluindo canceladas. Se `vaga_id_excluir` for informado, essa vaga
    é ignorada (útil ao re-avaliar uma vaga já aceita).
    """
    entrada_min = _hora_para_minutos(hora_entrada)
    saida_min = _hora_para_minutos(hora_saida)

    vagas_ativas = (
        db.query(Vaga)
        .filter(
            Vaga.profissional_id == profissional_id,
            Vaga.data_vaga == data_vaga,
            Vaga.status.in_(["aceita", "finalizada"]),
        )
        .all()
    )

    for v in vagas_ativas:
        if vaga_id_excluir is not None and v.id == vaga_id_excluir:
            continue

        v_entrada = _hora_para_minutos(v.hora_entrada)
        v_saida = _hora_para_minutos(v.hora_saida)

        if _horarios_sobrepoem(entrada_min, saida_min, v_entrada, v_saida):
            data_br = data_vaga.strftime("%d/%m/%Y")
            hora_str = (
                f"{hora_entrada or '00:00'} às {hora_saida or '23:59'}"
                if hora_entrada or hora_saida
                else "dia inteiro"
            )
            raise ValueError(
                f"Conflito de agenda: você já possui uma diária aceita em "
                f"{data_br} ({hora_str}) — vaga #{v.id}: {v.titulo}."
            )

    return True


def calcular_distancia_metros(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calcula a distância em metros entre dois pontos geográficos usando a fórmula de Haversine.
    """
    R = 6_371_000  # Raio médio da Terra em metros
    phi1 = radians(lat1)
    phi2 = radians(lat2)
    delta_phi = radians(lat2 - lat1)
    delta_lambda = radians(lon2 - lon1)

    a = sin(delta_phi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(delta_lambda / 2) ** 2
    c = 2 * atan2(sqrt(a), sqrt(1 - a))

    return R * c


def verificar_trava_habitualidade(
    db: Session,
    profissional_id: int,
    empresa_id: int,
    data_vaga: date,
    is_super_admin: bool = False,
) -> bool:
    """
    Impede que o mesmo profissional aceite mais de 2 vagas para o mesmo CNPJ
    dentro de um período de 7 dias corridos ao redor de `data_vaga`.

    Retorna True se estiver dentro do limite.
    Levanta ValueError caso já tenha atingido o limite.

    O super_admin é isento da trava (ambiente de teste/gestão).
    """
    # Super_admin está isento da trava de habitualidade
    if is_super_admin:
        return True

    empresa = db.query(Empresa).filter(Empresa.id == empresa_id).first()
    if not empresa:
        raise ValueError("Empresa não encontrada.")

    data_inicio = data_vaga - timedelta(days=7)
    data_fim = data_vaga + timedelta(days=7)

    # Conta apenas vagas aceitas/concluídas (canceladas retornam para "aberta" e não entram)
    count = (
        db.query(Vaga)
        .filter(
            Vaga.profissional_id == profissional_id,
            Vaga.empresa_id == empresa_id,
            Vaga.status.in_(["aceita", "finalizada"]),
            Vaga.data_vaga >= data_inicio,
            Vaga.data_vaga <= data_fim,
        )
        .count()
    )

    if count >= 2:
        raise ValueError(
            f"Trava de habitualidade: este profissional já possui {count} "
            f"vaga(s) aceita(s)/concluída(s) para este CNPJ nos últimos 7 dias "
            f"(período de {data_inicio.strftime('%d/%m/%Y')} a "
            f"{data_fim.strftime('%d/%m/%Y')}). Limite máximo: 2 vagas por CNPJ por semana."
        )

    return True