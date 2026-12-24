from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.services import lifecycle
from app.api.dependencies import check_operator_origin
from app.core.database import get_engine
from app.services import reviews


router = APIRouter(prefix="/api/v1", dependencies=[Depends(check_operator_origin)])


class Allocation(BaseModel):
    invoiceId: str
    amount: str


class Decision(BaseModel):
    action: Literal[
        "confirm_payment", "confirm_partial_payment", "payment_not_received",
        "resolve_dispute", "resume", "close",
    ]
    allocations: list[Allocation] | None = Field(default=None, max_length=100)
    amount: str | None = None
    note: str | None = Field(default=None, max_length=2000)


@router.post("/reviews/{task_id}/resolve")
def resolve(task_id: int, decision: Decision):
    try:
        with Session(get_engine()) as session, session.begin():
            reviews.resolve(session, task_id, decision)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from None
    except lifecycle.Conflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return {"resolved": True}
