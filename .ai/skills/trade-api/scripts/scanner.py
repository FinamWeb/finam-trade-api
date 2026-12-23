#!/usr/bin/env python3
"""Market scanner for index constituents: volatility, growth, and estimated turnover."""

import argparse
import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

from finam_trade_api import FinamClient
from finam_trade_api.assets import GetConstituentsRequest
from finam_trade_api.market_data import BarsRequest, TimeFrame


INDEX_MAP = {"ru": "IMOEX@RTSX", "us": "NDX@_SCI"}

_debug = False


def dprint(*args, **kwargs):
    if _debug:
        print(*args, **kwargs)


def make_client() -> FinamClient:
    api_key = os.environ.get("TRADE_API_SECRET")
    if not api_key:
        print("Error: TRADE_API_SECRET environment variable is not set.", file=sys.stderr)
        sys.exit(1)
    return FinamClient(secret=api_key)


def fetch_equities(client, market):
    results = []
    cursor = 0
    while True:
        req = GetConstituentsRequest(symbol=INDEX_MAP[market], cursor=cursor)
        resp = client.assets.GetConstituents(req)
        results.extend(resp.constituents)
        cursor = resp.next_cursor
        if not cursor:
            break
    return [{"symbol": c.symbol, "name": c.name} for c in results]


def parse_args():
    parser = argparse.ArgumentParser(
        description="Scan IMOEX or NDX constituents for volatility, growth, and estimated turnover.",
        epilog=(
            "examples:\n"
            "  scanner.py ru 10\n"
            "  scanner.py us 5 --sort growth --days 5\n"
            "  scanner.py ru --sort volume --min-growth 5 --min-volume 500000000\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("market", nargs="?", default="ru", choices=("ru", "us"), help="market to scan (default: ru)")
    parser.add_argument("n", nargs="?", default=10, type=int, metavar="N", help="number of top results to display (default: 10)")
    parser.add_argument("--sort", default="volatility", choices=("volatility", "growth", "volume"), help="metric to sort by (default: volatility)")
    parser.add_argument("--days", default=60, type=int, help="lookback period in days (default: 60)")
    parser.add_argument("--min-growth", default=None, type=float, metavar="PCT", help="filter: minimum growth %% over the period")
    parser.add_argument("--min-volume", default=None, type=float, metavar="VAL", help="filter: minimum estimated average daily turnover in quote currency")
    parser.add_argument("--debug", action="store_true", help="verbose output")

    args = parser.parse_args()

    global _debug
    _debug = args.debug

    return args


def fetch_bars(client, symbol, days=60):
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)

    req = BarsRequest(symbol=symbol, timeframe=TimeFrame.TIME_FRAME_D)
    req.interval.start_time.FromDatetime(start)
    req.interval.end_time.FromDatetime(end)

    try:
        resp = client.market_data.Bars(req)
        return list(resp.bars)
    except Exception as e:
        print(f"  Warning: error fetching {symbol}: {e}", file=sys.stderr)
        return []


def compute_volatility(bars):
    closes = [float(b.close.value) for b in bars]
    if len(closes) < 5 or any(close <= 0 for close in closes):
        return None
    log_returns = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    n = len(log_returns)
    mean = sum(log_returns) / n
    variance = sum((r - mean) ** 2 for r in log_returns) / (n - 1)
    return math.sqrt(variance * 252)


def compute_growth(bars):
    if len(bars) < 2:
        return None
    first = float(bars[0].close.value)
    last = float(bars[-1].close.value)
    if first == 0:
        return None
    return (last - first) / first * 100


def compute_avg_volume(bars):
    """Estimate average daily turnover in quote currency (shares × close price)."""
    if not bars:
        return None
    volumes = [float(b.volume.value) * float(b.close.value) for b in bars if b.volume.value and b.close.value]
    if not volumes:
        return None
    return sum(volumes) / len(volumes)


def main():
    args = parse_args()
    market, n = args.market, args.n

    sort_key = {"volatility": "vol", "growth": "growth", "volume": "avg_volume"}[args.sort]
    results = {}
    with make_client() as client:
        equities = fetch_equities(client, market)
        total = len(equities)
        dprint(f"Fetching bars for {total} {market.upper()} tickers (last {args.days} days)...")
        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = {
                executor.submit(fetch_bars, client, eq["symbol"], args.days): eq
                for eq in equities
            }
            done = 0
            for future in as_completed(futures):
                eq = futures[future]
                bars = future.result()
                done += 1
                if not bars:
                    dprint(f"  [{done}/{total}] {eq['symbol']} — skipped (no data)")
                    continue
                vol = compute_volatility(bars)
                growth = compute_growth(bars)
                avg_vol = compute_avg_volume(bars)
                metrics = {"name": eq["name"], "vol": vol, "growth": growth, "avg_volume": avg_vol}
                if metrics[sort_key] is None:
                    dprint(f"  [{done}/{total}] {eq['symbol']} — skipped ({args.sort} unavailable)")
                    continue
                results[eq["symbol"]] = metrics
                g = f"{growth:+.1f}%" if growth is not None else "n/a"
                v = f"{avg_vol:.0f}" if avg_vol is not None else "n/a"
                volatility = f"{vol*100:.1f}%" if vol is not None else "n/a"
                dprint(f"  [{done}/{total}] {eq['symbol']} — vol={volatility} growth={g} avg_vol={v}")

    if not results:
        print("No results to display.")
        return

    # apply filters
    if args.min_growth is not None:
        results = {s: v for s, v in results.items() if v["growth"] is not None and v["growth"] >= args.min_growth}
    if args.min_volume is not None:
        results = {s: v for s, v in results.items() if v["avg_volume"] is not None and v["avg_volume"] >= args.min_volume}

    if not results:
        print("No stocks match the filters.")
        return

    sorted_results = sorted(results.items(), key=lambda x: x[1][sort_key], reverse=True)
    top = sorted_results[:n]

    market_label = "RU" if market == "ru" else "US"
    print(f"\nTop {n} {market_label} stocks by {args.sort} (last {args.days} days):\n")
    turnover_label = "Turnover (RUB)" if market == "ru" else "Turnover (USD)"
    header = f"{'#':<5}{'Symbol':<18}{'Name':<35}{'Volatility':>12}{'Growth':>9}{turnover_label:>16}"
    print(header)
    print("─" * len(header))
    for i, (symbol, info) in enumerate(top, 1):
        growth_str = f"{info['growth']:+.1f}%" if info["growth"] is not None else "n/a"
        vol_str = f"{info['vol']*100:.1f}%" if info["vol"] is not None else "n/a"
        vol_num = f"{info['avg_volume']:,.0f}" if info["avg_volume"] is not None else "n/a"
        print(f"{i:<5}{symbol:<18}{info['name']:<35}{vol_str:>12}{growth_str:>9}{vol_num:>16}")


if __name__ == "__main__":
    main()
