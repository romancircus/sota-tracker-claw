from __future__ import annotations

import ast
from datetime import datetime, timezone
import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts/prompt_guides.py"
REGISTRY_PATH = ROOT / "data/guides/_index.json"


def _load_module():
    spec = importlib.util.spec_from_file_location("prompt_guides", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


prompt_guides = _load_module()


class _FakeResponse:
    def __init__(self, url: str, body: bytes, status: int = 200, headers=None):
        self._url = url
        self._body = body
        self.status = status
        self.headers = headers or {}

    def geturl(self) -> str:
        return self._url

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class PromptGuidesRegistryIntegrityTests(unittest.TestCase):
    def test_modular_registry_schema_pins_and_unique_aliases(self) -> None:
        reg = prompt_guides.load_registry(REGISTRY_PATH)
        self.assertEqual(reg.get("schema_version"), 2)
        by_canonical, by_alias, by_folded = prompt_guides._index_registry(reg)
        self.assertGreaterEqual(len(by_canonical), 42)
        self.assertGreater(len(by_alias), len(by_canonical))
        self.assertGreaterEqual(len(by_folded), len(by_canonical))

        # Verify FLUX.2-dev accurately marks solapsvs_artifacts empty (no transformer weights installed)
        self.assertEqual(by_canonical["black-forest-labs/FLUX.2-dev"]["solapsvs_artifacts"], [])
        # Verify Veo 3.1 Lite is split from Veo 3.1 GA and does NOT claim 4K
        self.assertIn("veo-3.1-lite-generate-001", by_canonical)
        lite_res = by_canonical["veo-3.1-lite-generate-001"]["parameters"]["resolutions"]["supported"]
        self.assertEqual(lite_res, ["720p", "1080p"])
        self.assertNotIn("4K", lite_res)

        sha40 = re.compile(r"^[a-f0-9]{40}$")
        for model in reg["models"]:
            with self.subTest(model=model["canonical_id"]):
                self.assertIn(model["status"], {"active", "legacy", "deprecated"})
                self.assertTrue(model["sources"])
                self.assertIsInstance(model.get("tasks"), list)
                self.assertTrue(model["tasks"])
                self.assertIn("prompt_syntax", model)
                self.assertIn("parameters", model)
                self.assertIn("runtime_pitfalls", model)
                self.assertIn("vram_receipts", model)
                self.assertIn("solapsvs_artifacts", model)
                # Every canonical_id, display_name, and alias MUST pass _SAFE_QUERY_RE
                for q in [model["canonical_id"], model["display_name"], *model.get("aliases", [])]:
                    self.assertRegex(q, prompt_guides._SAFE_QUERY_RE, f"unsafe key {q!r}")
                    self.assertNotIn("://", q)
                # Verified VRAM receipts require peak_gib and measured_at
                vr = model["vram_receipts"]
                if isinstance(vr, list):
                    for rec in vr:
                        if rec.get("verified"):
                            self.assertIsInstance(rec.get("peak_gib"), (int, float))
                            self.assertTrue(rec.get("measured_at"))
                for src in model["sources"]:
                    prompt_guides._validate_url(src["url"])
                    if src["kind"] == "github_file":
                        self.assertRegex(src["pinned_commit"], sha40)
                        self.assertIn(src["pinned_commit"], src["url"])
                    elif src["kind"] == "hf_repo":
                        self.assertRegex(src["pinned_sha"], sha40)
                        self.assertIn(src["pinned_sha"], src["url"])
                    elif src["kind"] == "openrouter_catalog":
                        self.assertTrue(
                            isinstance(src.get("model_id"), str) and src["model_id"].strip()
                        )
                        self.assertTrue(
                            isinstance(src.get("pinned_canonical_slug"), str)
                            and src["pinned_canonical_slug"].strip()
                        )
                    elif src["kind"] == "openrouter_image_catalog":
                        self.assertTrue(
                            isinstance(src.get("model_id"), str) and src["model_id"].strip()
                        )
                        self.assertIsInstance(src.get("pinned_created"), int)
                        self.assertGreater(src["pinned_created"], 0)
                    elif src["kind"] == "official_doc":
                        tokens = src.get("expected_tokens")
                        self.assertIsInstance(tokens, list)
                        self.assertTrue(tokens)
                        self.assertTrue(
                            all(isinstance(t, str) and t.strip() for t in tokens)
                        )
                    else:
                        self.fail(f"unexpected source kind {src['kind']!r}")

        for fam, cids in reg["ambiguous_families"].items():
            self.assertNotIn(prompt_guides._normalize_key(fam), by_alias)
            for cid in cids:
                self.assertIn(cid, by_canonical)

    def test_allowed_hosts_explicitly_pinned(self) -> None:
        expected_hosts = {
            "api.github.com",
            "github.com",
            "huggingface.co",
            "aistudio.google.com",
            "ai.google.dev",
            "docs.cloud.google.com",
            "docs.bfl.ai",
            "docs.bfl.ml",
            "developers.openai.com",
            "openrouter.ai",
            "docs.midjourney.com",
            "kling.ai",
            "developer.ideogram.ai",
            "www.recraft.ai",
            "docs.recraft.ai",
            "docs.dev.runwayml.com",
            "help.runwayml.com",
            "platform.minimax.io",
        }
        self.assertEqual(set(prompt_guides.ALLOWED_HOSTS), expected_hosts)

    def test_script_is_py39_compatible_and_never_executes_remote_code(self) -> None:
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(SCRIPT_PATH))
        ast.parse(source, filename=str(SCRIPT_PATH), feature_version=9)
        forbidden_calls = {"exec", "eval", "compile", "__import__"}
        forbidden_imports = {"pty"}
        subprocess_calls = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, forbidden_calls)
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split(".")[0], forbidden_imports)
            if isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split(".")[0], forbidden_imports)
                if node.module == "os":
                    self.assertEqual([a.name for a in node.names], ["environ"])
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "subprocess"
            ):
                subprocess_calls.append(node)
        self.assertEqual(len(subprocess_calls), 0)
        transport_path = SCRIPT_PATH.parent / "_http_transport.py"
        t_src = transport_path.read_text(encoding="utf-8")
        t_tree = ast.parse(t_src, filename=str(transport_path))
        ast.parse(t_src, filename=str(transport_path), feature_version=9)
        t_sub = [
            node
            for node in ast.walk(t_tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "subprocess"
        ]
        self.assertEqual(len(t_sub), 1)
        call = t_sub[0]
        self.assertEqual(call.func.attr, "run")
        self.assertIsInstance(call.args[0], ast.List)
        self.assertTrue(all(isinstance(elt, ast.Constant) for elt in call.args[0].elts))
        argv = [elt.value for elt in call.args[0].elts]
        self.assertEqual(argv, ["gh", "auth", "token", "--hostname", "github.com"])
        shell_kw = next((kw for kw in call.keywords if kw.arg == "shell"), None)
        self.assertIsNotNone(shell_kw)
        self.assertIs(shell_kw.value.value, False)


class PromptGuidesLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = prompt_guides.load_registry(REGISTRY_PATH)
        self.now = datetime(2026, 12, 30, 8, 0, 0, tzinfo=timezone.utc)

    def _mock_live_ok(self, req, timeout=20.0):
        url = req.full_url
        if "api.github.com/repos/google-gemini/cookbook/commits?path=quickstarts/Get_Started_Nano_Banana.ipynb" in url:
            body = json.dumps(
                [
                    {
                        "sha": "c094b75972b53c56e3dbe4b21b34ba612e1aa293",
                        "commit": {
                            "committer": {"date": "2026-12-09T10:35:50Z"},
                            "message": "docs(quickstarts): embed executed Nano Banana 3 outputs",
                        },
                    }
                ]
            ).encode()
            return _FakeResponse(url, body)
        if "api.github.com/repos/google-gemini/cookbook/commits/b5cee0fc2e14d48da0d8a822bf857dc1b77606cc" in url:
            return _FakeResponse(url, b'{"sha":"b5cee0fc2e14d48da0d8a822bf857dc1b77606cc"}')
        if "api.github.com/repos/google-gemini/cookbook/commits?path=quickstarts/Get_started_Veo.ipynb" in url:
            body = json.dumps(
                [
                    {
                        "sha": "2ec3dae2360ab74260f1e2047195df721c801018",
                        "commit": {
                            "committer": {"date": "2026-12-08T11:27:05Z"},
                            "message": "docs(quickstarts): redirect Veo to Omni",
                        },
                    }
                ]
            ).encode()
            return _FakeResponse(url, body)
        if "api.github.com/repos/google-gemini/cookbook/commits/3a7c9b55d026a648a2c740547b0a85396e011470" in url:
            return _FakeResponse(url, b'{"sha":"3a7c9b55d026a648a2c740547b0a85396e011470"}')
        if "api.github.com/repos/QwenLM/Qwen-Image/commits?path=Qwen-Image-Edit-2509.md" in url:
            body = json.dumps(
                [
                    {
                        "sha": "7c85e47b7f04528bc15790330b7b86e905066341",
                        "commit": {
                            "committer": {"date": "2025-09-22T17:32:46Z"},
                            "message": "Release Qwen-Image-Edit-2509",
                        },
                    }
                ]
            ).encode()
            return _FakeResponse(url, body)
        if "huggingface.co/api/models/Qwen/Qwen-Image-Edit-2511" in url:
            return _FakeResponse(
                url,
                json.dumps(
                    {
                        "sha": "6f3ccc0b56e431dc6a0c2b2039706d7d26f22cb9",
                        "lastModified": "2025-12-23T13:13:52.000Z",
                        "gated": False,
                        "cardData": {"license": "apache-2.0"},
                    }
                ).encode(),
            )
        if "huggingface.co/api/models/black-forest-labs/FLUX.2-klein-4B" in url:
            return _FakeResponse(
                url,
                json.dumps(
                    {
                        "sha": "e7b7dc27f91deacad38e78976d1f2b499d76a294",
                        "lastModified": "2026-02-24T00:18:56.000Z",
                        "gated": False,
                        "cardData": {"license": "apache-2.0"},
                    }
                ).encode(),
            )
        if "aistudio.google.com/docs/image-generation.md" in url:
            return _FakeResponse(
                url,
                b"gemini-nano-banana-3 Native alpha transparency Hard mask-based editing gemini-3.1-flash-image Nano Banana 2 512px",
            )
        if "aistudio.google.com/docs/video.md" in url:
            return _FakeResponse(url, b"veo-3.1-generate-preview October 22, 2026")
        if "docs.cloud.google.com/gemini/platform/models/video/video-gen-prompt-guide.md.txt" in url:
            return _FakeResponse(url, b"Anatomy of a prompt Negative prompts Audio Gemini Omni Flash")
        if "docs.cloud.google.com/gemini-enterprise-agent-platform/models/veo/3-1-generate.md.txt" in url:
            return _FakeResponse(
                url,
                b"veo-3.1-generate-001 veo-3.1-fast-generate-001 veo-3.1-lite-generate-001",
            )
        if "docs.bfl.ai/guides/prompting_guide_flux2.md" in url:
            return _FakeResponse(url, b"FLUX.2 No negative prompts Subject + Action + Style + Context")
        if "docs.bfl.ai/flux_2/flux2_image_editing.md" in url:
            return _FakeResponse(url, b"FLUX.2 Image Editing klein")
        if "docs.bfl.ai/flux_3_1/flux31_image_overview.md" in url:
            return _FakeResponse(url, b"FLUX 3.1 Image up to 4K 10 reference images")
        if "docs.bfl.ai/flux_3_1/flux31_image_edit.md" in url:
            return _FakeResponse(url, b"match_first_image Painted masks Bounding boxes")
        if "docs.bfl.ai/guides/prompting_summary.md" in url:
            return _FakeResponse(url, b"FLUX 3 Image image 1")
        if "docs.bfl.ai/flux_3_1/flux31_video_overview.md" in url:
            return _FakeResponse(url, b"FLUX 3.1 Video synchronized audio")
        if "docs.bfl.ai/guides/prompting_video_omni_reference.md" in url:
            return _FakeResponse(url, b"Omni Reference image 1 video 1 audio 1")
        if "docs.bfl.ai/guides/prompting_video_overview.md" in url:
            return _FakeResponse(url, b"Video Generation with FLUX FLUX Video Edit")
        if "docs.bfl.ai/flux_3/flux3_image_klein.md" in url:
            return _FakeResponse(url, b"FLUX 3 Image Klein Always run a prompt upsampler FLUX Kommunity License")
        if "huggingface.co/api/models/black-forest-labs/flux-3-image-klein" in url:
            return _FakeResponse(
                url,
                json.dumps(
                    {
                        "sha": "3b767ff9b5261d71645e2ec49d87d298d955238d",
                        "lastModified": "2026-11-19T14:15:56.000Z",
                        "gated": "auto",
                        "cardData": {"license": "other", "license_name": "flux-kommunity-license"},
                    }
                ).encode(),
            )
        if "huggingface.co/api/models/HiDream-ai/HiDream-O1-Image" in url:
            return _FakeResponse(
                url,
                json.dumps(
                    {
                        "sha": "0b0901d99f200389e138c61946af1185f5f49a13",
                        "lastModified": "2026-06-22T07:53:39.000Z",
                        "gated": False,
                        "cardData": {"license": "mit"},
                    }
                ).encode(),
            )
        if "api.github.com/repos/HiDream-ai/HiDream-O1-Image/commits?path=README.md" in url:
            return _FakeResponse(
                url,
                json.dumps([{"sha": "2c2d29ff729e48f33e41f49edfdbd81d5ac103b4", "commit": {"committer": {"date": "2026-06-22T07:50:58Z"}, "message": "ok"}}]).encode(),
            )
        if "api.github.com/repos/HiDream-ai/HiDream-O1-Image/commits?path=LICENSE" in url:
            return _FakeResponse(
                url,
                json.dumps([{"sha": "4d3da883eeb358f873d8b8ae8e52ee08d4610a5a", "commit": {"committer": {"date": "2026-05-08T18:26:53Z"}, "message": "ok"}}]).encode(),
            )
        if "huggingface.co/api/models/Wan-AI/Wan2.2-TI2V-5B-Diffusers" in url:
            return _FakeResponse(
                url,
                json.dumps({"sha": "b8fff7315c768468a5333511427288870b2e9635", "lastModified": "2025-08-09T03:35:40.000Z", "gated": False, "cardData": {"license": "apache-2.0"}}).encode(),
            )
        if "api.github.com/repos/Wan-Video/Wan2.2/commits?path=" in url:
            return _FakeResponse(
                url,
                json.dumps([{"sha": "fa96d0963f1aef3b0f9dd312296d54b13e2da538", "commit": {"committer": {"date": "2025-07-28T11:51:57Z"}, "message": "ok"}}]).encode(),
            )
        if "huggingface.co/api/models/Lightricks/LTX-2.5-Diffusers" in url:
            return _FakeResponse(
                url,
                json.dumps({"sha": "6c8059af7e66620e0c6bab3237cd591e2fdf61b7", "lastModified": "2026-11-30T14:23:50.000Z", "gated": "auto", "cardData": {"license": "other", "license_name": "ltx-2.x-community-license-agreement"}}).encode(),
            )
        if "api.github.com/repos/Lightricks/LTX-2/commits?path=LICENSE-2_x" in url:
            return _FakeResponse(
                url,
                json.dumps([{"sha": "b01610b54a9bdb30dba93335257f8226cfacc791", "commit": {"committer": {"date": "2026-11-19T14:00:24Z"}, "message": "ok"}}]).encode(),
            )
        if "api.github.com/repos/Lightricks/LTX-2/commits?path=packages/ltx-core/" in url:
            return _FakeResponse(
                url,
                json.dumps([{"sha": "2362161611a61154d342e02724fb8fe58efd455d", "commit": {"committer": {"date": "2026-08-11T18:54:00Z"}, "message": "ok"}}]).encode(),
            )
        if "openrouter.ai/api/v1/images/models" in url:
            return _FakeResponse(
                url,
                json.dumps(
                    {
                        "data": [
                            {
                                "id": "google/gemini-nano-banana-3",
                                "created": 1796749366,
                                "input_modalities": [{"type": "image", "supported_inputs": {"references": {"min": 0, "max": 14}}}, {"type": "text"}],
                                "supported_parameters": {"aspect_ratio": {}, "background": {}, "input_references": {}, "resolution": {"values": ["1K", "2K", "4K", "8K"]}},
                            },
                            {
                                "id": "black-forest-labs/flux-3-1-image",
                                "created": 1796323632,
                                "input_modalities": [{"type": "image", "supported_inputs": {"references": {"min": 0, "max": 10}}}],
                                "supported_parameters": {"aspect_ratio": {}, "input_references": {}, "quality": {}, "resolution": {"values": ["1K", "1.5K", "2K", "2.5K", "3.5K", "4K"]}},
                            },
                            {
                                "id": "bytedance-seed/seedream-5-5",
                                "created": 1794517601,
                                "input_modalities": [{"type": "image", "supported_inputs": {"references": {"min": 0, "max": 10}}}],
                                "supported_parameters": {"aspect_ratio": {}, "background": {}, "input_references": {}, "output_format": {}, "resolution": {"values": ["1K", "1.5K", "2K"]}},
                            },
                        ]
                    }
                ).encode(),
            )
        if "openrouter.ai/api/v1/videos/models" in url:
            return _FakeResponse(
                url,
                json.dumps(
                    {
                        "data": [
                            {
                                "id": "google/veo-3.1",
                                "canonical_slug": "google/veo-3.1-20260320",
                                "supported_resolutions": ["720p", "1080p", "4K"],
                                "supported_frame_images": ["first_frame", "last_frame"],
                                "generate_audio": True,
                            },
                            {
                                "id": "google/veo-3.1-lite",
                                "canonical_slug": "google/veo-3.1-lite-20260331",
                                "supported_resolutions": ["720p", "1080p"],
                                "supported_frame_images": ["first_frame", "last_frame"],
                                "generate_audio": True,
                            },
                            {
                                "id": "black-forest-labs/flux-3-1-video",
                                "canonical_slug": "black-forest-labs/flux-3-1-video-20261209",
                                "supported_resolutions": ["720p", "1080p", "2K", "4K"],
                                "supported_frame_images": ["first_frame"],
                                "generate_audio": True,
                            },
                            {
                                "id": "bytedance/seedance-2.6",
                                "canonical_slug": "bytedance/seedance-2.6-20261218",
                                "supported_resolutions": ["720p", "1080p", "4K"],
                                "supported_frame_images": ["first_frame", "last_frame"],
                                "generate_audio": True,
                            },
                        ]
                    }
                ).encode(),
            )
        raise AssertionError(f"unexpected URL in test mock: {url}")

    def test_100_percent_display_name_and_canonical_id_round_trip(self) -> None:
        with patch.object(prompt_guides, "urlopen") as net:
            for entry in self.reg["models"]:
                for query in (entry["canonical_id"], entry["display_name"]):
                    with self.subTest(query=query):
                        res, rc = prompt_guides.lookup_guide(
                            query,
                            registry=self.reg,
                            offline=True,
                            commercial=False,
                            now=self.now,
                        )
                        if entry["status"] == "deprecated":
                            self.assertEqual(rc, 2)
                            self.assertEqual(res["status"], "deprecated_model")
                        else:
                            self.assertEqual(rc, 0)
                            self.assertEqual(res["status"], "ok")
                            self.assertEqual(res["canonical_id"], entry["canonical_id"])
                            self.assertEqual(res["tasks"], entry["tasks"])
            net.assert_not_called()

    def test_correct_selection_nano_banana_3_vs_nano_banana_2_no_mixup(self) -> None:
        with patch.object(prompt_guides, "urlopen", side_effect=self._mock_live_ok):
            nb3, rc3 = prompt_guides.lookup_guide("Nano Banana 3", registry=self.reg, now=self.now)
            nb2, rc2 = prompt_guides.lookup_guide("Nano Banana 2", registry=self.reg, now=self.now)

        self.assertEqual(rc3, 0)
        self.assertEqual(nb3["canonical_id"], "gemini-nano-banana-3")
        self.assertTrue(nb3["freshness_verified"])
        self.assertTrue(nb3["live_pin_verified"])
        self.assertFalse(nb3["stale"])
        self.assertEqual(nb3["sources"][1]["pinned_commit"], "c094b75972b53c56e3dbe4b21b34ba612e1aa293")
        self.assertTrue(any("RGBA" in r or "transparent" in r for r in nb3["guide"]["prompt_rules"]))

        self.assertEqual(rc2, 0)
        self.assertEqual(nb2["canonical_id"], "gemini-3.1-flash-image")
        self.assertTrue(nb2["freshness_verified"])
        self.assertEqual(nb2["sources"][1]["pinned_commit"], "b5cee0fc2e14d48da0d8a822bf857dc1b77606cc")
        self.assertTrue(nb2["sources"][1]["historical_pin"])
        self.assertTrue(any("512px" in r for r in nb2["guide"]["prompt_rules"]))

    def test_correct_selection_veo_ga_vs_veo_lite_and_open_editors(self) -> None:
        with patch.object(prompt_guides, "urlopen", side_effect=self._mock_live_ok):
            veo, rc_veo = prompt_guides.lookup_guide("Veo 3.1", registry=self.reg, now=self.now)
            lite, rc_lite = prompt_guides.lookup_guide("veo-3.1-lite", registry=self.reg, now=self.now)
            qwen, rc_qwen = prompt_guides.lookup_guide(
                "Qwen-Image-Edit-2511", registry=self.reg, privacy="private", now=self.now
            )
            flux, rc_flux = prompt_guides.lookup_guide(
                "FLUX.2-klein-4B", registry=self.reg, privacy="private", now=self.now
            )

        self.assertEqual((rc_veo, rc_lite), (0, 0))
        self.assertEqual(veo["canonical_id"], "veo-3.1-generate-001")
        self.assertIn("4K", veo["guide"]["parameters"]["resolutions"]["supported"])
        self.assertEqual(lite["canonical_id"], "veo-3.1-lite-generate-001")
        self.assertEqual(lite["guide"]["parameters"]["resolutions"]["supported"], ["720p", "1080p"])
        self.assertFalse(lite["guide"]["parameters"]["resolutions"]["4k_supported"])

        self.assertEqual(rc_qwen, 0)
        self.assertEqual(qwen["canonical_id"], "Qwen/Qwen-Image-Edit-2511")
        self.assertIn("license_note", qwen)
        self.assertTrue(qwen["installed_on_solapsvs"])
        self.assertTrue(qwen["guide"]["vram_receipts"][0]["verified"])

        self.assertEqual(rc_flux, 0)
        self.assertEqual(flux["commercial_status"], "permissive_apache_2_0")
        self.assertIn("license_note", flux)
        self.assertFalse(flux["installed_on_solapsvs"])

    def test_separator_normalization_and_solapsvs_filename_aliases(self) -> None:
        cases = {
            "FLUX.3-Image-Klein": "black-forest-labs/flux-3-image-klein",
            "Wan2_2-TI2V-5B": "Wan-AI/Wan2.2-TI2V-5B-Diffusers",
            "qwen_image_edit_2511_fp8mixed": "Qwen/Qwen-Image-Edit-2511",
            "qwen_image_2512_fp8_e4m3fn": "Qwen/Qwen-Image-2512",
            "flux.2 klein 4b": "black-forest-labs/FLUX.2-klein-4B",
            "nano_banana_3": "gemini-nano-banana-3",
            "veo-3.1-fast": "veo-3.1-generate-001",
            "veo-3.1-lite": "veo-3.1-lite-generate-001",
            "gemini-3.1-flash-image-preview": "gemini-3.1-flash-image",
            "gemini-3-pro-image-preview": "gemini-3-pro-image",
            "ltx-2.5-22b": "Lightricks/LTX-2.5-Diffusers",
            "ltx-2.3": "Lightricks/LTX-2.3",
            "seedance-2.6-20261218": "bytedance/seedance-2.6",
        }
        with patch.object(prompt_guides, "urlopen") as net:
            for query, expected in cases.items():
                with self.subTest(query=query):
                    res, rc = prompt_guides.lookup_guide(
                        query, registry=self.reg, offline=True, now=self.now
                    )
                    self.assertEqual(rc, 0)
                    self.assertEqual(res["canonical_id"], expected)
            net.assert_not_called()

    def test_wrong_unconfirmed_ambiguous_and_deprecated_versions_never_substitute(self) -> None:
        with patch.object(prompt_guides, "urlopen") as net:
            for query, expected_status in (
                ("Nano Banana 4", "unknown_model"),
                ("Qwen-Image-Edit-2599", "unknown_model"),
                ("Nano Banana", "ambiguous_version"),
                ("Veo", "ambiguous_version"),
                ("FLUX.2 Klein", "ambiguous_version"),
                ("FLUX 3", "ambiguous_version"),
                ("FLUX 3.1", "ambiguous_version"),
                ("flux-3-1", "ambiguous_version"),
                ("gpt-image", "ambiguous_version"),
                ("gpt image", "ambiguous_version"),
                ("qwen image", "ambiguous_version"),
                ("qwen-image", "ambiguous_version"),
                ("microsoft/mage", "ambiguous_version"),
                ("Wan 2.2", "ambiguous_version"),
                ("LTX", "ambiguous_version"),
                ("HiDream", "ambiguous_version"),
                ("Hailuo", "ambiguous_version"),
                ("Recraft", "ambiguous_version"),
                ("Runway", "ambiguous_version"),
                ("Midjourney", "ambiguous_version"),
                ("Kling", "ambiguous_version"),
                ("Ideogram", "ambiguous_version"),
                ("veo-3.1-generate-preview", "deprecated_model"),
                ("veo-3.1-fast-generate-preview", "deprecated_model"),
                ("Imagen 4", "deprecated_model"),
                ("imagen-3.0-generate-002", "deprecated_model"),
                ("imagen-4.0-generate-001", "deprecated_model"),
                ("google/imagen-4", "deprecated_model"),
            ):
                with self.subTest(query=query):
                    res, rc = prompt_guides.lookup_guide(query, registry=self.reg, now=self.now)
                    self.assertEqual(rc, 2)
                    self.assertEqual(res["status"], expected_status)
                    self.assertFalse(res["substituted"])
                    self.assertFalse(res["allowed"])
                    self.assertIsNone(res["guide"])
            net.assert_not_called()

    def test_related_family_entries_filters_stopwords_and_caps_results(self) -> None:
        res, rc = prompt_guides.lookup_guide(
            "SuperUnknown-Image-2026-Pro", registry=self.reg, offline=True, now=self.now
        )
        self.assertEqual(rc, 2)
        self.assertEqual(res["status"], "unknown_model")
        self.assertEqual(res["related_versions"], [])

        res2, _ = prompt_guides.lookup_guide(
            "Nano Banana 99", registry=self.reg, offline=True, now=self.now
        )
        self.assertLessEqual(len(res2["related_versions"]), 5)
        self.assertTrue(all("nano" in r["display_name"].lower() for r in res2["related_versions"]))

    def test_privacy_and_commercial_restrictions_enforced_without_substitution(self) -> None:
        with patch.object(prompt_guides, "urlopen") as net:
            priv_nb3, rc1 = prompt_guides.lookup_guide(
                "Nano Banana 3", registry=self.reg, privacy="private", now=self.now
            )
            self.assertEqual(rc1, 3)
            self.assertEqual(priv_nb3["status"], "blocked_policy")
            self.assertIsNone(priv_nb3["guide"])

            for nc_model in ("FLUX.2-dev", "FLUX.2-klein-9B", "QwenLM/Qwen-Image-2.1"):
                res, rc = prompt_guides.lookup_guide(
                    nc_model, registry=self.reg, commercial=True, now=self.now
                )
                self.assertEqual(rc, 3)
                self.assertEqual(res["status"], "blocked_policy")

            res_ok, rc_ok = prompt_guides.lookup_guide(
                "FLUX.2-dev", registry=self.reg, commercial=False, offline=True, now=self.now
            )
            self.assertEqual(rc_ok, 0)
            self.assertIn("license_note", res_ok)
            net.assert_not_called()

    def test_hybrid_private_mode_strips_external_vendor_ids_and_adjusts_execution_host(self) -> None:
        with patch.object(prompt_guides, "urlopen") as net:
            for q, hosted_key in (
                ("black-forest-labs/FLUX.2-klein-4B", "openrouter"),
                ("black-forest-labs/flux-3-image-klein", "bfl_api"),
                ("MiniMaxAI/MiniMax-H3-Image", "openrouter"),
            ):
                priv, rc_p = prompt_guides.lookup_guide(
                    q, registry=self.reg, privacy="private", offline=True, now=self.now
                )
                pub, rc_u = prompt_guides.lookup_guide(
                    q, registry=self.reg, privacy="public", offline=True, now=self.now
                )
                self.assertEqual((rc_p, rc_u), (0, 0))
                self.assertNotIn(hosted_key, priv["vendor_ids"])
                self.assertIn("huggingface", priv["vendor_ids"])
                self.assertEqual(priv["execution_host"], "solapsvs (Tailscale, 32 GB RTX 5090)")
                self.assertIn(hosted_key, pub["vendor_ids"])
                self.assertIn("optional hosted API", pub["execution_host"])
            net.assert_not_called()

    def test_private_prompt_injection_rejected_locally_with_zero_network_calls(self) -> None:
        with patch.object(prompt_guides, "urlopen") as net:
            for bad in (
                "Sabong Girls secret character prompt\nwith newline",
                "x" * 150,
                "https://evil.example/steal?prompt=secret",
                "model?prompt=secret",
                "",
            ):
                res, rc = prompt_guides.lookup_guide(bad, registry=self.reg, now=self.now)
                self.assertEqual(rc, 2)
                self.assertEqual(res["status"], "invalid_query")
                self.assertIsNone(res["guide"])
            net.assert_not_called()

    def test_live_pin_verified_beats_14d_cliff_while_offline_stays_stale_and_review_due_warns(self) -> None:
        # 1. 20 days after verified_at (>14d cap, <30d cadence): LIVE pin match -> NOT stale!
        day20 = datetime(2027, 1, 19, 12, 0, 0, tzinfo=timezone.utc)
        with patch.object(prompt_guides, "urlopen", side_effect=self._mock_live_ok):
            live20, rc = prompt_guides.lookup_guide("Nano Banana 3", registry=self.reg, now=day20)
        self.assertEqual(rc, 0)
        self.assertTrue(live20["live_pin_verified"])
        self.assertTrue(live20["freshness_verified"])
        self.assertFalse(live20["stale"])
        self.assertFalse(live20["review_due"])

        # 2. 45 days after verified_at (>30d cadence): LIVE pin match -> review_due=True soft warn, still NOT stale!
        day45 = datetime(2027, 2, 13, 12, 0, 0, tzinfo=timezone.utc)
        with patch.object(prompt_guides, "urlopen", side_effect=self._mock_live_ok):
            live45, rc45 = prompt_guides.lookup_guide("Nano Banana 3", registry=self.reg, now=day45)
        self.assertEqual(rc45, 0)
        self.assertTrue(live45["live_pin_verified"])
        self.assertTrue(live45["freshness_verified"])
        self.assertFalse(live45["stale"])
        self.assertTrue(live45["review_due"])
        self.assertTrue(any("review due" in w.lower() for w in live45["warnings"]))

        # 3. Same date OFFLINE -> stale=True and freshness_verified=False!
        off20, _ = prompt_guides.lookup_guide("Nano Banana 3", registry=self.reg, offline=True, now=day20)
        self.assertFalse(off20["live_pin_verified"])
        self.assertTrue(off20["stale"])
        self.assertFalse(off20["freshness_verified"])
        self.assertTrue(any("stale" in w.lower() for w in off20["warnings"]))

        # 4. Future verified_at timestamp -> ALWAYS stale even offline or live!
        past_now = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
        res_fut, _ = prompt_guides.lookup_guide("Nano Banana 3", registry=self.reg, offline=True, now=past_now)
        self.assertTrue(res_fut["stale"])
        self.assertTrue(any("future" in w.lower() for w in res_fut["warnings"]))

    def test_openrouter_image_catalog_happy_drift_missing_and_capability_diff(self) -> None:
        or_img_url = "https://openrouter.ai/api/v1/images/models"
        with patch.object(prompt_guides, "urlopen", side_effect=self._mock_live_ok):
            ok, rc = prompt_guides.lookup_guide("Seedream 5.5", registry=self.reg, now=self.now)
        self.assertEqual(rc, 0)
        self.assertTrue(ok["freshness_verified"])
        self.assertEqual(ok["update_status"], "up_to_date")

        # Capability drift (4K added or max_refs lowered) without created change -> upstream_updated + stale
        cap_drift = json.dumps(
            {
                "data": [
                    {
                        "id": "bytedance-seed/seedream-5-5",
                        "created": 1794517601,
                        "input_modalities": [{"type": "image", "supported_inputs": {"references": {"min": 0, "max": 4}}}],
                        "supported_parameters": {"aspect_ratio": {}, "background": {}, "input_references": {}, "output_format": {}, "resolution": {"values": ["1K", "2K", "4K"]}},
                    }
                ]
            }
        ).encode()
        with patch.object(prompt_guides, "urlopen", return_value=_FakeResponse(or_img_url, cap_drift)):
            drifted, _ = prompt_guides.lookup_guide("Seedream 5.5", registry=self.reg, now=self.now)
        self.assertTrue(drifted["stale"])
        self.assertEqual(drifted["update_status"], "upstream_updated")
        self.assertTrue(any("max_references" in w for w in drifted["warnings"]))

        # Created timestamp changed -> upstream_updated + stale
        ts_drift = json.dumps(
            {
                "data": [
                    {
                        "id": "bytedance-seed/seedream-5-5",
                        "created": 1800000000,
                        "input_modalities": [{"type": "image", "supported_inputs": {"references": {"min": 0, "max": 10}}}],
                        "supported_parameters": {"aspect_ratio": {}, "background": {}, "input_references": {}, "output_format": {}, "resolution": {"values": ["1K", "1.5K", "2K"]}},
                    }
                ]
            }
        ).encode()
        with patch.object(prompt_guides, "urlopen", return_value=_FakeResponse(or_img_url, ts_drift)):
            drifted_ts, _ = prompt_guides.lookup_guide("Seedream 5.5", registry=self.reg, now=self.now)
        self.assertTrue(drifted_ts["stale"])
        self.assertEqual(drifted_ts["update_status"], "upstream_updated")

        # Missing from catalog -> source_missing + stale
        with patch.object(prompt_guides, "urlopen", return_value=_FakeResponse(or_img_url, b'{"data": []}')):
            miss, _ = prompt_guides.lookup_guide("Seedream 5.5", registry=self.reg, now=self.now)
        self.assertTrue(miss["stale"])
        self.assertEqual(miss["update_status"], "source_missing")

        # Malformed created / non-dict -> invalid_metadata + stale
        for bad in ({"data": [{"id": "bytedance-seed/seedream-5-5", "created": None}]}, {"data": "oops"}):
            with patch.object(prompt_guides, "urlopen", return_value=_FakeResponse(or_img_url, json.dumps(bad).encode())):
                res_bad, _ = prompt_guides.lookup_guide("Seedream 5.5", registry=self.reg, now=self.now)
            self.assertTrue(res_bad["stale"])
            self.assertEqual(res_bad["update_status"], "invalid_metadata")

    def test_openrouter_video_catalog_happy_drift_capability_diff_and_malformed(self) -> None:
        or_url = "https://openrouter.ai/api/v1/videos/models"
        with patch.object(prompt_guides, "urlopen", side_effect=self._mock_live_ok):
            res_ok, rc_ok = prompt_guides.lookup_guide("bytedance/seedance-2.6", registry=self.reg, now=self.now)
        self.assertEqual(rc_ok, 0)
        self.assertTrue(res_ok["freshness_verified"])

        # Capability drift (audio flipped to False while slug unchanged) -> upstream_updated + stale
        audio_drift = json.dumps(
            {
                "data": [
                    {
                        "id": "bytedance/seedance-2.6",
                        "canonical_slug": "bytedance/seedance-2.6-20261218",
                        "supported_resolutions": ["720p", "1080p", "4K"],
                        "supported_frame_images": ["first_frame", "last_frame"],
                        "generate_audio": False,
                    }
                ]
            }
        ).encode()
        with patch.object(prompt_guides, "urlopen", return_value=_FakeResponse(or_url, audio_drift)):
            res_cap, _ = prompt_guides.lookup_guide("bytedance/seedance-2.6", registry=self.reg, now=self.now)
        self.assertTrue(res_cap["stale"])
        self.assertEqual(res_cap["update_status"], "upstream_updated")
        self.assertTrue(any("generate_audio" in w for w in res_cap["warnings"]))

        # Null/missing/bad canonical_slug -> invalid_metadata
        for bad_payload in (
            {"data": [{"id": "bytedance/seedance-2.6", "canonical_slug": None}]},
            {"data": [{"id": "bytedance/seedance-2.6", "canonical_slug": ""}]},
            {"data": 123},
            None,
        ):
            with patch.object(prompt_guides, "urlopen", return_value=_FakeResponse(or_url, json.dumps(bad_payload).encode())):
                res_bad, _ = prompt_guides.lookup_guide("bytedance/seedance-2.6", registry=self.reg, now=self.now)
            self.assertTrue(res_bad["stale"])
            self.assertEqual(res_bad["update_status"], "invalid_metadata")

    def test_models_batch_deduplicates_http_calls(self) -> None:
        call_urls: list[str] = []

        def _counting_mock(req, timeout=20.0):
            call_urls.append(req.full_url)
            return self._mock_live_ok(req, timeout=timeout)

        with patch.object(prompt_guides, "urlopen", side_effect=_counting_mock):
            batch, rc = prompt_guides.lookup_models_batch(
                ["gemini-nano-banana-3", "gemini-3.1-flash-image", "Seedream 5.5"],
                registry=self.reg,
                now=self.now,
                use_gh_cli=False,
            )
        self.assertEqual(rc, 0)
        self.assertEqual(batch["status"], "ok")
        self.assertEqual(batch["ok_count"], 3)
        # aistudio.google.com/docs/image-generation.md is shared by NB3 & NB2 -> fetched ONCE
        self.assertEqual(
            sum(1 for u in call_urls if "aistudio.google.com/docs/image-generation.md" in u), 1
        )
        # openrouter.ai/api/v1/images/models is shared by NB3 & Seedream 5.5 -> fetched ONCE
        self.assertEqual(
            sum(1 for u in call_urls if "openrouter.ai/api/v1/images/models" in u), 1
        )

    def test_list_filters_task_privacy_deployment_family_installed_inventory_compact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inv = Path(tmp) / "probe.json"
            inv.write_text(
                json.dumps(
                    {
                        "models": {
                            "buckets": {
                                "diffusion_models": [
                                    {"name": "qwen_image_edit_2511_fp8mixed.safetensors"}
                                ]
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            out = io.StringIO()
            with patch.object(prompt_guides, "urlopen") as net, patch("sys.stdout", out):
                rc = prompt_guides.main(
                    [
                        "--list",
                        "--task",
                        "edit",
                        "--privacy",
                        "private",
                        "--deployment",
                        "local",
                        "--installed",
                        "--inventory",
                        str(inv),
                        "--compact",
                    ]
                )
                net.assert_not_called()
            self.assertEqual(rc, 0)
            listed = json.loads(out.getvalue())
            self.assertEqual([m["canonical_id"] for m in listed["models"]], ["Qwen/Qwen-Image-Edit-2511"])
            self.assertLess(len(out.getvalue().encode("utf-8")), 500)

    def test_check_all_verifies_active_non_commercial_and_deprecated_sources(self) -> None:
        mini_reg = {
            "schema_version": 2,
            "verified_at": "2026-12-30T00:00:00Z",
            "default_max_age_days": 14,
            "models": [
                next(m for m in self.reg["models"] if m["canonical_id"] == "gemini-nano-banana-3"),
                next(m for m in self.reg["models"] if m["canonical_id"] == "veo-3.1-generate-preview"),
                next(m for m in self.reg["models"] if m["canonical_id"] == "black-forest-labs/FLUX.2-klein-4B"),
            ],
        }
        with patch.object(prompt_guides, "urlopen", side_effect=self._mock_live_ok):
            summary, rc = prompt_guides.check_all_models(
                registry=mini_reg, now=self.now, use_gh_cli=False, fail_on_stale=True
            )
        self.assertEqual(rc, 0)
        self.assertEqual(summary["total_models"], 3)
        self.assertEqual(summary["live_verified_count"], 3)
        dep_row = next(r for r in summary["models"] if r["canonical_id"] == "veo-3.1-generate-preview")
        self.assertEqual(dep_row["network_status"], "live")
        self.assertTrue(dep_row["freshness_verified"])

    def test_legacy_single_json_registry_backwards_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            legacy = Path(tmp) / "prompt-guides.json"
            legacy.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "verified_at": "2026-12-30T00:00:00Z",
                        "default_max_age_days": 14,
                        "authority": "test",
                        "ambiguous_families": {},
                        "models": [
                            next(m for m in self.reg["models"] if m["canonical_id"] == "gemini-nano-banana-3")
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = prompt_guides.main(["--registry", str(legacy), "--model", "Nano Banana 3", "--offline"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["canonical_id"], "gemini-nano-banana-3")

    def test_upstream_commit_update_doc_404_and_fail_on_stale(self) -> None:
        def _updated_github(req, timeout=20.0):
            if "api.github.com" in req.full_url:
                return _FakeResponse(
                    req.full_url,
                    json.dumps([{"sha": "a" * 40, "commit": {"committer": {"date": "2026-12-31T00:00:00Z"}, "message": "upd"}}]).encode(),
                )
            return self._mock_live_ok(req, timeout=timeout)

        with patch.object(prompt_guides, "urlopen", side_effect=_updated_github):
            res, rc = prompt_guides.lookup_guide("Nano Banana 3", registry=self.reg, now=self.now, use_gh_cli=False)
        self.assertEqual(rc, 0)
        self.assertTrue(res["stale"])
        self.assertEqual(res["update_status"], "upstream_updated")

        out = io.StringIO()
        with patch.object(prompt_guides, "urlopen", side_effect=_updated_github), patch("sys.stdout", out):
            self.assertEqual(prompt_guides.main(["--model", "Nano Banana 3", "--fail-on-stale", "--no-gh-cli"]), 4)

        def _doc_404(req, timeout=20.0):
            if "aistudio.google.com" in req.full_url:
                raise HTTPError(req.full_url, 404, "Not Found", {}, None)
            return self._mock_live_ok(req, timeout=timeout)

        with patch.object(prompt_guides, "urlopen", side_effect=_doc_404):
            res404, _ = prompt_guides.lookup_guide("Nano Banana 3", registry=self.reg, now=self.now, use_gh_cli=False)
        self.assertTrue(res404["stale"])
        self.assertEqual(res404["update_status"], "source_missing")

        # Offline / rate limit / network error / HTTP 403, 429, 500, partial failure all exit 4 under --fail-on-stale
        out_off = io.StringIO()
        with patch.object(prompt_guides, "urlopen") as net, patch("sys.stdout", out_off):
            self.assertEqual(
                prompt_guides.main(["--model", "Nano Banana 3", "--offline", "--fail-on-stale", "--no-gh-cli"]), 4
            )
            net.assert_not_called()

        for label, exc_factory in (
            ("http_403_all", lambda url: HTTPError(url, 403, "Forbidden", {}, None)),
            ("http_429_all", lambda url: HTTPError(url, 429, "Too Many Requests", {}, None)),
            ("http_500_all", lambda url: HTTPError(url, 500, "Server Error", {}, None)),
            ("oserror_all", lambda url: OSError("connection reset by peer")),
        ):
            def _all_fail(req, timeout=20.0, _mk=exc_factory):
                raise _mk(req.full_url)

            out_err = io.StringIO()
            with self.subTest(case=label), patch.object(prompt_guides, "urlopen", side_effect=_all_fail), patch(
                "sys.stdout", out_err
            ):
                rc_err = prompt_guides.main(["--model", "Nano Banana 3", "--fail-on-stale", "--no-gh-cli"])
                self.assertEqual(rc_err, 4)
                payload_err = json.loads(out_err.getvalue())
                self.assertFalse(payload_err["freshness_verified"])

        # Partial failure: GitHub returns 403/500/OSError while doc & OpenRouter succeed -> still rc=4!
        for label, exc_factory in (
            ("partial_403", lambda url: HTTPError(url, 403, "Forbidden", {}, None)),
            ("partial_429", lambda url: HTTPError(url, 429, "Rate Limited", {}, None)),
            ("partial_500", lambda url: HTTPError(url, 500, "Internal Error", {}, None)),
            ("partial_oserror", lambda url: OSError("network unreachable")),
        ):
            def _partial_fail(req, timeout=20.0, _mk=exc_factory):
                if "api.github.com" in req.full_url:
                    raise _mk(req.full_url)
                return self._mock_live_ok(req, timeout=timeout)

            out_part = io.StringIO()
            with self.subTest(case=label), patch.object(prompt_guides, "urlopen", side_effect=_partial_fail), patch(
                "sys.stdout", out_part
            ):
                rc_part = prompt_guides.main(["--model", "Nano Banana 3", "--fail-on-stale", "--no-gh-cli"])
                self.assertEqual(rc_part, 4)
                payload_part = json.loads(out_part.getvalue())
                self.assertEqual(payload_part["network_status"], "partial")
                self.assertFalse(payload_part["freshness_verified"])

    def test_targeted_lookup_and_live_compact_byte_budget(self) -> None:
        with patch.object(prompt_guides, "urlopen", side_effect=self._mock_live_ok):
            res_nb3, _ = prompt_guides.lookup_guide("Nano Banana 3", registry=self.reg, now=self.now, use_gh_cli=False)
            res_ltx, _ = prompt_guides.lookup_guide("LTX-2.5", registry=self.reg, now=self.now, use_gh_cli=False)
        enc_nb3 = json.dumps(res_nb3, separators=(",", ":")).encode("utf-8")
        enc_ltx = json.dumps(res_ltx, separators=(",", ":")).encode("utf-8")
        self.assertLess(len(enc_nb3), 5000)
        self.assertLess(len(enc_ltx), 6000)
        self.assertNotIn("source_checks", res_ltx)
        self.assertNotIn("sources", res_ltx["guide"])

    def test_github_token_scoping_validation_and_secret_redaction(self) -> None:
        seen_headers: list[tuple[str, dict[str, str]]] = []
        fake_token = "gho_FAKE_UNIT_TEST_TOKEN_DO_NOT_LEAK"

        def _capture(req, timeout=20.0):
            seen_headers.append((req.full_url, dict(req.header_items())))
            resp = self._mock_live_ok(req, timeout=timeout)
            if "api.github.com" in req.full_url:
                resp.headers = {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": "4999"}
            return resp

        with patch.dict(prompt_guides.environ, {"GITHUB_TOKEN": fake_token}, clear=False), patch.object(
            prompt_guides, "urlopen", side_effect=_capture
        ):
            res, rc = prompt_guides.lookup_guide(
                "Nano Banana 3", registry=self.reg, now=self.now, use_gh_cli=False, verbose=True
            )
        self.assertEqual(rc, 0)
        self.assertNotIn(fake_token, json.dumps(res))
        for url, hdrs in seen_headers:
            if "api.github.com" in url:
                self.assertEqual(hdrs.get("Authorization"), f"Bearer {fake_token}")
            else:
                self.assertIsNone(hdrs.get("Authorization"))

        # Malformed token rejected + transport secret redacted
        bad_token = "gho_SUPERSECRET123\nX-Injected: 1"
        with patch.dict(prompt_guides.environ, {"GITHUB_TOKEN": bad_token}, clear=False):
            tok, mode = prompt_guides._get_github_token(use_gh_cli=False)
        self.assertIsNone(tok)
        self.assertEqual(mode, "unauthenticated")

        nb3_entry = next(m for m in self.reg["models"] if m["canonical_id"] == "gemini-nano-banana-3")
        gh_src = next(s for s in nb3_entry["sources"] if s["kind"] == "github_file")
        valid_secret = "gho_VALIDSECRET99999"

        def _err_with_secret(req, timeout=20.0):
            raise OSError(f"proxy rejected Authorization: Bearer {valid_secret}")

        with patch.object(prompt_guides, "urlopen", side_effect=_err_with_secret):
            chk_err = prompt_guides._check_source_live(gh_src, github_token=valid_secret, github_auth_mode="env")
        self.assertNotIn(valid_secret, json.dumps(chk_err))
        self.assertIn("[REDACTED]", json.dumps(chk_err))

    def test_untrusted_host_redirects_opener_and_byte_cap(self) -> None:
        from urllib.request import Request

        for bad_url, pattern in (
            ("https://untrusted.example.com/guide.md", "untrusted host"),
            ("http://aistudio.google.com/docs/image-generation.md", "non-HTTPS"),
            ("https://github.com:8443/foo", "non-443 port"),
            ("https://user:pass@api.github.com/repos/a/b", "embedded credentials"),
            ("https://docs.bfl.ai/foo\r\nInjected: 1", "malformed URL"),
        ):
            with self.subTest(url=bad_url), self.assertRaisesRegex(ValueError, pattern):
                prompt_guides._validate_url(bad_url)

        class _ClosableFP:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        handler = prompt_guides._SafeRedirectHandler()
        orig = Request(
            "https://api.github.com/repos/google-gemini/cookbook/commits",
            headers={"Authorization": "Bearer gho_SECRET_DO_NOT_FORWARD"},
        )
        fp_bad = _ClosableFP()
        with self.assertRaisesRegex(ValueError, "untrusted host"):
            handler.redirect_request(orig, fp_bad, 302, "Found", {}, "https://evil.example/pwn")
        self.assertTrue(fp_bad.closed)

        cross = handler.redirect_request(
            orig, _ClosableFP(), 302, "Found", {}, "https://docs.bfl.ml/guides/prompting_guide_flux2.md"
        )
        self.assertNotIn("Authorization", dict(cross.header_items()))

        opener = prompt_guides._build_safe_opener()
        handler_names = {type(h).__name__ for h in opener.handlers}
        for forbidden in ("ProxyHandler", "HTTPHandler", "FTPHandler", "FileHandler", "DataHandler"):
            self.assertNotIn(forbidden, handler_names)

        with patch.object(
            prompt_guides,
            "urlopen",
            return_value=_FakeResponse("https://docs.bfl.ai/guides/prompting_guide_flux2.md", b"x" * 1024),
        ):
            with self.assertRaisesRegex(ValueError, "byte cap"):
                prompt_guides._http_get("https://docs.bfl.ai/guides/prompting_guide_flux2.md", max_bytes=100)

    def test_repo_branch_path_traversal_and_historical_pin_checks(self) -> None:
        with patch.object(prompt_guides, "urlopen") as net:
            for bad_src in (
                {"kind": "github_file", "label": "bad", "repo": "../etc/passwd", "path": "README.md", "pinned_commit": "a" * 40},
                {"kind": "github_file", "label": "bad", "repo": "org/repo", "path": "../secret", "pinned_commit": "a" * 40},
                {"kind": "github_file", "label": "bad", "repo": "org/repo", "path": "README.md", "branch": "main..evil", "pinned_commit": "a" * 40},
                {"kind": "hf_repo", "label": "bad", "repo": "org/repo#frag", "pinned_sha": "a" * 40},
            ):
                chk = prompt_guides._check_source_live(bad_src)
                self.assertEqual(chk["status"], "invalid_metadata")
                self.assertTrue(chk["stale"])
            net.assert_not_called()

        src = {
            "kind": "github_file",
            "label": "historical NB2 pin",
            "repo": "google-gemini/cookbook",
            "path": "quickstarts/Get_Started_Nano_Banana.ipynb",
            "branch": "main",
            "pinned_commit": "b5cee0fc2e14d48da0d8a822bf857dc1b77606cc",
            "historical_pin": True,
            "historical_note": "Moved on main; keep historical pin.",
            "url": "https://github.com/google-gemini/cookbook/blob/b5cee0fc2e14d48da0d8a822bf857dc1b77606cc/quickstarts/Get_Started_Nano_Banana.ipynb",
        }
        with patch.object(
            prompt_guides,
            "urlopen",
            side_effect=lambda req, timeout=20.0: _FakeResponse(
                req.full_url,
                b'{"sha":"b5cee0fc2e14d48da0d8a822bf857dc1b77606cc"}'
                if "commits/b5cee0fc" in req.full_url
                else b"[]",
            ),
        ):
            chk = prompt_guides._check_source_live(src)
        self.assertEqual(chk["status"], "historical_pin_verified")
        self.assertFalse(chk["stale"])

    def test_empty_sources_and_malformed_hf_github_fail_closed(self) -> None:
        custom_reg = {
            "schema_version": 2,
            "verified_at": "2026-12-30T00:00:00Z",
            "default_max_age_days": 14,
            "authority": "test",
            "ambiguous_families": {},
            "models": [
                {
                    "canonical_id": "test/no-sources",
                    "display_name": "No Sources",
                    "family": "test",
                    "version": "1",
                    "status": "active",
                    "deployment": "local-open-weight",
                    "privacy_class": "local_private_safe",
                    "license_class": "open-weight",
                    "commercial_status": "permissive_apache_2_0",
                    "tasks": ["edit"],
                    "aliases": ["test/no-sources"],
                    "verified_at": "2026-12-30T00:00:00Z",
                    "sources": [],
                    "prompt_rules": [],
                }
            ],
        }
        res, rc = prompt_guides.lookup_guide("test/no-sources", registry=custom_reg, now=self.now)
        self.assertEqual(rc, 0)
        self.assertTrue(res["stale"])
        self.assertEqual(res["update_status"], "no_sources")

        hf_src = {
            "kind": "hf_repo",
            "label": "hf test",
            "repo": "Qwen/Qwen-Image-Edit-2511",
            "pinned_sha": "6f3ccc0b56e431dc6a0c2b2039706d7d26f22cb9",
            "url": "https://huggingface.co/Qwen/Qwen-Image-Edit-2511/tree/6f3ccc0b56e431dc6a0c2b2039706d7d26f22cb9",
        }
        for bad_hf in (b"[]", b"null", b'{"sha": null}', b'{"sha": "not-a-sha"}'):
            with patch.object(
                prompt_guides,
                "urlopen",
                return_value=_FakeResponse("https://huggingface.co/api/models/Qwen/Qwen-Image-Edit-2511", bad_hf),
            ):
                chk = prompt_guides._check_source_live(hf_src)
            self.assertEqual(chk["status"], "invalid_metadata")
            self.assertTrue(chk["stale"])

    def test_solapsvs_media_probe_relpath_inventory_and_incomplete_exclusion(self) -> None:
        probe_payload = {
            "schema_version": 1,
            "models": {
                "buckets": {
                    "diffusion_models": [
                        {"relpath": "qwen_image_edit_2511_fp8mixed.safetensors", "bytes": 20400000000, "status": "ok"},
                    ],
                    "image": [
                        {"relpath": "FLUX.2-dev/ae.safetensors", "bytes": 335000000, "status": "ok"},
                    ],
                    "loras": [
                        {"relpath": "zero.safetensors", "bytes": 0, "status": "zero_bytes"},
                    ],
                },
                "anomalies": [
                    {"relpath": "image/FLUX.2-dev", "issue": "incomplete_no_transformer_weights"},
                    {"relpath": "loras/zero.safetensors", "issue": "zero_bytes"},
                ],
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            inv_path = Path(tmp) / "probe.json"
            inv_path.write_text(json.dumps(probe_payload), encoding="utf-8")
            names = prompt_guides._load_inventory_filenames(inv_path)
            assert names is not None
            self.assertIn("qwen_image_edit_2511_fp8mixed.safetensors", names)
            self.assertNotIn("ae.safetensors", names)
            self.assertNotIn("zero.safetensors", names)
            qwen_res, rc = prompt_guides.lookup_guide(
                "Qwen/Qwen-Image-Edit-2511",
                registry=self.reg,
                offline=True,
                inventory_names=names,
                now=self.now,
            )
            self.assertEqual(rc, 0)
            self.assertTrue(qwen_res["installed_on_solapsvs"])


if __name__ == "__main__":
    unittest.main()
