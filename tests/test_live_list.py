"""fal's live list and one model's settings, from made-up answers only."""

import copy
import datetime as dt
import http.client
import importlib.util
import json
import shutil
import subprocess
import sys
import urllib.parse
from pathlib import Path

import pytest

from engine_fal import live_list as L

FIXTURES = Path(__file__).parent / "fixtures" / "live_list"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_live_recordings.py"
NOW = dt.datetime(2026, 12, 24, 12, 0, tzinfo=dt.timezone.utc)


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text())


class Getter:
    def __init__(self, *answers):
        self.answers, self.urls = list(answers), []

    def __call__(self, url):
        self.urls.append(url)
        status, body = self.answers.pop(0)
        return status, body if isinstance(body, bytes) else json.dumps(body).encode()

    def query(self, i):
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.urls[i]).query)


def settings(name, endpoint, status=200, body=None):
    get = Getter((status, load(name) if body is None else body))
    return L.fetch_settings(endpoint, get, now=NOW), get


def test_plain_data():
    assert L.MODELS_URL == "https://api.fal.ai/v1/models"
    assert L.MIN_INTERVAL_SECONDS == 3600 and L.MAX_LIST_REQUESTS == 10
    assert L.TEST_MODEL == "fal-ai/flux/schnell"
    assert len(L.KIND_TABLE) == 11 and set(L.KIND_TABLE.values()) == {"IMG", "VID", "AUD"}


def test_list_follows_the_cursor_and_keeps_only_offered_models():
    get = Getter((200, load("list_page_first")), (200, load("list_page_last")))
    rows = L.fetch_list(get, now=NOW)
    assert {r["endpoint"]: r["category"] for r in rows} == {
        "madeup-ai/still-maker": "IMG", "madeup-ai/picture-mixer": "IMG",
        "madeup-ai/frame-mover": "VID", "madeup-ai/voice-box": "AUD"}
    assert get.query(0)["limit"] == ["500"] and get.query(0)["sort"] == ["recent"]
    assert get.query(1)["cursor"] == ["Mg"]
    mixer = next(r for r in rows if r["endpoint"] == "madeup-ai/picture-mixer")
    assert mixer["label"] == "Picture bMixer/b second line" and mixer["platform"] == "fal"


def test_list_stops_at_a_null_cursor_even_with_has_more():
    page = load("list_page_first")
    page["next_cursor"] = None
    get = Getter((200, page))
    assert len(L.fetch_list(get, now=NOW)) == 3 and len(get.urls) == 1


def test_list_that_never_ends_stops_after_ten_requests():
    get = Getter(*[(200, load("list_page_first"))] * 20)
    with pytest.raises(L.LiveListError):
        L.fetch_list(get, now=NOW)
    assert len(get.urls) == 10


@pytest.mark.parametrize("answers", [
    [(200, b"{half")],
    [(200, load("list_page_first")), (400, load("refused_call"))],
    [(404, load("not_found"))],
])
def test_broken_half_or_refused_list_raises(answers):
    with pytest.raises(L.LiveListError):
        L.fetch_list(Getter(*answers), now=NOW)


def test_429_raises_with_its_status():
    for read in (lambda g: L.fetch_list(g, now=NOW), lambda g: L.fetch_settings("madeup-ai/clip-maker", g, now=NOW)):
        with pytest.raises(L.LiveListError) as caught:
            read(Getter((429, load("rate_limited"))))
        assert caught.value.status == 429


def test_settings_of_a_video_model_whose_document_names_another_id():
    result, get = settings("settings_video", "madeup-ai/clip-maker")
    assert get.query(0) == {"endpoint_id": ["madeup-ai/clip-maker"], "expand": ["openapi-3.0"]}
    assert result["general"] == {"prompt_param": "prompt", "image_url_param": "image_url",
                                 "slots": ["end_image_url"], "slot_scalar": ["end_image_url"],
                                 "duration_param_name": "duration"}
    p = result["params"]
    assert set(p) == {"duration", "num_frames", "guidance_scale", "aspect_ratio", "enable_safety_checker", "seed"}
    assert p["num_frames"] == {"label": "Frames", "type": "integer", "default": 64, "min": 16, "max": 128, "optional": True}
    assert [o["value"] for o in p["aspect_ratio"]["options"]] == ["16:9", "9:16", "1:1"]
    assert p["enable_safety_checker"]["default"] is True


S = {"type": "string"}
SN = {"anyOf": [{"type": "string"}, {"type": "null"}]}
LS = {"type": "array", "items": {"type": "string"}}
FILE = {"$ref": "#/components/schemas/File"}


def made_up(category, props, required=(), output=None, order=None):
    body = {"models": [{"endpoint_id": "madeup-ai/x", "metadata": {"category": category}, "openapi": {
        "paths": {
            "/madeup-ai/x": {"post": {"requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/In"}}}}}},
            "/madeup-ai/x/requests/{request_id}/status": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/QueueStatus"}}}}}}},
            "/madeup-ai/x/requests/{request_id}": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Out"}}}}}}}},
        "components": {"schemas": {
            "In": {"type": "object", "properties": props, "required": list(required), "x-fal-order-properties": order or list(props)},
            "QueueStatus": {"type": "object", "properties": {"status": S, "request_id": S}},
            "Out": {"type": "object", "properties": output or {"video": FILE}},
            "File": {"type": "object", "properties": {"url": S}}}}}}]}
    return L.fetch_settings("madeup-ai/x", Getter((200, body)), now=NOW)["general"]


@pytest.mark.parametrize("category, props, required, order, want", [
    ("text-to-speech", {"prompt": S, "text": SN}, ["text"], None, {"prompt_param": "text"}),
    ("text-to-image", {"text": S, "prompt": S}, ["prompt"], None, {"prompt_param": "prompt"}),
    ("text-to-image", {"style_prompt": SN, "scene_prompt": S}, ["scene_prompt"], None, {"prompt_param": "scene_prompt"}),
    ("text-to-image", {"style_prompt": SN, "scene_prompt": SN}, [], ["scene_prompt", "style_prompt"], {"prompt_param": "scene_prompt", "prompt_optional": True}),
    ("text-to-image", {"style_prompt": SN, "scene_prompt": SN}, [], ["scene_prompt"], {"prompt_param": "style_prompt", "prompt_optional": True}),
    ("text-to-speech", {"style_prompt": SN, "script": S}, ["script"], None, {"prompt_param": "script"}),
    ("text-to-audio", {"title": S, "lyrics": S}, ["title", "lyrics"], None, {"send_prompt": False, "prompt_optional": True}),
    ("audio-to-audio", {"audio_url": S, "voice": S}, ["audio_url", "voice"], None,
     {"send_prompt": False, "prompt_optional": True, "image_url_param": "audio_url"}),
    ("text-to-image", {"mode_prompt": {"type": "string", "enum": ["a"]}, "negative_prompt": S}, [], None, {"send_prompt": False, "prompt_optional": True}),
    ("text-to-image", {"prompt": S}, [], None, {"prompt_param": "prompt"}),
    ("text-to-image", {"prompt": SN}, [], None, {"prompt_param": "prompt", "prompt_optional": True}),
])
def test_the_words_go_where_the_rules_say(category, props, required, order, want):
    assert made_up(category, props, required, order=order) == want


@pytest.mark.parametrize("category, props, required, want", [
    ("text-to-speech", {"text": S, "voice_sample_url": SN}, ["text"],
     {"prompt_param": "text", "slots": ["voice_sample_url"], "slot_scalar": ["voice_sample_url"]}),
    ("image-to-video", {"prompt": S, "target_audio_url": S, "image_url": S, "reference_image_urls": LS}, ["prompt", "target_audio_url", "image_url"],
     {"prompt_param": "prompt", "image_url_param": "image_url", "slots": ["target_audio_url", "reference_image_urls"], "slot_scalar": ["target_audio_url"]}),
    ("speech-to-speech", {"reference_image_url": S, "source_audio_url": SN}, [],
     {"send_prompt": False, "prompt_optional": True, "image_url_param": "source_audio_url", "slots": ["reference_image_url"], "slot_scalar": ["reference_image_url"]}),
    ("audio-to-video", {"prompt": S, "audio_url": S, "image_url": SN}, ["prompt", "audio_url"],
     {"prompt_param": "prompt", "image_url_param": "image_url", "slots": ["audio_url"], "slot_scalar": ["audio_url"]}),
    ("image-to-image", {"prompt": S, "image_urls": LS}, ["prompt", "image_urls"], {"prompt_param": "prompt", "image_url_param": "image_urls"}),
])
def test_the_references_go_where_the_rules_say(category, props, required, want):
    assert made_up(category, props, required) == want


@pytest.mark.parametrize("output, want", [
    ({"videos": {"type": "array", "items": FILE}}, True),
    ({"video": {"type": "array", "items": FILE}}, True),
    ({"video": FILE}, None),
])
def test_a_result_with_several_videos_is_marked(output, want):
    assert made_up("text-to-video", {"prompt": S}, ["prompt"], output).get("returns_video") is want


def test_settings_of_a_speech_model_take_text_as_the_words():
    result, _ = settings("settings_speech", "madeup-ai/voice-box")
    assert result["general"] == {"prompt_param": "text"}
    assert result["params"]["speed"]["min"] == 0.5


@pytest.mark.parametrize("name, endpoint, named", [
    ("settings_retired", "madeup-ai/faded-voice", "madeup-ai/voice-box"),
    ("settings_deprecated_no_date", "madeup-ai/old-painter", None),
    ("settings_several", "madeup-ai/old-painter", None),
    ("settings_active_past", "madeup-ai/ended-clip", None),
    ("settings_no_entry", "madeup-ai/clip-maker", None),
    ("settings_openapi_error", "madeup-ai/broken-doc", None),
    ("settings_unmappable", "madeup-ai/shaper", None),
    ("settings_video", "madeup-ai/someone-else", None),
])
def test_refusals_are_one_sentence(name, endpoint, named):
    result, _ = settings(name, endpoint)
    assert isinstance(result, str) and "\n" not in result and "made-up words" not in result
    assert (named in result) if named else ("voice-box" not in result)


def test_a_404_is_refused():
    result, _ = settings("not_found", "madeup-ai/clip-maker", status=404)
    assert isinstance(result, str)


def test_a_replacement_that_fails_the_pattern_is_not_named():
    body = load("settings_retired")
    body["models"][0]["replacement"] = "https://evil.example/x"
    result, _ = settings("settings_retired", "madeup-ai/faded-voice", body=body)
    assert isinstance(result, str) and "evil" not in result


@pytest.mark.parametrize("name", ["settings_active_future", "settings_active_unreadable"])
def test_active_with_a_date_to_come_or_unreadable_gets_settings(name):
    result, _ = settings(name, "madeup-ai/frame-mover")
    assert result["general"]["image_url_param"] == "image_url"


@pytest.mark.parametrize("endpoint", ["../../etc/passwd", "https://evil.example/x", "madeup-ai/x?y=z"])
def test_an_id_that_fails_the_pattern_asks_nothing(endpoint):
    get = Getter()
    assert isinstance(L.fetch_settings(endpoint, get, now=NOW), str) and get.urls == []


def test_every_request_goes_to_the_one_address():
    get = Getter((200, load("list_page_first")), (200, load("list_page_last")), (200, load("settings_video")))
    L.fetch_list(get, now=NOW)
    L.fetch_settings("madeup-ai/clip-maker", get, now=NOW)
    assert {u.split("?")[0] for u in get.urls} == {L.MODELS_URL}


def run_script(folder):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), str(folder)], capture_output=True, text=True, timeout=60)


def test_recordings_script_finds_no_difference_against_our_own_answers(tmp_path):
    shutil.copytree(FIXTURES, tmp_path / "rec")
    (tmp_path / "rec" / "log.tsv").write_text("when\tstatus\n")
    out = run_script(tmp_path / "rec")
    assert out.returncode == 0, out.stdout
    assert "fal-ai/recraft-v3: no recording" in out.stdout


def test_recordings_script_names_keys_and_the_known_exception(tmp_path):
    rec = tmp_path / "rec"
    rec.mkdir()
    for name in ("list_page_first", "list_page_last", "refused_call"):
        shutil.copy(FIXTURES / f"{name}.json", rec)
    several = load("settings_several")
    recraft = copy.deepcopy(several["models"][1])
    recraft["endpoint_id"] = "fal-ai/recraft-v3"
    several["models"].append(recraft)
    for entry in several["models"]:
        entry["metadata"]["zz_new_key"] = "Words only the provider would write."
    (rec / "settings_several.json").write_text(json.dumps(several))
    out = run_script(rec)
    assert out.returncode == 1
    assert "zz_new_key" in out.stdout
    assert "fal-ai/recraft-v3: refused by the rules, retired model: a known kind" in out.stdout
    assert "Words only" not in out.stdout


def test_recordings_script_counts_a_left_out_default_as_the_same(tmp_path):
    rec = tmp_path / "rec"
    rec.mkdir()
    several = load("settings_several")
    several["models"][0]["endpoint_id"] = "fal-ai/flux/schnell"
    (rec / "settings_several.json").write_text(json.dumps(several))
    out = run_script(rec)
    assert "fal-ai/flux/schnell:" not in out.stdout, out.stdout


@pytest.mark.parametrize("error", [http.client.IncompleteRead(b"{", 9), ValueError("made up"), RuntimeError("made up")])
def test_any_error_of_the_web_read_raises_live_list_error(error):
    def get(url):
        raise error
    with pytest.raises(L.LiveListError):
        L.fetch_list(get, now=NOW)
    with pytest.raises(L.LiveListError):
        L.fetch_settings("madeup-ai/x", get, now=NOW)


@pytest.mark.parametrize("odd", [{"category": ["text-to-image"]}, {"category": {"a": 1}}])
def test_a_list_entry_of_an_odd_shape_is_left_out(odd):
    body = {"models": [{"endpoint_id": "madeup-ai/odd", "metadata": odd},
                       {"endpoint_id": "madeup-ai/good", "metadata": {"category": "text-to-image"}}]}
    assert [r["id"] for r in L.fetch_list(Getter((200, body)), now=NOW)] == ["madeup-ai/good"]


@pytest.mark.parametrize("answers", [
    [(200, {"models": []})],
    [(200, {"models": [{"endpoint_id": "madeup-ai/words", "metadata": {"category": "text-to-text"}}], "has_more": True, "next_cursor": "c"}),
     (200, {"models": []})],
])
def test_a_list_with_nothing_kept_raises(answers):
    with pytest.raises(L.LiveListError):
        L.fetch_list(Getter(*answers), now=NOW)


def in_doc(props, required):
    return {"paths": {"/madeup-ai/x": {"post": {"requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/In"}}}}}}},
            "components": {"schemas": {"In": {"type": "object", "properties": props, "required": required}}}}


@pytest.mark.parametrize("doc", [
    {"paths": [1, 2]},
    {"paths": {"/madeup-ai/x": {"post": {"requestBody": "x"}}}},
    in_doc({"prompt": S, "size": {"type": "string", "enum": 5}}, ["prompt"]),
    in_doc({"prompt": S}, 7),
    in_doc({"prompt": S, "size": {"type": "string", "enum": "abc"}}, ["prompt"]),
    in_doc({"prompt": S, "size": {"type": "string", "enum": {"a": 1}}}, ["prompt"]),
    in_doc({"prompt": S}, "prompt"),
    in_doc({"prompt": S}, {"prompt": 1}),
])
def test_a_settings_document_of_an_odd_shape_gives_no_settings(doc):
    body = {"models": [{"endpoint_id": "madeup-ai/x", "metadata": {"category": "text-to-image"}, "openapi": doc}]}
    assert L.fetch_settings("madeup-ai/x", Getter((200, body)), now=NOW) == "fal gave no settings for madeup-ai/x."


def test_a_setting_keeps_its_description_cleaned():
    props = {"prompt": S,
             "steps": {"type": "integer", "title": "Steps", "description": "How\nmany [steps]\x07 to  take."},
             "seed": {"type": "integer", "title": "Seed"},
             "blank": {"type": "integer", "description": " \n "},
             "long": {"type": "string", "description": "Word " * 100}}
    body = {"models": [{"endpoint_id": "madeup-ai/x", "metadata": {"category": "text-to-image"}, "openapi": in_doc(props, ["prompt"])}]}
    p = L.fetch_settings("madeup-ai/x", Getter((200, body)), now=NOW)["params"]
    assert p["steps"] == {"label": "Steps", "type": "integer", "description": "How many steps to take.", "optional": True}
    assert "description" not in p["seed"] and "description" not in p["blank"]
    assert p["long"]["description"] == ("Word " * 100)[:L.MAX_TEXT]


def check_7_output(monkeypatch, capsys, ours, recorded):
    spec = importlib.util.spec_from_file_location("check_live_recordings", SCRIPT)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "shipped", lambda: ours)
    entries = []
    for endpoint, props in recorded.items():
        body = {"models": [{"endpoint_id": endpoint, "metadata": {"category": "text-to-audio"}, "openapi": {
            "paths": {
                f"/{endpoint}": {"post": {"requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/In"}}}}}},
                f"/{endpoint}/requests/{{request_id}}": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Out"}}}}}}}},
            "components": {"schemas": {
                "In": {"type": "object", "properties": props, "required": [], "x-fal-order-properties": list(props)},
                "Out": {"type": "object", "properties": {"audio": FILE}},
                "File": {"type": "object", "properties": {"url": S}}}}}}]}
        entries.append(body["models"][0])
    count = script.check_7(entries)
    return count, capsys.readouterr().out


def test_check_7_leaves_duration_type_out_and_knows_lines_by_model_and_key(monkeypatch, capsys):
    ours = {
        "madeup-ai/plain": {"prompt_optional": True, "duration_type": "seconds"},
        "fal-ai/mmaudio-v2": {"empty_prompt": "", "prompt_optional": False, "returns_video": True},
    }
    count, out = check_7_output(monkeypatch, capsys, ours, {"madeup-ai/plain": {"prompt": SN}, "fal-ai/mmaudio-v2": {"prompt": SN}})
    assert count == 0, out
    assert "duration_type" not in out


def test_check_7_still_counts_another_key_on_a_known_model_and_a_missing_key_elsewhere(monkeypatch, capsys):
    ours = {
        "madeup-ai/plain": {},
        "fal-ai/mmaudio-v2": {"send_prompt": False},
    }
    count, out = check_7_output(monkeypatch, capsys, ours, {"madeup-ai/plain": {"prompt": SN}, "fal-ai/mmaudio-v2": {"prompt": SN}})
    assert count == 2, out
    assert "madeup-ai/plain: [general] differs in prompt_optional" in out
    assert "send_prompt" in out


def odd_detail(props, **schema):
    body = {"models": [{"endpoint_id": "madeup-ai/x", "metadata": {"category": "text-to-image"}, "openapi": {
        "paths": {"/madeup-ai/x": {"post": {"requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/In"}}}}}}},
        "components": {"schemas": {"In": {"type": "object", "properties": props, **schema}}}}}]}
    return L.fetch_settings("madeup-ai/x", Getter((200, body)), now=NOW)


@pytest.mark.parametrize("listed", [["prompt", ["steps"], "seed"], ["prompt", {"x": 1}, "seed"]])
def test_an_order_list_that_holds_no_name_falls_back_to_properties(listed):
    result = odd_detail({"prompt": S, "steps": {"type": "integer"}, "seed": {"type": "integer"}},
                        required=["prompt"], **{"x-fal-order-properties": listed})
    assert list(result["params"]) == ["steps", "seed"]


def test_enum_null_and_required_null_count_as_none():
    result = odd_detail({"prompt": S, "size": {"type": "string", "enum": None}}, required=None)
    assert result["params"]["size"]["type"] == "text"
    assert "options" not in result["params"]["size"]


def test_an_option_whose_value_is_zero_is_labelled_0():
    result = odd_detail({"prompt": S, "shift": {"type": "integer", "enum": [0, 1]}}, required=["prompt"])
    assert result["params"]["shift"]["options"] == [{"value": 0, "label": "0"}, {"value": 1, "label": "1"}]
