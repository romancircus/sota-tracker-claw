# SOTA Brief video_edit (public) | 2026-12-30T10:58:12Z | ttl=36h | epoch=1798628292 | net=live
Host: solapsvs RTX 5090 32GB (inv 2026-12-30T10:54:46Z; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- ByteDance/Bernini-R@bcede06da8 | - | permissive | INSTALLED | VRAM:unmeasured | comfy:2
- kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-Diffusers@8e0e442f31 | - | permissive | not-inst | VRAM:unmeasured | comfy:0
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298ad | LM 1389#5 | minimax-comm | INSTALLED | VRAM:unmeasured
- Comfy-Org/Frame-Interpolation@aa7009be4d | - | mit-and-apache-2.0 | INSTALLED | VRAM:unmeasured
## Closed / Hosted
- meta/muse-video-2 | LM 1454#1 | n/a
- bytedance/seedance-2.6 | LM 1443#2 | n/a
- bytedance/seedance-2.6-flash | LM 1443#2 | n/a
- alibaba/happywan-prime | LM 1425#3 | n/a
## Techniques
- Chain multi-shot continuity with first+last-frame interpolation (local MiniMax-H3 fl2va; hosted Seedance/Kling/Veo).
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
- Add SDPose/Canny/Depth ControlNet or LTX-2.5 IC-LoRAs when text edits stay silhouette-locked (IoU > 0.92).
## Inline Prompt Rules
- meta/muse-video-2: Write grounded visual-evidence motion prompts with explicit camera trajectory. Pitfall: Verified live on OpenRouter (2026-12-30): 720p ONLY and supported_frame_images=[].
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
