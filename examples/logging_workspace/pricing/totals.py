import logging
from collections.abc import Sequence

logger = logging.getLogger(__name__)


def subtotal(prices: Sequence[int]) -> int:
    logger.info("prices.summed", extra={"items": len(prices)})
    return sum(prices)
