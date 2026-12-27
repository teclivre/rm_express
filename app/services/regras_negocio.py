from datetime import date, timedelta
from math import radians, sin, cos, sqrt, atan2
from sqlalchemy.orm import Session

from app.models import Empresa, RoleUsuario, Usuario, Vaga

RAIO_MAXIMO_METROS = 200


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