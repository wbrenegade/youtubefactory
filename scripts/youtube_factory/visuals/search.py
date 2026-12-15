"""gather-assets orchestration (sections 8-15, 19-24): search -> rights -> download (pre-screened only) -> score -> select -> fallback.

Defaults never spend money: web search uses free provider APIs, AI images need --allow-ai, a --budget, and an enabled + configured
provider. A provider that is unavailable (no key, disabled, network error) is reported and skipped; the run continues.
Responses are cached in visuals/cache/ so reruns make no new requests.

YouTube clips are opt-in (YTF_YOUTUBE_CLIPS=1). They carry their own per-provider score floor (curation.min_select_score_providers)
because a clip's title rarely repeats the whole subject.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from . import licensing, motion
from .ai_fallback import AIGenerationRefused, AIImageProvider
from .downloader import fetch
from .manifest import write_manifest
from .models import AUTO_RIGHTS, Candidate, load_policy, now, read_json, visuals_dir, write_json
from .planner import write_plan
from .providers import ProviderUnavailable, providers_for
from .selector import relevance, score
from .visual_qc import compute

PRESCREEN_PER_SCENE = 8   # downloaded and fully scored per scene: the best is the pick, the next good ones become extra shots (shots.py)
PRESCREEN_ANY_MEDIA = 3   # beyond the first 3, only stills are downloaded (stock clips are large)


class CallCapReached(RuntimeError):
    pass


def cache_path(provider_name: str, media: str, query: str, limit: int, cache_dir: Path) -> Path:
    """Cache key = provider|media|query|limit (never an API key)."""
    key = hashlib.sha256(f"{provider_name}|{media}|{query}|{limit}".encode()).hexdigest()[:24]
    return cache_dir / f"{provider_name}_{media}_{key}.json"


def _limit(policy: dict[str, Any], name: str) -> int:
    cfg = policy["providers"].get(name, {})
    return int(cfg.get("results_per_query") or cfg.get("per_page") or 10)


def _fresh(path: Path, provider: Any) -> bool:
    from .pixabay import cache_age_ok

    return cache_age_ok(path, (getattr(provider, "cfg", {}) or {}).get("cache_max_age_hours"))


RATE_LIMIT_STRIKES = 3        # a provider is dropped for the run only after this many rate limits
RATE_LIMIT_REST_SCENES = 3    # scenes a rate-limited provider sits out before it is tried again


def _cached_search(provider: Any, media: str, query: str, cache_dir: Path, limit: int, offline: bool = False) -> list[Candidate]:
    path = cache_path(provider.name, media, query, limit, cache_dir)
    if path.exists() and (offline or _fresh(path, provider)):
        out = [Candidate.from_json(d) for d in json.loads(path.read_text(encoding="utf-8"))]
        for c in out:  # Pixabay video pages are /videos/id-<n>/: older cache entries carry the meaningless title "id"
            if c.title.strip().lower() in ("", "id") and c.tags:
                c.title = ", ".join(c.tags[:6])
        return out
    if offline:
        return []
    cfg = getattr(provider, "cfg", {}) or {}
    calls = getattr(provider, "_calls", 0)
    if cfg.get("max_api_calls_per_run") and calls >= int(cfg["max_api_calls_per_run"]):
        raise CallCapReached(f"max_api_calls_per_run ({cfg['max_api_calls_per_run']}) reached")
    wait = float(cfg.get("min_interval_seconds") or 0.0) - (time.monotonic() - getattr(provider, "_last", 0.0))
    if wait > 0:
        time.sleep(wait)  # politeness pacing between live API calls (cached reruns never wait)
    provider._last = time.monotonic()
    provider._calls = calls + 1
    res = provider.search_videos(query, limit) if media == "video" else provider.search_images(query, limit)
    write_json(path, [c.to_json() for c in res])
    return res


VERIFY_TRIES = 3   # candidates looked at per scene before the scene falls back to AI/text


def gather(settings: Any, project: Any, *, images: bool = True, videos: bool = True, web: bool = False, local: bool = True, allow_ai: bool = False,
           budget: float = 0.0, transport: Callable[..., Any] | None = None, ai_transport: Callable[..., Any] | None = None,
           progress: Callable[[str], None] = print, offline: bool = False, pixabay: bool = False, cache_only: bool = False,
           verify: Callable[[dict[str, Any], Candidate, dict[str, Any]], dict[str, Any]] | None = None) -> dict[str, Any]:
    """offline=True: re-select from cached search results and already-downloaded files only (no network).
    verify (2026-11-17, visuals/vision_check.py): looks at each would-be pick, best score first, up to VERIFY_TRIES per scene. A "no"
    (ok False) moves on to the next candidate; when the check cannot run (ok None) the pick stands, exactly as without it."""
    from .visual_review import load as load_review
    from .visual_review import rejected_keys, status_for

    root = settings.root
    policy = load_policy(root)
    vdir = visuals_dir(project)
    plan = read_json(vdir / "visual_plan.json")
    sb_sha = hashlib.sha256(project.path("storyboard.json").read_bytes()).hexdigest() if project.path("storyboard.json").exists() else None
    if plan is None or plan.get("storyboard_sha256") != sb_sha:
        progress("visual plan missing or stale (storyboard changed): rebuilding it")
        plan = write_plan(root, project)
    provs = providers_for(root, policy, web=web, local=local, pixabay=pixabay, transport=transport)
    status = []
    live = []
    for p in provs:
        ok, why = p.available()
        if not ok and (offline or cache_only) and p.name != "local" and ("API key" in why or "cooldown" in why):
            status.append({"name": p.name, "available": False, "why": f"{why}; cached results only"})
            live.append(p)  # cached results can still be re-ranked; CDN downloads need no API key; no API request is made
            progress(f"provider {p.name}: {why}; using cached results only")
            continue
        status.append({"name": p.name, "available": ok, "why": why})
        (live.append(p) if ok else progress(f"provider {p.name} unavailable: {why}"))
    ai = AIImageProvider(policy["providers"].get("ai_image", {}), settings=settings, transport=ai_transport)
    ai_ok, ai_why = ai.available()
    if ai_ok:  # Phase 10.4: paid AI stills come only from the selective plan (generate-ai-visuals), tracked as visual_ai
        ai_ok, ai_why = False, "automatic gather fallback disabled by design (manual planned generation: factory.py generate-ai-visuals)"
    if allow_ai and not ai_ok:
        progress(f"AI fallback unavailable: {ai_why}")
    status.append({"name": "ai_image", "available": bool(ai_ok and allow_ai and budget > 0), "why": ai_why if not ai_ok else ("" if allow_ai and budget > 0 else "not requested (--allow-ai --budget X)")})
    q = policy["quality"]
    max_bytes = int(q["max_download_mb"] * 1e6)
    moves = motion.plan_motion(plan["scenes"])
    rejected = rejected_keys(project)
    review = load_review(project)
    used: dict[str, int] = {}
    recent: list[dict[str, str]] = []
    history: list[dict[str, Any]] = []
    search_offline = offline or cache_only  # cache_only: searches from cache, downloads (CDN, no API key) still allowed
    refine = bool((policy.get("curation") or {}).get("refined_search", True))
    hq = float((policy.get("curation") or {}).get("high_quality_score", 0.7))
    cur_cfg = policy.get("curation") or {}
    min_sel = float(cur_cfg.get("min_select_score", 0.0))
    prior = read_json(vdir / "selection_report.json") or {}
    prior_queries = {x["scene_id"]: list(x.get("queries") or []) + ([x["refined_query"]] if x.get("refined_query") and "(" not in x["refined_query"] else [])
                     for x in prior.get("scenes", [])}
    # the whole video's subject: a show car, a race car or a brand is the subject of a video about supercars, not a mismatch
    video_text = " ".join([str((project.read("topic.json") or {}).get("title") or ""), *(str(x.get("narration") or "") for x in plan["scenes"])])
    for s in plan["scenes"]:
        s["_top_tags"] = int((policy.get("curation") or {}).get("top_tags_for_relevance", 4))
        s["_video_text"] = video_text

    def evaluate(cset: dict[str, Candidate], s: dict[str, Any], sid: str) -> tuple[list[dict[str, Any]], Any]:
        rows = []
        for key, c in cset.items():
            r = licensing.classify(c, policy)
            pre = score(c, r, None, s, policy=policy, trust=_trust(c, policy), used=used, prev_hashes=[], history=history)
            rows.append((pre["score"], key, c, r, pre))
        rows.sort(key=lambda x: (-x[0], x[1]))
        details, passing = [], []
        for rank, (_pre_score, key, c, r, pre) in enumerate(rows):  # candidate #1, then #2, then #3 ...
            entry = {"key": key, "provider": c.provider, "title": c.title, "media_type": c.media_type, "source_page_url": c.source_page_url,
                     "license_name": c.license_name, "creator": c.creator, "rights": r, "query": c.query, "prescore": pre}
            if not pre["rejected"] and rank < PRESCREEN_PER_SCENE and (rank < PRESCREEN_ANY_MEDIA or c.media_type == "image"):
                prov = next((p for p in provs if p.name == c.provider), None)
                try:
                    from .downloader import safe_name

                    if offline and not (vdir / "candidates" / sid / safe_name(c)).exists():
                        raise FileNotFoundError("offline: not downloaded yet")
                    info = fetch(prov, c, vdir / "candidates" / sid, max_bytes)
                    final = score(c, r, info, s, policy=policy, trust=_trust(c, policy), used=used, prev_hashes=recent[-2:], history=history)
                    entry.update(download=info, final=final, asset=c.to_json())
                    floor = float((cur_cfg.get("min_select_score_providers") or {}).get(c.provider, min_sel))
                    if set(final.get("flags", [])) & set(cur_cfg.get("flagged_min_score_flags", [])):
                        floor = max(floor, float(cur_cfg.get("flagged_min_score", min_sel)))
                    if not final["rejected"] and final["score"] < floor:
                        final["notes"].append(f"score {final['score']} below the selection floor {floor} (quality over coverage"
                                              + ("; flagged assets must be otherwise excellent)" if floor > min_sel else ")"))
                    if not final["rejected"] and final["score"] >= floor:
                        passing.append((final["score"], rank, c, r, info, final, entry))
                except Exception as exc:  # noqa: BLE001 - one bad download never stops the run
                    entry["download_error"] = str(exc)[:200]
            details.append(entry)
        best = None
        for tries, (sc, _rank, c, r, info, final, entry) in enumerate(sorted(passing, key=lambda x: (-x[0], x[1]))):
            if verify is None or tries >= VERIFY_TRIES:
                best = best or (sc, c, r, info, final)
                break
            try:
                v = verify(s, c, info)
            except Exception as exc:  # noqa: BLE001 - a broken check never blocks a pick
                v = {"ok": None, "reason": f"check failed: {exc}"[:200]}
            entry["vision"] = v
            if v.get("ok") is False:
                final["notes"].append(f"vision check: {v.get('reason') or 'does not show the subject'}")
                continue
            best = (sc, c, r, info, final)
            break
        return details, best
    ai_images, ai_cost = 0, 0.0
    errors: list[str] = []
    out_scenes = []
    strikes: dict[str, int] = {}
    resting: dict[str, int] = {}   # provider -> scene number from which it is used again
    for scene_no, s in enumerate(plan["scenes"]):
        sid = s["scene_id"]
        cands: dict[str, Candidate] = {}
        want_video = videos and "video" in s["preferred_media"][:3]
        medias = (["video"] if want_video else []) + (["image"] if images else [])
        refined_query = None
        if not (s["allow_text_only"] and s["preferred_media"][0] in ("motion_graphic", "text_fallback")):
            queries = s["search_queries"][: int(policy.get("search", {}).get("queries_per_scene", 3))]
            if search_offline:  # re-rank what was already searched for this scene too (queries can change when the plan is rebuilt)
                queries = list(dict.fromkeys(queries + prior_queries.get(s["scene_id"], [])))
            for p in list(live):  # priority order: local -> youtube -> pixabay -> wikimedia (secondary) -> stock
                if resting.get(p.name, -1) > scene_no or (p.name in resting and not p.available()[0]):
                    continue   # rate limited: sit out a few scenes, and wait out the provider's own cooldown (Pixabay: 120 s)
                if p.name == "wikimedia" and not _wikimedia_needed(cands, s, policy, rejected):
                    continue
                failed = False  # video first (Pixabay video is preferred)
                for query in queries:
                    for media in medias:
                        try:
                            for c in _cached_search(p, media, query, vdir / "cache", _limit(policy, p.name), search_offline):
                                cands.setdefault(f"{c.provider}:{c.provider_asset_id}", c)
                        except Exception as exc:  # noqa: BLE001 - any provider failure (HTTP 429, cooldown, TLS, parse...) skips that provider, never the run
                            why = "rate limited (HTTP 429)" if "429" in str(exc) or "cooldown" in str(exc).lower() else str(exc)[:160]
                            strikes[p.name] = strikes.get(p.name, 0) + 1
                            if why.startswith("rate limited") and strikes[p.name] < RATE_LIMIT_STRIKES:
                                # a rate limit is temporary: rest this provider for a few scenes instead of losing it for the whole video
                                resting[p.name] = scene_no + RATE_LIMIT_REST_SCENES
                                msg = f"provider {p.name} rate limited; resting it for {RATE_LIMIT_REST_SCENES} scenes (strike {strikes[p.name]})"
                            else:
                                msg = f"provider {p.name} failed ({why}); skipped for the rest of this run"
                                live.remove(p)
                                next(x for x in status if x["name"] == p.name).update(available=False, why=why)
                            progress(msg)
                            errors.append(msg)
                            failed = True
                            break
                    if failed:
                        break
        for key in [k for k in cands if k in rejected]:  # rejected by a human reviewer: never selected again
            cands.pop(key)
        details, best = evaluate(cands, s, sid)
        searchable = not (s["allow_text_only"] and s["preferred_media"][0] in ("motion_graphic", "text_fallback"))
        goal_q = s.get("visual_goal_query") or ""
        if not best and refine and searchable and goal_q and goal_q not in s["search_queries"]:
            pix = next((p for p in live if p.name == "pixabay" and resting.get(p.name, -1) <= scene_no
                        and not (p.name in resting and not p.available()[0])), None)
            if pix is not None:  # ONE more precise search from the scene's visual goal (cached; never a broader generic query)
                refined_query = goal_q
                extra: dict[str, Candidate] = {}
                for media in medias:
                    try:
                        for c in _cached_search(pix, media, goal_q, vdir / "cache", _limit(policy, "pixabay"), search_offline):
                            extra.setdefault(f"{c.provider}:{c.provider_asset_id}", c)
                    except Exception as exc:  # noqa: BLE001
                        why = "rate limited (HTTP 429)" if "429" in str(exc) or "cooldown" in str(exc).lower() else str(exc)[:160]
                        strikes["pixabay"] = strikes.get("pixabay", 0) + 1
                        if why.startswith("rate limited") and strikes["pixabay"] < RATE_LIMIT_STRIKES:
                            resting["pixabay"] = scene_no + RATE_LIMIT_REST_SCENES
                            msg = f"provider pixabay rate limited; resting it for {RATE_LIMIT_REST_SCENES} scenes (strike {strikes['pixabay']})"
                        else:
                            msg = f"provider pixabay failed ({why}); skipped for the rest of this run"
                            live.remove(pix)
                            next(x for x in status if x["name"] == "pixabay").update(available=False, why=why)
                        progress(msg)
                        errors.append(msg)
                        break
                extra = {k: v for k, v in extra.items() if k not in cands and k not in rejected}
                if extra:
                    d2, best = evaluate(extra, s, sid)
                    details += d2
                if search_offline and not extra:
                    refined_query = f"{goal_q} (needs a live Pixabay search: not in cache)"
        selected = None
        fallback = None
        if best:
            _, c, r, info, final = best
            dest = vdir / "selected" / sid / Path(info["path"]).name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(info["path"], dest)
            selected = _selected_record(c, r, info, final, dest, moves[sid], s)
            selected["visual_review"] = status_for(selected, review, policy)
            used[f"{c.provider}:{c.provider_asset_id}"] = used.get(f"{c.provider}:{c.provider_asset_id}", 0) + 1
            if info.get("phash"):
                recent.append(info["phash"])
            selected["high_quality"] = bool(final["score"] >= hq)
            history.append({"scene_id": sid, "phash": info.get("phash"), "tags": c.tags, "creator": c.creator, "subjects": s.get("subjects", [])[:1]})
        else:
            existing = s["existing_visual"]["media_class"]
            if existing == "diagram":  # priority: evidence-safe diagram -> AI (only if enabled) -> motion graphic -> text
                fallback = f"existing diagram ({s['existing_visual']['type']})"
            elif allow_ai and ai_ok and budget > 0 and not s["allow_text_only"]:
                try:
                    c = ai.generate_image(s["ai_prompt"], project=project, scene_id=sid, dest=vdir / "generated" / sid / f"{sid}.png",
                                          used_images=ai_images, used_cost=ai_cost, run_budget=budget)
                    ai_images += 1
                    ai_cost += float(c.raw_metadata.get("cost_usd") or 0)
                    r = licensing.classify(c, policy)
                    info = fetch(_LocalCopy(), c, vdir / "generated" / sid, max_bytes)
                    final = score(c, r, info, s, policy=policy, trust=_trust(c, policy), used=used, prev_hashes=recent[-2:])
                    details.append({"key": c.provider_asset_id, "provider": "ai_image", "title": c.title, "media_type": "image", "rights": r, "final": final,
                                    "download": info, "origin": "ai_generated"})
                    if r["status"] in AUTO_RIGHTS:
                        dest = vdir / "selected" / sid / Path(info["path"]).name
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(info["path"], dest)
                        selected = _selected_record(c, r, info, final, dest, moves[sid], s)
                        selected["visual_review"] = status_for(selected, review, policy)
                    else:
                        fallback = f"AI image generated but rights '{r['status']}' (human review before use)"
                except AIGenerationRefused as exc:
                    fallback = f"text fallback (AI refused: {exc})"
            if not selected and not fallback and existing == "motion_graphic":
                fallback = f"existing motion_graphic ({s['existing_visual']['type']})"
            if not selected and not fallback:
                fallback = "text fallback (no usable licensed asset found" + ("; AI disabled" if not (allow_ai and ai_ok) else "") + ")"
        ai_candidate = None
        if not selected and (fallback or "").startswith("text fallback") and not s["allow_text_only"]:
            ai_candidate = {"flag": "AI_FALLBACK_CANDIDATE", "reason": "no acceptable real media and the existing visual is a text card",
                            "visual_goal": s.get("visual_goal") or (s.get("subjects") or [""])[0], "prompt": s.get("ai_prompt")}
        out_scenes.append({"scene_id": sid, "purpose": s["purpose"], "queries": list(dict.fromkeys(s["search_queries"] + (prior_queries.get(sid, []) if search_offline else []))),
                           "refined_query": refined_query,
                           "visual_goal": s.get("visual_goal"), "candidates": details, "selected": selected, "fallback": fallback,
                           "ai_fallback_candidate": ai_candidate,
                           "human_review": [d["key"] for d in details if d["rights"]["status"] == "human_review"][:10]})
        progress(f"  {sid} [{s['purpose']}] {len(cands)} candidate(s) -> " + (f"{selected['provider']} {selected['media_type']}: {selected['title'][:50]}" if selected else fallback))
    selection = {"generated_at": now(), "slug": project.slug, "storyboard_sha256": sb_sha, "providers": status, "errors": errors,
                 "options": {"images": images, "videos": videos, "web": web, "local": local, "allow_ai": allow_ai, "budget": budget, "offline": offline, "cache_only": cache_only},
                 "ai": {"images": ai_images, "cost_usd": round(ai_cost, 4)}, "scenes": out_scenes}
    write_json(vdir / "selection_report.json", selection)
    manifest = write_manifest(project, selection)
    qc = compute(plan, selection, policy)
    write_json(vdir / "qc.json", {k: v for k, v in qc.items() if k != "rows"} | {"generated_at": now()})
    return {"selection": selection, "manifest": manifest, "qc": qc, "providers": status}


def _wikimedia_needed(cands: dict[str, Candidate], s: dict[str, Any], policy: dict[str, Any], rejected: set[str]) -> bool:
    """Wikimedia is secondary: only for diagram-friendly purposes, or when higher-priority providers found nothing usable."""
    if s["purpose"] in policy.get("provider_priority", {}).get("wikimedia_purposes", []):
        return True
    for key, c in cands.items():
        if key in rejected:
            continue
        r = licensing.classify(c, policy)
        if not score(c, r, None, s, policy=policy, trust=_trust(c, policy), used={}, prev_hashes=[])["rejected"]:
            return False
    return True


def dry_run(settings: Any, project: Any, *, images: bool = True, videos: bool = True, web: bool = False, local: bool = True,
            pixabay: bool = False) -> dict[str, Any]:
    """What gather-assets WOULD do: provider/API status, cached searches, estimated live requests, rate state, scenes to search and
    likely uncovered scenes. Reads only; writes nothing (no plan, no cache, no rate state, no downloads)."""
    from .planner import build_plan
    from .visual_review import rejected_keys

    root = settings.root
    policy = load_policy(root)
    vdir = visuals_dir(project)
    plan = read_json(vdir / "visual_plan.json")
    sb_sha = hashlib.sha256(project.path("storyboard.json").read_bytes()).hexdigest() if project.path("storyboard.json").exists() else None
    plan_note = "current"
    if plan is None or plan.get("storyboard_sha256") != sb_sha:
        plan, plan_note = build_plan(root, project), "would be rebuilt (missing or stale); computed in memory"
    provs = providers_for(root, policy, web=web, local=local, pixabay=pixabay)
    pstat = []
    for p in provs:
        ok, why = p.available()
        entry = {"name": p.name, "available": ok, "why": why}
        if p.name == "pixabay":
            entry.update(api_configured=bool(p.key()), rate=p.rate_summary(), cache_max_age_hours=p.cfg.get("cache_max_age_hours"))
        pstat.append(entry)
    live = [p for p in provs if p.available()[0]]
    rejected = rejected_keys(project)
    cached = live_req = 0
    to_search, uncovered, scene_rows = [], [], []
    qps = int(policy.get("search", {}).get("queries_per_scene", 3))
    for s in plan["scenes"]:
        if s["allow_text_only"] and s["preferred_media"][0] in ("motion_graphic", "text_fallback"):
            scene_rows.append({"scene_id": s["scene_id"], "searched": False})
            continue
        to_search.append(s["scene_id"])
        want_video = videos and "video" in s["preferred_media"][:3]
        medias = (["video"] if want_video else []) + (["image"] if images else [])
        found_usable, all_cached, est = False, True, 0
        for p in live:
            if p.name == "wikimedia" and s["purpose"] not in policy.get("provider_priority", {}).get("wikimedia_purposes", []):
                continue  # conditional: only searched if nothing usable was found first
            for q in s["search_queries"][:qps]:
                for m in medias:
                    path = cache_path(p.name, m, q, _limit(policy, p.name), vdir / "cache")
                    if path.exists() and _fresh(path, p):
                        cached += 1
                        for d in json.loads(path.read_text(encoding="utf-8")):
                            c = Candidate.from_json(d)
                            if f"{c.provider}:{c.provider_asset_id}" in rejected:
                                continue
                            if not score(c, licensing.classify(c, policy), None, s, policy=policy, trust=_trust(c, policy), used={}, prev_hashes=[])["rejected"]:
                                found_usable = True
                    else:
                        all_cached = False
                        n = int(getattr(p, "cfg", {}).get("pages_per_query", 1) or 1) if p.name == "pixabay" else 1
                        est += 0 if p.name == "local" else n
        live_req += est
        likely = "no live provider" if not live else ("covered by cache" if found_usable else ("unknown until searched" if not all_cached else "likely uncovered (cache has nothing usable)"))
        if likely in ("likely uncovered (cache has nothing usable)", "no live provider"):
            uncovered.append(s["scene_id"])
        scene_rows.append({"scene_id": s["scene_id"], "searched": True, "estimated_live_requests": est, "outlook": likely})
    return {"dry_run": True, "plan": plan_note, "providers": pstat, "scenes_to_search": to_search, "cached_searches": cached,
            "estimated_live_requests": live_req, "likely_uncovered": uncovered, "scenes": scene_rows,
            "clean": any(x["available"] for x in pstat if x["name"] != "local") and not any((x.get("rate") or {}).get("cooldown_seconds_left") for x in pstat)}


def _trust(c: Candidate, policy: dict[str, Any]) -> float:
    return float(policy["providers"].get({"ai_generated": "ai_image"}.get(c.origin, c.provider), {}).get("trust", 0.5))


class _LocalCopy:
    def download(self, c: Candidate, dest: Path, max_bytes: int) -> Path:
        if Path(c.local_path).resolve() != dest.resolve():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(c.local_path, dest)
        return dest


def _selected_record(c: Candidate, r: dict[str, Any], info: dict[str, Any], final: dict[str, Any], dest: Path, move: str, s: dict[str, Any]) -> dict[str, Any]:
    video = {}
    if c.media_type == "video":
        rm = c.raw_metadata or {}
        video = {"original_duration": rm.get("original_duration", c.duration), "resolution": f"{c.width}x{c.height}", "selected_variant": rm.get("selected_variant"),
                 "audio": "muted in production (compositor drops the source audio)", "loop_ok": bool(rm.get("loop_ok", False))}
    return {**c.to_json(), **video, "flags": final.get("flags", []), "rights": r, "score": final["score"], "score_parts": final["parts"], "notes": final["notes"], "sha256": info["sha256"],
            "phash": info.get("phash"), "candidate_path": info["path"], "selected_path": str(dest), "motion": move if c.media_type == "image" else "none",
            "focus": (c.raw_metadata or {}).get("focus"), "relevance": relevance(c, s), "selected_at": now()}