from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Empresa, Vaga
from app.schemas import VagaCreate, VagaOut

router = APIRouter(prefix="/empresas", tags=["Empresas"])
templates = Jinja2Templates(directory="app/templates")


@router.get("/empresa")
def dashboard_empresa(request: Request):
    """Serve o dashboard HTML da empresa."""
    return templates.TemplateResponse(request=request, name="empresa_dashboard.html", context={"request": request})


@router.get("/modal-publicar")
def modal_publicar_vaga(request: Request):
    """Retorna o modal HTML para publicar uma nova vaga (usado via HTMX)."""
    return templates.TemplateResponse(request=request, name="modal_publicar_vaga.html", context={"request": request})


@router.post("/vagas", response_model=VagaOut, status_code=201)
def publicar_vaga(vaga: VagaCreate, db: Session = Depends(get_db)):
    """
    Publica uma nova vaga/diária.
    Informe empresa_id, título, descrição, local, valor da diária, data da vaga
    e, opcionalmente, latitude/longitude do local (São José dos Campos - SP).
    """
    empresa = db.query(Empresa).filter(Empresa.id == vaga.empresa_id).first()
    if not empresa:
        raise HTTPException(status_code=404, detail="Empresa não encontrada.")

    db_vaga = Vaga(
        empresa_id=vaga.empresa_id,
        titulo=vaga.titulo,
        descricao=vaga.descricao,
        local=vaga.local,
        valor_diaria=vaga.valor_diaria,
        data_vaga=vaga.data_vaga,
        latitude=vaga.latitude,
        longitude=vaga.longitude,
        status="aberta",
    )
    db.add(db_vaga)
    db.commit()
    db.refresh(db_vaga)
    return db_vaga