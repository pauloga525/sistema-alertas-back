from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]

DB_NAMES = {"dev": "sat_pruebas", "prod": "sat_produccion"}
INSECURE_SECRETS = {"dev-secret-change-me", "cambie-esto-por-un-secreto-largo-y-aleatorio", ""}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    app_env: Literal["dev", "prod"] = "dev"
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str | None = None
    jwt_secret: str = "dev-secret-change-me"
    jwt_expire_minutes: int = 480
    google_client_id: str = ""
    allowed_domain: str = "uets.edu.ec"
    admin_email: str = "pauloga@uets.edu.ec"
    academic_year: str = "2026-2027"
    cors_origins: str = "http://localhost:4250"
    low_grade_threshold: float = 7.0
    max_upload_mb: int = 40

    @field_validator("admin_email", "allowed_domain")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.strip().lower()

    @property
    def is_dev(self) -> bool:
        return self.app_env == "dev"

    @property
    def db_name(self) -> str:
        return self.mongo_db or DB_NAMES[self.app_env]

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def models_dir(self) -> Path:
        d = BASE_DIR / "ml" / "models" / self.db_name
        d.mkdir(parents=True, exist_ok=True)
        return d


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if s.app_env == "prod" and s.jwt_secret in INSECURE_SECRETS:
        raise RuntimeError("En prod debe configurar JWT_SECRET con un valor seguro")
    if s.app_env == "prod" and not s.google_client_id:
        raise RuntimeError("En prod debe configurar GOOGLE_CLIENT_ID")
    return s
