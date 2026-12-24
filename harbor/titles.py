"""Do two titles mean the same game? "The Legend of Zelda The Wind Waker for USA" on a disc is "Zelda: Wind Waker" in a menu.
The same file is in harbor and in n0vacube."""
import re
import unicodedata

SMALL_WORDS = {"the", "of", "and", "a", "in", "for", "legend", "nintendo", "gamecube", "usa"}
NUMBERS = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8"}
SAME = 0.75


def words(title):
    text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().replace("'", "")
    text = re.sub(r"(?<=[a-z])(?=[A-Z0-9])", " ", text).lower()     # MarioParty6
    found = [NUMBERS.get(w, w) for w in re.findall(r"[a-z0-9]+", text)]
    return [w for w in found if w not in SMALL_WORDS] or found


def _initials(found):
    return "".join(w[0] for w in found)


def _same_word(w, v, title, other):
    """Also Kirby and Kirby's, and a last word that is shortened: Collector's Ed."""
    if len(w) > len(v):
        w, v, title = v, w, other
    return w == v or len(w) > 1 and v.startswith(w) and (len(v) - len(w) <= 2 or w == title[-1])


def score(one, other):
    """0 to 1. From SAME on it is probably the same game; more means a closer match. A title of 30 characters or more may have
    been cut off."""
    a, b = words(one), words(other)
    if not a or not b:
        return 0
    for title, found in ((one, a), (other, b)):
        if len(title) >= 30 and len(found) > 1 and len(found[-1]) == 1 and found[-1].isalpha():
            found.pop()                     # the first letter of a word that was cut off
    if "".join(a) == "".join(b):
        return 1
    numbers = [{w for w in found if w.isdigit()} for found in (a, b)]
    if all(numbers) and not numbers[0] & numbers[1] or any(int(w) < 30 for w in numbers[0] ^ numbers[1]):
        return 0                            # Metroid Prime isn't Metroid Prime 2. A missing 2007 may still be the same game
    if [_initials(b)] == a or [_initials(a)] == b:              # TMNT
        return 0.9
    short, long = sorted((a, b), key=len)
    found = sum(any(_same_word(w, v, short, long) for v in long) for w in short)
    # The words that only the longer title has decide between two candidates, but don't count against either
    return found / len(short) * (0.99 + 0.01 * found / len(long))


def file_title(name):
    """The game's name in a file name: without "(USA)", "[!]" and underscores."""
    return " ".join(re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", name).replace("_", " ").split())


def best(titles, candidates):
    """The candidate that fits one of TITLES best, or None. candidates: dict of key -> title."""
    ranked = sorted(((max(score(t, c) for t in titles), key) for key, c in candidates.items()), reverse=True, key=lambda r: r[0])
    return ranked[0][1] if ranked and ranked[0][0] >= SAME else None
