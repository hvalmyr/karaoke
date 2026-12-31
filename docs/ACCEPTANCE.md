# Приёмка Real-Time Mic Karaoke

Дата: 2027-01-01. Спецификация: [SPEC.md](SPEC.md).

**Статус: код и тесты подготовлены; полная приёмка не завершена.**

Во время работы среда исполнения перешла из reconnecting в offline. После этого проект сохранялся через GitHub connector. Запуск Python, FastAPI и настоящего браузера не выполнялся. Отсутствие результата запуска не трактуется как успешная проверка.

## Фактически выполнено

| Проверка | Результат | Ограничение |
| --- | --- | --- |
| Чистая логика LRC и TrackClock | 33 проверки прошли в functions V8 | Без DOM, микрофона и Python |
| Независимые проверки контракта LRC/часов | 5 проверок прошли на полученных из GitHub исходниках | Перепроверка ключевых свойств, не отдельная браузерная приёмка |
| Логика приложения | Первичные 10 проверок и 11 дополнительных проверок переходов прошли в V8 | View, recorder, network и clock были подменены; количества не являются числом pytest/browser-тестов |
| Синтаксис JavaScript | Шесть модулей разобраны V8; обновлённый app.js проверен повторно | Разбор после удаления import/export не заменяет загрузку ES modules в браузере |
| DOM-контракт | Используемые view.js ID присутствуют в HTML и уникальны | Статическая проверка |
| Межмодульные интерфейсы | Прочитаны exports/imports, multipart, response model, lifespan и обработка ошибок | Статическая проверка, без исполнения |
| GitHub-артефакты | Деревья прочитаны обратно, пути и SHA подтверждены | Подтверждает сохранение файлов, а не их выполнение |

Точные 33 проверки LRC/часов сохранены в tests/core_checks.mjs. Их тело было выполнено в V8 с внедрёнными модулями. Обёртка node:fs и data-import в отключённой рабочей среде не запускалась.

## Что пока не проверено

| Проверка | Статус |
| --- | --- |
| Установка всех pinned-зависимостей в новом чистом окружении | Не выполнена |
| Запуск FastAPI и Python-тестов | Заблокирован недоступной средой |
| Загрузка приложения в Chromium через Playwright | Заблокирована недоступной средой |
| Визуальная проверка desktop/mobile | Не выполнена |
| Реальный MediaRecorder, запрос разрешения и кодеки | Не выполнено в браузере |
| Живой запрос к ACRCloud | Не выполнен; требуются ключи настроенного проекта |
| Живой запрос текста через LRCLIB | Не выполнялся |
| Акустическая точность и калибровка | Не измерялись |
| Safari/iOS, Firefox и Android | Не проверены |

Перед отключением среды были прочитаны установленные версии production-зависимостей и успешно установлены pytest/pytest-asyncio. Это не является проверкой приложения или чистой установки requirements.txt. Python среды был 3.12.16; исходники рассчитаны на Python 3.11+.

## Зафиксированные проверки чистой логики

### 11 LRC fixtures

- fractional_precision_and_stable_order
- repeated_time_tags_duplicate_times_and_gap
- global_positive_offset_at_end_is_applied_once
- negative_offset_delays_cues
- bom_crlf_metadata_and_unicode
- malformed_numeric_tags_are_ignored
- plain_text_is_not_given_fake_timings
- negative_effective_times_are_preserved
- last_valid_offset_wins
- enhanced_word_tags_degrade_to_line_cues
- untrusted_markup_remains_literal_text

### 8 проверок ввода

- empty_input
- LRC_input_type
- input_length_guard
- line_length_guard
- event_count_guard
- offset_limit_guard
- minute_limit_guard
- exact_event_count_limit

### 6 проверок поиска строки

- active_before_first
- active_on_boundary
- active_gap_marker
- active_after_last
- active_empty_and_invalid
- binary_search_matches_linear

### 8 проверок часов

- clock_initial
- clock_anchor_includes_recording_and_network
- clock_manual_positive_and_negative
- clock_no_interval_drift
- clock_restart_preserves_explicit_offsets
- clock_negative_position_not_clamped
- clock_rejects_nonfinite
- clock_reset

## Критерии завершения приёмки

1. Сервер запускается без ключей, страница доступна, /api/health сообщает recognition_configured=false.
2. MockTransport-тесты проходят без внешней сети: ACRCloud signing/status/offset, LRCLIB matching/cache/fallback, multipart/размер/таймаут/cleanup.
3. Браузерные тесты проходят: нормальный результат, plain/no-text/instrumental/unavailable, отсутствие timing, ручная поправка и отмена.
4. После «Новый трек» запоздалый результат не применяется.
5. Неудачный resync сохраняет текущий результат. Потеря timing не стирает ручную поправку. Недоступность lyrics не стирает уже полученный текст той же записи.
6. Микрофон останавливается после записи, отмены и ошибок; поздний stream после отмены также закрывается.
7. Подтверждено отсутствие горизонтального переполнения на узком экране; проверены фокус, reduced motion и ручная прокрутка.
8. Для живой интеграции проверен хотя бы один формат фактического браузерного файла и известная позиция предоставленного аудио.
9. Отдельно записана акустическая погрешность. Сам факт совпадения математической формулы не доказывает аппаратную точность.

## Команды повторной проверки

Из корня репозитория в активном Python-окружении:

    python -m pip install -r requirements-dev.txt
    python -m playwright install chromium
    python -m pytest -q

В среде с системным Chromium он будет найден автоматически; путь также можно задать через PLAYWRIGHT_CHROMIUM_EXECUTABLE.

Дополнительные проверки чистой логики, если установлен Node.js:

    node tests/core_checks.mjs

Тестовые данные искусственные. Автоматический набор не требует настоящих ключей и не обращается к ACRCloud/LRCLIB. Для живого замера ключи помещаются только в локальный .env, после чего запускается приложение по инструкции README.
