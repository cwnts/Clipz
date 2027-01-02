"""Turns raw library rows into something to browse: titles, medals, play sessions and shelves.

Nothing here touches Qt, so the desktop app, the overlay, the browser page and the tests all share the same rules.
"""

from __future__ import annotations

import datetime as dt
import json
import operator
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .games import canonical_game

Clip = dict[str, Any]

SESSION_GAP_SECONDS = 3 * 3600.0

_NUMBER_WORDS = {
    2: "Two", 3: "Three", 4: "Four", 5: "Five", 6: "Six", 7: "Seven", 8: "Eight", 9: "Nine", 10: "Ten",
}  # fmt: skip

# label -> (title, rank). The rank orders "Best plays"; 0 means it never appears there.
_EVENTS: dict[str, tuple[str, float]] = {
    "ace": ("Ace", 5.5),
    "quadkill": ("Quad kill", 4.0),
    "triplekill": ("Triple kill", 3.0),
    "doublekill": ("Double kill", 2.0),
    "clutch": ("Clutch", 4.5),
    "bombdefuse": ("Bomb defused", 2.5),
    "rampage": ("Rampage", 5.5),
    "killingspree": ("Killing spree", 3.0),
    "dominating": ("Dominating", 3.4),
    "megakill": ("Mega kill", 3.8),
    "unstoppable": ("Unstoppable", 4.2),
    "wickedsick": ("Wicked sick", 4.6),
    "monsterkill": ("Monster kill", 5.0),
    "ultrakill": ("Ultra kill", 4.0),
    "godlike": ("Godlike", 5.4),
    "beyondgodlike": ("Beyond godlike", 5.8),
    "kill": ("Kill", 1.2),
    "headshot": ("Headshot", 1.4),
    "knifekill": ("Knife kill", 2.6),
    "zeuskill": ("Zeus kill", 2.2),
    "multikill": ("Five kills or more", 5.4),
    "quadrakill": ("Quadra kill", 4.0),
    "pentakill": ("Pentakill", 5.5),
    "teamace": ("Team ace", 2.5),
    "objectivesteal": ("Objective stolen", 4.2),
    "baronkill": ("Baron taken", 1.8),
    "dragonkill": ("Dragon taken", 1.0),
    "aegis": ("Aegis picked up", 1.2),
    "assist": ("Assist", 0.6),
    "death": ("Death", 0.2),
    "roundmvp": ("Round MVP", 1.6),
    "victory": ("Victory", 2.8),
    "goal": ("Goal", 2.0),
    "aerialgoal": ("Aerial goal", 3.4),
    "longgoal": ("Long goal", 3.0),
    "overtimegoal": ("Overtime goal", 4.2),
    "bicyclegoal": ("Bicycle goal", 3.6),
    "backwardsgoal": ("Backwards goal", 3.0),
    "turtlegoal": ("Turtle goal", 3.2),
    "poolshot": ("Pool shot", 3.0),
    "hoopsswishgoal": ("Swish", 3.0),
    "specialgoal": ("Special goal", 3.0),
    "hattrick": ("Hat trick", 5.0),
    "epicsave": ("Epic save", 3.0),
    "save": ("Save", 1.6),
    "demolition": ("Demolition", 1.0),
    "bosskill": ("Boss kill", 4.0),
    "mythicplus": ("Mythic+ in time", 4.4),
    "overtake": ("Overtake", 1.4),
    "fastestlap": ("Fastest lap", 2.6),
    "collision": ("Collision", 1.0),
    "racewin": ("Race win", 5.0),
    "audiospike": ("Loud moment", 0.0),
    "advancement": ("Advancement", 1.0),
    "challenge": ("Challenge complete", 2.0),
}
_KILLS = {
    "ace": 5, "rampage": 5, "pentakill": 5, "multikill": 5,
    "quadkill": 4, "ultrakill": 4, "quadrakill": 4,
    "triplekill": 3, "doublekill": 2,
}  # fmt: skip

_EDITS = {
    "trimmed": "Trimmed",
    "edited": "Edited",
    "gif": "GIF",
    "frame": "Still",
    "audio_mute-mic": "Without mic",
    "audio_mix": "Mixed audio",
    "audio_mute-all": "Muted",
    "audio_extract-mp3": "Audio only",
}
_COMPRESSED_RE = re.compile(r"^compressed(\d+)mb$", re.IGNORECASE)
_NK_RE = re.compile(r"^(\d+)k$", re.IGNORECASE)
_STREAK_RE = re.compile(r"^streak(\d+)$", re.IGNORECASE)
_AUTO_STEM_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_STEM_TRIGGER_RE = re.compile(r"_([A-Za-z0-9-]+)_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")

#: "9:11 PM" when False, "21:11" when True. The desktop app sets this from the system locale.
use_24_hour_clock = False


# ------------------------------------------------------------------ one clip


def _key(trigger: str) -> str:
    return re.sub(r"[\s_]+", "", str(trigger or "")).lower()


def _humanize(label: str) -> str:
    words = _CAMEL_RE.sub(" ", str(label or "").replace("_", " ")).split()
    text = " ".join(word if word.isupper() and len(word) > 1 else word.lower() for word in words)
    return text[:1].upper() + text[1:] if text else ""


def edit_label(clip: Clip) -> str:
    """How a derived clip was made ("Trimmed", "Under 10 MB"), or '' for an original recording."""
    trigger = str(clip.get("trigger_type") or "")
    known = _EDITS.get(trigger.lower())
    if known:
        return known
    compressed = _COMPRESSED_RE.match(trigger)
    return f"Under {compressed.group(1)} MB" if compressed else ""


def base_trigger(clip: Clip) -> str:
    """The event behind a clip. An edit keeps the event of the recording it was made from."""
    if not edit_label(clip):
        return str(clip.get("trigger_type") or "Manual")
    found = _STEM_TRIGGER_RE.search(Path(str(clip.get("filename") or "")).stem)
    return found.group(1) if found else "Manual"


def is_manual(clip: Clip) -> bool:
    return _key(base_trigger(clip)) in {"manual", "", "recording", "bookmark"}


def kills(clip: Clip) -> int:
    """Kills in one go, when the event says so (0 otherwise)."""
    key = _key(base_trigger(clip))
    if key in _KILLS:
        return _KILLS[key]
    many = _NK_RE.match(key)
    return int(many.group(1)) if many else 0


def medal(clip: Clip) -> str:
    """"gold" for five kills or more in one go, "silver" for four, "bronze" for three, "" for anything else."""
    count = kills(clip)
    return "gold" if count >= 5 else {4: "silver", 3: "bronze"}.get(count, "")


def medals(clips: Iterable[Clip]) -> dict[str, int]:
    """How many of each medal `clips` earned. An edited copy doesn't count twice."""
    tally = {"gold": 0, "silver": 0, "bronze": 0}
    for clip in clips:
        won = "" if edit_label(clip) else medal(clip)
        if won:
            tally[won] += 1
    return tally


def rank(clip: Clip) -> float:
    """How impressive the play is. 0 for anything that isn't a scored event, and for edits of one."""
    if edit_label(clip):
        return 0.0
    key = _key(base_trigger(clip))
    if key in _EVENTS:
        return _EVENTS[key][1]
    many = _NK_RE.match(key) or _STREAK_RE.match(key)
    if not many:
        return 0.0
    # More than ten in one go only happens in respawn modes, where it says less than an ace does.
    return min(float(many.group(1)), 5.7) if int(many.group(1)) <= 10 else 2.4


def marks(clip: Clip) -> list[tuple[float, str]]:
    """The plays inside the clip: how many seconds into it, and what happened there."""
    try:
        found = [(float(at), str(label)) for at, label in json.loads(str(clip.get("marks") or "[]"))]
    except (TypeError, ValueError):
        return []
    length = float(clip.get("duration_sec") or 0.0)
    return sorted((at, label) for at, label in found if 0.0 <= at and (not length or at <= length))


@dataclass(frozen=True)
class Moment:
    """A play inside a clip."""

    at: float  # seconds into the clip
    label: str
    count: int = 0  # the player's first, second, third … kill in this clip; 0 for anything but a kill

    @property
    def tier(self) -> str:
        return "gold" if self.count >= 5 else {4: "silver", 3: "bronze"}.get(self.count, "")

    @property
    def title(self) -> str:
        return event_title(self.label)


_SINGLE_KILLS = {"kill", "headshot", "knifekill", "zeuskill"}


def moments(clip: Clip) -> list[Moment]:
    """The plays inside the clip, with the kills counted. What happened at the same time is one moment."""
    together: list[tuple[float, str]] = []
    for at, label in marks(clip):
        if together and at - together[-1][0] < 0.25:  # a third kill is reported as "Kill" and as "TripleKill"
            if _EVENTS.get(_key(label), ("", 0.0))[1] > _EVENTS.get(_key(together[-1][1]), ("", 0.0))[1]:
                together[-1] = (together[-1][0], label)
        else:
            together.append((at, label))
    found, count = [], 0
    for at, label in together:
        key = _key(label)
        is_kill = key in _SINGLE_KILLS or key in _KILLS
        if is_kill:  # some games only report the third kill, and not the two before it
            count = max(count + 1, _KILLS.get(key, 0))
        found.append(Moment(at, label, count if is_kill else 0))
    return found


def event_title(trigger: str) -> str:
    """"TripleKill" -> "Triple kill"."""
    key = _key(trigger)
    if key in _EVENTS:
        return _EVENTS[key][0]
    many = _NK_RE.match(key)
    if many:
        return f"{int(many.group(1))} kills"
    streak = _STREAK_RE.match(key)
    if streak:
        return f"{int(streak.group(1))} kill streak"
    if key in {"manual", ""}:
        return "Saved clip"
    if key == "recording":
        return "Recording"
    return _humanize(trigger) or "Highlight"


def custom_name(clip: Clip) -> str:
    """The name the player gave the file, or '' while it still has its automatic name."""
    stem = Path(str(clip.get("filename") or "")).stem
    trigger = str(clip.get("trigger_type") or "")
    if not stem or _AUTO_STEM_RE.search(stem) or (trigger and trigger in stem):
        return ""
    return " ".join(stem.replace("_", " ").split())


def game_of(clip: Clip) -> str:
    return canonical_game(str(clip.get("game") or "")) or "Desktop"


def title_of(clip: Clip, *, game_known: bool = False) -> str:
    """The headline: the player's own name for it, the play, or the game for a clip saved by hand.

    Inside a list that is already about one game (`game_known`), a manual clip is just a "Saved clip".
    """
    named = custom_name(clip)
    if named:
        return named
    if is_manual(clip) and not game_known and _key(base_trigger(clip)) != "recording":
        return game_of(clip)
    return event_title(base_trigger(clip))


def summary_of(clip: Clip) -> str:
    """One plain sentence about how the clip came to be."""
    edited = edit_label(clip)
    if edited:
        return f"{edited} from the original clip."
    count = kills(clip)
    if count:
        return f"{_NUMBER_WORDS.get(count, str(count))} kills, clipped automatically."
    if _key(base_trigger(clip)) == "recording":
        return "A full recording you started yourself."
    if is_manual(clip):
        return "Saved by you."
    return "Clipped automatically."


def key_moment(clip: Clip) -> float:
    """Where the action is, in seconds. Automatic clips end a few seconds after the last kill."""
    duration = float(clip.get("duration_sec") or 0.0)
    if duration <= 0:
        return 0.0
    if rank(clip) > 0:
        return max(0.0, duration - 4.5)
    return duration * 0.5


# ------------------------------------------------------------------ dates


def clock(moment: dt.datetime) -> str:
    if use_24_hour_clock:
        return f"{moment.hour}:{moment.minute:02d}"
    return f"{moment.hour % 12 or 12}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}"


def clock_of(clip: Clip) -> str:
    created = float(clip.get("created_at") or 0.0)
    return clock(dt.datetime.fromtimestamp(created)) if created > 0 else ""


def day_label(moment: dt.datetime, now: dt.datetime | None = None) -> str:
    """"Today", "Yesterday", "Wednesday", "December 20" or "December 20, 2025"."""
    now = now or dt.datetime.now()
    days = (now.date() - moment.date()).days
    if days == 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    if 1 < days < 7:
        return moment.strftime("%A")
    label = f"{moment.strftime('%B')} {moment.day}"
    return label if moment.year == now.year else f"{label}, {moment.year}"


def when(clip: Clip, now: dt.datetime | None = None) -> str:
    """"yesterday at 9:11 PM"."""
    created = float(clip.get("created_at") or 0.0)
    if created <= 0:
        return ""
    moment = dt.datetime.fromtimestamp(created)
    day = day_label(moment, now)
    if day in {"Today", "Yesterday"}:
        day = day.lower()
    return f"{day} at {clock(moment)}"


def sentence(clip: Clip, now: dt.datetime | None = None) -> str:
    """The line under a title: where it happened, when, and how it was saved."""
    moment = when(clip, now)
    if title_of(clip) == game_of(clip) and is_manual(clip) and not edit_label(clip):
        return f"Saved by you {moment}." if moment else "Saved by you."
    place = f"{game_of(clip)}, {moment}." if moment else f"{game_of(clip)}."
    return f"{place} {summary_of(clip)}"


def _part_of_day(moment: dt.datetime) -> str:
    if 5 <= moment.hour < 12:
        return "morning"
    if 12 <= moment.hour < 17:
        return "afternoon"
    return "evening" if 17 <= moment.hour < 22 else "night"


def group_label(moment: dt.datetime, now: dt.datetime | None = None) -> str:
    """The heading a clip is listed under: its day for the last week, its month before that."""
    now = now or dt.datetime.now()
    if (now.date() - moment.date()).days < 7:
        return day_label(moment, now)
    if (moment.year, moment.month) == (now.year, now.month):
        return f"Earlier in {moment.strftime('%B')}"
    return moment.strftime("%B") if moment.year == now.year else moment.strftime("%B %Y")


def grouped(clips: Iterable[Clip], now: dt.datetime | None = None) -> list[tuple[str, list[Clip]]]:
    """`clips` in their given order, split wherever the heading changes."""
    found: list[tuple[str, list[Clip]]] = []
    for clip in clips:
        created = float(clip.get("created_at") or 0.0)
        label = group_label(dt.datetime.fromtimestamp(created), now) if created > 0 else "Undated"
        if not found or found[-1][0] != label:
            found.append((label, []))
        found[-1][1].append(clip)
    return found


def when_short(clip: Clip, now: dt.datetime | None = None) -> str:
    """"Today, 12:48 PM", short enough for a card."""
    created = float(clip.get("created_at") or 0.0)
    if created <= 0:
        return ""
    now = now or dt.datetime.now()
    moment = dt.datetime.fromtimestamp(created)
    days = (now.date() - moment.date()).days
    if days in (0, 1) or 1 < days < 7:
        day = day_label(moment, now)
    else:
        day = f"{moment.strftime('%b')} {moment.day}" + ("" if moment.year == now.year else f", {moment.year}")
    return f"{day}, {clock(moment)}"


def quality(clip: Clip) -> str:
    """"1080p 60"."""
    height = int(clip.get("height") or 0)
    width = int(clip.get("width") or 0)
    if not height or not width:
        return ""
    lines = min(width, height)
    name = {2160: "4K", 4320: "8K"}.get(lines, f"{lines}p")
    fps = float(clip.get("fps") or 0.0)
    return f"{name} {round(fps)}" if fps else name


# ------------------------------------------------------------------ sessions


@dataclass
class Session:
    """One sitting: clips of a game with no gap longer than SESSION_GAP_SECONDS between them."""

    clips: list[Clip] = field(default_factory=list)  # oldest first

    @property
    def start(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(float(self.clips[0].get("created_at") or 0.0))

    @property
    def end(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(float(self.clips[-1].get("created_at") or 0.0))

    def label(self, now: dt.datetime | None = None) -> str:
        return f"{day_label(self.start, now)}, {clock(self.start)}"

    def title(self, now: dt.datetime | None = None) -> str:
        """"Yesterday evening in Counter-Strike 2"."""
        now = now or dt.datetime.now()
        # Playing past midnight still belongs to the evening before.
        evening = self.start - dt.timedelta(hours=5)
        day = day_label(evening, now)
        if day == "Today":
            day = "Earlier today"
        elif evening.date() == (now - dt.timedelta(hours=5)).date() and not 5 <= self.start.hour < 17:
            day = "Tonight"  # it is past midnight, and this is still the same night
        elif (now.date() - evening.date()).days < 7:
            day = f"{day} {_part_of_day(self.start)}".replace("Yesterday night", "Last night")
        return f"{day} in {game_of(self.clips[0])}"

    def best(self) -> Clip:
        """The most impressive play, or the newest clip when nothing stands out."""
        return max(self.clips, key=lambda c: (rank(c), float(c.get("created_at") or 0.0)))

    def __contains__(self, clip_id: object) -> bool:
        return any(int(clip["id"]) == clip_id for clip in self.clips)


def sessions(clips: Iterable[Clip], gap: float = SESSION_GAP_SECONDS) -> list[Session]:
    """Split clips into sittings, newest session first."""
    found: list[Session] = []
    previous: float | None = None
    for clip in sorted(clips, key=lambda c: float(c.get("created_at") or 0.0)):
        created = float(clip.get("created_at") or 0.0)
        if previous is None or created - previous > gap:
            found.append(Session())
        found[-1].clips.append(clip)
        previous = created
    return found[::-1]


# ------------------------------------------------------------------ the whole library


@dataclass
class Shelf:
    """One horizontal row on the home page."""

    key: str  # stable identity: "session:<game>:<start>", "favorites", "best" or "edits"
    title: str
    clips: list[Clip]


SORTS: dict[str, str] = {
    "newest": "Newest first",
    "oldest": "Oldest first",
    "best": "Best plays first",
    "longest": "Longest first",
    "largest": "Largest files first",
}


def _haystack(clip: Clip) -> str:
    parts = [
        title_of(clip), event_title(base_trigger(clip)), game_of(clip), edit_label(clip), when(clip),
        str(clip.get("game") or ""), str(clip.get("trigger_type") or ""), str(clip.get("tags") or ""),
        str(clip.get("notes") or ""), str(clip.get("filename") or ""),
    ]  # fmt: skip
    return " ".join(parts).lower()


_DURATION = re.compile(r"(>=|<=|>|<)(\d+(?:\.\d+)?)([sm]?)")
_COMPARE = {">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le}
_VIEWS = {"is:auto": "auto", "highlights": "auto", "is:manual": "manual", "is:edited": "edits"}


def _in_view(clip: Clip, view: str) -> bool:
    if view == "favorites":
        return bool(clip.get("favorite"))
    if view == "edits":
        return bool(edit_label(clip))
    if view in ("auto", "manual"):
        return not edit_label(clip) and is_manual(clip) == (view == "manual")
    return True


def _matches(clip: Clip, word: str, haystack: str) -> bool:
    if match := _DURATION.fullmatch(word):
        comparison, amount, unit = match.groups()
        seconds = float(amount) * (60 if unit == "m" else 1)
        return _COMPARE[comparison](float(clip.get("duration_sec") or 0), seconds)
    # Bare words can still be part of a game, title or tag.
    if ":" not in word and word in haystack:
        return True
    if word in ("is:fav", "fav", "favorites", "starred"):
        return bool(clip.get("favorite"))
    if word in ("is:new", "unwatched"):
        return not float(clip.get("viewed_at") or 0)
    if word == "has:medal":
        return bool(medal(clip))
    tier = word.removeprefix("medal:")
    if tier in ("gold", "silver", "bronze"):
        return medal(clip) == tier
    if word in _VIEWS:
        return _in_view(clip, _VIEWS[word])
    if word in ("4k", "1440p", "1080p", "720p"):
        height = int(clip.get("height") or 0)
        lines = min(height, int(clip.get("width") or height))
        return {"4k": lines >= 2160, "1440p": lines >= 1440,
                "1080p": 1080 <= lines < 1440, "720p": 720 <= lines < 1080}[word]
    return word in haystack


class Library:
    """Every clip, newest first, with the views the interface needs."""

    def __init__(self, clips: Iterable[Clip]) -> None:
        self.clips: list[Clip] = sorted(clips, key=lambda c: float(c.get("created_at") or 0.0), reverse=True)

    def __len__(self) -> int:
        return len(self.clips)

    def games(self) -> list[tuple[str, int]]:
        """(game, clip count), most clips first."""
        counts: dict[str, int] = {}
        for clip in self.clips:
            counts[game_of(clip)] = counts.get(game_of(clip), 0) + 1
        return sorted(counts.items(), key=lambda item: (-item[1], item[0].lower()))

    def of_game(self, game: str) -> list[Clip]:
        return [clip for clip in self.clips if game_of(clip) == game]

    def sessions_of(self, game: str) -> list[Session]:
        return sessions(self.of_game(game))

    def favorites(self) -> list[Clip]:
        return [clip for clip in self.clips if clip.get("favorite")]

    def best(self, count: int = 24) -> list[Clip]:
        """The most impressive plays, newest first among equals."""
        ranked = [clip for clip in self.clips if rank(clip) >= 2.0]
        return sorted(ranked, key=lambda c: (-rank(c), -float(c.get("created_at") or 0.0)))[:count]

    def session_of(self, clip: Clip) -> Session:
        """The sitting `clip` was recorded in. An edited copy belongs with the clips around it."""
        for sitting in self.sessions_of(game_of(clip)):
            if int(clip["id"]) in sitting:
                return sitting
        return Session([clip])

    def latest(self) -> Session | None:
        """The last time you played: the sitting that holds the newest recording."""
        originals = [clip for clip in self.clips if not edit_label(clip)]
        newest = next(iter(originals or self.clips), None)
        if newest is None:
            return None
        pool = Library(originals) if originals else self
        return pool.session_of(newest)

    def shelves(self, most_sessions: int = 3) -> list[Shelf]:
        """What the home page shows below the last session."""
        rows: list[Shelf] = []
        latest = self.latest()
        originals = Library(clip for clip in self.clips if not edit_label(clip))
        sittings = [sitting for game, _count in originals.games() for sitting in originals.sessions_of(game)]
        sittings.sort(key=lambda sitting: sitting.start, reverse=True)
        for sitting in sittings:
            if len(rows) == most_sessions:
                break
            if len(sitting.clips) >= 3 and (latest is None or sitting.start != latest.start):
                key = f"session:{game_of(sitting.clips[0])}:{sitting.start.timestamp():.0f}"
                rows.append(Shelf(key, sitting.title(), sitting.clips[::-1]))
        best = Library(clip for clip in self.clips if not clip.get("favorite")).best()  # those have a shelf of their own
        if len(best) >= 3:
            rows.insert(min(1, len(rows)), Shelf("best", "Best plays", best))
        kept = self.favorites()
        if kept:
            rows.insert(0, Shelf("favorites", "Favorites", kept[:40]))
        edits = [clip for clip in self.clips if edit_label(clip)]
        if edits:
            rows.append(Shelf("edits", "Edits", edits[:40]))
        return rows

    def browse(
        self, *, query: str = "", game: str = "", view: str = "all", sort: str = "newest"
    ) -> list[Clip]:
        """The clip grid: `view` is all | auto | manual | edits | favorites."""
        words = query.lower().split()
        found = []
        for clip in self.clips:
            if game and game_of(clip) != game:
                continue
            if not _in_view(clip, view):
                continue
            if words:
                haystack = _haystack(clip)
                if not all(_matches(clip, word, haystack) for word in words):
                    continue
            found.append(clip)
        if sort == "oldest":
            found.reverse()
        elif sort == "best":
            found.sort(key=lambda c: -rank(c))
        elif sort == "longest":
            found.sort(key=lambda c: -float(c.get("duration_sec") or 0.0))
        elif sort == "largest":
            found.sort(key=lambda c: -int(c.get("size_bytes") or 0))
        return found
