"""Frame to bytes. No Kit imports, so this stays testable on its own."""


def pick_jpeg(quality):
    # cv2 encodes a 720p frame in about a millisecond. PIL is the fallback, and
    # the hand-rolled PNG below is the last resort.
    try:
        import cv2
        import numpy as np

        params = [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)]

        def encode(rgb):
            ok, buf = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), params)
            if not ok:
                raise RuntimeError("cv2 jpeg encode failed")
            return np.asarray(buf).tobytes(), "jpeg"

        return encode, "cv2"
    except ImportError:
        pass

    try:
        import io

        from PIL import Image

        def encode(rgb):
            buf = io.BytesIO()
            Image.fromarray(rgb, "RGB").save(buf, "JPEG", quality=int(quality))
            return buf.getvalue(), "jpeg"

        return encode, "pil"
    except ImportError:
        pass

    import io
    import zlib

    def encode(rgb):
        # About 15x the bytes of a jpeg, but it works with no image library.
        height, width, _ = rgb.shape
        raw = bytearray()
        for row in range(height):
            raw.append(0)
            raw += rgb[row].tobytes()
        out = io.BytesIO()
        out.write(b"\x89PNG\r\n\x1a\n")
        _chunk(
            out,
            b"IHDR",
            width.to_bytes(4, "big")
            + height.to_bytes(4, "big")
            + b"\x08\x02\x00\x00\x00",
        )
        _chunk(out, b"IDAT", zlib.compress(bytes(raw), 6))
        _chunk(out, b"IEND", b"")
        return out.getvalue(), "png"

    return encode, "zlib-png"


def _chunk(out, tag, payload):
    import struct
    import zlib

    out.write(struct.pack(">I", len(payload)))
    out.write(tag)
    out.write(payload)
    out.write(struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))
