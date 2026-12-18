"""FastAPI主应用"""

import sys
import os

# 强制 stdout/stderr 使用 UTF-8，防止非 UTF-8 控制台（如 cp932）输出中文时崩溃
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

from contextlib import asynccontextmanager
from pathlib import Path
from secrets import token_hex
from time import perf_counter

from loguru import logger
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, PlainTextResponse
from ..config import get_settings, validate_config, print_config
from .routes import trip, poi, map as map_routes, chat, settings as settings_routes, memory_routes, knowledge

# 获取配置
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    print_config()
    validate_config()
    trip.task_manager.bootstrap()
    logger.info("{} 已启动", app.title)
    try:
        yield
    finally:
        await settings_routes.xhs_login_manager.cancel()
        logger.info("{} 正在关闭", app.title)


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="寻迹 (XunJi) — 可核验、防折返、知识图谱驱动的国内 AI 旅行规划工作台 API",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

@app.middleware("http")
async def intercept_proxy_path(request: Request, call_next):
    """
    解决云部署环境或前端代理会在路径前拼接一段动态 ID 的问题。
    例如自动将 /5985f5334705698/api/trip/plan 重写为后端的真实路径 /api/trip/plan
    """
    path = request.scope.get("path", "")
    if "/api/" in path and not path.startswith("/api/"):
        api_index = path.find("/api/")
        request.scope["path"] = path[api_index:]
        
    return await call_next(request)

# 配置CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.get_cors_origins_list(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)


@app.middleware("http")
async def trace_request(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or token_hex(8)
    request.state.request_id = request_id
    started = perf_counter()
    status_code = 500
    with logger.contextualize(request_id=request_id):
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            duration_ms = (perf_counter() - started) * 1000
            logger.bind(request_id=request_id).info(
                "{} {} -> {} ({:.1f}ms) [request_id={}]",
                request.method, request.scope["path"], status_code, duration_ms, request_id,
            )



@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    # 未捕获异常的 500 响应由外层 ServerErrorMiddleware 生成。
    logger.exception("Unhandled error on {} {}", request.method, request.scope.get("path", ""))
    return PlainTextResponse(
        "Internal Server Error", status_code=500,
        headers={"X-Request-ID": request.state.request_id},
    )


# 注册路由
app.include_router(trip.router, prefix="/api")
app.include_router(poi.router, prefix="/api")
app.include_router(map_routes.router, prefix="/api")
app.include_router(chat.router, prefix="/api")
app.include_router(settings_routes.router, prefix="/api")
app.include_router(memory_routes.router, prefix="/api")
app.include_router(knowledge.router, prefix="/api")


@app.get("/")
async def root():
    """根路径 - 生产环境返回前端页面，开发环境返回API信息"""
    # 检查前端构建产物是否存在（Docker 部署时会有）
    dist_index = Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "dist" / "index.html"
    if dist_index.exists():
        return FileResponse(str(dist_index))
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "status": "running",
        "docs": "/docs",
        "redoc": "/redoc"
    }


@app.get("/health")
async def health():
    """健康检查"""
    return {
        "status": "healthy",
        "service": settings.app_name,
        "version": settings.app_version
    }

# 挂载前端静态文件（生产环境 Docker 部署时）
_frontend_dist = Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "dist"
if _frontend_dist.exists():
    # 挂载 assets 目录
    _assets_dir = _frontend_dist / "assets"
    if _assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")
    # SPA catch-all: 未匹配的前端路由一律返回 index.html
    _dist_root = _frontend_dist.resolve()

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        """SPA 前端路由 fallback"""
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")

        candidate = (_dist_root / full_path).resolve()
        if candidate.is_file() and candidate.is_relative_to(_dist_root):
            return FileResponse(str(candidate))
        return FileResponse(str(_dist_root / "index.html"))


if __name__ == "__main__":
    import uvicorn
    
    uvicorn.run(
        "app.api.main:app",
        host=settings.host,
        port=settings.port,
        reload=True
    )
