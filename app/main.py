from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.database import engine, Base
import app.models  # noqa: F401  (garante que os modelos estejam registrados no Base.metadata)
from app.routers import empresa, profissional

templates = Jinja2Templates(directory="app/templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Cria todas as tabelas definidas nos modelos no banco configurado
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="RM Express",
    description="MVP Marketplace B2B de Mão de Obra Sob Demanda - RM Facilities",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/")
def home(request: Request):
    return templates.TemplateResponse(request=request, name="login.html", context={"request": request})


@app.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request=request, name="login.html", context={"request": request})


@app.get("/empresa")
def empresa_page(request: Request):
    return templates.TemplateResponse(request=request, name="empresa_dashboard.html", context={"request": request})


@app.get("/profissional")
def profissional_page(request: Request):
    return templates.TemplateResponse(request=request, name="profissional_dashboard.html", context={"request": request})


# Rotas de auth simplificadas (placeholders para MVP sem autenticação real)
@app.post("/auth/empresa")
def auth_empresa(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="partials/login_message.html",
        context={"request": request, "message": "Login de empresa simulado com sucesso! Redirecionando para o painel..."},
    )


@app.post("/auth/profissional")
def auth_profissional(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="partials/login_message.html",
        context={"request": request, "message": "Login de profissional simulado com sucesso! Redirecionando para o app..."},
    )


# Registra routers da API
app.include_router(empresa.router)
app.include_router(profissional.router)


# Monta arquivos estáticos (será utilizado pelos templates e PWA)
app.mount("/static", StaticFiles(directory="app/static"), name="static")