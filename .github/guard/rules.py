"""The one banned-content list every customer-text check uses (GUARD-SPEC section 5, K1-K5, K9, K10).

site/check.py, tools/guard/customer_text.py and tools/guard/legal_guard.py all read their rules from here, so a rule
changes in one place. Stdlib only: the trusted verifier runs this with `python3 -I` and nothing installed.

Every match runs on normalized text (NFKC, zero-width characters and soft hyphens removed, HTML entities decoded,
whitespace collapsed, lowercased), so "B&#101;ta", "Be​ta" and "ＢＥＴＡ" are all "beta".
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from html import unescape
import re
import unicodedata

# --- normalization --------------------------------------------------------------------------------------------------
_INVISIBLE = re.compile('[­​‌‍⁠﻿]')


def normalize(text: str) -> str:
    """What a customer reads, for matching: NFKC, invisible characters out, entities decoded, one space, lowercase."""
    text = unescape(unescape(text))  # twice: "&amp;#98;eta" in a template that is escaped once more at render time
    text = _INVISIBLE.sub('', unicodedata.normalize('NFKC', text))
    return ' '.join(text.split()).lower()


# --- the rules ------------------------------------------------------------------------------------------------------
# K1: "beta" anywhere, including inside words, host names and key prefixes. Internal identifiers no person sees are
# taken out first by the reviewed allowlist (tools/guard/allowlist.json), never by loosening this pattern.
BETA = re.compile(r'beta')

# K2(b): a trial length. Always a failure in customer text, whatever is approved.
_NUM = (r'(?:\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fourteen|fifteen|twenty|'
        r'thirty|forty|forty-five|sixty|ninety|couple(?: of)?|few|half an?|half)')
_UNIT = r'(?:days?|weeks?|wks?|fortnights?|months?|mos?|hours?|hrs?|d|wk|mo)'
_COUNT = _NUM.replace('|a|an|', '|')  # "once a day the trial checks..." is a frequency, not a length
TRIAL_LENGTH = re.compile('|'.join((
    rf'\b{_NUM}[- ]?{_UNIT}\s+(?:free|trial|on us|of free|risk[- ]free)\b',
    rf'\b(?:free|trial)\s+(?:for\s+)?{_NUM}[- ]{_UNIT}\b',
    rf'\b{_NUM}[- ]?(?:day|week|fortnight|month)\s+(?:free\s+)?trial\b',
    r'\bfirst (?:week|fortnight|month) (?:is )?free\b',
    r'\ba fortnight\b[^.!?]{0,40}\btrial\b|\btrial\b[^.!?]{0,60}\b(?:a )?fortnight\b',
    r'\bbiweekly trial\b',
    rf'\b(?:left|remaining) in your (?:free )?trial\b',
    rf'\btrial\b[^.!?]{{0,60}}\b(?:expires|ends|is over) in\s+{_NUM}',
    rf'\btrial\b[^.!?]{{0,60}}\b{_COUNT}[- ]{_UNIT}\b',
    rf'\b{_COUNT}[- ]{_UNIT}\b[^.!?]{{0,40}}\btrial\b',
)))
# Exact, reviewed exceptions (GUARD-SPEC K2(b)): a cadence ("checks in every 2 days", "once a day"), the call-attempt
# phrase and the offline limit are not a trial length. Each is an exact phrase, matched on the normalized sentence.
TRIAL_EXCEPTIONS = re.compile(
    r'\b(?:every|each|once (?:a|every)|twice (?:a|every)|per)\s+(?:\d+\s+|other\s+)?(?:day|days|week|weeks|hour|hours)\b'
    r'|\bin any 24 hours\b|\bafter the last successful check\b|\bafter its last check\b')

# K3: a price. Currency signs and words, per-period and per-seat pricing. `${` is a template, never a price; a lone
# "$1".."$9" is a regular-expression or NSIS back-reference, never a price ("$29" and "$5.00" are prices).
PRICE = re.compile('|'.join((
    r'[€£¢]\s?\d',
    r'\$\s?(?:\d{2,}|\d[.,]\d)',
    r'(?<![\w\\])\$\d(?![\w])(?=.*[a-z]{3})',
    r'\b\d[\d,.]*\s?(?:usd|dollars?|bucks|cents)\b',
    r'\busd\b',
    r'\d\s?/\s?(?:mo|month|seat|user|yr|year)\b',
    r'\bper (?:seat|user)\b',
    r'\d[\d,.]*\s?(?:a|per) (?:month|year|seat|user)\b',
    r'\b\d+(?:\.\d+)?\s?(?:%|percent\b)',
)))
# In the app's own screens prices are the product (an estimate has unit prices and "price per seat" can be an estimate
# line), so there a price counts only in a sentence about what Takeoff Pal itself costs.
OWN_PRICE_CONTEXT = re.compile(r'\b(?:subscri\w*|takeoff pal|your plan|our plan|monthly plan|billing|license fee|'
                               r'renew\w*|free trial|your trial)\b')

# K4: names that must never appear (customers, suppliers, people), as (length, first 16 hex of sha256 of the
# lowercase word), so this file does not spell them. Matched as a substring of letters, so compounds and hosts count.
# The 16-hex set is site/check.py's BANNED_WORDS (word match there); the lengths here make the substring scan cheap.
BANNED_WORDS = frozenset({
    '0357513deb903a05', '07d046d5fac12b3f', '3fb847f1d0c26c90', '4135aa9dc1b842a6',
    '5ddad0e920011084', '6201eb4dccc956cc', '6700869c8ff7480e', '8ce228d0c611af7d',
    'ae4987f717baa7a0', 'f86d1f3cf1ed6d53'})
# Substring-matched (GUARD-SPEC K4): the ones that must not hide inside a longer word or host name either.
BANNED_SUBSTRINGS = frozenset({(5, 'ae4987f717baa7a0')})

# The app's own screens say "mark" (a plan mark) all the time; that one name is matched everywhere else.
APP_COMMON_WORDS = frozenset({'6201eb4dccc956cc'})

# K5: placeholders and drafting markers left in customer text. The app's screens may say "unverified" (a count not
# yet checked) and use [[ ]] in code, so there only the legal set's own markers count.
_MARKERS = (r'\[\[\s*(?:needs|launch|depends|at approval|tbd)', r'needs tim', r'\btbd\b', r'\blorem\b',
            r'\[_{2,}\]', r'remove before publishing', r'attorney review', r'\bowner decision\b')
PLACEHOLDER = re.compile('|'.join((*_MARKERS, r'\[\[', r'\]\]', r'depends:', r'launch:', r'at approval:',
                                    r'\bunverified\b', r'\btodo\b')))
APP_PLACEHOLDER = re.compile('|'.join(_MARKERS))
DRAFT = re.compile(r'\bDRAFT\b')  # case-sensitive: an app screen may say "draft" about a job
UNRENDERED = re.compile(r'\{\{\s*[A-Za-z_]+\s*\}\}')  # only in rendered output (pages, emails), never in a template

# K8: the operator. A document's first operator mention is this sentence; "TakeoffPal" stands alone only as
# "TakeoffPal LLC" or inside an email address or domain (site/check.py OPERATOR_LINE).
OPERATOR_LINE = ('TakeoffPal LLC, a Florida limited liability company, doing business as Takeoff Pal (Florida document '
                 'number L26000568083)')
OPERATOR_SENTENCE = f'Takeoff Pal is operated by {OPERATOR_LINE}.'
BARE_BRAND = re.compile(r'(?<![@\w.-])TakeoffPal\b(?!-| LLC\b)(?!\.\w)(?!@)')

# K9: the owner's personal name in customer text (the first name as a whole word, the surname anywhere).
PERSONAL = re.compile(r'\btim\b|dunkin', re.IGNORECASE)

# K10: secrets, in any added line of any file. Same pattern as site/check.py SECRET, minus the card-number part, which
# is checked with Luhn on customer text only (long digit runs are everywhere in fixtures).
SECRET = re.compile(
    r'polar_(?:oat|pat|at|rt|cst)_\w+|(?<![\w-])sk-(?:proj-|ant-)?(?=[\w-]*\d)(?=[\w-]*[A-Z])[A-Za-z0-9_-]{40,}|\bgh[pousr]_\w{30,}|github_pat_\w+|\beyJ[\w-]{8,}\.[\w-]{8,}\.'
    r'|\b(?:[sr]k|rkcs)_(?:live|test)_\w+|\bwhsec_\w+|BEGIN [A-Z ]*PRIVATE KEY|\bAKIA[0-9A-Z]{16}\b')
CARD = re.compile(r'\b(?:\d[ -]?){13,19}\b')


def luhn(digits: str) -> bool:
    numbers = [int(d) for d in digits if d.isdigit()]
    total = sum(n if i % 2 == 0 else (n * 2 - 9 if n > 4 else n * 2) for i, n in enumerate(reversed(numbers)))
    return 13 <= len(numbers) <= 19 and total % 10 == 0


def banned_word(text: str, skip: frozenset = frozenset()) -> str | None:
    """A banned name in normalized text: a whole word from BANNED_WORDS, or a substring from BANNED_SUBSTRINGS."""
    letters = re.findall(r'[a-z]+', text)
    for word in letters:
        digest = hashlib.sha256(word.encode()).hexdigest()[:16]
        if digest in BANNED_WORDS and digest not in skip:
            return word
    lengths = {length for length, _ in BANNED_SUBSTRINGS}
    hashes = {digest for _, digest in BANNED_SUBSTRINGS}
    for word in letters:
        for length in lengths:
            for start in range(0, len(word) - length + 1):
                if hashlib.sha256(word[start:start + length].encode()).hexdigest()[:16] in hashes:
                    return word
    return None


# --- applying them --------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Hit:
    rule: str
    found: str


# Which rules apply where. 'app' is the app's own screens (prices only about Takeoff Pal itself); 'rendered' adds the
# check for a {{FIELD}} left unfilled.
SURFACES = ('legal', 'site', 'email', 'installer', 'app', 'k14', 'internal')
# K14: a string in a file outside every customer surface gets K1-K4, so customer copy cannot move into an unlisted file
# to avoid the checks. Internal legal material (legal/internal) gets K4 and K10 (GUARD-SPEC 2.2).
ONLY = {'k14': ('K1', 'K2', 'K3', 'K4'), 'internal': ('K4', 'K10')}


def clean(text: str, width: int = 60) -> str:
    """Candidate text made safe for a log line: one line, no workflow commands, no markup, at most `width` chars."""
    text = re.sub(r'[^A-Za-z0-9 _.,;:\'"?!()/+#=\[\]-]', ' ', text.replace('::', ' '))
    return ' '.join(text.split())[:width]


def check_text(text: str, surface: str, rendered: bool = False) -> list[Hit]:
    """Every banned-content hit in one customer string."""
    assert surface in SURFACES, surface
    said = normalize(text)
    hits = []
    if (found := BETA.search(said)):
        hits.append(Hit('K1 beta', _around(said, found)))
    if (found := TRIAL_LENGTH.search(said)) and not TRIAL_EXCEPTIONS.search(found.group(0)) and not (
            TRIAL_EXCEPTIONS.search(said) and not re.search(r'\b(?:free|lasts?|ends?|expires?|left|long)\b', said)):
        hits.append(Hit('K2 trial length', found.group(0)))
    app = surface == 'app'
    # A bare lowercase token such as "usd" is an API value, not a sentence about a price; "$29" alone still is.
    found = PRICE.search(said)
    if found and ' ' not in said and not re.search(r'[$€£¢]\s?\d', said):
        found = None
    if found and (not app or OWN_PRICE_CONTEXT.search(said)):
        hits.append(Hit('K3 price', found.group(0)))
    if (word := banned_word(said, APP_COMMON_WORDS if app else frozenset())):
        hits.append(Hit('K4 banned name', word[:2] + '…'))  # never print the name itself
    if (found := (APP_PLACEHOLDER if app else PLACEHOLDER).search(said)) or (not app and (found := DRAFT.search(text))):
        hits.append(Hit('K5 placeholder', found.group(0)))
    if rendered and (found := UNRENDERED.search(text)):
        hits.append(Hit('K5 placeholder', found.group(0)))
    if (found := PERSONAL.search(said)):
        hits.append(Hit('K9 personal name', found.group(0)[:2] + '…'))
    if (found := SECRET.search(text)):
        hits.append(Hit('K10 secret', found.group(0)[:6] + '…'))
    for found in CARD.finditer(text):
        if luhn(found.group(0)):
            hits.append(Hit('K10 card number', '…' + re.sub(r'\D', '', found.group(0))[-4:]))
            break
    if surface in ONLY:
        hits = [hit for hit in hits if hit.rule.startswith(ONLY[surface])]
    return [Hit(hit.rule, clean(hit.found)) for hit in hits]


def _around(text: str, found: re.Match, width: int = 30) -> str:
    return text[max(0, found.start() - width):found.end() + width]
