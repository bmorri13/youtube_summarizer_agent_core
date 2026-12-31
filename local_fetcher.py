#!/usr/bin/env python3
"""Local transcript fetcher — fetches transcripts and runs agent directly.

Runs on a homelab server (inside Docker) to bypass YouTube transcript
blocking that affects cloud IPs. Fetches transcripts locally and processes
them in-process via the agent.

    python local_fetcher.py            one pass over the channels (cron runs this)
    python local_fetcher.py --check    ask each service a question, change nothing
"""

import os
import sys
import time

from dotenv import load_dotenv
load_dotenv()

from anthropic import Anthropic
from youtube_transcript_api import RequestBlocked, YouTubeTranscriptApi

from agent import CLAUDE_MODEL, run_agent_with_transcript
from tools import (
    get_pending_vector_ingestion,
    is_video_processed,
    mark_vector_ingested,
)
from tools.notes import load_processed_index
from tools.channel import _get_latest_channel_video_impl as get_latest_channel_video


def reconcile_vector_store() -> None:
    """Bring Supabase up to date with the notes on disk.

    1. Notes that could not be saved (Supabase was down) are saved now. A failure
       is non-fatal when the note is made, because running the agent again would
       cost another LLM call and a duplicate note.
    2. Rows saved without an embedding (OpenAI was down or out of credits) get one.
    """
    if not os.environ.get("SUPABASE_URL"):
        return

    from vector_store import add_missing_embeddings, ingest_document, list_ingested_source_uris

    pending = get_pending_vector_ingestion()
    if pending:
        print(f"Saving {len(pending)} waiting note(s) to Supabase...")
        try:
            saved = {os.path.basename(uri) for uri in list_ingested_source_uris()}
        except Exception as e:
            print(f"  Supabase cannot be read, trying again on the next run ({e})")
            return

        for item in pending:
            note_path = item.get("note_path")

            if not note_path or not os.path.exists(note_path):
                print(f"  Skipping {item['video_id']}: note file missing ({note_path})")
                continue

            # The row can be there already when only the answer to the insert was lost
            if os.path.basename(note_path) not in saved:
                try:
                    with open(note_path, "r", encoding="utf-8") as f:
                        content = f.read()
                except OSError as e:
                    print(f"  Skipping {item['video_id']}: cannot read note ({e})")
                    continue

                if not ingest_document(content, note_path, metadata={"title": item.get("title", "")}, embed=False):
                    print(f"  Still failing: {os.path.basename(note_path)}")
                    continue

            mark_vector_ingested(item["video_id"], True)
            print(f"  Saved: {os.path.basename(note_path)}")

    added, _ = add_missing_embeddings()
    if added:
        print(f"Made {added} note(s) searchable")


def fetch_and_process(channel_url: str) -> bool:
    """Fetch latest video transcript and run agent to process it.

    Args:
        channel_url: YouTube channel URL to check for new videos

    Returns:
        True if processing was successful or video was already processed
    """
    print(f"Checking channel: {channel_url}")

    # 1. Get latest video from channel
    video_info = get_latest_channel_video(channel_url)

    if not video_info["success"]:
        print(f"  Failed to get video: {video_info.get('error')}")
        return False

    video_id = video_info["video_id"]

    # Check if already processed
    if is_video_processed(video_id):
        print(f"  Already processed: {video_info['title']}")
        return True

    print(f"  New video: {video_info['title']}")

    # 2. Fetch transcript locally (uses your home IP - not blocked!)
    try:
        ytt_api = YouTubeTranscriptApi()
        transcript_data = ytt_api.fetch(video_id)
        transcript_text = " ".join([t.text for t in transcript_data])
        print(f"  Transcript fetched: {len(transcript_text)} chars")
    except Exception as e:
        print(f"  Failed to fetch transcript: {e}")
        return False

    # 3. Run agent directly (in-process)
    try:
        result = run_agent_with_transcript(
            video_url=video_info["video_url"],
            video_id=video_id,
            video_title=video_info["title"],
            channel_id=video_info["channel_id"],
            channel_name=video_info["channel_name"],
            transcript=transcript_text,
        )
        print(f"  Agent completed successfully")
        return True
    except Exception as e:
        print(f"  Agent error: {e}")
        return False


def check(attempts: int = 3, pause: float = 10) -> bool:
    """Ask Claude, Supabase and YouTube one question each, with the live settings.

    The deploy runs this in the new container. It summarizes nothing, posts nothing and
    writes nothing. Slack is left out: every way to ask it posts a message.
    """
    def claude():
        return Anthropic().models.retrieve(CLAUDE_MODEL).id

    def supabase():
        from vector_store import keepalive
        if not keepalive():
            raise RuntimeError("the documents table cannot be read")
        return "the documents table answers"

    def youtube():
        # Videos that had a transcript before, so a failure is not about the video
        videos = list(load_processed_index().get("videos", {}))[-3:]
        if not videos:
            return "skipped, no video was processed yet"
        for i, video_id in enumerate(videos, 1):
            try:
                return f"{len(YouTubeTranscriptApi().fetch(video_id))} lines of transcript"
            except RequestBlocked:
                return "WARNING: YouTube is blocking this address, which no version of the app can fix"
            except Exception:
                if i == len(videos):
                    raise

    questions = [("Claude", claude), ("YouTube", youtube)]
    if os.environ.get("SUPABASE_URL"):
        questions.append(("Supabase", supabase))

    passed = True
    for name, question in questions:
        for attempt in range(1, attempts + 1):
            try:
                print(f"{name}: {question()}")
                break
            except Exception as e:
                if attempt == attempts:
                    print(f"{name}: FAILED: {type(e).__name__}: {str(e)[:300]}")
                    passed = False
                else:
                    time.sleep(pause)
    return passed


def main():
    """Main entry point."""
    channels_str = os.getenv("MONITOR_CHANNEL_URLS", "")

    if not channels_str:
        print("Error: MONITOR_CHANNEL_URLS environment variable not set")
        sys.exit(1)

    channels = [c.strip() for c in channels_str.split(",") if c.strip()]

    if not channels:
        print("Error: No channels configured")
        sys.exit(1)

    # Keep the Free-plan Supabase project from auto-pausing for low activity.
    # Runs first so it happens even if channel processing fails.
    if os.environ.get("SUPABASE_URL"):
        from vector_store import keepalive
        if not keepalive():
            print("  Warning: Supabase keepalive query failed")

    # Catch up on whatever an earlier run could not save or index.
    reconcile_vector_store()

    print(f"Processing {len(channels)} channel(s)...")

    success_count = 0
    for channel_url in channels:
        if fetch_and_process(channel_url):
            success_count += 1

    print(f"\nDone: {success_count}/{len(channels)} channels processed successfully")


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        sys.exit(0 if check() else 1)
    main()
