from __future__ import annotations

import pytest

from pulse.clean.language import detect_language
from pulse.config import LanguageConfig

ENGLISH = [
    "Withdrawal to my bank account took five days and support kept saying wait",
    "Groww is a very good aap. This app is very simple for using.",  # "aap" typo, one marker
    "Excellent platform, user friendly interface, smooth experience and quick withdrawals overall",
    "I am facing login issues after the latest update, please fix this soon",
    "Please Groww app secondary demat account option chahie for long term",  # one Hindi word
    "MTF interest charges are hidden and the F&O brokerage is higher than Zerodha",
]
HINDI_SCRIPT = [
    "बहुत अच्छी सर्विस है और बहुत ही सरल है",
    "Groww customer Care service sahi नहीं है, बहुत time लेता है",
    "लुटेरा, चोर, Very bad and fraud broker. Sold all MTF position and made me lose 4 lakh",
    "உலக பங்குகளின் விலை மற்றும் சாட்டை பார்க்க வசதி பண்ணி தாருங்கள்",
    "Very good app. ભારતની ખૂબ જ સરળતાથી વાપરી શકાય અને સમજવામાં",
]
HINGLISH = [
    "bahut achha app hai treding karne wala so very easy and beautiful",
    "app ko open kar rha hu automatic back ho ja rha hai koi bhi download na kare",
    "worst update till date. sahi se chalta bhi nahin hai tumhara app",
    "stocks buy or sell krne ke liye best app hai.",
    "Bahut hidden charges lagate hai alag alag reason se charges cut karte hai",
]
OTHER = [
    "ami ajke theke proti din akbar kore chart dekte asbo",  # romanized Bengali
    "jatt de thikane baliye kbhi treding kbhi thane baliye",
]


@pytest.mark.parametrize("text", ENGLISH)
def test_english_kept(text: str) -> None:
    verdict = detect_language(text)
    assert verdict.is_english, verdict


@pytest.mark.parametrize("text", HINDI_SCRIPT)
def test_non_latin_script_dropped(text: str) -> None:
    assert detect_language(text).reason == "non_latin_script"


@pytest.mark.parametrize("text", HINGLISH)
def test_romanized_hindi_dropped(text: str) -> None:
    assert detect_language(text).reason == "hinglish"


@pytest.mark.parametrize("text", OTHER)
def test_other_latin_languages_dropped(text: str) -> None:
    assert detect_language(text).reason == "not_english"


def test_thresholds_are_configurable() -> None:
    lenient = LanguageConfig(max_non_latin_share=0.5)
    assert detect_language(HINDI_SCRIPT[2], lenient).reason != "non_latin_script"
