import hashlib
import os
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from icalendar import Calendar, Event
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

GROUP_ID = os.getenv("SUT_GROUP_ID", "56641")
GROUP_NAME = os.getenv("SUT_GROUP_NAME", "ИТПИ-2514")
WEEKS_BACK = int(os.getenv("SUT_WEEKS_BACK", "1"))
WEEKS_AHEAD = int(os.getenv("SUT_WEEKS_AHEAD", "14"))
OUTPUT_FILE = os.getenv("SUT_OUTPUT_FILE", "schedule.ics")

BASE_URL = "https://www.sut.ru/studentu/raspisanie"
LESSONS_URL = f"{BASE_URL}/raspisanie-zanyatiy-studentov-ochnoy-i-vecherney-form-obucheniya"
ZACHET_URL = f"{BASE_URL}/raspisanie-zachetov-studentov-ochnoy-i-vecherney-form-obucheniya"
EXAM_URL = f"{BASE_URL}/raspisanie-ekzamenacionnoy-sessii"

TZ = ZoneInfo("Europe/Moscow")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.sut.ru/",
}

TYPE_TAGS = {
    "лекция": "ЛЕКЦИЯ",
    "практические занятия": "ПРАКТИКА",
    "практика": "ПРАКТИКА",
    "лабораторная работа": "ЛАБ",
    "зачет": "ЗАЧЁТ",
    "зачёт": "ЗАЧЁТ",
    "диф. зачет": "ДИФ. ЗАЧЁТ",
    "диф. зачёт": "ДИФ. ЗАЧЁТ",
    "дифференцированный зачет": "ДИФ. ЗАЧЁТ",
    "дифференцированный зачёт": "ДИФ. ЗАЧЁТ",
    "экзамен": "ЭКЗАМЕН",
    "консультация": "КОНСУЛЬТАЦИЯ",
}

CATEGORY_LABELS = {
    "lesson": "Занятие",
    "zachet": "Зачёт",
    "exam": "Экзамен",
}


@dataclass(frozen=True)
class ScheduleItem:
    source: str  # "lesson" | "zachet" | "exam"
    event_date: date
    start_time: time
    end_time: time
    subject: str
    lesson_type: str
    teacher: str
    teacher_full: str
    location: str
    pair_num: str

    @property
    def dtstart(self) -> datetime:
        return datetime.combine(self.event_date, self.start_time, tzinfo=TZ)

    @property
    def dtend(self) -> datetime:
        return datetime.combine(self.event_date, self.end_time, tzinfo=TZ)

    @property
    def summary(self) -> str:
        raw_type = self.lesson_type.strip()
        if not raw_type:
            return self.subject
        tag = TYPE_TAGS.get(raw_type.lower(), raw_type.upper())
        return f"[{tag}] {self.subject}"

    @property
    def description(self) -> str:
        parts = []
        if self.lesson_type:
            parts.append(f"Тип: {self.lesson_type}")
        if self.pair_num:
            parts.append(f"Пара: {self.pair_num}")
        teacher_display = self.teacher_full or self.teacher
        if teacher_display:
            parts.append(f"Преподаватель: {teacher_display}")
        if self.location:
            parts.append(f"Аудитория: {self.location}")
        return "\n".join(parts)

    @property
    def uid(self) -> str:
        raw = (
            f"{self.source}|{self.event_date.isoformat()}|"
            f"{self.start_time.strftime('%H:%M')}|{self.end_time.strftime('%H:%M')}|"
            f"{self.subject}|{self.lesson_type}|{self.teacher}|{self.location}"
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest() + "@sut-schedule"


def create_session() -> requests.Session:
    """Создает HTTP-сессию с автоматическими повторными попытками."""
    session = requests.Session()
    retries = Retry(
        total=5,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retries)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def fetch_soup(session: requests.Session, url: str) -> BeautifulSoup | None:
    """Загружает HTML-страницу и возвращает объект BeautifulSoup."""
    try:
        response = session.get(url, headers=HEADERS, timeout=(10, 30))
    except Exception as exc:
        print(f"Ошибка сети при запросе {url}: {exc}")
        return None

    if response.status_code != 200:
        print(f"Ошибка загрузки {url}: HTTP {response.status_code}")
        return None

    response.encoding = response.apparent_encoding or "utf-8"
    return BeautifulSoup(response.text, "html.parser")


def clean_text(text: str) -> str:
    return " ".join(text.split()).strip()


def clean_location(raw: str) -> str:
    text = clean_text(raw)
    text = re.sub(r"^ауд\.?\s*:?\s*", "", text, flags=re.IGNORECASE).strip()
    if not text:
        return ""

    parts = [p.strip() for p in text.split(";") if p.strip()]
    room = parts[0]
    if len(parts) >= 2:
        building = parts[1]
        corpus_match = re.search(
            r"(?:Б\s*22\s*/\s*(\d+)|к\.?\s*(\d+))",
            building,
            flags=re.IGNORECASE,
        )
        if corpus_match:
            corpus = corpus_match.group(1) or corpus_match.group(2)
            if not room.endswith(f"/{corpus}"):
                return f"{room}/{corpus}"
    return room


def clean_teacher_full(raw: str) -> str:
    text = clean_text(raw)
    return text.strip(" ;,")


def parse_time_pair(text: str, default_minutes: int = 95) -> tuple[time, time] | None:
    """Извлекает время начала и окончания (поддерживает 09:00-10:35, 09.00-10.35 и одиночное время)."""
    range_match = re.search(
        r"(\d{1,2})[:.](\d{2})\s*[-–—\s]\s*(\d{1,2})[:.](\d{2})",
        text,
    )
    if range_match:
        sh, sm, eh, em = map(int, range_match.groups())
        return time(sh, sm), time(eh, em)

    single_match = re.search(r"(\d{1,2})[:.](\d{2})", text)
    if single_match:
        sh, sm = map(int, single_match.groups())
        start_dt = datetime(2000, 1, 1, sh, sm)
        end_dt = start_dt + timedelta(minutes=default_minutes)
        return start_dt.time(), end_dt.time()

    return None


def detect_current_monday(soup: BeautifulSoup) -> date:
    """Определяет дату понедельника текущей недели по навигации или системной дате."""
    for link in soup.find_all("a", href=True):
        href = link["href"]
        text = clean_text(link.get_text())
        match = re.search(r"date=(\d{4}-\d{2}-\d{2})", href)
        if not match:
            continue
        link_date = date.fromisoformat(match.group(1))
        if "Предыдущая" in text:
            return link_date + timedelta(days=7)
        if "Следующая" in text:
            return link_date - timedelta(days=7)

    today = datetime.now(TZ).date()
    return today - timedelta(days=today.weekday())


def parse_lessons_week(soup: BeautifulSoup, week_monday: date) -> list[ScheduleItem]:
    """Парсит сетку занятий одной недели со страницы raspisanie-zanyatiy."""
    header = soup.find("div", class_="vt244a")
    body = soup.find("div", class_="vt244b")
    if not header or not body:
        return []

    day_dates: dict[str, date] = {}
    for cell in header.find_all("div", class_="vt237"):
        day_idx = cell.get("data-i")
        if not day_idx or not str(day_idx).isdigit():
            continue
        idx_num = int(day_idx)
        expected_date = week_monday + timedelta(days=idx_num - 1)
        dm_match = re.search(r"(\d{2})\.(\d{2})", cell.get_text(" ", strip=True))
        if dm_match:
            d, m = map(int, dm_match.groups())
            if expected_date.day == d and expected_date.month == m:
                day_dates[str(day_idx)] = expected_date
            else:
                year = week_monday.year
                if week_monday.month == 12 and m == 1:
                    year += 1
                elif week_monday.month == 1 and m == 12:
                    year -= 1
                try:
                    day_dates[str(day_idx)] = date(year, m, d)
                except ValueError:
                    day_dates[str(day_idx)] = expected_date
        else:
            day_dates[str(day_idx)] = expected_date

    items: list[ScheduleItem] = []
    for row in body.find_all("div", class_="vt244", recursive=False):
        time_col = row.find("div", class_="vt239", recursive=False)
        if not time_col or "rasp-day" in (time_col.get("class") or []):
            continue

        pair_el = time_col.find("div", class_="vt283")
        pair_num = clean_text(pair_el.get_text()) if pair_el else ""
        if pair_el:
            pair_el.extract()

        parsed_time = parse_time_pair(time_col.get_text(" ", strip=True))
        if not parsed_time:
            continue
        start_t, end_t = parsed_time

        for day_cell in row.find_all("div", class_="rasp-day", recursive=False):
            classes = day_cell.get("class") or []
            day_idx = None
            for cls in classes:
                m_day = re.fullmatch(r"rasp-day(\d+)", cls)
                if m_day:
                    day_idx = m_day.group(1)
                    break
            if not day_idx or day_idx not in day_dates:
                continue

            event_date = day_dates[day_idx]
            for card in day_cell.find_all("div", class_="vt258"):
                subj_el = card.find("div", class_="vt240")
                teacher_el = card.find("div", class_="vt241")
                loc_el = card.find("div", class_="vt242")
                type_el = card.find("div", class_="vt243")

                subject = clean_text(subj_el.get_text()) if subj_el else ""
                if not subject:
                    continue

                teacher = clean_text(teacher_el.get_text()) if teacher_el else ""
                teacher_span = teacher_el.find("span", class_="teacher") if teacher_el else None
                teacher_full = (
                    clean_teacher_full(teacher_span.get("title", ""))
                    if teacher_span and teacher_span.get("title")
                    else ""
                )
                location = clean_location(loc_el.get_text()) if loc_el else ""
                lesson_type = clean_text(type_el.get_text()) if type_el else ""

                items.append(
                    ScheduleItem(
                        source="lesson",
                        event_date=event_date,
                        start_time=start_t,
                        end_time=end_t,
                        subject=subject,
                        lesson_type=lesson_type,
                        teacher=teacher,
                        teacher_full=teacher_full,
                        location=location,
                        pair_num=pair_num,
                    )
                )

    return items


def parse_all_lessons(session: requests.Session) -> list[ScheduleItem]:
    """Собирает расписание пар на диапазон недель вокруг текущей даты."""
    base_url = f"{LESSONS_URL}?group={GROUP_ID}"
    initial_soup = fetch_soup(session, base_url)
    if not initial_soup:
        return []

    current_monday = detect_current_monday(initial_soup)
    all_items: list[ScheduleItem] = []

    for offset in range(-WEEKS_BACK, WEEKS_AHEAD + 1):
        week_monday = current_monday + timedelta(days=7 * offset)
        if offset == 0 and week_monday == current_monday:
            soup = initial_soup
        else:
            url = f"{LESSONS_URL}?group={GROUP_ID}&date={week_monday.isoformat()}"
            soup = fetch_soup(session, url)
            if not soup:
                continue

        week_items = parse_lessons_week(soup, week_monday)
        all_items.extend(week_items)

    return all_items


def parse_session_table(
    session: requests.Session,
    url: str,
    source: str,
    default_type: str,
) -> list[ScheduleItem]:
    """Парсит таблицу зачётов или экзаменов (table.vt-table)."""
    soup = fetch_soup(session, url)
    if not soup:
        return []

    table = soup.find("table", class_="vt-table")
    if not table:
        return []

    rows = table.find_all("tr")
    if len(rows) < 2:
        return []

    header_cells = rows[0].find_all(["th", "td"])
    col_map: dict[str, int] = {}
    for idx, th in enumerate(header_cells):
        h_text = clean_text(th.get_text()).lower()
        if "дата" in h_text:
            col_map["date"] = idx
        elif "время" in h_text or "пара" in h_text:
            col_map["time"] = idx
        elif "тип" in h_text:
            col_map["type"] = idx
        elif "дисциплин" in h_text or "предмет" in h_text:
            col_map["subject"] = idx
        elif "преподавател" in h_text:
            col_map["teacher"] = idx
        elif "аудитор" in h_text or "место" in h_text:
            col_map["location"] = idx

    idx_date = col_map.get("date", 0)
    idx_time = col_map.get("time", 1)
    idx_type = col_map.get("type", 2)
    idx_subject = col_map.get("subject", 3)
    idx_teacher = col_map.get("teacher", 4)
    idx_location = col_map.get("location", 5)

    items: list[ScheduleItem] = []
    for row in rows[1:]:
        cells = row.find_all("td")
        if len(cells) < 4:
            continue

        def get_cell(i: int) -> str:
            return clean_text(cells[i].get_text(" ", strip=True)) if i < len(cells) else ""

        date_text = get_cell(idx_date)
        d_match = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", date_text)
        if not d_match:
            continue
        d, m, y = map(int, d_match.groups())
        try:
            event_date = date(y, m, d)
        except ValueError:
            continue

        time_text = get_cell(idx_time)
        lesson_type = get_cell(idx_type) or default_type
        default_dur = 180 if "экзамен" in lesson_type.lower() else 95
        parsed_time = parse_time_pair(time_text, default_minutes=default_dur)
        if not parsed_time:
            continue
        start_t, end_t = parsed_time

        pair_match = re.match(r"^\s*([A-Za-zА-Яа-я0-9]+)\s*\(", time_text)
        pair_num = pair_match.group(1) if pair_match else ""

        subject = get_cell(idx_subject)
        if not subject:
            continue

        teacher = get_cell(idx_teacher)
        location = clean_location(get_cell(idx_location))

        items.append(
            ScheduleItem(
                source=source,
                event_date=event_date,
                start_time=start_t,
                end_time=end_t,
                subject=subject,
                lesson_type=lesson_type,
                teacher=teacher,
                teacher_full="",
                location=location,
                pair_num=pair_num,
            )
        )

    return items


def build_signature(items: list[ScheduleItem]) -> list[tuple]:
    return [
        (
            item.uid,
            item.summary,
            item.dtstart.isoformat(),
            item.dtend.isoformat(),
            item.location,
            item.description,
        )
        for item in items
    ]


def existing_signature(path: str) -> list[tuple] | None:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as f:
            cal = Calendar.from_ical(f.read())
    except Exception:
        return None

    sig = []
    for comp in cal.walk("VEVENT"):
        uid = str(comp.get("uid", ""))
        summary = str(comp.get("summary", ""))
        dtstart = comp.decoded("dtstart")
        dtend = comp.decoded("dtend")
        if isinstance(dtstart, datetime) and dtstart.tzinfo is None:
            dtstart = dtstart.replace(tzinfo=TZ)
        if isinstance(dtend, datetime) and dtend.tzinfo is None:
            dtend = dtend.replace(tzinfo=TZ)
        location = str(comp.get("location", ""))
        description = str(comp.get("description", ""))
        sig.append(
            (
                uid,
                summary,
                dtstart.astimezone(TZ).isoformat() if isinstance(dtstart, datetime) else str(dtstart),
                dtend.astimezone(TZ).isoformat() if isinstance(dtend, datetime) else str(dtend),
                location,
                description,
            )
        )
    sig.sort()
    return sig


def write_calendar(items: list[ScheduleItem], output_path: str) -> bool:
    """Генерирует .ics файл, если события изменились. Возвращает True при записи файла."""
    sorted_items = sorted(items, key=lambda x: (x.dtstart, x.dtend, x.summary, x.uid))
    new_sig = sorted(build_signature(sorted_items))
    old_sig = existing_signature(output_path)

    if old_sig == new_sig:
        print("Изменений в расписании нет, файл schedule.ics не требует перезаписи.")
        return False

    cal = Calendar()
    cal.add("prodid", "-//SPbSUT Schedule Parser//ru")
    cal.add("version", "2.0")
    cal.add("x-wr-calname", f"Расписание {GROUP_NAME} (СПбГУТ)")
    cal.add("x-wr-timezone", "Europe/Moscow")
    cal.add("refresh-interval", timedelta(hours=1))
    cal.add("x-published-ttl", timedelta(hours=1))

    now_utc = datetime.now(timezone.utc)
    for item in sorted_items:
        event = Event()
        event.add("uid", item.uid)
        event.add("dtstamp", now_utc)
        event.add("dtstart", item.dtstart)
        event.add("dtend", item.dtend)
        event.add("summary", item.summary)
        if item.description:
            event.add("description", item.description)
        if item.location:
            event.add("location", item.location)
        cat = CATEGORY_LABELS.get(item.source)
        if cat:
            event.add("categories", [cat])
        cal.add_component(event)

    with open(output_path, "wb") as f:
        f.write(cal.to_ical())

    return True


def main() -> None:
    session = create_session()

    lessons = parse_all_lessons(session)
    zachets = parse_session_table(
        session,
        f"{ZACHET_URL}?group={GROUP_ID}",
        source="zachet",
        default_type="Зачёт",
    )
    exams = parse_session_table(
        session,
        f"{EXAM_URL}?group={GROUP_ID}",
        source="exam",
        default_type="Экзамен",
    )

    # Удаляем точные дубликаты по UID
    unique: dict[str, ScheduleItem] = {}
    for item in lessons + zachets + exams:
        unique[item.uid] = item

    all_items = list(unique.values())
    print(
        f"Найдено событий для {GROUP_NAME} (group={GROUP_ID}): "
        f"пары={len(lessons)}, зачёты={len(zachets)}, экзамены={len(exams)}, "
        f"итого уникальных={len(all_items)}"
    )

    if not all_items:
        print("Ошибка: события не найдены (возможно, сайт sut.ru заблокировал запрос), schedule.ics сохранён без изменений.")
        sys.exit(1)

    written = write_calendar(all_items, OUTPUT_FILE)
    if written:
        print(f"Файл {OUTPUT_FILE} успешно обновлён ({len(all_items)} событий).")


if __name__ == "__main__":
    main()
