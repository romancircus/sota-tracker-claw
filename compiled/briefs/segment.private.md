# SOTA Brief segment (private) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- facebook/sam2.1-hiera-small@ee5bba1d82bb8749febdf90f45e84b687142ba03 | - | permissive | not-inst | VRAM:unmeasured | comfy:0
- ahishamm/skinsam@d861cc81dec9e88a7dd859551a9fafba7dd568fa | - | permissive | not-inst | VRAM:unmeasured | comfy:0
## Open-Frontier (restricted)
- facebook/sam3@3c879f39826c281e95690f02c7821c4de09afae7 | - | restricted | not-inst | VRAM:unmeasured
- unsloth/sam3.1@cd3538905f98152ba184d2791fc5aa5d06e2ae45 | - | sam-license | not-inst | VRAM:unmeasured
## Techniques
- Zero-shot mask isolation via SAM3.1 multiplex before edit or compositing pipelines.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
