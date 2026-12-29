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
MAIN_MEDIA_ORDER = ("image_url", "image_urls", "video_url", "audio_url")
SIMPLE_TYPES = ("integer", "number", "boolean", "string")


class LiveListError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def clean(text):
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", "" if text is None else str(text)).replace("[", "").replace("]", "")
    return " ".join(text.split())[:MAX_TEXT]


def _read(get, query):
    url = MODELS_URL + "?" + urllib.parse.urlencode(query)
    try:
        status, body = get(url)
    except Exception as exc:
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
            kind = KIND_TABLE.get(meta.get("category")) if isinstance(meta.get("category"), str) else None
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
            if not rows:
                raise LiveListError("fal listed no image, video or audio model.")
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
            return {**{k: node[k] for k in ("default", "title", "description") if k in node}, **shape}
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
    if shape.get("enum") is not None and not isinstance(shape["enum"], list):
        raise TypeError("enum is not a list")
    if kind in ("integer", "number", "string") and shape.get("enum"):
        param["type"] = "select"
        param["options"] = [{"value": v, "label": clean(v)} for v in shape["enum"]]
    if shape.get("default") is not None and not isinstance(shape.get("default"), (dict, list)):
        param["default"] = shape["default"]
    for ours, theirs in (("min", "minimum"), ("max", "maximum")):
        if theirs in shape:
            param[ours] = shape[theirs]
    if clean(shape.get("description")):
        param["description"] = clean(shape.get("description"))
    if not required:
        param["optional"] = True
    return param


def _output_schema(doc):
    for path, operations in (doc.get("paths") or {}).items():
        if path.endswith("/status"):
            continue
        get = operations.get("get") if isinstance(operations, dict) else None
        if not isinstance(get, dict):
            continue
        for content in (((get.get("responses") or {}).get("200") or {}).get("content") or {}).values():
            schema = _lookup(((content or {}).get("schema") or {}).get("$ref"), doc)
            if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
                return schema
    return None


def _fal_order(schema):
    listed = schema.get("x-fal-order-properties")
    props = schema["properties"]
    if (isinstance(listed, list) and all(isinstance(k, str) for k in listed)
            and len(listed) == len(props) and set(listed) == set(props)):
        return listed
    return list(props)


def _nullable(node):
    return any(isinstance(b, dict) and b.get("type") == "null" for b in node.get("anyOf") or [])


def _words_input(props, order, required, category, doc, media):
    """Which input gets the user's words, or None."""
    def text(key):
        return _resolve(props.get(key), doc).get("type") == "string"

    def free(key):
        return key in props and text(key) and not _resolve(props[key], doc).get("enum") and NAME_PATTERN.fullmatch(str(key))

    def prompt_like(key):
        return key.endswith("_prompt") and not key.startswith("negative") and free(key)

    names = ("text", "prompt") if category == "text-to-speech" else ("prompt", "text")
    found = next((k for k in names if text(k)), None)
    found = found or next((k for k in order if k in required and prompt_like(k)), None)
    if found is None and str(category).startswith("text-to-"):
        plain = [k for k in order if k in required and free(k) and k not in media]
        found = plain[0] if len(plain) == 1 else None
    return found or next((k for k in order if prompt_like(k)), None)


def _main_media(media, required, category):
    kind = str(category).split("-to-")[0] if "-to-" in str(category) else None
    kind = {"speech": "audio", "text": None}.get(kind, kind)

    def fit(among):
        found = next((k for k in (f"{kind}_url", f"{kind}_urls") if k in among), None) if kind else None
        return found or next((k for k in among if kind and kind in k), None)

    if category == "audio-to-video":
        picture = next((k for k in ("image_url", "image_urls") if k in media), None) or next((k for k in media if "image" in k), None)
        if picture:
            return picture
    needed = [k for k in media if k in required]
    if needed:
        return fit(needed) or next((k for k in MAIN_MEDIA_ORDER if k in needed), needed[0])
    return fit(media) or next((k for k in ("image_url", "image_urls") if k in media), None)


def _settings(doc, category):
    """(params, general) by the rules, or the name of a required input no rule maps."""
    schema = _input_schema(doc)
    if schema is None:
        return None, ""
    if schema.get("required") is not None and not isinstance(schema["required"], list):
        raise TypeError("required is not a list")
    required = set(schema.get("required") or [])
    props = schema["properties"]
    order = _fal_order(schema)
    media = [k for k in order if NAME_PATTERN.fullmatch(str(k)) and _is_media(k, _resolve(props[k], doc))]
    prompt = _words_input(props, order, required, category, doc, media)
    params, general = {}, {}
    for key in order:
        shape = _resolve(props[key], doc)
        if not NAME_PATTERN.fullmatch(str(key)):
            if key in required:
                return None, clean(key)
            continue
        if key == prompt or key in media:
            continue
        if shape.get("type") in SIMPLE_TYPES:
            params[key] = _param(key, shape, key in required)
        elif key in required:
            return None, key
    if prompt is None:
        general.update(send_prompt=False, prompt_optional=True)
    else:
        general["prompt_param"] = prompt
        if prompt not in required and _nullable(props[prompt]):
            general["prompt_optional"] = True
    main = _main_media(media, required, category)
    if main:
        general["image_url_param"] = main
    slots = [k for k in media if k != main]
    if slots:
        general["slots"] = slots
        scalar = [k for k in slots if _resolve(props[k], doc).get("type") == "string"]
        if scalar:
            general["slot_scalar"] = scalar
    output = _output_schema(doc)
    if output and ("videos" in output["properties"] or _resolve(output["properties"].get("video"), doc).get("type") == "array"):
        general["returns_video"] = True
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
    meta = entry.get("metadata") if isinstance(entry.get("metadata"), dict) else {}
    try:
        found, unmapped = _settings(doc, meta.get("category"))
    except (AttributeError, TypeError):
        found, unmapped = None, None
    if found is None:
        if unmapped:
            return f"{endpoint} needs the input {unmapped}, which this engine cannot fill in."
        return f"fal gave no settings for {endpoint}."
    return {"params": found[0], "general": found[1]}
