"""
Motor de Precificação Dinâmica - RM Express
===========================================

Calcula o valor de diárias e pacotes com base em 20 variáveis, aplicando
piso/teto e gerando um breakdown detalhado para auditoria.

Fórmula geral:
    valor_base     = piso_regional_cct * (duracao_horas / 8.0)
    multiplicadores = produto dos 11 multiplicadores (dia_semana, feriado,
                      noturno, pico, oferta_demanda, taxa_aceite,
                      sazonalidade, tempo_aceite, especializacao,
                      risco_cliente, tributos)
    valor_bruto    = valor_base * multiplicadores
    adicionais     = soma dos 6 adicionais (insalubridade, certificacoes,
                      esforco_volume, distancia, acesso, urgencia)
    valor_bruto_t  = valor_bruto + adicionais
    descontos      = desconto_pacote + suporte_local (cap 30%)
    valor_liquido  = valor_bruto_t * (1 - descontos)
    valor_final    = clamp(valor_liquido, min_diaria, max_diaria)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field, validator

from app.models import RegraPrecificacao, PromocaoPrecificacao


# ============================================================================
# 1. MODELOS DE ENTRADA / SAÍDA
# ============================================================================

class TurnoEnum(str):
    MANHA = "manha"      # 06:00 - 12:00
    TARDE = "tarde"      # 12:00 - 18:00
    NOITE = "noite"      # 18:00 - 06:00 (sobrepõe 22h-06h)
    INTEGRAL = "integral"  # 08:00 - 18:00 (8h)


class NivelFuncao(str):
    AUXILIAR = "auxiliar"      # Auxiliar de limpeza, ajudante geral
    OPERACIONAL = "operacional"  # Operador de caixa, recepção, copeira
    TECNICO = "tecnico"        # Técnico, enfermeiro, motorista especializado
    ESPECIALISTA = "especialista"  # Enfermeiro, técnico de segurança, etc.


class InsalubridadeEnum(str):
    NAO = "nao"
    BAIXA = "baixa"      # 10%
    MEDIA = "media"      # 20%
    ALTA = "alta"        # 40%


class PericulosidadeEnum(str):
    NAO = "nao"
    SIM = "sim"          # 30% adicional


class RiscoClienteEnum(str):
    BAIXO = "baixo"      # Histórico bom
    MEDIO = "medio"      # Algumas intercorrências
    ALTO = "alto"        # Muitos cancelamentos/inadimplência


class AcessoTransporteEnum(str):
    BOA = "boa"          # Transporte público disponível
    REGULAR = "regular"  # Poucas opções
    DIFICIL = "dificil"  # Sem transporte público no horário


# ---------------------------------------------------------------------------
# Request / Response Schemas (Pydantic)
# ---------------------------------------------------------------------------

class PrecificacaoInput(BaseModel):
    """Entrada completa de todas as 20 variáveis de precificação."""

    # --- Identificação ---
    funcao: str = Field(..., description="Função/ cargo da vaga")
    regiao: str = Field(default="São José dos Campos - SP", description="Região/município")

    # --- Tempo, calendário e turno (1-5) ---
    data_vaga: Optional[date] = Field(None, description="Data da vaga (YYYY-MM-DD)")
    hora_entrada: str = Field(default="08:00", description="HH:MM")
    hora_saida: str = Field(default="17:00", description="HH:MM")
    duracao_horas: Optional[float] = Field(None, description="Horas trabalhadas. Se não informado, derivado de entrada/saída.")
    turno: str = Field(default="integral", description="manha|tarde|noite|integral")
    dia_da_semana: Optional[str] = Field(None, description="seg|ter|qua|sex|sab|dom. Se não informado, derivado da data.")
    feriado_ou_vespera: bool = Field(default=False, description="É feriado ou véspera de feriado")
    urgencia_antecedencia: str = Field(default="48h_plus", description="mesmo_dia|ate_6h|ate_24h|ate_48h|48h_plus")

    # --- Oferta, demanda e tempo de fila (6-9) ---
    razao_oferta_demanda: Optional[float] = Field(None, description="vagas_abertas / profissionais_disponiveis. Se não informado, calculado do banco.")
    taxa_historica_aceite: Optional[float] = Field(None, description="0.0 a 1.0 - histórico de preenchimento da função/região")
    sazonalidade_eventos: bool = Field(default=False, description="Data com alta demanda (feiras, final de ano, etc.)")
    tempo_sem_aceite_horas: Optional[float] = Field(None, description="Horas que a vaga já ficou aberta (para escalonamento)")

    # --- Função, complexidade e risco (10-13) ---
    nivel_funcao: str = Field(default="operacional", description="auxiliar|operacional|tecnico|especialista")
    insalubridade: str = Field(default="nao", description="nao|baixa|media|alta")
    periculosidade: str = Field(default="nao", description="nao|sim")
    certificacoes_epis: List[str] = Field(default_factory=list, description="Lista de certificações: NR10, NR35, CNH, brigada, EPI_especial")
    esforco_volume: Optional[float] = Field(None, description="Valor em R$ de esforço adicional (metragem, volume carga, porte evento)")

    # --- Localização e deslocamento (14-16) ---
    distancia_raio_km: Optional[float] = Field(None, description="Distância do profissional até o posto (km)")
    acesso_transporte: str = Field(default="boa", description="boa|regular|dificil")
    piso_regional_cct: Optional[float] = Field(None, description="Piso salarial regional/CCT da função. Se não informado, usado valor de tabela.")

    # --- Formato comercial, risco e margem (17-20) ---
    desconto_pacote: float = Field(default=0.0, description="Desconto percentual para pacote multi-dia (0.0 a 0.30)")
    suporte_local: bool = Field(default=False, description="Empresa oferece refeição/VR/estacionamento/fretado")
    risco_cliente: str = Field(default="baixo", description="baixo|medio|alto")
    margem_tributos_taxas: float = Field(default=0.15, description="Margem de tributos + taxa plataforma (0.0 a 0.50)")

    # --- Controles ---
    min_diaria: Optional[float] = Field(None, description="Piso mínimo da diária. Se não informado, usado valor de tabela * 0.85.")
    max_diaria: Optional[float] = Field(None, description="Teto de segurança. Se não informado, usado valor de tabela * 1.80.")
    revisao_manual: bool = Field(default=False, description="Se True, força flag de revisão admin mesmo dentro do teto")

    @validator("hora_entrada", "hora_saida")
    def validar_hora(cls, v):
        try:
            datetime.strptime(v, "%H:%M")
        except Exception:
            raise ValueError("Hora deve estar no formato HH:MM")
        return v

    @validator("desconto_pacote")
    def validar_desconto(cls, v):
        return max(0.0, min(0.30, v))

    @validator("margem_tributos_taxas")
    def validar_margem(cls, v):
        return max(0.0, min(0.50, v))


class FatorAuditoria(BaseModel):
    """Um fator individual do breakdown de auditoria."""
    variavel: str
    descricao: str
    valor_entrada: Any
    fator_aplicado: float
    impacto_reais: float
    observacao: Optional[str] = None


class PrecificacaoResultado(BaseModel):
    """Resultado completo da cotação com breakdown para auditoria."""

    # Valores finais
    valor_calculado: float = Field(..., description="Valor final da diária (após piso/teto)")
    valor_por_dia: Dict[str, float] = Field(..., description="Para pacotes: { 'YYYY-MM-DD': valor, ... }")
    valor_total_pacote: float = Field(..., description="Soma de todas as diárias (para pacotes)")
    quantidade_diarias: int = Field(1, description="Número de diárias no pacote")

    # Valores intermediários
    valor_base: float = Field(..., description="Valor base antes de multiplicadores")
    valor_bruto: float = Field(..., description="Valor após multiplicadores, antes de adicionais")
    valor_com_adicionais: float = Field(..., description="Valor após adicionais somáveis")
    valor_com_descontos: float = Field(..., description="Valor após descontos (pacote/suporte)")
    valor_final_bruto: float = Field(..., description="Valor antes do clamp (piso/teto)")

    # Piso/teto
    min_diaria: float = Field(..., description="Piso aplicado")
    max_diaria: float = Field(..., description="Teto aplicado")
    atingiu_piso: bool = Field(False, description="Foi limitado pelo piso")
    atingiu_teto: bool = Field(False, description="Foi limitado pelo teto")
    requer_revisao_manual: bool = Field(False, description="Requer revisão admin (flag ou teto excedido)")

    # Comissão da plataforma (clamp estrito [0.05, 0.40])
    comissao_percentual: float = Field(0.15, description="Percentual de comissão da plataforma (5% a 40%)")
    valor_comissao: float = Field(0.0, description="Valor da comissão em R$")
    valor_profissional: float = Field(0.0, description="Valor líquido ao profissional (valor_total - comissao)")
    valor_total_empresa: float = Field(0.0, description="Valor total cobrado da empresa")

    # Configuração e versão de precificação (auditoria)
    pricing_version: str = Field("1.0.0", description="Versão da regra de precificação aplicada")
    promocao_aplicada: Optional[str] = Field(None, description="Código da promoção/cupom aplicado, se houver")

    # Breakdown para auditoria
    breakdown: List[FatorAuditoria] = Field(default_factory=list, description="Lista de fatores aplicados")
    multiplicador_total: float = Field(1.0, description="Produto de todos os multiplicadores")
    total_adicionais: float = Field(0.0, description="Soma de todos os adicionais")
    total_descontos: float = Field(0.0, description="Soma de todos os descontos")

    # Metadados
    funcao: str = Field(...)
    regiao: str = Field(...)
    calculado_em: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    observacoes: List[str] = Field(default_factory=list)


# ============================================================================
# 2. TABELAS DE REFERÊNCIA
# ---------------------------------------------------------------------------
# Valores base por nível de função (jornada padrão de 8h)
# ---------------------------------------------------------------------------

VALORES_BASE_NIVEL = {
    NivelFuncao.AUXILIAR: 140.00,
    NivelFuncao.OPERACIONAL: 165.00,
    NivelFuncao.TECNICO: 210.00,
    NivelFuncao.ESPECIALISTA: 280.00,
}

# Multiplicador por dia da semana (seg=0 ... dom=6)
MULT_DIA_SEMANA = {
    0: 1.00,  # Segunda
    1: 1.00,  # Terça
    2: 1.00,  # Quarta
    3: 1.00,  # Quinta
    4: 1.10,  # Sexta (+10%)
    5: 1.25,  # Sábado (+25%)
    6: 1.50,  # Domingo (+50%)
}

# Horário noturno: 22:00 às 06:00
HORA_NOITE_INICIO = 22
HORA_NOITE_FIM = 6
MULT_NOTURNO_MAX = 1.30

# Horários de pico
HORARIOS_PICO = [(7, 9), (17, 19)]
MULT_PICO_MAX = 1.20

# Feriado / véspera
MULT_FERIADO = 1.75
MULT_VESPERA = 1.20

# Urgência (adicional fixo em R$)
ADICIONAL_URGENCIA = {
    "mesmo_dia": 50.00,
    "ate_6h": 35.00,
    "ate_24h": 20.00,
    "ate_48h": 10.00,
    "48h_plus": 0.00,
}

# Insalubridade (percentual sobre valor base)
INSALUBRIDADE_PCT = {
    InsalubridadeEnum.NAO: 0.00,
    InsalubridadeEnum.BAIXA: 0.10,
    InsalubridadeEnum.MEDIA: 0.20,
    InsalubridadeEnum.ALTA: 0.40,
}

# Periculosidade (percentual sobre valor base)
PERICULOSIDADE_PCT = {
    PericulosidadeEnum.NAO: 0.00,
    PericulosidadeEnum.SIM: 0.30,
}

# Certificações (adicional fixo por certificação)
CERTIFICACAO_VALOR = {
    "NR10": 25.00,
    "NR35": 25.00,
    "CNH": 15.00,
    "BRIGADA": 15.00,
    "EPI_ESPECIAL": 10.00,
}

# Risco cliente (multiplicador)
RISCO_CLIENTE_MULT = {
    RiscoClienteEnum.BAIXO: 1.00,
    RiscoClienteEnum.MEDIO: 1.10,
    RiscoClienteEnum.ALTO: 1.25,
}

# Nível função (multiplicador sobre valor base)
NIVEL_FUNCAO_MULT = {
    NivelFuncao.AUXILIAR: 1.00,
    NivelFuncao.OPERACIONAL: 1.15,
    NivelFuncao.TECNICO: 1.40,
    NivelFuncao.ESPECIALISTA: 1.85,
}

# Acesso transporte (adicional fixo)
ACESSO_TRANSPORTE_VALOR = {
    AcessoTransporteEnum.BOA: 0.00,
    AcessoTransporteEnum.REGULAR: 15.00,
    AcessoTransporteEnum.DIFICIL: 30.00,
}

# Distância (R$ por km acima de 10km)
DISTANCIA_VALOR_POR_KM = 2.50
DISTANCIA_FRANQUIA_KM = 10.0

# Suporte local (desconto percentual - benefícios reduzem custo)
SUPORTE_LOCAL_DESCONTO = 0.05  # 5% de desconto se oferece suporte

# Limite máximo de descontos combinados
DESCONTO_MAX_COMBINADO = 0.30


# ============================================================================
# 3. FUNÇÕES AUXILIARES DE CÁLCULO
# ============================================================================

def _parse_hora(hora_str: str) -> Tuple[int, int]:
    """Converte 'HH:MM' para (hora, minuto)."""
    partes = str(hora_str).strip().split(":")
    return int(partes[0]), int(partes[1]) if len(partes) > 1 else 0


def _hora_para_minutos(h: int, m: int) -> int:
    return h * 60 + m


def _minutos_para_hora(minutos: int) -> str:
    h = minutos // 60
    m = minutos % 60
    return f"{h:02d}:{m:02d}"


def _duracao_horas(hora_entrada: str, hora_saida: str) -> float:
    """Calcula duração em horas, suportando cruzamento de meia-noite."""
    h1, m1 = _parse_hora(hora_entrada)
    h2, m2 = _parse_hora(hora_saida)
    tot1 = _hora_para_minutos(h1, m1)
    tot2 = _hora_para_minutos(h2, m2)
    if tot2 <= tot1:
        tot2 += 24 * 60
    return round((tot2 - tot1) / 60.0, 2)


def _horas_noturnas(hora_entrada: str, hora_saida: str) -> float:
    """Calcula horas trabalhadas na faixa noturna (22:00-06:00)."""
    h1, m1 = _parse_hora(hora_entrada)
    h2, m2 = _parse_hora(hora_saida)
    tot1 = _hora_para_minutos(h1, m1)
    tot2 = _hora_para_minutos(h2, m2)
    cruzou = tot2 <= tot1
    if cruzou:
        tot2 += 24 * 60

    noite_inicio = HORA_NOITE_INICIO * 60       # 1320
    noite_fim = HORA_NOITE_FIM * 60 + 24 * 60   # 1800

    inter_inicio = max(tot1, noite_inicio)
    inter_fim = min(tot2, noite_fim)

    if inter_fim > inter_inicio:
        return round((inter_fim - inter_inicio) / 60.0, 2)
    return 0.0


def _proporcao_pico(hora_entrada: str, hora_saida: str) -> float:
    """Proporção do turno dentro de horários de pico (07-09h, 17-19h)."""
    h1, m1 = _parse_hora(hora_entrada)
    h2, m2 = _parse_hora(hora_saida)
    tot1 = _hora_para_minutos(h1, m1)
    tot2 = _hora_para_minutos(h2, m2)
    if tot2 <= tot1:
        tot2 += 24 * 60

    total_min = tot2 - tot1
    if total_min <= 0:
        return 0.0

    pico_min = 0
    minuto = tot1
    while minuto < tot2:
        hora = (minuto // 60) % 24
        for ini, fim in HORARIOS_PICO:
            if ini * 60 <= minuto < fim * 60:
                pico_min += 1
                break
        minuto += 1

    return pico_min / total_min


def _eh_feriado(data: date) -> Tuple[bool, Optional[str]]:
    """Verifica se é feriado nacional brasileiro."""
    from app.services.precificacao import eh_feriado as _eh_feriado_antigo
    return _eh_feriado_antigo(data)


def _eh_vespera_feriado(data: date) -> bool:
    """Verifica se é véspera de feriado (dia anterior a feriado)."""
    amanha = data + timedelta(days=1)
    is_feriado, _ = _eh_feriado(amanha)
    return is_feriado


def _dia_da_semana_numero(data: Optional[date], dia_da_semana: Optional[str]) -> int:
    """Retorna 0=seg ... 6=dom."""
    if dia_da_semana:
        mapa = {"seg": 0, "ter": 1, "qua": 2, "sex": 4, "sab": 5, "dom": 6}
        # Nota: quarta=3, não 2
        mapa["qua"] = 3
        return mapa.get(dia_da_semana.lower(), datetime.now().weekday())
    if data:
        return data.weekday()
    return datetime.now().weekday()


# ============================================================================
# 4. MOTOR DE PRECIFICAÇÃO - CÁLCULOS INDIVIDUAIS
# ============================================================================

def _calc_dia_semana(data: Optional[date], dia_da_semana: Optional[str]) -> Tuple[float, FatorAuditoria]:
    num = _dia_da_semana_numero(data, dia_da_semana)
    mult = MULT_DIA_SEMANA.get(num, 1.00)
    nomes = {0: "Segunda", 1: "Terça", 2: "Quarta", 3: "Quarta", 4: "Sexta", 5: "Sábado", 6: "Domingo"}
    desc = nomes.get(num, "Dia úm")
    fator = FatorAuditoria(
        variavel="dia_da_semana",
        descricao=f"Dia da semana: {desc}",
        valor_entrada=dia_da_semana or (data.isoformat() if data else "hoje"),
        fator_aplicado=mult,
        impacto_reais=0.0,  # será preenchido depois
        observacao="Seg–qui: 1.00 | Sex: 1.10 | Sáb: 1.25 | Dom: 1.50",
    )
    return mult, fator


def _calc_feriado(data: Optional[date], feriado_ou_vespera: bool) -> Tuple[float, FatorAuditoria]:
    is_feriado, nome_feriado = _eh_feriado(data) if data else (False, None)
    is_vespera = _eh_vespera_feriado(data) if data else False

    if feriado_ou_vespera or is_feriado:
        mult = MULT_FERIADO
        desc = f"Feriado: {nome_feriado}" if nome_feriado else "Feriado informado"
        obs = "Multiplicador 1.75 para feriados nacionais/estaduais"
    elif is_vespera:
        mult = MULT_VESPERA
        desc = "Véspera de feriado"
        obs = "Multiplicador 1.20 para véspera de feriado"
    else:
        mult = 1.00
        desc = "Dia comum"
        obs = "Sem feriado ou véspera"

    fator = FatorAuditoria(
        variavel="feriado_ou_vespera",
        descricao=desc,
        valor_entrada=feriado_ou_vespera,
        fator_aplicado=mult,
        impacto_reais=0.0,
        observacao=obs,
    )
    return mult, fator


def _calc_noturno(hora_entrada: str, hora_saida: str, total_horas: float) -> Tuple[float, FatorAuditoria]:
    horas_noite = _horas_noturnas(hora_entrada, hora_saida)
    if total_horas <= 0 or horas_noite <= 0:
        fator = FatorAuditoria(
            variavel="turno_noturno",
            descricao="Turno noturno (22h-06h)",
            valor_entrada=f"{hora_entrada}-{hora_saida}",
            fator_aplicado=1.00,
            impacto_reais=0.0,
            observacao="Sem horas noturnas no turno",
        )
        return 1.00, fator

    proporcao = horas_noite / total_horas
    if proporcao >= 0.5:
        mult = MULT_NOTURNO_MAX
    else:
        mult = 1.0 + (MULT_NOTURNO_MAX - 1.0) * proporcao

    fator = FatorAuditoria(
        variavel="turno_noturno",
        descricao=f"Turno noturno: {horas_noite}h de {total_horas}h ({proporcao*100:.0f}%)",
        valor_entrada=f"{hora_entrada}-{hora_saida}",
        fator_aplicado=round(mult, 2),
        impacto_reais=0.0,
        observacao="Faixa noturna 22h-06h: até +30% proporcional",
    )
    return mult, fator


def _calc_pico(hora_entrada: str, hora_saida: str) -> Tuple[float, FatorAuditoria]:
    prop = _proporcao_pico(hora_entrada, hora_saida)
    if prop <= 0:
        fator = FatorAuditoria(
            variavel="horario_pico",
            descricao="Horário de pico (07-09h, 17-19h)",
            valor_entrada=f"{hora_entrada}-{hora_saida}",
            fator_aplicado=1.00,
            impacto_reais=0.0,
            observacao="Sem horas em horário de pico",
        )
        return 1.00, fator

    if prop >= 0.5:
        mult = MULT_PICO_MAX
    else:
        mult = 1.0 + (MULT_PICO_MAX - 1.0) * prop

    fator = FatorAuditoria(
        variavel="horario_pico",
        descricao=f"Horário de pico: {prop*100:.0f}% do turno",
        valor_entrada=f"{hora_entrada}-{hora_saida}",
        fator_aplicado=round(mult, 2),
        impacto_reais=0.0,
        observacao="Picos 07-09h e 17-19h: até +20% proporcional",
    )
    return mult, fator


def _calc_jornada(duracao_horas: float) -> Tuple[float, FatorAuditoria]:
    """Proporcional a 8h: 4h=0.5, 8h=1.0, 12h=1.5."""
    if duracao_horas <= 0:
        duracao_horas = 8.0
    mult = duracao_horas / 8.0
    # Hora extra acima de 8h tem acréscimo de 25% por hora extra
    if duracao_horas > 8:
        he = duracao_horas - 8
        mult = 1.0 + (he * 1.25 / 8.0)

    fator = FatorAuditoria(
        variavel="duracao_jornada",
        descricao=f"Duração da jornada: {duracao_horas}h (base 8h)",
        valor_entrada=duracao_horas,
        fator_aplicado=round(mult, 2),
        impacto_reais=0.0,
        observacao="Proporcional a 8h. Hora extra: +25%/hora acima de 8h",
    )
    return mult, fator


def _calc_urgencia(urgencia: str) -> Tuple[float, FatorAuditoria]:
    adicional = ADICIONAL_URGENCIA.get(urgencia, 0.0)
    desc_map = {
        "mesmo_dia": "Urgência: mesmo dia",
        "ate_6h": "Urgência: até 6h",
        "ate_24h": "Urgência: até 24h",
        "ate_48h": "Urgência: até 48h",
        "48h_plus": "Urgência: 48h+ (sem adicional)",
    }
    fator = FatorAuditoria(
        variavel="urgencia_antecedencia",
        descricao=desc_map.get(urgencia, "Sem urgência"),
        valor_entrada=urgencia,
        fator_aplicado=1.00,  # urgência é adicional somado, não multiplicador
        impacto_reais=adicional,
        observacao="Adicional fixo em R$ aplicado ao valor final",
    )
    return 1.00, fator, adicional


def _calc_oferta_demanda(razao: Optional[float]) -> Tuple[float, FatorAuditoria]:
    if razao is None or razao <= 0:
        razao = 1.0
    # Quanto mais vagas por profissional, maior o preço
    mult = 1.0 + (razao - 1.0) * 0.35
    mult = max(0.80, min(1.60, mult))

    fator = FatorAuditoria(
        variavel="razao_oferta_demanda",
        descricao=f"Razão oferta/demanda: {razao:.2f}",
        valor_entrada=razao,
        fator_aplicado=round(mult, 2),
        impacto_reais=0.0,
        observacao="Mais vagas por profissional = preço maior (clamp 0.80-1.60)",
    )
    return mult, fator


def _calc_taxa_aceite(taxa: Optional[float]) -> Tuple[float, FatorAuditoria]:
    if taxa is None:
        taxa = 0.50
    taxa = max(0.0, min(1.0, taxa))
    # Taxa baixa = difícil preencher = preço maior
    mult = 1.0 + (1.0 - taxa) * 0.25

    fator = FatorAuditoria(
        variavel="taxa_historica_aceite",
        descricao=f"Taxa histórica de aceite: {taxa*100:.0f}%",
        valor_entrada=taxa,
        fator_aplicado=round(mult, 2),
        impacto_reais=0.0,
        observacao="Taxa baixa = mais difícil preencher = preço maior (até +25%)",
    )
    return mult, fator


def _calc_sazonalidade(eventos: bool) -> Tuple[float, FatorAuditoria]:
    mult = 1.25 if eventos else 1.00
    fator = FatorAuditoria(
        variavel="sazonalidade_eventos",
        descricao="Sazonalidade de eventos" if eventos else "Sem sazonalidade especial",
        valor_entrada=eventos,
        fator_aplicado=mult,
        impacto_reais=0.0,
        observacao="Picos de calendário/feiras/final de ano: +25%",
    )
    return mult, fator


def _calc_tempo_aceite(horas: Optional[float]) -> Tuple[float, FatorAuditoria]:
    if horas is None or horas <= 0:
        fator = FatorAuditoria(
            variavel="tempo_sem_aceite",
            descricao="Tempo sem aceite: 0h",
            valor_entrada=horas,
            fator_aplicado=1.00,
            impacto_reais=0.0,
            observacao="Vaga recém-criada, sem escalonamento",
        )
        return 1.00, fator

    # Escalonamento gradual: quanto mais tempo aberto, maior o preço
    if horas <= 24:
        mult = 1.00
    elif horas <= 72:
        mult = 1.10
    elif horas <= 168:
        mult = 1.20
    else:
        mult = 1.35

    fator = FatorAuditoria(
        variavel="tempo_sem_aceite",
        descricao=f"Tempo sem aceite: {horas:.0f}h",
        valor_entrada=horas,
        fator_aplicado=mult,
        impacto_reais=0.0,
        observacao="Escalonamento gradual conforme vaga fica aberta",
    )
    return mult, fator


def _calc_especializacao(nivel: str) -> Tuple[float, FatorAuditoria]:
    mult = NIVEL_FUNCAO_MULT.get(nivel, 1.15)
    desc_map = {
        "auxiliar": "Auxiliar (limpeza, ajudante)",
        "operacional": "Operacional (caixa, recepção, copeira)",
        "tecnico": "Técnico (enfermagem, motorista especializado)",
        "especialista": "Especialista (enfermeiro, técnico segurança)",
    }
    fator = FatorAuditoria(
        variavel="funcao_especializacao",
        descricao=desc_map.get(nivel, "Operacional"),
        valor_entrada=nivel,
        fator_aplicado=mult,
        impacto_reais=0.0,
        observacao="Multiplicador sobre valor base por nível técnico",
    )
    return mult, fator


def _calc_insalubridade(insalubridade: str, periculosidade: str, valor_base: float) -> Tuple[float, FatorAuditoria, FatorAuditoria]:
    pct_insalubre = INSALUBRIDADE_PCT.get(insalubridade, 0.0)
    pct_perigoso = PERICULOSIDADE_PCT.get(periculosidade, 0.0)
    total_pct = pct_insalubre + pct_perigoso
    valor_adicional = round(valor_base * total_pct, 2)

    fator_ins = FatorAuditoria(
        variavel="insalubridade_periculosidade",
        descricao=f"Insalubridade: {insalubridade} ({pct_insalubre*100:.0f}%)",
        valor_entrada=insalubridade,
        fator_aplicado=pct_insalubre,
        impacto_reais=round(valor_base * pct_insalubre, 2),
        observacao="Adicional percentual sobre valor base",
    )
    fator_per = FatorAuditoria(
        variavel="insalubridade_periculosidade",
        descricao=f"Periculosidade: {periculosidade} ({pct_perigoso*100:.0f}%)",
        valor_entrada=periculosidade,
        fator_aplicado=pct_perigoso,
        impacto_reais=round(valor_base * pct_perigoso, 2),
        observacao="Adicional percentual sobre valor base",
    )
    return valor_adicional, fator_ins, fator_per


def _calc_certificacoes(certs: List[str]) -> Tuple[float, List[FatorAuditoria]]:
    total = 0.0
    fatores = []
    for cert in certs:
        valor = CERTIFICACAO_VALOR.get(cert.upper(), 0.0)
        total += valor
        fatores.append(FatorAuditoria(
            variavel="certificacoes_epis",
            descricao=f"Certificação: {cert}",
            valor_entrada=cert,
            fator_aplicado=1.00,
            impacto_reais=valor,
            observacao="Adicional fixo por certificação exigida",
        ))
    return total, fatores


def _calc_esforco_volume(esforco: Optional[float]) -> Tuple[float, FatorAuditoria]:
    valor = esforco or 0.0
    fator = FatorAuditoria(
        variavel="esforco_volume",
        descricao="Esforço/volume adicional",
        valor_entrada=esforco,
        fator_aplicado=1.00,
        impacto_reais=valor,
        observacao="Metragem, volume carga, porte do evento (em R$)",
    )
    return valor, fator


def _calc_distancia(km: Optional[float]) -> Tuple[float, FatorAuditoria]:
    if km is None or km <= DISTANCIA_FRANQUIA_KM:
        fator = FatorAuditoria(
            variavel="distancia_raio_km",
            descricao=f"Distância: {km or 0} km (dentro da franquia {DISTANCIA_FRANQUIA_KM} km)",
            valor_entrada=km,
            fator_aplicado=1.00,
            impacto_reais=0.0,
            observacao=f"Franquia de {DISTANCIA_FRANQUIA_KM} km sem cobrança",
        )
        return 0.0, fator

    km_cobravel = km - DISTANCIA_FRANQUIA_KM
    valor = round(km_cobravel * DISTANCIA_VALOR_POR_KM, 2)
    fator = FatorAuditoria(
        variavel="distancia_raio_km",
        descricao=f"Distância: {km} km ({km_cobravel} km cobráveis)",
        valor_entrada=km,
        fator_aplicado=1.00,
        impacto_reais=valor,
        observacao=f"R$ {DISTANCIA_VALOR_POR_KM}/km acima de {DISTANCIA_FRANQUIA_KM} km",
    )
    return valor, fator


def _calc_acesso_transporte(acesso: str) -> Tuple[float, FatorAuditoria]:
    valor = ACESSO_TRANSPORTE_VALOR.get(acesso, 0.0)
    desc_map = {
        "boa": "Transporte público disponível",
        "regular": "Poucas opções de transporte",
        "dificil": "Sem transporte público no horário",
    }
    fator = FatorAuditoria(
        variavel="acesso_transporte",
        descricao=desc_map.get(acesso, "Boa"),
        valor_entrada=acesso,
        fator_aplicado=1.00,
        impacto_reais=valor,
        observacao="Adicional fixo por dificuldade de acesso",
    )
    return valor, fator


def _calc_risco_cliente(risco: str) -> Tuple[float, FatorAuditoria]:
    mult = RISCO_CLIENTE_MULT.get(risco, 1.00)
    desc_map = {
        "baixo": "Risco baixo: histórico bom",
        "medio": "Risco médio: algumas intercorrências",
        "alto": "Risco alto: muitos cancelamentos/inadimplência",
    }
    fator = FatorAuditoria(
        variavel="risco_cliente",
        descricao=desc_map.get(risco, "Baixo"),
        valor_entrada=risco,
        fator_aplicado=mult,
        impacto_reais=0.0,
        observacao="Multiplicador por histórico da empresa",
    )
    return mult, fator


def _calc_tributos(margem: float) -> Tuple[float, FatorAuditoria]:
    mult = 1.0 + margem
    fator = FatorAuditoria(
        variavel="margem_tributos_taxas",
        descricao=f"Tributos + margem plataforma: {margem*100:.0f}%",
        valor_entrada=margem,
        fator_aplicado=mult,
        impacto_reais=0.0,
        observacao="Simples Nacional/IBS/CBS, taxa de pagamento e margem da plataforma",
    )
    return mult, fator


# ============================================================================
# 5.1. CONFIGURABILIDADE DE PRECIFICAÇÃO (banco + defaults/env)
# ============================================================================

def _carregar_config_precificacao(db, funcao: str, regiao: str) -> Tuple[Optional[RegraPrecificacao], Dict[str, Any]]:
    """
    Carrega a regra de precificação do banco para a função/região informada.
    Retorna (regra, config_dict) onde config_dict contém os valores efetivos
    (com defaults sensíveis quando não há regra no banco).
    """
    regra = None
    if db is not None:
        try:
            regra = db.query(RegraPrecificacao).filter(
                RegraPrecificacao.funcao == funcao,
                RegraPrecificacao.ativo == True,  # noqa: E712
            ).first()
        except Exception:
            regra = None

    nivel = entrada_nivel_funcao(funcao)

    if regra:
        mult_override = regra.multiplicador_override
        if mult_override is not None:
            mult_override = max(regra.multiplicador_min, min(regra.multiplicador_max, mult_override))

        config = {
            "valor_base_funcao": regra.valor_base_padrao,
            "multiplicador_override": mult_override,
            "multiplicador_min": regra.multiplicador_min,
            "multiplicador_max": regra.multiplicador_max,
            "comissao_base": max(0.05, min(0.40, regra.comissao_base)),
            "comissao_min": max(0.05, min(0.40, regra.comissao_min)),
            "comissao_max": max(0.05, min(0.40, regra.comissao_max)),
            "pricing_version": regra.pricing_version or "1.0.0",
        }
        return regra, config

    config = {
        "valor_base_funcao": VALORES_BASE_NIVEL.get(nivel, 165.00),
        "multiplicador_override": None,
        "multiplicador_min": 0.85,
        "multiplicador_max": 1.80,
        "comissao_base": 0.15,
        "comissao_min": 0.05,
        "comissao_max": 0.40,
        "pricing_version": "1.0.0",
    }
    return None, config


def entrada_nivel_funcao(funcao: str) -> str:
    """Mapeia nome da função para nível padrão quando não há regra específica."""
    f = funcao.lower()
    if any(k in f for k in ("especialista", "técnico de segurança", "enfermeiro")):
        return NivelFuncao.ESPECIALISTA
    if any(k in f for k in ("técnico", "enfermeiro", "motorista")):
        return NivelFuncao.TECNICO
    if any(k in f for k in ("operacional", "caixa", "recepcionista", "copeira", "recepção")):
        return NivelFuncao.OPERACIONAL
    return NivelFuncao.AUXILIAR


def _buscar_promocao_ativa(db, funcao: str, cidade: Optional[str], data_vaga: Optional[date]) -> Tuple[Optional[PromocaoPrecificacao], float]:
    """
    Busca uma promoção ativa aplicável à função/cidade/data informada.
    Retorna (promocao, desconto_percentual) ou (None, 0.0).
    """
    if db is None:
        return None, 0.0

    try:
        agora = date.today()
        query = db.query(PromocaoPrecificacao).filter(PromocaoPrecificacao.ativo == True)  # noqa: E712

        if data_vaga:
            query = query.filter(
                (PromocaoPrecificacao.data_inicio.is_(None)) | (PromocaoPrecificacao.data_inicio <= data_vaga),
                (PromocaoPrecificacao.data_fim.is_(None)) | (PromocaoPrecificacao.data_fim >= data_vaga),
            )
        else:
            query = query.filter(
                (PromocaoPrecificacao.data_inicio.is_(None)) | (PromocaoPrecificacao.data_inicio <= agora),
                (PromocaoPrecificacao.data_fim.is_(None)) | (PromocaoPrecificacao.data_fim >= agora),
            )

        query = query.filter(
            (PromocaoPrecificacao.funcao.is_(None)) | (PromocaoPrecificacao.funcao == funcao),
        )

        if cidade:
            query = query.filter(
                (PromocaoPrecificacao.cidade.is_(None)) | (PromocaoPrecificacao.cidade == cidade),
            )
        else:
            query = query.filter(PromocaoPrecificacao.cidade.is_(None))

        promocoes = query.all()
        if not promocoes:
            return None, 0.0

        melhor = max(promocoes, key=lambda p: p.desconto_percentual)
        desconto = max(0.0, min(0.30, melhor.desconto_percentual))
        return melhor, desconto
    except Exception:
        return None, 0.0


def _calcular_comissao(
    valor_final: float,
    comissao_base: float,
    comissao_min: float,
    comissao_max: float,
    tempo_sem_aceite_horas: Optional[float],
    promocao_desconto: float = 0.0,
) -> Tuple[float, float]:
    """
    Calcula a comissão da plataforma com clamp estrito em [comissao_min, comissao_max] (padrão [5%, 40%]).

    Regras:
    - Parte da comissao_base (clampada).
    - Redução gradual conforme tempo_sem_aceite: cada 24h sem aceite reduz 2 pontos
      percentuais, nunca abaixo de comissao_min.
    - Redução proporcional por desconto promocional ativo.
    - Clamp final estrito [comissao_min, comissao_max].

    Retorna (comissao_percentual, valor_comissao).
    """
    comissao = max(comissao_min, min(comissao_max, comissao_base))

    if tempo_sem_aceite_horas is not None and tempo_sem_aceite_horas > 0:
        blocos_24h = tempo_sem_aceite_horas / 24.0
        reducao_pontos = 0.02 * blocos_24h
        comissao = max(comissao_min, comissao - reducao_pontos)

    if promocao_desconto > 0:
        comissao = comissao * (1.0 - promocao_desconto)

    comissao = max(comissao_min, min(comissao_max, comissao))
    comissao = round(comissao, 4)

    valor_comissao = round(valor_final * comissao, 2)
    return comissao, valor_comissao


# ============================================================================
# 5. FUNÇÃO PRINCIPAL DE CÁLCULO
# ============================================================================

def calcular_precificacao(
    db,
    entrada: PrecificacaoInput,
) -> PrecificacaoResultado:
    """
    Calcula precificação dinâmica com as 20 variáveis.

    Retorna um PrecificacaoResultado com valor_calculado, valor_por_dia
    (para pacotes), breakdown detalhado e piso/teto aplicados.
    """
    breakdown: List[FatorAuditoria] = []
    observacoes: List[str] = []

    # ------------------------------------------------------------------
    # A. Determinar duração e valores base
    # ------------------------------------------------------------------
    duracao = entrada.duracao_horas or _duracao_horas(entrada.hora_entrada, entrada.hora_saida)
    if duracao <= 0:
        duracao = 8.0

    # Obter valor base da regra de precificação ou tabela padrão
    # Carregar configuração de precificação do banco (valor_base_funcao, comissões, pricing_version)
    regra, config_prec = _carregar_config_precificacao(db, entrada.funcao, entrada.regiao)
    piso_tabela = config_prec["valor_base_funcao"]
    mult_min = config_prec["multiplicador_min"]
    mult_max = config_prec["multiplicador_max"]

    # multiplicador_override: se houver, fixa min e max no valor override (clampado)
    mult_override = config_prec["multiplicador_override"]
    if mult_override is not None:
        mult_min = mult_override
        mult_max = mult_override

    # Piso regional/CCT (variável 16) sobrescreve se fornecido
    piso_regional = entrada.piso_regional_cct or piso_tabela

    # Valor base = piso * (duracao / 8)
    valor_base = round(piso_regional * (duracao / 8.0), 2)

    # Piso e teto defaults
    min_diaria = entrada.min_diaria if entrada.min_diaria is not None else round(piso_regional * mult_min, 2)
    max_diaria = entrada.max_diaria if entrada.max_diaria is not None else round(piso_regional * mult_max, 2)

    # ------------------------------------------------------------------
    # B. Calcular todos os multiplicadores (11 fatores)
    # ------------------------------------------------------------------
    mult_dia_semana, f_ds = _calc_dia_semana(entrada.data_vaga, entrada.dia_da_semana)
    breakdown.append(f_ds)

    mult_feriado, f_fer = _calc_feriado(entrada.data_vaga, entrada.feriado_ou_vespera)
    breakdown.append(f_fer)

    mult_noturno, f_not = _calc_noturno(entrada.hora_entrada, entrada.hora_saida, duracao)
    breakdown.append(f_not)

    mult_pico, f_pic = _calc_pico(entrada.hora_entrada, entrada.hora_saida)
    breakdown.append(f_pic)

    mult_oferta, f_of = _calc_oferta_demanda(entrada.razao_oferta_demanda)
    breakdown.append(f_of)

    mult_taxa, f_tx = _calc_taxa_aceite(entrada.taxa_historica_aceite)
    breakdown.append(f_tx)

    mult_saz, f_sz = _calc_sazonalidade(entrada.sazonalidade_eventos)
    breakdown.append(f_sz)

    mult_tempo, f_tp = _calc_tempo_aceite(entrada.tempo_sem_aceite_horas)
    breakdown.append(f_tp)

    mult_esp, f_es = _calc_especializacao(entrada.nivel_funcao)
    breakdown.append(f_es)

    mult_risco, f_rc = _calc_risco_cliente(entrada.risco_cliente)
    breakdown.append(f_rc)

    mult_trib, f_tr = _calc_tributos(entrada.margem_tributos_taxas)
    breakdown.append(f_tr)

    # Produto dos multiplicadores
    multiplicadores_lista = [
        mult_dia_semana, mult_feriado, mult_noturno, mult_pico,
        mult_oferta, mult_taxa, mult_saz, mult_tempo,
        mult_esp, mult_risco, mult_trib,
    ]
    multiplicador_total = round(
        mult_dia_semana * mult_feriado * mult_noturno * mult_pico *
        mult_oferta * mult_taxa * mult_saz * mult_tempo *
        mult_esp * mult_risco * mult_trib, 4
    )

    valor_bruto = round(valor_base * multiplicador_total, 2)

    # ------------------------------------------------------------------
    # C. Adicionais somáveis (6 fatores + urgência)
    # ------------------------------------------------------------------
    mult_jornada, f_jorn = _calc_jornada(duracao)
    # A jornada afeta o valor_base já (via duracao/8), mas registramos para auditoria
    breakdown.append(f_jorn)

    # Urgência (adicional fixo)
    mult_urg, f_urg, adicional_urg = _calc_urgencia(entrada.urgencia_antecedencia)
    breakdown.append(f_urg)

    # Insalubridade + Periculosidade
    adicional_ins_per, f_ins, f_per = _calc_insalubridade(
        entrada.insalubridade, entrada.periculosidade, valor_base
    )
    breakdown.append(f_ins)
    breakdown.append(f_per)

    # Certificações
    adicional_certs, f_certs = _calc_certificacoes(entrada.certificacoes_epis)
    breakdown.extend(f_certs)

    # Esforço/volume
    adicional_esforco, f_esf = _calc_esforco_volume(entrada.esforco_volume)
    breakdown.append(f_esf)

    # Distância
    adicional_dist, f_dist = _calc_distancia(entrada.distancia_raio_km)
    breakdown.append(f_dist)

    # Acesso transporte
    adicional_acesso, f_acesso = _calc_acesso_transporte(entrada.acesso_transporte)
    breakdown.append(f_acesso)

    total_adicionais = round(
        adicional_urg + adicional_ins_per + adicional_certs +
        adicional_esforco + adicional_dist + adicional_acesso, 2
    )

    valor_com_adicionais = round(valor_bruto + total_adicionais, 2)

    # ------------------------------------------------------------------
    # D. Descontos (pacote + suporte local)
    # ------------------------------------------------------------------
    desconto_suporte = SUPORTE_LOCAL_DESCONTO if entrada.suporte_local else 0.0
    desconto_total = round(
        min(entrada.desconto_pacote + desconto_suporte, DESCONTO_MAX_COMBINADO), 4
    )

    fator_desc = FatorAuditoria(
        variavel="desconto_pacote",
        descricao=f"Desconto pacote: {entrada.desconto_pacote*100:.0f}% + suporte local: {desconto_suporte*100:.0f}%",
        valor_entrada={"desconto_pacote": entrada.desconto_pacote, "suporte_local": entrada.suporte_local},
        fator_aplicado=(1.0 - desconto_total),
        impacto_reais=round(valor_com_adicionais * desconto_total, 2),
        observacao="Cap de 30% em descontos combinados",
    )
    breakdown.append(fator_desc)

    valor_com_descontos = round(valor_com_adicionais * (1.0 - desconto_total), 2)

    # ------------------------------------------------------------------
    # E. Piso / teto e revisão manual
    # ------------------------------------------------------------------
    valor_final_bruto = valor_com_descontos
    atingiu_piso = False
    atingiu_teto = False
    requer_revisao = entrada.revisao_manual

    if valor_final_bruto < min_diaria:
        valor_final_bruto = min_diaria
        atingiu_piso = True
        observacoes.append(f"Valor limitado ao piso mínimo de R$ {min_diaria:.2f}")

    if valor_final_bruto > max_diaria:
        valor_final_bruto = max_diaria
        atingiu_teto = True
        requer_revisao = True
        observacoes.append(f"Valor limitado ao teto de R$ {max_diaria:.2f} - requer revisão admin")

    valor_final = round(valor_final_bruto, 2)

    # ------------------------------------------------------------------
    # G. Comissão da plataforma (clamp [5%, 40%]) + promoção ativa
    # ------------------------------------------------------------------
    cidade = entrada.regiao  # ex.: "São José dos Campos - SP"
    promocao, desconto_promo = _buscar_promocao_ativa(db, entrada.funcao, cidade, entrada.data_vaga)
    promocao_codigo = promocao.codigo_cupom if promocao else None

    # Aplicar desconto promocional ao valor cobrado da empresa (se houver)
    if desconto_promo > 0:
        valor_com_promocao = round(valor_final * (1.0 - desconto_promo), 2)
        # Reaplicar piso/teto após desconto promocional
        if valor_com_promocao < min_diaria:
            valor_com_promocao = min_diaria
        if valor_com_promocao > max_diaria:
            valor_com_promocao = max_diaria
        valor_final = round(valor_com_promocao, 2)
        observacoes.append(f"Promoção aplicada: {promocao_codigo or 'ativa'} ({desconto_promo*100:.0f}% de desconto)")

    valor_total_empresa = valor_final

    comissao_percentual, valor_comissao = _calcular_comissao(
        valor_final=valor_final,
        comissao_base=config_prec["comissao_base"],
        comissao_min=config_prec["comissao_min"],
        comissao_max=config_prec["comissao_max"],
        tempo_sem_aceite_horas=entrada.tempo_sem_aceite_horas,
        promocao_desconto=desconto_promo,
    )
    valor_profissional = round(valor_final - valor_comissao, 2)
    pricing_version = config_prec["pricing_version"]

    # Preencher impacto_reais dos multiplicadores (agora que temos o valor base)
    for f in breakdown:
        if f.variavel in ("dia_da_semana", "feriado_ou_vespera", "turno_noturno",
                          "duracao_jornada", "razao_oferta_demanda", "taxa_historica_aceite",
                          "sazonalidade_eventos", "tempo_sem_aceite", "funcao_especializacao",
                          "risco_cliente", "margem_tributos_taxas"):
            # Impacto = (fator - 1.0) * valor_base
            f.impacto_reais = round((f.fator_aplicado - 1.0) * valor_base, 2)

    # ------------------------------------------------------------------
    # F. Montar resultado
    # ------------------------------------------------------------------
    valor_por_dia = {}
    if entrada.data_vaga:
        valor_por_dia[entrada.data_vaga.isoformat()] = valor_final

    return PrecificacaoResultado(
        valor_calculado=valor_final,
        valor_por_dia=valor_por_dia,
        valor_total_pacote=valor_final,
        quantidade_diarias=1,
        valor_base=valor_base,
        valor_bruto=valor_bruto,
        valor_com_adicionais=valor_com_adicionais,
        valor_com_descontos=valor_com_descontos,
        valor_final_bruto=valor_final_bruto,
        min_diaria=min_diaria,
        max_diaria=max_diaria,
        atingiu_piso=atingiu_piso,
        atingiu_teto=atingiu_teto,
        requer_revisao_manual=requer_revisao,
        breakdown=breakdown,
        multiplicador_total=multiplicador_total,
        total_adicionais=total_adicionais,
        total_descontos=round(desconto_total * 100, 2),
        funcao=entrada.funcao,
        regiao=entrada.regiao,
        comissao_percentual=comissao_percentual,
        valor_comissao=valor_comissao,
        valor_profissional=valor_profissional,
        valor_total_empresa=valor_total_empresa,
        pricing_version=pricing_version,
        promocao_aplicada=promocao_codigo,
        observacoes=observacoes,
    )


def calcular_precificacao_pacote(
    db,
    entrada: PrecificacaoInput,
    datas_iso: List[str],
) -> PrecificacaoResultado:
    """
    Calcula precificação para um pacote de múltiplas datas.
    Cada data é calculada individualmente e depois somada.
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

    resultados_por_data: List[PrecificacaoResultado] = []
    valor_por_dia: Dict[str, float] = {}
    total_pacote = 0.0

    for d in datas_parse:
        # Criar entrada modificada para cada data
        # Zera desconto_pacote aqui para não aplicar duas vezes (só no total do pacote)
        entrada_data = PrecificacaoInput(**entrada.dict())
        entrada_data.data_vaga = d
        entrada_data.desconto_pacote = 0.0  # desconto de pacote aplicado apenas no total
        # Derivar dia da semana da data
        entrada_data.dia_da_semana = None  # será derivado da data no cálculo

        resultado = calcular_precificacao(db, entrada_data)
        resultados_por_data.append(resultado)
        valor_por_dia[d.isoformat()] = resultado.valor_calculado
        total_pacote += resultado.valor_calculado

    total_pacote = round(total_pacote, 2)
    primeiro = resultados_por_data[0]

    # Combinar breakdowns (usar o primeiro como base, adicionar observações)
    breakdown_combinado = list(primeiro.breakdown)
    observacoes = list(primeiro.observacoes)

    # Aplicar desconto de pacote se houver múltiplas datas
    if len(datas_parse) > 1 and entrada.desconto_pacote > 0:
        desconto_pacote_pct = min(entrada.desconto_pacote, DESCONTO_MAX_COMBINADO)
        valor_com_desconto = round(total_pacote * (1.0 - desconto_pacote_pct), 2)
        # Reaplicar piso/teto após desconto
        if valor_com_desconto < primeiro.min_diaria * len(datas_parse):
            valor_com_desconto = primeiro.min_diaria * len(datas_parse)
        if valor_com_desconto > primeiro.max_diaria * len(datas_parse):
            valor_com_desconto = primeiro.max_diaria * len(datas_parse)
        total_pacote = round(valor_com_desconto, 2)
        observacoes.append(f"Desconto de pacote aplicado: {desconto_pacote_pct*100:.0f}%")

    # Atualizar valor_por_dia com valores finais (possivelmente ajustados pelo desconto)
    if len(datas_parse) > 1 and entrada.desconto_pacote > 0:
        fator_desc = 1.0 - min(entrada.desconto_pacote, DESCONTO_MAX_COMBINADO)
        for d_iso in valor_por_dia:
            valor_por_dia[d_iso] = round(valor_por_dia[d_iso] * fator_desc, 2)

    return PrecificacaoResultado(
        valor_calculado=total_pacote / len(datas_parse) if datas_parse else 0.0,
        valor_por_dia=valor_por_dia,
        valor_total_pacote=total_pacote,
        quantidade_diarias=len(datas_parse),
        valor_base=primeiro.valor_base,
        valor_bruto=primeiro.valor_bruto * len(datas_parse),
        valor_com_adicionais=primeiro.valor_com_adicionais * len(datas_parse),
        valor_com_descontos=total_pacote,
        valor_final_bruto=total_pacote,
        min_diaria=primeiro.min_diaria,
        max_diaria=primeiro.max_diaria,
        atingiu_piso=primeiro.atingiu_piso,
        atingiu_teto=primeiro.atingiu_teto,
        requer_revisao_manual=primeiro.requer_revisao_manual,
        breakdown=breakdown_combinado,
        multiplicador_total=primeiro.multiplicador_total,
        total_adicionais=primeiro.total_adicionais * len(datas_parse),
        total_descontos=primeiro.total_descontos,
        funcao=entrada.funcao,
        regiao=entrada.regiao,
        comissao_percentual=primeiro.comissao_percentual,
        valor_comissao=round(total_pacote * primeiro.comissao_percentual, 2),
        valor_profissional=round(total_pacote * (1.0 - primeiro.comissao_percentual), 2),
        valor_total_empresa=total_pacote,
        pricing_version=primeiro.pricing_version,
        promocao_aplicada=primeiro.promocao_aplicada,
        observacoes=observacoes,
    )