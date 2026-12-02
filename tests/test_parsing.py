import unittest

from voicedoc.cli import parse_avf_audio_devices
from voicedoc.prompts import (extract_title, front_matter, prompt_for, render_for_llm,
                              render_raw_txt, strip_code_fences)
from voicedoc.providers.openrouter import OpenAICompatFormatter, OpenRouterTranscriber, parse_verbose_json
from tests.helpers import make_cfg, TmpTestCase

WORD_SPEAKERS = {
    "text": "hi there yes hello", "duration": 9.0, "language": "en",
    "segments": [{"start": 0, "end": 4, "text": "hi there yes"}, {"start": 4, "end": 8, "text": "hello"}],
    "words": [
        {"word": "hi", "start": 0.0, "end": 0.3, "speaker": "A"},
        {"word": "there", "start": 0.3, "end": 0.6, "speaker": "A"},
        {"word": "yes", "start": 3.0, "end": 3.3, "speaker": "B"},
        {"word": "hello", "start": 4.0, "end": 4.4, "speaker_label": "A"},
    ],
    "usage": {"seconds": 9, "cost": 0.0012},
}


class VerboseJsonTests(unittest.TestCase):
    def test_words_with_speakers_rebuild_turns(self):
        r = parse_verbose_json(WORD_SPEAKERS)
        self.assertTrue(r.diarized)
        self.assertEqual([(s.speaker, s.text) for s in r.segments],
                         [("Speaker 1", "hi there"), ("Speaker 2", "yes"), ("Speaker 1", "hello")])
        self.assertEqual(r.speaker_count(), 2)
        self.assertEqual(r.usage.cost_usd, 0.0012)
        self.assertEqual(r.usage.audio_sec, 9)

    def test_segment_speakers_and_label_order(self):
        resp = {"segments": [{"start": 0, "end": 1, "text": "a", "speaker": "speaker_7"},
                             {"start": 5, "end": 6, "text": "b", "speaker": 3},
                             {"start": 9, "end": 10, "text": "c", "speaker": "speaker_7"}]}
        r = parse_verbose_json(resp)
        self.assertEqual([s.speaker for s in r.segments], ["Speaker 1", "Speaker 2", "Speaker 1"])

    def test_same_speaker_close_segments_merge(self):
        resp = {"segments": [{"start": 0, "end": 1, "text": "a", "speaker": "A"},
                             {"start": 1.2, "end": 2, "text": "b", "speaker": "A"}]}
        self.assertEqual(parse_verbose_json(resp).segments[0].text, "a b")

    def test_no_speaker_info_flags_not_diarized(self):
        r = parse_verbose_json({"segments": [{"start": 0, "end": 1, "text": "x"}]})
        self.assertFalse(r.diarized)
        self.assertEqual(r.segments[0].speaker, "Speaker 1")

    def test_text_only_and_empty(self):
        r = parse_verbose_json({"text": "just text", "duration": 3})
        self.assertEqual(r.text, "just text")
        self.assertEqual(parse_verbose_json({"text": "  "}).segments, [])


class PayloadTests(TmpTestCase):
    def test_stt_payload_matches_spec(self):
        cfg = make_cfg(self.tmp, STT_PROVIDER_OPTIONS='{"assemblyai": {"speakers_expected": 3}}')
        p = OpenRouterTranscriber(cfg).build_payload("QUJD")
        self.assertEqual(p["input_audio"], {"data": "QUJD", "format": "mp3"})
        self.assertEqual(p["response_format"], "verbose_json")
        self.assertEqual(p["timestamp_granularities"], ["word", "segment"])
        self.assertIs(p["diarize"], True)
        self.assertEqual(p["provider"]["zdr"], True)
        self.assertEqual(p["provider"]["data_collection"], "deny")
        self.assertEqual(p["provider"]["options"], {"assemblyai": {"speakers_expected": 3}})

    def test_stt_calls_correct_url(self):
        seen = {}
        def post(url, headers, payload, **kw):
            seen.update(url=url, headers=headers, kw=kw)
            return WORD_SPEAKERS
        f = self.tmp / "a.mp3"
        f.write_bytes(b"abc")
        OpenRouterTranscriber(make_cfg(self.tmp), post).transcribe(f)
        self.assertEqual(seen["url"], "https://openrouter.ai/api/v1/audio/transcriptions")
        self.assertEqual(seen["headers"], {"Authorization": "Bearer sk-test"})

    def test_formatter_privacy_only_for_openrouter(self):
        orf = OpenAICompatFormatter(make_cfg(self.tmp)).build_payload("s", "u")
        self.assertEqual(orf["provider"], {"zdr": True, "data_collection": "deny"})
        self.assertEqual(orf["usage"], {"include": True})
        ollama = OpenAICompatFormatter(make_cfg(self.tmp, FORMATTER_BASE_URL="http://localhost:11434/v1",
                                                FORMATTER_MODEL="llama3.1:8b")).build_payload("s", "u")
        self.assertNotIn("provider", ollama)       # config-only swap to Ollama
        self.assertNotIn("usage", ollama)
        self.assertNotIn("reasoning", orf)
        luna = OpenAICompatFormatter(make_cfg(self.tmp, FORMATTER_MODEL="openai/gpt-6-luna",
                                              FORMATTER_REASONING_EFFORT="low")).build_payload("s", "u")
        self.assertEqual(luna["reasoning"], {"effort": "low"})

    def test_formatter_url_and_parse(self):
        seen = {}
        def post(url, headers, payload, **kw):
            seen["url"] = url
            return {"choices": [{"message": {"content": "# T"}, "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.002}}
        cfg = make_cfg(self.tmp, FORMATTER_BASE_URL="http://localhost:11434/v1/")
        r = OpenAICompatFormatter(cfg, post).format("s", "u")
        self.assertEqual(seen["url"], "http://localhost:11434/v1/chat/completions")
        self.assertEqual((r.text, r.finish_reason, r.usage.tokens_in, r.usage.cost_usd), ("# T", "length", 10, 0.002))


class TextHelperTests(unittest.TestCase):
    PARTS = [{"offset": 0.0, "duration": 600.0, "segments": [{"start": 3, "speaker": "Speaker 1", "text": "hi"}]},
             {"offset": 600.0, "duration": 60.0, "segments": [{"start": 5, "speaker": "Speaker 1", "text": "yo"}]}]

    def test_render_marks_part_boundaries_and_absolute_time(self):
        s = render_for_llm(self.PARTS, {"created": "d", "duration": "00:11:00"})
        self.assertIn("=== PART 2 of 2 (starts at 00:10:00)", s)
        self.assertIn("[00:10:05] Speaker 1: yo", s)
        raw = render_raw_txt(self.PARTS, {"created": "d", "duration": "x", "recording": "mic"})
        self.assertIn("--- part 2 of 2 (starts at 00:10:00) ---", raw)

    def test_prompts_differ_and_forbid_invention(self):
        m, d = prompt_for("meeting"), prompt_for("dictation")
        self.assertNotEqual(m, d)
        for p in (m, d):
            self.assertIn("Never invent names", p)
            self.assertIn("RESTART in every part", p)
        for section in ("## Summary", "## Decisions", "## Action items", "## Open questions", "## Transcript"):
            self.assertIn(section, m)
        self.assertIn("## Source", d)

    def test_fences_title_frontmatter(self):
        self.assertEqual(strip_code_fences("```markdown\n# A\nx\n```"), "# A\nx")
        self.assertEqual(extract_title("junk\n# My Title\n## S"), "My Title")
        fm = front_matter({"title": 'He said "hi": ok', "parts": 2})
        self.assertTrue(fm.startswith("---\n") and fm.endswith("\n---"))
        self.assertIn('title: "He said \\"hi\\": ok"', fm)
        self.assertIn("parts: 2", fm)

    def test_slug_keeps_non_ascii_titles(self):
        from voicedoc.util import slugify
        self.assertEqual(slugify("गिनती का अभ्यास"), "गिनती-का-अभ्यास")
        self.assertEqual(slugify("Weekly Sync: Q4!"), "weekly-sync-q4")
        self.assertEqual(slugify("!!!"), "untitled")

    def test_parse_avfoundation_devices(self):
        text = ("[AVFoundation indev @ 0x1] AVFoundation video devices:\n"
                "[AVFoundation indev @ 0x1] [0] FaceTime HD Camera\n"
                "[AVFoundation indev @ 0x1] AVFoundation audio devices:\n"
                "[AVFoundation indev @ 0x1] [0] MacBook Pro Microphone\n"
                "[AVFoundation indev @ 0x1] [1] Teams Audio\n")
        self.assertEqual(parse_avf_audio_devices(text), [(0, "MacBook Pro Microphone"), (1, "Teams Audio")])


if __name__ == "__main__":
    unittest.main()
