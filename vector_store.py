"""Vector store operations using Supabase pgvector + OpenAI embeddings."""

import os

from openai import BadRequestError, OpenAI
from supabase import create_client

from observability import get_logger

SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "text-embedding-3-small")
EMBEDDING_DIMENSIONS = 1536

# Lazy-initialized clients
_openai_client = None
_supabase_client = None


def _get_openai_client():
    global _openai_client
    if _openai_client is None:
        _openai_client = OpenAI()
    return _openai_client


def _get_supabase_client():
    global _supabase_client
    if _supabase_client is None:
        if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
            raise ValueError("SUPABASE_URL and SUPABASE_SERVICE_KEY must be set")
        _supabase_client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)
    return _supabase_client


def get_embedding(text: str) -> list[float]:
    """Generate embedding for text using OpenAI API."""
    client = _get_openai_client()
    response = client.embeddings.create(
        model=EMBEDDING_MODEL,
        input=text,
    )
    return response.data[0].embedding


def retrieve_similar_documents(query: str, max_results: int = 5, match_threshold: float = 0.5) -> list[dict]:
    """Retrieve similar documents from Supabase pgvector.

    Returns list of dicts with keys: text, score, source_uri
    """
    logger = get_logger()

    try:
        embedding = get_embedding(query)
        supabase = _get_supabase_client()

        response = supabase.rpc("match_documents", {
            "query_embedding": embedding,
            "match_count": max_results,
            "match_threshold": match_threshold,
        }).execute()

        results = []
        for row in response.data or []:
            results.append({
                "text": row["content"],
                "score": row["similarity"],
                "source_uri": row.get("source_uri", ""),
            })

        return results
    except Exception as e:
        logger.error(f"Vector retrieval error: {e}")
        return []


def keepalive() -> bool:
    """Issue a cheap query to keep a Free-plan Supabase project from auto-pausing.

    Supabase pauses Free-plan projects that receive too few user queries over a
    7-day window. This project's only organic traffic is one insert per new video
    (~1/day), which is under the threshold — it was paused for 7 weeks in 2026 as
    a result. Calling this on every fetcher run keeps activity comfortably above it.

    Returns:
        True if the query succeeded, False otherwise (never raises).
    """
    logger = get_logger()

    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return False

    try:
        supabase = _get_supabase_client()
        supabase.table("documents").select("id").limit(1).execute()
        return True
    except Exception as e:
        logger.error(f"Supabase keepalive failed: {e}")
        return False


def list_ingested_source_uris() -> set[str]:
    """Return the set of source_uri values already present in the documents table.

    Used to make bulk ingestion idempotent. Raises on failure so callers can
    distinguish "nothing ingested yet" from "could not reach the database" —
    treating an error as an empty set would cause duplicate inserts.
    """
    supabase = _get_supabase_client()

    uris: set[str] = set()
    page = 0
    page_size = 1000

    while True:
        response = (
            supabase.table("documents")
            .select("source_uri")
            .range(page * page_size, page * page_size + page_size - 1)
            .execute()
        )
        if not response.data:
            break
        for row in response.data:
            if row.get("source_uri"):
                uris.add(row["source_uri"])
        page += 1

    return uris


def _openai_problem(error: Exception) -> str:
    """Name an OpenAI failure in a few words for the log."""
    return getattr(error, "code", None) or type(error).__name__


def ingest_document(content: str, source_uri: str, metadata: dict = None, embed: bool = True) -> bool:
    """Save a document in Supabase, with its embedding when OpenAI can make one.

    The embedding only serves the search. When OpenAI fails (no credits, an
    outage) the row is saved without it and add_missing_embeddings() fills it in
    on a later run. Until then the search does not find the document.

    Args:
        content: Document text content
        source_uri: Source path/URI for the document
        metadata: Optional metadata dict
        embed: False saves the row without asking OpenAI

    Returns:
        True if the row was saved, False otherwise
    """
    logger = get_logger()

    embedding = None
    if embed:
        try:
            embedding = get_embedding(content)
        except Exception as e:
            logger.warning(f"No embedding for {source_uri} ({_openai_problem(e)}): saving it without one")

    try:
        _get_supabase_client().table("documents").insert({
            "content": content,
            "embedding": embedding,
            "source_uri": source_uri,
            "metadata": metadata or {},
        }).execute()

        logger.info(f"Saved to Supabase: {source_uri}")
        return True
    except Exception as e:
        logger.error(f"Could not save {source_uri} to Supabase: {e}")
        return False


def add_missing_embeddings(limit: int = 200) -> tuple[int, int]:
    """Make the embeddings of rows that were saved without one.

    Stops at the first failure that would hit every row (no credits, an outage),
    so a long OpenAI problem costs one call per run and one line in the log.

    Returns:
        Tuple of (embeddings added, rows still without one)
    """
    logger = get_logger()
    added = 0

    try:
        supabase = _get_supabase_client()
        rows = (
            supabase.table("documents").select("id,content")
            .is_("embedding", "null").order("id").limit(limit).execute()
        ).data or []

        for row in rows:
            try:
                embedding = get_embedding(row["content"])
            except BadRequestError as e:  # this document only, for example too long
                logger.warning(f"No embedding for document {row['id']} ({_openai_problem(e)})")
                continue
            except Exception as e:
                logger.warning(
                    f"{len(rows) - added} document(s) are in Supabase but not searchable yet: "
                    f"OpenAI failed ({_openai_problem(e)})"
                )
                break
            supabase.table("documents").update({"embedding": embedding}).eq("id", row["id"]).execute()
            added += 1
    except Exception as e:
        logger.error(f"Could not add missing embeddings: {e}")
        return added, -1

    return added, len(rows) - added
