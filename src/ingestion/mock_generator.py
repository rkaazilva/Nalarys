"""
Realistic Synthetic Mock Data Generator for Indonesian Fashion & Apparel E-commerce.
Generates rich social media posts and authentic comments with buying intent,
price sensitivity, unmet size/color requests, and competitor quality gaps.
"""

import json
import csv
import random
import datetime
from pathlib import Path
from typing import List, Dict, Any
from src.config import SAMPLE_DATA_DIR

BRANDS = [
    {"name": "AeroCloth Co", "type": "own"},
    {"name": "KoleksiMode Official", "type": "competitor"},
    {"name": "UrbanBasic ID", "type": "competitor"}
]

CATEGORIES = [
    {"category": "Oversized Heavyweight T-Shirt", "price_range": (119000, 169000)},
    {"category": "Gamis Linen Premium", "price_range": (189000, 249000)},
    {"category": "Kulot Crinkle Flowy", "price_range": (89000, 139000)},
    {"category": "Kemeja Flannel Tartan", "price_range": (149000, 199000)},
    {"category": "Vest Rajut Vintage", "price_range": (99000, 129000)}
]

# Realistic comment templates reflecting real Indonesian social commerce dynamics
COMMENT_POOLS = {
    "buying_intent": [
        "Min, berapa harganya? Bisa COD ga ya ke Bandung?",
        "Berapa min? Spill link shopee / keranjang kuningnya dong",
        "Ready size XXL ga min? Mau checkout warna Sage Green",
        "Kapan restok warna Broken White min? Dari kemarin kehabisan mulu",
        "Bisa pesan grosir min? Ada diskon kalau ambil 50 pcs?",
        "Min cara ordernya gimana? Mau size XL warna hitam ya",
        "Ongkir ke Surabaya berapa ya kak? Minat yang oversize",
        "Kak ada ukuran jumbo ga? Buat BB 85kg muat size apa ya?",
        "Keren banget modelnya! Checkout di mana min? Spill harga dong",
        "Warna mocca masih ada stok gak kak? Mau langsung bayar"
    ],
    "price_resistance": [
        "Kemahalan min, toko sebelah cuma 60 ribuan dapet bahan sama",
        "Bagus sih tapi harganya over budget bgt buat kaum mendingan",
        "Mahal bgt sekarang ya, di olshop sebelah dapet 2 pcs",
        "Bisa kurang ga harganya min? Atau ada voucher gratis ongkir?",
        "Pengen beli tapi harganya bikin kantong boncos euy",
        "Ga worth it harganya segini, lapak sebelah lebih murah banyak"
    ],
    "friction_competitor_quality": [
        "Zonk bgt beli di sini, bahannya nerawang parah dan tipis kayak saringan tahu!",
        "Kecewa bgt jahitannya brodol miring2, baru dicuci sekali langsung sobek",
        "Bahan panas dan gerah bgt, ga sesuai sama klaim di video!",
        "Ukurannya kekecilan padahal udah pesen XXL, size chartnya nipu nih",
        "Pengirimannya lama banget seminggu baru dikirim, kapok beli di sini",
        "Adminnya slow respon parah dan jutek bgt pas ditanya komplain barang cacat"
    ],
    "friction_own_feedback": [
        "Kak jahitannya di bagian lengan agak kurang rapi sedikit, tapi bahannya oke adem",
        "Pengiriman ekspedisinya agak lelet kemarin 4 hari baru sampe",
        "Min tolong perbanyak stok size XXL dong, cepet bgt abisnya"
    ],
    "positive_advocacy": [
        "Langganan di AeroCloth selalu mantul, bahan katun combednya tebel ga nerawang!",
        "Suka banget bahannya adem pol, jahitan rapih no debat!",
        "Udah order ke-3 kalinya, kualitas juara sesuai harga",
        "Jatuhnya bagus bgt di badan, recommended seller!"
    ]
}

def generate_mock_dataset(num_posts: int = 15) -> List[Dict[str, Any]]:
    """Generates a structured list of posts and comments."""
    dataset = []
    base_time = datetime.datetime.now() - datetime.timedelta(days=14)

    post_idx = 1
    for brand in BRANDS:
        for cat_info in CATEGORIES:
            post_id = f"POST_{brand['name'][:3].upper()}_{post_idx:03d}"
            posted_at = base_time + datetime.timedelta(days=random.randint(0, 12), hours=random.randint(1, 23))
            price = random.choice([
                cat_info["price_range"][0],
                (cat_info["price_range"][0] + cat_info["price_range"][1]) // 2,
                cat_info["price_range"][1]
            ])

            # Select comments based on brand archetype
            comments = []
            comment_id_counter = 1

            # 1. Buying Intent Comments
            is_deadstock_case = (brand["type"] == "own" and cat_info["category"] == "Vest Rajut Vintage")
            num_buying = 0 if is_deadstock_case else random.randint(3, 7)
            for _ in range(num_buying):
                text = random.choice(COMMENT_POOLS["buying_intent"])
                comments.append({
                    "comment_id": f"{post_id}_C{comment_id_counter:03d}",
                    "author": f"user_{random.randint(1000, 9999)}",
                    "text": text,
                    "timestamp": (posted_at + datetime.timedelta(hours=random.randint(1, 48))).isoformat()
                })
                comment_id_counter += 1

            # 2. Competitor vs Own dynamics
            if brand["type"] == "competitor":
                # Competitor has significant quality friction complaints (material thin, stitching)
                num_friction = random.randint(4, 8)
                for _ in range(num_friction):
                    text = random.choice(COMMENT_POOLS["friction_competitor_quality"])
                    comments.append({
                        "comment_id": f"{post_id}_C{comment_id_counter:03d}",
                        "author": f"buyer_{random.randint(1000, 9999)}",
                        "text": text,
                        "timestamp": (posted_at + datetime.timedelta(hours=random.randint(2, 60))).isoformat()
                    })
                    comment_id_counter += 1
            elif is_deadstock_case:
                # Own brand vest rajut has fatigue & complaints (benang brodol, gerah)
                for _ in range(7):
                    text = random.choice([
                        "Bahan rajutnya kasar dan gatal banget dipakai seharian, agak nyesel",
                        "Modelnya udah ketinggalan tren kak, kurang kekinian",
                        "Jahitannya di leher gampang lepas benangnya, mengecewakan",
                        "Panas banget gerah bahannya, ga kepake jadinya numpuk di lemari"
                    ])
                    comments.append({
                        "comment_id": f"{post_id}_C{comment_id_counter:03d}",
                        "author": f"shopper_{random.randint(1000, 9999)}",
                        "text": text,
                        "timestamp": (posted_at + datetime.timedelta(hours=random.randint(2, 50))).isoformat()
                    })
                    comment_id_counter += 1
            else:
                # Own brand gets price complaints on certain categories and requests for sizes/colors
                num_price = random.randint(2, 5) if cat_info["category"] == "Oversized Heavyweight T-Shirt" else random.randint(0, 2)
                for _ in range(num_price):
                    text = random.choice(COMMENT_POOLS["price_resistance"])
                    comments.append({
                        "comment_id": f"{post_id}_C{comment_id_counter:03d}",
                        "author": f"shopper_{random.randint(1000, 9999)}",
                        "text": text,
                        "timestamp": (posted_at + datetime.timedelta(hours=random.randint(2, 50))).isoformat()
                    })
                    comment_id_counter += 1

                # Positive reviews
                for _ in range(random.randint(2, 4)):
                    text = random.choice(COMMENT_POOLS["positive_advocacy"])
                    comments.append({
                        "comment_id": f"{post_id}_C{comment_id_counter:03d}",
                        "author": f"loyal_{random.randint(1000, 9999)}",
                        "text": text,
                        "timestamp": (posted_at + datetime.timedelta(hours=random.randint(1, 72))).isoformat()
                    })
                    comment_id_counter += 1

            random.shuffle(comments)

            post_record = {
                "post_id": post_id,
                "platform": random.choice(["instagram", "tiktok"]),
                "brand_name": brand["name"],
                "brand_type": brand["type"],
                "product_category": cat_info["category"],
                "price_mentioned": price,
                "content_text": (
                    f"New Release! Koleksi {cat_info['category']} terbaik untuk OOTD harianmu. "
                    f"Harga spesial launching Rp {price:,}. Dapatkan sekarang sebelum kehabisan!".replace(",", ".")
                ),
                "timestamp": posted_at.isoformat(),
                "metrics": {
                    "likes": random.randint(150, 4800),
                    "comments": len(comments)
                },
                "comment_list": comments
            }
            dataset.append(post_record)
            post_idx += 1

    return dataset


def save_mock_files():
    """Generates and saves mock datasets in JSON and CSV format."""
    dataset = generate_mock_dataset()
    json_path = SAMPLE_DATA_DIR / "mock_fashion_data.json"
    csv_path = SAMPLE_DATA_DIR / "mock_fashion_data.csv"

    # Save JSON
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(dataset, f, indent=2, ensure_ascii=False)
    print(f"Mock JSON saved: {json_path}")

    # Save Flattened CSV
    csv_rows = []
    for p in dataset:
        for c in p["comment_list"]:
            csv_rows.append({
                "post_id": p["post_id"],
                "platform": p["platform"],
                "brand_name": p["brand_name"],
                "brand_type": p["brand_type"],
                "product_category": p["product_category"],
                "price_mentioned": p["price_mentioned"],
                "post_text": p["content_text"],
                "likes": p["metrics"]["likes"],
                "comment_id": c["comment_id"],
                "comment_author": c["author"],
                "comment_text": c["text"],
                "comment_timestamp": c["timestamp"]
            })

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(csv_rows[0].keys()))
        writer.writeheader()
        writer.writerows(csv_rows)
    print(f"Mock CSV saved: {csv_path}")

    return json_path, csv_path


if __name__ == "__main__":
    save_mock_files()
