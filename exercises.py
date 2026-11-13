"""Pulls embedded exercise/question sections out of a document that was
classified as lecture material and files them into 04-Practice/ verbatim.

filing.py's atomization is concept-oriented (a note is "a concept together
with its explanation") -- a "Tutorial Questions" or "Think About It" list
has no explanation attached to it, so it was never turned into a note and
silently vanished, along with any coverage-recovery pass over the same
text (recovery re-runs the same concept-oriented prompt). This module
targets exactly that gap: it doesn't reclassify the document, it just
recovers the practice-shaped fragment of a lecture-shaped document.
"""
import gemini_client

EXTRACT_PROMPT = """The document below was filed as instructional/lecture material. Some lecture \
documents also contain questions, problems, or tasks for the student to work through: labeled \
sections (e.g. "Tutorial Questions", "Practice Questions", "Exercises", "Hands-on Task", \
"Think About It", a numbered problem set at the end) AND isolated one-off questions posed on \
their own. Capture ALL of them -- including questions the document already answers, worked \
examples, and questions that merely point at homework or solutions elsewhere (write those as \
the question plus whatever answer/pointer the document gives). The only things to skip are \
non-questions: rhetorical asides, polls, admin remarks, and layout fragments.

Quality bar for isolated (unsectioned) questions:
- A short fragment ("Others?", "More of these?", a bare noun with "?") is NOT skipped if its \
  referent is recoverable from the nearby slides: reconstruct the full question from the \
  surrounding transcript content, write it out in full, and prefix it with "[reconstructed: \
  <topic>]". Only skip a fragment if nothing in the document lets you reconstruct what it asks
- Each output question must be self-contained (understandable with the bracketed context alone) \
  and substantive (a real task or concept question worth practicing, not a poll or admin remark)

Document:
---
{transcript}
---

Output verbatim: original wording and numbering preserved, in source order, with the original \
section heading kept before each section if the source has one. Isolated questions with no section \
heading go under the heading "## Isolated questions", one per line, prefixed with the slide topic \
in square brackets (e.g. "[packet switching] Why is circuit switching wasteful for bursty \
traffic?") so they carry their context. If nothing passes the quality bar, output exactly the \
single word NONE.

Output only the extracted text (or NONE), nothing else."""


def extract_embedded_exercises(transcript: str) -> str:
    raw = gemini_client.text_call(EXTRACT_PROMPT.format(transcript=transcript))
    text = raw.strip()
    if not text or text.upper() == "NONE":
        return ""
    return text
