"""Cartoon Studio renderer, vendored into FaceFree for the Cartoon Studio add-on (scripts/cartoon_studio/NOTICE.md).

Only the deterministic 2D renderer, the showrunner (cast design, script writing, auto-direction) and the procedural music are
included. The original local web app, its Piper voices and its Ollama/Claude settings file are not: FaceFree supplies the voices
(Kokoro, see voices.py) and the language model (llm.BACKEND) itself. Entry point for FaceFree: scripts/cartoon_studio/facefree.py.
"""

__version__ = "1.0.0+facefree"
