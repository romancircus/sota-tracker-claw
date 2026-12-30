# SOTA Brief t2v (private) | 2026-12-30T10:58:12Z | ttl=36h | epoch=1798628292 | net=live
Host: solapsvs RTX 5090 32GB (inv 2026-12-30T10:54:46Z; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- ByteDance/Bernini-R@bcede06da8 | - | permissive | INSTALLED | VRAM:unmeasured | comfy:2
- Wan-AI/Wan2.2-T2V-A14B-Diffusers@5be7df9619 | LM 1132#47 | permissive | INSTALLED | VRAM:unmeasured | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298ad | LM 1453#14/AA 1161#9 | minimax-comm | INSTALLED | VRAM:unmeasured
- sand-ai/MAGI-2@b2622a9d6c | AA 1149#14 | magi-model-communi | not-inst | VRAM:unmeasured
## Techniques
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
- Use FP8 mixed/e4m3fn, INT8-ConvRot (22B video/VSR), or NVFP4 to stay below the 29.3 GiB RTX 5090 ceiling.
## Inline Prompt Rules
- Wan-AI/Wan2.2-I2V-A14B-Diffusers: Focus I2V prompts on exact motion progression, subject gestures. Pitfall: Pair matching high-noise and low-noise MoE experts.
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
