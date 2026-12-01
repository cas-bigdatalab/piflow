"""Selection and continuation bind to identities, never incidental prose or timing."""
import asyncio
import json
import threading

import pytest

from ..contracts import Options
from ..references import matching_objects
from ..service import DatasetQA
from .test_dataset_qa import collect, engine, load, session
from .test_decisions import BareDialogue, configured, payload, seed, text
from .test_independent_outcomes import native, read_backend
from .test_continuation_atomicity import relation


@pytest.mark.parametrize("field", ["description", "title", "name", "notes"])
def test_prose_does_not_select_a_record(field):
    card = {"result_id": "source", "data": {"items": [
        {"id": "REAL-A", field: "B-009"}, {"id": "B-009", field: "wanted"}]}}
    assert matching_objects(card, "B-009") == [
        {"result_id": "source", "path": "/items/1", "kind": "object"}]


def test_declared_identity_supports_nonstandard_fields_and_scope():
    card = {"result_id": "source", "data": {"rows": [
        {"accession": "A", "description": "B"}, {"accession": "B"}]},
        "object_identity": {"path": "/rows", "collection": True, "fields": ["/accession"]}}
    expected = {"result_id": "source", "path": "/rows/1", "kind": "object"}
    assert matching_objects(card, "B") == [expected]
    assert matching_objects(card, "B", expected) == [expected]
    assert matching_objects(card, "B", {**expected, "path": "/rows/0"}) == []


def test_legacy_record_identity_takes_precedence_over_foreign_ids():
    card = {"result_id": "source", "data": {"items": [{"id": "A", "parent_id": "B", "related": {"id": "B"}}]}}
    assert matching_objects(card, "B") == []


def test_explicit_selection_does_not_execute_description_match(engine):
    async def run():
        backend, dialogue = read_backend(), BareDialogue()
        backend.items = [{"id": "REAL-A", "title": "Record A", "description": "B-009"},
            {"id": "B-009", "title": "Record B"}]
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            await seed(service, dialogue, sid)
            dialogue.responses = [load(), native("inspect", complete=True), text()]
            events = await collect(service, sid, "查看所选记录的详情", "choose", selected_dataset_id="B-009")
            assert backend.calls[-1] == ("data", "inspect", {"reference": "B-009"})
            assert events[-1]["status"] == "COMPLETED"
        finally:
            await service.close()
    asyncio.run(run())


def waiting(service, sid, label):
    saved = {"message": label, "params": {}, "parent_task_id": None, "operations": [
        {"id": "requested", "description": label, "target": None, "output": "result",
         "required": True, "capability": {"server": "data", "name": "inspect"}, "state": "pending", "attempts": []}]}
    task, _ = service.store.submit("alice", sid, label, saved, None, service.owner)
    pending = {"task_id": task["id"], "question": label + ": which record?"}
    context = json.loads(service.store.session("alice", sid)["context"])
    context["pending"] = pending
    service.store.write("alice", sid, task["id"], context=context, payload=saved)
    service.store.finish("alice", sid, task["id"], "WAITING_INPUT", message=pending["question"],
        interaction={"type": "interaction", **pending})
    return task["id"]


def test_explicit_parent_does_not_resolve_or_clear_another_pending_task(engine):
    async def run():
        dialogue = BareDialogue(load(), relation("continue", native("inspect", reference="a")), text())
        service = DatasetQA(engine, dialogue, read_backend().gateway())
        try:
            sid = session(service)
            first, second = waiting(service, sid, "Task A"), waiting(service, sid, "Task B")
            events = [event async for event in service.stream("alice", sid, "继续任务 A，reference=a",
                "reply-A", Options(), parent_task_id=first) if event is not None]
            assert payload(service, sid, events)["parent_task_id"] == first
            assert [service.store.task("alice", sid, tid)["status"] for tid in (first, second)] == ["COMPLETED", "WAITING_INPUT"]
            assert json.loads(service.store.session("alice", sid)["context"])["pending"]["task_id"] == second
            assert json.loads(dialogue.inputs[0][0][1].content)["pending"]["question"].startswith("Task A")
        finally:
            await service.close()
    asyncio.run(run())


def test_heartbeat_does_not_cancel_jobs_started_after_snapshot(engine, monkeypatch):
    async def run():
        entered, release = threading.Event(), threading.Event()
        new_started, finish_reply = asyncio.Event(), asyncio.Event()
        class WaitingDialogue(BareDialogue):
            async def respond(self, messages, definitions, **options):
                new_started.set()
                await finish_reply.wait()
                yield text()
        service = DatasetQA(engine, WaitingDialogue(), configured().gateway())
        original_wait_for = asyncio.wait_for
        async def short_heartbeat(awaitable, timeout):
            return await original_wait_for(awaitable, 0.01 if timeout == 10 else timeout)
        monkeypatch.setattr(asyncio, "wait_for", short_heartbeat)
        monkeypatch.setattr(service.resources, "start", lambda: None)
        count = []
        def snapshot(owner, ids):
            count.append(list(ids))
            if len(count) == 2:
                entered.set()
                assert release.wait(5)
            return set(ids)
        monkeypatch.setattr(service.store, "heartbeat", snapshot)
        old = asyncio.create_task(asyncio.Event().wait())
        service.jobs["old-job"] = old
        request = None
        try:
            await service.start()
            assert await asyncio.to_thread(entered.wait, 3)
            request = asyncio.create_task(collect(service, session(service), "查找数据"))
            await original_wait_for(new_started.wait(), 3)
            new = next(job for tid, job in service.jobs.items() if tid != "old-job")
            service.stopping.set()
            release.set()
            await original_wait_for(service.ticker, 3)
            assert not new.done() and not new.cancelling()
        finally:
            release.set()
            await service.close()
            if request:
                await original_wait_for(request, 3)
    asyncio.run(run())
