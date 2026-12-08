from conftest import incoming

from bot.domain import now_utc
from bot.storage import Store


def test_duplicate_repost(store, claim):
    store.finish(incoming(store), [claim])
    store.finish(incoming(store, "خبر فوری: " + claim.evidence, source=-100124, mid=2), [claim])
    assert len(store.facts()) == 1
    assert len(store.pending_outbox()) == 1


def test_same_source_same_message_id_edit(store, claim):
    store.finish(incoming(store), [claim])
    edited = claim.model_copy(update={"status": "open"})
    store.finish(incoming(store, text="تکذیب تعطیلی مدارس تهران", mid=1), [edited])
    assert len(store.facts()) == 1
    assert store.facts()[0]["status"] == "open"
    assert store.facts()[0]["correction"] == 1


def test_different_dates_not_duplicates(store, claim):
    from datetime import timedelta

    store.finish(incoming(store), [claim])
    next_day = claim.model_copy(update={"day": claim.day + timedelta(days=1)})
    store.finish(incoming(store, text="خبر روز بعد", mid=2), [next_day])
    assert len(store.facts()) == 2


def test_untrusted_cannot_override_trusted(store, claim):
    store.finish(incoming(store, trusted=True), [claim])
    store.finish(
        incoming(store, "شایعه جدید", mid=2), [claim.model_copy(update={"status": "open"})]
    )
    assert store.facts()[0]["status"] == "remote"


def test_trust_upgrade_published(store, claim):
    store.finish(incoming(store), [claim])
    store.finish(incoming(store, "تأیید رسمی " + claim.evidence, mid=2, trusted=True), [claim])
    assert store.facts()[0]["trusted"] == 1
    assert len(store.pending_outbox()) == 2


def test_durable_ambiguous_send_not_retried(tmp_path):
    path = str(tmp_path / "db.sqlite3")
    db = Store(path)
    db.enqueue_report("slot", ["test"])
    oid = db.prepare_batch(db.pending_outbox(), "test", -1001)
    db.mark_sending(oid)
    db.close()
    db = Store(path)
    assert not db.pending_outbox()
    assert db.uncertain()[0]["id"] == oid
    assert db.resolve(oid, retry=True) == 1
    assert db.pending_outbox()[0]["id"] == oid
    db.close()


def test_report_slot_once(store):
    store.enqueue_report("x", ["one", "two"])
    store.enqueue_report("x", ["one", "two"])
    assert len(store.pending_outbox()) == 2


def test_budget_reserves_for_news(store):
    assert store.use_budget(4, 2, True)
    assert store.use_budget(4, 2, True)
    assert not store.use_budget(4, 2, True)
    assert store.use_budget(4, 2, False)
    assert store.use_budget(4, 2, False)
    assert not store.use_budget(4, 2, False)


def test_transaction_rollback(store):
    import pytest

    with pytest.raises(RuntimeError), store.transaction():
        store.set("secret_test", "test")
        raise RuntimeError()
    assert store.get("secret_test") is None


def test_incoming_bounded_and_duplicate(store):
    args = dict(
        source_id=-100123,
        message_id=1,
        source_name="test",
        source_link="",
        text="خبر",
        published=now_utc().isoformat(),
        trusted=False,
        limit=1,
    )
    assert store.ingest(**args)
    assert not store.ingest(**args)
    args["message_id"] = 2
    assert not store.ingest(**args)


def test_processed_hash_skips_exact_repost(store):
    row = incoming(store)
    store.finish(row, [])
    repost = incoming(store, source=-100124)
    assert store.already_processed(repost)
