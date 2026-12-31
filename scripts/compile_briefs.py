#!/usr/bin/env python3
"""Compile live SOTA discovery + versioned prompt guides + solapsvs inventory
into ultra-dense (<2.5 KB) pre-joined decision cards and a fail-closed policy index.

Stdlib-only, Python >= 3.9 compatible. Atomic writes only on validated success;
on failure, preserves existing compiled artifacts and records .refresh-error.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import media_candidates as mc  # noqa: E402
import prompt_guides as pg  # noqa: E402

CARD_MAX_BYTES = 2499
DEFAULT_MAX_AGE_HOURS = 36
DEFAULT_TASKS: tuple[str, ...] = tuple(sorted(mc.RESEARCH.keys()))

# Domains and pricing tokens that must NEVER appear in any *.private.* compiled artifact.
HOSTED_FORBIDDEN_DOMAINS: tuple[str, ...] = (
    "openrouter.ai",
    "fal.ai",
    "aistudio.google.com",
    "developers.openai.com",
    "docs.bfl.ai",
    "docs.dev.runwayml.com",
    "docs.midjourney.com",
    "kling.ai",
    "developer.ideogram.ai",
    "docs.recraft.ai",
    "reve.art",
)
_HOSTED_PRICE_RE = re.compile(r"\$\s*\d+(?:\.\d+)?(?:/(?:img|tok|s|sec|min|1k))?", re.IGNORECASE)
_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _slug_for(canonical_id: str) -> str:
    return _SLUG_RE.sub("__", canonical_id).strip("_")


_TRAILING_DANGLING_WORDS = frozenset(
    {"a", "an", "and", "as", "assuming", "at", "by", "exact", "for", "from", "in", "of", "on", "or", "stating", "supports", "the", "to", "via", "vs", "with"}
)


def _complete_sentence(text: str, max_chars: int) -> str:
    """Return a clean, complete sentence/clause <= max_chars with zero mid-word or dangling-paren cuts."""
    s = " ".join(str(text or "").split()).strip()
    if not s:
        return ""
    if len(s) <= max_chars:
        return s if s[-1] in ".!)" else s + "."
    # Prefer breaking at an existing sentence or clause boundary.
    piece = ""
    for sep in (". ", "; ", " — ", " - ", ", "):
        idx = s.rfind(sep, 0, max_chars)
        if idx >= int(max_chars * 0.4):
            piece = s[:idx].rstrip(" ,;:-(")
            break
    if not piece:
        piece = s[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:-(")
    if not piece:
        piece = s[: max_chars - 1]
    # Close or drop any dangling unclosed parenthetical clause.
    while piece.count("(") > piece.count(")"):
        cut = piece.rfind("(")
        if cut >= 12:
            piece = piece[:cut].rstrip(" ,;:-")
        else:
            piece = piece.replace("(", "")
            break
    # Drop trailing dangling prepositions/conjunctions.
    words = piece.split()
    while len(words) > 4 and words[-1].rstrip(",;:-").casefold() in _TRAILING_DANGLING_WORDS:
        words.pop()
    piece = " ".join(words).rstrip(" ,;:-(")
    if "(" in piece and piece.count("(") > piece.count(")"):
        piece = piece[:piece.rfind("(")].rstrip(" ,;:-")
    return piece if piece.endswith((".", "!", ")")) else piece + "."


def _short_price(c: dict[str, Any]) -> str:
    p = c.get("pricing") or {}
    if isinstance(p, dict):
        if p.get("summary"):
            m = re.findall(r"\$[0-9.]+", str(p["summary"]))
            if m:
                return "/".join(m[:3])
        if p.get("image_output"):
            return f"${p['image_output']}/tok"
        if p.get("per_second_720p") and p.get("per_second_1080p"):
            return f"${float(p['per_second_720p']):.3f}/${float(p['per_second_1080p']):.3f}/s"
        if p.get("per_second_1080p"):
            return f"${float(p['per_second_1080p']):.3f}/s"
        if p.get("per_second"):
            return f"${p['per_second']}/s"
    aa = (c.get("benchmarks") or {}).get("artificial_analysis") or {}
    if aa.get("price_per_1k_images_usd"):
        return f"~${float(aa['price_per_1k_images_usd']) / 1000.0:.3f}/img"
    if aa.get("price_per_min_usd"):
        return f"~${float(aa['price_per_min_usd']) / 60.0:.3f}/s"
    return "n/a"


def _short_elo(c: dict[str, Any]) -> str:
    b = c.get("benchmarks") or {}
    parts: list[str] = []
    lm = b.get("lmarena")
    if isinstance(lm, dict) and lm.get("elo") is not None:
        rk = f"#{lm['rank']}" if lm.get("rank") else ""
        parts.append(f"LM {round(float(lm['elo']))}{rk}")
    aa = b.get("artificial_analysis")
    if isinstance(aa, dict) and aa.get("elo") is not None:
        rk = f"#{aa['rank']}" if aa.get("rank") else ""
        parts.append(f"AA {round(float(aa['elo']))}{rk}")
    return "/".join(parts) or "-"


def _short_vram(c: dict[str, Any]) -> str:
    v = c.get("vram_receipt") or {}
    if isinstance(v, dict) and v.get("vram_status") == "measured_fits" and v.get("peak_vram_gib"):
        q = v.get("quantization") or ""
        return f"{v['peak_vram_gib']}GiB({q})" if q else f"{v['peak_vram_gib']}GiB"
    return "unmeasured"


def _short_lic(c: dict[str, Any]) -> str:
    raw = str(c.get("license_name") or c.get("license_class") or "unknown")
    abbrevs = {
        "minimax-h3-image-community-license-agreement": "minimax-comm",
        "minimax-h3-community-license-agreement": "minimax-comm",
        "tencent-hunyuan-community": "hunyuan-comm",
        "flux-kommunity-license": "flux-komm",
        "open-weight": "permissive",
    }
    return abbrevs.get(raw.casefold(), raw[:18])


def _compact_guide_snippet(entry: dict[str, Any], *, rule_max: int = 92, pit_max: int = 86) -> dict[str, Any]:
    rules = entry.get("prompt_rules") or []
    pitfalls = entry.get("runtime_pitfalls") or []
    r1 = _complete_sentence(entry.get("quick_rule") or (rules[0] if rules else ""), rule_max)
    pit = _complete_sentence(entry.get("quick_pitfall") or (pitfalls[0] if pitfalls else ""), pit_max)
    out: dict[str, Any] = {"id": entry["canonical_id"]}
    if r1:
        out["rule"] = r1
    if pit:
        out["pitfall"] = pit
    return out


def _git_head_sha(repo_dir: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
            shell=False,
        )
        sha = (proc.stdout or "").strip()
        if proc.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", sha):
            return sha
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _oldest_verified_at(reg: dict[str, Any], snapshot: dict[str, Any]) -> str:
    dates: list[str] = []
    snap_v = snapshot.get("verified_at")
    if isinstance(snap_v, str) and snap_v:
        dates.append(snap_v[:10])
    reg_v = reg.get("verified_at")
    if isinstance(reg_v, str) and reg_v:
        dates.append(reg_v[:10])
    for m in reg.get("models") or []:
        mv = m.get("verified_at")
        if isinstance(mv, str) and mv:
            dates.append(mv[:10])
    return min(dates) if dates else datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _render_card_pair(
    task: str,
    privacy: str,
    *,
    compiled_at: str,
    compiled_epoch: int,
    max_age_hours: int,
    network_status: str,
    inv_at: str | None,
    open_comm: list[dict[str, Any]],
    open_rest: list[dict[str, Any]],
    closed: list[dict[str, Any]],
    direct_only: list[dict[str, Any]],
    techs: list[str],
    inline_guides: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    def _strip_g(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{k: v for k, v in r.items() if k != "g"} for r in rows]

    card_json: dict[str, Any] = {
        "schema": "sota-brief/1",
        "task": task,
        "privacy": privacy,
        "compiled_at": compiled_at,
        "compiled_epoch": compiled_epoch,
        "max_age_hours": max_age_hours,
        "network_status": network_status,
        "gpu_mutex": "LIVE_CHECK_REQUIRED",
        "host_gpu": "solapsvs:RTX5090-32GB",
        "solapsvs_inv_at": inv_at,
        "open_commercial_candidates": _strip_g(open_comm),
        "open_frontier_restricted_candidates": _strip_g(open_rest),
        "techniques": techs,
        "guides": inline_guides,
        "exclude": ["FLUX.1-dev", "IP-Adapter", "Redux", "BAGEL", "OmniGen2", "SDXL", "SVD"],
    }
    if privacy == "public":
        card_json["closed_source_candidates"] = _strip_g(closed)
        if direct_only:
            card_json["direct_only_candidates"] = direct_only
    else:
        card_json["closed_source_candidates"] = []
        card_json["direct_only_candidates"] = []
        card_json["privacy_gate"] = "100% local open-weight on solapsvs; zero external API upload."

    inv_label = inv_at or "none"
    lines = [
        f"# SOTA Brief {task} ({privacy}) | {compiled_at} | ttl={max_age_hours}h | epoch={compiled_epoch} | net={network_status}",
        f"Host: solapsvs RTX 5090 32GB (inv {inv_label}; gpu_mutex: LIVE_CHECK_REQUIRED before render)",
    ]
    if privacy == "private":
        lines.append("PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.")
    if open_comm:
        lines.append("## Open-Commercial (local)")
        for r in open_comm:
            inst = "INSTALLED" if r["inst"] else "not-inst"
            lines.append(
                f"- {r['id']}@{r['rev']} | {r['elo']} | {r['lic']} | {inst} | VRAM:{r['vram']} | comfy:{r['comfy']}"
            )
    if open_rest:
        lines.append("## Open-Frontier (restricted)")
        for r in open_rest:
            inst = "INSTALLED" if r["inst"] else "not-inst"
            lines.append(
                f"- {r['id']}@{r['rev']} | {r['elo']} | {r['lic']} | {inst} | VRAM:{r['vram']}"
            )
    if privacy == "public" and closed:
        lines.append("## Closed / Hosted")
        for r in closed:
            lines.append(f"- {r['id']} | {r['elo']} | {r['price']}")
        if direct_only:
            lines.append("- Direct-only: " + ", ".join(f"{d['id']} ({d['elo']})" for d in direct_only))
    if techs:
        lines.append("## Techniques")
        for t in techs:
            lines.append(f"- {t}")
    if inline_guides:
        lines.append("## Inline Prompt Rules")
        for g in inline_guides:
            ptxt = f" Pitfall: {g['pitfall']}" if g.get("pitfall") else ""
            lines.append(f"- {g['id']}: {g.get('rule', '')}{ptxt}")
    lines.append("Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.")
    return "\n".join(lines) + "\n", card_json


def compile_task_card(
    task: str,
    privacy: str,
    raw_report: dict[str, Any],
    *,
    compiled_at: str,
    compiled_epoch: int,
    max_age_hours: int,
    inv_tokens: set[str],
    inv_at: str | None,
    reg_by_id: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Build strictly <2.5 KB .md and .json decision cards from a privacy-filtered AST."""
    network_status = str(raw_report.get("network_status") or "live")

    def _pack_open(c: dict[str, Any]) -> dict[str, Any]:
        alias = mc.resolve_alias(c["id"])
        installed = (
            mc.is_installed_on_solapsvs(c["id"], alias, inv_tokens)
            if inv_tokens
            else bool(c.get("installed_on_solapsvs"))
        )
        return {
            "id": c["id"],
            "rev": str(c.get("revision") or ""),
            "lic": _short_lic(c),
            "elo": _short_elo(c),
            "inst": installed,
            "vram": _short_vram(c),
            "comfy": len(c.get("comfy_templates") or []),
            "g": c.get("prompt_guide_id") or (alias.get("prompt_guide_id") if isinstance(alias, dict) else None),
        }

    open_comm_full = [_pack_open(c) for c in (raw_report.get("open_commercial_candidates") or [])[:3]]
    open_rest_full = [_pack_open(c) for c in (raw_report.get("open_frontier_restricted_candidates") or [])[:2]]

    closed_full: list[dict[str, Any]] = []
    direct_full: list[dict[str, Any]] = []
    if privacy == "public":
        for c in (raw_report.get("closed_source_candidates") or []):
            if task in {"i2v", "video_edit"}:
                caps = c.get("capabilities") or {}
                if isinstance(caps.get("frame_images"), list) and len(caps["frame_images"]) == 0:
                    continue
                if c.get("id") == "meta/muse-video-2":
                    continue
            reg_entry = reg_by_id.get(c["id"]) or {}
            if isinstance(reg_entry.get("pricing"), dict) and reg_entry["pricing"].get("per_second_720p"):
                price_str = _short_price({"pricing": reg_entry["pricing"]})
            else:
                price_str = _short_price(c)
                if price_str == "n/a" and isinstance(reg_entry.get("pricing"), dict):
                    price_str = _short_price({"pricing": reg_entry["pricing"]})
            closed_full.append(
                {
                    "id": c["id"],
                    "elo": _short_elo(c),
                    "price": price_str,
                    "g": c.get("prompt_guide_id"),
                }
            )
            if len(closed_full) >= 4:
                break
        for d in (raw_report.get("direct_only_candidates") or [])[:2]:
            direct_full.append(
                {
                    "id": d["id"],
                    "elo": f"LM {round(float(d['lmarena_t2i_elo']))}" if d.get("lmarena_t2i_elo") else "-",
                }
            )

    techs_full: list[str] = []
    for t in (raw_report.get("techniques") or [])[:3]:
        if not isinstance(t, dict):
            continue
        summary = (
            (t.get("short_summary_private") if privacy == "private" else None)
            or t.get("short_summary")
            or t.get("summary")
            or t.get("when_to_use")
            or t.get("title")
            or ""
        )
        clean = _complete_sentence(summary, 118)
        if clean:
            techs_full.append(clean)

    # Pick top finalists for inline prompt rules (strictly local-only on private AST!).
    guide_ids: list[str] = []
    if privacy == "public":
        picks = (open_comm_full[:1], closed_full[:1], open_rest_full[:1], open_comm_full[1:2])
    else:
        picks = (open_comm_full[:2], open_rest_full[:1])
    for grp in picks:
        for row in grp:
            gid = row.get("g")
            if not gid or gid not in reg_by_id or gid in guide_ids:
                continue
            if privacy == "private" and reg_by_id[gid].get("privacy_class") != "local_private_safe":
                continue
            guide_ids.append(gid)

    # Progressive deterministic tightening so BOTH .md and .json are strictly <= CARD_MAX_BYTES.
    budgets = [
        (2, 2, 4, 3, 3, 94, 86),
        (2, 2, 3, 3, 2, 86, 78),
        (2, 2, 3, 2, 2, 76, 68),
        (2, 1, 2, 2, 2, 68, 60),
        (2, 1, 2, 2, 1, 64, 54),
        (2, 1, 2, 1, 1, 56, 48),
        (1, 1, 2, 1, 1, 48, 42),
    ]
    for n_oc, n_or, n_cl, n_t, n_g, rmax, pmax in budgets:
        guides_cur = [_compact_guide_snippet(reg_by_id[gid], rule_max=rmax, pit_max=pmax) for gid in guide_ids[:n_g]]
        md, js = _render_card_pair(
            task,
            privacy,
            compiled_at=compiled_at,
            compiled_epoch=compiled_epoch,
            max_age_hours=max_age_hours,
            network_status=network_status,
            inv_at=inv_at,
            open_comm=open_comm_full[:n_oc],
            open_rest=open_rest_full[:n_or],
            closed=closed_full[:n_cl] if privacy == "public" else [],
            direct_only=direct_full[:2] if privacy == "public" else [],
            techs=techs_full[:n_t],
            inline_guides=guides_cur,
        )
        md_len = len(md.encode("utf-8"))
        js_len = len(json.dumps(js, separators=(",", ":")).encode("utf-8"))
        if md_len <= CARD_MAX_BYTES and js_len <= CARD_MAX_BYTES:
            return md, js
    raise ValueError(f"compiled card for {task}.{privacy} exceeded {CARD_MAX_BYTES} B cap (md={md_len}, json={js_len})")


def build_policy_index_and_guides(
    reg: dict[str, Any],
    *,
    compiled_at: str,
    compiled_epoch: int,
    max_age_hours: int,
    source_verified_at: str,
    network_status: str,
    inv_names: set[str] | None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Build compiled/_model_policy_index.json and per-model minified guide payloads."""
    aliases: dict[str, str] = {}
    folded_aliases: dict[str, str] = {}
    models_index: dict[str, dict[str, Any]] = {}
    guides_map: dict[str, dict[str, Any]] = {}

    for m in reg.get("models") or []:
        cid = str(m["canonical_id"])
        slug = _slug_for(cid)
        installed = pg._is_installed(m, inv_names)
        models_index[cid] = {
            "slug": slug,
            "display_name": m["display_name"],
            "family": m["family"],
            "version": m["version"],
            "status": m["status"],
            "deprecation_note": m.get("deprecation_note"),
            "deployment": m["deployment"],
            "execution_host": m.get("execution_host"),
            "privacy_class": m["privacy_class"],
            "license_class": m["license_class"],
            "commercial_status": m["commercial_status"],
            "license_note": m.get("license_note"),
            "tasks": m.get("tasks", []),
            "verified_at": m.get("verified_at"),
            "review_cadence_days": m.get("review_cadence_days"),
            "vendor_ids": m.get("vendor_ids") or {},
            "installed_on_solapsvs": installed,
            "do_not_confuse_with": m.get("do_not_confuse_with", []),
        }
        keys = [cid, m["display_name"], *(m.get("aliases") or [])]
        for k in keys:
            if not isinstance(k, str) or not k.strip():
                continue
            kn = pg._normalize_key(k)
            kf = pg._fold_key(k)
            aliases.setdefault(kn, cid)
            folded_aliases.setdefault(kf, cid)
        guides_map[slug] = dict(m)

    policy_index = {
        "schema_version": 1,
        "compiled_at": compiled_at,
        "compiled_epoch": compiled_epoch,
        "max_age_hours": max_age_hours,
        "source_verified_at": source_verified_at,
        "network_status": network_status,
        "default_max_age_days": int(reg.get("default_max_age_days", 14)),
        "default_review_cadence_days": int(reg.get("default_review_cadence_days", 30)),
        "authority": reg.get("authority"),
        "deprecated_patterns": list(reg.get("deprecated_patterns") or pg._DEFAULT_DEPRECATED_PATTERNS),
        "ambiguous_families": reg.get("ambiguous_families") or {},
        "aliases": aliases,
        "folded_aliases": folded_aliases,
        "models": models_index,
    }
    return policy_index, guides_map


def collect_closed_leak_tokens(reg: dict[str, Any], snapshot: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Collect closed-source IDs/aliases/vendor IDs + direct-only IDs for strict private-card leak scanning."""
    exact_tokens: set[str] = set()
    for m in reg.get("models") or []:
        if m.get("privacy_class") == "local_private_safe":
            continue
        for val in (m.get("canonical_id"), m.get("display_name"), *(m.get("aliases") or [])):
            if isinstance(val, str) and len(val.strip()) >= 4:
                exact_tokens.add(val.strip().casefold())
        for vid in (m.get("vendor_ids") or {}).values():
            if isinstance(vid, str) and len(vid.strip()) >= 4:
                exact_tokens.add(vid.strip().casefold())
    # Also scan hybrid models' external hosted vendor_ids (excluding the model's own local HF repo ID/slug).
    for m in reg.get("models") or []:
        if m.get("privacy_class") == "local_private_safe":
            cid_cf = str(m.get("canonical_id") or "").casefold()
            local_slug_cf = cid_cf.split("/", 1)[-1] if "/" in cid_cf else cid_cf
            for k, vid in (m.get("vendor_ids") or {}).items():
                if k not in pg.LOCAL_VENDOR_ID_KEYS and isinstance(vid, str) and len(vid.strip()) >= 4:
                    vid_cf = vid.strip().casefold()
                    if vid_cf not in (cid_cf, local_slug_cf):
                        exact_tokens.add(vid_cf)
    for d in snapshot.get("direct_only_models") or []:
        if isinstance(d, dict):
            for field in ("id", "name"):
                v = d.get(field)
                if isinstance(v, str) and len(v.strip()) >= 4:
                    exact_tokens.add(v.strip().casefold())
    return sorted(exact_tokens), list(HOSTED_FORBIDDEN_DOMAINS)


def validate_compiled_dir(
    compiled_dir: Path,
    *,
    reg: dict[str, Any] | None = None,
    snapshot: dict[str, Any] | None = None,
) -> list[str]:
    """Validate <2.5 KB caps, SHA-256 manifest integrity, GPU mutex banner, and 0 private-IP leaks."""
    errors: list[str] = []
    manifest_path = compiled_dir / "_manifest.json"
    if not manifest_path.is_file():
        return [f"missing {manifest_path}"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"invalid _manifest.json: {exc}"]

    if manifest.get("gpu_mutex") != "LIVE_CHECK_REQUIRED":
        errors.append("manifest missing gpu_mutex=LIVE_CHECK_REQUIRED")
    sha_map = manifest.get("sha256_map") or {}
    if not isinstance(sha_map, dict) or not sha_map:
        errors.append("manifest missing non-empty sha256_map")
    else:
        for rel, expected in sha_map.items():
            fpath = compiled_dir / rel
            if not fpath.is_file():
                errors.append(f"missing artifact listed in manifest: {rel}")
                continue
            actual = hashlib.sha256(fpath.read_bytes()).hexdigest()
            if actual != expected:
                errors.append(f"sha256 mismatch for {rel}")

    reg_obj = reg if reg is not None else pg.load_registry()
    snap_obj = snapshot if snapshot is not None else mc.load_benchmarks_snapshot()
    forbidden_tokens, forbidden_domains = collect_closed_leak_tokens(reg_obj, snap_obj)

    briefs_dir = compiled_dir / "briefs"
    if not briefs_dir.is_dir():
        errors.append("missing briefs/ directory")
        return errors

    for fpath in sorted(briefs_dir.iterdir()):
        if not fpath.is_file():
            continue
        raw_bytes = fpath.read_bytes()
        if len(raw_bytes) > CARD_MAX_BYTES:
            errors.append(f"{fpath.name} exceeds {CARD_MAX_BYTES} B cap ({len(raw_bytes)} B)")
        text = raw_bytes.decode("utf-8", errors="replace")
        if "LIVE_CHECK_REQUIRED" not in text:
            errors.append(f"{fpath.name} missing LIVE_CHECK_REQUIRED GPU mutex notice")
        if ".private." in fpath.name:
            low = text.casefold()
            if fpath.suffix == ".json":
                try:
                    doc = json.loads(text)
                    if doc.get("closed_source_candidates") or doc.get("direct_only_candidates"):
                        errors.append(f"{fpath.name} has non-empty closed/direct_only candidates")
                except ValueError as exc:
                    errors.append(f"{fpath.name} invalid JSON: {exc}")
            for dom in forbidden_domains:
                if dom in low:
                    errors.append(f"private leak in {fpath.name}: domain '{dom}'")
            if _HOSTED_PRICE_RE.search(text):
                errors.append(f"private leak in {fpath.name}: hosted pricing string detected")
            for tok in forbidden_tokens:
                # Word/delimiter-bounded match avoids false positives inside unrelated words.
                if re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", low):
                    errors.append(f"private leak in {fpath.name}: closed token '{tok}'")
    return errors


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"refusing to overwrite non-regular file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, delete=False) as tmp:
            tmp_name = tmp.name
            tmp.write(data)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if tmp_name is not None:
            Path(tmp_name).unlink(missing_ok=True)


def _record_refresh_error(output_dir: Path, message: str) -> None:
    payload = {
        "failed_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "error": message,
    }
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(
            output_dir / ".refresh-error.json",
            json.dumps(payload, indent=2).encode("utf-8"),
        )
    except (OSError, ValueError):
        pass


def compile_all(
    output_dir: Path,
    *,
    tasks: tuple[str, ...] = DEFAULT_TASKS,
    inventory_path: Path | None = None,
    max_age_hours: int = DEFAULT_MAX_AGE_HOURS,
    refresh_http: bool = False,
    allow_offline: bool = False,
    task_reports_override: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compile all task brief cards + policy index + minified guides atomically."""
    compiled_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    compiled_epoch = int(time.time())

    inv_tokens, _ = mc.load_solapsvs_inventory(inventory_path)
    inv_names = pg._load_inventory_filenames(inventory_path)
    inv_at: str | None = None
    if inventory_path is not None and inventory_path.is_file():
        try:
            inv_doc = json.loads(inventory_path.read_text(encoding="utf-8"))
            if isinstance(inv_doc, dict) and isinstance(inv_doc.get("generated_at"), str):
                inv_at = inv_doc["generated_at"]
        except (OSError, ValueError):
            pass

    reg = pg.load_registry()
    reg_by_id = {m["canonical_id"]: m for m in reg.get("models") or []}
    snapshot = mc.load_benchmarks_snapshot()
    source_verified_at = _oldest_verified_at(reg, snapshot)

    # Per-compile singleflight URL deduplication across all tasks so shared feeds fetch ONCE.
    reports: dict[tuple[str, str], dict[str, Any]] = {}
    if task_reports_override is not None:
        reports = dict(task_reports_override)
    else:
        url_lock = threading.Lock()
        url_cache: dict[str, tuple[list[Any], str | None]] = {}
        url_events: dict[str, threading.Event] = {}
        orig_fetch = mc.fetch
        prev_cache_flag = mc._USE_HTTP_CACHE
        # Keep ETag 304 cache enabled on refresh while bypassing TTL via fresh check unless offline.
        mc._USE_HTTP_CACHE = not refresh_http

        def _dedup_fetch(k: str, urls: dict[str, str] = mc.URLS, errors: dict[str, str] | None = None) -> list[Any]:
            url = urls[k]
            while True:
                with url_lock:
                    if url in url_cache:
                        items, err = url_cache[url]
                        if err and errors is not None:
                            errors[k] = err
                        return items
                    evt = url_events.get(url)
                    if evt is None:
                        evt = threading.Event()
                        url_events[url] = evt
                        leader = True
                    else:
                        leader = False
                if not leader:
                    evt.wait()
                    continue
                local_err: dict[str, str] = {}
                try:
                    items = orig_fetch(k, urls, local_err)
                    err_val = local_err.get(k)
                finally:
                    with url_lock:
                        url_cache[url] = (items if "items" in locals() else [], local_err.get(k))
                        url_events.pop(url, None)
                        evt.set()
                if err_val and errors is not None:
                    errors[k] = err_val
                return items

        mc.fetch = _dedup_fetch
        try:
            for task in tasks:
                pub_rep = mc.task_research(
                    task, privacy="public", inventory_path=inventory_path, compact=False
                )
                priv_rep = mc.task_research(
                    task, privacy="private", inventory_path=inventory_path, compact=False
                )
                reports[(task, "public")] = pub_rep
                reports[(task, "private")] = priv_rep
        finally:
            mc.fetch = orig_fetch
            mc._USE_HTTP_CACHE = prev_cache_flag

    statuses = {str(r.get("network_status") or "offline") for r in reports.values()}
    if not statuses or statuses == {"offline"}:
        if not allow_offline:
            msg = "All live discovery feeds failed (network_status=offline); preserving last-good compiled artifacts."
            _record_refresh_error(output_dir, msg)
            raise RuntimeError(msg)
        overall_net = "offline"
    elif "offline" in statuses:
        overall_net = "partial"
    else:
        overall_net = "live"

    # Stage everything in a temporary directory and validate BEFORE atomic commit.
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix=".sota-compile-stage-", dir=output_dir.parent))
    try:
        briefs_stage = stage_dir / "briefs"
        guides_stage = stage_dir / "guides"
        briefs_stage.mkdir(parents=True, exist_ok=True)
        guides_stage.mkdir(parents=True, exist_ok=True)

        sha256_map: dict[str, str] = {}
        card_sizes: dict[str, dict[str, int]] = {}

        for task in tasks:
            for privacy in ("public", "private"):
                raw_rep = reports[(task, privacy)]
                # Normalize per-card net status: "partial" warnings on optional feeds still mean live data arrived.
                rep_copy = dict(raw_rep)
                if rep_copy.get("network_status") == "partial" and (
                    rep_copy.get("candidates") or rep_copy.get("closed_source_candidates")
                ):
                    rep_copy["network_status"] = "live"
                md_text, js_obj = compile_task_card(
                    task,
                    privacy,
                    rep_copy,
                    compiled_at=compiled_at,
                    compiled_epoch=compiled_epoch,
                    max_age_hours=max_age_hours,
                    inv_tokens=inv_tokens,
                    inv_at=inv_at,
                    reg_by_id=reg_by_id,
                )
                md_bytes = md_text.encode("utf-8")
                js_bytes = json.dumps(js_obj, separators=(",", ":")).encode("utf-8")
                md_rel = f"briefs/{task}.{privacy}.md"
                js_rel = f"briefs/{task}.{privacy}.json"
                (stage_dir / md_rel).write_bytes(md_bytes)
                (stage_dir / js_rel).write_bytes(js_bytes)
                sha256_map[md_rel] = hashlib.sha256(md_bytes).hexdigest()
                sha256_map[js_rel] = hashlib.sha256(js_bytes).hexdigest()
                card_sizes[f"{task}.{privacy}"] = {"md": len(md_bytes), "json": len(js_bytes)}

        policy_index, guides_map = build_policy_index_and_guides(
            reg,
            compiled_at=compiled_at,
            compiled_epoch=compiled_epoch,
            max_age_hours=max_age_hours,
            source_verified_at=source_verified_at,
            network_status=overall_net,
            inv_names=inv_names,
        )
        idx_bytes = json.dumps(policy_index, separators=(",", ":")).encode("utf-8")
        (stage_dir / "_model_policy_index.json").write_bytes(idx_bytes)
        sha256_map["_model_policy_index.json"] = hashlib.sha256(idx_bytes).hexdigest()

        for slug, gobj in sorted(guides_map.items()):
            g_bytes = json.dumps(gobj, separators=(",", ":")).encode("utf-8")
            g_rel = f"guides/{slug}.json"
            (stage_dir / g_rel).write_bytes(g_bytes)
            sha256_map[g_rel] = hashlib.sha256(g_bytes).hexdigest()

        manifest = {
            "schema_version": 1,
            "compiled_at": compiled_at,
            "compiled_epoch": compiled_epoch,
            "source_verified_at": source_verified_at,
            "max_age_hours": max_age_hours,
            "upstream_sha": _git_head_sha(ROOT),
            "network_status": overall_net,
            "solapsvs_inv_at": inv_at,
            "gpu_mutex": "LIVE_CHECK_REQUIRED",
            "tasks": list(tasks),
            "guide_count": len(guides_map),
            "sha256_map": dict(sorted(sha256_map.items())),
        }
        manifest_bytes = json.dumps(manifest, indent=2).encode("utf-8")
        (stage_dir / "_manifest.json").write_bytes(manifest_bytes)

        val_errors = validate_compiled_dir(stage_dir, reg=reg, snapshot=snapshot)
        if val_errors:
            msg = "Compiled artifact validation failed: " + "; ".join(val_errors[:5])
            _record_refresh_error(output_dir, msg)
            raise ValueError(msg)

        # Atomic per-file commit into output_dir (manifest swapped LAST so readers see consistent state).
        output_dir.mkdir(parents=True, exist_ok=True)
        for rel in sorted(sha256_map.keys()):
            _atomic_write_bytes(output_dir / rel, (stage_dir / rel).read_bytes())
        _atomic_write_bytes(output_dir / "_manifest.json", manifest_bytes)
        (output_dir / ".refresh-error.json").unlink(missing_ok=True)

        return {
            "status": "ok",
            "output_dir": str(output_dir),
            "compiled_at": compiled_at,
            "compiled_epoch": compiled_epoch,
            "network_status": overall_net,
            "tasks_count": len(tasks),
            "guide_count": len(guides_map),
            "max_md_bytes": max((v["md"] for v in card_sizes.values()), default=0),
            "max_json_bytes": max((v["json"] for v in card_sizes.values()), default=0),
            "card_sizes": card_sizes,
        }
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compile pre-joined <2.5 KB SOTA decision cards and fail-closed guide policy index."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "compiled",
        help="Destination directory for compiled artifacts (default: <repo>/compiled).",
    )
    parser.add_argument(
        "--inventory",
        type=Path,
        default=None,
        help="Optional read-only solapsvs-media-probe JSON for static installed-model join.",
    )
    parser.add_argument(
        "--tasks",
        default=None,
        help="Optional comma-separated subset of tasks (default: all supported RESEARCH tasks).",
    )
    parser.add_argument(
        "--max-age-hours",
        type=int,
        default=DEFAULT_MAX_AGE_HOURS,
        help="Freshness TTL in hours stamped into compiled cards (default: 36).",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Force fresh HTTP checks (bypass local TTL cache; still validates atomically).",
    )
    parser.add_argument(
        "--allow-offline",
        action="store_true",
        help="Allow emitting compiled artifacts even when live feeds are unreachable (marked offline).",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Validate an existing compiled directory without fetching or writing.",
    )
    args = parser.parse_args(argv)

    if args.check_only:
        errs = validate_compiled_dir(args.output_dir)
        if errs:
            for e in errs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print(json.dumps({"status": "ok", "checked_dir": str(args.output_dir)}))
        return 0

    task_list = (
        tuple(t.strip() for t in args.tasks.split(",") if t.strip())
        if args.tasks
        else DEFAULT_TASKS
    )
    unknown = [t for t in task_list if t not in mc.RESEARCH]
    if unknown:
        parser.error(f"unsupported tasks: {', '.join(unknown)}")

    try:
        summary = compile_all(
            args.output_dir,
            tasks=task_list,
            inventory_path=args.inventory,
            max_age_hours=args.max_age_hours,
            refresh_http=args.refresh,
            allow_offline=args.allow_offline,
        )
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
