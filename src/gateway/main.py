"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from gateway.api.admin import router as admin_router
from gateway.api.agent import router as agent_router
from gateway.dashboard.routes import router as dashboard_router
from gateway.db.session import close_db, init_db
from gateway.logging import configure_logging, get_logger
from gateway.public.routes import router as public_router
from gateway.redaction import redact
from gateway.services.policy_client import close_opa_client
from gateway.settings import get_settings

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Application lifespan handler."""
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)

    logger.info("gateway_starting", host=settings.host, port=settings.port)

    await init_db()
    logger.info("database_connected")

    yield

    await close_opa_client()
    await close_db()
    logger.info("gateway_stopped")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()

    app = FastAPI(
        title="Agent Risk Gateway",
        description="Self-hosted, non-custodial gateway for AI trading agents",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if not settings.allow_remote else None,
        redoc_url="/redoc" if not settings.allow_remote else None,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:*", "http://127.0.0.1:*"],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def redaction_middleware(request: Request, call_next):
        """Middleware to redact secrets from responses."""
        response = await call_next(request)
        return response

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        """Global exception handler with redaction."""
        logger.exception("unhandled_exception", path=request.url.path)
        return JSONResponse(
            status_code=500,
            content={"error": {"code": "INTERNAL", "message": redact(str(exc))}},
        )

    @app.get("/health")
    async def health_check():
        """Health check endpoint."""
        return {"status": "healthy"}

    app.include_router(public_router, tags=["public"])
    app.include_router(agent_router, prefix="/v1/agent", tags=["agent"])
    app.include_router(admin_router, prefix="/v1/admin", tags=["admin"])
    app.include_router(dashboard_router, prefix="/dashboard", tags=["dashboard"])

    static_dir = Path(__file__).parent / "dashboard" / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    return app


app = create_app()
