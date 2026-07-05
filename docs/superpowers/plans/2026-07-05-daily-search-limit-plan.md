# Daily Search Request Limit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a `--daily-search-limit` CLI flag that caps `contacts.SearchRequest` calls to 200 per rolling 24-hour window, pausing execution when the limit is reached and persisting timestamps in `progress.json`.

**Architecture:** Extend `ProgressTracker` to own a new `DailySearchLimiter` instance that stores ISO-8601 UTC timestamps of successful `SearchRequest` calls in `progress.json`. Before each search request, the limiter checks the rolling window and sleeps if needed. The CLI flag is threaded through `main` → `search_chats` → `ProgressTracker` → `_search_with_retry`.

**Tech Stack:** Python 3.12+, Telethon, pytest, pytest-asyncio.

## Global Constraints

- Only `contacts.SearchRequest` calls count toward the daily limit.
- Sliding 24-hour window, not calendar day.
- Timestamps stored inside the existing `progress.json` file.
- Default limit is `200`; `--daily-search-limit` accepts any non-negative integer.
- Zero or negative limit means "unlimited" to avoid accidental lock-up.
- Failed requests are not recorded; successful requests after retry are recorded exactly once.

---

### Task 1: Add `--daily-search-limit` CLI argument

**Files:**
- Modify: `search_chats.py:91-116`
- Test: `tests/test_search_chats.py:82-100`

**Interfaces:**
- Consumes: nothing
- Produces: `argparse.Namespace.daily_search_limit: int` (default 200)

- [ ] **Step 1: Write the failing test**

Append to `tests/test_search_chats.py`:

```python
def test_parse_args_accepts_daily_search_limit():
    args = parse_args(["--daily-search-limit", "50"])
    assert args.daily_search_limit == 50


def test_parse_args_daily_search_limit_defaults_to_200():
    args = parse_args([])
    assert args.daily_search_limit == 200
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_search_chats.py::test_parse_args_accepts_daily_search_limit tests/test_search_chats.py::test_parse_args_daily_search_limit_defaults_to_200 -v`

Expected: FAIL with `AttributeError: 'Namespace' object has no attribute 'daily_search_limit'`

- [ ] **Step 3: Add the CLI argument**

In `search_chats.py`, inside `build_parser()`, after the `--resume` argument add:

```python
    parser.add_argument(
        "--daily-search-limit",
        type=int,
        default=200,
        help="Maximum SearchRequest calls in any rolling 24-hour window (default: 200, 0 disables)",
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_search_chats.py::test_parse_args_accepts_daily_search_limit tests/test_search_chats.py::test_parse_args_daily_search_limit_defaults_to_200 -v`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add search_chats.py tests/test_search_chats.py
git commit -m "feat: add --daily-search-limit CLI argument"
```

---

### Task 2: Extend `ProgressTracker` to load and save `search_timestamps`

**Files:**
- Modify: `search_chats.py:149-200`
- Test: `tests/test_search_chats.py` (add new tests near existing ProgressTracker tests)

**Interfaces:**
- Consumes: nothing new
- Produces:
  - `ProgressTracker.rate_limiter: DailySearchLimiter`
  - `ProgressTracker.__init__(..., daily_search_limit: int = 200)`

- [ ] **Step 1: Create the `DailySearchLimiter` skeleton**

In `search_chats.py`, after `SearchStats` and before `ProgressTracker`, add:

```python
class DailySearchLimiter:
    """Enforces a rolling 24-hour limit on SearchRequest calls."""

    def __init__(self, timestamps: list[str], limit: int) -> None:
        self.limit = limit
        self._timestamps: list[datetime] = []
        for ts in timestamps:
            try:
                self._timestamps.append(datetime.fromisoformat(ts))
            except ValueError:
                logging.warning("Ignoring invalid timestamp in progress: %s", ts)
        self._prune()

    def _prune(self) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        self._timestamps = [ts for ts in self._timestamps if ts >= cutoff]

    def get_timestamps(self) -> list[str]:
        return [ts.isoformat() for ts in sorted(self._timestamps)]

    def before_request(self) -> None:
        # Task 3 fills this in
        pass

    def record_request(self) -> None:
        # Task 3 fills this in
        pass
```

Also add `timedelta` and `timezone` to the `datetime` import at the top:

```python
from datetime import datetime, timedelta, timezone
```

- [ ] **Step 2: Write the failing test for loading timestamps**

Append to `tests/test_search_chats.py`:

```python
def test_progress_tracker_loads_search_timestamps(tmp_path):
    progress_file = tmp_path / "progress.json"
    progress_file.write_text(
        '{"done_indices": [], "seen_links": [], "search_timestamps": ["2026-07-05T10:00:00+00:00"]}',
        encoding="utf-8",
    )
    progress = ProgressTracker(progress_file, tmp_path / "out.csv", resume=True, daily_search_limit=200)
    assert progress.rate_limiter.get_timestamps() == ["2026-07-05T10:00:00+00:00"]
```

- [ ] **Step 3: Run test to verify it fails**

Run: `pytest tests/test_search_chats.py::test_progress_tracker_loads_search_timestamps -v`

Expected: FAIL with `TypeError: ProgressTracker.__init__() got an unexpected keyword argument 'daily_search_limit'`

- [ ] **Step 4: Extend `ProgressTracker`**

Modify `ProgressTracker.__init__` signature and body:

```python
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
```

Update `_load` to read `search_timestamps`:

```python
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
```

Update `save` to persist timestamps:

```python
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
```

Note: `save` currently only writes when dirty. Timestamps change via `record_search_request`, which marks the tracker dirty and persists immediately.

Add wrapper methods to `ProgressTracker` so callers do not need to reach into `rate_limiter` directly:

```python
    async def before_search_request(self) -> None:
        await self.rate_limiter.before_request()

    def record_search_request(self) -> None:
        self.rate_limiter.record_request()
        self.dirty = True
        self.save()
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_search_chats.py::test_progress_tracker_loads_search_timestamps -v`

Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add search_chats.py tests/test_search_chats.py
git commit -m "feat: extend ProgressTracker to load and save search timestamps"
```

---

### Task 3: Implement `DailySearchLimiter` window logic

**Files:**
- Modify: `search_chats.py` (the `DailySearchLimiter` class skeleton from Task 2)
- Test: `tests/test_search_chats.py` (new tests)

**Interfaces:**
- Consumes: `DailySearchLimiter.__init__(timestamps, limit)` from Task 2
- Produces:
  - `DailySearchLimiter.before_request() -> None`
  - `DailySearchLimiter.record_request() -> None`
  - `DailySearchLimiter.count_in_window() -> int`
  - `DailySearchLimiter._seconds_until_slot() -> float`

- [ ] **Step 1: Write the failing tests**

Update the test imports at the top of `tests/test_search_chats.py`:

```python
from datetime import datetime, timedelta, timezone
```

Add `DailySearchLimiter` to the `from search_chats import (...)` block.

Append to `tests/test_search_chats.py`:

```python
from datetime import datetime, timedelta, timezone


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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_search_chats.py::test_daily_search_limiter_prunes_old_timestamps tests/test_search_chats.py::test_daily_search_limiter_records_and_counts tests/test_search_chats.py::test_daily_search_limiter_sleeps_when_limit_reached -v`

Expected: FAIL with `AttributeError: 'DailySearchLimiter' object has no attribute 'count_in_window'` or similar.

- [ ] **Step 3: Implement `DailySearchLimiter` logic**

Replace the skeleton class with:

```python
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

    def _seconds_until_slot(self) -> float:
        if self.limit <= 0 or not self._timestamps:
            return 0.0
        oldest = min(self._timestamps)
        ready_at = oldest + timedelta(hours=self.WINDOW_HOURS)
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_search_chats.py::test_daily_search_limiter_prunes_old_timestamps tests/test_search_chats.py::test_daily_search_limiter_records_and_counts tests/test_search_chats.py::test_daily_search_limiter_sleeps_when_limit_reached -v`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add search_chats.py tests/test_search_chats.py
git commit -m "feat: implement DailySearchLimiter rolling window logic"
```

---

### Task 4: Wire `DailySearchLimiter` into `_search_with_retry`

**Files:**
- Modify: `search_chats.py:203-231`
- Test: `tests/test_search_chats.py` (new test)

**Interfaces:**
- Consumes: `ProgressTracker.before_search_request()` and `ProgressTracker.record_search_request()` from Task 2
- Produces: `_search_with_retry(client, query, limit, progress=None)`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_search_chats.py`:

```python
@pytest.mark.asyncio
async def test_search_with_retry_records_successful_request(tmp_path):
    found = FakeFound([])
    client = FakeClient([found])
    output = tmp_path / "out.csv"
    progress = ProgressTracker(output.with_suffix(".json"), output, resume=False, daily_search_limit=200)
    results = await _search_with_retry(client, "query", 10, progress=progress)
    assert results == []
    assert progress.rate_limiter.count_in_window() == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_search_chats.py::test_search_with_retry_records_successful_request -v`

Expected: FAIL with `TypeError: _search_with_retry() takes 3 positional arguments but 4 were given`

- [ ] **Step 3: Update `_search_with_retry` signature and logic**

Change the function signature:

```python
async def _search_with_retry(client, query: str, limit: int, progress=None) -> list[Channel]:
```

Insert before the first request:

```python
    if progress is not None:
        await progress.before_search_request()
```

Record after a successful first attempt:

```python
    found: object | None = None
    try:
        found = await _request()
        if progress is not None:
            progress.record_search_request()
    except FloodWaitError as e:
        ...
```

And after a successful retry:

```python
    if found is None:
        try:
            found = await _retry()
            if found is not None and progress is not None:
                progress.record_search_request()
        except Exception:
            pass
```

The final function should look like:

```python
async def _search_with_retry(client, query: str, limit: int, progress=None) -> list[Channel]:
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

    if progress is not None:
        await progress.before_search_request()

    found: object | None = None
    try:
        found = await _request()
        if progress is not None:
            progress.record_search_request()
    except FloodWaitError as e:
        logging.warning("FloodWait on search '%s': sleeping %s seconds", query, e.seconds)
        await asyncio.sleep(e.seconds)
        found = await _retry()
        if found is not None and progress is not None:
            progress.record_search_request()
    except (ConnectionError, OSError, asyncio.TimeoutError) as e:
        logging.warning("Network error on search '%s': %s; retrying once", query, e)
        await asyncio.sleep(1)
        found = await _retry()
        if found is not None and progress is not None:
            progress.record_search_request()

    return found.chats if found is not None else []
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_search_chats.py::test_search_with_retry_records_successful_request -v`

Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add search_chats.py tests/test_search_chats.py
git commit -m "feat: wire DailySearchLimiter into _search_with_retry"
```

---

### Task 5: Wire CLI argument through `search_chats` and `main`

**Files:**
- Modify: `search_chats.py:234-387`
- Test: `tests/test_search_chats.py` (`test_main_handles_*` tests and `_run_search` helper)

**Interfaces:**
- Consumes: `args.daily_search_limit` from Task 1, `ProgressTracker.rate_limiter` from Task 2
- Produces: `ProgressTracker(..., daily_search_limit)` constructed with the CLI value in `main`

- [ ] **Step 1: Update `_run_search` helper in tests**

The existing helper constructs `ProgressTracker`. Add `daily_search_limit` there:

```python
async def _run_search(client, queries, results, output, delay=0, metadata_delay=0, daily_search_limit=200):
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
    )
    rows = []
    if output.exists():
        with open(output, "r", encoding="utf-8", newline="") as f:
            rows = list(csv.reader(f))
    return rows, stats
```

- [ ] **Step 2: Update `test_main_*` Namespace objects**

Add `daily_search_limit=200` to both `Namespace(...)` calls in `test_main_handles_missing_queries_file` and `test_main_handles_empty_queries_file`.

- [ ] **Step 3: Wire `progress` into `_search_with_retry` call inside `search_chats`**

`search_chats` already receives a fully constructed `ProgressTracker`, so its signature does not change. Update the call to `_search_with_retry`:

```python
            chats = await _search_with_retry(client, query, limit, progress=progress)
```

- [ ] **Step 4: Update `main` to pass the CLI value**

Change the `ProgressTracker` construction in `main`:

```python
    progress = ProgressTracker(args.progress_file, args.output, args.resume, args.daily_search_limit)
```

The `search_chats` call in `main` stays unchanged.

- [ ] **Step 5: Run the test suite**

Run: `pytest tests/test_search_chats.py -v`

Expected: ALL PASS

- [ ] **Step 6: Commit**

```bash
git add search_chats.py tests/test_search_chats.py
git commit -m "feat: wire daily search limit through search_chats and main"
```

---

### Task 6: Update README documentation

**Files:**
- Modify: `README.md:59-70`

**Interfaces:**
- Consumes: nothing
- Produces: documented `--daily-search-limit` flag

- [ ] **Step 1: Add the new argument to the arguments table**

In `README.md`, add a row to the CLI arguments table:

```markdown
| `--daily-search-limit` | `200` | Максимум поисковых запросов к Telegram API за скользящие 24 часа (`0` — без ограничения) |
```

- [ ] **Step 2: Add a usage example**

Add after the existing examples:

```markdown
# Ограничить поисковые запросы (например, 100 в сутки)
python search_chats.py --daily-search-limit 100
```

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "docs: document --daily-search-limit in README"
```

---

### Task 7: Final verification

**Files:**
- All modified files

**Interfaces:**
- Consumes: all previous tasks
- Produces: green test suite, clean git history

- [ ] **Step 1: Run the full test suite**

Run: `pytest tests/test_search_chats.py -v`

Expected: ALL PASS

- [ ] **Step 2: Run type checks if available**

Run: `python -m py_compile search_chats.py`

Expected: no errors

- [ ] **Step 3: Review git log**

Run: `git log --oneline -7`

Expected: clean, focused commits for each task.

- [ ] **Step 4: Commit any final fixes**

If changes were needed:

```bash
git add -A
git commit -m "fix: address final review feedback"
```

---

## Self-Review

**1. Spec coverage:**
- `--daily-search-limit` CLI flag → Task 1
- Rolling 24-hour window → Task 3
- Only `SearchRequest` counted → Task 4 (records only in `_search_with_retry`)
- Pause when limit reached → Task 3 `before_request`
- Persist in `progress.json` → Task 2 and Task 3 `record_request` (via ProgressTracker save)
- Resume works → Task 2 `_load` reads timestamps
- Default 200 → Task 1 and Task 2
- Zero/negative = unlimited → Task 3 `before_request` checks `limit <= 0`

**2. Placeholder scan:**
- No "TBD", "TODO", or vague instructions.
- Every test step includes concrete code.
- Every implementation step includes concrete code.

**3. Type consistency:**
- `DailySearchLimiter` methods used in Task 4 and Task 5 match definitions in Task 3.
- `_search_with_retry` signature change is reflected in Task 4 and Task 5.
- `ProgressTracker.__init__` signature change is reflected in Task 2 and Task 5.

No issues found.
