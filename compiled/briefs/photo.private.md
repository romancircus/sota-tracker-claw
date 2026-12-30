# SOTA Brief photo (private) | 2026-12-30T10:58:12Z | ttl=36h | epoch=1798628292 | net=live
Host: solapsvs RTX 5090 32GB (inv 2026-12-30T10:54:46Z; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- OpenMOSS-Team/MOSS-Image-SFT@f972bd4b4b | - | permissive | INSTALLED | VRAM:unmeasured | comfy:3
- Qwen/Qwen-Image-2512@25468b98e3 | LM 1133#51 | permissive | INSTALLED | VRAM:22.0GiB(fp8_e4m3fn) | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3-Image@8ced600686 | LM 1211#26/AA 1064#31 | minimax-comm | not-inst | VRAM:unmeasured
- Qwen/Qwen-Image-2.1-Turbo@fc13ba1986 | LM 1230#25/AA 1046#33 | qwen-research | not-inst | VRAM:unmeasured
## Techniques
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
- Use FP8 mixed/e4m3fn, INT8-ConvRot (22B video/VSR), or NVFP4 to stay below the 29.3 GiB RTX 5090 ceiling.
## Inline Prompt Rules
- OpenMOSS-Team/MOSS-Image-SFT: Write natural-language prompts, tag sequences. Pitfall: For editing on solapsvs, pair moss_image_sft_bf16.
- Qwen/Qwen-Image-2512: Write rich descriptive T2I scenes in English or Chinese specifying subject, materials. Pitfall: ComfyUI 32 GB RTX 5090: keep CLIPLoader on CPU (qwen_2.5_vl_7b_fp8_scaled)
- MiniMaxAI/MiniMax-H3-Image: Draft detailed natural-language scene or multi-reference composition prompts. Pitfall: Full BF16 DiT weights are 66.28 GB (plus optional 17.9 GB NVFP4 prompt expander)
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
