"""creative_routes 表（M9 creative Task 4：形状轨迹生成结果落库）"""

revision = "0016"
down_revision = "0015"

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# 与模型 creative.py 的 JsonVariant 保持一致：PG 上建 JSONB（0005 同款）
JsonVariant = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "creative_routes",
        # Integer（非 BigInteger）：sqlite 下与 users.id 保持同型（0014 同款注释）
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("shape", sa.String(16), nullable=False),
        sa.Column("origin_lat", sa.Float(), nullable=False),
        sa.Column("origin_lon", sa.Float(), nullable=False),
        sa.Column("radius_m", sa.Float(), nullable=False),
        sa.Column("similarity", sa.Float(), nullable=False),
        sa.Column("loop_km", sa.Float(), nullable=False),
        sa.Column("access_km", sa.Float(), nullable=False),
        sa.Column("total_km", sa.Float(), nullable=False),
        sa.Column("connector_km", sa.Float(), nullable=False),
        sa.Column("has_climb", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("warnings", JsonVariant, nullable=False),
        sa.Column("result", JsonVariant, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )
    op.create_index("ix_creative_routes_user_id", "creative_routes", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_creative_routes_user_id", table_name="creative_routes")
    op.drop_table("creative_routes")
