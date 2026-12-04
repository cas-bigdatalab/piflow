"""Persistent conversation runtime; every MCP tool follows the same path."""
import asyncio
from contextlib import aclosing, asynccontextmanager, nullcontext
from copy import copy, deepcopy
from functools import partial
import json
import logging
import time
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, message_chunk_to_message
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from .context import encode, project, public_result, slice_result
from .context_budget import recovery_evidence
from .capabilities import GOAL, OBJECT, SUPPORTING, TASK, adapted, control_inputs, directive_schema, export_operation, inputs, object_identity, presentation as result_presentation, profile, request_identifiers, resolve_tool, same_identity, same_object_identity, validate_export, validate_intent
from .contracts import QAError
from .dialogue import INPUTS, Dialogue, OutcomeConfirmation, builtin_definitions
from .execution import Execution, fingerprint
from .operations import Operations
from .mcp import MCPGateway
from .persistence import Store
from .results import evidence, evidence_group, final_evidence_view, prepare_delivery
from .references import all_references, apply_update, at_path, display_list, handle_order, pending_objects, preview, scoped_preview
from .runtime import Waiting
from .parallel import run_read_batch
from .responses import bounded_delivery_summary, compact_delivery_status, coverage_summary, delivery_links, delivery_status, delivery_summary, empty_delivery_summary, empty_lookup_ids, grounded_options, public_completion, response_labels, response_operations, recovery_search_summary
from .search import SearchPolicy, SearchRun, TaskDirective, bind_quantity, normalize_keyword, ordered_keywords, record_key
from .resource_index.manager import ResourceIndex
from .resource_index.resolver import bind_parent, bind_target, directory_receipt, resolve as resolve_resource
from .resource_index.model import source_identity
from .planning import SourceRequirements, collection_quantity, plan_decision, plan_view, outcome_status, require_delivery, search_target
from .plan_runtime import install_plan, confirm_plan, scheduled_reply, workflow_definition
from .artifacts import Artifacts, execution_metadata, validate_source_requirements
from ..agent_profiles import DATASET_QA_PROFILE
from .prompts import answer_prompt, system_prompt

log = logging.getLogger("flow.dataset_qa")

class DatasetQA:
    def __init__(self, engine, dialogue=None, gateway=None, *, index_policy=None, agent_profile=None):
        self.agent_profile = agent_profile or (gateway.agent_profile if gateway else DATASET_QA_PROFILE)
        self.store = Store(engine, agent_profile=self.agent_profile)
        self.gateway = gateway or MCPGateway(agent_profile=self.agent_profile)
        if self.gateway.agent_profile != self.agent_profile:
            self.gateway = self.gateway.for_profile(self.agent_profile)
        self.artifacts = Artifacts(self.store)
        self.dialogue = dialogue or Dialogue(limits=self.gateway.limits, agent_profile=self.agent_profile)
        self._response_notice = partial(Execution.notice, resource_noun=self.agent_profile.resource_noun)
        self.owner, self.jobs = uuid4().hex, {}
        self.summaries = {}
        self.context_windows = {}  # Per-task recovery ceilings; never shared between users/turns.
        self.summary_slot = asyncio.Semaphore(1)
        self.stopping, self.changed = asyncio.Event(), asyncio.Condition()
        self.ticker, self.slots = None, asyncio.Semaphore(self.agent_profile.max_concurrency)
        self.active_mcp_calls = 0
        self.resources = ResourceIndex(self.store, self.gateway, lambda: self.active_mcp_calls>0, index_policy)

    @asynccontextmanager
    async def _foreground_mcp(self):
        self.active_mcp_calls += 1
        try:
            yield
        finally:
            self.active_mcp_calls -= 1
            self.resources.wake.set()

    async def start(self):
        await asyncio.to_thread(self.store.heartbeat, self.owner, [])
        self.resources.start()

        async def heartbeat():
            while not self.stopping.is_set():
                try:
                    await asyncio.wait_for(self.stopping.wait(), 10)
                except TimeoutError:
                    try:
                        snapshot = dict(self.jobs)
                        running = await asyncio.to_thread(self.store.heartbeat, self.owner, list(snapshot))
                        for tid, job in snapshot.items():
                            if tid not in running and self.jobs.get(tid) is job:
                                job.cancel()
                    except Exception:
                        log.exception("Agent heartbeat failed")
        self.ticker = asyncio.create_task(heartbeat())

    async def close(self):
        self.stopping.set()
        await self.resources.close()
        if self.ticker:
            await self.ticker
        for job in list(self.jobs.values()):
            job.cancel()
        await asyncio.gather(*list(self.jobs.values()), return_exceptions=True)
        for job in list(self.summaries.values()):
            job.cancel()
        await asyncio.gather(*list(self.summaries.values()), return_exceptions=True)
        if hasattr(self.dialogue, "close"):
            await self.dialogue.close()

    def session_view(self, row):
        return {"session_id": row["id"], "agent_id": self.agent_profile.agent_id, "title": row["title"],
            "version": row["version"], "create_time": row["created_at"], "update_time": row["updated_at"]}

    def task_view(self, row):
        result = {"task_id": row["id"], "status": row["status"]}
        if row["stage"]:
            result["current_stage"] = row["stage"]
        if row["status"] in {"RUNNING", "WAITING_INPUT"}:
            result["available_actions"] = [{"action": "cancel_task", "label": "停止"}]
        return public_completion(result, json.loads(row["payload"]), resource_noun=self.agent_profile.resource_noun)

    async def list_sessions(self, user, page, size, keyword=""):
        rows, total = await asyncio.to_thread(self.store.list_sessions, user, page, size, keyword)
        return {"items": [self.session_view(r) for r in rows],
                "pagination": {"total": total, "pageNum": page, "pageSize": size}}

    async def get_session(self, user, sid, after=0, limit=100, before=None, tail=False):
        def read():
            session, rows, tasks, more = self.store.snapshot(user, sid, after, limit, before, tail)
            context = json.loads(session["context"])
            items = []
            for row in rows:
                if row["kind"]=="INTERACTION":
                    continue  # Old stored buttons are not active interactions.
                payload = json.loads(row["payload"])
                if row["kind"]=="RESULT_CARD":
                    payload = public_result(payload)
                else:
                    payload.pop("mode", None)
                items.append({"item_id": row["id"], "task_id": row["task_id"], "item_type": row["kind"],
                    "create_time": row["created_at"], "payload": payload})
            result = {"session": self.session_view(session), "tasks": [self.task_view(t) for t in tasks],
                "items": items, "has_more": more}
            if tail or before is not None:
                result["before_item_id"] = rows[0]["id"] if rows else before
            else:
                result["next_after_item_id"] = rows[-1]["id"] if rows else after
            if context.get("memory"):
                result["context"] = context["memory"]
            # Current interaction is kept once, independently of history paging.
            result["interaction"] = context.get("pending")
            return result
        return await asyncio.to_thread(read)

    async def _notify(self):
        async with self.changed:
            self.changed.notify_all()

    async def stream(self, user, sid, message, request_id, options, parent_task_id=None):
        if not message.strip() or len(message)>12000:
            raise QAError("invalid_parameters", "问题须为1至12000个字符")
        if parent_task_id:
            await asyncio.to_thread(self.store.task, user, sid, parent_task_id)
        payload = {"message": message, "params": options.model_dump(exclude={"after_event_seq", "expected_version"}),
                   "parent_task_id": parent_task_id}
        task, created = await asyncio.to_thread(self.store.submit, user, sid, request_id, payload,
            options.expected_version, self.owner, options.after_event_seq)
        tid = task["id"]
        if created:
            job = asyncio.create_task(self._run(user, sid, tid, payload, options))
            self.jobs[tid] = job
            job.add_done_callback(lambda _: self.jobs.pop(tid, None))
        cursor, last_activity = options.after_event_seq, time.monotonic()
        legacy_result_sent, previous_stage = False, None
        while True:
            task = await asyncio.to_thread(self.store.task, user, sid, tid)
            values = await asyncio.to_thread(self.store.replay, user, sid, tid, cursor)
            for value in values:
                cursor = value["event_seq"]
                if value["type"] not in {"stage", "message", "result", "interaction", "done"}:
                    continue
                if value["type"]=="message":
                    if not value.get("text"):
                        continue
                    value = {k: value[k] for k in ("type", "text", "task_id", "event_seq")}
                if value["type"]=="stage":
                    if value.get("status") in {"finished", "failed", "cancelled"}:
                        continue
                    stage = value["stage"]
                    if stage not in {"prepare", "execute", "answer"}:
                        if not stage.startswith("mcp_") and stage != "queued":
                            continue
                        stage = "prepare" if stage == "queued" else "execute"
                    signature = (stage, value.get("summary", ""))
                    if signature == previous_stage:
                        continue
                    previous_stage = signature
                    value = {"type": "stage", "stage": stage, "summary": signature[1],
                        "task_id": tid, "event_seq": cursor}
                if value["type"]=="result":
                    if "items" in value:
                        cards = value["items"]
                    else:
                        if legacy_result_sent:
                            continue
                        cards = await asyncio.to_thread(self.store.display_results, user, sid, tid)
                        legacy_result_sent = True
                    value = {"type": "result", "items": [public_result(card) for card in cards],
                        "task_id": tid, "event_seq": cursor}
                if value["type"]=="interaction":
                    saved = await asyncio.to_thread(self.store.task, user, sid, tid)
                    if saved["status"]!="WAITING_INPUT":
                        continue
                if value["type"]=="done":
                    saved = await asyncio.to_thread(self.store.task, user, sid, tid)
                    if value.get("status")=="WAITING_INPUT" and saved["status"]!="WAITING_INPUT":
                        continue  # A later cancellation/continuation superseded this checkpoint.
                    value = public_completion(value, json.loads(saved["payload"]), resource_noun=self.agent_profile.resource_noun)
                last_activity = time.monotonic()
                yield value
                if value["type"]=="done":
                    return
            if task["status"]!="RUNNING" and not values:
                session = await asyncio.to_thread(self.store.session, user, sid)
                value = {"type": "done", "task_id": tid, "status": task["status"],
                    "version": session["version"], "event_seq": cursor}
                yield public_completion(value, json.loads(task["payload"]), resource_noun=self.agent_profile.resource_noun)
                return
            if values:
                continue  # Drain persisted events without a polling delay.
            remaining = self.gateway.limits.heartbeat_seconds-(time.monotonic()-last_activity)
            if remaining<=0:
                last_activity = time.monotonic()
                yield None
                continue
            try:
                async with self.changed:
                    await asyncio.wait_for(self.changed.wait(), min(1, remaining))
            except TimeoutError:
                pass

    async def _write(self, user, sid, tid, data=None, **values):
        if not await asyncio.to_thread(self.store.write, user, sid, tid, data, **values):
            raise asyncio.CancelledError()
        await self._notify()

    def _schedule_summary(self, user, sid):
        if self.stopping.is_set() or sid in self.summaries:
            return
        job = asyncio.create_task(self._summarize(user, sid))
        self.summaries[sid] = job
        job.add_done_callback(lambda _: self.summaries.pop(sid, None))

    async def _summarize(self, user, sid):
        started = time.monotonic()
        try:
            session = await asyncio.to_thread(self.store.session, user, sid)
            context = json.loads(session["context"])
            recent = await asyncio.to_thread(self.store.memory, user, sid, 0, None, 12, True)
            previous = context.get("summary_after", 0)
            older = await asyncio.to_thread(self.store.memory, user, sid, previous, recent[0]["id"] if recent else None, 24)
            if len(older)<8 or session["active_task_id"] or self.summary_slot.locked():
                return
            older = self.dialogue.summary_batch(context.get("summary", ""), older)
            if not older:
                return
            async with self.summary_slot, asyncio.timeout(self.gateway.limits.summary_timeout):
                summary = await self.dialogue.summarize(context.get("summary", ""), older)
            await asyncio.to_thread(self.store.save_summary, user, sid, previous, summary, older[-1]["id"])
            log.info("Conversation summary: session=%s elapsed=%.3fs", sid, time.monotonic()-started)
        except QAError:
            pass  # The session may have been deleted while the summary ran.
        except Exception:
            log.warning("Conversation summary deferred: session=%s", sid, exc_info=True)

    async def _context(self, user, sid, tid, options, parent_task_id=None):
        session = await asyncio.to_thread(self.store.session, user, sid)
        saved = json.loads(session["context"])
        context = {key: saved[key] for key in ("memory", "summary", "summary_after", "references", "tools") if key in saved}
        pending_tasks = []
        if parent_task_id:
            pending = await asyncio.to_thread(self.store.pending_question, user, sid, parent_task_id)
            if pending:
                context["pending"] = pending
        else:
            pending_tasks = await asyncio.to_thread(self.store.pending_questions, user, sid)
            if len(pending_tasks) == 1:
                context["pending"] = pending_tasks[0]
        memory = context.setdefault("memory", {})
        history = await asyncio.to_thread(self.store.memory, user, sid, 0, None, 12, True, tid)
        # The summary cursor covers a prefix, not everything outside the recent
        # window. Keep the adjacent unsummarized gap until a summary commits.
        # A bounded tail prevents stalled background summaries growing requests
        # without limit; the extra row detects omissions without counting all history.
        unsummarized = []
        if len(history) == 12 and context.get("summary_after", 0) < history[0]["id"]:
            unsummarized = await asyncio.to_thread(self.store.memory, user, sid,
                context.get("summary_after", 0), history[0]["id"], 25, True, tid)
        history_coverage = {"incomplete": len(unsummarized) > 24,
            "guidance": "If incomplete, earlier unsummarized messages may be absent. Do not infer missing prior requirements; clarify them when needed."}
        unsummarized = unsummarized[-24:]
        state = context.setdefault("references", {})
        last = None
        if "references" not in saved:
            last = await asyncio.to_thread(self.store.latest_display, user, sid)
            if last and (reference := display_list(last)):
                state["candidates"] = reference
        source_evidence = []
        if options.result_id:
            pinned = await asyncio.to_thread(self.store.results, user, sid, None, options.result_id)
            if not pinned:
                raise QAError("result_not_found", "当前会话中不存在此结果", 404)
            if options.result_id not in {ref["result_id"] for ref in all_references(state)}:
                source_evidence = [evidence(pinned[0], 1800)]
        selection = options.selected_dataset_id or (memory.get("selected_dataset_id") if "references" not in saved and last else None)
        issue = None
        if selection:
            matches = await asyncio.to_thread(self.store.object_reference, user, sid, selection,
                all_references(state), options.result_id if options.selected_dataset_id else last["result_id"])
            if not matches and options.selected_dataset_id and options.result_id:
                matches = await asyncio.to_thread(self.store.object_reference, user, sid, selection, all_references(state))
                if matches:
                    issue = "Explicit selection conflicts with request_source; clarify the intended source before operating."
            if not matches and options.selected_dataset_id:
                issue = "The explicit identifier does not identify a record in this scope. Ask for a visible candidate or its source; do not reuse an old focus."
            if len(matches)==1 and not issue:
                state["current"] = matches[0]
            elif len(matches)>1 and options.selected_dataset_id:
                issue = issue or "Explicit selection matches multiple source records; resolve the intended record before operating."
        if options.selected_dataset_id:
            memory["selected_dataset_id"] = options.selected_dataset_id
        if not state and last and not source_evidence:
            source_evidence = [evidence(last, 1800)]
        model_context = {"memory": {key: value for key, value in memory.items() if key!="selected_dataset_id"},
            "pending": context.get("pending"), "summary": context.get("summary", ""),
            "references": await self._reference_view(user, sid, state), "evidence": source_evidence,
            "history": history, "unsummarized_history": unsummarized, "history_coverage": history_coverage}
        if len(pending_tasks) > 1:
            model_context["pending_tasks"] = pending_tasks
        available_artifacts = await asyncio.to_thread(self.artifacts.recent, user)
        if available_artifacts:
            model_context["artifact_catalog"] = {"tool": "find_artifacts",
                "guidance": "Find previously generated files only when the request refers to saved work. This is not a data-source catalogue; a new search needs the relevant MCP capability. Current selected/published sources remain authoritative for follow-ups."}
        published = await asyncio.to_thread(self.store.latest_displays, user, sid)
        if published:
            model_context["published_results"] = evidence_group(published, Operations(),
                min(2400, self.gateway.limits.context_chars//6))
            if available_artifacts:
                delivered = await asyncio.to_thread(self.artifacts.published, user, sid, published,
                    limit=min(1800, self.gateway.limits.context_chars//8))
                if delivered:
                    model_context["published_artifacts"] = delivered
        if options.result_id:
            model_context["request_source"] = options.result_id
            if available_artifacts:
                requested_artifacts = await asyncio.to_thread(self.artifacts.published, user, sid, pinned,
                    limit=min(1800, self.gateway.limits.context_chars//8))
                if requested_artifacts:
                    model_context["request_artifacts"] = requested_artifacts
            source = display_list(pinned[0])
            scoped = preview({"candidates": source} if source else {"current": {"result_id": options.result_id, "path": "", "kind": "object"}},
                {options.result_id: pinned[0]}, 1200) if source or isinstance(pinned[0].get("data"), dict) else {}
            for row in scoped.get("candidates", {}).get("items", []):
                row["handle"] = "source:"+row["handle"].rsplit(":", 1)[-1]
            if scoped.get("current"):
                scoped["current"]["handle"] = "source"
            model_context["request_objects"] = scoped
        if issue:
            model_context["references"].pop("current", None)
            model_context["reference_issue"] = {"message": issue, "identifier": selection, "candidates": matches}
        previous = context.get("pending")
        if previous:
            payload_parent = previous["task_id"]
            waiting = await asyncio.to_thread(self.store.task, user, sid, payload_parent)
            parent_payload = json.loads(waiting["payload"])
            operations = parent_payload.get("operations", [])
            if parent_payload.get("diagnostics_exposed"):
                model_context["response_guard"] = {"labels": parent_payload.get("response_labels", {}),
                    "private_diagnostics": parent_payload.get("private_diagnostics", True)}
            elif any(attempt.get("error") for item in operations for attempt in item.get("attempts", [])):
                model_context["response_guard"] = {"labels": {item["id"]: item["description"] for item in operations}}
            if operations:
                model_context["pending"] = {**previous, "operations": Operations(operations).view()}
            handles = pending_objects(parent_payload)
            if handles:
                ids = list(dict.fromkeys(ref["result_id"] for ref in handles.values()))
                cards = await asyncio.to_thread(self.store.selected_results, user, sid, ids)
                model_context["pending"]["objects"] = scoped_preview(handles,
                    {card["result_id"]: card for card in cards}, min(1800, self.gateway.limits.context_chars//8))
        else:
            payload_parent = None
        await self._write(user, sid, tid, context=context)
        return context, model_context, payload_parent

    async def _reference_view(self, user, sid, state):
        ids = list(dict.fromkeys(ref["result_id"] for ref in all_references(state)))
        if not ids:
            return {}
        cards = await asyncio.to_thread(self.store.selected_results, user, sid, ids)
        view = preview(state, {card["result_id"]: card for card in cards}, min(4000, self.gateway.limits.context_chars//4))
        if any(state.get(key) and key not in view for key in ("current", "candidates")):
            raise QAError("context_too_large", "对象来源引用超过上下文预算，请缩小请求范围")
        return view

    async def _validate_references(self, user, sid, state, patch, extra=()):
        cards = {card["result_id"]: card for card in extra}
        ids = list(dict.fromkeys(ref["result_id"] for ref in all_references(patch) if ref["result_id"] not in cards))
        if ids:
            cards.update((card["result_id"], card) for card in
                await asyncio.to_thread(self.store.selected_results, user, sid, ids))
        return apply_update(state, patch, cards)

    async def _read_result(self, user, sid, values):
        if values.result_id is None:
            if values.path:
                raise QAError("invalid_parameters", "指定path时须同时提供result_id")
            limit = min(values.limit, 8)
            items, more = await asyncio.to_thread(self.store.result_refs, user, sid, values.offset, limit)
            result = {"items": items}
            if more:
                result["next_offset"] = values.offset+limit
            saved = await asyncio.to_thread(self.store.session, user, sid)
            selected = json.loads(saved["context"]).get("references", {}).get("selected", [])
            if selected:
                result.update(selected=selected[values.offset:values.offset+limit], selected_total=len(selected),
                    selected_handles=["selected:"+str(index+1) for index in range(values.offset, min(len(selected), values.offset+limit))])
                if values.offset+limit<len(selected):
                    result["selected_next_offset"] = values.offset+limit
            return result
        cards = await asyncio.to_thread(self.store.results, user, sid, None, values.result_id)
        if not cards:
            raise QAError("result_not_found", "当前会话中不存在此结果", 404)
        data, more = slice_result(cards[0].get("data"), values.path, values.offset, values.limit)
        original = data
        count = len(data) if isinstance(data, list) else None
        field_paths = None
        budget = self.gateway.limits.result_chars
        if isinstance(data, dict) and len(encode(data))>budget:
            field_paths, page = {}, {}
            for key, value in data.items():
                pointer = values.path+"/"+str(key).replace("~", "~0").replace("/", "~1")
                proposed = {**field_paths, key: pointer}
                if len(encode(proposed))>budget//2:
                    break
                field_paths, page = proposed, {**page, key: value}
            if data and not page:
                raise QAError("context_too_large", "字段目录超过读取预算，请缩小范围或指定字段路径")
            more = more or len(page)<len(data)
            data = page
            budget = max(4, budget-len(encode(field_paths))-32)
        page_count = len(data) if isinstance(data, dict) else values.limit
        data, truncated = project(data, budget)
        if count is not None and isinstance(data, list):
            for index, row in enumerate(data):
                if row in ({}, []) and original[index] not in ({}, []):
                    data = data[:index]
                    truncated = True
                    break  # A budget placeholder is not a consumed source row.
        result = {"result_id": values.result_id, "data": data}
        if field_paths is not None:
            result["field_paths"] = field_paths
        if count is not None:
            visible = len(data) if isinstance(data, list) else 0
            if count and not visible:
                raise QAError("context_too_large", "当前分页内容超过读取预算，请缩小分页或指定字段路径")
            if more or visible<count:
                result["next_offset"] = values.offset+visible
        elif more:
            result["next_offset"] = values.offset+page_count
        if truncated:
            result["truncated"] = True
        if cards[0].get("content"):
            result["content"] = self._evidence(cards[0])["content"]
        return result

    def _evidence(self, card):
        return evidence(card, self.gateway.limits.result_chars)

    async def _reply(self, user, sid, tid, messages, definitions, answer=None, phase=None, waiting=None, *, tool_choice="required"):
        original_text = answer["text"] if answer is not None else None
        deadline = asyncio.get_running_loop().time()+self.gateway.limits.model_timeout
        current = messages
        if tid in self.context_windows:
            current = await self._rebuild_context(user, sid, tid, messages, definitions,
                ceiling=self.context_windows[tid])
        try:
            return await self._reply_once(user, sid, tid, current, definitions, answer, phase, waiting, deadline, tool_choice=tool_choice)
        except QAError as exc:
            if exc.code!="context_too_large" or (answer is not None and answer["text"]!=original_text):
                raise
            rejected_size = (exc.detail or {}).get("input_tokens_estimate")
            ceiling = min(self.context_windows.get(tid, self.dialogue.input_budget),
                int(rejected_size*0.8) if rejected_size else self.dialogue.input_budget)
            bounded = await self._rebuild_context(user, sid, tid, messages, definitions,
                rejected_size=rejected_size, ceiling=ceiling)
            if bounded==current:
                raise exc  # Never send an unchanged rejected input.
            self.context_windows[tid] = ceiling
            return await self._reply_once(user, sid, tid, bounded, definitions, answer, phase, waiting, deadline, tool_choice=tool_choice)

    async def _rebuild_context(self, user, sid, tid, messages, definitions, *, rejected_size=None, ceiling=None):
        ids = []
        for message in messages:
            if isinstance(message, ToolMessage) and (message.name or "").startswith("mcp_"):
                value = json.loads(message.content)
                if isinstance(value, dict) and value.get("result_id"):
                    ids.append(value["result_id"])
        # Ownership and complete snapshots are checked here, outside the model.
        # Recovery cannot dispatch MCP or change operation state.
        cards = await asyncio.to_thread(self.store.selected_results, user, sid, list(dict.fromkeys(ids))) if ids else []
        task = await asyncio.to_thread(self.store.task, user, sid, tid)
        required = recovery_evidence(json.loads(task["payload"]), cards)
        try:
            bounded = self.dialogue.recover(messages, definitions, cards,
                rejected_size=rejected_size, required=required, ceiling=ceiling)
        except QAError as exc:
            log.warning("Context recovery unavailable: task=%s budget=%s", tid, encode(exc.detail or {}))
            raise
        log.info("Context rebuilt: task=%s artifacts=%s input_estimate=%s provider_rejection=%s",
            tid, len(cards), self.dialogue.input_size(bounded, definitions), rejected_size is not None)
        return bounded

    async def _reply_once(self, user, sid, tid, messages, definitions, answer=None, phase=None, waiting=None, deadline=None, *, tool_choice="required"):
        started, first_chunk = time.monotonic(), None
        full, buffer, flushed, sent = None, "", time.monotonic(), False
        output_limit = False
        deadline = deadline if deadline is not None else asyncio.get_running_loop().time()+self.gateway.limits.model_timeout
        try:
            async with (waiting.during("仍在整理本轮需要的信息，请稍候。") if waiting else nullcontext()), aclosing(self.dialogue.respond(messages, definitions, tool_choice=tool_choice)) as response:
                while True:
                    try:
                        async with asyncio.timeout_at(deadline):
                            chunk = await anext(response)
                    except StopAsyncIteration:
                        break
                    except TimeoutError as exc:
                        raise QAError("model_timeout", "模型响应超时，请稍后重试", 504) from exc
                    except QAError:
                        raise
                    except (ValidationError, json.JSONDecodeError) as exc:
                        raise QAError("invalid_tool_call", "模型返回的工具参数无法解析", 502) from exc
                    except Exception as exc:
                        raise QAError("service_unavailable", "模型服务暂不可用，请稍后重试", 503,
                            detail={"phase": "model"}) from exc
                    if first_chunk is None:
                        first_chunk = time.monotonic()-started
                    try:
                        full = chunk if full is None else full+chunk
                    except (ValidationError, ValueError, TypeError) as exc:
                        raise QAError("invalid_tool_call", "模型返回的工具参数无法解析", 502) from exc
                    if answer is None:
                        continue  # Planning text and tool-call fragments stay internal.
                    remaining = max(0, 16000-len(answer["text"]))
                    separator = "\n\n" if not sent and not buffer and answer["text"] else ""
                    raw = str(chunk.text)
                    content = raw[:max(0, remaining-len(separator))]
                    output_limit = bool(raw) and len(raw)+len(separator)>=remaining
                    if content:
                        await phase("answer", "正在生成答复")
                        content = separator+content
                        answer["text"] += content
                        buffer += content
                    if buffer and (not sent or len(buffer)>=40 or time.monotonic()-flushed>=0.1):
                        text, buffer = buffer, ""
                        await self._write(user, sid, tid, {"type": "message", "text": text})
                        flushed, sent = time.monotonic(), True
                    if output_limit:
                        break  # Close the stream rather than consume discarded output.
        finally:
            finish = (getattr(full, "response_metadata", None) or {}).get("finish_reason")
            if answer is not None and (output_limit or finish in {"length", "max_tokens", "max_output_tokens", "content_filter"}):
                answer["incomplete"] = True
                log.warning("Final response incomplete: task=%s reason=%s output_chars=%s",
                    tid, "character_limit" if output_limit else finish, len(answer["text"]))
            log.info("Model request: task=%s tools=%s final=%s first_chunk=%s elapsed=%.3fs",
                tid, len(definitions), answer is not None, first_chunk, time.monotonic()-started)
            if buffer:
                await self._write(user, sid, tid, {"type": "message", "text": buffer})
        try:
            if full is not None:
                self.dialogue.validate_calls(full)
            return message_chunk_to_message(full) if full is not None else AIMessage(content="")
        except (ValidationError, ValueError, TypeError) as exc:
            raise QAError("invalid_tool_call", "模型返回的工具参数无法解析", 502) from exc

    async def _notice(self, user, sid, tid, answer, text):
        text = ("\n\n" if answer["text"] else "")+text
        answer["text"] += text
        await self._write(user, sid, tid, {"type": "message", "text": text})

    async def _failure_reply(self, user, sid, tid, answer, reason, operations, payload):
        reason = operations.resolve_error(reason, payload.get("delivery_sources", []))
        if payload.get("delivery_sources") and not any(item.get("search") for item in operations.deliverable(partial=True)):
            ids = list(dict.fromkeys(rid for item in operations.items for rid in operations.result_ids(item)))
            cards = await asyncio.to_thread(self.store.selected_results, user, sid, ids)
            facts = delivery_status(operations, payload["delivery_sources"], labels=payload.get("response_labels"),
                request=payload.get("message", ""), plan=payload.get("plan"), cards=cards)
            summary = delivery_summary(facts)
            coverage = coverage_summary([card for card in cards if card["result_id"] in payload["delivery_sources"]])
            if coverage:
                summary = (summary + "\n\n" + coverage).strip()
            if summary:
                await self._notice(user, sid, tid, answer, summary)
                return
        operations = response_labels(operations, payload.get("response_labels"))
        for item in operations.items:
            if item.get("inferred") or item["description"] == payload.get("message", "")[:240]:
                item["description"] = item.get("public_label") or ""
        required = operations.required
        subject = required[0].get("public_label") if len(required)==1 else None
        text = self._response_notice(reason, bool(payload.get("delivery")), subject)
        cards = []
        if payload.get("delivery") and payload.get("delivery_sources"):
            ids = list(dict.fromkeys(rid for item in operations.items for rid in operations.result_ids(item)))
            cards = await asyncio.to_thread(self.store.selected_results, user, sid, ids)
            facts = recovery_search_summary(operations, cards, resource_noun=self.agent_profile.resource_noun,
                plan=payload.get("plan"))
            if facts:
                text = facts
        summary = (delivery_summary(delivery_status(operations, payload.get("delivery_sources", []),
            request=payload.get("message", ""), plan=payload["plan"], cards=cards))
            if payload.get("plan") else operations.notice(payload.get("delivery_sources", [])))
        if subject and reason.code=="tool_failed" and not payload.get("delivery"):
            summary = ""  # The named outcome is already explained in the notice.
        if not summary and not operations.required:
            outstanding = list(dict.fromkeys(item["public_label"].strip().rstrip("。.;；") for item in operations.items
                if item.get("inferred") and item["state"]!="succeeded" and item.get("public_label", "").strip()))
            if outstanding:
                summary = "尚待获取："+"；".join(outstanding)+"。"
        await self._notice(user, sid, tid, answer, text+("\n\n"+summary if summary else ""))

    @staticmethod
    def _delivery_error(payload, execution):
        """Use the same receipt and outcome gates on every terminal path."""
        if error := execution.operations.error(payload.get("delivery_sources", [])):
            return error
        try:
            require_delivery(payload.get("plan"), execution.operations, execution.cards.values())
        except QAError as error:
            return error
        return None

    async def _finish_task(self, user, sid, tid, payload, execution, answer, reason=None):
        reason = reason or self._delivery_error(payload, execution)
        reason = execution.operations.resolve_error(reason, payload.get("delivery_sources", []))
        error = {"code": reason.status, "error_code": reason.code, "message": self._response_notice(reason)} if reason else None
        if reason and reason.detail:
            error["detail"], _ = project(reason.detail, 1200)
        await asyncio.to_thread(self.store.finish, user, sid, tid, "FAILED" if reason else "COMPLETED",
            message=answer["text"], error=error)

    @staticmethod
    def _infer_delivery_goal(operations):
        """A native receipt is not automatically an independently requested artifact.

        Without declared outcomes, explicit delivery can confirm one inferred
        operation. Object provenance does not establish a prerequisite: two
        requested results may reference the same object through each other.
        Auxiliary scope must come from supporting metadata or a plan.
        """
        if operations.required:
            return
        candidates = [item for item in operations.items if item.get("inferred")]
        if len(candidates)==1:
            candidates[0]["required"] = True
        elif candidates:
            raise QAError("invalid_delivery", "存在多个独立成果，请明确它们分别满足的用户目标", detail={
                "guidance": "Declare the independent requested outcomes with remember.goals, then select eligible deliver_results.confirmations. Keep existing source references and receipts; do not re-execute satisfied work. Use a plan only for dependencies or plan-required capabilities.",
                "candidates": [{"tool": item.get("capability"), "object": item.get("target")} for item in candidates]})

    @staticmethod
    def _search_policies(tool, operations, goal=None):
        return {item["id"]: SearchRun(item["search"]).descriptor.policy for item in operations.items
            if item.get("capability") == {"server": tool.server, "name": tool.name} and item.get("search")
            and (item["id"] == goal if goal else not item["search"]["done"])}

    @staticmethod
    def _task_policy(tool, operations, goal=None):
        """Use the selected snapshot; an unselected schema accommodates all choices."""
        descriptor = profile(tool)
        if descriptor.search is None:
            return None
        policies = list(DatasetQA._search_policies(tool, operations, goal).values())
        if not policies:
            return descriptor.search.policy
        return SearchPolicy(candidate_stop=max(p.candidate_stop for p in policies),
            keyword_limit=max(p.keyword_limit for p in policies))

    @staticmethod
    def _search_continuations(tools, execution, payload):
        """Expose only the missing keywords of an already scoped search."""
        saved = payload.get("plan")
        if saved and saved.get("reviewed") != saved["revision"]:
            return {}
        owned = set(saved["operations"].values()) if saved else None
        available = {}
        for item in execution.unfinished_searches:
            if ((owned is not None and item["id"] not in owned) or item["id"] in execution.blocked
                    or item["state"] != "succeeded" or not SearchRun(item["search"]).needs_keywords):
                continue
            if not saved and any(other.get("required", True) and other["state"] == "pending"
                    and not other.get("search") and other.get("capability") == item.get("capability")
                    for other in execution.operations.items):
                # A separately declared outcome still needs its first business
                # arguments. Do not replace that entry point with continuation.
                continue
            for alias, tool in tools.loaded.items():
                if item.get("capability") == {"server": tool.server, "name": tool.name}:
                    available.setdefault(alias, []).append(item)
        return available

    @staticmethod
    def _continuation_schema(goals):
        return {"type": "object", "additionalProperties": False,
            "properties": {
                GOAL: {"type": "string", "enum": [item["id"] for item in goals],
                    "description": "Continue this saved search goal: " + encode([
                        {"id": item["id"], "description": item["description"]} for item in goals])},
                TASK: {"type": "object", "additionalProperties": False,
                    "properties": {"keywords": {"type": "array", "minItems": 1,
                        "maxItems": max(SearchRun(item["search"]).maximum_keywords - len(item["search"]["keywords"])
                            for item in goals),
                        "uniqueItems": True, "items": {"type": "string", "minLength": 1, "maxLength": 2000},
                        "description": "Supply useful unused variants together within the remaining slots; do not invent filler. Runtime stops early when enough candidates are found and retains original phrases, filters, source and receipts."}},
                    "required": ["keywords"]}}, "required": [GOAL, TASK]}

    def _action_definitions(self, tools, execution, payload, model_context, round_index):
        """One action projection for model input and post-action feedback."""
        saved = payload.get("plan")
        planning = bool(payload.get("planning") or saved)
        continuations = self._search_continuations(tools, execution, payload)
        closing = (round_index == self.gateway.limits.max_rounds - 1 and bool(execution.cards)
            and not execution.unfinished_searches
            and (not execution.operations.required or execution.finalizing))
        actions = execution.actions(tools.loaded, planning=planning, plan=saved,
            closing=closing, continuations=continuations)
        if tools.loaded and any(profile(tool).search or profile(tool).atomic for tool in tools.loaded.values()):
            catalogues = [tools.cached_tools(server) for server in tools.servers]
            if all(catalogue is not None for catalogue in catalogues) and all(
                    tool.alias in tools.loaded for catalogue in catalogues for tool in catalogue):
                actions -= {"list_mcp_servers", "load_mcp_tools"}
        definitions = self._definitions([item for item in [*builtin_definitions(
            planning or (not execution.reviewing_scope and any(profile(tool).plan_required for tool in tools.loaded.values())),
            artifacts=bool(model_context.get("artifact_catalog")) or any(card.get("file_artifact") for card in execution.cards.values()),
            agent_profile=self.agent_profile), *tools.definitions()]
            if item["function"]["name"] in actions], tools, execution)
        for index, item in enumerate(definitions):
            if (item["function"]["name"] == "remember" and saved
                    and saved.get("reviewed") != saved["revision"]):
                item = definitions[index] = deepcopy(item)
                schema = item["function"]["parameters"]
                schema["properties"] = {"plan": schema["properties"]["plan"]}
                schema["required"] = ["plan"]
                schema.get("$defs", {}).pop("Goal", None)
                description = item["function"]["description"].removeprefix(INPUTS["remember"][1])
                item["function"]["description"] = (
                    "Revise the saved plan only if its scope or constraints need correction. "
                    "If already correct, call review_plan instead of saving it again." + description)
            if item["function"]["name"] == "review_plan" and saved:
                item = definitions[index] = deepcopy(item)
                schema = item["function"]["parameters"]
                schema["properties"]["revision"]["const"] = saved["revision"]
                schema["properties"]["covered"]["items"]["enum"] = [value["key"] for value in saved["spec"]["outcomes"]]
                schema["properties"]["covered"]["uniqueItems"] = True
            if item["function"]["name"] == "remember" and (execution.reviewing_scope or continuations) and not planning:
                item = definitions[index] = deepcopy(item)
                goal = item["function"]["parameters"]["$defs"]["Goal"]["properties"]["tool"]
                if tools.loaded:
                    goal["enum"] = list(tools.loaded)
                goal["description"] = "Loaded capabilities for requested outcomes: " + encode([
                    {"tool": alias, "server": tool.server,
                        "source": profile(tool).routing.source if profile(tool).routing else "",
                        "description": tool.description[:240]}
                    for alias, tool in tools.loaded.items()])
                item["function"]["description"] += (
                    " Review saved evidence before execution. Deliver if it covers the request, otherwise declare "
                    "the requested goals; confirm sufficient existing receipts without repeating MCP. "
                    "Use planning=true only if missing work needs dependencies or a plan-required capability.")
            if goals := continuations.get(item["function"]["name"]):
                item = definitions[index] = deepcopy(item)
                item["function"]["parameters"] = self._continuation_schema(goals)
                item["function"]["description"] = "Continue an existing bounded search by supplying additional keywords only."
        return definitions, closing

    def _continue_searches(self, native, tools, execution, payload):
        """Bind a narrow model decision to saved parameters, never model IDs or filters."""
        available = self._search_continuations(tools, execution, payload)
        calls, bindings = [], {}
        for call in native:
            goals = available.get(call["name"], [])
            if not goals:
                raise QAError("invalid_parameters", "此调用没有可继续的检索目标，请使用当前工具定义")
            error = next(Draft202012Validator(self._continuation_schema(goals)).iter_errors(call["args"]), None)
            if error:
                raise QAError("invalid_parameters", "继续检索只需选择已有目标并补充关键词", detail={
                    "path": list(error.absolute_path), "constraint": error.validator,
                    "guidance": "Use only __qa_goal and __qa_task={keywords:[...]}; saved business parameters are supplied by runtime."})
            operation = next(item for item in goals if item["id"] == call["args"][GOAL])
            if operation["id"] in bindings.values():
                raise QAError("invalid_parameters", "同一检索目标每轮只需提交一次关键词补充")
            search = SearchRun(operation["search"])
            keywords = call["args"][TASK]["keywords"]
            arguments = {**deepcopy(search.state["base"]), search.descriptor.query: keywords[0],
                TASK: {"complete_request": bool(operation.get("direct")), "keywords": keywords,
                    "original_keywords": search.state.get("original_keywords")}}
            if not payload.get("plan"):
                # ReAct continuations retain normal scope/target admission.
                # A saved search is not a scheduled Plan step.
                arguments[GOAL] = operation["id"]
            calls.append({**call, "args": arguments})
            bindings[call["id"]] = operation["id"]
        return calls, bindings

    @staticmethod
    def _definitions(definitions, tools, execution):
        """Expose grounded choices for ambiguous calls and late outcome confirmation."""
        result = []
        source_contracts = any((descriptor := profile(tool)).artifact and descriptor.artifact.consume
            and descriptor.routing and "export" in descriptor.routing.operations for tool in tools.loaded.values())
        visible = {definition["function"]["name"] for definition in definitions}
        confirmations = execution.operations.confirmable({card["result_id"] for card in execution.cards.values()})
        for definition in definitions:
            if (definition["function"]["name"] == "remember" and not execution.operations.required
                    and not execution.unfinished_searches):
                definition = deepcopy(definition)
                step = definition["function"]["parameters"].get("$defs", {}).get("WorkflowStep", {})
                step.get("properties", {}).pop("goal", None)
            definition = workflow_definition(definition, tools.loaded, visible)
            if definition["function"]["name"] == "remember" and not source_contracts:
                definition = deepcopy(definition)
                contracts = definition["function"]["parameters"].get("$defs", {})
                for contract in contracts.values():
                    contract.get("properties", {}).pop("source_requirements", None)
                contracts.pop("SourceRequirements", None)
            if definition["function"]["name"]=="deliver_results" and confirmations:
                # The model reviews semantic sufficiency; the runtime validates
                # provenance. Offering this explicit association avoids both a
                # second MCP execution and guessing by capability alone.
                definition = deepcopy(definition)
                item = OutcomeConfirmation.model_json_schema()
                item["properties"]["goal"]["enum"] = list(confirmations)
                item["properties"]["goal"]["description"] += " Choices: "+encode([
                    {"goal": key, "description": execution.operations.get(key)["description"], "result_ids": ids}
                    for key, ids in confirmations.items()])
                item["properties"]["result_ids"]["items"]["enum"] = list(dict.fromkeys(
                    rid for ids in confirmations.values() for rid in ids))
                item["properties"]["result_ids"]["uniqueItems"] = True
                definition["function"]["parameters"] = {"type": "object", "additionalProperties": False,
                    "properties": {"confirmations": {"type": "array", "minItems": 1, "maxItems": len(confirmations),
                        "items": item}}, "required": ["confirmations"]}
            tool = tools.loaded.get(definition["function"]["name"])
            if tool is not None and adapted(tool):
                capability = {"server": tool.server, "name": tool.name}
                descriptor = profile(tool)
                policy = DatasetQA._task_policy(tool, execution.operations) if descriptor.search else None
                policies = DatasetQA._search_policies(tool, execution.operations) if descriptor.search else {}
                mixed_policies = len({(p.candidate_stop, p.keyword_limit) for p in policies.values()}) > 1
                if descriptor.search and (policy != descriptor.search.policy or mixed_policies):
                    definition = deepcopy(definition)
                    task = directive_schema(descriptor, policy)
                    if mixed_policies:
                        task["properties"]["keywords"]["description"] = (
                            "Continue the selected goal's saved discovery: original request phrases precede rewrites. "
                            "Do not change its original subjects, filters or source. Each goal's policy is shown in __qa_goal choices. "
                            "The shared maxItems only accommodates all choices; runtime enforces the selected goal's keyword and candidate bounds.")
                    definition["function"]["parameters"]["properties"][TASK] = task
                goals = [item for item in execution.operations.required if item.get("capability")==capability]
                if (descriptor.artifact and descriptor.artifact.consume and descriptor.routing
                        and "export" in descriptor.routing.operations and len(descriptor.routing.operations) > 1
                        and TASK in definition["function"]["parameters"].get("properties", {})
                        and not (goals and all(item.get("intent", {}).get("operation") for item in goals))):
                    definition = deepcopy(definition)
                    schema = definition["function"]["parameters"]
                    task = schema["properties"][TASK]
                    task["properties"]["operation"] = {"type": "string", "enum": descriptor.routing.operations}
                    task.setdefault("required", []).append("operation")
                    if TASK not in schema.setdefault("required", []):
                        schema["required"].append(TASK)
                if (export_operation(descriptor)
                        and TASK in definition["function"]["parameters"].get("properties", {})
                        and not any(server == tool.server for server, _ in execution.produced_sources)
                        and not (goals and all(item.get("intent", {}).get("source_requirements") is not None for item in goals))):
                    definition = deepcopy(definition)
                    schema = definition["function"]["parameters"]
                    task = schema["properties"][TASK]
                    field = task["properties"]["source_requirements"]
                    task["properties"]["source_requirements"] = {**next(
                        variant for variant in field["anyOf"] if variant.get("type") == "object"),
                        "description": field["description"]}
                    task.setdefault("required", []).append("source_requirements")
                    if TASK not in schema.setdefault("required", []):
                        schema["required"].append(TASK)
                if descriptor.atomic and not descriptor.search:
                    definition = deepcopy(definition)
                    # Declared goals supply scope. Otherwise expose the needed
                    # task directly; keep legacy supporting-only admission in
                    # the runtime contract. Remove only our appended condition.
                    schema = definition["function"]["parameters"]
                    schema["allOf"].pop()
                    if not schema["allOf"]:
                        schema.pop("allOf")
                    if not goals and TASK not in schema.get("required", []):
                        schema.setdefault("required", []).append(TASK)
                if len(goals)>1:
                    choices = [item for item in goals if item["id"] not in execution.blocked]
                    if not choices:
                        continue
                    definition = deepcopy(definition)
                    definition["function"]["parameters"].setdefault("properties", {})[GOAL] = {
                        "type": "string", "enum": [item["id"] for item in choices],
                        "description": "Choose the supplied outcome served by this call: "+encode(
                            [{"id": item["id"], "description": item["description"],
                                **({"search_policy": policies[item["id"]].model_dump()} if item["id"] in policies else {})}
                                for item in choices])}
            result.append(definition)
        return result

    async def _deliver(self, user, sid, tid, arguments, payload, execution=None, partial=False, confirm=False):
        if execution is not None and not partial:
            require_delivery(payload.get("plan"), execution.operations, execution.cards.values())
        values = INPUTS["deliver_results"][0].model_validate(arguments)
        if confirm and not values.result_ids and not values.confirmations:
            self._require_lookup_target(payload, execution)
        result_ids = list(dict.fromkeys(values.result_ids))
        operations = Operations(execution.operations.items) if execution is not None else None
        if values.confirmations and operations is None:
            raise QAError("invalid_delivery", "确认已有结果需要本轮的执行证据")
        if operations is not None:
            available = {card["result_id"] for card in execution.cards.values()}
            if values.confirmations:
                operations.confirm([value.model_dump() for value in values.confirmations], available)
            if confirm:
                self._infer_delivery_goal(operations)
            if "result_ids" not in values.model_fields_set:
                result_ids = operations.delivery_ids()
            result_ids = operations.delivery_sources(result_ids)
            try:
                operations.validate_delivery(result_ids, partial)
            except QAError as exc:
                # Delivery is atomic: the clone's confirmations are discarded on
                # rejection. Recovery must advertise the original choices, or
                # partial confirmations alternate forever between pending goals.
                choices = execution.operations.confirmable(available)
                if choices:
                    detail = dict(exc.detail or {})
                    detail["pending"] = [item["id"] for item in execution.operations.required
                        if item["state"] in {"pending", "running"}]
                    detail.update(confirmations=[{"goal": key, "result_ids": ids} for key, ids in choices.items()],
                        guidance="No confirmations from this rejected delivery were committed. Review the available evidence, then submit all applicable confirmations together as confirmations=[{goal: supplied_goal, result_ids: selected_successful_ids}]. Each selected receipt must satisfy its outcome. Otherwise execute genuinely missing work before delivery. An unchanged empty delivery call cannot resolve pending outcomes; do not rerun already satisfied MCP operations.")
                    raise QAError(exc.code, "已有成功结果尚未与后补目标关联，请明确确认其满足的目标", exc.status, detail=detail) from exc
                raise
        cards = await asyncio.to_thread(self.store.selected_results, user, sid, result_ids)
        if any("resource" in card for card in cards):
            raise QAError("invalid_delivery", "文件定位来源不能作为内容查询结果交付，请先执行所需工具")
        patch = values.references.model_dump(exclude_unset=True) if values.references else {}
        cards, combined, lineage, patch = prepare_delivery(cards, operations, prefix=tid,
            plan=payload.get("plan"), title=values.title, merge_path=values.merge_path, references=patch)
        if patch:
            saved = await asyncio.to_thread(self.store.session, user, sid)
            await self._validate_references(user, sid, json.loads(saved["context"]).get("references", {}), patch, cards)
        if len(encode({"items": [public_result(card) for card in cards]}).encode("utf-8")) > self.gateway.limits.result_bytes:
            raise QAError("result_too_large", "展示结果超过运行预算，请缩小交付范围")
        for card in combined:
            await self._write(user, sid, tid, card=card)
        payload["delivery"] = [card["result_id"] for card in cards]
        if lineage:
            payload["delivery_lineage"] = lineage
        if execution is not None:
            payload["delivery_sources"] = result_ids
            payload["operations"] = operations.items
        if patch:
            payload["references"] = patch
        await self._write(user, sid, tid, payload=payload)
        if execution is not None:
            execution.operations = operations
        return {"result_ids": payload["delivery"]}

    @staticmethod
    def _require_lookup_target(payload, execution):
        """An explicit finish decision may explain an empty lookup without a repair loop.

        Never infer completion or close independent/bound work from an auxiliary
        search. Its receipts remain supporting evidence, not user artifacts.
        """
        if execution is None or payload.get("plan") or execution.unfinished_searches:
            return
        goals = execution.operations.required
        if (len(goals) > 1 or any(item["state"] != "pending" or item.get("target") for item in goals)
                or execution.operations.delivery_ids()):
            return
        if ids := empty_lookup_ids(execution.operations, execution.cards.values()):
            raise QAError("no_matches", "本次检索没有找到可继续处理的对象", 404, detail={"result_ids": ids})

    async def _fallback_delivery(self, user, sid, tid, payload, execution, required=False):
        if "delivery" in payload:
            return
        if required:
            self._require_lookup_target(payload, execution)
        cards = execution.operations.delivery_ids(partial=not required)
        if cards:
            try:
                await self._deliver(user, sid, tid, {"result_ids": cards}, payload, execution, partial=not required)
            except QAError as exc:
                if required or exc.code!="invalid_delivery":
                    raise
        elif not cards and execution.operations.required and all(item["output"]=="answer" for item in execution.operations.required):
            await self._deliver(user, sid, tid, {"result_ids": []}, payload, execution, partial=not required)
        elif payload.get("plan") and execution.operations.required and all(
                item["state"] == "unavailable" for item in execution.operations.required):
            await self._deliver(user, sid, tid, {"result_ids": []}, payload, execution, partial=not required)
        elif required:
            raise QAError("invalid_delivery", "未明确选择需要展示的结果；原始工具结果已保存")

    async def _context_response(self, user, sid, tid, arguments, payload, execution, tools):
        values = INPUTS["respond_from_context"][0].model_validate(arguments)
        if execution.operations.items or execution.cards or execution.failures:
            raise QAError("invalid_parameters", "本轮已有执行任务，请先完成或准确交付其结果，不能改为未执行答复")
        ids = list(dict.fromkeys(values.result_ids))
        if ids:
            await asyncio.to_thread(self.store.selected_results, user, sid, ids)
        if values.mode=="unsupported" and tools.servers and not tools.discovery_status()["complete"]:
            raise QAError("invalid_parameters", "请先查看相关服务的能力定义，再说明当前能力限制", detail={
                "discovery_state": tools.discovery_status(limit=8),
                "guidance": "Inspect relevant pending capabilities, including other sources when needed. Unavailable services mean support is unverified, not absent; do not repeat their discovery. You may explain only the verified limits via conversation mode, without claiming external results."})
        payload["response_basis"] = {"mode": values.mode, "reason": values.reason,
            "result_ids": ids, "executed": False}
        if values.mode=="unsupported":
            payload["response_basis"]["available_capabilities"] = [
                {"server": tool.server, "name": tool.name, "description": tool.description[:400]}
                for tool in tools.loaded.values()]
        await self._write(user, sid, tid, payload=payload)
        return {"ready": True, "executed": False, "evidence_ids": ids}

    async def _save_tool_result(self, user, sid, tid, tool, output, operation_id, key, result_id, execution, payload, arguments=None, *, source_id=None):
        descriptor = profile(tool)
        operation = execution.operations.get(operation_id) or {}
        intent = operation.get("intent", {})
        export = export_operation(descriptor, intent)
        if (arguments is not None and descriptor.artifact and descriptor.artifact.consume
                and export):
            source = await asyncio.to_thread(self.artifacts.authorize, user, tool.server,
                arguments[descriptor.artifact.consume])
            validate_export(tool, output.data, source)
        marker = (key, fingerprint(output.payload()))
        card = execution.cards.get(marker)
        created = card is None
        if created:
            metadata = tool.meta.get("piflow", {})
            view = metadata.get("view_type", "tool_result") if isinstance(metadata, dict) else "tool_result"
            card = {"result_id": result_id, "view_type": view,
                "title": f"{tool.server} · {tool.title}", **output.payload()}
            if descriptor.result and descriptor.result.coverage:
                try:
                    coverage = at_path(output.data, descriptor.result.coverage)
                    if isinstance(coverage, dict):
                        card["coverage"] = {key: coverage[key] for key in ("state", "requested_count", "matched_count") if key in coverage}
                        for field in ("missing", "unverified"):
                            if isinstance(coverage.get(field), list):
                                card["coverage"][field] = [value for value in coverage[field][:5]
                                    if isinstance(value, str) and len(value) <= 160]
                except QAError:
                    pass  # Unproved coverage preserves the usable file as partial.
            if identity := object_identity(descriptor):
                card["object_identity"] = identity
            if descriptor.directory and arguments is not None:
                try:
                    source_id = source_id or source_identity(self.gateway.configured_servers()[tool.server])
                    card["directory_receipt"] = directory_receipt(tool, source_id, arguments)
                    card["directory_receipt"]["entry_count"] = len(descriptor.directory.rows(output.data))
                except (QAError, KeyError):
                    # Optional provenance must not discard a successful result.
                    # Without a complete scope it cannot authorize later paths.
                    log.info("Directory receipt scope unavailable: task=%s tool=%s", tid, tool.alias)
            if spec := descriptor.artifact:
                aid = await asyncio.to_thread(self.artifacts.register, user, sid, card, tool, spec)
                if aid:
                    card["file_artifact"] = aid
        execution.operations.finish(operation_id, key, result_id=card["result_id"],
            acceptance=descriptor.result.assess(output.data) if descriptor.result else None)
        if descriptor.search and not operation.get("search"):
            operation["collection_count"] = len({record_key(row, descriptor.search.identity,
                identity_mode=descriptor.search.identity_mode) for row in SearchRun.rows(output.data, descriptor.collection)})
        if descriptor.artifact and card.get("file_artifact"):
            resource = at_path(card["data"], descriptor.artifact.path)
            execution.produced_sources.add((tool.server, resource["source_ref"]))
        self._register_objects(tool, card, payload)
        if payload.get("plan"):
            payload["plan"]["acceptance"] = outcome_status(payload["plan"], execution.operations,
                [*execution.cards.values(), card])
        await self._write(user, sid, tid, card=card if created else None, payload=payload)
        execution.cards[marker] = card
        execution.failures.pop(operation_id or key, None)
        if created and arguments is not None and descriptor.directory:
            try:
                dataset = await self._target_record(user, sid, operation.get("target"))
                indexed = await self.resources.observe(user, tool, arguments, output.data, dataset, source_id=source_id)
                if indexed is not None:
                    # A newly completed prerequisite changes the evidence.
                    # Earlier negative location lookups must not mask it.
                    payload.pop("resource_lookups", None)
                    await self._write(user, sid, tid, payload=payload)
            except Exception as exc:
                # Indexing is auxiliary; the original MCP artifact stays valid.
                log.warning("Directory index observation deferred: code=%s", getattr(exc, "code", type(exc).__name__))
        log.info("Outcome recorded: task=%s operation=%s result=%s signature=%s required=%s inferred=%s",
            tid, operation_id, card["result_id"], key[:12], operation.get("required", True), operation.get("inferred", False))
        return card, created

    async def _invoke_mcp(self, user, tid, key, tool, arguments, tools, artifact_deadline, *, isolated=False):
        """Apply the same authorization and execution identity to every dispatch."""
        descriptor = profile(tool)
        async with self._foreground_mcp():
            metadata = None
            try:
                if descriptor.artifact:
                    if descriptor.artifact.consume:
                        await asyncio.to_thread(self.artifacts.authorize, user, tool.server,
                            arguments[descriptor.artifact.consume])
                    if descriptor.artifact.execution_context:
                        metadata = execution_metadata(user, tid+":"+key, arguments,
                            artifact_deadline-time.monotonic())
            except QAError as exc:
                exc.detail = {**(exc.detail if isinstance(exc.detail, dict) else {}), "dispatched": False}
                raise
            invoke = tools.call_isolated if isolated else tools.call
            return await invoke(tool.alias, arguments, **({"metadata": metadata} if metadata else {}))

    async def _parallel_reads(self, user, sid, tid, calls, bindings, tools, execution, payload, first_result, phase, waiting, *, artifact_deadline):
        """Only independent, fully validated, read-only/idempotent work overlaps.

        Reserve calls and persist running receipts before dispatch. Each completed
        result is then persisted serially, even while another read is still waiting.
        """
        if len(calls)<2 or self.gateway.limits.max_parallel_reads<2 or execution.calls+len(calls)>self.gateway.limits.max_calls:
            return {}
        proposed, specs, outcomes = Operations(execution.operations.items), {}, {}
        identities, operation_ids = set(), set()
        for index, call in enumerate(calls):
            tool = tools.loaded.get(call["name"])
            args, error, _ = execution.prepared.get(call["id"], (None, None, None))
            operation_id = bindings.get(call["id"])
            if (execution.operations.get(operation_id) or {}).get("search"):
                return {}  # Discovery owns sequential, early-stopping pagination.
            if not Execution.reusable(tool) or args is None or error or not operation_id or operation_id in operation_ids:
                return {}
            key = fingerprint([operation_id, call["name"], args])
            invocation = fingerprint([tool.server, tool.name, args])
            if invocation in identities or execution.completed(key) or proposed.receipt(invocation, operation_id):
                return {}
            descriptor = profile(tool)
            presentation = result_presentation(tool, descriptor)
            try:
                proposed.start(operation_id, key, {"server": tool.server, "name": tool.name}, True, invocation, presentation)
            except QAError:
                return {}  # Serial handling retains the precise validation feedback.
            specs[call["id"]] = (operation_id, key, args, f"{tid}:{first_result+index}")
            identities.add(invocation)
            operation_ids.add(operation_id)
        execution.operations = proposed
        payload["operations"] = proposed.items
        execution.calls += len(calls)
        await phase("execute", f"正在并行查询 {len(calls)} 项独立信息", payload=payload)

        async def execute(call):
            _, key, arguments, _ = specs[call["id"]]
            return await self._invoke_mcp(user, tid, key, tools.loaded[call["name"]], arguments, tools,
                artifact_deadline, isolated=True)

        async def persist(call, result, error):
            operation_id, key, args, result_id = specs[call["id"]]
            if error is not None:
                execution.operations.finish(operation_id, key, error=error)
                execution.failures[operation_id] = error
                await self._write(user, sid, tid, payload=payload)
                outcomes[call["id"]] = {"error": error}
            else:
                tool, output = result
                card, _ = await self._save_tool_result(user, sid, tid, tool, output, operation_id, key,
                    result_id, execution, payload, args, source_id=source_identity(tools.servers[tool.server]))
                outcomes[call["id"]] = {"card": card}

        async with waiting.during("正在等待并行查询返回，已完成的信息会及时保存。"):
            await run_read_batch(calls, execute, persist, self.gateway.limits.max_parallel_reads)
        return outcomes

    async def _fast_delivery(self, user, sid, tid, payload, execution, context):
        """Close settled outcomes from receipts without another model selection."""
        if any(item.get("search") and not item["search"]["done"] for item in execution.operations.items):
            return False
        goals = execution.operations.required
        assessments = [execution.operations.assessment(item) for item in goals]
        if payload.get("plan"):
            try:
                require_delivery(payload["plan"], execution.operations, execution.cards.values())
            except QAError:
                plan = payload["plan"]
                assessments = [value["state"] for value in plan.get("acceptance", {}).values()]
                if plan.get("reviewed") != plan["revision"] or not assessments:
                    return False
                if any(state not in {"accepted", "unavailable", "incomplete"} for state in assessments):
                    return False
        if assessments and "incomplete" in assessments and all(
                state in {"accepted", "unavailable", "incomplete"} for state in assessments):
            # A completed transport is not a fulfilled result contract.
            # Preserve partial evidence without replaying an unchanged call.
            await self._fallback_delivery(user, sid, tid, payload, execution)
            return "delivery" in payload
        if execution.result_ready and not context.get("reference_issue"):
            for item in goals:
                cards = [card for card in execution.cards.values() if card["result_id"] in execution.operations.result_ids(item)]
                surfaces = [at_path(card.get("data"), surface["path"]) for card in cards if (surface := display_list(card))]
                if surfaces and not any(surfaces) and not item.get("direct") and not (item.get("search") or {}).get("done"):
                    return False  # An empty retrieval deserves semantic review, not automatic closure.
            try:
                await self._deliver(user, sid, tid, {}, payload, execution)
                log.info("Runtime delivery: task=%s goals=%s", tid, len(goals))
                return True
            except QAError as exc:
                if exc.code!="invalid_delivery":
                    raise
                return False
        return False

    async def _search(self, user, sid, tid, tool, operation_id, tools, execution, payload, results, phase, waiting):
        """Run a supplied keyword plan without extra model bookkeeping rounds.

        Each actual page retains its normal receipt and artifact. The gateway
        alone performs transport retries; a retry never advances search state.
        The caller has already reserved the first business call budget slot.
        """
        operation = execution.operations.get(operation_id)
        search, descriptor = SearchRun(operation["search"]), profile(tool)
        first, last = True, None
        while (arguments := search.arguments()) is not None:
            try:
                tools.validate(tool.alias, arguments)
            except QAError as exc:
                if exc.code=="invalid_parameters" and search.state["page"]>1:
                    # Only the page number changed since the validated plan.
                    # A schema pagination bound ends this keyword locally.
                    search.close_keyword()
                    await self._write(user, sid, tid, payload=payload)
                    continue
                raise
            if not first:
                if execution.calls>=self.gateway.limits.max_calls:
                    raise QAError("step_limit", "本轮查询预算已用完，已取得的候选结果会保留")
                execution.calls += 1
            first = False
            key = fingerprint([operation_id, tool.alias, arguments])
            invocation = fingerprint([tool.server, tool.name, arguments])
            started = time.monotonic()
            try:
                # Recover a persisted page only when it belongs to this outcome;
                # never reuse a page belonging to an independent new request.
                receipt = execution.operations.receipt(invocation, operation_id)
                last = next((card for card in execution.cards.values()
                    if receipt and card["result_id"]==receipt.get("result_id")), None)
                if last is None:
                    execution.operations.start(operation_id, key, {"server": tool.server, "name": tool.name},
                        execution.reusable(tool), invocation, presentation=result_presentation(tool, descriptor))
                    payload["operations"] = execution.operations.items
                    await phase("execute", "正在检索数据集", payload=payload)
                    async with waiting.during("正在获取候选数据集，收到结果后会继续整理。"), self._foreground_mcp():
                        _, output = await tools.call(tool.alias, arguments)
                    search.rows(output.data, descriptor.collection)
                    last, created = await self._save_tool_result(user, sid, tid, tool, output,
                        operation_id, key, f"{tid}:{results}", execution, payload, arguments,
                        source_id=source_identity(tools.servers[tool.server]))
                    results += int(created)
                    payload["result_sequence"] = results
                else:
                    execution.operations.reuse(operation_id, key, receipt)
                search.record(last.get("data"), descriptor.collection, last["result_id"])
                payload["operations"] = execution.operations.items
                await self._write(user, sid, tid, payload=payload)
                log.info("Search progress: task=%s operation=%s keyword=%s page=%s unique=%s completed_keywords=%s stop=%s elapsed=%.3fs",
                    tid, operation_id, arguments[descriptor.search.query], arguments.get(descriptor.search.page, 1),
                    len(search.state["records"]), len(search.state["completed"]), search.state["stop"], time.monotonic()-started)
            except QAError as exc:
                execution.operations.finish(operation_id, key, error=exc)
                await self._write(user, sid, tid, payload=payload)
                raise
        if last is None:
            last = next((card for card in reversed(execution.cards.values())
                if card["result_id"] in search.state["result_ids"]), None)
        value = self._evidence(last) if last else {}
        return {**value, "search": search.view()}, results

    async def _object_index(self, user, sid, context, payload, requested=()):
        """Short handles are a view of owned sources, never model-created IDs."""
        state = context.get("references", {})
        handles = dict(payload.get("objects", {}))
        for handle in requested:
            if isinstance(handle, str) and handle.startswith("artifact-") and handle not in handles:
                handles[handle] = await asyncio.to_thread(self.artifacts.reference, user, sid, handle)
                payload.setdefault("objects", {})[handle] = handles[handle]
        def indices(rows, prefix):
            wanted = set(range(min(100, len(rows))))
            for handle in requested:
                if isinstance(handle, str) and handle.startswith(prefix+":"):
                    ordinal = handle[len(prefix)+1:]
                    if ordinal.isascii() and ordinal.isdecimal() and len(ordinal)<=9:
                        index = int(ordinal)-1
                        if 0<=index<len(rows) and str(index+1)==ordinal:
                            wanted.add(index)
            return sorted(wanted)
        if payload.get("resume") is True:
            handles.update(payload.get("pending_objects", {}))
        if state.get("current"):
            handles["current"] = state["current"]
        handles.update(("selected:"+str(index+1), ref) for index, ref in enumerate(state.get("selected", [])))
        if candidate := state.get("candidates"):
            cards = await asyncio.to_thread(self.store.selected_results, user, sid, [candidate["result_id"]])
            rows = at_path(cards[0].get("data"), candidate.get("path", ""))
            handles.update(("candidate:"+str(index+1), {**candidate, "path": candidate.get("path", "")+"/"+str(index)})
                for index in indices(rows, "candidate") if isinstance(rows[index], dict))
        if source_id := payload.get("params", {}).get("result_id"):
            cards = await asyncio.to_thread(self.store.selected_results, user, sid, [source_id])
            card = cards[0]
            if surface := display_list(card):
                rows = at_path(card.get("data"), surface["path"])
                handles.update(("source:"+str(index+1), {**surface, "path": surface["path"]+"/"+str(index)})
                    for index in indices(rows, "source") if isinstance(rows[index], dict))
            elif isinstance(card.get("data"), dict):
                handles["source"] = {"result_id": source_id, "path": "", "kind": "object"}
            if handles.get("current", {}).get("result_id")!=source_id:
                handles.pop("current", None)
                if "source" in handles:
                    handles["current"] = handles["source"]
        return handles

    async def _target_record(self, user, sid, ref):
        if ref is None:
            return None
        cards = await asyncio.to_thread(self.store.selected_results, user, sid, [ref["result_id"]])
        value = at_path(cards[0].get("data"), ref.get("path", ""))
        if not isinstance(value, dict):
            raise QAError("invalid_parameters", "所选对象须对应完整的来源记录")
        return value

    def _register_objects(self, tool, card, payload):
        descriptor = profile(tool)
        collection = descriptor.collection is not None
        path = descriptor.collection if descriptor.collection is not None else descriptor.object
        if path is None and (surface := display_list(card)):
            path, collection = surface["path"], True
        if path is None:
            return []
        return self._register_source_objects(card, payload, path, collection)

    def _register_source_objects(self, card, payload, path, collection, offset=0, limit=20):
        try:
            value = at_path(card.get("data"), path)
        except QAError:
            return []  # Output shape drift is not permission to invent an object.
        rows = list(enumerate(value[offset:offset+limit], offset)) if collection and isinstance(value, list) else [(None, value)]
        handles = payload.setdefault("objects", {})
        result = []
        for index, row in rows:
            if not isinstance(row, dict):
                continue
            ref = {"result_id": card["result_id"], "path": path+("/"+str(index) if index is not None else ""), "kind": "object"}
            handle = next((key for key, saved in handles.items() if saved==ref), None)
            if handle is None:
                handle = "object:"+str(len(handles)+1)
                handles[handle] = ref
            result.append({"handle": handle, "path": ref["path"]})
        return result

    async def _prepare_operations(self, user, sid, tid, reply, tools, execution, payload, context, model_context=None, scheduled=None):
        """Validate a local proposal before committing any conversation state."""
        proposed = copy(execution)
        proposed.operations = Operations(execution.operations.items)
        proposed.cards, proposed.failures = dict(execution.cards), dict(execution.failures)
        proposed.blocked, proposed.prepared = set(execution.blocked), {}
        next_payload, next_context = deepcopy(payload), deepcopy(context)
        loaded, pins = tools.loaded.copy(), dict(tools.plan_pins)
        try:
            bindings = await self._prepare_operation_proposal(user, sid, tid, reply, tools, proposed,
                next_payload, next_context, model_context, scheduled)
            proposed.scope_proposal = None
            if next_payload != payload or next_context != context:
                await self._write(user, sid, tid, payload=next_payload,
                    context=next_context if next_context != context else None)
        except BaseException as exc:
            tools.loaded.clear()
            tools.loaded.update(loaded)
            tools.plan_pins = pins
            if (isinstance(exc, QAError) and isinstance(exc.detail, dict)
                    and exc.detail.get("phase") == "scope_admission"
                    and exc.detail.get("decision") == "declare_outcomes"
                    and not scheduled and not payload.get("plan")
                    and all(call["name"] in tools.loaded or call["name"] == "remember" for call in reply.tool_calls)):
                # Retain typed proposals, not accepted operations. New explicit
                # goals replace rejected goals; original focus/continuation and
                # business parameters remain subject to normal admission.
                retained = []
                for call in deepcopy(reply.tool_calls):
                    if call["name"] == "remember":
                        call["args"].pop("goals", None)
                        if not call["args"]:
                            continue
                    retained.append(call)
                execution.scope_proposal = retained
                exc.detail = {**exc.detail, "retained_proposal": True,
                    "guidance": "No calls ran. The original typed calls are retained for this turn, not yet validated. "
                        "Submit remember.goals ONLY (description, tool, object if applicable) covering every requested call; "
                        "runtime will revalidate and execute the retained calls without regenerating business arguments. "
                        "Explicit native calls or a plan replace and discard the retained proposal. "
                        "Do not invent goals or add a plan for independent calls."}
            elif (execution.scope_proposal and isinstance(exc, QAError)
                    and isinstance(exc.detail, dict) and exc.detail.get("phase") == "input_binding"):
                execution.scope_proposal = None
                exc.detail = {**exc.detail, "retained_proposal": False, "correction_action": "replace_calls",
                    "guidance": exc.detail.get("guidance", "") +
                        " The retained calls failed input validation and were discarded. Submit corrected native calls "
                        "with the required goals; remember.goals alone cannot repair business arguments."}
            # Mode discovery is not an accepted change to targets or references.
            if isinstance(exc, QAError) and exc.code == "planning_required":
                payload["planning"] = True
            raise
        for key, expected in list(proposed.source_requirements.items()):
            if key[2] is not None:
                continue
            owners = [item for item in proposed.operations.items
                if item.get("capability") == {"server": key[0], "name": key[1]}
                and same_identity(item.get("intent", {}).get("source_requirements"), expected)]
            if len(owners) == 1:
                proposed.source_requirements[(*key[:2], owners[0]["id"])] = expected
                del proposed.source_requirements[key]
        execution.__dict__.update(proposed.__dict__)
        payload.clear()
        payload.update(next_payload)
        context.clear()
        context.update(next_context)
        return bindings

    async def _prepare_operation_proposal(self, user, sid, tid, reply, tools, execution, payload, context, model_context=None, scheduled=None):
        """Accept native actions independently; runtime owns associations and IDs."""
        native = [call for call in reply.tool_calls if call["name"] in tools.loaded]
        accepted_goal_ids = {item["id"] for item in execution.operations.items}
        memory = [INPUTS["remember"][0].model_validate(call["args"]) for call in reply.tool_calls if call["name"]=="remember"]
        continuation_bindings = {}
        plans = [value.plan for value in memory if value.plan is not None]
        if plans:
            if (len(plans) != 1 or any(call["name"] != "remember" for call in reply.tool_calls)
                    or any(value.goals or value.operations or value.calls or value.resume is not None for value in memory)):
                raise QAError("invalid_parameters", "请单独提交完整计划，核对后由程序执行步骤")
        if any(call["name"] == "review_plan" for call in reply.tool_calls) and len(reply.tool_calls) != 1:
            raise QAError("invalid_parameters", "计划核对须使用已保存的当前版本，不能同时修改或执行")
        if payload.get("plan") and not scheduled:
            if (native and len(native) == len(reply.tool_calls)
                    and all(call["name"] in self._search_continuations(tools, execution, payload) for call in native)):
                native, scheduled = self._continue_searches(native, tools, execution, payload)
            elif native or any(value.goals or value.operations or value.calls for value in memory):
                raise QAError("invalid_parameters", "已有执行计划，请修订必要步骤而非绕过计划重复调用工具", detail={
                    "pending_steps": [item.get("plan_step") for item in execution.operations.items
                        if item.get("planned") and item["state"] == "pending"],
                    "guidance": "Copy context.plan.editable into remember.plan and change only the unresolved step's object/inputs or business arguments. Keep completed steps and the requested output format. Runtime will execute the repaired step; do not submit native MCP calls or legacy goals/calls."})
        elif not scheduled:
            continuing = [call for call in native if GOAL in call["args"]
                and isinstance(call["args"].get(TASK), dict) and "complete_request" not in call["args"][TASK]]
            if continuing:
                expanded, continuation_bindings = self._continue_searches(continuing, tools, execution, payload)
                by_id = {call["id"]: call for call in expanded}
                native = [by_id.get(call["id"], call) for call in native]
        if not scheduled and any(profile(tools.loaded[call["name"]]).plan_required for call in native):
            payload["planning"] = True
            raise QAError("planning_required", "此操作通过计划执行，请登记本轮步骤", detail={
                "guidance": "Submit remember.plan={steps:[{key,tool,arguments,object?}]} for the CURRENT request. Use object=source_step_key for file dependencies. Include the requested final format. Runtime derives kinds and producers; no MCP operation has run."})
        declared = any(value.goals for value in memory) or any(item.get("planned") for item in execution.operations.required)
        legacy = any(value.operations is not None or value.calls is not None or value.resume is not None for value in memory)
        # Explicit auxiliary evidence does not claim a second requested outcome.
        # Multiple scoped calls need explicit intent even when every shortcut
        # flag is false. Keep their admission atomic before any dispatch.
        auxiliary_continuations = {call_id for call_id, goal_id in continuation_bindings.items()
            if (goal := execution.operations.get(goal_id)) and not goal.get("required", True) and not goal.get("inferred")}
        requested_calls = [call for call in native if call["id"] not in auxiliary_continuations
            and (not adapted(tools.loaded[call["name"]]) or call["args"].get(SUPPORTING) is not True)]
        scoped_calls = {call["id"] for call in requested_calls if adapted(tools.loaded[call["name"]])
            and (profile(tools.loaded[call["name"]]).atomic or profile(tools.loaded[call["name"]]).search)}
        scope_batch = not legacy and not scheduled and len(scoped_calls)>1
        whole_request_batch = len(native)>1 and any(adapted(tools.loaded[call["name"]])
            and isinstance(call["args"].get(TASK), dict)
            and call["args"][TASK].get("complete_request") is True for call in requested_calls)
        scope_feedback = {
            "decision": "declare_outcomes", "phase": "scope_admission", "dispatched": False,
            "tools": list(dict.fromkeys(call["name"] for call in requested_calls)),
            "guidance": "No calls ran. complete_request=true means the ENTIRE user turn, not one outcome. "
                "Before multiple requested calls, preserve valid business arguments and co-emit remember.goals "
                "(description, tool, object if applicable) covering EACH call, with those native calls using complete_request=false. "
                "Changing complete_request to false alone does not declare outcomes. "
                "Remove unrequested calls; use __qa_supporting=true only for genuine auxiliary evidence. "
                "Do not add a plan for independent calls."}
        if not legacy and not scheduled and not declared and (scope_batch or (whole_request_batch and len(requested_calls)>1)):
            raise QAError("scope_required", "同批独立操作须先明确本轮所需成果", detail=scope_feedback)
        asking = any(call["name"]=="request_input" for call in reply.tool_calls)
        execution.prepared = {}
        if not native and not memory and not (context.get("pending") and asking):
            return {}
        original_operations, original_cards = execution.operations, dict(execution.cards)
        original_references = deepcopy(context.get("references", {}))
        original_pending, original_resume = deepcopy(context.get("pending")), payload.get("resume")
        bindings = await self._prepare_legacy_operations(user, sid, tid, reply, tools, execution, payload, context) if legacy else {}
        bindings.update(scheduled or {})
        requested = [call["args"].get(OBJECT) for call in native]
        requested.extend(value.focus for value in memory)
        requested.extend(handle for value in memory for handle in value.selected or [])
        requested.extend(goal.object for value in memory for goal in value.goals or [])
        handles = await self._object_index(user, sid, context, payload, requested)
        continuation = [value.continuation for value in memory if value.continuation is not None]
        if len(set(continuation))>1:
            raise QAError("invalid_parameters", "同一轮只能选择继续待补充任务或发起新请求")
        selected_tasks = {value.continuation_task_id for value in memory if value.continuation_task_id is not None}
        candidates = {item["task_id"] for item in (model_context or {}).get("pending_tasks", [])}
        if selected_tasks:
            selected = next(iter(selected_tasks))
            if (len(selected_tasks) != 1 or continuation != ["continue"]
                    or (payload.get("parent_task_id") and payload["parent_task_id"] != selected)
                    or (selected != payload.get("parent_task_id") and selected not in candidates)):
                raise QAError("invalid_parameters", "请从已提供的待补充任务中选择，不能替换显式指定的任务")
            pending = await asyncio.to_thread(self.store.pending_question, user, sid, selected)
            if pending is None:
                raise QAError("invalid_parameters", "所选任务已结束，请作为新请求处理")
            payload["parent_task_id"] = selected
            context["pending"] = pending
        elif continuation == ["continue"] and candidates and not payload.get("parent_task_id"):
            raise QAError("invalid_parameters", "有多个待补充任务，请明确本次继续哪一个", detail={
                "tasks": (model_context or {})["pending_tasks"],
                "guidance": "Select the user's intended supplied continuation_task_id, or ask which task to continue. Do not choose by recency."})
        resume, inherited = payload.get("resume"), None
        if not legacy and payload.get("parent_task_id") and resume is None and (native or plans or any(value.goals for value in memory) or continuation or asking):
            parent = await asyncio.to_thread(self.store.task, user, sid, payload["parent_task_id"])
            if parent["status"]!="WAITING_INPUT":
                if continuation and continuation[0]=="continue":
                    raise QAError("invalid_parameters", "待补充任务已经结束，请作为新请求处理")
                resume = False  # A reference to a completed task is not a pending question.
            elif not continuation:
                raise QAError("invalid_parameters", "请先区分这是补充上次问题还是独立的新请求", detail={
                    "guidance": "Set remember.continuation to continue or new before or with the native action. No operation IDs or calls mapping is needed."})
            else:
                resume = continuation[0]=="continue"
            if resume:
                inherited = json.loads(parent["payload"])
                restored = pending_objects(inherited)
                if restored:
                    await self._validate_references(user, sid, {}, {"selected": list(restored.values())})
                    handles.update(restored)
        elif continuation and resume is not None and (continuation[0]=="continue")!=resume:
            raise QAError("invalid_parameters", "本轮与待补充任务的关系已经确定，不能中途切换")
        reference_issue = (model_context or {}).get("reference_issue")
        if reference_issue:
            handles.pop("current", None)

        def resolve(handle):
            if not isinstance(handle, str) or handle not in handles:
                raise QAError("invalid_parameters", "请选择已提供的对象，或先获取候选对象", detail={"object": handle, "available": list(handles)[:12]})
            return handles[handle]

        records, source_cards = {}, {}

        async def source_card(result_id):
            if result_id not in source_cards:
                cards = await asyncio.to_thread(self.store.selected_results, user, sid, [result_id])
                source_cards[result_id] = cards[0]
            return source_cards[result_id]

        async def source(ref):
            if ref is None:
                return None
            key = (ref["result_id"], ref.get("path", ""))
            if key not in records:
                card = await source_card(ref["result_id"])
                value = at_path(card.get("data"), ref.get("path", ""))
                if not isinstance(value, dict):
                    raise QAError("invalid_parameters", "所选对象须对应完整的来源记录")
                records[key] = value
            return records[key]

        async def implicit_target(tool, arguments):
            """Resolve only this turn's scope, using complete evidence, not previews."""
            if reference_issue or (has_focus and focus is None):
                return None
            if handles.get("current"):
                return handles["current"]
            state = context.get("references", {})
            if source_id := payload.get("params", {}).get("result_id"):
                card = await source_card(source_id)
                scopes = [display_list(card) or {"result_id": source_id, "path": "", "kind": "object"}]
            else:
                scopes = [*state.get("selected", []), *([state["candidates"]] if state.get("candidates") else [])]
            candidates = {}
            binding = profile(tool).bind
            identified = bool(binding) and all(arguments.get(key) is not None for key in binding)
            for scope in scopes:
                card = await source_card(scope["result_id"])
                value = at_path(card.get("data"), scope.get("path", ""))
                rows = enumerate(value) if isinstance(value, list) else [(None, value)]
                for index, row in rows:
                    if not isinstance(row, dict):
                        continue
                    ref = {**scope, "path": scope.get("path", "")+("/"+str(index) if index is not None else "")}
                    key = (ref["result_id"], ref["path"])
                    records[key] = row
                    if identified:
                        try:
                            inputs(tool, arguments, row)
                        except QAError:
                            continue  # Every supplied identity must agree with this record.
                    candidates[key] = ref
                    if len(candidates)>1:
                        return None
            return next(iter(candidates.values()), None)

        async def same_target(tool, left, right):
            left = await bind_target(self, user, sid, tool, profile(tool), left)
            right = await bind_target(self, user, sid, tool, profile(tool), right)
            if left==right:
                return True
            binding = profile(tool).bind
            if left is None or right is None or not binding:
                return False
            left_record, right_record = await source(left), await source(right)
            if not same_object_identity(tool, left_record, right_record):
                return False
            a, b = inputs(tool, {}, left_record), inputs(tool, {}, right_record)
            return all(same_identity(a.get(key), b.get(key)) for key in binding)

        # A focus-only response can precede execution. No co-emission is needed.
        focus = None
        has_focus = False
        for value in memory:
            if "focus" in value.model_fields_set:
                focus, has_focus = resolve(value.focus) if value.focus else None, True
        if has_focus:
            state = await self._validate_references(user, sid, context.get("references", {}), {"current": focus})
            context["references"] = state
            if focus:
                handles["current"] = focus
            else:
                handles.pop("current", None)

        if not legacy:
            goals = [goal for value in memory for goal in value.goals or []]
            operations = Operations(inherited.get("operations", []) if inherited else execution.operations.items)
            if goals and not any(item.get("scope_declared") or (item.get("planned") and not item.get("direct"))
                    for item in operations.items):
                for item in operations.items:
                    if "capability" in item:
                        item["required"] = False
            for goal in goals:
                tool = resolve_tool(goal.tool, tools.loaded)
                validate_intent(tool, goal)
                target = None
                if goal.object:
                    if not profile(tool).bind:
                        raise QAError("invalid_parameters", "此能力未声明对象绑定，请保留其原有查询范围", detail={
                            "tool": tool.alias, "field": "goals.object", "dispatched": False,
                            "guidance": "Omit object for this capability. A result from a search does not become that search's input scope. Continue the saved search goal instead of registering it against a returned object."})
                    target = resolve(goal.object)
                elif profile(tool).bind:
                    target = await implicit_target(tool, {})
                for item in operations.items:
                    if item.get("capability")=={"server": tool.server, "name": tool.name} and await same_target(tool, item.get("target"), target):
                        target = item.get("target")
                        break
                active = [item for item in operations.items if item.get("search") and not item["search"]["done"]
                    and item.get("capability") == {"server": tool.server, "name": tool.name}
                    and await same_target(tool, item.get("target"), target)]
                matching = [item for item in active if item["description"] == goal.description]
                if active and len(matching) != 1:
                    raise QAError("invalid_parameters", "此检索范围已有进行中的目标，请继续其关键词计划", detail={
                        "goals": [{"id": item["id"], "description": item["description"]} for item in active],
                        "guidance": "Continue the supplied search goal with its saved scope; do not re-register it under a new description. Independent capabilities and other grounded objects remain available."})
                if matching:
                    # Confirm the saved scope without stranding its keyword
                    # queue or already successful receipts on another goal.
                    current = matching[0]
                    current.update(required=True, planned=True, output=goal.output)
                    goal_id = current["id"]
                else:
                    goal_id = operations.register(goal.description, {"server": tool.server, "name": tool.name}, target, goal.output, planned=True)
                operations.get(goal_id)["scope_declared"] = True
                intent = {key: value for key, value in goal.model_dump(include={"operation", "output_format", "source_requirements"}).items() if value is not None}
                current_intent = operations.get(goal_id).setdefault("intent", {})
                if any(key in current_intent and not (
                        SourceRequirements.model_validate(value).refines(SourceRequirements.model_validate(current_intent[key]))
                        if key == "source_requirements" else same_identity(current_intent[key], value))
                        for key, value in intent.items()):
                    raise QAError("invalid_parameters", "已登记目标的操作、格式及当前数据要求须保留")
                current_intent.update(intent)
                if profile(tool).plan_required:
                    payload["planning"] = True
            execution.operations = operations

        if plans:
            plan_state = {key: payload[key] for key in ("plan", "operations") if key in payload}
            loaded, pins = tools.loaded.copy(), dict(tools.plan_pins)
            try:
                if inherited and inherited.get("plan"):
                    payload["plan"] = deepcopy(inherited["plan"])
                    await tools.restore_plan(payload["plan"])
                await install_plan(self, user, sid, plans[0], tools, execution, payload, context)
            except BaseException:
                # Validation cannot activate a parent's plan or evict this
                # turn's capabilities. Commit continuation only below, after
                # its revision has been accepted; preserve existing receipts.
                execution.operations, execution.cards = original_operations, original_cards
                context["references"] = original_references
                for key in ("plan", "operations"):
                    payload.pop(key, None)
                payload.update(plan_state)
                tools.loaded.clear()
                tools.loaded.update(loaded)
                tools.plan_pins = pins
                raise

        execution.prepared = {}
        keyword_history = None
        for call in native:
            tool, arguments = tools.loaded[call["name"]], call["args"]
            operation_id = bindings.get(call["id"])
            target = None
            try:
                descriptor = profile(tool)
                policy = self._task_policy(tool, execution.operations, arguments.get(GOAL) or operation_id)
                arguments = control_inputs(tool, arguments, policy=policy, handles=handles)
                required = execution.operations.required
                if not scheduled and len(required) == 1:
                    committed = required[0]
                    if (committed.get("direct") and committed.get("search") and not committed["search"]["done"]
                            and committed.get("capability") == {"server": tool.server, "name": tool.name}):
                        if arguments.get(SUPPORTING) is True or arguments.get(GOAL, committed["id"]) != committed["id"]:
                            raise QAError("invalid_parameters", "已确认的检索范围须继续原目标，不能改为辅助或其他目标", detail={
                                "goal": committed["id"], "guidance": "Continue the existing search with additional keywords; keep its committed outcome scope."})
                        # Old full-form calls remain compatible, but cannot
                        # create a second scope through a changed role/target.
                        arguments = {**arguments, GOAL: committed["id"]}
                directive = None
                if adapted(tool) and TASK in arguments:
                    error = next(Draft202012Validator(directive_schema(descriptor, policy)).iter_errors(arguments[TASK]), None)
                    if error:
                        raise QAError("invalid_parameters", "请按当前工具定义补充任务信息，尚未执行", detail={
                            "path": [TASK, *error.absolute_path], "constraint": error.validator,
                            "required": error.validator_value if error.validator == "required" else None,
                            "guidance": "Supply the advertised __qa_task fields. For keyword discovery provide original_keywords and keywords; for structured-filter queries or exact lookups set both to null. No MCP operation has run."})
                    try:
                        directive = TaskDirective.model_validate(arguments[TASK], context={
                            "search_policy": policy})
                    except ValidationError as exc:
                        raise execution.validation_error(exc) from exc
                selector = arguments.get(OBJECT) if adapted(tool) else None
                goal_choice = arguments.get(GOAL) if adapted(tool) else None
                supporting = arguments.get(SUPPORTING) if adapted(tool) else False
                supporting = False if supporting is None else supporting
                if selector is not None and not descriptor.bind:
                    raise QAError("invalid_parameters", "此能力未声明对象参数绑定，请按其业务参数调用")
                capability = {"server": tool.server, "name": tool.name}
                goals = [item for item in execution.operations.items if item.get("capability")==capability
                    and (item.get("required", True) or (item.get("search") and not item["search"]["done"]))]
                if goal_choice is not None:
                    chosen_goal = next((item for item in goals if item["id"]==goal_choice), None)
                    if chosen_goal is None or supporting:
                        raise QAError("invalid_parameters", "请选择此能力对应的已提供目标", detail={
                            "choices": [{"id": item["id"], "description": item["description"]} for item in goals]})
                    operation_id = chosen_goal["id"]
                if operation_id:
                    target = execution.operations.get(operation_id).get("target")
                    if target is not None and not descriptor.bind:
                        raise QAError("invalid_parameters", "此能力未声明对象参数绑定，无法校验目标与调用参数是否一致", detail={
                            "guidance": "Declare the capability's object parameter/source-field bindings before executing a grounded target."})
                if selector is not None:
                    chosen = resolve(selector)
                    if target is not None and not await same_target(tool, chosen, target):
                        raise QAError("invalid_parameters", "所选对象与本轮目标不一致，尚未执行")
                    target = chosen
                grounded_fields = set(request_identifiers(tool, arguments, payload["message"]))
                if scheduled and call["id"] in scheduled:
                    # The scheduler has resolved these values from persisted
                    # receipts. They need no user literal or implicit focus.
                    step = next((step for step in payload["plan"]["spec"]["steps"]
                        if payload["plan"]["operations"].get(step["key"]) == operation_id), {})
                    grounded_fields.update(step.get("inputs", {}))
                grounded_identifier = bool(descriptor.bind) and set(descriptor.bind) <= grounded_fields
                direct_identifier = (grounded_identifier and selector is None and target is None and not has_focus)
                if descriptor.bind and target is None:
                    targets = [item["target"] for item in goals if item.get("target")
                        and (goal_choice is None or item["id"] == goal_choice)]
                    if not direct_identifier:
                        target = targets[0] if len(targets)==1 else await implicit_target(tool, arguments)
                explicit_goal = any(goal.object for value in memory for goal in value.goals or [] if goal.tool in {tool.alias, tool.name, tool.server+"/"+tool.name})
                if descriptor.bind and reference_issue and selector is None and not has_focus and not explicit_goal and not direct_identifier:
                    raise QAError("invalid_parameters", "对象来源存在歧义，请先明确需要处理的对象", detail={"available_objects": list(handles)[:12]})
                target = await bind_target(self, user, sid, tool, descriptor, target, validate=True)
                record = await source(target)
                prepared = inputs(tool, arguments, record)
                if descriptor.directory:
                    prepared = await bind_parent(self, user, sid, tool, prepared, payload["message"],
                        source=source_identity(tools.servers[tool.server]))
                if descriptor.bind and target is None:
                    # Direct identifiers supplied by the user need no prior
                    # search. Identifiers absent from sources/request are unsafe.
                    if not grounded_identifier:
                        missing = sorted(set(descriptor.bind) - grounded_fields)
                        lookup_tools = [{"field": key, "server": tool.server, "tool": descriptor.identifier_lookup[key]}
                            for key in missing if key in descriptor.identifier_lookup]
                        raise QAError("invalid_parameters", "请从已有结果选择对象，不能使用无来源的标识", detail={
                            "fields": missing,
                            "available_objects": list(handles)[:12],
                            **({"lookup_tools": lookup_tools} if lookup_tools else {}),
                            "guidance": "Use a supplied object handle, or for a planned dependency revise plan.editable: set object to the source step key and omit its bound identifiers from arguments. Scalar references belong in inputs={parameter:{step,path}}. Do not invent identifiers or bypass the plan with direct calls."
                                + (" Unlabelled user text is search keywords, not an identifier. Use lookup_tools as auxiliary searches with the original wording, then bind the matching returned object and continue the requested operation. Do not ask the user for an internal ID." if lookup_tools else "")})
                if descriptor.search and directive and directive.keywords:
                    prepared[descriptor.search.query] = directive.keywords[0]
                matches = []
                if not legacy and not scheduled:
                    candidates = [item for item in goals if goal_choice is None or item["id"] == goal_choice]
                    matches = [item for item in candidates if await same_target(tool, item.get("target"), target)]
                    unbound = [item for item in candidates if item.get("target") is None and item["state"] == "pending"
                        and not any(attempt["state"] != "rejected" for attempt in item["attempts"])]
                    if not matches and target is not None and descriptor.bind and len(unbound) == 1:
                        matches = unbound
                if scope_batch and call["id"] in scoped_calls and not any(
                        item.get("required", True) and item.get("planned") for item in matches):
                    raise QAError("scope_required", "同批独立操作须分别关联已声明的成果", detail=scope_feedback)
                if (adapted(tool) and (descriptor.search or descriptor.atomic) and directive is None
                        and not legacy and not scheduled
                        and (descriptor.search or (not supporting
                            and not any(item.get("planned") and item.get("required") for item in matches)))):
                    raise QAError("invalid_parameters", "请补充本次操作的任务范围，尚未执行", detail={
                        "path": [TASK], "constraint": "required",
                        "guidance": "Supply __qa_task using the current schema. Set complete_request=true only for the entire user turn; for independent outcomes co-emit remember.goals and calls with false. For discovery supply original_keywords and the keyword plan. No MCP operation has run."})
                # Goals, direct calls and scheduled steps share the same
                # operation/format contract. A completed prior turn contributes
                # resources, never this turn's intent.
                intents = []
                if scheduled and call["id"] in scheduled:
                    intents.append({key: step[key] for key in ("operation", "output_format", "source_requirements") if step.get(key) is not None})
                elif not supporting and len(matches) == 1:
                    intents.append(matches[0].get("intent", {}))
                elif not supporting and len(execution.operations.required) == 1:
                    intents.append(execution.operations.required[0].get("intent", {}))
                if directive:
                    intents.append({key: value for key, value in directive.model_dump(
                        include={"operation", "output_format", "source_requirements"}).items() if value is not None})
                call_intent = {}
                for intent in intents:
                    if any(key in call_intent and not (
                            SourceRequirements.model_validate(value).refines(SourceRequirements.model_validate(call_intent[key]))
                            if key == "source_requirements" else same_identity(call_intent[key], value))
                            for key, value in intent.items()):
                        raise QAError("invalid_parameters", "本次调用须保留已登记的操作、格式及当前数据要求")
                    call_intent.update(intent)
                validate_intent(tool, call_intent, prepared)
                tools.validate(call["name"], prepared)
                # A discovery plan lives on one outcome. Missing legacy task
                # metadata may continue discovery, but cannot auto-finish a
                # whole request whose semantic scope has not been supplied.
                keywords = directive.keywords if directive else (
                    [prepared[descriptor.search.query]] if descriptor.search and prepared.get(descriptor.search.query) else None)
                discovery = descriptor.search is not None and keywords is not None
                if discovery and not execution.reusable(tool):
                    raise QAError("invalid_parameters", "自动关键词扩展和分页需要服务声明只读且幂等的检索能力")
                if not discovery and not supporting and not scheduled and any([
                        item.get("search") and not item["search"]["done"] and item.get("capability") == capability
                        and (goal_choice is None or goal_choice == item["id"])
                        and await same_target(tool, item.get("target"), target) for item in execution.operations.items]):
                    raise QAError("invalid_parameters", "已有主题检索须继续使用关键词计划，不能切换为未受约束的查询")
                if not legacy and not scheduled:
                    # Old/in-flight decisions may still use a loaded tool hidden
                    # during scope review. Accept exact receipt replay or an
                    # explicit scope declaration; never dispatch new unscoped work.
                    if execution.undecided_scope and not (discovery and matches):
                        invocation = fingerprint([tool.server, tool.name, prepared])
                        replay = any([previous.get("capability") == capability
                            and await same_target(tool, previous.get("target"), target)
                            and execution.operations.receipt(invocation, previous["id"])
                            for previous in execution.unconfirmed])
                        if not replay:
                            raise QAError("scope_required", "请先确认已有内容满足的请求范围，或登记尚缺的目标", detail={
                                "decision": "confirm_outcome", "dispatched": False,
                                "guidance": "Deliver if saved evidence covers the request; otherwise declare requested goals with remember.goals. "
                                    "Saved receipts remain available. No new business operation has run."})
                    if goal_choice is not None and not matches:
                        raise QAError("invalid_parameters", "调用对象与所选目标不一致，尚未执行")
                    if not supporting and len(matches)>1:
                        raise QAError("invalid_parameters", "同一能力对应多个目标，请明确本次调用服务于哪个目标", detail={
                            "field": GOAL, "choices": [{"id": item["id"], "description": item["description"]} for item in matches]})
                    if not supporting and matches:
                        matched = matches[0]
                        if directive and directive.complete_request and matched.get("search"):
                            matched.update(required=True, planned=True)
                        if matched.get("target") is None and target is not None:
                            matched["target"] = target
                        operation_id = matched["id"]
                        target = matched.get("target")
                    elif directive and directive.complete_request and not supporting:
                        if declared:
                            raise QAError("invalid_parameters", "本次调用未关联已登记的目标，请明确所需成果", detail={
                                "guidance": "Use the declared goal's capability and object, or add the missing independent goal. A whole-request shortcut cannot replace declared outcomes."})
                        ongoing = [item for item in execution.operations.items if discovery and item.get("search")
                            and item.get("capability")==capability and await same_target(tool, item.get("target"), target)
                            and not item.get("required", True)]
                        if len(ongoing)==1:
                            operation_id = ongoing[0]["id"]
                            ongoing[0].update(required=True, planned=True)
                        else:
                            operation_id = execution.operations.register(payload["message"], capability, target, planned=True)
                    elif not supporting and not any(item.get("planned") for item in execution.operations.required):
                        # A refreshed detail source may describe the same object.
                        # Reuse its grounded operation rather than create a new
                        # dependency pointing at its own reused execution result.
                        for item in execution.operations.items:
                            if item.get("inferred") and item.get("capability")==capability and await same_target(tool, item.get("target"), target):
                                target = item.get("target")
                                break
                        operation_id = execution.operations.register(payload["message"], capability, target, required=False)
                        execution.operations.get(operation_id)["inferred"] = True
                    else:
                        operation_id = execution.operations.register(tool.title, capability, target, required=False)
                operation = execution.operations.get(operation_id)
                if operation and call_intent:
                    operation.setdefault("intent", {}).update(call_intent)
                export = export_operation(descriptor, call_intent)
                if descriptor.artifact and descriptor.artifact.consume and export:
                    source_ref = prepared[descriptor.artifact.consume]
                    source_manifest = await asyncio.to_thread(self.artifacts.authorize, user, tool.server, source_ref)
                    current_source = (tool.server, source_ref) in execution.produced_sources
                    if (not current_source and operation_id not in accepted_goal_ids
                            and len([item for item in execution.operations.required if item.get("capability") == capability]) > 1):
                        raise QAError("invalid_parameters", "多个旧文件导出须先分别声明当前数据要求", detail={
                            "origin": "source_requirements_scope", "dispatched": False,
                            "guidance": "First submit remember.goals with source_requirements for each independent export, without native calls. "
                                "Then select the supplied goal IDs for each call. Requirements are never associated by call order or description."})
                    identity = (tool.server, tool.name, operation_id if operation_id in accepted_goal_ids else None)
                    expected = execution.source_requirements.get(identity,
                        execution.source_requirements.get((tool.server, tool.name, None)))
                    declared_requirements = call_intent.get("source_requirements")
                    if (expected is not None and declared_requirements is not None and not
                            SourceRequirements.model_validate(declared_requirements).refines(SourceRequirements.model_validate(expected))):
                        if operation is not None:
                            operation.setdefault("intent", {})["source_requirements"] = deepcopy(expected)
                        raise QAError("invalid_parameters", "纠正来源时须保留已明确的当前数据要求", detail={
                            "origin": "source_requirements", "dispatched": False, "source_requirements": expected,
                            "guidance": "Keep these current requirements. Select a compatible source or run its producer/transformation; do not revert to the old source's conditions."})
                    expected = declared_requirements if declared_requirements is not None else expected
                    if expected is not None:
                        # This shared turn-local map retains only typed intent,
                        # never goals, references or execution from a rejected batch.
                        execution.source_requirements[identity] = deepcopy(expected)
                        if operation is not None:
                            operation.setdefault("intent", {})["source_requirements"] = deepcopy(expected)
                    validate_source_requirements(source_manifest, expected, required=not current_source)
                if operation and descriptor.label:
                    operation["public_label"] = descriptor.label
                if directive and directive.complete_request and operation and not supporting and (descriptor.atomic or descriptor.search):
                    operation["direct"] = True
                if descriptor.search and operation:
                    bind_quantity(operation, directive)
                if discovery and operation:
                    previous_keywords = set((operation.get("search") or {}).get("keywords", []))
                    originals = directive.original_keywords if directive else None
                    needs_history = not originals or any(normalize_keyword(word) not in normalize_keyword(payload["message"])
                        for word in originals)
                    if needs_history and keyword_history is None:
                        keyword_history = await asyncio.to_thread(self.store.memory, user, sid, 0, None, 12, True, tid)
                    keywords, originals = ordered_keywords(keywords, originals, payload["message"],
                        [row["text"] for row in keyword_history or [] if row.get("role")=="user"],
                        operation.get("search"), policy=descriptor.search.policy)
                    prepared[descriptor.search.query] = keywords[0]
                    requested_count = directive.target_count if directive else None
                    target_count = search_target(payload.get("plan"), operation, descriptor.collection, requested_count)
                    search = (SearchRun(deepcopy(operation["search"])).extend(prepared, keywords) if operation.get("search") else
                        SearchRun.create(descriptor.search, prepared, keywords, target_count))
                    search.state["original_keywords"] = originals
                    for keyword in search.state["keywords"]:
                        candidate = {**search.state["base"], descriptor.search.query: keyword}
                        if descriptor.search.page:
                            candidate[descriptor.search.page] = 1
                        tools.validate(call["name"], candidate)
                    operation["search"] = search.state
                    # Count successful new keywords independently of the generic
                    # repeated-evidence detector, including empty search pages.
                    if set(search.state["keywords"]) - previous_keywords and not search.state["done"]:
                        execution.blocked.discard(operation_id)
                elif operation and operation.get("search"):
                    raise QAError("invalid_parameters", "已有主题检索须继续使用关键词计划，不能切换为未受约束的查询")
                if operation_id in execution.blocked:
                    raise QAError("invalid_parameters", "此目标已停止重复扩展，请处理其他必要目标或交付现有结果", detail={
                        "field": GOAL, "choices": [{"id": item["id"], "description": item["description"]}
                            for item in goals if item["id"] not in execution.blocked]})
                execution.prepared[call["id"]] = (prepared, None, target)
            except QAError as exc:
                if exc.code == "scope_required":
                    raise  # A decision transition, not a rejected business attempt.
                operation = execution.operations.get(operation_id)
                exc.detail = {**(exc.detail if isinstance(exc.detail, dict) else {}),
                    "tool": tool.alias, "step": operation.get("plan_step") if operation else None,
                    "phase": "input_binding", "dispatched": False}
                execution.prepared[call["id"]] = (arguments, exc, None)
            bindings[call["id"]] = operation_id
        if (whole_request_batch or scope_batch) and any(error for _, error, _ in execution.prepared.values()):
            # Every requested call in a scoped batch needs a valid declared
            # outcome and inputs before any part of the batch may dispatch.
            execution.operations, execution.cards = original_operations, original_cards
            context["references"] = original_references
            raise next(error for _, error, _ in execution.prepared.values() if error)
        valid_batch = not native or any(error is None for _, error, _ in execution.prepared.values())
        if not valid_batch and has_focus:
            raise next(error for _, error, _ in execution.prepared.values() if error)
        if not valid_batch and (inherited or (legacy and original_resume is None and payload.get("resume") is True)):
            # Invalid parameters cannot commit a continuation scope. In particular
            # a later correction to "new" must not inherit the rejected parent's goals.
            execution.operations, execution.cards = original_operations, original_cards
            context["references"] = original_references
            if original_pending is not None:
                context["pending"] = original_pending
            if original_resume is None:
                payload.pop("resume", None)
                payload.pop("pending_objects", None)
            bindings = {call["id"]: None for call in native}
        if not legacy and resume is not None and valid_batch:
            payload["resume"] = resume
            if inherited:
                if inherited.get("plan") and not payload.get("plan"):
                    payload["plan"] = deepcopy(inherited["plan"])
                    payload["plan"].pop("reviewed", None)
                payload["pending_objects"] = pending_objects(inherited)
                inherited_ids = list(dict.fromkeys(rid for item in execution.operations.items for rid in execution.operations.result_ids(item)))
                cards = await asyncio.to_thread(self.store.selected_results, user, sid, inherited_ids) if inherited_ids else []
                by_id = {card["result_id"]: card for card in cards}
                for item in execution.operations.items:
                    for attempt in item["attempts"]:
                        if attempt.get("result_id") in by_id:
                            execution.cards[(attempt["key"], "inherited")] = by_id[attempt["result_id"]]
                execution.recovering = True
            context.pop("pending", None)
        payload["operations"] = execution.operations.items
        return bindings

    async def _prepare_legacy_operations(self, user, sid, tid, reply, tools, execution, payload, context):
        """Bind native calls by their order, without changing any MCP schema/arguments."""
        native = [call for call in reply.tool_calls if call["name"] in tools.loaded]
        updates = [INPUTS["remember"][0].model_validate(call["args"]) for call in reply.tool_calls
            if call["name"]=="remember" and any(key in call["args"] for key in ("operations", "calls", "resume"))]
        if len(updates)>1:
            raise QAError("invalid_parameters", "同一回复只需一次操作登记，请合并到一个remember调用")
        values = updates[0] if updates else None
        operations = Operations(execution.operations.items)
        resume = payload.get("resume")
        inherited = False
        if payload.get("parent_task_id") and resume is None:
            if values is None or values.resume is None:
                if native:
                    raise QAError("invalid_parameters", "请明确resume：继续待澄清任务为true，独立的新请求为false；可与MCP调用同时输出")
            else:
                resume = values.resume
                if resume:
                    parent = await asyncio.to_thread(self.store.task, user, sid, payload["parent_task_id"])
                    if parent["status"]!="WAITING_INPUT":
                        raise QAError("task_not_running", "待澄清任务已经结束，不能继续执行；请发起新的请求", 409)
                    operations = Operations(json.loads(parent["payload"]).get("operations", []))
                    if any(item["state"]=="running" for item in operations.items):
                        raise QAError("execution_unknown", "原操作的执行状态尚未确认，未重复执行", 504)
                    inherited = True
        elif payload.get("parent_task_id") and values is not None and values.resume is not None and values.resume!=resume:
            raise QAError("invalid_parameters", "本轮任务的继续关系已经确定，不能切换")
        operations.declare(values.operations if values else None)
        bindings = operations.bind(values.calls if values else None, len(native))
        if values and values.operations:
            targets = [item.target.model_dump() for item in values.operations if item.target]
            if targets:
                await self._validate_references(user, sid, {}, {"selected": targets})
        if values and values.references:
            await self._validate_references(user, sid, context.get("references", {}), values.references.model_dump(exclude_unset=True))
        # Commit only after the whole batch's metadata and sources validate.
        if inherited:
            ids = list(dict.fromkeys(rid for item in operations.items for rid in operations.result_ids(item)))
            cards = await asyncio.to_thread(self.store.selected_results, user, sid, ids) if ids else []
            by_id = {card["result_id"]: card for card in cards}
            for item in operations.items:
                for attempt in item["attempts"]:
                    if attempt.get("result_id") in by_id:
                        execution.cards[(attempt["key"], "inherited")] = by_id[attempt["result_id"]]
                if item["state"] in {"failed", "unknown"}:
                    error = item["attempts"][-1]["error"]
                    execution.failures[item["id"]] = QAError(error["code"], error["message"], error["status"], detail=error.get("detail"))
            execution.recovering = True
        execution.operations = operations
        if resume is not None:
            payload["resume"] = resume
        payload["operations"] = operations.items
        consumed = resume is not None and (context.get("pending") or {}).get("task_id")==payload.get("parent_task_id")
        if consumed:
            context.pop("pending", None)
        return dict(zip((call["id"] for call in native), bindings))

    async def _builtin(self, user, sid, tid, name, arguments, tools, context, payload=None):
        if not self.agent_profile.allows_builtin(name):
            raise QAError("tool_not_available", "当前助手未开放此能力", 403)
        values = INPUTS[name][0].model_validate(arguments)
        if name=="review_plan":
            result = confirm_plan(payload, values)
            await self._write(user, sid, tid, payload=payload)
            return result
        if name=="list_mcp_servers":
            return tools.list_servers(**values.model_dump())
        if name=="load_mcp_tools":
            return await tools.load(**values.model_dump())
        if name=="find_artifacts":
            page = await asyncio.to_thread(self.artifacts.find, user, **values.model_dump())
            card = await asyncio.to_thread(self.store.save_resource, user, sid, tid, page, None)
            return {"result_id": card["result_id"], "data": page, "executed": False,
                "guidance": "Saved file candidates; not a new processing result. If clipped, use read_result on this result_id before paging further. Select the supplied artifact handle, not this catalogue result_id, for file operations."}
        if name=="resolve_resource":
            payload = payload if payload is not None else {}
            value = await resolve_resource(self, user, sid, tid, values, context, payload)
            payload.setdefault("resource_outcomes", {})[fingerprint(values.model_dump())] = {
                "name": values.name, "kind": values.kind, "status": value["status"]}
            await self._write(user, sid, tid, payload=payload)
            return value
        if name=="read_result":
            result = await self._read_result(user, sid, values)
            if values.result_id is not None and payload is not None:
                cards = await asyncio.to_thread(self.store.selected_results, user, sid, [values.result_id])
                raw = at_path(cards[0].get("data"), values.path)
                count = len(result["data"]) if isinstance(result.get("data"), list) else values.limit
                objects = self._register_source_objects(cards[0], payload, values.path, isinstance(raw, list), values.offset, count)
                if objects:
                    result["objects"] = objects
                    await self._write(user, sid, tid, payload=payload)
            if values.result_id is None:
                handles = (payload or {}).get("pending_objects", {}) if (payload or {}).get("resume") is True else {}
                if not handles and (payload or {}).get("resume") is not False and (pending := context.get("pending")):
                    parent = await asyncio.to_thread(self.store.task, user, sid, pending["task_id"])
                    handles = pending_objects(json.loads(parent["payload"]))
                if handles:
                    page = dict(sorted(handles.items(), key=lambda pair: handle_order(pair[0]))[values.offset:values.offset+min(values.limit, 8)])
                    ids = list(dict.fromkeys(ref["result_id"] for ref in page.values()))
                    cards = await asyncio.to_thread(self.store.selected_results, user, sid, ids) if ids else []
                    view = scoped_preview(page, {card["result_id"]: card for card in cards}, min(1800, self.gateway.limits.context_chars//8))
                    result["pending_objects"] = {"items": view["items"], "total": len(handles)}
                    following = values.offset+len(view["items"])
                    if following<len(handles):
                        result["pending_next_offset"] = following
            return result
        if name=="remember":
            if values.planning:
                payload["planning"] = True
                await self._write(user, sid, tid, payload=payload)
            updates = values.values
            if (payload or {}).get("diagnostics_exposed"):
                # Recovery can use diagnostics internally, but may not copy
                # them into persistent user-visible free-text memory. Grounded
                # selections below still undergo the usual reference checks.
                updates = {key: value for key, value in updates.items() if key=="selected_dataset_id"}
            memory = {**context.get("memory", {}), **updates}
            if len(encode(memory))>4096:
                raise QAError("memory_too_large", "结构化记忆超过运行预算")
            state = context.get("references", {})
            patch = values.references.model_dump(exclude_unset=True) if values.references else {}
            if values.selected is not None:
                handles = await self._object_index(user, sid, context, payload or {}, values.selected or [])
                try:
                    patch["selected"] = [handles[handle] for handle in values.selected or []]
                except KeyError as exc:
                    raise QAError("invalid_parameters", "确认的对象须来自已提供的对象引用") from exc
            identifier = values.values.get("selected_dataset_id")
            if identifier is not None:
                matches = await asyncio.to_thread(self.store.object_reference, user, sid, identifier,
                    all_references(patch)+all_references(state))
                if len(matches)!=1:
                    raise QAError("invalid_parameters", "选择须对应唯一的已保存记录；请提供来源引用或澄清具体对象")
                patch.setdefault("current", matches[0])
            state = await self._validate_references(user, sid, state, patch)
            context["memory"] = {k: v for k, v in memory.items() if v is not None}
            context["references"] = state
            await self._write(user, sid, tid, context=context)
            result = {"saved": True}
            if decision := plan_decision((payload or {}).get("plan"), planning=(payload or {}).get("planning", False)):
                result["plan_decision"] = decision
            if updates != values.values:
                result["guidance"] = "Grounded choices were saved. Free-text memory changes are deferred during recovery; continue the task without repeating this memory update."
            return result
        pending = {"task_id": tid, "question": values.question}
        if values.options:
            pending["options"] = values.options
        if (payload or {}).get("diagnostics_exposed") and (payload or {}).get("private_diagnostics", True):
            pending = {"task_id": tid, "question": "请确认本次要操作的数据集，并补充希望获取的内容或处理要求。我会根据您的说明继续。"}
            if values.options:
                try:
                    handles = await self._object_index(user, sid, context, payload)
                    cards = await asyncio.to_thread(self.store.selected_results, user, sid,
                        list(dict.fromkeys(ref["result_id"] for ref in handles.values()))) if handles else []
                    objects = scoped_preview(handles, {card["result_id"]: card for card in cards}, 8000)["items"]
                    options = grounded_options(values.options, objects)
                    if options:
                        pending.update(question=f"请选择本次要处理的{self.agent_profile.resource_noun}。", options=options)
                except QAError:
                    pass  # An expired reference must not prevent asking for clarification.
        context["pending"] = pending
        await self._write(user, sid, tid, context=context, payload=payload)
        return {"waiting": True}

    async def _final_reply(self, user, sid, tid, messages, answer, phase, reason=None, waiting=None, *, review_definitions=None):
        await phase("answer", "正在生成答复")
        saved = await asyncio.to_thread(self.store.task, user, sid, tid)
        payload = json.loads(saved["payload"])
        ids = payload.get("delivery", [])
        cards = await asyncio.to_thread(self.store.selected_results, user, sid, ids)
        operations = Operations(payload.get("operations", []))
        reason = operations.resolve_error(reason, payload.get("delivery_sources", []))
        if reason:
            await self._failure_reply(user, sid, tid, answer, reason, operations, payload)
            if reason.code not in {"step_limit", "no_progress"}:
                return
        instructions = answer_prompt(self.agent_profile)
        if payload.get("response_basis"):
            instructions += (" This turn performed no data operation. Answer using response_basis and saved evidence; "
                "do not claim a fresh search, sample, processing result or newly delivered artifact. "
                "For a capability limitation, explain what is missing and a concrete supported next step. "
                "For confirmed choices, acknowledge the actual reference state. A pending question remains pending.")
        source_ids = [rid for item in operations.items if item["state"]=="succeeded" for rid in operations.result_ids(item)]
        source_ids.extend(payload.get("response_basis", {}).get("result_ids", []))
        for message in messages[2:]:
            if (isinstance(message, ToolMessage) and (message.name == "read_result" or (message.name or "").startswith("mcp_"))
                    and (rid := json.loads(message.content).get("result_id"))):
                source_ids.append(rid)
        answer_ids = [rid for rid in dict.fromkeys(source_ids) if rid not in ids]
        answer_cards = await asyncio.to_thread(self.store.selected_results, user, sid, answer_ids) if answer_ids else []
        # Locator/catalogue snapshots support selection, not claims about a data
        # source. Explicit saved-result interpretation may legitimately use them.
        selected_evidence = payload.get("response_basis", {}).get("result_ids", [])
        answer_cards = [card for card in answer_cards
            if card.get("view_type") != "resource_reference" or card["result_id"] in selected_evidence]
        answer_ids = [card["result_id"] for card in answer_cards]
        if reason and not cards and not answer_cards:
            return  # No unrelated catalogue to turn into a speculative explanation.
        status = delivery_status(operations, payload.get("delivery_sources", []),
            labels=payload.get("response_labels"), request=payload.get("message", ""),
            plan=payload.get("plan"), cards=[*cards, *answer_cards])
        if not reason and not payload.get("response_basis"):
            summary = empty_delivery_summary(operations, status, [*cards, *answer_cards],
                payload.get("delivery_sources", []))
            if summary:
                await self._notice(user, sid, tid, answer, summary)
                return
        delivery = final_evidence_view(cards, answer_cards, operations, self.gateway.limits.result_chars,
            stop_reason=self._response_notice(reason, bool(cards)) if reason else None)
        if not reason and not payload.get("response_basis") and not payload.get("plan"):
            summary = bounded_delivery_summary(operations, status, cards,
                payload.get("delivery_sources", []), delivery)
            if summary:
                await self._notice(user, sid, tid, answer, summary)
                return
        # Answer generation is a separate trust boundary. Planning feedback and
        # tool errors remain available for correction, never for public wording.
        context = {key: value for key, value in json.loads(messages[1].content).items()
            if key in {"memory", "summary", "references", "request_source", "request_objects", "response_basis", "history_coverage"}}
        context["execution_summary"] = {"business_results": len(set(rid for item in operations.items for rid in operations.result_ids(item))),
            "inspected_saved_results": bool(answer_ids)}
        if status:
            context["delivery_status"] = compact_delivery_status(status)
        links = delivery_links(cards)
        if links:
            manifest = {"items": [], "total": len(links)}
            for link in links[:20]:
                item = {key: value for key, value in link.items() if key!="url"}
                candidate = {**manifest, "items": [*manifest["items"], item]}
                if len(encode(candidate))>4000:
                    break  # Keep labels whole; the complete links remain in delivery.
                manifest = candidate
            if len(manifest["items"])<len(links):
                manifest["truncated"] = True
            context["delivery_links"] = manifest
        if payload.get("response_basis"):
            context["response_basis"] = {key: value for key, value in payload["response_basis"].items()
                if key!="reason" or not (payload.get("diagnostics_exposed") or payload.get("resource_outcomes"))}
        if payload.get("resource_outcomes"):
            # Only business facts cross the answer boundary, never adapter
            # diagnostics or planner-authored explanations of preparation.
            context["resource_requests"] = project(list(payload["resource_outcomes"].values()), 1800)[0]
        if operations.items:
            context["operations"] = response_operations(operations, payload.get("response_labels"))
        if payload.get("plan"):
            saved = payload["plan"]
            statuses = outcome_status(saved, operations, [*cards, *answer_cards])
            labels = saved.get("labels", {})
            fallback_labels = {key: (operations.get(saved["operations"][step["key"]]) or {}).get("public_label", "所需内容")
                for step in saved["spec"]["steps"] for key in step["produces"]}
            context["outcome_status"] = [{"description": labels.get(outcome["key"], fallback_labels[outcome["key"]]),
                **statuses[outcome["key"]]} for outcome in saved["spec"]["outcomes"]]
            instructions += (" outcome_status is the authoritative acceptance of requested content. "
                "Only accepted outcomes are complete. For unavailable or incomplete outcomes describe only what the evidence supports, "
                "in user terms, without exposing plan states or internal identifiers. A successful tool receipt alone does not prove fulfillment. "
                "If targets_met is false, explain which preference was not met using the actual evidence; never reinterpret a maximum as a minimum.")
        searches = [(item, SearchRun(item["search"]).view()) for item in operations.required if item.get("search")]
        if searches:
            context["search_outcomes"] = [collection_quantity(payload.get("plan"), item, value["unique_count"])
                | {"done": value["done"], "stop": value["stop"], "completed_keyword_count": len(value["completed_keywords"])}
                for item, value in searches]
            instructions += (" search_outcomes contains authoritative counts of actually retrieved, deduplicated candidates. "
                "delivery_count is the bounded number provided to the user; unique_count is the number retrieved before display bounds. "
                "Only required_minimum defines a hard minimum; maximum is an upper bound, never a request for at least that many. "
                "When quantity_met is true, do not invent a quantity shortfall or expose internal stopping thresholds. "
                "Report the count within the searched scope; do not claim it is the entire catalogue's count. "
                "Search completion does not imply completion of other requested operations. "
                "When quantity_met is false, report delivery_count and shortfall accurately while preserving useful partial results. "
                "Keep the valid results without changing the conditions or repeating an exhausted search. "
                "If exhausted with zero candidates, say no matching results were found in the searched scope. "
                "If not done, the search is incomplete, not evidence of no matches. Do not speculate why a source returned zero, "
                "or offer to query named external platforms unless their configured capability has been verified. "
                "Do not ask the user to choose new keywords when the bounded search has already finished.")
        pending = json.loads(messages[1].content).get("pending")
        if pending:
            context["pending"] = {key: pending[key] for key in ("question", "options") if key in pending}
        history = []
        for message in messages[2:]:
            # Only actual conversation through this request belongs to history.
            # The authoritative evidence envelope replaces the execution trace.
            if isinstance(message, ToolMessage) or getattr(message, "tool_calls", None):
                break
            history.append(message)
            if message.id=="qa-current-request":
                break
        focused, reads = [], {}
        for message in messages[2:]:
            for call in getattr(message, "tool_calls", []):
                if call["name"]=="read_result":
                    reads[call["id"]] = call["args"]
            if not isinstance(message, ToolMessage) or message.name!="read_result":
                continue
            args = reads.pop(message.tool_call_id, {})
            value = json.loads(message.content)
            if "error" in value or value.get("result_id") not in {*ids, *answer_ids} or "data" not in value:
                continue
            view = {key: value[key] for key in ("result_id", "data", "next_offset", "truncated", "field_paths", "content")
                if key in value}
            if "truncated" in view:
                view["model_view_truncated"] = view.pop("truncated")
            view.update(path=args.get("path", ""), offset=args.get("offset", 0))
            focused.append(HumanMessage(encode({"focused_evidence": view})))
        # Focused reads may contain the exact deep field/page requested by the
        # user that the default preview omits. Keep their provenance, without
        # the execution trace; Dialogue.budget bounds all these evidence groups.
        final_messages = [messages[0].model_copy(update={"content": instructions}), HumanMessage(encode(context)),
            *history, *focused, HumanMessage(encode(delivery))]
        fallback = delivery_summary(status) or (
            "资料已取得，但本次正文未能完整生成。您可以让我按原要求继续整理。"
            if any(card.get("view_type") == "data" for card in cards)
            else "结果已整理在下方，您可以先查看，并指定下一步要了解或处理的内容。")
        if review_definitions is not None:
            # Reuse the ordinary answer round to review scope. No second judge
            # or semantic keyword parser; receipts remain the source of truth.
            context.update({key: value for key, value in json.loads(messages[1].content).items()
                if key in {"references", "request_objects", "pending_objects", "mcp_servers"}})
            context["operations"] = operations.view()
            final_messages[1] = HumanMessage(encode(context))
            final_messages[0] = final_messages[0].model_copy(update={"content": instructions + (
                " Before answering, compare the ENTIRE original request with the saved receipts. "
                "complete_request was an earlier scope proposal, not proof that every requested outcome is covered. "
                "If work is missing, declare the missing goals and continue with the available actions; reuse successful receipts. "
                "If indispensable user information is absent, ask a specific request_input question. "
                "Otherwise write the final answer directly, with no extra deliver_results call. "
                "Do not add unrequested work. Tool-call text is internal and will not be shown.")})
        try:
            reply = await self._reply(user, sid, tid, final_messages, review_definitions or [],
                None if review_definitions is not None else answer, phase, waiting,
                tool_choice="auto" if review_definitions is not None else "required")
            if review_definitions is not None:
                if reply.tool_calls or reply.invalid_tool_calls:
                    return reply
                if reply.text:
                    await self._notice(user, sid, tid, answer, str(reply.text)[:16000])
                if len(str(reply.text)) > 16000 or reply.response_metadata.get("finish_reason") in {"length", "max_tokens", "max_output_tokens", "content_filter"}:
                    answer["incomplete"] = True
            if reply.tool_calls or reply.invalid_tool_calls:
                raise QAError("invalid_tool_call", "正式答复阶段返回了工具调用", 502)
            if not answer["text"].strip():
                if not cards:
                    raise QAError("empty_response", "服务信息已取得，但正式答复未能生成", 502)
                answer["text"] = fallback
                await self._write(user, sid, tid, {"type": "message", "text": answer["text"]})
            elif answer.get("incomplete") and status:
                summary = fallback
                if summary and summary not in answer["text"]:
                    await self._notice(user, sid, tid, answer, summary)
        except QAError as exc:
            # Only generation failures may degrade a confirmed delivery.
            # Persistence failures and cancellation retain their original status.
            if (not cards and reason is None) or not (exc.code in {"model_timeout", "invalid_tool_call", "context_too_large"}
                    or (exc.code=="service_unavailable" and exc.detail=={"phase": "model"})):
                raise
            log.warning("Final response degraded: task=%s code=%s", tid, exc.code)
            if reason is None:
                await self._notice(user, sid, tid, answer, fallback)

    async def _run(self, user, sid, tid, payload, options):
        started = time.monotonic()
        answer, acquired, results = {"text": ""}, False, 0
        messages, active_phase = None, None
        execution, limits = Execution(), self.gateway.limits

        async def phase(stage, title="", *, payload=None):
            nonlocal active_phase
            waiting.stage = stage or waiting.stage
            if active_phase == (stage, title):
                if payload is not None:
                    await self._write(user, sid, tid, payload=payload)
                return
            active_phase = (stage, title) if stage else None
            if stage:
                await self._write(user, sid, tid, {"type": "stage", "stage": stage,
                    "summary": title}, payload=payload)

        waiting = Waiting(limits.wait_notice, phase)
        turn_deadline = asyncio.get_running_loop().time()+limits.turn_timeout
        # Reserve a small part of the same budget for saving receipts and feedback.
        deadline = asyncio.timeout_at(turn_deadline-min(5, limits.turn_timeout/2))
        try:
            async with deadline:
                await phase("prepare", "正在理解请求")
                if self.slots.locked():
                    await phase("prepare", "正在等待可用处理资源")
                async with waiting.during("仍在等待可用处理资源，本轮请求尚未开始执行。"):
                    await self.slots.acquire()
                    acquired = True
                log.info("Task queue: task=%s elapsed=%.3fs", tid, time.monotonic()-started)
                context, model_context, parent = await self._context(user, sid, tid, options, payload.get("parent_task_id"))
                guard = model_context.pop("response_guard", None)
                payload["private_diagnostics"] = guard.get("private_diagnostics", True) if guard else False
                if guard is not None:
                    payload.update(diagnostics_exposed=True, response_labels=guard["labels"])
                if parent:
                    payload["parent_task_id"] = parent
                    await self._write(user, sid, tid, payload=payload)
                reason, ready, delivery_failure = None, False, None
                async with self.gateway.session() as tools:
                    tools.deadline = deadline.when()
                    def action_feedback(error):
                        current, _ = self._action_definitions(tools, execution, payload, model_context, model_rounds)
                        available = {definition["function"]["name"] for definition in current}
                        value = execution.feedback(error, available)
                        log.info("Action validation: task=%s code=%s message=%s detail=%s",
                            tid, error.code, str(error)[:240], encode(value.get("detail", {})))
                        return value

                    def correct_action(error, call=None, operation_id=None):
                        detail = error.detail if isinstance(error.detail, dict) else {}
                        if call is None and reply is not None:
                            candidates = reply.tool_calls or reply.invalid_tool_calls
                            matches = [item for item in candidates if isinstance(item, dict)
                                and item.get("name") == detail.get("tool")]
                            call = matches[0] if len(matches) == 1 else candidates[0] if len(candidates) == 1 else None
                        name = call.get("name") if isinstance(call, dict) else None
                        name = name if isinstance(name, str) else None
                        tool = tools.loaded.get(name)
                        if tool is None and isinstance(detail.get("tool"), str):
                            tool = tools.loaded.get(detail["tool"])
                        if operation_id is None and isinstance(call, dict):
                            operation_id = bindings.get(call.get("id"))
                            if operation_id is None and isinstance(call.get("args"), dict):
                                operation_id = call["args"].get(GOAL)
                        scope = execution.correction_scope(name if name in INPUTS else None,
                            tool=tool, operation_id=operation_id)
                        if reply is None:
                            return execution.correct(error, limits.max_corrections, scope=scope)
                        # Compare semantic state, not new call IDs or rejected
                        # receipt timestamps. Changed arguments still get the
                        # existing bounded correction opportunity.
                        current, _ = self._action_definitions(tools, execution, payload, model_context, model_rounds)
                        operations = []
                        for item in execution.operations.items:
                            state = {key: item.get(key) for key in (
                                "id", "capability", "target", "output", "required", "state", "intent")}
                            state["results"] = execution.operations.result_ids(item)
                            if item.get("search"):
                                state["search"] = [SearchRun(item["search"]).progress, item["search"]["keywords"]]
                            operations.append(state)
                        plan = payload.get("plan", {})
                        return execution.correct(error, limits.max_corrections, scope=scope, decision={
                            "calls": [{"name": call.get("name"), "args": call.get("args")}
                                for call in (reply.tool_calls or reply.invalid_tool_calls) if isinstance(call, dict)] if reply else [],
                            "operations": operations, "references": context.get("references"),
                            "plan": {key: plan.get(key) for key in ("revision", "reviewed", "spec")},
                            "definitions": current})

                    resources = (model_context.get("request_artifacts", {}) if options.result_id
                        else model_context.get("published_artifacts", {}))
                    await tools.prepare(payload["message"], context.get("tools", []), resources=resources.get("items", []))
                    model_context["mcp_servers"] = tools.list_servers(payload["message"])
                    messages = self.dialogue.messages(payload["message"], model_context)
                    if self.agent_profile != DATASET_QA_PROFILE:
                        messages[0] = messages[0].model_copy(update={"content": system_prompt(self.agent_profile)})
                    evidence_ids = ()
                    model_rounds = 0
                    pending_reply = None
                    # Deterministic plan waves consume call/time budgets, not
                    # model-decision rounds. Both dimensions remain bounded.
                    for _ in range(limits.max_rounds+limits.max_calls):
                        round_index = model_rounds
                        if execution.calls>=limits.max_calls and not execution.can_deliver:
                            reason = QAError("step_limit", "工具调用达到本轮预算，请缩小请求范围")
                            break
                        rejection = None
                        saved_plan = payload.get("plan")
                        if saved_plan:
                            await tools.restore_plan(saved_plan)
                        definitions, closing = self._action_definitions(tools, execution, payload, model_context, round_index)
                        advertised = {value["function"]["name"] for value in definitions}
                        reply = None
                        bindings = {}
                        updated = json.loads(messages[1].content)
                        updated["mcp_servers"] = tools.list_servers(payload["message"])
                        updated["discovery_state"] = tools.discovery_status(limit=8)
                        if execution.operations.items:
                            updated["operations"] = execution.operations.view()
                        if saved_plan:
                            saved_plan["acceptance"] = outcome_status(saved_plan, execution.operations, execution.cards.values())
                            updated["plan"] = plan_view(saved_plan, execution.operations)
                            if saved_plan.get("decisions"):
                                updated["plan"]["decisions"] = saved_plan["decisions"]
                        unconfirmed = execution.unconfirmed
                        continuing = [item for item in execution.unfinished_searches
                            if item["state"] == "succeeded" and SearchRun(item["search"]).needs_keywords
                            and item["id"] not in execution.blocked]
                        if closing or continuing or execution.reviewing_scope:
                            guidance = ("Confirm saved receipts against the request. Declare independent goals without repeating completed MCP calls. "
                                "Only scope/evidence decisions are offered now; declare missing goals to reopen execution. "
                                "Object references do not make an earlier requested result auxiliary. Use plan for dependencies or plan-required tools.")
                            if closing:
                                guidance = ("This is the final decision round. Deliver evidence if it satisfies the request; otherwise record the genuinely "
                                    "unfinished goals or ask only for indispensable missing user input. Do not claim a prerequisite completed the whole request.")
                            elif continuing:
                                guidance = ("Continue the saved search with additional distinct keywords using the currently advertised tool schema. "
                                    "For a keyword-only continuation supply __qa_goal and __qa_task={keywords:[...]}; runtime restores saved parameters and scope. "
                                    "Do not repeat completed keywords, re-register this search or add unrequested operations. Independently requested outcomes remain separate.")
                                if saved_plan:
                                    guidance = ("Follow the saved plan's review status. For an offered search continuation supply only __qa_goal and "
                                        "__qa_task={keywords:[...]}. Runtime restores original phrases, filters and scope and reuses saved receipts; "
                                        "do not include complete_request or business arguments, revise completed steps or bypass the plan.")
                            updated["execution_decision"] = {
                                "phase": "finish" if closing else "continue_search" if continuing else "review",
                                "remaining_rounds": limits.max_rounds-round_index,
                                "remaining_calls": max(0, limits.max_calls-execution.calls),
                                "result_ids": list(dict.fromkeys(rid for item in unconfirmed for rid in execution.operations.result_ids(item))),
                                "guidance": guidance}
                            if continuing:
                                updated["execution_decision"]["search_goals"] = [
                                    {"id": item["id"], "capability": item["capability"]} for item in continuing]
                            log.info("Decision checkpoint: task=%s round=%s phase=%s unconfirmed=%s",
                                tid, round_index+1, updated["execution_decision"]["phase"], len(unconfirmed))
                        else:
                            updated.pop("execution_decision", None)
                        current_ids = tuple(card["result_id"] for card in execution.cards.values())
                        if current_ids!=evidence_ids:
                            # Project once from immutable full artifacts. Reusing
                            # a projected preview here irreversibly loses fields.
                            updated["evidence"] = evidence_group(execution.cards.values(), execution.operations, limits.result_chars)
                            evidence_ids = current_ids
                        if payload.get("resume") is not None:
                            updated.pop("pending", None)
                        messages[1] = HumanMessage(encode(updated))
                        if not payload.get("diagnostics_exposed") and (execution.recovering or execution.failures
                                or tools.discovery_errors or any(tools.definition_errors.values())):
                            # Snapshot intent before the next planning response
                            # can see diagnostic text. Later free-text labels are
                            # private; successful data and references stay usable.
                            payload["diagnostics_exposed"] = True
                            payload["response_labels"] = {item["id"]: item["description"]
                                for item in execution.operations.items}
                        try:
                            reply, scheduled = scheduled_reply(saved_plan, execution, tools,
                                max(1, min(limits.max_parallel_reads, limits.max_calls-execution.calls)))
                            if reply is None:
                                if saved_plan:
                                    # Scheduling may discover a missing source.
                                    # The very next decision must see that new
                                    # evidence, not the pre-dispatch snapshot.
                                    updated["plan"] = plan_view(saved_plan, execution.operations)
                                    if saved_plan.get("decisions"):
                                        updated["plan"]["decisions"] = deepcopy(saved_plan["decisions"])
                                    updated["operations"] = execution.operations.view()
                                    messages[1] = HumanMessage(encode(updated))
                                reason = execution.failure_decision(planned=bool(saved_plan), consume=True)
                                if reason:
                                    payload["operations"] = execution.operations.items
                                    await self._write(user, sid, tid, payload=payload)
                                    break
                                if model_rounds >= limits.max_rounds and pending_reply is None:
                                    reason = QAError("step_limit", "处理达到本轮预算，请依据已有内容完成答复")
                                    break
                                if pending_reply is not None:
                                    reply, pending_reply = pending_reply, None
                                else:
                                    model_rounds += 1
                                    reply = await self._reply(user, sid, tid, messages, definitions, waiting=waiting)
                            else:
                                advertised.update(call["name"] for call in reply.tool_calls)
                                log.info("Plan dispatch: task=%s revision=%s steps=%s", tid, saved_plan["revision"], len(reply.tool_calls))
                            retained = execution.scope_proposal
                            if (retained and not scheduled and reply.tool_calls
                                    and all(call["name"] == "remember" and set(call["args"]) == {"goals"}
                                        for call in reply.tool_calls)):
                                restored = deepcopy(retained)
                                for call in restored:
                                    call["id"] = "scope-"+uuid4().hex
                                reply = reply.model_copy(update={"tool_calls": [*reply.tool_calls, *restored]})
                            else:
                                execution.scope_proposal = None
                            if reply.tool_calls:
                                scope_review = not saved_plan and not payload.get("planning") and (
                                    execution.undecided_scope or any(call["name"] == "remember" and call["args"].get("goals")
                                        for call in reply.tool_calls))
                                for call in reply.tool_calls:
                                    name = call["name"]
                                    if name in advertised:
                                        continue
                                    if name == "deliver_results":
                                        # Delivery has no preparation mutation. Its
                                        # existing rejection preserves call pairs,
                                        # budgets and other valid calls in a batch.
                                        continue
                                    tool = tools.loaded.get(name)
                                    if tool is not None and scope_review:
                                        continue  # Preflight below admits only declared work or exact receipt reuse.
                                    if tool is not None and not scheduled and (saved_plan or (
                                            "remember" in advertised and profile(tool).plan_required)):
                                        # These existing proposal guards reject before
                                        # scope mutation, with precise Plan repair or
                                        # planning-required transition feedback.
                                        continue
                                    raise QAError("tool_not_loaded", "当前动作尚未开放，请从当前提供的动作中选择",
                                        detail={"tool": name, "phase": "action_admission", "dispatched": False})
                                terminal = [call for call in reply.tool_calls if call["name"] in {
                                    "deliver_results", "request_input", "respond_from_context"}]
                                if len(terminal)>1:
                                    raise QAError("invalid_tool_call", "同一回复只能选择一种结束或澄清动作", 502)
                                if terminal and terminal[0]["name"]=="respond_from_context" and any(
                                        call["name"] in tools.loaded for call in reply.tool_calls):
                                    raise QAError("invalid_tool_call", "依据上下文答复不能同时声明新的数据操作", 502)
                                bindings = await self._prepare_operations(user, sid, tid, reply, tools, execution, payload, context, json.loads(messages[1].content), scheduled=scheduled)
                                if scope_review:
                                    advertised.update(call["name"] for call in reply.tool_calls if call["name"] in tools.loaded)
                        except QAError as exc:
                            if exc.code not in {"invalid_tool_call", "invalid_parameters", "invalid_pointer", "result_not_found", "tool_not_loaded", "planning_required", "scope_required"}:
                                raise
                            rejection = exc
                        except ValidationError as exc:
                            rejection = execution.validation_error(exc)
                        if not rejection and not reply.tool_calls:
                            try:
                                require_delivery(payload.get("plan"), execution.operations, execution.cards.values())
                                execution.require_result()
                                await self._fallback_delivery(user, sid, tid, payload, execution, required=True)
                            except QAError as exc:
                                if exc.code == "no_matches":
                                    reason = exc
                                    break
                                if exc.code not in {"mcp_required", "invalid_delivery"}:
                                    raise
                                rejection = exc
                                delivery_failure = exc
                        if rejection:
                            # Never replay malformed calls, missing/duplicate IDs or
                            # unpaired results to the provider during correction.
                            if reply is not None and not reply.tool_calls and not reply.invalid_tool_calls:
                                messages.append(reply)
                            feedback = action_feedback(rejection)
                            messages.append(HumanMessage(encode({"runtime_feedback": feedback})))
                            if rejection.code in {"planning_required", "scope_required"}:
                                # A mode transition consumes no parameter-repair
                                # allowance. Repeating the same unresolved decision
                                # still shares the normal no-progress budget.
                                fresh = execution.observe("decision_transition", {
                                    **feedback, "operations": execution.operations.view()})
                                execution.stalled = 0 if fresh else execution.stalled+1
                                log.info("Decision transition: task=%s decision=%s", tid, rejection.code)
                                if execution.stalled >= limits.max_stalled_calls:
                                    reason = QAError("no_progress", "请求范围尚待明确，已保留当前可用内容")
                                    break
                                continue
                            reason = correct_action(rejection)
                            log.info("Action correction: task=%s error=%s corrections=%s stopped=%s",
                                tid, rejection.code, execution.corrections, reason is not None)
                            if reason:
                                break
                            continue
                        if not reply.tool_calls:
                            reason = self._delivery_error(payload, execution)
                            await self._final_reply(user, sid, tid, messages, answer, phase, reason, waiting)
                            await self._finish_task(user, sid, tid, payload, execution, answer, reason)
                            return
                        messages.append(reply)
                        round_progress = False
                        scope_progress = {}
                        correction_errors = []
                        ordered_calls = sorted(reply.tool_calls, key=lambda call: call["name"] in {
                            "deliver_results", "request_input", "respond_from_context"})
                        parallel_results = {}
                        for call_index, call in enumerate(ordered_calls):
                            name, arguments = call["name"], call["args"]
                            tool = tools.loaded.get(name)
                            operation_id = bindings.get(call["id"])
                            prepared_error, target = None, None
                            if call["id"] in execution.prepared:
                                arguments, prepared_error, target = execution.prepared[call["id"]]
                            if (not ready and not reason and not rejection and call["id"] not in parallel_results
                                    and name in advertised and Execution.reusable(tool) and not prepared_error):
                                independent = []
                                for candidate in ordered_calls[call_index:]:
                                    if candidate["name"] not in advertised or not Execution.reusable(tools.loaded.get(candidate["name"])):
                                        break
                                    independent.append(candidate)
                                fetched = await self._parallel_reads(user, sid, tid, independent, bindings, tools,
                                    execution, payload, results, phase, waiting,
                                    artifact_deadline=started+limits.turn_timeout-limits.summary_timeout)
                                parallel_results.update(fetched)
                                results += len(fetched)
                            prefetched = parallel_results.get(call["id"])
                            if prefetched and prefetched.get("error"):
                                prepared_error = prefetched["error"]
                            key = fingerprint([operation_id, name, arguments])
                            invocation = fingerprint([tool.server, tool.name, arguments]) if tool else None
                            fresh = (execution.operations.get(operation_id) or {}).get("plan_fresh")
                            receipt = execution.operations.receipt(invocation, operation_id) if invocation and not prepared_error and not fresh else None
                            reused = next((card for card in execution.cards.values() if receipt and card["result_id"]==receipt.get("result_id")), None)
                            active_search = bool((execution.operations.get(operation_id) or {}).get("search"))
                            search_progress = (SearchRun(execution.operations.get(operation_id)["search"]).progress
                                if active_search else None)
                            interaction = None
                            rejected = False
                            log.info("Agent action: task=%s name=%s allowed=%s", tid, name, name in advertised)
                            if ready:
                                value = {"executed": False, "message": "交付范围已确定，未继续执行工具"}
                            elif name=="remember" and any(field in arguments for field in ("operations", "calls", "resume")) and not arguments.get("values") and not arguments.get("references"):
                                # Bookkeeping is co-emitted with native calls; it does not consume a business-call slot.
                                value = {"saved": True}
                            elif reason or (not prefetched and execution.calls>=limits.max_calls and (name!="deliver_results" or name not in advertised)):
                                reason = reason or QAError("step_limit", "工具调用达到本轮预算，请缩小请求范围")
                                value = {"error": reason.code, "message": str(reason), "executed": False}
                            elif name not in advertised:
                                execution.calls += 1
                                rejection = QAError("tool_not_loaded", "当前动作尚未开放，请从当前提供的动作中选择")
                                if name=="deliver_results":
                                    if not execution.cards and not execution.failures:
                                        rejection = QAError("mcp_required", "本轮尚未通过MCP执行任务，不能直接交付结果")
                                value = action_feedback(rejection)
                                rejected = True
                            elif name=="deliver_results" and not reason:
                                try:
                                    execution.require_result()
                                    value = await self._deliver(user, sid, tid, arguments, payload, execution, confirm=True)
                                    ready = True
                                except (QAError, ValidationError) as exc:
                                    if isinstance(exc, ValidationError):
                                        exc = execution.validation_error(exc, "交付参数不符合定义")
                                    delivery_failure = exc
                                    value = {"error": exc.code, "message": str(exc)}
                                    if exc.code == "no_matches":
                                        reason = exc
                                    if exc.code in {"mcp_required", "invalid_parameters", "invalid_delivery", "invalid_pointer", "result_not_found"}:
                                        rejection = exc
                                        value = action_feedback(rejection)
                                        rejected = True
                            elif name=="respond_from_context" and not reason:
                                try:
                                    value = await self._context_response(user, sid, tid, arguments, payload, execution, tools)
                                    ready = True
                                except (QAError, ValidationError) as exc:
                                    rejection = execution.validation_error(exc) if isinstance(exc, ValidationError) else exc
                                    value = action_feedback(rejection)
                                    rejected = True
                            elif prefetched and prefetched.get("card"):
                                value = self._evidence(prefetched["card"])
                            elif tool and not prepared_error and operation_id is not None and execution.operations.get(operation_id)["state"] in {"running", "unknown"}:
                                failure = QAError("execution_unknown", "此操作的执行结果尚未确认，未重复执行；请先核实上游状态", 504)
                                execution.failures[operation_id] = failure
                                value = {"error": failure.code, "message": str(failure), "executed": False}
                            elif tool and not prepared_error and not active_search and ((completed := execution.completed(key)) is not None or (completed := reused) is not None):
                                if reused is not None:
                                    execution.operations.reuse(operation_id, key, receipt)
                                execution.operations.finish(operation_id, key, result_id=completed["result_id"])
                                execution.failures.pop(operation_id or key, None)
                                await self._write(user, sid, tid, payload=payload)
                                log.info("Result reused: task=%s tool=%s operation=%s result=%s dispatched=False",
                                    tid, name, operation_id, completed["result_id"])
                                value = {**self._evidence(completed), "executed": False,
                                    "guidance": "This operation already completed in this turn. Use the saved result; no additional execution took place."}
                            else:
                                execution.calls += 0 if prefetched else 1
                                call_started = time.monotonic()
                                try:
                                    if prepared_error:
                                        raise prepared_error
                                    if name in INPUTS:
                                        if name=="resolve_resource" and json.loads(messages[1].content).get("reference_issue") and not arguments.get("scope") and not arguments.get("dataset"):
                                            raise QAError("invalid_parameters", "请先明确本次文件定位的数据集范围")
                                        async with waiting.during("正在准备本次查询所需的功能，请稍候。") if name=="load_mcp_tools" else nullcontext():
                                            value = await self._builtin(user, sid, tid, name, arguments, tools, context, payload)
                                        if name=="read_result" and arguments.get("result_id") is None:
                                            value["operations"] = execution.operations.view(arguments.get("offset", 0), min(arguments.get("limit", 20), 8))
                                        if name=="remember":
                                            updated = json.loads(messages[1].content)
                                            updated["references"] = await self._reference_view(user, sid, context.get("references", {}))
                                            updated["memory"] = {key: value for key, value in context.get("memory", {}).items()
                                                if key!="selected_dataset_id"}
                                            if arguments.get("focus") or (arguments.get("references") or {}).get("current"):
                                                updated.pop("reference_issue", None)
                                            messages[1] = HumanMessage(encode(updated))
                                        if name=="request_input":
                                            interaction = context["pending"]
                                    elif active_search:
                                        value, results = await self._search(user, sid, tid, tool, operation_id,
                                            tools, execution, payload, results, phase, waiting)
                                    else:
                                        previous = execution.failures.get(key) if operation_id is None else None
                                        if previous and (previous.code=="execution_unknown" or (previous.code!="mcp_unavailable" and not execution.reusable(tool))):
                                            raise previous
                                        descriptor = profile(tool)
                                        presentation = result_presentation(tool, descriptor)
                                        execution.operations.start(operation_id, key, {"server": tool.server, "name": tool.name}, execution.reusable(tool), invocation,
                                            presentation=presentation)
                                        payload["operations"] = execution.operations.items
                                        await phase("execute", "正在处理："+tool.title, payload=payload)
                                        async with waiting.during("仍在获取所需内容，收到结果后会继续为您整理。"):
                                            tool, output = await self._invoke_mcp(user, tid, key, tool, arguments, tools,
                                                started+limits.turn_timeout-limits.summary_timeout)
                                        card, created = await self._save_tool_result(user, sid, tid, tool, output,
                                            operation_id, key, f"{tid}:{results}", execution, payload, arguments,
                                            source_id=source_identity(tools.servers[tool.server]))
                                        results += int(created)
                                        value = self._evidence(card)
                                except (QAError, ValidationError) as exc:
                                    results = max(results, payload.get("result_sequence", 0))
                                    if isinstance(exc, ValidationError):
                                        exc = execution.validation_error(exc)
                                    if exc.code=="step_limit":
                                        reason = exc
                                    diagnostic = exc.detail if isinstance(exc.detail, dict) else {}
                                    log.info("Tool request rejected: task=%s tool=%s operation=%s code=%s dispatched=%s phase=%s",
                                        tid, name, operation_id, exc.code,
                                        diagnostic.get("dispatched", "unknown"), diagnostic.get("phase", "unknown"))
                                    value = {"error": exc.code, "message": str(exc)}
                                    if exc.detail:
                                        value["detail"] = exc.detail
                                    if tool:
                                        if prepared_error and not prefetched:
                                            execution.operations.reject(operation_id, key, exc)
                                        else:
                                            execution.operations.finish(operation_id, key, error=exc)
                                        await self._write(user, sid, tid, payload=payload)
                                    if exc.code in {"invalid_parameters", "invalid_pointer", "result_not_found", "memory_too_large", "server_not_found"}:
                                        rejection = exc
                                        value = action_feedback(rejection)
                                        value["executed"] = diagnostic.get("dispatched") is True
                                        rejected = True
                                    elif tool:
                                        execution.failures[operation_id or key] = exc
                                        if exc.code=="tool_failed" and execution.reusable(tool):
                                            # A declared read-only/idempotent operation may correct a
                                            # rejected upstream request within the existing global budget.
                                            rejection = exc
                                            value = action_feedback(rejection)
                                            value["executed"] = True
                                            rejected = True
                                    if name=="load_mcp_tools" and exc.code=="mcp_unavailable":
                                        value.update(server=arguments.get("server"), executed=False,
                                            guidance="Only this service's discovery failed. Use already loaded tools or discover another configured service. Discovery does not execute a user operation.")
                                    elif not tool and exc.code in {"mcp_unavailable", "tool_failed", "execution_unknown", "result_too_large"}:
                                        reason = exc
                                finally:
                                    log.info("Tool request: task=%s tool=%s mcp=%s operation=%s elapsed=%.3fs",
                                        tid, name, tool is not None, operation_id, time.monotonic()-call_started)
                            if tool and value.get("result_id"):
                                card = next(card for card in execution.cards.values() if card["result_id"]==value["result_id"])
                                objects = self._register_objects(tool, card, payload)
                                if objects:
                                    value["objects"] = objects
                                reference = {"server": tool.server, "name": tool.name}
                                context["tools"] = [reference, *[ref for ref in context.get("tools", []) if ref!=reference]][:4]
                                explicit_focus = any(item["name"]=="remember" and ("references" in item["args"] or "focus" in item["args"]) for item in reply.tool_calls)
                                descriptor = profile(tool)
                                ref = {"result_id": card["result_id"], "path": descriptor.object, "kind": "object"} if descriptor.object is not None and objects else target
                                operation = execution.operations.get(operation_id) if operation_id else None
                                if ref is not None and operation and (operation.get("required", True) or operation.get("inferred")) and (descriptor.bind or descriptor.object is not None) and not explicit_focus:
                                    context.setdefault("references", {})["current"] = ref
                                    updated = json.loads(messages[1].content)
                                    updated["references"] = await self._reference_view(user, sid, context["references"])
                                    updated.pop("reference_issue", None)
                                    messages[1] = HumanMessage(encode(updated))
                                await self._write(user, sid, tid, context=context)
                            if interaction:
                                await self._fallback_delivery(user, sid, tid, payload, execution)
                                answer["text"] = (answer["text"]+"\n"+interaction["question"]).strip()
                                await asyncio.to_thread(self.store.finish, user, sid, tid, "WAITING_INPUT",
                                    message=answer["text"], interaction=interaction)
                                return
                            if rejected:
                                correction_errors.append((rejection, call, operation_id))
                            elif "error" not in value and (tool is None or value.get("result_id")):
                                execution.corrected(name if name in INPUTS else None, tool=tool, operation_id=operation_id)
                            if not rejected:
                                progress = execution.observe(key, value, name, arguments, context,
                                    scope=operation_id, tool=tool, runtime=payload)
                                if name in {"remember", "review_plan"}:
                                    decision = plan_decision(payload.get("plan"), planning=payload.get("planning", False)) or {}
                                    log.info("Planning progress: task=%s action=%s phase=%s revision=%s advanced=%s",
                                        tid, name, decision.get("phase", "direct"), decision.get("revision"), progress)
                                if active_search:
                                    progress = SearchRun(execution.operations.get(operation_id)["search"]).progress != search_progress
                                if tool and operation_id:
                                    scope_progress[operation_id] = scope_progress.get(operation_id, False) or progress
                                round_progress = round_progress or progress
                                if not progress:
                                    value = {**value, "repeated": True,
                                        "guidance": "This call provided no new evidence. Use the saved result, change the request if needed, or answer the user."}
                            messages.append(ToolMessage(content=encode(value), tool_call_id=call["id"], name=name))
                        newly_blocked = execution.progress(scope_progress, limits.max_stalled_calls)
                        automatic_review = False
                        if not ready and not reason and not rejection and any(call["id"] in bindings for call in reply.tool_calls):
                            fast_context = {**context, "reference_issue": json.loads(messages[1].content).get("reference_issue")}
                            ready = await self._fast_delivery(user, sid, tid, payload, execution, fast_context)
                            automatic_review = ready and not payload.get("plan") and any(
                                item.get("direct") and not item.get("scope_declared") for item in execution.operations.required)
                        if ready:
                            reason = self._delivery_error(payload, execution)
                            review_definitions = None
                            if automatic_review and not reason and model_rounds < limits.max_rounds:
                                review_definitions, _ = self._action_definitions(tools, execution, payload, model_context, model_rounds)
                                model_rounds += 1
                            pending_reply = await self._final_reply(user, sid, tid, messages, answer, phase, reason, waiting,
                                review_definitions=review_definitions)
                            if pending_reply is not None:
                                for field in ("delivery", "delivery_sources"):
                                    payload.pop(field, None)
                                ready = False
                                await self._write(user, sid, tid, payload=payload)
                                continue
                            await self._finish_task(user, sid, tid, payload, execution, answer, reason)
                            return
                        if not reason and not tools.loaded and tools.discovery_errors and all(server in tools.discovery_errors for server in tools.servers):
                            reason = next(reversed(tools.discovery_errors.values()))
                        if not rejection:
                            execution.stalled = 0 if round_progress else execution.stalled+1
                        if newly_blocked:
                            messages.append(HumanMessage(encode({"runtime_feedback": {
                                "guidance": "These outcomes gained no new evidence in repeated rounds; stop expanding them. Complete other necessary outcomes or deliver the saved evidence.",
                                "closed_scopes": sorted(newly_blocked)}})))
                            outstanding = [item for item in execution.operations.required
                                if execution.operations.assessment(item)=="pending" and item["id"] not in execution.blocked]
                            if outstanding:
                                execution.stalled = 0
                            elif not reason and not rejection:
                                reason = QAError("no_progress", "现有结果没有进一步增加，已停止重复查询")
                        if not reason and not rejection and execution.stalled>=limits.max_stalled_calls:
                            status = tools.discovery_status()
                            if (model_rounds < limits.max_rounds and execution.calls < limits.max_calls
                                    and execution.recover_discovery(status, available=bool(tools.loaded))):
                                messages.append(HumanMessage(encode({"runtime_feedback": {
                                    "guidance": "The repeated lookup added no evidence and did not execute a data-source operation. Use the relevant loaded capability or inspect pending capabilities. Use respond_from_context for genuine saved-result interpretation. Do not infer external absence from saved-file candidates.",
                                    "discovery_state": tools.discovery_status(limit=8)}})))
                                log.info("Discovery recovery: task=%s remaining_rounds=%s", tid, limits.max_rounds-model_rounds)
                            else:
                                reason = QAError("no_progress", "连续调用未获得新信息，本轮已保留可用内容")
                        if not reason and not rejection and not payload.get("plan"):
                            # Plan dependency states are refreshed by the next
                            # scheduler pass, before its failure decision. A
                            # revised prerequisite can reopen its descendants.
                            reason = execution.failure_decision()
                        if rejection and not reason:
                            for error, call, operation_id in correction_errors:
                                reason = correct_action(error, call, operation_id)
                                if reason:
                                    break
                            log.info("Action correction: task=%s error=%s corrections=%s stopped=%s",
                                tid, rejection.code, execution.corrections, reason is not None)
                        if reason:
                            break
                    reason = reason or QAError("step_limit", "处理达到本轮预算，请缩小请求范围")
                    log.info("Execution closure: task=%s code=%s model_rounds=%s calls=%s stalled=%s",
                        tid, reason.code, model_rounds, execution.calls, execution.stalled)
                    if reason.code in {"mcp_required", "step_limit", "no_progress"} and not tools.loaded and tools.discovery_errors:
                        reason = next(reversed(tools.discovery_errors.values()))
                    # Delivery selection never executes MCP; final text has no tools.
                    if execution.cards and "delivery" not in payload:
                        try:
                            await self._fallback_delivery(user, sid, tid, payload, execution)
                        except Exception:
                            log.warning("Partial delivery unavailable: task=%s", tid, exc_info=True)
                    if (reason is delivery_failure or reason.code=="no_progress") and "delivery" in payload and execution.operations.required and self._delivery_error(payload, execution) is None:
                        log.info("Delivery recovered from saved evidence: task=%s", tid)
                        reason = None
                    await self._final_reply(user, sid, tid, messages, answer, phase, reason, waiting)
                    await self._finish_task(user, sid, tid, payload, execution, answer, reason)
        except asyncio.CancelledError:
            try:
                await asyncio.to_thread(self.store.finish, user, sid, tid, "CANCELLED", message=answer["text"])
            except QAError:
                pass
        except Exception as exc:
            failure = exc if isinstance(exc, QAError) else QAError("service_unavailable", "服务暂不可用，请稍后重试", 503)
            expired = deadline.expired()
            if expired:
                unknown = QAError("execution_unknown", "MCP服务未在本轮等待上限内返回，暂时无法确认执行结果；未自动重复执行", 504)
                for item in execution.operations.items:
                    if item["state"]=="running":
                        execution.operations.finish(item["id"], item["attempts"][-1]["key"], error=unknown)
                payload["operations"] = execution.operations.items
                message = ("本次请求超过本轮等待上限，暂时无法完成；已取得的有效信息将保留。" if acquired else
                    "等待可用处理资源超过本轮上限，本次请求尚未开始执行。")
                failure = QAError("task_timeout", message, 504, detail={"phase": "execution" if acquired else "queue"})
            log.exception("Agent task failed: task=%s", tid)
            try:
                final_deadline = min(turn_deadline,
                    asyncio.get_running_loop().time()+min(5, limits.turn_timeout/2))
                async with asyncio.timeout_at(final_deadline):
                    if expired:
                        await self._write(user, sid, tid, payload=payload)
                    if execution.cards and "delivery" not in payload:
                        try:
                            await self._fallback_delivery(user, sid, tid, payload, execution)
                        except (QAError, ValidationError):
                            pass
                    if expired and payload.get("delivery") and execution.operations.required and self._delivery_error(payload, execution) is None:
                        message = ("资料已取得，但本次正文未能完整生成。您可以让我按原要求继续整理。"
                            if any(card.get("view_type") == "data" for card in execution.cards.values())
                            else "结果已整理在下方，您可以先查看，并指定下一步要了解或处理的内容。")
                        await self._notice(user, sid, tid, answer, message)
                        await self._finish_task(user, sid, tid, payload, execution, answer)
                        return
                    await self._failure_reply(user, sid, tid, answer, failure, execution.operations, payload)
                    await self._finish_task(user, sid, tid, payload, execution, answer, failure)
            except Exception:
                log.warning("Task finalization interrupted: task=%s", tid, exc_info=True)
                # One bounded persistence-only fallback. It cannot execute tools
                # or restart model waiting; a stale RUNNING task would otherwise
                # leave clients polling until the lease expires.
                try:
                    async with asyncio.timeout(1):
                        await asyncio.to_thread(self.store.finish, user, sid, tid, "FAILED",
                            error={"code": failure.status, "error_code": failure.code,
                                   "message": self._response_notice(failure)})
                except Exception:
                    log.exception("Terminal persistence unavailable: task=%s", tid)
        finally:
            self.context_windows.pop(tid, None)
            if acquired:
                self.slots.release()
                if not asyncio.current_task().cancelling():
                    self._schedule_summary(user, sid)
            log.info("Agent task finished: task=%s elapsed=%.3fs", tid, time.monotonic()-started)
            await self._notify()

    async def cancel(self, user, sid, tid):
        await asyncio.to_thread(self.store.task, user, sid, tid)
        await asyncio.to_thread(self.store.finish, user, sid, tid, "CANCELLED")
        if tid in self.jobs:
            self.jobs[tid].cancel()
        await self._notify()
        return self.task_view(await asyncio.to_thread(self.store.task, user, sid, tid))

    async def delete_session(self, user, sid):
        tid = await asyncio.to_thread(self.store.delete, user, sid)
        if sid in self.summaries:
            self.summaries[sid].cancel()
        if tid in self.jobs:
            self.jobs[tid].cancel()
        await self._notify()
        return {"session_id": sid, "deleted": True}
