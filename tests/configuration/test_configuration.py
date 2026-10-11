import tempfile
import unittest
from pathlib import Path

from app.configuration import load_configuration


class ConfigurationLoaderTest(unittest.TestCase):
    def test_ignores_full_line_comments_and_preserves_comment_markers_in_strings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                "// Configuración de ejemplo\n"
                "{\n"
                "  // URL remota\n"
                '  "url": "https://example.com/repo.git"\n'
                "}\n",
                encoding="utf-8",
            )

            self.assertEqual(
                load_configuration(path),
                {"url": "https://example.com/repo.git"},
            )
