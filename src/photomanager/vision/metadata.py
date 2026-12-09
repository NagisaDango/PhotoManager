"""Read shooting details and Nikon AF coordinates from the original EXIF."""
import struct


def nikon_focus(note, orientation):
    # Nikon type 3 MakerNote, AFInfo2 version 0400.
    if not isinstance(note, bytes) or not note.startswith(b"Nikon\x00\x02"):
        return None
    tiff = note[10:]
    endian = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if endian is None:
        return None
    try:
        magic, offset = struct.unpack_from(endian + "HI", tiff, 2)
        if magic != 42:
            return None
        count, = struct.unpack_from(endian + "H", tiff, offset)
        for index in range(count):
            tag, kind, length, start = struct.unpack_from(endian + "HHII", tiff, offset + 2 + index * 12)
            if tag == 0x00B7 and kind == 7:
                af = tiff[start:start + length]
                break
        else:
            return None
        if len(af) < 74 or af[:4] != b"0400" or af[7] != 1:
            return None
        width, height, x, y = struct.unpack_from(endian + "4H", af, 62)
    except struct.error:
        return None
    if not (0 < x < width and 0 < y < height):
        return None
    x, y = x / width, y / height
    # Match Pillow's EXIF transpose applied to the displayed image.
    return {2: (1-x, y), 3: (1-x, 1-y), 4: (x, 1-y), 5: (y, x),
            6: (1-y, x), 7: (1-y, 1-x), 8: (y, 1-x)}.get(orientation, (x, y))


def shooting_details(source):
    exif = source.getexif()
    fields = exif.get_ifd(34665)
    exposure = []
    for tag, fmt in ((33437, "f/{:g}"), (37386, "{:g} mm"), (34855, "ISO {:g}")):
        if fields.get(tag):
            exposure.append(fmt.format(float(fields[tag])))
    seconds = fields.get(33434)
    if seconds and float(seconds) > 0:
        seconds = float(seconds)
        exposure.insert(0, f"1/{1/seconds:.4g} 秒" if seconds < 1 else f"{seconds:g} 秒")
    lines = [str(exif.get(272, "")).strip(), str(fields.get(36867, exif.get(306, ""))).strip(),
             " · ".join(exposure)]
    return [line for line in lines if line], nikon_focus(fields.get(37500), exif.get(274))
