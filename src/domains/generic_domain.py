"""
Generic & Configurable Vertical Industry Domain Configuration.
Provides rich built-in industry verticals (Beauty/Skincare, Tech/Fintech, Automotive/Event,
Energy/Corporate, Education/Community, Travel/Public, General Brand) plus dynamic custom
industry labels without requiring code changes.
"""

import re
from typing import List, Dict, Any, Optional
from src.domains.base_domain import BaseDomainConfig
from src.database.models import PrescriptiveRecommendation


BUILTIN_INDUSTRY_PROFILES: Dict[str, Dict[str, Any]] = {
    "fnb_retail": {
        "label": "F&B, Kafe & Kuliner",
    },
    "fashion_konveksi": {
        "label": "Fashion, Apparel & Konveksi",
    },
    "beauty_skincare": {
        "label": "Beauty, Skincare & Kosmetik",
        "attributes": {
            "skin_concerns": ["jerawat", "kusam", "berminyak", "kering", "sensitif", "flek", "pori", "bruntusan"],
            "ingredients": ["niacinamide", "salicylic", "hyaluronic", "retinol", "ceramide", "vit c", "centella", "spf"],
            "variants": ["serum", "toner", "moisturizer", "sunscreen", "cleanser", "cushion", "lip tint", "shade"],
        },
        "extra_buying": [r"\b(cocok untuk kulit|bikin breakout|bumil|busui|bpom|halal|ready shade)\b"],
        "extra_quality": {
            "skin_reaction": [r"\b(breakout|purging|perih|panas di muka|lengket|oksidasi|abu-abu|pilling)\b"],
            "authenticity": [r"\b(ori|original|kw|palsu|segel rusak|bocor)\b"],
        },
    },
    "tech_fintech": {
        "label": "Teknologi, Fintech & SaaS",
        "attributes": {
            "features": ["qris", "transfer", "top up", "cashback", "limit", "verifikasi", "otp", "aplikasi", "web", "dashboard"],
            "devices": ["android", "ios", "iphone", "apk", "website", "api"],
        },
        "extra_buying": [r"\b(biaya admin|cara daftar|cara aktivasi|limit|promo cashback|download|gratis)\b"],
        "extra_quality": {
            "app_bug_downtime": [r"\b(error|lemot|force close|gagal login|pending|saldo kepotong|maintenance|bug|susah masuk)\b"],
            "cs_response": [r"\b(cs susah dihubungi|tiket lama|ga dibales|bot doang)\b"],
        },
    },
    "automotive_event": {
        "label": "Otomotif, Motorsport & Event",
        "attributes": {
            "categories": ["tiket", "paddock", "grandstand", "parkir", "shuttle", "trackday", "merchandise", "test ride", "service"],
        },
        "extra_buying": [r"\b(harga tiket|beli tiket|presale|early bird|jadwal acara|rundown|open gate|lokasi)\b"],
        "extra_quality": {
            "crowd_logistics": [r"\b(macet parah|antre panjang|parkir penuh|tiket error|kurang tertib|panas banget)\b"],
        },
    },
    "energy_corporate": {
        "label": "Energi, Industri B2B & Korporat",
        "attributes": {
            "topics": ["tender", "kontrak", "offshore", "maintenance", "safety", "hse", "esg", "karir", "lowongan", "dividen"],
        },
        "extra_buying": [r"\b(tender|kerja sama|vendor|procurement|proyek baru|kontrak)\b"],
        "extra_quality": {
            "reputation_risk": [r"\b(kecelakaan kerja|pencemaran|demo|mogok|keterlambatan|rugi)\b"],
        },
    },
    "education_community": {
        "label": "Pendidikan, Kampus & Komunitas",
        "attributes": {
            "activities": ["pendaftaran", "beasiswa", "seminar", "webinar", "ukm", "himpunan", "lomba", "sertifikat", "magang"],
        },
        "extra_buying": [r"\b(cara daftar|link pendaftaran|open recruitment|oprec|biaya pendaftaran|gratis|sertifikat|jadwal)\b"],
        "extra_quality": {
            "info_clarity": [r"\b(jam berapa|lokasi di mana|link error|kuota penuh|kurang jelas|telat info)\b"],
        },
    },
    "travel_transport": {
        "label": "Transportasi, Pariwisata & Publik",
        "attributes": {
            "topics": ["rute", "jadwal", "tiket", "pelabuhan", "tol", "tarif", "bagasi", "keterlambatan", "fasilitas"],
        },
        "extra_buying": [r"\b(harga tiket|jadwal keberangkatan|cara pesan|pesan online|rute baru|tarif)\b"],
        "extra_quality": {
            "delay_facility": [r"\b(delay|telat berangkat|macet|toilet kotor|ac rusak|server down|calo)\b"],
        },
    },
    "general_brand": {
        "label": "Umum / Riset Tren Lintas Industri",
        "attributes": {
            "signals": ["promo", "diskon", "review", "kualitas", "harga", "viral", "rekomendasi", "keluhan"],
        },
    },
}


class GenericIndustryDomain(BaseDomainConfig):
    """Flexible industry vertical supporting built-in SaaS profiles or user-defined custom industries."""

    def __init__(self, domain_type: str = "general_brand", domain_name: Optional[str] = None):
        self.domain_type = domain_type or "general_brand"
        profile = BUILTIN_INDUSTRY_PROFILES.get(self.domain_type, {})
        self.domain_name = domain_name or profile.get("label") or self._humanize_slug(self.domain_type)
        self.profile = profile

    @staticmethod
    def _humanize_slug(slug: str) -> str:
        clean = (slug or "Umum").strip()
        if clean.startswith("custom:"):
            clean = clean[7:]
        return clean.replace("_", " ").strip().title()

    def get_buying_patterns(self) -> List[str]:
        base = [
            r"\b(berapa|brp|harga|pricelist|spill harga|tarif|biaya)\b",
            r"\b(cara order|cara daftar|cara beli|link|beli di mana|tersedia|ready)\b",
            r"\b(promo|diskon|cashback|voucher|paket hemat)\b",
        ]
        return base + list(self.profile.get("extra_buying", []))

    def get_price_friction_patterns(self) -> Dict[str, List[str]]:
        return {
            "expensive": [r"\b(mahal|kemahalan|overpriced|ga worth|tidak sepadan|kemahalan banget)\b"],
            "competitor_comparison": [r"\b(di sebelah|kompetitor|brand lain|lebih murah di)\b"],
            "bargain": [r"\b(diskon|promo|gratis ongkir|cashback|potongan)\b"],
        }

    def get_quality_friction_patterns(self) -> Dict[str, List[str]]:
        base = {
            "service_issue": [r"\b(lama|lelet|susah|kecewa|respon lambat|pelayanan buruk)\b"],
            "quality_issue": [r"\b(rusak|jelek|tidak sesuai|mengecewakan|error|gagal)\b"],
        }
        base.update(self.profile.get("extra_quality", {}))
        return base

    def extract_attributes(self, raw_text: str, clean_text: str) -> Dict[str, List[str]]:
        combined = f"{raw_text} {clean_text}".lower()
        attrs: Dict[str, List[str]] = {}
        for group_key, terms in (self.profile.get("attributes") or {}).items():
            matched = [t.title() for t in terms if re.search(rf"\b{re.escape(t)}\b", combined)]
            attrs[group_key] = sorted(list(set(matched)))
        return attrs

    def evaluate_prescriptions(
        self,
        workspace_db_id: int,
        category: str,
        own_records: List[Dict[str, Any]],
        comp_records: List[Dict[str, Any]],
        forecast_data: Optional[Dict[str, Any]] = None
    ) -> List[PrescriptiveRecommendation]:
        return []
