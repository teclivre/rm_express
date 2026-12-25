from datetime import datetime, date
from typing import Optional
from pydantic import BaseModel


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