"""Phase 10 visual-media engine: visual plan -> asset search -> rights check -> selection -> (AI fallback) -> motion/compositing -> QC.

Everything here is downstream of script approval and render-only: approved scripts, evidence and storyboards are never modified.
Projects without projects/<slug>/visuals/ render exactly as before (the text-based renderer stays the fallback).
"""
