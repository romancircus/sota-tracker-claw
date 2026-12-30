# SOTA Brief i2v (private) | 2026-12-30T10:58:12Z | ttl=36h | epoch=1798628292 | net=live
Host: solapsvs RTX 5090 32GB (inv 2026-12-30T10:54:46Z; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- ByteDance/Bernini-R@bcede06da8 | - | permissive | INSTALLED | VRAM:unmeasured | comfy:2
- Wan-AI/Wan2.2-I2V-A14B-Diffusers@596658fd9c | LM 1172#48 | permissive | INSTALLED | VRAM:unmeasured | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298ad | LM 1498#4/AA 1131#13 | minimax-comm | INSTALLED | VRAM:unmeasured
- Lightricks/LTX-2.5@69ecadd493 | AA 914#43 | ltx-2.x-community- | INSTALLED | VRAM:unmeasured
## Techniques
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
- Add SDPose/Canny/Depth ControlNet or LTX-2.5 IC-LoRAs when text edits stay silhouette-locked (IoU > 0.92).
## Inline Prompt Rules
- Wan-AI/Wan2.2-I2V-A14B-Diffusers: Focus I2V prompts on exact motion progression, subject gestures. Pitfall: Pair matching high-noise and low-noise MoE experts.
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
