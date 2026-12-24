"""fal text-to-speech models (offline)."""

import os
import tomllib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from engine_fal import Engine, InputFile

AUD = Path(__file__).resolve().parent.parent / "engine_fal/endpoints/AUD-Models"
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 24
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb" + b"\x00" * 16


def run(tmp_path, profile, reply, concurrency=1, words="Hello there.", clips=(), props=None):
    fc = MagicMock()
    fc.subscribe.return_value = reply
    fc.submit.return_value.get.return_value = reply
    profile = {"media_type": "audio", "concurrency": concurrency, **profile}
    item = InputFile(path=Path("/tmp/line.md"), prompt=words, reference_urls=list(clips))
    with patch.dict(os.environ, {"FAL_KEY": "test_key_0123456789abcdef"}), patch.dict(
        "sys.modules", {"fal_client": fc}
    ), patch.object(Engine, "_fetch_input_props", return_value=props or {}):
        engine = Engine(profile, tmp_path / "out")
        results = engine.run([item])
    return results, fc, sorted((tmp_path / "out").glob("*.*"))


def test_toml_category_and_words_field():
    d = tomllib.loads((AUD / "fal-ai-minimax-voice-design.toml").read_text())
    assert (d["category"], d["platform"]) == ("AUD", "fal")
    assert d["general"]["prompt_param"] == "preview_text"


def test_words_go_to_prompt_param_and_fixed_input_is_sent(tmp_path):
    reply = {"audio": {"url": (tmp_path / "a.wav").as_uri(), "content_type": "audio/wav"}}
    (tmp_path / "a.wav").write_bytes(WAV)
    profile = {"endpoint": "x/y", "prompt_param": "transcript", "fixed_input": {"voice": {"name": "Jennie"}}}
    _, fc, _ = run(tmp_path, profile, reply)
    sent = fc.subscribe.call_args.kwargs["arguments"]
    assert sent == {"transcript": "Hello there.", "voice": {"name": "Jennie"}}


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize(
    "name,data,content_type,ext",
    [("a.wav", WAV, "audio/wav", ".wav"), ("a.mp3", MP3, "audio/mpeg", ".mp3"),
     ("a", MP3, "audio/mpeg", ".mp3"), ("b", WAV, "", ".wav")],
)
def test_speech_is_saved_with_fals_bytes_and_ending(tmp_path, concurrency, name, data, content_type, ext):
    (tmp_path / name).write_bytes(data)
    reply = {
        "audio": {"url": (tmp_path / name).as_uri(), "content_type": content_type},
        "timestamps": [{"text": "Hello"}],
        "duration_ms": 900,
    }
    results, _, files = run(tmp_path, {"endpoint": "x/y"}, reply, concurrency)
    assert [r.status for r in results] == ["ok"]
    assert [f.suffix for f in files] == [ext]
    assert files[0].read_bytes() == data


MUSIC = [p for p in AUD.glob("*.toml") if tomllib.loads(p.read_text()).get("description", "").find("makes music") > 0]


def test_music_tomls_are_aud_and_ace_step_words_go_to_tags():
    assert len(MUSIC) == 28
    for p in MUSIC:
        d = tomllib.loads(p.read_text())
        assert (d["category"], d["platform"]) == ("AUD", "fal")
    ace = tomllib.loads((AUD / "fal-ai-ace-step.toml").read_text())
    assert ace["general"]["prompt_param"] == "tags"


M4A = b"\x00\x00\x00\x20ftypM4A \x00\x00\x02\x00M4A isomiso2"


def test_cassetteai_audio_file_is_saved(tmp_path):
    (tmp_path / "a.wav").write_bytes(WAV)
    reply = {"audio_file": {"url": (tmp_path / "a.wav").as_uri(), "content_type": "audio/wav"}}
    results, _, files = run(tmp_path, {"endpoint": "cassetteai/music-generator"}, reply)
    assert [f.read_bytes() for f in files] == [WAV]


def test_sonilo_saves_every_take_once_as_m4a(tmp_path):
    takes = []
    for n in (1, 2):
        (tmp_path / f"t{n}").write_bytes(M4A + bytes([n]))
        takes.append({"url": (tmp_path / f"t{n}").as_uri(), "content_type": "audio/mp4"})
    reply = {"audio": takes[0], "audios": takes}
    _, _, files = run(tmp_path, {"endpoint": "sonilo/v1.1/text-to-music"}, reply)
    assert sorted(f.read_bytes() for f in files) == [M4A + b"\x01", M4A + b"\x02"]
    assert {f.suffix for f in files} == {".m4a"}


SFX = [d for d in (tomllib.loads(p.read_text()) for p in AUD.glob("*.toml"))
       if "makes sound effects from" in d["description"]]


def test_sound_effect_tomls_are_aud_and_words_go_to_text_or_prompt():
    assert len(SFX) == 9
    for d in SFX:
        assert (d["category"], d["platform"]) == ("AUD", "fal")
        words = "text" if "elevenlabs" in d["endpoint"] else "prompt"
        assert d.get("general", {}).get("prompt_param", "prompt") == words
        assert words not in d["params"]


@pytest.mark.parametrize("concurrency", [1, 2])
def test_mirelo_saves_every_take_and_nothing_else(tmp_path, concurrency):
    takes = []
    for n in (1, 2):
        (tmp_path / f"t{n}.wav").write_bytes(WAV + bytes([n]))
        takes.append({"url": (tmp_path / f"t{n}.wav").as_uri(), "content_type": "audio/wav"})
    reply = {"audio": takes, "seeds": [11, 12], "model": "sfx-2.0"}
    _, _, files = run(tmp_path, {"endpoint": "mirelo-ai/sfx2.0/text-to-audio"}, reply, concurrency)
    assert sorted(f.read_bytes() for f in files) == [WAV + b"\x01", WAV + b"\x02"]
    assert {f.suffix for f in files} == {".wav"}


@pytest.mark.parametrize("name", ["a.flac", "a"])
def test_octet_stream_flac_is_saved_as_flac(tmp_path, name):
    flac = b"fLaC\x00\x00\x00\x22" + b"\x00" * 20
    (tmp_path / name).write_bytes(flac)
    reply = {"audio": {"url": (tmp_path / name).as_uri(), "content_type": "application/octet-stream"}}
    _, _, files = run(tmp_path, {"endpoint": "fal-ai/mmaudio-v2/text-to-audio"}, reply)
    assert [(f.suffix, f.read_bytes()) for f in files] == [(".flac", flac)]


CLIP_SFX = {
    "mirelo-ai-sfx2-0-video-to-audio": "text_prompt",
    "sonilo-v1-1-video-to-sound-effects": "prompt",
    "fal-ai-kling-video-video-to-audio": "sound_effect_prompt",
}


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize("words", ["A door creaks.", ""])
@pytest.mark.parametrize("name", CLIP_SFX)
def test_clip_and_words_reach_their_fields(tmp_path, name, words, concurrency):
    d = tomllib.loads((AUD / f"{name}.toml").read_text())
    field = CLIP_SFX[name]
    assert field not in d["params"]
    (tmp_path / "a.wav").write_bytes(WAV)
    reply = {"audio": {"url": (tmp_path / "a.wav").as_uri()}}
    profile = {"endpoint": d["endpoint"], **d["general"]}
    clip = "https://example.com/a.mp4"
    results, fc, _ = run(tmp_path, profile, reply, concurrency, words, [clip])
    assert [r.status for r in results] == ["ok"]
    call = fc.subscribe.call_args
    assert call.kwargs["arguments"] == {"video_url": clip, field: words or None}


@pytest.mark.parametrize("concurrency", [1, 2])
def test_other_models_still_refuse_empty_words(tmp_path, concurrency):
    results, fc, _ = run(tmp_path, {"endpoint": "x/y"}, {}, concurrency, "")
    assert [r.error_msg for r in results] == ["Empty prompt after applying prefix/suffix"]
    assert not fc.subscribe.called


@pytest.mark.parametrize("concurrency", [1, 2])
def test_kling_saves_the_sound_and_never_the_video(tmp_path, concurrency):
    (tmp_path / "a.mp3").write_bytes(MP3)
    (tmp_path / "v.mp4").write_bytes(b"video")
    reply = {
        "audio": {"url": (tmp_path / "a.mp3").as_uri(), "content_type": "audio/mpeg"},
        "video": {"url": (tmp_path / "v.mp4").as_uri(), "content_type": "video/mp4"},
    }
    _, _, files = run(tmp_path, {"endpoint": "fal-ai/kling-video/video-to-audio"}, reply, concurrency)
    assert [(f.suffix, f.read_bytes()) for f in files] == [(".mp3", MP3)]


@pytest.mark.parametrize("name", ["fal-ai-vibevoice", "fal-ai-vibevoice-7b"])
def test_vibevoice_sends_script_and_speakers(tmp_path, name):
    d = tomllib.loads((AUD / f"{name}.toml").read_text())
    (tmp_path / "a.wav").write_bytes(WAV)
    reply = {"audio": {"url": (tmp_path / "a.wav").as_uri(), "content_type": "audio/wav"}}
    schema = {
        "script": {"type": "string"},
        "speakers": {"type": "array", "items": {"type": "object"}},
    }
    results, fc, _ = run(tmp_path, {"endpoint": d["endpoint"], **d["general"]}, reply, props=schema)
    assert [r.status for r in results] == ["ok"]
    sent = fc.subscribe.call_args.kwargs["arguments"]
    assert sent == {"script": "Hello there.", "speakers": [{"preset": "Frank [EN]"}]}
