"""Application settings, loaded from environment variables and the repo-root .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
# V6 (docs/deployment.md): Docker secrets are files in /run/secrets named after the setting, e.g.
# /run/secrets/groq_api_key or /run/secrets/database_password. Environment variables still win.
SECRETS_DIR = Path("/run/secrets")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        secrets_dir=SECRETS_DIR if SECRETS_DIR.is_dir() else None,
    )

    env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"
    # Message content is never logged unless explicitly enabled.
    log_content: bool = False

    # --- LLM provider ---------------------------------------------------
    provider: Literal["groq", "fake"] = "groq"
    groq_api_key: SecretStr | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Empty -> use default_model from app/providers/models.toml
    default_model: str = ""

    provider_max_attempts: int = Field(default=3, ge=1, le=5)
    provider_backoff_base_s: float = Field(default=0.5, gt=0)
    provider_backoff_cap_s: float = Field(default=8.0, gt=0)
    provider_connect_timeout_s: float = Field(default=5.0, gt=0)
    # Max silence between streamed chunks.
    provider_read_timeout_s: float = Field(default=30.0, gt=0)
    # Overall deadline for one generation, including retries.
    provider_total_timeout_s: float = Field(default=120.0, gt=0)
    # V6 load tests: realistic timing for PROVIDER=fake (0 = the fast test defaults). Groq qwen measured
    # TTFT ~0.3-0.6 s (docs/providers.md); FAKE_WORD_DELAY_MS approximates the token speed.
    # V6 routing (app/providers/routing.py): another model from models.toml [routes] may answer when the
    # requested one is rate limited, down or timing out before any output.
    model_fallback_enabled: bool = True
    # V6: how long per-request latency rows (route, status, duration only) are kept for Admin -> Operations.
    metrics_retention_days: int = Field(default=14, ge=1, le=365)
    fake_ttft_ms: int = Field(default=0, ge=0, le=60_000)
    fake_word_delay_ms: int = Field(default=0, ge=0, le=5_000)
    # V6 fault tests: share of fake calls that fail with a 503 before any output (1.0 = provider down).
    fake_failure_rate: float = Field(default=0.0, ge=0.0, le=1.0)

    # Applied to new conversations that don't specify their own system prompt.
    default_system_prompt: str = (
        "You are a friendly, professional customer-support assistant for a business. "
        "Answer clearly and concisely: prefer short paragraphs or brief lists, and keep most replies "
        "under 200 words unless the customer asks for detail. If you need information you do not have "
        "(such as order details or account data), say so and ask for it or suggest how to get help. "
        "Never invent policies, prices, order statuses or contact details."
    )

    # --- Chat / context (defaults sized for Groq free tier, docs/providers.md) ---
    context_budget_tokens: int = Field(default=3000, ge=256)
    context_safety_margin_tokens: int = Field(default=256, ge=0)
    max_message_chars: int = Field(default=8000, ge=1)
    chat_rate_per_minute: int = Field(default=20, ge=1)
    # Summarise history that no longer fits the budget (one extra, non-streamed LLM call in the
    # background after a reply, only once at least `summary_min_new_messages` new messages were dropped).
    context_summarization: bool = False
    summary_min_new_messages: int = Field(default=4, ge=1)
    summary_max_tokens: int = Field(default=300, ge=50)
    # A reply still "streaming" after this long is considered abandoned (e.g. server crash).
    stale_stream_after_s: int = Field(default=300, ge=30)

    # --- Database --------------------------------------------------------
    database_url: str = "postgresql+asyncpg://assistant:assistant_dev_pw@127.0.0.1:5433/assistant"
    # V6: the database password kept apart from the URL (a Docker secret file); replaces the URL's password.
    database_password: SecretStr | None = None
    test_database_url: str = "postgresql+asyncpg://assistant:assistant_dev_pw@127.0.0.1:5433/assistant_test"
    db_connect_timeout_s: float = Field(default=5.0, gt=0)

    # --- Auth / sessions ---------------------------------------------------
    session_cookie_name: str = "session"
    session_ttl_days: int = Field(default=14, ge=1, le=90)
    # Comma-separated browser origins allowed to make state-changing requests (CSRF defence).
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # --- Rate limits (per process; see docs/decisions.md #8) -----------------
    login_rate_per_minute: int = Field(default=5, ge=1)
    register_rate_per_minute: int = Field(default=5, ge=1)

    # --- V2 admin (docs/v2-architecture.md §4.1) --------------------------------
    # Comma-separated. These accounts are admins (synced at startup and login); public sign-up refuses
    # them, so create them with: scripts/dev.ps1 create-admin <email>
    admin_emails: str = ""
    # AGPL-3.0 (PyMuPDF): where users of a shared instance can get the source code. Shown in the UI footer.
    source_url: str = Field(default="", max_length=500)

    # --- Seeds for runtime settings (first start only; then edited in the admin panel, §11.4) ---
    business_name: str = "Our company"
    support_contact: str = ""
    welcome_message: str = "How can we help?"
    registration_open: bool = True
    general_answers_enabled: bool = True
    knowledge_gap_log_enabled: bool = True
    daily_token_limit_per_user: int = Field(default=0, ge=0)
    usage_day_timezone: str = "UTC"
    evidence_budget_tokens: int = Field(default=1200, ge=0)
    evidence_min_tokens: int = Field(default=400, ge=0)
    attachment_evidence_tokens: int = Field(default=700, ge=0)
    attachment_inline_max_tokens: int = Field(default=700, ge=0)
    retrieval_top_k: int = Field(default=8, ge=1, le=20)
    retrieval_min_score: float = Field(default=0.55, ge=0.0, le=1.0)  # calibrated: docs/embeddings.md
    # V3 step 4: "hybrid" adds Postgres full-text search, merged with the vector results by RRF.
    retrieval_mode: Literal["vector", "hybrid"] = "hybrid"  # kept by measurement: docs/eval/hybrid.md
    hybrid_candidates: int = Field(default=20, ge=1, le=100)  # taken from each list before merging
    rrf_k: int = Field(default=60, ge=1, le=1000)
    # V3 step 5: cross-encoder reranking of the top candidates ("" turns it off). Bundled in the image.
    rerank_model: str = "jinaai/jina-reranker-v1-tiny-en"  # kept by measurement: docs/eval/rerank.md
    rerank_candidates: int = Field(default=10, ge=2, le=50)
    # V6 step 3 (docs/eval/performance.md, decision #94): one rerank at a time with up to 4 threads was the
    # best measured setting (bounded memory, no OOM under load, fastest single reply).
    # 0 threads = min(4, CPU count).
    rerank_threads: int = Field(default=0, ge=0, le=16)
    rerank_concurrency: int = Field(default=1, ge=0, le=64)  # 0 = no limit (measured: OOM at 20 users)
    # Characters of each passage the reranker reads (0 = all). Measured: shorter input costs relevance.
    rerank_max_chars: int = Field(default=0, ge=0, le=20_000)

    @property
    def rerank_threads_effective(self) -> int:
        import os

        return self.rerank_threads or min(4, os.cpu_count() or 2)

    # V3 step 7 (rule-based, company knowledge only): 1.0 = plain relevance order; < 1 = MMR diversity.
    selection_mmr_lambda: float = Field(default=1.0, ge=0.0, le=1.0)
    # 0 = send whole chunks; N = trim each chunk to its N sentences most like the question.
    evidence_compression_sentences: int = Field(default=0, ge=0, le=20)
    # V3.5: rewrite follow-ups with the LLM before searching (off: V2's short-follow-up rule).
    query_rewrite_enabled: bool = False
    # V3.5: 0 = off; N = a chunk ranked in the keyword top N passes the score threshold (exact lookups).
    keyword_rescue_top_n: int = Field(default=0, ge=0, le=10)
    # V4: let the model use backend tools (seed; Admin decides after the first start).
    tools_enabled: bool = False
    # V5: long-term memory (seed; Admin decides after the first start; each customer opts in).
    memory_enabled: bool = False
    customer_instructions_max_chars: int = Field(default=1000, ge=0, le=4000)

    # --- V2 documents: storage and upload limits (security; not runtime-editable, §6.3) ---
    storage_dir: str = "/data/uploads"
    uploads_min_free_mb: int = Field(default=2048, ge=0)
    kb_max_file_mb: int = Field(default=25, ge=1, le=100)
    kb_max_pages: int = Field(default=500, ge=1)
    kb_max_documents: int = Field(default=500, ge=1)
    kb_max_total_mb: int = Field(default=1024, ge=1)
    kb_max_chunks_per_doc: int = Field(default=5000, ge=1)
    att_max_file_mb: int = Field(default=10, ge=1, le=100)
    att_max_pages: int = Field(default=50, ge=1)
    att_max_per_chat: int = Field(default=5, ge=1)
    att_max_per_user: int = Field(default=20, ge=1)
    att_max_total_mb_per_user: int = Field(default=50, ge=1)
    att_max_chunks_per_doc: int = Field(default=500, ge=1)
    max_extracted_chars_kb: int = Field(default=2_000_000, ge=1000)
    max_extracted_chars_att: int = Field(default=300_000, ge=1000)
    upload_rate_per_minute_admin: int = Field(default=30, ge=1)
    upload_rate_per_minute_customer: int = Field(default=10, ge=1)
    search_playground_rate_per_minute: int = Field(default=30, ge=1)
    attachment_wait_max_s: int = Field(default=120, ge=0)

    # --- V2 ingestion (§7) ------------------------------------------------------------------
    ingest_enabled: bool = True
    ingest_concurrency: int = Field(default=1, ge=1, le=4)
    ingest_poll_s: float = Field(default=5.0, gt=0)
    ingest_max_attempts: int = Field(default=3, ge=1, le=10)
    extract_timeout_s: float = Field(default=60.0, gt=0)
    extract_memory_mb: int = Field(default=1024, ge=128)
    chunk_target_tokens: int = Field(default=350, ge=50, le=480)
    chunk_overlap_tokens: int = Field(default=50, ge=0, le=200)
    chunk_max_tokens: int = Field(default=480, ge=64, le=510)

    # --- V2 embeddings (§8) -------------------------------------------------------------------
    embedder: Literal["fastembed", "fake"] = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_models_bundled: str = "BAAI/bge-small-en-v1.5"
    embedding_threads: int = Field(default=2, ge=1, le=16)
    # fastembed's model folder (baked into the image at /models; FASTEMBED_CACHE_PATH)
    fastembed_cache_path: str = "/models"

    @field_validator("source_url")
    @classmethod
    def _http_source_url(cls, v: str) -> str:
        v = v.strip()
        if v and not v.lower().startswith(("https://", "http://")):
            raise ValueError("SOURCE_URL must start with https:// or http://")
        return v

    @property
    def admin_email_set(self) -> frozenset[str]:
        return frozenset(e.strip().lower() for e in self.admin_emails.split(",") if e.strip())

    @property
    def bundled_embedding_models(self) -> list[str]:
        """Models baked into the image (EMBEDDING_MODELS_BUNDLED); only these can be switched to (§8.4)."""
        return [m.strip() for m in self.embedding_models_bundled.split(",") if m.strip()]

    @property
    def allowed_origin_set(self) -> frozenset[str]:
        return frozenset(o.strip().rstrip("/") for o in self.allowed_origins.split(",") if o.strip())

    # None = secure cookies only when ENV=prod. Set false to allow plain-HTTP access (e.g. a LAN demo).
    cookie_secure: bool | None = None

    # V6 production checks (app/core/prodcheck.py): the address users open, e.g. https://chat.example.com
    # (empty = not public yet), and whether to refuse to start with unsafe settings (docker-compose.prod.yml).
    public_url: str = ""
    production_checks: bool = False

    @model_validator(mode="after")
    def _apply_database_password(self) -> Settings:
        if self.database_password is not None:
            from sqlalchemy.engine import make_url

            password = self.database_password.get_secret_value().strip()
            url = make_url(self.database_url).set(password=password)
            self.database_url = url.render_as_string(hide_password=False)
        return self

    @property
    def secure_cookies(self) -> bool:
        return self.env == "prod" if self.cookie_secure is None else self.cookie_secure


@lru_cache
def get_settings() -> Settings:
    return Settings()
