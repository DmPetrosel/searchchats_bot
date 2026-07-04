import asyncio
import csv
import os
import tempfile
from argparse import Namespace
from datetime import datetime
from pathlib import Path

import pytest
from telethon.errors import FloodWaitError, RPCError
from telethon.tl.types import Channel, Chat, ChatPhotoEmpty, User

from search_chats import (
    ChatInfo,
    SearchStats,
    _search_with_retry,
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


def test_parse_args_accepts_explicit_args():
    args = parse_args(["--queries", "foo.txt", "--output", "out.csv", "--limit", "5"])
    assert args.queries == "foo.txt"
    assert args.output == "out.csv"
    assert args.limit == 5


def test_build_parser_returns_argparse_parser():
    parser = build_parser()
    args = parser.parse_args(["--limit", "7"])
    assert args.limit == 7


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


def make_channel(title, username, participants_count=None):
    return Channel(
        id=1,
        title=title,
        photo=ChatPhotoEmpty(),
        date=datetime.now(),
        username=username,
        participants_count=participants_count,
    )


class FakeClient:
    def __init__(self, results):
        self._results = results
        self.calls = []

    async def __call__(self, request):
        self.calls.append(request)
        result = self._results.pop(0)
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


@pytest.mark.asyncio
async def test_search_chats_deduplicates_by_link():
    channel = make_channel("Chat A", "chata", 10)
    found = FakeFound([channel, channel])  # same chat twice
    full_channel = FakeFullChannel(FakeChannel("ignored", "ignored", 99, "Full desc"))
    client = FakeClient([found, full_channel, full_channel])
    results, stats = await search_chats(client, ["query"], delay=0, limit=10, metadata_delay=0)
    assert len(results) == 1
    assert results[0].link == "https://t.me/chata"
    assert results[0].participants == 99
    assert results[0].description == "Full desc"
    assert stats.chats_found == 1


@pytest.mark.asyncio
async def test_search_chats_skips_non_channel_entities():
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
    channel = make_channel("Public Channel", "pubchan")
    found = FakeFound([user, plain_chat, channel])
    full_channel = FakeFullChannel(FakeChannel("ignored", "ignored", 55, "About"))
    client = FakeClient([found, full_channel])
    results, stats = await search_chats(client, ["query"], delay=0, limit=10, metadata_delay=0)
    assert len(results) == 1
    assert results[0].link == "https://t.me/pubchan"
    assert stats.skipped == 2


@pytest.mark.asyncio
async def test_search_chats_flood_wait_on_search_retries(monkeypatch):
    channel = make_channel("Chat A", "chata")
    found = FakeFound([channel])
    full_channel = FakeFullChannel(FakeChannel("ignored", "ignored", 10, "Desc"))

    flood = FloodWaitError(request=None, capture=0)
    client = FakeClient([flood, found, full_channel])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    results, _stats = await search_chats(client, ["query"], delay=0, limit=10, metadata_delay=0)
    assert len(results) == 1
    assert len(client.calls) == 3  # flood search, retry search, full channel


@pytest.mark.asyncio
async def test_search_chats_network_error_on_search_retries(monkeypatch):
    channel = make_channel("Chat A", "chata")
    found = FakeFound([channel])
    full_channel = FakeFullChannel(FakeChannel("ignored", "ignored", 10, "Desc"))

    client = FakeClient([ConnectionError("boom"), found, full_channel])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    results, _stats = await search_chats(client, ["query"], delay=0, limit=10, metadata_delay=0)
    assert len(results) == 1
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
async def test_search_chats_flood_wait_on_full_channel_retries_and_falls_back(monkeypatch):
    channel = make_channel("Chat A", "chata", participants_count=5)
    found = FakeFound([channel])
    flood = FloodWaitError(request=None, capture=0)

    client = FakeClient([found, flood, RPCError(request=None, message="CHANNEL_INVALID")])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    results, _stats = await search_chats(client, ["query"], delay=0, limit=10, metadata_delay=0)
    assert len(results) == 1
    assert results[0].participants == 5
    assert results[0].description == ""


@pytest.mark.asyncio
async def test_search_chats_second_flood_wait_on_full_channel_sleeps(monkeypatch):
    channel = make_channel("Chat A", "chata", participants_count=5)
    found = FakeFound([channel])
    flood1 = FloodWaitError(request=None, capture=0)
    flood2 = FloodWaitError(request=None, capture=0)

    client = FakeClient([found, flood1, flood2])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    results, _stats = await search_chats(client, ["query"], delay=0, limit=10, metadata_delay=0)
    assert len(results) == 1
    assert results[0].participants == 5
    assert len(sleeps) == 2


@pytest.mark.asyncio
async def test_search_chats_network_error_on_full_channel_falls_back(monkeypatch):
    channel = make_channel("Chat A", "chata", participants_count=7)
    found = FakeFound([channel])

    client = FakeClient([found, ConnectionError("boom")])

    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    results, _stats = await search_chats(client, ["query"], delay=0, limit=10, metadata_delay=0)
    assert len(results) == 1
    assert results[0].participants == 7


@pytest.mark.asyncio
async def test_search_chats_continues_after_unexpected_chat_error():
    channel_a = make_channel("Chat A", "chata")
    channel_b = make_channel("Chat B", "chatb")
    channel_c = make_channel("Chat C", "chatc")
    found = FakeFound([channel_a, channel_b, channel_c])
    full_a = FakeFullChannel(FakeChannel("ignored", "ignored", 1, "A"))
    full_c = FakeFullChannel(FakeChannel("ignored", "ignored", 3, "C"))
    client = FakeClient([found, full_a, RuntimeError("boom"), full_c])
    results, stats = await search_chats(client, ["query"], delay=0, limit=10, metadata_delay=0)
    assert len(results) == 2
    assert {r.link for r in results} == {"https://t.me/chata", "https://t.me/chatc"}
    assert stats.errors == 1


@pytest.mark.asyncio
async def test_main_records_error_on_search_failure():
    client = FakeClient([RuntimeError("unexpected")])
    results, stats = await search_chats(client, ["query"], delay=0, limit=10, metadata_delay=0)
    assert results == []
    assert stats.errors == 1
    assert stats.phrases_processed == 1


@pytest.mark.asyncio
async def test_main_handles_missing_queries_file(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(
        "search_chats.parse_args",
        lambda _=None: Namespace(
            queries=str(tmp_path / "missing.txt"),
            output="out.csv",
            delay=0,
            limit=10,
            session=None,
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
            session=None,
        ),
    )
    monkeypatch.setattr("search_chats.load_config", lambda _=None: (1, "hash", "session"))
    monkeypatch.setattr("search_chats.TelegramClient", lambda *a, **k: None)

    with caplog.at_level("ERROR"):
        exit_code = await main()
    assert exit_code == 1
    assert "No queries found" in caplog.text
