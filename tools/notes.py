"""Note saving tool: markdown files on disk, and a copy in Supabase."""

import json
import logging
import os
import re
from datetime import datetime

from langchain_core.tools import tool as langchain_tool

logger = logging.getLogger(__name__)

PROCESSED_VIDEOS_FILE = "processed_videos.json"


class ProcessedIndexLoadError(Exception):
    """Raised when the processed videos index cannot be loaded from storage.

    This prevents callers from writing back incomplete data that would
    overwrite the existing index.
    """
    pass


def sanitize_filename(title: str) -> str:
    """Convert title to safe filename."""
    safe = re.sub(r'[<>:"/\\|?*]', '', title)
    safe = safe.replace(' ', '_')
    return safe[:100]


def save_to_local(title: str, content: str, directory: str) -> str:
    """Save note to local filesystem."""
    os.makedirs(directory, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{timestamp}_{sanitize_filename(title)}.md"
    filepath = os.path.join(directory, filename)

    with open(filepath, "w", encoding="utf-8") as f:
        f.write(f"# {title}\n\n")
        f.write(f"*Generated: {datetime.now().isoformat()}*\n\n")
        f.write(content)

    return filepath


@langchain_tool
def save_note(
    title: str,
    content: str,
    video_id: str = None,
    channel_id: str = None,
    channel_name: str = None
) -> str:
    """Save a summary or note to storage. Returns the path where the note was saved. For YouTube videos, include video_id, channel_id, and channel_name to track the video as processed.

    Args:
        title: Title for the note
        content: Content of the note (markdown supported)
        video_id: YouTube video ID (optional, for tracking processed videos)
        channel_id: YouTube channel ID (optional, for tracking processed videos)
        channel_name: YouTube channel name (optional, for tracking processed videos)
    """
    if not content:
        return json.dumps({
            "success": False,
            "error": "Note content cannot be empty"
        })

    try:
        path = save_to_local(title, content, os.environ.get("NOTES_LOCAL_DIR", "./notes"))

        # Save to Supabase if configured.
        #
        # This runs BEFORE mark_video_processed so the outcome can be recorded in
        # the index. A failure is deliberately non-fatal — the note is already on
        # disk and re-running the agent would cost another LLM call and create a
        # duplicate note. Instead the failure is recorded so the fetcher's
        # reconcile pass can save just the row later. A missing embedding is not a
        # failure: the row is there, and the reconcile pass adds the embedding.
        vector_ingested = None
        if os.environ.get("SUPABASE_URL"):
            vector_ingested = False
            try:
                from vector_store import ingest_document
                vector_ingested = ingest_document(content, path, metadata={"title": title})
            except Exception as e:
                logger.error(f"Saving {path} to Supabase raised: {e}", exc_info=True)

            if not vector_ingested:
                logger.error(
                    f"{path} is saved on disk but not in Supabase; the next run tries again"
                )

        # Track video as processed if video_id provided
        if video_id:
            mark_video_processed(
                video_id=video_id,
                title=title,
                channel_id=channel_id or "",
                channel_name=channel_name or "",
                note_path=path,
                vector_ingested=vector_ingested
            )

        result = {
            "success": True,
            "path": path
        }
        if vector_ingested is not None:
            result["vector_ingested"] = vector_ingested
            if not vector_ingested:
                result["warning"] = (
                    "Note saved, but its copy in Supabase failed. "
                    "It will be retried automatically; no action needed."
                )

        return json.dumps(result)

    except Exception as e:
        return json.dumps({
            "success": False,
            "error": f"Error saving note: {str(e)}"
        })


# ============================================
# Processed Videos Tracking
# ============================================

def _get_processed_index_path() -> str:
    """Get the path to the processed videos index file."""
    directory = os.environ.get("NOTES_LOCAL_DIR", "./notes")
    return os.path.join(directory, PROCESSED_VIDEOS_FILE)


def load_processed_index() -> dict:
    """Load the processed videos index from storage.

    Returns:
        dict with 'videos' and 'channels' keys

    Raises:
        ProcessedIndexLoadError: If the index cannot be loaded due to a
            transient or unexpected error (NOT a missing file). This prevents
            callers from writing back incomplete data.
    """
    empty_index = {"videos": {}, "channels": {}}

    try:
        return _load_index_from_local()
    except FileNotFoundError:
        return empty_index
    except Exception as e:
        logger.error(f"Failed to load processed index: {e}", exc_info=True)
        raise ProcessedIndexLoadError(
            f"Could not load processed index: {e}"
        ) from e


def _load_index_from_local() -> dict:
    """Load index from local filesystem."""
    path = _get_processed_index_path()

    if not os.path.exists(path):
        raise FileNotFoundError(f"Index file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_processed_index(index: dict) -> None:
    """Save the processed videos index to storage.

    Args:
        index: dict with 'videos' and 'channels' keys
    """
    directory = os.environ.get("NOTES_LOCAL_DIR", "./notes")
    os.makedirs(directory, exist_ok=True)

    path = os.path.join(directory, PROCESSED_VIDEOS_FILE)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=2)


def is_video_processed(video_id: str) -> bool:
    """Check if a video has already been processed.

    Returns True (safe default) if the index cannot be loaded, to prevent
    re-processing on transient errors.

    Args:
        video_id: YouTube video ID

    Returns:
        True if video has been processed or index can't be loaded, False otherwise
    """
    try:
        index = load_processed_index()
    except ProcessedIndexLoadError:
        logger.error(
            f"Assuming video {video_id} is processed: could not load index safely"
        )
        return True
    return video_id in index.get("videos", {})


def mark_video_processed(
    video_id: str,
    title: str,
    channel_id: str,
    channel_name: str,
    note_path: str,
    vector_ingested: bool = None
) -> None:
    """Mark a video as processed in the index.

    Updates existing entry if present (preserves processing_started timestamp
    from when local_fetcher marked it as "processing").

    If the index cannot be loaded (a read error), the write is skipped
    to prevent overwriting the existing index with incomplete data.

    Args:
        video_id: YouTube video ID
        title: Video title
        channel_id: YouTube channel ID
        channel_name: Channel name
        note_path: Path where the note was saved
        vector_ingested: Whether the note is in Supabase, with or without an
            embedding. None means Supabase is not configured.
            False marks the note for retry by the fetcher's reconcile pass.
    """
    try:
        index = load_processed_index()
    except ProcessedIndexLoadError:
        logger.error(
            f"Skipping mark_video_processed for {video_id}: "
            "could not load index safely"
        )
        return

    if "videos" not in index:
        index["videos"] = {}

    # Preserve processing_started timestamp if it exists (set by local_fetcher)
    existing = index["videos"].get(video_id, {})

    index["videos"][video_id] = {
        "processed_at": datetime.now().isoformat(),
        "processing_started": existing.get("processing_started"),
        "status": "processed",
        "title": title,
        "channel_id": channel_id,
        "channel_name": channel_name,
        "note_path": note_path,
        "vector_ingested": vector_ingested
    }

    save_processed_index(index)


def mark_vector_ingested(video_id: str, ingested: bool = True) -> None:
    """Record whether the note of an already-processed video is in Supabase.

    Used by the fetcher's reconcile pass to flip a note from pending to saved
    once a retry succeeds.

    Args:
        video_id: YouTube video ID
        ingested: Whether ingestion has now succeeded
    """
    try:
        index = load_processed_index()
    except ProcessedIndexLoadError:
        logger.error(
            f"Skipping mark_vector_ingested for {video_id}: "
            "could not load index safely"
        )
        return

    entry = index.get("videos", {}).get(video_id)
    if entry is None:
        logger.warning(f"Cannot mark vector ingestion for unknown video {video_id}")
        return

    entry["vector_ingested"] = ingested
    save_processed_index(index)


def get_pending_vector_ingestion() -> list[dict]:
    """Return processed videos whose notes are not yet in Supabase.

    Only entries explicitly marked False are returned. Entries with None
    (Supabase not configured) and pre-existing entries missing the key
    are ignored, so enabling this code on an existing index does not trigger
    a mass re-ingest of notes that are already indexed.

    Returns:
        List of dicts with keys: video_id, note_path, title
    """
    try:
        index = load_processed_index()
    except ProcessedIndexLoadError:
        logger.error("Cannot list pending vector ingestion: index unavailable")
        return []

    pending = []
    for video_id, entry in index.get("videos", {}).items():
        if entry.get("vector_ingested") is False:
            pending.append({
                "video_id": video_id,
                "note_path": entry.get("note_path"),
                "title": entry.get("title", ""),
            })

    return pending


def update_channel_checked(
    channel_id: str,
    channel_name: str,
    channel_url: str,
    last_video_id: str
) -> None:
    """Update the last checked time for a channel.

    If the index cannot be loaded (a read error), the write is skipped
    to prevent overwriting the existing index with incomplete data.

    Args:
        channel_id: YouTube channel ID
        channel_name: Channel name
        channel_url: Channel URL
        last_video_id: ID of the latest video found
    """
    try:
        index = load_processed_index()
    except ProcessedIndexLoadError:
        logger.error(
            f"Skipping update_channel_checked for {channel_id}: "
            "could not load index safely"
        )
        return

    if "channels" not in index:
        index["channels"] = {}

    index["channels"][channel_id] = {
        "name": channel_name,
        "url": channel_url,
        "last_checked": datetime.now().isoformat(),
        "last_video_id": last_video_id
    }

    save_processed_index(index)
