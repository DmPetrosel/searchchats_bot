import argparse
import asyncio
import csv
import json
import logging
import os
import signal
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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
    source = full_chat if full_chat is not None else channel
    participants = getattr(source, "participants_count", 0) or 0
    description = getattr(source, "about", "") or ""
    return ChatInfo(
        title=getattr(channel, "title", "") or "",
        link=f"https://t.me/{username}",
        participants=participants,
        description=description,
    )


def ensure_csv_headers(path: str | Path) -> None:
    """Create CSV file with headers if it does not exist or is empty."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.stat().st_size == 0:
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["title", "link", "participants", "description"])


def append_csv_row(path: str | Path, chat: ChatInfo) -> None:
    """Append a single ChatInfo row to an existing CSV file."""
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([chat.title, chat.link, chat.participants, chat.description])


def write_csv(path: str | Path, chats: list[ChatInfo]) -> None:
    """Write a list of ChatInfo records to a CSV file (one-shot)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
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
        raise ValueError("API_ID and API_HASH must be set in .env or environment variables")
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
    parser.add_argument("--progress-file", default="progress.json", help="Path to progress state file")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from a previous run using the progress file",
    )
    parser.add_argument(
        "--daily-search-limit",
        type=int,
        default=200,
        help="Maximum SearchRequest calls in any rolling 24-hour window (default: 200, 0 disables)",
    )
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


class DailySearchLimiter:
    """Enforces a rolling 24-hour limit on SearchRequest calls."""

    WINDOW_HOURS = 24

    def __init__(self, timestamps: list[str], limit: int) -> None:
        self.limit = max(0, limit)
        self._timestamps: list[datetime] = []
        for ts in timestamps:
            try:
                self._timestamps.append(datetime.fromisoformat(ts))
            except ValueError:
                logging.warning("Ignoring invalid timestamp in progress: %s", ts)
        self._timestamps = sorted(self._ensure_utc(ts) for ts in self._timestamps)
        self._prune()

    def _cutoff(self) -> datetime:
        return datetime.now(timezone.utc) - timedelta(hours=self.WINDOW_HOURS)

    def _prune(self) -> None:
        cutoff = self._cutoff()
        self._timestamps = [ts for ts in self._timestamps if ts >= cutoff]

    def count_in_window(self) -> int:
        self._prune()
        return len(self._timestamps)

    def get_timestamps(self) -> list[str]:
        return [ts.isoformat() for ts in sorted(self._timestamps)]

    @staticmethod
    def _ensure_utc(ts: datetime) -> datetime:
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)

    def _seconds_until_slot(self) -> float:
        if self.limit <= 0 or not self._timestamps:
            return 0.0
        oldest = min(self._timestamps)
        ready_at = self._ensure_utc(oldest) + timedelta(hours=self.WINDOW_HOURS)
        return max(0.0, (ready_at - datetime.now(timezone.utc)).total_seconds())

    async def before_request(self) -> None:
        if self.limit <= 0:
            return
        while self.count_in_window() >= self.limit:
            sleep_seconds = self._seconds_until_slot()
            logging.info(
                "Daily search limit reached (%d/%d in 24h). Sleeping %.0f seconds...",
                self.count_in_window(),
                self.limit,
                sleep_seconds,
            )
            await asyncio.sleep(sleep_seconds)

    def record_request(self) -> None:
        self._timestamps.append(datetime.now(timezone.utc))
        self._prune()


class ProgressTracker:
    """Tracks processed query indices and seen chat links so a run can resume."""

    def __init__(
        self,
        path: str | Path,
        output_path: str | Path,
        resume: bool,
        daily_search_limit: int = 200,
    ) -> None:
        self.path = Path(path)
        self.output_path = Path(output_path)
        self.done_indices: set[int] = set()
        self.seen_links: set[str] = set()
        self.dirty = False
        self.rate_limiter = DailySearchLimiter([], daily_search_limit)
        if resume and self.path.exists():
            self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.done_indices = set(data.get("done_indices", []))
            self.seen_links = set(data.get("seen_links", []))
            timestamps = data.get("search_timestamps", [])
            self.rate_limiter = DailySearchLimiter(timestamps, self.rate_limiter.limit)
            logging.info(
                "Loaded progress: %d queries done, %d unique links seen, %d search timestamps",
                len(self.done_indices),
                len(self.seen_links),
                len(self.rate_limiter.get_timestamps()),
            )
        except (json.JSONDecodeError, OSError) as e:
            logging.warning("Could not load progress file %s: %s", self.path, e)

    def save(self, force: bool = False) -> None:
        if not self.dirty and not force:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "done_indices": sorted(self.done_indices),
            "seen_links": sorted(self.seen_links),
            "search_timestamps": self.rate_limiter.get_timestamps(),
        }
        self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        self.dirty = False

    def mark_query_done(self, index: int) -> None:
        self.done_indices.add(index)
        self.dirty = True

    def is_query_done(self, index: int) -> bool:
        return index in self.done_indices

    def is_link_seen(self, link: str) -> bool:
        return link in self.seen_links

    def add_link(self, link: str) -> None:
        self.seen_links.add(link)
        self.dirty = True

    async def before_search_request(self) -> None:
        await self.rate_limiter.before_request()

    def record_search_request(self) -> None:
        self.rate_limiter.record_request()
        self.dirty = True
        self.save()

    def close(self) -> None:
        self.save(force=True)


async def _search_with_retry(client, query: str, limit: int, progress: ProgressTracker | None = None) -> list[Channel]:
    """Run contacts.SearchRequest with one retry for network failures."""

    async def _request() -> object:
        return await client(SearchRequest(q=query, limit=limit))

    async def _retry_after(seconds: float) -> object | None:
        await asyncio.sleep(seconds)
        try:
            return await _request()
        except FloodWaitError as e:
            logging.warning("FloodWait on retry for search '%s': sleeping %s seconds", query, e.seconds)
            await asyncio.sleep(e.seconds)
        except (ConnectionError, OSError, asyncio.TimeoutError) as e:
            logging.warning("Network error on retry for search '%s': %s", query, e)
        return None

    if progress is not None:
        await progress.before_search_request()

    found: object | None = None
    try:
        found = await _request()
    except FloodWaitError as e:
        logging.warning("FloodWait on search '%s': sleeping %s seconds", query, e.seconds)
        found = await _retry_after(e.seconds)
    except (ConnectionError, OSError, asyncio.TimeoutError) as e:
        logging.warning("Network error on search '%s': %s; retrying once", query, e)
        found = await _retry_after(1)

    if found is not None and progress is not None:
        progress.record_search_request()

    return found.chats if found is not None else []


async def search_chats(
    client,
    queries: list[str],
    delay: float,
    limit: int,
    metadata_delay: float,
    output_path: str | Path,
    progress: ProgressTracker,
    stats: SearchStats,
) -> None:
    """Search Telegram for public channels/supergroups matching the given queries.

    Writes results incrementally to `output_path` and saves progress after each query.
    """
    total = len(queries)
    ensure_csv_headers(output_path)

    for index, query in enumerate(queries):
        if progress.is_query_done(index):
            stats.phrases_processed += 1
            continue

        logging.info("[%d/%d] Searching for: %s", index + 1, total, query)
        try:
            chats = await _search_with_retry(client, query, limit, progress=progress)
        except Exception:
            logging.exception("Search failed for query: %s", query)
            stats.errors += 1
            stats.phrases_processed += 1
            progress.mark_query_done(index)
            progress.save()
            continue

        for chat in chats:
            try:
                if not isinstance(chat, Channel) or not chat.megagroup:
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
                if progress.is_link_seen(info.link):
                    continue
                progress.add_link(info.link)
                append_csv_row(output_path, info)
                stats.chats_found += 1

                if metadata_delay > 0:
                    await asyncio.sleep(metadata_delay)
            except Exception:
                logging.exception("Failed to process search result for query '%s'", query)
                stats.errors += 1
                continue

        stats.phrases_processed += 1
        progress.mark_query_done(index)
        progress.save()

        if (index + 1) % 10 == 0:
            logging.info(
                "Progress: %d/%d queries, %d chats found, %d skipped, %d errors",
                index + 1,
                total,
                stats.chats_found,
                stats.skipped,
                stats.errors,
            )

        if delay > 0:
            await asyncio.sleep(delay)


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

    progress = ProgressTracker(args.progress_file, args.output, args.resume, args.daily_search_limit)
    stats = SearchStats()

    def _save_progress(*_args) -> None:
        logging.info("Saving progress before exit...")
        progress.save(force=True)

    signal.signal(signal.SIGINT, _save_progress)
    signal.signal(signal.SIGTERM, _save_progress)

    try:
        async with TelegramClient(session, api_id, api_hash) as client:
            await search_chats(
                client,
                queries,
                args.delay,
                args.limit,
                args.metadata_delay,
                args.output,
                progress,
                stats,
            )
    except SessionPasswordNeededError:
        logging.error(
            "Two-factor authentication is enabled for this account. "
            "Please run an interactive Telethon session first to enter your 2FA password."
        )
        return 1
    finally:
        progress.close()

    stats.log_summary()
    logging.info("Results saved to %s", args.output)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("telethon").setLevel(logging.WARNING)
    raise SystemExit(asyncio.run(main()))
