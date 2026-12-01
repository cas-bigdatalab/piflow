"""Specific clarification and empty lookup answers survive runtime recovery."""
import asyncio

import pytest

from ..capabilities import OBJECT, SUPPORTING, TASK
from ..operations import Operations
from ..responses import empty_lookup_ids, grounded_options, public_completion
from ..service import DatasetQA
from .assertions import assert_completed
from .test_continuation_atomicity import relation
from .test_dataset_qa import action, collect, engine, load, remote, result_cards, session
from .test_decisions import BareDialogue, goals, payload, text
from .test_identifier_lookup import corpus, lookup, qa
from .test_independent_outcomes import native, read_backend
from .test_friendly_responses import DIAGNOSTIC, assert_no_diagnostics, with_fault


@pytest.mark.parametrize("rejected", [False, True])
def test_choice_after_local_validation_keeps_question_options_and_resumes_only_selected_work(engine, corpus, rejected):
    corpus.items = [{"cstr": "east", "title": "Dataset East"}, {"cstr": "west", "title": "Dataset West"}]

    async def run():
        question = "找到 Dataset East 和 Dataset West，您要查看哪个的目录？"
        choices = ["Dataset East", "Dataset West"]
        steps = [lookup("Dataset"), goals({"description": "目录", "tool": "get_corpus_dataset_directory"})]
        if rejected:
            steps.append(remote("get_corpus_dataset_directory", **{TASK: {"complete_request": False}}))
        dialogue = BareDialogue(*steps, action("request_input", missing="需要选择目标数据集",
            question=question, options=choices))
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            first = await collect(service, sid, "查看 Dataset 的目录", "first")
            assert first[-1]["status"] == "WAITING_INPUT"
            interaction, = [event for event in first if event["type"] == "interaction"]
            assert interaction["question"] == question and interaction["options"] == choices
            assert corpus.calls == [("search", "Dataset")]
            dialogue.responses = [action("load_mcp_tools", server="piflow-corpus", query="directory"),
                relation("continue", remote("get_corpus_dataset_directory",
                **{OBJECT: "pending:2", TASK: {"complete_request": False}})), text()]
            last = await collect(service, sid, "第二个", "second")
            assert_completed(service, sid, last[-1])
            assert corpus.calls == [("search", "Dataset"), ("directory", "west")]
            assert len(result_cards(last)) == 1 and len(dialogue.inputs) == 6 + int(rejected)
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("declared", [False, True])
@pytest.mark.parametrize("terminal", ["deliver", "answer"])
def test_empty_lookup_finishes_with_an_explanation_without_validation_retries(engine, corpus, declared, terminal):
    corpus.items = []

    async def run():
        steps = [lookup("Dataset")]
        if declared:
            steps.append(goals({"description": "目录", "tool": "get_corpus_dataset_directory"}))
        steps.append(action("deliver_results") if terminal == "deliver" else text("没有找到匹配结果。"))
        dialogue = BareDialogue(*steps)
        service = qa(engine, dialogue)
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 Dataset 的目录")
            saved = payload(service, sid, events)
            assert len(dialogue.inputs) == 2 + int(declared) and corpus.calls == [("search", "Dataset")]
            assert not result_cards(events) and events[-1]["outcome"] == "unavailable"
            assert saved["error"]["error_code"] == "no_matches"
            assert all(item["state"] == "pending" for item in saved["operations"] if item.get("required", True))
            answer = "".join(event.get("text", "") for event in events if event["type"] == "message")
            assert "未找到匹配" in answer and "名称" in answer and "链接" in answer
            assert "已为您提供：目录" not in answer
        finally:
            await service.close()
    asyncio.run(run())


def test_private_recovery_choices_use_saved_labels_and_discard_unverified_text():
    objects = [{"handle": "object:1", "value": {"title": "East"}},
        {"handle": "object:2", "value": {"title": "West"}}]
    assert grounded_options(["East", "West"], objects) == [
        {"label": "East", "value": "object:1"}, {"label": "West", "value": "object:2"}]
    assert grounded_options([{"value": "object:1", "label": "PRIVATE", "detail": "PRIVATE"}], objects) == [
        {"label": "East", "value": "object:1"}]
    assert grounded_options(["PRIVATE"], objects) == []


def test_empty_auxiliary_receipt_is_not_a_partial_user_deliverable():
    payload = {"operations": [{"required": False, "state": "succeeded", "attempts": [
        {"state": "succeeded", "result_id": "empty-lookup"}]}]}
    assert public_completion({"status": "FAILED"}, payload)["outcome"] == "unavailable"


@pytest.mark.parametrize("other", [{"items": [{"title": "A match"}]}, {}, None])
def test_one_empty_lookup_does_not_override_other_or_missing_evidence(other):
    operations, cards = Operations(), [{"result_id": "empty", "data": {"items": []}}]
    for result_id in ("empty", "other"):
        operation = operations.register("辅助查询", {"server": "s", "name": "find"}, required=False)
        operations.start(operation, result_id, presentation={"kind": "collection", "path": "/items"})
        operations.finish(operation, result_id, result_id=result_id)
    if other is not None:
        cards.append({"result_id": "other", "data": other})
    assert empty_lookup_ids(operations, cards) == []


def test_empty_lookup_does_not_terminate_independent_requested_work(engine):
    async def run():
        backend = read_backend()
        backend.items = []
        dialogue = BareDialogue(load(), remote("search", query="empty", **{SUPPORTING: True}),
            goals({"description": "详情", "tool": "inspect"}, {"description": "目录", "tool": "preview"}),
            action("deliver_results"), native("inspect", reference="a"), native("preview", reference="a"), text())
        service = DatasetQA(engine, dialogue, backend.gateway())
        try:
            sid = session(service)
            events = await collect(service, sid, "查看 reference=a 的详情和目录")
            assert_completed(service, sid, events[-1])
            assert [name for _, name, _ in backend.calls] == ["search", "inspect", "preview"]
            assert len(result_cards(events)) == 2 and len(dialogue.inputs) == 7
        finally:
            await service.close()
    asyncio.run(run())


def test_private_upstream_error_still_allows_grounded_candidate_choices(engine):
    async def run():
        backend = read_backend()
        backend.items = [{"id": "east", "title": "East"}, {"id": "west", "title": "West"}]
        backend.catalog["data"][0].annotations = {"readOnlyHint": True, "idempotentHint": True}
        dialogue = BareDialogue(load(), remote("search", query="first", **{SUPPORTING: True}),
            remote("search", query="corrected", **{SUPPORTING: True}),
            action("request_input", missing="需要选择数据集", question="需要 East 还是 West？", options=["East", "West"]))
        service = DatasetQA(engine, dialogue, with_fault(backend, lambda name, args: args.get("query") == "first"))
        try:
            sid = session(service)
            events = await collect(service, sid, "查找数据集并让我选择")
            assert events[-1]["status"] == "WAITING_INPUT" and len(backend.calls) == 2
            interaction, = [event for event in events if event["type"] == "interaction"]
            assert interaction["options"] == ["East", "West"]
            assert interaction["question"] == "需要 East 还是 West？"
            assert_no_diagnostics([message.model_dump(mode="json") for message in dialogue.inputs[-1][0]])
            assert_no_diagnostics(events)
            assert_no_diagnostics(await service.get_session("alice", sid))
        finally:
            await service.close()
    asyncio.run(run())
