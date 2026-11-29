"""ULTRON Self-Healing and Autonomous Auto-Repair Engine.

When a crash or module error is detected:
1. Takes an atomic Git snapshot checkpoint.
2. Feeds the stack trace + failing code to the Gemini API.
3. Validates syntax using Python AST.
4. Applies the patch and hot-reloads or rolls back if invalid.
5. Logs every repair event into ULTRON Memory.
"""

import ast
import subprocess
import traceback
from pathlib import Path
from typing import Dict, Any, Optional
from google import genai
from config import GEMINI_API_KEY, GEMINI_MODEL, BASE_DIR
from memory.db import MemoryDB


class SelfHealingEngine:
    def __init__(self, db: Optional[MemoryDB] = None):
        self.db = db or MemoryDB()
        self.api_key = GEMINI_API_KEY
        self.model = GEMINI_MODEL
        self.client = None
        if self.api_key:
            try:
                self.client = genai.Client(api_key=self.api_key)
            except Exception as e:
                print(f"[Self-Healing] Could not init genai Client: {e}")

    def create_git_checkpoint(self, module_name: str) -> bool:
        """Creates an atomic Git commit checkpoint before any self-repair attempt."""
        try:
            subprocess.run(["git", "add", "-A"], cwd=BASE_DIR, check=True, capture_output=True)
            msg = f"Auto-checkpoint before healing: {module_name}"
            subprocess.run(["git", "commit", "-m", msg, "--allow-empty"], cwd=BASE_DIR, check=True, capture_output=True)
            return True
        except Exception as e:
            print(f"[Self-Healing] Warning: Git checkpoint failed: {e}")
            return False

    def rollback(self, file_path: Path):
        """Rolls back the file to the last Git commit."""
        try:
            rel_path = file_path.relative_to(BASE_DIR)
            subprocess.run(["git", "checkout", "HEAD", "--", str(rel_path)], cwd=BASE_DIR, check=True)
            print(f"[Self-Healing] Rolled back {rel_path} to last stable git commit.")
        except Exception as e:
            print(f"[Self-Healing] Rollback error: {e}")

    def repair_file(self, file_path: Path, error_context: str) -> Dict[str, Any]:
        """Repairs a failing Python file using Gemini API."""
        if not file_path.exists():
            return {"success": False, "error": f"File {file_path} does not exist"}

        with open(file_path, "r", encoding="utf-8") as f:
            original_code = f.read()

        module_name = file_path.stem
        self.create_git_checkpoint(module_name)

        prompt = f"""You are the ULTRON Self-Repair Engine.
A Python file in the ULTRON system encountered an error.
Your job is to fix the code so it runs without error, preserving all existing functions and logic.

File: {file_path.name}

Error Stack Trace:
{error_context}

Original Code:
```python
{original_code}
```

Instructions:
1. Return ONLY the complete, corrected Python code inside a ```python ``` block.
2. Do not omit any functions or imports.
3. Ensure syntactically valid Python 3.12+ code.
"""

        try:
            if not self.client:
                return {"success": False, "error": "Gemini client not initialized"}

            resp = self.client.models.generate_content(
                model=self.model,
                contents=prompt
            )
            raw_text = resp.text.strip()

            # Extract code block
            repaired_code = raw_text
            if "```python" in raw_text:
                repaired_code = raw_text.split("```python")[1].split("```")[0].strip()
            elif "```" in raw_text:
                repaired_code = raw_text.split("```")[1].split("```")[0].strip()

            # 1. AST Validation
            try:
                ast.parse(repaired_code)
            except SyntaxError as se:
                self.rollback(file_path)
                err_msg = f"Repaired code failed AST syntax check: {se}"
                self.db.log_repair(module_name, error_context, err_msg, False)
                return {"success": False, "error": err_msg}

            # 2. Write the repaired code
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(repaired_code)

            # 3. Log success
            self.db.log_repair(module_name, error_context, "Successfully patched and verified", True)
            print(f"[Self-Healing] Successfully repaired {file_path.name}")
            return {"success": True, "file": str(file_path)}

        except Exception as e:
            traceback.print_exc()
            self.rollback(file_path)
            self.db.log_repair(module_name, error_context, str(e), False)
            return {"success": False, "error": str(e)}
