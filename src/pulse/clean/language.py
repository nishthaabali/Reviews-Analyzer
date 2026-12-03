"""English-only filter (deterministic, no model download).

Groww reviews mix three kinds of non-English text, and each needs its own signal:

* **Non-Latin script** (Devanagari, Tamil, Bengali ...): the share of letters that are not
  Latin.
* **Romanized Hindi ("Hinglish")**, e.g. "bahut accha app hai". It is in Latin script, so
  script checks and generic detectors such as ``langdetect`` miss it. It is detected by
  counting Hindi function and common words. Words that are also English ("me", "to", "or",
  "do", "hi", "mere", "hum", "jab", "tab", "log", "mile") are deliberately left out, so English
  reviews are not hit.
* **Other Latin-script languages**: very few English function words.

Thresholds live in ``config.yaml`` (``clean.language``) and were calibrated on real reviews.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from pulse.config import LanguageConfig

_WORD_RE = re.compile(r"[a-z]+")

# Romanized-Hindi markers, including common spellings ("nahi/nhi/nahin", "rha/raha").
HINGLISH_MARKERS = frozenset(
    """
    hai hain haii hei h hu hoon hun ho hota hoti hote hua hui hue hogi hoga honge tha thi
    nahi nhi nahin nai mat kya kyu kyun kyon kyunki kyuki kaise kaisa kab kaha kahan kuch kuchh
    bahut bohot bahot bhut bohat bhot accha acha achha achchha achcha achi achhi bekar
    bekaar bakwas bakwaas ghatiya gatiya ganda gandha bura buri
    mera meri mujhe mujhko humko hamara hamare hamari tum tumhara tumlog aap aapka aapki apka
    apki apna apne apni yeh ye wo woh voh unka unki unke iska iski iske isme isse usme
    aur lekin magar agar phir fir bhi sirf sab sabhi koi kisi abhi kabhi
    kar karo karna karne karte karta karti kiya kiye kijiye krna kro kr krte krta
    raha rahi rahe rha rhi rhe gaya gayi gya gyi diya diye liya lete leta dete deta
    milta milti mila milega nikal nikalo sakta sakte sakti chahiye chaiye chahie
    paisa paise paiso rupaye bilkul ekdam bhai bhaiya yaar wala wali wale jaise waise
    se ka ki ke ko mein mai logo logon raat jagah thoda zyada jyada jada
    nuksan nuksaan dikkat pareshani samasya shikayat jaldi baar wajah wajase
    lagta lagti laga lage jata jati jate jaye jayega aata aati ayega aaega
    dono ek teen sath saath liye batao bataya samajh pata kese kesa
    kare karein karen karke krke krne ji lgta chahie pehle pehele pahle sahi dalo hoga
    hogi rehti rehta liy taki ya inke thodi kami lo mt hm ap bss bhejte sabse jitna utna
    itna etna dega degi baut sare saare
    """.split()
)

# English function words. Their share separates English from other Latin-script languages.
ENGLISH_FUNCTION_WORDS = frozenset(
    """
    a an the is are was were be been being am i im i'm my me mine you your yours we our us
    they their them he she his her it its this that these those there here what which who
    whom whose when where why how all any both each few more most other some such no nor not
    only own same so than too very can will just should would could shall may might must do
    does did doing have has had having of in on at by for with about against between into
    through during before after above below to from up down out off over under again
    further then once and but or if because as until while also even still yet ever never
    always please dont don't cant can't isnt isn't wont won't didnt didn't doesnt doesn't
    app good bad best worst great nice excellent money support customer service
    """.split()
)


@dataclass(frozen=True)
class LanguageVerdict:
    is_english: bool
    reason: Literal["english", "non_latin_script", "hinglish", "not_english"]
    non_latin_share: float
    hinglish_markers: int
    english_share: float


def _letters(text: str) -> tuple[int, int]:
    total = non_latin = 0
    for ch in text:
        if ch.isalpha():
            total += 1
            if not unicodedata.name(ch, "").startswith("LATIN"):
                non_latin += 1
    return total, non_latin


def detect_language(text: str, cfg: LanguageConfig | None = None) -> LanguageVerdict:
    cfg = cfg or LanguageConfig()
    total, non_latin = _letters(text)
    non_latin_share = non_latin / total if total else 0.0
    tokens = _WORD_RE.findall(text.lower())
    markers = sum(1 for t in tokens if t in HINGLISH_MARKERS)
    english = sum(1 for t in tokens if t in ENGLISH_FUNCTION_WORDS)
    english_share = english / len(tokens) if tokens else 0.0

    def verdict(ok: bool, reason) -> LanguageVerdict:
        return LanguageVerdict(ok, reason, non_latin_share, markers, english_share)

    if non_latin_share > cfg.max_non_latin_share:
        return verdict(False, "non_latin_script")
    if markers >= max(cfg.hinglish_min_markers, cfg.hinglish_min_share * len(tokens)):
        return verdict(False, "hinglish")
    if len(tokens) >= cfg.min_tokens_for_english_check and english_share < cfg.min_english_share:
        return verdict(False, "not_english")
    return verdict(True, "english")
