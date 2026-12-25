"""The dashboard builds with font files from locked packages, not from Google."""

import json
import re
from pathlib import Path

import pytest

DASHBOARD = Path(__file__).parents[1] / "dashboard"
LAYOUT = (DASHBOARD / "src/app/layout.jsx").read_text()
FONTS = (DASHBOARD / "src/app/fonts.css").read_text()


def _holds(unicode_range: str, character: str) -> bool:
    for part in unicode_range.split(","):
        first, _, last = part.strip().removeprefix("U+").partition("-")
        if int(first, 16) <= ord(character) <= int(last or first, 16):
            return True
    return False


def _extended_ranges(family: str) -> list[str]:
    faces = re.findall(r"@font-face \{([^}]*)\}", FONTS)
    return [
        re.search(r"unicode-range: ([^;]+);", face)[1]
        for face in faces
        if f'font-family: "{family} Extended"' in face
    ]


def test_no_dashboard_source_asks_google_for_a_font():
    sources = [
        path
        for path in (DASHBOARD / "src").rglob("*")
        if path.suffix in {".css", ".js", ".jsx", ".mjs", ".ts", ".tsx"}
    ]
    assert DASHBOARD / "src/app/layout.jsx" in sources
    asks = re.compile(r"next/font/google|fonts\.(googleapis|gstatic)\.com")
    assert [path.name for path in sources if asks.search(path.read_text())] == []


def test_every_font_file_comes_from_a_locked_package():
    files = re.findall(
        r"\.\./\.\./node_modules/(@[\w-]+/[\w-]+)/files/", LAYOUT + FONTS
    )
    assert len(files) == 11
    declared = json.loads((DASHBOARD / "package.json").read_text())["dependencies"]
    assert not (DASHBOARD / "package-lock.json").exists()
    lock = (DASHBOARD / "bun.lock").read_text()
    for package in set(files):
        version = declared[package]
        assert re.fullmatch(r"\d+\.\d+\.\d+", version), package
        assert f'"{package}": ["{package}@{version}", "", {{}}, "sha512-' in lock


@pytest.mark.parametrize(
    "family, characters",
    [("Geist", "ƒłāĆệЖ"), ("JetBrains Mono", "λƒłāĆệЖ")],
)
def test_characters_outside_latin_have_their_own_file(family, characters):
    """The Latin file must not claim them: it holds only pieces of "Ć"."""
    latin = re.findall(r'"(U\+0000-00FF[^"]*)"', LAYOUT)
    assert len(latin) == 2
    extended = _extended_ranges(family)
    # Both ranges hold the dagger, as in Google's stylesheet; only this file draws it.
    assert any(_holds(value, "†") for value in extended)
    for character in characters:
        assert any(_holds(value, character) for value in extended), character
        assert not any(_holds(value, character) for value in latin), character


@pytest.mark.parametrize(
    "name, family, weight, size",
    [("sans", "Geist", "300 700", "104.76%"), ("mono", "JetBrains Mono", "400 600", "134.59%")],
)
def test_font_weights_and_fallback_metrics(name, family, weight, size):
    definitions = LAYOUT.split("localFont({")[1:]
    [latin] = [block.split("});")[0] for block in definitions if f"--font-{name}-latin" in block]
    assert "adjustFontFallback: false" in latin
    assert f'weight: "{weight}"' in latin

    faces = re.findall(r"@font-face \{([^}]*)\}", FONTS)
    extended = [face for face in faces if f'"{family} Extended"' in face]
    assert extended and all(f"font-weight: {weight};" in face for face in extended)
    [fallback] = [face for face in faces if f'"{family} Fallback"' in face]
    assert f"size-adjust: {size};" in fallback


def test_bold_headings_use_the_top_geist_weight():
    styles = (DASHBOARD / "src/app/globals.css").read_text()
    for selector in (".pp-title", ".pp-verdict-rate", ".tri-box-count"):
        block = styles.split("\n" + selector + " {", 1)[1].split("}", 1)[0]
        assert "font-weight: 700;" in block, selector


def test_the_font_variables_end_in_the_metric_fallbacks():
    assert 'import "./fonts.css";' in LAYOUT
    for name, family in (("sans", "Geist"), ("mono", "JetBrains Mono")):
        assert f'variable: "--font-{name}-latin"' in LAYOUT
        assert (
            f'--font-{name}: var(--font-{name}-latin), "{family} Extended", '
            f'"{family} Fallback";'
        ) in FONTS


def test_no_style_names_the_web_font_without_its_variable():
    """next/font/local gives the file another family name than Google's loader."""
    styles = (DASHBOARD / "src/app/globals.css").read_text()
    for value in re.findall(r"font-family:([^;]+);", styles):
        if "JetBrains Mono" in value or "Geist" in value:
            assert value.strip().startswith("var(--font-"), value
