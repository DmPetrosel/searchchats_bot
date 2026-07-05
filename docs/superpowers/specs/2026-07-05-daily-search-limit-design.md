# Daily Search Request Limit

## Goal

Ensure the bot never makes more than `--daily-search-limit` Telegram `SearchRequest` calls within any rolling 24-hour window.

## Decisions

- **What counts as a request:** only `contacts.SearchRequest` calls. `GetFullChannelRequest` calls are not counted toward the daily limit.
- **Limit type:** sliding 24-hour window.
- **Behavior at limit:** pause (sleep) until the oldest request in the window is older than 24 hours, then continue the same run.
- **State storage:** timestamps of successful search requests are stored inside the existing `progress.json` file so the limit survives restarts and works with `--resume`.
- **CLI:** new argument `--daily-search-limit` with default `200`.

## Data Model

`progress.json` gains a new key:

```json
{
  "done_indices": [0, 1],
  "seen_links": ["https://t.me/foo"],
  "search_timestamps": [
    "2026-07-05T10:00:00+00:00",
    "2026-07-05T10:00:05+00:00"
  ]
}
```

- `search_timestamps`: list of UTC ISO-8601 strings, one per successful `SearchRequest`.
- On load, timestamps older than 24 hours are discarded.
- If the file is corrupted, `search_timestamps` resets to an empty list with a warning.

## Components

### `DailySearchLimiter`

A small helper responsible for the window logic and persistence.

- `__init__(progress_path, limit=200)`
  - Loads existing timestamps from `progress.json` if present.
  - Drops timestamps older than 24 hours.
- `before_request()`
  - While the number of timestamps in the 24-hour window is >= `limit`:
    - Compute `sleep_seconds = (oldest_timestamp + 24h) - now`.
    - Log an info message.
    - Sleep (respecting graceful shutdown is not required for this scope).
    - Reload/discard expired timestamps after waking.
- `record_request()`
  - Append `datetime.now(timezone.utc).isoformat()` to the in-memory list.
  - Persist `progress.json` immediately.

### `ProgressTracker`

- Loads/saves `search_timestamps` alongside `done_indices` and `seen_links`.
- Provides access to the `DailySearchLimiter` instance so callers can call `before_request()` and `record_request()`.
- Keeps save semantics unchanged: `save()` writes only when dirty, `close()` forces save.

### `_search_with_retry`

- Before the first `SearchRequest` attempt, call `limiter.before_request()`.
- After a successful response (including after retrying a `FloodWait`), call `limiter.record_request()` exactly once.
- Failed network requests that never reach Telegram are not recorded.

### `build_parser`

- Add `--daily-search-limit` argument, type `int`, default `200`, help text explains the rolling 24-hour window.

## Integration Flow

```
for each query:
    if query already done: continue
    limiter.before_request()  # may sleep
    chats = await _search_with_retry(client, query, limit)
    # record_request happens inside _search_with_retry on success
    process chats
    mark query done
    save progress
```

## Edge Cases

- **Resume:** old timestamps are loaded, so the limit is respected from the first new request.
- **Corrupted progress file:** timestamps reset to empty list; limiter starts fresh.
- **Limit reached mid-run:** process sleeps in `before_request()`. It is not interrupted by signals in this design.
- **Zero or negative limit:** treat as unlimited (skip limiting) to avoid accidental lock-up.

## Testing

- Add unit tests for `DailySearchLimiter`:
  - Window pruning drops timestamps older than 24 hours.
  - `before_request` sleeps when limit is reached.
  - `record_request` persists timestamps.
  - Resume loads existing timestamps.
- Update integration tests in `test_search_chats.py` to verify `--daily-search-limit` is wired into argument parsing.

## Open Questions

None.
