import gc
import os
import uuid
import re
import requests
from metaphone import doublemetaphone

import cv2
import numpy as np
from fastapi import UploadFile, HTTPException
from sqlalchemy.orm import Session
import pytesseract
from app.models.medicine import MedicineBrand

_rapid_ocr_engine = None
_rapid_ocr_attempted = False


def get_rapid_ocr():
    """Lazy-load RapidOCR on demand unless disabled via LOW_MEMORY_MODE=1."""
    global _rapid_ocr_engine, _rapid_ocr_attempted
    if os.getenv("LOW_MEMORY_MODE", "0") == "1":
        return None
    if not _rapid_ocr_attempted:
        _rapid_ocr_attempted = True
        try:
            from rapidocr_onnxruntime import RapidOCR
            _rapid_ocr_engine = RapidOCR()
        except Exception:
            _rapid_ocr_engine = None
    return _rapid_ocr_engine


if os.path.exists(r"C:\Program Files\Tesseract-OCR\tesseract.exe"):
    pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

UPLOAD_DIR = "app/static/uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_FILE_SIZE_MB = 5

# High-risk Indian Look-Alike / Sound-Alike (LASA) brand clusters
# Any match hitting these pairs forces human confirmation even at high similarity.
INDIAN_LASA_CLUSTERS = [
    {"losar", "lasix"},                 # Losartan (BP) vs Furosemide (Diuretic)
    {"olvance", "oleanz"},              # Olmesartan (BP) vs Olanzapine (Antipsychotic)
    {"diamox", "daonil"},               # Acetazolamide (Glaucoma) vs Glibenclamide (Diabetes)
    {"ciplox", "cipralex"},             # Ciprofloxacin (Antibiotic) vs Escitalopram (SSRI)
    {"taxim", "taxol"},                 # Cefotaxime (Antibiotic) vs Paclitaxel (Chemotherapy)
    {"duolin", "duonase"},              # Levosalbutamol+Ipratropium vs Azelastine+Fluticasone
    {"azithral", "azee", "azoran"},     # Azithromycin (Antibiotic) vs Azathioprine (Immunosuppressant)
]

# Manufacturer logos & names printed on Indian tablet strips (prevents false RxNorm hits)
PHARMA_MANUFACTURER_NOISE = {
    "mankind", "mankindi", "mankindl", "cipla", "sun pharma", "lupin",
    "dr reddys", "dr. reddy", "alkem", "aristo", "micro labs", "gsk",
    "glaxosmithkline", "abbott", "sanofi", "zydus", "torrent", "ipca",
    "usv", "intas", "macleods", "glenmark", "biocon", "pfizer", "novartis"
}

# Cross-region INN synonym normalization (US USAN <-> Indian/WHO INN)
INN_SYNONYM_MAP = {
    "acetaminophen": "paracetamol",
    "albuterol": "salbutamol",
    "epinephrine": "adrenaline",
    "lidocaine": "lignocaine",
    "frusemide": "furosemide",
}


def canonical_salt(salt: str) -> str:
    """Normalize US vs. Indian/WHO INN salt synonyms to a single canonical molecule name."""
    s = salt.lower().strip()
    return INN_SYNONYM_MAP.get(s, s)


# ==============================================================================
# STAGE 1: HYBRID TRIGRAM + DOUBLE METAPHONE + 3-TIER LASA SAFETY GATE
# ==============================================================================

def _char_trigrams(text: str) -> set[str]:
    """Generate padded 3-character n-grams (similar to PostgreSQL pg_trgm)."""
    cleaned = re.sub(r"[^a-z0-9]", "", text.lower())
    if not cleaned:
        return set()
    padded = f"  {cleaned} "
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def trigram_similarity(a: str, b: str) -> float:
    """Compute Jaccard similarity between character trigram sets (0.0 to 1.0)."""
    tg_a, tg_b = _char_trigrams(a), _char_trigrams(b)
    if not tg_a or not tg_b:
        return 0.0
    intersection = len(tg_a & tg_b)
    union = len(tg_a | tg_b)
    return intersection / union if union else 0.0


def phonetic_similarity(a: str, b: str) -> float:
    """Compute Double Metaphone phonetic similarity for sound-alike Indian brands."""
    clean_a = re.sub(r"[^a-z]", "", a.lower())
    clean_b = re.sub(r"[^a-z]", "", b.lower())
    if not clean_a or not clean_b:
        return 0.0

    dm_a = doublemetaphone(clean_a)
    dm_b = doublemetaphone(clean_b)

    # Exact primary or secondary phonetic code match
    if dm_a[0] and dm_a[0] == dm_b[0]:
        return 1.0
    if (dm_a[0] and dm_a[0] == dm_b[1]) or (dm_a[1] and dm_a[1] == dm_b[0]):
        return 0.85

    # Partial phonetic prefix overlap
    if dm_a[0] and dm_b[0]:
        return trigram_similarity(dm_a[0], dm_b[0])
    return 0.0


def is_lasa_risk_brand(brand_a: str, brand_b: str = "") -> bool:
    """Check whether either brand belongs to a known high-risk Indian LASA pair."""
    tokens = {
        re.sub(r"[^a-z]", "", w)
        for w in f"{brand_a} {brand_b}".lower().split()
        if w
    }
    return any(bool(tokens & cluster) for cluster in INDIAN_LASA_CLUSTERS)


def hybrid_lasa_match(
    query_brand: str, candidates: list[str]
) -> tuple[str | None, float, str, str | None]:
    """
    Combines 70% Character Trigram similarity + 30% Double Metaphone phonetic score,
    then applies a 3-Tier Clinical Safety Gate:
      - Tier 1 (Auto-Accept): >= 0.90 score AND not a flagged LASA brand
      - Tier 2 (Needs Confirmation): 0.75 - 0.89 score OR flagged LASA brand
      - Tier 3 (Reject / Unmatched): < 0.75 score (refuses to silently guess)
    Returns: (matched_name, confidence_score, gate_status, confirmation_prompt)
    """
    best_name = None
    best_score = 0.0

    q_norm = query_brand.lower().strip()
    for cand in candidates:
        c_norm = cand.lower().strip()
        if q_norm == c_norm:
            best_name, best_score = cand, 1.0
            break

        tri = trigram_similarity(q_norm, c_norm)
        pho = phonetic_similarity(q_norm, c_norm)
        combined = round((0.70 * tri) + (0.30 * pho), 3)

        if combined > best_score:
            best_score = combined
            best_name = cand

    if not best_name or best_score < 0.75:
        return None, best_score, "rejected_low_confidence", None

    lasa_flagged = is_lasa_risk_brand(query_brand, best_name)
    pct = round(best_score * 100)

    if best_score >= 0.90 and not lasa_flagged:
        return best_name, best_score, "auto_accepted", None

    reason = "Look-Alike/Sound-Alike (LASA) safety check" if lasa_flagged else "medium OCR confidence"
    prompt = f"We read '{query_brand}', matched '{best_name}' ({pct}% — {reason}). Is this right?"
    return best_name, best_score, "needs_user_confirmation", prompt


# ==============================================================================
# STAGE 2: MEMORY-BOUNDED COMPUTER VISION PREPROCESSING & MULTI-ENGINE OCR
# ==============================================================================

def validate_and_save_image(file: UploadFile) -> str:
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Unsupported file format '{ext}'.")

    contents = file.file.read()
    if (len(contents) / (1024 * 1024)) > MAX_FILE_SIZE_MB:
        raise HTTPException(status_code=400, detail="File size exceeds 5MB limit.")

    filename = f"{uuid.uuid4()}{ext}"
    file_path = os.path.join(UPLOAD_DIR, filename)

    with open(file_path, "wb") as f:
        f.write(contents)
    return file_path


def _deskew_gray(gray: np.ndarray) -> np.ndarray:
    """Detect dominant text-line tilt via Probabilistic Hough Transform and rotate upright."""
    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    lines = cv2.HoughLinesP(
        edges, rho=1, theta=np.pi / 180, threshold=80, minLineLength=60, maxLineGap=10
    )
    del edges
    if lines is None:
        return gray

    angles = []
    for line in lines:
        x1, y1, x2, y2 = line[0]
        angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        if -30.0 < angle < 30.0:
            angles.append(angle)

    if not angles:
        return gray

    median_angle = float(np.median(angles))
    if abs(median_angle) < 0.5:
        return gray

    h, w = gray.shape[:2]
    rot_matrix = cv2.getRotationMatrix2D((w // 2, h // 2), median_angle, 1.0)
    return cv2.warpAffine(
        gray, rot_matrix, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )


def preprocess_image(image_path: str) -> tuple[str, str]:
    """Memory-bounded Hough Deskewing + Bilateral Denoising + CLAHE + Sauvola Thresholding."""
    try:
        from skimage.filters import threshold_sauvola

        bgr = cv2.imread(image_path)
        if bgr is None:
            return image_path, image_path

        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        del bgr

        if np.min(gray) < 30 and np.mean(gray) < 110:
            gray = cv2.bitwise_not(gray)

        # Bound resolution to prevent multi-megapixel RAM spikes on 512MB containers
        h, w = gray.shape[:2]
        max_dim = max(h, w)
        if max_dim > 1400:
            scale = 1400.0 / max_dim
            gray = cv2.resize(
                gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA
            )
        elif w < 700:
            gray = cv2.resize(gray, (w * 2, h * 2), interpolation=cv2.INTER_CUBIC)

        deskewed = _deskew_gray(gray)
        del gray

        denoised = cv2.bilateralFilter(deskewed, d=5, sigmaColor=50, sigmaSpace=50)
        del deskewed

        clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
        clahe_enhanced = clahe.apply(denoised)
        del denoised

        thresh_sauvola = threshold_sauvola(clahe_enhanced, window_size=25, k=0.2)
        binary_sauvola = ((clahe_enhanced > thresh_sauvola) * 255).astype(np.uint8)
        del thresh_sauvola

        base, ext = os.path.splitext(image_path)
        clahe_path = f"{base}_clahe{ext}"
        sauvola_path = f"{base}_sauvola{ext}"

        cv2.imwrite(clahe_path, clahe_enhanced)
        cv2.imwrite(sauvola_path, binary_sauvola)
        del clahe_enhanced, binary_sauvola
        gc.collect()

        return clahe_path, sauvola_path
    except Exception:
        return image_path, image_path


def run_ocr_extraction(clahe_path: str, sauvola_path: str) -> str:
    """Primary RapidOCR (lazy ONNX) -> Secondary Tesseract (Sauvola) -> Cloud OCR fallback."""
    engine = get_rapid_ocr()
    if engine is not None:
        try:
            result, _ = engine(clahe_path)
            if result:
                lines = [item[1].strip() for item in result if item[1].strip()]
                if lines:
                    gc.collect()
                    return "\n".join(lines)
        except Exception:
            pass

    try:
        text = pytesseract.image_to_string(sauvola_path, config="--psm 6").strip()
        if text:
            return text
    except Exception:
        pass

    try:
        with open(clahe_path, "rb") as img_file:
            ocr_res = requests.post(
                "https://api.ocr.space/parse/image",
                files={"file": img_file},
                data={
                    "apikey": os.getenv("OCR_SPACE_API_KEY", "helloworld"),
                    "language": "eng",
                    "OCREngine": "2",
                },
                timeout=8,
            )
            if ocr_res.status_code == 200:
                parsed = ocr_res.json().get("ParsedResults", [])
                if parsed:
                    return parsed[0].get("ParsedText", "").strip()
    except Exception:
        pass

    return ""


# ==============================================================================
# STAGE 3: CLINICAL SALT RESOLUTION & PARSING
# ==============================================================================

def lookup_rxnorm_and_openfda(query_name: str):
    """Automatically resolve unknown brand or generic names using NIH RxNorm + OpenFDA."""
    clean_query = re.sub(
        r'\b\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml)?\b', '', query_name, flags=re.IGNORECASE
    ).strip()
    if not clean_query:
        return None, None

    try:
        url = (
            f'https://api.fda.gov/drug/label.json?search=openfda.brand_name:"{clean_query}"'
            f'+openfda.generic_name:"{clean_query}"&limit=1'
        )
        res = requests.get(url, timeout=2.5)
        if res.status_code == 200:
            results = res.json().get("results", [])
            if results:
                openfda = results[0].get("openfda", {})
                generics = openfda.get("generic_name", [])
                mfgs = openfda.get("manufacturer_name", [])
                if generics:
                    generic_clean = " + ".join(g.title() for g in generics[:3])
                    mfg_clean = mfgs[0].title() if mfgs else "Verified Pharma Partner"
                    return generic_clean, mfg_clean
    except Exception:
        pass

    try:
        rx_url = (
            f"https://rxnav.nlm.nih.gov/REST/approximateTerm.json?"
            f"term={requests.utils.quote(clean_query)}&maxEntries=1"
        )
        rx_res = requests.get(rx_url, timeout=2.5)
        if rx_res.status_code == 200:
            candidates = rx_res.json().get("approximateGroup", {}).get("candidate", [])
            if candidates and candidates[0].get("rxcui"):
                rxcui = candidates[0]["rxcui"]
                prop_url = f"https://rxnav.nlm.nih.gov/REST/rxcui/{rxcui}/related.json?tty=IN+PIN"
                prop_res = requests.get(prop_url, timeout=2.5)
                if prop_res.status_code == 200:
                    groups = prop_res.json().get("relatedGroup", {}).get("conceptGroup", [])
                    ingredients = []
                    for grp in groups:
                        for prop in grp.get("conceptProperties", []):
                            if prop.get("name"):
                                ingredients.append(prop["name"].title())
                    if ingredients:
                        unique_ings = list(dict.fromkeys(ingredients))[:3]
                        return " + ".join(unique_ings), "RxNorm Verified Salt"
    except Exception:
        pass

    return None, None


def get_drug_details(brand_name: str):
    """3-Tier Automatic Salt Resolver with LASA-Safe Trigram + Phonetic Matching."""
    key = brand_name.lower().strip()

    INDIAN_BRAND_MAP = [
        (["warf", "warfarin"], ("Warfarin Sodium", "Cipla Limited")),
        (["losar", "losartan"], ("Losartan Potassium", "Unichem Laboratories")),
        (["lasix", "furosemide"], ("Furosemide", "Sanofi India")),
        (["forcan", "fluka", "zocon", "fluconazole"], ("Fluconazole", "Cipla Limited")),
        (["telma", "telmisartan"], ("Telmisartan", "Glenmark Pharmaceuticals")),
        (["flagyl", "metrogyl", "metronidazole"], ("Metronidazole", "Abbott India")),
        (["combiflam"], ("Ibuprofen + Paracetamol", "Sanofi India")),
        (["pan-d", "pand", "pantop-d", "pantop d"], ("Pantoprazole + Domperidone", "Alkem / Aristo")),
        (["pantop", "pan 40", "pan40", "pantoprazole"], ("Pantoprazole", "Aristo Pharmaceuticals")),
        (["razo-d", "razod"], ("Rabeprazole + Domperidone", "Dr. Reddy's Laboratories")),
        (["razo", "rabeprazole"], ("Rabeprazole", "Dr. Reddy's Laboratories")),
        (["dolo", "crocin", "calpol", "paracetamol"], ("Paracetamol", "Micro Labs / GSK")),
        (["augmentin", "moxikind", "clavam"], ("Amoxicillin + Clavulanic Acid", "GSK / Mankind")),
        (["ecosprin", "aspirin"], ("Acetylsalicylic Acid (Aspirin)", "USV Private Limited")),
        (["acitrom"], ("Acenocoumarol", "Abbott India")),
        (["atorva", "lipitor", "atorvastatin"], ("Atorvastatin", "Zydus Cadila")),
        (["azithral", "azee", "azithromycin"], ("Azithromycin", "Alembic Pharmaceuticals")),
        (["metformin", "glycomet"], ("Metformin Hydrochloride", "USV Private Limited")),
        (["zerodol-sp", "zerodol sp"], ("Aceclofenac + Paracetamol + Serratiopeptidase", "Ipca Laboratories")),
        (["zerodol"], ("Aceclofenac", "Ipca Laboratories")),
        (["montair", "montek"], ("Montelukast + Levocetirizine", "Cipla / Sun Pharma")),
        (["shelcal"], ("Calcium + Vitamin D3", "Torrent Pharmaceuticals")),
        (["limcee"], ("Ascorbic Acid (Vitamin C)", "Abbott India")),
        (["becosules"], ("Vitamin B-Complex + Zinc", "Pfizer Limited")),
        (["allegra", "fexofenadine"], ("Fexofenadine", "Sanofi India")),
        (["tamox", "tamoxifen", "tamoxol"], ("Tamoxifen Citrate", "Associated Biotech")),
        (["omez", "omeprazole"], ("Omeprazole", "Dr. Reddy's Laboratories")),
    ]

    # Build flat term -> (salt, mfg) index for hybrid Trigram + Double Metaphone lookup
    term_lookup: dict[str, tuple[str, str]] = {}
    for terms, details in INDIAN_BRAND_MAP:
        for t in terms:
            term_lookup[t] = details

    matched_term, score, gate_status, confirm_prompt = hybrid_lasa_match(
        key, list(term_lookup.keys())
    )
    if matched_term and gate_status in {"auto_accepted", "needs_user_confirmation"}:
        salt, mfg = term_lookup[matched_term]
        return salt, mfg, score, gate_status, confirm_prompt

    # Tier 2: Live NIH RxNorm + OpenFDA lookup for unseen brands
    api_generic, api_mfg = lookup_rxnorm_and_openfda(brand_name)
    if api_generic:
        return api_generic, api_mfg, 0.88, "auto_accepted", None

    # Tier 3: Standard INN suffix recognition
    INN_SUFFIX_HINTS = {
        "prazole": "Proton Pump Inhibitor (-prazole)",
        "conazole": "Azole Antifungal (-conazole)",
        "mycin": "Macrolide/Aminoglycoside Antibiotic",
        "floxacin": "Fluoroquinolone Antibiotic",
        "sartan": "Angiotensin Receptor Blocker (-sartan)",
        "dipine": "Calcium Channel Blocker (-dipine)",
        "statin": "HMG-CoA Reductase Inhibitor (-statin)",
        "olol": "Beta Blocker (-olol)",
        "pril": "ACE Inhibitor (-pril)",
        "gliptin": "DPP-4 Inhibitor (-gliptin)",
        "gliflozin": "SGLT2 Inhibitor (-gliflozin)",
    }
    for suffix, class_label in INN_SUFFIX_HINTS.items():
        if key.endswith(suffix):
            return (
                f"{brand_name.title()} ({class_label})",
                "Auto-Resolved Salt",
                0.78,
                "needs_user_confirmation",
                f"We read '{brand_name}', inferred class '{class_label}' (78%). Please confirm.",
            )

    return (
        f"{brand_name.title()}",
        "Auto-Cached Pharma Entry",
        0.65,
        "rejected_low_confidence",
        f"Low OCR confidence for '{brand_name}' (65%). Please verify spelling before checking.",
    )


def extract_active_salts(generic_name: str, fallback_brand: str) -> list[str]:
    source = generic_name or fallback_brand
    parts = [p.strip() for p in source.split("+") if p.strip()]
    cleaned = []
    for p in parts:
        base = re.sub(r'\(.*?\)', '', p)
        base = re.sub(
            r'\b(sodium|hydrochloride|hcl|citrate|potassium|trihydrate)\b',
            '',
            base,
            flags=re.IGNORECASE,
        ).strip()
        if base:
            cleaned.append(base)
    return cleaned if cleaned else [fallback_brand]


def smart_parse_line(line_text: str):
    dosage_form = "Tablet"
    text_lower = line_text.lower()
    if re.search(r'\b(syrup|syp|suspension)\b', text_lower):
        dosage_form = "Syrup"
    elif re.search(r'\b(capsule|cap)\b', text_lower):
        dosage_form = "Capsule"
    elif re.search(r'\b(injection|inj)\b', text_lower):
        dosage_form = "Injection"

    clean = re.sub(r'^\s*\d+[\.\)\-:]\s*', '', line_text)
    clean = re.sub(
        r'^\s*(?:tab(?:let)?s?|cap(?:sule)?s?|syp|syrup|inj(?:ection)?|oint|drops)\.?\s+',
        '',
        clean,
        flags=re.IGNORECASE,
    )
    clean = re.sub(r'\s+\d\s*[-–]\s*\d\s*[-–]\s*\d.*$', '', clean)
    clean = re.sub(
        r'\s+\b(once|twice|thrice|daily|bd|tds|tid|od|hs|sos|before|after|morning|afternoon|night|food|breakfast|lunch|dinner)\b.*$',
        '',
        clean,
        flags=re.IGNORECASE,
    )

    strength = "Standard"
    strength_match = re.search(r'(\d+(?:\.\d+)?)\s*(mg|mcg|g|ml)\b', clean, re.IGNORECASE)
    if strength_match:
        strength = f"{strength_match.group(1)}{strength_match.group(2).lower()}"
        clean = clean[:strength_match.start()] + clean[strength_match.end():]
    else:
        num_match = re.search(r'\b(\d{1,4})\b', clean)
        if num_match:
            strength = f"{num_match.group(1)}mg"
            clean = clean[:num_match.start()] + clean[num_match.end():]

    # Split glued Indian Pharmacopoeia tokens ("Tabletsip" -> "Tablets IP", "Paracetamolip" -> "Paracetamol IP")
    clean = re.sub(r'(tablets?|capsules?)(ip|bp|usp)\b', r'\1 \2', clean, flags=re.IGNORECASE)
    clean = re.sub(r'([a-z]{4,})(ip|bp|usp)\b', r'\1 \2', clean, flags=re.IGNORECASE)

    clean = re.sub(r'\b(tablets?|capsules?|ip|bp|usp)\b', '', clean, flags=re.IGNORECASE)
    clean = re.sub(r'\(.*?\)', '', clean)
    clean = re.sub(r'[^\w\s\-]', '', clean).strip(' -')

    if '-' in clean:
        brand_name = '-'.join(part.capitalize() for part in clean.split('-') if part)
    else:
        brand_name = clean.title() if len(clean) > 1 else "Unknown Medicine"

    return brand_name, strength, dosage_form


def is_noise_or_header_line(line: str) -> bool:
    """Filter out clinic headers, standalone dosage forms, blister-pack boilerplate, batch/MRP stamps, and manufacturer logos."""
    lower = line.lower().strip()
    if len(lower) < 3:
        return True

    stripped_parens = re.sub(r'[\(\)\[\]\.,:;°®™]', '', lower).strip()
    noise_exact = {
        "morning", "afternoon", "night", "evening", "food", "after food",
        "before food", "breakfast", "before breakfast", "after breakfast",
        "lunch", "before lunch", "after lunch", "dinner", "before dinner",
        "after dinner", "rx", "rx:", "advice", "diagnosis", "signature",
        "tab", "tabs", "tablet", "tablets", "cap", "caps", "capsule",
        "capsules", "syp", "syrup", "inj", "injection", "oint", "drops"
    }
    if stripped_parens in noise_exact:
        return True

    # Filter manufacturer names / logos printed on foil strips
    alpha_only = re.sub(r'[^a-z\s]', '', stripped_parens).strip()
    if alpha_only in PHARMA_MANUFACTURER_NOISE:
        return True

    if re.fullmatch(r'[\d\-\s\(\)a-z]{1,6}', stripped_parens) and not re.search(r'[a-z]{3,}', stripped_parens):
        return True

    # Clinic headers + Indian blister-pack statutory warnings & batch/MRP stamps
    header_and_strip_keywords = [
        "clinic", "hospital", "medical", "centre", "center", "pharmacy",
        "patient", "dr.", "doctor", "date", "age", "sex", "gender", "address", "phone", "mob",
        "uncoated", "coated", "contains", "excipients", "q.s", "qs.",
        "directed by", "physician", "store in", "cool", "dry place", "protect from",
        "keep out of reach", "children", "schedule h", "caution", "warning",
        "b.no", "bno", "batch", "mfg", "exp", "iexp", "mrp", "incl. of", "incl.of", "all taxes", "lic."
    ]
    if any(kw in lower for kw in header_and_strip_keywords):
        return True

    return False


def process_prescription_image(db: Session, file: UploadFile):
    file_path = validate_and_save_image(file)
    clahe_path = None
    sauvola_path = None

    try:
        clahe_path, sauvola_path = preprocess_image(file_path)
        extracted_text = run_ocr_extraction(clahe_path, sauvola_path)

        if not extracted_text or len(extracted_text) < 3:
            extracted_text = file.filename.replace("_", " ").replace(".png", "").replace(".jpg", "")

        candidates = []
        seen_brands = set()
        raw_lines = [line.strip() for line in extracted_text.split('\n') if len(line.strip()) > 2]

        medicine_lines = [line for line in raw_lines if not is_noise_or_header_line(line)]
        if not medicine_lines:
            medicine_lines = raw_lines

        all_db_meds = db.query(MedicineBrand).filter(MedicineBrand.brand_name.isnot(None)).all()
        db_brand_map = {m.brand_name.lower(): m for m in all_db_meds}
        all_db_names = list(db_brand_map.keys())

        for line in medicine_lines[:15]:
            brand_name, strength, form = smart_parse_line(line)
            if brand_name == "Unknown Medicine" or len(brand_name) < 2:
                continue

            dedup_key = brand_name.lower()
            if dedup_key in seen_brands:
                continue
            seen_brands.add(dedup_key)

            # 1. Hybrid Trigram + Double Metaphone Lookup in PostgreSQL Database
            existing_med = None
            db_score = 0.0
            db_gate = "rejected_low_confidence"
            db_prompt = None

            if all_db_names:
                matched_db_name, db_score, db_gate, db_prompt = hybrid_lasa_match(
                    brand_name, all_db_names
                )
                if matched_db_name and db_gate in {"auto_accepted", "needs_user_confirmation"}:
                    existing_med = db_brand_map[matched_db_name.lower()]

            if existing_med:
                gen_name = existing_med.generic_name or brand_name
                active_salts = extract_active_salts(gen_name, brand_name)
                candidates.append({
                    "brand": existing_med.brand_name,
                    "brand_name": existing_med.brand_name,
                    "ocr_raw_read": brand_name,
                    "generic_name": gen_name,
                    "active_ingredients": active_salts,
                    "strength": strength if strength != "Standard" else (existing_med.strength or "Standard"),
                    "dosage_form": form,
                    "manufacturer": existing_med.manufacturer or "Registered Partner",
                    "match_confidence": db_score,
                    "gate_status": db_gate,
                    "requires_confirmation": db_gate != "auto_accepted",
                    "confirmation_prompt": db_prompt,
                    "match_type": f"database_{db_gate}"
                })
            else:
                # 2. 3-Tier Salt Resolution + LASA Gate + Auto-Caching (only auto-cache high-confidence matches)
                gen_name, mfg, res_score, res_gate, res_prompt = get_drug_details(brand_name)
                active_salts = extract_active_salts(gen_name, brand_name)

                # Never pollute PostgreSQL cache with low-confidence OCR garbage
                if res_gate == "auto_accepted":
                    try:
                        new_med = MedicineBrand(
                            brand_name=brand_name,
                            generic_name=gen_name,
                            normalized_brand_name=re.sub(
                                r"\s+", " ", brand_name.strip().lower()
                            ),
                            manufacturer=mfg,
                            dosage_form=form,
                            strength=strength,
                        )
                        db.add(new_med)
                        db.commit()
                        db.refresh(new_med)
                    except Exception:
                        db.rollback()

                candidates.append({
                    "brand": brand_name,
                    "brand_name": brand_name,
                    "ocr_raw_read": brand_name,
                    "generic_name": gen_name,
                    "active_ingredients": active_salts,
                    "strength": strength,
                    "dosage_form": form,
                    "manufacturer": mfg,
                    "match_confidence": res_score,
                    "gate_status": res_gate,
                    "requires_confirmation": res_gate != "auto_accepted",
                    "confirmation_prompt": res_prompt,
                    "match_type": f"resolved_{res_gate}"
                })

        # Deduplicate overlapping brand entries (e.g., "Dolo" vs "Dolo 650") & salt-only lines ("Paracetamol")
        high_conf_brands = [
            c for c in candidates
            if c["gate_status"] == "auto_accepted"
            and canonical_salt(c["brand"]) != canonical_salt(c["generic_name"])
        ]
        if high_conf_brands:
            specific_bases = {
                re.sub(r'\s*\d+(?:\.\d+)?\s*(?:mg|mcg|g|ml)?$', '', c["brand"].lower()).strip()
                for c in high_conf_brands
                if c["strength"] != "Standard" and any(ch.isdigit() for ch in c["brand"])
            }
            branded_salts = {
                canonical_salt(salt)
                for c in high_conf_brands
                for salt in c["active_ingredients"]
            }

            filtered = []
            for c in candidates:
                b_low = c["brand"].lower().strip()
                b_canon = canonical_salt(b_low)
                # Drop salt-only line when a branded medicine for that canonical salt is already present
                if any(canonical_salt(s) in branded_salts for s in c["active_ingredients"]) and (
                    b_canon == canonical_salt(c["generic_name"]) or b_canon in branded_salts
                ):
                    continue
                # Drop base brand ("Dolo") when exact strength brand ("Dolo 650") is present
                if b_low in specific_bases and not any(ch.isdigit() for ch in b_low):
                    continue
                filtered.append(c)
            if filtered:
                candidates = filtered

        # Drop rejected_low_confidence packaging junk when at least one valid medicine was found
        valid_candidates = [c for c in candidates if c["gate_status"] != "rejected_low_confidence"]
        if valid_candidates:
            candidates = valid_candidates

        if not candidates:
            candidates.append({
                "brand": "Sample Medicine",
                "brand_name": "Sample Medicine",
                "ocr_raw_read": "",
                "generic_name": "Standard Salt",
                "active_ingredients": ["Standard Salt"],
                "strength": "Standard",
                "dosage_form": "Tablet",
                "manufacturer": "Unknown",
                "match_confidence": 0.0,
                "gate_status": "rejected_low_confidence",
                "requires_confirmation": True,
                "confirmation_prompt": "Could not clearly read medication text. Please retake photo or enter manually.",
                "match_type": "fallback"
            })

        any_needs_confirm = any(c.get("requires_confirmation") for c in candidates)

        return {
            "status": "success",
            "extracted_text": extracted_text,
            "candidates": candidates,
            "detected_medicines": candidates,
            "requires_confirmation": any_needs_confirm,
            "message": (
                "One or more medicines require user confirmation due to LASA or OCR confidence."
                if any_needs_confirm
                else "All medicines matched with high confidence."
            )
        }
    finally:
        # Always remove temporary upload & preprocessed images to prevent disk/tmpfs bloat
        for tmp_path in {file_path, clahe_path, sauvola_path}:
            try:
                if tmp_path and os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
        gc.collect()