# YouTubeFactory

Turns a structured scene script into a narrated 1920x1080 MP4 and an original 1280x720 thumbnail, fully offline, with no paid services.

- **Phase 2 (default):** Kokoro neural narration, camera-driven diagrams, transitions, automated QC.
- **Phase 1 (legacy, `--legacy`):** the original Windows SAPI + per-scene JPEG pipeline, kept unchanged.

## Install

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts\download_kokoro_models.py
```

The second command downloads the Kokoro-82M ONNX model (~325 MB) and voice pack (~28 MB), both Apache-2.0, into `models/kokoro/`. FFmpeg and ffprobe must be on `PATH`.

Note: the official `kokoro` PyTorch package does not support Python 3.13 (this venv). Phase 2 uses `kokoro-onnx`, which runs the same Kokoro v1.0 model on CPU through ONNX Runtime and uses a bundled eSpeak NG for phonemes.

## Run

```powershell
.\.venv\Scripts\python.exe main.py                     # Phase 2: content/video_001_v2.json
.\.venv\Scripts\python.exe main.py --content content/other.json
.\.venv\Scripts\python.exe main.py --legacy            # Phase 1: content/video_001.json
```

Phase 2 refuses to write to the id `video_001`, so the original Phase 1 outputs are never overwritten by it.

## Outputs (Phase 2, id `video_001_v2`)

- Video: `videos/video_001_v2.mp4` (H.264 High, yuv420p, 30 fps, AAC 48 kHz stereo, loudness-normalized to -16 LUFS)
- Thumbnail: `thumbnails/video_001_v2.png` (1280x720)
- Scene narration: `audio/video_001_v2/*.wav`
- QC report: `logs/video_001_v2_qc.json`
- Manifest with sentence timings: `logs/video_001_v2_manifest.json`
- Encoder log: `videos/.build/video_001_v2/ffmpeg_encode.log`

## Voice (content JSON → `tts`)

```json
"tts": {
  "engine": "kokoro",
  "fallback_engine": "sapi_powershell",
  "kokoro": { "voice": "am_michael", "speed": 1.0, "lang": "en-us" },
  "pauses": { "first_lead_in": 0.55, "lead_in": 0.3, "sentence": 0.32, "tail": 0.55, "last_tail": 1.1 }
}
```

- `speed` is 0.5–2.0. Other American male voices: `am_fenrir`, `am_puck` (similar quality grade), `am_echo`, `am_eric`, `am_liam`, `am_onyx`.
- Each sentence is synthesized separately and trimmed, then the configured pauses are inserted. The renderer uses these exact sentence times to sync captions, key points, and diagram animation.
- If Kokoro is missing or fails, the whole video is narrated with Windows SAPI, so the narrator stays consistent.

## Scene script fields (Phase 2 additions)

- `kicker`: small label above the headline (e.g. `CAUSE 1 OF 3`).
- `key_points`: `[{ "text": "...", "cue": "phrase from narration" }]`. Each point appears when the narrator says its cue phrase.
- `thumbnail`: `line_1`, `line_2`, `tagline`.
- `visual_type` picks the diagram: `overnight_failure`, `weak_battery`, `parasitic_draw`, `charging_system`, `diagnostic_path`, `summary_flow`.

## Renderer architecture

| Module | Role |
| --- | --- |
| `narration.py` | Kokoro / SAPI engines, sentence timing, pauses, fallback |
| `layout.py` | Rects, safe areas, auto-fitting text, text registry |
| `gfx.py` | Supersampled canvas, palette, easing, automotive diagram parts |
| `scenes_v2.py` | One class per `visual_type`; animations keyed to narration cues |
| `renderer_v2.py` | Layout zones, camera solver, sprites, captions, transitions, parallel frame rendering piped to FFmpeg |
| `thumbnail_v2.py` | Zone-based thumbnail with bounds, overlap, size, and contrast checks |
| `qc.py` | Layout, audio, and final-video checks |
| `pipeline_v2.py` | Orchestration |

The camera solver limits zoom and pan so that every label visible during a camera move stays fully in frame. QC then verifies this on every frame.

## Quality control

Layout QC runs before rendering and stops the run on errors:

- All zones inside the 5% safe area, with no overlap between zones.
- All screen text fits its zone at or above its minimum size.
- Screen text and stage labels never overlap while both are visible.
- Labels never partially overlap major graphics.
- No stage label is cropped by the camera for more than 0.25 s.

Final QC uses ffprobe and ffmpeg on the finished MP4:

- 1920x1080 H.264 and AAC streams present.
- Frame rate correct.
- Duration matches the timeline within 0.3 s.
- Audio and video stream lengths match within 0.2 s.
- No internal silence of 1.5 s or longer.
- Audio is not nearly silent.
- No blank or black frames outside the intended fades (sampled 4×/s).

The thumbnail must be 1280x720, with every text box inside the safe area, no overlap with the artwork, headline at least 96 px, and contrast of at least 4.5:1.

## Phase 3: research → script → storyboard → approval → render

Phase 3 lives in `factory.py` and `scripts/youtube_factory/phase3/`. `main.py` (Phase 1/2) is unchanged. Phase 3 never uploads or publishes anything.

### Setup

1. Copy `.env.example` to `.env`. API keys go only in `.env` or environment variables.
2. Free local AI: install Ollama, run `ollama pull qwen2.5:7b`, then set `YTF_LLM_PROVIDER=ollama` and `YTF_LLM_MODEL=qwen2.5:7b`.
3. Paid APIs are off by default. To use one you must set all of:
   - `YTF_PAID_API_ENABLED=true`
   - `YTF_MAX_SPEND_USD` greater than 0
   - both `YTF_PRICE_*_PER_MTOK` prices

   Each call is checked against the projected cost and recorded in `logs/llm_spend.json`.
4. Optional: `YOUTUBE_API_KEY` (YouTube Data API v3, free quota) for measured topic signals.
5. Run `.\.venv\Scripts\python.exe factory.py doctor` to see what's configured.

If no AI provider is configured, `research --extract`, `script`, and `metadata` stop with setup instructions. They never fall back to templates.

### Workflow

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py factory.py topics                                   # rank topics (API data or curated list)
& $py factory.py new "Why does my car battery keep dying?" --slug battery_longform --allow-related "long-form guide; video_001 is a short overview"
& $py factory.py research battery_longform --seeds "battery drain"   # fetch + snapshot sources
& $py factory.py research battery_longform --url https://...          # add more sources
& $py factory.py research battery_longform --extract                  # AI proposes claims; quotes verified mechanically
& $py factory.py claim battery_longform --source S2 --quote "<exact words from the page>" --text "<claim>"   # human claim
& $py factory.py script battery_longform                  # 7-9 min script, then checks + storyboard + review.md
& $py factory.py metadata battery_longform                # titles, thumbnail headlines, description, affiliate categories
#   read projects/battery_longform/review.md; edit script.json if needed, then:
& $py factory.py check battery_longform                   # re-run checks, storyboard, layout preflight
& $py factory.py resolve battery_longform F3 --reviewer "Your Name" --note "Checked against S2; wording accurate."
& $py factory.py approve battery_longform --reviewer "Your Name" --i-have-reviewed
& $py factory.py render battery_longform                  # Kokoro + Phase 2 renderer -> videos/p3_battery_longform.mp4
& $py factory.py status
```

### Project directory

Each project lives in `projects/<slug>/`:

| File | Contents |
| --- | --- |
| `topic.json` | Topic and duplicate check |
| `sources/S*.txt` | Fetched page text snapshots |
| `evidence.json` | Sources (tier, hash, fetch time) and claims (quote, verified status) |
| `script.json` | The script |
| `flags.json` | Check results |
| `resolutions.json` | Reviewer notes on resolved flags |
| `storyboard.json` | Renderer scenes, plus visuals the renderer can't produce |
| `review.md` | Human review packet |
| `metadata.json` | Titles, thumbnail headlines, description, chapters after render, real source URLs |
| `approval.json` | Reviewer name and SHA-256 hashes of the approved files |
| `render_report.json` | ffprobe summary and QC result |
| `logs/factory.log` | Step log |
| `logs/llm_calls.jsonl` | Every prompt and response |

### Safety and honesty rules (enforced in code)

**Topics**
- No search volume is ever estimated.
- With a YouTube API key, scores use public view, like, and comment counts, publish dates, and subscriber counts, labeled as proxies.
- Curated topics are labeled "not measured".
- Near-duplicates of existing videos or projects are refused unless you give `--allow-related` with a reason.

**Evidence**
- A source exists only if it was fetched. Its domain gets a tier (`data/source_policy.json`), and known content-farm URLs are blocked.
- A claim is `verified` only if its quote, at least 7 words, appears verbatim in the fetched text and the source is tier 1 or 2. Otherwise it's `needs_review` or `unsupported`.
- If a number in a claim isn't in its quote, the claim needs review.
- Conflicting exact values on the same subject are marked `disputed`.

**Script checks**
- A number in the narration that isn't in a cited claim → blocking flag.
- Unsafe instructions (`data/safety_rules.json`) → blocking flag.
- These raise review flags:
  - a missing required caution (e.g. ammeter in series without "do not crank")
  - an uncited technical statement
  - repetition
  - length outside 7–9 minutes, calculated from the measured Kokoro words per minute
  - an unsupported visual or footage request
- Text the renderer can't fit → blocking flag, caught by the layout preflight.

**Approval**
- Approval requires `--i-have-reviewed`, a reviewer name, and zero unresolved flags.
- Blocking flags can't be waived; the script must be edited.
- Approval stores file hashes. Any later edit makes it stale, and `render` refuses.
- Phase 3 renders as `p3_<slug>` and never writes `video_001` or `video_001_v2`.

### Visual types

| Kind | Types |
| --- | --- |
| Data-driven (any topic) | `bullet_list`, `comparison`, `checklist`, `flow`, `callout`, `safety_warning` |
| Animated battery diagrams (battery topics) | `overnight_failure`, `weak_battery`, `parasitic_draw`, `charging_system` |

Footage, photos, 3D, and maps aren't supported. Requests for them are flagged in the storyboard and replaced with an original diagram.

### Phase 3.1: accuracy-first script engine (paid writer, everything else local)

`factory.py script <slug>` now defaults to `--engine multipass`, which runs four paid passes and then free local checks:

1. **Evidence plan** (paid): uses verified claims only. Lists the claims for each section, safety warnings, uncertainties, must-include evidence, excluded claims, and missing evidence.
2. **Writer** (paid): every sentence is tagged `technical` or `nontechnical`, with its claim IDs and procedure context (`none` / `key_off` / `engine_running`). Claim IDs are never spoken.
3. **Adversarial technical review** (paid): a separate call that checks 12 categories (discharged vs. failed, key-off vs. engine-running, test order, invented numbers or times, and others). Every finding must quote the script sentence exactly.
4. **Revision** (paid): every finding is resolved as `fixed`, `removed`, or `missing_evidence`. "Fixed" sentences are verified to be gone.
5. **Deterministic QC** (local): blocks on
   - unmapped technical sentences
   - numbers not in the sentence's own evidence
   - unsupported safety rationale
   - mixed procedures
   - invented procedure steps
   - spoken IDs
   - meta-narration about "the evidence"
   - unsupported numbers or safety reasons in on-screen text

   It also raises review flags for omitted major causes and reported missing evidence. Reviewers can add `manual_flags.json` entries, which become gate flags.

On-screen headlines and visuals are designed by the local model (free) unless you pass `--design paid`.

Paid calls need both `--allow-paid` and `YTF_SCRIPT_PROVIDER` / `YTF_SCRIPT_MODEL` (in `.env`). The key comes only from the environment.

Two caps apply before **every** paid call, each assuming the worst case:
- `--run-cap` (USD for this command)
- `YTF_MAX_SPEND_USD` (lifetime ledger)

Prices come from `data/model_prices.json` (official standard-tier rates, retrieved 2026-10-05). Each call is logged to `logs/llm_spend.json` with model, input, cached, output, and reasoning tokens, the pre-call worst-case estimate, and the actual cost. Truncated paid outputs are not retried.

`--offline-draft` runs the same passes on local qwen. The result is labeled and blocked from approval.

```powershell
& $py factory.py claim-batch <slug> projects/<slug>/evidence_additions.json   # verbatim quotes, verified on import
& $py factory.py script <slug> --engine multipass --allow-paid --run-cap 1.50
& $py factory.py check <slug>
```

### Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v   # unit tests, no network/AI
.\.venv\Scripts\python.exe tests\integration_fixture.py       # end-to-end FIXTURE render (~4 min)
```

The fixture uses a human-authored script, labeled FIXTURE everywhere, and short excerpts of real sources in `tests/fixtures/sources/`. Its output is `videos/p3_fixture_battery_drain_demo.mp4`.

## Phase 4: automated topic discovery (YouTube Data API, no paid models)

```powershell
python factory.py discover-topics --dry-run     # quota estimate only, no API calls
python factory.py discover-topics               # uses cache; calls the API only for expired entries
python factory.py discover-topics --refresh     # ignores the cache (~2,250 units for the default 22 seeds)
python factory.py topic-quota                   # estimate vs actual units for the latest run, plus the last 24 h
python factory.py topic-report                  # prints data/topic_report.md (top 20)
python factory.py queue-topics --rank 2         # add ranked candidates to queue/topics.json (or --topic <id>)
python factory.py queue-topics --set-status <topic_id> <status> [--note ...]
python factory.py next-topic [--dry-run]        # best eligible topic -> projects/<slug>/ (status researching); stops there
```

- **Seeds** (`data/discovery_seeds.json`) decide what is searched. Topics come from clustering the result titles with the taxonomy in `scripts/youtube_factory/phase4/taxonomy.py`. Each title is assigned to its single most specific problem concept. OBD2 codes each get their own cluster, and specificity-1 buckets such as "Transmission Problems" are reported but never auto-selected.
- **Score (0-100)**: demand 30, recent 20, outlier 15, competition 15, evergreen 10, channel relevance 10, minus an overlap penalty (duplicate 40, related 8). Every component's inputs are stored in `data/topic_candidates.json`; the constants are in `phase4/analysis.py`. No search volume is estimated.
- **Catalog**: content titles, non-fixture projects, `youtube_publish.json` and in-production queue items. A topic with the same concept as existing work is not eligible unless you pass `--allow-duplicate "<reason>"`.
- **Quota/cache**: the API key goes only in the `X-Goog-Api-Key` header. It never appears in a URL, cache, log or message. Caches live in `data/youtube_cache/`: searches 168 h (`YTF_YT_SEARCH_CACHE_HOURS`), video/channel details 48 h (`YTF_YT_DETAILS_CACHE_HOURS`). A run estimated above `YTF_DISCOVERY_MAX_QUOTA` (3000) is refused unless you pass `--allow-expensive`. On `quotaExceeded` the run stops calling the API, uses cached data, and is marked partial in `data/discovery_runs.json`.
- The legacy Phase 3 `topics` command now writes `data/topic_candidates_legacy.json`.

## Phase 5: automated authoritative source discovery

```powershell
python factory.py find-sources code_p0420 --allow-paid --run-cap 0.30   # first run: paid web search (gpt-5.6-luna), then fetch + verify
python factory.py find-sources code_p0420                               # rerun from the 30-day cache: $0, no --allow-paid needed
python factory.py find-sources code_p0420 --refresh --allow-paid --run-cap 0.30   # re-plan around open gaps and pay for new searches (warns)
python factory.py find-sources code_p0420 --reextract S4 S11            # re-run free local extraction for specific sources
```

- **Pipeline:** OpenAI Responses API `web_search` (with `filters.allowed_domains` for trusted-domain tasks, `max_tool_calls` and `include=web_search_call.action.sources`). The model plans its own queries and triages URLs, and that is all it does. Next, the deterministic tier classifier assigns A–D, and Tier D is never fetched. The existing research fetcher then fetches the pages (HTML, plus PDF text via pypdf). Local qwen proposes claims, and the existing `add_claim` exact-quote verifier decides their status. Finally the evidence pack and reports are written. The run stops before script generation.
- **Stricter-only Phase 5 rules:**
  - A claim whose quote does not contain its key terms, or whose negation is reversed, moves to human review.
  - Claims from manufacturer bulletins, OEM documents or model-specific manuals, and claims containing specific values or vehicles, are marked `vehicle_specific`.
  - Contradictions between sources are marked `disputed`/conflicting and kept for a human.
  - Superseded or duplicate documents are not used.
- **Policies:** `data/research_policies/default.json` holds the generic layer: tiers, question templates for code, symptom and component topics, selection rules and search settings. `data/research_policies/<discovery_topic_id>.json` is the topic layer (for example, the P0420 questions). `projects/<slug>/research_policy.json` is an optional project override.
- **Cost:** each request is checked before sending against the run cap and `YTF_MAX_SPEND_USD`, and recorded in `logs/llm_spend.json` with tokens, search calls and cost. Rates are in `data/model_prices.json` (web search $0.01/call). The key is only ever sent in the Authorization header.
- **Outputs in `projects/<slug>/`:** `source_discovery.json`, `sources.json`, `claims.json` (verified / unverified / conflicting / vehicle_specific / needs_human_review), `research_report.md`, `research_gaps.md`, `evidence.json` (the existing format), `claim_annotations.json`, `source_policy_layer.json`.

### Phase 5.1: evidence gap closure

```powershell
python factory.py close-gaps code_p0420 --allow-paid --run-cap 0.25   # reprocess fetched sources first, then search only remaining gaps
python factory.py close-gaps code_p0420                               # rerun from cache: $0 (saved search plan + cached extraction)
python factory.py close-gaps code_p0420 --no-search                   # only reprocess already-fetched sources
python factory.py close-gaps code_p0420 --refresh --allow-paid --run-cap <USD>   # re-plan searches for the gaps that remain now
```

- **Order:**
  1. PDF alternates (free). Same path on sibling hosts already fetched; no OCR.
  2. Grounded paid extraction with gpt-5.6-luna on already-fetched text. Tier A .gov sources go first.
  3. Gap-focused windows around the topic code (`focus_terms`).
  4. Targeted web search for categories still below adequate, with `gap_search_hints` and the queries already tried.
  5. Grounded extraction on the new sources.
  6. Local conflict check, then reports.
  
  gpt-5.6-sol is refused.
- **Stricter-only claim rules**, re-derived every run:
  - The exact quote must be in the fetched text (phase3).
  - The claim must share at least 50% of its content terms with the quote and add at most 2 terms or 20% the quote lacks.
  - It may add no topic subject term (policy `keywords`) and no trouble code the quote lacks, and its polarity must match.
  - Manufacturer documents are vehicle-specific: OEM domains, the `static.nhtsa.gov` archive, and Tier A documents naming a make.
  - The only exception to a model's vehicle-specific tag: a generic SAE P0-code definition line from a general source (recorded on the claim).
  - A model-flagged conflict is kept only with a contradiction signal. Dismissed candidates are listed in the report.
- **Coverage gate:** `coverage_matrix.json/.md` (categories in the topic policy). A category supported only by Tier C can't be strong. Critical categories must be at least adequate with no conflicts; weak optional points are omitted from the script, and missing ones are never used.

## Phase 7: domain-agnostic factory

```powershell
python factory.py profiles                                   # domain profiles + visual themes
python factory.py classify "Why does Wi-Fi slow down at night?"   # free, local
python factory.py new-idea "Why does Wi-Fi slow down at night?"   # project + research plan, stops before paid work
python factory.py make "Why does Wi-Fi slow down at night?"       # same, through the pipeline
python factory.py make "Why does Wi-Fi slow down at night?" --allow-paid --budget 1.50   # research -> coverage gate -> script -> checks, stops at approval
python factory.py resume why_does_wi_fi_slow_down_at_night [--allow-paid --budget 1.50]  # continue from the next incomplete (or failed) stage
python factory.py add-idea "Why planes leave white trails";  python factory.py ideas;  python factory.py next-idea
python factory.py publish <slug> [--confirm]                 # existing uploader, per-project config; dry run without --confirm
```

- **Profiles:** `profiles/*.json` (automotive, technology, science, history, home_repair, personal_finance, general_education) define:
  - source tiers A-D and trusted search domains;
  - preferred and disallowed source types;
  - claim strictness and safety requirements;
  - `specific_context` (vehicle-specific is the automotive case);
  - the script persona, reviewer and tone;
  - preferred visuals and prohibited generalizations;
  - extra research questions and the disclaimer.
  
  The automotive profile points at the original research policy and prompts, and a frozen-baseline test proves the automotive behavior is byte-identical.
- **Classification:** weighted keywords and patterns per profile, plus the Phase 4 automotive taxonomy, all local and free. A low score or confidence falls back to `general_education`.
- **Questions and coverage:** 8 generic questions (what it is, why it happens, misconceptions, evidence, exceptions, what varies by context, official guidance, what not to conclude), plus the profile's own. `coverage_matrix.json` rows have question / importance / coverage / best_claim_ids / source_quality / remaining_risk. Critical questions must be adequate, and claim counts are never used.
- **State machine (`status.json` → `pipeline`):**
  - idea → classified → researching → evidence_ready → scripted → review → [approve] → approved → rendering → rendered → qc_passed → ready_to_upload → [publish] → uploaded, with `failed` resuming at the failed stage.
  - Projects created before Phase 7 are reported read-only.
- **Budgets:** `projects/<slug>/budget.json` holds the total, research (default 40%) and script (60%) amounts. Each paid stage gets min(stage left, total left); the per-request and lifetime caps still apply. Budgets are never raised automatically.
- **Visuals:** new scene types in `scenes_domain.py`:
  - timeline, quote_card, statistic_card, icon_grid, simple_chart, fullscreen_headline, hierarchy, labeled_diagram, map_callout, concept_illustration;
  - image_placeholder, which blocks rendering until replaced;
  - aliases process_flow, cause_effect, sequence and before_after.
  
  Idea projects get deterministic auto-cards (`core/cards.py`) built from verbatim narration clauses. On-screen checks cover every visual field, including bare numbers and dates.
- **Themes:** `themes/*.json` (automotive_dark = the original palette, dark_tech, clean_documentary). The precedence is the project's theme, then the profile default, then automotive_dark. Themes are applied at render time.
- **Approval:** script approval is mandatory before rendering. After rendering and QC, `ready_for_review/` collects the video, thumbnail, narration, research report, metadata and QC report. `publish` uses the unchanged `publish_youtube.py`, private by default.

## Phase 8: domain render validation and branding

```powershell
.\.venv\Scripts\python.exe factory.py validate-profiles      # schema, source policy, theme, branding, metadata, visual types
.\.venv\Scripts\python.exe factory.py smoke-domains          # render the 5 NON-PUBLISHABLE fixtures (free; Kokoro + FFmpeg)
.\.venv\Scripts\python.exe factory.py smoke-domains --domain science
```

- **Branding** (`profiles/*.json` → `branding`): `channel_name`, `brand_label` (top-bar label), `visual_theme`,
  `thumbnail_style`, `default_metadata_style`, `production_ready`. Automotive stays *Before You Replace It* /
  `BEFORE YOU REPLACE IT` / `automotive_dark`; the other profiles carry TEST brands (TECH EXPLAINED, SCIENCE EXPLAINED,
  HISTORY EXPLAINED, MONEY EXPLAINED, HOME REPAIR EXPLAINED, EXPLAINED) until real channels exist.
- **Thumbnails**: non-automotive projects use `thumbnail_generic.py` (7 styles: subject_headline, split_comparison,
  concept_diagram, icon_focal, timeline_focal, statistic_focal, question_answer). Max 2 text ideas, 2–5 word headline,
  no footer, 1280x720, safe-area/overlap/contrast/size checks. Automotive keeps `thumbnail_v2.py` unchanged.
- **Metadata**: non-automotive projects use `core/metadata_generic.py` (deterministic: titles from the idea, description
  quotes the narration, chapters, tags from idea/narration words, sources, disclaimer, synthetic-voice disclosure,
  category from the profile). Automotive keeps the Phase 3 metadata generator.
- **On-screen subheads**: non-automotive projects use neutral section subheads (`GENERIC_SUBHEAD`, e.g. "The question");
  automotive keeps "Before you replace anything" etc.
- **Placeholders**: a production render refuses any `image_placeholder` scene; only fixture renders may show the
  amber "TEST PLACEHOLDER - NOT FOR PUBLICATION" card.
- **Extended QC** (`core/visual_qc.py`, on top of the render QC): placeholders, missing captions, layout diversity
  (no layout above 50% of scenes; review warning), automotive art/thumbnail/phrase leaks, wrong-profile brand names.
- **Fixtures** (`fixtures/domain_render/`, see its README): technology, science, history, personal_finance and
  general_education, with synthetic narration and TEST ONLY evidence. Outputs go only to `fixtures/domain_render/output/`,
  each with a `ready_for_review/` package containing `NON-PUBLISHABLE_TEST_FIXTURE.txt`. Fixtures are never projects,
  never in the queue or duplicate detection, and `factory.py publish` refuses anything marked as a fixture.

## Phase 8.1: generic production hardening

```powershell
.\.venv\Scripts\python.exe factory.py profile-status              # which profiles can make videos / publish
.\.venv\Scripts\python.exe factory.py profile-status technology   # exactly what blocks publishing
.\.venv\Scripts\python.exe factory.py preflight-idea "Why does Wi-Fi get slower at night?"   # free dry run, no project
```

- **Publishing per profile** (`profiles/<id>.json` -> `publishing`): `production_ready`, `youtube_channel_id`,
  `youtube_channel_title`, `youtube_category_id`, `youtube_credentials_profile`, `publish_default_privacy`.
  Credential sets live in `data/publishing/credentials_profiles.json` (paths + the channel each token was authorized for;
  the factory never reads secrets). `factory.py publish` refuses, before anything is written or uploaded and regardless of
  `--confirm`, when the project is a fixture, its domain does not match the profile, the profile is not production-ready,
  the channel/credentials are missing, or the credentials are authorized for a different channel. The per-project config
  always carries the profile's channel, and the unchanged uploader re-verifies the live channel before uploading.
  Automotive keeps the exact previous config and command line; `youtube_publish.json` is never modified.
  To enable a new channel: authorize it with `publish_youtube.py --auth-only --token secrets/<name>_token.json`, add a
  credentials entry with the printed channel id, then set the profile's `publishing` block and `production_ready: true`.
- **Non-production profiles still make videos**: `make`/`resume` run through research, script, review, approval, render,
  QC and `ready_for_review/`; the run ends with "VIDEO READY ... publishing BLOCKED: <reasons>".
- **Safety-consequence check**: whole-token matching (`data/policies/safety_consequences.json` + profile
  `safety.consequence_terms`). "The Short Answer", "firewall", "misfire", "damage-control" no longer count; "fire risk",
  "risk of injury", "can damage", "shock hazard", "a dead short" still do. Automotive adds surge/blow/corrosion/hydrogen/fry.
- **Factual-term detection**: profile `fact_terms` (terms + regex patterns). Automotive keeps the original vocabulary and
  substring matching; other domains have their own (bandwidth/GHz, wavelengths, dates/BC/AD, APR/percentages, PSI/AWG).
  The rule is unchanged: factual viewer-facing claims need evidence.
- **Narration per profile** (`profiles/<id>.json` -> `narration`: voice, speed, sentence/section pauses, loudness;
  engine paths in `data/narration/default.json`). Generic renders no longer read `content/video_001_v2.json`; automotive
  produces the identical tts block.
- **Theme tokens**: every surface color is a palette entry (PANEL, PANEL_ALT, NODE_FILL, ICON_*, SUBHEAD_INK, HERO_EDGE ...)
  and each theme maps semantic tokens (background, panel, panel_alt, text_primary, text_secondary, accent,
  accent_secondary, warning, positive, line, muted). The automotive palette renders pixel-identical frames.

## Phase 8.2: generic research hardening

- **Source relevance (non-automotive)**: `phase5/relevance.py` scores each fetched source from topic concepts (the idea's terms
  expanded through the profile's `relevance.concept_groups`), title/URL/headings, body text, domain vocabulary, research-question
  terms, tier and source type. No raw-word repetition and no "diagnostic/testing" language required. Every source gets a recorded
  decision (extracted / skipped as not relevant / duplicate / failed to fetch; domain-cap rejections are listed with candidates).
  Automotive and legacy projects keep the original keyword + diagnostic assessment.
- **specific_context** replaces vehicle_specific for non-automotive profiles: a claim is held only when its claim, quote or source is
  restricted (product, version, model, platform, study, country, year, population, or the profile's own patterns), with the reason
  recorded. Naming a device, frequency band or technology is not a restriction, and the extraction model's tag alone never holds a claim.
  Reports say "context-specific"; automotive keeps "vehicle-specific".
- **Research questions** are phrased deterministically from the idea ("What is happening when Wi-Fi gets slower at night?").
- **Local extractor (Ollama) unavailable**: one warning, probed once per run, never fatal; with `--allow-paid` eligible sources go to the
  existing paid grounded extraction (close-gaps) within the research budget.
- **TLS**: certificate failures are not retried and never bypassed; the source is recorded as failed and other sources compete normally.
- The coverage bar is unchanged (what_is_it stays critical; weak stays weak).

## Phase 9: idea queue and autopilot

The queue lives in `queue/ideas.json`. Autopilot runs **one step per call** and works on only one project at a time.

```
factory.py add-idea "<idea>" --priority high|normal|low
factory.py ideas | pause-idea <id|slug> | resume-idea <id|slug> | remove-idea <id>
factory.py autopilot --dry-run                                   # shows the next step; runs and writes nothing
.\run_autopilot.ps1 --allow-paid --budget-per-project 1.50       # always uses .venv\Scripts\python.exe
factory.py autopilot-status | dashboard
factory.py accept-render <slug> --reviewer "<name>"              # records your video acceptance; does NOT publish
factory.py reconcile-projects [--apply]                          # read-only unless you pass --apply
```

How a project moves through autopilot:

1. `queued` → `running` (research and script) → `waiting_for_script_review`. Autopilot **stops** here.
2. You run `factory.py approve`. Autopilot then resumes that same project: render, then QC → `waiting_for_video_review`. It **stops** again.
3. You run `accept-render` → `completed`. Only then does the next autopilot call start the next idea.
4. Ideas are picked by priority (high, normal, low), and oldest first within a priority.

Safety rules:

- A `failed` or `blocked` item (for example, budget exhausted) stops autopilot. It never skips ahead to another idea.
- After you fix the cause, run `resume-idea`. The failure stays in the project history.
- `--budget-per-project` applies only to new projects. Existing budgets are never raised.
- The lock file `queue/autopilot.lock` blocks a second run. A lock is stale, and is replaced and logged, when:
  - its process is dead,
  - it is older than 6 hours, or
  - it is unreadable.
- Events are logged to `queue/autopilot_log.jsonl`.
- Autopilot never approves scripts, never accepts videos and never publishes. Publishing stays manual: `factory.py publish`.

## Phase 10: visual media engine (licensed images/clips, AI fallback, motion)

Visual planning happens after the script is approved, and it only affects rendering. Approved scripts, evidence and storyboards are
never modified. A project without `projects/<slug>/visuals/selection_report.json` renders exactly as before, and the text renderer
remains the fallback.

```
factory.py visual-plan <slug> [--show]        # visuals/visual_plan.json: purpose, subjects, 2-5 queries, AI prompt, must_not_show (local, $0)
factory.py gather-assets <slug> [--local] [--web] [--images] [--videos] [--allow-ai --budget X] [--preview]
factory.py visual-status <slug>               # media coverage, rights counts, AI spend
```

- Providers:
  - local library: `assets/library/**` with `.json` sidecars;
  - Wikimedia Commons: per-file license metadata;
  - a stock adapter: needs `PEXELS_API_KEY` **and** the owner's declaration of the provider's terms in `data/visual_policy.json`;
  - AI images: disabled by default, need a model and cost per image configured, `--allow-ai` and `--budget`.
- An unavailable provider is reported and skipped.
- Rights statuses:
  - `approved`, or `needs_attribution`, which also writes `visuals/ATTRIBUTION.txt`, can be selected automatically;
  - `human_review` (unknown, share-alike, restricted or contradictory rights) and `rejected` (non-commercial, no-derivatives,
    all rights reserved) are never used.
- Selection rejects tiny media, watermark/logo/screenshot signals, terms the scene must not show, near-duplicates in adjacent scenes
  (perceptual hash) and over-reused assets.
- Every selected asset records its provider, source page, license, creator and sha256.
- At render time, media is attached only if the selection was made for the current storyboard. Rights or provenance errors block
  the render; coverage (target ≥65% non-text, ≤35% text, ≤2 consecutive text scenes) produces warnings.
- Media scenes use the slim "focus" title strip, captions and a full-width image with subtle deterministic motion (or a real-speed,
  muted clip).

Phase 10.2 changes Pixabay to the primary web provider:
- **Key:** set `PIXABAY_API_KEY` (environment or `.env`). It is never logged, cached or saved.
- **Commands:**
  - `gather-assets <slug> --pixabay [--dry-run]`;
  - `--web` runs every configured web provider (Pixabay, then Wikimedia as a secondary source).
- **Request handling:**
  - Pixabay responses are cached for 24 hours;
  - requests are paced by the rate-limit headers (about 100 per minute);
  - HTTP 429 puts Pixabay into a cooldown instead of failing the run;
  - videos use a variant near 1080p (never 4K) and are muted in production.
- **Rights and review:** every Pixabay asset is recorded with the dated license snapshot in `data/visual_policy.json`, but still starts
  as pending human visual review. Brand, logo and endorsement risks are flagged, and neutral images rank higher.
- **Pexels** is optional and disabled (new API keys are paused).

## Backups

- `backups/phase7_pre_20261009_193510/`: all code (`scripts/`), `factory.py`, `README.md`, `queue/`, `tests/`, `data/research_policies/` before Phase 7.

- `backups/phase51_pre_20261007_200640/`: phase5 code, research policies, `factory.py`, `README.md`, `phase3/evidence.py` and the `code_p0420` project before Phase 5.1.
- `backups/phase5_pre_20261006_203114/`: files changed by Phase 5, plus the `code_p0420`, `engine_cranks_but_won_t_start` and `queue/topics.json` state before it.
- `backups/phase4_pre_20261005_225842/`: `factory.py`, `phase3/config.py`, `README.md` and the old curated `data/topic_candidates.json` as they were before Phase 4.
- `backups/phase1_2026-10-04/`: Phase 1 code, content, and outputs as they were before the Phase 2 upgrade.
- `backups/phase2_2026-10-04/`: Phase 2 code, content, and outputs as they were before Phase 3, with `SHA256SUMS.txt` for the original videos and thumbnails.

## Troubleshooting

- `Kokoro model file missing`: run `scripts\download_kokoro_models.py`. Until then, the pipeline falls back to SAPI and says so in its output.
- Layout QC failure: the message names the scene, the text, and the rectangle. Shorten the text or adjust the scene layout.
- Encoding failure: see `videos/.build/<id>/ffmpeg_encode.log`.
- If an unmarked build directory blocks the legacy pipeline, move it aside; the pipeline will not delete directories it did not create.
