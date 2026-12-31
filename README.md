# YouTube Analyzer Agent

Watches YouTube channels. For each new video it reads the transcript, has Claude summarize it,
saves the summary as a note and in Supabase, and posts it to Slack.

It runs as one container, `youtube-fetcher`, on a home server, because YouTube blocks transcript
requests from cloud addresses.

## How it works

Every 30 minutes `local_fetcher.py`:

1. Sends Supabase a small query, so the free project is not paused.
2. Saves to Supabase whatever an earlier run could not, and adds missing search data.
3. Finds the latest video of each channel, skipping Shorts and videos it has already done.
4. Fetches the transcript and runs the agent (`agent.py`, LangGraph with Claude), which writes the
   note and sends the Slack message.

| Where | What |
|-------|------|
| `notes/` | One markdown file per video, and `processed_videos.json`, the list of finished videos |
| Supabase, table `documents` | A copy of each summary, with an OpenAI embedding for the search |
| Slack | A message per video |

If OpenAI fails, the summary is still saved in Supabase. Only the search has to wait: the embedding
is added on a later run. If Supabase fails, the note on disk is saved there on a later run.

## Set up

```bash
cp .env.example .env    # then fill in the keys
docker compose up -d    # starts the fetcher only
```

| Variable | Needed for |
|----------|------------|
| `ANTHROPIC_API_KEY` | The summaries (required) |
| `MONITOR_CHANNEL_URLS` | The channels to watch, separated by commas (required by the fetcher) |
| `SLACK_WEBHOOK_URL` | Slack messages. Or `SLACK_BOT_TOKEN` with `SLACK_DEFAULT_CHANNEL` |
| `SUPABASE_URL`, `SUPABASE_SERVICE_KEY` | The copy in Supabase. Run `supabase_schema.sql` there first |
| `OPENAI_API_KEY` | The search |

`.env.example` lists the optional ones.

## Other ways to run it

These are off by default.

```bash
python agent.py "https://www.youtube.com/watch?v=VIDEO_ID"    # one video, or a channel URL
docker compose --profile dev up local                         # type in URLs
docker compose --profile server up server                     # HTTP API on port 8080
docker compose --profile chatbot up -d chatbot                # chat about the summaries, port 8081
docker compose run --rm fetcher python local_fetcher.py       # run the fetcher now
```

## Deploy

A push to `main` deploys: GitHub Actions copies the code to the server over Tailscale, rebuilds the
fetcher, and has the new container ask Claude, YouTube and Supabase one question each. If the build
fails, the old container keeps running. The `notes/` folder stays as it is.

To ask those questions yourself: `docker exec youtube-fetcher python local_fetcher.py --check`. It
summarizes nothing and posts nothing.

Pull requests build every image and run the tests. To run the tests yourself:

```bash
pip install -r requirements.txt -r requirements-test.txt
python -m pytest tests
```

## Updates

Renovate opens a pull request for new versions, once a week for the small ones. The
software-factory agent reads each one, merges the low-risk ones, checks the deploy, and goes back if
it failed. What counts as low risk is in [.factory/risk.md](.factory/risk.md). The rest waits for a
person.

The versions are in `requirements.in`. After changing it, write the lock again:

```bash
uv pip compile requirements.in --generate-hashes --universal --python-version=3.15 --output-file=requirements.txt
```

## If something is wrong

- **Whether a summary reached Slack:** the log says "Posted to Slack" or "Slack post failed".
- **What the fetcher did:** `docker exec youtube-fetcher tail -n 100 /var/log/fetcher.log`
- **"not searchable yet: OpenAI failed":** the summaries are safe in Supabase. Check the credits of
  the OpenAI account.
- **"Failed to fetch RSS feed" with 404 or 500:** YouTube does this now and then. The next run tries
  again.
- **No transcript:** the video has captions turned off, or it is private or age-restricted.

`CLAUDE.md` has the details of the code.
