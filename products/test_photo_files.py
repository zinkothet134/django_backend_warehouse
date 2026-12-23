from io import BytesIO
from unittest import TestCase

from PIL import Image
from .photo_files import MAX_PHOTO, MAX_THUMBNAIL, MAX_UPLOAD, PhotoProblem, prepare_product_photo


class ProductPhotoFileTests(TestCase):
    def test_compressed_photos_are_jpeg_and_metadata_is_removed(self):
        original = BytesIO()
        pic = Image.new("RGBA", (1800, 2400), (0, 0, 0, 0))
        pic.save(original, format="PNG")
        original.seek(0)
        full, thumb = prepare_product_photo(original)
        self.assertLessEqual(len(full), MAX_PHOTO)
        self.assertLessEqual(len(thumb), MAX_THUMBNAIL)
        for raw, limit in [(full, 1280), (thumb, 320)]:
            with Image.open(BytesIO(raw)) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertEqual(image.mode, "RGB")
                self.assertLessEqual(max(image.size), limit)
                self.assertFalse(image.getexif())
                self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))

    def test_exif_rotation_honored(self):
        source = BytesIO()
        image = Image.new("RGB", (100, 200), "red")
        exif = image.getexif()
        exif[274] = 6
        image.save(source, format="JPEG", exif=exif)
        source.seek(0)
        full, _ = prepare_product_photo(source)
        with Image.open(BytesIO(full)) as result:
            self.assertEqual(result.size, (200, 100))
            self.assertFalse(result.getexif())

    def test_invalid_unsupported_oversized_and_animated_images(self):
        for raw in (b"", b"not an image", b"x" * (MAX_UPLOAD + 1)):
            with self.assertRaises(PhotoProblem):
                prepare_product_photo(BytesIO(raw))
        source = BytesIO()
        Image.new("RGB", (20, 20)).save(source, format="GIF")
        source.seek(0)
        with self.assertRaises(PhotoProblem):
            prepare_product_photo(source)

    def test_complex_photo_fits_size_caps(self):
        source = BytesIO()
        Image.effect_noise((1280, 1280), 75).convert("RGB").save(source, format="JPEG", quality=95)
        source.seek(0)
        full, thumb = prepare_product_photo(source)
        self.assertLessEqual(len(full), MAX_PHOTO)
        self.assertLessEqual(len(thumb), MAX_THUMBNAIL)
