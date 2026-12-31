# SOTA Brief edit (public) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- Qwen/Qwen-Image-Edit-2511@6f3ccc0b56e431dc6a0c2b2039706d7d26f22cb9 | LM 1233#48 | permissive | not-inst | VRAM:23.3GiB(fp8mixed) | comfy:3
- black-forest-labs/FLUX.2-klein-4B@e7b7dc27f91deacad38e78976d1f2b499d76a294 | LM 1187#58/AA 935#62 | permissive | not-inst | VRAM:unmeasured | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3-Image@8ced60068623def5b74b4d10558117cb61d6482d | LM 1358#28/AA 1131#21 | minimax-comm | not-inst | VRAM:unmeasured
- Qwen/Qwen-Image-2.1@d26bb61231c349cf6b7896fa83353113880e1ba3 | LM 1363#26/AA 1082#35 | qwen-research | not-inst | VRAM:unmeasured
## Closed / Hosted
- google/gemini-nano-banana-3 | LM 1470#6/AA 1189#6 | $0.00003/tok
- microsoft/mai-image-2.7 | LM 1478#4/AA 1220#1 | ~$0.035/img
- meta/muse-image-2 | LM 1451#9/AA 1162#11 | n/a
- Direct-only: reve/reve-2.1 (LM 1302), adobe/firefly-image-4 (-)
## Techniques
- Isolate subjects onto flat neutral grounds via SAM3.1 masks before multi-view edits to prevent background tint bleed.
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
## Inline Prompt Rules
- Qwen/Qwen-Image-Edit-2511: Write clear natural-language edit instructions (English or Chinese) Pitfall: ComfyUI 32 GB RTX 5090: CLIPLoader MUST use device='cpu'.
- gemini-nano-banana-3: Describe scenes in full natural-language detail. Pitfall: Allow >=300s timeout for 4K/8K or 3-6 layer PNG decomposition.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
