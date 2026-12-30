# SOTA Brief edit (private) | 2026-12-30T10:58:12Z | ttl=36h | epoch=1798628292 | net=live
Host: solapsvs RTX 5090 32GB (inv 2026-12-30T10:54:46Z; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- Qwen/Qwen-Image-Edit-2511@6f3ccc0b56 | LM 1233#47 | permissive | INSTALLED | VRAM:23.3GiB(fp8mixed) | comfy:3
- black-forest-labs/FLUX.2-klein-4B@e7b7dc27f9 | LM 1187#57/AA 935#62 | permissive | not-inst | VRAM:unmeasured | comfy:3
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3-Image@8ced600686 | LM 1358#27/AA 1131#21 | minimax-comm | not-inst | VRAM:unmeasured
- black-forest-labs/flux-3-image-klein-comfy@09192d1aba | AA 1064#40 | flux-komm | INSTALLED | VRAM:unmeasured
## Techniques
- Isolate subjects onto flat neutral grounds via SAM3.1 masks before multi-view edits to prevent background tint bleed.
- Explore seeds with 4-8 step Turbo/Lightning weights, then sweep matched seeds at full-step CFG for hero detail.
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
## Inline Prompt Rules
- Qwen/Qwen-Image-Edit-2511: Write clear natural-language edit instructions (English or Chinese) stating exact subject. Pitfall: ComfyUI 32 GB RTX 5090: CLIPLoader MUST use device='cpu'.
- black-forest-labs/FLUX.2-klein-4B: Follow BFL's FLUX.2 structure: Subject + Action + Style + Context. Pitfall: Not currently installed on solapsvs.
- MiniMaxAI/MiniMax-H3-Image: Draft detailed natural-language scene or multi-reference composition prompts. Pitfall: Full BF16 DiT weights are 66.28 GB (plus optional 17.9 GB NVFP4 prompt expander)
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
