# SOTA Brief multishot (private) | 2026-12-31T14:34:31Z | ttl=36h | epoch=1798727671 | net=live
Host: solapsvs RTX 5090 32GB (inv none; gpu_mutex: LIVE_CHECK_REQUIRED before render)
PRIVATE IP GATE: 100% local open-weight on solapsvs ONLY. Zero external uploads.
## Open-Commercial (local)
- ByteDance/Bernini-R@bcede06da86c6c0f6e22f977b5eb6a09d5d9f77d | - | permissive | not-inst | VRAM:unmeasured | comfy:2
- Wan-AI/Wan2.2-TI2V-5B-Diffusers@b8fff7315c768468a5333511427288870b2e9635 | - | permissive | not-inst | VRAM:unmeasured | comfy:0
## Open-Frontier (restricted)
- MiniMaxAI/MiniMax-H3@12253298adb81e36757eabebb81d2ba1c0cc70cc | LM 1498#4/AA 1131#13 | minimax-comm | not-inst | VRAM:unmeasured
- sand-ai/MAGI-2@b2622a9d6c127c66ca73d28a73fdd7050f9e171c | AA 1156#7 | magi-model-communi | not-inst | VRAM:unmeasured
## Techniques
- Enable Blackwell sm_120 SageAttention (~30-40% faster DiT) plus conservative TeaCache on iterative video sweeps.
- Chain multi-shot continuity with local first+last-frame keyframe interpolation (MiniMax-H3 fl2va / LTX-2.5 I2V).
- Use local native A/V sync (LTX-2.5 / MiniMax-H3) for dialogue or SFX-timed shots; disable audio on motion drafts.
## Inline Prompt Rules
- Wan-AI/Wan2.2-TI2V-5B-Diffusers: Keep English prompts focused at 60-200 words describing concrete subject traits. Pitfall: Do not mix explicit camera motion (dolly/tracking) with conflicting static.
- MiniMaxAI/MiniMax-H3: Write motion-first audio-visual prompts at 24 FPS. Pitfall: Match checkpoint variant to input mode: use minimax_h3_fl2va.
Ban: FLUX.1-dev, IP-Adapter, Redux, BAGEL, OmniGen2, SDXL, SVD. Full params: sota guide <id>.
