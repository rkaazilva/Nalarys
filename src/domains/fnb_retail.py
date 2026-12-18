"""
Food & Beverage (F&B) & Cafe Retail Domain Configuration
Secondary vertical demonstrating SaaS multi-domain modularity.
Fuses taste/service NLP feedback with quantitative XGBoost demand forecasting.
"""

import re
from typing import List, Dict, Any, Optional
from src.domains.base_domain import BaseDomainConfig
from src.database.models import PrescriptiveRecommendation

class FnBRetailDomain(BaseDomainConfig):
    domain_type = "fnb_retail"
    domain_name = "F&B, Cafe & Restaurant Retail"

    def __init__(self):
        self.tastes = [
            "manis", "kemisan", "kemanisan", "asin", "keasinan", "pedas", "pedes",
            "gurih", "creamy", "asam", "kecut", "pahit", "hambar", "less sugar",
            "oat milk", "fresh milk", "almond milk", "dairy free"
        ]
        self.portions = [
            "porsi besar", "porsi kecil", "porsi pelit", "porsi dikit",
            "porsi kenyang", "porsi jumbo", "daging seuprit", "nasi banyak"
        ]
        self.menu_items = [
            "kopi susu", "americano", "latte", "cappuccino", "cold brew",
            "matcha", "croissant", "nasi goreng", "spaghetti", "waffle",
            "kentang goreng", "ayam geprek", "dimsum", "pastry"
        ]
        self.ambience = [
            "wifi kencang", "ac dingin", "colokan", "meja luas", "tempat nongkrong",
            "parkir luas", "parkir sempit", "bising", "suasana tenang"
        ]

    def get_buying_patterns(self) -> List[str]:
        return [
            r"\b(berapa|brp|harga|daftar menu|pricelist|cek harga)\b",
            r"\b(bisa reservasi|booking meja|bisa pesan|cara order)\b",
            r"\b(ada di gofood|ada di grabfood|shopeefood|bisa delivery|bisa take away)\b",
            r"\b(menu rekomendasi|best seller|favorit|paling enak)\b",
            r"\b(bisa pesan katering|paket hemat|paket lunch|promo bundling)\b",
            r"\b(buka jam berapa|masih buka|ada colokan|ada wifi)\b"
        ]

    def get_price_friction_patterns(self) -> Dict[str, List[str]]:
        return {
            "expensive": [
                r"\b(mahal|kemahalan|terlalu mahal|overpriced|ga worth it|porsi seuprit harga selangit)\b"
            ],
            "competitor_comparison": [
                r"\b(kafe sebelah|resto sebelah|tempat nongkrong lain|kedai sebelah|harga sebelah)\b"
            ],
            "bargain": [
                r"\b(ada promo|diskon pelajar|voucher cashback|gratis refill|free refill)\b"
            ]
        }

    def get_quality_friction_patterns(self) -> Dict[str, List[str]]:
        return {
            "taste_issue": [
                r"\b(hambar|keasinan|kemanisan parah|pait banget|amis|bau tengik|gosong|keasaman)\b",
                r"\b(rasanya aneh|tidak enak|bukan rasa asli|kopi encer)\b"
            ],
            "slow_service": [
                r"\b(lelet|lama banget pesanan datang|nunggu 45 menit|nunggu setengah jam|pesanan salah)\b",
                r"\b(pelayan jutek|kasir tidak ramah|antre berantakan|pelayanan buruk)\b"
            ],
            "portion_stingy": [
                r"\b(porsi pelit|dagingnya dikit|isinya seuprit|kurang kenyang|porsi anak kecil)\b"
            ],
            "ambience_hygiene": [
                r"\b(meja kotor|jorok|banyak lalat|toilet bau|panas gerah ac mati|parkir susah|tukang parkir liar)\b"
            ]
        }

    def extract_attributes(self, raw_text: str, clean_text: str) -> Dict[str, List[str]]:
        combined = f"{raw_text} {clean_text}".lower()

        found_tastes = [t.title() for t in self.tastes if re.search(rf"\b{re.escape(t)}\b", combined)]
        found_portions = [p.title() for p in self.portions if re.search(rf"\b{re.escape(p)}\b", combined)]
        found_menus = [m.title() for m in self.menu_items if re.search(rf"\b{re.escape(m)}\b", combined)]
        found_ambience = [a.title() for a in self.ambience if re.search(rf"\b{re.escape(a)}\b", combined)]

        return {
            "tastes": sorted(list(set(found_tastes))),
            "portions": sorted(list(set(found_portions))),
            "menus": sorted(list(set(found_menus))),
            "ambience": sorted(list(set(found_ambience)))
        }

    def evaluate_prescriptions(
        self,
        workspace_db_id: int,
        category: str,
        own_records: List[Dict[str, Any]],
        comp_records: List[Dict[str, Any]],
        forecast_data: Optional[Dict[str, Any]] = None
    ) -> List[PrescriptiveRecommendation]:
        recs = []

        pred_units = forecast_data.get("predicted_units", 0) if forecast_data else 0
        growth_pct = forecast_data.get("predicted_growth_pct", 0.0) if forecast_data else 0.0
        has_forecast = forecast_data is not None

        # Pillar 1: Exploit Competitor Service/Portion Issues
        comp_service_flaws = 0
        comp_names = []
        for c in comp_records:
            slow = c.get("friction_categories", {}).get("slow_service", 0)
            portion = c.get("friction_categories", {}).get("portion_stingy", 0)
            if slow >= 2 or portion >= 2 or c.get("friction_rate", 0) > 0.20:
                comp_service_flaws += (slow + portion)
                comp_names.append(c["brand_name"])

        if comp_service_flaws >= 2:
            brands = ", ".join(set(comp_names))
            recs.append(PrescriptiveRecommendation(
                workspace_id=workspace_db_id,
                pillar="PRICING_MARGIN",
                title=f"Eksploitasi Celah F&B: Posisikan '{category}' Paket Puas Cepat Saji",
                target_brand="Own Brand",
                target_category=category,
                what_happened=(
                    f"Terdeteksi {comp_service_flaws} komplain porsi pelit & pelayanan lambat pada kompetitor ({brands})."
                ),
                why_it_matters=(
                    f"Pelanggan kafe sangat sensitif terhadap waktu tunggu dan kepuasan porsi. Mereka rela membayar "
                    f"+10%-15% lebih mahal asalkan pesanan tersaji < 10 menit dengan porsi mantap."
                ),
                action_recommendation=(
                    f"1. Luncurkan varian 'Paket Puas & Express': garansi pesanan saji dalam 8 menit atau diskon 20%.\n"
                    f"2. Tingkatkan volume porsi lauk 15% dan naikkan harga jual paket sebesar 12%.\n"
                    f"3. Buat konten perbandingan porsi kenyang di media sosial."
                ),
                financial_impact_est="+Rp 14.200.000 / bulan (Ekspansi ticket size / average spend per table)",
                urgency="HIGH"
            ))

        # Pillar 2: Unmet Taste & Diet Demands (fused with XGBoost surge)
        all_records = own_records + comp_records
        taste_demands = {}
        for r in all_records:
            for t, cnt in r.get("requested_tastes", {}).items():
                taste_demands[t] = taste_demands.get(t, 0) + cnt

        top_tastes = [(t, cnt) for t, cnt in taste_demands.items() if cnt >= 2]
        if top_tastes:
            tastes_str = ", ".join([f"{t} ({cnt}x)" for t, cnt in top_tastes])
            primary_taste = top_tastes[0][0]

            if has_forecast and growth_pct > 0:
                what_happened = (
                    f"Model XGBoost memprediksi lonjakan konsumsi +{growth_pct}% ({int(pred_units)} cup/porsi dalam 14 hari) "
                    f"pada kategori {category}. Pelanggan sering menanyakan varian diet/rasa khusus: {tastes_str}."
                )
                action_rec = (
                    f"1. Tambahkan opsi add-on 'Substitusi {primary_taste} (+Rp 7.000)' dan pilihan level gula (0%, 25%, 50%).\n"
                    f"2. Siapkan stok bahan baku untuk mengantisipasi perkiraan lonjakan ~{int(pred_units)} cup dalam 14 hari ke depan."
                )
                financial_est = f"+Rp {int(pred_units * 25000):,} proyeksi omzet (+{growth_pct}% pertumbuhan XGBoost)"
            else:
                what_happened = f"Pelanggan berulang kali menanyakan varian diet/rasa khusus: {tastes_str}."
                action_rec = (
                    f"1. Tambahkan opsi add-on 'Substitusi Oat Milk (+Rp 7.000)' dan pilihan level gula (0%, 25%, 50%).\n"
                    f"2. Tempatkan tent card di meja kasir dan banner aplikasi delivery."
                )
                financial_est = "+Rp 9.800.000 GMV tambahan dengan margin add-on tinggi (>40%)"

            recs.append(PrescriptiveRecommendation(
                workspace_id=workspace_db_id,
                pillar="UNMET_DEMAND",
                title=f"Tangkap Tren Minuman Sehat: Luncurkan Opsi {primary_taste} pada '{category}'",
                target_brand="Own Brand",
                target_category=category,
                what_happened=what_happened,
                why_it_matters="Peminat gaya hidup sehat (lactose intolerant & low calorie) memiliki daya beli premium.",
                action_recommendation=action_rec,
                financial_impact_est=financial_est,
                urgency="HIGH"
            ))

        # Pillar 3: Food Waste & Deadstock Ingredient Mitigation (fused with XGBoost drop)
        for o in own_records:
            buying_rate = o.get("buying_intent_rate", 0)
            friction_rate = o.get("friction_rate", 0)
            comments_count = o.get("comment_count", 0)

            is_waste_alert = (has_forecast and growth_pct < -5.0) or (comments_count >= 5 and buying_rate < 0.12) or (friction_rate > 0.25)
            if is_waste_alert:
                if has_forecast and growth_pct < 0:
                    what_happened = (
                        f"Model XGBoost memprediksi penurunan pesanan menu {category} sebesar {growth_pct}% dalam 14 hari. "
                        f"Sinyal minat medsos sangat rendah ({round(buying_rate * 100, 1)}% intent) dengan komplain rasa/kualitas."
                    )
                    action_rec = (
                        f"1. Pangkas pembelian harian susu segar/sayur/buah untuk menu {category} sebesar 45%.\n"
                        f"2. Jalankan promo happy hour jam sepi untuk menghabiskan stok harian sebelum basi."
                    )
                    financial_est = f"Menyelamatkan bahan baku terbuang ~Rp {abs(int(pred_units * 12000)):,} / bulan"
                else:
                    what_happened = (
                        f"Minat beli menu {category} anjlok (hanya {round(buying_rate * 100, 1)}% intent), "
                        f"sementara komplain rasa/kualitas mencapai {round(friction_rate * 100, 1)}%."
                    )
                    action_rec = (
                        f"1. Kurangi order harian susu segar/sayur/buah untuk menu {category} sebesar 40%.\n"
                        f"2. Evaluasi SOP dapur: standar takaran dan waktu simpan bahan."
                    )
                    financial_est = "Mengurangi kerugian bahan baku terbuang (waste) ~Rp 6.500.000 / bulan"

                recs.append(PrescriptiveRecommendation(
                    workspace_id=workspace_db_id,
                    pillar="DEADSTOCK_MITIGATION",
                    title=f"Mitigasi Food Waste: Pangkas Persediaan Bahan Baku Menu '{category}'",
                    target_brand=o["brand_name"],
                    target_category=category,
                    what_happened=what_happened,
                    why_it_matters="Bahan baku F&B memiliki shelf-life pendek. Mempertahankan stok besar akan menyebabkan kerugian bahan busuk (spoilage).",
                    action_recommendation=action_rec,
                    financial_impact_est=financial_est,
                    urgency="HIGH"
                ))

        return recs
