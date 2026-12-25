from datetime import date, datetime, timezone
from typing import Dict, Any, Optional
from sqlalchemy.orm import Session
from app.models import RegraPrecificacao, Vaga, Profissional

# Valores base padrão por função (para jornada padrão de 8 horas)
VALORES_BASE_PADRAO = {
    "Auxiliar de Limpeza": 150.00,
    "Operador de Caixa": 165.00,
    "Copeira": 160.00,
    "Recepção": 180.00,
    "Ajudante Geral": 145.00,
}


def calcular_total_horas(hora_entrada: str = "08:00", hora_saida: str = "17:00") -> float:
    """
    Calcula o total de horas trabalhadas no turno, suportando jornadas
    noturnas que cruzam a meia-noite (ex: 22:00 às 06:00 = 8.0 horas).
    """
    try:
        h1, m1 = map(int, hora_entrada.strip().split(":"))
        h2, m2 = map(int, hora_saida.strip().split(":"))
        m_tot1 = h1 * 60 + m1
        m_tot2 = h2 * 60 + m2
        if m_tot2 <= m_tot1:
            m_tot2 += 24 * 60  # Cruzou a meia-noite
        diff_min = m_tot2 - m_tot1
        return round(diff_min / 60.0, 2)
    except Exception:
        return 8.0


def calcular_valor_diaria(
    db: Session,
    funcao: str,
    regiao_sjc: str = "São José dos Campos - SP",
    data_inicio: Optional[date] = None,
    hora_entrada: str = "08:00",
    hora_saida: str = "17:00",
    vagas_abertas_no_raio: Optional[int] = None,
    profissionais_disponiveis_no_raio: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Calcula a tarifa dinâmica por hora e valor final proporcional ao total de horas,
    considerando oferta/demanda e urgência em SJC.
    """
    regra = db.query(RegraPrecificacao).filter(
        RegraPrecificacao.funcao == funcao,
        RegraPrecificacao.ativo == True  # noqa: E712
    ).first()

    if regra:
        valor_diaria_base_8h = regra.valor_base_padrao
        mult_min = regra.multiplicador_min
        mult_max = regra.multiplicador_max
    else:
        valor_diaria_base_8h = VALORES_BASE_PADRAO.get(funcao, 150.00)
        mult_min = 0.85
        mult_max = 1.80

    total_horas = calcular_total_horas(hora_entrada, hora_saida)
    valor_hora_base = round(valor_diaria_base_8h / 8.0, 2)
    valor_base_calculado = round(valor_hora_base * total_horas, 2)

    if vagas_abertas_no_raio is None:
        vagas_abertas_no_raio = db.query(Vaga).filter(Vaga.status == "aberta", Vaga.titulo == funcao).count()

    if profissionais_disponiveis_no_raio is None:
        profissionais_disponiveis_no_raio = db.query(Profissional).filter(Profissional.status_aprovacao == "verificado").count()
        if profissionais_disponiveis_no_raio == 0:
            profissionais_disponiveis_no_raio = 5

    demanda_ratio = (vagas_abertas_no_raio + 1) / max(profissionais_disponiveis_no_raio, 1)
    multiplicador_demanda = 1.0 + (demanda_ratio - 1.0) * 0.35
    multiplicador_demanda = max(mult_min, min(multiplicador_demanda, mult_max))

    adicional_urgencia = 0.0
    if data_inicio:
        hoje = date.today()
        dias_ate_vaga = (data_inicio - hoje).days
        if dias_ate_vaga <= 1:
            adicional_urgencia = 25.00
        elif dias_ate_vaga <= 3:
            adicional_urgencia = 15.00

    valor_calculado = (valor_base_calculado * multiplicador_demanda) + adicional_urgencia
    valor_final = round(valor_calculado, 2)

    return {
        "valor_base": valor_base_calculado,
        "valor_diaria_base_8h": valor_diaria_base_8h,
        "valor_hora_base": valor_hora_base,
        "total_horas": total_horas,
        "hora_entrada": hora_entrada,
        "hora_saida": hora_saida,
        "multiplicador_dinamico": round(multiplicador_demanda, 2),
        "adicional_urgencia": adicional_urgencia,
        "valor_final": valor_final,
        "detalhes_calculo": {
            "funcao": funcao,
            "regiao": regiao_sjc,
            "vagas_abertas_analisadas": vagas_abertas_no_raio,
            "profissionais_disponiveis_analisados": profissionais_disponiveis_no_raio,
            "fator_demanda": round(demanda_ratio, 2),
            "calculado_em": datetime.now(timezone.utc).isoformat()
        }
    }
