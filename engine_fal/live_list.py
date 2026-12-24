"""Read fal's model list and one model's settings from fal's models API.

Standard library only: the Transceiver loads this file by path, as it does
metadata.py. The caller hands in the web read, get(url) -> (status, bytes).
No key is ever sent.
"""

import datetime as dt
import json
import re
import urllib.parse

MODELS_URL = "https://api.fal.ai/v1/models"
MIN_INTERVAL_SECONDS = 3600
MAX_LIST_REQUESTS = 10
TEST_MODEL = "fal-ai/flux/schnell"
PAGE_LIMIT = 500
KIND_TABLE = {
    "text-to-image": "IMG",
    "image-to-image": "IMG",
    "text-to-video": "VID",
    "image-to-video": "VID",
    "video-to-video": "VID",
    "audio-to-video": "VID",
    "text-to-audio": "AUD",
    "text-to-speech": "AUD",
    "audio-to-audio": "AUD",
    "video-to-audio": "AUD",
    "speech-to-speech": "AUD",
}
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)+")
NAME_PATTERN = re.compile(r"[A-Za-z0-9_]+")
MAX_TEXT = 300
PROMPT_KEYS = ("prompt", "text")
MAIN_MEDIA_ORDER = ("image_url", "image_urls", "video_url", "audio_url")
SIMPLE_TYPES = ("integer", "number", "boolean", "string")


class LiveListError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def clean(text):
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).replace("[", "").replace("]", "")
    return " ".join(text.split())[:MAX_TEXT]


def _read(get, query):
    url = MODELS_URL + "?" + urllib.parse.urlencode(query)
    try:
        status, body = get(url)
    except OSError as exc:
        raise LiveListError(f"fal could not be reached ({type(exc).__name__}).") from exc
    if status == 404:
        return None
    if status != 200:
        raise LiveListError(f"fal answered {status}.", status)
    try:
        data = json.loads(body)
    except (TypeError, ValueError) as exc:
        raise LiveListError("fal's answer is not JSON.", status) from exc
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        raise LiveListError("fal's answer has no model list.", status)
    return data


def _ended_at(entry):
    try:
        when = dt.datetime.fromisoformat(str(entry.get("retires_at")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def _retired(entry, now):
    meta = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
    ended = _ended_at(entry)
    return meta.get("status") == "deprecated" or (ended is not None and ended <= now)


def _now(now):
    return now or dt.datetime.now(dt.timezone.utc)


def fetch_list(get, now=None):
    """Every image, video and audio model fal lists, as short entries in our form."""
    now = _now(now)
    rows, seen = [], set()
    query = {"limit": PAGE_LIMIT, "sort": "recent"}
    for _ in range(MAX_LIST_REQUESTS):
        page = _read(get, query)
        if page is None:
            raise LiveListError("fal answered 404.", 404)
        for entry in page["models"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("metadata"), dict):
                continue
            endpoint, meta = entry.get("endpoint_id"), entry["metadata"]
            kind = KIND_TABLE.get(meta.get("category"))
            if not kind or not isinstance(endpoint, str) or not ID_PATTERN.fullmatch(endpoint):
                continue
            if endpoint in seen or _retired(entry, now):
                continue
            seen.add(endpoint)
            rows.append({
                "id": endpoint,
                "label": clean(meta.get("display_name")) or endpoint,
                "category": kind,
                "platform": "fal",
                "endpoint": endpoint,
                "description": clean(meta.get("description")),
            })
        cursor = page.get("next_cursor")
        if page.get("has_more") is not True or not cursor:
            return rows
        query = {"limit": PAGE_LIMIT, "sort": "recent", "cursor": cursor}
    raise LiveListError(f"fal's list did not end within {MAX_LIST_REQUESTS} requests.")


def _lookup(ref, doc):
    target = doc if isinstance(ref, str) and ref.startswith("#/") else None
    for part in ref[2:].split("/") if target else ():
        target = target.get(part) if isinstance(target, dict) else None
    return target


def _resolve(node, doc, depth=0):
    """Follow $ref and anyOf to the one simple shape a setting can be shown as."""
    if not isinstance(node, dict) or depth > 10:
        return {}
    if "$ref" in node:
        return _resolve(_lookup(node["$ref"], doc), doc, depth + 1)
    if node.get("type") in SIMPLE_TYPES or node.get("type") == "array":
        return node
    for branch in node.get("anyOf") or []:
        shape = _resolve(branch, doc, depth + 1)
        if shape.get("type") in SIMPLE_TYPES or shape.get("type") == "array":
            return {**{k: node[k] for k in ("default", "title") if k in node}, **shape}
    return {}


def _is_media(key, shape):
    if not key.endswith(("_url", "_urls")):
        return False
    if shape.get("type") == "array":
        return (shape.get("items") or {}).get("type") == "string"
    return shape.get("type") == "string"


def _input_schema(doc):
    for operations in (doc.get("paths") or {}).values():
        post = operations.get("post") if isinstance(operations, dict) else None
        if not isinstance(post, dict):
            continue
        for content in ((post.get("requestBody") or {}).get("content") or {}).values():
            schema = _lookup(((content or {}).get("schema") or {}).get("$ref"), doc)
            if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
                return schema
    return None


def _param(key, shape, required):
    kind = shape.get("type")
    param = {"label": clean(shape.get("title")) or key, "type": {"integer": "integer", "number": "number", "boolean": "boolean"}.get(kind, "text")}
    if kind in ("integer", "number", "string") and shape.get("enum"):
        param["type"] = "select"
        param["options"] = [{"value": v, "label": clean(v)} for v in shape["enum"]]
    if shape.get("default") is not None and not isinstance(shape.get("default"), (dict, list)):
        param["default"] = shape["default"]
    for ours, theirs in (("min", "minimum"), ("max", "maximum")):
        if theirs in shape:
            param[ours] = shape[theirs]
    if not required:
        param["optional"] = True
    return param


def _settings(doc):
    """(params, general) by the rules, or the name of a required input no rule maps."""
    schema = _input_schema(doc)
    if schema is None:
        return None, ""
    required = set(schema.get("required") or [])
    props = schema["properties"]
    prompt = next((k for k in PROMPT_KEYS if _resolve(props.get(k), doc).get("type") == "string"), None)
    params, media, general = {}, [], {}
    for key, node in props.items():
        shape = _resolve(node, doc)
        if not NAME_PATTERN.fullmatch(str(key)):
            if key in required:
                return None, clean(key)
            continue
        if key == prompt:
            continue
        if _is_media(key, shape):
            media.append(key)
        elif shape.get("type") in SIMPLE_TYPES:
            params[key] = _param(key, shape, key in required)
        elif key in required:
            return None, key
    if prompt is None:
        general.update(send_prompt=False, prompt_optional=True)
    else:
        general["prompt_param"] = prompt
        if prompt not in required:
            general["prompt_optional"] = True
    if media:
        main = next((k for k in media if k in required), None) or next((k for k in MAIN_MEDIA_ORDER if k in media), media[0])
        general["image_url_param"] = main
        if len(media) > 1:
            general["slots"] = [k for k in media if k != main]
    if "duration" in params:
        general["duration_param_name"] = "duration"
    return (params, general), None


def fetch_settings(endpoint, get, now=None):
    """{"params", "general"} for one model, or one sentence saying why it cannot be used."""
    if not isinstance(endpoint, str) or not ID_PATTERN.fullmatch(endpoint):
        return "That is not a fal model id, so fal was not asked."
    answer = _read(get, {"endpoint_id": endpoint, "expand": "openapi-3.0"})
    entry = next((e for e in (answer or {}).get("models", []) if isinstance(e, dict) and e.get("endpoint_id") == endpoint), None)
    if entry is None:
        return f"fal does not know the model {endpoint}."
    if _retired(entry, _now(now)):
        replacement = entry.get("replacement")
        if isinstance(replacement, str) and ID_PATTERN.fullmatch(replacement):
            return f"fal has retired the model {endpoint}; it names {replacement} in its place."
        return f"fal has retired the model {endpoint}."
    doc = entry.get("openapi")
    if not isinstance(doc, dict) or "error" in doc:
        return f"fal could not give the settings of {endpoint}."
    found, unmapped = _settings(doc)
    if found is None:
        if unmapped:
            return f"{endpoint} needs the input {unmapped}, which Helmer cannot fill in."
        return f"fal gave no settings for {endpoint}."
    return {"params": found[0], "general": found[1]}
