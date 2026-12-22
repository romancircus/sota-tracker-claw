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
