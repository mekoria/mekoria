"""The text of bytes in a charset that a header names.

The result must be the same on every version of Python, because the names of files and
people are records that never change. So the names of the charsets are a fixed table,
which follows the Encoding Standard of the WHATWG, and Japanese is read here. Python has
no codec for `windows-31j` before 3.13. Its codecs `shift_jis`, `iso2022_jp` and
`euc_jp` refuse `①`, `㈱` and `髙`, which Windows writes in all three charsets.
"""

_CODECS: dict[str, str] = {
    label: codec
    for codec, labels in {
        "utf-8": "utf-8 utf8 unicode-1-1-utf-8",
        "cp932": "shift_jis shift-jis sjis x-sjis ms_kanji csshiftjis windows-31j "
        "ms932 cp932",
        "cp949": "euc-kr cseuckr ks_c_5601-1987 ks_c_5601-1989 ksc5601 ksc_5601 korean "
        "csksc56011987 iso-ir-149 windows-949 cp949",
        "cp950": "big5 big5-hkscs cn-big5 csbig5 x-x-big5 cp950",
        "gbk": "gb2312 gbk gb18030 gb_2312 gb_2312-80 csgb2312 chinese x-gbk cp936",
        "cp866": "ibm866 cp866 866 csibm866",
        "cp874": "windows-874 iso-8859-11 iso8859-11 tis-620 dos-874",
        "cp1250": "windows-1250 cp1250 x-cp1250",
        "cp1251": "windows-1251 cp1251 x-cp1251",
        "cp1252": "windows-1252 cp1252 x-cp1252 us-ascii ascii ansi_x3.4-1968 "
        "iso-8859-1 iso8859-1 iso_8859-1 latin1 l1 csisolatin1",
        "cp1253": "windows-1253 cp1253 x-cp1253",
        "cp1254": "windows-1254 cp1254 x-cp1254 iso-8859-9 iso8859-9 latin5",
        "cp1255": "windows-1255 cp1255 x-cp1255",
        "cp1256": "windows-1256 cp1256 x-cp1256",
        "cp1257": "windows-1257 cp1257 x-cp1257",
        "cp1258": "windows-1258 cp1258 x-cp1258",
        "iso8859_2": "iso-8859-2 iso8859-2 iso_8859-2 latin2 l2 csisolatin2",
        "iso8859_3": "iso-8859-3 iso8859-3 iso_8859-3 latin3",
        "iso8859_4": "iso-8859-4 iso8859-4 iso_8859-4 latin4",
        "iso8859_5": "iso-8859-5 iso8859-5 iso_8859-5 cyrillic",
        "iso8859_6": "iso-8859-6 iso8859-6 iso_8859-6 arabic",
        "iso8859_7": "iso-8859-7 iso8859-7 iso_8859-7 greek",
        "iso8859_8": "iso-8859-8 iso8859-8 iso_8859-8 iso-8859-8-i hebrew",
        "iso8859_10": "iso-8859-10 iso8859-10 latin6",
        "iso8859_13": "iso-8859-13 iso8859-13",
        "iso8859_14": "iso-8859-14 iso8859-14",
        "iso8859_15": "iso-8859-15 iso8859-15 iso_8859-15 latin9",
        "iso8859_16": "iso-8859-16",
        "koi8_r": "koi8-r koi8 koi8_r cskoi8r",
        "koi8_u": "koi8-u koi8-ru",
        "mac_roman": "macintosh mac x-mac-roman",
    }.items()
    for label in labels.split()
}
_ISO_2022_JP = frozenset(
    "iso-2022-jp csiso2022jp iso-2022-jp-ms cp50220 cp50221".split()
)
_EUC_JP = frozenset("euc-jp cseucpkdfmtjapanese x-euc-jp eucjp-ms cp51932".split())

_ESCAPE = 0x1B
_ASCII, _ROMAN, _KATAKANA, _KANJI = range(4)
_ESCAPES = {
    b"(B": _ASCII,
    b"(J": _ROMAN,
    b"(I": _KATAKANA,
    b"$@": _KANJI,
    b"$B": _KANJI,
}
_ROMAN_ONLY = {0x5C: "¥", 0x7E: "‾"}


def decode(data: bytes, charset: str) -> str | None:
    """Return the text of some bytes, or None if the charset is not known here or if the
    bytes are not a text of it."""
    label = charset.strip().lower()
    try:
        if label in _ISO_2022_JP:
            return _iso_2022_jp(data)
        if label in _EUC_JP:
            return _euc_jp(data)
        if label in _CODECS:
            return data.decode(_CODECS[label])
    except UnicodeDecodeError:
        pass
    return None


def _refused(data: bytes, position: int) -> UnicodeDecodeError:
    return UnicodeDecodeError("japanese", data, position, position + 1, "not a text")


def _character(data: bytes, position: int) -> str:
    """Return the character of a row and a cell of JIS X 0208, as Windows has it.

    Both bytes are from 0x21 to 0x7E, with or without the high bit.
    """
    pair = data[position : position + 2]
    row, cell = (byte & 0x7F for byte in pair) if len(pair) == 2 else (0, 0)
    if not (0x21 <= row <= 0x7E and 0x21 <= cell <= 0x7E):
        raise _refused(data, position)
    first = (row - 0x21) // 2 + (0x81 if row < 0x5F else 0xC1)
    if row % 2:
        second = cell + (0x1F if cell < 0x60 else 0x20)
    else:
        second = cell + 0x7E
    return bytes((first, second)).decode("cp932")


def _iso_2022_jp(data: bytes) -> str:
    found = []
    state = _ASCII
    position = 0
    while position < len(data):
        byte = data[position]
        if byte == _ESCAPE:
            escape = _ESCAPES.get(data[position + 1 : position + 3])
            if escape is None:
                raise _refused(data, position)
            state = escape
            position += 3
        elif state == _KANJI:
            if byte >= 0x80:
                raise _refused(data, position)
            found.append(_character(data, position))
            position += 2
        else:
            if state == _KATAKANA and 0x21 <= byte <= 0x5F:
                found.append(chr(0xFF61 + byte - 0x21))
            elif state != _KATAKANA and byte < 0x80 and byte not in (0x0E, 0x0F):
                only = _ROMAN_ONLY if state == _ROMAN else {}
                found.append(only.get(byte, chr(byte)))
            else:
                raise _refused(data, position)
            position += 1
    return "".join(found)


def _euc_jp(data: bytes) -> str:
    found = []
    position = 0
    while position < len(data):
        byte = data[position]
        if byte < 0x80:
            found.append(chr(byte))
            position += 1
            continue
        after = data[position + 1] if position + 1 < len(data) else 0
        if byte == 0x8E and 0xA1 <= after <= 0xDF:
            found.append(chr(0xFF61 + after - 0xA1))
        elif byte >= 0xA1 and after >= 0xA1:
            found.append(_character(data, position))
        else:
            # Also 0x8F, which starts a character of JIS X 0212.
            raise _refused(data, position)
        position += 2
    return "".join(found)
