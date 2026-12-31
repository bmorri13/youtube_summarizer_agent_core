"""A new video goes from the channel to a note, Supabase and Slack, once."""

import json
import types

import local_fetcher
from tools.slack import send_slack_notification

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


def test_check(fake, monkeypatch, capsys):
    index = {"videos": {"abcdefghijk": {}}}
    (fake.notes / "processed_videos.json").write_text(json.dumps(index))
    monkeypatch.setattr(local_fetcher, "YouTubeTranscriptApi",
                        lambda: types.SimpleNamespace(fetch=lambda video_id: ["Hello", "world"]))
    assert local_fetcher.check(pause=0)
    assert fake.rows == [] and fake.slack == [] and fake.prompts == []

    fake.supabase = "down"
    assert not local_fetcher.check(pause=0)
    assert "Supabase: FAILED" in capsys.readouterr().out

    def broken(video_id):
        raise ValueError("cannot read the answer")

    fake.supabase = "ok"
    monkeypatch.setattr(local_fetcher, "YouTubeTranscriptApi", lambda: types.SimpleNamespace(fetch=broken))
    assert not local_fetcher.check(pause=0)


def test_a_slack_failure_is_logged_without_the_address(fake, caplog):
    fake.slack_down = True
    answer = send_slack_notification.invoke({"video_title": "A video", "channel_name": "C", "video_url": "u",
                                             "overview": "o", "key_points": ["k"]})
    assert json.loads(answer)["success"] is False
    assert "Slack post failed (404): A video" in caplog.text
    assert "127.0.0.1" not in caplog.text + answer
