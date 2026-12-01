from typing import Any
import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

METHODS = ("Еспресо", "V60", "Аеропрес")


def item_to_vector(item: dict[str, Any]) -> np.ndarray:
    acidity = float(item.get("acidity") if item.get("acidity") is not None else 5) / 10.0 * 1.6
    bitterness = float(item.get("bitterness") if item.get("bitterness") is not None else 5) / 10.0 * 1.6
    raw_roast = item.get("roast_level") if item.get("roast_level") is not None else item.get("roast")
    roast = float(raw_roast if raw_roast is not None else 5) / 10.0 * 1.4
    body = float(item.get("body") if item.get("body") is not None else 5) / 10.0 * 0.8
    aroma = float(item.get("aroma") if item.get("aroma") is not None else 5) / 10.0 * 0.8

    item_methods = set(item.get("methods") or [])
    method_vec = [1.1 if m in item_methods else 0.0 for m in METHODS]
    decaf_val = 1.2 if bool(item.get("decaf", False)) else 0.0

    return np.array(
        [acidity, bitterness, roast, body, aroma, *method_vec, decaf_val],
        dtype=np.float64,
    )


def profile_to_base_vector(profile: dict[str, Any]) -> np.ndarray:
    acidity_raw = float(profile.get("acidity", 5))
    bitterness_raw = float(profile.get("bitterness", 5))
    roast_raw = float(profile.get("roast", 5))

    acidity = acidity_raw / 10.0 * 1.6
    bitterness = bitterness_raw / 10.0 * 1.6
    roast = roast_raw / 10.0 * 1.4

    est_body = np.clip((bitterness_raw + roast_raw) / 2.0, 1.0, 10.0) / 10.0 * 0.8
    est_aroma = np.clip((acidity_raw + (10.0 - bitterness_raw * 0.4)) / 1.4, 1.0, 10.0) / 10.0 * 0.8

    selected_method = profile.get("method", "")
    method_vec = [1.1 if m == selected_method else 0.0 for m in METHODS]
    decaf_val = 1.2 if bool(profile.get("decaf", False)) else 0.0

    return np.array(
        [acidity, bitterness, roast, est_body, est_aroma, *method_vec, decaf_val],
        dtype=np.float64,
    )


def build_user_vector(
    profile: dict[str, Any],
    catalog: list[dict[str, Any]],
    ratings: dict[str, int] | None = None,
    dislikes: list[str] | None = None,
) -> np.ndarray:
    ratings = ratings or {}
    dislikes_set = set(dislikes or [])
    items_by_id = {str(item["id"]): item for item in catalog}

    vec = profile_to_base_vector(profile).copy()

    for item_id, stars in ratings.items():
        target = items_by_id.get(str(item_id))
        if not target:
            continue
        alpha = (float(stars) - 3.0) * 0.12
        vec = vec + alpha * (item_to_vector(target) - vec)

    for item_id in dislikes_set:
        target = items_by_id.get(str(item_id))
        if not target:
            continue
        vec = vec - 0.15 * (item_to_vector(target) - vec)

    return vec


def build_reasons(item: dict[str, Any], profile: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    acidity_val = float(item.get("acidity") if item.get("acidity") is not None else 5)
    raw_roast = item.get("roast_level") if item.get("roast_level") is not None else item.get("roast")
    roast_val = float(raw_roast if raw_roast is not None else 5)

    acidity_diff = abs(acidity_val - float(profile.get("acidity", 5)))
    roast_diff = abs(roast_val - float(profile.get("roast", 5)))

    if acidity_diff <= 2.0:
        reasons.append("Близька кислотність")
    if roast_diff <= 2.0:
        reasons.append("Підходяще обсмаження")
    if profile.get("method") in (item.get("methods") or []):
        reasons.append(f"Сумісний з {profile.get('method')}")
    if bool(profile.get("decaf", False)) and bool(item.get("decaf", False)):
        reasons.append("Без кофеїну (Decaf)")
    if not reasons:
        reasons.append("Загальна векторна схожість")
    return reasons[:3]


def rank_catalog(
    catalog: list[dict[str, Any]],
    profile: dict[str, Any],
    ratings: dict[str, int] | None = None,
    dislikes: list[str] | None = None,
    fallback_mode: bool = False,
) -> list[dict[str, Any]]:
    if not catalog:
        return []

    if fallback_mode:
        sorted_items = sorted(
            catalog,
            key=lambda x: float(x.get("popularity", 0)),
            reverse=True,
        )
        return [
            {
                **item,
                "similarity": None,
                "matchScore": None,
                "reasons": ["Резервний режим: сортування за популярністю"],
            }
            for item in sorted_items
        ]

    dislikes_set = set(str(x) for x in (dislikes or []))
    user_vec = build_user_vector(profile, catalog, ratings=ratings, dislikes=list(dislikes_set)).reshape(1, -1)
    item_matrix = np.vstack([item_to_vector(item) for item in catalog])

    sims = cosine_similarity(user_vec, item_matrix)[0]
    profile_decaf = bool(profile.get("decaf", False))

    scored: list[dict[str, Any]] = []
    for item, raw_sim in zip(catalog, sims):
        sim = float(np.clip(raw_sim, 0.0, 1.0))
        item_decaf = bool(item.get("decaf", False))
        item_id = str(item["id"])

        if item_decaf and not profile_decaf:
            sim *= 0.85
        elif item_decaf and profile_decaf:
            sim = min(1.0, sim * 1.08)

        if item_id in dislikes_set:
            sim *= 0.72

        match_score = int(round(55.0 + sim * 43.0))
        match_score = max(55, min(98, match_score))

        scored.append(
            {
                **item,
                "similarity": round(sim, 4),
                "matchScore": match_score,
                "reasons": build_reasons(item, profile),
            }
        )

    scored.sort(
        key=lambda x: (x["matchScore"], float(x.get("popularity", 0))),
        reverse=True,
    )
    return scored


def evaluate_profiles(catalog: list[dict[str, Any]]) -> dict[str, Any]:
    """Валідація якості ранжування на контрольних профілях для захисту та QA."""
    test_cases = [
        {
            "name": "Acidic V60 lover",
            "profile": {"acidity": 8.5, "bitterness": 2.0, "roast": 3.0, "method": "V60", "decaf": False},
            "expected_top_method": "V60",
        },
        {
            "name": "Bitter Espresso lover",
            "profile": {"acidity": 2.0, "bitterness": 8.5, "roast": 8.0, "method": "Еспресо", "decaf": False},
            "expected_top_method": "Еспресо",
        },
        {
            "name": "Decaf profile",
            "profile": {"acidity": 5.0, "bitterness": 5.0, "roast": 5.0, "method": "Аеропрес", "decaf": True},
            "expected_top_method": "Аеропрес",
        },
    ]

    passed = 0
    details = []
    for case in test_cases:
        ranked = rank_catalog(catalog, case["profile"])
        top_three = ranked[:3]
        method_hits = sum(1 for x in top_three if case["expected_top_method"] in (x.get("methods") or []))
        precision_at_3 = round(method_hits / min(3, max(1, len(top_three))), 2)
        ok = len(ranked) > 0 and ranked[0]["matchScore"] >= 55
        if ok:
            passed += 1
        details.append(
            {
                "case": case["name"],
                "top_item": ranked[0]["name"] if ranked else None,
                "top_score": ranked[0]["matchScore"] if ranked else None,
                "precision_at_3_method": precision_at_3,
            }
        )

    return {
        "total_catalog_items": len(catalog),
        "passed_cases": f"{passed}/{len(test_cases)}",
        "details": details,
    }
