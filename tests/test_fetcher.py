"""A new video goes from the channel to a note, Supabase and Slack, once."""

import types

import local_fetcher

VIDEO = {"success": True, "video_id": "abcdefghijk", "video_url": "https://www.youtube.com/watch?v=abcdefghijk",
         "title": "A video", "channel_id": "UC1", "channel_name": "Channel"}


def test_new_video(fake, index, monkeypatch, capsys):
    monkeypatch.setenv("MONITOR_CHANNEL_URLS", "https://www.youtube.com/@channel")
    monkeypatch.setattr(local_fetcher, "get_latest_channel_video", lambda url: VIDEO)
    monkeypatch.setattr(local_fetcher, "YouTubeTranscriptApi", lambda: types.SimpleNamespace(
        fetch=lambda video_id: [types.SimpleNamespace(text="Hello"), types.SimpleNamespace(text="world")]))
    fake.openai = "no_credits"
    fake.claude = [
        [{"type": "tool_use", "id": "t1", "name": "save_note", "input": {
            "title": "A video", "content": "The summary", "video_id": "abcdefghijk",
            "channel_id": "UC1", "channel_name": "Channel"}}],
        [{"type": "tool_use", "id": "t2", "name": "send_slack_notification", "input": {
            "video_title": "A video", "channel_name": "Channel", "video_url": VIDEO["video_url"],
            "overview": "An overview", "key_points": ["One", "Two", "Three"]}}],
        [{"type": "text", "text": "Done"}],
    ]
    local_fetcher.main()

    assert "1/1 channels processed" in capsys.readouterr().out
    assert "Hello world" in str(fake.prompts[0]["messages"])
    # Claude already has the transcript, so it is not offered the tools that fetch one
    assert {t["name"] for t in fake.prompts[0]["tools"]} == {"save_note", "send_slack_notification"}
    assert '"success": true' in str(fake.prompts[2]["messages"][-1])  # Slack accepted it
    assert index()["abcdefghijk"]["note_path"].endswith("_A_video.md")
    assert [r["content"] for r in fake.rows] == ["The summary"]
    assert len(fake.slack) == 1 and "An overview" in str(fake.slack[0]["blocks"])

    local_fetcher.main()  # the same video again: nothing new
    assert len(fake.prompts) == 3 and len(fake.rows) == 1 and len(fake.slack) == 1
