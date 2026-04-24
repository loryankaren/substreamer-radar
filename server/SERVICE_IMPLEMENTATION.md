# Music Radar — реализация сервиса

## Что делает сервис
`Music Radar` — backend на FastAPI, который:
- отдает ленты треков с пагинацией (`feedId`, `offset`, `limit`);
- поддерживает режимы навигатора (`new`, `charts`, `moods`, `genres`) и поиск;
- по кнопке `Download` скачивает трек и импортирует в библиотеку;
- дописывает метаданные в аудиофайл (title/artist/album/genre/cover);
- запускает сканирование Navidrome (best effort).

## Референсные источники
В этой реализации используются открытые источники:
- `internet-archive` (по умолчанию);
- `jamendo` (опционально, если задан `JAMENDO_CLIENT_ID`).

Контракт API универсальный: `source` — строка, поэтому можно подключить любой свой провайдер без изменений клиента.

## Запуск
Из папки сервиса:

```bash
docker compose build
docker compose up -d
```

## Переменные окружения
Ключевые параметры:
- `RADAR_PORT` — порт сервиса;
- `DB_PATH` — путь к SQLite;
- `INBOX_DIR` — временная папка для импорта;
- `MUSIC_DIR` — путь к библиотеке;
- `NAVIDROME_URL`, `NAVIDROME_USER`, `NAVIDROME_PASSWORD` — доступ к Navidrome;
- `JAMENDO_CLIENT_ID` — опциональный ключ для Jamendo API;
- `CACHE_TTL_SECONDS` — TTL кэша лент и провайдеров.

## Контракт Radar API
### Эндпоинты
- `GET  /api/radar`
- `POST /api/radar/refresh`
- `GET  /api/radar/search`
- `POST /api/tracks/{id}/download`
- *(опционально, если вы делаете асинхронный импорт)* `GET /api/jobs/{jobId}`

### Query параметры (лента/поиск)
Одинаково для `/api/radar`, `/api/radar/refresh`, `/api/radar/search`:

| Параметр | Тип | Обяз. | По умолчанию | Описание |
|---|---:|:---:|---:|---|
| `mode` | string | нет | `new` | Режим ленты. Клиент использует `new`, `charts`, `moods`, `genres`. |
| `limit` | int | нет | 20 | Размер страницы (рекомендуемо 20–50). |
| `offset` | int | нет | 0 | Смещение (0, 20, 40...). |
| `feedId` | string | нет | — | Идентификатор “сессии выдачи” для стабильного продолжения. |
| `q` | string | для `/search` | — | Поисковая строка. |
| `mood` | string | для `mode=moods` | — | Подрежим настроения (значения свободные). |
| `genre` | string | для `mode=genres` | — | Подрежим жанра (значения свободные). |

Пейджинг-ответ:

```json
{
  "tracks": [],
  "feedId": "string",
  "nextOffset": 20,
  "hasMore": true
}
```

### Семантика `feedId`
- при первом запросе без `feedId` создается сессия выдачи и фиксируется список `track_id`;
- при следующих запросах с тем же `feedId` возвращаются `ids[offset:offset+limit]` без перестроения выдачи;
- это исключает дубли и "скачущую" ленту.

## Формат трека (минимальный)
- `id`, `source`, `sourceId`, `title`, `artist`;
- `previewUrl`, `downloadUrl`, `downloadable`;
- `state`: `not-downloaded | imported | failed`.

### Track (полевая схема)
Рекомендуемые поля (минимально совместимые с клиентом):

```json
{
  "id": "internet-archive:identifier_or_trackid",
  "source": "internet-archive",
  "sourceId": "identifier_or_trackid",
  "title": "string",
  "artist": "string",
  "durationSeconds": 123,
  "coverUrl": "https://...",
  "previewUrl": "https://... (direct audio OR page url)",
  "downloadUrl": "https://... (direct audio OR empty)",
  "downloadable": true,
  "state": "not-downloaded|downloading|imported|failed"
}
```

Примечания:
- если `previewUrl` — прямой аудио‑URL, клиент играет внутри приложения;
- если `previewUrl` — непрямой URL, клиент откроет ссылку внешне;
- `downloadUrl` может быть пустым: сервер может резолвить его на этапе Download.

## Download endpoint: `POST /api/tracks/{id}/download`

### Зачем нужен `radar_items`
Сервер должен уметь по `id` восстановить поля трека (source/sourceId/title/artist/previewUrl/downloadUrl/coverUrl). В референсе это делается через SQLite‑таблицу `radar_items` (в нее сохраняются элементы выдачи и поиска).

### Синхронный ответ (достаточно для клиента)
Самый простой вариант — выполнить импорт в рамках запроса и вернуть результат:

```json
{
  "status": "ok|already_imported|duplicate|not_downloadable|not_found|error",
  "message": "string",
  "key": "source:sourceId",
  "path": "/music/Artist/Album/Track.mp3",
  "sha256": "..."
}
```

Рекомендации по `status`:
- `ok`: импорт выполнен
- `already_imported`: трек уже есть (по `key` или по `sha256`)
- `duplicate`: тот же файл (по `sha256`) уже есть, но под другим `key`
- `not_downloadable`: нечего скачивать/резолвить
- `not_found`: `id` не найден (обычно истек кэш `radar_items`)
- `error`: ошибка скачивания/конвертации/перемещения

### Асинхронный режим (опционально)
Если вы хотите делать импорт в фоне, можно возвращать `jobId` и отдельный эндпоинт статуса:

Ответ `POST /api/tracks/{id}/download`:

```json
{
  "status": "queued|running|done|failed",
  "jobId": "string"
}
```

`GET /api/jobs/{jobId}`:

```json
{
  "id": "string",
  "status": "queued|running|done|failed",
  "error": "string|null",
  "payload": { "importedPath": "string" }
}
```

Совместимость с клиентом:
- если `jobId` отсутствует — клиент воспринимает операцию как синхронную и завершенную;
- если `jobId` есть и `status != done/failed` — клиент будет опрашивать `/api/jobs/{jobId}` до завершения.

## Download / Import pipeline
1. Берем трек из `radar_items` по `id`.
2. Если есть прямой `downloadUrl` на аудио, скачиваем через HTTP.
3. Если прямого URL нет или он не подходит, используем `yt-dlp` как универсальный media-extractor fallback.
4. При необходимости конвертируем `.webm` в `.mp3` через `ffmpeg` для совместимости сканеров.
5. Тегируем аудио (`mutagen`), переносим в библиотеку (`artist/album/title.ext`).
6. Сохраняем запись в `imported_tracks`.
7. Пытаемся запустить скан Navidrome.

## Как добавить свой источник
1. Реализовать провайдер, который возвращает список `RadarCandidate`.
2. Подключить его в `RadarService` (агрегация и скоринг кандидатов).
3. Убедиться, что треки сохраняются в `radar_items` с `id = "{source}:{sourceId}"`.
4. Для загрузки: по возможности отдавать прямой `downloadUrl`; иначе оставить `previewUrl`, и fallback решит URL через extractor.

