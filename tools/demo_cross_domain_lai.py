"""Run from the project root: python -m tools.demo_cross_domain_lai [--dry-run]."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from piflow_engine.cn.piflow.engine.local.file_save_stop import result_save_node_id
from piflow_engine.cn.piflow.remote.client import RemoteExecutionClient
from runtime.distributed_dag_submitter import submit_cross_domain_dag
from runtime.remote_dag_scheduler import FILE_SAVE_BUNDLE, REMOTE_SOURCE_BUNDLE, schedule_frontend_dag

CENTERS = {
    "lanzhou": ("兰州数据中心", "10.0.87.111:50062"),
    "tashkent": ("塔什干数据中心", "10.0.87.112:50061"),
    "kathmandu": ("加德满都数据中心", "10.0.87.113:50061"),
}
ROOT_TARGET = CENTERS["lanzhou"][1]
RESULT = "scene2_lai_summary"
OUTPUT_DIR = Path("workspace/outputs/scene2_lai")


def build_demo_dag() -> dict:
    nodes, edges, bindings = [], [], []

    def add_node(key, label, skill, bundle, **params):
        nodes.append({
            "node_id": key,
            "node_name": label,
            "skill": {"skill_id": bundle, "skill_name": skill},
            "input_params": [
                {"param_name": k, "param_type": "string", "value_mode": "manual",
                 "param_value": v, "value_source": "default", "binding_id": ""}
                for k, v in params.items()
            ],
            "output_params": [{"param_name": "output", "param_type": "file_artifact"}],
        })

    def connect(source, dest, port):
        endpoints = {"from_node_id": source, "to_node_id": dest}
        edges.append({"edge_id": f"edge-{source}-{dest}", **endpoints})
        bindings.append({
            "binding_id": f"binding-{source}-{dest}", **endpoints,
            "from_param_name": "output", "to_param_name": port,
        })

    # Each server starts in its own project root. Never embed the submitter's absolute paths.
    for region, (center, target) in CENTERS.items():
        source, local = f"source_{region}", f"lai_{region}"
        add_node(
            source, f"{center}文件源", "remote_source_stop", REMOTE_SOURCE_BUNDLE,
            file_path=f"workspace/cross_domain_test/scene2_lai/ndvi_{region}.tif",
            node_id=center, remote_grpc_target=target,
        )
        add_node(local, f"{center}分区 LAI", "LaiLocal", "workspace/skills/LaiLocal/skill.json")
        connect(source, local, "ndvi")
        connect(local, "aggregate_lai", region)

    add_node("aggregate_lai", "全域 LAI 汇总", "AggregateLai",
             "workspace/skills/AggregateLai/skill.json")
    sink = result_save_node_id(RESULT)
    add_node(sink, "保存全域 LAI", "sink_stop", FILE_SAVE_BUNDLE, result_output_name=RESULT)
    connect("aggregate_lai", sink, "output")
    return {
        "task": {"dag_task_id": "cross-domain-scene2-lai", "dag_task_name": "三地 LAI 分区计算与汇总"},
        "nodes": nodes, "edges": edges, "bindings": bindings,
    }


def save_plan(directory: Path, plan) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name, dag in (("logical", plan.logical_dag_definition), ("physical", plan.dag_definition)):
        path = directory / f"{name}.json"
        path.write_text(json.dumps(dag, ensure_ascii=False, indent=2), encoding="utf-8")
        print(path)
    for node in plan.logical_dag_definition["nodes"]:
        print(f"{node['execution_server']}  {node['node_name']}")


def download_summary(run_id: str, directory: Path) -> None:
    client = RemoteExecutionClient(ROOT_TARGET)
    try:
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            status = client.get_run_status(run_id)
            if status.status == "SUCCESS":
                break
            if status.status in {"FAILED", "CANCELLED"}:
                raise RuntimeError(f"{run_id}: {status.status} {status.message}")
            time.sleep(1)
        else:
            raise TimeoutError(f"等待超时，远端任务可能仍在运行，run_id={run_id}")
        path = directory / f"{RESULT}.json"
        client.download_result(run_id=run_id, result_output_name=RESULT, target_path=path)
    finally:
        client.close()

    summary = json.loads(path.read_text(encoding="utf-8"))
    print(path)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    expected = {"node_lanzhou": 0.5869, "node_tashkent": 1.4900, "node_kathmandu": 2.4685}
    parts = {p["node"]: p["lai_mean_local"] for p in summary["nodes"]}
    if (parts != expected or summary["total_pixels"] != 30000
            or summary["lai_mean_area_weighted"] != 1.5151):
        raise ValueError("汇总结果与场景 2 测试集基准不一致")
    print("场景 2 数值校验通过")


def main() -> None:
    parser = argparse.ArgumentParser(description="三节点跨域 LAI 测试，兰州汇总")
    parser.add_argument("--dry-run", action="store_true", help="只生成逻辑和物理 DAG，不提交")
    args = parser.parse_args()
    dag = build_demo_dag()
    if args.dry_run:
        plan = schedule_frontend_dag(dag, remote_grpc_target=ROOT_TARGET)
        save_plan(OUTPUT_DIR / "preview", plan)
        return

    result = submit_cross_domain_dag(dag, remote_grpc_target=ROOT_TARGET)
    print(f"run_id={result.process_id}  root={result.remote_grpc_target}", flush=True)
    directory = OUTPUT_DIR / result.process_id
    save_plan(directory, result)
    download_summary(result.process_id, directory)


if __name__ == "__main__":
    main()
