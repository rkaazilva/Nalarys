"""
Fashion & Konveksi / Apparel Domain Configuration
Primary vertical for Phase 1. Specializes in garments, fabrics, sizing, and CMT/konveksi.
Fuses NLP conversational signals with quantitative XGBoost demand forecasts.
"""

import re
from typing import List, Dict, Any, Optional
from src.domains.base_domain import BaseDomainConfig
from src.database.models import PrescriptiveRecommendation

class FashionKonveksiDomain(BaseDomainConfig):
    domain_type = "fashion_konveksi"
    domain_name = "Fashion, Apparel & Konveksi"

    def __init__(self):
        self.sizes = ["xxl", "3xl", "4xl", "xl", "xs", "s", "m", "l", "jumbo", "all size", "oversize"]
        self.colors = [
            "sage green", "broken white", "dusty pink", "baby blue", "army green",
            "hitam", "putih", "mocca", "navy", "lilac", "terracotta", "denim",
            "khaki", "maroon", "beige", "olive", "cokelat", "abu-abu", "creme", "cream"
        ]
        self.fabrics = [
            "katun combed 24s", "katun combed 30s", "katun combed", "cotton combed",
            "linen", "rayon", "tencel", "fleece", "crinkle", "twill", "denim",
            "knit", "rib", "scuba", "modal", "baby terry"
        ]

    def get_buying_patterns(self) -> List[str]:
        return [
            r"\b(berapa|brp|spill harga|price|cek harga|hrg)\b",
            r"\b(ready|masih ada|stok ulang|restock|kapan restock|tersedia)\b",
            r"\b(cara order|cara pesan|checkout|co|keranjang kuning|beli di mana|spill tautan|link)\b",
            r"\b(bisa cod|bayar di tempat|bisa kirim|ongkir|ongkos kirim)\b",
            r"\b(grosir|moq|reseller|dropship|ambil banyak|lusinan|kodian|maklon|jahit)\b",
            r"\b(ukuran (s|m|l|xl|xxl|jumbo)|size (s|m|l|xl|xxl|jumbo))\b",
            r"\b(ada warna|warna apa aja|mau warna)\b",
        ]

    def get_price_friction_patterns(self) -> Dict[str, List[str]]:
        return {
            "expensive": [
                r"\b(mahal|kemahalan|terlalu mahal|overpriced|ga worth|tidak sepadan|kantong jebol|boncos|kemahalan banget)\b"
            ],
            "competitor_comparison": [
                r"\b(toko kompetitor|toko sebelah|lapak sebelah|olshop sebelah|tempat lain|shopee sebelah)\b",
                r"\b(lebih murah di|di sebelah cuma|sebelah jual|harga sebelah)\b"
            ],
            "bargain": [
                r"\b(bisa kurang|bisa nego|diskon dong|minta diskon|potongan harga|free ongkir|gratis ongkir)\b"
            ]
        }

    def get_quality_friction_patterns(self) -> Dict[str, List[str]]:
        return {
            "material_thin": [
                r"\b(menerawang|nerawang|tembus pandang|bahan tipis|kain tipis|nerawang parah)\b",
                r"\b(panas|gerah|bikin gerah|kain kasar|bahan kasar|gatal)\b"
            ],
            "sizing_issue": [
                r"\b(terlalu kecil|kekecilan|terlalu besar|kebesaran|lingkar dada sempit)\b",
                r"\b(tidak sesuai ukuran|size chart salah|kependekan|sempit banget)\b"
            ],
            "stitching": [
                r"\b(jahitan|jahitannya|jaitan)\b.*\b(rusak|lepas|terlepas|brodol|miring|jelek|cacat|sobek|robek)\b",
                r"\b(benang terurai|benang acak|sobek|robek|bolong|cacat produksi)\b"
            ],
            "shipping_delay": [
                r"\b(pengiriman lama|lama sampai|belum sampai|lelet|paket lambat|ekspedisi lelet)\b",
                r"\b(seminggu belum dikirim|lama banget prosesnya|kapan dikirim)\b"
            ],
            "service": [
                r"\b(slow respon|lambat balas|admin judes|admin jutek|pelayanan buruk|chat tidak dibalas)\b",
                r"\b(kecewa parah|kecewa banget|zonk|menyesal beli|nyesel)\b"
            ]
        }

    def extract_attributes(self, raw_text: str, clean_text: str) -> Dict[str, List[str]]:
        combined = f"{raw_text} {clean_text}".lower()
        found_sizes = [sz.upper() for sz in self.sizes if re.search(rf"\b{re.escape(sz)}\b", combined)]
        found_colors = [c.title() for c in self.colors if re.search(rf"\b{re.escape(c)}\b", combined)]
        found_fabrics = [f.title() for f in self.fabrics if re.search(rf"\b{re.escape(f)}\b", combined)]

        return {
            "sizes": sorted(list(set(found_sizes))),
            "colors": sorted(list(set(found_colors))),
            "fabrics": sorted(list(set(found_fabrics)))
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

        # Quantitative XGBoost context
        pred_units = forecast_data.get("predicted_units", 0) if forecast_data else 0
        growth_pct = forecast_data.get("predicted_growth_pct", 0.0) if forecast_data else 0.0
        has_forecast = forecast_data is not None

        # Pillar 1 - Margin & Pricing Power (Exploiting Competitor Thin/Stitching Flaws)
        comp_thin_fabric = 0
        comp_names = []
        for c in comp_records:
            thin = c.get("friction_categories", {}).get("material_thin", 0)
            stitch = c.get("friction_categories", {}).get("stitching", 0)
            if thin >= 2 or stitch >= 2 or c.get("friction_rate", 0) > 0.18:
                comp_thin_fabric += (thin + stitch)
                comp_names.append(c["brand_name"])

        if comp_thin_fabric >= 2:
            brands = ", ".join(set(comp_names))
            pricing_action = (
                f"1. Naikkan harga jual SKU {category} sebesar 12% - 18% atau buat varian 'Heavyweight/Premium'.\n"
                f"2. Ganti angle konten iklan: sertakan uji lampu/cahaya untuk membuktikan 'Garansi Anti-Nerawang 100%'.\n"
                f"3. Tonjolkan spesifikasi gramasi kain (GSM) dan standar jahitan ganda rantai."
            )
            recs.append(PrescriptiveRecommendation(
                workspace_id=workspace_db_id,
                pillar="PRICING_MARGIN",
                title=f"Eksploitasi Celah Kualitas: Posisikan '{category}' Lebih Premium",
                target_brand="Own Brand",
                target_category=category,
                what_happened=(
                    f"Ditemukan {comp_thin_fabric} keluhan kualitas serius pada produk kompetitor ({brands}). "
                    f"Konsumen mengeluhkan bahan menerawang dan jahitan brodol/miring."
                ),
                why_it_matters=(
                    f"Pasar kompetitor lelah dengan barang murah berkualitas rendah. Konsumen bersedia membayar ekstra "
                    f"asalkan ada jaminan kain tebal (gramasi tinggi) dan tidak tembus pandang."
                ),
                action_recommendation=pricing_action,
                financial_impact_est="+Rp 18.500.000 / bulan (Margin ekspansi +3.5% per SKU)",
                urgency="HIGH"
            ))

        # Pillar 1 - Own Brand Price Resistance Mitigation
        for o in own_records:
            price_res = o.get("price_resistance_rate", 0)
            price_comp = o.get("price_types", {}).get("competitor_comparison", 0)
            price_exp = o.get("price_types", {}).get("expensive", 0)
            if (price_comp + price_exp) >= 3 or price_res > 0.15:
                recs.append(PrescriptiveRecommendation(
                    workspace_id=workspace_db_id,
                    pillar="PRICING_MARGIN",
                    title=f"Redakan Friksi Harga '{category}': Terapkan Bundle Value",
                    target_brand=o["brand_name"],
                    target_category=category,
                    what_happened=(
                        f"{round(price_res * 100, 1)}% interaksi pada {category} mengeluhkan harga kemahalan "
                        f"atau membandingkannya dengan lapak kompetitor."
                    ),
                    why_it_matters=(
                        f"Menurunkan harga satuan akan mendegradasi persepsi brand. Namun pengabaian friksi ini "
                        f"akan mengalihkan conversion rate ke kompetitor harga murah."
                    ),
                    action_recommendation=(
                        f"1. Pertahankan harga satuan, luncurkan paket 'Bundle 2 Pcs Diskon 15% + Free Totebag'.\n"
                        f"2. Perjelas added value di deskripsi: garansi tukar size tanpa ribet & gratis ongkir pengembalian."
                    ),
                    financial_impact_est="Mencegah drop omzet ~Rp 12.000.000 dan menaikkan Average Order Value (AOV) 24%",
                    urgency="MEDIUM"
                ))

        # Pillar 2 - Unmet Market Demand (Sizes & Colors fused with XGBoost Surge Forecast)
        all_records = own_records + comp_records
        size_demand = {}
        color_demand = {}
        for r in all_records:
            for sz, cnt in r.get("requested_sizes", {}).items():
                size_demand[sz] = size_demand.get(sz, 0) + cnt
            for cl, cnt in r.get("requested_colors", {}).items():
                color_demand[cl] = color_demand.get(cl, 0) + cnt

        top_sizes = [(sz, cnt) for sz, cnt in size_demand.items() if cnt >= 2]
        if top_sizes:
            sizes_str = ", ".join([f"{sz} ({cnt}x)" for sz, cnt in top_sizes])
            size_names = ", ".join([sz for sz, _ in top_sizes])
            primary_size = top_sizes[0][0]

            if has_forecast and growth_pct > 0:
                allocated_units = int(pred_units * 0.25)
                what_happened = (
                    f"Model XGBoost memprediksi lonjakan permintaan +{growth_pct}% ({int(pred_units)} pcs dalam 14 hari) "
                    f"yang dipicu eskalasi interaksi medsos. Calon pembeli mendominasi permintaan size khusus: {sizes_str}."
                )
                action_rec = (
                    f"1. Alokasikan 25% kapasitas produksi (~{allocated_units} pcs) khusus untuk ukuran {size_names}.\n"
                    f"2. Buka Pre-Order batch Big Size sekarang untuk mengunci omzet sebelum jadwal jahit dimulai."
                )
                financial_est = f"+Rp {int(pred_units * 139000):,} proyeksi GMV (+{growth_pct}% lonjakan order 14 hari)"
            else:
                what_happened = f"Permintaan ukuran khusus berulang kali ditanyakan calon pembeli: {sizes_str} namun belum tersedia."
                action_rec = (
                    f"1. Alokasikan 25% kapasitas cutting & jahit batch berikutnya khusus ukuran {size_names}.\n"
                    f"2. Buka sistem Pre-Order eksklusif batch Big Size untuk mengunci omzet sebelum produksi massal."
                )
                financial_est = "+Rp 22.000.000 potensi omzet dari unserved segment"

            recs.append(PrescriptiveRecommendation(
                workspace_id=workspace_db_id,
                pillar="UNMET_DEMAND",
                title=f"Tangkap Permintaan Size Tersembunyi pada '{category}'",
                target_brand="Own Brand",
                target_category=category,
                what_happened=what_happened,
                why_it_matters="Segmen Big Size / Jumbo memiliki loyalitas tinggi karena langkanya opsi berkualitas di pasar lokal.",
                action_recommendation=action_rec,
                financial_impact_est=financial_est,
                urgency="HIGH"
            ))

        top_colors = [(cl, cnt) for cl, cnt in color_demand.items() if cnt >= 2]
        if top_colors:
            colors_str = ", ".join([f"{cl} ({cnt}x)" for cl, cnt in top_colors])
            color_names = ", ".join([cl for cl, _ in top_colors])
            recs.append(PrescriptiveRecommendation(
                workspace_id=workspace_db_id,
                pillar="UNMET_DEMAND",
                title=f"Tren Warna Terpanas '{category}': Segera Restock {top_colors[0][0]}",
                target_brand="Own Brand",
                target_category=category,
                what_happened=f"Warna {colors_str} mendominasi pertanyaan calon pembeli pada postingan produk ini.",
                why_it_matters="Siklus tren warna fashion berputar cepat. Kehabisan stok warna primadona membuang leads aktif.",
                action_recommendation=f"Prioritaskan pembelian roll kain & celupan warna {color_names} untuk batch restock tercepat.",
                financial_impact_est="+Rp 15.400.000 GMV tambahan dengan perputaran stok < 14 hari",
                urgency="MEDIUM"
            ))

        # Pillar 3 - Deadstock Mitigation fused with XGBoost Drop Forecast
        for o in own_records:
            buying_rate = o.get("buying_intent_rate", 0)
            friction_rate = o.get("friction_rate", 0)
            comments_count = o.get("comment_count", 0)

            is_drop_alert = (has_forecast and growth_pct < -5.0) or (comments_count >= 5 and buying_rate < 0.12) or (friction_rate > 0.25)
            if is_drop_alert:
                if has_forecast and growth_pct < 0:
                    what_happened = (
                        f"Model XGBoost memprediksi kontraksi permintaan sebesar {growth_pct}% dalam 14 hari ke depan. "
                        f"Rasio buying intent medsos rendah ({round(buying_rate * 100, 1)}%) mengonfirmasi terjadinya market fatigue."
                    )
                    action_rec = (
                        f"1. Pangkas kuota jahit batch berikutnya sebesar 50% atau hentikan produksi SKU {category}.\n"
                        f"2. Alihkan stok kain gulungan yang belum terpotong ke SKU dengan growth rate positif.\n"
                        f"3. Jalankan clearance bundle promo untuk mengamankan likuiditas modal kerja."
                    )
                    financial_est = f"Menyelamatkan modal kerja ~Rp {abs(int(pred_units * 95000)):,} dari risiko deadstock"
                else:
                    what_happened = (
                        f"Buying intent rate pada {category} hanya {round(buying_rate * 100, 1)}%, "
                        f"sementara friction & fatigue mencapai {round(friction_rate * 100, 1)}%."
                    )
                    action_rec = (
                        f"1. Potong alokasi jadwal jahit batch berikutnya sebesar 50% atau hentikan total (kill SKU).\n"
                        f"2. Berikan promo bundle clearance untuk mengosongkan inventori lama."
                    )
                    financial_est = "Menyelamatkan ~Rp 28.000.000 modal kerja dari potensi stok mati"

                recs.append(PrescriptiveRecommendation(
                    workspace_id=workspace_db_id,
                    pillar="DEADSTOCK_MITIGATION",
                    title=f"Peringatan Risiko Deadstock: Kurangi Alokasi Produksi '{category}'",
                    target_brand=o["brand_name"],
                    target_category=category,
                    what_happened=what_happened,
                    why_it_matters="Minat pasar terhadap model ini mengalami titik jenuh. Restock normal berisiko mengunci modal kerja pada tumpukan gudang.",
                    action_recommendation=action_rec,
                    financial_impact_est=financial_est,
                    urgency="HIGH"
                ))

        return recs
