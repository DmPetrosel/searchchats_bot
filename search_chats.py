import argparse
import asyncio
import csv
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.errors import FloodWaitError, RPCError, SessionPasswordNeededError
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.contacts import SearchRequest
from telethon.tl.types import Channel


@dataclass(frozen=True)
class ChatInfo:
    title: str
    link: str
    participants: int
    description: str


def extract_chat_info(channel: Channel, full_chat=None) -> ChatInfo | None:
    """Build a ChatInfo from a channel and optional full chat metadata.

    Returns None for private chats that have no public username.
    """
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


def write_csv(path: str | Path, chats: list[ChatInfo]) -> None:
    """Write a list of ChatInfo records to a CSV file."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["title", "link", "participants", "description"])
        for chat in chats:
            writer.writerow([chat.title, chat.link, chat.participants, chat.description])


def load_config(env_path: Path | None = None) -> tuple[int, str, str]:
    """Load Telegram API credentials from a .env file or environment."""
    path = env_path or Path(".env")
    if path.exists():
        load_dotenv(path)
    api_id = os.getenv("API_ID")
    api_hash = os.getenv("API_HASH")
    session_name = os.getenv("SESSION_NAME", "telegram_search_session")
    if not api_id or not api_hash:
        raise ValueError("API_ID and API_HASH must be set in .env")
    return int(api_id), api_hash, session_name


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(description="Search Telegram for public house chats")
    parser.add_argument("--queries", default="queries.txt", help="Path to queries file")
    parser.add_argument("--output", default="output.csv", help="Output CSV path")
    parser.add_argument("--delay", type=float, default=2.0, help="Delay between requests in seconds")
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Max results to request per query (Telegram per-request cap, typically ~50)",
    )
    parser.add_argument(
        "--metadata-delay",
        type=float,
        default=0.5,
        help="Delay between full-channel metadata requests in seconds",
    )
    parser.add_argument("--session", default=None, help="Telethon session name override")
    return parser


def parse_args(args: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments; accepts an optional args list for testing."""
    return build_parser().parse_args(args)


def read_queries(path: str | Path) -> list[str]:
    """Read non-empty, stripped lines from a queries file."""
    with open(path, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip()]


class SearchStats:
    """Simple counter container for search progress reporting."""

    def __init__(self) -> None:
        self.phrases_processed = 0
        self.chats_found = 0
        self.skipped = 0
        self.errors = 0

    def log_summary(self) -> None:
        logging.info(
            "Search complete: phrases=%d, chats=%d, skipped=%d, errors=%d",
            self.phrases_processed,
            self.chats_found,
            self.skipped,
            self.errors,
        )


async def _search_with_retry(client, query: str, limit: int) -> list[Channel]:
    """Run contacts.SearchRequest with one retry for network failures."""

    async def _request() -> object:
        return await client(SearchRequest(q=query, limit=limit))

    async def _retry() -> object | None:
        try:
            return await _request()
        except FloodWaitError as e:
            logging.warning("FloodWait on retry for search '%s': sleeping %s seconds", query, e.seconds)
            await asyncio.sleep(e.seconds)
        except (ConnectionError, OSError, asyncio.TimeoutError) as e:
            logging.warning("Network error on retry for search '%s': %s", query, e)
        return None

    found: object | None = None
    try:
        found = await _request()
    except FloodWaitError as e:
        logging.warning("FloodWait on search '%s': sleeping %s seconds", query, e.seconds)
        await asyncio.sleep(e.seconds)
        found = await _retry()
    except (ConnectionError, OSError, asyncio.TimeoutError) as e:
        logging.warning("Network error on search '%s': %s; retrying once", query, e)
        await asyncio.sleep(1)
        found = await _retry()

    return found.chats if found is not None else []


async def search_chats(
    client, queries: list[str], delay: float, limit: int, metadata_delay: float
) -> tuple[list[ChatInfo], SearchStats]:
    """Search Telegram for public channels/supergroups matching the given queries.

    Returns deduplicated ChatInfo records and a SearchStats summary.
    """
    seen = set()
    results: list[ChatInfo] = []
    stats = SearchStats()

    for query in queries:
        logging.info("Searching for: %s", query)
        try:
            chats = await _search_with_retry(client, query, limit)
        except Exception:
            logging.exception("Search failed for query: %s", query)
            stats.errors += 1
            continue
        finally:
            stats.phrases_processed += 1

        for chat in chats:
            try:
                if not isinstance(chat, Channel):
                    stats.skipped += 1
                    continue
                if not getattr(chat, "username", None):
                    stats.skipped += 1
                    continue

                full_chat = None
                try:
                    full = await client(GetFullChannelRequest(channel=chat))
                    full_chat = full.full_chat
                except FloodWaitError as e:
                    logging.warning("FloodWait on full channel '%s': sleeping %s seconds", chat.title, e.seconds)
                    await asyncio.sleep(e.seconds)
                    try:
                        full = await client(GetFullChannelRequest(channel=chat))
                        full_chat = full.full_chat
                    except FloodWaitError as e2:
                        logging.warning("Second FloodWait on full channel '%s': sleeping %s seconds", chat.title, e2.seconds)
                        await asyncio.sleep(e2.seconds)
                    except RPCError as e:
                        logging.warning("RPC error fetching full channel '%s' after flood wait: %s", chat.title, e)
                    except (ConnectionError, OSError, asyncio.TimeoutError) as e:
                        logging.warning("Network error fetching full channel '%s' after flood wait: %s", chat.title, e)
                except RPCError as e:
                    logging.warning("RPC error fetching full channel '%s': %s", chat.title, e)
                except (ConnectionError, OSError, asyncio.TimeoutError) as e:
                    logging.warning("Network error fetching full channel '%s': %s", chat.title, e)

                info = extract_chat_info(chat, full_chat)
                if info is None:
                    stats.skipped += 1
                    continue
                if info.link in seen:
                    continue
                seen.add(info.link)
                results.append(info)
                stats.chats_found += 1

                if metadata_delay > 0:
                    await asyncio.sleep(metadata_delay)
            except Exception:
                logging.exception("Failed to process search result for query '%s'", query)
                stats.errors += 1
                continue

        if delay > 0:
            await asyncio.sleep(delay)

    stats.log_summary()
    return results, stats


async def main() -> int:
    """CLI entrypoint. Returns an exit code."""
    args = parse_args()
    api_id, api_hash, session_name = load_config()
    session = args.session or session_name

    try:
        queries = read_queries(args.queries)
    except OSError as e:
        logging.error("Cannot read queries file %s: %s", args.queries, e)
        return 1

    if not queries:
        logging.error("No queries found in %s", args.queries)
        return 1

    try:
        async with TelegramClient(session, api_id, api_hash) as client:
            chats, _stats = await search_chats(
                client, queries, args.delay, args.limit, args.metadata_delay
            )
    except SessionPasswordNeededError:
        logging.error(
            "Two-factor authentication is enabled for this account. "
            "Please run an interactive Telethon session first to enter your 2FA password."
        )
        return 1

    write_csv(args.output, chats)
    logging.info("Wrote %d chats to %s", len(chats), args.output)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    raise SystemExit(asyncio.run(main()))
