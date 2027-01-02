"""Tests for Hybrid C+A compiled decision cards, private-IP leak scanner,
atomic fail-closed refresh, HTTP gzip/ETag/TTL cache, and POSIX bin/sota CLI.

Stdlib unittest only so it runs identically under pytest and macOS /usr/bin/python3 (3.9.6).
"""
from __future__ import annotations

import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import _http_transport as transport  # noqa: E402
from scripts import compile_briefs as cb  # noqa: E402
from scripts import media_candidates as mc  # noqa: E402
from scripts import prompt_guides as pg  # noqa: E402

BIN_SOTA = REPO_ROOT / "bin" / "sota"
COMPILED_DIR = REPO_ROOT / "compiled"


class _FakeHTTPResp:
    def __init__(self, url: str, body: bytes, status: int = 200, headers: dict[str, str] | None = None):
        self._url = url
        self._buf = io.BytesIO(body)
        self.status = status
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class CompiledBaselineIntegrityTests(unittest.TestCase):
    """Validate committed compiled/ baseline meets strict <2.5 KB, privacy, and SHA-256 gates."""

    def test_compiled_dir_exists_and_passes_full_validator(self) -> None:
        self.assertTrue((COMPILED_DIR / "_manifest.json").is_file(), "compiled/_manifest.json missing")
        self.assertTrue((COMPILED_DIR / "_model_policy_index.json").is_file())
        errs = cb.validate_compiled_dir(COMPILED_DIR)
        self.assertEqual(errs, [], f"validate_compiled_dir errors: {errs}")

    def test_every_brief_under_2500_bytes_and_has_gpu_mutex_guard(self) -> None:
        briefs_dir = COMPILED_DIR / "briefs"
        files = sorted(p for p in briefs_dir.iterdir() if p.is_file())
        self.assertGreaterEqual(len(files), 30, "expected >=15 tasks x 2 privacy x 2 formats")
        for fpath in files:
            raw = fpath.read_bytes()
            with self.subTest(card=fpath.name):
                self.assertLessEqual(len(raw), cb.CARD_MAX_BYTES, f"{fpath.name} is {len(raw)} B")
                txt = raw.decode("utf-8")
                self.assertIn("LIVE_CHECK_REQUIRED", txt)
                if fpath.suffix == ".md":
                    line1 = txt.splitlines()[0]
                    self.assertIn("epoch=", line1)
                    self.assertIn("ttl=", line1)
                    self.assertIn("net=", line1)

    def test_zero_private_ip_leaks_across_all_private_cards(self) -> None:
        reg = pg.load_registry()
        snap = mc.load_benchmarks_snapshot()
        forbidden_tokens, forbidden_domains = cb.collect_closed_leak_tokens(reg, snap)
        self.assertGreater(len(forbidden_tokens), 20)
        briefs_dir = COMPILED_DIR / "briefs"
        priv_files = sorted(p for p in briefs_dir.iterdir() if ".private." in p.name)
        self.assertGreaterEqual(len(priv_files), 30)
        for fpath in priv_files:
            txt = fpath.read_text(encoding="utf-8")
            low = txt.casefold()
            with self.subTest(card=fpath.name):
                if fpath.suffix == ".json":
                    doc = json.loads(txt)
                    self.assertEqual(doc.get("closed_source_candidates"), [])
                    self.assertEqual(doc.get("direct_only_candidates"), [])
                for dom in forbidden_domains:
                    self.assertNotIn(dom, low, f"domain leak '{dom}' in {fpath.name}")
                self.assertIsNone(cb._HOSTED_PRICE_RE.search(txt), f"pricing leak in {fpath.name}")
                for tok in forbidden_tokens:
                    self.assertIsNone(
                        re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", low),
                        f"closed token '{tok}' leaked into {fpath.name}",
                    )

    def test_flux2_dev_not_marked_installed_in_compiled_baseline(self) -> None:
        idx = json.loads((COMPILED_DIR / "_model_policy_index.json").read_text(encoding="utf-8"))
        flux2 = idx["models"].get("black-forest-labs/FLUX.2-dev")
        self.assertIsNotNone(flux2)
        self.assertFalse(flux2["installed_on_solapsvs"])
        qwen = idx["models"].get("Qwen/Qwen-Image-Edit-2511")
        self.assertIsNotNone(qwen)
        self.assertTrue(qwen["installed_on_solapsvs"])


class CompilerAtomicityAndLeakDetectionTests(unittest.TestCase):
    def test_failed_compile_preserves_last_good_and_records_refresh_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "compiled"
            shutil.copytree(COMPILED_DIR, out_dir)
            orig_manifest = (out_dir / "_manifest.json").read_bytes()

            offline_reports = {
                ("edit", "public"): {"task": "edit", "network_status": "offline", "candidates": []},
                ("edit", "private"): {"task": "edit", "network_status": "offline", "candidates": []},
            }
            with self.assertRaises(RuntimeError):
                cb.compile_all(
                    out_dir,
                    tasks=("edit",),
                    allow_offline=False,
                    task_reports_override=offline_reports,
                )
            # Last-good manifest must be untouched and .refresh-error.json written
            self.assertEqual((out_dir / "_manifest.json").read_bytes(), orig_manifest)
            err_file = out_dir / ".refresh-error.json"
            self.assertTrue(err_file.is_file())
            err_doc = json.loads(err_file.read_text(encoding="utf-8"))
            self.assertIn("offline", err_doc["error"].lower())

    def test_validator_catches_injected_private_leak_and_sha_tamper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "compiled"
            shutil.copytree(COMPILED_DIR, out_dir)
            priv_md = out_dir / "briefs" / "edit.private.md"
            priv_md.write_text(
                priv_md.read_text(encoding="utf-8") + "\nLeak: gemini-nano-banana-3 via openrouter.ai $0.03/img\n",
                encoding="utf-8",
            )
            errs = cb.validate_compiled_dir(out_dir)
            self.assertTrue(any("sha256 mismatch" in e for e in errs))
            self.assertTrue(any("openrouter.ai" in e for e in errs))
            self.assertTrue(any("gemini-nano-banana-3" in e for e in errs))
            self.assertTrue(any("pricing" in e for e in errs))


class PosixSotaCliTests(unittest.TestCase):
    def _env_isolated(self, cache_dir: Path, compiled_dir: Path | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["SOTA_CACHE_DIR"] = str(cache_dir)
        if compiled_dir is not None:
            env["SOTA_COMPILED_DIR"] = str(compiled_dir)
        else:
            env.pop("SOTA_COMPILED_DIR", None)
        return env

    def test_sota_brief_happy_path_public_private_json_and_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            # WHY: Stamp a temp compiled copy with current epoch so happy-path CI never flakes once committed snapshots age past 36h.
            fresh_cdir = tmp_p / "compiled"
            shutil.copytree(COMPILED_DIR, fresh_cdir)
            now = int(time.time())
            for rel in ("edit.public.md", "edit.private.md"):
                card = fresh_cdir / "briefs" / rel
                lines = card.read_text(encoding="utf-8").splitlines()
                lines[0] = re.sub(r"epoch=\d+", f"epoch={now}", lines[0])
                card.write_text("\n".join(lines) + "\n", encoding="utf-8")

            env = self._env_isolated(tmp_p / "empty-cache", compiled_dir=fresh_cdir)

            sym = tmp_p / "sota"
            sym.symlink_to(BIN_SOTA)

            p_pub = subprocess.run([str(sym), "brief", "edit"], capture_output=True, text=True, env=env)
            self.assertEqual(p_pub.returncode, 0, p_pub.stderr)
            self.assertIn("SOTA Brief edit (public)", p_pub.stdout)
            self.assertNotIn("STALE/UNVERIFIED", p_pub.stdout)
            self.assertLessEqual(len(p_pub.stdout.encode("utf-8")), cb.CARD_MAX_BYTES)

            p_priv = subprocess.run([str(sym), "brief", "edit", "--private"], capture_output=True, text=True, env=env)
            self.assertEqual(p_priv.returncode, 0, p_priv.stderr)
            self.assertIn("PRIVATE IP GATE", p_priv.stdout)
            self.assertNotIn("STALE/UNVERIFIED", p_priv.stdout)
            self.assertNotIn("nano-banana", p_priv.stdout.lower())

            p_js = subprocess.run([str(sym), "brief", "edit", "--json"], capture_output=True, text=True, env=env)
            self.assertEqual(p_js.returncode, 0, p_js.stderr)
            doc = json.loads(p_js.stdout)
            self.assertEqual(doc["task"], "edit")
            self.assertEqual(doc["gpu_mutex"], "LIVE_CHECK_REQUIRED")

            # WHY: Also verify symlink invocation with SOTA_COMPILED_DIR unset resolves committed COMPILED_DIR regardless of snapshot age.
            env_vendor = self._env_isolated(tmp_p / "empty-cache")
            p_vendor = subprocess.run([str(sym), "brief", "edit", "--json"], capture_output=True, text=True, env=env_vendor)
            self.assertEqual(p_vendor.returncode, 0, p_vendor.stderr)
            vendor_doc = json.loads(p_vendor.stdout)
            self.assertEqual(vendor_doc["task"], "edit")
            self.assertEqual(vendor_doc["gpu_mutex"], "LIVE_CHECK_REQUIRED")

    def test_sota_brief_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env_isolated(Path(tmp) / "empty-cache")
            for bad in ("../etc/passwd", "edit;id", "edit/../../foo", "EDIT"):
                p = subprocess.run([str(BIN_SOTA), "brief", bad], capture_output=True, text=True, env=env)
                self.assertEqual(p.returncode, 2, f"expected rc=2 for {bad}, got {p.returncode}")

    def test_sota_brief_stale_future_and_non_live_banner_and_rc4(self) -> None:
        now = int(time.time())
        cases = [
            ("expired", now - 40 * 3600, "live", "expired"),
            ("future_skew", now + 7200, "live", "future_clock_skew"),
            ("offline_net", now - 60, "offline", "network_status=offline"),
        ]
        for label, epoch_val, net_val, expected_reason in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                cdir = Path(tmp) / "compiled"
                shutil.copytree(COMPILED_DIR, cdir)
                md_path = cdir / "briefs" / "edit.public.md"
                lines = md_path.read_text(encoding="utf-8").splitlines()
                lines[0] = f"# SOTA Brief edit (public) | 2026-12-30T00:00:00Z | ttl=36h | epoch={epoch_val} | net={net_val}"
                md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

                env = self._env_isolated(Path(tmp) / "unused", compiled_dir=cdir)
                p_warn = subprocess.run([str(BIN_SOTA), "brief", "edit"], capture_output=True, text=True, env=env)
                self.assertEqual(p_warn.returncode, 0)
                self.assertIn("STALE/UNVERIFIED", p_warn.stdout)
                self.assertIn(expected_reason, p_warn.stderr)

                p_fail = subprocess.run(
                    [str(BIN_SOTA), "brief", "edit", "--fail-on-stale"],
                    capture_output=True,
                    text=True,
                    env=env,
                )
                self.assertEqual(p_fail.returncode, 4)
                self.assertIn(expected_reason, p_fail.stderr)

    def test_sota_brief_prefers_newer_cache_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "overlay"
            shutil.copytree(COMPILED_DIR, overlay)
            manifest = json.loads((overlay / "_manifest.json").read_text(encoding="utf-8"))
            newer_epoch = int(time.time()) + 60
            manifest["compiled_epoch"] = newer_epoch
            (overlay / "_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            md_path = overlay / "briefs" / "edit.public.md"
            md_path.write_text(
                f"# SOTA Brief edit (public) | 2026-12-30T23:59:59Z | ttl=36h | epoch={newer_epoch} | net=live\nOVERLAY_MARKER\n",
                encoding="utf-8",
            )
            env = self._env_isolated(overlay)
            p = subprocess.run([str(BIN_SOTA), "brief", "edit"], capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("OVERLAY_MARKER", p.stdout)

    def test_sota_guide_fail_closed_rc_0_2_3_and_private_vendor_strip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env_isolated(Path(tmp) / "empty-cache", compiled_dir=COMPILED_DIR)

            # rc=0 valid public model (zero live network!)
            p_ok = subprocess.run([str(BIN_SOTA), "guide", "gemini-nano-banana-3"], capture_output=True, text=True, env=env)
            self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
            d_ok = json.loads(p_ok.stdout)
            self.assertEqual(d_ok["canonical_id"], "gemini-nano-banana-3")
            self.assertEqual(d_ok["network_status"], "compiled_cache")

            # rc=2 deprecated / ambiguous / unknown
            for q, expected_status in (
                ("veo-3.1-generate-preview", "deprecated_model"),
                ("Nano Banana", "ambiguous_version"),
                ("nonexistent-model-v99", "unknown_model"),
            ):
                p = subprocess.run([str(BIN_SOTA), "guide", q], capture_output=True, text=True, env=env)
                self.assertEqual(p.returncode, 2, f"{q}: expected rc=2 got {p.returncode}")
                self.assertEqual(json.loads(p.stdout)["status"], expected_status)

            # rc=3 privacy block on hosted & commercial block on non-commercial FLUX.2-dev
            p_priv = subprocess.run(
                [str(BIN_SOTA), "guide", "gemini-nano-banana-3", "--private"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(p_priv.returncode, 3)
            self.assertEqual(json.loads(p_priv.stdout)["status"], "blocked_policy")

            p_nc = subprocess.run(
                [str(BIN_SOTA), "guide", "black-forest-labs/FLUX.2-dev"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(p_nc.returncode, 3)
            self.assertEqual(json.loads(p_nc.stdout)["status"], "blocked_policy")

            # Hybrid open model in --private mode: rc=0 and strips external vendor_ids
            p_hyb = subprocess.run(
                [str(BIN_SOTA), "guide", "black-forest-labs/FLUX.2-klein-4B", "--private"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(p_hyb.returncode, 0, p_hyb.stderr)
            d_hyb = json.loads(p_hyb.stdout)
            for k in d_hyb["vendor_ids"]:
                self.assertIn(k, pg.LOCAL_VENDOR_ID_KEYS)


class TransportCacheAndCompactTests(unittest.TestCase):
    def test_gzip_decompression_and_bomb_cap(self) -> None:
        payload = json.dumps({"ok": True, "items": list(range(100))}).encode("utf-8")
        gz = gzip.compress(payload)
        st, _, _, body = transport.http_get(
            "https://huggingface.co/api/models",
            allowed_hosts=frozenset({"huggingface.co"}),
            max_bytes=10_000,
            urlopen_fn=lambda req, timeout=10: _FakeHTTPResp(
                req.full_url, gz, 200, {"Content-Encoding": "gzip"}
            ),
        )
        self.assertEqual(st, 200)
        self.assertEqual(body, payload)

        # Gzip bomb exceeding max_bytes after decompression must fail closed
        big_gz = gzip.compress(b"A" * 5000)
        with self.assertRaisesRegex(ValueError, "decompressed response exceeded"):
            transport.http_get(
                "https://huggingface.co/api/models",
                allowed_hosts=frozenset({"huggingface.co"}),
                max_bytes=100,
                urlopen_fn=lambda req, timeout=10: _FakeHTTPResp(
                    req.full_url, big_gz, 200, {"Content-Encoding": "gzip"}
                ),
            )

    def test_etag_304_revalidation_and_cache_control_ttl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "http-cache"
            calls: list[dict[str, str]] = []

            def _etag_server(req, timeout=10):
                hdrs = {k.lower(): v for k, v in req.header_items()}
                calls.append(hdrs)
                if hdrs.get("if-none-match") == '"v1-etag"':
                    raise HTTPError(req.full_url, 304, "Not Modified", {"ETag": '"v1-etag"'}, None)
                return _FakeHTTPResp(
                    req.full_url,
                    b'{"hello":"world"}',
                    200,
                    {"ETag": '"v1-etag"', "Cache-Control": "max-age=0"},
                )

            url = "https://huggingface.co/api/models?test=etag"
            _, _, _, b1 = transport.http_get(
                url,
                allowed_hosts=frozenset({"huggingface.co"}),
                urlopen_fn=_etag_server,
                use_cache=True,
                cache_dir=cache_dir,
            )
            _, _, h2, b2 = transport.http_get(
                url,
                allowed_hosts=frozenset({"huggingface.co"}),
                urlopen_fn=_etag_server,
                use_cache=True,
                cache_dir=cache_dir,
            )
            self.assertEqual(b1, b'{"hello":"world"}')
            self.assertEqual(b2, b1)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1].get("if-none-match"), '"v1-etag"')
            self.assertEqual(h2.get("x-sota-cache"), "304_revalidated")

            # Cache-Control max-age TTL hit skips second network call entirely
            ttl_calls = 0

            def _ttl_server(req, timeout=10):
                nonlocal ttl_calls
                ttl_calls += 1
                return _FakeHTTPResp(
                    req.full_url,
                    b'{"cached":true}',
                    200,
                    {"Cache-Control": "public, max-age=120"},
                )

            url2 = "https://openrouter.ai/api/v1/images/models"
            _, _, _, r1 = transport.http_get(
                url2,
                allowed_hosts=frozenset({"openrouter.ai"}),
                urlopen_fn=_ttl_server,
                use_cache=True,
                cache_dir=cache_dir,
            )
            _, _, rh2, r2 = transport.http_get(
                url2,
                allowed_hosts=frozenset({"openrouter.ai"}),
                urlopen_fn=_ttl_server,
                use_cache=True,
                cache_dir=cache_dir,
            )
            self.assertEqual(ttl_calls, 1)
            self.assertEqual(r1, r2)
            self.assertEqual(rh2.get("x-sota-cache"), "ttl_hit")

    def test_offline_task_report_compacts_all_lanes(self) -> None:
        prev = {
            "checked_at": "2026-12-30T00:00:00+00:00",
            "candidates": [
                {
                    "id": "Qwen/Qwen-Image-Edit-2511",
                    "tasks": ["edit"],
                    "license_class": "open-weight",
                    "code_license": "unverified",
                    "rights_review": "verify",
                    "observed": "2026-12-30T00:00:00+00:00",
                },
                {
                    "id": "MiniMaxAI/MiniMax-H3-Image",
                    "tasks": ["edit"],
                    "license_class": "restricted",
                    "code_license": "unverified",
                    "rights_review": "verify",
                },
            ],
            "closed_source_candidates": [
                {
                    "id": "google/gemini-nano-banana-3",
                    "tasks": ["edit"],
                    "source": "https://openrouter.ai/models/google/gemini-nano-banana-3",
                    "observed": "2026-12-30T00:00:00+00:00",
                }
            ],
        }
        rep = mc._offline_task_report("edit", prev, [], Path("/tmp/none.json"), compact=True)
        for lane in (
            "candidates",
            "open_commercial_candidates",
            "open_frontier_restricted_candidates",
            "closed_source_candidates",
        ):
            for item in rep[lane]:
                self.assertNotIn("code_license", item)
                self.assertNotIn("rights_review", item)
                self.assertNotIn("observed", item)


if __name__ == "__main__":
    unittest.main()


def test_board_215_six_compiler_assertions() -> None:
    """Enforce all 6 board #215 compiler invariants on compiled briefs and alias tables."""
    import json
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    aliases_doc = json.loads((root / "data/model-aliases.json").read_text(encoding="utf-8"))
    by_cid = {m["canonical_id"]: m for m in aliases_doc.get("models", [])}

    assert "Wan-AI/Wan2.2-I2V-A14B-Diffusers" in by_cid
    assert "Wan-AI/Wan2.2-T2V-A14B-Diffusers" in by_cid
    assert "Wan-AI/Wan2.2-T2V-A14B-Diffusers" not in by_cid["Wan-AI/Wan2.2-I2V-A14B-Diffusers"]["hf_ids"]
    assert "wan2.2_t2v" not in by_cid["Wan-AI/Wan2.2-I2V-A14B-Diffusers"]["solapsvs_patterns"]

    import sys
    if str(root / "scripts") not in sys.path:
        sys.path.insert(0, str(root / "scripts"))
    import prompt_guides as pg

    idx = json.loads((root / "compiled/_model_policy_index.json").read_text(encoding="utf-8"))
    for suffix_query in ("Wan-AI/Wan2.2-I2V-A14B-Diffusers", "Wan-AI/Wan2.2-I2V-A14B"):
        _res, rc = pg.lookup_guide(suffix_query, offline=True)
        assert rc == 0, f"guide lookup failed for {suffix_query}: rc={rc}"
    assert idx.get("models")

    for fname in ("i2v.public.json", "video_edit.public.json"):
        brief = json.loads((root / "compiled/briefs" / fname).read_text(encoding="utf-8"))
        closed_ids = [r["id"] for r in brief.get("closed_source_candidates", [])]
        assert "meta/muse-video-2" not in closed_ids, f"muse-video-2 leaked into {fname}"

    for fname in ("i2v.public.json", "video_edit.public.json"):
        brief = json.loads((root / "compiled/briefs" / fname).read_text(encoding="utf-8"))
        flash_rows = [r for r in brief.get("closed_source_candidates", []) if r["id"] == "bytedance/seedance-2.6-flash"]
        assert flash_rows, f"seedance-2.6-flash missing from {fname}"
        assert flash_rows[0]["price"] == "$0.102/$0.204/s", f"bad flash price in {fname}: {flash_rows[0]}"

    for jf in sorted((root / "compiled/briefs").glob("*.json")):
        brief = json.loads(jf.read_text(encoding="utf-8"))
        for sec in ("open_commercial_candidates", "open_frontier_restricted_candidates"):
            for row in brief.get(sec, []):
                rev = str(row.get("rev") or "")
                if rev:
                    assert re.fullmatch(r"[0-9a-f]{40}", rev), f"short rev in {jf.name}: {row['id']}={rev!r}"

    for jf in sorted((root / "compiled/briefs").glob("*.json")):
        brief = json.loads(jf.read_text(encoding="utf-8"))
        for g in brief.get("inline_guides", []):
            for field in ("rule", "pitfall"):
                val = str(g.get(field) or "")
                if val:
                    assert val.count("(") == val.count(")"), f"unbalanced parens in {jf.name}: {val!r}"
                    assert val[-1] in ".!)", f"non-sentence ending in {jf.name}: {val!r}"
