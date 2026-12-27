import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Vaga, Profissional, Checkin, Usuario
from app.services.regras_negocio import (
    verificar_trava_habitualidade,
    calcular_distancia_metros,
    RAIO_MAXIMO_METROS,
)
from app.schemas import CheckinRequest, CheckinOut
from app.dependencies import get_current_profissional_required, registrar_auditoria

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profissionais", tags=["Profissionais"])
templates = Jinja2Templates(directory="app/templates")


def _obter_profissional(db: Session, usuario: Usuario) -> Profissional | None:
    return db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()


@router.get("/profissional")
def dashboard_profissional(
    request: Request,
    usuario: Usuario = Depends(get_current_profissional_required),
):
    """Serve o dashboard HTML exclusivo do profissional."""
    return templates.TemplateResponse(
        request=request,
        name="profissional_dashboard.html",
        context={"request": request, "usuario": usuario},
    )


@router.get("/vagas-partial")
def listar_vagas_partial(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_profissional_required),
):
    """Retorna fragmento HTML com lista de vagas disponíveis."""
    vagas = db.query(Vaga).filter(Vaga.status == "aberta").order_by(Vaga.criado_em.desc()).all()
    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_card.html",
        context={"request": request, "vagas": vagas, "usuario": usuario}
    )


@router.get("/diarias-partial")
def listar_minhas_diarias_partial(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_profissional_required),
):
    """Retorna fragmento HTML com as diárias aceitas pelo profissional logado."""
    prof = _obter_profissional(db, usuario)
    if not prof:
        return templates.TemplateResponse(
            request=request,
            name="partials/diarias_aceitas.html",
            context={"request": request, "diarias": [], "usuario": usuario}
        )

    diarias = db.query(Vaga).filter(Vaga.profissional_id == prof.id, Vaga.status.in_(["aceita", "finalizada"])).order_by(Vaga.aceito_em.desc()).all()
    return templates.TemplateResponse(
        request=request,
        name="partials/diarias_aceitas.html",
        context={"request": request, "diarias": diarias, "usuario": usuario}
    )


@router.post("/vagas/{vaga_id}/aceitar")
def aceitar_vaga(
    vaga_id: int,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_profissional_required),
):
    """Aceita uma vaga aberta. Se a vaga pertencer a um lote (múltiplas datas),
    aceita todas as vagas do lote como um único pacote."""
    prof = _obter_profissional(db, usuario)
    if not prof:
        prof = db.query(Profissional).first()
        if not prof:
            prof = Profissional(usuario_id=usuario.id, nome_completo=f"Profissional {usuario.email}", cpf="123.456.789-00", status_aprovacao="verificado")
            db.add(prof)
            db.commit()
            db.refresh(prof)

    try:
        vaga = db.query(Vaga).filter(Vaga.id == vaga_id).with_for_update().first()
        if not vaga: raise HTTPException(status_code=404, detail="Vaga não encontrada.")
        if vaga.status != "aberta": raise HTTPException(status_code=400, detail="Esta vaga já foi aceita.")

        # Se a vaga pertence a um lote, aceitar todas as vagas do lote como pacote
        vagas_para_aceitar = [vaga]
        if vaga.lote_id:
            vagas_lote = db.query(Vaga).filter(
                Vaga.lote_id == vaga.lote_id,
                Vaga.status == "aberta"
            ).with_for_update().all()
            vagas_para_aceitar = vagas_lote

        # Verificar trava de habitualidade para cada data do lote
        for v in vagas_para_aceitar:
            verificar_trava_habitualidade(db, prof.id, v.empresa_id, v.data_vaga)

        agora = datetime.now(timezone.utc).replace(tzinfo=None)
        for v in vagas_para_aceitar:
            v.status = "aceita"
            v.profissional_id = prof.id
            v.aceito_em = agora
            v.taxa_cancelamento = 0.0

        db.commit()
    except HTTPException as http_ex:
        db.rollback()
        raise http_ex
    except Exception as e:
        db.rollback()
        logger.exception("Erro ao aceitar vaga")
        raise HTTPException(status_code=400, detail=f"Erro ao aceitar: {str(e)}")

    registrar_auditoria(db, usuario.id, "ACEITAR_VAGA", "Vaga", vaga.id, f"Vaga #{vaga.id} aceita (lote: {vaga.lote_id or 'única'})")

    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_card.html",
        context={"request": request, "vagas": db.query(Vaga).filter(Vaga.status == "aberta").all(), "usuario": usuario},
        headers={"HX-Trigger": "vagaAceita"}
    )


@router.post("/vagas/{vaga_id}/cancelar")
def cancelar_diaria(
    vaga_id: int,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_profissional_required),
):
    prof = _obter_profissional(db, usuario)
    if not prof:
        raise HTTPException(status_code=404, detail="Perfil de profissional não encontrado.")

    try:
        vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.profissional_id == prof.id).with_for_update().first()
        if not vaga:
            raise HTTPException(status_code=404, detail="Vaga não encontrada.")
        if vaga.status != "aceita":
            raise HTTPException(status_code=400, detail="Apenas vagas aceitas podem ser canceladas.")

        # Bloquear se já houver check-in ou conclusão
        checkin_existente = db.query(Checkin).filter(Checkin.vaga_id == vaga.id).first()
        if checkin_existente:
            raise HTTPException(status_code=409, detail="Não é possível cancelar: já há check-in registrado nesta vaga.")

        agora_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        aceito_em = vaga.aceito_em
        if aceito_em and getattr(aceito_em, "tzinfo", None) is not None:
            aceito_em = aceito_em.astimezone(timezone.utc).replace(tzinfo=None)

        diferenca = agora_utc - (aceito_em or agora_utc)
        taxa = round(vaga.valor_final * 0.10, 2) if diferenca > timedelta(minutes=60) else 0.0

        vaga.taxa_cancelamento = taxa
        vaga.status = "aberta"
        vaga.profissional_id = None
        vaga.aceito_em = None
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Erro ao cancelar vaga")
        raise HTTPException(status_code=400, detail=f"Erro ao cancelar: {str(e)}")

    registrar_auditoria(
        db,
        usuario.id,
        "CANCELAR_VAGA",
        "Vaga",
        vaga.id,
        f"Cancelada pelo profissional. Taxa: R$ {taxa}",
    )

    diarias = (
        db.query(Vaga)
        .filter(Vaga.profissional_id == prof.id, Vaga.status.in_(["aceita", "finalizada"]))
        .order_by(Vaga.aceito_em.desc())
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="partials/diarias_aceitas.html",
        context={"request": request, "diarias": diarias, "usuario": usuario},
        headers={"HX-Trigger": "vagaCancelada"},
    )

@router.post("/checkin")
def registrar_checkin(
    request: Request,
    vaga_id: int = Form(...),
    latitude: float = Form(...),
    longitude: float = Form(...),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_profissional_required),
):
    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()
    if not prof:
        raise HTTPException(status_code=404, detail="Perfil de profissional não encontrado para este usuário.")
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id).first()
    if not vaga: raise HTTPException(status_code=404, detail="Vaga não encontrada.")
    
    checkin = Checkin(
        vaga_id=vaga_id,
        profissional_id=prof.id,
        latitude_entrada=latitude,
        longitude_entrada=longitude,
        timestamp_entrada=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(checkin)
    db.commit()
    registrar_auditoria(db, usuario.id, "CHECKIN_VAGA", "Vaga", vaga.id, f"Check-in na vaga #{vaga.id}")
    
    diarias = db.query(Vaga).filter(Vaga.profissional_id == prof.id, Vaga.status.in_(["aceita", "finalizada"])).all()
    return templates.TemplateResponse(
        request=request,
        name="partials/diarias_aceitas.html",
        context={"request": request, "diarias": diarias, "usuario": usuario}
    )
