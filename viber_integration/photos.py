"""Sanitize user images and produce a small JPEG without source metadata."""
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError


class PhotoError(ValueError):
    pass


MAX_UPLOAD = 10 * 1024 * 1024
MAX_JPEG = 950_000


def prepare_photo(upload):
    if getattr(upload, 'size', 0) > MAX_UPLOAD:
        raise PhotoError('Choose an image no larger than 10 MB.')
    try:
        raw = upload.read(MAX_UPLOAD + 1)
        if len(raw) > MAX_UPLOAD:
            raise PhotoError('Choose an image no larger than 10 MB.')
        with Image.open(BytesIO(raw)) as source:
            if source.format not in {'JPEG', 'PNG', 'WEBP'} or source.width * source.height > 30_000_000 or getattr(source, 'is_animated', False):
                raise PhotoError('Choose a static JPEG, PNG or WebP image under 30 megapixels.')
            converted = ImageOps.exif_transpose(source).convert('RGBA')
            converted.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
            image = Image.new('RGB', converted.size, 'white')
            image.paste(converted, mask=converted.getchannel('A'))
        for size in (1800, 1400, 1000, 700):
            image.thumbnail((size, size), Image.Resampling.LANCZOS)
            for quality in (88, 76, 64):
                output = BytesIO()
                image.save(output, format='JPEG', quality=quality, optimize=True)
                if output.tell() <= MAX_JPEG:
                    return output.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise PhotoError('The image could not be read. Use a valid JPEG, PNG or WebP.') from exc
    raise PhotoError('The image could not be compressed for Viber.')
