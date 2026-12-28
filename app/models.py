from datetime import datetime, date, timezone
from enum import Enum as PyEnum
from typing import Optional
from sqlalchemy import String, Integer, DateTime, Date, Float, Boolean, ForeignKey, Text, Enum
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class RoleUsuario(str, PyEnum):
    super_admin = "super_admin"
    operacional = "operacional"
    financeiro = "financeiro"
    comercial = "comercial"
    empresa = "empresa"
    profissional = "profissional"


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    senha_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[RoleUsuario] = mapped_column(Enum(RoleUsuario), nullable=False)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))

    empresa: Mapped[Optional["Empresa"]] = relationship(back_populates="usuario", uselist=False)
    profissional: Mapped[Optional["Profissional"]] = relationship(back_populates="usuario", uselist=False)


class Empresa(Base):
    __tablename__ = "empresas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    usuario_id: Mapped[int] = mapped_column(Integer, ForeignKey("usuarios.id"), unique=True, nullable=False)
    razao_social: Mapped[str] = mapped_column(String(255), nullable=False)
    cnpj: Mapped[str] = mapped_column(String(18), unique=True, index=True, nullable=False)
    nome_fantasia: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    telefone: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    endereco: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Campos de endereço estruturado
    cep: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    logradouro: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    bairro: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    cidade: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    uf: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    numero: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    complemento: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    status_aprovacao: Mapped[str] = mapped_column(String(20), default="pendente")  # pendente, aprovada, bloqueada
    observacoes_internas: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))

    usuario: Mapped["Usuario"] = relationship(back_populates="empresa")
    vagas: Mapped[list["Vaga"]] = relationship(back_populates="empresa")


class Profissional(Base):
    __tablename__ = "profissionais"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    usuario_id: Mapped[int] = mapped_column(Integer, ForeignKey("usuarios.id"), unique=True, nullable=False)
    nome_completo: Mapped[str] = mapped_column(String(255), nullable=False)
    cpf: Mapped[str] = mapped_column(String(14), unique=True, index=True, nullable=False)
    telefone: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    endereco: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Campos de endereço estruturado
    cep: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    logradouro: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    bairro: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    cidade: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    uf: Mapped[Optional[str]] = mapped_column(String(2), nullable=True)
    numero: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    complemento: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    chave_pix: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    status_aprovacao: Mapped[str] = mapped_column(String(20), default="pendente_docs")  # pendente_docs, verificado, suspenso
    nota_media: Mapped[float] = mapped_column(Float, default=5.0)
    observacoes_internas: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))

    usuario: Mapped["Usuario"] = relationship(back_populates="profissional")
    checkins: Mapped[list["Checkin"]] = relationship(back_populates="profissional")


class Vaga(Base):
    __tablename__ = "vagas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    empresa_id: Mapped[int] = mapped_column(Integer, ForeignKey("empresas.id"), nullable=False)
    titulo: Mapped[str] = mapped_column(String(100), nullable=False)
    descricao: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    local: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    latitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    longitude: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    valor_diaria: Mapped[float] = mapped_column(Float, nullable=False)
    data_vaga: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="aberta", index=True)  # aberta, aceita, finalizada, cancelada
    profissional_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("profissionais.id"), nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))
    aceito_em: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Campos de Precificação Dinâmica e Horários por Hora
    valor_base: Mapped[float] = mapped_column(Float, default=150.00)
    multiplicador_dinamico: Mapped[float] = mapped_column(Float, default=1.0)
    valor_final: Mapped[float] = mapped_column(Float, default=150.00)
    preco_calculado_em: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    hora_entrada: Mapped[Optional[str]] = mapped_column(String(10), default="08:00")
    hora_saida: Mapped[Optional[str]] = mapped_column(String(10), default="17:00")
    total_horas: Mapped[float] = mapped_column(Float, default=8.0)
    valor_hora_base: Mapped[float] = mapped_column(Float, default=18.75)
    taxa_cancelamento: Mapped[float] = mapped_column(Float, default=0.0)

    # --- Campos de Pacote Único (múltiplas datas) ---
    datas_vaga: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON array de strings ISO (YYYY-MM-DD)
    valor_por_diaria: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON object: { "YYYY-MM-DD": valor, ... }
    quantidade_diarias: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)  # número de datas no pacote
    data_inicial: Mapped[Optional[date]] = mapped_column(Date, nullable=True)  # primeira data do pacote
    data_final: Mapped[Optional[date]] = mapped_column(Date, nullable=True)  # última data do pacote
    lote_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True, index=True)  # mantido para compatibilidade

    empresa: Mapped["Empresa"] = relationship(back_populates="vagas")
    profissional: Mapped[Optional["Profissional"]] = relationship()
    checkins: Mapped[list["Checkin"]] = relationship(back_populates="vaga")

    # --- Snapshot de precificação (auditoria da publicação) ---
    pricing_version: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)           # versão da regra usada
    breakdown_snapshot: Mapped[Optional[str]] = mapped_column(Text, nullable=True)            # JSON do breakdown completo
    comissao_percentual: Mapped[Optional[float]] = mapped_column(Float, nullable=True)          # % de comissão aplicada
    valor_comissao: Mapped[Optional[float]] = mapped_column(Float, nullable=True)               # valor da comissão em R$
    valor_profissional: Mapped[Optional[float]] = mapped_column(Float, nullable=True)           # valor líquido ao profissional
    valor_total_empresa: Mapped[Optional[float]] = mapped_column(Float, nullable=True)          # valor total cobrado da empresa


class RegraPrecificacao(Base):
    __tablename__ = "regras_precificacao"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    funcao: Mapped[str] = mapped_column(String(100), index=True, nullable=False)
    regiao: Mapped[str] = mapped_column(String(100), default="São José dos Campos - SP", nullable=False)
    valor_base_padrao: Mapped[float] = mapped_column(Float, default=150.00, nullable=False)
    multiplicador_min: Mapped[float] = mapped_column(Float, default=0.85, nullable=False)
    multiplicador_max: Mapped[float] = mapped_column(Float, default=1.80, nullable=False)
    # --- Configurabilidade de precificação ---
    multiplicador_override: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # override clampado entre min/max
    comissao_base: Mapped[float] = mapped_column(Float, default=0.15, nullable=False)   # comissão padrão da plataforma
    comissao_min: Mapped[float] = mapped_column(Float, default=0.05, nullable=False)    # piso de comissão (5%)
    comissao_max: Mapped[float] = mapped_column(Float, default=0.40, nullable=False)    # teto de comissão (40%)
    pricing_version: Mapped[str] = mapped_column(String(20), default="1.0.0", nullable=False)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class PromocaoPrecificacao(Base):
    """
    Regras de promoção ativas/agendadas para precificação.
    Aplica desconto percentual sobre o valor e redução proporcional da comissão da plataforma.
    Pode ser restrita por função, cidade, janela de datas ou cupom/campanha.
    """
    __tablename__ = "promocoes_precificacao"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    codigo_cupom: Mapped[Optional[str]] = mapped_column(String(50), unique=True, nullable=True, index=True)  # cupom/campanha (null = vale para todos da janela)
    funcao: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)  # null = todas as funções
    cidade: Mapped[Optional[str]] = mapped_column(String(100), nullable=True, index=True)   # null = todas as cidades
    data_inicio: Mapped[Optional[date]] = mapped_column(Date, nullable=True)               # janela de datas
    data_fim: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    desconto_percentual: Mapped[float] = mapped_column(Float, default=0.10, nullable=False)  # desconto aplicado (cap 30%)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    pricing_version: Mapped[str] = mapped_column(String(20), default="1.0.0", nullable=False)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))


class Checkin(Base):
    __tablename__ = "checkins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    vaga_id: Mapped[int] = mapped_column(Integer, ForeignKey("vagas.id"), nullable=False)
    profissional_id: Mapped[int] = mapped_column(Integer, ForeignKey("profissionais.id"), nullable=False)
    latitude_entrada: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    longitude_entrada: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    timestamp_entrada: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    latitude_saida: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    longitude_saida: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    timestamp_saida: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    vaga: Mapped["Vaga"] = relationship(back_populates="checkins")
    profissional: Mapped["Profissional"] = relationship(back_populates="checkins")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    usuario_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("usuarios.id"), nullable=True)
    acao: Mapped[str] = mapped_column(String(100), nullable=False)  # ex: APROVAR_PROFISSIONAL, BLOQUEAR_EMPRESA
    entidade: Mapped[str] = mapped_column(String(50), nullable=False)  # ex: Profissional, Empresa, Vaga
    entidade_id: Mapped[int] = mapped_column(Integer, nullable=False)
    detalhes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # antes/depois ou motivo
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc))

    usuario: Mapped[Optional["Usuario"]] = relationship()


class ConfiguracaoSistema(Base):
    __tablename__ = "configuracoes_sistema"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    chave: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    valor: Mapped[str] = mapped_column(String(255), nullable=False)
    descricao: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    def __repr__(self):
        return f"<ConfiguracaoSistema(chave={self.chave}, valor={self.valor})>"
