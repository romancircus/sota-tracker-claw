# SOTA Brief t2v (public) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- Efficient-Large-Model/SANA-Video_2.5@54733dd4edc7cdc535fecc533d7bd6a630a91f0d | - | permissive | not-inst | VRAM:unmeasured | comfy:0
- ByteDance/Bernini-R@bcede06da86c6c0f6e22f977b5eb6a09d5d9f77d | - | permissive | not-inst | VRAM:unmeasured | comfy:2
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298adb81e36757eabebb81d2ba1c0cc70cc | LM 1453#14/AA 1161#9 | minimax-comm | not-inst | VRAM:unmeasured
- sand-ai/MAGI-2@b2622a9d6c127c66ca73d28a73fdd7050f9e171c | AA 1149#14 | magi-model-communi | not-inst | VRAM:unmeasured
## Closed / Hosted
- meta/muse-video-2 | LM 1612#1/AA 1262#2 | ~$0.080/s
- fal:kling/v4.5-preview/text-to-video | LM 1507#6/AA 1270#1 | $0.066/$0.246/$0.33
- fal:pixverse/v7/text-to-video | AA 1207#4 | $0.03552/$0.07104/$0.14208
- alibaba/happywan-prime | LM 1476#10/AA 1195#5 | $0.140/$0.280
## Techniques
- Use native A/V sync (local LTX-2.5/MiniMax-H3; hosted Seedance/Veo/Gemini Omni) for timed dialogue/SFX; mute drafts.
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
## Inline Prompt Rules
- Efficient-Large-Model/SANA-Video_2.5: Structure prompts with explicit visual style (live action, 2D anime, or 3D animation) Pitfall: Not yet installed on solapsvs; verify exact VRAM fit and ComfyUI/Sol-Engine.
- meta/muse-video-2: Write grounded visual-evidence motion prompts with explicit camera trajectory. Pitfall: Verified live on OpenRouter (2026-12-30): 720p ONLY and supported_frame_images=[].
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
