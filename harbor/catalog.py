"""The games in the menu: games.json and covers/, compared with what the GameCube unit has on its drive.

A game whose bank is empty isn't shown to the guests. A bank that seems to hold another game is only reported on the control
page: titles are written in many ways, so a wrong guess here would hide a good game.
"""
import re
import time
import unicodedata

from .config import GAMES, RATINGS, ROOT, ConfigError, load_games

COVERS = ROOT / "covers"
COVER_TYPES = (".jpg", ".jpeg", ".png", ".webp")
SMALL_WORDS = {"the", "of", "and", "a", "in", "for", "legend", "nintendo", "gamecube", "usa"}
NUMBERS = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8"}
CARD_BANK = 0                               # LodgeNet's memory card program, not a game


def _words(title):
    text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower().replace("'", "")
    words = [NUMBERS.get(w, w) for w in re.findall(r"[a-z0-9]+", text)]
    return [w for w in words if w not in SMALL_WORDS] or words


def _initials(words):
    return "".join(w[0] for w in words)


def same_game(ours, theirs):
    """Do two titles seem to mean the same game? The unit's titles are cut off after 31 characters."""
    a, b = _words(ours), _words(theirs)
    if len(theirs) >= 30 and len(b) > 1 and len(b[-1]) == 1:
        b.pop()                             # the first letter of a word that was cut off
    if not a or not b:
        return True                         # nothing to compare
    numbers = [{w for w in words if w.isdigit()} for words in (a, b)]
    if all(numbers) and not numbers[0] & numbers[1]:
        return False
    if "".join(a) == "".join(b) or [_initials(b)] == a or [_initials(a)] == b:      # Wario Ware = WarioWare; TMNT
        return True
    short, long = sorted((a, b), key=len)
    found = sum(any(w == v or min(len(w), len(v)) > 1 and (w.startswith(v) or v.startswith(w)) for v in long) for w in short)
    return found / len(short) >= 0.75


class Catalog:
    """`shown` is what the guests can choose from. It is replaced as a whole, so any thread can use it."""

    def __init__(self, games, hide_empty=True, path=GAMES, covers=COVERS, log=print):
        self.games, self.hide_empty, self.path, self.folder, self.log = tuple(games), hide_empty, path, covers, log
        self.banks, self.checked = None, None       # bank -> title on the drive, or None if it is empty / when that was read
        self.version = 0                            # changes with everything the pages show
        self.changed = lambda: None
        self.files = self._files()
        self._compare()

    # ---- the drive
    def set_drive(self, banks):
        self.checked = time.strftime("%H:%M")
        if banks != self.banks:
            self.banks = banks
            self._update()
            self.log("GAME %d of %d games are in the menu" % (len(self.shown), len(self.games)))
            for note in self.notes[:5]:
                self.log("GAME " + note)
            if self.notes[5:]:
                self.log("GAME and %d more, see the control page" % len(self.notes[5:]))
        else:
            self.changed()

    def _compare(self):
        shown, notes, extra = [], [], dict(self.banks or {})
        for g in self.games:
            title = extra.pop(g.bank, None)
            if self.banks is not None and title is None:
                notes.append("bank %d, %s: %s%s" % (
                    g.bank, g.title, "the bank is empty" if g.bank in self.banks else "the drive has no such bank",
                    ", so the game is hidden" if self.hide_empty else ""))
                if self.hide_empty:
                    continue
            elif title is not None and title != g.drive_title and not same_game(g.title, title):
                notes.append("bank %d, %s: the drive says \"%s\". Is that the same game? Then add \"drive_title\": \"%s\" to it in "
                             "games.json" % (g.bank, g.title, title, title.replace('"', '\\"')))
            shown.append(g)
        for bank, title in extra.items():
            if title is not None and bank != CARD_BANK:
                notes.append("bank %d: \"%s\" is on the drive, but not in the menu" % (bank, title))
        self.shown, self.notes = tuple(shown), notes

    def _update(self):
        self._compare()
        self.version += 1
        self.changed()

    # ---- the files
    def _files(self):
        """What changes when somebody edits the menu."""
        files = [self.path, *(sorted(self.folder.iterdir()) if self.folder.is_dir() else ())]
        found = []
        for f in files:
            try:
                s = f.stat()
                found.append((f.name, s.st_mtime_ns, s.st_size))
            except OSError:                         # it was removed just now
                pass
        return found

    def reload(self):
        """Take over changes in games.json and covers/. With a mistake in the file the old list stays."""
        files = self._files()
        if files == self.files:
            return
        self.files = files
        try:
            self.games = tuple(load_games(self.path))
        except ConfigError as e:
            self.log("ERROR %s. The menu stays as it was." % e)
            return
        self.log("GAME the menu was changed: %d games" % len(self.games))
        self._update()

    # ---- the pages
    def covers(self):
        """bank -> address of the picture. The time in it makes the browser load a changed one again."""
        found = {}
        for name, changed, _ in self.files:
            stem, _, kind = name.rpartition(".")
            if stem.isdigit() and "." + kind.lower() in COVER_TYPES:
                found[int(stem)] = "/covers/%s?%d" % (name, changed // 1000000)
        return found

    def snapshot(self):
        return {"version": self.version, "shown": len(self.shown), "games": len(self.games), "checked": self.checked,
                "notes": self.notes}

    def describe(self, more=()):
        """For the pages: every game by its bank, and the order of those in the menu. more: games that a screen still plays
        although they were removed from the list."""
        covers, games = self.covers(), {g.bank: g for g in (*more, *self.games)}
        return {"version": self.version, "shown": [g.bank for g in self.shown],
                "games": {b: {"title": g.title, "rating": g.rating, "rating_text": RATINGS[g.rating], "text": g.text,
                              "cover": covers.get(b)} for b, g in games.items()}}
