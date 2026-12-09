"""
Configurações centralizadas do bot.
Carrega variáveis do .env e valida automaticamente.
"""

from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = BASE_DIR / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"
AUDIO_CACHE_DIR = BASE_DIR / "audio_cache"

# Garante que os diretórios existam
AUDIO_CACHE_DIR.mkdir(exist_ok=True)
FONTS_DIR.mkdir(parents=True, exist_ok=True)


class Settings(BaseSettings):
    """Configurações carregadas automaticamente do arquivo .env"""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # OpenAI
    openai_api_key: str

    # WhatsApp Cloud API (Meta)
    whatsapp_token: str
    whatsapp_app_secret: str
    whatsapp_verify_token: str
    whatsapp_phone_number_id: str
    whatsapp_waba_id: str = ""
    whatsapp_api_version: str = "v25.0"
    public_domain: str = ""

    # PostgreSQL (obrigatório no .env, sem senha padrão no código)
    database_url: str

    # Servidor
    server_host: str = "0.0.0.0"
    server_port: int = 8000

    # Bot
    bot_language: str = "pt-BR"
    session_timeout_minutes: int = 60

    # Proteção contra spam / abuso (quem abusa é ignorado em silêncio)
    rate_limit_per_minute: int = 6      # mensagens recebidas por número por minuto
    rate_limit_per_day: int = 150       # mensagens recebidas por número por dia
    loop_burst_count: int = 5           # N mensagens seguidas...
    loop_burst_seconds: float = 2.0     # ...com menos de X s entre elas → bloqueio
    loop_repeat_count: int = 4          # mesmo texto N vezes seguidas...
    loop_repeat_minutes: int = 10       # ...dentro de X min → bloqueio
    block_hours: int = 24               # duração de cada bloqueio temporário
    loop_permanent_after: int = 3       # a partir do N-ésimo bloqueio do mesmo número: permanente
    max_outbound_per_day: int = 800     # teto global de envios por dia (America/Sao_Paulo)
    admin_phone: str = ""               # wa_id do admin (com DDI); recebe alertas de bloqueio/teto


settings = Settings()
