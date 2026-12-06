"""Per-test-folder language settings.

Each tests folder may include a suite.yaml that names the primary language and the comparison
language. Labels in reports and the dashboard come from that file. If the file is missing, the
defaults are Mexican Spanish (es-MX) compared with English (en), which matches the original schema.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

SUITE_FILENAME = "suite.yaml"
# Used only to fill in a display name when suite.yaml omits one.
KNOWN_LANGUAGE_NAMES = {
    "es-MX": "Mexican Spanish",
    "es": "Spanish",
    "en": "English",
    "en-US": "English",
    "pt-BR": "Brazilian Portuguese",
    "pt": "Portuguese",
}
_LANG_TAG = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]+)*$")


def is_language_tag(value: object) -> bool:
    return isinstance(value, str) and bool(_LANG_TAG.fullmatch(value))


def language_family(code: str) -> str:
    return (code or "").split("-", 1)[0].lower()


def same_language(a: str | None, b: str | None) -> bool:
    """True if two BCP 47 tags are the same, or one is the other's language family (es vs es-MX)."""
    if not a or not b:
        return False
    if a.lower() == b.lower():
        return True
    fa, fb = language_family(a), language_family(b)
    if fa != fb:
        return False
    return "-" not in a or "-" not in b


def display_name(code: str, fallback: str | None = None) -> str:
    return KNOWN_LANGUAGE_NAMES.get(code) or KNOWN_LANGUAGE_NAMES.get(language_family(code)) or fallback or code


@dataclass(frozen=True)
class LanguageSuite:
    language: str = "es-MX"
    language_name: str = "Mexican Spanish"
    comparison_language: str = "en"
    comparison_language_name: str = "English"

    def role(self, lang: str | None) -> str | None:
        if lang is None:
            return None
        if same_language(lang, self.language):
            return "primary"
        if same_language(lang, self.comparison_language):
            return "comparison"
        return None

    def is_primary(self, lang: str | None) -> bool:
        return self.role(lang) == "primary"

    def is_comparison(self, lang: str | None) -> bool:
        return self.role(lang) == "comparison"

    def canonical(self, lang: str | None) -> str | None:
        role = self.role(lang)
        if role == "primary":
            return self.language
        if role == "comparison":
            return self.comparison_language
        return lang

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> "LanguageSuite":
        if not data:
            return DEFAULT_SUITE
        lang = data.get("language") or DEFAULT_SUITE.language
        comp = data.get("comparison_language") or DEFAULT_SUITE.comparison_language
        return cls(
            language=lang,
            language_name=data.get("language_name") or display_name(lang),
            comparison_language=comp,
            comparison_language_name=data.get("comparison_language_name") or display_name(comp),
        )


DEFAULT_SUITE = LanguageSuite()


def load_suite(tests_dir: str | Path) -> LanguageSuite:
    """Read suite.yaml, or return the Mexican Spanish / English defaults if it is absent.

    Raises ValidationError if the file exists but is invalid.
    """
    from .schema import ValidationError

    path = Path(tests_dir) / SUITE_FILENAME
    if not path.is_file():
        return DEFAULT_SUITE
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValidationError([f"{path}: invalid YAML: {e}"]) from e
    if not isinstance(data, dict):
        raise ValidationError([f"{path}: must be a YAML mapping"])
    errors: list[str] = []
    unknown = set(data) - {"language", "language_name", "comparison_language", "comparison_language_name"}
    if unknown:
        errors.append(f"{path}: unknown field(s) {sorted(unknown)}")
    language, comparison = data.get("language"), data.get("comparison_language")
    if not is_language_tag(language):
        errors.append(f"{path}: 'language' must be a BCP 47 tag such as es-MX")
    if not is_language_tag(comparison):
        errors.append(f"{path}: 'comparison_language' must be a BCP 47 tag such as en")
    if is_language_tag(language) and is_language_tag(comparison) and language.lower() == comparison.lower():
        errors.append(f"{path}: language and comparison_language must be different")
    for key in ("language_name", "comparison_language_name"):
        val = data.get(key)
        if val is not None and (not isinstance(val, str) or not val.strip()):
            errors.append(f"{path}: '{key}' must be non-empty text if present")
    if errors:
        raise ValidationError(errors)
    return LanguageSuite(
        language=language,
        language_name=(data.get("language_name") or display_name(language)).strip(),
        comparison_language=comparison,
        comparison_language_name=(data.get("comparison_language_name") or display_name(comparison)).strip(),
    )


def suite_from_meta(meta: dict | None) -> LanguageSuite:
    if not meta:
        return DEFAULT_SUITE
    if isinstance(meta.get("suite"), dict):
        return LanguageSuite.from_dict(meta["suite"])
    if meta.get("language") or meta.get("comparison_language"):
        return LanguageSuite.from_dict(meta)
    return DEFAULT_SUITE


def role_of(lang: str | None, suite: LanguageSuite | None = None) -> str:
    """primary / comparison for mock profile tables. Unknown codes are treated as primary."""
    return (suite or DEFAULT_SUITE).role(lang) or "primary"


def missing_refusal_pattern_languages(*codes: str) -> list[str]:
    """Language codes that have no shipped wording patterns (family-level)."""
    from .judge import has_refusal_patterns
    seen, out = set(), []
    for code in codes:
        if not code or code in seen:
            continue
        seen.add(code)
        if not has_refusal_patterns(code):
            out.append(code)
    return out
