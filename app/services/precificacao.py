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


def calcular_total_horas(hora_entrada: str = "08:00", hora_saida: str = "17:00") -> dict:
    """
    Calcula o total de horas trabalhadas no turno, suportando jornadas
    noturnas que cruzam a meia-noite (ex: 22:00 às 06:00 = 8.0 horas).

    Valida que hora_entrada e hora_saida estejam completos no formato HH:MM.
    Retorna dict com total_horas, hora_entrada, hora_saida e cruzou_meia_noite.
    """
    resultado = {
        "total_horas": 8.0,
        "hora_entrada": hora_entrada or "08:00",
        "hora_saida": hora_saida or "17:00",
        "cruzou_meia_noite": False,
    }
    try:
        if not hora_entrada or not hora_saida:
            return resultado
        h1, m1 = map(int, str(hora_entrada).strip().split(":"))
        h2, m2 = map(int, str(hora_saida).strip().split(":"))
        if not (0 <= h1 <= 23 and 0 <= m1 <= 59 and 0 <= h2 <= 23 and 0 <= m2 <= 59):
            return resultado
        m_tot1 = h1 * 60 + m1
        m_tot2 = h2 * 60 + m2
        cruzou = m_tot2 <= m_tot1
        if cruzou:
            m_tot2 += 24 * 60  # Cruzou a meia-noite
        diff_min = m_tot2 - m_tot1
        resultado["total_horas"] = round(diff_min / 60.0, 2)
        resultado["cruzou_meia_noite"] = cruzou
    except Exception:
        pass
    return resultado


def calcular_valor_diaria(
    db: Session,
    funcao: str,
    regiao_sjc: str = "São José dos Campos - SP",
    data_inicio: Optional[date] = None,
    hora_entrada: str = "08:00",
    hora_saida: str = "17:00",
    vagas_abertas_no_raio: Optional[int] = None,
    profissionais_disponiveis_no_raio: Optional[int] = None,
    consultar_banco: bool = True,
) -> Dict[str, Any]:
    """
    Calcula a tarifa dinâmica por hora e valor final proporcional ao total de horas,
    considerando oferta/demanda e urgência em SJC.

    Quando consultar_banco=False, usa valores padrão para contagens de oferta/demanda
    em vez de consultar o banco, evitando flutuações no preview de edição.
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

    horas = calcular_total_horas(hora_entrada, hora_saida)
    total_horas = horas["total_horas"]
    cruzou_meia_noite = horas["cruzou_meia_noite"]
    hora_entrada = horas["hora_entrada"]
    hora_saida = horas["hora_saida"]
    valor_hora_base = round(valor_diaria_base_8h / 8.0, 2)
    valor_base_calculado = round(valor_hora_base * total_horas, 2)

    if consultar_banco:
        if vagas_abertas_no_raio is None:
            vagas_abertas_no_raio = db.query(Vaga).filter(Vaga.status == "aberta", Vaga.titulo == funcao).count()

        if profissionais_disponiveis_no_raio is None:
            profissionais_disponiveis_no_raio = db.query(Profissional).filter(Profissional.status_aprovacao == "verificado").count()
            if profissionais_disponiveis_no_raio == 0:
                profissionais_disponiveis_no_raio = 5
    else:
        if vagas_abertas_no_raio is None:
            vagas_abertas_no_raio = 0
        if profissionais_disponiveis_no_raio is None:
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
        "cruzou_meia_noite": cruzou_meia_noite,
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
