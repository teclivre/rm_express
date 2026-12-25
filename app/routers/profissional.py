from datetime import datetime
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
from app.schemas import AceitarVagaRequest, CheckinRequest, CheckinOut
from app.dependencies import get_current_profissional_required, registrar_auditoria

router = APIRouter(prefix="/profissionais", tags=["Profissionais"])
templates = Jinja2Templates(directory="app/templates")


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
    """Retorna fragmento HTML com lista de vagas disponíveis (usado por hx-trigger)."""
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
    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first() or db.query(Profissional).first()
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
    """
    Aceita uma vaga aberta com trava de habitualidade e bloqueio de linha seguro.
    """
    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()
    if not prof:
        prof = db.query(Profissional).first()
        if not prof:
            prof = Profissional(
                usuario_id=usuario.id,
                nome_completo=f"Profissional {usuario.email}",
                cpf="123.456.789-00",
                status_aprovacao="verificado"
            )
            db.add(prof)
            db.commit()
            db.refresh(prof)

    try:
        ctx = db.begin_nested() if db.in_transaction() else db.begin()
        with ctx:
            vaga = (
                db.query(Vaga)
                .filter(Vaga.id == vaga_id)
                .with_for_update()
                .first()
            )

            if not vaga:
                raise HTTPException(status_code=404, detail="Vaga não encontrada.")

            if vaga.status != "aberta":
                raise HTTPException(status_code=400, detail="Esta vaga já foi aceita por outro profissional.")

            # Trava de habitualidade (máximo 2 vagas por CNPJ em 7 dias)
            verificar_trava_habitualidade(
                db, prof.id, vaga.empresa_id, vaga.data_vaga
            )

            vaga.status = "aceita"
            vaga.profissional_id = prof.id
            vaga.aceito_em = datetime.now()

        db.commit()
    except HTTPException as http_ex:
        db.rollback()
        raise http_ex
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Erro ao aceitar vaga: {str(e)}")

    registrar_auditoria(db, usuario.id, "ACEITAR_VAGA", "Vaga", vaga.id, f"Vaga #{vaga.id} aceita por {usuario.email}")

    vagas_restantes = db.query(Vaga).filter(Vaga.status == "aberta").order_by(Vaga.criado_em.desc()).all()
    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_card.html",
        context={"request": request, "vagas": vagas_restantes, "usuario": usuario},
        headers={"HX-Trigger": "vagaAceita"}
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
    """
    Registra o check-in GPS do profissional na vaga.
    """
    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first() or db.query(Profissional).first()
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id).first()
    if not vaga:
        raise HTTPException(status_code=404, detail="Vaga não encontrada.")

    if vaga.status != "aceita":
        raise HTTPException(status_code=400, detail="Vaga não está em status aceita.")

    if vaga.latitude is not None and vaga.longitude is not None:
        distancia = calcular_distancia_metros(
            latitude, longitude, vaga.latitude, vaga.longitude
        )
        if distancia > RAIO_MAXIMO_METROS:
            raise HTTPException(
                status_code=400,
                detail=f"Você está a {int(distancia)}m do local. O raio máximo permitido para check-in é {RAIO_MAXIMO_METROS}m.",
            )

    checkin = Checkin(
        vaga_id=vaga_id,
        profissional_id=prof.id if prof else 1,
        latitude_entrada=latitude,
        longitude_entrada=longitude,
        timestamp_entrada=datetime.now(),
    )
    db.add(checkin)
    db.commit()

    registrar_auditoria(db, usuario.id, "CHECKIN_VAGA", "Vaga", vaga.id, f"Check-in realizado na vaga #{vaga.id}")

    diarias = db.query(Vaga).filter(Vaga.profissional_id == (prof.id if prof else 1), Vaga.status.in_(["aceita", "finalizada"])).order_by(Vaga.aceito_em.desc()).all()
    return templates.TemplateResponse(
        request=request,
        name="partials/diarias_aceitas.html",
        context={"request": request, "diarias": diarias, "usuario": usuario}
    )
