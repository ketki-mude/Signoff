"""Cognee memory for Signoff.

One Cognee dataset per source. Each seed item is stored as its own document whose
first line is "ID: <id>", so every recall result can be traced back to an item ID.
Every read goes to Cognee at call time; nothing here caches recall results.
Storage lives in .cache/cognee/ (see signoff/config.py), so memory survives restarts.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import re
from pathlib import Path

from pydantic import BaseModel, Field

from signoff.config import DATA_DIR, llm_key_present, setup_env
from signoff.models import SignoffError

# dataset -> (evidence type, source file patterns under data/)
SOURCES: dict[str, tuple[str, list[str]]] = {
    "incidents": ("incident", ["incident_note.md"]),
    "tickets": ("ticket", ["support_ticket.md"]),
    "standards": ("standard", ["standards.md"]),
    "signoffs": ("precedent", ["past_signoffs.md"]),
    "checkpoints": ("checkpoint", ["checkpoints/*.md"]),
}
TYPE_TO_DATASET = {kind: name for name, (kind, _) in SOURCES.items()}

# Item IDs: INC-104, TCK-311, STD-2, P12 / P-13, Entire checkpoint IDs (ULID or 12 hex).
ITEM_ID = r"(?:INC|TCK|STD)-\d+|P-?\d+|[0-7][0-9A-HJKMNP-TV-Z]{25}|[0-9a-f]{12}"
_ID_RE = re.compile(rf"\b(?:{ITEM_ID})\b")
_SECTION_RE = re.compile(rf"^##\s+(?P<id>{ITEM_ID})\s*(?:[—–:-]\s*)?(?P<title>.*)$")
_DOC_FIELD_RE = re.compile(r"^(ID|Type|Title|Related):[ \t]*(.*)$", re.MULTILINE)


class MemoryItem(BaseModel):
    id: str
    type: str  # incident | ticket | standard | precedent | checkpoint
    title: str = ""
    text: str = ""
    related: list[str] = Field(default_factory=list)
    score: float | None = None  # Cognee vector distance from the query: lower is closer


NO_ANSWER = "NO_ANSWER"
_ANSWER_PROMPT = (
    "Answer the question using only the provided context. Mention the item IDs "
    "(such as INC-104, STD-2, P12) that support your answer. If the context does not "
    f"contain the answer, reply with exactly {NO_ANSWER}."
)


# --- documents --------------------------------------------------------------


def find_ids(text: str) -> list[str]:
    """Item IDs mentioned in text, in order of first appearance."""
    return list(dict.fromkeys(_ID_RE.findall(text or "")))


def _split_related(line: str) -> list[str]:
    return [part.strip() for part in line.split(",") if part.strip()]


def parse_markdown(text: str, kind: str, fallback_id: str = "") -> list[MemoryItem]:
    """Split a seed file into items: one per '## <ID> — <title>' section.

    A file without such sections (e.g. an organizer starter file or a checkpoint
    excerpt) becomes one item; its ID is the first ID found in the text.
    """
    items: list[MemoryItem] = []
    current: dict | None = None
    for line in text.splitlines():
        match = _SECTION_RE.match(line.strip())
        if match:
            if current:
                items.append(_finish(current, kind))
            current = {"id": match["id"], "title": match["title"].strip(), "lines": []}
        elif current is not None:
            current["lines"].append(line)
    if current:
        items.append(_finish(current, kind))
    if items:
        return items

    stripped = text.strip()
    if not stripped:
        return []
    ids = find_ids(stripped)
    item_id = ids[0] if ids else fallback_id
    if not item_id:
        return []
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    heading = next((ln for ln in lines if ln.startswith("#")), lines[0])
    first = heading.lstrip("#").strip()
    return [_finish({"id": item_id, "title": first, "lines": stripped.splitlines()}, kind)]


def _finish(current: dict, kind: str) -> MemoryItem:
    body, related = [], []
    for line in current["lines"]:
        if line.strip().lower().startswith("related:"):
            related = _split_related(line.split(":", 1)[1])
        else:
            body.append(line)
    return MemoryItem(id=current["id"], type=kind, title=current["title"],
                      text="\n".join(body).strip(), related=related)


def to_document(item: MemoryItem) -> str:
    """The text stored in Cognee for one item. The ID line comes first."""
    return (
        f"ID: {item.id}\nType: {item.type}\nTitle: {item.title}\n"
        f"Related: {', '.join(item.related)}\n\n{item.text}\n"
    )


def parse_document(text: str, dataset: str | None = None) -> MemoryItem | None:
    """Read back an item from recalled text. None if the text has no ID header."""
    fields: dict[str, str] = {}
    for key, value in _DOC_FIELD_RE.findall(text or ""):
        fields.setdefault(key, value.strip())
    item_id = fields.get("ID", "")
    if not re.fullmatch(ITEM_ID, item_id):
        return None
    kind = fields.get("Type") or (SOURCES[dataset][0] if dataset in SOURCES else "")
    body = text.split("\n\n", 1)[1].strip() if "\n\n" in text else ""
    return MemoryItem(id=item_id, type=kind, title=fields.get("Title", ""), text=body,
                      related=_split_related(fields.get("Related", "")))


def seed_items(dataset: str) -> list[MemoryItem]:
    """Items from the seed files of one dataset (local files, used only for loading)."""
    kind, patterns = SOURCES[dataset]
    items: list[MemoryItem] = []
    for pattern in patterns:
        for path in sorted(DATA_DIR.glob(pattern)):
            items += parse_markdown(path.read_text(encoding="utf-8"), kind, fallback_id=path.stem)
    return items


# --- Cognee calls -----------------------------------------------------------


def _cognee():
    setup_env()
    import cognee  # imported after setup_env() so it reads our settings

    from signoff.config import COGNEE_DIR

    cognee.config.system_root_directory(str(COGNEE_DIR / "system"))
    cognee.config.data_root_directory(str(COGNEE_DIR / "data"))
    try:
        import litellm

        litellm.suppress_debug_info = True  # keeps LiteLLM's help banners out of CLI output
    except ImportError:
        pass
    return cognee


def _require_key() -> None:
    if not llm_key_present():
        raise SignoffError("LLM_API_KEY is empty. Add your key to .env (see .env.example).")


COGNEE_TIMEOUT_SECONDS = 600  # a full load takes ~90 s, a sign-off's improve() ~50 s
_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


def _cognee_loop() -> asyncio.AbstractEventLoop:
    """One event loop for every Cognee call in this process, running in a background thread.

    Cognee keeps asyncio objects (locks, semaphores, DB engines) that are bound to the loop they were
    first used on. asyncio.run() starts a new loop per call, which works once per CLI process but fails
    on the second call in a long-running server ("... is bound to a different event loop").
    """
    global _loop
    with _loop_lock:
        if _loop is None or _loop.is_closed():
            loop = asyncio.new_event_loop()
            threading.Thread(target=loop.run_forever, name="cognee-loop", daemon=True).start()
            _loop = loop
        return _loop


def _run(coro, action: str):
    try:
        future = asyncio.run_coroutine_threadsafe(coro, _cognee_loop())
        try:
            return future.result(timeout=COGNEE_TIMEOUT_SECONDS)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise SignoffError(f"Cognee {action} took longer than {COGNEE_TIMEOUT_SECONDS} s.") from None
    except SignoffError:
        raise
    except Exception as exc:  # any Cognee/LLM failure becomes a readable error
        detail = str(exc).strip().splitlines()[0][:300] if str(exc).strip() else ""
        raise SignoffError(f"Cognee {action} failed ({type(exc).__name__}). {detail}".strip()) from exc


async def _existing_datasets(cognee) -> set[str]:
    # Creates Cognee's databases on first use (idempotent; remember() does the same).
    from cognee.modules.engine.operations.setup import setup

    await setup()
    return {d.name for d in await cognee.datasets.list_datasets()}


async def _load(datasets: list[str]) -> dict[str, int]:
    cognee = _cognee()
    existing = await _existing_datasets(cognee)
    counts: dict[str, int] = {}
    for dataset in datasets:
        items = seed_items(dataset)
        if dataset in existing:
            await cognee.forget(dataset=dataset)
        if items:
            await cognee.remember([to_document(i) for i in items], dataset_name=dataset)
        counts[dataset] = len(items)
    return counts


def load_all() -> dict[str, int]:
    """Reset every dataset to the seed files in data/. Returns items loaded per dataset.

    This is the demo reset: precedents added by sign-offs since the last load are removed.
    """
    _require_key()
    return _run(_load(list(SOURCES)), "load")


def load_dataset(dataset: str) -> int:
    """Reload one dataset from its seed files, leaving the others (and sign-offs) untouched."""
    if dataset not in SOURCES:
        raise SignoffError(f"Unknown dataset '{dataset}'.")
    _require_key()
    return _run(_load([dataset]), "load")[dataset]


def rank_results(results, top_k: int) -> list[MemoryItem]:
    """Recall results -> items, best (lowest distance) first, one per ID, across datasets."""
    best: dict[str, MemoryItem] = {}
    for result in results:
        item = parse_document(getattr(result, "text", ""), getattr(result, "dataset_name", None))
        if not item:
            continue
        score = getattr(result, "score", None)
        item.score = float(score) if isinstance(score, (int, float)) else None
        kept = best.get(item.id)
        if kept is None or _distance(item) < _distance(kept):
            best[item.id] = item
    return sorted(best.values(), key=_distance)[:top_k]


def _distance(item: MemoryItem) -> float:
    return item.score if item.score is not None else float("inf")


async def _recall_many(queries: list[str], datasets: list[str] | None, top_k: int) -> list[list[MemoryItem]]:
    cognee = _cognee()
    from cognee import SearchType

    wanted = [d for d in (datasets or list(SOURCES)) if d in SOURCES]
    existing = await _existing_datasets(cognee)
    names = [d for d in wanted if d in existing]
    out: list[list[MemoryItem]] = []
    for query in queries:
        if not names:
            out.append([])
            continue
        # Cognee returns up to top_k per dataset; rank_results merges and re-cuts globally.
        results = await cognee.recall(query, query_type=SearchType.CHUNKS, datasets=names, top_k=top_k)
        out.append(rank_results(results, top_k))
    return out


async def _recall(query: str, datasets: list[str] | None, top_k: int) -> list[MemoryItem]:
    return (await _recall_many([query], datasets, top_k))[0]


def recall(query: str, datasets: list[str] | None = None, top_k: int = 5) -> list[MemoryItem]:
    """Live Cognee recall: stored items (with IDs) closest to the query, best first."""
    return recall_many([query], datasets, top_k)[0]


def recall_many(queries: list[str], datasets: list[str] | None = None, top_k: int = 5) -> list[list[MemoryItem]]:
    """Live Cognee recall for several queries in one Cognee session (one list per query)."""
    if not queries or any(not (q or "").strip() for q in queries):
        raise SignoffError("Recall needs a non-empty query.")
    _require_key()
    return _run(_recall_many(queries, datasets, top_k), "recall")


async def _answer(question: str, datasets: list[str] | None) -> tuple[list[tuple[str, str]], list[MemoryItem]]:
    cognee = _cognee()
    from cognee import SearchType

    items = await _recall(question, datasets, top_k=5)
    # Ask the graphs of the datasets holding the 3 closest items. Cognee answers per dataset.
    names = list(dict.fromkeys(TYPE_TO_DATASET[i.type] for i in items[:3] if i.type in TYPE_TO_DATASET))
    if not names:
        return [], items
    results = await cognee.recall(question, query_type=SearchType.GRAPH_COMPLETION, datasets=names,
                                  system_prompt=_ANSWER_PROMPT)
    answers = []
    for r in results:
        text = str(getattr(r, "text", "") or "").strip()
        if text and NO_ANSWER not in text:
            answers.append((getattr(r, "dataset_name", None) or "?", text))
    return answers, items


def answer(question: str, datasets: list[str] | None = None) -> tuple[list[tuple[str, str]], list[MemoryItem]]:
    """Graph-completion answers from Cognee, one per relevant dataset, plus the recalled items.

    Returns ([(dataset, answer_text)], items). Datasets whose graph lacks the answer are dropped.
    """
    if not (question or "").strip():
        raise SignoffError("Ask a question, e.g. 'What caused INC-104 and which standard applies?'")
    _require_key()
    return _run(_answer(question, datasets), "answer")


async def _stored_items(dataset: str) -> list[MemoryItem]:
    cognee = _cognee()
    from signoff.config import COGNEE_DIR

    datasets = {d.name: d for d in await cognee.datasets.list_datasets()} if dataset in await _existing_datasets(cognee) else {}
    if dataset not in datasets:
        return []
    root = (COGNEE_DIR / "data").resolve()
    items: list[MemoryItem] = []
    for data in await cognee.datasets.list_data(datasets[dataset].id):
        location = str(getattr(data, "raw_data_location", "") or "")
        path = Path(location.removeprefix("file://")).resolve()
        if root not in path.parents or not path.is_file():
            continue  # only read documents inside Cognee's own data folder
        item = parse_document(path.read_text(encoding="utf-8"), dataset)
        if item:
            items.append(item)
    return items


def stored_items(dataset: str) -> list[MemoryItem]:
    """Every document Cognee holds in one dataset, read back from Cognee's storage."""
    if dataset not in SOURCES:
        raise SignoffError(f"Unknown dataset '{dataset}'.")
    return _run(_stored_items(dataset), "read")


async def _add_precedent(item: MemoryItem) -> None:
    cognee = _cognee()
    await cognee.remember([to_document(item)], dataset_name="signoffs")


def add_precedent(item: MemoryItem) -> None:
    """Store a human-approved decision as a precedent in the signoffs dataset."""
    if item.type != "precedent" or not re.fullmatch(r"P-?\d+", item.id):
        raise SignoffError("A precedent needs type 'precedent' and an ID like P-13.")
    _require_key()
    _run(_add_precedent(item), "add precedent")


async def _improve(dataset: str) -> str:
    cognee = _cognee()
    result = await cognee.improve(dataset=dataset)
    return str(result)


def improve(dataset: str = "signoffs") -> str:
    """Run Cognee's self-improvement loop over one dataset (feedback -> better graph)."""
    if dataset not in SOURCES:
        raise SignoffError(f"Unknown dataset '{dataset}'.")
    _require_key()
    return _run(_improve(dataset), "improve")
