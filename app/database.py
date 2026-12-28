import os
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./rm_express.db")

if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def migrar_schema_sqlite(engine):
    """
    Helper idempotente de migração leve para SQLite.
    Verifica PRAGMA table_info e executa ALTER TABLE caso faltem colunas de precificação,
    localização e endereço estruturado.
    """
    if "sqlite" not in str(engine.url):
        return

    colunas_desejadas = {
        "vagas": {
            "valor_base": "FLOAT DEFAULT 150.0",
            "multiplicador_dinamico": "FLOAT DEFAULT 1.0",
            "valor_final": "FLOAT DEFAULT 150.0",
            "preco_calculado_em": "DATETIME",
            "numero": "VARCHAR(20)",
            "bairro": "VARCHAR(100)",
            "cep": "VARCHAR(20)",
            "hora_entrada": "VARCHAR(10) DEFAULT '08:00'",
            "hora_saida": "VARCHAR(10) DEFAULT '17:00'",
            "total_horas": "FLOAT DEFAULT 8.0",
            "valor_hora_base": "FLOAT DEFAULT 18.75",
            "taxa_cancelamento": "FLOAT DEFAULT 0.0",
            "lote_id": "VARCHAR(50)",
            "datas_vaga": "TEXT",
            "valor_por_diaria": "TEXT",
            "quantidade_diarias": "INTEGER",
            "data_inicial": "DATE",
            "data_final": "DATE",
            # Snapshot de precificação (auditoria)
            "pricing_version": "VARCHAR(20)",
            "breakdown_snapshot": "TEXT",
            "comissao_percentual": "FLOAT",
            "valor_comissao": "FLOAT",
            "valor_profissional": "FLOAT",
            "valor_total_empresa": "FLOAT",
        },
        "regras_precificacao": {
            "multiplicador_override": "FLOAT",
            "comissao_base": "FLOAT DEFAULT 0.15",
            "comissao_min": "FLOAT DEFAULT 0.05",
            "comissao_max": "FLOAT DEFAULT 0.40",
            "pricing_version": "VARCHAR(20) DEFAULT '1.0.0'",
        },
        "empresas": {
            "cep": "VARCHAR(10)",
            "logradouro": "VARCHAR(255)",
            "bairro": "VARCHAR(100)",
            "cidade": "VARCHAR(100)",
            "uf": "VARCHAR(2)",
            "numero": "VARCHAR(20)",
            "complemento": "VARCHAR(100)",
        },
        "profissionais": {
            "endereco": "TEXT",
            "cep": "VARCHAR(10)",
            "logradouro": "VARCHAR(255)",
            "bairro": "VARCHAR(100)",
            "cidade": "VARCHAR(100)",
            "uf": "VARCHAR(2)",
            "numero": "VARCHAR(20)",
            "complemento": "VARCHAR(100)",
            "chave_pix": "VARCHAR(255)",
        },
    }

    try:
        with engine.connect() as conn:
            for tabela, colunas in colunas_desejadas.items():
                try:
                    res = conn.execute(text(f"PRAGMA table_info({tabela});")).fetchall()
                    if not res:
                        continue
                    colunas_existentes = {col[1] for col in res}
                    for col_nome, col_tipo in colunas.items():
                        if col_nome not in colunas_existentes:
                            try:
                                conn.execute(text(f"ALTER TABLE {tabela} ADD COLUMN {col_nome} {col_tipo};"))
                                conn.commit()
                                print(f"[Migração SQLite] Adicionada coluna '{col_nome}' na tabela {tabela}.")
                            except Exception as e:
                                print(f"[Migração SQLite] Aviso ao adicionar '{col_nome}' em {tabela}: {e}")
                except Exception as e:
                    print(f"[Migração SQLite] Erro ao verificar tabela {tabela}: {e}")
    except Exception as e:
        print(f"[Migração SQLite Error]: {e}")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
