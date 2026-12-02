"""抓取起点附近路网并打印统计（真实数据核验，M9 Task 2B/3 用）。

用法（在 backend/ 目录下，两种等价）：
    python -m scripts.fetch_roadnet --lat 22.5455 --lon 114.058 --radius 800
    python scripts/fetch_roadnet.py --lat 22.5455 --lon 114.058 --radius 800

行为：load_network（内存/磁盘缓存 → Overpass 多镜像 + 库内轨迹）→ 打印节点/边/总长/
分来源统计。只读库、不写库；磁盘缓存写入 GL_ROADNET_CACHE_DIR（默认 ./cache/roadnet）。
退出码：成功 0；抓取失败（RoadNetUnavailable 等）非 0 并打印原因。
"""
import argparse
import asyncio
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # 兼容 `python scripts/xxx.py`

from app.assistant.shapefit.graph import NetworkGraph


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="抓取起点附近路网（Overpass + 缓存 + 库内轨迹）并打印统计")
    parser.add_argument("--lat", type=float, required=True, help="起点纬度（WGS-84）")
    parser.add_argument("--lon", type=float, required=True, help="起点经度（WGS-84）")
    parser.add_argument("--radius", type=float, default=800.0, help="半径（米），默认 800")
    return parser


def format_stats(graph: NetworkGraph) -> str:
    """图统计的可读文本：节点/边/总长 + 分来源边数与长度。"""
    lines = [f"nodes: {len(graph.nodes)}", f"edges: {len(graph.edges)}",
             f"total_km: {sum(e.length_m for e in graph.edges) / 1000:.2f}"]
    by_source: Counter[str] = Counter(e.source for e in graph.edges)
    length_by_source: dict[str, float] = {}
    for edge in graph.edges:
        length_by_source[edge.source] = length_by_source.get(edge.source, 0.0) + edge.length_m
    for source in sorted(by_source):
        lines.append(f"{source}: {by_source[source]} edges, "
                     f"{length_by_source[source] / 1000:.2f} km")
    return "\n".join(lines)


async def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from app.assistant.roadnet import RoadNetUnavailable, load_network
    from app.core.db import SessionLocal

    try:
        async with SessionLocal() as session:
            graph = await load_network(session, args.lat, args.lon, args.radius)
    except RoadNetUnavailable as exc:
        print(f"路网抓取失败：{exc}", file=sys.stderr)
        return 1
    print(format_stats(graph))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
