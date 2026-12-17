import html
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

import requests
from icalendar import Calendar

TZ = ZoneInfo("Europe/Moscow")
GROUP_NAME = os.getenv("SUT_GROUP_NAME", "ИТПИ-2514")
ICS_FILE = os.getenv("ICS_FILE", "schedule.ics")
TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.getenv("TG_CHAT_ID", "").strip()
FORCE_TEST = os.getenv("FORCE_TEST", "").strip() == "1"

WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


@dataclass(frozen=True)
class CalEvent:
    dtstart: datetime
    dtend: datetime
    summary: str
    location: str
    teacher: str

    @property
    def event_date(self) -> date:
        return self.dtstart.date()

    @property
    def time_range(self) -> str:
        return f"{self.dtstart.strftime('%H:%M')}–{self.dtend.strftime('%H:%M')}"

    @property
    def date_label(self) -> str:
        wd = WEEKDAYS[self.dtstart.weekday()]
        return f"{self.dtstart.strftime('%d.%m')} ({wd})"

    def format_line(self) -> str:
        parts = [f"{self.date_label} {self.time_range}", self.summary]
        if self.location:
            parts.append(f"ауд. {self.location}")
        return " · ".join(parts)


def extract_teacher(description: str) -> str:
    match = re.search(r"Преподаватель:\s*(.+)", description)
    return match.group(1).strip() if match else ""


def parse_ics_bytes(data: bytes, min_date: date) -> list[CalEvent]:
    if not data:
        return []
    cal = Calendar.from_ical(data)
    events: list[CalEvent] = []
    for comp in cal.walk("VEVENT"):
        dtstart = comp.decoded("dtstart")
        dtend = comp.decoded("dtend")
        if not isinstance(dtstart, datetime) or not isinstance(dtend, datetime):
            continue
        if dtstart.tzinfo is None:
            dtstart = dtstart.replace(tzinfo=TZ)
        else:
            dtstart = dtstart.astimezone(TZ)
        if dtend.tzinfo is None:
            dtend = dtend.replace(tzinfo=TZ)
        else:
            dtend = dtend.astimezone(TZ)

        if dtstart.date() < min_date:
            continue

        summary = str(comp.get("summary", "")).strip()
        location = str(comp.get("location", "")).strip()
        description = str(comp.get("description", "")).strip()
        teacher = extract_teacher(description)
        events.append(
            CalEvent(
                dtstart=dtstart,
                dtend=dtend,
                summary=summary,
                location=location,
                teacher=teacher,
            )
        )

    events.sort(key=lambda e: (e.dtstart, e.dtend, e.summary, e.location))
    return events


def read_previous_ics(path: str) -> bytes | None:
    try:
        res = subprocess.run(
            ["git", "show", f"HEAD~1:{path}"],
            capture_output=True,
            timeout=15,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout
    except Exception as exc:
        print(f"Не удалось прочитать прошлую версию {path} из git: {exc}")
    return None


def diff_events(
    old_events: list[CalEvent],
    new_events: list[CalEvent],
) -> tuple[list[CalEvent], list[tuple[CalEvent, CalEvent]], list[CalEvent]]:
    """Возвращает (added, changed_pairs, removed) для событий >= сегодня."""
    old_set = list(old_events)
    new_set = list(new_events)

    # 1. Убираем полностью совпавшие события
    remaining_old: list[CalEvent] = []
    for ev in old_set:
        if ev in new_set:
            new_set.remove(ev)
        else:
            remaining_old.append(ev)
    remaining_new = new_set

    changed: list[tuple[CalEvent, CalEvent]] = []

    def pair_by(key_fn) -> None:
        nonlocal remaining_old, remaining_new
        new_by_key: dict[tuple, list[CalEvent]] = {}
        for ev in remaining_new:
            new_by_key.setdefault(key_fn(ev), []).append(ev)

        still_old: list[CalEvent] = []
        for old_ev in remaining_old:
            k = key_fn(old_ev)
            bucket = new_by_key.get(k)
            if bucket:
                new_ev = bucket.pop(0)
                changed.append((old_ev, new_ev))
            else:
                still_old.append(old_ev)

        remaining_old = still_old
        remaining_new = [ev for bucket in new_by_key.values() for ev in bucket]

    # 2. Сопоставляем изменённые события по степени близости
    pair_by(lambda e: (e.event_date, e.dtstart, e.summary))
    pair_by(lambda e: (e.event_date, e.summary))
    pair_by(lambda e: (e.event_date, e.dtstart, e.dtend, e.location))

    remaining_new.sort(key=lambda e: (e.dtstart, e.summary))
    changed.sort(key=lambda p: (p[1].dtstart, p[1].summary))
    remaining_old.sort(key=lambda e: (e.dtstart, e.summary))
    return remaining_new, changed, remaining_old


def format_change(old_ev: CalEvent, new_ev: CalEvent) -> str:
    diffs: list[str] = []
    if old_ev.time_range != new_ev.time_range:
        diffs.append(f"время: {old_ev.time_range} → {new_ev.time_range}")
    if old_ev.location != new_ev.location:
        old_loc = old_ev.location or "—"
        new_loc = new_ev.location or "—"
        diffs.append(f"ауд.: {old_loc} → {new_loc}")
    if old_ev.summary != new_ev.summary:
        diffs.append(f"название: {old_ev.summary} → {new_ev.summary}")
    if old_ev.teacher != new_ev.teacher:
        old_t = old_ev.teacher or "—"
        new_t = new_ev.teacher or "—"
        diffs.append(f"преп.: {old_t} → {new_t}")

    base = f"{new_ev.date_label} {new_ev.time_range} · {new_ev.summary}"
    if diffs:
        return f"{base}\n   ({'; '.join(diffs)})"
    return base


def build_diff_message(
    added: list[CalEvent],
    changed: list[tuple[CalEvent, CalEvent]],
    removed: list[CalEvent],
) -> str:
    lines: list[str] = [f"📅 <b>Изменения в расписании {html.escape(GROUP_NAME)}</b>"]

    if added:
        lines.append("\n➕ <b>Добавлено:</b>")
        for ev in added:
            lines.append(f"• {html.escape(ev.format_line())}")

    if changed:
        lines.append("\n✏️ <b>Изменено:</b>")
        for old_ev, new_ev in changed:
            lines.append(f"• {html.escape(format_change(old_ev, new_ev))}")

    if removed:
        lines.append("\n❌ <b>Отменено / убрано:</b>")
        for ev in removed:
            lines.append(f"• {html.escape(ev.format_line())}")

    return "\n".join(lines)


def build_test_message(events: list[CalEvent]) -> str:
    lines = [
        f"✅ <b>Уведомления о расписании {html.escape(GROUP_NAME)} подключены!</b>",
        f"Актуальных событий в календаре (с сегодня): <b>{len(events)}</b>.",
    ]
    if events:
        lines.append("\nБлижайшее событие:")
        lines.append(f"• {html.escape(events[0].format_line())}")
    return "\n".join(lines)


def split_message(text: str, max_len: int = 3900) -> list[str]:
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines():
        add_len = len(line) + 1
        if current and current_len + add_len > max_len:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += add_len
    if current:
        chunks.append("\n".join(current))
    return chunks


def send_telegram(text: str) -> None:
    chat_ids = [c.strip() for c in TG_CHAT_ID.split(",") if c.strip()]
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    for chat_id in chat_ids:
        for chunk in split_message(text):
            resp = requests.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
            if resp.status_code != 200:
                raise RuntimeError(
                    f"Ошибка Telegram API для chat_id={chat_id}: HTTP {resp.status_code} {resp.text}"
                )


def main() -> None:
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("Секреты TG_BOT_TOKEN / TG_CHAT_ID не заданы — отправка уведомлений пропущена.")
        return

    if not os.path.exists(ICS_FILE):
        print(f"Файл {ICS_FILE} не найден.")
        return

    today = datetime.now(TZ).date()
    with open(ICS_FILE, "rb") as f:
        new_events = parse_ics_bytes(f.read(), min_date=today)

    if FORCE_TEST:
        msg = build_test_message(new_events)
        send_telegram(msg)
        print("Тестовое уведомление отправлено в Telegram.")
        return

    old_bytes = read_previous_ics(ICS_FILE)
    if old_bytes is None:
        print("Прошлая версия schedule.ics не найдена в git — уведомление не отправляется.")
        return

    old_events = parse_ics_bytes(old_bytes, min_date=today)
    added, changed, removed = diff_events(old_events, new_events)

    if not added and not changed and not removed:
        print("Нет изменений в актуальных и будущих событиях — уведомление не требуется.")
        return

    msg = build_diff_message(added, changed, removed)
    send_telegram(msg)
    print(
        f"Уведомление отправлено в Telegram: "
        f"+{len(added)} / ~{len(changed)} / -{len(removed)}"
    )


if __name__ == "__main__":
    main()
