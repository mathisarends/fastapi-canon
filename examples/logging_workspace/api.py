from fastapi import FastAPI

from fastapi_canon import Composition, Feature, Router, public

from .observability import logs
from .orders.summary import total_cents

router = Router(requires=public, namespace="orders")


@router.post("/total")
async def calculate(prices: list[int]) -> int:
    return total_cents(prices)


composition = Composition(
    service="orders-api",
    logging=logs,
    features=[Feature(name="orders", routers=[router])],
)
app = composition.build(FastAPI())
