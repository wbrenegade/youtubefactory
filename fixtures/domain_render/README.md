# Domain render fixtures (Phase 8) — NON-PUBLISHABLE TEST FIXTURES

Synthetic narration and TEST ONLY evidence used to validate rendering, themes, branding, thumbnails,
metadata and QC across domains. They are not projects: they never appear in `projects/`, the idea queue,
topic discovery or duplicate detection, and `factory.py publish` refuses anything marked as a fixture.

- `<domain>/fixture.json` — the hand-written fixture (sections, scenes, sentences, visual cards, thumbnail input)
- `<domain>/{evidence,cards,storyboard,metadata,thumbnail,checks}.json` — derived by `factory.py smoke-domains`
- `output/` — rendered videos, thumbnails, audio, logs, per-domain QC and `ready_for_review/` packages

Run: `python factory.py smoke-domains` (free: local Kokoro + FFmpeg, no paid calls, no uploads).
