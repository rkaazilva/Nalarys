"""
Unit & Integration Tests for Milestone 3:
Indonesian Sarcasm Detection, Negation Handling, Optional LLM Context + Local Fallback,
Manual Sentiment Accuracy Evaluation, and Reproducible Benchmark.
"""

import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.database.models import Base, Comment, CommentAnalysis, Post, Workspace
from src.nlp.classifiers import IntentClassifier, detect_sarcasm_local
from src.nlp.sentiment_eval import (
    evaluate_sentiment_records,
    evaluate_workspace_manual_sentiment,
)
from scripts.benchmark_sentiment import run_benchmark


class TestSentimentSarcasmAndEval(unittest.TestCase):
    def setUp(self):
        self.clf = IntentClassifier()
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_indonesian_sarcasm_detection_local(self):
        sarcastic_cases = [
            "Bagus banget sampe rusak baru dipake sehari",
            "Cepat banget nyampenya cuma sebulan",
            "Mantap sekali nunggu 2 jam baru dilayani",
            "Hebat bener baru dicuci sobek",
            "Juara banget bikin emosi",
            "Terbaik dalam mengecewakan pelanggan",
            "Pintar sekali ngelesnya pas ditanya resi",
            "Sukses terus tipunya ya kak",
            "Keren banget 😒 baru dipakai udah luntur",
            "Luar biasa mahal tapi bahan kayak saringan tahu",
            "Selamat uangku hilang di toko ini 😤",
            "Iyadeh paling cepet pengirimannya sampe lebaran tahun depan 🙄",
            "Wah mantap banget paketnya dateng pecah semua 👏",
            "Cepat sekali nyampenya, order bulan lalu baru nyampe sekarang",
            "Paling bener emang belanja di sini kalau mau nunggu sebulan",
        ]
        for text in sarcastic_cases:
            with self.subTest(text=text):
                res = self.clf.classify_sentiment(text, use_llm=False)
                self.assertEqual(res["label"], "negative", f"Failed sarcasm label for: {text} -> {res}")
                self.assertTrue(res["sarcasm_detected"], f"Expected sarcasm_detected=True for: {text}")
                self.assertEqual(res["method"], "local_sarcasm")
                self.assertIn("reason", res)
                self.assertTrue(len(res["reason"]) > 0)

        # Genuine praise must NOT be falsely flagged as sarcasm
        genuine_cases = [
            "Mantap banget kopinya, baristanya ramah 🔥",
            "Cepat banget nyampenya! Makasih kak 😍",
            "Seru banget acaranya kemaren, acaranya pecah habis! 🥳",
        ]
        for text in genuine_cases:
            with self.subTest(genuine=text):
                res = self.clf.classify_sentiment(text, use_llm=False)
                self.assertEqual(res["label"], "positive")
                self.assertFalse(res["sarcasm_detected"])

    def test_negation_flips_double_negation_and_concessive_contrast(self):
        # Single negation flips positive -> negative
        neg_flips = [
            "Bahannya tidak bagus dan kurang nyaman",
            "Pelayanannya ga ramah sama sekali",
            "Pengiriman belum cepat, masih aja telat",
            "Harganya gak worth it",
            "Barang tidak sesuai deskripsi",
        ]
        for text in neg_flips:
            with self.subTest(neg_flip=text):
                res = self.clf.classify_sentiment(text, use_llm=False)
                self.assertEqual(res["label"], "negative", f"Expected negative for: {text} -> {res}")

        # Double negation & negated negative -> positive
        pos_double_neg = [
            "Rasanya tidak mengecewakan sama sekali",
            "Beli di sini ga nyesel beneran",
            "Kualitas jahitannya bukan kaleng-kaleng",
            "Harganya ga mahal dan pengirimannya tanpa kendala",
        ]
        for text in pos_double_neg:
            with self.subTest(double_neg=text):
                res = self.clf.classify_sentiment(text, use_llm=False)
                self.assertEqual(res["label"], "positive", f"Expected positive for: {text} -> {res}")

        # Concessive contrast ("... sih tapi ...")
        self.assertEqual(
            self.clf.classify_sentiment("Warnanya bagus sih, tapi bahannya tipis dan nerawang", use_llm=False)["label"],
            "negative",
        )
        self.assertEqual(
            self.clf.classify_sentiment("Awalnya oke tapi lama-lama zonk", use_llm=False)["label"],
            "negative",
        )
        self.assertEqual(
            self.clf.classify_sentiment("Harganya agak mahal sih tapi bahannya adem dan nyaman banget", use_llm=False)["label"],
            "positive",
        )

    def test_custom_lexicon_priority_preserved(self):
        # Matches compatibility contract in test_watchlist_custom_lexicon_manual_override_and_pov
        res = self.clf.classify_sentiment(
            "antri_panjang banget tp enak",
            custom_pos_words=["antri_panjang"],
            use_llm=False,
        )
        self.assertEqual(res["label"], "positive")
        self.assertFalse(res["sarcasm_detected"])

        # Custom negative overrides positive default word
        res_neg = self.clf.classify_sentiment(
            "gaskeun_bangkrut ini mah",
            custom_neg_words=["gaskeun_bangkrut", "gaskeun"],
            use_llm=False,
        )
        self.assertEqual(res_neg["label"], "negative")

        # Negated custom positive word flips to negative
        res_neg_custom = self.clf.classify_sentiment(
            "pelayanannya tidak oke_banget",
            custom_pos_words=["oke_banget"],
            use_llm=False,
        )
        self.assertEqual(res_neg_custom["label"], "negative")

        # Negated custom negative word flips to positive/neutral
        res_pos_custom = self.clf.classify_sentiment(
            "produknya gak gaskeun_bangkrut kok",
            custom_neg_words=["gaskeun_bangkrut"],
            use_llm=False,
        )
        self.assertEqual(res_pos_custom["label"], "positive")

    def test_classify_all_and_topic_no_duplicate_llm_calls(self):
        with patch.object(
            self.clf,
            "_classify_sentiment_llm_context",
            return_value={
                "label": "negative",
                "score": 0.92,
                "method": "llm_openai",
                "sarcasm_detected": True,
                "reason": "Sarkasme terdeteksi LLM",
            },
        ) as mock_llm:
            out = self.clf.classify_all(
                clean_text="bagus banget sampe rusak",
                raw_text="Bagus banget sampe rusak",
                post_context="Tas kulit",
                use_llm=True,
            )
            self.assertEqual(mock_llm.call_count, 1)
            self.assertEqual(out["sentiment"]["label"], "negative")
            self.assertEqual(out["topic"], "Keluhan & Risiko")

            # Direct classify_topic without precomputed sentiment_label must force use_llm=False
            topic_only = self.clf.classify_topic("Bagus banget sampe rusak")
            self.assertEqual(topic_only, "Keluhan & Risiko")
            self.assertEqual(mock_llm.call_count, 1)

    def test_optional_llm_context_success_and_automatic_fallback(self):
        env_keys = [
            "SENTIMENT_LLM_ENABLED",
            "SENTIMENT_LLM_PROVIDER",
            "SENTIMENT_LLM_API_KEY",
            "GEMINI_API_KEY",
            "OPENAI_API_KEY",
            "SENTIMENT_LLM_BASE_URL",
            "SENTIMENT_LLM_MODEL",
        ]
        saved = {k: os.environ.get(k) for k in env_keys}
        try:
            for k in env_keys:
                os.environ.pop(k, None)

            # 1. Unconfigured API key + use_llm=True -> automatic fallback
            res_unconf = self.clf.classify_sentiment("Bagus banget sampe rusak", use_llm=True)
            self.assertEqual(res_unconf["method"], "llm_fallback_local")
            self.assertEqual(res_unconf["label"], "negative")
            self.assertTrue(res_unconf["sarcasm_detected"])

            # 2. Mocked OpenAI-compatible HTTP success via env SENTIMENT_LLM_ENABLED=true
            os.environ["SENTIMENT_LLM_ENABLED"] = "true"
            os.environ["SENTIMENT_LLM_PROVIDER"] = "openai_compatible"
            os.environ["SENTIMENT_LLM_API_KEY"] = "test-key-123"
            os.environ["SENTIMENT_LLM_BASE_URL"] = "https://mock.llm.local/v1"

            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "label": "negative",
                                    "sarcasm_detected": True,
                                    "reason": "Pujian ironis atas keterlambatan ekstrem",
                                }
                            )
                        }
                    }
                ]
            }
            with patch("src.nlp.classifiers.httpx.post", return_value=mock_resp) as mock_post:
                res_oai = self.clf.classify_sentiment(
                    "Cepat banget nyampenya cuma sebulan",
                    post_context="Promo kirim kilat",
                )
                self.assertEqual(mock_post.call_count, 1)
                self.assertEqual(res_oai["method"], "llm_openai_compatible")
                self.assertEqual(res_oai["label"], "negative")
                self.assertTrue(res_oai["sarcasm_detected"])

            # 3. Malformed JSON from LLM -> automatic fallback to local
            bad_resp = MagicMock()
            bad_resp.status_code = 200
            bad_resp.json.return_value = {"choices": [{"message": {"content": "NOT_JSON_AT_ALL"}}]}
            with patch("src.nlp.classifiers.httpx.post", return_value=bad_resp):
                res_bad_json = self.clf.classify_sentiment("Cepat banget nyampenya cuma sebulan", use_llm=True)
                self.assertEqual(res_bad_json["method"], "llm_fallback_local")
                self.assertEqual(res_bad_json["label"], "negative")

            # 4. Network/exception from LLM -> automatic fallback to local
            with patch("src.nlp.classifiers.httpx.post", side_effect=RuntimeError("timeout")):
                res_err = self.clf.classify_sentiment("Mantap kopinya 🔥", use_llm=True)
                self.assertEqual(res_err["method"], "llm_fallback_local")
                self.assertEqual(res_err["label"], "positive")

            # 5. Mocked Gemini SDK success
            os.environ["SENTIMENT_LLM_PROVIDER"] = "gemini"
            os.environ["SENTIMENT_LLM_API_KEY"] = "gem-test-key"
            fake_genai = MagicMock()
            fake_client = MagicMock()
            fake_client.models.generate_content.return_value = SimpleNamespace(
                text='{"label": "positive", "sarcasm_detected": false, "reason": "Pujian tulus"}'
            )
            fake_genai.Client.return_value = fake_client
            fake_google_pkg = SimpleNamespace(genai=fake_genai)
            with patch.dict(sys.modules, {"google": fake_google_pkg, "google.genai": fake_genai}):
                res_gem = self.clf.classify_sentiment("Kopinya mantap banget!", use_llm=True)
                self.assertEqual(res_gem["method"], "llm_gemini")
                self.assertEqual(res_gem["label"], "positive")
                self.assertFalse(res_gem["sarcasm_detected"])
        finally:
            for k, val in saved.items():
                if val is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = val

    def test_workspace_manual_sentiment_evaluation_and_zero_sample_na(self):
        db = self.SessionLocal()
        try:
            ws = Workspace(
                workspace_id="ws_eval_test",
                name="Eval Test Brand",
                domain_type="fnb_retail",
                custom_positive_words=["antri_panjang"],
            )
            db.add(ws)
            db.flush()

            # 0 manual samples -> N/A (None)
            empty_eval = evaluate_workspace_manual_sentiment(db, ws.id, use_llm=False)
            self.assertFalse(empty_eval["has_samples"])
            self.assertEqual(empty_eval["total_manual_samples"], 0)
            self.assertIsNone(empty_eval["accuracy_pct"])
            self.assertIsNone(empty_eval["macro_f1"])
            self.assertEqual(empty_eval["confusion_matrix_df"].shape, (3, 3))

            post = Post(
                workspace_id=ws.id,
                post_id="IG_EVAL_1",
                platform="instagram",
                brand_name="eval_brand",
                brand_type="own",
                content_text="Promo kopi spesial",
            )
            db.add(post)
            db.flush()

            # 4 manual corrected comments + 1 non-manual comment (must be excluded!)
            c1 = Comment(workspace_id=ws.id, post_id=post.id, comment_id="E1", author="u1", text_raw="Mantap banget kopinya 🔥")
            c2 = Comment(workspace_id=ws.id, post_id=post.id, comment_id="E2", author="u2", text_raw="Bagus banget sampe rusak baru dipake")
            c3 = Comment(workspace_id=ws.id, post_id=post.id, comment_id="E3", author="u3", text_raw="Kak jam buka hari minggu jam berapa?")
            c4 = Comment(workspace_id=ws.id, post_id=post.id, comment_id="E4", author="u4", text_raw="Biasa aja sih kopinya", text_clean="biasa")
            c_auto = Comment(workspace_id=ws.id, post_id=post.id, comment_id="E5", author="u5", text_raw="Jelek banget")
            db.add_all([c1, c2, c3, c4, c_auto])
            db.flush()

            db.add_all([
                CommentAnalysis(workspace_id=ws.id, comment_id=c1.id, sentiment="positive", is_manual_sentiment=True),
                CommentAnalysis(workspace_id=ws.id, comment_id=c2.id, sentiment="negative", is_manual_sentiment=True),
                CommentAnalysis(workspace_id=ws.id, comment_id=c3.id, sentiment="neutral", is_manual_sentiment=True),
                # Suppose human marked "Biasa aja sih kopinya" as negative, while local predicts neutral -> 1 misclassified
                CommentAnalysis(workspace_id=ws.id, comment_id=c4.id, sentiment="negative", is_manual_sentiment=True),
                CommentAnalysis(workspace_id=ws.id, comment_id=c_auto.id, sentiment="negative", is_manual_sentiment=False),
            ])
            db.commit()

            ev = evaluate_workspace_manual_sentiment(db, ws.id, use_llm=False)
            self.assertTrue(ev["has_samples"])
            self.assertEqual(ev["total_manual_samples"], 4)
            self.assertEqual(ev["correct_count"], 3)
            self.assertEqual(ev["accuracy_pct"], 75.0)
            self.assertGreater(ev["macro_f1"], 0.0)
            self.assertEqual(ev["sarcasm_flagged_count"], 1)
            self.assertEqual(ev["confusion_matrix_df"].shape, (3, 3))
            self.assertEqual(len(ev["misclassified_df"]), 1)
            self.assertEqual(ev["misclassified_df"].iloc[0]["comment_id"], "E4")
            self.assertEqual(ev["mode_used"], "local")
        finally:
            db.close()

    def test_indonesian_sarcasm_benchmark_thresholds(self):
        dataset_path = BASE_DIR / "data" / "benchmarks" / "indonesian_sarcasm_benchmark.json"
        self.assertTrue(dataset_path.exists())

        with open(dataset_path, "r", encoding="utf-8") as f:
            raw_ds = json.load(f)
        samples = raw_ds["samples"]
        self.assertGreaterEqual(len(samples), 40)

        sarc_and_neg = [
            s for s in samples
            if s.get("category") in ("sarcasm", "negation_flip", "double_negation")
        ]
        self.assertGreaterEqual(len(sarc_and_neg), 16)

        report = run_benchmark(dataset_path=dataset_path, use_llm=False)
        self.assertGreaterEqual(report["accuracy_pct"], 85.0)
        self.assertGreaterEqual(report["sarcasm_subset"]["accuracy_pct"], 85.0)
        self.assertGreaterEqual(report["negation_subset_accuracy_pct"], 85.0)
        self.assertTrue(report["fallback_check"]["passed"])


if __name__ == "__main__":
    unittest.main()
