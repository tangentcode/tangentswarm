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
# The words after a negated ask that belong to it: "(a decision) or approval", "on the port from
# Michal (before I go on)", "on whether ...". Only these are skipped with it. Every later ask is
# judged by its own negation, whatever word joins it ("while the API needs your decision", Codex
# on #887): a list of the words that end a clause is never complete, and a gap in it loses an ask.
_ABOUT = r"\s+(?:on|about|for|regarding|as\s+to)"
_OBJECT_RE = re.compile(
    r"(?:\s+or\s+(?:an?\s+|your\s+)?(?:decision|answer|choice|approval|go-ahead|ok|input)\b)?"
    r"(?:(?:" + _ABOUT + _FEW + r"{1,6}?)?\s+from\s+\w+)?"
    r"(?:" + _ABOUT + r"\s+(?:whether|which\s+(?:one|option|way|of))\b)?", re.I)
_REACH = 200  # how far back a negation can stand


def negated(m, before=''):
    """True when the text before match m (of an Asks pattern) negates it. before: the text that
    stands before the searched text (the line that wraps into it)."""
    kind = m.lastgroup
    if kind not in ('verb', 'noun'):
        return False
    said = m.group(kind)
    if kind == 'verb' and said[:1].isupper() and not said[:2].isupper():
        return False  # a capital starts a new sentence, also when its line break was flattened
    lead = (before + m.string[:m.start(kind) + 1])[-_REACH:]
    lead = _EMPHASIS_RE.sub('', _BREAK_RE.split(lead)[-1][:-1])
    return bool((_VERB_RE if kind == 'verb' else _NOUN_RE).search(lead)) and not _TWICE_RE.search(lead)


class Asks:
    """A compiled ask regex (it ignores the case) whose search() skips the negated matches."""

    def __init__(self, pattern):
        self.re = re.compile(pattern, re.I)

    def search(self, text, pos=0, before=''):
        """The first match at or after pos that no negation turns off, else None. The text
        before pos is still read for a negation, so a window ("the last 600 characters") does
        not cut "do not" off its "need a decision"."""
        while m := self.re.search(text, pos):
            if not negated(m, before):
                return m
            pos = _OBJECT_RE.match(text, m.end()).end()
        return None
