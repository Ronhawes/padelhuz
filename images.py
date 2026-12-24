"""Recognises uploaded images by their content, not their file name."""

# first bytes of each allowed image format
IMAGE_SIGS = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg",
              b"GIF87a": "image/gif", b"GIF89a": "image/gif"}


def image_type(data):
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return next((t for sig, t in IMAGE_SIGS.items() if data.startswith(sig)),
                None)
