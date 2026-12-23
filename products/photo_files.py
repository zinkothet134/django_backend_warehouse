"""Validate, normalize and compress one catalog image into two sanitized JPEGs."""
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD = 10 * 1024 * 1024
MAX_PIXELS = 30_000_000
MAX_PHOTO = 300_000
MAX_THUMBNAIL = 45_000
FORMATS = {"JPEG", "PNG", "WEBP"}


class PhotoProblem(ValueError):
    pass


def encode_jpeg(source, sizes, qualities, max_bytes):
    image = source.copy()
    for size in sizes:
        image.thumbnail((size, size), Image.Resampling.LANCZOS)
        for quality in qualities:
            output = BytesIO()
            image.save(output, format="JPEG", quality=quality, optimize=True)
            if output.tell() <= max_bytes:
                return output.getvalue()
    raise PhotoProblem("Cannot compress this photo. Choose another image.")


def prepare_product_photo(upload):
    if getattr(upload, "size", 0) > MAX_UPLOAD:
        raise PhotoProblem("Choose an image up to 10 MB.")
    raw = upload.read(MAX_UPLOAD + 1)
    if not raw or len(raw) > MAX_UPLOAD:
        raise PhotoProblem("Choose an image up to 10 MB.")
    try:
        with Image.open(BytesIO(raw)) as source:
            if source.format not in FORMATS or getattr(source, "is_animated", False) or source.width * source.height > MAX_PIXELS:
                raise PhotoProblem("Use a static JPEG, PNG or WebP image under 30 megapixels.")
            source = ImageOps.exif_transpose(source).convert("RGBA")
            source.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            image = Image.new("RGB", source.size, "white")
            image.paste(source, mask=source.getchannel("A"))
        # Never retain original files or EXIF/GPS information.
        full = encode_jpeg(image, (1280, 1000, 800, 640), (86, 76, 66, 56), MAX_PHOTO)
        thumb = encode_jpeg(image, (320, 256, 192), (80, 68, 56), MAX_THUMBNAIL)
        return full, thumb
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, OverflowError) as exc:
        raise PhotoProblem("The photo could not be read. Use a valid JPEG, PNG or WebP.") from exc
