# SOTA Brief video_edit (public) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
## Open-Commercial (local)
- ByteDance/Bernini-R@bcede06da86c6c0f6e22f977b5eb6a09d5d9f77d | - | permissive | not-inst | VRAM:unmeasured | comfy:2
- kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-Diffusers@8e0e442f31ddb946d5249da15f4d4ab1eff3bbb4 | - | permissive | not-inst | VRAM:unmeasured | comfy:0
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298adb81e36757eabebb81d2ba1c0cc70cc | LM 1389#5 | minimax-comm | not-inst | VRAM:unmeasured
- Efficient-Large-Model/Open-H3-Regenerate-2K@50c09cf1df5f9262b9279868c1c666bd5fe3476b | - | minimax-h3-communi | not-inst | VRAM:unmeasured
## Closed / Hosted
- bytedance/seedance-2.6 | LM 1443#2 | $0.622/s
- bytedance/seedance-2.6-flash | LM 1443#2 | $0.102/$0.204/s
- alibaba/happywan-prime | LM 1425#3 | $0.140/$0.280
- google/gemini-omni-1.2-flash | LM 1388#6 | n/a
## Techniques
- Chain multi-shot continuity with first+last-frame interpolation (local MiniMax-H3 fl2va; hosted Seedance/Kling/Veo).
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
- Add SDPose/Canny/Depth ControlNet or LTX-2.5 IC-LoRAs when text edits stay silhouette-locked (IoU > 0.92).
## Inline Prompt Rules
- bytedance/seedance-2.6: Structure prompts clearly by Subject & Action, Scene/Environment, Camera shot/trajectory. Pitfall: Never upload unreleased/private IP to ByteDance/OpenRouter.
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
