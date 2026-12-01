"""Bridge declarative plans to the existing validated MCP execution pipeline."""
from copy import deepcopy
import logging

from jsonschema import Draft202012Validator
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from .capabilities import OBJECT, SUPPORTING, GOAL, TASK, adapted, inputs, profile, request_identifiers, resolve_tool, validate_intent
from .contracts import QAError
from .context import encode, same_identity
from .operations import Operations
from .execution import Execution, fingerprint
from .planning import CallIntent, Check, FromStep, Outcome, Plan, ResultContract, SourceRequirements, Step, Workflow, collection_limit, collection_quantity, outcome_status, validate_revision
from .references import at_path
from .results import collection_paths, combine_results
from .search import SearchRun, TaskDirective, bind_quantity, normalize_keyword


def workflow_definition(definition, loaded, visible=()):
    """Keep hidden capabilities available to planning without duplicating schemas.

    Source identifiers can be supplied by object/inputs, so the planning schema
    must not require the model to invent them. Wire validation stays unchanged.
    """
    if definition["function"]["name"] != "remember":
        return definition
    if "WorkflowStep" not in definition["function"]["parameters"].get("$defs", {}):
        return definition
    catalogue = []
    for tool in loaded.values():
        if tool.alias in visible:
            continue
        descriptor = profile(tool)
        bound = descriptor.bind
        schema = deepcopy(tool.schema)
        if "required" in schema:
            schema["required"] = [name for name in schema["required"] if name not in bound]
        for name in bound:
            field = schema.get("properties", {}).get(name)
            if isinstance(field, dict):
                field["description"] = "Runtime-bound identifier. OMIT from arguments when using object or inputs; do not invent a placeholder."
        item = {"tool": tool.alias, "description": tool.description, "arguments_schema": schema,
            "object_bindings": bound, "execution_mode": "plan_required" if descriptor.plan_required else "direct_allowed"}
        locations = {name: path for name, path in {"object": descriptor.object,
            "artifact": descriptor.artifact.path if descriptor.artifact else None,
            "collection": descriptor.collection}.items() if path is not None}
        if locations:
            item["result_locations"] = locations
        if descriptor.routing:
            item["operations"] = descriptor.routing.operations
            item["outputs"] = descriptor.routing.outputs
        catalogue.append(item)
    if not catalogue:
        return definition
    definition = deepcopy(definition)
    definition["function"]["description"] += (
        " Use these capabilities in plan.steps. execution_mode describes whether direct calls are ever allowed; "
        "call native tools only when offered. Pass business arguments; use object=source_step_key or "
        "inputs={parameter:{step,path}} for exact value dependencies (scalar parameters need scalar paths). "
        "Use object for declared source-record binding and OMIT bound identifiers/placeholders. "
        "Other loaded tools also work in plans. Catalogue: " + encode(catalogue))
    return definition


def _dependency_blocked(operation):
    return (operation["state"] == "unavailable" and operation.get("unavailable_dependency")
        and not operation["attempts"])


def _compile_task_directive(step, tools):
    """Lift recognized atomic call intent; outcome scope belongs to the Plan.

    Search directives carry executable keyword plans and remain on their
    existing path. A reserved-looking field in a native schema is business data.
    """
    tool = resolve_tool(step.tool, tools.loaded)
    descriptor = profile(tool)
    if not (adapted(tool) and descriptor.atomic and not descriptor.search and TASK in step.arguments):
        return
    value = step.arguments[TASK]
    detail = {"step": step.key, "tool": tool.alias, "path": ["arguments", TASK],
        "phase": "plan_validation", "dispatched": False,
        "guidance": "Use step.operation, step.output_format and step.source_requirements for intent, and arguments for business inputs. Plan outcomes determine completion; preserve completed steps."}
    error = next(Draft202012Validator(TaskDirective.model_json_schema()).iter_errors(value), None)
    if error:
        raise QAError("invalid_parameters", "计划中的任务说明不符合已声明的任务契约", detail={
            **detail, "path": [*detail["path"], *error.absolute_path], "constraint": error.validator})
    try:
        directive = TaskDirective.model_validate(value)
    except ValidationError as exc:
        raise QAError("invalid_parameters", "计划中的任务说明无效", detail=detail) from exc
    if directive.keywords is not None or directive.original_keywords is not None:
        raise QAError("invalid_parameters", "此原子步骤不能承载检索关键词计划", detail=detail)
    for name in ("operation", "output_format", "source_requirements"):
        requested = getattr(directive, name)
        if requested is None:
            continue
        existing = getattr(step, name)
        compatible = (requested.refines(existing) if name == "source_requirements" and existing is not None
            else existing in (None, requested))
        if not compatible:
            raise QAError("invalid_parameters", "步骤声明与任务说明中的操作、格式或来源要求不一致", detail={
                **detail, "path": [*detail["path"], name], "field": name})
        setattr(step, name, requested)
    del step.arguments[TASK]


def _compile_task_directives(plan, tools, *, comparison=False):
    for index, step in enumerate(plan.steps):
        candidate = step.model_copy(deep=True) if comparison else step
        try:
            _compile_task_directive(candidate, tools)
        except QAError:
            if not comparison:
                raise
            # Old invalid annotations remain the immutable comparison baseline,
            # so an unexecuted step can remove them. New submissions stay strict.
        else:
            plan.steps[index] = candidate
    return plan


def _allows_object(schema, root, seen=()):
    """Conservatively test type compatibility, without inventing example data.

    Unknown constraints stay runtime-owned. In particular, an object permitted
    by a union must never be reinterpreted as an identifier merely because an
    empty example object would fail its required properties.
    """
    if isinstance(schema, bool):
        return schema
    if not isinstance(schema, dict):
        return True
    kind = schema.get("type")
    if kind is not None and "object" not in ([kind] if isinstance(kind, str) else kind):
        return False
    if "const" in schema and not isinstance(schema["const"], dict):
        return False
    if "enum" in schema and not any(isinstance(value, dict) for value in schema["enum"]):
        return False
    if "$id" in schema and schema is not root:
        return True  # A nested resource changes reference scope; leave it to the schema validator.
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/") and ref not in seen:
        try:
            target = at_path(root, ref[1:])
            parts = ref[1:].split("/")
            for end in range(2, len(parts) + 1):
                scope = at_path(root, "/".join(parts[:end]))
                if isinstance(scope, dict) and "$id" in scope:
                    return True  # Do not resolve across an embedded resource using the outer root.
        except QAError:
            pass  # Authoritative schema validation reports invalid references.
        else:
            if not _allows_object(target, root, (*seen, ref)):
                return False
    if any(not _allows_object(branch, root, seen) for branch in schema.get("allOf", [])):
        return False
    for keyword in ("anyOf", "oneOf"):
        if keyword in schema and not any(_allows_object(branch, root, seen) for branch in schema[keyword]):
            return False
    return True


def _compile_dependencies(plan, tools):
    """Compile declared object-to-identifier edges through normal object binding.

    An explicit leaf pointer stays a value dependency. A declared output object
    (or its enclosing result) can supply a scalar only through the consumer's
    unique declared binding. Reusing object binding also preserves input checks,
    conflicting identifiers and source provenance at the execution boundary.
    """
    producers = {step.key: profile(resolve_tool(step.tool, tools.loaded)) for step in plan.steps}
    for step in plan.steps:
        tool = resolve_tool(step.tool, tools.loaded)
        descriptor = profile(tool)
        for name, ref in list(step.inputs.items()):
            field = tool.schema.get("properties", {}).get(name)
            if field is None or _allows_object(field, tool.schema):
                continue
            producer = producers[ref.step]
            locations = list(dict.fromkeys(path for path in (
                producer.artifact.path if producer.artifact else None, producer.object) if path is not None))
            # Do not infer a collection member, or reinterpret explicit leaves.
            locations = [path for path in locations
                if path == ref.path or path.startswith(ref.path + "/")]
            if not locations:
                continue
            paths = list(dict.fromkeys(descriptor.bind.get(name, [])))
            detail = {"step": step.key, "tool": tool.alias, "path": [name],
                "source": ref.model_dump(), "phase": "plan_validation", "dispatched": False}
            if name in step.arguments:
                raise QAError("invalid_parameters", "来源绑定不能覆盖已给出的参数", detail=detail)
            if len(locations) != 1 or len(paths) != 1 or not paths[0]:
                raise QAError("invalid_parameters", "依赖对象不能唯一绑定到所需参数，尚未执行", detail={
                    **detail, "candidate_paths": [location + path for location in locations for path in paths],
                    "guidance": "Choose an explicit scalar inputs pointer from the declared source, or set object to the intended source record. Preserve completed steps; do not call MCP directly."})
            target = FromStep(step=ref.step, path=locations[0])
            if step.object is not None and step.object != target:
                raise QAError("invalid_parameters", "依赖参数与已选择的对象来源不一致，尚未执行", detail={
                    **detail, "guidance": "Keep one intended source object, or use explicit scalar input pointers for independent values. Preserve completed steps."})
            step.object = target
            del step.inputs[name]
    return plan


def _rejected_export_source(step, tool, item):
    """Only an explicitly selected, never-dispatched source mismatch may retarget."""
    descriptor = profile(tool)
    attempts = item["attempts"]
    last_detail = attempts[-1].get("error", {}).get("detail") if attempts else None
    return (step.goal == item["id"] and item["state"] == "pending"
        and item.get("intent", {}).get("source_requirements") is not None
        and descriptor.artifact and descriptor.artifact.consume
        and (item.get("intent", {}).get("operation") == "export"
            or descriptor.routing and descriptor.routing.operations == ["export"])
        and attempts and all(a["state"] == "rejected" and a.get("dispatched") is False for a in attempts)
        and isinstance(last_detail, dict) and last_detail.get("origin") == "source_requirements")


def _existing_goal(step, tool, concrete, target, operations, excluded):
    """Match declared work by stable identity; a receipt additionally needs exact inputs.

    Goal declarations do not contain full business arguments. Only unexecuted
    work can therefore be adopted by capability/target. Executed work needs an
    accepted receipt for this exact invocation; bookkeeping never retries it.
    """
    capability = {"server": tool.server, "name": tool.name}
    invocation = fingerprint([tool.server, tool.name, concrete])

    def compatible(item):
        if item["id"] in excluded or item.get("capability") != capability:
            return False
        for name, value in item.get("intent", {}).items():
            current = getattr(step, name, None)
            if current is not None and not (current.refines(SourceRequirements.model_validate(value))
                    if name == "source_requirements" and value is not None
                    else same_identity(current, value)):
                return False
        if (not _rejected_export_source(step, tool, item) and (not same_identity(item.get("target"), target)
                or isinstance(step.object, FromStep) or step.inputs)):
            return False
        if item.get("search"):
            search = SearchRun(deepcopy(item["search"]))
            current = profile(tool).search
            directive = step.arguments.get(TASK) or {}
            if directive:
                try:
                    TaskDirective.model_validate(directive, context={"search_policy": search.descriptor.policy})
                except ValidationError:
                    return False
            if (step.fresh or item["state"] not in {"pending", "succeeded"} or current is None
                    or not same_identity(search.descriptor.model_dump(exclude={"policy"}), current.model_dump(exclude={"policy"}))
                    or normalize_keyword(concrete.get(search.descriptor.query, "")) not in
                        {normalize_keyword(word) for word in search.state["keywords"]}
                    or ("keywords" in directive and directive["keywords"] is None)
                    or (directive.get("original_keywords") is not None and
                        {normalize_keyword(word) for word in directive["original_keywords"]} !=
                        {normalize_keyword(word) for word in search.state.get("original_keywords", [])})):
                return False
            try:
                search.extend(concrete, directive.get("keywords"))
            except QAError:
                return False
            return not search.state["done"] or search.state["keywords"] == item["search"]["keywords"]
        if item["state"] == "pending" and all(a["state"] == "rejected" for a in item["attempts"]):
            return True
        receipts = [a for a in item["attempts"] if a["state"] != "rejected"]
        return (not step.fresh and operations.assessment(item) == "accepted" and bool(receipts)
            and all(a["state"] == "succeeded" and a.get("invocation") == invocation for a in receipts))

    if step.goal:
        item = operations.get(step.goal)
        if item is None or not compatible(item):
            raise QAError("invalid_parameters", "步骤不能关联到该目标，请保留其来源、要求和已有执行记录",
                detail={"step": step.key, "goal": step.goal})
        return item
    candidates = [item for item in operations.items
        if (item.get("required", True) or (item.get("search") and not item["search"]["done"])) and compatible(item)]
    if len(candidates) > 1:
        raise QAError("invalid_parameters", "多个目标可对应此步骤，请明确关联已有目标", detail={
            "step": step.key, "goals": [{"id": item["id"], "description": item["description"]} for item in candidates],
            "guidance": "Set this step's goal to the supplied goal ID. Preserve separate goals for independent work."})
    return candidates[0] if candidates else None


def compile_workflow(workflow, tools, previous=None):
    """Compile intent to the existing strict DAG, without changing business values.

    Only adapter-declared file references may be connected implicitly. Multiple
    sources, collection members and arbitrary scalar inputs require explicit refs.
    """
    resolved = {call.key: resolve_tool(call.tool, tools.loaded) for call in workflow.steps}
    descriptors = {key: profile(tool) for key, tool in resolved.items()}
    old = _compile_task_directives(Plan.model_validate(previous["spec"]), tools, comparison=True) if previous else None
    old_steps = {step.key: step for step in old.steps} if old else {}
    old_outcomes = {outcome.key: outcome for outcome in old.outcomes} if old else {}

    def source(step_key):
        descriptor = descriptors[step_key]
        path = descriptor.artifact.path if descriptor.artifact else descriptor.object
        if path is None:
            raise QAError("invalid_parameters", "来源步骤需要明确的对象位置", detail={
                "step": step_key, "guidance": "Use object={step: supplied_step_key, path: grounded_JSON_pointer}; do not guess a collection member."})
        return FromStep(step=step_key, path=path)

    steps = []
    for call in workflow.steps:
        tool, descriptor = resolved[call.key], descriptors[call.key]
        arguments, bindings = deepcopy(call.arguments), deepcopy(call.inputs)
        validator = Draft202012Validator(tool.schema)
        fields = tool.schema.get("properties", {})
        # A clearly typed reference in the argument slot is the same dependency
        # as inputs[name]. Valid business objects are always kept as literals.
        for name, value in list(arguments.items()):
            if (name not in fields or not isinstance(value, dict)
                    or validator.evolve(schema=fields[name]).is_valid(value)):
                continue
            try:
                ref = FromStep.model_validate(value)
            except ValidationError:
                continue  # Ordinary invalid values retain normal schema diagnostics.
            if name in bindings and bindings[name] != ref:
                raise QAError("invalid_parameters", "同一参数声明了不同的来源", detail={"step": call.key, "path": [name]})
            bindings[name] = ref
            del arguments[name]
        target = call.object
        if isinstance(target, str) and target in resolved:
            target = source(target)
        elif isinstance(target, FromStep) and target.step in resolved and "path" not in target.model_fields_set:
            target = source(target.step)
        consume = descriptor.artifact.consume if descriptor.artifact else None
        # Null is not a placeholder when the business schema accepts it. Only
        # discard a non-nullable placeholder with a declared source binding.
        for name, value in list(arguments.items()):
            if (value is None and name in fields and not validator.evolve(schema=fields[name]).is_valid(None)
                    and (name in bindings or (target is not None and name in descriptor.bind))):
                del arguments[name]
        implicit_placeholder = (consume in arguments and arguments[consume] is None and consume in fields
            and not validator.evolve(schema=fields[consume]).is_valid(None))
        if (target is None and consume and (consume not in arguments or implicit_placeholder) and consume not in bindings
                and consume in descriptor.bind):
            candidates = [step.key for step in steps
                if resolved[step.key].server == tool.server and descriptors[step.key].artifact]
            if len(candidates) > 1:
                raise QAError("invalid_parameters", "存在多个可用来源，请在计划中明确选择", detail={
                    "step": call.key, "sources": candidates, "guidance": "Set this step's object to the intended source step key. No data operation has run."})
            if candidates:
                target = source(candidates[0])
                arguments.pop(consume, None)
        prior = old_steps.get(call.key)
        tool_name = prior.tool if prior and resolve_tool(prior.tool, tools.loaded).alias == tool.alias else tool.alias
        intent = {name: getattr(prior, name) if prior and name not in call.model_fields_set else getattr(call, name)
            for name in ("operation", "output_format", "source_requirements")}
        steps.append(Step(key=call.key, goal=call.goal or (prior.goal if prior else None), tool=tool_name, arguments=arguments, fresh=call.fresh,
            object=target, inputs=bindings, depends_on=list(call.depends_on), **intent))
    consumed = set().union(*(step.dependencies() for step in steps))
    outcomes = []
    for call, step in zip(workflow.steps, steps):
        if call.deliver is True or (call.deliver is None and call.key not in consumed):
            descriptor = descriptors[call.key]
            prior = old_steps.get(step.key)
            step.produces = list(prior.produces) if prior and prior.produces else [call.key]
            for key in step.produces:
                outcome = Outcome(key=key, description=call.description or descriptor.label or resolved[call.key].title,
                    kind=descriptor.result.kind if descriptor.result else resolved[call.key].name,
                    constraints=list(call.constraints), checks=list(call.checks), targets=list(call.targets))
                if key in old_outcomes:
                    # Revision input need not repeat runtime-owned identities or
                    # checks. Existing requirements can be strengthened, never erased.
                    original = old_outcomes[key]
                    if not call.description:
                        outcome.description = original.description
                    for field in ("constraints", "checks", "targets"):
                        values = getattr(outcome, field)
                        values[:0] = [value for value in getattr(original, field) if value not in values]
                outcomes.append(outcome)
        elif call.checks or call.targets:
            raise QAError("invalid_parameters", "来源结果的验收条件需要关联到该结果", detail={
                "step": call.key, "guidance": "Set deliver=true to assess this prerequisite as an outcome; do not silently drop its checks."})
    plan = Plan(outcomes=outcomes, steps=steps)  # Validate references/cycles before traversing ancestors.
    by_key = {step.key: step for step in plan.steps}
    by_outcome = {outcome.key: outcome for outcome in plan.outcomes}
    for step in plan.steps:
        if not step.produces:
            continue
        ancestors = step.dependencies()
        while (expanded := ancestors | set().union(*(by_key[key].dependencies() for key in ancestors))) != ancestors:
            ancestors = expanded
        inherited = [value for call in workflow.steps if call.key in ancestors for value in call.constraints]
        for key in step.produces:
            by_outcome[key].constraints = list(dict.fromkeys([*by_outcome[key].constraints, *inherited]))
    return _compile_dependencies(_compile_task_directives(Plan.model_validate(plan.model_dump()), tools), tools)


def _result_checks(plan, tools):
    """Apply declared output checks equally to new and migrated outcomes."""
    for step in plan.steps:
        tool = resolve_tool(step.tool, tools.loaded)
        contract = profile(tool).result
        if contract and step.produces:
            for argument, path in contract.argument_paths.items():
                if argument in step.inputs:
                    continue  # Checked against the resolved value at the shared execution boundary.
                parameter = tool.schema.get("properties", {}).get(argument, {})
                if argument not in step.arguments and "default" not in parameter:
                    continue
                value = step.arguments.get(argument, parameter.get("default"))
                if isinstance(value, (dict, list)):
                    continue  # Structured values use the same runtime contract, without growing plan context.
                check = Check(path=path, test="equals", value=value)
                for outcome in plan.outcomes:
                    if outcome.key not in step.produces:
                        continue
                    existing = [item for item in outcome.checks if item.path == path and item.test == "equals"]
                    if any(not Draft202012Validator({"const": value}).is_valid(item.value) for item in existing):
                        raise QAError("invalid_parameters", "终端步骤参数与成果要求不一致，请保留请求要求修订步骤")
                    if not any(not item.optional for item in existing):
                        outcome.checks.append(check)
    return Plan.model_validate(plan.model_dump())


async def install_plan(service, user, sid, plan, tools, execution, payload, context):
    workflow = {step.key: step for step in plan.steps} if isinstance(plan, Workflow) else {}
    if isinstance(plan, Workflow):
        plan = compile_workflow(plan, tools, payload.get("plan"))
    plan = _result_checks(_compile_dependencies(_compile_task_directives(plan.model_copy(deep=True), tools), tools), tools)
    previous = payload.get("plan")
    previous_spec = _compile_task_directives(Plan.model_validate(previous["spec"]), tools, comparison=True).model_dump() if previous else None
    validate_revision({**previous, "spec": previous_spec} if previous else None, plan)
    spec = plan.model_dump()
    requested = [step.object for step in plan.steps if isinstance(step.object, str)]
    handles = await service._object_index(user, sid, context, payload, requested)
    operations = Operations(execution.operations.items)
    same_targets = not previous or all(not isinstance(step.object, str)
        or (operations.get(previous["operations"].get(step.key)) or {}).get("target") == handles.get(step.object)
        for step in plan.steps)
    if previous and same_identity(previous_spec, spec) and same_targets:
        manifest = tools.protect_plan(step.tool for step in plan.steps)
        previous.setdefault("tool_definitions", manifest)
        return  # Identical bookkeeping is not a new revision or a new review.
    revision = previous["revision"]+1 if previous else 1
    if revision > service.gateway.limits.max_corrections+1:
        raise QAError("invalid_parameters", "计划修订达到本轮预算，请依据已有成果完成答复")
    mapping, contracts, reusable = {}, {}, {}
    outcomes = {outcome.key: outcome for outcome in plan.outcomes}
    old_steps = {step["key"]: step for step in (previous_spec or {}).get("steps", [])}
    for step in plan.steps:
        tool = resolve_tool(step.tool, tools.loaded)
        descriptor = profile(tool)
        contract = descriptor.result or ResultContract(kind=tool.name)
        if any(outcomes[key].kind != contract.kind for key in step.produces):
            raise QAError("invalid_parameters", "步骤的返回类型不能满足所需成果", detail={"step": step.key, "kind": contract.kind})
        contracts[step.key] = contract.model_dump()
        if adapted(tool) and any(key in step.arguments for key in (OBJECT, SUPPORTING, GOAL)):
            raise QAError("invalid_parameters", "计划应使用对象和成果字段，不需要重复填写执行控制参数")
        directive = step.arguments.get(TASK) if adapted(tool) else None
        if directive is not None and not isinstance(directive, dict):
            raise QAError("invalid_parameters", "步骤任务参数须符合工具定义", detail={
                "step": step.key, "path": ["arguments", TASK], "phase": "plan_validation", "dispatched": False})
        if (directive or {}).get("complete_request") is True:
            raise QAError("invalid_parameters", "多步骤计划由成果验收完成，单个步骤不能声明完成整个请求", detail={
                "step": step.key, "path": ["arguments", TASK, "complete_request"],
                "phase": "plan_validation", "dispatched": False,
                "guidance": "For a planned search preserve its keyword directives and set complete_request=false. Plan outcomes control completion."})
        target = None
        if isinstance(step.object, str):
            if step.object not in handles:
                raise QAError("invalid_parameters", "计划对象须引用已提供的来源", detail={"object": step.object})
            target = handles[step.object]
            await service._target_record(user, sid, target)
        if set(step.inputs) & set(step.arguments) or any(key not in tool.schema.get("properties", {}) for key in step.inputs):
            raise QAError("invalid_parameters", "来源绑定须使用工具参数名，且不能覆盖已给出的参数")
        # No prerequisite should run merely to discover that an already known
        # format, bound or required argument was invalid. Source-dependent and
        # cross-field constraints still receive full validation before dispatch.
        deferred = set(step.inputs)
        if isinstance(step.object, FromStep):
            if not descriptor.bind:
                raise QAError("invalid_parameters", "此能力未声明对象参数绑定，请使用明确的输入参数引用")
            deferred.update(descriptor.bind)
        record = await service._target_record(user, sid, target) if target else None
        concrete = inputs(tool, step.arguments, record)
        concrete = {key: value for key, value in concrete.items() if key not in deferred or key in step.arguments}
        try:
            format_inputs = {name for name, path in contract.argument_paths.items()
                if descriptor.artifact and path == descriptor.artifact.path + "/format"}
            validate_intent(tool, step, None if format_inputs & deferred else concrete)
            tools.validate(tool.alias, concrete, deferred=deferred)
        except QAError as exc:
            exc.detail = {**(exc.detail or {}), "step": step.key, "tool": tool.alias,
                "phase": "plan_validation", "dispatched": False}
            raise
        if descriptor.bind and step.object is None:
            grounded = set(step.inputs) | set(request_identifiers(tool, concrete, payload.get("message", "")))
            missing = set(descriptor.bind) - grounded
            if missing:
                candidates = [other.key for other in plan.steps if other.key != step.key
                    and resolve_tool(other.tool, tools.loaded).server == tool.server
                    and profile(resolve_tool(other.tool, tools.loaded)).artifact]
                raise QAError("invalid_parameters", "计划中的操作尚未绑定可信来源，尚未执行任何新步骤", detail={
                    "step": step.key, "fields": sorted(missing), "source_steps": candidates,
                    "available_objects": list(handles)[:12],
                    "phase": "plan_validation", "dispatched": False,
                    "guidance": "Revise this step: set object to the intended source step key (or a supplied object handle) and remove its bound identifiers from arguments. For a scalar use inputs={parameter:{step,path}}. Keep completed steps unchanged; do not call MCP directly."})
        old_id = (previous or {}).get("operations", {}).get(step.key)
        old = operations.get(old_id) if old_id else None
        migrated = False
        if old is None:
            excluded = set(mapping.values()) | set((previous or {}).get("operations", {}).values())
            old = _existing_goal(step, tool, concrete, target, operations, excluded)
            if old is not None:
                migrated, old_id = True, old["id"]
                if _rejected_export_source(step, tool, old):
                    old["plan_retry"] = revision
                step.goal = old_id
                old["target"] = deepcopy(target)
                if old.get("search"):
                    SearchRun(old["search"]).extend(concrete, (step.arguments.get(TASK) or {}).get("keywords"))
                inherited_intent = CallIntent.model_validate(old.get("intent", {}))
                for name in old.get("intent", {}):
                    if getattr(step, name) is None:
                        setattr(step, name, getattr(inherited_intent, name))
                validate_intent(tool, step, None if format_inputs & deferred else concrete)
                if old.get("required", True):
                    if step.key in workflow and workflow[step.key].deliver is False:
                        raise QAError("invalid_parameters", "已登记的必要成果需要保留交付", detail={"step": step.key, "goal": old_id})
                    if not step.produces:
                        if step.key in outcomes:
                            raise QAError("invalid_parameters", "成果标识重复，请使用唯一的步骤标识")
                        outcome = Outcome(key=step.key, description=old["description"], kind=contract.kind,
                            constraints=list(workflow[step.key].constraints) if step.key in workflow else [])
                        plan.outcomes.append(outcome)
                        outcomes[outcome.key] = outcome
                        step.produces = [outcome.key]
                    for key in step.produces:
                        outcomes[key].description = old["description"]
        elif step.goal not in (None, old_id):
            raise QAError("invalid_parameters", "计划修订不能替换步骤已关联的目标", detail={"step": step.key, "goal": old_id})
        signature = fingerprint({**step.model_dump(exclude={"key", "goal", "produces", "fresh"}),
            "tool": [tool.server, tool.name], "arguments": concrete,
            "object": target if isinstance(step.object, str) else step.model_dump()["object"]})
        changed = False
        if old is not None and not migrated:
            old_execution = {key: value for key, value in old_steps[step.key].items() if key not in {"produces", "goal"}}
            new_execution = step.model_dump(exclude={"produces", "goal"})
            if not same_identity(old_execution, new_execution) or (isinstance(step.object, str) and old.get("target") != target):
                changed = True
                rejected = all(attempt["state"] == "rejected" for attempt in old["attempts"])
                safe_failure = (old["state"] == "failed" and old["attempts"]
                    and old["attempts"][-1].get("retry_safe") is True)
                if not (((old["state"] == "pending" or _dependency_blocked(old)) and rejected) or safe_failure):
                    raise QAError("invalid_parameters", "已执行的步骤不能改写；保留其证据并为必要的新操作添加步骤")
                if list(previous["operations"].values()).count(old_id) > 1:
                    # A revised consumer must not mutate a shared receipt or
                    # change another consumer's still-valid input binding.
                    old = None
        if old is not None:
            if changed:
                old.update(capability={"server": tool.server, "name": tool.name}, target=target,
                    state="pending", plan_retry=revision)
                old.pop("unavailable_dependency", None)
                old.pop("unavailable_reason", None)
            operation_id = old_id
        elif Execution.reusable(tool) and not step.fresh and signature in reusable:
            operation_id = reusable[signature]
        else:
            if len(operations.items) >= 16:
                raise QAError("invalid_parameters", "本轮步骤较多，请分批处理")
            operation_id = "op"+str(len(operations.items)+1)
            while operations.get(operation_id):
                operation_id += "_"
            operations.items.append({"id": operation_id, "description": tool.title,
                "capability": {"server": tool.server, "name": tool.name}, "target": target,
                "output": "result", "direct": False, "planned": True, "required": bool(step.produces),
                "state": "pending", "attempts": [], "plan_step": step.key})
        item = operations.get(operation_id)
        if descriptor.search and isinstance(step.arguments.get(TASK), dict):
            try:
                directive = TaskDirective.model_validate(step.arguments[TASK],
                    context={"search_policy": descriptor.search.policy})
            except ValidationError as exc:
                raise QAError("invalid_parameters", "计划中的检索说明无效，请保留原要求修正", detail={
                    "step": step.key, "phase": "plan_validation", "dispatched": False}) from exc
            bind_quantity(item, directive)
            if item.get("count_requirement") and not item.get("search") and item["state"] == "succeeded":
                ids = set(operations.result_ids(item))
                group = [card for card in execution.cards.values() if card["result_id"] in ids]
                if group and {card["result_id"] for card in group} == ids:
                    item["collection_count"] = len(combine_results(group, collection_paths(group, operations), "", None)["data"])
        item["public_label"] = descriptor.label or tool.title
        item["plan_fresh"] = step.fresh
        intent = {name: value for name, value in step.model_dump(include=set(CallIntent.model_fields)).items()
            if value is not None}
        if intent:
            item["intent"] = intent
        if not step.inputs and not isinstance(step.object, FromStep) and not item["attempts"]:
            invocation = fingerprint([tool.server, tool.name, concrete])
            if operations.blocked_receipt(invocation):
                try:
                    operations.start(operation_id, fingerprint([operation_id, tool.alias, concrete]),
                        {"server": tool.server, "name": tool.name}, Execution.reusable(tool), invocation)
                except QAError:
                    pass  # Retain the original failed receipt; installing a plan never retries it.
        mapping[step.key] = operation_id
        if Execution.reusable(tool) and not step.fresh:
            reusable[signature] = operation_id
    for operation_id in set(mapping.values()):
        produced = [key for step in plan.steps if mapping[step.key] == operation_id for key in step.produces]
        item = operations.get(operation_id)
        item.update(required=bool(produced), planned=True,
            plan_step=next(step.key for step in plan.steps if mapping[step.key] == operation_id),
            description="；".join(outcomes[key].description for key in produced)[:240] or item["description"])
    # A revision may remove unused unexecuted auxiliary steps, but not silently
    # erase previously declared user work or receipts still needed by a source.
    for item in operations.items:
        ongoing_search = item.get("search") and not item["search"]["done"]
        if not item.get("required", True) and not ongoing_search:
            continue
        if item["id"] not in mapping.values():
            if item["id"] in (previous or {}).get("operations", {}).values() and not ongoing_search:
                # Outcomes and constraints were retained above. A superseded
                # producer remains an immutable auxiliary receipt, not a goal.
                item["required"] = False
            elif operations.assessment(item) not in {"accepted", "unavailable"}:
                raise QAError("invalid_parameters", "新计划遗漏了已登记的必要操作，请保留原有成果", detail={
                    "goal": item["id"], "description": item["description"], "capability": item.get("capability"),
                    "guidance": "Include a compatible step for this existing goal; use its supplied goal ID when matching is ambiguous. Completed evidence may remain outside the plan."})
    spec = _result_checks(plan, tools).model_dump()
    manifest = tools.protect_plan(step.tool for step in plan.steps)
    execution.operations = operations
    payload["operations"] = operations.items
    labels = deepcopy((previous or {}).get("labels", {}))
    if not payload.get("diagnostics_exposed"):
        labels.update({outcome.key: outcome.description for outcome in plan.outcomes})
    payload["plan"] = {"version": 1, "revision": revision, "spec": spec,
        "operations": mapping, "contracts": contracts, "labels": labels, "tool_definitions": manifest}
    logging.getLogger("flow.dataset_qa").info("Plan installed: revision=%s sources=%s", revision,
        encode([{"step": step.key, "tool": step.tool, "depends_on": sorted(step.dependencies()),
            "object": step.object.model_dump() if isinstance(step.object, FromStep) else bool(step.object),
            "inputs": sorted(step.inputs), "arguments": sorted(step.arguments)} for step in plan.steps]))


def confirm_plan(payload, values):
    saved = payload.get("plan")
    if (not saved or values.revision != saved["revision"]
            or len(values.covered) != len(set(values.covered))
            or set(values.covered) != {item["key"] for item in saved["spec"]["outcomes"]}):
        raise QAError("invalid_parameters", "请对照原请求逐项核对当前计划的全部成果")
    saved["reviewed"] = saved["revision"]
    return {"reviewed": True, "revision": saved["revision"]}


def scheduled_reply(saved, execution, tools, limit):
    """Return ready work only. No model calls, retries, or speculative sources."""
    if not saved:
        return None, {}
    plan = Plan.model_validate(saved["spec"])
    by_key = {step.key: step for step in plan.steps}
    operations = execution.operations
    cards = {card["result_id"]: card for card in execution.cards.values()}
    saved["acceptance"] = outcome_status(saved, operations, cards.values())
    calls, bindings = [], {}

    def empty_input(step, key, ids):
        refs = [*step.inputs.values(), *([step.object] if isinstance(step.object, FromStep) else [])]
        refs = [ref for ref in refs if ref.step == key]
        if not refs or not ids or any(rid not in cards for rid in ids):
            return False
        collection = profile(resolve_tool(by_key[key].tool, tools.loaded)).collection
        if collection is None:
            return False
        prefix = collection+"/"
        indexed = [ref.path[len(prefix):].split("/", 1)[0] for ref in refs if ref.path.startswith(prefix)]
        if not any(index.isascii() and index.isdecimal() for index in indexed):
            return False  # Passing the whole empty collection can be valid.
        try:
            return all(at_path(cards[rid].get("data"), collection) == [] for rid in ids)
        except QAError:
            return False  # Unknown shape is not evidence of an empty collection.

    # Dependency blockage is derived from current receipts, not an execution
    # receipt itself. A repaired/replaced upstream can reopen unexecuted work.
    # Never reset a step with its own attempt, including an uncertain write.
    for step in plan.steps:
        operation = operations.get(saved["operations"][step.key])
        if _dependency_blocked(operation):
            operation["state"] = "pending"
            operation.pop("unavailable_dependency")
            operation.pop("unavailable_reason", None)

    # Block descendants when completed evidence cannot satisfy a prerequisite.
    # This is derived status, not a failed execution; a repaired plan can reopen it.
    for _ in plan.steps:
        changed = False
        for step in plan.steps:
            operation = operations.get(saved["operations"][step.key])
            if operation["state"] != "pending" or operation["attempts"]:
                continue
            for key in step.dependencies():
                dependency = operations.get(saved["operations"][key])
                ids = operations.result_ids(dependency)
                contract = ResultContract.model_validate(saved["contracts"][key])
                unavailable = dependency["state"] in {"failed", "unknown", "unavailable"} or dependency["id"] in execution.blocked
                unavailable |= bool(dependency["state"] == "succeeded" and ids and all(
                    rid in cards and contract.assess(cards[rid].get("data")) == "unavailable" for rid in ids))
                empty = (dependency["state"] == "succeeded"
                    and (not dependency.get("search") or dependency["search"]["done"])
                    and empty_input(step, key, ids))
                progress = dependency.get("search") or {}
                count = len(progress["records"]) if "records" in progress else dependency.get("collection_count")
                quantity_unmet = count is not None and not collection_quantity(saved, dependency, count)["quantity_met"]
                unmet = (dependency["state"] == "succeeded"
                    and (not dependency.get("search") or dependency["search"]["done"])
                    and (quantity_unmet or progress.get("done") and any(
                        saved["acceptance"][outcome]["state"] == "incomplete" for outcome in by_key[key].produces)))
                if unavailable or empty or unmet:
                    operation.update(state="unavailable", unavailable_dependency=dependency["id"])
                    if empty:
                        operation["unavailable_reason"] = "no_matches"
                    elif unmet:
                        operation["unavailable_reason"] = "requirements_unmet"
                    changed = True
                    break
        if not changed:
            break
    saved["acceptance"] = outcome_status(saved, operations, cards.values())
    if saved.get("reviewed") != saved["revision"]:
        return None, {}  # Dependency status is derived even before approval; execution is not.

    def source(ref):
        operation = operations.get(saved["operations"][ref.step])
        ids = operations.result_ids(operation)
        if (ids and operation["state"] == "succeeded" and
                (not operation.get("search") or operation["search"]["done"]) and all(rid in cards for rid in ids)):
            descriptor = profile(resolve_tool(by_key[ref.step].tool, tools.loaded))
            prefix = descriptor.collection + "/" if descriptor.collection is not None else None
            # A declared search owns record identity even for an exact lookup.
            # Other arrays retain their original positional semantics.
            if (descriptor.search or operation.get("search")) and prefix is not None and (
                    ref.path == descriptor.collection or ref.path.startswith(prefix)):
                group, lineage = [cards[rid] for rid in ids], {}
                merged = combine_results(group, collection_paths(group, operations), "", None, lineage,
                    limit=collection_limit(saved, operation, descriptor.collection))
                if ref.path == descriptor.collection:
                    return merged["data"], {"result_id": ids[0], "path": ref.path, "kind": "object"}
                ordinal, separator, rest = ref.path[len(prefix):].partition("/")
                if ordinal.isascii() and ordinal.isdecimal():
                    original = lineage.get(str(int(ordinal)))
                    if original is not None:
                        pointer = original["path"] + ("/" + rest if separator else "")
                        return at_path(cards[original["result_id"]].get("data"), pointer), {
                            "result_id": original["result_id"], "path": pointer, "kind": "object"}
                    raise QAError("invalid_pointer", "依赖对象超出了本次可交付的结果范围")
        if len(ids) != 1 or ids[0] not in cards:
            raise QAError("invalid_parameters", "依赖步骤的来源不唯一，请先明确需要使用的结果")
        value = at_path(cards[ids[0]].get("data"), ref.path)
        return value, {"result_id": ids[0], "path": ref.path, "kind": "object"}

    for step in plan.steps:
        operation = operations.get(saved["operations"][step.key])
        if operation["id"] in bindings.values() or operation["id"] in execution.blocked:
            continue
        search = SearchRun(operation["search"]) if operation.get("search") else None
        continuing_search = (search is not None and not search.state["done"]
            and operation["state"] == "succeeded" and search.arguments() is not None)
        if not continuing_search and (operation["state"] != "pending" or (operation["attempts"] and operation.get("plan_retry") != saved["revision"])):
            continue
        dependencies = [operations.get(saved["operations"][key]) for key in step.dependencies()]
        if any(item["state"] != "succeeded" or (item.get("search") and not item["search"]["done"]) for item in dependencies):
            continue
        usable = True
        for key in step.dependencies():
            # A successful receipt can still violate a declared hard check.
            # Gate only consumers of that step, not independent work or soft
            # quantity targets. Shared receipts retain each step's own checks.
            if any(saved["acceptance"][outcome]["state"] != "accepted" for outcome in by_key[key].produces):
                usable = False
            contract = ResultContract.model_validate(saved["contracts"][key])
            ids = operations.result_ids(operations.get(saved["operations"][key]))
            if not ids or any(rid not in cards or contract.assess(cards[rid].get("data")) != "accepted" for rid in ids):
                usable = False
        if not usable:
            continue
        tool = resolve_tool(step.tool, tools.loaded)
        arguments = deepcopy(step.arguments)
        try:
            for name, ref in step.inputs.items():
                arguments[name] = source(ref)[0]
            if isinstance(step.object, FromStep):
                _, operation["target"] = source(step.object)
        except QAError as exc:
            # Hand only this decision back to ReAct. Independent ready steps may
            # still run; the same missing pointer is never polled automatically.
            saved.setdefault("decisions", {})[step.key] = {"code": exc.code,
                "step": step.key, "phase": "dependency_binding", "dispatched": False,
                "inputs": {name: ref.model_dump() for name, ref in step.inputs.items()},
                "object": step.object.model_dump() if isinstance(step.object, FromStep) else step.object,
                "guidance": "Read the actual dependency result and revise this unexecuted step's source pointer or ask for the unresolved choice. Preserve completed steps; do not call MCP directly."}
            continue
        saved.get("decisions", {}).pop(step.key, None)
        call_id = f"plan-{saved['revision']}-{step.key}"
        calls.append({"id": call_id, "name": tool.alias, "args": arguments})
        bindings[call_id] = operation["id"]
        if len(calls) >= limit:
            break
    return (AIMessage(content="", tool_calls=calls), bindings) if calls else (None, {})
