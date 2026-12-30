# SOTA Brief t2v (public) | 2026-12-30T10:58:12Z | ttl=36h | epoch=1798628292 | net=live
Host: solapsvs RTX 5090 32GB (inv 2026-12-30T10:54:46Z; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- ByteDance/Bernini-R@bcede06da8 | - | permissive | INSTALLED | VRAM:unmeasured | comfy:2
- Wan-AI/Wan2.2-T2V-A14B-Diffusers@5be7df9619 | LM 1132#47 | permissive | INSTALLED | VRAM:unmeasured | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298ad | LM 1453#14/AA 1161#9 | minimax-comm | INSTALLED | VRAM:unmeasured
- sand-ai/MAGI-2@b2622a9d6c | AA 1149#14 | magi-model-communi | not-inst | VRAM:unmeasured
## Closed / Hosted
- meta/muse-video-2 | LM 1612#1/AA 1262#2 | ~$0.080/s
- fal:kling/v4.5-preview/text-to-video | LM 1507#6/AA 1270#1 | $0.066/$0.246/$0.33
- fal:pixverse/v7/text-to-video | AA 1207#4 | $0.03552/$0.07104/$0.14208
- alibaba/happywan-prime | LM 1476#10/AA 1195#5 | ~$0.200/s
## Techniques
- Use native A/V sync (local LTX-2.5/MiniMax-H3; hosted Seedance/Veo/Gemini Omni) for timed dialogue/SFX; mute drafts.
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
## Inline Prompt Rules
- meta/muse-video-2: Write grounded visual-evidence motion prompts with explicit camera trajectory. Pitfall: Verified live on OpenRouter (2026-12-30): 720p ONLY and supported_frame_images=[].
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
- Wan-AI/Wan2.2-I2V-A14B-Diffusers: Focus I2V prompts on exact motion progression, subject gestures. Pitfall: Pair matching high-noise and low-noise MoE experts.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
