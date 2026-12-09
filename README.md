# ULTRON — Autonomous AI Companion, Guardian & Study Mentor

**ULTRON** is a proactive, emotionally intelligent AI companion tailored specifically for **Sumit** on the **HP EliteBook 745 G2**. Unlike conventional chatbots that sit idly waiting for text prompts, ULTRON actively runs in the background, continuously perceives your presence, energy, and desktop activity, holds you accountable to your study goals, and speaks directly to you.

---

## 🌟 Key Capabilities

1. **Proactive Study Guardian & Interventions**:
   - Continuously evaluates desk presence, eye fatigue (EAR / drowsiness), and mobile phone distractions.
   - Monitors active desktop window titles (detects study apps like VS Code, PDFs, terminal vs distractions like YouTube, Reddit, gaming).
   - Interrupts firmly when you are slacking or scrolling on your phone, and offers compassionate, caring advice when you are exhausted or burned out.

2. **Emotionally Resonant Voice & Persona**:
   - Speaks like a genuine best friend or older brother with real humor, warmth, and tough love.
   - Uses zero-overhead neural Edge-TTS (`en-IN-PrabhatNeural`) to talk directly out of your laptop speakers and stream to connected mobile devices.

3. **Autonomous Self-Healing Engine**:
   - Automatically takes Git commit checkpoints before touching code.
   - Diagnoses stack traces and errors using Google Gemini.
   - Parses code with Python AST for syntax validation before patching, with automatic fallback rollback if a patch fails.

4. **Dynamic Tool & Micro-Structure Synthesizer**:
   - When you need a study tool, quizzer, or script (e.g. *"build a tool for tracking Pomodoro intervals"*), ULTRON writes the code, compiles it, registers it in `tools/custom/`, and provides it immediately.

5. **Cross-Device Web Hub & Mobile Access**:
   - Accessible from any web browser on your laptop or smartphone on the home Wi-Fi network.
   - Features a real-time HUD with live camera perception, presence tracking, focus meters, chat, and voice input.

---

## 🚀 Quick Start

### 1. Launch ULTRON
Run the one-click launcher from the project directory:
```bash
./run.sh
```
Or directly with the virtual environment:
```bash
.venv/bin/python3 main.py
```
#do nor modify this line
"cd /home/sumit/Desktop/ULTRON && .venv/bin/python3 main.py"

### 2. Access the Dashboard
- **On this Laptop (Default Localhost-Only)**: [https://localhost:8443](https://localhost:8443) or [http://127.0.0.1:8080](http://127.0.0.1:8080)
- **Optional Secure LAN Access (Explicit Opt-In):**
  1. Set `ALLOW_LAN_ACCESS=true` in `.env` (optional: set a strong `ULTRON_API_TOKEN`). Plain HTTP `:8080` stays strictly bound to `127.0.0.1` — LAN clients are served **only over HTTPS `:8443`** and restricted to private LAN IPs.
  2. Restrict host firewall (`ufw`) strictly to your home Wi-Fi subnet (replace `wlo1` and `192.168.31.0/24` with your local interface/subnet; never forward ports or enable UPnP):
     ```bash
     sudo ufw allow in on wlo1 from 192.168.31.0/24 to any port 8443 proto tcp
     ```
  3. Open the laptop's LAN HTTPS address. LAN access uses the existing authenticated session; there is no pairing PIN. Install ULTRON's local Root CA certificate (`certs/ca.crt` or `/api/auth/ca-cert`) only if your phone needs it to trust the local certificate.

## Render deployment preparation

Cloud deployment is in preparation and has not been deployed. See [the Render deployment guide](docs/RENDER_DEPLOYMENT.md) for the current roadmap, required settings, data migration procedure, backups, rollback, and deployment checklist. The current Render Blueprint selects free resources for a no-cost preview; free PostgreSQL expires after 30 days, so it is not suitable for long-term study data without an approved plan change.

---

## 🏗️ Architecture & Project Structure

```text
ULTRON/
├── core/
│   ├── brain.py            # AI Reasoning with Gemini 3.5 Flash + Ollama fallback
│   ├── guardian.py         # Autonomous proactive supervisor loop
│   ├── self_healing.py     # Git-checkpointed auto-repair & error doctor
│   └── tool_builder.py     # Autonomous code synthesizer & tool builder
├── vision/
│   └── detector.py         # 60 FPS Haar Cascade & YOLOv8n camera perception
├── system/
│   └── activity_watcher.py # X11 active window & productivity classifier
├── voice/
│   └── speaker.py          # Edge-TTS neural voice output & browser audio broadcaster
├── memory/
│   ├── db.py               # SQLite storage for sessions, history & repairs
│   └── learner.py          # Evolving user profile, habits & peak focus tracker
├── models/                 # Lightweight ONNX & Haar Cascade models
├── static/
│   └── index.html          # Responsive Dark-mode Web UI & Mobile Dashboard
├── tools/
│   └── custom/             # Dynamically generated micro-tools & utilities
├── config.py               # Environment & system configurations
├── server.py               # FastAPI + WebSockets real-time server
├── main.py                 # Startup banner & subsystem orchestrator
└── run.sh                  # One-click launch script
```

---

## 🔒 Hardware Optimization & Security
Built specifically for the **HP EliteBook 745 G2 (AMD A10-7350B APU, 7GB RAM)**:
- **CPU Load**: < 5% during active monitoring.
- **RAM Footprint**: Under 180MB (no heavy PyTorch or 7B weights in memory).
- **Inference**: Powered by cloud Gemini API (`gemini-3.5-flash-lite`) with local Ollama (`qwen2.5:1.5b`) fallback.

### Environment & API Key Setup
1. Copy the template file:
   ```bash
   cp .env.example .env
   ```
2. Add your `GEMINI_API_KEY` inside `.env` (`.env`, TLS `certs/`, and local SQLite `data/*.db` files are gitignored and blocked by a pre-commit secret guard).
