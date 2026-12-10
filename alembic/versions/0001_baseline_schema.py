"""Базова ревізія 25-табличної схеми crm_db (6 доменів, 38 індексів, chk_crm_*)."""

from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = "0001_baseline"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA_SQL_PATH = Path(__file__).resolve().parents[2] / "src" / "schema.sql"


def upgrade() -> None:
    """Застосувати базову ідемпотентну 25-табличну схему CORPUS CRM."""
    # 1. Зчитуємо канонічний DDL 25 таблиць, CHECK-обмежень та 38 індексів crm_db
    schema_sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")

    # 2. Виконуємо сирий DDL напряму через psycopg3-драйвер без парсингу :param
    op.get_bind().exec_driver_sql(schema_sql)


def downgrade() -> None:
    """Заблокувати руйнівний відкат baseline-ревізії клієнтської БД crm_db."""
    raise NotImplementedError(
        "Руйнівний відкат baseline-схеми crm_db заборонено "
        "для збереження клієнтських даних і CRM-аудиту."
    )
