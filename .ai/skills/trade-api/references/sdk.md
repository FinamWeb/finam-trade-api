# Finam SDKs

## Python SDK

Use the Finam SDK (`pip install finam-sdk`) for any Python scripts that interact with the API — both for one-off queries and streaming/trading bots. It handles JWT issuance and refresh automatically, provides typed exceptions, and exposes the full gRPC surface via a single `FinamClient` / `AsyncFinamClient` entry point.

Before running any script that imports `finam_trade_api`, make sure the package is installed — run `python3 -c "import finam_trade_api"` and, if it fails, install with `pip install finam-sdk` before executing the script.

Full reference: fetch live from `https://raw.githubusercontent.com/FinamWeb/finam-trade-api/main/sdk/python/README.md` (source: https://github.com/FinamWeb/finam-trade-api/tree/main/sdk/python)

### Resolve the account ID

Most account-scoped calls need an `account_id`. The JWT token itself knows which accounts it can access — fetch that via `TokenDetails` instead of hardcoding an account. Reuse this helper in every example below:

```python
import os
from finam_trade_api.auth_messages import TokenDetailsRequest

def resolve_account_id(client) -> str:
    if account_id := os.environ.get("ACCOUNT_ID"):
        return account_id  # explicit override — pins a specific account
    details = client.auth.TokenDetails(TokenDetailsRequest(token=client.get_token()))
    if len(details.account_ids) == 1:
        return details.account_ids[0]
    raise RuntimeError(
        f"Token exposes {len(details.account_ids)} accounts {list(details.account_ids)}; "
        "ask the user which one to use, or set ACCOUNT_ID to pin one"
    )
```

If `resolve_account_id` raises because of multiple accounts, don't guess — ask the user which account to use, or have them set `ACCOUNT_ID` (or pass it directly).

### Authenticate and fetch account info

```python
import os
from finam_trade_api import FinamClient
from finam_trade_api.accounts import GetAccountRequest

with FinamClient(secret=os.environ["TRADE_API_SECRET"]) as client:
    account = client.accounts.GetAccount(
        GetAccountRequest(account_id=resolve_account_id(client))
    )
    print(account)
```

### Place a limit order and cancel it

**This example places a real DAY buy order. It may fill before cancellation.** Confirm the account, symbol, quantity (in units, respecting the lot size), limit price, and intended cancellation with the user. Run the read-only account example first. The script requires a token for exactly one account, explicit `TRADE_API_SYMBOL`, `TRADE_API_QUANTITY` and `TRADE_API_LIMIT_PRICE`, and `TRADE_API_EXECUTE=1`.

```python
import os
from uuid import uuid4

from finam_trade_api import FinamClient
from finam_trade_api.auth_messages import TokenDetailsRequest
from finam_trade_api.orders import (
    CancelOrderRequest,
    Order,
    OrderType,
    Side,
    TimeInForce,
)
from finam_trade_api.retry import RetryPolicy
from google.type.decimal_pb2 import Decimal


def main() -> None:
    secret = os.environ["TRADE_API_SECRET"]
    if os.environ.get("TRADE_API_EXECUTE") != "1":
        raise RuntimeError(
            "set TRADE_API_EXECUTE=1 to acknowledge that this example places a real order"
        )
    params = {}
    for name in ("TRADE_API_SYMBOL", "TRADE_API_QUANTITY", "TRADE_API_LIMIT_PRICE"):
        value = os.environ.get(name, "").strip()
        if not value:
            raise RuntimeError(f"set {name} to the confirmed value")
        params[name] = value
    symbol = params["TRADE_API_SYMBOL"]
    quantity = params["TRADE_API_QUANTITY"]
    limit_price = params["TRADE_API_LIMIT_PRICE"]

    # The SDK retries PlaceOrder/CancelOrder on UNAVAILABLE; a retry can duplicate the order.
    with FinamClient(secret=secret, retry_policy=RetryPolicy(max_attempts=1)) as client:
        token = client.get_token()
        if token is None:
            raise RuntimeError("authentication did not return a token")

        details = client.auth.TokenDetails(TokenDetailsRequest(token=token))
        if len(details.account_ids) != 1:
            raise RuntimeError(
                f"expected exactly one available account; received {len(details.account_ids)}"
            )
        account_id = details.account_ids[0]
        order = Order(
            account_id=account_id,
            symbol=symbol,
            quantity=Decimal(value=quantity),
            side=Side.SIDE_BUY,
            type=OrderType.ORDER_TYPE_LIMIT,
            time_in_force=TimeInForce.TIME_IN_FORCE_DAY,
            limit_price=Decimal(value=limit_price),
            client_order_id=uuid4().hex[:20],
        )
        print(f"Submitting client_order_id={order.client_order_id}", flush=True)
        state = client.orders.PlaceOrder(order)
        print(f"Placed: {state.order_id} status={state.status}")

        cancelled = client.orders.CancelOrder(
            CancelOrderRequest(account_id=account_id, order_id=state.order_id)
        )
        print(f"Cancel response: {cancelled.order_id} status={cancelled.status}")


if __name__ == "__main__":
    main()
```

### Stream live quotes (async)

```python
import asyncio, os, sys
from finam_trade_api import AsyncFinamClient
from finam_trade_api.market_data import SubscribeQuoteRequest

async def main(symbols: list[str]) -> None:
    async with AsyncFinamClient(secret=os.environ["TRADE_API_SECRET"]) as client:
        async for tick in client.market_data.SubscribeQuote(
            SubscribeQuoteRequest(symbols=symbols)
        ):
            print(tick, flush=True)

asyncio.run(main(sys.argv[1:] or ["SBER@MISX"]))
```

**Snapshot vs updates** — the first message of a market data stream (`Quote`, `OrderBook`, `Trade`, `Bar`) carries `is_data_snapshot = True`: it's the current state, not a new event. Subsequent updates may contain only the fields that changed (e.g. a quote update with empty `last`), so merge them into the last known state instead of treating empty fields as zero. A bot must not fire signals on the snapshot as if it were fresh market activity.

### Own orders, trades and portfolio streams

Monitor the account by subscription instead of polling `GetOrders` / `GetAccount`:

```python
from finam_trade_api.accounts import GetAccountRequest
from finam_trade_api.orders import SubscribeOrdersRequest, SubscribeTradesRequest

account_id = resolve_account_id(client)
for msg in client.orders.SubscribeOrders(SubscribeOrdersRequest(account_id=account_id)):
    for order in msg.orders: ...      # order state changes
# client.orders.SubscribeTrades(SubscribeTradesRequest(account_id=account_id))  — own fills
# client.accounts.SubscribeAccount(GetAccountRequest(account_id=account_id))    — portfolio: equity, positions, cash
```

`SubscribeOrderTrade` is **deprecated** (the docs don't say so, the changelog does) — use `SubscribeOrders` + `SubscribeTrades` in new code. On a conditional order, `triggered_order_id` identifies the exchange order created when the condition fires. Use the status enum for control flow and the optional `status_description` for diagnostics.

### Reconnection loop for long-running bots

The SDK refreshes the JWT in the background. Resubscribe after a clean stream closure or a transient `UNAVAILABLE` error, using capped exponential backoff. Propagate authentication, permission, and other unexpected errors to the caller.

```python
import asyncio
import os

import grpc
from finam_trade_api import AsyncFinamClient, ServiceUnavailableError
from finam_trade_api.market_data import SubscribeQuoteRequest


async def stream_with_reconnect(symbols: list[str]) -> None:
    delay = 1
    while True:
        try:
            async with AsyncFinamClient(secret=os.environ["TRADE_API_SECRET"]) as client:
                async for tick in client.market_data.SubscribeQuote(
                    SubscribeQuoteRequest(symbols=symbols)
                ):
                    delay = 1
                    print(tick, flush=True)
        except ServiceUnavailableError:
            pass
        except grpc.RpcError as exc:
            if exc.code() != grpc.StatusCode.UNAVAILABLE:
                raise
        await asyncio.sleep(delay)
        delay = min(2 * delay, 60)
```

## Node.js SDK

Use `@finam/trade-api` for the TypeScript client. `@finam/grpc-tradeapi` contains raw bindings. Use `withTradeApi` for bounded work or `createTradeApi` and `await api.close()` for an explicitly managed client. Streams accept an `AbortSignal`; the application handles resubscription. Unary calls retry `UNAVAILABLE` by default, including order placement, SL/TP placement, and cancellation in both SDKs: for order placement, pass `retry: false` (Python: `retry_policy=RetryPolicy(max_attempts=1)`). If the response is lost, reconcile account orders and fills before acting. [Node.js SDK](https://github.com/FinamWeb/finam-trade-api/tree/main/sdk/node)
