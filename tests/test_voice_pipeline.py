"""Automated voice pipeline QA tests (Scenarios A-D, streaming, fallback, interrupt, FastAPI).

Runs completely isolated from production .env and data/ultron_memory.db.
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from voice.speaker import Speaker, chunk_for_speech, sanitize_for_speech


SCENARIO_A_SHORT = "Your Pomodoro timer is now running for twenty-five minutes."

SCENARIO_B_MEDIUM = (
    "Newton's second law states that net force equals mass times acceleration. "
    "When mass stays constant, doubling the force doubles acceleration.\n\n"
    "For example, pushing a 2 kg cart with 10 N produces 5 m/s^2 of acceleration."
)

SCENARIO_C_LONG = (
    "Paragraph one introduces photosynthesis. Plants capture sunlight in chloroplasts using chlorophyll "
    "molecules embedded in thylakoid membranes.\n\n"
    "Paragraph two explains the light-dependent reactions. Water molecules split to release oxygen gas, "
    "while electrons generate ATP and NADPH energy carriers.\n\n"
    "Paragraph three covers the Calvin cycle in the stroma. Carbon dioxide is fixed by RuBisCO into "
    "three-carbon sugars that eventually form glucose.\n\n"
    "Paragraph four summarizes why temperature and light intensity act as limiting factors on reaction rate."
)

SCENARIO_D_VERY_LONG = "\n\n".join(
    [
        (
            f"Section {idx} covers key engineering concepts for high-reliability distributed voice systems. "
            f"First, audio chunks must preserve strict causal sequence numbers so late network packets cannot "
            f"play out of order. Second, every paragraph boundary requires a calm breath pause so listeners "
            f"absorb complex multi-step derivations without cognitive overload. Third, graceful fallback to "
            f"local offline synthesis keeps interactive coaching operational even when external cloud links fluctuate."
        )
        for idx in range(1, 11)
    ]
)


class VoicePipelineTests(unittest.TestCase):
    def test_streaming_tts_removes_only_nonfinal_chunk_punctuation(self):
        self.assertEqual(sanitize_for_speech("First clause,"), "First clause,")
        events = []
        tts_inputs = []
        done_evt = threading.Event()

        def fake_synthesize(text, retries=2):
            tts_inputs.append(text)
            return b"fake-audio", "audio/mp3"

        def on_speak(spoken_text, audio_bytes, mime_type, meta):
            events.append((spoken_text, dict(meta)))
            if meta.get("is_final"):
                done_evt.set()

        spk = Speaker(output_target="browser")
        spk.set_on_speak_listener(on_speak)
        try:
            with patch.object(spk, "_synthesize_chunk", side_effect=fake_synthesize):
                uid = spk.begin_streaming_utterance()
                spk.feed_streaming_chunk(uid, "First sentence.", paragraph_end=False)
                spk.feed_streaming_chunk(uid, "Second clause,", paragraph_end=False)
                spk.feed_streaming_chunk(uid, "Final sentence.", paragraph_end=True)
                spk.finish_streaming_utterance(uid)

                self.assertTrue(done_evt.wait(timeout=5), "Mock TTS stream timed out")

            self.assertEqual(
                tts_inputs,
                ["First sentence", "Second clause", "Final sentence."],
            )
            self.assertEqual(
                [text for text, _ in events],
                ["First sentence.", "Second clause,", "Final sentence."],
            )
        finally:
            spk.interrupt()

    def test_sanitize_expansions_and_paragraph_preservation(self):
        raw = "Speed is **12 km/h** at 25°C, a = 5 m/s^2, and x + y = z -> solved.\n\nSecond paragraph 👍."
        clean = sanitize_for_speech(raw)
        self.assertIn("\n\n", clean)
        self.assertIn("kilometers per hour", clean)
        self.assertIn("degrees Celsius", clean)
        self.assertIn("meters per second squared", clean)
        self.assertIn("plus", clean)
        self.assertIn("equals", clean)
        self.assertIn("gives", clean)
        self.assertNotIn("**", clean)
        self.assertNotIn("👍", clean)

    def test_chunk_for_speech_preserves_all_paragraphs_a_through_d(self):
        for label, text, expected_paras in [
            ("A", SCENARIO_A_SHORT, 1),
            ("B", SCENARIO_B_MEDIUM, 2),
            ("C", SCENARIO_C_LONG, 4),
            ("D", SCENARIO_D_VERY_LONG, 10),
        ]:
            clean = sanitize_for_speech(text)
            chunks = chunk_for_speech(clean)
            self.assertGreaterEqual(len(chunks), expected_paras, f"Scenario {label} lost paragraphs")
            para_ends = [c for c, is_p_end in chunks if is_p_end]
            self.assertEqual(len(para_ends), expected_paras, f"Scenario {label} paragraph_end mismatch")
            joined = " ".join(c for c, _ in chunks)
            if label == "C":
                self.assertIn("Paragraph one", joined)
                self.assertIn("Paragraph four", joined)
            elif label == "D":
                self.assertIn("Section 1", joined)
                self.assertIn("Section 10", joined)
            # No silent truncation beyond old 360-char ceiling
            if len(clean) > 360:
                self.assertGreater(len(joined), 360)
                self.assertGreaterEqual(len(joined) / len(clean), 0.90)

    def test_real_tts_multi_paragraph_and_latency_measurement(self):
        events = []
        done_evt = threading.Event()

        def on_speak(spoken_text, audio_bytes, mime_type, meta):
            events.append((len(audio_bytes), audio_bytes[:4], dict(meta)))
            if meta.get("is_final"):
                done_evt.set()

        spk = Speaker(output_target="browser")
        spk.set_on_speak_listener(on_speak)
        try:
            # Measure Scenario C (4 paragraphs)
            t0 = time.monotonic()
            uid_c = spk.speak(SCENARIO_C_LONG, block=False)
            self.assertTrue(done_evt.wait(timeout=40), "Scenario C TTS timed out")
            total_c_ms = round((time.monotonic() - t0) * 1000.0, 1)

            c_chunks = [m for _, _, m in events if m["utterance_id"] == uid_c]
            self.assertGreaterEqual(len(c_chunks), 4)
            self.assertEqual([m["chunk_index"] for m in c_chunks], list(range(len(c_chunks))))
            self.assertEqual(sum(1 for m in c_chunks if m["is_final"]), 1)
            self.assertTrue(c_chunks[-1]["is_final"])
            self.assertEqual(sum(1 for m in c_chunks if m["paragraph_end"]), 4)
            for sz, hdr, _ in events:
                self.assertGreater(sz, 100)
                self.assertTrue(hdr.startswith(b"ID3") or hdr.startswith(b"\xff") or hdr == b"RIFF")

            first_chunk_c_ms = c_chunks[0]["latency_ms"]

            # Measure Scenario D (~3500+ chars, 10 paragraphs) chunked vs single-shot baseline
            events.clear()
            done_evt.clear()
            uid_d = spk.speak(SCENARIO_D_VERY_LONG, block=False)
            self.assertTrue(done_evt.wait(timeout=110), "Scenario D TTS timed out")
            d_chunks = [m for _, _, m in events if m["utterance_id"] == uid_d]
            self.assertGreaterEqual(len(d_chunks), 10)
            self.assertEqual([m["chunk_index"] for m in d_chunks], list(range(len(d_chunks))))
            self.assertTrue(d_chunks[-1]["is_final"])
            self.assertEqual(sum(1 for m in d_chunks if m["paragraph_end"]), 10)
            first_chunk_d_ms = d_chunks[0]["latency_ms"]

            baseline_ms = None
            t_b = time.monotonic()
            try:
                b_audio = spk._synthesize_edge_memory(sanitize_for_speech(SCENARIO_D_VERY_LONG))
                if b_audio:
                    baseline_ms = round((time.monotonic() - t_b) * 1000.0, 1)
            except Exception:
                baseline_ms = None

            diag = spk.get_diagnostics()
            self.assertEqual(diag["chunks_failed"], 0)
            self.assertEqual(diag["utterances_completed"], 2)
            print(
                f"\n[Metrics] Scenario C chunks={len(c_chunks)} first_chunk_ms={first_chunk_c_ms} total_ms={total_c_ms} | "
                f"Scenario D chunks={len(d_chunks)} first_chunk_ms={first_chunk_d_ms} baseline_single_shot_ms={baseline_ms}"
            )
        finally:
            spk.interrupt()

    def test_streaming_utterance_incremental_feed(self):
        events = []
        done_evt = threading.Event()

        def on_speak(spoken_text, audio_bytes, mime_type, meta):
            events.append((len(audio_bytes), dict(meta)))
            if meta.get("is_final"):
                done_evt.set()

        spk = Speaker(output_target="browser")
        spk.set_on_speak_listener(on_speak)
        try:
            uid = spk.begin_streaming_utterance()
            parts = [
                ("First sentence arrives immediately from the stream.", True),
                ("Second paragraph arrives next.", False),
                ("It continues cleanly in exact sequence.", True),
            ]
            for text, p_end in parts:
                spk.feed_streaming_chunk(uid, text, paragraph_end=p_end)
            spk.finish_streaming_utterance(uid)

            self.assertTrue(done_evt.wait(timeout=30), "Streaming utterance timed out")
            self.assertEqual(len(events), 3)
            self.assertEqual([m["chunk_index"] for _, m in events], [0, 1, 2])
            self.assertFalse(events[0][1]["is_final"])
            self.assertFalse(events[1][1]["is_final"])
            self.assertTrue(events[2][1]["is_final"])
            self.assertTrue(events[0][1]["paragraph_end"])
            self.assertFalse(events[1][1]["paragraph_end"])
            self.assertTrue(events[2][1]["paragraph_end"])
        finally:
            spk.interrupt()

    def test_retry_and_piper_fallback_on_cloud_failure(self):
        events = []
        done_evt = threading.Event()

        def on_speak(spoken_text, audio_bytes, mime_type, meta):
            events.append((audio_bytes, mime_type, dict(meta)))
            if meta.get("is_final"):
                done_evt.set()

        spk = Speaker(output_target="browser")
        spk.set_on_speak_listener(on_speak)
        try:
            with patch.object(spk, "_synthesize_edge_memory", side_effect=RuntimeError("network down")):
                spk.speak(SCENARIO_B_MEDIUM, block=False)
                self.assertTrue(done_evt.wait(timeout=30), "Piper fallback timed out")

            diag = spk.get_diagnostics()
            self.assertGreaterEqual(diag["chunks_retried"], 2)
            self.assertGreaterEqual(diag["fallback_piper_count"], 2)
            self.assertEqual(diag["chunks_failed"], 0)
            for audio_bytes, mime_type, _ in events:
                self.assertEqual(mime_type, "audio/wav")
                self.assertEqual(audio_bytes[:4], b"RIFF")
        finally:
            spk.interrupt()

    def test_interrupt_stops_stale_utterance_and_allows_new(self):
        events = []
        interrupts = []
        first_chunk_evt = threading.Event()
        new_done_evt = threading.Event()
        new_uid_holder = {"uid": None}

        def on_speak(spoken_text, audio_bytes, mime_type, meta):
            events.append(dict(meta))
            if meta["utterance_id"] == 1:
                first_chunk_evt.set()
            if new_uid_holder["uid"] is not None and meta["utterance_id"] == new_uid_holder["uid"] and meta["is_final"]:
                new_done_evt.set()

        def on_interrupt(min_uid):
            interrupts.append(min_uid)

        spk = Speaker(output_target="browser")
        spk.set_on_speak_listener(on_speak)
        spk.set_on_interrupt_listener(on_interrupt)
        try:
            old_uid = spk.speak(SCENARIO_D_VERY_LONG, block=False)
            self.assertTrue(first_chunk_evt.wait(timeout=15), "First chunk did not arrive")
            min_valid = spk.interrupt()
            self.assertGreater(min_valid, old_uid)
            self.assertIn(min_valid, interrupts)

            new_uid = spk.speak("Stopped. What would you like next?", block=False)
            new_uid_holder["uid"] = new_uid
            self.assertTrue(new_done_evt.wait(timeout=20), "Post-interrupt utterance timed out")

            first_new_idx = next(i for i, e in enumerate(events) if e["utterance_id"] == new_uid)
            post_interrupt_old = [m for m in events[first_new_idx:] if m["utterance_id"] <= old_uid]
            self.assertEqual(post_interrupt_old, [])
        finally:
            spk.interrupt()

    def test_fastapi_chat_stream_and_diagnostics_isolated_db(self):
        from fastapi.testclient import TestClient
        import server
        from memory.db import MemoryDB

        tmp_dir = tempfile.mkdtemp(prefix="ultron_voice_qa_")
        tmp_db_path = os.path.join(tmp_dir, "test_memory.db")
        iso_db = MemoryDB(db_path=tmp_db_path)

        def fake_stream(user_message="", **kwargs):
            yield {"type": "token", "text": "First paragraph explains kinematics clearly. ", "first_token_ms": 18.0}
            yield {"type": "token", "text": "Velocity changes with acceleration.\n\n", "first_token_ms": 18.0}
            yield {"type": "token", "text": "Second paragraph concludes the solution step by step.", "first_token_ms": 18.0}
            full = (
                "First paragraph explains kinematics clearly. Velocity changes with acceleration.\n\n"
                "Second paragraph concludes the solution step by step."
            )
            yield {
                "type": "done",
                "result": {
                    "reply": full,
                    "spoken": full,
                    "source": "mock_gemini_stream",
                    "timings": {"total_ms": 42.0, "first_token_ms": 18.0},
                },
            }

        orig_db = server.db
        try:
            server.db = iso_db
            with patch.object(server.brain, "generate_chat_response_stream", side_effect=fake_stream):
                # Remote unauthenticated client must still be rejected
                with TestClient(server.app, base_url="https://192.168.1.55:8443", client=("192.168.1.55", 50000)) as remote_client:
                    r_denied = remote_client.get("/api/voice/diagnostics")
                    self.assertIn(r_denied.status_code, (401, 403))

                # Localhost client bootstraps session cookie via GET / then calls protected APIs
                with TestClient(server.app, base_url="https://127.0.0.1:8443", client=("127.0.0.1", 50000)) as client:
                    boot = client.get("/")
                    self.assertEqual(boot.status_code, 200)
                    resp_diag = client.get("/api/voice/diagnostics")
                    self.assertEqual(resp_diag.status_code, 200)
                    data_diag = resp_diag.json()
                    self.assertIn("utterances_started", data_diag)
                    self.assertIn("chunks_generated", data_diag)

                    resp_stream = client.post(
                        "/api/chat/stream",
                        json={"message": "Explain kinematics", "is_voice": True},
                    )
                    self.assertEqual(resp_stream.status_code, 200)
                    lines = [line for line in resp_stream.text.strip().splitlines() if line.strip()]
                    self.assertGreaterEqual(len(lines), 4)
                    parsed = [json.loads(line) for line in lines]
                    self.assertFalse(any(p.get("type") == "error" for p in parsed), f"Stream error: {parsed}")
                    self.assertTrue(any(p.get("type") == "delta" for p in parsed), f"Missing delta: {parsed}")
                    done_frames = [p for p in parsed if p.get("type") == "done"]
                    self.assertEqual(len(done_frames), 1)
                    self.assertIn("First paragraph", done_frames[0]["reply"])
                    self.assertIn("Second paragraph", done_frames[0]["reply"])

                    resp_int = client.post("/api/voice/interrupt")
                    self.assertEqual(resp_int.status_code, 200)
                    self.assertEqual(resp_int.json()["status"], "interrupted")
                    self.assertIn("min_utterance_id", resp_int.json())
        finally:
            server.db = orig_db
            server.speaker.interrupt()


if __name__ == "__main__":
    unittest.main(verbosity=2)
