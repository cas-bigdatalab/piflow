"""Versioned outcome contracts and dependency scheduling, without model execution.

Plans contain only intent, parameters and source pointers. Receipts remain in the
existing operations ledger; neither a planner nor a review can invent success.
"""
from copy import deepcopy
import json
import math
from typing import Annotated, Any, Literal

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .context import encode, pointer_tokens, same_identity
from .contracts import QAError
from .references import at_path


Key = Annotated[str, Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9_-]+$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SourceRequirements(Contract):
    """Explicit source constraints; unspecified dimensions retain selected data."""
    criteria: dict[str, Any] | None = Field(...,
        description="Explicit query constraints for the selected source. Each supplied parameter must match its complete value; omitted parameters are retained. Null adds no query constraint.")
    fields: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(..., max_length=256,
        description="Explicit complete field selection, if requested. Null retains the selected source fields without an additional constraint.")

    @model_validator(mode="before")
    @classmethod
    def finite_json(cls, value):
        if isinstance(value, cls):
            return value
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, RecursionError) as exc:
            raise ValueError("Source requirements must be finite JSON.") from exc
        if len(encoded) > 6000:
            raise ValueError("Source requirements exceed the bounded intent contract.")
        pending = [value]
        while pending:
            item = pending.pop()
            if isinstance(item, dict):
                if any(not isinstance(key, str) for key in item):
                    raise ValueError("Source requirement keys must be strings.")
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
            elif item is not None and not isinstance(item, (str, int, float, bool)):
                raise ValueError("Source requirements must contain only JSON values.")
        return value

    @model_validator(mode="after")
    def distinct_fields(self):
        if self.fields is not None:
            self.fields = list(dict.fromkeys(self.fields))
        return self

    def __eq__(self, other):
        if not isinstance(other, SourceRequirements):
            return NotImplemented
        return same_identity(self.model_dump(), other.model_dump())

    def refines(self, previous: "SourceRequirements") -> bool:
        """Allow added constraints without erasing or changing accepted values."""
        return ((not previous.criteria or self.criteria is not None and all(
            key in self.criteria and same_identity(self.criteria[key], value)
            for key, value in previous.criteria.items()))
            and (previous.fields is None or same_identity(self.fields, previous.fields)))


class CallIntent(Contract):
    """Requested operation, separate from the selected tool's capabilities."""
    operation: str | None = Field(default=None, min_length=1, max_length=80,
        description="Requested operation from advertised capability operations, e.g. export for representation-only conversion; filtering is a different operation.")
    output_format: str | None = Field(default=None, min_length=1, max_length=40,
        description="User-requested output format; preserve it when choosing or correcting a tool.")
    source_requirements: SourceRequirements | None = Field(default=None,
        description="Explicit current source constraints for an export. Use null dimensions for pure format conversion; preserve constraints already declared during this request.")


class Check(Contract):
    path: str = Field(max_length=1000)
    test: Literal["exists", "equals", "at_least", "at_most"] = "exists"
    value: str | int | float | bool | None = None
    optional: bool = False

    def __eq__(self, other):
        if not isinstance(other, Check):
            return NotImplemented
        return same_identity(self.model_dump(), other.model_dump())

    @model_validator(mode="after")
    def valid(self):
        pointer_tokens(self.path)
        if self.test in {"at_least", "at_most"} and (isinstance(self.value, bool) or not isinstance(self.value, (int, float))):
            raise ValueError("A numeric check requires a finite number.")
        return self

    def matches(self, data):
        try:
            actual = at_path(data, self.path)
        except QAError:
            return self.optional
        if self.test == "exists":
            return actual is not None
        if self.test == "equals":
            return Draft202012Validator({"const": self.value}).is_valid(actual)
        actual = len(actual) if isinstance(actual, (list, dict)) else actual
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            return False
        return actual >= self.value if self.test == "at_least" else actual <= self.value


class ResultContract(Contract):
    """Adapter-owned result semantics; no matching of user wording."""
    kind: str = Field(min_length=1, max_length=100)
    requires: list[Check] = Field(default_factory=list, max_length=16)
    unavailable_when: list[Check] = Field(default_factory=list, max_length=8)
    target_paths: list[str] = Field(default_factory=list, max_length=8,
        description="Adapter-declared quantities whose shortfall is reported without blocking usable results.")
    argument_paths: dict[str, str] = Field(default_factory=dict, max_length=8,
        description="Result fields that must equal actual tool input values, e.g. an output format.")
    format_path: str | None = Field(default=None, max_length=1000,
        description="Optional JSON Pointer to the declared output format, independent of file storage. Must be constrained by requires or argument_paths.")
    coverage: str | None = Field(default=None, max_length=1000,
        description="Optional pointer to adapter-verified coverage with state complete, partial or unknown.")

    def assess(self, data):
        if self.unavailable_when and all(check.matches(data) for check in self.unavailable_when):
            return "unavailable"
        if not all(check.matches(data) for check in self.requires):
            return "incomplete"
        if self.coverage is not None:
            try:
                value = at_path(data, self.coverage)
                if (value.get("state") if isinstance(value, dict) else value) != "complete":
                    return "incomplete"
            except QAError:
                return "incomplete"
        return "accepted"

    def validate_arguments(self, data, arguments):
        """One output contract for direct, planned and dependency-bound calls."""
        if not self.argument_paths or self.assess(data) == "unavailable":
            return
        mismatches = []
        for argument, path in self.argument_paths.items():
            if argument not in arguments:
                continue  # An omitted optional input is not an explicit constraint.
            try:
                actual = at_path(data, path)
            except QAError:
                mismatches.append(path)
                continue
            if not Draft202012Validator({"const": arguments[argument]}).is_valid(actual):
                mismatches.append(path)
        if mismatches:
            raise QAError("invalid_result", "工具结果与请求参数不一致，未确认为已完成", 502,
                detail={"paths": mismatches, "dispatched": True})


class Outcome(Contract):
    key: Key
    description: str = Field(min_length=1, max_length=240)
    kind: str = Field(min_length=1, max_length=100, description="Advertised output kind; schema is not records, job submission is not an artifact.")
    constraints: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(default_factory=list, max_length=12, description="Preserve user scope, counts and rules.")
    checks: list[Check] = Field(default_factory=list, max_length=16, description="Checks on full results. Empty search results are valid.")
    targets: list[Check] = Field(default_factory=list, max_length=16, description="Desired quantities; report shortfalls without blocking usable artifacts.")


class FromStep(Contract):
    step: Key
    path: str = Field(default="", max_length=1000, description="JSON Pointer into the saved result data, never a model-generated value.")

    @model_validator(mode="after")
    def valid(self):
        pointer_tokens(self.path)
        return self


class Invocation(CallIntent):
    key: Key
    goal: Key | None = Field(default=None,
        description="Existing supplied goal ID when this step continues that goal. Omit when the matching goal is unique; never invent an ID or reuse it for an independent fresh outcome.")
    tool: str = Field(min_length=1, max_length=200)
    arguments: dict = Field(default_factory=dict)
    fresh: bool = Field(default=False, description="True only for an explicitly independent fresh execution. Random/non-idempotent tools are never coalesced.")
    object: str | FromStep | None = Field(default=None, description="Supplied handle or dependency object pointer; resolve ambiguity first.")
    inputs: dict[str, FromStep] = Field(default_factory=dict, max_length=16,
        description="Exact value dependencies. Scalar parameters need scalar result paths; use object for a source record whose identifiers are runtime-bound.")
    depends_on: list[Key] = Field(default_factory=list, max_length=16)

    def dependencies(self):
        refs = [*self.inputs.values(), *([self.object] if isinstance(self.object, FromStep) else [])]
        return set(self.depends_on) | {ref.step for ref in refs}


class Step(Invocation):
    produces: list[Key] = Field(default_factory=list, max_length=16, description="User outcomes completed by this step; empty means an auxiliary prerequisite.")


class WorkflowStep(Invocation):
    arguments: dict = Field(default_factory=dict,
        description="Literal business parameters only; omit __qa_* metadata and parameters supplied by object/inputs. Never use null or invented source identifiers as placeholders.")
    object: str | FromStep | None = Field(default=None,
        description="Source step key, supplied object handle, or explicit step/path. Omit only when the file source is unambiguous.")
    deliver: bool | None = Field(default=None,
        description="Omit to deliver terminal steps. True also delivers this intermediate result; false marks an auxiliary step.")
    description: str = Field(default="", max_length=240)
    constraints: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(default_factory=list, max_length=12)
    checks: list[Check] = Field(default_factory=list, max_length=16,
        description="Checks on this delivered result. Set deliver=true if this is also a prerequisite.")
    targets: list[Check] = Field(default_factory=list, max_length=16,
        description="Soft quantity targets on this delivered result; shortfalls do not block usable output.")


class Workflow(Contract):
    """Model-facing calls; output kinds and producer bookkeeping are runtime-owned."""
    steps: list[WorkflowStep] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def valid(self):
        if len({step.key for step in self.steps}) != len(self.steps):
            raise ValueError("Step keys must be unique.")
        if len(encode(self.model_dump())) > 12000:
            raise ValueError("Plan exceeds the bounded intent contract.")
        return self


class Plan(Contract):
    outcomes: list[Outcome] = Field(min_length=1, max_length=16)
    steps: list[Step] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def valid(self):
        keys, outcomes = {step.key for step in self.steps}, {outcome.key for outcome in self.outcomes}
        if len(keys) != len(self.steps) or len(outcomes) != len(self.outcomes):
            raise ValueError("Step and outcome keys must be unique in their respective lists.")
        produced = [key for step in self.steps for key in step.produces]
        if set(produced) != outcomes or len(produced) != len(outcomes):
            raise ValueError("Each outcome needs exactly one terminal producer; auxiliary steps produce no outcome.")
        pending = {step.key: step.dependencies() for step in self.steps}
        if any(not deps <= keys for deps in pending.values()):
            raise ValueError("Dependencies must name steps in this plan.")
        while pending:
            ready = {key for key, deps in pending.items() if not deps & pending.keys()}
            if not ready:
                raise ValueError("Dependencies must form an acyclic graph.")
            pending = {key: deps for key, deps in pending.items() if key not in ready}
        needed = {step.key for step in self.steps if step.produces}
        by_key = {step.key: step for step in self.steps}
        while (expanded := needed | set().union(*(by_key[key].dependencies() for key in needed))) != needed:
            needed = expanded
        if needed != keys:
            raise ValueError("Every auxiliary step must support a requested outcome.")
        if len(encode(self.model_dump())) > 12000:
            raise ValueError("Plan exceeds the bounded intent contract.")
        return self


class Review(Contract):
    revision: int = Field(ge=1)
    covered: list[Key] = Field(min_length=1, max_length=16, description="All outcome keys, after comparing the original request, selections and constraints with this plan. If any requirement is missing, revise remember.plan instead of confirming.")


def validate_revision(previous, plan):
    """Rewording cannot drop requirements or replay completed work."""
    if not previous:
        return
    old = Plan.model_validate(previous["spec"])
    steps = {step.key: step for step in plan.steps}
    for step in old.steps:
        current_step = steps.get(step.key)
        if current_step is None and step.source_requirements is not None:
            raise QAError("invalid_parameters", "计划修订须保留已声明来源要求的步骤标识", detail={"step": step.key})
        if current_step is not None and (any(getattr(step, field) is not None
                and getattr(current_step, field) != getattr(step, field)
                for field in ("operation", "output_format"))
                or step.source_requirements is not None and (current_step.source_requirements is None
                    or not current_step.source_requirements.refines(step.source_requirements))):
            raise QAError("invalid_parameters", "计划修订须保留已声明的操作目的和输出格式，以及来源要求", detail={"step": step.key})
    current = {outcome.key: outcome for outcome in plan.outcomes}
    for outcome in old.outcomes:
        value = current.get(outcome.key)
        if (value is None or value.kind != outcome.kind
                or not set(outcome.constraints) <= set(value.constraints)
                or not all(check in value.checks for check in outcome.checks)
                or not all(check in value.targets for check in outcome.targets)):
            raise QAError("invalid_parameters", "计划修订须保留尚需交付的成果及原有要求")


def plan_decision(saved=None, *, planning=False):
    """Describe the next semantic decision; validation and dispatch stay in code."""
    if saved:
        revision = saved["revision"]
        if saved.get("reviewed") != revision:
            return {"phase": "review", "revision": revision,
                "next_action": {"name": "review_plan", "arguments": {
                    "revision": revision, "covered": [item["key"] for item in saved["spec"]["outcomes"]]}},
                "guidance": "Compare this plan with the current request. Confirm only if scope and constraints match; otherwise revise remember.plan. Saving again does not confirm it."}
        return {"phase": "execute", "revision": revision,
            "guidance": "Runtime schedules ready steps from this reviewed plan; no repeated registration is needed."}
    if planning:
        return {"phase": "plan", "next_action": {"name": "remember", "field": "plan"},
            "guidance": "Submit the required tool steps in remember.plan. Goals alone do not provide executable arguments or dependencies."}
    return None


def plan_view(saved, operations):
    if not saved:
        return None
    plan = Plan.model_validate(saved["spec"])
    editable = []
    for step in plan.steps:
        value = step.model_dump(exclude={"produces"}, exclude_defaults=True)
        if isinstance(step.object, FromStep):
            # Empty JSON Pointer means the root; omission means infer a default.
            value["object"] = step.object.model_dump()
        value["deliver"] = bool(step.produces)
        # Existing outcome requirements are shown separately and retained by
        # compile_workflow on revision; models need not copy runtime bookkeeping.
        editable.append(value)
    return {"revision": saved["revision"], "reviewed": saved.get("reviewed") == saved["revision"],
        "decision": plan_decision(saved),
        "outcomes": [outcome.model_dump() for outcome in plan.outcomes],
        "editable": {"steps": editable},
        "step_status": {step.key: (operations.get(saved["operations"][step.key]) or {}).get("state", "pending")
            for step in plan.steps}, "acceptance": deepcopy(saved.get("acceptance", {}))}


def plan_input(value):
    """Accept echoed observations without letting them set execution state.

    Business fields remain strict. Only known, read-only runtime annotations are
    excluded; the operations ledger and existing revision guards stay authoritative.
    """
    if not isinstance(value, dict):
        return value
    value = deepcopy(value)
    observations = {"revision", "reviewed", "acceptance", "decision", "decisions", "step_status"}
    if "editable" in value and set(value) <= observations | {"editable", "outcomes"}:
        value = value["editable"]
    if not isinstance(value, dict):
        return value
    for key in observations:
        value.pop(key, None)
    if isinstance(value.get("steps"), list):
        for step in value["steps"]:
            if isinstance(step, dict):
                step.pop("state", None)
    return Plan.model_validate(value) if "outcomes" in value else Workflow.model_validate(value)


def collection_path(operation):
    search = operation.get("search") or {}
    if "collection" in search:
        return search["collection"]
    paths = {attempt["presentation"]["path"] for attempt in operation["attempts"]
        if attempt.get("state") == "succeeded" and (attempt.get("presentation") or {}).get("kind") == "collection"}
    return next(iter(paths)) if len(paths) == 1 else None


def collection_checks(saved, operation, path, *, soft=False):
    """Read the accepted request, without changing its hard/soft distinction."""
    requirement = operation.get("count_requirement")
    checks = [Check(path=path, **requirement)] if requirement and not soft else []
    if not saved:
        return checks
    keys = {key for step in saved["spec"]["steps"]
        if saved["operations"].get(step["key"]) == operation["id"] for key in step["produces"]}
    return checks + [Check.model_validate(check) for outcome in saved["spec"]["outcomes"] if outcome["key"] in keys
        for check in outcome.get("targets" if soft else "checks", [])
        if check["path"] == path and check["test"] in {"at_least", "at_most", "equals"}
        and type(check.get("value")) in {int, float}]


def collection_limit(saved, operation, path):
    limits = [math.floor(check.value) for check in collection_checks(saved, operation, path)
        if check.test in {"at_most", "equals"}]
    return max(0, min(limits)) if limits else None


def collection_minimum(saved, operation, path, *, soft=False):
    return max((math.ceil(check.value) for check in collection_checks(saved, operation, path, soft=soft)
        if check.test in {"at_least", "equals"}), default=0)


def search_target(saved, operation, path, requested=None):
    """Compile a stop threshold; exhaustion still does not waive hard checks."""
    target = max(collection_minimum(saved, operation, path),
        collection_minimum(saved, operation, path, soft=True), requested or 0) or None
    maximum = collection_limit(saved, operation, path)
    if target is None:
        target = maximum
    return max(1, target) if target is not None else None


def collection_quantity(saved, operation, count):
    """Public quantity facts; a fetch threshold never creates a shortfall."""
    path = collection_path(operation)
    minimum = max(collection_minimum(saved, operation, path),
        (operation.get("search") or {}).get("required_count", 0))
    maximum = collection_limit(saved, operation, path)
    delivered = min(count, maximum) if maximum is not None else count
    return {"unique_count": count, "delivery_count": delivered,
        "required_minimum": minimum, "maximum": maximum, "quantity_met": delivered >= minimum,
        "shortfall": max(0, minimum-delivered)}


def outcome_status(saved, operations, cards):
    """Use complete persisted data, never a truncated model preview."""
    plan = Plan.model_validate(saved["spec"])
    by_id = {card["result_id"]: card for card in cards}
    outcomes = {outcome.key: outcome for outcome in plan.outcomes}
    counts = {}

    def matches(check, operation, ids):
        search = (operation or {}).get("search") or {}
        if (operation and check.path == collection_path(operation)
                and check.test in {"at_least", "at_most", "equals"} and type(check.value) in {int, float}):
            if operation["id"] not in counts:
                if search and set(ids) == set(search.get("result_ids", [])):
                    counts[operation["id"]] = len(search["records"])
                else:
                    from .results import collection_paths, combine_results
                    try:
                        group = [by_id[rid] for rid in ids]
                        counts[operation["id"]] = len(combine_results(group,
                            collection_paths(group, operations), "", None)["data"])
                    except QAError:
                        return all(check.matches(by_id[rid].get("data")) for rid in ids)
            count = counts[operation["id"]]
            maximum = collection_limit(saved, operation, check.path)
            if maximum is not None:
                count = min(count, maximum)
            return Check(path="", test=check.test, value=check.value).matches(count)
        return all(check.matches(by_id[rid].get("data")) for rid in ids)

    status = {}
    for step in plan.steps:
        operation = operations.get(saved["operations"][step.key])
        ids = operations.result_ids(operation) if operation else []
        contract = ResultContract.model_validate(saved["contracts"][step.key])
        for key in step.produces:
            state = "pending"
            if (operation and operation["state"] == "succeeded" and ids and all(rid in by_id for rid in ids)
                    and (not operation.get("search") or operation["search"]["done"])):
                assessments = [contract.assess(by_id[rid].get("data")) for rid in ids]
                if all(item == "unavailable" for item in assessments):
                    state = "unavailable"
                elif all(item == "accepted" for item in assessments):
                    state = "accepted" if all(matches(check, operation, ids)
                        for check in [*outcomes[key].checks,
                            *collection_checks(None, operation, collection_path(operation))]) else "incomplete"
                else:
                    state = "incomplete"
            elif operation and operation["state"] in {"failed", "unknown", "unavailable"}:
                state = "unavailable"
            status[key] = {"state": state, "result_ids": ids}
            if outcomes[key].targets:
                status[key]["targets_met"] = bool(ids) and all(rid in by_id for rid in ids) and all(
                    matches(check, operation, ids) for check in outcomes[key].targets)
    return status


def require_delivery(saved, operations, cards):
    if not saved:
        return
    status = outcome_status(saved, operations, cards)
    saved["acceptance"] = status
    if saved.get("reviewed") != saved["revision"] or any(value["state"] not in {"accepted", "unavailable"} for value in status.values()):
        raise QAError("invalid_delivery", "请求的成果尚未全部核实，请继续必要操作或依据已有内容说明可提供的部分", detail={
            "outcomes": status, "review_required": saved.get("reviewed") != saved["revision"]})
