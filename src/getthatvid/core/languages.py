"""English display names for the language codes YouTube uses.

YouTube's auto-translated captions come with codes only (no names), so the
subtitle picker needs this table. It covers every code YouTube offered as of
2026-12; unknown codes fall back to the code itself.
"""

from __future__ import annotations

LANGUAGE_NAMES: dict[str, str] = {
    "aa": "Afar", "ab": "Abkhazian", "af": "Afrikaans", "ak": "Akan", "am": "Amharic",
    "ar": "Arabic", "as": "Assamese", "ay": "Aymara", "az": "Azerbaijani", "ba": "Bashkir",
    "be": "Belarusian", "bg": "Bulgarian", "bho": "Bhojpuri", "bn": "Bangla", "bo": "Tibetan",
    "br": "Breton", "bs": "Bosnian", "ca": "Catalan", "ceb": "Cebuano", "co": "Corsican",
    "crs": "Seselwa Creole French", "cs": "Czech", "cy": "Welsh", "da": "Danish",
    "de": "German", "dv": "Divehi", "dz": "Dzongkha", "ee": "Ewe", "el": "Greek",
    "en": "English", "en-GB": "English (United Kingdom)", "en-US": "English (United States)",
    "eo": "Esperanto", "es": "Spanish", "es-419": "Spanish (Latin America)",
    "es-ES": "Spanish (Spain)", "et": "Estonian", "eu": "Basque", "fa": "Persian",
    "fi": "Finnish", "fil": "Filipino", "fj": "Fijian", "fo": "Faroese", "fr": "French",
    "fr-CA": "French (Canada)", "fy": "Western Frisian", "ga": "Irish", "gaa": "Ga",
    "gd": "Scottish Gaelic", "gl": "Galician", "gn": "Guarani", "gu": "Gujarati",
    "gv": "Manx", "ha": "Hausa", "haw": "Hawaiian", "he": "Hebrew", "hi": "Hindi",
    "hmn": "Hmong", "hr": "Croatian", "ht": "Haitian Creole", "hu": "Hungarian",
    "hy": "Armenian", "id": "Indonesian", "ig": "Igbo", "is": "Icelandic", "it": "Italian",
    "iu": "Inuktitut", "iw": "Hebrew", "ja": "Japanese", "jv": "Javanese", "ka": "Georgian",
    "kha": "Khasi", "kk": "Kazakh", "kl": "Kalaallisut", "km": "Khmer", "kn": "Kannada",
    "ko": "Korean", "kri": "Krio", "ku": "Kurdish", "ky": "Kyrgyz", "la": "Latin",
    "lb": "Luxembourgish", "lg": "Ganda", "ln": "Lingala", "lo": "Lao", "lt": "Lithuanian",
    "lua": "Luba-Lulua", "luo": "Luo", "lv": "Latvian", "mfe": "Morisyen", "mg": "Malagasy",
    "mi": "Māori", "mk": "Macedonian", "ml": "Malayalam", "mn": "Mongolian", "mr": "Marathi",
    "ms": "Malay", "mt": "Maltese", "my": "Burmese", "ne": "Nepali", "new": "Newari",
    "nl": "Dutch", "no": "Norwegian", "nso": "Northern Sotho", "ny": "Nyanja",
    "oc": "Occitan", "om": "Oromo", "or": "Odia", "os": "Ossetic", "pa": "Punjabi",
    "pam": "Pampanga", "pl": "Polish", "ps": "Pashto", "pt": "Portuguese",
    "pt-BR": "Portuguese (Brazil)", "pt-PT": "Portuguese (Portugal)", "qu": "Quechua",
    "rn": "Rundi", "ro": "Romanian", "ru": "Russian", "rw": "Kinyarwanda", "sa": "Sanskrit",
    "sd": "Sindhi", "sg": "Sango", "si": "Sinhala", "sk": "Slovak", "sl": "Slovenian",
    "sm": "Samoan", "sn": "Shona", "so": "Somali", "sq": "Albanian", "sr": "Serbian",
    "ss": "Swati", "st": "Southern Sotho", "su": "Sundanese", "sv": "Swedish",
    "sw": "Swahili", "ta": "Tamil", "te": "Telugu", "tg": "Tajik", "th": "Thai",
    "ti": "Tigrinya", "tk": "Turkmen", "tn": "Tswana", "to": "Tongan", "tr": "Turkish",
    "ts": "Tsonga", "tt": "Tatar", "tum": "Tumbuka", "ug": "Uyghur", "uk": "Ukrainian",
    "ur": "Urdu", "uz": "Uzbek", "ve": "Venda", "vi": "Vietnamese", "war": "Waray",
    "wo": "Wolof", "xh": "Xhosa", "yi": "Yiddish", "yo": "Yoruba", "zh": "Chinese",
    "zh-CN": "Chinese (China)", "zh-HK": "Chinese (Hong Kong)", "zh-Hans": "Chinese (Simplified)",
    "zh-Hant": "Chinese (Traditional)", "zh-TW": "Chinese (Taiwan)", "zu": "Zulu",
}  # fmt: skip


def language_name(code: str | None) -> str:
    """``"pt-BR"`` -> ``"Portuguese (Brazil)"``; unknown regional codes fall back
    to the base language plus the region, e.g. ``"de-AT"`` -> ``"German (AT)"``."""
    if not code:
        return "Unknown"
    if code in LANGUAGE_NAMES:
        return LANGUAGE_NAMES[code]
    base, _, region = code.partition("-")
    if base in LANGUAGE_NAMES:
        return f"{LANGUAGE_NAMES[base]} ({region})" if region else LANGUAGE_NAMES[base]
    return code
