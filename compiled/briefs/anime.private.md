# SOTA Brief anime (private) | 2026-12-30T10:58:12Z | ttl=36h | epoch=1798628292 | net=live
Host: solapsvs RTX 5090 32GB (inv 2026-12-30T10:54:46Z; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- OpenMOSS-Team/MOSS-Image-SFT@f972bd4b4b | - | permissive | INSTALLED | VRAM:unmeasured | comfy:3
- Qwen/Qwen-Image-2512@25468b98e3 | LM 1125#52 | permissive | INSTALLED | VRAM:22.0GiB(fp8_e4m3fn) | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3-Image@8ced600686 | LM 1194#26/AA 1064#31 | minimax-comm | not-inst | VRAM:unmeasured
- Qwen/Qwen-Image-2.1-Turbo@fc13ba1986 | LM 1231#25/AA 1046#33 | qwen-research | not-inst | VRAM:unmeasured
## Techniques
- Add SDPose/Canny/Depth ControlNet or LTX-2.5 IC-LoRAs when text edits stay silhouette-locked (IoU > 0.92).
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
- Isolate subjects onto flat neutral grounds via SAM3.1 masks before multi-view edits to prevent background tint bleed.
## Inline Prompt Rules
- OpenMOSS-Team/MOSS-Image-SFT: Write natural-language prompts, tag sequences. Pitfall: For editing on solapsvs, pair moss_image_sft_bf16.
- Qwen/Qwen-Image-2512: Write rich descriptive T2I scenes in English or Chinese specifying subject, materials. Pitfall: ComfyUI 32 GB RTX 5090: keep CLIPLoader on CPU (qwen_2.5_vl_7b_fp8_scaled)
- MiniMaxAI/MiniMax-H3-Image: Draft detailed natural-language scene or multi-reference composition prompts. Pitfall: Full BF16 DiT weights are 66.28 GB (plus optional 17.9 GB NVFP4 prompt expander)
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
