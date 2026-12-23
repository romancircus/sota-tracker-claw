from scripts.media_candidates import classify, discover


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
    from scripts import media_candidates as media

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
    from scripts import media_candidates as media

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
    import json
    from urllib.error import URLError

    from scripts import media_candidates as media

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
