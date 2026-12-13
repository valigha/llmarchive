"""Run: python -m unittest discover -s tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import hf  # noqa: E402


class LinkTests(unittest.TestCase):
    def p(self, s):
        r = hf.parse_link(s)
        return r["repo"], r["revision"], r["path"], r["quant"]

    def test_links(self):
        self.assertEqual(self.p("https://huggingface.co/bartowski/Qwen2.5-7B-Instruct-GGUF"), ("bartowski/Qwen2.5-7B-Instruct-GGUF", "main", "", None))
        self.assertEqual(self.p("huggingface.co/a/b/tree/main"), ("a/b", "main", "", None))
        self.assertEqual(self.p("https://huggingface.co/a/b/blob/main/x.Q4_K_M.gguf"), ("a/b", "main", "x.Q4_K_M.gguf", None))
        self.assertEqual(self.p("https://huggingface.co/a/b/resolve/main/x.gguf?download=true"), ("a/b", "main", "x.gguf", None))
        self.assertEqual(self.p("hf.co/unsloth/gemma-3-12b-it-GGUF:Q4_K_M"), ("unsloth/gemma-3-12b-it-GGUF", "main", "", "Q4_K_M"))
        self.assertEqual(self.p("ollama run hf.co/a/b:Q8_0"), ("a/b", "main", "", "Q8_0"))
        self.assertEqual(self.p("meta-llama/Llama-3.1-8B"), ("meta-llama/Llama-3.1-8B", "main", "", None))
        self.assertEqual(self.p("https://huggingface.co/a/b/tree/main/Q4_K_M"), ("a/b", "main", "Q4_K_M", None))
        with self.assertRaises(hf.HFError):
            hf.parse_link("https://huggingface.co/datasets/a/b")
        with self.assertRaises(hf.HFError):
            hf.parse_link("hello")


class QuantTests(unittest.TestCase):
    def test_quants(self):
        cases = {
            "Llama-3.2-3B-Instruct-Q4_K_M.gguf": "Q4_K_M",
            "qwen2.5-7b-instruct-q5_k_m.gguf": "Q5_K_M",
            "model.IQ2_XXS.gguf": "IQ2_XXS",
            "gemma-3-27b-it-UD-Q4_K_XL.gguf": "UD-Q4_K_XL",
            "Q4_K_M/Big-Model-Q4_K_M-00001-of-00003.gguf": "Q4_K_M",
            "BF16/Big-Model-00002-of-00004.gguf": "BF16",
            "Meta-Llama-3-8B.f16.gguf": "F16",
            "phi-4-Q8_0.gguf": "Q8_0",
            "gpt-oss-20b-MXFP4.gguf": "MXFP4",
            "Qwen2.5-7B-Instruct-Q4_0_4_4.gguf": "Q4_0_4_4",
            "Qwen3-8B-Q6_K.gguf": "Q6_K",
        }
        for path, want in cases.items():
            self.assertEqual(hf.quant_of(path), want, path)
        self.assertIsNone(hf.quant_of("Qwen2.5-7B-Instruct.gguf"))
        self.assertEqual(hf.bits_of("Q4_K_M"), 4)
        self.assertEqual(hf.bits_of("UD-Q4_K_XL"), 4)
        self.assertEqual(hf.bits_of("IQ2_XXS"), 2)
        self.assertEqual(hf.bits_of("BF16"), 16)

    def test_grouping(self):
        files = [
            {"path": "README.md", "size": 1, "sha256": None},
            {"path": "m-Q4_K_M.gguf", "size": 100, "sha256": "a"},
            {"path": "Q8_0/m-Q8_0-00001-of-00002.gguf", "size": 100, "sha256": "b"},
            {"path": "Q8_0/m-Q8_0-00002-of-00002.gguf", "size": 50, "sha256": "c"},
            {"path": "mmproj-F16.gguf", "size": 5, "sha256": "d"},
        ]
        opts, extras, kind = hf.build_options(files)
        self.assertEqual(kind, "gguf")
        self.assertEqual([o["label"] for o in opts], ["Q4_K_M", "Q8_0"])
        self.assertEqual(opts[1]["size"], 150)
        self.assertTrue(opts[1]["split"])
        self.assertEqual(sorted(x["kind"] for x in extras), ["info", "mmproj"])

    def test_lora_is_extra(self):
        files = [
            {"path": "Qwen4-35B-A3B-Q8_0.gguf", "size": 100, "sha256": "a"},
            {"path": "Qwen4-35B-A3B-Uncensored-Repair-LoRA.gguf", "size": 5, "sha256": "b"},
            {"path": "Qwen4-35B-A3B-Uncensored-LoRA.gguf", "size": 5, "sha256": "c"},
            {"path": "mmproj-BF16.gguf", "size": 5, "sha256": "d"},
        ]
        opts, extras, _ = hf.build_options(files)
        self.assertEqual([o["label"] for o in opts], ["Q8_0"])
        self.assertEqual(sorted(x["kind"] for x in extras), ["lora", "lora", "mmproj"])
        # "Explora" or "Floral" in a model name must not count as LoRA
        opts, extras, _ = hf.build_options([{"path": "Floral-Explorer-Q4_K_M.gguf", "size": 1, "sha256": "x"}])
        self.assertEqual([o["label"] for o in opts], ["Q4_K_M"])


if __name__ == "__main__":
    unittest.main()
