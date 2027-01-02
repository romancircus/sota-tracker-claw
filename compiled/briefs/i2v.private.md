# SOTA Brief i2v (private) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- ByteDance/Bernini-R@bcede06da86c6c0f6e22f977b5eb6a09d5d9f77d | - | permissive | not-inst | VRAM:unmeasured | comfy:2
- Comfy-Org/LongCat-Video-Avatar@440839e15db90ec3ccd2dab1a5ac5e5252adec6e | - | permissive | not-inst | VRAM:unmeasured | comfy:0
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298adb81e36757eabebb81d2ba1c0cc70cc | LM 1498#4/AA 1131#13 | minimax-comm | not-inst | VRAM:unmeasured
- Lightricks/LTX-2.5@69ecadd4932572caf956135d41cbcdbd697aa442 | AA 914#43 | ltx-2.x-community- | not-inst | VRAM:unmeasured
## Techniques
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
- Add SDPose/Canny/Depth ControlNet or LTX-2.5 IC-LoRAs when text edits stay silhouette-locked (IoU > 0.92).
## Inline Prompt Rules
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
