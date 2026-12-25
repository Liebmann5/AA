"""Internationalization (i18n) and localization (l10n) presentation vocabulary.

Single source of truth for user-facing translated strings, currency formatting,
date formatting, number formatting, and RTL direction across CLI, GUI, and
application workflows. Contains zero UI toolkit dependencies.

OS locale probing and locale-bundle loading are injectable via
`set_locale_hooks` (wired from `composition_root`), falling back to packaged
`auto_apply.resources.locales` resources (or an explicit `locales_dir`) and
stdlib `locale.getlocale()` when invoked standalone in unit tests.
"""

from __future__ import annotations

import json
import locale
import logging
from collections.abc import Callable
from datetime import datetime
from importlib import resources as importlib_resources
from pathlib import Path
from typing import Any

from auto_apply.domain.services.locale_normalization import normalize_locale

logger = logging.getLogger(__name__)

BundleLoaderFn = Callable[[str], dict[str, str] | None]
OSLocaleDetectorFn = Callable[[], str | None]


# ─────────────────────────────────────────────────────────────────────────────
# Currency Configuration
# ─────────────────────────────────────────────────────────────────────────────

CURRENCY_CONFIG: dict[str, dict[str, Any]] = {
    "USD": {"symbol": "$",  "name": "US Dollar",        "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "EUR": {"symbol": "€",  "name": "Euro",             "decimal_places": 2, "symbol_before": True,  "thousands_sep": ".", "decimal_sep": ","},  # noqa: E501
    "GBP": {"symbol": "£",  "name": "British Pound",    "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "JPY": {"symbol": "¥",  "name": "Japanese Yen",     "decimal_places": 0, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "CAD": {"symbol": "C$", "name": "Canadian Dollar",  "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "AUD": {"symbol": "A$", "name": "Australian Dollar", "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "MXN": {"symbol": "$",  "name": "Mexican Peso",     "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "BRL": {"symbol": "R$", "name": "Brazilian Real",   "decimal_places": 2, "symbol_before": True,  "thousands_sep": ".", "decimal_sep": ","},  # noqa: E501
    "INR": {"symbol": "₹",  "name": "Indian Rupee",     "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "CNY": {"symbol": "¥",  "name": "Chinese Yuan",     "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "KRW": {"symbol": "₩",  "name": "South Korean Won", "decimal_places": 0, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "CHF": {"symbol": "CHF","name": "Swiss Franc",      "decimal_places": 2, "symbol_before": True,  "thousands_sep": "'", "decimal_sep": "."},  # noqa: E501
    "SEK": {"symbol": "kr", "name": "Swedish Krona",    "decimal_places": 2, "symbol_before": False, "thousands_sep": " ", "decimal_sep": ","},  # noqa: E501
    "NOK": {"symbol": "kr", "name": "Norwegian Krone",  "decimal_places": 2, "symbol_before": False, "thousands_sep": " ", "decimal_sep": ","},  # noqa: E501
    "PLN": {"symbol": "zł", "name": "Polish Zloty",     "decimal_places": 2, "symbol_before": False, "thousands_sep": " ", "decimal_sep": ","},  # noqa: E501
    "TRY": {"symbol": "₺",  "name": "Turkish Lira",     "decimal_places": 2, "symbol_before": True,  "thousands_sep": ".", "decimal_sep": ","},  # noqa: E501
    "ZAR": {"symbol": "R",  "name": "South African Rand","decimal_places": 2, "symbol_before": True,  "thousands_sep": " ", "decimal_sep": "."},  # noqa: E501
    "AED": {"symbol": "د.إ","name": "UAE Dirham",       "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "SAR": {"symbol": "﷼",  "name": "Saudi Riyal",      "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "NGN": {"symbol": "₦",  "name": "Nigerian Naira",   "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "PHP": {"symbol": "₱",  "name": "Philippine Peso",  "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
    "COP": {"symbol": "$",  "name": "Colombian Peso",   "decimal_places": 0, "symbol_before": True,  "thousands_sep": ".", "decimal_sep": ","},  # noqa: E501
    "EGP": {"symbol": "E£", "name": "Egyptian Pound",   "decimal_places": 2, "symbol_before": True,  "thousands_sep": ",", "decimal_sep": "."},  # noqa: E501
}

LOCALE_TO_CURRENCY: dict[str, str] = {
    "en_US": "USD", "en_GB": "GBP", "en_CA": "CAD", "en_AU": "AUD",
    "en_IN": "INR", "en_ZA": "ZAR", "en_NG": "NGN", "en_PH": "PHP",
    "ja": "JPY",  "ko": "KRW",  "zh": "CNY",
    "de": "EUR",  "fr": "EUR",  "it": "EUR",  "es": "EUR",  "nl": "EUR",  "pt_BR": "BRL",  # noqa: E501
    "es_MX": "MXN", "es_CO": "COP",
    "sv": "SEK",  "nb": "NOK",  "no": "NOK",  "pl": "PLN",
    "tr": "TRY",  "ar_AE": "AED", "ar_SA": "SAR", "ar_EG": "EGP",
}

RTL_LANGUAGES = frozenset({"ar", "he", "fa", "ur"})

LANGUAGE_DISPLAY_NAMES: dict[str, str] = {
    "en": "English",         "es": "Español",          "fr": "Français",
    "de": "Deutsch",         "it": "Italiano",         "pt": "Português",
    "ja": "日本語",           "ko": "한국어",            "zh": "中文",
    "ar": "العربية",          "he": "עברית",            "hi": "हिन्दी",
    "ru": "Русский",         "pl": "Polski",           "tr": "Türkçe",
    "nl": "Nederlands",     "sv": "Svenska",          "no": "Norsk",
    "da": "Dansk",           "fi": "Suomi",            "th": "ไทย",
    "vi": "Tiếng Việt",      "id": "Bahasa Indonesia", "ms": "Bahasa Melayu",
    "tl": "Tagalog",         "uk": "Українська",       "cs": "Čeština",
    "ro": "Română",          "hu": "Magyar",           "el": "Ελληνικά",
    "bg": "Български",       "fa": "فارسی",            "ur": "اردو",
    "bn": "বাংলা",            "ta": "தமிழ்",             "sw": "Kiswahili",
}


_bundle_loader_hook: BundleLoaderFn | None = None
_os_locale_detector_hook: OSLocaleDetectorFn | None = None


def set_locale_hooks(
    *,
    bundle_loader: BundleLoaderFn | None = None,
    os_locale_detector: OSLocaleDetectorFn | None = None,
) -> None:
    """Install optional adapter hooks for bundle loading and OS locale reading."""
    global _bundle_loader_hook, _os_locale_detector_hook  # noqa: PLW0603
    _bundle_loader_hook = bundle_loader
    _os_locale_detector_hook = os_locale_detector


class _LocaleState:
    """Singleton holding the active locale configuration for this session."""

    def __init__(self) -> None:
        self.language_code: str = "en"
        self.country_code: str = "US"
        self.currency_code: str = "USD"
        self.is_rtl: bool = False
        self._strings: dict[str, str] = {}
        self._fallback_strings: dict[str, str] = {}
        self._configured: bool = False

    def configure(
        self,
        language: str | None = None,
        country: str | None = None,
        currency: str | None = None,
        locales_dir: Path | None = None,
        *,
        bundle_loader: BundleLoaderFn | None = None,
        os_locale_detector: OSLocaleDetectorFn | None = None,
    ) -> None:
        """Configure the locale state for this session."""
        if (
            self._configured
            and locales_dir is None
            and language is None
            and country is None
            and currency is None
            and bundle_loader is None
            and os_locale_detector is None
        ):
            return

        if language is not None:
            explicit = normalize_locale(language)
            if explicit is None:
                logger.info(
                    "Locale value %r is not a recognised ISO locale code — "
                    "ignoring it and detecting from the OS instead",
                    language,
                )
                language = None
            else:
                language = explicit[0]
                if country is None:
                    country = explicit[1]

        if language is None or country is None:
            detected_lang, detected_country = detect_locale(
                os_locale_detector=os_locale_detector
            )
            language = language or detected_lang
            country = country or detected_country

        self.language_code = language.lower()
        self.country_code = (country or "US").upper()
        self.is_rtl = self.language_code in RTL_LANGUAGES

        if currency:
            self.currency_code = currency.upper()
        else:
            locale_key = f"{self.language_code}_{self.country_code}"
            self.currency_code = LOCALE_TO_CURRENCY.get(
                locale_key,
                LOCALE_TO_CURRENCY.get(self.language_code, "USD"),
            )

        active_loader = bundle_loader or _bundle_loader_hook
        if locales_dir is not None:
            self._fallback_strings = _load_string_bundle(locales_dir / "en.json")
            if self.language_code != "en":
                bundle_path = locales_dir / f"{self.language_code}.json"
                if bundle_path.is_file():
                    self._strings = _load_string_bundle(bundle_path)
                else:
                    logger.info(
                        "No translation file for locale %r — falling back to English",
                        self.language_code,
                    )
                    self._strings = self._fallback_strings
            else:
                self._strings = self._fallback_strings
        elif active_loader is not None:
            self._fallback_strings = active_loader("en") or {}
            if self.language_code != "en":
                loaded = active_loader(self.language_code)
                if loaded is not None:
                    self._strings = loaded
                else:
                    logger.info(
                        "No translation file for locale %r — falling back to English",
                        self.language_code,
                    )
                    self._strings = self._fallback_strings
            else:
                self._strings = self._fallback_strings
        else:
            self._fallback_strings = _load_packaged_bundle("en") or {}
            if self.language_code != "en":
                loaded = _load_packaged_bundle(self.language_code)
                if loaded is not None:
                    self._strings = loaded
                else:
                    logger.info(
                        "No translation file for locale %r — falling back to English",
                        self.language_code,
                    )
                    self._strings = self._fallback_strings
            else:
                self._strings = self._fallback_strings

        self._configured = True

        logger.info(
            "Locale configured | lang=%s country=%s currency=%s rtl=%s",
            self.language_code,
            self.country_code,
            self.currency_code,
            self.is_rtl,
        )

    def get_string(self, key: str, **kwargs: Any) -> str:
        """Return the localized string for *key*."""
        if not self._configured and not self._fallback_strings:
            loader = _bundle_loader_hook
            self._fallback_strings = (
                (loader("en") if loader is not None else _load_packaged_bundle("en"))
                or {}
            )
        template = self._strings.get(key) or self._fallback_strings.get(key, key)
        try:
            return template.format(**kwargs) if kwargs else template
        except (KeyError, IndexError):
            logger.warning("String format error | key=%s kwargs=%s", key, kwargs)
            return template


_DEFAULT_LOCALES_DIR = Path(__file__).parent.parent.parent / "resources" / "locales"
_state = _LocaleState()


# ─────────────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────────────


def configure_locale(
    language: str | None = None,
    country: str | None = None,
    currency: str | None = None,
    locales_dir: Path | None = None,
    *,
    bundle_loader: BundleLoaderFn | None = None,
    os_locale_detector: OSLocaleDetectorFn | None = None,
) -> None:
    """Configure the application locale."""
    _state.configure(
        language,
        country,
        currency,
        locales_dir,
        bundle_loader=bundle_loader,
        os_locale_detector=os_locale_detector,
    )


def get_text(key: str, **kwargs: Any) -> str:
    """Return the localized string for *key*."""
    return _state.get_string(key, **kwargs)


def get_text_or(key: str, default: str, **kwargs: Any) -> str:
    """Return the localized string for *key*, or *default* when absent."""
    text = _state.get_string(key, **kwargs)
    if text != key:
        return text
    try:
        return default.format(**kwargs) if kwargs else default
    except (KeyError, IndexError):
        return default


def option_label(token: str) -> str:
    """Return the localized display label for a HITL protocol option token."""
    key = "options." + "_".join(token.strip().lower().split())
    return get_text_or(key, token)


def current_language() -> str:
    """Return the active ISO 639-1 language code."""
    return _state.language_code


def language_name(code: str) -> str:
    """Return a language's native display name, or *code* when unknown."""
    return LANGUAGE_DISPLAY_NAMES.get((code or "").lower(), code)


def format_currency(amount: float, salary_context: bool = False) -> str:
    """Format *amount* as a currency string in the active locale."""
    config = CURRENCY_CONFIG.get(_state.currency_code, CURRENCY_CONFIG["USD"])

    decimal_places = 0 if salary_context else config["decimal_places"]
    if config["decimal_places"] == 0:
        decimal_places = 0

    abs_amount = abs(amount)
    integer_part = int(abs_amount)
    fractional_part = abs_amount - integer_part

    int_str = ""
    s = str(integer_part)
    for i, digit in enumerate(reversed(s)):
        if i > 0 and i % 3 == 0:
            int_str = config["thousands_sep"] + int_str
        int_str = digit + int_str

    if decimal_places > 0:
        frac_str = f"{fractional_part:.{decimal_places}f}"[2:]
        formatted = f"{int_str}{config['decimal_sep']}{frac_str}"
    else:
        formatted = int_str

    symbol = config["symbol"]
    if config["symbol_before"]:
        result = f"{symbol}{formatted}"
    else:
        result = f"{formatted} {symbol}"

    if amount < 0:
        result = f"-{result}"

    return result


def format_date(dt: datetime, style: str = "medium") -> str:
    """Format *dt* in the active locale's convention."""
    if style == "short":
        return dt.strftime("%m/%d/%Y")
    if style == "long":
        return dt.strftime("%B %d, %Y %H:%M:%S")
    return dt.strftime("%b %d, %Y")


def format_number(value: float, decimal_places: int = 0) -> str:
    """Format *value* with locale-appropriate separators."""
    config = CURRENCY_CONFIG.get(_state.currency_code, CURRENCY_CONFIG["USD"])
    integer_part = int(abs(value))
    s = str(integer_part)
    int_str = ""
    for i, digit in enumerate(reversed(s)):
        if i > 0 and i % 3 == 0:
            int_str = config["thousands_sep"] + int_str
        int_str = digit + int_str

    if decimal_places > 0:
        frac = abs(value) - integer_part
        frac_str = f"{frac:.{decimal_places}f}"[2:]
        result = f"{int_str}{config['decimal_sep']}{frac_str}"
    else:
        result = int_str

    return f"-{result}" if value < 0 else result


def get_active_language() -> str:
    """Return the active ISO 639-1 language code."""
    return _state.language_code


def get_active_currency() -> str:
    """Return the active ISO 4217 currency code."""
    return _state.currency_code


def is_rtl() -> bool:
    """Return True if the active language uses right-to-left text."""
    return _state.is_rtl


def get_available_languages() -> dict[str, str]:
    """Return available language codes mapped to native display names."""
    return dict(LANGUAGE_DISPLAY_NAMES)


def get_available_currencies() -> dict[str, str]:
    """Return available currency codes mapped to display names."""
    return {code: conf["name"] for code, conf in CURRENCY_CONFIG.items()}


# ─────────────────────────────────────────────────────────────────────────────
# Internal Helpers
# ─────────────────────────────────────────────────────────────────────────────


def detect_locale(
    *,
    os_locale_detector: OSLocaleDetectorFn | None = None,
) -> tuple[str, str]:
    """Detect the OS locale and return `(language_code, country_code)`."""
    detector = os_locale_detector or _os_locale_detector_hook
    raw: str | None = None
    try:
        if detector is not None:
            raw = detector()
        else:
            raw = locale.getlocale()[0]
    except Exception:
        raw = None

    normalised = normalize_locale(raw)
    if normalised is None:
        if raw:
            logger.info(
                "OS locale %r could not be mapped to an ISO locale code — "
                "using the default locale (en, US)",
                raw,
            )
        else:
            logger.info(
                "No OS locale detected — using the default locale (en, US)"
            )
        return "en", "US"

    lang, country = normalised
    return lang, country or "US"


def _load_packaged_bundle(lang_code: str) -> dict[str, str] | None:
    """Load `resources/locales/<lang_code>.json` via `importlib.resources`,
    returning `None` when no bundle exists for *lang_code*."""
    try:
        pkg = importlib_resources.files("auto_apply.resources.locales")
        entry = pkg.joinpath(f"{lang_code}.json")
        if not entry.is_file():
            return None
        data = json.loads(entry.read_text(encoding="utf-8"))
        return _flatten_dict(data)
    except Exception:
        fallback_path = _DEFAULT_LOCALES_DIR / f"{lang_code}.json"
        if not fallback_path.is_file():
            return None
        return _load_string_bundle(fallback_path)


def _load_string_bundle(path: Path) -> dict[str, str]:
    """Load a locale JSON file and flatten it into a dot-keyed dict."""
    if not path.exists():
        logger.warning("Locale file not found | path=%s", path)
        return {}

    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return _flatten_dict(data)
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("Failed to load locale file | path=%s error=%s", path, exc)
        return {}


def _flatten_dict(d: dict, prefix: str = "") -> dict[str, str]:
    """Recursively flatten a nested dict into dot-separated keys."""
    result: dict[str, str] = {}
    for key, value in d.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            result.update(_flatten_dict(value, full_key))
        else:
            result[full_key] = str(value)
    return result
