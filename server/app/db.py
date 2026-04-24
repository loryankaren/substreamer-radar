from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Iterable

import aiosqlite


@dataclass(frozen=True)
class CacheEntry:
    key: str
    payload: dict[str, Any]
    expires_at: int


class Db:
    def __init__(self, path: str):
        self._path = path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._conn = await aiosqlite.connect(self._path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._init_schema()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if not self._conn:
            raise RuntimeError("DB not connected")
        return self._conn

    async def _fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> aiosqlite.Row | None:
        cur = await self.conn.execute(sql, params)
        try:
            row = await cur.fetchone()
            return row
        finally:
            await cur.close()

    async def _fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[aiosqlite.Row]:
        cur = await self.conn.execute(sql, params)
        try:
            rows = await cur.fetchall()
            return list(rows)
        finally:
            await cur.close()

    async def _init_schema(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS radar_cache (
              cache_key TEXT PRIMARY KEY,
              created_at INTEGER NOT NULL,
              expires_at INTEGER NOT NULL,
              payload_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS provider_cache (
              source TEXT NOT NULL,
              query TEXT NOT NULL,
              page INTEGER NOT NULL,
              created_at INTEGER NOT NULL,
              expires_at INTEGER NOT NULL,
              payload_json TEXT NOT NULL,
              PRIMARY KEY (source, query, page)
            );

            CREATE TABLE IF NOT EXISTS shown_history (
              key TEXT NOT NULL,
              shown_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_shown_history_shown_at ON shown_history(shown_at DESC);
            CREATE INDEX IF NOT EXISTS idx_shown_history_key ON shown_history(key);

            CREATE TABLE IF NOT EXISTS imported_tracks (
              key TEXT PRIMARY KEY,
              source TEXT NOT NULL,
              source_id TEXT NOT NULL,
              sha256 TEXT NOT NULL,
              path TEXT NOT NULL,
              title TEXT,
              artist TEXT,
              album TEXT,
              imported_at INTEGER NOT NULL,
              navidrome_song_id TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_imported_sha ON imported_tracks(sha256);

            CREATE TABLE IF NOT EXISTS radar_items (
              id TEXT PRIMARY KEY,
              key TEXT NOT NULL,
              created_at INTEGER NOT NULL,
              expires_at INTEGER NOT NULL,
              payload_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_radar_items_expires ON radar_items(expires_at);
            CREATE INDEX IF NOT EXISTS idx_radar_items_key ON radar_items(key);

            CREATE TABLE IF NOT EXISTS feed_sessions (
              feed_id TEXT PRIMARY KEY,
              created_at INTEGER NOT NULL,
              expires_at INTEGER NOT NULL,
              params_json TEXT NOT NULL,
              ids_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_feed_sessions_expires ON feed_sessions(expires_at);
            """
        )
        await self.conn.commit()

    async def cache_get(self, cache_key: str) -> CacheEntry | None:
        now = int(time.time())
        row = await self._fetchone(
            "SELECT cache_key, payload_json, expires_at FROM radar_cache WHERE cache_key=?",
            (cache_key,),
        )
        if not row:
            return None
        if row["expires_at"] <= now:
            await self.conn.execute("DELETE FROM radar_cache WHERE cache_key=?", (cache_key,))
            await self.conn.commit()
            return None
        return CacheEntry(key=row["cache_key"], payload=json.loads(row["payload_json"]), expires_at=row["expires_at"])

    async def cache_get_any(self, cache_key: str) -> CacheEntry | None:
        row = await self._fetchone(
            "SELECT cache_key, payload_json, expires_at FROM radar_cache WHERE cache_key=?",
            (cache_key,),
        )
        if not row:
            return None
        return CacheEntry(key=row["cache_key"], payload=json.loads(row["payload_json"]), expires_at=row["expires_at"])

    async def cache_set(self, cache_key: str, payload: dict[str, Any], ttl_seconds: int) -> None:
        now = int(time.time())
        expires_at = now + ttl_seconds
        await self.conn.execute(
            """
            INSERT INTO radar_cache(cache_key, created_at, expires_at, payload_json)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
              created_at=excluded.created_at,
              expires_at=excluded.expires_at,
              payload_json=excluded.payload_json
            """,
            (cache_key, now, expires_at, json.dumps(payload, ensure_ascii=False)),
        )
        await self.conn.commit()

    async def cache_delete(self, cache_key: str) -> None:
        await self.conn.execute("DELETE FROM radar_cache WHERE cache_key=?", (cache_key,))
        await self.conn.commit()

    async def provider_cache_get(self, source: str, query: str, page: int) -> dict[str, Any] | None:
        now = int(time.time())
        row = await self._fetchone(
            """
            SELECT payload_json, expires_at
            FROM provider_cache
            WHERE source=? AND query=? AND page=?
            """,
            (source, query, page),
        )
        if not row:
            return None
        if row["expires_at"] <= now:
            await self.conn.execute(
                "DELETE FROM provider_cache WHERE source=? AND query=? AND page=?",
                (source, query, page),
            )
            await self.conn.commit()
            return None
        return json.loads(row["payload_json"])

    async def provider_cache_set(self, source: str, query: str, page: int, payload: dict[str, Any], ttl_seconds: int) -> None:
        now = int(time.time())
        expires_at = now + ttl_seconds
        await self.conn.execute(
            """
            INSERT INTO provider_cache(source, query, page, created_at, expires_at, payload_json)
            VALUES(?, ?, ?, ?, ?, ?)
            ON CONFLICT(source, query, page) DO UPDATE SET
              created_at=excluded.created_at,
              expires_at=excluded.expires_at,
              payload_json=excluded.payload_json
            """,
            (source, query, page, now, expires_at, json.dumps(payload, ensure_ascii=False)),
        )
        await self.conn.commit()

    async def history_recent_keys(self, window: int) -> set[str]:
        rows = await self._fetchall(
            "SELECT key FROM shown_history ORDER BY shown_at DESC LIMIT ?",
            (window,),
        )
        return {r["key"] for r in rows}

    async def history_add(self, keys: Iterable[str]) -> None:
        now = int(time.time())
        await self.conn.executemany("INSERT INTO shown_history(key, shown_at) VALUES(?, ?)", [(k, now) for k in keys])
        await self.conn.commit()

    async def history_prune(self, keep_last: int) -> None:
        # keep only last N events
        await self.conn.execute(
            """
            DELETE FROM shown_history
            WHERE rowid NOT IN (
              SELECT rowid FROM shown_history ORDER BY shown_at DESC LIMIT ?
            )
            """,
            (keep_last,),
        )
        await self.conn.commit()

    async def imported_has_key(self, key: str) -> bool:
        row = await self._fetchone("SELECT 1 FROM imported_tracks WHERE key=? LIMIT 1", (key,))
        return row is not None

    async def imported_has_sha(self, sha256: str) -> bool:
        row = await self._fetchone("SELECT 1 FROM imported_tracks WHERE sha256=? LIMIT 1", (sha256,))
        return row is not None

    async def imported_get(self, key: str) -> dict[str, Any] | None:
        row = await self._fetchone(
            """
            SELECT key, source, source_id, sha256, path, title, artist, album, imported_at, navidrome_song_id
            FROM imported_tracks
            WHERE key=?
            LIMIT 1
            """,
            (key,),
        )
        if not row:
            return None
        return {k: row[k] for k in row.keys()}

    async def imported_get_by_sha(self, sha256: str) -> dict[str, Any] | None:
        row = await self._fetchone(
            """
            SELECT key, source, source_id, sha256, path, title, artist, album, imported_at, navidrome_song_id
            FROM imported_tracks
            WHERE sha256=?
            ORDER BY imported_at DESC
            LIMIT 1
            """,
            (sha256,),
        )
        if not row:
            return None
        return {k: row[k] for k in row.keys()}

    async def imported_get_state_map(self, keys: Iterable[str]) -> dict[str, str]:
        keys_list = list(keys)
        if not keys_list:
            return {}
        placeholders = ",".join(["?"] * len(keys_list))
        rows = await self._fetchall(
            f"SELECT key FROM imported_tracks WHERE key IN ({placeholders})",
            tuple(keys_list),
        )
        return {r["key"]: "imported" for r in rows}

    async def imported_insert(
        self,
        *,
        key: str,
        source: str,
        source_id: str,
        sha256: str,
        path: str,
        title: str | None,
        artist: str | None,
        album: str | None,
        navidrome_song_id: str | None,
    ) -> None:
        now = int(time.time())
        await self.conn.execute(
            """
            INSERT INTO imported_tracks(
              key, source, source_id, sha256, path, title, artist, album, imported_at, navidrome_song_id
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
              sha256=excluded.sha256,
              path=excluded.path,
              title=excluded.title,
              artist=excluded.artist,
              album=excluded.album,
              imported_at=excluded.imported_at,
              navidrome_song_id=excluded.navidrome_song_id
            """,
            (key, source, source_id, sha256, path, title, artist, album, now, navidrome_song_id),
        )
        await self.conn.commit()

    async def radar_item_put(self, item_id: str, key: str, payload: dict[str, Any], ttl_seconds: int) -> None:
        now = int(time.time())
        expires_at = now + ttl_seconds
        await self.conn.execute(
            """
            INSERT INTO radar_items(id, key, created_at, expires_at, payload_json)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              key=excluded.key,
              created_at=excluded.created_at,
              expires_at=excluded.expires_at,
              payload_json=excluded.payload_json
            """,
            (item_id, key, now, expires_at, json.dumps(payload, ensure_ascii=False)),
        )
        await self.conn.commit()

    async def radar_item_get(self, item_id: str) -> dict[str, Any] | None:
        now = int(time.time())
        row = await self._fetchone(
            "SELECT payload_json, expires_at FROM radar_items WHERE id=?",
            (item_id,),
        )
        if not row:
            return None
        if row["expires_at"] <= now:
            await self.conn.execute("DELETE FROM radar_items WHERE id=?", (item_id,))
            await self.conn.commit()
            return None
        return json.loads(row["payload_json"])

    async def radar_items_get_many(self, ids: list[str]) -> dict[str, dict[str, Any]]:
        if not ids:
            return {}
        now = int(time.time())
        placeholders = ",".join(["?"] * len(ids))
        rows = await self._fetchall(
            f"SELECT id, payload_json, expires_at FROM radar_items WHERE id IN ({placeholders})",
            tuple(ids),
        )
        out: dict[str, dict[str, Any]] = {}
        expired: list[str] = []
        for r in rows:
            if r["expires_at"] <= now:
                expired.append(r["id"])
                continue
            try:
                out[r["id"]] = json.loads(r["payload_json"])
            except Exception:
                continue
        if expired:
            await self.conn.executemany("DELETE FROM radar_items WHERE id=?", [(x,) for x in expired])
            await self.conn.commit()
        return out

    async def radar_items_prune_expired(self) -> None:
        now = int(time.time())
        await self.conn.execute("DELETE FROM radar_items WHERE expires_at <= ?", (now,))
        await self.conn.commit()

    async def feed_put(self, *, feed_id: str, params: dict[str, Any], ids: list[str], ttl_seconds: int) -> None:
        now = int(time.time())
        expires_at = now + ttl_seconds
        await self.conn.execute(
            """
            INSERT INTO feed_sessions(feed_id, created_at, expires_at, params_json, ids_json)
            VALUES(?, ?, ?, ?, ?)
            ON CONFLICT(feed_id) DO UPDATE SET
              created_at=excluded.created_at,
              expires_at=excluded.expires_at,
              params_json=excluded.params_json,
              ids_json=excluded.ids_json
            """,
            (feed_id, now, expires_at, json.dumps(params, ensure_ascii=False), json.dumps(ids, ensure_ascii=False)),
        )
        await self.conn.commit()

    async def feed_get(self, feed_id: str) -> dict[str, Any] | None:
        now = int(time.time())
        row = await self._fetchone(
            "SELECT params_json, ids_json, expires_at FROM feed_sessions WHERE feed_id=?",
            (feed_id,),
        )
        if not row:
            return None
        if row["expires_at"] <= now:
            await self.conn.execute("DELETE FROM feed_sessions WHERE feed_id=?", (feed_id,))
            await self.conn.commit()
            return None
        try:
            return {
                "params": json.loads(row["params_json"]),
                "ids": json.loads(row["ids_json"]),
                "expires_at": int(row["expires_at"]),
            }
        except Exception:
            return None

    async def feed_sessions_prune_expired(self) -> None:
        now = int(time.time())
        await self.conn.execute("DELETE FROM feed_sessions WHERE expires_at <= ?", (now,))
        await self.conn.commit()

