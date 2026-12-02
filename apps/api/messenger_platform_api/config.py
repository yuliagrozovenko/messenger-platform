import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    environment: str = "production"
    allow_loopback_webhooks: bool = False
    allow_public_webhooks: bool = False
    encryption_key: str = field(default="", repr=False)
    default_ttl_seconds: int = 3600
    max_ttl_seconds: int = 86400
    webhook_timeout_seconds: float = 5
    identity_database_url: str = field(default="", repr=False)
    public_origin: str = "http://127.0.0.1:5173"
    development_mail_dir: str = ""
    identity_mail_transport: str = "local"
    allow_smtp_identity_email: bool = False
    inbox_follow_mail_enabled: bool = False
    telegram_test_enabled: bool = False
    email_test_enabled: bool = False
    deployment_region: str = "local"
    worker_group: str = "local"
    billing_fake_enabled: bool = False
    billing_fake_database_url: str = field(default="", repr=False)
    billing_ingress_database_url: str = field(default="", repr=False)
    billing_merchant_id: str = ""
    inbox_maintenance_database_url: str = field(default="", repr=False)
    inbox_realtime_maintenance_database_url: str = field(default="", repr=False)
    inbox_stream_cursor_keys: tuple[str, ...] = field(default=(), repr=False)
    media_uploads_enabled: bool = False
    media_key_ring_json: str = field(default="", repr=False)
    media_recovery_domain_id: str = field(default="", repr=False)
    media_process_owner_id: str = field(default="", repr=False)
    media_process_owner_secret: str = field(default="", repr=False)

    @classmethod
    def from_env(cls):
        media_enabled = os.getenv("MEDIA_UPLOADS_ENABLED") == "1"
        url = os.getenv("DATABASE_URL", "postgresql+asyncpg://messenger_runtime@127.0.0.1:55432/messenger_platform")
        if not url.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use postgresql+asyncpg; SQLite is not supported")
        return cls(database_url=url, environment=os.getenv("APP_ENV", "production"),
                   allow_loopback_webhooks=os.getenv("ALLOW_LOOPBACK_WEBHOOKS") == "1",
                   allow_public_webhooks=os.getenv("ALLOW_PUBLIC_WEBHOOKS") == "1",
                   encryption_key=os.getenv("APP_ENCRYPTION_KEY", ""),
                   identity_database_url=os.getenv("IDENTITY_DATABASE_URL", ""),
                   public_origin=os.getenv("PUBLIC_ORIGIN", "http://127.0.0.1:5173"),
                   development_mail_dir=os.getenv("DEVELOPMENT_MAIL_DIR", ""),
                   identity_mail_transport=os.getenv("IDENTITY_MAIL_TRANSPORT", "local"),
                   allow_smtp_identity_email=os.getenv("ALLOW_SMTP_IDENTITY_EMAIL") == "1",
                   inbox_follow_mail_enabled=os.getenv("INBOX_FOLLOW_MAIL_ENABLED") == "1",
                   telegram_test_enabled=os.getenv("TELEGRAM_TEST_ENABLED") == "1",
                   email_test_enabled=os.getenv("EMAIL_TEST_ENABLED") == "1",
                   deployment_region=os.getenv("DEPLOYMENT_REGION", "local"),
                   worker_group=os.getenv("WORKER_GROUP", "local"),
                   billing_fake_enabled=os.getenv("BILLING_FAKE_ENABLED") == "1",
                   billing_fake_database_url=os.getenv("BILLING_FAKE_DATABASE_URL", ""),
                   billing_ingress_database_url=os.getenv("BILLING_INGRESS_DATABASE_URL", ""),
                   billing_merchant_id=os.getenv("BILLING_MERCHANT_ID", ""),
                   inbox_maintenance_database_url=os.getenv("INBOX_MAINTENANCE_DATABASE_URL", ""),
                   inbox_realtime_maintenance_database_url=os.getenv("INBOX_REALTIME_MAINTENANCE_DATABASE_URL", ""),
                   inbox_stream_cursor_keys=tuple(value.strip() for value in
                       os.getenv("INBOX_STREAM_CURSOR_KEYS", "").split(",") if value.strip()),
                   media_uploads_enabled=media_enabled,
                   media_key_ring_json=os.getenv("MEDIA_KEY_RING_JSON", "") if media_enabled else "",
                   media_recovery_domain_id=os.getenv("MEDIA_RECOVERY_DOMAIN_ID", "") if media_enabled else "",
                   media_process_owner_id=os.getenv("MEDIA_PROCESS_OWNER_ID", "") if media_enabled else "",
                   media_process_owner_secret=os.getenv("MEDIA_PROCESS_OWNER_SECRET", "") if media_enabled else "")
