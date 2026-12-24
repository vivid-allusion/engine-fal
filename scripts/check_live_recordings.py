"""Checks 7 and 9 of fal's live list, run on a folder of recorded fal answers.

    python scripts/check_live_recordings.py <recordings folder>

Check 9: each made-up answer in tests/fixtures/live_list of a kind that was
recorded uses only recorded key names, and has every key all recorded ones have.
Check 7: the rules in engine_fal/live_list.py, run on the recorded settings of
the models we ship, give our hand-written [general].

Prints ids, setting names and key names only, never text of the answers.
Exit 0 = no difference, 1 = differences (listed).
"""

import importlib.util
import json
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MADE_UP = REPO / "tests" / "fixtures" / "live_list"
# Models the rules refuse, and differences that stay on purpose, by model and key.
KNOWN_REFUSED = {"async/tts-pro/v1.0", "cassetteai/video-sound-effects-generator", "fal-ai/vibevoice", "fal-ai/vibevoice/7b"}
KNOWN_KEYS = {
    "fal-ai/minimax/voice-design": {"prompt_param"},
    "fal-ai/mmaudio-v2": {"empty_prompt", "prompt_optional", "returns_video"},
    "fal-ai/pixverse/sound-effects": {"prompt_optional", "returns_video", "empty_prompt"},
    "minimax/h3/image-to-video": {"end_image_param"},
}
# No rule can write duration_type: fal's settings do not hold it.
NOT_COMPARED = {"duration_type"}
# What the engine sends when [general] leaves the key out.
ENGINE_DEFAULTS = {"prompt_param": "prompt", "duration_param_name": "duration", "send_prompt": True}

spec = importlib.util.spec_from_file_location("live_list", REPO / "engine_fal" / "live_list.py")
live_list = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live_list)


def read_answers(folder):
    """{kind: [(level, keys)]} per answer, told apart by their keys, and the settings entries."""
    found, entries, other = {}, [], 0
    for path in sorted(Path(folder).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            other += 1
            continue
        if not isinstance(data, dict):
            other += 1
        elif "error" in data:
            error = data["error"] if isinstance(data["error"], dict) else {}
            kind = "refused call" if error.get("type") == "validation_error" else "error answer"
            found.setdefault(kind, []).append({"top": set(data), "error": set(error)})
        elif "ordering" in data and isinstance(data.get("models"), list):
            found.setdefault("list page", []).append({"top": set(data)})
            for entry in data["models"]:
                found.setdefault("list entry", []).append(entry_keys(entry))
        elif isinstance(data.get("models"), list):
            kind = "settings answer" if data["models"] else "answer with no entry"
            found.setdefault(kind, []).append({"top": set(data)})
            for entry in data["models"]:
                entries.append(entry)
                found.setdefault(settings_kind(entry), []).append(entry_keys(entry))
        else:
            other += 1
    return found, entries, other + sum(1 for p in Path(folder).iterdir() if p.suffix != ".json")


def settings_kind(entry):
    if isinstance(entry.get("openapi"), dict) and "error" in entry["openapi"]:
        return "failed expansion"
    if live_list._retired(entry, live_list._now(None)):
        return "retired model"
    return "settings entry"


def entry_keys(entry):
    keys = {"entry": set(entry)}
    if isinstance(entry.get("metadata"), dict):
        keys["metadata"] = set(entry["metadata"])
    if isinstance(entry.get("openapi"), dict):
        keys["openapi"] = set(entry["openapi"])
    return keys


def check_9(recorded, made_up):
    differences = 0
    for kind, items in sorted(made_up.items()):
        if kind not in recorded:
            print(f"check 9: {len(items)} made-up {kind} of a kind not recorded: counted, not compared")
            continue
        for level in sorted({lvl for item in items for lvl in item}):
            seen = [item[level] for item in recorded[kind] if level in item]
            if not seen:
                print(f"check 9: {kind} {level}: not recorded")
                differences += 1
                continue
            union, common = set().union(*seen), set.intersection(*seen)
            ours = [item.get(level, set()) for item in items]
            extra = sorted(set().union(*ours) - union)
            missing = sorted(set().union(*(common - keys for keys in ours)))
            if extra:
                print(f"check 9: {kind} {level}: made-up keys not recorded: {', '.join(extra)}")
            if missing:
                print(f"check 9: {kind} {level}: recorded keys a made-up one lacks: {', '.join(missing)}")
            differences += bool(extra or missing)
    return differences


def shipped():
    models = {}
    for path in sorted((REPO / "engine_fal" / "endpoints").glob("*/*.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        if data.get("platform") == "fal" and data.get("endpoint"):
            models[data["endpoint"]] = data.get("general", {})
    return models


def same(key, ours, rules):
    if key in ("slots", "slot_scalar") and isinstance(ours, list) and isinstance(rules, list):
        return sorted(ours) == sorted(rules)
    return ours == rules


def check_7(entries):
    differences, ours = 0, shipped()
    recorded = {e.get("endpoint_id"): e for e in entries if isinstance(e, dict)}
    for endpoint, general in ours.items():
        if endpoint not in recorded:
            print(f"check 7: {endpoint}: no recording")
            continue
        answer = json.dumps({"models": [recorded[endpoint]]}).encode()
        result = live_list.fetch_settings(endpoint, lambda url: (200, answer))
        if isinstance(result, str):
            kind = settings_kind(recorded[endpoint])
            known = "a known kind" if kind == "retired model" else "the known exception" if endpoint in KNOWN_REFUSED else "an exception"
            print(f"check 7: {endpoint}: refused by the rules, {kind}: {known}")
            differences += known == "an exception"
            continue
        ours_full, rules_full = {**ENGINE_DEFAULTS, **general}, {**ENGINE_DEFAULTS, **result["general"]}
        keys = sorted(k for k in (set(ours_full) | set(rules_full)) - NOT_COMPARED if not same(k, ours_full.get(k), rules_full.get(k)))
        new = [k for k in keys if k not in KNOWN_KEYS.get(endpoint, ())]
        if keys:
            print(f"check 7: {endpoint}: [general] differs in {', '.join(keys)}" + (": the known exception" if not new else ""))
            differences += bool(new)
    for endpoint, entry in sorted(recorded.items()):
        if isinstance(endpoint, str) and live_list.ID_PATTERN.fullmatch(endpoint) and endpoint not in ours:
            print(f"check 7: {endpoint}: recorded, {settings_kind(entry)}, not a model we ship")
    return differences


def main(argv):
    if len(argv) != 2 or not Path(argv[1]).is_dir():
        print("usage: check_live_recordings.py <recordings folder>")
        return 2
    recorded, entries, other = read_answers(argv[1])
    made_up, _, _ = read_answers(MADE_UP)
    print(f"recordings: {', '.join(f'{len(v)} {k}' for k, v in sorted(recorded.items()))}; {other} other files left alone")
    differences = check_9(recorded, made_up) + check_7(entries)
    print(f"{differences} differences")
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
