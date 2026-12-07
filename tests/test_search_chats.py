import asyncio
import csv
import json
import os
import sqlite3
import tempfile
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from telethon.errors import FloodWaitError, RPCError
from telethon.tl.types import Channel, Chat, ChatPhotoEmpty, User

from search_chats import (
    ChatInfo,
    DailySearchLimiter,
    ProgressTracker,
    SearchStats,
    _messages_per_day,
    _search_with_retry,
    _session_file_path,
    _start_client,
    _unlock_session_db,
    build_parser,
    extract_chat_info,
    load_config,
    main,
    parse_args,
    read_queries,
    search_chats,
    write_csv,
)


def test_load_config_reads_dotenv(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("API_ID=12345\nAPI_HASH=abcdef\nSESSION_NAME=my_session\n")
    api_id, api_hash, session_name = load_config(env_file)
    assert api_id == 12345
    assert api_hash == "abcdef"
    assert session_name == "my_session"


def test_load_config_missing_values_raises(tmp_path, monkeypatch):
    monkeypatch.delenv("API_ID", raising=False)
    monkeypatch.delenv("API_HASH", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("API_ID=\nAPI_HASH=\n")
    try:
        load_config(env_file)
    except ValueError as e:
        assert "API_ID" in str(e)
        return
    raise AssertionError("Expected ValueError")


def test_load_config_prefers_env_vars_over_dotenv(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("API_ID=12345\nAPI_HASH=abcdef\nSESSION_NAME=my_session\n")
    monkeypatch.setenv("API_ID", "99999")
    monkeypatch.setenv("API_HASH", "envhash")
    api_id, api_hash, session_name = load_config(env_file)
    assert api_id == 99999
    assert api_hash == "envhash"
    assert session_name == "my_session"


def test_read_queries_strips_empty_lines():
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt", delete=False) as f:
        f.write("query one\n\n  query two  \n\n")
        path = f.name
    try:
        queries = read_queries(path)
        assert queries == ["query one", "query two"]
    finally:
        os.unlink(path)


def test_parse_args_uses_sysargv_by_default(monkeypatch):
    monkeypatch.setattr("sys.argv", ["search_chats.py", "--limit", "10", "--delay", "0"])
    args = parse_args()
    assert args.limit == 10
    assert args.delay == 0.0
    assert args.progress_file == "progress.json"
    assert args.resume is False


def test_parse_args_accepts_explicit_args():
    args = parse_args(
        [
            "--queries",
            "foo.txt",
            "--output",
            "out.csv",
            "--limit",
            "5",
            "--resume",
            "--progress-file",
            "state.json",
        ]
    )
    assert args.queries == "foo.txt"
    assert args.output == "out.csv"
    assert args.limit == 5
    assert args.resume is True
    assert args.progress_file == "state.json"


def test_build_parser_returns_argparse_parser():
    parser = build_parser()
    args = parser.parse_args(["--limit", "7"])
    assert args.limit == 7


def test_parse_args_accepts_daily_search_limit():
    args = parse_args(["--daily-search-limit", "50"])
    assert args.daily_search_limit == 50


def test_parse_args_daily_search_limit_defaults_to_200():
    args = parse_args([])
    assert args.daily_search_limit == 200


def test_parse_args_min_participants_defaults_to_500():
    args = parse_args([])
    assert args.min_participants == 500


def test_parse_args_accepts_min_participants():
    args = parse_args(["--min-participants", "1000"])
    assert args.min_participants == 1000


def test_parse_args_min_messages_per_day_defaults_to_25():
    args = parse_args([])
    assert args.min_messages_per_day == 25


def test_parse_args_accepts_min_messages_per_day():
    args = parse_args(["--min-messages-per-day", "50"])
    assert args.min_messages_per_day == 50


def test_parse_args_history_delay_defaults_to_2():
    args = parse_args([])
    assert args.history_delay == 2.0


def test_parse_args_accepts_history_delay():
    args = parse_args(["--history-delay", "3.5"])
    assert args.history_delay == 3.5


class FakeChannel:
    def __init__(self, title, username, participants_count=None, about=None):
        self.title = title
        self.username = username
        self.participants_count = participants_count
        self.about = about


class FakeMessage:
    def __init__(self, date):
        self.date = date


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


def test_write_csv_creates_parent_directories(tmp_path):
    output = tmp_path / "some" / "nested" / "output.csv"
    write_csv(output, [ChatInfo("Chat A", "https://t.me/a", 10, "Desc A")])
    assert output.exists()
    with open(output, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    assert rows == [
        ["title", "link", "participants", "description"],
        ["Chat A", "https://t.me/a", "10", "Desc A"],
    ]


def make_channel(title, username, participants_count=None, megagroup=True, broadcast=False):
    return Channel(
        id=1,
        title=title,
        photo=ChatPhotoEmpty(),
        date=datetime.now(),
        username=username,
        participants_count=participants_count,
        megagroup=megagroup,
        broadcast=broadcast,
    )


class FakeClient:
    def __init__(self, results, history=None):
        self._results = results
        self._history = history or []
        self.calls = []

    async def __call__(self, request):
        self.calls.append(request)
        result = self._results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def get_messages(self, channel, limit):
        result = self._history.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def disconnect(self):
        pass


class FakeFound:
    def __init__(self, chats, users=None):
        self.chats = chats
        self.users = users or []


class FakeFullChannel:
    def __init__(self, full_chat):
        self.full_chat = full_chat


async def _run_search(
    client,
    queries,
    results,
    output,
    delay=0,
    metadata_delay=0,
    daily_search_limit=200,
    min_participants=0,
    min_messages_per_day=0,
    history_delay=0,
):
    progress = ProgressTracker(output.with_suffix(".json"), output, resume=False, daily_search_limit=daily_search_limit)
    stats = SearchStats()
    await search_chats(
        client,
        queries,
        delay=delay,
        limit=10,
        metadata_delay=metadata_delay,
        output_path=output,
        progress=progress,
        stats=stats,
        min_participants=min_participants,
        min_messages_per_day=min_messages_per_day,
        history_delay=history_delay,
    )
    rows = []
    if output.exists():
        with open(output, "r", encoding="utf-8", newline="") as f:
            rows = list(csv.reader(f))
    return rows, stats


@pytest.mark.asyncio
async def test_search_chats_deduplicates_by_link(tmp_path):
    channel = make_channel("Chat A", "chata", 10)
    found = FakeFound([channel, channel])  # same chat twice
    full_channel = FakeFullChannel(FakeChannel("ignored", "ignored", 99, "Full desc"))
    client = FakeClient([found, full_channel, full_channel])
    output = tmp_path / "out.csv"
    rows, stats = await _run_search(client, ["query"], client._results, output)
    assert len(rows) == 2  # header + 1 data row
    assert rows[1][1] == "https://t.me/chata"
    assert rows[1][2] == "99"
    assert rows[1][3] == "Full desc"
    assert stats.chats_found == 1


@pytest.mark.asyncio
async def test_search_chats_filters_by_min_participants(tmp_path):
    small = make_channel("Small Chat", "small", 10)
    big = make_channel("Big Chat", "big", 1000)
    found = FakeFound([small, big])
    full_small = FakeFullChannel(FakeChannel("ignored", "ignored", 10, "S"))
    full_big = FakeFullChannel(FakeChannel("ignored", "ignored", 1000, "B"))
    client = FakeClient([found, full_small, full_big])
    output = tmp_path / "out.csv"
    rows, stats = await _run_search(client, ["query"], client._results, output, min_participants=500)
    assert len(rows) == 2  # header + 1 kept chat
    assert rows[1][1] == "https://t.me/big"
    assert stats.chats_found == 1
    assert stats.skipped == 1


@pytest.mark.asyncio
async def test_messages_per_day_counts_recent_messages():
    now = datetime.now(timezone.utc)
    messages = [FakeMessage(now - timedelta(hours=1)) for _ in range(200)]
    client = FakeClient([], [messages])
    per_day = await _messages_per_day(client, None, 25)
    assert per_day >= 25


@pytest.mark.asyncio
async def test_messages_per_day_ignores_messages_older_than_a_week():
    now = datetime.now(timezone.utc)
    messages = [FakeMessage(now - timedelta(days=8)) for _ in range(200)]
    client = FakeClient([], [messages])
    per_day = await _messages_per_day(client, None, 25)
    assert per_day == 0


@pytest.mark.asyncio
async def test_messages_per_day_retries_on_flood_wait(monkeypatch):
    flood = FloodWaitError(request=None, capture=0)
    now = datetime.now(timezone.utc)
    messages = [FakeMessage(now - timedelta(hours=1)) for _ in range(200)]
    client = FakeClient([], [flood, messages])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    per_day = await _messages_per_day(client, None, 25)
    assert per_day >= 25
    assert len(sleeps) == 1


@pytest.mark.asyncio
async def test_messages_per_day_returns_none_on_unrecoverable_error():
    client = FakeClient([], [ConnectionError("boom")])
    per_day = await _messages_per_day(client, None, 25)
    assert per_day is None


@pytest.mark.asyncio
async def test_search_chats_filters_by_min_messages_per_day(tmp_path):
    active = make_channel("Active Chat", "active", 1000)
    quiet = make_channel("Quiet Chat", "quiet", 1000)
    found = FakeFound([active, quiet])
    full_active = FakeFullChannel(FakeChannel("ignored", "ignored", 1000, "A"))
    full_quiet = FakeFullChannel(FakeChannel("ignored", "ignored", 1000, "Q"))

    now = datetime.now(timezone.utc)
    recent_messages = [FakeMessage(now - timedelta(hours=1)) for _ in range(200)]
    old_messages = [FakeMessage(now - timedelta(days=8)) for _ in range(200)]

    client = FakeClient(
        [found, full_active, full_quiet],
        history=[recent_messages, old_messages],
    )
    output = tmp_path / "out.csv"
    rows, stats = await _run_search(
        client,
        ["query"],
        client._results,
        output,
        min_participants=0,
        min_messages_per_day=25,
    )
    assert len(rows) == 2  # header + 1 active chat
    assert rows[1][1] == "https://t.me/active"
    assert stats.chats_found == 1
    assert stats.skipped == 1


@pytest.mark.asyncio
async def test_search_chats_skips_non_group_entities(tmp_path):
    user = User(
        id=1,
        is_self=False,
        first_name="User",
        username="user",
    )
    plain_chat = Chat(
        id=1,
        title="Plain Chat",
        photo=ChatPhotoEmpty(),
        participants_count=5,
        date=datetime.now(),
        version=1,
    )
    broadcast_channel = make_channel("Broadcast Channel", "broadcast", megagroup=False, broadcast=True)
    group = make_channel("Public Group", "pubchan")
    found = FakeFound([user, plain_chat, broadcast_channel, group])
    full_group = FakeFullChannel(FakeChannel("ignored", "ignored", 55, "About"))
    client = FakeClient([found, full_group])
    output = tmp_path / "out.csv"
    rows, stats = await _run_search(client, ["query"], client._results, output)
    assert len(rows) == 2
    assert rows[1][1] == "https://t.me/pubchan"
    assert stats.skipped == 3


@pytest.mark.asyncio
async def test_search_chats_flood_wait_on_search_retries(tmp_path, monkeypatch):
    channel = make_channel("Chat A", "chata")
    found = FakeFound([channel])
    full_channel = FakeFullChannel(FakeChannel("ignored", "ignored", 10, "Desc"))

    flood = FloodWaitError(request=None, capture=0)
    client = FakeClient([flood, found, full_channel])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    output = tmp_path / "out.csv"
    rows, _stats = await _run_search(client, ["query"], client._results, output)
    assert len(rows) == 2
    assert len(client.calls) == 3


@pytest.mark.asyncio
async def test_search_chats_network_error_on_search_retries(tmp_path, monkeypatch):
    channel = make_channel("Chat A", "chata")
    found = FakeFound([channel])
    full_channel = FakeFullChannel(FakeChannel("ignored", "ignored", 10, "Desc"))

    client = FakeClient([ConnectionError("boom"), found, full_channel])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    output = tmp_path / "out.csv"
    rows, _stats = await _run_search(client, ["query"], client._results, output)
    assert len(rows) == 2
    assert len(client.calls) == 3


@pytest.mark.asyncio
async def test_search_with_retry_flood_wait_on_retry_returns_empty(monkeypatch):
    flood = FloodWaitError(request=None, capture=0)
    client = FakeClient([flood, flood])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    results = await _search_with_retry(client, "query", 10)
    assert results == []
    assert len(client.calls) == 2
    assert len(sleeps) == 2


@pytest.mark.asyncio
async def test_search_with_retry_network_error_on_retry_returns_empty(monkeypatch):
    client = FakeClient([ConnectionError("boom"), ConnectionError("boom again")])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    results = await _search_with_retry(client, "query", 10)
    assert results == []
    assert len(client.calls) == 2
    assert sleeps == [1]


@pytest.mark.asyncio
async def test_search_chats_flood_wait_on_full_channel_retries_and_falls_back(tmp_path, monkeypatch):
    channel = make_channel("Chat A", "chata", participants_count=5)
    found = FakeFound([channel])
    flood = FloodWaitError(request=None, capture=0)

    client = FakeClient([found, flood, RPCError(request=None, message="CHANNEL_INVALID")])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    output = tmp_path / "out.csv"
    rows, _stats = await _run_search(client, ["query"], client._results, output)
    assert len(rows) == 2
    assert rows[1][2] == "5"
    assert rows[1][3] == ""


@pytest.mark.asyncio
async def test_search_chats_second_flood_wait_on_full_channel_sleeps(tmp_path, monkeypatch):
    channel = make_channel("Chat A", "chata", participants_count=5)
    found = FakeFound([channel])
    flood1 = FloodWaitError(request=None, capture=0)
    flood2 = FloodWaitError(request=None, capture=0)

    client = FakeClient([found, flood1, flood2])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    output = tmp_path / "out.csv"
    rows, _stats = await _run_search(client, ["query"], client._results, output)
    assert len(rows) == 2
    assert rows[1][2] == "5"
    assert len(sleeps) == 2


@pytest.mark.asyncio
async def test_search_chats_network_error_on_full_channel_falls_back(tmp_path, monkeypatch):
    channel = make_channel("Chat A", "chata", participants_count=7)
    found = FakeFound([channel])

    client = FakeClient([found, ConnectionError("boom")])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    output = tmp_path / "out.csv"
    rows, _stats = await _run_search(client, ["query"], client._results, output)
    assert len(rows) == 2
    assert rows[1][2] == "7"


@pytest.mark.asyncio
async def test_search_chats_continues_after_unexpected_chat_error(tmp_path):
    channel_a = make_channel("Chat A", "chata")
    channel_b = make_channel("Chat B", "chatb")
    channel_c = make_channel("Chat C", "chatc")
    found = FakeFound([channel_a, channel_b, channel_c])
    full_a = FakeFullChannel(FakeChannel("ignored", "ignored", 1, "A"))
    full_c = FakeFullChannel(FakeChannel("ignored", "ignored", 3, "C"))
    client = FakeClient([found, full_a, RuntimeError("boom"), full_c])
    output = tmp_path / "out.csv"
    rows, stats = await _run_search(client, ["query"], client._results, output)
    assert len(rows) == 3  # header + 2 chats
    links = {rows[1][1], rows[2][1]}
    assert links == {"https://t.me/chata", "https://t.me/chatc"}
    assert stats.errors == 1


@pytest.mark.asyncio
async def test_search_chats_records_error_on_search_failure(tmp_path):
    client = FakeClient([RuntimeError("unexpected")])
    output = tmp_path / "out.csv"
    rows, stats = await _run_search(client, ["query"], client._results, output)
    assert len(rows) == 1  # only header
    assert stats.errors == 1
    assert stats.phrases_processed == 1


@pytest.mark.asyncio
async def test_search_chats_resumes_and_skips_done_queries(tmp_path):
    channel = make_channel("Chat A", "chata", 7)
    found = FakeFound([channel])
    full = FakeFullChannel(FakeChannel("ignored", "ignored", 7, "Desc"))
    client = FakeClient([found, full])
    output = tmp_path / "out.csv"
    progress_file = tmp_path / "progress.json"
    progress_file.write_text('{"done_indices": [0], "seen_links": []}', encoding="utf-8")

    progress = ProgressTracker(progress_file, output, resume=True)
    stats = SearchStats()
    await search_chats(
        client,
        ["done", "new"],
        delay=0,
        limit=10,
        metadata_delay=0,
        output_path=output,
        progress=progress,
        stats=stats,
    )
    assert stats.phrases_processed == 2
    assert progress.is_query_done(0)
    assert progress.is_query_done(1)


@pytest.mark.asyncio
async def test_main_handles_missing_queries_file(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(
        "search_chats.parse_args",
        lambda _=None: Namespace(
            queries=str(tmp_path / "missing.txt"),
            output="out.csv",
            delay=0,
            limit=10,
            metadata_delay=0,
            session=None,
            progress_file="progress.json",
            resume=False,
            daily_search_limit=200,
        ),
    )
    monkeypatch.setattr("search_chats.load_config", lambda _=None: (1, "hash", "session"))
    monkeypatch.setattr("search_chats.TelegramClient", lambda *a, **k: None)

    with caplog.at_level("ERROR"):
        exit_code = await main()
    assert exit_code == 1
    assert "Cannot read queries file" in caplog.text


@pytest.mark.asyncio
async def test_main_handles_empty_queries_file(tmp_path, monkeypatch, caplog):
    queries_file = tmp_path / "empty.txt"
    queries_file.write_text("\n\n")
    monkeypatch.setattr(
        "search_chats.parse_args",
        lambda _=None: Namespace(
            queries=str(queries_file),
            output="out.csv",
            delay=0,
            limit=10,
            metadata_delay=0,
            session=None,
            progress_file="progress.json",
            resume=False,
            daily_search_limit=200,
        ),
    )
    monkeypatch.setattr("search_chats.load_config", lambda _=None: (1, "hash", "session"))
    monkeypatch.setattr("search_chats.TelegramClient", lambda *a, **k: None)

    with caplog.at_level("ERROR"):
        exit_code = await main()
    assert exit_code == 1
    assert "No queries found" in caplog.text


@pytest.mark.asyncio
async def test_main_handles_cancellation_cleanly(tmp_path, monkeypatch):
    queries_file = tmp_path / "queries.txt"
    queries_file.write_text("one\n")
    monkeypatch.setattr(
        "search_chats.parse_args",
        lambda _=None: Namespace(
            queries=str(queries_file),
            output=str(tmp_path / "out.csv"),
            delay=0,
            limit=10,
            metadata_delay=0,
            session=None,
            progress_file=str(tmp_path / "progress.json"),
            resume=False,
            daily_search_limit=200,
            min_participants=500,
            min_messages_per_day=25,
            history_delay=2.0,
        ),
    )
    monkeypatch.setattr("search_chats.load_config", lambda _=None: (1, "hash", "session"))
    monkeypatch.setattr("search_chats._unlock_session_db", lambda s: None)

    class FakeClient:
        def __init__(self):
            self.disconnected = False

        async def disconnect(self):
            self.disconnected = True

    client = FakeClient()

    async def fake_start(session, api_id, api_hash, max_attempts=5, retry_delay=5.0):
        return client

    async def fake_search(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr("search_chats._start_client", fake_start)
    monkeypatch.setattr("search_chats.search_chats", fake_search)

    exit_code = await main()

    assert exit_code == 0
    assert client.disconnected is True
    assert (tmp_path / "progress.json").exists()


def test_progress_tracker_loads_search_timestamps(tmp_path):
    recent = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    progress_file = tmp_path / "progress.json"
    progress_file.write_text(
        json.dumps({"done_indices": [], "seen_links": [], "search_timestamps": [recent]}),
        encoding="utf-8",
    )
    progress = ProgressTracker(progress_file, tmp_path / "out.csv", resume=True, daily_search_limit=200)
    assert progress.rate_limiter.get_timestamps() == [recent]


@pytest.mark.asyncio
async def test_search_with_retry_records_successful_request(tmp_path):
    found = FakeFound([])
    client = FakeClient([found])
    output = tmp_path / "out.csv"
    progress = ProgressTracker(output.with_suffix(".json"), output, resume=False, daily_search_limit=200)
    results = await _search_with_retry(client, "query", 10, progress=progress)
    assert results == []
    assert progress.rate_limiter.count_in_window() == 1
    saved = json.loads(progress.path.read_text(encoding="utf-8"))
    assert len(saved["search_timestamps"]) == 1


def test_daily_search_limiter_prunes_old_timestamps():
    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=25)).isoformat()
    recent = (now - timedelta(hours=1)).isoformat()
    limiter = DailySearchLimiter([old, recent], 200)
    assert limiter.get_timestamps() == [recent]


def test_daily_search_limiter_records_and_counts():
    limiter = DailySearchLimiter([], 2)
    assert limiter.count_in_window() == 0
    limiter.record_request()
    assert limiter.count_in_window() == 1
    limiter.record_request()
    assert limiter.count_in_window() == 2


def test_daily_search_limiter_zero_limit_disables():
    limiter = DailySearchLimiter([], 0)
    assert limiter.count_in_window() == 0
    limiter.record_request()
    assert limiter.count_in_window() == 1
    assert limiter._seconds_until_slot() == 0.0


def test_daily_search_limiter_negative_limit_disables():
    limiter = DailySearchLimiter([], -5)
    assert limiter.count_in_window() == 0
    limiter.record_request()
    assert limiter.count_in_window() == 1
    assert limiter._seconds_until_slot() == 0.0


@pytest.mark.asyncio
async def test_daily_search_limiter_zero_limit_before_request_does_not_block(monkeypatch):
    limiter = DailySearchLimiter([], 0)
    limiter.record_request()

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    await limiter.before_request()
    assert len(sleeps) == 0


@pytest.mark.asyncio
async def test_search_with_retry_does_not_record_failed_request(tmp_path, monkeypatch):
    client = FakeClient([ConnectionError("boom"), ConnectionError("boom again")])

    async def fake_sleep(_s):
        pass

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    output = tmp_path / "out.csv"
    progress = ProgressTracker(output.with_suffix(".json"), output, resume=False, daily_search_limit=200)
    results = await _search_with_retry(client, "query", 10, progress=progress)
    assert results == []
    assert progress.rate_limiter.count_in_window() == 0


@pytest.mark.asyncio
async def test_daily_search_limiter_sleeps_when_limit_reached(monkeypatch):
    limiter = DailySearchLimiter([], 1)
    limiter.record_request()  # window is now full

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)
        # Simulate that the oldest request expired during the wait.
        limiter._timestamps[0] = datetime.now(timezone.utc) - timedelta(hours=25)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    await limiter.before_request()
    assert len(sleeps) == 1


@pytest.mark.asyncio
async def test_start_client_retries_on_database_locked(monkeypatch):
    class LockingClient:
        start_calls = 0

        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            LockingClient.start_calls += 1
            if LockingClient.start_calls == 1:
                raise sqlite3.OperationalError("database is locked")

        async def disconnect(self):
            pass

    monkeypatch.setattr("search_chats.TelegramClient", LockingClient)
    monkeypatch.setattr("search_chats.asyncio.sleep", _fake_sleep_noop)

    client = await _start_client("session", 1, "hash", max_attempts=3, retry_delay=0)

    assert isinstance(client, LockingClient)
    assert LockingClient.start_calls == 2


@pytest.mark.asyncio
async def test_start_client_raises_after_max_attempts(monkeypatch):
    class AlwaysLockedClient:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            raise sqlite3.OperationalError("database is locked")

        async def disconnect(self):
            pass

    monkeypatch.setattr("search_chats.TelegramClient", AlwaysLockedClient)
    monkeypatch.setattr("search_chats.asyncio.sleep", _fake_sleep_noop)

    with pytest.raises(sqlite3.OperationalError):
        await _start_client("session", 1, "hash", max_attempts=2, retry_delay=0)


@pytest.mark.asyncio
async def test_start_client_does_not_retry_other_errors(monkeypatch):
    class BoomClient:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            raise ValueError("unrelated failure")

        async def disconnect(self):
            pass

    monkeypatch.setattr("search_chats.TelegramClient", BoomClient)
    monkeypatch.setattr("search_chats.asyncio.sleep", _fake_sleep_noop)

    with pytest.raises(ValueError):
        await _start_client("session", 1, "hash", max_attempts=3, retry_delay=0)


async def _fake_sleep_noop(_s):
    return None


def test_session_file_path_appends_extension():
    assert _session_file_path("foo") == Path("foo.session")
    assert _session_file_path("foo.session") == Path("foo.session")


def test_unlock_session_db_kills_previous_search_chats_instance(tmp_path, monkeypatch):
    session_file = tmp_path / "foo.session"
    session_file.write_text("x")

    killed = []
    monkeypatch.setattr("search_chats._session_file_path", lambda s: session_file)
    monkeypatch.setattr("search_chats._pids_locking_file", lambda p: [12345, os.getpid()])
    monkeypatch.setattr("search_chats._is_search_chats_process", lambda pid: True)
    monkeypatch.setattr("search_chats._terminate_process", lambda pid: killed.append(pid))

    _unlock_session_db("foo")

    assert killed == [12345]


def test_unlock_session_db_skips_non_search_chats_process(tmp_path, monkeypatch):
    session_file = tmp_path / "foo.session"
    session_file.write_text("x")

    killed = []
    monkeypatch.setattr("search_chats._session_file_path", lambda s: session_file)
    monkeypatch.setattr("search_chats._pids_locking_file", lambda p: [9999])
    monkeypatch.setattr("search_chats._is_search_chats_process", lambda pid: False)
    monkeypatch.setattr("search_chats._terminate_process", lambda pid: killed.append(pid))

    _unlock_session_db("foo")

    assert killed == []


def test_unlock_session_db_noop_when_file_missing(tmp_path, monkeypatch):
    missing = tmp_path / "nope.session"
    calls = []
    monkeypatch.setattr("search_chats._session_file_path", lambda s: missing)
    monkeypatch.setattr("search_chats._pids_locking_file", lambda p: calls.append(p) or [])

    _unlock_session_db("foo")

    assert calls == []
