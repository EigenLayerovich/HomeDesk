"""
Checks against this computer's real clipboard (Windows, macOS or X11). They replace its
contents, so they only run when asked:

    HOMEDESK_TEST_CLIPBOARD=1 python -m unittest discover tests
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))


@unittest.skipUnless(os.environ.get("HOMEDESK_TEST_CLIPBOARD"), "would replace the clipboard")
class SystemClipboardTest(unittest.TestCase):
    def setUp(self):
        import clipsync
        self.m = clipsync
        self.c = clipsync.make_clipboard()
        self.assertIsNot(type(self.c), clipsync._Clipboard, "no native clipboard access")

    def test_text(self):
        n = self.c.counter()
        self.c.write("Zeile 1\nСтрока 2 🚀")
        self.assertNotEqual(self.c.counter(), n)
        self.assertEqual(self.m.normalize(self.c.read()), "Zeile 1\nСтрока 2 🚀")
        self.assertEqual(list(self.c.read_files()), [])
        self.assertIsNone(self.c.read_image())
        self.assertFalse(self.c.secret())

    def test_image(self):
        from PIL import Image
        im = Image.new("RGBA", (300, 200), (200, 40, 40, 128))
        im.paste((0, 0, 255, 255), (10, 10, 60, 60))
        self.c.write_image(self.m.encode_png(im), im)
        got = self.c.read_image()
        got = self.m.open_image(got) if isinstance(got, bytes) else got
        self.assertEqual(self.m.image_hash(got), self.m.image_hash(im))
        self.assertFalse(self.c.read())

    def test_files(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            paths = [os.path.join(d, n) for n in ("notes.txt", "Отчёт 2026 «ü».pdf", "with space & 'quote'.txt")]
            for p in paths:
                Path(p).write_text("x")
            os.mkdir(os.path.join(d, "Folder"))
            paths.append(os.path.join(d, "Folder"))
            self.c.write_files(paths)
            got = self.c.read_files()
            self.assertEqual(len(got), 4)
            for a, b in zip(got, paths):
                self.assertTrue(os.path.samefile(a, b), (a, b))


if __name__ == "__main__":
    unittest.main()
