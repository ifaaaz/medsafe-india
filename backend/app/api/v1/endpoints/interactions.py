from collections import Counter, deque
from typing import List, Dict, Any
from itertools import combinations
import networkx as nx
from pydantic import BaseModel, Field
from google.genai import types
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.medicine import MedicineBrand, ActiveIngredient
from app.models.interaction import DrugInteraction
from app.schemas.interaction import InteractionCheckRequest, InteractionCheckResponse, InteractionFinding
from app.services.ai_fallback_service import generate_with_key_rotation
from app.services.ocr_service import canonical_salt

router = APIRouter(prefix="/api/v1/interactions", tags=["Interactions"])


class AIInteractionItem(BaseModel):
    ingredient_a: str
    ingredient_b: str
    severity: str = Field(description="Major, Moderate, or Minor")
    interaction_description: str
    clinical_effect: str
    management_information: str


class AIInteractionList(BaseModel):
    interactions: List[AIInteractionItem]


# ==============================================================================
# LAYER 1: WHO ATC (ANATOMICAL THERAPEUTIC CHEMICAL) ONTOLOGY REGISTRY
# Detects hidden therapeutic class duplication across distinct chemical salts
# (e.g., Ibuprofen [M01AE01] + Diclofenac [M01AB05] -> both M01A NSAIDs)
# ==============================================================================

WHO_ATC_ONTOLOGY: Dict[str, Dict[str, str]] = {
    "paracetamol": {"code": "N02BE01", "class_4th": "N02B", "class_name": "Analgesics & Antipyretics"},
    "ibuprofen": {"code": "M01AE01", "class_4th": "M01A", "class_name": "NSAIDs (Anti-inflammatory)"},
    "diclofenac": {"code": "M01AB05", "class_4th": "M01A", "class_name": "NSAIDs (Anti-inflammatory)"},
    "aceclofenac": {"code": "M01AB16", "class_4th": "M01A", "class_name": "NSAIDs (Anti-inflammatory)"},
    "naproxen": {"code": "M01AE02", "class_4th": "M01A", "class_name": "NSAIDs (Anti-inflammatory)"},
    "aspirin": {"code": "B01AC06", "class_4th": "B01A", "class_name": "Antithrombotic / Antiplatelet"},
    "acetylsalicylic acid": {"code": "B01AC06", "class_4th": "B01A", "class_name": "Antithrombotic / Antiplatelet"},
    "clopidogrel": {"code": "B01AC04", "class_4th": "B01A", "class_name": "Antithrombotic / Antiplatelet"},
    "warfarin": {"code": "B01AA03", "class_4th": "B01A", "class_name": "Antithrombotic / Vitamin K Antagonist"},
    "acenocoumarol": {"code": "B01AA07", "class_4th": "B01A", "class_name": "Antithrombotic / Vitamin K Antagonist"},
    "pantoprazole": {"code": "A02BC02", "class_4th": "A02B", "class_name": "Proton Pump Inhibitors (PPI)"},
    "rabeprazole": {"code": "A02BC04", "class_4th": "A02B", "class_name": "Proton Pump Inhibitors (PPI)"},
    "omeprazole": {"code": "A02BC01", "class_4th": "A02B", "class_name": "Proton Pump Inhibitors (PPI)"},
    "telmisartan": {"code": "C09CA07", "class_4th": "C09C", "class_name": "Angiotensin II Receptor Blockers (ARB)"},
    "losartan": {"code": "C09CA01", "class_4th": "C09C", "class_name": "Angiotensin II Receptor Blockers (ARB)"},
    "atorvastatin": {"code": "C10AA05", "class_4th": "C10A", "class_name": "HMG-CoA Reductase Inhibitors (Statin)"},
    "rosuvastatin": {"code": "C10AA07", "class_4th": "C10A", "class_name": "HMG-CoA Reductase Inhibitors (Statin)"},
    "azithromycin": {"code": "J01FA10", "class_4th": "J01F", "class_name": "Macrolide Antibiotics"},
    "ciprofloxacin": {"code": "J01MA02", "class_4th": "J01M", "class_name": "Fluoroquinolone Antibiotics"},
    "metformin": {"code": "A10BA02", "class_4th": "A10B", "class_name": "Biguanide Antidiabetics"},
}

PATHWAY_PLAIN_LABELS: Dict[str, str] = {
    "cox1_platelet_aggregation": "Blood Clotting & Heart Protection (COX-1)",
    "gastric_mucosal_prostaglandins": "Stomach Protective Lining",
    "vitamin_k_clotting_factors": "Blood Clotting Cascade",
    "renal_afferent_efferent_tone": "Kidney Filter Blood Flow",
    "cyp3a4_cyp2c9": "Liver Drug Breakdown (CYP Enzymes)",
}


# ==============================================================================
# LAYER 2: DIRECTED BIOMEDICAL KNOWLEDGE GRAPH (NetworkX DiGraph) + 2-HOP BFS
# Models typed mechanistic pathways + patient-friendly causal explanations
# ==============================================================================

def build_biomedical_knowledge_graph() -> nx.DiGraph:
    """
    Constructs an in-memory Directed Biomedical Knowledge Graph (DiGraph) with
    typed mechanistic pathways, plain-English explanations, and regulatory citations.
    """
    G = nx.DiGraph()

    triplets = [
        # 1. Hemostasis & GI Bleeding Pathways (COX-1 + Vitamin K Antagonism + P2Y12)
        ("aspirin", "pathway:cox1_platelet_aggregation", {
            "relation": "protects_heart_via",
            "mechanism": "Irreversible acetylation of platelet COX-1",
            "citation": "WHO EML / CDSCO Monograph",
        }),
        ("ibuprofen", "pathway:cox1_platelet_aggregation", {
            "relation": "blocks_aspirin_binding",
            "mechanism": "Steric hindrance at COX-1 active site + gastric mucosal injury",
            "severity": "Major",
            "plain_summary": "Ibuprofen blocks Aspirin from protecting your heart and doubles the risk of stomach ulcers or bleeding.",
            "effect": "Reduces Aspirin's heart-protective antiplatelet effect and increases stomach bleeding risk.",
            "management": "Take Ibuprofen at least 2 hours after Aspirin, or ask your doctor about using Paracetamol instead.",
            "citation": "US FDA Safety Label / CDSCO",
        }),
        ("aceclofenac", "pathway:gastric_mucosal_prostaglandins", {
            "relation": "thins_stomach_lining",
            "mechanism": "COX-mediated depletion of cytoprotective gastric prostaglandins",
            "citation": "ICMR / CDSCO Clinical Guidelines",
        }),
        ("aspirin", "pathway:gastric_mucosal_prostaglandins", {
            "relation": "irritates_stomach_lining",
            "mechanism": "Direct topical mucosal irritation + systemic COX-1 inhibition",
            "severity": "Major",
            "plain_summary": "Taking two stomach-irritating pain/blood-thinning medicines together sharply raises the risk of stomach ulcers and internal bleeding.",
            "effect": "Synergistic peptic ulceration and upper gastrointestinal bleeding risk.",
            "management": "Avoid taking two NSAID/salicylate medicines together; ask your doctor if stomach-protecting medicine (PPI) is needed.",
            "citation": "WHO ATC / CDSCO",
        }),
        ("acenocoumarol", "pathway:vitamin_k_clotting_factors", {
            "relation": "slows_blood_clotting",
            "mechanism": "Inhibits VKORC1-dependent synthesis of clotting factors II, VII, IX, X",
            "citation": "CDSCO Anticoagulant Registry",
        }),
        ("warfarin", "pathway:vitamin_k_clotting_factors", {
            "relation": "slows_blood_clotting",
            "mechanism": "Inhibits VKORC1-dependent synthesis of clotting factors II, VII, IX, X",
            "citation": "WHO Model Formulary",
        }),
        ("aspirin", "pathway:vitamin_k_clotting_factors", {
            "relation": "thins_platelets_further",
            "mechanism": "Dual antiplatelet + coagulation cascade suppression",
            "severity": "Major",
            "plain_summary": "Combining a strong blood thinner with Aspirin thins your blood through two pathways at once, creating a high risk of serious bleeding.",
            "effect": "Markedly elevated risk of major stomach and internal bleeding.",
            "management": "Use together only if specifically prescribed by a cardiologist, with regular INR blood tests.",
            "citation": "ACC/AHA & CDSCO Guidelines",
        }),
        ("clopidogrel", "pathway:vitamin_k_clotting_factors", {
            "relation": "thins_platelets_further",
            "mechanism": "P2Y12 platelet inhibition combined with Vitamin K antagonism",
            "severity": "Major",
            "plain_summary": "Combining Clopidogrel with an oral blood thinner slows clotting in two ways at once, significantly increasing bleeding risk.",
            "effect": "Substantially elevated systemic bleeding risk.",
            "management": "Requires cardiologist supervision, regular INR monitoring, and stomach protection.",
            "citation": "WHO / CDSCO",
        }),

        # 2. Renal Hemodynamics (ARB + NSAID Kidney Blood Flow Pathway)
        ("telmisartan", "pathway:renal_afferent_efferent_tone", {
            "relation": "lowers_exit_pressure",
            "mechanism": "AT1 receptor blockade reduces efferent glomerular filtration pressure",
            "citation": "KDIGO / ICMR Hypertension Guidelines",
        }),
        ("losartan", "pathway:renal_afferent_efferent_tone", {
            "relation": "lowers_exit_pressure",
            "mechanism": "AT1 receptor blockade reduces efferent glomerular filtration pressure",
            "citation": "KDIGO / ICMR Hypertension Guidelines",
        }),
        ("ibuprofen", "pathway:renal_afferent_efferent_tone", {
            "relation": "narrows_entry_vessel",
            "mechanism": "Prostaglandin inhibition reduces renal afferent blood flow",
            "severity": "Moderate",
            "plain_summary": "Taking this blood pressure medicine with Ibuprofen squeezes blood flow through your kidneys from both ends, raising blood pressure and straining kidney function.",
            "effect": "Weakens blood pressure control and increases risk of sudden kidney strain, especially when dehydrated.",
            "management": "Monitor blood pressure and kidney function; ask your doctor if Paracetamol is a safer pain-relief option.",
            "citation": "CDSCO / KDIGO Renal Safety",
        }),
        ("aceclofenac", "pathway:renal_afferent_efferent_tone", {
            "relation": "narrows_entry_vessel",
            "mechanism": "Prostaglandin inhibition blunts ARB-mediated blood pressure reduction",
            "severity": "Moderate",
            "plain_summary": "Aceclofenac narrows kidney blood vessels and can cancel out your blood pressure medicine while putting extra strain on your kidneys.",
            "effect": "Reduced blood pressure control and potential kidney function decline.",
            "management": "Use the lowest effective dose for the shortest time and monitor blood pressure.",
            "citation": "CDSCO / KDIGO Renal Safety",
        }),
        ("diclofenac", "pathway:renal_afferent_efferent_tone", {
            "relation": "narrows_entry_vessel",
            "mechanism": "Prostaglandin inhibition reduces glomerular filtration pressure",
            "severity": "Moderate",
            "plain_summary": "Diclofenac reduces blood flow into the kidneys and works against your blood pressure medicine.",
            "effect": "Blunts blood pressure lowering and increases kidney strain risk.",
            "management": "Monitor blood pressure and stay hydrated; ask your doctor about non-NSAID pain relief.",
            "citation": "CDSCO / KDIGO Renal Safety",
        }),

        # 3. CYP3A4 / Hepatic Metabolism Pathways
        ("fluconazole", "enzyme:cyp3a4_cyp2c9", {
            "relation": "blocks_liver_breakdown",
            "mechanism": "Potent azole inhibition of hepatic CYP2C9 and CYP3A4 isoenzymes",
            "citation": "US FDA CYP450 Table / CDSCO",
        }),
        ("warfarin", "enzyme:cyp3a4_cyp2c9", {
            "relation": "cleared_by_liver_enzyme",
            "mechanism": "S-warfarin clearance depends directly on CYP2C9",
            "severity": "Major",
            "plain_summary": "Fluconazole blocks the liver enzyme that clears Warfarin, causing Warfarin to build up in your blood and increasing bleeding risk.",
            "effect": "Fluconazole spikes Warfarin blood levels and INR, causing severe bleeding.",
            "management": "Your doctor may need to lower your Warfarin dose and check INR every 48–72 hours.",
            "citation": "FDA Drug Label / WHO",
        }),
        ("atorvastatin", "enzyme:cyp3a4_cyp2c9", {
            "relation": "cleared_by_liver_enzyme",
            "mechanism": "CYP3A4-mediated hepatic statin clearance",
            "severity": "Moderate",
            "plain_summary": "Fluconazole slows down how your liver clears Atorvastatin, raising medicine levels and increasing the chance of muscle pain or weakness.",
            "effect": "Elevated statin levels increase the risk of muscle pain and myopathy.",
            "management": "Watch for unexplained muscle soreness or weakness and consult your doctor.",
            "citation": "CDSCO / FDA Statin Safety",
        }),
    ]

    for src, dst, attrs in triplets:
        G.add_node(src, node_type="pathway" if src.startswith(("pathway:", "enzyme:")) else "salt")
        G.add_node(dst, node_type="pathway" if dst.startswith(("pathway:", "enzyme:")) else "salt")
        G.add_edge(src, dst, **attrs)

    return G


BIOMEDICAL_KG = build_biomedical_knowledge_graph()


def run_2hop_bfs_reasoning(ingredient_names: List[str]) -> List[Dict[str, Any]]:
    """
    Executes bounded 2-Hop Breadth-First Search (BFS) across the Directed Biomedical
    Knowledge Graph to surface mechanistic drug-pathway-drug interactions with
    plain-English explanations, causal paths, and regulatory citations.
    """
    canon_map = {canonical_salt(n): n.strip().title() for n in ingredient_names if n and n.strip()}
    salts = list(canon_map.keys())
    if len(salts) < 2:
        return []

    findings: List[Dict[str, Any]] = []
    seen_pairs = set()

    for salt_a, salt_b in combinations(salts, 2):
        if salt_a not in BIOMEDICAL_KG or salt_b not in BIOMEDICAL_KG:
            continue

        pair_key = tuple(sorted([salt_a, salt_b]))
        if pair_key in seen_pairs:
            continue

        queue = deque([(salt_a, [salt_a])])
        visited = {salt_a}
        shared_pathways = []

        while queue:
            curr, path = queue.popleft()
            if len(path) > 2:
                continue
            for neighbor in BIOMEDICAL_KG.successors(curr):
                if neighbor not in visited:
                    visited.add(neighbor)
                    new_path = path + [neighbor]
                    if BIOMEDICAL_KG.nodes[neighbor].get("node_type") == "pathway":
                        if BIOMEDICAL_KG.has_edge(salt_b, neighbor):
                            shared_pathways.append(neighbor)
                    queue.append((neighbor, new_path))

        for target_node in shared_pathways:
            seen_pairs.add(pair_key)
            edge_a = BIOMEDICAL_KG.edges[salt_a, target_node]
            edge_b = BIOMEDICAL_KG.edges[salt_b, target_node]

            severity = edge_b.get("severity") or edge_a.get("severity") or "Moderate"
            effect = edge_b.get("effect") or edge_a.get("effect") or (
                f"Both {canon_map[salt_a]} and {canon_map[salt_b]} act on the same biological pathway."
            )
            management = edge_b.get("management") or edge_a.get("management") or (
                "Review concurrent therapy with prescribing physician and monitor clinical parameters."
            )
            citation = edge_b.get("citation") or edge_a.get("citation") or "WHO / CDSCO"

            raw_key = target_node.split(":", 1)[-1]
            pathway_label = PATHWAY_PLAIN_LABELS.get(raw_key, raw_key.replace("_", " ").title())

            plain_summary = edge_b.get("plain_summary") or edge_a.get("plain_summary") or (
                f"Both {canon_map[salt_a]} and {canon_map[salt_b]} affect {pathway_label} at the same time."
            )

            causal_chain = (
                f"{canon_map[salt_a]} ({edge_a['relation'].replace('_', ' ')}) "
                f"→ [{pathway_label}] ← "
                f"({edge_b['relation'].replace('_', ' ')}) {canon_map[salt_b]}"
            )

            findings.append({
                "ingredient_a": canon_map[salt_a],
                "ingredient_b": canon_map[salt_b],
                "severity": severity,
                "plain_summary": plain_summary,
                "interaction_description": (
                    f"{plain_summary} ({edge_a['mechanism']}; {edge_b['mechanism']}.)"
                ),
                "clinical_effect": effect,
                "management_information": management,
                "causal_path": causal_chain,
                "evidence_citation": citation,
                "source_name": f"MedSafe Knowledge Graph (2-Hop BFS | {citation})",
            })

    return findings


def detect_duplicate_ingredients_and_atc_classes(raw_names: List[str]) -> List[Dict[str, Any]]:
    """
    Two-level Therapeutic Duplication Engine:
      1. Exact Canonical Salt Duplication (e.g., Dolo 650 + Crocin -> both Paracetamol)
      2. WHO ATC 4th-Level Class Duplication (e.g., Ibuprofen [M01AE01] + Diclofenac [M01AB05] -> both M01A NSAIDs)
    """
    cleaned = [n.strip().title() for n in raw_names if n and n.strip()]
    canon_list = [canonical_salt(n) for n in cleaned]
    counts = Counter(canon_list)
    duplicates: List[Dict[str, Any]] = []

    for canon_name, count in counts.items():
        if count >= 2:
            display = canon_name.title()
            plain_msg = (
                f"You have {count} different brands containing {display}. Taking both together can cause an accidental double dose."
            )
            duplicates.append({
                "ingredient_a": display,
                "ingredient_b": f"{display} (Duplicate in {count} medicines)",
                "severity": "Major",
                "plain_summary": plain_msg,
                "interaction_description": (
                    f"Exact Salt Duplication: {display} is present in {count} prescribed medications simultaneously."
                ),
                "clinical_effect": (
                    f"Additive dose exposure to {display}, elevating organ toxicity or overdose risk "
                    f"(e.g., liver strain above 4g/day Paracetamol)."
                ),
                "management_information": (
                    "Check all medicine labels and avoid taking two brands with the same active ingredient unless prescribed."
                ),
                "evidence_citation": "WHO ATC / CDSCO Formulary",
                "source_name": "MedSafe WHO-ATC Duplication Engine",
            })

    unique_canons = list(dict.fromkeys(canon_list))
    atc_groups: Dict[str, List[tuple[str, str, str]]] = {}
    for c_salt in unique_canons:
        if c_salt in WHO_ATC_ONTOLOGY:
            meta = WHO_ATC_ONTOLOGY[c_salt]
            atc_groups.setdefault(meta["class_4th"], []).append(
                (c_salt.title(), meta["code"], meta["class_name"])
            )

    for class_4th, members in atc_groups.items():
        if len(members) >= 2:
            salt_set = {m[0].lower() for m in members}
            if salt_set.issubset({"aspirin", "acetylsalicylic acid", "clopidogrel"}):
                continue

            names_with_codes = ", ".join(f"{m[0]} [{m[1]}]" for m in members)
            class_label = members[0][2]
            plain_msg = (
                f"{members[0][0]} and {members[1][0]} belong to the same drug family ({class_label}). "
                f"Taking two medicines from the same family increases side effects without extra benefit."
            )
            duplicates.append({
                "ingredient_a": members[0][0],
                "ingredient_b": members[1][0],
                "severity": "Major",
                "plain_summary": plain_msg,
                "interaction_description": (
                    f"WHO ATC Class Duplication (Level-4 Group {class_4th} — {class_label}): "
                    f"Concurrent prescription of {names_with_codes}."
                ),
                "clinical_effect": (
                    f"Redundant pharmacological action within {class_label}, increasing cumulative side effects "
                    f"without added therapeutic benefit."
                ),
                "management_information": (
                    f"Consolidate to a single {class_label} medicine unless specifically intended by your doctor."
                ),
                "evidence_citation": f"WHO Collaborating Centre for Drug Statistics (ATC {class_4th})",
                "source_name": f"MedSafe WHO-ATC Ontology ({class_4th})",
            })

    return duplicates


def analyze_interactions_with_ai(ingredient_names: List[str]) -> List[AIInteractionItem]:
    if len(ingredient_names) < 2:
        return []

    prompt = f"""
    You are a clinical pharmacology safety checker.
    Analyze this list of active pharmaceutical ingredients being taken together: {", ".join(ingredient_names)}.
    Identify ALL clinically significant drug-drug interactions (especially Major or Moderate risks such as bleeding, hepatotoxicity, QT prolongation, serotonin syndrome, or additive toxicity).
    If there are no clinically significant interactions, return an empty list.
    """

    try:
        response = generate_with_key_rotation(
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=AIInteractionList,
                temperature=0.1,
            ),
        )
        parsed = AIInteractionList.model_validate_json(response.text)
        return parsed.interactions
    except Exception:
        return []


@router.post("/check", response_model=InteractionCheckResponse)
def check_drug_interactions(payload: InteractionCheckRequest, db: Session = Depends(get_db)):
    medicines = db.query(MedicineBrand).filter(MedicineBrand.id.in_(payload.medicine_ids)).all()
    if not medicines:
        raise HTTPException(status_code=404, detail="No matching medicines found for the provided IDs.")

    all_ing_names = []
    ingredient_map = {}
    for med in medicines:
        for ing in med.ingredients:
            all_ing_names.append(ing.name)
            ingredient_map[ing.id] = ing.name

    interactions_found = [
        InteractionFinding(
            ingredient_a=dup["ingredient_a"],
            ingredient_b=dup["ingredient_b"],
            severity=dup["severity"],
            interaction_description=dup["interaction_description"],
            clinical_effect=dup["clinical_effect"],
            management_information=dup["management_information"],
            source_name=dup["source_name"],
        )
        for dup in detect_duplicate_ingredients_and_atc_classes(all_ing_names)
    ]

    ingredient_list = list(ingredient_map.keys())
    for i in range(len(ingredient_list)):
        for j in range(i + 1, len(ingredient_list)):
            id_a = min(ingredient_list[i], ingredient_list[j])
            id_b = max(ingredient_list[i], ingredient_list[j])

            match = db.query(DrugInteraction).filter_by(
                ingredient_a_id=id_a,
                ingredient_b_id=id_b
            ).first()

            if match:
                interactions_found.append(
                    InteractionFinding(
                        ingredient_a=ingredient_map[id_a],
                        ingredient_b=ingredient_map[id_b],
                        severity=match.severity,
                        interaction_description=match.interaction_description,
                        clinical_effect=match.clinical_effect,
                        management_information=match.management_information,
                        source_name=match.source_name
                    )
                )

    unique_names = list(set(ingredient_map.values()))
    existing_pairs = {
        tuple(sorted([canonical_salt(f.ingredient_a), canonical_salt(f.ingredient_b)]))
        for f in interactions_found
    }
    for kg_hit in run_2hop_bfs_reasoning(unique_names):
        pair_key = tuple(sorted([canonical_salt(kg_hit["ingredient_a"]), canonical_salt(kg_hit["ingredient_b"])]))
        if pair_key not in existing_pairs:
            existing_pairs.add(pair_key)
            interactions_found.append(
                InteractionFinding(
                    ingredient_a=kg_hit["ingredient_a"],
                    ingredient_b=kg_hit["ingredient_b"],
                    severity=kg_hit["severity"],
                    interaction_description=kg_hit["interaction_description"],
                    clinical_effect=kg_hit["clinical_effect"],
                    management_information=kg_hit["management_information"],
                    source_name=kg_hit["source_name"],
                )
            )

    if not interactions_found and len(unique_names) >= 2:
        for ai_item in analyze_interactions_with_ai(unique_names):
            interactions_found.append(
                InteractionFinding(
                    ingredient_a=ai_item.ingredient_a,
                    ingredient_b=ai_item.ingredient_b,
                    severity=ai_item.severity,
                    interaction_description=ai_item.interaction_description,
                    clinical_effect=ai_item.clinical_effect,
                    management_information=ai_item.management_information,
                    source_name="MedSafe Clinical AI Analyzer"
                )
            )

    return InteractionCheckResponse(
        has_interactions=len(interactions_found) > 0,
        interactions=interactions_found
    )


class RegimenCheckRequest(BaseModel):
    active_ingredients: List[str]


@router.post("/check-regimen")
def check_combined_regimen(payload: RegimenCheckRequest, db: Session = Depends(get_db)):
    # 1. Exact Salt + WHO ATC 4th-Level Therapeutic Class Duplication Engine
    found_interactions = detect_duplicate_ingredients_and_atc_classes(payload.active_ingredients)

    # 2. PostgreSQL Structured Pairwise Lookup
    unique_names_lower = list({name.strip().lower() for name in payload.active_ingredients if name.strip()})
    ingredients = db.query(ActiveIngredient).filter(
        func.lower(ActiveIngredient.name).in_(unique_names_lower)
    ).all()

    for ing1, ing2 in combinations(ingredients, 2):
        id_a, id_b = sorted([ing1.id, ing2.id])
        interaction = db.query(DrugInteraction).filter_by(
            ingredient_a_id=id_a,
            ingredient_b_id=id_b
        ).first()

        if interaction:
            found_interactions.append({
                "ingredient_a": ing1.name,
                "ingredient_b": ing2.name,
                "severity": interaction.severity,
                "plain_summary": interaction.interaction_description,
                "interaction_description": interaction.interaction_description,
                "clinical_effect": interaction.clinical_effect,
                "management_information": interaction.management_information,
                "source_name": interaction.source_name or "MedSafe PostgreSQL Registry",
            })

    # 3. Deterministic 2-Hop BFS Traversal on Directed Biomedical Knowledge Graph
    unique_clean_names = list({name.strip().title() for name in payload.active_ingredients if name.strip()})
    existing_pairs = {
        tuple(sorted([canonical_salt(f["ingredient_a"]), canonical_salt(f["ingredient_b"])]))
        for f in found_interactions
    }
    for kg_hit in run_2hop_bfs_reasoning(unique_clean_names):
        pair_key = tuple(sorted([canonical_salt(kg_hit["ingredient_a"]), canonical_salt(kg_hit["ingredient_b"])]))
        if pair_key not in existing_pairs:
            existing_pairs.add(pair_key)
            found_interactions.append(kg_hit)

    # 4. LLM Clinical Fallback ONLY for unseeded novel pairs
    if not found_interactions and len(unique_clean_names) >= 2:
        for ai_item in analyze_interactions_with_ai(unique_clean_names):
            found_interactions.append({
                "ingredient_a": ai_item.ingredient_a,
                "ingredient_b": ai_item.ingredient_b,
                "severity": ai_item.severity,
                "plain_summary": ai_item.interaction_description,
                "interaction_description": ai_item.interaction_description,
                "clinical_effect": ai_item.clinical_effect,
                "management_information": ai_item.management_information,
                "source_name": "MedSafe Clinical AI Analyzer",
            })

    safety_status = (
        "Danger - Major Interaction"
        if any(i["severity"].lower() == "major" for i in found_interactions)
        else ("Caution - Moderate Interaction" if found_interactions else "Safe")
    )

    return {
        "total_ingredients_checked": len(unique_clean_names),
        "total_interactions_found": len(found_interactions),
        "safety_status": safety_status,
        "interactions": found_interactions
    }