# ULTRON Update Registry

This registry tracks every system update with its **Unique Number**, **Name**, **Commit Hash / Git Tag**, and **Rollback Command**.

---

## Update Log

| Update Number | Update Name | Git Tag / Commit | Timestamp | Description | Rollback Command |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **UPDATE-000** | `Baseline (Pre-Expansion System State)` | `update-000` (`502ce8c`) | 2026-11-29 22:19 | Restored system state prior to the Advanced Multi-Agent expansion. Contains original dual-engine Brain, TaskExecutor, Vision Perception, and original 3D Reactive Voice Sphere. | `git reset --hard update-000` |
| **UPDATE-001** | `Deep In-App Desktop Automation & Silent Continuous Voice Mic` | `update-001` (`b48c7ec`) | 2026-11-30 00:58 | Deep computer control (zero-click YouTube video resolution and autoplay, Spotify music playback, media & volume controls, window management) and silent continuous microphone listening with zero activation ticks and barge-in speech interruption. | `git reset --hard update-001` |

---

## How to Roll Back to Any Update
To roll back the entire ULTRON system to any previous update, simply tell ULTRON:
> *"Roll back to UPDATE-000"* or *"Roll back to [Update Name]"*
Or run:
```bash
git reset --hard <update-tag>
```
