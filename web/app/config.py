"""Settings, read from S2V_* environment variables (or web/.env)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_SECRET = "dev-secret-change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="S2V_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://s2v:s2v@localhost:5432/s2v"
    redis_url: str = "redis://localhost:6379/0"

    # S3-compatible storage. `s3_endpoint` is what the API uses (inside docker:
    # http://minio:9000); `s3_public_endpoint` is what the browser uses for the
    # pre-signed URLs (http://localhost:9000). Empty public endpoint = same.
    s3_endpoint: str = "http://localhost:9000"
    s3_public_endpoint: str = ""
    s3_bucket: str = "score2video"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_region: str = "us-east-1"
    upload_url_ttl: int = 900  # seconds a pre-signed upload stays valid
    download_url_ttl: int = 300
    media_url_ttl: int = 60 * 60 * 4  # the editor's audio: the page asks for a new one if it ends

    secret: str = DEV_SECRET
    cookie_secure: bool = False  # True behind HTTPS
    session_ttl: int = 60 * 60 * 24 * 14  # seconds

    # Upload limits in MB, per asset kind.
    max_score_mb: int = 20
    max_audio_mb: int = 200
    max_art_mb: int = 20

    # Validation and jobs.
    max_audio_minutes: float = 20  # longer recordings are refused by the validation job
    max_art_megapixels: float = 50
    validate_timeout: int = 60  # seconds a job may run before RQ stops it
    sync_timeout: int = 300
    preview_timeout: int = 120
    render_timeout: int = 60 * 60  # a 20-minute piece in 1080p takes ~20 min with one process
    render_processes: int = 0  # frame processes per render (0: the cores, at most 4)
    # How long RQ keeps a finished job in Redis; the job row in the database stays.
    job_result_ttl: int = 60 * 60 * 24
    sse_keepalive: float = 15  # seconds of silence before the stream rereads the job row


@lru_cache
def get_settings() -> Settings:
    return Settings()
