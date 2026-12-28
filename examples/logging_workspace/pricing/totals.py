from collections.abc import Sequence

import structlog

logger = structlog.stdlib.get_logger(__name__)


def subtotal(prices: Sequence[int]) -> int:
    logger.info("prices.summed", items=len(prices))
    return sum(prices)
