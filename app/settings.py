"""Все настройки в одном месте. Остальной код получает Settings аргументом, а не читает окружение сам."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    db_host: str = "localhost"
    db_port: int = 1433
    db_name: str = "limits"
    db_user: str = "sa"
    db_password: str = ""
    timezone: str = "Europe/Kaliningrad"   # сутки и месяц для лимитов считаются по местному времени
    exchange_dir: str = "exchange"
    max_future_minutes: int = 5            # насколько метка времени может опережать часы сервиса
    max_age_days: int = 30                 # операции старше не принимаются
    admin_key: str = ""                    # ключ администратора правил; пустой - изменение правил закрыто

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        return cls(
            db_host=env.get("DB_HOST", cls.db_host),
            db_port=int(env.get("DB_PORT", cls.db_port)),
            db_name=env.get("DB_NAME", cls.db_name),
            db_user=env.get("DB_USER", cls.db_user),
            db_password=env.get("DB_PASSWORD", cls.db_password),
            timezone=env.get("TZ_NAME", cls.timezone),
            exchange_dir=env.get("EXCHANGE_DIR", cls.exchange_dir),
            admin_key=env.get("ADMIN_KEY", cls.admin_key),
        )
