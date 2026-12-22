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
