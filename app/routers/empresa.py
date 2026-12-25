from datetime import date, datetime
from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Empresa, Vaga, Usuario
from app.schemas import VagaOut
from app.dependencies import get_current_empresa_required, registrar_auditoria
from app.services.precificacao import calcular_valor_diaria

router = APIRouter(tags=["Empresas"])
templates = Jinja2Templates(directory="app/templates")


@router.get("/empresa")
def dashboard_empresa(
    request: Request,
    usuario: Usuario = Depends(get_current_empresa_required),
):
    """Serve o dashboard HTML exclusivo da empresa (protegido)."""
    return templates.TemplateResponse(
        request=request,
        name="empresa_dashboard.html",
        context={"request": request, "usuario": usuario},
    )


@router.get("/modal-publicar")
def modal_publicar_vaga(
    request: Request,
    usuario: Usuario = Depends(get_current_empresa_required),
):
    """Retorna o modal HTML para publicar uma nova vaga (usado via HTMX)."""
    return templates.TemplateResponse(request=request, name="modal_publicar_vaga.html", context={"request": request, "usuario": usuario})


@router.post("/vagas/cotar")
def cotar_preco_diaria(
    request: Request,
    titulo: str = Form(...),
    data_vaga: str = Form(...),
    local: Optional[str] = Form("São José dos Campos - SP"),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    """
    Endpoint de cotação prévia dinâmica acionado via HTMX ao preencher função e data.
    """
    try:
        parsed_date = date.fromisoformat(data_vaga.strip())
    except Exception:
        parsed_date = date.today()

    resultado = calcular_valor_diaria(
        db=db,
        funcao=titulo,
        regiao_sjc=local or "São José dos Campos - SP",
        data_inicio=parsed_date,
    )

    return templates.TemplateResponse(
        request=request,
        name="partials/cotacao_resultado.html",
        context={"request": request, "resultado": resultado},
    )


@router.post("/vagas")
def publicar_vaga(
    request: Request,
    titulo: str = Form(...),
    local: str = Form(...),
    numero: Optional[str] = Form(None),
    bairro: Optional[str] = Form(None),
    cep: Optional[str] = Form(None),
    latitude: Optional[str] = Form(None),
    longitude: Optional[str] = Form(None),
    data_vaga: str = Form(...),
    horario: Optional[str] = Form(None),
    descricao: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    """
    Publica uma nova vaga/diária aplicando o motor de precificação dinâmica.
    """
    try:
        empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
        if not empresa:
            empresa = db.query(Empresa).first()
            if not empresa:
                empresa = Empresa(
                    usuario_id=usuario.id,
                    razao_social="Empresa Matriz RM Express",
                    cnpj="12.345.678/0001-90",
                    nome_fantasia="RM Express Facilities",
                    status_aprovacao="aprovada"
                )
                db.add(empresa)
                db.commit()
                db.refresh(empresa)

        try:
            parsed_date = date.fromisoformat(data_vaga.strip())
        except Exception:
            parsed_date = date.today()

        parsed_lat = float(latitude.strip()) if latitude and latitude.strip() else None
        parsed_lon = float(longitude.strip()) if longitude and longitude.strip() else None

        desc = horario or descricao or "Horário comercial"

        precificacao = calcular_valor_diaria(
            db=db,
            funcao=titulo,
            regiao_sjc=local,
            data_inicio=parsed_date,
        )

        partes_local = [p for p in [local, numero, bairro, cep] if p and p.strip()]
        local_formatado = ", ".join(partes_local) if partes_local else local

        db_vaga = Vaga(
            empresa_id=empresa.id,
            titulo=titulo,
            descricao=desc,
            local=local_formatado,
            valor_diaria=precificacao["valor_final"],
            data_vaga=parsed_date,
            latitude=parsed_lat or -23.1896,
            longitude=parsed_lon or -45.8841,
            status="aberta",
            valor_base=precificacao["valor_base"],
            multiplicador_dinamico=precificacao["multiplicador_dinamico"],
            valor_final=precificacao["valor_final"],
            preco_calculado_em=datetime.now(),
        )
        db.add(db_vaga)
        db.commit()
        db.refresh(db_vaga)

        registrar_auditoria(db, usuario.id, "PUBLICAR_VAGA", "Vaga", db_vaga.id, f"Vaga {titulo} publicada por {usuario.email}")

        return templates.TemplateResponse(
            request=request,
            name="partials/vaga_row.html",
            context={"request": request, "vaga": db_vaga},
            headers={"HX-Trigger": "vagaPublicada"}
        )
    except HTTPException as http_ex:
        db.rollback()
        raise http_ex
    except Exception as e:
        db.rollback()
        print(f"[ERRO publicar_vaga]: {e}")
        return HTMLResponse(
            content=f'<div class="p-4 bg-red-50 text-red-700 text-sm rounded-xl border border-red-200">Erro ao publicar: {str(e)}</div>',
            status_code=400
        )


@router.get("/vagas/{vaga_id}/editar")
def modal_editar_vaga(
    vaga_id: int,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    """Retorna o modal de edição de vaga pré-preenchido."""
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first() or db.query(Empresa).first()
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga:
        raise HTTPException(status_code=404, detail="Vaga não encontrada.")

    return templates.TemplateResponse(
        request=request,
        name="modal_editar_vaga.html",
        context={"request": request, "vaga": vaga, "usuario": usuario},
    )


@router.post("/vagas/{vaga_id}/editar")
def salvar_edicao_vaga(
    vaga_id: int,
    request: Request,
    titulo: str = Form(...),
    local: str = Form(...),
    numero: Optional[str] = Form(None),
    bairro: Optional[str] = Form(None),
    cep: Optional[str] = Form(None),
    latitude: Optional[str] = Form(None),
    longitude: Optional[str] = Form(None),
    data_vaga: str = Form(...),
    horario: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    """Salva a edição de uma vaga aberta e recalcula precificação se necessário."""
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first() or db.query(Empresa).first()
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga:
        raise HTTPException(status_code=404, detail="Vaga não encontrada.")

    if vaga.status != "aberta" or vaga.profissional_id:
        raise HTTPException(status_code=400, detail="Esta diária já possui profissional alocado e não pode ser editada.")

    try:
        parsed_date = date.fromisoformat(data_vaga.strip())
    except Exception:
        parsed_date = date.today()

    parsed_lat = float(latitude.strip()) if latitude and latitude.strip() else None
    parsed_lon = float(longitude.strip()) if longitude and longitude.strip() else None

    precificacao = calcular_valor_diaria(
        db=db,
        funcao=titulo,
        regiao_sjc=local,
        data_inicio=parsed_date,
    )

    partes_local = [p for p in [local, numero, bairro, cep] if p and p.strip()]
    local_formatado = ", ".join(partes_local) if partes_local else local

    vaga.titulo = titulo
    vaga.local = local_formatado
    vaga.descricao = horario or "Horário comercial"
    vaga.data_vaga = parsed_date
    vaga.valor_diaria = precificacao["valor_final"]
    vaga.valor_base = precificacao["valor_base"]
    vaga.multiplicador_dinamico = precificacao["multiplicador_dinamico"]
    vaga.valor_final = precificacao["valor_final"]
    vaga.preco_calculado_em = datetime.now()

    if parsed_lat: vaga.latitude = parsed_lat
    if parsed_lon: vaga.longitude = parsed_lon

    db.commit()

    registrar_auditoria(db, usuario.id, "EDITAR_VAGA", "Vaga", vaga.id, f"Vaga #{vaga.id} editada por {usuario.email}")

    vagas = db.query(Vaga).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={"request": request, "vagas": vagas},
        headers={"HX-Trigger": "vagaPublicada"}
    )


from datetime import date, datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Empresa, Vaga, Usuario
from app.schemas import VagaOut
from app.dependencies import get_current_empresa_required, registrar_auditoria
from app.services.precificacao import calcular_valor_diaria

router = APIRouter(prefix="/empresas", tags=["Empresas"])
templates = Jinja2Templates(directory="app/templates")

def get_taxa_cancelamento(vaga: Vaga) -> float:
    tempo_criacao = vaga.criado_em
    tempo_atual = datetime.now()
    diferenca = tempo_atual - tempo_criacao
    if diferenca <= timedelta(minutes=30):
        return 0.0
    return round(vaga.valor_final * 0.15, 2) # 15% de taxa após 30min

@router.post("/vagas/{vaga_id}/excluir")
def excluir_vaga(
    vaga_id: int,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    
    if not vaga:
        raise HTTPException(status_code=404, detail="Vaga não encontrada.")
    
    if vaga.status != "aberta":
        raise HTTPException(status_code=400, detail="Vaga não pode ser excluída neste status.")

    taxa = get_taxa_cancelamento(vaga)
    vaga.status = "cancelada"
    vaga.taxa_cancelamento = taxa
    
    db.commit()
    registrar_auditoria(db, usuario.id, "CANCELAR_VAGA", "Vaga", vaga.id, f"Vaga cancelada. Taxa: R$ {taxa}")
    
    vagas = db.query(Vaga).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={"request": request, "vagas": vagas},
        headers={"HX-Trigger": "vagaPublicada"}
    )


@router.get("/vagas-tabela")
def listar_vagas_tabela(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first() or db.query(Empresa).first()
    vagas = db.query(Vaga).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all() if empresa else []
    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={"request": request, "vagas": vagas}
    )
