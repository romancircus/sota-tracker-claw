"""Metadata-only discovery. No weights, remote code, prompts or production decisions."""

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
MEDIA = {
    "image-text-to-image": ["edit", "editorial", "anime"],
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
    "OpenMOSS-Team",
    "HiDream-ai",
    "meituan-longcat",
    "zai-org",
    "MiniMaxAI",
    "ideogram-ai",
    "krea",
    "Lightricks",
    "black-forest-labs",
    "Wan-AI",
    "Tongyi-MAI",
    "stabilityai",
    "tencent",
    "ByteDance",
}

RESEARCH = {
    **{
        task: pipeline
        for pipeline, tasks in MEDIA.items()
        for task in tasks
        if task != "multishot"
    },
    "llm": "text-generation",
    "tts": "text-to-speech",
    "stt": "automatic-speech-recognition",
}
TASKS = {**MEDIA, **{v: [k] for k, v in RESEARCH.items() if v not in MEDIA}}
SPECIALISTS = {
    "text-to-image": (
        "Qwen",
        "Tongyi-MAI",
        "OpenMOSS-Team",
        "black-forest-labs",
        "stabilityai",
        "meituan-longcat",
        "MiniMaxAI",
        "ideogram-ai",
        "krea",
        "zai-org",
    ),
    "image-to-image": ("Qwen", "black-forest-labs", "meituan-longcat"),
    "text-to-video": ("Wan-AI", "Lightricks", "tencent"),
    "image-to-video": ("Wan-AI", "Lightricks", "tencent"),
    "text-generation": ("Qwen", "mistralai", "deepseek-ai", "openai"),
    "text-to-speech": ("Qwen", "ResembleAI", "hexgrad"),
    "automatic-speech-recognition": ("openai", "Qwen", "nvidia"),
}
PUBLISHER_IDS = PUBLISHERS.union(*SPECIALISTS.values())


UPDATES = {
    "comfyui": "Comfy-Org/ComfyUI/releases",
    "diffusers": "huggingface/diffusers/releases",
    "workflows": "Comfy-Org/workflow_templates/commits",
    "community": "comfyanonymous/ComfyUI_examples/commits",
}
URLS = {
    k: f"https://huggingface.co/api/models?pipeline_tag={k}&sort=trendingScore&direction=-1&limit=25&full=true&cardData=true"
    for k in MEDIA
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


def fetch(k, urls=URLS):
    try:
        with urlopen(
            Request(urls[k], headers={"User-Agent": "media-discovery/1"}), timeout=12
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
    official = ident.split("/")[0] in PUBLISHER_IDS
    terms = license if isinstance(license, list) else [license]
    normalized = {str(t).strip().casefold() for t in terms}
    known = bool(normalized) and normalized.issubset(
        {"apache-2.0", "mit", "bsd-3-clause"}
    )
    license_name = str(card.get("license_name") or "").strip().casefold()
    # Flag custom terms for manual review. No commercial rights are inferred.
    restricted = "other" in normalized or any(
        token in term
        for term in normalized | {license_name}
        for token in (
            "non-commercial",
            "noncommercial",
            "-nc",
            "research",
            "community",
            "kommunity",
            "territor",
        )
    )
    if license_name and license_name not in normalized:
        known = False
    weights = any(
        f.get("rfilename", "").endswith((".safetensors", ".gguf"))
        for f in item.get("siblings", [])
    )
    files = {f.get("rfilename") for f in item.get("siblings", [])}
    # Require evidence of a packaged pipeline. A decoder can carry the same
    # task tag as an editor. Single-file weights require separate review.
    manifest = (
        "model_index.json"
        if pipeline in MEDIA and pipeline != "image-text-to-image"
        else "config.json"
    )
    return dict(
        manifest_listed=manifest in files,
        id=ident,
        tasks=TASKS[pipeline],
        released=item.get("createdAt"),
        date_basis="repository creation",
        license=license,
        license_name=license_name,
        gated=item.get("gated", False),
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


def pipeline_for(item):
    if item.get("pipeline_tag"):
        return item["pipeline_tag"]
    tags = item.get("tags") or []
    return next(
        (tag for tag in MEDIA if tag in tags),
        "image-to-image" if "image-editing" in tags else None,
    )


def task_research(task):
    """Query public metadata only. Never send a project name or prompt."""
    pipeline = RESEARCH[task]
    params = {
        "pipeline_tag": pipeline,
        "sort": "createdAt",
        "direction": -1,
        "limit": 30,
        "full": "true",
        "cardData": "true",
    }
    base = "https://huggingface.co/api/models?"
    urls = {
        tag: base + urlencode({**params, "pipeline_tag": tag, "sort": "trendingScore"})
        for tag, tasks in TASKS.items()
        if task in tasks
    }
    if "image-text-to-image" in urls:
        urls["HiDream-ai"] = base + urlencode(
            {**params, "author": "HiDream-ai", "pipeline_tag": "image-text-to-image"}
        )
    if task == "edit":
        urls["image-editing"] = base + urlencode(
            {
                k: v
                for k, v in {
                    **params,
                    "filter": "image-editing",
                    "sort": "trendingScore",
                }.items()
                if k != "pipeline_tag"
            }
        )
    for name in SPECIALISTS[pipeline]:
        urls[name] = base + urlencode({**params, "author": name})
    with ThreadPoolExecutor(max_workers=4) as pool:
        feeds = dict(zip(urls, pool.map(lambda name: fetch(name, urls), urls)))
    leads = {}
    warnings = []
    for source, entries in feeds.items():
        if not entries:
            warnings.append(f"{source} unavailable or no matches")
        for item in entries:
            try:
                tag = pipeline_for(item)
                if task not in TASKS.get(tag, ()):
                    continue
                row = classify(item, tag)
                ident = row["id"]
                if (
                    not re.fullmatch(
                        r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", ident
                    )
                    or not re.fullmatch(r"[a-f0-9]{40}", row["revision"] or "")
                    or not row["manifest_listed"]
                    or not row["checkpoint_listed"]
                ):
                    continue
                row["card"] = row["source"] + "/blob/" + row["revision"] + "/README.md"
                leads[ident] = row
            except (AttributeError, KeyError, TypeError):
                warnings.append(f"{source} invalid entry")
    ranked = sorted(
        leads.values(),
        key=lambda row: (
            row["evidence"] == "publisher",
            row["license_class"] == "open-weight",
            str(row["released"] or ""),
        ),
        reverse=True,
    )
    selected = {}
    for row in ranked:
        selected.setdefault(row["id"].split("/")[0], row)
    checked = datetime.now(timezone.utc).isoformat()
    for row in selected.values():
        row["observed"] = checked
    return {
        "task": task,
        "checked_at": checked if any(feeds.values()) else None,
        "network_status": (
            "offline" if not any(feeds.values()) else "partial" if warnings else "live"
        ),
        "authority": "research only",
        "sources": urls,
        "warnings": warnings,
        "candidates": list(selected.values())[:5],
        "limits": "Sample of recent repositories with weights and a pipeline or model config. No ranking of quality, rights clearance or local runtime proof.",
    }


def discover(export, feeds, previous):
    checked = datetime.now(timezone.utc).isoformat()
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
        # A tracker export must never replace a more specific publisher revision.
        if rows.get(m["id"], {}).get("revision"):
            continue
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
    for source in [*MEDIA, *sorted(PUBLISHERS)]:
        for item in feeds.get(source, []):
            pipeline = source if source in MEDIA else pipeline_for(item)
            if pipeline not in MEDIA:
                continue
            try:
                candidate = classify(item, pipeline)
                candidate["observed"] = checked
                prior = rows.get(candidate["id"])
                if (
                    prior
                    and prior.get("observed") == checked
                    and prior.get("revision") == candidate.get("revision")
                ):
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
        checked_at=checked
        if any(feeds.get(k) for k in [*MEDIA, *PUBLISHERS])
        else previous.get("checked_at"),
        network_status="live"
        if all(feeds.get(k) for k in URLS)
        else "partial"
        if any(feeds.values())
        else "offline",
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
    p.add_argument(
        "--task",
        choices=sorted(RESEARCH),
        help="live research to stdout without changing the daily feed",
    )
    p.add_argument(
        "--offline",
        action="store_true",
        help="report cache age without connecting or updating",
    )
    args = p.parse_args()
    path = args.output
    if args.task and not args.offline:
        report = task_research(args.task)
        if report["network_status"] != "offline":
            print(json.dumps(report, indent=2))
            return 0 if report["candidates"] else 1
    try:
        previous = json.loads(path.read_bytes()) if path.exists() else {}
    except (OSError, ValueError):
        previous = {}
    feeds = {}
    if not args.offline and not args.task:
        with ThreadPoolExecutor(max_workers=4) as pool:
            feeds = dict(zip(URLS, pool.map(fetch, URLS)))
    if not any(feeds.get(k) for k in [*MEDIA, *PUBLISHERS]):
        print(
            json.dumps(
                dict(
                    network_status="offline",
                    authority="research only",
                    attempted_at=datetime.now(timezone.utc).isoformat(),
                    task=args.task,
                    checked_at=previous.get("checked_at"),
                    cache=str(path),
                    candidates=[],
                    warnings=[
                        "No live model metadata. Cache unverified. Check local incumbent only."
                    ],
                )
            )
        )
        return 0 if args.offline else 1
    try:
        export = json.loads((ROOT / "data/sota_export.json").read_bytes())
    except (OSError, ValueError):
        export = {"models": [], "exported_at": None}
    report = discover(export, feeds, previous)
    if not export["exported_at"]:
        report["warnings"].append("tracker export unavailable")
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
