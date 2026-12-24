from fastapi import APIRouter, Depends

from app.api.dependencies import check_operator_origin
from app.services.workspace import load_workspace


router = APIRouter(prefix="/api/v1", dependencies=[Depends(check_operator_origin)])


@router.get("/workspace")
def workspace():
    return load_workspace()
