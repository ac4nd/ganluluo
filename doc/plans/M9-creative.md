# M9-creative · 形状轨迹（助手驱动的“走出一个形状”）实现计划 v2

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox syntax.

## 产品流程（用户定稿，2026-12-02）

不做屏幕手绘。用户只给需求，助手执行：

1. 用户说“我要一条爱心形状的轨迹” → 意图 `creative`，助手**先问是否指定起点位置**（选项：不指定找现成的 / 用我的当前位置 / 在地图上选位置）。
2. **不指定** → 直接在库里找现成的形状路线返回（第一级）。
3. **指定位置范围** → 先在该范围附近找现成的形状路线（第二级）；找不到 → 把该位置附近的线路（路网 + 库内可行走轨迹）铺到地图上，再从中规划出贴合形状的路线（第三级）。

现成路线的判定 = 轨迹几何相似度（有坐标的路线）∪ 名称严格匹配。**现状：库内 1472 条无形状路线、仅 1 条有坐标 → 第一/二级今天必然为空**，匹配器照样实现，数据补上后自动生效。

## 已查实的事实

- Overpass（OSM）本机**直连可用**：`maps.mail.ru/osm/tools/overpass/api/interpreter` 200；主站 `overpass-api.de` 拒绝通用 UA（406）且常满载（502）；`kumi.systems`、`private.coffee` 不通。经系统代理（127.0.0.1:7890）访问 mail.ru → 504，故路网抓取**默认直连不走系统代理**。
- OSM 是唯一免 key 能拿到可步行路网图形的来源，且带 `sac_scale`/`via_ferrata` 标签（攀爬标注）。高德等只提供途经点≤16 的步行途经规划、无攀爬信息、需用户 key → 保留为可替换适配器（defer）。
- 库内 `routes.track_points` 仅 1 条（#7 徽杭古道演示，68 点，`[{lat, lon, ele}]`）；`start_lat/lon` 仅 6 条；`climb_m` 是累计爬升米数，不是攀岩标记。
- 千问方案的“贝塞尔平滑”**不采纳**：会把路线抹离真实道路。路线点必须落在路网上。

## Architecture

- **数据源 → 图 → 引擎**：数据源只产出 `NetworkGraph`（`app/assistant/shapefit/graph.py`，已实现），引擎只消费图。替换数据源不动引擎。
- **拟合引擎（纯函数）**：轮廓归一化 → 在起点处按（旋转 × 缩放）放置 → 轮廓 Douglas-Peucker 简化为锚点 → 锚点吸附到最近路网边 → 相邻锚点间在路网上做带“偏离轮廓惩罚”的最短路 → 首尾相接成环 + 起点接驳段（原路往返）→ 与轮廓算相似度打分 → 取最优放置。
- **诚实标注**：段 kind = `road`（地图路网）/ `track`（库内轨迹）/ `access`（起点接驳）/ `connector`（无法沿路网连通的直线连接，**不可通行**，计入 warnings）。攀爬：途经边 `climb`（via ferrata 或 SAC T4+）→ 段级标注 + 全线 `has_climb`。
- **任意形状分段处理**：引擎只吃闭合折线点列，不认形状名——固定形状库给点列；手绘/LLM 生成的点列以后直接进同一管线。
- **坐标系**：引擎与存储一律 WGS-84；展示到腾讯/高德底图前转 GCJ-02（`app/assistant/gcj02.py`）。

## Global Constraints

- 后端 258 基线不回退；前端 tsc/vitest 30/双构建绿；既有断言零改动
- 几何核心纯函数：同输入逐字节同输出（确定性：所有平局按固定规则打破）；所有公式有单测
- Mimosa：外联 URL 仅 http/https 且请求前过 `assert_safe_external_url`；SQL 一律参数绑定/ORM；凭据只从环境变量读
- 合成/连接段必须诚实标注——不冒充可通行路线；攀爬段不隐藏
- 提交前缀白名单；miniapp 提交走子代理；**不得纳入用户未提交的改动**（`protype/*`、`miniapp/src/pages/login/*`、`wechat-login/*`、`miniapp/src/assets/`）

---

### Task 1: 共享契约 `shapefit/graph.py`（已完成，主会话）

`NetNode` / `NetEdge(u, v, length_m, highway, name, source, source_id, sac_scale, via_ferrata)`（`climb`、`cost_factor` 属性）/ `NetworkGraph(nodes, edges, adj)` / `LocalFrame(graph, lat0, lon0, cell_m)`（`to_xy`、`to_latlon`、`node_xy`、`edge_len`、`point_on_edge`、`stub`（死路边标记）、`snap(x, y, max_dist, stub_penalty=0.0) -> Snap(edge, t, x, y, dist)`——`stub_penalty` 让死路边按 `dist + penalty` 参与比较，有通路时不把锚点吸到死路上）/ `haversine_m`。14 单测绿（含两个回归：递减方向的边必须入空间索引；死路惩罚）。

> 首次真实路网验证发现的两处契约/设计缺陷（已修）：① 空间索引用 `range(cell(x1), cell(x2)+1)` 登记边，递减方向的边 range 为空、完全不进索引（真实路网约半数的边）→ 按 `(min, max)` 取范围；② 原版拟合在真实路网上锚点过稀（DP 在直边上只留端点，间距近 1 km）、寻路上限过松（相邻锚点可绕 2.5 km）、搜索偏向放大（默认 800 m 选了 1000 m）、无路网处仍硬凑（湾面/湖面上返回 9 km 折返线且相似度 0.78）→ Task 2A 调参见下。

- [x] Commit（随 Task 2 一并提交）

### Task 2A: 拟合引擎（纯函数）

**Files:**
- Modify: `backend/app/assistant/shapes.py`（心形朝向与注释订正；新增 `simplify_closed`、`normalize_closed`、`SHAPE_LABELS`、`SHAPE_NAME_PATTERNS` + `detect_shape_in_name`；删 `shape_edges`）
- Create: `backend/app/assistant/shapefit/router.py`、`similarity.py`、`fit.py`；Modify `shapefit/__init__.py`（导出）
- Create: `backend/app/assistant/gcj02.py`
- Delete: `backend/app/assistant/creative.py`、`backend/tests/test_creative_engine.py`（旧拼接引擎：把库内轨迹段旋转缩放贴到轮廓上后已不在真实道路上，且库内仅 1 条有坐标 → 实际几乎全是合成直线。已由本任务取代）
- Create: `backend/tests/test_shapes.py`、`tests/test_shapefit_router.py`、`tests/test_shapefit_fit.py`、`tests/test_shapefit_similarity.py`、`tests/test_gcj02.py`

**Interfaces:**

- `shapes.py`
  - `build_shape(name, points_per_shape=24)`：保持现有签名与闭合语义。心形**不翻转 y**（参数方程本身尖朝下）；注释写明“轮廓在地图上的朝向由拟合引擎旋转搜索决定”。
  - `simplify_closed(points, tol) -> list[(x, y)]`：闭合折线 DP 简化。输入可含/不含闭合重复点；输出**不含**闭合重复点、**保留首点**、至少 3 点；`len(points) < 3` 或 `tol < 0` → ValueError。
  - `normalize_closed(points) -> (norm_points, centroid, scale)`：按弧长均匀重采样（256 点）求质心与最大半径，整体平移缩放为质心在原点、最大半径 1；返回缩放后的原点列（去掉闭合重复点）。`scale == 0` → ValueError。
  - `SHAPE_LABELS: dict[str, str]`（heart=爱心…）；`SHAPE_NAME_PATTERNS: dict[str, str]`（严格：如 heart `爱心|心形|❤`；circle 不得被“环形栈道”命中）；`detect_shape_in_name(text) -> str | None`。
- `shapefit/router.py`
  - `Path(points: tuple[(x, y), ...], length_m: float, edges: tuple[int, ...])`
  - `route(frame, a: Snap, b: Snap, *, max_cost: float, penalty: dict[int, float] | None = None, bounds=None) -> Path | None`：Dijkstra（堆键 `(dist, node_id)`，确定性）。边代价 `frame.edge_len[i] * edge.cost_factor * (1 + penalty.get(i, 0.0))`；`bounds=(minx, miny, maxx, maxy)` 时只展开界内节点（两端节点除外）；超过 `max_cost` 或不可达 → None。同边：沿边直达（`|Δt| × 代价`）与绕网络路径取代价小者（平局取沿边）；`a == b` → 单点零长路径。首尾部分边按 t 截取，`length_m` 为本地欧氏长度（非代价）。
- `shapefit/similarity.py`
  - `resample_closed(points, step_m)`、`resample_open`、`point_to_polyline_dist(p, poly, closed)`、`chamfer(a, b)`（两条闭合折线的对称平均最近距离）
  - `shape_similarity(track: Sequence[(lat, lon)], outline, *, rotations=24) -> float`：库内轨迹 vs 目标形状，0..1，尺度/平移/旋转无关（轨迹投影到米制 → `normalize_closed` → 旋转搜索取最优 → 与 fit 同一公式 `clamp(1 − chamfer / similarity_scale_ratio, 0, 1)`，归一化半径为 1）。
- `shapefit/fit.py`
  - `FitSegment(kind, points: tuple[(lat, lon)], km, climb, labels, climb_notes)`
  - `ShapeFit(shape, radius_m, rotation_deg, start_mode, segments, outline, start, loop_km, access_km, total_km, similarity, detour_ratio, connector_km, anchors_total, anchors_dropped, has_climb, climb_segments, warnings, center, bounds)` + `to_dict()`（JSON 可序列化）
  - `ShapeFitError(RuntimeError).code ∈ {"EMPTY_NETWORK", "NO_NETWORK_NEAR_START", "FIT_FAILED", "LOW_QUALITY"}`
  - `FitConfig(rotations=12, scales=(1.0, 0.8, 1.33), top_k=4, snap_ratio=0.35, simplify_ratio=0.04, max_anchor_spacing_ratio=0.35, stub_penalty_ratio=0.3, outline_penalty=2.0, similarity_scale_ratio=0.25, max_miss_ratio=0.1, max_mean_snap_ratio=0.15, shift_ratio=1.25, min_similarity=0.6, max_connector_ratio=0.15, max_detour=2.2, fit_tolerance_ratio=0.15, min_fit_ratio=0.8, max_routed=10, size_preference=0.3)`
  - `fit_shape(outline, graph, start, *, radius_m=600.0, start_mode="center", shape="custom", config=FitConfig()) -> ShapeFit`；`fit_shape_by_name(name, ...)` 便利函数。`radius_m` 为**首选半径**（默认 600 m）：引擎在 0.8×–1.33× 间搜索并偏好请求值；`ShapeFit.radius_m` 为实际放置半径；`climb_segments` 为含攀爬段的段数。
  - 算法：
    1. `norm, _, _ = normalize_closed(outline)`；`frame = LocalFrame(graph, *start)`；空图 → `EMPTY_NETWORK`。
    2. 候选放置：`s ∈ scales`，`k ∈ range(rotations)`，`θ = 360k/rotations`，`R = s × radius_m`。`P = c + Rot(θ)(R × norm)`；`center` 模式 `c = (0,0)`，`edge` 模式 `c = −Rot(θ)(R × norm[0])`（轮廓首点落在起点）。
    3. 锚点 `A = densify_closed(simplify_closed(P, simplify_ratio × R), max_anchor_spacing_ratio × R)`（DP 后按最大间距沿弦加密，直边不留 1 km 空档）；逐点 `frame.snap(x, y, snap_ratio × R, stub_penalty_ratio × R)`。
    4. 可行性闸（路由前）：吸附率 ≥ `1 − max_miss_ratio` 且 `mean(min(dist, reach)) / R ≤ max_mean_snap_ratio`，否则该候选不路由。
    5. 预分 `mean(min(dist, reach)) / R + 1.0 × (#未吸附)/len(A)`（越小越好），按 `(预分, s 下标, k, 平移量)` 升序路由：前 `top_k` 取已达标者中分数最高；全不达标时按序懒扫描到首个达标者，最多寻路 `max_routed` 个候选。
    6. 平移回退（仅 center 模式）：无未平移候选可行时，追加 8 个方向、距离 `shift_ratio × R` 的平移放置（轮廓中心离开起点，由接驳段连回起点）。
    7. 逐候选建环：`penalty[i] = outline_penalty × d(edge_i 中点, 锚点多边形) / R`；`bounds` = P 的包围盒外扩 1.0×R；相邻保留锚点间 `route(...)`。**接受与否只看几何长度**：锚点间 ≤ 3.5 × 直线距离、接驳 ≤ 3 × 直线距离（寻路器另按 1.5 倍余量做长度剪枝）。代价 = 长度 × 道路等级 × (1 + 偏离惩罚) 只用于选路——公园实测按代价设上限会误杀 20 段衔接中的 5 段正常弯曲步道。失败 → **丢弃吸附距离较大的那一端并重试**（`edge` 模式的首锚点不可去），环缩到 3 个锚点仍失败才出直线 `connector`（如实告警）。
    8. 入口锚点：取距起点最近的 4 个环锚点，分别按接驳上限试寻路，选**路由长度最短**者（都不通则退回直线最近者）；环段按入口起顺序排列。
    9. 接驳：`frame.snap(0, 0, 0.5×R)`，失败再试 `1.0×R`，仍无 → `NO_NETWORK_NEAR_START`。与入口吸附点不同点时寻路 → `access` 段（去程 + 回程）；失败 → 直线连接（kind `connector`）并计 warning。
    10. 指标：`L` = 环折线；`chamfer = chamfer(resample_closed(L, 25), resample_closed(P, 25))`；`similarity = clamp(1 − chamfer / (similarity_scale_ratio × R), 0, 1)`（`shape_similarity` 同一公式，归一化半径 1）；`fit_ratio` = 轮廓采样点中距可行走折线 ≤ `fit_tolerance_ratio × R` 的比例（贴合率，直线连接不算走到）；`detour_ratio = 环长 / 轮廓周长`；`connector_ratio = connector 长 / 环长`；`score = similarity − 0.5·max(0, detour_ratio − 1.3) − 0.6·connector_ratio − 0.05·dropped/total − size_preference·|1 − s| − 0.05·(平移距离/R) − 0.5·(1 − fit_ratio)`。
    11. 质量验收：仅当 `similarity ≥ min_similarity` 且 `fit_ratio ≥ min_fit_ratio` 且 `connector_ratio ≤ max_connector_ratio` 且 `detour_ratio ≤ max_detour` 的候选可成为结果，取 score 最大者（平局取先出现者）。无可行放置 → `FIT_FAILED`（"所选位置附近大片区域没有可通行的路网…"）；有可行放置但全部不达标 → `LOW_QUALITY`（"附近路网太稀疏…"）。**不静默返回低于阈值的路线。**
    8. 段 kind：途经边全为 `source == "track"` → `track`，否则 `road`；`labels` = 途经边 `name or highway` 去重保序（≤ 6）；`climb` = 任一边 `climb`，`climb_notes` = `SAC {sac_scale}` / `via ferrata` 去重。
  - warnings（中文、面向用户）：跳过的锚点数、直线连接处数（含“不可直接通行”）、接驳直线连接、`detour_ratio > 1.6` 时的“路网较稀疏，绕行较多”。
- `gcj02.py`：`wgs84_to_gcj02`、`gcj02_to_wgs84`（迭代反算，往返误差 < 1e-6°）、`out_of_china`；中国境外原样返回。

**验证：** 网格路网上的爱心：`similarity ≥ 0.6`（收紧后的公式）、环闭合（首尾同点，误差 < 1e-6）、`connector_km == 0`、确定性（两次结果逐字段相等）；`edge` 模式首锚点在起点；稀疏路网（两个互不连通的方格）→ 出现 `connector` 段 + warning 且 `has_climb`/段 kind 正确；含 SAC T4 边时优先绕开、无法绕开时 `has_climb=True` 且 `climb_segments` 正确；空图/起点无路网 → 对应错误码；无路网覆盖 / 质量不达标 → `FIT_FAILED` / `LOW_QUALITY`（不静默返回）；50×50 网格（2500 节点）冒烟不断言时间。

- [ ] **Step 1: 失败测试 → Step 2-4: 红→实现→绿 → Step 5: 全量 pytest/ruff/mypy**（不提交，由协调者统一提交）

### Task 2B: 路网数据源（Overpass + 缓存 + 库内轨迹）

**Files:**
- Modify: `backend/app/core/config.py`（`overpass_urls`、`overpass_user_agent`、`overpass_contact`、`overpass_trust_env: bool = False`、`roadnet_cache_dir: str = "./cache/roadnet"`）、`backend/.env.example`（占位说明）
- Create: `backend/app/assistant/roadnet/__init__.py`、`overpass.py`、`builder.py`、`service.py`
- Create: `backend/tests/test_roadnet_overpass.py`、`tests/test_roadnet_builder.py`、`tests/test_roadnet_service.py`
- Create: `backend/scripts/fetch_roadnet.py`（CLI：`--lat --lon --radius` 抓取并打印统计，供真实数据核验）
- Modify: `backend/.gitignore`（`cache/roadnet/`）

**Interfaces:**

- `RawWay(source: str, source_id: str, highway: str, name, sac_scale, via_ferrata, points: tuple[(lat, lon)], id: int)`（OSM：`source="osm"`，`id` = way id）
- `build_query(s, w, n, e) -> str`：`[out:json][timeout:60];way[highway][highway!~"^(motorway|trunk|motorway_link|trunk_link|construction|proposed|raceway|bus_guideway|escape)$"](S,W,N,E);out geom tags;`（bbox 为服务端按固定精度格式化的浮点）
- `parse_response(data: dict) -> list[RawWay]`：纯函数；丢弃 < 2 点、`foot ∈ {no, private, use_sidepath}` 的 way；按 id 升序
- `OverpassClient(base_urls, user_agent, *, transport=None, backoff_s=(1.0, 2.0, 4.0), timeout_s=90.0).fetch_ways(bbox) -> list[RawWay]`
  - 每次请求前 `assert_safe_external_url(url)`；POST 表单 `data=<query>`，UA = `{user_agent} (contact: {contact})`（Overpass 要求可识别 UA，通用 UA 被 406 拒绝）
  - 200 且无错误性 `remark` → 解析返回；429/502/503/504/超时/网络错误/`remark` 含 error|memory|timed out → 换下一个镜像；一轮全败 → 退避后重试；全部用尽 → `RoadNetUnavailable`（带各镜像状态摘要）。400 → 立即抛 `RoadNetUnavailable`（查询本身有误）
  - `httpx.AsyncClient(transport=..., timeout=timeout_s, trust_env=..., headers=UA)`；响应体 > 64 MiB 视为失败
- `build_graph(ways: list[RawWay]) -> NetworkGraph`：节点键 `(lat, lon)`（OSM 共享节点坐标完全相同，即天然相交）；way 按 `(source, id)` 升序、点按序，节点 id 首次出现时递增分配；相邻点对成边，`length_m = haversine_m`；同 way 的重复无向边去重；`a == b` 跳过。确定性。
- `async load_network(session, lat, lon, radius_m) -> NetworkGraph`：
  - bbox：以 (lat, lon) 为中心、半径 `radius_m × 1.25` 的外接矩形，各边向外量化到 0.002°（约 220 m）——附近请求共享缓存键
  - 缓存（只缓存 OSM ways）：进程内 LRU（≤ 32 项，TTL 7 天）→ 磁盘 JSON（`{roadnet_cache_dir}/{sha256(key)[:16]}.json`，含 `version=1`、`fetched_at`；原子写；读坏/版本不符视为未命中）→ Overpass
  - 库内轨迹并入：`published` 且 `track_points` 非空的路线（ORM `select` + 绑定参数），在 Python 侧按 bbox 过滤 → 转成 `RawWay(source="track", source_id=str(route.id), highway="track_db", name=route.name, id=0)`，与 OSM ways 一起 `build_graph`（轨迹点与路网节点坐标重合处自然连通）。库内轨迹没有 OSM 标签：路线 `warning`/`terrain` 文本含“攀岩|攀爬|手脚并用”时该轨迹 `via_ferrata=True`，作为攀爬线索交给 fit 层标注。

**验证：** 解析/建图纯函数性质（共享节点合并、去重、确定性、坐标不相交不连通）；`httpx.MockTransport` 脚本化：成功、429→换镜像成功、全败→`RoadNetUnavailable`、内网地址（如 `http://10.0.0.1/`）在**发请求前**被拒（transport 未被调用）；缓存命中不打 transport；磁盘缓存 tmp_path 往返；库内轨迹并入（已发布且有坐标 → `source="track"` 边；未发布/无坐标不入）。

- [ ] **Step 1: 失败测试 → Step 2-4: 红→实现→绿 → Step 5: 全量 pytest/ruff/mypy**（不提交）

### Task 3: 真实路网验证 + 调参

- 本机环境事实：Clash 为 TUN + fake-IP 模式，**所有域名解析为 198.18.0.0/15 保留地址**（含 `api.weixin.qq.com`、`open.bigmodel.cn`），`assert_safe_external_url` 会在发请求前拒绝全部外联域名。该防护是 Mimosa 验收条件，**不放宽**；生产服务器无此问题。本地验证改用离线样本：用独立开发工具直连抓取三份 Overpass 数据并按缓存键预置进 `backend/cache/roadnet/`（gitignored），产品代码路径照常经过防护与缓存。
  - `531a9fb839bf6816` 深圳湾公园 (22.5185, 113.9585)、`36a10a39e6ff1198` 深圳福田 (22.5455, 114.058)、`27e1dc144bf6dd45` 杭州西湖 (30.2455, 120.1455)；`load_network(..., radius_m=1280)` 命中这些键
  - 实测 Overpass：2.6–3.6 km 范围 20–46 s；主站常满载（502）、mail.ru 偶发 504/SSL 中断 → 90 s 超时 + 镜像轮询 + 退避 + 缓存是必要的
- `backend/scripts/demo_shapefit.py --lat --lon --shape --radius`：抓取（走缓存）→ 拟合 → 写 JSON + SVG（轮廓虚线 vs 拟合路线，底图路网淡灰）
- 多地点抽验（城市街区/公园/水面），按"相似度中等即可"定阈值与默认参数
- 最终默认参数下的真实路网验证结果（全部沿路网可走、无直线连接、无攀爬段；`R` 为实际放置半径）：

  | 位置（首选 600 m） | 爱心 | 圆形 | 八字 | 五角星 |
  |---|---|---|---|---|
  | 深圳福田 CBD（大街区，最难的粗粒度路网） | R 798，贴合率 1.00，8.3 km | 0.94，9.5 km | 1.00，11.1 km | R 600，0.96，7.1 km |
  | 深圳莲花山公园（步道细密） | R 600，0.99，6.4 km | 0.98，6.9 km | 0.89，6.8 km | R 798，0.95，9.0 km |
  | 杭州西湖（起点在湖心 → 自动平移 1.15 km 到东岸） | 0.92，6.3 km | LOW_QUALITY | 0.81，8.3 km | 0.82，6.6 km |
  | 深圳湾（起点在湾面） | LOW_QUALITY | LOW_QUALITY | LOW_QUALITY | LOW_QUALITY |

- 调参过程中确认的结论：① 锚点需按最大间距加密（DP 在直边上只留端点）；② 相邻锚点间"接受与否只看几何长度"，按代价设上限会误杀弯曲步道；③ 无路处一律丢锚点而不是连直线（路线始终可走）；④ 路网太粗时引擎偏向略大的尺寸（贴合更好），默认 600 m 下多数落在 600–800 m，环线 6–11 km；⑤ 贴合率 `fit_ratio` 比平均相似度更能反映"整条边没画到"
- [ ] Commit `feat: shape route fitting engine and road network source` + push

### Task 4: 对话流程 + 迁移 0016 + API

- `clarify.py`：`detect_intent` 新增 `creative`（形状关键词且非 info）；`next_clarification` 对 creative 先问 `origin` 槽；澄清链进行中裸回答不打断
- `ChatIn` 新增 `location: {lat, lon, coords: "wgs84"|"gcj02", name?} | None`；`ClarifyState.slots` 记 `shape`/`origin`
- `creative_service.py`：`find_shape_routes(session, shape, origin=None, radius_km=50)`（几何相似度 ≥ 0.75 ∪ 名称严格匹配）→ `generate(session, user, shape, origin, radius_km)`（`load_network` → `fit_shape_by_name` → 落库）
- 迁移 0016 `creative_routes(id, user_id FK CASCADE, shape, origin_lat, origin_lon, radius_m, similarity, total_km, connector_km, has_climb, warnings JSON, result JSON, created_at)`
- `POST /assistant/creative`、`GET /assistant/creative/{id}`（鉴权 + 归属）
- `orchestrator.py`：creative 流 → 第一级 `cards` / 为空则再问位置；第二级 `cards`；第三级 SSE `creative` 事件 `{…, coords: "gcj02", outline, segments}` + 服务端组织的摘要文案；`record_usage(model="shapefit", …)`
- [ ] Commit `feat: creative route dialog flow and api`

### Task 5: 前端（miniapp，走子代理）

- chat：`clarify` 的位置选项为动作 chip（`Taro.getLocation` / `Taro.chooseLocation` → 带 `location` 发送）；`creative` 卡片：Map（轮廓虚线 + 分段着色折线 + 攀爬标记 + 起点）+ 指标 + warnings；详情页 `pages/creative`
- [ ] Commit `feat(miniapp): creative route map card and detail page`

### Task 6: 质量门 + 收尾

- [ ] 后端 pytest/ruff/mypy + 前端四门禁 + openapi 重导出；截图；台账 + defer 票（高德途经规划适配器、自定义轮廓来源、OSM 国内覆盖/合规、Overpass 自建）
- [ ] Commit `chore: m9 gates`

## Self-Review 记录

- 第一/二级今天必然为空：是数据问题不是逻辑问题；话术要引导到第三级（“没有现成的，要不要指定位置我来规划”）
- 旋转 × 缩放搜索是拟合质量的关键；质量只在真实路网上可验，Task 3 用真实数据定阈值
- 路网缓存只缓存 OSM ways，库内轨迹每次并入（随上传增长）
- Overpass 公共实例不稳（本机实测主站满载/镜像不通），默认镜像顺序取本机实测可用的 mail.ru 在前；生产应自建（defer）

## 追加：轨迹导出 / 导入（GPX / KML / KMZ，2026-12-03）

导入两步路、手表、Google Earth 等工具用；后端下载接口 + 上传接口 + 小程序两个页面的导出入口。

- 纯函数：`app/domains/sports/gpx_export.py`（`build_gpx` / `attachment_headers` / `segment_from_track_points` / `clean_points`）、`app/domains/sports/track_format.py`（格式探测 `detect_track_format`、KML/KMZ 解析、`build_kml` / `build_kmz`、导出分发 `build_track_file` + `TRACK_FORMATS`）。坐标一律 WGS-84（不用 GCJ-02 展示值）；点清洗口径统一：位置非法才丢点，海拔非法置空
- **下载**：`GET /assistant/creative/{id}/{gpx|kml|kmz}`（仅本人，他人与不存在一律 404）、`GET /routes/{id}/{gpx|kml|kmz}`（可见性与详情一致，按 id 看得到即可导出）
  - 形状路线按真实步行顺序输出 接驳去程 → 环线各段 → 接驳回程（展示载荷里接驳是去程+回程合写并排在环线之前，只为画图）；文件名 `{形状}路线.{格式}`，描述里带相似度/贴合率/里程与全部告警（直线连接不可通行、攀爬）。真实路网验证：福田 CBD 爱心 18 段，段间首尾相接、起终点重合，文件内 9.223 km vs 落库 9.213 km
  - 路线库：**已发布**且原始文件就是所请求的格式时，原样返回上传的那份（`POST /tracks` 落盘的 `tracks/{uuid}.{gpx|kml|kmz}`）；草稿不外发原始文件（可能带作者/时间戳等元数据，而按 id 访问是公开的），与"格式不同 / 文件丢失 / 损坏"一样回退到库内简化点 `track_points`（`POST /routes/{id}/track` 只落简化点不落文件）；都没有可用点 → 404「该路线没有可导出的轨迹」
  - KML 2.2：一个 Placemark，1 段 `<LineString>`、多段 `<MultiGeometry>`；坐标 `lon,lat[,ele]`（经度在前）；KMZ = 仅含 `doc.kml` 的 zip。媒体类型 `application/gpx+xml` / `application/vnd.google-earth.kml+xml` / `application/vnd.google-earth.kmz`；`Content-Disposition: attachment; filename="<ASCII 兜底>.{ext}"; filename*=UTF-8''<百分号编码>`
- **上传**：`POST /tracks`（multipart）与 `POST /routes/{id}/track`（请求体）都接受 GPX / KML / KMZ。后缀只做准入（`.txt` 等 → 422），解析按内容识别格式（后缀写错也能传）；`POST /tracks` 原样落盘上传的文件（`track_store.save_track(content, ext)`），统计与简化点入库逻辑三种格式共用
  - KML 解析：按文档顺序收集 LineString / LinearRing（Polygon 只取外环）/ gx:Track 的坐标，Point（地标点）不算轨迹；按 BOM / XML 声明解码（中文工具常见声明 GB2312 实为 GBK → 升级 GB18030）
  - 安全口径：解析前限大小（KML ≤16MB）并按文本字面量拒绝 DOCTYPE / ENTITY（没有 DTD 就没有实体可展开，外部实体也无从引入）；KMZ 只读 `.kml` 成员且不落盘，成员数 ≤50、单成员 ≤32MB、总解压 ≤64MB（zip 头声明的解压大小可伪造，按实际读取量卡），加密 / 损坏成员 → 422
- 小程序入口（`miniapp/src/api/track-export.ts` + 形状轨迹详情页底部操作条「导出轨迹」+ 路线详情页「轨迹」tab 有轨迹时的同名按钮）：点按钮先弹 `showActionSheet` 选格式（GPX · 两步路 / 手表 / 运动 App、KML · Google Earth 等、KMZ · 压缩的 KML），取消不导出。不走 `request()`（返回文件），但沿用同一套约定——`assertApiOrigin` 同源校验、带 Authorization、401 走 `refreshAuth()` 单飞刷新后重试一次（重试带新 token）、非 2xx 归一化 `ApiError`。文件名由页面按路线名本地生成（`trackFileName`，响应头跨域不可读不依赖它）
  - weapp：`Taro.downloadFile` → 临时文件 → `Taro.shareFileMessage` 发送到微信聊天（小程序不能把文件存进手机公共目录，发到「文件传输助手」再在电脑 / 其他 App 打开是唯一通用出口；基础库 ≥ 2.16.1，过低时 `canIUse` 先于下载失败；**公众平台需把 API 域名加入 downloadFile 合法域名**）。用户取消发送不算错误。按钮下方一行去向说明
  - H5：`fetch` + Authorization → Blob → `<a download>` 触发浏览器下载（KMZ 是二进制，不经过文本解码）
  - 提示口径在 `exportTrackWithFeedback`：成功 toast（「已发送到聊天」/「已开始下载」），失败 `showModal` 展示完整文案；busy 态由按钮自维护「正在导出…」，不用遮罩式 loading（weapp 下载后紧接着弹系统选人界面，遮罩会盖在上面）。H5 的格式选择面板是 Taro 默认的浅色样式（内联样式，未做深色覆盖）
- 未做：小程序里的上传入口（weapp 只能从聊天记录选文件，需单独设计）
