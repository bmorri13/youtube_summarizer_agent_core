"""Every summary reaches Supabase, whatever OpenAI does, and never twice."""

import json

import local_fetcher
from tools.notes import save_note
from vector_store import add_missing_embeddings


def note(video, content="A summary"):
    return json.loads(save_note.invoke({"title": f"Video {video}", "content": content, "video_id": video,
                                        "channel_id": "UC1", "channel_name": "Channel"}))


def test_saved_and_searchable(fake, index):
    assert note("a")["vector_ingested"] is True
    assert [(r["content"], len(r["embedding"]), r["metadata"]) for r in fake.rows] == [
        ("A summary", 1536, {"title": "Video a"})]
    assert index()["a"]["vector_ingested"] is True


def test_no_openai_credits_still_saves(fake, index):
    fake.openai = "no_credits"
    result = note("a")
    assert result["vector_ingested"] is True and "warning" not in result
    assert fake.rows[0]["content"] == "A summary" and fake.rows[0]["embedding"] is None
    assert index()["a"]["vector_ingested"] is True


def test_embedding_added_once_openai_works(fake):
    fake.openai = "no_credits"
    for video in "abc":
        note(video)
    fake.embedding_calls = 0
    local_fetcher.reconcile_vector_store()
    assert fake.embedding_calls == 1  # one failure is enough to know
    assert all(r["embedding"] is None for r in fake.rows)

    fake.openai = "ok"
    local_fetcher.reconcile_vector_store()
    assert len(fake.rows) == 3 and all(len(r["embedding"]) == 1536 for r in fake.rows)

    fake.embedding_calls = 0
    local_fetcher.reconcile_vector_store()
    assert fake.embedding_calls == 0


def test_one_bad_document_does_not_block_the_others(fake):
    fake.openai = "no_credits"
    note("a", "TOO LONG")
    note("b")
    fake.openai = "ok"
    assert add_missing_embeddings() == (1, 1)
    assert [r["embedding"] is None for r in fake.rows] == [True, False]


def test_backlog_is_saved_without_openai(fake, index):
    fake.supabase = "down"
    for video in "abc":
        assert note(video)["vector_ingested"] is False
    assert fake.rows == []
    local_fetcher.reconcile_vector_store()  # still down: nothing is lost or marked as saved
    assert all(v["vector_ingested"] is False for v in index().values())

    fake.supabase, fake.openai = "ok", "no_credits"
    local_fetcher.reconcile_vector_store()
    assert [r["metadata"]["title"] for r in fake.rows] == ["Video a", "Video b", "Video c"]
    assert all("A summary" in r["content"] for r in fake.rows)
    assert all(v["vector_ingested"] is True for v in index().values())
    local_fetcher.reconcile_vector_store()
    assert len(fake.rows) == 3


def test_a_row_that_is_already_there_is_not_added_again(fake, index):
    note("a")
    data = json.loads((fake.notes / "processed_videos.json").read_text())
    data["videos"]["a"]["vector_ingested"] = False  # the insert worked, its answer was lost
    (fake.notes / "processed_videos.json").write_text(json.dumps(data))
    local_fetcher.reconcile_vector_store()
    assert len(fake.rows) == 1 and index()["a"]["vector_ingested"] is True


def test_works_without_supabase(fake, index, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL")
    assert "vector_ingested" not in note("a")
    local_fetcher.reconcile_vector_store()
    assert fake.rows == [] and index()["a"]["vector_ingested"] is None
