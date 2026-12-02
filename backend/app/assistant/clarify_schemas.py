from typing import Literal

from pydantic import BaseModel, Field


class ClarifyState(BaseModel):
    """澄清状态机状态：意图、已抽取槽位、已追问槽位、追问轮数。"""

    intent: str = "chat"
    slots: dict[str, str] = Field(default_factory=dict)
    asked: list[str] = Field(default_factory=list)
    round_no: int = 0


class LocationIn(BaseModel):
    """随消息携带的位置（M9 creative）：客户端坐标 + 可选地名。

    coords 标明客户端坐标系：引擎与存储一律 WGS-84，gcj02 入参在 apply_origin
    处先行反偏移（腾讯/高德系底图定位默认 GCJ-02）。
    纬度上限 85°：本地米制坐标系在极地附近不可用，越界即 422（而不是被误报成服务不可用）。
    """

    lat: float = Field(ge=-85, le=85)
    lon: float = Field(ge=-180, le=180)
    coords: Literal["wgs84", "gcj02"] = "wgs84"
    name: str | None = Field(None, max_length=60)
