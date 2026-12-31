# Change risk

How risky a change to `bmorri13/youtube_summarizer_agent_core` is, and so how much of a person's attention it gets. Written for dependency updates first. A triage agent reads this file; the owner owns it.

A merge to `main` deploys: the `Deploy to Homelab` workflow rebuilds the fetcher on the server and replaces the running container. The deploy then asks Claude, YouTube and Supabase one question each from inside the new container, and fails when one gives no answer. The agent merges what a low rule marks `rollback`, once every check in its own code passes, and undoes it itself when the deploy then fails. The chatbot, its page and the API server are in this repository too, but nothing runs them. A person merges everything else.

## Tiers

| Risk | What it looks like here | Agent does | Person does |
|---|---|---|---|
| Low | Patches of any package, minors of the packages that do not run the agent, rebuilds and patches of the base images, and everything small in the chatbot's page. The `Checks` workflow builds every image on the pull request, takes a video from the channel to the note, Supabase and Slack, and opens the chatbot's page. | Checks the change against the release notes and this file, merges it, checks the deploy, and puts the previous versions back if that failed | Nothing, unless the agent finds a reason to ask |
| Medium | Minors of LangChain and LangGraph, a new minor of Python, and a refresh of the whole Python lock. The checks can pass and the summaries still come out different. | Reads the release notes, checks the code against the new version, and comments what to watch | Reviews, merges, then looks at the next summary in Slack |
| High | Any other major, and anything that changes a workflow: the deploy holds the credentials for the server, Claude, OpenAI, Supabase and Slack. | Writes up what breaks and the steps to roll it out by hand. Never recommends merging unread | Reviews, merges and does the rollout |

## Rules

A change gets the highest tier of every rule that matches it. A change no rule matches is **medium**. The agent may raise a tier when it finds a reason to, never lower one. `Path` is a glob over the files the change touches, `Package` a glob over the package name, `Update` is `*` or a list of `digest`, `patch`, `minor`, `major`, `lock`. `Agent` is `comment`, `merge` or `rollback`: `merge` lets the agent merge what a low rule matches, `rollback` lets it merge the revert as well when the update then fails its checks.

| Tier | Path | Package | Update | Why | Agent | Only while | After merge |
|---|---|---|---|---|---|---|---|
| high | `.github/workflows/**` | `*` | * | The deploy workflow holds the credentials for the server, Claude, OpenAI, Supabase and Slack, and nothing runs a changed deploy before the merge. | comment | | |
| high | `requirements.in, requirements.txt, requirements-test.txt, Dockerfile.*, docker-compose.yml, frontend/**` | `*` | major | A major can need changes to the code or the configuration. | comment | | |
| medium | `requirements.in, requirements.txt` | `langchain*, langgraph*` | minor | These run the agent. The checks use a stand-in for Claude, so they do not show how the real one behaves with them. | comment | | |
| medium | `Dockerfile.fetcher` | `python` | minor | A new Python minor can lack ready-made packages, and drops old parts of the standard library. | comment | | |
| medium | `requirements.txt` | `*` | lock | A refresh moves many packages without naming them. | comment | | |
| low | `requirements.in, requirements.txt, requirements-test.txt` | `*` | patch, minor | The `Checks` workflow takes a video from the channel to the note, Supabase and Slack with the real libraries. The deploy asks the real Claude, YouTube and Supabase. A revert deploys the previous versions. | rollback | | `Deploy to Homelab` / `Deploy` |
| low | `Dockerfile.fetcher` | `*, !python` | digest, patch, minor | supercronic only starts the fetcher every 30 minutes. The `Checks` workflow has it read the schedule and sees that the container stays up. | rollback | | `Deploy to Homelab` / `Deploy` |
| low | `Dockerfile.fetcher` | `python` | digest, patch | The same Python version, rebuilt or patched. The `Checks` workflow builds and tests the image. | rollback | | `Deploy to Homelab` / `Deploy` |
| low | `docker-compose.yml` | `*` | digest, patch, minor | Only the chatbot's tunnel names an image here, and nothing starts it. | rollback | | `Deploy to Homelab` / `Deploy` |
| low | `Dockerfile.chatbot, Dockerfile.local` | `*` | digest, patch, minor | Nothing runs these images. The `Checks` workflow builds them, starts them and opens the page. | merge | | |
| low | `frontend/package.json, frontend/package-lock.json` | `*` | patch, minor, lock | The chatbot's page, which nothing serves. The `Checks` workflow lints it, builds it and opens it. | merge | | |

## Checks

What can show that an update to each component is safe: what runs before the merge, what to look at after it to say the component came back, and how to back out. A gap is the reason a component cannot yet earn a lower tier. Written by hand: discovery does not recognise a deploy over SSH, so `refresh` would overwrite the last three columns.

| Component | Before merge | After merge | Back out | Gaps |
|---|---|---|---|---|
| `.` | Workflow: Checks | The `Deploy to Homelab` workflow passes on the merge commit: the container stays up, and Claude, YouTube and Supabase answer it<br>The next new video is posted to Slack, about five a week | Revert the merge: the deploy builds the previous versions. The notes and Supabase are not touched | a summary is only made when a new video comes out, so a break that the stand-ins do not show is seen up to a few days later; the live check leaves out Slack and OpenAI |
| `frontend` | Workflow: Checks | None: nothing serves it | Revert the merge | nothing asks the chatbot a question |
| `.github/workflows` | None | The `Deploy to Homelab` workflow passes on the merge commit | Revert the merge | nothing runs a changed deploy before the merge |
