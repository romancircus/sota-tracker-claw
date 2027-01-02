# SOTA Brief upscale (private) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- Comfy-Org/RelayVSR@202c35eb0a5bb64b7017d5a09ea9acea87b7a081 | - | permissive | not-inst | VRAM:unmeasured | comfy:2
- kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-Diffusers@8e0e442f31ddb946d5249da15f4d4ab1eff3bbb4 | - | permissive | not-inst | VRAM:unmeasured | comfy:0
## Open-Frontier (restricted)
- Lightricks/ltxv-spatial-upscaler-0.9.7@c96c168c2bd8bbc82c9fe8259e5f89f8b2ea293f | - | restricted | not-inst | VRAM:unmeasured
- mlx-community/RelayVSR-bf16@346abf743036873e6611b4a64c39af626b9a6ca0 | - | unknown | not-inst | VRAM:unmeasured
## Techniques
- Decouple Stage-1 composition from Stage-2 SeedVR2-7B INT8 (stills) or RelayVSR (video) after contact-sheet QA.
- Use FP8 mixed/e4m3fn, INT8-ConvRot (22B video/VSR), or NVFP4 to stay below the 29.3 GiB RTX 5090 ceiling.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
