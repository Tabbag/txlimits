"""Точка сборки: здесь, и только здесь, соединяются настройки, база и веб-интерфейс.

Запуск: uvicorn app.server:app --host 0.0.0.0 --port 8000
"""
from .api import create_app
from .db import connect
from .repository import MssqlRepository
from .settings import Settings

settings = Settings.from_env()
app = create_app(lambda: MssqlRepository(connect(settings, retries=3)), tz_name=settings.timezone,
                 admin_key=settings.admin_key)
