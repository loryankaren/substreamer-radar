import Constants from "expo-constants";
import { Platform } from "react-native";

import { getEffectiveRadarApiBaseUrl } from "../store/radarSettingsStore";

export type RadarTrackState = "not-downloaded" | "downloading" | "imported" | "failed";

export interface RadarTrack {
  id: string;
  source: string;
  sourceId: string;
  title: string;
  artist: string;
  durationSeconds?: number;
  coverUrl?: string;
  previewUrl?: string;
  downloadable: boolean;
  state: RadarTrackState;
}

export type RadarMode = "new" | "charts" | "moods" | "genres";

export interface RadarPage {
  tracks: RadarTrack[];
  feedId?: string;
  nextOffset?: number | null;
  hasMore?: boolean;
}

const fallbackBase =
  Platform.OS === "android" ? "http://10.0.2.2:8088" : "http://localhost:8088";

function normalizeRadarBaseUrl(input: string) {
  let url = input.trim();
  if (!url) return url;
  if (!/^https?:\/\//i.test(url)) url = `http://${url}`;
  url = url.replace(/\/+$/, "");
  url = url.replace(/\/api$/i, "");
  return url;
}

function resolveBaseUrl() {
  const runtime = getEffectiveRadarApiBaseUrl();
  if (runtime) return normalizeRadarBaseUrl(runtime);
  return (
  normalizeRadarBaseUrl(
    (Constants.expoConfig?.extra as { radarApiBaseUrl?: string } | undefined)?.radarApiBaseUrl ??
      process.env.EXPO_PUBLIC_RADAR_API_BASE_URL ??
      fallbackBase
  )
  );
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const baseUrl = resolveBaseUrl();
  const controller = new AbortController();
  const timeoutMs = 15000;
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let response: Response;
  try {
    response = await fetch(`${baseUrl}${path}`, { ...init, signal: controller.signal });
  } catch (e) {
    if (controller.signal.aborted) {
      throw new Error(`Radar request timed out after ${timeoutMs}ms`);
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
  const json = (await response.json()) as T | { error?: string };
  if (!response.ok) {
    throw new Error((json as { error?: string }).error ?? `HTTP ${response.status}`);
  }
  return json as T;
}

async function requestWithFallback<T>(paths: string[], init?: RequestInit): Promise<T> {
  let lastErr: unknown = null;
  for (const path of paths) {
    try {
      return await request<T>(path, init);
    } catch (e) {
      lastErr = e;
      const msg = e instanceof Error ? e.message : String(e);
      // Try the next candidate only for "not found / method not allowed" style failures.
      if (!/\bHTTP (404|405)\b/.test(msg)) break;
    }
  }
  throw lastErr instanceof Error ? lastErr : new Error(String(lastErr));
}

async function requestWithFallbackDetailed<T>(
  paths: string[],
  init?: RequestInit
): Promise<{ data: T; path: string }> {
  let lastErr: unknown = null;
  for (const path of paths) {
    try {
      const data = await request<T>(path, init);
      return { data, path };
    } catch (e) {
      lastErr = e;
      const msg = e instanceof Error ? e.message : String(e);
      if (!/\bHTTP (404|405)\b/.test(msg)) break;
    }
  }
  throw lastErr instanceof Error ? lastErr : new Error(String(lastErr));
}

function parseRadarPayload(payload: unknown): { tracks: RadarTrack[]; hasList: boolean } {
  if (typeof payload !== "object" || payload === null) return { tracks: [], hasList: false };
  const anyPayload = payload as any;
  const hasTracks = Array.isArray(anyPayload.tracks);
  const hasItems = Array.isArray(anyPayload.items);
  const list: unknown = hasTracks ? anyPayload.tracks : hasItems ? anyPayload.items : null;

  if (!Array.isArray(list)) return { tracks: [], hasList: false };

  const tracks = list
    .map((it: any): RadarTrack | null => {
      const idRaw = it?.id ?? it?.trackId ?? it?.track_id ?? null;
      const id = idRaw != null ? String(idRaw) : null;
      const source = typeof it?.source === "string" ? it.source : typeof it?.provider === "string" ? it.provider : null;

      const sourceIdRaw = it?.sourceId ?? it?.source_id ?? it?.sourceID ?? null;
      const sourceId = sourceIdRaw != null ? String(sourceIdRaw) : null;

      const title =
        typeof it?.title === "string"
          ? it.title
          : typeof it?.name === "string"
            ? it.name
            : null;
      const artist =
        typeof it?.artist === "string" && it.artist.trim()
          ? it.artist
          : typeof it?.artist_name === "string" && it.artist_name.trim()
            ? it.artist_name
          : "Unknown artist";

      if (!id || !source || !sourceId || !title) return null;

      const durationSeconds =
        typeof it?.durationSeconds === "number"
          ? it.durationSeconds
          : typeof it?.duration === "number"
            ? it.duration
            : typeof it?.duration_seconds === "number"
              ? it.duration_seconds
            : undefined;

      const coverUrl =
        typeof it?.coverUrl === "string"
          ? it.coverUrl
          : typeof it?.cover_url === "string"
            ? it.cover_url
            : typeof it?.image === "string"
              ? it.image
              : undefined;

      const downloadUrl =
        typeof it?.downloadUrl === "string"
          ? it.downloadUrl
          : typeof it?.download_url === "string"
            ? it.download_url
            : typeof it?.audiodownload === "string"
              ? it.audiodownload
              : undefined;

      const previewUrl =
        typeof it?.previewUrl === "string"
          ? it.previewUrl
          : typeof it?.preview_url === "string"
            ? it.preview_url
            : typeof it?.audio === "string"
              ? it.audio
          : downloadUrl;

      const state: RadarTrackState =
        it?.state === "not-downloaded" ||
        it?.state === "downloading" ||
        it?.state === "imported" ||
        it?.state === "failed"
          ? it.state
          : "not-downloaded";

      return {
        id,
        source,
        sourceId,
        title,
        artist,
        durationSeconds,
        previewUrl,
        coverUrl,
        downloadable:
          typeof it?.downloadable === "boolean"
            ? it.downloadable
            : typeof it?.audiodownload_allowed === "boolean"
              ? Boolean(it.audiodownload_allowed && downloadUrl)
              : Boolean(downloadUrl),
        state,
      };
    })
    .filter((x): x is RadarTrack => x !== null);

  return { tracks, hasList: true };
}

function buildQueryString(params?: Record<string, string | number | boolean | undefined | null>) {
  if (!params) return "";
  const u = new URL("http://x/");
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "") continue;
    u.searchParams.set(k, String(v));
  }
  const qs = u.searchParams.toString();
  return qs ? `?${qs}` : "";
}

function parseRadarPage(payload: unknown): RadarPage {
  const parsed = parseRadarPayload(payload);
  if (!parsed.hasList) throw new Error("Invalid Radar server response (tracks is missing)");
  const anyPayload = payload as any;
  const feedId = typeof anyPayload?.feedId === "string" ? anyPayload.feedId : undefined;
  const nextOffset = typeof anyPayload?.nextOffset === "number" ? anyPayload.nextOffset : undefined;
  const hasMore = typeof anyPayload?.hasMore === "boolean" ? anyPayload.hasMore : undefined;
  return { tracks: parsed.tracks, feedId, nextOffset: nextOffset ?? null, hasMore };
}

export async function getRadarPage(params?: {
  mode?: RadarMode;
  mood?: string;
  genre?: string;
  limit?: number;
  offset?: number;
  feedId?: string;
}) {
  const qs = buildQueryString(params as any);
  const result = await requestWithFallback<unknown>([`/api/radar${qs}`, `/api/radar/${qs}`]);
  return parseRadarPage(result);
}

export async function refreshRadarPage(params?: {
  mode?: RadarMode;
  mood?: string;
  genre?: string;
  limit?: number;
  offset?: number;
  feedId?: string;
}) {
  const qs = buildQueryString(params as any);
  const result = await requestWithFallback<unknown>(
    [`/api/radar/refresh${qs}`, `/api/radar/refresh/${qs}`],
    { method: "POST" }
  ).catch(async (postErr) => {
    // Some radars support refresh via GET (compat) – try that as fallback.
    try {
      return await requestWithFallback<unknown>([`/api/radar/refresh${qs}`, `/api/radar/refresh/${qs}`]);
    } catch {
      throw postErr;
    }
  });
  return parseRadarPage(result);
}

export async function searchRadarPage(query: string, params?: {
  mode?: RadarMode;
  mood?: string;
  genre?: string;
  limit?: number;
  offset?: number;
  feedId?: string;
}) {
  const q = query.trim();
  if (!q) return getRadarPage(params);
  const qs = buildQueryString({ ...(params as any), q });
  const res = await requestWithFallbackDetailed<unknown>([
    `/api/radar/search${qs}`,
    `/api/radar/search/${qs}`,
    `/api/radar/search${buildQueryString({ ...(params as any), query: q })}`,
    `/api/radar/search/${buildQueryString({ ...(params as any), query: q })}`,
    // fallback for older services that accept q/query on /api/radar
    `/api/radar${qs}`,
    `/api/radar/${qs}`,
    `/api/radar${buildQueryString({ ...(params as any), query: q })}`,
    `/api/radar/${buildQueryString({ ...(params as any), query: q })}`,
  ]);
  return parseRadarPage(res.data);
}

export async function downloadRadarTrack(trackId: string) {
  return request<{ jobId: string; status: string; result?: { importedPath: string } }>(
    `/api/tracks/${trackId}/download`,
    { method: "POST" }
  );
}

export async function getRadarJob(jobId: string) {
  return request<{ id: string; status: string; error?: string | null; payload?: { importedPath?: string } | null }>(
    `/api/jobs/${jobId}`
  );
}

export async function getScanStatus() {
  return request<{ scanStatus?: { scanning: boolean; count?: number }; lastScan?: number }>(
    "/api/navidrome/scan-status"
  );
}
