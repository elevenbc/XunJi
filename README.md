# 寻迹 (XunJi) — 知识图谱驱动的可核验国内 AI 旅行工作台

寻迹把国内多城旅行的攻略、地图和行程编辑放在一个工作台里。输入城市、停留天数和偏好，生成行程后，可以逐站查看来源、检查开放时间和通勤、锁定必去景点，再让 AI 提出调整建议。

例如，杭州两日游把西湖和西溪的景点交错排在两天里。寻迹先尝试在同城日期间交换景点，再优化每天的顺序，最后用高德核验实际通勤。若某天已有锁定景点，该天不会参与跨日交换。

## 从攻略到可执行行程

- **攻略知识库**支持导入自己的攻略。小红书采集可选，知识库可复用景点、来源、推荐时长、预约提示和顺路关系。
- **图谱检索**结合偏好、自由文本、天气和景点关系筛选候选。雨天会提高博物馆等室内地点的优先级。
- **路线与可行性**分开计算。先减少折返，再根据高德 POI、交通耗时和开放时段检查闭馆、长途转场与游览时间不足。票价为估算，缺少来源或开放信息时需另行确认。
- **分栏工作台**让每日行程与地图联动，支持查看图谱、调整草稿、撤销和重做。Copilot 展示改动明细、预算和距离变化，用户决定是否应用并保存版本。

```mermaid
flowchart TD
  X["① 搜索缓存 / 可选小红书采集"] --> K["② SQLite 城市知识库"]
  I["用户导入攻略"] --> K
  K -->|无本地候选| A["③ 高德 POI 回退"]
  K --> G["NetworkX MultiGraph 城市图"]
  G --> R["GraphRAG 排序与邻居扩展"]
  W["高德天气"] --> R
  W --> P["原生异步规划器 · OpenAI / Anthropic"]
  H["高德酒店检索"] --> P
  K --> P
  A --> P
  R --> P
  P --> J["JSON 修复、结构校验、来源回填"]
  J --> O["同城跨日聚类 + 开放路径 DP / 2-opt"]
  O --> V["高德核验 · 通勤与开放时间"]
  V --> B["FastAPI / SQLite 行程与版本"]
  B <--> UI["Vue 3 / Pinia / Tailwind CSS v4 分栏工作台"]
  UI --> C["Copilot 受控动作"]
  C --> D["Diff 预览"]
  D -->|确认后更新草稿| UI
```

采集与图谱检索由 [规划管线](backend/app/planner/pipeline.py) 编排。[路线优化器](backend/app/planner/route_optimizer.py) 使用坐标计算距离，[行程接口](backend/app/api/routes/trip.py) 再调用 [可行性检查](backend/app/services/domestic_trip_service.py)。前端使用高德 JS API 2.0、ECharts 和 Lucide。更多设计取舍见 [项目架构与面试手册](寻迹_XunJi_项目架构与面试手册.md)。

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
| `VITE_AMAP_WEB_KEY` | 高德 Web 服务 Key，仅放在后端或 Compose 根配置，用于 POI、天气和路径请求 |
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

**156 项自动化测试**覆盖后端 126 项 unittest 和前端 30 项 Vitest。下表单列离线评测，不重复计入测试总数。

### 12 场景离线评测基准表

本次运行 **12/12 通过**，平均每场景 **48.1 ms**。评测使用固定模型响应、地图数据和隔离的知识库，耗时随机器变化，不代表在线请求延迟。

| 指标 | 结果 | 判定范围 |
| --- | ---: | --- |
| 解析后 JSON 有效 | 100.0% | 12/12，TripPlan 序列化再解析后相等 |
| 来源可追溯 | 100.0% | 12/12，逐站比对来源 URL 和坐标 |
| 预期冲突检出 | 100.0% | 3/3，闭馆、长途转场、游览时间不足，校验告警类型和目标景点 |
| 雨天 GraphRAG 室内召回 | 100.0% | 1/1，成都博物馆进入提示词候选前两名，包含天气适配建议 |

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
| **场景均值** | **12/12** | **15.89** | **10.99** | **31.1%** |

距离累计每日相邻景点间的直线距离，不含城际交通。降幅先按场景计算再等权平均。重庆场景保留了长途路段，正确提示大足石刻的通勤风险即可通过该项检查。

### 运行测试与构建

安装依赖后，从根目录运行。离线评测无需真实模型、地图或小红书凭据。

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -X utf8 -m evals.runner
# 如需逐场景的检查项和耗时，可追加 --json
Pop-Location

Push-Location frontend
npx vue-tsc --noEmit
npm run test
npm run build
Pop-Location
```

## 多端路线图

当前交付 Web 工作台。HTTP 请求、Pinia 行程状态和浏览器会话分别位于 `frontend/src/services`、`stores` 和 `platform`。后续可评估 Tauri 桌面端、Capacitor 移动端，并为小程序复用 API 契约和适用的状态逻辑。各端仍需适配地图、存储、权限和界面交互。
