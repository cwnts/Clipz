"""War Thunder shows its battle log to browsers on the same computer, at http://127.0.0.1:8111.

A line of it reads "[CLAN] Name (Vehicle) shot down [CLAN] Name (Vehicle)", in the language of the game.
"""

from __future__ import annotations

import re
import time
from typing import Any

from .base import Source, Streak
from .local_api import LocalApi

_PORT = 8111

# How the game puts it, in all of its languages: what somebody did to somebody else …
_KILLED = (
    "shot down", "abattu", "ha abbattuto", "abgeschossen", "ha derribado a", "сбил", "zestrzelił", "sestřelil",
    "düşürdü:", "击落了", "撃墜されました", "abateu", "збив", "oborio", "lelőtte:", "격추 ↓", "збіў", "l-a doborât pe",
    "擊落了", "bắn hạ",
    "destroyed", "détruit", "ha distrutto", "zerstört", "ha destruido a", "уничтожил", "zniszczył", "zničil", "imha etti:",
    "击毁了", "によって撃破されました", "destruiu", "знищив", "uništio", "megsemmisítette:", "격파 ↓", "знішчыў", "l-a distrus pe",
    "擊毀了", "đã phá huỷ",
)  # fmt: skip
# … and what happened to somebody without another player.
_LOST = (
    "has crashed.", "s'est écrasé.", "si è schiantato.", "ist abgestürzt.", "se ha estrellado.", "разбился", "rozbił się",
    "havaroval", "yere çakıldı.", "已坠毁。", "は墜落しました", "sofreu um acidente.", "розбився.", "se srušio.",
    "összetörte a gépét.", "이(가) 추락했습니다", "разбіўся", "s-a prăbușit.", "已墜毀", "bị rơi.",
    "has been wrecked", "a été détruit", "è stato distrutto", "wurde zerstört", "ha sido destruido", "выведен из строя",
    "został rozbity", "byl zničen", "imha edildi", "已被摧毁", "離脱しました", "foi destruido", "виведений з ладу", "je uništen",
    "járműve totálkáros lett.", "이(가) 파괴되었습니다", "быў разбіты", "a fost distrusă", "已被摧毀", "đã bị hỏng",
    "shot down by air defense.", "abattu par la défense antiaérienne.", "abbatatuto dalla contraerea.",
    "abgeschossen durch luftverteidigung.", "derribado por la defensa antiaérea.", "сбит пво.",
    "zestrzelony przez obronę przeciwlotniczą.", "sestřelen protivzdušnou obranou.", "hava savunma tarafından düşürüldü",
    "被地面防空火力击落", "防空システムにより撃墜されました。", "abatido pela defesa aérea.", "збитий ппо.", "légvédelem által lelőve.",
    "대공포에 의해 격추당했습니다.", "збіты спа.", "被地面防空火力擊落", "đã bị bắn hạ bởi phòng không",
)  # fmt: skip
_KILL_RE = re.compile(r"\)\s*(?:" + "|".join(re.escape(each) for each in sorted(_KILLED, key=len, reverse=True)) + r")\s*", re.I)


class Listener(Source):
    _POLL = 0.5
    _SAME_LOSS = 15.0  # who is shot down also crashes a little later

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._api = LocalApi(int(self.profile.options.get("port", _PORT)))
        self._me = self.settings.player_name.casefold()
        self._streak = Streak()
        self._last, self._last_text = 0, ""  # the newest line we know
        self._lost_at = 0.0

    def listen(self) -> None:
        if not self._me:
            self.problem = f"Enter your {self.profile.name} name in Clipz, so that it knows which kills are yours."
            return
        while not self.stopping.wait(self._POLL):
            lines = self._new_lines()
            if lines is None:
                continue
            if self.heard_at:  # otherwise they are from before Clipz listened
                for line in lines:
                    self._hear(line)
            self.heard_at = time.time()
        self._api.close()

    def _lines_after(self, number: int) -> list[tuple[int, str]] | None:
        answer = self._api.ask(f"/hudmsg?lastEvt=0&lastDmg={max(0, number)}")
        damage = answer.get("damage") if isinstance(answer, dict) else None
        if not isinstance(damage, list):
            return None
        entries = [each for each in damage if isinstance(each, dict) and isinstance(each.get("id"), int)]
        return [(each["id"], _plain(str(each.get("msg") or ""))) for each in entries]

    def _new_lines(self) -> list[str] | None:
        """What was added since the last look. Every battle counts its lines from 1 again."""
        entries = self._lines_after(self._last - 1)  # with the last one we know, to see that it is still there
        if entries is not None and self._last and (self._last, self._last_text) not in entries:
            self._last = 0
            entries = self._lines_after(0)
        if entries is None:
            return None
        new = [entry for entry in entries if entry[0] > self._last]
        if new:
            self._last, self._last_text = new[-1]
        return [text for _number, text in new]

    def _hear(self, line: str) -> None:
        now = time.time()
        if line.casefold().endswith(_LOST):
            if self._is_me(line):
                self._die(now)
            return
        found = _KILL_RE.search(line)
        if found is None:
            return
        if self._is_me(line[: found.start()]):
            self.play("kill", at=now)
            streak = self._streak.add(now)
            if streak != "kill":
                self.play(streak, at=now)
        elif self._is_me(line[found.end() :]):
            self._die(now)

    def _is_me(self, words: str) -> bool:
        """Whether "[CLAN] Name (Vehicle)" is the player. Friends on a console have "@psn" or "@live" behind the name."""
        name = words.partition(" (")[0].partition("@")[0].casefold().strip()
        return name == self._me or name.endswith(" " + self._me)

    def _die(self, now: float) -> None:
        if now - self._lost_at > self._SAME_LOSS:
            self.play("death", at=now)
        self._lost_at = now


def _plain(text: str) -> str:
    """Without the invisible marks that tell the game where it may break a line."""
    return " ".join(text.replace("\u200b", "").replace("\\t", "").split())
