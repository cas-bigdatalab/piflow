"""Compute the scene 2 LAI statistics for one local NDVI tile."""
import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image


def calculate(path: Path) -> dict:
    node = path.stem.removeprefix("ndvi_")
    if node not in {"lanzhou", "tashkent", "kathmandu"}:
        raise ValueError(f"Unknown scene 2 NDVI tile: {path.name}")
    config = Path(__file__).resolve().parents[1] / "assets" / "lai_coeff.json"
    coeff = json.loads(config.read_text(encoding="utf-8"))
    a, b = float(coeff["a"]), float(coeff["b"])
    with Image.open(path, formats=["TIFF"]) as image:
        if image.mode != "F":
            raise ValueError("Expected a single-band float32 NDVI TIFF")
        nodata = image.tag_v2.get(42113)  # GDAL_NODATA
        ndvi = np.array(image, dtype=np.float64)

    valid = ndvi[np.isfinite(ndvi)]
    if nodata is not None:
        valid = valid[valid != float(np.float32(nodata))]
    if not valid.size:
        raise ValueError(f"No valid pixels in {path.name}")
    valid = np.clip(valid, *coeff["ndvi_clip"])
    lai = np.maximum(a * valid + b, coeff["lai_min"])
    return {
        "scenario": "场景2 仅节点内可见可用，计算下沉到本地",
        "node": f"node_{node}",
        "formula": f"LAI = {a} * NDVI + {b}",
        "valid_pixels": int(valid.size),
        "ndvi_mean_local": round(float(valid.mean()), 4),
        "lai_mean_local": round(float(lai.mean()), 4),
        "lai_max_local": round(float(lai.max()), 4),
        "ndvi_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "raw_data_exported": False,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ndvi", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = calculate(args.ndvi)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{result['node']}: LAI={result['lai_mean_local']}, pixels={result['valid_pixels']}")


if __name__ == "__main__":
    main()
