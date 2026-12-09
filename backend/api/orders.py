"""Orders and the market snapshot."""
import datetime as dt
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.auth.deps import User, current_user
from backend.exchange.exchange import SQUAREOFF_PREFIX
from backend.service import Refused

router = APIRouter()


class OrderIn(BaseModel):
    # Strict: no bools or numeric strings for qty and prices (an int price is still accepted).
    model_config = ConfigDict(strict=True)
    client_order_id: Annotated[str, Field(min_length=1, max_length=64,
                                          pattern=r"^[A-Za-z0-9_-]+$")]
    symbol: Annotated[str, Field(pattern=r"^[A-Z0-9&_-]{1,32}$")]
    side: str
    product: str
    type: str
    qty: int
    limit_price: float | None = None
    trigger_price: float | None = None

    @field_validator("client_order_id")
    @classmethod
    def _not_square_off(cls, v: str) -> str:
        if v.startswith(SQUAREOFF_PREFIX):
            raise ValueError("Invalid order id")
        return v


class PreviewIn(BaseModel):
    """OrderIn without the client order id: the same strict fields."""
    model_config = ConfigDict(strict=True)
    symbol: Annotated[str, Field(pattern=r"^[A-Z0-9&_-]{1,32}$")]
    side: str
    product: str
    type: str
    qty: int
    limit_price: float | None = None
    trigger_price: float | None = None


class ModifyIn(BaseModel):
    model_config = ConfigDict(strict=True)
    qty: int | None = None
    limit_price: float | None = None
    trigger_price: float | None = None


@router.post("/orders", status_code=201)
async def place(body: OrderIn, request: Request, response: Response,
                user: User = Depends(current_user)) -> dict:
    row, created = await request.app.state.service.place(user.id, body.model_dump())
    response.status_code = 201 if created else 200
    return row


@router.post("/orders/preview")
async def preview(body: PreviewIn, request: Request, user: User = Depends(current_user)) -> dict:
    return await request.app.state.service.preview(user.id, body.model_dump())


@router.patch("/orders/{order_id}")
async def modify(order_id: uuid.UUID, body: ModifyIn, request: Request,
                 user: User = Depends(current_user)) -> dict:
    return await request.app.state.service.modify(
        user.id, str(order_id), qty=body.qty, limit_price=body.limit_price,
        trigger_price=body.trigger_price)


@router.delete("/orders/{order_id}")
async def cancel(order_id: uuid.UUID, request: Request,
                 user: User = Depends(current_user)) -> dict:
    return await request.app.state.service.cancel(user.id, str(order_id))


@router.get("/market")
async def market(request: Request, user: User = Depends(current_user)) -> dict:
    return request.app.state.service.market()


@router.get("/market/{symbol}/candles")
async def candles(symbol: str, request: Request, user: User = Depends(current_user)) -> list:
    service = request.app.state.service
    return await service.candles(symbol, service.clock.now().date())


@router.get("/days/{symbol}/{day}")
async def saved_day(request: Request, user: User = Depends(current_user),
                    symbol: str = Path(pattern=r"^[A-Z0-9&_-]{1,32}$"),
                    day: str = Path(pattern=r"^\d{4}-\d{2}-\d{2}$")) -> list:
    try:
        when = dt.date.fromisoformat(day)
    except ValueError:
        raise Refused(422, "Invalid request: day") from None
    return await request.app.state.service.saved_day(symbol, when)
