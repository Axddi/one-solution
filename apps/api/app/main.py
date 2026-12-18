from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import api_admin, api_jobs, auth
from app import models as m
from app.approvals import router as approval_router
from app.auth import Db
from app.domain import Conflict
from app.operations import router as operations_router
from app.payments import router as payment_router
from app.settlements import router as settlement_router

app = FastAPI(title="One Solution API", version="0.1.0")

app.include_router(operations_router)
app.include_router(approval_router)
app.include_router(settlement_router)
app.include_router(payment_router)
app.include_router(auth.router)
app.include_router(api_jobs.router)
app.include_router(api_admin.router)


@app.exception_handler(Conflict)
async def handle_conflict(request: Request, exc: Conflict) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(IntegrityError)
async def handle_integrity_error(request: Request, exc: IntegrityError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": "Data conflicts with an existing record or rule"})


@app.get("/config")
async def public_config(db: Db) -> dict[str, Any]:
    row = (await db.scalars(select(m.AppConfig).where(m.AppConfig.key == "public"))).one()
    return {
        "min_supported_app_version": row.min_supported_app_version,
        "feature_flags": row.feature_flags,
    }
