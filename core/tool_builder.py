"""ULTRON Dynamic Tool & Micro-Structure Builder.

Enables ULTRON to write small tools, scripts, and helper widgets autonomously
based on user study tasks, and register them dynamically.
"""

import ast
import re
from pathlib import Path
from typing import Dict, Any, Optional
from google import genai
from config import GEMINI_API_KEY, GEMINI_MODEL, TOOLS_DIR
from memory.db import MemoryDB


class ToolBuilder:
    def __init__(self, db: Optional[MemoryDB] = None):
        self.db = db or MemoryDB()
        self.api_key = GEMINI_API_KEY
        self.model = GEMINI_MODEL
        self.client = None
        if self.api_key:
            try:
                self.client = genai.Client(api_key=self.api_key)
            except Exception as e:
                print(f"[ToolBuilder] Could not init genai Client: {e}")

    def build_tool(self, tool_name: str, requirement: str, language: str = "python") -> Dict[str, Any]:
        """Autonomously synthesizes and validates a new utility tool or widget."""
        clean_name = re.sub(r"[^a-zA-Z0-9_]", "_", tool_name.lower().strip())
        ext = ".py" if language == "python" else ".html"
        tool_file = TOOLS_DIR / f"{clean_name}{ext}"

        prompt = f"""You are the ULTRON Tool Synthesis Engine.
The user needs a small, functional, standalone study/utility tool.

Tool Name: {clean_name}
Target Language: {language}
Requirement: {requirement}

Instructions:
1. Write clean, complete, self-contained code.
2. If Python: make it runnable directly with `python3 {clean_name}.py`. Include helpful CLI or GUI/terminal output.
3. If HTML: make it a standalone interactive single-page app with modern Tailwind CSS or sleek CSS styling.
4. Output ONLY the code inside a ```{language} ... ``` markdown block.
"""

        try:
            if not self.client:
                return {"success": False, "error": "Gemini client not initialized"}

            resp = self.client.models.generate_content(
                model=self.model,
                contents=prompt
            )
            raw = resp.text.strip()
            code = raw
            if f"```{language}" in raw:
                code = raw.split(f"```{language}")[1].split("```")[0].strip()
            elif "```" in raw:
                code = raw.split("```")[1].split("```")[0].strip()

            if language == "python":
                try:
                    ast.parse(code)
                except SyntaxError as se:
                    return {"success": False, "error": f"Generated code failed syntax check: {se}"}

            with open(tool_file, "w", encoding="utf-8") as f:
                f.write(code)

            # Register in database
            self.db.register_tool(
                name=clean_name,
                description=requirement,
                code_path=str(tool_file)
            )

            print(f"[ToolBuilder] Built new tool '{clean_name}' at {tool_file}")
            return {
                "success": True,
                "tool_name": clean_name,
                "file_path": str(tool_file),
                "language": language,
                "code": code
            }

        except Exception as e:
            return {"success": False, "error": str(e)}
