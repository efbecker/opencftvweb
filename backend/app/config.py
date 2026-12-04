"""Configuração lida de variáveis de ambiente (/etc/webcftv/webcftv.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on", "sim")


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv(
        "WEBCFTV_DATABASE_URL", "postgresql://webcftv:webcftv@127.0.0.1:5432/webcftv"))
    # Segredo para assinar os JWT de sessão
    jwt_secret: str = field(default_factory=lambda: os.getenv("WEBCFTV_JWT_SECRET", ""))
    # Chave Fernet (base64 urlsafe, 32 bytes) para criptografar credenciais dos servidores
    fernet_key: str = field(default_factory=lambda: os.getenv("WEBCFTV_FERNET_KEY", ""))
    session_hours: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_SESSION_HOURS", "12")))
    remember_days: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_REMEMBER_DAYS", "30")))
    cookie_secure: bool = field(default_factory=lambda: _bool("WEBCFTV_COOKIE_SECURE", True))
    cookie_name: str = "webcftv_session"

    go2rtc_url: str = field(default_factory=lambda: os.getenv("WEBCFTV_GO2RTC_URL", "http://127.0.0.1:1984"))

    # Healthcheck
    health_interval_s: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_HEALTH_INTERVAL", "15")))
    health_timeout_s: float = field(default_factory=lambda: float(os.getenv("WEBCFTV_HEALTH_TIMEOUT", "3")))
    latency_warn_ms_internal: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_LATENCY_WARN_LAN", "150")))
    latency_warn_ms_external: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_LATENCY_WARN_WAN", "400")))

    # Exportação
    export_dir: str = field(default_factory=lambda: os.getenv("WEBCFTV_EXPORT_DIR", "/opt/webcftv/exports"))
    export_max_minutes: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_EXPORT_MAX_MIN", "60")))
    export_retention_h: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_EXPORT_RETENTION_H", "24")))
    ffmpeg_bin: str = field(default_factory=lambda: os.getenv("WEBCFTV_FFMPEG", "/usr/bin/ffmpeg"))

    # Proteção de login
    login_max_failures: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_LOGIN_MAX_FAILURES", "5")))
    login_lock_minutes: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_LOGIN_LOCK_MIN", "15")))

    audit_retention_days: int = field(default_factory=lambda: int(os.getenv("WEBCFTV_AUDIT_RETENTION_DAYS", "365")))


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if not s.jwt_secret or len(s.jwt_secret) < 32:
        raise RuntimeError("WEBCFTV_JWT_SECRET ausente ou curto (mínimo 32 caracteres)")
    if not s.fernet_key:
        raise RuntimeError("WEBCFTV_FERNET_KEY ausente (gere com: python3 -c 'from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())')")
    return s
