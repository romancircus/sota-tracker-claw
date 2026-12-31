# SOTA Brief multishot (public) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- ByteDance/Bernini-R@bcede06da86c6c0f6e22f977b5eb6a09d5d9f77d | - | permissive | not-inst | VRAM:unmeasured | comfy:2
- Wan-AI/Wan2.2-TI2V-5B-Diffusers@b8fff7315c768468a5333511427288870b2e9635 | - | permissive | not-inst | VRAM:unmeasured | comfy:0
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298adb81e36757eabebb81d2ba1c0cc70cc | LM 1498#4/AA 1131#13 | minimax-comm | not-inst | VRAM:unmeasured
- sand-ai/MAGI-2@b2622a9d6c127c66ca73d28a73fdd7050f9e171c | AA 1156#7 | magi-model-communi | not-inst | VRAM:unmeasured
## Closed / Hosted
- alibaba/happywan-prime | LM 1484#8/AA 1184#5 | $0.140/$0.280
- bytedance/seedance-2.6 | LM 1571#2/AA 1217#2 | ~$0.622/s
- fal:kling/v4.5-preview/image-to-video | LM 1498#5/AA 1246#1 | $0.066/$0.246/$0.33
- bytedance/seedance-2.6-flash | LM 1571#2/AA 1217#2 | $0.102/$0.204/s
## Techniques
- Chain multi-shot continuity with first+last-frame interpolation (local MiniMax-H3 fl2va; hosted Seedance/Kling/Veo).
- Use native A/V sync (local LTX-2.5/MiniMax-H3; hosted Seedance/Veo/Gemini Omni) for timed dialogue/SFX; mute drafts.
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
## Inline Prompt Rules
- alibaba/happywan-prime: Structure prompts in layered format: Overview, timed beats, camera, and audio. Pitfall: External Alibaba hosted API.
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
- Wan-AI/Wan2.2-TI2V-5B-Diffusers: Keep English prompts focused at 60-200 words describing concrete subject traits. Pitfall: Do not mix explicit camera motion (dolly/tracking) with conflicting static.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
