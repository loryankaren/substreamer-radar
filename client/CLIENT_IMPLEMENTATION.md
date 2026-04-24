# Client — реализация (Music Radar)

Этот документ описывает клиентскую часть проекта **Music Radar + Import to Navidrome** (форк Substreamer), чтобы её можно было перенести в GitHub-репозиторий и быстро понять устройство.

## Что это

Клиент — мобильное приложение (Expo / React Native), в котором добавлена вкладка **Radar**:

- показывает выдачу треков от внешнего **Radar API**;
- умеет проигрывать предпрослушивание:
  - прямые аудио-URL — через `react-native-track-player`;
  - непрямые ссылки — открываются внешним приложением;
- умеет инициировать **Download/Import** (через backend `/api/tracks/:id/download`) и ждать завершение через `/api/jobs/:jobId`;
- поддерживает поиск по мере ввода и пагинацию;
- поддерживает режимы навигатора: `new`, `charts`, `moods`, `genres`.

## Важные файлы

- `src/screens/radar.tsx`
  - UI списка, Refresh, Download, preview;
  - поиск (debounce), пагинация, режимы/подрежимы;
  - при пустом `Radar API Base URL` показывает инструкцию и кнопку в настройки.
- `src/services/radarApiService.ts`
  - нормализация Base URL;
  - `getRadarPage(...)`, `refreshRadarPage(...)`, `searchRadarPage(...)`;
  - поддержка разных форматов ответа (`tracks/items`, `camelCase/snake_case`);
  - таймаут запросов через `AbortController`.
- `src/store/radarSettingsStore.ts` — хранение `radarApiBaseUrl` (Zustand persist).
- `src/screens/settings-server.tsx` — UI для настройки `Radar API Base URL`.

## Контракт Radar API (что ожидает клиент)

- `GET /api/radar?mode=...&limit=20&offset=0&feedId=...&mood=...&genre=...`
- `POST /api/radar/refresh?...`
- `GET /api/radar/search?q=...&mode=...&limit=20&offset=0&feedId=...&mood=...&genre=...`

Ответ страницы:

```json
{
  "tracks": [],
  "feedId": "string",
  "nextOffset": 20,
  "hasMore": true
}
```

Минимальный `Track`:

```json
{
  "id": "string",
  "source": "string",
  "sourceId": "string",
  "title": "string",
  "artist": "string",
  "durationSeconds": 123,
  "coverUrl": "https://...",
  "previewUrl": "https://...",
  "downloadUrl": "https://...",
  "downloadable": true,
  "state": "not-downloaded|downloading|imported|failed"
}
```

Примечания:
- если `previewUrl` прямой аудио-URL — проигрывание внутри приложения;
- если `previewUrl` непрямой — открытие внешним приложением;
- для Download достаточно `downloadable=true`, а `downloadUrl` может быть резолвлен сервером.

## Download / Import на клиенте

- `src/screens/radar.tsx`: кнопка `Download` вызывает `POST /api/tracks/:id/download`;
- если сервер отдал `jobId` и статус не `done/failed`, клиент опрашивает `GET /api/jobs/:jobId`;
- если `jobId` отсутствует — клиент воспринимает ответ как синхронное завершение импорта;
- при успехе клиент переводит трек в `state="imported"`.

## Сборка/запуск

```bash
cd client
npm install
npm run start
```

