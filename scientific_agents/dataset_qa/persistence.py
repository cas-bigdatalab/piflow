"""Durable sessions, immutable result snapshots and replayable task events."""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import threading
import time
from uuid import uuid4

from sqlalchemy import Column, Float, Integer, MetaData, String, Table, Text, UniqueConstraint, delete, func, insert, or_, select, update

from .results import evidence, prepare_delivery
from .contracts import QAError
from .references import matching_objects
from .responses import delivery_link_suffix, terminal_reply
from ..agent_profiles import DATASET_QA_PROFILE


def now():
    return datetime.now(timezone.utc).isoformat()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


class Store:
    def __init__(self, engine, *, agent_profile=DATASET_QA_PROFILE):
        self.engine, self.lock = engine, threading.RLock()
        self.agent_profile = agent_profile
        meta = MetaData()
        self.sessions = Table(agent_profile.table("sessions"), meta,
            Column("id", String(100), primary_key=True), Column("user_id", String(160), nullable=False),
            Column("request_id", String(160), nullable=False), Column("title", String(255), nullable=False),
            Column("fingerprint", String(64), nullable=False),
            Column("version", Integer, nullable=False), Column("context", Text, nullable=False),
            Column("active_task_id", String(100)), Column("status", String(24), nullable=False),
            Column("created_at", String(40), nullable=False), Column("updated_at", String(40), nullable=False),
            UniqueConstraint("user_id", "request_id"))
        self.tasks = Table(agent_profile.table("tasks"), meta,
            Column("id", String(100), primary_key=True), Column("session_id", String(100), nullable=False, index=True),
            Column("request_id", String(160), nullable=False), Column("fingerprint", String(64), nullable=False),
            Column("status", String(24), nullable=False), Column("stage", String(100)), Column("payload", Text, nullable=False),
            Column("owner", String(100), nullable=False), Column("expires", Float, nullable=False),
            Column("created_at", String(40), nullable=False), Column("updated_at", String(40), nullable=False),
            UniqueConstraint("session_id", "request_id"))
        self.items = Table(agent_profile.table("items"), meta,
            Column("id", Integer, primary_key=True, autoincrement=True), Column("session_id", String(100), nullable=False, index=True),
            Column("task_id", String(100), nullable=False), Column("result_id", String(180), unique=True),
            Column("kind", String(32), nullable=False), Column("role", String(20), nullable=False),
            Column("payload", Text, nullable=False), Column("created_at", String(40), nullable=False))
        self.events = Table(agent_profile.table("events"), meta,
            Column("id", Integer, primary_key=True, autoincrement=True), Column("task_id", String(100), nullable=False, index=True),
            Column("payload", Text, nullable=False))
        meta.create_all(engine)

    @contextmanager
    def transaction(self):
        # SQLite tests share one connection; PostgreSQL also locks the session
        # row, serializing submissions and writes across service processes.
        with self.lock, self.engine.begin() as conn:
            yield conn

    def _session(self, conn, user, sid, lock=False):
        query = select(self.sessions).where(self.sessions.c.id == sid, self.sessions.c.user_id == user, self.sessions.c.status == "ACTIVE")
        row = conn.execute(query.with_for_update() if lock else query).mappings().first()
        if row is None:
            raise QAError("session_not_found", "会话不存在或无权访问", 404)
        return dict(row)

    def session(self, user, sid):
        with self.transaction() as conn:
            return self._session(conn, user, sid)

    def save_summary(self, user, sid, previous, summary, after):
        with self.transaction() as conn:
            session = self._session(conn, user, sid, True)
            context = json.loads(session["context"])
            if session["active_task_id"] or context.get("summary_after", 0)!=previous:
                return False
            context.update(summary=summary, summary_after=after)
            # This internal cache does not invalidate the frontend's version.
            conn.execute(update(self.sessions).where(self.sessions.c.id==sid).values(context=dumps(context)))
            return True

    def create(self, user, title, request_id):
        with self.transaction() as conn:
            # A deterministic ID makes concurrent create retries converge.
            sid = self.agent_profile.session_prefix + "-" + sha256(dumps([user, request_id]).encode()).hexdigest()[:32]
            stamp = now()
            data = dict(id=sid, user_id=user, request_id=request_id, title=title or "新对话", version=0,
                context=dumps({}), active_task_id=None, status="ACTIVE", created_at=stamp, updated_at=stamp,
                fingerprint=sha256(title.encode()).hexdigest())
            from sqlalchemy.dialects.postgresql import insert as pg_insert
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert
            statement = sqlite_insert if self.engine.dialect.name == "sqlite" else pg_insert
            conn.execute(statement(self.sessions).values(**data).on_conflict_do_nothing(index_elements=["id"]))
            row = conn.execute(select(self.sessions).where(self.sessions.c.id == sid)).mappings().one()
            if row["status"] != "ACTIVE":
                raise QAError("session_deleted", "该创建请求对应的会话已删除", 409)
            if row["fingerprint"] != data["fingerprint"]:
                raise QAError("request_conflict", "请求编号已用于不同内容", 409)
            return dict(row)

    def list_sessions(self, user, page, size, keyword=""):
        with self.transaction() as conn:
            where = [self.sessions.c.user_id == user, self.sessions.c.status == "ACTIVE"]
            if keyword:
                where.append(self.sessions.c.title.contains(keyword, autoescape=True))
            total = conn.scalar(select(func.count()).select_from(self.sessions).where(*where))
            rows = conn.execute(select(self.sessions).where(*where).order_by(self.sessions.c.updated_at.desc(), self.sessions.c.id)
                .offset((page-1)*size).limit(size)).mappings().all()
            return [dict(r) for r in rows], total

    def submit(self, user, sid, request_id, payload, expected_version, owner, after_event_seq=0):
        fingerprint = sha256(dumps(payload).encode()).hexdigest()
        with self.transaction() as conn:
            session = self._session(conn, user, sid, True)
            previous = conn.execute(select(self.tasks).where(self.tasks.c.session_id == sid, self.tasks.c.request_id == request_id)).mappings().first()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise QAError("request_conflict", "请求编号已用于不同内容", 409)
                if after_event_seq and not conn.scalar(select(self.events.c.id).where(self.events.c.id == after_event_seq,
                        self.events.c.task_id == previous["id"])):
                    raise QAError("invalid_cursor", "流恢复游标不属于当前请求")
                return dict(previous), False
            if after_event_seq:
                raise QAError("invalid_cursor", "原请求不存在，不能恢复流")
            if expected_version is not None and expected_version != session["version"]:
                raise QAError("version_conflict", "会话已更新，请刷新后重试", 409)
            if session["active_task_id"]:
                raise QAError("session_busy", "当前会话有任务正在处理，请等待或停止后再发送", 409)
            tid, stamp = self.agent_profile.session_prefix + "-task-" + uuid4().hex, now()
            task = dict(id=tid, session_id=sid, request_id=request_id, fingerprint=fingerprint,
                status="RUNNING", stage="understand", payload=dumps(payload), owner=owner, expires=time.time()+45,
                created_at=stamp, updated_at=stamp)
            conn.execute(insert(self.tasks).values(**task))
            claimed = conn.execute(update(self.sessions).where(self.sessions.c.id == sid,
                self.sessions.c.version == session["version"], self.sessions.c.active_task_id.is_(None)).values(active_task_id=tid,
                version=session["version"]+1, title=payload["message"][:80] if session["title"] == "新对话" else session["title"], updated_at=stamp))
            if claimed.rowcount != 1:
                raise QAError("session_busy", "会话已更新，请刷新后重试", 409)
            self._item(conn, sid, tid, "USER_MESSAGE", {"message_id": request_id, "text": payload["message"], "mode": "replace"}, role="user")
            return task, True

    def task(self, user, sid, tid):
        with self.transaction() as conn:
            self._session(conn, user, sid)
            row = conn.execute(select(self.tasks).where(self.tasks.c.id == tid, self.tasks.c.session_id == sid)).mappings().first()
            if row is None:
                raise QAError("task_not_found", "当前会话中不存在此任务", 404)
            return dict(row)

    def task_session(self, user, tid):
        with self.transaction() as conn:
            return conn.scalar(select(self.tasks.c.session_id).join(self.sessions, self.sessions.c.id == self.tasks.c.session_id)
                .where(self.tasks.c.id == tid, self.sessions.c.user_id == user, self.sessions.c.status == "ACTIVE"))

    def pending_question(self, user, sid, tid):
        """Recover the addressed task's own interaction, never the latest sibling."""
        task = self.task(user, sid, tid)
        if task["status"] != "WAITING_INPUT":
            return None
        with self.transaction() as conn:
            raw = conn.scalar(select(self.events.c.payload).where(self.events.c.task_id == tid,
                self.events.c.payload.contains('"type": "interaction"', autoescape=True))
                .order_by(self.events.c.id.desc()).limit(1))
        question = json.loads(raw) if raw else {"question": "请补充该任务所需的信息。"}
        return {"task_id": tid, **{key: question[key] for key in ("question", "options") if key in question}}

    def _pending_questions(self, conn, sid, limit=8):
        """Read waiting leaf tasks; a continued child's question supersedes its ancestors."""
        tasks, superseded = [], set()
        query = select(self.tasks.c.id, self.tasks.c.payload).where(
            self.tasks.c.session_id == sid, self.tasks.c.status == "WAITING_INPUT")
        for row in conn.execute(query.order_by(self.tasks.c.created_at.desc(), self.tasks.c.id.desc())):
            saved = json.loads(row.payload)
            if saved.get("resume") and saved.get("parent_task_id"):
                superseded.add(saved["parent_task_id"])
            if row.id not in superseded:
                tasks.append({"task_id": row.id, "request": saved.get("message", "")[:240]})
                if len(tasks) >= limit:
                    break
        if not tasks:
            return []
        questions = {}
        query = select(self.events.c.task_id, self.events.c.payload).where(
            self.events.c.task_id.in_([task["task_id"] for task in tasks]),
            self.events.c.payload.contains('"type": "interaction"', autoescape=True))
        for row in conn.execute(query.order_by(self.events.c.id.desc())):
            questions.setdefault(row.task_id, json.loads(row.payload))
        return [{**task, **{key: value for key, value in questions.get(task["task_id"],
            {"question": "请补充该任务所需的信息。"}).items() if key in {"question", "options"}}} for task in tasks]

    def pending_questions(self, user, sid):
        with self.transaction() as conn:
            self._session(conn, user, sid)
            return self._pending_questions(conn, sid)

    def _item(self, conn, sid, tid, kind, payload, role="assistant", result_id=None):
        conn.execute(insert(self.items).values(session_id=sid, task_id=tid, kind=kind, role=role,
            payload=dumps(payload), result_id=result_id, created_at=now()))

    def _event(self, conn, tid, data):
        conn.execute(insert(self.events).values(task_id=tid, payload=dumps(data)))

    def write(self, user, sid, tid, data=None, *, context=None, payload=None, card=None, stage=None):
        with self.transaction() as conn:
            session = self._session(conn, user, sid, True)
            row = conn.execute(select(self.tasks).where(self.tasks.c.id == tid, self.tasks.c.session_id == sid)).mappings().first()
            if row is None or row["status"] != "RUNNING" or session["active_task_id"] != tid:
                return False
            changes = {"updated_at": now()}
            if payload is not None:
                changes["payload"] = dumps(payload)
            if data and data["type"] == "stage":
                changes["stage"] = data.get("stage")
            if stage is not None:
                changes["stage"] = stage
            conn.execute(update(self.tasks).where(self.tasks.c.id == tid).values(**changes))
            if context is not None:
                pending = json.loads(session["context"]).get("pending")
                addressed = (payload if payload is not None else json.loads(row["payload"])).get("parent_task_id")
                if (pending and pending["task_id"] not in {tid, addressed}
                        and context.get("pending", {}).get("task_id") != tid):
                    context = {**context, "pending": pending}
                conn.execute(update(self.sessions).where(self.sessions.c.id == sid).values(context=dumps(context),
                    version=session["version"]+1, updated_at=now()))
            if card:
                self._item(conn, sid, tid, "TOOL_RESULT", card, result_id=card["result_id"])
            if data:
                self._event(conn, tid, data)
            return True

    def save_resource(self, user, sid, tid, record, metadata):
        """Private immutable evidence; no display, receipt or focus side effect."""
        with self.transaction() as conn:
            session = self._session(conn, user, sid, True)
            running = conn.scalar(select(self.tasks.c.status).where(self.tasks.c.id==tid,
                self.tasks.c.session_id==sid))
            if running!="RUNNING" or session["active_task_id"]!=tid:
                raise QAError("task_inactive", "当前请求已结束")
            card = {"result_id": "resource-"+uuid4().hex, "view_type": "resource_reference",
                "title": "文件定位来源", "data": record, "resource": metadata}
            self._item(conn, sid, tid, "REFERENCE_EVIDENCE", card, result_id=card["result_id"])
            return card

    def _retain_interrupted(self, conn, sid, tid, payload, *, select_results):
        """Finalize durable receipts without inferring new goals or new results.

        Called while holding the session lock, so cancellation/lease recovery
        cannot race a worker's artifact write or publish an uncommitted result.
        Existing delivery choices, including an explicit empty list, are final.
        Recovery preserves all required committed artifacts, each already bound
        by ingestion limits, even if their sum exceeds normal delivery's budget.
        """
        operations = payload.get("operations") or []
        unfinished = {"code": "execution_unknown", "status": 504,
            "message": "操作已中断，尚未确认上游执行结果；未自动重试"}
        ids = []
        for operation in operations:
            for attempt in operation.get("attempts", []):
                if attempt.get("state")=="running":
                    attempt.update(state="unknown", error=dict(unfinished))
                if (operation.get("required", True) and operation.get("output")=="result"
                        and attempt.get("state")=="succeeded" and isinstance(attempt.get("result_id"), str)):
                    ids.append(attempt["result_id"])
            if operation.get("state")=="running":
                operation["state"] = "unknown"
        if not select_results or "delivery" in payload or not ids:
            return
        # Receipts alone are not enough: the immutable artifact must already
        # exist in this owned session, possibly from an explicit continuation.
        saved = set(conn.scalars(select(self.items.c.result_id).where(self.items.c.session_id==sid,
            self.items.c.result_id.in_(ids), self.items.c.kind.in_(["TOOL_RESULT", "RESULT_CARD"]))))
        ids = [rid for rid in dict.fromkeys(ids) if rid in saved]
        if ids:
            from .operations import Operations
            cards, created, lineage, references = prepare_delivery(self._cards(conn, sid, ids),
                Operations(operations), prefix=tid+":retained", plan=payload.get("plan"))
            for card in created:
                self._item(conn, sid, tid, "TOOL_RESULT", card, result_id=card["result_id"])
            payload["delivery"] = [card["result_id"] for card in cards]
            payload["delivery_sources"] = list(ids)
            if lineage:
                payload["delivery_lineage"] = lineage
            if references:
                payload["references"] = references

    def finish(self, user, sid, tid, status, *, message="", error=None, interaction=None, expired_before=None):
        with self.transaction() as conn:
            session = self._session(conn, user, sid, True)
            row = conn.execute(select(self.tasks).where(self.tasks.c.id == tid, self.tasks.c.session_id == sid)).mappings().first()
            if row is None or row["status"] not in {"RUNNING", "WAITING_INPUT"}:
                return False
            if expired_before is not None and row["expires"] >= expired_before:
                return False
            payload = json.loads(row["payload"])
            if error:
                payload["error"] = error
            if status in {"CANCELLED", "FAILED"}:
                interrupted = (status=="CANCELLED" or expired_before is not None or
                    (error or {}).get("error_code") in {"execution_unknown", "task_timeout", "service_unavailable", "model_timeout"})
                self._retain_interrupted(conn, sid, tid, payload, select_results=interrupted)
            if payload.get("error"):
                # Error codes remain machine-readable; public text never comes
                # from an exception's arbitrary backend message.
                public_error = {**payload["error"], "message": terminal_reply(status,
                    error=payload["error"], retained=bool(payload.get("delivery")), resource_noun=self.agent_profile.resource_noun)}
                payload["error"] = public_error
                if error:
                    error = public_error
            previous_message = None
            cards = self._cards(conn, sid, payload["delivery"]) if payload.get("delivery") else []
            if status in {"COMPLETED", "FAILED", "CANCELLED"}:
                # A worker may stop after streaming but before passing its final
                # text to finish. Reconcile only committed text inside this
                # transaction, so reconnects and history show the same reply.
                streamed = ""
                for raw in conn.scalars(select(self.events.c.payload).where(self.events.c.task_id == tid).order_by(self.events.c.id)):
                    value = json.loads(raw)
                    if value["type"] == "message":
                        streamed = value["text"] if value.get("mode") == "replace" else streamed + value["text"]
                if row["status"] == "WAITING_INPUT":
                    previous_message = conn.execute(select(self.items.c.id, self.items.c.payload).where(
                        self.items.c.task_id == tid, self.items.c.kind == "ASSISTANT_MESSAGE")
                        .order_by(self.items.c.id.desc()).limit(1)).mappings().first()
                supplied = bool(message.strip())
                if not supplied:
                    message = streamed or (json.loads(previous_message["payload"])["text"] if previous_message else "")
                conflicting = bool(streamed and not message.startswith(streamed))
                if conflicting:
                    # Text already seen by the user is authoritative. A stale
                    # worker buffer must not rewrite it through a new protocol.
                    message = streamed
                fallback = terminal_reply(status, error=payload.get("error"), retained=bool(payload.get("delivery")),
                    resource_noun=self.agent_profile.resource_noun)
                if conflicting or status == "CANCELLED" or (status == "FAILED" and not supplied):
                    if not message.rstrip().endswith(fallback):
                        message += ("\n\n" if message.strip() else "")+fallback
                elif not message.strip():
                    message += fallback
                message += delivery_link_suffix(message, cards)
                if message != streamed:
                    # Ordinary replies were already streamed. Only publish a
                    # missing suffix; never replay their earlier chunks twice.
                    self._event(conn, tid, {"type": "message", "text": message[len(streamed):]})
            if message:
                response = {"message_id": tid, "text": message, "mode": "replace"}
                if previous_message:
                    conn.execute(update(self.items).where(self.items.c.id == previous_message["id"]).values(payload=dumps(response)))
                else:
                    self._item(conn, sid, tid, "ASSISTANT_MESSAGE", response)
            if "delivery" in payload and not payload.get("published"):
                result_ids = payload["delivery"]
                for result_id in result_ids:
                    # History references immutable artifacts instead of copying media.
                    self._item(conn, sid, tid, "RESULT_CARD", {"result_id": result_id})
                if result_ids:
                    self._event(conn, tid, {"type": "result", "result_ids": result_ids})
                payload["published"] = True
            if interaction:
                self._event(conn, tid, {"type": "interaction", **interaction})
            conn.execute(update(self.tasks).where(self.tasks.c.id == tid).values(status=status, payload=dumps(payload), updated_at=now()))
            context = json.loads(session["context"])
            if payload.get("published") and payload.get("references"):
                # Publish the display snapshot and its references in the same transaction.
                context["references"] = {**context.get("references", {}), **payload["references"]}
                context["references"] = {key: value for key, value in context["references"].items() if value is not None}
            if status != "WAITING_INPUT" and context.get("pending", {}).get("task_id") == tid:
                context.pop("pending", None)
            # A clarification answer is not completion. Resolve waiting ancestors
            # only when an explicitly continued child actually reaches a terminal state.
            parent_id = payload.get("parent_task_id") if payload.get("resume") and status!="WAITING_INPUT" else None
            visited = {tid}
            resolved = {item["id"]: item for item in payload.get("operations", [])}
            while parent_id and parent_id not in visited:
                visited.add(parent_id)
                parent = conn.execute(select(self.tasks).where(self.tasks.c.id==parent_id,
                    self.tasks.c.session_id==sid)).mappings().first()
                if parent is None or parent["status"]!="WAITING_INPUT":
                    break
                previous = json.loads(parent["payload"])
                previous["resolved_by"] = tid
                if previous.get("operations"):
                    previous["operations"] = [resolved.get(item["id"], item) for item in previous["operations"]]
                if error:
                    previous["error"] = error
                conn.execute(update(self.tasks).where(self.tasks.c.id==parent_id).values(
                    status=status, payload=dumps(previous), updated_at=now()))
                parent_done = {"type": "done", "status": status, "version": session["version"]+1}
                if error:
                    parent_done.update(code=error.get("error_code", error.get("code")), message=error["message"])
                self._event(conn, parent_id, parent_done)
                if context.get("pending", {}).get("task_id")==parent_id:
                    context.pop("pending", None)
                parent_id = previous.get("parent_task_id") if previous.get("resume") else None
            waiting = self._pending_questions(conn, sid)
            if len(waiting) == 1:
                context["pending"] = {key: value for key, value in waiting[0].items() if key != "request"}
            elif context.get("pending", {}).get("task_id") not in {item["task_id"] for item in waiting}:
                context.pop("pending", None)
            conn.execute(update(self.sessions).where(self.sessions.c.id == sid).values(
                active_task_id=None if session["active_task_id"] == tid else session["active_task_id"],
                context=dumps(context), version=session["version"]+1, updated_at=now()))
            done = {"type": "done", "status": status, "version": session["version"]+1}
            if payload.get("error"):
                done.update(code=payload["error"].get("error_code", payload["error"].get("code")),
                    message=payload["error"]["message"])
            self._event(conn, tid, done)
            return True

    def history(self, user, sid, after=0, limit=100, before=None, tail=False):
        with self.transaction() as conn:
            self._session(conn, user, sid)
            return self._history(conn, sid, after, limit, before, tail)

    def _history(self, conn, sid, after, limit, before, tail):
        query = select(self.items).where(self.items.c.session_id == sid,
            self.items.c.kind.not_in(["TOOL_RESULT", "REFERENCE_EVIDENCE"]))
        reverse = tail or before is not None
        query = query.where(self.items.c.id < before) if before is not None else query.where(self.items.c.id > after)
        rows = conn.execute(query.order_by(self.items.c.id.desc() if reverse else self.items.c.id).limit(limit+1)).mappings().all()
        more, rows = len(rows)>limit, rows[:limit]
        rows = [dict(r) for r in (reversed(rows) if reverse else rows)]
        refs = {r["id"]: json.loads(r["payload"])["result_id"] for r in rows
            if r["kind"] == "RESULT_CARD" and set(json.loads(r["payload"])) == {"result_id"}}
        cards = dict(zip(refs, self._cards(conn, sid, list(refs.values()))))
        for row in rows:
            if row["id"] in cards:
                row["payload"] = dumps(cards[row["id"]])
        return rows, more

    def snapshot(self, user, sid, after, limit, before, tail):
        with self.transaction() as conn:
            session = self._session(conn, user, sid, True)
            rows, more = self._history(conn, sid, after, limit, before, tail)
            tids = {r["task_id"] for r in rows}
            if session["active_task_id"]:
                tids.add(session["active_task_id"])
            tasks = conn.execute(select(self.tasks).where(self.tasks.c.id.in_(tids), self.tasks.c.session_id == sid)).mappings().all()
            return session, rows, [dict(t) for t in tasks], more

    def memory(self, user, sid, after=0, before=None, limit=24, tail=False, exclude_task_id=None):
        with self.transaction() as conn:
            self._session(conn, user, sid)
            query = select(self.items).where(self.items.c.session_id == sid, self.items.c.id > after,
                self.items.c.kind.in_(["USER_MESSAGE", "ASSISTANT_MESSAGE"]))
            if before is not None:
                query = query.where(self.items.c.id < before)
            if exclude_task_id:
                query = query.where(self.items.c.task_id != exclude_task_id)
            rows = conn.execute(query.order_by(self.items.c.id.desc() if tail else self.items.c.id).limit(limit)).mappings().all()
            return [{"id": r["id"], "role": r["role"], "text": json.loads(r["payload"])["text"]}
                    for r in (reversed(rows) if tail else rows)]

    def result_refs(self, user, sid, offset, limit):
        with self.transaction() as conn:
            self._session(conn, user, sid)
            rows = list(conn.scalars(select(self.items.c.payload).where(self.items.c.session_id == sid,
                self.items.c.result_id.is_not(None), self.items.c.kind!="REFERENCE_EVIDENCE")
                .order_by(self.items.c.id).offset(offset).limit(limit+1)))
            return [evidence(json.loads(r), 1000) for r in rows[:limit]], len(rows)>limit

    def results(self, user, sid, tid=None, result_id=None):
        with self.transaction() as conn:
            self._session(conn, user, sid)
            query = select(self.items.c.payload).where(self.items.c.session_id == sid, self.items.c.result_id.is_not(None))
            if tid:
                query = query.where(self.items.c.task_id == tid)
            if result_id:
                query = query.where(self.items.c.result_id == result_id)
            else:
                query = query.where(self.items.c.kind!="REFERENCE_EVIDENCE")
            query = query.order_by(self.items.c.id.desc())
            if not tid and not result_id:
                query = query.limit(8)
            return [json.loads(r) for r in conn.scalars(query)][::-1]

    def _cards(self, conn, sid, result_ids):
        rows = conn.scalars(select(self.items.c.payload).where(self.items.c.session_id == sid,
            self.items.c.result_id.in_(result_ids)))
        cards = {card["result_id"]: card for card in map(json.loads, rows)}
        if any(result_id not in cards for result_id in result_ids):
            raise QAError("result_not_found", "交付结果不存在或不属于当前会话", 404)
        return [cards[result_id] for result_id in result_ids]

    def selected_results(self, user, sid, result_ids):
        with self.transaction() as conn:
            self._session(conn, user, sid)
            return self._cards(conn, sid, result_ids)

    def directory_receipts(self, user, sid, scope, *, before=None, limit=8):
        """Page immutable directory evidence under the session ownership boundary."""
        with self.transaction() as conn:
            self._session(conn, user, sid)
            query = select(self.items.c.id, self.items.c.payload).where(
                self.items.c.session_id==sid, self.items.c.kind=="TOOL_RESULT",
                self.items.c.result_id.is_not(None),
                self.items.c.payload.contains('"directory_receipt"', autoescape=True),
                self.items.c.payload.contains(dumps(scope), autoescape=True))
            if before is not None:
                query = query.where(self.items.c.id<before)
            rows = conn.execute(query.order_by(self.items.c.id.desc()).limit(limit)).all()
            return [json.loads(row.payload) for row in rows], rows[-1].id if len(rows)==limit else None

    def latest_display(self, user, sid):
        with self.transaction() as conn:
            self._session(conn, user, sid)
            raw = conn.scalar(select(self.items.c.payload).where(self.items.c.session_id==sid,
                self.items.c.kind=="RESULT_CARD").order_by(self.items.c.id.desc()).limit(1))
            if raw is None:
                return None
            value = json.loads(raw)
            return self._cards(conn, sid, [value["result_id"]])[0] if set(value)=={"result_id"} else value

    def latest_displays(self, user, sid):
        """All artifacts from the latest published delivery, in display order."""
        with self.transaction() as conn:
            self._session(conn, user, sid)
            tid = conn.scalar(select(self.items.c.task_id).where(self.items.c.session_id==sid,
                self.items.c.kind=="RESULT_CARD").order_by(self.items.c.id.desc()).limit(1))
            if tid is None:
                return []
            rows = conn.scalars(select(self.items.c.payload).where(self.items.c.session_id==sid,
                self.items.c.task_id==tid, self.items.c.kind=="RESULT_CARD").order_by(self.items.c.id))
            published = list(map(json.loads, rows))
            saved = {card["result_id"]: card for card in self._cards(conn, sid,
                [card["result_id"] for card in published if set(card)=={"result_id"}])}
            return [saved[card["result_id"]] if set(card)=={"result_id"} else card for card in published]

    def object_reference(self, user, sid, identifier, sources=(), result_id=None):
        """Prefer explicit/relevant scopes, but never pick an ambiguous first hit."""
        identifier = str(identifier)
        with self.transaction() as conn:
            self._session(conn, user, sid)
            scopes = [{"result_id": result_id}] if result_id else list(sources)
            seen, cards, matches, matched = set(), {}, [], set()

            def selection_card(card):
                identity = card.get("object_identity") or {}
                if identity and ("mode" in identity or len(identity.get("fields", [])) == 1):
                    return card
                # Legacy cards recover their descriptor from the actual receipt,
                # never their title, incidental data fields or a tool-name guess.
                raw = conn.scalar(select(self.tasks.c.payload).join(self.items,
                    self.items.c.task_id == self.tasks.c.id).where(self.items.c.session_id == sid,
                    self.items.c.result_id == card["result_id"]))
                if raw:
                    from .capabilities import restore_object_identity
                    return restore_object_identity(card, json.loads(raw))
                return card

            def add(found):
                for ref in found:
                    # A current focus and its parent candidate list may expose
                    # the same row. Their semantic kind is not a second object.
                    identity = (ref["result_id"], ref.get("path", ""))
                    if identity not in matched:
                        matched.add(identity)
                        matches.append(ref)

            for ref in scopes:
                if ref["result_id"] not in cards:
                    cards[ref["result_id"]] = selection_card(self._cards(conn, sid, [ref["result_id"]])[0])
                card = cards[ref["result_id"]]
                seen.add(ref["result_id"])
                add(matching_objects(card, identifier, ref))
                if len(matches)>1:
                    return matches
            if matches or result_id:
                return matches
            # A SQL prefilter avoids decoding every historical artifact. Exact matching
            # and source validation still happen in Python, under the session boundary.
            match = self.items.c.payload.contains(dumps(identifier), autoescape=True)
            if identifier.lstrip("-").isdigit():
                match = or_(match, self.items.c.payload.contains(": "+identifier, autoescape=True))
            query = select(self.items.c.payload).where(self.items.c.session_id==sid,
                self.items.c.result_id.is_not(None), self.items.c.kind!="REFERENCE_EVIDENCE", match)
            for raw in conn.scalars(query.order_by(self.items.c.id.desc())):
                card = json.loads(raw)
                if card["result_id"] not in seen:
                    seen.add(card["result_id"])
                    add(matching_objects(selection_card(card), identifier))
                    if len(matches)>1:
                        return matches
            return matches

    def display_results(self, user, sid, tid):
        with self.transaction() as conn:
            self._session(conn, user, sid)
            raw = conn.scalar(select(self.tasks.c.payload).where(self.tasks.c.id == tid, self.tasks.c.session_id == sid))
            if raw is None:
                raise QAError("task_not_found", "当前会话中不存在此任务", 404)
            payload = json.loads(raw)
            if "delivery" in payload:
                return self._cards(conn, sid, payload["delivery"]) if payload.get("published") else []
            # Results in older tasks were already public; preserve their history.
            return [json.loads(r) for r in conn.scalars(select(self.items.c.payload).where(
                self.items.c.session_id == sid, self.items.c.task_id == tid,
                self.items.c.kind == "RESULT_CARD").order_by(self.items.c.id))]

    def replay(self, user, sid, tid, after):
        self.task(user, sid, tid)
        with self.transaction() as conn:
            rows = conn.execute(select(self.events).where(self.events.c.task_id == tid, self.events.c.id > after)
                .order_by(self.events.c.id).limit(100)).mappings().all()
            values = []
            for row in rows:
                value = json.loads(row["payload"])
                if value["type"] == "result":
                    if "result_ids" in value:
                        value = {"type": "result", "items": self._cards(conn, sid, value["result_ids"])}
                    else:
                        value = {"type": "result", **self._cards(conn, sid, [value["result_id"]])[0]}
                values.append({**value, "task_id": tid, "event_seq": row["id"]})
            return values

    def heartbeat(self, owner, task_ids=None):
        with self.transaction() as conn:
            query = update(self.tasks).where(self.tasks.c.owner == owner, self.tasks.c.status == "RUNNING")
            if task_ids is not None:
                query = query.where(self.tasks.c.id.in_(task_ids))
            conn.execute(query.values(expires=time.time()+45))
            expired = conn.execute(select(self.tasks.c.id, self.tasks.c.session_id, self.sessions.c.user_id)
                .join(self.sessions, self.sessions.c.id == self.tasks.c.session_id)
                .where(self.tasks.c.status == "RUNNING", self.tasks.c.expires < time.time(), self.sessions.c.status == "ACTIVE")).all()
        for tid, sid, user in expired:
            self.finish(user, sid, tid, "FAILED", error={"code": 503, "error_code": "execution_unknown",
                "message": "任务中断，无法确认上游执行结果；未自动重试"}, expired_before=time.time())
        with self.transaction() as conn:
            return set(conn.scalars(select(self.tasks.c.id).where(self.tasks.c.owner == owner, self.tasks.c.status == "RUNNING")))

    def delete(self, user, sid):
        with self.transaction() as conn:
            session = self._session(conn, user, sid, True)
            tids = select(self.tasks.c.id).where(self.tasks.c.session_id == sid)
            conn.execute(delete(self.events).where(self.events.c.task_id.in_(tids)))
            conn.execute(delete(self.items).where(self.items.c.session_id == sid))
            conn.execute(delete(self.tasks).where(self.tasks.c.session_id == sid))
            conn.execute(update(self.sessions).where(self.sessions.c.id == sid).values(status="DELETED", title="", context="{}", active_task_id=None, updated_at=now()))
            return session["active_task_id"]
