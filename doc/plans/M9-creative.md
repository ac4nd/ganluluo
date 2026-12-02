# M9-creative · 创意轨迹生成（形状组合路线）实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Steps use checkbox syntax.

**Goal:** 用户提出形状需求（"走一条爱心轨迹"）→ 智能体从现有路线库的**真实轨迹点**中选取轨迹段，经相似变换（旋转/缩放/平移）拼接成满足目标形状的组合路线；真实段不足的边用合成衔接段补齐并明确标注。落库 creative_routes，chat 流内 creative 事件展示，前端画分段轨迹图。

**Architecture:** 形状库 = 参数化数学曲线采样（爱心/圆环/8 字/五角星/矩形）；拼接引擎 = 形状归一化点列切边 → 每条边在轨迹池（routes.track_points 非空的路线）中匹配方向/长度最相近的连续子轨迹 → 相似变换对齐边端点 → 拼接；真实段不足的边生成直线插值段（kind=synthetic 诚实标注）。纯函数核心（无 IO），几何正确性靠单测锁定。

**Tech Stack:** 无新依赖（数学用 math/标准库）。

## Global Constraints

- 后端 239 基线不回退；前端 tsc/vitest 30/双构建绿；既有断言零改动
- 几何核心纯函数：同输入逐字节同输出（确定性）；所有公式有单测
- 合成段必须诚实标注 synthetic——不冒充真实轨迹
- 提交前缀白名单；miniapp 提交走子代理

---

### Task 1: 形状库 + 拼接引擎（纯函数核心）

**Files:**
- Create: `backend/app/assistant/shapes.py`（形状参数化库）
- Create: `backend/app/assistant/creative.py`（拼接引擎）
- Create: `backend/tests/test_creative_engine.py`

**Interfaces:**
- `shapes.py`：
  - `SHAPE_KEYWORDS: dict[str, str]`（爱心/心形→heart、圆形/环→circle、八字/8字→eight、五角星→star、矩形/方形→rect）
  - `build_shape(name: str, points_per_shape: int = 24) -> list[tuple[float, float]]`：归一化点列（[-1,1] 空间，闭合：首尾相同）；heart 用参数方程 (16sin³t, 13cost−5cos2t−2cos3t−cos4t)（y 翻转适配地图纬度向上），circle 正 N 边逼近，eight 利萨茹 (sin t, sin 2t)，star 五角星内外半径交替，rect 四角
  - `shape_edges(pts) -> list[tuple[pt, pt, float]]`：相邻点切边（含闭合边），返回 (起点, 终点, 边长)
- `creative.py`：
  - `build_creative_route(shape: str, track_pool: list[TrackPts], origin: tuple[float,float], scale_km: float) -> CreativeRoute`：
    - TrackPts = dataclass(route_id, route_name, points: list[{lat,lon}])
    - 边 → 段匹配：对每条边（目标向量 v：dx,dy 与长度 L），在轨迹池扫描每条路线的相邻位移向量序列，找**连续子序列**其合成位移与 v 夹角 <45° 且子序列长度比例 0.5-2.0×L，取夹角最小者（贪心：每边独立选，不回收已用路线——MVP）
    - 相似变换 `_transform(src_pts, dst_a, dst_b)`：缩放 s=L_dst/L_src、旋转 θ=angle(dst_vec)−angle(src_vec)、平移对齐 dst_a；输出变换后点列
    - 无匹配边 → 合成段：两点线性插值（kind=synthetic，n=8 采样）
    - 输出 `CreativeRoute` dataclass：`segments: list[Segment(kind, route_id|None, route_name|None, points, km)]`、`total_km`（haversine 累加）、`coverage`（真实段 km 占比）
- 拼接质量单测（核心）：爱心 24 边在 3 条合成测试轨迹池下 → 全边匹配真实段；变换后段首尾 = 边端点（误差 < 1e-6）；coverage ∈ [0,1]；synthetic 段正确标注；确定性（两次生成同结果）

- [ ] **Step 1: 失败测试**（形状点列性质：24 点闭合/取值范围；变换精度；拼接端点衔接）→ **Step 2-4: 红→实现→绿** → **Step 5: Commit** `feat: shape library and creative route stitching engine`

---

### Task 2: 迁移 + API + chat 集成 + 前端

**Files:**
- Create: `backend/alembic/versions/0016_creative_routes.py`
- Modify: `backend/app/models/creative.py`（新）+ `models/__init__.py`
- Create: `backend/app/assistant/creative_router.py`
- Modify: `backend/app/assistant/clarify.py`（SHAPE_KEYWORDS 槽位抽取）
- Modify: `backend/app/assistant/orchestrator.py`（shape 意图 → 生成 creative 事件）
- Modify: `backend/app/main.py`（挂 creative_router）
- Create: `backend/tests/test_creative_api.py`
- Modify: `miniapp/src/api/assistant.ts`（creativeCreate/creativeGet）
- Modify: `miniapp/src/pages/chat/index.tsx` + scss（creative 事件：分段轨迹 SVG 图 + 来源路线 chips）
- Modify: `miniapp/src/pages/creative/index.tsx`（新详情页：大图轨迹 + 分段列表）

**Interfaces:**
- 迁移 0016：`creative_routes(id PK auto, user_id FK users CASCADE index, shape VARCHAR(16), segments JSON NOT NULL, total_km FLOAT NOT NULL, coverage FLOAT NOT NULL, created_at server_default now())`
- `POST /assistant/creative`（鉴权）body `{shape: str, origin_lat?: float, origin_lng?: float, scale_km?: float}`：
  - 轨迹池 = `routes where track_points is not null and status='published'`（当前 2 条；随用户上传增长）
  - origin 缺省 = 轨迹池各路线 start 均值；scale_km 缺省 = 8
  - 生成 → 落库 → 201 `{id, shape, total_km, coverage, segments: [{kind, route_id?, route_name?, km}]}`（segments 详情含点列存库，响应只回摘要）
- `GET /assistant/creative/{id}`（鉴权+归属）→ 完整含点列（前端画图）
- chat 集成：消息含 shape 关键词且 plan/info 意图 → orchestrator 调引擎 → SSE `creative` 事件 `{shape, total_km, coverage, segments}` + 保存提示（复用 quota 管线，计次）
- 前端：creative 事件气泡内画分段 SVG（各段 kind 分色：真实=accent、合成=虚线灰）+ 来源路线 chips（点击跳 route-detail）；新页面大图展示
- [ ] Commit `feat: creative route api and chat integration` / `feat(miniapp): creative route display`

---

### Task 3: 质量门 + 收尾

- [ ] 后端 pytest/ruff/mypy + 前端四门禁 + openapi 重导出
- [ ] H5 截图（chat 创意轨迹气泡/详情页）存 `.superpowers/sdd/shots-m9/`
- [ ] 台账 + defer 票：轨迹池扩充（用户上传 GPX 增长真实段占比）、更多形状（字母/自定义点列）、地图底图渲染
- [ ] Commit `chore: m9 gates`

---

## Self-Review 记录

- 轨迹池现状仅 2 条有 track_points——MVP 真实段覆盖率低是数据问题非算法问题；合成段诚实标注 + defer 票（用户上传 GPX 后自然提升）。脚本 `scripts/seed_demo_tracks.py` 顺带为种子线补几条参数化 GPX 演示轨迹（标注 demo）可选做，不强制
- 贪心匹配（每边独立选段）可能重复用同一路线——MVP 可接受，报告记录；去重留票
- shape 关键词与既有 clarify 槽位解耦：shape 不是槽位而是**意图触发器**（命中即走创意生成流，绕过普通澄清）
- weapp 端 SVG 轨迹图与既有缺口同票（canvas 适配 defer）
