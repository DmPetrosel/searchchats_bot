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
