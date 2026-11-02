"""Selective AI still-image fill (Phase 10.4).

ai-visual-plan (free): ranks the uncovered scenes by value and picks only the few where a precise still would materially help, until the
non-text target is reached or the image/budget limits stop it. generate-ai-visuals (paid, explicit): one image per planned scene, one
batch, never regenerated automatically; every image is PENDING human review with a technical-plausibility checklist.

Rules: real media always wins (scenes with any selected real asset are never planned); low-value scenes (summaries, transitions, short
callouts, scenes whose existing graphic already works) are never planned; prompts come only from the approved narration, the scene's
visual goal/subjects and its must-not-show rules, in the profile's neutral style; no model or price is ever chosen here (the owner sets
them in data/visual_policy.json); spend is tracked as the project's 'visual_ai' stage and capped by a hard per-project budget.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from .models import AUTO_RIGHTS, load_policy, now, read_json, visuals_dir, write_json

IMPORTANCE = {"diagnostic_action": 1.0, "mechanical_explanation": 1.0, "physical_component": 1.0, "comparison": 0.7, "misconception": 0.7,
              "process": 0.7, "scientific_concept": 0.9, "technology_concept": 0.9, "historical_context": 0.8, "symptom_example": 0.5,
              "environment": 0.3, "location": 0.3, "data/statistic": 0.2, "warning": 0.3}
LOW_VALUE = {"summary", "transition"}
DEFAULTS = {"target_nontext_share": 0.70, "target_production_share": 0.65, "max_ai_after_human_rejection": 1, "project_hard_budget": 0.75, "min_scene_seconds": 5.0, "max_images": 13,
            "physical_cues": ["runout_measure", "thickness", "hub", "caliper_pad", "abs_sensor", "drum", "lug_torque"]}


def ai_cfg(policy: dict[str, Any]) -> dict[str, Any]:
    return {**DEFAULTS, **(policy.get("ai_visual_plan") or {})}


def build_prompt(scene: dict[str, Any], profile: dict[str, Any] | None, override: dict[str, Any] | None = None) -> str:
    """override (visuals/ai_prompt_overrides.json, written from a human reviewer's instructions): 'subject' replaces the visual-goal text,
    'details' adds required depiction details, 'constraints' adds must-not-show rules. The neutral style and base constraints always apply."""
    vm = (profile or {}).get("visual_media") or {}
    style = vm.get("ai_style") or vm.get("style") or "photorealistic documentary photography"
    goal = (override or {}).get("subject") or scene.get("visual_goal") or (scene.get("subjects") or ["the subject"])[0]
    if (override or {}).get("details"):
        goal = f"{goal}; " + "; ".join(override["details"])
    cons = list(vm.get("ai_constraints") or ["no logos", "no text", "no numbers", "no visible damage"])
    cons += [c for c in (override or {}).get("constraints", []) if c not in cons]
    narr = scene.get("narration", "").lower()
    if "rust" in narr:  # rust only when the scene's own narration requires it
        cons = [c for c in cons if "rust" not in c]
    avoid = [m for m in scene.get("must_not_show", []) if len(m.split()) <= 3 and not any(m in c for c in cons)]
    extra = ("; also avoid: " + ", ".join(avoid)) if avoid else ""
    return (f"{style[:1].upper()}{style[1:]}: {goal}. Composition: clear, realistic, the subject fills the frame, landscape 16:9 with calm space at the top. "
            f"Constraints: {', '.join(cons)}{extra}. Show only what is described; do not invent a failed or damaged part.")


def rank(plan: dict[str, Any], selection: dict[str, Any] | None, policy: dict[str, Any], profile: dict[str, Any] | None = None, *,
         review: dict[str, Any] | None = None, ai_images: dict[str, list[str]] | None = None, overrides: dict[str, Any] | None = None,
         replacement_attempts: dict[str, int] | None = None) -> dict[str, Any]:
    """Coverage basis (Phase 10.4.1) = production-approved assets + pending (non-rejected) selections. A human-rejected selection counts for
    nothing and its scene is a REPLACEMENT candidate (planned before any unrelated uncovered scene)."""
    from .visual_review import review_rejected_hashes, status_for

    cfg = ai_cfg(policy)
    sel = {s["scene_id"]: s for s in (selection or {}).get("scenes", [])}
    rhashes = review_rejected_hashes(review) if review is not None else set()

    def state(a: dict[str, Any] | None) -> str | None:
        if not a:
            return None
        return status_for(a, review, policy) if review is not None else a.get("visual_review", "pending")

    total = sum(float(s.get("duration") or 0) for s in plan["scenes"]) or 1.0
    approved = pending = 0.0
    for s in plan["scenes"]:
        st = state((sel.get(s["scene_id"]) or {}).get("selected"))
        approved += float(s.get("duration") or 0) if st in ("approved", "not_required") else 0.0
        pending += float(s.get("duration") or 0) if st == "pending" else 0.0
    max_redo = int(cfg.get("max_ai_after_human_rejection", 1))
    ranked, excluded = [], []
    for s in plan["scenes"]:
        sid = s["scene_id"]
        x = sel.get(sid) or {}
        a = x.get("selected")
        active = a if state(a) not in (None, "rejected") else None
        replacement = not active and bool(x.get("rejected_history") or x.get("state") == "NEEDS_REPLACEMENT" or (a and state(a) == "rejected"))
        prior_ai = list((ai_images or {}).get(sid) or [])
        redo = bool(prior_ai) and all(h in rhashes for h in prior_ai)
        dur = float(s.get("duration") or 0)
        why_not = None
        if active:
            why_not = "has an active selection (real media wins)" if active.get("origin") != "ai_generated" else "AI image already selected"
        elif prior_ai and not redo:
            why_not = "AI image already generated; never regenerated automatically"
        elif (prior_ai and len(prior_ai) > max_redo) or (replacement and (replacement_attempts or {}).get(sid, 0) >= max_redo):
            why_not = "replacement already attempted after a human rejection; use the motion/text fallback (no further attempts)"
        elif s["allow_text_only"] or s["purpose"] in LOW_VALUE:
            why_not = f"low value for AI ({s['purpose']}): text/motion card is fine"
        elif s["existing_visual"]["media_class"] in ("diagram", "motion_graphic") and not replacement:
            why_not = f"existing {s['existing_visual']['media_class']} already communicates the point"
        elif dur < float(cfg["min_scene_seconds"]):
            why_not = f"short scene ({dur:.1f}s)"
        elif not s.get("visual_goal"):
            why_not = "no concrete visual goal (an AI image would be generic filler)"
        if why_not:
            if not active:
                excluded.append({"scene_id": sid, "duration": dur, "purpose": s["purpose"], "why": why_not, "replacement": replacement})
            continue
        physical = 1.0 if set(s.get("action_cues") or []) & set(cfg["physical_cues"]) else (0.5 if s.get("subjects") else 0.0)
        stock_failed = 1.0 if x.get("refined_query") or x.get("candidates") else 0.5
        helps = 1.0 if s.get("visual_goal") else 0.4
        value = round(0.30 * min(1.0, dur / 20.0) + 0.25 * IMPORTANCE.get(s["purpose"], 0.4) + 0.20 * physical + 0.15 * stock_failed + 0.10 * helps, 3)
        reasons = [f"{dur:.1f}s", s["purpose"].replace("_", " ")]
        if replacement:
            reasons.insert(0, "REPLACES a human-rejected asset")
        if redo:
            reasons.insert(1, "explicit new AI candidate because a human rejected the previous AI image (not an automatic retry)")
        if physical == 1.0:
            reasons.append("physical/mechanical concept (" + ", ".join(sorted(set(s.get("action_cues") or []) & set(cfg["physical_cues"]))) + ")")
        if stock_failed == 1.0:
            reasons.append("no acceptable cached real alternate" if replacement else "stock search found nothing relevant")
        ov = (overrides or {}).get(sid)
        ranked.append({"scene_id": sid, "duration": dur, "purpose": s["purpose"], "visual_goal": s.get("visual_goal") or "", "replacement": replacement,
                       "after_human_rejection": redo, "value": value, "reasons": reasons, "prompt": build_prompt(s, profile, ov),
                       "prompt_override": bool(ov), "narration": s.get("narration", "")})
    ranked.sort(key=lambda r: (-r["value"], r["scene_id"]))
    covered = approved + pending
    return {"total_seconds": round(total, 1), "covered_seconds": round(covered, 1), "approved_seconds": round(approved, 1),
            "pending_seconds": round(pending, 1), "nontext_share": round(covered / total, 3), "approved_share": round(approved / total, 3),
            "pending_share": round(pending / total, 3), "ranked": ranked, "excluded": excluded}


def _distinct_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    goals: set[str] = set()
    distinct = [row for row in rows if not (row["visual_goal"] and (row["visual_goal"] in goals or goals.add(row["visual_goal"])))]
    return distinct + [row for row in rows if row not in distinct]  # a repeated goal only if nothing distinct is left


def choose(r: dict[str, Any], policy: dict[str, Any], *, price: float | None, budget: float, already_spent: float = 0.0,
           already_done: set[str] | None = None, already_images: int = 0) -> dict[str, Any]:
    """Replacement scenes first, then unrelated uncovered scenes, stopping once projected production coverage reaches
    target_production_share (65%) after any explicitly prompt-overridden replacements; 70% is never chased."""
    cfg = ai_cfg(policy)
    target = float(cfg.get("target_production_share", cfg["target_nontext_share"]))
    total = r["total_seconds"]
    cap = min(int(cfg["max_images"]), int((policy["providers"].get("ai_image") or {}).get("max_images_per_project", cfg["max_images"])))
    rows = [row for row in r["ranked"] if row["scene_id"] not in (already_done or set())]  # never regenerate automatically
    order = _distinct_first([x for x in rows if x.get("replacement")]) + _distinct_first([x for x in rows if not x.get("replacement")])

    def run(limit: int | None) -> tuple[list[dict[str, Any]], float, str]:
        chosen, covered, stop = [], float(r["covered_seconds"]), "all useful candidates planned"
        for row in order:
            if not row.get("prompt_override") and covered / total >= target:
                stop = f"projected production coverage {covered / total:.0%} >= target {target:.0%}" + ("" if not chosen else " after the replacements")
                break
            if limit is not None and len(chosen) >= limit:
                stop = f"image limit (max_images_per_project {cap}; {already_images} already generated)"
                break
            if price is not None and already_spent + (len(chosen) + 1) * price > budget + 1e-9:
                stop = f"budget ${budget:.2f} would be exceeded"
                break
            chosen.append(row)
            covered += row["duration"]
        return chosen, covered, stop

    chosen, covered, stop = run(max(0, cap - already_images))
    wanted, wanted_cov, _stop = run(None)
    return {"chosen": chosen, "predicted_nontext_share": round(covered / total, 3), "stop_reason": stop, "target_production_share": target,
            "max_cost": round(len(chosen) * price, 4) if price is not None else None,
            "price_needed_to_fit": round((budget - already_spent) / len(chosen), 4) if chosen else None,
            "image_cap": cap, "images_already_generated": already_images, "wanted": [x["scene_id"] for x in wanted],
            "projected_if_cap_allows": round(wanted_cov / total, 3), "wanted_max_cost": round(len(wanted) * price, 4) if price is not None else None,
            "image_cap_needed": already_images + len(wanted) if len(wanted) > len(chosen) else None}


def replacement_attempts(project: Any) -> dict[str, int]:
    """{scene_id: number of AI images generated as a replacement for a human-rejected asset}."""
    spend = read_json(visuals_dir(project) / "ai_spend.json", {"images": []}) or {"images": []}
    out: dict[str, int] = {}
    for i in spend.get("images", []):
        if i.get("replacement"):
            out[i["scene_id"]] = out.get(i["scene_id"], 0) + 1
    return out


def ai_history(project: Any) -> dict[str, list[str]]:
    """{scene_id: [content sha256 of every AI image generated for it]} from visuals/ai_spend.json."""
    spend = read_json(visuals_dir(project) / "ai_spend.json", {"images": []}) or {"images": []}
    out: dict[str, list[str]] = {}
    for i in spend.get("images", []):
        out.setdefault(i["scene_id"], []).append(i.get("content_sha256") or i.get("sha256") or "")
    return out


def plan_for(settings: Any, project: Any, budget: float | None = None) -> dict[str, Any]:
    from ..core.profiles import load_profile
    from ..phase3.llm import SpendLedger
    from .visual_review import load as load_review

    policy = load_policy(settings.root)
    cfg = ai_cfg(policy)
    budget = float(budget if budget is not None else cfg["project_hard_budget"])
    vdir = visuals_dir(project)
    plan = read_json(vdir / "visual_plan.json")
    if not plan:
        raise ValueError("no visual plan: run factory.py visual-plan first")
    selection = read_json(vdir / "selection_report.json")
    topic = project.read("topic.json") or {}
    profile = load_profile(settings.root, topic["domain"]) if topic.get("domain") else None
    spend = read_json(vdir / "ai_spend.json", {"total_usd": 0.0, "images": []}) or {"total_usd": 0.0, "images": []}
    hist = ai_history(project)
    aic = policy["providers"].get("ai_image") or {}
    price = aic.get("estimated_cost_per_image")
    price = float(price) if price not in (None, "") else None
    overrides = read_json(vdir / "ai_prompt_overrides.json", {}) or {}
    r = rank(plan, selection, policy, profile, review=load_review(project), ai_images=hist, overrides=overrides.get("scenes", overrides),
             replacement_attempts=replacement_attempts(project))
    c = choose(r, policy, price=price, budget=budget, already_spent=float(spend.get("total_usd", 0.0)), already_images=len(spend.get("images", [])))
    lifetime = float(SpendLedger(settings.spend_ledger).total())
    cap = float(getattr(settings, "max_spend_usd", 0.0) or 0.0)
    worst = (c["max_cost"] or 0.0)
    total = r["total_seconds"]
    planned_repl = sum(x["duration"] for x in c["chosen"] if x.get("replacement"))
    return {"generated_at": now(), "slug": project.slug, "budget": budget, "hard_budget": float(cfg["project_hard_budget"]),
            "model": aic.get("model") or None, "provider": aic.get("provider"), "enabled": bool(aic.get("enabled")), "price_per_image": price,
            "quality": aic.get("quality"), "size": aic.get("size"),
            "license_declared": bool(aic.get("license_declaration")), "already_spent": float(spend.get("total_usd", 0.0)), "already_generated": sorted(hist),
            "before_nontext_share": r["nontext_share"], "approved_now_share": r["approved_share"], "pending_share": r["pending_share"],
            "planned_replacement_share": round(planned_repl / total, 3), "planned_other_share": round((sum(x["duration"] for x in c["chosen"]) - planned_repl) / total, 3),
            **c, "ranked": r["ranked"], "excluded": r["excluded"],
            "lifetime_spent": round(lifetime, 6), "lifetime_cap": cap, "lifetime_after_worst_case": round(lifetime + worst, 6) if price is not None else None,
            "review_checklist": list(((profile or {}).get("visual_media") or {}).get("ai_review_checklist") or [])}


# Scenes where a recurring character fits (people/places/actions); charts, diagrams and part close-ups stay character-free.
NO_CHARACTER_PURPOSES = ("data/statistic", "physical_component", "mechanical_explanation", "comparison")


def character_prompt(prompt: str, character: dict[str, Any]) -> str:
    """Puts the customer's recurring character (shown in the reference image) into the scene, keeping the rest of the prompt."""
    return (f"Keep the character from the reference image exactly the same (face, hair, outfit, colors, art style): {character['name']}, "
            f"{character['description']}. Show {character['name']} in this scene: {prompt}")


def generate(settings: Any, project: Any, *, budget: float, allow_paid: bool, transport: Any = None, progress: Any = print,
             character: dict[str, Any] | None = None) -> dict[str, Any]:
    """character: {"name", "description", "reference": Path} puts that character into every AI scene that suits one (Pro plan)."""
    from ..core import budget as B
    from . import licensing
    from .ai_fallback import AIGenerationRefused, AIImageProvider
    from .downloader import perceptual_hashes, sha256_file
    from .manifest import write_manifest

    policy = load_policy(settings.root)
    cfg = ai_cfg(policy)
    if not allow_paid:
        raise AIGenerationRefused("paid AI generation needs --allow-paid (explicit permission)")
    if budget > float(cfg["project_hard_budget"]) + 1e-9:
        raise AIGenerationRefused(f"--budget ${budget:.2f} exceeds the hard visual-AI budget ${cfg['project_hard_budget']:.2f} for a project")
    aic = dict(policy["providers"].get("ai_image") or {})
    if not aic.get("license_declaration"):
        raise AIGenerationRefused("providers.ai_image.license_declaration is not set: the owner must record the image provider's output terms first")
    p = plan_for(settings, project, budget)
    if not p["chosen"]:
        return {"generated": [], "plan": p, "spent": 0.0}
    if p["max_cost"] is None:
        raise AIGenerationRefused("no estimated_cost_per_image configured; refusing to spend without a known price")
    if p["already_spent"] + p["max_cost"] > budget + 1e-9:
        raise AIGenerationRefused(f"projected ${p['already_spent'] + p['max_cost']:.2f} exceeds the ${budget:.2f} budget")
    if p["lifetime_cap"] and p["lifetime_after_worst_case"] > p["lifetime_cap"] + 1e-9:
        raise AIGenerationRefused(f"lifetime cap: worst case ${p['lifetime_after_worst_case']:.4f} exceeds ${p['lifetime_cap']:.2f}")
    aic["max_cost_per_project"] = min(float(aic.get("max_cost_per_project", budget)), budget)
    ai = AIImageProvider(aic, settings=settings, transport=transport)
    ok, why = ai.available()
    if not ok:
        raise AIGenerationRefused(why)
    vdir = visuals_dir(project)
    selection = read_json(vdir / "selection_report.json")
    by_id = {s["scene_id"]: s for s in selection["scenes"]}
    spend = read_json(vdir / "ai_spend.json", {"total_usd": 0.0, "images": []}) or {"total_usd": 0.0, "images": []}
    checklist = p["review_checklist"]
    out = []
    for row in p["chosen"]:
        sid = row["scene_id"]
        try:
            n_prev = len([i for i in spend["images"] if i["scene_id"] == sid])
            fname = f"{sid}.png" if not n_prev else f"{sid}_r{n_prev}.png"  # never overwrite a previous (rejected) image
            with_char = bool(character) and (row.get("purpose") or by_id[sid].get("purpose")) not in NO_CHARACTER_PURPOSES
            prompt = character_prompt(row["prompt"], character) if with_char else row["prompt"]
            c = ai.generate_image(prompt, project=project, scene_id=sid, dest=vdir / "generated" / sid / fname,
                                  used_images=len(spend["images"]), used_cost=float(spend["total_usd"]), run_budget=budget,
                                  reference_images=[Path(character["reference"])] if with_char else None)
        except AIGenerationRefused as exc:
            if exc.cost:  # the request may have been billed: record it (never retried), then stop
                spend["total_usd"] = round(float(spend["total_usd"]) + exc.cost, 6)
                spend["images"].append({"scene_id": sid, "at": now(), "status": "failed_possibly_charged", "replacement": bool(row.get("replacement")),
                                        **exc.provenance})
                write_json(vdir / "ai_spend.json", spend)
                B.record(project, "visual_ai", exc.cost, f"AI still for {sid} (failed, possibly charged)")
            progress(f"  {sid}: refused ({exc}); stopping")
            break
        md = c.raw_metadata
        cost = float(md.get("cost_usd") or 0)
        spend["total_usd"] = round(float(spend["total_usd"]) + cost, 6)
        replaces = [h.get("sha256") for h in (by_id[sid].get("rejected_history") or [])] if row.get("replacement") else []
        spend["images"].append({"scene_id": sid, "at": md.get("generated_at"), "status": "generated", "content_sha256": md.get("sha256"),
                                "replacement": bool(row.get("replacement")), "replaces_rejected_sha256": replaces, "prompt_override": bool(row.get("prompt_override")),
                                **{k: md.get(k) for k in ("provider", "model", "prompt", "size", "quality", "requested_at", "generated_at", "usage",
                                                          "cost_usd", "cost_basis", "reserved_usd", "over_reservation", "revised_prompt")}})
        write_json(vdir / "ai_spend.json", spend)
        B.record(project, "visual_ai", cost, f"AI still for {sid}")
        if md.get("over_reservation"):
            progress(f"  {sid}: actual ${cost:.4f} exceeded the ${md.get('reserved_usd'):.4f} reservation; later requests reserve ${cost:.4f}")
        r = licensing.classify(c, policy)
        dest = vdir / "selected" / sid / Path(c.local_path).name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(c.local_path, dest)
        rec = {**c.to_json(), "rights": r, "score": None, "flags": ["AI_TECHNICAL_REVIEW_REQUIRED"], "review_checklist": checklist,
               "notes": ["AI-generated: check mechanical plausibility before approving (see review_checklist)"], "sha256": sha256_file(dest),
               "phash": perceptual_hashes(dest), "selected_path": str(dest), "motion": "push_in", "visual_review": "pending", "selected_at": now(),
               "high_quality": False, "ai_prompt": prompt, **({"character": character["name"]} if with_char else {})}
        sc = by_id[sid]
        if row.get("replacement"):
            rec["flags"].append("REPLACEMENT_FOR_REJECTED")
            rec["replacement_for"] = replaces
            rec["review_checklist"] = list(dict.fromkeys(list(checklist) + list(cfg.get("replacement_review_checks") or [])))
            sc["state"] = "REPLACEMENT_PENDING_REVIEW"
        sc["selected"] = rec
        sc["fallback"] = None
        sc["ai_generated"] = {"at": now(), "cost_usd": cost, "auto_regenerate": False}
        out.append({"scene_id": sid, "cost_usd": cost, "rights": r["status"]})
        progress(f"  {sid}: AI image generated (${cost:.4f} from {md.get('cost_basis')}; project visual_ai ${spend['total_usd']:.4f}); PENDING human review")
        write_json(vdir / "selection_report.json", selection)
    # gather() wrote "AI disabled" before AI ran; the scenes AI left uncovered say why instead (image cap, budget, coverage target)
    stale = "text fallback (no usable licensed asset found; AI disabled)"
    for sc in selection["scenes"]:
        if not sc.get("selected") and sc.get("fallback") == stale:
            sc["fallback"] = f"text fallback (no usable licensed asset found; no AI image: {p['stop_reason']})"
    write_json(vdir / "selection_report.json", selection)
    write_manifest(project, selection)
    return {"generated": out, "plan": p, "spent": spend["total_usd"]}


def approve_package(settings: Any, project: Any, reviewer: str) -> dict[str, Any]:
    """Final visual approval: every selected asset decided (approved/not_required), none rejected still selected, hashes unchanged,
    rights/provenance valid, no blocking visual-QC error. Text fallback scenes are allowed."""
    from ..phase3.project import ApprovalError
    from .downloader import sha256_file
    from .visual_qc import compute
    from .visual_review import load as load_review
    from .visual_review import status_for

    if not reviewer.strip():
        raise ApprovalError("--reviewer is required")
    policy = load_policy(settings.root)
    vdir = visuals_dir(project)
    plan, selection = read_json(vdir / "visual_plan.json"), read_json(vdir / "selection_report.json")
    if not plan or not selection:
        raise ApprovalError("no visual plan/selection to approve")
    review = load_review(project)
    problems, assets = [], {}
    for s in selection["scenes"]:
        a = s.get("selected")
        if not a:
            continue
        st = status_for(a, review, policy)
        if st == "pending":
            problems.append(f"{s['scene_id']}: still pending human visual review")
        elif st == "rejected":
            problems.append(f"{s['scene_id']}: a rejected asset is still selected (run factory.py replace-rejected <slug> to vacate it)")
        p = Path(a.get("selected_path", ""))
        if not p.exists() or sha256_file(p) != a.get("sha256"):
            problems.append(f"{s['scene_id']}: selected file missing or changed since selection")
        if a["rights"]["status"] not in AUTO_RIGHTS:
            problems.append(f"{s['scene_id']}: rights '{a['rights']['status']}'")
        assets[s["scene_id"]] = {"sha256": a.get("sha256"), "provider": a.get("provider"), "origin": a.get("origin"), "media_type": a.get("media_type")}
    qc = compute(plan, selection, policy, review=review)
    problems += [f"visual QC: {e}" for e in qc["errors"]]
    if problems:
        raise ApprovalError("visual package not approved:\n  " + "\n  ".join(problems[:40]))
    rec = {"approved_at": now(), "reviewer": reviewer.strip(), "storyboard_sha256": selection.get("storyboard_sha256"), "assets": assets,
           "approved_nontext_share": qc.get("approved_nontext_share"), "nontext_share": qc["nontext_share"]}
    write_json(vdir / "visual_approval.json", rec)
    return rec


def package_approved(project: Any, selection: dict[str, Any]) -> tuple[bool, str]:
    rec = read_json(visuals_dir(project) / "visual_approval.json")
    if not rec:
        return False, "visual package not approved (factory.py approve-visuals)"
    if rec.get("storyboard_sha256") != selection.get("storyboard_sha256"):
        return False, "visual approval is for a different storyboard"
    for s in selection["scenes"]:
        a = s.get("selected")
        if a and (rec["assets"].get(s["scene_id"]) or {}).get("sha256") != a.get("sha256"):
            return False, f"{s['scene_id']}: selected asset changed after visual approval"
    return True, ""


def summary_text(p: dict[str, Any]) -> str:
    lines = [f"AI VISUAL PLAN: {p['slug']}  (preview; nothing generated, $0)", "",
             f"model: {p['model'] or 'NOT CONFIGURED (owner must choose)'}   provider: {p['provider']}   enabled: {p['enabled']}",
             f"price per image: {('$%.4f' % p['price_per_image']) if p['price_per_image'] is not None else 'NOT CONFIGURED'}   "
             f"license declaration: {'set' if p['license_declared'] else 'NOT SET'}",
             f"visual-AI budget: ${p['budget']:.2f} (hard cap ${p['hard_budget']:.2f}); already spent ${p['already_spent']:.4f}", "",
             "production coverage (rejected selections count for nothing):",
             f"  approved now:                         {p.get('approved_now_share', p['before_nontext_share']):.0%}",
             f"  + pending (not rejected) selections:  {p.get('pending_share', 0):.0%}",
             f"  + planned AI replacements:            {p.get('planned_replacement_share', 0):.0%}",
             f"  + other planned AI scenes:            {p.get('planned_other_share', 0):.0%}",
             f"  = projected if all are approved:      {p['predicted_nontext_share']:.0%}   (target {p.get('target_production_share', 0.65):.0%}; 70% is not chased)",
             f"planned AI images: {len(p['chosen'])}  (stop: {p['stop_reason']})"]
    if p.get("image_cap_needed"):
        lines += [f"IMAGE CAP: providers.ai_image.max_images_per_project is {p['image_cap']} and {p['images_already_generated']} image(s) were already generated.",
                  f"  The plan wants {len(p['wanted'])} more: {', '.join(p['wanted'])}",
                  f"  -> projected {p['projected_if_cap_allows']:.0%}, reserved worst case ${p['wanted_max_cost']:.4f}; needs max_images_per_project >= {p['image_cap_needed']}",
                  "  (owner decision: limits are never raised automatically)"]
    lines += [
             "maximum cost: " + (f"${p['max_cost']:.4f}" if p["max_cost"] is not None else
                                 f"unknown until a price is set; to fit ${p['budget'] - p['already_spent']:.2f} the price must be <= ${p['price_needed_to_fit'] or 0:.4f}/image"),
             f"lifetime spend: ${p['lifetime_spent']:.4f} of ${p['lifetime_cap']:.2f}"
             + (f"; worst case after: ${p['lifetime_after_worst_case']:.4f}" if p["lifetime_after_worst_case"] is not None else ""), "", "PLANNED SCENES:"]
    for i, r in enumerate(p["chosen"], 1):
        lines.append(f" {i:2d}. {r['scene_id']} value {r['value']:.2f}  {'; '.join(r['reasons'])}")
        lines.append(f"     goal: {r['visual_goal']}")
        lines.append(f"     prompt: {r['prompt'][:300]}")
    rest = [r for r in p["ranked"] if r["scene_id"] not in {c['scene_id'] for c in p["chosen"]}]
    if rest:
        lines += ["", "RANKED BUT NOT PLANNED:"] + [f"     {r['scene_id']} value {r['value']:.2f}  {'; '.join(r['reasons'])}" for r in rest]
    if p["excluded"]:
        lines += ["", "NOT AI CANDIDATES:"] + [f"     {e['scene_id']} ({e['duration']:.1f}s): {e['why']}" for e in p["excluded"]]
    return "\n".join(lines)
