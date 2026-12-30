# SOTA Brief product (public) | 2026-12-30T10:58:12Z | ttl=36h | epoch=1798628292 | net=live
Host: solapsvs RTX 5090 32GB (inv 2026-12-30T10:54:46Z; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- OpenMOSS-Team/MOSS-Image-SFT@f972bd4b4b | - | permissive | INSTALLED | VRAM:unmeasured | comfy:3
- Qwen/Qwen-Image-2512@25468b98e3 | LM 1128#54 | permissive | INSTALLED | VRAM:22.0GiB(fp8_e4m3fn) | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3-Image@8ced600686 | LM 1209#27/AA 1064#31 | minimax-comm | not-inst | VRAM:unmeasured
- Qwen/Qwen-Image-2.1-Turbo@fc13ba1986 | LM 1237#23/AA 1046#33 | qwen-research | not-inst | VRAM:unmeasured
## Closed / Hosted
- google/gemini-nano-banana-3 | LM 1330#9/AA 1214#5 | $0.00003/tok
- openai/gpt-image-2.6-sunburst | LM 1406#2/AA 1265#1 | ~$0.211/img
- microsoft/mai-image-2.7 | LM 1386#4/AA 1206#6 | n/a
- black-forest-labs/flux-3-1-image | AA 1183#10 | n/a
- Direct-only: midjourney/v7 (-), reve/reve-2.1 (LM 1302)
## Techniques
- Isolate subjects onto flat neutral grounds via SAM3.1 masks before multi-view edits to prevent background tint bleed.
- Decouple Stage-1 composition from Stage-2 SeedVR2-7B INT8 (stills) or RelayVSR (video) after contact-sheet QA.
## Inline Prompt Rules
- OpenMOSS-Team/MOSS-Image-SFT: Write natural-language prompts, tag sequences. Pitfall: For editing on solapsvs, pair moss_image_sft_bf16.
- gemini-nano-banana-3: Describe scenes in full natural-language detail. Pitfall: Allow >=300s timeout for 4K/8K or 3-6 layer PNG decomposition.
- MiniMaxAI/MiniMax-H3-Image: Draft detailed natural-language scene or multi-reference composition prompts. Pitfall: Full BF16 DiT weights are 66.28 GB (plus optional 17.9 GB NVFP4 prompt expander)
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
