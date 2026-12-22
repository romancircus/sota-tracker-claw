"""Metadata-only discovery. No weights, remote code, prompts or production decisions."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
TASKS = {
    "text-to-image": ["photo", "editorial", "product", "anime"],
    "image-to-image": ["edit"],
    "text-to-video": ["t2v", "multishot"],
    "image-to-video": ["i2v", "multishot"],
}
EXPORT = {
    "image_gen": "text-to-image",
    "image_edit": "image-to-image",
    "video": "text-to-video",
}
PUBLISHERS = {
    "Qwen",
    "Lightricks",
    "black-forest-labs",
    "Wan-AI",
    "Tongyi-MAI",
    "stabilityai",
    "tencent",
    "ByteDance",
}
UPDATES = {
    "comfyui": "Comfy-Org/ComfyUI/releases",
    "diffusers": "huggingface/diffusers/releases",
    "workflows": "Comfy-Org/workflow_templates/commits",
    "community": "comfyanonymous/ComfyUI_examples/commits",
}
URLS = {
    k: f"https://huggingface.co/api/models?pipeline_tag={k}&sort=createdAt&direction=-1&limit=25&full=true&cardData=true"
    for k in TASKS
}
URLS.update(
    {k: "https://api.github.com/repos/" + v + "?per_page=5" for k, v in UPDATES.items()}
)

URLS.update(
    {
        publisher: f"https://huggingface.co/api/models?author={publisher}&sort=createdAt&direction=-1&limit=30&full=true&cardData=true"
        for publisher in sorted(PUBLISHERS)
    }
)


def fetch(k):
    try:
        with urlopen(
            Request(URLS[k], headers={"User-Agent": "media-discovery/1"}), timeout=12
        ) as r:
            items = json.loads(r.read(5000000))
            if not isinstance(items, list) or not items:
                raise ValueError()
            return items
    except (OSError, ValueError):
        return []


def classify(item, pipeline):
    card = item.get("cardData") or {}
    license = card.get("license") or next(
        (s[8:] for s in item.get("tags", []) if s.startswith("license:")), "unknown"
    )
    ident = item["id"]
    official = ident.split("/")[0] in PUBLISHERS
    terms = license if isinstance(license, list) else [license]
    normalized = {str(t).strip().casefold() for t in terms}
    known = bool(normalized) and normalized.issubset(
        {"apache-2.0", "mit", "bsd-3-clause"}
    )
    restricted = any(
        "non-commercial" in t or "noncommercial" in t or "-nc" in t for t in normalized
    )
    weights = any(
        f.get("rfilename", "").endswith((".safetensors", ".gguf"))
        for f in item.get("siblings", [])
    )
    return dict(
        id=ident,
        tasks=TASKS[pipeline],
        released=item.get("createdAt"),
        date_basis="repository creation",
        license=license,
        license_class="restricted"
        if item.get("gated") or restricted
        else "open-weight"
        if known and weights
        else "unknown",
        commercial="review required",
        resources=card.get("hardware", "unknown"),
        compatibility=item.get("library_name", "unknown"),
        revision=item.get("sha"),
        checkpoint_listed=weights,
        evidence="publisher" if official else "community",
        source="https://huggingface.co/" + ident,
        downloads=item.get("downloads", 0),
    )


def discover(export, feeds, previous):
    warnings = [f"{k} refresh failed" for k in URLS if not feeds.get(k)]
    updates = {
        k: [r["html_url"] for r in feeds.get(k, []) if "html_url" in r] for k in UPDATES
    }
    rows = {r["id"]: r for r in previous.get("candidates", [])}
    for m in export["models"]:
        if m["category"] not in EXPORT:
            continue
        try:
            metrics = json.loads(m.get("metrics") or "{}")
        except ValueError:
            metrics = {}
        rows[m["id"]] = dict(
            id=m["id"],
            tasks=TASKS[EXPORT[m["category"]]],
            released=m.get("release_date"),
            date_basis="tracker",
            license=metrics.get("license", "unknown"),
            license_class="unknown",
            commercial="review required",
            resources=metrics.get("vram", "unknown"),
            compatibility="unknown",
            evidence="tracker" if m.get("source_url") else "unsourced",
            source=m.get("source_url"),
            observed=m.get("last_updated"),
        )
    for source in [*TASKS, *sorted(PUBLISHERS)]:
        for item in feeds.get(source, []):
            pipeline = source if source in TASKS else item.get("pipeline_tag")
            if pipeline not in TASKS:
                continue
            try:
                candidate = classify(item, pipeline)
                prior = rows.get(candidate["id"])
                if prior and prior.get("revision") == candidate.get("revision"):
                    candidate["tasks"] = sorted(
                        set(prior["tasks"]).union(candidate["tasks"])
                    )
                rows[candidate["id"]] = candidate
            except (KeyError, TypeError, AttributeError):
                warnings.append(f"invalid {pipeline} entry")

    def rank(c):
        return (
            c["evidence"] == "publisher",
            bool(c.get("checkpoint_listed")),
            c["license_class"] in ("open-weight", "open-source"),
            bool(c["source"]),
            c.get("released") or "",
            c.get("downloads") or 0,
        )

    ranked = sorted(rows.values(), key=rank, reverse=True)
    ranked = [
        c for c in ranked if c["evidence"] in {"publisher", "tracker", "unsourced"}
    ] + [c for c in ranked if c["evidence"] == "community"][:500]
    ranked.sort(key=rank, reverse=True)
    if any(c["evidence"] == "unsourced" for c in ranked):
        warnings.append("tracker entries lack primary sources")
    return dict(
        checked_at=datetime.now(timezone.utc).isoformat(),
        warnings=warnings,
        candidates=ranked,
        updates=updates,
        exported_at=export["exported_at"],
        authority="research only",
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "--output", type=Path, default=Path.home() / ".cache/mmfx/candidates.json"
    )
    args = p.parse_args()
    path = args.output
    previous = json.loads(path.read_bytes()) if path.exists() else {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        feeds = dict(zip(URLS, pool.map(fetch, URLS)))
    report = discover(
        json.loads((ROOT / "data/sota_export.json").read_bytes()), feeds, previous
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2))
    tmp.replace(path)
    for warning in set(report["warnings"]):
        print("::warning::" + warning)
    print(len(report["candidates"]), "research candidates")
    return int(any(not feed for feed in feeds.values()))


if __name__ == "__main__":
    raise SystemExit(main())
