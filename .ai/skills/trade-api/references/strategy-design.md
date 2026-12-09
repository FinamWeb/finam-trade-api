# Building a bar-based strategy

Define a rule you can check on a few bars by hand. Specify the timeframe, warm-up, entry and exit conditions, and allowed positions. The RSI example uses a 0–1 scale: enter when flat and RSI closes strictly below 0.2, exit when long and RSI closes strictly above 0.8. An SMA crossover needs moving averages at two consecutive closes to detect a crossing. Start from these examples — they implement everything below in Python and Node.js. [RSI](https://github.com/FinamWeb/finam-trade-api/tree/main/examples/strategies/rsi_threshold) · [SMA](https://github.com/FinamWeb/finam-trade-api/tree/main/examples/strategies/sma_crossover) · [MACD](https://github.com/FinamWeb/finam-trade-api/tree/main/examples/strategies/macd_zero_cross)

## Bars: history and stream

- A bar's `timestamp` is its open time. The latest bar in a history response can still be forming: during the session, `TIME_FRAME_D` returns today's bar with the current price as `close`.
- `interval.end_time` is inclusive in practice: a bar that opens exactly at `end_time` is returned. Setting `end_time` to midnight does not exclude today's daily bar — filter by `timestamp` instead.
- One request covers a limited range per timeframe ([max depth](../SKILL.md#get-historical-candles-ohlcv), e.g. 365 days for `TIME_FRAME_D`; beyond it the API returns empty data). For longer periods, request consecutive windows and drop duplicate timestamps where windows meet.

Share one rule across historical and streaming data:

1. **Process each closed bar once.** The Finam examples keep the newest bar pending. An update with the same timestamp replaces it. A later timestamp confirms its close. Carry the pending historical bar into the stream handler and skip timestamps already processed. The first stream update can then revise the pending bar without duplicating a signal.
2. **Keep signal logic independent of the SDK.** Pass confirmed closes and position state to the rule. Return the signal and the indicator values behind it. Wait for enough bars before evaluating. Warm up from history without placing orders.
3. **Route signals to the selected execution mode.** Its handler tracks the position and supplies it to the next evaluation. After a simulated buy in dry-run, for example, the next low RSI reading is evaluated while long. In the examples, `strategy` evaluates the rule and `runner` handles data and execution. [Python](https://github.com/FinamWeb/finam-trade-api/tree/main/examples/strategies/rsi_threshold/python) · [Node.js](https://github.com/FinamWeb/finam-trade-api/tree/main/examples/strategies/rsi_threshold/node)

## Modes

| Mode | Behavior |
| --- | --- |
| History check (`--check`) | Fetch history and print the latest confirmed indicator value and signal, or report how many more bars are needed. Exit without opening a stream or accessing the account. |
| Backtest | Replay history with modeled fills and costs — see [Backtest](#backtest). |
| Dry-run (streaming default) | Subscribe to bars. Log the symbol, close time, indicator value, and decision. Track a simulated position across entries and exits if the rule needs it. Skip account and order calls. |
| Paper trading | Extend the RSI, SMA, or MACD example with local execution simulation on live data. Record simulated fills, cash, holdings, and portfolio value. Reuse the backtest's fill price, latency, and cost assumptions when available. |
| Broker execution (`--execute`) | Add on request and require the explicit flag. Check the selected account and available position. Track open orders and partial fills. Update the position by the quantity actually filled. Run with real orders only after the user explicitly requests them and confirms their parameters. |

## Backtest

Replay closed bars in order, using only data available at each decision. Exclude warm-up bars from the trading period. Define starting capital, trade size, fill timing and price, fees, and slippage — for example, fill a close signal at the next bar's open with modeled costs; a signal on the final bar stays unfilled. Report the assumptions alongside the metrics below.

### Commissions

Use the account's tariff and the terms effective for the simulated period (the same applies to paper trading). Check the market, buy and sell rates, turnover tiers, minimum charges, and whether exchange fees are included. Apply each charge on the basis specified by the plan (per fill, order, contract, or month). If the tariff is unknown, expose the rate as an assumption and show gross and modeled net P&L. [Finam tariff plans and detailed terms](https://broker.finam.ru/landing/tariffs/)

For actual fills, use the amount and currency reported in account trade history. A missing fee is unknown. [Account trades](../SKILL.md#account-trades-and-transactions)

### Metrics

Report trade count and all four metrics for the evaluation period. Use net portfolio equity (cash plus open positions marked to market, after costs). Adjust returns for external deposits and withdrawals if present.

| Metric | Calculation |
| --- | --- |
| Total return | Compound the period returns: `(product(1 + r_t) - 1) × 100%`. With no external cash flows this equals `(ending equity / starting equity - 1) × 100%`. |
| Maximum drawdown | Report the largest peak-to-trough loss as a positive percentage: `max(1 - equity_t / running_peak_t) × 100%`. Include starting equity in the running peak and state the equity sampling frequency. Use a cash-flow-adjusted equity curve when needed. |
| Annualized Sharpe ratio | `Sharpe = sqrt(N) × mean(x_t) / sample_std(x_t)`, where `x_t = r_t - rf_t` is the portfolio return minus the risk-free return for the same period. For daily trading-session returns, including flat sessions, a conventional choice is `N = 252`. State the annualization factor and risk-free rate used (including a zero-rate assumption). Report N/A with fewer than two observations or zero standard deviation. |
| Win rate | `profitable closed trades / all closed trades × 100%`. Count a completed round trip once, aggregating partial fills. A win has positive P&L after costs. Break-even trades count in the denominator. Show the counts (e.g. 12/20 = 60%) and report N/A if no trades closed. |

## Verification cases

- Feed history, a revised price for its last timestamp, then a newer bar. The rule should receive the revised close exactly once.
- Replay identical closes through the historical and streaming handlers. Given the same warm-up and position at each step, indicator values and signals should match.
- Feed three consecutive RSI closes below the entry threshold. With the first entry filled, expect one buy. For next-open fills, check signal time, fill time, and fill price separately. A signal on the final close stays unfilled.

## Example: momentum

A one-off run over a few symbols on closed daily bars: buy when the close rose over the lookback and the symbol isn't held, sell the held quantity when it fell. It prints decisions; the order call stays commented out until the user confirms its parameters.

```python
import os
from datetime import datetime, timedelta, timezone

from finam_trade_api import FinamClient
from finam_trade_api.accounts import GetAccountRequest
from finam_trade_api.market_data import BarsRequest, TimeFrame
from finam_trade_api.orders import Order, OrderType, Side, TimeInForce
from finam_trade_api.retry import RetryPolicy
from google.type.decimal_pb2 import Decimal

SYMBOLS = ["SBER@MISX", "GAZP@MISX", "LKOH@MISX"]
LOOKBACK_BARS = 20
QUANTITY = "1"  # in units: a multiple of the instrument's lot size


def closed_daily_closes(client, symbol):
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    req = BarsRequest(symbol=symbol, timeframe=TimeFrame.TIME_FRAME_D)
    req.interval.start_time.FromDatetime(today - timedelta(days=LOOKBACK_BARS * 2 + 10))
    req.interval.end_time.FromDatetime(today)
    bars = client.market_data.Bars(req).bars
    # Today's bar is still forming: keep only bars that opened before today.
    return [float(b.close.value) for b in bars if b.timestamp.ToDatetime(tzinfo=timezone.utc) < today]


# The SDK retries PlaceOrder on UNAVAILABLE; a retry can duplicate the order.
with FinamClient(secret=os.environ["TRADE_API_SECRET"], retry_policy=RetryPolicy(max_attempts=1)) as client:
    account_id = resolve_account_id(client)  # helper from sdk.md#resolve-the-account-id
    account = client.accounts.GetAccount(GetAccountRequest(account_id=account_id))
    held = {p.symbol: p.quantity.value for p in account.positions if float(p.quantity.value) > 0}

    for symbol in SYMBOLS:
        closes = closed_daily_closes(client, symbol)
        if len(closes) <= LOOKBACK_BARS:
            print(f"{symbol}: {len(closes)} closed bars, need {LOOKBACK_BARS + 1}; skipping")
            continue
        growth = (closes[-1] / closes[-1 - LOOKBACK_BARS] - 1) * 100
        if growth > 0 and symbol not in held:
            side, quantity = Side.SIDE_BUY, QUANTITY
        elif growth <= 0 and symbol in held:
            side, quantity = Side.SIDE_SELL, held[symbol]  # close the long, never open a short
        else:
            print(f"{symbol}: growth={growth:+.1f}% → hold")
            continue
        print(f"{symbol}: growth={growth:+.1f}% → {Side.Name(side)} {quantity}")

        # IMPORTANT: confirm with user before uncommenting
        # state = client.orders.PlaceOrder(Order(
        #     account_id=account_id,
        #     symbol=symbol,
        #     quantity=Decimal(value=quantity),
        #     side=side,
        #     type=OrderType.ORDER_TYPE_MARKET,
        #     time_in_force=TimeInForce.TIME_IN_FORCE_DAY,
        # ))
        # print(f"  Order placed: {state.order_id}")
```
