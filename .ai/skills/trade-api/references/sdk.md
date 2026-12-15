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

### Age of the best bid and ask

In SDK 2.26.0, `LastQuote` returns the last update time for each side of the quote. This example prints the age of each side in seconds, or `unavailable` if its timestamp is missing. The calculation relies on an accurate client clock.

```python
import os
from datetime import datetime, timezone

from finam_trade_api import FinamClient
from finam_trade_api.market_data import QuoteRequest

with FinamClient(secret=os.environ["TRADE_API_SECRET"]) as client:
    quote = client.market_data.LastQuote(QuoteRequest(symbol="SBER@MISX"), timeout=15).quote
    now = datetime.now(timezone.utc)
    for field in ("bid_time", "ask_time"):
        if quote.HasField(field):
            updated = getattr(quote, field).ToDatetime(tzinfo=timezone.utc)
            print(field, (now - updated).total_seconds(), "s")
        else:
            print(field, "unavailable")
```

### Monetary value of a price tick

Use the `resolve_account_id` helper above. The tick value is expressed in the settlement currency per unit of the instrument or per contract. For instruments with a variable tick size, set `price` to the order price you want to evaluate.

```python
import os
from decimal import Decimal

from finam_trade_api import FinamClient
from finam_trade_api.assets import GetAssetRequest

with FinamClient(secret=os.environ["TRADE_API_SECRET"]) as client:
    asset = client.assets.GetAsset(
        GetAssetRequest(symbol="SBER@MISX", account_id=resolve_account_id(client)), timeout=15
    )
    if asset.min_step:
        step = Decimal(asset.min_step).scaleb(-asset.decimals)
    elif asset.HasField("price_step"):
        price = Decimal("300.00")
        rule = asset.price_step
        tick = rule.step if price < Decimal(rule.threshold_price.value) else rule.step_from_threshold
        step = Decimal(tick.value)
    else:
        raise ValueError("Price step unavailable")
    print("Tick value:", Decimal(str(asset.price_cost)) * step)
```

### Place a limit order and cancel it

**This example places a real DAY buy order. It may fill before cancellation.** Confirm the account, symbol, quantity (in units, respecting the lot size), limit price, and intended cancellation with the user. Run the read-only account example first. The script requires a token for exactly one account, a confirmed `ACCOUNT_ID`, explicit `TRADE_API_SYMBOL`, `TRADE_API_QUANTITY` and `TRADE_API_LIMIT_PRICE`, and `TRADE_API_EXECUTE=1`.

The example accepts positive quantities and prices. Verify the lot size and price increment for the instrument before submitting. If placement times out or returns `UNAVAILABLE`, it looks for the printed client order ID in active orders and continues with cancellation when exactly one match is found. A missing or ambiguous match leaves the outcome unknown. After a cancellation error or an intermediate response, it reads the latest order state. A partially filled order can still have executions after its remainder is canceled. The SDK applies its default retry policy to that lookup. Check orders and fills before rerunning the script: each run creates a fresh `client_order_id`.

```python
import os
from decimal import Decimal as Number, InvalidOperation
from uuid import uuid4

import grpc
from finam_trade_api import FinamClient
from finam_trade_api.auth_messages import TokenDetailsRequest
from finam_trade_api.orders import (
    CancelOrderRequest,
    GetOrderRequest,
    Order,
    OrdersRequest,
    OrderStatus,
    OrderType,
    Side,
    TimeInForce,
)
from google.type.decimal_pb2 import Decimal


def main() -> None:
    if os.environ.get("TRADE_API_EXECUTE") != "1":
        raise RuntimeError(
            "set TRADE_API_EXECUTE=1 to acknowledge that this example places a real order"
        )
    params = {}
    for name in ("ACCOUNT_ID", "TRADE_API_SYMBOL", "TRADE_API_QUANTITY", "TRADE_API_LIMIT_PRICE"):
        value = os.environ.get(name, "").strip()
        if not value:
            raise RuntimeError(f"set {name} to the confirmed value")
        params[name] = value
    symbol = params["TRADE_API_SYMBOL"]
    quantity = params["TRADE_API_QUANTITY"]
    limit_price = params["TRADE_API_LIMIT_PRICE"]

    for value in (quantity, limit_price):
        try:
            number = Number(value)
        except InvalidOperation:
            raise ValueError("Quantity and limit price must be decimal numbers") from None
        if not number.is_finite() or number <= 0:
            raise ValueError("Quantity and limit price must be finite and positive")

    with FinamClient(secret=os.environ["TRADE_API_SECRET"]) as client:
        token = client.get_token()
        if token is None:
            raise RuntimeError("authentication did not return a token")

        details = client.auth.TokenDetails(TokenDetailsRequest(token=token))
        if len(details.account_ids) != 1:
            raise RuntimeError(
                f"expected exactly one available account; received {len(details.account_ids)}"
            )
        account_id = params["ACCOUNT_ID"]
        if account_id != details.account_ids[0]:
            raise RuntimeError("The token account differs from the confirmed ACCOUNT_ID")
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
        try:
            state = client.orders.PlaceOrder(order, timeout=15)
            print(f"Placement response: {state.order_id} status={state.status}", flush=True)
        except grpc.RpcError as error:
            if error.code() not in (
                grpc.StatusCode.UNAVAILABLE,
                grpc.StatusCode.DEADLINE_EXCEEDED,
            ):
                raise
            orders = client.orders.GetOrders(OrdersRequest(account_id=account_id), timeout=15)
            matches = [
                candidate
                for candidate in orders.orders
                if candidate.order.client_order_id == order.client_order_id
            ]
            if len(matches) != 1:
                raise SystemExit(
                    f"Placement outcome unknown after {error.code().name}. "
                    "Check orders and fills before taking action."
                )
            state = matches[0]
            print(
                f"Found order after lost response: {state.order_id} status={state.status}",
                flush=True,
            )
        if not state.order_id:
            raise SystemExit("Missing order ID. Check orders and fills using the printed client ID.")
        lookup = GetOrderRequest(account_id=account_id, order_id=state.order_id)
        active = (OrderStatus.ORDER_STATUS_NEW, OrderStatus.ORDER_STATUS_PARTIALLY_FILLED)
        if state.status not in active:
            state = client.orders.GetOrder(lookup, timeout=15)
            if state.status not in active:
                raise SystemExit(f"Cancel not sent. Latest status={state.status}. Check orders and fills.")

        try:
            cancelled = client.orders.CancelOrder(
                CancelOrderRequest(account_id=account_id, order_id=lookup.order_id), timeout=15
            )
        except grpc.RpcError as error:
            print(f"Cancel RPC returned {error.code().name}. Checking order {lookup.order_id}.", flush=True)
            cancelled = client.orders.GetOrder(lookup, timeout=15)
        else:
            if cancelled.status != OrderStatus.ORDER_STATUS_CANCELED:
                cancelled = client.orders.GetOrder(lookup, timeout=15)
        if cancelled.status != OrderStatus.ORDER_STATUS_CANCELED:
            raise SystemExit(f"Cancellation unconfirmed. Latest status={cancelled.status}. Check orders and fills.")
        print(f"Canceled: {lookup.order_id}. Check fills for any executed quantity.")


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

Use `@finam/trade-api` for the TypeScript client. `@finam/grpc-tradeapi` contains raw bindings. Use `withTradeApi` for bounded work or `createTradeApi` and `await api.close()` for an explicitly managed client. Streams accept an `AbortSignal`; the application handles resubscription. Both SDKs exclude `PlaceOrder`, `PlaceSLTPOrder`, and `CancelOrder` from automatic retries. If the response is lost, reconcile account orders and fills before acting. [Node.js SDK](https://github.com/FinamWeb/finam-trade-api/tree/main/sdk/node)
