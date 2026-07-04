# Telegram Chat Search Script — Design

## Goal
Create a Python script that searches Telegram for public house chats and residential-complex channels/groups in Saint Petersburg and Leningrad Oblast, collecting their links and metadata for market research.

## Scope
- Single-purpose command-line tool.
- Uses a Telegram **user account** via Telethon (`api_id` + `api_hash`).
- Accepts search phrases from a text file.
- Outputs a CSV file with chat metadata.
- Configurable rate limiting and result cap.

## Out of scope
- Parsing chat content/messages.
- Joining private chats.
- Geographic validation beyond search-keyword filtering.
- Persistent storage other than CSV.

## Architecture

```
┌─────────────┐     ┌──────────────┐     ┌─────────────────┐
│ queries.txt │────▶│ search_chats │────▶│ Telegram (MTProto│
│   .env      │────▶│    .py       │◄────│   via Telethon) │
└─────────────┘     └──────┬───────┘     └─────────────────┘
                           │
                           ▼
                     ┌─────────────┐
                     │ output.csv  │
                     └─────────────┘
```

The script is a single async Python file:
1. Loads credentials from `.env`.
2. Reads search phrases from the configured queries file.
3. Authorizes a Telethon session (creates/reuses a `.session` file).
4. For each phrase, calls Telegram global search via `contacts.SearchRequest`, requesting up to `--limit` results.
5. Filters results to public channels/supergroups (`telethon.tl.types.Channel`) that have a username.
6. Extracts title, public link (`https://t.me/<username>`), participant count, and description.
7. Deduplicates by link across all phrases.
8. Writes results to CSV.

## Configuration

### `.env`
```env
API_ID=12345
API_HASH=abcdef1234567890abcdef1234567890
SESSION_NAME=spb_house_chats_session
```

### `queries.txt` (user-editable)
One search phrase per line. Example:
```
домовой чат Санкт-Петербург
ЖК Питер
ТСЖ СПб
дворовый чат Ленинградская область
домовой чат Мурино
ЖК Кудрово
```

## CLI Arguments
| Argument | Default | Description |
|----------|---------|-------------|
| `--queries` | `queries.txt` | Path to file with search phrases |
| `--output` | `output.csv` | Output CSV path |
| `--delay` | `2.0` | Delay in seconds between search requests |
| `--limit` | `50` | Max results to request per phrase (Telegram per-request cap, typically ~50) |
| `--session` | value from `.env` | Telethon session name override |

## Output CSV Schema
```csv
title,link,participants,description
```

- `title` — chat/channel title.
- `link` — public URL (`https://t.me/<username>`).
- `participants` — subscriber/member count (0 if unavailable).
- `description` — channel/group description (may be empty).

## Data Flow
1. Load `.env` and CLI args.
2. Initialize `TelegramClient(session, API_ID, API_HASH)`.
3. Read and strip non-empty lines from queries file.
4. Initialize an empty deduplication set keyed by link.
5. For each query:
   a. Perform global search with `contacts.SearchRequest`, requesting up to `--limit` results (Telegram per-request cap).
   b. For each result, skip if it has no username or is not a channel/supergroup.
   c. Fetch full entity metadata to obtain participant count and description.
   d. Add to deduplication set.
   e. Sleep for `--delay` seconds.
6. Write deduplicated rows to CSV.
7. Log summary: phrases processed, chats found, skipped, errors.

## Error Handling & Rate Limiting
- `FloodWaitError`: log the required wait time and sleep accordingly.
- `SessionPasswordNeededError`: propagate with a clear message if 2FA is enabled.
- Network errors: log and retry once per query.
- Private results without a username are skipped silently (expected).
- `--delay` applies between consecutive search requests to reduce ban risk.

## File Structure
```
.
├── .env.example
├── .gitignore
├── queries.txt.example
├── requirements.txt
├── search_chats.py
└── docs/superpowers/specs/2026-07-04-telegram-chat-search-design.md
```

## Dependencies
- `telethon` — MTProto client.
- `python-dotenv` — `.env` loading.
- Standard library: `asyncio`, `argparse`, `csv`, `logging`, `os`, `time`.

## Risks & Constraints
- Telegram global search does not provide a location filter; results rely on keyword relevance.
- User accounts can hit rate limits or temporary search restrictions if queries are too frequent.
- Only public chats with usernames can be linked; private groups are ignored.
- Account-level authorization is required on first run (phone code / 2FA).

## Success Criteria
- Script runs end-to-end with a valid Telegram account.
- CSV contains one row per unique public chat found.
- Rate limiting is respected and `FloodWaitError` is handled gracefully.
