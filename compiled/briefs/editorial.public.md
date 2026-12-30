# SOTA Brief editorial (public) | 2026-12-30T10:58:12Z | ttl=36h | epoch=1798628292 | net=live
Host: solapsvs RTX 5090 32GB (inv 2026-12-30T10:54:46Z; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- OpenMOSS-Team/MOSS-Image-SFT@f972bd4b4b | - | permissive | INSTALLED | VRAM:unmeasured | comfy:3
- Qwen/Qwen-Image-2512@25468b98e3 | LM 1123#54 | permissive | INSTALLED | VRAM:22.0GiB(fp8_e4m3fn) | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3-Image@8ced600686 | LM 1233#26/AA 1064#31 | minimax-comm | not-inst | VRAM:unmeasured
- Qwen/Qwen-Image-2.1@d26bb61231 | LM 1248#25/AA 1046#33 | qwen-research | not-inst | VRAM:unmeasured
## Closed / Hosted
- google/gemini-nano-banana-3 | LM 1363#9/AA 1214#5 | $0.00003/tok
- black-forest-labs/flux-3-1-image | AA 1183#10 | n/a
- openai/gpt-image-2.6-sunburst | LM 1445#2/AA 1265#1 | ~$0.211/img
- meta/muse-image-2 | LM 1404#6/AA 1186#8 | n/a
- Direct-only: midjourney/v7 (-), reve/reve-2.1 (LM 1302)
## Techniques
- Isolate subjects onto flat neutral grounds via SAM3.1 masks before multi-view edits to prevent background tint bleed.
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
- Use FP8 mixed/e4m3fn, INT8-ConvRot (22B video/VSR), or NVFP4 to stay below the 29.3 GiB RTX 5090 ceiling.
## Inline Prompt Rules
- OpenMOSS-Team/MOSS-Image-SFT: Write natural-language prompts, tag sequences. Pitfall: For editing on solapsvs, pair moss_image_sft_bf16.
- gemini-nano-banana-3: Describe scenes in full natural-language detail. Pitfall: Allow >=300s timeout for 4K/8K or 3-6 layer PNG decomposition.
- MiniMaxAI/MiniMax-H3-Image: Draft detailed natural-language scene or multi-reference composition prompts. Pitfall: Full BF16 DiT weights are 66.28 GB (plus optional 17.9 GB NVFP4 prompt expander)
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
