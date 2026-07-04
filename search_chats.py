import argparse
import logging
import os
from pathlib import Path
from dotenv import load_dotenv


def load_config(env_path=None):
    path = env_path or Path(".env")
    if path.exists():
        load_dotenv(path, override=True)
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
