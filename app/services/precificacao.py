from datetime import date, datetime, timezone, timedelta
from types import SimpleNamespace
from typing import Dict, Any, Optional, List, Tuple
from sqlalchemy.orm import Session
from app.models import RegraPrecificacao, Vaga, Profissional

# ---------------------------------------------------------------------------
# Valores base padrão por função (para jornada padrão de 8 horas)
# ---------------------------------------------------------------------------
VALORES_BASE_PADRAO = {
    "Auxiliar de Limpeza": 150.00,
    "Operador de Caixa": 165.00,
    "Copeira": 160.00,
    "Recepção": 180.00,
    "Ajudante Geral": 145.00,
}

# ---------------------------------------------------------------------------
# Feriados nacionais e datas especiais do Brasil (SJC - SP)
# Inclui feriados fixos e móveis calculados para 2025-2027
# ---------------------------------------------------------------------------
def _pascoa(ano: int) -> date:
    """Calcula a data da Páscoa usando o algoritmo de Anonymous (Meeus)."""
    a = ano % 19
    b = ano // 100
    c = ano % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    dia = ((h + l - 7 * m + 114) % 31) + 1
    return date(ano, mes, dia)


def _feriados_moveis(ano: int) -> List[Tuple[date, str]]:
    """Retorna feriados móveis baseados na Páscoa."""
    pascoa = _pascoa(ano)
    segunda_carnaval = pascoa - timedelta(days=48)
    sexta_santa = pascoa - timedelta(days=2)
    corpus_christi = pascoa + timedelta(days=60)
    return [
        (segunda_carnaval, "Carnaval"),
        (sexta_santa, "Sexta-feira Santa"),
        (corpus_christi, "Corpus Christi"),
    ]


def _feriados_ano(ano: int) -> List[Tuple[date, str]]:
    """Retorna todos os feriados de um ano (fixos + móveis)."""
    fixos = [
        (date(ano, 1, 1), "Confraternização Universal (Ano Novo)"),
        (date(ano, 4, 21), "Tiradentes"),
        (date(ano, 5, 1), "Dia do Trabalho"),
        (date(ano, 9, 7), "Independência do Brasil"),
        (date(ano, 10, 12), "Nossa Senhora Aparecida"),
        (date(ano, 11, 2), "Finados"),
        (date(ano, 11, 15), "Proclamação da República"),
        (date(ano, 12, 25), "Natal"),
    ]
    return fixos + _feriados_moveis(ano)


# Cache de feriados por ano
_FERIADOS_CACHE: dict[int, List[Tuple[date, str]]] = {}


def _obter_feriados(ano: int) -> List[Tuple[date, str]]:
    if ano not in _FERIADOS_CACHE:
        _FERIADOS_CACHE[ano] = _feriados_ano(ano)
    return _FERIADOS_CACHE[ano]


# Datas especiais comemorativas (não são feriados nacionais, mas são datas de alta demanda)
DATAS_ESPECIAIS = {
    "dia_das_maes": "segundo domingo de maio",
    "dia_dos_namorados": "12 de junho",
    "dia_dos_pais": "segundo domingo de agosto",
    "dia_das_criancas": "12 de outubro",
    "dia_de_finados": "2 de novembro (já é feriado)",
    "natal": "25 de dezembro (já é feriado)",
    "ano_novo": "1 de janeiro (já é feriado)",
    "carnaval": "móvel (já é feriado)",
}


def _segundo_domingo(ano: int, mes: int) -> date:
    """Retorna o segundo domingo de um mês."""
    primeiro_dia = date(ano, mes, 1)
    # Domingo = 6 no weekday() do Python (segunda=0)
    dias_ate_primeiro_domingo = (6 - primeiro_dia.weekday()) % 7
    primeiro_domingo = primeiro_dia + timedelta(days=dias_ate_primeiro_domingo)
    return primeiro_domingo + timedelta(weeks=1)


def eh_feriado(data: date) -> Tuple[bool, Optional[str]]:
    """Verifica se uma data é feriado nacional brasileiro."""
    for feriado_data, nome in _obter_feriados(data.year):
        if feriado_data == data:
            return True, nome
    return False, None


def eh_dia_especial(data: date) -> Tuple[bool, Optional[str]]:
    """Verifica se é uma data especial comemorativa de alta demanda."""
    ano = data.year

    # Dia das Mães - segundo domingo de maio
    if data == _segundo_domingo(ano, 5):
        return True, "Dia das Mães"

    # Dia dos Namorados - 12 de junho
    if data == date(ano, 6, 12):
        return True, "Dia dos Namorados"

    # Dia dos Pais - segundo domingo de agosto
    if data == _segundo_domingo(ano, 8):
        return True, "Dia dos Pais"

    # Dia das Crianças - 12 de outubro
    if data == date(ano, 10, 12):
        return True, "Dia das Crianças"

    # Verifica feriados (também são datas especiais de alta demanda)
    is_feriado, nome_feriado = eh_feriado(data)
    if is_feriado:
        return True, nome_feriado

    return False, None


# ---------------------------------------------------------------------------
# Multiplicadores de precificação inteligente
# ---------------------------------------------------------------------------
MULT_DIA_SEMANA = {
    0: 1.00,  # Segunda
    1: 1.00,  # Terça
    2: 1.00,  # Quarta
    3: 1.00,  # Quinta
    4: 1.00,  # Sexta
    5: 1.25,  # Sábado
    6: 1.50,  # Domingo
}

# Horário noturno: 22:00 às 06:00
HORA_NOITE_INICIO = 22
HORA_NOITE_FIM = 6
MULT_NOTURNO = 1.30

# Horários de pico: 07:00-09:00 e 17:00-19:00
HORARIOS_PICO = [
    (7, 9),
    (17, 19),
]
MULT_PICO = 1.20

# Dias de antecedência para considerar "agendado com antecedência" (usa valor de tabela)
DIAS_ANTECEDENCIA_TABELA = 7


def _horas_noturnas(hora_entrada: str, hora_saida: str) -> float:
    """
    Calcula quantas horas do turno são noturnas (22:00 - 06:00).
    Retorna o total de horas noturnas.
    """
    try:
        h1, m1 = map(int, str(hora_entrada).strip().split(":"))
        h2, m2 = map(int, str(hora_saida).strip().split(":"))
    except Exception:
        return 0.0

    m_tot1 = h1 * 60 + m1
    m_tot2 = h2 * 60 + m2
    cruzou = m_tot2 <= m_tot1
    if cruzou:
        m_tot2 += 24 * 60

    # Intervalo noturno: 22:00 (1320 min) até 06:00 (360 min do próximo dia)
    noite_inicio = HORA_NOITE_INICIO * 60  # 1320
    noite_fim = HORA_NOITE_FIM * 60 + 24 * 60  # 360 + 1440 = 1800

    total_min = m_tot2 - m_tot1

    # Interseção com o período noturno
    inter_inicio = max(m_tot1, noite_inicio)
    inter_fim = min(m_tot2, noite_fim)

    if inter_fim > inter_inicio:
        return round((inter_fim - inter_inicio) / 60.0, 2)
    return 0.0


def _eh_horario_pico(hora: int, minuto: int) -> bool:
    """Verifica se um horário está dentro de um período de pico."""
    m_tot = hora * 60 + minuto
    for inicio, fim in HORARIOS_PICO:
        if inicio * 60 <= m_tot < fim * 60:
            return True
    return False


def _calcular_multiplicador_pico(hora_entrada: str, hora_saida: str) -> float:
    """
    Calcula o multiplicador de pico baseado na proporção de horas trabalhadas
    em horários de pico.
    Retorna o multiplicador máximo aplicável (1.0 a 1.20).
    """
    try:
        h1, m1 = map(int, str(hora_entrada).strip().split(":"))
        h2, m2 = map(int, str(hora_saida).strip().split(":"))
    except Exception:
        return 1.0

    m_tot1 = h1 * 60 + m1
    m_tot2 = h2 * 60 + m2
    cruzou = m_tot2 <= m_tot1
    if cruzou:
        m_tot2 += 24 * 60

    total_min = m_tot2 - m_tot1
    if total_min <= 0:
        return 1.0

    pico_min = 0
    minuto_atual = m_tot1
    while minuto_atual < m_tot2:
        hora = (minuto_atual // 60) % 24
        minuto = minuto_atual % 60
        if _eh_horario_pico(hora, minuto):
            pico_min += 1
        minuto_atual += 1

    proporcao_pico = pico_min / total_min
    if proporcao_pico >= 0.5:
        return MULT_PICO
    elif proporcao_pico > 0:
        return 1.0 + (MULT_PICO - 1.0) * proporcao_pico
    return 1.0


def _calcular_multiplicador_noturno(total_horas: float, horas_noturnas: float) -> float:
    """
    Calcula o multiplicador noturno baseado na proporção de horas noturnas.
    """
    if total_horas <= 0 or horas_noturnas <= 0:
        return 1.0
    proporcao = horas_noturnas / total_horas
    if proporcao >= 0.5:
        return MULT_NOTURNO
    elif proporcao > 0:
        return 1.0 + (MULT_NOTURNO - 1.0) * proporcao
    return 1.0


# ---------------------------------------------------------------------------
# Função principal de cálculo
# ---------------------------------------------------------------------------
def calcular_total_horas(hora_entrada: str = "08:00", hora_saida: str = "17:00") -> dict:
    """
    Calcula o total de horas trabalhadas no turno, suportando jornadas
    noturnas que cruzam a meia-noite.
    """
    resultado = {
        "total_horas": 8.0,
        "hora_entrada": hora_entrada or "08:00",
        "hora_saida": hora_saida or "17:00",
        "cruzou_meia_noite": False,
        "horas_noturnas": 0.0,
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
            m_tot2 += 24 * 60
        diff_min = m_tot2 - m_tot1
        resultado["total_horas"] = round(diff_min / 60.0, 2)
        resultado["cruzou_meia_noite"] = cruzou
        resultado["horas_noturnas"] = _horas_noturnas(hora_entrada, hora_saida)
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
    Calcula a tarifa dinâmica com inteligência de precificação:
    - Valores de tabela por função
    - Multiplicador por dia da semana (sábado +25%, domingo +50%)
    - Multiplicador por horário noturno (22h-06h: +30%)
    - Multiplicador por horário de pico (07-09h, 17-19h: +20%)
    - Multiplicador por feriado/dia especial (+75%)
    - Agendado com antecedência (>7 dias): valor de tabela (sem surcharges)
    - Demanda dinâmica e urgência para agendamentos próximos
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
    horas_noturnas = horas["horas_noturnas"]
    hora_entrada = horas["hora_entrada"]
    hora_saida = horas["hora_saida"]

    valor_hora_base = round(valor_diaria_base_8h / 8.0, 2)
    valor_base_calculado = round(valor_hora_base * total_horas, 2)

    # --- Multiplicadores inteligentes ---
    mult_dia_semana = MULT_DIA_SEMANA.get(data_inicio.weekday(), 1.00) if data_inicio else 1.00

    is_especial, nome_especial = eh_dia_especial(data_inicio) if data_inicio else (False, None)
    mult_feriado = 1.75 if is_especial else 1.00

    mult_noturno = _calcular_multiplicador_noturno(total_horas, horas_noturnas)

    mult_pico = _calcular_multiplicador_pico(hora_entrada, hora_saida)

    # --- Lógica de agendamento com antecedência ---
    agendado_com_antecedencia = False
    adicional_urgencia = 0.0

    if data_inicio:
        hoje = date.today()
        dias_ate_vaga = (data_inicio - hoje).days

        if dias_ate_vaga >= DIAS_ANTECEDENCIA_TABELA:
            # Agendado com antecedência: valor de tabela, sem multiplicadores dinâmicos
            agendado_com_antecedencia = True
            multiplicador_demanda = 1.0
            mult_dia_semana = 1.00
            mult_feriado = 1.00
            mult_noturno = 1.00
            mult_pico = 1.00
        elif dias_ate_vaga <= 1:
            adicional_urgencia = 25.00
        elif dias_ate_vaga <= 3:
            adicional_urgencia = 15.00

    # Demanda dinâmica (apenas se não for agendado com antecedência)
    if not agendado_com_antecedencia and consultar_banco:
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

    if not agendado_com_antecedencia:
        demanda_ratio = (vagas_abertas_no_raio + 1) / max(profissionais_disponiveis_no_raio, 1)
        multiplicador_demanda = 1.0 + (demanda_ratio - 1.0) * 0.35
        multiplicador_demanda = max(mult_min, min(multiplicador_demanda, mult_max))

    # --- Cálculo final do valor ---
    # Aplica multiplicadores inteligentes (somente se não for agendado com antecedência)
    multiplicador_total = round(
        mult_dia_semana * mult_feriado * mult_noturno * mult_pico, 2
    ) if not agendado_com_antecedencia else 1.0

    valor_com_multiplicadores = round(valor_base_calculado * multiplicador_total, 2)
    valor_calculado = valor_com_multiplicadores + adicional_urgencia
    valor_final = round(valor_calculado, 2)

    return {
        "valor_base": valor_base_calculado,
        "valor_diaria_base_8h": valor_diaria_base_8h,
        "valor_hora_base": valor_hora_base,
        "total_horas": total_horas,
        "hora_entrada": hora_entrada,
        "hora_saida": hora_saida,
        "cruzou_meia_noite": cruzou_meia_noite,
        "horas_noturnas": horas_noturnas,
        "multiplicador_dinamico": round(multiplicador_demanda, 2),
        "multiplicador_dia_semana": mult_dia_semana,
        "multiplicador_feriado": mult_feriado,
        "multiplicador_noturno": mult_noturno,
        "multiplicador_pico": mult_pico,
        "multiplicador_total": multiplicador_total,
        "adicional_urgencia": adicional_urgencia,
        "valor_final": valor_final,
        "agendado_com_antecedencia": agendado_com_antecedencia,
        "dia_especial": nome_especial,
        "eh_feriado": is_especial,
        "detalhes_calculo": {
            "funcao": funcao,
            "regiao": regiao_sjc,
            "data": data_inicio.isoformat() if data_inicio else None,
            "dia_semana": data_inicio.strftime("%A") if data_inicio else None,
            "vagas_abertas_analisadas": vagas_abertas_no_raio,
            "profissionais_disponiveis_analisados": profissionais_disponiveis_no_raio,
            "fator_demanda": round((vagas_abertas_no_raio + 1) / max(profissionais_disponiveis_no_raio, 1), 2) if not agendado_com_antecedencia else None,
            "calculado_em": datetime.now(timezone.utc).isoformat()
        }
    }


def calcular_valor_pacote(
    db: Session,
    funcao: str,
    datas_iso: List[str],
    regiao_sjc: str = "São José dos Campos - SP",
    hora_entrada: str = "08:00",
    hora_saida: str = "17:00",
    consultar_banco: bool = True,
) -> Dict[str, Any]:
    """
    Calcula o valor de um pacote de múltiplas datas.
    Retorna detalhamento por data (cada uma com seu valor individual, considerando
    urgência específica de cada data) e o valor total somado do pacote.

    Todas as datas internas são ISO (YYYY-MM-DD). A formatação dd/mm/aaaa fica
    a cargo da camada de apresentação (templates/JS).
    """
    from datetime import date as _date

    datas_parse: List[_date] = []
    for d_iso in datas_iso:
        try:
            datas_parse.append(_date.fromisoformat(d_iso.strip()))
        except Exception:
            raise ValueError(f"Data inválida: {d_iso}. Use o formato YYYY-MM-DD.")

    if not datas_parse:
        raise ValueError("Pelo menos uma data deve ser informada.")

    detalhamento_por_data: List[SimpleNamespace] = []
    total_pacote = 0.0

    for d in datas_parse:
        resultado = calcular_valor_diaria(
            db=db,
            funcao=funcao,
            regiao_sjc=regiao_sjc,
            data_inicio=d,
            hora_entrada=hora_entrada,
            hora_saida=hora_saida,
            consultar_banco=consultar_banco,
        )
        valor_individual = resultado["valor_final"]
        total_pacote += valor_individual
        detalhamento_por_data.append(SimpleNamespace(
            data_iso=d.isoformat(),
            data_br=d.strftime("%d/%m/%Y"),
            dia_semana=d.strftime("%A"),
            valor_final=round(valor_individual, 2),
            valor_base=resultado["valor_base"],
            multiplicador_dinamico=resultado["multiplicador_dinamico"],
            multiplicador_total=resultado["multiplicador_total"],
            total_horas=resultado["total_horas"],
            hora_entrada=resultado["hora_entrada"],
            hora_saida=resultado["hora_saida"],
            dia_especial=resultado.get("dia_especial"),
            eh_feriado=resultado.get("eh_feriado"),
            agendado_com_antecedencia=resultado.get("agendado_com_antecedencia"),
            adicional_urgencia=resultado.get("adicional_urgencia", 0.0),
            cruzou_meia_noite=resultado.get("cruzou_meia_noite", False),
            valor_hora_base=resultado.get("valor_hora_base", 0.0),
            detalhes_calculo=SimpleNamespace(
                profissionais_disponiveis_analisados=resultado.get("detalhes_calculo", {}).get("profissionais_disponiveis_analisados", 0),
            ),
        ))

    total_pacote = round(total_pacote, 2)
    valor_medio_por_diaria = round(total_pacote / len(datas_parse), 2) if datas_parse else 0.0

    return SimpleNamespace(
        funcao=funcao,
        regiao=regiao_sjc,
        hora_entrada=hora_entrada,
        hora_saida=hora_saida,
        quantidade_diarias=len(datas_parse),
        valor_por_diaria_media=valor_medio_por_diaria,
        valor_total_pacote=total_pacote,
        datas_iso=[d.isoformat() for d in datas_parse],
        datas_br=[d.strftime("%d/%m/%Y") for d in datas_parse],
        detalhamento_por_data=detalhamento_por_data,
        periodo=f"{datas_parse[0].strftime('%d/%m/%Y')} a {datas_parse[-1].strftime('%d/%m/%Y')}" if len(datas_parse) > 1 else datas_parse[0].strftime("%d/%m/%Y"),
        calculado_em=datetime.now(timezone.utc).isoformat(),
    )