"""Independent checks for live discovery using only synthetic listings."""

import json
from urllib.error import HTTPError

import pytest

from scripts import media_candidates as media


def model(repo="Qwen/Example", **attrs):
    return {
        "id": repo,
        "sha": "b" * 40,
        "createdAt": "2026-10-01T00:00:00Z",
        "tags": ["license:mit"],
        "cardData": {"license": "mit"},
        "siblings": [
            {"rfilename": f}
            for f in ("model_index.json", "model.safetensors", "README.md")
        ],
        "pipeline_tag": "image-to-image",
        **attrs,
    }


@pytest.fixture
def lookup(monkeypatch):
    def run(*items, task="edit"):
        monkeypatch.setattr(media, "fetch", lambda *args: items)
        return media.task_research(task)["candidates"]

    return run


class TestIndependent:
    def test_complete(self, lookup):
        assert lookup(model())[0]["id"] == "Qwen/Example"

    def test_conflict(self, lookup):
        assert (
            lookup(model(tags=["license:cc-by-nc-4.0"]))[0]["license_class"]
            != "open-weight"
        )

    def test_unclassified(self, lookup):
        assert (
            lookup(model(cardData={"license": "agpl-3.0"}, tags=[]))[0]["license_class"]
            == "unknown"
        )

    def test_multi_task(self, lookup):
        assert lookup(model(pipeline_tag="text-to-image", tags=["image-editing"]))

    def test_peft(self, lookup):
        assert not lookup(model(library_name="peft"))

    def test_unavailable_downloads(self, lookup):
        assert lookup(model(downloads="missing"))

    def test_invalid_entry(self, lookup):
        assert lookup(None, model())

    def test_bad_revision(self, lookup):
        assert not lookup(model(sha="abcd"))

    def test_no_card(self, lookup):
        rows = lookup(model(siblings=model()["siblings"][:2]))
        assert rows and not rows[0].get("card")

    def test_unrelated(self, lookup):
        assert not lookup(model(pipeline_tag="text-to-image"))


def test_adapter_relation(lookup):
    assert not lookup(model(cardData={"base_model_relation": "adapter"}))


def test_repack_does_not_get_publisher_credit(lookup):
    origin, copy = lookup(
        model(
            "nvidia/Variant-NVFP4",
            cardData={"license": "mit", "base_model": "Qwen/Example"},
        ),
        model(),
    )
    assert origin["id"] == "Qwen/Example" and copy["evidence"] == "community"


@pytest.mark.parametrize(
    "task,tag,primary,other",
    [
        ("llm", "text-generation", "Chat", "Reward"),
        ("tts", "text-to-speech", "CustomVoice", "Base"),
        ("edit", "image-to-image", "Edit", "Edit-Dev"),
        ("anime", "text-to-image", "Manga", "Photo"),
        ("photo", "text-to-image", "Photo", "Manga"),
        ("editorial", "text-to-image", "Design", "Design-Turbo"),
    ],
)
def test_task_relevance_beats_popularity(lookup, task, tag, primary, other):
    entries = lookup(
        model("Qwen/" + other, pipeline_tag=tag, downloads=10**8),
        model("qwen/" + primary, pipeline_tag=tag),
        task=task,
    )
    assert [r["id"] for r in entries] == ["qwen/" + primary]


def test_offline_retains_reason_and_cache(monkeypatch, tmp_path, capsys):
    path = tmp_path / "cache.json"
    path.write_text("[]")

    def busy(*args, **kwargs):
        raise HTTPError("https://example.org", 429, "busy", {}, None)

    monkeypatch.setattr(media, "urlopen", busy)
    monkeypatch.setattr(
        "sys.argv", ["media_candidates.py", "--output", str(path), "--task", "edit"]
    )
    assert media.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert not report["candidates"] and path.read_text() == "[]"
    assert any("429" in w for w in report["warnings"])
    assert any("invalid" in w for w in report["warnings"])


def test_update_only_is_not_a_model_refresh():
    report = media.discover(
        {"models": [{}, None]},
        {"comfyui": [{"html_url": "url"}]},
        {"checked_at": "old", "candidates": [{"id": "bad"}]},
    )
    assert report["checked_at"] == "old" and not report["candidates"]


def test_failed_write_keeps_prior_contents(tmp_path, monkeypatch):
    path = tmp_path / "cache.json"
    path.write_text("{}")

    def fail(*args):
        raise OSError("full")

    monkeypatch.setattr(media.os, "replace", fail)
    with pytest.raises(OSError):
        media._atomic_write_json(path, {"new": 1})
    assert list(tmp_path.iterdir()) == [path] and path.read_text() == "{}"


@pytest.mark.parametrize(
    "name,expected",
    [
        ("MIT License", "open-weight"),
        ("Apache License 2.0", "unknown"),
        ("unfamiliar", "unknown"),
    ],
)
def test_license_display_must_match_id(lookup, name, expected):
    assert (
        lookup(model(cardData={"license": "mit", "license_name": name}))[0][
            "license_class"
        ]
        == expected
    )


def test_explicit_null_output_skips_writing_but_symlinks_are_rejected(tmp_path):
    media._atomic_write_json(media.Path(media.os.devnull), {})
    link = tmp_path / "cache"
    link.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError):
        media._atomic_write_json(link, {})
    assert link.is_symlink() and not link.exists()


@pytest.mark.parametrize("license_id", ["openmdw-1.1", "openrail", "gemma", "llama3.3"])
def test_unreviewed_terms_require_review(lookup, license_id):
    row = lookup(model(cardData={"license": license_id}, tags=[]))[0]
    assert row["license_class"] == "unknown" and row["commercial"] == "review required"


def test_partial_outage_returns_live_candidates_and_surfaces_failed_source(monkeypatch):
    def mixed_fetch(key, urls, errors):
        if key == "image-to-image":
            return [model("Qwen/Edit-Live", pipeline_tag="image-to-image")]
        errors[key] = "HTTP 503"
        return []

    monkeypatch.setattr(media, "fetch", mixed_fetch)
    report = media.task_research("edit")
    assert report["network_status"] == "partial"
    assert [c["id"] for c in report["candidates"]] == ["Qwen/Edit-Live"]
    assert any("503" in w for w in report["warnings"])


def test_offline_explicit_flag_exits_zero_and_never_trusts_stale_cache(
    monkeypatch, tmp_path, capsys
):
    cache = tmp_path / "candidates.json"
    cache.write_text(
        json.dumps(
            {
                "checked_at": "2026-01-01T00:00:00+00:00",
                "candidates": [{"id": "Qwen/Stale-Model"}],
            }
        )
    )
    monkeypatch.setattr(
        "sys.argv", ["media_candidates.py", "--offline", "--output", str(cache)]
    )
    assert media.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["network_status"] == "offline"
    assert report["checked_at"] == "2026-01-01T00:00:00+00:00"
    assert report["candidates"] == []
    assert any("Cache unverified" in w for w in report["warnings"])


def test_video_and_stt_tasks_separate_distinct_families_and_restricted_terms(lookup):
    t2v_rows = lookup(
        model(
            "Wan-AI/Wan2.2-T2V",
            pipeline_tag="text-to-video",
            cardData={"license": "apache-2.0"},
            tags=["license:apache-2.0"],
        ),
        model(
            "Lightricks/LTX-2.5",
            pipeline_tag="text-to-video",
            gated=True,
            cardData={"license": "other"},
            tags=[],
        ),
        task="t2v",
    )
    assert [r["id"] for r in t2v_rows] == ["Wan-AI/Wan2.2-T2V", "Lightricks/LTX-2.5"]
    assert t2v_rows[0]["license_class"] == "open-weight"
    assert t2v_rows[1]["license_class"] == "restricted"

    stt_rows = lookup(
        model(
            "Qwen/Qwen3-ASR",
            pipeline_tag="automatic-speech-recognition",
            cardData={"license": "apache-2.0"},
            tags=["license:apache-2.0"],
        ),
        model(
            "openai/whisper-large-v3-turbo",
            pipeline_tag="automatic-speech-recognition",
            cardData={"license": "mit"},
            tags=["license:mit"],
        ),
        task="stt",
    )
    assert {r["id"].split("/")[0] for r in stt_rows} == {"Qwen", "openai"}


def test_mixed_permissive_and_noncommercial_or_gated_never_open_weight(lookup):
    gated = lookup(
        model(
            "Qwen/Gated-Model",
            gated=True,
            cardData={"license": "apache-2.0"},
            tags=["license:apache-2.0"],
        )
    )[0]
    mixed = lookup(
        model(
            "Qwen/Mixed-NC",
            cardData={"license": ["apache-2.0", "cc-by-nc-4.0"]},
            tags=["license:apache-2.0", "license:cc-by-nc-4.0"],
        )
    )[0]
    assert gated["license_class"] == "restricted"
    assert mixed["license_class"] == "restricted"


def test_closed_source_hosted_discovery_separates_families_and_privacy(monkeypatch):
    hosted_images = [
        {
            "id": "google/gemini-nano-banana-3",
            "name": "Google: Nano Banana 3",
            "canonical_slug": "google/gemini-nano-banana-3-20261208",
            "created": 1796749366,
            "is_open_weight": False,
            "input_modalities": [
                {"type": "image", "supported_inputs": {"references": {"min": 0, "max": 14}}},
                {"type": "text"},
            ],
            "output_modalities": [{"type": "image"}],
            "benchmarks": {"design_arena": [{"category": "imageediting", "rank": 1}]},
        },
        {
            "id": "google/gemini-nano-banana-3:batch",
            "name": "Google: Nano Banana 3 (batch)",
            "created": 1796749366,
            "is_open_weight": False,
            "input_modalities": [{"type": "image"}, {"type": "text"}],
        },
        {
            "id": "recraft/remove-background",
            "name": "Recraft: Remove Background",
            "created": 1796400000,
            "input_modalities": [{"type": "image"}],
        },
        {
            "id": "openai/gpt-image-2.6-sunburst",
            "name": "OpenAI: GPT Image 2.6 Sunburst",
            "created": 1793800000,
            "is_open_weight": False,
            "input_modalities": [
                {"type": "text"},
                {"type": "image", "supported_inputs": {"references": {"min": 0, "max": 16}}},
            ],
        },
        {
            "id": "recraft/recraft-v2",
            "name": "Recraft: Recraft V2",
            "created": 1796300000,
            "input_modalities": [{"type": "text"}],
        },
    ]

    def mixed_fetch(name, urls, errors=None):
        if name == "openrouter-images":
            return hosted_images
        if name == "image-to-image":
            return [model("Qwen/Edit-Open", pipeline_tag="image-to-image")]
        return []

    monkeypatch.setattr(media, "fetch", mixed_fetch)
    report = media.task_research("edit")
    assert [c["id"] for c in report["candidates"]] == ["Qwen/Edit-Open"]
    closed_ids = [c["id"] for c in report["closed_source_candidates"]]
    assert closed_ids == [
        "google/gemini-nano-banana-3",
        "openai/gpt-image-2.6-sunburst",
    ]
    assert all(c["deployment"] == "hosted-api" for c in report["closed_source_candidates"])
    assert all(c["license_class"] == "proprietary" for c in report["closed_source_candidates"])
    assert all("never upload private" in c["privacy"] for c in report["closed_source_candidates"])
    assert report["techniques"]
    assert "OpenRouter" in report["coverage_note"]


def test_closed_source_video_filters_t2v_vs_i2v_and_skips_upscalers(monkeypatch):
    hosted_videos = [
        {
            "id": "black-forest-labs/flux-video-upscale",
            "name": "FLUX Video Upscale V2",
            "created": 1797955200,
            "required_input_modalities": ["video"],
            "input_modalities": [{"type": "video"}],
        },
        {
            "id": "bytedance/seedance-2.6",
            "name": "ByteDance: Seedance 2.6",
            "created": 1797944619,
            "generate_audio": True,
            "supported_frame_images": ["first_frame", "last_frame"],
            "required_input_modalities": ["text"],
            "input_modalities": [{"type": "text"}, {"type": "image"}],
        },
        {
            "id": "google/veo-3.1",
            "name": "Google: Veo 3.1",
            "created": 1785000000,
            "generate_audio": True,
            "required_input_modalities": ["text"],
            "input_modalities": [{"type": "text"}],
        },
    ]

    def mixed_fetch(name, urls, errors=None):
        if name == "openrouter-videos":
            return hosted_videos
        return []

    monkeypatch.setattr(media, "fetch", mixed_fetch)
    t2v = media.task_research("t2v")
    i2v = media.task_research("i2v")
    assert [c["id"] for c in t2v["closed_source_candidates"]] == [
        "bytedance/seedance-2.6",
        "google/veo-3.1",
    ]
    assert [c["id"] for c in i2v["closed_source_candidates"]] == [
        "bytedance/seedance-2.6",
    ]
    assert i2v["closed_source_candidates"][0]["capabilities"]["frame_images"] == [
        "first_frame",
        "last_frame",
    ]


def test_discover_captures_closed_source_alongside_open_weight():
    report = media.discover(
        {"exported_at": "today", "models": []},
        {
            "image-to-image": [model("Qwen/Edit-Open", pipeline_tag="image-to-image")],
            "openrouter-images": [
                {
                    "id": "google/gemini-nano-banana-3",
                    "name": "Google: Nano Banana 3",
                    "created": 1796749366,
                    "is_open_weight": False,
                    "input_modalities": [{"type": "text"}, {"type": "image"}],
                }
            ],
        },
        {},
    )
    assert [c["id"] for c in report["candidates"]] == ["Qwen/Edit-Open"]
    assert [c["id"] for c in report["closed_source_candidates"]] == [
        "google/gemini-nano-banana-3"
    ]
    assert "edit" in report["closed_source_candidates"][0]["tasks"]
