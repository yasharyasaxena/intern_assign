import logging

from fastapi import FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db import get_engine
from app.inbound import router as inbound_router
from app.operations import router as operations_router
from app.workspace import router as workspace_router


app = FastAPI(title="Follow-Up Agent API")
app.include_router(inbound_router)
app.include_router(workspace_router)
app.include_router(operations_router)
logger = logging.getLogger(__name__)


@app.get("/health")
def health() -> dict[str, str]:
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.warning("Database readiness check failed")
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    return {"status": "ok"}
