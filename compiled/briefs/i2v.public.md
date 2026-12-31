# SOTA Brief i2v (public) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- ByteDance/Bernini-R@bcede06da86c6c0f6e22f977b5eb6a09d5d9f77d | - | permissive | not-inst | VRAM:unmeasured | comfy:2
- Comfy-Org/LongCat-Video-Avatar@440839e15db90ec3ccd2dab1a5ac5e5252adec6e | - | permissive | not-inst | VRAM:unmeasured | comfy:0
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298adb81e36757eabebb81d2ba1c0cc70cc | LM 1498#4/AA 1131#13 | minimax-comm | not-inst | VRAM:unmeasured
- Lightricks/LTX-2.5@69ecadd4932572caf956135d41cbcdbd697aa442 | AA 914#43 | ltx-2.x-community- | not-inst | VRAM:unmeasured
## Closed / Hosted
- alibaba/happywan-prime | LM 1484#8/AA 1184#5 | $0.140/$0.280
- bytedance/seedance-2.6 | LM 1571#2/AA 1217#2 | ~$0.622/s
- fal:kling/v4.5-preview/image-to-video | LM 1498#5/AA 1246#1 | $0.066/$0.246/$0.33
- bytedance/seedance-2.6-flash | LM 1571#2/AA 1217#2 | $0.102/$0.204/s
## Techniques
- Chain multi-shot continuity with first+last-frame interpolation (local MiniMax-H3 fl2va; hosted Seedance/Kling/Veo).
- Use native A/V sync (local LTX-2.5/MiniMax-H3; hosted Seedance/Veo/Gemini Omni) for timed dialogue/SFX; mute drafts.
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
## Inline Prompt Rules
- alibaba/happywan-prime: Structure prompts in layered format: Overview, timed beats, camera, and audio. Pitfall: External Alibaba hosted API.
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
