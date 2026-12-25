from datetime import datetime, date, timezone
from typing import Optional
from sqlalchemy import String, Integer, DateTime, Date, Float, Boolean, ForeignKey, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    senha_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    perfil: Mapped[str] = mapped_column(String(20), nullable=False)  # "empresa" | "profissional"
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

    empresa: Mapped["Empresa"] = relationship(back_populates="vagas")
    profissional: Mapped[Optional["Profissional"]] = relationship()
    checkins: Mapped[list["Checkin"]] = relationship(back_populates="vaga")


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