from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

JsonVariant = JSON().with_variant(JSONB(), "postgresql")


class CreativeRoute(Base):
    """形状轨迹生成结果（M9 creative）：一次 fit_shape_by_name 的落库行。

    坐标与指标一律 WGS-84（result 为 ShapeFit.to_dict() 原样 JSON）；
    展示层经 creative_service.display_payload 转 GCJ-02。
    """

    __tablename__ = "creative_routes"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    shape: Mapped[str] = mapped_column(String(16))
    origin_lat: Mapped[float] = mapped_column(Float)
    origin_lon: Mapped[float] = mapped_column(Float)
    radius_m: Mapped[float] = mapped_column(Float)
    similarity: Mapped[float] = mapped_column(Float)
    loop_km: Mapped[float] = mapped_column(Float)
    access_km: Mapped[float] = mapped_column(Float)
    total_km: Mapped[float] = mapped_column(Float)
    connector_km: Mapped[float] = mapped_column(Float)
    has_climb: Mapped[bool] = mapped_column(Boolean, default=False)
    warnings: Mapped[list] = mapped_column(JsonVariant, default=list)
    result: Mapped[dict] = mapped_column(JsonVariant, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
