from collections.abc import Sequence

import structlog

from tests.fixtures.logging_workspace.pricing.totals import subtotal

logger = structlog.stdlib.get_logger(__name__)


def total_cents(prices: Sequence[int]) -> int:
    total = subtotal(prices)
    logger.info("order.calculated", total_cents=total)
    return total
