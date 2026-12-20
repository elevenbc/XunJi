# 寻迹 (XunJi) — 知识图谱驱动的可核验国内 AI 旅行工作台

寻迹把国内单城、多城与**省域大环线**旅行的攻略、地图、空间纠偏和行程编辑放在一个分栏工作台里。输入城市或省份、总天数、偏好与核心备注后，系统先结合攻略与真实车程拆分每日片区与过夜城镇，再按落脚点召回真实景点、酒店与餐饮；生成后支持逐站查看来源出处、自动定位纠偏、检查开放时间与通勤，既可全手动自由增删改景点/住宿/餐饮，也可锁定必去景点让 AI Copilot 提出可回滚的调整建议。

例如，**新疆 9 天冬季自驾环线**支持直接选择「省域环线 · 新疆」，在备注中写明乌鲁木齐机场起止、喀纳斯与赛里木湖双重点及滑雪需求：寻迹会自动结合攻略与高德真实车程拆出每日途经城市、子景点与过夜城镇，保护自驾环线不被跨日聚类打乱，并在生成和单日检查时自动纠偏跨区同名错位景点（如把错标到南疆的神仙湾自动拉回喀纳斯片区）。

## 核心能力与规划链路

- **三态目的地模式**：支持 `单城市`、`多城市` 与 `省域环线`（如新疆、云南、川西、青海、西藏、海南等 1~30 天），自动识别起终点枢纽、核心双重点、活动主题、季节与否定约束。
- **可控攻略知识库**：支持人工筛选小红书搜索预览后再入库，也支持导入个人攻略文本/链接，沉淀景点、来源出处、时长、预约提示与顺路关系；内置「一键扫码更新」与「剪贴板智能导入」小红书 Cookie。
- **两段式攻略与车程驱动规划（方案 A+）**：
  1. 先查攻略/知识库与关键枢纽真实高德车程，生成每日 `RouteSkeleton`（含途经城市、游览片区、过夜地、起止锚点与路线取舍 `tradeoffs`）；
  2. 按过夜城镇与片区并发召回子景点、真实酒店、分时段餐饮与多城天气（内置高德 QPS 节流与 `10021` 退避重试，经 POI 角色硬过滤剔除商场/楼栋/停车场），统一注册进 `CandidateRegistry`；
  3. 使用模块化领域提示词生成精简 `PlanDraft` 并由程序确定性组装 `TripPlan` 与真实出处，再经 `PlanViolation` 规则检查、条件局部补丁 Critic 与 `geo_verify` 空间异常定位自动纠偏。
- **分栏工作台与全手动编辑**：每日时间轴、高德 2.0 路线地图（支持单日有始有终路线与全程总览串联）与语义知识图谱三向联动；支持**手动添加景点、编辑/一键纠偏定位、更换酒店、增删改餐饮**，即时刷新地图/图谱/预算，完整支持 Undo/Redo、版本回滚、Markdown 导出与受控 Diff 预览的 AI Copilot。

```mermaid
flowchart TD
  REQ["TripRequest · 单城 / 多城 / 省域环线"] --> INT["① PlanningBrief 意图与季节拆解"]
  INT --> COL["② 攻略知识库 / 小红书 / GraphRAG + 关键车程核验"]
  COL --> SK["③ LLM #1 攻略与车程驱动 RouteSkeleton"]
  SK --> GR["④ 过夜地酒店 / 分时段餐饮 / 子景点精准召回 + POI 角色过滤"]
  GR --> REG["统一 CandidateRegistry (短 ID 注册与跨区证据绑定)"]
  REG --> DR["⑤ LLM #2 模块化领域 Prompt → 精简 PlanDraft"]
  DR --> ASM["⑥ 确定性组装 TripPlan + 业务检查 / 条件局部 Critic"]
  ASM --> GEO["⑦ geo_verify 空间定位异常检测与自动纠偏"]
  GEO --> OPT["⑧ 受约束路线优化 (城市跨日聚类 / 自驾环线锁锚点)"]
  OPT --> VERIFY["⑨ 真实接驳、营业时间与每日负荷核验"]
  VERIFY --> REVIEW["⑩ Supervisor 有限补查、局部修复与复核"]
  REVIEW -->|默认单路线| DB["FastAPI / SQLite WAL 行程与修订版本"]
  REVIEW -->|开启比较| ALT["LangGraph 复用证据，生成并核验备选"]
  ALT -->|没有合适备选| DB
  ALT -->|两条可选| PAUSE["保存检查点，等待选择"]
  PAUSE -->|确认后写入一份| DB
  DB <--> UI["Vue 3 / Pinia / Tailwind CSS v4 分栏工作台"]
  UI <--> EDIT["手动加点 / 纠偏定位 / 换酒店 / 改餐饮 / Undo-Redo"]
  UI --> COP["Copilot 受控动作 → Diff 预览 → 确认应用"]
```

规划编排由 [pipeline.py](backend/app/planner/pipeline.py)、[intent.py](backend/app/planner/intent.py)、[skeleton.py](backend/app/planner/skeleton.py)、[grounded.py](backend/app/planner/grounded.py)、[assembler.py](backend/app/planner/assembler.py)、[critic.py](backend/app/planner/critic.py) 与 [geo_verify.py](backend/app/planner/geo_verify.py) 协作完成；[route_optimizer.py](backend/app/planner/route_optimizer.py) 区分城市聚类与自驾环线保护，[trip.py](backend/app/api/routes/trip.py) 与 [domestic_trip_service.py](backend/app/services/domestic_trip_service.py) 提供可行性与单日检查。前端使用 Vue 3、Pinia、Tailwind CSS v4、高德 JS API 2.0、ECharts 和 Lucide。更多设计取舍见 [项目架构与面试手册](寻迹_XunJi_项目架构与面试手册.md)。

### 规划核验与修复

在「行程设置 → 时间与休息偏好」中可设每餐预留、每日总时长及自驾休息和驾驶上限。首站抵达时间与建议出发时间分开显示。信息不足会保留待核实提示。主控按需调度 Research、Route、Schedule 和 Critic，核验后尝试局部调序或换日，最多两轮。涉及锁定景点或首站时间的调整可以在工作台点击「查看修复建议」，确认后应用到草稿，支持撤销。详见[架构与验收说明](docs/planning-architecture.md)。

### 路线比较与恢复

首页勾选「比较两条路线」，系统会共用攻略、天气和地图查询缓存，再尝试一条降低单日负荷的路线。比较会增加模型调用和等待时间，默认关闭。生成时可以查看各专家的进度，完成后在时间轴展开「生成记录」查看分阶段耗时、补查和修复次数。

两条路线均可供选择时，可比较每天的景点、过夜地、最忙一天的时长、估算费用和风险，再确认一条存入最近行程。点击「稍后再选」后，可用同一浏览器的「待继续的路线比较」恢复。没有合适的备选时自动保留综合安排。服务重启后可恢复已进入等待选择的任务，生成中的任务仍按原策略处理。

升级时重新安装 `backend/requirements.txt` 中的依赖。部署时请持久化整个 `backend/data` 目录。自定义 `APP_DB_PATH` 时，检查点数据库与主库同目录，默认文件名为 `app.routes.db`。

### 行程依据与修改影响

- 展开景点的「推荐依据与出处」，查看行程重点匹配、地点资料、已记录的调整和当前核验结果。可直接定位地图，或重新核对当天的开放时间与交通。
- 图谱和时间轴分别统计确认冲突、待核实项以及建议与说明。普通估算说明不会增加冲突数。
- 调整景点、时间或住宿后，时间轴顶部会显示已保存版本与草稿的差异。更换酒店时会同时检查当晚与次日接驳。点击「复核受影响日期」批量复核，结果可撤销，点击「保存修改」才会写入新版本。
- 「行程语义图谱」默认按日期显示全程总览。点击日期、景点或依据卡里的「查看关系」，可追踪相邻路段、跨日接驳和已执行的调整。原有力导向图保留在「完整图谱」。
- 「路线比较与决策回顾」可查生成时的两条路线、六项指标及最终选择，支持按版本只读回看，不影响当前编辑。需要把旧版本放入草稿时，仍使用工具栏的「历史版本」。详见[行程解释与影响预览](docs/itinerary-explanations.md)。

## 快速开始

本地开发使用 Python 3.11 和 Node.js 20（建议 20.19+）。以下 PowerShell 命令从仓库根目录执行。已有配置文件时保留原文件。

### 本地后端

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm install
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

编辑 `backend/.env`，然后在同一终端启动服务。这里的 npm 依赖用于可选的小红书签名。

| 配置 | 填写方式 |
| --- | --- |
| `LLM_PROVIDER=openai` | 填写 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL_ID`，支持 OpenAI 兼容接口 |
| `LLM_PROVIDER=anthropic` | 填写 `ANTHROPIC_API_KEY`、`ANTHROPIC_BASE_URL`、`ANTHROPIC_MODEL`。两种提供商选一，模型名按账户权限调整 |
| `VITE_AMAP_WEB_KEY` | 高德 Web 服务 Key，仅放在后端或 Compose 根配置，用于 POI、天气和路径请求（可选 `AMAP_MIN_INTERVAL_SEC=0.34` 控制 QPS 节流） |
| `XHS_COOKIE` | 可留空。仅使用有权访问的内容，亦可直接到知识库导入攻略 |
| `ENABLE_USER_MEMORY` | 默认关闭。开启后可用 `MEMORY_USE_SQLITE=true` 持久化记忆 |

```powershell
.\.venv\Scripts\python.exe -X utf8 -m uvicorn app.api.main:app --reload --port 8000
```

检查 [健康状态](http://127.0.0.1:8000/health) 或打开 [API 文档](http://127.0.0.1:8000/docs)。

### 本地前端

另开终端，进入前端目录。

```powershell
cd frontend
npm ci
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

在 `frontend/.env` 填写高德 Web 端的 `VITE_AMAP_WEB_JS_KEY` 与 `VITE_AMAP_SECURITY_JS_CODE`。浏览器能看到构建时注入的值，请限制可用域名，不要在前端存放服务端密钥或 Cookie。保留空的 `VITE_API_BASE_URL`，运行 `npm run dev`，访问 [工作台](http://localhost:5173)。Vite 将 `/api` 代理到 8000 端口。

### 更新小红书 Cookie（可选）

在「工作台设置 → 小红书配置」中选择一种方式。

- **一键扫码更新** 会在运行后端的电脑上打开已安装的 Edge 或 Chrome，无需下载 Chromium。已有登录有效时会自动更新。否则请在窗口中自行扫码并完成页面要求的验证。关闭设置或登录窗口可取消等待。
- **剪贴板智能导入** 适用于没有桌面浏览器的后端。复制 Cookie、请求头、Copy as cURL 命令或 Cookie-Editor JSON 后点击导入。如果浏览器无法读取剪贴板，可手动粘贴。导入会将原文发送到当前后端，请仅使用可信后端。识别到完整字段后会先保存再验证。

独立浏览器资料保存在 `backend/data/xhs_browser_profile/`，运行配置写入 `backend/runtime_settings.json`。两者都可能包含登录凭据，请勿分享或提交。

### Docker Compose

在仓库根目录执行以下步骤。Compose 只需根目录配置，填写以上模型和高德参数。

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
# 填好根目录 .env 后执行
docker compose up -d --build
docker compose ps
```

打开 [寻迹](http://localhost:7860) 或 [健康检查](http://localhost:7860/health)。前端由同一服务托管，修改浏览器地图配置后需重新构建。命名卷 `xunji_data` 挂载到 `/app/backend/data`，行程数据库为该目录下的 `app.db`。旧部署迁移前请备份原卷，新卷不会自动继承旧数据。

设置页保存的 `backend/runtime_settings.json` 会覆盖对应环境变量，且位于数据卷之外。长期配置请使用环境变量。建议仅在可信环境使用，公开部署前需对设置和数据接口增加访问控制。

## 质量与复现

**324 项自动化测试**覆盖后端 **252 项 unittest**（含时间轴、跨会话恢复、并发确认、决策记录与批量复核）和前端 **72 项 Vitest**（含路线比较、只读历史、局部关系、跨日影响、过期响应保护和地图图谱联动）。[图谱浏览器对照与长行程测试](docs/itinerary-explanations.md#p12-浏览器对照与长行程测试)和下表离线评测单列，不重复计入测试总数。

### 15 场景离线评测基准表

**15/15 场景通过**。评测使用固定模型响应、模拟地图与隔离知识库，耗时随机器变化，不代表在线模型延迟。表中距离比较保留原路线优化阶段的统计口径。北京周一闭馆另查自动换日效果，苏州分段开放另查提前抵达的预览与原时间保护。

| 指标 | 结果 | 判定范围 |
| --- | ---: | --- |
| 解析后 JSON 有效 | 100.0% | 15/15，TripPlan 序列化再解析后相等 |
| 来源可追溯 | 100.0% | 15/15，逐站比对来源 URL 和坐标 |
| 预期冲突检出 | 100.0% | 闭馆、长途转场、游览时间不足 |
| 雨天 GraphRAG 室内召回 | 100.0% | 雨天室内优先；冬季滑雪不被降权 |
| 起终点满足 / 重点落实或解释 | 100.0% | 4/4 多阶段场景全部满足 |
| 垃圾景点 / 无理由重复 | 0.0% | 0/81，商场/楼栋/重复景点拦截 |
| Critic 局部补丁修复成功 | 100.0% | 1/1，跨日重复自动替换且无回归 |

| 场景 | 结果 | 优化前 km | 优化后 km | 降幅 |
| --- | --- | ---: | ---: | ---: |
| 北京历史文化与周一闭馆 | 通过 | 5.53 | 5.53 | 0.0% |
| 西安唐文化与顺路组合 | 通过 | 20.29 | 3.15 | 84.5% |
| 成都亲子雨天室内召回 | 通过 | 4.25 | 4.25 | 0.0% |
| 上海密集周末 | 通过 | 23.60 | 7.07 | 70.1% |
| 杭州西湖与西溪跨日聚类 | 通过 | 15.80 | 2.00 | 87.3% |
| 北京至西安城际预算 | 通过 | 13.30 | 11.24 | 15.5% |
| 南京古迹来源校验 | 通过 | 9.83 | 6.28 | 36.2% |
| 重庆长途通勤告警 | 通过 | 79.43 | 79.43 | 0.0% |
| 苏州园林分段开放 | 通过 | 0.74 | 0.74 | 0.0% |
| 厦门无 Cookie 高德回退 | 通过 | 7.76 | 4.65 | 40.1% |
| 广州美食与 JSON 修复 | 通过 | 6.51 | 3.94 | 39.4% |
| 长沙周末锁定重规划 | 通过 | 3.64 | 3.64 | 0.0% |
| 新疆冬季九天自驾与落脚点召回 | 通过 | 1916.47 | 1914.80 | 0.1% |
| 跨日重复景点的局部替换 | 通过 | 1.97 | 1.97 | 0.0% |
| 雪天滑雪召回与跨区共现 | 通过 | 0.00 | 0.00 | 0.0% |
| **场景均值** | **15/15** | **140.61** | **136.58** | **24.9%** |

距离按每日景点及已知住宿点间直线距离累计，降幅按场景等权平均。自驾大环线默认锁定起终点与过夜锚点，不做无约束跨日乱换。

### 运行测试与构建

安装依赖后，从根目录运行。离线评测无需真实模型、地图或小红书凭据。

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -X utf8 -m evals.runner
# 如需逐场景的检查项和耗时，可追加 --json
.\.venv\Scripts\python.exe -X utf8 -m evals.performance --runs 10
Pop-Location

Push-Location frontend
npx vue-tsc --noEmit
npm run test
npm run build
Pop-Location
```

## 多端路线图

当前交付 Web 工作台。HTTP 请求、Pinia 行程状态和浏览器会话分别位于 `frontend/src/services`、`stores` 和 `platform`。后续可评估 Tauri 桌面端、Capacitor 移动端，并为小程序复用 API 契约和适用的状态逻辑。各端仍需适配地图、存储、权限和界面交互。
