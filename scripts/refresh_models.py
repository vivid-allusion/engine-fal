"""Rewrite DEPTH-Models from a folder of fal's queue OpenAPI schemas.

    python scripts/refresh_models.py --from DIR     # DIR/schemas/<endpoint with / as __>.json

A depth model is a picture in and a depth map out: an image-to-image model with an image_url, no prompt and no other
link, that fal names a depth model or that sends a depth_map. Models already in DEPTH-Models stay. Labels,
descriptions, hidden flags, option labels and prices of the files already there are kept.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

from check_schema_sync import extract_input

ROOT = Path(__file__).resolve().parent.parent
DEPTH = ROOT / "engine_fal" / "endpoints" / "DEPTH-Models"
# A depth model makes depth maps only: fal's other kinds (normals, albedo) are not offered.
DEPTH_ONLY = {"prediction_type": ("depth", "see-through-depth")}
OFF = {"depth_and_normal"}


def value(v) -> str:
    return json.dumps(v, ensure_ascii=False)


def wanted(payload: dict, known: bool):
    """The model's Input, if it is a depth model."""
    schema = payload["openapi"]
    model = extract_input(schema)
    if known:
        return model
    out = [v for k, v in schema["components"]["schemas"].items() if k.endswith("Output")]
    sends = set(out[0].get("properties", ())) if out else set()
    named = "depth" in (payload["endpoint"] + payload.get("title", "")).lower() or "depth_map" in sends
    if (payload.get("category") == "image-to-image" and named and sends & {"image", "depth_map"}
            and "image_url" in model.media and model.media == {"image_url"} and "prompt" not in model.props):
        return model
    return None


def param(name: str, spec: dict, required: bool, old: dict) -> dict:
    new = {"label": old.get("label") or spec.get("title") or name.replace("_", " ").title()}
    kind = "select" if spec.get("enum") else {"boolean": "boolean", "integer": "integer", "number": "number"}.get(spec.get("type"), "text")
    new["type"] = kind
    default = False if name in OFF else spec.get("default")
    if default is not None:
        new["default"] = default
    if not required:
        new["optional"] = True
    for key, bound in (("min", "minimum"), ("max", "maximum")):
        if bound in spec:
            new[key] = spec[bound]
    if kind == "select":
        labels = {str(o["value"]): o["label"] for o in old.get("options", ())}
        new["options"] = [{"value": v, "label": labels.get(str(v), str(v))} for v in spec["enum"]
                          if v in DEPTH_ONLY.get(name, spec["enum"])]
    if old.get("description") or (not old and spec.get("description")):
        new["description"] = old.get("description") or spec["description"]
    if old.get("hidden") or (name == "seed" and not old):
        new["hidden"] = True
    return new


def render(endpoint: str, payload: dict, model, old: dict, comments: dict) -> tuple[str, str]:
    ident = old.get("id") or endpoint.replace("/", "-")
    title = payload.get("title") or endpoint
    description = old.get("description") or (
        f"{title} on fal — turns one picture into a depth map. The model takes no prompt; line 1 of the Markdown file is only a note.")
    pricing = old.get("pricing") or {"base_cost": 0.0, "currency": "USD", "note": f"fal list price: see fal.ai/models/{endpoint}."}
    lines = [f"id = {value(ident)}", f"label = {value(old.get('label') or f'{endpoint} · Depth Map')}", 'category = "DEPTH"',
             'platform = "fal"', f"endpoint = {value(endpoint)}", f"description = {value(description)}", "",
             "[pricing]", *(f"{k} = {value(v)}" for k, v in pricing.items()), "",
             "[general]", 'prompt_optional = true', 'image_url_param = "image_url"', "send_prompt = false"]
    schema = payload["openapi"]["components"]["schemas"]
    order = next(v for k, v in schema.items() if k.endswith("Input")).get("x-fal-order-properties", [])
    names = [n for n in old.get("params", {}) if n in model.shapes]
    names += [n for n in dict.fromkeys([*order, *model.shapes]) if n in model.shapes and n not in names]
    for name in names:
        p = param(name, model.shapes[name], name in model.required, old.get("params", {}).get(name, {}))
        lines += ["", *comments.get(name, []), f"[params.{name}]"]
        for key, v in p.items():
            if key == "options":
                lines += ["options = [", *(f"  {{ value = {value(o['value'])}, label = {value(o['label'])} }}," for o in v), "]"]
            else:
                lines.append(f"{key} = {value(v)}")
    return ident, "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="folder", type=Path, required=True, metavar="DIR")
    folder = parser.parse_args().folder
    texts = {f: f.read_text(encoding="utf-8") for f in DEPTH.glob("*.toml")}
    olds = {d["endpoint"]: (d, f) for f, d in ((f, tomllib.loads(t)) for f, t in texts.items())}
    files = {}
    for path in sorted((folder / "schemas").glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        endpoint = payload["endpoint"]
        model = wanted(payload, endpoint in olds)
        if model is None:
            continue
        old, source = olds.get(endpoint, ({}, None))
        found = re.findall(r"((?:^#.*\n)+)^\[params\.(\w+)\]", texts[source], re.M) if source else []
        comments = {name: block.splitlines() for block, name in found}
        ident, text = render(endpoint, payload, model, old, comments)
        files[ident] = text
    if not files:
        sys.exit("no depth models found; nothing changed")
    for old in DEPTH.glob("*.toml"):
        old.unlink()
    for ident, text in files.items():
        (DEPTH / f"{ident}.toml").write_text(text, encoding="utf-8", newline="\n")
    print(f"{len(files)} DEPTH models written")


if __name__ == "__main__":
    main()
