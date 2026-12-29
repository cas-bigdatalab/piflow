"""Aggregate the three scene 2 LAI summaries using valid pixel counts."""
import argparse
import json
import math
from datetime import datetime
from pathlib import Path

REGIONS = ("lanzhou", "tashkent", "kathmandu")


def read_part(region: str, path: Path) -> dict:
    part = json.loads(path.read_text(encoding="utf-8"))
    if part["node"] != f"node_{region}":
        raise ValueError(f"Expected node_{region} on port {region}, got {part['node']}")
    count = part["valid_pixels"]
    mean = part["lai_mean_local"]
    if type(count) is not int or count <= 0:
        raise ValueError(f"Invalid valid_pixels for {region}")
    if type(mean) not in (int, float) or not math.isfinite(mean):
        raise ValueError(f"Invalid lai_mean_local for {region}")
    return {"node": part["node"], "lai_mean_local": mean, "valid_pixels": count}


def main():
    parser = argparse.ArgumentParser()
    for region in REGIONS:
        parser.add_argument(f"--{region}", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    parts = [read_part(region, getattr(args, region)) for region in REGIONS]
    pixels = sum(p["valid_pixels"] for p in parts)
    weighted = sum(p["lai_mean_local"] * p["valid_pixels"] for p in parts) / pixels
    simple = sum(p["lai_mean_local"] for p in parts) / len(parts)
    result = {
        "scenario": "场景2 计算下沉、仅标量出域",
        "metric": "全域平均 LAI",
        "nodes": parts,
        "total_pixels": pixels,
        "lai_mean_area_weighted": round(weighted, 4),
        "lai_mean_simple": round(simple, 4),
        "only_scalars_collected": True,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"LAI={weighted:.4f}, pixels={pixels}")


if __name__ == "__main__":
    main()
