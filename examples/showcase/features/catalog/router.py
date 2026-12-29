from fastapi_canon import Inject, Router, public

from .errors import product_not_found, product_unavailable
from .models import Product, Reservation
from .service import CatalogService

router = Router(
    requires=public,
    prefix="/products/{product_id}",
    tags=["catalog"],
    raises=[product_not_found],
)


@router.get("", operation_id="get_product")
async def get_product(
    product_id: str,
    catalog: Inject[CatalogService],
) -> Product:
    return catalog.get_product(product_id)


@router.post(
    "/reservations",
    operation_id="reserve_product",
    raises=[product_unavailable],
)
async def reserve_product(
    product_id: str,
    reservation: Reservation,
    catalog: Inject[CatalogService],
) -> Product:
    return catalog.reserve_product(product_id, reservation.quantity)
