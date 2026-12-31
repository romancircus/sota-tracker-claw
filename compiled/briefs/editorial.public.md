# SOTA Brief editorial (public) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- OpenMOSS-Team/MOSS-Image-SFT@f972bd4b4b9e3852133cc5da954d87bc32cd8fb9 | - | permissive | not-inst | VRAM:unmeasured | comfy:3
- inclusionAI/Ming-Image-0.2-Design@0d203f806e99f4979d26ea3d19f60a7bd4f2292b | - | permissive | not-inst | VRAM:unmeasured | comfy:0
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3-Image@8ced60068623def5b74b4d10558117cb61d6482d | LM 1233#27/AA 1064#31 | minimax-comm | not-inst | VRAM:unmeasured
- Qwen/Qwen-Image-2.1@d26bb61231c349cf6b7896fa83353113880e1ba3 | LM 1248#26/AA 1046#33 | qwen-research | not-inst | VRAM:unmeasured
## Closed / Hosted
- google/gemini-nano-banana-3 | LM 1364#9/AA 1214#5 | $0.00003/tok
- openai/gpt-image-2.6-sunburst | LM 1448#2/AA 1265#1 | ~$0.211/img
- black-forest-labs/flux-3-1-image | AA 1183#10 | n/a
- meta/muse-image-2 | LM 1408#6/AA 1186#8 | n/a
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
