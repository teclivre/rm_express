from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.database import engine, Base
import app.models  # noqa: F401  (garante que os modelos estejam registrados no Base.metadata)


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
def root():
    return {
        "status": "online",
        "servico": "RM Express",
        "versao": "0.1.0",
        "mensagem": "RM Express - Marketplace B2B de Mão de Obra Sob Demanda",
    }


# Monta arquivos estáticos (será utilizado pelos templates e PWA)
app.mount("/static", StaticFiles(directory="app/static"), name="static")