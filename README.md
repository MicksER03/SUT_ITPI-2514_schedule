# Расписание СПбГУТ (ИТПИ-2514) в формате iCalendar (.ics)

Автоматический парсер расписания **СПбГУТ им. проф. М. А. Бонч-Бруевича** для группы **ИТПИ-2514** (`group=56641`). Объединяет события с трёх страниц портала [sut.ru](https://www.sut.ru) в один обновляемый файл `schedule.ics`:

- [Расписание занятий (пары)](https://www.sut.ru/studentu/raspisanie/raspisanie-zanyatiy-studentov-ochnoy-i-vecherney-form-obucheniya?group=56641) — собирается на 1 неделю назад и 14 недель вперёд
- [Расписание зачётов](https://www.sut.ru/studentu/raspisanie/raspisanie-zachetov-studentov-ochnoy-i-vecherney-form-obucheniya?group=56641)
- [Расписание экзаменационной сессии](https://www.sut.ru/studentu/raspisanie/raspisanie-ekzamenacionnoy-sessii?group=56641)

Календарь автоматически обновляется каждый час через GitHub Actions и публикуется через GitHub Pages.

## 📅 Ссылки для подписки

- **GitHub Pages (основная)**: `https://mickser03.github.io/SUT_ITPI-2514_schedule/schedule.ics`
- **Прямая ссылка для Apple Calendar**: `webcal://mickser03.github.io/SUT_ITPI-2514_schedule/schedule.ics`
- **Резервная ссылка (Raw GitHub)**: `https://raw.githubusercontent.com/MicksER03/SUT_ITPI-2514_schedule/main/schedule.ics`

> Веб-страница с кнопками подписки и предпросмотром ближайших событий: `https://mickser03.github.io/SUT_ITPI-2514_schedule/`

### Как добавить в календарь:
- **Google Calendar**: В веб-версии слева нажать `+` возле «Другие календари» → «Добавить по URL» → вставить ссылку.
- **Apple Календарь (iOS / macOS)**: Открыть `webcal://...` (или кнопку на странице) / «Файл» → «Новая подписка на календарь».
- **Яндекс Календарь**: Нажать на шестеренку в левой панели → «Добавить календарь по ссылке».

## ⚙️ Настройка GitHub Pages и Actions

1. Откройте **Settings** → **Pages** и выберите **Source**: `Deploy from a branch`, **Branch**: `main`, `/ (root)` → **Save**.
2. Вкладка **Actions** → **Update calendar** запускается каждый час автоматически (также можно нажать **Run workflow** вручную).

## 🛠 Локальный запуск

```bash
pip install -r requirements.txt
python main.py
```

При желании можно указать другую группу через переменные окружения:

```bash
SUT_GROUP_ID=56641 SUT_GROUP_NAME="ИТПИ-2514" python main.py
```
