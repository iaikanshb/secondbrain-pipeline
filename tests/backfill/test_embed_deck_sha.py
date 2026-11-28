import hashlib, os, tempfile, unittest

from backfill import integrate_figures as f


class EmbedDeckShaTest(unittest.TestCase):
    def test_same_page_number_resolves_by_deck_sha(self):
        v = tempfile.mkdtemp()
        os.makedirs(v + "/02-Resources/x")
        os.makedirs(v + "/03-Attachments")
        for n, c in {"A.pdf": b"a", "B.pdf": b"b"}.items():
            open(f"{v}/02-Resources/x/{n}", "wb").write(c)
            open(f"{v}/03-Attachments/{n[:-4]}-p004.png", "w").close()
        sb = hashlib.sha256(b"b").hexdigest()
        decks = ["A.pdf", "B.pdf"]
        self.assertEqual(f._embed_name(v, f"sha256:{sb}:p000004", decks),
                         "B-p004.png")
        self.assertEqual(f._embed_name(v, "sha256:" + "0" * 64 + ":p000004",
                                       decks), "")


if __name__ == "__main__":
    unittest.main()
