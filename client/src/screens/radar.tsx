import { Ionicons } from "@expo/vector-icons";
import TrackPlayer, { Event, State } from "react-native-track-player";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "expo-router";
import {
  ActivityIndicator,
  Alert,
  FlatList,
  Image,
  Linking,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
  type ListRenderItem
} from "react-native";

import { EmptyState } from "../components/EmptyState";
import { PlayerProgressBar } from "../components/PlayerProgressBar";
import { useTheme } from "../hooks/useTheme";
import { useTranslation } from "react-i18next";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { settingsStyles } from "../styles/settingsStyles";
import { radarSettingsStore } from "../store/radarSettingsStore";
import {
  downloadRadarTrack,
  getRadarPage,
  refreshRadarPage,
  type RadarTrack,
  type RadarMode,
} from "../services/radarApiService";
import { searchRadarPage } from "../services/radarApiService";
import { getRadarJob } from "../services/radarApiService";
import { initPlayer } from "../services/playerService";

interface RuntimeState {
  loading: boolean;
  error?: string;
}

function looksLikeDirectAudioUrl(input: string) {
  try {
    const u = new URL(input);
    const path = u.pathname.toLowerCase();
    if (u.searchParams.get("mime")?.toLowerCase().startsWith("audio/")) return true;
    if (/\.(mp3|m4a|aac|ogg|flac|wav|webm)(\?|$)/i.test(path)) return true;
    return false;
  } catch {
    return false;
  }
}

function playIconForUrl(url?: string, playing = false) {
  if (playing) return "pause" as const;
  if (!url) return "play" as const;
  return looksLikeDirectAudioUrl(url) ? ("play" as const) : ("open-outline" as const);
}

function formatDuration(seconds?: number) {
  if (!seconds || seconds <= 0) return "?:??";
  const mm = Math.floor(seconds / 60);
  const ss = Math.floor(seconds % 60)
    .toString()
    .padStart(2, "0");
  return `${mm}:${ss}`;
}

export function RadarScreen() {
  const { colors } = useTheme();
  const { t } = useTranslation();
  const insets = useSafeAreaInsets();
  const router = useRouter();
  const radarApiBaseUrl = radarSettingsStore((s) => s.radarApiBaseUrl);
  const hasRadarApiConfigured = Boolean(radarApiBaseUrl && radarApiBaseUrl.trim());

  const PAGE_SIZE = 20;
  const MODES: Array<{ id: RadarMode; titleKey: string }> = [
    { id: "new", titleKey: "radarModeNew" },
    { id: "charts", titleKey: "radarModeCharts" },
    { id: "moods", titleKey: "radarModeMoods" },
    { id: "genres", titleKey: "radarModeGenres" },
  ];

  const MOODS: Array<{ id: string; titleKey: string }> = [
    { id: "road", titleKey: "radarMoodRoad" },
    { id: "focus", titleKey: "radarMoodFocus" },
    { id: "workout", titleKey: "radarMoodWorkout" },
    { id: "party", titleKey: "radarMoodParty" },
    { id: "sleep", titleKey: "radarMoodSleep" },
  ];

  const GENRES: Array<{ id: string; titleKey: string }> = [
    { id: "pop", titleKey: "radarGenrePop" },
    { id: "rock", titleKey: "radarGenreRock" },
    { id: "hiphop", titleKey: "radarGenreHipHop" },
    { id: "electronic", titleKey: "radarGenreElectronic" },
    { id: "jazz", titleKey: "radarGenreJazz" },
    { id: "classical", titleKey: "radarGenreClassical" },
  ];

  const [tracks, setTracks] = useState<RadarTrack[]>([]);
  const [runtime, setRuntime] = useState<RuntimeState>({ loading: true });
  const [playingId, setPlayingId] = useState<string | null>(null);
  const [isPlaying, setIsPlaying] = useState(false);
  const [progress, setProgress] = useState({ position: 0, duration: 0, buffered: 0 });
  const [playbackError, setPlaybackError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState<Record<string, boolean>>({});
  const [refreshing, setRefreshing] = useState(false);

  // Search UX: keep the input responsive, trigger server search only after a pause.
  const [searchDraft, setSearchDraft] = useState("");
  const [searchTerm, setSearchTerm] = useState("");
  const [isSearching, setIsSearching] = useState(false);
  const searchTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const searchRequestSeq = useRef(0);
  const [hasLoadedOnce, setHasLoadedOnce] = useState(false);

  const [mode, setMode] = useState<RadarMode>("new");
  const [mood, setMood] = useState<string | null>(null);
  const [genre, setGenre] = useState<string | null>(null);

  const [feedId, setFeedId] = useState<string | null>(null);
  const [nextOffset, setNextOffset] = useState<number | null>(0);
  const [hasMore, setHasMore] = useState<boolean>(false);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const listRef = useRef<FlatList<RadarTrack> | null>(null);
  const [showScrollTop, setShowScrollTop] = useState(false);

  const queryParams = useMemo(() => {
    const params: { mode?: RadarMode; mood?: string; genre?: string } = {};
    params.mode = mode;
    if (mode === "moods") params.mood = mood ?? undefined;
    if (mode === "genres") params.genre = genre ?? undefined;
    return params;
  }, [mode, mood, genre]);

  const mergeUnique = useCallback((prev: RadarTrack[], next: RadarTrack[]) => {
    const map = new Map<string, RadarTrack>();
    for (const t of prev) map.set(t.id, t);
    for (const t of next) map.set(t.id, t);
    return Array.from(map.values());
  }, []);

  const fetchFirstPage = useCallback(async (opts?: { refresh?: boolean }) => {
    if (!hasRadarApiConfigured) return;
    // Only show the full-screen loader on the very first load.
    setRuntime((prev) => ({ ...prev, loading: !hasLoadedOnce, error: undefined }));
    setFeedId(null);
    setNextOffset(0);
    setHasMore(false);
    try {
      const q = searchTerm.trim();
      const page =
        q
          ? await searchRadarPage(q, { ...queryParams, limit: PAGE_SIZE, offset: 0 })
          : opts?.refresh
            ? await refreshRadarPage({ ...queryParams, limit: PAGE_SIZE, offset: 0 })
            : await getRadarPage({ ...queryParams, limit: PAGE_SIZE, offset: 0 });

      setTracks(page.tracks ?? []);
      setFeedId(page.feedId ?? null);
      const inferredHasMore =
        typeof page.hasMore === "boolean"
          ? page.hasMore
          : typeof page.nextOffset === "number"
            ? page.nextOffset > 0
            : (page.tracks?.length ?? 0) >= PAGE_SIZE;
      setHasMore(inferredHasMore);
      setNextOffset(
        typeof page.nextOffset === "number"
          ? page.nextOffset
          : inferredHasMore
            ? PAGE_SIZE
            : null
      );
      setHasLoadedOnce(true);
      setRuntime({ loading: false });
    } catch (error) {
      setRuntime({
        loading: false,
        error: error instanceof Error ? error.message : t("musicRadarLoadFailed")
      });
    }
  }, [PAGE_SIZE, getRadarPage, hasLoadedOnce, hasRadarApiConfigured, queryParams, refreshRadarPage, searchTerm, t]);

  const fetchNextPage = useCallback(async () => {
    if (!hasRadarApiConfigured) return;
    if (loadingMore || !hasMore) return;
    if (nextOffset == null) return;
    setLoadingMore(true);
    try {
      const q = searchTerm.trim();
      const page =
        q
          ? await searchRadarPage(q, { ...queryParams, limit: PAGE_SIZE, offset: nextOffset, feedId: feedId ?? undefined })
          : await getRadarPage({ ...queryParams, limit: PAGE_SIZE, offset: nextOffset, feedId: feedId ?? undefined });

      setTracks((prev) => mergeUnique(prev, page.tracks ?? []));
      if (page.feedId && !feedId) setFeedId(page.feedId);
      const inferredHasMore =
        typeof page.hasMore === "boolean"
          ? page.hasMore
          : typeof page.nextOffset === "number"
            ? page.nextOffset > nextOffset
            : (page.tracks?.length ?? 0) >= PAGE_SIZE;
      setHasMore(inferredHasMore);
      setNextOffset(
        typeof page.nextOffset === "number"
          ? page.nextOffset
          : inferredHasMore
            ? nextOffset + PAGE_SIZE
            : null
      );
    } finally {
      setLoadingMore(false);
    }
  }, [PAGE_SIZE, feedId, getRadarPage, hasMore, hasRadarApiConfigured, loadingMore, nextOffset, queryParams, searchTerm]);

  useEffect(() => {
    const subState = TrackPlayer.addEventListener(Event.PlaybackState, async ({ state }) => {
      setIsPlaying(state === State.Playing);
      if (state !== State.Playing) return;
      const active = await TrackPlayer.getActiveTrack();
      if (active?.id && typeof active.id === "string") setPlayingId(active.id);
      if (playbackError) setPlaybackError(null);
    });

    const subActive = TrackPlayer.addEventListener(Event.PlaybackActiveTrackChanged, ({ track }) => {
      if (track?.id && typeof track.id === "string") setPlayingId(track.id);
    });

    const subEnded = TrackPlayer.addEventListener(Event.PlaybackQueueEnded, () => {
      setIsPlaying(false);
      setPlayingId(null);
      setProgress({ position: 0, duration: 0, buffered: 0 });
    });

    const subError = TrackPlayer.addEventListener(Event.PlaybackError, (e) => {
      const msg = (e as any)?.message ? String((e as any).message) : t("playbackErrorOccurred");
      setPlaybackError(msg);
      setIsPlaying(false);
    });

    const subProgress = TrackPlayer.addEventListener(Event.PlaybackProgressUpdated, async () => {
      const active = await TrackPlayer.getActiveTrack();
      if (!active?.id || typeof active.id !== "string") return;
      if (active.id !== playingId) return;
      const p = await TrackPlayer.getProgress();
      setProgress({
        position: p.position ?? 0,
        duration: p.duration ?? 0,
        buffered: p.buffered ?? 0
      });
    });

    return () => {
      subState.remove();
      subActive.remove();
      subEnded.remove();
      subError.remove();
      subProgress.remove();
    };
  }, [playingId]);

  useEffect(() => {
    if (!hasRadarApiConfigured) {
      setTracks([]);
      setRuntime({ loading: false });
      return;
    }
    void fetchFirstPage({ refresh: false });
  }, [fetchFirstPage, hasRadarApiConfigured]);

  const togglePlay = useCallback(
    async (track: RadarTrack) => {
      if (!track.previewUrl) return;
      // Non-audio URL: open externally.
      if (!looksLikeDirectAudioUrl(track.previewUrl)) {
        void Linking.openURL(track.previewUrl);
        return;
      }
      await initPlayer();
      setPlaybackError(null);
      const state = await TrackPlayer.getPlaybackState();
      if (playingId === track.id && state.state === State.Playing) {
        await TrackPlayer.pause();
        setIsPlaying(false);
        return;
      }
      await TrackPlayer.reset();
      await TrackPlayer.add({
        id: track.id,
        url: track.previewUrl,
        title: track.title,
        artist: track.artist
      });
      await TrackPlayer.play();
      setPlayingId(track.id);
      setIsPlaying(true);
    },
    [playingId]
  );

  const onDownload = useCallback(async (track: RadarTrack) => {
    const isAlreadyImportedMessage = (msg: string) =>
      /уже импортирован|already imported|duplicate/i.test(msg);

    setDownloading((prev) => ({ ...prev, [track.id]: true }));
    setTracks((prev) => prev.map((it) => (it.id === track.id ? { ...it, state: "downloading" } : it)));
    try {
      const started = await downloadRadarTrack(track.id);
      const jobId = started?.jobId;
      const status = String(started?.status ?? "");

      // If the backend responds with an async job, poll until completion.
      if (jobId && status !== "done" && status !== "failed") {
        const deadline = Date.now() + 90_000;
        while (Date.now() < deadline) {
          await new Promise((r) => setTimeout(r, 1500));
          const job = await getRadarJob(jobId);
          const s = String(job?.status ?? "");
          if (s === "done") {
            setTracks((prev) =>
              prev.map((it) => (it.id === track.id ? { ...it, state: "imported" } : it))
            );
            return;
          }
          if (s === "failed") {
            const errMsg = String(job?.error ?? "Import failed");
            if (isAlreadyImportedMessage(errMsg)) {
              setTracks((prev) =>
                prev.map((it) => (it.id === track.id ? { ...it, state: "imported" } : it))
              );
              return;
            }
            throw new Error(errMsg);
          }
        }
        throw new Error("Import timeout");
      }

      if (status === "failed") {
        throw new Error("Import failed");
      }

      setTracks((prev) =>
        prev.map((it) => (it.id === track.id ? { ...it, state: "imported" } : it))
      );
    } catch (error) {
      const message = error instanceof Error ? error.message : t("musicRadarImportFailed");
      if (isAlreadyImportedMessage(message)) {
        setTracks((prev) =>
          prev.map((it) => (it.id === track.id ? { ...it, state: "imported" } : it))
        );
        return;
      }
      setTracks((prev) =>
        prev.map((it) => (it.id === track.id ? { ...it, state: "failed" } : it))
      );
      setRuntime((prev) => ({ ...prev, error: message }));
      Alert.alert(t("musicRadarImportFailed"), message);
    } finally {
      setDownloading((prev) => ({ ...prev, [track.id]: false }));
    }
  }, [t]);

  const contentStyle = useMemo(() => ([
    settingsStyles.content,
    {
      paddingTop: Math.max(insets.top, 16) + 12,
      paddingBottom: Math.max(insets.bottom, 16) + 120,
      backgroundColor: "transparent"
    }
  ]), [insets.bottom, insets.top]);

  const handleRefresh = useCallback(async () => {
    setRefreshing(true);
    await fetchFirstPage({ refresh: true });
    setRefreshing(false);
  }, [fetchFirstPage]);

  // Debounce the draft input into a committed search term (no network here).
  useEffect(() => {
    if (!hasRadarApiConfigured) return;
    if (searchTimer.current) clearTimeout(searchTimer.current);
    // Invalidate any in-flight search so it can't overwrite while typing.
    searchRequestSeq.current++;
    searchTimer.current = setTimeout(() => {
      setSearchTerm(searchDraft.trim());
    }, 600);

    return () => {
      if (searchTimer.current) clearTimeout(searchTimer.current);
    };
  }, [hasRadarApiConfigured, searchDraft]);

  // When the committed term changes (or navigator params change), update only the list.
  useEffect(() => {
    if (!hasRadarApiConfigured) return;
    const seq = ++searchRequestSeq.current;
    (async () => {
      try {
        setIsSearching(true);
        setRuntime((prev) => ({ ...prev, error: undefined, loading: false }));
        const q = searchTerm.trim();
        const page =
          q
            ? await searchRadarPage(q, { ...queryParams, limit: PAGE_SIZE, offset: 0 })
            : await getRadarPage({ ...queryParams, limit: PAGE_SIZE, offset: 0 });

        if (seq !== searchRequestSeq.current) return;
        setTracks(page.tracks ?? []);
        setFeedId(page.feedId ?? null);
        const inferredHasMore =
          typeof page.hasMore === "boolean"
            ? page.hasMore
            : typeof page.nextOffset === "number"
              ? page.nextOffset > 0
              : (page.tracks?.length ?? 0) >= PAGE_SIZE;
        setHasMore(inferredHasMore);
        setNextOffset(
          typeof page.nextOffset === "number"
            ? page.nextOffset
            : inferredHasMore
              ? PAGE_SIZE
              : null
        );
        setHasLoadedOnce(true);
      } catch (e) {
        if (seq !== searchRequestSeq.current) return;
        setRuntime((prev) => ({
          ...prev,
          error: e instanceof Error ? e.message : t("musicRadarLoadFailed")
        }));
      } finally {
        if (seq === searchRequestSeq.current) setIsSearching(false);
      }
    })();
  }, [PAGE_SIZE, getRadarPage, hasRadarApiConfigured, queryParams, searchTerm, t]);

  const clearSearch = useCallback(() => {
    setSearchDraft("");
    setSearchTerm("");
    void fetchFirstPage({ refresh: false });
  }, [fetchFirstPage]);

  const selectMode = useCallback((m: RadarMode) => {
    setMode(m);
    // Reset sub-filters when switching sections.
    if (m !== "moods") setMood(null);
    if (m !== "genres") setGenre(null);
  }, []);

  // NOTE: We intentionally do NOT have a separate "mode changed" fetch effect.
  // The debounced search effect below depends on `queryParams`, so switching
  // navigator pills reloads the first page (and keeps the current search query).

  if (runtime.loading) {
    return (
      <View style={styles.centered}>
        <ActivityIndicator color={colors.primary} />
        <Text style={{ color: colors.textSecondary, marginTop: 10 }}>{t("musicRadarLoading")}</Text>
      </View>
    );
  }

  if (runtime.error && tracks.length === 0) {
    return (
      <View style={styles.centered}>
        <EmptyState icon="radio-outline" title={t("musicRadar")} subtitle={runtime.error} />
        <Pressable style={[styles.primaryBtn, { backgroundColor: colors.primary }]} onPress={() => void fetchFirstPage({ refresh: true })}>
          <Text style={styles.primaryBtnText}>{t("musicRadarRetry")}</Text>
        </Pressable>
      </View>
    );
  }

  if (!hasRadarApiConfigured) {
    return (
      <View style={styles.centered}>
        <EmptyState
          icon="radio-outline"
          title={t("musicRadar")}
          subtitle={t("musicRadarNeedsApiUrl")}
        />
        <Pressable
          style={[styles.primaryBtn, { backgroundColor: colors.primary }]}
          onPress={() => router.push("/settings-server")}
        >
          <Text style={styles.primaryBtnText}>{t("musicRadarOpenSettings")}</Text>
        </Pressable>
      </View>
    );
  }

  const renderItem: ListRenderItem<RadarTrack> = ({ item }) => {
    const playingThis = playingId === item.id && isPlaying;
    const downloadingThis = Boolean(downloading[item.id]);
    const downloadedThis = item.state === "imported";
    const downloadDisabled = downloadedThis || !item.downloadable || downloadingThis;

    return (
      <View style={[styles.card, { backgroundColor: colors.card, borderColor: colors.border }]}>
        <Pressable
          onPress={() => void togglePlay(item)}
          disabled={!item.previewUrl}
          style={({ pressed }) => [
            styles.coverWrapper,
            pressed && settingsStyles.pressed,
            !item.previewUrl && settingsStyles.disabled
          ]}
          hitSlop={8}
        >
          {item.coverUrl ? (
            <Image source={{ uri: item.coverUrl }} style={styles.cover} />
          ) : (
            <View style={styles.cover} />
          )}
          <View style={styles.coverOverlay}>
            <Ionicons
              name={playIconForUrl(item.previewUrl, playingThis)}
              size={18}
              color="#fff"
            />
          </View>
        </Pressable>
        <View style={styles.text}>
          <Text numberOfLines={1} style={[styles.songName, { color: colors.textPrimary }]}>
            {item.title}
          </Text>
          <Text numberOfLines={1} style={[styles.artistName, { color: colors.textSecondary }]}>
            {item.artist}
          </Text>
          <View style={styles.metaRow}>
            <Text numberOfLines={1} style={[styles.metaText, { color: colors.textSecondary }]}>
              {item.source}
              {item.durationSeconds ? ` · ${formatDuration(item.durationSeconds)}` : ""}
            </Text>
          </View>
          {playingThis && (
            <View style={{ marginTop: 10 }}>
              <PlayerProgressBar
                position={progress.position}
                duration={progress.duration || (item.durationSeconds ?? 0)}
                bufferedPosition={progress.buffered}
                colors={colors}
                onSeek={(sec) => void TrackPlayer.seekTo(sec)}
              />
              {playbackError ? (
                <Text style={[styles.errorText, { color: colors.red }]}>
                  {t("playbackErrorOccurred")}: {playbackError}
                </Text>
              ) : null}
            </View>
          )}
        </View>
        <View style={styles.actions}>
          <Pressable
            disabled={downloadDisabled}
            onPress={() => void onDownload(item)}
            style={({ pressed }) => [
              styles.actionBtn,
              downloadedThis ? styles.actionBtnDownloaded : styles.actionBtnPrimary,
              downloadedThis ? { backgroundColor: colors.border } : { backgroundColor: colors.primary },
              pressed && settingsStyles.pressed,
              downloadDisabled && settingsStyles.disabled
            ]}
          >
            <Text style={[styles.actionBtnText, { color: downloadedThis ? colors.textSecondary : "#fff" }]}>
              {downloadedThis
                ? t("musicRadarDownloaded")
                : downloadingThis
                  ? t("musicRadarDownloading")
                  : t("musicRadarDownload")}
            </Text>
          </Pressable>
        </View>
      </View>
    );
  };

  return (
    <>
      <FlatList
        ref={(r) => { listRef.current = r; }}
        data={tracks}
        keyExtractor={(item) => item.id}
        contentContainerStyle={contentStyle}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={handleRefresh}
            tintColor={colors.primary}
          />
        }
        ListHeaderComponent={
          <View style={{ marginBottom: 12 }}>
            <View style={styles.headerRow}>
              <Text style={[styles.headerTitle, { color: colors.textPrimary }]}>{t("musicRadar")}</Text>
              <Pressable
                onPress={() => void handleRefresh()}
                style={({ pressed }) => [
                  styles.refreshBtn,
                  { borderColor: colors.border },
                  pressed && settingsStyles.pressed
                ]}
              >
                <Ionicons name="refresh-outline" size={18} color={colors.primary} />
              </Pressable>
            </View>

            <View style={[styles.searchContainer, { backgroundColor: colors.inputBg }]}>
              <Ionicons name="search" size={18} color={colors.textSecondary} style={styles.searchIcon} />
              <TextInput
                style={[styles.searchInput, { color: colors.textPrimary }]}
                placeholder={t("searchPlaceholder")}
                placeholderTextColor={colors.textSecondary}
                value={searchDraft}
                onChangeText={setSearchDraft}
                onSubmitEditing={() => {
                  if (searchTimer.current) clearTimeout(searchTimer.current);
                  // Commit immediately.
                  setSearchTerm(searchDraft.trim());
                }}
                returnKeyType="done"
                autoCapitalize="none"
                autoCorrect={false}
              />
              {searchDraft.length > 0 ? (
                <Pressable onPress={clearSearch} hitSlop={8} style={styles.clearButton}>
                  <Ionicons name="close-circle" size={18} color={colors.textSecondary} />
                </Pressable>
              ) : null}
              {isSearching ? <ActivityIndicator size="small" color={colors.primary} /> : null}
            </View>

            <ScrollView
              horizontal
              showsHorizontalScrollIndicator={false}
              contentContainerStyle={styles.navRow}
            >
              {MODES.map((m) => {
                const selected = mode === m.id;
                return (
                  <Pressable
                    key={m.id}
                    onPress={() => selectMode(m.id)}
                    style={({ pressed }) => [
                      styles.navPill,
                      { borderColor: colors.border, backgroundColor: selected ? colors.primary : colors.card },
                      pressed && settingsStyles.pressed
                    ]}
                  >
                    <Text style={{ color: selected ? "#fff" : colors.textPrimary, fontWeight: "700", fontSize: 12 }}>
                      {t(m.titleKey)}
                    </Text>
                  </Pressable>
                );
              })}
            </ScrollView>

            {mode === "moods" ? (
              <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.navRowSecondary}>
                {MOODS.map((x) => {
                  const selected = mood === x.id;
                  return (
                    <Pressable
                      key={x.id}
                      onPress={() => setMood((prev) => (prev === x.id ? null : x.id))}
                      style={({ pressed }) => [
                        styles.navPillSmall,
                        { borderColor: colors.border, backgroundColor: selected ? colors.primary : colors.card },
                        pressed && settingsStyles.pressed
                      ]}
                    >
                      <Text style={{ color: selected ? "#fff" : colors.textPrimary, fontWeight: "700", fontSize: 12 }}>
                        {t(x.titleKey)}
                      </Text>
                    </Pressable>
                  );
                })}
              </ScrollView>
            ) : null}

            {mode === "genres" ? (
              <ScrollView horizontal showsHorizontalScrollIndicator={false} contentContainerStyle={styles.navRowSecondary}>
                {GENRES.map((x) => {
                  const selected = genre === x.id;
                  return (
                    <Pressable
                      key={x.id}
                      onPress={() => setGenre((prev) => (prev === x.id ? null : x.id))}
                      style={({ pressed }) => [
                        styles.navPillSmall,
                        { borderColor: colors.border, backgroundColor: selected ? colors.primary : colors.card },
                        pressed && settingsStyles.pressed
                      ]}
                    >
                      <Text style={{ color: selected ? "#fff" : colors.textPrimary, fontWeight: "700", fontSize: 12 }}>
                        {t(x.titleKey)}
                      </Text>
                    </Pressable>
                  );
                })}
              </ScrollView>
            ) : null}
          </View>
        }
        ListEmptyComponent={
          <View style={{ paddingVertical: 40 }}>
            <EmptyState icon="radio-outline" title={t("musicRadar")} subtitle={t("noResultsFound")} />
            <Pressable style={[styles.primaryBtn, { backgroundColor: colors.primary }]} onPress={() => void fetchFirstPage({ refresh: true })}>
              <Text style={styles.primaryBtnText}>{t("musicRadarRefresh")}</Text>
            </Pressable>
          </View>
        }
        renderItem={renderItem}
        ItemSeparatorComponent={() => <View style={{ height: 8 }} />}
        showsVerticalScrollIndicator={false}
        onEndReachedThreshold={0.6}
        onEndReached={() => void fetchNextPage()}
        onScroll={(e) => {
          const y = e.nativeEvent.contentOffset.y ?? 0;
          if (y > 600 && !showScrollTop) setShowScrollTop(true);
          else if (y <= 600 && showScrollTop) setShowScrollTop(false);
        }}
        scrollEventThrottle={16}
        ListFooterComponent={
          loadingMore ? (
            <View style={{ paddingVertical: 16 }}>
              <ActivityIndicator color={colors.primary} />
            </View>
          ) : null
        }
      />
      {showScrollTop ? (
        <Pressable
          onPress={() => listRef.current?.scrollToOffset({ offset: 0, animated: true })}
          style={({ pressed }) => [
            styles.scrollTopBtn,
            { backgroundColor: colors.primary, bottom: Math.max(insets.bottom, 16) + 92 },
            pressed && settingsStyles.pressed
          ]}
          hitSlop={10}
        >
          <Ionicons name="arrow-up" size={20} color="#fff" />
        </Pressable>
      ) : null}
    </>
  );
}

const styles = StyleSheet.create({
  centered: {
    flex: 1,
    justifyContent: "center",
    alignItems: "center",
    padding: 20
  },
  headerRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 12
  },
  headerTitle: {
    fontSize: 20,
    fontWeight: "700"
  },
  searchContainer: {
    flexDirection: "row",
    alignItems: "center",
    borderRadius: 10,
    height: 40,
    paddingHorizontal: 10,
    gap: 6
  },
  searchIcon: {
    marginRight: 2
  },
  searchInput: {
    flex: 1,
    fontSize: 16,
    paddingVertical: 0
  },
  clearButton: {
    marginLeft: 2
  },
  navRow: {
    paddingTop: 10,
    paddingBottom: 2,
    gap: 8,
    paddingHorizontal: 2
  },
  navRowSecondary: {
    paddingTop: 8,
    paddingBottom: 2,
    gap: 8,
    paddingHorizontal: 2
  },
  navPill: {
    borderWidth: 1,
    borderRadius: 999,
    paddingHorizontal: 12,
    height: 32,
    alignItems: "center",
    justifyContent: "center"
  },
  navPillSmall: {
    borderWidth: 1,
    borderRadius: 999,
    paddingHorizontal: 12,
    height: 30,
    alignItems: "center",
    justifyContent: "center"
  },
  scrollTopBtn: {
    position: "absolute",
    right: 16,
    width: 44,
    height: 44,
    borderRadius: 22,
    alignItems: "center",
    justifyContent: "center",
    shadowColor: "#000",
    shadowOpacity: 0.25,
    shadowRadius: 6,
    shadowOffset: { width: 0, height: 3 },
    elevation: 5,
  },
  card: {
    borderRadius: 12,
    padding: 12,
    borderWidth: 1,
    flexDirection: "row",
    alignItems: "center"
  },
  cover: {
    width: 56,
    height: 56,
    borderRadius: 8,
    backgroundColor: "#202020"
  },
  coverWrapper: {
    width: 56,
    height: 56,
    borderRadius: 8,
    overflow: "hidden"
  },
  coverOverlay: {
    position: "absolute",
    right: 6,
    bottom: 6,
    width: 26,
    height: 26,
    borderRadius: 13,
    backgroundColor: "rgba(0,0,0,0.55)",
    alignItems: "center",
    justifyContent: "center"
  },
  errorText: {
    marginTop: 8,
    fontSize: 12,
    lineHeight: 16,
  },
  text: { flex: 1, marginLeft: 12, minWidth: 0 },
  songName: { fontSize: 16, fontWeight: "600" },
  artistName: { fontSize: 14, marginTop: 2 },
  metaRow: { flexDirection: "row", alignItems: "center", marginTop: 3 },
  metaText: { fontSize: 12 },
  actions: {
    marginLeft: 10,
    gap: 8
  },
  actionBtn: {
    height: 36,
    paddingHorizontal: 10,
    borderRadius: 10,
    borderWidth: 1,
    alignItems: "center",
    justifyContent: "center"
  },
  actionBtnPrimary: {
    borderWidth: 0
  },
  actionBtnDownloaded: {
    borderWidth: 0
  },
  actionBtnText: {
    fontSize: 14,
    fontWeight: "600"
  },
  refreshBtn: {
    width: 40,
    height: 36,
    borderRadius: 10,
    borderWidth: 1,
    alignItems: "center",
    justifyContent: "center"
  },
  primaryBtn: {
    marginTop: 12,
    borderRadius: 10,
    paddingHorizontal: 12,
    paddingVertical: 10
  },
  primaryBtnText: {
    color: "white",
    fontWeight: "700"
  }
});
