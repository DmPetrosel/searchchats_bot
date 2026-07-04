import argparse
import asyncio
import csv
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.contacts import SearchRequest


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
