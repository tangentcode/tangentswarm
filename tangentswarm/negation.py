"""Ask words that a negation turns off (tangentswarm #886).

"I do not need a decision from Michal" says that nothing is asked, but the ask regexes matched
its "need a decision" and the card went to Needs Input (platform #1336, #1342, #1345).

Asks(pattern) is a regex with a search() that skips a negated match. Only a match of one of two
named groups can be negated; the other words of the pattern ask whatever stands before them:
  verb   "need a decision", "waiting on your decision": negated by "do not", "no longer",
         "nothing", "no PR", "neither ... nor", "not blocked or ..." right before it.
  noun   "decision needed": negated by "no", "no further", "not a" right before it.
The negation must be next to the ask (only the filler words below may stand between), so
"I did not change the API because it needs your decision" still asks. When it is not clear,
the text asks: a question must not get lost.
"""
import re

from . import localcfg

_NOT = r"(?:\bnot|\bcannot|\w+n['\u2019]t|\b(?:do|does|did|is|are|was|were|wo|would|should)nt|\bnever|\bno\s+longer)"
_AUX = r"(?:do|does|did|am|is|are|was|were|will|would|should|have|has|had|be|been)"
_ADV = (r"(?:yet|currently|actually|really|still|now|even|also|any\s+longer|any\s*more|at\s+all|strictly|"
        r"to|be|been|have|seem|appear|expect)")
_THINK = r"(?:\s+(?:think|believe)(?:\s+that)?\s+(?:i|we|it|this|you|(?:this|the)\s+\w+)(?:\s+(?:will|would|do|does))?)?"
# A word that does not start a new clause ("Neither option works so I need a decision" asks).
_WORD = (r"(?!(?:and|but|so|or|then|because|since|as|if|when|while|until|unless|before|after|which|that|i|we|you|"
         r"though|although|whereas|however|yet|once|where|whose|except|besides|meanwhile|instead|otherwise|"
         r"thus|hence|therefore|plus|despite)\b)"
         r"[\w#][\w#'\u2019/.-]*(?<!\.)")
_FEW = r"(?:\s+" + _WORD + r")"
_OR = r"(?:" + _NOT + r"|\bno|\bnothing)" + _FEW + r"{1,8}\s+or"
_VERB_RE = re.compile(
    r"(?:" + _NOT + _THINK + r"|"
    r"\b(?:neither|nor)" + _FEW + r"{0,3}|\b(?:neither|nor)(?:\s+" + _AUX + r")?\s+(?:i|we|you)|"
    r"\bnone(?:\s+of" + _FEW + r"{1,3})?(?:\s+" + _AUX + r")?|"
    r"\b(?:nothing|nobody|no\s+one)(?:\s+(?:else|here|left|more|open|in\s+(?:it|this(?:\s+pr)?)))?(?:\s+that)?(?:\s+" + _AUX + r")?|"
    r"\bno(?:\s+(?:other|open|more|further))?" + _FEW + r"(?:\s+that)?(?:\s+" + _AUX + r")?|"
    r"\b(?:without|instead\s+of|rather\s+than)|" + _OR + r")(?:\s+" + _ADV + r"){0,3}\s+$", re.I)
_NOUN_RE = re.compile(
    r"(?:" + _NOT + r"|\b(?:no|nor|neither|without|zero)|" + _OR + r")"
    r"(?:\s+(?:an?|any|further|other|more|new|open|additional|extra|separate|immediate|human|user|design|product|your|"
    r"[a-z]+['\u2019]s)){0,3}\s+$", re.I)
# "I cannot go on without waiting for your decision": two negations, so it asks.
_TWICE_RE = re.compile(r"(?:" + _NOT + r"|\b(?:no|nothing))\b[^.?!;:,]*\bwithout\s+(?:\w+\s+){0,3}$", re.I)
_EMPHASIS_RE = re.compile(r"[*_`]+")
# A line break that ends the sentence: before an empty line, a list item, or a capital letter
# ("Blockers: none" / "Need a decision on the port."). Before a small letter the line only wraps.
_BREAK_RE = re.compile(r"\n(?=[ \t]*(?:\n|[^a-z\s]))")
# What a negated "need" (want, wait for) or a "no" governs: a list of things and people, in any
# order and number: "a decision from Michal or your approval (before I go on)", "Michal to confirm
# the port", "on whether ...". An ask that starts in this list is negated with it (Codex on #887:
# "or your approval before I continue" came after "from Michal"). A list item must be followed by
# a word that keeps it an object (_THEN): in "and Michal must confirm ..." a new clause starts, so
# that asks. Every ask after the list is judged by its own negation, whatever word joins it
# ("while the API needs your decision"): a list of the words that end a clause is never complete.
_ABOUT = r"\s+(?:on|of|about|for|regarding|as\s+to)"
_THING = (r"(?:(?:an?|any|the|your|further|other|more|explicit|final|new|separate|human|\w+['\u2019]s)\s+){0,3}"
          r"(?:decisions?|answers?|choice|approval|go-ahead|ok|okay|input|call|pick|confirmation|reply|response|"
          r"feedback|review|sign-off|permission|guidance|help)\b")
_PERSON = r"(?:" + localcfg.HUMAN_RE + r"|you|any(?:one|body)|some(?:one|body)|the\s+owner|\w+bot)\b(?!['\u2019])"
_ON = r"(?:\s+(?!(?:needs?|waiting|please|let|your?|" + localcfg.HUMAN_RE + r")\b)" + _WORD + r"){1,6}?"
_THEN = (r"(?=\s*(?:[.?!;,)/]|$)|\s+(?:before|from|on|of|about|for|regarding|as\s+to|or|nor|and|to|at|in|here|now|yet|"
         r"either|any\s*more|today|first|again)\b{more})")
_NEED_RE = re.compile(r"\b(?:needs?|wants?|requires?|(?:wait|waits|waiting)\s+(?:for|on))(?=\s)", re.I)
_NO_RE = re.compile(r"\b(?:no|neither)(?=\s)", re.I)


def _objects(more=''):
    """The regex of the list that a negated word governs. more: what else may follow an item."""
    then = _THEN.replace('{more}', more)

    def items(then):
        return r"(?:for\s+)?(?:" + _THING + r"|" + _PERSON + r")" + then + r"(?:\s+to" + _ON + then + r")?"
    item = items(then)
    verb = (r"(?:(?:(?:do|does|did|am|is|are)\s+(?:i|we|it)\s+)?(?:(?:to|have|be|am|is)\s+){0,2}"
            r"(?:needs?|wants?|requires?|(?:wait|waiting)\s+(?:for|on))\s+)?")  # "or wait for ...", never after "and"
    # after "and", "your approval is needed" is a new clause, also after a "no"
    join = (r"(?:\s*,?\s+n?or\s+" + verb + r"|\s*/\s*)" + item +
            r"|\s*,?\s+and(?:/or)?\s+" + items(_THEN.replace('{more}', '')) +
            r"|\s*,\s+" + item + r"(?=\s*,|\s+(?:n?or|and)\b)")
    return re.compile(r"\s+" + item + r"(?:(?:" + _ABOUT + _ON + r"(?:\s+(?:and|or)" + _ON + r")?)?(?:" + join + r"|\s+from\s+" + _PERSON + then +
                      r"|" + _ABOUT + r"\s+(?:whether|which\s+(?:one|option|way|of))\b))*", re.I)


_OBJECTS_RE = _objects()
_NO_OBJECTS_RE = _objects(r"|\s+(?:(?:is|are|was|were)\s+)?(?:needed|required|necessary)\b")  # "no decision is needed"
_REACH = 200  # how far back a negation can stand


def _lead(text, at, before):
    """The words of the same sentence before text[at], with no emphasis marks."""
    lead = (before + text[:at + 1])[-_REACH:]
    return _EMPHASIS_RE.sub('', _BREAK_RE.split(lead)[-1][:-1])


def _negates(rx, word, lead):
    if rx is _VERB_RE and word[:1].isupper() and not word[:2].isupper():
        return False  # a capital starts a new sentence, also when its line break was flattened
    return bool(rx.search(lead)) and not _TWICE_RE.search(lead)


def negated(m, before=''):
    """True when the text before match m (of an Asks pattern) negates it. before: the text that
    stands before the searched text (the line that wraps into it)."""
    kind = m.lastgroup
    return kind in ('verb', 'noun') and _negates(_VERB_RE if kind == 'verb' else _NOUN_RE, m.group(kind),
                                                 _lead(m.string, m.start(kind), before))


def spans(text, before=''):
    """[(start, end)] of each negated "need" or "no" of text with the list it governs."""
    # the same length: a mark of emphasis is a space, a line break that ends the sentence is a ";"
    text = _BREAK_RE.sub(';', _EMPHASIS_RE.sub(lambda m: ' ' * len(m.group()), text))
    out = []
    for m in _NEED_RE.finditer(text):
        objects = _OBJECTS_RE.match(text, m.end())
        if objects and _negates(_VERB_RE, m.group(), _lead(text, m.start(), before)):
            out.append((m.start(), objects.end()))
    for m in _NO_RE.finditer(text):
        objects = _NO_OBJECTS_RE.match(text, m.end())
        said = text[m.end():m.end() + 9].lstrip()[:2]
        fresh = said[:1].isupper() and not said.isupper()  # "Blockers: no Your approval ...": a flattened line break
        if objects and not (fresh or said == 'A '):
            out.append((m.start(), objects.end()))
    return out


class Asks:
    """A compiled ask regex (it ignores the case) whose search() skips the negated matches."""

    def __init__(self, pattern):
        self.re = re.compile(pattern, re.I)

    def search(self, text, pos=0, before=''):
        """The first match at or after pos that no negation turns off, else None. The text
        before pos is still read for a negation, so a window ("the last 600 characters") does
        not cut "do not" off its "need a decision"."""
        off = None
        while m := self.re.search(text, pos):
            off = spans(text, before) if off is None else off
            end = max((e for s, e in off if s <= m.start() < e), default=None)
            if end is None and not negated(m, before):
                return m
            pos = end or m.end()
        return None
