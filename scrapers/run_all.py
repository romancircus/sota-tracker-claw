#!/usr/bin/env python3
"""
Unified SOTA data scraper.

Runs reliable benchmark fetchers (LMArena HF leaderboard dataset, Artificial Analysis,
HuggingFace) and updates the database with fresh data. Civitai is explicitly retired
from SOTA ranking (never permitted to set is_sota=1 on INSERT or UPDATE).

Usage:
    python scrapers/run_all.py           # Run all scrapers
    python scrapers/run_all.py --export  # Also export to JSON/CSV
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

# Add parent to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

PROJECT_DIR = Path(__file__).parent.parent
DB_PATH = PROJECT_DIR / "data" / "sota.db"
DATA_DIR = PROJECT_DIR / "data"

from scripts._http_transport import MAX_JSON_BYTES, http_get_json
from utils.db import get_db_context
from utils.models import normalize_model_id

LMARENA_HF_ALLOWED_HOSTS = frozenset({"datasets-server.huggingface.co"})
LMARENA_HF_CONFIGS: tuple[tuple[str, str], ...] = (
    ("text", "llm_api"),
    ("text_to_image", "image_gen"),
    ("image_edit", "image_edit"),
    ("text_to_video", "video"),
    ("image_to_video", "video"),
)


def fetch_lmarena_hf_dataset(limit_per_config: int = 50) -> dict[str, Any]:
    """Fetch live zero-auth LMArena rankings from Hugging Face Datasets Server."""
    models: list[dict[str, Any]] = []
    config_counts: dict[str, int] = {}
    errors: list[str] = []
    scraped_at = datetime.now(timezone.utc).isoformat()

    for config_name, category in LMARENA_HF_CONFIGS:
        query = urlencode(
            {
                "dataset": "lmarena-ai/leaderboard-dataset",
                "config": config_name,
                "split": "latest",
                "offset": 0,
                "length": min(max(1, int(limit_per_config)), 100),
            }
        )
        url = f"https://datasets-server.huggingface.co/rows?{query}"
        try:
            payload = http_get_json(
                url,
                max_bytes=MAX_JSON_BYTES,
                allowed_hosts=LMARENA_HF_ALLOWED_HOSTS,
                user_agent="sota-tracker-scraper/2 (read-only metadata)",
            )
            rows = payload.get("rows") if isinstance(payload, dict) else None
            if not isinstance(rows, list) or not rows:
                errors.append(f"{config_name}: empty response")
                config_counts[config_name] = 0
                continue
            added = 0
            for wrapped in rows:
                row = wrapped.get("row", wrapped) if isinstance(wrapped, dict) else {}
                if not isinstance(row, dict):
                    continue
                if row.get("category") not in (None, "", "overall"):
                    continue
                name = row.get("model_name")
                rating = row.get("rating")
                if not isinstance(name, str) or not isinstance(rating, (int, float)):
                    continue
                lic = str(row.get("license") or "unknown")
                is_open = lic.strip().casefold() != "proprietary"
                models.append(
                    {
                        "rank": row.get("rank"),
                        "name": name,
                        "elo": round(float(rating), 2),
                        "category": category,
                        "is_open_source": is_open,
                        "metrics": {
                            "elo": round(float(rating), 2),
                            "rating": round(float(rating), 2),
                            "rating_lower": row.get("rating_lower"),
                            "rating_upper": row.get("rating_upper"),
                            "license": lic,
                            "organization": row.get("organization"),
                            "lmarena_config": config_name,
                            "leaderboard_publish_date": row.get(
                                "leaderboard_publish_date"
                            ),
                        },
                    }
                )
                added += 1
            config_counts[config_name] = added
        except Exception as exc:
            errors.append(f"{config_name}: {exc}")
            config_counts[config_name] = 0

    result: dict[str, Any] = {
        "source": "lmarena_hf",
        "dataset": "lmarena-ai/leaderboard-dataset",
        "scraped_at": scraped_at,
        "model_count": len(models),
        "config_counts": config_counts,
        "models": models,
    }
    if errors:
        result["errors"] = errors
    if models:
        try:
            (DATA_DIR / "lmarena_latest.json").write_text(
                json.dumps(result, indent=2), encoding="utf-8"
            )
        except OSError:
            pass
    return result


def update_models_from_scrape(scraped_data: dict[str, Any], source: str) -> int:
    """
    Update database with scraped data.

    Merges with existing data — never overwrites 'manual' entries, and NEVER allows
    Civitai INSERT or UPDATE to set is_sota=1.
    """
    models = scraped_data.get("models", [])
    if not models:
        print(f"  No models to update from {source}")
        return 0

    is_civitai = str(source).strip().casefold() == "civitai"
    updated = 0
    inserted = 0

    with get_db_context(DB_PATH) as db:
        # Enforce retirement invariant: no Civitai row may remain is_sota=1 or hold sota_rank.
        db.execute("UPDATE models SET is_sota = 0, sota_rank = NULL WHERE source = 'civitai'")

        for model in models:
            if not isinstance(model, dict) or "name" not in model:
                print("  Warning: Skipping model without name field")
                continue

            model_id = normalize_model_id(model["name"])

            existing = db.execute(
                "SELECT id, source, is_sota FROM models WHERE id = ?", (model_id,)
            ).fetchone()

            if existing:
                if existing["source"] in ["auto", source]:
                    existing_metrics_row = db.execute(
                        "SELECT metrics FROM models WHERE id = ?", (model_id,)
                    ).fetchone()
                    existing_metrics: dict[str, Any] = {}
                    if existing_metrics_row and existing_metrics_row[0]:
                        try:
                            existing_metrics = json.loads(existing_metrics_row[0])
                        except json.JSONDecodeError:
                            pass

                    if model.get("elo") is not None:
                        existing_metrics["elo"] = model["elo"]
                    existing_metrics["scraped_from"] = source
                    existing_metrics["scraped_at"] = scraped_data.get("scraped_at")
                    for key in [
                        "rating",
                        "downloads",
                        "base_model",
                        "license",
                        "lmarena_config",
                        "leaderboard_publish_date",
                    ]:
                        if (
                            key in model.get("metrics", {})
                            and model["metrics"][key] is not None
                        ):
                            existing_metrics[key] = model["metrics"][key]

                    if is_civitai:
                        # Civitai is retired from SOTA ranking: force is_sota=0 and never assign sota_rank.
                        db.execute(
                            """
                            UPDATE models
                            SET is_sota = 0,
                                sota_rank = NULL,
                                metrics = ?,
                                last_updated = ?,
                                source = ?
                            WHERE id = ?
                            """,
                            (
                                json.dumps(existing_metrics),
                                datetime.now(timezone.utc).isoformat(),
                                source,
                                model_id,
                            ),
                        )
                    else:
                        db.execute(
                            """
                            UPDATE models
                            SET sota_rank = ?,
                                metrics = ?,
                                last_updated = ?,
                                source = ?
                            WHERE id = ?
                            """,
                            (
                                model.get("rank"),
                                json.dumps(existing_metrics),
                                datetime.now(timezone.utc).isoformat(),
                                source,
                                model_id,
                            ),
                        )
                    updated += 1
            else:
                # Civitai models are retired from SOTA ranking: is_sota is ALWAYS 0.
                is_sota = 0 if is_civitai else 1
                sota_rank = None if is_civitai else model.get("rank")
                metrics_payload: dict[str, Any] = {
                    "elo": model.get("elo"),
                    "notes": f"Auto-scraped from {source}"
                    + (" (Retired from SOTA ranking)" if is_civitai else ""),
                    "scraped_from": source,
                    "scraped_at": scraped_data.get("scraped_at"),
                }
                if isinstance(model.get("metrics"), dict):
                    for k, v in model["metrics"].items():
                        if v is not None and k not in metrics_payload:
                            metrics_payload[k] = v

                db.execute(
                    """
                    INSERT INTO models (id, name, category, is_open_source, is_sota, sota_rank, metrics, last_updated, source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        model_id,
                        model["name"],
                        model.get("category", "llm_api"),
                        model.get("is_open_source", True),
                        is_sota,
                        sota_rank,
                        json.dumps(metrics_payload),
                        datetime.now(timezone.utc).isoformat(),
                        source,
                    ),
                )
                inserted += 1

        db.commit()

    print(f"  Updated {updated}, inserted {inserted} models from {source}")
    return updated + inserted


def update_cache_status(
    category: str, source: str, success: bool, error: str | None = None
) -> None:
    """Update cache status table."""
    with get_db_context(DB_PATH) as db:
        db.execute(
            """
            INSERT OR REPLACE INTO cache_status (category, last_fetched, fetch_source, fetch_success, error_message)
            VALUES (?, ?, ?, ?, ?)
            """,
            (category, datetime.now(timezone.utc).isoformat(), source, success, error),
        )
        db.commit()


def export_to_json() -> Path:
    """Export all SOTA data to JSON (excluding retired Civitai entries)."""
    with get_db_context(DB_PATH) as db:
        rows = db.execute(
            """
            SELECT * FROM models
            WHERE is_sota = 1 AND COALESCE(source, '') != 'civitai'
            ORDER BY category, sota_rank
            """
        ).fetchall()
        models = [dict(row) for row in rows]

    output = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "model_count": len(models),
        "models": models,
    }

    output_path = DATA_DIR / "sota_export.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2)

    print(f"Exported {len(models)} models to {output_path}")
    return output_path


def export_to_csv() -> Path:
    """Export all SOTA data to CSV (excluding retired Civitai entries)."""
    with get_db_context(DB_PATH) as db:
        rows = db.execute(
            """
            SELECT id, name, category, is_open_source, sota_rank, release_date, source, last_updated
            FROM models
            WHERE is_sota = 1 AND COALESCE(source, '') != 'civitai'
            ORDER BY category, sota_rank
            """
        ).fetchall()

    output_path = DATA_DIR / "sota_export.csv"
    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "id",
                "name",
                "category",
                "is_open_source",
                "sota_rank",
                "release_date",
                "source",
                "last_updated",
            ]
        )
        for row in rows:
            writer.writerow(list(row))

    print(f"Exported {len(rows)} models to {output_path}")
    return output_path


def run_all_scrapers(export: bool = False, fail_on_empty_core: bool = True) -> dict[str, Any]:
    """Run core benchmark fetchers and update database. Civitai is retired from SOTA ranking."""
    print(f"=== SOTA Tracker Scraper Run: {datetime.now(timezone.utc).isoformat()} ===\n")

    results: dict[str, Any] = {}

    # 1. LMArena via official Hugging Face Datasets Server (zero-auth, no Cloudflare block)
    print("1. Fetching LMArena HF leaderboard-dataset (text, t2i, edit, t2v, i2v)...")
    try:
        lm_result = fetch_lmarena_hf_dataset(limit_per_config=50)
        results["lmarena_hf"] = lm_result
        if lm_result.get("models"):
            update_models_from_scrape(lm_result, "lmarena_hf")
            for cat in ("llm_api", "image_gen", "image_edit", "video"):
                update_cache_status(cat, "lmarena_hf", True)
            print(
                f"   SUCCESS: {lm_result['model_count']} models fetched "
                f"({lm_result.get('config_counts')})\n"
            )
        else:
            err = "; ".join(lm_result.get("errors") or ["No models returned"])
            update_cache_status("llm_api", "lmarena_hf", False, err)
            print(f"   FAILED: {err}\n")
    except Exception as exc:
        print(f"   ERROR: {exc}\n")
        results["lmarena_hf"] = {"source": "lmarena_hf", "error": str(exc), "models": []}
        update_cache_status("llm_api", "lmarena_hf", False, str(exc))

    # 2. HuggingFace (Open LLM Leaderboard + Trending)
    print("2. Fetching HuggingFace data...")
    try:
        from fetchers.huggingface import HuggingFaceFetcher

        hf = HuggingFaceFetcher()
        result_llm = hf.fetch_llm_leaderboard()
        if result_llm:
            result = {
                "models": result_llm,
                "model_count": len(result_llm),
                "scraped_at": datetime.now(timezone.utc).isoformat(),
            }
            update_models_from_scrape(result, "huggingface")
            update_cache_status("llm_local", "huggingface", True)
            results["hf_llm"] = result
            print(f"   SUCCESS: {len(result_llm)} local LLMs fetched")

        result_embed = hf.fetch_trending_models(task="feature-extraction", limit=10)
        if result_embed:
            for m in result_embed:
                m["category"] = "embeddings"
            result = {
                "models": result_embed,
                "model_count": len(result_embed),
                "scraped_at": datetime.now(timezone.utc).isoformat(),
            }
            update_models_from_scrape(result, "huggingface")
            results["hf_embed"] = result
            print(f"   SUCCESS: {len(result_embed)} embeddings fetched\n")
    except Exception as exc:
        print(f"   ERROR: {exc}\n")
        update_cache_status("llm_local", "huggingface", False, str(exc))

    # Ensure retired Civitai entries are never marked is_sota=1 or ranked in the DB.
    with get_db_context(DB_PATH) as db:
        db.execute("UPDATE models SET is_sota = 0, sota_rank = NULL WHERE source = 'civitai'")
        db.commit()

    print("=== Summary ===")
    for source, result in results.items():
        status = "OK" if result.get("models") else "FAILED"
        count = result.get("model_count", 0)
        print(f"  {source}: {status} ({count} models)")

    if export:
        print("\n=== Exporting Data ===")
        export_to_json()
        export_to_csv()

    core_count = len((results.get("lmarena_hf") or {}).get("models") or [])
    if fail_on_empty_core and core_count == 0:
        raise RuntimeError(
            "Core LMArena HF leaderboard fetch returned 0 models — refusing silent success"
        )

    print(f"\nCompleted at {datetime.now(timezone.utc).isoformat()}")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run SOTA data scrapers")
    parser.add_argument(
        "--export", action="store_true", help="Export to JSON/CSV after scraping"
    )
    args = parser.parse_args()

    try:
        run_all_scrapers(export=args.export, fail_on_empty_core=True)
    except RuntimeError as err:
        print(f"FATAL: {err}", file=sys.stderr)
        raise SystemExit(1)
