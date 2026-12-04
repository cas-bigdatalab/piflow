"""Data views require a prose answer, independently of saved result cards."""
import asyncio
import json

from fastmcp import FastMCP
import pytest

from ..contracts import Limits, QAError, Server
from ..mcp import MCPGateway
from ..service import DatasetQA
from .assertions import assert_completed
from .test_dataset_qa import action, collect, engine, result_cards, session
from .test_decisions import goals, text
from .test_independent_outcomes import ContractDialogue, native
from .test_planning import approve


@pytest.mark.parametrize("planned", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("large", [False, True])
def test_data_results_are_explained_even_when_preview_is_bounded(engine, planned, mixed, large):
    mcp, calls, answers = FastMCP("text-delivery"), [], []
    detail = {"title": "Observation dataset", "description": "Verified observation details",
        "location": "Site A", "appendix": "long reference material " * (1000 if large else 1)}

    @mcp.tool(meta={"piflow": {"view_type": "data", "qa": {"atomic": True, "label": "Dataset details",
        "result": {"kind": "metadata_detail"}}}})
    async def read_details() -> dict:
        calls.append("details")
        return detail

    @mcp.tool(meta={"piflow": {"view_type": "table", "qa": {"atomic": True, "label": "Measurements",
        "result": {"kind": "measurements"}}}})
    async def read_measurements() -> dict:
        calls.append("measurements")
        return {"items": [{"value": 3}]}

    def answer(messages, definitions):
        answers.append(messages)
        assert not definitions
        context, envelope = json.loads(messages[1].content), json.loads(messages[-1].content)
        assert "For view_type=data" in messages[0].content
        assert "never replace them with a reference to a card" in messages[0].content
        kinds = {entry["view_type"] for entry in envelope["delivery_manifest"]}
        assert kinds == ({"data", "table"} if mixed else {"data"})
        states = {item["description"]: item["state"] for item in context["delivery_status"]}
        assert states["Dataset details"] == "answer_evidence"
        if mixed:
            assert states["Measurements"] == "provided"
        if large:
            assert any(entry["model_view_truncated"] for entry in envelope["final_delivery"])
        return text("The dataset describes observations from Site A.")

    async def run():
        steps = []
        names = [("Dataset details", "read_details", "metadata_detail")]
        if mixed:
            names.append(("Measurements", "read_measurements", "measurements"))
        if planned:
            plan = {"steps": [{"key": name, "tool": name, "description": label} for label, name, _ in names]}
            steps.extend([action("remember", planning=True), action("remember", plan=plan), approve])
        else:
            steps.append(goals(*[{"description": label, "tool": name} for label, name, _ in names],
                calls=[native(name) for _, name, _ in names]))
        dialogue = ContractDialogue(*steps, answer)
        gateway = MCPGateway({"metadata": Server(mcp)}, limits=Limits(result_chars=1600 if large else 8000))
        service = DatasetQA(engine, dialogue, gateway)
        try:
            sid = session(service)
            request = "Show dataset details" + (" and measurements" if mixed else "")
            events = await collect(service, sid, request)
            assert_completed(service, sid, events[-1])
            assert len(answers) == 1 and len(calls) == len(names)
            assert "Site A" in "".join(event.get("text", "") for event in events)
            saved = service.store.results("alice", sid, events[-1]["task_id"])
            assert next(card["data"] for card in saved if card["view_type"] == "data") == detail
            assert len(result_cards(events)) == len(names)
            assert await collect(service, sid, request) == events and len(calls) == len(names)
        finally:
            await service.close()
    asyncio.run(run())


@pytest.mark.parametrize("failure", ["empty", "timeout", "deadline"])
@pytest.mark.parametrize("labelled", [False, True])
def test_data_answer_failure_retains_evidence_without_claiming_a_visible_card(engine, failure, labelled):
    mcp, calls = FastMCP("text-fallback"), []
    qa = {"atomic": True, "result": {"kind": "metadata_detail"}}
    if labelled:
        qa["label"] = "Dataset details"

    @mcp.tool(meta={"piflow": {"view_type": "data", "qa": qa}})
    async def inspect_metadata() -> dict:
        calls.append(True)
        return {"description": "Verified facts"}

    async def run():
        reply = text("") if failure == "empty" else QAError("model_timeout", "private model timeout", 504)

        class FinalDialogue(ContractDialogue):
            async def respond(self, messages, definitions, **options):
                if failure == "deadline" and (options.get("tool_choice") == "auto" or not definitions):
                    await asyncio.Event().wait()
                async for chunk in super().respond(messages, definitions, **options):
                    yield chunk

        dialogue = FinalDialogue(native("inspect_metadata", True), reply)
        limits = Limits(turn_timeout=6) if failure == "deadline" else Limits()
        service = DatasetQA(engine, dialogue, MCPGateway({"metadata": Server(mcp)}, limits=limits))
        try:
            sid = session(service)
            events = await collect(service, sid, "Show dataset details")
            answer = "".join(event.get("text", "") for event in events)
            assert any(word in answer for word in ("尚未", "未能"))
            assert not any(word in answer for word in ("下方", "卡片", "已为您提供", "private model"))
            assert service.store.results("alice", sid, events[-1]["task_id"])
            assert calls == [True]
        finally:
            await service.close()
    asyncio.run(run())
