# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

YouTube Analyzer Agent - an AI agent that analyzes YouTube videos by fetching transcripts, generating summaries, saving notes, and sending Slack notifications. Uses LangGraph + ChatAnthropic (direct Anthropic API) with LangChain @tool decorators. Runs on a homelab Docker Compose stack with Supabase Cloud for vector search.

## Development Commands

```bash
# Setup
python -m venv venv && source venv/bin/activate && pip install -r requirements.txt

# Run agent locally (loads .env automatically)
python agent.py "https://www.youtube.com/watch?v=VIDEO_ID"

# Run agent on a channel (checks latest video)
python agent.py "https://www.youtube.com/@ChannelName"

# Docker services
# Only `fetcher` starts by default — everything else is behind a compose profile,
# so `docker compose up -d` (what the deploy runs) brings up the cron fetcher only.
docker compose up -d                                    # fetcher only
docker compose --profile dev up local                   # Interactive local dev (REPL)
docker compose --profile server up server               # HTTP server (port 8080)
docker compose --profile chatbot up -d chatbot          # RAG chatbot (port 8081)
docker compose --profile tunnel up -d cloudflared       # Cloudflare Tunnel
VIDEO_URL="https://..." docker compose --profile tools up analyze  # Single video

# Manually trigger fetcher
docker compose run --rm fetcher python local_fetcher.py

# Ingest existing notes into Supabase vector store (skips already-ingested; --force to override)
python ingest_notes.py [notes_directory] [--dry-run] [--force]

# Frontend dev
cd frontend && npm run dev  # port 5173, proxies /api/* to localhost:8081
```

## Testing

`python -m pytest tests` runs a video from the channel to the note, Supabase and Slack, with the real client libraries
against a stand-in server (`tests/conftest.py`). The `Checks` workflow runs it inside the
fetcher image on pull requests. Everything else is tested by hand against real YouTube URLs.

## Architecture

### Agent Loop Pattern
The agent in `agent.py` uses LangGraph's `create_react_agent` with `ChatAnthropic`:

1. `SYSTEM_PROMPT` defines the agent's behavior and workflow
2. `ALL_TOOLS` (from `tools/__init__.py`) provides LangChain `@tool`-decorated functions
3. `create_react_agent(model, tools)` handles the tool-calling loop automatically

### Tools
Current tools in `tools/` — each uses LangChain `@tool` decorator and returns JSON strings:
- `youtube.py` - `get_transcript`: Fetch video transcript and metadata via `youtube-transcript-api`
- `channel.py` - `get_latest_channel_video`: Get latest video from a channel via RSS feed (filters out Shorts < 90s)
- `notes.py` - `save_note`: Save analysis to disk, track processed videos, save a copy in Supabase
- `slack.py` - `send_slack_notification`: Send Block Kit formatted notifications

Helper functions (exported from `tools/__init__.py` but NOT in `ALL_TOOLS` — used by fetcher, not the LLM):
- `is_video_processed()` - Check if video already processed (prevents duplicates)
- `mark_video_processed()` - Mark video as processed
- `update_channel_checked()` - Track last channel check timestamp

### Fetcher Architecture
YouTube blocks transcript requests from cloud IPs. The fetcher runs on a homelab server with a residential IP.

1. **Local Fetcher** (`local_fetcher.py` + `Dockerfile.fetcher`): Runs on home server via Docker cron, fetches transcripts and runs the agent directly in-process via `run_agent_with_transcript()`
2. **Deployment**: GitHub Actions deploys to home server via Tailscale SSH (see `.github/workflows/deploy.yml`)

**Important**: When `run_agent_with_transcript()` is called, the `get_transcript` tool is filtered out of the available tools list. This prevents the LLM from attempting to re-fetch the transcript. Prompt instructions alone were unreliable—removing the tool entirely is the robust solution.

### Vector Store (Supabase pgvector)
Notes are indexed for semantic search in Supabase Cloud:

- **Embeddings**: OpenAI `text-embedding-3-small` (1536 dimensions)
- **Storage**: Supabase PostgreSQL with pgvector extension
- **Auto-ingest**: `save_note()` tool automatically ingests into vector store when `SUPABASE_URL` is configured
- **Retrieval**: `vector_store.retrieve_similar_documents()` calls Supabase RPC `match_documents`
- **Bulk ingest**: `python ingest_notes.py` for migrating existing notes (idempotent — skips rows already present)
- **Schema**: See `supabase_schema.sql` — run in Supabase SQL editor to set up

**A summary reaches Supabase even when OpenAI fails.** The embedding only serves the search,
so `ingest_document()` saves the row without one, and `add_missing_embeddings()` fills it in
on a later run. It stops at the first failure that would hit every row, so having no OpenAI
credits costs one call and one log line per run. Rows without an embedding are not found by
the search.

**Supabase failures are recorded and retried, not swallowed.** They are non-fatal by design
(the note is already on disk, and re-running the agent would cost another LLM call and
duplicate the note). `save_note()` records in `processed_videos.json`, as `vector_ingested`,
whether the row is in Supabase, and `local_fetcher.reconcile_vector_store()` saves the ones
marked `False` on every run. Entries missing the key entirely are ignored, so this never
triggers a mass re-ingest of an existing index.

**Free-plan pause guard**: `vector_store.keepalive()` runs on every fetcher tick.
Supabase pauses Free-plan projects receiving too few queries over 7 days; organic traffic
here is ~1 insert/day, which is below the threshold — the project was paused for 7 weeks
in 2026 as a result, silently dropping 39 notes. Remove this only if the project moves to
a paid plan.

### RAG Chatbot
A standalone chatbot that queries video summaries via Supabase pgvector.

**Currently spun down** — the `chatbot` service sits behind the `chatbot` compose profile
and is not started by the deploy. Bring it up with
`docker compose --profile chatbot up -d chatbot`.

**Architecture**: Retrieve (Supabase) + ChatAnthropic pattern:
1. `chatbot.py` — Core logic: `retrieve_documents()` calls `vector_store.retrieve_similar_documents()`, then `chat()`/`chat_stream()` uses `ChatAnthropic`
2. `chatbot_server.py` — FastAPI server (port 8081) with `/api/chat` and `/api/chat/stream` SSE endpoints
3. `frontend/` — React (Vite) chat UI with SSE streaming and source citations

**Docker**: `docker-compose up chatbot` runs on port 8081.

**External access**: Cloudflare Tunnel via `cloudflared` service in Docker Compose. Configure in Cloudflare dashboard: `chatbot.yourdomain.com` → `http://chatbot:8081`

### Adding New Tools
1. Create `tools/my_tool.py` with:
   - A function decorated with `@tool` from `langchain_core.tools`
   - Function must return a JSON string (`json.dumps(result)`)
   - Docstring becomes the tool description for the LLM
2. Export in `tools/__init__.py`: add the tool function to `ALL_TOOLS` list
3. No dispatch code needed — LangGraph auto-dispatches to `@tool` functions

### Key Implementation Notes
- **LLM via Anthropic API**: Agent uses `ChatAnthropic` (LangChain) with direct Anthropic API key
- **YouTube Transcript API v1.2.3+**: Uses instance-based API: `YouTubeTranscriptApi().fetch(video_id)`
- **Video metadata**: Fetched via YouTube oembed API (no API key needed)
- **Slack**: Uses Block Kit formatting, not markdown
- **Processed video tracking**: `processed_videos.json` in notes directory prevents duplicate processing
- **Observability**: Stdout logging only via `observability.py`'s `get_logger()`

## Entry Points

| Entry Point | Use Case |
|-------------|----------|
| `agent.py` | CLI - direct execution with video URL or channel URL |
| `server.py` | FastAPI HTTP server with `/analyze` endpoint |
| `chatbot_server.py` | FastAPI chatbot server (port 8081) |
| `local_fetcher.py` | Cron-based fetcher for home server deployment |
| `run_local.py` | Interactive REPL loop for testing multiple URLs |
| `run_scheduled.py` | Scheduled channel monitoring (reads `MONITOR_CHANNEL_URLS`) |
| `ingest_notes.py` | Bulk ingest notes into Supabase vector store |

## CI/CD

GitHub Actions workflows in `.github/workflows/`:
- **`checks.yml`** — On pull requests: builds every image, runs the tests in the fetcher image, and opens the chatbot and the API.
- **`deploy.yml`** — Deploys to homelab via Tailscale SSH: syncs code via rsync, rebuilds the fetcher, then runs `local_fetcher.py --check` in it, which asks Claude, YouTube and Supabase one question each. Triggered on push to main, except for files the server does not run.

Dependencies are pinned: `requirements.in` holds the direct ones, `requirements.txt` is the lock `uv pip compile` writes from it. `renovate.json` and `.factory/risk.md` say how updates arrive and which ones the software-factory agent may merge.

## Environment Variables

Required:
- `ANTHROPIC_API_KEY` - Anthropic API key for LLM (agent + chatbot)

Required for chatbot:
- `SUPABASE_URL` - Supabase project URL
- `SUPABASE_SERVICE_KEY` - Supabase service role key
- `OPENAI_API_KEY` - OpenAI API key for embeddings

Optional:
- `SLACK_WEBHOOK_URL` - Slack webhook for notifications
- `NOTES_LOCAL_DIR` - Directory for local notes (default: `./notes`)
- `CLAUDE_MODEL` - Anthropic model ID (default: `claude-sonnet-4-6`)
- `CHATBOT_MODEL_ID` - Anthropic model for chatbot (default: `claude-sonnet-4-6`)
- `MONITOR_CHANNEL_URLS` - Comma-separated channel URLs for scheduled monitoring
- `KB_MAX_RESULTS` - Max retrieval results per query (default: `5`)
- `EMBEDDING_MODEL` - OpenAI embedding model (default: `text-embedding-3-small`)
- `CLOUDFLARE_TUNNEL_TOKEN` - Cloudflare Tunnel token for external access
- `LOG_LEVEL` - Logging level (default: `INFO`)
