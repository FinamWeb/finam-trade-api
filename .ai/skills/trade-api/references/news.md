# News

`NewsService` (since API 2.24.0) delivers Finam news tagged with instruments: history for a period, a single item, the list of sources, and a live subscription. Filter by `symbols` (`ticker@mic`) and/or `sources`; an empty filter means the whole feed. Requires a token.

| Method | REST | gRPC |
| --- | --- | --- |
| `GetNewsSources` — available sources | `GET /v1/news/sources` | `NewsService/GetNewsSources` |
| `GetNewsHistory` — news for a time range, paginated | `GET /v1/news/history` | `NewsService/GetNewsHistory` |
| `GetNews` — latest state of one item by `id` + `source` | `GET /v1/news/{news_id}?source=...` | `NewsService/GetNews` |
| `SubscribeNews` — live stream with optional backfill | — | `NewsService/SubscribeNews` (server stream) |

**Minimum SDK version: 2.25.0** for both `finam-sdk` (Python, `client.news`) and `@finam/trade-api` (Node.js, `api.news`). Use REST for one-off lookups and gRPC for live subscriptions.

### REST

Use the [REST auth prefix](../SKILL.md#auth-prefix) first.

```shell
# sources: finam, depositary, broker, announcement, company, events, ...
curl -sL "https://api.finam.ru/v1/news/sources" --header "Authorization: $TOKEN" | jq -r '.sources[] | "\(.id)\t\(.name)"'

# news on SBER for the last 24h (repeat filter.symbols / filter.sources for several values)
curl -sLG "https://api.finam.ru/v1/news/history" --header "Authorization: $TOKEN" \
  --data-urlencode "filter.symbols=SBER@MISX" \
  --data-urlencode "time_range.from=$(python3 -c 'import datetime as d; print((d.datetime.now(d.timezone.utc)-d.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))')" \
  --data-urlencode "time_range.to=$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --data-urlencode "page_size=20" \
  | tr '\000-\037' ' ' | jq -r '.items[] | select(.deleted | not) | "* [\(.published_at)] [\(.source)#\(.id)] \(.title)\n  \(.symbols | join(", "))\n  \(.url)"'

# one item with full text — `source` is required in practice, despite the docs
curl -sL "https://api.finam.ru/v1/news/413142?source=finam" --header "Authorization: $TOKEN" \
  | tr '\000-\037' ' ' | jq -r '.item | .title, (.text | gsub("<[^>]+>"; ""))'
```

- `time_range.from` and `time_range.to` are both required (`400: time_range.from and time_range.to required`).
- Pagination: if `next_cursor` is non-empty, repeat the same request with `--data-urlencode "cursor=<next_cursor>"`.
- In REST JSON `id` and `version` are strings (int64); pass `id` back as-is in the `GetNews` path.
- News responses are not valid JSON: titles and text contain unescaped control characters, so plain `jq` fails with `control characters ... must be escaped`. Pipe through `tr '\000-\037' ' '` as above; in Python use `json.loads(body, strict=False)`. gRPC is unaffected.

### Python SDK

The examples below require `finam-sdk >= 2.25.0`. On earlier versions, use the REST endpoints above for history, items, and sources.

```python
import os
from datetime import datetime, timedelta, timezone

from finam_trade_api import FinamClient
from finam_trade_api.news import GetNewsHistoryRequest, GetNewsRequest, NewsFilter

with FinamClient(secret=os.environ["TRADE_API_SECRET"]) as client:
    now = datetime.now(timezone.utc)
    req = GetNewsHistoryRequest(filter=NewsFilter(symbols=["SBER@MISX"]), page_size=100)
    getattr(req.time_range, "from").FromDatetime(now - timedelta(days=1))
    req.time_range.to.FromDatetime(now)
    while True:
        page = client.news.GetNewsHistory(req)
        for item in page.items:
            print(item.published_at.ToJsonString(), item.source, item.id, item.title)
        if not page.next_cursor:
            break
        req.cursor = page.next_cursor

    one = client.news.GetNews(GetNewsRequest(news_id=413142, source="finam")).item
```

Live stream with three hours of backfill (up to 24 hours supported):

```python
import os
from datetime import datetime, timedelta, timezone

from finam_trade_api import FinamClient
from finam_trade_api.news import NewsFilter, SubscribeNewsRequest

req = SubscribeNewsRequest(filter=NewsFilter(symbols=["SBER@MISX"]))
getattr(req, "from").FromDatetime(datetime.now(timezone.utc) - timedelta(hours=3))
with FinamClient(secret=os.environ["TRADE_API_SECRET"]) as client:
    for batch in client.news.SubscribeNews(req):
        for item in batch.items:  # an empty batch is a heartbeat
            print(item.source, item.id, item.version, item.title)
```

### Sources

Source activity recorded in the skill on 2026-11-20 is summarized below. For current coverage, query `GetNewsSources` and recent history.

| `id` | Content | Tagged with `symbols` |
| --- | --- | --- |
| `finam` | Main feed: market news, CBR rates and FX, board dividend recommendations, OFZ coupons, bond news (`bonds.finam.ru`) | Mostly yes |
| `depositary` | Corporate actions from the depository (NRD): coupon payments, dividends, partial/early bond redemptions, shareholder meetings, buyback offers. Title format `<Issuer> - <action>`; arrives in large overnight batches | No |
| `events` | Analytics and reviews: commodities, Ministry of Finance auctions, IPOs, live broadcasts; partly overlaps with `finam` | No; `url` is relative — prefix `https://www.finam.ru` |

History goes back to mid-2015, with different sources over time: until 2024 mostly `interfax` and `vesti` (both absent from `GetNewsSources`) plus `finam`; from 2025 `depositary`, `finam` and `events`.

`announcement` carries rare broker service notices (e.g. scheduled maintenance); `broker` and `company` had no items in the observed history.

**A `filter.symbols` query effectively searches only `finam`**, because `depositary` and `events` items carry no symbols. For a full picture of an instrument (e.g. "what's new on SBER, any dividends or coupons?") also query `filter.sources=depositary` without a symbol filter and match the issuer name in the title (`Сбербанк`, not `SBER`).

### Semantics to respect

- **Time range** — `time_range` is required for history; `from` inclusive, `to` exclusive (RFC 3339). Order: newest `published_at` first. `page_size` 1..100 (0 → 50). Next page: repeat the same filter and range with `cursor = next_cursor`; empty `next_cursor` means the end.
- **Versions** — an item is identified by (`source`, `id`); `version` grows on every edit. Track the highest version per (`source`, `id`). For same-version updates, retain changes to `symbols`. A change of `symbols` alone doesn't bump the version.
- **Deletions** — `deleted: true` means retracted or hidden by moderation: don't show its title/text and invalidate anything derived from it (signals, summaries). A hidden item can come back later with the same `id`, `deleted: false` and a higher `version`.
- **Subscription** — the filter is fixed for the life of the RPC. `from` replays news published since then (max 24h back) and then continues live — on reconnect, pass the time of the last received item to catch up on what was missed. Errors end the stream with a gRPC status; streams also close daily (see [Reconnection loop](sdk.md#reconnection-loop-for-long-running-bots)).
- **Text** — the docs promise plain UTF-8, but `finam` items currently come with HTML tags (`<p>…`): strip tags before showing or feeding text to analysis. `language` is often empty; `url` links to the original publication.
- `symbols` lists every related instrument, so news about the market index may also tag SBER, GAZP, etc. — the symbol filter matches on any of them.
- Quota: 200 requests/min per method, like the rest of the API.
