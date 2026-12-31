from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request

import pytest

from scripts import _http_transport as transport
from scripts import media_candidates as media
from scripts.media_candidates import classify, discover


def _hf_model(repo: str, **attrs):
    base = {
        "id": repo,
        "sha": "a" * 40,
        "createdAt": "2026-06-01T00:00:00Z",
        "lastModified": "2026-06-02T00:00:00Z",
        "pipeline_tag": "image-to-image",
        "library_name": "diffusers",
        "downloads": 50000,
        "tags": ["license:apache-2.0"],
        "cardData": {"license": "apache-2.0"},
        "siblings": [
            {"rfilename": "model_index.json"},
            {"rfilename": "weights.safetensors"},
            {"rfilename": "README.md"},
            {"rfilename": "LICENSE"},
        ],
    }
    base.update(attrs)
    return base


def test_tracker_rank_cannot_approve_or_infer_license():
    row = dict(id="a", category="image_gen", is_open_source=1, is_sota=1)
    result = discover(dict(exported_at="today", models=[row]), {}, {})
    assert result["warnings"]
    assert result["candidates"][0]["license_class"] == "unknown"
    assert "approved" not in result["candidates"][0]


def test_restricted_and_open_weight_remain_research():
    for gated, expected in [(True, "restricted"), (False, "open-weight")]:
        c = classify(
            dict(
                id="Qwen/a",
                gated=gated,
                cardData=dict(license="apache-2.0"),
                siblings=[dict(rfilename="a.safetensors")],
            ),
            "image-to-video",
        )
        assert c["license_class"] == expected and c["commercial"] == "review required"
        assert c["evidence"] == "publisher"


def test_failed_refresh_retains_prior_candidates():
    c = classify({"id": "Qwen/example"}, "text-to-image")
    result = discover(dict(exported_at="", models=[]), {}, dict(candidates=[c]))
    assert result["candidates"] == [c]
    assert result["warnings"]


def test_multiple_licenses_and_tasks():
    model = {
        "id": "Qwen/a",
        "cardData": {"license": ["Apache-2.0", "CC-BY-NC-4.0"]},
        "siblings": [{"rfilename": "a.gguf"}],
    }
    assert classify(model, "text-to-image")["license_class"] == "restricted"
    model["cardData"]["license"] = ["Apache-2.0"]
    result = discover(
        dict(exported_at="", models=[]),
        {"image-to-video": [model], "text-to-video": [model]},
        {},
    )
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["license_class"] == "open-weight"
    assert set(result["candidates"][0]["tasks"]) == {"multishot", "i2v", "t2v"}


def test_old_model_is_not_revalidated_by_refresh_or_tracker():
    item = {"id": "Qwen/edit", "sha": "a" * 40}
    export = dict(exported_at="today", models=[])
    first = discover(export, {"image-to-image": [item]}, {})
    old = first["candidates"][0]
    assert old["observed"] == first["checked_at"]
    old["observed"] = "2025-01-01T00:00:00+00:00"
    export["models"].append(dict(id=item["id"], category="image_gen"))
    stale = discover(export, {}, first)
    assert stale["candidates"] == [old]
    fresh = discover(export, {"text-to-image": [item]}, stale)
    assert "edit" not in fresh["candidates"][0]["tasks"]


def test_live_research_scoped_by_task(monkeypatch):
    def fetch(name, urls, errors=None):
        assert "pipeline_tag=image-to-image" in urls["Qwen"]
        assert "trendingScore" in urls["image-text-to-image"]
        item = {
            "id": "Qwen/complete",
            "pipeline_tag": "image-to-image",
            "sha": "a" * 40,
            "cardData": {"license": "apache-2.0"},
            "siblings": [
                {"rfilename": "weights.safetensors"},
                {"rfilename": "model_index.json"},
                {"rfilename": "README.md"},
            ],
        }
        return [
            {**item, "id": "Qwen/decoder", "siblings": item["siblings"][:1]},
            {**item, "id": "Qwen/bad", "sha": None},
            {**item, "id": "Qwen/not-edit", "pipeline_tag": "text-to-image"},
            item,
        ]

    monkeypatch.setattr(media, "fetch", fetch)
    report = media.task_research("edit")
    (row,) = report["candidates"]
    assert row["id"] == "Qwen/complete"
    assert row["observed"] == report["checked_at"]
    assert row["revision"] in row["card"] and row["commercial"] == "review required"
    assert report["authority"] == "research only"


def test_no_cached_fallback_on_failed_live_search(monkeypatch):
    monkeypatch.setattr(media, "fetch", lambda *_: [])
    result = media.task_research("llm")
    assert not result["candidates"]
    assert len(result["warnings"]) == len(result["sources"])


def test_custom_license_and_access_signals_override_weight_files():
    model = {"id": "Qwen/experimental", "siblings": [{"rfilename": "a.safetensors"}]}
    for named in (
        "qwen-research",
        "community-license",
        "flux-kommunity",
        "territory",
        "non-commercial",
    ):
        card = {"license": "apache-2.0", "license_name": named}
        result = classify({**model, "cardData": card}, "text-to-image")
        assert result["license_class"] == "restricted"
        assert result["license_name"] == named
    assert (
        classify({**model, "cardData": {"license": "other"}}, "text-to-image")[
            "license_class"
        ]
        == "restricted"
    )


def test_mixed_image_tag_and_missing_primary_pipeline():
    items = [
        {"id": "Qwen/test", "tags": ["image-editing"], "pipeline_tag": None},
        {"id": "Qwen/multi", "pipeline_tag": "image-text-to-image"},
    ]
    report = discover({"exported_at": "today", "models": []}, {"Qwen": items}, {})
    assert len(report["candidates"]) == 2
    assert all("edit" in row["tasks"] for row in report["candidates"])


def test_explicit_offline_and_failed_refresh_preserve_last_check(
    monkeypatch, tmp_path, capsys
):
    path = tmp_path / "cache.json"
    original = b'{"checked_at":"2025-03-22T12:00:00+00:00","candidates":[]}'
    path.write_bytes(original)
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(1)
        raise URLError("offline")

    monkeypatch.setattr(media, "urlopen", unavailable)
    for flag, expected in [(["--offline"], 0), ([], 1), (["--task", "edit"], 1)]:
        calls.clear()
        monkeypatch.setattr(
            "sys.argv", ["media_candidates.py", "--output", str(path), *flag]
        )
        assert media.main() == expected
        report = json.loads(capsys.readouterr().out)
        assert bool(calls) == (expected == 1)
        assert report["network_status"] == "offline" and not report["candidates"]
        assert report["checked_at"] == json.loads(original)["checked_at"]
        assert path.read_bytes() == original


def test_banned_models_never_returned(monkeypatch):
    banned_i2v = [
        _hf_model(
            "stabilityai/stable-video-diffusion-img2vid-xt-1-1",
            pipeline_tag="image-to-video",
        ),
        _hf_model("Wan-AI/Wan2.2-I2V-A14B-Diffusers", pipeline_tag="image-to-video"),
    ]
    banned_llm = [
        _hf_model("mistralai/Mistral-7B-Instruct-v0.2", pipeline_tag="text-generation"),
        _hf_model("meta-llama/Llama-2-7b-chat-hf", pipeline_tag="text-generation"),
        _hf_model("Qwen/Qwen4-35B-A3B", pipeline_tag="text-generation"),
    ]
    banned_edit = [
        _hf_model("black-forest-labs/FLUX.1-dev", pipeline_tag="image-to-image"),
        _hf_model("ByteDance-Seed/BAGEL-7B-MoT", pipeline_tag="image-to-image"),
        _hf_model("OmniGen2/OmniGen2", pipeline_tag="image-to-image"),
        _hf_model("Qwen/Qwen-Image-Edit-2511", pipeline_tag="image-to-image"),
    ]

    monkeypatch.setattr(
        media, "fetch", lambda name, *_: banned_i2v if name == "image-to-video" else []
    )
    i2v = media.task_research("i2v", explain=True)
    assert [c["id"] for c in i2v["candidates"]] == ["Wan-AI/Wan2.2-I2V-A14B-Diffusers"]
    assert "stabilityai/stable-video-diffusion-img2vid-xt-1-1" in i2v["excluded_matches"]

    monkeypatch.setattr(
        media, "fetch", lambda name, *_: banned_llm if name == "text-generation" else []
    )
    llm = media.task_research("llm", explain=True)
    assert [c["id"] for c in llm["candidates"]] == ["Qwen/Qwen4-35B-A3B"]
    assert "mistralai/Mistral-7B-Instruct-v0.2" in llm["excluded_matches"]

    monkeypatch.setattr(
        media, "fetch", lambda name, *_: banned_edit if name == "image-to-image" else []
    )
    edit = media.task_research("edit", explain=True)
    assert [c["id"] for c in edit["candidates"]] == ["Qwen/Qwen-Image-Edit-2511"]
    assert len(edit["excluded_matches"]) == 3


def test_edit_ranking_prefers_benchmarked_over_unbenchmarked_newer(monkeypatch):
    hf_items = [
        _hf_model(
            "meituan-longcat/LongCat-Image-Edit-Turbo",
            createdAt="2026-02-03T00:00:00Z",
            downloads=9339,
            library_name="transformers",
        ),
        _hf_model(
            "black-forest-labs/FLUX.2-klein-base-4B",
            createdAt="2026-01-14T00:00:00Z",
            lastModified="2026-02-24T00:20:58Z",
            downloads=596781,
        ),
        _hf_model(
            "black-forest-labs/FLUX.2-klein-4B",
            createdAt="2026-01-14T00:00:00Z",
            lastModified="2026-02-24T00:18:56Z",
            downloads=633403,
        ),
        _hf_model(
            "Qwen/Qwen-Image-Edit-2511",
            createdAt="2025-12-17T00:00:00Z",
            downloads=215323,
        ),
        _hf_model(
            "MiniMaxAI/MiniMax-H3-Image",
            pipeline_tag="text-to-image",
            tags=["text-to-image", "image-editing", "license:other"],
            cardData={"license": "other"},
            createdAt="2026-11-03T00:00:00Z",
            downloads=1138550,
            library_name="minimax-h3",
        ),
        _hf_model(
            "Qwen/Qwen-Image-2.1",
            pipeline_tag="text-to-image",
            tags=["text-to-image", "image-editing", "license:other"],
            cardData={"license": "other"},
            createdAt="2026-09-14T00:00:00Z",
            downloads=383750,
        ),
    ]
    lmarena_rows = [
        {"model_name": "Qwen-Image-2.1", "rating": 1363.4, "rank": 25, "category": "overall", "license": "qwen-research"},
        {"model_name": "MiniMax H3-Image", "rating": 1357.7, "rank": 27, "category": "overall", "license": "minimax-h3"},
        {"model_name": "Qwen-Image-Edit (2511)", "rating": 1233.1, "rank": 47, "category": "overall", "license": "Apache 2.0"},
        {"model_name": "FLUX.2 [klein] 4B", "rating": 1187.1, "rank": 57, "category": "overall", "license": "Apache 2.0"},
    ]

    def fake_fetch(name, urls, errors=None):
        if name == "image-to-image":
            return hf_items
        if name.startswith("lmarena-"):
            return lmarena_rows
        return []

    monkeypatch.setattr(media, "fetch", fake_fetch)
    report = media.task_research("edit", explain=True)
    comm_ids = [c["id"] for c in report["open_commercial_candidates"]]
    rest_ids = [c["id"] for c in report["open_frontier_restricted_candidates"]]

    # Benchmarked Qwen-Image-Edit-2511 and FLUX.2-klein-4B must outrank unbenchmarked LongCat and -base-4B
    assert comm_ids[0] == "Qwen/Qwen-Image-Edit-2511"
    assert comm_ids.index("black-forest-labs/FLUX.2-klein-4B") < comm_ids.index(
        "meituan-longcat/LongCat-Image-Edit-Turbo"
    )
    assert "black-forest-labs/FLUX.2-klein-base-4B" not in comm_ids
    assert "MiniMaxAI/MiniMax-H3-Image" in rest_ids
    assert "Qwen/Qwen-Image-2.1" in rest_ids


def test_video_discovers_minimax_h3_ltx25_wan_ti2v5b_and_flux3_klein(monkeypatch):
    video_items = [
        _hf_model(
            "MiniMaxAI/MiniMax-H3",
            pipeline_tag="image-text-to-video",
            library_name="minimax-h3",
            tags=["text-to-video", "image-to-video", "text-to-audio-video", "license:other"],
            cardData={"license": "other"},
            createdAt="2026-07-28T00:00:00Z",
            downloads=7148614,
        ),
        _hf_model(
            "Lightricks/LTX-2.5",
            pipeline_tag="image-to-video",
            library_name="diffusion-single-file",
            tags=["image-to-video", "text-to-video", "license:other"],
            cardData={"license": "other"},
            gated=True,
            siblings=[{"rfilename": "ltx-2.5.safetensors"}, {"rfilename": "README.md"}],
            createdAt="2026-07-23T00:00:00Z",
            downloads=3873117,
        ),
        _hf_model(
            "Wan-AI/Wan2.2-T2V-A14B-Diffusers",
            pipeline_tag="text-to-video",
            createdAt="2025-07-28T00:00:00Z",
            lastModified="2025-08-09T03:36:13Z",
            downloads=198456,
        ),
        _hf_model(
            "Wan-AI/Wan2.2-TI2V-5B-Diffusers",
            pipeline_tag="text-to-video",
            createdAt="2025-07-28T00:00:00Z",
            lastModified="2025-08-09T03:35:40Z",
            downloads=228937,
        ),
    ]
    lmarena_i2v = [
        {"model_name": "MiniMax H3", "rating": 1498.2, "rank": 4, "category": "overall", "license": "minimax-h3"},
        {"model_name": "Wan 2.2 A14B", "rating": 1171.6, "rank": 48, "category": "overall", "license": "Apache 2.0"},
    ]

    def fake_fetch(name, urls, errors=None):
        if name == "image-to-video":
            return video_items
        if name.startswith("lmarena-"):
            return lmarena_i2v
        return []

    monkeypatch.setattr(media, "fetch", fake_fetch)
    i2v = media.task_research("i2v")
    all_open_ids = [c["id"] for c in i2v["candidates"]]
    assert "MiniMaxAI/MiniMax-H3" in all_open_ids
    assert all_open_ids[0] == "MiniMaxAI/MiniMax-H3"
    assert "Lightricks/LTX-2.5" in all_open_ids
    assert "Wan-AI/Wan2.2-TI2V-5B-Diffusers" in all_open_ids

    # Also verify flux-3-image-klein (config.json + diffusers without model_index.json) survives manifest check
    flux3 = _hf_model(
        "black-forest-labs/flux-3-image-klein",
        pipeline_tag="image-to-image",
        library_name="diffusers",
        cardData={"license": "other"},
        tags=["image-editing", "license:other"],
        gated=True,
        siblings=[{"rfilename": "config.json"}, {"rfilename": "model.safetensors"}, {"rfilename": "README.md"}],
    )
    row = classify(flux3, "image-to-image")
    assert row["manifest_listed"] is True


def test_closed_flagship_not_shadowed_by_flash_and_pricing_joined(monkeypatch):
    or_videos = [
        {
            "id": "bytedance/seedance-2.6",
            "name": "ByteDance: Seedance 2.6",
            "created": 1797613136,
            "generate_audio": True,
            "supported_frame_images": ["first_frame", "last_frame"],
            "input_modalities": [{"type": "text"}, {"type": "image"}],
            "pricing_skus": {"video_tokens": "0.01"},
        },
        {
            "id": "bytedance/seedance-2.6-flash",
            "name": "ByteDance: Seedance 2.6 Flash",
            "created": 1797944619,
            "generate_audio": True,
            "supported_frame_images": ["first_frame", "last_frame"],
            "input_modalities": [{"type": "text"}, {"type": "image"}],
            "pricing_skus": {"video_tokens": "0.005"},
        },
    ]
    fal_kling = [
        {
            "id": "kling/v4.5-preview/image-to-video",
            "modelId": "kling45",
            "title": "Kling 4.5 Preview Image to Video",
            "category": "image-to-video",
            "tags": ["image-to-video", "first-last-frame"],
            "date": "2026-12-14T09:32:05Z",
            "licenseType": "commercial",
            "pricingInfoOverride": "$0.246/sec at 1080p",
            "discovery": {"lab": "Kling", "tags": ["capability:first-last-frame"]},
        }
    ]

    def fake_fetch_vid(name, urls, errors=None):
        if name == "openrouter-videos":
            return or_videos
        if name == "fal-kling":
            return fal_kling
        return []

    monkeypatch.setattr(media, "fetch", fake_fetch_vid)
    i2v = media.task_research("i2v", optimize="quality")
    closed_ids = [c["id"] for c in i2v["closed_source_candidates"]]
    assert "fal:kling/v4.5-preview/image-to-video" in closed_ids
    assert closed_ids.index("bytedance/seedance-2.6") < closed_ids.index(
        "bytedance/seedance-2.6-flash"
    )

    # Image pricing join from /api/v1/models
    or_images = [
        {
            "id": "google/gemini-nano-banana-3",
            "name": "Google: Nano Banana 3",
            "created": 1796749366,
            "input_modalities": [
                {"type": "image", "supported_inputs": {"references": {"min": 0, "max": 14}}},
                {"type": "text"},
            ],
        }
    ]
    or_models = [
        {
            "id": "google/gemini-nano-banana-3",
            "pricing": {"image_output": "0.00003", "prompt": "0.0000015"},
        }
    ]

    def fake_fetch_img(name, urls, errors=None):
        if name == "openrouter-images":
            return or_images
        if name == "openrouter-models-pricing":
            return or_models
        return []

    monkeypatch.setattr(media, "fetch", fake_fetch_img)
    edit = media.task_research("edit")
    assert edit["closed_source_candidates"][0]["pricing"]["image_output"] == "0.00003"


def test_tts_and_stt_exclude_music_tilde_aliases_and_routers(monkeypatch):
    or_models = [
        {
            "id": "google/lyria-4",
            "name": "Google: Lyria 4",
            "created": 1797000000,
            "architecture": {"input_modalities": ["text"], "output_modalities": ["audio"]},
        },
        {
            "id": "openai/gpt-audio",
            "name": "OpenAI: GPT Audio",
            "created": 1790000000,
            "architecture": {"input_modalities": ["text", "audio"], "output_modalities": ["audio", "text"]},
        },
        {
            "id": "~google/gemini-helium-latest",
            "name": "Tilde Alias",
            "created": 1797000000,
            "architecture": {"input_modalities": ["audio", "text"], "output_modalities": ["text"]},
        },
        {
            "id": "typesafe/jev-router",
            "name": "Jev Router",
            "created": 1797000000,
            "architecture": {"input_modalities": ["audio", "text"], "output_modalities": ["text"]},
        },
    ]
    monkeypatch.setattr(
        media, "fetch", lambda name, *_: or_models if name == "openrouter-models" else []
    )
    tts = media.task_research("tts")
    assert [c["id"] for c in tts["closed_source_candidates"]] == ["openai/gpt-audio"]
    stt = media.task_research("stt")
    stt_ids = [c["id"] for c in stt["closed_source_candidates"]]
    assert "~google/gemini-helium-latest" not in stt_ids
    assert "typesafe/jev-router" not in stt_ids


def test_privacy_private_blocks_closed_and_direct_candidates(monkeypatch):
    def fake_fetch(name, urls, errors=None):
        assert not name.startswith("openrouter-")
        assert not name.startswith("fal-")
        if name == "image-to-image":
            return [_hf_model("Qwen/Qwen-Image-Edit-2511")]
        return []

    monkeypatch.setattr(media, "fetch", fake_fetch)
    report = media.task_research("edit", privacy="private")
    assert report["closed_source_candidates"] == []
    assert report["direct_only_candidates"] == []
    assert "privacy_exclusion_reason" in report
    assert [c["id"] for c in report["candidates"]] == ["Qwen/Qwen-Image-Edit-2511"]


def test_offline_task_serves_cached_and_empty_with_stale_warning(
    monkeypatch, tmp_path, capsys
):
    cache = tmp_path / "cache.json"
    cache.write_text(
        json.dumps(
            {
                "checked_at": "2026-01-01T00:00:00+00:00",
                "candidates": [
                    {
                        "id": "Qwen/Qwen-Image-Edit-2511",
                        "tasks": ["edit"],
                        "license_class": "open-weight",
                    },
                    {
                        "id": "stabilityai/stable-video-diffusion-img2vid-xt-1-1",
                        "tasks": ["edit"],
                        "license_class": "restricted",
                    },
                ],
                "closed_source_candidates": [
                    {"id": "google/gemini-nano-banana-3", "tasks": ["edit"]}
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "sys.argv",
        ["media_candidates.py", "--task", "edit", "--offline", "--output", str(cache)],
    )
    assert media.main() == 0
    cached = json.loads(capsys.readouterr().out)
    assert cached["network_status"] == "offline_cached"
    assert cached["unverified_offline"] is True
    assert [c["id"] for c in cached["candidates"]] == ["Qwen/Qwen-Image-Edit-2511"]
    assert any("cache stale (>36h)" in w for w in cached["warnings"])
    assert cached["techniques"]

    missing = tmp_path / "missing.json"
    monkeypatch.setattr(
        "sys.argv",
        ["media_candidates.py", "--task", "edit", "--offline", "--output", str(missing)],
    )
    assert media.main() == 0
    empty = json.loads(capsys.readouterr().out)
    assert empty["network_status"] == "offline_empty"
    assert empty["unverified_offline"] is True
    assert empty["candidates"] == []
    assert empty["techniques"]


def test_techniques_comfy_templates_and_solapsvs_inventory(monkeypatch, tmp_path):
    inv = tmp_path / "inv.json"
    inv.write_text(
        json.dumps({"models": [{"filename": "qwen_image_edit_2511_fp8mixed.safetensors"}]}),
        encoding="utf-8",
    )
    comfy_idx = [
        {
            "category": "Image",
            "templates": [
                {
                    "name": "image_qwen_image_edit_2511",
                    "title": "Qwen Image Edit 2511",
                    "models": ["qwen_image_edit_2511"],
                    "usage": 5000,
                    "openSource": True,
                    "minComfyUIVersion": "0.11.0",
                    "tutorialUrl": "https://docs.comfy.org/qwen",
                }
            ],
        }
    ]

    def fake_fetch(name, urls, errors=None):
        if name == "image-to-image":
            return [_hf_model("Qwen/Qwen-Image-Edit-2511")]
        if name == "comfy-workflows":
            return comfy_idx
        return []

    monkeypatch.setattr(media, "fetch", fake_fetch)
    report = media.task_research("edit", inventory_path=inv, explain=True)
    row = report["candidates"][0]
    assert row["installed_on_solapsvs"] is True
    assert row["prompt_guide_id"] == "Qwen/Qwen-Image-Edit-2511"
    assert row["vram_receipt"]["peak_vram_gib"] == 23.3
    assert row["comfy_templates"][0]["name"] == "image_qwen_image_edit_2511"
    assert report["techniques"]
    for tech in report["techniques"]:
        assert tech["primary_sources"]
        assert tech["applicable_families"]
        assert tech["verified_at"]


def test_c7854d9_hardening_fields_and_single_permissive_license():
    single = classify(
        _hf_model("Qwen/SingleLic", cardData={"license": "apache-2.0"}, tags=[]),
        "text-to-image",
    )
    assert single["license_class"] == "open-weight"
    assert single["license_file_listed"] is True
    assert single["weights_access"] == "downloadable"
    assert "unverified" in single["code_license"]
    assert "verify LICENSE" in single["rights_review"]

    conflict = classify(
        _hf_model(
            "Qwen/ConflictLic",
            cardData={"license": ["apache-2.0", "mit"]},
            tags=[],
        ),
        "text-to-image",
    )
    assert conflict["license_class"] == "unknown"


def test_http_transport_hardening_and_civitai_retirement(tmp_path, monkeypatch):
    # Transport validation & fail-closed byte cap
    with pytest.raises(ValueError, match="non-HTTPS"):
        transport.validate_url("http://huggingface.co/api/models")
    with pytest.raises(ValueError, match="non-443"):
        transport.validate_url("https://huggingface.co:8443/api/models")
    with pytest.raises(ValueError, match="credentials"):
        transport.validate_url("https://user:pass@huggingface.co/api/models")
    with pytest.raises(ValueError, match="untrusted host"):
        transport.validate_url(
            "https://evil.example/api", allowed_hosts=frozenset({"huggingface.co"})
        )

    class _FakeResp:
        status = 200
        headers = {"Content-Type": "application/json"}

        def __init__(self, data: bytes):
            self._buf = io.BytesIO(data)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def geturl(self) -> str:
            return "https://huggingface.co/api/models"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    with pytest.raises(ValueError, match="byte cap"):
        transport.http_get(
            "https://huggingface.co/api/models",
            max_bytes=10,
            allowed_hosts=frozenset({"huggingface.co"}),
            urlopen_fn=lambda req, timeout=10: _FakeResp(b"0123456789EXTRA"),
        )

    # Redirect Authorization stripping off api.github.com
    redir = transport._SafeRedirectHandler(
        allowed_hosts=frozenset({"api.github.com", "objects.githubusercontent.com"})
    )
    orig = Request(
        "https://api.github.com/repos/Comfy-Org/ComfyUI/releases",
        headers={"Authorization": "Bearer ghp_secret123456"},
    )
    redirected = redir.redirect_request(
        orig, None, 302, "Found", {}, "https://objects.githubusercontent.com/file"
    )
    assert redirected is not None
    assert "Authorization" not in redirected.headers
    assert "Authorization" not in redirected.unredirected_hdrs

    # Secret redaction
    scrubbed = transport.redact_secrets(
        "failed with Bearer abc123 and ghp_tok123456789", "custom-secret"
    )
    assert "abc123" not in scrubbed and "ghp_tok" not in scrubbed

    # Civitai retirement in scrapers/run_all.py (neither INSERT nor UPDATE may set is_sota=1)
    import importlib.util

    run_all_path = Path(__file__).resolve().parents[1] / "scrapers" / "run_all.py"
    spec = importlib.util.spec_from_file_location("sota_run_all_standalone", run_all_path)
    assert spec is not None and spec.loader is not None
    run_all = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run_all)

    db_path = tmp_path / "test_sota.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE models (
            id TEXT PRIMARY KEY,
            name TEXT,
            category TEXT,
            is_open_source INTEGER,
            is_sota INTEGER,
            sota_rank INTEGER,
            release_date TEXT,
            metrics TEXT,
            last_updated TEXT,
            source TEXT
        )
        """
    )
    # Seed a stale Civitai row with is_sota=1 to prove UPDATE forces is_sota=0 and sota_rank=NULL
    conn.execute(
        "INSERT INTO models VALUES ('old-civ', 'Old Civ', 'image_gen', 1, 1, 1, NULL, '{}', '2026-01-01', 'civitai')"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(run_all, "DB_PATH", db_path)
    run_all.update_models_from_scrape(
        {
            "scraped_at": "2026-12-30T00:00:00Z",
            "models": [
                {"name": "Old Civ", "rank": 1, "category": "image_gen"},
                {"name": "New Civ Checkpoint", "rank": 2, "category": "image_gen"},
            ],
        },
        "civitai",
    )
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT id, is_sota, sota_rank FROM models WHERE source = 'civitai'"
    ).fetchall()
    conn.close()
    assert rows and all(is_sota == 0 and sota_rank is None for _, is_sota, sota_rank in rows)


def test_solapsvs_media_probe_inventory_schema_and_anomaly_exclusion(tmp_path):
    probe_json = {
        "schema_version": 1,
        "models": {
            "buckets": {
                "diffusion_models": [
                    {"relpath": "qwen_image_edit_2511_fp8mixed.safetensors", "bytes": 20400000000, "status": "ok"},
                    {"relpath": "ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors", "bytes": 19000000000, "status": "ok"},
                ],
                "image": [
                    {"relpath": "FLUX.2-dev/ae.safetensors", "bytes": 335000000, "status": "ok"},
                ],
                "loras": [
                    {"relpath": "broken_zero.safetensors", "bytes": 0, "status": "zero_bytes"},
                ],
            },
            "anomalies": [
                {"relpath": "image/FLUX.2-dev", "issue": "incomplete_no_transformer_weights"},
                {"relpath": "loras/broken_zero.safetensors", "issue": "zero_bytes"},
            ],
        },
    }
    inv_file = tmp_path / "solapsvs-probe.json"
    inv_file.write_text(json.dumps(probe_json), encoding="utf-8")

    tokens, meta = media.load_solapsvs_inventory(inv_file)
    assert meta["loaded"] is True
    assert "qwen_image_edit_2511_fp8mixed.safetensors" in tokens
    assert "broken_zero.safetensors" not in tokens
    assert not any("flux.2-dev" in tok for tok in tokens)

    qwen_alias = media.resolve_alias("Qwen/Qwen-Image-Edit-2511")
    flux2_alias = media.resolve_alias("black-forest-labs/FLUX.2-dev")
    assert media.is_installed_on_solapsvs("Qwen/Qwen-Image-Edit-2511", qwen_alias, tokens) is True
    assert media.is_installed_on_solapsvs("black-forest-labs/FLUX.2-dev", flux2_alias, tokens) is False



def test_stepfun_publisher_org_handle_and_main_exit_code(monkeypatch, tmp_path, capsys):
    assert "stepfun-ai" in media.PUBLISHERS
    assert "StepFun" not in media.PUBLISHERS
    assert "stepfun-ai" in media.URLS
    assert "author=stepfun-ai" in media.URLS["stepfun-ai"]
    assert "StepFun" not in media.URLS

    classified = classify(_hf_model("stepfun-ai/NextStep-1.1"), "text-to-image")
    assert classified["evidence"] == "publisher"

    out_ok = tmp_path / "live.json"

    def all_feeds_ok(k, urls=media.URLS, errors=None):
        if k in media.UPDATES:
            return [{"html_url": f"https://github.com/example/{k}/releases/1"}]
        if k in media.HOSTED_URLS:
            return [
                {
                    "id": "openai/gpt-image-1.5",
                    "created": 1760000000,
                    "input_modalities": ["text", "image"],
                    "output_modalities": ["image"],
                }
            ]
        return [_hf_model("stepfun-ai/NextStep-1.1", pipeline_tag="text-to-image")]

    monkeypatch.setattr(media, "fetch", all_feeds_ok)
    monkeypatch.setattr("sys.argv", ["media_candidates.py", "--output", str(out_ok)])
    assert media.main() == 0
    report_ok = json.loads(out_ok.read_text(encoding="utf-8"))
    assert report_ok["network_status"] == "live"
    assert not any("stepfun-ai refresh failed" in w for w in report_ok["warnings"])
    capsys.readouterr()

    out_partial = tmp_path / "partial.json"

    def one_feed_missing(k, urls=media.URLS, errors=None):
        if k == "stepfun-ai":
            if errors is not None:
                errors[k] = "no matches"
            return []
        return all_feeds_ok(k, urls, errors)

    monkeypatch.setattr(media, "fetch", one_feed_missing)
    monkeypatch.setattr("sys.argv", ["media_candidates.py", "--output", str(out_partial)])
    assert media.main() == 1
    report_partial = json.loads(out_partial.read_text(encoding="utf-8"))
    assert report_partial["network_status"] == "partial"
    assert "stepfun-ai refresh failed (no matches)" in report_partial["warnings"]


def test_resolve_github_token_memoizes_and_skips_gh_cli_when_urlopen_mocked(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    media._GH_TOKEN_CACHE.clear()
    try:
        calls: list[bool] = []

        def fake_get_token(*, use_gh_cli: bool = True):
            calls.append(use_gh_cli)
            return ("gho_testtoken1234567890", "gh_cli") if use_gh_cli else (None, "unauthenticated")

        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.setattr(media, "get_github_token", fake_get_token)

        barrier = threading.Barrier(4)

        def _worker(_idx: int):
            barrier.wait(timeout=5)
            return media._resolve_github_token(use_gh_cli=True)

        with ThreadPoolExecutor(max_workers=4) as pool:
            concurrent_results = list(pool.map(_worker, range(4)))

        assert concurrent_results == [("gho_testtoken1234567890", "gh_cli")] * 4
        assert calls == [True]

        class _EmptyResp:
            status = 200
            headers = {"Content-Type": "application/json"}
            def read(self, n=-1): return b"[]"
            def geturl(self): return "https://api.github.com/repos/Comfy-Org/ComfyUI/releases?per_page=5"
            def __enter__(self): return self
            def __exit__(self, *a): return False

        monkeypatch.setattr(media, "urlopen", lambda req, timeout=10: _EmptyResp())
        media.fetch("comfyui", media.URLS, {})
        assert calls == [True, False]
    finally:
        media._GH_TOKEN_CACHE.clear()
