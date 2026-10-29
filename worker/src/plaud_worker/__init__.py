"""plaud_worker — local worker that turns Plaud recordings into
Circleback-style meeting notes in Notion.

Pipeline (built incrementally):
    Plaud MCP server → local Whisper + diarization → voiceprint identification
    → OpenAI structuring → Notion writer (Circleback template) → SQLite ledger
"""

__version__ = "0.1.0"
