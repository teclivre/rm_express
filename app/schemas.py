from datetime import datetime, date
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field


# ---------------- Usuario ----------------
class UsuarioBase(BaseModel):
    email: str
    perfil: str  # "empresa" | "profissional"


class UsuarioCreate(UsuarioBase):
    senha: str


class UsuarioOut(UsuarioBase):
    id: int
    ativo: bool
    criado_em: datetime

    class Config:
        from_attributes = True


# ---------------- Empresa ----------------
class EmpresaBase(BaseModel):
    razao_social: str
    cnpj: str
    nome_fantasia: Optional[str] = None
    telefone: Optional[str] = None
    endereco: Optional[str] = None


class EmpresaCreate(EmpresaBase):
    usuario_id: int


class EmpresaOut(EmpresaBase):
    id: int
    usuario_id: int
    criado_em: datetime

    class Config:
        from_attributes = True


# ---------------- Profissional ----------------
class ProfissionalBase(BaseModel):
    nome_completo: str
    cpf: str
    telefone: Optional[str] = None


class ProfissionalCreate(ProfissionalBase):
    usuario_id: int


class ProfissionalOut(ProfissionalBase):
    id: int
    usuario_id: int
    criado_em: datetime

    class Config:
        from_attributes = True


# ---------------- Vaga ----------------
class VagaBase(BaseModel):
    titulo: str
    descricao: Optional[str] = None
    local: Optional[str] = None
    valor_diaria: float
    data_vaga: date
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class VagaCreate(VagaBase):
    empresa_id: int
    numero: Optional[str] = None
    bairro: Optional[str] = None
    cep: Optional[str] = None


class VagaOut(VagaBase):
    id: int
    empresa_id: int
    status: str
    profissional_id: Optional[int] = None
    criado_em: datetime
    aceito_em: Optional[datetime] = None

    class Config:
        from_attributes = True


# ---------------- Checkin ----------------
class CheckinBase(BaseModel):
    vaga_id: int
    profissional_id: int
    latitude: Optional[float] = None
    longitude: Optional[float] = None


class CheckinCreate(CheckinBase):
    pass


class CheckinOut(CheckinBase):
    id: int
    latitude_entrada: Optional[float] = None
    longitude_entrada: Optional[float] = None
    timestamp_entrada: Optional[datetime] = None
    latitude_saida: Optional[float] = None
    longitude_saida: Optional[float] = None
    timestamp_saida: Optional[datetime] = None

    class Config:
        from_attributes = True


# ---------------- Ações ----------------
class AceitarVagaRequest(BaseModel):
    profissional_id: int


class CheckinRequest(BaseModel):
    vaga_id: int
    profissional_id: int
    latitude: float
    longitude: float


# ---------------- Precificação Dinâmica ----------------

class PrecificacaoVariavelInput(BaseModel):
    """Variáveis individuais de entrada para cotação."""
    funcao: str = Field(..., description="Função/cargo da vaga")
    regiao: str = Field(default="São José dos Campos - SP")
    data_vaga: Optional[date] = Field(None)
    hora_entrada: str = Field(default="08:00")
    hora_saida: str = Field(default="17:00")
    duracao_horas: Optional[float] = Field(None)
    turno: str = Field(default="integral")
    dia_da_semana: Optional[str] = Field(None)
    feriado_ou_vespera: bool = Field(default=False)
    urgencia_antecedencia: str = Field(default="48h_plus")
    razao_oferta_demanda: Optional[float] = Field(None)
    taxa_historica_aceite: Optional[float] = Field(None)
    sazonalidade_eventos: bool = Field(default=False)
    tempo_sem_aceite_horas: Optional[float] = Field(None)
    nivel_funcao: str = Field(default="operacional")
    insalubridade: str = Field(default="nao")
    periculosidade: str = Field(default="nao")
    certificacoes_epis: List[str] = Field(default_factory=list)
    esforco_volume: Optional[float] = Field(None)
    distancia_raio_km: Optional[float] = Field(None)
    acesso_transporte: str = Field(default="boa")
    piso_regional_cct: Optional[float] = Field(None)
    desconto_pacote: float = Field(default=0.0)
    suporte_local: bool = Field(default=False)
    risco_cliente: str = Field(default="baixo")
    margem_tributos_taxas: float = Field(default=0.15)
    min_diaria: Optional[float] = Field(None)
    max_diaria: Optional[float] = Field(None)
    revisao_manual: bool = Field(default=False)


class FatorAuditoriaOut(BaseModel):
    """Fator individual do breakdown de auditoria."""
    variavel: str
    descricao: str
    valor_entrada: Any
    fator_aplicado: float
    impacto_reais: float
    observacao: Optional[str] = None


class PrecificacaoCotacaoOut(BaseModel):
    """Resultado da cotação com breakdown para auditoria."""
    valor_calculado: float
    valor_por_dia: Dict[str, float]
    valor_total_pacote: float
    quantidade_diarias: int
    valor_base: float
    valor_bruto: float
    valor_com_adicionais: float
    valor_com_descontos: float
    valor_final_bruto: float
    min_diaria: float
    max_diaria: float
    atingiu_piso: bool
    atingiu_teto: bool
    requer_revisao_manual: bool
    breakdown: List[FatorAuditoriaOut]
    multiplicador_total: float
    total_adicionais: float
    total_descontos: float
    funcao: str
    regiao: str
    calculado_em: str
    observacoes: List[str] = Field(default_factory=list)
    # Comissão da plataforma (clamp [5%, 40%])
    comissao_percentual: float = Field(0.15, description="Percentual de comissão da plataforma (5% a 40%)")
    valor_comissao: float = Field(0.0, description="Valor da comissão em R$")
    valor_profissional: float = Field(0.0, description="Valor líquido ao profissional")
    valor_total_empresa: float = Field(0.0, description="Valor total cobrado da empresa")
    # Configuração e versão de precificação (auditoria)
    pricing_version: str = Field("1.0.0", description="Versão da regra de precificação aplicada")
    promocao_aplicada: Optional[str] = Field(None, description="Código da promoção/cupom aplicado, se houver")

    class Config:
        from_attributes = True