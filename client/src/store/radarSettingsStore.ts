import { create } from "zustand";
import { createJSONStorage, persist } from "zustand/middleware";

import { kvStorage } from "./persistence";

interface RadarSettingsState {
  radarApiBaseUrl: string | null;
  setRadarApiBaseUrl: (url: string | null) => void;
}

export const radarSettingsStore = create<RadarSettingsState>()(
  persist(
    (set) => ({
      radarApiBaseUrl: null,
      setRadarApiBaseUrl: (url) => set({ radarApiBaseUrl: url?.trim() ? url.trim() : null })
    }),
    {
      name: "substreamer-radar-settings",
      storage: createJSONStorage(() => kvStorage),
      partialize: (s) => ({ radarApiBaseUrl: s.radarApiBaseUrl })
    }
  )
);

export function getEffectiveRadarApiBaseUrl(): string | null {
  return radarSettingsStore.getState().radarApiBaseUrl;
}

