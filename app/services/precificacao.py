from datetime import date, datetime, timezone
from typing import Dict, Any, Optional
from sqlalchemy.orm import Session
from app.models import RegraPrecificacao, Vaga, Profissional

# Valores base padrão por função caso não haja regra cadastrada no banco
VALORES_BASE_PADRAO = {
    "Auxiliar de Limpeza": 150.00,
    "Operador de Caixa": 165.00,
    "Copeira": 160.00,
    "Recepção": 180.00,
    "Ajudante Geral": 145.00,
}


def calcular_valor_diaria(
    db: Session,
    funcao: str,
    regiao_sjc: str = "São José dos Campos - SP",
    data_inicio: Optional[date] = None,
    vagas_abertas_no_raio: Optional[int] = None,
    profissionais_disponiveis_no_raio: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Calcula o valor dinâmico da diária com base na oferta (profissionais disponíveis)
    e procura (vagas abertas), além de urgência por antecedência em SJC.
    """
    # 1. Obter regra específica do banco ou padrão
    regra = db.query(RegraPrecificacao).filter(
        RegraPrecificacao.funcao == funcao,
        RegraPrecificacao.ativo == True  # noqa: E712
    ).first()

    if regra:
        valor_base = regra.valor_base_padrao
        mult_min = regra.multiplicador_min
        mult_max = regra.multiplicador_max
    else:
        valor_base = VALORES_BASE_PADRAO.get(funcao, 150.00)
        mult_min = 0.85
        mult_max = 1.80

    # 2. Obter métricas de oferta e procura reais se não passadas
    if vagas_abertas_no_raio is None:
        vagas_abertas_no_raio = db.query(Vaga).filter(Vaga.status == "aberta", Vaga.titulo == funcao).count()

    if profissionais_disponiveis_no_raio is None:
        profissionais_disponiveis_no_raio = db.query(Profissional).filter(Profissional.status_aprovacao == "verificado").count()
        if profissionais_disponiveis_no_raio == 0:
            profissionais_disponiveis_no_raio = 5  # fallback mínimo para evitar divisão por zero

    # 3. Calcular multiplicador de demanda (proporção vagas / profissionais)
    demanda_ratio = (vagas_abertas_no_raio + 1) / max(profissionais_disponiveis_no_raio, 1)
    
    # Fórmula base de tarifa dinâmica (clamp entre mult_min e mult_max)
    multiplicador_demanda = 1.0 + (demanda_ratio - 1.0) * 0.35
    multiplicador_demanda = max(mult_min, min(multiplicador_demanda, mult_max))

    # 4. Adicional de urgência por antecedência (ex: diária para hoje ou amanhã)
    adicional_urgencia = 0.0
    if data_inicio:
        hoje = date.today()
        dias_ate_vaga = (data_inicio - hoje).days
        if dias_ate_vaga <= 1:
            adicional_urgencia = 25.00  # Urgência 24h
        elif dias_ate_vaga <= 3:
            adicional_urgencia = 15.00  # Urgência 72h

    # 5. Cálculo final
    valor_calculado = (valor_base * multiplicador_demanda) + adicional_urgencia
    valor_final = round(valor_calculado, 2)

    return {
        "valor_base": valor_base,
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
