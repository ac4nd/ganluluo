"""形状路线拟合：把目标轮廓贴合到起点附近的路网上（纯函数核心）。"""
from app.assistant.shapefit.fit import (
    FitConfig,
    FitSegment,
    ShapeFit,
    ShapeFitError,
    fit_shape,
    fit_shape_by_name,
)
from app.assistant.shapefit.graph import (
    CLIMB_SAC_SCALE,
    LocalFrame,
    NetEdge,
    NetNode,
    NetworkGraph,
    Snap,
    haversine_m,
)
from app.assistant.shapefit.router import Path, route
from app.assistant.shapefit.similarity import (
    chamfer,
    point_to_polyline_dist,
    resample_closed,
    resample_open,
    shape_similarity,
)

__all__ = [
    "CLIMB_SAC_SCALE",
    "FitConfig",
    "FitSegment",
    "LocalFrame",
    "NetEdge",
    "NetNode",
    "NetworkGraph",
    "Path",
    "ShapeFit",
    "ShapeFitError",
    "Snap",
    "chamfer",
    "fit_shape",
    "fit_shape_by_name",
    "haversine_m",
    "point_to_polyline_dist",
    "resample_closed",
    "resample_open",
    "route",
    "shape_similarity",
]
