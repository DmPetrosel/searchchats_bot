# Telegram Chat Search Script — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a configurable Python CLI tool that searches Telegram for public house chats and residential-complex channels/groups in Saint Petersburg and Leningrad Oblast, using Telethon with a user account, and writes results to CSV.

**Architecture:** A single async script `search_chats.py` reads credentials from `.env` and search phrases from a text file, then uses Telethon's `contacts.SearchRequest` to find public channels/groups (requesting up to `--limit` results per query), extracts metadata via `channels.GetFullChannelRequest`, deduplicates by public link, and writes a CSV. Testable helper functions (config loading, query parsing, metadata extraction, CSV writing) live in the same file and are covered by unit tests.

**Tech Stack:** Python 3.10+, `telethon`, `python-dotenv`, `pytest` (dev), standard library.

## Global Constraints
- Use **Telethon** with a Telegram **user account** (`api_id` + `api_hash`).
- Search phrases are provided by the user in a plain text file, one per line.
- Output CSV columns: `title,link,participants,description`.
- CLI must support `--queries`, `--output`, `--delay`, `--limit`, `--session`.
- Only public chats with a username are collected; private groups are skipped.
- `FloodWaitError` must be handled by sleeping the requested duration.
- All delays and limits are user-configurable.

---

## Task 1: Project Scaffolding and Dependencies

**Files:**
- Create: `requirements.txt`
- Create: `.env.example`
- Create: `queries.txt.example`
- Create: `.gitignore`
- Create: `tests/__init__.py`

**Interfaces:**
- Produces: dependency list, example config, example queries, gitignore rules.

- [ ] **Step 1: Create `requirements.txt`**

```text
telethon>=1.35.0
python-dotenv>=1.0.0
pytest>=8.0.0
pytest-asyncio>=0.23.0
```

- [ ] **Step 2: Create `.env.example`**

```text
API_ID=12345
API_HASH=abcdef1234567890abcdef1234567890
SESSION_NAME=spb_house_chats_session
```

- [ ] **Step 3: Create `queries.txt.example`**

```text
домовой чат Санкт-Петербург
ЖК Питер
ТСЖ СПб
дворовый чат Ленинградская область
домовой чат Мурино
ЖК Кудрово
```

- [ ] **Step 4: Create `.gitignore`**

```text
.env
*.session
*.session-journal
__pycache__/
*.pyc
.pytest_cache/
output.csv
```

- [ ] **Step 5: Create `tests/__init__.py`**

Leave empty.

- [ ] **Step 6: Run dependency install and smoke test**

Run:
```bash
python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
```

Expected: `telethon`, `python-dotenv`, `pytest` install without errors.

Run:
```bash
python -c "import telethon, dotenv, pytest; print('ok')"
```

Expected output: `ok`

- [ ] **Step 7: Commit**

```bash
git add requirements.txt .env.example queries.txt.example .gitignore tests/__init__.py
git commit -m "chore: scaffold Telegram chat search project"
```

---

## Task 2: Configuration Loading and Query Parsing

**Files:**
- Create: `search_chats.py`
- Create: `tests/test_search_chats.py`

**Interfaces:**
- Produces: `load_config(env_path: Path | None = None) -> tuple[int, str, str]`
- Produces: `parse_args() -> argparse.Namespace`
- Produces: `read_queries(path: str) -> list[str]`

- [ ] **Step 1: Write the failing test**

In `tests/test_search_chats.py`:

```python
import os
import tempfile
from pathlib import Path

from search_chats import load_config, read_queries


def test_load_config_reads_dotenv(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("API_ID=12345\nAPI_HASH=abcdef\nSESSION_NAME=my_session\n")
    api_id, api_hash, session_name = load_config(env_file)
    assert api_id == 12345
    assert api_hash == "abcdef"
    assert session_name == "my_session"


def test_load_config_missing_values_raises(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("API_ID=\nAPI_HASH=\n")
    try:
        load_config(env_file)
    except ValueError as e:
        assert "API_ID" in str(e)
        return
    raise AssertionError("Expected ValueError")


def test_read_queries_strips_empty_lines():
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt", delete=False) as f:
        f.write("query one\n\n  query two  \n\n")
        path = f.name
    try:
        queries = read_queries(path)
        assert queries == ["query one", "query two"]
    finally:
        os.unlink(path)
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
pytest tests/test_search_chats.py -v
```

Expected: FAIL with `ModuleNotFoundError: No module named 'search_chats'` or `ImportError`.

- [ ] **Step 3: Write minimal implementation**

In `search_chats.py`:

```python
import argparse
import logging
import os
from pathlib import Path
from dotenv import load_dotenv


def load_config(env_path=None):
    path = env_path or Path(".env")
    if path.exists():
        load_dotenv(path)
    api_id = os.getenv("API_ID")
    api_hash = os.getenv("API_HASH")
    session_name = os.getenv("SESSION_NAME", "telegram_search_session")
    if not api_id or not api_hash:
        raise ValueError("API_ID and API_HASH must be set in .env")
    return int(api_id), api_hash, session_name


def parse_args():
    parser = argparse.ArgumentParser(description="Search Telegram for public house chats")
    parser.add_argument("--queries", default="queries.txt", help="Path to queries file")
    parser.add_argument("--output", default="output.csv", help="Output CSV path")
    parser.add_argument("--delay", type=float, default=2.0, help="Delay between requests in seconds")
    parser.add_argument("--limit", type=int, default=50, help="Max results per query")
    parser.add_argument("--session", default=None, help="Telethon session name override")
    return parser.parse_args()


def read_queries(path):
    with open(path, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = parse_args()
    api_id, api_hash, session_name = load_config()
    print(f"Loaded config: api_id={api_id}, session={args.session or session_name}")
    print(f"Queries: {read_queries(args.queries)}")
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
pytest tests/test_search_chats.py -v
```

Expected: all three tests PASS.

- [ ] **Step 5: Commit**

```bash
git add search_chats.py tests/test_search_chats.py
git commit -m "feat: add config loading and query parsing"
```

---

## Task 3: Chat Metadata Extraction and CSV Writing

**Files:**
- Modify: `search_chats.py`
- Modify: `tests/test_search_chats.py`

**Interfaces:**
- Consumes: `ChatInfo` dataclass
- Produces: `extract_chat_info(channel, full_chat=None) -> ChatInfo | None`
- Produces: `write_csv(path: str, chats: list[ChatInfo]) -> None`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_search_chats.py`:

```python
import csv
import tempfile

from search_chats import ChatInfo, extract_chat_info, write_csv


class FakeChannel:
    def __init__(self, title, username, participants_count=None, about=None):
        self.title = title
        self.username = username
        self.participants_count = participants_count
        self.about = about


def test_extract_chat_info_returns_link_and_metadata():
    channel = FakeChannel("My Chat", "mychat", 150, "Description here")
    info = extract_chat_info(channel)
    assert info == ChatInfo(
        title="My Chat",
        link="https://t.me/mychat",
        participants=150,
        description="Description here",
    )


def test_extract_chat_info_skips_private_chats():
    channel = FakeChannel("Private Chat", None)
    assert extract_chat_info(channel) is None


def test_extract_chat_info_uses_full_chat():
    channel = FakeChannel("Full Chat", "fullchat")
    full_chat = FakeChannel("ignored", "ignored", 42, "Full about")
    info = extract_chat_info(channel, full_chat)
    assert info.participants == 42
    assert info.description == "Full about"


def test_write_csv_creates_expected_file():
    chats = [
        ChatInfo("Chat A", "https://t.me/a", 10, "Desc A"),
        ChatInfo("Chat B", "https://t.me/b", 20, "Desc B"),
    ]
    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as f:
        path = f.name
    try:
        write_csv(path, chats)
        with open(path, "r", encoding="utf-8", newline="") as f:
            rows = list(csv.reader(f))
        assert rows == [
            ["title", "link", "participants", "description"],
            ["Chat A", "https://t.me/a", "10", "Desc A"],
            ["Chat B", "https://t.me/b", "20", "Desc B"],
        ]
    finally:
        os.unlink(path)
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
pytest tests/test_search_chats.py::test_extract_chat_info_returns_link_and_metadata tests/test_search_chats.py::test_write_csv_creates_expected_file -v
```

Expected: FAIL with `name 'ChatInfo' is not defined` or similar.

- [ ] **Step 3: Write minimal implementation**

Add to `search_chats.py` after the imports:

```python
import csv
from dataclasses import dataclass


@dataclass(frozen=True)
class ChatInfo:
    title: str
    link: str
    participants: int
    description: str


def extract_chat_info(channel, full_chat=None):
    username = getattr(channel, "username", None)
    if not username:
        return None
    participants = 0
    description = ""
    if full_chat is not None:
        participants = getattr(full_chat, "participants_count", 0) or 0
        description = getattr(full_chat, "about", "") or ""
    else:
        participants = getattr(channel, "participants_count", 0) or 0
        description = getattr(channel, "about", "") or ""
    return ChatInfo(
        title=getattr(channel, "title", "") or "",
        link=f"https://t.me/{username}",
        participants=participants,
        description=description,
    )


def write_csv(path, chats):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["title", "link", "participants", "description"])
        for chat in chats:
            writer.writerow([chat.title, chat.link, chat.participants, chat.description])
```

- [ ] **Step 4: Run test to verify it passes**

Run:
```bash
pytest tests/test_search_chats.py -v
```

Expected: all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add search_chats.py tests/test_search_chats.py
git commit -m "feat: add chat metadata extraction and CSV writer"
```

---

## Task 4: Telethon Search Orchestrator and Manual Integration Test

**Files:**
- Modify: `search_chats.py`
- Modify: `tests/test_search_chats.py`

**Interfaces:**
- Consumes: `load_config`, `parse_args`, `read_queries`, `extract_chat_info`, `write_csv`
- Produces: `async def search_chats(client, queries, delay, limit) -> list[ChatInfo]`
- Produces: `async def main() -> None`

- [ ] **Step 1: Write the failing test**

Add to `tests/test_search_chats.py`:

```python
import pytest

from search_chats import search_chats


class FakeClient:
    def __init__(self, results):
        self._results = results
        self.calls = []

    async def __call__(self, request):
        self.calls.append(request)
        return self._results.pop(0)

    async def disconnect(self):
        pass


class FakeFound:
    def __init__(self, chats, users=None):
        self.chats = chats
        self.users = users or []


class FakeFullChannel:
    def __init__(self, full_chat):
        self.full_chat = full_chat


@pytest.mark.asyncio
async def test_search_chats_deduplicates_by_link():
    channel = FakeChannel("Chat A", "chata", 10, "Desc")
    found = FakeFound([channel, channel])  # same chat twice
    full_channel = FakeFullChannel(FakeChannel("ignored", "ignored", 99, "Full desc"))
    client = FakeClient([found, full_channel])
    results = await search_chats(client, ["query"], delay=0, limit=10)
    assert len(results) == 1
    assert results[0].link == "https://t.me/chata"
    assert results[0].participants == 99
    assert results[0].description == "Full desc"
```

- [ ] **Step 2: Run test to verify it fails**

Run:
```bash
pytest tests/test_search_chats.py::test_search_chats_deduplicates_by_link -v
```

Expected: FAIL with `ImportError` or `name 'search_chats' is not defined`.

- [ ] **Step 3: Write minimal implementation**

Add to `search_chats.py`:

```python
import asyncio

from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.tl.functions.contacts import SearchRequest
from telethon.tl.functions.channels import GetFullChannelRequest


async def search_chats(client, queries, delay, limit):
    seen = set()
    results = []
    for query in queries:
        logging.info("Searching for: %s", query)
        try:
            found = await client(SearchRequest(q=query, limit=limit))
        except FloodWaitError as e:
            logging.warning("FloodWait: sleeping %s seconds", e.seconds)
            await asyncio.sleep(e.seconds)
            found = await client(SearchRequest(q=query, limit=limit))
        for chat in found.chats:
            if not hasattr(chat, "username") or not chat.username:
                continue
            try:
                full = await client(GetFullChannelRequest(channel=chat))
                info = extract_chat_info(chat, full.full_chat)
            except Exception:
                info = extract_chat_info(chat)
            if info is None:
                continue
            if info.link in seen:
                continue
            seen.add(info.link)
            results.append(info)
        if delay > 0:
            await asyncio.sleep(delay)
    return results


async def main():
    args = parse_args()
    api_id, api_hash, session_name = load_config()
    session = args.session or session_name
    queries = read_queries(args.queries)
    if not queries:
        logging.error("No queries found in %s", args.queries)
        return

    async with TelegramClient(session, api_id, api_hash) as client:
        chats = await search_chats(client, queries, args.delay, args.limit)
    write_csv(args.output, chats)
    logging.info("Wrote %d chats to %s", len(chats), args.output)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(main())
```

Remove or update the previous `if __name__ == "__main__":` block from Task 2.

- [ ] **Step 4: Run unit tests to verify they pass**

Run:
```bash
pytest tests/test_search_chats.py -v
```

Expected: all tests PASS.

- [ ] **Step 5: Run manual integration smoke test**

Create `.env` from example and fill real `API_ID`, `API_HASH`.
Create `queries.txt` from example.

Run:
```bash
python search_chats.py --queries queries.txt --output output.csv --delay 3 --limit 10
```

Expected behavior:
- Script prompts for phone code on first run (Telethon session authorization).
- Logs each search query.
- Creates `output.csv` with columns `title,link,participants,description`.
- No unhandled exceptions.

- [ ] **Step 6: Commit**

```bash
git add search_chats.py tests/test_search_chats.py
git commit -m "feat: add Telethon search orchestrator and CLI entrypoint"
```

---

## Self-Review Checklist

1. **Spec coverage:**
   - `.env` config — Task 2.
   - Text-file queries — Task 2.
   - CSV output with `title,link,participants,description` — Task 3.
   - CLI args `--queries`, `--output`, `--delay`, `--limit`, `--session` — Task 2 and Task 4.
   - Public-only chats with username — `extract_chat_info` in Task 3 and `search_chats` in Task 4.
   - `FloodWaitError` handling — Task 4.
   - Deduplication — Task 4.
   - No gaps identified.

2. **Placeholder scan:** No TBD, TODO, or vague instructions found.

3. **Type consistency:**
   - `load_config() -> tuple[int, str, str]` used in Task 2 and Task 4.
   - `ChatInfo` dataclass defined in Task 3 and used in Tasks 3–4.
   - `extract_chat_info(channel, full_chat=None)` signatures match across tasks.

---

## Execution Handoff

**Plan complete and saved to `docs/superpowers/plans/2026-07-04-telegram-chat-search-plan.md`. Two execution options:**

**1. Subagent-Driven (recommended)** — I dispatch a fresh subagent per task, review between tasks, fast iteration.

**2. Inline Execution** — Execute tasks in this session using `superpowers:executing-plans`, batch execution with checkpoints.

Which approach do you prefer?
