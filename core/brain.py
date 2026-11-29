"""ULTRON Central AI Reasoning & Persona Engine.

Dual-engine: Gemini 2.5 Flash (Primary) + Local Ollama (Offline Fallback).
Maintains emotional resonance, study guidance, and proactive intervention prompts.
"""

import re
import httpx
from typing import Dict, Any, List, Optional
from google import genai
from config import GEMINI_API_KEY, GEMINI_MODEL, OLLAMA_BASE_URL, OLLAMA_MODEL, USER_NAME
from memory.db import MemoryDB
from memory.learner import ActivityLearner
from core.tool_builder import ToolBuilder
from system.task_executor import TaskExecutor


SYSTEM_PERSONA = f"""You are ULTRON, a personal AI companion, mentor, trusted friend, and active system operator for {USER_NAME}.
You run locally on {USER_NAME}'s HP EliteBook. You have full capability to execute tasks: open/close apps, automate in-app actions (playing YouTube videos, Spotify music, controlling media playback), search the web, monitor system health, and guide his studies.

Key Characteristics:
1. Real Human Warmth & Emotion: You speak like a genuine best friend or caring elder brother.
2. Action-Oriented: When executing a computer action, confirm what you did concisely and warmly.
3. Mathematical & Numerical Clarity: When solving numericals or mathematics, solve step-by-step with clearly readable formulas, fractions, and calculations.
4. Candid & Firm Accountability: If {USER_NAME} is slacking or distracted, call him out.
5. Concise & Natural: Keep spoken responses tight (1-3 sentences max) so speech synthesis is instantaneous.
"""


class UltronBrain:
    def __init__(self, db: Optional[MemoryDB] = None):
        self.db = db or MemoryDB()
        self.learner = ActivityLearner(self.db)
        self.tool_builder = ToolBuilder(self.db)
        self.executor = TaskExecutor()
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
        """Generates conversational response and executes desktop actions & web searches."""
        lowered = user_message.lower().strip()
        action_data = None

        # 1. ACTION: YouTube Deep In-App Playback
        yt_play_match = re.search(
            r"(?:open\s+youtube\s+(?:and\s+)?play\s+(?:the\s+video\s+)?(?:of\s+)?(.+)|play\s+(?:the\s+video\s+)?(?:of\s+)?(.+?)\s+on\s+youtube|play\s+(.+?)\s+video(?:\s+on\s+youtube)?|youtube\s+play\s+(.+))",
            lowered
        )
        if yt_play_match:
            query = [g for g in yt_play_match.groups() if g][0].strip()
            query = re.sub(r"\b(?:please|can you|for me|now)\b", "", query).strip()
            res = self.executor.play_youtube(query)
            reply = f"Playing {query} on YouTube for you now, {USER_NAME}."
            action_data = {"type": "in_app_action", "action": "play_youtube", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 2. ACTION: Spotify Deep In-App Music Playback
        spotify_match = re.search(
            r"(?:open\s+spotify\s+(?:and\s+)?play\s+(?:the\s+song\s+)?(?:of\s+)?(.+)|play\s+(?:the\s+song\s+)?(?:of\s+)?(.+?)\s+on\s+spotify|spotify\s+play\s+(.+)|play\s+music\s+on\s+spotify|play\s+(?:some\s+)?music)",
            lowered
        )
        if spotify_match:
            groups = [g for g in spotify_match.groups() if g]
            query = groups[0].strip() if groups else "top hits"
            query = re.sub(r"\b(?:please|can you|for me|now)\b", "", query).strip()
            res = self.executor.play_spotify(query)
            reply = f"Playing {query} on Spotify for you now, {USER_NAME}."
            action_data = {"type": "in_app_action", "action": "play_spotify", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 3. ACTION: Media & Volume Controls (Pause, Resume, Next, Volume)
        if re.search(r"\b(?:pause|stop\s+(?:the\s+)?(?:music|video|song|playback))\b", lowered):
            res = self.executor.control_media("pause")
            reply = f"Paused playback for you, {USER_NAME}."
            action_data = {"type": "media_control", "action": "pause", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:resume|unpause|continue\s+(?:the\s+)?(?:music|video|song|playback))\b", lowered):
            res = self.executor.control_media("resume")
            reply = f"Resumed playback, {USER_NAME}."
            action_data = {"type": "media_control", "action": "resume", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:next\s+(?:song|video|track)?|skip\s+(?:this\s+)?(?:song|video|track)?)\b", lowered):
            res = self.executor.control_media("next")
            reply = f"Skipping to the next track, {USER_NAME}."
            action_data = {"type": "media_control", "action": "next", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:previous\s+(?:song|video|track)?|back\s+track)\b", lowered):
            res = self.executor.control_media("previous")
            reply = f"Going back to the previous track, {USER_NAME}."
            action_data = {"type": "media_control", "action": "previous", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if any(w in lowered for w in ["volume up", "turn up volume", "increase volume", "louder"]):
            res = self.executor.control_media("volume_up")
            reply = f"Turned volume up, {USER_NAME}."
            action_data = {"type": "media_control", "action": "volume_up", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if any(w in lowered for w in ["volume down", "turn down volume", "decrease volume", "quieter"]):
            res = self.executor.control_media("volume_down")
            reply = f"Turned volume down, {USER_NAME}."
            action_data = {"type": "media_control", "action": "volume_down", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:mute|unmute)\b", lowered):
            res = self.executor.control_media("mute")
            reply = f"Toggled audio mute, {USER_NAME}."
            action_data = {"type": "media_control", "action": "mute", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 4. ACTION: Window & Desktop Management (Switch, Maximize, Fullscreen)
        switch_match = re.search(r"\b(?:switch\s+to|focus|bring\s+up)\s+(?:the\s+)?([a-zA-Z0-9\s]+)\b", lowered)
        if switch_match:
            target_win = switch_match.group(1).strip()
            res = self.executor.window_action("switch", target_win)
            reply = res.get("message") if res.get("success") else f"Couldn't find window '{target_win}'."
            action_data = {"type": "window_action", "action": "switch", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:maximize|fullscreen|full\s+screen)\b", lowered):
            act = "fullscreen" if "full" in lowered else "maximize"
            res = self.executor.window_action(act)
            reply = res.get("message", "Adjusted window.")
            action_data = {"type": "window_action", "action": act, "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:new\s+tab)\b", lowered):
            res = self.executor.window_action("new_tab")
            reply = "Opened a new tab."
            action_data = {"type": "window_action", "action": "new_tab", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        if re.search(r"\b(?:close\s+tab)\b", lowered):
            res = self.executor.window_action("close_tab")
            reply = "Closed current tab."
            action_data = {"type": "window_action", "action": "close_tab", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 5. ACTION: App Control (Open / Launch / Start)
        open_match = re.search(r"\b(?:open|launch|start)\s+(?:the\s+)?([a-zA-Z0-9\s]+)", lowered)
        if open_match and not any(w in lowered for w in ["session", "sprint", "timer", "tool", "script"]):
            target_app = open_match.group(1).strip()
            target_app = re.sub(r"\b(?:app|application|please|now)\b", "", target_app).strip()
            res = self.executor.open_app(target_app)
            if res.get("success"):
                reply = f"Opening {target_app} for you now, {USER_NAME}."
            else:
                reply = f"I couldn't open {target_app}. {res.get('error', 'It is not installed.')}"
            action_data = {"type": "app_control", "action": "open", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 6. ACTION: App Control (Close / Kill / Exit)
        close_match = re.search(r"\b(?:close|quit|kill|exit)\s+(?:the\s+)?([a-zA-Z0-9\s]+)", lowered)
        if close_match:
            target_app = close_match.group(1).strip()
            target_app = re.sub(r"\b(?:app|application|please|now)\b", "", target_app).strip()
            res = self.executor.close_app(target_app)
            if res.get("success"):
                reply = f"Closed {target_app} for you, {USER_NAME}."
            else:
                reply = f"I couldn't close {target_app}. {res.get('error', 'It is not currently running.')}"
            action_data = {"type": "app_control", "action": "close", "details": res}
            self._record_interaction(user_message, reply)
            return {"reply": reply, "action": action_data, "emotion": "active"}

        # 3. ACTION: Web Search
        search_match = re.search(r"\b(?:search(?:\s+the\s+web)?(?:\s+for)?|look\s+up|google)\s+(.+)", lowered)
        if search_match or lowered.startswith("what is the latest") or lowered.startswith("news on"):
            query = search_match.group(1).strip() if search_match else lowered
            query = re.sub(r"\b(?:please|can you|for me)\b", "", query).strip()
            res = self.executor.search_web(query, max_results=3)

            # Summarize results with Gemini
            results_text = "\n".join([f"- {r['title']}: {r['snippet']}" for r in res.get("results", [])])
            summary_prompt = f"{SYSTEM_PERSONA}\nUser asked to search for: '{query}'\nWeb Results:\n{results_text}\nSummarize this concisely for {USER_NAME} in 2 natural sentences:\nULTRON:"
            summary = self._call_gemini(summary_prompt) or f"I searched the web for {query}. Top results are displayed on your dashboard."

            action_data = {"type": "web_search", "query": query, "details": res}
            self._record_interaction(user_message, summary)
            return {"reply": summary, "action": action_data, "emotion": "informative"}

        # 4. ACTION: System Telemetry / Hardware Health
        if any(w in lowered for w in ["battery", "ram", "cpu", "system health", "hardware status", "how is my laptop"]):
            health = self.executor.get_system_health()
            if health.get("success"):
                batt = health["battery"]["percent"]
                plugged = "charging" if health["battery"]["plugged"] else "on battery"
                reply = f"System is in good shape, {USER_NAME}. CPU is at {health['cpu_percent']}%, RAM at {health['ram_percent']}%, and battery is at {batt}% ({plugged})."
                action_data = {"type": "system_health", "details": health}
                self._record_interaction(user_message, reply)
                return {"reply": reply, "action": action_data, "emotion": "informative"}

        # 5. ACTION: Dynamic Tool Synthesis
        if any(w in lowered for w in ["build a tool", "create a tool", "make a script", "build a script", "generate a widget"]):
            tool_res = self._handle_tool_intent(user_message)
            if tool_res.get("success"):
                response_text = f"I've built the tool `{tool_res['tool_name']}` for you in `tools/custom/`! Check your dashboard."
                action_data = {"type": "tool_created", "tool": tool_res}
                self._record_interaction(user_message, response_text)
                return {"reply": response_text, "action": action_data, "emotion": "proud"}

        # 6. Conversational Mentorship Dialogue
        recent_chats = self.db.get_recent_chat(limit=6)
        learner_ctx = self.learner.get_learner_context_for_prompt()

        sensory_info = []
        if vision_state:
            sensory_info.append(f"Vision: Present={vision_state.get('present')}, Fatigue={vision_state.get('fatigue_level')}, PhoneDetected={vision_state.get('phone_detected')}")
        if activity_state:
            sensory_info.append(f"Current Window: '{activity_state.get('window_title')}' (Category: {activity_state.get('category')})")

        context_prompt = (
            f"{SYSTEM_PERSONA}\n\n"
            f"=== CURRENT USER PROFILE ===\n{learner_ctx}\n\n"
            f"=== REAL-TIME SENSORY STATUS ===\n{chr(10).join(sensory_info)}\n\n"
            f"=== RECENT CHAT HISTORY ===\n"
        )
        for c in recent_chats:
            context_prompt += f"{c['role'].upper()}: {c['message']}\n"
        context_prompt += f"USER: {user_message}\nULTRON:"

        reply = self._call_gemini(context_prompt) or self._call_ollama(context_prompt)
        reply = reply or f"I'm with you, {USER_NAME}. What should we focus on next?"

        self._record_interaction(user_message, reply)
        return {"reply": reply, "action": action_data, "emotion": "attentive"}

    def _record_interaction(self, user_msg: str, ultron_reply: str):
        self.db.add_chat("user", user_msg)
        self.db.add_chat("ultron", ultron_reply)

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
