from typing import Optional
from fastapi import APIRouter, Request, Query
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse

from app.services.geocoding import sugerir_enderecos

router = APIRouter(prefix="/api/enderecos", tags=["Endereços"])
templates = Jinja2Templates(directory="app/templates")


@router.get("/sugerir")
def sugerir(
    request: Request, 
    q: Optional[str] = Query(""), 
    local: Optional[str] = Query("")
):
    termo = (q or local or "").strip()
    
    if len(termo) < 2:
        return HTMLResponse(content="")

    sugestoes = sugerir_enderecos(termo)

    return templates.TemplateResponse(
        request=request,
        name="partials/endereco_dropdown.html",
        context={"request": request, "sugestoes": sugestoes, "q_len": len(termo)},
    )
