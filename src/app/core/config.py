from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "RAG API"
    api_v1_prefix: str = "/api/v1"
    # Backward compatibility: if set, this value has priority (used by manual/local Alembic runs).
    database_url: str | None = None

    postgres_host: str = "localhost"
    postgres_port: int = 5433
    postgres_user: str = "postgres"
    postgres_password: str = "postgres"
    postgres_maintenance_db: str = "postgres"
    control_db_name: str = "rag_control"

    ollama_base_url: str = "http://ollama:11434"
    llm_model: str = "mistral"
    embedding_model: str = "bge-m3"
    # Contexto do modelo enviado em toda chamada /api/generate (options.num_ctx). Sem ele o Ollama usa o
    # padrão (4–8 mil tokens) e trunca prompts maiores em silêncio. 16.384 cabe na VRAM de 8 GB com o
    # mistral Q4 (feature 003).
    llm_num_ctx: int = 16384
    # Modelo e parâmetros por tarefa (specs/005-rag-modelo-llm). Variável de modelo vazia usa `llm_model`.
    # Padrões da análise e do chat: os vencedores do comparativo em docs/avaliacao/baseline.md.
    analysis_model: str | None = "qwen3.5:9b"
    analysis_num_ctx: int = 16384
    analysis_temperature: float = 0.2
    # Raciocínio antes da resposta: só em modelos com esse modo (nos demais a análise falha).
    analysis_think: bool = False
    chat_model: str | None = "qwen3.5:9b"
    # 8.192: o modelo do chat divide a VRAM com o de embeddings; maior, os dois se alternam na GPU.
    chat_num_ctx: int = 8192
    chat_temperature: float = 0.2
    golden_model: str | None = None
    golden_num_ctx: int = 16384
    golden_temperature: float = 0.2
    # Teto da resposta da análise (num_predict) e reserva no orçamento: maior resposta medida na
    # avaliação da 003 foi 1.667 tokens; 3.072 dá folga (decisão do usuário: ajustar pelo medido).
    llm_answer_reserve_tokens: int = 3072
    # O mesmo teto quando o raciocínio está ligado: os tokens do raciocínio também contam.
    analysis_think_reserve_tokens: int = 6144
    # Recuperação de trechos da LGPD na análise: melhores por parte da entrada e teto total.
    lgpd_provisions_per_part: int = 3
    lgpd_max_provisions: int = 60
    # Modelo usado como LLM-judge nas avaliações RAGAS. Se não definido, cai no mesmo llm_model
    # de produção — mas usar um modelo diferente evita o viés do modelo se autoavaliar.
    ragas_judge_model: str | None = None
    # Sem contexto explícito o Ollama corta em silêncio os prompts longos do juiz.
    ragas_judge_num_ctx: int = 8192
    # Reranking opcional da busca híbrida do chat (feature 004, desligado por padrão em cada base):
    # LLM local que dá nota de relevância aos candidatos; sem resposta no prazo, vale a ordem da fusão.
    reranker_model: str = "qwen2.5:7b-instruct"
    reranker_timeout_s: float = 60
    report_download_api_key: str | None = None
    host: str = "0.0.0.0"
    port: int = 8000
    reload: bool = True
    cors_allow_origins: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    def get_database_url(self) -> str:
        if self.database_url:
            return self.database_url

        raise ValueError("Defina DATABASE_URL com uma conexão PostgreSQL válida.")

    def build_database_url(self, db_name: str) -> str:
        return (
            f"postgresql+psycopg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{db_name}"
        )

    def get_control_database_url(self) -> str:
        return self.build_database_url(self.control_db_name)

    def get_maintenance_database_url(self) -> str:
        return self.build_database_url(self.postgres_maintenance_db)


settings = Settings()
