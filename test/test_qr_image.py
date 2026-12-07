"""The QR code must really scan - checked with a real QR reader (zxing-cpp) when it's installed."""
import os
import tempfile
import unittest

from lib.util.qr_image import write_qr_png, write_solid_png

try:
    from PIL import Image
except ImportError:
    Image = None
try:
    import zxingcpp
except ImportError:
    zxingcpp = None


class TestQrImage(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def path(self, name):
        return os.path.join(self.folder, name)

    def test_png_is_valid_and_sized(self):
        width = write_qr_png("http://192.168.0.67:8099/", self.path("qr.png"), scale=10, border=4)
        with open(self.path("qr.png"), "rb") as f:
            self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
        self.assertEqual(width, (25 + 8) * 10)       # version 2 QR is 25 modules, plus 4 on each side
        if Image:
            with Image.open(self.path("qr.png")) as image:
                self.assertEqual(image.size, (width, width))
                self.assertEqual(image.getpixel((0, 0)), 255)          # quiet zone is white
                self.assertEqual(image.getpixel((45, 45)), 0)          # finder pattern corner is black

    @unittest.skipIf(zxingcpp is None or Image is None, "zxing-cpp / Pillow not installed")
    def test_it_really_scans(self):
        for text in ("http://192.168.0.67:8099/", "http://[fe80::1]:41234/", "http://10.0.0.5:65535/"):
            with self.subTest(text=text):
                write_qr_png(text, self.path("qr.png"))
                with Image.open(self.path("qr.png")) as image:
                    results = zxingcpp.read_barcodes(image)
                self.assertEqual([r.text for r in results], [text])

    def test_solid_texture(self):
        write_solid_png(self.path("white.png"))
        if Image:
            with Image.open(self.path("white.png")) as image:
                self.assertEqual((image.size, image.getpixel((3, 3))), ((8, 8), 255))


if __name__ == "__main__":
    unittest.main()
