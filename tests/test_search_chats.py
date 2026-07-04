import csv
import os
import tempfile
from pathlib import Path

import pytest

from search_chats import ChatInfo, extract_chat_info, load_config, read_queries, search_chats, write_csv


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
