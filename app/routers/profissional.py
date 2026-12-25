from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from datetime import datetime

from app.database import get_db
from app.models import Vaga, Profissional, Checkin
from app.services.regras_negocio import (
    verificar_trava_habitualidade,
    calcular_distancia_metros,
    RAIO_MAXIMO_METROS,
)
from app.schemas import VagaOut, AceitarVagaRequest, CheckinRequest, CheckinOut

router = APIRouter(prefix="/profissionais", tags=["Profissionais"])
templates = Jinja2Templates(directory="app/templates")


@router.get("/profissional")
def dashboard_profissional(request: Request):
    """Serve o dashboard HTML do profissional."""
    return templates.TemplateResponse(request=request, name="profissional_dashboard.html", context={"request": request})


@router.get("/vagas", response_model=list[VagaOut])
def listar_vagas_abertas(db: Session = Depends(get_db)):
    """Lista todas as vagas com status 'aberta'."""
    return db.query(Vaga).filter(Vaga.status == "aberta").all()


@router.post("/vagas/{vaga_id}/aceitar", response_model=VagaOut)
def aceitar_vaga(vaga_id: int, request: AceitarVagaRequest, db: Session = Depends(get_db)):
    """
    Aceita uma vaga aberta.
    Usa transação segura com bloqueio de linha (SELECT ... FOR UPDATE) para evitar
    que dois profissionais aceitem a mesma vaga simultaneamente.
    Chama a trava de habitualidade antes de confirmar o aceite.
    """
    try:
        with db.begin():
            # Bloqueia a linha da vaga para leitura/gravação exclusiva nesta transação
            vaga = (
                db.query(Vaga)
                .filter(Vaga.id == vaga_id)
                .with_for_update()
                .first()
            )

            if not vaga:
                raise HTTPException(status_code=404, detail="Vaga não encontrada.")

            if vaga.status != "aberta":
                raise HTTPException(status_code=400, detail="Vaga já não está aberta.")

            profissional = (
                db.query(Profissional).filter(Profissional.id == request.profissional_id).first()
            )
            if not profissional:
                raise HTTPException(status_code=404, detail="Profissional não encontrado.")

            # Trava de habitualidade (2 vagas por CNPJ em 7 dias)
            verificar_trava_habitualidade(
                db, request.profissional_id, vaga.empresa_id, vaga.data_vaga
            )

            # Confirma o aceite
            vaga.status = "aceita"
            vaga.profissional_id = request.profissional_id
            vaga.aceito_em = datetime.now()

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    db.refresh(vaga)
    return vaga


@router.post("/checkin", response_model=CheckinOut)
def registrar_checkin(request: CheckinRequest, db: Session = Depends(get_db)):
    """
    Registra o check-in do profissional na vaga.
    Valida proximidade GPS (raio máximo de 200m) se a vaga tiver coordenadas cadastradas.
    """
    vaga = db.query(Vaga).filter(Vaga.id == request.vaga_id).first()
    if not vaga:
        raise HTTPException(status_code=404, detail="Vaga não encontrada.")

    if vaga.status != "aceita":
        raise HTTPException(status_code=400, detail="Vaga não foi aceita.")

    if vaga.profissional_id != request.profissional_id:
        raise HTTPException(status_code=403, detail="Este profissional não aceitou esta vaga.")

    # Valida distância GPS (se houver coordenadas na vaga)
    if vaga.latitude is not None and vaga.longitude is not None:
        distancia = calcular_distancia_metros(
            request.latitude, request.longitude, vaga.latitude, vaga.longitude
        )
        if distancia > RAIO_MAXIMO_METROS:
            raise HTTPException(
                status_code=400,
                detail=f"Você está muito longe do local da vaga ({distancia:.0f}m). Limite: {RAIO_MAXIMO_METROS}m.",
            )

    # Impede check-in duplicado sem check-out
    checkin_existente = (
        db.query(Checkin)
        .filter(
            Checkin.vaga_id == request.vaga_id,
            Checkin.profissional_id == request.profissional_id,
            Checkin.timestamp_saida == None,  # noqa: E711
        )
        .first()
    )
    if checkin_existente:
        raise HTTPException(status_code=400, detail="Check-in já registrado e ainda não foi feito check-out.")

    db_checkin = Checkin(
        vaga_id=request.vaga_id,
        profissional_id=request.profissional_id,
        latitude_entrada=request.latitude,
        longitude_entrada=request.longitude,
        timestamp_entrada=datetime.now(),
    )
    db.add(db_checkin)
    db.commit()
    db.refresh(db_checkin)
    return db_checkin


@router.post("/checkout", response_model=CheckinOut)
def registrar_checkout(request: CheckinRequest, db: Session = Depends(get_db)):
    """
    Registra o check-out do profissional na vaga.
    Atualiza o check-in em aberto com latitude/longitude e timestamp de saída.
    """
    checkin = (
        db.query(Checkin)
        .filter(
            Checkin.vaga_id == request.vaga_id,
            Checkin.profissional_id == request.profissional_id,
            Checkin.timestamp_saida == None,  # noqa: E711
        )
        .first()
    )
    if not checkin:
        raise HTTPException(status_code=404, detail="Check-in não encontrado ou já finalizado.")

    # Valida distância GPS no check-out também (se houver coordenadas na vaga)
    vaga = db.query(Vaga).filter(Vaga.id == request.vaga_id).first()
    if vaga and vaga.latitude is not None and vaga.longitude is not None:
        distancia = calcular_distancia_metros(
            request.latitude, request.longitude, vaga.latitude, vaga.longitude
        )
        if distancia > RAIO_MAXIMO_METROS:
            raise HTTPException(
                status_code=400,
                detail=f"Você está muito longe do local da vaga ({distancia:.0f}m). Limite: {RAIO_MAXIMO_METROS}m.",
            )

    checkin.latitude_saida = request.latitude
    checkin.longitude_saida = request.longitude
    checkin.timestamp_saida = datetime.now()

    db.commit()
    db.refresh(checkin)
    return checkin