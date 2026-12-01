"""A profile setting fal cannot take stops run() once, before any fal call."""

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine_fal.datatypes import EngineError, InputFile
from engine_fal.engine import Engine

SCHEMA = {
    "seed": {"type": "integer"},
    "num_images": {"type": "integer", "minimum": 1, "maximum": 4},
    "aspect_ratio": {"type": "string", "enum": ["auto", "1:1", "16:9"]},
}


def _engine(params, concurrency, tmp_path, monkeypatch):
    sent = []
    fake = types.ModuleType("fal_client")

    def subscribe(endpoint, arguments=None, **kw):
        sent.append(arguments)
        raise ValueError("stand-in fal")

    fake.subscribe = subscribe
    monkeypatch.setitem(sys.modules, "fal_client", fake)
    monkeypatch.setenv("FAL_KEY", "test-key-not-real-0000000000")
    profile = {
        "endpoint": "fal-ai/x",
        "media_type": "image",
        "parameters": params,
        "concurrency": concurrency,
        "retry_on_429": 0,
    }
    eng = Engine(profile, tmp_path)
    eng._input_props_cache = dict(SCHEMA)
    return eng, sent


@pytest.mark.parametrize("concurrency", [1, 2])
def test_bad_settings_raise_once_before_any_call(concurrency, tmp_path, monkeypatch):
    eng, sent = _engine(
        {"seed": "abc", "aspect_ratio": "17:3", "num_images": 9, "fps": "x"},
        concurrency,
        tmp_path,
        monkeypatch,
    )
    items = [InputFile(path=Path(f"/tmp/s{i}.md"), prompt="p") for i in range(3)]
    with pytest.raises(EngineError) as exc:
        eng.run(items)
    msg = str(exc.value)
    assert "seed is 'abc'" in msg and "whole number" in msg
    assert "aspect_ratio is '17:3'" in msg
    assert "num_images is 9" in msg and "at most 4" in msg
    assert "fps" not in msg
    assert sent == []


@pytest.mark.parametrize("concurrency", [1, 2])
def test_good_and_blank_settings_still_run(concurrency, tmp_path, monkeypatch):
    eng, sent = _engine(
        {"seed": 0, "num_images": "2", "aspect_ratio": " "},
        concurrency,
        tmp_path,
        monkeypatch,
    )
    items = [InputFile(path=Path(f"/tmp/s{i}.md"), prompt="p") for i in range(3)]
    eng.run(items)
    assert len(sent) == 3
