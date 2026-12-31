# SOTA Brief product (private) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- OpenMOSS-Team/MOSS-Image-SFT@f972bd4b4b9e3852133cc5da954d87bc32cd8fb9 | - | permissive | not-inst | VRAM:unmeasured | comfy:3
- Qwen/Qwen-Image-2512@25468b98e3276ca6700de15c6628e51b7de54a26 | LM 1128#55 | permissive | not-inst | VRAM:22.0GiB(fp8_e4m3fn) | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3-Image@8ced60068623def5b74b4d10558117cb61d6482d | LM 1208#28/AA 1064#31 | minimax-comm | not-inst | VRAM:unmeasured
- Qwen/Qwen-Image-2.1-Turbo@fc13ba1986fcb905854dc8de2f52eee395f49b5b | LM 1237#24/AA 1046#33 | qwen-research | not-inst | VRAM:unmeasured
## Techniques
- Isolate subjects onto flat neutral grounds via SAM3.1 masks before multi-view edits to prevent background tint bleed.
- Decouple Stage-1 composition from Stage-2 SeedVR2-7B INT8 (stills) or RelayVSR (video) after contact-sheet QA.
## Inline Prompt Rules
- OpenMOSS-Team/MOSS-Image-SFT: Write natural-language prompts, tag sequences. Pitfall: For editing on solapsvs, pair moss_image_sft_bf16.
- Qwen/Qwen-Image-2512: Write rich descriptive T2I scenes in English or Chinese specifying subject, materials. Pitfall: ComfyUI 32 GB RTX 5090: keep CLIPLoader on CPU (qwen_2.5_vl_7b_fp8_scaled)
- MiniMaxAI/MiniMax-H3-Image: Draft detailed natural-language scene or multi-reference composition prompts. Pitfall: Full BF16 DiT weights are 66.28 GB (plus optional 17.9 GB NVFP4 prompt expander)
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
