import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

try:
    import httpx
except ImportError:  # Fallback cleanly to requests on slim VPS deployments
    httpx = None  # type: ignore

from src.domains import BaseDomainConfig, get_domain_config

_VALID_SENTIMENTS = ("positive", "neutral", "negative")

_NEGATION_WORDS = {
    "tidak", "tak", "ga", "gak", "gk", "ngga", "nggak", "engga", "enggak",
    "tdk", "kagak", "ora", "ogah", "no", "kurang", "krg", "bukan", "bkn",
    "belum", "blm", "jangan", "jgn", "anti", "tanpa", "tiada", "nol",
}

_NEGATION_BRIDGE_WORDS = {
    "terlalu", "begitu", "terlampau", "sangat", "banget", "bgt", "sekali",
    "sama", "bisa", "ada", "pernah", "jadi", "kelihatan", "terasa",
    "seperti", "kayak", "cukup", "agak", "lumayan", "juga", "pun", "kok",
}

_CONTRAST_SPLIT_RE = re.compile(
    r"\b(?:tapi|tp|tpi|namun|cuma|cuman|sayang|sayangnya|padahal|akan\s+tetapi|tetapi|meski|meskipun|walau|walaupun)\b",
    re.IGNORECASE,
)

_SUBCLAUSE_SPLIT_RE = re.compile(r"[,.;!?]+")

_TRAILING_Q_NEG_RE = re.compile(r"\b(?:ga|gak|gk|ngga|nggak|tidak|blm|belum)\s*\?+$", re.IGNORECASE)

_DOUBLE_NEG_POS_PATTERNS = [
    re.compile(
        r"\b(?:tidak|tak|ga|gak|gk|ngga|nggak|enggak|tdk|bukan|bkn)\s+"
        r"(?:terlalu\s+|begitu\s+)?(?:mengecewakan|ngecewain|nyesel|menyesal|rugi|buruk|jelek|zonk|"
        r"kaleng[\s-]*kaleng|kalah|mengecewakan\s+sama\s+sekali|payah|mengecewakan\s+kok)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:tidak|tak|ga|gak|gk|ngga|nggak|enggak|tdk)\s+(?:ada\s+)?(?:masalah|kendala|komplain|keluhan|cacat|minus)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\btanpa\s+(?:masalah|kendala|cacat|minus|komplain|keluhan|rusak)\b", re.IGNORECASE),
    re.compile(r"\banti\s+(?:kecewa|gagal|zonk|luntur|rusak|sobek|robek|menyesal|nyesel)\b", re.IGNORECASE),
    re.compile(r"\bnot\s+bad\b", re.IGNORECASE),
]

_POS_PHRASES = [
    "terima kasih", "sampai jumpa", "lets go", "letss gow", "worth it",
    "sepadan harganya", "mantap betul", "sangat membantu", "cukup membantu",
    "fast respon", "fast response", "high quality", "best seller", "good job",
    "top markotop", "sesuai ekspektasi", "sesuai deskripsi", "sesuai pesanan",
    "real pict", "real pic", "tidak mengecewakan", "bukan kaleng-kaleng",
]

_NEG_PHRASES = [
    "tidak sesuai", "ga sesuai", "gak sesuai", "nggak sesuai", "kurang sesuai",
    "kurang memuaskan", "kecewa parah", "bintang 1", "bintang satu",
    "slow respon", "slow response", "kapok beli", "rugi besar",
    "tidak direkomendasikan", "jangan beli", "kualitas buruk", "kualitas jelek",
]

_BASE_POS_WORDS = {
    "mantap", "mantul", "keren", "bagus", "enak", "juara", "kece", "sukses",
    "semangat", "rame", "seru", "cakep", "adem", "sejuk", "nyaman", "ramah",
    "cepet", "cepat", "rapi", "recommended", "rekomen", "worth", "worthit",
    "sebanding", "sepadan", "terbaik", "best", "nice", "suka", "favorit",
    "gaskeun", "gaskeuun", "gasken", "selamat", "alhamdulillah", "makasih",
    "kawaii", "lucu", "gemes", "indah", "betah", "bersahabat", "oke", "ok",
    "puas", "memuaskan", "awet", "halus", "lembut", "tebal", "tebel", "wangi",
    "bersih", "amanah", "original", "ori", "top", "hebat", "salut", "terjangkau",
    "membantu", "joss", "jos", "berkualitas", "profesional", "estetik",
}

_BASE_NEG_WORDS = {
    "jelek", "kecewa", "mengecewakan", "ngecewain", "buruk", "parah", "zonk",
    "mahal", "kemahalan", "tipis", "nerawang", "menerawang", "kasar", "lama",
    "lambat", "lelet", "telat", "ngaret", "antri", "kotor", "bau", "basi",
    "rusak", "cacat", "pelit", "jutek", "nyesel", "menyesal", "susah",
    "sempit", "panas", "gerah", "komplain", "maling", "hilang", "bohong",
    "boong", "hoax", "ribet", "payah", "minus", "gagal", "kalah", "eleh",
    "waspada", "macet", "sobek", "robek", "brodol", "luntur", "jebol",
    "patah", "hancur", "ancur", "copot", "bolong", "bocor", "rugi", "kapok",
    "emosi", "kesel", "sebel", "ampas", "sampah", "tipu", "penipu", "nipu",
    "ngeles", "palsu", "tiruan", "kekecilan", "kebesaran", "error", "ngehang",
    "kurang", "krg",
}

_POS_EMOJIS = [
    "🔥", "🥳", "👏", "😍", "❤️", "❤", "🙌", "✨", "👍", "💯",
    "🎉", "🤩", "😁", "😂", "🤣", "🫶", "☕", "🚴", "👌", "🥰", "💕", "💖",
]
_NEG_EMOJIS = [
    "😡", "🤬", "👎", "💔", "🤢", "🤮", "😤", "😒", "😞", "😔", "🙄", "🤡", "😫", "😩",
]
_SARCASM_NEG_EMOJIS = {"😒", "🙄", "😤", "😡", "🤬", "👎", "💔", "🤡"}
_GENUINE_POS_EMOJIS = {"😍", "❤️", "❤", "🥳", "🔥", "💯", "🤩", "🫶", "🥰", "💕", "💖"}

_BROKEN_PECAH_CONTEXT_RE = re.compile(
    r"\b(?:paket|paketnya|barang|barangnya|gelas|botol|kaca|packing|dus|kardus|pesanan|orderan|dateng|datang|nyampe|sampai|belah|retak|semua)\b",
    re.IGNORECASE,
)

# Sarcasm regex rules
_PRAISE_WORD_RE = re.compile(
    r"\b(?:bagus|cepat|cepet|kilat|express|mantap|mantul|hebat|keren|juara|terbaik|"
    r"pintar|pinter|jenius|sukses|top|recommended|rekomen|salut|kagum|rapi|awet|"
    r"berkualitas|profesional|cakep|luar\s+biasa|estetik|ramah|oke)\b",
    re.IGNORECASE,
)

_SARCASM_EXPLICIT_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (
        re.compile(
            r"\b(?:cocok|bagus|pas|mantap)\s+(?:buat|untuk|jadi)\s+"
            r"(?:lap|kain\s+pel|saringan\s+(?:tahu|teh|kopi)|kelambu|keset|bungkus\s+gorengan|tempat\s+sampah)\b",
            re.IGNORECASE,
        ),
        "Perbandingan sarkastik kualitas bahan",
    ),
    (
        re.compile(r"\bsaringan\s+(?:tahu|teh|kopi)\b", re.IGNORECASE),
        "Metafora sarkastik bahan sangat tipis",
    ),
    (
        re.compile(
            r"\bluar\s+biasa\s+(?:mahal|lama|lambat|lelet|parah|mengecewakan|zonk|jelek|buruk|tipis|kasar|bau|kotor|rusak)\b",
            re.IGNORECASE,
        ),
        "Hiperbola sarkastik 'luar biasa + sifat negatif'",
    ),
    (
        re.compile(r"\bselamat\s+(?:uangku|duitku|uang|duit)\s+(?:hilang|melayang|amblas|hangus)\b", re.IGNORECASE),
        "Ucapan 'selamat' sarkastik atas kerugian",
    ),
    (
        re.compile(
            r"\b(?:terbaik|juara|jago|pinter|pintar|jenius|ahli|master|dewa|raja|ratu)\s+"
            r"(?:banget|bgt|sekali|bener|sih)?\s*(?:dalam\s+)?"
            r"(?:mengecewakan|ngecewain|bikin\s+emosi|bikin\s+darah\s+tinggi|bikin\s+kesel|"
            r"bikin\s+kapok|ngeles|ngelesnya|menipu|nipu|bohong|boong|php|nyusahin|rugiin|ngaret)\b",
            re.IGNORECASE,
        ),
        "Pujian ironis terhadap perilaku/hasil negatif",
    ),
    (
        re.compile(
            r"\b(?:pintar|pinter|jago|pandai|hebat)\s+(?:banget|bgt|sekali|bener)?\s*"
            r"(?:ngeles|ngelesnya|alasan|bohong|boong|nipu|tipu|cari\s+alasan)\b",
            re.IGNORECASE,
        ),
        "Pujian sarkastik atas alasan/penipuan",
    ),
    (
        re.compile(
            r"\bsukses\s+(?:terus|selalu)?\s*(?:tipu|tipunya|nipu|bohong|boong|ngecewain|mengecewakan|php)\w*\b",
            re.IGNORECASE,
        ),
        "Ucapan 'sukses' sarkastik terhadap penipuan/kekecewaan",
    ),
    (
        re.compile(
            r"\b(?:makasih|terima\s+kasih|thanks|thx)\s+(?:ya|banget|banyak|udah|sudah|atas)?\s*"
            r"(?:kekecewaan|kekecewaannya|tipu|tipunya|zonk|bohong|ngecewain|mengecewakan|bikin\s+emosi)\w*\b",
            re.IGNORECASE,
        ),
        "Ucapan terima kasih sarkastik atas kekecewaan",
    ),
    (
        re.compile(
            r"\b(?:harga\s+bintang\s+lima\s+kualitas\s+kaki\s+lima|"
            r"kualitas\s+kaki\s+lima\s+harga\s+bintang\s+lima|"
            r"harga\s+selangit\s+kualitas\s+(?:sampah|ampas|kaki\s+lima|nol|zonk))\b",
            re.IGNORECASE,
        ),
        "Kontras sarkastik harga mahal vs kualitas rendah",
    ),
    (
        re.compile(
            r"\b(?:(?:foto|gambar|iklan|marketing|promo|etalase)\s+(?:doang|aja|saja)\s+(?:bagus|keren|cakep|mantap|oke|indah|estetik)|"
            r"(?:bagus|keren|cakep|mantap|oke)\s+(?:di\s+)?(?:foto|gambar|iklan|layar)\s+(?:doang|aja|saja))\b",
            re.IGNORECASE,
        ),
        "Pujian sarkastik hanya bagus di foto/iklan",
    ),
    (
        re.compile(r"\b(?:tapi\s+(?:boong|bohong)|auto\s+kapok)\b", re.IGNORECASE),
        "Penanda sarkasme eksplisit",
    ),
    (
        re.compile(
            r"\bpaling\s+(?:bener|benar|cepet|cepat|bagus|hebat|top|mantap|keren)\b.*?"
            r"(?:emosi|kapok|lama|telat|rusak|bohong|boong|ngeles|tipu|kecewa|rugi|nyesel|menyesal|php|"
            r"(?<!tidak\s)(?<!ga\s)(?<!gak\s)(?<!tanpa\s)(?<!perlu\s)nunggu\s+(?:sebulan|seminggu|lama|\d+\s*(?:jam|hari|minggu|bulan)|berjam-jam|berhari-hari))",
            re.IGNORECASE,
        ),
        "Frasa 'paling ...' ironis dengan hasil negatif",
    ),
    (
        re.compile(
            r"\b(?:iya\s*deh|iyadeh)\b.*?(?:paling|lama|telat|sebulan|seminggu|lebaran|tahun\s+depan|rusak|sobek|robek|kecewa|bohong|ngeles|kapok|mahal)",
            re.IGNORECASE,
        ),
        "Penanda 'iyadeh' sarkastik",
    ),
]

_SARCASM_OUTCOME_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (
        re.compile(
            r"\b(?:sampe|sampai|hingga)\s+(?:rusak|sobek|robek|pecah|patah|jebol|luntur|hilang|basi|jamuran|lumutan|berkarat|emosi|kapok|nyesel|menyesal)\b",
            re.IGNORECASE,
        ),
        "Pujian dipasangkan dengan hasil kerusakan/emosi ('sampe ...')",
    ),
    (
        re.compile(
            r"\bbaru\s+(?:dicuci|dipakai|dipake|datang|nyampe|sampai|dibuka|sehari|seminggu|sebentar|1x|sekali)\s+"
            r"(?:langsung\s+|udah\s+|sudah\s+|malah\s+)?(?:rusak|sobek|robek|luntur|jebol|pecah|patah|copot|bolong|bocor|mati|error|lepas|brodol)\b",
            re.IGNORECASE,
        ),
        "Pujian dipasangkan dengan kerusakan instan ('baru ... langsung rusak/sobek')",
    ),
    (
        re.compile(
            r"\b(?:datang|dateng|nyampe|sampai|terima|diterima)\s+(?:langsung\s+|udah\s+|dalam\s+keadaan\s+|kondisi\s+)?"
            r"(?:rusak|sobek|robek|pecah|patah|hancur|ancur|bocor|basi|cacat)\b",
            re.IGNORECASE,
        ),
        "Pujian dipasangkan dengan barang tiba rusak/pecah",
    ),
    (
        re.compile(
            r"\b(?:pecah\s+semua|rusak\s+semua|sobek\s+semua|ancur\s+semua|hancur\s+semua|luntur\s+semua)\b",
            re.IGNORECASE,
        ),
        "Pujian dipasangkan dengan kerusakan menyeluruh",
    ),
    (
        re.compile(
            r"\b(?:cuma|cuman|hanya|cm)\s+(?:sebulan|1\s*bulan|2\s*bulan|seminggu|2\s*minggu|3\s*minggu|"
            r"\d+\s*(?:jam|hari|minggu|bulan))\b.*?(?:nyampe|sampai|datang|dateng|kirim|pengiriman|nunggu|menunggu|respon|dilayani)?|"
            r"\b(?:nyampe|nyampenya|sampai|sampainya|datang|dateng|kirim|pengiriman|nunggu|menunggu)\b.*?"
            r"\b(?:cuma|cuman|hanya|cm)\s+(?:sebulan|1\s*bulan|2\s*bulan|seminggu|2\s*minggu|3\s*minggu|\d+\s*(?:jam|hari|minggu|bulan))\b",
            re.IGNORECASE,
        ),
        "Pujian kecepatan ironis dengan durasi tunggu lama",
    ),
    (
        re.compile(
            r"\b(?:nunggu|menunggu|ngantri|antri)\s+(?:\d+\s*(?:jam|hari|minggu|bulan)|berjam-jam|berhari-hari|lama|seharian|sebulan|seminggu)\b",
            re.IGNORECASE,
        ),
        "Pujian dipasangkan dengan waktu tunggu berlebihan",
    ),
    (
        re.compile(
            r"\b(?:bikin\s+emosi|bikin\s+darah\s+tinggi|bikin\s+kapok|bikin\s+sakit\s+hati|bikin\s+kesel|lebaran\s+tahun\s+depan|tahun\s+depan)\b",
            re.IGNORECASE,
        ),
        "Pujian dipasangkan dengan ungkapan frustrasi/sindiran waktu",
    ),
    (
        re.compile(
            r"\b(?:bulan\s+lalu|tahun\s+lalu|minggu\s+lalu)\b.*?"
            r"\b(?:baru\s+(?:nyampe|sampai|sampe|datang|dateng|dikirim|tiba)|belum\s+(?:nyampe|sampai|sampe|datang|dateng|dikirim))|"
            r"\b(?:nyampe|nyampenya|sampai|sampainya|datang|dateng|dikirim)\b.*?\b(?:bulan\s+lalu|tahun\s+lalu|minggu\s+lalu)\b",
            re.IGNORECASE,
        ),
        "Pujian kecepatan ironis dengan keterlambatan lintas minggu/bulan",
    ),
    (
        re.compile(
            r"\b(?:tipu|tipunya|nipu|ngeles|ngelesnya|bohong|boong|zonk|ampas|sampah|hilang|amblas|mengecewakan|kecewa|kapok)\b",
            re.IGNORECASE,
        ),
        "Pujian dipasangkan dengan keluhan/kecurangan eksplisit",
    ),
]


def detect_sarcasm_local(
    raw_text: str,
    clean_text: str = "",
    custom_pos_words: Optional[List[str]] = None,
    custom_neg_words: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Detects Indonesian social-media sarcasm using local linguistic heuristics:
    1. Explicit Indonesian sarcastic idioms & comparisons.
    2. Positive praise paired with contradictory negative outcomes (delay/damage/deception).
    3. Ironic praise paired with negative/eye-roll emojis without genuine positive emojis.
    """
    raw_l = (raw_text or "").strip().lower()
    clean_l = (clean_text or "").strip().lower()
    text_for_rules = raw_l or clean_l
    if clean_l and clean_l not in text_for_rules:
        combined_for_check = f"{text_for_rules} {clean_l}".strip()
    else:
        combined_for_check = text_for_rules

    if not combined_for_check:
        return {"sarcasm_detected": False, "reason": "", "markers": []}

    c_pos = {w.strip().lower() for w in (custom_pos_words or []) if w and w.strip()}

    # If the user explicitly added a term as custom positive (e.g. "antri_panjang"),
    # mask it out before running generic wait/complaint sarcasm checks.
    masked_text = text_for_rules
    for cp in c_pos:
        if cp in masked_text:
            masked_text = masked_text.replace(cp, " __custom_pos__ ")

    # 1. Explicit sarcastic phrases/idioms
    for pat, desc in _SARCASM_EXPLICIT_PATTERNS:
        m = pat.search(masked_text)
        if m:
            return {
                "sarcasm_detected": True,
                "reason": f"Sarkasme terdeteksi: {desc} ('{m.group(0).strip()}')",
                "markers": [m.group(0).strip()],
            }

    # Skip praise-contradiction rules if praise word is directly negated (e.g. "tidak bagus dan rusak")
    # unless an explicit negative emoji irony applies.
    has_praise = False
    praise_match = _PRAISE_WORD_RE.search(masked_text)
    if praise_match:
        prefix_tokens = re.findall(r"\w+", masked_text[:praise_match.start()])[-2:]
        if not any(t in _NEGATION_WORDS for t in prefix_tokens):
            has_praise = True

    # 2. Praise + contradictory negative outcome (skip pure concessive "... sih tapi ..." when not extreme sarcasm)
    if has_praise:
        for pat, desc in _SARCASM_OUTCOME_PATTERNS:
            m = pat.search(masked_text)
            if m and m.group(0).strip():
                matched_str = m.group(0).strip()
                # Guard against false positives on simple "cuma 2 hari" without delay/wait/praise-delivery context
                if "durasi tunggu" in desc and not re.search(
                    r"\b(?:sebulan|bulan|seminggu|minggu|jam|nunggu|menunggu|nyampe|nyampenya|sampai|sampainya|datang|dateng|pengiriman|kirim|dilayani|respon)\b",
                    masked_text,
                ):
                    continue
                # If it's a normal concessive contrast like "warnanya bagus sih tapi bahannya tipis" (no extreme sarcasm outcome)
                # let concessive clause weighting handle it rather than flagging sarcasm unless an extreme marker hit.
                if _CONTRAST_SPLIT_RE.search(masked_text) and desc == "Pujian dipasangkan dengan keluhan/kecurangan eksplisit":
                    # Only flag sarcasm across contrast if paired with strong irony markers like "tapi boong", "tipu", "ngeles", "bikin emosi"
                    if not re.search(r"\b(?:tipu|tipunya|nipu|ngeles|ngelesnya|bohong|boong|bikin\s+emosi)\b", matched_str):
                        continue
                return {
                    "sarcasm_detected": True,
                    "reason": f"Sarkasme terdeteksi: {desc} ('{matched_str}')",
                    "markers": [praise_match.group(0), matched_str],
                }

    # 3. Ironic praise + negative/sarcasm emoji without genuine positive emojis
    raw_emojis_src = raw_text or clean_text or ""
    has_sarcasm_emoji = any(e in raw_emojis_src for e in _SARCASM_NEG_EMOJIS)
    has_genuine_pos_emoji = any(e in raw_emojis_src for e in _GENUINE_POS_EMOJIS)
    if has_sarcasm_emoji and not has_genuine_pos_emoji:
        if has_praise or re.search(r"\b(?:iya\s*deh|iyadeh|makasih|terima\s+kasih|selamat|paling\s+bener)\b", masked_text):
            return {
                "sarcasm_detected": True,
                "reason": "Sarkasme terdeteksi: pujian/apresiasi disertai emoji negatif/ironis",
                "markers": ["ironic_emoji"],
            }

    return {"sarcasm_detected": False, "reason": "", "markers": []}


class IntentClassifier:
    """
    Multi-Vertical Intent & Attribute Classifier.
    Dynamically loads patterns and attribute rules from domain_config.
    """
    def __init__(self, domain_config: Optional[BaseDomainConfig] = None):
        self.domain = domain_config or get_domain_config("fashion_konveksi")

        # Compile Buying Intent regex
        self.buying_regex = [
            re.compile(p, re.IGNORECASE) for p in self.domain.get_buying_patterns()
        ]

        # Compile Price Sensitivity regex
        price_patterns = self.domain.get_price_friction_patterns()
        self.price_expensive_regex = [
            re.compile(p, re.IGNORECASE) for p in price_patterns.get("expensive", [])
        ]
        self.price_comparison_regex = [
            re.compile(p, re.IGNORECASE) for p in price_patterns.get("competitor_comparison", [])
        ]
        self.price_bargain_regex = [
            re.compile(p, re.IGNORECASE) for p in price_patterns.get("bargain", [])
        ]

        # Compile Quality Friction rules per category
        self.friction_rules = self.domain.get_quality_friction_patterns()
        self.compiled_friction = {
            cat: [re.compile(p, re.IGNORECASE) for p in patterns]
            for cat, patterns in self.friction_rules.items()
        }

    def classify_buying_intent(self, text: str) -> Dict[str, Any]:
        """Calculates buying intent confidence score and triggers based on domain rules."""
        matches = []
        for reg in self.buying_regex:
            m = reg.findall(text)
            if m:
                matches.extend(m if isinstance(m[0], str) else [sub for group in m for sub in group if sub])

        score = min(len(matches) * 0.35, 1.0)
        return {
            "has_intent": score >= 0.3,
            "score": round(score, 2),
            "triggers": list(set(matches))
        }

    def classify_price_sensitivity(self, text: str) -> Dict[str, Any]:
        """Detects customer friction regarding product/service pricing."""
        is_expensive = any(r.search(text) for r in self.price_expensive_regex)
        is_comparison = any(r.search(text) for r in self.price_comparison_regex)
        is_bargain = any(r.search(text) for r in self.price_bargain_regex)

        if is_comparison:
            return {"sensitive": True, "type": "competitor_comparison", "score": 0.9}
        elif is_expensive:
            return {"sensitive": True, "type": "expensive", "score": 0.85}
        elif is_bargain:
            return {"sensitive": True, "type": "bargain", "score": 0.65}
        return {"sensitive": False, "type": None, "score": 0.0}

    def classify_friction(self, text: str) -> Dict[str, Any]:
        """Identifies quality flaws or operational service gaps based on domain rules."""
        detected_categories = []
        for cat, patterns in self.compiled_friction.items():
            if any(p.search(text) for p in patterns):
                detected_categories.append(cat)

        if detected_categories:
            primary_cat = detected_categories[0]
            # Prioritize product defect / serious issue over generic service
            for priority in ["material_thin", "taste_issue", "stitching", "portion_stingy", "sizing_issue"]:
                if priority in detected_categories:
                    primary_cat = priority
                    break

            return {
                "friction_detected": True,
                "category": primary_cat,
                "all_categories": detected_categories,
                "score": 0.85
            }
        return {"friction_detected": False, "category": None, "all_categories": [], "score": 0.0}

    def extract_attributes(self, raw_text: str, clean_text: str = "") -> Dict[str, List[str]]:
        """Extracts domain-specific attributes (sizes/fabrics for fashion, tastes/portions for F&B)."""
        return self.domain.extract_attributes(raw_text, clean_text)

    def detect_sarcasm_local(
        self,
        raw_text: str,
        clean_text: str = "",
        custom_pos_words: Optional[List[str]] = None,
        custom_neg_words: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Wrapper exposing local Indonesian sarcasm heuristics on IntentClassifier."""
        return detect_sarcasm_local(
            raw_text,
            clean_text=clean_text,
            custom_pos_words=custom_pos_words,
            custom_neg_words=custom_neg_words,
        )

    def _resolve_llm_config(self) -> Dict[str, Any]:
        """Reads optional sentiment LLM configuration dynamically from environment."""
        enabled_env = os.getenv("SENTIMENT_LLM_ENABLED", "").strip().lower()
        provider = os.getenv("SENTIMENT_LLM_PROVIDER", "").strip().lower()
        llm_key = os.getenv("SENTIMENT_LLM_API_KEY", "").strip()
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        base_url = os.getenv("SENTIMENT_LLM_BASE_URL", "").strip()
        model = os.getenv("SENTIMENT_LLM_MODEL", "").strip()
        timeout_raw = os.getenv("SENTIMENT_LLM_TIMEOUT_SEC", "12.0").strip()
        try:
            timeout_sec = max(1.0, float(timeout_raw or "12.0"))
        except ValueError:
            timeout_sec = 12.0

        if not provider:
            if llm_key:
                if base_url:
                    provider = "openai_compatible"
                elif llm_key.startswith("sk-"):
                    provider = "openai"
                else:
                    provider = "gemini"
            elif gemini_key:
                provider = "gemini"
            elif openai_key:
                provider = "openai"
            else:
                provider = "gemini"

        if llm_key:
            api_key = llm_key
        elif provider == "gemini":
            api_key = gemini_key
        else:
            api_key = openai_key

        if not model:
            model = "gemini-2.5-flash" if provider == "gemini" else "gpt-4o-mini"

        if not base_url and provider in ("openai", "openai_compatible"):
            base_url = "https://api.openai.com/v1"

        return {
            "enabled_env": enabled_env,
            "provider": provider,
            "api_key": api_key,
            "base_url": base_url,
            "model": model,
            "timeout_sec": timeout_sec,
        }

    def _classify_sentiment_llm_context(
        self,
        raw_text: str,
        clean_text: str = "",
        custom_pos_words: Optional[List[str]] = None,
        custom_neg_words: Optional[List[str]] = None,
        post_context: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Optional context-aware LLM sentiment + Indonesian sarcasm classifier.
        Returns normalized result dict on success, or None when unconfigured/failed.
        """
        cfg = self._resolve_llm_config()
        api_key = cfg["api_key"]
        provider = cfg["provider"]
        if not api_key:
            return None

        c_pos = [w.strip() for w in (custom_pos_words or []) if w and w.strip()]
        c_neg = [w.strip() for w in (custom_neg_words or []) if w and w.strip()]

        context_lines = [f"Komentar: {raw_text or clean_text}"]
        if clean_text and clean_text.strip() != (raw_text or "").strip():
            context_lines.append(f"Teks ternormalisasi: {clean_text}")
        if post_context:
            context_lines.append(f"Konteks caption/postingan: {str(post_context)[:400]}")
        if c_pos:
            context_lines.append(f"Kata positif khusus project (prioritaskan): {', '.join(c_pos)}")
        if c_neg:
            context_lines.append(f"Kata negatif khusus project (prioritaskan): {', '.join(c_neg)}")

        prompt = (
            "Kamu adalah analis sentimen media sosial Indonesia yang ahli mendeteksi sarkasme, "
            "ironi, negasi ganda, dan bahasa gaul.\n"
            "Klasifikasikan sentimen komentar berikut menjadi TEPAT SATU label: "
            "'positive', 'neutral', atau 'negative'.\n"
            "Perhatikan sarkasme seperti pujian yang dipasangkan dengan keluhan/kerusakan/keterlambatan "
            "atau emoji sinis (😒, 🙄, 😡), serta negasi ganda positif ('tidak mengecewakan', 'ga nyesel').\n"
            "Balas HANYA valid JSON tanpa markdown dengan schema:\n"
            '{"label": "positive|neutral|negative", "sarcasm_detected": bool, "reason": "penjelasan singkat"}\n\n'
            + "\n".join(context_lines)
        )

        raw_response_text = ""
        try:
            if provider == "gemini":
                from google import genai
                client = genai.Client(api_key=api_key)
                resp = client.models.generate_content(model=cfg["model"], contents=prompt)
                raw_response_text = (getattr(resp, "text", None) or "").strip()
            elif provider in ("openai", "openai_compatible"):
                endpoint = f"{cfg['base_url'].rstrip('/')}/chat/completions"
                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                }
                payload = {
                    "model": cfg["model"],
                    "temperature": 0.0,
                    "messages": [
                        {
                            "role": "system",
                            "content": "Return strictly valid JSON with keys: label, sarcasm_detected, reason.",
                        },
                        {"role": "user", "content": prompt},
                    ],
                }
                if httpx is not None:
                    resp = httpx.post(endpoint, headers=headers, json=payload, timeout=cfg["timeout_sec"])
                else:
                    import requests as _requests
                    resp = _requests.post(endpoint, headers=headers, json=payload, timeout=cfg["timeout_sec"])
                if resp.status_code >= 400:
                    return None
                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    return None
                raw_response_text = str(
                    (choices[0].get("message") or {}).get("content") or ""
                ).strip()
            else:
                return None

            if not raw_response_text:
                return None

            m_json = re.search(r"\{.*\}", raw_response_text, re.DOTALL)
            json_str = m_json.group(0) if m_json else raw_response_text
            parsed = json.loads(json_str)
            if not isinstance(parsed, dict):
                return None

            label = str(parsed.get("label", "")).strip().lower()
            if label not in _VALID_SENTIMENTS:
                return None

            sarcasm_flag = bool(parsed.get("sarcasm_detected", False))
            reason = str(parsed.get("reason", "")).strip() or "Klasifikasi konteks LLM"
            score = 0.92 if sarcasm_flag else (0.88 if label != "neutral" else 0.72)

            return {
                "label": label,
                "score": score,
                "method": f"llm_{provider}",
                "sarcasm_detected": sarcasm_flag,
                "reason": reason,
            }
        except Exception:
            return None

    def _classify_sentiment_local(
        self,
        raw_text: str,
        clean_text: str = "",
        custom_pos_words: Optional[List[str]] = None,
        custom_neg_words: Optional[List[str]] = None,
        method_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Local deterministic Indonesian sentiment classifier with:
        - Custom project lexicon priority
        - Indonesian sarcasm detection
        - Double-negation positive idioms
        - Local negation window flipping
        - Concessive contrast clause weighting ('... sih tapi ...')
        """
        raw_str = raw_text or ""
        clean_str = clean_text or ""

        c_pos = [w.strip().lower() for w in (custom_pos_words or []) if w and w.strip()]
        c_neg = [w.strip().lower() for w in (custom_neg_words or []) if w and w.strip()]

        pos_lex = (_BASE_POS_WORDS - set(c_neg)) | set(c_pos)
        neg_lex = (_BASE_NEG_WORDS - set(c_pos)) | set(c_neg)

        # 1. Local Indonesian sarcasm check
        sarcasm_res = self.detect_sarcasm_local(
            raw_str,
            clean_text=clean_str,
            custom_pos_words=c_pos,
            custom_neg_words=c_neg,
        )
        if sarcasm_res["sarcasm_detected"]:
            return {
                "label": "negative",
                "score": 0.9,
                "method": method_override or "local_sarcasm",
                "sarcasm_detected": True,
                "reason": sarcasm_res["reason"],
            }

        # Use raw_str as primary surface text (preserves Indonesian colloquial & negation particles),
        # falling back to clean_str if raw_str is empty.
        analysis_text = (raw_str if raw_str.strip() else clean_str).lower()

        # Replace custom lexicon phrases/tokens with unambiguous markers BEFORE clause & negation analysis
        # so negation windows (e.g. "tidak oke_banget") and concessive clauses apply accurately to custom terms.
        def _custom_pattern(term: str) -> re.Pattern:
            if re.match(r"^\w(?:.*\w)?$", term):
                return re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
            return re.compile(re.escape(term), re.IGNORECASE)

        custom_items: List[Tuple[str, str]] = (
            [(w, " __cpos__ ") for w in c_pos] + [(w, " __cneg__ ") for w in c_neg]
        )
        custom_items.sort(key=lambda pair: len(pair[0]), reverse=True)
        matched_custom_terms = set()
        for cw, marker in custom_items:
            pat_cw = _custom_pattern(cw)
            if pat_cw.search(analysis_text):
                analysis_text = pat_cw.sub(marker, analysis_text)
                matched_custom_terms.add(cw)

        # If a custom term only appeared in clean_text (normalized form), evaluate it in clean_text too
        extra_custom_clauses: List[str] = []
        if raw_str.strip() and clean_str.strip():
            clean_lower = clean_str.lower()
            for cw, marker in custom_items:
                if cw in matched_custom_terms:
                    continue
                pat_cw = _custom_pattern(cw)
                if pat_cw.search(clean_lower):
                    extra_custom_clauses.append(pat_cw.sub(marker, clean_lower))
                    matched_custom_terms.add(cw)

        pos_score = 0.0
        neg_score = 0.0
        reasons: List[str] = []

        # 2. Split on concessive contrast conjunctions ("tapi", "namun", "cuma", "sayang", "padahal", ...)
        contrast_clauses = [c.strip() for c in _CONTRAST_SPLIT_RE.split(analysis_text) if c and c.strip()]
        if not contrast_clauses:
            contrast_clauses = [analysis_text]

        has_contrast = len(contrast_clauses) > 1
        clause_results: List[Tuple[float, float, float]] = []  # (weight, c_pos_score, c_neg_score)

        # Evaluate any custom-only clauses from clean_text (scoring only custom markers to avoid double counting)
        for ex_clause in extra_custom_clauses:
            ex_tokens = re.findall(r"[a-z0-9_]+", ex_clause)
            ex_neg_w = 0
            for tok in ex_tokens:
                if tok == "__cpos__":
                    if ex_neg_w > 0:
                        neg_score += 2.5
                        reasons.append("negasi membalik leksikon positif kustom ke negatif")
                        ex_neg_w = 0
                    else:
                        pos_score += 2.5
                        reasons.append("kecocokan leksikon positif kustom")
                elif tok == "__cneg__":
                    if ex_neg_w > 0:
                        pos_score += 2.0
                        reasons.append("negasi membalik leksikon negatif kustom ke positif/netral")
                        ex_neg_w = 0
                    else:
                        neg_score += 2.5
                        reasons.append("kecocokan leksikon negatif kustom")
                elif tok in _NEGATION_WORDS:
                    ex_neg_w = 3
                elif ex_neg_w > 0 and tok not in _NEGATION_BRIDGE_WORDS:
                    ex_neg_w -= 1

        for idx, clause in enumerate(contrast_clauses):
            weight = 1.65 if (has_contrast and idx > 0) else (0.85 if has_contrast else 1.0)
            c_pos_score = 0.0
            c_neg_score = 0.0
            working_clause = clause

            # Double-negation positive idioms & positive no-issue phrases
            for dn_pat in _DOUBLE_NEG_POS_PATTERNS:
                for m in dn_pat.finditer(working_clause):
                    c_pos_score += 1.6 * weight
                    reasons.append("negasi ganda bermakna positif")
                working_clause = dn_pat.sub(" ", working_clause)

            # Multi-word phrases (with negation check on preceding words)
            for phr in _NEG_PHRASES:
                pat_neg_phr = re.compile(rf"\b{re.escape(phr)}\b", re.IGNORECASE)
                for m in pat_neg_phr.finditer(working_clause):
                    c_neg_score += 1.5 * weight
                    reasons.append(f"frasa negatif '{phr}'")
                working_clause = pat_neg_phr.sub(" ", working_clause)

            for phr in _POS_PHRASES:
                pat_pos_phr = re.compile(rf"\b{re.escape(phr)}\b", re.IGNORECASE)
                matches = list(pat_pos_phr.finditer(working_clause))
                if not matches:
                    continue
                if _TRAILING_Q_NEG_RE.search(working_clause):
                    continue
                for m in matches:
                    prefix_toks = re.findall(r"[a-z0-9_]+", working_clause[:m.start()])[-2:]
                    if any(t in _NEGATION_WORDS for t in prefix_toks):
                        c_neg_score += 1.5 * weight
                        reasons.append(f"negasi membalik '{phr}' ke negatif")
                    else:
                        c_pos_score += 1.4 * weight
                        reasons.append(f"frasa positif '{phr}'")
                # Blank matched phrase (and directly preceding negation token if negated)
                working_clause = re.sub(
                    rf"(?:\b(?:{'|'.join(sorted(_NEGATION_WORDS))})\b\s+)?\b{re.escape(phr)}\b",
                    " ",
                    working_clause,
                    flags=re.IGNORECASE,
                )

            # Sub-clauses separated by punctuation
            sub_clauses = [sc.strip() for sc in _SUBCLAUSE_SPLIT_RE.split(working_clause) if sc and sc.strip()]
            for sc in sub_clauses:
                # Strip trailing question particle like "... ready ga?" so trailing "ga" doesn't negate
                sc_clean = _TRAILING_Q_NEG_RE.sub("", sc).strip()
                tokens = re.findall(r"[a-z0-9_]+", sc_clean)
                neg_window = 0
                for tok_idx, tok in enumerate(tokens):
                    if tok == "__cpos__":
                        if neg_window > 0:
                            c_neg_score += 2.5 * weight
                            reasons.append("negasi membalik leksikon positif kustom ke negatif")
                            neg_window = 0
                        else:
                            c_pos_score += 2.5 * weight
                            reasons.append("kecocokan leksikon positif kustom")
                        continue

                    if tok == "__cneg__":
                        if neg_window > 0:
                            c_pos_score += 2.0 * weight
                            reasons.append("negasi membalik leksikon negatif kustom ke positif/netral")
                            neg_window = 0
                        else:
                            c_neg_score += 2.5 * weight
                            reasons.append("kecocokan leksikon negatif kustom")
                        continue

                    # Contextual handling of "pecah" (broken item vs hype concert)
                    if tok == "pecah":
                        is_broken = bool(_BROKEN_PECAH_CONTEXT_RE.search(sc_clean))
                        if is_broken:
                            if neg_window > 0:
                                c_pos_score += 0.8 * weight
                                neg_window = 0
                            else:
                                c_neg_score += 1.2 * weight
                                reasons.append("barang pecah/rusak")
                        else:
                            if neg_window > 0:
                                c_neg_score += 1.2 * weight
                                neg_window = 0
                            else:
                                c_pos_score += 1.0 * weight
                        continue

                    if tok in pos_lex:
                        if neg_window > 0:
                            c_neg_score += 1.4 * weight
                            reasons.append(f"negasi membalik '{tok}' ke negatif")
                            neg_window = 0
                        else:
                            c_pos_score += 1.0 * weight
                        continue

                    if tok in neg_lex:
                        if neg_window > 0:
                            # Negating a negative term (e.g. "tidak mahal", "ga ribet", "tidak panas")
                            c_pos_score += 0.9 * weight
                            reasons.append(f"negasi membalik '{tok}' ke positif/netral")
                            neg_window = 0
                        elif tok in ("kurang", "krg"):
                            # Look ahead up to 2 tokens for a positive word to flip (e.g. "kurang nyaman")
                            lookahead = tokens[tok_idx + 1: tok_idx + 3]
                            if any(la in pos_lex for la in lookahead):
                                neg_window = 3
                            else:
                                c_neg_score += 1.0 * weight
                        else:
                            c_neg_score += 1.0 * weight
                        continue

                    if tok in _NEGATION_WORDS:
                        neg_window = 3
                        continue

                    if neg_window > 0 and tok not in _NEGATION_BRIDGE_WORDS:
                        neg_window -= 1

            clause_results.append((weight, c_pos_score, c_neg_score))

        # Combine clause scores
        for _, cp, cn in clause_results:
            pos_score += cp
            neg_score += cn

        if has_contrast and any(cn > 0 or cp > 0 for _, cp, cn in clause_results[1:]):
            reasons.append("kontras konsesif (klausa setelah kata hubung dominan)")

        # 4. Emojis
        pos_emoji_hits = sum(1 for e in _POS_EMOJIS if e in raw_str)
        neg_emoji_hits = sum(1 for e in _NEG_EMOJIS if e in raw_str)
        pos_score += pos_emoji_hits * 0.9
        neg_score += neg_emoji_hits * 1.0

        # Handle sad-crying emoji carefully: 😭 in Indo Gen-Z is often laughing/hype unless paired with negative signals
        if "😭" in raw_str and pos_score == 0 and neg_score > 0:
            neg_score += 1.0

        method = method_override or "local_rule"
        reason_str = "; ".join(dict.fromkeys(reasons)) if reasons else ""

        if pos_score > neg_score + 0.05:
            conf = round(min(0.6 + pos_score * 0.08, 0.99), 2)
            return {
                "label": "positive",
                "score": conf,
                "method": method,
                "sarcasm_detected": False,
                "reason": reason_str or "Kecocokan sinyal positif lokal",
            }
        elif neg_score > pos_score + 0.05:
            conf = round(min(0.6 + neg_score * 0.08, 0.99), 2)
            return {
                "label": "negative",
                "score": conf,
                "method": method,
                "sarcasm_detected": False,
                "reason": reason_str or "Kecocokan sinyal negatif lokal",
            }
        return {
            "label": "neutral",
            "score": 0.5,
            "method": method,
            "sarcasm_detected": False,
            "reason": reason_str or "Netral / tidak ada polaritas kuat",
        }

    def classify_sentiment(
        self,
        raw_text: str,
        clean_text: str = "",
        custom_pos_words: Optional[List[str]] = None,
        custom_neg_words: Optional[List[str]] = None,
        post_context: Optional[str] = None,
        use_llm: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Classifies Indonesian social comments + emojis + project custom lexicon into
        positive, negative, or neutral with negation, Indonesian sarcasm detection,
        and optional environment-driven LLM context mode with automatic local fallback.
        """
        cfg = self._resolve_llm_config()
        should_try_llm = (
            use_llm is True
            or (use_llm is None and cfg["enabled_env"] in ("true", "1", "yes", "on"))
        )

        if should_try_llm:
            llm_res = self._classify_sentiment_llm_context(
                raw_text=raw_text,
                clean_text=clean_text,
                custom_pos_words=custom_pos_words,
                custom_neg_words=custom_neg_words,
                post_context=post_context,
            )
            if llm_res is not None:
                return llm_res
            return self._classify_sentiment_local(
                raw_text=raw_text,
                clean_text=clean_text,
                custom_pos_words=custom_pos_words,
                custom_neg_words=custom_neg_words,
                method_override="llm_fallback_local",
            )

        return self._classify_sentiment_local(
            raw_text=raw_text,
            clean_text=clean_text,
            custom_pos_words=custom_pos_words,
            custom_neg_words=custom_neg_words,
        )

    def classify_topic(
        self,
        raw_text: str,
        clean_text: str = "",
        sentiment_label: Optional[str] = None,
    ) -> str:
        """Assigns an operational business topic to an Indonesian social comment."""
        txt = f"{raw_text or ''} {clean_text or ''}".lower()
        if any(k in txt for k in ["harga", "brp", "berapa", "diskon", "promo", "ongkir", "mahal", "murah", "bayar", "gratis", "voucher"]):
            return "Harga & Promo"
        if any(k in txt for k in ["?", "jam ", "buka", "tutup", "dimana", "di mana", "lokasi", "alamat", "size", "ukuran", "warna", "stok", "ready", "daftar", "link", "kapan", "cara", "rute", "gpx", "rpc", "bisa kan"]):
            return "Pertanyaan & Info"
        if any(k in txt for k in ["rasa", "kopi", "bahan", "kualitas", "pelayanan", "admin", "pengiriman", "tempat", "suasana", "parkir", "enak", "adem", "dingin", "panas", "nyaman"]):
            return "Produk & Layanan"
        if any(k in txt for k in ["event", "acara", "ride", "granfondo", "gowes", "lomba", "turnamen", "bareng", "join", "ketemu", "minggu", "besok"]):
            return "Event & Komunitas"

        sent = sentiment_label or self.classify_sentiment(raw_text, clean_text, use_llm=False)["label"]
        if sent == "positive":
            return "Apresiasi & Antusiasme"
        if sent == "negative":
            return "Keluhan & Risiko"
        return "Obrolan Umum"

    def classify_all(
        self,
        clean_text: str,
        raw_text: Optional[str] = None,
        custom_pos_words: Optional[List[str]] = None,
        custom_neg_words: Optional[List[str]] = None,
        post_context: Optional[str] = None,
        use_llm: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Runs all classifications and attribute extraction in one pass without duplicate LLM calls."""
        raw_val = raw_text or clean_text
        buying = self.classify_buying_intent(clean_text)
        price = self.classify_price_sensitivity(clean_text)
        friction = self.classify_friction(clean_text)
        attributes = self.extract_attributes(raw_val, clean_text)
        sentiment = self.classify_sentiment(
            raw_val,
            clean_text,
            custom_pos_words=custom_pos_words,
            custom_neg_words=custom_neg_words,
            post_context=post_context,
            use_llm=use_llm,
        )
        topic = self.classify_topic(raw_val, clean_text, sentiment_label=sentiment["label"])
        return {
            "buying_intent": {"intent": buying["has_intent"], "score": buying["score"], "triggers": buying.get("triggers", [])},
            "price_sensitivity": {"sensitive": price["sensitive"], "type": price.get("type"), "score": price.get("score", 0.0)},
            "friction": {"detected": friction["friction_detected"], "category": friction.get("category"), "score": friction.get("score", 0.0)},
            "attributes": attributes,
            "sentiment": sentiment,
            "topic": topic,
        }
