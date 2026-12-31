import sys

from fastapi_canon.integrations.logging import log_context

from .observability import logs
from .orders.summary import total_cents

if __name__ == "__main__":
    with logs.activate("orders-worker"):
        for number, line in enumerate(sys.stdin, 1):
            with log_context(run_id=number):
                prices = [int(price) for price in line.split()]
                print(total_cents(prices), flush=True)
