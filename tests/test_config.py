import unittest
from pathlib import Path

from voicedoc.config import Config, parse_env_file, parse_retention
from tests.helpers import make_cfg, TmpTestCase


class ConfigTests(TmpTestCase):
    def test_parse_env_file(self):
        text = '# c\nA=1\nexport B="two words"\nC=x # inline\nD=\'q\'\n\nbad line\n'
        self.assertEqual(parse_env_file(text), {"A": "1", "B": "two words", "C": "x", "D": "q"})

    def test_retention(self):
        self.assertEqual(parse_retention("delete"), ("delete", None))
        self.assertEqual(parse_retention("KEEP"), ("keep", None))
        self.assertEqual(parse_retention("days:14"), ("days", 14))
        for bad in ("days:x", "days:-1", "forever"):
            with self.assertRaises(ValueError):
                parse_retention(bad)

    def test_defaults_and_paths(self):
        cfg = make_cfg(self.tmp)
        self.assertEqual(cfg.chunk_sec, 600)
        self.assertEqual(cfg.fmt_base_url, cfg.base_url)       # blank formatter URL -> OpenRouter
        self.assertTrue(cfg.zdr)
        self.assertEqual(cfg.data_collection, "deny")
        self.assertEqual(cfg.recordings_dir, self.tmp / "data" / "recordings")
        self.assertEqual(cfg.mic_spec(), ":0")
        self.assertEqual(make_cfg(self.tmp, MIC_DEVICE=":Mic").mic_spec(), ":Mic")

    def test_relative_data_dir_resolves_against_root(self):
        cfg = Config.from_values({"DATA_DIR": "data"}, root=self.tmp)
        self.assertEqual(cfg.data_dir, self.tmp / "data")

    def test_env_overrides_file(self):
        f = self.tmp / ".env"
        f.write_text("STT_MODEL=from-file\nCHUNK_MINUTES=3\n")
        cfg = Config.load(f, environ={"STT_MODEL": "from-env"})
        self.assertEqual(cfg.stt_model, "from-env")
        self.assertEqual(cfg.chunk_sec, 180)

    def test_validate(self):
        self.assertEqual(make_cfg(self.tmp).validate(), [])
        bad = make_cfg(self.tmp, OPENROUTER_API_KEY="", DETECT_MODE="x", OUTPUT_FORMATS="pdf")
        self.assertEqual(len(bad.validate()), 3)

    def test_json_options_validated(self):
        with self.assertRaises(ValueError):
            make_cfg(self.tmp, STT_PROVIDER_OPTIONS="[1]")


if __name__ == "__main__":
    unittest.main()
