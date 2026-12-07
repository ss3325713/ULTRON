# ULTRON Update Registry

This registry tracks every system update with its **Unique Number**, **Name**, **Commit Hash / Git Tag**, and **Rollback Command**.

---

## Update Log

| Update Number | Update Name | Git Tag / Commit | Timestamp | Description | Rollback Command |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **UPDATE-000** | `Baseline (Pre-Expansion System State)` | `update-000` (`502ce8c`) | 2026-11-29 22:19 | Restored system state prior to the Advanced Multi-Agent expansion. Contains original dual-engine Brain, TaskExecutor, Vision Perception, and original 3D Reactive Voice Sphere. | `git reset --hard update-000` |
| **UPDATE-001** | `Deep In-App Desktop Automation & Silent Continuous Voice Mic` | `update-001` (`c91baff`) | 2026-11-30 00:58 | Deep computer control (zero-click YouTube video resolution and autoplay, Spotify music playback, media & volume controls, window management) and silent continuous microphone listening with zero activation ticks and barge-in speech interruption. | `git reset --hard update-001` |
| **UPDATE-002** | `Intelligent Task Scheduling & Post-Playback System Automation` | `update-002` (`44fa538`) | 2026-11-30 01:05 | Autonomous task scheduling: time-delayed operations (turn off/sleep/lock computer in X minutes, close/open apps, reminders, arbitrary commands) and event-driven post-media execution (e.g. play a song and automatically turn off the computer right after it finishes). | `git reset --hard update-002` |
| **UPDATE-003** | `Proactive Autonomous Intelligence & Adaptive Context Engine` | `update-003` (`0aaeed1`) | 2026-11-30 09:16 | Evolved Ultron into a proactive autonomous companion: Continuous Context Engine (temporal presence, focus streaks, terminal errors), Intelligent Decision Matrix with deliberate silence, dynamic AI voice initiation without wake words, adaptive feedback learning (acceptance vs dismissal cooldown tuning), and unified single-screen UI. | `git reset --hard update-003` |
| **UPDATE-004** | `Adaptive Modes, Integrated/Outside Timers & Deep Study Companion` | `update-004` (`abd8368`) | 2026-12-06 20:51 | Added multi-mode architecture (Companion, Study, Coding, Break) inside one unified tab-free UI; integrated Study Timer & standalone Outside Timer; adaptive learning of how/when user enters Study Mode; SM-2 spaced repetition flashcards & active recall quizzes; live GitHub/Wikipedia/arXiv study resource fetcher; LaTeX/KaTeX step-by-step math rendering. | `git reset --hard update-004` |
| **UPDATE-005** | `Natural Study/Timer Intent Routing & Anti-Hallucination Action Bridge` | `update-005` (`6945567`) | 2026-12-06 20:59 | Fixed Study Session & Timer intents hijacked by Task Scheduler (`in`/`timer`), added spoken number-word duration parsing (`two hours`, `half an hour`), cleaned subject extraction, and added LLM `[[ACTION:...]]` execution bridge so Ultron never fakes mode or timer changes. | `git reset --hard update-005` |
| **UPDATE-006** | `Frosted Glassmorphism Cosmos UI & Glowing Orbital Sphere` | `update-006` (`fdc7e85`) | 2026-12-06 21:17 | Redesigned unified tab-free UI inspired by user's cosmic glassmorphism mockup: animated starry night canvas backdrop, frosted glass cards, central glowing orbital sphere with expressive eyes & live-voice tap toggle, sprout Focus Mode timer ring, live Progress ring, and AI Insight card. | `git reset --hard update-006` |
| **UPDATE-007** | `On-Demand Live Camera & Multimodal Study Image Analysis` | `update-007` (`4a45bcc`) | 2026-12-06 21:29 | Disabled continuous background webcam recording (Live Camera stays OFF until clicked and releases hardware when closed). Added image upload/paste/drop analysis with Gemini Multimodal Vision (+ OpenCV/YOLOv8n local fallback) and Live Camera Frame analysis for solving study numericals, notes, and diagrams. | `git reset --hard update-007` |
| **UPDATE-008** | `Zero-Echo Low-Latency Voice & Open-Source Student Suite (FSRS, SymPy, Cornell Notes)` | `update-008` (`8ead814`) | 2026-12-06 22:05 | Eliminated TTS self-echo (WebRTC AEC/noise suppression + bigram/word-overlap echo guard + tail settle window), cut speech latency with in-memory sentence streaming + Instant Voice (0ms) + en-IN/multi-alternative STT clarity, and integrated open-source FSRS v6 spaced repetition, SymPy symbolic math solver, Cornell Notes, and Exam Countdown tracker. | `git reset --hard update-008` |
| **UPDATE-009** | `Live Voice Mic Unlock & Smooth Punctuation TTS Fix` | `update-009` | 2026-12-06 22:16 | Fixed Live Voice not starting by removing competing getUserMedia hardware mic lock and fixing over-aggressive echo filter; restored smooth natural cadence across punctuation marks via single-pass in-memory synthesis; added en-US fallback & real-time interim speech display in orb bubble. | `git reset --hard update-009` |
| **UPDATE-010** | `Distinct Solution-Only Color & Teacher-Style Spoken Walkthroughs` | `update-010` | 2026-12-06 22:26 | Highlighted ONLY the final mathematical/numerical answer (`[[SOL]]...[[/SOL]]` and fallback `Final Answer` lines) in a distinct emerald glow box while keeping derivation steps standard text; added natural teacher-style spoken walkthroughs (`[[TEACHER_VOICE:...]]`, SymPy `expr_to_spoken`, math operator speech expansion, and 360-char TTS lead window). | `git reset --hard update-010` |
| **UPDATE-011** | `Public GitHub Release & API Key Protection` | `update-011` | 2026-12-07 21:46 | Purged `.env`, TLS certs/keys (`certs/*.pem`), and local SQLite memory DB (`data/ultron_memory.db`) from full Git history and tags; hardened `.gitignore` with `.env.example`, added pre-commit secret guard hook, documented env setup in `README.md`, and published repository publicly on GitHub. | `git reset --hard update-011` |

---

## How to Roll Back to Any Update
To roll back the entire ULTRON system to any previous update, simply tell ULTRON:
> *"Roll back to UPDATE-000"* or *"Roll back to [Update Name]"*
Or run:
```bash
git reset --hard <update-tag>
```
