import hashlib
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional, List
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import Empresa, Vaga, Usuario, Checkin, RoleUsuario, ConfiguracaoSistema, Profissional
from app.dependencies import (
    get_current_empresa_required,
    get_current_empresa,
    registrar_auditoria,
    verificar_empresa_status_aprovacao,
)
from app.services.precificacao_dinamica import (
    calcular_precificacao_pacote,
    PrecificacaoInput,
)
from app.services.notificacoes import notificar_nova_vaga
from app.schemas import PrecificacaoCotacaoOut

router = APIRouter(prefix="/empresas", tags=["Empresas"])
templates = Jinja2Templates(directory="app/templates")
templates.env.cache = None


logger = logging.getLogger(__name__)


def _from_json_filter(val):
    """Filtro Jinja2 que faz parse de JSON com logging de erros para não mascarar dados corrompidos."""
    if val is None or val == "":
        return []
    try:
        return json.loads(val)
    except Exception as e:
        logger.warning(
            "JSON corrompido no filtro 'from_json': valor=%s erro=%s",
            val[:100] if val else val, str(e),
        )
        return []


templates.env.filters["from_json"] = _from_json_filter

def get_config_valor(db: Session, chave: str, valor_padrao: str = "0") -> str:
    cfg = db.query(ConfiguracaoSistema).filter(ConfiguracaoSistema.chave == chave).first()
    return cfg.valor if cfg else valor_padrao


# ---------------------------------------------------------------------------
# Filtro de abas do painel da empresa
# ---------------------------------------------------------------------------

_STATUS_POR_TAB = {
    "todas": None,
    "abertas": "aberta",
    "andamento": "aceita",
    "concluidas": "finalizada",
    "canceladas": "cancelada",
}

_TAB_POR_STATUS = {
    "aberta": "abertas",
    "aceita": "andamento",
    "finalizada": "concluidas",
    "cancelada": "canceladas",
}

# Valor de status_filtro usado no template para destacar o botao ativo da aba
_TAB_PARA_STATUS_FILTRO = {
    "todas": "todas",
    "abertas": "aberta",
    "andamento": "aceita",
    "concluidas": "finalizada",
    "canceladas": "cancelada",
}

_COOKIE_ABA = "rm_empresa_aba"


def _normalizar_filtro(request: Request, status: Optional[str] = None, aba: Optional[str] = None):
    """Resolve o filtro de status da tabela de vagas.

    Prioridade: query ?aba= > query ?status= > cookie rm_empresa_aba > padrao 'abertas'.
    Retorna (status_db, tab_atual, status_filtro), sendo status_db None quando a aba e 'todas'.
    status_filtro e o valor usado no template para destacar o botao ativo.
    """
    if aba is not None:
        a = str(aba).strip().lower()
        if a in _STATUS_POR_TAB:
            tab = a
            return _STATUS_POR_TAB[a], tab, _TAB_PARA_STATUS_FILTRO[tab]
    if status is not None:
        s = str(status).strip().lower()
        if s == "todas":
            return None, "todas", "todas"
        if s in _TAB_POR_STATUS:
            tab = _TAB_POR_STATUS[s]
            return s, tab, _TAB_PARA_STATUS_FILTRO[tab]
    cookie = request.cookies.get(_COOKIE_ABA)
    if cookie in _STATUS_POR_TAB:
        tab = cookie
        return _STATUS_POR_TAB[cookie], tab, _TAB_PARA_STATUS_FILTRO[tab]
    return "aberta", "abertas", "aberta"


def _contadores_kpis(db: Session, empresa: Optional[Empresa]) -> dict:
    """Total de vagas da empresa por status (usado nos cards KPI do painel)."""
    cont = {"abertas": 0, "andamento": 0, "concluidas": 0, "canceladas": 0}
    if not empresa:
        return cont
    rows = (
        db.query(Vaga.status, func.count(Vaga.id))
        .filter(Vaga.empresa_id == empresa.id)
        .group_by(Vaga.status)
        .all()
    )
    mapa = {"aberta": "abertas", "aceita": "andamento", "finalizada": "concluidas", "cancelada": "canceladas"}
    for status, qtd in rows:
        chave = mapa.get(status)
        if chave:
            cont[chave] = int(qtd)
    return cont


def _taxa_por_data(valor_diaria: float, taxa_percentual: float) -> float:
    """Calcula a taxa de cancelamento para uma única diária."""
    return round(valor_diaria * taxa_percentual / 100.0, 2)


def get_taxa_cancelamento(db: Session, vaga: Vaga) -> float:
    """Calcula a taxa de cancelamento de uma vaga/pacote.

    Para pacotes com múltiplas datas, a taxa é calculada individualmente
    por data (usando valor_por_diaria) e depois somada, de forma que
    datas com valores diferentes (ex: feriado vs dia comum) gerem
    taxas proporcionais ao seu próprio valor.
    """
    tempo_criacao = vaga.criado_em
    tempo_atual = datetime.now(timezone.utc).replace(tzinfo=None)
    diferenca = tempo_atual - tempo_criacao
    if diferenca <= timedelta(minutes=60):
        return 0.0

    taxa_percentual = float(get_config_valor(db, "taxa_cancelamento_percentual", "15"))

    # Se for um pacote com múltiplas datas e valores individuais, calcula por data
    try:
        valor_por_diaria = json.loads(vaga.valor_por_diaria) if vaga.valor_por_diaria else {}
    except Exception:
        valor_por_diaria = {}

    datas_pacote = []
    try:
        datas_pacote = json.loads(vaga.datas_vaga) if vaga.datas_vaga else []
    except Exception:
        datas_pacote = []

    if len(datas_pacote) > 1 and valor_por_diaria:
        taxa_total = 0.0
        for d_iso in datas_pacote:
            valor_dia = valor_por_diaria.get(d_iso, vaga.valor_diaria or 0.0)
            taxa_total += _taxa_por_data(valor_dia, taxa_percentual)
        return round(taxa_total, 2)

    # Diária única: taxa sobre o valor final
    return round(vaga.valor_final * taxa_percentual / 100.0, 2)

@router.get("/empresa")
def dashboard_empresa(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa and usuario.role == RoleUsuario.super_admin:
        empresa = db.query(Empresa).first()
    empresa_pendente = empresa is not None and empresa.status_aprovacao != "aprovada"

    aba_cookie = request.cookies.get(_COOKIE_ABA)
    tab_atual = aba_cookie if aba_cookie in _STATUS_POR_TAB else "abertas"
    _map_tab_status = {"todas": None, "abertas": "aberta", "andamento": "aceita", "concluidas": "finalizada", "canceladas": "cancelada"}
    status_filtro = _map_tab_status.get(tab_atual, "aberta")
    kpis = _contadores_kpis(db, empresa)
    return templates.TemplateResponse(
        request=request,
        name="empresa_dashboard.html",
        context={
            "request": request,
            "usuario": usuario,
            "empresa": empresa,
            "empresa_pendente": empresa_pendente,
            "tab_atual": tab_atual,
            "status_filtro": status_filtro,
            "kpis": kpis,
        },
    )

@router.get("/modal-publicar")
def modal_publicar_vaga(request: Request, usuario: Usuario = Depends(get_current_empresa_required)):
    return templates.TemplateResponse(request=request, name="modal_publicar_vaga.html", context={"request": request, "usuario": usuario})

@router.post("/vagas/cotar")
def cotar_preco_diaria(
    request: Request,
    titulo: str = Form(...),
    data_vaga: Optional[str] = Form(None),
    datas_vagas: Optional[str] = Form(None),
    local: Optional[str] = Form("São José dos Campos - SP"),
    hora_entrada: Optional[str] = Form("08:00"),
    hora_saida: Optional[str] = Form("17:00"),
    duracao_horas: Optional[float] = Form(None),
    nivel_funcao: Optional[str] = Form("operacional"),
    insalubridade: Optional[str] = Form("nao"),
    periculosidade: Optional[str] = Form("nao"),
    certificacoes_epis: Optional[str] = Form(None),
    esforco_volume: Optional[float] = Form(None),
    distancia_raio_km: Optional[float] = Form(None),
    acesso_transporte: Optional[str] = Form("boa"),
    piso_regional_cct: Optional[float] = Form(None),
    desconto_pacote: Optional[float] = Form(0.0),
    suporte_local: Optional[bool] = Form(False),
    risco_cliente: Optional[str] = Form("baixo"),
    margem_tributos_taxas: Optional[float] = Form(0.15),
    min_diaria: Optional[float] = Form(None),
    max_diaria: Optional[float] = Form(None),
    revisao_manual: Optional[bool] = Form(False),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    """
    Cotação de preço dinâmica para diárias e pacotes.

    ACESSÍVEL para empresas com cadastro pendente (simulação de preço).
    O bloqueio 403 aplica-se apenas à publicação real (POST /empresas/vagas).
    Super_admin não tem restrição de cadastro.
    """
    # Cotação é simulação de preço: permite cadastro pendente.
    # Exige apenas usuário autenticado como empresa ou super_admin.

    # Monta lista de datas ISO (YYYY-MM-DD)
    datas_iso: list[str] = []
    if datas_vagas and datas_vagas.strip():
        for d in datas_vagas.split(","):
            d = d.strip()
            if d:
                datas_iso.append(d)
    elif data_vaga and data_vaga.strip():
        datas_iso.append(data_vaga.strip())

    if not datas_iso:
        if request.headers.get("accept", "").startswith("application/json"):
            return JSONResponse(content={"detail": "Informe ao menos uma data para cotação."}, status_code=400)
        return templates.TemplateResponse(
            request=request,
            name="partials/cotacao_resultado.html",
            context={"request": request, "erro": "Informe ao menos uma data para cotação."},
        )

    # Validação de datas passadas (aviso visual - não bloqueia)
    hoje = date.today()
    datas_passadas_br: list[str] = []
    datas_iso_validas: list[str] = []
    for d_iso in datas_iso:
        try:
            d = date.fromisoformat(d_iso)
        except Exception:
            continue
        if d < hoje:
            datas_passadas_br.append(d.strftime("%d/%m/%Y"))
        else:
            datas_iso_validas.append(d_iso)

    # Parse certificações (lista separada por vírgula)
    certs: List[str] = []
    if certificacoes_epis and certificacoes_epis.strip():
        certs = [c.strip() for c in certificacoes_epis.split(",") if c.strip()]

    # Constrói entrada de precificação
    entrada = PrecificacaoInput(
        funcao=titulo,
        regiao=local or "São José dos Campos - SP",
        data_vaga=date.fromisoformat(datas_iso_validas[0]) if datas_iso_validas else None,
        hora_entrada=hora_entrada or "08:00",
        hora_saida=hora_saida or "17:00",
        duracao_horas=duracao_horas,
        nivel_funcao=nivel_funcao or "operacional",
        insalubridade=insalubridade or "nao",
        periculosidade=periculosidade or "nao",
        certificacoes_epis=certs,
        esforco_volume=esforco_volume,
        distancia_raio_km=distancia_raio_km,
        acesso_transporte=acesso_transporte or "boa",
        piso_regional_cct=piso_regional_cct,
        desconto_pacote=desconto_pacote or 0.0,
        suporte_local=suporte_local or False,
        risco_cliente=risco_cliente or "baixo",
        margem_tributos_taxas=margem_tributos_taxas or 0.15,
        min_diaria=min_diaria,
        max_diaria=max_diaria,
        revisao_manual=revisao_manual or False,
    )

    try:
        resultado = calcular_precificacao_pacote(
            db=db,
            entrada=entrada,
            datas_iso=datas_iso_validas if datas_iso_validas else datas_iso,
        )
    except ValueError as ve:
        if request.headers.get("accept", "").startswith("application/json"):
            return JSONResponse(content={"detail": str(ve)}, status_code=400)
        return templates.TemplateResponse(
            request=request,
            name="partials/cotacao_resultado.html",
            context={"request": request, "erro": str(ve)},
        )
    except Exception as e:
        logger.exception("Erro ao calcular cotação do pacote")
        if request.headers.get("accept", "").startswith("application/json"):
            return JSONResponse(content={"detail": f"Erro ao calcular cotação: {str(e)}"}, status_code=500)
        return templates.TemplateResponse(
            request=request,
            name="partials/cotacao_resultado.html",
            context={"request": request, "erro": f"Erro ao calcular cotação: {str(e)}"},
        )

    # Resposta JSON para chamadas de API
    if request.headers.get("accept", "").startswith("application/json") or request.headers.get("content-type", "").startswith("application/json"):
        return JSONResponse(content={
            "valor_calculado": resultado.valor_calculado,
            "valor_por_dia": resultado.valor_por_dia,
            "valor_total_pacote": resultado.valor_total_pacote,
            "quantidade_diarias": resultado.quantidade_diarias,
            "valor_base": resultado.valor_base,
            "valor_bruto": resultado.valor_bruto,
            "valor_com_adicionais": resultado.valor_com_adicionais,
            "valor_com_descontos": resultado.valor_com_descontos,
            "valor_final_bruto": resultado.valor_final_bruto,
            "min_diaria": resultado.min_diaria,
            "max_diaria": resultado.max_diaria,
            "atingiu_piso": resultado.atingiu_piso,
            "atingiu_teto": resultado.atingiu_teto,
            "requer_revisao_manual": resultado.requer_revisao_manual,
            "multiplicador_total": resultado.multiplicador_total,
            "total_adicionais": resultado.total_adicionais,
            "total_descontos": resultado.total_descontos,
            # Comissão da plataforma
            "comissao_percentual": resultado.comissao_percentual,
            "valor_comissao": resultado.valor_comissao,
            "valor_profissional": resultado.valor_profissional,
            "valor_total_empresa": resultado.valor_total_empresa,
            # Configuração e versão de precificação (auditoria)
            "pricing_version": resultado.pricing_version,
            "promocao_aplicada": resultado.promocao_aplicada,
            "breakdown": [
                {
                    "variavel": b.variavel,
                    "descricao": b.descricao,
                    "valor_entrada": b.valor_entrada,
                    "fator_aplicado": b.fator_aplicado,
                    "impacto_reais": b.impacto_reais,
                    "observacao": b.observacao,
                }
                for b in resultado.breakdown
            ],
            "observacoes": resultado.observacoes,
        })

    # Resposta HTML para HTMX (template existente)
    return templates.TemplateResponse(
        request=request,
        name="partials/cotacao_resultado.html",
        context={
            "request": request,
            "resultado": resultado,
            "datas_passadas": datas_passadas_br,
        },
    )

@router.post("/vagas")
async def publicar_vaga(
    request: Request,
    titulo: str = Form(...),
    local: str = Form(...),
    numero: Optional[str] = Form(None),
    bairro: Optional[str] = Form(None),
    cep: Optional[str] = Form(None),
    latitude: Optional[str] = Form(None),
    longitude: Optional[str] = Form(None),
    data_vaga: Optional[str] = Form(None),
    datas_vagas: Optional[str] = Form(None),
    hora_entrada: Optional[str] = Form("08:00"),
    hora_saida: Optional[str] = Form("17:00"),
    descricao: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    try:
        # Verifica status cadastral da empresa (bloqueia se pendente, exceto super_admin)
        empresa = verificar_empresa_status_aprovacao(db, usuario)

        # Determinar lista de datas ISO (YYYY-MM-DD)
        datas_iso: list[str] = []
        if datas_vagas and datas_vagas.strip():
            for d in datas_vagas.split(","):
                d = d.strip()
                if d:
                    datas_iso.append(d)
        elif data_vaga and data_vaga.strip():
            datas_iso.append(data_vaga.strip())

        if not datas_iso:
            return JSONResponse(
                content={"detail": "Pelo menos uma data deve ser informada."},
                status_code=400,
            )

        # Converte para objetos date e valida formato
        datas_parse: list[date] = []
        for d_iso in datas_iso:
            try:
                datas_parse.append(date.fromisoformat(d_iso))
            except Exception:
                return JSONResponse(
                    content={"detail": f"Data inválida: {d_iso}. Use o formato YYYY-MM-DD."},
                    status_code=400,
                )

        # Validação: não permitir publicar vaga em data/horário que já passou
        agora = datetime.now(timezone.utc).replace(tzinfo=None)
        hoje = agora.date()
        hora_entrada_str = hora_entrada or "08:00"
        try:
            hora_entrada_dt = datetime.strptime(hora_entrada_str, "%H:%M").time()
        except Exception:
            hora_entrada_dt = datetime.strptime("08:00", "%H:%M").time()

        datas_passadas: list[str] = []
        for parsed_date in datas_parse:
            data_br = parsed_date.strftime("%d/%m/%Y")
            if parsed_date < hoje:
                datas_passadas.append(data_br)
            elif parsed_date == hoje and hora_entrada_dt < agora.time():
                datas_passadas.append(f"{data_br} (horário {hora_entrada_str} já passou)")

        if datas_passadas:
            return JSONResponse(
                content={"detail": f"Não é possível publicar vaga em data(s) que já passou(ram): {', '.join(datas_passadas)}."},
                status_code=400,
            )

        # Validação: hora de entrada deve ser anterior à hora de saída
        try:
            hora_saida_dt = datetime.strptime(hora_saida or "17:00", "%H:%M").time()
        except Exception:
            hora_saida_dt = datetime.strptime("17:00", "%H:%M").time()
        if hora_entrada_dt >= hora_saida_dt:
            return JSONResponse(
                content={"detail": f"O horário de entrada ({hora_entrada_str}) deve ser anterior ao horário de saída ({hora_saida or '17:00'})."},
                status_code=400,
            )

        # Validação de latitude/longitude
        parsed_lat = None
        if latitude and latitude.strip():
            try:
                parsed_lat = float(latitude.strip())
            except ValueError:
                return JSONResponse(
                    content={"detail": "Latitude inválida."},
                    status_code=400,
                )
        parsed_lon = None
        if longitude and longitude.strip():
            try:
                parsed_lon = float(longitude.strip())
            except ValueError:
                return JSONResponse(
                    content={"detail": "Longitude inválida."},
                    status_code=400,
                )

        # Calcular precificação do pacote com o motor dinâmico (20 variáveis + comissão)
        entrada_prec = PrecificacaoInput(
            funcao=titulo,
            regiao=local or "São José dos Campos - SP",
            data_vaga=datas_parse[0],
            hora_entrada=hora_entrada_str,
            hora_saida=hora_saida or "17:00",
            # Campos não informados no formulário usam defaults do motor
        )
        resultado_prec = calcular_precificacao_pacote(
            db=db,
            entrada=entrada_prec,
            datas_iso=datas_iso,
        )

        quantidade_diarias = resultado_prec.quantidade_diarias
        valor_total_pacote = resultado_prec.valor_total_pacote
        valor_medio = resultado_prec.valor_calculado  # valor médio por diária (compatibilidade)
        data_inicial = datas_parse[0]
        data_final = datas_parse[-1]

        # Monta JSON de valor por diária: { "YYYY-MM-DD": valor, ... }
        valor_por_diaria_json = dict(resultado_prec.valor_por_dia)

        # Breakdown serializado para snapshot de auditoria
        breakdown_snapshot = json.dumps([
            {
                "variavel": b.variavel,
                "descricao": b.descricao,
                "valor_entrada": b.valor_entrada,
                "fator_aplicado": b.fator_aplicado,
                "impacto_reais": b.impacto_reais,
                "observacao": b.observacao,
            }
            for b in resultado_prec.breakdown
        ])

        # Salvar como 1 único registro de Vaga (pacote)
        db_vaga = Vaga(
            empresa_id=empresa.id,
            titulo=titulo,
            descricao=descricao,
            local=f"{local}, {numero or ''} - {bairro or ''}, {cep or ''}".strip(" ,-"),
            valor_diaria=valor_medio,  # valor médio por diária (compatibilidade)
            data_vaga=data_inicial,  # primeira data (compatibilidade)
            latitude=parsed_lat or -23.1896,
            longitude=parsed_lon or -45.8841,
            status="aberta",
            hora_entrada=hora_entrada_str,
            hora_saida=hora_saida or "17:00",
            total_horas=8.0,
            valor_hora_base=round(resultado_prec.valor_base / 8.0, 2),
            valor_base=resultado_prec.valor_base,
            multiplicador_dinamico=resultado_prec.multiplicador_total,
            valor_final=valor_total_pacote,  # soma total do pacote
            taxa_cancelamento=round(valor_total_pacote * 0.15, 2),  # taxa sobre o total do pacote
            # Campos de pacote único
            datas_vaga=json.dumps(datas_iso),
            valor_por_diaria=json.dumps(valor_por_diaria_json),
            quantidade_diarias=quantidade_diarias,
            data_inicial=data_inicial,
            data_final=data_final,
            preco_calculado_em=datetime.now(timezone.utc).replace(tzinfo=None),
            # Snapshot de precificação (auditoria)
            pricing_version=resultado_prec.pricing_version,
            breakdown_snapshot=breakdown_snapshot,
            comissao_percentual=resultado_prec.comissao_percentual,
            valor_comissao=resultado_prec.valor_comissao,
            valor_profissional=resultado_prec.valor_profissional,
            valor_total_empresa=resultado_prec.valor_total_empresa,
        )
        db.add(db_vaga)
        db.commit()
        db.refresh(db_vaga)

        # Auditoria
        try:
            registrar_auditoria(
                db, usuario.id, "PUBLICAR_VAGA", "Vaga",
                db_vaga.id,
                f"Pacote de {quantidade_diarias} diária(s) publicada(s): {titulo}",
            )
        except Exception:
            logger.exception("Erro ao registrar auditoria de publicação de pacote")

        # Retornar a tabela atualizada (mesmo fragmento de antes)
        vagas = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
        total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0

        # Notificar profissionais conectados via SSE sobre a nova vaga
        try:
            await notificar_nova_vaga(
                vaga_id=db_vaga.id,
                empresa_id=empresa.id,
                titulo=titulo,
                local=local,
                data_vaga=data_inicial.isoformat(),
                valor_total=valor_total_pacote,
            )
        except Exception:
            logger.exception("Erro ao disparar notificação SSE de nova vaga")

        # Preservar a aba ativa (vem via ?aba= injetado pelo htmx:configRequest)
        _status_db, _tab_atual, _status_filtro = _normalizar_filtro(
            request, aba=request.query_params.get("aba")
        )
        return templates.TemplateResponse(
            request=request,
            name="partials/vaga_rows.html",
            context={
                "request": request,
                "vagas": vagas,
                "total_valor": total_valor,
                "status_filtro": _status_filtro,
                "tab_atual": _tab_atual,
                "kpis": _contadores_kpis(db, empresa),
                "agora": datetime.now(timezone.utc).replace(tzinfo=None),
            },
            headers={"HX-Trigger": "vagaPublicada"},
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Erro ao publicar pacote de vagas")
        return JSONResponse(content={"detail": str(e)}, status_code=400)

@router.get("/vagas/{vaga_id}/editar")
def modal_editar_vaga(vaga_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    empresa = verificar_empresa_status_aprovacao(db, usuario)
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga: raise HTTPException(status_code=404, detail="Vaga não encontrada.")

    # Preparar datas do pacote para pré-preenchimento do modal (formato ISO para inputs)
    datas_pacote = []
    try:
        import json as _json
        datas_pacote = _json.loads(vaga.datas_vaga) if vaga.datas_vaga else []
    except Exception:
        datas_pacote = []
    if not datas_pacote and vaga.data_vaga:
        datas_pacote = [vaga.data_vaga.isoformat()]

    return templates.TemplateResponse(
        request=request,
        name="modal_editar_vaga.html",
        context={"request": request, "vaga": vaga, "datas_pacote": datas_pacote}
    )


@router.get("/vagas/{vaga_id}/detalhes")
def detalhes_vaga(
    vaga_id: int,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    """Retorna os detalhes completos de uma vaga/pacote, incluindo cada data com seu valor individual."""
    empresa = verificar_empresa_status_aprovacao(db, usuario)
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga:
        raise HTTPException(status_code=404, detail="Vaga não encontrada.")

    import json as _json

    # Datas do pacote
    datas_pacote: list[str] = []
    try:
        datas_pacote = _json.loads(vaga.datas_vaga) if vaga.datas_vaga else []
    except Exception:
        datas_pacote = []

    # Valor por data
    valor_por_diaria: dict[str, float] = {}
    try:
        valor_por_diaria = _json.loads(vaga.valor_por_diaria) if vaga.valor_por_diaria else {}
    except Exception:
        valor_por_diaria = {}

    # Montar detalhamento por data
    detalhamento = []
    for d_iso in datas_pacote:
        try:
            d_obj = date.fromisoformat(d_iso)
            d_br = d_obj.strftime("%d/%m/%Y")
        except Exception:
            d_br = d_iso
        detalhamento.append({
            "data_iso": d_iso,
            "data_br": d_br,
            "valor": valor_por_diaria.get(d_iso, vaga.valor_diaria),
        })

    # Profissional (se aceito)
    profissional = None
    if vaga.profissional_id:
        prof = db.query(Profissional).filter(Profissional.id == vaga.profissional_id).first()
        if prof:
            profissional = {
                "id": prof.id,
                "nome_completo": prof.nome_completo,
                "cpf": prof.cpf,
                "status_aprovacao": prof.status_aprovacao,
            }

    return JSONResponse(
        content={
            "id": vaga.id,
            "titulo": vaga.titulo,
            "local": vaga.local,
            "status": vaga.status,
            "quantidade_diarias": vaga.quantidade_diarias or len(datas_pacote) or 1,
            "valor_diaria_media": vaga.valor_diaria,
            "valor_final": vaga.valor_final,
            "data_inicial": vaga.data_inicial.isoformat() if vaga.data_inicial else None,
            "data_final": vaga.data_final.isoformat() if vaga.data_final else None,
            "hora_entrada": vaga.hora_entrada,
            "hora_saida": vaga.hora_saida,
            "criado_em": vaga.criado_em.isoformat() if vaga.criado_em else None,
            "aceito_em": vaga.aceito_em.isoformat() if vaga.aceito_em else None,
            "taxa_cancelamento": vaga.taxa_cancelamento or 0.0,
            "detalhamento_por_data": detalhamento,
            "profissional": profissional,
            "eh_pacote": len(datas_pacote) > 1,
        }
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
    data_vaga: Optional[str] = Form(None),
    datas_vagas: Optional[str] = Form(None),
    hora_entrada: Optional[str] = Form("08:00"),
    hora_saida: Optional[str] = Form("17:00"),
    descricao: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = verificar_empresa_status_aprovacao(db, usuario)
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga: raise HTTPException(status_code=404, detail="Vaga não encontrada.")

    # Determinar lista de datas ISO para edição (suporta pacote único)
    datas_iso: list[str] = []
    if datas_vagas and datas_vagas.strip():
        for d in datas_vagas.split(","):
            d = d.strip()
            if d:
                datas_iso.append(d)
    elif data_vaga and data_vaga.strip():
        datas_iso.append(data_vaga.strip())

    if not datas_iso:
        return JSONResponse(
            content={"detail": "Pelo menos uma data deve ser informada."},
            status_code=400,
        )

    datas_parse: list[date] = []
    for d_iso in datas_iso:
        try:
            datas_parse.append(date.fromisoformat(d_iso))
        except Exception:
            return JSONResponse(
                content={"detail": f"Data inválida: {d_iso}. Use o formato YYYY-MM-DD."},
                status_code=400,
            )

    # Validação de horário passado para cada data
    agora = datetime.now(timezone.utc).replace(tzinfo=None)
    hoje = agora.date()
    try:
        hora_entrada_dt = datetime.strptime(hora_entrada or "08:00", "%H:%M").time()
    except Exception:
        hora_entrada_dt = datetime.strptime("08:00", "%H:%M").time()

    for parsed_date in datas_parse:
        data_br = parsed_date.strftime("%d/%m/%Y")
        if parsed_date < hoje:
            return JSONResponse(
                content={"detail": f"Não é possível editar vaga para data que já passou: {data_br}."},
                status_code=400,
            )
        if parsed_date == hoje and hora_entrada_dt < agora.time():
            return JSONResponse(
                content={"detail": f"Não é possível editar vaga em horário que já passou: {data_br}."},
                status_code=400,
            )

    # Validação: hora de entrada deve ser anterior à hora de saída
    try:
        hora_saida_dt = datetime.strptime(hora_saida or "17:00", "%H:%M").time()
    except Exception:
        hora_saida_dt = datetime.strptime("17:00", "%H:%M").time()
    if hora_entrada_dt >= hora_saida_dt:
        return JSONResponse(
            content={"detail": f"O horário de entrada ({hora_entrada or '08:00'}) deve ser anterior ao horário de saída ({hora_saida or '17:00'})."},
            status_code=400,
        )

    # Recalcular precificação do pacote com o motor dinâmico
    entrada_prec = PrecificacaoInput(
        funcao=titulo,
        regiao=local or "São José dos Campos - SP",
        data_vaga=datas_parse[0],
        hora_entrada=hora_entrada or "08:00",
        hora_saida=hora_saida or "17:00",
    )
    resultado_prec = calcular_precificacao_pacote(
        db=db,
        entrada=entrada_prec,
        datas_iso=datas_iso,
    )

    quantidade_diarias = resultado_prec.quantidade_diarias
    valor_total_pacote = resultado_prec.valor_total_pacote
    valor_medio = resultado_prec.valor_calculado
    data_inicial = datas_parse[0]
    data_final = datas_parse[-1]

    valor_por_diaria_json = dict(resultado_prec.valor_por_dia)

    breakdown_snapshot = json.dumps([
        {
            "variavel": b.variavel,
            "descricao": b.descricao,
            "valor_entrada": b.valor_entrada,
            "fator_aplicado": b.fator_aplicado,
            "impacto_reais": b.impacto_reais,
            "observacao": b.observacao,
        }
        for b in resultado_prec.breakdown
    ])

    vaga.titulo = titulo
    vaga.local = f"{local}, {numero or ''} - {bairro or ''}, {cep or ''}".strip(" ,-")
    if descricao:
        vaga.descricao = descricao
    vaga.data_vaga = data_inicial
    vaga.data_inicial = data_inicial
    vaga.data_final = data_final
    vaga.quantidade_diarias = quantidade_diarias
    vaga.datas_vaga = json.dumps(datas_iso)
    vaga.valor_por_diaria = json.dumps(valor_por_diaria_json)
    vaga.valor_diaria = valor_medio
    vaga.valor_final = valor_total_pacote
    vaga.hora_entrada = hora_entrada or "08:00"
    vaga.hora_saida = hora_saida or "17:00"
    vaga.total_horas = 8.0
    vaga.valor_hora_base = round(resultado_prec.valor_base / 8.0, 2)
    vaga.valor_base = resultado_prec.valor_base
    vaga.multiplicador_dinamico = resultado_prec.multiplicador_total
    vaga.preco_calculado_em = datetime.now(timezone.utc).replace(tzinfo=None)
    # Snapshot de precificação (auditoria)
    vaga.pricing_version = resultado_prec.pricing_version
    vaga.breakdown_snapshot = breakdown_snapshot
    vaga.comissao_percentual = resultado_prec.comissao_percentual
    vaga.valor_comissao = resultado_prec.valor_comissao
    vaga.valor_profissional = resultado_prec.valor_profissional
    vaga.valor_total_empresa = resultado_prec.valor_total_empresa
    db.commit()

    registrar_auditoria(db, usuario.id, "EDITAR_VAGA", "Vaga", vaga.id, "Vaga/pacote editada")
    vagas = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0
    # Preservar a aba ativa (vem via ?aba= injetado pelo htmx:configRequest)
    _status_db, _tab_atual, _status_filtro = _normalizar_filtro(
        request, aba=request.query_params.get("aba")
    )
    return templates.TemplateResponse(
        request=request, name="partials/vaga_rows.html",
        context={
            "request": request, "vagas": vagas, "total_valor": total_valor,
            "status_filtro": _status_filtro,
            "tab_atual": _tab_atual,
            "kpis": _contadores_kpis(db, empresa),
            "agora": datetime.now(timezone.utc).replace(tzinfo=None),
        },
        headers={"HX-Trigger": "vagaPublicada"},
    )

@router.post("/vagas/{vaga_id}/excluir")
def excluir_vaga(vaga_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    empresa = verificar_empresa_status_aprovacao(db, usuario)
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga or vaga.status != "aberta": raise HTTPException(status_code=400, detail="Vaga não pode ser excluída.")
    
    taxa = get_taxa_cancelamento(db, vaga)
    vaga.status = "cancelada"; vaga.taxa_cancelamento = taxa
    db.commit()
    registrar_auditoria(db, usuario.id, "CANCELAR_VAGA", "Vaga", vaga.id, f"Vaga cancelada. Taxa: R$ {taxa}")

    vagas = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0
    # Preservar a aba ativa (vem via ?aba= injetado pelo htmx:configRequest)
    _status_db, _tab_atual, _status_filtro = _normalizar_filtro(
        request, aba=request.query_params.get("aba")
    )
    return templates.TemplateResponse(
        request=request, name="partials/vaga_rows.html",
        context={
            "request": request, "vagas": vagas, "total_valor": total_valor,
            "status_filtro": _status_filtro,
            "tab_atual": _tab_atual,
            "kpis": _contadores_kpis(db, empresa),
            "agora": datetime.now(timezone.utc).replace(tzinfo=None),
        },
        headers={"HX-Trigger": "vagaPublicada"},
    )

@router.post("/vagas/{vaga_id}/cancelar")
def cancelar_vaga_aceita(vaga_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    empresa = verificar_empresa_status_aprovacao(db, usuario)

    try:
        vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).with_for_update().first()
        if not vaga:
            raise HTTPException(status_code=404, detail="Vaga não encontrada.")
        if vaga.status != "aceita":
            raise HTTPException(status_code=400, detail="Apenas vagas aceitas podem ser canceladas.")

        checkin_existente = db.query(Checkin).filter(Checkin.vaga_id == vaga.id).first()
        if checkin_existente:
            raise HTTPException(status_code=400, detail="Não é possível cancelar: já há check-in registrado nesta vaga.")

        referencia = vaga.aceito_em or vaga.criado_em
        referencia = referencia.replace(tzinfo=None) if getattr(referencia, "tzinfo", None) is not None else referencia
        diferenca = datetime.now(timezone.utc).replace(tzinfo=None) - referencia

        taxa = get_taxa_cancelamento(db, vaga)

        vaga.status = "cancelada"
        vaga.taxa_cancelamento = taxa
        vaga.profissional_id = None
        vaga.aceito_em = None
        db.commit()
    except HTTPException as http_ex:
        db.rollback()
        raise http_ex
    except Exception as e:
        db.rollback()
        logger.exception("Erro ao cancelar vaga pela empresa")
        raise HTTPException(status_code=400, detail=f"Erro ao cancelar: {str(e)}")

    registrar_auditoria(
        db, usuario.id, "CANCELAR_VAGA_EMPRESA", "Vaga", vaga.id,
        f"Vaga #{vaga.id} cancelada pela empresa. Taxa: R$ {taxa}",
    )

    vagas = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0
    # Preservar a aba ativa (vem via ?aba= injetado pelo htmx:configRequest)
    _status_db, _tab_atual, _status_filtro = _normalizar_filtro(
        request, aba=request.query_params.get("aba")
    )
    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={
            "request": request,
            "vagas": vagas,
            "total_valor": total_valor,
            "status_filtro": _status_filtro,
            "tab_atual": _tab_atual,
            "kpis": _contadores_kpis(db, empresa),
            "agora": datetime.now(timezone.utc).replace(tzinfo=None),
        },
        headers={"HX-Trigger": "vagaPublicada, vagaAceita"},
    )


@router.get("/perfil")
def perfil_empresa(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    return templates.TemplateResponse(
        request=request,
        name="empresa_perfil.html",
        context={"request": request, "empresa": empresa, "usuario": usuario},
    )


@router.get("/perfil/editar")
def editar_perfil_empresa(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    return templates.TemplateResponse(
        request=request,
        name="empresa_perfil_editar.html",
        context={"request": request, "empresa": empresa, "usuario": usuario},
    )


@router.post("/perfil/editar")
def salvar_edicao_perfil_empresa(
    request: Request,
    razao_social: str = Form(...),
    cnpj: str = Form(...),
    nome_fantasia: Optional[str] = Form(None),
    telefone: Optional[str] = Form(None),
    endereco: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")

    # Verificar se CNPJ já está em uso por outra empresa
    if cnpj != empresa.cnpj:
        existente = db.query(Empresa).filter(Empresa.cnpj == cnpj).first()
        if existente:
            return JSONResponse(
                content={"detail": "CNPJ já está cadastrado para outra empresa."},
                status_code=400,
            )

    empresa.razao_social = razao_social
    empresa.cnpj = cnpj
    empresa.nome_fantasia = nome_fantasia
    empresa.telefone = telefone
    empresa.endereco = endereco
    db.commit()

    registrar_auditoria(
        db, usuario.id, "EDITAR_PERFIL_EMPRESA", "Empresa", empresa.id, "Perfil da empresa editado"
    )

    return HTMLResponse(
        content="<div class='text-green-600 text-sm font-medium p-4'>Dados atualizados com sucesso!</div>",
        headers={"HX-Trigger": "perfilAtualizado"},
    )


def validar_integridade_pacotes(vagas: list[Vaga]) -> list[str]:
    """Valida a integridade dos campos JSON das vagas. Retorna lista de mensagens de erro."""
    erros = []
    for vaga in vagas:
        for campo in ("datas_vaga", "valor_por_diaria"):
            valor = getattr(vaga, campo, None)
            if not valor:
                continue
            try:
                json.loads(valor)
            except Exception as e:
                erros.append(
                    "Vaga #%s (%s): campo '%s' com JSON corrompido (%s)"
                    % (vaga.id, vaga.titulo, campo, str(e))
                )
    return erros


@router.get("/vagas-tabela")
def listar_vagas_tabela(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
    status: Optional[str] = None,
    aba: Optional[str] = None,
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa and usuario.role == RoleUsuario.super_admin:
        empresa = db.query(Empresa).first()

    status_db, tab_atual, status_filtro = _normalizar_filtro(request, status, aba)
    kpis = _contadores_kpis(db, empresa)

    if not empresa:
        vagas = []
        total_valor = 0.0
        return templates.TemplateResponse(
            request=request,
            name="partials/vaga_rows.html",
            context={
                "request": request,
                "vagas": vagas,
                "total_valor": total_valor,
                "status_filtro": status_filtro,
                "tab_atual": tab_atual,
                "kpis": kpis,
                "agora": datetime.now(timezone.utc).replace(tzinfo=None),
                "erros_json": [],
            },
        )

    query = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id)

    if status_db is not None:
        query = query.filter(Vaga.status == status_db)

    vagas = query.order_by(Vaga.criado_em.desc()).all()
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0

    # Validar integridade dos JSONs (detectar dados corrompidos sem mascarar)
    erros_json = validar_integridade_pacotes(vagas)
    if erros_json:
        for erro in erros_json:
            logger.warning("ERRO DE INTEGRIDADE JSON: %s", erro)

    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={
            "request": request,
            "vagas": vagas,
            "total_valor": total_valor,
            "status_filtro": status_db,
            "tab_atual": tab_atual,
            "kpis": kpis,
            "agora": datetime.now(timezone.utc).replace(tzinfo=None),
            "erros_json": erros_json,
        },
    )


@router.get("/config/taxa-cancelamento")
def get_taxa_cancelamento_config(db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    """Retorna a taxa de cancelamento percentual cadastrada no sistema de gestão."""
    taxa_percentual = get_config_valor(db, "taxa_cancelamento_percentual", "15")
    return JSONResponse(content={"taxa_percentual": taxa_percentual})


# ---------------------------------------------------------------------------
# Endpoints de Live Sync (polling seguro)
# ---------------------------------------------------------------------------

@router.get("/api/sync-status")
def get_sync_status(usuario: Usuario = Depends(get_current_empresa_required)):
    """Retorna status de sincronia e timestamp para o indicador de relógio (1s)."""
    agora = datetime.now(timezone.utc).replace(tzinfo=None)
    return JSONResponse(
        content={
            "status": "online",
            "timestamp": agora.isoformat(),
            "hora_br": agora.strftime("%H:%M:%S"),
            "data_br": agora.strftime("%d/%m/%Y"),
        }
    )


@router.get("/api/carencia")
def get_carencia(db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    """Retorna HTML com contador de carência de 30 min (1s)."""
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa and usuario.role == RoleUsuario.super_admin:
        empresa = db.query(Empresa).first()

    agora = datetime.now(timezone.utc).replace(tzinfo=None)

    # Conta vagas criadas nos últimos 30 minutos (carência)
    limite = agora - timedelta(minutes=30)
    if empresa:
        qtd = (
            db.query(Vaga)
            .filter(Vaga.empresa_id == empresa.id, Vaga.criado_em >= limite)
            .count()
        )
    else:
        qtd = 0

    html = f"""
    <span class="text-xs font-medium text-amber-900 bg-amber-50 px-2 py-1 rounded border border-amber-200">
      Carência 30min: <strong>{qtd}</strong> nova(s)
    </span>
    """
    return HTMLResponse(content=html.strip())


@router.get("/api/kpis")
def get_kpis(db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    """Retorna totais de vagas da empresa por status (cards KPI do painel)."""
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa and usuario.role == RoleUsuario.super_admin:
        empresa = db.query(Empresa).first()
    return JSONResponse(content=_contadores_kpis(db, empresa))


@router.get("/vagas-partial")
def listar_vagas_partial(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
    status: Optional[str] = None,
    aba: Optional[str] = None,
):
    """Retorna fragmento HTML da tabela de vagas com suporte a ETag (polling leve, 5s)."""
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa and usuario.role == RoleUsuario.super_admin:
        empresa = db.query(Empresa).first()

    status_db, tab_atual, status_filtro = _normalizar_filtro(request, status, aba)
    kpis = _contadores_kpis(db, empresa)

    if not empresa:
        vagas = []
        total_valor = 0.0
        html = templates.TemplateResponse(
            request=request,
            name="partials/vaga_rows.html",
            context={
                "request": request,
                "vagas": vagas,
                "total_valor": total_valor,
                "status_filtro": status_filtro,
                "tab_atual": tab_atual,
                "kpis": kpis,
                "agora": datetime.now(timezone.utc).replace(tzinfo=None),
                "erros_json": [],
            },
        ).body
        etag = hashlib.md5(html).hexdigest()
        return Response(content=html, media_type="text/html", headers={"ETag": f'"{etag}"'})

    query = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id)

    if status_db is not None:
        query = query.filter(Vaga.status == status_db)

    vagas = query.order_by(Vaga.criado_em.desc()).all()
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0

    erros_json = validar_integridade_pacotes(vagas)
    if erros_json:
        for erro in erros_json:
            logger.warning("ERRO DE INTEGRIDADE JSON: %s", erro)

    html = templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={
            "request": request,
            "vagas": vagas,
            "total_valor": total_valor,
            "status_filtro": status_db,
            "tab_atual": tab_atual,
            "kpis": kpis,
            "agora": datetime.now(timezone.utc).replace(tzinfo=None),
            "erros_json": erros_json,
        },
    ).body

    etag = hashlib.md5(html).hexdigest()
    # Suporte a If-None-Match para 304 Not Modified
    if_none_match = request.headers.get("if-none-match")
    if if_none_match and if_none_match.strip('"') == etag:
        return Response(status_code=304, headers={"ETag": f'"{etag}"'})

    return Response(content=html, media_type="text/html", headers={"ETag": f'"{etag}"'})
