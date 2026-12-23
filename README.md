<p align="center">
  <img src="frontend/favicon.png" width="76" alt="寻迹标志">
</p>

<h1 align="center">寻迹 · XunJi</h1>

<p align="center">
  <strong>面向国内旅行的 AI 行程规划工作台</strong><br>
  从攻略里挑选目的地，在地图上核对路线，按自己的节奏调整每一天。
</p>

<p align="center">
  <a href="#使用示例">使用示例</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#系统架构">系统架构</a> ·
  <a href="#常见问题">常见问题</a>
</p>

![寻迹工作台，左侧为杭州首日时间轴与开放时间提醒，右侧为三日行程和夜宿地总览](docs/assets/workbench.png)

<p align="center"><sub>杭州三日游 · 示例数据。左侧调整当天安排，右侧切换地图、行程语义图谱和预算天气。</sub></p>

## 使用示例

寻迹支持 **1～30 天**的单城市、多城市和省域环线行程。以杭州三日游为例，在首页选择「单城市」和「杭州」，填好日期与出行方式，在「核心备注与补充要求」中写下偏好。

> 杭州东站往返，想沿西湖走一段白堤，留半天逛浙江省博物馆。带父母出行，每天尽量九点后到第一站，午饭后留时间休息。

点击「生成可执行行程」后，可以在工作台继续调整。

| 想做什么 | 在哪里操作 |
| --- | --- |
| 指定抵离枢纽与首站时间 | 生成前可在首页选填往返机场/高铁站（或留待确认）及固定首站抵达时刻；生成后也可在工作台「指定接驳点」局部重核当天，无需重新生成整单。 |
| 检索本地攻略库 | 在「攻略知识库 → 景点与避坑卡片」选定目的地并输入自然语言需求，点击「搜本地」即可执行 BM25 与本地向量混合检索（无模型时自动降级为 BM25）。 |
| 比较两种走法 | 生成前勾选「比较两条路线」。有合适的备选时，可对照每日景点、夜宿地、最忙一天的时长和风险，再选择一条保存。 |
| 核对景点和车程 | 在时间轴展开「推荐依据与出处」，查看资料来源并定位到高德地图。点击「检查当天安排」复核开放时间、接驳与交通。 |
| 看换酒店影响哪几天 | 更换住宿后，在「修改影响」里对照当晚和次日的接驳。点击「复核受影响日期」更新相关安排。 |
| 调整游览节奏 | 拖动景点调序，修改停留时长、酒店和餐饮。也可以锁定必去景点，让「AI 伴游」提出修改，预览后再应用。 |
| 保存或回看 | 草稿可撤销、重做。点击「保存修改」生成新版本，通过「路线比较与决策回顾」只读查看过去的选择，也可导出 Markdown。 |

**如何读懂提醒**　「确认冲突」表示已知条件与安排不符，例如当天闭馆。「待核实」表示信息不足，例如没有查到车程。普通建议单独展示。点击「查看关系」可追踪前后站、跨日接驳和相关调整。

## 快速开始

推荐使用 Docker Compose 同时启动前后端。准备一个可用的模型接口，以及高德开放平台的 **Web 服务** 和 **Web 端（JS API）** 两类凭据。

### 1. 获取项目

```bash
git clone https://github.com/elevenbc/XunJi.git
cd XunJi
```

将根目录的 [`.env.example`](.env.example) 复制为 `.env`。已有配置时直接编辑原文件。

```bash
# macOS / Linux
cp -n .env.example .env
```

```powershell
# Windows PowerShell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

### 2. 填写配置

| 用途 | 环境变量 | 说明 |
| --- | --- | --- |
| 模型服务，二选一 | `LLM_PROVIDER=openai` | 填写 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL_ID`，支持 OpenAI 兼容接口 |
| 模型服务，二选一 | `LLM_PROVIDER=anthropic` | 填写 `ANTHROPIC_API_KEY`、`ANTHROPIC_BASE_URL`、`ANTHROPIC_MODEL` |
| 高德 Web 服务 | `VITE_AMAP_WEB_KEY` | 供后端查询地点、天气和路径 |
| 高德 JS API | `VITE_AMAP_WEB_JS_KEY`、`VITE_AMAP_SECURITY_JS_CODE` | 供浏览器显示交互地图，需限制可用域名 |
| 小红书，可选 | `XHS_COOKIE` | 可留空。也可以在「攻略知识库」导入自己的攻略文本和链接 |
| 本地向量检索，可选 | `TRIPSTAR_EMBEDDING` | 可选 `auto`、`qwen`、`bge`、`off`（默认 `auto`）。未安装本地模型时自动降级为 BM25 |
| 推理模型开关，可选 | `LLM_ENABLE_THINKING` | 默认关闭结构化阶段长思考以缩短生成耗时并节省 Token；如需开启设为 `true` |

> [!IMPORTANT]
> `VITE_AMAP_WEB_KEY` 虽然带有 `VITE_` 前缀，仍应只放在 Compose 根配置或后端配置中。模型密钥和 Cookie 也不要写进前端或提交到仓库。

### 3. 启动工作台

```bash
docker compose up -d --build
docker compose ps
```

打开 **[寻迹工作台](http://localhost:7860)**，也可查看 [API 文档](http://localhost:7860/docs) 或 [服务健康状态](http://localhost:7860/health)。

<details>
<summary><strong>本地开发 · 分别启动前后端</strong></summary>

使用 Python 3.11、Node.js 20 和 npm。以下为 Windows PowerShell 命令，两个终端均从仓库根目录开始。

**终端一 · 后端**

```powershell
Set-Location backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm install
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

在 `backend/.env` 中填写模型和高德 Web 服务配置，然后启动 FastAPI。如需启用本地向量混合检索（可选），可参考 [本地混合检索说明](docs/hybrid-retrieval.md) 安装 `requirements-embedding.txt` 并构建索引。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m uvicorn app.api.main:app --reload --port 8000
```

**终端二 · 前端**

```powershell
Set-Location frontend
npm ci
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

在 `frontend/.env` 中填写两项高德 JS API 配置，保留 `VITE_API_BASE_URL` 为空。运行 `npm run dev`，打开 [本地工作台](http://localhost:5173)。Vite 将 `/api` 请求代理到后端的 8000 端口。

</details>

## 系统架构

前端用 **Vue 3、TypeScript 和 Pinia** 管理行程草稿与视图联动，使用 Tailwind CSS 构建界面。后端由 **FastAPI** 提供规划、核验和版本接口，通过 SSE 推送生成进度（断连时自动降级至 WebSocket 与轮询）。**SQLite** 保存攻略知识、向量缓存、行程版本与等待选择的路线。

```mermaid
flowchart TD
    UI["Vue 工作台 · 时间轴 / 地图 / 语义图谱"] <--> API["FastAPI · 行程与任务服务"]
    API --> S["Supervisor · 规划与复核"]
    K["攻略知识库 · 混合检索 & GraphRAG"] --> S
    M["模型服务 · 高德地图与天气"] --> S
    S --> R["Research 检索"]
    S --> P["Route 路线"]
    S --> D["Schedule 日程"]
    S --> C["Critic 审核"]
    R & P & D & C --> V["行程组装、路线优化与可行性核验"]
    V -->|单路线| DB[("SQLite · 知识 / 向量 / 版本")]
    V -->|开启比较| L["LangGraph · 生成备选与等待选择"]
    L -->|选定路线或保留综合安排| DB
    API <--> DB
```

在[规划流程](backend/app/planner/pipeline.py)中，检索层结合 **BM25 与本地向量模型（SQLite BLOB + NumPy）**做 RRF 混合检索，并将 NetworkX 知识图谱解耦为顺路邻居扩展与来源追溯；[Supervisor](backend/app/planner/supervisor.py) 协调四个[专家模块](backend/app/planner/review.py)，结合营业时段缓存解析、起终点身份消歧、短途公交步行回退及弹性首站微调进行局部修复。

| 模块 | 职责 |
| --- | --- |
| Research · 检索 | 通过混合检索与地图查询景点、酒店及餐饮，补查缺失重点，保留原始来源与顺路邻居。 |
| Route · 路线 | 根据起终点、车程和住宿位置划分每日游览区域，评估换日安排，保护环线的关键转场。 |
| Schedule · 日程 | 在锁定点、先后依赖与时段偏序约束下编排每日活动，提出换序、等候或弹性首站微调方案。 |
| Critic · 审核 | 检查重复景点、时间冲突、接驳状态和每日负荷，按字典序复核局部调整是否严格更优。 |

默认生成一条路线，并在结构化阶段自动控制长思考与输出预算以兼顾生成速度与成本。开启[路线比较](backend/app/planner/comparison.py)后，LangGraph 复用已有资料尝试生成更轻松的备选，会增加模型用量和等待时间。只有一条合适路线时，系统会直接保留综合安排。更多设计细节见 [规划架构说明](docs/planning-architecture.md)、[本地混合检索说明](docs/hybrid-retrieval.md) 与 [可解释决策说明](docs/itinerary-explanations.md)。

## 常见问题

**不安装本地向量模型能正常使用吗？**

可以。基础部署不需要安装 PyTorch 或下载本地向量权重；未检测到向量索引或模型时，系统自动降级为精确匹配 + BM25 + 图顺路扩展。如需启用本地语义混合检索，再按 [本地混合检索说明](docs/hybrid-retrieval.md) 安装可选依赖并构建索引。

**攻略知识库和行程语义图谱有什么区别？**

知识库存放可在多次旅行中复用的攻略和地点资料。行程语义图谱只展示本次旅行的日期、景点、过夜地和相互关系。默认显示全程总览，需要查看某一站时可切到局部关系。

**比较路线时可以晚点再选吗？**

可以。点击「稍后再选」，在同一浏览器的首页找到「待继续的路线比较」。已进入等待选择状态的任务可在服务重启后恢复。

**如何导入小红书攻略？**

在「设置 → 小红书配置」中更新登录凭据，再到「攻略知识库」搜索、预览并选择要导入的内容。「一键扫码更新」需要后端所在电脑能打开 Edge 或 Chrome。无桌面环境可使用「剪贴板智能导入」，请先确认当前后端可信。

**地图配置改了为什么没生效？**

Docker 部署时，浏览器地图配置在构建阶段写入。修改后重新运行 `docker compose up -d --build`。若后端设置与环境变量不一致，检查设置页保存的 `backend/runtime_settings.json`，其中的同名配置优先。

**行程保存在哪里？**

本地默认保存在 `backend/data/`。Docker 将命名卷 `xunji_data` 挂载到 `/app/backend/data`。迁移时请备份整个数据目录，保留行程库和路线比较检查点。运行时设置文件位于数据卷之外，长期配置建议写入环境变量。

> [!NOTE]
> 建议在可信环境中使用。对外部署前，请为设置和行程数据接口增加访问控制。使用小红书功能时，仅导入有权访问的内容，并妥善保管登录凭据。

## 许可证

本项目采用 [GNU GPL v2](LICENSE) 许可证。
