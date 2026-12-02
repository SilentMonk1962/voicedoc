"""Formatter prompts (separate for meeting and dictation) and prompt/text helpers."""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from .util import fmt_hms

RULES = """\
HARD RULES
- Never invent names, facts, numbers, dates, owners or decisions. If it is not in the transcript, leave it out.
- Speakers are only the generic labels from the transcript ("Speaker 1", "Speaker 2", ...). Do not guess real names for speakers, even if a name is mentioned. Names spoken inside the dialogue may appear in the text as spoken.
- The transcript is split into PARTs. Speaker labels RESTART in every part: "Speaker 1" in Part 2 may be a different person than "Speaker 1" in Part 1. Merge labels across parts ONLY when it is obvious they are the same person (a sentence continues across the boundary, or a direct reply makes it clear). Otherwise keep them apart by writing "Speaker N (part K)" for the later part. Keep a line "--- part boundary ---" in the transcript where a part changes.
- Reply in the same language as the transcript. Output Markdown only, no preamble, no code fences.
"""

MEETING_PROMPT = """\
You turn a diarized meeting transcript into a clean meeting document.

""" + RULES + """
OUTPUT, exactly these sections in this order:
# <short descriptive title, max 10 words>
## Summary
3-6 sentences on what the meeting was about and what was concluded.
## Decisions
Bullets of decisions that were actually made. If none: "None identified."
## Action items
One bullet per item: "- [ ] <action> | Owner: Speaker N or Unassigned | Due: <only if stated, else Not stated>". If none: "None identified."
## Open questions
Bullets of questions raised but not answered. If none: "None identified."
## Transcript
The cleaned transcript, one block per turn: "[HH:MM:SS] Speaker N: text". Remove filler words, stutters and false starts; fix obvious transcription slips; keep every substantive statement, the order, and the timestamps. Do not summarise or drop content here.
"""

DICTATION_PROMPT = """\
You turn a dictated voice note into a well-structured document.

""" + RULES + """
STEPS
1. Infer the document type from the content (e.g. email, message, meeting notes, to-do list, product requirement, memo, journal entry, idea, plan). Do not ask questions.
2. Apply spoken formatting commands literally ("new paragraph", "bullet", "full stop"), and do not print the command words.
3. Structure it as that document type would be structured: sensible headings, bullets or numbered steps where the content is a list, short paragraphs otherwise. Improve clarity but keep the author's meaning, voice and every fact.

OUTPUT, in this order:
# <short descriptive title, max 10 words>
**Type:** <inferred document type>
<the structured document>
## Source
The cleaned verbatim dictation: filler words, stutters and false starts removed, nothing else changed, timestamps omitted.
"""


def prompt_for(doc_mode: str) -> str:
    return MEETING_PROMPT if doc_mode == "meeting" else DICTATION_PROMPT


# ---------------------------------------------------------------- transcript rendering

def _line(seg: Dict[str, Any], offset: float) -> str:
    return "[%s] %s: %s" % (fmt_hms(offset + float(seg["start"])), seg["speaker"], seg["text"])


def render_for_llm(parts: List[Dict[str, Any]], meta: Dict[str, str]) -> str:
    """Formatter input. `parts` = [{offset, duration, segments:[{start,speaker,text}]}]."""
    head = "RECORDING: %s | duration %s | %d part(s)" % (
        meta.get("created", ""), meta.get("duration", ""), len(parts))
    out = [head]
    for i, p in enumerate(parts, 1):
        out.append("")
        out.append("=== PART %d of %d (starts at %s) - speaker labels are local to this part ===" % (
            i, len(parts), fmt_hms(p["offset"])))
        out.extend(_line(s, p["offset"]) for s in p["segments"])
    return "\n".join(out)


def render_raw_txt(parts: List[Dict[str, Any]], meta: Dict[str, str]) -> str:
    """Plain-text timestamped transcript (verbatim from the STT, no LLM)."""
    out = ["VoiceDoc raw transcript",
           "Date: %s" % meta.get("created", ""),
           "Duration: %s" % meta.get("duration", ""),
           "Recording: %s" % meta.get("recording", ""),
           "Note: speaker labels restart in every part."]
    for i, p in enumerate(parts, 1):
        out.append("")
        out.append("--- part %d of %d (starts at %s) ---" % (i, len(parts), fmt_hms(p["offset"])))
        out.extend(_line(s, p["offset"]) for s in p["segments"])
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- output cleanup

def strip_code_fences(text: str) -> str:
    t = text.strip()
    m = re.match(r"^```[a-zA-Z]*\n(.*)\n```$", t, re.S)
    return m.group(1).strip() if m else t


def extract_title(md: str) -> Optional[str]:
    for line in md.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return None


def front_matter(fields: Dict[str, Any]) -> str:
    """YAML front matter. Values are JSON-quoted so colons/quotes stay valid YAML."""
    import json
    lines = ["---"]
    for k, v in fields.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            lines.append("%s: %s" % (k, v))
        else:
            lines.append("%s: %s" % (k, json.dumps(v, ensure_ascii=False)))
    lines.append("---")
    return "\n".join(lines)
