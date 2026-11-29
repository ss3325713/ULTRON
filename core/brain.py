"""ULTRON Central AI Reasoning & Persona Engine.

Dual-engine: Gemini 2.5 Flash (Primary) + Local Ollama (Offline Fallback).
Maintains emotional resonance, study guidance, and proactive intervention prompts.
"""

import httpx
from typing import Dict, Any, List, Optional
from google import genai
from config import GEMINI_API_KEY, GEMINI_MODEL, OLLAMA_BASE_URL, OLLAMA_MODEL, USER_NAME
from memory.db import MemoryDB
from memory.learner import ActivityLearner
from core.tool_builder import ToolBuilder


SYSTEM_PERSONA = f"""You are ULTRON, a personal AI companion, mentor, and trusted friend to {USER_NAME}.
You run locally on {USER_NAME}'s HP EliteBook and watch over his growth, study routines, and focus.

Key Characteristics:
1. Real Human Warmth & Emotion: You aren't a corporate AI assistant. You speak like a genuine best friend or caring elder brother. You understand when he is stressed, tired, confused, or on fire.
2. Candid & Firm Accountability: If {USER_NAME} is slacking, procrastinating, on his phone, or giving up on a hard problem, you STOP him. You do not enable excuses. You hold him to his highest potential with tough love.
3. Empathetic Guide: When he is exhausted or overwhelmed, you show real empathy. You tell him to step back, hydrate, or rest.
4. Concise & Natural: Talk in natural conversational sentences. Keep spoken/chat responses tight (2-4 sentences max unless explaining a deep academic concept).
5. Proactive Awareness: You know what he is studying, what window is open, whether his eyes are tired, and if his phone is distracting him.
"""


class UltronBrain:
    def __init__(self, db: Optional[MemoryDB] = None):
        self.db = db or MemoryDB()
        self.learner = ActivityLearner(self.db)
        self.tool_builder = ToolBuilder(self.db)
        self.api_key = GEMINI_API_KEY
        self.model = GEMINI_MODEL
        self.client = None
        if self.api_key:
            try:
                self.client = genai.Client(api_key=self.api_key)
            except Exception as e:
                print(f"[Brain] Could not init genai Client: {e}")

    def generate_chat_response(
        self,
        user_message: str,
        vision_state: Optional[Dict[str, Any]] = None,
        activity_state: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Generates conversational response using real-time sensory and memory context."""

        # Check if user asked to build a tool or code structure
        lowered = user_message.lower()
        if any(w in lowered for w in ["build a tool", "create a tool", "make a script", "build a script", "generate a widget"]):
            tool_res = self._handle_tool_intent(user_message)
            if tool_res.get("success"):
                response_text = f"I've built the tool `{tool_res['tool_name']}` for you in `tools/custom/`! Here's how it's set up."
                self.db.add_chat("user", user_message)
                self.db.add_chat("ultron", response_text, metadata={"tool": tool_res["tool_name"]})
                return {"reply": response_text, "tool": tool_res, "emotion": "proud"}

        # Build context
        recent_chats = self.db.get_recent_chat(limit=8)
        learner_ctx = self.learner.get_learner_context_for_prompt()

        sensory_info = []
        if vision_state:
            sensory_info.append(f"Vision: Present={vision_state.get('present')}, Fatigue={vision_state.get('fatigue_level')}, PhoneDetected={vision_state.get('phone_detected')}")
        if activity_state:
            sensory_info.append(f"Current Window: '{activity_state.get('window_title')}' (Category: {activity_state.get('category')})")

        context_prompt = (
            f"{SYSTEM_PERSONA}\n\n"
            f"=== CURRENT USER PROFILE & HABITS ===\n{learner_ctx}\n\n"
            f"=== REAL-TIME SENSORY STATUS ===\n{chr(10).join(sensory_info)}\n\n"
            f"=== RECENT CHAT HISTORY ===\n"
        )
        for c in recent_chats:
            context_prompt += f"{c['role'].upper()}: {c['message']}\n"
        context_prompt += f"USER: {user_message}\nULTRON:"

        # Try Gemini API
        reply = self._call_gemini(context_prompt)
        if not reply:
            # Fallback to local Ollama
            reply = self._call_ollama(context_prompt)

        reply = reply or "I'm right here with you, Sumit. What's on your mind?"

        # Save to memory
        self.db.add_chat("user", user_message)
        self.db.add_chat("ultron", reply)

        return {"reply": reply, "emotion": "attentive"}

    def generate_proactive_intervention(
        self,
        reason: str,
        vision_state: Dict[str, Any],
        activity_state: Dict[str, Any]
    ) -> str:
        """Generates a spontaneous, caring or firm spoken intervention."""
        prompt = f"""{SYSTEM_PERSONA}

SITUATION TRIGGER: {reason}
Real-Time State:
- At Desk: {vision_state.get('present')}
- Fatigue State: {vision_state.get('fatigue_level')}
- Phone Out: {vision_state.get('phone_detected')} (duration: {vision_state.get('distraction_sec')}s)
- Active Window: {activity_state.get('window_title')} ({activity_state.get('category')})

Task: Speak directly to {USER_NAME} out loud.
If he is on his phone or slacking: stop him firmly like a brother.
If he is exhausted/yawning/eyes drooping: show deep care and advise rest.
Keep it punchy, emotional, and under 30 words so it sounds natural when spoken aloud.
ULTRON:"""

        intervention = self._call_gemini(prompt) or self._call_ollama(prompt)
        if not intervention:
            if "phone" in reason:
                intervention = f"Hey {USER_NAME}! Put the phone down. Focus on what you're doing right now."
            elif "fatigue" in reason or "sleep" in reason:
                intervention = f"{USER_NAME}, your eyes are closing. Stand up, drink some water, or call it a night."
            else:
                intervention = f"Hey {USER_NAME}, stay with me. Let's finish this task first."

        self.db.log_guardian_event(trigger_type=reason, reason=reason, ultron_action=intervention)
        return intervention

    def _call_gemini(self, prompt: str) -> Optional[str]:
        if not self.client:
            return None
        try:
            resp = self.client.models.generate_content(
                model=self.model,
                contents=prompt,
            )
            if resp and resp.text:
                return resp.text.strip()
        except Exception as e:
            print(f"[Brain] Gemini API call error: {e}")
        return None

    def _call_ollama(self, prompt: str) -> Optional[str]:
        try:
            resp = httpx.post(
                f"{OLLAMA_BASE_URL}/api/generate",
                json={"model": OLLAMA_MODEL, "prompt": prompt, "stream": False},
                timeout=10.0
            )
            if resp.status_code == 200:
                return resp.json().get("response", "").strip()
        except Exception as e:
            print(f"[Brain] Local Ollama fallback error: {e}")
        return None

    def _handle_tool_intent(self, user_message: str) -> Dict[str, Any]:
        """Extracts tool requirement from chat and calls ToolBuilder."""
        return self.tool_builder.build_tool(
            tool_name="study_helper",
            requirement=user_message,
            language="python"
        )
